#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stddef.h>
#include <stdint.h>

// Versions of the game's pixel shaders that are the game's own code with a few words changed or added (shader_patches.h).
namespace shader_patch {

constexpr uint16_t kNew = 0xffff;
struct Piece {
    uint16_t from, count;  // in words of the game's shader, or kNew for the next ones of the patch's own
};
struct Patch {
    uint64_t hash;  // FNV-1a 64 of the game's shader
    const char* name;
    uint32_t gameSize, ourSize;  // bytes
    const Piece* pieces;
    size_t pieceCount;
    const uint32_t* added;
};

// Our version of the shader whose code this is, or null.
ID3D11PixelShader* Create(ID3D11Device* device, const Patch& patch, uint64_t hash, const void* code, SIZE_T size);

}  // namespace shader_patch
