#include "own_tank_sss.h"
#include "config.h"
#include "shader_override.h"
#include "own_tank_sss_dxbc.h"  // made by build_proxy.py from own_tank_sss.hlsl

#include <string.h>
#include <vector>
#include <wchar.h>

namespace own_tank_sss {
namespace {

constexpr ULONGLONG kOpenRetryMs = 1000ull;
constexpr ULONGLONG kShmStaleMs = 2000ull;
constexpr UINT kMinTargetWidth = 640u;

// Unix epoch milliseconds: the Python writer only has time.time() (WoT's Python has no ctypes).
ULONGLONG UnixNowMs() {
    FILETIME ft;
    GetSystemTimeAsFileTime(&ft);
    const ULONGLONG t = (static_cast<ULONGLONG>(ft.dwHighDateTime) << 32) | ft.dwLowDateTime;
    return (t - 116444736000000000ull) / 10000ull;
}

struct SssCbData {
    float screen[4];    // fullW, fullH, 1/fullW, 1/fullH
    uint32_t cfg[4];    // mode (0=fallback, 1=OBB), obbCount, 0, 0
    OwnTankObb obbs[3];
};
static_assert(sizeof(SssCbData) == 224, "SssCbData must be 224 bytes");

bool IsBgraFormat(DXGI_FORMAT fmt) {
    return fmt == DXGI_FORMAT_B8G8R8A8_UNORM || fmt == DXGI_FORMAT_B8G8R8A8_TYPELESS;
}

bool ExtractGBufferTex(ID3D11RenderTargetView* rtv, ID3D11Texture2D** outTex, D3D11_TEXTURE2D_DESC* outDesc) {
    D3D11_RENDER_TARGET_VIEW_DESC rd = {};
    rtv->GetDesc(&rd);
    if (rd.ViewDimension != D3D11_RTV_DIMENSION_TEXTURE2D || rd.Texture2D.MipSlice != 0) {
        return false;
    }
    ID3D11Resource* res = nullptr;
    rtv->GetResource(&res);
    if (!res) {
        return false;
    }
    ID3D11Texture2D* tex = nullptr;
    const HRESULT hr = res->QueryInterface(__uuidof(ID3D11Texture2D), reinterpret_cast<void**>(&tex));
    res->Release();
    if (FAILED(hr) || !tex) {
        return false;
    }
    D3D11_TEXTURE2D_DESC desc = {};
    tex->GetDesc(&desc);
    constexpr UINT kGBufferBind = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
    if (!IsBgraFormat(desc.Format) ||
        (desc.BindFlags & kGBufferBind) != kGBufferBind ||
        desc.SampleDesc.Count != 1 ||
        desc.Width < kMinTargetWidth) {
        tex->Release();
        return false;
    }
    *outTex = tex;
    *outDesc = desc;
    return true;
}

}  // namespace

void Pass::NoteRenderTargets(UINT count, ID3D11RenderTargetView* const* views) {
    if (!GetProxyConfig().ownTankSSS || count < 4 || !views || !views[0] || !views[1] || !views[2] || !views[3]) {
        return;
    }
    if (views[0] == m_lastGb0View && views[1] == m_lastGb1View) {
        return;
    }
    m_lastGb0View = views[0];
    m_lastGb1View = views[1];

    ID3D11Texture2D* tex0 = nullptr;
    ID3D11Texture2D* tex1 = nullptr;
    D3D11_TEXTURE2D_DESC desc0 = {};
    D3D11_TEXTURE2D_DESC desc1 = {};
    if (!ExtractGBufferTex(views[0], &tex0, &desc0) ||
        !ExtractGBufferTex(views[1], &tex1, &desc1) ||
        desc0.Width != desc1.Width || desc0.Height != desc1.Height) {
        SafeRelease(tex0);
        SafeRelease(tex1);
        return;
    }
    if (tex0 == m_gb0 && tex1 == m_gb1) {
        tex0->Release();
        tex1->Release();
        return;
    }
    SafeRelease(m_gb0Srv);
    SafeRelease(m_gb1Srv);
    SafeRelease(m_gb0);
    SafeRelease(m_gb1);
    m_gb0 = tex0;
    m_gb1 = tex1;
    m_gbWidth = desc0.Width;
    m_gbHeight = desc0.Height;
}

void Pass::EnsureShmOpen(ULONGLONG nowMs) {
    if (m_shmView) {
        return;
    }
    if (nowMs < m_nextOpenMs) {
        return;
    }
    m_nextOpenMs = nowMs + kOpenRetryMs;
    if (m_pid == 0) {
        m_pid = GetCurrentProcessId();
    }

    wchar_t nameBuf[128] = {};
    DWORD envLen = GetEnvironmentVariableW(L"WOTGIM_OWN_TANK_SHM", nameBuf, 128);
    if (envLen == 0 || envLen >= 128) {
        swprintf(nameBuf, 128, L"Local\\WotGimOwnTank_%lu", static_cast<unsigned long>(m_pid));
    }

    HANDLE hMap = OpenFileMappingW(FILE_MAP_READ, FALSE, nameBuf);
    if (!hMap) {
        return;
    }
    void* view = MapViewOfFile(hMap, FILE_MAP_READ, 0, 0, sizeof(OwnTankShm));
    if (!view) {
        CloseHandle(hMap);
        return;
    }
    m_shmHandle = hMap;
    m_shmView = static_cast<const volatile uint8_t*>(view);
    ProxyLog(1, "Own-Tank SSS: mapped shared memory (%ls)", nameBuf);
}

Pass::ShmState Pass::ReadShm(ULONGLONG nowMs, uint32_t* outObbCount, OwnTankObb outObbs[3]) {
    EnsureShmOpen(nowMs);
    if (!m_shmView) {
        return ShmState::Fallback;
    }

    // Copy through a word buffer and memcpy: writing `snap` through a uint32_t* and then reading its
    // uint64_t timestamp breaks strict aliasing (clang -O2 then reads the zero initialiser).
    constexpr size_t kWordCount = sizeof(OwnTankShm) / sizeof(uint32_t);
    uint32_t words[kWordCount];
    bool stable = false;
    const volatile uint32_t* seqPtr =
        reinterpret_cast<const volatile uint32_t*>(m_shmView + offsetof(OwnTankShm, seq));
    const volatile uint32_t* srcWords = reinterpret_cast<const volatile uint32_t*>(m_shmView);

    for (int attempt = 0; attempt < 4; ++attempt) {
        const uint32_t seq1 = *seqPtr;
        if (seq1 & 1u) {
            YieldProcessor();
            continue;
        }
        asm volatile("" ::: "memory");
        for (size_t i = 0; i < kWordCount; ++i) {
            words[i] = srcWords[i];
        }
        asm volatile("" ::: "memory");
        const uint32_t seq2 = *seqPtr;
        if (seq1 == seq2) {
            stable = true;
            break;
        }
    }
    // The game's Python takes far longer to write than these retries: skipping the pass here made the
    // shadows blink for a frame. The last stable pose is about a frame old, which the box padding covers.
    if (stable) {
        memcpy(&m_lastShm, words, sizeof(m_lastShm));
    } else if (m_lastShm.magic == 0u) {
        return ShmState::Skip;
    }
    const OwnTankShm& snap = m_lastShm;

    if (snap.magic != kShmMagic || snap.version != kShmVersion || snap.pid != m_pid) {
        return ShmState::Fallback;
    }
    const bool fresh = (nowMs >= snap.timestampMs)
                           ? ((nowMs - snap.timestampMs) < kShmStaleMs)
                           : ((snap.timestampMs - nowMs) < 100ull);
    if (!fresh) {
        return ShmState::Fallback;
    }

    if (snap.flags & kFlagReplay) {
        return ShmState::Replay;
    }
    if (!(snap.flags & kFlagActive) || snap.obbCount == 0u) {
        return ShmState::Skip;
    }
    const uint32_t count = snap.obbCount > kMaxObbs ? kMaxObbs : snap.obbCount;
    *outObbCount = count;
    memcpy(outObbs, snap.obbs, count * sizeof(OwnTankObb));
    return ShmState::UseObb;
}

bool Pass::EnsurePipeline(ID3D11Device* device) {
    if (m_ps) {
        return true;
    }
    if (m_failed) {
        return false;
    }

    D3D11_BUFFER_DESC cb = {};
    cb.ByteWidth = sizeof(SssCbData);
    cb.Usage = D3D11_USAGE_DYNAMIC;
    cb.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
    cb.CPUAccessFlags = D3D11_CPU_ACCESS_WRITE;

    D3D11_BLEND_DESC blend = {};
    blend.RenderTarget[0].BlendEnable = TRUE;
    blend.RenderTarget[0].SrcBlend = D3D11_BLEND_ONE;
    blend.RenderTarget[0].DestBlend = D3D11_BLEND_ONE;
    blend.RenderTarget[0].BlendOp = D3D11_BLEND_OP_MAX;
    blend.RenderTarget[0].SrcBlendAlpha = D3D11_BLEND_ONE;
    blend.RenderTarget[0].DestBlendAlpha = D3D11_BLEND_ONE;
    blend.RenderTarget[0].BlendOpAlpha = D3D11_BLEND_OP_MAX;
    // Full write mask: partial colour writes disable render-target compression on RDNA. The shader
    // returns 0 in G/B/A and MAX keeps them bit-identical (UNORM is never below 0).
    blend.RenderTarget[0].RenderTargetWriteMask = D3D11_COLOR_WRITE_ENABLE_ALL;

    D3D11_DEPTH_STENCIL_DESC depth = {};
    depth.DepthEnable = FALSE;
    depth.DepthWriteMask = D3D11_DEPTH_WRITE_MASK_ZERO;
    depth.DepthFunc = D3D11_COMPARISON_ALWAYS;
    depth.StencilEnable = FALSE;

    if (FAILED(CREATE_PROXY_SHADER(device, CreateVertexShader, kOwnTankSssVs, &m_vs)) ||
        FAILED(CREATE_PROXY_SHADER(device, CreatePixelShader, kOwnTankSssPs, &m_ps)) ||
        FAILED(CREATE_PROXY_SHADER(device, CreatePixelShader, kOwnTankSssReplayPs, &m_replayPs)) ||
        FAILED(CREATE_PROXY_SHADER(device, CreateVertexShader, kOwnTankSssReplayVs, &m_replayVs)) ||
        FAILED(CREATE_PROXY_SHADER(device, CreateComputeShader, kOwnTankSssReplayTilesCs, &m_replayTilesCs)) ||
        FAILED(CREATE_PROXY_SHADER(device, CreateComputeShader, kOwnTankSssReplayDilateCs, &m_replayDilateCs)) ||
        FAILED(device->CreateBuffer(&cb, nullptr, &m_cb)) ||
        FAILED(device->CreateBlendState(&blend, &m_blendMaxR)) ||
        FAILED(device->CreateDepthStencilState(&depth, &m_noDepth))) {
        ProxyLog(1, "Own-Tank SSS unavailable: could not create GPU pipeline objects");
        Release();
        m_failed = true;
        return false;
    }
    m_replayBlocks = shader_override::ForCard(device, PROXY_SHADER(kOwnTankSssReplayVs)).id != shader_override::Id::kOwnTankSssReplayVs;
    return true;
}

void Pass::ReleaseReplayBuffers() {
    SafeRelease(m_replayBoundsInit);
    SafeRelease(m_replayBoundsBuf);
    SafeRelease(m_replayBoundsSrv);
    SafeRelease(m_replayBoundsUav);
    SafeRelease(m_replayTankRaw);
    SafeRelease(m_replayTankRawSrv);
    SafeRelease(m_replayTankRawUav);
    SafeRelease(m_replayTank2x2);
    SafeRelease(m_replayTank2x2Srv);
    SafeRelease(m_replayTank2x2Uav);
    SafeRelease(m_replayTank32);
    SafeRelease(m_replayTank32Srv);
    SafeRelease(m_replayTank32Uav);
    m_replayTilesX = 0;
    m_replayTilesY = 0;
    m_replayBuffersFailed = false;
}

bool Pass::EnsureReplayBuffers(ID3D11Device* device, UINT tilesX, UINT tilesY) {
    if (m_replayBoundsBuf && m_replayTilesX == tilesX && m_replayTilesY == tilesY) {
        return true;
    }
    if (m_replayBuffersFailed && m_replayTilesX == tilesX && m_replayTilesY == tilesY) {
        return false;
    }
    ReleaseReplayBuffers();
    const UINT totalTiles = tilesX * tilesY;
    const UINT numUints = totalTiles * 2u + 1u;
    std::vector<uint32_t> initData(numUints);
    for (UINT i = 0; i < totalTiles; ++i) {
        initData[2u * i] = 0x7f7fffffu;
        initData[2u * i + 1u] = 0u;
    }
    initData[totalTiles * 2u] = 0u;

    D3D11_BUFFER_DESC bd = {};
    bd.ByteWidth = numUints * sizeof(uint32_t);
    bd.Usage = D3D11_USAGE_IMMUTABLE;
    bd.BindFlags = D3D11_BIND_SHADER_RESOURCE;
    bd.MiscFlags = D3D11_RESOURCE_MISC_BUFFER_ALLOW_RAW_VIEWS;
    D3D11_SUBRESOURCE_DATA initSd = {initData.data(), 0, 0};

    D3D11_BUFFER_DESC dynBd = bd;
    dynBd.Usage = D3D11_USAGE_DEFAULT;
    dynBd.BindFlags = D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_UNORDERED_ACCESS;

    D3D11_SHADER_RESOURCE_VIEW_DESC bsrv = {};
    bsrv.Format = DXGI_FORMAT_R32_TYPELESS;
    bsrv.ViewDimension = D3D11_SRV_DIMENSION_BUFFEREX;
    bsrv.BufferEx.NumElements = numUints;
    bsrv.BufferEx.Flags = D3D11_BUFFEREX_SRV_FLAG_RAW;

    D3D11_UNORDERED_ACCESS_VIEW_DESC buav = {};
    buav.Format = DXGI_FORMAT_R32_TYPELESS;
    buav.ViewDimension = D3D11_UAV_DIMENSION_BUFFER;
    buav.Buffer.NumElements = numUints;
    buav.Buffer.Flags = D3D11_BUFFER_UAV_FLAG_RAW;

    D3D11_TEXTURE2D_DESC td = {};
    td.Width = tilesX;
    td.Height = tilesY;
    td.MipLevels = 1;
    td.ArraySize = 1;
    td.Format = DXGI_FORMAT_R16G16_UNORM;
    td.SampleDesc.Count = 1;
    td.Usage = D3D11_USAGE_DEFAULT;
    td.BindFlags = D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_UNORDERED_ACCESS;

    D3D11_TEXTURE2D_DESC td32 = td;
    td32.Width = (tilesX + 1u) / 2u;
    td32.Height = (tilesY + 1u) / 2u;

    const bool ok =
        SUCCEEDED(device->CreateBuffer(&bd, &initSd, &m_replayBoundsInit)) &&
        SUCCEEDED(device->CreateBuffer(&dynBd, nullptr, &m_replayBoundsBuf)) &&
        SUCCEEDED(device->CreateShaderResourceView(m_replayBoundsBuf, &bsrv, &m_replayBoundsSrv)) &&
        SUCCEEDED(device->CreateUnorderedAccessView(m_replayBoundsBuf, &buav, &m_replayBoundsUav)) &&
        SUCCEEDED(device->CreateTexture2D(&td, nullptr, &m_replayTankRaw)) &&
        SUCCEEDED(device->CreateShaderResourceView(m_replayTankRaw, nullptr, &m_replayTankRawSrv)) &&
        SUCCEEDED(device->CreateUnorderedAccessView(m_replayTankRaw, nullptr, &m_replayTankRawUav)) &&
        SUCCEEDED(device->CreateTexture2D(&td, nullptr, &m_replayTank2x2)) &&
        SUCCEEDED(device->CreateShaderResourceView(m_replayTank2x2, nullptr, &m_replayTank2x2Srv)) &&
        SUCCEEDED(device->CreateUnorderedAccessView(m_replayTank2x2, nullptr, &m_replayTank2x2Uav)) &&
        SUCCEEDED(device->CreateTexture2D(&td32, nullptr, &m_replayTank32)) &&
        SUCCEEDED(device->CreateShaderResourceView(m_replayTank32, nullptr, &m_replayTank32Srv)) &&
        SUCCEEDED(device->CreateUnorderedAccessView(m_replayTank32, nullptr, &m_replayTank32Uav));
    if (!ok) {
        ReleaseReplayBuffers();
        m_replayTilesX = tilesX;
        m_replayTilesY = tilesY;
        m_replayBuffersFailed = true;
        return false;
    }
    m_replayTilesX = tilesX;
    m_replayTilesY = tilesY;
    ProxyLog(2, "Own-Tank SSS: replay buffers made (%ux%u tiles)", tilesX, tilesY);
    return true;
}

bool Pass::EnsureGBufferSrvs(ID3D11Device* device) {
    if (!m_gb0 || !m_gb1) {
        return false;
    }
    if (m_gb0Srv && m_gb1Srv) {
        return true;
    }
    D3D11_SHADER_RESOURCE_VIEW_DESC sv = {};
    sv.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
    sv.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
    sv.Texture2D.MostDetailedMip = 0;
    sv.Texture2D.MipLevels = 1;
    if (!m_gb0Srv && FAILED(device->CreateShaderResourceView(m_gb0, &sv, &m_gb0Srv))) {
        return false;
    }
    if (!m_gb1Srv && FAILED(device->CreateShaderResourceView(m_gb1, &sv, &m_gb1Srv))) {
        SafeRelease(m_gb0Srv);
        return false;
    }
    return true;
}

bool Pass::NoteDynamicShadowsDraw(ID3D11Device* device, ID3D11DeviceContext* ctx) {
    ReleaseSnapshot();
    if (m_failed || !m_gb0 || !m_gb1) {
        return false;
    }

    // RTV0 must be a single full-res B8G8R8A8 target matching the G-buffer (g_ssShadowMapSml).
    ID3D11RenderTargetView* rtvs[2] = {};
    ctx->OMGetRenderTargets(2, rtvs, nullptr);
    const bool hasRtv1 = (rtvs[1] != nullptr);
    SafeRelease(rtvs[1]);
    if (!rtvs[0] || hasRtv1) {
        SafeRelease(rtvs[0]);
        return false;
    }
    ID3D11RenderTargetView* rtv0 = rtvs[0];

    D3D11_RENDER_TARGET_VIEW_DESC rtvDesc = {};
    rtv0->GetDesc(&rtvDesc);
    ID3D11Resource* rtvRes = nullptr;
    rtv0->GetResource(&rtvRes);
    if (!rtvRes) {
        rtv0->Release();
        return false;
    }

    bool targetOk = false;
    UINT targetW = 0;
    UINT targetH = 0;
    if (rtvDesc.ViewDimension == D3D11_RTV_DIMENSION_TEXTURE2D &&
        rtvDesc.Texture2D.MipSlice == 0 &&
        IsBgraFormat(rtvDesc.Format) &&
        rtvRes != static_cast<ID3D11Resource*>(m_gb0) &&
        rtvRes != static_cast<ID3D11Resource*>(m_gb1)) {
        D3D11_RESOURCE_DIMENSION dim = D3D11_RESOURCE_DIMENSION_UNKNOWN;
        rtvRes->GetType(&dim);
        if (dim == D3D11_RESOURCE_DIMENSION_TEXTURE2D) {
            D3D11_TEXTURE2D_DESC td = {};
            static_cast<ID3D11Texture2D*>(rtvRes)->GetDesc(&td);
            if (td.SampleDesc.Count == 1 &&
                td.Width >= kMinTargetWidth &&
                td.Width == m_gbWidth &&
                td.Height == m_gbHeight &&
                IsBgraFormat(td.Format)) {
                targetOk = true;
                targetW = td.Width;
                targetH = td.Height;
            }
        }
    }
    rtvRes->Release();
    if (!targetOk) {
        rtv0->Release();
        return false;
    }

    // PS t0 must be g_hierarchicalZMap (R32_FLOAT, G-buffer size); cb1 (PerFrame) and cb2 (PerView) bound.
    ID3D11ShaderResourceView* hizSrv = nullptr;
    ctx->PSGetShaderResources(0, 1, &hizSrv);
    bool hizOk = false;
    if (hizSrv) {
        D3D11_SHADER_RESOURCE_VIEW_DESC hizDesc = {};
        hizSrv->GetDesc(&hizDesc);
        if (hizDesc.ViewDimension == D3D11_SRV_DIMENSION_TEXTURE2D && hizDesc.Format == DXGI_FORMAT_R32_FLOAT) {
            ID3D11Resource* hizRes = nullptr;
            hizSrv->GetResource(&hizRes);
            if (hizRes) {
                D3D11_RESOURCE_DIMENSION dim = D3D11_RESOURCE_DIMENSION_UNKNOWN;
                hizRes->GetType(&dim);
                if (dim == D3D11_RESOURCE_DIMENSION_TEXTURE2D) {
                    D3D11_TEXTURE2D_DESC hd = {};
                    static_cast<ID3D11Texture2D*>(hizRes)->GetDesc(&hd);
                    hizOk = (hd.Width == m_gbWidth && hd.Height == m_gbHeight);
                }
                hizRes->Release();
            }
        }
    }
    ID3D11Buffer* cbs[2] = {};
    ctx->PSGetConstantBuffers(1, 2, cbs);
    if (!hizOk || !cbs[0] || !cbs[1]) {
        SafeRelease(hizSrv);
        SafeRelease(cbs[0]);
        SafeRelease(cbs[1]);
        rtv0->Release();
        return false;
    }

    uint32_t obbCount = 0;
    OwnTankObb obbs[3] = {};
    const ShmState state = ReadShm(UnixNowMs(), &obbCount, obbs);
    if (static_cast<int>(state) != m_loggedState) {
        m_loggedState = static_cast<int>(state);
        static const char* const kNames[] = {"fallback", "skip (no own tank)", "OBB", "replay"};
        ProxyLog(1, "Own-Tank SSS mode=%s (%ux%u)", kNames[m_loggedState], targetW, targetH);
    }
    if (state != ShmState::Replay && (m_replayBoundsBuf || m_replayBuffersFailed)) {
        ReleaseReplayBuffers();
    }
    if (state == ShmState::Skip || !EnsurePipeline(device) || !EnsureGBufferSrvs(device)) {
        SafeRelease(hizSrv);
        SafeRelease(cbs[0]);
        SafeRelease(cbs[1]);
        rtv0->Release();
        return false;
    }

    m_snapRtv = rtv0;
    m_snapHiz = hizSrv;
    m_snapCbs[0] = cbs[0];
    m_snapCbs[1] = cbs[1];
    m_snapWidth = targetW;
    m_snapHeight = targetH;
    m_snapState = state;
    m_snapObbCount = obbCount;  // 0 unless UseObb
    memcpy(m_snapObbs, obbs, sizeof(m_snapObbs));
    return true;
}

void Pass::Flush(ID3D11DeviceContext* ctx) {
    if (!m_snapRtv || !m_ps || !m_gb0Srv || !m_gb1Srv) {
        ReleaseSnapshot();
        return;
    }
    // The target must still be bound alone (it is, unless state changed behind the wrapper).
    ID3D11RenderTargetView* rtvs[2] = {};
    ID3D11DepthStencilView* dsv = nullptr;
    ctx->OMGetRenderTargets(2, rtvs, &dsv);
    const bool sameTarget = (rtvs[0] == m_snapRtv && rtvs[1] == nullptr);
    SafeRelease(rtvs[0]);
    SafeRelease(rtvs[1]);
    SafeRelease(dsv);
    if (!sameTarget) {
        ReleaseSnapshot();
        return;
    }

    const bool isReplay = (m_snapState == ShmState::Replay);
    const UINT tilesX = (m_snapWidth + 15u) / 16u;
    const UINT tilesY = (m_snapHeight + 15u) / 16u;
    if (isReplay) {
        ID3D11Device* device = nullptr;
        ctx->GetDevice(&device);
        const bool ok = device && EnsureReplayBuffers(device, tilesX, tilesY);
        SafeRelease(device);
        if (!ok) {
            ReleaseSnapshot();
            return;
        }
    }

    SssCbData cbData = {};
    cbData.screen[0] = static_cast<float>(m_snapWidth);
    cbData.screen[1] = static_cast<float>(m_snapHeight);
    cbData.screen[2] = 1.0f / static_cast<float>(m_snapWidth);
    cbData.screen[3] = 1.0f / static_cast<float>(m_snapHeight);
    cbData.cfg[0] = m_snapState == ShmState::UseObb ? 1u : 0u;
    cbData.cfg[1] = m_snapObbCount;
    cbData.cfg[2] = tilesX;
    cbData.cfg[3] = tilesY;
    memcpy(cbData.obbs, m_snapObbs, sizeof(cbData.obbs));

    D3D11_MAPPED_SUBRESOURCE mapped = {};
    if (FAILED(ctx->Map(m_cb, 0, D3D11_MAP_WRITE_DISCARD, 0, &mapped))) {
        ReleaseSnapshot();
        return;
    }
    memcpy(mapped.pData, &cbData, sizeof(cbData));
    ctx->Unmap(m_cb, 0);

    // Save every D3D11 state we modify so the game's pipeline is restored identically.
    ID3D11InputLayout* layout = nullptr;
    D3D11_PRIMITIVE_TOPOLOGY topology = D3D11_PRIMITIVE_TOPOLOGY_UNDEFINED;
    ID3D11VertexShader* vs = nullptr;
    ID3D11HullShader* hs = nullptr;
    ID3D11DomainShader* ds = nullptr;
    ID3D11GeometryShader* gs = nullptr;
    ID3D11PixelShader* ps = nullptr;
    ID3D11ShaderResourceView* savedSrvs[6] = {};
    ID3D11ShaderResourceView* savedVsSrv = nullptr;  // t3, replays only
    ID3D11Buffer* savedCbs[3] = {};
    ID3D11Buffer* savedVsCbs[3] = {};
    ID3D11BlendState* blend = nullptr;
    FLOAT blendFactor[4] = {};
    UINT sampleMask = 0;
    ID3D11DepthStencilState* depth = nullptr;
    UINT stencilRef = 0;
    ID3D11RasterizerState* raster = nullptr;
    UINT numViewports = D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE;
    D3D11_VIEWPORT savedViewports[D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE];

    ID3D11ComputeShader* savedCs = nullptr;
    ID3D11Buffer* savedCsCbs[3] = {};
    ID3D11ShaderResourceView* savedCsSrvs[2] = {};
    ID3D11UnorderedAccessView* savedCsUavs[2] = {};

    const UINT numPsSrvs = isReplay ? 6u : 3u;
    ctx->IAGetInputLayout(&layout);
    ctx->IAGetPrimitiveTopology(&topology);
    ctx->VSGetShader(&vs, nullptr, nullptr);
    ctx->VSGetConstantBuffers(0, 3, savedVsCbs);
    ctx->HSGetShader(&hs, nullptr, nullptr);
    ctx->DSGetShader(&ds, nullptr, nullptr);
    ctx->GSGetShader(&gs, nullptr, nullptr);
    ctx->PSGetShader(&ps, nullptr, nullptr);
    ctx->PSGetShaderResources(0, numPsSrvs, savedSrvs);
    ctx->PSGetConstantBuffers(0, 3, savedCbs);
    ctx->OMGetBlendState(&blend, blendFactor, &sampleMask);
    ctx->OMGetDepthStencilState(&depth, &stencilRef);
    ctx->RSGetState(&raster);
    ctx->RSGetViewports(&numViewports, savedViewports);

    ID3D11Buffer* cbs[3] = {m_cb, m_snapCbs[0], m_snapCbs[1]};
    ID3D11ShaderResourceView* srvs[6] = {
        m_snapHiz, m_gb0Srv, m_gb1Srv, m_replayBoundsSrv, m_replayTank2x2Srv, m_replayTank32Srv
    };
    ID3D11ShaderResourceView* noSrvs[6] = {};

    if (isReplay) {
        const UINT keep[2] = {~0u, ~0u};
        ID3D11UnorderedAccessView* noUavs[2] = {};
        ID3D11UnorderedAccessView* cs1Uavs[2] = {m_replayBoundsUav, m_replayTankRawUav};
        ID3D11UnorderedAccessView* cs2Uavs[2] = {m_replayTank2x2Uav, m_replayTank32Uav};

        ctx->CSGetShader(&savedCs, nullptr, nullptr);
        ctx->CSGetConstantBuffers(0, 3, savedCsCbs);
        ctx->CSGetShaderResources(0, 2, savedCsSrvs);
        ctx->CSGetUnorderedAccessViews(0, 2, savedCsUavs);

        ctx->VSGetShaderResources(3, 1, &savedVsSrv);
        ctx->VSSetShaderResources(3, 1, noSrvs);
        ctx->PSSetShaderResources(3, 3, noSrvs);
        ctx->CopyResource(m_replayBoundsBuf, m_replayBoundsInit);
        ctx->CSSetShader(m_replayTilesCs, nullptr, 0);
        ctx->CSSetConstantBuffers(0, 3, cbs);
        ctx->CSSetShaderResources(0, 2, srvs);
        ctx->CSSetUnorderedAccessViews(0, 2, cs1Uavs, keep);
        ctx->Dispatch(tilesX, tilesY, 1);
        ctx->CSSetUnorderedAccessViews(0, 2, noUavs, keep);

        ctx->CSSetShader(m_replayDilateCs, nullptr, 0);
        ctx->CSSetShaderResources(0, 1, &m_replayTankRawSrv);
        ctx->CSSetUnorderedAccessViews(0, 2, cs2Uavs, keep);
        ctx->Dispatch((tilesX + 7u) / 8u, (tilesY + 7u) / 8u, 1);
        ctx->CSSetUnorderedAccessViews(0, 2, noUavs, keep);
        ctx->CSSetShaderResources(0, 2, noSrvs);
    }

    const D3D11_VIEWPORT whole = {
        0.0f, 0.0f, static_cast<float>(m_snapWidth), static_cast<float>(m_snapHeight), 0.0f, 1.0f
    };

    ctx->IASetInputLayout(nullptr);
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLESTRIP);
    ctx->VSSetShader(m_vs, nullptr, 0);
    ctx->VSSetConstantBuffers(0, 3, cbs);
    ctx->HSSetShader(nullptr, nullptr, 0);
    ctx->DSSetShader(nullptr, nullptr, 0);
    ctx->GSSetShader(nullptr, nullptr, 0);
    ctx->PSSetShader(isReplay ? m_replayPs : m_ps, nullptr, 0);
    ctx->PSSetShaderResources(0, numPsSrvs, srvs);
    ctx->PSSetConstantBuffers(0, 3, cbs);
    ctx->OMSetBlendState(m_blendMaxR, nullptr, 0xffffffffu);
    ctx->OMSetDepthStencilState(m_noDepth, 0);
    ctx->RSSetState(nullptr);
    ctx->RSSetViewports(1, &whole);
    if (isReplay) {
        const UINT blocks = m_replayBlocks ? ((tilesX + 1u) / 2u) * ((tilesY + 1u) / 2u) : 1u;
        ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        ctx->VSSetShader(m_replayVs, nullptr, 0);
        ctx->VSSetShaderResources(3, 1, &m_replayBoundsSrv);
        ctx->Draw(6u * blocks, 0);
        ctx->VSSetShaderResources(3, 1, &savedVsSrv);
        SafeRelease(savedVsSrv);
    } else {
        ctx->Draw(4, 0);
    }

    if (isReplay) {
        const UINT keep[2] = {~0u, ~0u};
        ctx->PSSetShaderResources(3, 3, noSrvs);
        ctx->CSSetShader(savedCs, nullptr, 0);
        ctx->CSSetConstantBuffers(0, 3, savedCsCbs);
        ctx->CSSetShaderResources(0, 2, savedCsSrvs);
        ctx->CSSetUnorderedAccessViews(0, 2, savedCsUavs, keep);
        SafeRelease(savedCs);
        for (int i = 0; i < 3; ++i) SafeRelease(savedCsCbs[i]);
        for (int i = 0; i < 2; ++i) {
            SafeRelease(savedCsSrvs[i]);
            SafeRelease(savedCsUavs[i]);
        }
    }

    ctx->IASetInputLayout(layout);
    ctx->IASetPrimitiveTopology(topology);
    ctx->VSSetShader(vs, nullptr, 0);
    ctx->VSSetConstantBuffers(0, 3, savedVsCbs);
    ctx->HSSetShader(hs, nullptr, 0);
    ctx->DSSetShader(ds, nullptr, 0);
    ctx->GSSetShader(gs, nullptr, 0);
    ctx->PSSetShader(ps, nullptr, 0);
    ctx->PSSetShaderResources(0, numPsSrvs, savedSrvs);
    ctx->PSSetConstantBuffers(0, 3, savedCbs);
    ctx->OMSetBlendState(blend, blendFactor, sampleMask);
    ctx->OMSetDepthStencilState(depth, stencilRef);
    ctx->RSSetState(raster);
    ctx->RSSetViewports(numViewports, savedViewports);

    SafeRelease(layout);
    SafeRelease(vs);
    SafeRelease(hs);
    SafeRelease(ds);
    SafeRelease(gs);
    SafeRelease(ps);
    for (UINT i = 0; i < numPsSrvs; ++i) {
        SafeRelease(savedSrvs[i]);
    }
    for (int i = 0; i < 3; ++i) {
        SafeRelease(savedCbs[i]);
        SafeRelease(savedVsCbs[i]);
    }
    SafeRelease(blend);
    SafeRelease(depth);
    SafeRelease(raster);
    ReleaseSnapshot();
}

void Pass::ReleaseSnapshot() {
    SafeRelease(m_snapRtv);
    SafeRelease(m_snapHiz);
    SafeRelease(m_snapCbs[0]);
    SafeRelease(m_snapCbs[1]);
}

void Pass::ReleaseBorrowedTargets() {
    // The replay buffers stay: they are the pass's own, and this runs at the end of every frame.
    ReleaseSnapshot();
    SafeRelease(m_gb0Srv);
    SafeRelease(m_gb1Srv);
    SafeRelease(m_gb0);
    SafeRelease(m_gb1);
    m_lastGb0View = nullptr;
    m_lastGb1View = nullptr;
    m_gbWidth = 0;
    m_gbHeight = 0;
}

void Pass::Release() {
    if (m_shmView) {
        UnmapViewOfFile(const_cast<uint8_t*>(m_shmView));
        m_shmView = nullptr;
    }
    if (m_shmHandle) {
        CloseHandle(m_shmHandle);
        m_shmHandle = nullptr;
    }
    SafeRelease(m_vs);
    SafeRelease(m_ps);
    SafeRelease(m_replayPs);
    SafeRelease(m_replayVs);
    SafeRelease(m_replayTilesCs);
    SafeRelease(m_replayDilateCs);
    SafeRelease(m_cb);
    SafeRelease(m_blendMaxR);
    SafeRelease(m_noDepth);
    ReleaseReplayBuffers();
    ReleaseBorrowedTargets();
}

}  // namespace own_tank_sss
