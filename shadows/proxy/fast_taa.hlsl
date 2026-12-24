// Fast TSSAA (fast_taa.cpp), two versions. V8 (cs_constants, cs_resolve, ps_output_points) is at the end of the file.
// V5.5.2 stands in when a V8 shader or texture cannot be made: ps_resolve replaces the game's taa#9 (into TAA space) and taa#1 (resolve) in one draw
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

// V8. Every pixel keeps 2x2 luma points at -+.25 px (RGBA8: top left, top right, bottom left, bottom right) and, at normal
// size, its hue and sample count (RGB10A2: r and g share, samples / 32, smoke in the last 3 frames), all in textures of ours:
// the game's history is neither read nor written. The depth comes with its surface's motion (R16_UINT, see surface()). A point p of the picture shows up at p + jitter.
// cs_resolve: t0 the HDR target, t1 the last hue and count. ps_output_points: t0 hue, t8 the points, t9 the constants.
Texture2D<float4> oldPoints : register(t8);  // resolve: the last frame's points. output: this frame's.
Texture2D<uint> lastSurface : register(t7);
static const float SPLAT = 8.2;              // Gaussian (1/px^2) that puts this frame's samples on the points
static const float OLD = 0.25;               // weight of one old frame on a point; the splat's mean weight is about the same
static const float WALKING = 8, FAST = 4;    // most samples kept below and above FAST_SPEED; STILL and SLOW as above
static const float REST_SPEED = 0.004, THIN_SPEED = 0.028, FADE_SPEED = 0.2, FAST_SPEED = 2;  // pixels per frame: still below the first (sky: the second, up to which thin lines are looked for); from the second to the third the most samples fall from STILL to SLOW
static const float FAR = 0.98;                                           // from this depth on: sky
static const float LIGHT = 0.85, LIGHT_MIN = 0.008;            // lighting check: share of the local spread, and a floor
static const int SAME_MOTION = 1;                                          // steps of surface()'s motion
static const float EDGE_SPEED = 2;                                         // pixels per frame up to which a thin edge that the jitter missed is trusted to be still there
static const uint THIN = 60;                                               // motion codes from here on: a thin line (hit, or missed 1, 2, 3 frames in a row) on a still pixel
static const float MISSED_LIGHT = 1.3;                                      // LIGHT where an edge was in front last frame and is still trusted: the jitter missed it. Not on still thin lines, where a shadow would linger
static const float THIN_LIGHT = 0.92, THIN_SPARK = 0.25;                   // LIGHT and SPARK there: most frames miss a line's glint
static const float SMOKY = 0.003, SPARK = 0.035, MOVING_LIGHT = 3;         // particle cover that counts; light above the 3x3, as a share of what is left to 1; samples kept
static const float SMOKE_COVER = 1.7, SMOKE_MOST = 12;                   // samples kept in smoke: SMOKE_COVER / its optical depth, from MOVING_LIGHT to SMOKE_MOST
static const float SIDE_NEW = 0.4375, SIDE = 0.21;                           // output filter: weight of the 8 outer points for a pixel with 1 or 2 samples, and for all others

// What is the same for the whole frame: splat weights of the 3 columns and rows for either point, jitter, exposure, dither phase.
RWStructuredBuffer<float4> constantsOut : register(u0);
[numthreads(1, 1, 1)]
void cs_constants()
{
    float4 taps = log(max(float4(tapWeights[1].yw, tapWeights[1].x, tapWeights[0].z), 1e-6));  // zeros would give NaN, which stays in the history
    float2 jitter = (taps.xy - taps.zw) / (4 * 1.753);
    float3 left = float3(-1, 0, 1) - (jitter.x - 0.25), right = left - 0.5, upper = float3(-1, 0, 1) - (jitter.y - 0.25), lower = upper - 0.5;
    left = exp(-SPLAT * left * left); right = exp(-SPLAT * right * right);
    upper = exp(-SPLAT * upper * upper); lower = exp(-SPLAT * lower * lower);
    left.z = right.x = upper.z = lower.x = 0;  // across the pixel: under 1 % even with 16 jitters, so cs_resolve leaves them out
    float2 sum = float2(dot(left, 1), dot(right, 1));
    constantsOut[0] = float4(left, jitter.x);
    constantsOut[1] = float4(right, jitter.y);
    constantsOut[2] = float4(upper, toneMapper.x / averageLuminance.Load(int3(0, 0, 0)).x);
    constantsOut[3] = float4(lower, frac(constantsOut[3].w + 0.61803399));  // a new dither phase every frame, never repeating
    constantsOut[4] = float4(sum * dot(upper, 1), sum * dot(lower, 1));
}

StructuredBuffer<float4> constants : register(t9);
RWTexture2D<unorm float4> colorOut : register(u0);
RWTexture2D<uint> depthOut : register(u1);
RWTexture2D<unorm float4> pointsOut : register(u2);
#ifndef TAA_GROUP
#define TAA_GROUP 16
#endif
static const uint GROUP = TAA_GROUP, SPAN = GROUP + 2;  // as in DispatchResolve()
groupshared uint tile[SPAN * SPAN];  // half floats: depth over luma, whose sign says smoke
#ifdef TAA_UNPACKED  // the same values, converted once instead of at every read
groupshared float lights[SPAN * SPAN];
float light(uint i) { return lights[i]; }
#else
float light(uint i) { return abs(f16tof32(tile[i])); }
#endif

// Two by two pixels of the group and its border, from the block's upper left one.
void fillBlock(uint2 p, int2 corner, float3 toLuma)
{
    float2 at = (corner + int2(p) + 1) * screen.zw;
#ifdef TAA_LOADS  // four whole texels instead of three gathers, in the order of a gather
    int2 last = int2(screen.xy) - 1, lo = clamp(corner + int2(p), 0, last), hi = clamp(corner + int2(p) + 1, 0, last);
    float3 x = input.Load(int3(lo.x, hi.y, 0)).rgb, y = input.Load(int3(hi, 0)).rgb, z = input.Load(int3(hi.x, lo.y, 0)).rgb, w = input.Load(int3(lo, 0)).rgb;
    float4 red = float4(x.r, y.r, z.r, w.r), green = float4(x.g, y.g, z.g, w.g), blue = float4(x.b, y.b, z.b, w.b);
#else
    float4 red = input.GatherRed(pointClamp, at), green = input.GatherGreen(pointClamp, at), blue = input.GatherBlue(pointClamp, at);
#endif
    float4 root = sqrt(clamp(red * toLuma.x + green * toLuma.y + blue * toLuma.z, 1e-6, 1e9)), l = root / (1 + root);  // a NaN becomes 1e-6
    float4 depths = abs(hiZ.GatherRed(pointClamp, at));
    l = revealage.GatherRed(pointClamp, at) > SMOKY ? -l : l;
    uint4 v = f32tof16(l) | f32tof16(depths) << 16;
    uint i = p.y * SPAN + p.x;
    tile[i] = v.w; tile[i + 1] = v.z; tile[i + SPAN] = v.x; tile[i + SPAN + 1] = v.y;
#ifdef TAA_UNPACKED
    l = abs(f16tof32(v));
    lights[i] = l.w; lights[i + 1] = l.z; lights[i + SPAN] = l.x; lights[i + SPAN + 1] = l.y;
#endif
}

// One axis of the 4x4 old points. f = place of this pixel's first point between two old ones, odd = the old one is the second of
// its texel. Catmull-Rom where all 4 points are there, a parabola through 3 otherwise: neither shifts the picture.
void axis(float f, bool odd, out float4 first, out float4 second)
{
    float a = -0.5 * f * (1 - f), b = 1 - f;
    float4 cubic = float4(a * b, 1 + f * f * (1.5 * f - 2.5), 0, a * f);
    cubic.z = 1 - cubic.x - cubic.y - cubic.w;
    first = odd ? cubic : float4(0.5 * b * (2 - f), f * (2 - f), a, 0);
    second = odd ? float4(0, a, 1 - f * f, 0.5 * f * (1 + f)) : cubic;
}

float largest(float4 v) { return max(max(v.x, v.y), max(v.z, v.w)); }

// 10 bits of depth over 6 of motion, cut from half floats: the least is the nearest surface. The motion is one number that
// rarely agrees for two directions: a sign and 4 steps an octave from 1/8 px, up to 4 px (codes 11 to 52).
uint surface(uint depth, float2 motion)  // depth: a half float in the upper 16 bits
{
    float mix = motion.x + 0.618 * motion.y;
    uint steps = (f32tof16(min(abs(mix), 4) + 0.125) >> 8) - 48;
    return depth >> 21 << 6 | (mix < 0 ? 31 - steps : 32 + steps);
}

[numthreads(GROUP, GROUP, 1)]
void cs_resolve(uint3 id : SV_DispatchThreadID, uint3 local : SV_GroupThreadID, uint index : SV_GroupIndex)
{
    float4 left = constants[0], right = constants[1], upper = constants[2], lower = constants[3];
    float2 jitter = float2(left.w, right.w);
    int2 pixel = int2(id.xy), corner = pixel - int2(local.xy) - 1;
    float3 toLuma = LUMA * upper.w;
    [branch] if (index < SPAN * SPAN / 4) fillBlock(2 * uint2(index % (SPAN / 2), index / (SPAN / 2)), corner, toLuma);
    GroupMemoryBarrierWithGroupSync();

    // Closest surface of the 3x3, its motion, and whether the old picture shows this surface at all.
    float2 texel = screen.zw, uv = (pixel + 0.5) * texel;
    // Depth in the upper half, the place as two signed 2-bit numbers in the lower: the least is the nearest surface, and the middle wins a tie.
    uint me = (local.y + 1) * SPAN + local.x + 1, own16 = tile[me];
#define NEAR(i, x, y) (tile[i] & 0xffff0000 | (x & 3) | (y & 3) << 2)
    uint near = min(min(own16 & 0xffff0000, NEAR(me - 1, -1, 0)), min(NEAR(me + 1, 1, 0), NEAR(me - SPAN, 0, -1)));
    near = min(near, min(NEAR(me + SPAN, 0, 1), min(NEAR(me - SPAN - 1, -1, -1), NEAR(me + SPAN + 1, 1, 1))));
    float4 a = f16tof32(own16 >> 16);
    float nearest = f16tof32(near >> 16);
    int2 at = int2(near << 30, near << 28) >> 30;
    float2 offset = velocity.Load(int3(pixel + at, 0)), ahead = offset;
    [branch] if (nearest < a.y * NEARER) {
        float2 own = velocity.Load(int3(pixel, 0));
        float2 apart = abs(own - offset) * screen.xy;
        if (max(apart.x, apart.y) > APART) { offset = own; nearest = a.y; }
    }
    float2 previous = uv - offset;
    bool valid = a.y * farPlane.x > farNear.z * 1.0001 && all(previous == saturate(previous));
    float2 move = offset * screen.xy;
    float speed = max(abs(move.x), abs(move.y));
    uint now = surface(near, ahead * screen.xy);  // the front with its own motion, not this pixel's
    uint4 last = lastSurface.GatherRed(pointClamp, previous);
    last.xy = min(last.xy, last.zw);
    uint then = min(last.x, last.y);
    float before = f16tof32(then >> 6 << 5);
    // Something was in front here. If it moved as this pixel does it is a thin or jittered edge, and the old picture still holds.
    // A thin line stays in the depth history for the 4 jitter positions. All of this in a rare branch: outside it costs 8 us.
    uint code = then & 63;
    bool behind = before < nearest * NEARER, thin = false;
    [branch] if (valid && (behind || code >= THIN)) {
        bool alike = abs(int(code) - int(surface(near, move) & 63)) <= SAME_MOTION;
        thin = speed <= THIN_SPEED && (alike || code >= THIN);
        if (thin) now = !behind ? now & ~63u | THIN : code == 63 ? now : then & ~63u | (max(code, THIN) + 1);
        else if (behind && (speed > EDGE_SPEED || !alike)) valid = !uncovered(pixel, uv, before, offset);
    }

    depthOut[pixel] = now;
    // The old picture. Smoke and fire have no motion vectors: where they are, and 3 frames on, it stays within this frame's 3x3.
    float4 old = 0;
    float2 oldHue = 0;
    float smoky = (tile[me] >> 15) & 1;
    float samples = 0, oldMean = 0, oldSpread = 0;
    [branch] if (valid) {
        if (speed <= (nearest > FAR ? THIN_SPEED : REST_SPEED)) move = 0;  // smooth sky does not show the lag, and skipping it saves up to 4 us
        float4 past = history.SampleLevel(linearClamp, uv - move * texel, 0);
        oldHue = past.xy;
        smoky = max(smoky, past.w - 0.34);
        samples = min(past.z * 32, speed < SLOW_SPEED ? clamp(round(lerp(STILL, SLOW, (speed - THIN_SPEED) / (FADE_SPEED - THIN_SPEED))), SLOW, STILL) : speed < FAST_SPEED ? WALKING : FAST);

        float2 place = 2 * (pixel - move), whole = floor(place), f = place - whole;
        int2 base = int2(whole), first = max(base >> 1, 0), second = min((base >> 1) + 1, int2(screen.xy) - 1);
        bool2 odd = (base & 1) != 0;
        float4 p0 = oldPoints.Load(int3(first, 0)), p3 = oldPoints.Load(int3(second, 0));
        old = p0;  // what the filter gives where nothing moves
        [branch] if (any(move != 0)) {
            float4 p1 = oldPoints.Load(int3(second.x, first.y, 0)), p2 = oldPoints.Load(int3(first.x, second.y, 0));
            float4x4 grid = float4x4(p0.xy, p1.xy, p0.zw, p1.zw, p2.xy, p3.xy, p2.zw, p3.zw);
            float4 x0, x1, y0, y1;
            axis(f.x, odd.x, x0, x1);
            axis(f.y, odd.y, y0, y1);
            float4 c0 = mul(grid, x0), c1 = mul(grid, x1);
            old = float4(dot(y0, c0), dot(y0, c1), dot(y1, c0), dot(y1, c1));
        }

        // Mean and spread there. This frame's pixel shows what lies at - jitter, so the mean is read there too: two linear reads,
        // which cover the 3x3 without its upper right and lower left corner.
        float2 seen = uv - (move + jitter) * texel, h = 0.5 * texel;
        oldMean = dot(oldPoints.SampleLevel(linearClamp, seen - h, 0) + oldPoints.SampleLevel(linearClamp, seen + h, 0), 1.0 / 8);
        float middle = dot(p0 + p3, 1.0 / 8);  // two of the four texels do, and cost half
        oldSpread = sqrt(max(dot(p0 * p0 + p3 * p3, 1.0 / 8) - middle * middle, 0));
    }

    // This frame: mean and spread of the 3x3, luma of the pixel centre with the game's jitter weights, and the splat onto the points.
    const float3 weight[3] = { tapWeights[0].yzw, float3(tapWeights[1].x, tapWeights[0].x, tapWeights[1].y), float3(tapWeights[1].zw, tapWeights[2].x) };
    uint t = local.y * SPAN + local.x;
    float3 r0 = float3(light(t), light(t + 1), light(t + 2)), r1 = float3(light(t + SPAN), light(t + SPAN + 1), light(t + SPAN + 2)), r2 = float3(light(t + 2 * SPAN), light(t + 2 * SPAN + 1), light(t + 2 * SPAN + 2));
    // Weights as in the mean of the old picture: 1 1 0 / 1 2 1 / 0 1 1, over 8.
    float mean = (r0.x + r0.y + r1.x + 2 * r1.y + r1.z + r2.y + r2.z) * 0.125;
    float square = (r0.x * r0.x + r0.y * r0.y + r1.x * r1.x + 2 * r1.y * r1.y + r1.z * r1.z + r2.y * r2.y + r2.z * r2.z) * 0.125;
    float high = max(max(max(r0.x, max(r0.y, r0.z)), max(r1.x, max(r1.y, r1.z))), max(r2.x, max(r2.y, r2.z)));
    float low = min(min(min(r0.x, min(r0.y, r0.z)), min(r1.x, min(r1.y, r1.z))), min(r2.x, min(r2.y, r2.z)));
    // The splat: each point gets the 2x2 taps on its own side of the pixel.
    float2 s0 = float2(dot(r0.xy, left.xy), dot(r0.yz, right.yz)), s1 = float2(dot(r1.xy, left.xy), dot(r1.yz, right.yz)), s2 = float2(dot(r2.xy, left.xy), dot(r2.yz, right.yz));
    float4 sum = float4(s0 * upper.x + s1 * upper.y, s1 * lower.y + s2 * lower.z);
    float4 total = constants[4];
    float spread = sqrt(max(square - mean * mean, 0));

    // Did the light change here?
    float change = abs(mean - oldMean), most = max(spread, oldSpread);
    float same = saturate(2 - change / ((thin ? THIN_LIGHT : behind && speed <= EDGE_SPEED ? MISSED_LIGHT : LIGHT) * most + LIGHT_MIN));
    float count = samples * same * same * same;
    // Smoke stays within this frame's 3x3; old light far above it was a spark or a snowflake, which has neither motion nor cover.
    float brightest = largest(old), limit = lerp(high, 1, smoky > 0.1 ? 0 : thin ? THIN_SPARK : SPARK);  // also stops small lamps from glowing where the filter overshoots
    bool smoke = smoky > 0.1;
    if (brightest > limit || smoke) {
        float keep = MOVING_LIGHT;
        [branch] if (smoky > 0.9) keep = clamp(floor(SMOKE_COVER / max(revealage.Load(int3(pixel, 0)).x, 0.01)), MOVING_LIGHT, SMOKE_MOST);  // thin smoke hides little
        count = min(count, keep);
    }
    old = clamp(old, smoke ? low : 0, limit);
    [branch] if (count * OLD < 0.003) {  // the pixel centre with the game's jitter weights
        sum += 0.1 * (dot(r0, weight[0]) + dot(r1, weight[1]) + dot(r2, weight[2])); total += 0.1; count = 0;
    }
    high = clamp(brightest, high, limit);  // never above any sample, not by rounding either: 1/255 is a lot of light near white
    high += high > 0.85 ? -0.5 / 255 : 0.5 / 255;
    // Without a dither that takes every value in every pixel, a slow average stops short of the picture, by a different
    // amount in each pixel: a grid on sky and snow once the camera stands still.
    float phase = dot(float2(pixel), float2(0.75487766, 0.56984029)) + lower.w;
    float noise = frac(phase) - 0.5;
    float4 dither = noise * float4(1, -1, -1, 1) / 255;
    pointsOut[pixel] = saturate(min((old * count * OLD + sum) / (count * OLD + total) + dither, high));

    // Hue: two linear reads either side of the pixel centre. Old hues stay between theirs.
    float2 here = uv + jitter * texel;
    float3 ca = max(input.SampleLevel(linearClamp, here - 0.5 * texel, 0).rgb, 1e-6), cb = max(input.SampleLevel(linearClamp, here + 0.5 * texel, 0).rgb, 1e-6);
    float2 ha = ca.xy / dot(ca, 1), hb = cb.xy / dot(cb, 1);
    count = round(count + 1);
    float2 hue = lerp(clamp(oldHue, min(ha, hb) - 0.01, max(ha, hb) + 0.01), 0.5 * (ha + hb), 1 / count);
    colorOut[pixel] = float4(hue + noise * float2(1, -1) / 1023, count / 32, smoky);
}

// 2x -> 1x filter of the points, optional RCAS on their lumas, hue, back to HDR. Its weights are all positive, so the narrow
// filter keeps more detail but cannot overshoot; V7's wider one made a still picture softer than stock.
float4 ps_output_points(float4 pos : SV_Position) : SV_Target
{
    int3 p = int3(pos.xy, 0);
    uint2 size;
    oldPoints.GetDimensions(size.x, size.y);
    int2 before = max(p.xy - 1, 0), after = min(p.xy + 1, int2(size) - 1);  // past the edge a Load gives black
    float4 c = oldPoints.Load(p), l = oldPoints.Load(int3(before.x, p.yz)), r = oldPoints.Load(int3(after.x, p.yz)), u = oldPoints.Load(int3(p.x, before.y, 0)), d = oldPoints.Load(int3(p.x, after.y, 0));
    float4 kept = input.Load(p);  // hue, samples / 32
    float count = kept.z * 32, side = count < 2.5 ? SIDE_NEW : SIDE;  // a new pixel is one noisy splat
    float luma = (dot(c, 1) + side * (l.y + l.w + r.x + r.z + u.z + u.w + d.x + d.y)) / (4 + 8 * side);
    [branch] if (sharpness > 0) {  // RCAS on the lumas
        float4 near = float4(dot(u, 0.25), dot(l, 0.25), dot(r, 0.25), dot(d, 0.25));
        float low = min(min(near.x, near.y), min(near.z, near.w)), high = max(max(near.x, near.y), max(near.z, near.w));
        float hitLow = min(low, luma) / max(4 * high, 1e-5), hitHigh = (1 - max(high, luma)) / (4 * low - 4);
        float lobe = max(-RCAS_LIMIT, min(max(-hitLow, hitHigh), 0)) * sharpness;
        float noise = saturate(abs(dot(near, 0.25) - luma) / max(max(high, luma) - min(low, luma), 1e-5));
        lobe *= 1 - 0.5 * noise;
        luma = max((lobe * dot(near, 1) + luma) / (4 * lobe + 1), 0);
    }
    float3 hue = float3(kept.xy, max(1 - kept.x - kept.y, 0));
    float inverse = 1 / max(1 - luma, 0.001);
    return float4(hue * (luma / max(dot(hue, LUMA), 0.05) * luma * inverse * inverse / constants[2].w), 0);  // the exposure of cs_constants: reading taa#10's 1x1 luminance here costs 2-3 us
}
