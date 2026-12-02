#!/usr/bin/env python3
"""
unified_core.py - WOT G.I.M core builder, syncer, and stock restorer.

Combines TankPort shadows/water/terrain/CPU/frame-pacing optimizations with
4K tank texture streaming rules into a single uncompressed zzz_wot_unified_v1_core.wotmod.
"""

import argparse
import hashlib
import json
import tempfile
import os
import shutil
import sys
import threading
import zipfile
from collections import OrderedDict
from dataclasses import dataclass
from functools import cached_property
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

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
    write_wotmod_stored,
)
from wot_discovery import (  # noqa: E402
    DEFAULT_CONFIG_PATH,
    DEFAULT_MAP_SPECS,
    LEGACY_MAP_WOTMODS,
    camo_archive_matches,
    detect_client_paths,
    load_config,
    make_map_spec,
    resolve_camo_specs,
    save_config,
    selected_camo_paths,
    upscale_scale,
)
from map_textures import (  # noqa: E402
    build_map_selection,
    map_albedo_blocker,
    read_map_manifest,
    scaled_dimensions,
    scan_map_albedo,
    validate_map_build,
)
from verify_mod import sha256_file  # noqa: E402
from wot_lock import mutation_lock  # noqa: E402
from build_mod import (  # noqa: E402
    DEFAULT_OUT_DIR,
    build_camos_wotmod,
    build_texture_wotmod,
    resolve_active_tank_specs,
)
from patch_xml_optimizations import (  # noqa: E402
    _patch_terrain2_bytes,
    _patch_texture_detail_levels_bytes,
)

CORE_WOTMOD = "zzz_wot_unified_v1_core.wotmod"
MAPS_ALBEDO_WOTMOD = "maps_albedo.wotmod"
SUPERSEDED_WOTMODS = (
    "zz_eu_dynamic_tank_shadows.wotmod",
    "zz_eu_all_tanks_water_effects.wotmod",
    "zz_eu_visual_optimizations.wotmod",
    "zzz_tank_4k_streaming.wotmod",
    "z_tank_4k_streaming.wotmod",
    "zz_shadows_300m.wotmod",
    "cruiser_iv_8k_textures.wotmod",
    "z_cruiser_iv_8k_streaming.wotmod",
)

DEFAULT_SHADOWS_CONFIG: Dict[str, Any] = {
    "profile": "universal",
    "dynamic_shadows": True,
    "contact_shadows": False,
    "water_effects": True,
    "terrain_visuals": True,
    "cpu_io_tuning": False,
    "frame_pacing": False,
    "singlepass_hiz": False,
    "spatial_audio_low_cpu": False,
    "exe_shadow_patch": False,
    "extend_shadow_detail": False,
    "volumetric_godrays": False,
    "asm_static_shadows": False,
    "universal_atlas": False,
    "atlas_scale": 3,
    "max_frame_latency": 1,
}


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
    """Load config.json and ensure the 'shadows' section exists with all default keys."""
    cfg = load_config(config_path)
    raw_shadows = cfg.get("shadows")
    shadows = dict(DEFAULT_SHADOWS_CONFIG)
    if isinstance(raw_shadows, dict):
        shadows.update(raw_shadows)
    cfg["shadows"] = shadows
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
) -> Dict[str, Any]:
    """Build ONE ZIP_STORED archive zzz_wot_unified_v1_core.wotmod combining shadows, water, terrain, TDL, and streaming."""
    shadows = dict(DEFAULT_SHADOWS_CONFIG)
    if isinstance(config.get("shadows"), dict):
        shadows.update(config["shadows"])

    client_path = Path(game_dir)
    entries: Dict[str, bytes] = {}
    warnings: List[str] = []

    _emit(progress_cb, "core", 0, 5, f"Building {CORE_WOTMOD}")

    # 1. Dynamic / Contact shadow shaders
    if shadows.get("dynamic_shadows", True):
        try:
            import build as shadows_build

            shader_bytes = shadows_build.make_mod(
                client_path,
                include_ss_shadows=bool(shadows.get("contact_shadows", False)),
                reuse_verified=True,
            )
            with zipfile.ZipFile(BytesIO(shader_bytes), "r") as zf_sh:
                for name in zf_sh.namelist():
                    if name.startswith("res/shaders/"):
                        entries[name] = zf_sh.read(name)
        except (ValueError, FileNotFoundError, RuntimeError) as err:
            msg = f"Shadow shaders skipped: {err}"
            warnings.append(msg)
            print(f"[WARN] {msg}")

    _emit(progress_cb, "core", 1, 5, "Water effects & terrain visuals")

    # 2. All-tanks shallow water effects
    if shadows.get("water_effects", True):
        try:
            from patch_water_effects import TRACKSLIP_WOTMOD_MEMBER, verified_water_package

            water_bytes = verified_water_package(client_path)
            with zipfile.ZipFile(BytesIO(water_bytes), "r") as zf_w:
                if TRACKSLIP_WOTMOD_MEMBER in zf_w.namelist():
                    entries[TRACKSLIP_WOTMOD_MEMBER] = zf_w.read(TRACKSLIP_WOTMOD_MEMBER)
        except (ValueError, FileNotFoundError, RuntimeError) as err:
            msg = f"Water effects skipped: {err}"
            warnings.append(msg)
            print(f"[WARN] {msg}")

    # 3. Terrain visuals (terrain2.xml) & base texture_detail_levels.xml from misc.pkg
    misc_pkg = os.path.join(game_dir, "res", "packages", "misc.pkg")
    if not os.path.isfile(misc_pkg):
        raise FileNotFoundError(f"Missing misc.pkg: {misc_pkg}")

    with zipfile.ZipFile(misc_pkg, "r") as zf_misc:
        if shadows.get("terrain_visuals", True):
            raw_terrain2 = zf_misc.read("system/data/terrain2.xml")
            patched_terrain2, _ = _patch_terrain2_bytes(raw_terrain2)
            entries["res/system/data/terrain2.xml"] = patched_terrain2
        if shadows.get("singlepass_hiz", False) and "system/data/hierarchical_depth_settings.xml" in zf_misc.namelist():
            hiz_node = decode_packed_xml(zf_misc.read("system/data/hierarchical_depth_settings.xml"))
            hiz_node.set_value("useOldHiZ", False, TYPE_BOOL)
            entries["res/system/data/hierarchical_depth_settings.xml"] = encode_packed_xml(hiz_node)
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

    for dir_name in ("content", "maps"):
        target_dir = next((c for c in tdl_node.children if c.name == "directory" and bw_path_matches(c, dir_name)), None)
        if target_dir is None:
            continue
        for rule in target_dir.children:
            if rule.name == "rule" and rule.find_value("pattern") == ".*":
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

    e_node.set_value("renderer/StreamedTexturePrecache/Mode", "OFF", TYPE_STRING)
    e_node.set_value("renderer/maxDetailDistance", 150, TYPE_INT)

    if cpu_io_tuning:
        e_node.set_value("renderer/globalIBSize", 2097152, TYPE_INT)
        e_node.set_value("renderer/globalVBSize", 67108864, TYPE_INT)
        e_node.set_value("enableBalanceCPU", False, TYPE_BOOL)
        e_node.set_value("gameface/taskSystem/maxThreads", 2, TYPE_INT)
        e_node.set_value("gameface/taskSystem/minThreads", 1, TYPE_INT)
        e_node.set_value("gameface/taskSystem/cpuCoresThreshold", 5, TYPE_INT)
        e_node.set_value("logging/file/maxSizeKB", 2048, TYPE_INT)
        e_node.set_value("logging/file/trimToKB", 512, TYPE_INT)
        e_node.set_value("logging/file/messageLength", 8192, TYPE_INT)
        e_node.set_value("animation/streamCacheSizeKB", 131072, TYPE_INT)
        e_node.set_value("soundMgr/WWISE_adv_profile/memoryManager_64bit/IOPoolSize", 32, TYPE_INT)
        e_node.set_value("soundMgr/WWISE_adv_profile/memoryManager_64bit/IOGranularity", 64, TYPE_INT)

    if shadows.get("spatial_audio_low_cpu", False):
        e_node.set_value("soundMgr/spatialAudio/presetConfigs/default/cpuLimitPercentage", 20, TYPE_INT)
        e_node.set_value("soundMgr/spatialAudio/presetConfigs/default/enableGeometricDiffractionAndTransmission", False, TYPE_BOOL)
        e_node.set_value("soundMgr/spatialAudio/presetConfigs/userPresets/high/numberOfPrimaryRays", 4, TYPE_INT)
        e_node.set_value("soundMgr/spatialAudio/presetConfigs/userPresets/high/maxDiffractionOrder", 1, TYPE_INT)
        e_node.set_value("soundMgr/spatialAudio/presetConfigs/userPresets/medium/numberOfPrimaryRays", 4, TYPE_INT)
        e_node.set_value("soundMgr/spatialAudio/presetConfigs/userPresets/medium/maxDiffractionOrder", 1, TYPE_INT)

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
        s_node.set_value("loadrate", 60 if frame_pacing else vram["loadrate"], TYPE_INT)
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

    _emit(progress_cb, "core", 4, 5, f"Writing {CORE_WOTMOD}")
    core_sig = _core_config_signature(game_dir, config)
    out_path = os.path.join(out_dir, CORE_WOTMOD)
    size = write_wotmod_stored(
        out_path,
        entries,
        meta={
            "id": "local.wotunified.v1.core",
            "version": "1.0.0",
            "name": "WoT Unified V1 Core",
            "description": f"Unified TankPort shadows/water/visuals + 4K texture streaming core. [core-sig:{core_sig}]",
        },
    )
    _emit(progress_cb, "core", 5, 5, f"Built {CORE_WOTMOD} ({size} bytes)")
    print(f"[OK] Built {out_path} ({size} bytes, {len(entries)} entries, ZIP_STORED)")
    return {
        "wotmod": CORE_WOTMOD,
        "path": out_path,
        "size": size,
        "entries": sorted(entries.keys()),
        "warnings": warnings,
    }


def _core_config_signature(game_dir: str, config: Dict[str, Any]) -> str:
    shadows = {**DEFAULT_SHADOWS_CONFIG, **(config.get("shadows") or {})}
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
                "singlepass_hiz",
                "spatial_audio_low_cpu",
            )
        },
        "enabled_tanks": sorted(
            (str(t.get("nation", "")), str(t.get("vehicle_dir", "")))
            for t in config.get("tanks", [])
            if t.get("enabled", True) and t.get("nation") and t.get("vehicle_dir")
        ),
        "version": str(detect_client_paths(game_dir).get("version", "") or ""),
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


def _any_native_enabled(shadows: Dict[str, Any]) -> bool:
    return any(
        bool(shadows.get(k, False))
        for k in ("exe_shadow_patch", "extend_shadow_detail", "volumetric_godrays", "asm_static_shadows", "universal_atlas")
    )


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
    return _remove_files(mods_dir, sorted(names), strict=True)


def resolve_albedo_tank_specs(config: Dict[str, Any], game_dir: str,
                              include_disabled: bool = False) -> Dict[str, Dict[str, Any]]:
    specs = resolve_active_tank_specs(config, game_dir, include_disabled=include_disabled)
    return {
        key: {**spec, "textures": [item for item in spec["textures"] if item[-1] == "AM"]}
        for key, spec in specs.items()
    }


def tank_archive_is_albedo_only(path: str) -> bool:
    meta = _wotmod_metadata(path)
    if meta is None:
        return False
    textures = meta[1]
    return bool(textures) and all(name.endswith(("_am.dds", "_am_hd.dds")) for name in textures)


def archive_has_mip_badges(path: str) -> bool:
    meta = _wotmod_metadata(path)
    return meta is not None and "[MIP badges]" in meta[0]


def tank_archive_matches(path: str, spec: Dict[str, Any], want_badges: bool) -> bool:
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
    return actual == expected and (("[MIP badges]" in meta_xml) == want_badges)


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
            scale = entry.get("scale", 2)
            textures = entry.get("textures", [])
            items.append({
                **spec,
                "wotmod": str(entry.get("wotmod") or spec["wotmod"]),
                "enabled": bool(entry.get("enabled", True)),
                "scale": scale if type(scale) is int and scale in (2, 4) else 2,
                "mark_badges": bool(entry.get("mark_badges", False)),
                "textures": sorted({t for t in textures if isinstance(t, str)}) if isinstance(textures, list) else [],
            })
        if items:
            return items

    karelia_textures = config.get("karelia_textures", [])
    karelia_scale = upscale_scale(config, "karelia_scale", 2)
    migrated: List[Dict[str, Any]] = []
    for base in DEFAULT_MAP_SPECS:
        if base["key"] == "karelia":
            migrated.append({
                **base,
                "enabled": True,
                "scale": karelia_scale,
                "mark_badges": False,
                "textures": sorted({t for t in karelia_textures if isinstance(t, str)})
                if isinstance(karelia_textures, list) else [],
            })
        else:
            migrated.append({**base, "enabled": True, "scale": 2, "mark_badges": False, "textures": []})
    return migrated


def find_map_config(config: Dict[str, Any], map_key: str) -> Optional[Dict[str, Any]]:
    return next((item for item in get_configured_maps(config) if item["key"] == map_key), None)


def _atomic_copy(src: str, dst: str) -> None:
    dst_dir = os.path.dirname(os.path.abspath(dst))
    os.makedirs(dst_dir, exist_ok=True)
    fd, tmp_dst = tempfile.mkstemp(prefix=".sync_", suffix=".tmp", dir=dst_dir)
    os.close(fd)
    try:
        shutil.copyfile(src, tmp_dst)
        os.replace(tmp_dst, dst)
    finally:
        if os.path.exists(tmp_dst):
            try:
                os.unlink(tmp_dst)
            except OSError:
                pass


def _map_hash(path: str) -> str:
    return sha256_file(path)


_MAP_VALIDATE_LOCK = threading.Lock()
_MAP_VALIDATE_CACHE: "OrderedDict[tuple[Any, ...], tuple[bool, str]]" = OrderedDict()
_MAP_VALIDATE_CACHE_MAX = 128
_MAP_VALIDATE_DISK_FILE = os.path.join(REPO_ROOT, "MOD", ".map_validate_cache.json")
_MAP_VALIDATE_DISK_LOADED = False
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
        if isinstance(data, dict) and data.get("version") == 1 and isinstance(data.get("entries"), dict):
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
            "version": 1,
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
    return os.path.join(info["mods_dir"], MAPS_ALBEDO_WOTMOD)


def _merged_maps_owned(path: str, game_entry: Dict[str, Any]) -> bool:
    return (
        os.path.isfile(path)
        and os.path.normcase(os.path.abspath(path)) == game_entry.get("merged_path")
        and bool(game_entry.get("merged_sha256"))
        and _map_hash(path) == game_entry["merged_sha256"]
    )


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
        or "<id>local.wotgim.maps</id>" in meta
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
        or "<id>local.wotgim.maps</id>" in meta_xml
        or "WOT G.I.M Map build" in meta_xml
        or "WOT G.I.M Karelia build" in meta_xml
    )


def _legacy_map_archives_in_mods(mods_dir: str, extra_names: Optional[set[str]] = None) -> List[str]:
    if not mods_dir or not os.path.isdir(mods_dir):
        return []
    known_legacy = {n.lower() for names in LEGACY_MAP_WOTMODS.values() for n in names}
    if extra_names:
        known_legacy.update(n.lower() for n in extra_names)
    found: List[str] = []
    for name in sorted(os.listdir(mods_dir)):
        low = name.lower()
        if not low.endswith(".wotmod") or low == MAPS_ALBEDO_WOTMOD.lower():
            continue
        path = os.path.join(mods_dir, name)
        if low in known_legacy or is_wotgim_map_archive(path):
            found.append(name)
    return found


def _map_collisions(
    archive_path: str,
    mods_dir: str,
    label: str,
    ignored_names: Optional[set[str]] = None,
) -> None:
    ignored = {MAPS_ALBEDO_WOTMOD.lower()}
    if ignored_names:
        ignored.update(n.lower() for n in ignored_names)
    with zipfile.ZipFile(archive_path) as archive:
        resources = {name.lower() for name in archive.namelist() if name.lower().startswith("res/") and not name.endswith("/")}
    for name in os.listdir(mods_dir):
        if not name.lower().endswith(".wotmod") or name.lower() in ignored:
            continue
        path = os.path.join(mods_dir, name)
        try:
            with zipfile.ZipFile(path) as archive:
                overlap = resources.intersection(item.lower() for item in archive.namelist())
            if overlap:
                raise RuntimeError(f"{label} VFS collision with {name}: {sorted(overlap)[0]}")
        except (OSError, zipfile.BadZipFile) as err:
            raise RuntimeError(f"Cannot check VFS collisions in {name}: {err}") from err


def _write_merged_maps_wotmod(staged_path: str, sources: List[tuple[str, str, Dict[str, Any]]]) -> int:
    chosen: Dict[str, tuple[str, zipfile.ZipInfo]] = {}
    opened: Dict[str, zipfile.ZipFile] = {}
    try:
        for map_key, src_path, _meta in sources:
            zf = zipfile.ZipFile(src_path, "r")
            opened[map_key] = zf
            for info in zf.infolist():
                low = info.filename.lower()
                if not low.startswith("res/") or info.is_dir() or low.endswith("/"):
                    continue
                prev = chosen.get(low)
                if prev is None or info.file_size > prev[1].file_size:
                    chosen[low] = (map_key, info)

        map_names = ", ".join(meta.get("name", map_key) for map_key, _p, meta in sources)
        meta_xml = (
            "<root>"
            "<id>local.wotgim.maps</id>"
            "<version>1.0.0</version>"
            "<name>WOT G.I.M Map Albedo</name>"
            f"<description>Merged AI-upscaled map albedo textures ({map_names}).</description>"
            "</root>\n"
        ).encode("utf-8")

        with zipfile.ZipFile(staged_path, "w", compression=zipfile.ZIP_STORED) as out_zf:
            mi = zipfile.ZipInfo(filename="meta.xml", date_time=(2026, 1, 1, 0, 0, 0))
            mi.compress_type = zipfile.ZIP_STORED
            out_zf.writestr(mi, meta_xml)
            for low_key in sorted(chosen):
                map_key, src_info = chosen[low_key]
                zi = zipfile.ZipInfo(filename=src_info.filename, date_time=(2026, 1, 1, 0, 0, 0))
                zi.compress_type = zipfile.ZIP_STORED
                with opened[map_key].open(src_info, "r") as src_stream, out_zf.open(zi, "w") as dst_stream:
                    shutil.copyfileobj(src_stream, dst_stream, 1024 * 1024)
        return len(chosen)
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
    if os.path.exists(destination) and not _merged_maps_owned(destination, game_entry):
        raise RuntimeError(f"{label} destination already exists and is not an unchanged owned package")

    maps_map = game_entry.get("maps", {})
    desired_items = sorted(
        ((k, v) for k, v in maps_map.items() if isinstance(v, dict) and v.get("desired")),
        key=lambda item: item[0],
    )
    known_wotmods = {str(v.get("wotmod", "")) for v in maps_map.values() if isinstance(v, dict) and v.get("wotmod")}
    legacy_to_remove = _legacy_map_archives_in_mods(mods_dir, known_wotmods)

    if not desired_items:
        backup = None
        existed = os.path.exists(destination)
        try:
            if existed:
                fd, backup = tempfile.mkstemp(prefix=".maps-backup-", dir=mods_dir)
                os.close(fd)
                shutil.copyfile(destination, backup)
                os.unlink(destination)
            game_entry.pop("merged_path", None)
            game_entry.pop("merged_sha256", None)
            _save_maps_state(out_dir, state)
        except Exception:
            if backup and os.path.exists(backup):
                restore = backup
                backup = None
                os.replace(restore, destination)
            raise
        finally:
            if backup and os.path.exists(backup):
                os.unlink(backup)
        _remove_files(mods_dir, legacy_to_remove)
        return

    sources: List[tuple[str, str, Dict[str, Any]]] = []
    for map_key, meta in desired_items:
        src_name = meta.get("wotmod") or f"{map_key}_albedo.wotmod"
        src_path = os.path.join(out_dir, src_name)
        if not os.path.isfile(src_path):
            raise FileNotFoundError(f"Built package for {meta.get('name', map_key)} not found: {src_path}")
        if validate_sources:
            spec = make_map_spec(meta["map_id"]) if meta.get("map_id") else {"key": map_key, "map_id": map_key, "name": meta.get("name", map_key), "wotmod": src_name}
            valid, detail = validate_map_build(game_dir, spec, src_path)
            if not valid:
                raise ValueError(detail)
        sources.append((map_key, src_path, meta))

    os.makedirs(mods_dir, exist_ok=True)
    fd, staged = tempfile.mkstemp(prefix=".maps_albedo-", suffix=".wotmod.tmp", dir=mods_dir)
    os.close(fd)
    backup = None
    try:
        _write_merged_maps_wotmod(staged, sources)
        _map_collisions(staged, mods_dir, label, set(legacy_to_remove))
        if os.path.exists(destination):
            if not _merged_maps_owned(destination, game_entry):
                raise RuntimeError(f"{label} destination changed during installation")
            fd, backup = tempfile.mkstemp(prefix=".maps-backup-", dir=mods_dir)
            os.close(fd)
            shutil.copyfile(destination, backup)
        os.replace(staged, destination)
        digest = _map_hash(destination)
        game_entry["merged_path"] = os.path.normcase(os.path.abspath(destination))
        game_entry["merged_sha256"] = digest
        try:
            _save_maps_state(out_dir, state)
        except Exception:
            if backup:
                restore = backup
                backup = None
                os.replace(restore, destination)
            elif os.path.exists(destination):
                os.unlink(destination)
            raise
    finally:
        if os.path.exists(staged):
            os.unlink(staged)
        if backup and os.path.exists(backup):
            os.unlink(backup)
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
    def destination(self) -> tuple[str, bool, bool]:
        path = _maps_destination(self.game_dir)
        _, _, entry = _maps_game_entry(self.game_dir, self.out_dir, state=self.state)
        return path, os.path.exists(path), _merged_maps_owned(path, entry)

    @cached_property
    def collisions(self) -> Dict[str, tuple[bool, Optional[str], Optional[OSError | zipfile.BadZipFile]]]:
        destination = self.destination[0]
        mods_dir = os.path.dirname(destination)
        dest_entries, _ = _mod_archive_entries_and_map_flag(destination)
        resources = {name for name in dest_entries if name.startswith("res/") and not name.endswith("/")}
        known_legacy = {n.lower() for names in LEGACY_MAP_WOTMODS.values() for n in names}
        result = {}
        for name in os.listdir(mods_dir):
            low = name.lower()
            if not low.endswith(".wotmod") or low == MAPS_ALBEDO_WOTMOD.lower() or low in known_legacy:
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
                       or marked != bool(map_spec.get("mark_badges", False)))
            built = True
        except (OSError, ValueError, KeyError, zipfile.BadZipFile):
            pass
    result = {
        "key": map_spec["key"],
        "map_id": map_spec["map_id"],
        "name": map_name,
        "wotmod": map_spec["wotmod"],
        "deployed_wotmod": MAPS_ALBEDO_WOTMOD,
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
        _, exists, owned = inspection.destination
        installed = owned and desired
        result["installed"] = installed
        if exists and not owned:
            result.update(ok=False, status="conflict", detail=f"{MAPS_ALBEDO_WOTMOD} is not owned or was modified")
        elif not desired:
            result.update(ok=True, status="removed", detail=f"{map_name} is not installed")
        elif not installed:
            result.update(ok=False, status="missing", detail=f"{map_name} is not installed for this client version")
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
                    detail=(f"{map_name} installed in {MAPS_ALBEDO_WOTMOD}; local build differs" if differs else f"{map_name} installed and verified"),
                    local_differs=differs,
                )
    except (OSError, RuntimeError, ValueError, zipfile.BadZipFile) as err:
        result.update(ok=False, status="error", detail=str(err))
    return result


def install_map_package(game_dir: str, out_dir: str, map_spec: Dict[str, Any]) -> Dict[str, Any]:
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
    state, _, game_entry = _maps_game_entry(game_dir, out_dir, map_spec)
    destination = _maps_destination(game_dir)
    if os.path.exists(destination) and not _merged_maps_owned(destination, game_entry):
        raise RuntimeError(f"{map_spec['name']} destination is not an unchanged owned package")
    maps_map = game_entry.setdefault("maps", {})
    existing = maps_map.get(map_spec["key"]) or {}
    maps_map[map_spec["key"]] = {**existing, "desired": False}
    _deploy_merged_maps(game_dir, out_dir, state, game_entry, label=map_spec["name"])
    return map_package_status(game_dir, out_dir, map_spec)


def _sync_map_package(game_dir: str, out_dir: str, map_spec: Dict[str, Any]) -> Dict[str, Any]:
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
            valid, detail = validate_map_build(game_dir, map_spec, previous)
            if not valid:
                raise ValueError(detail)
            os.makedirs(mods_dir, exist_ok=True)
            fd, staged = tempfile.mkstemp(prefix=".maps_albedo-", suffix=".wotmod.tmp", dir=mods_dir)
            os.close(fd)
            try:
                shutil.copyfile(previous, staged)
                _map_collisions(staged, mods_dir, map_spec["name"], set(_legacy_map_archives_in_mods(mods_dir)))
                os.replace(staged, destination)
                game_entry["merged_path"] = os.path.normcase(os.path.abspath(destination))
                _save_maps_state(out_dir, state)
            finally:
                if os.path.exists(staged):
                    os.unlink(staged)
            return map_package_status(game_dir, out_dir, map_spec)

        if os.path.isfile(local) and (not entry.get("source_sha256") or local_hash == entry["source_sha256"]):
            _deploy_merged_maps(game_dir, out_dir, state, game_entry, label=map_spec["name"])
            return map_package_status(game_dir, out_dir, map_spec)
        raise RuntimeError(f"Previously installed {map_spec['name']} package is no longer available unchanged")
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile) as err:
        destination = _maps_destination(game_dir)
        owned = _merged_maps_owned(destination, game_entry)
        if isinstance(err, ValueError) and owned:
            os.unlink(destination)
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

    _deploy_merged_maps(game_dir, out_dir, state, game_entry, label="Map Albedo")
    return map_package_statuses(game_dir, out_dir, configured)


@dataclass(frozen=True)
class SyncArchiveFacts:
    client_info: Dict[str, Any]
    matching_copies: Dict[str, bool]
    core_matches: bool
    tank_matches: Dict[str, bool]
    active_specs: Dict[str, Dict[str, Any]]
    has_camo_specs: bool
    camos_match: bool


def plan_sync(
    game_dir: str,
    out_dir: str,
    config: Dict[str, Any],
    native_status: Optional[Dict[str, Any]] = None,
    *,
    map_statuses: Optional[Dict[str, Dict[str, Any]]] = None,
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
            matches = tank_archive_matches(w_path, spec, tank_badge_map.get(t_key, False))
        if not matches:
            tanks_build.append(t_key)
        elif _needs_copy(w_name):
            tanks_sync.append(t_key)

    if archive_facts is None:
        camo_paths = selected_camo_paths(config) if config.get("include_camos", True) else set()
        camo_specs = []
        if camo_paths:
            try:
                camo_specs = resolve_camo_specs(game_dir, camo_paths, upscale_scale(config, "camo_scale", 4))
            except ValueError:
                pass
        include_camos = bool(camo_specs)
        c_path = os.path.join(out_dir, CAMOS_WOTMOD)
        want_camo_badges = bool(config.get("camo_mark_badges", False))
        camos_match = include_camos and (camo_archive_matches(c_path, camo_specs)
                                        and archive_has_mip_badges(c_path) == want_camo_badges)
    else:
        include_camos = archive_facts.has_camo_specs
        camos_match = archive_facts.camos_match
    camos_build = False
    camos_sync = False
    camos_remove = False
    if include_camos:
        if not camos_match:
            camos_build = True
        elif _needs_copy(CAMOS_WOTMOD):
            camos_sync = True
    elif os.path.isfile(os.path.join(mods_dir, CAMOS_WOTMOD)):
        camos_remove = True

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
    map_by_key = {m["key"]: m for m in configured_maps}
    for m_key in maps_build:
        summary.append(f"Build {map_by_key[m_key]['name']} albedo")
    if maps_deploy:
        summary.append(f"Update {MAPS_ALBEDO_WOTMOD}")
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

    shadows = dict(DEFAULT_SHADOWS_CONFIG)
    if isinstance(config.get("shadows"), dict):
        shadows.update(config["shadows"])
    if not _any_native_enabled(shadows):
        return []
    client_info = detect_client_paths(game_dir)
    if not client_info.get("valid") or not client_info.get("mods_dir"):
        raise RuntimeError(f"Invalid World of Tanks client directory: {game_dir}")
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
    camo_specs = resolve_camo_specs(game_dir, camo_paths, upscale_scale(config, "camo_scale", 4))
    include_camos = bool(camo_specs)
    mods_dir = client_info["mods_dir"]
    version = client_info["version"]
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(mods_dir, exist_ok=True)

    native_logs = apply_native_profile(game_dir, config, out_dir) if apply_native else []
    for line in native_logs:
        print(f"[NATIVE] {line}")

    plan = plan_sync(game_dir, out_dir, config)
    active_specs = resolve_albedo_tank_specs(config, game_dir)

    deployment.require_current(game_closed=True)
    removed = cleanup_sync_packages(mods_dir, out_dir, plan)

    built: List[str] = []
    synced: List[str] = []
    core_path = os.path.join(out_dir, CORE_WOTMOD)
    if plan["core_build"]:
        core_res = build_unified_core_wotmod(game_dir, config, out_dir=out_dir, progress_cb=progress_cb)
        built.append(CORE_WOTMOD)
    else:
        core_res = {
            "wotmod": CORE_WOTMOD,
            "path": core_path,
            "size": os.path.getsize(core_path) if os.path.isfile(core_path) else 0,
            "skipped": True,
        }

    if (plan["core_build"] or plan["core_sync"]) and os.path.abspath(out_dir) != os.path.abspath(mods_dir) and os.path.isfile(core_path):
        deployment.require_current(game_closed=True)
        _atomic_copy(core_path, os.path.join(mods_dir, CORE_WOTMOD))
        synced.append(CORE_WOTMOD)
        print(f"[SYNC] Synced {CORE_WOTMOD} -> {os.path.join(mods_dir, CORE_WOTMOD)}")

    # Build missing enabled tank/camo wotmods (NEVER --rebuild-cache) and sync
    am_model = config.get("am_model", "ultrasharp-4x")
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
            print(f"[SYNC] Building albedo-only {w_name}...")
            build_texture_wotmod(
                tank_key=t_key,
                game_dir=game_dir,
                out_dir=out_dir,
                use_ai=True,
                mark_badges=tank_badge_map.get(t_key, False),
                rebuild_cache=False,
                am_model=am_model,
                gpu_id=gpu_id,
                tank_spec=spec,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
                e_cores_only=e_cores_only,
                use_npu=use_npu,
                compute_mode=compute_mode,
            )
            built.append(w_name)
        if os.path.isfile(w_path) and os.path.abspath(out_dir) != os.path.abspath(mods_dir):
            deployment.require_current(game_closed=True)
            _atomic_copy(w_path, os.path.join(mods_dir, w_name))
            synced.append(w_name)
            print(f"[SYNC] Synced {w_name} -> {os.path.join(mods_dir, w_name)}")

    for t_key in plan["tanks_sync"]:
        spec = active_specs[t_key]
        w_name = spec["wotmod"]
        w_path = os.path.join(out_dir, w_name)
        if os.path.isfile(w_path) and os.path.abspath(out_dir) != os.path.abspath(mods_dir):
            deployment.require_current(game_closed=True)
            _atomic_copy(w_path, os.path.join(mods_dir, w_name))
            synced.append(w_name)
            print(f"[SYNC] Synced {w_name} -> {os.path.join(mods_dir, w_name)}")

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
        if (plan["camos_build"] or plan["camos_sync"]) and os.path.isfile(c_path) and os.path.abspath(out_dir) != os.path.abspath(mods_dir):
            deployment.require_current(game_closed=True)
            _atomic_copy(c_path, os.path.join(mods_dir, CAMOS_WOTMOD))
            synced.append(CAMOS_WOTMOD)
            print(f"[SYNC] Synced {CAMOS_WOTMOD} -> {os.path.join(mods_dir, CAMOS_WOTMOD)}")

    maps_built = False
    if build_missing_textures and plan["maps_build"]:
        map_compute_mode = effective_compute_mode(compute_mode, use_npu)
        for m_key in plan["maps_build"]:
            map_cfg = find_map_config(config, m_key)
            if not map_cfg:
                continue
            catalog = scan_map_albedo(game_dir, map_cfg["map_id"])
            map_specs = []
            for entry in sorted(set(map_cfg.get("textures", []))):
                record = catalog.get(entry)
                if record is None:
                    raise ValueError(f"{map_cfg['name']} texture unavailable for building: {entry}")
                blocker = map_albedo_blocker(record, map_cfg["map_id"])
                if blocker:
                    raise ValueError(f"{entry}: {blocker}")
                scaled_dimensions(record["width"], record["height"], map_cfg["scale"])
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
    for legacy_names in LEGACY_MAP_WOTMODS.values():
        managed.update(legacy_names)
    for entry in config.get("tanks", []):
        if entry.get("wotmod"):
            managed.add(entry["wotmod"])
        elif entry.get("key"):
            managed.add(f"{entry['key']}_4k.wotmod")
    removed_mods, native_logs, errors = [], [], []
    for name in sorted(managed):
        if os.path.basename(name) != name or not name.lower().endswith(".wotmod"):
            errors.append(f"Invalid mod filename: {name}")
            continue
        # Only a byte-identical local output is evidence of ownership.
        installed = Path(mods_dir) / name
        local = Path(out_dir) / name
        if not installed.is_file():
            continue
        try:
            if installed.resolve() == local.resolve() or not local.is_file() or sha256_file(str(installed)) != sha256_file(str(local)):
                errors.append(f"Preserved unowned or modified package: {installed}")
                continue
            installed.unlink()
            removed_mods.append(name)
        except OSError as err:
            errors.append(f"Could not remove {installed}: {err}")
    for spec in get_configured_maps(config):
        try:
            status = map_package_status(game_dir, out_dir, spec)
            if status["installed"] or status["desired"] or not status["ok"]:
                result = remove_map_package(game_dir, out_dir, spec)
                if not result["ok"]:
                    errors.append(f"{spec['name']} removal: {result['detail']}")
                elif status["installed"] and MAPS_ALBEDO_WOTMOD not in removed_mods:
                    removed_mods.append(MAPS_ALBEDO_WOTMOD)
        except (OSError, RuntimeError, ValueError) as err:
            errors.append(f"{spec['name']} removal: {err}")
    client_path = Path(game_dir)
    try:
        exe_path = client_path / "win64" / "WorldOfTanks.exe"
        dll_path = client_path / "win64" / "d3d11.dll"
        ini_path = client_path / "win64" / "eu_shadow_proxy.ini"
        prev_zip = client_path / spg.PROFILE_STATE / "previous.zip"
        exe_info = spg.inspect_exe_binary(exe_path) if exe_path.is_file() else None
        if prev_zip.is_file():
            native_logs.extend(spg.restore_previous(client_path))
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
        else:
            if exe_info is not None and exe_info.state != "STOCK":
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
                if spg.DIST_PROXY_INI.is_file() and spg._file_sha256(ini_path) == spg._file_sha256(spg.DIST_PROXY_INI):
                    spg.ensure_game_closed()
                    ini_path.unlink()
                    native_logs.append(f"Removed {ini_path.relative_to(client_path)}")
                else:
                    errors.append(f"Preserved unowned native file: {ini_path}")
    except Exception as err:
        errors.append(f"Native restore: {err}")
    return {"ok": not errors, "removed_mods": removed_mods, "native_logs": native_logs, "errors": errors}


def main() -> None:
    parser = argparse.ArgumentParser(description="WOT G.I.M Core Builder & Syncer")
    parser.add_argument("--apply", action="store_true", help="Build core, sync enabled 4K mods, and apply native if enabled")
    parser.add_argument("--core-only", action="store_true", help="Build zzz_wot_unified_v1_core.wotmod only")
    parser.add_argument("--patch-sync", action="store_true", help="Build core + missing 4K mods and sync to client")
    parser.add_argument("--stock", action="store_true", help="Remove unified & 4K mods and restore stock EXE/proxy")
    parser.add_argument("--game-dir", default=None, help="Override World of Tanks game directory")
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH, help="Path to config.json")
    args = parser.parse_args()

    cfg = ensure_unified_config(args.config)
    if args.game_dir:
        cfg["game_dir"] = args.game_dir
        save_config(cfg, args.config)
    game_dir = cfg["game_dir"]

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
