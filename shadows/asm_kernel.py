"""Compiled pixel shaders for scenery shadows and reflections.

Stages 13-18 of ``shadow/asm.{10,11}.dx11.fxo`` resolve the scenery shadow atlas at the highest
shadow quality, with zero to two cloud layers. The stock filter reaches about one texel however
high the caster is, and texels are 1 cm wide near the camera, so the top of a tower casts as hard
an edge as its feet. ``asm_soft.hlsl`` replaces that filter; see the notes there.

The HLSL is compiled with the Direct3D compiler that ships with Windows. Only the program and its
statistics change. ASM derives its bindings from stock reflection. SSR uses the fixed slots
of the verified EU effect. Both patches keep the original signatures.
"""

import ctypes
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from struct import unpack_from

from shadows import shadow_kernel
from shadows.shadow_kernel import _read_chunks, _write_chunks

SSR_SOURCES = {2: Path(__file__).with_name("ssr_resolve.hlsl"), 8: Path(__file__).with_name("ssr.hlsl")}
# TSSAA: #1 resolve, #10 output + sharpen. Identical stages in taa.10 and taa.11.
TAA_SOURCES = {1: Path(__file__).with_name("taa_resolve.hlsl"), 10: Path(__file__).with_name("taa_post.hlsl")}
ASM_SOURCE = Path(__file__).with_name("asm_soft.hlsl")
# Same picture as the bytecode they replace, for less GPU time. Stage 1 of volumetric_shadows is guarded by
# its effect digest, the dynamic_shadows stages by the program digests of shadow_kernel.
RESOLVE_SOURCE = Path(__file__).with_name("shadow_resolve.hlsl")
DYNAMIC_RESOLVE_STAGES = frozenset((7, 18))
VOLUMETRIC_RESOLVE_STAGE = 1
# stage: (cloud layers, fades to the distant tiles)
ASM_STAGES = {13: (0, 1), 14: (0, 0), 15: (1, 1), 16: (1, 0), 17: (2, 1), 18: (2, 0)}
ASM_CONSTANTS = {
    "$Globals": {"g_asmCoverageOffset": 1, "g_asmDerivedFovBias": 1},
    "PerFrame": {"g_DRRParams": 1, "g_asmParams": 1, "g_atlasDescHM": 1},
    "PerView": {"g_invViewMat": 4, "g_asmDistantIndexTexMat": 4, "g_asmIndexTexMat": 4, "g_cameraPos": 1, "g_farPlane": 1},
}
CLOUD_CONSTANTS = ("g_cloudsShadowParams", "g_cloudsShadowProjMat0", "g_cloudsShadowProjMat1")
INPUT_CBUFFER, INPUT_TEXTURE, INPUT_SAMPLER = 0, 2, 3
D3DCOMPILE_OPTIMIZATION_LEVEL3 = 1 << 15
D3DCOMPILE_IEEE_STRICTNESS = 1 << 13


def _text(data: bytes, offset: int) -> str:
    return data[offset:data.index(b"\0", offset)].decode("ascii")


def _reflection(rdef: bytes):
    """Registers by (kind, name), and per constant buffer its size and variable offsets in float4s."""
    buffer_count, buffers, binding_count, bindings = unpack_from("<4I", rdef)
    registers = {}
    for index in range(binding_count):
        name, kind, _, _, _, slot = unpack_from("<6I", rdef, bindings + 32 * index)
        registers[kind, _text(rdef, name)] = slot
    constants = {}
    for index in range(buffer_count):
        name, variable_count, variables, size = unpack_from("<4I", rdef, buffers + 24 * index)
        offsets = {}
        for variable in range(variable_count):
            label, offset = unpack_from("<2I", rdef, variables + 24 * variable)
            offsets[_text(rdef, label)] = offset
        constants[_text(rdef, name)] = (size, offsets)
    return registers, constants


def _defines(rdef: bytes, stage_index: int) -> dict[str, str]:
    clouds, far_blend = ASM_STAGES[stage_index]
    registers, constants = _reflection(rdef)
    result = {"CLOUDS": str(clouds), "FAR_BLEND": str(far_blend)}
    for (kind, name), slot in registers.items():
        if kind == INPUT_CBUFFER:
            result["REG_" + name.lstrip("$")] = f"b{slot}"
        elif kind == INPUT_TEXTURE:
            result["REG_t_" + name] = f"t{slot}"
        elif kind == INPUT_SAMPLER:
            result["REG_s_" + name] = f"s{slot}"
    for buffer, variables in ASM_CONSTANTS.items():
        size, offsets = constants[buffer]
        result[f"C_{buffer.lstrip('$')}_size"] = str(size // 16)
        wanted = dict(variables)
        if buffer == "$Globals" and clouds:
            wanted.update(dict.fromkeys(CLOUD_CONSTANTS[:1 + clouds], 1))
        for name, alignment in wanted.items():
            offset = offsets[name]
            if offset % (16 * alignment):
                raise ValueError(f"Unexpected offset of {name} in scenery shadow stage {stage_index}")
            result["C_" + name] = str(offset // 16)
    return result


def _blob_bytes(blob: ctypes.c_void_p) -> bytes:
    if not blob:
        return b""
    table = ctypes.cast(blob, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    pointer = ctypes.WINFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p)(table[3])(blob)
    size = ctypes.WINFUNCTYPE(ctypes.c_size_t, ctypes.c_void_p)(table[4])(blob)
    data = ctypes.string_at(pointer, size)
    ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])(blob)
    return data


@lru_cache(maxsize=32)
def _compile(source: bytes, profile: bytes, strict: bool = False) -> bytes:
    code, errors = ctypes.c_void_p(), ctypes.c_void_p()
    result = ctypes.WinDLL("d3dcompiler_47.dll").D3DCompile(
        source, ctypes.c_size_t(len(source)), None, None, None, b"main", profile,
        D3DCOMPILE_OPTIMIZATION_LEVEL3 | (D3DCOMPILE_IEEE_STRICTNESS if strict else 0), 0, ctypes.byref(code), ctypes.byref(errors),
    )
    messages = _blob_bytes(errors).decode("utf-8", "replace").strip("\0\n ")
    if result < 0:
        raise ValueError(f"Could not compile pixel shader: {messages}")
    return _blob_bytes(code)


def _chunks(container: bytes) -> dict[bytes, bytes]:
    chunks = {}
    for index in range(unpack_from("<I", container, 28)[0]):
        offset = unpack_from("<I", container, 32 + 4 * index)[0]
        name, size = unpack_from("<4sI", container, offset)
        chunks[name] = container[offset + 8:offset + 8 + size]
    return chunks


def patch_asm_dxbc(stock: bytes, stage_index: int, overrides: dict[str, str] | None = None) -> bytes:
    """Replace the program of a scenery shadow stage, keeping its reflection and signatures."""
    if stage_index not in ASM_STAGES:
        raise ValueError(f"Scenery shadow stage {stage_index} has no soft filter")
    chunks = _read_chunks(stock)
    defines = _defines(chunks[b"RDEF"], stage_index) | (overrides or {})
    header = "".join(f"#define {name} {value}\n" for name, value in defines.items())
    return replace_program(chunks, header.encode("ascii") + ASM_SOURCE.read_bytes(), b"ps_5_0")


def patch_ssr_dxbc(stock: bytes, stage_index: int) -> bytes:
    """EU ssr.10 stages 2 and 8 have fixed offsets and slots, guarded by the effect digest."""
    if stage_index not in SSR_SOURCES:
        raise ValueError(f"SSR stage {stage_index} has no reflection patch")
    return replace_program(_read_chunks(stock), SSR_SOURCES[stage_index].read_bytes(), b"ps_4_0")


def patch_taa_dxbc(stock: bytes, stage_index: int) -> bytes:
    """EU taa.10/.11 stages 1 and 10 have fixed offsets and slots, guarded by the effect digest."""
    if stage_index not in TAA_SOURCES:
        raise ValueError(f"TAA stage {stage_index} has no anti-aliasing patch")
    return replace_program(_read_chunks(stock), TAA_SOURCES[stage_index].read_bytes(), b"ps_4_0")


def _resolve_defines(stage_index: int) -> dict[str, str]:
    """The filter constants of shadow_kernel, so both versions of a stage stay the same filter."""
    sk = shadow_kernel
    return {name: repr(value) for name, value in {
        "STAGE": stage_index,
        "BLEND_MIN": sk.NEAR_BLEND_MIN_METRES, "NEAR_SHARE": sk.NEAR_BLEND_SHARE, "NEAR_MAX": sk.NEAR_BLEND_MAX_METRES,
        "MIDDLE_SHARE": sk.MIDDLE_BLEND_SHARE, "MIDDLE_MAX": sk.STOCK_MIDDLE_BLEND_METRES,
        "SLOPE_BIAS": sk.RECEIVER_SLOPE_BIAS, "BIAS_LIMIT": sk.RECEIVER_BIAS_LIMIT,
        "STOCK_BIAS_LIMIT": sk.STOCK_ATLAS_BIAS_LIMIT, "SCALED_TEXEL": 1.0 / sk.SCALED_ATLAS_MIN_WIDTH,
        "SHARPNESS": (sk.DYNAMIC_TAPS - 1) / sk.SHARP_EDGE_PIXELS, "SHARPEN_PASSES": sk.SHARPEN_PASSES,
    }.items()} | {"BOUNDS_MARGIN": "float2(%r, %r)" % sk.BOUNDS_MARGIN}


def _resolve(stock: bytes, stage_index: int, strict: bool) -> bytes:
    header = "".join(f"#define {name} {value}\n" for name, value in _resolve_defines(stage_index).items())
    return replace_program(_read_chunks(stock), header.encode("ascii") + RESOLVE_SOURCE.read_bytes(), b"ps_5_0", strict)


def patch_dynamic_dxbc(stock: bytes, stage_index: int) -> bytes:
    """The vehicle and tree shadow stages the game runs at high quality from HLSL, the others as bytecode patches."""
    if stage_index not in DYNAMIC_RESOLVE_STAGES:
        return shadow_kernel.patch_dxbc(stock, stage_index)
    if sha256(_read_chunks(stock)[b"SHDR"]).hexdigest() != shadow_kernel.STOCK_LAYOUTS[stage_index].program_sha256:
        raise ValueError("Stock shader program does not match the verified EU shader")
    # The vehicle filter compares depths a fraction of a millimetre apart: without strict maths the driver
    # fuses operations and thousands of edge pixels change. The tree stage is the same either way.
    return _resolve(stock, stage_index, strict=stage_index == 7)


def patch_volumetric_dxbc(stock: bytes, stage_index: int) -> bytes:
    if stage_index != VOLUMETRIC_RESOLVE_STAGE:
        raise ValueError(f"Volumetric shadow stage {stage_index} has no resolve")
    return _resolve(stock, stage_index, strict=False)


def replace_program(chunks, source: bytes, profile: bytes, strict: bool = False) -> bytes:
    """Compile the HLSL and keep the original reflection and stage interface."""
    built = _chunks(_compile(source, profile, strict))
    program = b"SHDR" if profile == b"ps_4_0" else b"SHEX"
    for name in (b"ISGN", b"OSGN"):
        if _registers(built[name]) != _registers(chunks[name]):
            raise ValueError(f"The {profile.decode()} signature does not match the game's")
    return _write_chunks({
        b"RDEF": chunks[b"RDEF"], b"ISGN": chunks[b"ISGN"], b"OSGN": chunks[b"OSGN"],
        program: built[program], b"STAT": built[b"STAT"],
    })


def _registers(signature: bytes) -> list[tuple]:
    """(semantic, index, register) of every element; the used-component masks may differ."""
    elements = []
    for index in range(unpack_from("<I", signature)[0]):
        name, semantic, _, _, register = unpack_from("<5I", signature, 8 + 24 * index)
        elements.append((_text(signature, name).casefold(), semantic, register))
    return elements
