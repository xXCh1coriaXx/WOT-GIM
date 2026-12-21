#include "ssr_v2.h"
#include "config.h"
#include "shader_override.h"
#include "ssr_v2_dxbc.h"  // made by build_proxy.py from ssr_v2_*.hlsl

#include <string.h>

namespace ssr_v2 {
namespace {

// FNV-1a 64 of RDEF + ISGN + OSGN of std_effects/ssr.10, EU 2.4.2.2.
constexpr uint64_t kTraceInterface = 0xaa354d77a5480db6ull;   // #8 (shared with #6/#7/#9)
constexpr uint64_t kResolveInterface = 0xfbfe3c7214b67e16ull; // #2 (shared with #4)
constexpr ULONGLONG kReportMs = 30000;
// Exact bytecode hash of the R11G11B10 reflection merge in all checked captures.
constexpr uint64_t kWaterMergeShader = 0x193b836ec32053cfull;

template <typename T>
void SafeRelease(T*& p) {
    if (p) { p->Release(); p = nullptr; }
}

uint32_t Read32(const uint8_t* p) {
    uint32_t v;
    memcpy(&v, p, 4);
    return v;
}

bool ViewSize(ID3D11View* view, UINT* width, UINT* height) {
    if (!view) return false;
    ID3D11Resource* resource = nullptr;
    view->GetResource(&resource);
    D3D11_RESOURCE_DIMENSION dim = D3D11_RESOURCE_DIMENSION_UNKNOWN;
    resource->GetType(&dim);
    bool ok = dim == D3D11_RESOURCE_DIMENSION_TEXTURE2D;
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
    if (h == kTraceInterface) return Stage::Trace;
    if (h == kResolveInterface) return Stage::Resolve;
    if (h != 0x943b47afd8b53d02ull || !water_planar::Enabled()) return Stage::None;
    h = 0xcbf29ce484222325ull;
    for (SIZE_T i=0;i<length;++i) {
        h ^= p[i];
        h *= 0x100000001b3ull;
    }
    return h == kWaterMergeShader ? Stage::WaterMerge : Stage::None;
}

void Pass::Disable(const char* reason) {
    m_failed = true;
    ProxyLog(1, "SSR v2 off, falling back to the game's SSR: %s", reason);
}

bool Pass::EnsurePipeline(ID3D11Device* device) {
    if (m_psTrace) return true;
    const bool v3 = GetProxyConfig().ssrV3;
    const void* resolveCode = v3 ? kSsrV3ResolvePs : kSsrV2ResolvePs;
    const SIZE_T resolveLen = v3 ? sizeof(kSsrV3ResolvePs) : sizeof(kSsrV2ResolvePs);
    if (FAILED(CREATE_PROXY_SHADER(device, CreatePixelShader, kSsrV2TracePs, &m_psTrace)) ||
        FAILED(device->CreatePixelShader(resolveCode, resolveLen, nullptr, &m_psResolve)) ||
        FAILED(CREATE_PROXY_SHADER(device, CreateComputeShader, kSsrV2ProjectCs, &m_csProject))) {
        SafeRelease(m_psTrace);
        SafeRelease(m_psResolve);
        SafeRelease(m_csProject);
        Disable("could not create shaders");
        return false;
    }
    ProxyLog(1, "SSR v2 ready (%s)", v3 ? "v3.1" : "v2.7");
    return true;
}

void Pass::ClearHistory() {
    SafeRelease(m_previousDepth.srv);
    SafeRelease(m_previousDepth.texture);
    SafeRelease(m_previousHits.srv);
    SafeRelease(m_previousHits.texture);
    m_historyResources = false;
    m_historyValid = false;
}

bool Pass::EnsureHistory(ID3D11Device* device, UINT width, UINT height) {
    auto create = [&](HistoryTex& tex, DXGI_FORMAT format) {
        D3D11_TEXTURE2D_DESC desc = {};
        desc.Width = width;
        desc.Height = height;
        desc.MipLevels = desc.ArraySize = 1;
        desc.Format = format;
        desc.SampleDesc.Count = 1;
        desc.BindFlags = D3D11_BIND_SHADER_RESOURCE;
        return SUCCEEDED(device->CreateTexture2D(&desc, nullptr, &tex.texture)) &&
               SUCCEEDED(device->CreateShaderResourceView(tex.texture, nullptr, &tex.srv));
    };
    ClearHistory();
    m_historyResources = create(m_previousDepth, DXGI_FORMAT_R32_FLOAT) &&
                         create(m_previousHits, DXGI_FORMAT_R16G16B16A16_FLOAT);
    if (!m_historyResources) ClearHistory();
    return m_historyResources;
}

bool Pass::SaveHistory(ID3D11DeviceContext* ctx, ID3D11ShaderResourceView* hits) {
    if (!m_historyResources || !m_currentDepth || !hits) return false;
    auto copy = [&](ID3D11ShaderResourceView* source, HistoryTex& destination, DXGI_FORMAT format) {
        D3D11_SHADER_RESOURCE_VIEW_DESC view = {};
        source->GetDesc(&view);
        if (view.ViewDimension != D3D11_SRV_DIMENSION_TEXTURE2D ||
            view.Texture2D.MostDetailedMip != 0 || view.Format != format) return false;
        ID3D11Resource* resource = nullptr;
        source->GetResource(&resource);
        if (!resource) return false;
        D3D11_RESOURCE_DIMENSION type = D3D11_RESOURCE_DIMENSION_UNKNOWN;
        resource->GetType(&type);
        bool valid = type == D3D11_RESOURCE_DIMENSION_TEXTURE2D;
        if (valid) {
            D3D11_TEXTURE2D_DESC desc = {};
            static_cast<ID3D11Texture2D*>(resource)->GetDesc(&desc);
            valid = desc.Width == m_width && desc.Height == m_height &&
                    desc.ArraySize == 1 && desc.SampleDesc.Count == 1 &&
                    (desc.Format == format ||
                     (format == DXGI_FORMAT_R32_FLOAT && desc.Format == DXGI_FORMAT_R32_TYPELESS) ||
                     (format == DXGI_FORMAT_R16G16B16A16_FLOAT && desc.Format == DXGI_FORMAT_R16G16B16A16_TYPELESS));
        }
        if (valid) ctx->CopySubresourceRegion(destination.texture, 0, 0, 0, 0, resource, 0, nullptr);
        SafeRelease(resource);
        return valid;
    };
    return copy(m_currentDepth, m_previousDepth, DXGI_FORMAT_R32_FLOAT) &&
           copy(hits, m_previousHits, DXGI_FORMAT_R16G16B16A16_FLOAT);
}

bool Pass::EnsureResources(ID3D11Device* device, ID3D11DeviceContext* ctx, UINT width, UINT height) {
    if (m_nearest.texture && width == m_width && height == m_height) return true;
    auto release = [](UintTex& t) {
        SafeRelease(t.uav);
        SafeRelease(t.srv);
        SafeRelease(t.texture);
    };
    auto create = [device](UintTex& t, UINT w, UINT h) {
        D3D11_TEXTURE2D_DESC d = {};
        d.Width = w;
        d.Height = h;
        d.MipLevels = d.ArraySize = d.SampleDesc.Count = 1;
        d.Format = DXGI_FORMAT_R32_UINT;
        d.BindFlags = D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_UNORDERED_ACCESS;
        return SUCCEEDED(device->CreateTexture2D(&d, nullptr, &t.texture)) &&
               SUCCEEDED(device->CreateShaderResourceView(t.texture, nullptr, &t.srv)) &&
               SUCCEEDED(device->CreateUnorderedAccessView(t.texture, nullptr, &t.uav));
    };
    release(m_nearest);
    release(m_level[0]);
    release(m_level[1]);
    m_width = m_height = 0;
    ClearHistory();
    if (!create(m_nearest, width, height) || !create(m_level[0], 1, 1) || !create(m_level[1], 1, 1)) {
        release(m_nearest);
        release(m_level[0]);
        release(m_level[1]);
        Disable("could not create the planar key textures");
        return false;
    }
    // A fresh level texture reads 0 = no water seen yet: the first frame has no planar reflections.
    const UINT zero[4] = {};
    ctx->ClearUnorderedAccessViewUint(m_level[0].uav, zero);
    ctx->ClearUnorderedAccessViewUint(m_level[1].uav, zero);
    m_width = width;
    m_height = height;
    if (GetProxyConfig().ssrV3 && !EnsureHistory(device, width, height)) {
        ProxyLog(1, "SSR quality: history unavailable, using current-frame resolve");
    }
    ProxyLog(1, "SSR v2 planar keys %ux%u", width, height);
    return true;
}

// ssr_v2_ppr.hlsl over the trace's depth, with the trace's PerFrame (b1), PerScreen (b2) and PerView (b3) constants.
// Every compute binding it touches is put back as the game left it.
bool Pass::Project(ID3D11DeviceContext* ctx, ID3D11ShaderResourceView* depth) {
    ID3D11Buffer* cb[3] = {};
    ctx->PSGetConstantBuffers(1, 3, cb);
    const bool ok = cb[0] && cb[1] && cb[2];
    if (ok) {
        ID3D11ComputeShader* savedCs = nullptr;
        ID3D11Buffer* savedCbs[4] = {};
        ID3D11ShaderResourceView* savedSrvs[2] = {};
        ID3D11UnorderedAccessView* savedUavs[2] = {};
        ctx->CSGetShader(&savedCs, nullptr, nullptr);
        ctx->CSGetConstantBuffers(0, 4, savedCbs);
        ctx->CSGetShaderResources(0, 2, savedSrvs);
        ctx->CSGetUnorderedAccessViews(0, 2, savedUavs);

        const UINT maxKey[4] = {~0u, ~0u, ~0u, ~0u};
        const UINT zero[4] = {};
        ctx->ClearUnorderedAccessViewUint(m_nearest.uav, maxKey);
        ctx->ClearUnorderedAccessViewUint(m_level[m_levelCur ^ 1].uav, zero);
        ID3D11Buffer* cbs[4] = {nullptr, cb[0], cb[1], cb[2]};
        ID3D11ShaderResourceView* srvs[2] = {depth, m_level[m_levelCur].srv};
        ID3D11UnorderedAccessView* uavs[2] = {m_nearest.uav, m_level[m_levelCur ^ 1].uav};
        ctx->CSSetConstantBuffers(0, 4, cbs);
        ctx->CSSetShaderResources(0, 2, srvs);
        ctx->CSSetUnorderedAccessViews(0, 2, uavs, nullptr);
        ctx->CSSetShader(m_csProject, nullptr, 0);
        ctx->Dispatch((m_width + 7) / 8, (m_height + 7) / 8, 1);
        m_levelCur ^= 1;

        // Unbind our UAVs before restoring, so the key texture can be read as t3.
        ID3D11UnorderedAccessView* noUavs[2] = {};
        ctx->CSSetUnorderedAccessViews(0, 2, noUavs, nullptr);
        ctx->CSSetShader(savedCs, nullptr, 0);
        ctx->CSSetConstantBuffers(0, 4, savedCbs);
        ctx->CSSetShaderResources(0, 2, savedSrvs);
        ctx->CSSetUnorderedAccessViews(0, 2, savedUavs, nullptr);
        SafeRelease(savedCs);
        for (ID3D11Buffer*& b : savedCbs) SafeRelease(b);
        for (ID3D11ShaderResourceView*& s : savedSrvs) SafeRelease(s);
        for (ID3D11UnorderedAccessView*& u : savedUavs) SafeRelease(u);
    }
    for (ID3D11Buffer*& b : cb) SafeRelease(b);
    return ok;
}

void Pass::ClearPlanarFrame() {
    m_planarCameraValid = false;
    SafeRelease(m_resolvedPlanar);
    SafeRelease(m_planarDepth);
    SafeRelease(m_planarHits);
}

bool Pass::SavePlanarCamera(ID3D11Device* device, ID3D11DeviceContext* ctx) {
    ID3D11Buffer* sources[3] = {};
    ctx->PSGetConstantBuffers(1,3,sources);
    auto copy = [&](ID3D11Buffer* source, ID3D11Buffer*& destination, UINT minimumBytes) {
        if (!source) return false;
        D3D11_BUFFER_DESC desc={};
        source->GetDesc(&desc);
        if (desc.ByteWidth < minimumBytes) return false;
        if (destination) {
            D3D11_BUFFER_DESC current={};
            destination->GetDesc(&current);
            if (current.ByteWidth != desc.ByteWidth) SafeRelease(destination);
        }
        if (!destination) {
            desc.Usage=D3D11_USAGE_DEFAULT;
            desc.BindFlags=D3D11_BIND_CONSTANT_BUFFER;
            desc.CPUAccessFlags=0;
            desc.MiscFlags=0;
            desc.StructureByteStride=0;
            if (FAILED(device->CreateBuffer(&desc,nullptr,&destination))) return false;
        }
        ctx->CopyResource(destination,source);
        return true;
    };
    const bool ok=copy(sources[0],m_planarFrame,64) && copy(sources[2],m_planarView,1136);
    for (auto*& source:sources) SafeRelease(source);
    return ok;
}

bool Pass::BindWaterMerge(ID3D11Device* device, ID3D11DeviceContext* ctx) {
    if (!m_planarCameraValid || !m_resolvedPlanar || !m_planarDepth || !m_planarHits) return false;
    ID3D11ShaderResourceView* resolved=nullptr;
    ID3D11Resource* res=nullptr;
    ID3D11RenderTargetView* target=nullptr;
    ctx->PSGetShaderResources(0,1,&resolved);
    if (resolved) resolved->GetResource(&res);
    ctx->OMGetRenderTargets(1,&target,nullptr);
    D3D11_RENDER_TARGET_VIEW_DESC desc={};
    if (target) target->GetDesc(&desc);
    UINT w=0,h=0, nv=1;
    D3D11_VIEWPORT viewport={};
    ctx->RSGetViewports(&nv,&viewport);
    const bool matches=res==m_resolvedPlanar && desc.Format==DXGI_FORMAT_R11G11B10_FLOAT &&
        desc.ViewDimension==D3D11_RTV_DIMENSION_TEXTURE2D && desc.Texture2D.MipSlice==0 &&
        ViewSize(target,&w,&h) && w==m_width && h==m_height && nv==1 &&
        viewport.TopLeftX==0 && viewport.TopLeftY==0 && viewport.Width==float(w) && viewport.Height==float(h);
    SafeRelease(target);
    SafeRelease(resolved);
    SafeRelease(res);
    if (!matches) return false;
    if (!m_planarInit) {
        m_planarInit=true;
        m_planar=water_planar::Create(device,ctx);
    }
    if (!m_planar || !water_planar::Render(*m_planar,ctx,w,h,m_planarFrame,m_planarView,m_planarDepth)) return false;
    ctx->PSGetShader(&m_savedPs,nullptr,nullptr);
    ctx->PSGetShaderResources(1,3,m_savedMergeSrvs);
    ctx->PSGetConstantBuffers(1,3,m_savedMergeCbs);
    ID3D11ShaderResourceView* inputs[]={m_planarHits,m_planarDepth,water_planar::Mirror(*m_planar)};
    ID3D11Buffer* constants[]={water_planar::Calibration(*m_planar),m_planarFrame,m_planarView};
    ctx->PSSetShader(water_planar::Merge(*m_planar),nullptr,0);
    ctx->PSSetShaderResources(1,3,inputs);
    ctx->PSSetConstantBuffers(1,3,constants);
    m_swappedMerge=true;
    return true;
}

bool Pass::BeforeDraw(ID3D11Device* device, ID3D11DeviceContext* ctx, Stage stage) {
    if (stage == Stage::WaterMerge) {
        BindWaterMerge(device,ctx);
        return false;
    }
    if (stage == Stage::Trace) {
        TimerBegin(device, ctx);
        // A missing resolve or skipped trace invalidates the previous-frame pair.
        if (m_traceDone) m_historyValid = false;
        m_traceDone = false;
        SafeRelease(m_currentDepth);
        if (water_planar::Enabled()) ClearPlanarFrame();
        if (!GetProxyConfig().ssrV2 || m_failed || !EnsurePipeline(device)) {
            m_historyValid = false;
            return false;
        }

        // The trace maps its render target 1:1 onto the depth grid (and the planar keys): anything else draws stock.
        ID3D11ShaderResourceView* depth = nullptr;
        ID3D11RenderTargetView* target = nullptr;
        ctx->PSGetShaderResources(0, 1, &depth);
        ctx->OMGetRenderTargets(1, &target, nullptr);
        UINT w = 0, h = 0, tw = 0, th = 0;
        bool ok = ViewSize(depth, &w, &h) && ViewSize(target, &tw, &th) && w == tw && h == th;
        if (!ok && !m_sizeWarned) {
            m_sizeWarned = true;
            ProxyLog(1, "SSR v2 skipped: depth %ux%u, target %ux%u (needs equal sizes)", w, h, tw, th);
        }
        ok = ok && EnsureResources(device, ctx, w, h) && Project(ctx, depth);
        SafeRelease(target);
        if (!ok) {
            SafeRelease(depth);
            m_historyValid = false;
            return false;
        }
        m_currentDepth = depth;
        if (water_planar::Enabled()) m_planarCameraValid=SavePlanarCamera(device,ctx);

        ctx->PSGetShader(&m_savedPs, nullptr, nullptr);
        ctx->PSGetShaderResources(3, 1, &m_savedT3);
        ctx->PSSetShader(m_psTrace, nullptr, 0);
        ctx->PSSetShaderResources(3, 1, &m_nearest.srv);
        m_swappedTrace = true;
        m_traceDone = true;
        return false;
    }

    // The v2 resolve reads the v2 trace's water flag, the stock resolve would not: swap only as a pair.
    if (stage == Stage::Resolve && m_traceDone) {
        m_traceDone = false;
        ctx->PSGetShader(&m_savedPs, nullptr, nullptr);
        if (GetProxyConfig().ssrV3) {
            ctx->PSGetShaderResources(3, 3, m_savedResolveSrvs);
            ID3D11ShaderResourceView* inputs[3] = {
                m_historyValid ? m_previousHits.srv : nullptr,
                m_currentDepth,
                m_historyValid ? m_previousDepth.srv : nullptr,
            };
            ctx->PSSetShaderResources(3, 3, inputs);
        }
        ctx->PSSetShader(m_psResolve, nullptr, 0);
        m_swappedResolve = true;
    }
    return false;
}

void Pass::AfterDraw(ID3D11DeviceContext* ctx, Stage stage) {
    if (stage == Stage::WaterMerge) {
        if (m_swappedMerge) {
            ctx->PSSetShader(m_savedPs,nullptr,0);
            ctx->PSSetShaderResources(1,3,m_savedMergeSrvs);
            ctx->PSSetConstantBuffers(1,3,m_savedMergeCbs);
            SafeRelease(m_savedPs);
            for (auto*& srv:m_savedMergeSrvs) SafeRelease(srv);
            for (auto*& cb:m_savedMergeCbs) SafeRelease(cb);
            m_swappedMerge=false;
            ClearPlanarFrame();
        }
        return;
    }
    if (stage == Stage::Trace) {
        if (m_swappedTrace) {
            ctx->PSSetShader(m_savedPs, nullptr, 0);
            ctx->PSSetShaderResources(3, 1, &m_savedT3);
            SafeRelease(m_savedPs);
            SafeRelease(m_savedT3);
            m_swappedTrace = false;
        }
        return;
    }
    if (stage == Stage::Resolve) {
        if (m_swappedResolve) {
            ctx->PSSetShader(m_savedPs, nullptr, 0);
            if (GetProxyConfig().ssrV3) {
                ctx->PSSetShaderResources(3, 3, m_savedResolveSrvs);
                for (auto*& saved : m_savedResolveSrvs) SafeRelease(saved);
                ID3D11ShaderResourceView* hits = nullptr;
                ctx->PSGetShaderResources(0, 1, &hits);
                m_historyValid = SaveHistory(ctx, hits);
                if (m_planarCameraValid && hits) {
                    ID3D11RenderTargetView* resolved = nullptr;
                    ctx->OMGetRenderTargets(1,&resolved,nullptr);
                    if (resolved) {
                        resolved->GetResource(&m_resolvedPlanar);
                        m_planarDepth=m_currentDepth;
                        m_planarDepth->AddRef();
                        m_planarHits=hits;
                        m_planarHits->AddRef();
                    }
                    SafeRelease(resolved);
                }
                SafeRelease(hits);
            } else {
                m_historyValid = false;
            }
            SafeRelease(m_currentDepth);
            SafeRelease(m_savedPs);
            m_swappedResolve = false;
        }
        TimerEnd(ctx);
        TimerCollect(ctx);
    }
}

void Pass::Release() {
    ClearPlanarFrame();
    water_planar::Destroy(m_planar);
    m_planarInit=false;
    SafeRelease(m_planarFrame);
    SafeRelease(m_planarView);
    for (auto*& srv:m_savedMergeSrvs) SafeRelease(srv);
    for (auto*& cb:m_savedMergeCbs) SafeRelease(cb);
    SafeRelease(m_savedPs);
    SafeRelease(m_savedT3);
    for (auto*& saved : m_savedResolveSrvs) SafeRelease(saved);
    SafeRelease(m_currentDepth);
    ClearHistory();
    UintTex* textures[3] = {&m_nearest, &m_level[0], &m_level[1]};
    for (UintTex* t : textures) {
        SafeRelease(t->uav);
        SafeRelease(t->srv);
        SafeRelease(t->texture);
    }
    SafeRelease(m_psTrace);
    SafeRelease(m_psResolve);
    SafeRelease(m_csProject);
    for (Timer& t : m_timers) {
        SafeRelease(t.disjoint);
        SafeRelease(t.start);
        SafeRelease(t.end);
        t.state = 0;
    }
    m_timerOpen = -1;
    m_width = m_height = 0;
    m_swappedTrace = m_swappedResolve = m_traceDone = false;
}

void Pass::TimerBegin(ID3D11Device* device, ID3D11DeviceContext* ctx) {
    if (m_timerOpen >= 0) return;
    Timer& t = m_timers[m_timerNext];
    if (t.state != 0) return;
    if (!t.disjoint) {
        D3D11_QUERY_DESC q = {};
        q.Query = D3D11_QUERY_TIMESTAMP_DISJOINT;
        if (FAILED(device->CreateQuery(&q, &t.disjoint))) return;
        q.Query = D3D11_QUERY_TIMESTAMP;
        if (FAILED(device->CreateQuery(&q, &t.start)) || FAILED(device->CreateQuery(&q, &t.end))) {
            SafeRelease(t.disjoint);
            SafeRelease(t.start);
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
    const ULONGLONG now = GetTickCount64();
    for (Timer& t : m_timers) {
        if (t.state != 2) continue;
        D3D11_QUERY_DATA_TIMESTAMP_DISJOINT dj = {};
        if (ctx->GetData(t.disjoint, &dj, sizeof(dj), D3D11_ASYNC_GETDATA_DONOTFLUSH) != S_OK) continue;
        UINT64 a = 0, b = 0;
        if (ctx->GetData(t.start, &a, sizeof(a), D3D11_ASYNC_GETDATA_DONOTFLUSH) != S_OK ||
            ctx->GetData(t.end, &b, sizeof(b), D3D11_ASYNC_GETDATA_DONOTFLUSH) != S_OK) {
            continue;
        }
        t.state = 0;
        if (!dj.Disjoint && dj.Frequency > 0 && b >= a) {
            m_timeSum += static_cast<double>(b - a) * 1000.0 / static_cast<double>(dj.Frequency);
            ++m_timeCount;
        }
    }
    if (m_timeCount > 0 && now >= m_nextReportMs) {
        ProxyLog(1, "SSR GPU time (%s): %.3f ms avg (%u frames)",
                 GetProxyConfig().ssrV2 && !m_failed ? (GetProxyConfig().ssrV3 ? "SSRv3.1" : "SSRv2.7") : "stock/fxo",
                 m_timeSum / m_timeCount, m_timeCount);
        m_timeSum = 0.0;
        m_timeCount = 0;
        m_nextReportMs = now + kReportMs;
    }
}

}  // namespace ssr_v2
