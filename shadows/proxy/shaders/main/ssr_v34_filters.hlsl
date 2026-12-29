// SSR v3.4 fused compute filter chain (SSR RGBA16F mips 1..3, WATER R11G11B10F mips 1..3).
// One dispatch per mip replaces downsample, copy, horizontal blur, and vertical blur (4 draws -> 1 CS).
// Dynamic dimensions via GetDimensions(); safe for arbitrary/odd resolutions (e.g. 1280x684).
#define PAD 4
#define E (TILE + 2 * PAD)
#ifdef SSR
#define D (E + 2)
#define T float4
#else
#define D E
#define T float3
#endif

Texture2D<T> source : register(t0);
RWTexture2D<T> dest : register(u0);
SamplerState lin : register(s0);

#ifdef SSR
groupshared uint2 boxes[D * D];
uint2 pack(float4 c) { return f32tof16(c.xy) | (f32tof16(c.zw) << 16); }
float4 unpack(uint2 p) { return float4(f16tof32(p), f16tof32(p >> 16)).xyzw; }
groupshared uint2 rows[E * E];
groupshared uint2 blurred[TILE * E];
#else
groupshared uint rows[E * E];
groupshared uint blurred[TILE * E];
// Rounds to the nearest R11G11B10F value. Cutting the low bits instead darkened every mip by 1.5% (blue by 3%).
uint small(float v, uint drop) { return (f32tof16(v) + (1u << (drop - 1))) >> drop; }
uint pack(float3 c) { return small(c.x, 4) | (small(c.y, 4) << 11) | (small(c.z, 5) << 22); }
float3 unpack(uint h) {
    return float3(f16tof32((h & 2047) << 4), f16tof32(((h >> 11) & 2047) << 4), f16tof32((h >> 22) << 5));
}
#endif

// Hardware bilinear weights carry eight fractional bits (matches native Gaussian blur kernel).
static const float A = 98.0 / 256.0, B = 59.0 / 256.0;
#define TAP(f) \
    T c = f(0), n = f(-1) * (1 - A) + f(-2) * A, p = f(1) * (1 - A) + f(2) * A, \
      m = f(-3) * (1 - B) + f(-4) * B, q = f(3) * (1 - B) + f(4) * B; \
    T sum = n * 0.316216 + p * 0.316216 + q * 0.070270 + m * 0.070270 + c * 0.227027;

[numthreads(TILE, TILE, 1)]
void main(uint3 group : SV_GroupID, uint3 id : SV_GroupThreadID, uint lane : SV_GroupIndex) {
    uint w, h;
    dest.GetDimensions(w, h);
    int2 base = int2(group.xy) * TILE - PAD;
    float2 inv = rcp(float2(w, h));
    int2 last = int2(w, h) - 1;
    uint k;
#ifdef SSR
    [loop] for (k = lane; k < D * D; k += TILE * TILE) {
        int2 p = base - 1 + int2(k % D, k / D);
        float4 v = clamp(source.SampleLevel(lin, (p + 0.5) * inv, 0), 0, 100);
        boxes[k] = pack(v);
    }
    GroupMemoryBarrierWithGroupSync();
    [loop] for (k = lane; k < E * E; k += TILE * TILE) {
        int2 p = int2(k % E, k / E);
        p = clamp(p + base, 0, last) - base;
        p = clamp(p, 0, E - 1);
        uint j = (p.y + 1) * D + p.x + 1;
        rows[k] = pack((unpack(boxes[j]) + unpack(boxes[j - D]) + unpack(boxes[j + D]) +
                        unpack(boxes[j + 1]) + unpack(boxes[j - 1])) * 0.2);
    }
#else
    [loop] for (k = lane; k < E * E; k += TILE * TILE) {
        int2 p = clamp(base + int2(k % E, k / E), 0, last);
        rows[k] = pack(source.SampleLevel(lin, (p + 0.5) * inv, 0));
    }
#endif
    GroupMemoryBarrierWithGroupSync();
    [loop] for (k = lane; k < TILE * E; k += TILE * TILE) {
        uint x = k % TILE, y = k / TILE, o = y * E + x + PAD;
#define ROW(i) unpack(rows[o + (i)])
        TAP(ROW)
#undef ROW
        blurred[k] = pack(sum);
    }
    GroupMemoryBarrierWithGroupSync();
    uint o = (id.y + PAD) * TILE + id.x;
#define COL(i) unpack(blurred[o + (i) * TILE])
    TAP(COL)
#undef COL
    if (all(int2(group.xy * TILE + id.xy) <= last)) {
#ifndef SSR
        sum = unpack(pack(sum));  // the texture write cuts the low bits too
#endif
        dest[group.xy * TILE + id.xy] = sum;
    }
}
