#include "foliage_cull.h"
#include "config.h"
#include "shader_override.h"
#include "foliage_cull_dxbc.h"  // made by build_proxy.py from foliage_cull.hlsl

namespace foliage_cull {
namespace {

constexpr UINT kMinWidth = 640u;
constexpr ULONGLONG kStaleMs = 250ull;  // no pyramid this recent: draw everything

template <typename T>
void SafeRelease(T*& p) {
    if (p) {
        p->Release();
        p = nullptr;
    }
}

UINT NextPow2(UINT v) {
    UINT p = 1;
    while (p < v) {
        p <<= 1;
    }
    return p;
}

struct CullParams {
    float used[2];
    float levels;
    float pad;
};

struct BaseParams {
    uint32_t used[2];
    uint32_t pad[2];
};

ID3D11Buffer* MakeConstants(ID3D11Device* device, UINT size) {
    D3D11_BUFFER_DESC d = {};
    d.ByteWidth = size;
    d.Usage = D3D11_USAGE_DEFAULT;
    d.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
    ID3D11Buffer* b = nullptr;
    return SUCCEEDED(device->CreateBuffer(&d, nullptr, &b)) ? b : nullptr;
}

}  // namespace

int VsKind(uint64_t hash) {
    switch (hash) {
    case 0xb5ff76de0506ac02ull:  // wg_spt_leaves #4: bush depth pre-pass
    case 0x1aea3fc80cfafdc9ull:  // #10/#12: grass depth pre-pass
        return 1;
    case 0x34473be448faa2aaull:  // #9: bush shading pass
    case 0x4360e7cd312ebf1full:  // #14/#16: grass shading pass
        return 2;
    default:
        return 0;
    }
}

bool Pass::EnsurePipeline(ID3D11Device* device) {
    if (m_csReduce) {
        return true;
    }
    if (m_failed) {
        return false;
    }
    bool ok = SUCCEEDED(CREATE_PROXY_SHADER(device, CreateGeometryShader, kFoliageGsPrepass, &m_gs[0])) &&
              SUCCEEDED(CREATE_PROXY_SHADER(device, CreateGeometryShader, kFoliageGsShade, &m_gs[1])) &&
              SUCCEEDED(CREATE_PROXY_SHADER(device, CreateComputeShader, kFoliageCsCapture, &m_csCapture)) &&
              SUCCEEDED(CREATE_PROXY_SHADER(device, CreateComputeShader, kFoliageCsBase, &m_csBase));
    D3D11_SAMPLER_DESC sd = {};
    sd.Filter = D3D11_FILTER_MIN_MAG_MIP_POINT;
    sd.AddressU = sd.AddressV = sd.AddressW = D3D11_TEXTURE_ADDRESS_CLAMP;
    sd.MaxLOD = D3D11_FLOAT32_MAX;
    ok = ok && SUCCEEDED(device->CreateSamplerState(&sd, &m_point));
    m_cullParams = ok ? MakeConstants(device, sizeof(CullParams)) : nullptr;
    m_baseParams = ok ? MakeConstants(device, sizeof(BaseParams)) : nullptr;
    ok = ok && m_cullParams && m_baseParams;
    for (int i = 0; ok && i < 2; ++i) {
        D3D11_BUFFER_DESC d = {};
        d.ByteWidth = 64;
        d.Usage = D3D11_USAGE_DEFAULT;
        d.BindFlags = D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_UNORDERED_ACCESS;
        d.MiscFlags = D3D11_RESOURCE_MISC_BUFFER_ALLOW_RAW_VIEWS;
        D3D11_SHADER_RESOURCE_VIEW_DESC sv = {};
        sv.Format = DXGI_FORMAT_R32_TYPELESS;
        sv.ViewDimension = D3D11_SRV_DIMENSION_BUFFEREX;
        sv.BufferEx.NumElements = 16;
        sv.BufferEx.Flags = D3D11_BUFFEREX_SRV_FLAG_RAW;
        D3D11_UNORDERED_ACCESS_VIEW_DESC uv = {};
        uv.Format = DXGI_FORMAT_R32_TYPELESS;
        uv.ViewDimension = D3D11_UAV_DIMENSION_BUFFER;
        uv.Buffer.NumElements = 16;
        uv.Buffer.Flags = D3D11_BUFFER_UAV_FLAG_RAW;
        ok = SUCCEEDED(device->CreateBuffer(&d, nullptr, &m_viewProj[i])) &&
             SUCCEEDED(device->CreateShaderResourceView(m_viewProj[i], &sv, &m_viewProjSrv[i])) &&
             SUCCEEDED(device->CreateUnorderedAccessView(m_viewProj[i], &uv, &m_viewProjUav[i]));
    }
    ok = ok && SUCCEEDED(CREATE_PROXY_SHADER(device, CreateComputeShader, kFoliageCsReduce, &m_csReduce));
    if (!ok) {
        m_failed = true;
        Release();
        ProxyLog(1, "Foliage cull: pipeline creation failed, disabled");
        return false;
    }
    return true;
}

bool Pass::EnsurePyramid(ID3D11Device* device, UINT width, UINT height) {
    const UINT bw = NextPow2((width + 3) / 4);
    const UINT bh = NextPow2((height + 3) / 4);
    if (m_pyramid && bw == m_baseWidth && bh == m_baseHeight) {
        return true;
    }
    ReleasePyramid();
    UINT levels = 1;
    while ((bw > bh ? bw : bh) >> (levels - 1) > 1 && levels < kMaxLevels) {
        ++levels;
    }
    D3D11_TEXTURE2D_DESC td = {};
    td.Width = bw;
    td.Height = bh;
    td.MipLevels = levels;
    td.ArraySize = 1;
    td.Format = DXGI_FORMAT_R32_FLOAT;
    td.SampleDesc.Count = 1;
    td.Usage = D3D11_USAGE_DEFAULT;
    td.BindFlags = D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_UNORDERED_ACCESS;
    if (FAILED(device->CreateTexture2D(&td, nullptr, &m_pyramid)) ||
        FAILED(device->CreateShaderResourceView(m_pyramid, nullptr, &m_pyramidSrv))) {
        ReleasePyramid();
        return false;
    }
    for (UINT l = 0; l < levels; ++l) {
        D3D11_SHADER_RESOURCE_VIEW_DESC sv = {};
        sv.Format = DXGI_FORMAT_R32_FLOAT;
        sv.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
        sv.Texture2D.MostDetailedMip = l;
        sv.Texture2D.MipLevels = 1;
        D3D11_UNORDERED_ACCESS_VIEW_DESC uv = {};
        uv.Format = DXGI_FORMAT_R32_FLOAT;
        uv.ViewDimension = D3D11_UAV_DIMENSION_TEXTURE2D;
        uv.Texture2D.MipSlice = l;
        if (FAILED(device->CreateShaderResourceView(m_pyramid, &sv, &m_levelSrv[l])) ||
            FAILED(device->CreateUnorderedAccessView(m_pyramid, &uv, &m_levelUav[l]))) {
            ReleasePyramid();
            return false;
        }
    }
    m_levels = levels;
    m_baseWidth = bw;
    m_baseHeight = bh;
    ProxyLog(1, "Foliage cull: pyramid %ux%u, %u levels", bw, bh, levels);
    return true;
}

void Pass::NoteGBuffer(UINT count, ID3D11RenderTargetView* const* views, ID3D11DepthStencilView* dsv) {
    ID3D11RenderTargetView* view = (count >= 4 && views) ? views[0] : nullptr;
    if (!view) {
        return;
    }
    if (view == m_lastGBufferView) {
        m_gbufferDsv = dsv;
        return;
    }
    // Same filter as the sniper focus: a full-screen BGRA8 target that can be read.
    D3D11_RENDER_TARGET_VIEW_DESC rd = {};
    view->GetDesc(&rd);
    if (rd.ViewDimension != D3D11_RTV_DIMENSION_TEXTURE2D || rd.Texture2D.MipSlice != 0) {
        return;
    }
    ID3D11Resource* res = nullptr;
    view->GetResource(&res);
    ID3D11Texture2D* tex = nullptr;
    if (!res || FAILED(res->QueryInterface(__uuidof(ID3D11Texture2D), reinterpret_cast<void**>(&tex)))) {
        SafeRelease(res);
        return;
    }
    SafeRelease(res);
    D3D11_TEXTURE2D_DESC desc;
    tex->GetDesc(&desc);
    const bool bgra = desc.Format == DXGI_FORMAT_B8G8R8A8_UNORM || desc.Format == DXGI_FORMAT_B8G8R8A8_TYPELESS;
    constexpr UINT kBind = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
    if (!bgra || (desc.BindFlags & kBind) != kBind || desc.SampleDesc.Count != 1 || desc.Width < kMinWidth) {
        tex->Release();
        return;
    }
    m_lastGBufferView = view;
    m_gbufferDsv = dsv;
    if (tex == m_gbuffer) {
        tex->Release();
        return;
    }
    SafeRelease(m_flagSrv);
    SafeRelease(m_gbuffer);
    m_gbuffer = tex;  // keeps the reference; its view is made at the next pyramid
}

void Pass::CaptureViewProj(ID3D11DeviceContext* ctx, ID3D11Buffer* perView) {
    ID3D11ComputeShader* savedCs = nullptr;
    ID3D11Buffer* savedCb = nullptr;
    ID3D11UnorderedAccessView* savedUav = nullptr;
    ctx->CSGetShader(&savedCs, nullptr, nullptr);
    ctx->CSGetConstantBuffers(0, 1, &savedCb);
    ctx->CSGetUnorderedAccessViews(0, 1, &savedUav);
    const UINT keep = static_cast<UINT>(-1);
    ID3D11UnorderedAccessView* pending = m_viewProjUav[1 - m_pyramidViewProj];
    ctx->CSSetShader(m_csCapture, nullptr, 0);
    ctx->CSSetConstantBuffers(0, 1, &perView);
    ctx->CSSetUnorderedAccessViews(0, 1, &pending, &keep);
    ctx->Dispatch(1, 1, 1);
    ctx->CSSetShader(savedCs, nullptr, 0);
    ctx->CSSetConstantBuffers(0, 1, &savedCb);
    ctx->CSSetUnorderedAccessViews(0, 1, &savedUav, &keep);
    SafeRelease(savedCs);
    SafeRelease(savedCb);
    SafeRelease(savedUav);
}

bool Pass::BeforeDraw(ID3D11Device* device, ID3D11DeviceContext* ctx, int kind, ID3D11DepthStencilView* dsv) {
    if (m_bound || kind < 1 || kind > 2 || !dsv || dsv != m_gbufferDsv || !EnsurePipeline(device)) {
        return false;
    }
    ID3D11Buffer* perView = nullptr;
    ctx->VSGetConstantBuffers(kind == 1 ? 1 : 2, 1, &perView);
    if (!perView) {
        return false;
    }
    if (!m_capturedThisFrame) {
        CaptureViewProj(ctx, perView);
        m_capturedThisFrame = true;
    }
    if (!m_pyramidValid || GetTickCount64() - m_pyramidMs > kStaleMs) {
        perView->Release();
        return false;
    }
    ctx->GSGetShader(&m_savedGs, nullptr, nullptr);
    if (m_savedGs) {  // the game uses a GS here: leave the draw alone
        SafeRelease(m_savedGs);
        perView->Release();
        return false;
    }
    ctx->GSGetConstantBuffers(0, 2, m_savedCb);
    ctx->GSGetShaderResources(0, 2, m_savedSrv);
    ID3D11Buffer* cbs[2] = {m_cullParams, perView};
    ID3D11ShaderResourceView* srvs[2] = {m_pyramidSrv, m_viewProjSrv[m_pyramidViewProj]};
    ctx->GSSetShader(m_gs[kind - 1], nullptr, 0);
    ctx->GSSetConstantBuffers(0, 2, cbs);
    ctx->GSSetShaderResources(0, 2, srvs);
    perView->Release();
    m_bound = true;
    if (!m_loggedActive) {
        m_loggedActive = true;
        ProxyLog(1, "Foliage cull: first culled leaf draw (kind %d)", kind);
    }
    return true;
}

void Pass::AfterDraw(ID3D11DeviceContext* ctx) {
    if (!m_bound) {
        return;
    }
    m_bound = false;
    ctx->GSSetShader(nullptr, nullptr, 0);
    ctx->GSSetConstantBuffers(0, 2, m_savedCb);
    ctx->GSSetShaderResources(0, 2, m_savedSrv);
    for (int i = 0; i < 2; ++i) {
        SafeRelease(m_savedCb[i]);
        SafeRelease(m_savedSrv[i]);
    }
}

void Pass::AfterEnginePyramid(ID3D11Device* device, ID3D11DeviceContext* ctx) {
    if (!m_capturedThisFrame) {
        // No leaf draw since the last build. The game's second depth pyramid of a frame must keep the first one's
        // result; one more without leaves is a new frame, and the result is out of date.
        if (m_buildSkipped) {
            m_pyramidValid = false;
        }
        m_buildSkipped = true;
        return;
    }
    m_buildSkipped = false;
    m_capturedThisFrame = false;
    m_pyramidValid = false;
    if (!EnsurePipeline(device)) {
        return;
    }
    ID3D11RenderTargetView* rtv = nullptr;
    ctx->OMGetRenderTargets(1, &rtv, nullptr);
    if (!rtv) {
        return;
    }
    D3D11_RENDER_TARGET_VIEW_DESC rd;
    rtv->GetDesc(&rd);
    const UINT drawMip = rd.ViewDimension == D3D11_RTV_DIMENSION_TEXTURE2D ? rd.Texture2D.MipSlice : 0;
    ID3D11Resource* res = nullptr;
    rtv->GetResource(&res);
    rtv->Release();
    ID3D11Texture2D* tex = nullptr;
    if (!res || FAILED(res->QueryInterface(__uuidof(ID3D11Texture2D), reinterpret_cast<void**>(&tex)))) {
        SafeRelease(res);
        return;
    }
    SafeRelease(res);
    D3D11_TEXTURE2D_DESC desc;
    tex->GetDesc(&desc);
    const bool r32 = desc.Format == DXGI_FORMAT_R32_FLOAT || desc.Format == DXGI_FORMAT_R32_TYPELESS;
    if (!r32 || drawMip < 1 || desc.Width < kMinWidth || desc.SampleDesc.Count != 1) {
        tex->Release();
        return;
    }
    if (tex != m_engineDepthTex) {
        SafeRelease(m_engineDepthSrv);
        D3D11_SHADER_RESOURCE_VIEW_DESC sv = {};
        sv.Format = DXGI_FORMAT_R32_FLOAT;
        sv.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
        sv.Texture2D.MostDetailedMip = 0;
        sv.Texture2D.MipLevels = 1;
        if (FAILED(device->CreateShaderResourceView(tex, &sv, &m_engineDepthSrv))) {
            m_engineDepthTex = nullptr;
            tex->Release();
            return;
        }
        m_engineDepthTex = tex;  // identity only: the view holds the texture
    }
    tex->Release();
    if (m_gbuffer && !m_flagSrv) {
        D3D11_TEXTURE2D_DESC gd;
        m_gbuffer->GetDesc(&gd);
        D3D11_SHADER_RESOURCE_VIEW_DESC sv = {};
        sv.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
        sv.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
        sv.Texture2D.MipLevels = 1;
        if (gd.Width != desc.Width || gd.Height != desc.Height ||
            FAILED(device->CreateShaderResourceView(m_gbuffer, &sv, &m_flagSrv))) {
            // Not the screen's G-buffer: no tank exclusion and no culling until the next one.
            SafeRelease(m_gbuffer);
            m_lastGBufferView = nullptr;
            m_gbufferDsv = nullptr;
        }
    }
    if (!EnsurePyramid(device, desc.Width, desc.Height)) {
        return;
    }
    // Dynamic resolution renders into the top-left part: this mip draw's viewport against the mip's size.
    UINT viewports = 1;
    D3D11_VIEWPORT vp = {};
    ctx->RSGetViewports(&viewports, &vp);
    const UINT mipW = (desc.Width >> drawMip) ? (desc.Width >> drawMip) : 1;
    const UINT mipH = (desc.Height >> drawMip) ? (desc.Height >> drawMip) : 1;
    UINT usedW = viewports ? static_cast<UINT>(vp.Width * desc.Width / mipW + 0.5f) : desc.Width;
    UINT usedH = viewports ? static_cast<UINT>(vp.Height * desc.Height / mipH + 0.5f) : desc.Height;
    usedW = usedW && usedW <= desc.Width ? usedW : desc.Width;
    usedH = usedH && usedH <= desc.Height ? usedH : desc.Height;

    const BaseParams bp = {{usedW, usedH}, {0u, 0u}};
    ctx->UpdateSubresource(m_baseParams, 0, nullptr, &bp, 0, 0);

    ID3D11ComputeShader* savedCs = nullptr;
    ID3D11ShaderResourceView* savedSrv[2] = {};
    ID3D11UnorderedAccessView* savedUav[4] = {};
    ID3D11Buffer* savedCb = nullptr;
    ID3D11SamplerState* savedSampler = nullptr;
    ctx->CSGetShader(&savedCs, nullptr, nullptr);
    ctx->CSGetShaderResources(0, 2, savedSrv);
    ctx->CSGetUnorderedAccessViews(0, 4, savedUav);
    ctx->CSGetConstantBuffers(0, 1, &savedCb);
    ctx->CSGetSamplers(0, 1, &savedSampler);
    const UINT keep[4] = {static_cast<UINT>(-1), static_cast<UINT>(-1), static_cast<UINT>(-1), static_cast<UINT>(-1)};
    ID3D11ShaderResourceView* nullSrv[2] = {};
    // Levels 0-3 from the screen, then 4 more per dispatch from the last level written.
    auto outputs = [&](UINT first, ID3D11UnorderedAccessView** uav) {
        for (UINT i = 0; i < 4; ++i) {
            uav[i] = first + i < m_levels ? m_levelUav[first + i] : nullptr;
        }
    };
    ID3D11UnorderedAccessView* uav[4];
    outputs(0, uav);
    ctx->CSSetShader(m_csBase, nullptr, 0);
    ctx->CSSetConstantBuffers(0, 1, &m_baseParams);
    ctx->CSSetSamplers(0, 1, &m_point);
    ctx->CSSetUnorderedAccessViews(0, 4, uav, keep);
    ID3D11ShaderResourceView* inputs[2] = {m_engineDepthSrv, m_flagSrv};
    ctx->CSSetShaderResources(0, 2, inputs);
    ctx->Dispatch((m_baseWidth + 7) / 8, (m_baseHeight + 7) / 8, 1);
    ctx->CSSetShaderResources(0, 2, nullSrv);
    ctx->CSSetShader(m_csReduce, nullptr, 0);
    for (UINT last = 3; last + 1 < m_levels; last += 4) {
        outputs(last + 1, uav);
        ctx->CSSetUnorderedAccessViews(0, 4, uav, keep);  // first: frees level `last` for reading
        ctx->CSSetShaderResources(0, 1, &m_levelSrv[last]);
        const UINT w = (m_baseWidth >> (last + 1)) ? (m_baseWidth >> (last + 1)) : 1;
        const UINT h = (m_baseHeight >> (last + 1)) ? (m_baseHeight >> (last + 1)) : 1;
        ctx->Dispatch((w + 7) / 8, (h + 7) / 8, 1);
        ctx->CSSetShaderResources(0, 1, nullSrv);
    }

    ctx->CSSetShader(savedCs, nullptr, 0);
    ctx->CSSetShaderResources(0, 2, savedSrv);
    ctx->CSSetUnorderedAccessViews(0, 4, savedUav, keep);
    ctx->CSSetConstantBuffers(0, 1, &savedCb);
    ctx->CSSetSamplers(0, 1, &savedSampler);
    SafeRelease(savedSampler);
    SafeRelease(savedCs);
    SafeRelease(savedSrv[0]);
    SafeRelease(savedSrv[1]);
    for (auto*& u : savedUav) {
        SafeRelease(u);
    }
    SafeRelease(savedCb);

    const CullParams cp = {{static_cast<float>(usedW), static_cast<float>(usedH)}, static_cast<float>(m_levels), 0.0f};
    ctx->UpdateSubresource(m_cullParams, 0, nullptr, &cp, 0, 0);
    if (m_flagSrv) {  // this frame's view made this pyramid, tanks excluded
        m_pyramidViewProj = 1 - m_pyramidViewProj;
        m_pyramidValid = true;
        m_pyramidMs = GetTickCount64();
    }
}

void Pass::ReleaseBorrowedTargets() {
    SafeRelease(m_flagSrv);
    SafeRelease(m_gbuffer);
    m_lastGBufferView = nullptr;
    m_gbufferDsv = nullptr;
    SafeRelease(m_engineDepthSrv);
    m_engineDepthTex = nullptr;
    m_pyramidValid = false;
}

void Pass::ReleasePyramid() {
    for (UINT l = 0; l < kMaxLevels; ++l) {
        SafeRelease(m_levelSrv[l]);
        SafeRelease(m_levelUav[l]);
    }
    SafeRelease(m_pyramidSrv);
    SafeRelease(m_pyramid);
    m_levels = 0;
    m_baseWidth = 0;
    m_baseHeight = 0;
    m_pyramidValid = false;
}

void Pass::Release() {
    ReleaseBorrowedTargets();
    ReleasePyramid();
    for (int i = 0; i < 2; ++i) {
        SafeRelease(m_gs[i]);
        SafeRelease(m_viewProj[i]);
        SafeRelease(m_viewProjUav[i]);
        SafeRelease(m_viewProjSrv[i]);
        SafeRelease(m_savedCb[i]);
        SafeRelease(m_savedSrv[i]);
    }
    SafeRelease(m_savedGs);
    SafeRelease(m_csCapture);
    SafeRelease(m_csBase);
    SafeRelease(m_csReduce);
    SafeRelease(m_point);
    SafeRelease(m_cullParams);
    SafeRelease(m_baseParams);
    m_bound = false;
}

}  // namespace foliage_cull
