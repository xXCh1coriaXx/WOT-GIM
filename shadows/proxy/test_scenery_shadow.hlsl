// Shaders for test_proxy.exe --check-scenery-shadow and --check-tank-shadow.
cbuffer View : register(b0) { float2 span; }   // metres seen
cbuffer Tile : register(b1) { float low, high, share; uint seed; float4 place; }  // place: corner and size in clip space

// The game's pass hands the filter a ray to each pixel; the scene is seen from above.
void vs_main(uint id : SV_VertexID, out float4 pos : SV_Position, out float3 ray : TEXCOORD0, out float2 uv : TEXCOORD1)
{
    uv = float2((id << 1) & 2, id & 2);
    ray = float3((uv.x - 0.5) * span.x, -40, (uv.y - 0.5) * span.y);
    pos = float4(uv * float2(2, -2) + float2(-1, 1), 0, 1);
}

// A rectangle of the viewport.
float4 vs_tile(uint id : SV_VertexID) : SV_Position
{
    const float2 corner = float2(id == 1 || id > 3, id == 2 || id == 3 || id == 5);
    return float4(place.xy + corner * place.zw, 0, 1);
}

uint Random(uint2 p)
{
    uint h = (p.x * 73856093) ^ (p.y * 19349663) ^ seed;
    h = (h ^ (h >> 13)) * 1274126177;
    return h ^ (h >> 16);
}

// Blocks of casters (low depth) in front of the ground (high depth), or one of them everywhere.
float ps_tile(float4 pos : SV_Position) : SV_Depth
{
    return (Random(uint2(pos.xy) / 6) & 1023) < share * 1024 ? low : high;
}
