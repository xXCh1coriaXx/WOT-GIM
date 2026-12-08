#!/usr/bin/env python3
"""
verify_unified.py - Unified status, git info, and verification suite for WOT G.I.M.
"""

import argparse
import os
import subprocess
import sys
import threading
import time
import zipfile
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_TEXTURES_SCRIPTS = os.path.join(REPO_ROOT, "textures", "scripts")
_SHADOWS_DIR = os.path.join(REPO_ROOT, "shadows")
for _p in (_TEXTURES_SCRIPTS, _SHADOWS_DIR, REPO_ROOT, os.path.dirname(os.path.abspath(__file__))):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from wot_common import (  # noqa: E402
    CAMOS_WOTMOD,
    VRAM_PROFILES,
    bw_path_matches,
    decode_packed_xml,
    normalize_tank_wotmod,
)
from wot_discovery import (  # noqa: E402
    DEFAULT_CONFIG_PATH,
    camo_archive_matches,
    detect_client_paths,
    effective_camo_scale,
    effective_tank_am_scale,
    effective_tank_anm_scale,
    normalize_defaults,
    resolve_camo_specs,
    selected_camo_paths,
)
import hw_compute  # noqa: E402
from build_mod import DEFAULT_TEXCONV  # noqa: E402
from shadows.build import MOD_DIRECTORY as SHADOW_CLIENT_VERSION  # noqa: E402
from verify_mod import (  # noqa: E402
    DEFAULT_PREFS_FILE,
    _check_game_log_precache,
    _read_preferences_tq,
    check_texture_wotmods,
    sha256_file,
)
from map_textures import validate_map_build  # noqa: E402
from unified_core import (  # noqa: E402
    ATTACHMENT_WOTMOD,
    CORE_WOTMOD,
    SUPERSEDED_WOTMODS,
    SyncArchiveFacts,
    _any_native_enabled,
    archive_badges_current,
    archive_has_mip_badges,
    attachment_package_status,
    core_archive_matches,
    ensure_unified_config,
    get_configured_maps,
    map_package_status,
    map_package_statuses,
    normalize_shadows,
    plan_sync,
    resolve_albedo_tank_specs,
    stale_version_packages,
    tank_archive_is_valid_tank_pack,
    tank_archive_matches,
)


_GIT_INFO_LOCK = threading.Lock()
_GIT_INFO_CACHE: Dict[str, tuple[float, Dict[str, Any]]] = {}
_GIT_INFO_TTL_SEC = 5.0


def get_git_info(repo_dir: str = REPO_ROOT) -> Dict[str, Any]:
    """Return git branch, short commit, tag, and dirty status (graceful if git unavailable)."""
    cache_key = os.path.normcase(os.path.abspath(repo_dir))
    now = time.monotonic()
    with _GIT_INFO_LOCK:
        entry = _GIT_INFO_CACHE.get(cache_key)
        if entry is not None and (now - entry[0]) < _GIT_INFO_TTL_SEC:
            return dict(entry[1])

    def _run(args: List[str]) -> Optional[str]:
        try:
            res = subprocess.run(
                ["git", *args],
                cwd=repo_dir,
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if res.returncode == 0:
                return res.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            pass
        return None

    # The four git processes are independent; running them together costs one process start, not four.
    with ThreadPoolExecutor(max_workers=4) as pool:
        branch, commit, tag, porcelain = pool.map(_run, (
            ["rev-parse", "--abbrev-ref", "HEAD"],
            ["rev-parse", "--short", "HEAD"],
            ["describe", "--tags", "--always"],
            ["status", "--porcelain"],
        ))
    if branch is None and commit is None:
        info: Dict[str, Any] = {"available": False, "branch": None, "commit": None, "tag": None, "dirty": False}
    else:
        info = {
            "available": True,
            "branch": branch or "HEAD",
            "commit": commit or "",
            "tag": tag or "",
            "dirty": bool(porcelain),
        }

    with _GIT_INFO_LOCK:
        _GIT_INFO_CACHE[cache_key] = (time.monotonic(), info)
    return dict(info)


_NATIVE_CACHE_LOCK = threading.Lock()
_NATIVE_EXE_CACHE: "OrderedDict[tuple[str, int, int], Any]" = OrderedDict()
_NATIVE_INI_CACHE: "OrderedDict[tuple[str, int, int], Any]" = OrderedDict()
_NATIVE_CACHE_MAX = 16


def _inspect_exe_cached(spg: Any, exe_path: Path) -> Any:
    st = exe_path.stat()
    key = (os.path.normcase(os.path.abspath(str(exe_path))), st.st_size, st.st_mtime_ns)
    with _NATIVE_CACHE_LOCK:
        cached = _NATIVE_EXE_CACHE.get(key)
        if cached is not None:
            _NATIVE_EXE_CACHE.move_to_end(key)
            return cached
    info = spg.inspect_exe_binary(exe_path)
    with _NATIVE_CACHE_LOCK:
        _NATIVE_EXE_CACHE[key] = info
        _NATIVE_EXE_CACHE.move_to_end(key)
        while len(_NATIVE_EXE_CACHE) > _NATIVE_CACHE_MAX:
            _NATIVE_EXE_CACHE.popitem(last=False)
    return info


def _load_ini_cached(spg: Any, ini_path: Path) -> Any:
    st = ini_path.stat()
    key = (os.path.normcase(os.path.abspath(str(ini_path))), st.st_size, st.st_mtime_ns)
    with _NATIVE_CACHE_LOCK:
        cached = _NATIVE_INI_CACHE.get(key)
        if cached is not None:
            _NATIVE_INI_CACHE.move_to_end(key)
            return cached
    cfg = spg.load_ini(ini_path)
    with _NATIVE_CACHE_LOCK:
        _NATIVE_INI_CACHE[key] = cfg
        _NATIVE_INI_CACHE.move_to_end(key)
        while len(_NATIVE_INI_CACHE) > _NATIVE_CACHE_MAX:
            _NATIVE_INI_CACHE.popitem(last=False)
    return cfg


_NATIVE_PROXY_CACHE: "OrderedDict[tuple, tuple[bool, bool]]" = OrderedDict()


def _proxy_status_cached(spg: Any, dll_path: Path) -> tuple[bool, bool]:
    """proxy_artifact_status hashes the DLL; cache by file identity (and the built proxy's identity)."""
    try:
        st = dll_path.stat()
    except OSError:
        return False, False
    try:
        dist = getattr(spg, "DIST_PROXY_DLL", None)
        dist_st = dist.stat() if dist is not None and dist.is_file() else None
        dist_key = (dist_st.st_size, dist_st.st_mtime_ns) if dist_st else None
    except (OSError, AttributeError):
        dist_key = None
    key = (os.path.normcase(os.path.abspath(str(dll_path))), st.st_size, st.st_mtime_ns, dist_key)
    with _NATIVE_CACHE_LOCK:
        cached = _NATIVE_PROXY_CACHE.get(key)
        if cached is not None:
            _NATIVE_PROXY_CACHE.move_to_end(key)
            return cached
    status = spg.proxy_artifact_status(dll_path)
    with _NATIVE_CACHE_LOCK:
        _NATIVE_PROXY_CACHE[key] = status
        _NATIVE_PROXY_CACHE.move_to_end(key)
        while len(_NATIVE_PROXY_CACHE) > _NATIVE_CACHE_MAX:
            _NATIVE_PROXY_CACHE.popitem(last=False)
    return status


def _inspect_native_shadow(
    game_dir: str,
    shadows_cfg: Dict[str, Any],
    *,
    client_version: Optional[str] = None,
) -> Dict[str, Any]:
    return _native_shadow_facts(game_dir, shadows_cfg, client_version=client_version)[0]


def _native_shadow_facts(
    game_dir: str,
    shadows_cfg: Dict[str, Any],
    *,
    client_version: Optional[str] = None,
) -> tuple[Dict[str, Any], Dict[str, Any]]:
    """Return (native_shadow status, raw cached inspection facts used for per-feature state)."""
    client_path = Path(game_dir)
    exe_path = client_path / "win64" / "WorldOfTanks.exe"
    dll_path = client_path / "win64" / "d3d11.dll"
    ini_path = client_path / "win64" / "eu_shadow_proxy.ini"
    invalid_atlas_scale = False
    try:
        atlas_scale = int(shadows_cfg.get("atlas_scale", 3))
    except (ValueError, TypeError, OverflowError):
        atlas_scale = 3
        invalid_atlas_scale = True
    expected_version = SHADOW_CLIENT_VERSION
    if client_version is None:
        client_version = str(detect_client_paths(game_dir).get("version", "") or "")
    exe_present = exe_path.is_file()
    version_match = (not exe_present) or (client_version == expected_version)
    any_enabled = _any_native_enabled(shadows_cfg)
    exe_state = "MISSING"
    exe_matches = not any_enabled
    proxy_matches = not any_enabled
    blocked_reason = "Invalid configured shadow atlas scale" if invalid_atlas_scale else ""

    universal_shadow_patch = bool(shadows_cfg.get("exe_shadow_patch", False))
    extend_shadow_detail = bool(shadows_cfg.get("extend_shadow_detail", False))
    volumetric_godrays = bool(shadows_cfg.get("volumetric_godrays", False))
    asm_static_shadows = bool(shadows_cfg.get("asm_static_shadows", False))
    universal_atlas = bool(shadows_cfg.get("universal_atlas", False))
    cpu_only = bool(shadows_cfg.get("p_cores_only", False))
    recognized_proxy = False
    current_proxy = False
    recognized_patch = False
    exe_info = None
    ini_cfg = None
    inspect_failed = False

    if not blocked_reason and any_enabled and extend_shadow_detail and not universal_shadow_patch:
        blocked_reason = "Extended detailed shadows require Extended Shadow Distances"
    elif not blocked_reason and any_enabled and exe_present and not version_match:
        blocked_reason = f"Client v{client_version} != verified v{expected_version}"

    if exe_present:
        try:
            import shadow_patcher_gui as spg

            exe_info = _inspect_exe_cached(spg, exe_path)
            exe_state = exe_info.state
            recognized_patch = exe_state in ("PATCHED", "SHADOWS_ONLY", "CASTER_ONLY", "VISUALS_ONLY")
            if recognized_patch and not version_match and not blocked_reason:
                blocked_reason = f"Client v{client_version} != verified v{expected_version}"
            if exe_state in ("MISMATCH", "UNKNOWN"):
                version_match = False
                if any_enabled and not blocked_reason:
                    blocked_reason = f"WorldOfTanks.exe build does not match verified {expected_version} offsets ({exe_state})"
            ini_cfg = _load_ini_cached(spg, ini_path) if ini_path.is_file() else None
            current_proxy, recognized_proxy = _proxy_status_cached(spg, dll_path)
            if ini_cfg is not None:
                atlas_scale = int(ini_cfg.atlas_scale)

            if any_enabled:
                has_visuals = volumetric_godrays or asm_static_shadows
                if universal_shadow_patch:
                    expected_state = "PATCHED" if has_visuals else "SHADOWS_ONLY"
                elif universal_atlas:
                    expected_state = "PATCHED" if has_visuals else "CASTER_ONLY"
                else:
                    expected_state = "VISUALS_ONLY" if has_visuals else "STOCK"
                exe_matches = (
                    exe_info.state == expected_state
                    and exe_info.godrays_patched == volumetric_godrays
                    and exe_info.asm_patched == asm_static_shadows
                    and exe_info.extended_shadow_detail == extend_shadow_detail
                    and exe_info.target_shadow_focus == extend_shadow_detail
                    and (exe_info.caster_bias_scale, exe_info.caster_fixed_cancel)
                    == ((0.2, 0.0001) if universal_atlas else (1.0, 0.0))
                )
                if universal_atlas or cpu_only:
                    proxy_matches = (
                        current_proxy
                        and ini_cfg is not None
                        and bool(ini_cfg.enabled) == universal_atlas
                        and (not universal_atlas or int(ini_cfg.atlas_scale) == int(shadows_cfg.get("atlas_scale", 3)))
                        and (not universal_atlas or int(ini_cfg.max_frame_latency) == int(shadows_cfg.get("max_frame_latency", 1)))
                        and bool(ini_cfg.p_cores_only) == cpu_only
                    )
                else:
                    proxy_matches = not dll_path.is_file()
            elif recognized_proxy:
                proxy_matches = False
        except Exception:
            exe_state = "UNKNOWN"
            exe_matches = False
            proxy_matches = False
            inspect_failed = True
    elif dll_path.is_file():
        try:
            import shadow_patcher_gui as spg

            current_proxy, recognized_proxy = _proxy_status_cached(spg, dll_path)
        except Exception:
            inspect_failed = True

    if not dll_path.is_file():
        proxy_state = "absent"
    elif current_proxy:
        proxy_state = "current"
    elif recognized_proxy:
        proxy_state = "outdated"
    else:
        proxy_state = "unrecognized"

    needs_apply = bool(exe_present and ((any_enabled and (not exe_matches or not proxy_matches))
                                       or (not any_enabled and (recognized_proxy or recognized_patch))))
    return {
        "exe_state": exe_state,
        "proxy_installed": dll_path.is_file(),
        "atlas_scale": atlas_scale,
        "expected_version": expected_version,
        "version_match": version_match,
        "any_enabled": any_enabled,
        "exe_matches": exe_matches,
        "proxy_matches": proxy_matches,
        "needs_apply": needs_apply,
        "blocked_reason": blocked_reason,
        "proxy_state": proxy_state,
    }, {
        "exe_present": exe_present,
        "exe_info": exe_info,
        "ini": ini_cfg,
        "current_proxy": current_proxy,
        "recognized_proxy": recognized_proxy,
        "inspect_failed": inspect_failed,
    }


_VFS_FEATURE_KEYS = ("dynamic_shadows", "water_effects", "terrain_visuals", "cpu_io_tuning", "frame_pacing")
_NATIVE_FEATURE_ORDER = ("exe_shadow_patch", "extend_shadow_detail", "volumetric_godrays",
                         "asm_static_shadows", "universal_atlas", "p_cores_only")
_CASTER_ATLAS_VALUES = (0.2, 0.0001)
_REMOVAL_PENDING = "Removal pending until the next apply"


def _native_feature_presence(
    key: str, shadows_cfg: Dict[str, Any], facts: Dict[str, Any],
) -> tuple[bool, bool]:
    """Return (fully_present, any_effect_present) for one native feature from cached facts."""
    exe = facts.get("exe_info")
    ini = facts.get("ini")
    current = bool(facts.get("current_proxy"))
    recognized = bool(facts.get("recognized_proxy"))
    ini_usable = current and ini is not None
    if exe is None:
        return False, False
    dyn = getattr(exe, "dynamic_dist", None)
    caster = (getattr(exe, "caster_bias_scale", None), getattr(exe, "caster_fixed_cancel", None))
    if key == "exe_shadow_patch":
        present = dyn is not None and dyn > 70.0
        return present, present
    if key == "extend_shadow_detail":
        present = bool(getattr(exe, "extended_shadow_detail", False)) and bool(getattr(exe, "target_shadow_focus", False))
        return present, present
    if key in ("volumetric_godrays", "asm_static_shadows"):
        exe_flag = bool(getattr(exe, "godrays_patched" if key == "volumetric_godrays" else "asm_patched", False))
        return exe_flag and (not ini_usable or bool(getattr(ini, key, False))), exe_flag
    if key == "universal_atlas":
        try:
            scale_ok = ini is not None and int(ini.atlas_scale) == int(shadows_cfg.get("atlas_scale", 3))
        except (ValueError, TypeError, OverflowError):
            scale_ok = False
        full = bool(ini_usable and ini.enabled and scale_ok and caster == _CASTER_ATLAS_VALUES)
        effect = bool(
            (recognized and ini is not None and ini.enabled)
            or (caster[0] is not None and caster != (1.0, 0.0))
        )
        return full, effect or full
    if key == "p_cores_only":
        return (bool(ini_usable and ini.p_cores_only),
                bool(recognized and ini is not None and ini.p_cores_only))
    return False, False


def _shadow_feature_states(
    shadows_cfg: Dict[str, Any],
    vram_profile: str,
    core_synced: bool,
    native: Dict[str, Any],
    facts: Dict[str, Any],
) -> Dict[str, Dict[str, str]]:
    """Per-control applied state, derived from already-collected status data (no extra I/O)."""
    out: Dict[str, Dict[str, str]] = {}

    def put(key: str, state: str, detail: str) -> None:
        out[key] = {"state": state, "detail": detail}

    for key in _VFS_FEATURE_KEYS:
        want = bool(shadows_cfg.get(key, False))
        if key == "frame_pacing" and want and vram_profile == "stock":
            put(key, "inactive", "Needs a VRAM streaming profile")
        elif want:
            put(key, "applied" if core_synced else "pending",
                "Deployed in the core" if core_synced else "Save & Apply to deploy")
        else:
            put(key, "off" if core_synced else "pending",
                "Not included in the deployed core" if core_synced else _REMOVAL_PENDING)

    stock = str(shadows_cfg.get("profile", "universal")) == "stock"
    blocked = str(native.get("blocked_reason") or "")
    failed = bool(facts.get("inspect_failed"))
    desired = {k: (not stock) and bool(shadows_cfg.get(k, False)) for k in _NATIVE_FEATURE_ORDER}
    for key in _NATIVE_FEATURE_ORDER:
        want = desired[key]
        try:
            if want and blocked:
                put(key, "blocked", blocked)
                continue
            if failed:
                put(key, "pending", "Could not inspect client")
                continue
            if not facts.get("exe_present"):
                if want:
                    put(key, "pending", "WorldOfTanks.exe not found")
                else:
                    put(key, "off", "Not enabled")
                continue
            full, effect = _native_feature_presence(key, shadows_cfg, facts)
            if want:
                put(key, "applied" if full else "pending",
                    "Active in the client" if full else "Save & Apply to deploy")
            elif effect:
                put(key, "pending", _REMOVAL_PENDING)
            else:
                put(key, "off", "Not enabled")
        except Exception:
            put(key, "pending", "Could not inspect client")

    if not (desired["universal_atlas"] or desired["p_cores_only"]):
        put("max_frame_latency", "inactive",
            "Takes effect only with the D32 atlas or P-core pinning, which install the D3D11 proxy")
    else:
        ini = facts.get("ini")
        try:
            ok = (bool(facts.get("current_proxy")) and ini is not None
                  and int(ini.max_frame_latency) == int(shadows_cfg.get("max_frame_latency", 1)))
        except (ValueError, TypeError, OverflowError):
            ok = False
        if failed:
            put("max_frame_latency", "pending", "Could not inspect client")
        elif ok:
            put("max_frame_latency", "applied", "Active in the D3D11 proxy")
        else:
            put("max_frame_latency", "pending", "Save & Apply to deploy")

    return {key: out[key] for key in (*_VFS_FEATURE_KEYS, *_NATIVE_FEATURE_ORDER, "max_frame_latency")}


def get_unified_status(
    game_dir: str,
    out_dir: str,
    config: Dict[str, Any],
    prefs_path: str = DEFAULT_PREFS_FILE,
) -> Dict[str, Any]:
    """Return structured status JSON for the Unified Web GUI /api/status endpoint."""
    client_info = detect_client_paths(game_dir)
    mods_dir = client_info.get("mods_dir", "")
    version = client_info.get("version", "")
    valid_client = bool(client_info.get("valid", False))

    shadows_cfg = normalize_shadows(config.get("shadows"))
    camo_paths = selected_camo_paths(config)
    include_camos = bool(config.get("include_camos", True) and camo_paths)
    matching_copies = {}
    tank_matches = {}

    def _inspect(w_name: str) -> Dict[str, Any]:
        repo_path = os.path.join(out_dir, w_name)
        client_path = os.path.join(mods_dir, w_name) if mods_dir else ""
        built = os.path.isfile(repo_path)
        client_exists = bool(client_path and os.path.isfile(client_path))
        size = os.path.getsize(repo_path) if built else (os.path.getsize(client_path) if client_exists else 0)
        synced = bool(built and client_exists and sha256_file(repo_path) == sha256_file(client_path))
        matching_copies[w_name] = synced
        return {"built": built, "synced": synced, "size": size, "client_exists": client_exists}

    core_insp = _inspect(CORE_WOTMOD)
    core_sig_ok = core_archive_matches(os.path.join(out_dir, CORE_WOTMOD), game_dir, config) if core_insp["built"] else False
    core_rebuild = bool(core_insp["built"] and not core_sig_ok)
    core_insp["synced"] = bool(core_insp["synced"] and core_sig_ok)
    core_status = {
        "wotmod": CORE_WOTMOD,
        "built": core_insp["built"],
        "synced": core_insp["synced"],
        "rebuild": core_rebuild,
        "size": core_insp["size"],
        "features": {
            "dynamic_shadows": bool(shadows_cfg.get("dynamic_shadows", True)),
            "contact_shadows": bool(shadows_cfg.get("contact_shadows", True)),
            "water_effects": bool(shadows_cfg.get("water_effects", True)),
            "terrain_visuals": bool(shadows_cfg.get("terrain_visuals", True)),
            "cpu_io_tuning": bool(shadows_cfg.get("cpu_io_tuning", False)),
            "p_cores_only": bool(shadows_cfg.get("p_cores_only", False)),
            "frame_pacing": bool(shadows_cfg.get("frame_pacing", False)),
        },
    }

    tanks_list: List[Dict[str, Any]] = []
    enabled_checks = [core_insp]
    all_tank_specs = resolve_albedo_tank_specs(config, game_dir, include_disabled=True)
    for entry in config.get("tanks", []):
        key = entry.get("key") or entry.get("vehicle_dir", "")
        w_name = normalize_tank_wotmod(key, entry.get("wotmod"))
        enabled = bool(entry.get("enabled", True))
        insp = _inspect(w_name)
        w_path = os.path.join(out_dir, w_name)
        marked = archive_has_mip_badges(w_path) if insp["built"] else False
        want_badges = bool(entry.get("mark_badges", False))
        spec = all_tank_specs.get(key)
        if insp["built"] and spec:
            matches = tank_archive_matches(w_path, spec, want_badges, game_dir, config)
            if w_name == spec["wotmod"]:
                tank_matches[key] = matches
        else:
            matches = bool(insp["built"] and tank_archive_is_valid_tank_pack(w_path) and marked == want_badges)
        rebuild = bool(insp["built"] and not matches)
        insp["synced"] = bool(insp["synced"] and matches)
        am_override = entry.get("am_scale") if type(entry.get("am_scale")) is int and entry.get("am_scale") in (2, 4) else None
        anm_override = entry.get("anm_scale") if type(entry.get("anm_scale")) is int and entry.get("anm_scale") in (1, 2, 4) else None
        tanks_list.append({
            "key": key,
            "display_name": entry.get("display_name", entry.get("vehicle_dir", key)),
            "nation": entry.get("nation", ""),
            "vehicle_dir": entry.get("vehicle_dir", ""),
            "wotmod": w_name,
            "enabled": enabled,
            "built": insp["built"],
            "synced": insp["synced"],
            "size": insp["size"],
            "marked": marked,
            "rebuild": rebuild,
            "am_scale": spec["am_scale"] if spec else effective_tank_am_scale(entry, config),
            "anm_scale": spec["anm_scale"] if spec else effective_tank_anm_scale(entry, config),
            "am_scale_override": am_override,
            "anm_scale_override": anm_override,
        })
        if enabled:
            enabled_checks.append(insp)

    camos_insp = _inspect(CAMOS_WOTMOD)
    c_path = os.path.join(out_dir, CAMOS_WOTMOD)
    selection_matches = False
    camos_error = ""
    if include_camos:
        try:
            camo_specs = resolve_camo_specs(game_dir, camo_paths, effective_camo_scale(config))
            if camos_insp["built"]:
                selection_matches = camo_archive_matches(c_path, camo_specs)
        except ValueError as err:
            camos_error = str(err)
    camos_marked = archive_has_mip_badges(c_path) if camos_insp["built"] else False
    want_camo_badges = bool(config.get("camo_mark_badges", False))
    camos_badges_ok = archive_badges_current(c_path) if want_camo_badges else not camos_marked
    camos_rebuild = bool(camos_insp["built"] and (not selection_matches or not camos_badges_ok))
    camos_insp["synced"] = camos_insp["synced"] and selection_matches and not camos_rebuild
    camos_status = {
        "enabled": include_camos,
        "wotmod": CAMOS_WOTMOD,
        "built": camos_insp["built"],
        "synced": camos_insp["synced"],
        "size": camos_insp["size"],
        "selected_count": len(camo_paths),
        "selection_matches": selection_matches,
        "error": camos_error,
        "marked": camos_marked,
        "mark_badges": want_camo_badges,
        "rebuild": camos_rebuild,
        "scale": effective_camo_scale(config),
        "scale_override": config.get("camo_scale") if type(config.get("camo_scale")) is int and config.get("camo_scale") in (2, 4) else None,
    }
    if include_camos:
        enabled_checks.append(camos_insp)

    configured_maps = get_configured_maps(config)
    maps_by_key = map_package_statuses(game_dir, out_dir, configured_maps)
    maps_statuses = [
        {**maps_by_key[m["key"]], "scale_override": m.get("scale_override")}
        for m in configured_maps
    ]
    native_shadow, native_facts = _native_shadow_facts(game_dir, shadows_cfg, client_version=version)
    shadow_features = _shadow_feature_states(
        shadows_cfg, str(config.get("profile", "enthusiast")), bool(core_insp["synced"]), native_shadow, native_facts)
    archive_facts = SyncArchiveFacts(
        client_info=client_info,
        matching_copies=matching_copies,
        core_matches=core_sig_ok,
        tank_matches=tank_matches,
        active_specs={key: spec for key, spec in all_tank_specs.items() if spec.get("enabled", True)},
        camos_error=camos_error,
        camos_match=selection_matches and camos_badges_ok,
    )
    attachments = attachment_package_status(game_dir, out_dir, mods_dir, config)
    sync_plan = plan_sync(game_dir, out_dir, config, native_status=native_shadow,
                          map_statuses=maps_by_key, attachments_status=attachments, archive_facts=archive_facts)

    if camos_error or attachments["error"]:
        sync_state = "outdated"
    elif sync_plan["total_actions"] == 0:
        sync_state = "synced"
    elif any(not w["built"] for w in enabled_checks) or any(
        not m_st.get("local_exists")
        for m_cfg, m_st in zip(configured_maps, maps_statuses)
        if m_cfg.get("enabled", True) and m_cfg.get("textures")
    ):
        sync_state = "missing"
    else:
        sync_state = "outdated"

    prefs_ok, tq_val, _ = _read_preferences_tq(prefs_path)
    precache_raw = _check_game_log_precache(game_dir)
    game_log_precache = {
        "checked": os.path.isfile(os.path.join(game_dir, "game.log")),
        "enabled_zero": precache_raw.get("enabled_zero"),
        "line": precache_raw.get("line"),
    }

    return {
        "client": {
            "valid": valid_client,
            "version": version,
            "mods_dir": mods_dir,
            "game_dir": game_dir,
        },
        "sync_state": sync_state,
        "sync_plan": sync_plan,
        "core": core_status,
        "tanks": tanks_list,
        "camos": camos_status,
        "attachments": attachments,
        "maps": maps_statuses,
        "preferences": {"ok": prefs_ok, "texture_quality": tq_val},
        "game_log_precache": game_log_precache,
        "native_shadow": native_shadow,
        "shadow_features": shadow_features,
        "compute": hw_compute.detect_compute_devices(),
        "defaults": normalize_defaults(config.get("defaults")),
        "git": get_git_info(),
    }


def _check_unified_core(
    out_dir: str,
    config: Dict[str, Any],
    active_specs: Dict[str, Dict[str, Any]],
) -> tuple[bool, str]:
    core_path = os.path.join(out_dir, CORE_WOTMOD)
    if not os.path.isfile(core_path):
        return False, f"Missing {core_path}"

    shadows = normalize_shadows(config.get("shadows"))
    profile = config.get("profile", "enthusiast")
    # Frame pacing needs a VRAM streaming profile; with "stock" it is inert.
    frame_pacing = bool(shadows.get("frame_pacing", False)) and profile != "stock"

    try:
        with zipfile.ZipFile(core_path, "r") as zf:
            for info in zf.infolist():
                if info.compress_type != zipfile.ZIP_STORED:
                    return False, f"{info.filename} is compressed (type={info.compress_type}), must be ZIP_STORED"

            names = set(zf.namelist())
            required = {"meta.xml", "res/engine_config.xml", "res/system/data/texture_detail_levels.xml"}
            if profile != "stock":
                required.add("res/streaming_config.xml")
            if shadows.get("terrain_visuals", True):
                required.add("res/system/data/terrain2.xml")
            if shadows.get("water_effects", True):
                required.add("res/scripts/item_defs/vehicles/common/trackSlip_effects.xml")

            missing = sorted(required - names)
            if missing:
                return False, f"Missing entries in {CORE_WOTMOD}: {missing}"

            if shadows.get("dynamic_shadows", True):
                shader_entries = [n for n in names if n.startswith("res/shaders/")]
                if not shader_entries:
                    return False, "dynamic_shadows enabled but no res/shaders/* entries in core"

            # engine_config.xml
            e_node = decode_packed_xml(zf.read("res/engine_config.xml"))
            expected_mode = "AUTO" if frame_pacing else "OFF"
            actual_mode = e_node.find_value("renderer/StreamedTexturePrecache/Mode")
            if actual_mode != expected_mode:
                return False, f"StreamedTexturePrecache/Mode={actual_mode!r}, expected {expected_mode!r}"
            if e_node.find_value("renderer/maxDetailDistance") != 150:
                return False, "renderer/maxDetailDistance != 150"

            # streaming_config.xml
            if profile != "stock":
                vram = VRAM_PROFILES[profile]
                s_node = decode_packed_xml(zf.read("res/streaming_config.xml"))
                if s_node.find("minScale") is not None:
                    return False, "minScale present in streaming_config.xml"
                expected_lr = 60 if frame_pacing else vram["loadrate"]
                if int(s_node.find_value("loadrate") or 0) != expected_lr:
                    return False, f"streaming loadrate != {expected_lr}"
                if int(s_node.find_value("textures/tanks") or 0) != vram["textures_tanks"]:
                    return False, f"streaming textures/tanks != {vram['textures_tanks']}"

            # texture_detail_levels.xml (TankPort 5 patterns + all enabled 4K tank rules)
            t_node = decode_packed_xml(zf.read("res/system/data/texture_detail_levels.xml"))
            c_dir = next((c for c in t_node.children if c.name == "directory" and bw_path_matches(c, "content")), None)
            v_dir = next((c for c in t_node.children if c.name == "directory" and bw_path_matches(c, "vehicles")), None)
            if not c_dir or not v_dir:
                return False, "Missing content or vehicles directory in texture_detail_levels.xml"

            c_patterns = {r.find_value("pattern") for r in c_dir.children if r.name == "rule"}
            v_patterns = {r.find_value("pattern") for r in v_dir.children if r.name == "rule"}
            for pat in (r".*_LM\.dds", r".*_(POS|ROT)_VAT\.dds", r".*_(GRAD|RAMP)\.dds"):
                if pat not in c_patterns:
                    return False, f"Missing TankPort content no-split rule: {pat}"
            for pat in (r".*_(POS|ROT)_VAT\.dds", r".*_(GRAD|RAMP)\.dds"):
                if pat not in v_patterns:
                    return False, f"Missing TankPort vehicles no-split rule: {pat}"

            for spec in active_specs.values():
                nation_node = next((c for c in v_dir.children if c.name == "directory" and bw_path_matches(c, spec["nation"])), None)
                tank_node = (
                    next((c for c in nation_node.children if c.name == "directory" and bw_path_matches(c, spec["vehicle_dir"])), None)
                    if nation_node else None
                )
                if not tank_node:
                    return False, f"Missing 4K TDL rules for {spec['nation']}/{spec['vehicle_dir']}"
                t_pats = [r.find_value("pattern") for r in tank_node.children if r.name == "rule"]
                if ".*" not in t_pats:
                    return False, f"Missing catch-all (.*) rule for {spec['vehicle_dir']}"

        return True, f"ZIP_STORED, {len(names)} entries, TankPort + {len(active_specs)} 4K tank rules verified"
    except Exception as err:
        return False, f"Core verification error: {err}"


def _check_sync_and_collisions(
    out_dir: str,
    mods_dir: str,
    active_specs: Dict[str, Dict[str, Any]],
    include_camos: bool,
    include_attachments: bool = False,
) -> tuple[bool, str]:
    if not mods_dir or not os.path.isdir(mods_dir):
        return False, f"Client mods dir not found: {mods_dir}"

    expected_mods = [CORE_WOTMOD] + [spec["wotmod"] for spec in active_specs.values()]
    if include_camos:
        expected_mods.append(CAMOS_WOTMOD)
    if include_attachments:
        expected_mods.append(ATTACHMENT_WOTMOD)

    for w_name in expected_mods:
        src = os.path.join(out_dir, w_name)
        dst = os.path.join(mods_dir, w_name)
        if not os.path.isfile(src):
            return False, f"Missing built mod: {src}"
        if not os.path.isfile(dst):
            return False, f"Not synced to client: {dst}"
        if sha256_file(src) != sha256_file(dst):
            return False, f"SHA256 mismatch for {w_name} in {mods_dir}"

    for legacy in SUPERSEDED_WOTMODS:
        if os.path.isfile(os.path.join(mods_dir, legacy)):
            return False, f"Superseded mod still present in client: {legacy}"

    seen_vfs: Dict[str, str] = {}
    collisions: List[str] = []
    for fname in sorted(os.listdir(mods_dir)):
        if not fname.lower().endswith(".wotmod"):
            continue
        fpath = os.path.join(mods_dir, fname)
        if not os.path.isfile(fpath):
            continue
        try:
            with zipfile.ZipFile(fpath, "r") as zf:
                for member in zf.namelist():
                    if member.lower() == "meta.xml" or member.endswith("/"):
                        continue
                    key = member.lower()
                    if key in seen_vfs:
                        collisions.append(f"{member} ({seen_vfs[key]} vs {fname})")
                    else:
                        seen_vfs[key] = fname
        except (zipfile.BadZipFile, OSError):
            continue

    if collisions:
        return False, f"{len(collisions)} VFS collision(s): {collisions[0]}"
    return True, f"{len(expected_mods)} mods synced, 0 superseded, 0 VFS collisions"


def run_unified_verification(
    repo_dir: Optional[str] = None,
    game_dir: Optional[str] = None,
    config: Optional[Dict[str, Any]] = None,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """Run all unified verification checks and return {"ok": bool, "checks": [...]}."""
    cfg = config if config is not None else ensure_unified_config()
    gdir = game_dir or cfg.get("game_dir", "")
    if repo_dir is None:
        from app_paths import DATA_ROOT  # noqa: PLC0415

        repo_dir = DATA_ROOT
    out_dir = repo_dir if os.path.basename(os.path.normpath(repo_dir)) == "MOD" else os.path.join(repo_dir, "MOD")

    active_specs = resolve_albedo_tank_specs(cfg, gdir)
    camo_paths = selected_camo_paths(cfg)
    include_camos = bool(cfg.get("include_camos", True) and camo_paths)
    configured_maps = get_configured_maps(cfg)
    total_steps = 6 + len(configured_maps)
    client_info = detect_client_paths(gdir)
    mods_dir = client_info.get("mods_dir", "")
    shadows_cfg = normalize_shadows(cfg.get("shadows"))

    checks: List[Dict[str, Any]] = []

    def _step(idx: int, msg: str) -> None:
        if progress_cb is not None:
            progress_cb({"phase": "verify", "current": idx, "total": total_steps, "message": msg})

    _step(1, "Checking preferences.xml")
    ok_prefs, _tq, prefs_detail = _read_preferences_tq()
    checks.append({"name": "Preferences XML", "ok": ok_prefs, "detail": prefs_detail})

    _step(2, f"Checking {CORE_WOTMOD}")
    ok_core, core_detail = _check_unified_core(out_dir, cfg, active_specs)
    checks.append({"name": "Unified Core WOTMOD", "ok": ok_core, "detail": core_detail})

    _step(3, "Checking texture & camo .wotmods")
    try:
        camo_specs = resolve_camo_specs(gdir, camo_paths, effective_camo_scale(cfg)) if include_camos else []
        ok_tex = check_texture_wotmods(out_dir, target_tank="all", texconv_path=DEFAULT_TEXCONV,
                                      tank_specs=active_specs, include_camos=include_camos, camo_specs=camo_specs)
        if include_camos and not camo_archive_matches(os.path.join(out_dir, CAMOS_WOTMOD), camo_specs):
            print("[FAIL] Camouflage build does not match the current selection and client sources.")
            ok_tex = False
    except ValueError as err:
        print(f"[FAIL] {err}")
        ok_tex = False
    checks.append({
        "name": "4K Textures & Camos WOTMODs",
        "ok": ok_tex,
        "detail": f"ZIP_STORED, HD==2*SD, full-mip camos ({len(active_specs)} tanks)",
    })

    attachments = attachment_package_status(gdir, out_dir, mods_dir, cfg, verify_members=True)
    if attachments["selected_count"] or attachments["installed"]:
        checks.append({
            "name": "3D Attachment WOTMOD",
            "ok": not attachments["error"] and not attachments["action"],
            "detail": attachments["error"] or (
                f"Pending {attachments['action']}" if attachments["action"] else "Current sources and installed package match"
            ),
        })

    _step(4, "Checking client sync & VFS collisions")
    ok_sync, sync_detail = _check_sync_and_collisions(
        out_dir, mods_dir, active_specs, include_camos, bool(attachments["selected_count"]),
    )
    checks.append({"name": "Client Sync & Zero VFS Collisions", "ok": ok_sync, "detail": sync_detail})

    _step(5, "Checking tank texture overrides")
    tank_badge_map = {t.get("key"): bool(t.get("mark_badges", False)) for t in cfg.get("tanks", []) if t.get("key")}
    legacy_tanks = [
        spec["wotmod"] for t_key, spec in active_specs.items()
        if not tank_archive_matches(os.path.join(out_dir, spec["wotmod"]), spec, tank_badge_map.get(t_key, False), game_dir, config)
    ]
    checks.append({
        "name": "Tank Texture Packages (AM+ANM, No Destroyed)",
        "ok": not legacy_tanks,
        "detail": f"Rebuild needed for {', '.join(legacy_tanks)}" if legacy_tanks else "AM + ANM upscaled, no destroyed textures",
    })

    _step(6, "Checking Native EXE & D3D11 Proxy")
    native = _inspect_native_shadow(gdir, shadows_cfg)
    ok_native = native["exe_state"] not in ("MISSING", "MISMATCH")
    checks.append({
        "name": "Native EXE & D3D11 Proxy",
        "ok": ok_native,
        "detail": f"EXE={native['exe_state']}, Proxy={'installed' if native['proxy_installed'] else 'not installed'}, Atlas={native['atlas_scale']}x",
    })

    for index, map_spec in enumerate(configured_maps, 7):
        label = map_spec["name"]
        _step(index, f"Checking {label} installation")
        status = map_package_status(gdir, out_dir, map_spec)
        local_path = os.path.join(out_dir, map_spec["wotmod"])
        local_ok, local_detail = (
            validate_map_build(gdir, map_spec, local_path) if os.path.isfile(local_path)
            else (True, f"No local {label} build")
        )
        if status["installed"]:
            active_ok, active_detail = (
                (status["ok"], status["detail"])
                if status.get("local_differs") or not os.path.isfile(local_path)
                else (local_ok, local_detail)
            )
        else:
            active_ok, active_detail = True, status["detail"]
        checks.append({
            "name": label,
            "ok": status["ok"] and local_ok and active_ok,
            "detail": f"{active_detail}; local: {local_detail}",
        })

    # Read-only informational check: never fails verification.
    try:
        stale = stale_version_packages(gdir, cfg)
    except OSError as err:
        stale = []
        print(f"[INFO] Could not scan old version folders: {err}")
    if stale:
        count = sum(len(g["files"]) for g in stale)
        folders = ", ".join(g["version"] for g in stale)
        detail = (f"[INFO] {count} WOT G.I.M package(s) remain in old version folder(s) {folders}; "
                  "run unified_core.py --clean-stale-versions to review")
        print(detail)
        checks.append({"name": "Stale Version Folders (info)", "ok": True, "detail": detail})

    return {"ok": all(c["ok"] for c in checks), "checks": checks}


def main() -> None:
    parser = argparse.ArgumentParser(description="WOT G.I.M Verification Suite")
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH, help="Path to config.json")
    parser.add_argument("--game-dir", default=None, help="Override game directory")
    args = parser.parse_args()

    cfg = ensure_unified_config(args.config)
    gdir = args.game_dir or cfg["game_dir"]
    res = run_unified_verification(game_dir=gdir, config=cfg)
    for chk in res["checks"]:
        tag = "OK" if chk["ok"] else "FAIL"
        print(f"[{tag}] {chk['name']}: {chk['detail']}")
    raise SystemExit(0 if res["ok"] else 1)


if __name__ == "__main__":
    main()
