#include "scenery_shadow.h"

#include "config.h"
#include "pass_checks.h"
#include "scenery_shadow_dxbc.h"
#include "scenery_shadow_filter_dxbc.h"
#include "shader_override.h"

#include <cstring>

namespace scenery_shadow {

using pass_checks::ResourceOf;

namespace {

struct Variant {
    uint64_t hash;
    UINT clouds;
};
const Variant kVariants[] = {
#define SCENERY_SHADOW(hash, clouds, fades, layout) {hash##ull, clouds},
#include "scenery_shadow_variants.h"
#undef SCENERY_SHADOW
};
constexpr int kVariantCount = static_cast<int>(sizeof(kVariants) / sizeof(kVariants[0]));
static_assert(sizeof(kSceneryShadowFilters) / sizeof(kSceneryShadowFilters[0]) == kVariantCount, "one filter per row");
static_assert(sizeof(kSceneryShadowAmdFilters) / sizeof(kSceneryShadowAmdFilters[0]) == kVariantCount, "one AMD filter per row");

constexpr UINT kAtlasSlot = 6;      // plus one per cloud layer
constexpr UINT kHighestSlot = 15;   // as in build_proxy.py; the game's filter ends at 8
constexpr UINT kPerFrameSlot = 1;
constexpr UINT kAsmParams = 25 * 16;  // bytes; 1 / the stock atlas's size
constexpr UINT kCell = 4;           // texels per texel of ours on a stock atlas
constexpr UINT kGroup = 8;          // cells per side, as in scenery_shadow_highest.hlsl
constexpr UINT kDrawn = 256;        // texels per texel of m_drawn: the smallest tile, as in the shader
constexpr UINT kCountEvery = 32;    // draws
constexpr UINT kCountStep = 16;     // pixels, as in the shader
constexpr float kDarkOn = 0.26f, kDarkOff = 0.22f;  // on an RTX 2070 the shortcut breaks even near 23% dark pixels

// The game's compute state, put back at the end of a scope.
class SavedCompute {
public:
    explicit SavedCompute(ID3D11DeviceContext* ctx) : m_ctx(ctx) {
        ctx->CSGetShader(&m_cs, nullptr, nullptr);
        ctx->CSGetShaderResources(0, 2, m_views);
        ctx->CSGetUnorderedAccessViews(0, 1, &m_uav);
        ctx->CSGetConstantBuffers(1, 1, &m_cb);
        ctx->CSGetSamplers(0, 1, &m_sampler);
    }
    ~SavedCompute() {
        const UINT keep = ~0u;
        m_ctx->CSSetShader(m_cs, nullptr, 0);
        m_ctx->CSSetUnorderedAccessViews(0, 1, &m_uav, &keep);
        m_ctx->CSSetShaderResources(0, 2, m_views);
        m_ctx->CSSetConstantBuffers(1, 1, &m_cb);
        m_ctx->CSSetSamplers(0, 1, &m_sampler);
        SafeRelease(m_cs);
        SafeRelease(m_views[0]);
        SafeRelease(m_views[1]);
        SafeRelease(m_uav);
        SafeRelease(m_cb);
        SafeRelease(m_sampler);
    }
    SavedCompute(const SavedCompute&) = delete;
    SavedCompute& operator=(const SavedCompute&) = delete;

private:
    ID3D11DeviceContext* m_ctx;
    ID3D11ComputeShader* m_cs = nullptr;
    ID3D11ShaderResourceView* m_views[2] = {};
    ID3D11UnorderedAccessView* m_uav = nullptr;
    ID3D11Buffer* m_cb = nullptr;
    ID3D11SamplerState* m_sampler = nullptr;
};

}  // namespace

void Pass::RegisterShader(ID3D11Device* device, uint64_t hash, ID3D11PixelShader* shader) {
    int i = 0;
    while (i < kVariantCount && kVariants[i].hash != hash) ++i;
    if (i == kVariantCount) return;
    const UINT vendor = shader_override::CardVendor(device);
    const bool isNvidia = vendor == shader_override::kNvidia;
    const bool isAmd = vendor == shader_override::kAmd;
    if (!isNvidia && !isAmd) return;
    Entry entry = {shader, {}, kAtlasSlot + kVariants[i].clouds, isNvidia};
    bool ok = true;
    for (int detail = 0; detail < kDetails; ++detail) {
        if (isNvidia) {
            for (int asks = 0; asks < 2; ++asks) {
                const auto& code = kSceneryShadowFilters[i][detail][asks];
                ok = ok && SUCCEEDED(device->CreatePixelShader(code.data, code.size, nullptr, &entry.ours[detail][asks]));
            }
        } else {
            const auto& code = kSceneryShadowAmdFilters[i][detail];
            ok = ok && SUCCEEDED(device->CreatePixelShader(code.data, code.size, nullptr, &entry.ours[detail][0]));
        }
    }
    AcquireSRWLockExclusive(&m_lock);
    for (LONG j = 0; j < m_count; ++j) {
        if (m_entries[j].game == shader) {
            ReleaseSRWLockExclusive(&m_lock);
            for (auto& builds : entry.ours) {
                for (ID3D11PixelShader*& ours : builds) SafeRelease(ours);
            }
            return;
        }
    }
    const LONG n = m_count;
    ok = ok && n < kMaxShaders;
    if (ok) {
        shader->AddRef();
        m_entries[n] = entry;
        InterlockedExchange(&m_count, n + 1);
    }
    ReleaseSRWLockExclusive(&m_lock);
    if (ok) return;
    for (auto& builds : entry.ours) {
        for (ID3D11PixelShader*& ours : builds) SafeRelease(ours);
    }
}

void Pass::SetDepthTargetSlow(ID3D11DepthStencilView* view) {
    m_lastDsv = view;
    m_drawsAtlas = m_atlas && view && ResourceOf(view) == m_atlas;
}

void Pass::ClearedSlow(ID3D11DepthStencilView* view) {
    Written(ResourceOf(view));
}

void Pass::StateCleared() {
    m_bound = nullptr;
    m_drawsAtlas = false;
    m_lastDsv = nullptr;
}

bool Pass::Adopt(ID3D11DeviceContext* ctx, ID3D11ShaderResourceView* atlas) {
    ReleaseAtlas();
    ID3D11Resource* const resource = ResourceOf(atlas);
    D3D11_RESOURCE_DIMENSION kind;
    resource->GetType(&kind);
    D3D11_TEXTURE2D_DESC desc = {};
    if (kind == D3D11_RESOURCE_DIMENSION_TEXTURE2D) static_cast<ID3D11Texture2D*>(resource)->GetDesc(&desc);
    // Ours stores 16 bits, so the highest depth is exact.
    if (desc.Format != DXGI_FORMAT_R16_TYPELESS || desc.Width % 512 || desc.Height % 512) {
        ProxyLog(1, "Scenery shadow shortcut: off, unknown atlas %ux%u format %u", desc.Width, desc.Height, desc.Format);
        return false;
    }
    if (m_bound && !m_bound->useHighest) {
        resource->AddRef();
        m_atlas = resource;
        atlas->AddRef();
        m_atlasView = atlas;
        m_width = desc.Width;
        m_height = desc.Height;
        return true;
    }
    D3D11_TEXTURE2D_DESC mine = {};
    mine.Width = desc.Width / kCell;
    mine.Height = desc.Height / kCell;
    mine.MipLevels = mine.ArraySize = mine.SampleDesc.Count = 1;
    mine.Format = DXGI_FORMAT_R16_UNORM;
    mine.BindFlags = D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_UNORDERED_ACCESS;
    D3D11_TEXTURE2D_DESC marks = mine;
    marks.Width = desc.Width / kDrawn;
    marks.Height = desc.Height / kDrawn;
    marks.Format = DXGI_FORMAT_R8_UNORM;
    marks.BindFlags = D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_UNORDERED_ACCESS;
    D3D11_RASTERIZER_DESC everything = {};
    everything.FillMode = D3D11_FILL_SOLID;
    everything.CullMode = D3D11_CULL_NONE;
    const D3D11_BUFFER_DESC count = {sizeof(UINT), D3D11_USAGE_DEFAULT, D3D11_BIND_UNORDERED_ACCESS, 0, 0, 0};
    const D3D11_BUFFER_DESC countRead = {sizeof(UINT), D3D11_USAGE_STAGING, 0, D3D11_CPU_ACCESS_READ, 0, 0};
    D3D11_UNORDERED_ACCESS_VIEW_DESC countView = {};
    countView.Format = DXGI_FORMAT_R32_UINT;
    countView.ViewDimension = D3D11_UAV_DIMENSION_BUFFER;
    countView.Buffer.NumElements = 1;
    ID3D11Device* device = nullptr;
    ID3D11Texture2D *texture = nullptr, *drawn = nullptr;
    ctx->GetDevice(&device);
    const bool ok = (m_cs || SUCCEEDED(CREATE_PROXY_SHADER(device, CreateComputeShader, kSceneryShadowHighestCs, &m_cs))) &&
                    (m_drawnPs || SUCCEEDED(CREATE_PROXY_SHADER(device, CreatePixelShader, kSceneryShadowDrawnPs, &m_drawnPs))) &&
                    (m_everything || SUCCEEDED(device->CreateRasterizerState(&everything, &m_everything))) &&
                    (m_countCs || SUCCEEDED(CREATE_PROXY_SHADER(device, CreateComputeShader, kSceneryShadowCountCs, &m_countCs))) &&
                    (m_dark || SUCCEEDED(device->CreateBuffer(&count, nullptr, &m_dark))) &&
                    (m_darkRead || SUCCEEDED(device->CreateBuffer(&countRead, nullptr, &m_darkRead))) &&
                    (m_darkUav || SUCCEEDED(device->CreateUnorderedAccessView(m_dark, &countView, &m_darkUav))) &&
                    SUCCEEDED(device->CreateTexture2D(&marks, nullptr, &drawn)) &&
                    SUCCEEDED(device->CreateShaderResourceView(drawn, nullptr, &m_drawn)) &&
                    SUCCEEDED(device->CreateUnorderedAccessView(drawn, nullptr, &m_drawnUav)) &&
                    SUCCEEDED(device->CreateTexture2D(&mine, nullptr, &texture)) &&
                    SUCCEEDED(device->CreateShaderResourceView(texture, nullptr, &m_highest)) &&
                    SUCCEEDED(device->CreateUnorderedAccessView(texture, nullptr, &m_highestUav));
    SafeRelease(texture);
    SafeRelease(drawn);
    SafeRelease(device);
    if (!ok) return false;
    resource->AddRef();
    m_atlas = resource;
    atlas->AddRef();
    m_atlasView = atlas;
    m_width = desc.Width;
    m_height = desc.Height;
    m_groupsX = desc.Width / (kCell * kGroup);
    m_groupsY = desc.Height / (kCell * kGroup);
    m_tracksAtlas = true;
    m_lastDsv = nullptr;
    MarkAll();
    return true;
}

// Reads the stock atlas's size from the game's constants, without a wait. False until it is known.
bool Pass::FindDetail(ID3D11DeviceContext* ctx) {
    if (m_constantsRead) {
        D3D11_MAPPED_SUBRESOURCE map;
        if (FAILED(ctx->Map(m_constantsRead, 0, D3D11_MAP_READ, D3D11_MAP_FLAG_DO_NOT_WAIT, &map))) return false;  // not yet
        float stock[2];
        std::memcpy(stock, static_cast<const uint8_t*>(map.pData) + kAsmParams, sizeof(stock));
        ctx->Unmap(m_constantsRead, 0);
        SafeRelease(m_constantsRead);
        const float x = static_cast<float>(m_width) * stock[0], y = static_cast<float>(m_height) * stock[1];
        m_off = x != y || (x != 1.0f && x != 2.0f);
        m_detail = static_cast<UINT>(m_off ? 0.0f : x);
        ProxyLog(1, "Scenery shadow shortcut: %s, atlas %ux%u, detail %g", m_off ? "off" : "on", m_width, m_height, x);
        return !m_off;
    }
    ID3D11Buffer* perFrame = nullptr;
    ID3D11Device* device = nullptr;
    ctx->PSGetConstantBuffers(kPerFrameSlot, 1, &perFrame);
    if (!perFrame) return false;
    D3D11_BUFFER_DESC desc = {};
    perFrame->GetDesc(&desc);
    const D3D11_BUFFER_DESC read = {desc.ByteWidth, D3D11_USAGE_STAGING, 0, D3D11_CPU_ACCESS_READ, 0, 0};
    ctx->GetDevice(&device);
    if (desc.ByteWidth < kAsmParams + 16 || FAILED(device->CreateBuffer(&read, nullptr, &m_constantsRead))) {
        m_off = true;
    } else {
        ctx->CopyResource(m_constantsRead, perFrame);
    }
    SafeRelease(device);
    SafeRelease(perFrame);
    return false;
}

// Renews ours for the tiles that changed.
bool Pass::Update(ID3D11DeviceContext* ctx) {
    ID3D11Buffer* perFrame = nullptr;
    ctx->PSGetConstantBuffers(kPerFrameSlot, 1, &perFrame);
    if (!perFrame) return false;
    const SavedCompute saved(ctx);
    const FLOAT all[4] = {1, 1, 1, 1}, none[4] = {};
    if (m_allStale) ctx->ClearUnorderedAccessViewFloat(m_drawnUav, all);
    ID3D11ShaderResourceView* const views[2] = {m_atlasView, m_drawn};
    ID3D11ShaderResourceView* const noViews[2] = {};
    ID3D11SamplerState* const standard = nullptr;
    const UINT keep = ~0u;
    ctx->CSSetShader(m_cs, nullptr, 0);
    ctx->CSSetShaderResources(0, 2, views);
    ctx->CSSetUnorderedAccessViews(0, 1, &m_highestUav, &keep);
    ctx->CSSetConstantBuffers(1, 1, &perFrame);
    ctx->CSSetSamplers(0, 1, &standard);
    ctx->Dispatch(m_groupsX, m_groupsY, 1);
    m_allStale = m_anyDrawn = false;
    ctx->CSSetShaderResources(0, 2, noViews);
    ctx->ClearUnorderedAccessViewFloat(m_drawnUav, none);
    SafeRelease(perFrame);
    return true;
}

bool Pass::BeginMarkSlow(ID3D11DeviceContext* ctx) {
    ID3D11RenderTargetView* target = nullptr;
    ID3D11UnorderedAccessView* uavs[D3D11_PS_CS_UAV_REGISTER_COUNT] = {};
    ctx->OMGetRenderTargetsAndUnorderedAccessViews(1, &target, &m_saved.depth, 0, D3D11_PS_CS_UAV_REGISTER_COUNT, uavs);
    bool plain = !target;
    for (ID3D11UnorderedAccessView* uav : uavs) {
        plain = plain && !uav;
        SafeRelease(uav);
    }
    SafeRelease(target);
    if (!plain) {  // never seen; it could write anywhere
        SafeRelease(m_saved.depth);
        MarkAll();
        return false;
    }
    ctx->PSGetShader(&m_saved.ps, nullptr, nullptr);
    ctx->RSGetState(&m_saved.raster);
    ctx->OMSetRenderTargetsAndUnorderedAccessViews(0, nullptr, nullptr, 0, 1, &m_drawnUav, nullptr);
    ctx->PSSetShader(m_drawnPs, nullptr, 0);
    ctx->RSSetState(m_everything);
    m_anyDrawn = true;
    ++m_marks;
    return true;
}

void Pass::EndMark(ID3D11DeviceContext* ctx) {
    ctx->OMSetRenderTargets(0, nullptr, m_saved.depth);
    ctx->PSSetShader(m_saved.ps, nullptr, 0);
    ctx->RSSetState(m_saved.raster);
    SafeRelease(m_saved.depth);
    SafeRelease(m_saved.ps);
    SafeRelease(m_saved.raster);
}

void Pass::BeforeSlow(ID3D11DeviceContext* ctx) {
    if (pass_checks::EnginePredicates(ctx)) return;
    ID3D11ShaderResourceView* atlas = nullptr;
    ctx->PSGetShaderResources(m_bound->atlasSlot, 1, &atlas);
    if (!atlas) return;
    const bool known = m_atlas && ResourceOf(atlas) == m_atlas;
    if (!known && !Adopt(ctx, atlas)) m_off = true;
    SafeRelease(atlas);
    if (m_off) return;
    m_ourPass = true;
    if (m_counted) ReadCount(ctx);
    if (!m_detail && !FindDetail(ctx)) return;
    const bool ask = m_bound->useHighest && m_worthIt && (!(m_allStale || m_anyDrawn) || Update(ctx));
    if (ask) {
        ctx->PSGetShaderResources(kHighestSlot, 1, &m_savedView);
        ctx->PSSetShaderResources(kHighestSlot, 1, &m_highest);
    }
    ctx->PSSetShader(m_bound->ours[m_detail - 1][ask], nullptr, 0);
    m_swapped = true;
    m_asked = ask;
}

void Pass::AfterSlow(ID3D11DeviceContext* ctx) {
    m_ourPass = false;
    if (m_bound && m_bound->useHighest && !m_counted && ++m_draws % kCountEvery == 0) Count(ctx);
    if (!m_swapped) return;
    m_swapped = false;
    ctx->PSSetShader(m_bound->game, nullptr, 0);
    if (!m_asked) return;
    ctx->PSSetShaderResources(kHighestSlot, 1, &m_savedView);
    SafeRelease(m_savedView);
}

// Counts the dark pixels of the target that was just drawn. The answer is read some frames later, without a wait.
void Pass::Count(ID3D11DeviceContext* ctx) {
    ID3D11RenderTargetView* targets[D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT] = {};
    ID3D11DepthStencilView* depth = nullptr;
    ctx->OMGetRenderTargets(D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT, targets, &depth);
    ID3D11ShaderResourceView* view = nullptr;
    D3D11_TEXTURE2D_DESC desc = {};
    D3D11_RENDER_TARGET_VIEW_DESC targetDesc = {};
    if (targets[0]) targets[0]->GetDesc(&targetDesc);
    if (targetDesc.ViewDimension == D3D11_RTV_DIMENSION_TEXTURE2D && targetDesc.Texture2D.MipSlice == 0) {
        ID3D11Resource* const target = ResourceOf(targets[0]);
        static_cast<ID3D11Texture2D*>(target)->GetDesc(&desc);
        D3D11_SHADER_RESOURCE_VIEW_DESC viewDesc = {};
        viewDesc.Format = targetDesc.Format;
        viewDesc.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
        viewDesc.Texture2D.MipLevels = 1;
        ID3D11Device* device = nullptr;
        ctx->GetDevice(&device);
        if (desc.BindFlags & D3D11_BIND_SHADER_RESOURCE) device->CreateShaderResourceView(target, &viewDesc, &view);
        SafeRelease(device);
    }
    if (view) {
        const SavedCompute saved(ctx);
        const UINT zero[4] = {}, keep = ~0u;
        constexpr UINT group = kCountStep * 8;
        ID3D11ShaderResourceView* const noView = nullptr;
        ctx->OMSetRenderTargets(0, nullptr, nullptr);
        ctx->ClearUnorderedAccessViewUint(m_darkUav, zero);
        ctx->CSSetShader(m_countCs, nullptr, 0);
        ctx->CSSetShaderResources(0, 1, &view);
        ctx->CSSetUnorderedAccessViews(0, 1, &m_darkUav, &keep);
        ctx->Dispatch((desc.Width + group - 1) / group, (desc.Height + group - 1) / group, 1);
        ctx->CopyResource(m_darkRead, m_dark);
        ctx->CSSetShaderResources(0, 1, &noView);
        ctx->OMSetRenderTargets(D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT, targets, depth);
        m_counted = (desc.Width / kCountStep + 1) * (desc.Height / kCountStep + 1);
    }
    SafeRelease(view);
    for (ID3D11RenderTargetView* target : targets) SafeRelease(target);
    SafeRelease(depth);
}

void Pass::ReadCount(ID3D11DeviceContext* ctx) {
    D3D11_MAPPED_SUBRESOURCE map;
    if (FAILED(ctx->Map(m_darkRead, 0, D3D11_MAP_READ, D3D11_MAP_FLAG_DO_NOT_WAIT, &map))) return;  // not yet
    const float share = static_cast<float>(*static_cast<const UINT*>(map.pData)) / static_cast<float>(m_counted);
    ctx->Unmap(m_darkRead, 0);
    m_counted = 0;
    const bool worthIt = share > (m_worthIt ? kDarkOff : kDarkOn);
    if (worthIt != m_worthIt) {
        ProxyLog(2, "Scenery shadow shortcut: %s, %.0f%% dark, %u draws repeated", worthIt ? "used" : "left out", 100.0f * share, m_marks);
        m_marks = 0;
    }
    m_worthIt = worthIt;
}

void Pass::ReleaseAtlas() {
    SafeRelease(m_atlas);
    SafeRelease(m_atlasView);
    SafeRelease(m_highest);
    SafeRelease(m_highestUav);
    SafeRelease(m_drawn);
    SafeRelease(m_drawnUav);
    SafeRelease(m_constantsRead);
    m_drawsAtlas = false;
    m_tracksAtlas = false;
    m_lastDsv = nullptr;
    m_detail = 0;
}

void Pass::Release() {
    m_off = true;
    m_bound = nullptr;
    for (LONG i = 0; i < m_count; ++i) {
        m_entries[i].game->Release();
        for (auto& builds : m_entries[i].ours) {
            for (ID3D11PixelShader* ours : builds) SafeRelease(ours);
        }
    }
    m_count = 0;
    ReleaseAtlas();
    SafeRelease(m_cs);
    SafeRelease(m_drawnPs);
    SafeRelease(m_everything);
    SafeRelease(m_countCs);
    SafeRelease(m_darkUav);
    SafeRelease(m_dark);
    SafeRelease(m_darkRead);
}

}  // namespace scenery_shadow
