#include "empty_pass.h"

#include "config.h"
#include "empty_pass_dxbc.h"

namespace empty_pass {

enum class Kind { Spread, LensInput, Interface, OutlineMark, Overlay };

struct PassInfo {
    uint64_t hash;
    Kind kind;
    int secondInput;  // Spread: this slot must be zero on the same condition too (0 = none)
    DXGI_FORMAT target;  // the only format in which the pass turns zero into zero (UNKNOWN = any)
};

namespace {

const PassInfo kPasses[] = {
    // Zero in, zero out.
    {0x20c989c799d41519ull, Kind::Spread, 0, DXGI_FORMAT_UNKNOWN},  // bilateral_blur, horizontal
    {0xf1c71748126e6438ull, Kind::Spread, 0, DXGI_FORMAT_UNKNOWN},  // bilateral_blur, vertical
    {0x53dd2d4fb8df4aaeull, Kind::Spread, 0, DXGI_FORMAT_R11G11B10_FLOAT},  // lens_flare #11, ghosts
    {0xb21b7159026740d2ull, Kind::Spread, 3, DXGI_FORMAT_R11G11B10_FLOAT},  // lens_flare #4, sum of ghosts and halo
    {0x3b24bef5048689deull, Kind::Spread, 0, DXGI_FORMAT_UNKNOWN},  // taa #5, outline smoothing; its history is clamped to this frame
    // Redrawn with a shader that discards zero pixels, so a predicate can tell whether anything is left.
    {0xc9a3cf50008e04cfull, Kind::LensInput, 0, DXGI_FORMAT_R11G11B10_FLOAT},  // lens_flare #12, bright parts
    {0x1d1a61fea5675f7dull, Kind::Interface, 0, DXGI_FORMAT_R8G8B8A8_UNORM},  // convert_to_straight_alpha #1
    // Always drawn, for its stencil. Its colour stays zero if the mask is.
    {0x47783ffc4c75d6b7ull, Kind::OutlineMark, 0, DXGI_FORMAT_UNKNOWN},  // edgeDetect/transfer #11
    // Blended by the input's alpha: zero changes nothing.
    {0x8205841150ff8fc0ull, Kind::Overlay, 0, DXGI_FORMAT_UNKNOWN},  // speedtree/semitransparent #1
    {0xb5308a060ce08689ull, Kind::Overlay, 0, DXGI_FORMAT_UNKNOWN},  // edgeDetect/transfer #21
    {0xe4594b50d39de5eaull, Kind::Overlay, 0, DXGI_FORMAT_UNKNOWN},  // gameface/blend_mode #4
};

void SafeRelease(IUnknown* object) {
    if (object) object->Release();
}

ID3D11Resource* ResourceOf(ID3D11View* view) {
    ID3D11Resource* resource = nullptr;
    if (view) {
        view->GetResource(&resource);
        resource->Release();  // the view keeps it
    }
    return resource;
}

ID3D11Resource* Input(ID3D11DeviceContext* ctx, UINT slot) {
    ID3D11ShaderResourceView* view = nullptr;
    ctx->PSGetShaderResources(slot, 1, &view);
    ID3D11Resource* resource = ResourceOf(view);
    SafeRelease(view);  // still bound
    return resource;
}

// One plain surface that only draws, clears and copies on this device can write.
bool Followable(ID3D11Resource* resource, D3D11_TEXTURE2D_DESC* desc) {
    D3D11_RESOURCE_DIMENSION dimension;
    resource->GetType(&dimension);
    if (dimension != D3D11_RESOURCE_DIMENSION_TEXTURE2D) return false;
    static_cast<ID3D11Texture2D*>(resource)->GetDesc(desc);
    return desc->MipLevels == 1 && desc->ArraySize == 1 && desc->SampleDesc.Count == 1 &&
           desc->Usage == D3D11_USAGE_DEFAULT && !desc->CPUAccessFlags && !desc->MiscFlags &&
           !(desc->BindFlags & D3D11_BIND_UNORDERED_ACCESS);
}

// A texture without alpha reads as alpha 1, so there zero is black rather than nothing.
bool HasAlpha(ID3D11Resource* followed) {
    D3D11_TEXTURE2D_DESC desc;
    static_cast<ID3D11Texture2D*>(followed)->GetDesc(&desc);
    return desc.Format == DXGI_FORMAT_R16G16B16A16_FLOAT || desc.Format == DXGI_FORMAT_R8G8B8A8_UNORM ||
           desc.Format == DXGI_FORMAT_B8G8R8A8_UNORM;
}

bool KeepsStencil(const D3D11_DEPTH_STENCILOP_DESC& face) {
    return face.StencilFailOp == D3D11_STENCIL_OP_KEEP && face.StencilDepthFailOp == D3D11_STENCIL_OP_KEEP &&
           face.StencilPassOp == D3D11_STENCIL_OP_KEEP;
}

// overlay: the draw writes no depth or stencil. Otherwise: no depth or stencil test can reject a pixel.
bool DepthAllows(ID3D11DeviceContext* ctx, bool overlay) {
    ID3D11DepthStencilView* view = nullptr;
    ctx->OMGetRenderTargets(0, nullptr, &view);
    if (!view) return true;
    view->Release();
    ID3D11DepthStencilState* state = nullptr;
    UINT ref;
    ctx->OMGetDepthStencilState(&state, &ref);
    if (!state) return false;
    D3D11_DEPTH_STENCIL_DESC d;
    state->GetDesc(&d);
    state->Release();
    if (!overlay) return !d.DepthEnable && !d.StencilEnable;
    return (!d.DepthEnable || d.DepthWriteMask == D3D11_DEPTH_WRITE_MASK_ZERO) &&
           (!d.StencilEnable || (KeepsStencil(d.FrontFace) && KeepsStencil(d.BackFace)));
}

// overlay: source zero leaves the target as it is. Otherwise: the draw replaces every channel.
bool BlendAllows(ID3D11DeviceContext* ctx, bool overlay) {
    ID3D11BlendState* state = nullptr;
    FLOAT factor[4];
    UINT sampleMask;
    ctx->OMGetBlendState(&state, factor, &sampleMask);
    if (!state) return !overlay && sampleMask == 0xffffffff;
    D3D11_BLEND_DESC d;
    state->GetDesc(&d);
    state->Release();
    const D3D11_RENDER_TARGET_BLEND_DESC& t = d.RenderTarget[0];
    if (d.AlphaToCoverageEnable) return false;
    if (!overlay) return !t.BlendEnable && t.RenderTargetWriteMask == D3D11_COLOR_WRITE_ENABLE_ALL && sampleMask == 0xffffffff;
    const bool alphaKept = !(t.RenderTargetWriteMask & D3D11_COLOR_WRITE_ENABLE_ALPHA) ||
                           (t.DestBlendAlpha == D3D11_BLEND_INV_SRC_ALPHA && t.BlendOpAlpha == D3D11_BLEND_OP_ADD);
    return t.BlendEnable && t.SrcBlend == D3D11_BLEND_SRC_ALPHA && t.DestBlend == D3D11_BLEND_INV_SRC_ALPHA &&
           t.BlendOp == D3D11_BLEND_OP_ADD && alphaKept;
}

bool CoversTarget(ID3D11DeviceContext* ctx, const D3D11_TEXTURE2D_DESC& desc) {
    D3D11_VIEWPORT view[D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE];
    UINT count = D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE;
    ctx->RSGetViewports(&count, view);
    if (!count || view[0].TopLeftX != 0 || view[0].TopLeftY != 0 || view[0].Width != static_cast<float>(desc.Width) ||
        view[0].Height != static_cast<float>(desc.Height)) {
        return false;
    }
    ID3D11RasterizerState* state = nullptr;
    ctx->RSGetState(&state);
    if (!state) return true;
    D3D11_RASTERIZER_DESC d;
    state->GetDesc(&d);
    state->Release();
    return !d.ScissorEnable;
}

// The draw replaces every pixel of the target.
bool Replaces(ID3D11DeviceContext* ctx, ID3D11Resource* target, DXGI_FORMAT format) {
    D3D11_TEXTURE2D_DESC desc;
    return Followable(target, &desc) && (format == DXGI_FORMAT_UNKNOWN || desc.Format == format) && CoversTarget(ctx, desc) &&
           BlendAllows(ctx, false) && DepthAllows(ctx, false);
}

bool EnginePredicates(ID3D11DeviceContext* ctx) {
    ID3D11Predicate* predicate = nullptr;
    WINBOOL value;
    ctx->GetPredication(&predicate, &value);
    SafeRelease(predicate);
    return predicate != nullptr;
}

}  // namespace

void Skipper::RegisterShader(ID3D11Device* device, uint64_t hash, ID3D11PixelShader* shader) {
    const PassInfo* pass = nullptr;
    for (const PassInfo& p : kPasses) {
        if (p.hash == hash) pass = &p;
    }
    if (!pass) return;
    AcquireSRWLockExclusive(&m_lock);
    if (pass->kind == Kind::LensInput && !m_lensCount) {
        device->CreatePixelShader(kEmptyPassLens, sizeof(kEmptyPassLens), nullptr, &m_lensCount);
    }
    if (pass->kind == Kind::Interface && !m_interfaceCount) {
        device->CreatePixelShader(kEmptyPassInterface, sizeof(kEmptyPassInterface), nullptr, &m_interfaceCount);
    }
    const LONG n = m_shaderCount;
    if (n < kMaxShaders) {
        shader->AddRef();
        m_shaders[n] = shader;
        m_passes[n] = pass;
        InterlockedExchange(&m_shaderCount, n + 1);
    }
    ReleaseSRWLockExclusive(&m_lock);
}

void Skipper::BindShader(ID3D11PixelShader* shader) {
    m_shader = shader;
    m_pass = nullptr;
    const LONG n = m_shaderCount;
    for (LONG i = 0; i < n; ++i) {
        if (m_shaders[i] == shader) m_pass = m_passes[i];
    }
}

Skipper::Zero* Skipper::Find(ID3D11Resource* resource) {
    if (resource) {
        for (Zero& z : m_zeros) {
            if (z.resource == resource) return &z;
        }
    }
    return nullptr;
}

bool Skipper::SetZero(ID3D11Resource* resource, int predicate) {
    Zero* z = Find(resource);
    for (int i = 0; !z && i < kMaxZeros; ++i) {
        if (!m_zeros[i].resource) z = &m_zeros[i];
    }
    if (!z) return false;
    if (!z->resource) resource->AddRef();
    *z = {resource, predicate};
    return true;
}

void Skipper::Written(ID3D11Resource* resource) {
    if (!resource) return;
    if (resource == m_interfaceIn || resource == m_interfaceOut) m_interfaceValid = false;
    if (Zero* z = Find(resource)) {
        z->resource->Release();
        z->resource = nullptr;
    }
}

void Skipper::Watch(ID3D11Resource* resource) {
    if (!resource) return;
    for (ID3D11Resource* w : m_watched) {
        if (w == resource) return;
    }
    m_watched[m_nextWatched] = resource;
    m_nextWatched = (m_nextWatched + 1) % kMaxWatched;
}

int Skipper::NewPredicate(ID3D11DeviceContext* ctx, int index) {
    if (!m_predicates[index]) {
        ID3D11Device* device = nullptr;
        ctx->GetDevice(&device);
        const D3D11_QUERY_DESC desc = {D3D11_QUERY_OCCLUSION_PREDICATE, 0};
        device->CreatePredicate(&desc, &m_predicates[index]);
        device->Release();
    }
    return m_predicates[index] ? index : kNone;
}

void Skipper::OpenCount(ID3D11DeviceContext* ctx, int predicate) {
    ctx->Begin(m_predicates[predicate]);
    m_open = predicate;
}

void Skipper::CloseCount(ID3D11DeviceContext* ctx) {
    if (m_open == kNone) return;
    ctx->End(m_predicates[m_open]);
    m_open = kNone;
}

void Skipper::DropFrame(ID3D11DeviceContext* ctx) {
    CloseCount(ctx);
    for (Zero& z : m_zeros) {
        if (z.resource && !(m_interfaceValid && z.resource == m_interfaceOut)) {
            z.resource->Release();
            z.resource = nullptr;
        }
    }
}

void Skipper::DropAll(ID3D11DeviceContext* ctx) {
    m_interfaceValid = false;
    DropFrame(ctx);
}

void Skipper::EndFrame(ID3D11DeviceContext* ctx) {
    if (++m_frame % kInterfaceFrames == 0) m_interfaceValid = false;
    DropFrame(ctx);
    if (!m_interfaceValid) {
        SafeRelease(m_interfaceIn);
        SafeRelease(m_interfaceOut);
        m_interfaceIn = m_interfaceOut = nullptr;
    }
    m_nextPredicate = 0;
    m_targetCount = 0;
    BindShader(nullptr);
}

void Skipper::Release() {
    for (Zero& z : m_zeros) SafeRelease(z.resource);
    for (LONG i = 0; i < m_shaderCount; ++i) m_shaders[i]->Release();
    for (ID3D11Predicate* p : m_predicates) SafeRelease(p);
    SafeRelease(m_lensCount);
    SafeRelease(m_interfaceCount);
    SafeRelease(m_interfaceIn);
    SafeRelease(m_interfaceOut);
    m_shaderCount = 0;
    m_off = true;
}

void Skipper::SetTargets(ID3D11DeviceContext* ctx, UINT count, ID3D11RenderTargetView* const* views) {
    if (m_off) return;
    ID3D11Resource* const first = count && views ? ResourceOf(views[0]) : nullptr;
    if (m_targetCount && first != m_targets[0]) CloseCount(ctx);
    m_targetCount = 0;
    for (UINT i = 0; i < count && i < kMaxTargets && views; ++i) {
        m_targets[i] = i ? ResourceOf(views[i]) : first;
        if (m_targets[i]) m_targetCount = i + 1;
        // Draws are followed into the first target only.
        if (i || first == m_interfaceIn) Written(m_targets[i]);
    }
}

void Skipper::Cleared(ID3D11DeviceContext* ctx, ID3D11RenderTargetView* view, const FLOAT color[4]) {
    if (m_off || !view) return;
    ID3D11Resource* const resource = ResourceOf(view);
    if (m_targetCount && resource == m_targets[0]) CloseCount(ctx);
    Written(resource);
    if (color[0] != 0 || color[1] != 0 || color[2] != 0 || color[3] != 0) return;
    for (UINT i = 1; i < m_targetCount; ++i) {
        if (m_targets[i] == resource) return;
    }
    for (ID3D11Resource* w : m_watched) {
        D3D11_TEXTURE2D_DESC desc;
        if (w == resource && Followable(resource, &desc) && !EnginePredicates(ctx)) {  // predication skips clears too
            SetZero(resource, kCertain);
            return;
        }
    }
}

// A draw this class knows nothing about. Into a target that is still clear, a predicate counts it and those after it.
void Skipper::OtherDraw(ID3D11DeviceContext* ctx) {
    if (!m_targetCount || !m_targets[0] || m_open != kNone) return;
    ID3D11Resource* const target = m_targets[0];
    const Zero* z = Find(target);
    const bool clear = z && z->predicate == kCertain;
    if (z || target == m_interfaceOut) Written(target);
    if (!clear || m_nextPredicate >= kFramePredicates) return;
    const int predicate = NewPredicate(ctx, m_nextPredicate);
    if (predicate == kNone || !SetZero(target, predicate)) return;
    ++m_nextPredicate;
    OpenCount(ctx, predicate);
}

void Skipper::ClearTarget(ID3D11DeviceContext* ctx) {
    CloseCount(ctx);
    ID3D11RenderTargetView* view = nullptr;
    ctx->OMGetRenderTargets(1, &view, nullptr);
    const FLOAT zero[4] = {};
    ctx->ClearRenderTargetView(view, zero);
    view->Release();
    Written(m_targets[0]);
}

void Skipper::LogSkip() {
    const uint32_t bit = 1u << (m_pass - kPasses);
    if (m_logged & bit) return;
    m_logged |= bit;
    ProxyLog(2, "Empty pass %016llx: first skip", static_cast<unsigned long long>(m_pass->hash));
}

bool Skipper::LeaveOut(ID3D11DeviceContext* ctx, int predicate) {
    LogSkip();
    if (predicate == kCertain) return false;
    ctx->SetPredication(m_predicates[predicate], FALSE);  // the GPU skips the draw if no sample was drawn
    m_predicated = true;
    return true;
}

bool Skipper::SkipPass(ID3D11DeviceContext* ctx) {
    ID3D11Resource* const input = Input(ctx, 0);
    if (m_pass->kind == Kind::Overlay) {
        OtherDraw(ctx);
        Watch(input);
        const Zero* z = Find(input);
        return !z || !HasAlpha(input) || !BlendAllows(ctx, true) || !DepthAllows(ctx, true) || LeaveOut(ctx, z->predicate);
    }
    const Zero* z = Find(input);
    ID3D11Resource* const target = m_targets[0];
    if (m_pass->kind == Kind::OutlineMark) {
        Watch(input);
        Watch(target);
        const Zero* before = Find(target);
        if (z && before && before->predicate == kCertain) {
            SetZero(target, z->predicate);
        } else {
            OtherDraw(ctx);
        }
        return true;
    }
    const int predicate = z ? z->predicate : kNone;
    const Zero* second = m_pass->secondInput ? Find(Input(ctx, m_pass->secondInput)) : z;
    if (!z || !second || second->predicate != predicate ||
        !Replaces(ctx, target, HasAlpha(input) ? m_pass->target : DXGI_FORMAT_R11G11B10_FLOAT)) {
        OtherDraw(ctx);
        return true;
    }
    ClearTarget(ctx);
    SetZero(target, predicate);
    return LeaveOut(ctx, predicate);
}

bool Skipper::CountPass(ID3D11DeviceContext* ctx, bool interfaceLayer) {
    ID3D11PixelShader* const shader = interfaceLayer ? m_interfaceCount : m_lensCount;
    ID3D11Resource* const input = Input(ctx, 0);
    ID3D11Resource* const target = m_targets[0];
    D3D11_TEXTURE2D_DESC desc;
    if (!shader || !input || !Replaces(ctx, target, m_pass->target) || (interfaceLayer && !Followable(input, &desc))) {
        OtherDraw(ctx);
        return true;
    }
    if (interfaceLayer && m_interfaceValid && input == m_interfaceIn && target == m_interfaceOut) {
        LogSkip();
        return false;
    }
    const int index = interfaceLayer ? kInterfacePredicate : m_nextPredicate;
    const int predicate = !interfaceLayer && index >= kFramePredicates ? kNone : NewPredicate(ctx, index);
    if (predicate == kNone) {
        OtherDraw(ctx);
        return true;
    }
    if (!interfaceLayer) ++m_nextPredicate;
    for (Zero& z : m_zeros) {
        if (z.resource && z.predicate == predicate) Written(z.resource);  // relied on the predicate's older result
    }
    ClearTarget(ctx);
    const bool followed = SetZero(target, predicate);
    if (interfaceLayer) {
        input->AddRef();
        target->AddRef();
        SafeRelease(m_interfaceIn);
        SafeRelease(m_interfaceOut);
        m_interfaceIn = input;
        m_interfaceOut = target;
        m_interfaceValid = followed;
    }
    ctx->PSSetShader(shader, nullptr, 0);
    OpenCount(ctx, predicate);
    m_counting = true;
    return true;
}

bool Skipper::Before(ID3D11DeviceContext* ctx) {
    if (m_off) return true;
    if (!m_pass || m_targetCount != 1 || EnginePredicates(ctx)) {
        OtherDraw(ctx);
        return true;
    }
    if (m_pass->kind == Kind::LensInput) return CountPass(ctx, false);
    if (m_pass->kind == Kind::Interface) return CountPass(ctx, true);
    return SkipPass(ctx);
}

void Skipper::After(ID3D11DeviceContext* ctx) {
    if (m_predicated) ctx->SetPredication(nullptr, FALSE);
    if (m_counting) {
        CloseCount(ctx);
        ctx->PSSetShader(m_shader, nullptr, 0);
    }
    m_predicated = m_counting = false;
}

}  // namespace empty_pass