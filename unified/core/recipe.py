from unified.core_recipe import engine_settings, streaming_settings, texture_rules

import hashlib
import json
import tempfile
import os
import threading
import zipfile
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Any, Callable

from textures.scripts.wot_common import (
    CORE_META_ID,
    CORE_WOTMOD,
    VRAM_PROFILES,
    write_wotmod_stored,
)
from textures.scripts.wot_discovery import (
    detect_client_paths,
)
from textures.scripts.verify_mod import sha256_file
from textures.scripts.build_mod import (
    BuildCancelled,
    DEFAULT_OUT_DIR,
    replace_owned_package,
    resolve_active_tank_specs,
)
from shadows.foam_textures import FOAM_MEMBERS, make_foam_textures
from shadows.patch_xml_optimizations import (
    _patch_terrain2_bytes,
)
from shadows.wet_shading import MEMBERS as WET_SHADER_MEMBERS
from shadows.wet_tanks import WET_PRESETS, make_wet_tank_presets
from shadows.wet_textures import DIRT_MEMBERS, make_wet_textures

from unified.garage_sync.py27_pyc import build_py27_exec_pyc

from unified.core.config import (
    REPO_ROOT,
    DEFAULT_SHADOWS_CONFIG,
    SHADER_MEMBERS,
    SCENERY_SHADOW_MEMBERS,
    normalize_shadows,
    _emit,
)
from unified.core.schema import (
    CLIENT_SPECIFIC_KEYS,
    CORE_SIG_SHADOW_KEYS,
)


GARAGE_MOD_ENTRY = "res/scripts/client/gui/mods/mod_wotgim_garage.pyc"
OWN_TANK_MOD_ENTRY = "res/scripts/client/gui/mods/mod_wotgim_own_tank.pyc"
TRACK_MUD_MOD_ENTRY = "res/scripts/client/gui/mods/mod_wotgim_track_mud.pyc"


def _shader_members(shadows):
    return [path for key, paths in SHADER_MEMBERS.items() if shadows[key] for path in paths]


def core_shader_members(shadows: dict[str, Any]) -> list[str]:
    """Every game shader that these settings put in the core."""
    return [*_shader_members(shadows), *(SCENERY_SHADOW_MEMBERS if shadows["soft_scenery_shadows"] else ()),
            *(WET_SHADER_MEMBERS if shadows["wet_tank_shading"] else ())]


def client_matches_manifest(game_dir: str) -> bool:
    """True when version.xml is the build in client_manifest.json, the one the shader builders accept."""
    from shadows import build as shadows_build

    try:
        shadows_build.check_client(Path(game_dir))
        return True
    except (OSError, ValueError, SyntaxError):  # ElementTree.ParseError is a SyntaxError
        return False


def effective_core_shadows(game_dir: str, shadows: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Return (settings the core is built with, enabled options paused because the client changed).

    On a client the app wasn't verified against, the client-specific options are left out of the core so
    textures, engine and streaming settings keep working. The saved settings are never changed."""
    if client_matches_manifest(game_dir):
        return shadows, []
    # The foam textures go with the proxy's water shader, which is paused with the rest of the proxy.
    keys = (*CLIENT_SPECIFIC_KEYS, "ssr_water_shader")
    paused = [key for key in keys if shadows.get(key)]
    return {**shadows, **dict.fromkeys(keys, False)}, paused


def build_unified_core_wotmod(
    game_dir: str,
    config: dict[str, Any],
    out_dir: str = DEFAULT_OUT_DIR,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Build ONE ZIP_STORED archive zzz_wotgim_core.wotmod combining shadows, water, terrain, TDL, and streaming."""
    shadows, paused = effective_core_shadows(game_dir, normalize_shadows(config.get("shadows")))

    client_path = Path(game_dir)
    entries: dict[str, bytes] = {}
    warnings: list[str] = []
    if paused:
        warnings.append("Paused until WOT G.I.M supports this game version: " + ", ".join(paused))
        print(f"[WARN] {warnings[-1]}")
    core_sig = _core_config_signature(game_dir, config)

    _emit(progress_cb, "core", 0, 5, f"Building {CORE_WOTMOD}")

    shader_members = _shader_members(shadows)
    if shader_members:
        try:
            from shadows import build as shadows_build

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
            from shadows import build as shadows_build

            entries.update(shadows_build.make_soft_scenery_shadows(client_path))
        except (KeyError, ValueError, OSError, RuntimeError) as err:
            raise RuntimeError(f"Cannot build Soft Scenery Shadows: {err}") from err

    if shadows["wet_tank_shading"]:
        try:
            from shadows import build as shadows_build

            entries.update(shadows_build.make_wet_tank_shading(client_path))
            entries.update(make_wet_textures(client_path))
        except (KeyError, ValueError, OSError, RuntimeError) as err:
            raise RuntimeError(f"Cannot build Realistic wet tanks: {err}") from err

    _emit(progress_cb, "core", 1, 5, "Water effects & terrain visuals")

    # 2. All-tanks shallow water effects and hulls that stay wet
    if shadows.get("water_effects", True):
        try:
            from shadows.patch_water_effects import TRACKSLIP_WOTMOD_MEMBER, verified_water_package

            water_bytes = verified_water_package(client_path)
            with zipfile.ZipFile(BytesIO(water_bytes), "r") as zf_w:
                entries[TRACKSLIP_WOTMOD_MEMBER] = zf_w.read(TRACKSLIP_WOTMOD_MEMBER)
            entries.update(make_wet_tank_presets(client_path))
        except (KeyError, ValueError, OSError, RuntimeError) as err:
            raise RuntimeError(f"Cannot build enabled water effects: {err}") from err

    # 2b. Sharper shore foam for the water surface shader
    if shadows.get("ssr_water_shader"):
        try:
            entries.update(make_foam_textures(client_path))
        except (KeyError, ValueError, OSError, RuntimeError) as err:
            raise RuntimeError(f"Cannot build the enabled water foam textures: {err}") from err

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
    active_specs = resolve_active_tank_specs(config, game_dir, include_disabled=False)
    entries["res/system/data/texture_detail_levels.xml"] = texture_rules(raw_tdl, active_specs)

    _emit(progress_cb, "core", 3, 5, "Patching engine_config.xml & streaming_config.xml")

    # 5. Unified res/engine_config.xml & res/streaming_config.xml
    orig_engine = os.path.join(game_dir, "res", "engine_config.xml")
    with open(orig_engine, "rb") as f:
        entries["res/engine_config.xml"] = engine_settings(f.read())

    profile = config.get("profile", "enthusiast")
    if profile != "stock":
        if profile not in VRAM_PROFILES:
            raise ValueError(f"Unknown VRAM profile: {profile!r}")
        vram = VRAM_PROFILES[profile]
        orig_streaming = os.path.join(game_dir, "res", "streaming_config.xml")
        with open(orig_streaming, "rb") as f:
            entries["res/streaming_config.xml"] = streaming_settings(f.read(), vram)

    # 6. Read-only Hangar Garage Sync exporter, Own-Tank SSS tracker & track mud measurements (Python 2.7 .pyc)
    for src_name, entry_name in (
        ("mod_wotgim_garage.py", GARAGE_MOD_ENTRY),
        ("mod_wotgim_own_tank.py", OWN_TANK_MOD_ENTRY),
        ("mod_wotgim_track_mud.py", TRACK_MUD_MOD_ENTRY),
    ):
        mod_src_path = os.path.join(REPO_ROOT, "unified", "garage_sync", src_name)
        if os.path.isfile(mod_src_path):
            with open(mod_src_path, "r", encoding="utf-8") as fh:
                mod_src = fh.read()
            entries[entry_name] = build_py27_exec_pyc(mod_src, filename=src_name)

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
            "id": CORE_META_ID,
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
        replace_owned_package(staged, out_path, CORE_META_ID)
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


def _core_config_signature(game_dir: str, config: dict[str, Any]) -> str:
    # Same as before on a verified client; on a changed one the paused options are simply off.
    shadows, _ = effective_core_shadows(game_dir, normalize_shadows(config.get("shadows")))
    # Include both the builder recipe and current client inputs, not just settings.
    sources = {}
    for relative in ("unified/core_recipe.py", "unified/garage_sync/mod_wotgim_garage.py",
                     "unified/garage_sync/mod_wotgim_own_tank.py", "unified/garage_sync/mod_wotgim_track_mud.py",
                     "unified/garage_sync/py27_pyc.py",
                     "shadows/asm_kernel.py", "shadows/asm_constants.hlsli", "shadows/asm_soft.hlsl", "shadows/build.py", "shadows/effect.py",
                     "shadows/particle_kernel.py", "shadows/shadow_kernel.py", "shadows/shadow_resolve.hlsl",
                     "shadows/foam_textures.py",
                     "shadows/patch_water_effects.py", "shadows/patch_xml_optimizations.py", "shadows/wet_tanks.py",
                     "shadows/wet_shading.hlsl", "shadows/wet_shading.py", "shadows/wet_textures.py",
                     "textures/scripts/wot_common.py", "textures/scripts/packed_xml.py"):
        path = os.path.join(REPO_ROOT, relative)
        sources[relative] = _core_source(path)
    manifest = json.loads((Path(REPO_ROOT) / "client_manifest.json").read_text("utf-8"))
    sources["fxo"] = manifest["fxo_sha256"]
    if shadows["particle_optimization"]:
        sources["particles"] = manifest["particle_sha256"]
    if shadows["wet_tank_shading"]:
        sources["wet_tanks"] = manifest["wet_tank_sha256"]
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
    shader_members = core_shader_members(shadows)
    if shader_members:
        packages["shaders.pkg"] = tuple(shader_members)
    if shadows.get("water_effects"):
        packages["scripts.pkg"] = ("scripts/item_defs/vehicles/common/trackSlip_effects.xml",)
    # These share packages.
    for key, wanted in (("water_effects", WET_PRESETS), ("ssr_water_shader", FOAM_MEMBERS),
                        ("wet_tank_shading", DIRT_MEMBERS)):
        if shadows.get(key):
            for name, members in wanted.items():
                packages[name] = packages.get(name, ()) + members
    for name, members in packages.items():
        path = os.path.join(game_dir, "res", "packages", name)
        sources[name] = _core_source(path, members)
    payload = {
        "profile": str(config.get("profile", "enthusiast")),
        "shadows": {
            k: bool(shadows.get(k, DEFAULT_SHADOWS_CONFIG[k]))
            for k in CORE_SIG_SHADOW_KEYS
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
