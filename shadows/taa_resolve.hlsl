// EU anti_aliasing/taa.10 and .11 #1: TSSAA resolve, same bindings as the stock stage.
// Colour arrives in the #9 space: sqrt(exposed HDR) / (1 + luma), so the blend is already luma-weighted.
// Changes from stock: Catmull-Rom history (no bilinear smear), YCoCg variance clip (less ghosting),
// closest depth over a 1 px cross (stock used 2 px, which haloed thin edges), velocity-scaled feedback.
cbuffer Globals : register(b0) {
    float4 tapOffsets[5] : packoffset(c1);
    float4 tapWeights[3] : packoffset(c6);
    float4 historyDRR : packoffset(c12);
};
cbuffer PerFrame : register(b1) {
    float4 taaParams : packoffset(c3);  // zw = 1 / screen
    float4 drr : packoffset(c8);
};
cbuffer PerScreen : register(b2) { float4 screen : packoffset(c0); };
cbuffer PerView : register(b3) {
    float4 farNear : packoffset(c69);
    float4 farPlane : packoffset(c70);
};
SamplerState pointClamp : register(s0);
SamplerState sourceSampler : register(s1);
SamplerState historySampler : register(s2);  // linear, wrap: every tap is clamped inside the texture
Texture2D<float4> source : register(t0);
Texture2D<float4> history : register(t1);
Texture2D<float4> velocity : register(t2);
Texture2D<float4> hiZ : register(t3);
Texture2D<uint2> stencil : register(t4);

static const float STATIC_FEEDBACK = 0.1;   // stock floor 0.125: a little more history when still
static const float MOVING_FEEDBACK = 0.3;   // stock cap 0.5 (reached on contrast, not motion)
static const float STENCIL_CLASS_BOOST = 0.35;  // stock: stencil class 11 keeps at least 35 % current

float3 toYCoCg(float3 c) { return float3(dot(c, float3(0.25, 0.5, 0.25)), dot(c, float3(0.5, 0, -0.5)), dot(c, float3(-0.25, 0.5, -0.25))); }
float3 toRGB(float3 c) { return float3(c.x + c.y - c.z, c.x + c.z, c.x - c.y - c.z); }

float3 historyTap(float2 uv, float2 low, float2 high)
{
    return history.SampleLevel(historySampler, clamp(uv, low, high), 0).rgb;
}

// Five-tap Catmull-Rom (corners dropped), positions clamped so the wrap sampler never crosses an edge.
float3 catmullRom(float2 uv)
{
    float2 size = screen.xy * historyDRR.xy;
    float2 texel = screen.zw;
    float2 low = 0.5 * texel;
    float2 high = historyDRR.xy - 0.5 * texel;
    float2 position = uv * screen.xy;
    float2 center = floor(position - 0.5) + 0.5;
    float2 f = position - center;
    float2 w0 = f * (-0.5 + f * (1.0 - 0.5 * f));
    float2 w1 = 1.0 + f * f * (-2.5 + 1.5 * f);
    float2 w2 = f * (0.5 + f * (2.0 - 1.5 * f));
    float2 w3 = f * f * (-0.5 + 0.5 * f);
    float2 w12 = w1 + w2;
    float2 p0 = (center - 1.0) * texel;
    float2 p3 = (center + 2.0) * texel;
    float2 p12 = (center + w2 / w12) * texel;
    float3 sum = historyTap(float2(p12.x, p0.y), low, high) * (w12.x * w0.y)
               + historyTap(float2(p0.x, p12.y), low, high) * (w0.x * w12.y)
               + historyTap(p12, low, high) * (w12.x * w12.y)
               + historyTap(float2(p3.x, p12.y), low, high) * (w3.x * w12.y)
               + historyTap(float2(p12.x, p3.y), low, high) * (w12.x * w3.y);
    float weight = w12.x * w0.y + w0.x * w12.y + w12.x * w12.y + w3.x * w12.y + w12.x * w3.y;
    return max(sum / weight, 0);
}

float4 main(float4 position : SV_Position, float3 unused : TEXCOORD0, float2 uv0 : TEXCOORD1) : SV_Target
{
    float2 uv = saturate(uv0);
    float2 sourceUV = uv * drr.xy;
    float2 offsets[9] = {
        float2(0, 0), tapOffsets[0].zw, tapOffsets[1].xy, tapOffsets[1].zw, tapOffsets[2].xy,
        tapOffsets[2].zw, tapOffsets[3].xy, tapOffsets[3].zw, tapOffsets[4].xy,
    };
    float weights[9] = {
        tapWeights[0].x, tapWeights[0].y, tapWeights[0].z, tapWeights[0].w, tapWeights[1].x,
        tapWeights[1].y, tapWeights[1].z, tapWeights[1].w, tapWeights[2].x,
    };

    // Engine's jitter-aware reconstruction filter, plus YCoCg moments and min/max of the 3x3.
    float3 filtered = 0;
    float3 m1 = 0;
    float3 m2 = 0;
    float3 low = 1e9;
    float3 high = -1e9;
    [unroll] for (int i = 0; i < 9; ++i) {
        float3 c = source.SampleLevel(sourceSampler, sourceUV + offsets[i], 0).rgb;
        filtered += c * weights[i];
        float3 y = toYCoCg(c);
        m1 += y;
        m2 += y * y;
        low = min(low, y);
        high = max(high, y);
    }

    // Closest depth (Hi-Z: smaller = nearer) over a 1 px X picks the motion vector.
    float2 texel = taaParams.zw;
    float2 bestUV = uv0;
    float best = abs(hiZ.SampleLevel(pointClamp, sourceUV, 0).x);
    float2 corners[4] = { float2(1, 1), float2(-1, 1), float2(-1, -1), float2(1, -1) };
    [unroll] for (int j = 0; j < 4; ++j) {
        float2 cornerUV = uv0 + corners[j] * texel;
        float depth = abs(hiZ.SampleLevel(pointClamp, saturate(cornerUV) * drr.xy, 0).x);
        if (depth < best) { best = depth; bestUV = cornerUV; }
    }
    float2 motion = velocity.SampleLevel(pointClamp, saturate(bestUV) * drr.xy, 0).xy;

    // Stock gate kept exactly: pixels it skipped still get the filtered current frame only.
    float gate = farNear.z * 1.0001 / farPlane.x;
    [branch] if (abs(hiZ.SampleLevel(pointClamp, sourceUV - motion, 0).x) <= gate)
        return float4(filtered, 1);

    float2 previous = uv0 - motion;
    bool offscreen = any(previous != saturate(previous));
    float3 past = offscreen ? filtered : catmullRom(min(previous, 1 - historyDRR.zw) * historyDRR.xy);

    // Variance box (mean +- gamma sigma), tighter in motion, never wider than min/max.
    float speed = length(motion * screen.xy);
    float moving = saturate(speed * 0.25);
    float3 mean = m1 / 9;
    float3 sigma = sqrt(max(m2 / 9 - mean * mean, 0));
    float gamma = lerp(1.25, 0.75, moving);
    float3 boxLow = max(mean - gamma * sigma, low);
    float3 boxHigh = min(mean + gamma * sigma, high);
    float3 center = 0.5 * (boxLow + boxHigh);
    float3 extent = 0.5 * (boxHigh - boxLow) + 1e-4;
    float3 offset = toYCoCg(past) - center;
    float3 unit = abs(offset / extent);
    float outside = max(unit.x, max(unit.y, unit.z));
    float3 clipped = outside > 1 ? toRGB(center + offset / outside) : past;

    uint stencilClass = stencil.Load(int3(sourceUV * screen.xy, 0)).y & 15;
    float feedback = lerp(STATIC_FEEDBACK, MOVING_FEEDBACK, moving);
    feedback = offscreen ? 1 : feedback;
    feedback += (stencilClass == 11 ? STENCIL_CLASS_BOOST : 0) * (1 - feedback);
    return float4(max(lerp(clipped, filtered, feedback), 0), 1);
}
