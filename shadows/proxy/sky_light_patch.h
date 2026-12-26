#pragma once

// Made by a script from the client's std_effects/resolve_lighting, pixel shader 131. Our version of it is put together from
// pieces of the game's own code, so all its maths stay, and a few new words. It differs in this:
// - Its volume at slot 6 is a layered texture: the declaration, seven reads, and the slices they ask for (0.0625 + 0.125 * n
//   becomes n).
// - The rain and glitter block is only entered where it can change something: gloss under 0.005 or a glitter limit under 0.
// - The tree colour table at slot 1 is only read for trees, and light shining through only worked out where there is any.
// - The mask bound to slots 3 and 4 is read once, from slot 3 (sky_light.cpp checks that both are the same).
// The test --check-sky-light compares its picture with the game's.
#include <stddef.h>
#include <stdint.h>

namespace sky_light {

constexpr uint64_t kGameHash = 0xe8cf2ec022efe1e5ull;
constexpr size_t kGameSize = 24640;
constexpr size_t kOurSize = 24832;
constexpr uint16_t kNew = 0xffff;
struct Piece {
    uint16_t from, count;  // in words of the game's shader, or kNew for the next of kNewWords
};
constexpr Piece kPieces[] = {
    {kNew, 7}, {7, 5}, {kNew, 1}, {13, 2093}, {kNew, 3}, {2109, 67}, {kNew, 1}, {2177, 38},
    {kNew, 1}, {2216, 416}, {2661, 38}, {kNew, 47}, {2699, 269}, {kNew, 7}, {2968, 98}, {kNew, 3},
    {3066, 13}, {kNew, 10}, {3079, 323}, {kNew, 5}, {3407, 5}, {kNew, 5}, {3412, 93}, {kNew, 5},
    {3518, 223}, {kNew, 4}, {3745, 197}, {kNew, 1}, {3943, 17}, {kNew, 4}, {3964, 12}, {kNew, 1},
    {3977, 17}, {kNew, 4}, {3998, 12}, {kNew, 1}, {4011, 15}, {kNew, 3}, {4029, 792}, {kNew, 3},
    {4821, 64}, {kNew, 10}, {4885, 1275},
};
constexpr uint32_t kNewWords[] = {
    0x43425844, 0xba0a024a, 0x65cdceea, 0xe224d3b3, 0xc9eddeb3, 0x00000001, 0x00006100, 0x00006064, 0x00003f78, 0x00000050,
    0x00000fde, 0x04004058, 0x0000001b, 0x08000031, 0x00100012, 0x00000009, 0x0020800a, 0x00000001, 0x0000001c, 0x00004001,
    0x00000000, 0x0700003c, 0x00100012, 0x00000009, 0x0010000a, 0x00000009, 0x0010003a, 0x00000007, 0x0304001f, 0x0010000a,
    0x00000009, 0x09000000, 0x00100072, 0x00000009, 0x80100246, 0x00000041, 0x00000008, 0x00208246, 0x00000002, 0x00000041,
    0x07000010, 0x00100022, 0x00000005, 0x00100246, 0x00000009, 0x00100246, 0x00000009, 0x05000044, 0x00100082, 0x00000005,
    0x0010001a, 0x00000005, 0x08000038, 0x00100032, 0x0000000a, 0x00100086, 0x00000008, 0x00208556, 0x00000001, 0x0000001c,
    0x01000012, 0x05000036, 0x00100022, 0x00000005, 0x0010001a, 0x00000001, 0x01000015, 0x0304001f, 0x0010000a, 0x0000000b,
    0x01000012, 0x08000036, 0x001000f2, 0x00000009, 0x00004002, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x01000015,
    0x001000f2, 0x0000001a, 0x00100046, 0x00000000, 0x00107e46, 0x05000036, 0x00100082, 0x00000003, 0x0010002a, 0x0000001a,
    0x05000036, 0x00100042, 0x00000002, 0x0010000a, 0x0000001a, 0x40c00000, 0x00000000, 0x8d000048, 0x80000202, 0x80000202,
    0x3f800000, 0x40000000, 0x8d000048, 0x80000202, 0x80000202, 0x40400000, 0x40800000, 0x8d000048, 0x80000202, 0x80000202,
    0x40a00000, 0x8d000048, 0x80000202, 0x0304001f, 0x0010003a, 0x00000000, 0x01000012, 0x08000036, 0x001000e2, 0x00000002,
    0x00004002, 0x00000000, 0x00000000, 0x00000000, 0x00000000, 0x01000015,
};

}  // namespace sky_light
