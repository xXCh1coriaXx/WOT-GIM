#include "trace.h"
#include "config.h"

#include <atomic>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vector>
#include <wchar.h>

namespace {

// {8C1D2F3A-51B7-4E0C-9A2E-6B1377410D5C}: FNV-1a 64 of the creation bytecode.
const GUID kShaderHashGuid = {0x8c1d2f3a, 0x51b7, 0x4e0c, {0x9a, 0x2e, 0x6b, 0x13, 0x77, 0x41, 0x0d, 0x5c}};

constexpr uint32_t kMaxCbShaders = 4096;
constexpr uint32_t kMaxRtDumps = 600;
constexpr uint32_t kMaxSeenPasses = 2048;
constexpr uint64_t kMaxPassDumpBytes = 64ull << 20;  // skips full shadow atlases (dumped once as SRVs)
constexpr uint32_t kMaxDepthDumps = 16;
constexpr uint64_t kMaxDumpBytes = 4ull << 30;
constexpr uint64_t kMaxTextureBytes = 512ull << 20;

bool g_enabled = false;
wchar_t g_traceRoot[MAX_PATH] = {};
SRWLOCK g_shaderLock = SRWLOCK_INIT;
FILE* g_shaderList = nullptr;

// Deferred-context threads only read the capture flag and count deferred draws.
std::atomic<bool> g_capturing{false};
ID3D11DeviceContext* g_captureContext = nullptr;
bool g_keyWasDown = false;
ULONGLONG g_lastPoll = 0;
wchar_t g_triggerFile[MAX_PATH + 1] = {};
bool g_triggerArmed = false;
uint32_t g_drawIndex = 0;
uint32_t g_maxDraws = 8000;
std::atomic<LONG> g_deferredDraws{0};
LONG g_commandLists = 0;
FILE* g_drawLog = nullptr;
wchar_t g_captureDir[MAX_PATH] = {};
uint64_t g_cbShaders[kMaxCbShaders];
uint32_t g_cbShaderCount = 0;
ID3D11Resource* g_depthDumped[kMaxDepthDumps];
uint32_t g_depthDumpCount = 0;
// Every bound RTV (or the DSV when no RTV is bound) is dumped when a segment ends,
// once per (target, first pixel shader) pair.
ID3D11Resource* g_segmentTargets[4] = {};  // AddRef'd while a segment is open
uint64_t g_segmentShader = 0;
struct SeenPass { ID3D11Resource* target; uint64_t shader; };
SeenPass g_seenPasses[kMaxSeenPasses];
uint32_t g_seenPassCount = 0;
uint32_t g_segmentFirstDraw = 0;
uint32_t g_rtDumpCount = 0;
uint64_t g_dumpBytes = 0;
uint64_t g_selectedShader = 0;
bool g_selectedAttempted = false;
bool g_selectedPending = false;

struct GpuSpan {
    ID3D11Query* begin;
    ID3D11Query* end;
};

struct GpuSegment {
    uint32_t firstDraw;
    uint32_t drawCount;
    uint64_t shader;
    UINT rtWidth, rtHeight, dsWidth, dsHeight;
    size_t firstSpan;
    bool queryFailed;
};

ID3D11Device* g_timingDevice = nullptr;
ID3D11Query* g_disjoint = nullptr;
std::vector<GpuSegment> g_gpuSegments;
std::vector<GpuSpan> g_gpuSpans;
bool g_gpuSegmentOpen = false;
bool g_gpuSpanOpen = false;
ID3D11RenderTargetView* g_gpuRT0 = nullptr;
ID3D11DepthStencilView* g_gpuDSV = nullptr;

uint64_t Fnv1a64(const void* data, SIZE_T length) {
    const uint8_t* p = static_cast<const uint8_t*>(data);
    uint64_t h = 0xcbf29ce484222325ull;
    for (SIZE_T i = 0; i < length; ++i) {
        h ^= p[i];
        h *= 0x100000001b3ull;
    }
    return h;
}

uint32_t BytesPerPixel(DXGI_FORMAT f) {
    switch (f) {
        case DXGI_FORMAT_R32G32B32A32_TYPELESS: case DXGI_FORMAT_R32G32B32A32_FLOAT:
            return 16;
        case DXGI_FORMAT_R16G16B16A16_TYPELESS: case DXGI_FORMAT_R16G16B16A16_FLOAT:
        case DXGI_FORMAT_R16G16B16A16_UNORM: case DXGI_FORMAT_R32G32_TYPELESS: case DXGI_FORMAT_R32G32_FLOAT:
            return 8;
        case DXGI_FORMAT_R8G8B8A8_TYPELESS: case DXGI_FORMAT_R8G8B8A8_UNORM: case DXGI_FORMAT_R8G8B8A8_UNORM_SRGB:
        case DXGI_FORMAT_B8G8R8A8_TYPELESS: case DXGI_FORMAT_B8G8R8A8_UNORM: case DXGI_FORMAT_B8G8R8A8_UNORM_SRGB:
        case DXGI_FORMAT_R10G10B10A2_TYPELESS: case DXGI_FORMAT_R10G10B10A2_UNORM: case DXGI_FORMAT_R11G11B10_FLOAT:
        case DXGI_FORMAT_R16G16_TYPELESS: case DXGI_FORMAT_R16G16_FLOAT: case DXGI_FORMAT_R16G16_UNORM:
        case DXGI_FORMAT_R32_TYPELESS: case DXGI_FORMAT_R32_FLOAT: case DXGI_FORMAT_D32_FLOAT:
        case DXGI_FORMAT_R32_UINT: case DXGI_FORMAT_R24G8_TYPELESS: case DXGI_FORMAT_D24_UNORM_S8_UINT:
        case DXGI_FORMAT_R24_UNORM_X8_TYPELESS:
            return 4;
        case DXGI_FORMAT_R16_TYPELESS: case DXGI_FORMAT_R16_FLOAT: case DXGI_FORMAT_R16_UNORM:
        case DXGI_FORMAT_D16_UNORM: case DXGI_FORMAT_R8G8_TYPELESS: case DXGI_FORMAT_R8G8_UNORM:
            return 2;
        case DXGI_FORMAT_R8_TYPELESS: case DXGI_FORMAT_R8_UNORM:
            return 1;
        default:
            return 0;
    }
}

DXGI_FORMAT StagingFormat(DXGI_FORMAT f) {
    switch (f) {
        case DXGI_FORMAT_D32_FLOAT: return DXGI_FORMAT_R32_TYPELESS;
        case DXGI_FORMAT_D16_UNORM: return DXGI_FORMAT_R16_TYPELESS;
        case DXGI_FORMAT_D24_UNORM_S8_UINT: return DXGI_FORMAT_R24G8_TYPELESS;
        default: return f;
    }
}

uint64_t ShaderHash(ID3D11DeviceChild* shader) {
    uint64_t hash = 0;
    UINT size = sizeof(hash);
    if (!shader || FAILED(shader->GetPrivateData(kShaderHashGuid, &size, &hash)) || size != sizeof(hash)) {
        return 0;
    }
    return hash;
}

bool TextureDesc(ID3D11Resource* res, D3D11_TEXTURE2D_DESC* desc) {
    if (!res) {
        return false;
    }
    D3D11_RESOURCE_DIMENSION dim = D3D11_RESOURCE_DIMENSION_UNKNOWN;
    res->GetType(&dim);
    if (dim != D3D11_RESOURCE_DIMENSION_TEXTURE2D) {
        return false;
    }
    static_cast<ID3D11Texture2D*>(res)->GetDesc(desc);
    return true;
}

void WriteTextureField(FILE* f, ID3D11Resource* res) {
    D3D11_TEXTURE2D_DESC d = {};
    if (TextureDesc(res, &d)) {
        fprintf(f, ",%p,%u,%u,%u", static_cast<void*>(res), d.Width, d.Height, static_cast<unsigned>(d.Format));
    } else {
        fprintf(f, ",%p,0,0,0", static_cast<void*>(res));
    }
}

void CapturePath(const wchar_t* name, wchar_t* out) {
    _snwprintf_s(out, MAX_PATH, _TRUNCATE, L"%s\\%s", g_captureDir, name);
}

void BeginGpuCapture(ID3D11DeviceContext* ctx) {
    ctx->GetDevice(&g_timingDevice);
    D3D11_QUERY_DESC desc = {D3D11_QUERY_TIMESTAMP_DISJOINT, 0};
    if (SUCCEEDED(g_timingDevice->CreateQuery(&desc, &g_disjoint))) {
        ctx->Begin(g_disjoint);
    } else {
        ProxyLog(1, "Trace: GPU disjoint query unavailable");
    }
}

void BeginGpuSpan(ID3D11DeviceContext* ctx) {
    auto& segment = g_gpuSegments.back();
    if (!g_disjoint || g_gpuSpanOpen || segment.queryFailed) {
        return;
    }
    D3D11_QUERY_DESC desc = {D3D11_QUERY_TIMESTAMP, 0};
    GpuSpan span = {};
    if (FAILED(g_timingDevice->CreateQuery(&desc, &span.begin)) ||
        FAILED(g_timingDevice->CreateQuery(&desc, &span.end))) {
        if (span.begin) {
            span.begin->Release();
        }
        segment.queryFailed = true;
        return;
    }
    g_gpuSpans.push_back(span);
    ctx->End(span.begin);
    g_gpuSpanOpen = true;
}

void EndGpuSpan(ID3D11DeviceContext* ctx) {
    if (g_gpuSpanOpen) {
        ctx->End(g_gpuSpans.back().end);
        g_gpuSpanOpen = false;
    }
}

void EndGpuSegment(ID3D11DeviceContext* ctx) {
    EndGpuSpan(ctx);
    g_gpuSegmentOpen = false;
    if (g_gpuRT0) {
        g_gpuRT0->Release();
        g_gpuRT0 = nullptr;
    }
    if (g_gpuDSV) {
        g_gpuDSV->Release();
        g_gpuDSV = nullptr;
    }
}

void FinishGpuCapture(ID3D11DeviceContext* ctx) {
    D3D11_QUERY_DATA_TIMESTAMP_DISJOINT clock = {};
    if (g_disjoint) {
        ctx->Flush();
        const ULONGLONG deadline = GetTickCount64() + 2000;
        HRESULT hr;
        while ((hr = ctx->GetData(g_disjoint, &clock, sizeof(clock), D3D11_ASYNC_GETDATA_DONOTFLUSH)) == S_FALSE &&
               GetTickCount64() < deadline) {
            Sleep(1);
        }
        if (hr != S_OK || clock.Disjoint || !clock.Frequency) {
            clock.Frequency = 0;
            ProxyLog(1, "Trace: GPU timings unavailable (GetData=0x%08lx, disjoint=%d)",
                     static_cast<unsigned long>(hr), clock.Disjoint);
        }
        g_disjoint->Release();
        g_disjoint = nullptr;
    }

    wchar_t path[MAX_PATH];
    CapturePath(L"pass_timings.csv", path);
    FILE* file = nullptr;
    if (_wfopen_s(&file, path, L"w") == 0 && file) {
        fprintf(file, "segment,first_draw,draw_count,ps_hash,rt0_dim,dsv_dim,gpu_us\n");
        size_t rowsWithoutTiming = 0;
        for (size_t j = 0; j < g_gpuSegments.size(); ++j) {
            const auto& segment = g_gpuSegments[j];
            const size_t endSpan = j + 1 < g_gpuSegments.size() ? g_gpuSegments[j + 1].firstSpan : g_gpuSpans.size();
            bool valid = clock.Frequency && !segment.queryFailed && segment.firstSpan < endSpan;
            double ticks = 0;
            for (size_t i = segment.firstSpan; valid && i < endSpan; ++i) {
                const auto& span = g_gpuSpans[i];
                UINT64 begin = 0, end = 0;
                valid = ctx->GetData(span.begin, &begin, sizeof(begin), D3D11_ASYNC_GETDATA_DONOTFLUSH) == S_OK &&
                        ctx->GetData(span.end, &end, sizeof(end), D3D11_ASYNC_GETDATA_DONOTFLUSH) == S_OK && end >= begin;
                if (valid) {
                    ticks += static_cast<double>(end - begin);
                }
            }
            fprintf(file, "%zu,%u,%u,%016llx,%ux%u,%ux%u,", j + 1, segment.firstDraw, segment.drawCount,
                    static_cast<unsigned long long>(segment.shader), segment.rtWidth, segment.rtHeight,
                    segment.dsWidth, segment.dsHeight);
            if (valid) {
                fprintf(file, "%.3f", ticks * 1.0e6 / static_cast<double>(clock.Frequency));
            } else {
                ++rowsWithoutTiming;
            }
            fputc('\n', file);
        }
        if (fclose(file) != 0) {
            ProxyLog(1, "Trace: could not finish writing %ls", path);
        } else if (rowsWithoutTiming) {
            ProxyLog(1, "Trace: %zu of %zu GPU timing rows unavailable", rowsWithoutTiming, g_gpuSegments.size());
        }
    } else {
        ProxyLog(1, "Trace: cannot create %ls", path);
    }
    for (const auto& span : g_gpuSpans) {
        span.begin->Release();
        span.end->Release();
    }
    std::vector<GpuSpan>().swap(g_gpuSpans);
    std::vector<GpuSegment>().swap(g_gpuSegments);
    g_timingDevice->Release();
    g_timingDevice = nullptr;
}

// Copies mip 0 / slice 0 of a 2D texture to a file: "WTRC", version, w, h, format, bpp, then rows.
bool DumpTexture(ID3D11DeviceContext* ctx, ID3D11Resource* res, const wchar_t* name, uint64_t maxBytes) {
    D3D11_TEXTURE2D_DESC d = {};
    if (!TextureDesc(res, &d) || d.SampleDesc.Count > 1) {
        return false;
    }
    const uint32_t bpp = BytesPerPixel(d.Format);
    const uint64_t bytes = static_cast<uint64_t>(d.Width) * d.Height * bpp;
    if (bpp == 0 || bytes > maxBytes || g_dumpBytes + bytes > kMaxDumpBytes) {
        return false;
    }
    ID3D11Device* dev = nullptr;
    ctx->GetDevice(&dev);
    if (!dev) {
        return false;
    }
    D3D11_TEXTURE2D_DESC sd = d;
    sd.MipLevels = 1;
    sd.ArraySize = 1;
    sd.Format = StagingFormat(d.Format);
    sd.Usage = D3D11_USAGE_STAGING;
    sd.BindFlags = 0;
    sd.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    sd.MiscFlags = 0;
    ID3D11Texture2D* staging = nullptr;
    HRESULT hr = dev->CreateTexture2D(&sd, nullptr, &staging);
    dev->Release();
    if (FAILED(hr) || !staging) {
        ProxyLog(1, "Trace: staging copy failed for %ls (fmt=%u, hr=0x%08lx)", name,
                 static_cast<unsigned>(d.Format), static_cast<unsigned long>(hr));
        return false;
    }
    // Exclude the tracer's GPU copies and blocking Maps from the pass timer.
    EndGpuSpan(ctx);
    ctx->CopySubresourceRegion(staging, 0, 0, 0, 0, res, 0, nullptr);
    D3D11_MAPPED_SUBRESOURCE mapped = {};
    bool ok = false;
    if (SUCCEEDED(ctx->Map(staging, 0, D3D11_MAP_READ, 0, &mapped))) {
        wchar_t path[MAX_PATH];
        CapturePath(name, path);
        FILE* f = nullptr;
        if (_wfopen_s(&f, path, L"wb") == 0 && f) {
            const uint32_t header[6] = {0x43525457u, 1u, d.Width, d.Height, static_cast<uint32_t>(d.Format), bpp};
            fwrite(header, sizeof(header), 1, f);
            const uint8_t* row = static_cast<const uint8_t*>(mapped.pData);
            for (UINT y = 0; y < d.Height; ++y, row += mapped.RowPitch) {
                fwrite(row, static_cast<size_t>(d.Width) * bpp, 1, f);
            }
            fclose(f);
            g_dumpBytes += bytes;
            ok = true;
        }
        ctx->Unmap(staging, 0);
    }
    staging->Release();
    return ok;
}

bool DumpSelectedTarget(ID3D11DeviceContext* ctx, const wchar_t* when) {
    EndGpuSpan(ctx);
    wchar_t name[96];
    _snwprintf_s(name, 96, _TRUNCATE, L"rt_%ls_d%05u_o0_%016llx.wtrc", when, g_drawIndex,
                 static_cast<unsigned long long>(g_selectedShader));
    if (DumpTexture(ctx, g_segmentTargets[0], name, kMaxPassDumpBytes)) {
        return true;
    }
    ProxyLog(1, "Trace: could not dump selected RT0 %ls", name);
    return false;
}

void DumpConstantBuffers(ID3D11DeviceContext* ctx, uint64_t shader) {
    if (shader == 0 || g_cbShaderCount >= kMaxCbShaders) {
        return;
    }
    for (uint32_t i = 0; i < g_cbShaderCount; ++i) {
        if (g_cbShaders[i] == shader) {
            return;
        }
    }
    g_cbShaders[g_cbShaderCount++] = shader;

    ID3D11Buffer* buffers[4] = {};
    ctx->PSGetConstantBuffers(0, 4, buffers);
    ID3D11Device* dev = nullptr;
    ctx->GetDevice(&dev);
    for (UINT slot = 0; slot < 4; ++slot) {
        ID3D11Buffer* cb = buffers[slot];
        if (!cb) {
            continue;
        }
        D3D11_BUFFER_DESC bd = {};
        cb->GetDesc(&bd);
        D3D11_BUFFER_DESC sd = {};
        sd.ByteWidth = bd.ByteWidth;
        sd.Usage = D3D11_USAGE_STAGING;
        sd.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        ID3D11Buffer* staging = nullptr;
        if (dev && SUCCEEDED(dev->CreateBuffer(&sd, nullptr, &staging)) && staging) {
            EndGpuSpan(ctx);
            ctx->CopyResource(staging, cb);
            D3D11_MAPPED_SUBRESOURCE mapped = {};
            if (SUCCEEDED(ctx->Map(staging, 0, D3D11_MAP_READ, 0, &mapped))) {
                wchar_t name[96];
                _snwprintf_s(name, 96, _TRUNCATE, L"cb_%016llx_s%u_d%u.bin",
                             static_cast<unsigned long long>(shader), slot, g_drawIndex);
                wchar_t path[MAX_PATH];
                CapturePath(name, path);
                FILE* f = nullptr;
                if (_wfopen_s(&f, path, L"wb") == 0 && f) {
                    fwrite(mapped.pData, bd.ByteWidth, 1, f);
                    fclose(f);
                }
                ctx->Unmap(staging, 0);
            }
            staging->Release();
        }
        cb->Release();
    }
    if (dev) {
        dev->Release();
    }
}

bool MarkPassSeen(ID3D11Resource* target, uint64_t shader) {
    for (uint32_t i = 0; i < g_seenPassCount; ++i) {
        if (g_seenPasses[i].target == target && g_seenPasses[i].shader == shader) {
            return false;
        }
    }
    if (g_seenPassCount >= kMaxSeenPasses) {
        return false;
    }
    g_seenPasses[g_seenPassCount++] = {target, shader};
    return true;
}

void DumpSegmentTargets(ID3D11DeviceContext* ctx) {
    for (UINT slot = 0; slot < 4; ++slot) {
        ID3D11Resource* target = g_segmentTargets[slot];
        if (!target) {
            continue;
        }
        if (g_rtDumpCount < kMaxRtDumps && MarkPassSeen(target, g_segmentShader)) {
            wchar_t name[96];
            _snwprintf_s(name, 96, _TRUNCATE, L"rt_d%05u_o%u_%016llx.wtrc", g_segmentFirstDraw, slot,
                         static_cast<unsigned long long>(g_segmentShader));
            if (DumpTexture(ctx, target, name, kMaxPassDumpBytes)) {
                ++g_rtDumpCount;
            }
        }
        target->Release();
        g_segmentTargets[slot] = nullptr;
    }
    g_segmentShader = 0;
}

void CloseSegment(ID3D11DeviceContext* ctx) {
    EndGpuSegment(ctx);
    DumpSegmentTargets(ctx);
}

void EndCapture(ID3D11DeviceContext* ctx) {
    EndGpuSegment(ctx);
    if (g_disjoint) {
        ctx->End(g_disjoint);
    }
    DumpSegmentTargets(ctx);
    FinishGpuCapture(ctx);
    for (uint32_t i = 0; i < g_depthDumpCount; ++i) {
        g_depthDumped[i]->Release();
    }
    g_depthDumpCount = 0;
    if (g_drawLog) {
        fclose(g_drawLog);
        g_drawLog = nullptr;
    }
    g_capturing = false;
    g_captureContext = nullptr;
    if (g_selectedShader && !g_selectedAttempted) {
        ProxyLog(1, "Trace: selected pixel shader %016llx did not draw with RT0 bound",
                 static_cast<unsigned long long>(g_selectedShader));
    }
    ProxyLog(1, "Trace: capture done in %ls (%u draws, %ld deferred draws, %ld command lists, %u RT dumps, %llu MiB)",
             g_captureDir, g_drawIndex, g_deferredDraws.load(std::memory_order_relaxed), g_commandLists, g_rtDumpCount,
             static_cast<unsigned long long>(g_dumpBytes >> 20));
}

void StartCapture() {
    SYSTEMTIME st = {};
    GetLocalTime(&st);
    _snwprintf_s(g_captureDir, MAX_PATH, _TRUNCATE, L"%s\\cap_%04u%02u%02u_%02u%02u%02u", g_traceRoot,
                 st.wYear, st.wMonth, st.wDay, st.wHour, st.wMinute, st.wSecond);
    CreateDirectoryW(g_captureDir, nullptr);
    wchar_t path[MAX_PATH];
    CapturePath(L"draws.csv", path);
    if (_wfopen_s(&g_drawLog, path, L"w") != 0 || !g_drawLog) {
        g_drawLog = nullptr;
        ProxyLog(1, "Trace: cannot create %ls", path);
        return;
    }
    fprintf(g_drawLog, "draw,kind,count,ps,vs,rt0,rt0_w,rt0_h,rt0_fmt,dsv,dsv_w,dsv_h,dsv_fmt,"
                       "vp_x,vp_y,vp_w,vp_h,depth_bias,slope_bias,bias_clamp,cull,srvs,ps_s1_filter\n");
    g_drawIndex = 0;
    g_deferredDraws = 0;
    g_commandLists = 0;
    g_cbShaderCount = 0;
    g_rtDumpCount = 0;
    g_seenPassCount = 0;
    g_dumpBytes = 0;
    g_selectedAttempted = false;
    g_capturing = true;
    ProxyLog(1, "Trace: capture started in %ls", g_captureDir);
}

}  // namespace

void TraceInit(HMODULE selfModule, const wchar_t* iniPath) {
    const ProxyConfig& cfg = GetProxyConfig();
    if (!cfg.trace) {
        return;
    }
    wchar_t dir[MAX_PATH] = {};
    DWORD len = GetModuleFileNameW(selfModule, dir, MAX_PATH);
    if (len == 0 || len >= MAX_PATH) {
        return;
    }
    wchar_t* slash = wcsrchr(dir, L'\\');
    if (slash) {
        *slash = L'\0';
    }
    _snwprintf_s(g_traceRoot, MAX_PATH, _TRUNCATE, L"%s\\shadow_trace", dir);
    CreateDirectoryW(g_traceRoot, nullptr);
    wchar_t path[MAX_PATH];
    SYSTEMTIME st = {};
    GetLocalTime(&st);
    _snwprintf_s(path, MAX_PATH, _TRUNCATE, L"%s\\shaders_%04u%02u%02u_%02u%02u%02u.txt", g_traceRoot,
                 st.wYear, st.wMonth, st.wDay, st.wHour, st.wMinute, st.wSecond);
    if (_wfopen_s(&g_shaderList, path, L"w") != 0) {
        g_shaderList = nullptr;
    }
    g_maxDraws = cfg.traceDraws;
    g_enabled = true;
    ProxyLog(1, "Trace: enabled (capture limit %u draws into %ls)", g_maxDraws, g_traceRoot);
    wchar_t hash[18] = {};  // extra space distinguishes a 16-digit value from truncation
    const DWORD hashLength = GetPrivateProfileStringW(L"ShadowProxy", L"TraceCapturePS", L"", hash, 18, iniPath);
    if (hashLength) {
        if (hashLength == 16 && wcsspn(hash, L"0123456789abcdefABCDEF") == 16) {
            g_selectedShader = wcstoull(hash, nullptr, 16);
        }
        if (g_selectedShader) {
            ProxyLog(1, "Trace: selected pixel shader %016llx (TraceCapturePS)",
                     static_cast<unsigned long long>(g_selectedShader));
        } else {
            ProxyLog(1, "Trace: TraceCapturePS requires a nonzero 16-digit hex shader hash");
        }
    }
    const DWORD triggerLength = GetPrivateProfileStringW(L"ShadowProxy", L"TraceTriggerFile", L"",
                                                        g_triggerFile, MAX_PATH + 1, iniPath);
    if (triggerLength) {
        g_triggerArmed = triggerLength < MAX_PATH;
        if (g_triggerArmed) {
            ProxyLog(1, "Trace: automatic capture armed (TraceTriggerFile)");
        } else {
            ProxyLog(1, "Trace: TraceTriggerFile path is too long");
        }
    } else if (GetEnvironmentVariableW(L"EU_SHADOW_PROXY_TRACE_NOW", nullptr, 0) > 0) {
        StartCapture();  // test harness: capture from the first draw
    }
}

bool TraceEnabled() {
    return g_enabled;
}

void TraceOnCreatePixelShader(const void* bytecode, SIZE_T length, ID3D11PixelShader* shader) {
    if (!g_enabled || !shader || !bytecode) {
        return;
    }
    const uint64_t hash = Fnv1a64(bytecode, length);
    shader->SetPrivateData(kShaderHashGuid, sizeof(hash), &hash);
    AcquireSRWLockExclusive(&g_shaderLock);
    if (g_shaderList) {
        fprintf(g_shaderList, "%016llx %zu\n", static_cast<unsigned long long>(hash), static_cast<size_t>(length));
        fflush(g_shaderList);
    }
    ReleaseSRWLockExclusive(&g_shaderLock);
}

void TraceOnCreateVertexShader(const void* bytecode, SIZE_T length, ID3D11VertexShader* shader) {
    if (!g_enabled || !shader || !bytecode) {
        return;
    }
    const uint64_t hash = Fnv1a64(bytecode, length);
    shader->SetPrivateData(kShaderHashGuid, sizeof(hash), &hash);
}

uint64_t ShaderBytecodeHash(const void* bytecode, SIZE_T length) {
    return Fnv1a64(bytecode, length);
}

void TracePoll() {
    if (!g_enabled || g_capturing || (g_triggerFile[0] && !g_triggerArmed)) {
        return;
    }
    const ULONGLONG now = GetTickCount64();
    if (now - g_lastPoll < 50) {
        return;
    }
    g_lastPoll = now;
    if (g_triggerArmed) {
        const DWORD attributes = GetFileAttributesW(g_triggerFile);
        if (attributes != INVALID_FILE_ATTRIBUTES && !(attributes & FILE_ATTRIBUTE_DIRECTORY)) {
            g_triggerArmed = false;
            StartCapture();
        }
        return;
    }
    const bool down = (GetAsyncKeyState(VK_F10) & 0x8000) != 0;
    if (down && !g_keyWasDown) {
        StartCapture();
    }
    g_keyWasDown = down;
}

void TraceOnContextBoundary(ID3D11DeviceContext* ctx) {
    if (g_capturing && g_captureContext == ctx) {
        CloseSegment(ctx);
    }
}

void TraceOnContextDestroy(ID3D11DeviceContext* ctx) {
    if (g_capturing && g_captureContext == ctx) {
        EndCapture(ctx);
    }
}

void TraceOnExecuteCommandList(ID3D11DeviceContext* ctx) {
    if (g_capturing && (!g_captureContext || g_captureContext == ctx)) {
        TraceOnContextBoundary(ctx);
        ++g_commandLists;
    }
}

void TraceOnRenderTargetsChange(ID3D11DeviceContext* context, bool immediate) {
    if (!g_enabled) {
        return;
    }
    if (immediate) {
        TracePoll();
        TraceOnContextBoundary(context);
    }
}

bool TraceOnDraw(ID3D11DeviceContext* ctx, bool immediate, const char* kind, UINT count) {
    if (!g_capturing) {
        return false;
    }
    if (!immediate) {
        g_deferredDraws.fetch_add(1, std::memory_order_relaxed);
        return false;
    }
    if (!g_captureContext) {
        g_captureContext = ctx;
    } else if (g_captureContext != ctx) {
        return false;
    }
    ++g_drawIndex;

    ID3D11PixelShader* ps = nullptr;
    ctx->PSGetShader(&ps, nullptr, nullptr);
    const uint64_t psHash = ShaderHash(ps);
    if (ps) {
        ps->Release();
    }
    ID3D11VertexShader* vs = nullptr;
    ctx->VSGetShader(&vs, nullptr, nullptr);
    const uint64_t vsHash = ShaderHash(vs);
    if (vs) {
        vs->Release();
    }

    ID3D11RenderTargetView* rtvs[4] = {};
    ID3D11DepthStencilView* dsv = nullptr;
    ctx->OMGetRenderTargets(4, rtvs, &dsv);
    ID3D11Resource* rts[4] = {};
    for (UINT i = 0; i < 4; ++i) {
        if (rtvs[i]) {
            rtvs[i]->GetResource(&rts[i]);
        }
    }
    ID3D11Resource* rt0 = rts[0];
    ID3D11Resource* ds = nullptr;
    if (dsv) {
        dsv->GetResource(&ds);
    }

    // Close the previous segment before any trace copies. Checking view identity also
    // catches state changes that entered via an unwrapped context interface.
    if (!g_gpuSegmentOpen || rtvs[0] != g_gpuRT0 || dsv != g_gpuDSV) {
        CloseSegment(ctx);
        if (rt0) {
            for (UINT i = 0; i < 4; ++i) {
                g_segmentTargets[i] = rts[i];
                if (rts[i]) {
                    rts[i]->AddRef();
                }
            }
        } else if (ds) {
            ds->AddRef();
            g_segmentTargets[0] = ds;
        }
        g_segmentFirstDraw = g_drawIndex;
        g_segmentShader = psHash;

        D3D11_TEXTURE2D_DESC rtd = {}, dsd = {};
        TextureDesc(rt0, &rtd);
        TextureDesc(ds, &dsd);
        g_gpuSegments.push_back({g_drawIndex, 0, psHash, rtd.Width, rtd.Height, dsd.Width, dsd.Height,
                                 g_gpuSpans.size(), false});
        g_gpuSegmentOpen = true;
        g_gpuRT0 = rtvs[0];
        g_gpuDSV = dsv;
        rtvs[0] = nullptr;  // the timed segment owns these two references
        dsv = nullptr;
    }
    ++g_gpuSegments.back().drawCount;

    D3D11_VIEWPORT vp = {};
    UINT vpCount = 1;
    ctx->RSGetViewports(&vpCount, &vp);
    D3D11_RASTERIZER_DESC rs = {};
    ID3D11RasterizerState* rsState = nullptr;
    ctx->RSGetState(&rsState);
    if (rsState) {
        rsState->GetDesc(&rs);
        rsState->Release();
    }

    if (g_drawLog) {
        fprintf(g_drawLog, "%u,%s,%u,%016llx,%016llx", g_drawIndex, kind, count, static_cast<unsigned long long>(psHash),
                static_cast<unsigned long long>(vsHash));
        WriteTextureField(g_drawLog, rt0);
        WriteTextureField(g_drawLog, ds);
        fprintf(g_drawLog, ",%.1f,%.1f,%.1f,%.1f,%d,%.4f,%.4f,%u,", vp.TopLeftX, vp.TopLeftY, vp.Width, vp.Height,
                rsState ? rs.DepthBias : 0, rsState ? rs.SlopeScaledDepthBias : 0.0f,
                rsState ? rs.DepthBiasClamp : 0.0f, rsState ? static_cast<unsigned>(rs.CullMode) : 0u);
    }

    // Pixel-shader inputs: log every 2D texture; remember the depth-capable ones.
    ID3D11ShaderResourceView* srvs[16] = {};
    ctx->PSGetShaderResources(0, 16, srvs);
    for (UINT i = 0; i < 16; ++i) {
        if (!srvs[i]) {
            continue;
        }
        ID3D11Resource* res = nullptr;
        srvs[i]->GetResource(&res);
        D3D11_TEXTURE2D_DESC d = {};
        if (res && TextureDesc(res, &d)) {
            if (g_drawLog) {
                fprintf(g_drawLog, "t%u:%p:%ux%u:%u:%x;", i, static_cast<void*>(res), d.Width, d.Height,
                        static_cast<unsigned>(d.Format), d.BindFlags);
            }
            if (d.BindFlags & D3D11_BIND_DEPTH_STENCIL) {
                bool seen = false;
                for (uint32_t k = 0; k < g_depthDumpCount; ++k) {
                    seen = seen || g_depthDumped[k] == res;
                }
                if (!seen && g_depthDumpCount < kMaxDepthDumps) {
                    wchar_t name[96];
                    _snwprintf_s(name, 96, _TRUNCATE, L"depth_d%05u_t%u_%ux%u.wtrc", g_drawIndex, i, d.Width,
                                 d.Height);
                    DumpTexture(ctx, res, name, kMaxTextureBytes);
                    res->AddRef();
                    g_depthDumped[g_depthDumpCount++] = res;
                }
            }
        }
        if (res) {
            res->Release();
        }
        srvs[i]->Release();
    }
    if (g_drawLog) {
        ID3D11SamplerState* sampler = nullptr;
        ctx->PSGetSamplers(1, 1, &sampler);
        fputc(',', g_drawLog);
        if (sampler) {
            D3D11_SAMPLER_DESC desc = {};
            sampler->GetDesc(&desc);
            fprintf(g_drawLog, "0x%02x", static_cast<unsigned>(desc.Filter));
            sampler->Release();
        }
        fputc('\n', g_drawLog);
    }

    DumpConstantBuffers(ctx, psHash);

    if (g_selectedShader && psHash == g_selectedShader && !g_selectedAttempted && g_gpuRT0) {
        g_selectedAttempted = true;
        D3D11_RENDER_TARGET_VIEW_DESC desc = {};
        g_gpuRT0->GetDesc(&desc);
        if (desc.ViewDimension == D3D11_RTV_DIMENSION_TEXTURE2D && desc.Texture2D.MipSlice == 0) {
            g_selectedPending = DumpSelectedTarget(ctx, L"before");
        } else {
            ProxyLog(1, "Trace: selected RT0 at draw %u must be a mip-0 Texture2D view", g_drawIndex);
        }
    }

    for (UINT i = 0; i < 4; ++i) {
        if (rtvs[i]) {
            rtvs[i]->Release();
        }
        if (rts[i]) {
            rts[i]->Release();
        }
    }
    if (dsv) {
        dsv->Release();
    }
    if (ds) {
        ds->Release();
    }

    if (g_drawIndex == 1) {
        BeginGpuCapture(ctx);
    }
    BeginGpuSpan(ctx);
    return g_selectedPending || g_drawIndex >= g_maxDraws;
}

void TraceAfterDraw(ID3D11DeviceContext* ctx) {
    bool autoCaptureDone = false;
    if (g_selectedPending) {
        const bool dumped = DumpSelectedTarget(ctx, L"after");
        g_selectedPending = false;
        autoCaptureDone = g_triggerFile[0] && dumped;
    }
    if (autoCaptureDone || g_drawIndex >= g_maxDraws) {
        EndCapture(ctx);
    }
}
