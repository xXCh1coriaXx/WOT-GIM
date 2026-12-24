#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stdint.h>

// Replaces the game's water surface pixel shaders with water_surface.hlsl when they are created. Nothing changes at
// draw time: same slots, same constants, same targets.
namespace water_surface {

// Swaps *shader for ours if hash (FNV-1a 64 of the stock bytecode) is a known water surface shader. On any failure
// *shader stays the game's own. Returns true if swapped.
bool Replace(ID3D11Device* device, uint64_t hash, ID3D11PixelShader** shader);

}  // namespace water_surface
