"""
wot_common.py - Shared definitions, BigWorld PackedSection codec, DDS math, and .wotmod helpers.
Optimized 3-tank 4K texture mod suite (Cruiser IV, Felice, E 50 Ausf. M) for World of Tanks.
"""

import os
import re
import struct
import base64
import threading
import zipfile
from dataclasses import dataclass
from itertools import chain
import xml.etree.ElementTree as ET
from typing import List, Dict, Tuple, Optional, Any, Iterable
from xml.sax.saxutils import escape as _xml_escape

# ==============================================================================
# 1. Canonical Mod Names and Multi-Tank Specifications
# ==============================================================================

CORE_WOTMOD = "zzz_wotgim_core.wotmod"
STREAMING_WOTMOD = "zzz_wotgim_streaming.wotmod"
CAMOS_WOTMOD = "wotgim_camos.wotmod"
ATTACHMENT_WOTMOD = "wotgim_attachments.wotmod"
REPLAY_STUDIO_WOTMOD = "wotgim_camera_studio.wotmod"
LEGACY_WOTMODS = (
    "cruiser_iv_8k_textures.wotmod",
    "z_cruiser_iv_8k_streaming.wotmod",
    "z_tank_4k_streaming.wotmod",
    "zzz_tank_4k_streaming.wotmod",
    "camos_4k.wotmod",
)
# Packages from older builds that Apply retires when it can prove they are ours.
SUPERSEDED_WOTMODS = (
    "zzz_wot_unified_v1_core.wotmod",
    "zz_eu_dynamic_tank_shadows.wotmod",
    "zz_eu_all_tanks_water_effects.wotmod",
    "zz_eu_visual_optimizations.wotmod",
    "zzz_tank_4k_streaming.wotmod",
    "zzz_wotgim_streaming.wotmod",
    "z_tank_4k_streaming.wotmod",
    "zz_shadows_300m.wotmod",
    "cruiser_iv_8k_textures.wotmod",
    "z_cruiser_iv_8k_streaming.wotmod",
    "camos_4k.wotmod",
)
# A tank package may never take one of these names.
RESERVED_WOTMODS = frozenset(name.casefold() for name in (
    CORE_WOTMOD, STREAMING_WOTMOD, CAMOS_WOTMOD, ATTACHMENT_WOTMOD, REPLAY_STUDIO_WOTMOD,
    *LEGACY_WOTMODS, *SUPERSEDED_WOTMODS,
))
_WINDOWS_DEVICE_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"]
    + [f"{port}{n}" for port in ("COM", "LPT") for n in (*"123456789", "¹", "²", "³")]
)
_INVALID_FILENAME_CHARS = frozenset('<>:"/\\|?*')
VEHICLE_DIR_RE = re.compile(r"^[A-Z][A-Za-z]*\d+_")


def vehicle_display_name(vehicle_dir: str) -> str:
    return VEHICLE_DIR_RE.sub("", vehicle_dir).replace("_", " ").strip()


def tank_key_for(entry: Dict[str, Any]) -> str:
    """Old configs can omit the key. Use the same fallback in validation and discovery."""
    return str(entry.get("key") or vehicle_display_name(entry.get("vehicle_dir", "")).lower().replace(" ", "_"))


def validate_wotmod_name(name: Any) -> str:
    """Return `name` if it is a plain Windows .wotmod file name, else raise ValueError.

    Rejects paths, separators, drive prefixes and alternate data streams (':'),
    reserved device names and names Windows would silently change.
    """
    if not isinstance(name, str) or not name:
        raise ValueError("Package name must be a .wotmod file name")
    stem = name[:-len(".wotmod")] if name.lower().endswith(".wotmod") else ""
    if (not stem.strip(" .") or len(name.encode("utf-16-le")) > 510 or name != name.strip()
            or any(ch in _INVALID_FILENAME_CHARS or ord(ch) < 32 for ch in name)
            or name.split(".", 1)[0].rstrip(" ").upper() in _WINDOWS_DEVICE_NAMES):
        raise ValueError(f"Invalid package file name: {name!r}")
    return name


def tank_wotmod_name(key: str) -> str:
    return validate_wotmod_name(f"wotgim_tank_{key}.wotmod")


def normalize_tank_wotmod(key: str, raw: Optional[str]) -> str:
    if raw is None or raw == "" or (isinstance(raw, str) and raw.lower() == f"{key}_4k.wotmod".lower()):
        return tank_wotmod_name(key)
    name = validate_wotmod_name(raw)
    if name.casefold() in RESERVED_WOTMODS:
        raise ValueError(f"Vehicle {key} can't use the package name {name}: WOT G.I.M uses it")
    return name


CORE_META_ID = "local.wotunified.v1.core"
STREAMING_META_ID = "local.tank4k.streaming"
CAMOS_META_ID = "local.tank4k.camos"
OWNED_META_ID_PREFIXES = ("local.tank4k.", "local.wotgim.", "local.wotunified.")


def tank_meta_id(key: str) -> str:
    return f"local.tank4k.{key}"


def read_wotmod_meta(path: str) -> Optional[str]:
    """meta.xml text of a .wotmod: "" when it has none, None when the archive can't be read."""
    try:
        with zipfile.ZipFile(path) as archive:
            try:
                return archive.read("meta.xml").decode("utf-8")
            except KeyError:
                return ""
    except (OSError, RuntimeError, UnicodeDecodeError, zipfile.BadZipFile):
        return None


def wotmod_meta_id(meta_xml: Optional[str]) -> Optional[str]:
    """The <id> in meta.xml text: "" when there is none, None when the text is unreadable."""
    if meta_xml is None:
        return None
    if not meta_xml:
        return ""
    try:
        ids = ET.fromstring(meta_xml).findall("id")
        if len(ids) > 1:
            return None
        return (ids[0].text or "").strip() if ids else ""
    except ET.ParseError:
        return None


def package_owner_error(path: str, meta_id: str, read_meta=read_wotmod_meta) -> str:
    """Return an empty string for a free path or matching package, otherwise a conflict message.

    A foreign, unreadable or unlabelled package is never ours: its file name alone proves nothing.
    """
    if not os.path.lexists(path):
        return ""
    name = os.path.basename(path)
    where = os.path.dirname(path)
    if os.path.islink(path) or not os.path.isfile(path):
        return f"{name} in {where} isn't a normal file, so WOT G.I.M won't replace it"
    found = wotmod_meta_id(read_meta(path))
    if found == meta_id:
        return ""
    if found is None:
        return f"{name} in {where} can't be read, so WOT G.I.M won't replace it. Move it out of the folder"
    return f"Another mod already uses the name {name} in {where}. Move it out of the folder to install ours"


def tank_package_names(tanks: Iterable[Any]) -> Dict[str, str]:
    """Map every keyed tank entry (enabled or not) to its validated package name.

    Raises ValueError when a name is invalid, reserved for another WOT G.I.M package,
    or used by two vehicles (Windows names are case-insensitive).
    """
    names: Dict[str, str] = {}
    owners: Dict[str, str] = {}
    for entry in tanks:
        if not isinstance(entry, dict):
            continue
        key = tank_key_for(entry)
        if key in names:
            raise ValueError(f"Duplicate tank key: {key}")
        name = normalize_tank_wotmod(key, entry.get("wotmod"))
        folded = name.casefold()
        if folded in owners:
            raise ValueError(f"Vehicles {owners[folded]} and {key} would both use the package {name}")
        owners[folded] = key
        names[key] = name
    return names

VRAM_PROFILES: Dict[str, Dict[str, int]] = {
    "enthusiast": {
        "flatteningFactor": 4,
        "nolimits": 8192,
        "loadrate": 120,
        "textures_tanks": 4096,
        "textures_content": 4096,
        "geometry_tanks": 512,
    },
    "midrange": {
        "flatteningFactor": 4,
        "nolimits": 4100,
        "loadrate": 60,
        "textures_tanks": 2000,
        "textures_content": 1024,
        "geometry_tanks": 256,
    },
}


def detect_wot_version(game_dir: str) -> str:
    """Detect World of Tanks client version from <game_dir>/paths.xml, falling back to version.xml."""
    if game_dir:
        paths_xml = os.path.join(game_dir, "paths.xml")
        if os.path.isfile(paths_xml):
            try:
                tree = ET.parse(paths_xml)
                for elem in tree.getroot().findall(".//Path"):
                    if elem.attrib.get("mask") == "*.wotmod" and elem.text:
                        m = re.search(r"mods[/\\](\d+\.\d+\.\d+(?:\.\d+)?)", elem.text.strip())
                        if m:
                            return m.group(1)
            except (ET.ParseError, OSError):
                pass

        version_xml = os.path.join(game_dir, "version.xml")
        if os.path.isfile(version_xml):
            try:
                with open(version_xml, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
                m = re.search(r"v\.(\d+\.\d+\.\d+(?:\.\d+)?)", content)
                if m:
                    return m.group(1)
            except OSError:
                pass
    return "2.4.2.0"

CAMO_SPECS: List[Tuple[str, str, int, int, int, int, str, str]] = [
    # Ranger Style (main_style/generic_custom_look_3)
    ("vehicles/russian/Camouflage/generic_custom_look_3_01.dds", "shared_content_sandbox-part2.pkg", 512, 512, 2048, 2048, "DXT5", "CAMO_MASK"),
    ("vehicles/russian/Camouflage/generic_custom_look_3_02.dds", "shared_content_sandbox-part1.pkg", 512, 512, 2048, 2048, "DXT5", "CAMO_MASK"),
    ("vehicles/russian/Camouflage/generic_custom_look_3_03.dds", "shared_content_sandbox-part2.pkg", 512, 512, 2048, 2048, "DXT5", "CAMO_MASK"),
    # Tankfest 2018 (Bovington_camo & special_style/bovington)
    ("vehicles/german/Camouflage/Bovington_camo.dds", "shared_content_sandbox-part2.pkg", 512, 512, 2048, 2048, "DXT5", "CAMO_MASK"),
    ("vehicles/russian/Camouflage/bovington.dds", "shared_content_sandbox-part1.pkg", 512, 512, 2048, 2048, "DXT5", "CAMO_RGB"),
    # Altbewährt Style camouflage pattern (G73_E50_Ausf_M_BPXVI_3Dst)
    ("vehicles/russian/Camouflage/bp2025_3dstyles.dds", "vehicles_level_10-part3.pkg", 512, 512, 2048, 2048, "DXT5", "CAMO_MASK"),
    # Wu Xing Element: Metal (lunar_NY_metall & lunar_NY_metall_low_bright)
    ("vehicles/russian/Camouflage/lunar_NY.dds", "shared_content_sandbox-part1.pkg", 512, 512, 2048, 2048, "DXT5", "CAMO_MASK"),
    # Map Pattern (mapbox_summer, mapbox_winter, mapbox_desert, mapbox_2022, mapbox_2023)
    ("vehicles/russian/Camouflage/mapbox_summer.dds", "shared_content_sandbox-part1.pkg", 1024, 1024, 4096, 4096, "DXT5", "CAMO_RGB"),
    ("vehicles/russian/Camouflage/mapbox_winter.dds", "shared_content_sandbox-part2.pkg", 1024, 1024, 4096, 4096, "DXT5", "CAMO_RGB"),
    ("vehicles/russian/Camouflage/mapbox_desert.dds", "shared_content_sandbox-part2.pkg", 1024, 1024, 4096, 4096, "DXT5", "CAMO_RGB"),
    ("vehicles/russian/Camouflage/mapbox_2022.dds", "shared_content_sandbox-part1.pkg", 1024, 1024, 4096, 4096, "DXT5", "CAMO_RGB"),
    ("vehicles/russian/Camouflage/mapbox_2023.dds", "shared_content_sandbox-part1.pkg", 512, 512, 2048, 2048, "DXT5", "CAMO_RGB"),
]

TANK_SPECS: Dict[str, Dict[str, Any]] = {
    "cruiser_iv": {
        "wotmod": "wotgim_tank_cruiser_iv.wotmod",
        "nation": "british",
        "vehicle_dir": "GB59_Cruiser_Mk_IV",
        "textures": [
            ("Cruiser_Mk_IV_hull_01_AM", "vehicles_level_04_hd.pkg", 2048, 2048, 4096, 4096, "DXT1", "AM"),
            ("Cruiser_Mk_IV_hull_01_ANM", "vehicles_level_04_hd.pkg", 2048, 2048, 4096, 4096, "DXT5", "ANM"),
            ("Cruiser_Mk_IV_turret_01_AM", "vehicles_level_04_hd.pkg", 1024, 2048, 2048, 4096, "DXT1", "AM"),
            ("Cruiser_Mk_IV_turret_01_ANM", "vehicles_level_04_hd.pkg", 1024, 2048, 2048, 4096, "DXT5", "ANM"),
            ("Cruiser_Mk_IV_guns_AM", "vehicles_level_04_hd.pkg", 1024, 1024, 2048, 2048, "DXT1", "AM"),
            ("Cruiser_Mk_IV_guns_ANM", "vehicles_level_04_hd.pkg", 1024, 1024, 2048, 2048, "DXT5", "ANM"),
        ],
    },
    "felice": {
        "wotmod": "wotgim_tank_felice.wotmod",
        "nation": "italy",
        "vehicle_dir": "It35_Felice",
        "textures": [
            ("Felice_hull_01_AM", "vehicles_level_09_hd-part1.pkg", 2048, 2048, 4096, 4096, "DXT1", "AM"),
            ("Felice_hull_01_ANM", "vehicles_level_09_hd-part3.pkg", 2048, 2048, 4096, 4096, "DXT5", "ANM"),
            ("Felice_turret_01_AM", "vehicles_level_09_hd-part3.pkg", 2048, 1024, 4096, 2048, "DXT1", "AM"),
            ("Felice_turret_01_ANM", "vehicles_level_09_hd-part1.pkg", 2048, 1024, 4096, 2048, "DXT5", "ANM"),
            ("Felice_guns_AM", "vehicles_level_09_hd-part1.pkg", 1024, 1024, 2048, 2048, "DXT1", "AM"),
            ("Felice_guns_ANM", "vehicles_level_09_hd-part2.pkg", 1024, 1024, 2048, 2048, "DXT5", "ANM"),
            ("_skins/It35_Felice_RL_3DSt/Felice_RL_3Dst_hull_01_AM", "particles_hd.pkg", 2048, 2048, 4096, 4096, "DXT1", "AM"),
            ("_skins/It35_Felice_RL_3DSt/Felice_RL_3Dst_hull_01_ANM", "particles_hd.pkg", 2048, 2048, 4096, 4096, "DXT5", "ANM"),
            ("_skins/It35_Felice_RL_3DSt/Felice_RL_3Dst_equipment_01_AM", "particles_hd.pkg", 2048, 1024, 4096, 2048, "DXT1", "AM"),
            ("_skins/It35_Felice_RL_3DSt/Felice_RL_3Dst_equipment_01_ANM", "particles_hd.pkg", 2048, 1024, 4096, 2048, "DXT5", "ANM"),
            ("_skins/It35_Felice_RL_3DSt/Felice_RL_3Dst_turret_01_AM", "vehicles_level_09_hd-part2.pkg", 2048, 1024, 4096, 2048, "DXT1", "AM"),
            ("_skins/It35_Felice_RL_3DSt/Felice_RL_3Dst_turret_01_ANM", "vehicles_level_09_hd-part1.pkg", 2048, 1024, 4096, 2048, "DXT5", "ANM"),
            ("_skins/It35_Felice_RL_3DSt/Felice_RL_3Dst_guns_AM", "vehicles_level_09_hd-part3.pkg", 1024, 1024, 2048, 2048, "DXT1", "AM"),
            ("_skins/It35_Felice_RL_3DSt/Felice_RL_3Dst_guns_ANM", "vehicles_level_09_hd-part3.pkg", 1024, 1024, 2048, 2048, "DXT5", "ANM"),
        ],
    },
    "e50m": {
        "wotmod": "wotgim_tank_e50m.wotmod",
        "nation": "german",
        "vehicle_dir": "G73_E50_Ausf_M",
        "textures": [
            ("E50_Ausf_M_hull_01_AM", "vehicles_level_10_hd-part2.pkg", 2048, 2048, 4096, 4096, "DXT1", "AM"),
            ("E50_Ausf_M_hull_01_ANM", "vehicles_level_10_hd-part2.pkg", 2048, 2048, 4096, 4096, "DXT5", "ANM"),
            ("E50_Ausf_M_turret_01_AM", "vehicles_level_10_hd-part3.pkg", 1024, 1024, 4096, 4096, "DXT1", "AM"),
            ("E50_Ausf_M_turret_01_ANM", "vehicles_level_10_hd-part1.pkg", 1024, 1024, 4096, 4096, "DXT5", "ANM"),
            ("E50_Ausf_M_guns_AM", "vehicles_level_10_hd-part1.pkg", 1024, 512, 2048, 1024, "DXT1", "AM"),
            ("E50_Ausf_M_guns_ANM", "vehicles_level_10_hd-part2.pkg", 1024, 512, 2048, 1024, "DXT5", "ANM"),
            ("_skin/G73_E50_Ausf_M_3DSt_ChP21/E50_Ausf_M_3DSt_ChP21_hull_01_AM", "vehicles_level_10_hd-part1.pkg", 2048, 2048, 4096, 4096, "DXT1", "AM"),
            ("_skin/G73_E50_Ausf_M_3DSt_ChP21/E50_Ausf_M_3DSt_ChP21_hull_01_ANM", "vehicles_level_10_hd-part3.pkg", 2048, 2048, 4096, 4096, "DXT5", "ANM"),
            ("_skin/G73_E50_Ausf_M_3DSt_ChP21/E50_Ausf_M_3DSt_ChP21_hull_01_2_AM", "vehicles_level_10_hd-part2.pkg", 2048, 1024, 4096, 2048, "DXT1", "AM"),
            ("_skin/G73_E50_Ausf_M_3DSt_ChP21/E50_Ausf_M_3DSt_ChP21_hull_01_2_ANM", "vehicles_level_10_hd-part1.pkg", 2048, 1024, 4096, 2048, "DXT5", "ANM"),
            ("_skin/G73_E50_Ausf_M_3DSt_ChP21/E50_Ausf_M_3DSt_ChP21_turret_01_AM", "vehicles_level_10_hd-part2.pkg", 1024, 1024, 4096, 4096, "DXT1", "AM"),
            ("_skin/G73_E50_Ausf_M_3DSt_ChP21/E50_Ausf_M_3DSt_ChP21_turret_01_ANM", "vehicles_level_10_hd-part3.pkg", 1024, 1024, 4096, 4096, "DXT5", "ANM"),
            ("_skin/G73_E50_Ausf_M_3DSt_ChP21/E50_Ausf_M_3DSt_ChP21_guns_AM", "vehicles_level_10_hd-part3.pkg", 1024, 1024, 2048, 2048, "DXT1", "AM"),
            ("_skin/G73_E50_Ausf_M_3DSt_ChP21/E50_Ausf_M_3DSt_ChP21_guns_ANM", "vehicles_level_10_hd-part2.pkg", 1024, 1024, 2048, 2048, "DXT5", "ANM"),
            ("_skin/G73_E50_Ausf_M_BPXVI_3Dst/E50_Ausf_M_BPXVI_3Dst_hull_01_AM", "particles_hd.pkg", 2048, 2048, 4096, 4096, "DXT1", "AM"),
            ("_skin/G73_E50_Ausf_M_BPXVI_3Dst/E50_Ausf_M_BPXVI_3Dst_hull_01_ANM", "particles_hd.pkg", 2048, 2048, 4096, 4096, "DXT5", "ANM"),
            ("_skin/G73_E50_Ausf_M_BPXVI_3Dst/E50_Ausf_M_BPXVI_3Dst_equipment_AM", "particles_hd.pkg", 2048, 1024, 4096, 2048, "DXT1", "AM"),
            ("_skin/G73_E50_Ausf_M_BPXVI_3Dst/E50_Ausf_M_BPXVI_3Dst_equipment_ANM", "particles_hd.pkg", 2048, 1024, 4096, 2048, "DXT5", "ANM"),
            ("_skin/G73_E50_Ausf_M_BPXVI_3Dst/E50_Ausf_M_BPXVI_3Dst_chassis_01_AM", "vehicles_level_10_hd-part1.pkg", 1024, 512, 2048, 1024, "DXT1", "AM"),
            ("_skin/G73_E50_Ausf_M_BPXVI_3Dst/E50_Ausf_M_BPXVI_3Dst_chassis_01_ANM", "vehicles_level_10_hd-part2.pkg", 1024, 512, 2048, 1024, "DXT5", "ANM"),
            ("_skin/G73_E50_Ausf_M_BPXVI_3Dst/E50_Ausf_M_BPXVI_3Dst_leafs_AM", "particles_hd.pkg", 256, 256, 1024, 1024, "DXT5", "AM"),
            ("_skin/G73_E50_Ausf_M_BPXVI_3Dst/E50_Ausf_M_BPXVI_3Dst_leafs_ANM", "particles_hd.pkg", 256, 256, 1024, 1024, "DXT5", "ANM"),
            ("_skin/G73_E50_Ausf_M_BPXVI_3Dst/E50_Ausf_M_BPXVI_3Dst_net_AM", "particles_hd.pkg", 512, 512, 2048, 2048, "DXT1", "AM"),
            ("_skin/G73_E50_Ausf_M_BPXVI_3Dst/E50_Ausf_M_BPXVI_3Dst_net_ANM", "particles_hd.pkg", 512, 512, 2048, 2048, "DXT5", "ANM"),
            ("_skin/G73_E50_Ausf_M_BPXVI_3Dst/E50_Ausf_M_BPXVI_3Dst_turret_01_AM", "vehicles_level_10_hd-part2.pkg", 2048, 1024, 4096, 2048, "DXT1", "AM"),
            ("_skin/G73_E50_Ausf_M_BPXVI_3Dst/E50_Ausf_M_BPXVI_3Dst_turret_01_ANM", "vehicles_level_10_hd-part3.pkg", 2048, 1024, 4096, 2048, "DXT5", "ANM"),
            ("_skin/G73_E50_Ausf_M_BPXVI_3Dst/E50_Ausf_M_BPXVI_3Dst_guns_AM", "vehicles_level_10_hd-part2.pkg", 1024, 512, 2048, 1024, "DXT1", "AM"),
            ("_skin/G73_E50_Ausf_M_BPXVI_3Dst/E50_Ausf_M_BPXVI_3Dst_guns_ANM", "vehicles_level_10_hd-part2.pkg", 1024, 512, 2048, 1024, "DXT5", "ANM"),
            ("_skin/Halloween_3Dst/E50_Ausf_M_Hallowen_3Dst_hull_01_AM", "vehicles_level_10_hd-part3.pkg", 2048, 2048, 4096, 4096, "DXT1", "AM"),
            ("_skin/Halloween_3Dst/E50_Ausf_M_Hallowen_3Dst_hull_01_ANM", "vehicles_level_10_hd-part2.pkg", 2048, 2048, 4096, 4096, "DXT5", "ANM"),
            ("_skin/Halloween_3Dst/E50_Ausf_M_Hallowen_3Dst_hull_01_2_AM", "vehicles_level_10_hd-part2.pkg", 1024, 1024, 2048, 2048, "DXT1", "AM"),
            ("_skin/Halloween_3Dst/E50_Ausf_M_Hallowen_3Dst_hull_01_2_ANM", "vehicles_level_10_hd-part1.pkg", 1024, 1024, 2048, 2048, "DXT5", "ANM"),
            ("_skin/Halloween_3Dst/E50_Ausf_M_Hallowen_3Dst_turret_01_AM", "vehicles_level_10_hd-part2.pkg", 1024, 1024, 4096, 4096, "DXT1", "AM"),
            ("_skin/Halloween_3Dst/E50_Ausf_M_Hallowen_3Dst_turret_01_ANM", "vehicles_level_10_hd-part1.pkg", 1024, 1024, 4096, 4096, "DXT5", "ANM"),
            ("_skin/Halloween_3Dst/E50_Ausf_M_Hallowen_3Dst_guns_AM", "vehicles_level_10_hd-part1.pkg", 1024, 512, 2048, 1024, "DXT1", "AM"),
            ("_skin/Halloween_3Dst/E50_Ausf_M_Hallowen_3Dst_guns_ANM", "vehicles_level_10_hd-part3.pkg", 1024, 512, 2048, 1024, "DXT5", "ANM"),
        ],
    },
}

# ==============================================================================
# 2. DDS Parsing, Math, and Header Generation
# ==============================================================================

def calc_dxt_mip_size(width: int, height: int, fourcc: str) -> int:
    """Calculate unpadded byte size for a single DXT1 or DXT5 mip level."""
    blocks_w = max(1, (width + 3) // 4)
    blocks_h = max(1, (height + 3) // 4)
    block_bytes = 8 if fourcc == "DXT1" else 16
    return blocks_w * blocks_h * block_bytes


def calc_total_dds_size(width: int, height: int, mips: int, fourcc: str) -> int:
    """Calculate exact expected byte size for header (128 bytes) + all mip levels."""
    total = 128
    w, h = width, height
    for _ in range(mips):
        total += calc_dxt_mip_size(w, h, fourcc)
        w = max(1, w // 2)
        h = max(1, h // 2)
    return total


def build_dds_header(
    width: int,
    height: int,
    mips: int,
    fourcc: str,
    pitch_or_linear: Optional[int] = None,
    is_hd: bool = False,
) -> bytes:
    """Constructs a standard 128-byte Microsoft DirectDraw Surface (DDS) binary header."""
    dw_magic = b"DDS "
    dw_size = 124
    dw_flags = 0x000A1007  # DDSD_CAPS | DDSD_HEIGHT | DDSD_WIDTH | DDSD_PIXELFORMAT | DDSD_MIPMAPCOUNT | DDSD_LINEARSIZE
    dw_height = height
    dw_width = width
    if pitch_or_linear is None:
        pitch_or_linear = calc_dxt_mip_size(width, height, fourcc)
    dw_pitch_or_linear_size = pitch_or_linear
    dw_depth = 1
    dw_mipmap_count = mips
    dw_reserved1 = b"\x00" * 44

    # DDPF_FOURCC = 0x4
    ddpf_size = 32
    ddpf_flags = 0x00000004
    ddpf_fourcc = fourcc.encode("latin1")
    ddpf_rgb_bitcount = 0
    ddpf_r_bitmask = 0
    ddpf_g_bitmask = 0
    ddpf_b_bitmask = 0
    ddpf_a_bitmask = 0

    # DDSCAPS_TEXTURE = 0x1000; with mips: DDSCAPS_COMPLEX (0x8) | DDSCAPS_MIPMAP (0x400000)
    dw_caps = 0x00001000 if is_hd or mips <= 1 else 0x00401008
    dw_caps2 = 0
    dw_caps3 = 0
    dw_caps4 = 0
    dw_reserved2 = 0

    header = bytearray(128)
    struct.pack_into(
        "<4sIIIIIII",
        header, 0,
        dw_magic, dw_size, dw_flags, dw_height, dw_width, dw_pitch_or_linear_size, dw_depth, dw_mipmap_count
    )
    header[32:76] = dw_reserved1
    struct.pack_into(
        "<II4sIIIII",
        header, 76,
        ddpf_size, ddpf_flags, ddpf_fourcc, ddpf_rgb_bitcount, ddpf_r_bitmask, ddpf_g_bitmask, ddpf_b_bitmask, ddpf_a_bitmask
    )
    struct.pack_into(
        "<IIIII",
        header, 108,
        dw_caps, dw_caps2, dw_caps3, dw_caps4, dw_reserved2
    )
    return bytes(header)


def parse_dds_header(data: bytes) -> Dict[str, Any]:
    """Inspects and parses a 128-byte DDS header."""
    if len(data) < 128:
        raise ValueError(f"DDS data truncated: only {len(data)} bytes")
    if data[:4] != b"DDS ":
        raise ValueError(f"Invalid DDS magic: {data[:4]!r}")

    size, flags, height, width, pitch_or_linear_size, depth, mipmaps = struct.unpack("<IIIIIII", data[4:32])
    if size != 124:
        raise ValueError(f"Invalid DDS dwSize: {size}")

    pf_size, pf_flags, fourcc_raw, rgb_bitcount, r_mask, g_mask, b_mask, a_mask = struct.unpack(
        "<II4sIIIII", data[76:108]
    )
    caps, caps2, caps3, caps4 = struct.unpack("<IIII", data[108:124])
    fourcc = fourcc_raw.decode("latin1", errors="replace")
    effective_mips = max(1, mipmaps)
    expected_size = calc_total_dds_size(width, height, effective_mips, fourcc)

    return {
        "width": width,
        "height": height,
        "mips": effective_mips,
        "raw_mipmaps": mipmaps,
        "fourcc": fourcc,
        "caps": caps,
        "flags": flags,
        "expected_size": expected_size,
        "actual_size": len(data),
    }

# ==============================================================================
# 3. BigWorld Binary XML (PackedSection) Codec
# ==============================================================================

PACKED_MAGIC = b"EN\xa1b"
BW_VERSION = 0

TYPE_SECTION = 0
TYPE_STRING = 1
TYPE_INT = 2
TYPE_FLOAT = 3
TYPE_BOOL = 4
TYPE_BLOB = 5

TYPE_NAMES = {
    TYPE_SECTION: "section",
    TYPE_STRING: "string",
    TYPE_INT: "int",
    TYPE_FLOAT: "float",
    TYPE_BOOL: "bool",
    TYPE_BLOB: "blob",
}


def decode_val(val_type: int, raw_bytes: bytes) -> Any:
    """Decodes raw binary value slice into a typed Python object."""
    if val_type == TYPE_STRING:
        return raw_bytes.decode("utf-8", errors="replace")
    elif val_type == TYPE_INT:
        if len(raw_bytes) == 0:
            return 0
        return int.from_bytes(raw_bytes, byteorder="little", signed=True)
    elif val_type == TYPE_FLOAT:
        count = len(raw_bytes) // 4
        if count == 0:
            return ()
        floats = struct.unpack(f"<{count}f", raw_bytes)
        return floats[0] if count == 1 else floats
    elif val_type == TYPE_BOOL:
        if len(raw_bytes) == 0:
            return False
        return raw_bytes[0] != 0
    elif val_type == TYPE_BLOB:
        return raw_bytes
    return raw_bytes


def encode_val(val_type: int, value: Any) -> bytes:
    """Encodes typed Python object into raw binary value bytes."""
    if val_type == TYPE_STRING:
        if isinstance(value, str):
            return value.encode("utf-8")
        return str(value).encode("utf-8")
    elif val_type == TYPE_INT:
        if isinstance(value, str):
            value = int(value.strip())
        elif isinstance(value, float):
            value = int(value)
        elif not isinstance(value, int):
            value = 0
        if value == 0:
            return b""
        if -128 <= value <= 127:
            return value.to_bytes(1, byteorder="little", signed=True)
        if -32768 <= value <= 32767:
            return value.to_bytes(2, byteorder="little", signed=True)
        return value.to_bytes(4, byteorder="little", signed=True)
    elif val_type == TYPE_FLOAT:
        if isinstance(value, (int, float)):
            vals = [float(value)]
        elif isinstance(value, (list, tuple)):
            vals = [float(x) for x in value]
        elif isinstance(value, str):
            vals = [float(x) for x in value.split()]
        else:
            vals = [0.0]
        return struct.pack(f"<{len(vals)}f", *vals)
    elif val_type == TYPE_BOOL:
        if isinstance(value, str):
            v_lower = value.strip().lower()
            b = v_lower in ("true", "1", "yes")
        else:
            b = bool(value)
        return b"\x01" if b else b""
    elif val_type == TYPE_BLOB:
        if isinstance(value, bytes):
            return value
        if isinstance(value, str):
            try:
                return base64.b64decode(value.strip())
            except Exception:
                return value.encode("utf-8")
        return bytes(value)
    return b""


class BWNode:
    """Represents a node in the BigWorld DataSection hierarchy."""

    def __init__(
        self,
        name: str = "",
        val_type: int = TYPE_SECTION,
        value: Any = None,
        self_type: int = TYPE_STRING,
        self_value: Any = None,
    ):
        self.name: str = name
        self.val_type: int = val_type
        self.value: Any = value
        self.self_type: int = self_type
        self.self_value: Any = self_value
        self.children: List["BWNode"] = []

    def __repr__(self) -> str:
        if self.val_type == TYPE_SECTION:
            return f"BWNode(section <{self.name}>, {len(self.children)} children)"
        return f"BWNode(<{self.name}> [{TYPE_NAMES.get(self.val_type, self.val_type)}] = {repr(self.value)})"

    def __eq__(self, other: Any) -> bool:
        if not isinstance(other, BWNode):
            return NotImplemented
        return (
            self.name == other.name
            and self.val_type == other.val_type
            and self.value == other.value
            and self.children == other.children
        )

    def find(self, path: str) -> Optional["BWNode"]:
        parts = path.strip("/").split("/")
        curr: Optional["BWNode"] = self
        for part in parts:
            if curr is None:
                return None
            curr = next((c for c in curr.children if c.name == part), None)
        return curr

    def find_value(self, path: str, default: Any = None) -> Any:
        node = self.find(path)
        if node is not None:
            return node.value
        return default

    def set_value(self, path: str, value: Any, val_type: Optional[int] = None) -> "BWNode":
        parts = path.strip("/").split("/")
        curr = self
        for part in parts[:-1]:
            nxt = next((c for c in curr.children if c.name == part), None)
            if nxt is None:
                nxt = BWNode(part, TYPE_SECTION)
                curr.children.append(nxt)
            curr = nxt
        leaf_name = parts[-1]
        leaf = next((c for c in curr.children if c.name == leaf_name), None)
        if leaf is None:
            if val_type is None:
                if isinstance(value, bool):
                    val_type = TYPE_BOOL
                elif isinstance(value, int):
                    val_type = TYPE_INT
                elif isinstance(value, float):
                    val_type = TYPE_FLOAT
                else:
                    val_type = TYPE_STRING
            leaf = BWNode(leaf_name, val_type, value)
            curr.children.append(leaf)
        else:
            leaf.value = value
            if val_type is not None:
                leaf.val_type = val_type
        return leaf


def bw_path_matches(node: BWNode, target: str) -> bool:
    """Returns True if a BWNode's <path> child matches target (handling base64-encoded bytes)."""
    val = node.find_value("path")
    if isinstance(val, bytes):
        val = base64.b64encode(val).decode("ascii")
    return str(val or "") == target


def decode_packed_xml(data: bytes) -> BWNode:
    """Decodes BigWorld PackedSection binary bytes into a BWNode tree."""
    if len(data) < 5 or data[:4] != PACKED_MAGIC:
        raise ValueError(f"Invalid magic {data[:4]!r}, expected {PACKED_MAGIC!r}")

    version = data[4]
    if version != BW_VERSION:
        raise ValueError(f"Unsupported PackedSection version {version}")

    offset = 5
    strings: List[str] = []
    while True:
        end = data.find(b"\x00", offset)
        if end == -1:
            raise ValueError("Unterminated string table in PackedSection")
        if end == offset:
            offset += 1
            break
        strings.append(data[offset:end].decode("utf-8", errors="replace"))
        offset = end + 1

    def parse_section(pos: int) -> Tuple[BWNode, int]:
        n_children, = struct.unpack_from("<H", data, pos)
        pos_after_n = pos + 2
        self_desc, = struct.unpack_from("<I", data, pos_after_n)
        pos_after_self = pos_after_n + 4
        self_type = self_desc >> 28
        self_end = self_desc & 0x0FFFFFFF

        cur_pos = pos_after_self
        children_meta = []
        for _ in range(n_children):
            name_idx, desc = struct.unpack_from("<HI", data, cur_pos)
            cur_pos += 6
            c_type = desc >> 28
            c_end = desc & 0x0FFFFFFF
            c_name = strings[name_idx] if name_idx < len(strings) else f"str_{name_idx}"
            children_meta.append((c_name, c_type, c_end))

        data_base = cur_pos
        node = BWNode(val_type=TYPE_SECTION, self_type=self_type)
        if self_end > 0:
            raw_self = data[data_base : data_base + self_end]
            node.self_value = decode_val(self_type, raw_self)

        prev_end = self_end
        for c_name, c_type, c_end in children_meta:
            c_slice = data[data_base + prev_end : data_base + c_end]
            if c_type == TYPE_SECTION:
                child_node, _ = parse_section(data_base + prev_end)
                child_node.name = c_name
                node.children.append(child_node)
            else:
                decoded_val = decode_val(c_type, c_slice)
                child_node = BWNode(name=c_name, val_type=c_type, value=decoded_val)
                node.children.append(child_node)
            prev_end = c_end

        total_consumed = (data_base - pos) + prev_end
        return node, total_consumed

    root, _ = parse_section(offset)
    return root


def encode_packed_xml(root: BWNode) -> bytes:
    """Encodes a BWNode tree into BigWorld PackedSection binary bytes."""
    strings_set: set = set()

    def collect_strings(node: BWNode):
        for c in node.children:
            strings_set.add(c.name)
            collect_strings(c)

    collect_strings(root)
    string_table = sorted(list(strings_set))
    str_map = {s: i for i, s in enumerate(string_table)}

    def serialize_node(node: BWNode) -> bytes:
        child_records: List[Tuple[str, int, bytes]] = []
        for c in node.children:
            if c.val_type == TYPE_SECTION:
                c_bytes = serialize_node(c)
            else:
                c_bytes = encode_val(c.val_type, c.value)
            child_records.append((c.name, c.val_type, c_bytes))

        if node.self_value is not None:
            self_type = node.self_type if node.self_type is not None else TYPE_STRING
            self_bytes = encode_val(self_type, node.self_value)
        else:
            self_type = 1
            self_bytes = b""

        self_end = len(self_bytes)
        curr_end = self_end
        descriptors = []
        for name, c_type, c_bytes in child_records:
            curr_end += len(c_bytes)
            name_idx = str_map[name]
            desc = (c_type << 28) | (curr_end & 0x0FFFFFFF)
            descriptors.append(struct.pack("<HI", name_idx, desc))

        self_desc = (self_type << 28) | (self_end & 0x0FFFFFFF)
        header = struct.pack("<HI", len(node.children), self_desc)
        data_block = self_bytes + b"".join(r[2] for r in child_records)
        return header + b"".join(descriptors) + data_block

    st_bytes = b"".join(s.encode("utf-8") + b"\x00" for s in string_table) + b"\x00"
    header = PACKED_MAGIC + bytes([BW_VERSION]) + st_bytes
    body = serialize_node(root)
    return header + body

# ==============================================================================
# 4. .wotmod Archive Builder (ZIP_STORED)
# ==============================================================================

def camo_archive_paths(archive: str) -> Optional[set[str]]:
    try:
        with zipfile.ZipFile(archive) as zf:
            return {entry[4:] for entry in zf.namelist() if entry.startswith("res/") and entry.lower().endswith(".dds")}
    except (OSError, zipfile.BadZipFile):
        return None


def write_wotmod_stored(
    output_path: str,
    entries: Dict[str, bytes] | Iterable[Tuple[str, bytes]],
    meta: Optional[Dict[str, str]] = None,
) -> int:
    """
    Creates a deterministic, uncompressed .wotmod zip archive (ZIP_STORED, compress_type=0).
    Required by World of Tanks package/VFS loader.
    """
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    meta_xml = None
    if meta is not None:
        meta_xml = (
            f"<root>"
            f"<id>{_xml_escape(meta.get('id', ''))}</id>"
            f"<version>{_xml_escape(meta.get('version', '1.1.0'))}</version>"
            f"<name>{_xml_escape(meta.get('name', ''))}</name>"
            f"<description>{_xml_escape(meta.get('description', ''))}</description>"
            f"</root>\n"
        ).encode("utf-8")
    if isinstance(entries, dict):
        all_entries = sorted(({**entries, "meta.xml": meta_xml} if meta_xml is not None else entries).items())
    else:
        all_entries = chain([("meta.xml", meta_xml)] if meta_xml is not None else [], entries)
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_STORED) as zf:
        for filename, data in all_entries:
            zi = zipfile.ZipInfo(filename=filename, date_time=(2026, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_STORED
            zf.writestr(zi, data)
    return os.path.getsize(output_path)


@dataclass(frozen=True)
class ZipToc:
    """Cached central directory metadata for a zip/.pkg/.wotmod archive."""

    namelist: Tuple[str, ...]
    nameset: frozenset
    infolist: Tuple[zipfile.ZipInfo, ...]
    info_by_name: Dict[str, zipfile.ZipInfo]
    lower_to_name: Dict[str, str]


_ZIP_TOC_LOCK = threading.Lock()
_ZIP_TOC_CACHE: Dict[str, Tuple[Tuple[int, int], ZipToc]] = {}


def get_zip_toc(archive_path: str) -> ZipToc:
    """Return cached ZipToc for archive_path, invalidated on (mtime_ns, size) change."""
    norm_path = os.path.normcase(os.path.abspath(archive_path))
    st = os.stat(norm_path)
    sig = (st.st_mtime_ns, st.st_size)
    with _ZIP_TOC_LOCK:
        cached = _ZIP_TOC_CACHE.get(norm_path)
        if cached is not None and cached[0] == sig:
            return cached[1]
    with zipfile.ZipFile(norm_path, "r") as zf:
        infos = tuple(zf.infolist())
    names = tuple(zi.filename for zi in infos)
    toc = ZipToc(
        namelist=names,
        nameset=frozenset(names),
        infolist=infos,
        info_by_name={zi.filename: zi for zi in infos},
        lower_to_name={zi.filename.lower(): zi.filename for zi in infos},
    )
    with _ZIP_TOC_LOCK:
        _ZIP_TOC_CACHE[norm_path] = (sig, toc)
    return toc


def clear_zip_toc_cache() -> None:
    """Clear the in-memory zip central directory cache."""
    with _ZIP_TOC_LOCK:
        _ZIP_TOC_CACHE.clear()
