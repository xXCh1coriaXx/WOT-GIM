// Whole-view tank and depth reduction for the sniper focus (sniper_focus.cpp).
//
// One output texel per screen cell (a 160 x 90 grid over the rendered area). Every second pixel of
// the cell in each direction is read from the depth pyramid's full-resolution level (view depth /
// the map's far plane: 25000 or 40000 m, frames 11786 and 73945) and the G-buffer's material flags (alpha 5/255 = tank surface, EU captures 2026-12-15).
// Output: tank share of the cell, geometric mean tank depth, share with a usable depth, geometric
// mean depth. The CPU reads back 160 x 90 texels instead of scanning the view.
//
// One thread per cell would leave most of the GPU idle while it waits for 256 reads in a row. So
// sum_main runs once per cell for every BLOCK of 8 x 4 samples, as instances whose sums blend
// together, and reads the whole block at once. main turns the sums into the output. About 70% cheaper.

Texture2D<float> g_depth : register(t0);
Texture2D<float4> g_flags : register(t1);
Texture2D<float4> g_sums : register(t2);

cbuffer Params : register(b0)
{
    uint2 g_cell;  // cell size in pixels
    uint2 g_used;  // rendered size in pixels (dynamic resolution)
};

cbuffer PerView : register(b2)  // the game's own buffer, bound for its depth pyramid draw
{
    float4 g_farPlane : packoffset(c70);
};

static const float kPyramidFar = g_farPlane.x > 1.0 ? g_farPlane.x : 25000.0;
static const float kMinTankNorm = 0.25 / kPyramidFar;
static const float kMinSceneNorm = 15.0 / kPyramidFar;
static const float kMaxNorm = 1200.0 / kPyramidFar;
static const uint kTankFlag = 5;
static const uint2 kBlock = uint2(8, 4);  // samples; AimProbe::kBlockW and kBlockH are twice this in pixels
static const uint kSamples = 32;

struct Cell
{
    float4 position : SV_Position;
    nointerpolation uint block : BLOCK;
};

Cell vs_main(uint id : SV_VertexID, uint instance : SV_InstanceID)
{
    Cell o;
    const float2 uv = float2((id << 1) & 2, id & 2);
    o.position = float4(uv * float2(2.0, -2.0) + float2(-1.0, 1.0), 0.0, 1.0);
    o.block = instance;
    return o;
}

// Tank count, summed log2 of tank depth, scene count, summed log2 of scene depth.
float4 sum_main(Cell input) : SV_Target
{
    const uint2 origin = uint2(input.position.xy) * g_cell;
    const uint columns = (g_cell.x + 2 * kBlock.x - 1) / (2 * kBlock.x);
    const uint2 block = uint2(input.block % columns, input.block / columns) * 2 * kBlock;  // its first pixel
    float depth[kSamples], flag[kSamples];
    uint i;
    [unroll] for (i = 0; i < kSamples; ++i)
    {
        const int3 p = int3(origin + block + 2 * uint2(i % kBlock.x, i / kBlock.x), 0);
        depth[i] = g_depth.Load(p);
        flag[i] = g_flags.Load(p).a;
    }
    float4 sums = 0.0;
    [unroll] for (i = 0; i < kSamples; ++i)
    {
        const uint2 offset = block + 2 * uint2(i % kBlock.x, i / kBlock.x);
        const float d = abs(depth[i]);
        const bool valid = all(offset < g_cell) && all(origin + offset < g_used) && d >= kMinTankNorm && d < kMaxNorm;
        const float tank = valid && ((uint)round(flag[i] * 255.0) & 31u) == kTankFlag;
        const float scene = valid && d >= kMinSceneNorm;
        const float l = log2(valid ? d : 1.0);
        sums += float4(tank, tank * l, scene, scene * l);
    }
    return sums;
}

float4 main(Cell input) : SV_Target
{
    const uint2 cell = uint2(input.position.xy);
    const uint2 inside = min(g_cell, g_used - min(g_used, cell * g_cell));  // rendered pixels of this cell
    const uint samples = ((inside.x + 1) / 2) * ((inside.y + 1) / 2);
    const float inv = samples ? 1.0 / samples : 0.0;
    const float4 s = g_sums.Load(int3(cell, 0));
    return float4(s.x * inv, s.x > 0.0 ? exp2(s.y / s.x) * kPyramidFar : 0.0,
                  s.z * inv, s.z > 0.0 ? exp2(s.w / s.z) * kPyramidFar : 0.0);
}

#ifdef AMD_TREE_CS
// Parallel tree-reduction compute pass for AMD RDNA (replaces the 64-step serial sum on thread 0;
// 0.046 -> 0.023 ms on RX 9070 XT, max relative diff <= 4e-6 vs drawn path).
RWTexture2D<float4> g_grid : register(u0);
groupshared float4 g_samples[64];

[numthreads(8, 8, 1)]
void cs_main(uint3 group : SV_GroupID, uint3 thread : SV_GroupThreadID, uint index : SV_GroupIndex)
{
    const uint2 origin = group.xy * g_cell;
    const uint2 offset = 2 * thread.xy;
    float4 value = 0.0;
    if (all(offset < g_cell) && all(origin + offset < g_used))
    {
        const int3 p = int3(origin + offset, 0);
        const float d = abs(g_depth.Load(p));
        const float flag = g_flags.Load(p).a;
        const bool valid = d >= kMinTankNorm && d < kMaxNorm;
        const float tank = valid && ((uint)round(flag * 255.0) & 31u) == kTankFlag;
        const float scene = valid && d >= kMinSceneNorm;
        const float l = log2(valid ? d : 1.0);
        value = float4(tank, tank * l, scene, scene * l);
    }
    g_samples[index] = value;
    GroupMemoryBarrierWithGroupSync();
    if (index < 32) g_samples[index] += g_samples[index + 32];
    GroupMemoryBarrierWithGroupSync();
    if (index < 16) g_samples[index] += g_samples[index + 16];
    GroupMemoryBarrierWithGroupSync();
    if (index < 8)  g_samples[index] += g_samples[index + 8];
    GroupMemoryBarrierWithGroupSync();
    if (index < 4)  g_samples[index] += g_samples[index + 4];
    GroupMemoryBarrierWithGroupSync();
    if (index < 2)  g_samples[index] += g_samples[index + 2];
    GroupMemoryBarrierWithGroupSync();
    if (index == 0)
    {
        const float4 s = g_samples[0] + g_samples[1];
        const uint2 inside = min(g_cell, g_used - min(g_used, origin));
        const uint samples = ((inside.x + 1) / 2) * ((inside.y + 1) / 2);
        const float inv = samples ? 1.0 / samples : 0.0;
        g_grid[group.xy] = float4(s.x * inv, s.x > 0.0 ? exp2(s.y / s.x) * kPyramidFar : 0.0,
                                  s.z * inv, s.z > 0.0 ? exp2(s.w / s.z) * kPyramidFar : 0.0);
    }
}
#endif
