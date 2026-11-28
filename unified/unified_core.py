#!/usr/bin/env python3
"""
unified_core.py - Unified WoT V1 core builder, syncer, and stock restorer.

Combines TankPort shadows/water/terrain/CPU/frame-pacing optimizations with
4K tank texture streaming rules into a single uncompressed zzz_wot_unified_v1_core.wotmod.
"""

import argparse
import os
import shutil
import sys
import threading
import zipfile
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
    camo_archive_matches,
    detect_client_paths,
    load_config,
    resolve_camo_specs,
    save_config,
    selected_camo_paths,
)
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
    "exe_shadow_patch": False,
    "extend_shadow_detail": False,
    "volumetric_godrays": False,
    "asm_static_shadows": False,
    "universal_atlas": False,
    "atlas_scale": 3,
    "max_frame_latency": 1,
}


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

    e_node.set_value("renderer/StreamedTexturePrecache/Mode", "AUTO" if frame_pacing else "OFF", TYPE_STRING)
    e_node.set_value("renderer/maxDetailDistance", 150, TYPE_INT)

    if cpu_io_tuning:
        e_node.set_value("globalIBSize", 2097152, TYPE_INT)
        e_node.set_value("globalVBSize", 67108864, TYPE_INT)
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
    out_path = os.path.join(out_dir, CORE_WOTMOD)
    size = write_wotmod_stored(
        out_path,
        entries,
        meta={
            "id": "local.wotunified.v1.core",
            "version": "1.0.0",
            "name": "WoT Unified V1 Core",
            "description": "Unified TankPort shadows/water/visuals + 4K texture streaming core.",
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


def _any_native_enabled(shadows: Dict[str, Any]) -> bool:
    return any(
        bool(shadows.get(k, False))
        for k in ("exe_shadow_patch", "extend_shadow_detail", "volumetric_godrays", "asm_static_shadows", "universal_atlas")
    )


def _remove_files(directory: str, filenames: List[str]) -> List[str]:
    removed: List[str] = []
    if not directory or not os.path.isdir(directory):
        return removed
    for name in filenames:
        path = os.path.join(directory, name)
        if os.path.isfile(path):
            try:
                os.remove(path)
                removed.append(name)
                print(f"[CLEANUP] Removed {name} from {directory}")
            except OSError as err:
                print(f"[WARN] Could not remove {path}: {err}")
    return removed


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

    camo_paths = selected_camo_paths(config) if config.get("include_camos", True) else set()
    camo_specs = resolve_camo_specs(game_dir, camo_paths)
    include_camos = bool(camo_specs)
    mods_dir = client_info["mods_dir"]
    version = client_info["version"]
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(mods_dir, exist_ok=True)

    shadows = dict(DEFAULT_SHADOWS_CONFIG)
    if isinstance(config.get("shadows"), dict):
        shadows.update(config["shadows"])

    native_logs: List[str] = []
    if apply_native and _any_native_enabled(shadows):
        import shadow_patcher_gui as spg

        if spg.is_wot_running():
            raise RuntimeError("World of Tanks is currently running. Close the game before applying native EXE/proxy patches.")
        # Remove CORE_WOTMOD temporarily so TankPort's conflict scan does not block shader/XML checks
        _remove_files(mods_dir, [CORE_WOTMOD])
        settings = spg.ProxySettings(
            use_wotmod=False,
            use_water_mod=False,
            use_visual_mod=False,
            optimize_engine_config=False,
            streaming_mode="stock",
            frame_pacing=False,
            universal_shadow_patch=bool(shadows.get("exe_shadow_patch", False)),
            extend_shadow_detail=bool(shadows.get("extend_shadow_detail", False)),
            volumetric_godrays=bool(shadows.get("volumetric_godrays", False)),
            asm_static_shadows=bool(shadows.get("asm_static_shadows", False)),
            universal_atlas=bool(shadows.get("universal_atlas", False)),
            atlas_scale=int(shadows.get("atlas_scale", 3)),
            max_frame_latency=int(shadows.get("max_frame_latency", 1)),
        )
        native_logs = spg.apply_profile(Path(game_dir), str(shadows.get("profile", "universal")), settings)
        for line in native_logs:
            print(f"[NATIVE] {line}")

    # Clean superseded and disabled .wotmods before syncing unified core
    active_specs = resolve_active_tank_specs(config, game_dir, include_disabled=False)
    enabled_names = {CORE_WOTMOD} | {spec["wotmod"] for spec in active_specs.values()}
    if include_camos:
        enabled_names.add(CAMOS_WOTMOD)

    to_remove = set(SUPERSEDED_WOTMODS)
    for entry in config.get("tanks", []):
        if not entry.get("enabled", True) and entry.get("wotmod"):
            to_remove.add(entry["wotmod"])
    if not include_camos:
        to_remove.add(CAMOS_WOTMOD)
    to_remove -= enabled_names

    _remove_files(out_dir, sorted(SUPERSEDED_WOTMODS))
    removed = _remove_files(mods_dir, sorted(to_remove))

    # Build and sync CORE_WOTMOD
    core_res = build_unified_core_wotmod(game_dir, config, out_dir=out_dir, progress_cb=progress_cb)
    synced: List[str] = []
    if os.path.abspath(out_dir) != os.path.abspath(mods_dir):
        shutil.copyfile(core_res["path"], os.path.join(mods_dir, CORE_WOTMOD))
        synced.append(CORE_WOTMOD)
        print(f"[SYNC] Synced {CORE_WOTMOD} -> {os.path.join(mods_dir, CORE_WOTMOD)}")

    # Build missing enabled tank/camo wotmods (NEVER --rebuild-cache) and sync
    am_model = config.get("am_model", "ultrasharp-4x")
    anm_model = config.get("anm_model", "4x-Normal-RG0-DXT5nm")
    gpu_id = int(config.get("gpu_id", 0))
    mark_badges = bool(config.get("mark_badges", False))
    e_cores_only = bool(config.get("e_cores_only", True))
    use_npu = bool(config.get("use_npu", True))
    compute_mode = str(config.get("compute_mode", "gpu+npu"))
    built: List[str] = [CORE_WOTMOD]

    for t_key, spec in active_specs.items():
        w_name = spec["wotmod"]
        w_path = os.path.join(out_dir, w_name)
        if not os.path.isfile(w_path) and build_missing_textures:
            print(f"[SYNC] Missing {w_name} in {out_dir}; building...")
            build_texture_wotmod(
                tank_key=t_key,
                game_dir=game_dir,
                out_dir=out_dir,
                use_ai=True,
                mark_badges=mark_badges,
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
        if os.path.isfile(w_path) and os.path.abspath(out_dir) != os.path.abspath(mods_dir):
            shutil.copyfile(w_path, os.path.join(mods_dir, w_name))
            synced.append(w_name)
            print(f"[SYNC] Synced {w_name} -> {os.path.join(mods_dir, w_name)}")

    if include_camos:
        c_path = os.path.join(out_dir, CAMOS_WOTMOD)
        camos_ready = camo_archive_matches(c_path, camo_specs)
        if not camos_ready and build_missing_textures:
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
            )
            built.append(CAMOS_WOTMOD)
            camos_ready = True
        if camos_ready and os.path.abspath(out_dir) != os.path.abspath(mods_dir):
            shutil.copyfile(c_path, os.path.join(mods_dir, CAMOS_WOTMOD))
            synced.append(CAMOS_WOTMOD)
            print(f"[SYNC] Synced {CAMOS_WOTMOD} -> {os.path.join(mods_dir, CAMOS_WOTMOD)}")

    return {
        "ok": True,
        "version": version,
        "mods_dir": mods_dir,
        "core": core_res,
        "built": built,
        "synced": synced,
        "removed": removed,
        "native_logs": native_logs,
    }


def restore_stock(game_dir: str, config: Dict[str, Any]) -> Dict[str, Any]:
    """Remove CORE_WOTMOD and managed 4K .wotmods from mods_dir and restore any TankPort EXE/proxy changes."""
    client_info = detect_client_paths(game_dir)
    mods_dir = client_info.get("mods_dir", "")

    managed = {CORE_WOTMOD, CAMOS_WOTMOD, *SUPERSEDED_WOTMODS}
    for entry in config.get("tanks", []):
        if entry.get("wotmod"):
            managed.add(entry["wotmod"])
        elif entry.get("key"):
            managed.add(f"{entry['key']}_4k.wotmod")

    removed_mods = _remove_files(mods_dir, sorted(managed))

    native_logs: List[str] = []
    client_path = Path(game_dir)
    if client_path.is_dir():
        try:
            import shadow_patcher_gui as spg

            exe_path = client_path / "win64" / "WorldOfTanks.exe"
            dll_path = client_path / "win64" / "d3d11.dll"
            ini_path = client_path / "win64" / "eu_shadow_proxy.ini"
            prev_zip = client_path / spg.PROFILE_STATE / "previous.zip"
            exe_info = spg.inspect_exe_binary(exe_path) if exe_path.is_file() else None
            needs_native_restore = prev_zip.is_file() or dll_path.is_file() or (exe_info is not None and exe_info.state != "STOCK")

            if needs_native_restore:
                if spg.is_wot_running():
                    raise RuntimeError("World of Tanks is running. Close the game before restoring stock EXE/proxy.")
                if prev_zip.is_file():
                    native_logs.extend(spg.restore_previous(client_path))
                else:
                    if exe_info is not None and exe_info.state != "STOCK":
                        native_logs.append(spg.restore_stock_exe(exe_path))
                    for p in (dll_path, ini_path):
                        if p.is_file():
                            p.unlink()
                            native_logs.append(f"Removed {p.relative_to(client_path)}")
        except Exception as err:
            native_logs.append(f"[WARN] Native restore note: {err}")
            print(f"[WARN] Native restore note: {err}")

    return {"ok": True, "removed_mods": removed_mods, "native_logs": native_logs}


def main() -> None:
    parser = argparse.ArgumentParser(description="WoT Unified V1 Core Builder & Syncer")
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
        res = restore_stock(game_dir, cfg)
        print(f"[STOCK] Removed: {res['removed_mods']}")
        return
    if args.core_only:
        build_unified_core_wotmod(game_dir, cfg, out_dir=DEFAULT_OUT_DIR)
        return
    if args.apply:
        apply_unified(game_dir, cfg, out_dir=DEFAULT_OUT_DIR, build_missing_textures=True, apply_native=True)
        return
    if args.patch_sync:
        apply_unified(game_dir, cfg, out_dir=DEFAULT_OUT_DIR, build_missing_textures=True, apply_native=False)
        return

    parser.print_help()


if __name__ == "__main__":
    main()
