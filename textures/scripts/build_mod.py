from textures.scripts.upscale_runner import ov_upscaler as ov_upscaler
import os
import sys

import shutil
import argparse
import tempfile
import threading
from typing import Callable, Dict, List, Optional, Tuple, Any


from textures.scripts.wot_common import (
    STREAMING_WOTMOD,
    STREAMING_META_ID,
    CAMOS_WOTMOD,
    CAMOS_META_ID,
    LEGACY_WOTMODS,
    OWNED_META_ID_PREFIXES,
    TANK_SPECS,
    VRAM_PROFILES,
    BWNode,
    TYPE_SECTION,
    TYPE_STRING,
    TYPE_INT,
    TYPE_BOOL,
    bw_path_matches,
    decode_packed_xml,
    encode_packed_xml,
    write_wotmod_stored,
    detect_wot_version,
    package_owner_error,
    read_wotmod_meta,
    tank_meta_id,
    tank_package_names,
    validate_wotmod_name,
    wotmod_meta_id,
)
from textures.scripts.wot_lock import mutation_lock, remove_stale_build_temp_files
from textures.scripts.wot_discovery import (
    DEFAULT_AM_MODEL,
    DEFAULT_ANM_MODEL,
    DEFAULT_CONFIG_PATH,
    detect_client_paths,
    load_config,
)





from textures.scripts.dds_pipeline import (
    BuildCancelled as BuildCancelled,
    _check_cancel,
    _emit_progress,
    resolve_active_tank_specs,
    DEFAULT_GAME_DIR,
    DEFAULT_MOD_REPO_DIR as DEFAULT_MOD_REPO_DIR,
    DEFAULT_OUT_DIR,
    DEFAULT_SRC_TEXTURES_DIR as DEFAULT_SRC_TEXTURES_DIR,
    DEFAULT_TEXCONV as DEFAULT_TEXCONV,
    DEFAULT_REALESRGAN as DEFAULT_REALESRGAN,
    DEFAULT_CACHE_DIR as DEFAULT_CACHE_DIR,
    MIP_MARKER_REGIONS as MIP_MARKER_REGIONS,
    DEFAULT_AM_MARKER_REGIONS as DEFAULT_AM_MARKER_REGIONS,
    CAMO_MARKER_REGIONS as CAMO_MARKER_REGIONS,
    MIP_BADGE_STYLES as MIP_BADGE_STYLES,
    BADGE_RULES_TAG as BADGE_RULES_TAG,
    _find_bold_font as _find_bold_font,
    _format_dim_token as _format_dim_token,
    _compute_mip_badge_tag as _compute_mip_badge_tag,
    stamp_mip_badges as stamp_mip_badges,
    stamp_camo_mip_badges as stamp_camo_mip_badges,
    _normalize_dxt5nm as _normalize_dxt5nm,
    _resize_rgba_unpremultiplied as _resize_rgba_unpremultiplied,
    _extract_pkg_dds_as_rgba as _extract_pkg_dds_as_rgba,
    _decode_dds_as_rgba as _decode_dds_as_rgba,
    _find_custom_override as _find_custom_override,
    _texconv_encode as _texconv_encode,
    _resolve_worker_count as _resolve_worker_count,
    plan_vanilla_sd_reuse as plan_vanilla_sd_reuse,
    _read_vanilla_sd as _read_vanilla_sd,
    replace_owned_package,
)
from textures.scripts.upscale_runner import (
    _NCNN_LOCK as _NCNN_LOCK,
    _has_realesrgan_model as _has_realesrgan_model,
    _has_ai_model as _has_ai_model,
    _run_realesrgan_rgb as _run_realesrgan_rgb,
    _run_realesrgan_rgb_tileable as _run_realesrgan_rgb_tileable,
    _has_openvino_gpu as _has_openvino_gpu,
    _has_non_intel_openvino_gpu as _has_non_intel_openvino_gpu,
    _has_openvino_npu as _has_openvino_npu,
    effective_texture_compute_mode as effective_texture_compute_mode,
    _should_use_openvino as _should_use_openvino,
    _run_ncnn_locked as _run_ncnn_locked,
    OV_TILE_PAD as OV_TILE_PAD,
    _OV_INFLIGHT_LOCK as _OV_INFLIGHT_LOCK,
    _OV_INFLIGHT as _OV_INFLIGHT,
    _upscale_rgb as _upscale_rgb,
)
from textures.scripts.tank_packer import (
    _tank_source_digest as _tank_source_digest,
    _model_artifact_identity as _model_artifact_identity,
    _legacy_tank_model_identity as _legacy_tank_model_identity,
    _model_file_sha256 as _model_file_sha256,
    _tank_model_identity as _tank_model_identity,
    tank_cache_path as tank_cache_path,
    migrate_legacy_tank_cache as migrate_legacy_tank_cache,
    find_tank_cache_path as find_tank_cache_path,
    _tank_package_index as _tank_package_index,
    tank_recipe_digest as tank_recipe_digest,
    _save_cache_png as _save_cache_png,
    get_source_rgba as get_source_rgba,
    build_texture_wotmod,
)
from textures.scripts.camo_packer import (
    _camo_mask_model as _camo_mask_model,
    camo_cache_model as camo_cache_model,
    get_camo_rgba as get_camo_rgba,
    build_camos_wotmod,
)


def build_streaming_wotmod(
    game_dir: str = DEFAULT_GAME_DIR,
    out_path: str = os.path.join(DEFAULT_OUT_DIR, STREAMING_WOTMOD),
    profile: str = "enthusiast",
    mods_dir: Optional[str] = None,
    tank_specs: Optional[Dict[str, Dict[str, Any]]] = None,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> str:
    """Builds zzz_wotgim_streaming.wotmod with PackedSection binary XMLs for active tanks.

    Packages res/system/data/texture_detail_levels.xml (auto-merged with any installed .wotmod
    such as zz_eu_visual_optimizations.wotmod), res/streaming_config.xml, and res/engine_config.xml.
    """
    import zipfile

    _check_cancel(cancel_event)
    if profile not in VRAM_PROFILES:
        raise ValueError(f"Unknown VRAM profile: {profile}. Expected one of {list(VRAM_PROFILES.keys())}")
    if mods_dir is None:
        mods_dir = os.path.join(game_dir, "mods", detect_wot_version(game_dir))
    active_specs = tank_specs if tank_specs is not None else TANK_SPECS
    vram = VRAM_PROFILES[profile]

    _emit_progress(progress_cb, {"phase": "streaming", "current": 0, "total": 4, "message": f"Building {STREAMING_WOTMOD} ({profile})"})
    print(f"\n[BUILD] Generating {out_path} (profile={profile}, tanks={len(active_specs)})...")

    # 1. streaming_config.xml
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
    packed_streaming = encode_packed_xml(s_node)

    # 2. engine_config.xml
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
    packed_engine = encode_packed_xml(e_node)

    # 3. texture_detail_levels.xml (auto-merge from installed mods or fallback to misc.pkg)
    _check_cancel(cancel_event)
    _emit_progress(progress_cb, {"phase": "streaming", "current": 2, "total": 4, "message": "Merging texture_detail_levels.xml"})
    tdl_node: Optional[BWNode] = None
    if mods_dir and os.path.isdir(mods_dir):
        own_packages = {
            STREAMING_WOTMOD,
            CAMOS_WOTMOD,
            *LEGACY_WOTMODS,
            *(spec["wotmod"] for spec in TANK_SPECS.values()),
            *(spec["wotmod"] for spec in active_specs.values()),
        }
        tdl_candidates: List[Tuple[str, bytes]] = []
        for fname in sorted(os.listdir(mods_dir)):
            if not fname.lower().endswith(".wotmod") or fname in own_packages:
                continue
            fpath = os.path.join(mods_dir, fname)
            if not os.path.isfile(fpath):
                continue
            try:
                with zipfile.ZipFile(fpath, "r") as zf_mod:
                    if "res/system/data/texture_detail_levels.xml" in zf_mod.namelist():
                        tdl_candidates.append((fname, zf_mod.read("res/system/data/texture_detail_levels.xml")))
            except (zipfile.BadZipFile, OSError):
                continue

        if len(tdl_candidates) == 1:
            base_name_mod, raw_tdl = tdl_candidates[0]
            tdl_node = decode_packed_xml(raw_tdl)
            print(f"  [XML] Using base texture_detail_levels from {base_name_mod}")
        elif len(tdl_candidates) > 1:
            base_name_mod, raw_tdl = tdl_candidates[-1]
            tdl_node = decode_packed_xml(raw_tdl)
            found_names = ", ".join(name for name, _ in tdl_candidates)
            print(f"  [WARN] Multiple base texture_detail_levels.xml found ({found_names}); using {base_name_mod}")

    if tdl_node is None:
        misc_pkg = os.path.join(game_dir, "res", "packages", "misc.pkg")
        with zipfile.ZipFile(misc_pkg, "r") as zf_misc:
            tdl_node = decode_packed_xml(zf_misc.read("system/data/texture_detail_levels.xml"))

    def make_rule(pattern: str, allow_split: bool, lod_mode: int, category: Optional[str] = None, priority: Optional[int] = None) -> BWNode:
        rule = BWNode("rule", TYPE_SECTION)
        rule.children.append(BWNode("allowSplit", TYPE_BOOL, allow_split))
        if category is not None:
            rule.children.append(BWNode("category", TYPE_STRING, category))
        rule.children.append(BWNode("lodMode", TYPE_INT, lod_mode))
        if priority is not None:
            rule.children.append(BWNode("streamingPriority", TYPE_INT, priority))
        rule.children.append(BWNode("pattern", TYPE_STRING, pattern))
        return rule

    v_dir = next((c for c in tdl_node.children if c.name == "directory" and bw_path_matches(c, "vehicles")), None)
    if not v_dir:
        raise RuntimeError("Could not find <directory><path>vehicles in texture_detail_levels.xml")

    # For every active tank: find or create nation directory, then add tank rules
    for tank_key, spec in active_specs.items():
        _check_cancel(cancel_event)
        nation = spec["nation"]
        vdir = spec["vehicle_dir"]

        nation_node = next((c for c in v_dir.children if c.name == "directory" and bw_path_matches(c, nation)), None)
        if not nation_node:
            nation_node = BWNode("directory", TYPE_SECTION)
            nation_node.children.append(BWNode("path", TYPE_STRING, nation))
            v_dir.children.append(nation_node)
            print(f"  [XML] Created missing nation directory <path>{nation}</path> under vehicles")

        # Remove any existing directory matching vehicle_dir under nation
        nation_node.children = [c for c in nation_node.children if not (c.name == "directory" and bw_path_matches(c, vdir))]

        # Add vehicle directory with streaming catch-all .* FIRST, followed by non-split exclusions
        tank_node = BWNode("directory", TYPE_SECTION)
        tank_node.children.append(BWNode("path", TYPE_STRING, vdir))
        tank_node.children.append(make_rule(".*", allow_split=True, lod_mode=0, category="tanks", priority=100))
        tank_node.children.append(make_rule(r".*_HangarShadowMap\.dds$", allow_split=False, lod_mode=0))
        tank_node.children.append(make_rule(r".*_ID\.dds$", allow_split=False, lod_mode=0))
        tank_node.children.append(make_rule(r".*_T2DA\.dds$", allow_split=False, lod_mode=0))
        nation_node.children.append(tank_node)
        print(f"  [XML] Registered streaming rules for {nation}/{vdir}")

    packed_tdl = encode_packed_xml(tdl_node)

    # 4. Package into .wotmod
    _check_cancel(cancel_event)
    _emit_progress(progress_cb, {"phase": "streaming", "current": 3, "total": 4, "message": f"Writing {STREAMING_WOTMOD}"})
    entries = {
        "res/system/data/texture_detail_levels.xml": packed_tdl,
        "res/streaming_config.xml": packed_streaming,
        "res/engine_config.xml": packed_engine,
    }
    tank_names = ", ".join(spec.get("display_name", spec["vehicle_dir"]) for spec in active_specs.values())
    folder = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(folder, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as work_dir:
        staged = os.path.join(work_dir, STREAMING_WOTMOD)
        sz = write_wotmod_stored(staged, entries, meta={
            "id": STREAMING_META_ID,
            "version": "1.2.0",
            "name": "Tank 4K Streaming Config",
            "description": f"4K texture streaming and detail-level rules for {tank_names or 'configured tanks'}.",
        })
        _check_cancel(cancel_event)
        replace_owned_package(staged, out_path, STREAMING_META_ID)
    _emit_progress(progress_cb, {"phase": "streaming", "current": 4, "total": 4, "message": f"Built {STREAMING_WOTMOD}"})
    print(f"[OK] Wrote {out_path} ({sz} bytes, ZIP_STORED)")
    return out_path

# ==============================================================================
# Texture Processing Helpers & Real-ESRGAN
# ==============================================================================

def _ensure_game_closed() -> None:
    from shadows import profile_apply

    profile_apply.ensure_game_closed()


def atomic_copy(src: str, dst: str, *, cancel_event: Optional[threading.Event] = None,
                publish: Optional[Callable[[str, str], None]] = None) -> None:
    """Copy src over dst through a flushed temp file in dst's folder, creating that folder if needed."""
    dst_dir = os.path.dirname(os.path.abspath(dst))
    os.makedirs(dst_dir, exist_ok=True)
    fd, tmp_dst = tempfile.mkstemp(prefix=".sync_", suffix=".tmp", dir=dst_dir)
    os.close(fd)
    try:
        shutil.copyfile(src, tmp_dst)
        # Flush before the rename so a crash can't leave a renamed but truncated package.
        with open(tmp_dst, "rb+") as handle:
            handle.flush()
            os.fsync(handle.fileno())
        _check_cancel(cancel_event)
        (publish or os.replace)(tmp_dst, dst)
    finally:
        if os.path.exists(tmp_dst):
            try:
                os.unlink(tmp_dst)
            except OSError:
                pass


def remove_owned_package(directory: str, name: str, meta_id: Optional[str] = None) -> bool:
    """Delete directory/name only if its meta.xml id is `meta_id` (or any WOT G.I.M id when None)."""
    path = os.path.join(directory, validate_wotmod_name(name))
    if os.path.islink(path) or not os.path.isfile(path):
        return False
    found = wotmod_meta_id(read_wotmod_meta(path)) or ""
    owned = found == meta_id if meta_id is not None else found.startswith(OWNED_META_ID_PREFIXES)
    if not owned:
        print(f"[KEEP] {path} isn't provably a WOT G.I.M package; left in place")
        return False
    os.remove(path)
    print(f"[CLEANUP] Removed {path}")
    return True


def clean_legacy_wotmods(target_dir: str) -> List[str]:
    """Removes legacy 8K .wotmod files that carry a WOT G.I.M package id."""
    removed: List[str] = []
    if not os.path.isdir(target_dir):
        return removed
    for legacy_name in LEGACY_WOTMODS:
        try:
            if remove_owned_package(target_dir, legacy_name):
                removed.append(legacy_name)
        except OSError as err:
            print(f"[WARN] Could not remove legacy file {os.path.join(target_dir, legacy_name)}: {err}")
    return removed


def _sync_wotmod(
    src_path: str,
    wotmod_name: str,
    out_dir: str,
    no_sync: bool,
    mods_dir: str,
    cancel_event: Optional[threading.Event] = None,
    *,
    meta_id: str,
    prune_legacy: bool = True,
) -> bool:
    """Publishes a built .wotmod into the client mods folder (creating it) unless disabled.

    Never replaces a package whose meta.xml id isn't `meta_id`. Returns True when copied.
    """
    if no_sync or not mods_dir or (
            os.path.normcase(os.path.abspath(out_dir)) == os.path.normcase(os.path.abspath(mods_dir))):
        return False
    _check_cancel(cancel_event)
    dest = os.path.join(mods_dir, validate_wotmod_name(wotmod_name))
    conflict = package_owner_error(dest, meta_id)
    if conflict:
        raise ValueError(conflict)

    def publish(staged: str, target: str) -> None:
        if wotmod_meta_id(read_wotmod_meta(staged)) != meta_id:
            raise ValueError(f"{src_path} isn't the expected WOT G.I.M package")
        replace_owned_package(staged, target, meta_id)

    atomic_copy(src_path, dest, cancel_event=cancel_event, publish=publish)
    if prune_legacy:
        clean_legacy_wotmods(mods_dir)
    print(f"[SYNC] Synced to {dest}")
    return True


def patch_sync(
    game_dir: str,
    config: Dict[str, Any],
    out_dir: str = DEFAULT_OUT_DIR,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Detects active WoT patch via paths.xml, rebuilds streaming wotmod, builds only missing enabled wotmods,
    syncs all enabled wotmods to mods/<ver>/, and removes legacy & disabled managed wotmods."""
    _check_cancel(cancel_event)
    client_info = detect_client_paths(game_dir)
    if not client_info.get("valid") or not client_info.get("mods_dir"):
        raise RuntimeError(f"Invalid World of Tanks client directory: {game_dir}")

    mods_dir = client_info["mods_dir"]
    version = client_info["version"]
    active_specs = resolve_active_tank_specs(config, game_dir, include_disabled=False)
    profile = config.get("profile", "enthusiast")
    am_model = config.get("am_model", DEFAULT_AM_MODEL)
    anm_model = config.get("anm_model", DEFAULT_ANM_MODEL)
    gpu_id = int(config.get("gpu_id", 0))
    include_camos = bool(config.get("include_camos", True))
    mark_badges = bool(config.get("mark_badges", False))
    enabled_wotmods = {STREAMING_WOTMOD: STREAMING_META_ID}
    enabled_wotmods.update((spec["wotmod"], tank_meta_id(t_key)) for t_key, spec in active_specs.items())
    if include_camos:
        enabled_wotmods[CAMOS_WOTMOD] = CAMOS_META_ID
    # A foreign package in the way stops the sync before anything is built or changed.
    for w_name, meta_id in enabled_wotmods.items():
        conflict = package_owner_error(os.path.join(mods_dir, w_name), meta_id)
        if conflict:
            raise ValueError(conflict)
    _ensure_game_closed()
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(mods_dir, exist_ok=True)

    built: List[str] = []
    synced: List[str] = []
    removed: List[str] = []

    print(f"\n[PATCH SYNC] Target WoT v{version} ({mods_dir})")
    _emit_progress(progress_cb, {"phase": "patch_sync", "current": 0, "total": 4, "message": f"Syncing for WoT v{version}"})

    # 1. Always rebuild streaming wotmod against active patch & companion mods
    s_out = os.path.join(out_dir, STREAMING_WOTMOD)
    build_streaming_wotmod(
        game_dir=game_dir,
        out_path=s_out,
        profile=profile,
        mods_dir=mods_dir,
        tank_specs=active_specs,
        progress_cb=progress_cb,
        cancel_event=cancel_event,
    )
    built.append(STREAMING_WOTMOD)

    # 2. Ensure all enabled tank .wotmods exist in out_dir (build only missing ones)
    for t_key, spec in active_specs.items():
        _check_cancel(cancel_event)
        w_name = spec["wotmod"]
        w_path = os.path.join(out_dir, w_name)
        if not os.path.isfile(w_path):
            print(f"[PATCH SYNC] Missing {w_name} in {out_dir}; building...")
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
            )
            built.append(w_name)

    if include_camos:
        _check_cancel(cancel_event)
        c_path = os.path.join(out_dir, CAMOS_WOTMOD)
        if not os.path.isfile(c_path):
            print(f"[PATCH SYNC] Missing {CAMOS_WOTMOD} in {out_dir}; building...")
            build_camos_wotmod(
                game_dir=game_dir,
                out_dir=out_dir,
                use_ai=True,
                rebuild_cache=False,
                am_model=am_model,
                gpu_id=gpu_id,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
            )
            built.append(CAMOS_WOTMOD)

    # 3. Copy enabled wotmods to mods/<ver>/
    _check_cancel(cancel_event)
    _emit_progress(progress_cb, {"phase": "patch_sync", "current": 2, "total": 4, "message": f"Copying mods to {mods_dir}"})
    for w_name, meta_id in enabled_wotmods.items():
        _ensure_game_closed()
        if _sync_wotmod(os.path.join(out_dir, w_name), w_name, out_dir, False, mods_dir, cancel_event,
                        meta_id=meta_id, prune_legacy=False):
            synced.append(w_name)

    # 4. Remove legacy and disabled managed wotmods from mods/<ver>/, but only provably ours
    _check_cancel(cancel_event)
    _emit_progress(progress_cb, {"phase": "patch_sync", "current": 3, "total": 4, "message": "Cleaning legacy & disabled mods"})
    _ensure_game_closed()
    clean_legacy_wotmods(out_dir)
    package_names = tank_package_names(config.get("tanks", []))
    retired: Dict[str, Optional[str]] = dict.fromkeys(LEGACY_WOTMODS)
    for entry in config.get("tanks", []):
        if not entry.get("enabled", True) and entry.get("key") in package_names:
            retired[package_names[entry["key"]]] = tank_meta_id(entry["key"])
    if not include_camos:
        retired[CAMOS_WOTMOD] = CAMOS_META_ID
    enabled_low = {name.casefold() for name in enabled_wotmods}

    for w_name, meta_id in sorted(retired.items()):
        if w_name.casefold() in enabled_low:
            continue
        try:
            if remove_owned_package(mods_dir, w_name, meta_id):
                removed.append(w_name)
        except OSError as err:
            print(f"[WARN] Could not remove {os.path.join(mods_dir, w_name)}: {err}")

    _emit_progress(progress_cb, {"phase": "patch_sync", "current": 4, "total": 4, "message": f"Patch sync complete (v{version})"})
    return {
        "ok": True,
        "version": version,
        "mods_dir": mods_dir,
        "built": built,
        "synced": synced,
        "removed": removed,
    }


def main():
    parser = argparse.ArgumentParser(description="World of Tanks 4K Mod Suite Unified Builder")
    parser.add_argument("--all", action="store_true", help="Build streaming, tank texture, and camo wotmods")
    parser.add_argument("--streaming", action="store_true", help=f"Build {STREAMING_WOTMOD}")
    parser.add_argument("--textures", action="store_true", help="Build texture wotmod(s)")
    parser.add_argument("--patch-sync", action="store_true", help="Rebuild streaming mod, build missing enabled mods, and sync to active WoT patch")
    parser.add_argument("--config", default=None, help=f"Path to config.json (default: {DEFAULT_CONFIG_PATH})")
    parser.add_argument(
        "--tank",
        default="all",
        help="Specify tank key, 'camos', or 'all' to build textures for (default: all)",
    )
    parser.add_argument("--mark", action="store_true", help="Stamp MIP level resolution badges (default: clean unmarked)")
    parser.add_argument("--no-ai", action="store_true", help="Disable Real-ESRGAN and fall back to Lanczos")
    parser.add_argument("--rebuild-cache", action="store_true", help="Ignore existing AI upscaled PNG cache")
    parser.add_argument("--am-model", default=None, help=f"Upscale model for _AM albedo textures (default: {DEFAULT_AM_MODEL})")
    parser.add_argument("--anm-model", default=None, help=f"Upscale model for _ANM normal textures (default: {DEFAULT_ANM_MODEL})")
    parser.add_argument("--gpu-id", type=int, default=None, help="Vulkan GPU device index for Real-ESRGAN (default: from config or 0)")
    parser.add_argument("--game-dir", default=None, help="World of Tanks game installation directory")
    parser.add_argument("--out-dir", default=DEFAULT_OUT_DIR, help="Directory to save generated .wotmod files")
    parser.add_argument("--no-sync", action="store_true", help="Do not copy output wotmods to game client directory")
    parser.add_argument("--all-cores", action="store_true", help="Use all CPU cores instead of pinning workers to E-cores")
    parser.add_argument("--no-npu", action="store_true", help="Disable OpenVINO NPU/iGPU upscaling and use NCNN Vulkan")
    parser.add_argument(
        "--compute-mode",
        choices=["gpu+npu", "npu", "gpu"],
        default="gpu+npu",
        help="OpenVINO compute target for AI upscaling (default: gpu+npu)",
    )
    parser.add_argument("--workers", type=int, default=0, help="Number of CPU worker threads (0 = auto)")
    parser.add_argument(
        "--profile",
        choices=["enthusiast", "midrange"],
        default=None,
        help="VRAM streaming budget profile (default: from config or enthusiast)",
    )
    args = parser.parse_args()

    e_cores_only = not args.all_cores
    use_npu = not args.no_npu
    compute_mode = args.compute_mode
    cpu_workers = max(0, args.workers)

    if not (args.all or args.streaming or args.textures or args.patch_sync):
        parser.print_help()
        sys.exit(1)
    if args.patch_sync and args.no_sync:
        parser.error("--patch-sync installs into the game, so it can't be used with --no-sync")

    cfg_path = args.config or DEFAULT_CONFIG_PATH
    config = load_config(cfg_path) if (args.config or os.path.isfile(cfg_path)) else None

    game_dir = args.game_dir or (config.get("game_dir") if config else None) or DEFAULT_GAME_DIR
    profile = args.profile or (config.get("profile") if config else None) or "enthusiast"
    am_model = args.am_model or (config.get("am_model") if config else None) or DEFAULT_AM_MODEL
    anm_model = args.anm_model or (config.get("anm_model") if config else None) or DEFAULT_ANM_MODEL
    gpu_id = args.gpu_id if args.gpu_id is not None else int(config.get("gpu_id", 0) if config else 0)
    mark_badges = args.mark or (bool(config.get("mark_badges", False)) if config and not args.mark else False)

    with mutation_lock(game_dir, args.out_dir):
        remove_stale_build_temp_files(args.out_dir)
        if args.patch_sync:
            cfg_for_sync = config if config is not None else load_config(cfg_path)
            cfg_for_sync["game_dir"] = game_dir
            cfg_for_sync["profile"] = profile
            cfg_for_sync["am_model"] = am_model
            cfg_for_sync["anm_model"] = anm_model
            cfg_for_sync["gpu_id"] = gpu_id
            patch_sync(game_dir=game_dir, config=cfg_for_sync, out_dir=args.out_dir)
            print("\n[SUCCESS] Patch sync completed successfully.")
            return

        client_info = detect_client_paths(game_dir)
        mods_dir = client_info["mods_dir"] if client_info.get("mods_dir") else os.path.join(game_dir, "mods", detect_wot_version(game_dir))
        active_specs = resolve_active_tank_specs(config, game_dir, include_disabled=False)
        all_specs = resolve_active_tank_specs(config, game_dir, include_disabled=True)

        os.makedirs(args.out_dir, exist_ok=True)
        clean_legacy_wotmods(args.out_dir)

        def sync(src: str, name: str, meta_id: str) -> None:
            if not args.no_sync:
                _ensure_game_closed()
            _sync_wotmod(src, name, args.out_dir, args.no_sync, mods_dir=mods_dir, meta_id=meta_id)

        if args.all or args.streaming:
            s_out = os.path.join(args.out_dir, STREAMING_WOTMOD)
            build_streaming_wotmod(
                game_dir=game_dir,
                out_path=s_out,
                profile=profile,
                mods_dir=mods_dir,
                tank_specs=active_specs,
            )
            sync(s_out, STREAMING_WOTMOD, STREAMING_META_ID)

        if args.all or args.textures:
            include_camos = bool(config.get("include_camos", True)) if config else True
            if args.tank == "all":
                tanks_to_build = list(active_specs.keys())
                build_camos = include_camos
            elif args.tank == "camos":
                tanks_to_build = []
                build_camos = True
            else:
                if args.tank not in all_specs:
                    raise SystemExit(f"Unknown tank key: {args.tank}. Available: {', '.join(sorted(all_specs.keys()))}")
                tanks_to_build = [args.tank]
                build_camos = False

            for t_key in tanks_to_build:
                spec = all_specs[t_key]
                t_out = build_texture_wotmod(
                    tank_key=t_key,
                    game_dir=game_dir,
                    out_dir=args.out_dir,
                    use_ai=not args.no_ai,
                    mark_badges=mark_badges,
                    rebuild_cache=args.rebuild_cache,
                    am_model=am_model,
                    anm_model=anm_model,
                    gpu_id=gpu_id,
                    tank_spec=spec,
                    e_cores_only=e_cores_only,
                    use_npu=use_npu,
                    compute_mode=compute_mode,
                    cpu_workers=cpu_workers,
                )
                sync(t_out, spec["wotmod"], tank_meta_id(t_key))

            if build_camos:
                c_out = build_camos_wotmod(
                    game_dir=game_dir,
                    out_dir=args.out_dir,
                    use_ai=not args.no_ai,
                    rebuild_cache=args.rebuild_cache,
                    am_model=am_model,
                    gpu_id=gpu_id,
                    e_cores_only=e_cores_only,
                    use_npu=use_npu,
                    compute_mode=compute_mode,
                    cpu_workers=cpu_workers,
                )
                sync(c_out, CAMOS_WOTMOD, CAMOS_META_ID)

        print("\n[SUCCESS] Build operations completed successfully.")


if __name__ == "__main__":
    main()
