#include "depth_redo.h"

#include "config.h"
#include "pass_checks.h"
#include "shader_override.h"
#include "water_skip.h"

namespace depth_redo {

using namespace pass_checks;

namespace {

constexpr uint64_t kFullPs = 0x99cbc951d52bf221ull;  // auxiliary/hierarchical_z #7
constexpr uint64_t kHalfPs = 0x433ba88fb1ce5e05ull;  // auxiliary/hierarchical_z #8
constexpr UINT8 kWaterMask = 0x0f, kWaterMark = 1;   // the stencil bits in which the water leaves its mark

void Hold(ID3D11Resource** slot, ID3D11Resource* resource) {
    if (resource) resource->AddRef();
    SafeRelease(*slot);
    *slot = resource;
}

// The bound target, if it is this mip of a texture that only draws, clears and copies can write.
ID3D11Resource* TargetMip(ID3D11RenderTargetView* target, UINT mip) {
    if (!target) return nullptr;
    D3D11_RENDER_TARGET_VIEW_DESC view;
    target->GetDesc(&view);
    ID3D11Resource* const resource = ResourceOf(target);
    if (view.ViewDimension != D3D11_RTV_DIMENSION_TEXTURE2D || view.Texture2D.MipSlice != mip) return nullptr;
    D3D11_TEXTURE2D_DESC desc;
    static_cast<ID3D11Texture2D*>(resource)->GetDesc(&desc);
    return desc.BindFlags & D3D11_BIND_UNORDERED_ACCESS ? nullptr : resource;
}

struct Writes {
    bool depth, stencil, marksWater;
};

Writes DepthWrites(ID3D11DeviceContext* ctx) {
    ID3D11DepthStencilState* state = nullptr;
    UINT ref;
    ctx->OMGetDepthStencilState(&state, &ref);
    if (!state) return {true, false, false};
    D3D11_DEPTH_STENCIL_DESC d;
    state->GetDesc(&d);
    state->Release();
    const bool marks = d.StencilEnable && (d.StencilWriteMask & kWaterMask) == kWaterMask && (ref & kWaterMask) == kWaterMark &&
                       d.FrontFace.StencilFunc == D3D11_COMPARISON_ALWAYS && d.FrontFace.StencilPassOp == D3D11_STENCIL_OP_REPLACE &&
                       d.BackFace.StencilFunc == D3D11_COMPARISON_ALWAYS && d.BackFace.StencilPassOp == D3D11_STENCIL_OP_REPLACE;
    return {d.DepthEnable && d.DepthWriteMask != D3D11_DEPTH_WRITE_MASK_ZERO, d.StencilEnable && d.StencilWriteMask != 0, marks};
}

}  // namespace

void Pass::RegisterPixelShader(ID3D11Device* device, uint64_t hash, ID3D11PixelShader* shader) {
    if ((hash != kFullPs && hash != kHalfPs) || shader_override::CardVendor(device) != shader_override::kNvidia) return;
    AcquireSRWLockExclusive(&m_lock);
    const LONG n = m_count;
    if (n < kMaxShaders) {
        shader->AddRef();
        m_shaders[n] = shader;
        m_roles[n] = hash == kFullPs ? Role::Full : Role::Half;
        InterlockedExchange(&m_count, n + 1);
    }
    ReleaseSRWLockExclusive(&m_lock);
}

void Pass::BindShader(ID3D11PixelShader* shader) {
    m_role = Role::None;
    const LONG n = m_count;
    for (LONG i = 0; i < n; ++i) {
        if (m_shaders[i] == shader) m_role = m_roles[i];
    }
}

void Pass::Predicate(ID3D11DeviceContext* ctx, ID3D11Predicate* hidden) {
    ctx->SetPredication(hidden, FALSE);  // the GPU skips it if no water can be on screen
    m_predicated = true;
}

void Pass::EndPredication(ID3D11DeviceContext* ctx) {
    if (m_predicated) ctx->SetPredication(nullptr, FALSE);
    m_predicated = false;
}

// Outside the water, the target already holds what the draw would write.
void Pass::LimitToWater(ID3D11DeviceContext* ctx) {
    ID3D11Device* device = nullptr;
    ctx->GetDevice(&device);
    if (m_readOnlyOf != m_depth) {
        SafeRelease(m_readOnly);
        m_readOnly = nullptr;
        Hold(&m_readOnlyOf, m_depth);
        D3D11_TEXTURE2D_DESC desc;
        static_cast<ID3D11Texture2D*>(m_depth)->GetDesc(&desc);
        D3D11_DEPTH_STENCIL_VIEW_DESC view = {};
        view.Format = desc.Format == DXGI_FORMAT_R24G8_TYPELESS      ? DXGI_FORMAT_D24_UNORM_S8_UINT
                      : desc.Format == DXGI_FORMAT_R32G8X24_TYPELESS ? DXGI_FORMAT_D32_FLOAT_S8X24_UINT
                                                                     : DXGI_FORMAT_UNKNOWN;
        view.ViewDimension = D3D11_DSV_DIMENSION_TEXTURE2D;
        view.Flags = D3D11_DSV_READ_ONLY_DEPTH | D3D11_DSV_READ_ONLY_STENCIL;
        if (view.Format != DXGI_FORMAT_UNKNOWN && desc.SampleDesc.Count == 1) {
            device->CreateDepthStencilView(m_depth, &view, &m_readOnly);
        }
    }
    if (!m_onlyWater) {
        D3D11_DEPTH_STENCIL_DESC d = {};
        d.StencilEnable = TRUE;
        d.StencilReadMask = kWaterMask;
        d.FrontFace = {D3D11_STENCIL_OP_KEEP, D3D11_STENCIL_OP_KEEP, D3D11_STENCIL_OP_KEEP, D3D11_COMPARISON_EQUAL};
        d.BackFace = d.FrontFace;
        device->CreateDepthStencilState(&d, &m_onlyWater);
    }
    device->Release();
    if (!m_readOnly || !m_onlyWater) return;
    ctx->OMGetRenderTargets(1, &m_savedTarget, nullptr);
    ctx->OMGetDepthStencilState(&m_savedState, &m_savedRef);
    ctx->OMSetRenderTargets(1, &m_savedTarget, m_readOnly);
    ctx->OMSetDepthStencilState(m_onlyWater, kWaterMark);
}

void Pass::BeforeFull(ID3D11DeviceContext* ctx, ID3D11Predicate* hidden) {
    ID3D11RenderTargetView* target = nullptr;
    ID3D11DepthStencilView* dsv = nullptr;
    ctx->OMGetRenderTargets(1, &target, &dsv);
    ID3D11Resource* const distance = TargetMip(target, 0);
    ID3D11Resource* const depth = Input(ctx, 0);
    const bool usable = distance && depth && !dsv && BlendAllows(ctx, false);
    m_redoing = usable && hidden && m_halfDepth && !m_changed && distance == m_distance && depth == m_depth;
    if (!m_redoing) {
        Hold(&m_distance, usable ? distance : nullptr);
        Hold(&m_depth, usable ? depth : nullptr);
        Hold(&m_halfDepth, nullptr);
        m_changed = false;
    }
    SafeRelease(target);
    SafeRelease(dsv);
    if (!m_redoing) return;
    if (!m_logged) {
        m_logged = true;
        ProxyLog(2, "Distances after the water: redone only where water is");
    }
    if (m_marked) LimitToWater(ctx);
    Predicate(ctx, hidden);
}

void Pass::BeforeHalf(ID3D11DeviceContext* ctx, ID3D11Predicate* hidden) {
    if (!m_distance) return;
    ID3D11RenderTargetView* target = nullptr;
    ID3D11DepthStencilView* dsv = nullptr;
    ctx->OMGetRenderTargets(1, &target, &dsv);
    ID3D11Resource* const halfDepth = ResourceOf(dsv);
    const bool usable = halfDepth && TargetMip(target, 1) == m_distance && Input(ctx, 0) == m_distance;
    SafeRelease(target);
    SafeRelease(dsv);
    if (m_redoing) {
        if (usable && hidden && halfDepth == m_halfDepth) Predicate(ctx, hidden);
        m_redoing = false;
        m_changed = true;  // a third time is unknown
        return;
    }
    Hold(&m_halfDepth, usable && !m_changed ? halfDepth : nullptr);
    m_marked = m_waterDrawn = false;
}

void Pass::OtherDraw(ID3D11DeviceContext* ctx, const water_skip::Pass& water) {
    if (!m_distance || m_changed) return;
    ID3D11RenderTargetView* targets[D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT] = {};
    ID3D11DepthStencilView* dsv = nullptr;
    ctx->OMGetRenderTargets(D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT, targets, &dsv);
    for (ID3D11RenderTargetView* t : targets) {
        if (t && ResourceOf(t) == m_distance) m_changed = true;
        SafeRelease(t);
    }
    ID3D11Resource* const depth = ResourceOf(dsv);
    SafeRelease(dsv);
    if (!depth || (depth != m_depth && depth != m_halfDepth)) return;
    const Writes writes = DepthWrites(ctx);
    if (depth != m_depth) {
        if (writes.depth || writes.stencil) m_changed = true;
        return;
    }
    if (writes.depth) {
        if (!water.Counted() || !water.DrawsWater(ctx)) {
            m_changed = true;
        } else {
            m_marked = writes.marksWater && (m_marked || !m_waterDrawn);
            m_waterDrawn = true;
        }
    } else if (writes.stencil && m_waterDrawn) {
        m_marked = false;
    }
}

void Pass::Before(ID3D11DeviceContext* ctx, const water_skip::Pass& water) {
    if (m_off) return;
    if (m_role != Role::None && EnginePredicates(ctx)) {
        EndFrame();
    } else if (m_role == Role::Full) {
        BeforeFull(ctx, water.Counted());
    } else if (m_role == Role::Half) {
        BeforeHalf(ctx, water.Counted());
    } else {
        OtherDraw(ctx, water);
    }
}

void Pass::After(ID3D11DeviceContext* ctx) {
    EndPredication(ctx);
    if (!m_savedTarget) return;
    ctx->OMSetRenderTargets(1, &m_savedTarget, nullptr);
    ctx->OMSetDepthStencilState(m_savedState, m_savedRef);
    SafeRelease(m_savedTarget);
    SafeRelease(m_savedState);
    m_savedTarget = nullptr;
    m_savedState = nullptr;
}

void Pass::BeforeClear(ID3D11DeviceContext* ctx, ID3D11View* view, const water_skip::Pass& water) {
    if (m_off || !m_distance || !view) return;
    ID3D11Resource* const resource = ResourceOf(view);
    if (resource == m_depth) {
        m_changed = true;
    } else if (m_halfDepth && (resource == m_distance || resource == m_halfDepth)) {
        ID3D11Predicate* const hidden = water.Counted();
        if (m_redoing && hidden && !EnginePredicates(ctx)) {
            Predicate(ctx, hidden);
        } else {
            m_changed = true;
        }
    }
}

void Pass::Written(ID3D11Resource* resource) {
    if (resource && (resource == m_depth || resource == m_distance || resource == m_halfDepth)) m_changed = true;
}

void Pass::EndFrame() {
    Hold(&m_depth, nullptr);
    Hold(&m_distance, nullptr);
    Hold(&m_halfDepth, nullptr);
    m_changed = m_marked = m_waterDrawn = m_redoing = false;
}

void Pass::Release() {
    EndFrame();
    for (LONG i = 0; i < m_count; ++i) m_shaders[i]->Release();
    m_count = 0;
    SafeRelease(m_readOnly);
    SafeRelease(m_readOnlyOf);
    SafeRelease(m_onlyWater);
    m_off = true;
}

}  // namespace depth_redo
