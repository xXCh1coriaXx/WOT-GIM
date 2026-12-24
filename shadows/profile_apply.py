"""Headless status, staging, profile apply and restore operations."""

from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import shutil
import struct
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

from shadows.build import (
    CLIENT_VERSION, EFFECT_SPECS, TAA_EXPERIMENT_SPECS, MOD_DIRECTORY, MOD_NAME, PROJECT_DIR, PROFILE_STATE,
    ModPackageIndex, check_client, index_mod_packages, make_mod, scan_resource_conflicts, validate_mod_package,
)
from shadows.resource_probe import MOD_RESOURCE
from shadows.profile_transaction import ProfileTransaction, profile_lock, read_file
from shadows.patch_water_effects import TRACKSLIP_WOTMOD_MEMBER, verified_water_package
from shadows.patch_xml_optimizations import (
    ENGINE_BACKUP, STREAMING_BACKUP, STREAMING_MODES, TDL_PKG_MEMBER, TERRAIN2_PKG_MEMBER,
    build_visual_xml_wotmod, has_4k_texture_mods, inspect_engine_config, inspect_streaming_config,
    patch_engine_config, patch_streaming_config, restore_streaming_config, verify_visual_wotmod_bytes,
)
from shadows.proxy_config import (
    CPU_OPT_INI_KEYS as CPU_OPT_INI_KEYS,
    RETIRED_INI_KEYS as RETIRED_INI_KEYS,
    ProxySettings,
    load_ini,
    save_ini,
)
from shadows.exe_patches import (
    LEGACY_PROXY_SHA256, STOCK_EXE_SHA256, TARGET_SHADOW_FOCUS_RANGE, _exe_patch_regions,
    _file_sha256, _matches_verified_exe, is_wot_running,
    inspect_exe_binary, patch_exe_on_disk, restore_stock_exe,
)
from shadows.cpu_opt.build_cpu_opt import verify_cpu_opt_pe
from shadows.proxy.build_proxy import PROXY_DIR, proxy_source_id, verify_proxy_pe

MOD_FOLDER = Path("mods") / MOD_DIRECTORY
MOD_REL_PATH = MOD_FOLDER / MOD_NAME
WATER_MOD_REL_PATH = MOD_FOLDER / "zz_eu_all_tanks_water_effects.wotmod"
VISUAL_MOD_REL_PATH = MOD_FOLDER / "zz_eu_visual_optimizations.wotmod"
LOOSE_TDL_REL_PATH = Path("res_mods") / MOD_DIRECTORY / TDL_PKG_MEMBER
LOOSE_TDL_HASH = PROFILE_STATE / "texture_detail_levels.sha256"
DIST_WOTMOD = PROJECT_DIR / "dist" / MOD_NAME
DIST_WATER_WOTMOD = PROJECT_DIR / "dist" / WATER_MOD_REL_PATH.name
DIST_VISUAL_WOTMOD = PROJECT_DIR / "dist" / VISUAL_MOD_REL_PATH.name
DIST_PROXY_DLL = PROJECT_DIR / "dist/proxy/d3d11.dll"
DIST_CPU_OPT_DLL = PROJECT_DIR / "dist/cpu_opt/version.dll"
DIST_CPU_OPT_INI = PROJECT_DIR / "dist/cpu_opt/wot_cpu_opt.ini"
EXE_REL_PATH = Path("win64/WorldOfTanks.exe")
EXE_BACKUP = PROFILE_STATE / "WorldOfTanks.exe.bak"
DLL_REL_PATH = Path("win64/d3d11.dll")
INI_REL_PATH = Path("win64/eu_shadow_proxy.ini")
CPU_OPT_DLL_REL_PATH = Path("win64/version.dll")
CPU_OPT_INI_REL_PATH = Path("win64/wot_cpu_opt.ini")
ENGINE_REL_PATH = Path("res/engine_config.xml")
STREAMING_REL_PATH = Path("res/streaming_config.xml")
MANAGED_FILES = {
    EXE_REL_PATH, EXE_BACKUP, DLL_REL_PATH, INI_REL_PATH,
    CPU_OPT_DLL_REL_PATH, CPU_OPT_INI_REL_PATH,
    ENGINE_REL_PATH, ENGINE_BACKUP,
    STREAMING_REL_PATH, STREAMING_BACKUP, MOD_REL_PATH, WATER_MOD_REL_PATH, VISUAL_MOD_REL_PATH,
    LOOSE_TDL_REL_PATH, LOOSE_TDL_HASH,
}
WATER_RESOURCES = {TRACKSLIP_WOTMOD_MEMBER}
TEXTURE_RESOURCE = f"res/{TDL_PKG_MEMBER}"
TERRAIN_RESOURCE = f"res/{TERRAIN2_PKG_MEMBER}"
UNIVERSAL_ATLAS_SCALES = (2, 3, 4)
PROXY_INI_MARKER = "eu_shadow_proxy.ini".encode("utf-16-le")
CPU_OPT_INI_MARKER = "wot_cpu_opt.ini".encode("utf-16-le")

OLD_CONTACT_RESOURCES = {f"res/shaders/std_effects/ss_shadows.{level}.dx11.fxo" for level in (10, 11)}
OLD_SSR_RESOURCES = {"res/shaders/std_effects/ssr.10.dx11.fxo"}

def shader_resources(probe: bool = False) -> set[str]:
    resources = {f"res/{spec.path}" for spec in EFFECT_SPECS}
    if probe:
        resources.add(MOD_RESOURCE)
    return resources

def shader_variant(path: Path) -> tuple[str, set[str]]:
    if not path.is_file():
        return "Not installed", set()
    try:
        with ZipFile(path) as package:
            members = set(package.namelist())
        probe = MOD_RESOURCE in members
        expected = shader_resources(probe) | ((OLD_CONTACT_RESOURCES | OLD_SSR_RESOURCES) & members)
        # Recognize the complete previous standalone layout during upgrade/removal.
        old_taa = {f"res/{spec.path}" for spec in TAA_EXPERIMENT_SPECS}
        if old_taa <= members:
            expected |= old_taa
        validate_mod_package(path.read_bytes(), expected)
    except (BadZipFile, OSError, ValueError):
        return "Unrecognized package", set()
    return "Diagnostic probe" if probe else "Dynamic shadows", expected

def visual_package_resources(contents: bytes) -> set[str]:
    with ZipFile(BytesIO(contents)) as package:
        # Builds before December 2026 also carried texture rules.
        resources = {TERRAIN_RESOURCE} | ({TEXTURE_RESOURCE} & set(package.namelist()))
    validate_mod_package(contents, resources)
    return resources

def proxy_build_id(path: Path) -> str | None:
    """Read metadata without loading the DLL. Never use the stamp as proof of ownership."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    match = re.search(rb"WOTGIM-BUILD:((?:[0-9a-f]{12}(?:-dirty)?|unknown):[0-9a-f]{12})\x00", data)
    return match[1].decode("ascii") if match else None


def proxy_build_status(installed: Path) -> dict:
    app = proxy_build_id(DIST_PROXY_DLL)
    stale = False
    if app and (PROXY_DIR / "build_proxy.py").is_file():
        try:
            stale = app.split(":")[1] != proxy_source_id(PROXY_DIR)
        except OSError:
            pass  # Source files may be absent from packaged installations.
    return {"proxy_build": proxy_build_id(installed), "proxy_app_build": app, "proxy_build_stale": stale}


def proxy_artifact_status(path: Path) -> tuple[bool, bool]:
    if not path.is_file():
        return False, False
    installed = _file_sha256(path)
    current = DIST_PROXY_DLL.is_file() and installed == _file_sha256(DIST_PROXY_DLL)
    # An earlier local build leaves dist/ once rebuilt; it still embeds this proxy's INI name.
    ours = current or installed in LEGACY_PROXY_SHA256 or PROXY_INI_MARKER in path.read_bytes()
    return current, ours


def cpu_opt_artifact_status(path: Path) -> tuple[bool, bool]:
    if not path.is_file():
        return False, False
    installed = _file_sha256(path)
    current = DIST_CPU_OPT_DLL.is_file() and installed == _file_sha256(DIST_CPU_OPT_DLL)
    ours = current or CPU_OPT_INI_MARKER in path.read_bytes()
    return current, ours

def _loose_tdl_digest(contents: bytes) -> bytes:
    return sha256(contents).hexdigest().encode("ascii")

def _loose_tdl_is_external(client: Path, contents: bytes | None) -> bool:
    """Earlier builds could write this file and recorded its digest; anything else belongs to the user."""
    return contents is not None and read_file(client / LOOSE_TDL_HASH) != _loose_tdl_digest(contents)

def _effective_streaming_mode(
    client: Path, profile: str, settings: ProxySettings, *, mod_index: ModPackageIndex | None = None,
) -> str:
    if profile == "stock":
        return "stock"
    if settings.streaming_mode is not None:
        if settings.streaming_mode not in STREAMING_MODES:
            raise ValueError(f"Unsupported streaming mode: {settings.streaming_mode!r}")
        return settings.streaming_mode
    return "enthusiast" if has_4k_texture_mods(client, mod_index=mod_index) else "stock"

def collect_status(client: Path) -> dict[str, object]:
    exe_path = client / "win64/WorldOfTanks.exe"
    bak_path = client / EXE_BACKUP
    dll_path = client / "win64/d3d11.dll"
    ini_path = client / "win64/eu_shadow_proxy.ini"
    cpu_dll_path = client / CPU_OPT_DLL_REL_PATH
    cpu_ini_path = client / CPU_OPT_INI_REL_PATH
    mod_path = client / MOD_REL_PATH
    water_mod_path = client / WATER_MOD_REL_PATH
    visual_mod_path = client / VISUAL_MOD_REL_PATH

    exe_info = inspect_exe_binary(exe_path)
    ini_settings = load_ini(ini_path)
    dll_ok, dll_recognized = proxy_artifact_status(dll_path)
    cpu_dll_ok, cpu_dll_recognized = cpu_opt_artifact_status(cpu_dll_path)
    water_mod_ok = matches_artifact(water_mod_path, DIST_WATER_WOTMOD)
    engine_cfg = inspect_engine_config(client)
    streaming_cfg = inspect_streaming_config(client)
    mod_index = index_mod_packages(client / MOD_FOLDER)
    has_4k = has_4k_texture_mods(client, mod_index=mod_index)
    shader_name, shader_members = shader_variant(mod_path)
    shader_artifact_folder = DIST_WOTMOD.parent
    if MOD_RESOURCE in shader_members:
        shader_artifact_folder /= "probe"
    shader_artifact = shader_artifact_folder / MOD_NAME
    mod_ok = matches_artifact(mod_path, shader_artifact)
    conflict_targets = {MOD_NAME: shader_members or shader_resources()}
    if water_mod_path.is_file():
        conflict_targets[WATER_MOD_REL_PATH.name] = WATER_RESOURCES
    visual_mod_ok = False
    visual_variant = "Not installed"
    if visual_mod_path.is_file():
        visual_bytes = visual_mod_path.read_bytes()
        try:
            members = visual_package_resources(visual_bytes)
        except (BadZipFile, OSError, ValueError):
            visual_variant = "Unrecognized package"
        else:
            conflict_targets[VISUAL_MOD_REL_PATH.name] = members
            vinfo = verify_visual_wotmod_bytes(client, visual_bytes)
            visual_mod_ok = vinfo["up_to_date"]
            visual_variant = "Terrain blending" if vinfo["valid"] else "Unrecognized package"
    raw_conflicts = (
        scan_resource_conflicts(client, conflict_targets, mod_index=mod_index)
        if mod_index.folder.is_dir() else []
    )
    conflicts = [c.message for c in raw_conflicts]

    return {
        "client": str(client),
        "wot_running": is_wot_running(),
        "exe_state": exe_info.state,
        "exe_details": exe_info.details,
        "godrays_patched": exe_info.godrays_patched,
        "asm_patched": exe_info.asm_patched,
        "dynamic_dist": exe_info.dynamic_dist,
        "extended_shadow_detail": exe_info.extended_shadow_detail,
        "bak_exists": bak_path.is_file(),
        **proxy_build_status(dll_path),
        "dll_installed": dll_path.is_file(),
        "dll_up_to_date": dll_ok,
        "dll_recognized": dll_recognized,
        "ini_exists": ini_path.is_file(),
        "cpu_opt_installed": cpu_dll_path.is_file(),
        "cpu_opt_up_to_date": cpu_dll_ok,
        "cpu_opt_recognized": cpu_dll_recognized,
        "cpu_opt_ini_exists": cpu_ini_path.is_file(),
        "ini": ini_settings,
        "mod_installed": mod_path.is_file(),
        "mod_up_to_date": mod_ok,
        "shader_variant": shader_name,
        "shader_reference_available": shader_artifact.is_file(),
        "conflicts": conflicts,
        "pending_profile": (client / PROFILE_STATE / "pending.zip").is_file(),
        "previous_profile": (client / PROFILE_STATE / "previous.zip").is_file(),
        "water_mod_installed": water_mod_path.is_file(),
        "water_mod_up_to_date": water_mod_ok,
        "visual_mod_installed": visual_mod_path.is_file(),
        "visual_mod_up_to_date": visual_mod_ok,
        "visual_variant": visual_variant,
        "engine_config": engine_cfg,
        "streaming_config": streaming_cfg,
        "has_4k_mods": has_4k,
    }

PROFILE_NAMES = {"universal": "Universal", "replay": "Replay Original", "stock": "Stock"}

STREAMING_LABELS = {
    "stock": "Stock",
    "midrange": "Midrange (8 GB VRAM)",
    "enthusiast": "Enthusiast (16 GB+ VRAM)",
}

STREAMING_FROM_LABEL = {label: key for key, label in STREAMING_LABELS.items()}

def matches_artifact(installed: Path, artifact: Path) -> bool:
    return installed.is_file() and artifact.is_file() and _file_sha256(installed) == _file_sha256(artifact)

def ensure_game_closed() -> None:
    if is_wot_running():
        from unified.core.errors import GameRunningError

        raise GameRunningError("Close World of Tanks before switching profiles")

def check_managed_assets(client: Path) -> None:
    dll = client / DLL_REL_PATH
    if dll.exists() and not proxy_artifact_status(dll)[1]:
        raise ValueError(f"Cannot identify {dll} as this project's proxy. Move it out of win64 before switching.")
    cpu_dll = client / CPU_OPT_DLL_REL_PATH
    if cpu_dll.exists() and not cpu_opt_artifact_status(cpu_dll)[1]:
        raise ValueError(f"Cannot identify {cpu_dll} as this project's CPU optimizer. Move it out of win64 before switching.")
    if (client / MOD_REL_PATH).exists() and not shader_variant(client / MOD_REL_PATH)[1]:
        raise ValueError(f"Unrecognized shader package at {client / MOD_REL_PATH}")
    water = read_file(client / WATER_MOD_REL_PATH)
    if water is not None:
        validate_mod_package(water, WATER_RESOURCES)
    visual = read_file(client / VISUAL_MOD_REL_PATH)
    if visual is not None:
        visual_package_resources(visual)

def stage_client_files(
    client: Path,
    stage: Path,
    settings: ProxySettings,
    *,
    profile: str,
    streaming_mode: str,
) -> dict[Path, bytes | None]:
    exe_info = inspect_exe_binary(client / EXE_REL_PATH)
    if exe_info.state in ("MISSING", "MISMATCH"):
        raise ValueError(f"Unsupported game executable: {exe_info.details}")
    engine = inspect_engine_config(client)
    if engine["state"] in ("MISSING", "MISMATCH"):
        raise ValueError(f"Cannot validate engine_config.xml: {engine['details']}")
    streaming = inspect_streaming_config(client)
    if streaming["state"] in ("MISSING", "MISMATCH"):
        raise ValueError(f"Cannot validate streaming_config.xml: {streaming['details']}")

    desired = {
        DLL_REL_PATH: None,
        INI_REL_PATH: None,
        CPU_OPT_DLL_REL_PATH: None,
        CPU_OPT_INI_REL_PATH: None,
    }
    replay = profile == "replay"
    universal = profile == "universal"
    if universal and settings.cpu_opt:
        try:
            verify_cpu_opt_pe(DIST_CPU_OPT_DLL)
        except (FileNotFoundError, struct.error, IndexError, UnicodeError, ValueError) as error:
            raise ValueError(f"Invalid CPU optimizer DLL: {DIST_CPU_OPT_DLL}") from error
        if not DIST_CPU_OPT_INI.is_file():
            raise ValueError(f"Missing CPU optimizer INI: {DIST_CPU_OPT_INI}")
        desired[CPU_OPT_DLL_REL_PATH] = DIST_CPU_OPT_DLL.read_bytes()
        desired[CPU_OPT_INI_REL_PATH] = cpu_opt_ini_with_log_level(DIST_CPU_OPT_INI.read_bytes(), settings.log_level)
    universal_atlas = universal and settings.universal_atlas
    if universal_atlas and settings.atlas_scale not in UNIVERSAL_ATLAS_SCALES:
        raise ValueError("Choose a 2×, 3×, or 4× atlas for Universal.")
    if replay or universal_atlas:
        try:
            verify_proxy_pe(DIST_PROXY_DLL)
        except (FileNotFoundError, struct.error, IndexError, UnicodeError, ValueError) as error:
            raise ValueError(f"Invalid proxy DLL: {DIST_PROXY_DLL}") from error
        desired[DLL_REL_PATH] = DIST_PROXY_DLL.read_bytes()
        staged_ini = stage / INI_REL_PATH
        if (client / INI_REL_PATH).is_file():
            staged_ini.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(client / INI_REL_PATH, staged_ini)
        proxy_settings = replace(settings, enabled=True, universal_atlas=False) if replay else ProxySettings(
            universal_atlas=True,
            binary_patch=False,
            atlas_scale=settings.atlas_scale,
            scenery_distance_detail=settings.scenery_distance_detail,
            sniper_shadow_focus=settings.sniper_shadow_focus,
            own_tank_sss=settings.own_tank_sss,
            fast_taa=settings.fast_taa,
            taa_sharpness=settings.taa_sharpness,
            foliage_cull=settings.foliage_cull,
            ssr_v34=settings.ssr_v34,
            ssr_surfaces=settings.ssr_surfaces,
            ssr_water_rec=settings.ssr_water_rec,
            water_surface=settings.water_surface,
            log_level=settings.log_level,
            caster_bias_scale=1.0,
            caster_fixed_bias_cancel=0.0,
        )
        save_ini(staged_ini, proxy_settings)
        desired[INI_REL_PATH] = staged_ini.read_bytes()

    universal_shadow_patch = universal and settings.universal_shadow_patch
    if settings.extend_shadow_detail and not universal_shadow_patch:
        raise ValueError("Extended detailed shadows require Universal's extended shadow distances.")
    patch_replay_exe = replay and settings.patch_disk
    any_uni_exe = universal_shadow_patch or universal_atlas
    patch_exe = any_uni_exe or patch_replay_exe
    shadow_settings = ProxySettings(extend_shadow_detail=settings.extend_shadow_detail)
    exe_matches = any_uni_exe and _matches_verified_exe(
        client / EXE_REL_PATH,
        _exe_patch_regions(
            shadow_settings,
            keep_stock_caster=not universal_atlas,
            keep_stock_distances=not universal_shadow_patch,
        ),
    )
    if not exe_matches and (patch_exe or exe_info.state != "STOCK"):
        staged_exe = stage / EXE_REL_PATH
        staged_exe.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(client / EXE_REL_PATH, staged_exe)
        if exe_info.state != "STOCK":
            restore_stock_exe(staged_exe)
        if _file_sha256(staged_exe) != STOCK_EXE_SHA256:
            raise ValueError(f"Shadow tuning requires the verified stock executable for {CLIENT_VERSION}")
        if any_uni_exe:
            patch_exe_on_disk(
                staged_exe,
                shadow_settings,
                keep_stock_caster=not universal_atlas,
                keep_stock_distances=not universal_shadow_patch,
            )
            expected = ("SHADOWS_ONLY",) if universal_shadow_patch else ("CASTER_ONLY",)
        elif patch_replay_exe:
            patch_exe_on_disk(staged_exe, settings)
            expected = ("STOCK", "SHADOWS_ONLY", "VISUALS_ONLY", "PARTIAL", "PATCHED")
        else:
            expected = ("STOCK",)
        staged_info = inspect_exe_binary(staged_exe)
        if staged_info.state not in expected or (
            any_uni_exe
            and (
                (staged_info.caster_bias_scale, staged_info.caster_fixed_cancel)
                != ((0.2, 0.0001) if universal_atlas else (1.0, 0.0))
                or staged_info.godrays_patched
                or staged_info.asm_patched
                or staged_info.extended_shadow_detail != settings.extend_shadow_detail
                or staged_info.target_shadow_focus != settings.extend_shadow_detail
                or staged_info.fixed_split_weights != universal_shadow_patch
            )
        ):
            raise ValueError("Staged executable did not verify")
        desired[EXE_REL_PATH] = staged_exe.read_bytes()
        if patch_exe and exe_info.state == "STOCK" and (not (client / EXE_BACKUP).exists() or _file_sha256(client / EXE_BACKUP) != STOCK_EXE_SHA256):
            desired[EXE_BACKUP] = (client / EXE_REL_PATH).read_bytes()

    if streaming_mode != "stock" or engine["state"] in ("OPTIMIZED", "STREAMING_ONLY"):
        staged_engine = stage / ENGINE_REL_PATH
        staged_engine.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(client / ENGINE_REL_PATH, staged_engine)
        if (client / ENGINE_BACKUP).is_file():
            (stage / ENGINE_BACKUP).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(client / ENGINE_BACKUP, stage / ENGINE_BACKUP)
        patch_engine_config(stage, streaming_mode=streaming_mode)
        expected_eng = ("STREAMING_ONLY",) if streaming_mode != "stock" else ("STOCK", "CUSTOM")
        staged_eng = inspect_engine_config(stage)
        if staged_eng["state"] not in expected_eng or (
            streaming_mode != "stock"
            and (not staged_eng["precache_off"] or not staged_eng["streaming_tuned"])
        ):
            raise ValueError("Staged engine configuration did not verify")
        desired[ENGINE_REL_PATH] = staged_engine.read_bytes()
        if (stage / ENGINE_BACKUP).is_file() and not (client / ENGINE_BACKUP).is_file():
            desired[ENGINE_BACKUP] = (stage / ENGINE_BACKUP).read_bytes()

    if streaming_mode != "stock" or streaming["state"] in ("MIDRANGE", "ENTHUSIAST"):
        staged_streaming = stage / STREAMING_REL_PATH
        staged_streaming.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(client / STREAMING_REL_PATH, staged_streaming)
        if (client / STREAMING_BACKUP).is_file():
            (stage / STREAMING_BACKUP).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(client / STREAMING_BACKUP, stage / STREAMING_BACKUP)
        if streaming_mode != "stock":
            patch_streaming_config(stage, streaming_mode)
        else:
            restore_streaming_config(stage)
        expected_strm = (streaming_mode.upper(),) if streaming_mode != "stock" else ("STOCK", "CUSTOM")
        staged_strm = inspect_streaming_config(stage)
        if staged_strm["state"] not in expected_strm:
            raise ValueError("Staged streaming configuration did not verify")
        desired[STREAMING_REL_PATH] = staged_streaming.read_bytes()
        if (stage / STREAMING_BACKUP).is_file() and not (client / STREAMING_BACKUP).is_file():
            desired[STREAMING_BACKUP] = (stage / STREAMING_BACKUP).read_bytes()

    return desired

def cpu_opt_ini_with_log_level(raw: bytes, log_level: int) -> bytes:
    """The shipped CPU optimizer INI with its LogLevel set (0 turns off its diagnostic logs)."""
    text, count = re.subn(rb"(?mi)^(\s*LogLevel\s*=\s*)\d+", rb"\g<1>" + str(max(0, min(2, int(log_level)))).encode(), raw, count=1)
    if not count:
        raise ValueError("CPU optimizer INI has no LogLevel line")
    return text


def apply_profile(client: Path, profile: str, settings: ProxySettings, *, probe: bool = False,
                  shader_package: bytes | None = None, preview: bool = False,
                  excluded_conflict: tuple[Path, str] | None = None) -> list[str]:
    name = PROFILE_NAMES[profile]
    client = client.resolve()
    with profile_lock(client):
        ensure_game_closed()
        check_client(client)
        transaction = ProfileTransaction(client, MANAGED_FILES)
        if preview and transaction.pending.is_file():
            raise RuntimeError("An interrupted profile switch needs recovery. Use Restore Previous before previewing.")
        recovered = not preview and transaction.recover()
        check_managed_assets(client)
        if not (client / MOD_FOLDER).is_dir():
            raise ValueError(f"Missing EU mod folder: {client / MOD_FOLDER}")
        enabled = profile != "stock"
        mod_index = index_mod_packages(client / MOD_FOLDER) if enabled else None
        eff_streaming_mode = _effective_streaming_mode(client, profile, settings, mod_index=mod_index)
        use_shader = enabled and settings.use_wotmod
        use_water = enabled and settings.use_water_mod
        use_visual = enabled and settings.use_visual_mod
        loose_tdl = read_file(client / LOOSE_TDL_REL_PATH)
        external_loose_tdl = _loose_tdl_is_external(client, loose_tdl)
        resources = {}
        if use_shader:
            resources[MOD_NAME] = shader_resources(probe)
        if use_water:
            resources[WATER_MOD_REL_PATH.name] = WATER_RESOURCES
        if use_visual:
            resources[VISUAL_MOD_REL_PATH.name] = {TERRAIN_RESOURCE}
        conflict_index = mod_index
        if excluded_conflict is not None:
            excluded_path, expected_digest = excluded_conflict
            excluded_path = excluded_path.resolve()
            if not excluded_path.is_file() or _file_sha256(excluded_path) != expected_digest:
                raise RuntimeError("Unified core changed before conflict inspection")
            conflict_index = ModPackageIndex(mod_index.folder, tuple(
                package for package in mod_index.packages if package.path.resolve() != excluded_path
            ))
        conflicts = scan_resource_conflicts(client, resources, mod_index=conflict_index)
        if conflicts:
            raise ValueError("\n".join(conflict.message for conflict in conflicts))

        tuning_changes = []
        with TemporaryDirectory(prefix="shadow-port-") as temp:
            stage = Path(temp)
            desired = stage_client_files(
                client,
                stage,
                settings,
                profile=profile,
                streaming_mode=eff_streaming_mode,
            )
            if preview:
                for path, inspect, key, label in (
                    (ENGINE_REL_PATH, inspect_engine_config, "precache_mode", "Texture precache"),
                    (STREAMING_REL_PATH, inspect_streaming_config, "loadrate", "Streaming loadrate"),
                ):
                    if path in desired:
                        current = inspect(client).get(key)
                        planned = inspect(stage).get(key)
                        if current != planned:
                            tuning_changes.append(f"{label}: {current} -> {planned}")
            desired.update({MOD_REL_PATH: None, WATER_MOD_REL_PATH: None, VISUAL_MOD_REL_PATH: None})
            if not external_loose_tdl:
                desired[LOOSE_TDL_REL_PATH] = None
                desired[LOOSE_TDL_HASH] = None
            if use_shader:
                if shader_package is None:
                    shader_package = make_mod(client, probe=probe, reuse_verified=True)
                else:
                    validate_mod_package(shader_package, resources[MOD_NAME])
                desired[MOD_REL_PATH] = shader_package
            if use_water:
                desired[WATER_MOD_REL_PATH] = verified_water_package(client)
            if use_visual:
                visual = stage / VISUAL_MOD_REL_PATH.name
                build_visual_xml_wotmod(client, visual)
                desired[VISUAL_MOD_REL_PATH] = visual.read_bytes()
        if preview:
            changes = []
            for relative, contents in desired.items():
                current = read_file(client / relative)
                if current == contents:
                    continue
                action = "Remove" if contents is None else "Add" if current is None else "Update"
                changes.append(f"{action} {relative}")
        else:
            ensure_game_closed()
            changes = transaction.apply(desired, expected={LOOSE_TDL_REL_PATH: loose_tdl})

    logs = ["Recovered an interrupted profile switch."] if recovered else []
    if preview:
        logs.append(f"{name} preview" if changes else f"{name} preview (no file changes)")
    else:
        logs.append(f"{name} active" if changes else f"{name} already active")
    if not preview and desired.get(DLL_REL_PATH) is not None:
        build = proxy_build_id(client / DLL_REL_PATH)
        logs.append(f"Installed shadow proxy WOTGIM-BUILD:{build}" if build else "Installed shadow proxy (unknown build)")
    if profile == "universal" and settings.universal_shadow_patch:
        logs.append(f"Extended shadow distances ({settings.dynamic_shadow_distance:g} m dynamic, {settings.tree_shadow_distance:g} m trees).")
        if settings.extend_shadow_detail:
            logs.append("Tighter near shadow cascade with extended second cascade.")
            logs.append(f"Camera-target shadow focus up to {TARGET_SHADOW_FOCUS_RANGE:g} m.")
    if profile == "universal" and settings.universal_atlas:
        logs.append(f"Universal atlas proxy ({settings.atlas_scale}× D32 requested) with executable caster alignment.")
    if profile == "universal" and settings.cpu_opt:
        logs.append("CPU & Frame-Time Optimizer (version.dll + wot_cpu_opt.ini).")
    if enabled and eff_streaming_mode != "stock":
        logs.append(f"4K texture streaming profile ({eff_streaming_mode}).")
    logs.extend(tuning_changes)
    if external_loose_tdl:
        logs.append(f"Keep external texture override {LOOSE_TDL_REL_PATH}.")
    logs.extend(str(path) for path in changes)
    return logs

def restore_previous(client: Path) -> list[str]:
    client = client.resolve()
    with profile_lock(client):
        ensure_game_closed()
        check_client(client)
        transaction = ProfileTransaction(client, MANAGED_FILES)
        if transaction.recover():
            return ["Restored the configuration from before the interrupted switch."]
        check_managed_assets(client)
        desired = transaction.read_previous()
        previous_proxy = desired.get(DLL_REL_PATH)
        skipped_legacy_proxy = previous_proxy is not None and sha256(previous_proxy).hexdigest() in LEGACY_PROXY_SHA256
        if skipped_legacy_proxy:
            desired[DLL_REL_PATH] = None
            desired[INI_REL_PATH] = None
        loose_tdl = read_file(client / LOOSE_TDL_REL_PATH)
        kept_loose_tdl = False
        if LOOSE_TDL_REL_PATH in desired or LOOSE_TDL_HASH in desired:
            if _loose_tdl_is_external(client, loose_tdl):
                desired.pop(LOOSE_TDL_REL_PATH, None)
                desired.pop(LOOSE_TDL_HASH, None)
                kept_loose_tdl = True
            elif LOOSE_TDL_REL_PATH in desired:
                desired.setdefault(LOOSE_TDL_HASH, None)
        changes = transaction.apply(desired, expected={LOOSE_TDL_REL_PATH: loose_tdl})
    logs = ["Restored previous configuration."]
    if skipped_legacy_proxy:
        logs.append("Skipped the previous build's Direct3D proxy.")
    if kept_loose_tdl:
        logs.append(f"Kept external texture override {LOOSE_TDL_REL_PATH}.")
    return [*logs, *(str(path) for path in changes)]

