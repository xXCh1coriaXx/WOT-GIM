"""Tank-only screen-space contact shadows for the verified World of Tanks EU shaders.

Replaces the program of pixel-shader stages 1-4 of ``ss_shadows.{10,11}.dx11.fxo``
with HLSL compiled by ``d3dcompiler_47``. The stock reflection and signature
chunks are kept, so the effect binds exactly the stock resources:
t0 low-precision depth, t1/t2 G-buffer 0/1, t3 hierarchical Z, cb0-cb2, s0/s1.

Compared with the stock pass and the earlier 32-step patch:
- Receivers are live vehicles only (5-bit G-buffer material ``id == 5``).
- Halos: ray taps read the R32F hierarchical Z (t3), not the R16F t0 copy whose
  11-bit depths form terraces on distant, zoomed-in tanks; a slope-scaled self-hit
  bias from the half-resolution texel footprint, soft occlusion ramps instead of a
  binary depth test, and an exit for surfaces facing away from the sun (the shadow
  map already darkens them).
- Shimmer: 20 steps (s^1.5 spacing). The unjittered stages use a fixed
  mid-step offset (no noise). The TAA-jittered stages use interleaved gradient
  noise with the engine's temporal offset.
- Strength: full shadow over the first 70% of the ray, fading to none at its end.
- Fades: by on-screen size (the view width at the receiver, so sniper zoom keeps
  distant tanks shadowed; matches 70-120 m at the default FOV), by screen edge,
  and near the light terminator. Occluder thickness is capped at 1.5 m.
"""

import ctypes
from hashlib import sha256
from struct import unpack_from

from shadow_kernel import _read_chunks, _write_chunks

SS_PATCHED_STAGE_INDICES = frozenset((1, 2, 3, 4))
JITTERED_STAGE_INDICES = frozenset((1, 3))
UNJITTERED_STAGE_INDICES = frozenset((2, 4))

JITTERED_PROGRAM_SHA256 = "02e4dc7e4f3d60aa5cd6d2c97fac88bf0057dd4a6f573ffb401e70972288e934"
UNJITTERED_PROGRAM_SHA256 = "64e08526a3f28a80c97bb89ec5fb3a593d2fe5910ddb331835ba1bf6eb92ddc8"

# Register layout of the stock reflection (see RDEF): $Globals.g_ssShadowsParams = cb0[1];
# PerFrame.g_DRRParams = cb1[8], g_sunLight.m_dir = cb1[37]; PerView.g_viewMat = cb2[0..2],
# g_jitteredProjMat = cb2[28..29], g_cameraDirsVS = cb2[40..41], g_farPlane = cb2[70].
HLSL_SOURCE = r"""
cbuffer Globals  : register(b0) { float4 g_pad0; float4 g_ssShadowsParams; };
cbuffer PerFrame : register(b1) { float4 g_pf[38]; };
cbuffer PerView  : register(b2) { float4 g_pv[71]; };
SamplerState s_clamp : register(s0);
SamplerState s_depth : register(s1);
Texture2D t_depth : register(t0);
Texture2D t_gb0   : register(t1);
Texture2D t_gb1   : register(t2);
Texture2D t_hiz   : register(t3);

static const uint  STEPS      = 20;
static const float RAY_SCREEN = 0.08;   // ray length as a fraction of the screen width
static const float THICKNESS  = 0.02;   // occluder thickness relative to view depth
static const float MAX_THICKNESS_M = 1.5;  // ...capped in metres for distant (zoomed) receivers
static const float RAY_FADE   = 0.7;    // fraction of the ray with full shadow strength
// View width (m) at the receiver: 108-185 m equals the old 70-120 m fade at proj 1.3.
static const float FADE_NEAR  = 108.0, FADE_FAR = 185.0;

float3 ToView(float2 uvn, float depth)
{
    float4 r = lerp(g_pv[40], g_pv[41], uvn.y);
    return abs(depth) * float3(lerp(r.xy, r.zw, uvn.x), g_pv[70].x);
}

float3 RotateToView(float3 v)
{
    return v.x * g_pv[0].xyz + v.y * g_pv[1].xyz + v.z * g_pv[2].xyz;
}

float4 main(float4 pos : SV_Position, float3 tc0 : TEXCOORD0, float2 tc1 : TEXCOORD1) : SV_Target
{
    float2 drr = g_pf[8].xy;
    float2 uv = saturate(tc1) * drr;
    float2 uvn = uv / drr;
#ifdef PROBE_CELLS
    float2 cell = (tc1 - float2(0.02, 0.08)) * (PROBE_CELLS / 0.06);
    if (all(cell >= 0.0) && all(cell < PROBE_CELLS))
        return (float)(((uint)cell.x + (uint)cell.y) & 1u);
#endif
    float hiz = t_hiz.SampleLevel(s_clamp, uv, 0).x;
    if (abs(hiz) <= 1.0 / g_pv[70].x)
        return 1.0;
    if (((uint)ceil(t_gb0.SampleLevel(s_clamp, uv, 0).w * 255.0) & 31u) != 5u)
        return 1.0;

    float3 P = ToView(uvn, hiz);
    float fadeDist = 1.0 - smoothstep(FADE_NEAR, FADE_FAR, P.z * 2.0 / g_pv[28].x);
    float3 L = -RotateToView(g_pf[37].xyz);
    float3 N = normalize(RotateToView(t_gb1.SampleLevel(s_clamp, uv, 0).xyz * 2.0 - 1.0));
    float NoL = dot(N, L);
    if (fadeDist <= 0.0 || NoL <= 0.0 || g_ssShadowsParams.x <= 0.0)  // .x = engine shadow power
        return 1.0;

    float2 edge = min(uvn, 1.0 - uvn);
    float weight = fadeDist * saturate(NoL * 10.0) * saturate(min(edge.x, edge.y) * 40.0);

    float w, h;
    t_depth.GetDimensions(w, h);
    float2 proj = float2(g_pv[28].x, -g_pv[29].y) * 0.5;
    float texelPerZ = 2.0 / (g_pv[28].x * w);        // view-space texel size per metre of depth
    float NoV = saturate(dot(N, -normalize(P)));
    float slope = sqrt(1.0 - NoV * NoV) / max(NoV, 0.15);
    float rayLen = P.z * RAY_SCREEN * 2.0 / g_pv[28].x;
    float minS = 1.5 * texelPerZ * P.z / rayLen;     // minimum step as a fraction of the ray
    float invBias = 1.0 / (0.0015 + texelPerZ * slope);  // self-hit bias relative to depth
    float3 origin = P + N * (0.0015 * P.z);

#ifdef JITTERED
    float jitter = frac(frac(dot(pos.xy, float2(0.06711056, 0.00583715))) * 52.9829189 + g_ssShadowsParams.y);
#else
    float jitter = 0.5;
#endif
    float thick = min(THICKNESS, MAX_THICKNESS_M / P.z);
    float shade = 1.0;
    [loop] for (uint i = 0; i < STEPS; ++i)
    {
        float s = (i + jitter) * (1.0 / STEPS);
        float f = max(s * sqrt(s), minS);                // fraction of the ray
        float3 Q = origin + L * (f * rayLen);
        float invZ = 1.0 / Q.z;
        float2 quv = Q.xy * invZ * proj + 0.5;
        if (any(quv != saturate(quv)))
            break;
        // R32F hierarchical Z: the R16F t0 copy terraces distant depth into false occluders.
        float r = 1.0 - t_hiz.SampleLevel(s_depth, quv * drr, 0).x * g_pv[70].x * invZ;  // dz / Q.z
        float occ = saturate(r * invBias - 1.0) * saturate(4.0 - r * (4.0 / thick));
        shade = min(shade, 1.0 - occ * saturate((1.0 - f) / (1.0 - RAY_FADE)));
        if (occ >= 0.999)
            break;
    }
    return lerp(1.0, shade, weight);
}
"""

_D3DCOMPILE_OPTIMIZATION_LEVEL3 = 1 << 15
_D3DCOMPILE_WARNINGS_ARE_ERRORS = 1 << 18


class _Define(ctypes.Structure):
    _fields_ = (("name", ctypes.c_char_p), ("value", ctypes.c_char_p))


def _blob_bytes(blob: ctypes.c_void_p) -> bytes:
    vtable = ctypes.cast(blob, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    pointer = ctypes.WINFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p)(vtable[3])(blob)
    size = ctypes.WINFUNCTYPE(ctypes.c_size_t, ctypes.c_void_p)(vtable[4])(blob)
    data = ctypes.string_at(pointer, size)
    ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable[2])(blob)
    return data


def compile_stage(jittered: bool, probe_cells: int = 0) -> bytes:
    """Compile the contact-shadow program to a ps_4_0 DXBC container."""
    compiler = ctypes.WinDLL("d3dcompiler_47.dll").D3DCompile
    compiler.restype = ctypes.c_long
    pairs = ([(b"JITTERED", b"1")] if jittered else []) + (
        [(b"PROBE_CELLS", str(probe_cells).encode())] if probe_cells else [])
    defines = (_Define * (len(pairs) + 1))(*pairs, (None, None))
    source = HLSL_SOURCE.encode()
    code, errors = ctypes.c_void_p(), ctypes.c_void_p()
    result = compiler(
        source, len(source), b"ss_shadows", defines, None, b"main", b"ps_4_0",
        _D3DCOMPILE_OPTIMIZATION_LEVEL3 | _D3DCOMPILE_WARNINGS_ARE_ERRORS, 0,
        ctypes.byref(code), ctypes.byref(errors),
    )
    message = _blob_bytes(errors).decode(errors="replace") if errors else ""
    if result != 0 or not code:
        raise ValueError(f"ss_shadows HLSL failed to compile: {message.strip()}")
    return _blob_bytes(code)


def _compiled_chunks(blob: bytes) -> dict[bytes, bytes]:
    count = unpack_from("<I", blob, 28)[0]
    chunks = {}
    for index in range(count):
        offset = unpack_from("<I", blob, 32 + 4 * index)[0]
        name, size = unpack_from("<4sI", blob, offset)
        chunks[name] = blob[offset + 8:offset + 8 + size]
    return chunks


def _build(stock: bytes, stage_index: int, probe_cells: int) -> bytes:
    if stage_index not in SS_PATCHED_STAGE_INDICES:
        raise ValueError(f"Stage {stage_index} is not a patched ss_shadows stage")
    chunks = _read_chunks(stock)
    jittered = stage_index in JITTERED_STAGE_INDICES
    expected = JITTERED_PROGRAM_SHA256 if jittered else UNJITTERED_PROGRAM_SHA256
    if sha256(chunks[b"SHDR"]).hexdigest() != expected:
        raise ValueError(f"Stock ss_shadows stage {stage_index} SHDR digest mismatch")

    compiled = _compiled_chunks(compile_stage(jittered, probe_cells))
    program = compiled[b"SHDR"]
    if unpack_from("<I", program, 0)[0] != 0x40:
        raise ValueError("Compiled ss_shadows program is not ps_4_0")
    chunks[b"SHDR"] = program
    chunks[b"STAT"] = compiled.get(b"STAT", chunks[b"STAT"])
    return _write_chunks(chunks)


def patch_ss_dxbc(stock: bytes, stage_index: int) -> bytes:
    """Replace a stock ss_shadows pixel shader stage (1..4) program."""
    return _build(stock, stage_index, 0)


def probe_ss_stage(stock: bytes, stage_index: int) -> bytes:
    """Patched stage plus a top-left 2x2 (jittered) or 4x4 (unjittered) checker marker."""
    return _build(stock, stage_index, 2 if stage_index in JITTERED_STAGE_INDICES else 4)


__all__ = ("SS_PATCHED_STAGE_INDICES", "patch_ss_dxbc", "probe_ss_stage", "compile_stage")
