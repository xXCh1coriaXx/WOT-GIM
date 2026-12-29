#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stdint.h>

// The interface copies the whole screen every frame (gameface/set_alpha), so that a panel can blur what is behind it,
// and draws its layers into that copy too. Mostly no panel does. This leaves the copy and its layers out until something
// reads it. That first time the copy is made late, from the screen as it is then; from there on the game's draws run.
// That one frame can blur a slightly newer screen than the game would, without the layers left out until then. NVIDIA only: not looked at on other brands.
namespace unread_copy {

// Everything but RegisterShader runs on the immediate context's thread.
class Pass {
public:
    void RegisterShader(ID3D11Device* device, uint64_t hash, ID3D11PixelShader* shader);  // any thread
    void BindShader(ID3D11PixelShader* shader) {
        m_bound = shader && shader == __atomic_load_n(&m_shader, __ATOMIC_ACQUIRE);
    }
    bool Skip(ID3D11DeviceContext* ctx) {  // true: leave this draw out
        return (m_bound || m_target) ? SkipSlow(ctx) : false;
    }
    // Before a draw, clear or copy can read it, or write it in another way.
    template <class View> void BeforeRead(ID3D11DeviceContext* ctx, UINT count, View* const* views) {
        for (UINT i = 0; m_copy && views && i < count; ++i) {
            if (IsCopy(views[i])) Read(ctx);
        }
    }
    void BeforeRead(ID3D11DeviceContext* ctx, ID3D11Resource* resource) {
        if (m_copy && resource == m_copy) Read(ctx);
    }
    // Before the game runs a command list, which can read it unseen.
    void BeforeCommandList(ID3D11DeviceContext* ctx) {
        if (m_target) Read(ctx);
    }
    void EndFrame();
    void Disable() { m_off = true; }  // the game can now read textures unseen; any thread
    void Release();

private:
    bool SkipSlow(ID3D11DeviceContext* ctx);
    bool IsCopy(ID3D11View* view) const;
    void Read(ID3D11DeviceContext* ctx);
    void DrawLate(ID3D11DeviceContext* ctx);
    void ReleaseFrame();

    static constexpr int kKeepFrames = 600;  // draw that long after a read

    volatile bool m_off = false;
    ID3D11PixelShader* volatile m_shader = nullptr;
    ID3D11VertexShader* m_triangle = nullptr;
    bool m_bound = false;
    ID3D11Resource* m_copy = nullptr;  // identity only: this frame's copy, drawn or not
    int m_keep = 0;
    // This frame's copy that was left out, or null.
    ID3D11RenderTargetView* m_target = nullptr;
    ID3D11ShaderResourceView* m_screen = nullptr;
    ID3D11SamplerState* m_sampler = nullptr;
    D3D11_VIEWPORT m_viewport = {};
};

}  // namespace unread_copy
