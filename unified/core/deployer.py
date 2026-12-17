
import tempfile
import os
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from unified import game_data_cache
from textures.scripts.wot_common import (
    CAMOS_META_ID,
    CAMOS_WOTMOD,
    CORE_META_ID,
    CORE_WOTMOD,
    SUPERSEDED_WOTMODS,
    tank_meta_id,
    tank_wotmod_name,
)
from textures.scripts.wot_discovery import (
    DEFAULT_AM_MODEL,
    DEFAULT_ANM_MODEL,
    detect_client_paths,
    effective_attachment_scale,
    effective_camo_scale,
    resolve_camo_specs,
    selected_camo_paths,
)
from textures.scripts.attachment_textures import (
    ATTACHMENT_WOTMOD,
    build_attachment_wotmod,
    is_attachment_archive,
)
from textures.scripts.verify_mod import sha256_file
from textures.scripts.build_mod import (
    BuildCancelled,
    DEFAULT_OUT_DIR,
    _sync_wotmod,
    build_camos_wotmod,
    build_texture_wotmod,
)

from unified.replay_lab.package import (
    REPLAY_STUDIO_WOTMOD,
    build_camera_studio_wotmod,
    is_camera_studio_archive,
    sync_camera_studio_package,
)

from unified.core.config import (
    normalize_shadows,
    effective_compute_mode,
)
from unified.core.recipe import (
    build_unified_core_wotmod,
)
from unified.core.planner import (
    _any_native_enabled,
    _cleanup_filename,
    cleanup_sync_packages,
    resolve_albedo_tank_specs,
    _is_wotgim_tank_archive,
    _orphan_tank_archives,
    sweep_stale_sync_temps,
    selected_attachment_ids,
    resolve_selected_attachment_textures,
    sync_attachment_package,
    plan_sync,
    _owned_meta_id,
)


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
            from shadows import profile_apply as spg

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
    from shadows import profile_apply as spg

    shadows = normalize_shadows(config.get("shadows"))
    client_info = detect_client_paths(game_dir)
    if not client_info.get("valid") or not client_info.get("mods_dir"):
        raise RuntimeError(f"Invalid World of Tanks client directory: {game_dir}")
    if not _any_native_enabled(shadows):
        dll = Path(game_dir) / spg.DLL_REL_PATH
        cpu_dll = Path(game_dir) / spg.CPU_OPT_DLL_REL_PATH
        exe = Path(game_dir) / spg.EXE_REL_PATH
        known_patch = exe.is_file() and spg.inspect_exe_binary(exe).state in (
            "PATCHED", "SHADOWS_ONLY", "CASTER_ONLY", "VISUALS_ONLY")
        if (not known_patch
                and not (dll.is_file() and spg.proxy_artifact_status(dll)[1])
                and not (cpu_dll.is_file() and spg.cpu_opt_artifact_status(cpu_dll)[1])):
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
        scenery_distance_detail=bool(shadows.get("sharp_scenery_shadows", False)),
        own_tank_sss=bool(shadows.get("own_tank_sss", False)),
        cpu_opt=bool(shadows.get("cpu_opt", False)),
        log_level=1 if shadows.get("diagnostic_logs", True) else 0,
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

    def sync_to_mods(name: str, path: str, meta_id: str) -> None:
        if os.path.isfile(path):
            deployment.require_current(game_closed=True)
            if _sync_wotmod(path, name, out_dir, False, mods_dir, cancel_event, meta_id=meta_id, prune_legacy=False):
                synced.append(name)

    plan = plan_sync(game_dir, out_dir, config)
    for error in (plan["attachments_error"], plan.get("replay_studio_error"), *plan.get("package_errors", ())):
        if error:
            raise ValueError(error)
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
        sync_to_mods(CORE_WOTMOD, core_path, CORE_META_ID)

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
            sync_to_mods(w_name, w_path, tank_meta_id(t_key))

    for t_key in plan["tanks_sync"]:
        spec = active_specs[t_key]
        w_name = spec["wotmod"]
        w_path = os.path.join(out_dir, w_name)
        sync_to_mods(w_name, w_path, tank_meta_id(t_key))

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
            sync_to_mods(CAMOS_WOTMOD, c_path, CAMOS_META_ID)

    if plan["attachments_action"] in ("build", "sync"):
        attachment_path = Path(out_dir) / ATTACHMENT_WOTMOD
        if plan["attachments_action"] == "build" and build_missing_textures:
            assets = resolve_selected_attachment_textures(game_dir, selected_attachment_ids(config))
            attachment_path = build_attachment_wotmod(
                game_dir, out_dir, assets, compute_mode=effective_compute_mode(compute_mode, use_npu),
                e_cores_only=e_cores_only, progress_cb=progress_cb, cancel_event=cancel_event, gpu_id=gpu_id,
                scale=effective_attachment_scale(config),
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


_VERSION_DIR_CHARS = set("0123456789.")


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
        from shadows import profile_apply as spg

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


def _ini_structure(text: str) -> tuple[set[str], set[str]]:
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


def _proxy_ini_is_generated(spg: Any, ini_path: Path) -> bool:
    """True when the ini only holds our proxy's [ShadowProxy] keys.

    Comments, key order and values are ignored: inis written by older proxy templates
    differ in comments and key placement but are still ours. A foreign section or key
    means someone else's file, which is preserved.
    """
    try:
        with tempfile.TemporaryDirectory(prefix="wotgim-ini-") as tmp:
            reference = Path(tmp) / "eu_shadow_proxy.ini"
            spg.save_ini(reference, spg.ProxySettings())
            _, known_keys = _ini_structure(reference.read_text(encoding="utf-8"))
        sections, keys = _ini_structure(ini_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    return sections == {"shadowproxy"} and bool(keys) and keys <= known_keys | spg.RETIRED_INI_KEYS


def _cpu_opt_ini_is_generated(spg: Any, ini_path: Path) -> bool:
    """True when the ini only holds our CPU optimizer's [CpuOpt] keys."""
    try:
        sections, keys = _ini_structure(ini_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    return sections == {"cpuopt"} and bool(keys) and keys <= spg.CPU_OPT_INI_KEYS


def _restore_stock_native_files(spg: Any, client_path: Path, native_logs: List[str], errors: List[str]) -> None:
    """Return WorldOfTanks.exe to verified stock bytes and remove our own native DLL/INI files.

    The EXE is restored on a staged copy and only swapped in once it hashes to stock.
    Proxy and CPU-optimizer files are removed only when they are verifiably ours.
    """
    exe_path = client_path / "win64" / "WorldOfTanks.exe"
    dll_path = client_path / "win64" / "d3d11.dll"
    ini_path = client_path / "win64" / "eu_shadow_proxy.ini"
    cpu_dll_path = client_path / spg.CPU_OPT_DLL_REL_PATH
    cpu_ini_path = client_path / spg.CPU_OPT_INI_REL_PATH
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
        for path, is_ours in (
            (dll_path, lambda p: spg.proxy_artifact_status(p)[1]),
            (ini_path, lambda p: _proxy_ini_is_generated(spg, p)),
            (cpu_dll_path, lambda p: spg.cpu_opt_artifact_status(p)[1]),
            (cpu_ini_path, lambda p: _cpu_opt_ini_is_generated(spg, p)),
        ):
            if path.is_file():
                if is_ours(path):
                    spg.ensure_game_closed()
                    path.unlink()
                    native_logs.append(f"Removed {path.relative_to(client_path)}")
                else:
                    errors.append(f"Preserved unowned native file: {path}")
    except Exception as err:
        errors.append(f"Native restore: {err}")


def restore_stock(game_dir: str, config: Dict[str, Any], out_dir: str = DEFAULT_OUT_DIR) -> Dict[str, Any]:
    """Restore known-owned files and report any preserved or failed changes."""
    from shadows import profile_apply as spg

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
        if not _cleanup_filename(name):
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
            same_path = installed.resolve() == local.resolve()
            matches_local = (not same_path) and local.is_file() and sha256_file(str(installed)) == sha256_file(str(local))
            owned_by_meta = (
                (same_path or not local.is_file())
                and name in (CORE_WOTMOD, CAMOS_WOTMOD, *SUPERSEDED_WOTMODS)
                and _owned_meta_id(str(installed)) is True
            )
            if not matches_local and not owned_by_meta:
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
            for path in (spg.DLL_REL_PATH, spg.INI_REL_PATH,
                         spg.CPU_OPT_DLL_REL_PATH, spg.CPU_OPT_INI_REL_PATH,
                         spg.MOD_REL_PATH,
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
