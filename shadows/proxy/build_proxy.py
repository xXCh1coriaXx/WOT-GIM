"""Build, verify, test, and install the Phase 2 d3d11.dll shadow-atlas proxy."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import ctypes
from hashlib import sha256
from io import BytesIO
from itertools import accumulate
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

# This checkout's own packages, not ones installed from another folder.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from shadows.asm_kernel import D3DCOMPILE_IEEE_STRICTNESS, D3DCOMPILE_OPTIMIZATION_LEVEL3, _blob_bytes, _resolve_defines  # noqa: E402
from shadows import track_mud_tiles  # noqa: E402
from shadows.build import write_atomic  # noqa: E402

PROJECT_DIR = Path(__file__).resolve().parent.parent
PROXY_DIR = PROJECT_DIR / "proxy"
SHADER_DIR = PROXY_DIR / "shaders"  # main/, and faster versions in nvidia/ and amd/: see its README.md
VENDORS = {"nvidia": 0x10DE, "amd": 0x1002}  # folder -> PCI vendor ID
DIST_PROXY_DIR = PROJECT_DIR / "dist" / "proxy"
RENDERDOC_DLL = PROJECT_DIR.parent / "tools" / "renderdoc" / "renderdoc.dll"  # optional; installed by the Setup Assistant

def _detected_client() -> Path:
    """WOT_GAME_DIR, a detected client, or the Game Center default (textures/scripts/wot_locate.py)."""
    from textures.scripts.wot_locate import default_game_dir  # noqa: PLC0415

    return Path(default_game_dir())


DEFAULT_CLIENT = _detected_client()
SYSTEM32_D3D11 = Path(r"C:\Windows\System32\d3d11.dll")

STAGE7_FXO_PATH = "shaders/shadow/dynamic_shadows.11.dx11.fxo"
STAGE7_INDEX = 7
GRADING_FXO_PATH = "shaders/post_processing/wg_color_grading.10.dx11.fxo"
GRADING_INDEX = 10  # the pass that writes the finished picture in the captured frames
GENERATED_DIR = DIST_PROXY_DIR / "generated"

FORBIDDEN_IMPORT_PREFIXES = ("d3d11.dll", "libstdc++", "libgcc", "libwinpthread")


def find_zig() -> Path:
    for candidate in ("zig.exe", "zig"):
        found = shutil.which(candidate)
        if found:
            return Path(found)

    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        base = Path(local_appdata) / "Microsoft" / "WinGet"
        link = base / "Links" / "zig.exe"
        if link.is_file():
            return link
        packages = base / "Packages"
        if packages.is_dir():
            for match in sorted(packages.glob("zig.zig*/*/zig.exe")):
                if match.is_file():
                    return match

    raise FileNotFoundError(
        "Could not locate zig.exe in PATH or %LOCALAPPDATA%\\Microsoft\\WinGet"
    )


def _rva_to_offset(rva: int, sections: list[tuple[int, int, int, int]]) -> int:
    for virt_addr, virt_size, raw_ptr, raw_size in sections:
        span = max(virt_size, raw_size)
        if virt_addr <= rva < virt_addr + span:
            off = rva - virt_addr + raw_ptr
            return off
    raise ValueError(f"RVA {rva:#x} does not map to any PE section")


def _read_cstr(data: bytes, offset: int) -> str:
    end = data.find(b"\x00", offset)
    if end < 0:
        raise ValueError(f"Unterminated string at offset {offset:#x}")
    return data[offset:end].decode("ascii", errors="strict")


def parse_pe_exports_and_imports(pe_path: Path) -> tuple[dict[int, str], list[str]]:
    data = pe_path.read_bytes()
    if len(data) < 0x40 or data[:2] != b"MZ":
        raise ValueError(f"{pe_path} is not a valid MZ executable")

    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    if data[e_lfanew : e_lfanew + 4] != b"PE\x00\x00":
        raise ValueError(f"{pe_path} is missing PE signature")

    coff_off = e_lfanew + 4
    _machine, num_sections, _ts, _sym_ptr, _num_syms, opt_size, _chars = struct.unpack_from(
        "<HHIIIHH", data, coff_off
    )
    opt_off = coff_off + 20
    magic = struct.unpack_from("<H", data, opt_off)[0]
    if magic != 0x20B:
        raise ValueError(f"{pe_path} is not PE32+ (magic={magic:#x})")

    num_rva_and_sizes = struct.unpack_from("<I", data, opt_off + 108)[0]
    data_dir_off = opt_off + 112
    sec_off = opt_off + opt_size

    sections: list[tuple[int, int, int, int]] = []
    for i in range(num_sections):
        s_off = sec_off + i * 40
        virt_size, virt_addr, raw_size, raw_ptr = struct.unpack_from("<IIII", data, s_off + 8)
        sections.append((virt_addr, virt_size, raw_ptr, raw_size))

    exports: dict[int, str] = {}
    if num_rva_and_sizes > 0:
        exp_rva, exp_size = struct.unpack_from("<II", data, data_dir_off)
        if exp_rva != 0 and exp_size != 0:
            exp_off = _rva_to_offset(exp_rva, sections)
            (
                _flags,
                _ts,
                _maj,
                _min,
                _name_rva,
                ordinal_base,
                _num_funcs,
                num_names,
                _addr_funcs_rva,
                addr_names_rva,
                addr_ords_rva,
            ) = struct.unpack_from("<IIHHIIIIIII", data, exp_off)
            names_off = _rva_to_offset(addr_names_rva, sections)
            ords_off = _rva_to_offset(addr_ords_rva, sections)
            for i in range(num_names):
                name_rva = struct.unpack_from("<I", data, names_off + i * 4)[0]
                ord_idx = struct.unpack_from("<H", data, ords_off + i * 2)[0]
                ordinal = ordinal_base + ord_idx
                name = _read_cstr(data, _rva_to_offset(name_rva, sections))
                exports[ordinal] = name

    imports: list[str] = []
    if num_rva_and_sizes > 1:
        imp_rva, imp_size = struct.unpack_from("<II", data, data_dir_off + 8)
        if imp_rva != 0 and imp_size != 0:
            imp_off = _rva_to_offset(imp_rva, sections)
            while True:
                orig_first_thunk, _ts, _fwd, name_rva, first_thunk = struct.unpack_from(
                    "<IIIII", data, imp_off
                )
                if orig_first_thunk == 0 and name_rva == 0 and first_thunk == 0:
                    break
                if name_rva != 0:
                    imports.append(_read_cstr(data, _rva_to_offset(name_rva, sections)))
                imp_off += 20

    return exports, imports


def verify_proxy_pe(proxy_dll: Path) -> None:
    if not SYSTEM32_D3D11.is_file():
        raise FileNotFoundError(f"Missing reference {SYSTEM32_D3D11}")

    sys_exports, _ = parse_pe_exports_and_imports(SYSTEM32_D3D11)
    proxy_exports, proxy_imports = parse_pe_exports_and_imports(proxy_dll)

    if len(sys_exports) != 51:
        raise ValueError(f"Expected 51 exports in {SYSTEM32_D3D11}, found {len(sys_exports)}")
    if proxy_exports != sys_exports:
        missing = set(sys_exports.items()) - set(proxy_exports.items())
        extra = set(proxy_exports.items()) - set(sys_exports.items())
        raise ValueError(f"Export mismatch vs System32 d3d11.dll: missing={missing}, extra={extra}")

    for dll_name in proxy_imports:
        lower = dll_name.casefold()
        if any(lower.startswith(prefix) for prefix in FORBIDDEN_IMPORT_PREFIXES):
            raise ValueError(f"Forbidden PE import in {proxy_dll}: {dll_name}")

    print(
        f"Verified PE headers: {len(proxy_exports)} exports match System32\\d3d11.dll "
        f"(@1..@51); imports={proxy_imports}"
    )


def run_cmd(cmd: list[str], *, env: dict[str, str] | None = None, cwd: Path | None = None) -> None:
    for _ in range(3):
        result = subprocess.run(
            cmd,
            env=env,
            cwd=cwd,
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        # Zig on Windows sometimes fails to open its own files while it checks its cache; the next try works.
        if "file_open Unexpected" not in result.stderr:
            break
    if result.returncode != 0:
        details = (result.stdout + result.stderr).strip()
        suffix = f"\n{details}" if details else ""
        raise RuntimeError(f"Command failed (exit {result.returncode}): {' '.join(cmd)}{suffix}")


def compile_hlsl(source: bytes, entry: str, profile: str, path: Path, strict: bool = False) -> bytes:
    """DXBC for one entry point, from the system's d3dcompiler_47.dll (optimisation level 3)."""

    code, errors = ctypes.c_void_p(), ctypes.c_void_p()
    flags = D3DCOMPILE_OPTIMIZATION_LEVEL3 | (D3DCOMPILE_IEEE_STRICTNESS if strict else 0)
    result = ctypes.WinDLL("d3dcompiler_47.dll").D3DCompile(
        source, ctypes.c_size_t(len(source)), str(path).encode("utf-8"), None, ctypes.c_void_p(1),
        entry.encode(), profile.encode(), flags, 0, ctypes.byref(code), ctypes.byref(errors))
    messages = _blob_bytes(errors).decode(errors="replace") if errors.value else ""
    if result != 0 or not code.value:
        raise RuntimeError(f"Could not compile {path.name} {entry}: {messages}")
    return _blob_bytes(code)


TANK_SHADOW_STAGE = 7  # of dynamic_shadows

# Header group -> (symbol, source, entry point, profile, preprocessor definitions).
SHADERS = {
    "cinematic_camera": (
        ("kCinemaVs", "cinematic_camera.hlsl", "vs_main", "vs_5_0", ()),
        ("kCinemaPs", "cinematic_camera.hlsl", "main", "ps_5_0", ()),
        ("kExtract", "cinematic_camera.hlsl", "ps_halation_extract", "ps_5_0", ()),
        ("kBlurH", "cinematic_camera.hlsl", "ps_halation_blur_h", "ps_5_0", ()),
        ("kBlurV", "cinematic_camera.hlsl", "ps_halation_blur_v", "ps_5_0", ()),
    ),
    "track_mud": (
        ("kTrackMudLinkVs", "track_mud.hlsl", "vs_link", "vs_5_0", ("LINK",)),
        ("kTrackMudWheelVs", "track_mud.hlsl", "vs_wheel", "vs_5_0", ()),
        ("kTrackMudNearPs", "track_mud.hlsl", "ps_near", "ps_5_0", ()),
        ("kTrackMudFarPs", "track_mud.hlsl", "ps_far", "ps_5_0", ()),
    ),
    "track_blur": (
        ("kTrackBlurLinkVs", "track_blur.hlsl", "vs_moving_link", "vs_5_0", ("REDRAW", "LINK")),
        ("kTrackBlurWheelVs", "track_blur.hlsl", "vs_moving_wheel", "vs_5_0", ("REDRAW",)),
        ("kTrackBlurLinkClumpVs", "track_blur.hlsl", "vs_moving_clump", "vs_5_0", ("REDRAW", "LINK")),
        ("kTrackBlurWheelClumpVs", "track_blur.hlsl", "vs_moving_clump", "vs_5_0", ("REDRAW",)),
        ("kTrackBlurMovingPs", "track_blur.hlsl", "ps_moving", "ps_5_0", ("REDRAW",)),
        ("kTrackBlurVs", "track_blur.hlsl", "vs_whole", "vs_5_0", ()),
        ("kTrackBlurTileVs", "track_blur.hlsl", "vs_tile", "vs_5_0", ()),
        ("kTrackBlurCellsPs", "track_blur.hlsl", "ps_cells", "ps_5_0", ()),
        ("kTrackBlurTilesPs", "track_blur.hlsl", "ps_tiles", "ps_5_0", ()),
        ("kTrackBlurAroundPs", "track_blur.hlsl", "ps_around", "ps_5_0", ()),
        ("kTrackBlurPs", "track_blur.hlsl", "ps_blur", "ps_5_0", ()),
    ),
    "tank_probe": (
        ("kTankProbeVs", "tank_probe.hlsl", "vs_main", "vs_5_0", ()),
        ("kTankProbeSumPs", "tank_probe.hlsl", "sum_main", "ps_5_0", ()),
        ("kTankProbePs", "tank_probe.hlsl", "main", "ps_5_0", ()),
        ("kTankProbeCs", "../nvidia/kTankProbeCs.hlsl", "cs_main", "cs_5_0", ()),  # NVIDIA: see sniper_focus.cpp
        ("kTankProbeAmdCs", "tank_probe.hlsl", "cs_main", "cs_5_0", ("AMD_TREE_CS",)),  # AMD parallel tree reduction: see sniper_focus.cpp
    ),
    "used_tiles": (
        ("kUsedTilesVs", "../nvidia/used_tiles.hlsl", "vs_main", "vs_5_0", ()),  # NVIDIA only: see used_tiles.cpp
        ("kUsedTilesGs", "../nvidia/used_tiles.hlsl", "gs_main", "gs_5_0", ()),
    ),
    "shading_upscale": (
        ("kShadingUpscale", "../nvidia/shading_upscale.hlsl", "main", "ps_5_0", ()),  # NVIDIA only: see shading_upscale.cpp
    ),
    "water_box": (
        ("kWaterBoxVs", "../nvidia/water_box.hlsl", "vs_main", "vs_5_0", ()),  # NVIDIA only: see water_skip.cpp
        ("kWaterBoxGs", "../nvidia/water_box.hlsl", "gs_main", "gs_5_0", ()),
    ),
    "scenery_shadow": (
        ("kSceneryShadowHighestCs", "../nvidia/scenery_shadow_highest.hlsl", "cs_main", "cs_5_0", ()),  # NVIDIA only: see scenery_shadow.cpp
        ("kSceneryShadowDrawnPs", "../nvidia/scenery_shadow_highest.hlsl", "ps_drawn", "ps_5_0", ()),
        ("kSceneryShadowCountCs", "../nvidia/scenery_shadow_highest.hlsl", "cs_count", "cs_5_0", ()),
    ),
    "own_tank_sss": (
        ("kOwnTankSssVs", "own_tank_sss.hlsl", "vs_main", "vs_5_0", ()),
        ("kOwnTankSssPs", "own_tank_sss.hlsl", "main", "ps_5_0", ()),
        ("kOwnTankSssReplayPs", "own_tank_sss.hlsl", "replay_main", "ps_5_0", ()),
        ("kOwnTankSssReplayTilesCs", "own_tank_sss.hlsl", "cs_replay_tiles", "cs_5_0", ()),
        ("kOwnTankSssReplayDilateCs", "own_tank_sss.hlsl", "cs_dilate_2x2", "cs_5_0", ()),
    ),
    "fast_taa": (
        ("kFastTaaResolve", "fast_taa.hlsl", "ps_resolve", "ps_5_0", ()),
        ("kFastTaaOutput", "fast_taa.hlsl", "ps_output", "ps_5_0", ()),
        ("kFastTaaTriangle", "fast_taa.hlsl", "vs_triangle", "vs_5_0", ()),
        ("kFastTaaConstantsCs", "fast_taa.hlsl", "cs_constants", "cs_5_0", ()),
        ("kFastTaaResolveCs", "fast_taa.hlsl", "cs_resolve", "cs_5_0", ()),
        ("kFastTaaOutputPoints", "fast_taa.hlsl", "ps_output_points", "ps_5_0", ()),
    ),
    "ssr_v34": (
        ("kSsrV34TracePs", "ssr_v34_trace.hlsl", "main", "ps_5_0", ()),
        ("kSsrV34ResolvePs", "ssr_v34_resolve.hlsl", "main", "ps_5_0", ()),
        ("kSsrV34MergePs", "ssr_v34_merge.hlsl", "main", "ps_5_0", ("MERGE_PS_ONLY",)),
        ("kSsrV34FilterSsrCs", "ssr_v34_filters.hlsl", "main", "cs_5_0", ("SSR", "TILE 24")),
        ("kSsrV34FilterWaterCs", "ssr_v34_filters.hlsl", "main", "cs_5_0", ("WATER", "TILE 16")),
        ("kSsrV34PackCamCs", "ssr_v34_pack_cam.hlsl", "pack_cam", "cs_5_0", ()),
        ("kSsrV34TileCs", "ssr_v34_merge.hlsl", "tile", "cs_5_0", ()),
        ("kSsrV34CoarseCs", "ssr_v34_merge.hlsl", "coarse", "cs_5_0", ()),
        ("kSsrV34PacketCs", "ssr_v34_merge.hlsl", "packet", "cs_5_0", ()),
        ("kSsrV34ReceiversCs", "ssr_v34_merge.hlsl", "receivers", "cs_5_0", ()),
    ),
    "empty_pass": (
        ("kEmptyPassLens", "empty_pass.hlsl", "ps_lens", "ps_5_0", ()),
        ("kEmptyPassInterface", "empty_pass.hlsl", "ps_interface", "ps_5_0", ()),
        ("kClearShapesGs", "../nvidia/clear_shapes.hlsl", "gs_main", "gs_5_0", ()),
    ),
    "fast_surfaces": (  # 4_0 like the game's: from 5_0 on a driver may reorder the maths, and AMD's then rounds differently
        ("kFastGround", "fast_ground.hlsl", "main", "ps_4_0", ()),
        ("kFastWall", "fast_wall.hlsl", "main", "ps_4_0", ()),
        ("kFastLeaves", "fast_leaves.hlsl", "main", "ps_4_0", ()),
        ("kFastLeafColours", "../nvidia/fast_leaf_colours.hlsl", "main", "ps_4_0", ()),
        ("kFastFacingLeafColours", "../nvidia/fast_leaf_colours.hlsl", "main", "ps_4_0", ("FACING",)),
        ("kFastSmoke", "../nvidia/fast_smoke.hlsl", "main", "ps_5_0", ()),
    ),
    "tank_shadow": (  # the mod package's vehicle shadow filter with merged maths. NVIDIA only: see fast_surfaces.cpp
        ("kFastTankShadow", "../../../shadow_resolve.hlsl", "main", "ps_5_0",
         ("MAD(a, b, c) mad(a, b, c)", *(f"{name} {value}" for name, value in _resolve_defines(TANK_SHADOW_STAGE).items()))),
    ),
}


def byte_rows(code: bytes) -> list[str]:
    return ["    " + ", ".join(f"0x{b:02x}" for b in code[i:i + 16]) + "," for i in range(0, len(code), 16)]


# Only V5.5.2 draws with these, and the TAA picture test runs V8.
NOT_DRAWN = {"kFastTaaResolve", "kFastTaaOutput"}
SCENERY_FILTER = SHADER_DIR / "nvidia" / "scenery_shadow.hlsl"  # built by write_scenery_shadow
SCENERY_FILTER_AMD = SHADER_DIR / "main" / "scenery_shadow_amd.hlsl"  # built by write_scenery_shadow
ASM_CONSTANTS = PROXY_DIR.parent / "asm_constants.hlsli"


def vendor_shaders() -> list[tuple[str, str, Path]]:
    """(brand, name of the main shader it replaces, file) for everything in shaders/nvidia and shaders/amd."""
    groups = {row[0]: group for group, rows in SHADERS.items() for row in rows}
    own = {(SHADER_DIR / "main" / row[1]).resolve() for rows in SHADERS.values() for row in rows} | {SCENERY_FILTER}  # not versions
    found = [(brand, path.stem, path) for brand in VENDORS for path in sorted((SHADER_DIR / brand).glob("*.hlsl"))
             if path.resolve() not in own]
    for brand, symbol, path in found:
        if symbol not in groups:
            raise RuntimeError(f"{brand}/{path.name} is not named after a main shader in SHADERS")
        if groups[symbol] not in PICTURE_TESTS:
            raise RuntimeError(f"{brand}/{path.name}: add a picture test for {groups[symbol]} to PICTURE_TESTS first")
        if symbol in NOT_DRAWN:
            raise RuntimeError(f"{brand}/{path.name}: the picture test never draws {symbol}")
    return found


def write_shaders(export_dir: Path | None = None) -> None:
    """Compile the same inputs for the built-in headers or a developer DXBC folder."""
    names, table = [], []
    vendors = {}  # main shader -> its versions
    for brand, symbol, path in vendor_shaders():
        vendors.setdefault(symbol, []).append((brand, path))
    vendor_lines = ["// Generated by build_proxy.py. Do not edit.", ""]
    for group, shaders in SHADERS.items():
        lines = ["// Generated by build_proxy.py. Do not edit.", "#pragma once", ""]
        for symbol, filename, entry, profile, defines in shaders:
            prefix = "".join(f"#define {define}\n" for define in defines).encode("ascii")
            versions = [(symbol, SHADER_DIR / "main" / filename, lines)]
            for brand, path in vendors.get(symbol, ()):
                name = symbol + brand.capitalize()
                versions.append((name, path, vendor_lines))
                table.append(f'    {{{VENDORS[brand]:#x}, "{brand.upper()}", Id::{symbol}, {{Id::{name}, {name}, sizeof({name})}}}},')
            for name, path, target in versions:
                code = compile_hlsl(prefix + path.read_bytes(), entry, profile, path, strict=group == "tank_shadow")
                if export_dir is not None:
                    write_atomic(export_dir / f"{name}.dxbc", code)
                    continue
                names.append(f'SHADER({name})\n')
                target.append(f"static const unsigned char {name}[{len(code)}] = {{")
                target.extend(byte_rows(code))
                target.append("};")
        if export_dir is None:
            write_atomic(GENERATED_DIR / f"{group}_dxbc.h", ("\n".join(lines) + "\n").encode("ascii"))
    if export_dir is None:
        write_atomic(GENERATED_DIR / "shader_symbols.inc", "".join(names).encode("ascii"))
        vendor_lines += ["static const VendorShader kVendorShaders[] = {", *table, "    {},", "};"]
        write_atomic(GENERATED_DIR / "vendor_shaders.h", ("\n".join(vendor_lines) + "\n").encode("ascii"))


# Letters in water_surface_variants.h -> switches, and the game's slot order. A slot is left out with its switch.
WATER_SWITCHES = {"F": "FLAT", "O": "OUTLAND", "D": "DIRECTIONS", "A": "AMPLITUDES", "S": "SECOND", "C": "COAST", "X": "SPLIT"}
WATER_SAMPLERS = ("POINT LINEAR TINT WAKE DIRECTIONS AMPLITUDES SCENE REFLECTION COAST WAVEA WAVEB SECONDA SECONDB RAMP "
                  "SPRAY BOTTOM").split()
WATER_TEXTURES = ("AMPLITUDES DIRECTIONS WAVEA WAVEB SECONDA SECONDB WAKE COAST SCENE BOTTOM RAMP SPRAY REFLECTION DEPTH "
                  "FOG UNDER TINT").split()
WATER_OPTIONAL = {"DIRECTIONS": "D", "AMPLITUDES": "A", "COAST": "C", "TINT": "O", "SECONDA": "S", "SECONDB": "S"}


def water_variants() -> list[tuple[int, str]]:
    """(stock shader hash, switch letters) per row of water_surface_variants.h."""
    text = (PROXY_DIR / "water_surface_variants.h").read_text("ascii")
    return [(int(h, 16), s) for h, s in re.findall(r"^WATER_SURFACE\((0x[0-9a-f]{16}), (\w+)\)$", text, re.M)]


def water_defines(switches: str) -> str:
    """The preprocessor lines that make water_surface.hlsl fit one stock shader."""
    lines = [f"#define HAS_{name} {int(letter in switches)}" for letter, name in WATER_SWITCHES.items()]
    for kind, names in (("S", WATER_SAMPLERS), ("T", WATER_TEXTURES)):
        used = [n for n in names if WATER_OPTIONAL.get(n, "") in switches]
        lines += [f"#define {kind}_{name} {kind.lower()}{i}" for i, name in enumerate(used)]
    return "\n".join(lines) + "\n"


def strip_dxbc(code: bytes) -> bytes:
    """Bytecode without reflection and debug data."""
    from shadows.asm_kernel import _blob_bytes  # noqa: PLC0415

    out = ctypes.c_void_p()
    if ctypes.WinDLL("d3dcompiler_47.dll").D3DStripShader(code, ctypes.c_size_t(len(code)), 7, ctypes.byref(out)):
        raise RuntimeError("Could not strip a compiled shader")
    return _blob_bytes(out)


def lzms_pack(data: bytes) -> bytes:
    """Windows Compression API, LZMS, as water_surface.cpp unpacks it."""
    cabinet = ctypes.WinDLL("cabinet.dll", use_last_error=True)
    handle, size, block = ctypes.c_void_p(), ctypes.c_size_t(), ctypes.c_uint32(len(data))
    out = ctypes.create_string_buffer(len(data))
    if not cabinet.CreateCompressor(5, None, ctypes.byref(handle)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        # One block for everything, so the shaders are matched against each other.
        if not (cabinet.SetCompressorInformation(handle, 1, ctypes.byref(block), ctypes.c_size_t(4))
                and cabinet.Compress(handle, data, ctypes.c_size_t(len(data)), out, ctypes.c_size_t(len(data)), ctypes.byref(size))):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        cabinet.CloseCompressor(handle)
    return out.raw[:size.value]


def write_water_surface() -> None:
    path = SHADER_DIR / "main" / "water_surface.hlsl"
    source = path.read_bytes()

    def build(row: tuple[int, str]) -> bytes:
        return strip_dxbc(compile_hlsl(water_defines(row[1]).encode() + source, "main", "ps_5_0", path))

    with ThreadPoolExecutor(8) as pool:
        blobs = list(pool.map(build, water_variants()))
    packed = lzms_pack(b"".join(blobs))
    offsets = [0, *accumulate(map(len, blobs))]
    lines = ["// Generated by build_proxy.py. Do not edit.", "#pragma once", "",
             f"static const unsigned int kWaterSurfaceOffsets[{len(offsets)}] = {{{', '.join(map(str, offsets))}}};",
             f"static const unsigned char kWaterSurfacePacked[{len(packed)}] = {{", *byte_rows(packed), "};"]
    write_atomic(GENERATED_DIR / "water_surface_dxbc.h", ("\n".join(lines) + "\n").encode("ascii"))


def scenery_variants() -> list[tuple[int, int, int, int]]:
    """(shader hash, cloud layers, fades to the distant tiles, sampler layout) per row of scenery_shadow_variants.h."""
    text = (PROXY_DIR / "scenery_shadow_variants.h").read_text("ascii")
    return [(int(h, 16), int(c), int(f), int(l)) for h, c, f, l in re.findall(
        r"^SCENERY_SHADOW\((0x[0-9a-f]{16}), (\d), (\d), (\d)\)$", text, re.M)]


def scenery_defines(clouds: int, fades: int, layout: int = 0) -> dict[str, str]:
    """What asm_kernel.py reads from the game's shader; run_scenery_shadow_test compares the two."""
    maps = range(clouds)
    textures = ["atlasIndirectHMSampler", "atlasTilesHMSampler", "g_asmDistantIndexSampler", "g_asmIndexSampler",
                *(f"g_cloudsShadowMap{i}Sml" for i in maps), "g_GBufferChannel0", "g_hierarchicalZMap", "g_asmDepthAtlasTexture"]
    if layout == 1 and clouds:
        samplers = ["SS_FILTER_POINT_ADDRESS_CLAMP", *(f"g_cloudsShadowMap{i}Sml" for i in maps),
                    "g_asmIndexSampler", "g_asmDistantIndexSampler", "SS_ASMDEPTHATLASSAMPLERLINEAR",
                    "atlasIndirectHMSampler", "atlasTilesHMSampler"]
    else:
        samplers = ["SS_FILTER_POINT_ADDRESS_CLAMP", "g_asmIndexSampler", *(f"g_cloudsShadowMap{i}Sml" for i in maps),
                    "g_asmDistantIndexSampler", "SS_ASMDEPTHATLASSAMPLERLINEAR", "atlasIndirectHMSampler", "atlasTilesHMSampler"]
    values = {"CLOUDS": clouds, "FAR_BLEND": fades, "REG_Globals": "b0", "REG_PerFrame": "b1", "REG_PerView": "b2",
              **{f"REG_t_{name}": f"t{i}" for i, name in enumerate(textures)},
              **{f"REG_s_{name}": f"s{i}" for i, name in enumerate(samplers)},
              "C_Globals_size": 228, "C_g_asmCoverageOffset": 226, "C_g_asmDerivedFovBias": 227,
              "C_PerFrame_size": 71, "C_g_DRRParams": 8, "C_g_asmParams": 25, "C_g_atlasDescHM": 63,
              "C_PerView_size": 74, "C_g_invViewMat": 4, "C_g_asmDistantIndexTexMat": 44, "C_g_asmIndexTexMat": 48,
              "C_g_cameraPos": 65, "C_g_farPlane": 70}
    if clouds:
        values |= {"C_g_cloudsShadowParams": 1, **{f"C_g_cloudsShadowProjMat{i}": 2 + 4 * i for i in maps}}
    return {name: str(value) for name, value in values.items()}


def compile_scenery_shadow(clouds: int, fades: int, detail: int, asks: int, layout: int = 0) -> bytes:
    """The scenery shadow filter for NVIDIA cards. With `asks` it has the shortcut of scenery_shadow.cpp."""
    path = SCENERY_FILTER
    defines = scenery_defines(clouds, fades, layout) | {"DETAIL": f"{detail}.0"} | ({"HIGHEST_DEPTH": "t15"} if asks else {})
    header = "".join(f"#define {name} {value}\n" for name, value in defines.items()).encode("ascii")
    return strip_dxbc(compile_hlsl(header + path.read_bytes(), "main", "ps_5_0", path))


def compile_scenery_shadow_amd(clouds: int, fades: int, detail: int, layout: int = 0) -> bytes:
    """The faster scenery shadow filter for AMD cards (no extra highest-depth pass)."""
    path = SCENERY_FILTER_AMD
    defines = scenery_defines(clouds, fades, layout) | {"DETAIL": f"{detail}.0", "DETAIL_INT": str(detail)}
    header = ("".join(f"#define {name} {value}\n" for name, value in defines.items()) + '#line 1 "asm_constants.hlsli"\n').encode("ascii")
    return strip_dxbc(compile_hlsl(header + ASM_CONSTANTS.read_bytes() + b'\n#line 1 "scenery_shadow_amd.hlsl"\n' + path.read_bytes(), "main", "ps_5_0", path))


def write_scenery_shadow() -> None:
    lines, table, amd_table = ["// Generated by build_proxy.py. Do not edit.", "#pragma once", ""], [], []
    for _, clouds, fades, layout in scenery_variants():
        row, amd_row = [], []
        for detail in (1, 2):
            for asks in (0, 1):
                code = compile_scenery_shadow(clouds, fades, detail, asks, layout)
                name = f"kSceneryShadow{clouds}{fades}{layout}{detail}{asks}"
                lines += [f"static const unsigned char {name}[{len(code)}] = {{", *byte_rows(code), "};"]
                row.append(f"{{{name}, sizeof({name})}}")
            amd_code = compile_scenery_shadow_amd(clouds, fades, detail, layout)
            amd_name = f"kSceneryShadowAmd{clouds}{fades}{layout}{detail}"
            lines += [f"static const unsigned char {amd_name}[{len(amd_code)}] = {{", *byte_rows(amd_code), "};"]
            amd_row.append(f"{{{amd_name}, sizeof({amd_name})}}")
        table.append(f"    {{{{{row[0]}, {row[1]}}}, {{{row[2]}, {row[3]}}}}},")
        amd_table.append(f"    {{{amd_row[0]}, {amd_row[1]}}},")
    lines += ["// [variant][detail - 1][asks for the highest depth]",
              "static const struct { const unsigned char* data; SIZE_T size; } kSceneryShadowFilters[][2][2] = {", *table, "};",
              "// [variant][detail - 1] (AMD RDNA filter-only replacement)",
              "static const struct { const unsigned char* data; SIZE_T size; } kSceneryShadowAmdFilters[][2] = {", *amd_table, "};"]
    write_atomic(GENERATED_DIR / "scenery_shadow_filter_dxbc.h", ("\n".join(lines) + "\n").encode("ascii"))


def write_manifest_header() -> None:
    data = json.loads((PROXY_DIR.parents[1] / "client_manifest.json").read_text("utf-8"))
    write_atomic(PROXY_DIR / "generated_manifest.h", manifest_header(data).encode("ascii"))


def manifest_header(data: dict) -> str:
    """generated_manifest.h for client_manifest.json data; a test keeps the committed copy in step."""
    header = ("// Generated from client_manifest.json by build_proxy.py\n#pragma once\n"
              f"constexpr unsigned kClientTimestamp = {data['pe_timestamp']:#x}u;\n"
              f"constexpr unsigned kClientImageSize = {data['image_size']:#x}u;\n")
    # File offset -> RVA: .rdata and .data sit at other deltas than .text.
    rdata, data_section = data["preset_rva_delta"], data["data_rva_delta"]
    for key in ("LEGACY_A2", "PATCH_A1", "PATCH_A2_HOOK", "PATCH_A2_CAVE", "PATCH_B", "PATCH_C",
                "SNIPER_CORNER_CALL", "SNIPER_RANGE_CALL", "FIT_CORNERS",
                "PATCH_E_ASM", "ASM_RADIUS_LOAD", "ASM_INDEX_FILL", "ASM_INDEX_UPLOAD", "ASM_ROOT_WALK", "ASM_ROOT_SEARCH", "ASM_BOX_TEST",
                "ASM_ONE_CONST", "ASM_ATLAS_SIZE", "ASM_SPLIT_TABLES"):
        offsets = data["OFF_" + key]
        delta = {"PATCH_C": rdata, "ASM_ONE_CONST": rdata, "ASM_SPLIT_TABLES": rdata,
                 "PATCH_E_ASM": data_section}.get(key, data["text_rva_delta"])
        if isinstance(offsets, list):
            values = ", ".join(f"{n + delta:#x}u" for n in offsets)
            header += f"constexpr unsigned RVA_{key}[] = {{{values}}};\n"
        else:
            header += f"constexpr unsigned RVA_{key} = {offsets + delta:#x}u;\n"
    # Layout-dependent displacements: the A2 jumps (both ends in .text) and the stock ASM radius load.
    header += (f"constexpr int kPatchA2HookRel = {data['OFF_PATCH_A2_CAVE'] - (data['OFF_PATCH_A2_HOOK'] + 5)};\n"
               f"constexpr int kPatchA2BackRel = {(data['OFF_PATCH_A2_HOOK'] + 8) - (data['OFF_PATCH_A2_CAVE'] + 26)};\n"
               f"constexpr int kAsmRadiusStockDisp = {data['ASM_RADIUS_STOCK_DISP']};\n")
    for name, rva in data["cpu_opt_rva"].items():  # CPU optimizer hooks, already RVAs
        header += f"constexpr unsigned RVA_CPU_{name} = {rva:#x}u;\n"
    return header


def proxy_source_id(folder: Path = PROXY_DIR) -> str:
    """Match status.rs: sorted DLL inputs, independent of checkout line endings."""
    digest = sha256()
    folders = [folder, *(folder / "shaders" / name for name in ("main", *VENDORS))]
    for path in (p for f in folders if f.is_dir() for p in sorted(f.iterdir(), key=lambda p: p.name)):
        if path.name == "test_proxy.cpp" or (
            path.name != "build_proxy.py" and path.suffix not in {".cpp", ".h", ".hlsl", ".hlsli", ".S", ".def"}
        ):
            continue
        digest.update(path.relative_to(folder).as_posix().encode() + b"\0" + path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return digest.hexdigest()[:12]


def write_build_header() -> str:
    def git(*args):
        return subprocess.check_output(
            ["git", *args], cwd=PROXY_DIR, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).strip()

    try:
        commit = git("rev-parse", "HEAD").decode("ascii")[:12]
        if git("status", "--porcelain", "--", ".", "../../client_manifest.json"):
            commit += "-dirty"
    except (OSError, subprocess.CalledProcessError):
        commit = "unknown"
    stamp = f"WOTGIM-BUILD:{commit}:{proxy_source_id()}"
    write_atomic(GENERATED_DIR / "proxy_build.h", f'#define PROXY_BUILD "{stamp}"\n'.encode("ascii"))
    return stamp


def build_artifacts(zig: Path) -> tuple[Path, Path, Path]:
    DIST_PROXY_DIR.mkdir(parents=True, exist_ok=True)
    print(write_build_header())
    write_shaders()
    write_water_surface()
    write_scenery_shadow()
    out_dll = DIST_PROXY_DIR / "d3d11.dll"
    out_ini = DIST_PROXY_DIR / "eu_shadow_proxy.ini"
    out_test = DIST_PROXY_DIR / "test_proxy.exe"

    dll_sources = [
        PROXY_DIR / "dllmain.cpp",
        PROXY_DIR / "proxy_d3d11.cpp",
        PROXY_DIR / "context_wrap.cpp",
        PROXY_DIR / "device_wrap.cpp",
        PROXY_DIR / "shadow_atlas.cpp",
        PROXY_DIR / "post_process.cpp",
        PROXY_DIR / "config.cpp",
        PROXY_DIR / "shader_override.cpp",
        PROXY_DIR / "cinema.cpp",
        PROXY_DIR / "sniper_focus.cpp",
        PROXY_DIR / "own_tank_sss.cpp",
        PROXY_DIR / "fast_taa.cpp",
        PROXY_DIR / "ssr_v34.cpp",
        PROXY_DIR / "water_surface.cpp",
        PROXY_DIR / "water_skip.cpp",
        PROXY_DIR / "depth_redo.cpp",
        PROXY_DIR / "shader_patch.cpp",
        PROXY_DIR / "sky_light.cpp",
        PROXY_DIR / "shading_upscale.cpp",
        PROXY_DIR / "used_tiles.cpp",
        PROXY_DIR / "unread_copy.cpp",
        PROXY_DIR / "scenery_shadow.cpp",
        PROXY_DIR / "track_mud.cpp",
        PROXY_DIR / "track_mud_mesh.cpp",
        PROXY_DIR / "track_blur.cpp",
        PROXY_DIR / "pass_checks.cpp",
        PROXY_DIR / "empty_pass.cpp",
        PROXY_DIR / "grading_copy.cpp",
        PROXY_DIR / "fast_surfaces.cpp",
        PROXY_DIR / "scenery_detail.cpp",
        PROXY_DIR / "exports_fwd.S",
        PROXY_DIR / "d3d11.def",
    ]
    for src in dll_sources:
        if not src.is_file():
            raise FileNotFoundError(f"Missing proxy source file: {src}")

    cmd_dll = [
        str(zig),
        "c++",
        "-target",
        "x86_64-windows-gnu",
        "-shared",
        "-O2",
        "-Wall",
        "-Wextra",
        "-fno-exceptions",
        "-fno-rtti",
        "-static-libgcc",
        "-static-libstdc++",
        f"-I{GENERATED_DIR}",
        *(str(s) for s in dll_sources),
        "-luser32",
        "-lshell32",
        "-lws2_32",
        "-lkernel32",
        "-o",
        str(out_dll),
    ]
    run_cmd(cmd_dll, cwd=PROJECT_DIR)
    verify_proxy_pe(out_dll)

    src_ini = PROXY_DIR / "eu_shadow_proxy.ini"
    write_atomic(out_ini, src_ini.read_bytes())

    test_src = PROXY_DIR / "test_proxy.cpp"
    if not test_src.is_file():
        raise FileNotFoundError(f"Missing test source file: {test_src}")

    cmd_test = [
        str(zig),
        "c++",
        "-target",
        "x86_64-windows-gnu",
        "-O2",
        "-Wall",
        "-Wextra",
        "-fno-exceptions",
        "-fno-rtti",
        "-static-libgcc",
        "-static-libstdc++",
        f"-I{PROXY_DIR}",
        f"-I{GENERATED_DIR}",
        str(test_src),
        str(PROXY_DIR / "cinema.cpp"),
        str(PROXY_DIR / "shader_override.cpp"),
        str(PROXY_DIR / "scenery_detail.cpp"),
        str(PROXY_DIR / "track_mud_mesh.cpp"),
        "-luser32",
        "-lkernel32",
        "-ldxgi",
        "-o",
        str(out_test),
    ]
    run_cmd(cmd_test, cwd=PROJECT_DIR)

    for path in (out_dll, out_ini, out_test):
        digest = sha256(path.read_bytes()).hexdigest()
        print(f"Built {path} ({path.stat().st_size} bytes, SHA-256 {digest})")

    return out_dll, out_ini, out_test


def extract_patched_stage7_dxbc(client: Path) -> bytes:
    from shadows.effect import extract_stages
    from shadows.asm_kernel import patch_dynamic_dxbc

    shaders_pkg = client / "res" / "packages" / "shaders.pkg"
    if not shaders_pkg.is_file():
        raise FileNotFoundError(f"Missing {shaders_pkg} for Stage 7 DXBC extraction")

    with ZipFile(shaders_pkg) as pkg:
        fxo_bytes = pkg.read(STAGE7_FXO_PATH)
    with ZipFile(BytesIO(fxo_bytes)) as fxo:
        effect_bytes = fxo.read("effect")
    stages = extract_stages(effect_bytes)
    return patch_dynamic_dxbc(stages[STAGE7_INDEX], STAGE7_INDEX)


def extract_grading_dxbc(client: Path) -> bytes:
    from shadows.effect import extract_stages  # noqa: PLC0415

    with ZipFile(client / "res" / "packages" / "shaders.pkg") as pkg, ZipFile(BytesIO(pkg.read(GRADING_FXO_PATH))) as fxo:
        return extract_stages(fxo.read("effect"))[GRADING_INDEX]


def run_cinema_test(out_dll: Path, out_test: Path, client: Path, *, overrides: bool = False) -> None:
    with TemporaryDirectory(prefix="eu_shadow_proxy_cinema_") as tmp_dir:
        tmp = Path(tmp_dir)
        shutil.copy2(out_dll, tmp / "d3d11.dll")
        shutil.copy2(out_test, tmp / "test_proxy.exe")
        ini = "[ShadowProxy]\nEnabled=1\nLogLevel=2\n"
        if overrides:
            folder = tmp / "trial shaders"
            folder.mkdir()
            ini += "ShaderDir=trial shaders\n"
            # One valid vertex shader, one wrong stage, one truncated file and two absent files.
            write_shaders(tmp / "export")
            vs = (tmp / "export/kCinemaVs.dxbc").read_bytes()
            (folder / "kCinemaVs.dxbc").write_bytes(vs)
            (folder / "kCinemaPs.dxbc").write_bytes(vs)
            (folder / "kExtract.dxbc").write_bytes(vs[:-1])
        (tmp / "eu_shadow_proxy.ini").write_text(ini, encoding="ascii")
        (tmp / "grading.dxbc").write_bytes(extract_grading_dxbc(client))
        print(f"--- Running WARP test: cinema filter (overrides={overrides}) ---")
        run_cmd([str(tmp / "test_proxy.exe"), "--check-cinema", str(tmp / "grading.dxbc")],
                env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, cwd=tmp)
        log = (tmp / "eu_shadow_proxy.log").read_text(encoding="ascii")
        if "Cinema filter on" not in log or "Cinema filter off" not in log:
            raise RuntimeError("Proxy did not log the cinema filter turning on and off")
        if overrides:
            from shadows.trace_analyze import fnv1a64  # noqa: PLC0415

            expected = (f"kCinemaVs loaded hash={fnv1a64(vs):016x}", "kCinemaVs accepted", "kCinemaPs rejected",
                        "kExtract damaged", "kBlurH missing", "kBlurV missing")
            if log.count("kCinemaVs loaded") != 1 or "kCinemaVs loaded" not in log.partition("Config:")[0]:
                raise RuntimeError("Shader overrides must load once at startup")
            for message in expected:
                if f"Shader override {message}" not in log:
                    raise RuntimeError(f"Missing shader override result: {message}\n{log}")
        elif "Shader override" in log:
            raise RuntimeError("Unexpected override without ShaderDir")


def run_scenery_detail_test(out_test: Path, client: Path) -> None:
    """The scenery detail patch against the real exe, mapped copy-on-write (the file is not changed)."""
    print("--- Running test: scenery distance detail patch ---")
    run_cmd([str(out_test), "--check-scenery-detail", str(client / "win64" / "WorldOfTanks.exe")], cwd=out_test.parent)


TAA_FXO_PATH = "shaders/anti_aliasing/taa.10.dx11.fxo"


# V8, V8 on an NVIDIA card, V8 with other GPU work before #1, V8 without its textures or its shaders (V5.5.2 stands in), off
TAA_CASES = ((1, ""), (1, "nvidia"), (2, ""), (3, ""), (4, ""), (0, ""))


def run_fast_taa_test(out_dll: Path, out_test: Path, client: Path, cases=TAA_CASES) -> tuple[bytes, str]:
    """Also returns the frames (mode 5 only) and the log of the last case."""
    from shadows.effect import extract_stages  # noqa: PLC0415

    with ZipFile(client / "res" / "packages" / "shaders.pkg") as pkg, ZipFile(BytesIO(pkg.read(TAA_FXO_PATH))) as fxo:
        stages = extract_stages(fxo.read("effect"))
    with ZipFile(client / "res" / "packages" / "shaders.pkg") as pkg, \
         ZipFile(BytesIO(pkg.read("shaders/gpu_particles/resolve_oit.10.dx11.fxo"))) as fxo:
        particle_composite = extract_stages(fxo.read("effect"))[4]
    with ZipFile(client / "res" / "packages" / "shaders.pkg") as pkg, \
         ZipFile(BytesIO(pkg.read("shaders/edgeDetect/transfer.10.dx11.fxo"))) as fxo:
        outline_overlay = extract_stages(fxo.read("effect"))[21]
    for mode, brand in cases:
        fast = int(mode > 0)
        with TemporaryDirectory(prefix="eu_shadow_proxy_taa_") as tmp_dir:
            tmp = Path(tmp_dir)
            shutil.copy2(out_dll, tmp / "d3d11.dll")
            shutil.copy2(out_test, tmp / "test_proxy.exe")
            for name, index in (("pre", 9), ("resolve", 1), ("output", 10)):
                (tmp / f"{name}.dxbc").write_bytes(stages[index])
            (tmp / "particles.dxbc").write_bytes(particle_composite)
            (tmp / "outline.dxbc").write_bytes(outline_overlay)
            (tmp / "eu_shadow_proxy.ini").write_text(
                f"[ShadowProxy]\nEnabled=1\nFastTAA={fast}\nTAAJitter={16 if mode in (1, 3, 4, 5) else 4}\nLogLevel=2\n",
                encoding="ascii")
            print(f"--- Running WARP test: fast TAA (mode {mode}, {brand or 'main'} shaders) ---")
            run_cmd([str(tmp / "test_proxy.exe"), "--check-fast-taa", str(tmp), str(mode), *vendor_option(brand)],
                    env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, cwd=tmp)
            log = (tmp / "eu_shadow_proxy.log").read_text(encoding="ascii")
            if f"FastTAA={fast}" not in log or log.count("TAA pass ") != 4:
                raise RuntimeError("Proxy did not log the FastTAA setting and its four passes")
            if fast and f"Fast TAA ready ({'V5.5.2' if mode == 4 else 'V8'})" not in log:
                raise RuntimeError("Proxy did not start the expected version of Fast TAA")
            if ("Shader kFastTaaResolveCs: NVIDIA version" in log) != (brand == "nvidia"):
                raise RuntimeError("Fast TAA did not pick its shader by graphics card")
            if ("V5.5.2 runs instead" in log) != (mode in (3, 4)):
                raise RuntimeError("Fast TAA did not fall back to V5.5.2 only when V8 could not be made")
            kept = "point" if mode in (1, 5) else "depth"
            if mode in (1, 3, 4, 5) and not all(f"{kept} history {size}" in log for size in ("64x48", "96x64")):
                raise RuntimeError("Proxy did not follow the new screen size")
            if ("drawn after all" in log) != (mode == 2):
                raise RuntimeError("Proxy drew a skipped #9 at the wrong time")
            if ("TAA jitter: 16 positions" in log) != (mode in (1, 3, 4, 5)):
                raise RuntimeError("TAAJitter did not take the offset table as set")
            if mode == 1 and "Empty pass b5308a060ce08689: first skip" not in log:
                raise RuntimeError("Fast TAA made the proxy forget that the tank outline is empty")
            frames = (tmp / "result.bin").read_bytes() if mode == 5 else b""
    return frames, log


def vendor_option(brand: str) -> list[str]:
    return ["--vendor", str(VENDORS.get(brand, 1))]  # 1: no brand, so the main shaders run on every card


# Header group -> frames and log of a test that draws a detailed picture on a card of the given brand ("" = the main shaders).
PICTURE_TESTS = {
    "fast_taa": lambda dll, test, client, brand: run_fast_taa_test(dll, test, client, ((5, brand),)),
    "fast_surfaces": lambda dll, test, client, brand: draw_fast_surfaces(dll, test, client, 1, brand),
}


def run_vendor_picture_tests(out_dll: Path, out_test: Path, client: Path, vendor: int | None = None) -> None:
    """Every NVIDIA and AMD version (or those for one vendor ID) must run on its brand and draw what the main shader draws."""
    versions = [v for v in vendor_shaders() if vendor in (None, VENDORS[v[0]])]
    if not versions:
        print("No NVIDIA or AMD versions to compare on this card")
    for group, test in PICTURE_TESTS.items():
        symbols = {row[0] for row in SHADERS[group]}
        brands = {brand for brand, symbol, _ in versions if symbol in symbols}
        main = test(out_dll, out_test, client, "")[0] if brands else b""
        for brand in sorted(brands):
            frames, log = test(out_dll, out_test, client, brand)
            for _, symbol, _ in (v for v in versions if v[0] == brand and v[1] in symbols):
                if f"Shader {symbol}: {brand.upper()} version" not in log:
                    raise RuntimeError(f"The picture test did not run {brand}/{symbol}.hlsl")
            different = sum(a != b for a, b in zip(main, frames, strict=True))
            if different or not main:
                raise RuntimeError(f"The {brand} shaders of {group} change the picture: {different} of {len(main)} bytes differ")
            print(f"[PASS] {group}: the {brand} version draws the main shader's picture ({len(main)} bytes)")


SSR_FXO_PATH = "shaders/std_effects/ssr.10.dx11.fxo"
BLUR_FXO_PATH = "shaders/auxiliary/bilateral_blur.10.dx11.fxo"
WATER_PROBE_FXO_PATH = "shaders/water/water_probe.10.dx11.fxo"
WATER_DEPTH_FXO_PATH = "shaders/water/depth_flat.10.dx11.fxo"
STRETCH_FXO_PATH = "shaders/system/stretch_rect.10.dx11.fxo"


def run_ssr_v34_test(out_dll: Path, out_test: Path, client: Path) -> None:
    from shadows.effect import extract_stages  # noqa: PLC0415

    with ZipFile(client / "res" / "packages" / "shaders.pkg") as pkg:
        with ZipFile(BytesIO(pkg.read(SSR_FXO_PATH))) as fxo:
            ssr_stages = extract_stages(fxo.read("effect"))
        with ZipFile(BytesIO(pkg.read(BLUR_FXO_PATH))) as fxo:
            blur_stages = extract_stages(fxo.read("effect"))
        with ZipFile(BytesIO(pkg.read(WATER_PROBE_FXO_PATH))) as fxo:
            water_stages = extract_stages(fxo.read("effect"))
        with ZipFile(BytesIO(pkg.read(WATER_DEPTH_FXO_PATH))) as fxo:
            water_depth_stages = extract_stages(fxo.read("effect"))
        with ZipFile(BytesIO(pkg.read(STRETCH_FXO_PATH))) as fxo:
            filter_copy = extract_stages(fxo.read("effect"))[1]
    # (SSRv34, SSRSurfaces, SSRWaterRec): every combination; without its parent a part does nothing.
    for enabled, surfaces, water in ((1, 1, 1), (1, 1, 0), (1, 0, 1), (1, 0, 0), (0, 1, 1)):
        parts = enabled * (surfaces + 2 * water)
        with TemporaryDirectory(prefix="eu_shadow_proxy_ssr34_") as tmp_dir:
            tmp = Path(tmp_dir)
            shutil.copy2(out_dll, tmp / "d3d11.dll")
            shutil.copy2(out_test, tmp / "test_proxy.exe")
            (tmp / "half_depth.dxbc").write_bytes(ssr_stages[13])
            (tmp / "trace.dxbc").write_bytes(ssr_stages[8])
            (tmp / "resolve.dxbc").write_bytes(ssr_stages[2])
            (tmp / "filter_down.dxbc").write_bytes(ssr_stages[1])
            (tmp / "filter_copy.dxbc").write_bytes(filter_copy)
            (tmp / "filter_blur_h.dxbc").write_bytes(blur_stages[147])
            (tmp / "filter_blur_v.dxbc").write_bytes(blur_stages[447])
            (tmp / "half_depth_water.dxbc").write_bytes(water_depth_stages[1])
            (tmp / "water_merge.dxbc").write_bytes(water_stages[4])
            (tmp / "eu_shadow_proxy.ini").write_text(
                f"[ShadowProxy]\nEnabled=1\nSSRv34={enabled}\nSSRSurfaces={surfaces}\nSSRWaterRec={water}\nLogLevel=2\n",
                encoding="ascii")
            print(f"--- Running WARP test: SSR v3.5 (SSRv34={enabled}, SSRSurfaces={surfaces}, SSRWaterRec={water}) ---")
            run_cmd([str(tmp / "test_proxy.exe"), "--check-ssr-v34", str(tmp), str(parts)],
                    env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, cwd=tmp)
            log = (tmp / "eu_shadow_proxy.log").read_text(encoding="ascii")
            if f"SSRv34={enabled}, SSRSurfaces={surfaces}, SSRWaterRec={water}," not in log:
                raise RuntimeError("Proxy did not log the SSRv34 setting")
            if ("SSR v3.5 water recovery running" in log) != bool(enabled and water):
                raise RuntimeError(f"SSR v3.5 water recovery {'did not run' if water else 'ran while off'}\n{log}")
            if parts:
                for line in (
                    "SSR v3.5 ready",
                    "SSR v3.5 targets 320x180",
                    "SSR v3.5 targets 321x181",
                ):
                    if line not in log:
                        raise RuntimeError(f"SSR v3.5 log lacks: {line}\n{log}")
                # Frame 2 and 4 follow a frame of the same size; 1, 3 (resize), 5 (idle frame) and 6 (resize) do not.
                history = re.findall(r"SSR v3\.5 history: (\w+)", log)
                if history != ["off", "on", "off", "on", "off"]:
                    raise RuntimeError(f"SSR v3.5 history is wrong across frames: {history}\n{log}")
                if "SSR v3.5 off" in log or "SSR v3.5 skipped" in log:
                    raise RuntimeError(f"SSR v3.5 fell back to stock SSR in test:\n{log}")
            else:
                if "SSR v3.5 ready" in log:
                    raise RuntimeError(f"SSR v3.5 initialized when disabled:\n{log}")


def run_water_surface_test(out_dll: Path, out_test: Path, client: Path) -> None:
    """The hash table matches the client's shaders one to one, and each of them is replaced only when switched on."""
    from shadows.effect import extract_stages  # noqa: PLC0415

    def fnv(code: bytes) -> int:
        value = 0xcbf29ce484222325
        for byte in code:
            value = (value ^ byte) * 0x100000001b3 & (1 << 64) - 1
        return value

    stock: dict[int, bytes] = {}
    with ZipFile(client / "res" / "packages" / "shaders.pkg") as pkg:
        for name in ("water_clipmap_instanced", "water_flat"):
            with ZipFile(BytesIO(pkg.read(f"shaders/water/{name}.10.dx11.fxo"))) as fxo:
                for code in extract_stages(fxo.read("effect")):
                    if re.search(rb"SH(?:EX|DR).{6}\0\0", code, re.S):  # program type 0: pixel shader
                        stock[fnv(code)] = code
    known = {row[0] for row in water_variants()}
    if known != set(stock):
        raise RuntimeError(f"water_surface_variants.h differs from the client: {len(known - set(stock))} unknown there, "
                           f"{len(set(stock) - known)} missing here")
    for ssr, surfaces, recovery, water in ((1, 1, 1, 1), (1, 0, 1, 1), (1, 1, 0, 1), (1, 0, 0, 1), (1, 1, 1, 0), (0, 1, 1, 1)):
        with TemporaryDirectory(prefix="eu_shadow_proxy_water_") as tmp_dir:
            tmp = Path(tmp_dir)
            shutil.copy2(out_dll, tmp / "d3d11.dll")
            shutil.copy2(out_test, tmp / "test_proxy.exe")
            for i, code in enumerate(stock.values()):
                (tmp / f"water_{i}.dxbc").write_bytes(code)
            (tmp / "eu_shadow_proxy.ini").write_text(
                f"[ShadowProxy]\nEnabled=1\nSSRv34={ssr}\nSSRSurfaces={surfaces}\nSSRWaterRec={recovery}\n"
                f"WaterSurfaceShader={water}\nLogLevel=2\n", encoding="ascii")
            print(f"--- Running WARP test: water surface (SSRv34={ssr}, SSRSurfaces={surfaces}, SSRWaterRec={recovery}, "
                  f"WaterSurfaceShader={water}) ---")
            run_cmd([str(tmp / "test_proxy.exe"), "--check-water-surface", str(tmp), str(len(stock))],
                    env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, cwd=tmp)
            log = (tmp / "eu_shadow_proxy.log").read_text(encoding="ascii")
            replaced = set(re.findall(r"Water surface ([0-9a-f]{16}) replaced", log))
            if replaced != ({f"{h:016x}" for h in stock} if ssr and water else set()):
                raise RuntimeError(f"{len(replaced)} of {len(stock)} water surface shaders replaced\n{log}")


# The passes of empty_pass.cpp and grading_copy.cpp, in the order test_proxy.cpp numbers them: (effect, stage, hash).
EMPTY_PASSES = (
    ("auxiliary/bilateral_blur", 147, "20c989c799d41519"), ("auxiliary/bilateral_blur", 447, "f1c71748126e6438"),
    ("environment/lens_flare", 11, "53dd2d4fb8df4aae"), ("environment/lens_flare", 4, "b21b7159026740d2"),
    ("anti_aliasing/taa", 5, "3b24bef5048689de"), ("environment/lens_flare", 12, "c9a3cf50008e04cf"),
    ("gameface/convert_to_straight_alpha", 1, "1d1a61fea5675f7d"), ("edgeDetect/transfer", 11, "47783ffc4c75d6b7"),
    ("speedtree/semitransparent", 1, "8205841150ff8fc0"), ("edgeDetect/transfer", 21, "b5308a060ce08689"),
    ("gameface/blend_mode", 4, "e4594b50d39de5ea"), ("hdr/combined_hdr_resolve", 408, "160a45484c8909e1"),
    ("hdr/combined_hdr_resolve", 416, "443d6f6ac4c580bb"), ("post_processing/wg_color_grading", 10, "a08e2541a2268f79"),
)
# The same for the interface's drawing library, whose shaders are in the EXE: hash and size.
LIBRARY_PIXEL_SHADERS = (("0b76f7756638539a", 716), ("610a94e012178dbc", 548))
LIBRARY_VERTEX_SHADERS = (("c099676cfa1c58f1", 1040), ("c5c99b363d564296", 940))
EMPTY_PASS_SEEDS = 12


def run_empty_pass_test(out_dll: Path, out_test: Path, client: Path) -> None:
    """Random runs of the game's passes must leave the same bytes with and without LosslessGpuOpt."""
    from shadows.effect import extract_stages  # noqa: PLC0415
    from shadows.trace_analyze import dxbc_blobs, fnv1a64  # noqa: PLC0415

    shaders = []
    with ZipFile(client / "res" / "packages" / "shaders.pkg") as pkg:
        for effect, stage, _ in EMPTY_PASSES:
            with ZipFile(BytesIO(pkg.read(f"shaders/{effect}.10.dx11.fxo"))) as fxo:
                shaders.append(extract_stages(fxo.read("effect"))[stage])
    library = LIBRARY_PIXEL_SHADERS + LIBRARY_VERTEX_SHADERS
    sizes = {size for _, size in library}
    found = {f"{fnv1a64(blob):016x}": blob
             for blob in dxbc_blobs((client / "win64" / "WorldOfTanks.exe").read_bytes()) if len(blob) in sizes}
    shaders += [found[h] for h, _ in LIBRARY_PIXEL_SHADERS]
    path = PROXY_DIR / "test_empty_pass.hlsl"
    shaders.append(compile_hlsl(path.read_bytes(), "ps_color", "ps_5_0", path))
    shaders.append(compile_hlsl(path.read_bytes(), "vs_main", "vs_5_0", path))
    shaders += [found[h] for h, _ in LIBRARY_VERTEX_SHADERS]

    def run(job: tuple[int, int]) -> tuple[list[str], set[str]]:
        seed, enabled = job
        with TemporaryDirectory(prefix="eu_shadow_proxy_empty_") as tmp_dir:
            tmp = Path(tmp_dir)
            shutil.copy2(out_dll, tmp / "d3d11.dll")
            shutil.copy2(out_test, tmp / "test_proxy.exe")
            for index, code in enumerate(shaders):
                (tmp / f"pass_{index:02d}.dxbc").write_bytes(code)
            (tmp / "eu_shadow_proxy.ini").write_text(
                f"[ShadowProxy]\nEnabled=1\nLosslessGpuOpt={enabled}\nSniperShadowFocus=0\nLogLevel=2\n"
                f"FastTAA={seed % 4 // 3}\nSSRv34={seed % 4 // 3}\n", encoding="ascii")
            run_cmd([str(tmp / "test_proxy.exe"), "--check-empty-passes", str(tmp), str(seed), *vendor_option("nvidia")],
                    env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, cwd=tmp)
            log = (tmp / "eu_shadow_proxy.log").read_text(encoding="ascii")
            return (tmp / "result.txt").read_text(encoding="ascii").splitlines(), set(
                re.findall(r"(\w{16}|Grading copy|Used tiles): (?:first skip|on)", log))

    print("--- Running WARP test: empty passes ---")
    seeds = range(1, EMPTY_PASS_SEEDS + 1)
    with ThreadPoolExecutor(max_workers=4) as pool:
        stock_runs = pool.map(run, [(seed, 0) for seed in seeds])
        our_runs = pool.map(run, [(seed, 1) for seed in seeds])
        runs = list(zip(seeds, stock_runs, our_runs, strict=True))
    skipped: set[str] = set()
    for seed, (stock_lines, stock_skips), (our_lines, our_skips) in runs:
        if stock_skips:
            raise RuntimeError("Empty passes were skipped with LosslessGpuOpt=0")
        skipped |= our_skips
        for stock, ours in zip(stock_lines, our_lines, strict=True):
            if stock != ours:
                bad = [i - 1 for i, (a, b) in enumerate(zip(stock.split(), ours.split(), strict=True)) if a != b]
                raise RuntimeError(f"Empty passes changed the picture: seed {seed}, frame {stock.split()[0]}, textures {bad}")
    # The bright parts are never skipped, only counted; the last four are always drawn.
    drawn = {"c9a3cf50008e04cf", "47783ffc4c75d6b7", "160a45484c8909e1", "443d6f6ac4c580bb", "a08e2541a2268f79"}
    missing = {h for _, _, h in EMPTY_PASSES} - drawn | {"Grading copy", "Used tiles"} | {h for h, _ in LIBRARY_PIXEL_SHADERS}
    missing -= skipped
    if missing:
        raise RuntimeError(f"The empty pass test never skipped {sorted(missing)}")


# Game effect, pixel shader, test vertex shader. Same order as in CheckFastSurfaces.
FAST_SURFACES = (
    ("terrain/terrain2_5_adaptive_mesh", 6, "vs_ground"),
    ("std_effects/PBS_tiled_atlas_global", 2, "vs_wall"),
    ("speedtree/wg_spt_leaves", 5, "vs_leaves"),
    ("speedtree/wg_spt_facingleaves", 5, "vs_leaves"),
    # Only NVIDIA cards replace these.
    ("speedtree/wg_spt_leaves", 23, "vs_leaf_colours"),
    ("speedtree/wg_spt_facingleaves", 14, "vs_leaf_colours"),
    ("gpu_particles/resolve_oit", 4, "vs_smoke"),
)
FAST_SURFACES_MAIN = 4


def draw_fast_surfaces(out_dll: Path, out_test: Path, client: Path, enabled: int, brand: str = "") -> tuple[bytes, str]:
    """The test pictures and the log, with the game's surface and smoke shaders or with ours."""
    from shadows.effect import extract_stages  # noqa: PLC0415

    shaders = []
    with ZipFile(client / "res" / "packages" / "shaders.pkg") as pkg:
        for effect, stage, _ in FAST_SURFACES:
            with ZipFile(BytesIO(pkg.read(f"shaders/{effect}.10.dx11.fxo"))) as fxo:
                shaders.append(extract_stages(fxo.read("effect"))[stage])
    path = PROXY_DIR / "test_fast_surfaces.hlsl"
    shaders += [compile_hlsl(path.read_bytes(), entry, "vs_5_0", path) for _, _, entry in FAST_SURFACES]
    with TemporaryDirectory(prefix="eu_shadow_proxy_surfaces_") as tmp_dir:
        tmp = Path(tmp_dir)
        shutil.copy2(out_dll, tmp / "d3d11.dll")
        shutil.copy2(out_test, tmp / "test_proxy.exe")
        for index, code in enumerate(shaders):
            (tmp / f"surface_{index}.dxbc").write_bytes(code)
        (tmp / "eu_shadow_proxy.ini").write_text(
            f"[ShadowProxy]\nEnabled=1\nLosslessGpuOpt={enabled}\nSniperShadowFocus=0\nLogLevel=2\n", encoding="ascii")
        run_cmd([str(tmp / "test_proxy.exe"), "--check-fast-surfaces", str(tmp), *vendor_option(brand)],
                env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, cwd=tmp)
        log = (tmp / "eu_shadow_proxy.log").read_text(encoding="ascii")
        replaced = log.count("shader in use")
        if replaced != (len(FAST_SURFACES) if brand == "nvidia" else FAST_SURFACES_MAIN) * enabled:
            raise RuntimeError(f"LosslessGpuOpt={enabled} replaced {replaced} surface shaders")
        return (tmp / "result.bin").read_bytes(), log


def run_fast_surfaces_test(out_dll: Path, out_test: Path, client: Path) -> None:
    """The replaced ground, wall, tree and smoke shaders must draw exactly what the game's draw."""
    print("--- Running picture test: fast ground, wall, tree and smoke shaders ---")
    stock, ours = (draw_fast_surfaces(out_dll, out_test, client, enabled, "nvidia")[0] for enabled in (0, 1))
    image, found = 48 * 48 * 4, {}
    for start in range(0, len(stock), image):
        a, b = stock[start:start + image], ours[start:start + image]
        if a != b:
            draw, target = divmod(start // image, 5)
            effect, stage, _ = FAST_SURFACES[draw % 4 if draw < 400 else 4 + draw % 3]
            pixels = sum(a[i:i + 4] != b[i:i + 4] for i in range(0, image, 4))
            worst = max(abs(x - y) for x, y in zip(a, b, strict=True))
            count, most = found.get((effect, stage, target), (0, 0))
            found[effect, stage, target] = count + pixels, max(most, worst)
    if found:
        raise RuntimeError("Fast surfaces differ from the game's: " + "; ".join(
            f"{effect} #{stage}, target {target}: {count} pixels, by up to {most}" for (effect, stage, target), (count, most) in found.items()))


def patch_test_inputs(code: bytes) -> tuple[str, bytes]:
    """HLSL of a vertex shader that fills a pixel shader's inputs, and the kind of texture at each of its 48 slots:
    0 none, 1 plain, 2 with layers, 3 whole numbers."""
    chunks = {code[at:at + 4]: at + 8 for at in struct.unpack_from(f"<{struct.unpack_from('<I', code, 28)[0]}I", code, 32)}
    at, outputs, body = chunks[b"ISGN"], [], []
    for i in range(struct.unpack_from("<I", code, at)[0]):
        name, index, system, _, register = struct.unpack_from("<5I", code, at + 8 + 24 * i)
        text = code[at + name:code.index(b"\0", at + name)].decode()
        if system == 0:
            size = code[at + 8 + 24 * i + 20].bit_count()
            outputs.append(f"out float{size} o{i} : {text}{index}")
            body.append(f"o{i} = (float{size})corners[{3 * register} + id];")
    at = chunks.get(b"SHEX") or chunks[b"SHDR"]
    words, kinds, i = struct.unpack_from(f"<{struct.unpack_from('<I', code, at + 4)[0]}I", code, at), bytearray(48), 2
    while i < len(words):
        if words[i] & 0x7ff == 88:  # dcl_resource
            layered, whole = words[i] >> 11 & 31 == 8, words[i + 3] & 15 == 4
            kinds[words[i + 2]] = 3 if whole else 2 if layered else 1
        i += words[i + 1] if words[i] & 0x7ff == 53 else words[i] >> 24 & 127  # 53: a table, with its length in the next word
    return ("cbuffer C : register(b0) { float4 corners[48]; }\nvoid main(uint id : SV_VertexID, out float4 position : SV_Position, " + ", ".join(outputs)
            + ") {\n" + "\n".join(body)
            + "\nposition = float4(id == 1 ? 3 : -1, id == 2 ? -3 : 1, 0.5, 1);\n}\n"), bytes(kinds)


def run_patches_test(out_dll: Path, out_test: Path, client: Path) -> None:
    """Every patched shader of the game must write the same bits as the game's. Runs as an NVIDIA card: only those use them."""
    from shadows.effect import extract_stages  # noqa: PLC0415

    print("--- Running patched shaders test ---")
    source = (PROXY_DIR / "shader_patches.h").read_text(encoding="utf-8")
    patches = [p for p in re.findall(r"^// (\S+) #(\d+): ", source, re.M) if p[0] != "std_effects/resolve_lighting"]  # has its own test
    with TemporaryDirectory(prefix="eu_shadow_proxy_patches_") as tmp_dir, ZipFile(client / "res" / "packages" / "shaders.pkg") as pkg:
        tmp = Path(tmp_dir)
        shutil.copy2(out_dll, tmp / "d3d11.dll")
        shutil.copy2(out_test, tmp / "test_proxy.exe")
        for i, (effect, stage) in enumerate(patches):
            with ZipFile(BytesIO(pkg.read(f"shaders/{effect}.10.dx11.fxo"))) as fxo:
                code = extract_stages(fxo.read("effect"))[int(stage)]
            hlsl, kinds = patch_test_inputs(code)
            (tmp / f"ps_{i}.bin").write_bytes(code)
            (tmp / f"vs_{i}.bin").write_bytes(compile_hlsl(hlsl.encode(), "main", "vs_5_0", tmp / f"vs_{i}.hlsl"))
            (tmp / f"kinds_{i}.bin").write_bytes(kinds)
        pictures = []
        for enabled in (0, 1):
            (tmp / "eu_shadow_proxy.ini").write_text(
                f"[ShadowProxy]\nEnabled=1\nLosslessGpuOpt={enabled}\nSniperShadowFocus=0\nLogLevel=2\n", encoding="ascii")
            run_cmd([str(tmp / "test_proxy.exe"), "--check-patches", str(tmp), str(len(patches)), *vendor_option("nvidia")],
                    env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, cwd=tmp)
            pictures.append((tmp / "result.bin").read_bytes())
            used = (tmp / "eu_shadow_proxy.log").read_text(encoding="ascii").count("shader in use")
            if used != len(patches) * enabled:
                raise RuntimeError(f"LosslessGpuOpt={enabled}, but {used} of {len(patches)} shaders were patched")
    stock, ours = pictures
    size, errors = len(stock) // len(patches), []
    for i, (effect, stage) in enumerate(patches):
        a, b = stock[i * size:(i + 1) * size], ours[i * size:(i + 1) * size]
        if len({a[at:at + 8] for at in range(0, size, 8 * 97)}) < 500:
            errors.append(f"{effect} #{stage} drew almost nothing")
        if wrong := sum(a[at:at + 8] != b[at:at + 8] for at in range(0, size, 8)) if a != b else 0:
            errors.append(f"{effect} #{stage} differs in {wrong} of {size // 8} pixels")
    if errors:
        raise RuntimeError("Patched shaders: " + "; ".join(errors))
    print(f"[PASS] {len(patches)} patched shaders write the same bits as the game's")


def run_tank_shadow_test(out_dll: Path, out_test: Path, client: Path) -> None:
    """NVIDIA cards draw the vehicle shadows with merged maths: the picture must stay the mod package's."""
    from shadows.asm_kernel import patch_dynamic_dxbc  # noqa: PLC0415
    from shadows.effect import extract_stages  # noqa: PLC0415

    print("--- Running tank shadow test ---")
    with ZipFile(client / "res" / "packages" / "shaders.pkg") as pkg, ZipFile(BytesIO(pkg.read("shaders/shadow/dynamic_shadows.10.dx11.fxo"))) as fxo:
        code = patch_dynamic_dxbc(extract_stages(fxo.read("effect"))[TANK_SHADOW_STAGE], TANK_SHADOW_STAGE)
    path, pictures = PROXY_DIR / "test_scenery_shadow.hlsl", []
    for enabled in (0, 1):
        with TemporaryDirectory(prefix="eu_shadow_proxy_tanks_") as tmp_dir:
            tmp = Path(tmp_dir)
            shutil.copy2(out_dll, tmp / "d3d11.dll")
            shutil.copy2(out_test, tmp / "test_proxy.exe")
            (tmp / "ps.dxbc").write_bytes(code)
            (tmp / "vs.dxbc").write_bytes(compile_hlsl(path.read_bytes(), "vs_main", "vs_5_0", path))
            (tmp / "eu_shadow_proxy.ini").write_text(
                f"[ShadowProxy]\nEnabled=1\nLosslessGpuOpt={enabled}\nSniperShadowFocus=0\nLogLevel=2\n", encoding="ascii")
            run_cmd([str(tmp / "test_proxy.exe"), "--check-tank-shadow", str(tmp), *vendor_option("nvidia")],
                    env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, cwd=tmp)
            if (tmp / "eu_shadow_proxy.log").read_text(encoding="ascii").count("Fast tank shadow shader in use") != enabled:
                raise RuntimeError(f"LosslessGpuOpt={enabled}, but the tank shadow shader does not follow it: is its hash in fast_surfaces.cpp still right?")
            pictures.append((tmp / "result.bin").read_bytes())
    stock, ours = pictures
    counts = [stock.count(value) for value in (0, 255, 128)]  # lit, dark, and left out
    if min(counts) < len(stock) // 50 or sum(counts) > len(stock) * 0.97:
        raise RuntimeError(f"The tank shadow test needs light, shadow, edges and pixels outside: {counts} of {len(stock)}")
    print(f"Lit, dark, outside: {counts} of {len(stock)}")
    if wrong := sum(a != b for a, b in zip(stock, ours, strict=True)):
        raise RuntimeError(f"Tank shadows differ in {wrong} of {len(stock)} pixels")
    print("[PASS] tank shadows: the merged maths draw the same picture")


def run_tank_probe_test(out_dll: Path, out_test: Path, client: Path) -> None:
    """The compute probes (NVIDIA and AMD) must give the same grid as the drawn one."""
    print("--- Running tank probe test ---")
    rows = {row[0]: row for row in SHADERS["tank_probe"]}
    for cs_sym in ("kTankProbeCs", "kTankProbeAmdCs"):
        with TemporaryDirectory(prefix="eu_shadow_proxy_probe_") as tmp_dir:
            tmp = Path(tmp_dir)
            shutil.copy2(out_dll, tmp / "d3d11.dll")
            shutil.copy2(out_test, tmp / "test_proxy.exe")
            for sym, name in (("kTankProbeVs", "vs"), ("kTankProbeSumPs", "sum"), ("kTankProbePs", "grid"), (cs_sym, "cs")):
                _, filename, entry, profile, defines = rows[sym]
                path = SHADER_DIR / "main" / filename
                prefix = "".join(f"#define {d}\n" for d in defines).encode("ascii")
                (tmp / f"{name}.dxbc").write_bytes(compile_hlsl(prefix + path.read_bytes(), entry, profile, path))
            run_cmd([str(tmp / "test_proxy.exe"), "--check-tank-probe", str(tmp)],
                    env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, cwd=tmp)
    print("[PASS] tank probe: the compute versions give the drawn version's grid")


def run_probe_warmup_test(out_dll: Path, out_test: Path, client: Path) -> None:
    """The tank probe's shaders and textures must be made before the first zoom, not in the middle of a battle."""
    from shadows.effect import extract_stages  # noqa: PLC0415

    with ZipFile(client / "res" / "packages" / "shaders.pkg") as pkg, \
         ZipFile(BytesIO(pkg.read("shaders/auxiliary/hierarchical_z.10.dx11.fxo"))) as fxo:
        pyramid = extract_stages(fxo.read("effect"))[8]
    for focus in (1, 0):
        with TemporaryDirectory(prefix="eu_shadow_proxy_warmup_") as tmp_dir:
            tmp = Path(tmp_dir)
            shutil.copy2(out_dll, tmp / "d3d11.dll")
            shutil.copy2(out_test, tmp / "test_proxy.exe")
            (tmp / "pyramid.dxbc").write_bytes(pyramid)
            (tmp / "eu_shadow_proxy.ini").write_text(
                f"[ShadowProxy]\nEnabled=1\nSniperShadowFocus={focus}\nLogLevel=2\n", encoding="ascii")
            run_cmd([str(tmp / "test_proxy.exe"), "--check-probe-warmup", str(tmp / "pyramid.dxbc")],
                    env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, cwd=tmp)
            log = (tmp / "eu_shadow_proxy.log").read_text(encoding="ascii")
            if ("Depth pyramid PS registered" in log) != bool(focus):
                raise RuntimeError("Proxy did not recognise the depth pyramid shader, or looked for it while off")
            if ("Sniper focus: tank probe ready" in log) != bool(focus):
                raise RuntimeError("The tank probe was not ready before the first zoom, or was made while off")
    print("[PASS] tank probe: ready before the first zoom")


def is_vertex_shader(code: bytes) -> bool:
    """From the version word that opens a DXBC file's program."""
    start = max(code.find(b"SHDR"), code.find(b"SHEX"))
    return start >= 0 and int.from_bytes(code[start + 10:start + 12], "little") == 1


def run_water_skip_test(out_dll: Path, out_test: Path, client: Path) -> None:
    """The water's preparation may be left out only while no water is on screen, and the distances after the water must be
    the same as without our shortcut. Runs as an NVIDIA card: only those use it."""
    from shadows.effect import extract_stages  # noqa: PLC0415
    from shadows.trace_analyze import fnv1a64  # noqa: PLC0415

    print("--- Running hidden water test ---")
    path = PROXY_DIR / "test_empty_pass.hlsl"
    with ZipFile(client / "res" / "packages" / "shaders.pkg") as pkg:
        stages = {}
        for effect in ("make_stencil", "copy_back_buffer"):
            with ZipFile(BytesIO(pkg.read(f"shaders/water/{effect}.10.dx11.fxo"))) as fxo:
                stages[effect] = extract_stages(fxo.read("effect"))
        with ZipFile(BytesIO(pkg.read("shaders/water/colored_flat.10.dx11.fxo"))) as fxo:
            flat = extract_stages(fxo.read("effect"))[0]
        known = (PROXY_DIR / "water_skip.cpp").read_text(encoding="utf-8")
        for effect in ("colored_clipmap", "colored_flat", "water_clipmap_instanced", "water_flat"):
            with ZipFile(BytesIO(pkg.read(f"shaders/water/{effect}.10.dx11.fxo"))) as fxo:
                for stage in extract_stages(fxo.read("effect")):
                    if is_vertex_shader(stage) and f"0x{fnv1a64(stage):016x}ull" not in known:
                        raise RuntimeError(f"water_skip.cpp does not know a vertex shader of water/{effect}")
        with ZipFile(BytesIO(pkg.read("shaders/auxiliary/hierarchical_z.10.dx11.fxo"))) as fxo:
            pyramid = extract_stages(fxo.read("effect"))
    codes = {"stencil_vs": stages["make_stencil"][0], "stencil_ps": stages["make_stencil"][1],
             "copy_vs": compile_hlsl(path.read_bytes(), "vs_main", "vs_5_0", path), "copy_ps": stages["copy_back_buffer"][1],
             "flat_vs": flat, "full_ps": pyramid[7], "half_ps": pyramid[8]}
    distances = []
    with TemporaryDirectory(prefix="eu_shadow_proxy_water_") as tmp_dir:
        tmp = Path(tmp_dir)
        shutil.copy2(out_dll, tmp / "d3d11.dll")
        shutil.copy2(out_test, tmp / "test_proxy.exe")
        for name, code in codes.items():
            (tmp / f"{name}.dxbc").write_bytes(code)
        for enabled in (1, 0):
            (tmp / "eu_shadow_proxy.ini").write_text(
                f"[ShadowProxy]\nEnabled=1\nLosslessGpuOpt={enabled}\nSniperShadowFocus=0\nLogLevel=2\n", encoding="ascii")
            run_cmd([str(tmp / "test_proxy.exe"), "--check-water-skip", str(tmp), *vendor_option("nvidia"), *([] if enabled else ["--water-stock"])],
                    env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, cwd=tmp)
            distances.append((tmp / "distances.bin").read_bytes())
            if enabled and "redone only where water is" not in (tmp / "eu_shadow_proxy.log").read_text(encoding="ascii"):
                raise RuntimeError("The distances after the water were never shortened")
    wrong = sum(distances[0][i:i + 8] != distances[1][i:i + 8] for i in range(0, len(distances[1]), 8))
    if wrong or len(distances[0]) != len(distances[1]):
        raise RuntimeError(f"The distances after the water differ in {wrong} of {len(distances[1]) // 8} scenes")
    print("[PASS] hidden water: its preparation is left out only while no water is on screen")


def run_sky_light_test(out_dll: Path, out_test: Path, client: Path) -> None:
    """The lighting pass must give the same picture with the sky's light in layers. Runs as an NVIDIA card: only those use it."""
    print("--- Running sky light test ---")
    from shadows.effect import extract_stages  # noqa: PLC0415

    path = PROXY_DIR / "test_empty_pass.hlsl"
    with ZipFile(client / "res" / "packages" / "shaders.pkg") as pkg:
        with ZipFile(BytesIO(pkg.read("shaders/std_effects/resolve_lighting.10.dx11.fxo"))) as fxo:
            game = extract_stages(fxo.read("effect"))[131]
    with TemporaryDirectory(prefix="eu_shadow_proxy_sky_") as tmp_dir:
        tmp = Path(tmp_dir)
        shutil.copy2(out_dll, tmp / "d3d11.dll")
        shutil.copy2(out_test, tmp / "test_proxy.exe")
        (tmp / "vs.dxbc").write_bytes(compile_hlsl(path.read_bytes(), "vs_main", "vs_5_0", path))
        (tmp / "ps.dxbc").write_bytes(game)
        pictures = []
        for enabled in (0, 1):
            (tmp / "eu_shadow_proxy.ini").write_text(
                f"[ShadowProxy]\nEnabled=1\nLosslessGpuOpt={enabled}\nSniperShadowFocus=0\nLogLevel=2\n", encoding="ascii")
            run_cmd([str(tmp / "test_proxy.exe"), "--check-sky-light", str(tmp), *vendor_option("nvidia")],
                    env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, cwd=tmp)
            pictures.append((tmp / "result.bin").read_bytes())
            used = "Sky light layers: on" in (tmp / "eu_shadow_proxy.log").read_text(encoding="ascii")
            if used != bool(enabled):
                raise RuntimeError(f"LosslessGpuOpt={enabled}, but the sky's light was {'' if used else 'not '}read from layers")
    stock, ours = pictures
    values = {stock[i:i + 16] for i in range(0, len(stock), 16 * 97)}
    if len(values) < 1000:
        raise RuntimeError("The sky light test drew almost nothing")
    wrong = sum(stock[i:i + 16] != ours[i:i + 16] for i in range(0, len(stock), 16))
    if wrong or len(stock) != len(ours):
        raise RuntimeError(f"The lighting differs with the sky's light in layers: {wrong} of {len(stock) // 16} pixels")
    print("[PASS] sky light: the same picture from layers as from the volume")


def run_shading_upscale_test(out_dll: Path, out_test: Path, client: Path) -> None:
    """The half-size shading must come out the same with gathers. Runs as an NVIDIA card: only those use them."""
    from shadows.effect import extract_stages  # noqa: PLC0415

    print("--- Running shading upscale test ---")
    vertex = b"""void main(uint id : SV_VertexID, out float4 position : SV_Position, out float3 unused : TEXCOORD0, out float2 uv : TEXCOORD1) {
        uv = float2(id == 1 ? 2 : 0, id == 2 ? 2 : 0); unused = 0; position = float4(uv * float2(2, -2) + float2(-1, 1), 0, 1); }"""
    with ZipFile(client / "res" / "packages" / "shaders.pkg") as pkg:
        with ZipFile(BytesIO(pkg.read("shaders/auxiliary/bilateral_upsample.10.dx11.fxo"))) as fxo:
            game = extract_stages(fxo.read("effect"))[27]
    with TemporaryDirectory(prefix="eu_shadow_proxy_upscale_") as tmp_dir:
        tmp = Path(tmp_dir)
        shutil.copy2(out_dll, tmp / "d3d11.dll")
        shutil.copy2(out_test, tmp / "test_proxy.exe")
        (tmp / "vs.dxbc").write_bytes(compile_hlsl(vertex, "main", "vs_5_0", tmp / "vs.hlsl"))
        (tmp / "ps.dxbc").write_bytes(game)
        pictures = []
        for enabled in (0, 1):
            (tmp / "eu_shadow_proxy.ini").write_text(
                f"[ShadowProxy]\nEnabled=1\nLosslessGpuOpt={enabled}\nSniperShadowFocus=0\nLogLevel=2\n", encoding="ascii")
            run_cmd([str(tmp / "test_proxy.exe"), "--check-shading-upscale", str(tmp), *vendor_option("nvidia")],
                    env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, cwd=tmp)
            pictures.append((tmp / "result.bin").read_bytes())
            used = "Shading upscale by gathers: on" in (tmp / "eu_shadow_proxy.log").read_text(encoding="ascii")
            if used != bool(enabled):
                raise RuntimeError(f"LosslessGpuOpt={enabled}, but the shading was {'' if used else 'not '}brought to full size by gathers")
    stock, ours = pictures
    if len({stock[i:i + 4] for i in range(0, len(stock), 4 * 97)}) < 1000:
        raise RuntimeError("The shading upscale test drew almost nothing")
    if wrong := sum(stock[i:i + 4] != ours[i:i + 4] for i in range(0, len(stock), 4)):
        raise RuntimeError(f"The shading differs with gathers: {wrong} of {len(stock) // 4} pixels")
    print("[PASS] shading upscale: the same picture from gathers as from single reads")


def run_copies_test(out_dll: Path, out_test: Path, client: Path) -> None:
    """Copies that repeat or that nothing reads may be left out, but every reader must get the right bytes."""
    from shadows.effect import extract_stages  # noqa: PLC0415

    print("--- Running left out copies test ---")
    path = PROXY_DIR / "test_empty_pass.hlsl"
    with ZipFile(client / "res" / "packages" / "shaders.pkg") as pkg:
        with ZipFile(BytesIO(pkg.read("shaders/gameface/set_alpha.10.dx11.fxo"))) as fxo:
            copy_ps = extract_stages(fxo.read("effect"))[1]
    with TemporaryDirectory(prefix="eu_shadow_proxy_copies_") as tmp_dir:
        tmp = Path(tmp_dir)
        shutil.copy2(out_dll, tmp / "d3d11.dll")
        shutil.copy2(out_test, tmp / "test_proxy.exe")
        (tmp / "copy_vs.dxbc").write_bytes(compile_hlsl(path.read_bytes(), "vs_main", "vs_5_0", path))
        (tmp / "copy_ps.dxbc").write_bytes(copy_ps)
        (tmp / "eu_shadow_proxy.ini").write_text(
            "[ShadowProxy]\nEnabled=1\nLosslessGpuOpt=1\nSniperShadowFocus=0\nLogLevel=2\n", encoding="ascii")
        run_cmd([str(tmp / "test_proxy.exe"), "--check-copies", str(tmp), *vendor_option("nvidia")],
                env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, cwd=tmp)
        if "Repeated upload: first one left out" not in (tmp / "eu_shadow_proxy.log").read_text(encoding="ascii"):
            raise RuntimeError("No repeated upload was left out")
    print("[PASS] left out copies: every reader gets the right bytes")


def run_scenery_shadow_test(out_dll: Path, out_test: Path, client: Path) -> None:
    """The table fits what asm_kernel.py makes of this client, and the shortcut draws what the filter alone draws."""
    from shadows import asm_kernel  # noqa: PLC0415
    from shadows.effect import extract_stages  # noqa: PLC0415
    from shadows.trace_analyze import fnv1a64  # noqa: PLC0415

    print("--- Running scenery shadow test ---")
    with ZipFile(client / "res" / "packages" / "shaders.pkg") as pkg:
        with ZipFile(BytesIO(pkg.read("shaders/shadow/asm.10.dx11.fxo"))) as fxo:
            stock10 = extract_stages(fxo.read("effect"))
        with ZipFile(BytesIO(pkg.read("shaders/shadow/asm.11.dx11.fxo"))) as fxo:
            stock11 = extract_stages(fxo.read("effect"))
    for stage, layout in asm_kernel.ASM_STAGES.items():
        if layout[0] == 0 and asm_kernel.patch_asm_dxbc(stock11[stage], stage) != asm_kernel.patch_asm_dxbc(stock10[stage], stage):
            raise RuntimeError(f"asm.11 stage {stage} no longer matches asm.10 stage {stage}; add a layout row")
    path = PROXY_DIR / "test_scenery_shadow.hlsl"
    variants = scenery_variants()
    checks = [(*((stock10, stage, 0)), layout) for stage, layout in asm_kernel.ASM_STAGES.items()]
    checks += [(*((stock11, stage, 1)), layout) for stage, layout in asm_kernel.ASM_STAGES.items() if layout[0] > 0]
    if len(checks) != len(variants):
        raise RuntimeError(f"scenery_shadow_variants.h: expected {len(checks)} rows, got {len(variants)}")
    with TemporaryDirectory(prefix="eu_shadow_proxy_scenery_") as tmp_dir:
        tmp = Path(tmp_dir)
        for i, (stock, stage, slot_layout, layout) in enumerate(checks):
            code = asm_kernel.patch_asm_dxbc(stock[stage], stage)
            if (fnv1a64(code), *layout, slot_layout) != variants[i]:
                raise RuntimeError(f"scenery_shadow_variants.h: stage {stage} (layout {slot_layout}) is now {fnv1a64(code):#018x}, {layout}")
            if asm_kernel._defines(asm_kernel._chunks(stock[stage])[b"RDEF"], stage) != scenery_defines(*layout, slot_layout):
                raise RuntimeError(f"scenery_defines does not fit stage {stage} (layout {slot_layout}) of this client")
            (tmp / f"filter{i}.dxbc").write_bytes(code)
            (tmp / f"alone{i}.dxbc").write_bytes(strip_dxbc(code))
            for detail in (1, 2):
                for asks, name in enumerate(("plain", "anywhere")):
                    (tmp / f"{name}{i}_{detail}.dxbc").write_bytes(compile_scenery_shadow(*layout, detail, asks, slot_layout))
        (tmp / "vs.dxbc").write_bytes(compile_hlsl(path.read_bytes(), "vs_main", "vs_5_0", path))
        (tmp / "tile_vs.dxbc").write_bytes(compile_hlsl(path.read_bytes(), "vs_tile", "vs_5_0", path))
        (tmp / "tile.dxbc").write_bytes(compile_hlsl(path.read_bytes(), "ps_tile", "ps_5_0", path))
        shutil.copy2(out_dll, tmp / "d3d11.dll")
        shutil.copy2(out_test, tmp / "test_proxy.exe")
        (tmp / "eu_shadow_proxy.ini").write_text(
            "[ShadowProxy]\nEnabled=1\nLosslessGpuOpt=1\nSniperShadowFocus=0\nLogLevel=2\n", encoding="ascii")
        run_cmd([str(tmp / "test_proxy.exe"), "--check-scenery-shadow", str(tmp), *vendor_option("nvidia")],
                env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, cwd=tmp)
        log = (tmp / "eu_shadow_proxy.log").read_text(encoding="ascii")
        # At least once per atlas: it starts, the sun comes out, and the shadows return.
        if any(log.count(f"Scenery shadow shortcut: {word}") < 2 for word in ("on", "left out", "used")):
            raise RuntimeError("The scenery shadow shortcut did not run, or did not follow the light")
        # "used" ends a time without the shortcut, when the game's draws into the atlas must not be repeated.
        repeats = {word: [int(n) for n in re.findall(rf"shortcut: {word}, \d+% dark, (\d+) draws repeated", log)]
                   for word in ("left out", "used")}
        print(f"Atlas draws repeated with the shortcut {repeats['left out']}, without it {repeats['used']}")
        if any(repeats["used"]) or not any(repeats["left out"]):
            raise RuntimeError("Draws into the scenery atlas were repeated for a shortcut that is left out, or never")
        # Also test the AMD filter-only replacement on both atlas details (no highest-depth pass).
        (tmp / "eu_shadow_proxy.log").unlink(missing_ok=True)
        run_cmd([str(tmp / "test_proxy.exe"), "--check-scenery-shadow", str(tmp), *vendor_option("amd")],
                env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, cwd=tmp)
        amd_log = (tmp / "eu_shadow_proxy.log").read_text(encoding="ascii")
        if amd_log.count("Scenery shadow shortcut: on") < 2:
            raise RuntimeError(f"The AMD scenery shadow filter did not run on both atlas sizes:\n{amd_log}")
    print("[PASS] scenery shadows: the shortcut (NVIDIA) and fast filter (AMD) draw what the filter draws")


def run_own_tank_sss_test(out_dll: Path, out_test: Path) -> None:
    for own_tank_sss in (1, 0):
        with TemporaryDirectory(prefix="eu_shadow_proxy_sss_") as tmp_dir:
            tmp = Path(tmp_dir)
            shutil.copy2(out_dll, tmp / "d3d11.dll")
            shutil.copy2(out_test, tmp / "test_proxy.exe")
            (tmp / "eu_shadow_proxy.ini").write_text(
                f"[ShadowProxy]\nEnabled=1\nAtlasScale=2\nUpgradeDepth32=1\nOwnTankSSS={own_tank_sss}\nSniperShadowFocus={1 - own_tank_sss}\nLogLevel=2\n",
                encoding="ascii")
            print(f"--- Running WARP test: own-tank screen-space shadows (OwnTankSSS={own_tank_sss}) ---")
            run_cmd([str(tmp / "test_proxy.exe"), "--check-own-tank-sss", str(own_tank_sss)],
                    env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, cwd=tmp)
            log = (tmp / "eu_shadow_proxy.log").read_text(encoding="ascii")
            if f"SniperShadowFocus={1 - own_tank_sss}" not in log:
                raise RuntimeError("Proxy did not read the sniper focus setting")
            if f"OwnTankSSS={own_tank_sss}" not in log:
                raise RuntimeError("Proxy did not log the OwnTankSSS setting")
            if own_tank_sss and any(f"mode={mode}" not in log for mode in ("fallback", "OBB", "replay")):
                raise RuntimeError("Proxy did not log every own-tank SSS mode")
            if log.count("replay buffers made") != own_tank_sss:
                raise RuntimeError("Own-tank SSS did not keep its replay buffers between frames")


def mud_test_tiles() -> bytes:
    """Made-up ground textures: flat, light grey."""
    block = bytes((128, 128, 0, 0, 0, 0, 0, 0, 0xFF, 0xFF, 0xFF, 0xFF, 0, 0, 0, 0))
    tile = bytes(track_mud_tiles.HEIGHT_SIZE**2) + block * (track_mud_tiles.CHAIN_BYTES // len(block))
    return (struct.pack("<4I", track_mud_tiles.MAGIC, track_mud_tiles.VERSION, len(track_mud_tiles.TILES), track_mud_tiles.TILE_BYTES)
             + struct.pack("<8f", 1, 0, 1, 1, 1, 0, 0, 0) * len(track_mud_tiles.TILES) + tile * len(track_mud_tiles.TILES))


def run_track_mud_test(out_dll: Path, out_test: Path) -> None:
    tiles = mud_test_tiles()

    def run(case: tuple[int, bool, int, int], shadow: int = 1) -> None:
        on, textures, level, expected = case
        with TemporaryDirectory(prefix="eu_shadow_proxy_mud_") as tmp_dir:
            tmp = Path(tmp_dir)
            shutil.copy2(out_dll, tmp / "d3d11.dll")
            shutil.copy2(out_test, tmp / "test_proxy.exe")
            if textures:
                (tmp / "eu_shadow_track_mud.bin").write_bytes(tiles)
            (tmp / "eu_shadow_proxy.ini").write_text(f"[ShadowProxy]\nEnabled=1\nTrackMud={on}\nConstantShadow={shadow}\nLogLevel={level}\n", encoding="ascii")
            run_cmd([str(tmp / "test_proxy.exe"), "--check-track-mud", str(expected)],
                    env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, cwd=tmp)
            log_path = tmp / "eu_shadow_proxy.log"
            if not level:
                if log_path.exists() != bool(on) or (on and "[L1]" in log_path.read_text(encoding="ascii")):
                    raise RuntimeError("Without diagnostic logs only track mud's status may be logged, and only while it is on")
                return
            log = log_path.read_text(encoding="ascii")
            # Made with the pass (login screen), not at the first tank drawn in battle.
            first_report = log.replace("Track mud status: started", "", 1).partition("Track mud status:")[0]
            if on and "Track mud: pipeline ready" not in first_report:
                raise RuntimeError("Track mud's shaders were not made ahead of the first tank")
            if expected == 3:
                return
            if f"TrackMud={on}" not in log:
                raise RuntimeError("Proxy did not log the TrackMud setting")
            if any((f"Track mud: {kind} vertex shader found" in log) != bool(on) for kind in ("track", "wheel")):
                raise RuntimeError("Proxy did not recognise the track and wheel shaders, or looked for them while off")
            if ("ground textures missing" in log) == textures:
                raise RuntimeError(f"Wrong ground texture message in the proxy log:\n{log}")
            check_constant_numbers(log, shadow, read=bool(on))

    print("--- Running WARP test: 3D track mud (on, off, no ground textures, no shaders, no diagnostic logs) ---")
    with ThreadPoolExecutor(3) as pool:
        without = pool.submit(run, (1, True, 2, 1), shadow=0)
        list(pool.map(run, ((1, True, 2, 1), (0, True, 2, 0), (1, False, 2, 2), (1, True, 2, 3), (1, True, 0, 1), (0, True, 0, 0))))
        without.result()


def check_constant_numbers(log: str, shadow: int, read: bool) -> None:
    """With ConstantShadow on, only what the mod reads (read: whether it does) may go through plain memory."""
    numbers = re.search(r"Constant buffers in all: frames=\d+ discards=(\d+) shadowed=(\d+) bytes=(\d+) direct=(\d+)", log)
    if not shadow:
        if numbers:
            raise RuntimeError("ConstantShadow ran while off")
        return
    if not numbers:
        raise RuntimeError("Proxy did not log the numbers of its constant buffers")
    discards, shadowed, size, direct = map(int, numbers.groups())
    if not discards or bool(shadowed) != read or bool(size) != read or direct:
        raise RuntimeError(f"Wrong constant buffers went through plain memory: {numbers[0]}")
    print(f"[PASS] {shadowed} of {discards} discards went through plain memory, {size} bytes")


def run_constants_test(out_dll: Path, out_test: Path, _client: Path | None = None) -> None:
    """The GPU must read the same constants with and without ConstantShadow, which must leave buffers alone that the mod does not read."""
    def run(shadow: int, blur: int = 0) -> str:
        with TemporaryDirectory(prefix="eu_shadow_proxy_constants_") as tmp_dir:
            tmp = Path(tmp_dir)
            shutil.copy2(out_dll, tmp / "d3d11.dll")
            shutil.copy2(out_test, tmp / "test_proxy.exe")
            (tmp / "eu_shadow_proxy.ini").write_text(f"[ShadowProxy]\nEnabled=1\nTrackBlur={blur}\nConstantShadow={shadow}\nLogLevel=1\n", encoding="ascii")
            run_cmd([str(tmp / "test_proxy.exe"), "--check-constants", str(shadow)],
                    env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, cwd=tmp)
            log = (tmp / "eu_shadow_proxy.log").read_text(encoding="ascii")
            if f"TrackBlur={blur}, TrackBlurStrength=5, ConstantShadow={shadow}" not in log:
                raise RuntimeError("Proxy did not log the constant buffer setting")
            check_constant_numbers(log, shadow, read=True)
            if shadow and " shadowed=1 bytes=1184 " not in log:
                raise RuntimeError("Only the camera whose shadow bias is patched may go through plain memory")
            return (tmp / "result.txt").read_text(encoding="ascii")

    print("--- Running constant buffer test (stock, shadowed, both with track blur) ---")
    stock, ours = run(0), run(1)
    if (run(0, blur=1), run(1, blur=1)) != (stock, ours):
        raise RuntimeError("TrackBlur changed what the GPU reads")
    if stock != ours:
        raise RuntimeError("ConstantShadow changed what the GPU reads")
    print(f"[PASS] constant buffers: {len(stock.splitlines())} reads and pictures are the same")


def bench_constants(out_dll: Path, out_test: Path) -> None:
    for _ in range(3):
        with TemporaryDirectory(prefix="eu_shadow_proxy_constants_") as tmp_dir:
            tmp = Path(tmp_dir)
            shutil.copy2(out_dll, tmp / "d3d11.dll")
            shutil.copy2(out_test, tmp / "test_proxy.exe")
            (tmp / "eu_shadow_proxy.ini").write_text("[ShadowProxy]\nEnabled=1\nLogLevel=0\n", encoding="ascii")
            result = subprocess.run([tmp / "test_proxy.exe", "--check-constants", "2"], capture_output=True, text=True, cwd=tmp,
                                    env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            print(result.stdout + result.stderr, flush=True)
            result.check_returncode()


def run_track_blur_test(out_dll: Path, out_test: Path, client: Path) -> None:
    grading = extract_grading_dxbc(client)

    def run(case: tuple[int, int, int], shadow: int) -> list[str]:
        on, mud, expected = case
        with TemporaryDirectory(prefix="eu_shadow_proxy_blur_") as tmp_dir:
            tmp = Path(tmp_dir)
            shutil.copy2(out_dll, tmp / "d3d11.dll")
            shutil.copy2(out_test, tmp / "test_proxy.exe")
            (tmp / "grading.dxbc").write_bytes(grading)
            if mud:
                (tmp / "eu_shadow_track_mud.bin").write_bytes(mud_test_tiles())
            (tmp / "eu_shadow_proxy.ini").write_text(f"[ShadowProxy]\nEnabled=1\nTrackMud={mud}\nTrackBlur={on}\nConstantShadow={shadow}\nLogLevel=2\n", encoding="ascii")
            run_cmd([str(tmp / "test_proxy.exe"), "--check-track-mud", str(expected)],
                    env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, cwd=tmp)
            log = (tmp / "eu_shadow_proxy.log").read_text(encoding="ascii")
            if f"TrackBlur={on}, TrackBlurStrength=5" not in log:
                raise RuntimeError("Proxy did not log the TrackBlur settings")
            if ("Track blur: first picture" in log) != bool(on) or "Track blur: off" in log:
                raise RuntimeError(f"Wrong track blur messages in the proxy log:\n{log}")
            check_constant_numbers(log, shadow, read=bool(mud))
            lines = (tmp / "result.txt").read_text(encoding="ascii").splitlines()
            # Mud grows in by the real clock, so only its last pictures can be compared.
            return [line for line in lines if line.startswith("settled")] if mud else lines

    print("--- Running WARP test: track motion blur (off, on, on with mud; each with and without ConstantShadow) ---")
    cases = ((0, 0, 4), (1, 0, 5), (1, 1, 6))
    with ThreadPoolExecutor(3) as pool:
        stock, ours = ([pool.submit(run, case, shadow) for case in cases] for shadow in (0, 1))
        for case, a, b in zip(cases, stock, ours, strict=True):
            before, after = a.result(), b.result()
            different = [i for i, pair in enumerate(zip(before, after)) if pair[0] != pair[1]]
            if len(before) != len(after) or len(before) < 40 or different:
                raise RuntimeError(f"ConstantShadow changed {len(different)} of {len(before)} track blur pictures, case {case}: {different[:5]}")
            print(f"[PASS] track blur {case}: {len(before)} pictures are the same with ConstantShadow")


def run_query_poll_test(out_dll: Path, out_test: Path) -> None:
    with TemporaryDirectory(prefix="eu_shadow_proxy_query_") as tmp_dir:
        tmp = Path(tmp_dir)
        shutil.copy2(out_dll, tmp / "d3d11.dll")
        shutil.copy2(out_test, tmp / "test_proxy.exe")
        (tmp / "eu_shadow_proxy.ini").write_text("[ShadowProxy]\nEnabled=1\nLogLevel=2\n", encoding="ascii")
        print("--- Running WARP test: query polls ---")
        run_cmd([str(tmp / "test_proxy.exe"), "--check-query-polls"],
                env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, cwd=tmp)


def run_hardware_tests(out_dll: Path, out_test: Path, client: Path, wanted: str) -> None:
    """The picture tests again on a graphics card of this PC ("1" = the default one, or part of its name), whose driver may round differently from the software renderer."""
    os.environ["EU_SHADOW_PROXY_TEST_HARDWARE"] = wanted
    try:
        card = subprocess.run([str(out_test), "--print-card"], capture_output=True, text=True, cwd=out_test.parent,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if card.returncode:
            raise RuntimeError(card.stderr.strip() or "No graphics card to test on")
        vendor, name = card.stdout.strip().split(" ", 1)
        print(f"--- Picture tests on {name} ---")
        errors = []
        for test in (run_constants_test, run_empty_pass_test, run_fast_surfaces_test, run_patches_test, run_tank_probe_test, run_water_skip_test, run_sky_light_test, run_shading_upscale_test, run_copies_test, run_scenery_shadow_test, run_tank_shadow_test, lambda *a: run_vendor_picture_tests(*a, int(vendor))):
            try:
                test(out_dll, out_test, client)
            except RuntimeError as err:
                errors.append(str(err))
        if errors:
            raise RuntimeError(f"On {name}: " + "\n".join(errors))
        print(f"[PASS] Every test picture is the same on {name}")
    finally:
        del os.environ["EU_SHADOW_PROXY_TEST_HARDWARE"]


def run_warp_tests(out_dll: Path, out_test: Path, client: Path) -> None:
    run_query_poll_test(out_dll, out_test)
    run_cinema_test(out_dll, out_test, client)
    run_cinema_test(out_dll, out_test, client, overrides=True)
    run_own_tank_sss_test(out_dll, out_test)
    run_track_mud_test(out_dll, out_test)
    run_constants_test(out_dll, out_test)
    run_track_blur_test(out_dll, out_test, client)
    run_fast_taa_test(out_dll, out_test, client)
    run_vendor_picture_tests(out_dll, out_test, client)
    run_ssr_v34_test(out_dll, out_test, client)
    run_water_surface_test(out_dll, out_test, client)
    run_empty_pass_test(out_dll, out_test, client)
    run_fast_surfaces_test(out_dll, out_test, client)
    run_patches_test(out_dll, out_test, client)
    run_tank_probe_test(out_dll, out_test, client)
    run_probe_warmup_test(out_dll, out_test, client)
    run_water_skip_test(out_dll, out_test, client)
    run_sky_light_test(out_dll, out_test, client)
    run_shading_upscale_test(out_dll, out_test, client)
    run_copies_test(out_dll, out_test, client)
    run_scenery_shadow_test(out_dll, out_test, client)
    run_tank_shadow_test(out_dll, out_test, client)
    run_scenery_detail_test(out_test, client)
    stage7_dxbc = extract_patched_stage7_dxbc(client)
    dll_bytes = out_dll.read_bytes()
    test_bytes = out_test.read_bytes()

    scenarios = [
        ("AtlasScale=2+D32", 1, 2, 2, 1, -1.0, 0.20, 2, 2, 1, True),
        ("AtlasScale=3+D32", 1, 3, 2, 1, -1.0, 0.20, 3, 2, 1, False),
        ("AtlasScale=4+D32", 1, 4, 2, 1, -1.0, 0.20, 4, 2, 1, False),
        ("AtlasScale=2+NoD32", 1, 2, 2, 0, 0.0, 0.0, 2, 2, 0, False),
        ("Enabled=0", 0, 3, 2, 1, -1.0, 0.20, 1, 1, 0, False),
    ]

    for (
        label,
        enabled,
        atlas_scale,
        tree_scale,
        upgrade_d32,
        depth_bias_scale,
        slope_bias_scale,
        expected_scale,
        expected_tree_scale,
        expect_d32,
        test_log_rotation,
    ) in scenarios:
        with TemporaryDirectory(prefix="eu_shadow_proxy_test_") as tmp_dir:
            tmp = Path(tmp_dir)
            (tmp / "d3d11.dll").write_bytes(dll_bytes)
            (tmp / "test_proxy.exe").write_bytes(test_bytes)
            dxbc_path = tmp / "stage7.dxbc"
            dxbc_path.write_bytes(stage7_dxbc)
            ini_text = (
                "[ShadowProxy]\n"
                f"Enabled={enabled}\n"
                f"AtlasScale={atlas_scale}\n"
                f"TreeAtlasScale={tree_scale}\n"
                f"UpgradeDepth32={upgrade_d32}\n"
                f"DepthBiasScale={depth_bias_scale:.2f}\n"
                f"SlopeBiasScale={slope_bias_scale:.2f}\n"
                "WrapAllCallers=0\n"
                "LogLevel=2\n"
            )
            (tmp / "eu_shadow_proxy.ini").write_text(ini_text, encoding="ascii")
            log_path = tmp / "eu_shadow_proxy.log"
            if test_log_rotation:
                log_path.write_bytes(b"X" * 524288)

            env = os.environ.copy()
            env["EU_SHADOW_PROXY_TEST"] = "1"
            print(
                f"--- Running WARP test scenario: {label} "
                f"(expected_scale={expected_scale}, expected_tree_scale={expected_tree_scale}, "
                f"expect_d32={expect_d32}) ---"
            )
            run_cmd(
                [
                    str(tmp / "test_proxy.exe"),
                    "--expected-scale",
                    str(expected_scale),
                    "--expected-tree-scale",
                    str(expected_tree_scale),
                    "--expect-d32",
                    str(expect_d32),
                    "--stage7-dxbc",
                    str(dxbc_path),
                ],
                env=env,
                cwd=tmp,
            )
            if test_log_rotation:
                first = log_path.read_text(encoding="ascii").splitlines()[0]
                if "WOTGIM-BUILD:" not in first or first.split()[-1].encode() not in out_dll.read_bytes():
                    raise RuntimeError(f"Missing startup build stamp: {first}")
                rotated_size = log_path.stat().st_size
                if rotated_size >= 524288 or rotated_size == 0:
                    raise RuntimeError(f"Log rotation failed: size={rotated_size}")
                print(f"[PASS] Startup log rotation verified (524288 -> {rotated_size} bytes)")
            if enabled:
                sampler_logs = [line for line in log_path.read_text(encoding="ascii").splitlines()
                                if "Comparison sampler " in line]
                if (len(sampler_logs) != 8 or "Filter=0x95" not in sampler_logs[0]
                        or any("Filter=0x80" not in line for line in sampler_logs[1:])):
                    raise RuntimeError(f"Expected eight capped comparison sampler logs: {sampler_logs}")
            if RENDERDOC_DLL.is_file():
                run_cmd(
                    [str(tmp / "test_proxy.exe"), "--expected-scale", str(expected_scale),
                     "--expected-tree-scale", str(expected_tree_scale),
                     "--expect-d32", str(expect_d32), "--expect-renderdoc"],
                    env={**env, "WOTGIM_RENDERDOC": str(RENDERDOC_DLL), "WOTGIM_RENDERDOC_OUT": str(tmp / "frame")},
                    cwd=out_dll.parent,  # its crash helper outlives the test and would keep tmp in use
                )
                if len(list(tmp.glob("frame*.rdc"))) != 1:
                    raise RuntimeError("RenderDoc did not write one frame file")
                if enabled and atlas_scale == 3:
                    check_frame_tool(next(tmp.glob("frame*.rdc")), env)
            if enabled and atlas_scale == 3:
                run_cmd([str(tmp / "test_proxy.exe"), "--check-atlas-fallback"], env=env, cwd=tmp)
                vs_hash = subprocess.run(
                    [str(tmp / "test_proxy.exe"), "--print-front-cull-vs-hash"],
                    env=env, cwd=tmp, check=True, capture_output=True, text=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                ).stdout.strip()
                (tmp / "eu_shadow_proxy.ini").write_text(
                    ini_text + f"FrontCullCasterVS=0123456789abcdef, {vs_hash}\n", encoding="ascii",
                )
                print(f"--- Running WARP test scenario: {label} + FrontCullCasterVS={vs_hash} ---")
                run_cmd(
                    [
                        str(tmp / "test_proxy.exe"), "--expected-scale", str(expected_scale),
                        "--expected-tree-scale", str(expected_tree_scale),
                        "--expect-d32", str(expect_d32),
                        "--stage7-dxbc", str(dxbc_path), "--expect-front-cull",
                    ],
                    env=env,
                    cwd=tmp,
                )
                if f"FrontCullCasterVS[1]={vs_hash}" not in log_path.read_text(encoding="ascii"):
                    raise RuntimeError("Proxy did not parse FrontCullCasterVS")
                # Zoom-only casters: the fill pass push grows with the fade from exactly the stock depth.
                depths = {}
                for fade in ("0", "0.5", "1"):
                    (tmp / "eu_shadow_proxy.ini").write_text(
                        ini_text + f"ZoomFrontCullCasterVS={vs_hash}\nTestZoomFade={fade}\n", encoding="ascii",
                    )
                    print(f"--- Running WARP test scenario: {label} + ZoomFrontCullCasterVS, fade {fade} ---")
                    out = subprocess.run(
                        [
                            str(tmp / "test_proxy.exe"), "--expected-scale", str(expected_scale),
                            "--expected-tree-scale", str(expected_tree_scale),
                            "--expect-d32", str(expect_d32),
                            "--stage7-dxbc", str(dxbc_path), "--expect-zoom-fade", fade,
                        ],
                        env=env, cwd=tmp, capture_output=True, text=True,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    if out.returncode != 0:
                        raise RuntimeError(f"Zoom fade {fade} test failed:\n{out.stdout}\n{out.stderr}")
                    depths[fade] = float(out.stdout.split("zoom depth=", 1)[1].split()[0])
                full = depths["1"] - depths["0"]
                half = depths["0.5"] - depths["0"]
                if not (full > 0 and 0.35 * full < half < 0.65 * full):
                    raise RuntimeError(f"Zoom fade push does not scale with the fade: {depths}")
                print(f"[PASS] ZoomFrontCullCasterVS fade pushes {half:.3g} / {full:.3g} at 0.5 / 1")
                (tmp / "eu_shadow_proxy.ini").write_text(ini_text, encoding="ascii")
            if not enabled:
                (tmp / "eu_shadow_proxy.ini").write_text(
                    ini_text.replace("Enabled=0", "Enabled=1"), encoding="ascii",
                )
                passthrough = ["--expected-scale", "1"]
                run_cmd([str(tmp / "test_proxy.exe"), "-safe", *passthrough], env=env, cwd=tmp)
                if "Safe Mode (-safe)" not in log_path.read_text(encoding="ascii"):
                    raise RuntimeError("Proxy did not report Safe Mode passthrough")

                if RENDERDOC_DLL.is_file():  # a capture without mods
                    run_cmd([str(tmp / "test_proxy.exe"), "-safe", *passthrough, "--expect-renderdoc"],
                            env={**env, "WOTGIM_RENDERDOC": str(RENDERDOC_DLL),
                                 "WOTGIM_RENDERDOC_OUT": str(tmp / "safe")}, cwd=out_dll.parent)

                unsupported = tmp / "WorldOfTanks.exe"
                unsupported.write_bytes(test_bytes)
                run_cmd([str(unsupported), *passthrough], env=env, cwd=tmp)
                if "Unsupported WorldOfTanks.exe build" not in log_path.read_text(encoding="ascii"):
                    raise RuntimeError("Proxy did not report unsupported build passthrough")


def check_frame_tool(frame: Path, env: dict[str, str]) -> None:
    """The agent's tool can open a frame saved through this proxy and answer about it."""
    tool = [sys.executable, "-B", str(PROJECT_DIR.parent / "frame_inspector" / "frame.py")]
    game = frame.parent / "game"
    (game / "res/packages").mkdir(parents=True)
    with ZipFile(game / "res/packages/shaders.pkg", "w"):
        pass
    env = {**env, "WOT_GAME_DIR": str(game)}

    def ask(*arguments: str) -> dict:
        done = subprocess.run([*tool, *arguments], env=env, cwd=PROJECT_DIR, capture_output=True, text=True, encoding="utf-8",
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        answer = json.loads(done.stdout or "{}")
        if done.returncode or "error" in answer:
            raise RuntimeError(f"frame.py {arguments[0]}: {answer.get('error') or done.stderr}")
        return answer

    step = next(row for row in ask("passes", str(frame))["passes"] if row.get("draws"))
    event = str(step["events"]).split("-")[0]
    if not ask("draw", str(frame), event).get("vs shader") or not Path(ask("image", str(frame), event)["picture"]).is_file():
        raise RuntimeError("frame.py could not describe a draw")
    print("[PASS] The frame tool reads a frame saved through the proxy")


def ensure_wot_not_running() -> None:
    result = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq WorldOfTanks.exe", "/NH"],
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode == 0 and "WorldOfTanks.exe" in result.stdout:
        raise RuntimeError("WorldOfTanks.exe is currently running; close the game first")


def ensure_dll_is_ours(dll: Path, action: str) -> None:
    r"""Refuse to touch a win64\d3d11.dll that this project did not install (ReShade, DXVK, ...)."""
    if not dll.exists():
        return
    from shadows.profile_apply import proxy_artifact_status

    if proxy_artifact_status(dll)[1]:
        return
    # A previous local build is no longer in dist/ once rebuilt, so also accept any DLL that
    # carries this proxy's own INI name (UTF-16 literal); third-party wrappers do not.
    if "eu_shadow_proxy.ini".encode("utf-16-le") in dll.read_bytes():
        return
    raise ValueError(
        f"Refusing to {action} {dll}: it is not this project's proxy (ReShade/DXVK/other mod?). "
        "Move it out of win64 first."
    )


def install_proxy(client: Path, out_dll: Path, out_ini: Path, *, overwrite_ini: bool) -> None:
    ensure_wot_not_running()
    win64 = client / "win64"
    if not win64.is_dir():
        raise FileNotFoundError(f"Missing client win64 directory: {win64}")

    dst_dll = win64 / "d3d11.dll"
    ensure_dll_is_ours(dst_dll, "overwrite")
    dll_bytes = out_dll.read_bytes()
    write_atomic(dst_dll, dll_bytes)
    if dst_dll.read_bytes() != dll_bytes:
        raise ValueError(f"Installed DLL verification failed for {dst_dll}")
    print(f"Installed {dst_dll} ({len(dll_bytes)} bytes, SHA-256 {sha256(dll_bytes).hexdigest()})")

    dst_ini = win64 / "eu_shadow_proxy.ini"
    if overwrite_ini or not dst_ini.exists():
        ini_bytes = out_ini.read_bytes()
        write_atomic(dst_ini, ini_bytes)
        if dst_ini.read_bytes() != ini_bytes:
            raise ValueError(f"Installed INI verification failed for {dst_ini}")
        print(f"Installed {dst_ini} ({len(ini_bytes)} bytes, SHA-256 {sha256(ini_bytes).hexdigest()})")
    else:
        print(f"Kept existing {dst_ini} (pass --overwrite-ini to replace)")


def uninstall_proxy(client: Path) -> None:
    ensure_wot_not_running()
    win64 = client / "win64"
    ensure_dll_is_ours(win64 / "d3d11.dll", "delete")
    for filename in ("d3d11.dll", "eu_shadow_proxy.ini", "eu_shadow_proxy.log"):
        target = win64 / filename
        if target.exists():
            target.unlink()
            print(f"Removed {target}")
        else:
            print(f"Not present: {target}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=Path, default=DEFAULT_CLIENT)
    parser.add_argument("--install", action="store_true", help="install d3d11.dll and ini into <client>\\win64")
    parser.add_argument("--overwrite-ini", action="store_true", help="overwrite existing win64\\eu_shadow_proxy.ini")
    parser.add_argument("--uninstall", action="store_true", help="remove proxy files from <client>\\win64")
    parser.add_argument("--skip-tests", action="store_true", help="skip automated WARP tests")
    parser.add_argument("--hardware", nargs="?", const="1", metavar="CARD",
                        help="also compare the test pictures on this PC's graphics card, or on the one with CARD in its name")
    parser.add_argument("--bench-constants", action="store_true", help="measure what reading constant buffers back costs, with and without plain memory")
    parser.add_argument("--shaders-only", type=Path, metavar="FOLDER", help="Export DXBC without building the DLL")
    args = parser.parse_args()
    if args.shaders_only and (args.install or args.uninstall or args.overwrite_ini):
        parser.error("--shaders-only cannot be combined with install or uninstall options")

    try:
        if args.shaders_only:
            write_shaders(args.shaders_only)
            return
        client = args.client.resolve()
        if args.uninstall:
            uninstall_proxy(client)
            return

        write_manifest_header()
        zig = find_zig()
        print(f"Using zig: {zig}")
        out_dll, out_ini, out_test = build_artifacts(zig)

        if not args.skip_tests:
            run_warp_tests(out_dll, out_test, client)
        if args.bench_constants:
            bench_constants(out_dll, out_test)
        if args.hardware:
            run_hardware_tests(out_dll, out_test, client, args.hardware)

        if args.install:
            install_proxy(client, out_dll, out_ini, overwrite_ini=args.overwrite_ini)
    except (FileNotFoundError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as err:
        parser.exit(1, f"Build failed: {err}\n")


if __name__ == "__main__":
    main()
