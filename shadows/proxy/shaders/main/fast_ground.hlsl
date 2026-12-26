// terrain/terrain2_5_adaptive_mesh #6 with fewer texture reads (fast_surfaces.cpp).
// Ground pages: the old and the new page are only both read while the new one fades in.
cbuffer A : register(b0) { float4 c0[69]; }
cbuffer B : register(b1) { float4 c1[17]; }
Texture2D t0 : register(t0); Texture2D t1 : register(t1); Texture2D t2 : register(t2); Texture2D t3 : register(t3);
Texture2D t4 : register(t4); Texture2D t5 : register(t5); Texture2D t6 : register(t6); Texture2D t7 : register(t7);
SamplerState s0 : register(s0); SamplerState s1 : register(s1); SamplerState s2 : register(s2); SamplerState s3 : register(s3);
SamplerState s4 : register(s4); SamplerState s5 : register(s5); SamplerState s6 : register(s6); SamplerState s7 : register(s7);
void main(float4 pos : SV_Position, float3 v1 : TEXCOORD0, float2 v2 : TEXCOORD1, float4 v3 : TEXCOORD2,
          out float4 o0 : SV_Target0, out float4 o1 : SV_Target1, out float4 o2 : SV_Target2, out float4 o4 : SV_Target4) {
    float4 p = v1.x * c1[4] + v1.y * c1[5] + v1.z * c1[6] + c1[7];
    float2 uv = p.xy - floor(p.xy), s = p.xy * c1[9].x, dx = ddx(s), dy = ddy(s);
    float a = dot(dx, dx), b = dot(dy, dy);
    float hi = max(0.5 * log2(max(b, a)), 0), lo = max(0.5 * log2(min(b, a)), 0);
    float mip = hi - min(hi - lo, 3);
    float4 e = 0;
    [branch] if (all(p.zw == saturate(p.zw)) && mip < c1[9].y) e = t0.SampleLevel(s7, uv, floor(mip));
    [branch] if (e.w == 0) {
        float2 q = v1.x * c1[0].xy + v1.y * c1[1].xy + v1.z * c1[2].xy + c1[3].xy;
        uv = q - floor(q);
        e = t1.SampleLevel(s6, uv, floor(mip - c1[9].y));
    }
    float k = exp2(-frac(abs(e.w)) * 16), n = floor(abs(e.w));
    float w = saturate(frac((c1[16].x + 65536 - e.z) * (1.0 / 65535)) * c1[16].y * c1[16].z);
    float2 u0 = n * c1[10].xy * uv + e.xy, u1 = n * c1[11].xy * uv + e.xy, u2 = n * c1[12].xy * uv + e.xy;
    float2 g0 = k * c1[10].xy, g1 = k * c1[11].xy, g2 = k * c1[12].xy;
    float3 albedo; float4 nm; float2 ma;
    [branch] if (w >= 1) {
        albedo = t3.SampleGrad(s3, u0, dx * g0, dy * g0).xyz;
        nm = t5.SampleGrad(s4, u1, dx * g1, dy * g1);
        ma = t7.SampleGrad(s5, u2, dx * g2, dy * g2).xy;
    } else {
        albedo = t2.SampleGrad(s0, u0, dx * g0, dy * g0).xyz;
        nm = t4.SampleGrad(s1, u1, dx * g1, dy * g1);
        ma = t6.SampleGrad(s2, u2, dx * g2, dy * g2).xy;
        [branch] if (w > 0) {
            albedo += w * (t3.SampleGrad(s3, u0, dx * g0, dy * g0).xyz - albedo);
            nm += w * (t5.SampleGrad(s4, u1, dx * g1, dy * g1) - nm);
            ma += w * (t7.SampleGrad(s5, u2, dx * g2, dy * g2).xy - ma);
        }
    }
    float2 t = nm.wy * 2 - 1;
    float zz = dot(float3(t, 1), float3(-t, 1)), z = sqrt(max(zz, 0.0001));
    float3 N = float3(z * t.x, zz, z * t.y) * 2 + float3(0, -1, 0);
    N *= rsqrt(dot(N, N));
    float3 G = cross(ddx(v3.xyz), ddy(v3.xyz));
    G = v3.w * (G * rsqrt(dot(G, G)) - N) + N;
    o0 = float4(saturate(nm.x * 3 - 2) * (59.0 / 255), ma.y, nm.z, 17.0 / 255);
    o1 = float4(G * 0.5 + 0.5, 1 - nm.x);
    o2 = float4(albedo, c0[68].x * (ma.x - 1) + 1);
    o4 = 0;
}
