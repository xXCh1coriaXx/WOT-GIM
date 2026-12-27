#include "shading_upscale.h"

#include "pass_checks.h"
#include "proxy_shared.h"
#include "shader_override.h"
#include "shading_upscale_dxbc.h"

namespace shading_upscale {

using namespace pass_checks;

namespace {

constexpr uint64_t kHash = 0x10f2136f6c755897ull;  // auxiliary/bilateral_upsample #27
constexpr UINT kDepthSlot = 1;
constexpr UINT kOurSlot = 2;  // the game's shader does not read it

bool Describe(ID3D11Resource* resource, D3D11_TEXTURE2D_DESC* desc) {
    D3D11_RESOURCE_DIMENSION kind = D3D11_RESOURCE_DIMENSION_UNKNOWN;
    if (resource) resource->GetType(&kind);
    if (kind != D3D11_RESOURCE_DIMENSION_TEXTURE2D) return false;
    static_cast<ID3D11Texture2D*>(resource)->GetDesc(desc);
    return true;
}

}  // namespace

void Pass::RegisterShader(ID3D11Device* device, uint64_t hash, ID3D11PixelShader* shader) {
    if (hash != kHash || m_game || shader_override::CardVendor(device) != shader_override::kNvidia) return;
    ID3D11PixelShader* ours = nullptr;
    if (FAILED(CREATE_PROXY_SHADER(device, CreatePixelShader, kShadingUpscale, &ours))) return;
    if (InterlockedCompareExchangePointer(reinterpret_cast<void* volatile*>(&m_ours), ours, nullptr)) {
        ours->Release();  // another thread was first
        return;
    }
    shader->AddRef();
    InterlockedExchangePointer(reinterpret_cast<void* volatile*>(&m_game), shader);
}

void Pass::Adopt(ID3D11Resource* depth) {
    SafeRelease(m_depth);
    SafeRelease(m_halfDepth);
    m_halfDepth = nullptr;
    depth->AddRef();  // remembered even if it is of no use, so that it is not looked at again
    m_depth = depth;
    D3D11_TEXTURE2D_DESC desc = {};
    if (!Describe(depth, &desc) || desc.MipLevels != 2 || desc.ArraySize != 1 || desc.Format != DXGI_FORMAT_R32_FLOAT) return;
    D3D11_SHADER_RESOURCE_VIEW_DESC view = {};
    view.Format = desc.Format;
    view.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
    view.Texture2D = {1, 1};
    ID3D11Device* device = nullptr;
    depth->GetDevice(&device);
    if (SUCCEEDED(device->CreateShaderResourceView(depth, &view, &m_halfDepth))) ProxyLog(1, "Shading upscale by gathers: on, %ux%u", desc.Width, desc.Height);
    device->Release();
}

void Pass::Swap(ID3D11DeviceContext* ctx) {
    ID3D11Resource* const depth = Input(ctx, kDepthSlot);
    if (!depth) return;
    if (depth != m_depth) Adopt(depth);
    if (!m_halfDepth) return;
    // Four half-size pixels surround a pixel only if the three sizes fit.
    ID3D11RenderTargetView* target = nullptr;
    ctx->OMGetRenderTargets(1, &target, nullptr);
    D3D11_TEXTURE2D_DESC full, half, out;
    const bool fit = target && Describe(depth, &full) && Describe(Input(ctx, 0), &half) && Describe(ResourceOf(target), &out) &&
                     full.Width == out.Width && full.Height == out.Height && 2 * half.Width == full.Width && 2 * half.Height == full.Height;
    SafeRelease(target);
    if (!fit) return;
    ctx->PSGetShaderResources(kOurSlot, 1, &m_savedView);
    ctx->PSSetShaderResources(kOurSlot, 1, &m_halfDepth);
    ctx->PSSetShader(m_ours, nullptr, 0);
    m_swapped = true;
}

void Pass::Restore(ID3D11DeviceContext* ctx) {
    ctx->PSSetShaderResources(kOurSlot, 1, &m_savedView);
    ctx->PSSetShader(m_game, nullptr, 0);
    SafeRelease(m_savedView);
    m_savedView = nullptr;
    m_swapped = false;
}

void Pass::Release() {
    SafeRelease(m_depth);
    SafeRelease(m_halfDepth);
    if (m_game) m_game->Release();
    SafeRelease(m_ours);
    m_depth = nullptr;
    m_halfDepth = nullptr;
    m_game = m_ours = nullptr;
    m_bound = false;
}

}  // namespace shading_upscale
