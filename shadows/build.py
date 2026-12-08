"""Build a local dynamic-shadow override for World of Tanks EU."""

import argparse
from collections.abc import Callable, Collection
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import xml.etree.ElementTree as ET
from zipfile import BadZipFile, ZIP_STORED, ZipFile, ZipInfo
from zlib import crc32

from ao_kernel import AO_PATCHED_STAGE_INDICES, patch_ao_dxbc
from effect import extract_stages, replace_stages
from resource_probe import MOD_RESOURCE, compile_resource_probe
from shadow_kernel import COVERAGE_STAGE_INDICES, PATCHED_STAGE_INDICES, patch_dxbc, probe_stage
from ss_shadows_kernel import SS_PATCHED_STAGE_INDICES, patch_ss_dxbc, probe_ss_stage
from validate_shader import (
    D3D_FEATURE_LEVEL_10_0,
    D3D_FEATURE_LEVEL_11_0,
    check_bindings,
    pixel_shader_validator,
)


CLIENT_VERSION = "v.2.4.2.1 #1011"
CLIENT_BUILD = "2672068"
MOD_DIRECTORY = "2.4.2.1"
PROFILE_STATE = Path(".shadow-port") / MOD_DIRECTORY
MOD_NAME = "zz_eu_dynamic_tank_shadows.wotmod"
SUPERSEDED_MOD = "zz_shadows_300m.wotmod"
PROJECT_DIR = Path(__file__).resolve().parent

def _detected_client() -> Path:
    """WOT_GAME_DIR, a detected client, or the Game Center default (textures/scripts/wot_locate.py)."""
    import sys  # noqa: PLC0415

    scripts = str(Path(__file__).resolve().parents[1] / "textures" / "scripts")
    if scripts not in sys.path:
        sys.path.append(scripts)
    from wot_locate import default_game_dir  # noqa: PLC0415

    return Path(default_game_dir())


DEFAULT_CLIENT = _detected_client()


def package_recipe(*source_files: str) -> bytes:
    """Fingerprint the build sources when the builder is loaded."""
    return b"".join(sha256((PROJECT_DIR / source).read_bytes()).digest() for source in source_files)


SHADOW_RECIPE_SOURCES = (
    "ao_kernel.py", "build.py", "effect.py", "shadow_kernel.py", "ss_shadows_kernel.py", "validate_shader.py",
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
    is_ss_shadow: bool = False


EFFECT_SPECS: tuple[EffectSpec, ...] = (
    EffectSpec(
        path="shaders/shadow/dynamic_shadows.10.dx11.fxo",
        sha256="fc760eca513e74e886654c289b4db3bc32ac6f2fa2e7c8c75a8d037cacd832c5",
        stage_count=21,
        patched_indices=PATCHED_STAGE_INDICES,
        probe_indices=COVERAGE_STAGE_INDICES,
        patch_fn=patch_dxbc,
        probe_fn=probe_stage,
    ),
    EffectSpec(
        path="shaders/shadow/dynamic_shadows.11.dx11.fxo",
        sha256="d870c2e3b010f9644a838cd47d88add07ead0c4a5d86074dcfad1af891367df6",
        stage_count=21,
        patched_indices=PATCHED_STAGE_INDICES,
        probe_indices=COVERAGE_STAGE_INDICES,
        patch_fn=patch_dxbc,
        probe_fn=probe_stage,
    ),
    EffectSpec(
        path="shaders/ssao/ao.10.dx11.fxo",
        sha256="b0af452304f81ab2027f5cc6b83afd4c21849f29c820f7615908745a30d03d18",
        stage_count=14,
        patched_indices=AO_PATCHED_STAGE_INDICES,
        probe_indices=AO_PATCHED_STAGE_INDICES,
        patch_fn=patch_ao_dxbc,
        probe_fn=patch_ao_dxbc,
    ),
    EffectSpec(
        path="shaders/ssao/ao.11.dx11.fxo",
        sha256="248e0eaf4e442d88d259f087f49d962f7577df2e95b2ad1e7cd9eed2c8d90bb0",
        stage_count=14,
        patched_indices=AO_PATCHED_STAGE_INDICES,
        probe_indices=AO_PATCHED_STAGE_INDICES,
        patch_fn=patch_ao_dxbc,
        probe_fn=patch_ao_dxbc,
    ),
    EffectSpec(
        path="shaders/std_effects/ss_shadows.10.dx11.fxo",
        sha256="2f59fb55ac84ef1a652e43a5a4bddd6b821540845e39f939298d6f0779cbd28b",
        stage_count=5,
        patched_indices=SS_PATCHED_STAGE_INDICES,
        probe_indices=SS_PATCHED_STAGE_INDICES,
        patch_fn=patch_ss_dxbc,
        probe_fn=probe_ss_stage,
        is_ss_shadow=True,
    ),
    EffectSpec(
        path="shaders/std_effects/ss_shadows.11.dx11.fxo",
        sha256="c36070b6f04732a5f030a0f5cc05a3ef250ac72b8901031d13450cdb4bba2013",
        stage_count=5,
        patched_indices=SS_PATCHED_STAGE_INDICES,
        probe_indices=SS_PATCHED_STAGE_INDICES,
        patch_fn=patch_ss_dxbc,
        probe_fn=probe_ss_stage,
        is_ss_shadow=True,
    ),
)


def active_effects(include_ss_shadows: bool = False) -> tuple[EffectSpec, ...]:
    return tuple(spec for spec in EFFECT_SPECS if include_ss_shadows or not spec.is_ss_shadow)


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
        replacements = {index: patch(stages[index], index) for index in sorted(indices)}
        modified = replace_stages(original, replacements)
        expected = [replacements.get(index, stage) for index, stage in enumerate(stages)]
        if extract_stages(modified) != expected:
            raise ValueError(f"Stage verification failed for {path}")
        restore = {index: stages[index] for index in replacements}
        if replace_stages(modified, restore) != original:
            raise ValueError(f"Replacing the stock stages did not restore {path} byte for byte")

        feature_level = D3D_FEATURE_LEVEL_10_0 if path.endswith(".10.dx11.fxo") else D3D_FEATURE_LEVEL_11_0
        with pixel_shader_validator(feature_level) as validate:
            for index, replacement in replacements.items():
                label = f"{path}, stage {index}"
                if replacement == stages[index]:
                    raise ValueError(f"Patch left {label} unchanged")
                check_bindings(stages[index], replacement, label)
                validate(replacement, label)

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
    print(f"Built {path} with {len(replacements)} patched pixel shaders")
    return built


def resource_fingerprints(path: str, stock: bytes, probe: bytes) -> list[tuple]:
    with ZipFile(BytesIO(stock)) as stock_fxo, ZipFile(BytesIO(probe)) as probe_fxo:
        entries = [(path, stock, probe), (f"{path}/effect", stock_fxo.read("effect"), probe_fxo.read("effect"))]
    return [(name, (len(old), crc32(old)), (len(new), crc32(new))) for name, old, new in entries]


def make_mod(
    client: Path, *, probe: bool = False, include_ss_shadows: bool = False, reuse_verified: bool = False,
) -> bytes:
    check_client(client)
    specs = active_effects(include_ss_shadows)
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
        # A long-running app keeps the recipe of the code it imported; callers fingerprint the
        # files on disk, so refuse rather than return old shaders under a new signature.
        if package_recipe(*SHADOW_RECIPE_SOURCES) != SHADOW_PACKAGE_RECIPE:
            raise RuntimeError("TankPort shader sources changed since this process started; restart WOT G.I.M")
        variant = "contact" if include_ss_shadows else "dynamic"
        return reuse_mod_package(
            f"shadows-{variant}", inputs, expected_members, SHADOW_PACKAGE_RECIPE, build_package,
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
    extracted: dict[str, bytes]
    error: str | None = None


@dataclass(frozen=True)
class ModPackageIndex:
    folder: Path
    packages: tuple[PackageManifest, ...]
    read_members: frozenset[str]

    def providers(self, resource: str) -> list[PackageManifest]:
        key = resource.replace("\\", "/").casefold()
        return [package for package in self.packages if key in package.members]


def index_mod_packages(folder: Path, *, read_members: Collection[str] = ()) -> ModPackageIndex:
    keys = {name.replace("\\", "/").casefold() for name in read_members}
    packages = []
    for path in sorted(folder.rglob("*.wotmod")):
        members = {}
        extracted = {}
        error = None
        try:
            with ZipFile(path) as archive:
                for name in archive.namelist():
                    members.setdefault(name.replace("\\", "/").casefold(), name)
                for key in keys.intersection(members):
                    try:
                        extracted[key] = archive.read(members[key])
                    except (BadZipFile, OSError, RuntimeError):
                        # Keep the manifest for conflict detection even if a
                        # particular resource's payload could not be read.
                        continue
        except (BadZipFile, OSError) as exc:
            error = str(exc)
        packages.append(PackageManifest(path, frozenset(members), extracted, error))
    return ModPackageIndex(folder, tuple(packages), frozenset(keys))


def scan_resource_conflicts(
    client: Path, packages: dict[str, set[str]], *, replaced_loose: Path | None = None,
    mod_index: ModPackageIndex | None = None,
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
        if loose != replaced_loose and loose.exists():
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


def resource_conflicts(client: Path, packages: dict[str, set[str]]) -> list[str]:
    return [conflict.message for conflict in scan_resource_conflicts(client, packages)]


def check_resource_conflicts(client: Path, packages: dict[str, set[str]]) -> None:
    conflicts = resource_conflicts(client, packages)
    if conflicts:
        raise ValueError("\n".join(conflicts))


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
    parser.add_argument(
        "--with-ss-shadows",
        action="store_true",
        default=False,
        dest="with_ss_shadows",
        help="include tank-only ss_shadows.{10,11}.dx11.fxo overrides",
    )
    parser.add_argument(
        "--no-ss-shadows",
        action="store_false",
        dest="with_ss_shadows",
        help="omit ss_shadows.{10,11}.dx11.fxo (default)",
    )
    args = parser.parse_args()

    try:
        client = args.client.resolve()
        include_ss_shadows = args.with_ss_shadows
        result = make_mod(client, probe=args.probe, include_ss_shadows=include_ss_shadows)
        output_folder = PROJECT_DIR / "dist"
        if args.probe:
            output_folder /= "probe"
        if include_ss_shadows:
            output_folder /= "contact"
        output = output_folder / MOD_NAME
        write_atomic(output, result)
        print(f"Wrote {output} ({len(result)} bytes, SHA-256 {sha256(result).hexdigest()})")
        if args.install:
            from patch_xml_optimizations import (
                STREAMING_MODES,
                frame_pacing_is_active,
                inspect_engine_config,
                inspect_streaming_config,
            )
            from shadow_patcher_gui import (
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
            eng_info = inspect_engine_config(client)
            strm_info = inspect_streaming_config(client)
            has_existing_install = (
                (client / MOD_REL_PATH).is_file()
                or exe_info.state != "STOCK"
                or ini_path.is_file()
            )
            if exe_info.state != "STOCK":
                godrays = exe_info.godrays_patched
                asm = exe_info.asm_patched
            elif ini_path.is_file():
                godrays = installed_ini.volumetric_godrays
                asm = installed_ini.asm_static_shadows
            else:
                godrays = not (client / MOD_REL_PATH).is_file()
                asm = not (client / MOD_REL_PATH).is_file()
            strm_mode = str(strm_info.get("mode", "stock"))
            streaming_mode = strm_mode if (has_existing_install and strm_mode in STREAMING_MODES) else None

            settings = ProxySettings(
                use_ss_shadows=include_ss_shadows,
                universal_shadow_patch=not args.no_universal_shadow_patch,
                extend_shadow_detail=exe_info.extended_shadow_detail and not args.no_universal_shadow_patch,
                universal_atlas=args.with_universal_atlas or (ini_path.is_file() and installed_ini.universal_atlas),
                atlas_scale=(
                    installed_ini.atlas_scale
                    if installed_ini.universal_atlas and installed_ini.atlas_scale in UNIVERSAL_ATLAS_SCALES
                    else ProxySettings().atlas_scale
                ),
                volumetric_godrays=godrays,
                asm_static_shadows=asm,
                max_frame_latency=installed_ini.max_frame_latency if ini_path.is_file() else ProxySettings().max_frame_latency,
                upgrade_asm_depth32=installed_ini.upgrade_asm_depth32 if ini_path.is_file() else ProxySettings().upgrade_asm_depth32,
                optimize_engine_config=bool(eng_info.get("cpu_optimized")),
                streaming_mode=streaming_mode,
                frame_pacing=has_existing_install and frame_pacing_is_active(eng_info, strm_info),
                use_water_mod=(client / WATER_MOD_REL_PATH).is_file(),
                use_visual_mod=(client / VISUAL_MOD_REL_PATH).is_file(),
            )
            for line in apply_profile(client, "universal", settings, probe=args.probe, shader_package=result):
                print(line)
    except (BadZipFile, KeyError, OSError, RuntimeError, ValueError, ET.ParseError) as error:
        parser.exit(1, f"Build failed: {error}\n")


if __name__ == "__main__":
    main()
