"""Build a local dynamic-shadow override for World of Tanks EU."""

import argparse
import json
from collections.abc import Callable, Collection, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import cache
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import xml.etree.ElementTree as ET
from zipfile import BadZipFile, ZIP_STORED, ZipFile, ZipInfo
from zlib import crc32

from shadows.asm_kernel import (
    ASM_STAGES,
    DYNAMIC_RESOLVE_STAGES,
    VOLUMETRIC_RESOLVE_STAGE,
    patch_asm_dxbc,
    patch_dynamic_dxbc,
    patch_volumetric_dxbc,
)
from shadows.effect import extract_stages, replace_stages
from shadows.particle_kernel import particle_specs
from shadows.resource_probe import MOD_RESOURCE, compile_resource_probe
from shadows.shadow_kernel import COVERAGE_STAGE_INDICES, PATCHED_STAGE_INDICES, probe_stage
from shadows import wet_shading
from shadows.validate_shader import (
    CREATE_PIXEL_SHADER_SLOT,
    CREATE_VERTEX_SHADER_SLOT,
    D3D_FEATURE_LEVEL_10_0,
    D3D_FEATURE_LEVEL_11_0,
    check_bindings,
    shader_validator,
)


_CLIENT_MANIFEST = json.loads((Path(__file__).resolve().parents[1] / "client_manifest.json").read_text(encoding="utf-8"))
_PARALLEL_PATCH_FNS = frozenset((patch_asm_dxbc, patch_dynamic_dxbc, patch_volumetric_dxbc))
CLIENT_VERSION = _CLIENT_MANIFEST["CLIENT_VERSION"]
CLIENT_BUILD = _CLIENT_MANIFEST["CLIENT_BUILD"]
MOD_DIRECTORY = _CLIENT_MANIFEST["MOD_DIRECTORY"]
PROFILE_STATE = Path(".shadow-port") / MOD_DIRECTORY
MOD_NAME = "zz_eu_dynamic_tank_shadows.wotmod"
SUPERSEDED_MOD = "zz_shadows_300m.wotmod"
PROJECT_DIR = Path(__file__).resolve().parent

def _detected_client() -> Path:
    """WOT_GAME_DIR, a detected client, or the Game Center default (textures/scripts/wot_locate.py)."""

    from textures.scripts.wot_locate import default_game_dir  # noqa: PLC0415

    return Path(default_game_dir())


DEFAULT_CLIENT = _detected_client()


def package_recipe(*source_files: str) -> bytes:
    """Fingerprint the build sources when the builder is loaded."""
    return b"".join(sha256((PROJECT_DIR / source).read_bytes()).digest() for source in source_files)


SHADOW_RECIPE_SOURCES = (
    "asm_kernel.py", "asm_constants.hlsli", "asm_soft.hlsl", "shadow_resolve.hlsl",
    "build.py", "effect.py", "particle_kernel.py", "shadow_kernel.py", "validate_shader.py",
    "wet_shading.hlsl", "wet_shading.py",
)
SHADOW_PACKAGE_RECIPE = package_recipe(*SHADOW_RECIPE_SOURCES)


@dataclass(frozen=True)
class EffectSpec:
    path: str
    sha256: str
    stage_count: int
    patched_indices: Collection[int]
    probe_indices: Collection[int]
    patch_fn: Callable[[bytes, int], bytes]
    probe_fn: Callable[[bytes, int], bytes]
    stage_slots: Mapping[int, int] = field(default_factory=dict)  # stages that are not pixel shaders
    signature_fn: Callable[[bytes], bytes] = bytes  # the stock stage with the signature that the patched one must have
    shader_model_5: bool = False  # patched stages need Direct3D 11 hardware, also in the .10 effect


EFFECT_SPECS: tuple[EffectSpec, ...] = (
    EffectSpec(
        path="shaders/shadow/dynamic_shadows.10.dx11.fxo",
        sha256=_CLIENT_MANIFEST["fxo_sha256"][0],
        stage_count=21,
        patched_indices=PATCHED_STAGE_INDICES | DYNAMIC_RESOLVE_STAGES,
        probe_indices=COVERAGE_STAGE_INDICES,
        patch_fn=patch_dynamic_dxbc,
        probe_fn=probe_stage,
        shader_model_5=True,
    ),
    EffectSpec(
        path="shaders/shadow/dynamic_shadows.11.dx11.fxo",
        sha256=_CLIENT_MANIFEST["fxo_sha256"][1],
        stage_count=21,
        patched_indices=PATCHED_STAGE_INDICES | DYNAMIC_RESOLVE_STAGES,
        probe_indices=COVERAGE_STAGE_INDICES,
        patch_fn=patch_dynamic_dxbc,
        probe_fn=probe_stage,
        shader_model_5=True,
    ),
    *(
        EffectSpec(
            path=f"shaders/shadow/volumetric_shadows.{level}.dx11.fxo",
            sha256=_CLIENT_MANIFEST["fxo_sha256"][index],
            stage_count=3,
            patched_indices=frozenset((VOLUMETRIC_RESOLVE_STAGE,)),
            probe_indices=frozenset((VOLUMETRIC_RESOLVE_STAGE,)),
            patch_fn=patch_volumetric_dxbc,
            probe_fn=patch_volumetric_dxbc,
            shader_model_5=True,
        )
        for level, index in (("10", 8), ("11", 9))
    ),
)


# Opt-in: only an explicit member list selects them, so default and standalone builds are unchanged.
PARTICLE_SPECS = particle_specs(EffectSpec)


SCENERY_SHADOW_SPECS = tuple(
    EffectSpec(
        path=f"shaders/shadow/asm.{level}.dx11.fxo",
        sha256=digest,
        stage_count=65,
        patched_indices=frozenset(ASM_STAGES),
        probe_indices=frozenset(ASM_STAGES),
        patch_fn=patch_asm_dxbc,
        probe_fn=patch_asm_dxbc,
        shader_model_5=True,
    )
    for level, digest in (
        ("10", _CLIENT_MANIFEST["fxo_sha256"][4]),
        ("11", _CLIENT_MANIFEST["fxo_sha256"][5]),
    )
)


def check_client(client: Path) -> None:
    version = ET.parse(client / "version.xml").getroot()
    fields = ["version", "meta/client", "meta/realm"]
    actual = tuple((version.findtext(field) or "").strip() for field in fields)
    expected = (CLIENT_VERSION, CLIENT_BUILD, "EU")
    if actual != expected:
        raise ValueError(f"Expected client {expected}, found {actual} in {client}")


def build_effect(spec: EffectSpec, stock_fxo: bytes, *, probe: bool = False) -> bytes:
    path = spec.path
    with ZipFile(BytesIO(stock_fxo)) as stock:
        if len(stock.namelist()) != len(set(stock.namelist())):
            raise ValueError(f"Duplicate members in stock effect archive {path}")
        original = stock.read("effect")
        stages = extract_stages(original)
        if len(stages) != spec.stage_count or replace_stages(original, {}) != original:
            raise ValueError(f"Stock effect did not round-trip in {path}")

        indices = spec.probe_indices if probe else spec.patched_indices
        patch = spec.probe_fn if probe else spec.patch_fn
        ordered_indices = sorted(indices)
        # D3DCompile releases the GIL and asm_kernel._compile's lru_cache is thread-safe.
        if len(ordered_indices) > 1 and patch in _PARALLEL_PATCH_FNS:
            with ThreadPoolExecutor(max_workers=min(len(ordered_indices), 6)) as pool:
                patched = list(pool.map(lambda index: patch(stages[index], index), ordered_indices))
            replacements = dict(zip(ordered_indices, patched))
        else:
            replacements = {index: patch(stages[index], index) for index in ordered_indices}
        modified = replace_stages(original, replacements)
        expected = [replacements.get(index, stage) for index, stage in enumerate(stages)]
        if extract_stages(modified) != expected:
            raise ValueError(f"Stage verification failed for {path}")
        restore = {index: stages[index] for index in replacements}
        if replace_stages(modified, restore) != original:
            raise ValueError(f"Replacing the stock stages did not restore {path} byte for byte")

        # Hull shaders need level 11 even in the .10 effects.
        level_10 = path.endswith(".10.dx11.fxo") and not spec.stage_slots and not spec.shader_model_5
        feature_level = D3D_FEATURE_LEVEL_10_0 if level_10 else D3D_FEATURE_LEVEL_11_0
        with shader_validator(feature_level) as validate:
            for index, replacement in replacements.items():
                label = f"{path}, stage {index}"
                if replacement == stages[index]:
                    raise ValueError(f"Patch left {label} unchanged")
                check_bindings(spec.signature_fn(stages[index]), replacement, label)
                validate(replacement, label, spec.stage_slots.get(index, CREATE_PIXEL_SHADER_SLOT))

        output = BytesIO()
        with ZipFile(output, "w", allowZip64=False) as patched:
            patched.comment = stock.comment
            for info in stock.infolist():
                data = modified if info.filename == "effect" else stock.read(info)
                patched.writestr(info, data)

    built = output.getvalue()
    with ZipFile(BytesIO(built)) as patched, ZipFile(BytesIO(stock_fxo)) as stock:
        if patched.testzip() is not None or patched.namelist() != stock.namelist():
            raise ValueError(f"Invalid effect archive {path}")
        if any(patched.read(name) != stock.read(name) for name in stock.namelist() if name != "effect"):
            raise ValueError(f"Dependency metadata changed in {path}")
        if patched.read("effect") != modified:
            raise ValueError(f"Packed effect differs from the verified payload in {path}")
    print(f"Built {path} with {len(replacements)} patched shaders")
    return built


def resource_fingerprints(path: str, stock: bytes, probe: bytes) -> list[tuple]:
    with ZipFile(BytesIO(stock)) as stock_fxo, ZipFile(BytesIO(probe)) as probe_fxo:
        entries = [(path, stock, probe), (f"{path}/effect", stock_fxo.read("effect"), probe_fxo.read("effect"))]
    return [(name, (len(old), crc32(old)), (len(new), crc32(new))) for name, old, new in entries]


def _check_recipe() -> None:
    # A long-running app keeps the recipe of the code it imported; callers fingerprint the
    # files on disk, so refuse rather than return old shaders under a new signature.
    if package_recipe(*SHADOW_RECIPE_SOURCES) != SHADOW_PACKAGE_RECIPE:
        raise RuntimeError("TankPort shader sources changed since this process started; restart WOT G.I.M")


def _make_effects(client: Path, cache_name: str, sha256s: Mapping[str, str], build: Callable[[list[bytes]], dict[str, bytes]],
                  reuse_verified: bool) -> dict[str, bytes]:
    """Build effects from the client's verified ones as {member: contents}, or reuse the last build."""
    check_client(client)
    _check_recipe()
    expected_members = [f"res/{path}" for path in sha256s]
    with ZipFile(client / "res/packages/shaders.pkg") as stock:
        inputs = [stock.read(path) for path in sha256s]
    for (path, digest), stock_fxo in zip(sha256s.items(), inputs, strict=True):
        if sha256(stock_fxo).hexdigest() != digest:
            raise ValueError(f"Stock shader has an unexpected SHA-256 in {path}")

    def build_package() -> bytes:
        built = build(inputs)
        output = BytesIO()
        with ZipFile(output, "w", compression=ZIP_STORED, allowZip64=False) as mod:
            for member in expected_members:
                mod.writestr(ZipInfo(member), built[member])
        return output.getvalue()

    if reuse_verified:
        archive_bytes = reuse_mod_package(cache_name, inputs, expected_members, SHADOW_PACKAGE_RECIPE, build_package)
    else:
        archive_bytes = build_package()
        validate_mod_package(archive_bytes, expected_members)
    with ZipFile(BytesIO(archive_bytes)) as archive:
        return {member: archive.read(member) for member in expected_members}


def make_soft_scenery_shadows(client: Path, *, reuse_verified: bool = True) -> dict[str, bytes]:
    """Build the scenery shadow shaders that soften with distance as {member: contents}."""
    specs = SCENERY_SHADOW_SPECS
    return _make_effects(client, "shadows-scenery", {spec.path: spec.sha256 for spec in specs},
                         lambda inputs: _build_spec_members(specs, inputs), reuse_verified)


def make_wet_tank_shading(client: Path, *, reuse_verified: bool = True) -> dict[str, bytes]:
    """Build the hull shaders with running water and wet stickers as {member: contents}."""
    sha256s = dict(zip(wet_shading.MEMBERS, _CLIENT_MANIFEST["wet_tank_sha256"], strict=True))
    # The effects share most of their shaders.
    patches = cache(wet_shading.patch_wet_dxbc), cache(wet_shading.patch_vertex_dxbc)
    return _make_effects(client, "wet-tanks", sha256s, lambda inputs: _build_spec_members(
        [_wet_tank_spec(path, stock_fxo, *patches) for path, stock_fxo in zip(sha256s, inputs, strict=True)], inputs), reuse_verified)


def _wet_tank_spec(path: str, stock_fxo: bytes, patch: Callable[[bytes, bool], bytes], patch_vertex: Callable[[bytes], bytes]) -> EffectSpec:
    with ZipFile(BytesIO(stock_fxo)) as stock:
        stages = extract_stages(stock.read("effect"))
    wet = frozenset(index for index, stage in enumerate(stages) if wet_shading.is_wet(stage))
    if not wet:
        raise ValueError(f"No wet hull shaders in {path}")
    # PBS_wheel_skinned only gets a wet line, which needs no place on the tank.
    vertex = frozenset() if path.endswith("PBS_wheel_skinned.10.dx11.fxo") else frozenset(
        index for index, stage in enumerate(stages) if wet_shading.has_place(stage))
    chassis = wet_shading.is_chassis(path)

    def replacement(stage: bytes, index: int) -> bytes:
        return patch_vertex(stage) if index in vertex else patch(stage, chassis)

    return EffectSpec(path, sha256(stock_fxo).hexdigest(), len(stages), wet | vertex, wet | vertex, replacement, replacement,
                      stage_slots=dict.fromkeys(vertex, CREATE_VERTEX_SHADER_SLOT), signature_fn=wet_shading.with_place,
                      shader_model_5=True)


def _build_spec_members(specs: Collection[EffectSpec], inputs: Collection[bytes]) -> dict[str, bytes]:
    # Compressing, checking and compiling release the GIL.
    with ThreadPoolExecutor(max_workers=4) as pool:
        built = pool.map(build_effect, specs, inputs)
        return {f"res/{spec.path}": fxo for spec, fxo in zip(specs, built, strict=True)}


def make_mod(client: Path, *, probe: bool = False, reuse_verified: bool = False,
             members: Collection[str] | None = None) -> bytes:
    check_client(client)
    specs = EFFECT_SPECS if members is None else tuple(
        spec for spec in (*EFFECT_SPECS, *PARTICLE_SPECS) if spec.path in members)
    if members is not None and set(members) != {spec.path for spec in specs}:
        raise ValueError("Unknown shader effect requested")
    expected_members = [f"res/{spec.path}" for spec in specs]
    if probe:
        expected_members.append(MOD_RESOURCE)

    with ZipFile(client / "res/packages/shaders.pkg") as stock:
        inputs = [stock.read(spec.path) for spec in specs]
    for spec, stock_fxo in zip(specs, inputs, strict=True):
        if sha256(stock_fxo).hexdigest() != spec.sha256:
            raise ValueError(f"Stock shader has an unexpected SHA-256 in {spec.path}")

    def build_package() -> bytes:
        output = BytesIO()
        with ZipFile(output, "w", compression=ZIP_STORED, allowZip64=False) as mod:
            fingerprints = []
            for spec, stock_fxo in zip(specs, inputs, strict=True):
                info = ZipInfo(f"res/{spec.path}")
                built_fxo = build_effect(spec, stock_fxo, probe=probe)
                mod.writestr(info, built_fxo)
                if probe:
                    fingerprints.extend(resource_fingerprints(spec.path, stock_fxo, built_fxo))
            if probe:
                mod.writestr(ZipInfo(MOD_RESOURCE), compile_resource_probe(client, fingerprints))
        return output.getvalue()

    if reuse_verified and not probe:
        _check_recipe()
        return reuse_mod_package(
            "shadows-dynamic", inputs, expected_members, SHADOW_PACKAGE_RECIPE, build_package,
        )
    result = build_package()
    validate_mod_package(result, expected_members)
    return result


@dataclass(frozen=True)
class ResourceConflict:
    message: str
    resource: str | None = None


@dataclass(frozen=True)
class PackageManifest:
    path: Path
    members: frozenset[str]
    error: str | None = None


@dataclass(frozen=True)
class ModPackageIndex:
    folder: Path
    packages: tuple[PackageManifest, ...]

    def providers(self, resource: str) -> list[PackageManifest]:
        key = resource.replace("\\", "/").casefold()
        return [package for package in self.packages if key in package.members]


def index_mod_packages(folder: Path) -> ModPackageIndex:
    packages = []
    for path in sorted(folder.rglob("*.wotmod")):
        members = set()
        error = None
        try:
            with ZipFile(path) as archive:
                members = {name.replace("\\", "/").casefold() for name in archive.namelist()}
        except (BadZipFile, OSError) as exc:
            error = str(exc)
        packages.append(PackageManifest(path, frozenset(members), error))
    return ModPackageIndex(folder, tuple(packages))


def scan_resource_conflicts(
    client: Path, packages: dict[str, set[str]], *, mod_index: ModPackageIndex | None = None,
) -> list[ResourceConflict]:
    if not packages:
        return []
    folder = client / "mods" / MOD_DIRECTORY
    if not folder.is_dir():
        raise ValueError(f"Missing EU mod folder {folder}")
    resources = {name.casefold() for members in packages.values() for name in members}
    managed = {folder / filename for filename in packages}
    loose_folder = client / "res_mods" / MOD_DIRECTORY
    conflicts = []
    for resource in sorted(resources):
        relative = resource.removeprefix("res/")
        loose = loose_folder / relative
        if loose.exists():
            conflicts.append(ResourceConflict(f"{resource} is overridden by {loose}", resource))

    if mod_index is None or mod_index.folder != folder:
        mod_index = index_mod_packages(folder)
    for package in mod_index.packages:
        path = package.path
        if path in managed:
            continue
        if MOD_NAME in packages and path.name.casefold() == SUPERSEDED_MOD.casefold():
            conflicts.append(ResourceConflict(f"Superseded shadow package at {path}"))
            continue
        if package.error is not None:
            conflicts.append(ResourceConflict(f"Cannot inspect {path}: {package.error}"))
            continue
        overlap = resources.intersection(package.members)
        conflicts.extend(ResourceConflict(f"{resource} is also provided by {path}", resource)
                         for resource in sorted(overlap))
    return conflicts


def validate_mod_package(contents: bytes, expected_members: Collection[str]) -> None:
    with ZipFile(BytesIO(contents)) as package:
        names = package.namelist()
        if len(names) != len(expected_members) or set(names) != set(expected_members):
            raise ValueError(f"Unexpected .wotmod members: {names}")
        if any(info.compress_type != ZIP_STORED for info in package.infolist()) or package.testzip() is not None:
            raise ValueError("Expected a valid, uncompressed .wotmod")


def reuse_mod_package(
    name: str,
    inputs: Collection[bytes],
    expected_members: Collection[str],
    recipe: bytes,
    build_package: Callable[[], bytes],
) -> bytes:
    """Reuse a validated build when both the stock resources and recipe match."""
    key = sha256(f"{CLIENT_VERSION}/{CLIENT_BUILD}".encode("ascii"))
    key.update(recipe)
    for data in inputs:
        key.update(sha256(data).digest())
    key_bytes = key.hexdigest().encode("ascii")
    path = PROJECT_DIR / "dist" / "cache" / f"{name}.bin"

    try:
        header, output_hash, contents = path.read_bytes().split(b"\n", 2)
        if header == key_bytes and output_hash == sha256(contents).hexdigest().encode("ascii"):
            validate_mod_package(contents, expected_members)
            return contents
    except (BadZipFile, OSError, RuntimeError, ValueError):
        pass

    contents = build_package()
    validate_mod_package(contents, expected_members)
    try:
        write_atomic(path, b"\n".join((key_bytes, sha256(contents).hexdigest().encode("ascii"), contents)))
    except OSError:
        pass  # A read-only project directory can still build and apply profiles.
    return contents


def write_atomic(destination: Path, contents: bytes) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with NamedTemporaryFile(dir=destination.parent, delete=False, suffix=".tmp") as tmp:
            temp_path = Path(tmp.name)
            tmp.write(contents)
            tmp.flush()
            os.fsync(tmp.fileno())
        temp_path.replace(destination)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=Path, default=DEFAULT_CLIENT)
    parser.add_argument("--install", action="store_true", help="also apply the Universal profile in the EU client")
    parser.add_argument("--no-universal-shadow-patch", action="store_true",
                        help="Keep the stock executable when applying Universal with --install")
    parser.add_argument("--with-universal-atlas", action="store_true",
                        help="Enable the D32 Direct3D atlas proxy when applying Universal with --install")
    parser.add_argument("--probe", action="store_true", help="build with a visible shadow-pass marker")
    args = parser.parse_args()

    try:
        client = args.client.resolve()
        result = make_mod(client, probe=args.probe)
        output_folder = PROJECT_DIR / "dist"
        if args.probe:
            output_folder /= "probe"
        output = output_folder / MOD_NAME
        write_atomic(output, result)
        print(f"Wrote {output} ({len(result)} bytes, SHA-256 {sha256(result).hexdigest()})")
        if args.install:
            from unified.verify_unified import _cpu_opt_ini
            from shadows.patch_xml_optimizations import (
                STREAMING_MODES,
                inspect_streaming_config,
            )
            from shadows.profile_apply import (
                EXE_REL_PATH,
                INI_REL_PATH,
                MOD_REL_PATH,
                ProxySettings,
                UNIVERSAL_ATLAS_SCALES,
                VISUAL_MOD_REL_PATH,
                WATER_MOD_REL_PATH,
                apply_profile,
                inspect_exe_binary,
                load_ini,
            )

            ini_path = client / INI_REL_PATH
            installed_ini = load_ini(ini_path)
            exe_info = inspect_exe_binary(client / EXE_REL_PATH)
            strm_info = inspect_streaming_config(client)
            has_existing_install = (
                (client / MOD_REL_PATH).is_file()
                or exe_info.state != "STOCK"
                or ini_path.is_file()
            )
            strm_mode = str(strm_info.get("mode", "stock"))
            streaming_mode = strm_mode if (has_existing_install and strm_mode in STREAMING_MODES) else None

            cpu_opt_installed = (client / "win64" / "version.dll").is_file() and (client / "win64" / "wot_cpu_opt.ini").is_file()
            settings = ProxySettings(
                universal_shadow_patch=not args.no_universal_shadow_patch,
                extend_shadow_detail=exe_info.extended_shadow_detail and not args.no_universal_shadow_patch,
                universal_atlas=args.with_universal_atlas or (ini_path.is_file() and installed_ini.universal_atlas),
                atlas_scale=(
                    installed_ini.atlas_scale
                    if installed_ini.universal_atlas and installed_ini.atlas_scale in UNIVERSAL_ATLAS_SCALES
                    else ProxySettings().atlas_scale
                ),
                scenery_distance_detail=installed_ini.scenery_distance_detail if ini_path.is_file() else False,
                sniper_shadow_focus=installed_ini.sniper_shadow_focus if ini_path.is_file() else True,
                own_tank_sss=installed_ini.own_tank_sss if ini_path.is_file() else False,
                track_mud=installed_ini.track_mud if ini_path.is_file() else False,
                track_blur=installed_ini.track_blur if ini_path.is_file() else False,
                track_blur_strength=installed_ini.track_blur_strength if ini_path.is_file() else ProxySettings().track_blur_strength,
                fast_taa=installed_ini.fast_taa if ini_path.is_file() else False,
                taa_sharpness=installed_ini.taa_sharpness if ini_path.is_file() else ProxySettings().taa_sharpness,
                spread_bone_uploads=installed_ini.spread_bone_uploads if ini_path.is_file() else False,
                ssr_v34=installed_ini.ssr_v34 if ini_path.is_file() else False,
                ssr_surfaces=installed_ini.ssr_surfaces if ini_path.is_file() else True,
                ssr_water_rec=installed_ini.ssr_water_rec if ini_path.is_file() else True,
                water_surface=installed_ini.water_surface if ini_path.is_file() else False,
                cpu_opt=cpu_opt_installed,
                pipeline_hash_opt=cpu_opt_installed and _cpu_opt_ini(client / "win64" / "wot_cpu_opt.ini")[2],
                log_level=installed_ini.log_level if ini_path.is_file() else ProxySettings().log_level,
                streaming_mode=streaming_mode,
                use_water_mod=(client / WATER_MOD_REL_PATH).is_file(),
                use_visual_mod=(client / VISUAL_MOD_REL_PATH).is_file(),
            )
            for line in apply_profile(client, "universal", settings, probe=args.probe, shader_package=result):
                print(line)
    except (BadZipFile, KeyError, OSError, RuntimeError, ValueError, ET.ParseError) as error:
        parser.exit(1, f"Build failed: {error}\n")


if __name__ == "__main__":
    main()
