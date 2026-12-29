#include "unread_copy.h"

#include "config.h"
#include "fast_taa_dxbc.h"
#include "pass_checks.h"
#include "shader_override.h"

namespace unread_copy {

using namespace pass_checks;

namespace {

constexpr uint64_t kSetAlphaPs = 0x0de77faedde6014bull;  // gameface/set_alpha #1: t0 with alpha 1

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

void Pass::RegisterShader(ID3D11Device* device, uint64_t hash, ID3D11PixelShader* shader) {
    if (hash != kSetAlphaPs || shader_override::CardVendor(device) != shader_override::kNvidia) return;
    shader->AddRef();
    if (InterlockedCompareExchangePointer(reinterpret_cast<void* volatile*>(&m_shader), shader, nullptr)) shader->Release();
}

bool Pass::SkipSlow(ID3D11DeviceContext* ctx) {
    if (!m_bound && !m_target) return false;
    ID3D11RenderTargetView* target = OnlyTarget(ctx);
    ID3D11Resource* const written = ResourceOf(target);
    if (!m_bound) {  // a layer drawn into a copy that is not there
        SafeRelease(target);
        return written && written == m_copy && DepthAllows(ctx, true);
    }
    ReleaseFrame();
    m_copy = written;
    if (m_keep > 0) --m_keep;
    ID3D11Resource* const screen = Input(ctx, 0);
    D3D11_TEXTURE2D_DESC from, to;
    if (m_off || m_keep || !written || !screen || !Replaces(ctx, written, DXGI_FORMAT_UNKNOWN, true) || !Followable(screen, &from) ||
        !Followable(written, &to, true) || from.Width != to.Width || from.Height != to.Height) {
        SafeRelease(target);
        return false;
    }
    UINT viewports = 1;
    ctx->RSGetViewports(&viewports, &m_viewport);
    ctx->PSGetShaderResources(0, 1, &m_screen);
    ctx->PSGetSamplers(0, 1, &m_sampler);
    m_target = target;
    return true;
}

bool Pass::IsCopy(ID3D11View* view) const { return view && ResourceOf(view) == m_copy; }

void Pass::Read(ID3D11DeviceContext* ctx) {
    m_keep = kKeepFrames;
    if (!m_target) return;
    DrawLate(ctx);
    ReleaseFrame();
    ProxyLog(2, "Interface: the copy of the screen is read, so it is drawn again");
}

void Pass::DrawLate(ID3D11DeviceContext* ctx) {
    if (!m_triangle) {
        ID3D11Device* device = nullptr;
        ctx->GetDevice(&device);
        const HRESULT hr = CREATE_PROXY_SHADER(device, CreateVertexShader, kFastTaaTriangle, &m_triangle);
        device->Release();
        if (FAILED(hr)) return;
    }
    UINT viewports = D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE, mask = 0, stencilRef = 0;
    D3D11_VIEWPORT viewport[D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE];
    D3D11_PRIMITIVE_TOPOLOGY topology;
    ID3D11VertexShader* vs = nullptr;
    ID3D11HullShader* hs = nullptr;
    ID3D11DomainShader* ds = nullptr;
    ID3D11GeometryShader* gs = nullptr;
    ID3D11PixelShader* ps = nullptr;
    ID3D11SamplerState* sampler = nullptr;
    ID3D11ShaderResourceView* srv = nullptr;
    ID3D11RenderTargetView* rtv[D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT] = {};
    ID3D11DepthStencilView* dsv = nullptr;
    ID3D11BlendState* blend = nullptr;
    FLOAT factor[4];
    ID3D11DepthStencilState* depth = nullptr;
    ID3D11RasterizerState* raster = nullptr;
    ctx->RSGetViewports(&viewports, viewport);
    ctx->IAGetPrimitiveTopology(&topology);
    ctx->VSGetShader(&vs, nullptr, nullptr);
    ctx->HSGetShader(&hs, nullptr, nullptr);
    ctx->DSGetShader(&ds, nullptr, nullptr);
    ctx->GSGetShader(&gs, nullptr, nullptr);
    ctx->PSGetShader(&ps, nullptr, nullptr);
    ctx->PSGetSamplers(0, 1, &sampler);
    ctx->PSGetShaderResources(0, 1, &srv);
    ctx->OMGetRenderTargets(D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT, rtv, &dsv);
    ctx->OMGetBlendState(&blend, factor, &mask);
    ctx->OMGetDepthStencilState(&depth, &stencilRef);
    ctx->RSGetState(&raster);

    ID3D11ShaderResourceView* const none = nullptr;
    ctx->OMSetRenderTargets(1, &m_target, nullptr);  // the screen may be bound as the target: it is read now
    ctx->RSSetViewports(1, &m_viewport);
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    ctx->VSSetShader(m_triangle, nullptr, 0);
    ctx->HSSetShader(nullptr, nullptr, 0);
    ctx->DSSetShader(nullptr, nullptr, 0);
    ctx->GSSetShader(nullptr, nullptr, 0);
    ctx->PSSetShader(m_shader, nullptr, 0);
    ctx->PSSetSamplers(0, 1, &m_sampler);
    ctx->PSSetShaderResources(0, 1, &m_screen);
    ctx->OMSetBlendState(nullptr, nullptr, 0xffffffffu);
    ctx->OMSetDepthStencilState(nullptr, 0);
    ctx->RSSetState(nullptr);
    ctx->Draw(3, 0);

    ctx->PSSetShaderResources(0, 1, &none);
    ctx->OMSetRenderTargets(D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT, rtv, dsv);
    ctx->RSSetViewports(viewports, viewport);
    ctx->IASetPrimitiveTopology(topology);
    ctx->VSSetShader(vs, nullptr, 0);
    ctx->HSSetShader(hs, nullptr, 0);
    ctx->DSSetShader(ds, nullptr, 0);
    ctx->GSSetShader(gs, nullptr, 0);
    ctx->PSSetShader(ps, nullptr, 0);
    ctx->PSSetSamplers(0, 1, &sampler);
    ctx->PSSetShaderResources(0, 1, &srv);
    ctx->OMSetBlendState(blend, factor, mask);
    ctx->OMSetDepthStencilState(depth, stencilRef);
    ctx->RSSetState(raster);
    SafeRelease(vs);
    SafeRelease(hs);
    SafeRelease(ds);
    SafeRelease(gs);
    SafeRelease(ps);
    SafeRelease(sampler);
    SafeRelease(srv);
    for (auto*& v : rtv) SafeRelease(v);
    SafeRelease(dsv);
    SafeRelease(blend);
    SafeRelease(depth);
    SafeRelease(raster);
}

void Pass::ReleaseFrame() {
    SafeRelease(m_target);
    SafeRelease(m_screen);
    SafeRelease(m_sampler);
    m_target = nullptr;
    m_screen = nullptr;
    m_sampler = nullptr;
}

void Pass::EndFrame() {
    ReleaseFrame();
    m_copy = nullptr;
    m_bound = false;
}

void Pass::Release() {
    EndFrame();
    m_off = true;
    SafeRelease(m_triangle);
    SafeRelease(m_shader);
    m_triangle = nullptr;
    m_shader = nullptr;
}

}  // namespace unread_copy
