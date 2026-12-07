// Shader-level reference for the filters injected by shadow_kernel.py and ss_shadows_kernel.py.
// The EU effect supplies receiver coordinates, cascade transforms, and tile bounds.
// At runtime, resinfo scales g_kernelSize inversely with atlas width above 2048 pixels
// (512 pixels for treeDepthAtlas stages 17-18).

// PCSS stages (1-4, 9-12) bind g_depthAtlas at t2;
// non-PCSS PCF stages (5-8, 13-16) and tree stages (17-18) bind g_depthAtlas / treeDepthAtlas at t1.
Texture2D<float> ShadowAtlas : register(t2);
SamplerComparisonState ShadowComparison : register(s1);

float2 ScaleKernelForAtlas(float2 kernelSize)
{
    uint width, height;
    ShadowAtlas.GetDimensions(width, height);
    return kernelSize * (2048.0 / max(float(width), 2048.0));
}

// Stage 18 (treeDepthAtlas, stock 512x1024) scales g_kernelSize against a 512.0 base width.
float2 ScaleKernelForTreeAtlas(float2 kernelSize)
{
    uint width, height;
    ShadowAtlas.GetDimensions(width, height);
    return kernelSize * (512.0 / max(float(width), 512.0));
}

// Stage 17 leaves cb0[5] (g_kernelSize) unused in RDEF, so shadow_kernel.py computes a
// 1.25-texel kernel scale directly from resinfo on t1 (floored at stock 512x1024).
float2 TreeStage17KernelScale()
{
    uint width, height;
    ShadowAtlas.GetDimensions(width, height);
    return 1.25 / max(float2(width, height), float2(512.0, 1024.0));
}

float CompareTap(float3 receiver, float2 uv, float4 tileBounds)
{
    float2 boundedUV = clamp(uv, tileBounds.xy, tileBounds.zw);
    return ShadowAtlas.SampleCmpLevelZero(ShadowComparison, boundedUV, receiver.z);
}

// Tree stages (17-18) only declare CB0[23] (no cb0[49+cascade] tile bounds), so taps clamp to [0, 1].
float CompareTapUnit(float3 receiver, float2 uv)
{
    float2 boundedUV = clamp(uv, float2(0.0, 0.0), float2(1.0, 1.0));
    return ShadowAtlas.SampleCmpLevelZero(ShadowComparison, boundedUV, receiver.z);
}

// ss_shadows_kernel.py reference (stages 1-4 of ss_shadows.{10,11}.dx11.fxo):
// - Material gate: id == 5 (dynamicObject == true live vehicles: PBS_tank*, PBS_wheel_skinned*,
//   PBS_tank_tracks*, PBS_flag_skinned*, PBS_ext_skinned*), excluding id == 4 (static props/wrecks).
// - Jitter/march: temporal IGN in [0, 1), 32 ray-march steps, 0.08 world-space ray length,
//   0.015 thickness tolerance (capped at 0.35), and solid-to-70% cubic smoothstep fade.

float CompactShadow5(float3 receiver, float2 kernelSize, float4 tileBounds)
{
    const float diagonal = 0.530330086;
    const float2 sameSign = float2(diagonal, diagonal);
    const float2 oppositeSigns = float2(diagonal, -diagonal);
    float visibility = 0.28 * CompareTap(receiver, receiver.xy, tileBounds);
    visibility += 0.18 * CompareTap(receiver, mad(kernelSize, sameSign, receiver.xy), tileBounds);
    visibility += 0.18 * CompareTap(receiver, mad(kernelSize, -sameSign, receiver.xy), tileBounds);
    visibility += 0.18 * CompareTap(receiver, mad(kernelSize, oppositeSigns, receiver.xy), tileBounds);
    visibility += 0.18 * CompareTap(receiver, mad(kernelSize, -oppositeSigns, receiver.xy), tileBounds);
    return min(visibility, 1.0);
}

float CompactShadow9(float3 receiver, float2 kernelSize, float4 tileBounds)
{
    // Offsets and weights derived from the Lesta RU dynamic_shadows.11 blob 6 9-tap Gaussian;
    // the RU weights sum to ~1.0085, so they are normalized here (divided by the sum) to 1.0.
    static const float3 taps[9] = {
        float3( 0.00,  0.00, 0.119872),
        float3( 1.20,  0.00, 0.109921),
        float3(-1.20,  0.00, 0.109921),
        float3( 0.00,  1.20, 0.109921),
        float3( 0.00, -1.20, 0.109921),
        float3( 0.84,  0.84, 0.110111),
        float3(-0.84,  0.84, 0.110111),
        float3(-0.84, -0.84, 0.110111),
        float3( 0.84, -0.84, 0.110111),
    };
    float visibility = 0.0;
    [unroll]
    for (int i = 0; i < 9; ++i)
    {
        float2 uv = mad(kernelSize, taps[i].xy, receiver.xy);
        visibility += taps[i].z * CompareTap(receiver, uv, tileBounds);
    }
    return smoothstep(0.0, 1.0, min(visibility, 1.0));
}
