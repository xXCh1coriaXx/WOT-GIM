// EU anti_aliasing/taa.10 and .11 #10: TAA output back to HDR, now with a fixed contrast-adaptive sharpen.
// Reads the resolve output only, so the sharpening never enters the history.
cbuffer Globals : register(b0) { float4 toneMapper : packoffset(c15); };
cbuffer PerFrame : register(b1) {
    float4 taaParams : packoffset(c3);  // zw = 1 / screen
    float4 drr : packoffset(c8);
};
SamplerState pointSource : register(s0);
SamplerState pointLuminance : register(s1);
Texture2D<float4> source : register(t0);
Texture2D<float4> averageLuminance : register(t1);

static const float3 LUMA = float3(0.299, 0.587, 0.114);
static const float SHARPNESS = 0.7071;  // RCAS exp2(-0.5 stops): moderate, fixed
static const float RCAS_LIMIT = 0.1875;  // AMD's limit: (1/4) - (1/16)

float3 tap(float2 uv) { return max(source.SampleLevel(pointSource, uv, 0).rgb, 0); }

float4 main(float4 position : SV_Position, float3 unused : TEXCOORD0, float2 uv0 : TEXCOORD1) : SV_Target
{
    float2 uv = saturate(uv0) * drr.xy;
    float2 texel = taaParams.zw;
    float3 e = tap(uv);
    float3 b = tap(uv - float2(0, texel.y));
    float3 d = tap(uv - float2(texel.x, 0));
    float3 f = tap(uv + float2(texel.x, 0));
    float3 h = tap(uv + float2(0, texel.y));

    // RCAS on luma: this space is x / (1 + luma(x)), so every luma is in [0, 1).
    float bL = dot(b, LUMA), dL = dot(d, LUMA), eL = dot(e, LUMA), fL = dot(f, LUMA), hL = dot(h, LUMA);
    float low = min(min(bL, dL), min(fL, hL));
    float high = max(max(bL, dL), max(fL, hL));
    float hitLow = min(low, eL) / max(4 * high, 1e-5);
    float hitHigh = (1 - max(high, eL)) / (4 * low - 4);
    float lobe = max(-RCAS_LIMIT, min(max(-hitLow, hitHigh), 0)) * SHARPNESS;
    // AMD's noise guard: back off on isolated single-pixel spikes.
    float noise = 0.25 * (bL + dL + fL + hL) - eL;
    noise = saturate(abs(noise) / max(max(high, eL) - min(low, eL), 1e-5));
    lobe *= 1 - 0.5 * noise;
    float3 y = max((lobe * (b + d + f + h) + e) / (4 * lobe + 1), 0);

    // Stock inverse of #9.
    float luma = min(dot(y, LUMA), 0.999);
    float3 x = y / (1 - luma);
    float exposure = averageLuminance.SampleLevel(pointLuminance, float2(0, 0), 0).x / toneMapper.x;
    return float4(x * x * exposure, 0);
}
