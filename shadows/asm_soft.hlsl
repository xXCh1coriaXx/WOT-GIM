// Scenery shadows that are sharp where they touch and soften with distance from the caster.
// asm_kernel.py compiles this for each stock variant; it supplies the registers (REG_*), the
// constant offsets (C_*) and CLOUDS (0-2 cloud layers) and FAR_BLEND (0/1).
//
// The game keeps scenery depth in an atlas of tiles. The near index covers NEAR_SIZE metres (160 m
// stock) with a quadtree: mip 0 finds the finest tile (down to 1 cm texels), mip 3 always finds the
// 20 m tile (8.3 cm).
// 1. Search the 20 m tile for blockers and average their height above the receiver.
// 2. That gives the penumbra width. Pick the quadtree level whose texels fit it.
// 3. Filter there, so a wide blur costs the same as a narrow one.
//
// Written for AMD RDNA: Gather4 reads four texels at the cost of one, the search is split over
// each 2x2 pixel quad, and the weights are plain multiply-adds.

#ifndef NEAR_SOFTNESS
#define NEAR_SOFTNESS 0.5      // share of the sun's real penumbra close to the caster
#endif
#ifndef FAR_SOFTNESS
#define FAR_SOFTNESS 1.0       // and SOFTNESS_RAMP metres or more behind it
#endif
#define SOFTNESS_RAMP 60.0
#define SUN_RADIUS 0.00465     // tangent of the sun's angular radius
#define DEPTH_RANGE 6000.0     // metres in one unit of shadow depth
#define FINEST_TEXEL (2.5 / 240.0)
#define CONTACT_GAP 0.35       // blockers nearer than this (metres) are the surface itself
#define MAX_SLOPE 3.0          // steepest receiver the wide filter follows
#define SMALL_RADIUS 1.5       // texels reached by the 4x4 filter, the sharpest one
#ifndef CERTAIN
#define CERTAIN 1.5            // blocker weight that gives the full blur; less fades in
#endif
#define LARGE_RADIUS 3.25      // and by the 8x8 one
#ifndef LEVEL_EASE
#define LEVEL_EASE 0.6         // share of a quadtree level spent fading to the next
#endif

cbuffer Globals : register(REG_Globals) { float4 G[C_Globals_size]; };
cbuffer PerFrame : register(REG_PerFrame) { float4 F[C_PerFrame_size]; };
cbuffer PerView : register(REG_PerView) { row_major float4x4 V[C_PerView_size / 4]; };

#define asmTexel F[C_g_asmParams].xy
#define cameraPos float3(V[C_g_cameraPos / 4][C_g_cameraPos % 4].xyz)
#define farPlane V[C_g_farPlane / 4][C_g_farPlane % 4].x
#define viewAxis V[C_g_invViewMat / 4][2].xyz
#define distantMat V[C_g_asmDistantIndexTexMat / 4]
#define nearMat V[C_g_asmIndexTexMat / 4]
// Metres covered by the near index, read from the engine: 160 stock, 320 with the wider near area
// of "Sharper building shadows". The matrix maps world metres to index UV, so its x column is 1/size.
#define NEAR_INV length(float3(nearMat[0].x, nearMat[1].x, nearMat[2].x))   // 1 / metres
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

#define TILE_TEXELS 256.0     // stock texels per atlas tile

#ifndef GATHER
#define GATHER(corner) atlas.GatherRed(pointClamp, (corner) * texel)
#endif

// Corners whose 2x2 reads stay inside the atlas tile that holds `at`: the next tile is some other place.
float4 Inside(float2 at, float detail)
{
    float span = TILE_TEXELS * detail;
    float2 lo = span * floor(at / span);
    return float4(lo + 1.0, lo + (span - 1.0));
}

// Weighted share of texels that see the sun. `at` is in texels, `slope` in depth per texel, `stride` skips
// texels on a doubled atlas when the 20 m tile would be too fine for the blur.
float Filter(const int size, float2 at, float z, float2 slope, float radius, float stride, float2 texel, float detail)
{
    float block = stride > 1.5 ? 4.0 : 1.0;
    float2 origin = block * floor(at / block + 0.5) - stride * (size - 1);
    // The 4x4 filter keeps within the tile's border, like the game's own; wider ones may not.
    float4 bounds = size > 2 ? Inside(at, detail) : float4(-1e9, -1e9, 1e9, 1e9);
    float reach = 1.0 / ((radius + 0.5) * (radius + 0.5) * stride * stride);
    float lit = 0, total = 0;
    [unroll] for (int y = 0; y < size; y++)
        [unroll] for (int x = 0; x < size; x++)
        {
            float2 corner = origin + 2.0 * stride * float2(x, y);
            float2 lo = corner - 0.5 - at, hi = corner + 0.5 - at;
            float4 dx = float4(lo.x, hi.x, hi.x, lo.x), dy = float4(hi.y, hi.y, lo.y, lo.y);
            float4 weight = saturate(1.0 - (dx * dx + dy * dy) * reach);
            float4 depth = GATHER(clamp(corner, bounds.xy, bounds.zw));
            lit += dot(weight, z + dx * slope.x + dy * slope.y <= depth);
            total += dot(weight, 1.0);
        }
    return lit / total;
}

#ifdef HIGHEST_DEPTH
// The proxy's build for NVIDIA cards (shadows/proxy/scenery_shadow.h) also gets the highest depth of the atlas around each
// place, from shaders/nvidia/scenery_shadow_highest.hlsl. True if no filter below can find light in this tile.
Texture2D<float> highestDepth : register(HIGHEST_DEPTH);
bool Dark(float4 tile, float3 nearAt, float2 size, float2 toTexels, float detail)
{
    float scale = floor(abs(tile.w));
    float2 at = (scale * asmTexel * nearAt.xy + tile.xy) * size;
    float block = detail > 1.5 ? 4.0 : 1.0;
    float2 first = max(block * floor(at / block + 0.5) - 3.0 * detail - 1.0, Inside(at, detail).xy - 1.0);
    // The steepest slope any receiver has here. Its own slope would do, but one more use of it changes how the driver
    // rounds it, and with that a few pixels.
    float tilt = 1.42 * MAX_SLOPE * NEAR_SIZE / (DEPTH_RANGE * scale * min(toTexels.x, toTexels.y));
    float highest = highestDepth.Load(int3(first / (4.0 * max(1.0, round(detail))), 0));
    return highest < tile.z + nearAt.z - (0.5 * block + 3.0 * detail + 0.5) * tilt - 1e-6;
}
#endif

struct Input { float4 position : SV_Position; float3 ray : TEXCOORD0; float2 uv : TEXCOORD1; };

float4 main(Input input) : SV_Target
{
    float2 uv = saturate(input.uv) * F[C_g_DRRParams].xy;
    float4 surface = gbuffer0.SampleLevel(pointClamp, uv, 0);
    uint material = (uint)ceil(surface.w * 255.0) & 7;
    float3 ray = input.ray * (abs(sceneDepth.SampleLevel(pointClamp, uv, 0).x) * farPlane);
    float3 P = ray + cameraPos;

    // Receiver position, exactly as the stock shader moves it for each material.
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
    if (material == 4)
    {
        float3 normal = cross(Px, Py);
        float away = length(P - cameraPos), near = min(away * 0.00666666683, 1.0);
        P += normal * rsqrt(dot(normal, normal)) *
             (near * near * near * G[C_g_asmDerivedFovBias].x * 0.175 + clamp((away - 1000.0) * 0.005, 0.0, 2.0));
    }
    if (material == 7)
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

    float3 farAt = mul(float4(P, 1), distantMat).xyz, nearAt = mul(float4(P, 1), nearMat).xyz;
    float4 farTile = farIndex.SampleLevel(farIndexSampler, farAt.xy, 0);
    float4 nearTile = nearIndex.SampleLevel(nearIndexSampler, nearAt.xy, 0);
    float4 rootTile = nearIndex.SampleLevel(nearIndexSampler, nearAt.xy, 3);
    float2 edge = saturate((abs((farAt.xy + G[C_g_asmCoverageOffset].xy) * G[C_g_asmCoverageOffset].z * 2.0 - 1.0) - 0.75) * 4.0);
    float coverage = 1.0 - max(edge.x, edge.y);
    bool useFar = material == 3 || nearTile.w == 0 || rootTile.w == 0;
    bool useNear = !useFar && coverage > 0;

    // The mod can double the atlas; tiles keep their place, texels halve.
    float2 size;
    atlas.GetDimensions(size.x, size.y);
    float2 texel = 1.0 / size;
    float detail = size.x * asmTexel.x;               // 1 stock, 2 doubled
    float2 toTexels = asmTexel * size;

    // Depth slope of the receiver on the light's plane, so a wide blur does not shade flat ground.
    float3 sx = Px.x * nearMat[0].xyz + Px.y * nearMat[1].xyz + Px.z * nearMat[2].xyz;
    float3 sy = Py.x * nearMat[0].xyz + Py.y * nearMat[1].xyz + Py.z * nearMat[2].xyz;
    float area = sx.x * sy.y - sx.y * sy.x;
    float2 slope = float2(sx.z * sy.y - sy.z * sx.y, sy.z * sx.x - sx.z * sy.x) * (abs(area) < 1e-20 ? 0.0 : 1.0 / area);
    slope *= min(1.0, (MAX_SLOPE * NEAR_SIZE / DEPTH_RANGE) * rsqrt(max(dot(slope, slope), 1e-18)));
    // A quad across a crease or a silhouette mixes two planes: follow neither.
    float3 bend = abs(ddy_fine(Px)) + abs(ddx_fine(Py));
    slope *= saturate(1.5 - 4.0 * (bend.x + bend.y + bend.z) / max(dot(abs(Px) + abs(Py), 1.0), 1e-12));

#ifdef HIGHEST_DEPTH
    // Dark at every level means dark whatever the search finds. The pixels of a quad share their blockers, so all four
    // must agree to leave the search out.
    bool dark = useNear && Dark(rootTile, nearAt, size, toTexels, detail);
    [branch] if (dark)
        dark = Dark(nearTile, nearAt, size, toTexels, detail) &&
               Dark(nearIndex.SampleLevel(nearIndexSampler, nearAt.xy, 1), nearAt, size, toTexels, detail) &&
               Dark(nearIndex.SampleLevel(nearIndexSampler, nearAt.xy, 2), nearAt, size, toTexels, detail);
    float agreed = dark;
    agreed -= abs(ddx_fine(agreed));
    agreed -= abs(ddy_fine(agreed));
    dark = agreed > 0.5;
    const bool filterNear = useNear && !dark;
#else
#define filterNear useNear
#endif

    // 1. Blockers: 8x8 texels of the 20 m tile. Each pixel of a quad reads a quarter, then they share.
    float2 blockers = 0;                              // summed gap, summed weight
    float rootScale = floor(abs(rootTile.w));
    float2 odd = fmod(floor(input.position.xy), 2.0);
    float2 rootAt = (rootScale * asmTexel * nearAt.xy + rootTile.xy) * size;
    // The pixels of a quad share what they find, so all four search from the top-left pixel's
    // texel; otherwise their quarters come from different 8x8 blocks and the texel grid shows as
    // dashed lines. Neighbours differ by far less than 2x, so these differences are exact and all
    // four get the same value. Neighbours on another surface or in another tile search alone.
    float2 acrossX = ddx_fine(rootAt), quadAt = rootAt - odd.x * acrossX;
    float2 acrossY = ddy_fine(quadAt);
    quadAt -= odd.y * acrossY;
    float3 jump = abs(ddx_fine(nearAt)) + abs(ddy_fine(nearAt));
    float2 moved = max(abs(acrossX), abs(acrossY));
    bool share = max(jump.x, jump.y) < 0.5 * NEAR_INV && jump.z < 2.0 / DEPTH_RANGE && max(moved.x, moved.y) < 8.0 * detail;
    [branch] if (filterNear)
    {
        float z = rootTile.z + nearAt.z;
        float2 tilt = slope / (rootScale * toTexels);
        float unit = NEAR_SIZE / rootScale;           // metres per stock texel
        float block = detail > 1.5 ? 4.0 : 1.0;
        float2 at = rootAt, start = share ? quadAt : at;
        float2 origin = block * floor(start / block + 0.5) - 3.0 * detail;
        float4 bounds = Inside(start, detail);
        float4 gap[4], distance2[4];
        float nearest = 0;
        [unroll] for (int i = 0; i < 4; i++)
        {
            float2 corner = origin + 2.0 * detail * (float2(i & 1, i >> 1) * 2.0 + odd);
            float2 lo = corner - 0.5 - at, hi = corner + 0.5 - at;
            float4 dx = float4(lo.x, hi.x, hi.x, lo.x), dy = float4(hi.y, hi.y, lo.y, lo.y);
            gap[i] = (z + dx * tilt.x + dy * tilt.y - GATHER(clamp(corner, bounds.xy, bounds.zw))) * DEPTH_RANGE;
            distance2[i] = float4(lo, hi);  // squared below, only where something blocks
            nearest = max(nearest, max(max(gap[i].x, gap[i].y), max(gap[i].z, gap[i].w)));
        }
        [branch] if (nearest > CONTACT_GAP)           // most of the screen stops here
        {
            float2 growth = float2(NEAR_SOFTNESS, (FAR_SOFTNESS - NEAR_SOFTNESS) / SOFTNESS_RAMP) * (SUN_RADIUS / unit);
            float perUnit = 1.0 / (detail * detail);
            [unroll] for (int j = 0; j < 4; j++)
            {
                float4 near2 = distance2[j] * distance2[j];
                distance2[j] = float4(near2.x + near2.w, near2.z + near2.w, near2.z + near2.y, near2.x + near2.y);
                // A blocker counts only if its own penumbra reaches this point.
                float4 range = min(gap[j] * (gap[j] * growth.y + growth.x), 3.0) + 0.75;
                float4 weight = saturate(range * range - distance2[j] * perUnit) * saturate(gap[j] * 4.0 - 4.0 * CONTACT_GAP);
                blockers += float2(dot(weight, gap[j]), dot(weight, 1.0));
            }
        }
    }
    float2 side = 1.0 - 2.0 * odd;
    float2 wide = 2.0 * blockers + side.x * ddx_fine(blockers);
    wide = 2.0 * wide + side.y * ddy_fine(wide);
    blockers = share ? wide : 4.0 * blockers;       // alone, a pixel read a quarter of them

    float lit = 1;
#ifdef HIGHEST_DEPTH
    lit = dark ? 0 : 1;
#endif
    [branch] if (filterNear)
    {
        // 2. Penumbra half-width in metres, and the level whose texels fit it.
        float gap = blockers.x / max(blockers.y, 1e-4);
        float certain = saturate(blockers.y / CERTAIN);
        float width = gap * lerp(NEAR_SOFTNESS, FAR_SOFTNESS, saturate(gap / SOFTNESS_RAMP)) * SUN_RADIUS * certain;
        float fit = log2(max(width, 1e-4) * detail / (LARGE_RADIUS * FINEST_TEXEL));
        float level = clamp(ceil(fit), 0.0, 3.0);
        float4 tile = nearTile;
        [branch] if (level > 0) tile = nearIndex.SampleLevel(nearIndexSampler, nearAt.xy, level);
        float scale = floor(abs(tile.w));
        float radius = max(width * scale * detail * NEAR_INV, SMALL_RADIUS);
        float2 at = (scale * asmTexel * nearAt.xy + tile.xy) * size;
        float2 tilt = slope / (scale * toTexels);
        // 3. Filter.
        [branch] if (radius <= SMALL_RADIUS)
            lit = Filter(2, at, tile.z + nearAt.z, tilt, SMALL_RADIUS, 1.0, texel, detail);
        else
        {
            float stride = radius > LARGE_RADIUS && detail > 1.5 ? 2.0 : 1.0;
            lit = Filter(4, at, tile.z + nearAt.z, tilt, min(radius / stride, LARGE_RADIUS), stride, texel, detail);
            // Ease into the next level before switching to it, or thin casters show a seam.
            float ease = level < 3.0 ? saturate((fit - level) * (1.0 / LEVEL_EASE) + 1.0) : 0.0;
            [branch] if (ease > 0)
            {
                tile = nearIndex.SampleLevel(nearIndexSampler, nearAt.xy, level + 1.0);
                scale = floor(abs(tile.w));
                at = (scale * asmTexel * nearAt.xy + tile.xy) * size;
                lit = lerp(lit, Filter(2, at, tile.z + nearAt.z, slope / (scale * toTexels), SMALL_RADIUS, 1.0, texel, detail), ease);
            }
        }
    }
    // Where the near tiles run out, the game fades to the distant ones.
    float farShare = useFar ? 1.0 : FAR_BLEND ? frac(abs(rootTile.w)) * 2.0 : 0.0;
    [branch] if (farShare > 0 && coverage > 0)
    {
        float2 at = (floor(abs(farTile.w)) * asmTexel * farAt.xy + farTile.xy) * size;
        float distant = Filter(2, at, farTile.z + farAt.z, 0, SMALL_RADIUS, 1.0, texel, detail);
        lit = lerp(lit, distant, farShare);
    }
    if (useFar)
        lit = lerp(lit, 1.0, frac(abs(farTile.w)) * 2.0);
    result.z = saturate(coverage - (farTile.w != 0 ? lit : 1.0));
    return result;
}
