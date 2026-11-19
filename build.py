"""Build a local dynamic-shadow override for World of Tanks EU 2.4.1.1 #993."""

import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
import xml.etree.ElementTree as ET
from zipfile import BadZipFile, ZIP_STORED, ZipFile, ZipInfo
from zlib import crc32

from effect import extract_stages, replace_stages
from resource_probe import MOD_RESOURCE, compile_resource_probe
from shadow_kernel import COVERAGE_STAGE_INDICES, PATCHED_STAGE_INDICES, patch_dxbc, probe_stage
from validate_shader import (
    D3D_FEATURE_LEVEL_10_0,
    D3D_FEATURE_LEVEL_11_0,
    check_bindings,
    pixel_shader_validator,
)


CLIENT_VERSION = "v.2.4.1.1 #993"
CLIENT_BUILD = "2653317"
MOD_DIRECTORY = "2.4.1.1"
MOD_NAME = "zz_eu_dynamic_tank_shadows.wotmod"
SUPERSEDED_MOD = "zz_shadows_300m.wotmod"
PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_CLIENT = Path(r"C:\Games\World_of_Tanks_EU_(2)")
SHADER_HASHES = {
    "shaders/shadow/dynamic_shadows.10.dx11.fxo":
        "fc760eca513e74e886654c289b4db3bc32ac6f2fa2e7c8c75a8d037cacd832c5",
    "shaders/shadow/dynamic_shadows.11.dx11.fxo":
        "d870c2e3b010f9644a838cd47d88add07ead0c4a5d86074dcfad1af891367df6",
}


def check_client(client: Path) -> None:
    version = ET.parse(client / "version.xml").getroot()
    fields = ["version", "meta/client", "meta/realm"]
    actual = tuple((version.findtext(field) or "").strip() for field in fields)
    expected = (CLIENT_VERSION, CLIENT_BUILD, "EU")
    if actual != expected:
        raise ValueError(f"Expected client {expected}, found {actual} in {client}")


def build_effect(path: str, stock_fxo: bytes, *, probe: bool = False) -> bytes:
    with ZipFile(BytesIO(stock_fxo)) as stock:
        if len(stock.namelist()) != len(set(stock.namelist())):
            raise ValueError(f"Duplicate members in stock effect archive {path}")
        original = stock.read("effect")
        stages = extract_stages(original)
        if len(stages) != 21 or replace_stages(original, {}) != original:
            raise ValueError(f"Stock effect did not round-trip in {path}")

        indices = COVERAGE_STAGE_INDICES if probe else PATCHED_STAGE_INDICES
        patch = probe_stage if probe else patch_dxbc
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


def make_mod(client: Path, *, probe: bool = False) -> bytes:
    check_client(client)
    output = BytesIO()
    expected_members = [f"res/{path}" for path in SHADER_HASHES]
    with ZipFile(client / "res/packages/shaders.pkg") as stock:
        with ZipFile(output, "w", compression=ZIP_STORED, allowZip64=False) as mod:
            fingerprints = []
            for path, expected_hash in SHADER_HASHES.items():
                stock_fxo = stock.read(path)
                if sha256(stock_fxo).hexdigest() != expected_hash:
                    raise ValueError(f"Stock shader has an unexpected SHA-256 in {path}")
                info = ZipInfo(f"res/{path}")
                built_fxo = build_effect(path, stock_fxo, probe=probe)
                mod.writestr(info, built_fxo)
                if probe:
                    fingerprints.extend(resource_fingerprints(path, stock_fxo, built_fxo))
            if probe:
                mod.writestr(ZipInfo(MOD_RESOURCE), compile_resource_probe(client, fingerprints))
                expected_members.append(MOD_RESOURCE)

    result = output.getvalue()
    with ZipFile(BytesIO(result)) as mod:
        if mod.testzip() is not None or mod.namelist() != expected_members:
            raise ValueError("Generated .wotmod has an invalid file list or CRC")
        if any(info.compress_type != ZIP_STORED for info in mod.infolist()):
            raise ValueError("World of Tanks requires ZIP_STORED .wotmod entries")
    return result


def find_install_folder(client: Path) -> Path:
    folder = client / "mods" / MOD_DIRECTORY
    if not folder.is_dir():
        raise ValueError(f"Missing EU mod folder {folder}")
    loose_folder = client / "res_mods" / MOD_DIRECTORY
    for shader in SHADER_HASHES:
        if (loose_folder / shader).exists():
            raise ValueError(f"Loose shader override takes precedence in {loose_folder / shader}")

    resources = {f"res/{path}" for path in SHADER_HASHES}
    for path in folder.rglob("*.wotmod"):
        if path == folder / MOD_NAME:
            continue
        if path.name.casefold() == SUPERSEDED_MOD.casefold():
            raise ValueError(f"Remove the superseded shadow mod before installing the candidate: {path}")
        with ZipFile(path) as other:
            if any(name.replace("\\", "/").casefold() in resources for name in other.namelist()):
                raise ValueError(f"Overlapping shadow resource in {path}")
    return folder


def write_atomic(destination: Path, contents: bytes) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with NamedTemporaryFile(dir=destination.parent, delete=False, suffix=".tmp") as tmp:
            temp_path = Path(tmp.name)
            tmp.write(contents)
        temp_path.replace(destination)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=Path, default=DEFAULT_CLIENT)
    parser.add_argument("--install", action="store_true", help="also copy the mod into the EU client")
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
            installed = find_install_folder(client) / MOD_NAME
            write_atomic(installed, result)
            if installed.read_bytes() != result:
                raise ValueError(f"Installed bytes differ from the verified mod in {installed}")
            print(f"Installed {installed}")
    except (BadZipFile, KeyError, OSError, ValueError, ET.ParseError) as error:
        parser.exit(1, f"Build failed: {error}\n")


if __name__ == "__main__":
    main()
