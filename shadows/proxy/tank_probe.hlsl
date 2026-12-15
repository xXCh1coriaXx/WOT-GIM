// Whole-view tank and depth reduction for the sniper focus (sniper_focus.cpp).
//
// One output texel per screen cell (a 160 x 90 grid over the rendered area). Every second pixel of
// the cell in each direction is read from the depth pyramid's full-resolution level (view depth /
// 25000 m) and the G-buffer's material flags (alpha 5/255 = tank surface, EU captures 2026-12-15).
// Output: tank share of the cell, geometric mean tank depth, share with a usable depth, geometric
// mean depth. The CPU reads back 160 x 90 texels instead of scanning the view.

Texture2D<float> g_depth : register(t0);
Texture2D<float4> g_flags : register(t1);

cbuffer Params : register(b0)
{
    uint2 g_cell;  // cell size in pixels
    uint2 g_used;  // rendered size in pixels (dynamic resolution)
};

static const float kPyramidFar = 25000.0;
static const float kMinNorm = 15.0 / 25000.0;
static const float kMaxNorm = 1200.0 / 25000.0;
static const uint kTankFlag = 5;

float4 vs_main(uint id : SV_VertexID) : SV_Position
{
    float2 uv = float2((id << 1) & 2, id & 2);
    return float4(uv * float2(2.0, -2.0) + float2(-1.0, 1.0), 0.0, 1.0);
}

float4 main(float4 position : SV_Position) : SV_Target
{
    const uint2 origin = uint2(position.xy) * g_cell;
    float samples = 0.0;
    float tankCount = 0.0;
    float tankLog = 0.0;
    float sceneCount = 0.0;
    float sceneLog = 0.0;
    [loop] for (uint y = 0; y < g_cell.y; y += 2)
    {
        [loop] for (uint x = 0; x < g_cell.x; x += 2)
        {
            const uint2 p = origin + uint2(x, y);
            if (p.x >= g_used.x || p.y >= g_used.y)
            {
                continue;
            }
            samples += 1.0;
            const float d = abs(g_depth.Load(int3(p, 0)));
            if (!(d >= kMinNorm && d < kMaxNorm))
            {
                continue;
            }
            const float l = log2(d);
            sceneCount += 1.0;
            sceneLog += l;
            if ((uint)round(g_flags.Load(int3(p, 0)).a * 255.0) == kTankFlag)
            {
                tankCount += 1.0;
                tankLog += l;
            }
        }
    }
    const float inv = samples > 0.0 ? 1.0 / samples : 0.0;
    return float4(tankCount * inv, tankCount > 0.0 ? exp2(tankLog / tankCount) * kPyramidFar : 0.0,
                  sceneCount * inv, sceneCount > 0.0 ? exp2(sceneLog / sceneCount) * kPyramidFar : 0.0);
}
