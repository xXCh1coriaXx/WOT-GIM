#include "ssr_v34_receiver.hlsli"

Texture2D<float4> hitMap : register(t11);
float4 main(float4 p : SV_Position) : SV_Target {
    return blended(int2(p.xy), hitMap[int2(p.xy)]);
}

#ifndef MERGE_PS_ONLY
// tile lists the 16x16 half-res tiles that hold water. packet and receivers run on those alone, through indirect
// dispatches: elsewhere both would write zero, which the proxy clears their targets to.
Buffer<uint> waterTiles : register(t12);  // x | y << 16
uint2 waterTile(uint i) { return uint2(waterTiles[i] & 0xffff, waterTiles[i] >> 16); }

// Issued right after crossings, runs beside water cube draws. Four groups per water tile.
RWTexture2D<float4> hitOut : register(u0);
[numthreads(8, 8, 1)]
void receivers(uint3 group : SV_GroupID, uint3 local : SV_GroupThreadID) {
    uint2 id = waterTile(group.x >> 2) * 16 + uint2(group.x & 1, (group.x >> 1) & 1) * 8 + local.xy;
    if (all(id < uint2(halfSize.xy))) {
        hitOut[id] = seek(int2(id));
    }
}

// Reciprocal depth of nearest and farthest occluder per 16x16 half-res tile (32x32 full-res).
// Dynamic dimensions via halfSize / tileDims.
RWTexture2D<float2> tileOut : register(u0);
RWBuffer<uint> waterTilesOut : register(u1);
RWByteAddressBuffer waterArgs : register(u2);  // indirect arguments of packet, then of receivers
groupshared float2 bounds[64];
groupshared uint anyWater;
float2 widen(float2 a, float2 b) { return float2(max(a.x, b.x), min(a.y, b.y)); }
bool isWater(int2 h) { return halfDepth[clamp(h, int2(0, 0), int2(halfSize.xy) - 1)] < 0; }

[numthreads(8, 8, 1)]
void tile(uint3 group : SV_GroupID, uint3 id : SV_GroupThreadID, uint lane : SV_GroupIndex) {
    int2 b = int2(group.xy) * 16 + int2(id.xy) * 2;
    float2 z = float2(0.0, 1e9);
    bool water = false;
    if (!lane) anyWater = 0;
    GroupMemoryBarrierWithGroupSync();
    [unroll] for (int y = 0; y < 2; y++)
        [unroll] for (int x = 0; x < 2; x++) {
            z = widen(z, rcp(occluder(b + int2(x, y))));
            water = water || isWater(b + int2(x, y));
        }
    bounds[lane] = z;
    if (water) InterlockedOr(anyWater, 1);
    GroupMemoryBarrierWithGroupSync();
    if (lane < 8) {
        [unroll] for (int i = 1; i < 8; i++) bounds[lane] = widen(bounds[lane], bounds[lane + 8 * i]);
    }
    GroupMemoryBarrierWithGroupSync();
    if (!lane) {
        [unroll] for (int i = 1; i < 8; i++) bounds[0] = widen(bounds[0], bounds[i]);
        if (all(group.xy < uint2(tileDims.xy))) {
            tileOut[group.xy] = bounds[0];
            if (anyWater) {
                uint slot, unused;
                waterArgs.InterlockedAdd(0, 1, slot);
                waterArgs.InterlockedAdd(12, 4, unused);
                waterTilesOut[slot] = group.x | group.y << 16;
            }
        }
    }
}

[numthreads(4, 4, 1)]
void coarse(uint3 id : SV_DispatchThreadID) {
    if (any(id.xy >= uint2(tileDims.zw))) return;
    int2 lim = int2(tileDims.xy);
    float2 z = float2(0.0, 1e9);
    [unroll] for (int y = 0; y < 4; y++)
        [unroll] for (int x = 0; x < 4; x++) {
            int2 p = int2(id.xy) * 4 + int2(x, y);
            if (all(p < lim)) z = widen(z, tiles[p]);
        }
    tileOut[id.xy] = z;
}

RWTexture2D<unorm float4> crossingOut : register(u0);
[numthreads(8, 8, 1)]
void packet(uint3 group : SV_GroupID, uint3 local : SV_GroupThreadID) {
    uint2 id = waterTile(group.x) * 8 + local.xy;
    int2 b = int2(id) * 2;
    if (any(b >= int2(halfSize.xy))) return;
    int2 maxH = int2(halfSize.xy) - 1;
    float4 found = 0;
    float4 z = float4(halfDepth[b], halfDepth[min(b + int2(1, 1), maxH)],
                      halfDepth[min(b + int2(1, 0), maxH)], halfDepth[min(b + int2(0, 1), maxH)]);
    [branch] if (any(z < 0)) {
        float4 a = float4(ssrMap[b].w, ssrMap[min(b + int2(1, 1), maxH)].w,
                          ssrMap[min(b + int2(1, 0), maxH)].w, ssrMap[min(b + int2(0, 1), maxH)].w);
        bool4 open = (z < 0) & (a < ALPHA_SKIP);
        int i = open.x ? 0 : open.y ? 1 : open.z ? 2 : 3;
        int2 p = min(b + (i == 0 ? int2(0, 0) : i == 1 ? int2(1, 1) : i == 2 ? int2(1, 0) : int2(0, 1)), maxH);
        Ray r;
        [branch] if (any(open) && fade(p) > a[i] + 0.02 && begin(p, -z[i] * eyeFar.w, r)) {
            found = screened(r, march(r));
        }
    }
    crossingOut[id] = found;
}
#endif
