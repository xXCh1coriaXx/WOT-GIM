#include "used_tiles.h"

#include "config.h"
#include "pass_checks.h"
#include "shader_override.h"
#include "used_tiles_dxbc.h"

namespace used_tiles {

using namespace pass_checks;

namespace {
constexpr UINT kTile = 16;  // as in used_tiles.hlsl
}

bool Pass::Ensure(ID3D11DeviceContext* ctx, const D3D11_TEXTURE2D_DESC& picture) {
    if (m_failed) return false;
    if (m_tiles && picture.Width == m_width && picture.Height == m_height) return true;
    SafeRelease(m_tiles);
    m_tiles = nullptr;
    ID3D11Device* device = nullptr;
    ctx->GetDevice(&device);
    D3D11_DEPTH_STENCIL_DESC depth = {};
    depth.DepthEnable = TRUE;
    depth.DepthWriteMask = D3D11_DEPTH_WRITE_MASK_ALL;
    depth.DepthFunc = D3D11_COMPARISON_ALWAYS;
    D3D11_DEPTH_STENCIL_DESC test = depth;
    test.DepthWriteMask = D3D11_DEPTH_WRITE_MASK_ZERO;
    test.DepthFunc = D3D11_COMPARISON_LESS;
    D3D11_RASTERIZER_DESC raster = {};
    raster.FillMode = D3D11_FILL_SOLID;
    raster.CullMode = D3D11_CULL_NONE;
    raster.DepthClipEnable = TRUE;
    D3D11_TEXTURE2D_DESC tiles = {};
    tiles.Width = picture.Width;
    tiles.Height = picture.Height;
    tiles.MipLevels = tiles.ArraySize = tiles.SampleDesc.Count = 1;
    tiles.Format = DXGI_FORMAT_D16_UNORM;
    tiles.BindFlags = D3D11_BIND_DEPTH_STENCIL;
    ID3D11Texture2D* texture = nullptr;
    const bool ok = shader_override::CardVendor(device) == shader_override::kNvidia &&
                    (m_vs || SUCCEEDED(CREATE_PROXY_SHADER(device, CreateVertexShader, kUsedTilesVs, &m_vs))) &&
                    (m_gs || SUCCEEDED(CREATE_PROXY_SHADER(device, CreateGeometryShader, kUsedTilesGs, &m_gs))) &&
                    (m_write || SUCCEEDED(device->CreateDepthStencilState(&depth, &m_write))) &&
                    (m_test || SUCCEEDED(device->CreateDepthStencilState(&test, &m_test))) &&
                    (m_raster || SUCCEEDED(device->CreateRasterizerState(&raster, &m_raster))) &&
                    SUCCEEDED(device->CreateTexture2D(&tiles, nullptr, &texture)) &&
                    SUCCEEDED(device->CreateDepthStencilView(texture, nullptr, &m_tiles));
    SafeRelease(texture);
    device->Release();
    m_width = picture.Width;
    m_height = picture.Height;
    m_failed = !ok;
    if (ok) ProxyLog(2, "Used tiles: on, %ux%u", m_width, m_height);
    return ok;
}

// Marks the tiles of the picture at input 0. False: nothing was marked.
bool Pass::Mark(ID3D11DeviceContext* ctx, UINT width, UINT height) {
    ID3D11ShaderResourceView* picture = nullptr;
    ID3D11HullShader* hs = nullptr;
    ID3D11GeometryShader* gs = nullptr;
    ctx->PSGetShaderResources(0, 1, &picture);
    ctx->HSGetShader(&hs, nullptr, nullptr);
    ctx->GSGetShader(&gs, nullptr, nullptr);
    D3D11_TEXTURE2D_DESC desc;
    const bool ok = picture && !hs && !gs && Followable(ResourceOf(picture), &desc) &&
                    desc.Width == width && desc.Height == height && Ensure(ctx, desc);
    SafeRelease(hs);
    SafeRelease(gs);
    if (ok) {
        ID3D11RenderTargetView* target = nullptr;
        ID3D11DepthStencilView* depth = nullptr;
        ID3D11DepthStencilState* state = nullptr;
        UINT ref;
        ID3D11RasterizerState* raster = nullptr;
        ID3D11VertexShader* vs = nullptr;
        ID3D11PixelShader* ps = nullptr;
        ID3D11ShaderResourceView *view = nullptr, *gsView = nullptr;
        ID3D11SamplerState* sampler = nullptr;
        ID3D11InputLayout* layout = nullptr;
        D3D11_PRIMITIVE_TOPOLOGY topology;
        ctx->OMGetRenderTargets(1, &target, &depth);
        ctx->OMGetDepthStencilState(&state, &ref);
        ctx->RSGetState(&raster);
        ctx->VSGetShader(&vs, nullptr, nullptr);
        ctx->PSGetShader(&ps, nullptr, nullptr);
        ctx->VSGetShaderResources(0, 1, &view);
        ctx->GSGetShaderResources(0, 1, &gsView);
        ctx->VSGetSamplers(0, 1, &sampler);
        ctx->IAGetInputLayout(&layout);
        ctx->IAGetPrimitiveTopology(&topology);

        ID3D11SamplerState* const standard = nullptr;  // linear, clamped
        ctx->ClearDepthStencilView(m_tiles, D3D11_CLEAR_DEPTH, 0, 0);
        ctx->OMSetRenderTargets(0, nullptr, m_tiles);
        ctx->OMSetDepthStencilState(m_write, 0);
        ctx->RSSetState(m_raster);
        ctx->VSSetShader(m_vs, nullptr, 0);
        ctx->GSSetShader(m_gs, nullptr, 0);
        ctx->PSSetShader(nullptr, nullptr, 0);
        ctx->VSSetShaderResources(0, 1, &picture);
        ctx->GSSetShaderResources(0, 1, &picture);
        ctx->VSSetSamplers(0, 1, &standard);
        ctx->IASetInputLayout(nullptr);
        ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_POINTLIST);
        ctx->Draw((m_width + kTile - 1) / kTile * ((m_height + kTile - 1) / kTile), 0);

        ctx->OMSetRenderTargets(1, &target, depth);
        ctx->OMSetDepthStencilState(state, ref);
        ctx->RSSetState(raster);
        ctx->VSSetShader(vs, nullptr, 0);
        ctx->GSSetShader(nullptr, nullptr, 0);
        ctx->PSSetShader(ps, nullptr, 0);
        ctx->VSSetShaderResources(0, 1, &view);
        ctx->GSSetShaderResources(0, 1, &gsView);
        ctx->VSSetSamplers(0, 1, &sampler);
        ctx->IASetInputLayout(layout);
        ctx->IASetPrimitiveTopology(topology);
        SafeRelease(target);
        SafeRelease(depth);
        SafeRelease(state);
        SafeRelease(raster);
        SafeRelease(vs);
        SafeRelease(ps);
        SafeRelease(view);
        SafeRelease(gsView);
        SafeRelease(sampler);
        SafeRelease(layout);
    }
    SafeRelease(picture);
    return ok;
}

void Pass::Begin(ID3D11DeviceContext* ctx) {
    UINT count = 0;
    ctx->RSGetViewports(&count, nullptr);
    if (count != 1) return;
    D3D11_VIEWPORT view = {};
    ctx->RSGetViewports(&count, &view);
    if (view.TopLeftX != 0 || view.TopLeftY != 0 || !Mark(ctx, static_cast<UINT>(view.Width), static_cast<UINT>(view.Height))) return;
    m_savedView = view;
    view.MinDepth = view.MaxDepth = 0.5f;  // whatever depth the game's corners have
    ctx->OMGetRenderTargets(1, &m_saved.target, &m_saved.depth);
    ctx->OMGetDepthStencilState(&m_saved.state, &m_saved.ref);
    ctx->OMSetRenderTargets(1, &m_saved.target, m_tiles);
    ctx->OMSetDepthStencilState(m_test, 0);
    ctx->RSSetViewports(1, &view);
    m_limited = true;
}

void Pass::End(ID3D11DeviceContext* ctx) {
    if (!m_limited) return;
    m_limited = false;
    ctx->OMSetRenderTargets(1, &m_saved.target, m_saved.depth);
    ctx->OMSetDepthStencilState(m_saved.state, m_saved.ref);
    ctx->RSSetViewports(1, &m_savedView);
    SafeRelease(m_saved.target);
    SafeRelease(m_saved.depth);
    SafeRelease(m_saved.state);
    m_saved = {};
}

void Pass::Release() {
    SafeRelease(m_vs);
    SafeRelease(m_gs);
    SafeRelease(m_write);
    SafeRelease(m_test);
    SafeRelease(m_raster);
    SafeRelease(m_tiles);
    m_vs = nullptr;
    m_gs = nullptr;
    m_write = m_test = nullptr;
    m_raster = nullptr;
    m_tiles = nullptr;
    m_failed = true;
}

}  // namespace used_tiles
