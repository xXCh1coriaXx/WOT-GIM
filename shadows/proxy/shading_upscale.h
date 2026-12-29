#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stdint.h>

// The game shades corners and contact shadows at half size and brings the result to full size with nine reads per pixel.
// Ours takes five: the four half-size depths around a pixel come from one gather, and so does each colour. A gather reads
// the first mip of a view, so the depth's half-size mip needs a view of its own.
// NVIDIA only: untimed on other brands.
namespace shading_upscale {

// Everything but RegisterShader runs on the immediate context's thread.
class Pass {
public:
    void RegisterShader(ID3D11Device* device, uint64_t hash, ID3D11PixelShader* shader);  // any thread
    void BindShader(ID3D11PixelShader* shader) {
        m_bound = shader && shader == __atomic_load_n(&m_game, __ATOMIC_ACQUIRE);
    }
    // Around every draw.
    void Before(ID3D11DeviceContext* ctx) {
        if (m_bound) Swap(ctx);
    }
    void After(ID3D11DeviceContext* ctx) {
        if (m_swapped) Restore(ctx);
    }
    void Release();

private:
    void Swap(ID3D11DeviceContext* ctx);
    void Restore(ID3D11DeviceContext* ctx);
    void Adopt(ID3D11Resource* depth);

    ID3D11PixelShader* m_ours = nullptr;           // written before m_game, which publishes it
    ID3D11PixelShader* volatile m_game = nullptr;
    bool m_bound = false, m_swapped = false;

    ID3D11Resource* m_depth = nullptr;  // owns a reference, so no other texture can take its address
    ID3D11ShaderResourceView* m_halfDepth = nullptr;  // null: not a texture that we know
    ID3D11ShaderResourceView* m_savedView = nullptr;
};

}  // namespace shading_upscale
