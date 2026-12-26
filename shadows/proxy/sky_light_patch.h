#pragma once

// Made by a script from the client's std_effects/resolve_lighting, pixel shader 131. These words of the game's shader
// change so that its volume at slot 6 becomes a layered texture: the declaration, seven reads, the slices they ask for
// (0.0625 + 0.125 * n becomes n), and the checksum in front. --check-sky-light compares its picture with the game's.
#include <stddef.h>
#include <stdint.h>

namespace sky_light {

constexpr uint64_t kGameHash = 0xe8cf2ec022efe1e5ull;
constexpr size_t kGameSize = 24640;
struct PatchWord {
    uint32_t index, value;
};
constexpr PatchWord kPatch[] = {
    {1, 0xfe3d8a33}, {2, 0xe974fc5a}, {3, 0x1231dcbf}, {4, 0xf4bcab85},
    {2176, 0x04004058}, {3741, 0x40c00000}, {3742, 0x00000000}, {3744, 0x80000202},
    {3942, 0x80000202}, {3960, 0x3f800000}, {3961, 0x40000000}, {3963, 0x80000202},
    {3976, 0x80000202}, {3994, 0x40400000}, {3995, 0x40800000}, {3997, 0x80000202},
    {4010, 0x80000202}, {4026, 0x40a00000}, {4028, 0x80000202},
};

}  // namespace sky_light
