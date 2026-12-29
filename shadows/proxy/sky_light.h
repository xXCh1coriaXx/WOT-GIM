#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stdint.h>

// The game's lighting pass reads the light of the sky from a volume of eight slices: seven reads per pixel, each exactly at
// the middle of a slice, where the filter between slices does nothing but cost time. This class keeps the slices in a
// layered texture as well, and draws with the game's own shader changed to read that one. The changed shader also leaves out
// reads and maths that cannot change a pixel (shader_patches.h). The values are the same.
// NVIDIA only: untimed on other brands.
namespace sky_light {

// Everything but RegisterShader and Disable runs on the immediate context's thread.
class Pass {
public:
    void RegisterShader(ID3D11Device* device, uint64_t hash, const void* code, SIZE_T size, ID3D11PixelShader* shader);  // any thread
    void BindShader(ID3D11PixelShader* shader) {
        m_bound = shader && shader == __atomic_load_n(&m_game, __ATOMIC_ACQUIRE);
    }
    void Written(ID3D11Resource* resource) { m_stale = m_stale || resource == m_volume; }  // a copy or an update
    void MarkStale() { m_stale = true; }  // any write may have happened
    // Around every draw.
    void Before(ID3D11DeviceContext* ctx) {
        if (m_bound && !__atomic_load_n(&m_off, __ATOMIC_RELAXED)) Swap(ctx);
    }
    void After(ID3D11DeviceContext* ctx) {
        if (m_savedView) AfterSlow(ctx);
    }
    void Disable() { __atomic_store_n(&m_off, true, __ATOMIC_RELAXED); }  // the game can now write textures unseen; any thread
    void Release();

private:
    void AfterSlow(ID3D11DeviceContext* ctx);
    void Swap(ID3D11DeviceContext* ctx);
    bool Adopt(ID3D11DeviceContext* ctx, ID3D11Resource* volume);
    void ReleaseVolume();

    volatile bool m_off = false;
    ID3D11PixelShader* m_ours = nullptr;           // written before m_game, which publishes it
    ID3D11PixelShader* volatile m_game = nullptr;
    bool m_bound = false;

    ID3D11Resource* m_volume = nullptr;  // owns a reference, so no other texture can take its address
    ID3D11Texture2D* m_layers = nullptr;
    ID3D11ShaderResourceView* m_layersView = nullptr;
    bool m_stale = false;
    ID3D11ShaderResourceView* m_savedView = nullptr;  // set while swapped
};

}  // namespace sky_light
