// Emits straight color into the engine's existing SrcAlpha/InvSrcAlpha
// merge target, which already contains probe radiance.
Texture2D<float4> ssr : register(t0);
Texture2D<float4> hits : register(t1);
Texture2D<float> signedDepth : register(t2);
Texture2D<float4> mirror : register(t3);
SamplerState engineSampler : register(s0);
cbuffer MergeFrame : register(b0) { float2 ssrScale : packoffset(c8); };
cbuffer Calibration : register(b1) { float4 gain; float plane; };
cbuffer TraceFrame : register(b2) { float2 jitter : packoffset(c3); };
cbuffer TraceView : register(b3) {
    float4 corners[4] : packoffset(c36);
    float3 camera : packoffset(c65);
    float farPlane : packoffset(c70);
};
float4 main(float4 position : SV_Position, float2 uv : TEXCOORD0) : SV_Target {
    const float4 s = ssr.SampleLevel(engineSampler, saturate(uv) * ssrScale, 0);
    if (any(ssrScale != 1)) return s;
    const int2 p = int2(position.xy);
    const float d = signedDepth.Load(int3(p, 0));
    if (d >= 0) return s;

    const float4 h = hits.Load(int3(p, 0));
    const bool direct = h.w > .01 && h.z < 0;
    const float ssrAlpha = saturate(s.a);
    if (direct && ssrAlpha == 1) return s;

    const float2 u = uv - jitter;
    const float3 ray = lerp(lerp(corners[0].xyz, corners[1].xyz, u.y),
                            lerp(corners[2].xyz, corners[3].xyz, u.y), u.x);
    if (abs(camera.y - ray.y * d * farPlane - plane) > .05) return s;
    const float angle = 1 - saturate((saturate(-normalize(ray).y) - .7) * 10);
    const float demand = direct ? max(angle - ssrAlpha, 0) : angle;
    if (demand <= 0) return s;

    const float receiverDepth = max(-d * farPlane, .1);
    float3 radiance = 0;
    float coverage = 0;
    [unroll] for (int y = 0; y < 2; ++y) {
        [unroll] for (int x = 0; x < 2; ++x) {
            const float4 sample = mirror.Load(int3(p * 2 + int2(x, y), 0));
            if (sample.a > receiverDepth) {
                radiance += sample.rgb * gain.rgb * .25;
                coverage += .25;
            }
        }
    }

    const float planarAlpha = coverage * demand;
    if (planarAlpha <= 0) return s;
    const float ssrWeight = direct ? ssrAlpha : ssrAlpha * (1 - planarAlpha);
    const float opacity = saturate(ssrWeight + planarAlpha);
#ifdef PLANAR_DIAGNOSTIC
    return float4(1, .1, 0, 1);
#else
    return float4((s.rgb * ssrWeight + radiance * demand) / opacity, opacity);
#endif
}
