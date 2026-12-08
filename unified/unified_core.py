#!/usr/bin/env python3
"""
unified_core.py - WOT G.I.M core builder, syncer, and stock restorer.

Combines TankPort shadows/water/terrain/CPU/frame-pacing optimizations with
4K tank texture streaming rules into a single uncompressed zzz_wotgim_core.wotmod.
"""

import argparse
import hashlib
import json
import tempfile
import os
import re
import shutil
import sys
import threading
import time
import zipfile
from collections import OrderedDict
from dataclasses import dataclass
from functools import cached_property, lru_cache
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_TEXTURES_SCRIPTS = os.path.join(REPO_ROOT, "textures", "scripts")
_SHADOWS_DIR = os.path.join(REPO_ROOT, "shadows")
for _p in (_TEXTURES_SCRIPTS, _SHADOWS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from wot_common import (  # noqa: E402
    CAMOS_WOTMOD,
    TYPE_BOOL,
    TYPE_INT,
    TYPE_SECTION,
    TYPE_STRING,
    VRAM_PROFILES,
    BWNode,
    bw_path_matches,
    decode_packed_xml,
    encode_packed_xml,
    normalize_tank_wotmod,
    parse_dds_header,
    tank_wotmod_name,
    write_wotmod_stored,
)
from wot_discovery import (  # noqa: E402
    ATLAS_MAX_DIM,
    DEFAULT_AM_MODEL,
    DEFAULT_ANM_MODEL,
    DEFAULT_CONFIG_PATH,
    DEFAULT_MAP_SPECS,
    LEGACY_MAP_WOTMODS,
    camo_archive_matches,
    detect_client_paths,
    effective_camo_scale,
    effective_map_normal_scale,
    is_excluded_map_vegetation,
    effective_map_scale,
    expand_map_atlas_selection,
    is_excluded_tank_texture,
    load_config,
    make_map_spec,
    map_wotmod_name,
    normalize_defaults,
    normalize_map_wotmod,
    parse_atlas_processed,
    resolve_camo_specs,
    save_config,
    scale_atlas_processed,
    selected_camo_paths,
)
from map_textures import (  # noqa: E402
    MAP_RULES_VERSION,
    build_map_selection,
    is_map_normal,
    map_albedo_blocker,
    map_asset_scale,
    read_map_manifest,
    scaled_dimensions,
    map_scaled_dimensions,
    scan_map_albedo,
    validate_map_build,
)
from attachment_textures import (  # noqa: E402
    ATTACHMENT_WOTMOD,
    attachment_archive_matches,
    build_attachment_wotmod,
    is_attachment_archive,
)
from verify_mod import sha256_file  # noqa: E402
from wot_lock import mutation_lock  # noqa: E402
from build_mod import (  # noqa: E402
    BADGE_RULES_TAG,
    BuildCancelled,
    DEFAULT_OUT_DIR,
    build_camos_wotmod,
    build_texture_wotmod,
    tank_recipe_digest,
    resolve_active_tank_specs,
)
from patch_xml_optimizations import (  # noqa: E402
    _patch_terrain2_bytes,
    _patch_texture_detail_levels_bytes,
)

try:
    from garage_sync.attachments import resolve_attachment_assets  # noqa: E402
    from garage_sync.py27_pyc import build_py27_exec_pyc  # noqa: E402
except ImportError:
    from unified.garage_sync.attachments import resolve_attachment_assets  # noqa: E402
    from unified.garage_sync.py27_pyc import build_py27_exec_pyc  # noqa: E402

GARAGE_MOD_ENTRY = "res/scripts/client/gui/mods/mod_wotgim_garage.pyc"

CORE_WOTMOD = "zzz_wotgim_core.wotmod"
MAPS_WOTMOD = "wotgim_maps.wotmod"
MAX_WOTMOD_PART_BYTES = 1_800_000_000
ZIP32_MAX_BYTES = (1 << 31) - 1
_MAPS_PART_RE = re.compile(r"^wotgim_maps(?:-part(\d+))?\.wotmod$", re.IGNORECASE)
_LEGACY_MAPS_PART_RE = re.compile(r"^maps_albedo(?:-part(\d+))?\.wotmod$", re.IGNORECASE)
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

DEFAULT_SHADOWS_CONFIG: Dict[str, Any] = {
    "profile": "universal",
    "dynamic_shadows": True,
    "contact_shadows": True,
    "water_effects": True,
    "terrain_visuals": True,
    "cpu_io_tuning": False,
    "frame_pacing": False,
    "exe_shadow_patch": False,
    "extend_shadow_detail": False,
    "volumetric_godrays": False,
    "asm_static_shadows": False,
    "universal_atlas": False,
    # Native (D3D11 proxy) P-core pinning. Older configs only had cpu_io_tuning, which
    # covered both this and the core's I/O pools; normalize_shadows() migrates them.
    "p_cores_only": False,
    "atlas_scale": 3,
    "max_frame_latency": 1,
}


def normalize_shadows(raw: Any) -> Dict[str, Any]:
    """Return the shadows section merged over defaults, migrating pre-p_cores_only configs."""
    shadows = dict(DEFAULT_SHADOWS_CONFIG)
    if isinstance(raw, dict):
        shadows.update(raw)
        if "p_cores_only" not in raw:
            shadows["p_cores_only"] = bool(raw.get("cpu_io_tuning", False))
    return shadows


def effective_compute_mode(compute_mode: str, use_npu: bool) -> str:
    """Return effective compute mode string, defaulting to 'auto' and handling use_npu=False."""
    normalized = "+".join(part.strip().lower() for part in (compute_mode or "auto").split("+") if part.strip())
    if not normalized:
        normalized = "auto"
    if normalized == "auto":
        return "auto" if use_npu else "auto-no-npu"
    if use_npu:
        return normalized
    parts = [part for part in normalized.split("+") if part != "npu"]
    return "+".join(parts) if parts else "gpu"


def ensure_unified_config(config_path: str = DEFAULT_CONFIG_PATH) -> Dict[str, Any]:
    """Load config.json and ensure defaults, locked AI models, and shadows exist."""
    cfg = load_config(config_path)
    cfg["defaults"] = normalize_defaults(cfg.get("defaults"))
    cfg["am_model"] = DEFAULT_AM_MODEL
    cfg["anm_model"] = DEFAULT_ANM_MODEL
    cfg["shadows"] = normalize_shadows(cfg.get("shadows"))
    return cfg


def _emit(progress_cb: Optional[Callable[[Dict[str, Any]], None]], phase: str, current: int, total: int, message: str) -> None:
    if progress_cb is not None:
        progress_cb({"phase": phase, "current": current, "total": total, "message": message})


def _make_tdl_rule(
    pattern: str,
    allow_split: bool,
    lod_mode: int,
    category: Optional[str] = None,
    priority: Optional[int] = None,
) -> BWNode:
    rule = BWNode("rule", TYPE_SECTION)
    rule.children.append(BWNode("allowSplit", TYPE_BOOL, allow_split))
    if category is not None:
        rule.children.append(BWNode("category", TYPE_STRING, category))
    rule.children.append(BWNode("lodMode", TYPE_INT, lod_mode))
    if priority is not None:
        rule.children.append(BWNode("streamingPriority", TYPE_INT, priority))
    rule.children.append(BWNode("pattern", TYPE_STRING, pattern))
    return rule


def build_unified_core_wotmod(
    game_dir: str,
    config: Dict[str, Any],
    out_dir: str = DEFAULT_OUT_DIR,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Build ONE ZIP_STORED archive zzz_wotgim_core.wotmod combining shadows, water, terrain, TDL, and streaming."""
    shadows = normalize_shadows(config.get("shadows"))

    client_path = Path(game_dir)
    entries: Dict[str, bytes] = {}
    warnings: List[str] = []
    core_sig = _core_config_signature(game_dir, config)

    _emit(progress_cb, "core", 0, 5, f"Building {CORE_WOTMOD}")

    # 1. Dynamic / Contact shadow shaders
    if shadows.get("dynamic_shadows", True):
        try:
            import build as shadows_build

            shader_bytes = shadows_build.make_mod(
                client_path,
                include_ss_shadows=bool(shadows.get("contact_shadows", True)),
                reuse_verified=True,
            )
            with zipfile.ZipFile(BytesIO(shader_bytes), "r") as zf_sh:
                for name in zf_sh.namelist():
                    if name.startswith("res/shaders/"):
                        entries[name] = zf_sh.read(name)
            if not any(name.startswith("res/shaders/") for name in entries):
                raise ValueError("Generated shader package contains no shaders")
        except (ValueError, FileNotFoundError, RuntimeError) as err:
            raise RuntimeError(f"Cannot build enabled shadow shaders: {err}") from err

    _emit(progress_cb, "core", 1, 5, "Water effects & terrain visuals")

    # 2. All-tanks shallow water effects
    if shadows.get("water_effects", True):
        try:
            from patch_water_effects import TRACKSLIP_WOTMOD_MEMBER, verified_water_package

            water_bytes = verified_water_package(client_path)
            with zipfile.ZipFile(BytesIO(water_bytes), "r") as zf_w:
                entries[TRACKSLIP_WOTMOD_MEMBER] = zf_w.read(TRACKSLIP_WOTMOD_MEMBER)
        except (ValueError, FileNotFoundError, RuntimeError) as err:
            raise RuntimeError(f"Cannot build enabled water effects: {err}") from err

    # 3. Terrain visuals (terrain2.xml) & base texture_detail_levels.xml from misc.pkg
    misc_pkg = os.path.join(game_dir, "res", "packages", "misc.pkg")
    if not os.path.isfile(misc_pkg):
        raise FileNotFoundError(f"Missing misc.pkg: {misc_pkg}")

    with zipfile.ZipFile(misc_pkg, "r") as zf_misc:
        if shadows.get("terrain_visuals", True):
            raw_terrain2 = zf_misc.read("system/data/terrain2.xml")
            patched_terrain2, _ = _patch_terrain2_bytes(raw_terrain2)
            entries["res/system/data/terrain2.xml"] = patched_terrain2
        raw_tdl = zf_misc.read("system/data/texture_detail_levels.xml")

    _emit(progress_cb, "core", 2, 5, "Merging texture_detail_levels.xml")

    # 4. Unified res/system/data/texture_detail_levels.xml
    if shadows.get("terrain_visuals", True):
        raw_tdl, _ = _patch_texture_detail_levels_bytes(raw_tdl)

    tdl_node = decode_packed_xml(raw_tdl)
    v_dir = next((c for c in tdl_node.children if c.name == "directory" and bw_path_matches(c, "vehicles")), None)
    if not v_dir:
        raise RuntimeError("Could not find <directory><path>vehicles in texture_detail_levels.xml")

    active_specs = resolve_active_tank_specs(config, game_dir, include_disabled=False)
    for spec in active_specs.values():
        nation = spec["nation"]
        vdir = spec["vehicle_dir"]
        nation_node = next((c for c in v_dir.children if c.name == "directory" and bw_path_matches(c, nation)), None)
        if not nation_node:
            nation_node = BWNode("directory", TYPE_SECTION)
            nation_node.children.append(BWNode("path", TYPE_STRING, nation))
            v_dir.children.append(nation_node)
        nation_node.children = [
            c for c in nation_node.children if not (c.name == "directory" and bw_path_matches(c, vdir))
        ]
        tank_node = BWNode("directory", TYPE_SECTION)
        tank_node.children.append(BWNode("path", TYPE_STRING, vdir))
        tank_node.children.append(_make_tdl_rule(".*", allow_split=True, lod_mode=0, category="tanks", priority=100))
        tank_node.children.append(_make_tdl_rule(r".*_HangarShadowMap\.dds$", allow_split=False, lod_mode=0))
        tank_node.children.append(_make_tdl_rule(r".*_ID\.dds$", allow_split=False, lod_mode=0))
        tank_node.children.append(_make_tdl_rule(r".*_T2DA\.dds$", allow_split=False, lod_mode=0))
        nation_node.children.append(tank_node)

    for dir_name in ("content", "maps", "vegetation"):
        target_dir = next((c for c in tdl_node.children if c.name == "directory" and bw_path_matches(c, dir_name)), None)
        if target_dir is None:
            continue
        for rule in target_dir.children:
            if rule.name != "rule":
                continue
            pat = rule.find_value("pattern")
            if pat == ".*" or (dir_name == "content" and pat == r".*_BAM\.dds"):
                rule.set_value("lodMode", 0, TYPE_INT)

    entries["res/system/data/texture_detail_levels.xml"] = encode_packed_xml(tdl_node)

    _emit(progress_cb, "core", 3, 5, "Patching engine_config.xml & streaming_config.xml")

    # 5. Unified res/engine_config.xml & res/streaming_config.xml
    frame_pacing = bool(shadows.get("frame_pacing", False))
    cpu_io_tuning = bool(shadows.get("cpu_io_tuning", False))

    orig_engine = os.path.join(game_dir, "res", "engine_config.xml")
    with open(orig_engine, "rb") as f:
        e_node = decode_packed_xml(f.read())

    streaming_node = e_node.find("renderer/streaming")
    if streaming_node is not None and streaming_node.children:
        for child in streaming_node.children:
            child.val_type = TYPE_INT
            child.value = 1
    else:
        for tier in ("MAX", "HIGH", "MEDIUM", "LOW", "MIN"):
            e_node.set_value(f"renderer/streaming/{tier}", 1, TYPE_INT)

    # Frame pacing mirrors standalone TankPort: precache AUTO plus loadrate 60, and only
    # with an active VRAM streaming profile (streaming_config is left stock otherwise).
    pacing_active = frame_pacing and config.get("profile", "enthusiast") != "stock"
    e_node.set_value("renderer/StreamedTexturePrecache/Mode", "AUTO" if pacing_active else "OFF", TYPE_STRING)
    e_node.set_value("renderer/maxDetailDistance", 150, TYPE_INT)

    if cpu_io_tuning:
        e_node.set_value("animation/streamCacheSizeKB", 131072, TYPE_INT)
        e_node.set_value("soundMgr/WWISE_adv_profile/memoryManager_64bit/IOPoolSize", 32, TYPE_INT)
        e_node.set_value("soundMgr/WWISE_adv_profile/memoryManager_64bit/IOGranularity", 64, TYPE_INT)

    entries["res/engine_config.xml"] = encode_packed_xml(e_node)

    profile = config.get("profile", "enthusiast")
    if profile != "stock":
        if profile not in VRAM_PROFILES:
            raise ValueError(f"Unknown VRAM profile: {profile!r}")
        vram = VRAM_PROFILES[profile]
        orig_streaming = os.path.join(game_dir, "res", "streaming_config.xml")
        with open(orig_streaming, "rb") as f:
            s_node = decode_packed_xml(f.read())

        s_node.set_value("enabled", True, TYPE_BOOL)
        s_node.set_value("flatteningFactor", vram["flatteningFactor"], TYPE_INT)
        s_node.set_value("nolimits", vram["nolimits"], TYPE_INT)
        s_node.set_value("loadrate", 60 if pacing_active else vram["loadrate"], TYPE_INT)
        s_node.set_value("textures/content", vram["textures_content"], TYPE_INT)
        s_node.set_value("textures/buildingTiles", 0, TYPE_INT)
        s_node.set_value("textures/tanks", vram["textures_tanks"], TYPE_INT)
        s_node.set_value("geometry/static", 0, TYPE_INT)
        s_node.set_value("geometry/tanks", vram["geometry_tanks"], TYPE_INT)
        mem_limits = s_node.find("memory_limits")
        if mem_limits is not None:
            for mem_prof in mem_limits.children:
                mem_prof.children = [c for c in mem_prof.children if c.name != "minScale"]
        s_node.children = [c for c in s_node.children if c.name != "minScale"]
        entries["res/streaming_config.xml"] = encode_packed_xml(s_node)

    # 6. Read-only Hangar Garage Sync exporter (Python 2.7 .pyc)
    garage_src_path = os.path.join(REPO_ROOT, "unified", "garage_sync", "mod_wotgim_garage.py")
    if os.path.isfile(garage_src_path):
        with open(garage_src_path, "r", encoding="utf-8") as fh:
            garage_src = fh.read()
        entries[GARAGE_MOD_ENTRY] = build_py27_exec_pyc(garage_src, filename="mod_wotgim_garage.py")

    _emit(progress_cb, "core", 4, 5, f"Writing {CORE_WOTMOD}")
    if _core_config_signature(game_dir, config) != core_sig:
        raise RuntimeError("Core inputs changed during the build")
    out_path = os.path.join(out_dir, CORE_WOTMOD)
    os.makedirs(out_dir, exist_ok=True)
    fd, staged = tempfile.mkstemp(prefix=".unified-core-", suffix=".tmp", dir=out_dir)
    os.close(fd)
    try:
        size = write_wotmod_stored(
        staged, entries, meta={
            "id": "local.wotunified.v1.core",
            "version": "1.0.0",
            "name": "WoT Unified V1 Core",
            "description": f"Unified TankPort shadows/water/visuals + 4K texture streaming core. [core-sig:{core_sig}]",
        })
        with zipfile.ZipFile(staged) as archive:
            if (archive.testzip() is not None
                    or any(item.compress_type != zipfile.ZIP_STORED for item in archive.infolist())
                    or set(archive.namelist()) != set(entries) | {"meta.xml"}):
                raise RuntimeError("Staged unified core failed archive validation")
        if cancel_event is not None and cancel_event.is_set():
            raise BuildCancelled()
        os.replace(staged, out_path)
    finally:
        if os.path.exists(staged):
            os.unlink(staged)
    _emit(progress_cb, "core", 5, 5, f"Built {CORE_WOTMOD} ({size} bytes)")
    print(f"[OK] Built {out_path} ({size} bytes, {len(entries)} entries, ZIP_STORED)")
    return {
        "wotmod": CORE_WOTMOD,
        "path": out_path,
        "size": size,
        "entries": sorted(entries.keys()),
        "warnings": warnings,
    }


@lru_cache(maxsize=128)
def _core_source_fingerprint(path: str, size: int, mtime_ns: int, members: tuple[str, ...]) -> Any:
    del size, mtime_ns
    if members:
        with zipfile.ZipFile(path) as archive:
            records = []
            for name in members:
                try:
                    info = archive.getinfo(name)
                    records.append((name, info.CRC, info.file_size))
                except KeyError:
                    records.append((name, None, None))
        return hashlib.sha256(json.dumps(records).encode("utf-8")).hexdigest()
    return sha256_file(path)


def _core_source(path: str, members: tuple[str, ...] = ()) -> Any:
    try:
        st = os.stat(path)
        return _core_source_fingerprint(path, st.st_size, st.st_mtime_ns, members)
    except (OSError, zipfile.BadZipFile):
        return None


def _core_config_signature(game_dir: str, config: Dict[str, Any]) -> str:
    shadows = normalize_shadows(config.get("shadows"))
    # Include both the builder recipe and current client inputs, not just settings.
    sources = {}
    for relative in ("unified/unified_core.py", "unified/garage_sync/mod_wotgim_garage.py",
                     "unified/garage_sync/py27_pyc.py", "shadows/build.py", "shadows/effect.py",
                     "shadows/shadow_kernel.py", "shadows/ss_shadows_kernel.py", "shadows/validate_shader.py",
                     "shadows/patch_water_effects.py", "shadows/patch_xml_optimizations.py",
                     "textures/scripts/wot_common.py", "textures/scripts/wot_discovery.py"):
        path = os.path.join(REPO_ROOT, relative)
        sources[relative] = _core_source(path)
    client_files = ["res/engine_config.xml"]
    if config.get("profile", "enthusiast") != "stock":
        client_files.append("res/streaming_config.xml")
    for relative in client_files:
        path = os.path.join(game_dir, relative)
        sources[relative] = _core_source(path)
    misc_members = ["system/data/texture_detail_levels.xml"]
    if shadows.get("terrain_visuals"):
        misc_members.append("system/data/terrain2.xml")
    packages = {"misc.pkg": tuple(misc_members)}
    if shadows.get("dynamic_shadows"):
        packages["shaders.pkg"] = ("shaders/shadow/dynamic_shadows.10.dx11.fxo", "shaders/shadow/dynamic_shadows.11.dx11.fxo")
    if shadows.get("water_effects"):
        packages["scripts.pkg"] = ("scripts/item_defs/vehicles/common/trackSlip_effects.xml",)
    for name, members in packages.items():
        path = os.path.join(game_dir, "res", "packages", name)
        sources[name] = _core_source(path, members)
    payload = {
        "profile": str(config.get("profile", "enthusiast")),
        "shadows": {
            k: bool(shadows.get(k, DEFAULT_SHADOWS_CONFIG[k]))
            for k in (
                "dynamic_shadows",
                "contact_shadows",
                "water_effects",
                "terrain_visuals",
                "cpu_io_tuning",
                "frame_pacing",
            )
        },
        "enabled_tanks": sorted(
            (str(t.get("nation", "")), str(t.get("vehicle_dir", "")))
            for t in config.get("tanks", [])
            if t.get("enabled", True) and t.get("nation") and t.get("vehicle_dir")
        ),
        "version": str(detect_client_paths(game_dir).get("version", "") or ""),
        "sources": sources,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]


_WOTMOD_META_LOCK = threading.Lock()
_WOTMOD_META_CACHE: "OrderedDict[tuple[str, int, int], tuple[str, frozenset[str]]]" = OrderedDict()
_WOTMOD_META_CACHE_MAX = 256


def _wotmod_metadata(path: str) -> Optional[tuple[str, frozenset[str]]]:
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (os.path.normcase(os.path.abspath(path)), st.st_size, st.st_mtime_ns)
    with _WOTMOD_META_LOCK:
        cached = _WOTMOD_META_CACHE.get(key)
        if cached is not None:
            _WOTMOD_META_CACHE.move_to_end(key)
            return cached
    try:
        with zipfile.ZipFile(path, "r") as zf:
            try:
                meta_xml = zf.read("meta.xml").decode("utf-8", errors="ignore")
            except KeyError:
                meta_xml = ""
            dds_entries = frozenset(n.lower() for n in zf.namelist() if n.lower().endswith(".dds"))
    except (OSError, zipfile.BadZipFile):
        return None
    val = (meta_xml, dds_entries)
    with _WOTMOD_META_LOCK:
        _WOTMOD_META_CACHE[key] = val
        _WOTMOD_META_CACHE.move_to_end(key)
        while len(_WOTMOD_META_CACHE) > _WOTMOD_META_CACHE_MAX:
            _WOTMOD_META_CACHE.popitem(last=False)
    return val


def core_archive_matches(path: str, game_dir: str, config: Dict[str, Any]) -> bool:
    meta = _wotmod_metadata(path)
    if meta is None:
        return False
    return f"[core-sig:{_core_config_signature(game_dir, config)}]" in meta[0]


NATIVE_FEATURE_KEYS = ("exe_shadow_patch", "extend_shadow_detail", "volumetric_godrays",
                       "asm_static_shadows", "universal_atlas", "p_cores_only")


def _any_native_enabled(shadows: Dict[str, Any]) -> bool:
    """True when the native step should install something. Shadow profile "stock" means none."""
    shadows = normalize_shadows(shadows)
    if shadows.get("profile", "universal") == "stock":
        return False
    return any(bool(shadows.get(k, False)) for k in NATIVE_FEATURE_KEYS)


def _remove_files(directory: str, filenames: List[str], *, strict: bool = False) -> List[str]:
    removed: List[str] = []
    if not directory or not os.path.isdir(directory):
        return removed
    for name in filenames:
        if os.path.basename(name) != name or not name.lower().endswith(".wotmod"):
            raise ValueError(f"Invalid mod filename: {name}")
        path = os.path.join(directory, name)
        if os.path.isfile(path):
            try:
                os.remove(path)
                removed.append(name)
                print(f"[CLEANUP] Removed {name} from {directory}")
            except OSError as err:
                if strict:
                    raise RuntimeError(f"Could not remove {path}: {err}") from err
                print(f"[WARN] Could not remove {path}: {err}")
    return removed


def cleanup_sync_packages(mods_dir: str, out_dir: str, plan: Dict[str, Any]) -> List[str]:
    _remove_files(out_dir, plan["superseded_remove"], strict=True)
    names = set(plan["superseded_remove"]) | set(plan["tanks_remove"])
    if plan["camos_remove"]:
        names.add(CAMOS_WOTMOD)
    if plan.get("attachments_action") == "remove" and is_attachment_archive(Path(mods_dir) / ATTACHMENT_WOTMOD):
        names.add(ATTACHMENT_WOTMOD)
    return _remove_files(mods_dir, sorted(names), strict=True)


def resolve_albedo_tank_specs(config: Dict[str, Any], game_dir: str,
                              include_disabled: bool = False) -> Dict[str, Dict[str, Any]]:
    """Resolve active tank specs with AM + ANM textures, excluding destroyed/crash entries."""
    specs = resolve_active_tank_specs(config, game_dir, include_disabled=include_disabled)
    return {
        key: {
            **spec,
            "textures": [
                item for item in spec["textures"]
                if item[-1] in ("AM", "ANM") and not is_excluded_tank_texture(item[0])
            ],
        }
        for key, spec in specs.items()
    }


def tank_archive_is_valid_tank_pack(path: str) -> bool:
    meta = _wotmod_metadata(path)
    if meta is None:
        return False
    textures = meta[1]
    return bool(textures) and all(
        name.endswith(("_am.dds", "_am_hd.dds", "_anm.dds", "_anm_hd.dds"))
        and not is_excluded_tank_texture(name)
        for name in textures
    )


def archive_has_mip_badges(path: str) -> bool:
    meta = _wotmod_metadata(path)
    return meta is not None and "[MIP badges]" in meta[0]


def archive_badges_current(path: str) -> bool:
    meta = _wotmod_metadata(path)
    return meta is not None and "[MIP badges]" in meta[0] and BADGE_RULES_TAG in meta[0]


def tank_archive_matches(path: str, spec: Dict[str, Any], want_badges: bool,
                         game_dir: Optional[str] = None, config: Optional[Dict[str, Any]] = None) -> bool:
    nation = spec.get("nation", "")
    vdir = spec.get("vehicle_dir", "")
    expected: set[str] = set()
    for item in spec.get("textures", []):
        rel_base = item[0]
        expected.add(f"res/vehicles/{nation}/{vdir}/{rel_base}_hd.dds".lower())
        expected.add(f"res/vehicles/{nation}/{vdir}/{rel_base}.dds".lower())
    if not expected:
        return False
    meta = _wotmod_metadata(path)
    if meta is None or not meta[0]:
        return False
    meta_xml, actual = meta
    badges_ok = (("[MIP badges]" in meta_xml and BADGE_RULES_TAG in meta_xml)
                 if want_badges else ("[MIP badges]" not in meta_xml))
    if actual != expected or not badges_ok:
        return False
    if game_dir is None or config is None:
        return False
    try:
        digest = tank_recipe_digest(game_dir, spec, config.get("am_model", DEFAULT_AM_MODEL),
                                    config.get("anm_model", DEFAULT_ANM_MODEL))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        return False
    return f"[recipe:{digest}]" in meta_xml


def _is_wotgim_tank_archive(path: str) -> bool:
    meta = _wotmod_metadata(path)
    return meta is not None and "<id>local.tank4k." in meta[0]


def _orphan_tank_archives(mods_dir: str, enabled_names: set[str]) -> List[str]:
    if not mods_dir or not os.path.isdir(mods_dir):
        return []
    enabled_low = {n.lower() for n in enabled_names}
    orphans: List[str] = []
    for name in sorted(os.listdir(mods_dir)):
        low = name.lower()
        if not low.endswith(".wotmod") or low in enabled_low:
            continue
        if _is_wotgim_tank_archive(os.path.join(mods_dir, name)):
            orphans.append(name)
    return orphans



def _configured_map_textures(paths: Any) -> List[str]:
    if not isinstance(paths, list):
        return []
    return sorted({path for path in paths if isinstance(path, str) and not is_excluded_map_vegetation(path)})


def get_configured_maps(config: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return normalized map specs from config, migrating legacy karelia_* keys if needed."""
    raw = config.get("maps")
    if isinstance(raw, list) and raw:
        items: List[Dict[str, Any]] = []
        seen: set[str] = set()
        for entry in raw:
            if not isinstance(entry, dict) or not entry.get("map_id"):
                continue
            spec = make_map_spec(str(entry["map_id"]), name=entry.get("name"), key=entry.get("key"))
            if spec["key"] in seen:
                continue
            seen.add(spec["key"])
            raw_scale = entry.get("scale")
            scale_override = raw_scale if type(raw_scale) is int and raw_scale in (2, 4) else None
            normal_override = entry.get("normal_scale")
            items.append({
                **spec,
                "wotmod": normalize_map_wotmod(spec["key"], entry.get("wotmod")),
                "enabled": bool(entry.get("enabled", True)),
                "scale": effective_map_scale(entry, config),
                "scale_override": scale_override,
                "normal_scale": effective_map_normal_scale(entry, config),
                "normal_scale_override": normal_override if type(normal_override) is int and normal_override in (2, 4) else None,
                "mark_badges": bool(entry.get("mark_badges", False)),
                "textures": _configured_map_textures(entry.get("textures")),
            })
        if items:
            return items

    karelia_textures = config.get("karelia_textures", [])
    raw_karelia_scale = config.get("karelia_scale")
    karelia_override = raw_karelia_scale if type(raw_karelia_scale) is int and raw_karelia_scale in (2, 4) else None
    karelia_scale = karelia_override if karelia_override is not None else effective_map_scale({}, config)
    default_map_scale = effective_map_scale({}, config)
    migrated: List[Dict[str, Any]] = []
    for base in DEFAULT_MAP_SPECS:
        if base["key"] == "karelia":
            migrated.append({
                **base,
                "enabled": True,
                "scale": karelia_scale,
                "scale_override": karelia_override,
                "mark_badges": False,
                "textures": _configured_map_textures(karelia_textures),
            })
        else:
            migrated.append({**base, "enabled": True, "scale": default_map_scale, "scale_override": None, "mark_badges": False, "textures": []})
    for item in migrated:
        item["normal_scale"] = effective_map_normal_scale({}, config)
        item["normal_scale_override"] = None
    return migrated


def serialize_maps_for_config(maps_list: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Serialize configured maps for config.json, preserving inherited None scales by omitting 'scale'."""
    out: List[Dict[str, Any]] = []
    for item in maps_list:
        entry: Dict[str, Any] = {
            "key": item["key"],
            "map_id": item["map_id"],
            "name": item["name"],
            "wotmod": item["wotmod"],
            "enabled": bool(item.get("enabled", True)),
            "mark_badges": bool(item.get("mark_badges", False)),
            "textures": _configured_map_textures(item.get("textures")),
        }
        override = item.get("scale_override")
        if type(override) is int and override in (2, 4):
            entry["scale"] = override
        normal_override = item.get("normal_scale_override")
        if type(normal_override) is int and normal_override in (2, 4):
            entry["normal_scale"] = normal_override
        out.append(entry)
    return out


def find_map_config(config: Dict[str, Any], map_key: str) -> Optional[Dict[str, Any]]:
    return next((item for item in get_configured_maps(config) if item["key"] == map_key), None)


_STALE_TMP_AGE_SEC = 3600.0


def _atomic_copy(src: str, dst: str, *, cancel_event: Optional[threading.Event] = None) -> None:
    dst_dir = os.path.dirname(os.path.abspath(dst))
    os.makedirs(dst_dir, exist_ok=True)
    fd, tmp_dst = tempfile.mkstemp(prefix=".sync_", suffix=".tmp", dir=dst_dir)
    os.close(fd)
    try:
        shutil.copyfile(src, tmp_dst)
        # Flush file contents to disk before the rename so a crash cannot leave a
        # renamed-but-empty/truncated package.
        with open(tmp_dst, "rb+") as handle:
            handle.flush()
            os.fsync(handle.fileno())
        if cancel_event is not None and cancel_event.is_set():
            raise BuildCancelled()
        os.replace(tmp_dst, dst)
    finally:
        if os.path.exists(tmp_dst):
            try:
                os.unlink(tmp_dst)
            except OSError:
                pass


def sweep_stale_sync_temps(directory: str, max_age_sec: float = _STALE_TMP_AGE_SEC) -> List[str]:
    """Remove leftover `.sync_*.tmp` files (from interrupted _atomic_copy) older than max_age_sec."""
    removed: List[str] = []
    if not directory or not os.path.isdir(directory):
        return removed
    cutoff = time.time() - max_age_sec
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return removed
    for entry in entries:
        name = entry.name
        if not (name.startswith(".sync_") and name.endswith(".tmp")):
            continue
        try:
            if entry.is_symlink() or not entry.is_file():
                continue
            if entry.stat().st_mtime > cutoff:
                continue
            os.unlink(entry.path)
            removed.append(name)
            print(f"[CLEANUP] Removed stale temp file {entry.path}")
        except OSError:
            pass
    return removed


def _map_hash(path: str) -> str:
    return sha256_file(path)


_MAP_VALIDATE_LOCK = threading.Lock()
_MAP_VALIDATE_CACHE: "OrderedDict[tuple[Any, ...], tuple[bool, str]]" = OrderedDict()
_MAP_VALIDATE_CACHE_MAX = 128
_MAP_VALIDATE_DISK_FILE = os.path.join(DEFAULT_OUT_DIR, ".map_validate_cache.json")
_MAP_VALIDATE_DISK_LOADED = False
_MAP_VALIDATE_DISK_VERSION = f"1:{MAP_RULES_VERSION}"
_MAP_VALIDATE_DISK_ENTRIES: "OrderedDict[str, tuple[bool, str]]" = OrderedDict()


def _is_temp_path(path: str) -> bool:
    if not path:
        return True
    try:
        norm = os.path.normcase(os.path.abspath(path))
        tmp = os.path.normcase(os.path.abspath(tempfile.gettempdir()))
        return norm == tmp or norm.startswith(tmp + os.sep)
    except Exception:
        return False


def _load_map_validate_disk_locked() -> None:
    global _MAP_VALIDATE_DISK_LOADED
    if _MAP_VALIDATE_DISK_LOADED:
        return
    _MAP_VALIDATE_DISK_LOADED = True
    if not os.path.isfile(_MAP_VALIDATE_DISK_FILE):
        return
    try:
        with open(_MAP_VALIDATE_DISK_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get("version") == _MAP_VALIDATE_DISK_VERSION and isinstance(data.get("entries"), dict):
            for k, v in list(data["entries"].items())[-_MAP_VALIDATE_CACHE_MAX:]:
                if isinstance(k, str) and isinstance(v, list) and len(v) == 2:
                    _MAP_VALIDATE_DISK_ENTRIES[k] = (bool(v[0]), str(v[1]))
    except Exception:
        pass


def _save_map_validate_disk_locked() -> None:
    try:
        parent = os.path.dirname(os.path.abspath(_MAP_VALIDATE_DISK_FILE))
        if not os.path.isdir(parent):
            return
        payload = {
            "version": _MAP_VALIDATE_DISK_VERSION,
            "entries": {
                k: [v[0], v[1]]
                for k, v in list(_MAP_VALIDATE_DISK_ENTRIES.items())[-_MAP_VALIDATE_CACHE_MAX:]
            },
        }
        fd, tmp_path = tempfile.mkstemp(prefix=".map_val_", suffix=".tmp", dir=parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, separators=(",", ":"))
            os.replace(tmp_path, _MAP_VALIDATE_DISK_FILE)
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
    except Exception:
        pass


def _packages_signature(game_dir: str) -> tuple[tuple[str, int, int], ...]:
    pkg_dir = os.path.join(game_dir, "res", "packages")
    try:
        entries = []
        with os.scandir(pkg_dir) as it:
            for de in it:
                if de.name.lower().endswith(".pkg") and de.is_file():
                    st = de.stat()
                    entries.append((de.name.lower(), st.st_size, st.st_mtime_ns))
        entries.sort()
        return tuple(entries)
    except OSError:
        return ()


def clear_map_validation_cache() -> None:
    with _MAP_VALIDATE_LOCK:
        _load_map_validate_disk_locked()
        _MAP_VALIDATE_CACHE.clear()
        _MAP_VALIDATE_DISK_ENTRIES.clear()
        _save_map_validate_disk_locked()


def _validate_map_build_cached(
    game_dir: str,
    map_spec: Dict[str, Any],
    archive_path: str,
    package_stamp: Optional[tuple[tuple[str, int, int], ...]] = None,
) -> tuple[bool, str]:
    try:
        st = os.stat(archive_path)
    except OSError:
        return validate_map_build(game_dir, map_spec, archive_path, verify_members=False)
    pkg_sig = _packages_signature(game_dir) if package_stamp is None else package_stamp
    key = (
        os.path.normcase(os.path.abspath(archive_path)),
        st.st_size,
        st.st_mtime_ns,
        os.path.normcase(os.path.abspath(game_dir)),
        map_spec["map_id"],
        pkg_sig,
    )
    use_disk = not _is_temp_path(game_dir)
    disk_key = ""
    with _MAP_VALIDATE_LOCK:
        cached = _MAP_VALIDATE_CACHE.get(key)
        if cached is not None:
            _MAP_VALIDATE_CACHE.move_to_end(key)
            return cached
        if use_disk:
            _load_map_validate_disk_locked()
            disk_key = hashlib.sha256(
                json.dumps([key[0], key[1], key[2], key[3], key[4], pkg_sig], separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            disk_cached = _MAP_VALIDATE_DISK_ENTRIES.get(disk_key)
            if disk_cached is not None:
                _MAP_VALIDATE_DISK_ENTRIES.move_to_end(disk_key)
                _MAP_VALIDATE_CACHE[key] = disk_cached
                _MAP_VALIDATE_CACHE.move_to_end(key)
                while len(_MAP_VALIDATE_CACHE) > _MAP_VALIDATE_CACHE_MAX:
                    _MAP_VALIDATE_CACHE.popitem(last=False)
                return disk_cached
    res = validate_map_build(game_dir, map_spec, archive_path, verify_members=False)
    with _MAP_VALIDATE_LOCK:
        _MAP_VALIDATE_CACHE[key] = res
        _MAP_VALIDATE_CACHE.move_to_end(key)
        while len(_MAP_VALIDATE_CACHE) > _MAP_VALIDATE_CACHE_MAX:
            _MAP_VALIDATE_CACHE.popitem(last=False)
        if use_disk:
            _load_map_validate_disk_locked()
            _MAP_VALIDATE_DISK_ENTRIES[disk_key] = res
            _MAP_VALIDATE_DISK_ENTRIES.move_to_end(disk_key)
            while len(_MAP_VALIDATE_DISK_ENTRIES) > _MAP_VALIDATE_CACHE_MAX:
                _MAP_VALIDATE_DISK_ENTRIES.popitem(last=False)
            _save_map_validate_disk_locked()
    return res


def _maps_state(out_dir: str) -> Dict[str, Any]:
    path = os.path.join(out_dir, "maps_install_state.json")
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as stream:
            state = json.load(stream)
        if not isinstance(state, dict):
            raise ValueError("invalid state")
        return state
    except (OSError, ValueError) as err:
        raise RuntimeError(f"Cannot read maps ownership state: {err}") from err


def _save_maps_state(out_dir: str, state: Dict[str, Any]) -> None:
    os.makedirs(out_dir, exist_ok=True)
    fd, staged = tempfile.mkstemp(prefix=".maps-state-", dir=out_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(state, stream, indent=2)
        os.replace(staged, os.path.join(out_dir, "maps_install_state.json"))
    finally:
        if os.path.exists(staged):
            os.unlink(staged)


def _maps_part_filename(part_index: int) -> str:
    return MAPS_WOTMOD if part_index <= 1 else f"wotgim_maps-part{part_index}.wotmod"


def _is_maps_part_filename(name: str) -> bool:
    return bool(_MAPS_PART_RE.match(name))


def _is_legacy_maps_part_filename(name: str) -> bool:
    return bool(_LEGACY_MAPS_PART_RE.match(name))


def _archive_uses_zip64(path: str) -> bool:
    try:
        size = os.path.getsize(path)
        if size > ZIP32_MAX_BYTES:
            return True
        with open(path, "rb") as stream:
            stream.seek(max(0, size - 128))
            tail = stream.read(128)
        return b"PK\x06\x06" in tail or b"PK\x06\x07" in tail
    except OSError:
        return False


def _recorded_merged_parts(game_entry: Dict[str, Any]) -> List[Dict[str, str]]:
    raw = game_entry.get("merged_parts")
    if isinstance(raw, list) and raw:
        parts: List[Dict[str, str]] = []
        for item in raw:
            if isinstance(item, dict) and item.get("path") and item.get("sha256"):
                parts.append({
                    "filename": str(item.get("filename") or os.path.basename(item["path"])),
                    "path": str(item["path"]),
                    "sha256": str(item["sha256"]),
                })
        if parts:
            return parts
    if game_entry.get("merged_path") and game_entry.get("merged_sha256"):
        return [{
            "filename": os.path.basename(game_entry["merged_path"]),
            "path": str(game_entry["merged_path"]),
            "sha256": str(game_entry["merged_sha256"]),
        }]
    return []


def _part_backup_path(out_dir: str, dest_path: str, index: int) -> Path:
    if index == 0:
        return Path(out_dir) / ".maps-transaction-backup"
    return Path(out_dir) / f".maps-transaction-backup.{os.path.basename(dest_path)}"


def _recover_map_transaction(game_dir: str, out_dir: str) -> None:
    """Roll back an interrupted map publish, preserving unexpected external edits."""
    journal_path = Path(out_dir) / ".maps-transaction.json"
    if not journal_path.exists():
        return
    try:
        journal = json.loads(journal_path.read_text(encoding="utf-8"))
        destination = Path(_maps_destination(game_dir))
        if (journal["game"] != _map_key(game_dir)
                or journal["destination"] != os.path.normcase(os.path.abspath(destination))):
            raise RuntimeError("Pending map transaction belongs to a different client or version")
        before, desired = journal["before"], journal["desired"]
        current_state = _maps_state(out_dir)
        if current_state != before and current_state != desired:
            raise RuntimeError("Map ownership state changed during an interrupted transaction")

        parts = journal.get("parts")
        if not isinstance(parts, list) or not parts:
            parts = [{
                "destination": str(destination),
                "old_hash": journal["old_hash"],
                "new_hash": journal["new_hash"],
                "backup": str(Path(out_dir) / ".maps-transaction-backup"),
            }]

        for idx, part in enumerate(parts):
            dest = Path(part["destination"])
            old_h = part.get("old_hash")
            new_h = part.get("new_hash")
            backup = Path(part.get("backup") or _part_backup_path(out_dir, str(dest), idx))
            current_hash = _map_hash(str(dest)) if dest.is_file() else None
            if current_hash not in (old_h, new_h):
                raise RuntimeError("Map package changed during an interrupted transaction")
            if current_hash != old_h:
                if old_h is None:
                    dest.unlink(missing_ok=True)
                else:
                    if not backup.is_file() or _map_hash(str(backup)) != old_h:
                        raise RuntimeError("Map transaction backup is missing or modified")
                    _atomic_copy(str(backup), str(dest))
        if current_state != before:
            _save_maps_state(out_dir, before)
        journal_path.unlink()
        for idx, part in enumerate(parts):
            backup = Path(part.get("backup") or _part_backup_path(out_dir, part["destination"], idx))
            backup.unlink(missing_ok=True)
    except (KeyError, TypeError, ValueError, OSError) as err:
        raise RuntimeError(f"Cannot recover pending map transaction: {err}") from err


def _publish_maps_transaction(
    game_dir: str,
    out_dir: str,
    state: Dict[str, Any],
    destination: str,
    staged: Optional[str],
    old_hash: Optional[str],
    *,
    parts: Optional[List[tuple[str, Optional[str], Optional[str]]]] = None,
) -> None:
    """Journal state and all part archives before publishing a merged map package."""
    os.makedirs(out_dir, exist_ok=True)
    journal_path = Path(out_dir) / ".maps-transaction.json"
    if journal_path.exists():
        raise RuntimeError("A map transaction is already pending recovery")
    before = _maps_state(out_dir)
    part_entries = parts if parts is not None else [(destination, staged, old_hash)]
    journal_parts: List[Dict[str, Any]] = []
    for idx, (dest_path, staged_path, part_old_hash) in enumerate(part_entries):
        part_new_hash = _map_hash(staged_path) if staged_path else None
        current_hash = _map_hash(dest_path) if os.path.isfile(dest_path) else None
        if current_hash != part_old_hash:
            raise RuntimeError("Map destination changed while preparing publication")
        backup = _part_backup_path(out_dir, dest_path, idx)
        if part_old_hash is not None:
            _atomic_copy(dest_path, str(backup))
            if _map_hash(str(backup)) != part_old_hash:
                raise RuntimeError("Map transaction backup does not match the installed package")
        journal_parts.append({
            "destination": dest_path,
            "old_hash": part_old_hash,
            "new_hash": part_new_hash,
            "backup": str(backup),
        })

    p0 = journal_parts[0]
    journal = {
        "game": _map_key(game_dir),
        "destination": os.path.normcase(os.path.abspath(destination)),
        "old_hash": p0["old_hash"],
        "new_hash": p0["new_hash"],
        "parts": journal_parts,
        "before": before,
        "desired": state,
    }
    fd, temp = tempfile.mkstemp(prefix=".maps-journal-", dir=out_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(journal, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, journal_path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    try:
        for dest_path, _staged_path, part_old_hash in part_entries:
            current_hash = _map_hash(dest_path) if os.path.isfile(dest_path) else None
            if current_hash != part_old_hash:
                raise RuntimeError("Map destination changed before publication")
        for dest_path, staged_path, _part_old_hash in part_entries:
            if staged_path:
                if os.stat(staged_path).st_dev == os.stat(os.path.dirname(dest_path)).st_dev:
                    os.replace(staged_path, dest_path)
                else:
                    _atomic_copy(staged_path, dest_path)
            elif os.path.exists(dest_path):
                os.unlink(dest_path)
        _save_maps_state(out_dir, state)
    except Exception:
        _recover_map_transaction(game_dir, out_dir)
        raise
    journal_path.unlink()
    for jp in journal_parts:
        Path(jp["backup"]).unlink(missing_ok=True)


def _legacy_map_state_entry(out_dir: str, game_key: str, map_spec: Dict[str, Any]) -> Dict[str, Any]:
    key = map_spec["key"]
    path = os.path.join(out_dir, f"{key}_install_state.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as stream:
            legacy = json.load(stream)
        entry = legacy.get(game_key) if isinstance(legacy, dict) else None
        return entry if isinstance(entry, dict) else {}
    except (OSError, ValueError):
        return {}


def _map_key(game_dir: str) -> str:
    return os.path.normcase(os.path.abspath(game_dir))


def _maps_destination(game_dir: str) -> str:
    info = detect_client_paths(game_dir)
    if not info.get("valid") or not info.get("mods_dir"):
        raise RuntimeError(f"Invalid World of Tanks client directory: {game_dir}")
    return os.path.join(info["mods_dir"], MAPS_WOTMOD)


def _legacy_merged_maps_owned(path: str, game_entry: Dict[str, Any]) -> bool:
    recorded = _recorded_merged_parts(game_entry)
    if not recorded:
        return False
    mods_dir = os.path.dirname(path)
    if os.path.normcase(os.path.abspath(mods_dir)) != os.path.normcase(os.path.abspath(os.path.dirname(recorded[0]["path"]))):
        return False
    if os.path.isdir(mods_dir):
        for entry in os.listdir(mods_dir):
            if _is_maps_part_filename(entry):
                return False
    for part in recorded:
        ppath = part["path"]
        if not _is_legacy_maps_part_filename(os.path.basename(ppath)):
            return False
        if not os.path.isfile(ppath) or _map_hash(ppath) != part["sha256"]:
            return False
    return True


def _merged_maps_owned(path: str, game_entry: Dict[str, Any]) -> bool:
    recorded = _recorded_merged_parts(game_entry)
    if not recorded:
        return False
    mods_dir = os.path.dirname(path)
    recorded_names = {os.path.basename(p["path"]).lower() for p in recorded}
    if os.path.isdir(mods_dir):
        for entry in os.listdir(mods_dir):
            if _is_maps_part_filename(entry) and entry.lower() not in recorded_names:
                return False
    for part in recorded:
        ppath = part["path"]
        if not os.path.isfile(ppath) or _map_hash(ppath) != part["sha256"]:
            return False
    return os.path.isfile(path) and os.path.normcase(os.path.abspath(path)) == os.path.normcase(os.path.abspath(recorded[0]["path"]))


def _any_merged_parts_exist(mods_dir: str, game_entry: Dict[str, Any]) -> bool:
    if os.path.isdir(mods_dir):
        for entry in os.listdir(mods_dir):
            if _is_maps_part_filename(entry):
                return True
    return any(os.path.exists(p["path"]) for p in _recorded_merged_parts(game_entry))


def _maps_game_entry(
    game_dir: str,
    out_dir: str,
    map_spec: Optional[Dict[str, Any]] = None,
    *,
    state: Optional[Dict[str, Any]] = None,
) -> tuple[Dict[str, Any], str, Dict[str, Any]]:
    if state is None:
        state = _maps_state(out_dir)
    game_key = _map_key(game_dir)
    game_entry = state.setdefault(game_key, {})
    if not isinstance(game_entry, dict):
        game_entry = {}
        state[game_key] = game_entry
    maps_map = game_entry.setdefault("maps", {})
    if not isinstance(maps_map, dict):
        maps_map = {}
        game_entry["maps"] = maps_map
    if map_spec is not None and map_spec["key"] not in maps_map:
        legacy = _legacy_map_state_entry(out_dir, game_key, map_spec)
        if legacy.get("desired"):
            maps_map[map_spec["key"]] = {
                "desired": True,
                "map_id": map_spec["map_id"],
                "name": map_spec["name"],
                "wotmod": map_spec["wotmod"],
                "source_sha256": legacy.get("sha256", ""),
            }
    return state, game_key, game_entry


def _is_wotgim_map_zip(archive: zipfile.ZipFile) -> bool:
    try:
        meta = archive.read("meta.xml").decode("utf-8", errors="ignore")
    except KeyError:
        return False
    return (
        "<id>local.wotgim.map." in meta
        or "<id>local.wotgim.maps" in meta
        or "WOT G.I.M Map build" in meta
        or "WOT G.I.M Karelia build" in meta
    )


def is_wotgim_map_archive(path: str) -> bool:
    meta = _wotmod_metadata(path)
    if meta is None:
        return False
    meta_xml = meta[0]
    return (
        "<id>local.wotgim.map." in meta_xml
        or "<id>local.wotgim.maps" in meta_xml
        or "WOT G.I.M Map build" in meta_xml
        or "WOT G.I.M Karelia build" in meta_xml
    )


def _legacy_map_archives_in_mods(
    mods_dir: str,
    extra_names: Optional[set[str]] = None,
    keep_names: Optional[set[str]] = None,
) -> List[str]:
    if not mods_dir or not os.path.isdir(mods_dir):
        return []
    known_legacy = {n.lower() for names in LEGACY_MAP_WOTMODS.values() for n in names}
    if extra_names:
        known_legacy.update(n.lower() for n in extra_names)
    keep = {n.lower() for n in keep_names} if keep_names else {MAPS_WOTMOD.lower()}
    found: List[str] = []
    for name in sorted(os.listdir(mods_dir)):
        low = name.lower()
        if not low.endswith(".wotmod") or low in keep or _is_maps_part_filename(low):
            continue
        path = os.path.join(mods_dir, name)
        if low in known_legacy or is_wotgim_map_archive(path):
            found.append(name)
    return found


def _map_collisions(
    archive_paths: "str | List[str]",
    mods_dir: str,
    label: str,
    ignored_names: Optional[set[str]] = None,
) -> None:
    paths = [archive_paths] if isinstance(archive_paths, str) else list(archive_paths)
    ignored = {MAPS_WOTMOD.lower()}
    if ignored_names:
        ignored.update(n.lower() for n in ignored_names)
    resources: set[str] = set()
    for ap in paths:
        with zipfile.ZipFile(ap) as archive:
            resources.update(name.lower() for name in archive.namelist() if name.lower().startswith("res/") and not name.endswith("/"))
    for name in os.listdir(mods_dir):
        low = name.lower()
        if not low.endswith(".wotmod") or low in ignored or _is_maps_part_filename(low):
            continue
        path = os.path.join(mods_dir, name)
        try:
            with zipfile.ZipFile(path) as archive:
                overlap = resources.intersection(item.lower() for item in archive.namelist())
            if overlap:
                raise RuntimeError(f"{label} VFS collision with {name}: {sorted(overlap)[0]}")
        except (OSError, zipfile.BadZipFile) as err:
            raise RuntimeError(f"Cannot check VFS collisions in {name}: {err}") from err


def _unscale_atlas_processed(data: bytes, factor: int) -> bytes:
    """Recover vanilla .atlas_processed bytes when a source archive stores a scaled copy."""
    if factor <= 1:
        return data
    parsed = parse_atlas_processed(data)
    if parsed is None:
        return data
    import struct as _struct
    chunks = [_struct.pack(
        "<4I",
        parsed["version"],
        max(1, parsed["width"] // factor),
        max(1, parsed["height"] // factor),
        parsed["atlas_type"],
    )]
    for slot in parsed["slots"]:
        chunks.append(_struct.pack(
            "<4I",
            slot["x0"] // factor, slot["x1"] // factor,
            slot["y0"] // factor, slot["y1"] // factor,
        ))
        chunks.append(slot["path"].encode("ascii") + b"\x00")
    return b"".join(chunks)


def _archive_atlas_factor(zf: zipfile.ZipFile, atlas_entry: str) -> int:
    try:
        from map_textures import _map_manifest
        manifest = _map_manifest(zf)
        info = (manifest.get("atlases") or {}).get(atlas_entry)
        if isinstance(info, dict) and info.get("factor") in (1, 2, 4):
            return int(info["factor"])
    except Exception:
        pass
    return 1


def _collect_merged_map_entries(sources: List[tuple[str, str, Dict[str, Any]]]):
    chosen: Dict[str, tuple[str, zipfile.ZipInfo]] = {}
    atlas_candidates: Dict[str, List[tuple[str, zipfile.ZipInfo]]] = {}
    opened: Dict[str, zipfile.ZipFile] = {}
    for map_key, src_path, _meta in sources:
        zf = zipfile.ZipFile(src_path, "r")
        opened[map_key] = zf
        for info in zf.infolist():
            low = info.filename.lower()
            if not low.startswith("res/") or info.is_dir() or low.endswith("/"):
                continue
            if low.endswith(".atlas_processed"):
                atlas_candidates.setdefault(low, []).append((map_key, info))
                continue
            prev = chosen.get(low)
            if prev is None or info.file_size > prev[1].file_size:
                chosen[low] = (map_key, info)

    merged_atlases: Dict[str, tuple[str, bytes]] = {}
    dds_dims_cache: Dict[str, tuple[int, int]] = {}

    def _chosen_dds_dims(slot_path: str) -> Optional[tuple[int, int]]:
        base = slot_path.lower().replace("\\", "/")
        for ext in (".dds", ".png", ".tga"):
            if base.endswith(ext):
                base = base[:-len(ext)]
                break
        base = base.removesuffix("_hd")
        for cand in (f"res/{base}_hd.dds", f"res/{base}.dds"):
            if cand in dds_dims_cache:
                return dds_dims_cache[cand]
            hit = chosen.get(cand)
            if hit is not None:
                mk, sinfo = hit
                with opened[mk].open(sinfo, "r") as fp:
                    hdr = parse_dds_header(fp.read(128))
                dims = (hdr["width"], hdr["height"])
                dds_dims_cache[cand] = dims
                return dims
        return None

    for low_key, cands in sorted(atlas_candidates.items()):
        mk0, info0 = cands[0]
        raw0 = opened[mk0].read(info0)
        src_factor = _archive_atlas_factor(opened[mk0], info0.filename[4:])
        vanilla_raw = _unscale_atlas_processed(raw0, src_factor)
        parsed = parse_atlas_processed(vanilla_raw)
        if parsed is None:
            continue
        min_factor = 4
        for slot in parsed["slots"]:
            sw = slot["x1"] - slot["x0"]
            sh = slot["y1"] - slot["y0"]
            dims = _chosen_dds_dims(slot["path"])
            if dims is None or sw <= 0 or sh <= 0:
                min_factor = 1
                break
            tw, th = dims
            if tw % sw != 0 or th % sh != 0:
                min_factor = 1
                break
            min_factor = min(min_factor, tw // sw, th // sh)
        max_edge = max(parsed["width"], parsed["height"])
        final_factor = 1
        for cand_f in (4, 2):
            if min_factor >= cand_f and max_edge * cand_f <= ATLAS_MAX_DIM:
                final_factor = cand_f
                break
        if final_factor >= 2:
            merged_atlases[low_key] = (info0.filename, scale_atlas_processed(vanilla_raw, final_factor))

    map_names = ", ".join(meta.get("name", map_key) for map_key, _p, meta in sources)
    return opened, chosen, merged_atlases, map_names


def _maps_meta_xml(map_names: str, part_index: int = 1) -> bytes:
    suffix = "" if part_index <= 1 else f".part{part_index}"
    part_label = "" if part_index <= 1 else f" (Part {part_index})"
    return (
        "<root>"
        f"<id>local.wotgim.maps{suffix}</id>"
        "<version>1.0.0</version>"
        f"<name>WOT G.I.M Map Textures{part_label}</name>"
        f"<description>Merged AI-upscaled map textures ({map_names}).</description>"
        "</root>\n"
    ).encode("utf-8")


def _write_merged_maps_wotmod(staged_path: str, sources: List[tuple[str, str, Dict[str, Any]]]) -> int:
    opened: Dict[str, zipfile.ZipFile] = {}
    try:
        opened, chosen, merged_atlases, map_names = _collect_merged_map_entries(sources)
        meta_xml = _maps_meta_xml(map_names, 1)
        with zipfile.ZipFile(staged_path, "w", compression=zipfile.ZIP_STORED, allowZip64=False) as out_zf:
            mi = zipfile.ZipInfo(filename="meta.xml", date_time=(2026, 1, 1, 0, 0, 0))
            mi.compress_type = zipfile.ZIP_STORED
            out_zf.writestr(mi, meta_xml)
            for low_key in sorted(merged_atlases):
                filename, payload = merged_atlases[low_key]
                zi = zipfile.ZipInfo(filename=filename, date_time=(2026, 1, 1, 0, 0, 0))
                zi.compress_type = zipfile.ZIP_STORED
                out_zf.writestr(zi, payload)
            for low_key in sorted(chosen):
                map_key, src_info = chosen[low_key]
                zi = zipfile.ZipInfo(filename=src_info.filename, date_time=(2026, 1, 1, 0, 0, 0))
                zi.compress_type = zipfile.ZIP_STORED
                with opened[map_key].open(src_info, "r") as src_stream, out_zf.open(zi, "w") as dst_stream:
                    shutil.copyfileobj(src_stream, dst_stream, 1024 * 1024)
        return len(chosen) + len(merged_atlases)
    finally:
        for zf in opened.values():
            try:
                zf.close()
            except Exception:
                pass


def _write_merged_maps_parts(
    staging_dir: str,
    sources: List[tuple[str, str, Dict[str, Any]]],
    *,
    max_part_bytes: Optional[int] = None,
) -> List[tuple[str, str]]:
    """Write merged map entries across one or more non-ZIP64 (<2 GiB) ZIP_STORED .wotmod parts."""
    limit = min(ZIP32_MAX_BYTES - 1024 * 1024, max_part_bytes or MAX_WOTMOD_PART_BYTES)
    opened: Dict[str, zipfile.ZipFile] = {}
    staged_paths: List[str] = []
    try:
        opened, chosen, merged_atlases, map_names = _collect_merged_map_entries(sources)
        items: List[tuple[str, int, Any]] = []
        for low_key in sorted(merged_atlases):
            filename, payload = merged_atlases[low_key]
            items.append((filename, len(payload), payload))
        for low_key in sorted(chosen):
            map_key, src_info = chosen[low_key]
            items.append((src_info.filename, src_info.file_size, (map_key, src_info)))

        buckets: List[List[tuple[str, int, Any]]] = []
        current: List[tuple[str, int, Any]] = []
        current_bytes = 4096
        for item in items:
            est = item[1] + len(item[0].encode("utf-8")) * 2 + 128
            if current and current_bytes + est > limit:
                buckets.append(current)
                current = [item]
                current_bytes = 4096 + est
            else:
                current.append(item)
                current_bytes += est
        if current or not buckets:
            buckets.append(current)

        results: List[tuple[str, str]] = []
        for idx, bucket in enumerate(buckets, 1):
            part_name = _maps_part_filename(idx)
            fd, staged = tempfile.mkstemp(prefix=f".{part_name}-", suffix=".tmp", dir=staging_dir)
            os.close(fd)
            staged_paths.append(staged)
            meta_xml = _maps_meta_xml(map_names, idx)
            with zipfile.ZipFile(staged, "w", compression=zipfile.ZIP_STORED, allowZip64=False) as out_zf:
                mi = zipfile.ZipInfo(filename="meta.xml", date_time=(2026, 1, 1, 0, 0, 0))
                mi.compress_type = zipfile.ZIP_STORED
                out_zf.writestr(mi, meta_xml)
                for filename, _sz, src in bucket:
                    zi = zipfile.ZipInfo(filename=filename, date_time=(2026, 1, 1, 0, 0, 0))
                    zi.compress_type = zipfile.ZIP_STORED
                    if isinstance(src, bytes):
                        out_zf.writestr(zi, src)
                    else:
                        map_key, src_info = src
                        with opened[map_key].open(src_info, "r") as src_stream, out_zf.open(zi, "w") as dst_stream:
                            shutil.copyfileobj(src_stream, dst_stream, 1024 * 1024)
            results.append((part_name, staged))
        return results
    except Exception:
        for sp in staged_paths:
            if os.path.exists(sp):
                try:
                    os.unlink(sp)
                except OSError:
                    pass
        raise
    finally:
        for zf in opened.values():
            try:
                zf.close()
            except Exception:
                pass


def _deploy_merged_maps(
    game_dir: str,
    out_dir: str,
    state: Dict[str, Any],
    game_entry: Dict[str, Any],
    *,
    label: str,
    validate_sources: bool = True,
) -> None:
    destination = _maps_destination(game_dir)
    mods_dir = os.path.dirname(destination)
    if _any_merged_parts_exist(mods_dir, game_entry) and not (
        _merged_maps_owned(destination, game_entry) or _legacy_merged_maps_owned(destination, game_entry)
    ):
        raise RuntimeError(f"{label} destination already exists and is not an unchanged owned package")

    maps_map = game_entry.get("maps", {})
    desired_items = sorted(
        ((k, v) for k, v in maps_map.items() if isinstance(v, dict) and v.get("desired")),
        key=lambda item: item[0],
    )
    known_wotmods = {str(v.get("wotmod", "")) for v in maps_map.values() if isinstance(v, dict) and v.get("wotmod")}
    old_parts = _recorded_merged_parts(game_entry)
    old_hashes_by_dest = {
        os.path.normcase(os.path.abspath(p["path"])): (p["path"], p["sha256"])
        for p in old_parts
        if os.path.isfile(p["path"])
    }

    if not desired_items:
        legacy_to_remove = _legacy_map_archives_in_mods(mods_dir, known_wotmods, keep_names=set())
        parts_spec = [(orig_path, None, old_h) for orig_path, old_h in old_hashes_by_dest.values()]
        if not parts_spec and os.path.isfile(destination):
            parts_spec = [(destination, None, game_entry.get("merged_sha256"))]
        game_entry.pop("merged_path", None)
        game_entry.pop("merged_sha256", None)
        game_entry.pop("merged_parts", None)
        if parts_spec:
            _publish_maps_transaction(game_dir, out_dir, state, destination, None, None, parts=parts_spec)
        else:
            _save_maps_state(out_dir, state)
        _remove_files(mods_dir, legacy_to_remove)
        return

    sources: List[tuple[str, str, Dict[str, Any]]] = []
    for map_key, meta in desired_items:
        src_name = normalize_map_wotmod(map_key, meta.get("wotmod"))
        src_path = os.path.join(out_dir, src_name)
        if not os.path.isfile(src_path) and meta.get("wotmod") and meta["wotmod"] != src_name:
            fallback = os.path.join(out_dir, meta["wotmod"])
            if os.path.isfile(fallback):
                src_name = meta["wotmod"]
                src_path = fallback
        if not os.path.isfile(src_path):
            raise FileNotFoundError(f"Built package for {meta.get('name', map_key)} not found: {src_path}")
        if validate_sources:
            spec = make_map_spec(meta["map_id"]) if meta.get("map_id") else {"key": map_key, "map_id": map_key, "name": meta.get("name", map_key), "wotmod": src_name}
            valid, detail = validate_map_build(game_dir, spec, src_path)
            if not valid:
                raise ValueError(detail)
        sources.append((map_key, src_path, meta))

    os.makedirs(mods_dir, exist_ok=True)
    staged_parts = _write_merged_maps_parts(out_dir, sources)
    staged_files = [sp for _, sp in staged_parts]
    try:
        keep_names = {fn for fn, _ in staged_parts}
        legacy_to_remove = _legacy_map_archives_in_mods(mods_dir, known_wotmods, keep_names=keep_names)
        _map_collisions(staged_files, mods_dir, label, set(legacy_to_remove) | keep_names)
        if _any_merged_parts_exist(mods_dir, game_entry) and not (
            _merged_maps_owned(destination, game_entry) or _legacy_merged_maps_owned(destination, game_entry)
        ):
            raise RuntimeError(f"{label} destination changed during installation")

        new_parts_meta: List[Dict[str, str]] = []
        parts_spec: List[tuple[str, Optional[str], Optional[str]]] = []
        new_dest_norms: set[str] = set()
        for part_name, staged_path in staged_parts:
            dest_path = os.path.join(mods_dir, part_name)
            norm = os.path.normcase(os.path.abspath(dest_path))
            new_dest_norms.add(norm)
            digest = _map_hash(staged_path)
            new_parts_meta.append({"filename": part_name, "path": norm, "sha256": digest})
            old_h = old_hashes_by_dest.get(norm, (dest_path, None))[1]
            parts_spec.append((dest_path, staged_path, old_h))
        for norm, (orig_path, old_h) in old_hashes_by_dest.items():
            if norm not in new_dest_norms:
                parts_spec.append((orig_path, None, old_h))

        game_entry["merged_path"] = new_parts_meta[0]["path"]
        game_entry["merged_sha256"] = new_parts_meta[0]["sha256"]
        game_entry["merged_parts"] = new_parts_meta
        _publish_maps_transaction(game_dir, out_dir, state, destination, None, None, parts=parts_spec)
    finally:
        for sp in staged_files:
            if os.path.exists(sp):
                os.unlink(sp)
    _remove_files(mods_dir, legacy_to_remove)


_MAP_MANIFEST_LOCK = threading.Lock()
_MAP_MANIFEST_CACHE: "OrderedDict[tuple[str, int, int], dict]" = OrderedDict()
_MAP_MANIFEST_CACHE_MAX = 128

_MOD_ENTRIES_LOCK = threading.Lock()
_MOD_ENTRIES_CACHE: "OrderedDict[tuple[str, int, int], tuple[frozenset[str], bool]]" = OrderedDict()
_MOD_ENTRIES_CACHE_MAX = 256


def _read_map_manifest_cached(archive_path: str, size: int, mtime_ns: int) -> dict:
    key = (os.path.normcase(os.path.abspath(archive_path)), size, mtime_ns)
    with _MAP_MANIFEST_LOCK:
        cached = _MAP_MANIFEST_CACHE.get(key)
        if cached is not None:
            _MAP_MANIFEST_CACHE.move_to_end(key)
            return cached
    manifest = read_map_manifest(archive_path)
    with _MAP_MANIFEST_LOCK:
        _MAP_MANIFEST_CACHE[key] = manifest
        _MAP_MANIFEST_CACHE.move_to_end(key)
        while len(_MAP_MANIFEST_CACHE) > _MAP_MANIFEST_CACHE_MAX:
            _MAP_MANIFEST_CACHE.popitem(last=False)
    return manifest


def _mod_archive_entries_and_map_flag(path: str) -> tuple[frozenset[str], bool]:
    st = os.stat(path)
    key = (os.path.normcase(os.path.abspath(path)), st.st_size, st.st_mtime_ns)
    with _MOD_ENTRIES_LOCK:
        cached = _MOD_ENTRIES_CACHE.get(key)
        if cached is not None:
            _MOD_ENTRIES_CACHE.move_to_end(key)
            return cached
    with zipfile.ZipFile(path) as archive:
        entries = frozenset(item.lower() for item in archive.namelist())
        legacy = _is_wotgim_map_zip(archive)
    val = (entries, legacy)
    with _MOD_ENTRIES_LOCK:
        _MOD_ENTRIES_CACHE[key] = val
        _MOD_ENTRIES_CACHE.move_to_end(key)
        while len(_MOD_ENTRIES_CACHE) > _MOD_ENTRIES_CACHE_MAX:
            _MOD_ENTRIES_CACHE.popitem(last=False)
    return val


class _MapStatusInspection:
    """Share filesystem observations across the maps in one status response."""

    def __init__(self, game_dir: str, out_dir: str) -> None:
        self.game_dir = game_dir
        self.out_dir = out_dir

    @cached_property
    def package_stamp(self) -> tuple[tuple[str, int, int], ...]:
        return _packages_signature(self.game_dir)

    @cached_property
    def state(self) -> Dict[str, Any]:
        return _maps_state(self.out_dir)

    @cached_property
    def destination(self) -> tuple[str, bool, bool, bool, bool]:
        path = _maps_destination(self.game_dir)
        mods_dir = os.path.dirname(path)
        _, _, entry = _maps_game_entry(self.game_dir, self.out_dir, state=self.state)
        any_exists = _any_merged_parts_exist(mods_dir, entry)
        owned = _merged_maps_owned(path, entry)
        legacy_owned = (not owned) and _legacy_merged_maps_owned(path, entry)
        zip64 = owned and any(
            _archive_uses_zip64(p["path"])
            for p in _recorded_merged_parts(entry)
            if os.path.isfile(p["path"])
        )
        return path, any_exists, owned, zip64, legacy_owned

    @cached_property
    def collisions(self) -> Dict[str, tuple[bool, Optional[str], Optional[OSError | zipfile.BadZipFile]]]:
        destination = self.destination[0]
        mods_dir = os.path.dirname(destination)
        _, _, game_entry = _maps_game_entry(self.game_dir, self.out_dir, state=self.state)
        part_paths = [p["path"] for p in _recorded_merged_parts(game_entry) if os.path.isfile(p["path"])] or [destination]
        resources: set[str] = set()
        for pp in part_paths:
            dest_entries, _ = _mod_archive_entries_and_map_flag(pp)
            resources.update(name for name in dest_entries if name.startswith("res/") and not name.endswith("/"))
        known_legacy = {n.lower() for names in LEGACY_MAP_WOTMODS.values() for n in names}
        result = {}
        for name in os.listdir(mods_dir):
            low = name.lower()
            if not low.endswith(".wotmod") or _is_maps_part_filename(low) or low in known_legacy:
                continue
            try:
                entries, legacy = _mod_archive_entries_and_map_flag(os.path.join(mods_dir, name))
                overlap = resources.intersection(entries)
                result[name] = legacy, min(overlap) if overlap else None, None
            except (OSError, zipfile.BadZipFile) as err:
                result[name] = False, None, err
        return result


def map_package_statuses(
    game_dir: str, out_dir: str, maps: List[Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    inspection = _MapStatusInspection(game_dir, out_dir)
    return {spec["key"]: map_package_status(game_dir, out_dir, spec, _inspection=inspection) for spec in maps}


def map_package_status(
    game_dir: str,
    out_dir: str,
    map_spec: Dict[str, Any],
    *,
    _inspection: Optional[_MapStatusInspection] = None,
) -> Dict[str, Any]:
    inspection = _inspection if _inspection is not None else _MapStatusInspection(game_dir, out_dir)
    map_name = map_spec["name"]
    local = os.path.join(out_dir, map_spec["wotmod"])
    mtime_ns = 0
    try:
        st = os.stat(local)
        size = st.st_size if os.path.isfile(local) else None
        mtime_ns = st.st_mtime_ns
    except OSError:
        size = None
    local_exists = size is not None
    local_ok, local_detail = (
        _validate_map_build_cached(game_dir, map_spec, local, inspection.package_stamp)
        if local_exists else (True, f"No local {map_name} build")
    )
    selection = set(map_spec.get("textures", []))
    built, marked, rebuild = False, False, bool(selection)
    if local_exists:
        try:
            manifest = _read_map_manifest_cached(local, size, mtime_ns)
            marked = manifest.get("marked") is True
            rebuild = (not local_ok or set(manifest["sources"]) != selection
                       or manifest["scale"] != map_spec.get("scale", 2)
                       or (any(is_map_normal(entry) for entry in selection)
                           and manifest.get("normal_scale") != map_spec.get("normal_scale", 2))
                       or marked != bool(map_spec.get("mark_badges", False)))
            built = True
        except (OSError, ValueError, KeyError, zipfile.BadZipFile):
            pass
    result = {
        "key": map_spec["key"],
        "map_id": map_spec["map_id"],
        "name": map_name,
        "wotmod": map_spec["wotmod"],
        "deployed_wotmod": MAPS_WOTMOD,
        "local_exists": local_exists,
        "local_ok": local_ok,
        "local_detail": local_detail,
        "built": built,
        "marked": marked,
        "rebuild": rebuild,
        "size": size if built else None,
        "installed": False,
        "desired": False,
    }
    try:
        _, _, game_entry = _maps_game_entry(game_dir, out_dir, map_spec, state=inspection.state)
        entry = game_entry.get("maps", {}).get(map_spec["key"]) or {}
        desired = result["desired"] = bool(entry.get("desired"))
        _, exists, owned, zip64_issue, legacy_owned = inspection.destination
        installed = owned and desired
        result["installed"] = installed
        if exists and not owned:
            if legacy_owned:
                if not desired:
                    result.update(ok=True, status="removed", detail=f"{map_name} is not installed")
                else:
                    result.update(
                        ok=False,
                        status="missing",
                        detail=f"{map_name} uses legacy archive name; Apply & Sync to migrate to {MAPS_WOTMOD}",
                    )
            else:
                result.update(ok=False, status="conflict", detail=f"{MAPS_WOTMOD} is not owned or was modified")
        elif not desired:
            result.update(ok=True, status="removed", detail=f"{map_name} is not installed")
        elif not installed:
            result.update(ok=False, status="missing", detail=f"{map_name} is not installed for this client version")
        elif zip64_issue:
            result.update(
                ok=False, status="stale",
                detail="Installed map archive exceeds 2 GiB (ZIP64); Apply & Sync to split into multi-part archives",
            )
        else:
            if not local_ok:
                result.update(ok=False, status="stale", detail=local_detail)
            else:
                for archive, (legacy, overlap, error) in inspection.collisions.items():
                    if legacy or archive.lower() == map_spec["wotmod"].lower():
                        continue
                    if error is not None:
                        raise RuntimeError(f"Cannot check VFS collisions in {archive}: {error}") from error
                    if overlap is not None:
                        raise RuntimeError(f"{map_name} VFS collision with {archive}: {overlap}")
                differs = local_exists and bool(entry.get("source_sha256")) and _map_hash(local) != entry["source_sha256"]
                result.update(
                    ok=True,
                    status="installed",
                    detail=(f"{map_name} installed in {MAPS_WOTMOD}; local build differs" if differs else f"{map_name} installed and verified"),
                    local_differs=differs,
                )
    except (OSError, RuntimeError, ValueError, zipfile.BadZipFile) as err:
        result.update(ok=False, status="error", detail=str(err))
    return result


def install_map_package(game_dir: str, out_dir: str, map_spec: Dict[str, Any]) -> Dict[str, Any]:
    _recover_map_transaction(game_dir, out_dir)
    local = os.path.join(out_dir, map_spec["wotmod"])
    if not os.path.isfile(local):
        raise FileNotFoundError(f"Built package for {map_spec['name']} not found: {local}")
    valid, detail = validate_map_build(game_dir, map_spec, local)
    if not valid:
        raise ValueError(detail)
    state, _, game_entry = _maps_game_entry(game_dir, out_dir, map_spec)
    game_entry.setdefault("maps", {})[map_spec["key"]] = {
        "desired": True,
        "map_id": map_spec["map_id"],
        "name": map_spec["name"],
        "wotmod": map_spec["wotmod"],
        "source_sha256": _map_hash(local),
    }
    _deploy_merged_maps(game_dir, out_dir, state, game_entry, label=map_spec["name"])
    return map_package_status(game_dir, out_dir, map_spec)


def remove_map_package(game_dir: str, out_dir: str, map_spec: Dict[str, Any]) -> Dict[str, Any]:
    _recover_map_transaction(game_dir, out_dir)
    state, _, game_entry = _maps_game_entry(game_dir, out_dir, map_spec)
    destination = _maps_destination(game_dir)
    mods_dir = os.path.dirname(destination)
    if _any_merged_parts_exist(mods_dir, game_entry) and not (
        _merged_maps_owned(destination, game_entry) or _legacy_merged_maps_owned(destination, game_entry)
    ):
        raise RuntimeError(f"{map_spec['name']} destination is not an unchanged owned package")
    maps_map = game_entry.setdefault("maps", {})
    existing = maps_map.get(map_spec["key"]) or {}
    maps_map[map_spec["key"]] = {**existing, "desired": False}
    _deploy_merged_maps(game_dir, out_dir, state, game_entry, label=map_spec["name"])
    return map_package_status(game_dir, out_dir, map_spec)


def _sync_map_package(game_dir: str, out_dir: str, map_spec: Dict[str, Any]) -> Dict[str, Any]:
    _recover_map_transaction(game_dir, out_dir)
    state, _, game_entry = _maps_game_entry(game_dir, out_dir, map_spec)
    entry = game_entry.get("maps", {}).get(map_spec["key"]) or {}
    if not entry.get("desired"):
        return map_package_status(game_dir, out_dir, map_spec)
    try:
        destination = _maps_destination(game_dir)
        mods_dir = os.path.dirname(destination)
        local = os.path.join(out_dir, map_spec["wotmod"])
        previous = game_entry.get("merged_path", "")
        local_hash = _map_hash(local) if os.path.isfile(local) else ""
        if (
            previous
            and os.path.normcase(os.path.abspath(previous)) != os.path.normcase(os.path.abspath(destination))
            and _merged_maps_owned(previous, game_entry)
        ):
            recorded = _recorded_merged_parts(game_entry)
            if any(_archive_uses_zip64(p["path"]) for p in recorded if os.path.isfile(p["path"])):
                if os.path.isfile(local) and (not entry.get("source_sha256") or local_hash == entry["source_sha256"]):
                    _deploy_merged_maps(game_dir, out_dir, state, game_entry, label=map_spec["name"])
                    return map_package_status(game_dir, out_dir, map_spec)
                raise RuntimeError("Installed map archive exceeds 2 GiB (ZIP64); rebuild or Apply & Sync")
            for part in recorded:
                valid, detail = validate_map_build(game_dir, map_spec, part["path"])
                if not valid:
                    raise ValueError(detail)
            os.makedirs(mods_dir, exist_ok=True)
            staged_files: List[str] = []
            parts_spec: List[tuple[str, Optional[str], Optional[str]]] = []
            new_parts_meta: List[Dict[str, str]] = []
            try:
                for idx, part in enumerate(recorded, 1):
                    p_name = _maps_part_filename(idx)
                    dest_part = os.path.join(mods_dir, p_name)
                    if os.path.exists(dest_part):
                        raise RuntimeError("Map destination already exists in the new client version")
                    fd, staged = tempfile.mkstemp(prefix=f".{p_name}-", suffix=".tmp", dir=mods_dir)
                    os.close(fd)
                    staged_files.append(staged)
                    shutil.copyfile(part["path"], staged)
                    parts_spec.append((dest_part, staged, None))
                    new_parts_meta.append({
                        "filename": p_name,
                        "path": os.path.normcase(os.path.abspath(dest_part)),
                        "sha256": part["sha256"],
                    })
                _map_collisions(staged_files, mods_dir, map_spec["name"], set(_legacy_map_archives_in_mods(mods_dir)))
                game_entry["merged_path"] = new_parts_meta[0]["path"]
                game_entry["merged_sha256"] = new_parts_meta[0]["sha256"]
                game_entry["merged_parts"] = new_parts_meta
                _publish_maps_transaction(game_dir, out_dir, state, destination, None, None, parts=parts_spec)
            finally:
                for sp in staged_files:
                    if os.path.exists(sp):
                        os.unlink(sp)
            return map_package_status(game_dir, out_dir, map_spec)

        if os.path.isfile(local) and (not entry.get("source_sha256") or local_hash == entry["source_sha256"]):
            _deploy_merged_maps(game_dir, out_dir, state, game_entry, label=map_spec["name"])
            return map_package_status(game_dir, out_dir, map_spec)
        raise RuntimeError(f"Previously installed {map_spec['name']} package is no longer available unchanged")
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile) as err:
        destination = _maps_destination(game_dir)
        owned = _merged_maps_owned(destination, game_entry)
        if isinstance(err, ValueError) and owned:
            _publish_maps_transaction(game_dir, out_dir, state, destination, None, game_entry["merged_sha256"])
            owned = False
        return {
            "key": map_spec["key"],
            "map_id": map_spec["map_id"],
            "name": map_spec["name"],
            "wotmod": map_spec["wotmod"],
            "ok": False,
            "status": "stale",
            "detail": str(err),
            "installed": owned,
            "desired": True,
        }

def deploy_configured_maps(game_dir: str, out_dir: str, config: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    _recover_map_transaction(game_dir, out_dir)
    state, _, game_entry = _maps_game_entry(game_dir, out_dir)
    maps_map = game_entry.setdefault("maps", {})
    configured = get_configured_maps(config)
    configured_keys = {m["key"] for m in configured}

    for key, entry in list(maps_map.items()):
        if key not in configured_keys and isinstance(entry, dict):
            maps_map[key] = {**entry, "desired": False}

    for map_cfg in configured:
        key = map_cfg["key"]
        want = bool(map_cfg.get("enabled", True) and map_cfg.get("textures"))
        local = os.path.join(out_dir, map_cfg["wotmod"])
        if want:
            if not os.path.isfile(local):
                raise ValueError(f"Build the current {map_cfg['name']} selection before installing")
            manifest = read_map_manifest(local)
            if (set(manifest["sources"]) != set(map_cfg.get("textures", []))
                    or manifest["scale"] != map_cfg.get("scale", 2)
                    or (any(is_map_normal(entry) for entry in manifest["sources"])
                        and manifest.get("normal_scale") != map_cfg.get("normal_scale", 2))
                    or (manifest.get("marked") is True) != bool(map_cfg.get("mark_badges", False))):
                raise ValueError(f"Build the current {map_cfg['name']} selection before installing")
            maps_map[key] = {
                "desired": True,
                "map_id": map_cfg["map_id"],
                "name": map_cfg["name"],
                "wotmod": map_cfg["wotmod"],
                "source_sha256": _map_hash(local),
            }
        elif key in maps_map and isinstance(maps_map[key], dict):
            maps_map[key] = {**maps_map[key], "desired": False}

    _deploy_merged_maps(game_dir, out_dir, state, game_entry, label="Map Textures")
    return map_package_statuses(game_dir, out_dir, configured)


def selected_attachment_ids(config: Dict[str, Any]) -> list[int]:
    raw = config.get("attachment_ids")
    return sorted({value for value in raw if type(value) is int and value > 0}) if isinstance(raw, list) else []


def _selected_attachment_textures(ids: Sequence[int], items: dict) -> list[dict]:
    unresolved = [item_id for item_id in ids if not items.get(item_id, {}).get("textures")]
    if unresolved:
        details = "; ".join(
            f"{item_id}: {items.get(item_id, {}).get('blocked_reason') or 'no supported textures'}"
            for item_id in unresolved
        )
        raise ValueError(f"3D attachment selection unavailable ({details})")
    unique = {asset["entry"].casefold(): asset for item_id in ids for asset in items[item_id]["textures"]}
    return [unique[key] for key in sorted(unique)]


def resolve_selected_attachment_textures(game_dir: str, ids: Sequence[int]) -> list[dict]:
    return _selected_attachment_textures(ids, resolve_attachment_assets(game_dir, ids))


def attachment_package_status(game_dir: str, out_dir: str, mods_dir: str, config: Dict[str, Any],
                              *, verify_members: bool = False) -> dict:
    ids = selected_attachment_ids(config)
    local = Path(out_dir) / ATTACHMENT_WOTMOD
    installed = Path(mods_dir) / ATTACHMENT_WOTMOD if mods_dir else None
    status = {"selected_count": len(ids), "items": [], "built": False, "installed": False, "action": "", "error": ""}
    if installed and installed.is_file():
        status["installed"] = is_attachment_archive(installed)
        if not status["installed"]:
            if ids:
                status["error"] = f"An unowned package uses the name {ATTACHMENT_WOTMOD}"
            return status
    if not ids:
        if status["installed"]:
            status["action"] = "remove"
        return status
    if local.is_file() and not is_attachment_archive(local):
        status["error"] = f"An unowned local package uses the name {ATTACHMENT_WOTMOD}"
        return status
    try:
        selected = resolve_attachment_assets(game_dir, ids)
        status["items"] = [{"id": item_id, "name": item["name"]} for item_id, item in selected.items()]
        assets = _selected_attachment_textures(ids, selected)
        status["built"] = local.is_file() and attachment_archive_matches(local, assets, verify_members=verify_members)[0]
        if not status["built"]:
            status["action"] = "build"
        elif not status["installed"] or sha256_file(str(local)) != sha256_file(str(installed)):
            status["action"] = "sync"
    except (OSError, ValueError, zipfile.BadZipFile) as err:
        status["error"] = str(err)
    return status


def sync_attachment_package(source: str | Path, mods_dir: str, cancel_event=None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise BuildCancelled()
    target = Path(mods_dir) / ATTACHMENT_WOTMOD
    if target.is_file() and not is_attachment_archive(target):
        raise ValueError(f"An unowned package uses the name {ATTACHMENT_WOTMOD}")
    if not is_attachment_archive(source):
        raise ValueError(f"Attachment archive is missing or unrecognized: {source}")
    if Path(source).resolve() != target.resolve():
        _atomic_copy(str(source), str(target), cancel_event=cancel_event)


@dataclass(frozen=True)
class SyncArchiveFacts:
    client_info: Dict[str, Any]
    matching_copies: Dict[str, bool]
    core_matches: bool
    tank_matches: Dict[str, bool]
    active_specs: Dict[str, Dict[str, Any]]
    camos_error: str
    camos_match: bool


def plan_sync(
    game_dir: str,
    out_dir: str,
    config: Dict[str, Any],
    native_status: Optional[Dict[str, Any]] = None,
    *,
    map_statuses: Optional[Dict[str, Dict[str, Any]]] = None,
    attachments_status: Optional[dict] = None,
    archive_facts: Optional[SyncArchiveFacts] = None,
) -> Dict[str, Any]:
    client_info = detect_client_paths(game_dir) if archive_facts is None else archive_facts.client_info
    mods_dir = client_info.get("mods_dir", "")
    if not client_info.get("valid") or not mods_dir:
        return {
            "valid": False,
            "total_actions": 0,
            "summary": [],
            "core_build": False,
            "core_sync": False,
            "tanks_build": [],
            "tanks_sync": [],
            "tanks_remove": [],
            "camos_build": False,
            "camos_sync": False,
            "camos_remove": False,
            "camos_error": "",
            "attachments_action": "",
            "attachments_error": "",
            "maps_build": [],
            "maps_deploy": False,
            "native_apply": False,
            "native_blocked_reason": "",
            "superseded_remove": [],
        }

    same_dir = os.path.abspath(out_dir) == os.path.abspath(mods_dir)

    def _needs_copy(name: str) -> bool:
        if same_dir:
            return False
        if archive_facts is not None and name in archive_facts.matching_copies:
            return not archive_facts.matching_copies[name]
        repo_file = os.path.join(out_dir, name)
        client_file = os.path.join(mods_dir, name)
        if not os.path.isfile(repo_file) or not os.path.isfile(client_file):
            return True
        return sha256_file(repo_file) != sha256_file(client_file)

    repo_core = os.path.join(out_dir, CORE_WOTMOD)
    core_matches = (os.path.isfile(repo_core) and core_archive_matches(repo_core, game_dir, config)
                    if archive_facts is None else archive_facts.core_matches)
    core_build = not core_matches
    core_sync = (not core_build) and _needs_copy(CORE_WOTMOD)

    active_specs = resolve_albedo_tank_specs(config, game_dir) if archive_facts is None else archive_facts.active_specs
    tank_badge_map = {t.get("key"): bool(t.get("mark_badges", False)) for t in config.get("tanks", []) if t.get("key")}
    tanks_build: List[str] = []
    tanks_sync: List[str] = []
    for t_key, spec in active_specs.items():
        w_name = spec["wotmod"]
        w_path = os.path.join(out_dir, w_name)
        if archive_facts is not None and t_key in archive_facts.tank_matches:
            matches = archive_facts.tank_matches[t_key]
        else:
            matches = tank_archive_matches(w_path, spec, tank_badge_map.get(t_key, False), game_dir, config)
        if not matches:
            tanks_build.append(t_key)
        elif _needs_copy(w_name):
            tanks_sync.append(t_key)

    camo_paths = selected_camo_paths(config) if config.get("include_camos", True) else set()
    include_camos = bool(camo_paths)
    camos_match, camos_error = False, ""
    if include_camos:
        if archive_facts is None:
            try:
                camo_specs = resolve_camo_specs(game_dir, camo_paths, effective_camo_scale(config))
                c_path = os.path.join(out_dir, CAMOS_WOTMOD)
                want_badges = bool(config.get("camo_mark_badges", False))
                badges_ok = archive_badges_current(c_path) if want_badges else not archive_has_mip_badges(c_path)
                camos_match = camo_archive_matches(c_path, camo_specs) and badges_ok
            except ValueError as err:
                camos_error = str(err)
        else:
            camos_error, camos_match = archive_facts.camos_error, archive_facts.camos_match
    camos_build = include_camos and not camos_error and not camos_match
    camos_sync = include_camos and not camos_error and camos_match and _needs_copy(CAMOS_WOTMOD)
    camos_remove = not include_camos and os.path.isfile(os.path.join(mods_dir, CAMOS_WOTMOD))
    attachments = attachments_status if attachments_status is not None else attachment_package_status(
        game_dir, out_dir, mods_dir, config,
    )

    enabled_names = {CORE_WOTMOD} | {spec["wotmod"] for spec in active_specs.values()}
    if include_camos:
        enabled_names.add(CAMOS_WOTMOD)

    disabled_in_mods = {
        entry["wotmod"]
        for entry in config.get("tanks", [])
        if not entry.get("enabled", True) and entry.get("wotmod")
    } - enabled_names
    tanks_remove = sorted(
        {name for name in disabled_in_mods if os.path.isfile(os.path.join(mods_dir, name))}
        | set(_orphan_tank_archives(mods_dir, enabled_names))
    )
    superseded_remove = [
        name for name in sorted(SUPERSEDED_WOTMODS)
        if os.path.isfile(os.path.join(mods_dir, name)) or os.path.isfile(os.path.join(out_dir, name))
    ]

    configured_maps = get_configured_maps(config)
    if map_statuses is None:
        map_statuses = map_package_statuses(game_dir, out_dir, configured_maps)
    maps_build: List[str] = []
    maps_deploy = False
    for map_cfg in configured_maps:
        want = bool(map_cfg.get("enabled", True) and map_cfg.get("textures"))
        pkg_st = map_statuses[map_cfg["key"]]
        if want:
            if not pkg_st["built"] or pkg_st["rebuild"]:
                maps_build.append(map_cfg["key"])
                maps_deploy = True
            elif not pkg_st.get("installed") or not pkg_st.get("ok") or pkg_st.get("local_differs"):
                maps_deploy = True
        elif pkg_st.get("installed") or pkg_st.get("desired"):
            maps_deploy = True

    if not maps_deploy:
        try:
            _, _, game_entry = _maps_game_entry(game_dir, out_dir)
            configured_keys = {m["key"] for m in configured_maps}
            maps_map = game_entry.get("maps", {})
            if any(
                k not in configured_keys and isinstance(v, dict) and v.get("desired")
                for k, v in maps_map.items()
            ):
                maps_deploy = True
            else:
                known_wotmods = {str(v.get("wotmod", "")) for v in maps_map.values() if isinstance(v, dict) and v.get("wotmod")}
                if _legacy_map_archives_in_mods(mods_dir, known_wotmods):
                    maps_deploy = True
        except RuntimeError:
            pass

    native_apply = False
    native_blocked_reason = ""
    if native_status and native_status.get("needs_apply"):
        if native_status.get("version_match") and not native_status.get("blocked_reason"):
            native_apply = True
        else:
            native_blocked_reason = str(native_status.get("blocked_reason") or "Client version mismatch")

    summary: List[str] = []
    if superseded_remove or tanks_remove or camos_remove:
        cleanup_parts = []
        if tanks_remove:
            cleanup_parts.append(f"{len(tanks_remove)} tank mod(s)")
        if camos_remove:
            cleanup_parts.append("camos")
        if superseded_remove:
            cleanup_parts.append(f"{len(superseded_remove)} legacy mod(s)")
        summary.append(f"Clean up {', '.join(cleanup_parts)}")
    if core_build:
        summary.append(f"Build & sync {CORE_WOTMOD}")
    elif core_sync:
        summary.append(f"Sync {CORE_WOTMOD}")
    for t_key in tanks_build:
        label = active_specs[t_key].get("display_name") or t_key
        summary.append(f"Build & sync {label}")
    for t_key in tanks_sync:
        label = active_specs[t_key].get("display_name") or t_key
        summary.append(f"Sync {label}")
    if camos_build:
        summary.append(f"Build & sync {CAMOS_WOTMOD}")
    elif camos_sync:
        summary.append(f"Sync {CAMOS_WOTMOD}")
    if attachments["action"]:
        label = {"build": "Build & sync", "sync": "Sync", "remove": "Remove"}[attachments["action"]]
        summary.append(f"{label} 3D Attachments")
    map_by_key = {m["key"]: m for m in configured_maps}
    for m_key in maps_build:
        summary.append(f"Build {map_by_key[m_key]['name']} textures")
    if maps_deploy:
        summary.append(f"Update {MAPS_WOTMOD}")
    if native_apply:
        summary.append("Apply Native EXE & D3D11 Proxy")

    return {
        "valid": True,
        "total_actions": len(summary),
        "summary": summary,
        "core_build": core_build,
        "core_sync": core_sync,
        "tanks_build": tanks_build,
        "tanks_sync": tanks_sync,
        "tanks_remove": tanks_remove,
        "camos_build": camos_build,
        "camos_sync": camos_sync,
        "camos_remove": camos_remove,
        "camos_error": camos_error,
        "attachments_action": attachments["action"],
        "attachments_error": attachments["error"],
        "maps_build": maps_build,
        "maps_deploy": maps_deploy,
        "native_apply": native_apply,
        "native_blocked_reason": native_blocked_reason,
        "superseded_remove": superseded_remove,
    }


def _client_version_stamp(game_dir: str) -> tuple:
    stamps = []
    for relative in ("paths.xml", "version.xml"):
        try:
            st = os.stat(os.path.join(game_dir, relative))
            stamps.append((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns))
        except FileNotFoundError:
            stamps.append(None)
    return tuple(stamps)


@dataclass(frozen=True)
class ClientDeploymentTarget:
    game_dir: str
    mods_dir: str
    stamp: tuple

    @classmethod
    def capture(cls, game_dir: str):
        resolved = os.path.realpath(game_dir) if game_dir else ""
        info = detect_client_paths(resolved)
        return cls(resolved, info.get("mods_dir", ""), _client_version_stamp(resolved))

    def require_current(self, *, game_closed: bool = False) -> None:
        if self.stamp != _client_version_stamp(self.game_dir):
            raise RuntimeError("The game client changed since this job was accepted. Run the action again.")
        if game_closed:
            import shadow_patcher_gui as spg

            spg.ensure_game_closed()


def apply_native_profile(game_dir: str, config: Dict[str, Any], out_dir: str = DEFAULT_OUT_DIR) -> List[str]:
    """Apply native settings while retaining the installed Unified core."""
    import shadow_patcher_gui as spg

    shadows = normalize_shadows(config.get("shadows"))
    client_info = detect_client_paths(game_dir)
    if not client_info.get("valid") or not client_info.get("mods_dir"):
        raise RuntimeError(f"Invalid World of Tanks client directory: {game_dir}")
    if not _any_native_enabled(shadows):
        dll = Path(game_dir) / spg.DLL_REL_PATH
        exe = Path(game_dir) / spg.EXE_REL_PATH
        known_patch = exe.is_file() and spg.inspect_exe_binary(exe).state in (
            "PATCHED", "SHADOWS_ONLY", "CASTER_ONLY", "VISUALS_ONLY")
        if not known_patch and not (dll.is_file() and spg.proxy_artifact_status(dll)[1]):
            return []
    installed = Path(client_info["mods_dir"]) / CORE_WOTMOD
    local = Path(out_dir) / CORE_WOTMOD
    excluded = None
    if installed.is_file() and local.is_file() and installed.resolve() != local.resolve():
        digest = sha256_file(str(local))
        if sha256_file(str(installed)) == digest:
            excluded = (installed, digest)
    settings = spg.ProxySettings(
        use_wotmod=False, use_water_mod=False, use_visual_mod=False,
        optimize_engine_config=False, streaming_mode="stock", frame_pacing=False,
        universal_shadow_patch=bool(shadows.get("exe_shadow_patch", False)),
        extend_shadow_detail=bool(shadows.get("extend_shadow_detail", False)),
        volumetric_godrays=bool(shadows.get("volumetric_godrays", False)),
        asm_static_shadows=bool(shadows.get("asm_static_shadows", False)),
        universal_atlas=bool(shadows.get("universal_atlas", False)),
        atlas_scale=int(shadows.get("atlas_scale", 3)),
        max_frame_latency=int(shadows.get("max_frame_latency", 1)),
        p_cores_only=bool(shadows.get("p_cores_only", False)),
    )
    return spg.apply_profile(Path(game_dir), str(shadows.get("profile", "universal")), settings,
                             excluded_conflict=excluded)


def apply_unified(
    game_dir: str,
    config: Dict[str, Any],
    out_dir: str = DEFAULT_OUT_DIR,
    build_missing_textures: bool = True,
    apply_native: bool = False,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Build unified core, sync enabled 4K wotmods, clean superseded/disabled mods, and optionally apply native EXE/proxy."""
    client_info = detect_client_paths(game_dir)
    if not client_info.get("valid") or not client_info.get("mods_dir"):
        raise RuntimeError(f"Invalid World of Tanks client directory: {game_dir}")

    deployment = ClientDeploymentTarget.capture(game_dir)
    deployment.require_current(game_closed=True)

    camo_paths = selected_camo_paths(config) if config.get("include_camos", True) else set()
    camo_specs = resolve_camo_specs(game_dir, camo_paths, effective_camo_scale(config))
    include_camos = bool(camo_specs)
    mods_dir = client_info["mods_dir"]
    version = client_info["version"]
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(mods_dir, exist_ok=True)
    sweep_stale_sync_temps(mods_dir)
    sweep_stale_sync_temps(out_dir)

    def sync_to_mods(name: str, path: str) -> None:
        if os.path.isfile(path) and os.path.abspath(out_dir) != os.path.abspath(mods_dir):
            deployment.require_current(game_closed=True)
            _atomic_copy(path, os.path.join(mods_dir, name))
            synced.append(name)
            print(f"[SYNC] Synced {name} -> {os.path.join(mods_dir, name)}")

    plan = plan_sync(game_dir, out_dir, config)
    if plan["attachments_error"]:
        raise ValueError(plan["attachments_error"])
    active_specs = resolve_albedo_tank_specs(config, game_dir)

    built: List[str] = []
    synced: List[str] = []
    core_path = os.path.join(out_dir, CORE_WOTMOD)
    if plan["core_build"]:
        core_res = build_unified_core_wotmod(game_dir, config, out_dir=out_dir, progress_cb=progress_cb,
                                               cancel_event=cancel_event)
        built.append(CORE_WOTMOD)
    else:
        core_res = {
            "wotmod": CORE_WOTMOD,
            "path": core_path,
            "size": os.path.getsize(core_path) if os.path.isfile(core_path) else 0,
            "skipped": True,
        }

    if plan["core_build"] or plan["core_sync"]:
        sync_to_mods(CORE_WOTMOD, core_path)

    if cancel_event is not None and cancel_event.is_set():
        raise BuildCancelled()
    deployment.require_current(game_closed=True)
    removed = cleanup_sync_packages(mods_dir, out_dir, plan)

    # Build missing enabled tank/camo wotmods (NEVER --rebuild-cache) and sync
    am_model = config.get("am_model", DEFAULT_AM_MODEL)
    anm_model = config.get("anm_model", DEFAULT_ANM_MODEL)
    gpu_id = int(config.get("gpu_id", 0))
    e_cores_only = bool(config.get("e_cores_only", True))
    use_npu = bool(config.get("use_npu", True))
    compute_mode = str(config.get("compute_mode", "auto"))

    tank_badge_map = {t.get("key"): bool(t.get("mark_badges", False)) for t in config.get("tanks", []) if t.get("key")}
    for t_key in plan["tanks_build"]:
        spec = active_specs[t_key]
        w_name = spec["wotmod"]
        w_path = os.path.join(out_dir, w_name)
        if build_missing_textures:
            print(f"[SYNC] Building {w_name} (AM+ANM)...")
            build_texture_wotmod(
                tank_key=t_key,
                game_dir=game_dir,
                out_dir=out_dir,
                use_ai=True,
                mark_badges=tank_badge_map.get(t_key, False),
                rebuild_cache=False,
                am_model=am_model,
                anm_model=anm_model,
                gpu_id=gpu_id,
                tank_spec=spec,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
                e_cores_only=e_cores_only,
                use_npu=use_npu,
                compute_mode=compute_mode,
            )
            built.append(w_name)
        sync_to_mods(w_name, w_path)

    for t_key in plan["tanks_sync"]:
        spec = active_specs[t_key]
        w_name = spec["wotmod"]
        w_path = os.path.join(out_dir, w_name)
        sync_to_mods(w_name, w_path)

    if include_camos:
        c_path = os.path.join(out_dir, CAMOS_WOTMOD)
        want_camo_badges = bool(config.get("camo_mark_badges", False))
        if plan["camos_build"] and build_missing_textures:
            print(f"[SYNC] Building {CAMOS_WOTMOD} for the selected textures...")
            build_camos_wotmod(
                game_dir=game_dir,
                out_dir=out_dir,
                use_ai=True,
                rebuild_cache=False,
                am_model=am_model,
                gpu_id=gpu_id,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
                e_cores_only=e_cores_only,
                use_npu=use_npu,
                compute_mode=compute_mode,
                camo_specs=camo_specs,
                mark_badges=want_camo_badges,
            )
            built.append(CAMOS_WOTMOD)
        if plan["camos_build"] or plan["camos_sync"]:
            sync_to_mods(CAMOS_WOTMOD, c_path)

    if plan["attachments_action"] in ("build", "sync"):
        attachment_path = Path(out_dir) / ATTACHMENT_WOTMOD
        if plan["attachments_action"] == "build" and build_missing_textures:
            assets = resolve_selected_attachment_textures(game_dir, selected_attachment_ids(config))
            attachment_path = build_attachment_wotmod(
                game_dir, out_dir, assets, compute_mode=effective_compute_mode(compute_mode, use_npu),
                e_cores_only=e_cores_only, progress_cb=progress_cb, cancel_event=cancel_event,
            )
            built.append(ATTACHMENT_WOTMOD)
        if plan["attachments_action"] == "sync" or ATTACHMENT_WOTMOD in built:
            deployment.require_current(game_closed=True)
            sync_attachment_package(attachment_path, mods_dir, cancel_event)
            synced.append(ATTACHMENT_WOTMOD)

    maps_built = False
    if build_missing_textures and plan["maps_build"]:
        map_compute_mode = effective_compute_mode(compute_mode, use_npu)
        for m_key in plan["maps_build"]:
            map_cfg = find_map_config(config, m_key)
            if not map_cfg:
                continue
            catalog = scan_map_albedo(game_dir, map_cfg["map_id"])
            map_specs = []
            expanded = expand_map_atlas_selection(catalog, set(map_cfg.get("textures", [])), map_cfg["map_id"])
            for entry in sorted(expanded):
                record = catalog.get(entry)
                if record is None:
                    raise ValueError(f"{map_cfg['name']} texture unavailable for building: {entry}")
                blocker = map_albedo_blocker(record, map_cfg["map_id"])
                if blocker:
                    raise ValueError(f"{entry}: {blocker}")
                map_scaled_dimensions(entry, record["width"], record["height"],
                                      map_asset_scale(entry, map_cfg["scale"], map_cfg["normal_scale"]),
                                      atlases=record.get("atlases"))
                map_specs.append(record)
            if map_specs:
                build_map_selection(
                    game_dir,
                    map_cfg,
                    map_specs,
                    map_cfg["scale"],
                    progress_cb,
                    cancel_event,
                    output_path=Path(out_dir) / map_cfg["wotmod"],
                    mark_badges=bool(map_cfg.get("mark_badges", False)),
                    compute_mode=map_compute_mode,
                    e_cores_only=e_cores_only,
                    model=am_model,
                )
                built.append(map_cfg["wotmod"])
                maps_built = True

    if plan["maps_deploy"] or maps_built:
        deployment.require_current(game_closed=True)
        maps = deploy_configured_maps(game_dir, out_dir, config)
    else:
        maps = map_package_statuses(game_dir, out_dir, get_configured_maps(config))
    for _name, status in maps.items():
        if not status["ok"]:
            print(f"[WARN] {status['name']}: {status['detail']}", flush=True)
        elif status["installed"]:
            print(f"[SYNC] {status['detail']}", flush=True)

    # Native EXE/proxy changes go last so a failure above never leaves them applied
    # without the packages they accompany.
    native_logs: List[str] = []
    if apply_native:
        if cancel_event is not None and cancel_event.is_set():
            raise BuildCancelled()
        deployment.require_current(game_closed=True)
        native_logs = apply_native_profile(game_dir, config, out_dir)
        for line in native_logs:
            print(f"[NATIVE] {line}")

    return {
        "ok": True,
        "maps": maps,
        "version": version,
        "mods_dir": mods_dir,
        "core": core_res,
        "built": built,
        "synced": synced,
        "removed": removed,
        "native_logs": native_logs,
    }


_OWNED_META_ID_PREFIXES = ("local.tank4k.", "local.wotgim.", "local.wotunified.")
_VERSION_DIR_CHARS = set("0123456789.")


def _owned_meta_id(path: str) -> Optional[bool]:
    """True/False if meta.xml has an id that is/is not ours; None when there is no meta.xml id."""
    meta = _wotmod_metadata(path)
    if meta is None:
        return False  # unreadable archive: not provably ours
    match = re.search(r"<id>\s*([^<]*?)\s*</id>", meta[0])
    if not match:
        return None
    return match.group(1).startswith(_OWNED_META_ID_PREFIXES)


def _known_owned_names(config: Dict[str, Any]) -> set[str]:
    names = {CORE_WOTMOD, CAMOS_WOTMOD, ATTACHMENT_WOTMOD, MAPS_WOTMOD, "maps_albedo.wotmod", *SUPERSEDED_WOTMODS}
    for legacy in LEGACY_MAP_WOTMODS.values():
        names.update(legacy)
    for entry in config.get("tanks", []) or []:
        if not isinstance(entry, dict):
            continue
        if entry.get("wotmod"):
            names.add(str(entry["wotmod"]))
        if entry.get("key"):
            names.add(tank_wotmod_name(entry["key"]))
            names.add(f"{entry['key']}_4k.wotmod")
    try:
        for spec in get_configured_maps(config):
            if spec.get("wotmod"):
                names.add(str(spec["wotmod"]))
            if spec.get("key"):
                names.add(map_wotmod_name(spec["key"]))
                names.add(f"{spec['key']}_albedo.wotmod")
    except Exception:
        pass
    return {n.lower() for n in names}


def stale_version_packages(game_dir: str, config: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """List WOT G.I.M-owned .wotmod files left in sibling version folders of mods/ (not the current one).

    Returns [{"version", "dir", "files": [names], "other_files": [names]}] sorted by version.
    A file is owned when its name is known (core, configured tanks, camos, maps, superseded)
    or it carries our tank meta id, and, when it has a meta.xml id, that id is ours.
    """
    info = detect_client_paths(game_dir)
    mods_dir = info.get("mods_dir") or ""
    if not info.get("valid") or not mods_dir:
        return []
    current = os.path.normcase(os.path.abspath(mods_dir))
    root = os.path.dirname(current)
    if os.path.basename(root).lower() != "mods" or not os.path.isdir(root):
        return []
    known = _known_owned_names(config or {})
    result: List[Dict[str, Any]] = []
    for entry in sorted(os.scandir(root), key=lambda e: e.name):
        if not entry.is_dir(follow_symlinks=False) or os.path.normcase(os.path.abspath(entry.path)) == current:
            continue
        if not entry.name or not set(entry.name) <= _VERSION_DIR_CHARS:
            continue
        owned: List[str] = []
        other: List[str] = []
        for child in sorted(os.scandir(entry.path), key=lambda e: e.name):
            if not child.is_file(follow_symlinks=False):
                other.append(child.name)
                continue
            low = child.name.lower()
            if not low.endswith(".wotmod"):
                other.append(child.name)
                continue
            meta_ok = _owned_meta_id(child.path)
            if ((low in known or _is_maps_part_filename(low) or _is_legacy_maps_part_filename(low)) and meta_ok is not False) or meta_ok is True and (_is_wotgim_tank_archive(child.path) or is_wotgim_map_archive(child.path)):
                owned.append(child.name)
            else:
                other.append(child.name)
        if owned:
            result.append({"version": entry.name, "dir": entry.path, "files": owned, "other_files": other})
    return result


def clean_stale_version_packages(game_dir: str, config: Optional[Dict[str, Any]] = None,
                                 dry_run: bool = True) -> Dict[str, Any]:
    """Remove owned packages from old version folders; drop a folder only if it ends up empty.

    A folder that still holds anything else (including readme.txt) is kept.
    """
    removed: List[str] = []
    removed_dirs: List[str] = []
    errors: List[str] = []
    groups = stale_version_packages(game_dir, config)
    if not dry_run and groups:
        import shadow_patcher_gui as spg

        spg.ensure_game_closed()
    for group in groups:
        for name in group["files"]:
            path = os.path.join(group["dir"], name)
            if dry_run:
                removed.append(path)
                continue
            try:
                os.remove(path)
                removed.append(path)
            except OSError as err:
                errors.append(f"Could not remove {path}: {err}")
        if not dry_run and not group["other_files"]:
            try:
                os.rmdir(group["dir"])  # only succeeds when empty
                removed_dirs.append(group["dir"])
            except OSError:
                pass
    return {"dry_run": dry_run, "groups": groups, "removed": removed, "removed_dirs": removed_dirs, "errors": errors}


def _proxy_ini_is_generated(spg: Any, ini_path: Path) -> bool:
    """True when the ini only holds our proxy's [ShadowProxy] keys.

    Comments, key order and values are ignored: inis written by older proxy templates
    differ in comments and key placement but are still ours. A foreign section or key
    means someone else's file, which is preserved.
    """
    def _structure(text: str) -> tuple[set[str], set[str]]:
        sections, keys = set(), set()
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith((";", "#")):
                continue
            if stripped.startswith("[") and stripped.endswith("]"):
                sections.add(stripped[1:-1].strip().lower())
            elif "=" in stripped:
                keys.add(stripped.split("=", 1)[0].strip().lower())
            else:
                keys.add(stripped.lower())  # unparseable line: never one of ours
        return sections, keys

    try:
        with tempfile.TemporaryDirectory(prefix="wotgim-ini-") as tmp:
            reference = Path(tmp) / "eu_shadow_proxy.ini"
            spg.save_ini(reference, spg.ProxySettings())
            _, known_keys = _structure(reference.read_text(encoding="utf-8"))
        sections, keys = _structure(ini_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    return sections == {"shadowproxy"} and bool(keys) and keys <= known_keys


def _restore_stock_native_files(spg: Any, client_path: Path, native_logs: List[str], errors: List[str]) -> None:
    """Return WorldOfTanks.exe to verified stock bytes and remove our own proxy files.

    The EXE is restored on a staged copy and only swapped in once it hashes to stock.
    Proxy files are removed only when they are verifiably ours.
    """
    exe_path = client_path / "win64" / "WorldOfTanks.exe"
    dll_path = client_path / "win64" / "d3d11.dll"
    ini_path = client_path / "win64" / "eu_shadow_proxy.ini"
    try:
        if (exe_path.is_file() and spg._file_sha256(exe_path) != spg.STOCK_EXE_SHA256
                and spg.inspect_exe_binary(exe_path).state != "STOCK"):
            original_sha256 = spg._file_sha256(exe_path)
            fd, staged_name = tempfile.mkstemp(prefix=".stock-exe-", suffix=".tmp", dir=exe_path.parent)
            os.close(fd)
            staged = Path(staged_name)
            try:
                shutil.copyfile(exe_path, staged)
                message = spg.restore_stock_exe(staged)
                if spg._file_sha256(staged) != spg.STOCK_EXE_SHA256:
                    raise RuntimeError("The staged executable does not match the verified stock hash")
                spg.ensure_game_closed()
                if spg._file_sha256(exe_path) != original_sha256:
                    raise RuntimeError("WorldOfTanks.exe changed while preparing stock restore")
                staged.replace(exe_path)
                native_logs.append(message)
            finally:
                staged.unlink(missing_ok=True)
        if dll_path.is_file():
            if spg.proxy_artifact_status(dll_path)[1]:
                spg.ensure_game_closed()
                dll_path.unlink()
                native_logs.append(f"Removed {dll_path.relative_to(client_path)}")
            else:
                errors.append(f"Preserved unowned native file: {dll_path}")
        if ini_path.is_file():
            if _proxy_ini_is_generated(spg, ini_path):
                spg.ensure_game_closed()
                ini_path.unlink()
                native_logs.append(f"Removed {ini_path.relative_to(client_path)}")
            else:
                errors.append(f"Preserved unowned native file: {ini_path}")
    except Exception as err:
        errors.append(f"Native restore: {err}")


def restore_stock(game_dir: str, config: Dict[str, Any], out_dir: str = DEFAULT_OUT_DIR) -> Dict[str, Any]:
    """Restore known-owned files and report any preserved or failed changes."""
    import shadow_patcher_gui as spg

    client_info = detect_client_paths(game_dir)
    if not client_info.get("valid") or not client_info.get("mods_dir"):
        return {"ok": False, "removed_mods": [], "native_logs": [], "errors": [f"Invalid World of Tanks client directory: {game_dir}"]}
    try:
        if spg.is_wot_running():
            raise RuntimeError("World of Tanks is running. Close the game before restoring stock.")
    except Exception as err:
        return {"ok": False, "removed_mods": [], "native_logs": [], "errors": [str(err)]}

    mods_dir = client_info["mods_dir"]
    managed = {CORE_WOTMOD, CAMOS_WOTMOD, *SUPERSEDED_WOTMODS, *_orphan_tank_archives(mods_dir, set())}
    if is_attachment_archive(Path(mods_dir) / ATTACHMENT_WOTMOD):
        managed.add(ATTACHMENT_WOTMOD)
    for legacy_names in LEGACY_MAP_WOTMODS.values():
        managed.update(legacy_names)
    for entry in config.get("tanks", []):
        if entry.get("wotmod"):
            managed.add(entry["wotmod"])
        if entry.get("key"):
            managed.add(tank_wotmod_name(entry["key"]))
            managed.add(f"{entry['key']}_4k.wotmod")
    removed_mods, native_logs, errors = [], [], []
    for name in sorted(managed):
        if os.path.basename(name) != name or not name.lower().endswith(".wotmod"):
            errors.append(f"Invalid mod filename: {name}")
            continue
        # Ownership evidence: a byte-identical local output, or our tank archive meta id
        # (the same rule sync cleanup uses for orphan tank archives).
        installed = Path(mods_dir) / name
        local = Path(out_dir) / name
        if not installed.is_file():
            continue
        try:
            if (name == ATTACHMENT_WOTMOD and is_attachment_archive(installed)) or _is_wotgim_tank_archive(str(installed)):
                installed.unlink()
                removed_mods.append(name)
                continue
            if installed.resolve() == local.resolve() or not local.is_file() or sha256_file(str(installed)) != sha256_file(str(local)):
                errors.append(f"Preserved unowned or modified package: {installed}")
                continue
            installed.unlink()
            removed_mods.append(name)
        except OSError as err:
            errors.append(f"Could not remove {installed}: {err}")
    try:
        _recover_map_transaction(game_dir, out_dir)
        state, _, map_entry = _maps_game_entry(game_dir, out_dir)
        for spec in get_configured_maps(config):
            _maps_game_entry(game_dir, out_dir, spec, state=state)
        destination = _maps_destination(game_dir)
        mods_dir = os.path.dirname(destination)
        existed_parts = [p["path"] for p in _recorded_merged_parts(map_entry) if os.path.isfile(p["path"])]
        if os.path.isdir(mods_dir):
            for entry in os.listdir(mods_dir):
                if _is_maps_part_filename(entry) or _is_legacy_maps_part_filename(entry):
                    ep = os.path.join(mods_dir, entry)
                    if ep not in existed_parts:
                        existed_parts.append(ep)
        for key, entry in map_entry.get("maps", {}).items():
            if isinstance(entry, dict):
                map_entry["maps"][key] = {**entry, "desired": False}
        if existed_parts or map_entry.get("merged_path") or map_entry.get("merged_parts") or map_entry.get("maps"):
            _deploy_merged_maps(game_dir, out_dir, state, map_entry, label="Map Textures")
            for ep in existed_parts:
                if not os.path.exists(ep):
                    removed_mods.append(os.path.basename(ep))
    except (OSError, RuntimeError, ValueError) as err:
        errors.append(f"Map removal: {err}")
    client_path = Path(game_dir)
    try:
        exe_path = client_path / "win64" / "WorldOfTanks.exe"
        prev_zip = client_path / spg.PROFILE_STATE / "previous.zip"
        had_previous = prev_zip.is_file()
        if had_previous:
            native_logs.extend(spg.restore_previous(client_path))
        # The previous profile is not necessarily stock (e.g. a snapshot holding only an
        # older proxy), so always finish with the verified stock EXE and proxy cleanup.
        _restore_stock_native_files(spg, client_path, native_logs, errors)
        if had_previous:
            remaining = []
            if not exe_path.is_file() or spg._file_sha256(exe_path) != spg.STOCK_EXE_SHA256:
                remaining.append("executable is not the verified stock build")
            for path in (spg.DLL_REL_PATH, spg.INI_REL_PATH, spg.MOD_REL_PATH,
                         spg.WATER_MOD_REL_PATH, spg.VISUAL_MOD_REL_PATH,
                         spg.LOOSE_TDL_REL_PATH, spg.LOOSE_TDL_HASH):
                if (client_path / path).exists():
                    remaining.append(f"{path} remains")
            for label, inspect in (("engine configuration", spg.inspect_engine_config),
                                   ("streaming configuration", spg.inspect_streaming_config)):
                if inspect(client_path).get("state") != "STOCK":
                    remaining.append(f"{label} is not verified stock")
            if remaining:
                errors.append("Previous TankPort profile restored, but stock state is not verified: " + "; ".join(remaining))
    except Exception as err:
        errors.append(f"Native restore: {err}")
    return {"ok": not errors, "removed_mods": removed_mods, "native_logs": native_logs, "errors": errors}


_STORAGE_MIGRATE_KEYS = ("cache_dir", "out_dir", "ov_cache_dir")
_MIGRATION_FREE_MARGIN_BYTES = 512 * 1024 * 1024


def _is_link_or_junction(path: str) -> bool:
    if not path:
        return False
    abs_p = os.path.abspath(path)
    return os.path.islink(abs_p) or (
        os.path.exists(abs_p) and os.path.normcase(os.path.realpath(abs_p)) != os.path.normcase(abs_p)
    )


def _nearest_existing_parent(path: str) -> str:
    probe = os.path.abspath(path)
    while probe and not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            return ""
        probe = parent
    return probe


def migrate_storage_folders(
    old_paths: Dict[str, Any],
    new_paths: Dict[str, Any],
    *,
    move_files: bool = True,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Validate and optionally copy files from changed storage folders without deleting sources."""
    if cancel_event is not None and cancel_event.is_set():
        raise BuildCancelled()

    changed: List[tuple[str, str, str]] = []
    new_norms: Dict[str, tuple[str, str]] = {}
    for key in _STORAGE_MIGRATE_KEYS:
        old_raw = str(old_paths.get(key) or "").strip()
        new_raw = str(new_paths.get(key) or "").strip()
        if not new_raw:
            raise ValueError(f"Destination path for {key} cannot be empty")
        new_abs = os.path.abspath(new_raw)
        if os.path.exists(new_abs) and not os.path.isdir(new_abs):
            raise ValueError(f"Destination for {key} is not a directory: {new_abs}")
        new_real_norm = os.path.normcase(os.path.realpath(new_abs))
        for prev_key, (prev_abs, prev_norm) in new_norms.items():
            if new_real_norm == prev_norm or new_real_norm.startswith(prev_norm + os.sep) or prev_norm.startswith(new_real_norm + os.sep):
                raise ValueError(f"Storage folders {prev_key} and {key} cannot overlap or nest ({prev_abs} <-> {new_abs})")
        new_norms[key] = (new_abs, new_real_norm)

        if not old_raw:
            continue
        old_abs = os.path.abspath(old_raw)
        old_real_norm = os.path.normcase(os.path.realpath(old_abs))
        if old_real_norm == new_real_norm:
            continue
        old_abs_norm = os.path.normcase(old_abs)
        new_abs_norm = os.path.normcase(new_abs)
        if (
            new_real_norm.startswith(old_real_norm + os.sep)
            or old_real_norm.startswith(new_real_norm + os.sep)
            or new_abs_norm.startswith(old_abs_norm + os.sep)
            or old_abs_norm.startswith(new_abs_norm + os.sep)
        ):
            raise ValueError(f"Destination and source cannot be nested for {key}: {old_abs} <-> {new_abs}")
        changed.append((key, old_abs, new_abs))

    changed_keys = [k for k, _, _ in changed]
    if not move_files or not changed:
        return {
            "moved": False,
            "changed_keys": changed_keys,
            "copied_count": 0,
            "skipped_count": 0,
            "copied_bytes": 0,
            "copied_sources": [],
        }

    plan_groups: List[Dict[str, Any]] = []
    copy_queue: List[tuple[Dict[str, Any], str, str, str, int]] = []
    needed_by_mount: Dict[str, tuple[str, int]] = {}
    skipped_count = 0

    for key, old_dir, new_dir in changed:
        group: Dict[str, Any] = {"key": key, "src_root": old_dir, "dst_root": new_dir, "files": []}
        plan_groups.append(group)
        if not os.path.isdir(old_dir):
            continue
        for root, _dirs, filenames in os.walk(old_dir, followlinks=False):
            if cancel_event is not None and cancel_event.is_set():
                raise BuildCancelled()
            for fname in filenames:
                src_file = os.path.join(root, fname)
                if os.path.islink(src_file):
                    continue
                rel = os.path.relpath(src_file, old_dir)
                dst_file = os.path.join(new_dir, rel)
                src_size = os.path.getsize(src_file)
                if os.path.isfile(dst_file) and not os.path.islink(dst_file) and os.path.getsize(dst_file) == src_size:
                    skipped_count += 1
                    group["files"].append((src_file, dst_file, src_size))
                    continue
                copy_queue.append((group, rel, src_file, dst_file, src_size))
                probe = _nearest_existing_parent(new_dir)
                if probe:
                    drive = os.path.splitdrive(probe)[0]
                    mount_key = os.path.normcase(drive) if drive else os.path.normcase(probe)
                    prev_probe, prev_need = needed_by_mount.get(mount_key, (probe, 0))
                    needed_by_mount[mount_key] = (prev_probe, prev_need + src_size)

    for _mount_key, (probe, needed) in needed_by_mount.items():
        if needed <= 0:
            continue
        free_bytes = shutil.disk_usage(probe).free
        required = needed + _MIGRATION_FREE_MARGIN_BYTES
        if free_bytes < required:
            raise RuntimeError(
                f"Insufficient free space at {probe}: need {required} bytes "
                f"(including 512 MiB buffer), only {free_bytes} bytes available"
            )

    total_files = len(copy_queue)
    copied_count = 0
    copied_bytes = 0
    _emit(progress_cb, "migrate", 0, max(1, total_files), "Preparing storage migration")

    for idx, (group, rel, src_file, dst_file, src_size) in enumerate(copy_queue, 1):
        if cancel_event is not None and cancel_event.is_set():
            raise BuildCancelled()
        dst_parent = os.path.dirname(dst_file)
        os.makedirs(dst_parent, exist_ok=True)
        fd, tmp_dst = tempfile.mkstemp(prefix=".mig_", suffix=".tmp", dir=dst_parent)
        os.close(fd)
        try:
            shutil.copy2(src_file, tmp_dst)
            if cancel_event is not None and cancel_event.is_set():
                raise BuildCancelled()
            os.replace(tmp_dst, dst_file)
        finally:
            if os.path.exists(tmp_dst):
                try:
                    os.unlink(tmp_dst)
                except OSError:
                    pass
        if not os.path.isfile(dst_file) or os.path.getsize(dst_file) != src_size:
            raise RuntimeError(f"Copied file verification failed for {dst_file}")
        group["files"].append((src_file, dst_file, src_size))
        copied_count += 1
        copied_bytes += src_size
        _emit(progress_cb, "migrate", idx, total_files, f"Copied {rel}")

    if total_files == 0:
        _emit(progress_cb, "migrate", 1, 1, "No files needed copying")

    copied_sources = [g for g in plan_groups if g["files"]]
    return {
        "moved": True,
        "changed_keys": changed_keys,
        "copied_count": copied_count,
        "skipped_count": skipped_count,
        "copied_bytes": copied_bytes,
        "copied_sources": copied_sources,
    }


def finalize_storage_migration_cleanup(copied_sources: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Delete verified source files after migration, skipping symlink/junction source roots."""
    removed_count = 0
    removed_bytes = 0
    skipped_junctions: List[str] = []
    errors: List[str] = []

    for group in copied_sources or ():
        src_root = str(group.get("src_root") or "")
        if not src_root:
            continue
        if _is_link_or_junction(src_root):
            print(f"[MIGRATE] Skipping cleanup for symlink/junction source root: {src_root}")
            skipped_junctions.append(src_root)
            continue
        for src_file, dst_file, expected_size in group.get("files") or ():
            try:
                if not os.path.isfile(dst_file) or os.path.getsize(dst_file) != expected_size:
                    errors.append(f"Destination verification failed before cleanup: {dst_file}")
                    continue
                if os.path.isfile(src_file) and not os.path.islink(src_file):
                    os.unlink(src_file)
                    removed_count += 1
                    removed_bytes += expected_size
            except OSError as err:
                errors.append(f"Could not remove {src_file}: {err}")

        if os.path.isdir(src_root) and not _is_link_or_junction(src_root):
            for root, _dirs, _files in os.walk(src_root, topdown=False, followlinks=False):
                if os.path.islink(root):
                    continue
                try:
                    if not os.listdir(root):
                        os.rmdir(root)
                except OSError:
                    pass

    return {
        "removed_count": removed_count,
        "removed_bytes": removed_bytes,
        "skipped_junctions": skipped_junctions,
        "errors": errors,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="WOT G.I.M Core Builder & Syncer")
    parser.add_argument("--apply", action="store_true", help="Build core, sync enabled 4K mods, and apply native if enabled")
    parser.add_argument("--core-only", action="store_true", help="Build zzz_wotgim_core.wotmod only")
    parser.add_argument("--patch-sync", action="store_true", help="Build core + missing 4K mods and sync to client")
    parser.add_argument("--stock", action="store_true", help="Remove unified & 4K mods and restore stock EXE/proxy")
    parser.add_argument("--clean-stale-versions", action="store_true",
                        help="List WOT G.I.M packages left in old mods/<version> folders (preview only unless --yes is given)")
    parser.add_argument("--dry-run", action="store_true", help="With --clean-stale-versions: explicitly preview only (the default)")
    parser.add_argument("--yes", action="store_true", help="With --clean-stale-versions: actually remove the listed packages")
    parser.add_argument("--game-dir", default=None, help="Override World of Tanks game directory")
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH, help="Path to config.json")
    args = parser.parse_args()

    cfg = ensure_unified_config(args.config)
    if args.game_dir:
        cfg["game_dir"] = args.game_dir
        save_config(cfg, args.config)
    game_dir = cfg["game_dir"]

    if args.clean_stale_versions:
        # Preview by default; deleting requires --yes (and --dry-run always wins).
        dry = bool(args.dry_run) or not args.yes
        if dry:
            res = clean_stale_version_packages(game_dir, cfg, dry_run=True)
        else:
            with mutation_lock(game_dir, DEFAULT_OUT_DIR):
                res = clean_stale_version_packages(game_dir, cfg, dry_run=False)
        verb = "Would remove" if dry else "Removed"
        if not res["groups"]:
            print("[STALE] No WOT G.I.M packages found in old version folders.")
        for group in res["groups"]:
            print(f"[STALE] {group['dir']}: {len(group['files'])} owned package(s); "
                  f"{'keeps ' + ', '.join(group['other_files']) if group['other_files'] else 'folder would be empty'}")
        for path in res["removed"]:
            print(f"[STALE] {verb} {path}")
        for path in res["removed_dirs"]:
            print(f"[STALE] Removed empty folder {path}")
        for error in res["errors"]:
            print(f"[ERROR] {error}", file=sys.stderr)
        if res["errors"]:
            raise SystemExit(1)
        return
    if args.stock:
        with mutation_lock(game_dir, DEFAULT_OUT_DIR):
            res = restore_stock(game_dir, cfg)
        print(f"[STOCK] Removed: {res['removed_mods']}")
        for error in res["errors"]:
            print(f"[ERROR] {error}", file=sys.stderr)
        if not res["ok"]:
            raise SystemExit(1)
        return
    if args.core_only:
        with mutation_lock(game_dir, DEFAULT_OUT_DIR):
            build_unified_core_wotmod(game_dir, cfg, out_dir=DEFAULT_OUT_DIR)
        return
    if args.apply:
        with mutation_lock(game_dir, DEFAULT_OUT_DIR):
            apply_unified(game_dir, cfg, out_dir=DEFAULT_OUT_DIR, build_missing_textures=True, apply_native=True)
        return
    if args.patch_sync:
        with mutation_lock(game_dir, DEFAULT_OUT_DIR):
            apply_unified(game_dir, cfg, out_dir=DEFAULT_OUT_DIR, build_missing_textures=True, apply_native=False)
        return

    parser.print_help()


if __name__ == "__main__":
    main()
