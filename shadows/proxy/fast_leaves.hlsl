// speedtree/wg_spt_leaves #5 and wg_spt_facingleaves #5 with fewer texture reads (fast_surfaces.cpp).
// Depth of leaves: the dither noise is only read while a tree fades.
cbuffer A : register(b0) { float4 c0[31]; }
Texture2D t0 : register(t0); Texture2D t1 : register(t1);
SamplerState s0 : register(s0); SamplerState s1 : register(s1);
float4 main(float4 pos : SV_Position, float4 v1 : TEXCOORD0) : SV_Target0 {
    float alpha = t0.Sample(s0, v1.xy).w, visible = 1 - v1.z, keep = 1;
    [branch] if (visible < 0.9375)
        keep = floor(visible + t1.SampleGrad(s1, pos.xy / 128, float2(1.0 / 128, 0), float2(0, 1.0 / 128)).y);
    if (alpha * keep - c0[30].x < 0) discard;
    return 0;
}
