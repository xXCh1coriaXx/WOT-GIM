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
from contextlib import contextmanager
from pathlib import Path
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from typing import Any, Collection, Dict, List, Optional, Sequence, Tuple

from . import wot_common


def _resolve_repo_root() -> str:
    p = Path(__file__).resolve()
    if len(p.parents) > 2 and ((p.parents[2] / "cache_upscaled").exists() or (p.parents[2] / "textures" / "scripts").exists()):
        return str(p.parents[2])
    return str(p.parents[1])


REPO_ROOT = _resolve_repo_root()
from .app_paths import (
    CONFIG_PATH as DEFAULT_CONFIG_PATH,
    OUT_DIR as _DATA_OUT_DIR,
    normalize_paths,
    normalize_ui_prefs,
)

_LEVEL_PKG_RE = re.compile(r"vehicles_level_(\d+)_hd", re.IGNORECASE)
_CATALOG_CACHE_LOCK = threading.Lock()
_CATALOG_CACHE_MAX = 16
_CATALOG_CACHE: "OrderedDict[Tuple[str, str], List[Dict[str, Any]]]" = OrderedDict()

DEFAULT_AM_MODEL = "4x-PBRify_UpscalerSPANV4"
DEFAULT_ANM_MODEL = "4x-Normal-RG0-DXT5nm"
DEFAULT_MASK_MODEL = "4xLSDIRCompactC3"
TANK_MAX_EDGE = 8192
DEFAULT_SCALES: Dict[str, int] = {
    "tank_am_scale": 4,
    "tank_anm_scale": 2,
    "camo_scale": 4,
    "attachment_scale": 2,
}
_DISCOVERY_CACHE_LOCK = threading.Lock()
_DISCOVERY_CACHE_FILE = os.path.join(_DATA_OUT_DIR, ".discovery_cache.json")
_DISCOVERY_DISK_LOADED = False
_DISCOVERY_DISK_TANKS_MAX = 64
_DISCOVERY_DISK_CAMOS_MAX = 8
_DISCOVERY_BATCH_DEPTH = 0
_DISCOVERY_DISK_DIRTY = False
_DISCOVERY_DISK_DATA: Dict[str, OrderedDict[str, Any]] = {"tanks": OrderedDict(), "camos": OrderedDict()}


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
        if isinstance(data, dict) and data.get("version") == 3:
            if isinstance(data.get("tanks"), dict):
                _DISCOVERY_DISK_DATA["tanks"] = OrderedDict(list(data["tanks"].items())[-_DISCOVERY_DISK_TANKS_MAX:])
            if isinstance(data.get("camos"), dict):
                _DISCOVERY_DISK_DATA["camos"] = OrderedDict(list(data["camos"].items())[-_DISCOVERY_DISK_CAMOS_MAX:])
    except Exception:
        pass


def _trim_discovery_disk_locked() -> None:
    while len(_DISCOVERY_DISK_DATA["tanks"]) > _DISCOVERY_DISK_TANKS_MAX:
        _DISCOVERY_DISK_DATA["tanks"].popitem(last=False)
    while len(_DISCOVERY_DISK_DATA["camos"]) > _DISCOVERY_DISK_CAMOS_MAX:
        _DISCOVERY_DISK_DATA["camos"].popitem(last=False)


def _save_discovery_disk_locked() -> None:
    global _DISCOVERY_DISK_DIRTY
    _trim_discovery_disk_locked()
    try:
        parent = os.path.dirname(os.path.abspath(_DISCOVERY_CACHE_FILE))
        if not parent:
            return
        os.makedirs(parent, exist_ok=True)
        payload = {
            "version": 3,
            "tanks": dict(_DISCOVERY_DISK_DATA["tanks"]),
            "camos": dict(_DISCOVERY_DISK_DATA["camos"]),
        }
        fd, tmp_path = tempfile.mkstemp(prefix=".disc_cache_", suffix=".tmp", dir=parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, separators=(",", ":"))
            os.replace(tmp_path, _DISCOVERY_CACHE_FILE)
            _DISCOVERY_DISK_DIRTY = False
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
    except Exception:
        pass


def _mark_or_flush_discovery_disk_locked() -> None:
    global _DISCOVERY_DISK_DIRTY
    _trim_discovery_disk_locked()
    if _DISCOVERY_BATCH_DEPTH > 0:
        _DISCOVERY_DISK_DIRTY = True
    else:
        _save_discovery_disk_locked()


@contextmanager
def batch_discovery_cache():
    """Defer .discovery_cache.json disk flushes until the outermost batch completes."""
    global _DISCOVERY_BATCH_DEPTH
    with _DISCOVERY_CACHE_LOCK:
        _DISCOVERY_BATCH_DEPTH += 1
    try:
        yield
    finally:
        with _DISCOVERY_CACHE_LOCK:
            _DISCOVERY_BATCH_DEPTH = max(0, _DISCOVERY_BATCH_DEPTH - 1)
            if _DISCOVERY_BATCH_DEPTH == 0 and _DISCOVERY_DISK_DIRTY:
                _save_discovery_disk_locked()


def _discovery_key_hash(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, separators=(",", ":")).encode("utf-8")).hexdigest()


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


def compute_tank_target(vw: int, vh: int, scale: int) -> Optional[Tuple[int, int]]:
    """Compute target (tw, th) dimensions for a tank texture given its scale (1=stock/skip, 2, or 4)."""
    if scale == 1:
        return None
    if scale not in (2, 4):
        raise ValueError(f"Unsupported tank scale: {scale!r}")
    # One factor for both axes: clamping each axis separately stretches non-square sources.
    while scale > 1 and max(vw, vh) * scale > TANK_MAX_EDGE:
        scale //= 2
    return vw * scale, vh * scale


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
    if not force:
        with _CATALOG_CACHE_LOCK:
            cached = _CATALOG_CACHE.get(cache_key)
            if cached is not None:
                _CATALOG_CACHE.move_to_end(cache_key)
                return [dict(item, skin_dirs=list(item["skin_dirs"])) for item in cached]

    catalog: Dict[Tuple[str, str], Dict[str, Any]] = {}
    hd_pkgs = [p for p in info["packages"] if _is_hd_vehicle_pkg(os.path.basename(p))]

    for pkg_path in hd_pkgs:
        pkg_name = os.path.basename(pkg_path)
        level_match = _LEVEL_PKG_RE.search(pkg_name)
        pkg_tier = int(level_match.group(1)) if level_match else 0

        try:
            for entry in wot_common.get_zip_toc(pkg_path).namelist:
                if not entry.startswith("vehicles/"):
                    continue
                if not (entry.endswith("_AM_hd.dds") or entry.endswith("_ANM_hd.dds")):
                    continue
                parts = entry.split("/")
                if len(parts) < 4:
                    continue
                nation, vehicle_dir = parts[1], parts[2]
                if not wot_common.VEHICLE_DIR_RE.match(vehicle_dir):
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
                        "display_name": wot_common.vehicle_display_name(vehicle_dir),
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
    with _CATALOG_CACHE_LOCK:
        _CATALOG_CACHE[cache_key] = result
        _CATALOG_CACHE.move_to_end(cache_key)
        while len(_CATALOG_CACHE) > _CATALOG_CACHE_MAX:
            _CATALOG_CACHE.popitem(last=False)
    return [dict(item, skin_dirs=list(item["skin_dirs"])) for item in result]


@lru_cache(maxsize=32)
def _tank_members_by_vehicle(package_stamp: tuple[str, int, int]) -> Dict[str, List[str]]:
    members: Dict[str, List[str]] = {}
    for entry in wot_common.get_zip_toc(package_stamp[0]).namelist:
        if not entry.startswith("vehicles/") or not entry.endswith(("_AM_hd.dds", "_ANM_hd.dds")):
            continue
        parts = entry.split("/", 3)
        if len(parts) == 4:
            members.setdefault(f"vehicles/{parts[1]}/{parts[2]}/", []).append(entry)
    return members


@lru_cache(maxsize=128)
def _resolve_tank_textures_cached(
    norm_game_dir: str,
    hd_pkg_stamps: tuple[tuple[str, int, int], ...],
    nation: str,
    vehicle_dir: str,
    include_chassis: bool,
    skins_chassis_tuple: tuple[str, ...],
    equipped: tuple[str, ...],
) -> tuple[Tuple[str, str, int, int, int, int, str, str], ...]:
    use_disk = not _is_temp_dir_path(norm_game_dir)
    disk_key = ""
    if use_disk:
        disk_key = _discovery_key_hash([
            norm_game_dir, hd_pkg_stamps, nation, vehicle_dir, include_chassis, skins_chassis_tuple, equipped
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

    for package_stamp in hd_pkg_stamps:
        pkg_path = package_stamp[0]
        pkg_name = os.path.basename(pkg_path)
        try:
            entries = _tank_members_by_vehicle(package_stamp).get(prefix)
            if not entries:
                continue
            with zipfile.ZipFile(pkg_path, "r") as zf:
                for entry in entries:
                    tex_type = "ANM" if entry.endswith("_ANM_hd.dds") else "AM"
                    rel = entry[len(prefix):]
                    rel_low = rel.lower()
                    if is_excluded_tank_texture(rel_low):
                        continue
                    parts = rel_low.split("/", 2)
                    skin_dir = parts[1] if len(parts) == 3 and parts[0] in ("_skin", "_skins") else None
                    if skin_dir is not None and skin_dir not in equipped:
                        continue
                    if "chassis" in rel_low:
                        if not (include_chassis or (skin_dir and skin_dir in skins_chassis_set)):
                            continue

                    rel_base = rel[:-7]  # strip "_hd.dds"
                    if rel_base in seen_rel:
                        continue

                    with zf.open(entry, "r") as f:
                        hdr = wot_common.parse_dds_header(f.read(128))

                    vw, vh, fourcc = hdr["width"], hdr["height"], hdr["fourcc"]
                    seen_rel.add(rel_base)
                    results.append((rel_base, pkg_name, vw, vh, vw, vh, fourcc, tex_type))
        except (zipfile.BadZipFile, OSError, ValueError):
            continue

    results.sort(key=lambda t: t[0])
    out = tuple(results)
    if use_disk and out:
        with _DISCOVERY_CACHE_LOCK:
            _load_discovery_disk_locked()
            _DISCOVERY_DISK_DATA["tanks"][disk_key] = [list(r) for r in out]
            _DISCOVERY_DISK_DATA["tanks"].move_to_end(disk_key)
            _mark_or_flush_discovery_disk_locked()
    return out


def resolve_tank_textures(
    game_dir: str,
    nation: str,
    vehicle_dir: str,
    include_chassis: bool = False,
    include_skins_chassis: Sequence[str] = (),
    am_scale: int = 4,
    anm_scale: int = 2,
    include_skipped: bool = False,
    equipped: Collection[str] = (),
) -> List[Tuple[str, str, int, int, int, int, str, str]]:
    """Resolve all _AM_hd.dds and _ANM_hd.dds textures for a vehicle across mounted HD pkgs."""
    hd_pkgs = _mounted_hd_vehicle_pkgs(game_dir)
    if not hd_pkgs:
        return []
    norm_game_dir = os.path.normcase(os.path.abspath(game_dir))
    hd_stamps = _package_stamps(sorted(hd_pkgs))
    raw = _resolve_tank_textures_cached(
        norm_game_dir,
        hd_stamps,
        nation,
        vehicle_dir,
        bool(include_chassis),
        tuple(sorted(s.lower() for s in include_skins_chassis or ())),
        tuple(sorted(s.lower() for s in equipped)),
    )
    resolved: List[Tuple[str, str, int, int, int, int, str, str]] = []
    for rel_base, pkg_name, vw, vh, _cw, _ch, fourcc, tex_type in raw:
        scale = anm_scale if tex_type == "ANM" else am_scale
        target = compute_tank_target(vw, vh, scale)
        if target is None:
            if include_skipped:
                resolved.append((rel_base, pkg_name, vw, vh, vw, vh, fourcc, tex_type))
            continue
        resolved.append((rel_base, pkg_name, vw, vh, target[0], target[1], fourcc, tex_type))
    return resolved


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
    palette: tuple[tuple[int, int, int, int], ...] = ()

    @property
    def output_entries(self) -> tuple[str, ...]:
        return (self.entry, self.source) if self.split else (self.entry,)


_IDENTITY_CAMO_PALETTE_RGB = ((255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255))


def _parse_camo_palette(camo_node: Any) -> tuple[tuple[int, int, int, int], ...]:
    pals = camo_node.find("palettes")
    if not pals or not pals.children:
        return ()
    pal = pals.children[0]
    colors: list[tuple[int, int, int, int]] = []
    for idx in range(4):
        raw = pal.find_value(f"c{idx}")
        if raw is None:
            colors.append((0, 0, 0, 0))
            continue
        parts = str(raw).strip().split()
        if len(parts) != 4:
            return ()
        try:
            rgba = tuple(max(0, min(255, int(p))) for p in parts)
        except ValueError:
            return ()
        colors.append((rgba[0], rgba[1], rgba[2], rgba[3]))
    result = tuple(colors)
    if result[:3] == _IDENTITY_CAMO_PALETTE_RGB:
        return ()
    return result


def _camo_labels(
    data: bytes,
    labels: Dict[str, set[str]],
    messages: Path,
    palettes: Optional[Dict[str, tuple[tuple[int, int, int, int], ...]]] = None,
) -> None:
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
            if palettes is not None and isinstance(texture, str):
                parsed = _parse_camo_palette(camo)
                if parsed:
                    palettes.setdefault(texture.casefold(), parsed)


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
                        k: CamoTexture(**{
                            **v,
                            "aliases": tuple(v.get("aliases", ())),
                            "palette": tuple(tuple(c) for c in v.get("palette", ())),
                        })
                        for k, v in cached.items()
                    }
                except (TypeError, ValueError):
                    pass

    entries: Dict[str, tuple[str, str, int, int, str, int]] = {}
    labels: Dict[str, set[str]] = {}
    palettes: Dict[str, tuple[tuple[int, int, int, int], ...]] = {}
    messages = Path(game_dir) / "res" / "text" / "lc_messages"
    for pkg, _, _ in packages:
        try:
            with zipfile.ZipFile(pkg) as zf:
                for member in zf.infolist():
                    entry = member.filename
                    key = entry.casefold()
                    if key.endswith("scripts/item_defs/customization/camouflages/list.xml"):
                        try:
                            _camo_labels(zf.read(member), labels, messages, palettes)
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
                                   cache_key, aliases[0] if aliases else stem, aliases, nation, hd is not None,
                                   palettes.get(key, ()))
    if use_disk and result:
        with _DISCOVERY_CACHE_LOCK:
            _load_discovery_disk_locked()
            _DISCOVERY_DISK_DATA["camos"][disk_key] = {
                k: {**asdict(v), "aliases": list(v.aliases), "palette": [list(c) for c in v.palette]}
                for k, v in result.items()
            }
            _DISCOVERY_DISK_DATA["camos"].move_to_end(disk_key)
            _mark_or_flush_discovery_disk_locked()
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


def rescan_client_catalogs(game_dir: str) -> None:
    """Refresh client catalogs and discard cached discovery."""
    _detect_client_paths_cached.cache_clear()
    if not detect_client_paths(game_dir)["valid"]:
        return

    with _CATALOG_CACHE_LOCK:
        _CATALOG_CACHE.clear()
    _resolve_tank_textures_cached.cache_clear()
    _tank_members_by_vehicle.cache_clear()
    _resolve_camo_specs_cached.cache_clear()
    _scan_camos.cache_clear()
    _vehicle_icon_index.cache_clear()
    with _DISCOVERY_CACHE_LOCK:
        _load_discovery_disk_locked()
        for entries in _DISCOVERY_DISK_DATA.values():
            entries.clear()
        _save_discovery_disk_locked()

    with batch_discovery_cache():
        scan_vehicle_catalog(game_dir)
        scan_camo_catalog(game_dir)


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
            for entry in wot_common.get_zip_toc(pkg).namelist:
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


@lru_cache(maxsize=8)
def _map_icon_index(packages: tuple[tuple[str, int, int], ...]) -> dict[str, tuple[str, str]]:
    prefix = "gui/maps/icons/map/"
    base = {}
    small = {}
    stats = {}
    for pkg, _, _ in packages:
        try:
            for entry in wot_common.get_zip_toc(pkg).namelist:
                if not entry.startswith(prefix) or not entry.endswith(".png"):
                    continue
                name = entry[len(prefix):]
                key = Path(name).stem.casefold()
                if not key:
                    continue
                if "/" not in name:
                    base.setdefault(key, (pkg, entry))
                elif name.startswith("small/") and name.count("/") == 1:
                    small.setdefault(key, (pkg, entry))
                elif name.startswith("stats/") and name.count("/") == 1:
                    stats.setdefault(key, (pkg, entry))
        except (OSError, zipfile.BadZipFile):
            continue
    return {**stats, **base, **small}


def map_icon(game_dir: str, map_name: str) -> Optional[tuple[str, str]]:
    name = str(map_name or "").strip()
    if not name or not re.fullmatch(r"[A-Za-z0-9_.\-]+", name):
        return None
    paths = detect_client_paths(game_dir)["packages"]
    gui_packages = [p for p in paths if os.path.basename(p).lower().startswith("gui")]
    return _map_icon_index(_package_stamps(gui_packages)).get(name.casefold())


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


def camo_source_signatures(specs: list[CamoTexture], upscale_mode="ai") -> dict[str, str]:
    return {
        item.entry: f"{item.cache_key}:{item.target_width}x{item.target_height}:{item.encoding}:r{CAMO_RECIPE_VERSION}" + ("" if upscale_mode == "ai" else f":{upscale_mode}")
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


def camo_archive_matches(archive: str, specs: list[CamoTexture], upscale_mode="ai") -> bool:
    expected = {f"res/{entry}".lower() for item in specs for entry in item.output_entries}
    meta = _camo_archive_meta(archive)
    if meta is None:
        return False
    entries, source_manifest = meta
    return entries == expected and source_manifest == camo_source_signatures(specs, upscale_mode)


def normalize_defaults(raw: Any, upscale_mode="ai") -> Dict[str, int]:
    """Return global default scales merged over DEFAULT_SCALES with strict int validation."""
    out = dict(DEFAULT_SCALES)
    if upscale_mode == "fast":
        out.update(tank_am_scale=2, camo_scale=2)
    if not isinstance(raw, dict):
        return out
    valid_choices = {
        "tank_am_scale": (2, 4),
        "tank_anm_scale": (1, 2, 4),
        "camo_scale": (2, 4),
        "attachment_scale": (2, 4),
    }
    for key, allowed in valid_choices.items():
        val = raw.get(key)
        if type(val) is int and val in allowed:
            out[key] = val
    return out


def effective_tank_am_scale(tank_entry: Dict[str, Any], config: Optional[Dict[str, Any]] = None) -> int:
    """Return effective AM scale (2 or 4) for a tank entry, falling back to global defaults."""
    val = tank_entry.get("am_scale")
    if type(val) is int and val in (2, 4):
        return val
    return normalize_defaults((config or {}).get("defaults"), (config or {}).get("upscale_mode"))["tank_am_scale"]


def effective_tank_anm_scale(tank_entry: Dict[str, Any], config: Optional[Dict[str, Any]] = None) -> int:
    """Return effective ANM scale (1, 2, or 4) for a tank entry, falling back to global defaults."""
    val = tank_entry.get("anm_scale")
    if type(val) is int and val in (1, 2, 4):
        return val
    return normalize_defaults((config or {}).get("defaults"))["tank_anm_scale"]


def effective_camo_scale(config: Optional[Dict[str, Any]] = None) -> int:
    """Return effective camouflage scale (2 or 4), falling back to global defaults."""
    cfg = config or {}
    val = cfg.get("camo_scale")
    if type(val) is int and val in (2, 4):
        return val
    return normalize_defaults(cfg.get("defaults"), cfg.get("upscale_mode"))["camo_scale"]


def effective_attachment_scale(config: Optional[Dict[str, Any]] = None) -> int:
    """3D attachment upscale factor (2 or 4) from the global defaults; 2 when unset."""
    return normalize_defaults((config or {}).get("defaults"))["attachment_scale"]


def default_config(game_dir: Optional[str] = None) -> Dict[str, Any]:
    """Return machine-neutral defaults: no tanks, conservative VRAM profile, auto compute.

    Nothing here may describe one particular PC; first_run_config() adds what is detected.
    """
    from .wot_locate import FALLBACK_GAME_DIR
    return {
        "game_dir": game_dir or FALLBACK_GAME_DIR,
        "profile": "stock",
        "am_model": DEFAULT_AM_MODEL,
        "anm_model": DEFAULT_ANM_MODEL,
        "gpu_id": 0,
        "e_cores_only": True,
        "upscale_mode": "ai",
        "compute_mode": "auto",
        "include_camos": True,
        "mark_badges": False,
        "defaults": dict(DEFAULT_SCALES),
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
    from .wot_locate import default_game_dir
    from .hw_compute import detect_dedicated_vram_bytes
    cfg = default_config(default_game_dir())
    cfg["profile"] = vram_streaming_profile(detect_dedicated_vram_bytes())
    # Start with no camouflages. This key stays out of default_config(): older configs
    # without it keep using the built-in preset list (selected_camo_paths), as before.
    cfg["camo_textures"] = []
    return cfg


CONFIG_IO_LOCK = threading.RLock()


def normalize_upscaling(cfg):
    from textures.scripts.upscale_runner import effective_texture_compute_mode

    cfg.pop("use_npu", None)
    cfg["compute_mode"] = effective_texture_compute_mode(cfg.get("compute_mode"))
    if cfg.get("upscale_mode") not in ("ai", "light", "fast"):
        cfg["upscale_mode"] = "ai"


def save_config(cfg: Dict[str, Any], config_path: str = DEFAULT_CONFIG_PATH) -> Dict[str, Any]:
    """Atomically write configuration JSON to config_path."""
    cfg = dict(cfg)
    normalize_upscaling(cfg)
    if "paths" in cfg:
        cfg["paths"] = normalize_paths(cfg["paths"])
    if isinstance(cfg.get("tanks"), list):
        wot_common.tank_package_names(cfg["tanks"])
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
        normalize_upscaling(merged)
        merged["defaults"] = normalize_defaults(loaded.get("defaults"), merged["upscale_mode"])
        merged["am_model"] = DEFAULT_AM_MODEL
        merged["anm_model"] = DEFAULT_ANM_MODEL
        if "tanks" not in loaded or not isinstance(loaded["tanks"], list):
            merged["tanks"] = defaults["tanks"]
        else:
            merged["tanks"] = [
                {**t, "wotmod": wot_common.normalize_tank_wotmod(t["key"], t.get("wotmod"))}
                if isinstance(t, dict) and t.get("key") and "wotmod" in t else t
                for t in loaded["tanks"]
            ]
            wot_common.tank_package_names(merged["tanks"])
        if "paths" in loaded:
            merged["paths"] = normalize_paths(loaded.get("paths"))
        if "ui" in loaded:
            merged["ui"] = normalize_ui_prefs(loaded.get("ui"))
        return merged


def get_tank_spec_dict(
    tank_entry: Dict[str, Any],
    game_dir: str,
    config: Optional[Dict[str, Any]] = None,
    equipped: Collection[str] = (),
) -> Dict[str, Any]:
    """Resolve a tank config entry into a full spec dict with textures."""
    nation = tank_entry["nation"]
    vehicle_dir = tank_entry["vehicle_dir"]
    key = wot_common.tank_key_for(tank_entry)
    wotmod = wot_common.normalize_tank_wotmod(key, tank_entry.get("wotmod"))
    display_name = tank_entry.get("display_name") or wot_common.vehicle_display_name(vehicle_dir)
    enabled = bool(tank_entry.get("enabled", True))
    include_chassis = bool(tank_entry.get("include_chassis", False))
    include_skins_chassis = list(tank_entry.get("include_skins_chassis") or ())
    am_override = tank_entry.get("am_scale") if type(tank_entry.get("am_scale")) is int and tank_entry.get("am_scale") in (2, 4) else None
    anm_override = tank_entry.get("anm_scale") if type(tank_entry.get("anm_scale")) is int and tank_entry.get("anm_scale") in (1, 2, 4) else None
    am_scale = effective_tank_am_scale(tank_entry, config)
    anm_scale = effective_tank_anm_scale(tank_entry, config)

    info = detect_client_paths(game_dir)
    if info["valid"]:
        textures = resolve_tank_textures(
            game_dir,
            nation,
            vehicle_dir,
            include_chassis=include_chassis,
            include_skins_chassis=include_skins_chassis,
            equipped=equipped,
            am_scale=am_scale,
            anm_scale=anm_scale,
        )
    else:
        seed = wot_common.TANK_SPECS.get(key)
        if seed is None:
            seed = next(
                (s for s in wot_common.TANK_SPECS.values() if s["vehicle_dir"] == vehicle_dir),
                None,
            )
        textures = []
        if seed:
            for rel_base, pkg_name, vw, vh, _tw, _th, fourcc, tex_type in seed["textures"]:
                parts = rel_base.lower().split("/", 2)
                if len(parts) == 3 and parts[0] in ("_skin", "_skins") and parts[1] not in equipped:
                    continue
                scale = anm_scale if tex_type == "ANM" else am_scale
                target = compute_tank_target(vw, vh, scale)
                if target is not None:
                    textures.append((rel_base, pkg_name, vw, vh, target[0], target[1], fourcc, tex_type))

    return {
        "key": key,
        "wotmod": wotmod,
        "nation": nation,
        "vehicle_dir": vehicle_dir,
        "display_name": display_name,
        "enabled": enabled,
        "include_chassis": include_chassis,
        "include_skins_chassis": include_skins_chassis,
        "equipped_styles": sorted(equipped),
        "am_scale": am_scale,
        "anm_scale": anm_scale,
        "am_scale_override": am_override,
        "anm_scale_override": anm_override,
        "textures": textures,
    }


def list_installed_models() -> List[str]:
    from pathlib import Path
    from textures.scripts.dml_upscaler import ONNX_MODELS_DIR

    return sorted(p.stem for p in Path(ONNX_MODELS_DIR).glob("*.onnx") if p.is_file() and p.stat().st_size)
