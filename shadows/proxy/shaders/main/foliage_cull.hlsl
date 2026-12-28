// Foliage occlusion culling (foliage_cull.cpp).
//
// SpeedTree leaf draws in the G-buffer (depth pre-pass and shading pass) get a geometry shader that
// drops triangles hidden behind last frame's depth. The depth is the engine's linear depth pyramid,
// level 0 (view depth / the map's far plane), reduced to a max-depth pyramid of 4 x 4 pixel blocks. A triangle
// is reprojected into last frame's view with that frame's own jittered view-projection, captured at
// its first leaf draw. Its nearest point is compared with the farthest occluder over its block.
// A triangle is kept whenever anything is uncertain: behind the camera, off last frame's screen,
// tank pixels (they move) or pixels without depth.
//
// Bench with these exact shaders (F10 frame 18414, RX 9070 XT, scratch/foliage_bench, leafbench --proxy):
// 74% of leaf triangles culled, depth pre-pass 3.4 -> 2.5 ms (-26%), pyramid build 0.03 ms. Camera moved
// between frames: 0-16 pixels of 3.5M wrong for one frame up to 0.5 m or 1 degree per frame.

static const uint kTankFlag = 5;        // G-buffer 0 alpha * 255 on tank surfaces
static const float kRelMargin = 0.01;   // depth margin: wind sway, jitter
static const float kAbsMargin = 0.25;   // metres

// ---------------------------------------------------------------------------------------------
// Geometry shaders. Their input and output signatures must match the leaf vertex shaders exactly.

cbuffer CullParams : register(b0)
{
    float2 g_used;    // last frame's rendered size in pixels (dynamic resolution)
    float g_levels;   // pyramid levels
    float g_pad0;
};

cbuffer PerView : register(b1)  // the game's own buffer, forwarded from the leaf VS
{
    float4 g_perViewPad[16];
    row_major float4x4 g_invViewProjMat;  // offset 256
    float4 g_perViewPad2[50];
    float4 g_farPlane;  // offset 1120: the depth scale of the engine's pyramid
};

Texture2D<float> g_pyramid : register(t0);  // max view depth / far plane, level 0 = 4 x 4 pixels
ByteAddressBuffer g_pyramidViewProj : register(t1);  // row-major jittered view-projection of the pyramid's frame

bool Hidden(float4 c0, float4 c1, float4 c2)
{
    const float4 c[3] = {c0, c1, c2};
    const float4 r0 = asfloat(g_pyramidViewProj.Load4(0));
    const float4 r1 = asfloat(g_pyramidViewProj.Load4(16));
    const float4 r2 = asfloat(g_pyramidViewProj.Load4(32));
    const float4 r3 = asfloat(g_pyramidViewProj.Load4(48));
    float2 lo = 1e30;
    float2 hi = -1e30;
    float nearest = 1e30;
    [unroll] for (int k = 0; k < 3; ++k)
    {
        if (!(c[k].w > 1e-3))
        {
            return false;
        }
        const float4 h = mul(c[k], g_invViewProjMat);
        const float3 world = h.xyz / h.w;
        const float4 p = world.x * r0 + world.y * r1 + world.z * r2 + r3;
        if (!(p.w > 0.25))
        {
            return false;  // behind or at last frame's camera
        }
        const float2 px = (p.xy / p.w * float2(0.5, -0.5) + 0.5) * g_used;
        lo = min(lo, px);
        hi = max(hi, px);
        nearest = min(nearest, p.w);
    }
    lo -= 1.0;  // jitter and rounding
    hi += 1.0;
    if (!(lo.x >= 0.0 && lo.y >= 0.0 && hi.x < g_used.x && hi.y < g_used.y))
    {
        return false;  // not entirely on last frame's screen
    }
    const int2 a0 = int2(lo) >> 2;
    const int2 b0 = int2(hi) >> 2;
    const int span = max(b0.x - a0.x, b0.y - a0.y) + 1;
    const int level = min((int)ceil(log2((float)span)), (int)g_levels - 1);
    const int2 a = a0 >> level;
    const int2 b = b0 >> level;
    const float occluder = max(max(g_pyramid.Load(int3(a, level)), g_pyramid.Load(int3(b.x, a.y, level))),
                               max(g_pyramid.Load(int3(a.x, b.y, level)), g_pyramid.Load(int3(b, level)))) * g_farPlane.x;
    return nearest > occluder * (1.0 + kRelMargin) + kAbsMargin;
}

struct PrepassVertex  // wg_spt_leaves #4 / #10 output
{
    float4 pos : SV_Position;
    float4 t0 : TEXCOORD0;
    float3 t1 : TEXCOORD1;
    float3 t2 : TEXCOORD2;
};

struct ShadeVertex  // wg_spt_leaves #9 / #14 output
{
    float4 pos : SV_Position;
    float4 c0 : COLOR0;
    float3 t0 : TEXCOORD0;
    float4 t1 : TEXCOORD1;
    float2 c1 : COLOR1;
    float4 t2 : TEXCOORD2;
    float3 t3 : TEXCOORD3;
    float3 t4 : TEXCOORD4;
    float3 t5 : TEXCOORD5;
    float3 t7 : TEXCOORD7;
};

[maxvertexcount(3)]
void gs_prepass(triangle PrepassVertex v[3], inout TriangleStream<PrepassVertex> o)
{
    if (!Hidden(v[0].pos, v[1].pos, v[2].pos))
    {
        o.Append(v[0]);
        o.Append(v[1]);
        o.Append(v[2]);
    }
}

[maxvertexcount(3)]
void gs_shade(triangle ShadeVertex v[3], inout TriangleStream<ShadeVertex> o)
{
    if (!Hidden(v[0].pos, v[1].pos, v[2].pos))
    {
        o.Append(v[0]);
        o.Append(v[1]);
        o.Append(v[2]);
    }
}

// ---------------------------------------------------------------------------------------------
// Compute: capture the view-projection, build the pyramid.

cbuffer CapturePerView : register(b0)  // the game's PerView while a leaf draw is bound
{
    float4 g_capturePad[24];
    row_major float4x4 g_jitteredViewProjMat;  // offset 384
};

RWByteAddressBuffer g_captured : register(u0);

[numthreads(1, 1, 1)]
void cs_capture()
{
    [unroll] for (uint r = 0; r < 4; ++r)
    {
        g_captured.Store4(r * 16, asuint(g_jitteredViewProjMat[r]));
    }
}

cbuffer BaseParams : register(b0)
{
    uint2 g_baseUsed;   // rendered size in pixels
    uint2 g_pad1;
};

// One group reduces a 32 x 32 pixel tile (or a 16 x 16 texel tile of a pyramid level) and writes four
// levels at once through groupshared memory: few dispatches, no level-to-level barriers.
Texture2D<float> g_engineDepth : register(t0);  // engine pyramid level 0: view depth / far plane
Texture2D<float4> g_flags : register(t1);       // G-buffer 0: material flags in alpha
Texture2D<float> g_finer : register(t0);        // cs_reduce: the last level written
RWTexture2D<float> g_out0 : register(u0);
RWTexture2D<float> g_out1 : register(u1);
RWTexture2D<float> g_out2 : register(u2);
RWTexture2D<float> g_out3 : register(u3);
groupshared float s_tile[64];

// Writes the thread's value to `a`, then the 4 x 4, 2 x 2 and 1 x 1 reductions of the group to b, c, d.
void ReduceGroup(uint2 gid, uint2 tid, uint index, float v,
                 RWTexture2D<float> a, RWTexture2D<float> b, RWTexture2D<float> c, RWTexture2D<float> d)
{
    a[gid * 8 + tid] = v;
    s_tile[index] = v;
    GroupMemoryBarrierWithGroupSync();
    if (all((tid & 1) == 0))
    {
        v = max(max(v, s_tile[index + 1]), max(s_tile[index + 8], s_tile[index + 9]));
        b[gid * 4 + tid / 2] = v;
        s_tile[index] = v;
    }
    GroupMemoryBarrierWithGroupSync();
    if (all((tid & 3) == 0))
    {
        v = max(max(v, s_tile[index + 2]), max(s_tile[index + 16], s_tile[index + 18]));
        c[gid * 2 + tid / 4] = v;
        s_tile[index] = v;
    }
    GroupMemoryBarrierWithGroupSync();
    if (index == 0)
    {
        d[gid] = max(max(v, s_tile[4]), max(s_tile[32], s_tile[36]));
    }
}

SamplerState g_point : register(s0);  // point, clamp: Gathers of 2 x 2 texels

float BlockFarthest(float4 z, float4 a, bool4 inside)
{
    // Off screen, no depth or a tank: never an occluder (1.0).
    const bool4 tank = (uint4)round(a * 255.0) == kTankFlag;
    const float4 d = (inside && z > 1e-7 && !tank) ? min(z, 1.0) : 1.0;
    return max(max(d.x, d.y), max(d.z, d.w));
}

[numthreads(8, 8, 1)]
void cs_base(uint3 gid : SV_GroupID, uint3 tid : SV_GroupThreadID, uint index : SV_GroupIndex)
{
    const uint2 cell = gid.xy * 8 + tid.xy;
    float2 size;
    g_engineDepth.GetDimensions(size.x, size.y);
    const float2 texel = 1.0 / size;
    float farthest = 0.0;
    [unroll] for (uint y = 0; y < 4; y += 2)
    {
        [unroll] for (uint x = 0; x < 4; x += 2)
        {
            const uint2 p = cell * 4 + uint2(x, y);  // top-left of a 2 x 2 quad
            const float2 uv = (float2(p) + 1.0) * texel;
            // Gather order: (0,1) (1,1) (1,0) (0,0)
            const uint4 px = p.x + uint4(0, 1, 1, 0);
            const uint4 py = p.y + uint4(1, 1, 0, 0);
            const bool4 inside = px < g_baseUsed.x && py < g_baseUsed.y;
            const float4 z = abs(g_engineDepth.GatherRed(g_point, uv));
            const float4 a = g_flags.GatherAlpha(g_point, uv);
            farthest = max(farthest, BlockFarthest(z, a, inside));
        }
    }
    ReduceGroup(gid.xy, tid.xy, index, farthest, g_out0, g_out1, g_out2, g_out3);
}

// Levels L+1 .. L+4 from level L (g_finer). Unbound outputs past the last level drop their writes.
[numthreads(8, 8, 1)]
void cs_reduce(uint3 gid : SV_GroupID, uint3 tid : SV_GroupThreadID, uint index : SV_GroupIndex)
{
    const int2 p = int2(gid.xy * 8 + tid.xy) * 2;
    // Out-of-range loads return 0, which never wins a max.
    const float v = max(max(g_finer.Load(int3(p, 0)), g_finer.Load(int3(p + int2(1, 0), 0))),
                        max(g_finer.Load(int3(p + int2(0, 1), 0)), g_finer.Load(int3(p + int2(1, 1), 0))));
    ReduceGroup(gid.xy, tid.xy, index, v, g_out0, g_out1, g_out2, g_out3);
}
