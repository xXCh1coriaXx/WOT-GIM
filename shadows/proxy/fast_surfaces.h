#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stdint.h>

// Replaces some of the game's pixel shaders (ground, walls, trees, tanks, smoke, particles), when they are created, with versions that
// draw the same picture but skip texture reads whose weight is zero and pixels that would not change.
namespace fast_surfaces {

// Swaps *shader for ours if hash (FNV-1a 64 of the stock bytecode) is one of them. On failure *shader stays. Any thread.
void Replace(ID3D11Device* device, uint64_t hash, const void* code, SIZE_T size, ID3D11PixelShader** shader);

}  // namespace fast_surfaces