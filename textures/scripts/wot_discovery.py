"""
wot_discovery.py - Dynamic World of Tanks client discovery, catalog scanning,
texture resolution, smart 4K target sizing, and config management.
"""

import glob
import json
import os
import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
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
DEFAULT_CONFIG_PATH = os.path.join(REPO_ROOT, "config.json")

_VEHICLE_DIR_RE = re.compile(r"^[A-Z][A-Za-z]*\d+_")
_LEVEL_PKG_RE = re.compile(r"vehicles_level_(\d+)_hd", re.IGNORECASE)
_CATALOG_CACHE: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}


def _clean_display_name(vehicle_dir: str) -> str:
    """Strip nation/tier prefix (e.g. GB59_, G73_, It35_) and replace underscores with spaces."""
    return _VEHICLE_DIR_RE.sub("", vehicle_dir).replace("_", " ").strip()


def _is_hd_vehicle_pkg(pkg_name: str) -> bool:
    low = pkg_name.lower()
    return (low.startswith("vehicles_level_") and "_hd" in low and low.endswith(".pkg")) or low == "particles_hd.pkg"


def detect_client_paths(game_dir: str) -> Dict[str, Any]:
    """Detect WoT client version, mods_dir, and mounted .pkg paths from paths.xml or fallback."""
    norm_dir = os.path.normpath(game_dir) if game_dir else ""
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
                    if "crash" in rel_low or "_proxy_" in rel_low:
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

    prefix = f"vehicles/{nation}/{vehicle_dir}/"
    skins_chassis_set = set(include_skins_chassis or ())
    results: List[Tuple[str, str, int, int, int, int, str, str]] = []
    seen_rel = set()

    for pkg_path in sorted(hd_pkgs):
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
                    if "crash" in rel_low or "_proxy_" in rel_low:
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
    return results


def selected_camo_paths(config: Dict[str, Any]) -> set[str]:
    known = {spec[0] for spec in wot_common.CAMO_SPECS}
    paths = config.get("camo_textures")
    return known.intersection(path for path in paths if isinstance(path, str)) if isinstance(paths, list) else known


def resolve_camo_specs(game_dir: str, paths: Optional[set[str]] = None) -> List[Tuple[str, str, int, int, int, int, str, str]]:
    """Resolve CAMO_SPECS actual .pkg filenames across mounted sandbox and vehicle packages."""
    specs = [spec for spec in wot_common.CAMO_SPECS if paths is None or spec[0] in paths]
    if not specs:
        return []
    info = detect_client_paths(game_dir)
    if not info["valid"]:
        return specs

    candidate_pkgs = [
        p for p in info["packages"]
        if os.path.basename(p).lower().startswith(("shared_content_sandbox", "vehicles_level_"))
    ]

    entry_to_pkg: Dict[str, str] = {}
    targets = {spec[0] for spec in specs}
    for pkg_path in candidate_pkgs:
        pkg_name = os.path.basename(pkg_path)
        try:
            with zipfile.ZipFile(pkg_path, "r") as zf:
                names = set(zf.namelist())
                for target in targets & names:
                    entry_to_pkg.setdefault(target, pkg_name)
        except (zipfile.BadZipFile, OSError):
            continue

    resolved: List[Tuple[str, str, int, int, int, int, str, str]] = []
    for rel_path, seed_pkg, vw, vh, tw, th, fourcc, tex_type in specs:
        actual_pkg = entry_to_pkg.get(rel_path, seed_pkg)
        resolved.append((rel_path, actual_pkg, vw, vh, tw, th, fourcc, tex_type))
    return resolved


def default_config(game_dir: Optional[str] = None) -> Dict[str, Any]:
    """Return the default configuration dictionary with the 3 seeded tanks."""
    resolved_game_dir = game_dir if game_dir is not None else r"C:\Games\World_of_Tanks_EU_(2)"
    return {
        "game_dir": resolved_game_dir,
        "profile": "enthusiast",
        "am_model": "ultrasharp-4x",
        "anm_model": "4x-Normal-RG0-DXT5nm",
        "gpu_id": 0,
        "e_cores_only": True,
        "use_npu": True,
        "compute_mode": "gpu+npu",
        "include_camos": True,
        "mark_badges": False,
        "tanks": [
            {
                "key": "cruiser_iv",
                "wotmod": "cruiser_iv_4k.wotmod",
                "nation": "british",
                "vehicle_dir": "GB59_Cruiser_Mk_IV",
                "display_name": _clean_display_name("GB59_Cruiser_Mk_IV"),
                "enabled": True,
                "include_chassis": False,
                "include_skins_chassis": [],
            },
            {
                "key": "felice",
                "wotmod": "felice_4k.wotmod",
                "nation": "italy",
                "vehicle_dir": "It35_Felice",
                "display_name": _clean_display_name("It35_Felice"),
                "enabled": True,
                "include_chassis": False,
                "include_skins_chassis": [],
            },
            {
                "key": "e50m",
                "wotmod": "e50m_4k.wotmod",
                "nation": "german",
                "vehicle_dir": "G73_E50_Ausf_M",
                "display_name": _clean_display_name("G73_E50_Ausf_M"),
                "enabled": True,
                "include_chassis": False,
                "include_skins_chassis": ["G73_E50_Ausf_M_BPXVI_3Dst"],
            },
        ],
    }


def save_config(cfg: Dict[str, Any], config_path: str = DEFAULT_CONFIG_PATH) -> Dict[str, Any]:
    """Atomically write configuration JSON to config_path."""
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
    """Load config.json, creating it from default_config() if missing and merging missing keys."""
    defaults = default_config()
    if not os.path.isfile(config_path):
        return save_config(defaults, config_path)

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
