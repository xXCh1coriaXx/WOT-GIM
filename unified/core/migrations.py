"""Ordered, idempotent configuration schema migrations with one-time backups."""

from __future__ import annotations

import copy
import json
import os
import tempfile
from typing import Any, Callable, Dict, Optional, Tuple

from textures.scripts import app_paths, wot_common
from unified.core.errors import ConfigVersionError, ValidationError
from unified.core.schema import (
    CURRENT_SCHEMA_VERSION,
    DEFAULT_AM_MODEL,
    DEFAULT_ANM_MODEL,
    DEFAULT_SCALES,
    DEFAULT_SHADOWS_CONFIG,
    FAST_MODE_DEFAULTS,
    LEGACY_CPU_COMPUTE_MODES,
    NATIVE_FEATURE_KEYS,
    SCALE_CHOICES,
    UPSCALE_MODES,
)


def _normalize_shadows_dict(raw: Any) -> Dict[str, Any]:
    shadows = dict(DEFAULT_SHADOWS_CONFIG)
    if isinstance(raw, dict):
        shadows.update((key, raw[key]) for key in DEFAULT_SHADOWS_CONFIG if key in raw)
        # Old proxy INIs implicitly enabled focus whenever the atlas was installed.
        if "sniper_shadow_focus" not in raw:
            shadows["sniper_shadow_focus"] = bool(shadows["universal_atlas"])
        if "screen_space_reflections" not in raw:
            shadows["screen_space_reflections"] = shadows["dynamic_shadows"]
        # One reflections switch replaced two: either of the old ones keeps it on.
        if raw.get("ssr_v2"):
            shadows["screen_space_reflections"] = True
        # SSR v2.7 runs in the proxy, so it needs the atlas option; without it the switch means Extended SSR.
        shadows["ssr_v2"] = bool(shadows["screen_space_reflections"] and shadows["universal_atlas"])
        shadows["ssr_v3"] = bool(shadows.get("ssr_v3") and shadows["ssr_v2"])
        if raw.get("profile") == "stock":
            shadows.update(dict.fromkeys(NATIVE_FEATURE_KEYS, False))
    return shadows


def _normalize_defaults_dict(raw: Any, upscale_mode: str = "ai") -> Dict[str, int]:
    out = dict(DEFAULT_SCALES)
    if upscale_mode == "fast":
        out.update(FAST_MODE_DEFAULTS)
    if not isinstance(raw, dict):
        return out
    for key, allowed in SCALE_CHOICES.items():
        val = raw.get(key)
        if type(val) is int and val in allowed:
            out[key] = val
    return out


def _normalize_upscaling_dict(cfg: Dict[str, Any]) -> None:
    cfg.pop("use_npu", None)
    raw_cm = cfg.get("compute_mode")
    if raw_cm in LEGACY_CPU_COMPUTE_MODES:
        cfg["compute_mode"] = "cpu"
    elif raw_cm == "gpu":
        cfg["compute_mode"] = "gpu"
    else:
        cfg["compute_mode"] = "auto"
    if cfg.get("upscale_mode") not in UPSCALE_MODES:
        cfg["upscale_mode"] = "ai"


def _migrate_v0_to_v1(cfg: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(cfg)
    out.pop("mark_badges", None)
    _normalize_upscaling_dict(out)

    raw_defaults = cfg.get("defaults")
    out["defaults"] = _normalize_defaults_dict(raw_defaults, out["upscale_mode"])
    out["am_model"] = DEFAULT_AM_MODEL
    out["anm_model"] = DEFAULT_ANM_MODEL
    out["shadows"] = _normalize_shadows_dict(out.get("shadows"))

    if not isinstance(out.get("game_dir"), str) or not out.get("game_dir"):
        from textures.scripts.wot_locate import FALLBACK_GAME_DIR

        out["game_dir"] = FALLBACK_GAME_DIR
    if not isinstance(out.get("profile"), str) or not out.get("profile"):
        out["profile"] = "stock"
    if "gpu_id" not in out or type(out.get("gpu_id")) is not int:
        out["gpu_id"] = 0
    if "e_cores_only" not in out or type(out.get("e_cores_only")) is not bool:
        out["e_cores_only"] = True
    if "include_camos" not in out or type(out.get("include_camos")) is not bool:
        out["include_camos"] = True

    tanks = out.get("tanks")
    if not isinstance(tanks, list):
        out["tanks"] = []
    else:
        norm_tanks = []
        for t in tanks:
            if isinstance(t, dict) and t.get("key") and "wotmod" in t:
                norm_tanks.append({**t, "wotmod": wot_common.normalize_tank_wotmod(t["key"], t.get("wotmod"))})
            else:
                norm_tanks.append(t)
        wot_common.tank_package_names(norm_tanks)
        out["tanks"] = norm_tanks

    if "paths" in out:
        out["paths"] = app_paths.normalize_paths(out.get("paths"))
    if "ui" in out:
        out["ui"] = app_paths.normalize_ui_prefs(out.get("ui"))

    out["schema_version"] = 1
    return out


MIGRATIONS: Dict[int, Callable[[Dict[str, Any]], Dict[str, Any]]] = {
    0: _migrate_v0_to_v1,
}


def migrate_config_dict(raw: Any) -> Tuple[Dict[str, Any], bool, int]:
    """Migrate a raw config dict to CURRENT_SCHEMA_VERSION.

    Returns (migrated_dict, did_migrate, from_version).
    """
    if not isinstance(raw, dict):
        raise ValidationError("config.json must contain a JSON object")

    raw_ver = raw.get("schema_version", 0)
    if type(raw_ver) is not int or raw_ver < 0:
        raise ValidationError(f"Invalid config schema_version: {raw_ver!r}")
    if raw_ver > CURRENT_SCHEMA_VERSION:
        raise ConfigVersionError(
            f"Config schema_version {raw_ver} is newer than supported version {CURRENT_SCHEMA_VERSION}",
            details={"found": raw_ver, "supported": CURRENT_SCHEMA_VERSION},
        )

    cur = copy.deepcopy(raw)
    did_migrate = False
    ver = raw_ver
    while ver < CURRENT_SCHEMA_VERSION:
        fn = MIGRATIONS.get(ver)
        if fn is None:
            raise ConfigVersionError(
                f"No migration path from config schema_version {ver}",
                details={"found": ver, "supported": CURRENT_SCHEMA_VERSION},
            )
        cur = fn(cur)
        ver += 1
        did_migrate = True

    if not did_migrate:
        cur = _migrate_v0_to_v1(cur)

    return cur, did_migrate, raw_ver


def _atomic_write_json(path: str, data: Dict[str, Any]) -> None:
    abs_path = os.path.abspath(path)
    parent = os.path.dirname(abs_path)
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".cfg_", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, abs_path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def backup_config_file(config_path: str, from_version: int) -> Optional[str]:
    """Write a one-time sibling backup `<stem>.v<N>.bak.json` if it does not already exist."""
    abs_path = os.path.abspath(config_path)
    if not os.path.isfile(abs_path):
        return None
    root, _ext = os.path.splitext(abs_path)
    bak_path = f"{root}.v{from_version}.bak.json"
    if os.path.exists(bak_path):
        return bak_path
    with open(abs_path, "rb") as src:
        raw_bytes = src.read()
    parent = os.path.dirname(bak_path)
    fd, tmp_path = tempfile.mkstemp(prefix=".cfgbak_", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "wb") as dst:
            dst.write(raw_bytes)
            dst.flush()
            os.fsync(dst.fileno())
        os.replace(tmp_path, bak_path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise
    return bak_path


def load_and_migrate_config(config_path: str, *, persist_migration: bool = True) -> Dict[str, Any]:
    """Load config.json, creating first-run defaults if missing, or migrating older schemas."""
    from textures.scripts.wot_discovery import CONFIG_IO_LOCK, first_run_config, save_config

    with CONFIG_IO_LOCK:
        if not os.path.isfile(config_path):
            fresh = first_run_config()
            fresh["schema_version"] = CURRENT_SCHEMA_VERSION
            fresh["shadows"] = dict(DEFAULT_SHADOWS_CONFIG)
            return save_config(fresh, config_path)

        with open(config_path, "r", encoding="utf-8-sig") as fh:
            loaded = json.load(fh)

        migrated, did_migrate, from_ver = migrate_config_dict(loaded)
        if did_migrate and persist_migration:
            backup_config_file(config_path, from_ver)
            _atomic_write_json(config_path, migrated)
        return migrated
