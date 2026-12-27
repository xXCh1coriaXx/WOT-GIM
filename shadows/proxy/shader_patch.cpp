#include "shader_patch.h"

#include <string.h>

#include <new>

namespace shader_patch {

ID3D11PixelShader* Create(ID3D11Device* device, const Patch& patch, uint64_t hash, const void* code, SIZE_T size) {
    if (hash != patch.hash || size != patch.gameSize) return nullptr;
    uint32_t* const words = new (std::nothrow) uint32_t[patch.ourSize / sizeof(uint32_t)];
    if (!words) return nullptr;
    uint32_t* to = words;
    const uint32_t* added = patch.added;
    for (size_t i = 0; i < patch.pieceCount; ++i) {
        const Piece& p = patch.pieces[i];
        const bool isNew = p.from == kNew;
        memcpy(to, isNew ? added : static_cast<const uint32_t*>(code) + p.from, p.count * sizeof(uint32_t));
        if (isNew) added += p.count;
        to += p.count;
    }
    ID3D11PixelShader* ours = nullptr;
    device->CreatePixelShader(words, patch.ourSize, nullptr, &ours);
    delete[] words;
    return ours;
}

}  // namespace shader_patch
