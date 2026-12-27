// speedtree/wg_spt_leaves #23 and wg_spt_facingleaves #14 with fewer texture reads (fast_surfaces.cpp).
// Leaves take a tint from the ground's colour map, read at one of two places: only that one is read here.
cbuffer A : register(b0) { float4 c0[34]; }
cbuffer B : register(b1) { float4 c1[4]; }
Texture2D t0 : register(t0); Texture2D t1 : register(t1); Texture2D t2 : register(t2); Texture2D t3 : register(t3);
SamplerState s0 : register(s0); SamplerState s1 : register(s1); SamplerState s2 : register(s2); SamplerState s3 : register(s3);

void main(float4 v0 : SV_Position, float4 v1 : COLOR0, float3 v2 : TEXCOORD0, float4 v3 : TEXCOORD1, float4 v4 : COLOR1,
          float4 v5 : TEXCOORD2, float3 v6 : TEXCOORD3, float3 v7 : TEXCOORD4, float3 v8 : TEXCOORD5, float3 v9 : TEXCOORD7,
#ifndef FACING
          bool front : SV_IsFrontFace,
#endif
          out float4 o0 : SV_Target0, out float4 o1 : SV_Target1, out float4 o2 : SV_Target2, out float4 o3 : SV_Target3, out float4 o4 : SV_Target4) {
    float3 N = v3.xyz;
#ifndef FACING
    if (asuint(c0[22].x)) N *= front ? -1.0 : 1.0;
#endif
    float4 colour = t0.Sample(s0, v2.xy), mask = t2.Sample(s2, v2.xy);
    float2 mapAt = float2(v1.x * c0[32].z + 0.5, 1 - (v1.z * c0[32].w + 0.5));
    if (asuint(c0[23].x)) mapAt = float2((v1.x - c0[26].x) * c0[32].z, -(v1.z - c0[26].y) * c0[32].w + 1);
    if (asuint(c0[22].y)) {
        float2 n = t1.Sample(s1, v2.xy).wy * 2 - 1;
        N = sqrt(1 - min(dot(n, n), 1)) * N + (n.x * v6 + n.y * v7);
    }
    o0 = float4(mask.zyw * c0[31].xxw, 0.007843);
    [branch] if (asuint(c0[22].w)) {
        float amount = (1 - saturate(v4.x)) * c0[33].x;
        float3 tint = t3.Sample(s3, mapAt).xyz;
        if (!asuint(c0[23].x)) tint = colour.xyz * (tint + 0.5);
        o2.xyz = amount * (tint - colour.xyz) + colour.xyz;
    } else {
        o2.xyz = colour.xyz * v1.xyz;
    }
    o2.w = c0[31].w * c0[31].y;
    o1 = float4(N * 0.5 + 0.5, -v5.w * mask.x + 1);
    o3 = float4(v0.xy * c1[3].zw - v8.xy / v8.z, 0, 0);
    o4 = 0;
}
