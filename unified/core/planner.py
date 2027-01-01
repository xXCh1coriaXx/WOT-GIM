
import os
import stat
import threading
import time
import zipfile
import zlib
from collections import OrderedDict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from unified.types import ApplyPlan
from typing import Any, Sequence

from unified import game_data_cache
from textures.scripts import app_paths
from textures.scripts.wot_common import (
    CAMOS_META_ID,
    CAMOS_WOTMOD,
    CORE_META_ID,
    CORE_WOTMOD,
    OWNED_META_ID_PREFIXES,
    SUPERSEDED_WOTMODS,
    package_owner_error,
    tank_meta_id,
    tank_package_names,
    validate_wotmod_name,
    wotmod_meta_id,
)
from textures.scripts.wot_discovery import (
    DEFAULT_AM_MODEL,
    DEFAULT_ANM_MODEL,
    batch_discovery_cache,
    camo_archive_matches,
    detect_client_paths,
    effective_attachment_scale,
    effective_camo_scale,
    is_excluded_tank_texture,
    resolve_camo_specs,
    selected_camo_paths,
)
from textures.scripts.attachment_textures import (
    ATTACHMENT_WOTMOD,
    attachment_archive_matches,
    is_attachment_archive,
)
from textures.scripts.verify_mod import batch_sha256_cache, sha256_file
from textures.scripts.build_mod import (
    BADGE_RULES_TAG,
    tank_recipe_digest,
    resolve_active_tank_specs,
)

from unified.garage_sync.attachments import resolve_attachment_assets
from unified.replay_lab.package import (
    REPLAY_STUDIO_WOTMOD,
    camera_studio_package_status,
    is_camera_studio_archive,
)

from unified.core.config import (
    _SHADOWS_DIR,
    SHADER_MEMBERS,
    NATIVE_FEATURE_KEYS,
    normalize_shadows,
)
from unified.core.recipe import (
    _core_config_signature,
)


@lru_cache(maxsize=64)
def _provides_particle_shaders(path: str, size: int, mtime_ns: int) -> bool:
    resources = {f"res/{member}" for member in SHADER_MEMBERS["particle_optimization"]}
    try:
        with zipfile.ZipFile(path) as archive:
            return bool(resources & {item.replace("\\", "/").casefold() for item in archive.namelist()})
    except (OSError, zipfile.BadZipFile):
        return False


def particle_override_conflicts(mods_dir: str) -> list[str]:
    """Other packages or loose files that also replace the particle shaders, such as standalone V1/V2/V3 builds."""
    found: list[str] = []
    if not mods_dir:
        return found
    mods_dir = os.path.normpath(mods_dir)
    try:
        entries = sorted(os.scandir(mods_dir), key=lambda entry: entry.name)
    except OSError:
        return found
    for entry in entries:
        name = entry.name
        # Our own tank, camouflage and studio packages never carry shaders.
        if name == CORE_WOTMOD or name.startswith("wotgim_") or not name.casefold().endswith(".wotmod"):
            continue
        try:
            info = entry.stat()
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode) and _provides_particle_shaders(entry.path, info.st_size, info.st_mtime_ns):
            found.append(name)
    loose_root = os.path.join(os.path.dirname(os.path.dirname(mods_dir)), "res_mods", os.path.basename(mods_dir))
    found += [f"res_mods/{path}" for path in SHADER_MEMBERS["particle_optimization"]
              if os.path.isfile(os.path.join(loose_root, *path.split("/")))]
    return found


_WOTMOD_META_LOCK = threading.Lock()
_WOTMOD_META_CACHE: "OrderedDict[tuple[str, int, int], tuple[str, frozenset[str]]]" = OrderedDict()
_WOTMOD_META_CACHE_MAX = 256


def _wotmod_metadata(path: str) -> tuple[str, frozenset[str]] | None:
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
                meta_xml = zf.read("meta.xml").decode("utf-8")
            except KeyError:
                meta_xml = ""
            dds_entries = frozenset(n.lower() for n in zf.namelist() if n.lower().endswith(".dds"))
    except (OSError, EOFError, RuntimeError, UnicodeDecodeError, zipfile.BadZipFile, zlib.error):
        return None
    val = (meta_xml, dds_entries)
    with _WOTMOD_META_LOCK:
        _WOTMOD_META_CACHE[key] = val
        _WOTMOD_META_CACHE.move_to_end(key)
        while len(_WOTMOD_META_CACHE) > _WOTMOD_META_CACHE_MAX:
            _WOTMOD_META_CACHE.popitem(last=False)
    return val


def core_archive_matches(path: str, game_dir: str, config: dict[str, Any]) -> bool:
    meta = _wotmod_metadata(path)
    if meta is None:
        return False
    return f"[core-sig:{_core_config_signature(game_dir, config)}]" in meta[0]


def _any_native_enabled(shadows: dict[str, Any]) -> bool:
    """True when the native step should install something."""
    shadows = normalize_shadows(shadows)
    return any(bool(shadows.get(k, False)) for k in NATIVE_FEATURE_KEYS)


def _cleanup_filename(name: str) -> bool:
    try:
        validate_wotmod_name(name)
    except ValueError:
        return False
    return True


def _cached_meta_xml(path: str) -> str | None:
    meta = _wotmod_metadata(path)
    return None if meta is None else meta[0]


def _package_conflict(mods_dir: str, name: str, meta_id: str) -> str:
    """Why mods_dir/name can't take our package `meta_id`, or "" when it's free or already ours."""
    return package_owner_error(os.path.join(mods_dir, name), meta_id, read_meta=_cached_meta_xml)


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


def _remove_files(directory: str, filenames: list[str]) -> list[str]:
    removed: list[str] = []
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


def sync_cleanup_names(mods_dir: str, out_dir: str, plan: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(superseded names to retire from out_dir, provably owned names to remove from mods_dir), checked now."""
    retired = [name for name in plan["superseded_remove"] if _cleanup_package_owned(out_dir, mods_dir, name)]
    names = set(plan["superseded_remove"]) | set(plan["tanks_remove"])
    if plan["camos_remove"]:
        names.add(CAMOS_WOTMOD)
    names = {name for name in names if _cleanup_package_owned(mods_dir, out_dir, name)}
    if plan.get("attachments_action") == "remove" and is_attachment_archive(Path(mods_dir) / ATTACHMENT_WOTMOD):
        names.add(ATTACHMENT_WOTMOD)
    if plan.get("replay_studio_action") == "remove" and is_camera_studio_archive(Path(mods_dir) / REPLAY_STUDIO_WOTMOD):
        names.add(REPLAY_STUDIO_WOTMOD)
    for name in (*retired, *names):
        if not _cleanup_filename(name):
            raise ValueError(f"Invalid mod filename: {name}")
    return retired, sorted(names)


def cleanup_sync_packages(mods_dir: str, out_dir: str, plan: dict[str, Any]) -> list[str]:
    retired, names = sync_cleanup_names(mods_dir, out_dir, plan)
    _remove_files(out_dir, retired)
    return _remove_files(mods_dir, names)


def resolve_albedo_tank_specs(config: dict[str, Any], game_dir: str,
                              include_disabled: bool = False) -> dict[str, dict[str, Any]]:
    """Resolve active tank specs with AM + ANM textures, excluding destroyed/crash entries."""
    return resolve_active_tank_specs(config, game_dir, include_disabled=include_disabled)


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


def tank_archive_matches(path: str, spec: dict[str, Any], want_badges: bool,
                         game_dir: str | None = None, config: dict[str, Any] | None = None) -> bool:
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
                                    config.get("anm_model", DEFAULT_ANM_MODEL), upscale_mode=config.get("upscale_mode", "ai"))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile):
        return False
    return f"[recipe:{digest}]" in meta_xml


def _is_wotgim_tank_archive(path: str) -> bool:
    return (wotmod_meta_id(_cached_meta_xml(path)) or "").startswith("local.tank4k.")


def _orphan_tank_archives(mods_dir: str, enabled_names: set[str]) -> list[str]:
    if not mods_dir or not os.path.isdir(mods_dir):
        return []
    enabled_low = {n.lower() for n in enabled_names}
    orphans: list[str] = []
    for name in sorted(os.listdir(mods_dir)):
        low = name.lower()
        if not low.endswith(".wotmod") or low in enabled_low:
            continue
        if _is_wotgim_tank_archive(os.path.join(mods_dir, name)):
            orphans.append(name)
    return orphans



_STALE_TMP_AGE_SEC = 3600.0


def sweep_stale_sync_temps(directory: str, max_age_sec: float = _STALE_TMP_AGE_SEC) -> list[str]:
    """Remove leftover `.sync_*.tmp` files (from an interrupted atomic_copy) older than max_age_sec."""
    removed: list[str] = []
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
            # A file written this instant can be dated just after the clock, so age 0 takes every file.
            if max_age_sec > 0 and entry.stat().st_mtime > cutoff:
                continue
            os.unlink(entry.path)
            removed.append(name)
            print(f"[CLEANUP] Removed stale temp file {entry.path}")
        except OSError:
            pass
    return removed


def selected_attachment_ids(config: dict[str, Any]) -> list[int]:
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


def _without_tank_textures(assets: list[dict], config: dict[str, Any]) -> list[dict]:
    """Drop textures in an enabled tank's folder: its own package holds them, and the game rejects a package
    that shares a file with another one. A tank's 3D style is listed among its attachments."""
    owned = tuple(
        f"vehicles/{tank.get('nation')}/{tank.get('vehicle_dir')}/".casefold()
        for tank in config.get("tanks") or () if tank.get("enabled", True)
    )
    return [asset for asset in assets if not asset["entry"].casefold().startswith(owned)]


def resolve_selected_attachment_textures(game_dir: str, config: dict[str, Any]) -> list[dict]:
    ids = selected_attachment_ids(config)
    return _without_tank_textures(_selected_attachment_textures(ids, resolve_attachment_assets(game_dir, ids)), config)


def attachment_package_status(game_dir: str, out_dir: str, mods_dir: str, config: dict[str, Any],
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
        # Texture sizes let the 3D attachments page show the same size pills as tank textures.
        status["items"] = [{"id": item_id, "name": item["name"], "textures": [
            {key: tex.get(key) for key in ("entry", "width", "height", "format")} for tex in item.get("textures") or []
        ]} for item_id, item in selected.items()]
        assets = _without_tank_textures(_selected_attachment_textures(ids, selected), config)
        if not assets:
            status["action"] = "remove" if status["installed"] else ""
            return status
        status["built"] = local.is_file() and attachment_archive_matches(
            local, assets, upscale_mode=config.get("upscale_mode", "ai"), scale=effective_attachment_scale(config), verify_members=verify_members)[0]
        if not status["built"]:
            status["action"] = "build"
        elif not status["installed"] or sha256_file(str(local)) != sha256_file(str(installed)):
            status["action"] = "sync"
    except (OSError, ValueError, zipfile.BadZipFile) as err:
        status["error"] = str(err)
    return status


@dataclass(frozen=True)
class SyncArchiveFacts:
    client_info: dict[str, Any]
    matching_copies: dict[str, bool]
    core_matches: bool
    tank_matches: dict[str, bool]
    active_specs: dict[str, dict[str, Any]]
    camos_error: str
    camos_match: bool


def plan_sync(
    game_dir: str,
    out_dir: str,
    config: dict[str, Any],
    native_status: dict[str, Any] | None = None,
    *,
    attachments_status: dict | None = None,
    replay_studio_status: dict | None = None,
    archive_facts: SyncArchiveFacts | None = None,
) -> ApplyPlan:
    with batch_sha256_cache(), batch_discovery_cache():
        return _plan_sync_impl(
            game_dir,
            out_dir,
            app_paths.edition_config(config),
            native_status=native_status,
            attachments_status=attachments_status,
            replay_studio_status=replay_studio_status,
            archive_facts=archive_facts,
        )


def _plan_sync_impl(
    game_dir: str,
    out_dir: str,
    config: dict[str, Any],
    native_status: dict[str, Any] | None = None,
    *,
    attachments_status: dict | None = None,
    replay_studio_status: dict | None = None,
    archive_facts: SyncArchiveFacts | None = None,
) -> ApplyPlan:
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
            "package_errors": [],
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

    package_errors: list[str] = []
    try:
        package_names = tank_package_names(config.get("tanks", []))
    except ValueError as exc:
        package_names = {}
        package_errors.append(str(exc))

    def publishable(name: str, meta_id: str) -> bool:
        conflict = _package_conflict(mods_dir, name, meta_id)
        if not conflict and not same_dir:
            conflict = _package_conflict(out_dir, name, meta_id)
        if conflict:
            package_errors.append(conflict)
        return not conflict

    repo_core = os.path.join(out_dir, CORE_WOTMOD)
    core_matches = (os.path.isfile(repo_core) and core_archive_matches(repo_core, game_dir, config)
                    if archive_facts is None else archive_facts.core_matches)
    core_build = not core_matches
    core_sync = (not core_build) and _needs_copy(CORE_WOTMOD)
    core_blocked = (core_build or core_sync) and not publishable(CORE_WOTMOD, CORE_META_ID)
    if core_blocked:
        core_build = core_sync = False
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
    tanks_build: list[str] = []
    tanks_sync: list[str] = []
    for t_key, spec in active_specs.items():
        w_name = spec["wotmod"]
        w_path = os.path.join(out_dir, w_name)
        if archive_facts is not None and t_key in archive_facts.tank_matches:
            matches = archive_facts.tank_matches[t_key]
        else:
            matches = tank_archive_matches(w_path, spec, tank_badge_map.get(t_key, False), game_dir, config)
        if not matches:
            if publishable(w_name, tank_meta_id(t_key)):
                tanks_build.append(t_key)
        elif _needs_copy(w_name) and publishable(w_name, tank_meta_id(t_key)):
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
                camos_match = camo_archive_matches(c_path, camo_specs, config.get("upscale_mode", "ai")) and badges_ok
            except ValueError as err:
                camos_error = str(err)
        else:
            camos_error, camos_match = archive_facts.camos_error, archive_facts.camos_match
    camos_build = include_camos and not camos_error and not camos_match
    camos_sync = include_camos and not camos_error and camos_match and _needs_copy(CAMOS_WOTMOD)
    if (camos_build or camos_sync) and not publishable(CAMOS_WOTMOD, CAMOS_META_ID):
        camos_build = camos_sync = False
    attachments = attachments_status if attachments_status is not None else attachment_package_status(
        game_dir, out_dir, mods_dir, config,
    )
    replay_studio = replay_studio_status if replay_studio_status is not None else camera_studio_package_status(
        out_dir, mods_dir, config, game_dir=game_dir,
    )

    enabled_names = {CORE_WOTMOD} | {spec["wotmod"] for spec in active_specs.values()}
    if include_camos:
        enabled_names.add(CAMOS_WOTMOD)

    cleanup_preserved: list[str] = []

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
        package_names[entry["key"]]
        for entry in config.get("tanks", [])
        if not entry.get("enabled", True) and entry.get("wotmod") and entry.get("key") in package_names
    } - ignored_tank_names
    orphans = set(_orphan_tank_archives(mods_dir, ignored_tank_names))
    tanks_remove = [name for name in sorted(disabled_tanks | orphans) if removable(mods_dir, out_dir, name)]
    superseded_remove = []
    # The previous graphics packages must survive until their replacement can be installed.
    for name in (() if core_blocked else sorted(SUPERSEDED_WOTMODS)):
        installed_owned = removable(mods_dir, out_dir, name)
        local_owned = removable(out_dir, mods_dir, name)
        if installed_owned or local_owned:
            superseded_remove.append(name)

    native_apply = False
    native_blocked_reason = ""
    if not core_blocked and native_status and native_status.get("needs_apply"):
        if native_status.get("cleanup_only"):
            native_apply = True  # Another game version with every option off: only our own files go.
        elif native_status.get("version_match") and not native_status.get("blocked_reason"):
            native_apply = True
        else:
            native_blocked_reason = str(native_status.get("blocked_reason") or "Client version mismatch")

    summary: list[str] = []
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
        summary.append("Apply Native EXE, Proxy & CPU Optimizer")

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
        "package_errors": package_errors,
    }


def _owned_meta_id(path: str) -> bool | None:
    """True/False if meta.xml has an id that is/is not ours; None when there is no meta.xml id."""
    identifier = wotmod_meta_id(_cached_meta_xml(path))
    if identifier is None:
        return False  # unreadable archive: not provably ours
    return identifier.startswith(OWNED_META_ID_PREFIXES) if identifier else None
