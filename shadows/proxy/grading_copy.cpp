#include "grading_copy.h"

#include "cinema.h"
#include "config.h"
#include "pass_checks.h"

namespace grading_copy {

using namespace pass_checks;

namespace {

// hdr/combined_hdr_resolve #408 and #416: full screen, every channel written, nothing discarded.
bool IsSceneShader(uint64_t hash) {
    return hash == 0x160a45484c8909e1ull || hash == 0x443d6f6ac4c580bbull;
}

void SetTarget(ID3D11DeviceContext* ctx, ID3D11RenderTargetView* target) {
    ID3D11DepthStencilView* depth = nullptr;
    ctx->OMGetRenderTargets(0, nullptr, &depth);
    ctx->OMSetRenderTargets(1, &target, depth);
    SafeRelease(depth);
}

// The only target bound, or null. The caller releases it.
ID3D11RenderTargetView* OnlyTarget(ID3D11DeviceContext* ctx) {
    ID3D11RenderTargetView* views[D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT] = {};
    ctx->OMGetRenderTargets(D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT, views, nullptr);
    bool only = true;
    for (UINT i = 1; i < D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT; ++i) {
        if (views[i]) only = false;
        SafeRelease(views[i]);
    }
    if (only) return views[0];
    SafeRelease(views[0]);
    return nullptr;
}

}  // namespace

void Pass::RegisterShader(uint64_t hash, ID3D11PixelShader* shader) {
    const Role role = IsSceneShader(hash) ? Role::Scene : cinema::IsGradingShader(hash) ? Role::Grading : Role::None;
    if (role == Role::None) return;
    AcquireSRWLockExclusive(&m_lock);
    const LONG n = m_shaderCount;
    if (n < kMaxShaders) {
        shader->AddRef();
        m_shaders[n] = shader;
        m_roles[n] = role;
        InterlockedExchange(&m_shaderCount, n + 1);
    }
    ReleaseSRWLockExclusive(&m_lock);
}

void Pass::BindShader(ID3D11PixelShader* shader) {
    m_role = Role::None;
    const LONG n = m_shaderCount;
    for (LONG i = 0; i < n; ++i) {
        if (m_shaders[i] == shader) m_role = m_roles[i];
    }
}

bool Pass::EnsureOwn(ID3D11DeviceContext* ctx, const D3D11_TEXTURE2D_DESC& desc, DXGI_FORMAT view) {
    if (view != desc.Format) return false;
    if (m_ownInput && m_ownDesc.Width == desc.Width && m_ownDesc.Height == desc.Height && m_ownDesc.Format == desc.Format) {
        return true;
    }
    SafeRelease(m_ownInput);
    SafeRelease(m_ownTarget);
    SafeRelease(m_own);
    m_ownInput = nullptr;
    m_ownTarget = nullptr;
    m_own = nullptr;
    m_ownDesc = desc;
    m_ownDesc.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
    ID3D11Device* device = nullptr;
    ctx->GetDevice(&device);
    const bool ok = SUCCEEDED(device->CreateTexture2D(&m_ownDesc, nullptr, &m_own)) &&
                    SUCCEEDED(device->CreateRenderTargetView(m_own, nullptr, &m_ownTarget)) &&
                    SUCCEEDED(device->CreateShaderResourceView(m_own, nullptr, &m_ownInput));
    device->Release();
    if (!ok) m_off = true;
    return ok;
}

bool Pass::RedirectScene(ID3D11DeviceContext* ctx) {
    ID3D11RenderTargetView* const target = OnlyTarget(ctx);
    if (!target) return false;
    ID3D11Resource* const scene = ResourceOf(target);
    D3D11_RENDER_TARGET_VIEW_DESC view;
    target->GetDesc(&view);
    D3D11_TEXTURE2D_DESC desc;
    if (EnginePredicates(ctx) || !Replaces(ctx, scene, DXGI_FORMAT_UNKNOWN) || !Followable(scene, &desc) ||
        !EnsureOwn(ctx, desc, view.Format)) {
        target->Release();
        return false;
    }
    scene->AddRef();
    m_scene = scene;
    m_savedTarget = target;
    SetTarget(ctx, m_ownTarget);
    m_state = State::SceneDrawn;
    return true;
}

bool Pass::RedirectGrading(ID3D11DeviceContext* ctx) {
    ID3D11RenderTargetView* const target = OnlyTarget(ctx);
    const bool fits = target && ResourceOf(target) == m_scene && !EnginePredicates(ctx) &&
                      Replaces(ctx, m_scene, DXGI_FORMAT_UNKNOWN);
    SafeRelease(target);
    if (!fits || Input(ctx, 0) != m_copy || Input(ctx, 1) == m_copy) return false;  // the shader has two inputs
    ctx->PSGetShaderResources(0, 1, &m_savedInput);
    D3D11_SHADER_RESOURCE_VIEW_DESC view;
    m_savedInput->GetDesc(&view);
    if (view.Format != m_ownDesc.Format) {
        SafeRelease(m_savedInput);
        m_savedInput = nullptr;
        return false;
    }
    ctx->PSSetShaderResources(0, 1, &m_ownInput);
    m_state = State::Graded;
    if (!m_logged) ProxyLog(2, "Grading copy: first skip");
    m_logged = true;
    return true;
}

void Pass::BeforeDraw(ID3D11DeviceContext* ctx, bool cinema) {
    if (m_state == State::Copied && m_role == Role::Grading && RedirectGrading(ctx)) return;
    Flush(ctx);
    if (m_role == Role::Scene && !m_off && !cinema) RedirectScene(ctx);
}

void Pass::AfterDraw(ID3D11DeviceContext* ctx) {
    if (m_savedTarget) {
        SetTarget(ctx, m_savedTarget);
        m_savedTarget->Release();
        m_savedTarget = nullptr;
    }
    if (m_savedInput) {
        ctx->PSSetShaderResources(0, 1, &m_savedInput);
        m_savedInput->Release();
        m_savedInput = nullptr;
    }
}

bool Pass::SkipCopy(ID3D11DeviceContext* ctx, ID3D11Resource* dst, ID3D11Resource* src, const D3D11_BOX* box) {
    if (m_state == State::Idle) return false;
    const bool whole = !box || (!box->left && !box->top && !box->front && box->right == m_ownDesc.Width &&
                                box->bottom == m_ownDesc.Height && box->back == 1);
    D3D11_TEXTURE2D_DESC desc;
    if (whole && m_state == State::SceneDrawn && src == m_scene && dst && dst != m_scene && Followable(dst, &desc) &&
        desc.Width == m_ownDesc.Width && desc.Height == m_ownDesc.Height && desc.Format == m_ownDesc.Format &&
        !EnginePredicates(ctx)) {
        dst->AddRef();
        m_copy = dst;
        m_state = State::Copied;
        return true;
    }
    BringUpToDate(ctx);
    return false;
}

void Pass::BeforeClear(ID3D11DeviceContext* ctx, ID3D11RenderTargetView* view) {
    if (m_state == State::Graded && view && ResourceOf(view) == m_copy && !EnginePredicates(ctx)) {
        Done();  // the copy is never read again
    } else {
        Flush(ctx);
    }
}

void Pass::BringUpToDate(ID3D11DeviceContext* ctx) {
    ID3D11Predicate* predicate = nullptr;
    WINBOOL value = FALSE;
    ctx->GetPredication(&predicate, &value);
    if (predicate) ctx->SetPredication(nullptr, FALSE);
    if (m_state != State::Graded) ctx->CopyResource(m_scene, m_own);
    if (m_state != State::SceneDrawn) ctx->CopyResource(m_copy, m_own);
    if (predicate) {
        ctx->SetPredication(predicate, value);
        predicate->Release();
    }
    Done();
}

void Pass::Done() {
    SafeRelease(m_scene);
    SafeRelease(m_copy);
    m_scene = m_copy = nullptr;
    m_state = State::Idle;
}

void Pass::Release() {
    Done();
    for (LONG i = 0; i < m_shaderCount; ++i) m_shaders[i]->Release();
    m_shaderCount = 0;
    SafeRelease(m_ownInput);
    SafeRelease(m_ownTarget);
    SafeRelease(m_own);
    m_ownInput = nullptr;
    m_ownTarget = nullptr;
    m_own = nullptr;
    m_off = true;
}

}  // namespace grading_copy
