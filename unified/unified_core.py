#!/usr/bin/env python3
"""
unified_core.py - WOT G.I.M core builder, syncer, and stock restorer.

Combines TankPort shadows/water/terrain optimizations with
4K tank texture streaming rules into a single uncompressed zzz_wotgim_core.wotmod.
"""

import argparse
import hashlib
import json
import tempfile
import os
import re
import shutil
import stat
import sys
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import OrderedDict
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_TEXTURES_SCRIPTS = os.path.join(REPO_ROOT, "textures", "scripts")
_SHADOWS_DIR = os.path.join(REPO_ROOT, "shadows")
for _p in (_TEXTURES_SCRIPTS, _SHADOWS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import app_paths  # noqa: E402
import game_data_cache  # noqa: E402
from game_data_cache import CORE_WOTMOD  # noqa: E402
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
    tank_wotmod_name,
    write_wotmod_stored,
)
from wot_discovery import (  # noqa: E402
    DEFAULT_AM_MODEL,
    DEFAULT_ANM_MODEL,
    DEFAULT_CONFIG_PATH,
    camo_archive_matches,
    detect_client_paths,
    effective_camo_scale,
    is_excluded_tank_texture,
    load_config,
    normalize_defaults,
    resolve_camo_specs,
    save_config,
    selected_camo_paths,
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
)

try:
    from garage_sync.attachments import resolve_attachment_assets  # noqa: E402
    from garage_sync.py27_pyc import build_py27_exec_pyc  # noqa: E402
    from replay_lab.package import (  # noqa: E402
        REPLAY_CAM_MOD_ENTRY,
        REPLAY_STUDIO_WOTMOD,
        STUDIO_PACKAGE,
        STUDIO_SCRIPTS,
        build_camera_studio_wotmod,
        camera_studio_archive_matches,
        camera_studio_package_status,
        camera_studio_signature,
        is_camera_studio_archive,
        sync_camera_studio_package,
    )
except ImportError:
    from unified.garage_sync.attachments import resolve_attachment_assets  # noqa: E402
    from unified.garage_sync.py27_pyc import build_py27_exec_pyc  # noqa: E402
    from unified.replay_lab.package import (  # noqa: E402
        REPLAY_CAM_MOD_ENTRY,
        REPLAY_STUDIO_WOTMOD,
        STUDIO_PACKAGE,
        STUDIO_SCRIPTS,
        build_camera_studio_wotmod,
        camera_studio_archive_matches,
        camera_studio_package_status,
        camera_studio_signature,
        is_camera_studio_archive,
        sync_camera_studio_package,
    )

GARAGE_MOD_ENTRY = "res/scripts/client/gui/mods/mod_wotgim_garage.pyc"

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
    "dynamic_shadows": True,
    "soft_scenery_shadows": True,
    "ambient_occlusion": True,
    "screen_space_reflections": True,
    "water_effects": True,
    "terrain_visuals": True,
    "exe_shadow_patch": False,
    "extend_shadow_detail": False,
    "universal_atlas": False,
    "atlas_scale": 3,
    "sharp_scenery_shadows": False,
}


SHADER_MEMBERS = {
    "dynamic_shadows": ("shaders/shadow/dynamic_shadows.10.dx11.fxo", "shaders/shadow/dynamic_shadows.11.dx11.fxo"),
    "ambient_occlusion": ("shaders/ssao/ao.10.dx11.fxo", "shaders/ssao/ao.11.dx11.fxo"),
    "screen_space_reflections": ("shaders/std_effects/ssr.10.dx11.fxo",),
}
SCENERY_SHADOW_MEMBERS = ("shaders/shadow/asm.10.dx11.fxo", "shaders/shadow/asm.11.dx11.fxo")
NATIVE_FEATURE_KEYS = ("exe_shadow_patch", "extend_shadow_detail", "universal_atlas")


def normalize_shadows(raw: Any) -> Dict[str, Any]:
    """Return the known shadow settings merged over defaults; settings from removed features are dropped."""
    shadows = dict(DEFAULT_SHADOWS_CONFIG)
    if isinstance(raw, dict):
        shadows.update((key, raw[key]) for key in DEFAULT_SHADOWS_CONFIG if key in raw)
        # Before the split, both effects followed the dynamic shadow switch.
        for key in ("ambient_occlusion", "screen_space_reflections"):
            if key not in raw:
                shadows[key] = shadows["dynamic_shadows"]
        if raw.get("profile") == "stock":  # removed setting: it meant "no native features"
            shadows.update(dict.fromkeys(NATIVE_FEATURE_KEYS, False))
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


def _shader_members(shadows):
    return [path for key, paths in SHADER_MEMBERS.items() if shadows[key] for path in paths]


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

    shader_members = _shader_members(shadows)
    if shader_members:
        try:
            import build as shadows_build

            shader_bytes = shadows_build.make_mod(client_path, reuse_verified=True, members=shader_members)
            with zipfile.ZipFile(BytesIO(shader_bytes), "r") as zf_sh:
                for name in zf_sh.namelist():
                    if name.startswith("res/shaders/"):
                        entries[name] = zf_sh.read(name)
            if not any(name.startswith("res/shaders/") for name in entries):
                raise ValueError("Generated shader package contains no shaders")
        except (ValueError, FileNotFoundError, RuntimeError) as err:
            raise RuntimeError(f"Cannot build enabled graphics shaders: {err}") from err

    if shadows.get("soft_scenery_shadows", True):
        try:
            import build as shadows_build

            entries.update(shadows_build.make_soft_scenery_shadows(client_path))
        except (KeyError, ValueError, OSError, RuntimeError) as err:
            raise RuntimeError(f"Cannot build Soft Scenery Shadows: {err}") from err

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
        s_node.set_value("loadrate", vram["loadrate"], TYPE_INT)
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
                     "unified/garage_sync/py27_pyc.py",
                     "shadows/ao_kernel.py", "shadows/asm_kernel.py", "shadows/asm_soft.hlsl", "shadows/build.py", "shadows/effect.py",
                     "shadows/shadow_kernel.py", "shadows/ao_horizon.hlsl", "shadows/ssr.hlsl", "shadows/ssr_resolve.hlsl",
                     "shadows/validate_shader.py",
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
    shader_members = _shader_members(shadows)
    if shadows.get("soft_scenery_shadows"):
        shader_members += SCENERY_SHADOW_MEMBERS
    if shader_members:
        packages["shaders.pkg"] = tuple(shader_members)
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
                *SHADER_MEMBERS,
                "soft_scenery_shadows",
                "water_effects",
                "terrain_visuals",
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
    except (OSError, RuntimeError, zipfile.BadZipFile):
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


_WOTMOD_ENTRY_CACHE: "OrderedDict[tuple[str, int, int, str], bool]" = OrderedDict()


def wotmod_has_entry(path: str, entry: str) -> bool:
    """Return True if a .wotmod archive contains the given member path (cached by stat)."""
    if not path:
        return False
    try:
        st = os.stat(path)
    except OSError:
        return False
    key = (os.path.normcase(os.path.abspath(path)), st.st_size, st.st_mtime_ns, entry)
    with _WOTMOD_META_LOCK:
        cached = _WOTMOD_ENTRY_CACHE.get(key)
        if cached is not None:
            _WOTMOD_ENTRY_CACHE.move_to_end(key)
            return cached
    try:
        with zipfile.ZipFile(path, "r") as zf:
            try:
                zf.getinfo(entry)
                present = True
            except KeyError:
                present = False
    except (OSError, zipfile.BadZipFile):
        return False
    with _WOTMOD_META_LOCK:
        _WOTMOD_ENTRY_CACHE[key] = present
        _WOTMOD_ENTRY_CACHE.move_to_end(key)
        while len(_WOTMOD_ENTRY_CACHE) > _WOTMOD_META_CACHE_MAX:
            _WOTMOD_ENTRY_CACHE.popitem(last=False)
    return present


def _any_native_enabled(shadows: Dict[str, Any]) -> bool:
    """True when the native step should install something."""
    shadows = normalize_shadows(shadows)
    return any(bool(shadows.get(k, False)) for k in NATIVE_FEATURE_KEYS)


def _cleanup_filename(name: str) -> bool:
    return bool(name) and not any(char in name for char in "/\\:") and name.lower().endswith(".wotmod")


def _cleanup_package_owned(directory: str, other_dir: str, name: str) -> bool:
    if not directory or not _cleanup_filename(name):
        return False
    path = os.path.join(directory, name)
    if os.path.islink(path) or not os.path.isfile(path):
        return False
    owned = _owned_meta_id(path)
    if owned is not None:
        return owned
    # Older standalone packages lack a metadata ID. Require a separate matching build.
    references = [other_dir] if other_dir else []
    if name in SUPERSEDED_WOTMODS:
        references.append(os.path.join(_SHADOWS_DIR, "dist"))
    for reference in references:
        other = os.path.join(reference, name)
        try:
            if (not os.path.islink(other) and os.path.isfile(other) and not os.path.samefile(path, other)
                    and sha256_file(path) == sha256_file(other)):
                return True
        except OSError:
            continue
    return False


def _remove_files(directory: str, filenames: List[str]) -> List[str]:
    removed: List[str] = []
    if not directory or not os.path.isdir(directory):
        return removed
    for name in filenames:
        if not _cleanup_filename(name):
            raise ValueError(f"Invalid mod filename: {name}")
        path = os.path.join(directory, name)
        if os.path.isfile(path):
            try:
                os.remove(path)
                removed.append(name)
                print(f"[CLEANUP] Removed {name} from {directory}")
            except OSError as err:
                raise RuntimeError(f"Could not remove {path}: {err}") from err
    return removed


def cleanup_sync_packages(mods_dir: str, out_dir: str, plan: Dict[str, Any]) -> List[str]:
    retired = [name for name in plan["superseded_remove"] if _cleanup_package_owned(out_dir, mods_dir, name)]
    names = set(plan["superseded_remove"]) | set(plan["tanks_remove"])
    if plan["camos_remove"]:
        names.add(CAMOS_WOTMOD)
    names = {name for name in names if _cleanup_package_owned(mods_dir, out_dir, name)}
    if plan.get("attachments_action") == "remove" and is_attachment_archive(Path(mods_dir) / ATTACHMENT_WOTMOD):
        names.add(ATTACHMENT_WOTMOD)
    if plan.get("replay_studio_action") == "remove" and is_camera_studio_archive(Path(mods_dir) / REPLAY_STUDIO_WOTMOD):
        names.add(REPLAY_STUDIO_WOTMOD)
    _remove_files(out_dir, retired)
    return _remove_files(mods_dir, sorted(names))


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
    attachments_status: Optional[dict] = None,
    replay_studio_status: Optional[dict] = None,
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
            "data_cache_refresh": False,
            "tanks_build": [],
            "tanks_sync": [],
            "tanks_remove": [],
            "camos_build": False,
            "camos_sync": False,
            "camos_remove": False,
            "camos_error": "",
            "attachments_action": "",
            "attachments_error": "",
            "replay_studio_action": "",
            "replay_studio_error": "",
            "native_apply": False,
            "native_blocked_reason": "",
            "superseded_remove": [],
            "cleanup_preserved": [],
        }

    same_dir = os.path.normcase(os.path.abspath(out_dir)) == os.path.normcase(os.path.abspath(mods_dir))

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
    version = client_info["version"]
    installed_water = game_data_cache.installed_override(mods_dir)
    next_water = installed_water
    if core_sync:
        next_water = game_data_cache.installed_override(out_dir)
    elif core_build:
        if not normalize_shadows(config.get("shadows"))["water_effects"]:
            next_water = game_data_cache.STOCK
        elif installed_water == game_data_cache.STOCK:
            # The exact CRC is only available after the build.
            next_water = "pending"
    data_cache_refresh = game_data_cache.is_stale(game_dir, version, next_water, previous_override=installed_water)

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
    attachments = attachments_status if attachments_status is not None else attachment_package_status(
        game_dir, out_dir, mods_dir, config,
    )
    replay_studio = replay_studio_status if replay_studio_status is not None else camera_studio_package_status(
        out_dir, mods_dir, config, game_dir=game_dir,
    )

    enabled_names = {CORE_WOTMOD} | {spec["wotmod"] for spec in active_specs.values()}
    if include_camos:
        enabled_names.add(CAMOS_WOTMOD)

    cleanup_preserved: List[str] = []

    def removable(directory: str, other_dir: str, name: str) -> bool:
        if not _cleanup_filename(name):
            return False
        path = os.path.join(directory, name)
        if not os.path.islink(path) and not os.path.isfile(path):
            return False
        if _cleanup_package_owned(directory, other_dir, name):
            return True
        cleanup_preserved.append(path)
        return False

    camos_remove = not include_camos and removable(mods_dir, out_dir, CAMOS_WOTMOD)
    legacy_names = set(SUPERSEDED_WOTMODS)
    ignored_tank_names = enabled_names | legacy_names | {CAMOS_WOTMOD}
    disabled_tanks = {
        entry["wotmod"]
        for entry in config.get("tanks", [])
        if not entry.get("enabled", True) and entry.get("wotmod")
    } - ignored_tank_names
    orphans = set(_orphan_tank_archives(mods_dir, ignored_tank_names))
    tanks_remove = [name for name in sorted(disabled_tanks | orphans) if removable(mods_dir, out_dir, name)]
    superseded_remove = []
    for name in sorted(SUPERSEDED_WOTMODS):
        installed_owned = removable(mods_dir, out_dir, name)
        local_owned = removable(out_dir, mods_dir, name)
        if installed_owned or local_owned:
            superseded_remove.append(name)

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
    if data_cache_refresh:
        summary.append("Refresh the game's vehicle data cache")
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
    if replay_studio["action"]:
        label = {"build": "Build & sync", "sync": "Sync", "remove": "Remove"}[replay_studio["action"]]
        summary.append(f"{label} Camera Studio")
    if native_apply:
        summary.append("Apply Native EXE & D3D11 Proxy")

    return {
        "valid": True,
        "total_actions": len(summary),
        "summary": summary,
        "core_build": core_build,
        "core_sync": core_sync,
        "data_cache_refresh": data_cache_refresh,
        "tanks_build": tanks_build,
        "tanks_sync": tanks_sync,
        "tanks_remove": tanks_remove,
        "camos_build": camos_build,
        "camos_sync": camos_sync,
        "camos_remove": camos_remove,
        "camos_error": camos_error,
        "attachments_action": attachments["action"],
        "attachments_error": attachments["error"],
        "replay_studio_action": replay_studio["action"],
        "replay_studio_error": replay_studio["error"],
        "native_apply": native_apply,
        "native_blocked_reason": native_blocked_reason,
        "superseded_remove": superseded_remove,
        "cleanup_preserved": sorted(set(cleanup_preserved)),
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
    version: str

    @classmethod
    def capture(cls, game_dir: str):
        resolved = os.path.realpath(game_dir) if game_dir else ""
        info = detect_client_paths(resolved)
        return cls(resolved, info.get("mods_dir", ""), _client_version_stamp(resolved), info["version"])

    def require_current(self, *, game_closed: bool = False) -> None:
        if self.stamp != _client_version_stamp(self.game_dir):
            raise RuntimeError("The game client changed since this job was accepted. Run the action again.")
        if game_closed:
            import shadow_patcher_gui as spg

            spg.ensure_game_closed()

    def remember_vehicle_data(self) -> None:
        self.require_current(game_closed=True)
        game_data_cache.remember_installed_override(
            self.game_dir, self.version, game_data_cache.installed_override(self.mods_dir),
        )

    def refresh_vehicle_data(self, *, force: bool = False) -> bool:
        self.require_current(game_closed=True)
        return game_data_cache.refresh(
            self.game_dir, self.version, game_data_cache.installed_override(self.mods_dir), force=force,
        )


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
        streaming_mode="stock",
        universal_shadow_patch=bool(shadows.get("exe_shadow_patch", False)),
        extend_shadow_detail=bool(shadows.get("extend_shadow_detail", False)),
        universal_atlas=bool(shadows.get("universal_atlas", False)),
        atlas_scale=int(shadows.get("atlas_scale", 3)),
        scenery_atlas_scale=2 if shadows.get("sharp_scenery_shadows", False) else 1,
    )
    return spg.apply_profile(Path(game_dir), "universal", settings,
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
        if os.path.isfile(path) and os.path.normcase(os.path.abspath(out_dir)) != os.path.normcase(os.path.abspath(mods_dir)):
            deployment.require_current(game_closed=True)
            _atomic_copy(path, os.path.join(mods_dir, name), cancel_event=cancel_event)
            synced.append(name)
            print(f"[SYNC] Synced {name} -> {os.path.join(mods_dir, name)}")

    plan = plan_sync(game_dir, out_dir, config)
    if plan["attachments_error"]:
        raise ValueError(plan["attachments_error"])
    if plan.get("replay_studio_error"):
        raise ValueError(plan["replay_studio_error"])
    active_specs = resolve_albedo_tank_specs(config, game_dir)

    built: List[str] = []
    synced: List[str] = []
    core_path = os.path.join(out_dir, CORE_WOTMOD)
    if plan["core_build"] or plan["core_sync"]:
        deployment.remember_vehicle_data()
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
    data_cache_refreshed = deployment.refresh_vehicle_data()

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
        if w_name in built:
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
        if plan["camos_sync"] or CAMOS_WOTMOD in built:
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

    if plan.get("replay_studio_action") in ("build", "sync"):
        studio_path = Path(out_dir) / REPLAY_STUDIO_WOTMOD
        if plan.get("replay_studio_action") == "build" and build_missing_textures:
            res_studio = build_camera_studio_wotmod(out_dir, progress_cb=progress_cb, cancel_event=cancel_event, game_dir=game_dir)
            studio_path = Path(res_studio["path"])
            built.append(REPLAY_STUDIO_WOTMOD)
        if plan.get("replay_studio_action") == "sync" or REPLAY_STUDIO_WOTMOD in built:
            deployment.require_current(game_closed=True)
            sync_camera_studio_package(studio_path, mods_dir, cancel_event)
            synced.append(REPLAY_STUDIO_WOTMOD)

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
        "version": version,
        "mods_dir": mods_dir,
        "core": core_res,
        "built": built,
        "synced": synced,
        "removed": removed,
        "data_cache_refreshed": data_cache_refreshed,
        "native_logs": native_logs,
    }


_OWNED_META_ID_PREFIXES = ("local.tank4k.", "local.wotgim.", "local.wotunified.")
_VERSION_DIR_CHARS = set("0123456789.")


def _owned_meta_id(path: str) -> Optional[bool]:
    """True/False if meta.xml has an id that is/is not ours; None when there is no meta.xml id."""
    meta = _wotmod_metadata(path)
    if meta is None:
        return False  # unreadable archive: not provably ours
    if not meta[0]:
        return None
    try:
        identifier = ET.fromstring(meta[0]).findtext("id", "").strip()
    except ET.ParseError:
        return False
    return identifier.startswith(_OWNED_META_ID_PREFIXES) if identifier else None


def _known_owned_names(config: Dict[str, Any]) -> set[str]:
    names = {CORE_WOTMOD, CAMOS_WOTMOD, ATTACHMENT_WOTMOD, *SUPERSEDED_WOTMODS}
    for entry in config.get("tanks", []) or []:
        if not isinstance(entry, dict):
            continue
        if entry.get("wotmod"):
            names.add(str(entry["wotmod"]))
        if entry.get("key"):
            names.add(tank_wotmod_name(entry["key"]))
            names.add(f"{entry['key']}_4k.wotmod")
    return {n.lower() for n in names}


def stale_version_packages(game_dir: str, config: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """List WOT G.I.M-owned .wotmod files left in sibling version folders of mods/ (not the current one).

    Returns [{"version", "dir", "files": [names], "other_files": [names]}] sorted by version.
    A file is owned when its meta.xml id is ours, or it has no id and its name is known
    (core, configured tanks, camos, attachments, superseded).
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
            if meta_ok is True or (low in known and meta_ok is None):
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
    return sections == {"shadowproxy"} and bool(keys) and keys <= known_keys | spg.RETIRED_INI_KEYS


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
    installed_water = game_data_cache.installed_override(mods_dir)
    managed = {CORE_WOTMOD, CAMOS_WOTMOD, *SUPERSEDED_WOTMODS, *_orphan_tank_archives(mods_dir, set())}
    if is_attachment_archive(Path(mods_dir) / ATTACHMENT_WOTMOD):
        managed.add(ATTACHMENT_WOTMOD)
    if is_camera_studio_archive(Path(mods_dir) / REPLAY_STUDIO_WOTMOD):
        managed.add(REPLAY_STUDIO_WOTMOD)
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
            if (
                (name == ATTACHMENT_WOTMOD and is_attachment_archive(installed))
                or (name == REPLAY_STUDIO_WOTMOD and is_camera_studio_archive(installed))
                or _is_wotgim_tank_archive(str(installed))
            ):
                installed.unlink()
                removed_mods.append(name)
                continue
            if installed.resolve() == local.resolve() or not local.is_file() or sha256_file(str(installed)) != sha256_file(str(local)):
                errors.append(f"Preserved unowned or modified package: {installed}")
                continue
            if name == CORE_WOTMOD:
                spg.ensure_game_closed()
                game_data_cache.remember_installed_override(game_dir, client_info["version"], installed_water)
            installed.unlink()
            removed_mods.append(name)
        except (OSError, RuntimeError) as err:
            errors.append(f"Could not remove {installed}: {err}")
    if not os.path.lexists(os.path.join(mods_dir, CORE_WOTMOD)):
        try:
            spg.ensure_game_closed()
            game_data_cache.restore_stock(game_dir, client_info["version"])
        except (OSError, RuntimeError) as err:
            errors.append(str(err))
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
                    try:
                        os.unlink(src_file)
                    except PermissionError:  # Windows keeps read-only files, such as OpenVINO's cached models
                        os.chmod(src_file, stat.S_IWRITE)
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
    out_dir = app_paths.resolve_storage_paths(cfg, default_out_dir=DEFAULT_OUT_DIR)["out_dir"]
    if args.stock:
        with mutation_lock(game_dir, out_dir):
            res = restore_stock(game_dir, cfg, out_dir=out_dir)
        print(f"[STOCK] Removed: {res['removed_mods']}")
        for error in res["errors"]:
            print(f"[ERROR] {error}", file=sys.stderr)
        if not res["ok"]:
            raise SystemExit(1)
        return
    if args.core_only:
        with mutation_lock(game_dir, out_dir):
            build_unified_core_wotmod(game_dir, cfg, out_dir=out_dir)
        return
    if args.apply:
        with mutation_lock(game_dir, out_dir):
            apply_unified(game_dir, cfg, out_dir=out_dir, build_missing_textures=True, apply_native=True)
        return
    if args.patch_sync:
        with mutation_lock(game_dir, out_dir):
            apply_unified(game_dir, cfg, out_dir=out_dir, build_missing_textures=True, apply_native=False)
        return

    parser.print_help()


if __name__ == "__main__":
    main()
