#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif

#include <algorithm>
#include <windows.h>
#include <d3d11.h>
#include <d3d11_1.h>
#include <d3dcompiler.h>
#include <dxgi.h>
#include "renderdoc_app.h"
#include "generated_manifest.h"
#include "query_polls.h"
#include "scenery_detail.h"

#include <cfloat>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <string>
#include <thread>
#include <vector>
#include <cwchar>
#include <malloc.h>
#include <emmintrin.h>
#include <share.h>

#include "cinema.h"
#include "track_mud_mesh.h"
#include "wet_age.h"

void ProxyLog(int, const char*, ...) {}

namespace cinema {
struct FilterTest {
    static bool released(const Filter& filter) {
        return !filter.m_scene.texture && !filter.m_cb && !bloom(filter);
    }
    static bool bloom(const Filter& filter) { return filter.m_bloomA.texture || filter.m_bloomB.texture; }
    static bool quarterSize(const Filter& filter) {
        D3D11_TEXTURE2D_DESC desc{};
        if (!filter.m_bloomA.texture || !filter.m_bloomB.texture) return false;
        filter.m_bloomA.texture->GetDesc(&desc);
        return desc.Width == 16 && desc.Height == 16 && desc.Format == DXGI_FORMAT_R11G11B10_FLOAT;
    }
    static bool redirected(const Filter& filter) { return filter.m_redirect; }
    static uint32_t pulse(const Filter& filter) { return filter.m_pulseId; }
};
}

namespace {

// Explicit GUIDs to avoid external uuid/dxguid link dependencies under mingw.
const GUID kIID_IDXGIFactory = {
    0x7b7166ec, 0x21c7, 0x44ae, {0xb2, 0x1a, 0xc9, 0xae, 0x32, 0x1a, 0xe3, 0x69}
};
const GUID kIID_IDXGIAdapter = {
    0x2411e7e1, 0x12ac, 0x4ccf, {0xbd, 0x14, 0x97, 0x98, 0xe8, 0x53, 0x4d, 0xc0}
};
// The software renderer, or a graphics card of this PC (build_proxy.py --hardware): "1" for the default one, or part of a name.
const char* const kCard = std::getenv("EU_SHADOW_PROXY_TEST_HARDWARE");
const bool kNamedCard = kCard && std::strcmp(kCard, "1");
const D3D_DRIVER_TYPE kDriver = kNamedCard ? D3D_DRIVER_TYPE_UNKNOWN : kCard ? D3D_DRIVER_TYPE_HARDWARE : D3D_DRIVER_TYPE_WARP;

IDXGIAdapter* TestAdapter() {
    if (!kNamedCard) return nullptr;
    static IDXGIAdapter* const found = [] {
        const GUID factoryId = {0x770aae78, 0xf26f, 0x4dba, {0xa8, 0x29, 0x25, 0x3c, 0x83, 0xd1, 0xb3, 0x87}};  // IDXGIFactory1
        const auto create = reinterpret_cast<HRESULT(WINAPI*)(REFIID, void**)>(
            reinterpret_cast<void*>(GetProcAddress(LoadLibraryW(L"dxgi.dll"), "CreateDXGIFactory1")));
        IDXGIFactory1* factory = nullptr;
        IDXGIAdapter* adapter = nullptr;
        if (create && SUCCEEDED(create(factoryId, reinterpret_cast<void**>(&factory)))) {
            for (UINT i = 0; SUCCEEDED(factory->EnumAdapters(i, &adapter)); ++i) {
                DXGI_ADAPTER_DESC desc{};
                char name[128 * 3]{};
                adapter->GetDesc(&desc);
                WideCharToMultiByte(CP_UTF8, 0, desc.Description, -1, name, sizeof(name) - 1, nullptr, nullptr);
                if (std::strstr(name, kCard)) return adapter;
                adapter->Release();
            }
        }
        std::fprintf(stderr, "No graphics card has \"%s\" in its name\n", kCard);
        std::exit(1);
    }();
    return found;
}

const GUID kIID_IDXGIDevice = {
    0x54ec77fa, 0x1377, 0x44e6, {0x8c, 0x32, 0x88, 0xfd, 0x5f, 0x44, 0xc8, 0x4c}
};
const GUID kIID_IDXGIDevice1 = {
    0x77db970f, 0x6276, 0x48ba, {0xba, 0x28, 0x07, 0x01, 0x43, 0xb4, 0x39, 0x2c}
};
const GUID kIID_ID3D11Device = {
    0xdb6f6ddb, 0xac77, 0x4e88, {0x82, 0x53, 0x81, 0x9d, 0xf9, 0xbb, 0xf1, 0x40}
};
const GUID kIID_ID3D11DeviceContext1 = {
    0xbb2c6faa, 0xb5fb, 0x4082, {0x8e, 0x6b, 0x38, 0x8b, 0x8c, 0xfa, 0x90, 0xe1}
};
const GUID kIID_ID3DUserDefinedAnnotation = {
    0xb2daad8b, 0x03d4, 0x4dbf, {0x95, 0xeb, 0x32, 0xab, 0x4b, 0x63, 0xd0, 0xab}
};

using PFN_D3D11CreateDevice = HRESULT(WINAPI*)(
    IDXGIAdapter*, D3D_DRIVER_TYPE, HMODULE, UINT, const D3D_FEATURE_LEVEL*,
    UINT, UINT, ID3D11Device**, D3D_FEATURE_LEVEL*, ID3D11DeviceContext**);

using PFN_D3D11CreateDeviceAndSwapChain = HRESULT(WINAPI*)(
    IDXGIAdapter*, D3D_DRIVER_TYPE, HMODULE, UINT, const D3D_FEATURE_LEVEL*,
    UINT, UINT, const DXGI_SWAP_CHAIN_DESC*, IDXGISwapChain**,
    ID3D11Device**, D3D_FEATURE_LEVEL*, ID3D11DeviceContext**);

using PFN_D3DPerformance_GetStatus = DWORD(WINAPI*)(HWND);

using PFN_D3DCompile = HRESULT(WINAPI*)(
    LPCVOID, SIZE_T, LPCSTR, const D3D_SHADER_MACRO*, ID3DInclude*,
    LPCSTR, LPCSTR, UINT, UINT, ID3DBlob**, ID3DBlob**);

#define CHECK(cond, msg)                                                       \
    do {                                                                       \
        if (!(cond)) {                                                         \
            std::fprintf(stderr, "[FAIL] %s (line %d)\n", (msg), __LINE__);    \
            return 1;                                                          \
        }                                                                      \
    } while (0)

#define CHECK_HR(hr, msg)                                                      \
    do {                                                                       \
        HRESULT _hr = (hr);                                                    \
        if (FAILED(_hr)) {                                                     \
            std::fprintf(stderr, "[FAIL] %s: HRESULT=0x%08lX (line %d)\n",     \
                         (msg), static_cast<unsigned long>(_hr), __LINE__);    \
            return 1;                                                          \
        }                                                                      \
    } while (0)

template <typename T>
void SafeRelease(T*& ptr) {
    if (ptr) {
        ptr->Release();
        ptr = nullptr;
    }
}

bool ReadFileBytes(const wchar_t* path, uint8_t** outBuf, size_t* outSize) {
    HANDLE file = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ, nullptr,
                              OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) {
        return false;
    }
    LARGE_INTEGER li{};
    if (!GetFileSizeEx(file, &li) || li.QuadPart <= 0 || li.QuadPart > 64 * 1024 * 1024) {
        CloseHandle(file);
        return false;
    }
    size_t sz = static_cast<size_t>(li.QuadPart);
    uint8_t* buf = static_cast<uint8_t*>(std::malloc(sz));
    if (!buf) {
        CloseHandle(file);
        return false;
    }
    DWORD readBytes = 0;
    BOOL ok = ReadFile(file, buf, static_cast<DWORD>(sz), &readBytes, nullptr);
    CloseHandle(file);
    if (!ok || readBytes != sz) {
        std::free(buf);
        return false;
    }
    *outBuf = buf;
    *outSize = sz;
    return true;
}

bool ReadDepth24TwoPixels(ID3D11DeviceContext* ctx,
                          ID3D11Texture2D* tex, ID3D11Texture2D* staging,
                          UINT x1, UINT y1, float* out1,
                          UINT x2, UINT y2, float* out2) {
    ctx->CopyResource(staging, tex);
    D3D11_MAPPED_SUBRESOURCE mapped{};
    if (FAILED(ctx->Map(staging, 0, D3D11_MAP_READ, 0, &mapped))) {
        return false;
    }
    const uint8_t* base = static_cast<const uint8_t*>(mapped.pData);
    uint32_t raw1 = *reinterpret_cast<const uint32_t*>(base + static_cast<size_t>(y1) * mapped.RowPitch + static_cast<size_t>(x1) * 4);
    uint32_t raw2 = *reinterpret_cast<const uint32_t*>(base + static_cast<size_t>(y2) * mapped.RowPitch + static_cast<size_t>(x2) * 4);
    ctx->Unmap(staging, 0);
    *out1 = static_cast<float>(raw1 & 0x00FFFFFFu) / 16777215.0f;
    *out2 = static_cast<float>(raw2 & 0x00FFFFFFu) / 16777215.0f;
    return true;
}

// Front-facing (clockwise) full-viewport quad at depth 0.5; FrontCullCasterVS lists its hash.
const char* const kVsCullSrc =
    "float4 main(uint vid : SV_VertexID) : SV_Position {\n"
    "    float2 pos[6] = {\n"
    "        float2(-1.0, -1.0), float2(-1.0,  1.0), float2( 1.0,  1.0),\n"
    "        float2(-1.0, -1.0), float2( 1.0,  1.0), float2( 1.0, -1.0)\n"
    "    };\n"
    "    return float4(pos[vid], 0.5, 1.0);\n"
    "}\n";

const char* const kPsCmpSrc =
    "Texture2D<float> t0 : register(t0);\n"
    "SamplerComparisonState s0 : register(s0);\n"
    "float4 main() : SV_Target {\n"
    "    float lit = t0.SampleCmpLevelZero(s0, float2(0.75, 1.0 / 6.0), 0.20);\n"
    "    float shadowed = t0.SampleCmpLevelZero(s0, float2(0.75, 1.0 / 6.0), 0.30);\n"
    "    float outside = t0.SampleCmpLevelZero(s0, float2(0.25, 1.0 / 6.0), 0.50);\n"
    "    return float4(lit, shadowed, outside, 1.0);\n"
    "}\n";

uint64_t Fnv1a64(const void* data, size_t length) {
    const uint8_t* p = static_cast<const uint8_t*>(data);
    uint64_t h = 0xcbf29ce484222325ull;
    for (size_t i = 0; i < length; ++i) {
        h ^= p[i];
        h *= 0x100000001b3ull;
    }
    return h;
}

LRESULT CALLBACK DummyWndProc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam) {
    return DefWindowProcW(hwnd, msg, wParam, lParam);
}

}  // namespace

void Publish(volatile cinema::StateShm* view, DWORD pid, bool active = true, float glow = 0) {
    ++view->seq;
    MemoryBarrier();
    view->magic = cinema::kMagic;
    view->version = cinema::kVersion;
    view->pid = pid;
    view->active = active;
    view->halation = glow;
    ++view->pulseId;
    view->strength = view->contrast = view->vignette = view->saturation = 1.0f;
    for (int i = 0; i < 3; ++i) view->shadowTint[i] = view->lightTint[i] = 0.5f;
    MemoryBarrier();
    ++view->seq;
}

// Draws nothing with `ps` bound (the cinema pass still follows a grading shader), then reads two texels.
bool DrawAndRead(ID3D11DeviceContext* ctx, ID3D11RenderTargetView* rtv, ID3D11Texture2D* target,
                 ID3D11Texture2D* staging, ID3D11PixelShader* ps, uint32_t* centre, uint32_t* corner) {
    // Every channel is away from the half step between two bytes, where graphics cards round differently.
    const float grey[4] = {128.0f / 255.0f, 0.45f, 0.4f, 1.0f};
    ctx->ClearRenderTargetView(rtv, grey);
    ctx->PSSetShader(ps, nullptr, 0);
    ctx->Draw(0, 0);
    ctx->CopyResource(staging, target);
    D3D11_MAPPED_SUBRESOURCE mapped{};
    if (FAILED(ctx->Map(staging, 0, D3D11_MAP_READ, 0, &mapped))) {
        return false;
    }
    const uint8_t* base = static_cast<const uint8_t*>(mapped.pData);
    *centre = *reinterpret_cast<const uint32_t*>(base + 32 * mapped.RowPitch + 32 * 4);
    *corner = *reinterpret_cast<const uint32_t*>(base);
    ctx->Unmap(staging, 0);
    return true;
}

int CheckCinema(PFN_D3D11CreateDevice pCreateDevice, PFN_D3DCompile pD3DCompile, const wchar_t* gradingPath) {
    uint8_t* grading = nullptr;
    size_t gradingSize = 0;
    CHECK(ReadFileBytes(gradingPath, &grading, &gradingSize), "Failed to read --check-cinema file");
    wchar_t name[64];
    std::swprintf(name, 64, L"Local\\WotGimCinema_%lu", GetCurrentProcessId());
    HANDLE mapping = CreateFileMappingW(INVALID_HANDLE_VALUE, nullptr, PAGE_READWRITE, 0, 96, name);
    CHECK(mapping, "Cinema mapping failed");
    volatile auto* state = static_cast<cinema::StateShm*>(MapViewOfFile(mapping, FILE_MAP_ALL_ACCESS, 0, 0, 96));
    CHECK(state, "Cinema view failed");

    const D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
    ID3D11Device* device = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    CHECK_HR(pCreateDevice(TestAdapter(), kDriver, nullptr, 0, &level, 1, D3D11_SDK_VERSION, &device,
                           nullptr, &ctx), "D3D11CreateDevice(WARP) failed");
    ID3D11PixelShader* gradingPs = nullptr;
    CHECK_HR(device->CreatePixelShader(grading, gradingSize, nullptr, &gradingPs), "Grading PS rejected");
    std::free(grading);

    const char* plainSrc = "float4 main() : SV_Target { return 0.25; }";
    const char* vsSrc = "float4 main(uint id : SV_VertexID) : SV_Position { return float4(0, 0, 0, 1); }";
    ID3DBlob* blob = nullptr;
    ID3D11PixelShader* plainPs = nullptr;
    ID3D11VertexShader* vs = nullptr;
    CHECK_HR(pD3DCompile(plainSrc, std::strlen(plainSrc), "plain", nullptr, nullptr, "main", "ps_5_0", 0, 0, &blob,
                         nullptr), "D3DCompile(plain) failed");
    CHECK_HR(device->CreatePixelShader(blob->GetBufferPointer(), blob->GetBufferSize(), nullptr, &plainPs),
             "Plain PS failed");
    SafeRelease(blob);
    CHECK_HR(pD3DCompile(vsSrc, std::strlen(vsSrc), "vs", nullptr, nullptr, "main", "vs_5_0", 0, 0, &blob, nullptr),
             "D3DCompile(vs) failed");
    CHECK_HR(device->CreateVertexShader(blob->GetBufferPointer(), blob->GetBufferSize(), nullptr, &vs), "VS failed");
    SafeRelease(blob);

    D3D11_TEXTURE2D_DESC desc{};
    desc.Width = desc.Height = 64;
    desc.MipLevels = desc.ArraySize = 1;
    desc.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
    desc.SampleDesc.Count = 1;
    desc.Usage = D3D11_USAGE_DEFAULT;
    desc.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
    ID3D11Texture2D* target = nullptr;
    ID3D11Texture2D* staging = nullptr;
    ID3D11RenderTargetView* rtv = nullptr;
    ID3D11ShaderResourceView* marker = nullptr;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &target), "Target failed");
    CHECK_HR(device->CreateRenderTargetView(target, nullptr, &rtv), "RTV failed");
    desc.BindFlags = D3D11_BIND_SHADER_RESOURCE;
    ID3D11Texture2D* other = nullptr;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &other), "Marker texture failed");
    CHECK_HR(device->CreateShaderResourceView(other, nullptr, &marker), "Marker SRV failed");
    desc.BindFlags = 0;
    desc.Usage = D3D11_USAGE_STAGING;
    desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &staging), "Staging failed");

    // The game's state around the grading draw, which the cinema pass must give back.
    D3D11_BLEND_DESC blendDesc{};
    blendDesc.RenderTarget[0].RenderTargetWriteMask = D3D11_COLOR_WRITE_ENABLE_ALL;
    ID3D11BlendState* blend = nullptr;
    CHECK_HR(device->CreateBlendState(&blendDesc, &blend), "Blend failed");
    const float factor[4] = {0.1f, 0.2f, 0.3f, 0.4f};
    const D3D11_VIEWPORT half = {0.0f, 0.0f, 32.0f, 64.0f, 0.0f, 1.0f};
    ctx->OMSetRenderTargets(1, &rtv, nullptr);
    ctx->OMSetBlendState(blend, factor, 0x0fu);
    ctx->RSSetViewports(1, &half);
    ctx->PSSetShaderResources(0, 1, &marker);
    ctx->PSSetShaderResources(1, 1, &marker);
    ctx->VSSetShader(vs, nullptr, 0);
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_POINTLIST);

    const uint32_t clearColour = 0xff807366u;  // B8G8R8A8 of (0.5, 0.45, 0.4, 1)
    uint32_t centre = 0, corner = 0;
    CHECK(DrawAndRead(ctx, rtv, target, staging, gradingPs, &centre, &corner), "Read failed");
    CHECK(centre == clearColour && corner == clearColour, "Picture changed with no active studio");

    Publish(state, GetCurrentProcessId());
    CHECK(DrawAndRead(ctx, rtv, target, staging, plainPs, &centre, &corner), "Read failed");
    CHECK(centre == clearColour, "Cinema pass ran after a shader that is not colour grading");
    CHECK(DrawAndRead(ctx, rtv, target, staging, gradingPs, &centre, &corner), "Read failed");
    CHECK(centre != clearColour, "Cinema pass did not run with active studio");
    const int centreGreen = (centre >> 8) & 0xff;
    const int cornerGreen = (corner >> 8) & 0xff;
    CHECK(cornerGreen + 8 < centreGreen, "No vignette in the corner");

    ID3D11PixelShader* ps = nullptr;
    ID3D11BlendState* gotBlend = nullptr;
    ID3D11ShaderResourceView* gotSrv = nullptr;
    float gotFactor[4]{};
    UINT gotMask = 0, viewports = 4;
    D3D11_VIEWPORT gotViewports[4]{};
    D3D11_PRIMITIVE_TOPOLOGY topology{};
    ctx->PSGetShader(&ps, nullptr, nullptr);
    ctx->OMGetBlendState(&gotBlend, gotFactor, &gotMask);
    ctx->PSGetShaderResources(0, 1, &gotSrv);
    ctx->RSGetViewports(&viewports, gotViewports);
    ctx->IAGetPrimitiveTopology(&topology);
    CHECK(gotBlend == blend && gotMask == 0x0fu && gotFactor[3] == 0.4f, "Cinema pass lost the blend state");
    CHECK(gotSrv == marker, "Cinema pass lost texture slot 0");
    CHECK(viewports == 1 && gotViewports[0].Width == 32.0f, "Cinema pass lost the viewport");
    CHECK(topology == D3D11_PRIMITIVE_TOPOLOGY_POINTLIST, "Cinema pass lost the topology");
    SafeRelease(ps);
    SafeRelease(gotBlend);
    SafeRelease(gotSrv);
    ctx->PSGetShaderResources(1, 1, &gotSrv);
    CHECK(gotSrv == marker, "Cinema pass lost texture slot 1");
    SafeRelease(gotSrv);

    Publish(state, GetCurrentProcessId() + 1);
    CHECK(DrawAndRead(ctx, rtv, target, staging, gradingPs, &centre, &corner), "Read failed");
    CHECK(centre == clearColour, "Cinema pass ran from a foreign PID");

    Publish(state, GetCurrentProcessId());
    CHECK(DrawAndRead(ctx, rtv, target, staging, gradingPs, &centre, &corner), "Read failed");
    CHECK(centre != clearColour, "Cinema pass did not come back");
    Publish(state, GetCurrentProcessId(), false);
    CHECK(DrawAndRead(ctx, rtv, target, staging, gradingPs, &centre, &corner), "Read failed");
    CHECK(centre == clearColour, "Cinema pass still ran after deactivation");

    // Exercise the same filter directly with a deterministic grading output.
    ctx->PSSetShader(plainPs, nullptr, 0);
    const D3D11_VIEWPORT full = {0, 0, 64, 64, 0, 1};
    ctx->RSSetViewports(1, &full);
    cinema::Filter filter;
    using Test = cinema::FilterTest;
    uint32_t square[64][64] = {};
    for (int y = 24; y < 40; ++y)
        for (int x = 24; x < 40; ++x) square[y][x] = 0xffffffff;
    for (int i = 0; i < 4; ++i) {
        Publish(state, GetCurrentProcessId(), true, i == 3 ? 0 : 1);
        auto* output = filter.BeforeGrading(device, ctx);
        CHECK(output && Test::redirected(filter), "Expected zero-copy grading");
        ID3D11RenderTargetView* redirected = nullptr;
        ctx->OMGetRenderTargets(1, &redirected, nullptr);
        CHECK(redirected && redirected != output, "Original target still bound");
        ID3D11Resource* scene = nullptr;
        redirected->GetResource(&scene);
        ctx->UpdateSubresource(scene, 0, nullptr, square, 256, 0);
        SafeRelease(scene);
        SafeRelease(redirected);
        filter.AfterGrading(ctx, output);
        CHECK(state->proxyAck == state->seq && Test::pulse(filter) == state->pulseId, "Lost cinema pulse");
        CHECK(Test::bloom(filter) == (i != 3), "Incorrect bloom lifetime");
        ctx->CopyResource(staging, target);
        D3D11_MAPPED_SUBRESOURCE read{};
        CHECK_HR(ctx->Map(staging, 0, D3D11_MAP_READ, 0, &read), "Cinema readback failed");
        auto* row = static_cast<uint8_t*>(read.pData) + 32 * read.RowPitch;
        CHECK(row[32*4+2] > 245 && row[2] < 15, "Graded square not preserved");
        if (i != 3) {
            CHECK(row[42*4+2] > row[42*4+1] && row[42*4+1] > row[42*4], "Expected warm halo");
            for (int x = 40; x < 56; ++x)
                CHECK(row[x*4+2] >= row[x*4+6], "Non-monotone halo");
        } else {
            CHECK(row[42*4+2] < 15, "Glow remained with halation off");
        }
        ctx->Unmap(staging, 0);
    }
    Publish(state, GetCurrentProcessId(), true, 1);
    auto* output = filter.BeforeGrading(device, ctx);
    CHECK(output && Test::quarterSize(filter), "Missing quarter-resolution float targets");
    filter.AfterGrading(ctx, output);
    ++state->seq;
    state->active = 0;
    output = filter.BeforeGrading(device, ctx);
    CHECK(output, "Torn publication replaced stable state");
    filter.AfterGrading(ctx, output);
    MemoryBarrier();
    ++state->seq;
    CHECK(!filter.BeforeGrading(device, ctx) && Test::released(filter), "Cinema VRAM retained");
    filter.Release();
    std::printf("[PASS] grading redirect, quarter-res halo, pulse sequence and target release\n");
    UnmapViewOfFile(const_cast<cinema::StateShm*>(state));
    CloseHandle(mapping);
    SafeRelease(blend);
    SafeRelease(marker);
    SafeRelease(other);
    SafeRelease(staging);
    SafeRelease(rtv);
    SafeRelease(target);
    SafeRelease(vs);
    SafeRelease(plainPs);
    SafeRelease(gradingPs);
    SafeRelease(ctx);
    SafeRelease(device);
    std::printf("[PASS] cinema filter: runs after colour grading only with active replay mapping\n");
    return 0;
}

// ---- Own-tank screen-space shadows (own_tank_sss.cpp) ----

struct SssShm {  // own_tank_sss.h OwnTankShm, as mod_wotgim_own_tank.py writes it
    uint32_t magic, version, pid, seq;
    uint64_t timestampMs;
    uint32_t flags, obbCount;  // flags: 1 = own-tank boxes valid, 2 = a replay is playing
    float obbs[3][16];
};
static_assert(sizeof(SssShm) == 224, "SssShm must match the 224-byte tracker layout");

constexpr UINT kSssW = 640;
constexpr UINT kSssH = 360;
constexpr float kSssFar = 25000.0f;

// One receiver patch at 5 m (60 x 20 px) with a closer tank occluder strip 3..15 px toward the sun.
struct SssPatch {
    int x, y;          // receiver's left edge and top row (the probed pixel is (x, y + 10))
    uint8_t matId;     // receiver material (5 = live tank)
    float normalX;     // receiver world normal = (normalX, 0, 0); the sun is toward -X
};

void FillSssScene(uint32_t* gb0, uint32_t* gb1, float* hiz, const SssPatch* patches, int count) {
    for (UINT i = 0; i < kSssW * kSssH; ++i) {
        gb0[i] = 0x00808080u;  // material 0
        gb1[i] = 0x00808080u;  // normal (0, 0, 0): never read for material 0
        hiz[i] = 50.0f / kSssFar;
    }
    auto encodeNormal = [](float nx) {
        const uint32_t r = static_cast<uint32_t>(std::lround((nx * 0.5f + 0.5f) * 255.0f));
        return (r << 16) | (128u << 8) | 128u;  // B8G8R8A8: byte 2 = R = x, G = y, B = z
    };
    for (int p = 0; p < count; ++p) {
        const SssPatch& patch = patches[p];
        for (int y = patch.y; y < patch.y + 20; ++y) {
            for (int x = patch.x - 15; x < patch.x + 60; ++x) {
                const size_t i = static_cast<size_t>(y) * kSssW + static_cast<size_t>(x);
                const bool occluder = x < patch.x - 3;
                if (x >= patch.x - 3 && x < patch.x) {
                    continue;  // gap between occluder and receiver keeps the background
                }
                gb0[i] = (static_cast<uint32_t>(occluder ? 5u : patch.matId) << 24) | 0x808080u;
                gb1[i] = encodeNormal(occluder ? -1.0f : patch.normalX);
                hiz[i] = (occluder ? 4.965f : 5.0f) / kSssFar;
            }
        }
    }
}

struct SssRig {
    ID3D11Device* device = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    ID3D11Texture2D* gb[4] = {};
    ID3D11RenderTargetView* gbRtv[4] = {};
    ID3D11Texture2D* hizTex = nullptr;
    ID3D11ShaderResourceView* hiz = nullptr;
    ID3D11Texture2D* atlasTex = nullptr;
    ID3D11ShaderResourceView* atlas = nullptr;
    ID3D11Texture2D* target = nullptr;
    ID3D11RenderTargetView* targetRtv = nullptr;
    ID3D11Texture2D* staging = nullptr;
    ID3D11Buffer* perFrame = nullptr;
    ID3D11Buffer* perView = nullptr;
    ID3D11VertexShader* vs = nullptr;
    ID3D11PixelShader* stockPs = nullptr;  // stands in for dynamic_shadows: R = 0 (lit), G = 0.5, B = 0.25

    ~SssRig() {
        for (int i = 0; i < 4; ++i) {
            SafeRelease(gbRtv[i]);
            SafeRelease(gb[i]);
        }
        SafeRelease(hiz);
        SafeRelease(hizTex);
        SafeRelease(atlas);
        SafeRelease(atlasTex);
        SafeRelease(targetRtv);
        SafeRelease(target);
        SafeRelease(staging);
        SafeRelease(perFrame);
        SafeRelease(perView);
        SafeRelease(vs);
        SafeRelease(stockPs);
        SafeRelease(ctx);
        SafeRelease(device);
    }
};

enum class SssEnd { TargetChange, PlainDraw };

// G-buffer pass, then two dynamic-shadow draws (the second overwrites the first), then the run ends.
// Reads back the target's B8G8R8A8 texels at the probes.
bool RunSssFrame(SssRig& rig, SssEnd end, const int (*probes)[2], int probeCount, uint32_t* out) {
    ID3D11DeviceContext* ctx = rig.ctx;
    ctx->OMSetRenderTargets(4, rig.gbRtv, nullptr);
    ctx->OMSetRenderTargets(1, &rig.targetRtv, nullptr);
    const D3D11_VIEWPORT vp = {0.0f, 0.0f, static_cast<float>(kSssW), static_cast<float>(kSssH), 0.0f, 1.0f};
    ID3D11ShaderResourceView* srvs[3] = {rig.hiz, rig.atlas, rig.atlas};
    ID3D11Buffer* cbs[2] = {rig.perFrame, rig.perView};
    ctx->RSSetViewports(1, &vp);
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    ctx->VSSetShader(rig.vs, nullptr, 0);
    ctx->PSSetShader(rig.stockPs, nullptr, 0);
    ctx->PSSetShaderResources(0, 3, srvs);
    ctx->PSSetConstantBuffers(1, 2, cbs);
    ctx->OMSetBlendState(nullptr, nullptr, 0xffffffffu);
    ctx->Draw(3, 0);
    ctx->Draw(3, 0);
    if (end == SssEnd::PlainDraw) {
        ID3D11ShaderResourceView* none[2] = {};
        ctx->PSSetShaderResources(1, 2, none);
        ctx->Draw(0, 0);
    } else {
        ctx->OMSetRenderTargets(0, nullptr, nullptr);
    }
    ctx->CopyResource(rig.staging, rig.target);
    if (end == SssEnd::PlainDraw) {
        ctx->OMSetRenderTargets(0, nullptr, nullptr);  // must not run the pass a second time
    }
    D3D11_MAPPED_SUBRESOURCE mapped{};
    if (FAILED(ctx->Map(rig.staging, 0, D3D11_MAP_READ, 0, &mapped))) {
        return false;
    }
    const uint8_t* base = static_cast<const uint8_t*>(mapped.pData);
    for (int i = 0; i < probeCount; ++i) {
        out[i] = *reinterpret_cast<const uint32_t*>(
            base + static_cast<size_t>(probes[i][1]) * mapped.RowPitch + static_cast<size_t>(probes[i][0]) * 4);
    }
    ctx->Unmap(rig.staging, 0);
    return true;
}

int SssRed(uint32_t texel) { return static_cast<int>((texel >> 16) & 0xffu); }

// Fast TAA: the game's taa#9, #1 and #10 (real bytecode from the client) through the proxy on a flat scene.
// mode 0 = FastTAA=0: the game's passes run. 1 = FastTAA=1, TAAJitter=16: V8. #9 is skipped (its target keeps a
// sentinel) although the game maps a constant buffer before #1, the game's history stays untouched, and the offset table
// (a copy in this EXE) goes through 16 positions and back. 2 = FastTAA=1 with a copy just before #1: #9 must be drawn
// after all. 3 and 4 = as 1, but V8's textures or shaders cannot be made: V5.5.2 runs and counts samples in the game's history.
// 5 = as 1, but with a detailed moving picture, depth, motion and smoke. Every frame goes to result.bin, for build_proxy.py to
// compare the main shaders with one brand's (--vendor).
// In modes 1, 3, 4 and 5 the screen size changes after 8 frames (new textures, history starts over) and the camera cuts from
// a near to a far, 10 % brighter scene after 12 (the kept depth must drop the history).
// V8 then sees the light fade by 30 % and stand still: the whole picture, its border too, must end up at the scene's colour
// (8-bit history without a changing dither stops short, by a different amount in each pixel).
// Every mode gives the flat scene back and leaves the game's state as it was bound.
alignas(16) volatile float g_jitterTable[8] = {-0.125f, -0.375f, 0.375f, -0.125f, 0.125f, 0.375f, -0.375f, 0.125f};

HRESULT STDMETHODCALLTYPE FailComputeShader(ID3D11Device*, const void*, SIZE_T, ID3D11ClassLinkage*, ID3D11ComputeShader**) {
    return E_OUTOFMEMORY;
}

using CreateTexture2DFn = HRESULT(STDMETHODCALLTYPE*)(ID3D11Device*, const D3D11_TEXTURE2D_DESC*,
                                                     const D3D11_SUBRESOURCE_DATA*, ID3D11Texture2D**);
CreateTexture2DFn g_createTexture2D = nullptr;

HRESULT STDMETHODCALLTYPE FailUavTexture(ID3D11Device* device, const D3D11_TEXTURE2D_DESC* desc,
                                         const D3D11_SUBRESOURCE_DATA* data, ID3D11Texture2D** texture) {
    return desc->BindFlags & D3D11_BIND_UNORDERED_ACCESS ? E_OUTOFMEMORY : g_createTexture2D(device, desc, data, texture);
}

using GetAdapterDescFn = HRESULT(STDMETHODCALLTYPE*)(IDXGIAdapter*, DXGI_ADAPTER_DESC*);
GetAdapterDescFn g_getAdapterDesc = nullptr;

UINT g_vendor = 0;  // --vendor: the card says it is this brand's

HRESULT STDMETHODCALLTYPE VendorAdapterDesc(IDXGIAdapter* adapter, DXGI_ADAPTER_DESC* desc) {
    const HRESULT hr = g_getAdapterDesc(adapter, desc);
    if (SUCCEEDED(hr)) desc->VendorId = g_vendor;
    return hr;
}

bool ReplaceMethod(IUnknown* object, int slot, void* replacement, void** original) {
    void** entry = *reinterpret_cast<void***>(object) + slot;
    DWORD old = 0;
    if (!VirtualProtect(entry, sizeof(*entry), PAGE_READWRITE, &old)) return false;
    if (original) *original = *entry;
    *entry = replacement;
    VirtualProtect(entry, sizeof(*entry), old, &old);
    return true;
}

// Swaps one method of the system's device (or of its adapter), which the proxy's device calls. All its devices share the table.
bool ReplaceDeviceMethod(int slot, void* replacement, void** original, bool ofAdapter = false) {
    wchar_t path[MAX_PATH];
    const UINT n = GetSystemDirectoryW(path, MAX_PATH);
    if (!n || n + 12 > MAX_PATH) return false;
    std::wcscat(path, L"\\d3d11.dll");
    HMODULE system = LoadLibraryW(path);
    const auto create = system ? reinterpret_cast<PFN_D3D11CreateDevice>(GetProcAddress(system, "D3D11CreateDevice")) : nullptr;
    ID3D11Device* device = nullptr;
    if (!create || FAILED(create(TestAdapter(), kDriver, nullptr, 0, nullptr, 0, D3D11_SDK_VERSION, &device, nullptr, nullptr))) {
        return false;
    }
    IDXGIDevice* dxgi = nullptr;
    IDXGIAdapter* adapter = nullptr;
    const bool ok = !ofAdapter ? ReplaceMethod(device, slot, replacement, original)
        : SUCCEEDED(device->QueryInterface(kIID_IDXGIDevice, reinterpret_cast<void**>(&dxgi))) &&
              SUCCEEDED(dxgi->GetAdapter(&adapter)) && ReplaceMethod(adapter, slot, replacement, original);
    SafeRelease(adapter);
    SafeRelease(dxgi);
    device->Release();
    return ok;
}

int CheckFastTaa(PFN_D3D11CreateDevice pCreateDevice, PFN_D3DCompile pD3DCompile, const wchar_t* folder, int mode) {
    const bool fast = mode != 0 && mode != 2;
    const bool points = mode == 1 || mode == 5;
    const bool detailed = mode == 5;
    std::FILE* frames = nullptr;
    if (detailed) {
        wchar_t path[MAX_PATH];
        std::swprintf(path, MAX_PATH, L"%ls\\result.bin", folder);
        frames = _wfopen(path, L"wb");
        CHECK(frames, "Could not write result.bin");
    }
    uint32_t seed = 1;
    const auto noise = [&seed] {  // 0 to 1
        seed = seed * 1664525u + 1013904223u;
        return static_cast<float>(seed >> 8) / 16777216.0f;
    };
    float jitterBefore[8];
    for (int i = 0; i < 8; ++i) jitterBefore[i] = g_jitterTable[i];
    uint32_t positions = 0;  // one bit per 1/16 pixel in x
    if (mode == 3) {  // slots of ID3D11Device: 5 = CreateTexture2D, 18 = CreateComputeShader
        CHECK(ReplaceDeviceMethod(5, reinterpret_cast<void*>(FailUavTexture), reinterpret_cast<void**>(&g_createTexture2D)),
              "Could not make V8's textures fail");
    } else if (mode == 4) {
        CHECK(ReplaceDeviceMethod(18, reinterpret_cast<void*>(FailComputeShader), nullptr), "Could not make V8's shaders fail");
    }
    const wchar_t* names[4] = {L"pre.dxbc", L"resolve.dxbc", L"output.dxbc", L"particles.dxbc"};
    const D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
    ID3D11Device* device = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    CHECK_HR(pCreateDevice(TestAdapter(), kDriver, nullptr, 0, &level, 1, D3D11_SDK_VERSION, &device,
                           nullptr, &ctx), "D3D11CreateDevice(WARP) failed");
    ID3D11PixelShader* ps[4] = {};
    for (int i = 0; i < 4; ++i) {
        wchar_t path[MAX_PATH];
        std::swprintf(path, MAX_PATH, L"%ls\\%ls", folder, names[i]);
        uint8_t* bytes = nullptr;
        size_t size = 0;
        CHECK(ReadFileBytes(path, &bytes, &size), "Failed to read a TAA stage");
        CHECK_HR(device->CreatePixelShader(bytes, size, nullptr, &ps[i]), "TAA stage rejected");
        std::free(bytes);
    }
    const char* vsSrc =
        "struct O { float4 p : SV_Position; float3 t0 : TEXCOORD0; float2 uv : TEXCOORD1; };\n"
        "O main(uint id : SV_VertexID) { float2 uv = float2((id << 1) & 2, id & 2); O o;\n"
        "  o.p = float4(uv * float2(2, -2) + float2(-1, 1), 0, 1); o.t0 = 0; o.uv = uv; return o; }\n";
    ID3DBlob* blob = nullptr;
    ID3D11VertexShader* vs = nullptr;
    CHECK_HR(pD3DCompile(vsSrc, std::strlen(vsSrc), "vs", nullptr, nullptr, "main", "vs_5_0", 0, 0, &blob, nullptr),
             "D3DCompile(vs) failed");
    CHECK_HR(device->CreateVertexShader(blob->GetBufferPointer(), blob->GetBufferSize(), nullptr, &vs), "VS failed");
    SafeRelease(blob);

    UINT W = 64, H = 48;
    float scene[4] = {0.5f, 0.25f, 0.125f, 1.0f};
    const float sentinel[4] = {7.0f, 7.0f, 7.0f, 7.0f};
    D3D11_TEXTURE2D_DESC desc{};
    desc.Width = W;
    desc.Height = H;
    desc.MipLevels = desc.ArraySize = desc.SampleDesc.Count = 1;
    desc.Format = DXGI_FORMAT_R32G32B32A32_FLOAT;
    desc.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
    // 0 HDR, 1 pre (#9 target), 2/3 the game's history pair
    ID3D11Texture2D* tex[4] = {};
    ID3D11RenderTargetView* rtv[4] = {};
    ID3D11ShaderResourceView* srv[4] = {};
    auto make = [&](DXGI_FORMAT format, UINT w, UINT h, const void* data, UINT pitch, ID3D11ShaderResourceView** out) {
        D3D11_TEXTURE2D_DESC d = desc;
        d.Width = w;
        d.Height = h;
        d.Format = format;
        d.BindFlags = D3D11_BIND_SHADER_RESOURCE;
        D3D11_SUBRESOURCE_DATA init{data, pitch, 0};
        ID3D11Texture2D* t = nullptr;
        HRESULT hr = device->CreateTexture2D(&d, &init, &t);
        if (SUCCEEDED(hr)) hr = device->CreateShaderResourceView(t, nullptr, out);
        SafeRelease(t);
        return hr;
    };
    constexpr UINT kMaxPixels = 96 * 64;
    static float zeros[kMaxPixels * 2] = {};
    static float depth[2][kMaxPixels];
    for (float& d : depth[0]) d = 0.5f;
    for (float& d : depth[1]) d = 0.05f;
    static float motion[kMaxPixels * 2], smoke[kMaxPixels * 2], picture[kMaxPixels * 4];
    if (detailed) {
        for (int i = 0; i < 2; ++i) {
            for (UINT p = 0; p < kMaxPixels; ++p) depth[i][p] = (p / 7 % 3 ? 0.5f : 0.05f) * (1.0f + 0.1f * noise());
        }
        for (UINT p = 0; p < kMaxPixels * 2; ++p) {
            motion[p] = p / 128 % 2 ? 0.0f : (noise() - 0.5f) * 0.1f;  // up to 5 % of the screen
            smoke[p] = p / 64 % 4 ? 0.0f : 2.0f * noise();
        }
    }
    const float one = 1.0f;
    ID3D11ShaderResourceView *luminance = nullptr, *velocity = nullptr, *hiz = nullptr, *hizNear = nullptr, *stencil = nullptr;
    ID3D11ShaderResourceView *revealage = nullptr, *overdraw = nullptr, *accumulated = nullptr;
    CHECK_HR(make(DXGI_FORMAT_R32_FLOAT, 1, 1, &one, 4, &luminance), "Luminance failed");
    const auto makeSized = [&]() -> int {  // everything of the screen's size; a resize just leaks the old set
    desc.Width = W;
    desc.Height = H;
    for (int i = 0; i < 4; ++i) {
        CHECK_HR(device->CreateTexture2D(&desc, nullptr, &tex[i]), "Target failed");
        CHECK_HR(device->CreateRenderTargetView(tex[i], nullptr, &rtv[i]), "RTV failed");
        CHECK_HR(device->CreateShaderResourceView(tex[i], nullptr, &srv[i]), "SRV failed");
        ctx->ClearRenderTargetView(rtv[i], i == 0 ? scene : sentinel);
    }
    CHECK_HR(make(DXGI_FORMAT_R32G32_FLOAT, W, H, detailed ? motion : zeros, W * 8, &velocity), "Velocity failed");
    CHECK_HR(make(DXGI_FORMAT_R32_FLOAT, W, H, depth[0], W * 4, &hiz), "Hi-Z failed");
    CHECK_HR(make(DXGI_FORMAT_R32_FLOAT, W, H, depth[1], W * 4, &hizNear), "Near Hi-Z failed");
    D3D11_TEXTURE2D_DESC ds = desc;
    ds.Format = DXGI_FORMAT_R24G8_TYPELESS;
    ds.BindFlags = D3D11_BIND_DEPTH_STENCIL | D3D11_BIND_SHADER_RESOURCE;
    ID3D11Texture2D* dsTex = nullptr;
    CHECK_HR(device->CreateTexture2D(&ds, nullptr, &dsTex), "Stencil texture failed");
    D3D11_SHADER_RESOURCE_VIEW_DESC dsView{};
    dsView.Format = DXGI_FORMAT_X24_TYPELESS_G8_UINT;
    dsView.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
    dsView.Texture2D.MipLevels = 1;
    CHECK_HR(device->CreateShaderResourceView(dsTex, &dsView, &stencil), "Stencil SRV failed");
    // The particle composite (resolve_oit#4) with no particles: optical depth 0 leaves the HDR as it is.
    static uint16_t overdrawZeros[kMaxPixels] = {};
    CHECK_HR(make(DXGI_FORMAT_R32G32_FLOAT, W, H, detailed ? smoke : zeros, W * 8, &revealage), "Revealage failed");
    CHECK_HR(make(DXGI_FORMAT_R32G32_FLOAT, W, H, zeros, W * 8, &accumulated), "Accumulated colour failed");
    CHECK_HR(make(DXGI_FORMAT_R16_UINT, W, H, overdrawZeros, W * 2, &overdraw), "Overdraw failed");
    return 0;
    };
    if (makeSized()) return 1;
    D3D11_BLEND_DESC bd{};
    bd.RenderTarget[0].BlendEnable = TRUE;
    bd.RenderTarget[0].SrcBlend = bd.RenderTarget[0].SrcBlendAlpha = D3D11_BLEND_INV_SRC_ALPHA;
    bd.RenderTarget[0].DestBlend = bd.RenderTarget[0].DestBlendAlpha = D3D11_BLEND_SRC_ALPHA;
    bd.RenderTarget[0].BlendOp = bd.RenderTarget[0].BlendOpAlpha = D3D11_BLEND_OP_ADD;
    bd.RenderTarget[0].RenderTargetWriteMask = D3D11_COLOR_WRITE_ENABLE_ALL;
    ID3D11BlendState* oitBlend = nullptr;
    CHECK_HR(device->CreateBlendState(&bd, &oitBlend), "Blend state failed");

    // The game's constants: $Globals (taps, weights, tone mapper), PerFrame, PerScreen, PerView.
    float globals[16][4]{}, frame[9][4]{}, screen[1][4]{}, view[71][4]{};
    float dx = 1.0f / W, dy = 1.0f / H;
    const float offsets[5][4] = {{0, 0, -dx, -dy}, {0, -dy, dx, -dy}, {-dx, 0, dx, 0}, {-dx, dy, 0, dy}, {dx, dy, 0, 0}};
    std::memcpy(&globals[1], offsets, sizeof(offsets));
    globals[6][0] = 1.0f;   // reconstruction filter: the centre tap
    for (int i = 0; i < 9; ++i) globals[9 + i / 4][i % 4] = 1.0f / 9.0f;  // low-pass kernel
    globals[12][0] = globals[12][1] = 1.0f;  // history at full resolution
    globals[15][0] = 0.17f;                  // tone mapper key, as captured
    frame[3][2] = dx;
    frame[3][3] = dy;
    frame[8][0] = frame[8][1] = 1.0f;
    screen[0][0] = W;
    screen[0][1] = H;
    screen[0][2] = dx;
    screen[0][3] = dy;
    view[69][0] = view[70][0] = 25000.0f;
    view[69][2] = 0.25f;
    ID3D11Buffer* cb[4] = {};
    const void* cbData[4] = {globals, frame, screen, view};
    const UINT cbSize[4] = {sizeof(globals), sizeof(frame), sizeof(screen), sizeof(view)};
    for (int i = 0; i < 4; ++i) {
        D3D11_BUFFER_DESC bd{};
        bd.ByteWidth = (cbSize[i] + 15) & ~15u;
        bd.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
        if (i == 0) {
            bd.Usage = D3D11_USAGE_DYNAMIC;
            bd.CPUAccessFlags = D3D11_CPU_ACCESS_WRITE;
        }
        D3D11_SUBRESOURCE_DATA init{cbData[i], 0, 0};
        CHECK_HR(device->CreateBuffer(&bd, &init, &cb[i]), "Constant buffer failed");
    }
    ID3D11Texture2D* scratch = nullptr;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &scratch), "Scratch failed");
    // The game clears its outline mask before TAA and overlays it after. Our TAA in between must not make the
    // skipper forget that the mask is empty: build_proxy.py expects a skip in the log.
    ID3D11Texture2D* maskTex = nullptr;
    ID3D11RenderTargetView* maskRtv = nullptr;
    ID3D11ShaderResourceView* maskSrv = nullptr;
    ID3D11PixelShader* overlayPs = nullptr;
    ID3D11BlendState* overlayBlend = nullptr;
    if (mode == 1) {
        D3D11_TEXTURE2D_DESC mask = desc;
        mask.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
        CHECK_HR(device->CreateTexture2D(&mask, nullptr, &maskTex), "Outline mask failed");
        CHECK_HR(device->CreateRenderTargetView(maskTex, nullptr, &maskRtv), "Outline mask RTV failed");
        CHECK_HR(device->CreateShaderResourceView(maskTex, nullptr, &maskSrv), "Outline mask SRV failed");
        wchar_t path[MAX_PATH];
        std::swprintf(path, MAX_PATH, L"%ls\\outline.dxbc", folder);
        uint8_t* bytes = nullptr;
        size_t size = 0;
        CHECK(ReadFileBytes(path, &bytes, &size), "Failed to read the outline overlay");
        CHECK_HR(device->CreatePixelShader(bytes, size, nullptr, &overlayPs), "Outline overlay rejected");
        std::free(bytes);
        D3D11_BLEND_DESC overlay = bd;
        overlay.RenderTarget[0].SrcBlend = D3D11_BLEND_SRC_ALPHA;
        overlay.RenderTarget[0].SrcBlendAlpha = D3D11_BLEND_ONE;
        overlay.RenderTarget[0].DestBlend = overlay.RenderTarget[0].DestBlendAlpha = D3D11_BLEND_INV_SRC_ALPHA;
        CHECK_HR(device->CreateBlendState(&overlay, &overlayBlend), "Overlay blend state failed");
    }
    D3D11_SAMPLER_DESC sd{};
    sd.Filter = D3D11_FILTER_MIN_MAG_MIP_POINT;
    sd.AddressU = sd.AddressV = sd.AddressW = D3D11_TEXTURE_ADDRESS_CLAMP;
    sd.MaxLOD = D3D11_FLOAT32_MAX;
    ID3D11SamplerState *pointS = nullptr, *linearS = nullptr;
    CHECK_HR(device->CreateSamplerState(&sd, &pointS), "Sampler failed");
    sd.Filter = D3D11_FILTER_MIN_MAG_MIP_LINEAR;
    CHECK_HR(device->CreateSamplerState(&sd, &linearS), "Sampler failed");

    D3D11_VIEWPORT vp = {0, 0, float(W), float(H), 0, 1};
    ctx->RSSetViewports(1, &vp);
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    ctx->VSSetShader(vs, nullptr, 0);
    ID3D11SamplerState* samplers[3] = {pointS, pointS, linearS};
    ctx->PSSetSamplers(0, 3, samplers);
    ctx->PSSetConstantBuffers(0, 4, cb);
    // Something of the game's in every kind of compute slot that V8 uses.
    const char* csSrc = "RWBuffer<float> o : register(u0); [numthreads(1, 1, 1)] void main() { o[0] = 1; }";
    CHECK_HR(pD3DCompile(csSrc, std::strlen(csSrc), "cs", nullptr, nullptr, "main", "cs_5_0", 0, 0, &blob, nullptr),
             "D3DCompile(cs) failed");
    ID3D11ComputeShader* gameCs = nullptr;
    if (mode != 4) {
        CHECK_HR(device->CreateComputeShader(blob->GetBufferPointer(), blob->GetBufferSize(), nullptr, &gameCs), "CS failed");
    }
    SafeRelease(blob);
    D3D11_BUFFER_DESC ud{};
    ud.ByteWidth = 16;
    ud.BindFlags = D3D11_BIND_UNORDERED_ACCESS;
    ID3D11Buffer* gameBuffer = nullptr;
    CHECK_HR(device->CreateBuffer(&ud, nullptr, &gameBuffer), "UAV buffer failed");
    D3D11_UNORDERED_ACCESS_VIEW_DESC uv{};
    uv.Format = DXGI_FORMAT_R32_FLOAT;
    uv.ViewDimension = D3D11_UAV_DIMENSION_BUFFER;
    uv.Buffer.NumElements = 4;
    ID3D11UnorderedAccessView* gameUav = nullptr;
    CHECK_HR(device->CreateUnorderedAccessView(gameBuffer, &uv, &gameUav), "Buffer UAV failed");
    ctx->CSSetShader(gameCs, nullptr, 0);
    ctx->CSSetUnorderedAccessViews(1, 1, &gameUav, nullptr);
    ctx->CSSetShaderResources(1, 1, &luminance);
    ctx->CSSetShaderResources(9, 1, &luminance);
    ctx->CSSetConstantBuffers(3, 1, &cb[1]);
    ctx->CSSetSamplers(2, 1, &pointS);
    ID3D11ShaderResourceView* none[5] = {};
    for (int f = 0; f < (points ? 96 : 16); ++f) {
        if (f >= 16) {
            const float light = 1.0f + 0.3f * std::max(0.0f, (40 - f) / 24.0f);
            const float lit[4] = {scene[0] * light, scene[1] * light, scene[2] * light, scene[3]};
            ctx->ClearRenderTargetView(rtv[0], lit);
        }
        if (fast && f == 12) {
            for (int c = 0; c < 3; ++c) scene[c] *= 1.1f;
            ctx->ClearRenderTargetView(rtv[0], scene);
        }
        positions |= 1u << static_cast<int>(g_jitterTable[2 * (f % 4)] * 16.0f + 7.5f);
        const int past = 2 + (f & 1), next = 3 - (f & 1);
        if (fast && f == 8) {
            W = 96;
            H = 64;
            if (makeSized()) return 1;
            vp.Width = float(W);
            vp.Height = float(H);
            ctx->RSSetViewports(1, &vp);
            const float size[4] = {vp.Width, vp.Height, 1.0f / vp.Width, 1.0f / vp.Height};
            ctx->UpdateSubresource(cb[2], 0, nullptr, size, 0, 0);
        }
        if (detailed) {  // blocks that move on by a pixel a frame, with grain and some very bright pixels
            for (UINT p = 0; p < W * H; ++p) {
                const UINT x = p % W + f, y = p / W;
                const float base = (x / 5 + y / 3) % 2 ? 0.1f : 0.8f, bright = noise() > 0.99f ? 50.0f : 1.0f;
                for (int c = 0; c < 4; ++c) picture[4 * p + c] = c == 3 ? 1.0f : base * bright * (0.5f + noise());
            }
            ctx->UpdateSubresource(tex[0], 0, nullptr, picture, W * 16, 0);
        }
        ID3D11ShaderResourceView* const sceneDepth = fast && f >= 8 && f < 12 ? hizNear : hiz;
        ctx->OMSetRenderTargets(1, &rtv[0], nullptr);  // particles: PerFrame in b0, PerScreen in b1
        ctx->OMSetBlendState(oitBlend, nullptr, 0xffffffffu);
        ID3D11Buffer* oitCb[2] = {cb[1], cb[2]};
        ctx->PSSetConstantBuffers(0, 2, oitCb);
        ID3D11ShaderResourceView* oit[5] = {sceneDepth, sceneDepth, accumulated, revealage, overdraw};
        ctx->PSSetShaderResources(0, 5, oit);
        ctx->PSSetShader(ps[3], nullptr, 0);
        ctx->Draw(3, 0);
        ctx->PSSetShaderResources(0, 5, none);
        ctx->OMSetBlendState(nullptr, nullptr, 0xffffffffu);
        ctx->PSSetConstantBuffers(0, 4, cb);
        const float empty[4] = {};
        if (maskRtv) ctx->ClearRenderTargetView(maskRtv, empty);
        ctx->OMSetRenderTargets(1, &rtv[1], nullptr);  // #9: HDR -> TAA space
        ID3D11ShaderResourceView* pre[2] = {srv[0], luminance};
        ctx->PSSetShaderResources(0, 2, pre);
        ctx->PSSetShader(ps[0], nullptr, 0);
        ctx->Draw(3, 0);
        ctx->PSSetShaderResources(0, 5, none);
        D3D11_MAPPED_SUBRESOURCE constants{};  // the game refills its constant buffers here
        CHECK_HR(ctx->Map(cb[0], 0, D3D11_MAP_WRITE_DISCARD, 0, &constants), "Constant buffer map failed");
        std::memcpy(constants.pData, globals, sizeof(globals));
        ctx->Unmap(cb[0], 0);
        ctx->OMSetRenderTargets(1, &rtv[next], nullptr);  // #1: resolve
        ID3D11ShaderResourceView* resolve[5] = {srv[1], srv[past], velocity, sceneDepth, stencil};
        ctx->PSSetShaderResources(0, 5, resolve);
        ctx->PSSetShader(ps[1], nullptr, 0);
        if (mode == 2) ctx->CopyResource(scratch, tex[0]);
        ctx->Draw(3, 0);
        {
            ID3D11PixelShader* bound = nullptr;
            ID3D11ShaderResourceView* views[8] = {};
            ID3D11SamplerState* states[3] = {};
            ctx->PSGetShader(&bound, nullptr, nullptr);
            ctx->PSGetShaderResources(0, 8, views);
            ID3D11RenderTargetView* targets[2] = {};
            ctx->OMGetRenderTargets(2, targets, nullptr);
            ctx->PSGetSamplers(0, 3, states);
            CHECK(bound == ps[1] && views[0] == srv[1] && views[1] == srv[past] && !views[5] && !views[6] &&
                  !views[7] && targets[0] == rtv[next] && !targets[1] &&
                  states[0] == pointS && states[2] == linearS, "The proxy did not put the game's #1 state back");
            SafeRelease(bound);
            for (auto*& v : views) SafeRelease(v);
            for (auto*& v : targets) SafeRelease(v);
            for (auto*& s : states) SafeRelease(s);
            ID3D11ComputeShader* cs = nullptr;
            ID3D11UnorderedAccessView* uavs[3] = {};
            ID3D11ShaderResourceView* csViews[10] = {};
            ID3D11Buffer* csCb[4] = {};
            ctx->CSGetShader(&cs, nullptr, nullptr);
            ctx->CSGetUnorderedAccessViews(0, 3, uavs);
            ctx->CSGetShaderResources(0, 10, csViews);
            ctx->CSGetConstantBuffers(0, 4, csCb);
            ctx->CSGetSamplers(0, 3, states);
            CHECK(cs == gameCs && !uavs[0] && uavs[1] == gameUav && !uavs[2] && !csViews[0] && csViews[1] == luminance &&
                  !csViews[2] && !csViews[8] && csViews[9] == luminance && !csCb[0] && !csCb[2] && csCb[3] == cb[1] &&
                  !states[0] && states[2] == pointS, "The proxy did not put the game's compute state back");
            SafeRelease(cs);
            for (auto*& v : uavs) SafeRelease(v);
            for (auto*& v : csViews) SafeRelease(v);
            for (auto*& b : csCb) SafeRelease(b);
            for (auto*& s : states) SafeRelease(s);
        }
        ctx->PSSetShaderResources(0, 5, none);
        ctx->OMSetRenderTargets(1, &rtv[0], nullptr);  // #10: back into HDR
        ID3D11ShaderResourceView* output[2] = {srv[next], luminance};
        ctx->PSSetShaderResources(0, 2, output);
        ctx->PSSetShader(ps[2], nullptr, 0);
        ctx->Draw(3, 0);
        ID3D11PixelShader* bound = nullptr;
        ID3D11ShaderResourceView *t0 = nullptr, *t8 = nullptr;
        ctx->PSGetShader(&bound, nullptr, nullptr);
        ctx->PSGetShaderResources(0, 1, &t0);
        ctx->PSGetShaderResources(8, 1, &t8);
        ID3D11Buffer* b4 = nullptr;
        ctx->PSGetConstantBuffers(4, 1, &b4);
        CHECK(bound == ps[2] && t0 == srv[next] && !t8 && !b4, "The proxy did not put the game's #10 state back");
        SafeRelease(bound);
        SafeRelease(t0);
        ctx->PSSetShaderResources(0, 5, none);
        if (maskSrv) {
            ctx->PSSetShaderResources(0, 1, &maskSrv);
            ctx->PSSetShader(overlayPs, nullptr, 0);
            ctx->OMSetBlendState(overlayBlend, nullptr, 0xffffffffu);
            ctx->Draw(3, 0);
            ctx->OMSetBlendState(nullptr, nullptr, 0xffffffffu);
            ctx->PSSetShaderResources(0, 5, none);
        }
        if (detailed) {
            D3D11_TEXTURE2D_DESC copy = desc;
            copy.BindFlags = 0;
            copy.Usage = D3D11_USAGE_STAGING;
            copy.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
            ID3D11Texture2D* readable = nullptr;
            CHECK_HR(device->CreateTexture2D(&copy, nullptr, &readable), "Staging failed");
            ctx->CopyResource(readable, tex[0]);
            D3D11_MAPPED_SUBRESOURCE m;
            CHECK_HR(ctx->Map(readable, 0, D3D11_MAP_READ, 0, &m), "Map failed");
            for (UINT y = 0; y < H; ++y) std::fwrite(static_cast<uint8_t*>(m.pData) + y * m.RowPitch, 16, W, frames);
            ctx->Unmap(readable, 0);
            SafeRelease(readable);
        }
    }
    CHECK(!frames || std::fclose(frames) == 0, "Could not write result.bin");

    desc.BindFlags = 0;
    desc.Usage = D3D11_USAGE_STAGING;
    desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    ID3D11Texture2D* staging = nullptr;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &staging), "Staging failed");
    float result[4][4]{};  // centre pixel of HDR, pre, history pair
    float worst = 0.0f, bias = 0.0f, grain = 0.0f;  // of the whole HDR picture against the scene
    for (int i = 0; i < 4; ++i) {
        ctx->CopyResource(staging, tex[i]);
        D3D11_MAPPED_SUBRESOURCE m;
        CHECK_HR(ctx->Map(staging, 0, D3D11_MAP_READ, 0, &m), "Map failed");
        std::memcpy(result[i], static_cast<uint8_t*>(m.pData) + (H / 2) * m.RowPitch + (W / 2) * 16, 16);
        for (UINT y = 0; i == 0 && y < UINT(H); ++y) {
            const float* row = reinterpret_cast<const float*>(static_cast<uint8_t*>(m.pData) + y * m.RowPitch);
            for (UINT x = 0; x < UINT(W); ++x) {
                const float off = row[4 * x + 1] / scene[1] - 1.0f;
                worst = std::max(worst, std::fabs(off));
                bias += off / (W * H);
                grain += off * off / (W * H);
            }
        }
        ctx->Unmap(staging, 0);
    }
    grain = std::sqrt(grain - bias * bias);
    if (points && !detailed) std::printf("  V8 after a fade: %.2f %% off, grain %.2f %%, worst pixel %.1f %%\n", 100 * bias, 100 * grain, 100 * worst);
    for (int c = 0; !points && c < 3; ++c) {
        CHECK(std::fabs(result[0][c] - scene[c]) < 0.03f * scene[c] + 1e-3f, "TAA changed a flat colour");
    }
    CHECK(!points || detailed || worst < 0.06f, "V8 left a pattern or a dark border on a flat scene");
    CHECK((result[1][0] == 7.0f) == fast, fast ? "FastTAA=1 still ran the game's #9" : "The game's #9 did not run");
    CHECK((result[2][0] == 7.0f) == points && (result[3][0] == 7.0f) == points,
          points ? "V8 did not run, or wrote to the game's history" : "The history was not written");
    // The cut drops the history, so the last 4 frames are 4 samples (the last one is in target 2).
    CHECK(!fast || points || (result[2][3] == 4.0f / 32 && result[3][3] == 3.0f / 32), "Wrong sample count in the history");
    CHECK(!fast || positions == 0xffffu, "TAAJitter=16 did not reach 16 positions");
    ctx->ClearState();
    SafeRelease(ctx);
    SafeRelease(device);
    for (int i = 0; i < 8; ++i) CHECK(g_jitterTable[i] == jitterBefore[i], "The jitter table was not put back");
    std::printf("[PASS] fast TAA (mode %d): flat colour %.4f %.4f %.4f kept, #9 %s\n", mode,
                result[0][0], result[0][1], result[0][2], fast ? "skipped" : "run");
    return 0;
}

// Largest red value in one mip of a RGBA16F or R11G11B10F texture (NaN counts as huge).
int MaxRed(ID3D11Device* device, ID3D11DeviceContext* ctx, ID3D11Texture2D* texture, UINT mip, float* out) {
    D3D11_TEXTURE2D_DESC d{};
    texture->GetDesc(&d);
    const UINT w = (d.Width >> mip) ? (d.Width >> mip) : 1u, h = (d.Height >> mip) ? (d.Height >> mip) : 1u;
    D3D11_TEXTURE2D_DESC sd = d;
    sd.Width = w; sd.Height = h; sd.MipLevels = 1; sd.Usage = D3D11_USAGE_STAGING;
    sd.BindFlags = 0; sd.CPUAccessFlags = D3D11_CPU_ACCESS_READ; sd.MiscFlags = 0;
    ID3D11Texture2D* staging = nullptr;
    CHECK_HR(device->CreateTexture2D(&sd, nullptr, &staging), "MaxRed staging");
    ctx->CopySubresourceRegion(staging, 0, 0, 0, 0, texture, mip, nullptr);
    D3D11_MAPPED_SUBRESOURCE m{};
    CHECK_HR(ctx->Map(staging, 0, D3D11_MAP_READ, 0, &m), "MaxRed map");
    *out = 0;
    for (UINT y = 0; y < h; ++y) {
        const uint8_t* row = static_cast<const uint8_t*>(m.pData) + y * m.RowPitch;
        for (UINT x = 0; x < w; ++x) {
            uint32_t half;
            if (d.Format == DXGI_FORMAT_R16G16B16A16_FLOAT) {
                half = reinterpret_cast<const uint16_t*>(row)[x * 4];
                if (half & 0x8000) continue;
            } else {
                half = (reinterpret_cast<const uint32_t*>(row)[x] & 0x7FF) << 4;  // 5e6m -> half
            }
            const int e = static_cast<int>(half >> 10), f = static_cast<int>(half & 0x3FF);
            float v = e == 31 ? 1e9f : e ? (1.0f + f / 1024.0f) * (e >= 15 ? float(1 << (e - 15)) : 1.0f / float(1 << (15 - e)))
                                         : f / 1024.0f / 16384.0f;
            if (v > *out) *out = v;
        }
    }
    ctx->Unmap(staging, 0);
    staging->Release();
    return 0;
}

// SSR: real stock bytecode of every pass through the proxy: both half-depth shaders, trace (#8), resolve (#2),
// all four filter shaders (down, copy, blur H, blur V) and water_merge (#4). Verifies UAV injection, that the 12
// stock filter draws per target never reach the reflection mips (poisoned scratch and target mips 1..3), state
// restoration, odd-resolution resize, non-UAV fallback and clean COM release. The game calls ClearState at the end
// of every frame: history must survive that, and only that (build_proxy.py checks the log).
int CheckSsrV34(PFN_D3D11CreateDevice pCreateDevice, PFN_D3DCompile pD3DCompile, const wchar_t* folder, int parts) {
    const bool enabled = parts != 0;  // bit 0: ice and glossy surfaces, bit 1: water recovery
    const D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
    ID3D11Device* device = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    CHECK_HR(pCreateDevice(TestAdapter(), kDriver, nullptr, 0, &level, 1, D3D11_SDK_VERSION, &device,
                           nullptr, &ctx), "D3D11CreateDevice(WARP) failed");

    wchar_t path[MAX_PATH];
    const wchar_t* names[9] = {L"half_depth", L"trace", L"resolve", L"filter_down", L"filter_copy", L"water_merge",
                               L"filter_blur_h", L"filter_blur_v", L"half_depth_water"};
    ID3D11PixelShader* ps[9]{};
    for (int i = 0; i < 9; ++i) {
        swprintf(path, MAX_PATH, L"%ls\\%ls.dxbc", folder, names[i]);
        uint8_t* bytes = nullptr;
        size_t size = 0;
        CHECK(ReadFileBytes(path, &bytes, &size), "Could not read SSR v3.5 bytecode");
        CHECK_HR(pD3DCompile ? device->CreatePixelShader(bytes, size, nullptr, &ps[i]) : E_FAIL,
                 "CreatePixelShader(SSR v3.5) failed");
        std::free(bytes);
    }

    const char* vsSrc =
        "struct V{float4 p:SV_Position;float3 u:TEXCOORD0;float2 v:TEXCOORD1;};"
        "V main(uint i:SV_VertexID){V o;o.v=float2((i<<1)&2,i&2);o.p=float4(o.v*float2(2,-2)+float2(-1,1),0,1);o.u=0;return o;}";
    ID3DBlob* vsBlob = nullptr;
    CHECK_HR(pD3DCompile(vsSrc, std::strlen(vsSrc), "vs", nullptr, nullptr, "main", "vs_5_0", 0, 0, &vsBlob, nullptr),
             "Compile SSR VS failed");
    ID3D11VertexShader* vs = nullptr;
    CHECK_HR(device->CreateVertexShader(vsBlob->GetBufferPointer(), vsBlob->GetBufferSize(), nullptr, &vs),
             "CreateVertexShader failed");
    vsBlob->Release();

    const char* dummyPsSrc = "Texture2D<float4> t0:register(t0);float4 main(float4 p:SV_Position):SV_Target{return t0.Load(int3(0,0,0));}";
    ID3DBlob* dummyPsBlob = nullptr;
    CHECK_HR(pD3DCompile(dummyPsSrc, std::strlen(dummyPsSrc), "dps", nullptr, nullptr, "main", "ps_5_0", 0, 0, &dummyPsBlob, nullptr),
             "Compile dummy PS failed");
    ID3D11PixelShader* dummyPs = nullptr;
    CHECK_HR(device->CreatePixelShader(dummyPsBlob->GetBufferPointer(), dummyPsBlob->GetBufferSize(), nullptr, &dummyPs),
             "CreatePixelShader(dummy) failed");
    dummyPsBlob->Release();

    const char* csSrc = "RWTexture2D<float> o:register(u0);[numthreads(1,1,1)]void main(uint3 i:SV_DispatchThreadID){o[i.xy]=1;}";
    ID3DBlob* csBlob = nullptr;
    CHECK_HR(pD3DCompile(csSrc, std::strlen(csSrc), "cs", nullptr, nullptr, "main", "cs_5_0", 0, 0, &csBlob, nullptr),
             "Compile SSR test CS failed");
    ID3D11ComputeShader* gameCs = nullptr;
    CHECK_HR(device->CreateComputeShader(csBlob->GetBufferPointer(), csBlob->GetBufferSize(), nullptr, &gameCs),
             "CreateComputeShader failed");
    csBlob->Release();

    D3D11_TEXTURE2D_DESC ud{};
    ud.Width = ud.Height = 4; ud.MipLevels = ud.ArraySize = 1; ud.Format = DXGI_FORMAT_R32_FLOAT;
    ud.SampleDesc.Count = 1; ud.BindFlags = D3D11_BIND_UNORDERED_ACCESS;
    ID3D11Texture2D* uavTex = nullptr;
    ID3D11UnorderedAccessView* gameUav = nullptr;
    CHECK_HR(device->CreateTexture2D(&ud, nullptr, &uavTex), "SSR test UAV tex");
    CHECK_HR(device->CreateUnorderedAccessView(uavTex, nullptr, &gameUav), "SSR test UAV");

    ID3D11Buffer* cbs[8]{};
    D3D11_BUFFER_DESC bd{1280, D3D11_USAGE_DEFAULT, D3D11_BIND_CONSTANT_BUFFER, 0, 0, 0};
    for (int i = 0; i < 8; ++i) CHECK_HR(device->CreateBuffer(&bd, nullptr, &cbs[i]), "SSR cb");

    auto runFrame = [&](UINT hw, UINT hh, UINT mips, bool expectUav) -> int {
        const UINT fw = hw * 2, fh = hh * 2;
        auto makeTex = [&](UINT w, UINT h, UINT mipCount, DXGI_FORMAT fmt,
                           ID3D11Texture2D** t, ID3D11RenderTargetView** rtv0,
                           ID3D11RenderTargetView** rtv1, ID3D11ShaderResourceView** srv) -> int {
            D3D11_TEXTURE2D_DESC d{};
            d.Width = w; d.Height = h; d.MipLevels = mipCount; d.ArraySize = 1; d.Format = fmt;
            d.SampleDesc.Count = 1; d.Usage = D3D11_USAGE_DEFAULT;
            d.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
            CHECK_HR(device->CreateTexture2D(&d, nullptr, t), "SSR tex");
            D3D11_RENDER_TARGET_VIEW_DESC rv{};
            rv.Format = fmt; rv.ViewDimension = D3D11_RTV_DIMENSION_TEXTURE2D; rv.Texture2D.MipSlice = 0;
            CHECK_HR(device->CreateRenderTargetView(*t, &rv, rtv0), "SSR rtv0");
            if (rtv1 && mipCount > 1) {
                rv.Texture2D.MipSlice = 1;
                CHECK_HR(device->CreateRenderTargetView(*t, &rv, rtv1), "SSR rtv1");
            }
            CHECK_HR(device->CreateShaderResourceView(*t, nullptr, srv), "SSR srv");
            return 0;
        };

        ID3D11Texture2D *tFullDepth = nullptr, *tHalfDepth = nullptr, *tGb0 = nullptr, *tGb1 = nullptr;
        ID3D11Texture2D *tHits = nullptr, *tPrevCol = nullptr, *tSsr = nullptr, *tLit = nullptr, *tWater = nullptr;
        ID3D11Texture2D* tWaterPong = nullptr;
        ID3D11RenderTargetView* rWaterPong = nullptr;
        ID3D11ShaderResourceView* sWaterPong = nullptr;
        ID3D11RenderTargetView *rFullDepth = nullptr, *rHalfDepth = nullptr, *rGb0 = nullptr, *rGb1 = nullptr;
        ID3D11RenderTargetView *rHits = nullptr, *rPrevCol = nullptr, *rSsr0 = nullptr, *rSsr1 = nullptr;
        ID3D11RenderTargetView *rLit = nullptr, *rWater0 = nullptr, *rWater1 = nullptr;
        ID3D11ShaderResourceView *sFullDepth = nullptr, *sHalfDepth = nullptr, *sGb0 = nullptr, *sGb1 = nullptr;
        ID3D11ShaderResourceView *sHits = nullptr, *sPrevCol = nullptr, *sSsr = nullptr, *sLit = nullptr, *sWater = nullptr;

        CHECK(makeTex(fw, fh, 1, DXGI_FORMAT_R32_FLOAT, &tFullDepth, &rFullDepth, nullptr, &sFullDepth) == 0, "tFullDepth");
        CHECK(makeTex(hw, hh, 1, DXGI_FORMAT_R32_FLOAT, &tHalfDepth, &rHalfDepth, nullptr, &sHalfDepth) == 0, "tHalfDepth");
        CHECK(makeTex(fw, fh, 1, DXGI_FORMAT_B8G8R8A8_UNORM, &tGb0, &rGb0, nullptr, &sGb0) == 0, "tGb0");
        CHECK(makeTex(fw, fh, 1, DXGI_FORMAT_B8G8R8A8_UNORM, &tGb1, &rGb1, nullptr, &sGb1) == 0, "tGb1");
        CHECK(makeTex(hw, hh, mips, DXGI_FORMAT_R16G16B16A16_FLOAT, &tHits, &rHits, nullptr, &sHits) == 0, "tHits");
        CHECK(makeTex(hw, hh, 1, DXGI_FORMAT_R11G11B10_FLOAT, &tPrevCol, &rPrevCol, nullptr, &sPrevCol) == 0, "tPrevCol");
        CHECK(makeTex(hw, hh, mips, DXGI_FORMAT_R16G16B16A16_FLOAT, &tSsr, &rSsr0, &rSsr1, &sSsr) == 0, "tSsr");
        CHECK(makeTex(fw, fh, 1, DXGI_FORMAT_R11G11B10_FLOAT, &tLit, &rLit, nullptr, &sLit) == 0, "tLit");
        CHECK(makeTex(hw, hh, mips, DXGI_FORMAT_R11G11B10_FLOAT, &tWater, &rWater0, &rWater1, &sWater) == 0, "tWater");
        CHECK(makeTex(hw, hh, mips, DXGI_FORMAT_R11G11B10_FLOAT, &tWaterPong, &rWaterPong, nullptr, &sWaterPong) == 0, "tWaterPong");

        D3D11_TEXTURE2D_DESC ssrDesc{}, waterDesc{};
        tSsr->GetDesc(&ssrDesc);
        tWater->GetDesc(&waterDesc);
        const bool hasSsrUav = (ssrDesc.BindFlags & D3D11_BIND_UNORDERED_ACCESS) != 0;
        const bool hasWaterUav = (waterDesc.BindFlags & D3D11_BIND_UNORDERED_ACCESS) != 0;
        CHECK(hasSsrUav == (enabled && expectUav), "SSR target UAV injection mismatch");
        CHECK(hasWaterUav == (enabled && expectUav), "Water target UAV injection mismatch");

        // The 12 stock filter draws on one target and its scratch, all of whose mips 1..3 start poisoned.
        const float poison[4] = {100.0f, 0.0f, 100.0f, 1.0f};
        auto poisonMips = [&](ID3D11Texture2D* t, DXGI_FORMAT fmt) -> int {
            for (UINT m = 1; m < 4 && m < mips; ++m) {
                D3D11_RENDER_TARGET_VIEW_DESC rv{};
                rv.Format = fmt; rv.ViewDimension = D3D11_RTV_DIMENSION_TEXTURE2D; rv.Texture2D.MipSlice = m;
                ID3D11RenderTargetView* r = nullptr;
                CHECK_HR(device->CreateRenderTargetView(t, &rv, &r), "poison rtv");
                ctx->ClearRenderTargetView(r, poison);
                r->Release();
            }
            return 0;
        };
        auto filterChain = [&](ID3D11Texture2D* target, ID3D11Texture2D* scratch, DXGI_FORMAT fmt, const char* what,
                               bool replaced) -> int {
            CHECK(poisonMips(target, fmt) == 0 && poisonMips(scratch, fmt) == 0, "poison mips");
            for (UINT m = 1; m < 4 && m < mips; ++m) {
                // {shader, from scratch?, source mip}: down, copy, blur H, blur V.
                const struct { int shader; bool fromScratch; UINT mip; } draws[4] = {
                    {3, false, m - 1}, {4, true, m}, {6, false, m}, {7, true, m}};
                D3D11_VIEWPORT mv{0, 0, float(hw >> m), float(hh >> m), 0, 1};
                ctx->RSSetViewports(1, &mv);
                for (const auto& d : draws) {
                    D3D11_RENDER_TARGET_VIEW_DESC rv{};
                    rv.Format = fmt; rv.ViewDimension = D3D11_RTV_DIMENSION_TEXTURE2D; rv.Texture2D.MipSlice = m;
                    D3D11_SHADER_RESOURCE_VIEW_DESC sv{};
                    sv.Format = fmt; sv.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D; sv.Texture2D = {d.mip, 1};
                    ID3D11RenderTargetView* r = nullptr;
                    ID3D11ShaderResourceView* v = nullptr;
                    CHECK_HR(device->CreateRenderTargetView(d.fromScratch ? target : scratch, &rv, &r), "filter rtv");
                    CHECK_HR(device->CreateShaderResourceView(d.fromScratch ? scratch : target, &sv, &v), "filter srv");
                    ID3D11ShaderResourceView* none = nullptr;
                    ctx->PSSetShaderResources(0, 1, &none);
                    ctx->OMSetRenderTargets(1, &r, nullptr);
                    ctx->PSSetShader(ps[d.shader], nullptr, 0);
                    ctx->PSSetShaderResources(0, 1, &v);
                    ctx->Draw(3, 0);
                    ctx->PSSetShaderResources(0, 1, &none);
                    ctx->OMSetRenderTargets(0, nullptr, nullptr);
                    r->Release();
                    v->Release();
                }
            }
            D3D11_VIEWPORT full{0, 0, float(hw), float(hh), 0, 1};
            ctx->RSSetViewports(1, &full);
            if (enabled && expectUav) {
                for (UINT m = 1; m < 4; ++m) {
                    float red = 0;
                    if (int rc = MaxRed(device, ctx, target, m, &red)) return rc;
                    if (red > 1.0f) std::fprintf(stderr, "%s mip %u: red %.2f\n", what, m, red);
                    CHECK(red <= 1.0f, "A stock filter draw reached a reflection mip (poison leaked)");
                }
            }
            if (mips >= 4) {
                // Only the game's own draws write the scratch: it stays poisoned when ours replace them.
                float red = 0;
                if (int rc = MaxRed(device, ctx, scratch, 1, &red)) return rc;
                CHECK((red > 1.0f) == (replaced && expectUav), "The wrong filter ran for a switched-off part");
            }
            return 0;
        };

        const float sky[4] = {1.0f, 1.0f, 1.0f, 1.0f};
        ctx->ClearRenderTargetView(rFullDepth, sky);
        ctx->ClearRenderTargetView(rHalfDepth, sky);
        const float black[4] = {};
        for (auto* r : {rGb0, rGb1, rHits, rPrevCol, rSsr0, rLit, rWater0}) ctx->ClearRenderTargetView(r, black);

        D3D11_VIEWPORT vp{0, 0, static_cast<float>(hw), static_cast<float>(hh), 0, 1};
        ctx->RSSetViewports(1, &vp);
        ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        ctx->VSSetShader(vs, nullptr, 0);
        ctx->CSSetShader(gameCs, nullptr, 0);
        ctx->CSSetUnorderedAccessViews(0, 1, &gameUav, nullptr);

        ID3D11ShaderResourceView* nullSrvs[12]{};

        // 1. Half-depth capture
        ctx->OMSetRenderTargets(1, &rHalfDepth, nullptr);
        ctx->PSSetShader(ps[0], nullptr, 0);
        ctx->PSSetShaderResources(0, 1, &sFullDepth);
        ctx->Draw(3, 0);

        // The game draws water areas into half depth with a second shader, from the same full depth.
        ctx->PSSetShader(ps[8], nullptr, 0);
        ctx->Draw(3, 0);
        ctx->OMSetRenderTargets(0, nullptr, nullptr);
        ctx->ClearRenderTargetView(rHalfDepth, sky);

        // 2. Trace
        ctx->PSSetShaderResources(0, 12, nullSrvs);
        ctx->OMSetRenderTargets(1, &rHits, nullptr);
        ctx->PSSetShader(ps[1], nullptr, 0);
        ctx->PSSetConstantBuffers(0, 4, cbs);
        ID3D11ShaderResourceView* traceSrvs[4] = {sHalfDepth, sGb0, sGb1, sGb0};
        ctx->PSSetShaderResources(0, 4, traceSrvs);
        ctx->Draw(3, 0);
        ID3D11PixelShader* boundPs = nullptr;
        ctx->PSGetShader(&boundPs, nullptr, nullptr);
        CHECK(boundPs == ps[1], "Proxy did not restore SSR v3.5 trace PS");
        SafeRelease(boundPs);
        ID3D11ComputeShader* boundCs = nullptr;
        ID3D11UnorderedAccessView* boundUav = nullptr;
        ctx->CSGetShader(&boundCs, nullptr, nullptr);
        ctx->CSGetUnorderedAccessViews(0, 1, &boundUav);
        CHECK(boundCs == gameCs && boundUav == gameUav, "Proxy did not restore CS/UAV after trace");
        SafeRelease(boundCs);
        SafeRelease(boundUav);

        // 3. Resolve
        ctx->PSSetShaderResources(0, 12, nullSrvs);
        ctx->OMSetRenderTargets(1, &rSsr0, nullptr);
        ctx->PSSetShader(ps[2], nullptr, 0);
        ctx->PSSetConstantBuffers(0, 3, cbs);
        ID3D11ShaderResourceView* resSrvs[5] = {sHits, sPrevCol, sSsr, sGb0, sGb1};
        ctx->PSSetShaderResources(0, 5, resSrvs);
        ctx->Draw(3, 0);
        ID3D11ShaderResourceView* restoredRes[2]{};
        ctx->PSGetShaderResources(3, 2, restoredRes);
        CHECK(restoredRes[0] == sGb0 && restoredRes[1] == sGb1, "Proxy did not restore resolve t3..t4");
        SafeRelease(restoredRes[0]);
        SafeRelease(restoredRes[1]);
        ctx->PSGetShader(&boundPs, nullptr, nullptr);
        CHECK(boundPs == ps[2], "Proxy did not restore resolve PS");
        SafeRelease(boundPs);

        // 4. SSR filter mips 1..3, with the trace hits as scratch (as in the game)
        ctx->PSSetShaderResources(0, 12, nullSrvs);
        if (int rc = filterChain(tSsr, tHits, DXGI_FORMAT_R16G16B16A16_FLOAT, "SSR", (parts & 1) != 0)) return rc;

        // 5. ObserveLitTarget (water_base half-res R11G11B10F with full-res lit scene at t0). Plain draws come first:
        // into another target, then into this one with something else bound.
        ctx->PSSetShaderResources(0, 12, nullSrvs);
        ctx->PSSetShader(dummyPs, nullptr, 0);
        ctx->OMSetRenderTargets(1, &rLit, nullptr);
        ctx->Draw(3, 0);
        ctx->OMSetRenderTargets(1, &rWater0, nullptr);
        ctx->Draw(3, 0);
        ctx->PSSetShader(ps[4], nullptr, 0);  // the game uses the filter copy shader here too
        auto refs = [](IUnknown* o) { o->AddRef(); return o->Release(); };
        const ULONG litRefs = refs(sLit);
        ctx->PSSetShaderResources(0, 1, &sLit);
        ctx->Draw(3, 0);
        ctx->PSSetShaderResources(0, 1, nullSrvs);
        CHECK(refs(sLit) == litRefs + ((parts & 2) ? 1 : 0), "Proxy did not keep the full-resolution lit scene for the water merge");

        // 6. Water merge
        ctx->PSSetShaderResources(0, 12, nullSrvs);
        ctx->OMSetRenderTargets(1, &rWater0, nullptr);
        ctx->PSSetShader(ps[5], nullptr, 0);
        ctx->PSSetConstantBuffers(0, 8, cbs);
        ctx->PSSetShaderResources(0, 1, &sSsr);
        ctx->PSSetShaderResources(11, 1, &sGb1);
        ctx->Draw(3, 0);
        ctx->PSGetShader(&boundPs, nullptr, nullptr);
        CHECK(boundPs == ps[5], "Proxy did not restore water_merge PS");
        SafeRelease(boundPs);
        ID3D11ShaderResourceView* restoredT11 = nullptr;
        ID3D11Buffer* restoredCb7 = nullptr;
        ctx->PSGetShaderResources(11, 1, &restoredT11);
        ctx->PSGetConstantBuffers(7, 1, &restoredCb7);
        CHECK(restoredT11 == sGb1 && restoredCb7 == cbs[7], "Proxy did not restore water_merge t11/b7");
        SafeRelease(restoredT11);
        SafeRelease(restoredCb7);

        // 7. Water filter mips 1..3
        ctx->PSSetShaderResources(0, 12, nullSrvs);
        ctx->OMSetRenderTargets(0, nullptr, nullptr);
        if (enabled) ctx->ClearRenderTargetView(rWater0, black);  // merge ran on zero constants
        if (int rc = filterChain(tWater, tWaterPong, DXGI_FORMAT_R11G11B10_FLOAT, "water", (parts & 2) != 0)) return rc;

        ctx->OMSetRenderTargets(0, nullptr, nullptr);
        ctx->PSSetShaderResources(0, 12, nullSrvs);
        ctx->ClearState();  // the game does this at the end of every frame
        SafeRelease(sWaterPong); SafeRelease(rWaterPong); SafeRelease(tWaterPong);
        SafeRelease(sWater); SafeRelease(rWater1); SafeRelease(rWater0);
        ULONG waterRc = tWater->Release(); tWater = nullptr;
        SafeRelease(sLit); SafeRelease(rLit); SafeRelease(tLit);
        SafeRelease(sSsr); SafeRelease(rSsr1); SafeRelease(rSsr0);
        ULONG ssrRc = tSsr->Release(); tSsr = nullptr;
        CHECK(ssrRc == 0, "ClearState() did not release SSR v3.5 borrowed ssr target");
        CHECK(waterRc == 0, "ClearState() did not release SSR v3.5 borrowed water target");
        SafeRelease(sPrevCol); SafeRelease(rPrevCol); SafeRelease(tPrevCol);
        SafeRelease(sHits); SafeRelease(rHits); SafeRelease(tHits);
        SafeRelease(sGb1); SafeRelease(rGb1); SafeRelease(tGb1);
        SafeRelease(sGb0); SafeRelease(rGb0); SafeRelease(tGb0);
        SafeRelease(sHalfDepth); SafeRelease(rHalfDepth); SafeRelease(tHalfDepth);
        SafeRelease(sFullDepth); SafeRelease(rFullDepth); SafeRelease(tFullDepth);
        return 0;
    };

    // Frame 1 & 2: standard 320x180 (half) / 640x360 (full) with 4 mips -> UAV injected, fused filter active
    if (int rc = runFrame(320, 180, 4, true)) return rc;
    if (int rc = runFrame(320, 180, 4, true)) return rc;
    // Frames 3 & 4: odd-resolution resize 321x181 -> re-allocates cleanly, history starts again
    if (int rc = runFrame(321, 181, 4, true)) return rc;
    if (int rc = runFrame(321, 181, 4, true)) return rc;
    // Frame 5: after a frame without SSR (loading screen, menu) history starts again
    ctx->ClearState();
    if (int rc = runFrame(321, 181, 4, true)) return rc;
    // Frame 6: 2-mip fallback (no UAV injection) -> runs safely without skipping native filter
    if (int rc = runFrame(320, 180, 2, false)) return rc;

    for (auto*& cb : cbs) SafeRelease(cb);
    SafeRelease(gameUav);
    SafeRelease(uavTex);
    SafeRelease(gameCs);
    SafeRelease(dummyPs);
    SafeRelease(vs);
    for (auto*& s : ps) SafeRelease(s);
    SafeRelease(ctx);
    SafeRelease(device);
    std::printf("[PASS] SSR v3.5 (parts=%d): UAV injection, fused filters, merge, resize & fallback verified\n", parts);
    return 0;
}

// Creates count stock water surface shaders through the proxy. The log carries the rest (build_proxy.py checks it).
int CheckWaterSurface(PFN_D3D11CreateDevice pCreateDevice, const wchar_t* folder, int count) {
    const D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
    ID3D11Device* device = nullptr;
    CHECK_HR(pCreateDevice(TestAdapter(), kDriver, nullptr, 0, &level, 1, D3D11_SDK_VERSION, &device,
                           nullptr, nullptr), "D3D11CreateDevice(WARP) failed");
    for (int i = 0; i < count; ++i) {
        wchar_t path[MAX_PATH];
        swprintf(path, MAX_PATH, L"%ls\\water_%d.dxbc", folder, i);
        uint8_t* bytes = nullptr;
        size_t size = 0;
        CHECK(ReadFileBytes(path, &bytes, &size), "Could not read water surface bytecode");
        ID3D11PixelShader* shader = nullptr;
        CHECK_HR(device->CreatePixelShader(bytes, size, nullptr, &shader), "CreatePixelShader(water surface) failed");
        CHECK(shader->Release() == 0, "The water surface shader leaked");
        std::free(bytes);
    }
    SafeRelease(device);
    std::printf("[PASS] %d water surface shaders created\n", count);
    return 0;
}

// Empty pass skipper and grading copy: random runs of the game's own passes, mixed with clears, draws, copies, uploads, command lists and
// odd states, through the proxy. The hash of every texture after every frame goes to result.txt; build_proxy.py checks
// that LosslessGpuOpt=1 and 0 write the same file.
int CheckEmptyPasses(PFN_D3D11CreateDevice pCreateDevice, const wchar_t* folder, uint32_t seed) {
    constexpr int kPassCount = 16, kSize = 64, kFrames = 160;
    // Order of pass_NN.dxbc.
    enum { BlurH, BlurV, Ghosts, Flare, Smooth, Bright, Convert, Mark, Glow, Outline, Blend, Scene, SceneFar, Grading, Layer, Shapes };
    const D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
    ID3D11Device* device = nullptr;
    ID3D11DeviceContext *ctx = nullptr, *deferred = nullptr;
    CHECK_HR(pCreateDevice(TestAdapter(), kDriver, nullptr, 0, &level, 1, D3D11_SDK_VERSION, &device,
                           nullptr, &ctx), "D3D11CreateDevice(WARP) failed");
    CHECK_HR(device->CreateDeferredContext(0, &deferred), "CreateDeferredContext failed");
    wchar_t path[MAX_PATH];
    uint8_t* bytes = nullptr;
    size_t size = 0;
    ID3D11PixelShader *passes[kPassCount] = {}, *colorPs = nullptr;
    ID3D11VertexShader *vs = nullptr, *libraryVs[2] = {};  // libraryVs: for Layer and Shapes
    ID3D11InputLayout* layouts[2] = {};
    for (int i = 0; i < kPassCount + 4; ++i) {
        std::swprintf(path, MAX_PATH, L"%ls\\pass_%02d.dxbc", folder, i);
        CHECK(ReadFileBytes(path, &bytes, &size), "Failed to read a pass shader");
        const int library = i - kPassCount - 2;
        CHECK_HR(i > kPassCount ? device->CreateVertexShader(bytes, size, nullptr, library < 0 ? &vs : &libraryVs[library])
                                : device->CreatePixelShader(bytes, size, nullptr, i < kPassCount ? &passes[i] : &colorPs),
                 "Shader rejected");
        if (library >= 0) {
            const D3D11_INPUT_ELEMENT_DESC elements[3] = {
                {"SV_Position", 0, DXGI_FORMAT_R32G32B32A32_FLOAT, 0, 0, D3D11_INPUT_PER_VERTEX_DATA, 0},
                {"COLOR", 0, DXGI_FORMAT_R32G32B32A32_FLOAT, 0, 16, D3D11_INPUT_PER_VERTEX_DATA, 0},
                {"COLOR", 1, DXGI_FORMAT_R32G32B32A32_FLOAT, 0, 32, D3D11_INPUT_PER_VERTEX_DATA, 0}};
            CHECK_HR(device->CreateInputLayout(elements, 2 + library, bytes, size, &layouts[library]), "Layout rejected");
        }
        std::free(bytes);
    }
    uint32_t state = seed * 2654435761u + 1;
    auto random = [&](uint32_t n) {
        state ^= state << 13;
        state ^= state >> 17;
        state ^= state << 5;
        return state % n;
    };

    // 0-5 RGBA8, 6-11 R11G11B10 (no alpha), 12 noise that is only read, 13 bright scene, 14 black scene.
    constexpr int kTextures = 15, kTargets = 12;
    ID3D11Texture2D *tex[kTextures] = {}, *staging[2] = {};
    ID3D11RenderTargetView* rtv[kTextures] = {};
    ID3D11ShaderResourceView* srv[kTextures] = {};
    static uint32_t noise[kSize * kSize];
    D3D11_TEXTURE2D_DESC desc{};
    desc.Width = desc.Height = kSize;
    desc.MipLevels = desc.ArraySize = desc.SampleDesc.Count = 1;
    for (int i = 0; i < kTextures; ++i) {
        const bool scene = i >= kTargets + 1;
        for (uint32_t& n : noise) n = i == 14 ? 0 : i == 13 ? (random(8) ? 0 : 0x7802003fu << 1) : random(0xffffffffu);
        desc.Format = (i >= 6 && i < kTargets) || scene ? DXGI_FORMAT_R11G11B10_FLOAT : DXGI_FORMAT_R8G8B8A8_UNORM;
        if (desc.Format == DXGI_FORMAT_R11G11B10_FLOAT && !scene) std::memset(noise, 0, sizeof noise);
        desc.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
        const D3D11_SUBRESOURCE_DATA init{noise, kSize * 4, 0};
        CHECK_HR(device->CreateTexture2D(&desc, &init, &tex[i]), "Texture failed");
        CHECK_HR(device->CreateRenderTargetView(tex[i], nullptr, &rtv[i]), "RTV failed");
        CHECK_HR(device->CreateShaderResourceView(tex[i], nullptr, &srv[i]), "SRV failed");
    }
    desc.BindFlags = 0;
    desc.Usage = D3D11_USAGE_STAGING;
    desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    for (int i = 0; i < 2; ++i) {
        desc.Format = i ? DXGI_FORMAT_R11G11B10_FLOAT : DXGI_FORMAT_R8G8B8A8_UNORM;
        CHECK_HR(device->CreateTexture2D(&desc, nullptr, &staging[i]), "Staging texture failed");
    }
    desc.Usage = D3D11_USAGE_DEFAULT;
    desc.CPUAccessFlags = 0;
    desc.BindFlags = D3D11_BIND_DEPTH_STENCIL;
    desc.Format = DXGI_FORMAT_D24_UNORM_S8_UINT;
    ID3D11Texture2D* depth = nullptr;
    ID3D11DepthStencilView* dsv = nullptr;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &depth), "Depth failed");
    CHECK_HR(device->CreateDepthStencilView(depth, nullptr, &dsv), "DSV failed");

    float constants[96][4];
    for (auto& c : constants) c[0] = c[1] = c[2] = c[3] = 0.5f;
    constants[3][0] = constants[3][1] = 1;
    constants[3][2] = constants[3][3] = 0.5f / kSize;
    constants[8][1] = 0.3f;
    D3D11_BUFFER_DESC bd{sizeof constants, D3D11_USAGE_DEFAULT, D3D11_BIND_CONSTANT_BUFFER, 0, 0, 0};
    D3D11_SUBRESOURCE_DATA init{constants, 0, 0};
    ID3D11Buffer *passCb[2] = {}, *colorCb = nullptr;
    CHECK_HR(device->CreateBuffer(&bd, &init, &passCb[0]), "Constants failed");
    for (auto& c : constants) c[0] = c[1] = c[2] = c[3] = 1.0f / kSize;
    CHECK_HR(device->CreateBuffer(&bd, &init, &passCb[1]), "Constants failed");
    // Smoothing: the eight neighbours one pixel away and their weights, as in the game.
    ID3D11Buffer* smoothCb[2] = {};
    std::memset(constants, 0, sizeof constants);
    constants[8][0] = constants[8][1] = 1;
    CHECK_HR(device->CreateBuffer(&bd, &init, &smoothCb[1]), "Constants failed");
    for (int i = 0; i < 8; ++i) {
        const int cell = i < 4 ? i : i + 1;
        constants[(i + 3) / 2][(i + 1) % 2 * 2] = static_cast<float>(cell % 3 - 1) / kSize;
        constants[(i + 3) / 2][(i + 1) % 2 * 2 + 1] = static_cast<float>(cell / 3 - 1) / kSize;
    }
    for (int i = 0; i < 9; ++i) constants[6 + i / 4][i % 4] = 1.0f / 9;
    for (int i = 12; i < 15; ++i) constants[i][0] = constants[i][1] = 1, constants[i][2] = constants[i][3] = 0.5f / kSize;
    CHECK_HR(device->CreateBuffer(&bd, &init, &smoothCb[0]), "Constants failed");
    bd.ByteWidth = 16;
    CHECK_HR(device->CreateBuffer(&bd, nullptr, &colorCb), "Colour constants failed");

    // The interface library draws triangles with a colour at each corner.
    constexpr UINT kCorners = 24, kStride = 48;
    float corners[kCorners][kStride / 4];
    bd = {sizeof corners, D3D11_USAGE_DEFAULT, D3D11_BIND_VERTEX_BUFFER, 0, 0, 0};
    ID3D11Buffer *cornerVb = nullptr, *libraryCb = nullptr;
    CHECK_HR(device->CreateBuffer(&bd, nullptr, &cornerVb), "Corners failed");
    const float transform[8][4] = {{1, 0, 0, 0}, {0, 1, 0, 0}, {0.5f, 0, 0, 0.5f}, {0, -0.5f, 0, 0.5f}, {1, 0, 0, 0}, {0, 1, 0, 0}, {0.5f, 0, 0, 0.5f}, {0, -0.5f, 0, 0.5f}};
    bd = {sizeof transform, D3D11_USAGE_DEFAULT, D3D11_BIND_CONSTANT_BUFFER, 0, 0, 0};
    init.pSysMem = transform;
    CHECK_HR(device->CreateBuffer(&bd, &init, &libraryCb), "Transform failed");

    // Blend: replace, alpha blend, alpha blend without alpha, add. Depth: off, stencil write, stencil read, stencil test.
    ID3D11BlendState* blends[4] = {};
    for (int i = 0; i < 4; ++i) {
        D3D11_BLEND_DESC b{};
        auto& t = b.RenderTarget[0];
        t.BlendEnable = i > 0;
        t.SrcBlend = t.SrcBlendAlpha = i == 3 ? D3D11_BLEND_ONE : D3D11_BLEND_SRC_ALPHA;
        t.DestBlend = t.DestBlendAlpha = i == 3 ? D3D11_BLEND_ONE : D3D11_BLEND_INV_SRC_ALPHA;
        t.SrcBlendAlpha = D3D11_BLEND_ONE;
        t.BlendOp = t.BlendOpAlpha = D3D11_BLEND_OP_ADD;
        t.RenderTargetWriteMask = i == 2 ? 7 : 15;
        CHECK_HR(device->CreateBlendState(&b, &blends[i]), "Blend state failed");
    }
    ID3D11DepthStencilState* depths[3] = {};
    for (int i = 0; i < 3; ++i) {
        D3D11_DEPTH_STENCIL_DESC d{};
        d.DepthFunc = D3D11_COMPARISON_ALWAYS;
        d.StencilEnable = i > 0;
        d.StencilReadMask = d.StencilWriteMask = 0xff;
        d.FrontFace = {D3D11_STENCIL_OP_KEEP, D3D11_STENCIL_OP_KEEP, i == 1 ? D3D11_STENCIL_OP_INCR : D3D11_STENCIL_OP_KEEP,
                       i == 1 ? D3D11_COMPARISON_ALWAYS : D3D11_COMPARISON_EQUAL};
        d.BackFace = d.FrontFace;
        CHECK_HR(device->CreateDepthStencilState(&d, &depths[i]), "Depth state failed");
    }
    D3D11_RASTERIZER_DESC rd{};
    rd.FillMode = D3D11_FILL_SOLID;
    rd.CullMode = D3D11_CULL_NONE;
    rd.DepthClipEnable = TRUE;
    ID3D11RasterizerState* rasters[2] = {};
    CHECK_HR(device->CreateRasterizerState(&rd, &rasters[0]), "Rasterizer state failed");
    rd.ScissorEnable = TRUE;
    CHECK_HR(device->CreateRasterizerState(&rd, &rasters[1]), "Rasterizer state failed");

    auto setup = [&](ID3D11DeviceContext* c) {
        c->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        c->VSSetShader(vs, nullptr, 0);
        const D3D11_RECT half{0, 0, kSize / 2, kSize};
        c->RSSetScissorRects(1, &half);
    };
    auto bind = [&](ID3D11DeviceContext* c, int out, int second, int blend, int ds, bool scissor, float viewport) {
        ID3D11ShaderResourceView* none[8] = {};
        c->PSSetShaderResources(0, 8, none);
        ID3D11RenderTargetView* views[2] = {rtv[out], second >= 0 ? rtv[second] : nullptr};
        c->OMSetRenderTargets(second >= 0 ? 2 : 1, views, dsv);
        const FLOAT factor[4] = {};
        c->OMSetBlendState(blends[blend], factor, 0xffffffff);
        c->OMSetDepthStencilState(depths[ds], 0);
        c->RSSetState(rasters[scissor]);
        const D3D11_VIEWPORT vp{0, 0, viewport, viewport, 0, 1};
        c->RSSetViewports(1, &vp);
    };
    auto color = [&](ID3D11DeviceContext* c, int out, int second) {
        const float value = random(3) ? 0.25f * (1 + random(3)) : 0;
        const float rgba[4] = {value, value, value, value};
        bind(c, out, second, 0, 0, false, random(2) ? kSize : kSize / 4);
        if (random(2)) {  // a small shape anywhere, down to one pixel
            const D3D11_VIEWPORT vp{static_cast<float>(random(kSize)), static_cast<float>(random(kSize)), static_cast<float>(1 + random(9)),
                                    static_cast<float>(1 + random(9)), 0, 1};
            c->RSSetViewports(1, &vp);
        }
        c->UpdateSubresource(colorCb, 0, nullptr, rgba, 0, 0);
        c->PSSetConstantBuffers(0, 1, &colorCb);
        c->PSSetShader(colorPs, nullptr, 0);
        c->Draw(3, 0);
    };
    bool left = false;  // a geometry shader stayed behind
    auto pass = [&](int which, int in, int out, int third) {
        const bool overlay = (which >= Glow && which <= Blend) || which >= Layer;
        const bool odd = !random(12);
        const int blend = odd ? static_cast<int>(random(4)) : overlay ? 1 + static_cast<int>(random(2)) : 0;
        const int ds = which == Mark ? 1 : which == Outline ? 2 : !random(12) ? static_cast<int>(random(3)) : 0;
        bind(ctx, out, -1, blend, ds, !random(16), random(16) ? kSize : kSize / 2);
        ID3D11ShaderResourceView* views[8];
        for (auto& v : views) v = srv[12];
        views[0] = srv[in];
        if (which == Flare) views[3] = srv[third];
        if (which >= Scene && which < Grading && third != out) views[2] = srv[third];
        ctx->PSSetShaderResources(0, 8, views);
        ctx->PSSetConstantBuffers(0, 2, which == Smooth ? smoothCb : passCb);
        ctx->PSSetShader(passes[which], nullptr, 0);
        if (which >= Layer) {
            for (UINT i = 0; i < kCorners; ++i) {
                // Whole triangles without alpha, or any corner of one. The first two can cover the target.
                static bool clear;
                if (i % 3 == 0) clear = random(2);
                float* c = corners[i];
                const bool cover = i < 6 && which == Layer;
                c[0] = cover ? (i % 3 == 1 ? 3.0f : -1.0f) : (static_cast<float>(random(300)) - 150) / 100;
                c[1] = cover ? (i % 3 == 2 ? 3.0f : -1.0f) : (static_cast<float>(random(300)) - 150) / 100;
                c[2] = 0;
                c[3] = 1;
                for (int k = 4; k < 12; ++k) c[k] = static_cast<float>(random(256)) / 255;
                if (clear || !random(4)) c[7] = 0;
            }
            const UINT stride = kStride, offset = 0;
            ID3D11Buffer* none = nullptr;
            ctx->UpdateSubresource(cornerVb, 0, nullptr, corners, 0, 0);
            ctx->IASetInputLayout(layouts[which - Layer]);
            ctx->IASetVertexBuffers(0, 1, &cornerVb, &stride, &offset);
            ctx->VSSetShader(libraryVs[which - Layer], nullptr, 0);
            ctx->VSSetConstantBuffers(0, 1, &libraryCb);
            ctx->Draw(kCorners, 0);
            ID3D11GeometryShader* gs = nullptr;
            ctx->GSGetShader(&gs, nullptr, nullptr);
            if (gs) left = true;
            SafeRelease(gs);
            ctx->VSSetShader(vs, nullptr, 0);
            ctx->VSSetConstantBuffers(0, 1, &none);
            ctx->IASetInputLayout(nullptr);
            return;
        }
        switch (random(3)) {
            case 0: ctx->Draw(3, 0); break;
            case 1: ctx->DrawInstanced(3, 1, 0, 0); break;
            default: ctx->Draw(3, 0); break;
        }
    };
    const FLOAT zero[4] = {}, grey[4] = {0.5f, 0.5f, 0.5f, 0.5f};
    // Something that may write any texture, by every route the game has.
    auto disturb = [&]() {
        const int a = static_cast<int>(random(kTargets)), group = a < 6 ? 0 : 6;
        const int b = group + static_cast<int>((a - group + 1 + random(5)) % 6);
        switch (random(8)) {
            case 0: ctx->ClearRenderTargetView(rtv[a], zero); break;
            case 1: ctx->ClearRenderTargetView(rtv[a], grey); break;
            case 2: color(ctx, a, -1); break;
            case 3: color(ctx, a, b); break;
            case 4: ctx->CopyResource(tex[a], tex[b]); break;
            case 5: {
                for (uint32_t& n : noise) n = group ? 0x00020040u : random(0xffffffffu);
                const D3D11_BOX box{0, 0, 0, 8, 8, 1};
                ctx->UpdateSubresource(tex[a], 0, &box, noise, kSize * 4, 0);
                break;
            }
            case 6: {
                setup(deferred);
                color(deferred, a, -1);
                ID3D11CommandList* list = nullptr;
                if (SUCCEEDED(deferred->FinishCommandList(FALSE, &list))) {
                    const bool restore = random(2);
                    ctx->ExecuteCommandList(list, restore);
                    list->Release();
                    if (!restore) setup(ctx);
                }
                break;
            }
            default: {
                // Cleared while bound second, then drawn into.
                bind(ctx, b, a, 0, 0, false, kSize);
                ctx->ClearRenderTargetView(rtv[a], zero);
                ctx->PSSetShader(colorPs, nullptr, 0);
                ctx->PSSetConstantBuffers(0, 1, &colorCb);
                ctx->Draw(3, 0);
            }
        }
    };
    auto maybe = [&]() { if (!random(6)) disturb(); };

    std::swprintf(path, MAX_PATH, L"%ls\\result.txt", folder);
    FILE* result = _wfopen(path, L"w");
    CHECK(result, "Failed to write result.txt");
    setup(ctx);
    for (int frame = 0; frame < kFrames; ++frame) {
        ctx->ClearDepthStencilView(dsv, D3D11_CLEAR_DEPTH | D3D11_CLEAR_STENCIL, 1, 0);
        for (int step = 0; step < 6; ++step) {
            switch (random(5)) {
                case 0:  // outline: mask, mark, smoothing, overlay
                    ctx->ClearRenderTargetView(rtv[0], zero);
                    ctx->ClearRenderTargetView(rtv[1], zero);
                    if (random(2)) color(ctx, 0, -1);
                    maybe();
                    pass(Mark, 0, 1, 0);
                    maybe();
                    pass(Smooth, 1, 2, 0);
                    maybe();
                    pass(Outline, 2, 3, 0);
                    break;
                case 1:  // lens flare: bright parts, blurs, ghosts, sum
                    pass(Bright, random(3) ? 14 : 13, 6, 0);
                    maybe();
                    pass(BlurH, 6, 7, 0);
                    pass(BlurV, 7, 8, 0);
                    maybe();
                    pass(Ghosts, 8, 9, 0);
                    maybe();
                    pass(Flare, 9, 10, random(4) ? 8 : 6);
                    break;
                case 2:  // interface layer: mostly unchanged between frames
                    if (!random(6)) random(2) ? ctx->ClearRenderTargetView(rtv[4], zero) : color(ctx, 4, -1);
                    pass(Convert, 4, 5, 0);
                    maybe();
                    pass(Blend, 5, 3, 0);
                    pass(Layer, 5, 2, 0);
                    pass(Shapes, 12, 2, 0);
                    break;
                case 3: {  // final image: scene, copy, grading over the scene, clear of the copy
                    const int copy = static_cast<int>(random(5));
                    const int scene = random(16) ? 5 : copy;
                    pass(random(2) ? Scene : SceneFar, 12, scene, static_cast<int>(random(kTextures)));
                    maybe();
                    const D3D11_BOX box{0, 0, 0, random(8) ? kSize : kSize / 2u, kSize, 1};
                    if (scene != copy) {
                        random(3) ? ctx->CopySubresourceRegion(tex[copy], 0, 0, 0, 0, tex[scene], 0, random(2) ? &box : nullptr)
                                  : ctx->CopyResource(tex[copy], tex[scene]);
                    }
                    maybe();
                    pass(Grading, random(10) ? copy : 12, random(10) ? scene : 3, 0);
                    maybe();
                    if (random(4)) ctx->ClearRenderTargetView(rtv[copy], zero);
                    break;
                }
                default:  // foliage overlay straight from a cleared target, then any pass between any two textures
                    ctx->ClearRenderTargetView(rtv[2], zero);
                    if (!random(4)) color(ctx, 2, -1);
                    pass(Glow, 2, 3, 0);
                    const int in = static_cast<int>(random(kTargets));
                    pass(static_cast<int>(random(kPassCount)), in, static_cast<int>((in + 1 + random(kTargets - 1)) % kTargets),
                         static_cast<int>(random(kTargets)));
            }
        }
        std::fprintf(result, "%d", frame);
        for (int i = 0; i < kTargets; ++i) {
            ID3D11Texture2D* copy = staging[i >= 6];
            ctx->CopyResource(copy, tex[i]);
            D3D11_MAPPED_SUBRESOURCE map;
            CHECK_HR(ctx->Map(copy, 0, D3D11_MAP_READ, 0, &map), "Map failed");
            uint32_t hash = 2166136261u;
            for (int y = 0; y < kSize; ++y) {
                const auto* row = static_cast<const uint8_t*>(map.pData) + y * map.RowPitch;
                for (int x = 0; x < kSize * 4; ++x) hash = (hash ^ row[x]) * 16777619u;
            }
            ctx->Unmap(copy, 0);
            std::fprintf(result, " %08x", hash);
        }
        std::fprintf(result, "\n");
        if (random(8)) {
            ctx->ClearState();
            setup(ctx);
        }
    }
    std::fclose(result);
    ctx->ClearState();
    CHECK(!left, "A geometry shader stayed bound");
    std::printf("Empty pass run finished (seed %u)\n", seed);
    for (int i = 0; i < kTextures; ++i) {
        SafeRelease(srv[i]);
        SafeRelease(rtv[i]);
        SafeRelease(tex[i]);
    }
    SafeRelease(deferred);
    SafeRelease(ctx);
    SafeRelease(device);
    return 0;
}
// The replaced ground, wall, tree and smoke shaders (fast_surfaces.cpp): random constants and textures, with mask values
// that often tie or are zero. The targets go to result.bin; build_proxy.py compares LosslessGpuOpt=1 with 0.
int CheckFastSurfaces(PFN_D3D11CreateDevice pCreateDevice, const wchar_t* folder) {
    constexpr int kSurfaces = 7, kRuns = 100, kDraws = kRuns * kSurfaces, kSize = 48, kTargets = 5;
    const D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
    ID3D11Device* device = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    CHECK_HR(pCreateDevice(TestAdapter(), kDriver, nullptr, 0, &level, 1, D3D11_SDK_VERSION, &device,
                           nullptr, &ctx), "D3D11CreateDevice(WARP) failed");
    wchar_t path[MAX_PATH];
    uint8_t* bytes = nullptr;
    size_t size = 0;
    ID3D11PixelShader* ps[kSurfaces] = {};
    ID3D11VertexShader* vs[kSurfaces] = {};
    for (int i = 0; i < 2 * kSurfaces; ++i) {
        std::swprintf(path, MAX_PATH, L"%ls\\surface_%d.dxbc", folder, i);
        CHECK(ReadFileBytes(path, &bytes, &size), "Failed to read a surface shader");
        CHECK_HR(i < kSurfaces ? device->CreatePixelShader(bytes, size, nullptr, &ps[i])
                               : device->CreateVertexShader(bytes, size, nullptr, &vs[i - kSurfaces]), "Shader rejected");
        std::free(bytes);
    }
    uint32_t state = 12345;
    auto random = [&](uint32_t n) {
        state ^= state << 13;
        state ^= state >> 17;
        state ^= state << 5;
        return state % n;
    };
    auto unit = [&]() { return static_cast<float>(random(1025)) / 1024; };

    D3D11_TEXTURE2D_DESC desc{};
    desc.Width = desc.Height = kSize;
    desc.MipLevels = desc.ArraySize = desc.SampleDesc.Count = 1;
    ID3D11Texture2D *targets[kTargets] = {}, *staging[2] = {};
    ID3D11RenderTargetView* rtvs[kTargets] = {};
    for (int i = 0; i < kTargets; ++i) {
        desc.Format = i == 3 ? DXGI_FORMAT_R16G16_FLOAT : DXGI_FORMAT_R8G8B8A8_UNORM;
        desc.BindFlags = D3D11_BIND_RENDER_TARGET;
        CHECK_HR(device->CreateTexture2D(&desc, nullptr, &targets[i]), "Target failed");
        CHECK_HR(device->CreateRenderTargetView(targets[i], nullptr, &rtvs[i]), "RTV failed");
    }
    desc.BindFlags = 0;
    desc.Usage = D3D11_USAGE_STAGING;
    desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    for (int i = 0; i < 2; ++i) {
        desc.Format = i ? DXGI_FORMAT_R16G16_FLOAT : DXGI_FORMAT_R8G8B8A8_UNORM;
        CHECK_HR(device->CreateTexture2D(&desc, nullptr, &staging[i]), "Staging texture failed");
    }
    // Colour maps with coarse alpha (every mip its own picture), the wall's blend mask, and the ground's page table (offset, birth time, scale).
    constexpr int kMap = 32, kColour = 256, kMips = 9;
    static uint32_t texels[kMips][kColour * kColour];
    static float pages[kMap * kMap][4];
    ID3D11ShaderResourceView *maps[8] = {}, *mask = nullptr, *table[2] = {};
    desc = {};
    desc.MipLevels = desc.ArraySize = desc.SampleDesc.Count = 1;
    desc.BindFlags = D3D11_BIND_SHADER_RESOURCE;
    for (int i = 0; i < 11; ++i) {
        const bool colour = i < 8;
        desc.Width = desc.Height = colour ? kColour : kMap;
        desc.MipLevels = colour ? kMips : 1;
        for (UINT m = 0; m < desc.MipLevels; ++m) {
            for (UINT p = 0; p < (desc.Width >> m) * (desc.Width >> m); ++p) {
                static const uint32_t kWeights[] = {0, 0, 64, 127, 128, 255};
                uint32_t& t = texels[m][p];
                t = colour ? (random(0x1000000) | (random(4) * 85) << 24)
                           : kWeights[random(6)] | kWeights[random(6)] << 8 | random(256) << 16 | random(256) << 24;
                if (i == 8 && random(3) == 0) t = 0x80008080u;
            }
        }
        for (auto& e : pages) {
            e[0] = unit();
            e[1] = unit();
            e[2] = static_cast<float>(random(5)) * 25;
            e[3] = i == 9 && !random(3) ? 0 : static_cast<float>(1 + random(4)) + static_cast<float>(random(4)) / 16;
        }
        desc.Format = i < 9 ? DXGI_FORMAT_R8G8B8A8_UNORM : DXGI_FORMAT_R32G32B32A32_FLOAT;
        D3D11_SUBRESOURCE_DATA init[kMips];
        for (UINT m = 0; m < desc.MipLevels; ++m) {
            init[m] = {i < 9 ? static_cast<const void*>(texels[m]) : pages, (desc.Width >> m) * (i < 9 ? 4u : 16u), 0};
        }
        ID3D11Texture2D* tex = nullptr;
        CHECK_HR(device->CreateTexture2D(&desc, init, &tex), "Map failed");
        CHECK_HR(device->CreateShaderResourceView(tex, nullptr, i < 8 ? &maps[i] : i == 8 ? &mask : &table[i - 9]), "SRV failed");
        SafeRelease(tex);
    }
    D3D11_SAMPLER_DESC sd{};
    sd.AddressU = sd.AddressV = sd.AddressW = D3D11_TEXTURE_ADDRESS_WRAP;
    sd.Filter = D3D11_FILTER_MIN_MAG_MIP_POINT;
    sd.MaxLOD = D3D11_FLOAT32_MAX;
    ID3D11SamplerState *point = nullptr, *linear = nullptr;
    CHECK_HR(device->CreateSamplerState(&sd, &point), "Sampler failed");
    sd.Filter = D3D11_FILTER_MIN_MAG_MIP_LINEAR;
    CHECK_HR(device->CreateSamplerState(&sd, &linear), "Sampler failed");
    const uint32_t before = state;
    // Smoke: mostly no particles, in blocks; which pixels are at an edge; the lit screen to blend with, in its own format.
    ID3D11ShaderResourceView *coverage = nullptr, *edges = nullptr;
    for (int i = 0; i < 2; ++i) {
        for (UINT m = 0; m < 2; ++m) {
            const UINT width = kMap >> m;
            for (UINT p = 0; p < width * width; ++p) {
                const bool empty = ((p % width) * 4 / width + p / width * 4 / width) % 2 || !random(8);
                texels[m][p] = i ? random(2) : empty ? 0 : random(0x10000);
            }
        }
        desc.Width = desc.Height = kMap;
        desc.MipLevels = i ? 1 : 2;
        desc.Format = i ? DXGI_FORMAT_R32_UINT : DXGI_FORMAT_R8G8B8A8_UNORM;
        const D3D11_SUBRESOURCE_DATA init[2] = {{texels[0], kMap * 4, 0}, {texels[1], kMap * 2, 0}};
        ID3D11Texture2D* tex = nullptr;
        CHECK_HR(device->CreateTexture2D(&desc, init, &tex), "Smoke map failed");
        CHECK_HR(device->CreateShaderResourceView(tex, nullptr, i ? &edges : &coverage), "SRV failed");
        SafeRelease(tex);
    }
    desc.Width = desc.Height = kSize;
    desc.MipLevels = 1;
    desc.Format = DXGI_FORMAT_R11G11B10_FLOAT;
    desc.BindFlags = D3D11_BIND_RENDER_TARGET;
    ID3D11Texture2D *lit = nullptr, *litStaging = nullptr;
    ID3D11RenderTargetView* litRtv = nullptr;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &lit), "Target failed");
    CHECK_HR(device->CreateRenderTargetView(lit, nullptr, &litRtv), "RTV failed");
    desc.BindFlags = 0;
    desc.Usage = D3D11_USAGE_STAGING;
    desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &litStaging), "Staging texture failed");
    D3D11_BLEND_DESC over{};
    over.RenderTarget[0] = {TRUE, D3D11_BLEND_INV_SRC_ALPHA, D3D11_BLEND_SRC_ALPHA, D3D11_BLEND_OP_ADD,
                            D3D11_BLEND_ZERO, D3D11_BLEND_INV_SRC_ALPHA, D3D11_BLEND_OP_ADD, D3D11_COLOR_WRITE_ENABLE_ALL};
    ID3D11BlendState* blend = nullptr;
    CHECK_HR(device->CreateBlendState(&over, &blend), "Blend state failed");
    D3D11_RASTERIZER_DESC sides{D3D11_FILL_SOLID, D3D11_CULL_NONE};
    sides.FrontCounterClockwise = TRUE;
    ID3D11RasterizerState* backs = nullptr;
    CHECK_HR(device->CreateRasterizerState(&sides, &backs), "Rasterizer state failed");
    state = before;  // so that adding a surface does not change the pictures of those before it
    static float constants[2][96][4];
    float corners[10][4];
    D3D11_BUFFER_DESC bd{sizeof constants[0], D3D11_USAGE_DEFAULT, D3D11_BIND_CONSTANT_BUFFER, 0, 0, 0};
    ID3D11Buffer *cbs[2] = {}, *vsCb = nullptr;
    CHECK_HR(device->CreateBuffer(&bd, nullptr, &cbs[0]), "Constants failed");
    CHECK_HR(device->CreateBuffer(&bd, nullptr, &cbs[1]), "Constants failed");
    bd.ByteWidth = sizeof corners;
    CHECK_HR(device->CreateBuffer(&bd, nullptr, &vsCb), "Constants failed");
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    ctx->VSSetConstantBuffers(0, 1, &vsCb);
    ctx->PSSetConstantBuffers(0, 2, cbs);
    const D3D11_VIEWPORT vp{0, 0, kSize, kSize, 0, 1};
    ctx->RSSetViewports(1, &vp);

    std::swprintf(path, MAX_PATH, L"%ls\\result.bin", folder);
    FILE* result = _wfopen(path, L"wb");
    CHECK(result, "Failed to write result.bin");
    for (int draw = 0; draw < kDraws; ++draw) {
        const int surface = draw < 4 * kRuns ? draw % 4 : 4 + draw % 3;  // as FAST_SURFACES in build_proxy.py
        const bool ground = surface == 0, wall = surface == 1, smoke = surface == 6;
        const bool filtered = surface >= 4 && draw / 4 % 2;
        for (auto& buffer : constants) {
            for (auto& c : buffer) {
                for (float& f : c) f = unit();
            }
        }
        for (auto& c : corners) {
            for (float& f : c) f = unit() + 0.1f;
        }
        if (wall) {
            auto& c = constants[0];
            for (int i = 2; i < 4; ++i) reinterpret_cast<uint32_t&>(c[0][i]) = random(2);
            for (int i = 0; i < 2; ++i) reinterpret_cast<uint32_t&>(c[83][i]) = random(2);
            c[76][2] = static_cast<float>(random(2));
            // Equal layer strengths half the time, so equal mask weights stay equal.
            for (int i = 77; i < 80; ++i) c[i][3] = random(2) ? 1.0f : unit();
            for (float& f : c[82]) f = static_cast<float>(1 + random(4));
        } else if (smoke) {
            constants[0][8][0] = constants[0][8][1] = random(2) ? 1.0f : 0.75f;
            for (int i = 0; i < 4; ++i) constants[1][0][i] = i < 2 ? kMap : 1.0f / kMap;
        } else if (!ground) {
            auto& c = constants[0];
            if (surface >= 4) {  // the settings
                for (int i = 0; i < 4; ++i) reinterpret_cast<uint32_t&>(c[22][i]) = random(3) > 0;
                reinterpret_cast<uint32_t&>(c[23][0]) = random(2);
            }
            c[30][0] = random(2) ? unit() * 0.6f : 85.0f / 255;  // alpha test, often an exact tie
        } else {
            auto& c = constants[1];
            c[9][0] = static_cast<float>(8 << random(4));
            c[9][1] = static_cast<float>(random(6));
            c[16][0] = static_cast<float>(random(5)) * 25;  // now: pages born then, earlier (faded in) or later
            c[16][1] = 65535;
            c[16][2] = random(2) ? 0.02f : 1.0f;
            for (int i = 4; i < 8; ++i) c[i][2] = c[i][3] = random(4) ? 0.2f : 0.6f;
        }
        ctx->UpdateSubresource(cbs[0], 0, nullptr, constants[0], 0, 0);
        ctx->UpdateSubresource(cbs[1], 0, nullptr, constants[1], 0, 0);
        ctx->UpdateSubresource(vsCb, 0, nullptr, corners, 0, 0);
        ID3D11ShaderResourceView* views[8];
        for (int i = 0; i < 8; ++i) views[i] = maps[i];
        if (wall) {
            views[1] = mask;
        } else if (ground) {
            views[0] = table[0];
            views[1] = table[1];
        } else if (smoke) {
            views[1] = table[0];
            views[3] = coverage;
            views[4] = edges;
        }
        ID3D11SamplerState* samplers[8];
        for (int i = 0; i < 8; ++i) samplers[i] = filtered || (smoke && i == 1) ? linear : point;
        ctx->PSSetSamplers(0, 8, samplers);
        ctx->PSSetShaderResources(0, 8, views);
        ctx->VSSetShader(vs[surface], nullptr, 0);
        ctx->PSSetShader(ps[surface], nullptr, 0);
        const FLOAT grey[4] = {0.5f, 0.5f, 0.5f, 0.5f};  // no shader writes this everywhere, so discarded pixels show
        for (auto* rtv : rtvs) ctx->ClearRenderTargetView(rtv, grey);
        if (smoke) {
            static uint32_t screen[kSize * kSize];
            for (uint32_t& s : screen) s = (random(0x7000) & 0x7bf) | (random(0x7000) & 0x7bf) << 11 | (random(0x7000) & 0x3df) << 22;
            ctx->UpdateSubresource(lit, 0, nullptr, screen, kSize * 4, 0);
        }
        ctx->OMSetRenderTargets(smoke ? 1 : kTargets, smoke ? &litRtv : rtvs, nullptr);
        ctx->OMSetBlendState(smoke ? blend : nullptr, nullptr, ~0u);
        ctx->RSSetState(draw / 8 % 2 ? backs : nullptr);  // leaves are seen from both sides
        ctx->Draw(3, 0);
        for (int i = 0; i < kTargets; ++i) {
            const bool hdr = smoke && i == 0;
            ID3D11Texture2D* copy = hdr ? litStaging : staging[i == 3];
            ctx->CopyResource(copy, hdr ? lit : targets[i]);
            D3D11_MAPPED_SUBRESOURCE map;
            CHECK_HR(ctx->Map(copy, 0, D3D11_MAP_READ, 0, &map), "Map failed");
            for (int y = 0; y < kSize; ++y) {
                std::fwrite(static_cast<const uint8_t*>(map.pData) + y * map.RowPitch, 4, kSize, result);
            }
            ctx->Unmap(copy, 0);
        }
    }
    std::fclose(result);
    std::printf("Fast surface run finished\n");
    SafeRelease(ctx);
    SafeRelease(device);
    return 0;
}
// The shaders of shader_patches.h, each with a vertex shader made for its inputs: random constants (whole numbers, zero and
// fractions), corner values (some constant, zero or one over the whole target) and textures. The game's shaders and ours
// must write the same bits.
int CheckPatches(PFN_D3D11CreateDevice pCreateDevice, const wchar_t* folder, int patches) {
    constexpr int kRuns = 150, kSize = 32, kTargets = 5, kSlots = 48, kMaps = 6, kMap = 64, kMips = 7;
    const D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
    ID3D11Device* device = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    CHECK_HR(pCreateDevice(TestAdapter(), kDriver, nullptr, 0, &level, 1, D3D11_SDK_VERSION, &device, nullptr, &ctx),
             "D3D11CreateDevice failed");
    uint32_t state = 4711;
    auto random = [&](uint32_t n) {
        state ^= state << 13;
        state ^= state >> 17;
        state ^= state << 5;
        return state % n;
    };
    auto unit = [&]() { return static_cast<float>(random(1025)) / 1024; };
    D3D11_TEXTURE2D_DESC desc{kSize, kSize, 1, 1, DXGI_FORMAT_R16G16B16A16_FLOAT, {1, 0}, D3D11_USAGE_DEFAULT, D3D11_BIND_RENDER_TARGET, 0, 0};
    ID3D11Texture2D *targets[kTargets] = {}, *staging = nullptr;
    ID3D11RenderTargetView* rtvs[kTargets] = {};
    for (int i = 0; i < kTargets; ++i) {
        CHECK_HR(device->CreateTexture2D(&desc, nullptr, &targets[i]), "Target failed");
        CHECK_HR(device->CreateRenderTargetView(targets[i], nullptr, &rtvs[i]), "RTV failed");
    }
    desc.BindFlags = 0;
    desc.Usage = D3D11_USAGE_STAGING;
    desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &staging), "Staging texture failed");
    // The last map has only 0 and 255 in it, so that blend weights are often exactly zero. As one layer, four layers and whole numbers.
    static uint32_t texels[kMips][kMap * kMap];
    ID3D11ShaderResourceView* maps[3][kMaps] = {};
    desc = {kMap, kMap, kMips, 1, DXGI_FORMAT_R8G8B8A8_UNORM, {1, 0}, D3D11_USAGE_DEFAULT, D3D11_BIND_SHADER_RESOURCE, 0, 0};
    for (int kind = 0; kind < 3; ++kind) {
        desc.ArraySize = kind == 1 ? 4 : 1;
        desc.Format = kind == 2 ? DXGI_FORMAT_R8G8B8A8_UINT : DXGI_FORMAT_R8G8B8A8_UNORM;
        for (int i = 0; i < kMaps; ++i) {
            D3D11_SUBRESOURCE_DATA init[4 * kMips];
            for (int m = 0; m < kMips; ++m) {
                for (int t = 0; t < (kMap >> m) * (kMap >> m); ++t) {
                    texels[m][t] = 0;
                    for (int b = 0; b < 32; b += 8) texels[m][t] |= (i == kMaps - 1 ? random(3) / 2 * 255 : random(256)) << b;
                }
                for (UINT a = 0; a < desc.ArraySize; ++a) init[a * kMips + m] = {texels[m], (kMap >> m) * 4u, 0};
            }
            ID3D11Texture2D* tex = nullptr;
            CHECK_HR(device->CreateTexture2D(&desc, init, &tex), "Map failed");
            D3D11_SHADER_RESOURCE_VIEW_DESC vd{desc.Format, D3D11_SRV_DIMENSION_TEXTURE2DARRAY, {}};
            vd.Texture2DArray = {0, static_cast<UINT>(-1), 0, desc.ArraySize};
            CHECK_HR(device->CreateShaderResourceView(tex, kind == 1 ? &vd : nullptr, &maps[kind][i]), "SRV failed");
            SafeRelease(tex);
        }
    }
    D3D11_SAMPLER_DESC sd{};
    sd.AddressU = sd.AddressV = sd.AddressW = D3D11_TEXTURE_ADDRESS_WRAP;
    sd.MaxLOD = D3D11_FLOAT32_MAX;
    ID3D11SamplerState* samplers[2][16] = {};
    for (int i = 0; i < 2; ++i) {
        sd.Filter = i ? D3D11_FILTER_MIN_MAG_MIP_LINEAR : D3D11_FILTER_MIN_MAG_MIP_POINT;
        CHECK_HR(device->CreateSamplerState(&sd, &samplers[i][0]), "Sampler failed");
        for (auto& same : samplers[i]) same = samplers[i][0];
    }
    static float constants[4][256][4];
    float corners[48][4];
    ID3D11Buffer *cbs[4] = {}, *vsCb = nullptr;
    D3D11_BUFFER_DESC bd{sizeof constants[0], D3D11_USAGE_DEFAULT, D3D11_BIND_CONSTANT_BUFFER, 0, 0, 0};
    for (auto& cb : cbs) CHECK_HR(device->CreateBuffer(&bd, nullptr, &cb), "Constants failed");
    bd.ByteWidth = sizeof corners;
    CHECK_HR(device->CreateBuffer(&bd, nullptr, &vsCb), "Constants failed");
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    ctx->VSSetConstantBuffers(0, 1, &vsCb);
    ctx->PSSetConstantBuffers(0, 4, cbs);
    ctx->OMSetRenderTargets(kTargets, rtvs, nullptr);
    const D3D11_VIEWPORT vp{0, 0, kSize, kSize, 0, 1};
    ctx->RSSetViewports(1, &vp);
    wchar_t path[MAX_PATH];
    std::swprintf(path, MAX_PATH, L"%ls\\result.bin", folder);
    FILE* result = _wfopen(path, L"wb");
    CHECK(result, "Failed to write result.bin");
    for (int patch = 0; patch < patches; ++patch) {
        // The code of both shaders, and the kind of texture at each slot.
        uint8_t* bytes[3] = {};
        size_t sizes[3] = {};
        const wchar_t* names[3] = {L"ps", L"vs", L"kinds"};
        for (int i = 0; i < 3; ++i) {
            std::swprintf(path, MAX_PATH, L"%ls\\%ls_%d.bin", folder, names[i], patch);
            CHECK(ReadFileBytes(path, &bytes[i], &sizes[i]), "Failed to read a patch test file");
        }
        CHECK(sizes[2] == kSlots, "Wrong number of texture slots");
        ID3D11PixelShader* ps = nullptr;
        ID3D11VertexShader* vs = nullptr;
        CHECK_HR(device->CreatePixelShader(bytes[0], sizes[0], nullptr, &ps), "Pixel shader rejected");
        CHECK_HR(device->CreateVertexShader(bytes[1], sizes[1], nullptr, &vs), "Vertex shader rejected");
        ctx->PSSetShader(ps, nullptr, 0);
        ctx->VSSetShader(vs, nullptr, 0);
        for (int run = 0; run < kRuns; ++run) {
            for (auto& buffer : constants) {
                for (auto& c : buffer) {
                    for (float& f : c) {
                        const uint32_t kind = random(8);
                        f = kind == 0 ? 0.0f : kind == 1 ? 1.0f : unit();
                        if (kind == 2) reinterpret_cast<uint32_t&>(f) = 1;
                    }
                }
                ctx->UpdateSubresource(cbs[&buffer - constants], 0, nullptr, buffer, 0, 0);
            }
            for (int input = 0; input < 16; ++input) {
                for (int c = 0; c < 4; ++c) {
                    const uint32_t kind = random(6);
                    const float same = kind == 0 ? 0.0f : kind == 1 ? 1.0f : unit();
                    for (int corner = 0; corner < 3; ++corner) corners[3 * input + corner][c] = kind < 3 ? same : unit() * 1.5f;
                }
            }
            ctx->UpdateSubresource(vsCb, 0, nullptr, corners, 0, 0);
            ID3D11ShaderResourceView* views[kSlots];
            for (int i = 0; i < kSlots; ++i) {
                const uint32_t map = random(kMaps + 1);
                views[i] = bytes[2][i] && map < kMaps ? maps[bytes[2][i] - 1][map] : nullptr;  // sometimes none: reads as zero
            }
            ctx->PSSetShaderResources(0, kSlots, views);
            ctx->PSSetSamplers(0, 16, samplers[random(2)]);
            const FLOAT grey[4] = {0.5f, 0.5f, 0.5f, 0.5f};
            for (auto* rtv : rtvs) ctx->ClearRenderTargetView(rtv, grey);
            ctx->Draw(3, 0);
            for (auto* target : targets) {
                ctx->CopyResource(staging, target);
                D3D11_MAPPED_SUBRESOURCE map;
                CHECK_HR(ctx->Map(staging, 0, D3D11_MAP_READ, 0, &map), "Map failed");
                for (int y = 0; y < kSize; ++y) {
                    std::fwrite(static_cast<const uint8_t*>(map.pData) + y * map.RowPitch, 8, kSize, result);
                }
                ctx->Unmap(staging, 0);
            }
        }
        SafeRelease(ps);
        SafeRelease(vs);
        for (auto* b : bytes) std::free(b);
    }
    std::fclose(result);
    SafeRelease(ctx);
    SafeRelease(device);
    return 0;
}

// The game's upscale of its half-size shading, drawn with random depths (in steps, so that neighbours are often equal) and
// shading, at the scales of dynamic resolution as well.
int CheckShadingUpscale(PFN_D3D11CreateDevice pCreateDevice, const wchar_t* folder) {
    constexpr UINT kW = 128, kH = 72;
    const D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
    ID3D11Device* device = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    CHECK_HR(pCreateDevice(TestAdapter(), kDriver, nullptr, 0, &level, 1, D3D11_SDK_VERSION, &device, nullptr, &ctx),
             "D3D11CreateDevice failed");
    ID3D11VertexShader* vs = nullptr;
    ID3D11PixelShader* ps = nullptr;
    for (int i = 0; i < 2; ++i) {
        wchar_t path[MAX_PATH];
        uint8_t* code = nullptr;
        size_t size = 0;
        std::swprintf(path, MAX_PATH, L"%ls\\%ls.dxbc", folder, i ? L"ps" : L"vs");
        CHECK(ReadFileBytes(path, &code, &size), "Failed to read an upscale shader");
        CHECK_HR(i ? device->CreatePixelShader(code, size, nullptr, &ps) : device->CreateVertexShader(code, size, nullptr, &vs), "Shader rejected");
        std::free(code);
    }
    D3D11_TEXTURE2D_DESC desc{kW, kH, 2, 1, DXGI_FORMAT_R32_FLOAT, {1, 0}, D3D11_USAGE_DEFAULT, D3D11_BIND_SHADER_RESOURCE, 0, 0};
    ID3D11Texture2D *depth = nullptr, *shading = nullptr, *target = nullptr, *staging = nullptr;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &depth), "Depth failed");
    desc = {kW / 2, kH / 2, 1, 1, DXGI_FORMAT_B8G8R8A8_UNORM, {1, 0}, D3D11_USAGE_DEFAULT, D3D11_BIND_SHADER_RESOURCE, 0, 0};
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &shading), "Shading failed");
    desc.Width = kW;
    desc.Height = kH;
    desc.BindFlags = D3D11_BIND_RENDER_TARGET;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &target), "Target failed");
    desc.BindFlags = 0;
    desc.Usage = D3D11_USAGE_STAGING;
    desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &staging), "Staging texture failed");
    ID3D11ShaderResourceView* views[2] = {};
    ID3D11RenderTargetView* rtv = nullptr;
    CHECK_HR(device->CreateShaderResourceView(shading, nullptr, &views[0]), "SRV failed");
    CHECK_HR(device->CreateShaderResourceView(depth, nullptr, &views[1]), "SRV failed");
    CHECK_HR(device->CreateRenderTargetView(target, nullptr, &rtv), "RTV failed");
    D3D11_SAMPLER_DESC sd{};
    sd.AddressU = sd.AddressV = sd.AddressW = D3D11_TEXTURE_ADDRESS_CLAMP;
    sd.MaxLOD = D3D11_FLOAT32_MAX;
    ID3D11SamplerState* samplers[2] = {};
    CHECK_HR(device->CreateSamplerState(&sd, &samplers[0]), "Sampler failed");
    samplers[1] = samplers[0];
    ID3D11Buffer* cbs[3] = {};
    D3D11_BUFFER_DESC bd{16 * 16, D3D11_USAGE_DEFAULT, D3D11_BIND_CONSTANT_BUFFER, 0, 0, 0};
    for (auto& cb : cbs) CHECK_HR(device->CreateBuffer(&bd, nullptr, &cb), "Constants failed");
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    ctx->VSSetShader(vs, nullptr, 0);
    ctx->PSSetConstantBuffers(0, 3, cbs);
    ctx->PSSetShaderResources(0, 2, views);
    ctx->PSSetSamplers(0, 2, samplers);
    ctx->OMSetRenderTargets(1, &rtv, nullptr);
    const D3D11_VIEWPORT vp{0, 0, kW, kH, 0, 1};
    ctx->RSSetViewports(1, &vp);
    uint32_t state = 99;
    auto random = [&](uint32_t n) {
        state ^= state << 13;
        state ^= state >> 17;
        state ^= state << 5;
        return state % n;
    };
    wchar_t path[MAX_PATH];
    std::swprintf(path, MAX_PATH, L"%ls\\result.bin", folder);
    FILE* result = _wfopen(path, L"wb");
    CHECK(result, "Failed to write result.bin");
    for (int run = 0; run < 24; ++run) {
        static float metres[kW * kH];
        static uint32_t shades[kW * kH / 4];
        for (UINT mip = 0; mip < 2; ++mip) {
            for (float& m : metres) m = (random(9) ? 1.0f : -1.0f) * (random(3) ? 0.01f * static_cast<float>(random(6)) : static_cast<float>(random(100000)) / 100000);
            ctx->UpdateSubresource(depth, mip, nullptr, metres, (kW >> mip) * 4, 0);
        }
        for (uint32_t& s : shades) s = random(0x10000) | random(0x10000) << 16;
        ctx->UpdateSubresource(shading, 0, nullptr, shades, kW / 2 * 4, 0);
        const float scale = run % 4 ? 1.0f : 0.75f;
        float constants[16][4] = {};
        constants[2][0] = constants[2][1] = constants[8][0] = constants[8][1] = scale;
        ctx->UpdateSubresource(cbs[0], 0, nullptr, constants, 0, 0);
        ctx->UpdateSubresource(cbs[1], 0, nullptr, constants, 0, 0);
        const float size[16][4] = {{kW, kH, 1.0f / kW, 1.0f / kH}};
        ctx->UpdateSubresource(cbs[2], 0, nullptr, size, 0, 0);
        ctx->PSSetShader(ps, nullptr, 0);
        ctx->Draw(3, 0);
        ID3D11PixelShader* bound = nullptr;
        ctx->PSGetShader(&bound, nullptr, nullptr);
        CHECK(bound == ps, "The game's upscale shader is not bound any more");
        SafeRelease(bound);
        ctx->CopyResource(staging, target);
        D3D11_MAPPED_SUBRESOURCE map;
        CHECK_HR(ctx->Map(staging, 0, D3D11_MAP_READ, 0, &map), "Map failed");
        for (UINT y = 0; y < kH; ++y) std::fwrite(static_cast<const uint8_t*>(map.pData) + y * map.RowPitch, 4, kW, result);
        ctx->Unmap(staging, 0);
    }
    std::fclose(result);
    SafeRelease(ctx);
    SafeRelease(device);
    return 0;
}

// Tank probe: the NVIDIA compute pass must give the two drawn passes' grid, bit for bit. The shaders come from the
// folder; cells of 8 x 8 to 16 x 16 pixels, with dynamic resolution and all material flags.
int CheckTankProbe(PFN_D3D11CreateDevice pCreateDevice, const wchar_t* folder) {
    constexpr UINT kGridW = 160, kGridH = 90, kMaxCell = 16, kW = kGridW * kMaxCell, kH = kGridH * kMaxCell;
    const D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
    ID3D11Device* device = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    CHECK_HR(pCreateDevice(TestAdapter(), kDriver, nullptr, 0, &level, 1, D3D11_SDK_VERSION, &device, nullptr, &ctx),
             "D3D11CreateDevice failed");
    uint8_t* code[4] = {};
    size_t size[4] = {};
    const wchar_t* names[4] = {L"vs", L"sum", L"grid", L"cs"};
    for (int i = 0; i < 4; ++i) {
        wchar_t path[MAX_PATH];
        std::swprintf(path, MAX_PATH, L"%ls\\%ls.dxbc", folder, names[i]);
        CHECK(ReadFileBytes(path, &code[i], &size[i]), "Failed to read a probe shader");
    }
    ID3D11VertexShader* vs = nullptr;
    ID3D11PixelShader *sum = nullptr, *finish = nullptr;
    ID3D11ComputeShader* cs = nullptr;
    CHECK_HR(device->CreateVertexShader(code[0], size[0], nullptr, &vs), "VS rejected");
    CHECK_HR(device->CreatePixelShader(code[1], size[1], nullptr, &sum), "Sum shader rejected");
    CHECK_HR(device->CreatePixelShader(code[2], size[2], nullptr, &finish), "Grid shader rejected");
    CHECK_HR(device->CreateComputeShader(code[3], size[3], nullptr, &cs), "Compute shader rejected");

    static float metresOf[kW * kH];
    static uint32_t depth[kW * kH], flags[kW * kH];
    uint32_t state = 777;
    auto random = [&](uint32_t n) {
        state ^= state << 13;
        state ^= state >> 17;
        state ^= state << 5;
        return state % n;
    };
    for (UINT i = 0; i < kW * kH; ++i) {
        const UINT object = (i % kW / 23 * 7 + i / kW / 17 * 13) % 41;  // blocks of like depth, some of them tanks or sky
        float metres = random(97) == 0 ? 0.1f : 0.3f + static_cast<float>(object * object) + static_cast<float>(random(1000)) / 500;
        if (object == 40) metres = 25000.0f;
        metresOf[i] = (random(50) ? 1.0f : -1.0f) * metres;
        reinterpret_cast<float&>(depth[i]) = metresOf[i] / 25000.0f;
        flags[i] = (object % 4 ? random(256) : 5u | random(8) << 5) << 24 | random(0x1000000);
    }
    D3D11_TEXTURE2D_DESC desc{kW, kH, 1, 1, DXGI_FORMAT_R32_FLOAT, {1, 0}, D3D11_USAGE_DEFAULT, D3D11_BIND_SHADER_RESOURCE, 0, 0};
    ID3D11ShaderResourceView *inputs[2] = {}, *sumsSrv = nullptr;
    ID3D11Texture2D* depthTex = nullptr;
    for (int i = 0; i < 2; ++i) {
        const D3D11_SUBRESOURCE_DATA init{i ? flags : depth, kW * 4, 0};
        ID3D11Texture2D* tex = nullptr;
        desc.Format = i ? DXGI_FORMAT_B8G8R8A8_UNORM : DXGI_FORMAT_R32_FLOAT;
        CHECK_HR(device->CreateTexture2D(&desc, &init, &tex), "Input failed");
        CHECK_HR(device->CreateShaderResourceView(tex, nullptr, &inputs[i]), "SRV failed");
        if (i) SafeRelease(tex);
        else depthTex = tex;
    }
    desc.Width = kGridW;
    desc.Height = kGridH;
    desc.Format = DXGI_FORMAT_R32G32B32A32_FLOAT;
    desc.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_UNORDERED_ACCESS;
    ID3D11Texture2D* grids[3] = {};  // sums, drawn grid, computed grid
    ID3D11RenderTargetView* rtvs[2] = {};
    ID3D11UnorderedAccessView *uav = nullptr, *noUav = nullptr;
    for (auto& grid : grids) CHECK_HR(device->CreateTexture2D(&desc, nullptr, &grid), "Grid failed");
    CHECK_HR(device->CreateRenderTargetView(grids[0], nullptr, &rtvs[0]), "RTV failed");
    CHECK_HR(device->CreateRenderTargetView(grids[1], nullptr, &rtvs[1]), "RTV failed");
    CHECK_HR(device->CreateShaderResourceView(grids[0], nullptr, &sumsSrv), "SRV failed");
    CHECK_HR(device->CreateUnorderedAccessView(grids[2], nullptr, &uav), "UAV failed");
    desc.BindFlags = 0;
    desc.Usage = D3D11_USAGE_STAGING;
    desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    ID3D11Texture2D* staging[2] = {};
    for (auto& s : staging) CHECK_HR(device->CreateTexture2D(&desc, nullptr, &s), "Staging texture failed");
    D3D11_BLEND_DESC add{};
    add.RenderTarget[0] = {TRUE, D3D11_BLEND_ONE, D3D11_BLEND_ONE, D3D11_BLEND_OP_ADD,
                           D3D11_BLEND_ONE, D3D11_BLEND_ONE, D3D11_BLEND_OP_ADD, D3D11_COLOR_WRITE_ENABLE_ALL};
    ID3D11BlendState* blend = nullptr;
    CHECK_HR(device->CreateBlendState(&add, &blend), "Blend state failed");
    const D3D11_BUFFER_DESC bd{16, D3D11_USAGE_DEFAULT, D3D11_BIND_CONSTANT_BUFFER, 0, 0, 0};
    ID3D11Buffer* cb = nullptr;
    CHECK_HR(device->CreateBuffer(&bd, nullptr, &cb), "Constants failed");
    // The far plane, which scales the depth, comes from the game's PerView and differs between maps.
    const D3D11_BUFFER_DESC pv{1184, D3D11_USAGE_DEFAULT, D3D11_BIND_CONSTANT_BUFFER, 0, 0, 0};
    ID3D11Buffer* perView = nullptr;
    CHECK_HR(device->CreateBuffer(&pv, nullptr, &perView), "PerView failed");
    ctx->PSSetConstantBuffers(2, 1, &perView);
    ctx->CSSetConstantBuffers(2, 1, &perView);
    static float metresGrid[kGridH][4 * kGridW];
    const D3D11_VIEWPORT vp{0, 0, kGridW, kGridH, 0, 1};
    ctx->RSSetViewports(1, &vp);
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    const UINT used[][2] = {{1920, 1080}, {2560, 1440}, {1280, 720}, {1366, 768}, {1613, 907}, {1600, 1200}};
    for (const auto& u : used) for (const float farPlane : {25000.0f, 40000.0f}) {
        float view[1184 / 4] = {};
        view[70 * 4] = farPlane;
        ctx->UpdateSubresource(perView, 0, nullptr, view, 0, 0);
        for (UINT i = 0; i < kW * kH; ++i) reinterpret_cast<float&>(depth[i]) = metresOf[i] / farPlane;
        ctx->UpdateSubresource(depthTex, 0, nullptr, depth, kW * 4, 0);
        const UINT params[4] = {(u[0] + kGridW - 1) / kGridW, (u[1] + kGridH - 1) / kGridH, u[0], u[1]};
        const FLOAT zero[4] = {};
        ID3D11ShaderResourceView* none[3] = {};
        ctx->UpdateSubresource(cb, 0, nullptr, params, 0, 0);
        ctx->ClearRenderTargetView(rtvs[0], zero);
        ctx->OMSetRenderTargets(1, &rtvs[0], nullptr);
        ctx->OMSetBlendState(blend, nullptr, ~0u);
        ctx->VSSetShader(vs, nullptr, 0);
        ctx->PSSetShader(sum, nullptr, 0);
        ctx->PSSetShaderResources(0, 2, inputs);
        ctx->PSSetConstantBuffers(0, 1, &cb);
        ctx->DrawInstanced(3, ((params[0] + 15) / 16) * ((params[1] + 7) / 8), 0, 0);
        ctx->OMSetRenderTargets(1, &rtvs[1], nullptr);
        ctx->OMSetBlendState(nullptr, nullptr, ~0u);
        ctx->PSSetShader(finish, nullptr, 0);
        ctx->PSSetShaderResources(2, 1, &sumsSrv);
        ctx->Draw(3, 0);
        ctx->PSSetShaderResources(0, 3, none);
        ctx->CSSetShader(cs, nullptr, 0);
        ctx->CSSetShaderResources(0, 2, inputs);
        ctx->CSSetConstantBuffers(0, 1, &cb);
        ctx->CSSetUnorderedAccessViews(0, 1, &uav, nullptr);
        ctx->Dispatch(kGridW, kGridH, 1);
        ctx->CSSetUnorderedAccessViews(0, 1, &noUav, nullptr);
        D3D11_MAPPED_SUBRESOURCE map[2];
        UINT different = 0, tanks = 0;
        float worst = 0.0f, scaleError = 0.0f;
        for (int i = 0; i < 2; ++i) {
            ctx->CopyResource(staging[i], grids[i + 1]);
            CHECK_HR(ctx->Map(staging[i], 0, D3D11_MAP_READ, 0, &map[i]), "Map failed");
        }
        for (UINT y = 0; y < kGridH; ++y) {
            const float* a = reinterpret_cast<const float*>(static_cast<const uint8_t*>(map[0].pData) + y * map[0].RowPitch);
            const float* b = reinterpret_cast<const float*>(static_cast<const uint8_t*>(map[1].pData) + y * map[1].RowPitch);
            for (UINT x = 0; x < 4 * kGridW; ++x) {
                different += a[x] != b[x];
                worst = std::max(worst, std::fabs(a[x] - b[x]) / std::max(std::fabs(a[x]), 1e-6f));
                tanks += x % 4 == 0 && a[x] > 0.0f;
                if (farPlane == 25000.0f) metresGrid[y][x] = a[x];
                scaleError = std::max(scaleError, std::fabs(a[x] - metresGrid[y][x]) / std::max(metresGrid[y][x], 1e-6f));
            }
        }
        for (int i = 0; i < 2; ++i) ctx->Unmap(staging[i], 0);
        std::printf("Tank probe %ux%u, far plane %.0f m: %u different values, worst %.2g, %u cells with a tank\n", u[0], u[1],
                    static_cast<double>(farPlane), different, static_cast<double>(worst), tanks);
        CHECK(tanks > 100, "The probe test must contain tanks");
        CHECK(scaleError <= 1e-3f, "The probe's metres depend on the map's far plane");
        CHECK(worst <= 1e-5f, "The compute probe does not match the drawn one");
    }
    SafeRelease(ctx);
    SafeRelease(device);
    return 0;
}

// Hidden water (water_skip.cpp): random cameras, walls and pieces of water with the game's stencil and copy shaders.
// The copy may be left out only if not one pixel of the water, waves included, is in front of the walls.
// Some scenes also turn the depth into distances before and after the water (depth_redo.cpp); their results go to a file.
int CheckWaterSkip(PFN_D3D11CreateDevice pCreateDevice, const wchar_t* folder, bool expectSkips) {
    constexpr UINT kW = 640, kH = 360, kPieces = 3, kWalls = 2, kScenes = 4000, kDistances = 4;
    const D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
    ID3D11Device* device = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    CHECK_HR(pCreateDevice(TestAdapter(), kDriver, nullptr, 0, &level, 1, D3D11_SDK_VERSION, &device, nullptr, &ctx),
             "D3D11CreateDevice failed");
    uint8_t* code[7] = {};
    size_t size[7] = {};
    const wchar_t* names[7] = {L"stencil_vs", L"stencil_ps", L"copy_vs", L"copy_ps", L"flat_vs", L"full_ps", L"half_ps"};
    for (int i = 0; i < 7; ++i) {
        wchar_t path[MAX_PATH];
        std::swprintf(path, MAX_PATH, L"%ls\\%ls.dxbc", folder, names[i]);
        CHECK(ReadFileBytes(path, &code[i], &size[i]), "Failed to read a water shader");
    }
    ID3D11VertexShader *stencilVs = nullptr, *copyVs = nullptr, *flatVs = nullptr;
    ID3D11PixelShader *stencilPs = nullptr, *copyPs = nullptr, *fullPs = nullptr, *halfPs = nullptr;
    CHECK_HR(device->CreateVertexShader(code[0], size[0], nullptr, &stencilVs), "Stencil VS rejected");
    CHECK_HR(device->CreatePixelShader(code[1], size[1], nullptr, &stencilPs), "Stencil PS rejected");
    CHECK_HR(device->CreateVertexShader(code[2], size[2], nullptr, &copyVs), "Copy VS rejected");
    CHECK_HR(device->CreatePixelShader(code[3], size[3], nullptr, &copyPs), "Copy PS rejected");
    CHECK_HR(device->CreateVertexShader(code[4], size[4], nullptr, &flatVs), "Water VS rejected");
    CHECK_HR(device->CreatePixelShader(code[5], size[5], nullptr, &fullPs), "Distance PS rejected");
    CHECK_HR(device->CreatePixelShader(code[6], size[6], nullptr, &halfPs), "Half distance PS rejected");
    D3D11_INPUT_ELEMENT_DESC elements[5] = {{"POSITION", 0, DXGI_FORMAT_R32G32B32_FLOAT, 0, 0, D3D11_INPUT_PER_VERTEX_DATA, 0}};
    for (UINT i = 1; i < 5; ++i) {
        elements[i] = {"TEXCOORD", i, DXGI_FORMAT_R32G32B32A32_FLOAT, 1, (i - 1) * 16, D3D11_INPUT_PER_INSTANCE_DATA, 1};
    }
    ID3D11InputLayout* layout = nullptr;
    CHECK_HR(device->CreateInputLayout(elements, 5, code[0], size[0], &layout), "Input layout failed");
    const float corners[12] = {-0.5f, 0, -0.5f, 0.5f, 0, -0.5f, 0.5f, 0, 0.5f, -0.5f, 0, 0.5f};
    const uint16_t order[6] = {0, 1, 2, 0, 2, 3};
    auto buffer = [&](UINT bytes, UINT bind, const void* data) {
        const D3D11_BUFFER_DESC desc{bytes, D3D11_USAGE_DEFAULT, bind, 0, 0, 0};
        const D3D11_SUBRESOURCE_DATA init{data, 0, 0};
        ID3D11Buffer* out = nullptr;
        device->CreateBuffer(&desc, data ? &init : nullptr, &out);
        return out;
    };
    ID3D11Buffer* vertices[2] = {buffer(sizeof(corners), D3D11_BIND_VERTEX_BUFFER, corners),
                                 buffer((kPieces * 3 + kWalls) * 64, D3D11_BIND_VERTEX_BUFFER, nullptr)};
    ID3D11Buffer* indices = buffer(sizeof(order), D3D11_BIND_INDEX_BUFFER, order);
    ID3D11Buffer* cb = buffer(70 * 16, D3D11_BIND_CONSTANT_BUFFER, nullptr);
    CHECK(vertices[0] && vertices[1] && indices && cb, "Buffers failed");
    D3D11_TEXTURE2D_DESC desc{kW, kH, 1, 1, DXGI_FORMAT_R11G11B10_FLOAT, {1, 0}, D3D11_USAGE_DEFAULT,
                              D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE, 0, 0};
    ID3D11Texture2D *scene = nullptr, *copy = nullptr, *depth = nullptr;
    ID3D11RenderTargetView *sceneRtv = nullptr, *copyRtv = nullptr;
    ID3D11ShaderResourceView* sceneSrv = nullptr;
    ID3D11DepthStencilView* dsv = nullptr;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &scene), "Scene failed");
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &copy), "Copy failed");
    CHECK_HR(device->CreateRenderTargetView(scene, nullptr, &sceneRtv), "RTV failed");
    CHECK_HR(device->CreateRenderTargetView(copy, nullptr, &copyRtv), "RTV failed");
    CHECK_HR(device->CreateShaderResourceView(scene, nullptr, &sceneSrv), "SRV failed");
    desc.Format = DXGI_FORMAT_R24G8_TYPELESS;
    desc.BindFlags = D3D11_BIND_DEPTH_STENCIL | D3D11_BIND_SHADER_RESOURCE;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &depth), "Depth failed");
    const D3D11_DEPTH_STENCIL_VIEW_DESC depthView{DXGI_FORMAT_D24_UNORM_S8_UINT, D3D11_DSV_DIMENSION_TEXTURE2D, 0, {}};
    CHECK_HR(device->CreateDepthStencilView(depth, &depthView, &dsv), "DSV failed");
    // The distances: full and half size, and a depth buffer in half size.
    D3D11_SHADER_RESOURCE_VIEW_DESC readDepth{DXGI_FORMAT_R24_UNORM_X8_TYPELESS, D3D11_SRV_DIMENSION_TEXTURE2D, {}};
    readDepth.Texture2D.MipLevels = 1;
    ID3D11ShaderResourceView *depthSrv = nullptr, *distanceSrv = nullptr;
    CHECK_HR(device->CreateShaderResourceView(depth, &readDepth, &depthSrv), "Depth SRV failed");
    ID3D11Texture2D *distance = nullptr, *halfDepth = nullptr, *read[2] = {};
    ID3D11RenderTargetView* distanceRtv[2] = {};
    ID3D11DepthStencilView* halfDsv = nullptr;
    D3D11_TEXTURE2D_DESC d{kW, kH, 2, 1, DXGI_FORMAT_R32_FLOAT, {1, 0}, D3D11_USAGE_DEFAULT,
                           D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE, 0, 0};
    CHECK_HR(device->CreateTexture2D(&d, nullptr, &distance), "Distances failed");
    for (UINT m = 0; m < 2; ++m) {
        D3D11_RENDER_TARGET_VIEW_DESC view{DXGI_FORMAT_R32_FLOAT, D3D11_RTV_DIMENSION_TEXTURE2D, {}};
        view.Texture2D.MipSlice = m;
        CHECK_HR(device->CreateRenderTargetView(distance, &view, &distanceRtv[m]), "Distance RTV failed");
    }
    D3D11_SHADER_RESOURCE_VIEW_DESC readFull{DXGI_FORMAT_R32_FLOAT, D3D11_SRV_DIMENSION_TEXTURE2D, {}};
    readFull.Texture2D.MipLevels = 1;
    CHECK_HR(device->CreateShaderResourceView(distance, &readFull, &distanceSrv), "Distance SRV failed");
    d.Usage = D3D11_USAGE_STAGING;
    d.BindFlags = 0;
    d.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    CHECK_HR(device->CreateTexture2D(&d, nullptr, &read[0]), "Staging failed");
    d = {kW / 2, kH / 2, 1, 1, DXGI_FORMAT_R24G8_TYPELESS, {1, 0}, D3D11_USAGE_DEFAULT, D3D11_BIND_DEPTH_STENCIL, 0, 0};
    CHECK_HR(device->CreateTexture2D(&d, nullptr, &halfDepth), "Half depth failed");
    CHECK_HR(device->CreateDepthStencilView(halfDepth, &depthView, &halfDsv), "Half DSV failed");
    d.Usage = D3D11_USAGE_STAGING;
    d.BindFlags = 0;
    d.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    CHECK_HR(device->CreateTexture2D(&d, nullptr, &read[1]), "Staging failed");
    D3D11_DEPTH_STENCIL_DESC ds{};
    ds.DepthEnable = TRUE;
    ds.DepthFunc = D3D11_COMPARISON_GREATER_EQUAL;
    ID3D11DepthStencilState *test = nullptr, *write = nullptr;
    CHECK_HR(device->CreateDepthStencilState(&ds, &test), "Depth state failed");
    ds.DepthWriteMask = D3D11_DEPTH_WRITE_MASK_ALL;
    CHECK_HR(device->CreateDepthStencilState(&ds, &write), "Depth state failed");
    // Water: low stencil bits 1, as the game does. The half size: every pixel's depth, stencil 255.
    ID3D11DepthStencilState *water = nullptr, *half = nullptr, *mark = nullptr;
    ds.StencilEnable = TRUE;
    ds.StencilReadMask = ds.StencilWriteMask = 0x0f;
    ds.FrontFace = ds.BackFace = {D3D11_STENCIL_OP_KEEP, D3D11_STENCIL_OP_KEEP, D3D11_STENCIL_OP_REPLACE, D3D11_COMPARISON_ALWAYS};
    CHECK_HR(device->CreateDepthStencilState(&ds, &water), "Depth state failed");
    ds.DepthFunc = D3D11_COMPARISON_ALWAYS;
    ds.StencilWriteMask = 0xff;
    CHECK_HR(device->CreateDepthStencilState(&ds, &half), "Depth state failed");
    ds.DepthEnable = FALSE;
    CHECK_HR(device->CreateDepthStencilState(&ds, &mark), "Depth state failed");
    D3D11_RASTERIZER_DESC rs{};
    rs.FillMode = D3D11_FILL_SOLID;
    rs.CullMode = D3D11_CULL_NONE;
    rs.DepthClipEnable = TRUE;
    ID3D11RasterizerState* both = nullptr;
    CHECK_HR(device->CreateRasterizerState(&rs, &both), "Rasterizer state failed");
    const D3D11_QUERY_DESC count{D3D11_QUERY_OCCLUSION, 0};
    ID3D11Query* counts[2] = {};  // the water, the copy
    for (auto& q : counts) CHECK_HR(device->CreateQuery(&count, &q), "Query failed");

    uint32_t state = 4711;
    auto random = [&](float low, float high) {
        state ^= state << 13;
        state ^= state >> 17;
        state ^= state << 5;
        return low + (high - low) * static_cast<float>(state % 65536) / 65535.0f;
    };
    UINT seen = 0, skipped = 0, wrong = 0;
    std::vector<uint64_t> hashes;
    const D3D11_VIEWPORT full{0, 0, kW, kH, 0, 1}, small{0, 0, kW / 2, kH / 2, 0, 1};
    auto screenPass = [&](ID3D11PixelShader* ps, ID3D11ShaderResourceView* in, ID3D11RenderTargetView* out, ID3D11DepthStencilView* view,
                          ID3D11DepthStencilState* state, UINT ref) {
        ID3D11ShaderResourceView* const none = nullptr;
        ctx->PSSetShaderResources(0, 1, &none);
        ctx->OMSetRenderTargets(1, &out, view);
        ctx->OMSetDepthStencilState(state, ref);
        ctx->PSSetShaderResources(0, 1, &in);
        ctx->IASetInputLayout(nullptr);
        ctx->VSSetShader(copyVs, nullptr, 0);
        ctx->PSSetShader(ps, nullptr, 0);
        ctx->Draw(3, 0);
    };
    auto distances = [&] {
        const float grey[4] = {0.5f, 0.5f, 0.5f, 0.5f};
        ID3D11DepthStencilState* const off = mark;  // no depth buffer is bound
        ctx->RSSetViewports(1, &full);
        screenPass(fullPs, depthSrv, distanceRtv[0], nullptr, off, 0);
        ctx->ClearRenderTargetView(distanceRtv[1], grey);
        ctx->ClearDepthStencilView(halfDsv, D3D11_CLEAR_DEPTH | D3D11_CLEAR_STENCIL, 0, 0);
        ctx->RSSetViewports(1, &small);
        screenPass(halfPs, distanceSrv, distanceRtv[1], halfDsv, half, 255);
        ctx->RSSetViewports(1, &full);
    };
    for (UINT s = 0; s < kScenes; ++s) {
        float place[kPieces * 3 + kWalls][16] = {};
        const float scale = std::pow(10.0f, random(0.7f, 2.7f));
        for (UINT i = 0; i < kPieces; ++i) {
            float* m = place[i];
            const float turn = random(0, 6.28f), x = scale * random(0.2f, 1), z = scale * random(0.2f, 1);
            m[0] = std::cos(turn) * x, m[2] = std::sin(turn) * x;
            m[5] = 1;
            m[8] = -std::sin(turn) * z, m[10] = std::cos(turn) * z;
            m[12] = random(-scale, scale), m[13] = random(-3, 3), m[14] = random(-scale, scale);
            m[15] = 1;
            std::memcpy(place[kPieces + i], m, 64);
            place[kPieces + i][13] += random(-2, 2) - 2;  // the surface itself: a wave, without the 2 m of the shader
        }
        for (UINT i = kPieces * 3; i < kPieces * 3 + kWalls; ++i) {
            for (UINT k = 0; k < 12; ++k) place[i][k] = k % 4 == 3 ? 0 : random(-2, 2) * scale;
            for (UINT k = 12; k < 15; ++k) place[i][k] = random(-1, 1) * (k == 13 ? 10 : scale);
        }
        const bool shore = s % 2;  // the camera beside the first piece, shallow ground below the water
        if (shore) {
            float* const ground = place[kPieces * 3];
            const float level = place[0][13];
            for (UINT i = 1; i < kPieces; ++i) place[i][13] = level;
            for (UINT i = 0; i < kPieces; ++i) place[kPieces + i][13] = level + random(-1, 1) - 2;
            std::memset(ground, 0, 60);
            ground[0] = ground[10] = scale * 20;
            ground[13] = level - random(1, 2) - 2;
        }
        for (UINT i = 0; i < kPieces; ++i) {
            std::memcpy(place[kPieces * 2 + i], place[kPieces + i], 64);
            place[kPieces * 2 + i][13] += 2;
        }
        const float yaw = random(0, 6.28f), pitch = random(-1, 1) * random(0, 1.5f);
        const float f[3] = {std::cos(pitch) * std::sin(yaw), std::sin(pitch), std::cos(pitch) * std::cos(yaw)};
        const float r[3] = {std::cos(yaw), 0, -std::sin(yaw)};
        const float u[3] = {f[1] * r[2] - f[2] * r[1], f[2] * r[0] - f[0] * r[2], f[0] * r[1] - f[1] * r[0]};
        float eye[3] = {random(-1.5f, 1.5f) * scale, random(-1, 1) * random(1, 40), random(-1.5f, 1.5f) * scale};
        if (shore) {
            const float* const m = place[0];
            const float along = random(-0.5f, 0.5f), out = random(0, 20) / std::sqrt(m[8] * m[8] + m[10] * m[10]) + 0.5f;
            eye[0] = m[12] + m[0] * along + m[8] * out;
            eye[1] = m[13] + random(-1, 6);
            eye[2] = m[14] + m[2] * along + m[10] * out;
        }
        const float zoom = std::pow(10.0f, random(0, 1)), nearest = 0.5f, farthest = 5000.0f;
        const float b = nearest * farthest / (farthest - nearest), a = -b / farthest;
        float constants[70][4] = {};
        constants[16][0] = constants[16][1] = constants[16][2] = constants[16][3] = 1;
        for (UINT k = 0; k < 3; ++k) {
            const float row[4] = {r[k] * zoom, u[k] * zoom * kW / kH, f[k] * a, f[k]};
            for (UINT c = 0; c < 4; ++c) constants[12 + k][c] = row[c], constants[15][c] -= row[c] * eye[k];
        }
        constants[15][2] += b;
        std::memcpy(constants[24], constants[12], 64);  // the flat water's view
        constants[1][0] = constants[1][1] = constants[2][0] = constants[2][1] = 1;
        constants[3][2] = 1.0f / kW, constants[3][3] = 1.0f / kH;
        constants[69][0] = farthest, constants[69][2] = nearest;
        ctx->UpdateSubresource(vertices[1], 0, nullptr, place, 0, 0);
        ctx->UpdateSubresource(cb, 0, nullptr, constants, 0, 0);

        const float grey[4] = {0.5f, 0.5f, 0.5f, 1};
        ctx->ClearRenderTargetView(sceneRtv, grey);
        ctx->ClearDepthStencilView(dsv, D3D11_CLEAR_DEPTH | D3D11_CLEAR_STENCIL, a + b / std::pow(10.0f, random(0.5f, 3.6f)), 0);
        const UINT strides[2] = {12, 64}, offsets[2] = {};
        ctx->RSSetViewports(1, &full);
        ctx->RSSetState(both);
        ctx->IASetInputLayout(layout);
        ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        ctx->IASetVertexBuffers(0, 2, vertices, strides, offsets);
        ctx->IASetIndexBuffer(indices, DXGI_FORMAT_R16_UINT, 0);
        ctx->VSSetConstantBuffers(0, 1, &cb);
        ID3D11Buffer* const views[3] = {cb, cb, cb};
        ctx->PSSetConstantBuffers(0, 3, views);
        ctx->VSSetShader(stencilVs, nullptr, 0);
        ctx->OMSetRenderTargets(1, &sceneRtv, dsv);
        ctx->OMSetDepthStencilState(write, 0);
        ctx->PSSetShader(nullptr, nullptr, 0);
        ctx->DrawIndexedInstanced(6, kWalls, 0, 0, kPieces * 3);
        const bool compare = s % kDistances == 0;
        const UINT meddling = compare && random(0, 1) < 0.4f ? static_cast<UINT>(random(1, 6.99f)) : 0;
        const bool early = random(0, 1) < 0.5f;
        // Something else that writes the depth or the distances: the second time must be complete.
        auto meddle = [&] {
            if (meddling == 1) ctx->ClearDepthStencilView(dsv, D3D11_CLEAR_DEPTH, 0.01f, 0);
            if (meddling == 2) ctx->ClearRenderTargetView(distanceRtv[0], grey);
            if (meddling == 3) screenPass(copyPs, sceneSrv, distanceRtv[0], nullptr, mark, 0);
            if (meddling == 4) screenPass(nullptr, nullptr, sceneRtv, dsv, mark, 0);  // the water's marks are gone
            if (meddling == 5) screenPass(nullptr, nullptr, nullptr, halfDsv, half, 7);
            if (meddling == 6) screenPass(nullptr, nullptr, sceneRtv, dsv, half, 1);
        };
        auto pieces = [&](ID3D11VertexShader* vs, ID3D11DepthStencilState* state, UINT ref) {
            ctx->IASetInputLayout(layout);
            ctx->VSSetShader(vs, nullptr, 0);
            ctx->PSSetShader(nullptr, nullptr, 0);
            ctx->OMSetRenderTargets(1, &sceneRtv, dsv);
            ctx->OMSetDepthStencilState(state, ref);
        };
        if (compare) {
            distances();
            if (early) meddle();
            pieces(stencilVs, test, 0);
        }
        ctx->OMSetDepthStencilState(test, 0);
        ctx->Begin(counts[0]);
        ctx->DrawIndexedInstanced(6, kPieces, 0, 0, kPieces);
        ctx->End(counts[0]);
        ctx->PSSetShader(stencilPs, nullptr, 0);
        ctx->DrawIndexedInstanced(6, kPieces, 0, 0, 0);

        ctx->OMSetDepthStencilState(nullptr, 0);
        ctx->OMSetRenderTargets(1, &copyRtv, nullptr);
        ctx->IASetInputLayout(nullptr);
        ctx->VSSetShader(copyVs, nullptr, 0);
        ctx->PSSetShader(copyPs, nullptr, 0);
        ctx->PSSetShaderResources(0, 1, &sceneSrv);
        ctx->Begin(counts[1]);
        ctx->Draw(3, 0);
        ctx->End(counts[1]);
        if (compare) {
            pieces(flatVs, water, 1);
            ctx->DrawIndexedInstanced(6, kPieces, 0, 0, kPieces * 2);
            if (!early) meddle();
            distances();
            ctx->CopyResource(read[0], distance);
            ctx->CopyResource(read[1], halfDepth);
            uint64_t hash = 0xcbf29ce484222325ull;
            for (UINT m = 0; m < 3; ++m) {
                ID3D11Texture2D* const from = read[m / 2];
                D3D11_MAPPED_SUBRESOURCE map;
                CHECK_HR(ctx->Map(from, m % 2, D3D11_MAP_READ, 0, &map), "Map failed");
                const UINT w = m ? kW / 2 : kW, h = m ? kH / 2 : kH;
                for (UINT y = 0; y < h; ++y) {
                    const auto* row = reinterpret_cast<const uint32_t*>(static_cast<const uint8_t*>(map.pData) + y * map.RowPitch);
                    for (UINT x = 0; x < w; ++x) hash = (hash ^ row[x]) * 0x100000001b3ull;
                }
                ctx->Unmap(from, m % 2);
            }
            hashes.push_back(hash);
        }
        ctx->ClearState();  // ends the frame for the proxy
        UINT64 samples[2] = {};
        for (int i = 0; i < 2; ++i) {
            while (ctx->GetData(counts[i], &samples[i], sizeof(samples[i]), 0) == S_FALSE) Sleep(0);
        }
        seen += samples[0] != 0;
        skipped += samples[1] == 0;
        wrong += samples[0] && !samples[1];
    }
    std::printf("Hidden water: %u scenes, water visible in %u, copy skipped in %u, wrongly in %u\n", kScenes, seen, skipped, wrong);
    wchar_t path[MAX_PATH];
    std::swprintf(path, MAX_PATH, L"%ls\\distances.bin", folder);
    FILE* const file = _wfopen(path, L"wb");
    CHECK(file, "Cannot write the distances");
    std::fwrite(hashes.data(), sizeof(uint64_t), hashes.size(), file);
    std::fclose(file);
    if (!expectSkips) return 0;
    CHECK(seen > kScenes / 10 && skipped > kScenes / 10, "The water test must hold visible and hidden water");
    CHECK(wrong == 0, "The copy was skipped with water on screen");
    SafeRelease(ctx);
    SafeRelease(device);
    return 0;
}

// The lighting pass with the sky's light in layers (sky_light.cpp): random surfaces, light and settings. The pictures go to
// a file, to compare them with those of the game's own shader.
int CheckSkyLight(PFN_D3D11CreateDevice pCreateDevice, const wchar_t* folder) {
    constexpr UINT kSize = 256, kVolume = 40, kSlices = 8, kDraws = 48, kTextures = 14;
    ID3D11Device* device = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    const D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
    CHECK_HR(pCreateDevice(TestAdapter(), kDriver, nullptr, 0, &level, 1, D3D11_SDK_VERSION, &device, nullptr, &ctx),
             "D3D11CreateDevice failed");
    uint8_t* code[2] = {};
    size_t size[2] = {};
    const wchar_t* names[2] = {L"vs", L"ps"};
    for (int i = 0; i < 2; ++i) {
        wchar_t path[MAX_PATH];
        std::swprintf(path, MAX_PATH, L"%ls\\%ls.dxbc", folder, names[i]);
        CHECK(ReadFileBytes(path, &code[i], &size[i]), "Failed to read a lighting shader");
    }
    ID3D11VertexShader* vs = nullptr;
    ID3D11PixelShader* ps = nullptr;
    CHECK_HR(device->CreateVertexShader(code[0], size[0], nullptr, &vs), "VS rejected");
    CHECK_HR(device->CreatePixelShader(code[1], size[1], nullptr, &ps), "PS rejected");
    uint64_t state = 29;
    auto rng = [&] {
        state = state * 6364136223846793005ull + 1442695040888963407ull;
        return static_cast<uint32_t>(state >> 32);
    };
    auto random = [&](float low, float high) { return low + (high - low) * (rng() / 4294967296.0f); };
    // The surfaces: 8 bits per channel as in the game; slot 13 holds the distance, slot 7 is a cube, slot 6 the volume.
    ID3D11ShaderResourceView* views[kTextures] = {};
    std::vector<uint32_t> texels(kSize * kSize);
    std::vector<float> distances(kSize * kSize);
    for (UINT i = 0; i < kTextures; ++i) {
        if (i == 6) continue;
        for (uint32_t& t : texels) t = rng();
        for (float& d : distances) d = random(0.001f, 0.2f);
        D3D11_TEXTURE2D_DESC d{kSize, kSize, 1, i == 7 ? 6u : 1u, i == 13 ? DXGI_FORMAT_R32_FLOAT : DXGI_FORMAT_R8G8B8A8_UNORM, {1, 0},
                               D3D11_USAGE_IMMUTABLE, D3D11_BIND_SHADER_RESOURCE, 0, i == 7 ? UINT(D3D11_RESOURCE_MISC_TEXTURECUBE) : 0u};
        D3D11_SUBRESOURCE_DATA data[6];
        for (D3D11_SUBRESOURCE_DATA& s : data) s = {i == 13 ? static_cast<const void*>(distances.data()) : texels.data(), kSize * 4, 0};
        ID3D11Texture2D* texture = nullptr;
        CHECK_HR(device->CreateTexture2D(&d, data, &texture), "Texture failed");
        CHECK_HR(device->CreateShaderResourceView(texture, nullptr, &views[i]), "SRV failed");
        SafeRelease(texture);
    }
    // Half floats between about -4 and 4.
    std::vector<uint16_t> light(kVolume * kVolume * kSlices * 4);
    auto shine = [&] {
        for (uint16_t& v : light) v = static_cast<uint16_t>((rng() & 0x8000) | (0x3000 + rng() % 0x1400));
    };
    const D3D11_TEXTURE3D_DESC volumeDesc{kVolume, kVolume, kSlices, 1, DXGI_FORMAT_R16G16B16A16_FLOAT, D3D11_USAGE_DEFAULT, D3D11_BIND_SHADER_RESOURCE, 0, 0};
    ID3D11Texture3D* volume = nullptr;
    auto newVolume = [&]() -> HRESULT {
        SafeRelease(volume);
        SafeRelease(views[6]);
        volume = nullptr;
        shine();
        const D3D11_SUBRESOURCE_DATA data{light.data(), kVolume * 8, kVolume * kVolume * 8};
        const HRESULT hr = device->CreateTexture3D(&volumeDesc, &data, &volume);
        return FAILED(hr) ? hr : device->CreateShaderResourceView(volume, nullptr, &views[6]);
    };
    CHECK_HR(newVolume(), "Volume failed");
    ID3D11SamplerState* samplers[2] = {};
    for (int i = 0; i < 2; ++i) {
        D3D11_SAMPLER_DESC s{};
        s.Filter = i ? D3D11_FILTER_MIN_MAG_MIP_LINEAR : D3D11_FILTER_MIN_MAG_MIP_POINT;
        s.AddressU = s.AddressV = s.AddressW = D3D11_TEXTURE_ADDRESS_CLAMP;
        s.MaxLOD = D3D11_FLOAT32_MAX;
        CHECK_HR(device->CreateSamplerState(&s, &samplers[i]), "Sampler failed");
    }
    ID3D11Buffer* cbs[3] = {};
    const D3D11_BUFFER_DESC cbDesc{70 * 16, D3D11_USAGE_DEFAULT, D3D11_BIND_CONSTANT_BUFFER, 0, 0, 0};
    for (ID3D11Buffer*& cb : cbs) CHECK_HR(device->CreateBuffer(&cbDesc, nullptr, &cb), "Constants failed");
    D3D11_TEXTURE2D_DESC d{kSize, kSize, 1, 1, DXGI_FORMAT_R32G32B32A32_FLOAT, {1, 0}, D3D11_USAGE_DEFAULT, D3D11_BIND_RENDER_TARGET, 0, 0};
    ID3D11Texture2D *target = nullptr, *read = nullptr;
    ID3D11RenderTargetView* rtv = nullptr;
    CHECK_HR(device->CreateTexture2D(&d, nullptr, &target), "Target failed");
    CHECK_HR(device->CreateRenderTargetView(target, nullptr, &rtv), "RTV failed");
    d.Usage = D3D11_USAGE_STAGING;
    d.BindFlags = 0;
    d.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    CHECK_HR(device->CreateTexture2D(&d, nullptr, &read), "Staging failed");

    wchar_t path[MAX_PATH];
    std::swprintf(path, MAX_PATH, L"%ls\\result.bin", folder);
    FILE* const file = _wfopen(path, L"wb");
    CHECK(file, "Cannot write the pictures");
    for (UINT n = 0; n < kDraws; ++n) {
        float c[3][70][4];
        for (auto& buffer : c) {
            for (auto& row : buffer) {
                for (float& v : row) v = random(0.05f, 1.0f);
            }
        }
        for (float& v : c[0][14]) v = rng() % 3 ? 1.0f : 0.0f;               // the settings
        if (n % 5 == 4) c[1][28][0] = -c[1][28][0];                           // glitter everywhere
        const uint32_t integers[4] = {rng() % 3, rng() % 3, rng() % 2, 0};
        std::memcpy(c[1][0], integers, sizeof(integers));
        c[1][8][0] = c[1][8][1] = 1, c[1][8][2] = c[1][8][3] = 1.0f / kSize;  // no dynamic resolution
        for (int i = 0; i < 4; ++i) c[1][44][i] = random(-0.2f, 1.2f);        // the place in the volume, partly outside
        for (int i = 45; i < 53; ++i) {
            for (float& v : c[1][i]) v = random(-0.5f, 1.0f);
        }
        for (int i = 0; i < 3; ++i) ctx->UpdateSubresource(cbs[i], 0, nullptr, c[i], 0, 0);
        if (n % 8 == 3) {  // new light in the same volume, whole or in part
            shine();
            const D3D11_BOX part{5, 7, 2, 31, 22, 6};
            ctx->UpdateSubresource(volume, 0, n % 16 == 3 ? &part : nullptr, light.data(), kVolume * 8, kVolume * kVolume * 8);
        }
        if (n % 8 == 6) CHECK_HR(newVolume(), "Volume failed");
        const D3D11_VIEWPORT vp{0, 0, kSize, kSize, 0, 1};
        const float black[4] = {};
        ctx->ClearRenderTargetView(rtv, black);
        ctx->RSSetViewports(1, &vp);
        ctx->OMSetRenderTargets(1, &rtv, nullptr);
        ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        ctx->VSSetShader(vs, nullptr, 0);
        ctx->PSSetShader(ps, nullptr, 0);
        ctx->PSSetConstantBuffers(0, 3, cbs);
        ctx->PSSetShaderResources(0, kTextures, views);
        if (n % 6) ctx->PSSetShaderResources(4, 1, &views[3]);  // one mask for both, as in the game; else ours must stay out
        ID3D11SamplerState* const point = samplers[0];
        ID3D11SamplerState* const linear = samplers[1];
        ID3D11SamplerState* const slots[10] = {point, point, point, linear, linear, linear, linear, linear, linear, point};
        ctx->PSSetSamplers(0, 10, slots);
        ctx->Draw(3, 0);
        ID3D11ShaderResourceView* bound = nullptr;
        ID3D11PixelShader* boundPs = nullptr;
        ctx->PSGetShaderResources(6, 1, &bound);
        ctx->PSGetShader(&boundPs, nullptr, nullptr);
        CHECK(bound == views[6] && boundPs == ps, "The game's state was not put back");
        SafeRelease(bound);
        SafeRelease(boundPs);
        ctx->ClearState();
        ctx->CopyResource(read, target);
        D3D11_MAPPED_SUBRESOURCE map;
        CHECK_HR(ctx->Map(read, 0, D3D11_MAP_READ, 0, &map), "Map failed");
        for (UINT y = 0; y < kSize; ++y) std::fwrite(static_cast<const uint8_t*>(map.pData) + y * map.RowPitch, 16, kSize, file);
        ctx->Unmap(read, 0);
    }
    std::fclose(file);
    SafeRelease(ctx);
    SafeRelease(device);
    return 0;
}

// Scenery shadows (scenery_shadow.cpp): random surfaces over a random atlas whose tiles are redrawn, cleared and copied
// between frames. Every frame must be what one of two other builds draws that the proxy does not know: the
// filter alone, or the shortcut's own with a map that says light may be anywhere.
int CheckSceneryShadow(PFN_D3D11CreateDevice pCreateDevice, const wchar_t* folder) {
    constexpr UINT kW = 256, kH = 144, kVariants = 10, kFrames = 240, kIndex = 64, kLevels = 4, kBuilds = 4;
    const D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
    ID3D11Device* device = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    CHECK_HR(pCreateDevice(TestAdapter(), kDriver, nullptr, 0, &level, 1, D3D11_SDK_VERSION, &device, nullptr, &ctx),
             "D3D11CreateDevice failed");
    uint32_t state = 7;
    auto random = [&](uint32_t n) {
        state ^= state << 13;
        state ^= state >> 17;
        state ^= state << 5;
        return state % n;
    };
    auto chance = [&](float from, float to) { return from + (to - from) * static_cast<float>(random(4096)) / 4095.0f; };
    auto load = [&](const wchar_t* name, uint8_t** code, size_t* size) {
        wchar_t path[MAX_PATH];
        std::swprintf(path, MAX_PATH, L"%ls\\%ls.dxbc", folder, name);
        return ReadFileBytes(path, code, size);
    };
    uint8_t* code = nullptr;
    size_t size = 0;
    ID3D11VertexShader *vs = nullptr, *tileVs = nullptr;
    ID3D11PixelShader *tilePs = nullptr, *filter[kVariants][2 + 2 * 2] = {};  // the core mod's, the same unknown to the proxy; plain and light anywhere, twice
    CHECK(load(L"vs", &code, &size), "Failed to read a shader");
    CHECK_HR(device->CreateVertexShader(code, size, nullptr, &vs), "VS rejected");
    CHECK(load(L"tile_vs", &code, &size), "Failed to read a shader");
    CHECK_HR(device->CreateVertexShader(code, size, nullptr, &tileVs), "VS rejected");
    CHECK(load(L"tile", &code, &size), "Failed to read a shader");
    CHECK_HR(device->CreatePixelShader(code, size, nullptr, &tilePs), "PS rejected");
    for (UINT v = 0; v < kVariants; ++v) {
        const wchar_t* const names[6] = {L"filter%u", L"alone%u", L"plain%u_1", L"anywhere%u_1", L"plain%u_2", L"anywhere%u_2"};
        for (UINT i = 0; i < 6; ++i) {
            wchar_t name[32];
            std::swprintf(name, 32, names[i], v);
            CHECK(load(name, &code, &size), "Failed to read a shader");
            CHECK_HR(device->CreatePixelShader(code, size, nullptr, &filter[v][i]), "PS rejected");
        }
    }
    D3D11_TEXTURE2D_DESC desc{kW, kH, 1, 1, DXGI_FORMAT_B8G8R8A8_UNORM, {1, 0}, D3D11_USAGE_DEFAULT,
                              D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE, 0, 0};
    ID3D11Texture2D *target[kBuilds] = {}, *read[kBuilds] = {}, *gbuffer = nullptr, *depth = nullptr, *index = nullptr, *noise = nullptr, *heights[2] = {};
    ID3D11RenderTargetView* rtv[kBuilds] = {};
    for (UINT i = 0; i < kBuilds; ++i) {
        CHECK_HR(device->CreateTexture2D(&desc, nullptr, &target[i]), "Texture failed");
        CHECK_HR(device->CreateRenderTargetView(target[i], nullptr, &rtv[i]), "RTV failed");
    }
    desc.BindFlags = 0;
    desc.Usage = D3D11_USAGE_STAGING;
    desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    for (auto& t : read) CHECK_HR(device->CreateTexture2D(&desc, nullptr, &t), "Staging texture failed");
    desc = {kW, kH, 1, 1, DXGI_FORMAT_B8G8R8A8_UNORM, {1, 0}, D3D11_USAGE_DEFAULT, D3D11_BIND_SHADER_RESOURCE, 0, 0};
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &gbuffer), "Texture failed");
    desc.Format = DXGI_FORMAT_R32_FLOAT;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &depth), "Texture failed");
    // The ground's height map: 16 tiles in any order, 16 texels wide. And clouds.
    static float heightData[2][64 * 64];
    static uint32_t cloudData[64 * 64];
    for (UINT i = 0; i < 64 * 64; ++i) {
        heightData[0][i] = static_cast<float>(random(16));
        heightData[1][i] = chance(-43.5f, -39.5f);  // around the surfaces, 40 metres under the camera
        cloudData[i] = random(256) << 24;
    }
    for (UINT i = 0; i < 2; ++i) {
        desc.Width = desc.Height = i ? 64 : 4;
        const D3D11_SUBRESOURCE_DATA init{heightData[i], desc.Width * 4, 0};
        CHECK_HR(device->CreateTexture2D(&desc, &init, &heights[i]), "Texture failed");
    }
    desc.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
    const D3D11_SUBRESOURCE_DATA clouded{cloudData, 64 * 4, 0};
    CHECK_HR(device->CreateTexture2D(&desc, &clouded, &noise), "Texture failed");
    desc.Width = desc.Height = kIndex;
    desc.MipLevels = kLevels;
    desc.Format = DXGI_FORMAT_R32G32B32A32_FLOAT;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &index), "Texture failed");
    ID3D11ShaderResourceView *gbufferSrv = nullptr, *depthSrv = nullptr, *indexSrv = nullptr, *cloudSrv = nullptr, *heightSrv[2] = {};
    CHECK_HR(device->CreateShaderResourceView(gbuffer, nullptr, &gbufferSrv), "SRV failed");
    CHECK_HR(device->CreateShaderResourceView(depth, nullptr, &depthSrv), "SRV failed");
    CHECK_HR(device->CreateShaderResourceView(index, nullptr, &indexSrv), "SRV failed");
    CHECK_HR(device->CreateShaderResourceView(noise, nullptr, &cloudSrv), "SRV failed");
    for (UINT i = 0; i < 2; ++i) CHECK_HR(device->CreateShaderResourceView(heights[i], nullptr, &heightSrv[i]), "SRV failed");
    D3D11_SAMPLER_DESC sampling{};
    sampling.Filter = D3D11_FILTER_MIN_MAG_MIP_POINT;
    sampling.AddressU = sampling.AddressV = sampling.AddressW = D3D11_TEXTURE_ADDRESS_CLAMP;
    sampling.MaxLOD = D3D11_FLOAT32_MAX;
    ID3D11SamplerState *sampler = nullptr, *cloudSampler = nullptr;
    CHECK_HR(device->CreateSamplerState(&sampling, &sampler), "Sampler failed");
    sampling.Filter = D3D11_FILTER_MIN_MAG_MIP_LINEAR;
    sampling.AddressU = sampling.AddressV = sampling.AddressW = D3D11_TEXTURE_ADDRESS_WRAP;
    CHECK_HR(device->CreateSamplerState(&sampling, &cloudSampler), "Cloud sampler failed");
    ID3D11SamplerState* const samplers[8] = {sampler, sampler, sampler, sampler, sampler, sampler, sampler, sampler};
    D3D11_DEPTH_STENCIL_DESC writes{};
    writes.DepthEnable = TRUE;
    writes.DepthWriteMask = D3D11_DEPTH_WRITE_MASK_ALL;
    writes.DepthFunc = D3D11_COMPARISON_ALWAYS;
    ID3D11DepthStencilState* always = nullptr;
    CHECK_HR(device->CreateDepthStencilState(&writes, &always), "Depth state failed");
    float globals[228 * 4] = {}, perFrame[71 * 4] = {}, perView[74 * 4] = {}, span[4] = {}, tile[8] = {};
    auto buffer = [&](UINT bytes, ID3D11Buffer** out) {
        const D3D11_BUFFER_DESC bd{bytes, D3D11_USAGE_DEFAULT, D3D11_BIND_CONSTANT_BUFFER, 0, 0, 0};
        return device->CreateBuffer(&bd, nullptr, out);
    };
    ID3D11Buffer *cbs[3] = {}, *own[2] = {};
    CHECK_HR(buffer(sizeof(globals), &cbs[0]), "Constants failed");
    CHECK_HR(buffer(sizeof(perFrame), &cbs[1]), "Constants failed");
    CHECK_HR(buffer(sizeof(perView), &cbs[2]), "Constants failed");
    CHECK_HR(buffer(sizeof(span), &own[0]), "Constants failed");
    CHECK_HR(buffer(sizeof(tile), &own[1]), "Constants failed");
    ctx->VSSetShader(vs, nullptr, 0);
    ctx->VSSetConstantBuffers(0, 1, &own[0]);
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    ctx->PSSetSamplers(0, 8, samplers);

    for (UINT detail = 1; detail <= 2; ++detail) {  // the stock atlas and one with twice the texels
        constexpr UINT kColumns = 8, kRows = 4;
        const UINT tileSize = 256 * detail, width = kColumns * tileSize, height = kRows * tileSize;
        D3D11_TEXTURE2D_DESC big{width, height, 1, 1, DXGI_FORMAT_R16_TYPELESS, {1, 0}, D3D11_USAGE_DEFAULT,
                                 D3D11_BIND_DEPTH_STENCIL | D3D11_BIND_SHADER_RESOURCE, 0, 0};
        ID3D11Texture2D *atlas = nullptr, *spare = nullptr;
        ID3D11DepthStencilView *dsv = nullptr, *spareDsv = nullptr;
        ID3D11ShaderResourceView* atlasSrv = nullptr;
        const D3D11_DEPTH_STENCIL_VIEW_DESC dv{DXGI_FORMAT_D16_UNORM, D3D11_DSV_DIMENSION_TEXTURE2D, 0, {{0}}};
        D3D11_SHADER_RESOURCE_VIEW_DESC sv{};
        sv.Format = DXGI_FORMAT_R16_UNORM;
        sv.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
        sv.Texture2D.MipLevels = 1;
        CHECK_HR(device->CreateTexture2D(&big, nullptr, &atlas), "Atlas failed");
        CHECK_HR(device->CreateTexture2D(&big, nullptr, &spare), "Atlas failed");
        CHECK_HR(device->CreateDepthStencilView(atlas, &dv, &dsv), "DSV failed");
        CHECK_HR(device->CreateDepthStencilView(spare, &dv, &spareDsv), "DSV failed");
        CHECK_HR(device->CreateShaderResourceView(atlas, &sv, &atlasSrv), "SRV failed");
        auto drawTile = [&](ID3D11DepthStencilView* to, UINT n) {
            const UINT kind = random(5);  // most tiles hold one depth, so whole areas are dark or lit
            tile[0] = chance(0.0f, 0.02f);
            tile[1] = chance(0.0f, 0.04f);
            tile[2] = kind < 3 ? 1.0f : kind == 3 ? 0.0f : chance(0.02f, 0.98f);
            const uint32_t seed = random(1u << 30);
            std::memcpy(&tile[3], &seed, 4);
            const float s = static_cast<float>(tileSize), column = static_cast<float>(n % kColumns), row = static_cast<float>(n / kColumns);
            const bool whole = random(2);  // the game's viewport holds the whole atlas; its vertices place the tile
            // Sometimes only a part of the tile, down to a few texels.
            const float share = random(2) ? 1.0f : chance(0.01f, 0.5f), left = chance(0.0f, 1.0f - share), top = chance(0.0f, 1.0f - share);
            const float w = whole ? 2.0f / kColumns : 2.0f, h = whole ? 2.0f / kRows : 2.0f;
            const float place[4] = {(whole ? w * column : 0) - 1 + w * left, 1 - (whole ? h * row : 0) - h * top, w * share, -h * share};
            std::memcpy(&tile[4], place, sizeof(place));
            ctx->UpdateSubresource(own[1], 0, nullptr, tile, 0, 0);
            const D3D11_VIEWPORT vp{whole ? 0 : s * column, whole ? 0 : s * row, whole ? s * kColumns : s, whole ? s * kRows : s, 0, 1};
            if (random(2)) ctx->RSSetViewports(1, &vp);
            ctx->OMSetRenderTargets(0, nullptr, to);
            ctx->RSSetViewports(1, &vp);
            ctx->OMSetDepthStencilState(always, 0);
            ctx->PSSetShader(tilePs, nullptr, 0);
            ctx->PSSetConstantBuffers(1, 1, &own[1]);
            ctx->VSSetShader(tileVs, nullptr, 0);
            ctx->VSSetConstantBuffers(1, 1, &own[1]);
            ctx->Draw(6, 0);
            ctx->VSSetShader(vs, nullptr, 0);
            ID3D11DepthStencilView* bound = nullptr;
            ID3D11PixelShader* boundPs = nullptr;
            D3D11_VIEWPORT boundVp{};
            UINT count = 1;
            ctx->OMGetRenderTargets(0, nullptr, &bound);
            ctx->PSGetShader(&boundPs, nullptr, nullptr);
            ctx->RSGetViewports(&count, &boundVp);
            const bool kept = bound == to && boundPs == tilePs && std::memcmp(&boundVp, &vp, sizeof(vp)) == 0;
            SafeRelease(bound);
            SafeRelease(boundPs);
            return kept;
        };
        ID3D11ShaderResourceView* const none[16] = {};
        for (UINT n = 0; n < kColumns * kRows; ++n) CHECK(drawTile(dsv, n), "The mark did not put the game's state back");
        for (UINT n = 0; n < kColumns * kRows; ++n) drawTile(spareDsv, n);

        // The index: every cell of every level gets a random tile.
        for (UINT mip = 0; mip < kLevels; ++mip) {
            const UINT cells = kIndex >> mip;
            static float data[kIndex * kIndex * 4];
            for (UINT y = 0; y < cells; ++y) {
                for (UINT x = 0; x < cells; ++x) {
                    float* const t = &data[4 * (y * cells + x)];
                    const float scale = 240.0f * static_cast<float>(cells);
                    const UINT n = random(kColumns * kRows);
                    t[0] = (256.0f * static_cast<float>(n % kColumns) + 8.0f - 240.0f * static_cast<float>(x)) / (256.0f * kColumns);
                    t[1] = (256.0f * static_cast<float>(n / kColumns) + 8.0f - 240.0f * static_cast<float>(y)) / (256.0f * kRows);
                    t[2] = chance(-0.003f, 0.003f);
                    t[3] = random(40) == 0 ? 0.0f : random(8) == 0 ? scale + chance(0.0f, 0.5f) : scale;
                }
            }
            ctx->UpdateSubresource(index, mip, nullptr, data, cells * 16, 0);
        }
        UINT64 dark = 0, different = 0, wrong = 0, visible = 0;
        ID3D11Texture2D* anywhere = nullptr;
        ID3D11ShaderResourceView* anywhereSrv = nullptr;
        const std::vector<uint16_t> ones(static_cast<size_t>(width / 4) * (height / 4), 0xffff);
        const D3D11_SUBRESOURCE_DATA light{ones.data(), width / 4 * 2, 0};
        big = {width / 4, height / 4, 1, 1, DXGI_FORMAT_R16_UNORM, {1, 0}, D3D11_USAGE_DEFAULT, D3D11_BIND_SHADER_RESOURCE, 0, 0};
        CHECK_HR(device->CreateTexture2D(&big, &light, &anywhere), "Texture failed");
        CHECK_HR(device->CreateShaderResourceView(anywhere, nullptr, &anywhereSrv), "SRV failed");
        for (UINT frame = 0; frame < kFrames; ++frame) {
            ctx->PSSetShaderResources(0, 16, none);
            const UINT change = random(24);
            if (change == 0) {
                ctx->OMSetRenderTargets(0, nullptr, nullptr);
                ctx->CopyResource(atlas, spare);
            } else if (change == 1) {
                ctx->ClearDepthStencilView(dsv, D3D11_CLEAR_DEPTH, chance(0.0f, 0.03f), 0);
            }
            for (UINT n = random(change < 2 ? 40 : 6); n > 0; --n) {
                CHECK(drawTile(random(8) ? dsv : spareDsv, random(kColumns * kRows)), "The mark did not put the game's state back");
            }

            static float distance[kW * kH];
            static uint32_t surface[kW * kH];
            const float bump = chance(0.0f, 0.3f), fx = chance(0.01f, 0.3f), fy = chance(0.01f, 0.3f);
            for (UINT y = 0; y < kH; ++y) {
                for (UINT x = 0; x < kW; ++x) {
                    const UINT block = (x / 32 * 7 + y / 24 * 13 + frame) % 9;
                    distance[y * kW + x] = 1.0f + 0.05f * static_cast<float>(block % 3) +
                        0.1f * bump * std::sin(fx * static_cast<float>(x)) * std::cos(fy * static_cast<float>(y));
                    surface[y * kW + x] = (block < 5 ? 0u : block == 5 ? 1u : block == 6 ? 4u : block == 7 ? 3u : 7u) << 24 | random(1u << 24);
                }
            }
            ctx->UpdateSubresource(depth, 0, nullptr, distance, kW * 4, 0);
            ctx->UpdateSubresource(gbuffer, 0, nullptr, surface, kW * 4, 0);
            span[0] = chance(4.0f, 130.0f);
            span[1] = span[0] * kH / kW;
            ctx->UpdateSubresource(own[0], 0, nullptr, span, 0, 0);
            globals[226 * 4 + 2] = 1.0f;                          // g_asmCoverageOffset
            globals[227 * 4] = chance(0.0f, 40.0f);               // g_asmDerivedFovBias
            globals[1 * 4] = chance(0.0f, 0.5f);                  // g_cloudsShadowParams, and the matrices of both layers
            globals[1 * 4 + 1] = chance(0.0f, 0.5f);
            for (UINT i = 2 * 4; i < 10 * 4; ++i) globals[i] = chance(-1.0f, 1.0f) / span[0];
            const float ground[12] = {-span[0] / 2, -span[1] / 2, span[0] / 2, span[1] / 2,  // g_atlasDescHM
                                      4 / span[0], 4 / span[1], 0.25f, 0.25f, 1.0f / 64, 1.0f / 64, 16, 1};
            std::memcpy(&perFrame[63 * 4], ground, sizeof(ground));
            perFrame[8 * 4] = perFrame[8 * 4 + 1] = 1.0f;         // g_DRRParams
            perFrame[25 * 4] = 1.0f / (256.0f * kColumns);        // g_asmParams
            perFrame[25 * 4 + 1] = 1.0f / (256.0f * kRows);
            const float sunX = chance(-1.5f, 1.5f), sunY = chance(-1.5f, 1.5f);
            for (UINT at : {44u, 48u}) {  // the distant and the near matrix: metres to index and depth
                float* const m = &perView[at * 4];
                m[0] = 1.0f / 160.0f;
                m[4] = sunX / 160.0f;
                m[5] = sunY / 160.0f;
                m[6] = -1.0f / 6000.0f;
                m[9] = 1.0f / 160.0f;
                m[12] = 0.5f + 40.0f * m[4] + (at == 44 ? 5.0f / kIndex : 0.0f);  // another tile than the near one
                m[13] = 0.5f + 40.0f * m[5];
                m[14] = frame / 80 == 1 ? -1.0f : 0.01f;  // for a while the sun is everywhere
            }
            perView[70 * 4] = 1.0f;     // g_farPlane
            perView[6 * 4 + 1] = 1.0f;  // the camera looks down
            ctx->UpdateSubresource(cbs[0], 0, nullptr, globals, 0, 0);
            ctx->UpdateSubresource(cbs[1], 0, nullptr, perFrame, 0, 0);
            ctx->UpdateSubresource(cbs[2], 0, nullptr, perView, 0, 0);

            const UINT v = frame % kVariants, clouds = v < 6 ? v / 2 : 1 + (v - 6) / 2;
            const bool asm11 = v >= 6;
            ID3D11ShaderResourceView* const views[9] = {
                heightSrv[0], heightSrv[1], indexSrv, indexSrv, clouds ? cloudSrv : gbufferSrv, clouds > 1 ? cloudSrv : clouds ? gbufferSrv : depthSrv,
                clouds > 1 ? gbufferSrv : clouds ? depthSrv : atlasSrv, clouds > 1 ? depthSrv : clouds ? atlasSrv : nullptr,
                clouds > 1 ? atlasSrv : nullptr};
            ID3D11SamplerState* variantSamplers[8] = {sampler, sampler, sampler, sampler, sampler, sampler, sampler, sampler};
            for (UINT c = 0; c < clouds; ++c) variantSamplers[(asm11 ? 1u : 2u) + c] = cloudSampler;
            ctx->PSSetSamplers(0, 8, variantSamplers);
            const D3D11_VIEWPORT full{0, 0, kW, kH, 0, 1};
            for (UINT i = 0; i < kBuilds; ++i) {
                ID3D11PixelShader* const ps = filter[v][i < 2 ? i : 2 * (detail - 1) + i];
                ID3D11ShaderResourceView* const map = i == 3 ? anywhereSrv : nullptr;
                const FLOAT grey[4] = {0.5f, 0.5f, 0.5f, 0.5f};
                ctx->OMSetRenderTargets(1, &rtv[i], nullptr);
                ctx->ClearRenderTargetView(rtv[i], grey);
                ctx->OMSetDepthStencilState(nullptr, 0);
                ctx->RSSetViewports(1, &full);
                ctx->PSSetShader(ps, nullptr, 0);
                ctx->PSSetShaderResources(0, 9, views);
                ctx->PSSetShaderResources(15, 1, &map);
                ctx->PSSetConstantBuffers(0, 3, cbs);
                ctx->Draw(3, 0);
                ID3D11PixelShader* bound = nullptr;
                ID3D11ShaderResourceView* left = nullptr;
                ID3D11RenderTargetView* boundTarget = nullptr;
                ctx->PSGetShader(&bound, nullptr, nullptr);
                ctx->PSGetShaderResources(15, 1, &left);
                ctx->OMGetRenderTargets(1, &boundTarget, nullptr);
                CHECK(bound == ps && left == map && boundTarget == rtv[i], "The shortcut did not put the game's state back");
                bound->Release();
                SafeRelease(left);
                SafeRelease(boundTarget);
                ctx->CopyResource(read[i], target[i]);
            }
            D3D11_MAPPED_SUBRESOURCE map[kBuilds];
            for (UINT i = 0; i < kBuilds; ++i) CHECK_HR(ctx->Map(read[i], 0, D3D11_MAP_READ, 0, &map[i]), "Map failed");
            UINT64 off[kBuilds] = {};  // pixels unlike the one the proxy drew
            for (UINT y = 0; y < kH; ++y) {
                const uint32_t* row[kBuilds];
                for (UINT i = 0; i < kBuilds; ++i) row[i] = reinterpret_cast<const uint32_t*>(static_cast<const uint8_t*>(map[i].pData) + y * map[i].RowPitch);
                for (UINT x = 0; x < kW; ++x) {
                    for (UINT i = 1; i < kBuilds; ++i) off[i] += row[0][x] != row[i][x];
                    for (UINT c = 0; c < 32; c += 8) {
                        const int by = static_cast<int>(row[0][x] >> c & 0xff) - static_cast<int>(row[1][x] >> c & 0xff);
                        visible += by < -1 || by > 1;
                    }
                    dark += (row[1][x] & 0xff) == 0xff;
                }
            }
            for (UINT i = 0; i < kBuilds; ++i) ctx->Unmap(read[i], 0);
            different += off[1];
            wrong += *std::min_element(off + 1, off + kBuilds);  // the proxy picks one of them for the whole frame
        }
        const double pixels = static_cast<double>(kW) * kH * kFrames;
        std::printf("Scenery shadow, detail %u: %.1f%% dark, of %.0f pixels %llu differ from the filter alone (%llu by more than 1/255), %llu from every build\n", detail,
                    100.0 * static_cast<double>(dark) / pixels, pixels, static_cast<unsigned long long>(different), static_cast<unsigned long long>(visible),
                    static_cast<unsigned long long>(wrong));
        CHECK(static_cast<double>(dark) > 0.1 * pixels && static_cast<double>(dark) < 0.9 * pixels, "The scenery test must have light and shadow");
        // The software renderer rounds the filters differently in a few places. Where only some of a 2x2 block have a near
        // tile, their differences also take in what an earlier step left behind in the others. NVIDIA's driver does neither, but
        // the last bit of a sum can differ, which shows as 1/255 where a value lies right between two steps.
        const bool software = kDriver == D3D_DRIVER_TYPE_WARP;
        CHECK(static_cast<double>(wrong) <= (software ? 0.00001 * pixels : 0.0) &&
              static_cast<double>(different) <= (software ? 0.0005 : 0.00005) * pixels && (software || !visible),
              "The scenery shadow shortcut changes the picture");
        ctx->PSSetShaderResources(0, 16, none);
        SafeRelease(anywhereSrv);
        SafeRelease(anywhere);
        SafeRelease(atlasSrv);
        SafeRelease(dsv);
        SafeRelease(spareDsv);
        SafeRelease(atlas);
        SafeRelease(spare);
    }
    SafeRelease(cloudSampler);
    SafeRelease(sampler);
    SafeRelease(ctx);
    SafeRelease(device);
    return 0;
}

// The vehicle shadow filter on random ground, light and casters. Writes the pictures to result.bin.
int CheckTankShadow(PFN_D3D11CreateDevice pCreateDevice, const wchar_t* folder) {
    constexpr UINT kW = 256, kH = 144, kFrames = 240, kMap = 512, kAtlasH = 3 * kMap;
    const D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
    ID3D11Device* device = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    CHECK_HR(pCreateDevice(TestAdapter(), kDriver, nullptr, 0, &level, 1, D3D11_SDK_VERSION, &device, nullptr, &ctx),
             "D3D11CreateDevice failed");
    uint32_t state = 7;
    auto random = [&](uint32_t n) {
        state ^= state << 13;
        state ^= state >> 17;
        state ^= state << 5;
        return state % n;
    };
    auto chance = [&](float from, float to) { return from + (to - from) * static_cast<float>(random(1u << 20)) / (1u << 20); };
    uint8_t* code[2] = {};
    size_t size[2] = {};
    const wchar_t* names[2] = {L"vs", L"ps"};
    wchar_t path[MAX_PATH];
    for (int i = 0; i < 2; ++i) {
        std::swprintf(path, MAX_PATH, L"%ls\\%ls.dxbc", folder, names[i]);
        CHECK(ReadFileBytes(path, &code[i], &size[i]), "Failed to read a tank shadow shader");
    }
    ID3D11VertexShader* vs = nullptr;
    ID3D11PixelShader* ps = nullptr;
    CHECK_HR(device->CreateVertexShader(code[0], size[0], nullptr, &vs), "VS rejected");
    CHECK_HR(device->CreatePixelShader(code[1], size[1], nullptr, &ps), "PS rejected");
    ID3D11Texture2D *depth = nullptr, *atlas = nullptr, *target = nullptr, *read = nullptr;
    ID3D11ShaderResourceView* views[2] = {};
    ID3D11RenderTargetView* rtv = nullptr;
    D3D11_TEXTURE2D_DESC desc{kW, kH, 1, 1, DXGI_FORMAT_R32_FLOAT, {1, 0}, D3D11_USAGE_DEFAULT, D3D11_BIND_SHADER_RESOURCE, 0, 0};
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &depth), "Texture failed");
    desc.Width = kMap;
    desc.Height = kAtlasH;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &atlas), "Texture failed");
    desc = {kW, kH, 1, 1, DXGI_FORMAT_R8_UNORM, {1, 0}, D3D11_USAGE_DEFAULT, D3D11_BIND_RENDER_TARGET, 0, 0};
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &target), "Texture failed");
    desc.Usage = D3D11_USAGE_STAGING;
    desc.BindFlags = 0;
    desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &read), "Texture failed");
    CHECK_HR(device->CreateShaderResourceView(depth, nullptr, &views[0]), "SRV failed");
    CHECK_HR(device->CreateShaderResourceView(atlas, nullptr, &views[1]), "SRV failed");
    CHECK_HR(device->CreateRenderTargetView(target, nullptr, &rtv), "RTV failed");
    D3D11_SAMPLER_DESC sd{};
    sd.AddressU = sd.AddressV = sd.AddressW = D3D11_TEXTURE_ADDRESS_CLAMP;
    sd.MaxLOD = D3D11_FLOAT32_MAX;
    ID3D11SamplerState* samplers[2] = {};
    CHECK_HR(device->CreateSamplerState(&sd, &samplers[0]), "Sampler failed");
    sd.Filter = D3D11_FILTER_COMPARISON_MIN_MAG_LINEAR_MIP_POINT;
    sd.ComparisonFunc = D3D11_COMPARISON_LESS_EQUAL;
    CHECK_HR(device->CreateSamplerState(&sd, &samplers[1]), "Sampler failed");
    static float g[92][4], perFrame[9][4], perView[71][4], span[4];
    ID3D11Buffer *cbs[3] = {}, *spanCb = nullptr;
    const UINT bytes[3] = {sizeof(g), sizeof(perFrame), sizeof(perView)};
    D3D11_BUFFER_DESC bd{sizeof(span), D3D11_USAGE_DEFAULT, D3D11_BIND_CONSTANT_BUFFER, 0, 0, 0};
    CHECK_HR(device->CreateBuffer(&bd, nullptr, &spanCb), "Constants failed");
    for (int i = 0; i < 3; ++i) {
        bd.ByteWidth = bytes[i];
        CHECK_HR(device->CreateBuffer(&bd, nullptr, &cbs[i]), "Constants failed");
    }
    std::swprintf(path, MAX_PATH, L"%ls\\result.bin", folder);
    FILE* result = _wfopen(path, L"wb");
    CHECK(result, "Failed to write result.bin");
    static float casters[kAtlasH * kMap], distance[kH * kW];
    const float reach[3] = {40.0f, 15.0f, 5.0f};  // half sizes of the far, middle and near map in metres
    const UINT map[3] = {9, 16, 23}, box[3] = {13, 20, 27};
    for (UINT frame = 0; frame < kFrames; ++frame) {
        // The light's axes and position, seen from the world.
        const float turn = chance(0.0f, 6.28f), tilt = chance(0.1f, 1.2f), c = std::cos(turn), s = std::sin(turn), h = std::cos(tilt), v = std::sin(tilt);
        const float axes[3][3] = {{c, s * h, s * v}, {0, -v, h}, {-s, c * h, c * v}};  // world x, y (up), z in the light's space
        const float origin[3] = {chance(-300, 300), chance(-50, 50), chance(-300, 300)};
        for (int i = 0; i < 3; ++i) {
            std::memcpy(g[1 + i], axes[i], sizeof(axes[i]));
            g[4][i] = -(origin[0] * axes[0][i] + origin[1] * axes[1][i] + origin[2] * axes[2][i]);
            perView[65][i] = origin[i];
        }
        const float height = chance(2.0f, 60.0f);
        perView[65][1] += height;  // the camera looks down
        perView[70][0] = 1000.0f;
        perFrame[8][0] = perFrame[8][1] = 1.0f;
        for (int i = 0; i < 3; ++i) g[7][i] = chance(-3, 3);
        g[7][3] = chance(100.0f, 900.0f);
        for (int m = 0; m < 3; ++m) {
            const float spin = chance(0.0f, 6.28f), size2 = reach[m] * chance(0.7f, 1.3f), scale = 0.49f / (1.45f * size2);
            for (int i = 0; i < 3; ++i) g[box[m]][i] = i < 2 ? chance(-0.2f, 0.2f) * size2 : 0.0f;
            const float around[4] = {std::cos(spin), std::sin(spin), -std::sin(spin), std::cos(spin)}, half[3] = {size2, size2 * chance(0.6f, 1.0f), 100.0f};
            std::memcpy(g[box[m] + 1], around, sizeof(around));
            std::memcpy(g[box[m] + 2], half, sizeof(half));
            for (int row = 0; row < 4; ++row) {
                const float* const from = g[1 + row];
                const float x = from[0] - (row == 3 ? g[box[m]][0] : 0), y = from[1] - (row == 3 ? g[box[m]][1] : 0);
                g[map[m] + row][0] = x * scale + (row == 3 ? 0.5f : 0);
                g[map[m] + row][1] = (y * scale + (row == 3 ? 0.5f + static_cast<float>(m) : 0)) / 3.0f;
                g[map[m] + row][2] = from[2] / 400.0f + (row == 3 ? 0.5f : 0);
            }
            const float bounds[4] = {0.0f, static_cast<float>(m) / 3.0f, 1.0f, static_cast<float>(m + 1) / 3.0f};
            std::memcpy(g[49 + m], bounds, sizeof(bounds));
        }
        for (float& z : casters) z = 1.0f;
        for (UINT n = 100 + random(500); n > 0; --n) {
            const UINT x = random(kMap), y = random(kAtlasH), w = 1 + random(random(2) ? 6 : 70), rows = 1 + random(random(2) ? 6 : 70);
            const float z = 0.5f + chance(-0.1f, 0.02f), slope = chance(-0.0001f, 0.0001f);
            for (UINT j = y; j < std::min(y + rows, kAtlasH); ++j) {
                for (UINT i = x; i < std::min(x + w, kMap); ++i) casters[j * kMap + i] = z + slope * static_cast<float>(i - x);
            }
        }
        const float bump = chance(0.0f, 0.05f), fx = chance(0.01f, 0.4f), fy = chance(0.01f, 0.4f);
        for (UINT y = 0; y < kH; ++y) {
            for (UINT x = 0; x < kW; ++x) {
                const float step = 0.02f * static_cast<float>((x / 32 * 7 + y / 24 * 13 + frame) % 3);
                distance[y * kW + x] = height * (1 - step - bump * std::sin(fx * static_cast<float>(x)) * std::cos(fy * static_cast<float>(y))) / (40 * 1000.0f);  // the ray goes 40 down
            }
        }
        span[0] = chance(2.0f, 130.0f) * 40 / height;
        span[1] = span[0] * kH / kW;
        ctx->PSSetShaderResources(0, 2, views);
        ctx->UpdateSubresource(depth, 0, nullptr, distance, kW * 4, 0);
        ctx->UpdateSubresource(atlas, 0, nullptr, casters, kMap * 4, 0);
        ctx->UpdateSubresource(spanCb, 0, nullptr, span, 0, 0);
        ctx->UpdateSubresource(cbs[0], 0, nullptr, g, 0, 0);
        ctx->UpdateSubresource(cbs[1], 0, nullptr, perFrame, 0, 0);
        ctx->UpdateSubresource(cbs[2], 0, nullptr, perView, 0, 0);
        const FLOAT grey[4] = {128.0f / 255, 0, 0, 0};
        const D3D11_VIEWPORT vp{0, 0, kW, kH, 0, 1};
        ctx->ClearRenderTargetView(rtv, grey);
        ctx->OMSetRenderTargets(1, &rtv, nullptr);
        ctx->RSSetViewports(1, &vp);
        ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        ctx->VSSetShader(vs, nullptr, 0);
        ctx->VSSetConstantBuffers(0, 1, &spanCb);
        ctx->PSSetShader(ps, nullptr, 0);
        ctx->PSSetConstantBuffers(0, 3, cbs);
        ctx->PSSetSamplers(0, 2, samplers);
        ctx->Draw(3, 0);
        ctx->CopyResource(read, target);
        D3D11_MAPPED_SUBRESOURCE pixels;
        CHECK_HR(ctx->Map(read, 0, D3D11_MAP_READ, 0, &pixels), "Map failed");
        for (UINT y = 0; y < kH; ++y) std::fwrite(static_cast<const uint8_t*>(pixels.pData) + y * pixels.RowPitch, 1, kW, result);
        ctx->Unmap(read, 0);
    }
    std::fclose(result);
    SafeRelease(ctx);
    SafeRelease(device);
    return 0;
}

// Copies that can be left out (repeated_uploads.h, unread_copy.cpp). Random writes to a small staging texture must reach
// its copy, and whoever reads the interface's copy of the screen must see this frame's screen.
int CheckCopies(PFN_D3D11CreateDevice pCreateDevice, const wchar_t* folder) {
    constexpr UINT kSize = 36, kMips = 3, kW = 64, kH = 32, kFrames = 3000;
    const D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
    ID3D11Device* device = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    CHECK_HR(pCreateDevice(TestAdapter(), kDriver, nullptr, 0, &level, 1, D3D11_SDK_VERSION, &device, nullptr, &ctx),
             "D3D11CreateDevice failed");
    uint32_t state = 99;
    auto random = [&](uint32_t n) {
        state ^= state << 13;
        state ^= state >> 17;
        state ^= state << 5;
        return state % n;
    };
    // Uploads.
    D3D11_TEXTURE2D_DESC desc{kSize, kSize, kMips, 1, DXGI_FORMAT_R32G32B32A32_FLOAT, {1, 0}, D3D11_USAGE_DEFAULT,
                              D3D11_BIND_SHADER_RESOURCE, 0, 0};
    ID3D11Texture2D *index[2] = {}, *upload = nullptr, *other = nullptr, *read = nullptr;
    for (auto& t : index) CHECK_HR(device->CreateTexture2D(&desc, nullptr, &t), "Index texture failed");
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &other), "Texture failed");
    desc.Usage = D3D11_USAGE_STAGING;
    desc.BindFlags = 0;
    desc.CPUAccessFlags = D3D11_CPU_ACCESS_WRITE;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &upload), "Staging texture failed");
    ID3D11Texture2D* loading[6] = {};  // written now and then, like the loading screens' textures
    for (auto& t : loading) CHECK_HR(device->CreateTexture2D(&desc, nullptr, &t), "Staging texture failed");
    desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &read), "Staging texture failed");
    static uint32_t sent[kMips][kSize * kSize * 4], held[2][kMips][kSize * kSize * 4];
    UINT bad = 0;
    for (UINT frame = 0; frame < kFrames; ++frame) {
        for (UINT mip = 0; mip < kMips; ++mip) {
            const UINT size = kSize >> mip;
            D3D11_MAPPED_SUBRESOURCE map;
            CHECK_HR(ctx->Map(upload, mip, D3D11_MAP_WRITE, 0, &map), "Map failed");
            const bool all = frame == 0;
            for (UINT n = all ? size * size * 4 : random(3) ? 0 : 1 + random(5); n > 0; --n) {
                const UINT i = all ? n - 1 : random(size * size * 4);
                const uint32_t value = random(2) ? random(0x7f000000) : sent[mip][i];
                sent[mip][i] = value;
                reinterpret_cast<uint32_t*>(static_cast<uint8_t*>(map.pData) + i / (size * 4) * map.RowPitch)[i % (size * 4)] = value;
            }
            ctx->Unmap(upload, mip);
        }
        if (frame == 0 || random(200) == 0) {
            for (auto* t : loading) {
                D3D11_MAPPED_SUBRESOURCE map;
                CHECK_HR(ctx->Map(t, 0, D3D11_MAP_WRITE, 0, &map), "Map failed");
                *static_cast<uint32_t*>(map.pData) = random(0x7f000000);
                ctx->Unmap(t, 0);
            }
        }
        const UINT to = random(20) == 0;
        ctx->CopyResource(index[to], upload);
        std::memcpy(held[to], sent, sizeof(sent));
        const UINT mip = random(kMips), size = kSize >> mip, kind = random(12);
        if (kind == 0) {  // written in another way
            static uint32_t data[kSize * kSize * 4];
            for (UINT i = 0; i < size * size * 4; ++i) data[i] = random(0x7f000000);
            ctx->UpdateSubresource(index[to], mip, nullptr, data, size * 16, 0);
            std::memcpy(held[to][mip], data, size * size * 16);
        } else if (kind == 1) {
            ctx->CopySubresourceRegion(index[to], mip, 0, 0, 0, index[1 - to], mip, nullptr);
            std::memcpy(held[to][mip], held[1 - to][mip], size * size * 16);
        } else if (kind == 2) {
            ctx->CopyResource(index[to], index[1 - to]);
            std::memcpy(held[to], held[1 - to], sizeof(held[0]));
        }
        if (random(4)) continue;
        const UINT which = random(2);
        if (which && !held[1][0][0]) continue;  // never copied yet
        ctx->CopyResource(read, index[which]);
        for (UINT m = 0; m < kMips; ++m) {
            D3D11_MAPPED_SUBRESOURCE map;
            CHECK_HR(ctx->Map(read, m, D3D11_MAP_READ, 0, &map), "Map failed");
            for (UINT y = 0; y < kSize >> m; ++y) {
                bad += std::memcmp(static_cast<uint8_t*>(map.pData) + y * map.RowPitch, held[which][m] + y * (kSize >> m) * 4, (kSize >> m) * 16) != 0;
            }
            ctx->Unmap(read, m);
        }
    }
    std::printf("Repeated uploads: %u frames, %u wrong rows\n", kFrames, bad);
    CHECK(bad == 0, "An upload that changed was left out");

    // The interface's copy of the screen.
    uint8_t* code[2] = {};
    size_t size[2] = {};
    const wchar_t* names[2] = {L"copy_vs", L"copy_ps"};
    for (int i = 0; i < 2; ++i) {
        wchar_t path[MAX_PATH];
        std::swprintf(path, MAX_PATH, L"%ls\\%ls.dxbc", folder, names[i]);
        CHECK(ReadFileBytes(path, &code[i], &size[i]), "Failed to read an interface shader");
    }
    ID3D11VertexShader* vs = nullptr;
    ID3D11PixelShader* ps = nullptr;
    CHECK_HR(device->CreateVertexShader(code[0], size[0], nullptr, &vs), "VS rejected");
    CHECK_HR(device->CreatePixelShader(code[1], size[1], nullptr, &ps), "PS rejected");
    desc = {kW, kH, 1, 1, DXGI_FORMAT_B8G8R8A8_UNORM, {1, 0}, D3D11_USAGE_DEFAULT, D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE, 0, 0};
    ID3D11Texture2D *screen = nullptr, *copy = nullptr, *panel = nullptr, *result = nullptr;
    ID3D11RenderTargetView* rtv[3] = {};
    ID3D11ShaderResourceView* srv[2] = {};
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &screen), "Texture failed");
    desc.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &panel), "Texture failed");
    desc.Format = DXGI_FORMAT_R8G8B8A8_TYPELESS;  // as the game makes it
    desc.BindFlags |= D3D11_BIND_UNORDERED_ACCESS;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &copy), "Texture failed");
    const D3D11_RENDER_TARGET_VIEW_DESC copyTarget{DXGI_FORMAT_R8G8B8A8_UNORM, D3D11_RTV_DIMENSION_TEXTURE2D, {}};
    const D3D11_UNORDERED_ACCESS_VIEW_DESC copyAccess{DXGI_FORMAT_R8G8B8A8_UNORM, D3D11_UAV_DIMENSION_TEXTURE2D, {}};
    D3D11_SHADER_RESOURCE_VIEW_DESC copyInput{DXGI_FORMAT_R8G8B8A8_UNORM, D3D11_SRV_DIMENSION_TEXTURE2D, {}};
    copyInput.Texture2D.MipLevels = 1;
    ID3D11UnorderedAccessView *uav = nullptr, *noUav = nullptr;
    CHECK_HR(device->CreateUnorderedAccessView(copy, &copyAccess, &uav), "UAV failed");
    CHECK_HR(device->CreateRenderTargetView(screen, nullptr, &rtv[0]), "RTV failed");
    CHECK_HR(device->CreateRenderTargetView(copy, &copyTarget, &rtv[1]), "RTV failed");
    CHECK_HR(device->CreateRenderTargetView(panel, nullptr, &rtv[2]), "RTV failed");
    CHECK_HR(device->CreateShaderResourceView(screen, nullptr, &srv[0]), "SRV failed");
    CHECK_HR(device->CreateShaderResourceView(copy, &copyInput, &srv[1]), "SRV failed");
    desc.Usage = D3D11_USAGE_STAGING;
    desc.BindFlags = 0;
    desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &result), "Staging texture failed");
    const D3D11_QUERY_DESC count{D3D11_QUERY_OCCLUSION, 0};
    ID3D11Query* drawn = nullptr;
    CHECK_HR(device->CreateQuery(&count, &drawn), "Query failed");
    UINT left = 0, wrong = 0, reads = 0;
    for (UINT frame = 0; frame < 4 * kFrames; ++frame) {
        const uint32_t grey = random(256);
        const float colour[4] = {grey / 255.0f, 1 - grey / 255.0f, 0.2f, 0.5f};
        const D3D11_VIEWPORT vp{0, 0, kW, kH, 0, 1};
        ID3D11ShaderResourceView* none = nullptr;
        ctx->ClearRenderTargetView(rtv[0], colour);
        ctx->RSSetViewports(1, &vp);
        ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        ctx->VSSetShader(vs, nullptr, 0);
        ctx->PSSetShader(ps, nullptr, 0);
        ctx->OMSetRenderTargets(1, &rtv[1], nullptr);
        ctx->PSSetShaderResources(0, 1, &srv[0]);
        ctx->Begin(drawn);
        ctx->Draw(3, 0);
        ctx->End(drawn);
        const UINT how = random(3000);
        if (how < 4) {
            ++reads;
            ctx->PSSetShaderResources(0, 1, &none);
            if (how == 0) {
                ctx->OMSetRenderTargets(1, &rtv[2], nullptr);
                ctx->PSSetShaderResources(0, 1, &srv[1]);
                ctx->Draw(3, 0);
                ctx->CopyResource(result, panel);
            } else if (how == 1) {
                ctx->OMSetRenderTargets(1, &rtv[0], nullptr);  // the screen is the target again, as in the game
                ctx->CopyResource(result, copy);
            } else {  // a shader may write it from here on: the screen no longer counts
                ctx->OMSetRenderTargets(0, nullptr, nullptr);
                if (how == 2) ctx->CSSetUnorderedAccessViews(0, 1, &uav, nullptr);
                else ctx->OMSetRenderTargetsAndUnorderedAccessViews(0, nullptr, nullptr, 0, 1, &uav, nullptr);
                const float later[4] = {};
                ctx->ClearRenderTargetView(rtv[0], later);
                if (how == 2) ctx->CSSetUnorderedAccessViews(0, 1, &noUav, nullptr);
                else ctx->OMSetRenderTargets(0, nullptr, nullptr);
                ctx->CopyResource(result, copy);
            }
            D3D11_MAPPED_SUBRESOURCE map;
            CHECK_HR(ctx->Map(result, 0, D3D11_MAP_READ, 0, &map), "Map failed");
            const uint32_t expected = 0xff000000u | 51u << 16 | (255 - grey) << 8 | grey;
            for (UINT y = 0; y < kH; ++y) {
                for (UINT x = 0; x < kW; ++x) {
                    wrong += reinterpret_cast<const uint32_t*>(static_cast<const uint8_t*>(map.pData) + y * map.RowPitch)[x] != expected;
                }
            }
            ctx->Unmap(result, 0);
        }
        ctx->ClearState();
        UINT64 samples = 0;
        while (ctx->GetData(drawn, &samples, sizeof(samples), 0) == S_FALSE) Sleep(0);
        left += samples == 0;
    }
    std::printf("Interface copy: %u frames, left out in %u, read in %u, %u wrong pixels\n", 4 * kFrames, left, reads, wrong);
    CHECK(wrong == 0, "The interface read an old copy of the screen");
    CHECK(left > kFrames && reads > 2, "The interface copy test must leave copies out and read some");
    SafeRelease(ctx);
    SafeRelease(device);
    return 0;
}

// ---- 3D track mud: a made-up track and four wheels, drawn with the game's constant buffer layout ----
struct MudRig {
    float mix[2][5] = {{1, 0, 0, 0, 0}, {1, 0, 0, 0, 0}};  // left and right: soil, grass, sand, rock, snow
    ID3D11Device* device = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    ID3D11VertexShader* vs[2] = {};
    ID3D11PixelShader* ps = nullptr;
    ID3D11InputLayout* layout[2] = {};
    ID3D11Buffer *vb[2] = {}, *ib[2] = {}, *instances = nullptr;
    ID3D11Buffer *globals[2] = {}, *frame = nullptr, *view = nullptr, *bones = nullptr;
    ID3D11RasterizerState* raster = nullptr;
    ID3D11BlendState* blend = nullptr;
    ID3D11Texture2D *target[3] = {}, *staging = nullptr;
    ID3D11RenderTargetView* rtv[3] = {};
    HANDLE mapping = nullptr;
    uint8_t* shm = nullptr;
    UINT count[2] = {};
    float driven = 0, eye = 0;  // metres the tank and the camera went forward
    float step = 0;             // metres the tank went forward since the last frame
    float spin = 0;             // metres the wheels' rims turned since then
    float turn = 0;             // radians the tank turned to the right since then
    float middle = 0;           // from the tank's middle to that of its left track; the camera goes along
    bool moving = false;        // velocity is drawn too
    ID3D11Texture2D *velocity = nullptr, *velocityRead = nullptr;
    ID3D11RenderTargetView* velocityRtv = nullptr;

    // A side skirt outside the track or wheels, seen from outside with a depth buffer.
    bool aside = false, skirt = false, lid = false;  // lid: a level plate above the tread instead of a skirt
    float gap = 0;  // from the track to that plate
    bool top = false;          // the links are the track's upper run
    bool reversed = false;     // depth 1 is near
    float time = 0;            // the game's clock
    ID3D11DepthStencilState* nearIsOne = nullptr;
    float yaw = 0, pitch = 0;  // more than a quarter turn: from the tank's left, with the plate on that side
    ID3D11Texture2D* depth = nullptr;
    ID3D11DepthStencilView* dsv = nullptr;
    ID3D11VertexShader* skirtVs = nullptr;
    ID3D11PixelShader* skirtPs = nullptr;
    ID3D11Buffer* skirtPlace = nullptr;

    ~MudRig() {
        if (ctx) ctx->ClearState();
        for (int i = 0; i < 2; ++i) {
            SafeRelease(vs[i]);
            SafeRelease(layout[i]);
            SafeRelease(vb[i]);
            SafeRelease(ib[i]);
            SafeRelease(globals[i]);
        }
        for (int i = 0; i < 3; ++i) {
            SafeRelease(target[i]);
            SafeRelease(rtv[i]);
        }
        SafeRelease(ps);
        SafeRelease(velocity);
        SafeRelease(velocityRead);
        SafeRelease(velocityRtv);
        SafeRelease(depth);
        SafeRelease(dsv);
        SafeRelease(nearIsOne);
        SafeRelease(skirtVs);
        SafeRelease(skirtPs);
        SafeRelease(skirtPlace);
        SafeRelease(instances);
        SafeRelease(frame);
        SafeRelease(view);
        SafeRelease(bones);
        SafeRelease(raster);
        SafeRelease(blend);
        SafeRelease(staging);
        SafeRelease(ctx);
        SafeRelease(device);
        if (shm) UnmapViewOfFile(shm);
        if (mapping) CloseHandle(mapping);
    }
};

constexpr UINT kMudSize = 256, kMudLinks = 10;
constexpr float kMudAt[3] = {100, 5, 50};  // where the tank stands
constexpr float kMudPitch = .16f;          // between two links
constexpr float kMudEnd[2] = {.25f, 1.10f};  // outer side of the test's links and wheels, from the middle of the track or tank
constexpr float kMudOff = -.01f;            // the left track's place in the draw, or on top of MudRig::middle
constexpr float kMudPan = .1f;             // how far the picture moved to the left since the last frame, part of its width
constexpr float kMudBar = .05f;            // the links' highest bar, below the tank's origin

struct MudPicture {
    int stock = 0, clumps = 0, skirt = 0;
    int faded = 0;    // clumps through which the game's magenta part shows
    int rim[2] = {};  // solid and faded clumps that touch the game's part
    float dirt = -1;  // the game's own dirt amount as its shader saw it
    std::vector<uint8_t> albedo;  // alpha 0 where there is nothing

    // Pixels that are part of the track in both pictures, and how many of them differ clearly.
    int Shared(const MudPicture& other, int& different) const {
        int shared = 0;
        different = 0;
        for (size_t i = 0; i < albedo.size(); i += 4) {
            if (!albedo[i + 3] || !other.albedo[i + 3]) continue;
            ++shared;
            int most = 0;
            for (size_t k = 0; k < 3; ++k) most = std::max(most, std::abs(albedo[i + k] - other.albedo[i + k]));
            different += most > 24;
        }
        return shared;
    }
    // Average red minus green of the track: tells the grounds apart by hue.
    float Redness() const {
        double sum = 0, pixels = 0;
        for (size_t i = 0; i < albedo.size(); i += 4)
            if (albedo[i + 3]) sum += albedo[i] - albedo[i + 1], ++pixels;
        return static_cast<float>(sum / std::max(pixels, 1.));
    }
};

struct MudVertices {
    std::vector<uint8_t> data;
    std::vector<uint16_t> indices;
    UINT stride;

    uint16_t Add(float x, float y, float z, const float normal[3], uint8_t bone) {
        const size_t at = data.size();
        data.resize(at + stride);
        const float pos[3] = {x, y, z};
        std::memcpy(&data[at], pos, 12);
        for (size_t k = 0; k < 3; ++k) data[at + 12 + k] = static_cast<uint8_t>(127 + 127 * normal[k]);
        if (stride == 40) data[at + 24] = data[at + 25] = data[at + 26] = bone;
        return static_cast<uint16_t>(at / stride);
    }
    void Quad(const float corner[4][3], const float normal[3], uint8_t bone) {
        uint16_t v[4];
        for (int i = 0; i < 4; ++i) v[i] = Add(corner[i][0], corner[i][1], corner[i][2], normal, bone);
        float a[3], b[3];
        for (int k = 0; k < 3; ++k) a[k] = corner[1][k] - corner[0][k], b[k] = corner[2][k] - corner[0][k];
        const float facing = (a[1] * b[2] - a[2] * b[1]) * normal[0] + (a[2] * b[0] - a[0] * b[2]) * normal[1] + (a[0] * b[1] - a[1] * b[0]) * normal[2];
        const int order[2][6] = {{0, 1, 2, 0, 2, 3}, {0, 2, 1, 0, 3, 2}};
        for (int i : order[facing < 0]) indices.push_back(v[i]);
    }
    void Box(const float lo[3], const float hi[3]) {
        for (int axis = 0; axis < 3; ++axis) {
            for (int side = 0; side < 2; ++side) {
                float normal[3] = {}, corner[4][3];
                normal[axis] = side ? 1.f : -1.f;
                for (int i = 0; i < 4; ++i) {
                    corner[i][axis] = side ? hi[axis] : lo[axis];
                    const int u = (axis + 1) % 3, w = (axis + 2) % 3;
                    corner[i][u] = i == 1 || i == 2 ? hi[u] : lo[u];
                    corner[i][w] = i >= 2 ? hi[w] : lo[w];
                }
                Quad(corner, normal, 0);
            }
        }
    }
    // A road wheel with a raised rim, around the x axis.
    void Wheel(float x, float y, float z, uint8_t bone) {
        constexpr int kAround = 24;
        const float profile[6][2] = {{0, .06f}, {.28f, .06f}, {.28f, .10f}, {.35f, .10f}, {.35f, -.10f}, {0, -.10f}};  // radius, x
        const float side = x > 0 ? 1.f : -1.f;
        for (int n = 0; n < kAround; ++n) {
            const float a0 = static_cast<float>(n) * 6.2831853f / kAround, a1 = static_cast<float>(n + 1) * 6.2831853f / kAround, mid = (a0 + a1) / 2;
            for (int p = 0; p < 5; ++p) {
                float corner[4][3];
                for (int i = 0; i < 4; ++i) {
                    const float* at = profile[p + (i == 1 || i == 2)];
                    const float a = i >= 2 ? a1 : a0;
                    corner[i][0] = x + side * at[1];
                    corner[i][1] = y + at[0] * std::cos(a);
                    corner[i][2] = z + at[0] * std::sin(a);
                }
                const float flat = p == 1 ? -1.f : p == 3 ? 1.f : 0.f;  // the two steps face in and out, the rest sideways
                const float normal[3] = {flat != 0 ? 0 : p == 4 ? -side : side, flat * std::cos(mid), flat * std::sin(mid)};
                Quad(corner, normal, bone);
            }
        }
    }
};

template <typename Fill>
bool MudWrite(MudRig& rig, ID3D11Buffer* buffer, UINT bytes, Fill fill) {
    D3D11_MAPPED_SUBRESOURCE mapped = {};
    if (FAILED(rig.ctx->Map(buffer, 0, D3D11_MAP_WRITE_DISCARD, 0, &mapped))) return false;
    std::vector<float> data(bytes / 4);
    fill(data.data());
    std::memcpy(mapped.pData, data.data(), bytes);
    rig.ctx->Unmap(buffer, 0);
    return true;
}

// Publishes one own vehicle, as mod_wotgim_track_mud.py does. `ageMs` makes the data old.
void MudPublish(MudRig& rig, float amount, uint32_t session, uint32_t ageMs = 0, float speed = 0, bool active = true) {
    FILETIME ft;
    GetSystemTimeAsFileTime(&ft);
    const uint64_t ms = (((static_cast<uint64_t>(ft.dwHighDateTime) << 32) | ft.dwLowDateTime) - 116444736000000000ull) / 10000ull - ageMs;
    uint32_t* const u = reinterpret_cast<uint32_t*>(rig.shm);
    volatile LONG* const seq = reinterpret_cast<volatile LONG*>(rig.shm + 12);
    InterlockedIncrement(seq);
    u[0] = 0x4D544757u;
    u[1] = 2;
    u[2] = GetCurrentProcessId();
    std::memcpy(rig.shm + 16, &ms, 8);
    u[6] = active;
    u[7] = 1;  // vehicles
    u[8] = session;
    u[9] = 0;  // mud
    // Tint, camera, focal. The camera is far off, as after a free camera moved in a paused replay: the view decides.
    const float rest[7] = {1, 1, 1, kMudAt[0] + 5000, kMudAt[1], kMudAt[2], 2};
    std::memcpy(rig.shm + 40, rest, sizeof(rest));
    u[20] = 7;
    u[21] = 1;  // own
    const float vehicle[12] = {kMudAt[0], kMudAt[1], kMudAt[2] + rig.driven, 0, 0, speed, amount, amount, amount, amount, 0, 0};
    std::memcpy(rig.shm + 88, vehicle, sizeof(vehicle));
    std::memcpy(rig.shm + 136, rig.mix, sizeof(rig.mix));
    InterlockedIncrement(seq);
}

int MudDraw(MudRig& rig, bool wheels, bool dissolve, bool colourPass, MudPicture& out) {
    ID3D11DeviceContext* ctx = rig.ctx;
    const int k = wheels ? 1 : 0;
    const float clear[4] = {};
    for (ID3D11RenderTargetView* r : rig.rtv) ctx->ClearRenderTargetView(r, clear);
    if (rig.dsv) ctx->ClearDepthStencilView(rig.dsv, D3D11_CLEAR_DEPTH, rig.reversed ? 0.f : 1.f, 0);
    ctx->OMSetDepthStencilState(rig.reversed ? rig.nearIsOne : nullptr, 0);
    ID3D11RenderTargetView* const rtvs[4] = {rig.rtv[0], rig.rtv[1], rig.rtv[2], rig.velocityRtv};
    if (rig.moving) ctx->ClearRenderTargetView(rig.velocityRtv, clear);
    ctx->OMSetRenderTargets(rig.moving ? 4 : colourPass ? 3 : 1, rtvs, rig.aside ? rig.dsv : nullptr);
    const D3D11_VIEWPORT viewport = {0, 0, kMudSize, kMudSize, 0, 1};
    ctx->RSSetViewports(1, &viewport);
    ctx->RSSetState(rig.raster);
    const float factor[4] = {.1f, .2f, .3f, .4f};
    ctx->OMSetBlendState(rig.blend, factor, 0x0fu);
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    const UINT stride = wheels ? 40 : 32, instanceStride = 36, zero = 0;
    if (!wheels) {
        // As the game does: link 0 stays at one end, all links slide by up to one place and jump back.
        const float slid = std::fmod(std::fmod(-rig.driven, kMudPitch) + kMudPitch * 1.0001f, kMudPitch);
        CHECK(MudWrite(rig, rig.instances, kMudLinks * 36, [&](float* f) {
            for (UINT i = 0; i < kMudLinks; ++i) {
                f[i * 9] = rig.top ? -1.f : 1.f;
                f[i * 9 + 2] = 1;
                f[i * 9 + 3] = (static_cast<float>(i) - 4.5f) * kMudPitch + slid;
            }
        }), "Mapping the links failed");
        ctx->IASetVertexBuffers(9, 1, &rig.instances, &instanceStride, &zero);
    }
    const float outside = std::cos(rig.yaw) > 0 ? 1.f : -1.f, end = outside * kMudEnd[k] + (wheels ? 0 : kMudOff);
    // Once per pass, before the track shaders are bound.
    ctx->VSSetShader(nullptr, nullptr, 0);
    float lastView[4][4] = {};
    CHECK(MudWrite(rig, rig.view, 1184, [&](float* f) {
        // Links from below, wheels from the right. Left-handed, as in the game.
        float (*m)[4] = reinterpret_cast<float (*)[4]>(f + 96);
        float eye[3] = {kMudAt[0] + (wheels ? 4.f : rig.middle), kMudAt[1] + (wheels ? .35f : -1.5f), kMudAt[2] + rig.eye};
        float right[3] = {wheels ? 0 : -1.f, 0, wheels ? 1.f : 0}, up[3] = {0, wheels ? 1.f : 0, wheels ? 0 : 1.f};
        float forward[3] = {wheels ? -1.f : 0, wheels ? 0 : 1.f, 0};
        if (rig.aside) {
            const float cy = std::cos(rig.yaw), sy = std::sin(rig.yaw), cp = std::cos(rig.pitch), sp = std::sin(rig.pitch);
            const float look[3][3] = {{-cp * cy, -sp, -cp * sy}, {-sy, 0, cy}, {-sp * cy, cp, -sp * sy}};
            for (int i = 0; i < 3; ++i) {
                forward[i] = look[0][i];
                right[i] = look[1][i];
                up[i] = look[2][i];
                eye[i] = kMudAt[i] - 3 * forward[i];
            }
            eye[0] += end;
            eye[1] += wheels ? .35f : 0;
        }
        for (int i = 0; i < 3; ++i) {
            const float zoom = !rig.aside ? 1.6f : wheels ? 3.f : 4.f;
            m[i][0] = zoom * right[i];
            m[i][1] = zoom * up[i];
            m[i][2] = m[i][3] = forward[i];
            for (int j = 0; j < 4; ++j) m[3][j] -= m[i][j] * eye[i];
        }
        m[3][2] -= .1f;
        if (rig.reversed) {
            m[0][2] = m[1][2] = m[2][2] = 0;
            m[3][2] = .1f;
        }
        // To texture coordinates, as in the game. The last frame's picture lay kMudPan further right.
        for (int i = 0; i < 4; ++i) {
            lastView[i][0] = m[i][0] * .5f + m[i][3] * (.5f + kMudPan);
            lastView[i][1] = m[i][1] * -.5f + m[i][3] * .5f;
            lastView[i][2] = lastView[i][3] = m[i][3];
        }
    }), "Mapping PerView failed");
    ctx->VSSetShader(rig.vs[k], nullptr, 0);
    ctx->PSSetShader(rig.ps, nullptr, 0);
    ctx->IASetInputLayout(rig.layout[k]);
    ctx->IASetIndexBuffer(rig.ib[k], DXGI_FORMAT_R16_UINT, 0);
    ctx->IASetVertexBuffers(0, 1, &rig.vb[k], &stride, &zero);
    CHECK(MudWrite(rig, rig.globals[k], wheels ? 672 : 1888, [&](float* f) {
        if (wheels) {
            f[4] = 102;  // where the last frame's bones start
            f[107] = dissolve;
            f[140] = f[141] = 1;
        } else {
            for (int m : {4, 20}) {
                f[m] = f[m + 5] = f[m + 10] = f[m + 15] = 1;
                std::memcpy(f + m + 12, kMudAt, 12);
                f[m + 14] += rig.driven - (m == 20 ? rig.step : 0);
            }
            f[20] = f[30] = std::cos(rig.turn);
            f[22] = std::sin(rig.turn);
            f[28] = -f[22];
            f[395] = dissolve;
            f[428] = f[429] = 1;
            f[468] = rig.middle + kMudOff;
        }
    }), "Mapping the globals failed");
    if (wheels) {
        CHECK(MudWrite(rig, rig.bones, 12288, [&](float* f) {
            for (int bone = 0; bone < 200; bone += 3) {
                const bool last = bone >= 102;
                const float turn = last ? rig.spin / .35f : 0, c = std::cos(turn), s = std::sin(turn);
                const float hub[2] = {.35f, ((bone % 102) / 3) & 2 ? .5f : -.5f};
                const float rows[3][4] = {{1, 0, 0, 0}, {0, c, -s, hub[0] - c * hub[0] + s * hub[1]}, {0, s, c, hub[1] - s * hub[0] - c * hub[1]}};
                std::memcpy(f + bone * 4, rows, sizeof(rows));
                for (int row = 0; row < 3; ++row) f[(bone + row) * 4 + 3] += kMudAt[row] - (row == 2 && last ? rig.step : 0);
            }
        }), "Mapping the bones failed");
    }
    // g_writeGBufferVelocityBranch (f[2]) is 0 in battle.
    CHECK(MudWrite(rig, rig.frame, 1136, [&](float* f) {
        f[8] = rig.time;
        f[14] = f[15] = 1.f / kMudSize;
        std::memcpy(f + 16, lastView, sizeof(lastView));
    }), "Mapping PerFrame failed");
    ID3D11Buffer* const constants[4] = {rig.globals[k], rig.frame, rig.view, rig.bones};
    ctx->VSSetConstantBuffers(0, 4, constants);
    ctx->PSSetConstantBuffers(1, 1, &rig.frame);
    if (wheels) ctx->DrawIndexed(rig.count[1], 0, 0);
    else ctx->DrawIndexedInstanced(rig.count[0], kMudLinks, 0, 0, 0);

    // The game's state must be back.
    ID3D11VertexShader* vs = nullptr;
    ID3D11PixelShader* ps = nullptr;
    ID3D11InputLayout* layout = nullptr;
    ID3D11Buffer *vb = nullptr, *instances = nullptr, *ib = nullptr, *cb[2] = {};
    ID3D11ShaderResourceView* srv[2] = {};
    ID3D11SamplerState* sampler = nullptr;
    ID3D11RasterizerState* raster = nullptr;
    UINT gotStride = 0, gotInstanceStride = 0, offset = 0;
    DXGI_FORMAT format;
    ctx->VSGetShader(&vs, nullptr, nullptr);
    ctx->PSGetShader(&ps, nullptr, nullptr);
    ctx->IAGetInputLayout(&layout);
    ctx->IAGetVertexBuffers(0, 1, &vb, &gotStride, &offset);
    ctx->IAGetVertexBuffers(9, 1, &instances, &gotInstanceStride, &offset);
    ctx->IAGetIndexBuffer(&ib, &format, &offset);
    ctx->VSGetConstantBuffers(13, 1, &cb[0]);
    ctx->PSGetConstantBuffers(13, 1, &cb[1]);
    ctx->PSGetShaderResources(20, 2, srv);
    ctx->PSGetSamplers(10, 1, &sampler);
    ctx->RSGetState(&raster);
    ID3D11BlendState* blend = nullptr;
    float gotFactor[4] = {};
    UINT mask = 0;
    ctx->OMGetBlendState(&blend, gotFactor, &mask);
    const bool same = blend == rig.blend && !std::memcmp(gotFactor, factor, sizeof(factor)) && mask == 0x0fu &&
                      vs == rig.vs[k] && ps == rig.ps && layout == rig.layout[k] && vb == rig.vb[k] && gotStride == stride && ib == rig.ib[k] &&
                      format == DXGI_FORMAT_R16_UINT && (wheels || (instances == rig.instances && gotInstanceStride == 36)) && !cb[0] && !cb[1] &&
                      !srv[0] && !srv[1] && !sampler && raster == rig.raster;
    SafeRelease(vs);
    SafeRelease(ps);
    SafeRelease(layout);
    SafeRelease(vb);
    SafeRelease(instances);
    SafeRelease(ib);
    SafeRelease(cb[0]);
    SafeRelease(cb[1]);
    SafeRelease(srv[0]);
    SafeRelease(srv[1]);
    SafeRelease(sampler);
    SafeRelease(raster);
    SafeRelease(blend);
    CHECK(same, "Track mud left its own state bound");

    if (rig.skirt) {
        const float place[4] = {kMudAt[0] + (rig.lid ? 0 : end + outside * rig.gap), kMudAt[1] - (rig.lid ? kMudBar + rig.gap : 0), kMudAt[2], rig.lid ? 1.f : 0.f};
        CHECK(MudWrite(rig, rig.skirtPlace, 16, [&](float* f) { std::memcpy(f, place, 16); }), "Mapping the skirt failed");
        ctx->VSSetShader(rig.skirtVs, nullptr, 0);
        ctx->PSSetShader(rig.skirtPs, nullptr, 0);
        ctx->IASetInputLayout(nullptr);
        ctx->VSSetConstantBuffers(0, 1, &rig.skirtPlace);
        ctx->Draw(6, 0);
    }

    std::vector<uint8_t> pixels[2];
    for (int i = 0; i < 2; ++i) {  // material and albedo
        ctx->CopyResource(rig.staging, rig.target[i * 2]);
        D3D11_MAPPED_SUBRESOURCE mapped = {};
        CHECK_HR(ctx->Map(rig.staging, 0, D3D11_MAP_READ, 0, &mapped), "Reading the picture failed");
        pixels[i].resize(kMudSize * kMudSize * 4);
        for (size_t y = 0; y < kMudSize; ++y) {
            std::memcpy(&pixels[i][y * kMudSize * 4], static_cast<const uint8_t*>(mapped.pData) + y * mapped.RowPitch, kMudSize * 4);
        }
        ctx->Unmap(rig.staging, 0);
    }
    out = {};
    for (size_t i = 0; i < pixels[0].size(); i += 4) {
        const uint8_t *material = &pixels[0][i], *albedo = &pixels[1][i];
        if (rig.skirt && albedo[0] == 0 && albedo[1] == 255 && albedo[2] == 255) {
            ++out.skirt;
        } else if (colourPass ? albedo[0] == 255 && albedo[1] == 0 && albedo[2] == 255 : material[2] == 255) {
            ++out.stock;
            out.dirt = material[0] / 255.f;
        } else if (material[3] || albedo[0] || albedo[1] || albedo[2]) {
            ++out.clumps;
            out.faded += std::min(albedo[0], albedo[2]) > albedo[1] + 40;
        }
    }
    out.albedo = pixels[1];
    for (size_t i = 0; i < pixels[1].size(); i += 4) out.albedo[i + 3] = pixels[0][i + 3] || pixels[1][i] ? 255 : 0;
    const auto at = [&](int x, int y) { return &pixels[1][(static_cast<size_t>(y) * kMudSize + x) * 4]; };
    const auto stock = [&](int x, int y) { return at(x, y)[0] == 255 && at(x, y)[1] == 0 && at(x, y)[2] == 255; };
    const int size = static_cast<int>(kMudSize);
    for (int y = 1; y < size - 1; ++y) {
        for (int x = 1; x < size - 1; ++x) {
            const uint8_t* p = at(x, y);
            if (stock(x, y) || !(p[0] || p[1] || p[2])) continue;
            bool beside = false;
            for (int k = 0; k < 9 && !beside; ++k) beside = stock(x + k % 3 - 1, y + k / 3 - 1);
            out.rim[std::min(p[0], p[2]) > p[1] + 40] += beside;
        }
    }
    CHECK(out.stock > (rig.skirt ? -1 : rig.aside ? 50 : 1000), "The game's own track or wheels are missing");
    return 0;
}

// Side skirts hang about 25 mm outside the track. Mud must neither show through one nor stick out far beside a bare track.
int CheckMudSkirt(MudRig& rig) {
    struct Cover {
        const char* name;
        int wheels;
        bool lid;
        float gap;
    };
    // Gaps in the game's own models: 2.5 cm on the FV226 Contradictious, below 1 cm on one skirted tank in twelve.
    const Cover covers[] = {{"Links, skirt", 0, false, .0245f}, {"Links, close skirt", 0, false, .004f}, {"Links, fender", 0, true, .010f},
                            {"Links, close fender", 0, true, .004f}, {"Wheels, skirt", 1, false, .0245f}, {"Wheels, close skirt", 1, false, .004f}};
    MudPicture picture;
    rig.aside = true;
    for (const Cover& cover : covers) {
        rig.lid = cover.lid;
        rig.gap = cover.gap;
        for (const float yaw : {0.f, .9f, -1.35f, 3.1416f, 4.04f, 1.79f}) {  // from the right, then the same from the left
            for (const float pitch : {cover.lid ? -.35f : 0.f, cover.lid ? -1.f : .6f}) {  // a fender is seen from its far side, here from below
                rig.yaw = yaw;
                rig.pitch = pitch;
                int bare = 0;
                for (const float amount : {0.f, 1.f, .48f}) {
                    MudPublish(rig, amount, 1);
                    Sleep(40);  // ticks last up to 16 ms
                    rig.skirt = false;
                    if (MudDraw(rig, cover.wheels, false, true, picture)) return 1;
                    const int seen = picture.clumps;
                    rig.skirt = true;
                    if (MudDraw(rig, cover.wheels, false, true, picture)) return 1;
                    if (amount == 0) {
                        bare = picture.skirt;
                        CHECK(bare > 10000 && picture.stock == 0, "The skirt does not cover the track in this view, so it proves nothing");
                        continue;
                    }
                    if (picture.skirt != bare)
                        std::printf("%s, view %.2f %.2f, amount %.2f: %d of %d mud pixels are in front\n", cover.name, static_cast<double>(yaw),
                                    static_cast<double>(pitch), static_cast<double>(amount), bare - picture.skirt, seen);
                    CHECK(seen > (cover.wheels ? 100 : 300), "No mud is seen from the side without a skirt");
                    CHECK(picture.skirt == bare, "Mud shows through a side skirt or a fender");
                }
            }
        }
    }
    rig.aside = rig.skirt = rig.lid = false;
    MudPublish(rig, 1, 1);
    Sleep(40);  // ticks last up to 16 ms
    return 0;
}

// The game's temporal filter follows the velocity target. Mud without its own motion there smears into fur.
int CheckMudVelocity(MudRig& rig) {
    D3D11_TEXTURE2D_DESC td = {kMudSize, kMudSize, 1, 1, DXGI_FORMAT_R32G32B32A32_FLOAT, {1, 0}, D3D11_USAGE_DEFAULT, D3D11_BIND_RENDER_TARGET, 0, 0};
    CHECK_HR(rig.device->CreateTexture2D(&td, nullptr, &rig.velocity), "Velocity target failed");
    CHECK_HR(rig.device->CreateRenderTargetView(rig.velocity, nullptr, &rig.velocityRtv), "Velocity view failed");
    td.Usage = D3D11_USAGE_STAGING;
    td.BindFlags = 0;
    td.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    CHECK_HR(rig.device->CreateTexture2D(&td, nullptr, &rig.velocityRead), "Velocity staging failed");
    rig.moving = true;
    for (const int move : {0, 1, 2}) {  // the lower run and the wheels of a tank going straight on, then the left track of one that turns
        const bool wheels = move == 1;
        rig.step = move == 2 ? 0 : .15f;
        rig.turn = move == 2 ? .05f : 0;
        rig.middle = move == 2 ? -1.f : 0;
        MudPicture picture;
        if (MudDraw(rig, wheels, false, true, picture)) return 1;
        rig.ctx->CopyResource(rig.velocityRead, rig.velocity);
        D3D11_MAPPED_SUBRESOURCE mapped = {};
        CHECK_HR(rig.ctx->Map(rig.velocityRead, 0, D3D11_MAP_READ, 0, &mapped), "Reading the velocity failed");
        // The lower run lies still on the ground while the tank rolls over it. Wheels go with the tank, to the right here: by the step
        // times the view's zoom, over twice the distance. The near ones are about 3 m from the camera, the far ones 5 m.
        // A turning tank's lower run only turns, around the track's own middle: the ground keeps it from sliding along. (right, up) is
        // the place in the picture, 0 in the middle and 1 at the edges. At 1.5 m the track moves .001 to the side as well.
        const auto fits = [&](float x, float y, float right, float up) {
            if (move == 2) return std::fabs(x + kMudPan + rig.turn / 2 * up) < .002f && std::fabs(y + rig.turn / 2 * right) < .002f;
            if (!wheels) return std::fabs(x + kMudPan) < .001f && std::fabs(y) < .001f;
            const float distance = rig.step * 1.6f / 2 / (x + kMudPan);
            return (std::fabs(distance - 3) < .2f || std::fabs(distance - 5) < .2f) && std::fabs(y) < .001f;
        };
        int mud = 0, wrong = 0;
        double sum[2] = {};
        for (size_t y = 0; y < kMudSize; ++y) {
            const float* row = reinterpret_cast<const float*>(static_cast<const uint8_t*>(mapped.pData) + y * mapped.RowPitch);
            for (size_t x = 0; x < kMudSize; ++x) {
                const uint8_t* albedo = &picture.albedo[(y * kMudSize + x) * 4];
                if (!albedo[3] || (albedo[0] == 255 && albedo[1] == 0 && albedo[2] == 255)) continue;
                ++mud;
                sum[0] += static_cast<double>(row[x * 4]);
                sum[1] += static_cast<double>(row[x * 4 + 1]);
                wrong += !fits(row[x * 4], row[x * 4 + 1], (static_cast<float>(x) + .5f) / 128 - 1, 1 - (static_cast<float>(y) + .5f) / 128);
            }
        }
        rig.ctx->Unmap(rig.velocityRead, 0);
        std::printf("Track mud: velocity %.4f %.4f on %s, wrong on %d of %d pixels\n", sum[0] / std::max(mud, 1), sum[1] / std::max(mud, 1),
                    wheels ? "wheels" : move ? "turning links" : "links", wrong, mud);
        CHECK(mud > 200, "Too little mud to check its velocity");
        CHECK(wrong == 0, "The mud's velocity is not that of the link or wheel it sits on");
    }
    rig.moving = false;
    rig.turn = rig.middle = 0;
    return 0;
}

int CheckMudOverhang(const MudVertices& link, const MudVertices& wheels) {
    track_mud::Tile tile;
    tile.height.assign(65536, 0.f);
    for (size_t i = 0; i < 65536; ++i) tile.height[i] = (i * 2654435761u >> 16 & 255) / 73.6f - 1.73f;  // rough, unit deviation
    for (uint32_t material = 0; material < static_cast<uint32_t>(track_mud::Material::Count); ++material) {
        const track_mud::Mesh mesh = track_mud::BuildLink(link.data.data(), link.data.size() / 32, link.indices.data(), link.indices.size(), kMudPitch, {},
                                                          static_cast<track_mud::Material>(material), tile, {true}, 5);
        CHECK(!mesh.vertices.empty(), "No link mesh was built");
        float most = 0;
        for (const track_mud::Vertex& v : mesh.vertices) most = std::max(most, std::fabs(v.pos[0]) - .25f);
        std::printf("Track mud: material %u sticks out %.1f mm beside the link\n", material, static_cast<double>(most * 1000));
        CHECK(most < .032f, "Mud sticks out too far beside the link");
        CHECK(material || most > .010f, "The track's sides carry no clumps");
        const track_mud::Mesh faces = track_mud::BuildWheels(
            track_mud::ReadChassis(wheels.data.data(), wheels.data.size() / 40, wheels.indices.data(), wheels.indices.size()),
            static_cast<track_mud::Material>(material), tile, {true}, 5);
        CHECK(!faces.vertices.empty(), "No wheel mesh was built");
        most = 0;
        for (const track_mud::Vertex& v : faces.vertices) most = std::max(most, std::fabs(v.pos[0]) - 1.10f);
        std::printf("Track mud: material %u sticks out %.1f mm beside the wheels\n", material, static_cast<double>(most * 1000));
        CHECK(most < .032f, "Mud sticks out too far beside the wheels");
    }
    return 0;
}

// Wheel constants wait for the bones. Whatever the game does instead, they must arrive as written.
int CheckMudOrder(MudRig& rig) {
    struct Extra {
        ID3D11Buffer *second = nullptr, *staging = nullptr;
        ~Extra() {
            SafeRelease(second);
            SafeRelease(staging);
        }
    } extra;
    D3D11_BUFFER_DESC desc = {};
    rig.globals[1]->GetDesc(&desc);
    CHECK_HR(rig.device->CreateBuffer(&desc, nullptr, &extra.second), "Second wheel constants failed");
    desc.Usage = D3D11_USAGE_STAGING;
    desc.BindFlags = 0;
    desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    CHECK_HR(rig.device->CreateBuffer(&desc, nullptr, &extra.staging), "Constants staging failed");
    const auto write = [&](ID3D11Buffer* buffer, float value) {
        return MudWrite(rig, buffer, 672, [&](float* f) { f[0] = f[140] = f[141] = value; });
    };
    const auto holds = [&](ID3D11Buffer* buffer, float value) {
        rig.ctx->CopyResource(extra.staging, buffer);
        D3D11_MAPPED_SUBRESOURCE mapped = {};
        if (FAILED(rig.ctx->Map(extra.staging, 0, D3D11_MAP_READ, 0, &mapped))) return false;
        const float* f = static_cast<const float*>(mapped.pData);
        const bool same = f[0] == value && f[140] == value && f[141] == value;
        rig.ctx->Unmap(extra.staging, 0);
        return same;
    };
    const auto bones = [&] { return MudWrite(rig, rig.bones, 12288, [](float*) {}); };
    MudPublish(rig, .4f, 1);
    Sleep(40);  // ticks last up to 16 ms
    rig.ctx->VSSetShader(rig.vs[1], nullptr, 0);

    CHECK(write(rig.globals[1], .75f) && write(extra.second, .5f), "Writing two wheel constants failed");
    CHECK(holds(rig.globals[1], .75f) && holds(extra.second, .5f), "One of two wheel constants was lost");
    CHECK(write(rig.globals[1], .25f) && write(extra.second, .125f) && bones(), "Writing wheels failed");
    CHECK(holds(rig.globals[1], .25f) && holds(extra.second, .125f), "Wheel constants were lost before the bones");
    CHECK(bones() && write(rig.globals[1], .625f), "Writing the bones first failed");
    rig.ctx->Draw(3, 0);
    CHECK(holds(rig.globals[1], .625f), "Wheel constants written after the bones were lost");
    CHECK(write(rig.globals[1], .875f) && write(rig.globals[1], 1), "Writing the same constants twice failed");
    CHECK(holds(rig.globals[1], 1), "The second write of the same constants was lost");
    return 0;
}

// The last status in the proxy's log, without its time. Empty: none.
std::string MudLastStatus() {
    FILE* file = _wfsopen(L"eu_shadow_proxy.log", L"rb", _SH_DENYNO);
    if (!file) return {};
    std::string text;
    char part[4096];
    for (size_t n; (n = std::fread(part, 1, sizeof(part), file)) > 0;) text.append(part, n);
    std::fclose(file);
    const size_t at = text.rfind("Track mud status: ");
    return at == std::string::npos ? std::string() : text.substr(at, text.find_first_of("\r\n", at) - at);
}

// expected: 1 clumps, 0 option off, 2 on but without the ground textures, 3 on but the game never made a track shader.
// Motion blur on tracks and spinning wheels: only there, along their motion, as long as the shutter says, and never through a skirt.
int CheckTrackBlur(MudRig& rig, PFN_D3DCompile pD3DCompile, bool on) {
    SafeRelease(rig.dsv);
    SafeRelease(rig.depth);
    D3D11_TEXTURE2D_DESC td = {kMudSize, kMudSize, 1, 1, DXGI_FORMAT_R32_TYPELESS, {1, 0}, D3D11_USAGE_DEFAULT,
                               D3D11_BIND_DEPTH_STENCIL | D3D11_BIND_SHADER_RESOURCE, 0, 0};
    D3D11_DEPTH_STENCIL_VIEW_DESC dd = {};
    dd.Format = DXGI_FORMAT_D32_FLOAT;
    dd.ViewDimension = D3D11_DSV_DIMENSION_TEXTURE2D;
    CHECK_HR(rig.device->CreateTexture2D(&td, nullptr, &rig.depth), "Readable depth failed");
    CHECK_HR(rig.device->CreateDepthStencilView(rig.depth, &dd, &rig.dsv), "Readable depth view failed");
    D3D11_DEPTH_STENCIL_DESC ds = {};
    ds.DepthEnable = TRUE;
    ds.DepthWriteMask = D3D11_DEPTH_WRITE_MASK_ALL;
    ds.DepthFunc = D3D11_COMPARISON_GREATER;
    CHECK_HR(rig.device->CreateDepthStencilState(&ds, &rig.nearIsOne), "Depth state failed");

    uint8_t* code = nullptr;
    size_t size = 0;
    ID3D11PixelShader* grading = nullptr;
    CHECK(ReadFileBytes(L"grading.dxbc", &code, &size), "Failed to read grading.dxbc");
    const HRESULT made = rig.device->CreatePixelShader(code, size, nullptr, &grading);
    std::free(code);
    CHECK_HR(made, "Grading PS rejected");
    const char* vsSource = "float4 main(uint id : SV_VertexID) : SV_Position { return float4(0, 0, 0, 1); }";
    ID3DBlob* blob = nullptr;
    ID3D11VertexShader* vs = nullptr;
    CHECK_HR(pD3DCompile(vsSource, std::strlen(vsSource), "vs", nullptr, nullptr, "main", "vs_5_0", 0, 0, &blob, nullptr), "D3DCompile(vs) failed");
    const HRESULT vsMade = rig.device->CreateVertexShader(blob->GetBufferPointer(), blob->GetBufferSize(), nullptr, &vs);
    SafeRelease(blob);
    CHECK_HR(vsMade, "VS failed");
    td.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
    td.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
    ID3D11Texture2D *finished = nullptr, *other = nullptr;
    ID3D11RenderTargetView* rtv = nullptr;
    ID3D11ShaderResourceView* marker = nullptr;
    CHECK_HR(rig.device->CreateTexture2D(&td, nullptr, &finished), "Picture failed");
    CHECK_HR(rig.device->CreateTexture2D(&td, nullptr, &other), "Marker failed");
    CHECK_HR(rig.device->CreateRenderTargetView(finished, nullptr, &rtv), "Picture view failed");
    CHECK_HR(rig.device->CreateShaderResourceView(other, nullptr, &marker), "Marker view failed");

    // Spray over the picture: stripes of it like the painted ones, or the same everywhere.
    ID3D11PixelShader* particles = nullptr;
    CHECK(ReadFileBytes(L"particles.dxbc", &code, &size), "Failed to read particles.dxbc");
    const HRESULT particlesMade = rig.device->CreatePixelShader(code, size, nullptr, &particles);
    std::free(code);
    CHECK_HR(particlesMade, "Particles PS rejected");
    td.Format = DXGI_FORMAT_R16G16_FLOAT;
    td.BindFlags = D3D11_BIND_SHADER_RESOURCE;
    ID3D11ShaderResourceView* covers[2] = {};
    for (int i = 0; i < 2; ++i) {
        std::vector<uint16_t> depths(kMudSize * kMudSize * 2);
        for (size_t p = 0; p < kMudSize * kMudSize; ++p) depths[p * 2] = i ? 0x3800 : (p & 4) ? 0x4200 : 0;  // .5, 3
        const D3D11_SUBRESOURCE_DATA data = {depths.data(), kMudSize * 4, 0};
        ID3D11Texture2D* texture = nullptr;
        CHECK_HR(rig.device->CreateTexture2D(&td, &data, &texture), "Cover failed");
        const HRESULT viewed = rig.device->CreateShaderResourceView(texture, nullptr, &covers[i]);
        texture->Release();
        CHECK_HR(viewed, "Cover view failed");
    }
    ID3D11ShaderResourceView* cover = nullptr;  // of the next frames

    enum Paint { Upright, Level, Edge };  // stripes of 4 pixels, or the left half dark and the right one bright
    constexpr int kSize = static_cast<int>(kMudSize);
    MudPicture parts;
    std::vector<uint8_t> before(kMudSize * kMudSize * 4), after(before.size());
    float pace = 1.f / 100;  // seconds of the game's time per frame
    const auto shown = [&](int x, int y) { return parts.albedo[static_cast<size_t>(y * kSize + x) * 4 + 3] != 0; };
    const auto at = [&](const std::vector<uint8_t>& p, int x, int y) { return static_cast<int>(p[static_cast<size_t>(y * kSize + x) * 4]); };
    const auto frame = [&](bool wheels, Paint paint) {
        rig.time += pace;
        if (rig.shm) MudPublish(rig, 1, 1);
        const bool skirt = rig.skirt;
        if (MudDraw(rig, wheels, false, true, parts)) return false;
        for (int y = 0; y < kSize; ++y) {
            for (int x = 0; x < kSize; ++x) {
                const uint8_t v = paint == Edge ? (x < kSize / 2 ? 0 : 255) : ((paint == Upright ? x : y) & 4) ? 200 : 40;
                uint8_t* p = &before[static_cast<size_t>(y * kSize + x) * 4];
                p[0] = p[1] = p[2] = v;
                p[3] = 255;
            }
        }
        rig.ctx->UpdateSubresource(finished, 0, nullptr, before.data(), kMudSize * 4, 0);
        rig.ctx->OMSetRenderTargets(1, &rtv, nullptr);
        rig.ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_POINTLIST);
        rig.ctx->VSSetShader(vs, nullptr, 0);
        if (cover) {
            ID3D11ShaderResourceView* nothing = nullptr;
            rig.ctx->PSSetShaderResources(3, 1, &cover);
            rig.ctx->PSSetShader(particles, nullptr, 0);
            rig.ctx->Draw(0, 0);
            rig.ctx->PSSetShaderResources(3, 1, &nothing);
        }
        rig.ctx->PSSetShaderResources(0, 1, &marker);
        rig.ctx->PSSetShader(grading, nullptr, 0);
        rig.ctx->Draw(0, 0);

        ID3D11RenderTargetView* gotRtv = nullptr;
        ID3D11VertexShader* gotVs = nullptr;
        ID3D11PixelShader* gotPs = nullptr;
        ID3D11ShaderResourceView* got[6] = {};
        ID3D11Buffer* gotCb = nullptr;
        D3D11_PRIMITIVE_TOPOLOGY topology;
        D3D11_VIEWPORT viewport = {};
        UINT one = 1;
        rig.ctx->OMGetRenderTargets(1, &gotRtv, nullptr);
        rig.ctx->VSGetShader(&gotVs, nullptr, nullptr);
        rig.ctx->PSGetShader(&gotPs, nullptr, nullptr);
        rig.ctx->PSGetShaderResources(0, 6, got);
        rig.ctx->VSGetConstantBuffers(0, 1, &gotCb);
        rig.ctx->IAGetPrimitiveTopology(&topology);
        rig.ctx->RSGetViewports(&one, &viewport);
        const bool same = gotRtv == rtv && gotVs == vs && gotPs == grading && got[0] == marker && !got[1] && !got[2] && !got[3] && !got[4] && !got[5] &&
                          gotCb == (skirt ? rig.skirtPlace : rig.globals[wheels]) && topology == D3D11_PRIMITIVE_TOPOLOGY_POINTLIST && viewport.Width == kMudSize;
        SafeRelease(gotRtv);
        SafeRelease(gotVs);
        SafeRelease(gotPs);
        for (ID3D11ShaderResourceView*& g : got) SafeRelease(g);
        SafeRelease(gotCb);
        if (!same) {
            std::printf("[FAIL] track blur left its own state bound\n");
            return false;
        }
        ID3D11ShaderResourceView* none = nullptr;
        rig.ctx->PSSetShaderResources(0, 1, &none);
        rig.ctx->PSSetShader(nullptr, nullptr, 0);
        rig.ctx->CopyResource(rig.staging, finished);
        D3D11_MAPPED_SUBRESOURCE mapped = {};
        if (FAILED(rig.ctx->Map(rig.staging, 0, D3D11_MAP_READ, 0, &mapped))) return false;
        for (size_t y = 0; y < kMudSize; ++y) {
            std::memcpy(&after[y * kMudSize * 4], static_cast<const uint8_t*>(mapped.pData) + y * mapped.RowPitch, kMudSize * 4);
        }
        rig.ctx->Unmap(rig.staging, 0);
        return true;
    };
    // The mean change on the parts, and the largest one further from them than a trail can reach.
    const auto change = [&](float& onParts, int& elsewhere, int& anywhere) {
        int sum = 0, count = 0;
        elsewhere = anywhere = 0;
        for (int y = 0; y < kSize; ++y) {
            for (int x = 0; x < kSize; ++x) {
                const int d = std::abs(at(after, x, y) - at(before, x, y));
                anywhere = std::max(anywhere, d);
                if (shown(x, y)) {
                    sum += d;
                    ++count;
                    continue;
                }
                if (!d) continue;
                bool close = false;
                for (int v = std::max(y - 9, 0); v <= std::min(y + 9, kSize - 1) && !close; ++v) {
                    for (int u = std::max(x - 9, 0); u <= std::min(x + 9, kSize - 1) && !close; ++u) close = shown(u, v);
                }
                if (!close) elsewhere = std::max(elsewhere, d);
            }
        }
        onParts = count ? static_cast<float>(sum) / static_cast<float>(count) : 0;
    };
    rig.aside = true;
    float onParts = 0;
    int elsewhere = 0, anywhere = 0;
    for (const bool reversed : {false, true}) {
        rig.reversed = reversed;
        const char* const kind = reversed ? "reversed depth" : "usual depth";
        for (const bool wheels : {true, false}) {
            rig.top = !wheels;
            const float way = wheels ? .1f : .07f;
            rig.step = wheels ? 0 : way;
            rig.spin = wheels ? way : 0;
            pace = 1.f / 100;
            for (int i = 0; i < 60; ++i) {  // the wheels' mesh and the clock are read a few frames late
                if (!frame(wheels, Upright)) return 1;
            }
            change(onParts, elsewhere, anywhere);
            std::printf("track blur, %s, %s: %.1f on the parts, %d elsewhere\n", kind, wheels ? "wheels" : "upper run", onParts, elsewhere);
            if (!on) {
                CHECK(anywhere == 0, "Switched off, the blur still changes the picture");
                continue;
            }
            CHECK(onParts > (wheels ? 15 : 30), "Moving parts are not blurred");
            CHECK(elsewhere == 0, "The blur reaches beyond the moving parts");
            const float bare = onParts;
            cover = covers[0];
            if (!frame(wheels, Upright)) return 1;
            change(onParts, elsewhere, anywhere);
            std::printf("track blur, %s, %s, spray in front: %.2f on the parts, %d at most\n", kind, wheels ? "wheels" : "upper run", onParts, anywhere);
            CHECK(anywhere <= 1, "Spray in front of moving parts is smeared");
            cover = covers[1];
            if (!frame(wheels, Upright)) return 1;
            change(onParts, elsewhere, anywhere);
            CHECK(std::fabs(onParts - bare) < bare * .05f, "Even haze in front of moving parts stops their blur");
            cover = nullptr;
            if (!frame(wheels, Upright)) return 1;
            change(onParts, elsewhere, anywhere);
            CHECK(std::fabs(onParts - bare) < bare * .05f, "Spray of the last frame still counts");
            if (wheels) {
                rig.step = way;
                rig.spin = 0;
                if (!frame(wheels, Upright)) return 1;
                change(onParts, elsewhere, anywhere);
                CHECK(anywhere == 0, "Wheels that only go along with the tank are blurred");
                // A stutter: 10 times the way in one frame, just under half a turn. The trails must follow the rim as before.
                rig.step = 0;
                float usual = 0;
                for (const float slow : {1.f, 10.f}) {
                    rig.spin = way * slow;
                    pace = slow / 100;
                    if (!frame(wheels, Upright)) return 1;
                    change(onParts, elsewhere, anywhere);
                    std::printf("track blur, %s, wheels, %.0f times the way: %.1f on the parts\n", kind, slow, onParts);
                    if (slow == 1) usual = onParts;
                }
                CHECK(std::fabs(onParts - usual) < usual * .1f, "After a stutter the wheels' trails are different");
                rig.spin = way;
                pace = 1.f / 100;
                for (int i = 0; i < 8; ++i) {
                    if (!frame(wheels, Upright)) return 1;
                    change(onParts, elsewhere, anywhere);
                    std::printf("track blur, %s, wheels, %d frames after the stutter: %.1f on the parts\n", kind, i + 1, onParts);
                    CHECK(std::fabs(onParts - usual) < usual * .1f, "The frames after a stutter have other trails");
                }
            } else {
                if (!frame(wheels, Level)) return 1;
                change(onParts, elsewhere, anywhere);
                CHECK(anywhere <= 1, "The blur does not run along the motion");

                // And the same in a replay at a quarter of its speed, and in the one frame after a stutter.
                for (const float slow : {1.f, .25f, 4.f}) {
                    rig.step = way * slow;
                    pace = slow / 100;
                    for (int i = 0; i < (slow > 1 ? 1 : 60); ++i) {
                        if (!frame(wheels, Edge)) return 1;
                    }
                    // How far the edge spreads to each side, in the middle rows: 12 to 13 pixels per frame, for .625 frames of
                    // 1/100 s (50% of 1/80 s), make 4 pixels to each side.
                    int left = kSize, right = 0;
                    for (int y = kSize / 2 - 4; y < kSize / 2 + 4; ++y) {
                        for (int x = 0; x < kSize; ++x) {
                            if (std::abs(at(after, x, y) - at(before, x, y)) < 8) continue;
                            left = std::min(left, x);
                            right = std::max(right, x);
                        }
                    }
                    left = kSize / 2 - left;
                    right -= kSize / 2 - 1;
                    std::printf("track blur, %s, speed %.2f: an edge spreads over %d + %d pixels\n", kind, slow, left, right);
                    CHECK(left >= 3 && left <= 5 && right >= 3 && right <= 5, "The trail is not as long as the shutter says");
                }
            }
            rig.step = wheels ? 0 : way;
            rig.spin = wheels ? way : 0;
            pace = -.5f;
            if (!frame(wheels, Upright)) return 1;
            change(onParts, elsewhere, anywhere);
            CHECK(anywhere == 0, "A replay that jumps back blurs the way between the two places");
            pace = 1.f / 100;
            if (!frame(wheels, Upright)) return 1;
            change(onParts, elsewhere, anywhere);
            CHECK(onParts > (wheels ? 15 : 30), "The blur does not come back after a jump");

            rig.skirt = true;
            rig.gap = .025f;
            for (int i = 0; i < 3; ++i) {
                if (!frame(wheels, Upright)) return 1;
            }
            change(onParts, elsewhere, anywhere);
            rig.skirt = false;
            CHECK(anywhere == 0, "Parts behind a side skirt are blurred through it");

            rig.step = rig.spin = 0;
            if (!frame(wheels, Upright)) return 1;
            change(onParts, elsewhere, anywhere);
            CHECK(anywhere == 0, "Parts that stand still are blurred");
        }
        rig.top = false;
        rig.step = .05f;
        if (!frame(false, Upright)) return 1;
        change(onParts, elsewhere, anywhere);
        CHECK(anywhere == 0, "The lower run lies on the ground but is blurred");
    }
    for (ID3D11ShaderResourceView* c : covers) SafeRelease(c);
    SafeRelease(particles);
    SafeRelease(marker);
    SafeRelease(rtv);
    SafeRelease(other);
    SafeRelease(finished);
    SafeRelease(vs);
    SafeRelease(grading);
    std::printf("[PASS] track blur %s\n", on ? "only on moving tracks and wheels, along their motion" : "off: the picture is unchanged");
    return 0;
}

struct WetAge {
    double since, climb, high;
    explicit WetAge(uint32_t v) : since((v & 0x3FFFF) / 1024.0), climb((v >> 18 & 255) / 16.0), high((v >> 26) / 63.0) {}
};

int CheckWetAge() {
    const auto about = [](double a, double b, double off) { return std::fabs(a - b) <= off; };
    // Two tanks at 60 frames per second: one drives out of .6 deep water within 2 s, the other stands in a ford.
    wet_age::Clock clock;
    double now = 100;
    uint32_t left = 0, ford = 0;
    const auto frames = [&](double seconds, const auto& depth, const auto& level) {
        for (int i = 0, n = static_cast<int>(seconds * 60 + .5); i < n; ++i, now += 1 / 60.0) {
            const float d = depth(i / 60.0), l = level(i / 60.0);
            left = clock.Tick(d, l, now);
            CHECK(clock.Tick(d, l, now) == left, "The parts of one tank differ");
            ford = clock.Tick(.22f + .01f * static_cast<float>(std::sin(now)), .24f, now);
        }
        return 0;
    };
    const auto wet = [](double) { return .6f; };
    if (frames(1, wet, wet)) return 1;
    CHECK(WetAge(left).since == 0 && about(WetAge(left).climb, 0, .07) && about(WetAge(left).high, .6, .02), "A tank in deep water");
    if (frames(2, [](double t) { return static_cast<float>(std::max(0., .6 - .3 * t)); }, wet)) return 1;
    CHECK(about(WetAge(left).since, 0, .1) && about(WetAge(left).climb, 1.95, .1) && about(WetAge(left).high, .6, .02), "A tank on its way out");
    const auto dry = [](double) { return 0.f; };
    if (frames(5, dry, [](double t) { return static_cast<float>(.6 - .02 * t); })) return 1;
    CHECK(about(WetAge(left).since, 5, .1) && about(WetAge(left).climb, 1.95, .1), "Five seconds after the water");
    CHECK(WetAge(ford).since == 0 && about(WetAge(ford).high, .23, .03), "The tank in the ford got the other one's time");
    if (frames(3, dry, [](double) { return .5f; })) return 1;
    CHECK(about(WetAge(left).since, 5, .1), "Water runs on in a paused replay");
    now += 4;  // out of view
    left = clock.Tick(0, .44f, now);
    CHECK(about(WetAge(left).since, 12, .2), "Time out of view does not count");
    CHECK(!clock.Tick(0, .9f, now) && !clock.Tick(0, 0, now) && !clock.Tick(NAN, .5f, now), "Tanks of unknown age got one");

    // As recorded in the game: depth moves in steps every quarter of a second, the last one from .16 to 0, and frames get lost.
    clock = {};
    now = 200;
    const auto steps = [](double t) {
        const double at = std::floor(t / .27) * .27;
        return static_cast<float>(at < 1.4 ? std::min(.87, .13 + .55 * at) : at < 4 ? std::max(.16, .87 - .28 * (at - 1.4)) : 0);
    };
    const auto smooth = [](double t) { return static_cast<float>(t < 1.6 ? .12 + .45 * t : .84 - .02 * (t - 1.6)); };
    WetAge before(0);
    for (int i = 0; i < 12 * 60; ++i, now += 1 / 60.0) {
        const double t = i / 60.0;
        ford = clock.Tick(.22f, .24f, now);
        if (i % 97 > 90) continue;
        const WetAge is(clock.Tick(steps(t), smooth(t), now));
        CHECK(is.high > 0 && is.since >= before.since && is.high >= before.high, "The time of a tank jumped");
        before = is;
    }
    CHECK(about(before.since, 7.9, .35) && about(before.high, .87, .02), "Time after a way out in steps");
    CHECK(WetAge(ford).since == 0 && about(WetAge(ford).high, .22, .02), "The tank in the ford lost its own time");

    // How a hull tilted that drives at 5 m/s on level ground, then climbs a slope of .2 for 12 s. Another one drives across it.
    wet_age::Ways ways;
    wet_age::Way hull, other, earlier;
    now = 300;
    const auto drift = [](const wet_age::Way& w, double since) {  // the sum in wet_shading.hlsl, along z
        double sum = w.push[1] * since;
        for (int i = 0; i < 8; ++i) {
            const double at = since - w.age + wet_age::Ways::kStep * (1 - i), ramp = std::min(std::max(at, 0.), wet_age::Ways::kStep);
            sum += (ramp * ramp / (2 * wet_age::Ways::kStep) + std::max(at - wet_age::Ways::kStep, 0.)) * w.z[i];
        }
        return sum;
    };
    for (int i = 0; i < 16 * 60; ++i, now += 1 / 60.0) {
        const double t = i / 60.0;
        const float s = t < 4 ? 0 : std::sin(.2f), c = std::cos(t < 4 ? 0 : .2f);
        float world[16] = {1, 0, 0, 0, 0, c, -s, 0, 0, s, c, 0, 100, 20, static_cast<float>(5 * t), 1};
        earlier = hull;
        CHECK(ways.Tick(world, i, now, &hull), "An upright hull has no way");
        const float turned[16] = {0, 0, 1, 0, 0, 1, 0, 0, -1, 0, 0, 0, 104, 20, static_cast<float>(5 * t), 1};
        CHECK(ways.Tick(turned, i, now, &other), "Another hull has no way");
        CHECK(hull.age >= 0 && hull.age < .46f, "The newest sample");
        if (i == 230) CHECK(about(hull.push[0], 0, .01) && about(hull.push[1], -.1, .03) && about(other.push[1], -.1, .03), "The push of driving");
        if (i > 250) {
            // What ran a second ago stays where it is on the plate, whatever the tank does next. Gravity is added by the shader.
            const auto moved = [&](const wet_age::Way& w, double since, double slope) { return drift(w, since + .5) - drift(w, since) + slope * .5; };
            const double was = moved(earlier, 1, -std::tan(t - 1 / 60.0 < 4 ? 0 : .2)), is = moved(hull, 1 + 1 / 60.0, -std::tan(t < 4 ? 0 : .2));
            CHECK(about(was, is, .002), "Water that ran already moved");
        }
        if (i == 280) CHECK(std::fabs(hull.z[0]) + std::fabs(hull.z[1]) > .1, "The slope left no bend");
    }
    float still = 0;
    for (const float z : hull.z) still += std::fabs(z);
    CHECK(still < .04f && about(hull.push[1], -.1, .03), "Twelve seconds on a slope still bend the water");
    float world[16] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 100, 20, 70, 1};
    CHECK(ways.Tick(world, 1, now += 1, &hull), "A hull has no way");
    earlier = hull;
    CHECK(ways.Tick(world, 1, now += 1, &hull) && hull.age == earlier.age, "Water bends on in a paused replay");
    const wet_age::PackedWay packed = wet_age::Pack({{-.25f, .5f}, .25f, {.1f, -.1f, 0, 0, 0, 0, 0, 9}, {0, 0, 0, 0, -.005f}});
    const uint32_t words[6] = {0x2000F000, 7717u << 16 | 0x4000, 0xEC14, 0x7F000000, 0, 0xFF};
    CHECK(!memcmp(packed.words, words, sizeof(words)), "The packed tilt");
    clock = {};
    CHECK(!clock.Tick(0, .5f, now) && !clock.Tilt(), "A tank of unknown age has a tilt");
    clock.Tick(.3f, .3f, now);
    *clock.Tilt() = packed;
    clock.Tick(.6f, .6f, now);
    CHECK(!clock.Tilt()->words[1], "A tank got the tilt of another one");
    clock.Tick(.3f, .3f, now);
    CHECK(clock.Tilt()->words[1] == words[1], "The turret did not get the tilt of its hull");
    world[5] = 0;
    CHECK(!ways.Tick(world, 1, now, &hull), "A matrix without up got a way");

    uint8_t code[96] = {};
    const uint32_t chunk[] = {1, 36, 36, 1824, 1756, 16, 1188, 1192, 1196, 1324, 1592, 1596};
    memcpy(code, "DXBC", 4);
    memcpy(code + 28, chunk, 8);
    memcpy(code + 36, "WGWA", 4);
    memcpy(code + 40, chunk + 2, 40);
    wet_age::Place place;
    CHECK(wet_age::FindPlace(code, 80, &place) && place.size == 1824 && place.offset == 1756 && place.world == 16 && place.way[5] == 1596, "The chunk was not read");
    CHECK(!wet_age::FindPlace(code, 78, &place) && !wet_age::FindPlace(code, 20, &place), "A cut chunk was read");
    std::printf("[PASS] wet tanks: time since the water, and how they tilted\n");
    return 0;
}

int CheckTrackMud(PFN_D3D11CreateDevice pCreateDevice, PFN_D3DCompile pD3DCompile, int expected) {
    MudRig rig;
    wchar_t shmName[64] = {};
    std::swprintf(shmName, 64, L"Local\\WotGimTrackMudTest_%lu", GetCurrentProcessId());
    SetEnvironmentVariableW(L"WOTGIM_TRACK_MUD_SHM", shmName);
    const D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
    CHECK_HR(pCreateDevice(TestAdapter(), kDriver, nullptr, 0, &level, 1, D3D11_SDK_VERSION, &rig.device, nullptr, &rig.ctx),
             "D3D11CreateDevice(WARP) failed");
    // Binds shaders until the proxy's log ends with this status. The log is written at LogLevel=0 too.
    const auto status = [&](const char* expect, uint32_t ageMs, uint32_t session, ID3D11VertexShader* shader, uint32_t version = 2, bool active = true) {
        const std::string want = std::string("Track mud status: ") + expect;
        std::string last;
        const DWORD from = GetTickCount();
        while (GetTickCount() - from < 9000) {
            if (rig.shm) {
                MudPublish(rig, 0, session, ageMs);
                reinterpret_cast<uint32_t*>(rig.shm)[1] = version;
                reinterpret_cast<uint32_t*>(rig.shm)[6] = active;
            }
            for (int i = 0; i < 64; ++i) rig.ctx->VSSetShader(shader, nullptr, 0);
            last = MudLastStatus();
            if (last == want) {
                // The mod may have been missing for a while already. The rest starts here and has to last.
                if (!std::strcmp(expect, "no-mod") || !std::strcmp(expect, "no-textures") || GetTickCount() - from > 4000) return true;
                std::printf("'%s' was logged too early\n", expect);
                return false;
            }
            Sleep(50);
        }
        std::printf("Expected '%s', the log ends with '%s'\n", want.c_str(), last.c_str());
        return false;
    };
    const auto share = [&] {
        rig.mapping = CreateFileMappingW(INVALID_HANDLE_VALUE, nullptr, PAGE_READWRITE, 0, 3920, shmName);
        if (rig.mapping) rig.shm = static_cast<uint8_t*>(MapViewOfFile(rig.mapping, FILE_MAP_WRITE, 0, 0, 3920));
        return rig.shm != nullptr;
    };
    if (expected == 3) {
        CHECK(share(), "Shared memory failed");
        CHECK(status("no-shader", 0, 1, nullptr), "The log does not tell that no track shader was found");
        std::printf("[PASS] track mud: the log names unknown track shaders\n");
        return 0;
    }

    const char* common =
        "cbuffer PerFrame : register(b1) { float4 f0[3]; float4 g_TAAParams; float4 g_reprojectionMat[4]; float4 f1[63]; };\n"
        "cbuffer PerView : register(b2) { float4 v0[24]; float4 g_jitteredViewProjMat[4]; float4 v1[46]; };\n"
        "struct Out { float4 pos : SV_Position; float2 dirt : DIRT; };\n"
        "Out Finish(float3 w) { Out o; o.pos = w.x * g_jitteredViewProjMat[0] + w.y * g_jitteredViewProjMat[1] + w.z * g_jitteredViewProjMat[2]\n"
        "    + g_jitteredViewProjMat[3] + float4(g_TAAParams.xy, 0, 0); o.dirt = g_dirtWetParams.xy; return o; }\n";
    const char* own[2] = {
        "float4 a0; float4 g_world[4]; float4 g_prevWorld[4]; float4 p0[89]; float3 p1; float g_enableDissolve; float4 p2[8];\n"
        "float4 g_dirtWetParams; float4 p3[9]; float4 g_physicalTracksPlaneOffset;\n%s"
        "Out main(float3 p : POSITION, float3 dir : TEXCOORD7, float3 centre : TEXCOORD8) {\n"
        "    float2 t = dir.xy / length(dir.xy);\n"
        "    float3 q = float3(p.x + g_physicalTracksPlaneOffset.x, -t.x * p.y - t.y * p.z + centre.y, t.y * p.y - t.x * p.z + centre.x);\n"
        "    return Finish(q.x * g_world[0].xyz + q.y * g_world[1].xyz + q.z * g_world[2].xyz + g_world[3].xyz);\n}\n",
        "float4 a0; float g_prevWorldOffset; float4 p0[24]; float3 p1; float g_enableDissolve; float4 p2[8];\n"
        "float4 g_dirtWetParams; float4 p3[6];\ncbuffer Bones : register(b3) { float4 g_bones[768]; };\n%s"
        "Out main(float3 p : POSITION, uint4 bone : BLENDINDICES) {\n"
        "    float4 q = float4(p, 1); uint b = bone.x;\n"
        "    return Finish(float3(dot(g_bones[b], q), dot(g_bones[b + 1], q), dot(g_bones[b + 2], q)) + g_prevWorldOffset * 0);\n}\n"};
    const D3D11_INPUT_ELEMENT_DESC elements[2][3] = {
        {{"POSITION", 0, DXGI_FORMAT_R32G32B32_FLOAT, 0, 0, D3D11_INPUT_PER_VERTEX_DATA, 0},
         {"TEXCOORD", 7, DXGI_FORMAT_R32G32B32_FLOAT, 9, 0, D3D11_INPUT_PER_INSTANCE_DATA, 1},
         {"TEXCOORD", 8, DXGI_FORMAT_R32G32B32_FLOAT, 9, 12, D3D11_INPUT_PER_INSTANCE_DATA, 1}},
        {{"POSITION", 0, DXGI_FORMAT_R32G32B32_FLOAT, 0, 0, D3D11_INPUT_PER_VERTEX_DATA, 0},
         {"BLENDINDICES", 0, DXGI_FORMAT_R8G8B8A8_UINT, 0, 24, D3D11_INPUT_PER_VERTEX_DATA, 0}}};
    ID3DBlob* blob = nullptr;
    for (int i = 0; i < 2; ++i) {
        char source[4096];
        std::snprintf(source, sizeof(source), own[i], common);
        CHECK_HR(pD3DCompile(source, std::strlen(source), "vs", nullptr, nullptr, "main", "vs_5_0", 0, 0, &blob, nullptr), "D3DCompile(vs) failed");
        const HRESULT made = rig.device->CreateVertexShader(blob->GetBufferPointer(), blob->GetBufferSize(), nullptr, &rig.vs[i]);
        const HRESULT laid = rig.device->CreateInputLayout(elements[i], i ? 2 : 3, blob->GetBufferPointer(), blob->GetBufferSize(), &rig.layout[i]);
        SafeRelease(blob);
        CHECK_HR(made, "VS failed");
        CHECK_HR(laid, "Input layout failed");
    }
    const char* psSource =
        "struct Out { float4 a : SV_Target0, b : SV_Target1, c : SV_Target2; };\n"
        "Out main(float4 pos : SV_Position, float2 dirt : DIRT) { Out o; o.a = float4(dirt, 1, 1); o.b = 0; o.c = float4(1, 0, 1, 1); return o; }";
    CHECK_HR(pD3DCompile(psSource, std::strlen(psSource), "ps", nullptr, nullptr, "main", "ps_5_0", 0, 0, &blob, nullptr), "D3DCompile(ps) failed");
    const HRESULT made = rig.device->CreatePixelShader(blob->GetBufferPointer(), blob->GetBufferSize(), nullptr, &rig.ps);
    SafeRelease(blob);
    CHECK_HR(made, "PS failed");

    MudVertices parts[2] = {{{}, {}, 32}, {{}, {}, 40}};
    const float plate[2][3] = {{-.25f, -.02f, -.075f}, {.25f, .01f, .075f}}, bar[2][3] = {{-.25f, .01f, -.015f}, {.25f, .05f, .015f}};
    parts[0].Box(plate[0], plate[1]);
    parts[0].Box(bar[0], bar[1]);
    for (int i = 0; i < 4; ++i) parts[1].Wheel(i & 1 ? 1.f : -1.f, .35f, i & 2 ? .5f : -.5f, static_cast<uint8_t>(i * 3));
    const auto buffer = [&](UINT bind, const void* data, size_t bytes, ID3D11Buffer** out) {
        D3D11_BUFFER_DESC desc = {static_cast<UINT>(bytes), data ? D3D11_USAGE_DEFAULT : D3D11_USAGE_DYNAMIC, bind,
                                  data ? 0u : static_cast<UINT>(D3D11_CPU_ACCESS_WRITE), 0, 0};
        const D3D11_SUBRESOURCE_DATA init = {data, 0, 0};
        return rig.device->CreateBuffer(&desc, data ? &init : nullptr, out);
    };
    const char* skirtSource =
        "cbuffer Place : register(b0) { float4 place; };\n"
        "cbuffer PerView : register(b2) { float4 v0[24]; float4 m[4]; };\n"
        "float4 vs(uint id : SV_VertexID) : SV_Position {\n"
        "    float2 c = float2(id == 1 || id == 2 || id == 4 ? 1 : -1, id == 2 || id == 4 || id == 5 ? 1 : -1) * 30;\n"
        "    float3 p = place.xyz + (place.w ? float3(c.x, 0, c.y) : float3(0, c.x, c.y)); return p.x * m[0] + p.y * m[1] + p.z * m[2] + m[3]; }\n"
        "void ps(out float4 a : SV_Target0, out float4 b : SV_Target1, out float4 c : SV_Target2) { a = float4(0, 0, 0, 1); b = 0; c = float4(0, 1, 1, 1); }\n";
    CHECK_HR(pD3DCompile(skirtSource, std::strlen(skirtSource), "skirt", nullptr, nullptr, "vs", "vs_5_0", 0, 0, &blob, nullptr), "D3DCompile(skirt vs) failed");
    const HRESULT skirtVs = rig.device->CreateVertexShader(blob->GetBufferPointer(), blob->GetBufferSize(), nullptr, &rig.skirtVs);
    SafeRelease(blob);
    CHECK_HR(pD3DCompile(skirtSource, std::strlen(skirtSource), "skirt", nullptr, nullptr, "ps", "ps_5_0", 0, 0, &blob, nullptr), "D3DCompile(skirt ps) failed");
    const HRESULT skirtPs = rig.device->CreatePixelShader(blob->GetBufferPointer(), blob->GetBufferSize(), nullptr, &rig.skirtPs);
    SafeRelease(blob);
    CHECK(SUCCEEDED(skirtVs) && SUCCEEDED(skirtPs), "Skirt shaders failed");
    CHECK_HR(buffer(D3D11_BIND_CONSTANT_BUFFER, nullptr, 16, &rig.skirtPlace), "Skirt constants failed");
    if (expected == 1 && CheckMudOverhang(parts[0], parts[1])) return 1;
    for (int i = 0; i < 2; ++i) {
        rig.count[i] = static_cast<UINT>(parts[i].indices.size());
        CHECK_HR(buffer(D3D11_BIND_VERTEX_BUFFER, parts[i].data.data(), parts[i].data.size(), &rig.vb[i]), "Vertex buffer failed");
        CHECK_HR(buffer(D3D11_BIND_INDEX_BUFFER, parts[i].indices.data(), parts[i].indices.size() * 2, &rig.ib[i]), "Index buffer failed");
        CHECK_HR(buffer(D3D11_BIND_CONSTANT_BUFFER, nullptr, i ? 672 : 1888, &rig.globals[i]), "Globals failed");
    }
    CHECK_HR(buffer(D3D11_BIND_VERTEX_BUFFER, nullptr, kMudLinks * 36, &rig.instances), "Instance buffer failed");
    CHECK_HR(buffer(D3D11_BIND_CONSTANT_BUFFER, nullptr, 1136, &rig.frame), "PerFrame failed");
    CHECK_HR(buffer(D3D11_BIND_CONSTANT_BUFFER, nullptr, 1184, &rig.view), "PerView failed");
    CHECK_HR(buffer(D3D11_BIND_CONSTANT_BUFFER, nullptr, 12288, &rig.bones), "Bones failed");
    D3D11_RASTERIZER_DESC rd = {};
    rd.FillMode = D3D11_FILL_SOLID;
    rd.CullMode = D3D11_CULL_NONE;
    rd.DepthClipEnable = TRUE;
    CHECK_HR(rig.device->CreateRasterizerState(&rd, &rig.raster), "Rasterizer state failed");
    const CD3D11_BLEND_DESC opaque(D3D11_DEFAULT);
    CHECK_HR(rig.device->CreateBlendState(&opaque, &rig.blend), "Blend state failed");
    D3D11_TEXTURE2D_DESC td = {kMudSize, kMudSize, 1, 1, DXGI_FORMAT_R8G8B8A8_UNORM, {1, 0}, D3D11_USAGE_DEFAULT, D3D11_BIND_RENDER_TARGET, 0, 0};
    for (int i = 0; i < 3; ++i) {
        CHECK_HR(rig.device->CreateTexture2D(&td, nullptr, &rig.target[i]), "Target failed");
        CHECK_HR(rig.device->CreateRenderTargetView(rig.target[i], nullptr, &rig.rtv[i]), "Target view failed");
    }
    td.Format = DXGI_FORMAT_D32_FLOAT;
    td.BindFlags = D3D11_BIND_DEPTH_STENCIL;
    CHECK_HR(rig.device->CreateTexture2D(&td, nullptr, &rig.depth), "Depth failed");
    CHECK_HR(rig.device->CreateDepthStencilView(rig.depth, nullptr, &rig.dsv), "Depth view failed");
    td.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
    td.Usage = D3D11_USAGE_STAGING;
    td.BindFlags = 0;
    td.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    CHECK_HR(rig.device->CreateTexture2D(&td, nullptr, &rig.staging), "Staging failed");
    if (expected >= 4) {  // 4: motion blur off, 5: on, 6: on, with mud
        CHECK(expected != 6 || share(), "Shared memory failed");
        return CheckTrackBlur(rig, pD3DCompile, expected > 4);
    }

    MudPicture now[2];
    const auto draw = [&](bool dissolve = false, bool colourPass = true) {
        const int links = MudDraw(rig, false, dissolve, colourPass, now[0]);
        return links ? links : MudDraw(rig, true, dissolve, colourPass, now[1]);
    };
    const auto stock = [&] { return now[0].clumps == 0 && now[1].clumps == 0 && now[0].dirt == 1 && now[1].dirt == 1; };
    if (draw()) return 1;
    CHECK(stock(), "Without the mod's data the picture changed");
    CHECK(MudLastStatus() == (expected ? "Track mud status: started" : ""), "Wrong first status in the log");
    if (expected) CHECK(status("no-mod", 0, 1, nullptr), "The log does not tell that the mod is missing");

    CHECK(share(), "Shared memory failed");
    if (expected) {
        CHECK(status("wrong-data", 0, 1, nullptr, 1), "The log does not tell that the mod is another version");
        CHECK(status("waiting", 0, 1, nullptr, 2, false), "The log does not tell that it waits for a battle");
        CHECK(status("stale", 60000, 1, nullptr), "The log does not tell that the data is old");
        CHECK(status("no-draw", 0, 2, nullptr), "The log does not tell that no track was drawn");
        CHECK(status("no-tank", 0, 3, rig.vs[0]), "The log does not tell that no tank was found");
    }
    MudPublish(rig, 1, 1, 0, 0, false);
    Sleep(1100);  // the proxy looks for the memory once a second
    if (draw()) return 1;
    CHECK(stock(), "Data from outside a battle changed the picture");

    // Clean tracks: the game's own dirt goes away, and nothing is drawn even once the clumps are built.
    DWORD start = GetTickCount();
    do {
        MudPublish(rig, 0, 1);
        if (draw()) return 1;
        CHECK(now[0].clumps == 0 && now[1].clumps == 0, "Clean tracks carry clumps");
        Sleep(5);
    } while (GetTickCount() - start < (expected == 1 ? 4500u : 1500u));
    if (expected != 1) {
        MudPublish(rig, 1, 1);
        if (draw()) return 1;
        CHECK(expected ? status("no-textures", 0, 1, nullptr) : MudLastStatus().empty(), "Wrong last status in the log");
        CHECK(stock(), expected ? "Without ground textures the picture changed" : "The option is off but the picture changed");
        std::printf("[PASS] track mud: the game's picture stays (%s)\n", expected ? "no ground textures" : "option off");
        return 0;
    }
    CHECK(now[0].dirt == 0 && now[1].dirt == 0, "Clean tracks kept the game's dirt");
    CHECK(MudLastStatus() != "Track mud status: drawing", "The log claims a drawing on clean tracks");
    start = GetTickCount();
    while (MudLastStatus() != "Track mud status: clean" && GetTickCount() - start < 15000) {
        MudPublish(rig, 0, 1);
        if (draw()) return 1;
        Sleep(20);
    }
    CHECK(MudLastStatus() == "Track mud status: clean", "The log does not tell that the tracks are clean");

    start = GetTickCount();
    do {
        MudPublish(rig, 1, 1);
        if (draw()) return 1;
        Sleep(20);
    } while ((now[0].clumps < 500 || now[1].clumps < 200) && GetTickCount() - start < 20000);
    Sleep(1600);  // fully grown
    MudPublish(rig, 1, 1);
    if (draw()) return 1;
    std::printf("Track mud: %d of %d track pixels and %d of %d wheel pixels covered\n", now[0].clumps, now[0].clumps + now[0].stock,
                now[1].clumps, now[1].clumps + now[1].stock);
    CHECK(now[0].clumps > 500 && now[1].clumps > 200, "No clumps were drawn");
    CHECK(MudLastStatus() == "Track mud status: drawing", "The log does not tell that mud is drawn");
    CHECK(now[0].dirt == 1 && now[1].dirt == 1, "Dirty tracks lost the game's dirt");
    const int full = now[0].clumps;
    std::printf("Track mud: %d of %d link and %d of %d wheel pixels fade at full amount\n", now[0].faded, now[0].clumps, now[1].faded, now[1].clumps);
    for (const MudPicture& picture : now) CHECK(picture.faded < picture.clumps / 2, "Thick mud is see-through");
    if (CheckMudSkirt(rig) || CheckMudVelocity(rig)) return 1;

    Sleep(40);  // ticks last up to 16 ms
    MudPublish(rig, .4f, 1);
    if (draw()) return 1;
    CHECK(now[0].clumps < full && now[0].clumps > 0, "Less mud did not draw less");
    std::printf("Track mud: %d of %d link and %d of %d wheel pixels fade into the metal\n", now[0].faded, now[0].clumps, now[1].faded, now[1].clumps);
    for (const MudPicture& picture : now) {
        const float faded = static_cast<float>(picture.rim[1]) / std::max(picture.faded, 1), solid = static_cast<float>(picture.rim[0]) / std::max(picture.clumps - picture.faded, 1);
        std::printf("Track mud: %.0f %% of the faded and %.0f %% of the solid pixels lie beside the metal\n", faded * 100, solid * 100);
        CHECK(picture.faded > picture.clumps / 50 && faded > solid * 1.5f, "Clumps do not fade out where they meet the metal");
    }
    CHECK(std::fabs(now[0].dirt - .4f) < .01f && std::fabs(now[1].dirt - .4f) < .01f, "The game's dirt does not follow the amount");
    if (draw(true)) return 1;
    CHECK(now[0].clumps == 0 && now[1].clumps == 0, "A dissolving tank kept its clumps");
    if (draw(false, false)) return 1;
    CHECK(now[0].clumps == 0 && now[1].clumps == 0, "Clumps were drawn outside the colour pass");

    if (CheckMudOrder(rig)) return 1;
    MudPublish(rig, .4f, 1);
    if (draw()) return 1;
    CHECK(now[0].clumps > 0 && now[1].clumps > 0, "The clumps did not come back after unusual writes");

    // Each side shows the ground it picked up. The wheels are seen from the right, where little of the left ones shows.
    Sleep(40);  // ticks last up to 16 ms, and the proxy reads the mod's data once per tick
    if (draw()) return 1;
    const MudPicture soil[2] = {now[0], now[1]};
    int changed[2][2] = {};
    for (int side = 0; side < 2; ++side) {
        rig.mix[side][0] = 0;
        rig.mix[side][4] = 1;  // snow
        MudPublish(rig, .4f, 1);
        Sleep(40);
        if (draw()) return 1;
        CHECK(now[0].clumps == soil[0].clumps && now[1].clumps == soil[1].clumps, "Another ground changed the shape of the clumps");
        for (int k = 0; k < 2; ++k) now[k].Shared(soil[k], changed[side][k]);
        rig.mix[side][0] = 1;
        rig.mix[side][4] = 0;
    }
    std::printf("Track mud: snow instead of soil on the left changes %d link and %d wheel pixels, on the right %d and %d\n",
                changed[0][0], changed[0][1], changed[1][0], changed[1][1]);
    CHECK((changed[0][0] > 1000) != (changed[1][0] > 1000) && changed[1][1] > soil[1].clumps / 2 && changed[0][1] * 5 < changed[1][1], "Clumps do not show the ground of their own side");
    MudPicture grounds[5];
    for (int ground = 0; ground < 5; ++ground) {
        for (auto& mix : rig.mix) std::fill_n(mix, 5, 0.f), mix[ground] = 1;
        MudPublish(rig, .4f, 1);
        Sleep(40);
        if (draw()) return 1;
        grounds[ground] = now[0];
        for (int other = 0; other < ground; ++other) {
            int different = 0;
            now[0].Shared(grounds[other], different);
            std::printf("Track mud: ground %d looks different from ground %d in %d of %d link pixels\n", ground, other, different, now[0].clumps);
            CHECK(different * 4 > now[0].clumps, "Two grounds look the same");
        }
    }
    // Swapped grounds would still all differ, so check which is which: sand is the reddest, then soil, grass, stones and snow.
    const float redness[5] = {grounds[2].Redness(), grounds[0].Redness(), grounds[1].Redness(), grounds[3].Redness(), grounds[4].Redness()};
    std::printf("Track mud: red minus green of sand %.2f, soil %.2f, grass %.2f, stones %.2f, snow %.2f\n", redness[0], redness[1], redness[2], redness[3], redness[4]);
    for (int i = 1; i < 5; ++i) CHECK(redness[i - 1] > redness[i] + .3f, "The grounds are mixed up");
    int fewer = 0;
    for (float stones : {.25f, .5f, .75f, 1.f}) {
        for (auto& mix : rig.mix) std::fill_n(mix, 5, 0.f), mix[2] = 1 - stones, mix[3] = stones;
        MudPublish(rig, .4f, 1);
        Sleep(40);
        if (draw()) return 1;
        int different = 0;
        now[0].Shared(grounds[2], different);
        std::printf("Track mud: %.0f %% stones in sand change %d of %d link pixels\n", stones * 100, different, now[0].clumps);
        CHECK(different - fewer > now[0].clumps / 20, "More stones in the sand do not show");
        fewer = different;
    }
    for (auto& mix : rig.mix) std::fill_n(mix, 5, 0.f), mix[0] = 1;

    // The tank drives over its track: links on the ground keep their place in the world, and so must their mud.
    // The camera follows the tank and then looks from `eye` links ahead of the start.
    const auto drive = [&](std::initializer_list<float> links, float eye) {
        for (float to : links) {
            rig.driven = rig.eye = to * kMudPitch;
            MudPublish(rig, .6f, 1);  // leaves enough of the bare track in sight
            if (draw()) return false;
        }
        rig.eye = eye * kMudPitch;
        Sleep(40);  // the proxy reads the tank's place, and with it the level of detail, once per tick
        return !draw();
    };
    Sleep(40);  // ticks last up to 16 ms
    CHECK(drive({0}, 0), "Drawing failed");
    const MudPicture before = now[0];
    int moved = 0, back = 0, turned = 0, other = 0;
    CHECK(drive({.4f, .9f, 1.3f, 3}, 0), "Drawing failed");
    const int movedShared = now[0].Shared(before, moved);
    CHECK(drive({2.2f, .8f, 0}, 0), "Drawing failed");
    const int backShared = now[0].Shared(before, back);
    // Several links per frame, once around: every link is back in its place with its own mud.
    CHECK(drive({2.6f, 5.3f, 7.7f, kMudLinks}, kMudLinks), "Drawing failed");
    const int turnedShared = now[0].Shared(before, turned);
    // One link further, every place shows its neighbour's mud. This is how much a wrong link differs.
    CHECK(drive({kMudLinks + 1}, kMudLinks + 1), "Drawing failed");
    const int otherShared = now[0].Shared(before, other);
    std::printf("Track mud: %d of %d pixels differ after 3 links forward, %d of %d back again, %d of %d after a full turn, %d of %d on wrong links\n",
                moved, movedShared, back, backShared, turned, turnedShared, other, otherShared);
    CHECK(movedShared > 5000 && backShared > 5000 && turnedShared > 5000 && otherShared > 5000, "Too little of the track to compare");
    CHECK(other * 10 > otherShared, "All links carry the same mud, so this test proves nothing");
    CHECK(moved * 5 < other, "The mud does not move with the track");
    CHECK(back * 100 < backShared, "The mud does not move back with the track");
    CHECK(turned * 100 < turnedShared, "The mud left its links during a full turn");
    rig.driven = rig.eye = 0;

    // A paused replay stops the mod. The mud stays, right after a fast tank's last position and for good.
    for (uint32_t age : {390u, 5000u, 3600000u}) {
        MudPublish(rig, 1, 1, age, 20);
        Sleep(40);  // ticks last up to 16 ms
        if (draw()) return 1;
        CHECK(now[0].clumps > full * 9 / 10 && now[1].clumps > 200, "The mud vanished in a pause");
    }
    // The pause can come at any time after the mod's last word: the tank stands somewhere along its way, here 5 m
    // from both ends. Its clumps may be coarser, as the distance is measured from its last known place.
    MudPublish(rig, 1, 1, 5000, 50);
    Sleep(40);  // ticks last up to 16 ms
    rig.driven = rig.eye = 5;
    if (MudDraw(rig, false, false, true, now[0])) return 1;
    std::printf("Track mud: %d track pixels covered on a tank that drove on\n", now[0].clumps);
    CHECK(now[0].clumps > full / 2, "The mud lost a tank that drove on after the mod's last data");
    rig.driven = rig.eye = 0;

    MudPublish(rig, 1, 1, 0, 0, false);
    Sleep(40);  // ticks last up to 16 ms
    if (draw()) return 1;
    CHECK(stock(), "The picture did not return to the game's own after the battle");

    // A new battle starts over. Leaving right then must not hang or crash while meshes are being built.
    MudPublish(rig, 1, 2);
    Sleep(40);  // ticks last up to 16 ms
    if (draw()) return 1;
    CHECK(now[0].clumps == 0 && now[1].clumps == 0, "Clumps survived into the next battle");
    for (int i = 0; i < 20; ++i) {
        MudPublish(rig, 1, 2);
        if (draw()) return 1;
        Sleep(5);
    }
    // And it logs from the start again.
    start = GetTickCount();
    do {
        MudPublish(rig, 0, 3);
        if (draw()) return 1;
        Sleep(20);
    } while (MudLastStatus() != "Track mud status: clean" && GetTickCount() - start < 15000);
    CHECK(MudLastStatus() == "Track mud status: clean", "The log does not follow the next battle");
    std::printf("[PASS] track mud: clumps follow the mod's data, the game's state is restored\n");
    return 0;
}

// mode 0 = OwnTankSSS=0 and 1 = OwnTankSSS=1: probes of every mode of the pass. 2 = as 1, but replay frames of random
// tanks over sloping ground under many suns, every pixel of which goes to result.bin, for build_proxy.py to compare the
// main shaders with one brand's (--vendor).
int CheckOwnTankSss(PFN_D3D11CreateDevice pCreateDevice, PFN_D3DCompile pD3DCompile, int mode) {
    const bool enabled = mode != 0;
    wchar_t shmName[64]{};
    std::swprintf(shmName, 64, L"Local\\WotGimOwnTankTest_%lu", GetCurrentProcessId());
    SetEnvironmentVariableW(L"WOTGIM_OWN_TANK_SHM", shmName);

    SssRig rig;
    const D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_11_0;
    CHECK_HR(pCreateDevice(TestAdapter(), kDriver, nullptr, 0, &level, 1, D3D11_SDK_VERSION, &rig.device,
                           nullptr, &rig.ctx), "D3D11CreateDevice(WARP) failed");
    ID3D11Device* device = rig.device;

    const char* vsSrc =
        "float4 main(uint id : SV_VertexID) : SV_Position {\n"
        "    float2 uv = float2((id << 1) & 2, id & 2);\n"
        "    return float4(uv * float2(2.0, -2.0) + float2(-1.0, 1.0), 0.0, 1.0);\n"
        "}\n";
    const char* psSrc = "float4 main() : SV_Target { return float4(0.0, 128.0 / 255.0, 0.25, 1.0); }";
    ID3DBlob* blob = nullptr;
    CHECK_HR(pD3DCompile(vsSrc, std::strlen(vsSrc), "vs", nullptr, nullptr, "main", "vs_5_0", 0, 0, &blob, nullptr),
             "D3DCompile(vs) failed");
    CHECK_HR(device->CreateVertexShader(blob->GetBufferPointer(), blob->GetBufferSize(), nullptr, &rig.vs), "VS failed");
    SafeRelease(blob);
    CHECK_HR(pD3DCompile(psSrc, std::strlen(psSrc), "ps", nullptr, nullptr, "main", "ps_5_0", 0, 0, &blob, nullptr),
             "D3DCompile(ps) failed");
    CHECK_HR(device->CreatePixelShader(blob->GetBufferPointer(), blob->GetBufferSize(), nullptr, &rig.stockPs),
             "PS failed");
    SafeRelease(blob);

    // Scene: own tank (inside the OBB), enemy tank (outside it), non-tank and back-facing receivers inside it.
    const SssPatch patches[4] = {
        {200, 100, 5, -1.0f},  // A: own tank, lit, occluded
        {440, 100, 5, -1.0f},  // B: tank outside the OBB (world X ~ +1.9 m)
        {200, 140, 0, -1.0f},  // C: non-tank receiver inside the OBB
        {200, 60, 5, 1.0f},    // D: own tank facing away from the sun
    };
    const int probes[5][2] = {{200, 110}, {440, 110}, {200, 150}, {200, 70}, {235, 110}};
    uint32_t* gb0 = static_cast<uint32_t*>(std::malloc(kSssW * kSssH * 4));
    uint32_t* gb1 = static_cast<uint32_t*>(std::malloc(kSssW * kSssH * 4));
    float* hizData = static_cast<float*>(std::malloc(kSssW * kSssH * 4));
    CHECK(gb0 && gb1 && hizData, "Out of memory");
    FillSssScene(gb0, gb1, hizData, patches, 4);

    D3D11_TEXTURE2D_DESC desc{};
    desc.Width = kSssW;
    desc.Height = kSssH;
    desc.MipLevels = desc.ArraySize = 1;
    desc.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
    desc.SampleDesc.Count = 1;
    desc.Usage = D3D11_USAGE_DEFAULT;
    desc.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
    for (int i = 0; i < 4; ++i) {
        CHECK_HR(device->CreateTexture2D(&desc, nullptr, &rig.gb[i]), "G-buffer texture failed");
        CHECK_HR(device->CreateRenderTargetView(rig.gb[i], nullptr, &rig.gbRtv[i]), "G-buffer RTV failed");
    }
    rig.ctx->UpdateSubresource(rig.gb[0], 0, nullptr, gb0, kSssW * 4, 0);
    rig.ctx->UpdateSubresource(rig.gb[1], 0, nullptr, gb1, kSssW * 4, 0);
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &rig.target), "Shadow mask texture failed");
    CHECK_HR(device->CreateRenderTargetView(rig.target, nullptr, &rig.targetRtv), "Shadow mask RTV failed");
    desc.BindFlags = 0;
    desc.Usage = D3D11_USAGE_STAGING;
    desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &rig.staging), "Staging failed");

    desc.Format = DXGI_FORMAT_R32_FLOAT;
    desc.Usage = D3D11_USAGE_DEFAULT;
    desc.BindFlags = D3D11_BIND_SHADER_RESOURCE;
    desc.CPUAccessFlags = 0;
    CHECK_HR(device->CreateTexture2D(&desc, nullptr, &rig.hizTex), "Hi-Z texture failed");
    CHECK_HR(device->CreateShaderResourceView(rig.hizTex, nullptr, &rig.hiz), "Hi-Z SRV failed");
    rig.ctx->UpdateSubresource(rig.hizTex, 0, nullptr, hizData, kSssW * 4, 0);
    std::free(gb0);
    std::free(gb1);
    std::free(hizData);

    D3D11_TEXTURE2D_DESC atlasDesc{};
    atlasDesc.Width = 2048;
    atlasDesc.Height = 3072;
    atlasDesc.MipLevels = atlasDesc.ArraySize = 1;
    atlasDesc.Format = DXGI_FORMAT_R16_TYPELESS;
    atlasDesc.SampleDesc.Count = 1;
    atlasDesc.Usage = D3D11_USAGE_DEFAULT;
    atlasDesc.BindFlags = D3D11_BIND_DEPTH_STENCIL | D3D11_BIND_SHADER_RESOURCE;
    CHECK_HR(device->CreateTexture2D(&atlasDesc, nullptr, &rig.atlasTex), "Dynamic atlas failed");
    D3D11_SHADER_RESOURCE_VIEW_DESC atlasSrv{};
    atlasSrv.Format = DXGI_FORMAT_R16_UNORM;
    atlasSrv.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
    atlasSrv.Texture2D.MipLevels = 1;
    CHECK_HR(device->CreateShaderResourceView(rig.atlasTex, &atlasSrv, &rig.atlas), "Dynamic atlas SRV failed");

    // PerFrame (c37 = direction from the sun) and PerView (identity view, 90 degree projection).
    float frame[38][4]{};
    frame[8][0] = frame[8][1] = 1.0f;  // DRR at full resolution
    frame[37][0] = 1.0f;               // sunlight travels +X: the sun is toward -X
    float view[71][4]{};
    for (int r = 0; r < 4; ++r) {
        view[r][r] = 1.0f;      // g_viewMat
        view[4 + r][r] = 1.0f;  // g_invViewMat
    }
    view[28][0] = 1.0f;
    view[29][1] = static_cast<float>(kSssW) / static_cast<float>(kSssH);
    view[30][2] = 1.0f;
    view[30][3] = 1.0f;
    view[31][2] = -0.1f;
    view[70][0] = kSssFar;
    D3D11_BUFFER_DESC cbDesc{};
    cbDesc.Usage = D3D11_USAGE_DEFAULT;
    cbDesc.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
    D3D11_SUBRESOURCE_DATA init{};
    cbDesc.ByteWidth = sizeof(frame);
    init.pSysMem = frame;
    CHECK_HR(device->CreateBuffer(&cbDesc, &init, &rig.perFrame), "PerFrame buffer failed");
    cbDesc.ByteWidth = sizeof(view);
    init.pSysMem = view;
    CHECK_HR(device->CreateBuffer(&cbDesc, &init, &rig.perView), "PerView buffer failed");

    uint32_t px[5]{};
    auto lit = [](uint32_t t) { return SssRed(t) == 0; };
    auto shadowed = [](uint32_t t) { return SssRed(t) >= 200; };
    auto keptGb = [](uint32_t t) { return ((t >> 8) & 0xffu) == 128u && (t & 0xffu) == 64u && (t >> 24) == 255u; };

    if (!enabled) {
        CHECK(RunSssFrame(rig, SssEnd::TargetChange, probes, 5, px), "Read failed");
        CHECK(lit(px[0]) && lit(px[1]) && keptGb(px[0]), "OwnTankSSS=0 still drew the pass");
        std::printf("[PASS] own-tank SSS: OwnTankSSS=0 leaves the shadow mask untouched\n");
        return 0;
    }

    // (f) No shared memory: close-range fallback shades every lit, occluded tank pixel.
    CHECK(RunSssFrame(rig, SssEnd::TargetChange, probes, 5, px), "Read failed");
    CHECK(shadowed(px[0]), "Fallback: occluded own-tank pixel not darkened");
    CHECK(shadowed(px[1]), "Fallback: occluded close tank pixel not darkened");
    CHECK(lit(px[2]), "Fallback: non-tank pixel darkened");
    CHECK(lit(px[3]), "Fallback: back-facing tank pixel darkened");
    CHECK(lit(px[4]), "Fallback: unoccluded tank pixel darkened");
    for (int i = 0; i < 5; ++i) {
        CHECK(keptGb(px[i]), "Pass changed G, B or A of the shadow mask");
    }
    CHECK(RunSssFrame(rig, SssEnd::PlainDraw, probes, 5, px), "Read failed");
    CHECK(shadowed(px[0]) && lit(px[4]), "Pass did not run when the dynamic-shadow run ended with a draw");

    // The proxy restored the game's state after the pass.
    ID3D11PixelShader* gotPs = nullptr;
    ID3D11ShaderResourceView* gotSrv = nullptr;
    ID3D11Buffer* gotCb = nullptr;
    rig.ctx->PSGetShader(&gotPs, nullptr, nullptr);
    rig.ctx->PSGetShaderResources(0, 1, &gotSrv);
    rig.ctx->PSGetConstantBuffers(2, 1, &gotCb);
    CHECK(gotPs == rig.stockPs && gotSrv == rig.hiz && gotCb == rig.perView, "Pass did not restore PS state");
    SafeRelease(gotPs);
    SafeRelease(gotSrv);
    SafeRelease(gotCb);

    // Shared memory with one OBB around the own tank: X -3..0, Y 0..2, Z 4..6 metres.
    HANDLE map = CreateFileMappingW(INVALID_HANDLE_VALUE, nullptr, PAGE_READWRITE, 0, 256, shmName);
    CHECK(map != nullptr, "CreateFileMappingW failed");
    SssShm* shm = static_cast<SssShm*>(MapViewOfFile(map, FILE_MAP_ALL_ACCESS, 0, 0, 256));
    CHECK(shm != nullptr, "MapViewOfFile failed");
    auto publish = [&](uint32_t flags, uint64_t ageMs) {
        shm->seq += 1;  // odd: writing
        MemoryBarrier();
        shm->magic = 0x544F4757u;
        shm->version = 1;
        shm->pid = GetCurrentProcessId();
        FILETIME ft;
        GetSystemTimeAsFileTime(&ft);
        shm->timestampMs = ((static_cast<uint64_t>(ft.dwHighDateTime) << 32 | ft.dwLowDateTime) - 116444736000000000ull) / 10000ull - ageMs;
        shm->flags = flags;
        shm->obbCount = (flags & 1u) ? 1u : 0u;
        const float obb[16] = {-1.5f, 1.0f, 5.0f, 0.0f, 1.0f, 0.0f, 0.0f, 1.0f / 1.5f,
                               0.0f, 1.0f, 0.0f, 1.0f, 0.0f, 0.0f, 1.0f, 1.0f};
        std::memcpy(shm->obbs[0], obb, sizeof(obb));
        MemoryBarrier();
        shm->seq += 1;  // even: stable
    };
    publish(1, 0);
    Sleep(1100);  // the proxy retries opening the mapping once a second

    if (mode == 2) {
        std::FILE* result = std::fopen("result.bin", "wb");
        CHECK(result, "Could not write result.bin");
        uint32_t seed = 1;
        const auto noise = [&seed] {  // 0 to 1
            seed = seed * 1664525u + 1013904223u;
            return static_cast<float>(seed >> 8) / 16777216.0f;
        };
        const auto pack = [](float x, float y, float z) {  // B8G8R8A8: byte 2 = x, G = y, B = z
            const auto byte = [](float v) { return static_cast<uint32_t>(std::lround((v * 0.5f + 0.5f) * 255.0f)); };
            return byte(x) << 16 | byte(y) << 8 | byte(z);
        };
        std::vector<uint32_t> colour(kSssW * kSssH), normal(kSssW * kSssH);
        std::vector<float> depth(kSssW * kSssH);
        size_t dark = 0;
        for (int frameAt = 0; frameAt < 48; ++frameAt) {
            // Every other frame: a few small tanks just before a wall, so shadows fall into tiles that hold no tank.
            const bool sparse = frameAt % 2 == 1;
            const float farAway = sparse ? 1.5f + noise() * 3.0f : 3.0f + noise() * (frameAt % 3 == 0 ? 36.0f : 9.0f);
            for (UINT y = 0; y < kSssH; ++y) {  // ground that comes nearer towards the bottom of the screen
                for (UINT x = 0; x < kSssW; ++x) {
                    const UINT i = y * kSssW + x;
                    colour[i] = 0x00808080u;
                    normal[i] = pack(noise() * 0.4f - 0.2f, sparse ? 0.0f : 0.7f, -0.7f);
                    depth[i] = farAway * (sparse ? 1.0f : 1.4f - 0.6f * static_cast<float>(y) / kSssH) / kSssFar;
                }
            }
            for (int shape = 0; shape < (sparse ? 10 : 60); ++shape) {  // tanks: plates, bars and single-pixel nets
                const int width = shape % 5 == 0 ? 1 + static_cast<int>(noise() * 2) : 4 + static_cast<int>(noise() * (sparse ? 24 : 90));
                const int height = shape % 7 == 0 ? 1 : 3 + static_cast<int>(noise() * (sparse ? 18 : 50));
                const int left = static_cast<int>(noise() * kSssW) - 10, top = static_cast<int>(noise() * kSssH) - 10;
                const float placed = noise(), slope = noise();
                const float nearer = sparse ? farAway - 0.012f - 0.05f * placed : farAway * (0.7f + 0.45f * placed);
                const float tilt = sparse ? 0.0f : (slope - 0.5f) * 0.004f;
                const float nx = noise() * 1.6f - 0.8f, ny = noise() * 1.6f - 0.8f;
                for (int y = std::max(top, 0); y < std::min(top + height, static_cast<int>(kSssH)); ++y) {
                    for (int x = std::max(left, 0); x < std::min(left + width, static_cast<int>(kSssW)); ++x) {
                        const size_t i = static_cast<size_t>(y) * kSssW + x;
                        colour[i] = 0x05808080u;
                        normal[i] = pack(nx + noise() * 0.1f, ny + noise() * 0.1f, -0.6f);
                        depth[i] = (nearer + tilt * static_cast<float>(x - left) * nearer) / kSssFar;
                    }
                }
            }
            float sun[38][4]{};  // c8 = resolution scale, c37 = direction the light travels
            sun[8][0] = sun[8][1] = 1.0f;
            sun[37][0] = noise() * 2.0f - 1.0f;
            sun[37][1] = noise() * 2.0f - 1.0f;
            sun[37][2] = noise() * 1.6f - 0.8f;
            if (sparse) sun[37][2] = 0.05f + 0.15f * std::fabs(sun[37][2]);  // light from the camera's side
            rig.ctx->UpdateSubresource(rig.perFrame, 0, nullptr, sun, 0, 0);
            rig.ctx->UpdateSubresource(rig.gb[0], 0, nullptr, colour.data(), kSssW * 4, 0);
            rig.ctx->UpdateSubresource(rig.gb[1], 0, nullptr, normal.data(), kSssW * 4, 0);
            rig.ctx->UpdateSubresource(rig.hizTex, 0, nullptr, depth.data(), kSssW * 4, 0);
            publish(2, 0);
            CHECK(RunSssFrame(rig, SssEnd::TargetChange, probes, 5, px), "Read failed");
            D3D11_MAPPED_SUBRESOURCE whole{};
            CHECK_HR(rig.ctx->Map(rig.staging, 0, D3D11_MAP_READ, 0, &whole), "Map failed");
            for (UINT y = 0; y < kSssH; ++y) {
                const auto* row = reinterpret_cast<const uint32_t*>(static_cast<const uint8_t*>(whole.pData) + size_t(y) * whole.RowPitch);
                for (UINT x = 0; x < kSssW; ++x) dark += SssRed(row[x]) != 0;
                CHECK(std::fwrite(row, 4, kSssW, result) == kSssW, "Could not write result.bin");
            }
            rig.ctx->Unmap(rig.staging, 0);
            rig.ctx->ClearState();
        }
        CHECK(std::fclose(result) == 0, "Could not write result.bin");
        std::printf("own-tank SSS pictures: %zu shadowed pixels\n", dark);
        CHECK(dark > 50000, "The picture frames hold hardly any shadow");
        UnmapViewOfFile(shm);
        CloseHandle(map);
        return 0;
    }

    // (a)-(d) OBB mode.
    CHECK(RunSssFrame(rig, SssEnd::TargetChange, probes, 5, px), "Read failed");
    CHECK(shadowed(px[0]) && keptGb(px[0]), "OBB: occluded own-tank pixel not darkened");
    CHECK(lit(px[1]), "OBB: tank outside the own-tank OBB darkened");
    CHECK(lit(px[2]), "OBB: non-tank pixel inside the OBB darkened");
    CHECK(lit(px[3]), "OBB: back-facing own-tank pixel darkened");
    CHECK(lit(px[4]), "OBB: unoccluded own-tank pixel darkened");

    // Caught in the middle of a write: the last stable pose is used, not a frame without the pass.
    shm->seq += 1;
    CHECK(RunSssFrame(rig, SssEnd::TargetChange, probes, 5, px), "Read failed");
    CHECK(shadowed(px[0]) && lit(px[1]), "A write in progress dropped the own-tank pass");
    shm->seq += 1;

    // Fresh memory with no own tank skips the pass; stale memory falls back to close range.
    publish(0, 0);
    CHECK(RunSssFrame(rig, SssEnd::TargetChange, probes, 5, px), "Read failed");
    CHECK(lit(px[0]) && lit(px[1]), "Pass ran while the tracker reports no own tank");
    publish(1, 5000);
    CHECK(RunSssFrame(rig, SssEnd::TargetChange, probes, 5, px), "Read failed");
    CHECK(shadowed(px[0]) && shadowed(px[1]), "Stale shared memory did not fall back to close range");

    // A replay: every tank and the ground beside it, with or without own-tank boxes; back faces stay to the map.
    // Also verify CS state and slot-1 counter UAV preservation (regression guard for CSSetUnorderedAccessViews keep[2]).
    const char* dummyCsSrc = "RWStructuredBuffer<uint> u : register(u0); [numthreads(1,1,1)] void main() {}";
    ID3D11ComputeShader* dummyCs = nullptr;
    CHECK_HR(pD3DCompile(dummyCsSrc, std::strlen(dummyCsSrc), "cs", nullptr, nullptr, "main", "cs_5_0", 0, 0, &blob, nullptr),
             "D3DCompile(dummyCs) failed");
    CHECK_HR(device->CreateComputeShader(blob->GetBufferPointer(), blob->GetBufferSize(), nullptr, &dummyCs), "CS failed");
    SafeRelease(blob);
    D3D11_BUFFER_DESC cntBufDesc{};
    cntBufDesc.ByteWidth = 16;
    cntBufDesc.Usage = D3D11_USAGE_DEFAULT;
    cntBufDesc.BindFlags = D3D11_BIND_UNORDERED_ACCESS;
    cntBufDesc.MiscFlags = D3D11_RESOURCE_MISC_BUFFER_STRUCTURED;
    cntBufDesc.StructureByteStride = 4;
    ID3D11Buffer* cntBuf = nullptr;
    CHECK_HR(device->CreateBuffer(&cntBufDesc, nullptr, &cntBuf), "Counter buffer failed");
    D3D11_UNORDERED_ACCESS_VIEW_DESC cntUavDesc{};
    cntUavDesc.Format = DXGI_FORMAT_UNKNOWN;
    cntUavDesc.ViewDimension = D3D11_UAV_DIMENSION_BUFFER;
    cntUavDesc.Buffer.NumElements = 4;
    cntUavDesc.Buffer.Flags = D3D11_BUFFER_UAV_FLAG_COUNTER;
    ID3D11UnorderedAccessView* cntUav = nullptr;
    CHECK_HR(device->CreateUnorderedAccessView(cntBuf, &cntUavDesc, &cntUav), "Counter UAV failed");
    D3D11_BUFFER_DESC cntReadDesc{};
    cntReadDesc.ByteWidth = 4;
    cntReadDesc.Usage = D3D11_USAGE_STAGING;
    cntReadDesc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    ID3D11Buffer* cntRead = nullptr;
    CHECK_HR(device->CreateBuffer(&cntReadDesc, nullptr, &cntRead), "Counter staging buffer failed");

    for (const uint32_t flags : {2u, 3u}) {
        publish(flags, 0);
        ID3D11UnorderedAccessView* preUavs[2] = {nullptr, cntUav};
        const UINT initCounts[2] = {~0u, 42u};
        rig.ctx->CSSetShader(dummyCs, nullptr, 0);
        rig.ctx->CSSetConstantBuffers(0, 1, &rig.perFrame);
        rig.ctx->CSSetShaderResources(0, 1, &rig.hiz);
        rig.ctx->CSSetUnorderedAccessViews(0, 2, preUavs, initCounts);
        CHECK(RunSssFrame(rig, SssEnd::TargetChange, probes, 5, px), "Read failed");
        CHECK(shadowed(px[0]) && shadowed(px[1]), "Replay: occluded tank pixel not darkened");
        CHECK(shadowed(px[2]), "Replay: ground beside a tank not darkened");
        CHECK(lit(px[3]) && lit(px[4]), "Replay: back-facing or unoccluded pixel darkened");
        CHECK(keptGb(px[0]) && keptGb(px[2]), "Replay pass changed G, B or A of the shadow mask");

        ID3D11ComputeShader* gotCs = nullptr;
        ID3D11Buffer* gotCsCb = nullptr;
        ID3D11ShaderResourceView* gotCsSrv = nullptr;
        ID3D11UnorderedAccessView* gotCsUavs[2] = {};
        rig.ctx->CSGetShader(&gotCs, nullptr, nullptr);
        rig.ctx->CSGetConstantBuffers(0, 1, &gotCsCb);
        rig.ctx->CSGetShaderResources(0, 1, &gotCsSrv);
        rig.ctx->CSGetUnorderedAccessViews(0, 2, gotCsUavs);
        CHECK(gotCs == dummyCs && gotCsCb == rig.perFrame && gotCsSrv == rig.hiz &&
              gotCsUavs[0] == nullptr && gotCsUavs[1] == cntUav,
              "Replay pass did not restore CS state and UAV bindings");
        SafeRelease(gotCs);
        SafeRelease(gotCsCb);
        SafeRelease(gotCsSrv);
        SafeRelease(gotCsUavs[0]);
        SafeRelease(gotCsUavs[1]);
        rig.ctx->CopyStructureCount(cntRead, 0, cntUav);
        D3D11_MAPPED_SUBRESOURCE cm{};
        CHECK_HR(rig.ctx->Map(cntRead, 0, D3D11_MAP_READ, 0, &cm), "Map counter failed");
        const uint32_t gotCount = *static_cast<const uint32_t*>(cm.pData);
        rig.ctx->Unmap(cntRead, 0);
        CHECK(gotCount == 42u, "Replay pass corrupted slot-1 UAV counter on restore");

        rig.ctx->ClearState();  // the game does this at the end of every frame; the replay buffers must stay (log)
    }
    SafeRelease(cntRead);
    SafeRelease(cntUav);
    SafeRelease(cntBuf);
    SafeRelease(dummyCs);

    // Replay regression: tail-only hits fade smoothly (not saturated black) AND close-range diagonal sun
    // (depth = 0.25 m, L_vs.z < 0, span > 4 tiles) is not dropped by cs_replay_tiles scatter/strip culling.
    {
        uint32_t* gb0Tail = static_cast<uint32_t*>(std::malloc(kSssW * kSssH * 4));
        uint32_t* gb1Tail = static_cast<uint32_t*>(std::malloc(kSssW * kSssH * 4));
        float* hizTail = static_cast<float*>(std::malloc(kSssW * kSssH * 4));
        CHECK(gb0Tail && gb1Tail && hizTail, "Out of memory");
        for (UINT i = 0; i < kSssW * kSssH; ++i) {
            gb0Tail[i] = 0x00808080u;
            gb1Tail[i] = 0x00808080u;
            hizTail[i] = 50.0f / kSssFar;
        }
        // Tail-only occluder at x in [174..177] for receiver at (200, 110) (startPix.x ~198.2, deltaPix.x -25.6 -> s in [0.81..0.95]).
        const uint32_t normNegX = (0u << 16) | (128u << 8) | 128u;
        for (int y = 100; y < 120; ++y) {
            for (int x = 174; x < 210; ++x) {
                if (x >= 178 && x < 198) continue;
                const size_t idx = static_cast<size_t>(y) * kSssW + static_cast<size_t>(x);
                const bool occ = x < 178;
                gb0Tail[idx] = (5u << 24) | 0x808080u;
                gb1Tail[idx] = normNegX;
                hizTail[idx] = (occ ? 4.965f : 5.0f) / kSssFar;
            }
        }
        rig.ctx->UpdateSubresource(rig.gb[0], 0, nullptr, gb0Tail, kSssW * 4, 0);
        rig.ctx->UpdateSubresource(rig.gb[1], 0, nullptr, gb1Tail, kSssW * 4, 0);
        rig.ctx->UpdateSubresource(rig.hizTex, 0, nullptr, hizTail, kSssW * 4, 0);
        publish(2, 0);
        const int tailProbe[1][2] = {{200, 110}};
        uint32_t tailPx[1] = {};
        CHECK(RunSssFrame(rig, SssEnd::TargetChange, tailProbe, 1, tailPx), "Tail read failed");
        const int tailR = SssRed(tailPx[0]);
        CHECK(tailR >= 10 && tailR <= 190, "Replay ray-end tail failed to fade smoothly (saturated or missing)");

        // Close-range diagonal sun: depth = 0.25 m, L_ws = (-0.6, -0.5, -0.6245), N_ws = (0, 0, -1).
        for (UINT i = 0; i < kSssW * kSssH; ++i) {
            gb0Tail[i] = 0x00808080u;
            gb1Tail[i] = 0x00808080u;
            hizTail[i] = 50.0f / kSssFar;
        }
        const uint32_t normNegZ = (128u << 16) | (128u << 8) | 0u;
        for (int y = 192; y < 208; ++y) {
            for (int x = 352; x < 368; ++x) {
                const size_t idx = static_cast<size_t>(y) * kSssW + static_cast<size_t>(x);
                gb0Tail[idx] = (5u << 24) | 0x808080u;
                gb1Tail[idx] = normNegZ;
                hizTail[idx] = 0.25f / kSssFar;
            }
        }
        for (int y = 224; y < 248; ++y) {
            for (int x = 314; x < 338; ++x) {
                const size_t idx = static_cast<size_t>(y) * kSssW + static_cast<size_t>(x);
                gb0Tail[idx] = (5u << 24) | 0x808080u;
                gb1Tail[idx] = normNegZ;
                hizTail[idx] = 0.205f / kSssFar;
            }
        }
        float diagFrame[38][4]{};
        diagFrame[8][0] = diagFrame[8][1] = 1.0f;
        diagFrame[37][0] = 0.6f;
        diagFrame[37][1] = 0.5f;
        diagFrame[37][2] = 0.6245f;
        rig.ctx->UpdateSubresource(rig.perFrame, 0, nullptr, diagFrame, 0, 0);
        rig.ctx->UpdateSubresource(rig.gb[0], 0, nullptr, gb0Tail, kSssW * 4, 0);
        rig.ctx->UpdateSubresource(rig.gb[1], 0, nullptr, gb1Tail, kSssW * 4, 0);
        rig.ctx->UpdateSubresource(rig.hizTex, 0, nullptr, hizTail, kSssW * 4, 0);
        const int closeProbe[1][2] = {{360, 200}};
        uint32_t closePx[1] = {};
        CHECK(RunSssFrame(rig, SssEnd::TargetChange, closeProbe, 1, closePx), "Close diagonal read failed");
        CHECK(shadowed(closePx[0]), "Replay close-range diagonal caster dropped by tile/strip cull");

        // Restore original scene & PerFrame for the post-replay transition check below.
        FillSssScene(gb0Tail, gb1Tail, hizTail, patches, 4);
        rig.ctx->UpdateSubresource(rig.perFrame, 0, nullptr, frame, 0, 0);
        rig.ctx->UpdateSubresource(rig.gb[0], 0, nullptr, gb0Tail, kSssW * 4, 0);
        rig.ctx->UpdateSubresource(rig.gb[1], 0, nullptr, gb1Tail, kSssW * 4, 0);
        rig.ctx->UpdateSubresource(rig.hizTex, 0, nullptr, hizTail, kSssW * 4, 0);
        std::free(gb0Tail);
        std::free(gb1Tail);
        std::free(hizTail);
    }

    publish(1, 0);  // back to normal play: the ground is left alone again
    CHECK(RunSssFrame(rig, SssEnd::TargetChange, probes, 5, px), "Read failed");
    CHECK(shadowed(px[0]) && lit(px[1]) && lit(px[2]), "The replay pass kept running after the replay");

    UnmapViewOfFile(shm);
    CloseHandle(map);
    std::printf("[PASS] own-tank SSS: OBB, fallback, skip, replay, non-tank, back-face and state restore\n");
    return 0;
}

// A runnable copy of a mapped image. Nothing is relocated or imported: only for code that needs neither.
static uint8_t* ExecutableCopy(const uint8_t* base) {
    const auto* dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(base);
    const auto* nt = reinterpret_cast<const IMAGE_NT_HEADERS64*>(base + dos->e_lfanew);
    uint8_t* copy = static_cast<uint8_t*>(VirtualAlloc(nullptr, nt->OptionalHeader.SizeOfImage, MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE));
    if (copy) {
        for (uint32_t at = 0; at < nt->OptionalHeader.SizeOfImage;) {
            MEMORY_BASIC_INFORMATION mbi{};
            if (!VirtualQuery(base + at, &mbi, sizeof(mbi))) {
                break;
            }
            const uint32_t n = static_cast<uint32_t>(reinterpret_cast<uint8_t*>(mbi.BaseAddress) + mbi.RegionSize - (base + at));
            if (mbi.State == MEM_COMMIT && !(mbi.Protect & (PAGE_NOACCESS | PAGE_GUARD))) {
                std::memcpy(copy + at, base + at, n);
            }
            at += n;
        }
    }
    return copy;
}

template <typename T>
static void Put(uint8_t* p, size_t offset, T v) { std::memcpy(p + offset, &v, sizeof(v)); }

// Stand-ins for the engine's render context and the index textures, as the engine's upload uses them.
struct FakeTexture {
    uint8_t* data;
    int width, mips;
};
struct FakeContext {
    void* const* calls;
    int updates, copies, badCalls;
    size_t bytes;
};
static size_t MipStart(int width, int mip) {
    size_t at = 0;
    for (int i = 0; i < mip; ++i) {
        at += static_cast<size_t>(width >> i) * static_cast<size_t>(width >> i) * 16;
    }
    return at;
}
static void FakeCopy(FakeContext* ctx, const FakeTexture* from, FakeTexture* to) {
    ++ctx->copies;
    std::memcpy(to->data, from->data, MipStart(from->width, from->mips));
}
// Fills a tight buffer through the std::function, then copies it into the box; the rest of the texture stays.
static void FakeUpdate(FakeContext* ctx, void* const* to, const int* box, uint8_t* function, int mapType) {
    struct {
        uint8_t* data;
        int bytes, pitch, slice, rows;
    } mapped{};
    auto* texture = static_cast<FakeTexture*>(to[0]);
    int mip = 0, slice = 0;
    std::memcpy(&mip, to + 1, 4);
    std::memcpy(&slice, reinterpret_cast<const uint8_t*>(to) + 12, 4);
    const int width = texture->width >> mip;
    const int whole[6] = {0, 0, 0, width, width, 1};
    const int* b = box ? box : whole;
    ++ctx->updates;
    if (mapType != 1 || slice != 0 || b[0] < 0 || b[1] < 0 || b[3] > width || b[4] > width || b[0] >= b[3] || b[1] >= b[4] ||
        b[2] != 0 || b[5] != 1) {
        ++ctx->badCalls;
        return;
    }
    mapped.pitch = (b[3] - b[0]) * 16;
    mapped.rows = b[4] - b[1];
    mapped.bytes = mapped.slice = mapped.pitch * mapped.rows;
    mapped.data = static_cast<uint8_t*>(std::malloc(static_cast<size_t>(mapped.bytes)));
    std::memset(mapped.data, 0xEE, static_cast<size_t>(mapped.bytes));
    void* target = nullptr;
    std::memcpy(&target, function + 0x38, 8);
    using Call = void (*)(void*, const void*, const void*);
    (*static_cast<const Call* const*>(target))[2](target, to, &mapped);
    for (int y = 0; y < mapped.rows; ++y) {
        std::memcpy(texture->data + MipStart(texture->width, mip) + (static_cast<size_t>(b[1] + y) * static_cast<size_t>(width) + static_cast<size_t>(b[0])) * 16,
                    mapped.data + y * mapped.pitch, static_cast<size_t>(mapped.pitch));
    }
    ctx->bytes += static_cast<size_t>(mapped.bytes);
    std::free(mapped.data);
}

// The engine's whole index build and upload, run from a stock and a patched copy on the same node trees. Most rounds
// change a few nodes of the previous tree and reuse its table, like consecutive frames; others start a new tree.
static int CheckIndexBuild(uint8_t* stock, const uint8_t* patchedImage) {
    uint8_t* patched = ExecutableCopy(patchedImage);
    CHECK(patched != nullptr, "VirtualAlloc failed");
    constexpr uint32_t kBuild = RVA_ASM_INDEX_FILL - 0x900, kMemsetCall = RVA_ASM_INDEX_FILL - 0x8B4;
    using Build = void (*)(uint8_t* obj, uint8_t* dest, uint8_t flag);
    using Upload = void (*)(uint8_t* obj, FakeContext* ctx, void** ring, uint8_t* src);
    const HMODULE crt = LoadLibraryW(L"msvcrt.dll");
    void* const realMemset = reinterpret_cast<void*>(GetProcAddress(crt, "memset"));
    void* const realMemcpy = reinterpret_cast<void*>(GetProcAddress(crt, "memcpy"));
    CHECK(realMemset != nullptr && realMemcpy != nullptr, "no memset");
    for (uint8_t* image : {stock, patched}) {
        int32_t rel = 0;
        std::memcpy(&rel, image + kMemsetCall + 1, 4);
        uint8_t* thunk = image + kMemsetCall + 5 + rel;  // jmp [rip+slot]
        CHECK(image[kMemsetCall] == 0xE8 && thunk[0] == 0xFF && thunk[1] == 0x25, "unexpected memset call");
        std::memcpy(&rel, thunk + 2, 4);
        Put(thunk + 6 + rel, 0, realMemset);
    }
    // The stock upload's own std::function: lea rbp, [rip+table]; entry 2 copies the rows through the memcpy thunk.
    {
        int32_t rel = 0;
        std::memcpy(&rel, stock + RVA_ASM_INDEX_UPLOAD + 0x5D, 4);
        uint8_t* table = stock + RVA_ASM_INDEX_UPLOAD + 0x61 + rel;
        uint64_t preferred = 0;
        std::memcpy(&preferred, table + 0x10, 8);
        const auto* nt = reinterpret_cast<const IMAGE_NT_HEADERS64*>(stock + reinterpret_cast<const IMAGE_DOS_HEADER*>(stock)->e_lfanew);
        // An image mapped as a resource keeps the addresses of its preferred base.
        const uint64_t base = nt->OptionalHeader.ImageBase;
        for (size_t i = 0; i < 6; ++i) {
            uint64_t at = 0;
            std::memcpy(&at, table + 8 * i, 8);
            CHECK(at > base && at < base + nt->OptionalHeader.SizeOfImage, "unexpected upload function table");
            Put(table, 8 * i, stock + (at - base));
        }
        uint8_t* call = stock + (preferred - base) + 0x4A;
        CHECK(call[0] == 0xE8, "unexpected memcpy call");
        std::memcpy(&rel, call + 1, 4);
        uint8_t* thunk = call + 5 + rel;
        CHECK(thunk[0] == 0xFF && thunk[1] == 0x25, "unexpected memcpy thunk");
        std::memcpy(&rel, thunk + 2, 4);
        Put(thunk + 6 + rel, 0, realMemcpy);
    }
    void* contextCalls[8]{};
    contextCalls[1] = reinterpret_cast<void*>(&FakeCopy);
    contextCalls[6] = reinterpret_cast<void*>(&FakeUpdate);

    constexpr int kMaxNodes = 8192;
    constexpr size_t kGuard = 64;
    uint8_t* nodes = static_cast<uint8_t*>(std::calloc(kMaxNodes, 0x70));
    uint8_t* tiles = static_cast<uint8_t*>(std::calloc(kMaxNodes, 0x100));
    void** list = static_cast<void**>(std::calloc(kMaxNodes, sizeof(void*)));
    CHECK(nodes && tiles && list, "calloc failed");
    uint32_t seed = 1;
    auto rnd = [&](uint32_t n) { seed = seed * 1664525u + 1013904223u; return (seed >> 8) % n; };
    LARGE_INTEGER freq, t0, t1, t2;
    QueryPerformanceFrequency(&freq);
    double ms[2][2] = {};
    int timed[2] = {};
    size_t written = 0;
    // width, levels: the patched near index, the stock one, the distant ones, and a layout that must fall back
    const int layouts[][2] = {{256, 3}, {64, 3}, {72, 3}, {160, 4}, {128, 3}, {32, 0}, {100, 3}};
    const scenery_detail::Counters before = scenery_detail::UploadCounters();
    int count = 0, roots = 0;
    for (int tree = 0; tree < 420; ++tree) {
        const int width = layouts[tree % 7][0], levels = layouts[tree % 7][1];
        size_t size = 0;
        for (int i = 0, texels = width * width; i <= levels; ++i, texels /= 4) {
            size += static_cast<size_t>(texels) * 16;
        }
        size += tree % 5 == 0 ? 48 : 0;  // bytes past the last mip stay zero
        uint8_t* out[2];
        for (uint8_t*& o : out) {
            o = static_cast<uint8_t*>(std::malloc(size + kGuard));
            CHECK(o != nullptr, "malloc failed");
            std::memset(o, 0xCD, size + kGuard);
        }
        // [stock, patched] x [staging, GPU]; the third GPU texture stands for a recreated one
        FakeTexture textures[2][3];
        void* wrappers[2][3][2];
        for (int v = 0; v < 2; ++v) {
            for (int k = 0; k < 3; ++k) {
                textures[v][k] = {static_cast<uint8_t*>(std::malloc(size)), width, levels + 1};
                CHECK(textures[v][k].data != nullptr, "malloc failed");
                std::memset(textures[v][k].data, 0xAA, size);
                wrappers[v][k][0] = nullptr;
                wrappers[v][k][1] = &textures[v][k];
            }
        }
        FakeContext ctx[2] = {{contextCalls, 0, 0, 0, 0}, {contextCalls, 0, 0, 0, 0}};
        uint8_t cfg[0x100]{};
        Put<int>(cfg, 0xC4, 16384);
        Put<int>(cfg, 0xC8, 12288);
        uint8_t obj[0x300]{};
        for (size_t i = 0; i < 4; ++i) {
            Put(obj, 0x4C + 20 * i, 1.0f);
            Put(obj, 0xE0 + 20 * i, 1.0f);
        }
        Put(obj, 0x1F0, list);
        Put(obj, 0x200, list + kMaxNodes);
        Put<int>(obj, 0x218, levels);
        Put<int>(obj, 0x224, 1);
        Put<int>(obj, 0x228, width);
        Put<int>(obj, 0x22C, static_cast<int>(size));
        Put(obj, 0x2B0, static_cast<uint8_t*>(cfg));

        int gpuTexture = 1;
        bool uploaded = true;
        const int frames = tree == 0 ? 500 : 12;
        for (int frame = 0; frame < frames; ++frame) {
            auto vary = [&](uint8_t* t) {
                for (size_t i = 0; i < 4; ++i) {
                    Put<int>(t, 0x80 + 4 * i, static_cast<int>(rnd(4096)));
                }
                Put(t, 0xA8, static_cast<float>(rnd(1000)) * 0.001f);
                Put(t, 0x9C, static_cast<float>(rnd(1000)) * 0.001f);
                t[0x90] = static_cast<uint8_t>(rnd(4));
                Put(t, 0xCC, static_cast<float>(rnd(1000)));
                Put<int>(t, 0xE4, rnd(8) == 0 ? -1 : 1);
            };
            auto node = [&](int level, int x, int y, int cells) {
                uint8_t* n = nodes + 0x70 * count;
                uint8_t* t = tiles + 0x100 * count;
                ++count;
                std::memset(n, 0, 0x70);
                std::memset(t, 0, 0x100);
                const int span = cells << level;
                const bool bad = rnd(400) == 0;  // off the grid: the engine gives up on the rest of this level
                Put(n, 0x48, t);
                Put<int>(n, 0x5C, static_cast<int>(rnd(3)));
                for (int i = 0; i < 4; ++i) {
                    Put(t, 20 * static_cast<size_t>(i), 1.0f + static_cast<float>(rnd(100)) * 0.001f);
                }
                Put(t, 0xA0, 2.0f * static_cast<float>(x + (bad ? 1 : 0)) / static_cast<float>(width) - 1.0f);
                Put(t, 0xA4, 1.0f - 2.0f * static_cast<float>(y) / static_cast<float>(width));
                Put(t, 0x94, 2.0f * static_cast<float>(x + span) / static_cast<float>(width) - 1.0f);
                Put(t, 0x98, 1.0f - 2.0f * static_cast<float>(y + span) / static_cast<float>(width));
                vary(t);
                return n;
            };
            const uint32_t kind = frame == 0 ? 0 : rnd(8);  // 0: new tree; 1-2: same again; 3-6: a few nodes; 7: no nodes
            if (kind == 0) {
                count = roots = 0;
                struct Cell { uint8_t* node; int level, x, y; };
                static Cell queue[kMaxNodes];
                int queued = 0;
                const int rootSpan = 1 << levels;
                const uint32_t hole = rnd(3) == 0 ? 2 : 50;
                for (int y = 0; y + rootSpan <= width; y += rootSpan) {
                    for (int x = 0; x + rootSpan <= width; x += rootSpan) {
                        if (rnd(hole) == 0) {
                            continue;
                        }
                        const int cells = tree % 7 != 0 && rnd(40) == 0 && x + 2 * rootSpan <= width && y + 2 * rootSpan <= width ? 2 : 1;
                        uint8_t* n = node(levels, x, y, cells);
                        list[roots++] = n;
                        queue[queued++] = {n, levels, x, y};
                    }
                }
                for (int i = 0; i < queued; ++i) {
                    const Cell c = queue[i];
                    if (c.level == 0 || rnd(3) == 0) {
                        continue;
                    }
                    const int half = 1 << (c.level - 1);
                    for (int k = 0; k < 4; ++k) {
                        if (count == kMaxNodes || rnd(6) == 0) {
                            continue;
                        }
                        const int x = c.x + (k & 1) * half, y = c.y + (k >> 1) * half;
                        uint8_t* n = node(c.level - 1, x, y, 1);
                        Put(c.node, 0x28 + 8 * static_cast<size_t>(k), n);
                        queue[queued++] = {n, c.level - 1, x, y};
                    }
                }
            } else if (kind >= 3 && kind < 7 && count > 0) {
                for (uint32_t i = 0, n = 1 + rnd(rnd(4) == 0 ? 200 : 4); i < n; ++i) {
                    vary(tiles + 0x100 * rnd(static_cast<uint32_t>(count)));
                }
                if (roots > 1 && rnd(3) == 0) {
                    std::swap(list[rnd(static_cast<uint32_t>(roots))], list[roots - 1]);
                    roots -= static_cast<int>(rnd(2));
                }
            }
            const int used = kind == 7 ? 0 : roots;
            // Rarely the engine skips the build, or has just cleared the table and recreated the texture.
            const uint32_t special = frame == 0 ? 1 : uploaded ? rnd(25) : 2;
            Put<int>(obj, 0xC0, special == 0 ? 0 : 1);
            if (special == 1) {
                gpuTexture = 3 - gpuTexture;
                for (int v = 0; v < 2; ++v) {
                    std::memset(out[v], 0, size);
                }
            }
            double took[2] = {};
            if (special != 1) {
                void** end[2] = {};
                for (int v = 0; v < 2; ++v) {
                    Put(obj, 0x1F8, list + used);
                    QueryPerformanceCounter(&t0);
                    reinterpret_cast<Build>((v ? patched : stock) + kBuild)(obj, out[v], 0);
                    QueryPerformanceCounter(&t1);
                    std::memcpy(&end[v], obj + 0x1F8, 8);
                    took[v] += static_cast<double>(t1.QuadPart - t0.QuadPart);
                }
                CHECK(end[0] == end[1], "node list differs");
            }
            CHECK(std::memcmp(out[0], out[1], size + kGuard) == 0, "index bytes differ");
            CHECK(out[1][size] == 0xCD && out[1][size + kGuard - 1] == 0xCD, "wrote past the index");
            // Rarely two builds without an upload between them. (The engine's copy needs whole mip widths.)
            uploaded = special == 1 || rnd(30) != 0;
            if (width % (1 << levels) == 0 && uploaded) {
                for (int v = 0; v < 2; ++v) {
                    void* ring[3] = {wrappers[v][0], wrappers[v][gpuTexture], nullptr};
                    Put<int>(reinterpret_cast<uint8_t*>(ring), 0x14, 77);
                    QueryPerformanceCounter(&t1);
                    reinterpret_cast<Upload>((v ? patched : stock) + RVA_ASM_INDEX_UPLOAD)(obj, &ctx[v], ring, out[v]);
                    QueryPerformanceCounter(&t2);
                    took[v] += static_cast<double>(t2.QuadPart - t1.QuadPart);
                    CHECK(ring[0] == wrappers[v][0] && ring[2] == reinterpret_cast<void*>(77ull << 32), "ring differs");
                }
                CHECK(ctx[0].badCalls == 0 && ctx[1].badCalls == 0, "bad upload call");
                const size_t used16 = MipStart(width, levels + 1);
                CHECK(std::memcmp(textures[0][0].data, out[0], used16) == 0, "the stock upload is not modelled right");
                CHECK(std::memcmp(textures[0][gpuTexture].data, textures[1][gpuTexture].data, used16) == 0, "index texture differs");
            }
            const int same = kind == 1 || kind == 2;
            if (tree % 7 == 0 && special > 1 && (same || kind == 3 || kind == 4)) {
                for (int v = 0; v < 2; ++v) {
                    ms[!same][v] += took[v] * 1000.0 / static_cast<double>(freq.QuadPart);
                }
                ++timed[!same];
            }
            for (size_t i = 0; i < size; i += 16) {
                uint64_t v[2];
                std::memcpy(v, out[1] + i, 16);
                written += (v[0] | v[1]) != 0;
            }
        }
        for (int v = 0; v < 2; ++v) {
            std::free(out[v]);
            for (int k = 0; k < 3; ++k) {
                std::free(textures[v][k].data);
            }
        }
    }
    CHECK(written > 1000000, "the test trees left the index empty");
    const scenery_detail::Counters& after = scenery_detail::UploadCounters();
    const uint32_t full = after.full - before.full, partial = after.partial - before.partial, skipped = after.skipped - before.skipped;
    CHECK(full > 100 && partial > 100 && skipped > 100, "an upload path was not exercised");
    std::printf("Index build + upload, 256x256: same tree: engine %.3f ms, patched %.3f ms; a few nodes changed: %.3f, %.3f\n",
                ms[0][0] / timed[0], ms[0][1] / timed[0], ms[1][0] / timed[1], ms[1][1] / timed[1]);
    std::printf("Uploads: %u full, %u partial, %u skipped\n", full, partial, skipped);
    std::free(nodes);
    std::free(tiles);
    std::free(list);
    VirtualFree(patched, 0, MEM_RELEASE);
    return 0;
}

// The engine's polygon/box test and its replacement on random and degenerate input.
static int CheckBoxTest(uint8_t* stock, const uint8_t* patchedImage) {
    uint8_t* patched = ExecutableCopy(patchedImage);
    CHECK(patched != nullptr, "VirtualAlloc failed");
    // The engine builds its plane table on first use, per thread-local epoch: fill it in and say it is done.
    const float planes[12] = {1, 0, 0, 0, 1, 0, -1, 0, 0, 0, -1, 0};
    int32_t rel = 0;
    std::memcpy(&rel, stock + RVA_ASM_BOX_TEST + 0xBE + 3, 4);  // lea rbp, [rip+table+4]
    std::memcpy(stock + RVA_ASM_BOX_TEST + 0xC5 + rel - 4, planes, sizeof(planes));
    const uint8_t guard[6] = {0x0F, 0x8F, 0xF0, 0x04, 0x00, 0x00};  // jg: build the table
    CHECK(std::memcmp(stock + RVA_ASM_BOX_TEST + 0x6A, guard, sizeof(guard)) == 0, "unexpected table guard");
    // mov rax, gs:[0x58]; mov rax, [rax+rcx*8]; mov ecx, [rdx+rax]; cmp [guard], ecx; jg -> leave only the register moves
    std::memset(stock + RVA_ASM_BOX_TEST + 0x43, 0x90, 9);
    std::memset(stock + RVA_ASM_BOX_TEST + 0x5D, 0x90, 0x70 - 0x5D);
    using Test = bool (*)(const float* polygon, const float* box);
    const Test engine = reinterpret_cast<Test>(stock + RVA_ASM_BOX_TEST), ours = reinterpret_cast<Test>(patched + RVA_ASM_BOX_TEST);
    uint32_t seed = 7;
    auto rnd = [&](uint32_t n) { seed = seed * 1664525u + 1013904223u; return (seed >> 8) % n; };
    int hits = 0, special = 0;
    constexpr int kRounds = 3000000;
    for (int round = 0; round < kRounds; ++round) {
        alignas(8) float polygon[16]{};
        float box[6];
        const int count = 3 + static_cast<int>(rnd(3));
        const bool grid = rnd(2) == 0;  // small whole numbers: many points exactly on the box's sides
        const float scale = grid ? 1.0f : 0.37f;
        const uint32_t range = grid ? 12 : 4000;
        auto number = [&] { return (static_cast<float>(rnd(range)) - static_cast<float>(range / 2)) * scale; };
        const float cx = number(), cy = number(), radius = static_cast<float>(1 + rnd(range)) * scale;
        for (int i = 0; i < count; ++i) {
            if (round % 3 == 0) {
                polygon[2 * i] = number();
                polygon[2 * i + 1] = number();
            } else {  // convex, like a view footprint
                const float angle = (static_cast<float>(i) + static_cast<float>(rnd(90)) * 0.01f) * 6.2831853f / static_cast<float>(count);
                polygon[2 * i] = cx + radius * std::cos(angle);
                polygon[2 * i + 1] = cy + radius * std::sin(angle);
            }
        }
        std::memcpy(reinterpret_cast<uint8_t*>(polygon) + 0x28, &count, 4);
        for (int i = 0; i < 3; ++i) {
            box[i] = number();
            box[i + 3] = box[i] + static_cast<float>(rnd(range / 2)) * scale;
        }
        if (round % 50 == 0) {
            const float odd[] = {std::numeric_limits<float>::infinity(), -std::numeric_limits<float>::infinity(),
                                 std::numeric_limits<float>::quiet_NaN(), FLT_MAX, FLT_MIN, 1e-42f, -0.0f};
            (rnd(2) ? polygon[rnd(static_cast<uint32_t>(2 * count))] : box[rnd(6)]) = odd[rnd(7)];
            ++special;
        }
        const bool want = engine(polygon, box);
        CHECK(ours(polygon, box) == want, "box test differs");
        hits += want;
    }
    CHECK(hits > kRounds / 10 && hits < kRounds / 10 * 9 && special > 1000, "box test input is one-sided");
    // Many boxes against one polygon, as the engine does: near its corners and sides, where the quick answers must give way.
    int nearHits = 0, nearTotal = 0;
    for (int round = 0; round < 20000; ++round) {
        alignas(8) float polygon[16]{};
        const int count = 3 + static_cast<int>(rnd(3));
        const float cx = static_cast<float>(rnd(1200)) - 600, cy = static_cast<float>(rnd(1200)) - 600;
        const float radius = static_cast<float>(1 + rnd(400)), turn = rnd(2) ? 1.0f : -1.0f;
        const bool whole = rnd(2) == 0;
        for (int i = 0; i < count; ++i) {
            const float angle = (static_cast<float>(i) + static_cast<float>(rnd(95)) * 0.01f) * 6.2831853f / static_cast<float>(count) * turn;
            const float x = cx + radius * std::cos(angle), y = cy + radius * std::sin(angle);
            polygon[2 * i] = whole ? std::floor(x) : x;
            polygon[2 * i + 1] = whole ? std::floor(y) : y;
        }
        if (rnd(10) == 0) {  // a repeated point
            std::memcpy(polygon + 2, polygon, 8);
        }
        std::memcpy(reinterpret_cast<uint8_t*>(polygon) + 0x28, &count, 4);
        for (int i = 0; i < 100; ++i) {
            const uint32_t from = rnd(static_cast<uint32_t>(count)), to = (from + 1) % static_cast<uint32_t>(count);
            const float t = rnd(2) ? 0.0f : static_cast<float>(rnd(100)) * 0.01f;
            const float steps[] = {0.0f, 1e-5f, 1e-4f, 1e-3f, 0.01f, 0.05f, 0.1f, 1.0f};
            const auto off = [&] { return steps[rnd(8)] * (rnd(2) ? 1.0f : -1.0f); };
            const float size = 1.25f * static_cast<float>(1u << rnd(7));
            const float x = polygon[2 * from] + (polygon[2 * to] - polygon[2 * from]) * t + off() - (rnd(2) ? size : 0);
            const float y = polygon[2 * from + 1] + (polygon[2 * to + 1] - polygon[2 * from + 1]) * t + off() - (rnd(2) ? size : 0);
            const float box[6] = {x, y, 0, x + size, y + size, 0};
            const bool want = engine(polygon, box);
            CHECK(ours(polygon, box) == want, "box test differs near the polygon");
            nearHits += want;
            ++nearTotal;
        }
    }
    CHECK(nearHits > nearTotal / 10 && nearHits < nearTotal / 10 * 9, "near box test input is one-sided");
    alignas(8) float quad[16] = {-300, -200, 310, -180, 290, 400, -280, 390};
    const int four = 4;
    std::memcpy(reinterpret_cast<uint8_t*>(quad) + 0x28, &four, 4);
    LARGE_INTEGER freq, t0, t1, t2;
    QueryPerformanceFrequency(&freq);
    int sum = 0;
    const auto run = [&](Test test) {
        for (int i = 0; i < 1000000; ++i) {
            const float x = static_cast<float>(i % 700 - 350), y = static_cast<float>(i % 613 - 250);
            const float box[6] = {x, y, 0, x + 20, y + 20, 5};
            sum += test(quad, box);
        }
    };
    QueryPerformanceCounter(&t0);
    run(engine);
    QueryPerformanceCounter(&t1);
    const int engineSum = sum;
    run(ours);
    QueryPerformanceCounter(&t2);
    CHECK(sum == 2 * engineSum, "box test differs");
    std::printf("Box test: engine %.1f ns, patched %.1f ns\n", static_cast<double>(t1.QuadPart - t0.QuadPart) * 1000.0 / static_cast<double>(freq.QuadPart),
                static_cast<double>(t2.QuadPart - t1.QuadPart) * 1000.0 / static_cast<double>(freq.QuadPart));
    VirtualFree(patched, 0, MEM_RELEASE);
    return 0;
}

// The engine's walk over the quadtree and its replacement, with the engine's "remove node" replaced by a recorder.
struct WalkNode {
    float min[3], max[3];
    uint32_t visited, pad;
    WalkNode* parent;
    WalkNode* child[4];
    void* tiles[2];
    uint8_t level, children;
    uint32_t inUse;
    WalkNode*** list;
    int place;
};
static WalkNode* g_removed[8192];
static int g_removedCount = 0;
static void RecordRemove(WalkNode* node, int flag) {
    g_removed[g_removedCount++] = flag == 1 ? node : nullptr;
    if (node->parent) {
        for (WalkNode*& child : node->parent->child) {
            if (child == node) {
                child = nullptr;
                --node->parent->children;
                break;
            }
        }
    } else {
        WalkNode* last = node->list[1][-1];
        last->place = node->place;
        node->list[0][node->place] = last;
        --node->list[1];
    }
}

static int CheckRootWalk(uint8_t* stock, const uint8_t* stockCode) {
    static_assert(sizeof(WalkNode) == 0x70, "node layout");
    uint8_t* patched = ExecutableCopy(stockCode);
    CHECK(patched != nullptr && scenery_detail::Apply(patched) == scenery_detail::Result::Applied, "could not patch a copy");
    constexpr uint32_t kWalk = RVA_ASM_ROOT_WALK, kFrame = 0xC7, kRemove = 0x148;
    uint32_t* frame[2];
    uint8_t* images[2] = {stock, patched};
    for (int v = 0; v < 2; ++v) {
        uint8_t* code = images[v] + kWalk;
        int32_t rel = 0;
        std::memcpy(&rel, code + kFrame + 2, 4);
        frame[v] = reinterpret_cast<uint32_t*>(code + kFrame + 6 + rel);
        std::memcpy(&rel, code + kRemove + 1, 4);
        uint8_t* remove = code + kRemove + 5 + rel;
        const uint8_t jump[2] = {0x48, 0xB8}, go[2] = {0xFF, 0xE0};
        std::memcpy(remove, jump, 2);
        Put(remove, 2, reinterpret_cast<void*>(&RecordRemove));
        std::memcpy(remove + 10, go, 2);
    }
    constexpr int kMax = 4096;
    auto* nodes = static_cast<WalkNode*>(_aligned_malloc(sizeof(WalkNode) * kMax, 64));
    auto* saved = static_cast<WalkNode*>(std::malloc(sizeof(WalkNode) * kMax));
    auto* want = static_cast<WalkNode*>(std::malloc(sizeof(WalkNode) * kMax));
    static WalkNode *roots[kMax], *savedRoots[kMax], *wantRoots[kMax], *wantRemoved[8192];
    CHECK(nodes && saved && want, "malloc failed");
    uint32_t seed = 3;
    auto rnd = [&](uint32_t n) { seed = seed * 1664525u + 1013904223u; return (seed >> 8) % n; };
    using Run = void (*)(WalkNode*** list, const float* polygon, const float* focus, const float* ranges);
    LARGE_INTEGER freq, t0, t1;
    QueryPerformanceFrequency(&freq);
    double ticks[2] = {};
    int removals = 0, kept = 0, rounds = 0;
    for (; rounds < 3000; ++rounds) {
        WalkNode** list[3] = {roots, roots, roots + kMax};
        int count = 0;
        const int side = 1 + static_cast<int>(rnd(12));
        std::memset(nodes, 0, sizeof(WalkNode) * kMax);
        static int order[kMax];
        for (int i = 0; i < kMax; ++i) {
            order[i] = i;
        }
        for (int i = kMax - 1; i > 0; --i) {
            std::swap(order[i], order[rnd(static_cast<uint32_t>(i + 1))]);
        }
        const uint32_t now = 100 + static_cast<uint32_t>(rounds);
        struct Cell { WalkNode* node; float size; };
        static Cell queue[kMax];
        auto add = [&](WalkNode* parent, float x, float y, float size) {
            WalkNode* n = nodes + order[count];
            const float box[6] = {x, y, 0, x + size, y + size, 0};
            std::memcpy(n->min, box, 12);
            std::memcpy(n->max, box + 3, 12);
            n->visited = rnd(20) == 0 ? now : now - 1;
            n->parent = parent;
            n->level = parent ? static_cast<uint8_t>(parent->level + 1) : 0;
            n->list = list;
            n->place = -1;
            queue[count++] = {n, size};
            return n;
        };
        for (int y = 0; y < side; ++y) {
            for (int x = 0; x < side; ++x) {
                WalkNode* n = add(nullptr, static_cast<float>(x * 20 - side * 10), static_cast<float>(y * 20 - side * 10), 20);
                n->place = static_cast<int>(list[1] - list[0]);
                *list[1]++ = n;
            }
        }
        for (int i = 0; i < count; ++i) {
            const Cell c = queue[i];
            for (int k = 0; k < 4 && c.node->level < 4 && count < kMax; ++k) {
                if (rnd(5) < 2) {
                    c.node->child[k] = add(c.node, c.node->min[0] + static_cast<float>(k & 1) * c.size * 0.5f,
                                           c.node->min[1] + static_cast<float>(k >> 1) * c.size * 0.5f, c.size * 0.5f);
                    ++c.node->children;
                }
            }
        }
        alignas(8) float polygon[16]{};
        const float focus[2] = {static_cast<float>(rnd(100)) - 50, static_cast<float>(rnd(100)) - 50};
        for (int i = 0; i < 3; ++i) {
            polygon[2 * i] = focus[0] + static_cast<float>(rnd(300)) - 150;
            polygon[2 * i + 1] = focus[1] + static_cast<float>(rnd(300)) - 150;
        }
        const int corners = 3;
        std::memcpy(reinterpret_cast<uint8_t*>(polygon) + 0x28, &corners, 4);
        const float ranges[5] = {FLT_MAX, 16384, 4096, 256, 16};
        const int rootCount = static_cast<int>(list[1] - list[0]);
        std::memcpy(saved, nodes, sizeof(WalkNode) * kMax);
        std::memcpy(savedRoots, roots, sizeof(roots));
        int wantCount = 0;
        ptrdiff_t wantLeft = 0;
        for (int v = 0; v < 2; ++v) {
            std::memcpy(nodes, saved, sizeof(WalkNode) * kMax);
            std::memcpy(roots, savedRoots, sizeof(roots));
            list[1] = roots + rootCount;
            g_removedCount = 0;
            *frame[v] = now;
            for (int i = 0; i < kMax; ++i) {
                _mm_clflush(reinterpret_cast<const uint8_t*>(nodes + i));
                _mm_clflush(reinterpret_cast<const uint8_t*>(nodes + i) + 0x6F);
            }
            _mm_mfence();
            QueryPerformanceCounter(&t0);
            reinterpret_cast<Run>(images[v] + kWalk)(list, polygon, focus, ranges);
            QueryPerformanceCounter(&t1);
            ticks[v] += static_cast<double>(t1.QuadPart - t0.QuadPart);
            if (v == 0) {
                wantCount = g_removedCount;
                wantLeft = list[1] - list[0];
                std::memcpy(wantRemoved, g_removed, sizeof(wantRemoved));
                std::memcpy(want, nodes, sizeof(WalkNode) * kMax);
                std::memcpy(wantRoots, roots, sizeof(roots));
            }
        }
        CHECK(g_removedCount == wantCount && list[1] - list[0] == wantLeft &&
                  std::memcmp(g_removed, wantRemoved, sizeof(wantRemoved[0]) * static_cast<size_t>(wantCount)) == 0 &&
                  std::memcmp(nodes, want, sizeof(WalkNode) * kMax) == 0 && std::memcmp(roots, wantRoots, sizeof(roots)) == 0,
              "the walk differs");
        removals += wantCount;
        kept += count - wantCount;
    }
    CHECK(removals > 10000 && kept > 10000, "walk input is one-sided");
    std::printf("Root walk, cold: engine %.1f us, patched %.1f us\n", ticks[0] * 1e6 / static_cast<double>(freq.QuadPart) / rounds,
                ticks[1] * 1e6 / static_cast<double>(freq.QuadPart) / rounds);

    // The search for a grid cell's root runs in the middle of a function: enter it with the same stack layout
    // (box at rsp+0x70, list in r14, rbp = rsp+0x100) and leave at its two exits.
    const uint8_t exitFound[19] = {0x48, 0x89, 0xD8, 0x48, 0x81, 0xC4, 0x00, 0x02, 0x00, 0x00, 0x41, 0x5E, 0x5D, 0x5B, 0xC3, 0xCC, 0xCC, 0xCC, 0xCC};
    const uint8_t enter[49] = {0x53, 0x55, 0x41, 0x56, 0x48, 0x81, 0xEC, 0x00, 0x02, 0x00, 0x00, 0x49, 0x89, 0xCE,
                               0x48, 0x8D, 0xAC, 0x24, 0x00, 0x01, 0x00, 0x00, 0x0F, 0x10, 0x02, 0x0F, 0x11, 0x44, 0x24, 0x70,
                               0xF2, 0x0F, 0x10, 0x4A, 0x10, 0xF2, 0x0F, 0x11, 0x8C, 0x24, 0x80, 0x00, 0x00, 0x00, 0x90, 0x90, 0x90, 0x48, 0xB8};
    using Find = WalkNode* (*)(WalkNode*** list, const float* box);
    Find find[2];
    for (int v = 0; v < 2; ++v) {
        uint8_t* code = images[v] + RVA_ASM_ROOT_SEARCH;
        std::memcpy(code + 0x13A, exitFound, sizeof(exitFound));
        const uint8_t none[7] = {0x31, 0xDB, 0xE9, 0xCA, 0x00, 0x00, 0x00};  // xor ebx, ebx; jmp the other exit
        std::memcpy(code + 0x69, none, sizeof(none));
        uint8_t* start = images[v] + kWalk + 0x40;  // not needed any more
        std::memcpy(start, enter, sizeof(enter));
        Put(start, sizeof(enter), code);
        const uint8_t go[2] = {0xFF, 0xE0};
        std::memcpy(start + sizeof(enter) + 8, go, 2);
        find[v] = reinterpret_cast<Find>(start);
    }
    WalkNode** list[3] = {roots, roots, roots + kMax};
    int found = 0, missed = 0;
    for (int round = 0; round < 200000; ++round) {
        const float x = static_cast<float>(rnd(20)) * 20 - 200, y = static_cast<float>(rnd(20)) * 20 - 200;
        const float box[6] = {x, y, 0, x + 20, y + 20, 0};
        WalkNode* node = find[0](list, box);
        CHECK(find[1](list, box) == node, "the root search differs");
        found += node != nullptr;
        missed += node == nullptr;
        if (!node) {
            node = nodes + (list[1] - list[0]);
            for (WalkNode** it = list[0]; it != list[1]; ++it) {  // a free one
                if (*it == node) {
                    node = nodes + (node - nodes + 401) % kMax;
                    it = list[0] - 1;
                }
            }
            std::memcpy(node->min, box, 12);
            std::memcpy(node->max, box + 3, 12);
            *list[1]++ = node;
        } else if (rnd(3) == 0) {
            *std::find(list[0], list[1], node) = list[1][-1];
            --list[1];
        }
    }
    CHECK(found > 10000 && missed > 10000, "root search input is one-sided");
    _aligned_free(nodes);
    std::free(saved);
    std::free(want);
    VirtualFree(patched, 0, MEM_RELEASE);
    return 0;
}

// The scenery detail patch on the real WorldOfTanks.exe, mapped as an image (copy-on-write).
static int CheckSceneryDetail(const char* exeArg) {
    using scenery_detail::Result;
    wchar_t path[MAX_PATH]{};
    CHECK(MultiByteToWideChar(CP_UTF8, 0, exeArg, -1, path, MAX_PATH) > 0, "Invalid --check-scenery-detail path");
    HMODULE image = LoadLibraryExW(path, nullptr, LOAD_LIBRARY_AS_IMAGE_RESOURCE);
    CHECK(image != nullptr, "Could not map WorldOfTanks.exe as an image");
    uint8_t* base = reinterpret_cast<uint8_t*>(reinterpret_cast<uintptr_t>(image) & ~static_cast<uintptr_t>(3));
    auto poke = [&](uint32_t rva, const void* bytes, size_t n) {
        DWORD old = 0, dummy = 0;
        const bool ok = VirtualProtect(base + rva, n, PAGE_READWRITE, &old) != 0;
        if (ok) {
            std::memcpy(base + rva, bytes, n);
            VirtualProtect(base + rva, n, old, &dummy);
        }
        return ok;
    };
    auto u32 = [&](uint32_t rva) { uint32_t v; std::memcpy(&v, base + rva, 4); return v; };
    auto f32 = [&](uint32_t rva) { float v; std::memcpy(&v, base + rva, 4); return v; };
    CHECK(scenery_detail::Check(base) == Result::Stock, "stock WorldOfTanks.exe does not match the scenery detail sites");

    uint8_t* stockImage = ExecutableCopy(base);
    uint8_t* stockCode = ExecutableCopy(base);
    CHECK(stockImage != nullptr && stockCode != nullptr, "VirtualAlloc failed");

    // One foreign value: nothing is written.
    const float foreign = 1.0f, padding = 0.0f;
    const uint32_t farSlot3 = RVA_ASM_SPLIT_TABLES[1] + 12;
    CHECK(poke(farSlot3, &foreign, 4), "could not edit the mapped image");
    CHECK(scenery_detail::Apply(base) == Result::Mismatch, "a foreign byte must stop the scenery detail patch");
    CHECK(u32(RVA_ASM_ATLAS_SIZE[1] + 6) == 0x1000u && f32(RVA_ASM_SPLIT_TABLES[0] + 4) == 1024.0f,
          "a refused scenery detail patch wrote something");
    CHECK(poke(farSlot3, &padding, 4), "could not restore the mapped image");

    CHECK(scenery_detail::Apply(base) == Result::Applied, "scenery detail patch did not apply");
    CHECK(u32(RVA_PATCH_E_ASM + 4) == 310u && u32(RVA_PATCH_E_ASM + 8) == 32u && base[RVA_PATCH_E_ASM + 0x1c] == 3,
          "highest-quality ASM preset not widened");
    CHECK(f32(RVA_ASM_SPLIT_TABLES[0] + 4) == 16384.0f && f32(RVA_ASM_SPLIT_TABLES[0] + 8) == 4096.0f &&
              f32(RVA_ASM_SPLIT_TABLES[1] + 4) == 2560000.0f && f32(RVA_ASM_SPLIT_TABLES[1] + 8) == 640000.0f &&
              f32(RVA_ASM_SPLIT_TABLES[1] + 12) == 160000.0f,
          "split rings not widened");
    CHECK(u32(RVA_ASM_ATLAS_SIZE[0] + 1) == 0x4000u && u32(RVA_ASM_ATLAS_SIZE[1] + 6) == 0x3000u, "atlas not 16384x12288");
    int32_t disp = 0;
    std::memcpy(&disp, base + RVA_ASM_RADIUS_LOAD + 4, 4);
    CHECK(f32(static_cast<uint32_t>(RVA_ASM_RADIUS_LOAD + 8 + disp)) == 1.0f, "near radius still doubles");
    CHECK(CheckIndexBuild(stockImage, base) == 0, "the patched index build differs from the engine's");
    CHECK(CheckBoxTest(stockImage, base) == 0, "the patched box test differs from the engine's");
    CHECK(CheckRootWalk(stockImage, stockCode) == 0, "the patched tree walk differs from the engine's");
    VirtualFree(stockCode, 0, MEM_RELEASE);
    VirtualFree(stockImage, 0, MEM_RELEASE);
    CHECK(scenery_detail::Check(base) == Result::AlreadyApplied && scenery_detail::Apply(base) == Result::AlreadyApplied,
          "a second scenery detail patch must change nothing");
    FreeLibrary(image);
    std::printf("[PASS] Scenery distance detail patch on the real WorldOfTanks.exe\n");
    return 0;
}

using PFN_Map = HRESULT(STDMETHODCALLTYPE*)(ID3D11DeviceContext*, ID3D11Resource*, UINT, D3D11_MAP, UINT, D3D11_MAPPED_SUBRESOURCE*);
static PFN_Map g_realMap = nullptr;
static D3D11_MAP g_mapType;

// Records the write that reaches Direct3D.
static HRESULT STDMETHODCALLTYPE RecordMap(ID3D11DeviceContext* ctx, ID3D11Resource* resource, UINT subresource, D3D11_MAP type,
                                           UINT flags, D3D11_MAPPED_SUBRESOURCE* out) {
    g_mapType = type;
    return g_realMap(ctx, resource, subresource, type, flags, out);
}

// Random calls on large dynamic constant buffers, against a model of what Direct3D promises: what the game reads back,
// what is really bound in all six stages, and the picture. bench = CPU time for the writes of a big battle instead.
static int CheckBoneUploads(PFN_D3D11CreateDevice createDevice, PFN_D3DCompile compile, bool on, bool bench) {
    constexpr UINT kSize = 12288, kSlots = 14;
    ID3D11Device* device = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    CHECK_HR(createDevice(TestAdapter(), kDriver, nullptr, 0, nullptr, 0, D3D11_SDK_VERSION, &device, nullptr, &ctx),
             "Bone upload test device failed");
    auto shader = [&](const char* source, const char* profile) {
        ID3DBlob *blob = nullptr, *err = nullptr;
        if (FAILED(compile(source, std::strlen(source), "bones", nullptr, nullptr, "main", profile, 0, 0, &blob, &err)) && err) {
            std::fprintf(stderr, "%s\n", static_cast<const char*>(err->GetBufferPointer()));
        }
        SafeRelease(err);
        return blob;
    };
    ID3DBlob* vsCode = shader(
        "cbuffer A : register(b1) { float4 a[768]; } cbuffer B : register(b3) { float4 b[768]; }"
        "struct O { float4 p : SV_Position; nointerpolation float4 v : V; };"
        "O main(uint i : SV_VertexID) { O o; o.p = float4(i == 1 ? 3 : -1, i == 2 ? -3 : 1, 0, 1);"
        "  o.v = float4(a[0].x, a[767].w, b[0].x, b[767].w); return o; }", "vs_5_0");
    ID3DBlob* psCode = shader(
        "cbuffer A : register(b2) { float4 a[768]; } struct I { float4 p : SV_Position; nointerpolation float4 v : V; };"
        "struct O { float4 v : SV_Target0; float4 a : SV_Target1; };"
        "O main(I i) { O o; o.v = i.v; o.a = float4(a[0].x, a[767].w, 0, 1); return o; }", "ps_5_0");
    CHECK(vsCode && psCode, "Could not compile the bone upload shaders");
    ID3D11VertexShader* vs = nullptr;
    ID3D11PixelShader* ps = nullptr;
    CHECK_HR(device->CreateVertexShader(vsCode->GetBufferPointer(), vsCode->GetBufferSize(), nullptr, &vs), "CreateVertexShader failed");
    CHECK_HR(device->CreatePixelShader(psCode->GetBufferPointer(), psCode->GetBufferSize(), nullptr, &ps), "CreatePixelShader failed");

    const D3D11_TEXTURE2D_DESC td{1, 1, 1, 1, DXGI_FORMAT_R32G32B32A32_FLOAT, {1, 0}, D3D11_USAGE_DEFAULT, D3D11_BIND_RENDER_TARGET, 0, 0};
    D3D11_TEXTURE2D_DESC rd = td;
    rd.Usage = D3D11_USAGE_STAGING;
    rd.BindFlags = 0;
    rd.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    ID3D11Texture2D *targets[2] = {}, *picture = nullptr;
    ID3D11RenderTargetView* rtvs[2] = {};
    for (int i = 0; i < 2; ++i) {
        CHECK_HR(device->CreateTexture2D(&td, nullptr, &targets[i]), "CreateTexture2D failed");
        CHECK_HR(device->CreateRenderTargetView(targets[i], nullptr, &rtvs[i]), "CreateRenderTargetView failed");
    }
    CHECK_HR(device->CreateTexture2D(&rd, nullptr, &picture), "CreateTexture2D(staging) failed");

    // 0 to 2 are large enough to be spread, 3 is not.
    constexpr int kBuffers = 4;
    const UINT sizes[kBuffers] = {kSize, kSize, 16384, 4096};
    ID3D11Buffer *buffers[kBuffers] = {}, *staging = nullptr, *source = nullptr;
    float content[kBuffers][2] = {};  // the first float and the last one that the shaders read
    auto last = [&](int b) { return (sizes[b] < kSize ? sizes[b] : kSize) / 4 - 1; };
    for (int b = 0; b < kBuffers; ++b) {
        const std::vector<float> zero(sizes[b] / 4);
        const D3D11_SUBRESOURCE_DATA init{zero.data(), 0, 0};
        const D3D11_BUFFER_DESC desc{sizes[b], D3D11_USAGE_DYNAMIC, D3D11_BIND_CONSTANT_BUFFER, D3D11_CPU_ACCESS_WRITE, 0, 0};
        CHECK_HR(device->CreateBuffer(&desc, &init, &buffers[b]), "CreateBuffer failed");
    }
    const D3D11_BUFFER_DESC stagingDesc{16384, D3D11_USAGE_STAGING, 0, D3D11_CPU_ACCESS_READ, 0, 0};
    const D3D11_BUFFER_DESC sourceDesc{kSize, D3D11_USAGE_DEFAULT, D3D11_BIND_CONSTANT_BUFFER, 0, 0, 0};
    CHECK_HR(device->CreateBuffer(&stagingDesc, nullptr, &staging), "CreateBuffer(staging) failed");
    CHECK_HR(device->CreateBuffer(&sourceDesc, nullptr, &source), "CreateBuffer(default) failed");

    const D3D11_VIEWPORT viewport{0, 0, 1, 1, 0, 1};
    auto setUp = [&](ID3D11DeviceContext* c) {
        c->VSSetShader(vs, nullptr, 0);
        c->PSSetShader(ps, nullptr, 0);
        c->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        c->RSSetViewports(1, &viewport);
        c->OMSetRenderTargets(2, rtvs, nullptr);
    };
    setUp(ctx);

    if (bench) {  // the buffer sizes of a recorded battle frame: 57 % bones
        constexpr int kWrites = 4200, kFrames = 240;
        ID3D11Query* done[3] = {};
        const D3D11_QUERY_DESC qd{D3D11_QUERY_EVENT, 0};
        for (ID3D11Query*& q : done) CHECK_HR(device->CreateQuery(&qd, &q), "CreateQuery failed");
        const std::vector<char> bones(kSize, 1);
        LARGE_INTEGER frequency, begin, end;
        QueryPerformanceFrequency(&frequency);
        double times[kFrames];
        for (int f = 0; f < kFrames; ++f) {
            BOOL ready = FALSE;
            if (f >= 3) while (ctx->GetData(done[f % 3], &ready, sizeof(ready), 0) != S_OK) YieldProcessor();
            QueryPerformanceCounter(&begin);
            for (int i = 0; i < kWrites; ++i) {
                const int b = i % 7 < 4 ? 0 : 3;
                D3D11_MAPPED_SUBRESOURCE m{};
                CHECK_HR(ctx->Map(buffers[b], 0, D3D11_MAP_WRITE_DISCARD, 0, &m), "Map failed");
                std::memcpy(m.pData, bones.data(), b ? 900 : kSize);
                ctx->Unmap(buffers[b], 0);
                ctx->VSSetConstantBuffers(b ? 1 : 3, 1, &buffers[b]);
                ctx->Draw(3, 0);
            }
            QueryPerformanceCounter(&end);
            times[f] = 1000.0 * static_cast<double>(end.QuadPart - begin.QuadPart) / static_cast<double>(frequency.QuadPart);
            ctx->End(done[f % 3]);
            ctx->Flush();
        }
        std::sort(times + 40, times + kFrames);
        std::printf("SpreadBoneUploads=%d: %.3f ms of CPU time per frame for %d writes and draws (middle of %d frames)\n",
                    on, times[(40 + kFrames) / 2], kWrites, kFrames - 40);
        return 0;
    }

    // The way behind the proxy, to see what is really bound.
    ID3D11Device* realDevice = nullptr;
    ID3D11DeviceContext* real = nullptr;
    buffers[0]->GetDevice(&realDevice);
    realDevice->GetImmediateContext(&real);
    CHECK(real && real != ctx, "Could not reach the real context");

    using Set = void (STDMETHODCALLTYPE ID3D11DeviceContext::*)(UINT, UINT, ID3D11Buffer* const*);
    using Get = void (STDMETHODCALLTYPE ID3D11DeviceContext::*)(UINT, UINT, ID3D11Buffer**);
    const Set sets[6] = {&ID3D11DeviceContext::VSSetConstantBuffers, &ID3D11DeviceContext::PSSetConstantBuffers,
                         &ID3D11DeviceContext::GSSetConstantBuffers, &ID3D11DeviceContext::HSSetConstantBuffers,
                         &ID3D11DeviceContext::DSSetConstantBuffers, &ID3D11DeviceContext::CSSetConstantBuffers};
    const Get gets[6] = {&ID3D11DeviceContext::VSGetConstantBuffers, &ID3D11DeviceContext::PSGetConstantBuffers,
                         &ID3D11DeviceContext::GSGetConstantBuffers, &ID3D11DeviceContext::HSGetConstantBuffers,
                         &ID3D11DeviceContext::DSGetConstantBuffers, &ID3D11DeviceContext::CSGetConstantBuffers};
    int bound[6][kSlots];  // -1 = nothing
    for (auto& stage : bound) for (int& b : stage) b = -1;

    auto holds = [&](ID3D11DeviceContext* c, ID3D11Buffer* buffer, int b) {
        const D3D11_BOX all{0, 0, 0, sizes[b], 1, 1};
        c->CopySubresourceRegion(staging, 0, 0, 0, 0, buffer, 0, &all);
        D3D11_MAPPED_SUBRESOURCE m{};
        if (FAILED(real->Map(staging, 0, D3D11_MAP_READ, 0, &m))) return false;
        const float* at = static_cast<const float*>(m.pData);
        const bool same = at[0] == content[b][0] && at[last(b)] == content[b][1];
        real->Unmap(staging, 0);
        return same;
    };
    // The picture that the bound buffers must give: an unbound one reads as zero.
    auto drawn = [&] {
        float want[2][4] = {{0, 0, 0, 0}, {0, 0, 0, 1}};
        const int from[3] = {bound[0][1], bound[0][3], bound[1][2]};
        for (int i = 0; i < 3; ++i) {
            if (from[i] < 0) continue;
            want[i / 2][i % 2 * 2] = content[from[i]][0];
            want[i / 2][i % 2 * 2 + 1] = sizes[from[i]] < kSize ? 0 : content[from[i]][1];
        }
        for (int t = 0; t < 2; ++t) {
            real->CopyResource(picture, targets[t]);
            D3D11_MAPPED_SUBRESOURCE m{};
            if (FAILED(real->Map(picture, 0, D3D11_MAP_READ, 0, &m))) return false;
            const bool same = std::memcmp(m.pData, want[t], sizeof(want[t])) == 0;
            real->Unmap(picture, 0);
            if (!same) return false;
        }
        return true;
    };

    uint32_t random = 12345;
    auto next = [&](uint32_t n) { random = random * 1664525u + 1013904223u; return (random >> 8) % n; };
    float value = 0;
    auto write = [&](ID3D11DeviceContext* c, int b, bool discard) {
        D3D11_MAPPED_SUBRESOURCE m{};
        if (FAILED(c->Map(buffers[b], 0, discard ? D3D11_MAP_WRITE_DISCARD : D3D11_MAP_WRITE_NO_OVERWRITE, 0, &m))) return false;
        if (c == ctx && m.RowPitch != sizes[b]) return false;
        float* at = static_cast<float*>(m.pData);
        at[0] = content[b][0] = ++value;
        if (discard) at[last(b)] = content[b][1] = -value;
        c->Unmap(buffers[b], 0);
        return true;
    };
    D3D11_FEATURE_DATA_D3D11_OPTIONS options{};
    device->CheckFeatureSupport(D3D11_FEATURE_D3D11_OPTIONS, &options, sizeof(options));
    bool moved = false;  // the buffer really bound was seen to differ from the game's
    int draws = 0;
    constexpr int kSteps = 6000;
    for (int step = 0; step < kSteps; ++step) {
        const uint32_t what = next(100);
        const int b = static_cast<int>(next(kBuffers));
        if (what < 40) {
            CHECK(write(ctx, b, true), "Map(DISCARD) failed");
        } else if (what < 60) {
            const UINT stage = next(6), start = next(4), count = 1 + next(3);
            ID3D11Buffer* set[3];
            for (UINT i = 0; i < count; ++i) {
                const int pick = static_cast<int>(next(kBuffers + 1)) - 1;
                set[i] = pick < 0 ? nullptr : buffers[pick];
                bound[stage][start + i] = pick;
            }
            (ctx->*sets[stage])(start, count, set);
        } else if (what < 85) {
            ctx->Draw(3, 0);
            CHECK(drawn(), "A draw read the wrong constants");
            ++draws;
        } else if (what < 88) {
            CHECK(holds(ctx, buffers[b], b), "A copy from the buffer has the wrong content");
        } else if (what < 90 && b < 2) {
            std::vector<float> fresh(kSize / 4);
            fresh[0] = ++value;
            fresh[last(b)] = -value;
            real->UpdateSubresource(source, 0, nullptr, fresh.data(), 0, 0);
            ctx->CopyResource(buffers[b], source);
            content[b][0] = value;
            content[b][1] = -value;
        } else if (what < 92 && options.MapNoOverwriteOnDynamicConstantBuffer) {
            CHECK(write(ctx, b, false), "Map(NO_OVERWRITE) failed");
        } else if (what < 93) {
            D3D11_MAPPED_SUBRESOURCE m{}, again{};
            CHECK_HR(ctx->Map(buffers[b], 0, D3D11_MAP_WRITE_DISCARD, 0, &m), "Map failed");
            // Direct3D allows this without its debug layer: the last pointer counts.
            if (SUCCEEDED(ctx->Map(buffers[b], 0, D3D11_MAP_WRITE_DISCARD, 0, &again))) m = again;
            float* at = static_cast<float*>(m.pData);
            at[0] = content[b][0] = ++value;
            at[last(b)] = content[b][1] = -value;
            ctx->Unmap(buffers[b], 0);
        } else if (what < 94) {
            ctx->ClearState();
            for (auto& stage : bound) for (int& slot : stage) slot = -1;
            setUp(ctx);
        } else if (what < 96) {
            // A command list that reads the buffer and then writes it.
            ID3D11DeviceContext* deferred = nullptr;
            ID3D11CommandList* list = nullptr;
            CHECK_HR(device->CreateDeferredContext(0, &deferred), "CreateDeferredContext failed");
            setUp(deferred);
            deferred->VSSetConstantBuffers(1, 1, &buffers[b]);
            deferred->Draw(3, 0);
            const float before[2] = {content[b][0], sizes[b] < kSize ? 0 : content[b][1]};
            CHECK(write(deferred, b, true), "Map on a deferred context failed");
            CHECK_HR(deferred->FinishCommandList(FALSE, &list), "FinishCommandList failed");
            const bool restore = next(2) != 0;
            ctx->ExecuteCommandList(list, restore);
            real->CopyResource(picture, targets[0]);
            D3D11_MAPPED_SUBRESOURCE m{};
            CHECK_HR(real->Map(picture, 0, D3D11_MAP_READ, 0, &m), "Map(picture) failed");
            const bool same = std::memcmp(m.pData, before, sizeof(before)) == 0;
            real->Unmap(picture, 0);
            CHECK(same, "A command list read the wrong constants");
            if (!restore) {
                for (auto& stage : bound) for (int& slot : stage) slot = -1;
                setUp(ctx);
            }
            list->Release();
            deferred->Release();
        } else {
            for (int stage = 0; stage < 6; ++stage) {
                ID3D11Buffer *game[kSlots], *actual[kSlots];
                (ctx->*gets[stage])(0, kSlots, game);
                (real->*gets[stage])(0, kSlots, actual);
                for (UINT slot = 0; slot < kSlots; ++slot) {
                    const int want = bound[stage][slot];
                    CHECK(game[slot] == (want < 0 ? nullptr : buffers[want]), "The game got another buffer back than it bound");
                    CHECK((want < 0) == !actual[slot], "A slot is bound that the game cleared, or the other way round");
                    if (want >= 0) CHECK(holds(real, actual[slot], want), "A bound buffer has the wrong content");
                    moved |= actual[slot] != game[slot];
                    SafeRelease(game[slot]);
                    SafeRelease(actual[slot]);
                }
            }
        }
    }
    CHECK(draws > 1000, "Too few draws");
    CHECK(moved == on, on ? "No write went to a copy" : "SpreadBoneUploads is off, yet a copy was bound");

    // A write that keeps the rest, right after a copy: the graphics card may not have got to what was queued before it.
    for (int from = 0; from < 2; ++from) {
        int lost = 0;
        for (int i = 0; i < 50; ++i) {
            CHECK(write(ctx, 0, true), "Map failed");
            const D3D11_BOX all{0, 0, 0, kSize, 1, 1};
            if (from) ctx->CopySubresourceRegion(source, 0, 0, 0, 0, buffers[0], 0, &all);
            CHECK(write(ctx, 0, false), "Map failed");
            lost += !holds(ctx, buffers[0], 0);
        }
        CHECK(!lost, "A NO_OVERWRITE write got lost");
    }

    // While the game has the graphics card skip everything.
    ID3D11Predicate *never = nullptr, *set = nullptr;
    const D3D11_QUERY_DESC neverDesc{D3D11_QUERY_OCCLUSION_PREDICATE, 0};
    CHECK_HR(device->CreatePredicate(&neverDesc, &never), "CreatePredicate failed");
    ctx->Begin(never);
    ctx->End(never);
    CHECK(write(ctx, 0, true) && write(ctx, 0, true), "Map failed");
    ctx->SetPredication(never, FALSE);
    ctx->CopyResource(source, buffers[0]);
    BOOL skipIf = TRUE;
    ctx->GetPredication(&set, &skipIf);
    CHECK(set == never && !skipIf, "The predicate changed");
    set->Release();
    ctx->SetPredication(nullptr, FALSE);
    never->Release();
    CHECK(holds(ctx, buffers[0], 0), "A write got lost while the graphics card skipped everything");

    // The game may make its buffer anew for each battle.
    for (int i = 0; i < 9; ++i) {
        const D3D11_BUFFER_DESC desc{kSize, D3D11_USAGE_DYNAMIC, D3D11_BIND_CONSTANT_BUFFER, D3D11_CPU_ACCESS_WRITE, 0, 0};
        ID3D11Buffer *bones = nullptr, *bound = nullptr;
        CHECK_HR(device->CreateBuffer(&desc, nullptr, &bones), "CreateBuffer failed");
        ctx->VSSetConstantBuffers(3, 1, &bones);
        bool spread = false;
        for (int k = 0; k < 2; ++k) {
            D3D11_MAPPED_SUBRESOURCE m{};
            CHECK_HR(ctx->Map(bones, 0, D3D11_MAP_WRITE_DISCARD, 0, &m), "Map failed");
            ctx->Unmap(bones, 0);
            real->VSGetConstantBuffers(3, 1, &bound);
            spread |= bound != bones;
            bound->Release();
        }
        CHECK(spread == on, "A later buffer is not spread");
        ctx->VSSetConstantBuffers(3, 1, &buffers[1]);
        bones->Release();
    }

    // More writes than there are copies, before the graphics card has read the first.
    const UINT slot0 = 1, slot1 = 3;
    {
        constexpr int kPixels = 1500;
        D3D11_TEXTURE2D_DESC wide = td;
        wide.Width = kPixels;
        ID3D11Texture2D *row = nullptr, *rowRead = nullptr;
        ID3D11RenderTargetView* rowView = nullptr;
        CHECK_HR(device->CreateTexture2D(&wide, nullptr, &row), "CreateTexture2D(row) failed");
        CHECK_HR(device->CreateRenderTargetView(row, nullptr, &rowView), "CreateRenderTargetView(row) failed");
        wide.Usage = D3D11_USAGE_STAGING;
        wide.BindFlags = 0;
        wide.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        CHECK_HR(device->CreateTexture2D(&wide, nullptr, &rowRead), "CreateTexture2D(row staging) failed");
        ctx->ClearState();
        setUp(ctx);
        ctx->OMSetRenderTargets(1, &rowView, nullptr);
        ctx->VSSetConstantBuffers(slot0, 1, &buffers[0]);
        const float before = value;
        void** mapSlot = *reinterpret_cast<void***>(real) + 14;  // ID3D11DeviceContext::Map
        DWORD oldProtect = 0;
        CHECK(VirtualProtect(mapSlot, sizeof(void*), PAGE_READWRITE, &oldProtect), "VirtualProtect failed");
        g_realMap = reinterpret_cast<PFN_Map>(*mapSlot);
        *mapSlot = reinterpret_cast<void*>(&RecordMap);
        int discards = 0;
        for (int i = 0; i < kPixels; ++i) {
            const D3D11_VIEWPORT pixel{static_cast<float>(i), 0, 1, 1, 0, 1};
            ctx->RSSetViewports(1, &pixel);
            D3D11_MAPPED_SUBRESOURCE m{};
            CHECK_HR(ctx->Map(buffers[0], 0, D3D11_MAP_WRITE_DISCARD, 0, &m), "Map failed");
            float* to = static_cast<float*>(m.pData);
            to[0] = ++value;
            to[last(0)] = -value;
            content[0][0] = value;
            content[0][1] = -value;
            discards += g_mapType == D3D11_MAP_WRITE_DISCARD;
            ctx->Unmap(buffers[0], 0);
            ctx->Draw(3, 0);
        }
        *mapSlot = reinterpret_cast<void*>(g_realMap);
        VirtualProtect(mapSlot, sizeof(void*), oldProtect, &oldProtect);
        CHECK(discards == kPixels, "A write went to memory that an earlier draw may still read");
        real->CopyResource(rowRead, row);
        D3D11_MAPPED_SUBRESOURCE m{};
        CHECK_HR(real->Map(rowRead, 0, D3D11_MAP_READ, 0, &m), "Map(row) failed");
        const float* at = static_cast<const float*>(m.pData);
        int wrong = 0;
        for (int i = 0; i < kPixels; ++i) {
            const float want = before + 1 + static_cast<float>(i);
            wrong += at[i * 4] != want || at[i * 4 + 1] != -want;
        }
        real->Unmap(rowRead, 0);
        CHECK(!wrong, "A draw read constants that were written after it");
        rowRead->Release();
        rowView->Release();
        row->Release();
        ctx->ClearState();
    }

    // The references the game gets must be its own: one more per Get, none left over.
    ctx->VSSetConstantBuffers(slot0, 1, &buffers[0]);
    ID3D11Buffer *got = nullptr, *bound0 = nullptr;
    for (int i = 0; i < 2 && (!bound0 || bound0 == buffers[0]); ++i) {  // one copy of the eight is the game's own buffer
        CHECK(write(ctx, 0, true), "Map failed");
        SafeRelease(bound0);
        real->VSGetConstantBuffers(slot0, 1, &bound0);  // the copy, which must not keep the game's reference either
    }
    buffers[0]->AddRef();
    const ULONG refs = buffers[0]->Release() - !on;
    CHECK((bound0 != buffers[0]) == on, "The last write did not go to a copy");
    bound0->AddRef();
    const ULONG copyRefs = bound0->Release();
    ctx->VSGetConstantBuffers(slot0, 1, &got);
    CHECK(got == buffers[0] && got->Release() == refs + !on, "VSGetConstantBuffers leaks or loses a reference");
    bound0->AddRef();
    CHECK(bound0->Release() == copyRefs, "VSGetConstantBuffers leaks or loses a reference to the copy");
    bound0->Release();

    // With the real context in hand the game can go around the proxy: its own buffer must be bound and up to date.
    ctx->VSSetConstantBuffers(slot1, 1, &buffers[1]);
    for (int i = 0; i < 3; ++i) CHECK(write(ctx, 0, true) && write(ctx, 1, true), "Map failed");
    ID3D11DeviceContext1* unseen = nullptr;
    CHECK_HR(ctx->QueryInterface(__uuidof(ID3D11DeviceContext1), reinterpret_cast<void**>(&unseen)), "No ID3D11DeviceContext1");
    for (int i = 0; i < 2; ++i) {
        for (int round = 0; round < 3; ++round) {
            real->VSGetConstantBuffers(i ? slot1 : slot0, 1, &got);
            CHECK(got == buffers[i], "The game's own buffer is not bound after it got the real context");
            got->Release();
            CHECK(holds(real, buffers[i], i), "The game's own buffer is out of date after it got the real context");
            CHECK(write(round ? ctx : unseen, i, true), "Map failed");
        }
    }
    unseen->Release();

    // The same right after the first write, by every way to the real context, from this thread and from another one. Also
    // after the game copied from its buffer: the copy that put it back may still be to come.
    const GUID device5 = {0x8ffde202, 0xa0e7, 0x45df, {0x9e, 0x01, 0xe8, 0x37, 0x80, 0x1b, 0x5e, 0xa0}};  // ID3D11Device5
    for (int test = 0; test < 12; ++test) {
        const int way = test % 3;
        const bool otherThread = test / 3 & 1, copiedFrom = test >= 6;
        ID3D11Device* device2 = nullptr;
        ID3D11DeviceContext* ctx2 = nullptr;
        CHECK_HR(createDevice(TestAdapter(), kDriver, nullptr, 0, nullptr, 0, D3D11_SDK_VERSION, &device2, nullptr, &ctx2),
                 "Second device failed");
        const D3D11_BUFFER_DESC bonesDesc{kSize, D3D11_USAGE_DYNAMIC, D3D11_BIND_CONSTANT_BUFFER, D3D11_CPU_ACCESS_WRITE, 0, 0};
        ID3D11Buffer *bones2 = nullptr, *read2 = nullptr;
        CHECK_HR(device2->CreateBuffer(&bonesDesc, nullptr, &bones2), "CreateBuffer failed");
        CHECK_HR(device2->CreateBuffer(&stagingDesc, nullptr, &read2), "CreateBuffer failed");
        ctx2->VSSetConstantBuffers(3, 1, &bones2);
        ID3D11Buffer* large[2] = {};  // copies between these keep the graphics card busy
        const D3D11_BUFFER_DESC largeDesc{64u << 20, D3D11_USAGE_DEFAULT, D3D11_BIND_VERTEX_BUFFER, 0, 0, 0};
        for (ID3D11Buffer*& b : large) CHECK_HR(device2->CreateBuffer(&largeDesc, nullptr, &b), "CreateBuffer failed");
        float wrote = 0;
        auto write2 = [&] {
            D3D11_MAPPED_SUBRESOURCE m{};
            if (FAILED(ctx2->Map(bones2, 0, D3D11_MAP_WRITE_DISCARD, 0, &m))) return false;
            std::fill_n(static_cast<float*>(m.pData), kSize / 4, ++wrote);
            ctx2->Unmap(bones2, 0);
            return true;
        };
        auto request = [&]() -> ID3D11DeviceContext1* {
            ID3D11DeviceContext1* got1 = nullptr;
            auto ask = [&] {
                ID3D11Device1* device1 = nullptr;
                if (way == 0) {
                    ctx2->QueryInterface(__uuidof(ID3D11DeviceContext1), reinterpret_cast<void**>(&got1));
                } else if (SUCCEEDED(device2->QueryInterface(way == 1 ? __uuidof(ID3D11Device1) : device5, reinterpret_cast<void**>(&device1)))) {
                    device1->GetImmediateContext1(&got1);
                    device1->Release();
                }
            };
            if (otherThread) std::thread(ask).join(); else ask();
            return got1;
        };
        for (int i = 0; i < 3; ++i) CHECK(write2(), "Map failed");
        for (int i = 0; i < 4; ++i) ctx2->CopyResource(large[0], large[1]);
        if (copiedFrom) ctx2->CopySubresourceRegion(read2, 0, 0, 0, 0, bones2, 0, nullptr);
        for (int round = 0; round < 2; ++round) {
            ID3D11DeviceContext1* direct = request();
            if (!direct && on && otherThread && !round) {  // refused, until the thread that draws binds a constant buffer
                ctx2->VSSetConstantBuffers(3, 1, &bones2);
                direct = request();
            }
            CHECK(direct, "No ID3D11DeviceContext1");
            D3D11_MAPPED_SUBRESOURCE m{};
            CHECK_HR(direct->Map(bones2, 0, D3D11_MAP_WRITE_NO_OVERWRITE, 0, &m), "Map(NO_OVERWRITE) failed");
            *static_cast<float*>(m.pData) = -wrote;  // no copy still to come may undo this
            direct->Unmap(bones2, 0);
            direct->CopySubresourceRegion(read2, 0, 0, 0, 0, bones2, 0, nullptr);
            CHECK_HR(direct->Map(read2, 0, D3D11_MAP_READ, 0, &m), "Map(read) failed");
            const float* is = static_cast<const float*>(m.pData);
            const bool same = is[0] == -wrote && is[1] == wrote;
            direct->Unmap(read2, 0);
            CHECK(same, "The real context was handed out while the game's buffer was out of date");
            direct->Release();
            ctx2->VSSetConstantBuffers(3, 1, &bones2);
            CHECK(write2(), "Map failed");
        }
        for (ID3D11Buffer* b : large) b->Release();
        read2->Release();
        bones2->Release();
        ctx2->Release();
        device2->Release();
    }
    std::printf("[PASS] Bone uploads (%s): %d random calls, %d draws\n", on ? "copies" : "stock", kSteps, draws);
    for (ID3D11Buffer* b : buffers) b->Release();
    SafeRelease(staging);
    SafeRelease(source);
    SafeRelease(picture);
    for (int i = 0; i < 2; ++i) {
        SafeRelease(rtvs[i]);
        SafeRelease(targets[i]);
    }
    SafeRelease(vs);
    SafeRelease(ps);
    SafeRelease(vsCode);
    SafeRelease(psCode);
    SafeRelease(real);
    SafeRelease(realDevice);
    ctx->Release();
    device->Release();
    return 0;
}

using PFN_GetData = HRESULT(STDMETHODCALLTYPE*)(ID3D11DeviceContext*, ID3D11Asynchronous*, void*, UINT, UINT);
static PFN_GetData g_realGetData = nullptr;
static UINT g_pollFlags[4];
static UINT g_pollCount = 0;

// Records the flags that reach Direct3D and answers "not ready" three times.
static HRESULT STDMETHODCALLTYPE RecordGetData(ID3D11DeviceContext* ctx, ID3D11Asynchronous* query, void* data,
                                               UINT size, UINT flags) {
    if (g_pollCount < 4) g_pollFlags[g_pollCount] = flags;
    if (g_pollCount++ < 3) return S_FALSE;
    return g_realGetData(ctx, query, data, size, 0);
}

static int CheckQueryPolls(PFN_D3D11CreateDevice createDevice) {
    QueryPolls polls;
    int q[QueryPolls::kCapacity + 1]{};
    CHECK(polls.MayFlush(&q[0]), "The first poll must flush");
    polls.NotePending(&q[0]);
    for (uint32_t i = 1; i < QueryPolls::kFlushEvery; ++i) {
        CHECK(!polls.MayFlush(&q[0]), "A retry must not flush");
        polls.NotePending(&q[0]);
    }
    CHECK(polls.MayFlush(&q[0]), "Every 256th poll must flush");
    polls.NotePending(&q[0]);
    CHECK(!polls.MayFlush(&q[0]) && polls.MayFlush(&q[1]), "Queries must be tracked separately");
    polls.Forget(&q[0]);
    CHECK(polls.MayFlush(&q[0]), "A forgotten query must flush again");
    for (int& entry : q) polls.NotePending(&entry);
    CHECK(polls.MayFlush(&q[0]) && !polls.MayFlush(&q[1]) && !polls.MayFlush(&q[QueryPolls::kCapacity]),
          "A full table must drop one query, which then flushes");

    ID3D11Device* device = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    CHECK_HR(createDevice(TestAdapter(), kDriver, nullptr, 0, nullptr, 0, D3D11_SDK_VERSION,
                          &device, nullptr, &ctx), "Query test device failed");
    const D3D11_QUERY_DESC desc{D3D11_QUERY_EVENT, 0};
    ID3D11Query* query = nullptr;
    CHECK_HR(device->CreateQuery(&desc, &query), "CreateQuery failed");

    // The query is not wrapped, so it leads to the real context behind the proxy.
    ID3D11Device* realDevice = nullptr;
    ID3D11DeviceContext* realCtx = nullptr;
    query->GetDevice(&realDevice);
    realDevice->GetImmediateContext(&realCtx);
    CHECK(realCtx && realCtx != ctx, "Could not reach the real context");
    void** slot = *reinterpret_cast<void***>(realCtx) + 29;  // ID3D11DeviceContext::GetData
    DWORD oldProtect = 0;
    CHECK(VirtualProtect(slot, sizeof(void*), PAGE_READWRITE, &oldProtect), "VirtualProtect failed");
    g_realGetData = reinterpret_cast<PFN_GetData>(*slot);
    *slot = reinterpret_cast<void*>(&RecordGetData);

    for (int round = 0; round < 3; ++round) {  // reuse the query, as the game does
        BOOL done = FALSE;
        g_pollCount = 0;
        ctx->End(query);
        CHECK(ctx->GetData(query, &done, sizeof(done), 0) == S_FALSE, "Expected a pending query");
        g_pollCount = 0;
        ctx->End(query);  // ends again while still pending
        HRESULT hr = S_FALSE;
        const ULONGLONG deadline = GetTickCount64() + 5000;
        while (hr == S_FALSE && GetTickCount64() < deadline) hr = ctx->GetData(query, &done, sizeof(done), 0);
        CHECK(hr == S_OK && done, "A polled query never finished");
        CHECK(g_pollCount >= 4 && g_pollFlags[0] == 0, "The first poll after End must flush");
        for (int i = 1; i < 4; ++i) {
            CHECK(g_pollFlags[i] == D3D11_ASYNC_GETDATA_DONOTFLUSH, "A retry must reach Direct3D as DONOTFLUSH");
        }
    }
    *slot = reinterpret_cast<void*>(g_realGetData);
    VirtualProtect(slot, sizeof(void*), oldProtect, &oldProtect);
    SafeRelease(realCtx);
    SafeRelease(realDevice);
    SafeRelease(query);
    SafeRelease(ctx);
    SafeRelease(device);
    std::printf("[PASS] query polls: first and every 256th flush, retries do not\n");
    return 0;
}

// Draws with the game's depth pyramid shader, not zoomed in. The log then tells whether the tank probe is ready.
int CheckProbeWarmup(PFN_D3D11CreateDevice createDevice, const wchar_t* shaderPath) {
    uint8_t* code = nullptr;
    size_t size = 0;
    CHECK(ReadFileBytes(shaderPath, &code, &size), "Failed to read the depth pyramid shader");
    ID3D11Device* device = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    ID3D11PixelShader* ps = nullptr;
    CHECK_HR(createDevice(TestAdapter(), kDriver, nullptr, 0, nullptr, 0, D3D11_SDK_VERSION, &device, nullptr, &ctx), "No device");
    CHECK_HR(device->CreatePixelShader(code, size, nullptr, &ps), "Depth pyramid shader failed");
    ctx->PSSetShader(ps, nullptr, 0);
    ctx->Draw(3, 0);
    SafeRelease(ps);
    SafeRelease(ctx);
    SafeRelease(device);
    return 0;
}

// On a laptop, --hardware should use the faster card.
extern "C" {
__declspec(dllexport) DWORD NvOptimusEnablement = 1;
__declspec(dllexport) int AmdPowerXpressRequestHighPerformance = 1;
}

int PrintCard(PFN_D3D11CreateDevice pCreateDevice) {
    ID3D11Device* device = nullptr;
    CHECK_HR(pCreateDevice(TestAdapter(), kDriver, nullptr, 0, nullptr, 0, D3D11_SDK_VERSION, &device, nullptr, nullptr), "No device");
    IDXGIDevice* dxgi = nullptr;
    IDXGIAdapter* adapter = nullptr;
    DXGI_ADAPTER_DESC desc{};
    CHECK_HR(device->QueryInterface(kIID_IDXGIDevice, reinterpret_cast<void**>(&dxgi)), "No DXGI device");
    CHECK_HR(dxgi->GetAdapter(&adapter), "No adapter");
    CHECK_HR(adapter->GetDesc(&desc), "No description");
    std::printf("%u %ls\n", desc.VendorId, desc.Description);
    SafeRelease(adapter);
    SafeRelease(dxgi);
    SafeRelease(device);
    return 0;
}

int main(int argc, char** argv) {
    bool printCard = false;
    UINT expectedScale = 2;
    UINT expectedTreeScale = 0;
    bool hasTreeScale = false;
    UINT expectD32 = 0;
    wchar_t stage7PathBuf[MAX_PATH]{};
    const wchar_t* stage7Path = nullptr;

    bool checkAtlasFallback = false;
    bool checkQueryPolls = false;
    int checkBoneUploads = -1;  // SpreadBoneUploads, + 4 = measure
    int checkOwnTankSss = -1;
    int checkTrackMud = -1;
    bool checkWetAge = false;
    int checkEmptyPasses = -1;
    bool checkTankShadow = false, checkSkyLight = false, waterStock = false, checkWaterSkip = false, checkCopies = false, checkScenery = false;
    bool checkFastSurfaces = false, checkTankProbe = false, checkShadingUpscale = false;
    int checkPatches = 0;
    wchar_t emptyPassPathBuf[MAX_PATH]{};
    wchar_t probeWarmupPath[MAX_PATH]{};
    int checkFastTaa = -1;
    wchar_t fastTaaPathBuf[MAX_PATH]{};
    int checkSsrV34 = -1;
    int checkWaterSurface = -1;
    wchar_t waterPathBuf[MAX_PATH]{};
    wchar_t ssrV34PathBuf[MAX_PATH]{};
    wchar_t cinemaPathBuf[MAX_PATH]{};
    const wchar_t* cinemaPath = nullptr;
    bool printFrontCullHash = false;
    bool expectFrontCull = false;
    float expectZoomFade = -1.0f;  // ZoomFrontCullCasterVS lists the test VS, TestZoomFade = this
    bool expectRenderDoc = false;
    for (int i = 1; i < argc; ++i) {
        if (std::strcmp(argv[i], "--check-scenery-detail") == 0 && i + 1 < argc) {
            return CheckSceneryDetail(argv[i + 1]);
        }
        if (std::strcmp(argv[i], "--expected-scale") == 0 && i + 1 < argc) {
            expectedScale = static_cast<UINT>(std::strtoul(argv[++i], nullptr, 10));
        } else if (std::strcmp(argv[i], "--expected-tree-scale") == 0 && i + 1 < argc) {
            expectedTreeScale = static_cast<UINT>(std::strtoul(argv[++i], nullptr, 10));
            hasTreeScale = true;
        } else if (std::strcmp(argv[i], "--expect-d32") == 0 && i + 1 < argc) {
            expectD32 = static_cast<UINT>(std::strtoul(argv[++i], nullptr, 10));
        } else if (std::strcmp(argv[i], "--print-front-cull-vs-hash") == 0) {
            printFrontCullHash = true;
        } else if (std::strcmp(argv[i], "--expect-front-cull") == 0) {
            expectFrontCull = true;
        } else if (std::strcmp(argv[i], "--expect-zoom-fade") == 0 && i + 1 < argc) {
            expectZoomFade = static_cast<float>(std::atof(argv[++i]));
        } else if (std::strcmp(argv[i], "--expect-renderdoc") == 0) {
            expectRenderDoc = true;
        } else if (std::strcmp(argv[i], "--check-fast-taa") == 0 && i + 2 < argc) {
            int n = MultiByteToWideChar(CP_UTF8, 0, argv[++i], -1, fastTaaPathBuf, MAX_PATH);
            CHECK(n > 0, "Invalid --check-fast-taa folder");
            checkFastTaa = std::atoi(argv[++i]);
        } else if (std::strcmp(argv[i], "--print-card") == 0) {
            printCard = true;
        } else if (std::strcmp(argv[i], "--vendor") == 0 && i + 1 < argc) {
            g_vendor = static_cast<UINT>(std::strtoul(argv[++i], nullptr, 0));
        } else if (std::strcmp(argv[i], "--check-ssr-v34") == 0 && i + 2 < argc) {
            int n = MultiByteToWideChar(CP_UTF8, 0, argv[++i], -1, ssrV34PathBuf, MAX_PATH);
            CHECK(n > 0, "Invalid --check-ssr-v34 folder");
            checkSsrV34 = std::atoi(argv[++i]);
        } else if (std::strcmp(argv[i], "--check-water-surface") == 0 && i + 2 < argc) {
            int n = MultiByteToWideChar(CP_UTF8, 0, argv[++i], -1, waterPathBuf, MAX_PATH);
            CHECK(n > 0, "Invalid --check-water-surface folder");
            checkWaterSurface = std::atoi(argv[++i]);
        } else if (std::strcmp(argv[i], "--check-fast-surfaces") == 0 && i + 1 < argc) {
            int n = MultiByteToWideChar(CP_UTF8, 0, argv[++i], -1, emptyPassPathBuf, MAX_PATH);
            CHECK(n > 0, "Invalid --check-fast-surfaces folder");
            checkFastSurfaces = true;
        } else if (std::strcmp(argv[i], "--check-shading-upscale") == 0 && i + 1 < argc) {
            const int n = MultiByteToWideChar(CP_UTF8, 0, argv[++i], -1, emptyPassPathBuf, MAX_PATH);
            CHECK(n > 0, "Invalid --check-shading-upscale folder");
            checkShadingUpscale = true;
        } else if (std::strcmp(argv[i], "--check-patches") == 0 && i + 2 < argc) {
            const int n = MultiByteToWideChar(CP_UTF8, 0, argv[++i], -1, emptyPassPathBuf, MAX_PATH);
            CHECK(n > 0, "Invalid --check-patches folder");
            checkPatches = std::atoi(argv[++i]);
        } else if (std::strcmp(argv[i], "--check-tank-probe") == 0 && i + 1 < argc) {
            int n = MultiByteToWideChar(CP_UTF8, 0, argv[++i], -1, emptyPassPathBuf, MAX_PATH);
            CHECK(n > 0, "Invalid --check-tank-probe folder");
            checkTankProbe = true;
        } else if (std::strcmp(argv[i], "--check-copies") == 0 && i + 1 < argc) {
            const int n = MultiByteToWideChar(CP_UTF8, 0, argv[++i], -1, emptyPassPathBuf, MAX_PATH);
            CHECK(n > 0, "Invalid --check-copies folder");
            checkCopies = true;
        } else if (std::strcmp(argv[i], "--check-scenery-shadow") == 0 && i + 1 < argc) {
            const int n = MultiByteToWideChar(CP_UTF8, 0, argv[++i], -1, emptyPassPathBuf, MAX_PATH);
            CHECK(n > 0, "Invalid --check-scenery-shadow folder");
            checkScenery = true;
        } else if (std::strcmp(argv[i], "--check-tank-shadow") == 0 && i + 1 < argc) {
            const int n = MultiByteToWideChar(CP_UTF8, 0, argv[++i], -1, emptyPassPathBuf, MAX_PATH);
            CHECK(n > 0, "Invalid --check-tank-shadow folder");
            checkTankShadow = true;
        } else if (std::strcmp(argv[i], "--check-sky-light") == 0 && i + 1 < argc) {
            const int n = MultiByteToWideChar(CP_ACP, 0, argv[++i], -1, emptyPassPathBuf, MAX_PATH);
            CHECK(n > 0, "Invalid --check-sky-light folder");
            checkSkyLight = true;
        } else if (std::strcmp(argv[i], "--water-stock") == 0) {
            waterStock = true;
        } else if (std::strcmp(argv[i], "--check-water-skip") == 0 && i + 1 < argc) {
            const int n = MultiByteToWideChar(CP_UTF8, 0, argv[++i], -1, emptyPassPathBuf, MAX_PATH);
            CHECK(n > 0, "Invalid --check-water-skip folder");
            checkWaterSkip = true;
        } else if (std::strcmp(argv[i], "--check-empty-passes") == 0 && i + 2 < argc) {
            int n = MultiByteToWideChar(CP_UTF8, 0, argv[++i], -1, emptyPassPathBuf, MAX_PATH);
            CHECK(n > 0, "Invalid --check-empty-passes folder");
            checkEmptyPasses = std::atoi(argv[++i]);
        } else if (std::strcmp(argv[i], "--check-own-tank-sss") == 0 && i + 1 < argc) {
            checkOwnTankSss = std::atoi(argv[++i]);
        } else if (std::strcmp(argv[i], "--check-wet-age") == 0) {
            checkWetAge = true;
        } else if (std::strcmp(argv[i], "--check-track-mud") == 0 && i + 1 < argc) {
            checkTrackMud = std::atoi(argv[++i]);
        } else if (std::strcmp(argv[i], "--check-probe-warmup") == 0 && i + 1 < argc) {
            const int n = MultiByteToWideChar(CP_UTF8, 0, argv[++i], -1, probeWarmupPath, MAX_PATH);
            CHECK(n > 0, "Invalid --check-probe-warmup path");
        } else if (std::strcmp(argv[i], "--check-bone-uploads") == 0 && i + 1 < argc) {
            checkBoneUploads = std::atoi(argv[++i]);
        } else if (std::strcmp(argv[i], "--check-query-polls") == 0) {
            checkQueryPolls = true;
        } else if (std::strcmp(argv[i], "--check-atlas-fallback") == 0) {
            checkAtlasFallback = true;
        } else if (std::strcmp(argv[i], "--check-cinema") == 0 && i + 1 < argc) {
            int n = MultiByteToWideChar(CP_UTF8, 0, argv[++i], -1, cinemaPathBuf, MAX_PATH);
            CHECK(n > 0, "Invalid --check-cinema path");
            cinemaPath = cinemaPathBuf;
        } else if (std::strcmp(argv[i], "--stage7-dxbc") == 0 && i + 1 < argc) {
            int n = MultiByteToWideChar(CP_UTF8, 0, argv[++i], -1, stage7PathBuf, MAX_PATH);
            CHECK(n > 0, "Invalid --stage7-dxbc path");
            stage7Path = stage7PathBuf;
        }
    }
    CHECK(expectedScale >= 1 && expectedScale <= 4, "expectedScale must be 1..4");
    if (!hasTreeScale) {
        expectedTreeScale = expectedScale;
    }
    CHECK(expectedTreeScale >= 1 && expectedTreeScale <= 4, "expectedTreeScale must be 1..4");
    CHECK(expectD32 <= 1, "expectD32 must be 0 or 1");

    SetEnvironmentVariableW(L"EU_SHADOW_PROXY_TEST", L"1");

    wchar_t exePath[MAX_PATH]{};
    DWORD exeLen = GetModuleFileNameW(nullptr, exePath, MAX_PATH);
    CHECK(exeLen > 0 && exeLen < MAX_PATH, "GetModuleFileNameW failed");
    wchar_t* lastSlash = std::wcsrchr(exePath, L'\\');
    CHECK(lastSlash != nullptr, "Invalid exe path");
    *(lastSlash + 1) = L'\0';

    wchar_t dllPath[MAX_PATH]{};
    std::swprintf(dllPath, MAX_PATH, L"%lsd3d11.dll", exePath);

    HMODULE d3d11Mod = LoadLibraryW(dllPath);
    CHECK(d3d11Mod != nullptr, "Failed to load local <exe_dir>\\d3d11.dll");

    wchar_t loadedPath[MAX_PATH]{};
    GetModuleFileNameW(d3d11Mod, loadedPath, MAX_PATH);
    CHECK(_wcsicmp(loadedPath, dllPath) == 0, "Loaded d3d11.dll is not <exe_dir>\\d3d11.dll");

    HMODULE compilerMod = LoadLibraryW(L"d3dcompiler_47.dll");
    CHECK(compilerMod != nullptr, "Failed to load d3dcompiler_47.dll");
    auto pD3DCompile = reinterpret_cast<PFN_D3DCompile>(
        GetProcAddress(compilerMod, "D3DCompile"));
    CHECK(pD3DCompile != nullptr, "Missing D3DCompile");

    if (printFrontCullHash) {
        ID3DBlob* blob = nullptr;
        ID3DBlob* err = nullptr;
        CHECK_HR(pD3DCompile(kVsCullSrc, std::strlen(kVsCullSrc), "vsCull", nullptr, nullptr,
                             "main", "vs_5_0", 0, 0, &blob, &err),
                 "D3DCompile(vsCull) failed");
        SafeRelease(err);
        std::printf("%016llx\n", static_cast<unsigned long long>(Fnv1a64(blob->GetBufferPointer(), blob->GetBufferSize())));
        SafeRelease(blob);
        return 0;
    }

    // 1) Export forwarding check.
    auto pGetStatus = reinterpret_cast<PFN_D3DPerformance_GetStatus>(
        GetProcAddress(d3d11Mod, "D3DPerformance_GetStatus"));
    CHECK(pGetStatus != nullptr, "Missing forwarded D3DPerformance_GetStatus");
    (void)pGetStatus(nullptr);

    auto pCreateDevice = reinterpret_cast<PFN_D3D11CreateDevice>(
        GetProcAddress(d3d11Mod, "D3D11CreateDevice"));
    auto pCreateDeviceAndSwapChain = reinterpret_cast<PFN_D3D11CreateDeviceAndSwapChain>(
        GetProcAddress(d3d11Mod, "D3D11CreateDeviceAndSwapChain"));
    CHECK(pCreateDevice != nullptr, "Missing D3D11CreateDevice export");
    CHECK(pCreateDeviceAndSwapChain != nullptr, "Missing D3D11CreateDeviceAndSwapChain export");

    if (printCard) return PrintCard(pCreateDevice);
    if (g_vendor) {  // 8 = IDXGIAdapter::GetDesc
        CHECK(ReplaceDeviceMethod(8, reinterpret_cast<void*>(VendorAdapterDesc), reinterpret_cast<void**>(&g_getAdapterDesc), true),
              "Could not pose as another brand's card");
    }

    if (cinemaPath) {
        return CheckCinema(pCreateDevice, pD3DCompile, cinemaPath);
    }

    if (checkFastTaa >= 0) {
        return CheckFastTaa(pCreateDevice, pD3DCompile, fastTaaPathBuf, checkFastTaa);
    }

    if (checkSsrV34 >= 0) {
        return CheckSsrV34(pCreateDevice, pD3DCompile, ssrV34PathBuf, checkSsrV34);
    }

    if (checkWaterSurface >= 0) {
        return CheckWaterSurface(pCreateDevice, waterPathBuf, checkWaterSurface);
    }

    if (checkFastSurfaces) return CheckFastSurfaces(pCreateDevice, emptyPassPathBuf);
    if (checkCopies) return CheckCopies(pCreateDevice, emptyPassPathBuf);
    if (checkTankShadow) return CheckTankShadow(pCreateDevice, emptyPassPathBuf);
    if (checkScenery) return CheckSceneryShadow(pCreateDevice, emptyPassPathBuf);
    if (checkSkyLight) return CheckSkyLight(pCreateDevice, emptyPassPathBuf);
    if (checkWaterSkip) return CheckWaterSkip(pCreateDevice, emptyPassPathBuf, !waterStock);
    if (checkTankProbe) return CheckTankProbe(pCreateDevice, emptyPassPathBuf);
    if (checkShadingUpscale) return CheckShadingUpscale(pCreateDevice, emptyPassPathBuf);
    if (checkPatches) return CheckPatches(pCreateDevice, emptyPassPathBuf, checkPatches);
    if (checkEmptyPasses >= 0) {
        return CheckEmptyPasses(pCreateDevice, emptyPassPathBuf, static_cast<uint32_t>(checkEmptyPasses));
    }
    if (checkOwnTankSss >= 0) {
        return CheckOwnTankSss(pCreateDevice, pD3DCompile, checkOwnTankSss);
    }
    if (checkWetAge) return CheckWetAge();
    if (checkTrackMud >= 0) {
        return CheckTrackMud(pCreateDevice, pD3DCompile, checkTrackMud);
    }

    if (probeWarmupPath[0]) return CheckProbeWarmup(pCreateDevice, probeWarmupPath);
    if (checkBoneUploads >= 0) return CheckBoneUploads(pCreateDevice, pD3DCompile, checkBoneUploads & 1, checkBoneUploads & 4);
    if (checkQueryPolls) {
        return CheckQueryPolls(pCreateDevice);
    }

    if (checkAtlasFallback) {
        const D3D_FEATURE_LEVEL requested = D3D_FEATURE_LEVEL_10_0;
        D3D_FEATURE_LEVEL actual{};
        ID3D11Device* device = nullptr;
        CHECK_HR(pCreateDevice(TestAdapter(), kDriver, nullptr, 0, &requested, 1,
                               D3D11_SDK_VERSION, &device, &actual, nullptr),
                 "Could not create feature-level 10 WARP device");
        CHECK(actual == requested, "Expected a feature-level 10 device");
        D3D11_TEXTURE2D_DESC desc{};
        desc.Width = 2048;
        desc.Height = 3072;
        desc.MipLevels = 1;
        desc.ArraySize = 1;
        desc.Format = DXGI_FORMAT_R16_TYPELESS;
        desc.SampleDesc.Count = 1;
        desc.Usage = D3D11_USAGE_DEFAULT;
        desc.BindFlags = D3D11_BIND_DEPTH_STENCIL | D3D11_BIND_SHADER_RESOURCE;
        ID3D11Texture2D* atlas = nullptr;
        CHECK_HR(device->CreateTexture2D(&desc, nullptr, &atlas),
                 "Requested 3x D32 atlas did not fit the feature-level 10 limit");
        atlas->GetDesc(&desc);
        CHECK(desc.Width == 4096 && desc.Height == 6144 && desc.Format == DXGI_FORMAT_R32_TYPELESS,
              "Expected the 3x request to use a 2x D32 atlas at feature level 10");
        SafeRelease(atlas);
        SafeRelease(device);
        std::printf("[PASS] feature-level 10 atlas: requested 3x, allocated 2x D32\n");
        return 0;
    }

    // 2) CreateDXGIFactory + hidden HWND + D3D11CreateDevice(WARP) + CreateSwapChain + QI.
    WNDCLASSW wc{};
    wc.lpfnWndProc = DummyWndProc;
    wc.hInstance = GetModuleHandleW(nullptr);
    wc.lpszClassName = L"EuShadowProxyTestWnd";
    RegisterClassW(&wc);
    HWND hwnd = CreateWindowExW(
        0, wc.lpszClassName, L"ProxyTest", WS_OVERLAPPEDWINDOW,
        0, 0, 64, 64, nullptr, nullptr, wc.hInstance, nullptr);
    CHECK(hwnd != nullptr, "Failed to create hidden HWND");

    IDXGIFactory* factory = nullptr;
    CHECK_HR(CreateDXGIFactory(kIID_IDXGIFactory, reinterpret_cast<void**>(&factory)),
             "CreateDXGIFactory failed");

    D3D_FEATURE_LEVEL fls[] = {D3D_FEATURE_LEVEL_11_0, D3D_FEATURE_LEVEL_10_0};
    D3D_FEATURE_LEVEL actualFl = D3D_FEATURE_LEVEL_11_0;
    for (int probe = 0; probe < 2; ++probe) {  // the game creates two probe devices first
        ID3D11Device* probeDevice = nullptr;
        ID3D11DeviceContext* probeContext = nullptr;
        CHECK_HR(pCreateDevice(TestAdapter(), kDriver, nullptr, 0, fls, 2, D3D11_SDK_VERSION,
                               &probeDevice, &actualFl, &probeContext),
                 "Probe D3D11CreateDevice(WARP) failed");
        SafeRelease(probeContext);
        SafeRelease(probeDevice);
    }
    ID3D11Device* origDevice = nullptr;
    ID3D11DeviceContext* origImmCtx = nullptr;
    CHECK_HR(pCreateDevice(TestAdapter(), kDriver, nullptr, 0,
                           fls, 2, D3D11_SDK_VERSION,
                           &origDevice, &actualFl, &origImmCtx),
             "D3D11CreateDevice(WARP) failed");
    CHECK(origDevice != nullptr && origImmCtx != nullptr, "Null device or immediate context");

    // Reproduce WoT's IDXGIDevice -> IDXGIAdapter -> IDXGIFactory & IDXGIDevice -> ID3D11Device round-trip.
    IDXGIDevice* dxgiDev = nullptr;
    CHECK_HR(origDevice->QueryInterface(kIID_IDXGIDevice, reinterpret_cast<void**>(&dxgiDev)),
             "QueryInterface(IID_IDXGIDevice) failed");

    // The proxy leaves the game's frame queue setting alone.
    IDXGIDevice1* dxgiDev1 = nullptr;
    CHECK_HR(origDevice->QueryInterface(kIID_IDXGIDevice1, reinterpret_cast<void**>(&dxgiDev1)),
             "QueryInterface(IID_IDXGIDevice1) failed");
    UINT gotLat = 0;
    CHECK_HR(dxgiDev1->SetMaximumFrameLatency(2), "SetMaximumFrameLatency failed");
    CHECK_HR(dxgiDev1->GetMaximumFrameLatency(&gotLat), "GetMaximumFrameLatency failed");
    CHECK(gotLat == 2, "The proxy changed the caller's frame latency");
    SafeRelease(dxgiDev1);

    IDXGIAdapter* adapter = nullptr;
    CHECK_HR(dxgiDev->GetParent(kIID_IDXGIAdapter, reinterpret_cast<void**>(&adapter)),
             "IDXGIDevice::GetParent(IDXGIAdapter) failed");

    IDXGIFactory* factoryFromChain = nullptr;
    CHECK_HR(adapter->GetParent(kIID_IDXGIFactory, reinterpret_cast<void**>(&factoryFromChain)),
             "IDXGIAdapter::GetParent(IDXGIFactory) failed");
    SafeRelease(adapter);

    ID3D11Device* device = nullptr;
    CHECK_HR(dxgiDev->QueryInterface(kIID_ID3D11Device, reinterpret_cast<void**>(&device)),
             "IDXGIDevice::QueryInterface(IID_ID3D11Device) failed");
    if (expectedScale > 1) {
        CHECK(device == origDevice, "IDXGIDevice->QueryInterface(ID3D11Device) unwrapped ProxyDevice");
    }

    SafeRelease(origImmCtx);
    SafeRelease(origDevice);

    ID3D11DeviceContext* immCtx = nullptr;
    device->GetImmediateContext(&immCtx);
    CHECK(immCtx != nullptr, "device2->GetImmediateContext returned null");

    {
        BYTE expected[32768] = {};
        memset(expected, 0x5a, sizeof(expected));
        D3D11_BUFFER_DESC desc = {};
        desc.ByteWidth = sizeof(expected);
        desc.Usage = D3D11_USAGE_STAGING;
        desc.CPUAccessFlags = D3D11_CPU_ACCESS_WRITE;
        D3D11_SUBRESOURCE_DATA init = {expected, 0, 0};
        ID3D11Buffer *dst = nullptr, *readback = nullptr;
        CHECK_HR(device->CreateBuffer(&desc, &init, &dst), "create upload destination");
        desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        CHECK_HR(device->CreateBuffer(&desc, nullptr, &readback), "create readback");
        D3D11_MAPPED_SUBRESOURCE mapped = {};
        for (UINT n = 0; n < 128; ++n) {
            UINT offset = n == 127 ? 32761 : (n * 1291) % 32000;
            UINT size = n == 127 ? 7 : 251;
            if (n == 64) {
                memset(expected, 0x92, sizeof(expected));
                ID3D11Buffer* replacement = nullptr;
                CHECK_HR(device->CreateBuffer(&desc, &init, &replacement), "create replacement");
                immCtx->CopyResource(dst, replacement);
                SafeRelease(replacement);
            }
            CHECK_HR(immCtx->Map(dst, 0, D3D11_MAP_WRITE, 0, &mapped), "upload map");
            memset(static_cast<BYTE*>(mapped.pData) + offset, n, size);
            memset(expected + offset, n, size);
            immCtx->Unmap(dst, 0);
        }
        immCtx->CopyResource(readback, dst);
        CHECK_HR(immCtx->Map(readback, 0, D3D11_MAP_READ, 0, &mapped), "upload readback");
        CHECK(!memcmp(mapped.pData, expected, sizeof(expected)), "partial staging write changed other bytes");
        immCtx->Unmap(readback, 0);
        SafeRelease(readback);
        SafeRelease(dst);
        std::printf("[PASS] 128 partial staging writes and untouched bytes\n");
    }

    DXGI_SWAP_CHAIN_DESC scDesc{};
    scDesc.BufferCount = 1;
    scDesc.BufferDesc.Width = 64;
    scDesc.BufferDesc.Height = 64;
    scDesc.BufferDesc.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
    scDesc.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
    scDesc.OutputWindow = hwnd;
    scDesc.SampleDesc.Count = 1;
    scDesc.Windowed = TRUE;
    scDesc.SwapEffect = DXGI_SWAP_EFFECT_DISCARD;

    IDXGISwapChain* swapChain = nullptr;
    CHECK_HR(factoryFromChain->CreateSwapChain(device, &scDesc, &swapChain),
             "factoryFromChain->CreateSwapChain(device2) failed");
    CHECK(swapChain != nullptr, "Null swapChain");

    IDXGISwapChain* swapChain2 = nullptr;
    CHECK_HR(factoryFromChain->CreateSwapChain(dxgiDev, &scDesc, &swapChain2),
             "factoryFromChain->CreateSwapChain(dxgiDev) failed");
    CHECK(swapChain2 != nullptr, "Null swapChain2");
    SafeRelease(swapChain2);

    // RenderDoc may only ever load in a capture session.
    HMODULE renderdoc = GetModuleHandleW(L"renderdoc.dll");
    CHECK((renderdoc != nullptr) == expectRenderDoc,
          expectRenderDoc ? "RenderDoc did not load in a capture session"
                          : "RenderDoc loaded without a capture session");
    RENDERDOC_API_1_6_0* renderdocApi = nullptr;
    if (renderdoc) {
        auto getApi = reinterpret_cast<pRENDERDOC_GetAPI>(
            reinterpret_cast<void*>(GetProcAddress(renderdoc, "RENDERDOC_GetAPI")));
        CHECK(getApi && getApi(eRENDERDOC_API_Version_1_6_0, reinterpret_cast<void**>(&renderdocApi)) == 1,
              "RENDERDOC_GetAPI failed");
        renderdocApi->StartFrameCapture(nullptr, nullptr);
        CHECK(renderdocApi->IsFrameCapturing(), "RenderDoc did not start a capture");
    }
    SafeRelease(dxgiDev);
    SafeRelease(factoryFromChain);

    ID3DUserDefinedAnnotation* annot = nullptr;
    HRESULT annotHr = immCtx->QueryInterface(
        kIID_ID3DUserDefinedAnnotation, reinterpret_cast<void**>(&annot));
    CHECK_HR(annotHr, "QueryInterface(IID_ID3DUserDefinedAnnotation) failed");
    annot->BeginEvent(L"ProxyTestEvent");
    annot->EndEvent();
    SafeRelease(annot);

    // 3) Atlas detection vs non-atlas exclusion.
    auto makeTex2D = [&](UINT w, UINT h, DXGI_FORMAT fmt, UINT bindFlags,
                         D3D11_USAGE usage = D3D11_USAGE_DEFAULT,
                         UINT cpuAccess = 0) -> ID3D11Texture2D* {
        D3D11_TEXTURE2D_DESC td{};
        td.Width = w;
        td.Height = h;
        td.MipLevels = 1;
        td.ArraySize = 1;
        td.Format = fmt;
        td.SampleDesc.Count = 1;
        td.Usage = usage;
        td.BindFlags = bindFlags;
        td.CPUAccessFlags = cpuAccess;
        ID3D11Texture2D* tex = nullptr;
        if (FAILED(device->CreateTexture2D(&td, nullptr, &tex))) {
            return nullptr;
        }
        return tex;
    };

    ID3D11Texture2D* mainAtlas = makeTex2D(
        2048, 3072, DXGI_FORMAT_R24G8_TYPELESS,
        D3D11_BIND_DEPTH_STENCIL | D3D11_BIND_SHADER_RESOURCE);
    CHECK(mainAtlas != nullptr, "CreateTexture2D(2048x3072 R24G8_TYPELESS) failed");
    D3D11_TEXTURE2D_DESC desc{};
    mainAtlas->GetDesc(&desc);
    CHECK(desc.Width == 2048 * expectedScale && desc.Height == 3072 * expectedScale,
          "Main atlas dimensions did not match expectedScale");
    CHECK(desc.Format == DXGI_FORMAT_R24G8_TYPELESS,
          "Main R24G8_TYPELESS atlas format should never be promoted");

    ID3D11Texture2D* treeAtlas = makeTex2D(
        512, 1024, DXGI_FORMAT_R16_TYPELESS,
        D3D11_BIND_DEPTH_STENCIL | D3D11_BIND_SHADER_RESOURCE);
    CHECK(treeAtlas != nullptr, "CreateTexture2D(512x1024 R16_TYPELESS) failed");
    treeAtlas->GetDesc(&desc);
    CHECK(desc.Width == 512 * expectedTreeScale && desc.Height == 1024 * expectedTreeScale,
          "Tree atlas dimensions did not match expectedTreeScale");
    CHECK(desc.Format == (expectD32 ? DXGI_FORMAT_R32_TYPELESS : DXGI_FORMAT_R16_TYPELESS),
          "Tree atlas format did not match expectD32");
    SafeRelease(treeAtlas);

    // 3b) Real EU R16_TYPELESS shadow atlas promotion, DSV/SRV format checks.
    ID3D11Texture2D* mainAtlas16 = makeTex2D(
        2048, 3072, DXGI_FORMAT_R16_TYPELESS,
        D3D11_BIND_DEPTH_STENCIL | D3D11_BIND_SHADER_RESOURCE);
    CHECK(mainAtlas16 != nullptr, "CreateTexture2D(2048x3072 R16_TYPELESS) failed");
    mainAtlas16->GetDesc(&desc);
    CHECK(desc.Width == 2048 * expectedScale && desc.Height == 3072 * expectedScale,
          "Main R16_TYPELESS atlas dimensions did not match expectedScale");
    CHECK(desc.Format == (expectD32 ? DXGI_FORMAT_R32_TYPELESS : DXGI_FORMAT_R16_TYPELESS),
          "Main R16_TYPELESS atlas format did not match expectD32");

    D3D11_DEPTH_STENCIL_VIEW_DESC dsv16Desc{};
    dsv16Desc.Format = DXGI_FORMAT_D16_UNORM;
    dsv16Desc.ViewDimension = D3D11_DSV_DIMENSION_TEXTURE2D;
    ID3D11DepthStencilView* atlas16Dsv = nullptr;
    CHECK_HR(device->CreateDepthStencilView(mainAtlas16, &dsv16Desc, &atlas16Dsv),
             "CreateDepthStencilView(mainAtlas16) failed");
    D3D11_DEPTH_STENCIL_VIEW_DESC gotDsv{};
    atlas16Dsv->GetDesc(&gotDsv);
    CHECK(gotDsv.Format == (expectD32 ? DXGI_FORMAT_D32_FLOAT : DXGI_FORMAT_D16_UNORM),
          "atlas16Dsv format did not match expectD32");

    D3D11_SHADER_RESOURCE_VIEW_DESC srv16Desc{};
    srv16Desc.Format = DXGI_FORMAT_R16_UNORM;
    srv16Desc.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
    srv16Desc.Texture2D.MipLevels = 1;
    ID3D11ShaderResourceView* atlas16Srv = nullptr;
    CHECK_HR(device->CreateShaderResourceView(mainAtlas16, &srv16Desc, &atlas16Srv),
             "CreateShaderResourceView(mainAtlas16) failed");
    D3D11_SHADER_RESOURCE_VIEW_DESC gotSrv{};
    atlas16Srv->GetDesc(&gotSrv);
    CHECK(gotSrv.Format == (expectD32 ? DXGI_FORMAT_R32_FLOAT : DXGI_FORMAT_R16_UNORM),
          "atlas16Srv format did not match expectD32");

    ID3D11Texture2D* nonShadowDepth = makeTex2D(
        1920, 1080, DXGI_FORMAT_R24G8_TYPELESS,
        D3D11_BIND_DEPTH_STENCIL | D3D11_BIND_SHADER_RESOURCE);
    CHECK(nonShadowDepth != nullptr, "CreateTexture2D(1920x1080 depth+SRV) failed");
    nonShadowDepth->GetDesc(&desc);
    CHECK(desc.Width == 1920 && desc.Height == 1080,
          "1920x1080 depth+SRV should stay 1x");

    ID3D11Texture2D* nonShadowColor = makeTex2D(
        2048, 3072, DXGI_FORMAT_R8G8B8A8_UNORM,
        D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE);
    CHECK(nonShadowColor != nullptr, "CreateTexture2D(2048x3072 RGBA8) failed");
    nonShadowColor->GetDesc(&desc);
    CHECK(desc.Width == 2048 && desc.Height == 3072,
          "2048x3072 RGBA8_UNORM should stay 1x");
    SafeRelease(nonShadowColor);

    ID3D11Texture2D* depthNoSrv = makeTex2D(
        2048, 3072, DXGI_FORMAT_R24G8_TYPELESS, D3D11_BIND_DEPTH_STENCIL);
    CHECK(depthNoSrv != nullptr, "CreateTexture2D(2048x3072 depth-only) failed");
    depthNoSrv->GetDesc(&desc);
    CHECK(desc.Width == 2048 && desc.Height == 3072,
          "2048x3072 depth without SRV should stay 1x");
    SafeRelease(depthNoSrv);

    // Create DSV + SRV for mainAtlas.
    D3D11_DEPTH_STENCIL_VIEW_DESC dsvDesc{};
    dsvDesc.Format = DXGI_FORMAT_D24_UNORM_S8_UINT;
    dsvDesc.ViewDimension = D3D11_DSV_DIMENSION_TEXTURE2D;
    ID3D11DepthStencilView* atlasDsv = nullptr;
    CHECK_HR(device->CreateDepthStencilView(mainAtlas, &dsvDesc, &atlasDsv),
             "CreateDepthStencilView(mainAtlas) failed");

    D3D11_SHADER_RESOURCE_VIEW_DESC srvDesc{};
    srvDesc.Format = DXGI_FORMAT_R24_UNORM_X8_TYPELESS;
    srvDesc.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
    srvDesc.Texture2D.MipLevels = 1;
    ID3D11ShaderResourceView* atlasSrv = nullptr;
    CHECK_HR(device->CreateShaderResourceView(mainAtlas, &srvDesc, &atlasSrv),
             "CreateShaderResourceView(mainAtlas) failed");

    // 4) HLSL t1.GetDimensions(w, h) (resinfo) readback + Stage 7 DXBC validation.
    const char* vsQuadSrc =
        "float4 main(uint vid : SV_VertexID) : SV_Position {\n"
        "    float2 pos[6] = {\n"
        "        float2(-1.0, -1.0), float2(-1.0,  1.0), float2( 1.0,  1.0),\n"
        "        float2(-1.0, -1.0), float2( 1.0,  1.0), float2( 1.0, -1.0)\n"
        "    };\n"
        "    return float4(pos[vid], 0.25, 1.0);\n"
        "}\n";
    const char* psResinfoSrc =
        "Texture2D<float> t1 : register(t1);\n"
        "float4 main() : SV_Target {\n"
        "    uint w = 0, h = 0;\n"
        "    t1.GetDimensions(w, h);\n"
        "    return float4((float)w, (float)h, 0.0, 1.0);\n"
        "}\n";

    ID3DBlob* vsBlob = nullptr;
    ID3DBlob* psBlob = nullptr;
    ID3DBlob* errBlob = nullptr;
    CHECK_HR(pD3DCompile(vsQuadSrc, std::strlen(vsQuadSrc), "vsQuad", nullptr, nullptr,
                         "main", "vs_5_0", 0, 0, &vsBlob, &errBlob),
             "D3DCompile(vsQuad) failed");
    SafeRelease(errBlob);
    CHECK_HR(pD3DCompile(psResinfoSrc, std::strlen(psResinfoSrc), "psResinfo", nullptr, nullptr,
                         "main", "ps_5_0", 0, 0, &psBlob, &errBlob),
             "D3DCompile(psResinfo) failed");
    SafeRelease(errBlob);

    ID3D11VertexShader* vsQuad = nullptr;
    ID3D11PixelShader* psResinfo = nullptr;
    CHECK_HR(device->CreateVertexShader(vsBlob->GetBufferPointer(), vsBlob->GetBufferSize(),
                                        nullptr, &vsQuad),
             "CreateVertexShader failed");
    CHECK_HR(device->CreatePixelShader(psBlob->GetBufferPointer(), psBlob->GetBufferSize(),
                                       nullptr, &psResinfo),
             "CreatePixelShader(resinfo) failed");
    SafeRelease(vsBlob);
    SafeRelease(psBlob);

    ID3D11Texture2D* infoRtTex = makeTex2D(
        1, 1, DXGI_FORMAT_R32G32B32A32_FLOAT, D3D11_BIND_RENDER_TARGET);
    ID3D11Texture2D* infoStageTex = makeTex2D(
        1, 1, DXGI_FORMAT_R32G32B32A32_FLOAT, 0, D3D11_USAGE_STAGING, D3D11_CPU_ACCESS_READ);
    CHECK(infoRtTex && infoStageTex, "Failed to create resinfo readback textures");
    ID3D11RenderTargetView* infoRtv = nullptr;
    CHECK_HR(device->CreateRenderTargetView(infoRtTex, nullptr, &infoRtv),
             "CreateRenderTargetView(infoRtTex) failed");

    D3D11_VIEWPORT vp1x1{0.0f, 0.0f, 1.0f, 1.0f, 0.0f, 1.0f};
    immCtx->OMSetRenderTargets(1, &infoRtv, nullptr);
    immCtx->RSSetViewports(1, &vp1x1);
    immCtx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    immCtx->VSSetShader(vsQuad, nullptr, 0);
    immCtx->PSSetShader(psResinfo, nullptr, 0);
    immCtx->PSSetShaderResources(1, 1, &atlasSrv);
    immCtx->Draw(6, 0);

    ID3D11ShaderResourceView* nullSrv = nullptr;
    immCtx->PSSetShaderResources(1, 1, &nullSrv);
    immCtx->OMSetRenderTargets(0, nullptr, nullptr);
    immCtx->CopyResource(infoStageTex, infoRtTex);

    D3D11_MAPPED_SUBRESOURCE mappedInfo{};
    CHECK_HR(immCtx->Map(infoStageTex, 0, D3D11_MAP_READ, 0, &mappedInfo),
             "Map(infoStageTex) failed");
    const float* rgba = static_cast<const float*>(mappedInfo.pData);
    CHECK(std::fabs(rgba[0] - static_cast<float>(2048 * expectedScale)) < 0.5f &&
              std::fabs(rgba[1] - static_cast<float>(3072 * expectedScale)) < 0.5f,
          "HLSL resinfo GetDimensions did not observe scaled atlas dimensions");
    immCtx->Unmap(infoStageTex, 0);

    SafeRelease(infoRtv);
    SafeRelease(infoRtTex);
    SafeRelease(infoStageTex);
    SafeRelease(psResinfo);
    SafeRelease(atlasSrv);

    if (stage7Path != nullptr) {
        uint8_t* dxbcBytes = nullptr;
        size_t dxbcSize = 0;
        CHECK(ReadFileBytes(stage7Path, &dxbcBytes, &dxbcSize),
              "Failed to read --stage7-dxbc file");
        ID3D11PixelShader* stage7Ps = nullptr;
        HRESULT hr7 = device->CreatePixelShader(dxbcBytes, dxbcSize, nullptr, &stage7Ps);
        std::free(dxbcBytes);
        CHECK_HR(hr7, "proxyDevice->CreatePixelShader(Stage 7 DXBC) failed");
        CHECK(stage7Ps != nullptr, "Stage 7 pixel shader is null");
        SafeRelease(stage7Ps);
    }

    // 5) Immediate AND Deferred context rendering + DepthBias + logical state + non-shadow restore.
    D3D11_RASTERIZER_DESC rsDesc{};
    rsDesc.FillMode = D3D11_FILL_SOLID;
    rsDesc.CullMode = D3D11_CULL_NONE;
    rsDesc.DepthClipEnable = TRUE;
    rsDesc.ScissorEnable = TRUE;
    rsDesc.DepthBias = 100;
    rsDesc.SlopeScaledDepthBias = 2.0f;
    rsDesc.DepthBiasClamp = 0.0f;
    ID3D11RasterizerState* biasRs = nullptr;
    CHECK_HR(device->CreateRasterizerState(&rsDesc, &biasRs),
             "CreateRasterizerState(biasRs) failed");

    D3D11_DEPTH_STENCIL_DESC dsDesc{};
    dsDesc.DepthEnable = TRUE;
    dsDesc.DepthWriteMask = D3D11_DEPTH_WRITE_MASK_ALL;
    dsDesc.DepthFunc = D3D11_COMPARISON_ALWAYS;
    ID3D11DepthStencilState* dsState = nullptr;
    CHECK_HR(device->CreateDepthStencilState(&dsDesc, &dsState),
             "CreateDepthStencilState failed");

    ID3D11Texture2D* atlasStaging = makeTex2D(
        2048 * expectedScale, 3072 * expectedScale, DXGI_FORMAT_R24G8_TYPELESS,
        0, D3D11_USAGE_STAGING, D3D11_CPU_ACCESS_READ);
    CHECK(atlasStaging != nullptr, "Failed to create atlas staging texture");

    // Cascade 1/2 quadrant in logical 1x coords: [1024, 2048) x [0, 1024).
    D3D11_VIEWPORT quadVp{1024.0f, 0.0f, 1024.0f, 1024.0f, 0.0f, 1.0f};
    D3D11_RECT quadScissor{1024, 0, 2048, 1024};

    // 5a) Immediate context: OMSetRenderTargets BEFORE RSSetViewports.
    immCtx->ClearDepthStencilView(atlasDsv, D3D11_CLEAR_DEPTH, 1.0f, 0);
    immCtx->OMSetRenderTargets(0, nullptr, atlasDsv);
    immCtx->RSSetViewports(1, &quadVp);
    immCtx->RSSetScissorRects(1, &quadScissor);
    immCtx->RSSetState(biasRs);
    immCtx->OMSetDepthStencilState(dsState, 0);
    immCtx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    immCtx->VSSetShader(vsQuad, nullptr, 0);
    immCtx->PSSetShader(nullptr, nullptr, 0);

    // Verify logical state readbacks remain 1x.
    UINT numVp = 1;
    D3D11_VIEWPORT gotVp{};
    immCtx->RSGetViewports(&numVp, &gotVp);
    CHECK(numVp == 1 && gotVp.TopLeftX == 1024.0f && gotVp.Width == 1024.0f &&
              gotVp.Height == 1024.0f,
          "RSGetViewports did not return 1x logical viewport");

    UINT numSc = 1;
    D3D11_RECT gotSc{};
    immCtx->RSGetScissorRects(&numSc, &gotSc);
    CHECK(numSc == 1 && gotSc.left == 1024 && gotSc.right == 2048 && gotSc.bottom == 1024,
          "RSGetScissorRects did not return 1x logical scissor");

    ID3D11RasterizerState* gotRs = nullptr;
    immCtx->RSGetState(&gotRs);
    CHECK(gotRs == biasRs, "RSGetState did not return logical biasRs");
    SafeRelease(gotRs);

    immCtx->Draw(6, 0);
    immCtx->OMSetRenderTargets(0, nullptr, nullptr);

    float insideImm = 0.0f;
    float outsideImm = 0.0f;
    CHECK(ReadDepth24TwoPixels(immCtx, mainAtlas, atlasStaging,
                               1024 * expectedScale + 16, 16, &insideImm,
                               16, 16, &outsideImm),
          "ReadDepth24TwoPixels(imm) failed");
    if (!(insideImm >= 0.249f && insideImm <= 0.255f)) {
        std::fprintf(stderr, "  insideImm=%.6f outsideImm=%.6f\n", insideImm, outsideImm);
    }
    CHECK(insideImm >= 0.249f && insideImm <= 0.255f,
          "Immediate context scaled quadrant depth mismatch");
    CHECK(outsideImm > 0.999f,
          "Immediate context outside pixel did not remain cleared 1.0f");

    // 5a') FrontCullCasterVS: a listed VS draws with front faces culled in the shadow pass only.
    {
        ID3DBlob* cullBlob = nullptr;
        ID3DBlob* cullErr = nullptr;
        CHECK_HR(pD3DCompile(kVsCullSrc, std::strlen(kVsCullSrc), "vsCull", nullptr, nullptr,
                             "main", "vs_5_0", 0, 0, &cullBlob, &cullErr),
                 "D3DCompile(vsCull) failed");
        SafeRelease(cullErr);
        ID3D11VertexShader* vsCull = nullptr;
        CHECK_HR(device->CreateVertexShader(cullBlob->GetBufferPointer(), cullBlob->GetBufferSize(),
                                            nullptr, &vsCull),
                 "CreateVertexShader(vsCull) failed");
        SafeRelease(cullBlob);
        D3D11_RASTERIZER_DESC backDesc = rsDesc;
        backDesc.CullMode = D3D11_CULL_BACK;
        ID3D11RasterizerState* backRs = nullptr;
        CHECK_HR(device->CreateRasterizerState(&backDesc, &backRs), "CreateRasterizerState(backRs) failed");

        immCtx->ClearDepthStencilView(atlasDsv, D3D11_CLEAR_DEPTH, 1.0f, 0);
        immCtx->OMSetRenderTargets(0, nullptr, atlasDsv);
        immCtx->RSSetViewports(1, &quadVp);
        immCtx->RSSetScissorRects(1, &quadScissor);
        immCtx->VSSetShader(vsCull, nullptr, 0);  // VS before RS: the RS bind must still flip
        immCtx->RSSetState(backRs);
        immCtx->Draw(6, 0);
        float cullDepth = 0.0f;
        float unused = 0.0f;
        CHECK(ReadDepth24TwoPixels(immCtx, mainAtlas, atlasStaging, 1024 * expectedScale + 16, 16, &cullDepth,
                                   16, 16, &unused),
              "ReadDepth24TwoPixels(front cull) failed");
        // A listed VS casts from its back faces; a single-sided quad has none, so the fill pass draws
        // its lit face a little deeper instead of nothing (this atlas is not float, so the push is small).
        if (expectFrontCull && !(cullDepth > 0.500001f && cullDepth < 0.501f)) {
            std::fprintf(stderr, "  cullDepth=%.6f\n", cullDepth);
        }
        if (expectZoomFade >= 0.0f) {
            // Zoom-only list: build_proxy.py runs several fades and checks the fill push scales with
            // the fade (the atlas format and the stock bias set the unit, so only ratios are checked).
            std::printf("zoom depth=%.9f\n", static_cast<double>(cullDepth));
            CHECK(cullDepth > 0.49f && cullDepth < 0.51f, "Zoom-only caster depth out of range");
        } else {
            CHECK(expectFrontCull ? (cullDepth > 0.500001f && cullDepth < 0.501f) : (cullDepth > 0.49f && cullDepth < 0.51f),
                  expectFrontCull ? "Listed VS did not cast from its fill pass (front culled, lit face pushed deeper)"
                                  : "Unlisted VS changed culling in the shadow pass");
        }

        // Switching to an unlisted VS mid-pass restores the game's cull mode.
        immCtx->VSSetShader(vsQuad, nullptr, 0);
        immCtx->Draw(6, 0);
        CHECK(ReadDepth24TwoPixels(immCtx, mainAtlas, atlasStaging, 1024 * expectedScale + 16, 16, &cullDepth,
                                   16, 16, &unused),
              "ReadDepth24TwoPixels(restore cull) failed");
        CHECK(cullDepth < 0.3f, "Unlisted VS after a listed one kept the flipped cull mode");

        ID3D11RasterizerState* logical = nullptr;
        immCtx->RSGetState(&logical);
        CHECK(logical == backRs, "RSGetState did not return the logical RS");
        SafeRelease(logical);
        immCtx->OMSetRenderTargets(0, nullptr, nullptr);
        immCtx->RSSetState(biasRs);
        SafeRelease(backRs);
        SafeRelease(vsCull);
        if (expectZoomFade >= 0.0f) {
            std::printf("[PASS] ZoomFrontCullCasterVS follows zoom fade %.2f\n", static_cast<double>(expectZoomFade));
        } else {
            std::printf("[PASS] FrontCullCasterVS %s\n", expectFrontCull ? "flips culling" : "unlisted: unchanged");
        }
    }

    if (expectedScale > 1) {
        ID3D11DeviceContext1* realCtx = nullptr;
        CHECK_HR(immCtx->QueryInterface(kIID_ID3D11DeviceContext1, reinterpret_cast<void**>(&realCtx)),
                 "Could not read the real rasterizer state");

        // The game's 2560x1440 scene state can still be set when it binds the 2048x3072 atlas.
        const D3D11_VIEWPORT sceneVp{0.0f, 0.0f, 2560.0f, 1440.0f, 0.0f, 1.0f};
        const D3D11_RECT sceneScissor{0, 0, 2560, 1440};
        immCtx->RSSetViewports(1, &sceneVp);
        immCtx->RSSetScissorRects(1, &sceneScissor);
        immCtx->OMSetRenderTargets(0, nullptr, atlasDsv);
        numVp = numSc = 1;
        realCtx->RSGetViewports(&numVp, &gotVp);
        realCtx->RSGetScissorRects(&numSc, &gotSc);
        CHECK(numVp == 1 && gotVp.Width == sceneVp.Width && gotVp.Height == sceneVp.Height,
              "Binding the atlas scaled a stale scene viewport");
        CHECK(numSc == 1 && gotSc.right == sceneScissor.right && gotSc.bottom == sceneScissor.bottom,
              "Binding the atlas scaled a stale scene scissor");

        immCtx->RSSetViewports(1, &quadVp);
        immCtx->RSSetScissorRects(1, &quadScissor);
        numVp = numSc = 1;
        realCtx->RSGetViewports(&numVp, &gotVp);
        realCtx->RSGetScissorRects(&numSc, &gotSc);
        CHECK(numVp == 1 && gotVp.TopLeftX == quadVp.TopLeftX * expectedScale &&
                  gotVp.Width == quadVp.Width * expectedScale,
              "An in-bounds atlas viewport did not scale");
        CHECK(numSc == 1 && gotSc.left == quadScissor.left * static_cast<LONG>(expectedScale) &&
                  gotSc.right == quadScissor.right * static_cast<LONG>(expectedScale),
              "An in-bounds atlas scissor did not scale");
        immCtx->OMSetRenderTargets(0, nullptr, nullptr);
        SafeRelease(realCtx);
    }

    // 5b) Switch back to non-shadow RTV/DSV and verify 1x viewport & stock RS restoration.
    ID3D11Texture2D* nonShadowColor1080 = makeTex2D(
        1920, 1080, DXGI_FORMAT_R8G8B8A8_UNORM, D3D11_BIND_RENDER_TARGET);
    CHECK(nonShadowColor1080 != nullptr, "Failed to create 1920x1080 RT");
    ID3D11Texture2D* nonShadowStaging = makeTex2D(
        1920, 1080, DXGI_FORMAT_R24G8_TYPELESS, 0, D3D11_USAGE_STAGING, D3D11_CPU_ACCESS_READ);
    CHECK(nonShadowStaging != nullptr, "Failed to create 1920x1080 depth staging");
    ID3D11RenderTargetView* nonShadowRtv = nullptr;
    CHECK_HR(device->CreateRenderTargetView(nonShadowColor1080, nullptr, &nonShadowRtv),
             "CreateRenderTargetView(nonShadow) failed");
    ID3D11DepthStencilView* nonShadowDsv = nullptr;
    CHECK_HR(device->CreateDepthStencilView(nonShadowDepth, &dsvDesc, &nonShadowDsv),
             "CreateDepthStencilView(nonShadow) failed");

    D3D11_VIEWPORT vp1080{0.0f, 0.0f, 1920.0f, 1080.0f, 0.0f, 1.0f};
    D3D11_RECT sc1080{0, 0, 1920, 1080};
    immCtx->ClearDepthStencilView(nonShadowDsv, D3D11_CLEAR_DEPTH, 1.0f, 0);
    immCtx->OMSetRenderTargets(1, &nonShadowRtv, nonShadowDsv);
    immCtx->RSSetViewports(1, &vp1080);
    immCtx->RSSetScissorRects(1, &sc1080);
    immCtx->RSSetState(nullptr);
    immCtx->Draw(6, 0);
    immCtx->OMSetRenderTargets(0, nullptr, nullptr);

    immCtx->RSGetState(&gotRs);
    CHECK(gotRs == nullptr, "RSGetState should be nullptr after resetting to stock RS");
    numVp = 1;
    immCtx->RSGetViewports(&numVp, &gotVp);
    CHECK(numVp == 1 && gotVp.Width == 1920.0f && gotVp.Height == 1080.0f,
          "RSGetViewports did not restore 1920x1080");

    float nonShadowDepthPx = 0.0f;
    float nonShadowDummy = 0.0f;
    CHECK(ReadDepth24TwoPixels(immCtx, nonShadowDepth, nonShadowStaging,
                               1500, 900, &nonShadowDepthPx,
                               0, 0, &nonShadowDummy),
          "ReadDepth24TwoPixels(nonShadow) failed");
    CHECK(nonShadowDepthPx >= 0.249f && nonShadowDepthPx <= 0.255f,
          "Non-shadow DSV rendering failed after restoring 1x state");

    SafeRelease(nonShadowStaging);
    SafeRelease(nonShadowRtv);
    SafeRelease(nonShadowColor1080);
    SafeRelease(nonShadowDsv);
    SafeRelease(nonShadowDepth);

    // 5c) Deferred context: RSSetViewports BEFORE OMSetRenderTargets.
    immCtx->ClearDepthStencilView(atlasDsv, D3D11_CLEAR_DEPTH, 1.0f, 0);

    ID3D11DeviceContext* defCtx = nullptr;
    CHECK_HR(device->CreateDeferredContext(0, &defCtx), "CreateDeferredContext failed");
    defCtx->RSSetViewports(1, &quadVp);
    defCtx->RSSetScissorRects(1, &quadScissor);
    defCtx->RSSetState(biasRs);
    defCtx->OMSetDepthStencilState(dsState, 0);
    defCtx->OMSetRenderTargets(0, nullptr, atlasDsv);
    defCtx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    defCtx->VSSetShader(vsQuad, nullptr, 0);
    defCtx->PSSetShader(nullptr, nullptr, 0);
    defCtx->Draw(6, 0);

    ID3D11CommandList* cmdList = nullptr;
    CHECK_HR(defCtx->FinishCommandList(FALSE, &cmdList), "FinishCommandList failed");
    immCtx->ExecuteCommandList(cmdList, FALSE);
    SafeRelease(cmdList);
    SafeRelease(defCtx);

    float insideDef = 0.0f;
    float outsideDef = 0.0f;
    CHECK(ReadDepth24TwoPixels(immCtx, mainAtlas, atlasStaging,
                               1024 * expectedScale + 16, 16, &insideDef,
                               16, 16, &outsideDef),
          "ReadDepth24TwoPixels(def) failed");
    CHECK(insideDef >= 0.249f && insideDef <= 0.255f,
          "Deferred context scaled quadrant depth mismatch");
    CHECK(outsideDef > 0.999f,
          "Deferred context outside pixel did not remain cleared 1.0f");

    // 5d) Real EU R16_TYPELESS shadow atlas rendering, precision readback, and SampleCmpLevelZero.
    immCtx->ClearDepthStencilView(atlas16Dsv, D3D11_CLEAR_DEPTH, 1.0f, 0);
    immCtx->OMSetRenderTargets(0, nullptr, atlas16Dsv);
    immCtx->RSSetViewports(1, &quadVp);
    immCtx->RSSetScissorRects(1, &quadScissor);
    immCtx->RSSetState(biasRs);
    immCtx->OMSetDepthStencilState(dsState, 0);
    immCtx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    immCtx->VSSetShader(vsQuad, nullptr, 0);
    immCtx->PSSetShader(nullptr, nullptr, 0);
    immCtx->Draw(6, 0);
    immCtx->OMSetRenderTargets(0, nullptr, nullptr);

    ID3D11Texture2D* atlas16Staging = makeTex2D(
        2048 * expectedScale, 3072 * expectedScale,
        expectD32 ? DXGI_FORMAT_R32_TYPELESS : DXGI_FORMAT_R16_TYPELESS,
        0, D3D11_USAGE_STAGING, D3D11_CPU_ACCESS_READ);
    CHECK(atlas16Staging != nullptr, "Failed to create atlas16 staging texture");
    immCtx->CopyResource(atlas16Staging, mainAtlas16);

    D3D11_MAPPED_SUBRESOURCE mapped16{};
    CHECK_HR(immCtx->Map(atlas16Staging, 0, D3D11_MAP_READ, 0, &mapped16),
             "Map(atlas16Staging) failed");
    const uint8_t* base16 = static_cast<const uint8_t*>(mapped16.pData);
    const UINT inX16 = 1024 * expectedScale + 16;
    const UINT inY16 = 16;
    const UINT outX16 = 16;
    const UINT outY16 = 16;
    float inside16 = 0.0f;
    float outside16 = 0.0f;
    if (expectD32) {
        inside16 = *reinterpret_cast<const float*>(
            base16 + static_cast<size_t>(inY16) * mapped16.RowPitch + static_cast<size_t>(inX16) * 4);
        outside16 = *reinterpret_cast<const float*>(
            base16 + static_cast<size_t>(outY16) * mapped16.RowPitch + static_cast<size_t>(outX16) * 4);
    } else {
        uint16_t rawIn = *reinterpret_cast<const uint16_t*>(
            base16 + static_cast<size_t>(inY16) * mapped16.RowPitch + static_cast<size_t>(inX16) * 2);
        uint16_t rawOut = *reinterpret_cast<const uint16_t*>(
            base16 + static_cast<size_t>(outY16) * mapped16.RowPitch + static_cast<size_t>(outX16) * 2);
        inside16 = static_cast<float>(rawIn) / 65535.0f;
        outside16 = static_cast<float>(rawOut) / 65535.0f;
    }
    immCtx->Unmap(atlas16Staging, 0);

    if (expectD32) {
        CHECK(std::fabs(inside16 - 0.25f) < 1e-5f,
              "R16->R32_TYPELESS promoted depth did not match 0.25f within 1e-5");
    } else {
        CHECK(inside16 >= 0.249f && inside16 <= 0.255f,
              "R16_TYPELESS depth did not match 0.25f");
    }
    CHECK(outside16 > 0.999f,
          "R16_TYPELESS outside pixel did not remain cleared 1.0f");

    // Hardware SampleCmpLevelZero check on atlas16Srv.
    ID3DBlob* cmpBlob = nullptr;
    CHECK_HR(pD3DCompile(kPsCmpSrc, std::strlen(kPsCmpSrc), "psCmp", nullptr, nullptr,
                         "main", "ps_5_0", 0, 0, &cmpBlob, &errBlob),
             "D3DCompile(psCmp) failed");
    SafeRelease(errBlob);
    ID3D11PixelShader* psCmp = nullptr;
    CHECK_HR(device->CreatePixelShader(cmpBlob->GetBufferPointer(), cmpBlob->GetBufferSize(),
                                       nullptr, &psCmp),
             "CreatePixelShader(psCmp) failed");
    SafeRelease(cmpBlob);

    D3D11_SAMPLER_DESC cmpSampDesc{};
    cmpSampDesc.Filter = D3D11_FILTER_COMPARISON_MIN_MAG_MIP_LINEAR;
    cmpSampDesc.AddressU = D3D11_TEXTURE_ADDRESS_CLAMP;
    cmpSampDesc.AddressV = D3D11_TEXTURE_ADDRESS_CLAMP;
    cmpSampDesc.AddressW = D3D11_TEXTURE_ADDRESS_CLAMP;
    cmpSampDesc.ComparisonFunc = D3D11_COMPARISON_LESS_EQUAL;
    cmpSampDesc.MaxLOD = D3D11_FLOAT32_MAX;
    ID3D11SamplerState* cmpSampler = nullptr;
    CHECK_HR(device->CreateSamplerState(&cmpSampDesc, &cmpSampler),
             "CreateSamplerState(cmpSampler) failed");

    ID3D11Texture2D* cmpRtTex = makeTex2D(
        1, 1, DXGI_FORMAT_R32G32B32A32_FLOAT, D3D11_BIND_RENDER_TARGET);
    ID3D11Texture2D* cmpStageTex = makeTex2D(
        1, 1, DXGI_FORMAT_R32G32B32A32_FLOAT, 0, D3D11_USAGE_STAGING, D3D11_CPU_ACCESS_READ);
    CHECK(cmpRtTex && cmpStageTex, "Failed to create SampleCmpLevelZero readback textures");
    ID3D11RenderTargetView* cmpRtv = nullptr;
    CHECK_HR(device->CreateRenderTargetView(cmpRtTex, nullptr, &cmpRtv),
             "CreateRenderTargetView(cmpRtTex) failed");

    immCtx->OMSetRenderTargets(1, &cmpRtv, nullptr);
    immCtx->RSSetViewports(1, &vp1x1);
    immCtx->RSSetState(nullptr);
    immCtx->OMSetDepthStencilState(nullptr, 0);
    immCtx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    immCtx->VSSetShader(vsQuad, nullptr, 0);
    immCtx->PSSetShader(psCmp, nullptr, 0);
    immCtx->PSSetShaderResources(0, 1, &atlas16Srv);
    immCtx->PSSetSamplers(0, 1, &cmpSampler);
    immCtx->Draw(6, 0);

    ID3D11SamplerState* nullSampler = nullptr;
    {
        // The log lists at most eight different comparison samplers: include a duplicate, and a
        // regular sampler with a nonzero comparison function.
        D3D11_SAMPLER_DESC samplerDesc = cmpSampDesc;
        for (UINT i = 0; i < 10; ++i) {
            ID3D11SamplerState* sampler = nullptr;
            if (i == 1) {
                samplerDesc.Filter = D3D11_FILTER_MIN_MAG_MIP_LINEAR;
            } else if (i == 2) {
                samplerDesc.Filter = D3D11_FILTER_COMPARISON_MIN_MAG_MIP_POINT;
            }
            samplerDesc.MinLOD = i == 1 ? 0.0f : static_cast<float>(i);
            CHECK_HR(device->CreateSamplerState(&samplerDesc, &sampler), "CreateSamplerState failed");
            SafeRelease(sampler);
        }
    }
    immCtx->PSSetShaderResources(0, 1, &nullSrv);
    immCtx->PSSetSamplers(0, 1, &nullSampler);
    immCtx->OMSetRenderTargets(0, nullptr, nullptr);
    immCtx->CopyResource(cmpStageTex, cmpRtTex);

    D3D11_MAPPED_SUBRESOURCE mappedCmp{};
    CHECK_HR(immCtx->Map(cmpStageTex, 0, D3D11_MAP_READ, 0, &mappedCmp),
             "Map(cmpStageTex) failed");
    const float* cmpRgba = static_cast<const float*>(mappedCmp.pData);
    CHECK(cmpRgba[0] > 0.99f && cmpRgba[1] < 0.01f && cmpRgba[2] > 0.99f,
          "SampleCmpLevelZero on atlas16Srv returned unexpected values");
    immCtx->Unmap(cmpStageTex, 0);

    SafeRelease(cmpRtv);
    SafeRelease(cmpRtTex);
    SafeRelease(cmpStageTex);
    SafeRelease(cmpSampler);
    SafeRelease(psCmp);
    SafeRelease(atlas16Staging);

    // 5e) PerView (1184-byte CB) cb1[71].x shadow-pass bias cancellation.
    {
        constexpr UINT kPerViewBytes = 1184;
        constexpr UINT kPerViewFloats = kPerViewBytes / sizeof(float);  // 296
        constexpr UINT kShadowAlgoXIdx = 1136 / sizeof(float);          // 284 (cb1[71].x)
        const bool proxyEnabled = (expectedScale > 1);
        const float origBias = 0.00025f;
        wchar_t iniPath[MAX_PATH]{}, scaleText[32]{}, cancelText[32]{};
        std::swprintf(iniPath, MAX_PATH, L"%lseu_shadow_proxy.ini", exePath);
        GetPrivateProfileStringW(L"ShadowProxy", L"CasterBiasScale", L"0.20", scaleText, 32, iniPath);
        GetPrivateProfileStringW(L"ShadowProxy", L"CasterFixedBiasCancel", L"0.0001", cancelText, 32, iniPath);
        const float expectedPatchedBias = proxyEnabled
            ? origBias * std::wcstof(scaleText, nullptr) - std::wcstof(cancelText, nullptr)
            : origBias;

        D3D11_BUFFER_DESC dynDesc{};
        dynDesc.ByteWidth = kPerViewBytes;
        dynDesc.Usage = D3D11_USAGE_DYNAMIC;
        dynDesc.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
        dynDesc.CPUAccessFlags = D3D11_CPU_ACCESS_WRITE;
        ID3D11Buffer* dynamicPerViewBuf = nullptr;
        CHECK_HR(device->CreateBuffer(&dynDesc, nullptr, &dynamicPerViewBuf),
                 "CreateBuffer(dynamic PerView CB) failed");

        D3D11_BUFFER_DESC defDesc{};
        defDesc.ByteWidth = kPerViewBytes;
        defDesc.Usage = D3D11_USAGE_DEFAULT;
        defDesc.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
        ID3D11Buffer* defaultPerViewBuf = nullptr;
        CHECK_HR(device->CreateBuffer(&defDesc, nullptr, &defaultPerViewBuf),
                 "CreateBuffer(default PerView CB) failed");

        D3D11_BUFFER_DESC stgDesc{};
        stgDesc.ByteWidth = kPerViewBytes;
        stgDesc.Usage = D3D11_USAGE_STAGING;
        stgDesc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        ID3D11Buffer* stagingPerViewBuf = nullptr;
        CHECK_HR(device->CreateBuffer(&stgDesc, nullptr, &stagingPerViewBuf),
                 "CreateBuffer(staging PerView CB) failed");

        auto readBackPerViewBias = [&](ID3D11Buffer* srcBuf, float* outVal) -> bool {
            immCtx->CopyResource(stagingPerViewBuf, srcBuf);
            D3D11_MAPPED_SUBRESOURCE mappedRead{};
            if (FAILED(immCtx->Map(stagingPerViewBuf, 0, D3D11_MAP_READ, 0, &mappedRead))) {
                return false;
            }
            const float* floats = static_cast<const float*>(mappedRead.pData);
            *outVal = floats[kShadowAlgoXIdx];
            immCtx->Unmap(stagingPerViewBuf, 0);
            return true;
        };

        auto writeDynamicPerView = [&](float val) -> bool {
            D3D11_MAPPED_SUBRESOURCE mappedWrite{};
            if (FAILED(immCtx->Map(dynamicPerViewBuf, 0, D3D11_MAP_WRITE_DISCARD, 0, &mappedWrite))) {
                return false;
            }
            std::memset(mappedWrite.pData, 0, kPerViewBytes);
            static_cast<float*>(mappedWrite.pData)[kShadowAlgoXIdx] = val;
            immCtx->Unmap(dynamicPerViewBuf, 0);
            return true;
        };

        float payload[kPerViewFloats]{};
        payload[kShadowAlgoXIdx] = origBias;

        // Inside shadow pass (m_inShadowPass == true).
        immCtx->OMSetRenderTargets(0, nullptr, atlasDsv);

        CHECK(writeDynamicPerView(origBias), "Map/Unmap(dynamicPerViewBuf) in shadow pass failed");
        float gotDynIn = 0.0f;
        CHECK(readBackPerViewBias(dynamicPerViewBuf, &gotDynIn),
              "Readback(dynamicPerViewBuf) in shadow pass failed");
        if (std::fabs(gotDynIn - expectedPatchedBias) >= 1e-7f) {
            std::fprintf(stderr, "  PerView Path A (in shadow): got=%.7f expected=%.7f\n",
                         gotDynIn, expectedPatchedBias);
        }
        CHECK(std::fabs(gotDynIn - expectedPatchedBias) < 1e-7f,
              "PerView Path A (Map/Unmap) in shadow pass cb1[71].x mismatch");

        immCtx->UpdateSubresource(defaultPerViewBuf, 0, nullptr, payload, 0, 0);
        float gotDefIn = 0.0f;
        CHECK(readBackPerViewBias(defaultPerViewBuf, &gotDefIn),
              "Readback(defaultPerViewBuf) in shadow pass failed");
        if (std::fabs(gotDefIn - expectedPatchedBias) >= 1e-7f) {
            std::fprintf(stderr, "  PerView Path B (in shadow): got=%.7f expected=%.7f\n",
                         gotDefIn, expectedPatchedBias);
        }
        CHECK(std::fabs(gotDefIn - expectedPatchedBias) < 1e-7f,
              "PerView Path B (UpdateSubresource) in shadow pass cb1[71].x mismatch");

        // Outside shadow pass (m_inShadowPass == false).
        immCtx->OMSetRenderTargets(0, nullptr, nullptr);

        CHECK(writeDynamicPerView(origBias), "Map/Unmap(dynamicPerViewBuf) outside shadow pass failed");
        float gotDynOut = 0.0f;
        CHECK(readBackPerViewBias(dynamicPerViewBuf, &gotDynOut),
              "Readback(dynamicPerViewBuf) outside shadow pass failed");
        if (std::fabs(gotDynOut - origBias) >= 1e-7f) {
            std::fprintf(stderr, "  PerView Path A (outside shadow): got=%.7f expected=%.7f\n",
                         gotDynOut, origBias);
        }
        CHECK(std::fabs(gotDynOut - origBias) < 1e-7f,
              "PerView Path A (Map/Unmap) outside shadow pass cb1[71].x was modified");

        immCtx->UpdateSubresource(defaultPerViewBuf, 0, nullptr, payload, 0, 0);
        float gotDefOut = 0.0f;
        CHECK(readBackPerViewBias(defaultPerViewBuf, &gotDefOut),
              "Readback(defaultPerViewBuf) outside shadow pass failed");
        if (std::fabs(gotDefOut - origBias) >= 1e-7f) {
            std::fprintf(stderr, "  PerView Path B (outside shadow): got=%.7f expected=%.7f\n",
                         gotDefOut, origBias);
        }
        CHECK(std::fabs(gotDefOut - origBias) < 1e-7f,
              "PerView Path B (UpdateSubresource) outside shadow pass cb1[71].x was modified");

        SafeRelease(stagingPerViewBuf);
        SafeRelease(defaultPerViewBuf);
        SafeRelease(dynamicPerViewBuf);
    }

    // 5f) The scenery shadow atlas, stock or 16384x12288 with scenery distance detail, is left alone.
    for (UINT h = 4096; h <= 8192; h += 4096) {
        for (UINT w = 4096; w <= 8192; w += 1024) {
            ID3D11Texture2D* asmTex = makeTex2D(
                w, h, DXGI_FORMAT_R16_TYPELESS, D3D11_BIND_DEPTH_STENCIL | D3D11_BIND_SHADER_RESOURCE);
            CHECK(asmTex, "static shadow map creation failed");
            D3D11_TEXTURE2D_DESC asmDesc{};
            asmTex->GetDesc(&asmDesc);
            SafeRelease(asmTex);
            CHECK(asmDesc.Width == w && asmDesc.Height == h && asmDesc.Format == DXGI_FORMAT_R16_TYPELESS,
                  "scenery shadow atlas size or format changed");
        }
    }
    {
        // One 256-pixel tile, drawn with the game's bias, next to the same draw on an ordinary depth texture.
        const UINT bind = D3D11_BIND_DEPTH_STENCIL | D3D11_BIND_SHADER_RESOURCE;
        const UINT s = 1;
        ID3D11Texture2D* scenery = makeTex2D(6144, 4096, DXGI_FORMAT_R16_TYPELESS, bind);
        ID3D11Texture2D* plain = makeTex2D(256, 256, DXGI_FORMAT_R16_TYPELESS, bind);
        ID3D11Texture2D* sceneryCopy = makeTex2D(6144 * s, 4096 * s, DXGI_FORMAT_R16_TYPELESS, 0, D3D11_USAGE_STAGING, D3D11_CPU_ACCESS_READ);
        ID3D11Texture2D* plainCopy = makeTex2D(256, 256, DXGI_FORMAT_R16_TYPELESS, 0, D3D11_USAGE_STAGING, D3D11_CPU_ACCESS_READ);
        CHECK(scenery && plain && sceneryCopy && plainCopy, "scenery tile textures failed");
        D3D11_DEPTH_STENCIL_VIEW_DESC d16{};
        d16.Format = DXGI_FORMAT_D16_UNORM;
        d16.ViewDimension = D3D11_DSV_DIMENSION_TEXTURE2D;
        ID3D11DepthStencilView* sceneryDsv = nullptr;
        ID3D11DepthStencilView* plainDsv = nullptr;
        CHECK_HR(device->CreateDepthStencilView(scenery, &d16, &sceneryDsv), "scenery DSV failed");
        CHECK_HR(device->CreateDepthStencilView(plain, &d16, &plainDsv), "plain DSV failed");
        const D3D11_VIEWPORT tileVp{5888.0f, 256.0f, 256.0f, 256.0f, 0.0f, 1.0f};
        const D3D11_VIEWPORT plainVp{0.0f, 0.0f, 256.0f, 256.0f, 0.0f, 1.0f};
        const D3D11_RECT tileScissor{5888, 256, 6144, 512};
        const D3D11_RECT plainScissor{0, 0, 256, 256};
        immCtx->RSSetState(biasRs);
        immCtx->OMSetDepthStencilState(dsState, 0);
        immCtx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        immCtx->VSSetShader(vsQuad, nullptr, 0);
        immCtx->PSSetShader(nullptr, nullptr, 0);
        immCtx->ClearDepthStencilView(sceneryDsv, D3D11_CLEAR_DEPTH, 1.0f, 0);
        immCtx->ClearDepthStencilView(plainDsv, D3D11_CLEAR_DEPTH, 1.0f, 0);
        immCtx->OMSetRenderTargets(0, nullptr, sceneryDsv);
        immCtx->RSSetViewports(1, &tileVp);
        immCtx->RSSetScissorRects(1, &tileScissor);
        D3D11_VIEWPORT logicalVp{};
        UINT logicalCount = 1;
        immCtx->RSGetViewports(&logicalCount, &logicalVp);
        CHECK(logicalCount == 1 && logicalVp.TopLeftX == 5888.0f && logicalVp.Width == 256.0f,
              "the game must read back its own scenery viewport");
        immCtx->Draw(6, 0);
        immCtx->OMSetRenderTargets(0, nullptr, plainDsv);
        immCtx->RSSetViewports(1, &plainVp);
        immCtx->RSSetScissorRects(1, &plainScissor);
        immCtx->Draw(6, 0);
        immCtx->OMSetRenderTargets(0, nullptr, nullptr);
        immCtx->CopyResource(sceneryCopy, scenery);
        immCtx->CopyResource(plainCopy, plain);
        D3D11_MAPPED_SUBRESOURCE map{};
        CHECK_HR(immCtx->Map(plainCopy, 0, D3D11_MAP_READ, 0, &map), "Map(plainCopy) failed");
        const uint16_t want = *reinterpret_cast<const uint16_t*>(static_cast<const uint8_t*>(map.pData) + 128 * map.RowPitch + 128 * 2);
        immCtx->Unmap(plainCopy, 0);
        CHECK_HR(immCtx->Map(sceneryCopy, 0, D3D11_MAP_READ, 0, &map), "Map(sceneryCopy) failed");
        const auto at = [&](UINT x, UINT y) {
            return *reinterpret_cast<const uint16_t*>(static_cast<const uint8_t*>(map.pData) + static_cast<size_t>(y) * map.RowPitch + x * 2);
        };
        const bool covered = at(5888 * s, 256 * s) == want && at(6144 * s - 1, 512 * s - 1) == want;
        const bool contained = at(5888 * s - 1, 256 * s) == 65535 && at(5888 * s, 256 * s - 1) == 65535 &&
                               at(6144 * s - 1, 512 * s) == 65535;
        immCtx->Unmap(sceneryCopy, 0);
        CHECK(want < 65535 && covered, "a scenery tile did not fill its scaled area with the game's own bias");
        CHECK(contained, "a scenery tile drew outside its scaled area");
        SafeRelease(sceneryDsv);
        SafeRelease(plainDsv);
        SafeRelease(sceneryCopy);
        SafeRelease(plainCopy);
        SafeRelease(scenery);
        SafeRelease(plain);
        std::printf("[PASS] Scenery shadow atlas untouched\n");
    }

    if (renderdocApi) {
        ID3D11Texture2D* screen = nullptr;  // paint the window, so the saved frame has a screen to check
        ID3D11RenderTargetView* screenRtv = nullptr;
        CHECK_HR(swapChain->GetBuffer(0, IID_PPV_ARGS(&screen)), "GetBuffer failed under RenderDoc");
        CHECK_HR(device->CreateRenderTargetView(screen, nullptr, &screenRtv), "Window target failed under RenderDoc");
        const float paint[4] = {0.2f, 0.4f, 0.6f, 1.0f};
        immCtx->ClearRenderTargetView(screenRtv, paint);
        SafeRelease(screenRtv);
        SafeRelease(screen);
        CHECK_HR(swapChain->Present(0, 0), "Present failed under RenderDoc");
        CHECK(renderdocApi->EndFrameCapture(nullptr, nullptr) == 1 && renderdocApi->GetNumCaptures() == 1,
              "RenderDoc did not save the captured frame");
        std::printf("[PASS] RenderDoc saved a frame\n");
    }

    // 5b) Regression: binding swapchain backbuffer via OMSetRenderTargets(8, {bbRtv, nullptr...})
    // must not retain a COM ref that breaks ResizeBuffers; ClearState() must release borrowed G-buffers.
    {
        CHECK_HR(swapChain->ResizeBuffers(1, 640, 360, DXGI_FORMAT_B8G8R8A8_UNORM, 0),
                 "ResizeBuffers(640x360) setup failed");
        ID3D11Texture2D* bb = nullptr;
        ID3D11RenderTargetView* bbRtv = nullptr;
        CHECK_HR(swapChain->GetBuffer(0, IID_PPV_ARGS(&bb)), "GetBuffer(0) failed");
        CHECK_HR(device->CreateRenderTargetView(bb, nullptr, &bbRtv), "CreateRenderTargetView(bb) failed");
        ID3D11RenderTargetView* rtvs[8] = {bbRtv};
        immCtx->OMSetRenderTargets(8, rtvs, nullptr);
        immCtx->OMSetRenderTargets(0, nullptr, nullptr);
        SafeRelease(bbRtv);
        SafeRelease(bb);
        CHECK_HR(swapChain->ResizeBuffers(1, 800, 450, DXGI_FORMAT_B8G8R8A8_UNORM, 0),
                 "ResizeBuffers(800x450) failed after backbuffer bind");

        D3D11_TEXTURE2D_DESC gbDesc{};
        gbDesc.Width = 640;
        gbDesc.Height = 360;
        gbDesc.MipLevels = 1;
        gbDesc.ArraySize = 1;
        gbDesc.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
        gbDesc.SampleDesc.Count = 1;
        gbDesc.Usage = D3D11_USAGE_DEFAULT;
        gbDesc.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
        ID3D11Texture2D* gbTex[4] = {};
        ID3D11RenderTargetView* gbRtv[4] = {};
        for (int i = 0; i < 4; ++i) {
            CHECK_HR(device->CreateTexture2D(&gbDesc, nullptr, &gbTex[i]), "CreateTexture2D(gbuffer) failed");
            CHECK_HR(device->CreateRenderTargetView(gbTex[i], nullptr, &gbRtv[i]), "CreateRTV(gbuffer) failed");
        }
        immCtx->OMSetRenderTargets(4, gbRtv, nullptr);
        immCtx->ClearState();
        for (int i = 0; i < 4; ++i) {
            SafeRelease(gbRtv[i]);
            ULONG rc = gbTex[i]->Release();
            gbTex[i] = nullptr;
            if (i == 0) {
                CHECK(rc == 0, "ClearState() did not release borrowed G-buffer target");
            }
        }
        std::printf("[PASS] SwapChain ResizeBuffers + ClearState borrowed-target release\n");
    }

    // 6) Clean COM Release lifecycle down to refcount 0.
    immCtx->ClearState();
    immCtx->Flush();

    SafeRelease(atlas16Srv);
    SafeRelease(mainAtlas16);
    SafeRelease(atlasStaging);
    SafeRelease(dsState);
    SafeRelease(biasRs);
    SafeRelease(vsQuad);
    SafeRelease(atlasDsv);
    SafeRelease(mainAtlas);
    SafeRelease(swapChain);
    SafeRelease(factory);
    SafeRelease(immCtx);

    // Scale 1 = proxy disabled: device is the runtime's own, which an open view keeps alive.
    if (expectedScale == 1) SafeRelease(atlas16Dsv);
    const SIZE_T deviceBytes = expectedScale > 1 ? HeapSize(GetProcessHeap(), 0, device) : 0;
    CHECK(deviceBytes != static_cast<SIZE_T>(-1), "proxyDevice is not on the process heap");
    ULONG finalRef = device->Release();
    device = nullptr;
    CHECK(finalRef == 0, "proxyDevice refcount was not 0 after final Release()");

    // A shadow view that outlives the device must not reach the freed wrapper (0xFF = lock held: hangs).
    void* reused[64]{};
    for (void*& block : reused) {
        block = deviceBytes ? HeapAlloc(GetProcessHeap(), 0, deviceBytes) : nullptr;
        if (block) std::memset(block, 0xFF, deviceBytes);
    }
    SafeRelease(atlas16Dsv);
    for (void* block : reused) {
        if (block) HeapFree(GetProcessHeap(), 0, block);
    }

    DestroyWindow(hwnd);
    UnregisterClassW(wc.lpszClassName, wc.hInstance);
    FreeLibrary(compilerMod);
    FreeLibrary(d3d11Mod);

    std::printf(
        "[PASS] scale=%u treeScale=%u d32=%u (immDepth=%.6f, defDepth=%.6f, nonShadow=%.6f, d16Or32Depth=%.6f)\n",
        expectedScale, expectedTreeScale, expectD32, insideImm, insideDef, nonShadowDepthPx, inside16);
    return 0;
}
