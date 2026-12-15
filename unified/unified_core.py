import shutil as shutil
from textures.scripts.wot_common import CAMOS_WOTMOD as CAMOS_WOTMOD
from textures.scripts.wot_common import CORE_META_ID as CORE_META_ID
from textures.scripts.wot_common import CORE_WOTMOD as CORE_WOTMOD
from textures.scripts.wot_common import SUPERSEDED_WOTMODS as SUPERSEDED_WOTMODS
from textures.scripts.wot_common import VRAM_PROFILES as VRAM_PROFILES
from textures.scripts.wot_common import tank_meta_id as tank_meta_id
from textures.scripts.wot_common import write_wotmod_stored as write_wotmod_stored
from textures.scripts.attachment_textures import ATTACHMENT_WOTMOD as ATTACHMENT_WOTMOD
from textures.scripts.build_mod import BuildCancelled as BuildCancelled
from textures.scripts.build_mod import atomic_copy as atomic_copy
from unified.replay_lab.package import REPLAY_CAM_MOD_ENTRY as REPLAY_CAM_MOD_ENTRY
from unified.replay_lab.package import REPLAY_STUDIO_WOTMOD as REPLAY_STUDIO_WOTMOD
from unified.replay_lab.package import STUDIO_PACKAGE as STUDIO_PACKAGE
from unified.replay_lab.package import STUDIO_SCRIPTS as STUDIO_SCRIPTS
from unified.replay_lab.package import build_camera_studio_wotmod as build_camera_studio_wotmod
from unified.replay_lab.package import camera_studio_package_status as camera_studio_package_status
from unified.replay_lab.package import sync_camera_studio_package as sync_camera_studio_package
import argparse

import sys

from textures.scripts import app_paths
from textures.scripts.wot_discovery import (
    DEFAULT_CONFIG_PATH,
    save_config,
)
from textures.scripts.wot_lock import mutation_lock
from textures.scripts.build_mod import (
    DEFAULT_OUT_DIR,
)


from unified.core.config import (
    REPO_ROOT as REPO_ROOT,
    _SHADOWS_DIR as _SHADOWS_DIR,
    DEFAULT_SHADOWS_CONFIG as DEFAULT_SHADOWS_CONFIG,
    SHADER_MEMBERS as SHADER_MEMBERS,
    SCENERY_SHADOW_MEMBERS as SCENERY_SHADOW_MEMBERS,
    NATIVE_FEATURE_KEYS as NATIVE_FEATURE_KEYS,
    normalize_shadows as normalize_shadows,
    effective_compute_mode as effective_compute_mode,
    ensure_unified_config,
    _emit as _emit,
)
from unified.core.recipe import (
    GARAGE_MOD_ENTRY as GARAGE_MOD_ENTRY,
    _shader_members as _shader_members,
    build_unified_core_wotmod,
    _core_source_fingerprint as _core_source_fingerprint,
    _core_source as _core_source,
    _core_config_signature as _core_config_signature,
)
from unified.core.planner import (
    _provides_particle_shaders as _provides_particle_shaders,
    particle_override_conflicts as particle_override_conflicts,
    _WOTMOD_META_LOCK as _WOTMOD_META_LOCK,
    _WOTMOD_META_CACHE as _WOTMOD_META_CACHE,
    _WOTMOD_META_CACHE_MAX as _WOTMOD_META_CACHE_MAX,
    _wotmod_metadata as _wotmod_metadata,
    core_archive_matches as core_archive_matches,
    _any_native_enabled as _any_native_enabled,
    _cleanup_filename as _cleanup_filename,
    _cached_meta_xml as _cached_meta_xml,
    _package_conflict as _package_conflict,
    _cleanup_package_owned as _cleanup_package_owned,
    _remove_files as _remove_files,
    cleanup_sync_packages as cleanup_sync_packages,
    resolve_albedo_tank_specs as resolve_albedo_tank_specs,
    tank_archive_is_valid_tank_pack as tank_archive_is_valid_tank_pack,
    archive_has_mip_badges as archive_has_mip_badges,
    archive_badges_current as archive_badges_current,
    tank_archive_matches as tank_archive_matches,
    _is_wotgim_tank_archive as _is_wotgim_tank_archive,
    _orphan_tank_archives as _orphan_tank_archives,
    _STALE_TMP_AGE_SEC as _STALE_TMP_AGE_SEC,
    sweep_stale_sync_temps as sweep_stale_sync_temps,
    selected_attachment_ids as selected_attachment_ids,
    _selected_attachment_textures as _selected_attachment_textures,
    resolve_selected_attachment_textures as resolve_selected_attachment_textures,
    attachment_package_status as attachment_package_status,
    sync_attachment_package as sync_attachment_package,
    SyncArchiveFacts as SyncArchiveFacts,
    plan_sync as plan_sync,
    _owned_meta_id as _owned_meta_id,
)
from unified.core.deployer import (
    _client_version_stamp as _client_version_stamp,
    ClientDeploymentTarget as ClientDeploymentTarget,
    apply_native_profile as apply_native_profile,
    apply_unified,
    _VERSION_DIR_CHARS as _VERSION_DIR_CHARS,
    _known_owned_names as _known_owned_names,
    stale_version_packages as stale_version_packages,
    clean_stale_version_packages,
    _proxy_ini_is_generated as _proxy_ini_is_generated,
    _cpu_opt_ini_is_generated as _cpu_opt_ini_is_generated,
    _restore_stock_native_files as _restore_stock_native_files,
    restore_stock,
)
from unified.core.storage import (
    _STORAGE_MIGRATE_KEYS as _STORAGE_MIGRATE_KEYS,
    _MIGRATION_FREE_MARGIN_BYTES as _MIGRATION_FREE_MARGIN_BYTES,
    _is_link_or_junction as _is_link_or_junction,
    _nearest_existing_parent as _nearest_existing_parent,
    migrate_storage_folders as migrate_storage_folders,
    finalize_storage_migration_cleanup as finalize_storage_migration_cleanup,
)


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
