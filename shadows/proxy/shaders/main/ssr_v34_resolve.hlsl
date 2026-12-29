// SSR v3.4 Resolve (ssr.10 #2 slot): fast, crisp temporal resolve for Ice, Glossy Solids & Water.
// Uses virtual-hit-depth reprojection (exact parallax on mirror-flat Glacier ice), normalized 5-tap neighbor
// support, subtle detail sharpening, and receiver clip.w depth-disocclusion rejection for moving tanks on ice.
cbuffer Globals : register(b0) {
    float4 historyScale : packoffset(c1);
    float2 sourceScale : packoffset(c3);
    float2 colorScale : packoffset(c4);
    float2 texel : packoffset(c6);
};
cbuffer PerFrame : register(b1) {
    float2 jitter : packoffset(c3);
};
cbuffer PerView : register(b2) {
    row_major float4x4 previous : packoffset(c20);
    row_major float4x4 corners : packoffset(c36);
    float3 camera : packoffset(c65);
    float farPlane : packoffset(c70);
};

SamplerState linearHistory : register(s0);
SamplerState pointHit : register(s1);
SamplerState pointColor : register(s2);

Texture2D<float4> hits : register(t0);
Texture2D<float4> colors : register(t1);
Texture2D<float4> history : register(t2);
Texture2D<float> depth : register(t3);
Texture2D<float> prevDepth : register(t4);

float3 reprojectW(float2 uv, float d) {
    uv -= jitter;
    float3 ray = lerp(lerp(corners[0].xyz, corners[1].xyz, uv.y),
                      lerp(corners[2].xyz, corners[3].xyz, uv.y), uv.x);
    float4 clip = mul(float4(camera + ray * d, 1), previous);
    float w = max(clip.w, 1e-5);
    return float3(saturate(clip.xy / w * float2(0.5, -0.5) + 0.5), clip.w);
}

float4 sampleCol(float4 h) {
    return float4(colors.SampleLevel(pointColor, saturate(h.xy) * colorScale, 0).rgb, h.w);
}

float4 main(float4 position : SV_Position, float3 unused : TEXCOORD0, float2 uv : TEXCOORD1) : SV_Target {
    // Batch the 5 compact hit reads first so non-reflective matte/sky tiles exit before color/history fetches.
    float4 hit = hits.SampleLevel(pointHit, saturate(uv) * sourceScale, 0);
    float4 h0 = hits.SampleLevel(pointHit, saturate(uv + float2(0, texel.y)) * sourceScale, 0);
    float4 h1 = hits.SampleLevel(pointHit, saturate(uv + float2(0, -texel.y)) * sourceScale, 0);
    float4 h2 = hits.SampleLevel(pointHit, saturate(uv + float2(texel.x, 0)) * sourceScale, 0);
    float4 h3 = hits.SampleLevel(pointHit, saturate(uv + float2(-texel.x, 0)) * sourceScale, 0);
    float weight = h0.w + h1.w + h2.w + h3.w;
    [branch] if (hit.w + weight <= 0.0 && hit.z <= 0.0) return 0;

    float4 center = sampleCol(hit);
    float4 t0 = sampleCol(h0);
    float4 t1 = sampleCol(h1);
    float4 t2 = sampleCol(h2);
    float4 t3 = sampleCol(h3);
    float4 sum = t0 * t0.w + t1 * t1.w + t2 * t2.w + t3 * t3.w;

    float cLuma = dot(center.rgb, 0.3333);
    float l0 = dot(t0.rgb, 0.3333);
    float l1 = dot(t1.rgb, 0.3333);
    float l2 = dot(t2.rgb, 0.3333);
    float l3 = dot(t3.rgb, 0.3333);
    float low = min(cLuma, min(min(l0, l1), min(l2, l3)));
    float high = max(cLuma, max(max(l0, l1), max(l2, l3)));
    float4 mean = sum / max(weight, 0.001);
    float4 current = lerp(center, mean, saturate(weight * 0.5) * (1.0 - center.w));

    // Parallax-accurate virtual-depth reprojection (matches mirror reflections on flat Glacier ice & water).
    float d = hit.z * farPlane;
    float2 prevUV = reprojectW(uv, d).xy;
    float2 address = min(prevUV, 1.0 - historyScale.zw) * historyScale.xy;
    float4 old = clamp(history.SampleLevel(linearHistory, address, 0), 0, float4(100, 100, 100, 1));
    float2 hitUV = saturate(hit.xy);
    float motion = saturate(length(reprojectW(hitUV, d).xy - hitUV) * 100.0);

    // Receiver disocclusion check (compares prevDepth against previous-camera clip.w).
    // Tolerance avoids false resets from half-res grazing-slope quantization while rejecting true disocclusions.
    if (motion < 0.55) {
        float curD = depth.SampleLevel(pointHit, saturate(uv), 0);
        if (curD > 0.0) {
            float3 recPrev = reprojectW(uv, curD * farPlane);
            float prevD = prevDepth.SampleLevel(pointHit, recPrev.xy, 0);
            if (prevD > 0.0 && recPrev.z > 0.1 && abs(prevD * farPlane - recPrev.z) > max(1.5, recPrev.z * 0.08)) {
                motion = 0.55;
            }
        } else {
            // Water is a clean mirror: history outside the range of the five current hits means the reflected object moved.
            // Averaging then left holes in front of a moving tank's reflection and a ghost behind it.
            float4 near = float4(h0.w, h1.w, h2.w, h3.w);
            float2 low2 = min(near.xy, near.zw), high2 = max(near.xy, near.zw);
            float least = min(hit.w, min(low2.x, low2.y)), most = max(hit.w, max(high2.x, high2.y));
            if (old.w < least - 0.35 || old.w > most + 0.35) motion = 1.0;
        }
    }

    float luma = dot(old.rgb, 0.3333);
    float blend = (luma < low || luma > high) ? 0.5 : 0.2;
    current = clamp(current, 0, float4(100, 100, 100, 1));
    return lerp(old, current, lerp(blend, 1.0, motion));
}
