"""Where WOT G.I.M keeps its code and its user data.

APP_ROOT holds the code, bundled tools and downloaded models. DATA_ROOT holds what belongs to
the user and grows: config.json, MOD/ (built packages) and cache_upscaled/ (several GB).

A git checkout keeps both in the repository folder, as before. The installer writes
APP_ROOT/install.json with the data folder chosen during setup; WOT_GIM_DATA_DIR overrides both.
Stdlib only.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any, Dict, Optional

APP_ROOT = str(Path(__file__).resolve().parents[2])
INSTALL_MARKER = os.path.join(APP_ROOT, "install.json")
DATA_DIR_ENV = "WOT_GIM_DATA_DIR"

DEFAULT_PATHS: Dict[str, Any] = {
    "storage_root": "",
    "custom_folders": False,
    "cache_dir": "",
    "out_dir": "",
    "ov_cache_dir": "",
}
DEFAULT_UI_PREFS: Dict[str, Any] = {
    "minimize_to_tray": False,
    "remember_window": True,
    "startup_tab": "tanks",
}
_VALID_STARTUP_TABS = ("tanks", "vehicles", "shadows", "replays")


def _read_install_marker() -> dict:
    try:
        with open(INSTALL_MARKER, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def is_installed() -> bool:
    """True for a copy laid down by the installer (as opposed to a git checkout)."""
    return os.path.isfile(INSTALL_MARKER)


def resolve_data_root() -> str:
    override = os.environ.get(DATA_DIR_ENV, "").strip()
    if override:
        return os.path.abspath(override)
    chosen = _read_install_marker().get("data_dir")
    if isinstance(chosen, str) and chosen.strip():
        return os.path.abspath(os.path.expandvars(chosen.strip()))
    return APP_ROOT


def app_version() -> str:
    try:
        with open(os.path.join(APP_ROOT, "VERSION"), "r", encoding="utf-8") as fh:
            return fh.read().strip() or "0.0.0"
    except OSError:
        return "0.0.0"


DATA_ROOT = resolve_data_root()
CONFIG_PATH = os.path.join(DATA_ROOT, "config.json")
OUT_DIR = os.path.join(DATA_ROOT, "MOD")
CACHE_DIR = os.path.join(DATA_ROOT, "cache_upscaled")
OV_CACHE_DIR = os.path.join(APP_ROOT, "tools", "openvino_models", "cache")


def normalize_paths(raw: Any) -> Dict[str, Any]:
    """Normalize storage paths configuration section over DEFAULT_PATHS."""
    out = dict(DEFAULT_PATHS)
    if not isinstance(raw, dict):
        return out
    out["custom_folders"] = bool(raw.get("custom_folders", False))
    for key in ("storage_root", "cache_dir", "out_dir", "ov_cache_dir"):
        val = raw.get(key)
        out[key] = val.strip() if isinstance(val, str) else ""
    return out


def normalize_ui_prefs(raw: Any) -> Dict[str, Any]:
    """Normalize UI preferences configuration section over DEFAULT_UI_PREFS."""
    out = dict(DEFAULT_UI_PREFS)
    if not isinstance(raw, dict):
        return out
    out["minimize_to_tray"] = bool(raw.get("minimize_to_tray", DEFAULT_UI_PREFS["minimize_to_tray"]))
    out["remember_window"] = bool(raw.get("remember_window", DEFAULT_UI_PREFS["remember_window"]))
    tab = raw.get("startup_tab")
    if isinstance(tab, str) and tab in _VALID_STARTUP_TABS:
        out["startup_tab"] = tab
    return out


def _expand_abspath(path: str) -> str:
    stripped = path.strip() if isinstance(path, str) else ""
    if not stripped:
        return ""
    expanded = os.path.expandvars(stripped).strip()
    return os.path.abspath(expanded) if expanded else ""


def resolve_storage_paths(
    cfg: Optional[Dict[str, Any]],
    *,
    default_out_dir: str = OUT_DIR,
    default_cache_dir: str = CACHE_DIR,
    default_ov_cache_dir: str = OV_CACHE_DIR,
) -> Dict[str, Any]:
    """Resolve effective cache, mod output, and OpenVINO cache folders from config."""
    raw_paths = cfg.get("paths") if isinstance(cfg, dict) else None
    paths = normalize_paths(raw_paths)
    root = _expand_abspath(paths["storage_root"])
    if root:
        cache_dir = os.path.join(root, "cache_upscaled")
        out_dir = os.path.join(root, "MOD")
        ov_cache_dir = os.path.join(root, "openvino_cache")
    else:
        cache_dir = _expand_abspath(default_cache_dir) or default_cache_dir
        out_dir = _expand_abspath(default_out_dir) or default_out_dir
        ov_cache_dir = _expand_abspath(default_ov_cache_dir) or default_ov_cache_dir

    custom = bool(paths["custom_folders"])
    if custom:
        custom_cache = _expand_abspath(paths["cache_dir"])
        custom_out = _expand_abspath(paths["out_dir"])
        custom_ov = _expand_abspath(paths["ov_cache_dir"])
        if custom_cache:
            cache_dir = custom_cache
        if custom_out:
            out_dir = custom_out
        if custom_ov:
            ov_cache_dir = custom_ov

    return {
        "storage_root": root,
        "custom_folders": custom,
        "cache_dir": cache_dir,
        "attachment_cache_dir": os.path.join(cache_dir, "attachments"),
        "out_dir": out_dir,
        "ov_cache_dir": ov_cache_dir,
    }


def perf_captures_dir(cfg: Optional[Dict[str, Any]]) -> str:
    """Where battle recordings go: the storage folder from Settings, else the data folder."""
    storage = resolve_storage_paths(cfg)["storage_root"]
    return os.path.join(storage if storage and os.path.isdir(storage) else DATA_ROOT, "perf_captures")


def _scan_dir_usage(root: str) -> tuple[int, int]:
    """Safely sum file bytes and file count under root without following symlinked dirs."""
    used_bytes = 0
    file_count = 0
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            used_bytes += entry.stat(follow_symlinks=False).st_size
                            file_count += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return used_bytes, file_count


def dir_size_and_free(path: str) -> Dict[str, Any]:
    """Inspect a directory's size, file count, link status, and drive free space."""
    if not path or not isinstance(path, str) or not path.strip():
        return {
            "path": "",
            "realpath": "",
            "exists": False,
            "is_link": False,
            "used_bytes": 0,
            "file_count": 0,
            "free_bytes": None,
            "drive": "",
        }
    abs_path = _expand_abspath(path)
    realpath = os.path.realpath(abs_path)
    exists = os.path.isdir(abs_path)
    is_link = os.path.islink(abs_path) or os.path.normcase(realpath) != os.path.normcase(abs_path)
    used_bytes, file_count = _scan_dir_usage(abs_path) if exists else (0, 0)

    probe = abs_path
    while probe and not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            probe = ""
            break
        probe = parent
    free_bytes: Optional[int] = None
    if probe:
        try:
            free_bytes = int(shutil.disk_usage(probe).free)
        except OSError:
            free_bytes = None

    return {
        "path": abs_path,
        "realpath": realpath,
        "exists": exists,
        "is_link": is_link,
        "used_bytes": used_bytes,
        "file_count": file_count,
        "free_bytes": free_bytes,
        "drive": os.path.splitdrive(abs_path)[0],
    }
