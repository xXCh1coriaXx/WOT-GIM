// The whole tank probe in one compute pass: one group per cell, one thread per sample. Same grid as the main
// version's two drawn passes, 0.27 -> 0.07 ms on an RTX 2070 at 1080p. For cells of up to 16 x 16 pixels.
#include "../main/tank_probe.hlsl"

RWTexture2D<float4> g_grid : register(u0);

static const uint kWidth = 8;  // samples per side of a group

groupshared float4 g_samples[kWidth * kWidth];

[numthreads(kWidth, kWidth, 1)]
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
    if (index == 0)
    {
        // Adds in the main version's order (per block, then the blocks), so that the sums round alike.
        precise float4 s = 0.0;
        [unroll] for (uint block = 0; block < 2; ++block)
        {
            precise float4 part = 0.0;
            [unroll] for (uint i = 0; i < kSamples; ++i)
            {
                part += g_samples[block * kSamples + i];
            }
            s += part;
        }
        const uint2 inside = min(g_cell, g_used - min(g_used, origin));
        const uint samples = ((inside.x + 1) / 2) * ((inside.y + 1) / 2);
        const float inv = samples ? 1.0 / samples : 0.0;
        g_grid[group.xy] = float4(s.x * inv, s.x > 0.0 ? exp2(s.y / s.x) * kPyramidFar : 0.0,
                                  s.z * inv, s.z > 0.0 ? exp2(s.w / s.z) * kPyramidFar : 0.0);
    }
}
