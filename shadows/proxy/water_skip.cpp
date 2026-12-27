#include "water_skip.h"

#include "config.h"
#include "pass_checks.h"
#include "shader_override.h"
#include "water_box_dxbc.h"

namespace water_skip {

using pass_checks::EnginePredicates;
using pass_checks::ResourceOf;

namespace {

constexpr uint64_t kStencilVs = 0x24df20defb7ecbd2ull;  // water/make_stencil #0
constexpr uint64_t kPieceVs = 0x4ba40999500ce8d8ull;    // water/half_screen #0; the flat surface uses it as well
constexpr uint64_t kWavesVs[] = {  // the surface near the camera: water/colored_clipmap, water/water_clipmap_instanced #0 to #7
    0x7df37c9fcb014db8ull,
    0x82591a1e73936f5bull, 0x1b33c60fc41d8f9full, 0xaf8f128404882674ull, 0x646d835e0f08b12aull,
    0x2caa7b0e1d773c5eull, 0xe7d9c1d2b186652eull, 0xffec2708acbd1f89ull, 0x7349cb1302db1f23ull,
};

constexpr uint64_t kStencilPs = 0xdcc00da7fb34493full;  // water/make_stencil #1
constexpr uint64_t kPreparePs[] = {
    0xe48b3551cc0e0828ull,  // water/copy_back_buffer #1
    0x8c4fb3fbe1ef8dd9ull,  // water/water_probe #1 and #2, reflections of probes
    0xd2debbdb40e00ec5ull,
    0x193b836ec32053cfull,  // water/water_probe #4, screen-space reflections
};
constexpr uint64_t kHalfPs = 0xbe885fca2f32b7cbull;  // system/stretch_rect #1, used for many things

// Mip 0 of a half-size copy of the scene: the base of the water's reflections.
bool HalfOf(ID3D11RenderTargetView* target, ID3D11Resource* scene) {
    D3D11_RENDER_TARGET_VIEW_DESC view;
    target->GetDesc(&view);
    ID3D11Resource* const resource = ResourceOf(target);
    D3D11_RESOURCE_DIMENSION kind[2];
    resource->GetType(&kind[0]);
    scene->GetType(&kind[1]);
    if (kind[0] != D3D11_RESOURCE_DIMENSION_TEXTURE2D || kind[1] != kind[0] ||
        view.ViewDimension != D3D11_RTV_DIMENSION_TEXTURE2D || view.Texture2D.MipSlice != 0) {
        return false;
    }
    D3D11_TEXTURE2D_DESC half, full;
    static_cast<ID3D11Texture2D*>(resource)->GetDesc(&half);
    static_cast<ID3D11Texture2D*>(scene)->GetDesc(&full);
    return half.Format == full.Format && half.Width == full.Width / 2 && half.Height == full.Height / 2;
}

}  // namespace

void Pass::RegisterVertexShader(uint64_t hash, ID3D11VertexShader* shader) {
    bool known = hash == kStencilVs || hash == kPieceVs;
    for (uint64_t h : kWavesVs) known = known || h == hash;
    if (!known) return;
    AcquireSRWLockExclusive(&m_lock);
    const LONG n = m_vsCount;
    if (n < kMaxShaders) {
        shader->AddRef();
        m_vs[n] = shader;
        m_vsHash[n] = hash;
        InterlockedExchange(&m_vsCount, n + 1);
    }
    ReleaseSRWLockExclusive(&m_lock);
}

void Pass::RegisterPixelShader(uint64_t hash, ID3D11PixelShader* shader) {
    Role role = hash == kStencilPs ? Role::Stencil : hash == kHalfPs ? Role::Half : Role::None;
    for (uint64_t h : kPreparePs) {
        if (h == hash) role = Role::Prepare;
    }
    if (role == Role::None) return;
    AcquireSRWLockExclusive(&m_lock);
    const LONG n = m_psCount;
    if (n < kMaxShaders) {
        shader->AddRef();
        m_ps[n] = shader;
        m_roles[n] = role;
        InterlockedExchange(&m_psCount, n + 1);
    }
    ReleaseSRWLockExclusive(&m_lock);
}

void Pass::BindShader(ID3D11PixelShader* shader) {
    m_role = Role::None;
    const LONG n = m_psCount;
    for (LONG i = 0; i < n; ++i) {
        if (m_ps[i] == shader) m_role = m_roles[i];
    }
}

uint64_t Pass::WaterShader(ID3D11DeviceContext* ctx) const {
    ID3D11VertexShader* bound = nullptr;
    ctx->VSGetShader(&bound, nullptr, nullptr);
    pass_checks::SafeRelease(bound);  // compared only
    const LONG n = m_vsCount;
    for (LONG i = 0; i < n; ++i) {
        if (m_vs[i] == bound) return m_vsHash[i];
    }
    return 0;
}

bool Pass::DrawsWater(ID3D11DeviceContext* ctx) const {
    const uint64_t hash = WaterShader(ctx);
    return hash && hash != kStencilVs;
}

bool Pass::EnsurePipeline(ID3D11DeviceContext* ctx) {
    if (m_predicate) return true;
    ID3D11Device* device = nullptr;
    ctx->GetDevice(&device);
    D3D11_RASTERIZER_DESC raster = {};
    raster.FillMode = D3D11_FILL_SOLID;
    raster.CullMode = D3D11_CULL_NONE;
    raster.DepthClipEnable = FALSE;  // nothing of a box may be cut away
    D3D11_DEPTH_STENCIL_DESC depth = {};
    depth.DepthEnable = TRUE;
    depth.DepthWriteMask = D3D11_DEPTH_WRITE_MASK_ZERO;
    depth.DepthFunc = D3D11_COMPARISON_GREATER_EQUAL;  // the game's depth runs from 1 (near) to 0
    const D3D11_QUERY_DESC query = {D3D11_QUERY_OCCLUSION_PREDICATE, 0};
    const bool ok = shader_override::CardVendor(device) == shader_override::kNvidia &&
                    SUCCEEDED(CREATE_PROXY_SHADER(device, CreateVertexShader, kWaterBoxVs, &m_boxVs)) &&
                    SUCCEEDED(CREATE_PROXY_SHADER(device, CreateGeometryShader, kWaterBoxGs, &m_boxGs)) &&
                    SUCCEEDED(device->CreateRasterizerState(&raster, &m_raster)) &&
                    SUCCEEDED(device->CreateDepthStencilState(&depth, &m_depth)) &&
                    SUCCEEDED(device->CreatePredicate(&query, &m_predicate));
    device->Release();
    if (!ok) m_off = true;
    return ok;
}

bool Pass::BeginCount(ID3D11DeviceContext* ctx) {
    if (m_role != Role::Stencil || m_off || WaterShader(ctx) != kStencilVs || EnginePredicates(ctx) || !EnsurePipeline(ctx)) {
        return false;
    }
    if (m_state == State::Ready || m_state == State::Drawn) {  // more water after its preparation: this class does not know this kind of frame
        ProxyLog(1, "Hidden water: off, the game draws water in an unknown order");
        m_off = true;
        m_state = State::Idle;
        return false;
    }
    ID3D11RenderTargetView* target = nullptr;
    ctx->OMGetRenderTargets(1, &target, nullptr);
    if (!target) return false;
    if (m_state == State::Idle) {
        ctx->Begin(m_predicate);
        m_state = State::Counting;
    }
    if (m_scene) m_scene->Release();
    m_scene = ResourceOf(target);
    m_scene->AddRef();
    target->Release();

    ctx->VSGetShader(&m_savedVs, nullptr, nullptr);
    ctx->GSGetShader(&m_savedGs, nullptr, nullptr);
    ctx->PSGetShader(&m_savedPs, nullptr, nullptr);
    ctx->GSGetConstantBuffers(0, 1, &m_savedCb);
    ctx->RSGetState(&m_savedRaster);
    ctx->OMGetDepthStencilState(&m_savedDepth, &m_savedStencilRef);
    ID3D11Buffer* view = nullptr;
    ctx->VSGetConstantBuffers(0, 1, &view);
    ctx->GSSetConstantBuffers(0, 1, &view);
    SafeRelease(view);
    ctx->VSSetShader(m_boxVs, nullptr, 0);
    ctx->GSSetShader(m_boxGs, nullptr, 0);
    ctx->PSSetShader(nullptr, nullptr, 0);
    ctx->RSSetState(m_raster);
    ctx->OMSetDepthStencilState(m_depth, 0);
    return true;
}

void Pass::EndCount(ID3D11DeviceContext* ctx) {
    ctx->VSSetShader(m_savedVs, nullptr, 0);
    ctx->GSSetShader(m_savedGs, nullptr, 0);
    ctx->PSSetShader(m_savedPs, nullptr, 0);
    ctx->GSSetConstantBuffers(0, 1, &m_savedCb);
    ctx->RSSetState(m_savedRaster);
    ctx->OMSetDepthStencilState(m_savedDepth, m_savedStencilRef);
    SafeRelease(m_savedVs);
    SafeRelease(m_savedGs);
    SafeRelease(m_savedPs);
    SafeRelease(m_savedCb);
    SafeRelease(m_savedRaster);
    SafeRelease(m_savedDepth);
}

void Pass::Before(ID3D11DeviceContext* ctx) {
    if (m_state == State::Idle || m_state == State::Drawn || m_role == Role::Stencil) return;
    ID3D11RenderTargetView* target = nullptr;
    ctx->OMGetRenderTargets(1, &target, nullptr);
    if (!target) return;
    const bool scene = ResourceOf(target) == m_scene;
    const bool prepares = !scene && (m_role == Role::Prepare || (m_role == Role::Half && HalfOf(target, m_scene)) ||
                                     (m_role == Role::None && WaterShader(ctx) == kPieceVs));
    target->Release();
    if (scene && m_state == State::Ready) m_state = State::Drawn;  // the water itself: its preparation is over
    if (!prepares || EnginePredicates(ctx)) return;
    if (m_state == State::Counting) {
        ctx->End(m_predicate);
        m_state = State::Ready;
        if (!m_logged) {
            m_logged = true;
            ProxyLog(2, "Hidden water: first frame checked");
        }
    }
    ctx->SetPredication(m_predicate, FALSE);  // the GPU skips the draw if no sample was drawn
    m_predicated = true;
}

void Pass::After(ID3D11DeviceContext* ctx) {
    if (m_predicated) ctx->SetPredication(nullptr, FALSE);
    m_predicated = false;
}

void Pass::EndFrame(ID3D11DeviceContext* ctx) {
    if (m_state == State::Counting) ctx->End(m_predicate);
    m_state = State::Idle;
    if (m_scene) m_scene->Release();
    m_scene = nullptr;
    m_role = Role::None;
}

void Pass::Release() {
    for (LONG i = 0; i < m_psCount; ++i) m_ps[i]->Release();
    for (LONG i = 0; i < m_vsCount; ++i) m_vs[i]->Release();
    m_psCount = m_vsCount = 0;
    SafeRelease(m_boxVs);
    SafeRelease(m_boxGs);
    SafeRelease(m_raster);
    SafeRelease(m_depth);
    SafeRelease(m_predicate);
    if (m_scene) m_scene->Release();
    m_scene = nullptr;
    m_state = State::Idle;
    m_off = true;
}

}  // namespace water_skip
