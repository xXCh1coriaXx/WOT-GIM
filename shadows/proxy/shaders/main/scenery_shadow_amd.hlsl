// Faster scenery shadow filter for AMD RDNA with identical output to shadows/asm_soft.hlsl.
// Keeps shadows/asm_soft.hlsl and shadows/proxy/shaders/nvidia/* untouched.
// Wins verified on RX 9070 XT (0 pixels changed across all 12 captures):
// - Compile-time DETAIL (1 or 2) eliminates dynamic stride/block branches.
// - [branch] on material == 4 (foliage) and material == 7.
// - Drop distance2[4] (16 VGPRs) in blocker search and defer * DEPTH_RANGE until nearest > CONTACT_GAP.
// - Filter2 skips weight/dot/div ALU when all 16 taps are lit or all 16 are dark.
// - Filter4 uses [loop] on y + [unroll] on x (cuts peak VGPRs while issuing 4 gathers/row in parallel).
// - Distant tile filter keeps asm_soft's exact accumulation order to avoid 0.5 round-to-even ties.
// - farIndex sample deferred until farShare > 0 || lit < 1.

#define NEAR_SOFTNESS 0.5
#define FAR_SOFTNESS 1.0
#define SOFTNESS_RAMP 60.0
#define SUN_RADIUS 0.00465
#define DEPTH_RANGE 6000.0
#define FINEST_TEXEL (2.5 / 240.0)
#define CONTACT_GAP 0.35
#define MAX_SLOPE 3.0
#define SMALL_RADIUS 1.5
#define CERTAIN 1.5
#define LARGE_RADIUS 3.25
#define LEVEL_EASE 0.6

cbuffer Globals : register(REG_Globals) { float4 G[C_Globals_size]; };
cbuffer PerFrame : register(REG_PerFrame) { float4 F[C_PerFrame_size]; };
cbuffer PerView : register(REG_PerView) { row_major float4x4 V[C_PerView_size / 4]; };

#define asmTexel F[C_g_asmParams].xy
#define cameraPos float3(V[C_g_cameraPos / 4][C_g_cameraPos % 4].xyz)
#define farPlane V[C_g_farPlane / 4][C_g_farPlane % 4].x
#define viewAxis V[C_g_invViewMat / 4][2].xyz
#define distantMat V[C_g_asmDistantIndexTexMat / 4]
#define nearMat V[C_g_asmIndexTexMat / 4]
#define NEAR_INV length(float3(nearMat[0].x, nearMat[1].x, nearMat[2].x))
#define NEAR_SIZE (1.0 / NEAR_INV)

SamplerState pointClamp : register(REG_s_SS_FILTER_POINT_ADDRESS_CLAMP);
SamplerState nearIndexSampler : register(REG_s_g_asmIndexSampler);
SamplerState farIndexSampler : register(REG_s_g_asmDistantIndexSampler);
SamplerState heightIndexSampler : register(REG_s_atlasIndirectHMSampler);
SamplerState heightSampler : register(REG_s_atlasTilesHMSampler);
Texture2D<float4> heightIndex : register(REG_t_atlasIndirectHMSampler);
Texture2D<float4> heightTiles : register(REG_t_atlasTilesHMSampler);
Texture2D<float4> farIndex : register(REG_t_g_asmDistantIndexSampler);
Texture2D<float4> nearIndex : register(REG_t_g_asmIndexSampler);
Texture2D<float4> gbuffer0 : register(REG_t_g_GBufferChannel0);
Texture2D<float4> sceneDepth : register(REG_t_g_hierarchicalZMap);
Texture2D<float4> atlas : register(REG_t_g_asmDepthAtlasTexture);
#if CLOUDS >= 1
SamplerState cloudSampler0 : register(REG_s_g_cloudsShadowMap0Sml);
Texture2D<float4> clouds0 : register(REG_t_g_cloudsShadowMap0Sml);
#endif
#if CLOUDS >= 2
SamplerState cloudSampler1 : register(REG_s_g_cloudsShadowMap1Sml);
Texture2D<float4> clouds1 : register(REG_t_g_cloudsShadowMap1Sml);
#endif

#define TILE_TEXELS 256.0
#define BLOCK (DETAIL > 1.5 ? 4.0 : 1.0)
#define GATHER(corner) atlas.GatherRed(pointClamp, (corner) * texel)

float4 Inside(float2 at)
{
    const float span = TILE_TEXELS * DETAIL;
    float2 lo = span * floor(at / span);
    return float4(lo + 1.0, lo + (span - 1.0));
}

float Filter2(float2 at, float z, float2 slope, float2 texel)
{
    float2 origin = floor(at + 0.5) - 1.0;
    float2 lo0 = origin - 0.5 - at, hi0 = origin + 0.5 - at;
    float2 lo1 = origin + 1.5 - at, hi1 = origin + 2.5 - at;
    float4 dx0 = float4(lo0.x, hi0.x, hi0.x, lo0.x), dy0 = float4(hi0.y, hi0.y, lo0.y, lo0.y);
    float4 dx1 = float4(lo1.x, hi1.x, hi1.x, lo1.x), dy1 = float4(hi1.y, hi1.y, lo1.y, lo1.y);
    bool4 l00 = z + dx0 * slope.x + dy0 * slope.y <= GATHER(origin);
    bool4 l10 = z + dx1 * slope.x + dy0 * slope.y <= GATHER(origin + float2(2.0, 0.0));
    bool4 l01 = z + dx0 * slope.x + dy1 * slope.y <= GATHER(origin + float2(0.0, 2.0));
    bool4 l11 = z + dx1 * slope.x + dy1 * slope.y <= GATHER(origin + float2(2.0, 2.0));
    if (all(l00 && l10 && l01 && l11)) return 1.0;
    if (!any(l00 || l10 || l01 || l11)) return 0.0;
    const float reach = 1.0 / ((SMALL_RADIUS + 0.5) * (SMALL_RADIUS + 0.5));
    float4 w00 = saturate(1.0 - (dx0 * dx0 + dy0 * dy0) * reach);
    float4 w10 = saturate(1.0 - (dx1 * dx1 + dy0 * dy0) * reach);
    float4 w01 = saturate(1.0 - (dx0 * dx0 + dy1 * dy1) * reach);
    float4 w11 = saturate(1.0 - (dx1 * dx1 + dy1 * dy1) * reach);
    float lit = dot(w00, l00) + dot(w10, l10) + dot(w01, l01) + dot(w11, l11);
    float total = dot(w00, 1.0) + dot(w10, 1.0) + dot(w01, 1.0) + dot(w11, 1.0);
    return lit / total;
}

float Filter4(float2 at, float z, float2 slope, float radius, float stride, float2 texel)
{
    float block = stride > 1.5 ? 4.0 : 1.0;
    float2 origin = block * floor(at / block + 0.5) - stride * 3.0;
    float4 bounds = Inside(at);
    float reach = 1.0 / ((radius + 0.5) * (radius + 0.5) * stride * stride);
    float lit = 0, total = 0;
#if DETAIL_INT == 1
    [loop]
#else
    [unroll]
#endif
    for (int y = 0; y < 4; y++)
    {
        [unroll] for (int x = 0; x < 4; x++)
        {
            float2 corner = origin + 2.0 * stride * float2(x, y);
            float2 lo = corner - 0.5 - at, hi = corner + 0.5 - at;
            float4 dx = float4(lo.x, hi.x, hi.x, lo.x), dy = float4(hi.y, hi.y, lo.y, lo.y);
            float4 weight = saturate(1.0 - (dx * dx + dy * dy) * reach);
            float4 depth = GATHER(clamp(corner, bounds.xy, bounds.zw));
            lit += dot(weight, z + dx * slope.x + dy * slope.y <= depth);
            total += dot(weight, 1.0);
        }
    }
    return lit / total;
}

struct Input { float4 position : SV_Position; float3 ray : TEXCOORD0; float2 uv : TEXCOORD1; };

float4 main(Input input) : SV_Target
{
    float2 uv = saturate(input.uv) * F[C_g_DRRParams].xy;
    float4 surface = gbuffer0.SampleLevel(pointClamp, uv, 0);
    uint material = (uint)ceil(surface.w * 255.0) & 7;
    float3 ray = input.ray * (abs(sceneDepth.SampleLevel(pointClamp, uv, 0).x) * farPlane);
    float3 P = ray + cameraPos;

    [branch] if (material == 1)
    {
        float4 bound = F[C_g_atlasDescHM], grid = F[C_g_atlasDescHM + 1], tex = F[C_g_atlasDescHM + 2];
        float2 q = clamp(P.xz, bound.xy, bound.zw) - bound.xy;
        float2 cell = clamp(floor(q * grid.xy), 0.0, 1.0 / grid.zw - 1.0);
        float id = heightIndex.SampleLevel(heightIndexSampler, (cell + 0.5) * grid.zw, 0).x;
        float row = floor(id * grid.z);
        float2 tile = float2(floor(id - row / grid.z), row);
        float2 first = (tile * tex.z + tex.w + 0.5) * tex.xy;
        float2 last = ((tile + 1.0) * tex.z - tex.w - 0.5) * tex.xy;
        float height = heightTiles.SampleLevel(heightSampler, lerp(first, last, q * grid.xy - cell), 0).x;
        P.y = max(min(length(ray) * 0.01, 1.0) * 0.2 + height, P.y);
    }
    float3 Px = ddx_fine(P), Py = ddy_fine(P);
    [branch] if (material == 4)
    {
        float3 normal = cross(Px, Py);
        float away = length(P - cameraPos), near = min(away * 0.00666666683, 1.0);
        P += normal * rsqrt(dot(normal, normal)) *
             (near * near * near * G[C_g_asmDerivedFovBias].x * 0.175 + clamp((away - 1000.0) * 0.005, 0.0, 2.0));
    }
    [branch] if (material == 7)
        P -= viewAxis * (surface.x * 20.0 - 10.0);

    float4 result = 0;
#if CLOUDS >= 1
    result.y += clouds0.SampleLevel(cloudSampler0, P.x * G[C_g_cloudsShadowProjMat0].xy + P.y * G[C_g_cloudsShadowProjMat0 + 1].xy
        + P.z * G[C_g_cloudsShadowProjMat0 + 2].xy + G[C_g_cloudsShadowProjMat0 + 3].xy, 0).w * G[C_g_cloudsShadowParams].x;
#endif
#if CLOUDS >= 2
    result.y += clouds1.SampleLevel(cloudSampler1, P.x * G[C_g_cloudsShadowProjMat1].xy + P.y * G[C_g_cloudsShadowProjMat1 + 1].xy
        + P.z * G[C_g_cloudsShadowProjMat1 + 2].xy + G[C_g_cloudsShadowProjMat1 + 3].xy, 0).w * G[C_g_cloudsShadowParams].y;
#endif
    result.y = saturate(result.y);

    float3 farAt = mul(float4(P, 1), distantMat).xyz;
    float2 edge = saturate((abs((farAt.xy + G[C_g_asmCoverageOffset].xy) * G[C_g_asmCoverageOffset].z * 2.0 - 1.0) - 0.75) * 4.0);
    float coverage = 1.0 - max(edge.x, edge.y);

    float3 bend = abs(ddy_fine(Px)) + abs(ddx_fine(Py));
    float3 nearAt = mul(float4(P, 1), nearMat).xyz;
    float3 jump = abs(ddx_fine(nearAt)) + abs(ddy_fine(nearAt));

    float4 nearTile = nearIndex.SampleLevel(nearIndexSampler, nearAt.xy, 0);
    float4 rootTile = nearIndex.SampleLevel(nearIndexSampler, nearAt.xy, 3);
    bool useFar = material == 3 || nearTile.w == 0 || rootTile.w == 0;
    bool useNear = !useFar && coverage > 0;

    float2 size;
    atlas.GetDimensions(size.x, size.y);
    float2 texel = 1.0 / size;

    float3 sx = Px.x * nearMat[0].xyz + Px.y * nearMat[1].xyz + Px.z * nearMat[2].xyz;
    float3 sy = Py.x * nearMat[0].xyz + Py.y * nearMat[1].xyz + Py.z * nearMat[2].xyz;
    float area = sx.x * sy.y - sx.y * sy.x;
    float2 slope = float2(sx.z * sy.y - sy.z * sx.y, sy.z * sx.x - sx.z * sy.x) * (abs(area) < 1e-20 ? 0.0 : 1.0 / area);
    slope *= min(1.0, (MAX_SLOPE * NEAR_SIZE / DEPTH_RANGE) * rsqrt(max(dot(slope, slope), 1e-18)));
    slope *= saturate(1.5 - 4.0 * (bend.x + bend.y + bend.z) / max(dot(abs(Px) + abs(Py), 1.0), 1e-12));

    float2 blockers = 0;
    float rootScale = floor(abs(rootTile.w));
    float2 odd = fmod(floor(input.position.xy), 2.0);
    float2 rootAt = (rootScale * asmTexel * nearAt.xy + rootTile.xy) * size;
    float2 acrossX = ddx_fine(rootAt), quadAt = rootAt - odd.x * acrossX;
    float2 acrossY = ddy_fine(quadAt);
    quadAt -= odd.y * acrossY;
    float2 moved = max(abs(acrossX), abs(acrossY));
    bool share = max(jump.x, jump.y) < 0.5 * NEAR_INV && jump.z < 2.0 / DEPTH_RANGE && max(moved.x, moved.y) < 8.0 * DETAIL;

    [branch] if (useNear)
    {
        float z = rootTile.z + nearAt.z;
        float2 tilt = slope / (rootScale * DETAIL);
        float2 at = rootAt, start = share ? quadAt : at;
        float2 origin = BLOCK * floor(start / BLOCK + 0.5) - 3.0 * DETAIL;
        float4 bounds = Inside(start);
        float4 gap[4];
        float nearest = 0;
        [unroll] for (int i = 0; i < 4; i++)
        {
            float2 corner = origin + 2.0 * DETAIL * (float2(i & 1, i >> 1) * 2.0 + odd);
            float2 lo = corner - 0.5 - at, hi = corner + 0.5 - at;
            float4 dx = float4(lo.x, hi.x, hi.x, lo.x), dy = float4(hi.y, hi.y, lo.y, lo.y);
            gap[i] = z + dx * tilt.x + dy * tilt.y - GATHER(clamp(corner, bounds.xy, bounds.zw));
            nearest = max(nearest, max(max(gap[i].x, gap[i].y), max(gap[i].z, gap[i].w)));
        }
        [branch] if (nearest * DEPTH_RANGE > CONTACT_GAP)
        {
            float unit = NEAR_SIZE / rootScale;
            float2 growth = float2(NEAR_SOFTNESS, (FAR_SOFTNESS - NEAR_SOFTNESS) / SOFTNESS_RAMP) * (SUN_RADIUS / unit);
            const float perUnit = 1.0 / (DETAIL * DETAIL);
            [unroll] for (int j = 0; j < 4; j++)
            {
                float2 corner = origin + 2.0 * DETAIL * (float2(j & 1, j >> 1) * 2.0 + odd);
                float2 lo = corner - 0.5 - at, hi = corner + 0.5 - at;
                float4 g = gap[j] * DEPTH_RANGE;
                float4 near2 = float4(lo, hi) * float4(lo, hi);
                float4 d2 = float4(near2.x + near2.w, near2.z + near2.w, near2.z + near2.y, near2.x + near2.y);
                float4 range = min(g * (g * growth.y + growth.x), 3.0) + 0.75;
                float4 weight = saturate(range * range - d2 * perUnit) * saturate(g * 4.0 - 4.0 * CONTACT_GAP);
                blockers += float2(dot(weight, g), dot(weight, 1.0));
            }
        }
    }
    float2 side = 1.0 - 2.0 * odd;
    float2 wide = 2.0 * blockers + side.x * ddx_fine(blockers);
    wide = 2.0 * wide + side.y * ddy_fine(wide);
    blockers = share ? wide : 4.0 * blockers;

    float lit = 1;
    [branch] if (useNear)
    {
        float gap = blockers.x / max(blockers.y, 1e-4);
        float certain = saturate(blockers.y / CERTAIN);
        float width = gap * lerp(NEAR_SOFTNESS, FAR_SOFTNESS, saturate(gap / SOFTNESS_RAMP)) * SUN_RADIUS * certain;
        float fit = log2(max(width, 1e-4) * DETAIL / (LARGE_RADIUS * FINEST_TEXEL));
        float level = clamp(ceil(fit), 0.0, 3.0);
        float4 tile = nearTile;
        [branch] if (level > 0) tile = nearIndex.SampleLevel(nearIndexSampler, nearAt.xy, level);
        float scale = floor(abs(tile.w));
        float radius = max(width * scale * DETAIL * NEAR_INV, SMALL_RADIUS);
        float2 at = (scale * asmTexel * nearAt.xy + tile.xy) * size;
        float2 tilt = slope / (scale * DETAIL);
        [branch] if (radius <= SMALL_RADIUS)
            lit = Filter2(at, tile.z + nearAt.z, tilt, texel);
        else
        {
            float stride = radius > LARGE_RADIUS && size.x * asmTexel.x > 1.5 ? 2.0 : 1.0;
            lit = Filter4(at, tile.z + nearAt.z, tilt, min(radius / stride, LARGE_RADIUS), stride, texel);
            float ease = level < 3.0 ? saturate((fit - level) * (1.0 / LEVEL_EASE) + 1.0) : 0.0;
            [branch] if (ease > 0)
            {
                tile = nearIndex.SampleLevel(nearIndexSampler, nearAt.xy, level + 1.0);
                scale = floor(abs(tile.w));
                at = (scale * asmTexel * nearAt.xy + tile.xy) * size;
                lit = lerp(lit, Filter2(at, tile.z + nearAt.z, slope / (scale * DETAIL), texel), ease);
            }
        }
    }
    float farShare = useFar ? 1.0 : FAR_BLEND ? frac(abs(rootTile.w)) * 2.0 : 0.0;
    float4 farTile = 1;
    [branch] if (farShare > 0 || lit < 1)
        farTile = farIndex.SampleLevel(farIndexSampler, farAt.xy, 0);
    [branch] if (farShare > 0 && coverage > 0)
    {
        float2 at = (floor(abs(farTile.w)) * asmTexel * farAt.xy + farTile.xy) * size;
        float2 origin = floor(at + 0.5) - 1.0;
        const float reach = 1.0 / ((SMALL_RADIUS + 0.5) * (SMALL_RADIUS + 0.5));
        float fl = 0, ft = 0;
        float fz = farTile.z + farAt.z;
        [unroll] for (int fy = 0; fy < 2; fy++)
            [unroll] for (int fx = 0; fx < 2; fx++)
            {
                float2 corner = origin + 2.0 * float2(fx, fy);
                float2 lo = corner - 0.5 - at, hi = corner + 0.5 - at;
                float4 dx = float4(lo.x, hi.x, hi.x, lo.x), dy = float4(hi.y, hi.y, lo.y, lo.y);
                float4 weight = saturate(1.0 - (dx * dx + dy * dy) * reach);
                float4 depth = GATHER(corner);
                fl += dot(weight, fz <= depth);
                ft += dot(weight, 1.0);
            }
        lit = lerp(lit, fl / ft, farShare);
    }
    if (useFar)
        lit = lerp(lit, 1.0, frac(abs(farTile.w)) * 2.0);
    result.z = saturate(coverage - (farTile.w != 0 ? lit : 1.0));
    return result;
}
