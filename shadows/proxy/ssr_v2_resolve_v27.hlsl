// Optimized SSR v2.7 resolve (ssr.10 #2 slot), paired with ssr_v2_trace.hlsl.
// Reads only t0..t2 (hits, colors, history); no previousHits/depth/previousDepth required.
cbuffer Globals : register(b0) {
    float4 historyScale : packoffset(c1);
    float2 sourceScale : packoffset(c3);
    float2 colorScale : packoffset(c4);
    float2 texel : packoffset(c6);
};
cbuffer PerFrame : register(b1) { float2 jitter : packoffset(c3); };
cbuffer PerView : register(b2) {
    row_major float4x4 previous : packoffset(c20);
    row_major float4x4 corners : packoffset(c36);
    float3 camera : packoffset(c65);
    float farPlane : packoffset(c70);
};
#ifndef HISTORY_KEEP
#define HISTORY_KEEP 0.85
#endif
#ifndef ALPHA_SLACK
#define ALPHA_SLACK 0.25
#endif
#ifndef ALPHA_FLOOR_SLACK
#define ALPHA_FLOOR_SLACK 0.1
#endif
SamplerState linearHistory : register(s0);
SamplerState pointHit : register(s1);
SamplerState pointColor : register(s2);
Texture2D<float4> hits : register(t0);
Texture2D<float4> colors : register(t1);
Texture2D<float4> history : register(t2);

float2 reproject(float2 uv, float depth)
{
    uv -= jitter;
    float3 ray = lerp(lerp(corners[0].xyz, corners[1].xyz, uv.y), lerp(corners[2].xyz, corners[3].xyz, uv.y), uv.x);
    float4 clip = mul(float4(camera + ray * depth, 1), previous);
    return clip.xy / max(clip.w, 1e-5) * float2(0.5, -0.5) + 0.5;
}

float3 YCoCg(float3 c) { return float3(dot(c, float3(0.25, 0.5, 0.25)), dot(c, float3(0.5, 0, -0.5)), dot(c, float3(-0.25, 0.5, -0.25))); }
float3 RGB(float3 c) { return float3(c.x + c.y - c.z, c.x + c.z, c.x - c.y - c.z); }
float4 hitAt(float2 uv, float2 o) { return hits.SampleLevel(pointHit, saturate(uv + o * texel) * sourceScale, 0); }

float4 main(float4 position : SV_Position, float3 unused : TEXCOORD0, float2 uv : TEXCOORD1) : SV_Target
{
    float4 h[5] = {hitAt(uv, 0), hitAt(uv, float2(0, 1)), hitAt(uv, float2(0, -1)), hitAt(uv, float2(1, 0)), hitAt(uv, float2(-1, 0))};
    // Ineligible / matte surfaces emit z == 0 in ssr_v2_trace: exit before color or history fetches.
    [branch] if (h[0].z == 0) return 0;
    bool borrowed = h[0].y < 0 && h[0].w == 0;
    bool gap = h[0].x < 0 && h[0].w == 0;
    if (gap) h[0].x = -1 - h[0].x;
    float neighbours = saturate(h[1].w) + saturate(h[2].w) + saturate(h[3].w) + saturate(h[4].w);
    [branch] if (h[0].w + neighbours <= 0 && h[0].z <= 0 && !gap && !borrowed) return 0;

    const bool water = h[0].z < 0;
    float3 fallback = 0;
    float4 gapSum = 0;
    float4 t0 = 0, sum = 0;
    float3 lo = 1e9, hi = -1e9;
    float aLo = 1, aHi = 0;
    [unroll] for (int i = 0; i < 5; ++i)
    {
        float a = saturate(h[i].w);
        bool tagged = i == 0 ? gap : h[i].x < 0 && h[i].w == 0;
        if (i != 0 && tagged) h[i].x = -1 - h[i].x;
        bool lower = h[i].y < 0 && h[i].y > -2.5 && h[i].w == 0;
        if (lower) h[i].y = -1 - h[i].y;

        float3 c = 0;
        if (a > 0 || tagged || lower)
        {
            c = clamp(colors.SampleLevel(pointColor, saturate(h[i].xy) * colorScale, 0).rgb, 0, 100);
        }
        if (i == 0) fallback = c;
        if (tagged || lower) gapSum += float4(c, 1);
        float4 t = float4(c * a, a);
        float3 y = YCoCg(c) * (water ? a : 1);
        bool valid = water || a > 0;
        lo = valid ? min(lo, y) : lo;
        hi = valid ? max(hi, y) : hi;
        aLo = min(aLo, a);
        aHi = max(aHi, a);
        if (i == 0) t0 = t; else sum += t;
    }

    if (water && h[0].y < -2.5 && neighbours == 0 && gapSum.w == 0) return 0;

    float4 current = water ? t0 : lerp(t0, sum * 0.25, 1 - t0.w);
    float2 prevUV = reproject(uv, abs(h[0].z) * farPlane);
    [branch] if (any(prevUV != saturate(prevUV))) return float4(current.rgb / max(current.w, 1e-4), current.w);
    float4 old = clamp(history.SampleLevel(linearHistory, min(prevUV, 1 - historyScale.zw) * historyScale.xy, 0),
                       0, float4(100, 100, 100, 1));
    old.w = water ? clamp(old.w, aLo, aHi) : clamp(old.w, (t0.w + sum.w) * 0.2 - ALPHA_FLOOR_SLACK, aHi + ALPHA_SLACK);
    if (h[0].y < -2.5 && neighbours == 0 && gapSum.w == 0) old.w = 0;
    float3 oy = YCoCg(old.rgb) * (water ? old.w : 1);
    oy = lo.x <= hi.x ? clamp(oy, lo, hi) : oy;
    old.rgb = RGB(oy) * (water ? 1 : old.w);
    float4 outPremul = lerp(current, old, HISTORY_KEEP);
    if (gap && max(fallback.x, max(fallback.y, fallback.z)) < .3 && outPremul.w < .85)
        outPremul += float4(fallback, 1) * (.85 - outPremul.w);
    [branch] if ((gap || borrowed) && outPremul.w < .4998)
    {
        float3 donor = gapSum.rgb / max(gapSum.w, 1);
        float peak = max(donor.x, max(donor.y, donor.z));
        donor *= .3 / max(.3, peak);
        float fill = (1 - smoothstep(.3, 1.1, peak)) * saturate(gapSum.w * .5);
        outPremul += float4(donor, 1) * ((.85 - outPremul.w) * fill);
    }
    return float4(outPremul.rgb / max(outPremul.w, 1e-4), outPremul.w);
}
