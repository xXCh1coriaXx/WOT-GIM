// Water misses have zero alpha. Negative X encodes an enclosed sample, negative Y a lower
// sample, and Y = -3 an empty miss. Decode these only with the matching v2.7 resolve.
// SSR v2.7 resolve (ssr.10 #2 slot). Same inputs and output as stock; pairs only with the v2.7 trace, which negates
// hit.z on water hits.
// - Water (exact planar hits): history clamped to the YCoCg min/max of the premultiplied centre + 4 neighbours,
//   alpha too. Holes are rare there and the tight box keeps flicker lowest.
// - Glossy solids (march hits toggle hit/miss on thin reeds under jitter): bounds from the straight colour of the
//   taps that hit, so holes do not drag history to black; holes filled from the valid neighbours; history alpha
//   clamped loosely (mean - ALPHA_FLOOR_SLACK to max + ALPHA_SLACK).
// - Fixed history keep, no sharpening. History that reprojects off screen is rejected.
// - Reprojection uses |hit.z|: the mirrored image's depth for water (exact for a plane), the hit depth for solids.
// Cost: one YCoCg transform per tap (YCoCg is linear, so the premultiplied water box is alpha * the straight one) and
// one set of bounds, chosen per pixel.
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
    bool borrowed = h[0].y < 0 && h[0].w == 0;
    bool gap = h[0].x < 0 && h[0].w == 0;
    if (gap) h[0].x = -1 - h[0].x;
    float3 fallback = 0; float4 gapSum = 0;
    float neighbours = saturate(h[1].w) + saturate(h[2].w) + saturate(h[3].w) + saturate(h[4].w);
    // Not reflective here or around (z 0): exactly 0. Misses (z 1) go on, so their history alpha fades out through
    // ALPHA_SLACK instead of dropping to the cubemap at once.
    [branch] if (h[0].w + neighbours <= 0 && h[0].z <= 0) return 0;
    const bool water = h[0].z < 0;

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
        float3 c = clamp(colors.SampleLevel(pointColor, saturate(h[i].xy) * colorScale, 0).rgb, 0, 100);
        if (i == 0) fallback = c;
        if (tagged || lower) gapSum += float4(c,1);
        float4 t = float4(c * a, a);  // premultiplied; a miss is black
        // Water: the premultiplied box (alpha * YCoCg). Solids: the straight colour of the taps that hit.
        float3 y = YCoCg(c) * (water ? a : 1);
        bool valid = water || a > 0;
        lo = valid ? min(lo, y) : lo;
        hi = valid ? max(hi, y) : hi;
        aLo = min(aLo, a);
        aHi = max(aHi, a);
        if (i == 0) t0 = t; else sum += t;
    }
    // Solids: a hole takes the premultiplied mean of its neighbours (a hole among holes stays empty).
    float4 current = water ? t0 : lerp(t0, sum * 0.25, 1 - t0.w);

    float2 prevUV = reproject(uv, abs(h[0].z) * farPlane);
    [branch] if (any(prevUV != saturate(prevUV))) return float4(current.rgb / max(current.w, 1e-4), current.w);
    float4 old = clamp(history.SampleLevel(linearHistory, min(prevUV, 1 - historyScale.zw) * historyScale.xy, 0),
                       0, float4(100, 100, 100, 1));
    // Solids: the floor follows the mean of the five taps, not their minimum. One hole among hits (common on
    // reeds and at the screen sides) would otherwise let history alpha sink far below what the trace finds.
    old.w = water ? clamp(old.w, aLo, aHi) : clamp(old.w, (t0.w + sum.w) * 0.2 - ALPHA_FLOOR_SLACK, aHi + ALPHA_SLACK);
    // Unsupported water misses must not retain an unbounded old colour.
    // Preserve the usual resolve when a direct tap or a tagged donor is present.
    if (h[0].y < -2.5 && neighbours == 0 && gapSum.w == 0) old.w = 0;
    // Water clamps premultiplied history; solids clamp straight history and premultiply after. A solid with no
    // tap that hit (lo > hi) has nothing to bound the colour with: keep it (its alpha still fades).
    float3 oy = YCoCg(old.rgb) * (water ? old.w : 1);
    oy = lo.x <= hi.x ? clamp(oy, lo, hi) : oy;
    old.rgb = RGB(oy) * (water ? 1 : old.w);
    float4 outPremul = lerp(current, old, HISTORY_KEEP);
    if (gap && max(fallback.x, max(fallback.y, fallback.z)) < .3 && outPremul.w < .85)
        outPremul += float4(fallback, 1) * (.85 - outPremul.w);
    // Low-confidence misses only. Adjacent tagged samples describe enclosed gaps.
    [branch] if ((gap || borrowed) && outPremul.w < .4998)
    {
        float3 donor = gapSum.rgb;
        float count = gapSum.w;
        donor /= max(count, 1);
        float peak = max(donor.x, max(donor.y, donor.z));
        // Limit the reconstructed sample to the original donor brightness range while retaining hue.
        donor *= .3 / max(.3,peak);
        float fill = (1 - smoothstep(.3, 1.1, peak)) * saturate(count * .5);
        outPremul += float4(donor, 1) * ((.85 - outPremul.w) * fill);
    }
    return float4(outPremul.rgb / max(outPremul.w, 1e-4), outPremul.w);
}
