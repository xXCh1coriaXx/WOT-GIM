// Camera Studio cinema filter: a film look drawn over the finished picture, in replays only.
//
// The proxy draws it right after the game's colour grading writes the screen, before the interface.
// t0 is a copy of that picture (8-bit, display encoded). Everything is one pass: RDNA 4 likes few
// dependent fetches, so halation uses 8 taps of the mip-less copy instead of a blur chain.

cbuffer CinemaParams : register(b0)
{
    float4 g_look;      // strength, grain, halation, lens fringing
    float4 g_tone;      // warmth, film contrast, vignette, blast pulse
    float4 g_shadows;   // shadow tint (rgb), sharpening
    float4 g_lights;    // highlight tint (rgb), saturation
    float4 g_screen;    // 1/width, 1/height, width/height, frame
};

Texture2D<float4> g_picture : register(t0);
SamplerState g_linear : register(s0);

struct Fullscreen
{
    float4 position : SV_Position;
    float2 uv : TEXCOORD0;
};

Fullscreen vs_main(uint id : SV_VertexID)
{
    Fullscreen o;
    o.uv = float2((id << 1) & 2, id & 2);
    o.position = float4(o.uv * float2(2.0, -2.0) + float2(-1.0, 1.0), 0.0, 1.0);
    return o;
}

float Luma(float3 c)
{
    return dot(c, float3(0.2126, 0.7152, 0.0722));
}

float Hash(float2 p)
{
    // Integer hash: no sin(), so the grain has no pattern at large frame numbers.
    uint2 q = uint2(int2(p)) * uint2(1597334673u, 3812015801u);
    uint n = (q.x ^ q.y) * 1597334673u;
    return float(n) * (1.0 / 4294967296.0);
}

float3 FilmCurve(float3 c, float amount)
{
    // A toe and a shoulder around mid grey: deeper blacks and softer whites, like a print stock.
    float3 s = c * c * (3.0 - 2.0 * c);
    float3 toe = s * s * (3.0 - 2.0 * s);
    // Film base fog: the print's blacks are never quite black.
    return lerp(c, lerp(s, toe, 0.35) * 0.98 + 0.022, amount);
}

float4 main(Fullscreen i) : SV_Target
{
    float2 uv = i.uv;
    float3 raw = g_picture.SampleLevel(g_linear, uv, 0).rgb;
    float3 shown = raw;

    // Sharpening, contrast adaptive: strong on soft detail, gentle where edges are already hard,
    // so bright edges get no halo. It works with or without a film.
    [branch] if (g_shadows.w > 0.001)
    {
        float3 n = g_picture.SampleLevel(g_linear, uv - float2(0.0, g_screen.y), 0).rgb;
        float3 s = g_picture.SampleLevel(g_linear, uv + float2(0.0, g_screen.y), 0).rgb;
        float3 e = g_picture.SampleLevel(g_linear, uv + float2(g_screen.x, 0.0), 0).rgb;
        float3 w = g_picture.SampleLevel(g_linear, uv - float2(g_screen.x, 0.0), 0).rgb;
        float3 lo = min(min(min(n, s), min(e, w)), raw);
        float3 hi = max(max(max(n, s), max(e, w)), raw);
        float3 room = sqrt(saturate(min(lo, 1.0 - hi) / max(hi, 1e-4)));
        shown = saturate(raw + (raw - 0.25 * (n + s + e + w)) * room * (g_shadows.w * 1.6));
    }

    // Sharpen-only mode (strength == 0) skips CA, halation, film curve, and grain.
    [branch] if (g_look.x <= 0.001)
    {
        return float4(shown, 1.0);
    }

    float2 centred = (uv - 0.5) * float2(g_screen.z, 1.0);
    float r2 = dot(centred, centred);

    // Lateral chromatic aberration: red out, blue in, growing to the corners.
    float3 c = shown;
    [branch] if (g_look.w > 0.001)
    {
        float2 fringe = (uv - 0.5) * (g_look.w * 0.004 * r2);
        c += float3(g_picture.SampleLevel(g_linear, uv + fringe, 0).r - raw.r, 0.0,
                    g_picture.SampleLevel(g_linear, uv - fringe, 0).b - raw.b);
    }

    // Halation: bright light bleeds red-orange into the film base around it.
    [branch] if (g_look.z > 0.001)
    {
        float3 glow = 0.0;
        float2 reach = g_screen.xy * 7.0;
        [unroll] for (int k = 0; k < 8; ++k)
        {
            float a = k * 0.785398 + 0.39;
            float2 at = uv + float2(cos(a), sin(a)) * reach * ((k & 1) ? 2.2 : 1.0);
            float3 s = g_picture.SampleLevel(g_linear, at, 0).rgb;
            glow += s * saturate(Luma(s) * 4.0 - 2.9);
        }
        c += glow * float3(1.0, 0.42, 0.18) * (g_look.z * 0.09);
    }

    // The lens darkens the corners (cos^4 of the angle off the axis) and a blast close by flares the
    // exposure, both before the film: light that clips stays white, as a flash does on real film.
    float off = 1.0 / (1.0 + r2 * 0.85);
    float lens = lerp(1.0, off * off, g_tone.z * (1.0 + 0.6 * g_tone.w)) * (1.0 + g_tone.w * 0.22);
    c *= lerp(lens, max(lens, 1.0), smoothstep(0.8, 1.0, Luma(c)));

    // Film stock: contrast curve, saturation, split tone and warmth, in display space as a grader would.
    c = FilmCurve(saturate(c), g_tone.y);
    float y = Luma(c);
    c = max(lerp(y.xxx, c, g_lights.w), 0.0);
    float shadowsW = (1.0 - y) * (1.0 - y);
    float lightsW = y * y;
    c += (g_shadows.rgb - 0.5) * (0.16 * shadowsW) + (g_lights.rgb - 0.5) * (0.16 * lightsW);
    c *= float3(1.0 + 0.07 * g_tone.x, 1.0 + 0.01 * g_tone.x, 1.0 - 0.08 * g_tone.x);


    // Grain: new every frame, strongest in the mid tones, a little coarser in the dark.
    float2 cell = i.position.xy + float2(g_screen.w * 37.0, g_screen.w * 91.0);
    float grain = Hash(cell) + Hash(cell * 0.5 + 17.0) - 1.0;
    float mid = 4.0 * y * (1.0 - y);
    c += grain * (g_look.y * 0.075) * (0.35 + mid);

    return float4(lerp(shown, saturate(c), g_look.x), 1.0);
}
