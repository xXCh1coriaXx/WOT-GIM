// Fast TSSAA (fast_taa.cpp). ps_resolve replaces the game's taa#9 (into TAA space) and taa#1 (resolve) in one draw
// into the game's own RGBA16F history; ps_output replaces taa#10 (back to HDR) and sharpens.
// b0, b2 and b3 are the game's constant buffers, t1..t3 its textures, as bound for taa#1. Bench: taa-v5/.
cbuffer Globals : register(b0) {
    float4 tapWeights[3] : packoffset(c6);  // this frame's jitter as 3x3 weights: centre, then (-1,-1) row by row
    float4 toneMapper : packoffset(c15);
};
cbuffer PerScreen : register(b2) { float4 screen : packoffset(c0); };  // size, 1 / size
cbuffer PerView : register(b3) {
    float4 farNear : packoffset(c69);
    float4 farPlane : packoffset(c70);
};
cbuffer FastTaa : register(b4) { float sharpness; };  // RCAS strength, 0..1 (TAASharpness / 10)

Texture2D<float4> input : register(t0);      // resolve: the game's HDR target. output: the resolved history.
Texture2D<float4> history : register(t1);    // resolve: rgb in TAA space, a = samples in the average / 32
Texture2D<float2> velocity : register(t2);
Texture2D<float> hiZ : register(t3);
Texture2D<float4> averageLuminance : register(t5);
Texture2D<float2> revealage : register(t6);  // gpu_particles/resolve_oit#4: x = optical depth (unbound = 0)
Texture2D<float> lastDepth : register(t7);   // resolve: SV_Target1 of the last frame (unbound = 0 = drop all history)
SamplerState pointClamp : register(s0);
SamplerState linearClamp : register(s2);

static const float3 LUMA = float3(0.299, 0.587, 0.114);
// Samples averaged on still, slow and moving pixels. 32 covers eight passes of the game's 4 jitter positions.
static const float STILL = 32, SLOW = 10, MOVING = 3;
static const float STILL_SPEED = 0.04, SLOW_SPEED = 0.5;  // pixels per frame
static const float SHARP = -0.4;         // Catmull-Rom tension: -0.5 already draws faint halos after a few frames
static const float NEARER = 0.9;         // a surface is in front of another below this share of its depth
static const float APART = 2;            // pixels per frame between two surfaces that share an edge
static const float RCAS_LIMIT = 0.0625;  // AMD allows 0.1875; real detail is kept, so it needs less

// The game's luma curve sqrt(L) / (1 + sqrt(L)) on a hue-preserving colour: one root per tap, not three.
float3 encode(float3 rgb, float exposure)
{
    rgb = min(rgb, 65000) * exposure;
    float s = sqrt(max(dot(rgb, LUMA), 1e-7));
    return rgb / (s + s * s);
}

float3 tap(float2 uv, int2 offset, float exposure)
{
    return encode(input.SampleLevel(pointClamp, uv, 0, offset).rgb, exposure);
}

// In front of the surface at `depth` stood something at `before` last frame. Did it go away? Beside a still edge the
// jitter alone moves a surface in and out of the 3x3, so look for it in 4x4 and more, moving as this pixel does.
bool uncovered(int2 pixel, float2 uv, float before, float2 offset)
{
    const int2 corner[4] = { int2(-2, -1), int2(0, -2), int2(1, 0), int2(-1, 1) };  // upper left texel of each 2x2
    float nearest = 1e9;
    int2 at = 0;
    [unroll] for (int i = 0; i < 4; ++i) {
        float4 d = abs(hiZ.GatherRed(pointClamp, uv + (corner[i] + 0.5) * screen.zw));
        float m = min(min(d.x, d.y), min(d.z, d.w));
        if (m < nearest) {
            nearest = m;
            at = corner[i] + (m == d.w ? int2(0, 0) : m == d.z ? int2(1, 0) : m == d.x ? int2(0, 1) : int2(1, 1));
        }
    }
    if (before < nearest * NEARER) return true;
    float2 apart = abs(velocity.Load(int3(pixel + at, 0)) - offset) * screen.xy;
    return max(apart.x, apart.y) > 0.1;
}

float4 ps_resolve(float4 pos : SV_Position, float3 unused : TEXCOORD0, float2 uv : TEXCOORD1,
                  out float depth : SV_Target1) : SV_Target0
{
    float2 texel = screen.zw;
    int2 pixel = int2(pos.xy);
    float exposure = toneMapper.x / averageLuminance.Load(int3(0, 0, 0)).x;

    // The 3x3 gives the neighbourhood and the pixel centre rebuilt with the game's jitter weights (its pixel filter).
    float3 current = encode(input.SampleLevel(pointClamp, uv, 0).rgb, exposure);
    float3 taps[8] = { tap(uv, int2(-1, -1), exposure), tap(uv, int2(0, -1), exposure), tap(uv, int2(1, -1), exposure),
                       tap(uv, int2(-1, 0), exposure), tap(uv, int2(1, 0), exposure),
                       tap(uv, int2(-1, 1), exposure), tap(uv, int2(0, 1), exposure), tap(uv, int2(1, 1), exposure) };
    const float weights[8] = { tapWeights[0].y, tapWeights[0].z, tapWeights[0].w, tapWeights[1].x,
                               tapWeights[1].y, tapWeights[1].z, tapWeights[1].w, tapWeights[2].x };
    float3 mean = current, square = current * current, high = current;
    float3 rebuilt = current * tapWeights[0].x;
    float total = tapWeights[0].x;
    [unroll] for (int i = 0; i < 8; ++i) {
        mean += taps[i];
        square += taps[i] * taps[i];
        high = max(high, taps[i]);
        rebuilt += taps[i] * weights[i];
        total += weights[i];
    }
    mean /= 9;
    rebuilt /= total;

    // Motion vector of the closest surface: 7 of the 3x3 depths in two gathers, w z / x y = (0,0) (1,0) / (0,1) (1,1).
    float4 a = abs(hiZ.GatherRed(pointClamp, uv - 0.5 * texel));
    float4 b = abs(hiZ.GatherRed(pointClamp, uv + 0.5 * texel));
    float nearest = a.y;
    int2 at = 0;
    if (a.x < nearest) { nearest = a.x; at = int2(-1, 0); }
    if (a.z < nearest) { nearest = a.z; at = int2(0, -1); }
    if (a.w < nearest) { nearest = a.w; at = int2(-1, -1); }
    if (b.x < nearest) { nearest = b.x; at = int2(0, 1); }
    if (b.z < nearest) { nearest = b.z; at = int2(1, 0); }
    if (b.y < nearest) { nearest = b.y; at = int2(1, 1); }
    depth = nearest;
    const float4 fresh = float4(rebuilt, 1.0 / 32);
    if (a.y <= farNear.z * 1.0001 / farPlane.x) return fresh;  // at the near plane, as taa#1

    float2 offset = velocity.Load(int3(pixel + at, 0));
    [branch] if (nearest < a.y * NEARER) {  // behind an edge: do not follow a surface that moves away from this one
        float2 own = velocity.Load(int3(pixel, 0));
        float2 apart = abs(own - offset) * screen.xy;
        if (max(apart.x, apart.y) > APART) { offset = own; nearest = a.y; }
    }
    float2 previous = uv - offset;
    if (any(previous != saturate(previous))) return fresh;
    float4 last = lastDepth.GatherRed(pointClamp, previous);
    float before = min(min(last.x, last.y), min(last.z, last.w));
    [branch] if (before < nearest * NEARER) {
        if (uncovered(pixel, uv, before, offset)) return fresh;
    }
    float2 motion = abs(uv - previous) * screen.xy;
    float speed = max(motion.x, motion.y);
    bool moving = speed > STILL_SPEED;

    float4 past;
    [branch] if (speed > 0.02) {  // Catmull-Rom, corners dropped
        float2 position = previous * screen.xy;
        float2 base = floor(position - 0.5) + 0.5;
        float2 f = position - base;
        float2 w0 = SHARP * f * (1 + f * (f - 2));
        float2 w1 = 1 + f * f * ((SHARP + 2) * f - (SHARP + 3));
        float2 w2 = f * (-SHARP + f * ((2 * SHARP + 3) - (SHARP + 2) * f));
        float2 w3 = SHARP * f * f * (1 - f);
        float2 w12 = w1 + w2;
        float2 p0 = (base - 1) * texel;
        float2 p3 = (base + 2) * texel;
        float2 p12 = (base + w2 / w12) * texel;
        past = history.SampleLevel(linearClamp, p12, 0);
        past.rgb *= w12.x * w12.y;
        past.rgb += history.SampleLevel(linearClamp, float2(p12.x, p0.y), 0).rgb * (w12.x * w0.y);
        past.rgb += history.SampleLevel(linearClamp, float2(p12.x, p3.y), 0).rgb * (w12.x * w3.y);
        past.rgb += history.SampleLevel(linearClamp, float2(p0.x, p12.y), 0).rgb * (w0.x * w12.y);
        past.rgb += history.SampleLevel(linearClamp, float2(p3.x, p12.y), 0).rgb * (w3.x * w12.y);
        past.rgb /= w12.x * w12.y + w12.x * (w0.y + w3.y) + w12.y * (w0.x + w3.x);
    } else {
        past = history.Load(int3(pos.xy, 0));
    }

    float3 box = sqrt(max(square / 9 - mean * mean, 0)) * (moving ? 1.25 : 1) + 0.002;
    // Never above the brightest sample: beside a lamp the spread reaches past the encoding's white, which ps_output
    // turns into light a hundred times too bright (a glow that flickers as the camera moves).
    float3 clipped = clamp(past.rgb, mean - box, min(mean + box, high));
    float3 change = abs(clipped - past.rgb);
    // Clipped history (a new shadow, light or surface) and particles leave no samples worth keeping.
    float lost = max(saturate(max(change.r, max(change.g, change.b)) * (moving ? 6.0 : 3.5)),
                     revealage.Load(int3(pos.xy, 0)).x);

    // Whole numbers only: a smoothly varying alpha defeats the GPU's colour compression (about 8 us at 2560x1369).
    float samples = past.a * 32 + 1;
    samples = samples > 16.5 ? STILL : samples;
    samples = min(samples, moving ? (speed < SLOW_SPEED ? SLOW : MOVING) : STILL);
    samples = round(max(1, min(samples, 1 / max(lost, 0.01))));
    float weight = 1 / samples;
    // The rebuilt centre hides the aliasing of a short average; on still pixels it also steadies leaves and wires.
    current = lerp(current, rebuilt, saturate(moving ? 2.4 * weight : max(0.7, 3 * weight)));
    return float4(max(lerp(clipped, current, weight), 0), samples / 32);
}

// FidelityFX RCAS on luma.
float3 sharpen(float3 e, float2 uv)
{
    float3 b = max(input.SampleLevel(pointClamp, uv, 0, int2(0, -1)).rgb, 0);
    float3 d = max(input.SampleLevel(pointClamp, uv, 0, int2(-1, 0)).rgb, 0);
    float3 f = max(input.SampleLevel(pointClamp, uv, 0, int2(1, 0)).rgb, 0);
    float3 h = max(input.SampleLevel(pointClamp, uv, 0, int2(0, 1)).rgb, 0);

    float bL = dot(b, LUMA), dL = dot(d, LUMA), eL = dot(e, LUMA), fL = dot(f, LUMA), hL = dot(h, LUMA);
    float low = min(min(bL, dL), min(fL, hL));
    float high = max(max(bL, dL), max(fL, hL));
    float hitLow = min(low, eL) / max(4 * high, 1e-5);
    float hitHigh = (1 - max(high, eL)) / (4 * low - 4);
    float lobe = max(-RCAS_LIMIT, min(max(-hitLow, hitHigh), 0)) * sharpness;
    float noise = 0.25 * (bL + dL + fL + hL) - eL;  // AMD's guard: back off on single-pixel spikes
    noise = saturate(abs(noise) / max(max(high, eL) - min(low, eL), 1e-5));
    lobe *= 1 - 0.5 * noise;

    return max((lobe * (b + d + f + h) + e) / (4 * lobe + 1), 0);
}

float4 ps_output(float4 pos : SV_Position, float3 unused : TEXCOORD0, float2 uv : TEXCOORD1) : SV_Target
{
    float3 e = max(input.Load(int3(pos.xy, 0)).rgb, 0);
    float3 y = e;
    [branch] if (sharpness > 0) y = sharpen(e, uv);
    float luma = dot(y, LUMA);
    float inverse = 1 / max(1 - luma, 0.001);
    float average = history.Load(int3(0, 0, 0)).x;  // taa#10 has the average luminance in t1
    return float4(y * (luma * inverse * inverse * average / toneMapper.x), 0);
}

// Draws a late #9 (fast_taa.cpp, DrawSkipped).
void vs_triangle(uint id : SV_VertexID, out float4 pos : SV_Position, out float3 unused : TEXCOORD0, out float2 uv : TEXCOORD1)
{
    uv = float2((id << 1) & 2, id & 2);
    pos = float4(uv * float2(2, -2) + float2(-1, 1), 0, 1);
    unused = 0;
}
