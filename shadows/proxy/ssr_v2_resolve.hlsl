// Optimized SSR v3.1 resolve (ssr.10 #2 slot). Pairs only with ssr_v2_trace.hlsl.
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
Texture2D<float4> previousHits : register(t3);
Texture2D<float> depth : register(t4);
Texture2D<float> previousDepth : register(t5);

float2 reproject(float2 uv, float d)
{
    uv -= jitter;
    float3 ray = lerp(lerp(corners[0].xyz, corners[1].xyz, uv.y), lerp(corners[2].xyz, corners[3].xyz, uv.y), uv.x);
    float4 clip = mul(float4(camera + ray * d, 1), previous);
    return clip.xy / max(clip.w, 1e-5) * float2(0.5, -0.5) + 0.5;
}

float3 receiverRay(float2 uv) {
    float2 u = uv - jitter;
    return lerp(lerp(corners[0].xyz, corners[1].xyz, u.y),
                lerp(corners[2].xyz, corners[3].xyz, u.y), u.x);
}

float3 YCoCg(float3 c) { return float3(dot(c, float3(0.25, 0.5, 0.25)), dot(c, float3(0.5, 0, -0.5)), dot(c, float3(-0.25, 0.5, -0.25))); }
float3 RGB(float3 c) { return float3(c.x + c.y - c.z, c.x + c.z, c.x - c.y - c.z); }
float4 hitAt(float2 uv, float2 o) { return hits.SampleLevel(pointHit, saturate(uv + o * texel) * sourceScale, 0); }

float3 pointSourceColor(float2 hitUV) {
    return clamp(colors.SampleLevel(pointColor, saturate(hitUV) * colorScale, 0).rgb, 0, 100);
}

float3 sourceColor(float4 h, float3 ray, float receiver, uint pw, uint ph, float2 invPrev) {
    if (pw == 0 || ph == 0 || receiver >= 0) return pointSourceColor(h.xy);
    bool sky = h.z <= -0.9998;
    float3 p = camera + ray * (-h.z * farPlane);
    float level = camera.y - ray.y * receiver;
    p.y = 2 * level - p.y;
    float4 clip = mul(float4(p, 1), previous);
    if (!sky && clip.w <= 0) return pointSourceColor(h.xy);
    float2 prevSize = float2(pw, ph);
    float2 coord = h.xy * prevSize - 0.5;
    int2 cell = int2(floor(coord));
    float2 f = frac(coord);
    float2 gatherUV = (float2(cell) + 1.0) * invPrev;
    float4 depthTaps = previousDepth.GatherRed(pointHit, gatherUV);
    const float4 z = depthTaps.wzxy * farPlane;
    const bool4 matches = sky ? z >= farPlane * 0.9999
        : ((z > 0) & (abs(z - clip.w) < max(0.18, clip.w * 0.007)));
    const int4 px = cell.x + int4(0, 1, 0, 1);
    const int4 py = cell.y + int4(0, 0, 1, 1);
    const bool4 valid = matches & (px >= 0) & (px < int(pw)) & (py >= 0) & (py < int(ph));
    if (all(valid)) {
        return clamp(colors.SampleLevel(linearHistory, h.xy, 0).rgb, 0, 100);
    }
    const float4 weight = float4(1 - f.x, f.x, 1 - f.x, f.x) * float4(1 - f.y, 1 - f.y, f.y, f.y);
    float3 sum = 0;
    float support = 0;
    [unroll] for (int k = 0; k < 4; ++k) {
        if (!valid[k]) continue;
        sum += clamp(colors.Load(int3(px[k], py[k], 0)).rgb, 0, 100) * weight[k];
        support += weight[k];
    }
    return support > 0.1 ? sum / support : pointSourceColor(h.xy);
}

float4 main(float4 position : SV_Position, float3 unused : TEXCOORD0, float2 uv : TEXCOORD1) : SV_Target
{
    float4 h0 = hitAt(uv, 0);
    [branch] if (h0.z == 0) return 0;
    bool borrowed = h0.y < 0 && h0.w == 0;
    bool gap = h0.x < 0 && h0.w == 0;
    if (gap) h0.x = -1 - h0.x;

    uint dw, dh;
    depth.GetDimensions(dw, dh);
    const float centerDepth = depth.SampleLevel(pointHit, saturate(uv), 0);
    const bool water = dw > 0 ? centerDepth < 0 : h0.z < 0;
    const bool directWater = water && h0.z < 0 && h0.w > 0;

    // Glossy solids: retain established v3.1 resolve.
    [branch] if (!water) {
        float4 t0 = 0, sum = 0;
        float3 lo = 1e9, hi = -1e9;
        float aHi = 0;
        [unroll] for (int i = 0; i < 5; ++i) {
            float2 offset = float2(i == 3 ? 1 : (i == 4 ? -1 : 0), i == 1 ? 1 : (i == 2 ? -1 : 0));
            float4 tap = i == 0 ? h0 : hitAt(uv, offset);
            if (tap.w <= 0) continue;
            if (i != 0) {
                bool neighborWater = dw > 0 ? depth.SampleLevel(pointHit, saturate(uv + offset * texel), 0) < 0 : tap.z < 0;
                if (neighborWater) continue;
            }
            float a = saturate(tap.w);
            float3 c = pointSourceColor(tap.xy);
            float4 t = float4(c * a, a);
            float3 y = YCoCg(c);
            lo = min(lo, y);
            hi = max(hi, y);
            aHi = max(aHi, a);
            if (i == 0) t0 = t; else sum += t;
        }
        if (t0.w + sum.w <= 0) return 0;
        float4 current = lerp(t0, sum * 0.25, 1 - t0.w);
        float2 prevUV = reproject(uv, abs(h0.z) * farPlane);
        if (any(prevUV != saturate(prevUV))) return float4(current.rgb / max(current.w, 1e-4), current.w);
        float4 old = clamp(history.SampleLevel(linearHistory, min(prevUV, 1 - historyScale.zw) * historyScale.xy, 0),
                           0, float4(100, 100, 100, 1));
        old.w = clamp(old.w, (t0.w + sum.w) * 0.2 - ALPHA_FLOOR_SLACK, aHi + ALPHA_SLACK);
        old.rgb = RGB(clamp(YCoCg(old.rgb), lo, hi)) * old.w;
        float4 outPremul = lerp(current, old, HISTORY_KEEP);
        return float4(outPremul.rgb / max(outPremul.w, 1e-4), outPremul.w);
    }

    [branch] if (h0.w == 0 && !gap && !borrowed) return 0;

    [branch] if (directWater) {
        uint pw, ph, cw, ch;
        previousDepth.GetDimensions(pw, ph);
        colors.GetDimensions(cw, ch);
        if (pw != cw || ph != ch || dw == 0 || dh == 0 || any(colorScale != 1)) pw = ph = 0;
        uint hw, hh;
        previousHits.GetDimensions(hw, hh);
        if ((pw == 0 || ph == 0) && (hw == 0 || hh == 0)) {
            float a = saturate(h0.w);
            return float4(pointSourceColor(h0.xy), a);
        }
        float2 invPrev = pw > 0 ? rcp(float2(pw, ph)) : 0;
        float3 ray = receiverRay(uv);
        float receiver = centerDepth * farPlane;
        float3 c = sourceColor(h0, ray, receiver, pw, ph, invPrev);
        float a = saturate(h0.w);
        float4 current = float4(c * a, a);
        float4 clip = mul(float4(camera + ray * (-h0.z * farPlane), 1), previous);
        float2 prevUV = clip.xy / max(clip.w, 1e-5) * float2(0.5, -0.5) + 0.5;
        if (any(prevUV != saturate(prevUV))) return float4(c, a);

        float4 verifiedHistory = 0;
        if (hw > 0 && hh > 0 && all(historyScale.xy == 1) && all(sourceScale == 1) && all(prevUV >= 0) && all(prevUV < 1) && h0.z > -0.998 && clip.w > 0) {
            float2 coord = prevUV * float2(hw, hh) - 0.5;
            int2 cell = int2(floor(coord));
            float2 fraction = frac(coord);
            const float2 tapUV = (float2(cell) + 1) / float2(hw, hh);
            const bool sameSize = pw == hw && ph == hh;
            const float4 priorZ = previousHits.GatherBlue(pointHit, tapUV).wzxy;
            const float4 priorW = previousHits.GatherAlpha(pointHit, tapUV).wzxy;
            const float4 depthTaps = previousDepth.GatherRed(pointHit, tapUV).wzxy;
            const int4 px = cell.x + int4(0, 1, 0, 1);
            const int4 py = cell.y + int4(0, 0, 1, 1);
            const bool4 mask = (px >= 0) & (px < int(hw)) & (py >= 0) & (py < int(hh)) &
                (priorW > 0.1) & (priorZ < 0) &
                (abs(-priorZ * farPlane - clip.w) < max(0.5, clip.w * 0.012));
            if (any(mask)) {
                const float4 w = float4(1 - fraction.x, fraction.x, 1 - fraction.x, fraction.x) *
                                 float4(1 - fraction.y, 1 - fraction.y, fraction.y, fraction.y);
                [unroll] for (int k = 0; k < 4; ++k) {
                    if (!mask[k]) continue;
                    const int3 q = int3(px[k], py[k], 0);
                    if ((sameSize ? depthTaps[k] : previousDepth.Load(q)) >= 0) continue;
                    float4 v = history.Load(q);
                    if (v.w <= 0.1) continue;
                    verifiedHistory += float4(v.rgb * v.w, v.w) * w[k];
                }
            }
        }
        if (verifiedHistory.w > 0.01) {
            float3 low = YCoCg(c);
            float3 high = low;
            const float2 offsets[4] = {float2(0, 1), float2(0, -1), float2(1, 0), float2(-1, 0)};
            [unroll] for (int k = 0; k < 4; ++k) {
                float4 hk = hitAt(uv, offsets[k]);
                if (hk.w <= 0.1 || hk.z >= 0 || abs(hk.z - h0.z) * farPlane > max(0.5, -h0.z * farPlane * 0.015)) continue;
                float3 nc = pointSourceColor(hk.xy);
                float3 yc = YCoCg(nc);
                low = min(low, yc);
                high = max(high, yc);
            }
            float3 bounded = RGB(clamp(YCoCg(verifiedHistory.rgb / verifiedHistory.w), low, high));
            current.rgb = lerp(current.rgb, bounded * current.w, 0.75);
        }
        return float4(current.rgb / max(a, 1e-4), a);
    }

    // Water miss / tagged donor path.
    float4 center = h0;
    bool lower = center.y < 0 && center.y > -2.5 && center.w == 0;
    if (lower) center.y = -1 - center.y;
    float3 fallback = pointSourceColor(center.xy);
    float a = saturate(center.w);
    float4 outPremul = float4(fallback * a, a);
    float2 prevUV = reproject(uv, abs(center.z) * farPlane);
    if (any(prevUV != saturate(prevUV))) return float4(outPremul.rgb / max(outPremul.w, 1e-4), outPremul.w);
    if (gap && max(fallback.x, max(fallback.y, fallback.z)) < 0.3 && outPremul.w < 0.85)
        outPremul += float4(fallback, 1) * (0.85 - outPremul.w);
    if ((gap || borrowed) && outPremul.w < 0.4998) {
        float4 donors = (gap || lower) ? float4(fallback, 1) : 0;
        const float2 offsets[4] = {float2(0, 1), float2(0, -1), float2(1, 0), float2(-1, 0)};
        [unroll] for (int k = 0; k < 4; ++k) {
            float4 tap = hitAt(uv, offsets[k]);
            bool tagged = tap.x < 0 && tap.w == 0;
            bool lowerTap = tap.y < 0 && tap.y > -2.5 && tap.w == 0;
            if (!tagged && !lowerTap) continue;
            bool sameReceiver = dw > 0 ? depth.SampleLevel(pointHit, saturate(uv + offsets[k] * texel), 0) < 0 : tap.z < 0;
            if (!sameReceiver) continue;
            if (tagged) tap.x = -1 - tap.x;
            if (lowerTap) tap.y = -1 - tap.y;
            donors += float4(pointSourceColor(tap.xy), 1);
        }
        float3 donor = donors.rgb / max(donors.w, 1);
        float peak = max(donor.x, max(donor.y, donor.z));
        donor *= 0.3 / max(0.3, peak);
        float fill = (1 - smoothstep(0.3, 1.1, peak)) * saturate(donors.w * 0.5);
        outPremul += float4(donor, 1) * ((0.85 - outPremul.w) * fill);
    }
    return float4(outPremul.rgb / max(outPremul.w, 1e-4), outPremul.w);
}
