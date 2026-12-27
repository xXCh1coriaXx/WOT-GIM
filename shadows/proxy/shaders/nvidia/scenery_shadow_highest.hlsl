// The highest depth in the 3x3 cells of the scenery atlas that start at each cell, kept within the atlas tile: every
// block the filter of asm_soft.hlsl can read from a texel of that cell. A cell is 4 texels, 8 on a doubled atlas.
// For scenery_shadow.cpp. Each group reads its 8x8 cells and the two rows and columns after them once.

cbuffer PerFrame : register(b1) { float4 F[26]; };
#define asmTexel F[25].xy  // g_asmParams

Texture2D<float4> atlas : register(t0);
Texture2D<float4> drawn : register(t1);  // above 0 where the game drew since the last time; one per 256 texels
SamplerState anySampler : register(s0);  // a gather only takes the address mode from it, and never reads past an edge here
RWTexture2D<unorm float> highest : register(u0);

groupshared float g_high[10 * 10];

// Is any part of this tile (in texels) new?
bool Drawn(uint2 start, uint tile)
{
    float sum = 0;
    [loop] for (uint y = 0; y < tile / 256; ++y)
        [loop] for (uint x = 0; x < tile / 256; ++x)
            sum += drawn.Load(uint3(start / tile * (tile / 256) + uint2(x, y), 0)).x;
    return sum > 0;
}

[numthreads(10, 10, 1)]
void cs_main(uint2 group : SV_GroupID, uint2 thread : SV_GroupThreadID, uint index : SV_GroupIndex)
{
    uint2 size;
    atlas.GetDimensions(size.x, size.y);
    const uint detail = max(1, (uint)round(size.x * asmTexel.x));
    const uint cell = 4 * detail, tile = 256 * detail;
    const uint2 start = group * 8 * cell;
    const uint2 first = start + thread * cell;
    const bool stale = all(start < size) && Drawn(start, tile);
    float high = 0;
    [branch] if (stale && all(first / tile == start / tile))
    {
        [loop] for (uint y = 1; y < cell; y += 2)
            [loop] for (uint x = 1; x < cell; x += 2)
            {
                const float4 depth = atlas.GatherRed(anySampler, float2(first + uint2(x, y)) / size);
                high = max(high, max(max(depth.x, depth.y), max(depth.z, depth.w)));
            }
    }
    g_high[index] = high;
    GroupMemoryBarrierWithGroupSync();
    if (!stale || any(thread >= 8)) return;
    high = 0;
    [unroll] for (uint i = 0; i < 9; ++i) high = max(high, g_high[index + i / 3 * 10 + i % 3]);
    highest[first / cell] = high;
}

// Marks what a draw into the atlas touches. The game also redraws small parts of a tile.
RWTexture2D<unorm float> marks : register(u0);
void ps_drawn(float4 pos : SV_Position) { marks[uint2(pos.xy) / 256] = 1; }

// Counts the dark pixels of the finished shadow mask, one of every 16x16.
Texture2D<float4> mask : register(t0);
RWBuffer<uint> darkPixels : register(u0);
[numthreads(8, 8, 1)]
void cs_count(uint2 id : SV_DispatchThreadID)
{
    if (mask.Load(uint3(id * 16 + 8, 0)).z > 0.9) InterlockedAdd(darkPixels[0], 1);
}
