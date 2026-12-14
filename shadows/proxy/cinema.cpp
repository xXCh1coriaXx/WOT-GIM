#include "cinema.h"
#include "config.h"
#include "cinematic_camera_dxbc.h"  // made by build_proxy.py from cinematic_camera.hlsl

#include <math.h>
#include <string.h>
#include <wchar.h>

namespace cinema {
namespace {

// wg_color_grading.10.dx11.fxo pixel shaders #10..#24 (FNV-1a 64 of the bytecode, the Frame Inspector's ids).
// wg_color_grading.11 uses the same code. These are the passes that write the finished picture.
constexpr uint64_t kGradingShaders[] = {
    0xa08e2541a2268f79ull, 0x08a1f51e47a9e4edull, 0xe38be3269b00e43aull, 0xe8762fe2dee4fb43ull,
    0x18ccf63a2da9907cull, 0x1124c4f4a3b8a32eull, 0xae362d3822137555ull, 0x40aa1bee917e01f8ull,
    0xff1dfada21c36769ull, 0xebb9bb5ea9f3813cull, 0x882f49bae8d18f96ull,
};

constexpr ULONGLONG kPollMs = 80;        // about 12 times a second
constexpr double kPulseSeconds = 0.18;   // how fast a blast flare fades

bool ViewFormatOk(DXGI_FORMAT format) {
    return format == DXGI_FORMAT_B8G8R8A8_UNORM || format == DXGI_FORMAT_R8G8B8A8_UNORM ||
           format == DXGI_FORMAT_R10G10B10A2_UNORM;
}

double Seconds() {
    static LARGE_INTEGER frequency = {};
    if (frequency.QuadPart == 0) {
        QueryPerformanceFrequency(&frequency);
    }
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    return static_cast<double>(now.QuadPart) / static_cast<double>(frequency.QuadPart);
}

template <typename T>
void SafeRelease(T*& p) {
    if (p) {
        p->Release();
        p = nullptr;
    }
}

float Clamp(float v, float lo, float hi) {
    return v != v ? lo : (v < lo ? lo : (v > hi ? hi : v));  // NaN counts as the lowest
}

}  // namespace

bool IsGradingShader(uint64_t bytecodeHash) {
    for (uint64_t known : kGradingShaders) {
        if (known == bytecodeHash) {
            return true;
        }
    }
    return false;
}

void Filter::Release() {
    SafeRelease(m_vs);
    SafeRelease(m_ps);
    SafeRelease(m_cb);
    SafeRelease(m_sampler);
    SafeRelease(m_depth);
    SafeRelease(m_copySrv);
    SafeRelease(m_copy);
}

bool Filter::Poll() {
    const ULONGLONG now = GetTickCount64();
    if (now < m_nextPoll) {
        return m_active;
    }
    m_nextPoll = now + kPollMs;
    if (!m_pathReady) {
        wchar_t base[MAX_PATH] = {};
        DWORD n = GetEnvironmentVariableW(L"WOT_GIM_REPLAY_LAB_DIR", base, MAX_PATH);
        if (n > 0 && n < MAX_PATH) {
            swprintf(m_path, MAX_PATH, L"%ls\\cinema_filter.bin", base);
        } else {
            n = GetEnvironmentVariableW(L"LOCALAPPDATA", base, MAX_PATH);
            if (n == 0 || n >= MAX_PATH) {
                m_failed = true;
                return false;
            }
            swprintf(m_path, MAX_PATH, L"%ls\\WOT-GIM\\replay_lab\\cinema_filter.bin", base);
        }
        m_pathReady = true;
    }

    WIN32_FILE_ATTRIBUTE_DATA info;
    if (!GetFileAttributesExW(m_path, GetFileExInfoStandard, &info)) {
        if (m_active) {
            ProxyLog(1, "Cinema filter off");
        }
        m_active = false;
        m_stamp = FILETIME{};
        return false;
    }
    if (info.nFileSizeHigh != 0 || info.nFileSizeLow != sizeof(StateFile)) {
        return m_active;  // being written: look again next time
    }
    if (CompareFileTime(&info.ftLastWriteTime, &m_stamp) == 0) {
        return m_active;
    }

    HANDLE file = CreateFileW(m_path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                              nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) {
        return m_active;
    }
    StateFile state;
    DWORD got = 0;
    const BOOL ok = ReadFile(file, &state, sizeof(state), &got, nullptr);
    CloseHandle(file);
    if (!ok || got != sizeof(state)) {
        return m_active;
    }
    m_stamp = info.ftLastWriteTime;

    const bool wasActive = m_active;
    // A file left by an earlier game (it crashed before the studio could remove it) belongs to another process.
    m_active = state.magic == kMagic && state.version == kVersion && state.pid == GetCurrentProcessId() &&
               (state.strength > 0.001f || state.sharpen > 0.001f);
    if (m_active) {
        m_state = state;
        if (state.pulseId != m_pulseId) {
            m_pulseId = state.pulseId;
            m_pulseStart = Seconds();
            m_pulseAmount = Clamp(state.pulse, 0.0f, 1.0f);
        }
    }
    if (m_active != wasActive) {
        ProxyLog(1, m_active ? "Cinema filter on (strength %.2f)" : "Cinema filter off", state.strength);
    }
    return m_active;
}

bool Filter::EnsurePipeline(ID3D11Device* device) {
    if (m_ps) {
        return true;
    }
    D3D11_BUFFER_DESC cb = {};
    cb.ByteWidth = 80;
    cb.Usage = D3D11_USAGE_DYNAMIC;
    cb.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
    cb.CPUAccessFlags = D3D11_CPU_ACCESS_WRITE;
    D3D11_SAMPLER_DESC sampler = {};
    sampler.Filter = D3D11_FILTER_MIN_MAG_MIP_LINEAR;
    sampler.AddressU = sampler.AddressV = sampler.AddressW = D3D11_TEXTURE_ADDRESS_CLAMP;
    sampler.ComparisonFunc = D3D11_COMPARISON_NEVER;
    sampler.MaxLOD = D3D11_FLOAT32_MAX;
    D3D11_DEPTH_STENCIL_DESC depth = {};  // no depth test, no depth write, no stencil
    depth.DepthWriteMask = D3D11_DEPTH_WRITE_MASK_ZERO;
    depth.DepthFunc = D3D11_COMPARISON_ALWAYS;
    if (FAILED(device->CreateVertexShader(kCinemaVs, sizeof(kCinemaVs), nullptr, &m_vs)) ||
        FAILED(device->CreatePixelShader(kCinemaPs, sizeof(kCinemaPs), nullptr, &m_ps)) ||
        FAILED(device->CreateBuffer(&cb, nullptr, &m_cb)) ||
        FAILED(device->CreateSamplerState(&sampler, &m_sampler)) ||
        FAILED(device->CreateDepthStencilState(&depth, &m_depth))) {
        ProxyLog(1, "Cinema filter unavailable: could not create its shaders");
        Release();
        m_failed = true;
        return false;
    }
    return true;
}

bool Filter::EnsureCopy(ID3D11Device* device, const D3D11_TEXTURE2D_DESC& desc, DXGI_FORMAT viewFormat) {
    if (m_copy && m_copyDesc.Width == desc.Width && m_copyDesc.Height == desc.Height &&
        m_copyDesc.Format == desc.Format && m_copyViewFormat == viewFormat) {
        return true;
    }
    SafeRelease(m_copySrv);
    SafeRelease(m_copy);
    D3D11_TEXTURE2D_DESC copy = {};
    copy.Width = desc.Width;
    copy.Height = desc.Height;
    copy.MipLevels = 1;
    copy.ArraySize = 1;
    copy.Format = desc.Format;  // CopyResource needs the same format; typeless is fine
    copy.SampleDesc.Count = 1;
    copy.Usage = D3D11_USAGE_DEFAULT;
    copy.BindFlags = D3D11_BIND_SHADER_RESOURCE;
    D3D11_SHADER_RESOURCE_VIEW_DESC view = {};
    view.Format = viewFormat;
    view.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
    view.Texture2D.MipLevels = 1;
    if (FAILED(device->CreateTexture2D(&copy, nullptr, &m_copy)) ||
        FAILED(device->CreateShaderResourceView(m_copy, &view, &m_copySrv))) {
        SafeRelease(m_copySrv);
        SafeRelease(m_copy);
        return false;
    }
    m_copyDesc = copy;
    m_copyViewFormat = viewFormat;
    return true;
}

void Filter::AfterGrading(ID3D11Device* device, ID3D11DeviceContext* ctx) {
    if (m_failed || !Poll()) {
        return;
    }
    ID3D11RenderTargetView* rtv = nullptr;
    ctx->OMGetRenderTargets(1, &rtv, nullptr);
    if (!rtv) {
        return;
    }
    D3D11_RENDER_TARGET_VIEW_DESC view;
    rtv->GetDesc(&view);
    ID3D11Resource* target = nullptr;
    rtv->GetResource(&target);
    rtv->Release();
    D3D11_RESOURCE_DIMENSION kind = D3D11_RESOURCE_DIMENSION_UNKNOWN;
    target->GetType(&kind);
    if (kind == D3D11_RESOURCE_DIMENSION_TEXTURE2D && view.ViewDimension == D3D11_RTV_DIMENSION_TEXTURE2D &&
        view.Texture2D.MipSlice == 0 && ViewFormatOk(view.Format)) {
        D3D11_TEXTURE2D_DESC desc;
        static_cast<ID3D11Texture2D*>(target)->GetDesc(&desc);
        if (desc.SampleDesc.Count == 1 && desc.MipLevels == 1 && desc.ArraySize == 1 &&
            EnsurePipeline(device) && EnsureCopy(device, desc, view.Format)) {
            ctx->CopyResource(m_copy, target);
            Draw(ctx, desc.Width, desc.Height);
        }
    }
    target->Release();
}

void Filter::Draw(ID3D11DeviceContext* ctx, UINT width, UINT height) {
    const double since = Seconds() - m_pulseStart;
    const float pulse = since >= 0.0 && since < 1.5 ? m_pulseAmount * static_cast<float>(exp(-since / kPulseSeconds))
                                                    : 0.0f;
    const StateFile& s = m_state;
    const float constants[20] = {
        Clamp(s.strength, 0.0f, 1.0f), Clamp(s.grain, 0.0f, 2.0f), Clamp(s.halation, 0.0f, 2.0f),
        Clamp(s.fringe, 0.0f, 2.0f),
        Clamp(s.warmth, -1.0f, 1.0f), Clamp(s.contrast, 0.0f, 1.0f), Clamp(s.vignette, 0.0f, 1.0f), pulse,
        Clamp(s.shadowTint[0], 0.0f, 1.0f), Clamp(s.shadowTint[1], 0.0f, 1.0f), Clamp(s.shadowTint[2], 0.0f, 1.0f),
        Clamp(s.sharpen, 0.0f, 1.0f),
        Clamp(s.lightTint[0], 0.0f, 1.0f), Clamp(s.lightTint[1], 0.0f, 1.0f), Clamp(s.lightTint[2], 0.0f, 1.0f),
        Clamp(s.saturation, 0.0f, 2.0f),
        1.0f / static_cast<float>(width), 1.0f / static_cast<float>(height),
        static_cast<float>(width) / static_cast<float>(height), static_cast<float>(m_frame++ % 4096u),
    };
    D3D11_MAPPED_SUBRESOURCE mapped;
    if (FAILED(ctx->Map(m_cb, 0, D3D11_MAP_WRITE_DISCARD, 0, &mapped))) {
        return;
    }
    memcpy(mapped.pData, constants, sizeof(constants));
    ctx->Unmap(m_cb, 0);

    // Keep the game's state: everything set here goes back as it was.
    ID3D11InputLayout* layout = nullptr;
    D3D11_PRIMITIVE_TOPOLOGY topology;
    ID3D11VertexShader* vs = nullptr;
    ID3D11HullShader* hs = nullptr;
    ID3D11DomainShader* ds = nullptr;
    ID3D11GeometryShader* gs = nullptr;
    ID3D11PixelShader* ps = nullptr;
    ID3D11ShaderResourceView* srv = nullptr;
    ID3D11SamplerState* sampler = nullptr;
    ID3D11Buffer* cb = nullptr;
    ID3D11BlendState* blend = nullptr;
    FLOAT blendFactor[4];
    UINT sampleMask = 0;
    ID3D11DepthStencilState* depth = nullptr;
    UINT stencilRef = 0;
    ID3D11RasterizerState* raster = nullptr;
    UINT viewports = D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE;
    D3D11_VIEWPORT saved[D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE];
    ctx->IAGetInputLayout(&layout);
    ctx->IAGetPrimitiveTopology(&topology);
    ctx->VSGetShader(&vs, nullptr, nullptr);
    ctx->HSGetShader(&hs, nullptr, nullptr);
    ctx->DSGetShader(&ds, nullptr, nullptr);
    ctx->GSGetShader(&gs, nullptr, nullptr);
    ctx->PSGetShader(&ps, nullptr, nullptr);
    ctx->PSGetShaderResources(0, 1, &srv);
    ctx->PSGetSamplers(0, 1, &sampler);
    ctx->PSGetConstantBuffers(0, 1, &cb);
    ctx->OMGetBlendState(&blend, blendFactor, &sampleMask);
    ctx->OMGetDepthStencilState(&depth, &stencilRef);
    ctx->RSGetState(&raster);
    ctx->RSGetViewports(&viewports, saved);

    const D3D11_VIEWPORT whole = {0.0f, 0.0f, static_cast<float>(width), static_cast<float>(height), 0.0f, 1.0f};
    ctx->IASetInputLayout(nullptr);
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    ctx->VSSetShader(m_vs, nullptr, 0);
    ctx->HSSetShader(nullptr, nullptr, 0);
    ctx->DSSetShader(nullptr, nullptr, 0);
    ctx->GSSetShader(nullptr, nullptr, 0);
    ctx->PSSetShader(m_ps, nullptr, 0);
    ctx->PSSetShaderResources(0, 1, &m_copySrv);
    ctx->PSSetSamplers(0, 1, &m_sampler);
    ctx->PSSetConstantBuffers(0, 1, &m_cb);
    ctx->OMSetBlendState(nullptr, nullptr, 0xffffffffu);
    ctx->OMSetDepthStencilState(m_depth, 0);
    ctx->RSSetState(nullptr);
    ctx->RSSetViewports(1, &whole);
    ctx->Draw(3, 0);

    ctx->IASetInputLayout(layout);
    ctx->IASetPrimitiveTopology(topology);
    ctx->VSSetShader(vs, nullptr, 0);
    ctx->HSSetShader(hs, nullptr, 0);
    ctx->DSSetShader(ds, nullptr, 0);
    ctx->GSSetShader(gs, nullptr, 0);
    ctx->PSSetShader(ps, nullptr, 0);
    ctx->PSSetShaderResources(0, 1, &srv);
    ctx->PSSetSamplers(0, 1, &sampler);
    ctx->PSSetConstantBuffers(0, 1, &cb);
    ctx->OMSetBlendState(blend, blendFactor, sampleMask);
    ctx->OMSetDepthStencilState(depth, stencilRef);
    ctx->RSSetState(raster);
    ctx->RSSetViewports(viewports, saved);
    SafeRelease(layout);
    SafeRelease(vs);
    SafeRelease(hs);
    SafeRelease(ds);
    SafeRelease(gs);
    SafeRelease(ps);
    SafeRelease(srv);
    SafeRelease(sampler);
    SafeRelease(cb);
    SafeRelease(blend);
    SafeRelease(depth);
    SafeRelease(raster);
}

}  // namespace cinema
