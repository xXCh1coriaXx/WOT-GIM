// std_effects/PBS_tiled_atlas_global #2 with fewer texture reads (fast_surfaces.cpp).
// Walls: layers the blend mask leaves out are not read, nor is the second height when its shadow is off.
cbuffer A : register(b0) { float4 c0[84]; }
cbuffer B : register(b1) { float4 c1[38]; }
Texture2D t0 : register(t0); Texture2D t1 : register(t1); Texture2D t2 : register(t2);
Texture2D t3 : register(t3); Texture2D t4 : register(t4); Texture2D t5 : register(t5);
SamplerState s0 : register(s0); SamplerState s1 : register(s1); SamplerState s2 : register(s2);
SamplerState s3 : register(s3); SamplerState s4 : register(s4); SamplerState s5 : register(s5);
void main(float4 v0 : SV_Position, float4 v1 : TEXCOORD0, float4 v2 : TEXCOORD1, float4 v3 : TEXCOORD2, float3 v4 : TEXCOORD3,
          float3 v5 : TEXCOORD4, float3 v6 : TEXCOORD5, float4 v7 : TEXCOORD6, float4 v8 : TEXCOORD7, bool front : SV_IsFrontFace,
          out float4 o0 : SV_Target0, out float4 o1 : SV_Target1, out float4 o2 : SV_Target2, out float4 o3 : SV_Target3, out float4 o4 : SV_Target4) {
    float2 ids = asuint(c0[0].z) ? float2(13, 141) : float2(12, 140);
    float id = asuint(c0[0].w) ? ids.y : ids.x;
    if (asuint(c0[83].x)) id += 64;
    if (asuint(c0[83].y) && v8.w > 0) id += 32;
    float3 N = (front ? 1.0 : -1.0) * v4;
    float3 L = float3(dot(v5, -c1[37].xyz), dot(v6, -c1[37].xyz), dot(N, -c1[37].xyz));
    float2 shift = L.xy * rsqrt(dot(L, L)) * c0[76].x;
    float4 inv = 1 / c0[82];
    float4 m = t1.SampleLevel(s4, v1.zw * inv.zw + v3.zw, 0);
    float3 h = float3(m.xy, saturate(1 - m.x - m.y));
    float2 f = (frac(v1.xy) * 0.875 + 0.0625) * inv.xy, dx = inv.xy * ddx(v1.xy), dy = inv.xy * ddy(v1.xy);
    float4 u01 = f.xyxy + v2; float2 u2 = f + v3.xy;
    float4 l0 = 0, l1 = 0, l2 = 0;
    [branch] if (h.x > 0) l0 = t0.SampleGrad(s1, u01.xy, dx, dy) * c0[77];
    [branch] if (h.y > 0) l1 = t0.SampleGrad(s1, u01.zw, dx, dy) * c0[78];
    h.xy = saturate(h.xy * float2(l0.w, l1.w));
    [branch] if (h.z > 0 || h.x == h.y || max(h.x, h.y) < 0.1) l2 = t0.SampleGrad(s1, u2, dx, dy) * c0[79];
    h.z = saturate(h.z * l2.w);
    float3 best = float3(u2, l2.w);
    if (h.z < h.y && h.x < h.y) best = float3(u01.zw, l1.w);
    if (h.z < h.x && h.y < h.x) best = float3(u01.xy, l0.w);
    h.z += 0.01; h *= h; h *= h; h *= h;
    float edge = 0;
    [branch] if (c0[76].z > 0)
        edge = saturate((t0.SampleGrad(s1, best.xy + shift * float2(0.01, -0.01), dx, dy).w - best.z) / c0[76].y);
    float q = m.z * 2 - 1, low = 1 - best.z;
    precise float strength = c0[80].w * 6;  // in this order, as the game does
    float dirt = saturate((q * q - (saturate(q * 10) * (best.z - low) + low)) * strength + q * q);
    float4 d = t4.Sample(s5, v1.xy);
    dirt *= d.w;
    float4 gb = t2.SampleGrad(s2, best.xy, dx, dy), mao = t3.SampleGrad(s3, best.xy, dx, dy);
    o0 = float4(mao.x, dirt * (c0[81].x * gb.x - gb.x) + gb.x, edge, id * (1.0 / 255));
    float2 n = gb.wy * 2 - 1;
    float4 gl = t5.Sample(s0, v1.zw);
    float2 g = gl.wy * 2 - 1;
    float3 T = float3(n + g, sqrt((1 - min(dot(g, g), 1)) * (1 - min(dot(n, n), 1))));
    T *= rsqrt(dot(T, T));
    N = T.z * N + (T.x * v5 + T.y * v6);
    N *= rsqrt(dot(N, N));
    o1 = float4(N * 0.5 + 0.5, 1 - m.w * mao.y);
    h /= dot(h, 1);
    float3 c = l2.xyz * h.z + (l0.xyz * h.x + h.y * l1.xyz);
    o2 = float4(gl.z * 2 * (dirt * (d.xyz - c) + c), 0);
    o3 = float4(v0.xy * c1[3].zw - v8.xy / v8.z, 0, 0);
    o4 = 0;
}
