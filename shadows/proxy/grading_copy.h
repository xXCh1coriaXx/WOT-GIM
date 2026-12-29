#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stdint.h>

// The game draws the finished scene, copies the whole screen, then grades the colours from the copy over the original.
// This class draws the scene into a texture of its own and lets the grading read that, which makes the copy needless.
// While one of the game's textures is out of date, any GPU work but the expected next step brings it up to date first.
namespace grading_copy {

// Everything but RegisterShader runs on the immediate context's thread.
class Pass {
public:
    void RegisterShader(uint64_t hash, ID3D11PixelShader* shader);  // any thread
    void BindShader(ID3D11PixelShader* shader) {
        m_role = Role::None;
        const LONG n = __atomic_load_n(&m_shaderCount, __ATOMIC_ACQUIRE);
        if (!shader || n == 0) return;
        for (LONG i = 0; i < n; ++i) {
            if (m_shaders[i] == shader) m_role = m_roles[i];
        }
    }
    // cinema: the cinema filter gives the grading a target of its own, so there is nothing to gain.
    void BeforeDraw(ID3D11DeviceContext* ctx, bool cinema) {
        if (m_role != Role::None || m_state != State::Idle) BeforeDrawSlow(ctx, cinema);
    }
    void AfterDraw(ID3D11DeviceContext* ctx) {
        if (m_savedTarget || m_savedInput) AfterDrawSlow(ctx);
    }
    // A copy between the top left corners. True if it must be left out.
    bool SkipCopy(ID3D11DeviceContext* ctx, ID3D11Resource* dst, ID3D11Resource* src, const D3D11_BOX* box);
    void BeforeClear(ID3D11DeviceContext* ctx, ID3D11RenderTargetView* view);
    void BeforeUpdate(ID3D11DeviceContext* ctx, ID3D11Resource* dst) {
        if (m_state != State::Idle && (dst == m_scene || dst == m_copy)) BringUpToDate(ctx);
    }
    // Before any other GPU work.
    void Flush(ID3D11DeviceContext* ctx) {
        if (m_state != State::Idle) BringUpToDate(ctx);
    }
    void Disable() { __atomic_store_n(&m_off, true, __ATOMIC_RELAXED); }  // the game can now read textures unseen; any thread
    void Release();

private:
    enum class Role { None, Scene, Grading };
    // Which of the game's textures lack what is in m_own: none, the scene, the scene and its copy, the copy.
    enum class State { Idle, SceneDrawn, Copied, Graded };
    static constexpr int kMaxShaders = 16;

    void BeforeDrawSlow(ID3D11DeviceContext* ctx, bool cinema);
    void AfterDrawSlow(ID3D11DeviceContext* ctx);

    void BringUpToDate(ID3D11DeviceContext* ctx);
    void Done();
    bool RedirectScene(ID3D11DeviceContext* ctx);
    bool RedirectGrading(ID3D11DeviceContext* ctx);
    bool EnsureOwn(ID3D11DeviceContext* ctx, const D3D11_TEXTURE2D_DESC& desc, DXGI_FORMAT view);

    volatile bool m_off = false;
    // Shaders are registered from loading threads: a slot is written before the count that publishes it.
    SRWLOCK m_lock = SRWLOCK_INIT;
    volatile LONG m_shaderCount = 0;
    ID3D11PixelShader* m_shaders[kMaxShaders] = {};
    Role m_roles[kMaxShaders] = {};

    Role m_role = Role::None;
    State m_state = State::Idle;
    ID3D11Resource* m_scene = nullptr;  // the game's textures; owned while not Idle
    ID3D11Resource* m_copy = nullptr;
    ID3D11Texture2D* m_own = nullptr;
    ID3D11RenderTargetView* m_ownTarget = nullptr;
    ID3D11ShaderResourceView* m_ownInput = nullptr;
    D3D11_TEXTURE2D_DESC m_ownDesc = {};
    ID3D11RenderTargetView* m_savedTarget = nullptr;  // the game's bindings, during one of the two draws
    ID3D11ShaderResourceView* m_savedInput = nullptr;
    bool m_logged = false;
};

}  // namespace grading_copy
