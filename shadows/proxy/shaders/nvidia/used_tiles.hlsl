// Marks the parts of the screen where a picture is not zero, as near squares in a depth buffer (used_tiles.cpp). The passes
// after it are then drawn there only. One point per tile; each looks at its tile and a few pixels around it.
static const uint kTile = 16;   // pixels, as in used_tiles.cpp
static const int kMargin = 2;   // pixels: the smoothing pass reads its direct neighbours

Texture2D<float4> t_picture : register(t0);
SamplerState s_linear : register(s0);

struct Tile { uint2 at : TILE; float used : USED; };
struct Corner { float4 position : SV_Position; };

Tile vs_main(uint id : SV_VertexID)
{
    uint2 size;
    t_picture.GetDimensions(size.x, size.y);
    Tile tile;
    const uint across = (size.x + kTile - 1) / kTile;
    tile.at = uint2(id % across, id / across);
    float4 sum = 0;
    // Each read is the mean of 2 x 2 pixels. No channel is below zero, so the sum is zero only if all are.
    for (int y = 1 - kMargin; y < int(kTile) + kMargin; y += 2) {
        for (int x = 1 - kMargin; x < int(kTile) + kMargin; x += 2) {
            sum += t_picture.SampleLevel(s_linear, (float2(tile.at * kTile) + float2(x, y)) / float2(size), 0);
        }
    }
    tile.used = dot(sum, 1);
    return tile;
}

[maxvertexcount(4)]
void gs_main(point Tile tile[1], inout TriangleStream<Corner> corners)
{
    if (tile[0].used == 0) return;
    uint2 size;
    t_picture.GetDimensions(size.x, size.y);
    for (uint i = 0; i < 4; ++i) {
        const float2 at = float2((tile[0].at + uint2(i & 1, i >> 1)) * kTile) / float2(size);
        Corner corner;
        corner.position = float4(at.x * 2 - 1, 1 - at.y * 2, 1, 1);
        corners.Append(corner);
    }
}
