// Camera Studio cinema filter: a film look drawn over the finished picture, in replays only.
//
// The proxy draws it right after the game's colour grading writes the screen, before the interface.
// t0 is display encoded, t1 is the quarter-resolution linear highlight spread.

cbuffer CinemaParams : register(b0)
{
    float4 g_look;      // strength, grain, halation, lens fringing
    float4 g_tone;      // warmth, film contrast, vignette, blast pulse
    float4 g_shadows;   // shadow tint (rgb), sharpening
    float4 g_lights;    // highlight tint (rgb), saturation
    float4 g_screen;    // 1/width, 1/height, width/height, frame
};

Texture2D<float4> g_picture : register(t0);
Texture2D<float3> g_glow : register(t1);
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

float3 SrgbToLinear(float3 c)
{
    return c <= 0.04045 ? c / 12.92 : pow((c + 0.055) / 1.055, 2.4);
}

float3 LinearToSrgb(float3 c)
{
    return c <= 0.0031308 ? c * 12.92 : 1.055 * pow(max(c, 0), 1.0 / 2.4) - 0.055;
}

float3 ps_halation_extract(Fullscreen i) : SV_Target
{
    float3 sum = 0;
    float weights = 0;
    [unroll] for (int k = 0; k < 4; ++k)
    {
        float2 offset = float2((k & 1) * 2 - 1, (k & 2) - 1);
        float3 c = SrgbToLinear(g_picture.SampleLevel(g_linear, i.uv + offset * g_screen.xy, 0).rgb);
        float w = rcp(1 + Luma(c));
        sum += c * w;
        weights += w;
    }
    float3 average = sum / weights;
    float y = Luma(average);
    float knee = clamp(y - 0.72 + 0.25, 0, 0.5);
    float bright = max(y - 0.72, knee * knee);
    return average * (bright / max(y, 1e-5)) * float3(1, 0.36, 0.12);
}

float3 Gaussian(float2 uv, float2 axis)
{
    uint w, h;
    g_picture.GetDimensions(w, h);
    float2 stepUV = axis / float2(w, h);
    float2 a = 1.3846 * stepUV, b = 3.2308 * stepUV;
    return g_picture.SampleLevel(g_linear, uv, 0).rgb * 0.227027
        + (g_picture.SampleLevel(g_linear, uv + a, 0).rgb + g_picture.SampleLevel(g_linear, uv - a, 0).rgb) * 0.316216
        + (g_picture.SampleLevel(g_linear, uv + b, 0).rgb + g_picture.SampleLevel(g_linear, uv - b, 0).rgb) * 0.070270;
}

float3 ps_halation_blur_h(Fullscreen i) : SV_Target { return Gaussian(i.uv, float2(1, 0)); }
float3 ps_halation_blur_v(Fullscreen i) : SV_Target { return Gaussian(i.uv, float2(0, 1)); }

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
        float2 d = g_screen.xy * float2(1, -1);
        float3 ne = g_picture.SampleLevel(g_linear, uv + d, 0).rgb;
        float3 sw = g_picture.SampleLevel(g_linear, uv - d, 0).rgb;
        float3 nw = g_picture.SampleLevel(g_linear, uv - g_screen.xy, 0).rgb;
        float3 se = g_picture.SampleLevel(g_linear, uv + g_screen.xy, 0).rgb;
        lo = lerp(lo, min(lo, min(min(ne, sw), min(nw, se))), 0.5);
        hi = lerp(hi, max(hi, max(max(ne, sw), max(nw, se))), 0.5);
        float3 room = sqrt(saturate(min(lo, 1.0 - hi) / max(hi, 1e-4)));
        shown = saturate(raw + (raw - (n + s + e + w + 0.5 * (ne + sw + nw + se)) / 6.0) * room * (g_shadows.w * 1.6));
    }

    // Sharpen-only mode (strength == 0) skips CA, halation, film curve, and grain.
    [branch] if (g_look.x <= 0.001)
    {
        return float4(shown, 1.0);
    }

    float2 centred = (uv - 0.5) * float2(g_screen.z, 1.0);
    float r2 = dot(centred, centred);

    // Lateral chromatic aberration: red out, blue in, growing to the corners.
    float3 c = SrgbToLinear(shown);
    [branch] if (g_look.w > 0.001)
    {
        float2 fringe = (uv - 0.5) * (g_look.w * 0.004 * r2);
        float3 shifted = float3(g_picture.SampleLevel(g_linear, uv + fringe, 0).r, raw.g,
                                g_picture.SampleLevel(g_linear, uv - fringe, 0).b);
        c = max(0, c + SrgbToLinear(shifted) - SrgbToLinear(raw));
    }

    [branch] if (g_look.z > 0.001)
        c += g_glow.SampleLevel(g_linear, uv, 0) * g_look.z;

    // The lens darkens the corners (cos^4 of the angle off the axis) and a blast close by flares the
    // exposure, both before the film: light that clips stays white, as a flash does on real film.
    float off = 1.0 / (1.0 + r2 * 0.85);
    float lens = lerp(1.0, off * off, g_tone.z * (1.0 + 0.6 * g_tone.w)) * (1.0 + g_tone.w * 0.22);
    c *= lerp(lens, max(lens, 1.0), smoothstep(0.8, 1.0, Luma(c)));

    c = LinearToSrgb(c / (1.0 + max(c - 1.0, 0.0) * 0.5));

    // Film stock: contrast curve, saturation, split tone and warmth, in display space as a grader would.
    c = FilmCurve(saturate(c), g_tone.y);
    float y = Luma(c);
    c = max(lerp(y.xxx, c, g_lights.w), 0.0);
    float shadowsW = (1.0 - y) * (1.0 - y);
    float lightsW = y * y;
    c += (g_shadows.rgb - 0.5) * (0.16 * shadowsW) + (g_lights.rgb - 0.5) * (0.16 * lightsW);
    c *= float3(1.0 + 0.07 * g_tone.x, 1.0 + 0.01 * g_tone.x, 1.0 - 0.08 * g_tone.x);


    // Grain: new every frame, strongest in the mid tones, a little coarser in the dark.
    float2 cell = i.position.xy * (1080.0 * g_screen.y) + float2(g_screen.w * 37.0, g_screen.w * 91.0);
    float grain = Hash(cell) + Hash(cell * 0.5 + 17.0) - 1.0;
    float mid = 4.0 * y * (1.0 - y);
    float dye = (Hash(cell + 53.0) - 0.5) * 0.24;
    c += grain * float3(1 + dye, 1, 1 - dye) * (g_look.y * 0.075) * (0.35 * (1 - y) + mid);

    return float4(lerp(shown, saturate(c), g_look.x), 1.0);
}
