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
from typing import Any

APP_ROOT = str(Path(__file__).resolve().parents[2])
INSTALL_MARKER = os.path.join(APP_ROOT, "install.json")
DATA_DIR_ENV = "WOT_GIM_DATA_DIR"

DEFAULT_PATHS: dict[str, Any] = {
    "storage_root": "",
    "custom_folders": False,
    "cache_dir": "",
    "out_dir": "",
}
DEFAULT_UI_PREFS: dict[str, Any] = {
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


def is_lite() -> bool:
    """True for WOT G.I.M Lite: no garage, no texture upscaling.

    installer/build_installer.py writes EDITION next to VERSION; without it this is the full app.
    """
    try:
        with open(os.path.join(APP_ROOT, "EDITION"), "r", encoding="utf-8") as fh:
            return fh.read().strip() == "lite"
    except OSError:
        return False


def edition_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """The config a job should act on. Lite never builds texture packs, even for a data folder
    that lists tanks, and leaves the saved list alone."""
    if not is_lite():
        return cfg
    return {**cfg, "tanks": [], "include_camos": False, "attachment_ids": []}


DATA_ROOT = resolve_data_root()
CONFIG_PATH = os.path.join(DATA_ROOT, "config.json")
OUT_DIR = os.path.join(DATA_ROOT, "MOD")
CACHE_DIR = os.path.join(DATA_ROOT, "cache_upscaled")


def normalize_paths(raw: Any) -> dict[str, Any]:
    """Normalize storage paths configuration section over DEFAULT_PATHS."""
    out = dict(DEFAULT_PATHS)
    if not isinstance(raw, dict):
        return out
    out["custom_folders"] = bool(raw.get("custom_folders", False))
    for key in ("storage_root", "cache_dir", "out_dir"):
        val = raw.get(key)
        out[key] = val.strip() if isinstance(val, str) else ""
    return out


def normalize_ui_prefs(raw: Any) -> dict[str, Any]:
    """Normalize UI preferences configuration section over DEFAULT_UI_PREFS."""
    out = dict(DEFAULT_UI_PREFS)
    if not isinstance(raw, dict):
        return out
    out["minimize_to_tray"] = bool(raw.get("minimize_to_tray", DEFAULT_UI_PREFS["minimize_to_tray"]))
    out["remember_window"] = bool(raw.get("remember_window", DEFAULT_UI_PREFS["remember_window"]))
    tab = raw.get("startup_tab")
    if isinstance(tab, str) and tab in _VALID_STARTUP_TABS:
        out["startup_tab"] = tab
    if raw.get("developer_mode") is True:
        out["developer_mode"] = True
    return out


def is_developer_mode(cfg: dict[str, Any] | None = None) -> bool:
    """Only an explicit saved boolean enables developer operations."""
    ui = cfg.get("ui") if isinstance(cfg, dict) else None
    return bool(isinstance(ui, dict) and ui.get("developer_mode") is True)


def _expand_abspath(path: str) -> str:
    stripped = path.strip() if isinstance(path, str) else ""
    if not stripped:
        return ""
    expanded = os.path.expandvars(stripped).strip()
    return os.path.abspath(expanded) if expanded else ""


def resolve_storage_paths(
    cfg: dict[str, Any] | None,
    *,
    default_out_dir: str = OUT_DIR,
    default_cache_dir: str = CACHE_DIR,
) -> dict[str, Any]:
    """Resolve effective cache and mod output folders from config."""
    raw_paths = cfg.get("paths") if isinstance(cfg, dict) else None
    paths = normalize_paths(raw_paths)
    root = _expand_abspath(paths["storage_root"])
    if root:
        cache_dir = os.path.join(root, "cache_upscaled")
        out_dir = os.path.join(root, "MOD")
    else:
        cache_dir = _expand_abspath(default_cache_dir) or default_cache_dir
        out_dir = _expand_abspath(default_out_dir) or default_out_dir

    custom = bool(paths["custom_folders"])
    if custom:
        custom_cache = _expand_abspath(paths["cache_dir"])
        custom_out = _expand_abspath(paths["out_dir"])
        if custom_cache:
            cache_dir = custom_cache
        if custom_out:
            out_dir = custom_out

    return {
        "storage_root": root,
        "custom_folders": custom,
        "cache_dir": cache_dir,
        "attachment_cache_dir": os.path.join(cache_dir, "attachments"),
        "out_dir": out_dir,
    }


def runtime_paths(cfg: dict[str, Any] | None) -> dict[str, Any]:
    """Resolve storage paths for worker/runtime execution."""
    return resolve_storage_paths(cfg, default_out_dir=OUT_DIR, default_cache_dir=CACHE_DIR)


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


def long_path(path: str) -> str:
    """Expand 8.3 short names (RUNNER~1) without following links."""
    if os.name != "nt" or "~" not in path:
        return path
    import ctypes

    buf = ctypes.create_unicode_buffer(32768)
    return buf.value if ctypes.windll.kernel32.GetLongPathNameW(path, buf, len(buf)) else path


def dir_size_and_free(path: str) -> dict[str, Any]:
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
    is_link = os.path.islink(abs_path) or os.path.normcase(realpath) != os.path.normcase(long_path(abs_path))
    used_bytes, file_count = _scan_dir_usage(abs_path) if exists else (0, 0)

    probe = abs_path
    while probe and not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            probe = ""
            break
        probe = parent
    free_bytes: int | None = None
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
