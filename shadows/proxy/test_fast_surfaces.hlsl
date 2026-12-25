// Vertex shaders for test_proxy.exe --check-fast-surfaces: smooth values over the whole target, scaled per draw.
cbuffer C : register(b0) { float4 s[10]; }
float2 Corner(uint id) { return float2((id << 1) & 2, id & 2); }
float4 At(uint i, float2 c) { return s[i] + float4(c.x, c.y, c.x - c.y, c.x + c.y) * s[i].wzyx * 0.5; }
void vs_ground(uint id : SV_VertexID, out float4 pos : SV_Position, out float3 v1 : TEXCOORD0, out float2 v2 : TEXCOORD1,
               out float4 v3 : TEXCOORD2) {
    float2 c = Corner(id);
    pos = float4(c * float2(2, -2) + float2(-1, 1), 0, 1);
    v1 = At(0, c).xyz; v2 = At(1, c).xy; v3 = float4(At(2, c).xyz, 0.5);
}
void vs_wall(uint id : SV_VertexID, out float4 pos : SV_Position, out float4 v1 : TEXCOORD0, out float4 v2 : TEXCOORD1,
             out float4 v3 : TEXCOORD2, out float3 v4 : TEXCOORD3, out float3 v5 : TEXCOORD4, out float3 v6 : TEXCOORD5,
             out float4 v7 : TEXCOORD6, out float4 v8 : TEXCOORD7) {
    float2 c = Corner(id);
    pos = float4(c * float2(2, -2) + float2(-1, 1), 0, 1);
    v1 = At(0, c); v2 = s[1]; v3 = s[2]; v4 = At(3, c).xyz; v5 = At(4, c).xyz; v6 = At(5, c).xyz; v7 = s[6];
    v8 = float4(At(7, c).xy, 1, s[7].w - 0.5);
}

// The fade stays between 0 and 1.
void vs_leaves(uint id : SV_VertexID, out float4 pos : SV_Position, out float4 v1 : TEXCOORD0) {
    float2 c = Corner(id);
    pos = float4(c * float2(2, -2) + float2(-1, 1), 0, 1);
    v1 = float4(At(0, c).xy, saturate(At(1, c).z * 0.7 - 0.2), 0);
}
