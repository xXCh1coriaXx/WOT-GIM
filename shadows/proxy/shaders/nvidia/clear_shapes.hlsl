// Between the interface's own shaders for plain shapes: leaves out triangles whose three corners are fully transparent, such
// as the clear panel over the whole screen (empty_pass.cpp). The other triangles pass through as they are.
struct Corner { float4 color : COLOR0; float4 cover : COLOR1; float4 position : SV_Position; };

[maxvertexcount(3)]
void gs_main(triangle Corner corner[3], inout TriangleStream<Corner> kept)
{
    if (corner[0].color.a == 0 && corner[1].color.a == 0 && corner[2].color.a == 0) return;
    kept.Append(corner[0]);
    kept.Append(corner[1]);
    kept.Append(corner[2]);
}
