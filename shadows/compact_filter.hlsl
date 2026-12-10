// Shader-level reference for the filters injected by shadow_kernel.py and ss_shadows_kernel.py.
// The EU effect supplies receiver coordinates, cascade transforms, and tile bounds.
// The dynamic and tree filters size their taps from the bound atlas (resinfo), so any proxy scale works.

// PCSS stages (1-4, 9-12) bind g_depthAtlas at t2;
// non-PCSS PCF stages (5-8, 13-16) and tree stages (17-18) bind g_depthAtlas / treeDepthAtlas at t1.
Texture2D<float> ShadowAtlas : register(t2);
SamplerComparisonState ShadowComparison : register(s1);

float CompareTap(float3 receiver, float2 uv, float4 tileBounds)
{
    // The stock bounds leave 12 texels of the 2048x3072 atlas unused on each side; use all but half of one.
    float2 margin = 11.5 / float2(2048.0, 3072.0);
    float2 boundedUV = clamp(uv, tileBounds.xy - margin, tileBounds.zw + margin);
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
// - March: 20 steps (s^1.5 spacing, temporal IGN jitter on stages 1/3), ray = 8% of the view
//   width, thickness 2% of depth capped at 1.5 m, full strength to 70% of the ray then a linear fade.
// - Fade by view width at the receiver (108-185 m), so sniper zoom keeps distant tanks shadowed.

// Stages 1-16 (not trees): receiver slope-scaled bias. The receiver plane's depth slope per
// atlas texel comes from screen derivatives of (texel u, texel v, depth); the comparison depth
// moves toward the light by 3 texels of it, capped at 8.5e-6 (~0.5 cm) so contact shadows such as
// a fender on its tracks survive grazing angles. For the blended secondary cascade the slope is
// taken before the blend branch (uniform control flow).
float ReceiverSlope(float3 receiver, float2 texel)
{
    float3 p = float3(receiver.xy / texel, receiver.z);
    float3 dx = ddx(p), dy = ddy(p);
    float2 g = float2(dx.z * dy.y - dx.y * dy.z, dx.x * dy.z - dx.z * dy.x) / (dx.x * dy.y - dx.y * dy.x);
    return min(3.0 * (abs(g.x) + abs(g.y)), 8.5e-6);
}

// Stages 1-16: contrast applied to the filtered edge. It is strongest where a texel covers many
// pixels and never makes the edge (3 texels wide) narrower than 1.5 pixels.
float EdgeSharpness(float2 uv, float2 texel)
{
    float2 p = uv / texel, dx = ddx(p), dy = ddy(p);
    float pixelsPerTexel = rsqrt(abs(dx.x * dy.y - dx.y * dy.x));
    return clamp(3.0 * pixelsPerTexel / 1.5, 1.0, 2.0);
}

// Box convolved with bilinear weights (Castano-style tent): 4x4 taps in stages 1-16,
// 6x6 in tree stages 17-18. Taps land on texel centres, so point and linear comparison samplers
// give the same result. Stages 1-16 call it with receiver.z -= ReceiverSlope(receiver, texel).
#define TAPS 4
float TentShadow(float3 receiver, float4 tileBounds)
{
    uint width, height;
    ShadowAtlas.GetDimensions(width, height);
    float2 texel = 1.0 / float2(width, height);
    float2 t = receiver.xy / texel - 0.5;
    float2 f = t - floor(t);
    float2 firstTap = (floor(t) + 1.5 - TAPS / 2) * texel;
    float visibility = 0.0;
    [unroll]
    for (int y = 0; y < TAPS; ++y)
    {
        float row = 0.0;
        [unroll]
        for (int x = 0; x < TAPS; ++x)
        {
            float wx = x == 0 ? 1.0 - f.x : x == TAPS - 1 ? f.x : 1.0;
            row += wx * CompareTap(receiver, mad(texel, float2(x, y), firstTap), tileBounds);
        }
        visibility += (y == 0 ? 1.0 - f.y : y == TAPS - 1 ? f.y : 1.0) * row;
    }
    visibility /= (TAPS - 1) * (TAPS - 1);
    // Tree stages use CompareTapUnit and return min(visibility, 1.0) here.
    return saturate((visibility - 0.5) * EdgeSharpness(receiver.xy, texel) + 0.5);
}

// Stages 1, 3, 5, 7, 9, 11, 13, 15 also blend the near cascade into the next one over 1 m (stock: 4 m).
