// Shaders for test_proxy.exe --check-empty-passes.
cbuffer C : register(b0) { float4 color; }
void vs_main(uint id : SV_VertexID, out float4 pos : SV_Position, out float3 a : TEXCOORD0, out float2 b : TEXCOORD1) {
    b = float2((id << 1) & 2, id & 2);
    a = float3(b, 0);
    pos = float4(b * float2(2, -2) + float2(-1, 1), 0, 1);
}
void ps_color(out float4 o0 : SV_Target0, out float4 o1 : SV_Target1) { o0 = o1 = color; }