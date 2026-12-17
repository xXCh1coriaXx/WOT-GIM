"""Configuration loading, validation, normalization, and patch merging."""

import copy
import hashlib
import json
from typing import Any, Dict, List

from textures.scripts.wot_discovery import (
    CONFIG_IO_LOCK as CONFIG_IO_LOCK,
    CAMO_ENCODINGS,
    DEFAULT_AM_MODEL,
    DEFAULT_ANM_MODEL,
    effective_camo_scale,
    normalize_defaults,
    normalize_paths,
    normalize_ui_prefs,
    scaled_dimensions,
    scan_camo_catalog,
    selected_camo_paths,
)
from textures.scripts.wot_common import tank_package_names
from unified.unified_core import (
    DEFAULT_SHADOWS_CONFIG,
    ensure_unified_config,
    normalize_shadows,
)


def _config_revision(config: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(config, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _load_canonical_config(config_path: str) -> Dict[str, Any]:
    """Load unified config and strip legacy top-level keys without injecting camo_textures."""
    cfg = ensure_unified_config(config_path)
    cfg.pop("mark_badges", None)
    return cfg


def _validate_and_normalize_config(
    cfg_data: Dict[str, Any],
    current: Dict[str, Any],
    config_path: str,
    *,
    validate_camos: bool = False,
) -> Dict[str, Any]:
    """Validate and normalize a full config dict in place, returning it."""
    del config_path
    if not isinstance(cfg_data, dict):
        raise ValueError("Expected a config object")
    tanks = cfg_data.get("tanks")
    if not isinstance(tanks, list) or not all(isinstance(entry, dict) for entry in tanks):
        raise ValueError("Tanks must be a list of objects")
    if not isinstance(cfg_data.get("game_dir"), str):
        raise ValueError("Game directory must be a string")
    for key in ("e_cores_only", "include_camos", "camo_mark_badges", "replay_cam_enabled"):
        if key in cfg_data and type(cfg_data[key]) is not bool:
            raise ValueError(f"Invalid configuration setting: {key}")
    if not isinstance(cfg_data.get("shadows", {}), dict):
        raise ValueError("Shadows must be an object")

    from textures.scripts.wot_discovery import normalize_upscaling

    if cfg_data.get("upscale_mode", "ai") not in ("ai", "light", "fast"):
        raise ValueError("Invalid upscaling mode")
    normalize_upscaling(cfg_data)
    seen_keys: set[str] = set()
    for entry in tanks:
        if entry.get("key") is not None:
            k = str(entry["key"])
            if k in seen_keys:
                raise ValueError(f"Duplicate tank key: {k}")
            seen_keys.add(k)
        am_s = entry.get("am_scale")
        if am_s is None:
            entry.pop("am_scale", None)
        elif type(am_s) is not int or am_s not in (2, 4):
            raise ValueError("Tank AM scale must be Default, 2×, or 4×")
        anm_s = entry.get("anm_scale")
        if anm_s is None:
            entry.pop("anm_scale", None)
        elif type(anm_s) is not int or anm_s not in (1, 2, 4):
            raise ValueError("Tank ANM scale must be Default, 1×, 2×, or 4×")
    tank_package_names(tanks)

    if "defaults" in cfg_data:
        raw_defs = cfg_data.get("defaults")
        if not isinstance(raw_defs, dict):
            raise ValueError("Defaults must be an object")
        for d_key, allowed in (
            ("tank_am_scale", (2, 4)),
            ("tank_anm_scale", (1, 2, 4)),
            ("camo_scale", (2, 4)),
        ):
            if d_key in raw_defs:
                d_val = raw_defs.get(d_key)
                if type(d_val) is not int or d_val not in allowed:
                    raise ValueError(f"Invalid default scale for {d_key}")
        cfg_data["defaults"] = normalize_defaults(raw_defs)
    else:
        cfg_data["defaults"] = normalize_defaults(current.get("defaults"))

    if "attachment_ids" in cfg_data:
        ids = cfg_data["attachment_ids"]
        if not isinstance(ids, list) or any(type(value) is not int or not 0 < value <= 2147483647 for value in ids):
            raise ValueError("Attachment IDs must be positive integers")
        cfg_data["attachment_ids"] = sorted(set(ids))

    if "camo_scale" in cfg_data:
        c_s = cfg_data.get("camo_scale")
        if c_s is None:
            cfg_data.pop("camo_scale", None)
        elif type(c_s) is not int or c_s not in (2, 4):
            raise ValueError("Camo scale must be Default, 2×, or 4×")

    cfg_data["am_model"] = DEFAULT_AM_MODEL
    cfg_data["anm_model"] = DEFAULT_ANM_MODEL

    shadows = normalize_shadows(cfg_data.get("shadows"))
    if type(shadows.get("atlas_scale")) is not int or shadows["atlas_scale"] not in (2, 3, 4):
        raise ValueError("Atlas scale must be 2, 3, or 4")
    for key, default in DEFAULT_SHADOWS_CONFIG.items():
        if isinstance(default, bool) and type(shadows.get(key)) is not bool:
            raise ValueError(f"Invalid shadow setting: {key}")
    cfg_data["shadows"] = shadows

    if "paths" in cfg_data:
        if not isinstance(cfg_data["paths"], dict):
            raise ValueError("Paths must be an object")
        cfg_data["paths"] = normalize_paths(cfg_data["paths"])
    elif "paths" in current:
        cfg_data["paths"] = normalize_paths(current["paths"])

    if "ui" in cfg_data:
        if not isinstance(cfg_data["ui"], dict):
            raise ValueError("UI preferences must be an object")
        cfg_data["ui"] = normalize_ui_prefs(cfg_data["ui"])
    elif "ui" in current:
        cfg_data["ui"] = normalize_ui_prefs(current["ui"])

    cfg_data.pop("mark_badges", None)

    if validate_camos:
        scale = effective_camo_scale(cfg_data)
        has_camo_list = "camo_textures" in cfg_data
        if has_camo_list:
            paths = cfg_data["camo_textures"]
            if not isinstance(paths, list) or not all(isinstance(entry, str) for entry in paths):
                raise ValueError("A list of texture paths is required")
        else:
            paths = None
        catalog = scan_camo_catalog(cfg_data["game_dir"])
        selectable = {entry for entry, camo in catalog.items() if camo.encoding in CAMO_ENCODINGS}
        if paths is not None:
            if set(paths) - (selectable | selected_camo_paths(current)):
                raise ValueError("The selection contains unavailable or unsupported camouflage textures")
            check_paths = set(paths) & selectable
        else:
            check_paths = selected_camo_paths(cfg_data) & selectable
        for entry in check_paths:
            camo = catalog[entry]
            scaled_dimensions(camo.width, camo.height, scale)
        if has_camo_list:
            cfg_data["camo_textures"] = sorted(set(paths))

    return cfg_data


_PATCH_SCALAR_KEYS = frozenset({
    "game_dir",
    "profile",
    "gpu_id",
    "e_cores_only",
    "upscale_mode",
    "compute_mode",
    "include_camos",
    "camo_mark_badges",
    "replay_cam_enabled",
    "camo_textures",
    "camo_scale",
    "attachment_ids",
})
_PATCH_DICT_KEYS = frozenset({"shadows", "defaults", "paths", "ui"})
_PATCH_FIELD_LABELS = {
    "game_dir": "Game folder",
    "profile": "VRAM streaming profile",
    "gpu_id": "GPU adapter",
    "e_cores_only": "E-cores only",
    "upscale_mode": "Upscaling mode",
    "compute_mode": "Compute mode",
    "include_camos": "Include camouflages",
    "camo_mark_badges": "Camouflage watermark badges",
    "replay_cam_enabled": "Camera Studio Mod",
    "camo_textures": "Camouflage selection",
    "camo_scale": "Camouflage upscale factor",
    "attachment_ids": "3D attachments",
    "defaults.tank_am_scale": "Default tank AM scale",
    "defaults.tank_anm_scale": "Default tank ANM scale",
    "defaults.camo_scale": "Default camo scale",
}


def _patch_label(path: str) -> str:
    if path in _PATCH_FIELD_LABELS:
        return _PATCH_FIELD_LABELS[path]
    if "." in path:
        section, sub = path.split(".", 1)
        return f"{section.capitalize()}: {sub.replace('_', ' ').title()}"
    return path.replace("_", " ").title()


def _strict_equal(a: Any, b: Any) -> bool:
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_strict_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return set(a) == set(b) and all(_strict_equal(a[k], b[k]) for k in a)
    return a == b


def _normalize_patch_cmp_value(key: str, val: Any) -> Any:
    if key in ("camo_textures", "attachment_ids", "include_skins_chassis") and isinstance(val, list):
        if all(isinstance(x, str) for x in val):
            return sorted(set(val))
        if all(type(x) is int for x in val):
            return sorted(set(val))
    return val


def _patch_values_equal(key: str, a: Any, b: Any) -> bool:
    return _strict_equal(
        _normalize_patch_cmp_value(key, a),
        _normalize_patch_cmp_value(key, b),
    )


def _tank_dicts_equal(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    for k in set(a) | set(b):
        if not _patch_values_equal(k, a.get(k), b.get(k)):
            return False
    return True


def _merge_config_patch(
    disk: Dict[str, Any],
    payload: Dict[str, Any],
) -> tuple[Dict[str, Any], List[Dict[str, Any]], bool, bool]:
    """Perform stateless 3-way merge of a PATCH /api/config payload onto disk config."""
    base_revision = payload.get("base_revision")
    if not isinstance(base_revision, str) or not base_revision:
        raise ValueError("base_revision is required")
    base = payload.get("base", {})
    if "base" in payload and not isinstance(base, dict):
        raise ValueError("base must be an object")
    patch = payload.get("patch", {})
    if not isinstance(patch, dict):
        raise ValueError("patch must be an object")
    tanks_patch = payload.get("tanks_patch", {})
    if not isinstance(tanks_patch, dict):
        raise ValueError("tanks_patch must be an object")
    for k, v in tanks_patch.items():
        if not isinstance(k, str) or not k or not isinstance(v, dict):
            raise ValueError("Invalid tanks_patch entry")
    tanks_add = payload.get("tanks_add", [])
    if not isinstance(tanks_add, list) or any(not isinstance(item, dict) for item in tanks_add):
        raise ValueError("tanks_add must be a list of objects")
    tanks_remove = payload.get("tanks_remove", [])
    if not isinstance(tanks_remove, list) or any(not isinstance(k, str) or not k for k in tanks_remove):
        raise ValueError("tanks_remove must be a list of tank keys")
    force = payload.get("force", False)
    if type(force) is not bool:
        raise ValueError("force must be a boolean")

    disk_rev = _config_revision(disk)
    diverged = base_revision != disk_rev
    # Overwrite covers only the revision shown in the conflict dialog. If
    # another writer saved again, merge normally and surface new conflicts.
    force = force and not diverged
    candidate = copy.deepcopy(disk)
    conflicts: List[Dict[str, Any]] = []

    for k, new_val in patch.items():
        if k in _PATCH_SCALAR_KEYS:
            if diverged:
                disk_val = disk.get(k)
                base_val = base.get(k)
                if not _patch_values_equal(k, disk_val, base_val) and not _patch_values_equal(k, disk_val, new_val):
                    conflicts.append({"path": k, "label": _patch_label(k), "yours": new_val, "disk": disk_val})
            if k == "camo_scale" and new_val is None:
                candidate.pop("camo_scale", None)
            else:
                candidate[k] = copy.deepcopy(new_val)
        elif k in _PATCH_DICT_KEYS:
            if not isinstance(new_val, dict):
                raise ValueError(f"{k} patch must be an object")
            disk_sub = disk.get(k) if isinstance(disk.get(k), dict) else {}
            base_sub = base.get(k) if isinstance(base.get(k), dict) else {}
            cand_sub = candidate.get(k)
            if not isinstance(cand_sub, dict):
                cand_sub = {}
                candidate[k] = cand_sub
            for sub_k, new_sub_v in new_val.items():
                if diverged:
                    disk_v = disk_sub.get(sub_k)
                    base_v = base_sub.get(sub_k)
                    field_path = f"{k}.{sub_k}"
                    if not _patch_values_equal(field_path, disk_v, base_v) and not _patch_values_equal(field_path, disk_v, new_sub_v):
                        conflicts.append({
                            "path": field_path,
                            "label": _patch_label(field_path),
                            "yours": new_sub_v,
                            "disk": disk_v,
                        })
                cand_sub[sub_k] = copy.deepcopy(new_sub_v)
        else:
            raise ValueError(f"Unsupported patch key: {k}")

    disk_tanks = disk.get("tanks") if isinstance(disk.get("tanks"), list) else []
    disk_by_key = {str(t["key"]): t for t in disk_tanks if isinstance(t, dict) and t.get("key") is not None}
    if "tanks_by_key" in base:
        if not isinstance(base["tanks_by_key"], dict):
            raise ValueError("base.tanks_by_key must be an object")
        base_by_key = {str(k): v for k, v in base["tanks_by_key"].items() if isinstance(v, dict)}
    elif "tanks" in base:
        if not isinstance(base["tanks"], list):
            raise ValueError("base.tanks must be a list")
        base_by_key = {str(t["key"]): t for t in base["tanks"] if isinstance(t, dict) and t.get("key") is not None}
    else:
        base_by_key = {}

    cand_tanks = candidate.get("tanks")
    if not isinstance(cand_tanks, list):
        cand_tanks = []
        candidate["tanks"] = cand_tanks
    cand_by_key = {str(t["key"]): t for t in cand_tanks if isinstance(t, dict) and t.get("key") is not None}

    for key, fields in tanks_patch.items():
        if key not in disk_by_key:
            if diverged or force:
                # Never skip a requested edit: the vehicle is gone, so say so.
                conflicts.append({"path": f"tanks.{key}", "label": f"Vehicle {key}", "yours": fields, "disk": None})
            else:
                raise ValueError(f"Unknown tank key: {key}")
            continue
        disk_tank = disk_by_key[key]
        base_tank = base_by_key.get(key, {})
        cand_tank = cand_by_key[key]
        for fk, fv in fields.items():
            if diverged:
                disk_v = disk_tank.get(fk)
                base_v = base_tank.get(fk)
                if not _patch_values_equal(fk, disk_v, base_v) and not _patch_values_equal(fk, disk_v, fv):
                    conflicts.append({
                        "path": f"tanks.{key}.{fk}",
                        "label": f"Vehicle {key}: {fk}",
                        "yours": fv,
                        "disk": disk_v,
                    })
            if fk in ("am_scale", "anm_scale") and fv is None:
                cand_tank.pop(fk, None)
            else:
                cand_tank[fk] = copy.deepcopy(fv)

    for added in tanks_add:
        key = added.get("key")
        if not isinstance(key, str) or not key:
            raise ValueError("Added tank must have a string key")
        added_copy = copy.deepcopy(added)
        if key in disk_by_key:
            if not _tank_dicts_equal(disk_by_key[key], added_copy) and not force:
                conflicts.append({
                    "path": f"tanks.{key}",
                    "label": f"Vehicle {key}",
                    "yours": added,
                    "disk": disk_by_key[key],
                })
                continue
            for idx, existing in enumerate(cand_tanks):
                if isinstance(existing, dict) and str(existing.get("key")) == key:
                    cand_tanks[idx] = added_copy
                    cand_by_key[key] = added_copy
                    break
        else:
            if key in cand_by_key:
                raise ValueError(f"Duplicate tank key: {key}")
            cand_tanks.append(added_copy)
            cand_by_key[key] = added_copy

    remove_set: set[str] = set()
    for key in tanks_remove:
        if key in disk_by_key:
            disk_tank = disk_by_key[key]
            base_tank = base_by_key.get(key)
            if diverged:
                if base_tank is None or not _tank_dicts_equal(disk_tank, base_tank):
                    conflicts.append({
                        "path": f"tanks.{key}",
                        "label": f"Vehicle {key}",
                        "yours": None,
                        "disk": disk_tank,
                    })
                    continue
            remove_set.add(key)
    if remove_set:
        candidate["tanks"] = [
            t for t in cand_tanks
            if not (isinstance(t, dict) and str(t.get("key")) in remove_set)
        ]

    camos_touched = (
        ("camo_textures" in patch)
        or ("camo_scale" in patch)
        or (isinstance(patch.get("defaults"), dict) and "camo_scale" in patch["defaults"])
    )
    return candidate, conflicts, camos_touched, diverged
