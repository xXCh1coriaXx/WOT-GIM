#!/usr/bin/env python3
"""
verify_unified.py - Unified status, git info, and verification suite for WOT G.I.M.
"""

import argparse
import locale
import json
import os
import re
import stat
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unified.types import Status
from typing import Any, Callable, Sequence

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

from unified import game_data_cache  # noqa: E402
from textures.scripts.wot_common import (  # noqa: E402
    CAMOS_WOTMOD,
    VRAM_PROFILES,
    bw_path_matches,
    decode_packed_xml,
    normalize_tank_wotmod,
)
from textures.scripts.wot_discovery import (  # noqa: E402
    DEFAULT_CONFIG_PATH,
    batch_discovery_cache,
    camo_archive_matches,
    detect_client_paths,
    effective_camo_scale,
    effective_tank_am_scale,
    effective_tank_anm_scale,
    normalize_defaults,
    resolve_camo_specs,
    selected_camo_paths,
)
from textures.scripts import app_paths, hw_compute  # noqa: E402
from textures.scripts.build_mod import DEFAULT_TEXCONV  # noqa: E402
SHADOW_CLIENT_VERSION = json.loads((Path(__file__).resolve().parents[1] / "client_manifest.json").read_text(encoding="utf-8"))["MOD_DIRECTORY"]
from textures.scripts.verify_mod import (  # noqa: E402
    DEFAULT_PREFS_FILE,
    _check_game_log_precache,
    _read_preferences_tq,
    batch_sha256_cache,
    check_texture_wotmods,
    sha256_file,
)
from unified.core.recipe import CLIENT_SPECIFIC_KEYS, client_matches_manifest, core_shader_members, effective_core_shadows  # noqa: E402
from shadows.foam_textures import FOAM_MEMBERS  # noqa: E402
from shadows.wet_tanks import WET_PRESETS  # noqa: E402
from shadows.wet_textures import DIRT_MEMBERS  # noqa: E402
from unified.core.schema import VFS_FEATURE_KEYS as _VFS_FEATURE_KEYS, shadow_int  # noqa: E402
from unified.unified_core import (  # noqa: E402
    ATTACHMENT_WOTMOD,
    CORE_WOTMOD,
    NATIVE_FEATURE_KEYS,
    REPLAY_CAM_MOD_ENTRY,
    REPLAY_STUDIO_WOTMOD,
    STUDIO_PACKAGE,
    STUDIO_SCRIPTS,
    SUPERSEDED_WOTMODS,
    SyncArchiveFacts,
    _any_native_enabled,
    archive_badges_current,
    archive_has_mip_badges,
    attachment_package_status,
    camera_studio_package_status,
    core_archive_matches,
    ensure_unified_config,
    normalize_shadows,
    particle_override_conflicts,
    plan_sync,
    resolve_albedo_tank_specs,
    stale_version_packages,
    tank_archive_is_valid_tank_pack,
    tank_archive_matches,
)


_GIT_INFO_LOCK = threading.Lock()
_GIT_INFO_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_GIT_INFO_TTL_SEC = 5.0


def get_git_info(repo_dir: str = REPO_ROOT) -> dict[str, Any]:
    """Return git branch, short commit, tag, and dirty status (graceful if git unavailable)."""
    cache_key = os.path.normcase(os.path.abspath(repo_dir))
    now = time.monotonic()
    with _GIT_INFO_LOCK:
        entry = _GIT_INFO_CACHE.get(cache_key)
        if entry is not None and (now - entry[0]) < _GIT_INFO_TTL_SEC:
            return dict(entry[1])

    def _run(args: list[str]) -> str | None:
        try:
            # A Windows Git helper can inherit a pipe and keep communicate() waiting
            # after the original process has exited or timed out.
            with tempfile.TemporaryFile() as output:
                res = subprocess.run(
                    ["git", "--no-optional-locks", *args],
                    cwd=repo_dir,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if res.returncode == 0:
                    output.seek(0)
                    return output.read().decode(locale.getpreferredencoding(False), "replace").strip()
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
        info: dict[str, Any] = {"available": False, "branch": None, "commit": None, "tag": None, "dirty": False}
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
_NATIVE_CPU_OPT_CACHE: "OrderedDict[tuple, tuple[bool, bool]]" = OrderedDict()


def _artifact_status_cached(
    cache: "OrderedDict[tuple, tuple[bool, bool]]",
    status_fn: Any,
    dist_path: Any,
    dll_path: Path,
) -> tuple[bool, bool]:
    try:
        st = dll_path.stat()
    except OSError:
        return False, False
    try:
        dist_st = dist_path.stat() if dist_path is not None and dist_path.is_file() else None
        dist_key = (dist_st.st_size, dist_st.st_mtime_ns) if dist_st else None
    except (OSError, AttributeError):
        dist_key = None
    key = (os.path.normcase(os.path.abspath(str(dll_path))), st.st_size, st.st_mtime_ns, dist_key)
    with _NATIVE_CACHE_LOCK:
        cached = cache.get(key)
        if cached is not None:
            cache.move_to_end(key)
            return cached
    status = status_fn(dll_path)
    with _NATIVE_CACHE_LOCK:
        cache[key] = status
        cache.move_to_end(key)
        while len(cache) > _NATIVE_CACHE_MAX:
            cache.popitem(last=False)
    return status


def _proxy_status_cached(spg: Any, dll_path: Path) -> tuple[bool, bool]:
    """proxy_artifact_status hashes the DLL; cache by file identity (and the built proxy's identity)."""
    return _artifact_status_cached(_NATIVE_PROXY_CACHE, spg.proxy_artifact_status, getattr(spg, "DIST_PROXY_DLL", None), dll_path)


def _cpu_opt_status_cached(spg: Any, dll_path: Path) -> tuple[bool, bool]:
    """cpu_opt_artifact_status hashes version.dll; cache by file identity."""
    return _artifact_status_cached(_NATIVE_CPU_OPT_CACHE, spg.cpu_opt_artifact_status, getattr(spg, "DIST_CPU_OPT_DLL", None), dll_path)


def _cpu_opt_ini(ini_path: Path) -> tuple[bool, int, bool]:
    """(Enabled, LogLevel, PipelineHashOpt) as ParseIniFile in shadows/cpu_opt/src/config.cpp reads them: sections do
    not count, the last value wins, only 1, true and yes are on. Without the file the optimizer is not set up."""
    enabled, log_level, pipeline_hash = ini_path.is_file(), 1, False
    for raw_line in (ini_path.read_bytes() if enabled else b"").split(b"\n"):
        line = re.split(rb"[;#]", raw_line, maxsplit=1)[0].strip(b" \t\r")
        key, equals, value = (part.strip(b" \t\r").lower() for part in line.partition(b"="))
        if not equals or line.startswith(b"["):
            continue
        if key == b"enabled":
            enabled = value in (b"1", b"true", b"yes")
        elif key == b"loglevel":
            number = re.match(rb"[+-]?[0-9]+", value)
            log_level = int(number[0]) if number else 0
        elif key == b"pipelinehashopt":
            pipeline_hash = value in (b"1", b"true", b"yes")
    return enabled, log_level, pipeline_hash


def _inspect_native_shadow(
    game_dir: str,
    shadows_cfg: dict[str, Any],
    *,
    client_version: str | None = None,
) -> dict[str, Any]:
    return _native_shadow_facts(game_dir, shadows_cfg, client_version=client_version)[0]


def _other_client_build(game_dir: str) -> str:
    """The game version when version.xml is not the build Apply accepts, else "". Unreadable counts as ours."""
    from shadows.build import check_client

    try:
        check_client(Path(game_dir))
    except ValueError:
        root = ET.parse(Path(game_dir) / "version.xml").getroot()
        version, realm = ((root.findtext(path) or "").strip() for path in ("version", "meta/realm"))
        return f"{version} ({realm})"
    except (OSError, SyntaxError):  # ElementTree.ParseError is a SyntaxError
        pass
    return ""


def _native_shadow_facts(
    game_dir: str,
    shadows_cfg: dict[str, Any],
    *,
    client_version: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (native_shadow status, raw cached inspection facts used for per-feature state)."""
    client_path = Path(game_dir)
    exe_path = client_path / "win64" / "WorldOfTanks.exe"
    dll_path = client_path / "win64" / "d3d11.dll"
    ini_path = client_path / "win64" / "eu_shadow_proxy.ini"
    cpu_dll_path = client_path / "win64" / "version.dll"
    cpu_ini_path = client_path / "win64" / "wot_cpu_opt.ini"
    atlas_scale = shadow_int(shadows_cfg, "atlas_scale")
    expected_version = SHADOW_CLIENT_VERSION
    if client_version is None:
        client_version = str(detect_client_paths(game_dir).get("version", "") or "")
    exe_present = exe_path.is_file()
    other_version = client_version if client_version != expected_version else _other_client_build(game_dir)
    version_match = not exe_present or client_version == expected_version and not other_version
    any_enabled = _any_native_enabled(shadows_cfg)
    exe_state = "MISSING"
    exe_matches = not any_enabled
    proxy_matches = not any_enabled
    cpu_opt_matches = not any_enabled
    blocked_reason = ""

    universal_shadow_patch = bool(shadows_cfg.get("exe_shadow_patch", False))
    extend_shadow_detail = bool(shadows_cfg.get("extend_shadow_detail", False))
    universal_atlas = bool(shadows_cfg.get("universal_atlas", False))
    cpu_opt_enabled = bool(shadows_cfg.get("cpu_opt", False))
    recognized_proxy = False
    current_proxy = False
    recognized_cpu_opt = False
    current_cpu_opt = False
    cpu_ini_ok = False
    cpu_pipeline_hash = False
    recognized_patch = False
    exe_info = None
    ini_cfg = None
    # The proxy keeps the stock look without the ground textures that Apply makes.
    from shadows.track_mud_tiles import tiles_valid

    track_mud_tiles = tiles_valid(client_path / "win64" / "eu_shadow_track_mud.bin")
    inspect_failed = False

    if not blocked_reason and any_enabled and extend_shadow_detail and not universal_shadow_patch:
        blocked_reason = "Extended detailed shadows require Extended Shadow Distances"
    elif not blocked_reason and any_enabled and exe_present and not version_match:
        blocked_reason = f"This needs game version {expected_version}; yours is {other_version}."

    if exe_present:
        try:
            from shadows import profile_apply as spg

            exe_info = _inspect_exe_cached(spg, exe_path)
            exe_state = exe_info.state
            recognized_patch = exe_state in ("PATCHED", "SHADOWS_ONLY", "CASTER_ONLY", "VISUALS_ONLY")
            if recognized_patch and not version_match and not blocked_reason:
                blocked_reason = f"This needs game version {expected_version}; yours is {other_version}."
            if exe_state in ("MISMATCH", "UNKNOWN"):
                version_match = False
                if any_enabled and not blocked_reason:
                    blocked_reason = f"WorldOfTanks.exe build does not match verified {expected_version} offsets ({exe_state})"
            ini_cfg = _load_ini_cached(spg, ini_path) if ini_path.is_file() else None
            current_proxy, recognized_proxy = _proxy_status_cached(spg, dll_path)
            current_cpu_opt, recognized_cpu_opt = _cpu_opt_status_cached(spg, cpu_dll_path)
            cpu_ini_ok, cpu_log_level, cpu_pipeline_hash = _cpu_opt_ini(cpu_ini_path)
            if ini_cfg is not None:
                atlas_scale = int(ini_cfg.atlas_scale)

            if any_enabled:
                if universal_shadow_patch:
                    expected_state = "SHADOWS_ONLY"
                else:
                    expected_state = "CASTER_ONLY" if universal_atlas else "STOCK"
                exe_matches = (
                    exe_info.state == expected_state
                    and exe_info.extended_shadow_detail == extend_shadow_detail
                    and exe_info.target_shadow_focus == extend_shadow_detail
                    and exe_info.fixed_split_weights == universal_shadow_patch
                    and (exe_info.caster_bias_scale, exe_info.caster_fixed_cancel)
                    == ((0.2, 0.0001) if universal_atlas else (1.0, 0.0))
                )
                if universal_atlas:
                    proxy_matches = (
                        current_proxy
                        and ini_cfg is not None
                        and bool(ini_cfg.enabled)
                        and int(ini_cfg.atlas_scale) == shadow_int(shadows_cfg, "atlas_scale")
                        and _scenery_detail_matches(ini_cfg, shadows_cfg)
                        and _proxy_detail_matches(ini_cfg, shadows_cfg)
                        and _track_mud_on(ini_cfg, {"track_mud_tiles": track_mud_tiles}) == bool(shadows_cfg.get("track_mud", False))
                        and _logs_match(getattr(ini_cfg, "log_level", 1), shadows_cfg)
                    )
                else:
                    proxy_matches = not recognized_proxy
                if cpu_opt_enabled:
                    cpu_opt_matches = (current_cpu_opt and cpu_ini_ok
                                       and _logs_match(cpu_log_level, shadows_cfg)
                                       and cpu_pipeline_hash == bool(shadows_cfg.get("pipeline_hash_opt", False)))
                else:
                    cpu_opt_matches = not recognized_cpu_opt
            else:
                if recognized_proxy:
                    proxy_matches = False
                if recognized_cpu_opt:
                    cpu_opt_matches = False
        except Exception:
            exe_state = "UNKNOWN"
            exe_matches = False
            proxy_matches = False
            cpu_opt_matches = False
            inspect_failed = True
    else:
        if dll_path.is_file():
            try:
                from shadows import profile_apply as spg

                current_proxy, recognized_proxy = _proxy_status_cached(spg, dll_path)
            except Exception:
                inspect_failed = True
        if cpu_dll_path.is_file():
            try:
                from shadows import profile_apply as spg

                current_cpu_opt, recognized_cpu_opt = _cpu_opt_status_cached(spg, cpu_dll_path)
                cpu_ini_ok, _, cpu_pipeline_hash = _cpu_opt_ini(cpu_ini_path)
            except Exception:
                inspect_failed = True

    def _dll_state(path: Path, current: bool, recognized: bool) -> str:
        if not path.is_file():
            return "absent"
        if current:
            return "current"
        return "outdated" if recognized else "unrecognized"

    from shadows.profile_apply import proxy_build_status

    proxy_state = _dll_state(dll_path, current_proxy, recognized_proxy)
    cpu_opt_state = _dll_state(cpu_dll_path, current_cpu_opt, recognized_cpu_opt)

    needs_apply = bool(exe_present and (
        (any_enabled and (not exe_matches or not proxy_matches or not cpu_opt_matches))
        or (not any_enabled and (recognized_proxy or recognized_cpu_opt or recognized_patch))
    ))
    # Apply removes our files from a game version we do not support, unless its EXE is one we patched.
    cleanup_only = bool(needs_apply and not any_enabled and not recognized_patch and other_version)
    return {
        "exe_state": exe_state,
        "proxy_installed": dll_path.is_file(),
        "cpu_opt_installed": cpu_dll_path.is_file(),
        "atlas_scale": atlas_scale,
        "expected_version": expected_version,
        "version_match": version_match,
        "any_enabled": any_enabled,
        "exe_matches": exe_matches,
        "proxy_matches": proxy_matches,
        "cpu_opt_matches": cpu_opt_matches,
        "needs_apply": needs_apply,
        "cleanup_only": cleanup_only,
        "blocked_reason": blocked_reason,
        "proxy_state": proxy_state,
        **proxy_build_status(dll_path),
        "cpu_opt_state": cpu_opt_state,
    }, {
        "exe_present": exe_present,
        "exe_info": exe_info,
        "ini": ini_cfg,
        "track_mud_tiles": track_mud_tiles,
        "current_proxy": current_proxy,
        "recognized_proxy": recognized_proxy,
        "current_cpu_opt": current_cpu_opt,
        "recognized_cpu_opt": recognized_cpu_opt,
        "cpu_opt_ini_ok": cpu_ini_ok,
        "cpu_opt_pipeline_hash": cpu_pipeline_hash,
        "inspect_failed": inspect_failed,
    }


_CASTER_ATLAS_VALUES = (0.2, 0.0001)
_REMOVAL_PENDING = "Goes away at the next apply"
PAUSED_DETAIL = "Paused until WOT G.I.M supports this game version"


def _scenery_detail_matches(ini: Any, shadows_cfg: dict[str, Any]) -> bool:
    return bool(getattr(ini, "scenery_distance_detail", False)) == bool(shadows_cfg.get("sharp_scenery_shadows"))


def _logs_match(log_level: Any, shadows_cfg: dict[str, Any]) -> bool:
    try:
        on = int(log_level) > 0
    except (ValueError, TypeError):
        on = True
    return on == bool(shadows_cfg.get("diagnostic_logs", True))


# Setting -> field of the proxy INI. The proxy ignores the parts unless SSRv34 is on, and the wakes without its water.
_REFLECTION_INI = {
    "screen_space_reflections": "ssr_v34",
    "ssr_surface_reflections": "ssr_surfaces",
    "ssr_water_reflections": "ssr_water_rec",
    "ssr_water_shader": "water_surface",
    "water_wakes": "water_wakes",
}


def _reflections_on(ini: Any, key: str) -> bool:
    return bool(getattr(ini, "ssr_v34", False) and getattr(ini, _REFLECTION_INI[key], False)
                and (key != "water_wakes" or getattr(ini, "water_surface", False)))


def _track_mud_on(ini: Any, facts: dict[str, Any]) -> bool:
    return bool(getattr(ini, "track_mud", False) and facts.get("track_mud_tiles"))


def _proxy_detail_matches(ini: Any, shadows_cfg: dict[str, Any]) -> bool:
    return (bool(getattr(ini, "own_tank_sss", False)) == bool(shadows_cfg.get("own_tank_sss", False))
            and bool(getattr(ini, "track_blur", False)) == bool(shadows_cfg.get("track_blur", False))
            and int(getattr(ini, "track_blur_strength", 5)) == shadow_int(shadows_cfg, "track_blur_strength")
            and bool(getattr(ini, "fast_taa", False)) == bool(shadows_cfg.get("fast_taa", False))
            and int(getattr(ini, "taa_sharpness", 0)) == shadow_int(shadows_cfg, "taa_sharpness")
            and bool(getattr(ini, "spread_bone_uploads", False)) == bool(shadows_cfg.get("spread_bone_uploads", False))
            and all(_reflections_on(ini, key) == bool(shadows_cfg.get(key, False)) for key in _REFLECTION_INI)
            and bool(getattr(ini, "sniper_shadow_focus", True)) ==
            bool(shadows_cfg.get("sniper_shadow_focus", shadows_cfg.get("universal_atlas", False))))


def _native_feature_presence(
    key: str, shadows_cfg: dict[str, Any], facts: dict[str, Any],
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
        return present and exe.fixed_split_weights, present
    if key == "extend_shadow_detail":
        present = bool(getattr(exe, "extended_shadow_detail", False)) and bool(getattr(exe, "target_shadow_focus", False))
        return present, present
    if key == "universal_atlas":
        try:
            scale_ok = (ini is not None and int(ini.atlas_scale) == shadow_int(shadows_cfg, "atlas_scale")
                        and _scenery_detail_matches(ini, shadows_cfg)
                        and _proxy_detail_matches(ini, shadows_cfg)
                        and _track_mud_on(ini, facts) == bool(shadows_cfg.get("track_mud", False)))
        except (ValueError, TypeError, OverflowError):
            scale_ok = False
        full = bool(ini_usable and ini.enabled and scale_ok and caster == _CASTER_ATLAS_VALUES)
        effect = bool(
            (recognized and ini is not None and ini.enabled)
            or (caster[0] is not None and caster != (1.0, 0.0))
        )
        return full, effect or full
    if key == "sharp_scenery_shadows":
        present = bool(ini_usable and ini.enabled and getattr(ini, "scenery_distance_detail", False))
        effect = bool(recognized and ini is not None and ini.enabled and getattr(ini, "scenery_distance_detail", False))
        return present, effect or present
    if key == "sniper_shadow_focus":
        enabled = ini is not None and ini.enabled and getattr(ini, key, True)
        return bool(current and enabled), bool((recognized or current) and enabled)
    if key in ("own_tank_sss", "track_blur", "fast_taa", "spread_bone_uploads"):
        present = bool(ini_usable and ini.enabled and getattr(ini, key, False))
        effect = bool(recognized and ini is not None and ini.enabled and getattr(ini, key, False))
        return present, effect or present
    if key == "track_mud":
        enabled = bool(ini is not None and ini.enabled and _track_mud_on(ini, facts))
        return current and enabled, recognized and enabled
    if key in _REFLECTION_INI:
        present = bool(ini_usable and ini.enabled and _reflections_on(ini, key))
        effect = bool(recognized and ini is not None and ini.enabled and _reflections_on(ini, key))
        return present, effect or present
    if key == "cpu_opt":
        full = bool(facts.get("current_cpu_opt") and facts.get("cpu_opt_ini_ok"))
        effect = bool(facts.get("recognized_cpu_opt"))
        return full, effect or full
    if key == "pipeline_hash_opt":
        enabled = bool(facts.get("cpu_opt_ini_ok") and facts.get("cpu_opt_pipeline_hash"))
        full = bool(facts.get("current_cpu_opt") and enabled)
        return full, bool(facts.get("recognized_cpu_opt") and enabled) or full
    return False, False


def _shadow_feature_states(
    shadows_cfg: dict[str, Any],
    core_synced: bool,
    native: dict[str, Any],
    facts: dict[str, Any],
    *,
    data_cache_stale: bool = False,
    particle_duplicates: Sequence[str] = (),
    paused: Sequence[str] = (),
    core_installed: bool = True,
) -> dict[str, dict[str, str]]:
    """Per-control applied state, derived from already-collected status data (no extra I/O)."""
    out: dict[str, dict[str, str]] = {}

    def put(key: str, state: str, detail: str) -> None:
        out[key] = {"state": state, "detail": detail}

    for key in _VFS_FEATURE_KEYS:
        want = bool(shadows_cfg.get(key, False))
        synced = core_synced and not (key == "water_effects" and data_cache_stale)
        if want:
            put(key, "applied" if synced else "pending",
                "In the graphics pack" if synced else "Apply to game to use this")
        elif synced:
            put(key, "off", "Not in the graphics pack")
        elif core_installed:
            put(key, "pending", _REMOVAL_PENDING)
        else:
            put(key, "off", "Not turned on")
    if particle_duplicates and shadows_cfg.get("particle_optimization"):
        put("particle_optimization", "conflict",
            "Also replaced by " + ", ".join(particle_duplicates) + ". Remove that standalone particle mod.")
    for key in paused:
        if key in out:
            put(key, "paused", PAUSED_DETAIL)

    blocked = str(native.get("blocked_reason") or "")
    failed = bool(facts.get("inspect_failed"))
    desired = {k: bool(shadows_cfg.get(k, False)) for k in NATIVE_FEATURE_KEYS}
    for key in NATIVE_FEATURE_KEYS:
        want = desired[key]
        try:
            if want and blocked:
                put(key, "blocked", blocked)
                continue
            if failed:
                put(key, "pending", "Couldn't check the game")
                continue
            if not facts.get("exe_present"):
                if want:
                    put(key, "pending", "WorldOfTanks.exe wasn't found")
                else:
                    put(key, "off", "Not turned on")
                continue
            full, effect = _native_feature_presence(key, shadows_cfg, facts)
            if want:
                put(key, "applied" if full else "pending",
                    "Active in the game" if full else "Apply to game to use this")
            elif effect:
                put(key, "pending", _REMOVAL_PENDING)
            else:
                put(key, "off", "Not turned on")
        except Exception:
            put(key, "pending", "Couldn't check the game")

    return {key: out[key] for key in (*_VFS_FEATURE_KEYS, *NATIVE_FEATURE_KEYS)}


def _wotmod_file_sizes(directory: str) -> dict[str, int] | None:
    """List package files without opening their archives."""
    if not directory:
        return None
    files = {}
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if not entry.name.casefold().endswith(".wotmod"):
                    continue
                try:
                    info = entry.stat()
                except FileNotFoundError:
                    continue  # A build or sync removed the file during this scan.
                if stat.S_ISREG(info.st_mode):
                    files[entry.name] = info.st_size
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except OSError:
        return None
    return files


def get_unified_status(
    game_dir: str,
    out_dir: str,
    config: dict[str, Any],
    prefs_path: str = DEFAULT_PREFS_FILE,
    *,
    include_diagnostics: bool = True,
) -> Status:
    """Return structured status JSON for the Unified Web GUI /api/status endpoint."""
    with batch_sha256_cache(), batch_discovery_cache():
        return _get_unified_status_impl(
            game_dir, out_dir, config, prefs_path=prefs_path, include_diagnostics=include_diagnostics,
        )


def _get_unified_status_impl(
    game_dir: str,
    out_dir: str,
    config: dict[str, Any],
    prefs_path: str = DEFAULT_PREFS_FILE,
    *,
    include_diagnostics: bool = True,
) -> Status:
    config = app_paths.edition_config(config)
    client_info = detect_client_paths(game_dir)
    mods_dir = client_info.get("mods_dir", "")
    version = client_info.get("version", "")
    valid_client = bool(client_info.get("valid", False))

    shadows_cfg = normalize_shadows(config.get("shadows"))
    camo_paths = selected_camo_paths(config)
    include_camos = bool(config.get("include_camos", True) and camo_paths)
    matching_copies = {}
    tank_matches = {}

    def _inspect(w_name: str) -> dict[str, Any]:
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
        "features": {key: bool(shadows_cfg[key]) for key in _VFS_FEATURE_KEYS},
    }

    tanks_list: list[dict[str, Any]] = []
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

    camos_insp = _inspect(CAMOS_WOTMOD)
    c_path = os.path.join(out_dir, CAMOS_WOTMOD)
    selection_matches = False
    camos_error = ""
    if include_camos:
        try:
            camo_specs = resolve_camo_specs(game_dir, camo_paths, effective_camo_scale(config))
            if camos_insp["built"]:
                selection_matches = camo_archive_matches(c_path, camo_specs, config.get("upscale_mode", "ai"))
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

    native_shadow, native_facts = _native_shadow_facts(game_dir, shadows_cfg, client_version=version)
    # Patch day: client-specific graphics wait for an app update; textures and Camera Studio keep working.
    client_match = not valid_client or client_matches_manifest(game_dir)
    paused = [] if client_match else [key for key in (*CLIENT_SPECIFIC_KEYS, *NATIVE_FEATURE_KEYS)
                                      if shadows_cfg.get(key)]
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
    replay_studio = camera_studio_package_status(out_dir, mods_dir, config, game_dir=game_dir)
    sync_plan = plan_sync(game_dir, out_dir, config, native_status=native_shadow,
                          attachments_status=attachments, replay_studio_status=replay_studio,
                          archive_facts=archive_facts)
    shadow_features = _shadow_feature_states(
        shadows_cfg, bool(core_insp["synced"]), native_shadow, native_facts,
        data_cache_stale=sync_plan["data_cache_refresh"],
        particle_duplicates=particle_override_conflicts(mods_dir) if shadows_cfg["particle_optimization"] else (),
        paused=[key for key in paused if key in CLIENT_SPECIFIC_KEYS],
        core_installed=core_insp["client_exists"],
    )

    if camos_error or attachments["error"] or replay_studio["error"] or sync_plan["package_errors"]:
        sync_state = "outdated"
    elif sync_plan["total_actions"] == 0:
        sync_state = "synced"
    elif not core_insp["built"] or not core_insp["client_exists"]:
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

    result = {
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
        "attachments": {**attachments, "wotmod": ATTACHMENT_WOTMOD},
        "replay_studio": replay_studio,
        "wotmod_files": {
            "output": _wotmod_file_sizes(out_dir),
            "installed": _wotmod_file_sizes(mods_dir) if valid_client else None,
        },
        "preferences": {"ok": prefs_ok, "texture_quality": tq_val},
        "game_log_precache": game_log_precache,
        "native_shadow": native_shadow,
        "shadow_features": shadow_features,
        "client_patch": {"match": client_match, "verified_version": SHADOW_CLIENT_VERSION, "paused": paused},
        "defaults": normalize_defaults(config.get("defaults")),
    }
    if include_diagnostics:
        result.update(compute=hw_compute.detect_compute_devices(config.get("upscale_mode", "ai")), git=get_git_info())
    return result


def _check_unified_core(
    out_dir: str,
    config: dict[str, Any],
    active_specs: dict[str, dict[str, Any]],
    game_dir: str,
) -> tuple[bool, str]:
    core_path = os.path.join(out_dir, CORE_WOTMOD)
    if not os.path.isfile(core_path):
        return False, f"Missing {core_path}"

    shadows, _ = effective_core_shadows(game_dir, normalize_shadows(config.get("shadows")))
    profile = config.get("profile", "enthusiast")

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
            wet = {f"res/{member}" for members in WET_PRESETS.values() for member in members}
            if shadows.get("water_effects", True):
                required |= {"res/scripts/item_defs/vehicles/common/trackSlip_effects.xml", *wet}
            elif wet & names:
                return False, f"{CORE_WOTMOD} still holds wet tank presets that are switched off. Apply to rebuild it."
            foam = {f"res/{member}" for members in FOAM_MEMBERS.values() for member in members}
            if shadows["ssr_water_shader"]:
                required |= foam
            elif foam & names:
                return False, f"{CORE_WOTMOD} still holds foam textures that are switched off. Apply to rebuild it."
            dirt = {f"res/{member}" for members in DIRT_MEMBERS.values() for member in members}
            if shadows["wet_tank_shading"]:
                required |= dirt
            elif dirt & names:
                return False, f"{CORE_WOTMOD} still holds wet tank textures that are switched off. Apply to rebuild it."
            # Shaders must match the switches exactly, on or off; anything else is left from an older build.
            expected_shaders = {f"res/{member}" for member in core_shader_members(shadows)}
            required |= expected_shaders

            missing = sorted(required - names)
            if missing:
                return False, f"Missing entries in {CORE_WOTMOD}: {missing}. Apply to rebuild it."
            obsolete = sorted(n for n in names if n.startswith("res/shaders/") and n not in expected_shaders)
            if obsolete:
                return False, (f"{CORE_WOTMOD} still holds shaders that the current settings don't use: {obsolete}. "
                               "Apply to rebuild it.")

            # engine_config.xml
            e_node = decode_packed_xml(zf.read("res/engine_config.xml"))
            actual_mode = e_node.find_value("renderer/StreamedTexturePrecache/Mode")
            if actual_mode != "OFF":
                return False, f"StreamedTexturePrecache/Mode={actual_mode!r}, expected 'OFF'"
            if e_node.find_value("renderer/maxDetailDistance") != 150:
                return False, "renderer/maxDetailDistance != 150"

            # streaming_config.xml
            if profile != "stock":
                vram = VRAM_PROFILES[profile]
                s_node = decode_packed_xml(zf.read("res/streaming_config.xml"))
                if s_node.find("minScale") is not None:
                    return False, "minScale present in streaming_config.xml"
                expected_lr = vram["loadrate"]
                if int(s_node.find_value("loadrate") or 0) != expected_lr:
                    return False, f"streaming loadrate != {expected_lr}"
                if int(s_node.find_value("textures/tanks") or 0) != vram["textures_tanks"]:
                    return False, f"streaming textures/tanks != {vram['textures_tanks']}"

            # texture_detail_levels.xml (all enabled 4K tank rules)
            t_node = decode_packed_xml(zf.read("res/system/data/texture_detail_levels.xml"))
            c_dir = next((c for c in t_node.children if c.name == "directory" and bw_path_matches(c, "content")), None)
            v_dir = next((c for c in t_node.children if c.name == "directory" and bw_path_matches(c, "vehicles")), None)
            if not c_dir or not v_dir:
                return False, "Missing content or vehicles directory in texture_detail_levels.xml"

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

            if "[core-sig:" not in zf.read("meta.xml").decode("utf-8", errors="ignore"):
                return False, f"{CORE_WOTMOD} was made by an older version and has no build signature. Apply to rebuild it."
        # The same signature Apply plans with: settings, build recipe, and the game files it was made from.
        if not core_archive_matches(core_path, game_dir, config):
            return False, (f"{CORE_WOTMOD} is out of date: the settings, the app's build recipe or the game's "
                           "files changed since it was built. Apply to rebuild it.")

        return True, f"ZIP_STORED, {len(names)} entries, TankPort + {len(active_specs)} 4K tank rules verified"
    except Exception as err:
        return False, f"Core verification error: {err}"


def _check_sync_and_collisions(
    out_dir: str,
    mods_dir: str,
    active_specs: dict[str, dict[str, Any]],
    include_camos: bool,
    include_attachments: bool = False,
    include_replay_studio: bool = False,
) -> tuple[bool, str]:
    if not mods_dir or not os.path.isdir(mods_dir):
        return False, f"The game's mods folder wasn't found: {mods_dir}"

    expected_mods = [CORE_WOTMOD] + [spec["wotmod"] for spec in active_specs.values()]
    if include_camos:
        expected_mods.append(CAMOS_WOTMOD)
    if include_attachments:
        expected_mods.append(ATTACHMENT_WOTMOD)
    if include_replay_studio:
        expected_mods.append(REPLAY_STUDIO_WOTMOD)

    for w_name in expected_mods:
        src = os.path.join(out_dir, w_name)
        dst = os.path.join(mods_dir, w_name)
        if not os.path.isfile(src):
            return False, f"Missing built mod: {src}"
        if not os.path.isfile(dst):
            return False, f"Not copied into the game: {dst}"
        if sha256_file(src) != sha256_file(dst):
            return False, f"The copy of {w_name} in the game differs from the one that was built"

    for legacy in SUPERSEDED_WOTMODS:
        if os.path.isfile(os.path.join(mods_dir, legacy)):
            return False, f"An old package is still in the game: {legacy}"

    seen_vfs: dict[str, str] = {}
    collisions: list[str] = []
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
        return False, f"{len(collisions)} file(s) are in more than one package: {collisions[0]}"
    return True, f"{len(expected_mods)} packages in the game, none old, none overlapping"


def run_unified_verification(
    out_dir: str | None = None,
    game_dir: str | None = None,
    config: dict[str, Any] | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Run all unified verification checks and return {"ok": bool, "checks": [...]}."""
    with batch_sha256_cache(), batch_discovery_cache():
        return _run_unified_verification_impl(out_dir=out_dir, game_dir=game_dir, config=config, progress_cb=progress_cb)


def _run_unified_verification_impl(
    out_dir: str | None = None,
    game_dir: str | None = None,
    config: dict[str, Any] | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    cfg = app_paths.edition_config(config if config is not None else ensure_unified_config())
    gdir = game_dir or cfg.get("game_dir", "")
    if out_dir is None:
        from textures.scripts.app_paths import resolve_storage_paths  # noqa: PLC0415

        out_dir = resolve_storage_paths(cfg)["out_dir"]

    active_specs = resolve_albedo_tank_specs(cfg, gdir)
    camo_paths = selected_camo_paths(cfg)
    include_camos = bool(cfg.get("include_camos", True) and camo_paths)
    total_steps = 6
    client_info = detect_client_paths(gdir)
    mods_dir = client_info.get("mods_dir", "")
    shadows_cfg = normalize_shadows(cfg.get("shadows"))

    checks: list[dict[str, Any]] = []

    def _step(idx: int, msg: str) -> None:
        if progress_cb is not None:
            progress_cb({"phase": "verify", "current": idx, "total": total_steps, "message": msg})

    _step(1, "Checking preferences.xml")
    ok_prefs, _tq, prefs_detail = _read_preferences_tq()
    checks.append({"name": "Game settings file", "ok": ok_prefs, "detail": prefs_detail})

    _step(2, f"Checking {CORE_WOTMOD}")
    ok_core, core_detail = _check_unified_core(out_dir, cfg, active_specs, gdir)
    core_check = {"name": "Graphics pack", "ok": ok_core, "detail": core_detail}
    if not ok_core:
        # Offer Apply only for packs the planner would actually rebuild.
        try:
            if not core_archive_matches(os.path.join(out_dir, CORE_WOTMOD), gdir, cfg):
                core_check["repair"] = "core_build"
        except (OSError, ValueError, KeyError):
            pass  # Keep the original diagnostic if the recipe cannot be read.
    checks.append(core_check)

    _step(3, "Checking texture & camo .wotmods")
    try:
        camo_specs = resolve_camo_specs(gdir, camo_paths, effective_camo_scale(cfg)) if include_camos else []
        # A graphics-only profile has no texture archives to inspect.
        ok_tex = True
        if active_specs or include_camos:
            ok_tex = check_texture_wotmods(out_dir, target_tank="all", texconv_path=DEFAULT_TEXCONV,
                                          tank_specs=active_specs, include_camos=include_camos, camo_specs=camo_specs)
        if include_camos and not camo_archive_matches(os.path.join(out_dir, CAMOS_WOTMOD), camo_specs, cfg.get("upscale_mode", "ai")):
            print("[FAIL] Camouflage build does not match the current selection and client sources.")
            ok_tex = False
    except ValueError as err:
        print(f"[FAIL] {err}")
        ok_tex = False
    checks.append({
        "name": "Tank and camouflage packages",
        "ok": ok_tex,
        "detail": f"Packed correctly for {len(active_specs)} tanks",
    })

    attachments = attachment_package_status(gdir, out_dir, mods_dir, cfg, verify_members=True)
    if attachments["selected_count"] or attachments["installed"]:
        checks.append({
            "name": "3D attachments package",
            "ok": not attachments["error"] and not attachments["action"],
            "detail": attachments["error"] or (
                f"Not applied yet ({attachments['action']})" if attachments["action"] else "The installed package is up to date"
            ),
        })

    replay_studio = camera_studio_package_status(out_dir, mods_dir, cfg, game_dir=gdir)
    if replay_studio["enabled"] or replay_studio["installed"]:
        studio_ok = not replay_studio["error"] and not replay_studio["action"]
        studio_detail = replay_studio["error"] or (
            f"Not applied yet ({replay_studio['action']})" if replay_studio["action"] else "Checked and fine"
        )
        if studio_ok:
            studio_path = os.path.join(out_dir, REPLAY_STUDIO_WOTMOD)
            try:
                with zipfile.ZipFile(studio_path, "r") as zf:
                    if any(info.compress_type != zipfile.ZIP_STORED for info in zf.infolist()):
                        studio_ok = False
                        studio_detail = f"{REPLAY_STUDIO_WOTMOD} has compressed entries, must be ZIP_STORED"
                    else:
                        names = set(zf.namelist())
                        needed = {REPLAY_CAM_MOD_ENTRY, *(f"{STUDIO_PACKAGE}/{s}c" for s in STUDIO_SCRIPTS)}
                        missing = sorted(needed - names)
                        if missing:
                            studio_ok = False
                            studio_detail = f"Missing entries in {REPLAY_STUDIO_WOTMOD}: {missing}"
            except (OSError, zipfile.BadZipFile) as err:
                studio_ok = False
                studio_detail = f"Could not inspect {REPLAY_STUDIO_WOTMOD}: {err}"
        checks.append({
            "name": "Camera Studio package",
            "ok": studio_ok,
            "detail": studio_detail,
        })

    _step(4, "Checking client sync & VFS collisions")
    ok_sync, sync_detail = _check_sync_and_collisions(
        out_dir, mods_dir, active_specs, include_camos, bool(attachments["selected_count"]),
        bool(replay_studio["enabled"]),
    )
    checks.append({"name": "Packages in the game", "ok": ok_sync, "detail": sync_detail})
    if client_info["valid"]:
        from unified.core.publish import verify_installed  # noqa: PLC0415

        installed = verify_installed(gdir, mods_dir)
        for problem in installed["problems"]:
            print(f"[FAIL] {problem}")
        checks.append({"name": "Installed files", "ok": installed["ok"], "detail": installed["detail"]})
        cache_stale = game_data_cache.is_stale(gdir, client_info["version"], game_data_cache.installed_override(mods_dir))
        checks.append({
            "name": "Vehicle data cache",
            "ok": not cache_stale,
            "detail": "Apply to game to refresh the vehicle data cache" if cache_stale else "Up to date",
        })

    _step(5, "Checking tank texture overrides")
    tank_badge_map = {t.get("key"): bool(t.get("mark_badges", False)) for t in cfg.get("tanks", []) if t.get("key")}
    legacy_tanks = [
        spec["wotmod"] for t_key, spec in active_specs.items()
        if not tank_archive_matches(os.path.join(out_dir, spec["wotmod"]), spec, tank_badge_map.get(t_key, False), gdir, cfg)
    ]
    checks.append({
        "name": "Tank packages",
        "ok": not legacy_tanks,
        "detail": f"Need a rebuild: {', '.join(legacy_tanks)}" if legacy_tanks else "Colour and surface detail are sharper",
    })

    _step(6, "Checking the graphics patch")
    native = _inspect_native_shadow(gdir, shadows_cfg)
    ok_native = native["exe_state"] not in ("MISSING", "MISMATCH")
    checks.append({
        "name": "Graphics patch",
        "ok": ok_native,
        "detail": (
            f"Game program: {native['exe_state']}. "
            f"Shadow proxy: {'installed' if native['proxy_installed'] else 'not installed'}. "
            f"CPU optimizer: {'installed' if native.get('cpu_opt_installed') else 'not installed'}. "
            f"High-resolution shadows: {native['atlas_scale']}×."
        ),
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
        print(f"[INFO] {count} WOT G.I.M package(s) remain in old version folder(s) {folders}; "
              "run unified_core.py --clean-stale-versions to review")
        checks.append({"name": "Older game versions", "ok": True,
                       "detail": f"{count} WOT G.I.M package(s) are left in folders of older game versions ({folders}). "
                                 "Settings > Storage can remove them."})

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
