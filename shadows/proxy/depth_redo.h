#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stdint.h>

namespace water_skip { class Pass; }

// The game turns the depth buffer into distances, in full and in half size, before the lighting and again after the water,
// although only the water has changed it by then. The second time, the full size is redone where water was drawn, which
// the stencil tells, and nothing is redone if no water can be on screen (water_skip.h).
// Anything else that writes the depth or the distances in between makes the second time complete again.
// Works when water_skip does: on NVIDIA only.
namespace depth_redo {

// Everything but RegisterPixelShader runs on the immediate context's thread.
class Pass {
public:
    void RegisterPixelShader(ID3D11Device* device, uint64_t hash, ID3D11PixelShader* shader);  // any thread
    void BindShader(ID3D11PixelShader* shader) {
        m_role = Role::None;
        const LONG n = __atomic_load_n(&m_count, __ATOMIC_ACQUIRE);
        if (!shader || n == 0) return;
        for (LONG i = 0; i < n; ++i) {
            if (m_shaders[i] == shader) m_role = m_roles[i];
        }
    }
    // Around every draw, after water_skip has seen it.
    void Before(ID3D11DeviceContext* ctx, const water_skip::Pass& water) {
        if (!__atomic_load_n(&m_off, __ATOMIC_RELAXED) && (m_role != Role::None || (m_distance && !m_changed))) {
            BeforeSlow(ctx, water);
        }
    }
    void After(ID3D11DeviceContext* ctx) {
        if (m_predicated || m_savedTarget) AfterSlow(ctx);
    }
    // Around every clear of a view.
    void BeforeClear(ID3D11DeviceContext* ctx, ID3D11View* view, const water_skip::Pass& water);
    void AfterClear(ID3D11DeviceContext* ctx) {
        if (m_predicated) EndPredication(ctx);
    }
    void Written(ID3D11Resource* resource) {  // a copy or an update
        if (resource && (resource == m_depth || resource == m_distance || resource == m_halfDepth)) m_changed = true;
    }
    void EndFrame();                         // also when anything may have been written
    void Disable() { __atomic_store_n(&m_off, true, __ATOMIC_RELAXED); }  // the game can now write textures unseen; any thread
    void Release();

private:
    enum class Role { None, Full, Half };
    static constexpr int kMaxShaders = 8;

    void BeforeSlow(ID3D11DeviceContext* ctx, const water_skip::Pass& water);
    void AfterSlow(ID3D11DeviceContext* ctx);

    void BeforeFull(ID3D11DeviceContext* ctx, ID3D11Predicate* hidden);
    void BeforeHalf(ID3D11DeviceContext* ctx, ID3D11Predicate* hidden);
    void OtherDraw(ID3D11DeviceContext* ctx, const water_skip::Pass& water);
    void LimitToWater(ID3D11DeviceContext* ctx);
    void Predicate(ID3D11DeviceContext* ctx, ID3D11Predicate* hidden);
    void EndPredication(ID3D11DeviceContext* ctx);

    volatile bool m_off = false;
    SRWLOCK m_lock = SRWLOCK_INIT;  // a slot is written before the count that publishes it
    volatile LONG m_count = 0;
    ID3D11PixelShader* m_shaders[kMaxShaders] = {};
    Role m_roles[kMaxShaders] = {};
    Role m_role = Role::None;

    // This frame's textures, with a reference.
    ID3D11Resource* m_depth = nullptr;
    ID3D11Resource* m_distance = nullptr;   // full size in mip 0, half size in mip 1
    ID3D11Resource* m_halfDepth = nullptr;  // null until the first time is over
    bool m_changed = false;       // written by something this class does not know
    bool m_waterDrawn = false;
    bool m_marked = false;        // the stencil tells every pixel of it
    bool m_redoing = false;       // between the two parts of the second time
    bool m_predicated = false;
    bool m_logged = false;

    ID3D11DepthStencilView* m_readOnly = nullptr;  // of m_readOnlyOf
    ID3D11Resource* m_readOnlyOf = nullptr;
    ID3D11DepthStencilState* m_onlyWater = nullptr;
    ID3D11RenderTargetView* m_savedTarget = nullptr;  // set while limited
    ID3D11DepthStencilState* m_savedState = nullptr;
    UINT m_savedRef = 0;
};

}  // namespace depth_redo
