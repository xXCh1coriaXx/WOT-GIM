// The full-screen passes that turn the vehicle, tree and particle shadow maps into the shadow mask.
// Same maths, in the same order, as the game's shaders with the filter of shadow_kernel.py. Compiled
// for shader model 5 without the stock indexed temporaries, they cost 18-40% less (SHD-007).
// STAGE: 7 vehicles (dynamic_shadows), 18 trees (dynamic_shadows), 1 particles (volumetric_shadows).

// The vehicle filter has to round as the game's does. MAD marks the steps that the proxy's build for NVIDIA cards merges into
// one (kFastTankShadow): there the picture stays the same. Elsewhere a merged step changes pixels at the edges of the maps.
#ifndef MAD
#define MAD(a, b, c) ((a) * (b) + (c))
#endif

cbuffer Globals : register(b0) { float4 G[92]; };
cbuffer PerFrame : register(b1) { float4 F[9]; };
cbuffer PerView : register(b2) { float4 V[71]; };
SamplerState pointClamp : register(s0);
struct Input { float4 position : SV_Position; float3 ray : TEXCOORD0; float2 uv : TEXCOORD1; };

float3 Transform(float3 p, uint row)
{
    return p.z * G[row + 2].xyz + (p.x * G[row].xyz + p.y * G[row + 1].xyz) + G[row + 3].xyz;
}

// Distance to the faces of a shadow map's box: centre, rotation and half size. Positive inside.
float3 Inside(float3 light, uint row)
{
    float3 q = light - G[row].xyz;
    return G[row + 2].xyz - abs(float3(q.x * G[row + 1].x + q.y * G[row + 1].y,
                                       q.x * G[row + 1].z + q.y * G[row + 1].w, q.z));
}

float Nearest(float3 edge) { return min(edge.z, min(edge.y, edge.x)); }

#if STAGE == 1

SamplerState depthSampler : register(s1);
SamplerState densitySampler : register(s2);
Texture2D<float4> density : register(t0);
Texture2D<float4> sceneDepth : register(t1);
Texture2D<float4> atlas : register(t2);

float4 main(Input input) : SV_Target
{
    float depth = abs(sceneDepth.SampleLevel(pointClamp, saturate(input.uv) * F[8].xy, 0).x);
    float2 at = input.uv - F[3].xy;
    float4 h = at.x * V[60] + at.y * V[61] + (1.0 / depth) * V[62] + V[63];
    float3 p = h.xyz / h.w, light = Transform(p, 1);
    bool nearMap = all(Inside(light, 17) > 0);
    if (!nearMap && !all(Inside(light, 10) > 0))
        discard;
    float3 map = nearMap ? Transform(p, 13) : Transform(p, 6);
    float front = atlas.SampleLevel(depthSampler, map.xy, 0).x;
    [branch] if (map.z < front)
        return float4(0, 0, 0, 0);
    float2 amount = density.SampleLevel(densitySampler, map.xy, 0).xy;
    float value = saturate(saturate(map.z - front) * (G[12].z + G[12].z) - 1.0) * (amount.y - amount.x) + amount.x;
    float fade = 1.0 - saturate((depth * V[70].x - G[91].x * 0.9) / (G[91].x * 0.1));
    return float4(fade * value, 0, 0, 0);
}

#else

SamplerComparisonState compare : register(s1);
Texture2D<float4> sceneDepth : register(t0);
Texture2D<float4> atlas : register(t1);

float3 World(Input input)
{
    float2 uv = saturate(input.uv) * F[8].xy;
    return input.ray * (abs(sceneDepth.SampleLevel(pointClamp, uv, 0).x) * V[70].x) + V[65].xyz;
}

#if STAGE == 18

float4 main(Input input) : SV_Target
{
    float3 p = World(input), light = Transform(p, 1), edge = Inside(light, 13);
    bool nearMap = all(Inside(light, 20) > 0);
    if (!nearMap && !all(edge > 0))
        discard;
    float3 map = nearMap ? Transform(p, 16) : Transform(p, 9), away = G[7].xyz - light;
    float fade = (1.0 - Nearest(saturate(edge * (1.0 / 7.0)))) * saturate(dot(away * float3(0.05, 0.05, 0.005), away));
    float lit = atlas.SampleCmpLevelZero(compare, saturate(G[5].xy * float2(-0.6, -0.6) + map.xy), map.z)
              + atlas.SampleCmpLevelZero(compare, saturate(G[5].xy * float2(0.6, 0.0) + map.xy), map.z)
              + atlas.SampleCmpLevelZero(compare, saturate(G[5].xy * float2(0.0, 0.6) + map.xy), map.z);
    lit *= 1.0 / 3.0;
    return float4(1.0 - (fade * (1.0 - lit) + lit), 0, 0, 0);
}

#else

// Linear 0..1 ramp over the last metres of a box; eased once after cascade selection.
float Ramp(float3 edge, float perMetre)
{
    return 1.0 - Nearest(saturate(edge * perMetre));
}

float BoxRamp(float3 edge, uint halfRow, float share, float most)
{
    return Ramp(edge, 1.0 / min(max(max(G[halfRow].x, G[halfRow].y) * share, BLEND_MIN), most));
}

// C2 quintic smootherstep (zero Mach-band kink at 0 and 1).
float Quintic(float t)
{
    return t * t * t * (t * (t * 6.0 - 15.0) + 10.0);
}

// Largest receiver bias in light depth. The proxy's maps range from 3 mm to 40 cm per texel, and a cap far below
// a texel lets lit armour shadow itself in stripes that crawl when the map or the vehicle moves.
float BiasLimit(uint map, float2 texel)
{
    if (SCALED_TEXEL < texel.x)
        return STOCK_BIAS_LIMIT;
    uint row = 9 + 7 * map;
    float3 across = float3(G[row].x, G[row + 1].x, G[row + 2].x);  // texture width per metre
    float3 along = float3(G[row].z, G[row + 1].z, G[row + 2].z);   // light depth per metre
    float metres = min(BIAS_TEXELS * texel.x * rsqrt(dot(across, across)), BIAS_MAX_METRES);
    return max(BIAS_LIMIT, metres * sqrt(dot(along, along)));
}

// shadow_kernel._pcf and _receiver_slope: the 4x4 box filter, its receiver bias and its edge sharpening.
float Filter(float2 at, float depth, float2 atX, float2 atY, float depthX, float depthY, uint map, float2 texel)
{
    float det = -atX.y * atY.x + atX.x * atY.y;
    float2 slope = float2(MAD(-atX.y, depthY, depthX * atY.y), MAD(-depthX, atY.x, atX.x * depthY)) / det;
    depth -= min((abs(slope.x) + abs(slope.y)) * SLOPE_BIAS, BiasLimit(map, texel));
    float sharpen = min(max(MAD(rsqrt(abs(det)), SHARPNESS, -1.0), 0.0), SHARPEN_PASSES);
    at -= 0.5;
    float2 cell = floor(at), f = at - cell;
    float4 weight = MAD(f.xyxy, float4(-1, -1, 1, 1), float4(2, 2, 1, 1));
    float4 tap = (float4(1, 1, -1, -1) / weight + cell.xyxy + float4(-0.5, -0.5, 2.5, 2.5)) * texel.xyxy;
    float4 bounds = G[49 + map] + float4(-BOUNDS_MARGIN, BOUNDS_MARGIN);
    tap = min(max(tap, bounds.xyxy), bounds.zwzw);
    float top = atlas.SampleCmpLevelZero(compare, tap.xy, depth) * weight.x;
    top += atlas.SampleCmpLevelZero(compare, tap.zy, depth) * weight.z;
    float bottom = atlas.SampleCmpLevelZero(compare, tap.xw, depth) * weight.x;
    bottom += atlas.SampleCmpLevelZero(compare, tap.zw, depth) * weight.z;
    float lit = MAD(bottom, weight.w, top * weight.y) * (1.0 / 9.0);
    float once = min(sharpen, 1.0), twice = sharpen - once;
    float eased = saturate(MAD(MAD(-lit, lit, lit) * once, MAD(lit, 2.0, -1.0), lit));
    return saturate(MAD(MAD(-eased, eased, eased) * twice, MAD(eased, 2.0, -1.0), eased));
}

float4 main(Input input) : SV_Target
{
    float3 p = World(input), light = Transform(p, 1);
    float3 farEdge = Inside(light, 13), middleEdge = Inside(light, 20), nearEdge = Inside(light, 27);
    bool inFar = all(farEdge > 0), inMiddle = all(middleEdge > 0), inNear = all(nearEdge > 0);
    if (!inFar && !inMiddle && !inNear)
        discard;

    // The sharpest map that holds this point, and the next one to blend into near its border (-1: none).
    float farT = inFar ? Ramp(farEdge, 1.0 / 7.0) : 0.0, blendT = farT;
    int map = 0, next = farT > 0 ? -1 : 0;
    if (inMiddle)
    {
        blendT = BoxRamp(middleEdge, 22, MIDDLE_SHARE, MIDDLE_MAX);
        next = blendT > 0 ? (inFar ? 0 : -1) : 1;
        map = 1;
    }
    if (inNear)
    {
        blendT = BoxRamp(nearEdge, 29, NEAR_SHARE, NEAR_MAX);
        next = blendT > 0 ? (inMiddle ? 1 : inFar ? 0 : -1) : 2;
        map = 2;
    }
    float3 away = G[7].xyz - light;
    float blend = next >= 0 ? saturate(dot(away * float3(0.05, 0.05, 0.005), away)) * Quintic(blendT) : 0.0;
    next = next >= 0 ? next : map;

    float2 size;
    atlas.GetDimensions(size.x, size.y);
    float2 texel = 1.0 / size;
    float3 first = Transform(p, 9 + 7 * map), second = Transform(p, 9 + 7 * next);
    float2 at = first.xy / texel, nextAt = second.xy / texel;
    float lit = Filter(at, first.z, ddx(at), ddy(at), ddx(first.z), ddy(first.z), map, texel);
    float2 nextX = ddx(nextAt), nextY = ddy(nextAt);   // derivatives come before the branch
    float depthX = ddx(second.z), depthY = ddy(second.z);
    float other = 1.0;
    [branch] if (blend > 0)
        other = Filter(nextAt, second.z, nextX, nextY, depthX, depthY, next, texel);
    lit += blend * (other - lit);
    float farDistFade = saturate((dot(away, away) - G[7].w * 0.94) / max(G[7].w * 0.06, 1e-6));
    lit += farDistFade > 0.0 ? (1.0 - lit) * Quintic(farT) * farDistFade : 0.0;
    return float4(1.0 - lit, 0, 0, 0);
}

#endif
#endif
