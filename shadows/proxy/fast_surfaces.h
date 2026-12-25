#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stdint.h>

// Replaces the game's ground, wall and leaf pixel shaders, when they are created, with versions that draw the same
// picture but skip texture reads whose weight is zero.
namespace fast_surfaces {

// Swaps *shader for ours if hash (FNV-1a 64 of the stock bytecode) is one of them. On failure *shader stays.
bool Replace(ID3D11Device* device, uint64_t hash, ID3D11PixelShader** shader);

}  // namespace fast_surfaces