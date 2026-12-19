#include "cinema.h"
#include "config.h"
#include "shader_override.h"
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

void Target::Release() {
    SafeRelease(srv);
    SafeRelease(rtv);
    SafeRelease(texture);
}

bool Target::Create(ID3D11Device* device, UINT w, UINT h, DXGI_FORMAT format) {
    D3D11_TEXTURE2D_DESC desc = {};
    desc.Width = w;
    desc.Height = h;
    desc.Format = format;
    desc.MipLevels = desc.ArraySize = desc.SampleDesc.Count = 1;
    desc.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
    if (FAILED(device->CreateTexture2D(&desc, nullptr, &texture)) ||
        FAILED(device->CreateRenderTargetView(texture, nullptr, &rtv)) ||
        FAILED(device->CreateShaderResourceView(texture, nullptr, &srv))) {
        Release();
        return false;
    }
    return true;
}

void Filter::ReleaseTargets() {
    m_scene.Release();
    m_bloomA.Release();
    m_bloomB.Release();
    SafeRelease(m_extract);
    SafeRelease(m_blurH);
    SafeRelease(m_blurV);
    SafeRelease(m_vs);
    SafeRelease(m_ps);
    SafeRelease(m_cb);
    SafeRelease(m_sampler);
    SafeRelease(m_depth);
}

void Filter::Release() {
    ReleaseTargets();
    if (m_view) UnmapViewOfFile(const_cast<StateShm*>(m_view));
    if (m_shmHandle) CloseHandle(m_shmHandle);
    m_view = nullptr;
    m_shmHandle = nullptr;
    m_active = false;
    m_lastSeq = 0;
}

bool Filter::Poll() {
    if (!m_view) {
        const auto now = GetTickCount64();
        if (now < m_nextOpenRetry) return false;
        m_nextOpenRetry = now + 500;
        wchar_t name[64];
        swprintf(name, 64, L"Local\\WotGimCinema_%lu", GetCurrentProcessId());
        const DWORD access = FILE_MAP_READ | FILE_MAP_WRITE;
        m_shmHandle = OpenFileMappingW(access, FALSE, name);
        if (!m_shmHandle) return false;
        m_view = static_cast<StateShm*>(MapViewOfFile(m_shmHandle, access, 0, 0, sizeof(StateShm)));
        if (!m_view) {
            CloseHandle(m_shmHandle);
            m_shmHandle = nullptr;
            return false;
        }
    }
    for (int attempt = 0; attempt < 2; ++attempt) {
        const uint32_t seq = m_view->seq;
        if (seq == m_lastSeq) return m_active;
        if (seq & 1) continue;
        MemoryBarrier();
        StateShm state;
        memcpy(&state, const_cast<const StateShm*>(m_view), sizeof(state));
        MemoryBarrier();
        if (m_view->seq != seq) continue;
        m_lastSeq = seq;
        const bool wasActive = m_active;
        m_active = state.magic == kMagic && state.version == kVersion && state.pid == GetCurrentProcessId() &&
                   state.active == 1 && (state.strength > 0.001f || state.sharpen > 0.001f);
        if (!m_active) {
            ReleaseTargets();
            m_pulseAmount = 0;
        } else {
            m_state = state;
            if (!(state.strength > 0.001f && state.halation > 0.001f)) {
                m_bloomA.Release();
                m_bloomB.Release();
            }
            if (state.pulseId != m_pulseId) {
                m_pulseId = state.pulseId;
                m_pulseStart = Seconds();
                m_pulseAmount = Clamp(state.pulse, 0.0f, 1.0f);
            }
        }
        if (m_active != wasActive) ProxyLog(1, m_active ? "Cinema filter on" : "Cinema filter off");
        break;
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
    if (FAILED(CREATE_PROXY_SHADER(device, CreateVertexShader, kCinemaVs, &m_vs)) ||
        FAILED(CREATE_PROXY_SHADER(device, CreatePixelShader, kCinemaPs, &m_ps)) ||
        FAILED(CREATE_PROXY_SHADER(device, CreatePixelShader, kExtract, &m_extract)) ||
        FAILED(CREATE_PROXY_SHADER(device, CreatePixelShader, kBlurH, &m_blurH)) ||
        FAILED(CREATE_PROXY_SHADER(device, CreatePixelShader, kBlurV, &m_blurV)) ||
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

ID3D11RenderTargetView* Filter::BeforeGrading(ID3D11Device* device, ID3D11DeviceContext* ctx) {
    if (m_failed || !Poll()) return nullptr;
    ctx->OMGetRenderTargets(8, m_saved, &m_dsv);
    auto* original = m_saved[0];
    if (original) {
        D3D11_RENDER_TARGET_VIEW_DESC view;
        original->GetDesc(&view);
        if (view.ViewDimension == D3D11_RTV_DIMENSION_TEXTURE2D && ViewFormatOk(view.Format)) {
            ID3D11Resource* resource;
            original->GetResource(&resource);
            D3D11_TEXTURE2D_DESC desc;
            static_cast<ID3D11Texture2D*>(resource)->GetDesc(&desc);
            resource->Release();
            if (desc.SampleDesc.Count == 1 && desc.MipLevels == 1 && desc.ArraySize == 1 &&
                Prepare(device, ctx, desc.Width, desc.Height, view.Format)) {
                m_viewportCount = D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE;
                ctx->RSGetViewports(&m_viewportCount, m_viewports);
                ctx->RSGetState(&m_raster);
                ctx->OMGetBlendState(&m_blend, m_factor, &m_mask);
                m_targetCount = 1;
                for (UINT i = 1; i < 8; ++i) if (m_saved[i]) m_targetCount = i + 1;
                // Redirect only complete overwrites. Partial or blended draws need the old colour.
                const auto& vp = m_viewports[0];
                m_redirect = desc.Format == view.Format && m_targetCount == 1 && m_viewportCount == 1 &&
                             !vp.TopLeftX && !vp.TopLeftY && vp.Width == desc.Width && vp.Height == desc.Height &&
                             (m_mask & 1);
                if (m_redirect && m_blend) {
                    D3D11_BLEND_DESC blend;
                    m_blend->GetDesc(&blend);
                    const auto& rt = blend.RenderTarget[0];
                    m_redirect = !rt.BlendEnable && rt.RenderTargetWriteMask == D3D11_COLOR_WRITE_ENABLE_ALL;
                }
                if (m_redirect && m_raster) {
                    D3D11_RASTERIZER_DESC raster;
                    m_raster->GetDesc(&raster);
                    if (raster.ScissorEnable) {
                        UINT count = 1;
                        D3D11_RECT rect = {};
                        ctx->RSGetScissorRects(&count, &rect);
                        m_redirect = count == 1 && rect.left <= 0 && rect.top <= 0 &&
                                     rect.right >= LONG(desc.Width) && rect.bottom >= LONG(desc.Height);
                    }
                }
                if (m_redirect) ctx->OMSetRenderTargets(1, &m_scene.rtv, m_dsv);
                return original;
            }
        }
    }
    for (auto& view : m_saved) SafeRelease(view);
    SafeRelease(m_dsv);
    return nullptr;
}

void Filter::AfterGrading(ID3D11DeviceContext* ctx, ID3D11RenderTargetView* original) {
    if (!m_redirect) {
        ID3D11Resource* resource;
        original->GetResource(&resource);
        ctx->CopyResource(m_scene.texture, resource);
        resource->Release();
    }
    Draw(ctx, original);
    if (m_targetCount > 1 || m_dsv) ctx->OMSetRenderTargets(m_targetCount, m_saved, m_dsv);
    for (auto& view : m_saved) SafeRelease(view);
    SafeRelease(m_dsv);
    if (m_view->proxyAck != m_lastSeq) m_view->proxyAck = m_lastSeq;
}

bool Filter::Prepare(ID3D11Device* device, ID3D11DeviceContext* ctx, UINT width, UINT height, DXGI_FORMAT format) {
    if (!EnsurePipeline(device)) return false;
    if (!m_scene.texture || width != m_width || height != m_height || format != m_format) {
        m_scene.Release();
        m_bloomA.Release();
        m_bloomB.Release();
        if (!m_scene.Create(device, width, height, format)) return false;
        m_width = width;
        m_height = height;
        m_format = format;
    }
    if (m_state.strength > 0.001f && m_state.halation > 0.001f && !m_bloomA.texture) {
        const UINT w = (width + 3) / 4, h = (height + 3) / 4;
        if (!m_bloomA.Create(device, w, h, DXGI_FORMAT_R11G11B10_FLOAT) ||
            !m_bloomB.Create(device, w, h, DXGI_FORMAT_R11G11B10_FLOAT)) {
            m_bloomA.Release();
            m_bloomB.Release();
        }
    }
    const double since = Seconds() - m_pulseStart;
    const float pulse = since >= 0.0 && since < 1.5 ? m_pulseAmount * static_cast<float>(exp(-since / kPulseSeconds))
                                                    : 0.0f;
    const StateShm& s = m_state;
    const float constants[20] = {
        Clamp(s.strength, 0.0f, 1.0f), Clamp(s.grain, 0.0f, 2.0f), m_bloomA.texture ? Clamp(s.halation, 0.0f, 2.0f) : 0.0f,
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
        return false;
    }
    memcpy(mapped.pData, constants, sizeof(constants));
    ctx->Unmap(m_cb, 0);
    return true;
}

void Filter::Draw(ID3D11DeviceContext* ctx, ID3D11RenderTargetView* original) {
    // Keep the game's state: everything set here goes back as it was.
    ID3D11InputLayout* layout = nullptr;
    D3D11_PRIMITIVE_TOPOLOGY topology;
    ID3D11VertexShader* vs = nullptr;
    ID3D11HullShader* hs = nullptr;
    ID3D11DomainShader* ds = nullptr;
    ID3D11GeometryShader* gs = nullptr;
    ID3D11PixelShader* ps = nullptr;
    ID3D11ShaderResourceView* srv[2] = {};
    ID3D11SamplerState* sampler = nullptr;
    ID3D11Buffer* cb = nullptr;
    ID3D11DepthStencilState* depth = nullptr;
    UINT stencilRef = 0;
    ctx->IAGetInputLayout(&layout);
    ctx->IAGetPrimitiveTopology(&topology);
    ctx->VSGetShader(&vs, nullptr, nullptr);
    ctx->HSGetShader(&hs, nullptr, nullptr);
    ctx->DSGetShader(&ds, nullptr, nullptr);
    ctx->GSGetShader(&gs, nullptr, nullptr);
    ctx->PSGetShader(&ps, nullptr, nullptr);
    ctx->PSGetShaderResources(0, 2, srv);
    ctx->PSGetSamplers(0, 1, &sampler);
    ctx->PSGetConstantBuffers(0, 1, &cb);
    ctx->OMGetDepthStencilState(&depth, &stencilRef);

    const D3D11_VIEWPORT whole = {0.0f, 0.0f, static_cast<float>(m_width), static_cast<float>(m_height), 0.0f, 1.0f};
    ctx->IASetInputLayout(nullptr);
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    ctx->VSSetShader(m_vs, nullptr, 0);
    if (hs) ctx->HSSetShader(nullptr, nullptr, 0);
    if (ds) ctx->DSSetShader(nullptr, nullptr, 0);
    if (gs) ctx->GSSetShader(nullptr, nullptr, 0);
    ctx->PSSetSamplers(0, 1, &m_sampler);
    ctx->PSSetConstantBuffers(0, 1, &m_cb);
    ctx->OMSetBlendState(nullptr, nullptr, 0xffffffffu);
    ctx->OMSetDepthStencilState(m_depth, 0);
    ctx->RSSetState(nullptr);
    if (m_bloomA.texture) {
        const D3D11_VIEWPORT small = {0, 0, float((m_width + 3) / 4), float((m_height + 3) / 4), 0, 1};
        ctx->RSSetViewports(1, &small);
        auto pass = [&](ID3D11PixelShader* shader, Target& src, Target& dst) {
            ctx->OMSetRenderTargets(1, &dst.rtv, nullptr);
            ctx->PSSetShaderResources(0, 1, &src.srv);
            ctx->PSSetShader(shader, nullptr, 0);
            ctx->Draw(3, 0);
            ID3D11ShaderResourceView* empty = nullptr;
            ctx->PSSetShaderResources(0, 1, &empty);
        };
        pass(m_extract, m_scene, m_bloomA);
        pass(m_blurH, m_bloomA, m_bloomB);
        pass(m_blurV, m_bloomB, m_bloomA);
    }
    ctx->OMSetRenderTargets(1, &original, nullptr);
    ID3D11ShaderResourceView* inputs[] = {m_scene.srv, m_bloomA.srv};
    ctx->PSSetShaderResources(0, 2, inputs);
    ctx->PSSetShader(m_ps, nullptr, 0);
    ctx->RSSetViewports(1, &whole);
    ctx->Draw(3, 0);

    ctx->IASetInputLayout(layout);
    ctx->IASetPrimitiveTopology(topology);
    ctx->VSSetShader(vs, nullptr, 0);
    if (hs) ctx->HSSetShader(hs, nullptr, 0);
    if (ds) ctx->DSSetShader(ds, nullptr, 0);
    if (gs) ctx->GSSetShader(gs, nullptr, 0);
    ctx->PSSetShader(ps, nullptr, 0);
    ctx->PSSetShaderResources(0, 2, srv);
    ctx->PSSetSamplers(0, 1, &sampler);
    ctx->PSSetConstantBuffers(0, 1, &cb);
    ctx->OMSetBlendState(m_blend, m_factor, m_mask);
    ctx->OMSetDepthStencilState(depth, stencilRef);
    ctx->RSSetState(m_raster);
    ctx->RSSetViewports(m_viewportCount, m_viewports);
    SafeRelease(layout);
    SafeRelease(vs);
    SafeRelease(hs);
    SafeRelease(ds);
    SafeRelease(gs);
    SafeRelease(ps);
    SafeRelease(srv[0]);
    SafeRelease(srv[1]);
    SafeRelease(sampler);
    SafeRelease(cb);
    SafeRelease(m_blend);
    SafeRelease(depth);
    SafeRelease(m_raster);
}

}  // namespace cinema
