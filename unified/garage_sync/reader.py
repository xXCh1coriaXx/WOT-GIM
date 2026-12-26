"""Read and match Hangar garage snapshots against client vehicle/camouflage catalogs."""

import json
import os
import re
import struct
import time
import zipfile
from pathlib import Path
from typing import Any

from textures.scripts import wot_common
from textures.scripts.wot_discovery import detect_client_paths, scan_camo_catalog  # noqa: E402
from .attachments import resolve_attachment_assets

STALE_SNAPSHOT_SECONDS = 90 * 24 * 60 * 60
FUTURE_CLOCK_SKEW_SECONDS = 24 * 60 * 60
_INVALID_ACCOUNT_IDS = frozenset({"", "0", "none", "null", "unknown", "nan"})
_ACCOUNT_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")

DEFAULT_GARAGE_SNAPSHOT_PATH = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
    "WOT-GIM",
    "garage_snapshot.json",
)


def _resolve_snapshot_path(snapshot_path: str | None = None) -> str:
    if snapshot_path:
        return snapshot_path
    env_path = os.environ.get("WOT_GIM_GARAGE_SNAPSHOT")
    if env_path:
        return env_path
    return DEFAULT_GARAGE_SNAPSHOT_PATH


def parse_account_identity(data: dict[str, Any] | None) -> dict[str, Any]:
    """Validate non-secret EU account identity from a garage snapshot."""
    if not isinstance(data, dict):
        return {
            "reliable": False,
            "status": "missing",
            "account_id": "",
            "raw_id": "",
            "realm": "",
            "name": "",
            "reason": "No account identity in snapshot.",
        }
    account_obj = data.get("account") if isinstance(data.get("account"), dict) else {}
    raw_id = str(data.get("account_id") if data.get("account_id") is not None else account_obj.get("id") or "").strip()
    raw_realm = str(data.get("account_realm") if data.get("account_realm") is not None else account_obj.get("realm") or "").strip().upper()
    raw_name = str(data.get("account_name") if data.get("account_name") is not None else account_obj.get("name") or "").strip()[:64]
    if raw_id.lower() in _INVALID_ACCOUNT_IDS or not _ACCOUNT_ID_RE.match(raw_id):
        return {
            "reliable": False,
            "status": "missing",
            "account_id": "",
            "raw_id": "",
            "realm": raw_realm,
            "name": raw_name,
            "reason": "Snapshot lacks a reliable account ID.",
        }
    if not raw_realm:
        return {
            "reliable": False,
            "status": "missing_realm",
            "account_id": "",
            "raw_id": raw_id,
            "realm": "",
            "name": raw_name,
            "reason": "Snapshot does not specify the World of Tanks region (EU required).",
        }
    if raw_realm != "EU":
        return {
            "reliable": False,
            "status": "unsupported_region",
            "account_id": "",
            "raw_id": raw_id,
            "realm": raw_realm,
            "name": raw_name,
            "reason": f"Region {raw_realm} is unsupported. Automation supports World of Tanks EU only.",
        }
    norm_id = raw_id.lower()
    canonical_id = norm_id if norm_id.startswith("eu:") else f"eu:{norm_id}"
    return {
        "reliable": True,
        "status": "reliable",
        "account_id": canonical_id,
        "raw_id": raw_id,
        "realm": "EU",
        "name": raw_name,
        "reason": "",
    }


def _snapshot_staleness(updated_at: Any, now: int | None = None) -> tuple[bool, str]:
    if isinstance(updated_at, bool) or not isinstance(updated_at, (int, float)) or updated_at <= 0:
        return True, "Snapshot has no valid timestamp."
    ts = int(updated_at)
    cur = int(time.time() if now is None else now)
    if ts > cur + FUTURE_CLOCK_SKEW_SECONDS:
        return True, "Snapshot timestamp is in the future."
    if cur - ts > STALE_SNAPSHOT_SECONDS:
        return True, "Snapshot is older than 90 days."
    return False, ""


def load_garage_snapshot_status(snapshot_path: str | None = None) -> tuple[dict[str, Any] | None, str]:
    """Return (snapshot, status) where status is 'ok' | 'missing' | 'corrupt'."""
    path = _resolve_snapshot_path(snapshot_path)
    if not path or not os.path.isfile(path):
        return None, "missing"
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, RecursionError):
        return None, "corrupt"
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("vehicles"), list):
        return None, "corrupt"
    return data, "ok"


def load_garage_snapshot(snapshot_path: str | None = None) -> dict[str, Any] | None:
    """Safely load garage_snapshot.json; return None if missing or invalid."""
    data, _ = load_garage_snapshot_status(snapshot_path)
    return data


def equipped_styles() -> dict[str, set[str]]:
    """Read the equipped model sets across seasons without scanning game packages."""
    snapshot = load_garage_snapshot()
    if not snapshot:
        return {}
    return {
        vehicle["vehicle_dir"].strip(): {
            style["models_set"].strip().lower()
            for style in _records(vehicle.get("styles"))
            if isinstance(style, dict) and isinstance(style.get("models_set"), str) and style["models_set"].strip()
        }
        for vehicle in snapshot["vehicles"]
        if isinstance(vehicle, dict) and isinstance(vehicle.get("vehicle_dir"), str)
    }


_STYLE_CATALOG_MEM: dict[tuple[str, str, int, int], dict[int, dict[str, str]]] = {}


def _read_mo_catalog(path: Path) -> dict[str, str]:
    try:
        raw = path.read_bytes()
    except OSError:
        return {}
    if len(raw) < 28:
        return {}
    (magic,) = struct.unpack_from("<I", raw, 0)
    if magic == 0x950412DE:
        endian = "<"
    elif magic == 0xDE120495:
        endian = ">"
    else:
        return {}
    _rev, count, orig_off, trans_off = struct.unpack_from(endian + "IIII", raw, 4)
    if orig_off + count * 8 > len(raw) or trans_off + count * 8 > len(raw):
        return {}
    catalog: dict[str, str] = {}
    for i in range(count):
        ol, oo = struct.unpack_from(endian + "II", raw, orig_off + i * 8)
        tl, to = struct.unpack_from(endian + "II", raw, trans_off + i * 8)
        if oo + ol > len(raw) or to + tl > len(raw):
            continue
        key = raw[oo:oo + ol].decode("utf-8", "replace")
        val = raw[to:to + tl].decode("utf-8", "replace")
        catalog[key] = val
    return catalog


def scan_style_catalog(game_dir: str) -> dict[int, dict[str, str]]:
    """Read style ID -> {name, models_set} from scripts.pkg + lc_messages/*.mo (EU/base files)."""
    if not game_dir:
        return {}
    info = detect_client_paths(game_dir)
    if not info.get("valid"):
        return {}
    scripts_pkg = Path(game_dir) / "res" / "packages" / "scripts.pkg"
    try:
        st = scripts_pkg.stat()
    except OSError:
        return {}
    cache_key = (os.path.normcase(os.path.abspath(game_dir)), str(info.get("version") or ""), st.st_size, st.st_mtime_ns)
    hit = _STYLE_CATALOG_MEM.get(cache_key)
    if hit is not None:
        return hit

    lc_dir = Path(game_dir) / "res" / "text" / "lc_messages"
    mo_cache: dict[str, dict[str, str]] = {}
    styles: dict[int, dict[str, str]] = {}
    try:
        with zipfile.ZipFile(scripts_pkg, "r") as zf:
            xml_names = sorted(
                n for n in zf.namelist()
                if n.startswith("scripts/item_defs/customization/styles/") and n.endswith(".xml")
            )
            for name in xml_names:
                base = name.rsplit("/", 1)[-1].lower()
                if base.endswith(("_cn.xml", "_ru.xml", "_noneu.xml")):
                    continue
                try:
                    root = wot_common.decode_packed_xml(zf.read(name))
                except Exception:
                    continue
                for group in root.children:
                    if group.name != "itemGroup":
                        continue
                    for node in group.children:
                        if node.name != "style":
                            continue
                        sid = 0
                        user_str = ""
                        models_set = ""
                        for child in node.children:
                            if child.name == "id":
                                sid = _attachment_id(child.value)
                            elif child.name == "userString":
                                user_str = str(child.value or "").strip()
                            elif child.name == "modelsSet":
                                models_set = str(child.value or "").strip()
                        if sid <= 0:
                            continue
                        label = ""
                        if user_str.startswith("#") and ":" in user_str:
                            domain, msg = user_str[1:].split(":", 1)
                            if all(ch.isalnum() or ch in "_." for ch in domain):
                                if domain not in mo_cache:
                                    mo_cache[domain] = _read_mo_catalog(lc_dir / f"{domain}.mo")
                                tr = mo_cache[domain].get(msg, "")
                                if tr and tr != msg:
                                    label = tr.strip()
                        elif user_str and not user_str.startswith("#"):
                            label = user_str
                        if label or models_set:
                            styles.setdefault(sid, {"name": label, "models_set": models_set})
    except (OSError, zipfile.BadZipFile):
        return {}

    if len(_STYLE_CATALOG_MEM) > 2:
        _STYLE_CATALOG_MEM.clear()
    _STYLE_CATALOG_MEM[cache_key] = styles
    return styles


def _camo_lookup(game_dir: str) -> dict[str, str]:
    """Build case-insensitive texture-path -> canonical CamoTexture.entry lookup."""
    if not game_dir or not detect_client_paths(game_dir).get("valid"):
        return {}
    catalog = scan_camo_catalog(game_dir)
    lookup: dict[str, str] = {}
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


def match_garage_snapshot(game_dir: str, snapshot_path: str | None = None) -> dict[str, Any]:
    """Match a Hangar garage snapshot against the client's camouflage & style catalogs."""
    snap, snap_status = load_garage_snapshot_status(snapshot_path)
    if snap is None:
        return {
            "available": False,
            "snapshot_status": snap_status,
            "ownership_state": "unknown",
            "stale": False,
            "stale_reason": "",
            "account": parse_account_identity(None),
            "attachments_available": False,
            "updated_at": None,
            "vehicle_count": 0,
            "vehicles": {},
            "equipped_camos": {},
            "equipped_camo_entries": [],
            "missing_equipped_camos": [],
        }

    identity = parse_account_identity(snap)
    stale, stale_reason = _snapshot_staleness(snap.get("updated_at"))
    snap_style_format = _attachment_id(snap.get("style_format"))
    camo_map = None
    style_map = None

    def attachments_for(vehicle):
        return {_attachment_id(item.get("id")): item for item in _records(vehicle.get("attachments"))
                if isinstance(item, dict)}

    vehicle_attachments = {index: attachments_for(vehicle) for index, vehicle in enumerate(snap["vehicles"])
                           if isinstance(vehicle, dict)}
    attachment_catalog = resolve_attachment_assets(
        game_dir, {item_id for attached in vehicle_attachments.values() for item_id in attached if item_id},
    )
    vehicles_out: dict[str, dict[str, Any]] = {}
    equipped_camos: dict[str, set[str]] = {}
    missing_camos: set[str] = set()

    for index, raw in enumerate(snap["vehicles"]):
        if not isinstance(raw, dict):
            continue
        vdir = str(raw.get("vehicle_dir") or "").strip()
        if not vdir:
            continue
        display_name = str(raw.get("display_name") or vdir).strip()
        tier = _attachment_id(raw.get("tier"))

        existing = vehicles_out.get(vdir)
        styles: list[dict[str, Any]] = list(existing["styles"]) if existing else []
        seen_style_keys: set[tuple[int, str]] = {(int(s["id"]), str(s["models_set"])) for s in styles}
        skin_dirs: list[str] = list(existing["skin_dirs"]) if existing else []
        seen_skins: set[str] = set(skin_dirs)
        for st in _records(raw.get("styles")):
            if not isinstance(st, dict):
                continue
            sid = _attachment_id(st.get("id"))
            models_set = str(st.get("models_set") or "").strip()
            resolved_name = ""
            name_verified = False
            if sid > 0:
                if style_map is None:
                    style_map = scan_style_catalog(game_dir)
                cat_style = style_map.get(sid)
                if cat_style:
                    if not models_set and cat_style.get("models_set"):
                        models_set = cat_style["models_set"]
                    if cat_style.get("name"):
                        resolved_name = cat_style["name"]
                        name_verified = True
            if not resolved_name and snap_style_format >= 2 and st.get("name_verified") is not False:
                raw_name = str(st.get("name") or "").strip()
                if raw_name:
                    resolved_name = raw_name
                    name_verified = bool(st.get("name_verified", True))
            is_3d = bool(st.get("is_3d", False) or models_set)
            s_key = (sid, models_set)
            if s_key not in seen_style_keys:
                seen_style_keys.add(s_key)
                styles.append({
                    "id": sid,
                    "name": resolved_name,
                    "name_verified": name_verified,
                    "is_3d": is_3d,
                    "models_set": models_set,
                })
            if is_3d and models_set and models_set not in seen_skins:
                seen_skins.add(models_set)
                skin_dirs.append(models_set)

        veh_camos: list[dict[str, str]] = list(existing["camos"]) if existing else []
        seen_entries: set[str] = {c["entry"] for c in veh_camos}
        for c in _records(raw.get("camos")):
            if not isinstance(c, dict):
                continue
            raw_tex = str(c.get("texture") or "").replace("\\", "/").lstrip("/")
            if not raw_tex:
                continue
            if camo_map is None:
                camo_map = _camo_lookup(game_dir)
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

        merged_attachments: dict[int, dict[str, Any]] = {
            int(item["id"]): item for item in (existing["attachments"] if existing else []) if "id" in item
        }
        for item_id, item in vehicle_attachments[index].items():
            if item_id in attachment_catalog:
                merged_attachments[item_id] = {
                    **attachment_catalog[item_id],
                    "name": str(item.get("name") or attachment_catalog[item_id]["name"]),
                }

        vehicles_out[vdir] = {
            "in_garage": True,
            "display_name": existing["display_name"] if existing and existing.get("display_name") else display_name,
            "tier": max(existing["tier"], tier) if existing else tier,
            "styles": styles,
            "skin_dirs": skin_dirs,
            "camos": veh_camos,
            "attachments": list(merged_attachments.values()),
        }

    return {
        "available": True,
        "snapshot_status": "ok",
        "ownership_state": "known" if identity["reliable"] else "unknown",
        "stale": stale,
        "stale_reason": stale_reason,
        "account": identity,
        "attachments_available": snap.get('attachments_available') is True,
        "updated_at": snap.get("updated_at"),
        "vehicle_count": len(vehicles_out),
        "vehicles": vehicles_out,
        "equipped_camos": {k: sorted(v) for k, v in sorted(equipped_camos.items())},
        "equipped_camo_entries": sorted(equipped_camos.keys()),
        "missing_equipped_camos": sorted(missing_camos),
    }


def _records(value):
    return value if isinstance(value, list) else ()


def _attachment_id(value):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
