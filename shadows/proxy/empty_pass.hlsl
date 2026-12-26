// The game's own passes, but zero pixels are discarded, so a GPU predicate can tell that nothing was drawn (empty_pass.cpp).

// environment/lens_flare #12: the bright parts of the scene.
cbuffer Scene : register(b0) { float4 c0[9]; }
cbuffer Step : register(b1) { float4 c1[1]; }
Texture2D t0 : register(t0); SamplerState s0 : register(s0);
float3 At(float2 uv) { return t0.SampleLevel(s0, min(uv, 1 - c0[3].zw) * c0[3].xy, 0).xyz; }
float4 ps_lens(float4 v0 : SV_Position, float3 v1 : TEXCOORD0, float2 v2 : TEXCOORD1) : SV_Target0 {
    precise float3 c = At(v2 + float2(0, -c1[0].w)) + At(v2);
    c = At(v2 + float2(0, c1[0].w)) + c; c = c + At(v2 + float2(c1[0].z, 0)); c = c + At(v2 + float2(-c1[0].z, 0));
    c *= 0.2;
    precise float l = dot(c, float3(0.2125, 0.7154, 0.0721));
    precise float3 o = saturate(l - c0[8].y) * c0[4].w * (c / max(l, 0.0001) * min(l, c0[8].y + c0[8].y));
    if (!any(o != 0)) discard;
    return float4(o, 1);
}

// gameface/convert_to_straight_alpha #1: the interface layer.
float4 ps_interface(float4 v0 : SV_Position, float3 v1 : TEXCOORD0, float2 v2 : TEXCOORD1) : SV_Target0 {
    float4 c = saturate(t0.SampleLevel(s0, v2, 0));
    if (!any(c)) discard;
    precise float3 rgb = c.xyz / c.w;  // the game's shader rounds strictly too
    return float4(rgb, c.w);
}
