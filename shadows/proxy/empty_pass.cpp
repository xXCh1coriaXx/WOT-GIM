#include "empty_pass.h"

#include "config.h"
#include "empty_pass_dxbc.h"
#include "pass_checks.h"
#include "shader_override.h"

namespace empty_pass {

using namespace pass_checks;

enum class Kind { Spread, Smooth, LensInput, Interface, OutlineMark, Overlay, Layer, Shapes };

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
    // taa #5, outline smoothing. Its history is clamped to this frame, so a pixel is zero if it and its neighbours were.
    {0x3b24bef5048689deull, Kind::Smooth, 0, DXGI_FORMAT_UNKNOWN},
    // Redrawn with a shader that discards zero pixels, so a predicate can tell whether anything is left.
    {0xc9a3cf50008e04cfull, Kind::LensInput, 0, DXGI_FORMAT_R11G11B10_FLOAT},  // lens_flare #12, bright parts
    {0x1d1a61fea5675f7dull, Kind::Interface, 0, DXGI_FORMAT_R8G8B8A8_UNORM},  // convert_to_straight_alpha #1
    // Always drawn, for its stencil. Its colour stays zero if the mask is.
    {0x47783ffc4c75d6b7ull, Kind::OutlineMark, 0, DXGI_FORMAT_UNKNOWN},  // edgeDetect/transfer #11
    // Blended by the input's alpha: zero changes nothing.
    {0x8205841150ff8fc0ull, Kind::Overlay, 0, DXGI_FORMAT_UNKNOWN},  // speedtree/semitransparent #1
    {0xb5308a060ce08689ull, Kind::Overlay, 0, DXGI_FORMAT_UNKNOWN},  // edgeDetect/transfer #21
    {0xe4594b50d39de5eaull, Kind::Overlay, 0, DXGI_FORMAT_UNKNOWN},  // gameface/blend_mode #4
    // The interface's drawing library, from the EXE.
    {0x0b76f7756638539aull, Kind::Layer, 0, DXGI_FORMAT_UNKNOWN},   // an Overlay; most draw a small picture
    {0x610a94e012178dbcull, Kind::Shapes, 0, DXGI_FORMAT_UNKNOWN},  // blended by its corners' alpha
};

constexpr uint64_t kShapesVs = 0xc5c99b363d564296ull;

// A texture without alpha reads as alpha 1, so there zero is black rather than nothing.
bool HasAlpha(ID3D11Resource* followed) {
    D3D11_TEXTURE2D_DESC desc;
    static_cast<ID3D11Texture2D*>(followed)->GetDesc(&desc);
    return desc.Format == DXGI_FORMAT_R16G16B16A16_FLOAT || desc.Format == DXGI_FORMAT_R8G8B8A8_UNORM ||
           desc.Format == DXGI_FORMAT_B8G8R8A8_UNORM;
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
        CREATE_PROXY_SHADER(device, CreatePixelShader, kEmptyPassLens, &m_lensCount);
    }
    if (pass->kind == Kind::Interface && !m_interfaceCount) {
        CREATE_PROXY_SHADER(device, CreatePixelShader, kEmptyPassInterface, &m_interfaceCount);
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

void Skipper::RegisterVertexShader(ID3D11Device* device, uint64_t hash, ID3D11VertexShader* shader) {
    if (hash != kShapesVs || shader_override::CardVendor(device) != shader_override::kNvidia) return;
    AcquireSRWLockExclusive(&m_lock);
    if (!m_shapesVs && SUCCEEDED(CREATE_PROXY_SHADER(device, CreateGeometryShader, kClearShapesGs, &m_shapesGs))) {
        shader->AddRef();
        InterlockedExchangePointer(reinterpret_cast<void* volatile*>(&m_shapesVs), shader);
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

void Skipper::DrawLeftOut(ID3D11DeviceContext* ctx) {
    CloseCount(ctx);
    for (UINT i = 0; i < m_targetCount; ++i) Written(m_targets[i]);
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
    SafeRelease(m_shapesVs);
    SafeRelease(m_shapesGs);
    SafeRelease(m_lensCount);
    SafeRelease(m_interfaceCount);
    SafeRelease(m_interfaceIn);
    SafeRelease(m_interfaceOut);
    m_shaderCount = 0;
    m_tiles.Release();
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
    if (m_pass->kind == Kind::Overlay || m_pass->kind == Kind::Layer) {
        OtherDraw(ctx);
        if (m_pass->kind == Kind::Overlay) Watch(input);
        const Zero* z = Find(input);
        if (!z || !HasAlpha(input) || !BlendAllows(ctx, true) || !DepthAllows(ctx, true)) return true;
        return LeaveOut(ctx, z->predicate);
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
    if (!LeaveOut(ctx, predicate)) return false;
    if (m_pass->kind == Kind::Smooth) m_tiles.Begin(ctx);
    return true;
}

// Transparent corners leave the target as it is, but the card would still blend every pixel between them.
void Skipper::DropClearShapes(ID3D11DeviceContext* ctx) {
    if (!m_shapesVs) return;
    ID3D11VertexShader* vs = nullptr;
    ID3D11GeometryShader* gs = nullptr;
    ctx->VSGetShader(&vs, nullptr, nullptr);
    ctx->GSGetShader(&gs, nullptr, nullptr);
    m_dropping = vs == m_shapesVs && !gs && BlendAllows(ctx, true) && DepthAllows(ctx, true);
    SafeRelease(vs);
    SafeRelease(gs);
    if (!m_dropping) return;
    LogSkip();
    ctx->GSSetShader(m_shapesGs, nullptr, 0);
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
    if (m_pass->kind == Kind::Shapes) {
        OtherDraw(ctx);
        DropClearShapes(ctx);
        return true;
    }
    return SkipPass(ctx);
}

void Skipper::After(ID3D11DeviceContext* ctx) {
    if (m_predicated) ctx->SetPredication(nullptr, FALSE);
    if (m_counting) {
        CloseCount(ctx);
        ctx->PSSetShader(m_shader, nullptr, 0);
    }
    if (m_dropping) ctx->GSSetShader(nullptr, nullptr, 0);
    m_tiles.End(ctx);
    m_predicated = m_counting = m_dropping = false;
}

}  // namespace empty_pass