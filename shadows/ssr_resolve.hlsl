// EU ssr.10 #2. Reuse the stock five-hit cross for colour bounds and detail.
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
SamplerState linearHistory : register(s0);
SamplerState pointHit : register(s1);
SamplerState pointColor : register(s2);
Texture2D<float4> hits : register(t0);
Texture2D<float4> colors : register(t1);
Texture2D<float4> history : register(t2);

float2 reproject(float2 uv, float depth)
{
    uv -= jitter;
    float3 ray = lerp(lerp(corners[0].xyz, corners[1].xyz, uv.y),
                      lerp(corners[2].xyz, corners[3].xyz, uv.y), uv.x);
    float4 clip = mul(float4(camera + ray * depth, 1), previous);
    return saturate(clip.xy / max(clip.w, 1e-5) * float2(0.5, -0.5) + 0.5);
}

float4 reflection(float4 hit)
{
    return float4(colors.SampleLevel(pointColor, saturate(hit.xy) * colorScale, 0).rgb, hit.w);
}

float4 main(float4 position : SV_Position, float3 unused : TEXCOORD0, float2 uv : TEXCOORD1) : SV_Target
{
    // Batch the 5 compact hit reads first so non-reflective tiles skip the neighbour colour and history taps.
    float4 hit = hits.SampleLevel(pointHit, saturate(uv) * sourceScale, 0);
    float4 h0 = hits.SampleLevel(pointHit, saturate(uv + float2(0, texel.y)) * sourceScale, 0);
    float4 h1 = hits.SampleLevel(pointHit, saturate(uv + float2(0, -texel.y)) * sourceScale, 0);
    float4 h2 = hits.SampleLevel(pointHit, saturate(uv + float2(texel.x, 0)) * sourceScale, 0);
    float4 h3 = hits.SampleLevel(pointHit, saturate(uv + float2(-texel.x, 0)) * sourceScale, 0);
    float weight = h0.w + h1.w + h2.w + h3.w;
    float4 center = reflection(hit);
    // Same result as the full path there: depth 0 forces motion = 1, so the output is the clamped centre colour.
    [branch] if (hit.w + weight <= 0 && hit.z <= 0) return clamp(float4(center.rgb, 0), 0, 100);

    float4 t0 = reflection(h0);
    float4 t1 = reflection(h1);
    float4 t2 = reflection(h2);
    float4 t3 = reflection(h3);
    float4 sum = t0 * t0.w + t1 * t1.w + t2 * t2.w + t3 * t3.w;
    float cLuma = dot(center.rgb, 0.33);
    float l0 = dot(t0.rgb, 0.33);
    float l1 = dot(t1.rgb, 0.33);
    float l2 = dot(t2.rgb, 0.33);
    float l3 = dot(t3.rgb, 0.33);
    float low = min(cLuma, min(min(l0, l1), min(l2, l3)));
    float high = max(cLuma, max(max(l0, l1), max(l2, l3)));
    float4 mean = sum / max(weight, 0.001);
    float4 current = lerp(center, mean, saturate(weight * 0.5) * (1 - center.w));

    float depth = hit.z * farPlane;
    float2 address = min(reproject(uv, depth), 1 - historyScale.zw) * historyScale.xy;
    float4 old = clamp(history.SampleLevel(linearHistory, address, 0), 0, float4(100, 100, 100, 1));
    float2 hitUV = saturate(hit.xy);
    float motion = saturate(length(reproject(hitUV, depth) - hitUV) * 100);
    float luma = dot(old.rgb, 0.33);
    // Preserve the stock history weights and coverage.
    float blend = luma < low || luma > high ? 0.5 : 0.2;
    // Fade sharpening at misses and cap the adjustment per channel to limit halos.
    float support = saturate(weight * 0.5) * center.w;
    float3 detail = center.rgb - mean.rgb;
    current.rgb += clamp(detail * 0.4, -0.18 * current.rgb, 0.18 * current.rgb) * support;
    current = clamp(current, 0, float4(100, 100, 100, 1));
    return lerp(old, current, lerp(blend, 1, motion));
}
