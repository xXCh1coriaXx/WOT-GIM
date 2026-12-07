"""
wot_discovery.py - Dynamic World of Tanks client discovery, catalog scanning,
texture resolution, smart 4K target sizing, and config management.
"""

import glob
import json
import os
import re
import tempfile
import threading
import gettext
import hashlib
import struct
import xml.etree.ElementTree as ET
import zipfile
from collections import OrderedDict
from pathlib import Path
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from . import wot_common
except ImportError:
    import wot_common


def _resolve_repo_root() -> str:
    p = Path(__file__).resolve()
    if len(p.parents) > 2 and ((p.parents[2] / "cache_upscaled").exists() or (p.parents[2] / "textures" / "scripts").exists()):
        return str(p.parents[2])
    return str(p.parents[1])


REPO_ROOT = _resolve_repo_root()
try:
    from .app_paths import CONFIG_PATH as DEFAULT_CONFIG_PATH, OUT_DIR as _DATA_OUT_DIR
except ImportError:
    from app_paths import CONFIG_PATH as DEFAULT_CONFIG_PATH, OUT_DIR as _DATA_OUT_DIR

_VEHICLE_DIR_RE = re.compile(r"^[A-Z][A-Za-z]*\d+_")
_LEVEL_PKG_RE = re.compile(r"vehicles_level_(\d+)_hd", re.IGNORECASE)
_CATALOG_CACHE: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
_DISCOVERY_CACHE_LOCK = threading.Lock()
_DISCOVERY_CACHE_FILE = os.path.join(_DATA_OUT_DIR, ".discovery_cache.json")
_DISCOVERY_DISK_LOADED = False
_DISCOVERY_DISK_DATA: Dict[str, Dict[str, Any]] = {"tanks": {}, "camos": {}, "maps": {}}


def _is_temp_dir_path(path: str) -> bool:
    if not path:
        return True
    try:
        norm = os.path.normcase(os.path.abspath(path))
        tmp = os.path.normcase(os.path.abspath(tempfile.gettempdir()))
        return norm == tmp or norm.startswith(tmp + os.sep)
    except Exception:
        return False


def _load_discovery_disk_locked() -> None:
    global _DISCOVERY_DISK_LOADED
    if _DISCOVERY_DISK_LOADED:
        return
    _DISCOVERY_DISK_LOADED = True
    if not os.path.isfile(_DISCOVERY_CACHE_FILE):
        return
    try:
        with open(_DISCOVERY_CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get("version") == 2:
            if isinstance(data.get("tanks"), dict):
                _DISCOVERY_DISK_DATA["tanks"] = data["tanks"]
            if isinstance(data.get("camos"), dict):
                _DISCOVERY_DISK_DATA["camos"] = data["camos"]
            if isinstance(data.get("maps"), dict):
                _DISCOVERY_DISK_DATA["maps"] = data["maps"]
    except Exception:
        pass


def _save_discovery_disk_locked() -> None:
    try:
        parent = os.path.dirname(os.path.abspath(_DISCOVERY_CACHE_FILE))
        if not os.path.isdir(parent):
            return
        payload = {
            "version": 2,
            "tanks": dict(list(_DISCOVERY_DISK_DATA["tanks"].items())[-64:]),
            "camos": dict(list(_DISCOVERY_DISK_DATA["camos"].items())[-8:]),
            "maps": dict(list(_DISCOVERY_DISK_DATA["maps"].items())[-16:]),
        }
        fd, tmp_path = tempfile.mkstemp(prefix=".disc_cache_", suffix=".tmp", dir=parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, separators=(",", ":"))
            os.replace(tmp_path, _DISCOVERY_CACHE_FILE)
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
    except Exception:
        pass


def _discovery_key_hash(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, separators=(",", ":")).encode("utf-8")).hexdigest()


def _clean_display_name(vehicle_dir: str) -> str:
    """Strip nation/tier prefix (e.g. GB59_, G73_, It35_) and replace underscores with spaces."""
    return _VEHICLE_DIR_RE.sub("", vehicle_dir).replace("_", " ").strip()


def _is_hd_vehicle_pkg(pkg_name: str) -> bool:
    low = pkg_name.lower()
    return (low.startswith("vehicles_level_") and "_hd" in low and low.endswith(".pkg")) or low == "particles_hd.pkg"


def _stat_token(path: str) -> Optional[Tuple[int, int]]:
    try:
        st = os.stat(path)
        return (st.st_size, st.st_mtime_ns)
    except OSError:
        return None


@lru_cache(maxsize=32)
def _detect_client_paths_cached(
    _norm_key: str,
    norm_dir: str,
    _paths_stat: Optional[Tuple[int, int]],
    _version_stat: Optional[Tuple[int, int]],
    _pkg_dir_stat: Optional[Tuple[int, int]],
) -> Dict[str, Any]:
    version = wot_common.detect_wot_version(norm_dir) if norm_dir else "2.4.2.0"
    mods_dir = os.path.join(norm_dir, "mods", version) if norm_dir else ""
    packages: List[str] = []
    source = "none"

    if not norm_dir or not os.path.isdir(norm_dir):
        return {
            "valid": False,
            "game_dir": norm_dir,
            "version": version,
            "mods_dir": mods_dir,
            "packages": packages,
            "source": source,
        }

    paths_xml = os.path.join(norm_dir, "paths.xml")
    if os.path.isfile(paths_xml):
        try:
            tree = ET.parse(paths_xml)
            root = tree.getroot()
            for elem in root.findall(".//Path"):
                if elem.attrib.get("mask") == "*.wotmod" and elem.text:
                    mods_dir = os.path.normpath(os.path.join(norm_dir, elem.text.strip()))
                    break
            seen = set()
            for elem in root.findall(".//Packages/Package"):
                if elem.text:
                    pkg_path = os.path.normpath(os.path.join(norm_dir, elem.text.strip()))
                    if pkg_path not in seen and os.path.isfile(pkg_path):
                        seen.add(pkg_path)
                        packages.append(pkg_path)
            if packages:
                source = "paths.xml"
        except (ET.ParseError, OSError):
            packages = []

    if not packages:
        pkg_glob = sorted(glob.glob(os.path.join(norm_dir, "res", "packages", "*.pkg")))
        packages = [os.path.normpath(p) for p in pkg_glob if os.path.isfile(p)]
        if packages:
            source = "fallback"

    return {
        "valid": bool(packages),
        "game_dir": norm_dir,
        "version": version,
        "mods_dir": mods_dir,
        "packages": packages,
        "source": source,
    }


def detect_client_paths(game_dir: str) -> Dict[str, Any]:
    """Detect WoT client version, mods_dir, and mounted .pkg paths from paths.xml or fallback."""
    norm_dir = os.path.normpath(game_dir) if game_dir else ""
    norm_key = os.path.normcase(os.path.abspath(norm_dir)) if norm_dir else ""
    paths_stat = _stat_token(os.path.join(norm_dir, "paths.xml")) if norm_dir else None
    version_stat = _stat_token(os.path.join(norm_dir, "version.xml")) if norm_dir else None
    pkg_dir_stat = (
        _stat_token(os.path.join(norm_dir, "res", "packages"))
        if (norm_dir and paths_stat is None)
        else None
    )
    cached = _detect_client_paths_cached(norm_key, norm_dir, paths_stat, version_stat, pkg_dir_stat)
    return {**cached, "packages": list(cached["packages"])}


_EXCLUDED_TANK_TEX_TOKENS = ("crash", "_proxy_", "_damage_", "/damage/", "destroyed")


def is_excluded_tank_texture(rel_path: str) -> bool:
    """Returns True for destroyed, damaged, crash, or proxy vehicle textures."""
    low = rel_path.replace("\\", "/").lower()
    return any(tok in low for tok in _EXCLUDED_TANK_TEX_TOKENS)


def compute_smart_4k_target(rel_base: str, vw: int, vh: int) -> Tuple[int, int]:
    """Compute target (tw, th) dimensions for a texture given its relative path and source size."""
    if max(vw, vh) <= 512:
        return (min(vw * 4, 2048), min(vh * 4, 2048))
    if "turret" in rel_base.lower() and vw == 1024 and vh == 1024:
        return (4096, 4096)
    return (min(vw * 2, 4096), min(vh * 2, 4096))


def _mounted_hd_vehicle_pkgs(game_dir: str) -> List[str]:
    info = detect_client_paths(game_dir)
    if not info["valid"]:
        return []
    return [p for p in info["packages"] if _is_hd_vehicle_pkg(os.path.basename(p))]


def scan_vehicle_catalog(game_dir: str, force: bool = False) -> List[Dict[str, Any]]:
    """Scan mounted HD vehicle packages + particles_hd.pkg for available vehicles."""
    info = detect_client_paths(game_dir)
    if not info["valid"]:
        return []

    cache_key = (info["game_dir"], info["version"])
    if not force and cache_key in _CATALOG_CACHE:
        return [dict(item, skin_dirs=list(item["skin_dirs"])) for item in _CATALOG_CACHE[cache_key]]

    catalog: Dict[Tuple[str, str], Dict[str, Any]] = {}
    hd_pkgs = [p for p in info["packages"] if _is_hd_vehicle_pkg(os.path.basename(p))]

    for pkg_path in hd_pkgs:
        pkg_name = os.path.basename(pkg_path)
        level_match = _LEVEL_PKG_RE.search(pkg_name)
        pkg_tier = int(level_match.group(1)) if level_match else 0

        try:
            with zipfile.ZipFile(pkg_path, "r") as zf:
                for entry in zf.namelist():
                    if not entry.startswith("vehicles/"):
                        continue
                    if not (entry.endswith("_AM_hd.dds") or entry.endswith("_ANM_hd.dds")):
                        continue
                    parts = entry.split("/")
                    if len(parts) < 4:
                        continue
                    nation, vehicle_dir = parts[1], parts[2]
                    if not _VEHICLE_DIR_RE.match(vehicle_dir):
                        continue
                    rel_low = "/".join(parts[3:]).lower()
                    if is_excluded_tank_texture(rel_low):
                        continue

                    vkey = (nation, vehicle_dir)
                    rec = catalog.get(vkey)
                    if rec is None:
                        rec = {
                            "nation": nation,
                            "vehicle_dir": vehicle_dir,
                            "display_name": _clean_display_name(vehicle_dir),
                            "tier": pkg_tier,
                            "skin_dirs": set(),
                            "has_3d_styles": False,
                            "hd_texture_count": 0,
                        }
                        catalog[vkey] = rec
                    elif pkg_tier > 0 and (rec["tier"] == 0 or pkg_tier < rec["tier"]):
                        rec["tier"] = pkg_tier

                    if len(parts) >= 5 and parts[3] in ("_skin", "_skins"):
                        rec["skin_dirs"].add(parts[4])
                        rec["has_3d_styles"] = True

                    rec["hd_texture_count"] += 1
        except (zipfile.BadZipFile, OSError):
            continue

    result: List[Dict[str, Any]] = []
    for rec in catalog.values():
        result.append({
            "nation": rec["nation"],
            "vehicle_dir": rec["vehicle_dir"],
            "display_name": rec["display_name"],
            "tier": rec["tier"],
            "skin_dirs": sorted(rec["skin_dirs"]),
            "has_3d_styles": rec["has_3d_styles"],
            "hd_texture_count": rec["hd_texture_count"],
        })

    result.sort(key=lambda r: (r["tier"], r["nation"], r["display_name"]))
    _CATALOG_CACHE[cache_key] = result
    return [dict(item, skin_dirs=list(item["skin_dirs"])) for item in result]


@lru_cache(maxsize=128)
def _resolve_tank_textures_cached(
    norm_game_dir: str,
    hd_pkg_stamps: tuple[tuple[str, int, int], ...],
    nation: str,
    vehicle_dir: str,
    include_chassis: bool,
    skins_chassis_tuple: tuple[str, ...],
) -> tuple[Tuple[str, str, int, int, int, int, str, str], ...]:
    use_disk = not _is_temp_dir_path(norm_game_dir)
    disk_key = ""
    if use_disk:
        disk_key = _discovery_key_hash([
            norm_game_dir, hd_pkg_stamps, nation, vehicle_dir, include_chassis, list(skins_chassis_tuple)
        ])
        with _DISCOVERY_CACHE_LOCK:
            _load_discovery_disk_locked()
            cached = _DISCOVERY_DISK_DATA["tanks"].get(disk_key)
            if isinstance(cached, list):
                try:
                    return tuple(
                        (str(r[0]), str(r[1]), int(r[2]), int(r[3]), int(r[4]), int(r[5]), str(r[6]), str(r[7]))
                        for r in cached
                    )
                except (IndexError, TypeError, ValueError):
                    pass

    prefix = f"vehicles/{nation}/{vehicle_dir}/"
    skins_chassis_set = set(skins_chassis_tuple)
    results: List[Tuple[str, str, int, int, int, int, str, str]] = []
    seen_rel = set()

    for pkg_path, _, _ in hd_pkg_stamps:
        pkg_name = os.path.basename(pkg_path)
        try:
            with zipfile.ZipFile(pkg_path, "r") as zf:
                for entry in zf.namelist():
                    if not entry.startswith(prefix):
                        continue
                    if entry.endswith("_AM_hd.dds"):
                        tex_type = "AM"
                    elif entry.endswith("_ANM_hd.dds"):
                        tex_type = "ANM"
                    else:
                        continue

                    rel = entry[len(prefix):]
                    rel_low = rel.lower()
                    if is_excluded_tank_texture(rel_low):
                        continue
                    if "chassis" in rel_low:
                        parts = rel.split("/")
                        skin_dir = parts[1] if len(parts) >= 3 and parts[0] in ("_skin", "_skins") else None
                        if not (include_chassis or (skin_dir and skin_dir in skins_chassis_set)):
                            continue

                    rel_base = rel[:-7]  # strip "_hd.dds"
                    if rel_base in seen_rel:
                        continue

                    with zf.open(entry, "r") as f:
                        hdr = wot_common.parse_dds_header(f.read(128))

                    vw, vh, fourcc = hdr["width"], hdr["height"], hdr["fourcc"]
                    tw, th = compute_smart_4k_target(rel_base, vw, vh)
                    seen_rel.add(rel_base)
                    results.append((rel_base, pkg_name, vw, vh, tw, th, fourcc, tex_type))
        except (zipfile.BadZipFile, OSError, ValueError):
            continue

    results.sort(key=lambda t: t[0])
    out = tuple(results)
    if use_disk and out:
        with _DISCOVERY_CACHE_LOCK:
            _load_discovery_disk_locked()
            _DISCOVERY_DISK_DATA["tanks"][disk_key] = [list(r) for r in out]
            _save_discovery_disk_locked()
    return out


def resolve_tank_textures(
    game_dir: str,
    nation: str,
    vehicle_dir: str,
    include_chassis: bool = False,
    include_skins_chassis: Sequence[str] = (),
) -> List[Tuple[str, str, int, int, int, int, str, str]]:
    """Resolve all _AM_hd.dds and _ANM_hd.dds textures for a vehicle across mounted HD pkgs."""
    hd_pkgs = _mounted_hd_vehicle_pkgs(game_dir)
    if not hd_pkgs:
        return []
    norm_game_dir = os.path.normcase(os.path.abspath(game_dir))
    hd_stamps = _package_stamps(sorted(hd_pkgs))
    return list(
        _resolve_tank_textures_cached(
            norm_game_dir,
            hd_stamps,
            nation,
            vehicle_dir,
            bool(include_chassis),
            tuple(include_skins_chassis or ()),
        )
    )


_CAMO_PRESETS = {spec[0]: spec for spec in wot_common.CAMO_SPECS}
_CAMO_ENTRY_RE = re.compile(r"(?:[^/]+/)*vehicles/(?P<nation>[^/]+)/Camouflage/(?:[^/]+/)*[^/]+\.dds", re.IGNORECASE)


def is_camo_entry(entry: str) -> bool:
    return ("\\" not in entry and "\0" not in entry
            and not {".", ".."}.intersection(entry.split("/"))
            and _CAMO_ENTRY_RE.fullmatch(entry) is not None)


def selected_camo_paths(config: Dict[str, Any]) -> set[str]:
    paths = config.get("camo_textures")
    return {p for p in paths if isinstance(p, str) and is_camo_entry(p)} if isinstance(paths, list) else set(_CAMO_PRESETS)


def upscale_scale(config: Dict[str, Any], key: str, default: int) -> int:
    value = config.get(key, default)
    return value if type(value) is int and value in (2, 4) else default


def effective_upscale_factor(width: int, height: int, scale: int) -> int:
    if scale == 4 and max(width, height) * 4 > 4096 and max(width, height) * 2 <= 4096:
        return 2
    if max(width, height) * scale > 4096:
        raise ValueError(f"{scale}× would exceed the 4096-pixel limit for a {width}×{height} source")
    return scale


def scaled_dimensions(width: int, height: int, scale: int) -> tuple[int, int]:
    eff = effective_upscale_factor(width, height, scale)
    return width * eff, height * eff


@dataclass(frozen=True)
class CamoTexture:
    entry: str
    source: str
    package: str
    width: int
    height: int
    target_width: int
    target_height: int
    encoding: str
    texture_type: str
    cache_key: str
    name: str
    aliases: tuple[str, ...]
    nation: str
    split: bool

    @property
    def output_entries(self) -> tuple[str, ...]:
        return (self.entry, self.source) if self.split else (self.entry,)


def _camo_labels(data: bytes, labels: Dict[str, set[str]], messages: Path) -> None:
    def translate(key: str) -> str:
        domain, sep, message = key.lstrip("#").partition(":")
        if not sep or not re.fullmatch(r"[\w.]+", domain):
            return key if not key.startswith("#") else ""
        if domain not in translations:
            try:
                with (messages / f"{domain}.mo").open("rb") as f:
                    translations[domain] = gettext.GNUTranslations(f)
            except (OSError, ValueError, UnicodeError, struct.error):
                translations[domain] = gettext.NullTranslations()
        value = translations[domain].gettext(message)
        return value if value != message else ""

    translations: Dict[str, gettext.NullTranslations] = {}
    root = wot_common.decode_packed_xml(data)
    for group in root.children:
        if group.name != "itemGroup":
            continue
        for camo in group.children:
            if camo.name != "camouflage":
                continue
            texture = camo.find_value("texture")
            key = camo.find_value("userString")
            if isinstance(texture, str) and isinstance(key, str):
                label = translate(key)
                if label:
                    labels.setdefault(texture.casefold(), set()).add(label)


@lru_cache(maxsize=2)
def _scan_camos(game_dir: str, _version: str,
                packages: tuple[tuple[str, int, int], ...]) -> Dict[str, CamoTexture]:
    use_disk = not _is_temp_dir_path(game_dir)
    disk_key = ""
    if use_disk:
        disk_key = _discovery_key_hash([os.path.normcase(os.path.abspath(game_dir)), _version, packages])
        with _DISCOVERY_CACHE_LOCK:
            _load_discovery_disk_locked()
            cached = _DISCOVERY_DISK_DATA["camos"].get(disk_key)
            if isinstance(cached, dict):
                try:
                    return {
                        k: CamoTexture(**{**v, "aliases": tuple(v.get("aliases", ()))})
                        for k, v in cached.items()
                    }
                except (TypeError, ValueError):
                    pass

    entries: Dict[str, tuple[str, str, int, int, str, int]] = {}
    labels: Dict[str, set[str]] = {}
    messages = Path(game_dir) / "res" / "text" / "lc_messages"
    for pkg, _, _ in packages:
        try:
            with zipfile.ZipFile(pkg) as zf:
                for member in zf.infolist():
                    entry = member.filename
                    key = entry.casefold()
                    if key.endswith("scripts/item_defs/customization/camouflages/list.xml"):
                        try:
                            _camo_labels(zf.read(member), labels, messages)
                        except (ValueError, OSError, IndexError, struct.error):
                            pass
                    if key in entries or not key.endswith(".dds") or "/camouflage/" not in key or not is_camo_entry(entry):
                        continue
                    try:
                        with zf.open(member) as f:
                            data = f.read(148)
                        header = wot_common.parse_dds_header(data)
                    except (ValueError, OSError, zipfile.BadZipFile):
                        continue
                    encoding = header["fourcc"]
                    if not header["width"] or not header["height"]:
                        continue
                    if encoding == "DX10" and len(data) >= 148:
                        dxgi = struct.unpack_from("<I", data, 128)[0]
                        encoding = {98: "BC7_UNORM", 99: "BC7_UNORM_SRGB"}.get(dxgi, f"DXGI {dxgi}")
                    entries[key] = (entry, pkg, header["width"], header["height"], encoding, member.CRC)
        except (zipfile.BadZipFile, OSError):
            continue

    result = {}
    for key, row in entries.items():
        if key.endswith("_hd.dds") and key[:-7] + ".dds" in entries:
            continue
        entry = row[0]
        hd = entries.get(key[:-4] + "_hd.dds")
        source, package, width, height, encoding, crc = hd or row
        preset = _CAMO_PRESETS.get(entry)
        texture_type = preset[7] if preset else "CAMO_MASK"
        scale = max(1, min(4, 4096 // max(width, height)))
        target = preset[4:6] if preset and (width, height) == preset[2:4] else (width * scale, height * scale)
        aliases = tuple(sorted(labels.get(key, set()), key=str.casefold))
        stem = Path(entry).stem
        path_hash = hashlib.blake2s(entry.encode("utf-8"), digest_size=6).hexdigest()
        cache_key = f"{stem}_{path_hash}_{crc:08x}"
        nation = _CAMO_ENTRY_RE.fullmatch(entry)["nation"]
        result[entry] = CamoTexture(entry, source, package, width, height, *target, encoding, texture_type,
                                   cache_key, aliases[0] if aliases else stem, aliases, nation, hd is not None)
    if use_disk and result:
        with _DISCOVERY_CACHE_LOCK:
            _load_discovery_disk_locked()
            _DISCOVERY_DISK_DATA["camos"][disk_key] = {
                k: {**asdict(v), "aliases": list(v.aliases)} for k, v in result.items()
            }
            _save_discovery_disk_locked()
    return result


def _package_stamps(paths: Sequence[str]) -> tuple[tuple[str, int, int], ...]:
    packages = []
    for path in paths:
        try:
            stat = os.stat(path)
        except OSError:
            continue
        packages.append((path, stat.st_size, stat.st_mtime_ns))
    return tuple(packages)


KARELIA_MAP = "01_karelia"
TUNDRA_MAP = "63_tundra"
DEFAULT_MAP_SPECS: tuple[Dict[str, Any], ...] = (
    {"key": "karelia", "map_id": KARELIA_MAP, "name": "Karelia", "wotmod": "karelia_albedo.wotmod"},
    {"key": "tundra", "map_id": TUNDRA_MAP, "name": "Tundra", "wotmod": "tundra_albedo.wotmod"},
)
LEGACY_MAP_WOTMODS: Dict[str, tuple[str, ...]] = {
    "tundra": ("tundra_albedo_2k.wotmod",),
}
_MAP_BASE_PKG = re.compile(r"^(\d+)_([a-z0-9_]+)\.pkg$", re.IGNORECASE)
_MAP_DISPLAY_NAMES: Dict[str, str] = {
    "01_karelia": "Karelia",
    "02_malinovka": "Malinovka",
    "04_himmelsdorf": "Himmelsdorf",
    "05_prohorovka": "Prokhorovka",
    "06_ensk": "Ensk",
    "07_lakeville": "Lakeville",
    "08_ruinberg": "Ruinberg",
    "10_hills": "Mines",
    "11_murovanka": "Murovanka",
    "13_erlenberg": "Erlenberg",
    "14_siegfried_line": "Siegfried Line",
    "17_munchen": "Widepark",
    "18_cliff": "Cliff",
    "19_monastery": "Abbey",
    "23_westfeld": "Westfield",
    "28_desert": "Sand River",
    "29_el_hallouf": "El Halluf",
    "31_airfield": "Airfield",
    "33_fjord": "Fjords",
    "34_redshire": "Redshire",
    "35_steppes": "Steppes",
    "36_fishing_bay": "Fisherman's Bay",
    "37_caucasus": "Mountain Pass",
    "38_mannerheim_line": "Mannerheim Line",
    "44_north_america": "Live Oaks",
    "45_north_america": "Highway",
    "47_canada_a": "Serene Coast",
    "59_asia_great_wall": "Empire's Border",
    "60_asia_miao": "Pearl River",
    "63_tundra": "Tundra",
    "95_lost_city_ctf": "Ghost Town",
    "99_poland": "Studzianki",
    "101_dday": "Overlord",
    "105_germany": "Berlin",
    "112_eiffel_tower_ctf": "Paris",
    "114_czech": "Pilsen",
    "115_sweden": "Glacier",
    "120_graf_zeppelin": "Safe Haven",
    "121_lost_paradise_v": "Oyster Bay",
    "128_last_frontier_v": "Outpost",
}
DECAL_PREFIX = "maps/decals_pbs/"
DECAL_ATLAS_MAX = 1024
DECAL_COMPANION_KINDS = ("nm", "gmm")
_DECAL_COMPANION_SUFFIXES = tuple(f"_{kind}.dds" for kind in DECAL_COMPANION_KINDS)
_MAP_ALBEDO = re.compile(rb"(?:maps|content|vegetation|spaces)/[a-z0-9_./-]+_AM(?:_hd)?\.dds", re.IGNORECASE)
# Same pattern for pre-lowercased data: case-sensitive matching is ~8x faster than IGNORECASE.
_MAP_ALBEDO_LOWER = re.compile(rb"(?:maps|content|vegetation|spaces)/[a-z0-9_./-]+_am(?:_hd)?\.dds")


def make_map_spec(map_id: str, name: Optional[str] = None, key: Optional[str] = None) -> Dict[str, Any]:
    """Build a normalized map package specification from a client map package ID."""
    default = next((item for item in DEFAULT_MAP_SPECS if item["map_id"] == map_id), None)
    if default is not None:
        return {
            "key": key or default["key"],
            "map_id": map_id,
            "name": name or default["name"],
            "wotmod": f"{key or default['key']}_albedo.wotmod",
        }
    match = _MAP_BASE_PKG.match(f"{map_id}.pkg")
    slug = (match.group(2) if match else map_id).lower()
    norm_key = re.sub(r"[^a-z0-9_]+", "_", (key or slug).lower()).strip("_") or map_id.lower()
    display = name or _MAP_DISPLAY_NAMES.get(map_id) or " ".join(part.capitalize() for part in slug.split("_"))
    return {
        "key": norm_key,
        "map_id": map_id,
        "name": display,
        "wotmod": f"{norm_key}_albedo.wotmod",
    }


def scan_client_maps(game_dir: str) -> List[Dict[str, Any]]:
    """List base map packages installed in the client's res/packages directory."""
    packages = detect_client_paths(game_dir).get("packages", [])
    pkg_names = {Path(p).name.lower() for p in packages}
    base_entries: List[tuple[str, str]] = []
    slug_counts: Dict[str, int] = {}
    for pkg in sorted(packages, key=lambda p: Path(p).name.lower()):
        name = Path(pkg).name
        stem = Path(pkg).stem
        if stem.lower().endswith("_hd"):
            continue
        match = _MAP_BASE_PKG.match(name)
        if not match:
            continue
        slug = match.group(2).lower()
        base_entries.append((stem, slug))
        slug_counts[slug] = slug_counts.get(slug, 0) + 1

    default_ids = {d["map_id"] for d in DEFAULT_MAP_SPECS}
    results: List[Dict[str, Any]] = []
    for map_id, slug in base_entries:
        key = map_id.lower() if slug_counts.get(slug, 0) > 1 and map_id not in default_ids else None
        spec = make_map_spec(map_id, key=key)
        spec["has_hd"] = f"{map_id.lower()}_hd.pkg" in pkg_names
        results.append(spec)
    results.sort(key=lambda item: (item["name"].casefold(), item["map_id"]))
    return results


@lru_cache(maxsize=512)
def _package_texture_entries(path: str, _size: int, _mtime_ns: int) -> tuple[tuple[str, str], ...]:
    """(entry, lowercase) pairs of map-albedo candidates and decal companions in one package."""
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
    except (OSError, zipfile.BadZipFile):
        return ()
    out = []
    for entry in names:
        lower = entry.lower()
        if (lower.endswith(("_am.dds", "_am_hd.dds"))
                or (lower.startswith(DECAL_PREFIX) and lower.endswith(_DECAL_COMPANION_SUFFIXES))):
            out.append((entry, lower))
    return tuple(out)


@lru_cache(maxsize=8)
def _scan_map_albedo(map_id: str, packages: tuple[tuple[str, int, int], ...]) -> Dict[str, Dict[str, Any]]:
    use_disk = bool(packages) and not _is_temp_dir_path(packages[0][0])
    disk_key = _discovery_key_hash(["map-scan-v1", map_id, packages]) if use_disk else ""
    if use_disk:
        with _DISCOVERY_CACHE_LOCK:
            _load_discovery_disk_locked()
            cached = _DISCOVERY_DISK_DATA["maps"].get(disk_key)
        if isinstance(cached, dict):
            return cached
    result = _scan_map_albedo_uncached(map_id, packages)
    if use_disk:
        with _DISCOVERY_CACHE_LOCK:
            _load_discovery_disk_locked()
            _DISCOVERY_DISK_DATA["maps"][disk_key] = result
            _save_discovery_disk_locked()
    return result


def _scan_map_albedo_uncached(map_id: str, packages: tuple[tuple[str, int, int], ...]) -> Dict[str, Dict[str, Any]]:
    map_packages = {f"{map_id}.pkg", f"{map_id}_hd.pkg"}
    refs = set()
    located = {}
    space_root = f"spaces/{map_id}/"
    for path, _, _ in packages:
        if Path(path).name not in map_packages:
            continue
        try:
            with zipfile.ZipFile(path) as archive:
                for entry in archive.namelist():
                    if ((entry.startswith(space_root) and entry.endswith(("/space.bin", ".cdata_processed")))
                            or entry.endswith(".visual_processed")):
                        refs.update(match.decode("ascii").removesuffix("_hd.dds").removesuffix(".dds")
                                    for match in _MAP_ALBEDO_LOWER.findall(archive.read(entry).lower()))
                    if _MAP_ALBEDO.fullmatch(entry.encode("utf-8")):
                        refs.add(entry.lower().removesuffix("_hd.dds").removesuffix(".dds"))
        except (OSError, zipfile.BadZipFile):
            continue

    if not refs:
        return {}
    companions: Dict[tuple[str, str], Dict[str, Any]] = {}
    for path, size, mtime_ns in packages:
        local = Path(path).name in map_packages
        candidates = [
            (entry, lower) for entry, lower in _package_texture_entries(path, size, mtime_ns)
            if lower.removesuffix("_hd.dds").removesuffix(".dds") in refs
            or (lower.startswith(DECAL_PREFIX) and lower.rsplit("_", 1)[0] + "_am" in refs)
        ]
        if not candidates:
            continue
        try:
            with zipfile.ZipFile(path) as archive:
                for entry, lower in candidates:
                    if lower.startswith(DECAL_PREFIX) and lower.endswith(_DECAL_COMPANION_SUFFIXES):
                        kind = next(k for k in DECAL_COMPANION_KINDS if lower.endswith(f"_{k}.dds"))
                        base = lower[:-len(f"_{kind}.dds")]
                        if f"{base}_am" not in refs or ((base, kind) in companions
                                                        and (companions[(base, kind)]["local"] or not local)):
                            continue
                        try:
                            with archive.open(entry) as f:
                                header = wot_common.parse_dds_header(f.read(128))
                            dims = (header["width"], header["height"], header["fourcc"], header["mips"])
                        except (OSError, ValueError, zipfile.BadZipFile):
                            dims = (0, 0, "INVALID", 0)
                        companions[(base, kind)] = {
                            "kind": kind, "entry": entry, "package": path, "local": local,
                            "width": dims[0], "height": dims[1], "format": dims[2], "mips": dims[3],
                        }
                        continue
                    if not lower.endswith(("_am.dds", "_am_hd.dds")):
                        continue
                    key = lower.removesuffix("_hd.dds").removesuffix(".dds")
                    if key not in refs:
                        continue
                    lod = lower.endswith("_hd.dds")
                    variants = located.setdefault(key, {})
                    if lod in variants and (variants[lod]["local"] or not local):
                        continue
                    try:
                        with archive.open(entry) as f:
                            header = wot_common.parse_dds_header(f.read(128))
                    except (OSError, ValueError, zipfile.BadZipFile):
                        continue
                    variants[lod] = {
                        "entry": entry, "package": path, "local": local,
                        "width": header["width"], "height": header["height"], "format": header["fourcc"],
                        "mips": header["mips"],
                    }
        except (OSError, zipfile.BadZipFile):
            continue
    result = {}
    for key, variants in located.items():
        high, low = variants.get(True), variants.get(False)
        record = high or low
        if record:
            result[record["entry"]] = {
                **record, "split": high is not None, "low": low if high else None,
                "companions": _decal_companion_list(companions, key),
            }
    return result


def _decal_companion_list(companions: Dict[tuple[str, str], Dict[str, Any]], am_key: str) -> List[Dict[str, Any]]:
    base = am_key.removesuffix("_am")
    if not am_key.startswith(DECAL_PREFIX) or base == am_key:
        return []
    return [companions[(base, kind)] for kind in DECAL_COMPANION_KINDS if (base, kind) in companions]


def scan_map_albedo(game_dir: str, map_id: str) -> Dict[str, Dict[str, Any]]:
    return _scan_map_albedo(map_id, _package_stamps(detect_client_paths(game_dir)["packages"]))


def map_upscale_factor(entry: str, width: int, height: int, scale: int) -> int:
    """Upscale factor for a map texture; decals are capped at the client's 1024 px atlas limit."""
    if not entry.casefold().startswith(DECAL_PREFIX):
        return effective_upscale_factor(width, height, scale)
    edge = max(width, height)
    for factor in ((4, 2) if scale == 4 else (2,)):
        if edge * factor <= DECAL_ATLAS_MAX:
            return factor
    raise ValueError(f"Decal atlas caps decals at {DECAL_ATLAS_MAX} px")


def map_scaled_dimensions(entry: str, width: int, height: int, scale: int) -> tuple[int, int]:
    factor = map_upscale_factor(entry, width, height, scale)
    return width * factor, height * factor


def map_albedo_blocker(record: Dict[str, Any], map_id: Optional[str] = None) -> str:
    entry_cf = record["entry"].casefold()
    if entry_cf.startswith("maps/landscape/"):
        return "Terrain atlas requires the original size"
    if entry_cf.startswith(DECAL_PREFIX):
        # The client's decal atlas rejects entries above 1024 px and requires AM/NM/GMM to share one size,
        # so a decal is upscaled only together with every companion it has.
        if max(record["width"], record["height"]) * 2 > DECAL_ATLAS_MAX:
            return f"Decal atlas caps decals at {DECAL_ATLAS_MAX} px"
        if record["split"]:
            return "Decal HD/SD split is unsupported"
        for companion in record.get("companions") or ():
            if (companion["format"] != record["format"]
                    or (companion["width"], companion["height"], companion["mips"])
                    != (record["width"], record["height"], record["mips"])):
                return f"Decal companion {Path(companion['entry']).name} does not match the albedo size or format"
    if map_id and entry_cf.startswith(f"spaces/{map_id.casefold()}/"):
        return "Map-wide space texture (kept at original size)"
    if record["format"] not in ("DXT1", "DXT5"):
        return "Unsupported DDS format"
    if record["split"]:
        low = record["low"]
        if (low is None or record["mips"] != 1 or low["format"] != record["format"]
                or (record["width"], record["height"]) != (2 * low["width"], 2 * low["height"])):
            return "Unsupported HD/SD mip layout"
    return ""

def scan_camo_catalog(game_dir: str, force: bool = False) -> Dict[str, CamoTexture]:
    info = detect_client_paths(game_dir)
    if force:
        _scan_camos.cache_clear()
        _resolve_camo_specs_cached.cache_clear()
        with _DISCOVERY_CACHE_LOCK:
            _DISCOVERY_DISK_DATA["camos"].clear()
            _save_discovery_disk_locked()
    return _scan_camos(info["game_dir"], info["version"], _package_stamps(info["packages"]))


@lru_cache(maxsize=2)
def _vehicle_icon_index(packages: tuple[tuple[str, int, int], ...]) -> dict[str, tuple[str, str]]:
    prefix = "gui/maps/icons/vehicle/"
    images = {}
    small = {}
    contours = {}
    for pkg, _, _ in packages:
        try:
            with zipfile.ZipFile(pkg) as zf:
                for entry in zf.namelist():
                    if not entry.startswith(prefix) or not entry.endswith(".png"):
                        continue
                    name = entry[len(prefix):]
                    vehicle = Path(name).stem.partition("-")[2].casefold()
                    if not vehicle:
                        continue
                    if "/" not in name:
                        images.setdefault(vehicle, (pkg, entry))
                    elif name.startswith("small/") and name.count("/") == 1:
                        small.setdefault(vehicle, (pkg, entry))
                    elif name.startswith("contour/") and name.count("/") == 1:
                        contours.setdefault(vehicle, (pkg, entry))
        except (OSError, zipfile.BadZipFile):
            continue
    return {**contours, **small, **images}


def vehicle_icon(game_dir: str, vehicle: str) -> Optional[tuple[str, str]]:
    paths = detect_client_paths(game_dir)["packages"]
    gui_packages = [p for p in paths if os.path.basename(p).lower().startswith("gui")]
    return _vehicle_icon_index(_package_stamps(gui_packages)).get(vehicle.casefold())


CAMO_ENCODINGS = {"DXT1", "DXT3", "DXT5", "BC7_UNORM", "BC7_UNORM_SRGB"}


@lru_cache(maxsize=32)
def _resolve_camo_specs_cached(
    _norm_game_dir: str,
    version: str,
    pkg_stamps: tuple[tuple[str, int, int], ...],
    camo_paths: tuple[str, ...],
    scale: Optional[int],
    scan_game_dir: str,
) -> tuple[CamoTexture, ...]:
    catalog = _scan_camos(scan_game_dir, version, pkg_stamps)
    missing = set(camo_paths) - catalog.keys()
    if missing:
        raise ValueError(f"Selected camouflage textures are absent from the client: {', '.join(sorted(missing))}")
    specs = [catalog[path] for path in camo_paths]
    unsupported = [spec.entry for spec in specs if spec.encoding not in CAMO_ENCODINGS]
    if unsupported:
        raise ValueError(f"Unsupported camouflage texture formats: {', '.join(unsupported)}")
    if scale is not None:
        resized = []
        for spec in specs:
            width, height = scaled_dimensions(spec.width, spec.height, scale)
            resized.append(replace(spec, target_width=width, target_height=height))
        return tuple(resized)
    return tuple(specs)


def resolve_camo_specs(game_dir: str, paths: Optional[set[str]] = None, scale: Optional[int] = None) -> list[CamoTexture]:
    wanted = set(_CAMO_PRESETS) if paths is None else set(paths)
    if not wanted:
        return []
    info = detect_client_paths(game_dir)
    norm_game_dir = os.path.normcase(os.path.abspath(game_dir)) if game_dir else ""
    pkg_stamps = _package_stamps(info["packages"])
    return list(
        _resolve_camo_specs_cached(
            norm_game_dir,
            info["version"],
            pkg_stamps,
            tuple(sorted(wanted)),
            int(scale) if scale is not None else None,
            info["game_dir"],
        )
    )


# Bump when camo encoding changes so Patch Sync rebuilds archives made by older recipes.
# 2: uniform BC weighting for CAMO_MASK textures.
CAMO_RECIPE_VERSION = 2


def camo_source_signatures(specs: list[CamoTexture]) -> dict[str, str]:
    return {
        item.entry: f"{item.cache_key}:{item.target_width}x{item.target_height}:{item.encoding}:r{CAMO_RECIPE_VERSION}"
        for item in specs
    }


_CAMO_ARCHIVE_LOCK = threading.Lock()
_CAMO_ARCHIVE_CACHE: "OrderedDict[Tuple[str, int, int], Tuple[frozenset[str], Any]]" = OrderedDict()
_CAMO_ARCHIVE_CACHE_MAX = 128


def _camo_archive_meta(archive: str) -> Optional[Tuple[frozenset[str], Any]]:
    try:
        st = os.stat(archive)
    except OSError:
        return None
    key = (os.path.normcase(os.path.abspath(archive)), st.st_size, st.st_mtime_ns)
    with _CAMO_ARCHIVE_LOCK:
        cached = _CAMO_ARCHIVE_CACHE.get(key)
        if cached is not None:
            _CAMO_ARCHIVE_CACHE.move_to_end(key)
            return cached
    try:
        with zipfile.ZipFile(archive) as zf:
            entries = frozenset(p.lower() for p in zf.namelist() if p.startswith("res/") and p.lower().endswith(".dds"))
            source_manifest = json.loads(zf.read("camos-source.json"))
    except (OSError, zipfile.BadZipFile, KeyError, ValueError):
        return None
    meta = (entries, source_manifest)
    with _CAMO_ARCHIVE_LOCK:
        _CAMO_ARCHIVE_CACHE[key] = meta
        _CAMO_ARCHIVE_CACHE.move_to_end(key)
        while len(_CAMO_ARCHIVE_CACHE) > _CAMO_ARCHIVE_CACHE_MAX:
            _CAMO_ARCHIVE_CACHE.popitem(last=False)
    return meta


def camo_archive_matches(archive: str, specs: list[CamoTexture]) -> bool:
    expected = {f"res/{entry}".lower() for item in specs for entry in item.output_entries}
    meta = _camo_archive_meta(archive)
    if meta is None:
        return False
    entries, source_manifest = meta
    return entries == expected and source_manifest == camo_source_signatures(specs)


def default_config(game_dir: Optional[str] = None) -> Dict[str, Any]:
    """Return machine-neutral defaults: no tanks, conservative VRAM profile, auto compute.

    Nothing here may describe one particular PC; first_run_config() adds what is detected.
    """
    try:
        from .wot_locate import FALLBACK_GAME_DIR
    except ImportError:
        from wot_locate import FALLBACK_GAME_DIR
    return {
        "game_dir": game_dir or FALLBACK_GAME_DIR,
        "profile": "stock",
        "am_model": "ultrasharp-4x",
        "anm_model": "4x-Normal-RG0-DXT5nm",
        "gpu_id": 0,
        "e_cores_only": True,
        "use_npu": True,
        "compute_mode": "auto",
        "include_camos": True,
        "mark_badges": False,
        "tanks": [],
    }


def vram_streaming_profile(vram_bytes: Optional[int]) -> str:
    """Streaming profile for this much dedicated VRAM (16 GB cards report ~15.9 GiB)."""
    if not vram_bytes:
        return "stock"
    gib = vram_bytes / float(1 << 30)
    if gib >= 15.0:
        return "enthusiast"
    if gib >= 7.5:
        return "midrange"
    return "stock"


def first_run_config() -> Dict[str, Any]:
    """Defaults for a brand-new install, with this PC's game folder and VRAM detected."""
    try:
        from .wot_locate import default_game_dir
        from .hw_compute import detect_dedicated_vram_bytes
    except ImportError:
        from wot_locate import default_game_dir
        from hw_compute import detect_dedicated_vram_bytes
    cfg = default_config(default_game_dir())
    cfg["profile"] = vram_streaming_profile(detect_dedicated_vram_bytes())
    # Start with no camouflages. This key stays out of default_config(): older configs
    # without it keep using the built-in preset list (selected_camo_paths), as before.
    cfg["camo_textures"] = []
    return cfg


CONFIG_IO_LOCK = threading.RLock()


def save_config(cfg: Dict[str, Any], config_path: str = DEFAULT_CONFIG_PATH) -> Dict[str, Any]:
    """Atomically write configuration JSON to config_path."""
    with CONFIG_IO_LOCK:
        abs_path = os.path.abspath(config_path)
        parent = os.path.dirname(abs_path)
        os.makedirs(parent, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=".cfg_", suffix=".tmp", dir=parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(cfg, f, indent=2)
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
        return cfg


def load_config(config_path: str = DEFAULT_CONFIG_PATH) -> Dict[str, Any]:
    """Load config.json, creating it from first_run_config() if missing and merging missing keys."""
    with CONFIG_IO_LOCK:
        if not os.path.isfile(config_path):
            return save_config(first_run_config(), config_path)
        defaults = default_config()

        with open(config_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)

        if not isinstance(loaded, dict):
            loaded = {}

        merged = dict(defaults)
        merged.update(loaded)
        if "tanks" not in loaded or not isinstance(loaded["tanks"], list):
            merged["tanks"] = defaults["tanks"]
        return merged


def get_tank_spec_dict(tank_entry: Dict[str, Any], game_dir: str) -> Dict[str, Any]:
    """Resolve a tank config entry into a full spec dict with textures."""
    nation = tank_entry["nation"]
    vehicle_dir = tank_entry["vehicle_dir"]
    key = tank_entry.get("key") or _clean_display_name(vehicle_dir).lower().replace(" ", "_")
    wotmod = tank_entry.get("wotmod") or f"{key}_4k.wotmod"
    display_name = tank_entry.get("display_name") or _clean_display_name(vehicle_dir)
    enabled = bool(tank_entry.get("enabled", True))
    include_chassis = bool(tank_entry.get("include_chassis", False))
    include_skins_chassis = list(tank_entry.get("include_skins_chassis") or ())

    info = detect_client_paths(game_dir)
    if info["valid"]:
        textures = resolve_tank_textures(
            game_dir,
            nation,
            vehicle_dir,
            include_chassis=include_chassis,
            include_skins_chassis=include_skins_chassis,
        )
    else:
        seed = wot_common.TANK_SPECS.get(key)
        if seed is None:
            seed = next(
                (s for s in wot_common.TANK_SPECS.values() if s["vehicle_dir"] == vehicle_dir),
                None,
            )
        textures = list(seed["textures"]) if seed else []

    return {
        "key": key,
        "wotmod": wotmod,
        "nation": nation,
        "vehicle_dir": vehicle_dir,
        "display_name": display_name,
        "enabled": enabled,
        "include_chassis": include_chassis,
        "include_skins_chassis": include_skins_chassis,
        "textures": textures,
    }


def list_installed_models(esr_path: str) -> List[str]:
    """List sorted model basenames from NCNN models/ and OpenVINO IR models."""
    models: set[str] = set()
    if esr_path:
        models_dir = os.path.join(os.path.dirname(os.path.abspath(esr_path)), "models")
        if os.path.isdir(models_dir):
            bins = set()
            params = set()
            for name in os.listdir(models_dir):
                if name.endswith(".bin"):
                    bins.add(name[:-4])
                elif name.endswith(".param"):
                    params.add(name[:-6])
            models |= (bins & params)

    try:
        try:
            from . import ov_upscaler
        except ImportError:
            import ov_upscaler
        models |= set(ov_upscaler.list_openvino_models())
    except ImportError:
        pass

    return sorted(models)
