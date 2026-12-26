#include "sky_light.h"

#include <string.h>

#include <new>

#include "config.h"
#include "pass_checks.h"
#include "shader_override.h"
#include "sky_light_patch.h"

namespace sky_light {

using namespace pass_checks;

namespace {

constexpr UINT kSlot = 6;
constexpr UINT kMaskSlot = 3;
constexpr UINT kSlices = 8;

}  // namespace

void Pass::RegisterShader(ID3D11Device* device, uint64_t hash, const void* code, SIZE_T size, ID3D11PixelShader* shader) {
    if (hash != kGameHash || size != kGameSize || m_game || shader_override::CardVendor(device) != shader_override::kNvidia) return;
    uint32_t* const words = new (std::nothrow) uint32_t[kOurSize / sizeof(uint32_t)];
    if (!words) return;
    uint32_t* to = words;
    const uint32_t* added = kNewWords;
    for (const Piece& p : kPieces) {
        const bool isNew = p.from == kNew;
        memcpy(to, isNew ? added : static_cast<const uint32_t*>(code) + p.from, p.count * sizeof(uint32_t));
        if (isNew) added += p.count;
        to += p.count;
    }
    ID3D11PixelShader* ours = nullptr;
    device->CreatePixelShader(words, kOurSize, nullptr, &ours);
    delete[] words;
    if (!ours) return;
    if (InterlockedCompareExchangePointer(reinterpret_cast<void* volatile*>(&m_ours), ours, nullptr)) {
        ours->Release();  // another thread was first
        return;
    }
    shader->AddRef();
    InterlockedExchangePointer(reinterpret_cast<void* volatile*>(&m_game), shader);
}

bool Pass::Adopt(ID3D11DeviceContext* ctx, ID3D11Resource* volume) {
    ReleaseVolume();
    volume->AddRef();  // remembered even if it is of no use, so that it is not looked at again
    m_volume = volume;
    D3D11_RESOURCE_DIMENSION kind;
    volume->GetType(&kind);
    D3D11_TEXTURE3D_DESC desc = {};
    if (kind == D3D11_RESOURCE_DIMENSION_TEXTURE3D) static_cast<ID3D11Texture3D*>(volume)->GetDesc(&desc);
    if (desc.Depth != kSlices || desc.MipLevels != 1 || desc.Format != DXGI_FORMAT_R16G16B16A16_FLOAT ||
        desc.BindFlags != D3D11_BIND_SHADER_RESOURCE || desc.Usage == D3D11_USAGE_DYNAMIC) {
        ProxyLog(1, "Sky light layers: off, unknown volume %ux%ux%u format %u", desc.Width, desc.Height, desc.Depth, desc.Format);
        return false;
    }
    D3D11_TEXTURE2D_DESC layers = {};
    layers.Width = desc.Width;
    layers.Height = desc.Height;
    layers.MipLevels = layers.SampleDesc.Count = 1;
    layers.ArraySize = kSlices;
    layers.Format = desc.Format;
    layers.BindFlags = D3D11_BIND_SHADER_RESOURCE;
    ID3D11Device* device = nullptr;
    ctx->GetDevice(&device);
    const bool ok = SUCCEEDED(device->CreateTexture2D(&layers, nullptr, &m_layers)) &&
                    SUCCEEDED(device->CreateShaderResourceView(m_layers, nullptr, &m_layersView));
    device->Release();
    m_stale = true;
    if (ok) ProxyLog(1, "Sky light layers: on, %ux%u", desc.Width, desc.Height);
    return ok;
}

void Pass::Swap(ID3D11DeviceContext* ctx) {
    ID3D11ShaderResourceView* masks[2] = {};
    ctx->PSGetShaderResources(kMaskSlot, 2, masks);
    const bool same = masks[0] == masks[1];  // our shader reads only the first
    SafeRelease(masks[0]);
    SafeRelease(masks[1]);
    ID3D11ShaderResourceView* view = nullptr;
    if (same) ctx->PSGetShaderResources(kSlot, 1, &view);
    if (!view) return;
    ID3D11Resource* const volume = ResourceOf(view);
    if (volume != m_volume) Adopt(ctx, volume);
    if (!m_layersView) {
        view->Release();
        return;
    }
    if (m_stale) {
        D3D11_TEXTURE3D_DESC desc;
        static_cast<ID3D11Texture3D*>(volume)->GetDesc(&desc);
        for (UINT z = 0; z < kSlices; ++z) {
            const D3D11_BOX slice = {0, 0, z, desc.Width, desc.Height, z + 1};
            ctx->CopySubresourceRegion(m_layers, z, 0, 0, 0, volume, 0, &slice);
        }
        m_stale = false;
    }
    m_savedView = view;
    ctx->PSSetShaderResources(kSlot, 1, &m_layersView);
    ctx->PSSetShader(m_ours, nullptr, 0);
}

void Pass::After(ID3D11DeviceContext* ctx) {
    if (!m_savedView) return;
    ctx->PSSetShaderResources(kSlot, 1, &m_savedView);
    ctx->PSSetShader(m_game, nullptr, 0);
    m_savedView->Release();
    m_savedView = nullptr;
}

void Pass::ReleaseVolume() {
    SafeRelease(m_volume);
    SafeRelease(m_layers);
    SafeRelease(m_layersView);
    m_volume = nullptr;
    m_layers = nullptr;
    m_layersView = nullptr;
}

void Pass::Release() {
    ReleaseVolume();
    if (m_game) m_game->Release();
    SafeRelease(m_ours);
    m_game = m_ours = nullptr;
    m_bound = false;
    m_off = true;
}

}  // namespace sky_light
