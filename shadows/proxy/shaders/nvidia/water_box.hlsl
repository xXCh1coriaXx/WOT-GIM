// Hidden-water test (water_skip.cpp), NVIDIA only: draws a box around every piece of water that the game marks in the
// stencil (water/make_stencil), larger than the flat piece to hold waves. A predicate counts the
// pixels that pass the depth test. None: no water can be on screen.

cbuffer PerView : register(b0)
{
    float4 g_viewProj[4] : packoffset(c12);
};

static const float kMargin = 2.5;  // metres up and down, for waves; the game's own stencil pass raises the water by 2
// Waves only move the water up and down. Sideways a little for rounding, and a few pixels per metre of distance for the
// edges of far water. Not upwards: water under the ground would count as seen.
static const float kSideMargin = 0.5;
static const float kFarMargin = 0.004;

struct Corner
{
    float3 world : WORLD;
};

struct Clip
{
    float4 position : SV_Position;
};

// The input layout of water/make_stencil: a corner and the piece's world matrix.
Corner vs_main(float3 p : POSITION, float4 x : TEXCOORD1, float4 y : TEXCOORD2, float4 z : TEXCOORD3, float4 origin : TEXCOORD4)
{
    Corner o;
    o.world = p.x * x.xyz + p.y * y.xyz + p.z * z.xyz + origin.xyz;
    return o;
}

float4 project(float3 p)
{
    return p.x * g_viewProj[0] + p.y * g_viewProj[1] + p.z * g_viewProj[2] + g_viewProj[3];
}

// The point that projects to x = y = w = 0.
float3 camera()
{
    const float3 a = float3(g_viewProj[0].x, g_viewProj[1].x, g_viewProj[2].x);
    const float3 b = float3(g_viewProj[0].y, g_viewProj[1].y, g_viewProj[2].y);
    const float3 c = float3(g_viewProj[0].w, g_viewProj[1].w, g_viewProj[2].w);
    return -(g_viewProj[3].x * cross(b, c) + g_viewProj[3].y * cross(c, a) + g_viewProj[3].w * cross(a, b)) / dot(a, cross(b, c));
}

[maxvertexcount(14)]
void gs_main(triangle Corner t[3], inout TriangleStream<Clip> stream)
{
    Clip o;
    uint i;
    const float3 eye = camera();
    const float far = max(distance(eye, t[0].world), max(distance(eye, t[1].world), distance(eye, t[2].world)));
    // Along a corner's direction from the centre: enough to move the sides out by the margin, also in a narrow triangle.
    const float side = 4.0 * (kSideMargin + kFarMargin * far);
    // The box as drawn below, and a metre for the near plane.
    const float3 reach = float3(side, kMargin, side) + 1.0;
    const float3 low = min(t[0].world, min(t[1].world, t[2].world)) - reach;
    const float3 high = max(t[0].world, max(t[1].world, t[2].world)) + reach;
    [branch] if (!(any(eye < low) || any(eye > high)))
    {
        // The camera is inside the box: its sides can all be hidden, so cover the screen in front of everything.
        [unroll] for (i = 0; i < 3; ++i)
        {
            o.position = float4(i == 1 ? 3.0 : -1.0, i == 2 ? 3.0 : -1.0, 1.0, 1.0);
            stream.Append(o);
        }
        return;
    }
    const float2 centre = (t[0].world.xz + t[1].world.xz + t[2].world.xz) / 3.0;
    float4 top[3], bottom[3];
    [unroll] for (i = 0; i < 3; ++i)
    {
        const float2 outward = t[i].world.xz - centre;
        const float2 at = t[i].world.xz + outward / max(length(outward), 0.001) * side;
        top[i] = project(float3(at.x, t[i].world.y + kMargin, at.y));
        bottom[i] = project(float3(at.x, t[i].world.y - kMargin, at.y));
    }
    [unroll] for (i = 0; i < 4; ++i)
    {
        o.position = top[i % 3];
        stream.Append(o);
        o.position = bottom[i % 3];
        stream.Append(o);
    }
    stream.RestartStrip();
    [unroll] for (i = 0; i < 3; ++i)
    {
        o.position = top[i];
        stream.Append(o);
    }
    stream.RestartStrip();
    [unroll] for (i = 0; i < 3; ++i)
    {
        o.position = bottom[i];
        stream.Append(o);
    }
}
