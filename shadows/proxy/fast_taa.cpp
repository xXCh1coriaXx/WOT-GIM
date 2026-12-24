#include "fast_taa.h"
#include "config.h"
#include "shader_override.h"
#include "fast_taa_dxbc.h"  // made by build_proxy.py from fast_taa.hlsl

#include <string.h>

namespace fast_taa {
namespace {

// FNV-1a 64 of RDEF + ISGN + OSGN of anti_aliasing/taa.10 and .11 (identical stages), EU 2.4.2.2.
constexpr uint64_t kPreInterface = 0x09afcf5059c90124ull;      // #9
constexpr uint64_t kResolveInterface = 0x8b61dd5f919a9bb1ull;  // #1
constexpr uint64_t kOutputInterface = 0x7fc81f6205649f46ull;   // #10
constexpr uint64_t kParticleInterface = 0x9e852d3bfe2a215cull; // gpu_particles/resolve_oit #4, .10 and .11
constexpr UINT kRevealageSlot = 3;                              // its g_revealage
constexpr ULONGLONG kReportMs = 30000;

constexpr float kGameJitter[4][2] = {{-0.125f, -0.375f}, {0.375f, -0.125f}, {0.125f, 0.375f}, {-0.375f, 0.125f}};
constexpr float kJitterShift[4][2] = {
    {-0.09375f, -0.03125f}, {0.03125f, -0.09375f}, {0.09375f, 0.03125f}, {-0.03125f, 0.09375f}};

constexpr GUID kIID_IDXGIDevice = {0x54ec77fa, 0x1377, 0x44e6, {0x8c, 0x32, 0x88, 0xfd, 0x5f, 0x44, 0xc8, 0x4c}};
constexpr UINT kNvidia = 0x10de;

template <typename T>
void SafeRelease(T*& p) {
    if (p) {
        p->Release();
        p = nullptr;
    }
}

uint32_t Read32(const uint8_t* p) {
    uint32_t v;
    memcpy(&v, p, 4);
    return v;
}

// Size of the 2D texture behind a view, or false for anything else.
bool ViewSize(ID3D11View* view, UINT* width, UINT* height) {
    if (!view) return false;
    ID3D11Resource* resource = nullptr;
    view->GetResource(&resource);
    if (!resource) return false;
    D3D11_RESOURCE_DIMENSION dimension = D3D11_RESOURCE_DIMENSION_UNKNOWN;
    resource->GetType(&dimension);
    bool ok = dimension == D3D11_RESOURCE_DIMENSION_TEXTURE2D;
    if (ok) {
        D3D11_TEXTURE2D_DESC desc;
        static_cast<ID3D11Texture2D*>(resource)->GetDesc(&desc);
        ok = desc.SampleDesc.Count == 1 && desc.ArraySize == 1;
        *width = desc.Width;
        *height = desc.Height;
    }
    resource->Release();
    return ok;
}

void StoreJitterPair(float* dst, float x, float y) {
    LONG64 packed = 0;
    const float pair[2] = {x, y};
    memcpy(&packed, pair, sizeof(packed));
    InterlockedExchange64(reinterpret_cast<volatile LONG64*>(dst), packed);
}

}  // namespace

Stage IdentifyShader(const void* bytecode, SIZE_T length) {
    const uint8_t* p = static_cast<const uint8_t*>(bytecode);
    if (!p || length < 32 || memcmp(p, "DXBC", 4) != 0) return Stage::None;
    const uint32_t count = Read32(p + 28);
    if (count > 64 || 32 + 4ull * count > length) return Stage::None;
    static const char kNames[3][5] = {"RDEF", "ISGN", "OSGN"};
    const uint8_t* chunk[3] = {};
    uint32_t size[3] = {};
    for (uint32_t i = 0; i < count; ++i) {
        const uint32_t offset = Read32(p + 32 + 4 * i);
        if (offset + 8ull > length) return Stage::None;
        const uint32_t bytes = Read32(p + offset + 4);
        if (offset + 8ull + bytes > length) return Stage::None;
        for (int k = 0; k < 3; ++k) {
            if (memcmp(p + offset, kNames[k], 4) == 0) {
                chunk[k] = p + offset + 8;
                size[k] = bytes;
            }
        }
    }
    uint64_t h = 0xcbf29ce484222325ull;
    for (int k = 0; k < 3; ++k) {
        if (!chunk[k]) return Stage::None;
        for (uint32_t i = 0; i < size[k]; ++i) {
            h ^= chunk[k][i];
            h *= 0x100000001b3ull;
        }
    }
    return h == kPreInterface ? Stage::Pre : h == kResolveInterface ? Stage::Resolve
         : h == kOutputInterface ? Stage::Output : h == kParticleInterface ? Stage::Particles : Stage::None;
}

void Pass::Disable(const char* reason) {
    m_failed = true;
    ProxyLog(1, "Fast TAA off, the game's TAA runs instead: %s", reason);
    ReleaseFrame();
    ReleaseHistory();
    m_jitter.Restore();
}

void JitterTable::Advance() {
    AcquireSRWLockExclusive(&m_lock);
    if (!m_searched) {
        m_searched = true;
        auto* base = reinterpret_cast<uint8_t*>(GetModuleHandleW(nullptr));
        const auto* nt = reinterpret_cast<const IMAGE_NT_HEADERS*>(
            base + reinterpret_cast<const IMAGE_DOS_HEADER*>(base)->e_lfanew);
        const IMAGE_SECTION_HEADER* section = IMAGE_FIRST_SECTION(nt);
        int found = 0;
        for (WORD i = 0; i < nt->FileHeader.NumberOfSections; ++i, ++section) {
            const DWORD want = IMAGE_SCN_MEM_READ | IMAGE_SCN_MEM_WRITE;
            if ((section->Characteristics & (want | IMAGE_SCN_MEM_EXECUTE)) != want) continue;
            uint8_t* p = base + section->VirtualAddress;
            uint8_t* const end = p + section->Misc.VirtualSize;
            MEMORY_BASIC_INFORMATION page;
            for (; p < end && VirtualQuery(p, &page, sizeof(page));
                 p = static_cast<uint8_t*>(page.BaseAddress) + page.RegionSize) {
                if (page.State != MEM_COMMIT || (page.Protect != PAGE_READWRITE && page.Protect != PAGE_WRITECOPY)) continue;
                uint8_t* last = static_cast<uint8_t*>(page.BaseAddress) + page.RegionSize;
                if (last > end) last = end;
                for (uint8_t* q = p; q + sizeof(kGameJitter) <= last; q += 8) {
                    if (Read32(q) == 0xbe000000u && !memcmp(q, kGameJitter, sizeof(kGameJitter))) {
                        m_table = reinterpret_cast<float*>(q);
                        ++found;
                    }
                }
            }
        }
        if (found != 1 || (reinterpret_cast<uintptr_t>(m_table) & 7u) != 0) m_table = nullptr;
        ProxyLog(1, "TAA jitter: %d positions (table found %d times)", m_table ? 16 : 4, found);
    }
    if (m_table) {
        // Any four frames in a row use every entry once, so a shift per four frames reaches all 16 whatever the phase.
        // Atomic 64-bit stores prevent torn (old_x, new_y) reads by the game thread.
        const float* shift = kJitterShift[(m_frame++ / 4) % 4];
        for (int i = 0; i < 4; ++i) {
            StoreJitterPair(m_table + 2 * i, kGameJitter[i][0] + shift[0], kGameJitter[i][1] + shift[1]);
        }
    }
    ReleaseSRWLockExclusive(&m_lock);
}

void JitterTable::Restore() {
    AcquireSRWLockExclusive(&m_lock);
    if (m_table) {
        for (int i = 0; i < 4; ++i) {
            StoreJitterPair(m_table + 2 * i, kGameJitter[i][0], kGameJitter[i][1]);
        }
    }
    ReleaseSRWLockExclusive(&m_lock);
}

bool Pass::EnsurePipeline(ID3D11Device* device) {
    if (m_linear) return true;  // the last one made
    const float constants[4] = {GetProxyConfig().taaSharpness / 10.0f, 0.0f, 0.0f, 0.0f};
    D3D11_BUFFER_DESC cb = {};
    cb.ByteWidth = sizeof(constants);
    cb.Usage = D3D11_USAGE_IMMUTABLE;
    cb.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
    const D3D11_SUBRESOURCE_DATA data = {constants, 0, 0};
    D3D11_SAMPLER_DESC sampler = {};
    sampler.AddressU = sampler.AddressV = sampler.AddressW = D3D11_TEXTURE_ADDRESS_CLAMP;
    sampler.ComparisonFunc = D3D11_COMPARISON_NEVER;
    sampler.MaxLOD = D3D11_FLOAT32_MAX;
    D3D11_SAMPLER_DESC linear = sampler;
    sampler.Filter = D3D11_FILTER_MIN_MAG_MIP_POINT;
    linear.Filter = D3D11_FILTER_MIN_MAG_MIP_LINEAR;
    if (FAILED(CREATE_PROXY_SHADER(device, CreatePixelShader, kFastTaaResolve, &m_resolvePs)) ||
        FAILED(CREATE_PROXY_SHADER(device, CreatePixelShader, kFastTaaOutput, &m_outputPs)) ||
        FAILED(CREATE_PROXY_SHADER(device, CreateVertexShader, kFastTaaTriangle, &m_triangle)) ||
        FAILED(device->CreateBuffer(&cb, &data, &m_cb)) ||
        FAILED(device->CreateSamplerState(&sampler, &m_point)) ||
        FAILED(device->CreateSamplerState(&linear, &m_linear))) {
        Disable("could not create its shaders");
        return false;
    }
    m_points = true;
    if (!CreatePoints(device)) DropPoints("shaders");
    ProxyLog(1, "Fast TAA ready (%s)", m_points ? "V8" : "V5.5.2");
    return true;
}

// False when the card is unknown: the common shader runs on every card.
static bool IsNvidia(ID3D11Device* device) {
    IDXGIDevice* dxgi = nullptr;
    IDXGIAdapter* adapter = nullptr;
    DXGI_ADAPTER_DESC desc = {};
    const bool found = SUCCEEDED(device->QueryInterface(kIID_IDXGIDevice, reinterpret_cast<void**>(&dxgi))) &&
                       SUCCEEDED(dxgi->GetAdapter(&adapter)) && SUCCEEDED(adapter->GetDesc(&desc));
    SafeRelease(adapter);
    SafeRelease(dxgi);
    return found && desc.VendorId == kNvidia;
}

bool Pass::CreatePoints(ID3D11Device* device) {
    D3D11_BUFFER_DESC desc = {};
    desc.ByteWidth = 5 * 16;
    desc.BindFlags = D3D11_BIND_UNORDERED_ACCESS | D3D11_BIND_SHADER_RESOURCE;
    desc.MiscFlags = D3D11_RESOURCE_MISC_BUFFER_STRUCTURED;
    desc.StructureByteStride = 16;
    const float zeros[20] = {};  // the dither phase counts on from the last frame's
    const D3D11_SUBRESOURCE_DATA data = {zeros, 0, 0};
    D3D11_BUFFER_DESC copy = {};
    copy.ByteWidth = desc.ByteWidth;
    copy.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
    const bool nvidia = IsNvidia(device);
    if (FAILED(CREATE_PROXY_SHADER(device, CreateComputeShader, kFastTaaConstantsCs, &m_constantsCs)) ||
        FAILED(nvidia ? CREATE_PROXY_SHADER(device, CreateComputeShader, kFastTaaResolveNvidiaCs, &m_resolveCs)
                      : CREATE_PROXY_SHADER(device, CreateComputeShader, kFastTaaResolveCs, &m_resolveCs)) ||
        FAILED(CREATE_PROXY_SHADER(device, CreatePixelShader, kFastTaaOutputPoints, &m_pointsPs)) ||
        FAILED(device->CreateBuffer(&desc, &data, &m_constantsBuffer)) ||
        (nvidia && FAILED(device->CreateBuffer(&copy, nullptr, &m_constantsCb)))) {
        return false;
    }
    ProxyLog(1, "Fast TAA V8 shader: %s", nvidia ? "NVIDIA" : "common");
    return SUCCEEDED(device->CreateUnorderedAccessView(m_constantsBuffer, nullptr, &m_constantsUav)) &&
           SUCCEEDED(device->CreateShaderResourceView(m_constantsBuffer, nullptr, &m_constantsSrv));
}

void Pass::DropPoints(const char* reason) {
    m_points = false;
    ReleaseHistory();
    SafeRelease(m_constantsCs);
    SafeRelease(m_resolveCs);
    SafeRelease(m_pointsPs);
    SafeRelease(m_constantsUav);
    SafeRelease(m_constantsSrv);
    SafeRelease(m_constantsBuffer);
    SafeRelease(m_constantsCb);
    ProxyLog(1, "Fast TAA V8 could not create its %s: V5.5.2 runs instead", reason);
}

// #9: hold its state and skip it. Full-screen frames only: a dynamic-resolution frame keeps the game's passes.
bool Pass::DeferPre(ID3D11Device* device, ID3D11DeviceContext* ctx) {
    if (!EnsurePipeline(device)) return false;
    UINT viewports = 1;
    ctx->RSGetViewports(&viewports, &m_viewport);
    ctx->OMGetRenderTargets(1, &m_target, nullptr);
    ctx->PSGetShaderResources(0, 2, m_preSrv);
    ctx->PSGetShader(&m_prePs, nullptr, nullptr);
    ctx->PSGetConstantBuffers(0, 2, m_preCb);
    ctx->PSGetSamplers(0, 2, m_preSampler);
    UINT width = 0, height = 0, targetWidth = 0, targetHeight = 0;
    if (m_preSrv[1] && viewports == 1 && !m_viewport.TopLeftX && !m_viewport.TopLeftY &&
        ViewSize(m_preSrv[0], &width, &height) && ViewSize(m_target, &targetWidth, &targetHeight) &&
        m_viewport.Width == width && m_viewport.Height == height && targetWidth == width && targetHeight == height) {
        return true;
    }
    ReleaseFrame();
    return false;
}

// #9 after all, with the state it had; then everything it touched goes back. The game refills the constant buffers
// between #9 and #1 (same layout, same tone mapper value), so a late #9 reads the newer ones.
void Pass::DrawSkipped(ID3D11DeviceContext* ctx) {
    UINT viewports = D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE, mask = 0, stencilRef = 0;
    D3D11_VIEWPORT viewport[D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE];
    D3D11_PRIMITIVE_TOPOLOGY topology;
    ID3D11VertexShader* vs = nullptr;
    ID3D11PixelShader* ps = nullptr;
    ID3D11SamplerState* samplers[2] = {};
    ID3D11Buffer* cb[2] = {};
    ID3D11ShaderResourceView* srv[8] = {};
    ID3D11RenderTargetView* rtv[D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT] = {};
    ID3D11DepthStencilView* dsv = nullptr;
    ID3D11BlendState* blend = nullptr;
    FLOAT factor[4];
    ID3D11DepthStencilState* depth = nullptr;
    ID3D11RasterizerState* raster = nullptr;
    ctx->RSGetViewports(&viewports, viewport);
    ctx->IAGetPrimitiveTopology(&topology);
    ctx->VSGetShader(&vs, nullptr, nullptr);
    ctx->PSGetShader(&ps, nullptr, nullptr);
    ctx->PSGetSamplers(0, 2, samplers);
    ctx->PSGetConstantBuffers(0, 2, cb);
    ctx->PSGetShaderResources(0, 8, srv);
    ctx->OMGetRenderTargets(D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT, rtv, &dsv);
    ctx->OMGetBlendState(&blend, factor, &mask);
    ctx->OMGetDepthStencilState(&depth, &stencilRef);
    ctx->RSGetState(&raster);

    ID3D11ShaderResourceView* const none[8] = {};
    ctx->PSSetShaderResources(0, 8, none);  // the target may already be bound as #1's input
    ctx->OMSetRenderTargets(1, &m_target, nullptr);
    ctx->RSSetViewports(1, &m_viewport);
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    ctx->VSSetShader(m_triangle, nullptr, 0);
    ctx->PSSetShader(m_prePs, nullptr, 0);
    ctx->PSSetSamplers(0, 2, m_preSampler);
    ctx->PSSetConstantBuffers(0, 2, m_preCb);
    ctx->PSSetShaderResources(0, 2, m_preSrv);
    ctx->OMSetBlendState(nullptr, nullptr, 0xffffffffu);
    ctx->OMSetDepthStencilState(nullptr, 0);
    ctx->RSSetState(nullptr);
    ctx->Draw(3, 0);

    ctx->PSSetShaderResources(0, 2, none);
    ctx->OMSetRenderTargets(D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT, rtv, dsv);
    ctx->RSSetViewports(viewports, viewport);
    ctx->IASetPrimitiveTopology(topology);
    ctx->VSSetShader(vs, nullptr, 0);
    ctx->PSSetShader(ps, nullptr, 0);
    ctx->PSSetSamplers(0, 2, samplers);
    ctx->PSSetConstantBuffers(0, 2, cb);
    ctx->PSSetShaderResources(0, 8, srv);
    ctx->OMSetBlendState(blend, factor, mask);
    ctx->OMSetDepthStencilState(depth, stencilRef);
    ctx->RSSetState(raster);
    SafeRelease(vs);
    SafeRelease(ps);
    for (auto*& s : samplers) SafeRelease(s);
    for (auto*& b : cb) SafeRelease(b);
    for (auto*& v : srv) SafeRelease(v);
    for (auto*& v : rtv) SafeRelease(v);
    SafeRelease(dsv);
    SafeRelease(blend);
    SafeRelease(depth);
    SafeRelease(raster);
    ReleaseFrame();
    if (!m_lateLogged) ProxyLog(1, "Fast TAA: a skipped #9 was drawn after all");
    m_lateLogged = true;
}

// #1 with our shader (V8 dispatches it here, V5.5.2 leaves the draw to the game), if it is bound as expected: t0 = #9's target, t1 history, t2 motion, t3 Hi-Z, b0, b2, b3.
bool Pass::SwapResolve(ID3D11Device* device, ID3D11DeviceContext* ctx) {
    ID3D11ShaderResourceView* srv[4] = {};
    ID3D11Buffer* cb[4] = {};
    ID3D11RenderTargetView* target = nullptr;
    ID3D11Resource *written = nullptr, *read = nullptr;
    D3D11_VIEWPORT viewport = {};
    UINT viewports = 1, width = 0, height = 0;
    ctx->PSGetShaderResources(0, 4, srv);
    ctx->PSGetConstantBuffers(0, 4, cb);
    ctx->OMGetRenderTargets(1, &target, nullptr);
    ctx->RSGetViewports(&viewports, &viewport);
    m_target->GetResource(&written);
    if (srv[0]) srv[0]->GetResource(&read);
    const auto fits = [&](ID3D11View* view) {
        return ViewSize(view, &width, &height) && width == m_viewport.Width && height == m_viewport.Height;
    };
    bool ok = written && read == written && cb[0] && cb[2] && cb[3] && viewports == 1 && !viewport.TopLeftX && !viewport.TopLeftY &&
              viewport.Width == m_viewport.Width && viewport.Height == m_viewport.Height && fits(target) &&
              fits(srv[1]) && fits(srv[2]) && fits(srv[3]);
    if (ok) {  // the history's alpha must hold the sample count
        D3D11_RENDER_TARGET_VIEW_DESC desc;
        target->GetDesc(&desc);
        ok = desc.Format == DXGI_FORMAT_R16G16B16A16_FLOAT || desc.Format == DXGI_FORMAT_R32G32B32A32_FLOAT;
    }
    SafeRelease(written);
    SafeRelease(read);
    SafeRelease(target);
    ok = ok && EnsureHistory(device, width, height);
    if (ok && m_points) DispatchResolve(ctx, srv[2], srv[3], cb);
    for (auto*& v : srv) SafeRelease(v);
    for (auto*& b : cb) SafeRelease(b);
    if (!ok || m_points) return ok;

    ctx->OMGetRenderTargets(1, &m_savedTarget, &m_savedDsv);
    ctx->OMGetBlendState(&m_savedBlend, m_savedFactor, &m_savedMask);
    ctx->PSGetShader(&m_savedPs, nullptr, nullptr);
    ctx->PSGetShaderResources(0, 1, &m_savedSrv[0]);
    ctx->PSGetShaderResources(5, 3, &m_savedSrv[1]);
    ctx->PSGetSamplers(0, 1, &m_savedSampler[0]);
    ctx->PSGetSamplers(2, 1, &m_savedSampler[1]);
    ID3D11ShaderResourceView* const extra[3] = {m_preSrv[1], m_particles, m_historyValid ? m_historySrv[m_historyLast][kDepth] : nullptr};
    ID3D11RenderTargetView* const targets[2] = {m_savedTarget, m_depthRtv[1 - m_historyLast]};
    ctx->OMSetRenderTargets(2, targets, m_savedDsv);
    ctx->OMSetBlendState(nullptr, nullptr, 0xffffffffu);
    ctx->PSSetShader(m_resolvePs, nullptr, 0);
    ctx->PSSetShaderResources(0, 1, &m_preSrv[0]);
    ctx->PSSetShaderResources(5, 3, extra);
    ctx->PSSetSamplers(0, 1, &m_point);
    ctx->PSSetSamplers(2, 1, &m_linear);
    m_swapped = Stage::Resolve;
    return true;
}

// V8's #1. Uses the compute stage only and puts its state back; the pixel stage and the targets stay as the game bound them.
void Pass::DispatchResolve(ID3D11DeviceContext* ctx, ID3D11ShaderResourceView* velocity, ID3D11ShaderResourceView* hiZ,
                           ID3D11Buffer* const (&cb)[4]) {
    constexpr UINT kSrvs = 10, kUavs = 3, kSamplers = 3;
    ID3D11ComputeShader* savedCs = nullptr;
    ID3D11ClassInstance* savedClass[D3D11_SHADER_MAX_INTERFACES] = {};
    UINT savedClasses = D3D11_SHADER_MAX_INTERFACES;
    ID3D11ShaderResourceView* savedSrv[kSrvs] = {};
    ID3D11UnorderedAccessView* savedUav[kUavs] = {};
    ID3D11Buffer* savedCb[4] = {};
    ID3D11SamplerState* savedSampler[kSamplers] = {};
    ctx->CSGetShader(&savedCs, savedClass, &savedClasses);
    ctx->CSGetShaderResources(0, kSrvs, savedSrv);
    ctx->CSGetUnorderedAccessViews(0, kUavs, savedUav);
    ctx->CSGetConstantBuffers(0, 4, savedCb);
    ctx->CSGetSamplers(0, kSamplers, savedSampler);

    ID3D11ShaderResourceView* const* const last = m_historySrv[m_historyLast];
    ID3D11UnorderedAccessView* const* const next = m_historyUav[1 - m_historyLast];
    const bool valid = m_historyValid;
    ID3D11ShaderResourceView* const srv[kSrvs] = {
        m_preSrv[0], valid ? last[kHue] : nullptr, velocity, hiZ, nullptr, m_preSrv[1], m_particles,
        valid ? last[kDepth] : nullptr, valid ? last[kPoints] : nullptr, nullptr};
    ID3D11SamplerState* const samplers[kSamplers] = {m_point, nullptr, m_linear};
    ID3D11UnorderedAccessView* const constants[kUavs] = {m_constantsUav, nullptr, nullptr};
    ID3D11UnorderedAccessView* const none[kUavs] = {};
    const UINT keep[kUavs] = {~0u, ~0u, ~0u};
    ctx->CSSetUnorderedAccessViews(0, kUavs, constants, keep);
    ctx->CSSetShaderResources(0, kSrvs, srv);
    ctx->CSSetConstantBuffers(0, 4, cb);
    ctx->CSSetSamplers(0, kSamplers, samplers);
    ctx->CSSetShader(m_constantsCs, nullptr, 0);
    ctx->Dispatch(1, 1, 1);
    ctx->CSSetUnorderedAccessViews(0, kUavs, next, keep);  // unbinds the constants, so that they can be read
    if (m_constantsCb) {
        ctx->CopyResource(m_constantsCb, m_constantsBuffer);
        ctx->CSSetConstantBuffers(1, 1, &m_constantsCb);  // the game's b1 is not used here
    } else {
        ctx->CSSetShaderResources(9, 1, &m_constantsSrv);
    }
    ctx->CSSetShader(m_resolveCs, nullptr, 0);
    ctx->Dispatch((m_historyWidth + 7) / 8, (m_historyHeight + 7) / 8, 1);

    ctx->CSSetUnorderedAccessViews(0, kUavs, none, keep);  // #10 reads them
    ctx->CSSetShaderResources(0, kSrvs, savedSrv);
    ctx->CSSetUnorderedAccessViews(0, kUavs, savedUav, keep);
    ctx->CSSetConstantBuffers(0, 4, savedCb);
    ctx->CSSetSamplers(0, kSamplers, savedSampler);
    ctx->CSSetShader(savedCs, savedClass, savedClasses);
    SafeRelease(savedCs);
    for (UINT i = 0; i < savedClasses; ++i) SafeRelease(savedClass[i]);
    for (auto*& v : savedSrv) SafeRelease(v);
    for (auto*& v : savedUav) SafeRelease(v);
    for (auto*& b : savedCb) SafeRelease(b);
    for (auto*& p : savedSampler) SafeRelease(p);
}

void Pass::FinishResolve() {
    m_historyLast = 1 - m_historyLast;
    m_historyValid = true;
    ReleaseFrame();
    SafeRelease(m_particles);
    m_resolved = true;
    if (GetProxyConfig().taaJitter16) m_jitter.Advance();
}

bool Pass::EnsureHistory(ID3D11Device* device, UINT width, UINT height) {
    if (m_historySrv[1][kDepth] && m_historyWidth == width && m_historyHeight == height) return true;
    ReleaseHistory();
    m_historyWidth = width;
    m_historyHeight = height;
    bool ok = CreateHistory(device);
    if (!ok && m_points) {
        DropPoints("textures");
        ok = CreateHistory(device);
    }
    if (ok) ProxyLog(1, "Fast TAA: %s history %ux%u", m_points ? "point" : "depth", width, height);
    else ReleaseHistory();
    return ok;
}

bool Pass::CreateHistory(ID3D11Device* device) {
    D3D11_TEXTURE2D_DESC desc = {};
    desc.Width = m_historyWidth;
    desc.Height = m_historyHeight;
    desc.MipLevels = desc.ArraySize = desc.SampleDesc.Count = 1;
    desc.BindFlags = D3D11_BIND_SHADER_RESOURCE | (m_points ? D3D11_BIND_UNORDERED_ACCESS : D3D11_BIND_RENDER_TARGET);
    const DXGI_FORMAT kFormats[kKept] = {DXGI_FORMAT_R10G10B10A2_UNORM, m_points ? DXGI_FORMAT_R16_UINT : DXGI_FORMAT_R16_FLOAT, DXGI_FORMAT_R8G8B8A8_UNORM};
    for (int i = 0; i < 2; ++i) {
        for (int k = 0; k < kKept; ++k) {
            if (!m_points && k != kDepth) continue;
            desc.Format = kFormats[k];
            ID3D11Texture2D* texture = nullptr;
            if (FAILED(device->CreateTexture2D(&desc, nullptr, &texture))) return false;
            const bool ok = SUCCEEDED(m_points ? device->CreateUnorderedAccessView(texture, nullptr, &m_historyUav[i][k])
                                               : device->CreateRenderTargetView(texture, nullptr, &m_depthRtv[i])) &&
                            SUCCEEDED(device->CreateShaderResourceView(texture, nullptr, &m_historySrv[i][k]));
            texture->Release();
            if (!ok) return false;
        }
    }
    return true;
}

void Pass::ReleaseHistory() {
    for (int i = 0; i < 2; ++i) {
        for (int k = 0; k < kKept; ++k) {
            SafeRelease(m_historyUav[i][k]);
            SafeRelease(m_historySrv[i][k]);
        }
        SafeRelease(m_depthRtv[i]);
    }
    m_historyValid = false;
}

bool Pass::BeforeDraw(ID3D11Device* device, ID3D11DeviceContext* ctx, Stage stage) {
    if (stage != Stage::Resolve) Flush(ctx);
    if (stage == Stage::Particles) {  // the particle composite: keep its coverage for this frame's resolve
        SafeRelease(m_particles);
        if (GetProxyConfig().fastTaa && !m_failed) ctx->PSGetShaderResources(kRevealageSlot, 1, &m_particles);
    } else if (stage == Stage::Pre) {
        TimerBegin(device, ctx);
        ReleaseFrame();
        return GetProxyConfig().fastTaa && !m_failed && DeferPre(device, ctx);
    } else if (stage == Stage::Resolve && m_target) {
        if (!SwapResolve(device, ctx)) {
            DrawSkipped(ctx);
            Disable("the resolve pass had other inputs than expected");
        } else if (m_points) {
            FinishResolve();
            return true;
        }
    } else if (stage == Stage::Resolve) {
        m_historyValid = false;  // the game resolves this frame, so ours falls behind
    } else if (stage == Stage::Output && m_resolved) {
        ctx->PSGetShader(&m_savedPs, nullptr, nullptr);
        ctx->PSGetConstantBuffers(4, 1, &m_savedCb);
        ctx->PSSetShader(m_points ? m_pointsPs : m_outputPs, nullptr, 0);
        ctx->PSSetConstantBuffers(4, 1, &m_cb);
        if (m_points) {
            ctx->PSGetShaderResources(0, 1, &m_savedSrv[0]);
            ctx->PSGetShaderResources(8, 2, &m_savedSrv[1]);
            ID3D11ShaderResourceView* const extra[2] = {m_historySrv[m_historyLast][kPoints], m_constantsSrv};
            ctx->PSSetShaderResources(0, 1, &m_historySrv[m_historyLast][kHue]);
            ctx->PSSetShaderResources(8, 2, extra);
        }
        m_swapped = Stage::Output;
    }
    return false;
}

void Pass::AfterDraw(ID3D11DeviceContext* ctx, Stage stage) {
    if (m_swapped != Stage::None) {
        ctx->PSSetShader(m_savedPs, nullptr, 0);
        if (m_swapped == Stage::Resolve) {
            ctx->OMSetRenderTargets(1, &m_savedTarget, m_savedDsv);
            ctx->OMSetBlendState(m_savedBlend, m_savedFactor, m_savedMask);
            ctx->PSSetShaderResources(0, 1, &m_savedSrv[0]);
            ctx->PSSetShaderResources(5, 3, &m_savedSrv[1]);
            ctx->PSSetSamplers(0, 1, &m_savedSampler[0]);
            ctx->PSSetSamplers(2, 1, &m_savedSampler[1]);
            FinishResolve();
        } else {
            ctx->PSSetConstantBuffers(4, 1, &m_savedCb);
            if (m_points) {
                ctx->PSSetShaderResources(0, 1, &m_savedSrv[0]);
                ctx->PSSetShaderResources(8, 2, &m_savedSrv[1]);
            }
            m_resolved = false;
        }
        ReleaseSaved();
    }
    if (stage == Stage::Output) TimerEnd(ctx);
}

void Pass::ReleaseSaved() {
    SafeRelease(m_savedPs);
    SafeRelease(m_savedTarget);
    SafeRelease(m_savedDsv);
    SafeRelease(m_savedBlend);
    for (auto*& v : m_savedSrv) SafeRelease(v);
    for (auto*& s : m_savedSampler) SafeRelease(s);
    SafeRelease(m_savedCb);
    m_swapped = Stage::None;
}

void Pass::TimerBegin(ID3D11Device* device, ID3D11DeviceContext* ctx) {
    TimerCollect(ctx);
    if (m_timerOpen >= 0) {  // the last chain never reached #10: drop that sample
        ctx->End(m_timers[m_timerOpen].disjoint);
        m_timers[m_timerOpen].state = 0;
        m_timerOpen = -1;
    }
    Timer& t = m_timers[m_timerNext];
    if (t.state != 0) return;  // the GPU is still behind: skip this frame's sample
    if (!t.disjoint) {
        D3D11_QUERY_DESC disjoint = {D3D11_QUERY_TIMESTAMP_DISJOINT, 0};
        D3D11_QUERY_DESC stamp = {D3D11_QUERY_TIMESTAMP, 0};
        if (FAILED(device->CreateQuery(&disjoint, &t.disjoint)) || FAILED(device->CreateQuery(&stamp, &t.start)) ||
            FAILED(device->CreateQuery(&stamp, &t.end))) {
            SafeRelease(t.disjoint);
            SafeRelease(t.start);
            SafeRelease(t.end);
            return;
        }
    }
    ctx->Begin(t.disjoint);
    ctx->End(t.start);
    t.state = 1;
    m_timerOpen = m_timerNext;
    m_timerNext = (m_timerNext + 1) % kTimers;
}

void Pass::TimerEnd(ID3D11DeviceContext* ctx) {
    if (m_timerOpen < 0) return;
    Timer& t = m_timers[m_timerOpen];
    ctx->End(t.end);
    ctx->End(t.disjoint);
    t.state = 2;
    m_timerOpen = -1;
}

void Pass::TimerCollect(ID3D11DeviceContext* ctx) {
    for (Timer& t : m_timers) {
        if (t.state != 2) continue;
        D3D11_QUERY_DATA_TIMESTAMP_DISJOINT disjoint;
        UINT64 start = 0, end = 0;
        if (ctx->GetData(t.disjoint, &disjoint, sizeof(disjoint), D3D11_ASYNC_GETDATA_DONOTFLUSH) != S_OK ||
            ctx->GetData(t.start, &start, sizeof(start), D3D11_ASYNC_GETDATA_DONOTFLUSH) != S_OK ||
            ctx->GetData(t.end, &end, sizeof(end), D3D11_ASYNC_GETDATA_DONOTFLUSH) != S_OK) {
            continue;
        }
        t.state = 0;
        if (!disjoint.Disjoint && disjoint.Frequency && end >= start) {
            m_timeSum += static_cast<double>(end - start) * 1000.0 / static_cast<double>(disjoint.Frequency);
            ++m_timeCount;
        }
    }
    const ULONGLONG now = GetTickCount64();
    if (!m_nextReportMs) m_nextReportMs = now + kReportMs;
    if (now >= m_nextReportMs && m_timeCount) {
        const bool fast = GetProxyConfig().fastTaa && !m_failed;
        ProxyLog(1, "TAA GPU time (%s): %.3f ms average over %u frames", fast ? "fast" : "game",
                 m_timeSum / m_timeCount, m_timeCount);
        m_timeSum = 0.0;
        m_timeCount = 0;
        m_nextReportMs = now + kReportMs;
    }
}

void Pass::ReleaseFrame() {
    SafeRelease(m_target);
    SafeRelease(m_prePs);
    for (int i = 0; i < 2; ++i) {
        SafeRelease(m_preSrv[i]);
        SafeRelease(m_preCb[i]);
        SafeRelease(m_preSampler[i]);
    }
    m_resolved = false;
}

void Pass::Release() {
    m_jitter.Restore();
    ReleaseFrame();
    ReleaseSaved();
    ReleaseHistory();
    SafeRelease(m_particles);
    for (Timer& t : m_timers) {
        SafeRelease(t.disjoint);
        SafeRelease(t.start);
        SafeRelease(t.end);
        t.state = 0;
    }
    m_timerOpen = -1;
    SafeRelease(m_resolvePs);
    SafeRelease(m_outputPs);
    SafeRelease(m_constantsCs);
    SafeRelease(m_resolveCs);
    SafeRelease(m_pointsPs);
    SafeRelease(m_constantsUav);
    SafeRelease(m_constantsSrv);
    SafeRelease(m_constantsBuffer);
    SafeRelease(m_constantsCb);
    SafeRelease(m_triangle);
    SafeRelease(m_cb);
    SafeRelease(m_point);
    SafeRelease(m_linear);
}

void StoreJitterPair(float* dst, float x, float y) {
    LONG64 packed = 0;
    const float pair[2] = {x, y};
    memcpy(&packed, pair, sizeof(packed));
    InterlockedExchange64(reinterpret_cast<volatile LONG64*>(dst), packed);
}

}  // namespace fast_taa
