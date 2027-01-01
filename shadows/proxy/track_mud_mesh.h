#pragma once
// Builds the 3D mud, snow and sand that sits on track links and road wheels, from the game's own link and wheel shapes.
// No D3D here: it runs on a worker thread and in the tests.
#include <cstdint>
#include <utility>
#include <vector>

namespace track_mud {

enum class Material : uint32_t { Mud, Dry, Snow, Sand, Count };

constexpr int kVariants = 8;  // different deposits per link type: link i draws variant i % kVariants
constexpr int kLods = 3;
constexpr int kBuckets = 5;   // triangles are sorted by the amount at which they appear
// Amounts from which each bucket can show. Hard ground settles at .10, medium at .55, soft at 1.
constexpr float kBucketStart[kBuckets] = {0.0f, 0.1f, 0.3f, 0.56f, 0.66f};
constexpr float kGrowSpan = 0.25f;  // a chunk is fully grown this much after it appears

constexpr int kClear = 3;           // amounts at which a vertex knows its distance to bare metal
constexpr float kClearAt[kClear] = {.1f, .55f, 1.f};  // evenly spaced, matches track_mud.hlsl
constexpr float kClearReach = .030f;  // metres, the farthest it measures

struct Vertex {
    float pos[3];
    uint8_t normal[3];  // (n + 1) * 127.5
    uint8_t ao;
    int8_t anchor[3];   // millimetres from pos to the point under the surface it grows out of
    int8_t birth;       // amount at which it starts to grow, * 127
    uint8_t seed, bone;
    uint8_t beside;     // 10 + millimetres past the end of the link or the outer face of the wheel, where a side skirt may hang
    uint8_t above;      // 10 + millimetres above the highest bar of the link, where a fender may sit
    uint8_t clear[kClear];  // distance to bare metal, in shares of kClearReach
    uint8_t height;     // 64 + half millimetres above the metal when fully grown, less than 64 under it
};
static_assert(sizeof(Vertex) == 28, "input layout");

struct Range {
    uint32_t first = 0;
    uint32_t upTo[kBuckets] = {};  // index count including this bucket
};

struct Mesh {
    std::vector<Vertex> vertices;
    std::vector<uint16_t> indices;
    Range ranges[kLods][kVariants];  // wheels use variant 0 only
};

// Height of the material's terrain tile, 256 x 256, zero mean and unit deviation.
struct Tile {
    std::vector<float> height;
};

struct Quality {
    bool own;  // the player's tank: finer cells and twice the triangles
};

struct Wheel {
    uint8_t bone = 0;
    float x = 0, y = 0, z = 0, radius = 0;  // centre, in the chassis' own space
    std::vector<uint32_t> triangles;        // vertex indices, three per triangle
};

struct Chassis {
    std::vector<float> pos;  // xyz per vertex
    std::vector<Wheel> wheels;
    bool flipped = false;  // the game's triangles wind the other way
};

using Bands = std::vector<std::pair<float, float>>;  // x ranges of a link that road wheels roll over

// vertices: the game's 40-byte skinned layout. Finds the bones that carry a round wheel.
Chassis ReadChassis(const uint8_t* vertices, size_t vertexCount, const uint16_t* indices, size_t indexCount);
Bands WheelBands(const Chassis& chassis);

// vertices: the game's 32-byte link layout. An empty mesh means the input could not be used.
Mesh BuildLink(const uint8_t* vertices, size_t vertexCount, const uint16_t* indices, size_t indexCount, float pitch,
               const Bands& bands, Material material, const Tile& tile, Quality quality, uint32_t seed);
Mesh BuildWheels(const Chassis& chassis, Material material, const Tile& tile, Quality quality, uint32_t seed);

}  // namespace track_mud
