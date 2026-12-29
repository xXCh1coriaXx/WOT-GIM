#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stdint.h>

// Leaves out the passes that prepare the water's surface (the copy of the scene, shadows and foam, reflections) while no
// water can be seen. Maps often have water below the ground or behind hills, and the game prepares it all the same.
// The GPU decides in the same frame: a predicate counts the visible pixels of a box around each piece of water
// (shaders/nvidia/water_box.hlsl). Only the water's own draws read what those passes write.
// NVIDIA only: untimed on other brands.
namespace water_skip {

// Everything but the Register functions runs on the immediate context's thread.
class Pass {
public:
    void RegisterVertexShader(uint64_t hash, ID3D11VertexShader* shader);  // any thread
    void RegisterPixelShader(uint64_t hash, ID3D11PixelShader* shader);    // any thread
    void BindShader(ID3D11PixelShader* shader) {
        m_role = Role::None;
        const LONG n = __atomic_load_n(&m_psCount, __ATOMIC_ACQUIRE);
        if (!shader || n == 0) return;
        for (LONG i = 0; i < n; ++i) {
            if (m_ps[i] == shader) m_role = m_roles[i];
        }
    }
    // Around every draw. BeginCount returns true if the draw must be issued once more, with the box shaders, before EndCount.
    bool BeginCount(ID3D11DeviceContext* ctx) {
        return (m_role == Role::Stencil && !__atomic_load_n(&m_off, __ATOMIC_RELAXED)) ? BeginCountSlow(ctx) : false;
    }
    void EndCount(ID3D11DeviceContext* ctx);
    void Before(ID3D11DeviceContext* ctx) {
        if (m_state != State::Idle && m_state != State::Drawn && m_role != Role::Stencil) BeforeSlow(ctx);
    }
    void After(ID3D11DeviceContext* ctx) {
        if (m_predicated) AfterSlow(ctx);
    }
    ID3D11Predicate* Hidden() const { return m_state == State::Ready ? m_predicate : nullptr; }  // FALSE skips
    // The same, also after the water was drawn.
    ID3D11Predicate* Counted() const { return m_state == State::Drawn ? m_predicate : Hidden(); }
    bool DrawsWater(ID3D11DeviceContext* ctx) const;  // the bound vertex shader is one of the water's surface
    void EndFrame(ID3D11DeviceContext* ctx);
    void Disable() { __atomic_store_n(&m_off, true, __ATOMIC_RELAXED); }  // the game can now read textures unseen; any thread
    void Release();

private:
    enum class Role { None, Stencil, Prepare, Half };
    enum class State { Idle, Counting, Ready, Drawn };
    static constexpr int kMaxShaders = 16;

    bool BeginCountSlow(ID3D11DeviceContext* ctx);
    void BeforeSlow(ID3D11DeviceContext* ctx);
    void AfterSlow(ID3D11DeviceContext* ctx);

    bool EnsurePipeline(ID3D11DeviceContext* ctx);
    uint64_t WaterShader(ID3D11DeviceContext* ctx) const;  // the hash of the bound vertex shader, 0 if not registered

    volatile bool m_off = false;
    SRWLOCK m_lock = SRWLOCK_INIT;  // a slot is written before the count that publishes it
    volatile LONG m_psCount = 0;
    ID3D11PixelShader* m_ps[kMaxShaders] = {};
    Role m_roles[kMaxShaders] = {};
    volatile LONG m_vsCount = 0;
    ID3D11VertexShader* m_vs[kMaxShaders] = {};
    uint64_t m_vsHash[kMaxShaders] = {};

    ID3D11VertexShader* m_boxVs = nullptr;
    ID3D11GeometryShader* m_boxGs = nullptr;
    ID3D11RasterizerState* m_raster = nullptr;
    ID3D11DepthStencilState* m_depth = nullptr;
    ID3D11Predicate* m_predicate = nullptr;

    Role m_role = Role::None;
    State m_state = State::Idle;
    ID3D11Resource* m_scene = nullptr;  // the stencil pass's colour target
    bool m_predicated = false;
    bool m_logged = false;

    // The game's state around the count.
    ID3D11VertexShader* m_savedVs = nullptr;
    ID3D11GeometryShader* m_savedGs = nullptr;
    ID3D11PixelShader* m_savedPs = nullptr;
    ID3D11Buffer* m_savedCb = nullptr;
    ID3D11RasterizerState* m_savedRaster = nullptr;
    ID3D11DepthStencilState* m_savedDepth = nullptr;
    UINT m_savedStencilRef = 0;
};

}  // namespace water_skip
