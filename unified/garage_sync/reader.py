"""Read and match Hangar garage snapshots against client vehicle/camouflage catalogs."""

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_TEXTURES_SCRIPTS = os.path.join(_REPO_ROOT, "textures", "scripts")
if _TEXTURES_SCRIPTS not in sys.path:
    sys.path.insert(0, _TEXTURES_SCRIPTS)

from wot_discovery import detect_client_paths, scan_camo_catalog  # noqa: E402

DEFAULT_GARAGE_SNAPSHOT_PATH = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
    "WOT-GIM",
    "garage_snapshot.json",
)


def _resolve_snapshot_path(snapshot_path: Optional[str] = None) -> str:
    if snapshot_path:
        return snapshot_path
    env_path = os.environ.get("WOT_GIM_GARAGE_SNAPSHOT")
    if env_path:
        return env_path
    return DEFAULT_GARAGE_SNAPSHOT_PATH


def load_garage_snapshot(snapshot_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Safely load garage_snapshot.json; return None if missing or invalid."""
    path = _resolve_snapshot_path(snapshot_path)
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("vehicles"), list):
        return None
    return data


def _camo_lookup(game_dir: str) -> Dict[str, str]:
    """Build case-insensitive texture-path -> canonical CamoTexture.entry lookup."""
    if not game_dir or not detect_client_paths(game_dir).get("valid"):
        return {}
    catalog = scan_camo_catalog(game_dir)
    lookup: Dict[str, str] = {}
    for entry, camo in catalog.items():
        for candidate in (entry, camo.source, *(camo.aliases or ())):
            norm = str(candidate or "").replace("\\", "/").lstrip("/").lower()
            if not norm:
                continue
            lookup.setdefault(norm, entry)
            if norm.endswith("_hd.dds"):
                lookup.setdefault(norm[:-7] + ".dds", entry)
            elif norm.endswith(".dds"):
                lookup.setdefault(norm[:-4] + "_hd.dds", entry)
    return lookup


def match_garage_snapshot(game_dir: str, snapshot_path: Optional[str] = None) -> Dict[str, Any]:
    """Match a Hangar garage snapshot against the client's camouflage & style catalogs."""
    snap = load_garage_snapshot(snapshot_path)
    if snap is None:
        return {
            "available": False,
            "updated_at": None,
            "vehicle_count": 0,
            "vehicles": {},
            "equipped_camos": {},
            "equipped_camo_entries": [],
            "missing_equipped_camos": [],
        }

    camo_map = _camo_lookup(game_dir)
    vehicles_out: Dict[str, Dict[str, Any]] = {}
    equipped_camos: Dict[str, set[str]] = {}
    missing_camos: set[str] = set()

    for raw in snap["vehicles"]:
        if not isinstance(raw, dict):
            continue
        vdir = str(raw.get("vehicle_dir") or "").strip()
        if not vdir:
            continue
        display_name = str(raw.get("display_name") or vdir).strip()
        tier = int(raw.get("tier") or 0)

        styles: List[Dict[str, Any]] = []
        skin_dirs: List[str] = []
        seen_skins: set[str] = set()
        for st in raw.get("styles") or ():
            if not isinstance(st, dict):
                continue
            models_set = str(st.get("models_set") or "").strip()
            is_3d = bool(st.get("is_3d", False) or models_set)
            styles.append({
                "id": int(st.get("id") or 0),
                "name": str(st.get("name") or models_set or "Style"),
                "is_3d": is_3d,
                "models_set": models_set,
            })
            if is_3d and models_set and models_set not in seen_skins:
                seen_skins.add(models_set)
                skin_dirs.append(models_set)

        veh_camos: List[Dict[str, str]] = []
        seen_entries: set[str] = set()
        for c in raw.get("camos") or ():
            if not isinstance(c, dict):
                continue
            raw_tex = str(c.get("texture") or "").replace("\\", "/").lstrip("/")
            if not raw_tex:
                continue
            canonical = camo_map.get(raw_tex.lower())
            if canonical is None:
                missing_camos.add(raw_tex)
                continue
            equipped_camos.setdefault(canonical, set()).add(display_name)
            if canonical not in seen_entries:
                seen_entries.add(canonical)
                veh_camos.append({
                    "entry": canonical,
                    "name": str(c.get("name") or Path(canonical).stem),
                })

        vehicles_out[vdir] = {
            "in_garage": True,
            "display_name": display_name,
            "tier": tier,
            "styles": styles,
            "skin_dirs": skin_dirs,
            "camos": veh_camos,
        }

    return {
        "available": True,
        "updated_at": snap.get("updated_at"),
        "vehicle_count": len(vehicles_out),
        "vehicles": vehicles_out,
        "equipped_camos": {k: sorted(v) for k, v in sorted(equipped_camos.items())},
        "equipped_camo_entries": sorted(equipped_camos.keys()),
        "missing_equipped_camos": sorted(missing_camos),
    }
