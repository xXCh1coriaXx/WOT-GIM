#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif

#include <windows.h>
#include <d3d11.h>
#include <d3d11_1.h>
#include <d3dcompiler.h>
#include <dxgi.h>

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cwchar>

namespace {

// Explicit GUIDs to avoid external uuid/dxguid link dependencies under mingw.
const GUID kIID_IDXGIFactory = {
    0x7b7166ec, 0x21c7, 0x44ae, {0xb2, 0x1a, 0xc9, 0xae, 0x32, 0x1a, 0xe3, 0x69}
};
const GUID kIID_IDXGIAdapter = {
    0x2411e7e1, 0x12ac, 0x4ccf, {0xbd, 0x14, 0x97, 0x98, 0xe8, 0x53, 0x4d, 0xc0}
};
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

int main(int argc, char** argv) {
    UINT expectedScale = 2;
    UINT expectedTreeScale = 0;
    bool hasTreeScale = false;
    UINT expectD32 = 0;
    UINT expectAsmD32 = 0;
    bool hasExpectAsmD32 = false;
    UINT expectMaxLatency = 0;
    bool checkLatencyDisabled = false;
    UINT expectLatencyOnly = 0;
    wchar_t stage7PathBuf[MAX_PATH]{};
    const wchar_t* stage7Path = nullptr;

    bool checkAtlasFallback = false;
    bool printFrontCullHash = false;
    bool expectFrontCull = false;
    bool expectAffinityUnchanged = false;
    for (int i = 1; i < argc; ++i) {
        if (std::strcmp(argv[i], "--expected-scale") == 0 && i + 1 < argc) {
            expectedScale = static_cast<UINT>(std::strtoul(argv[++i], nullptr, 10));
        } else if (std::strcmp(argv[i], "--expected-tree-scale") == 0 && i + 1 < argc) {
            expectedTreeScale = static_cast<UINT>(std::strtoul(argv[++i], nullptr, 10));
            hasTreeScale = true;
        } else if (std::strcmp(argv[i], "--expect-d32") == 0 && i + 1 < argc) {
            expectD32 = static_cast<UINT>(std::strtoul(argv[++i], nullptr, 10));
        } else if (std::strcmp(argv[i], "--expect-asm-d32") == 0 && i + 1 < argc) {
            expectAsmD32 = static_cast<UINT>(std::strtoul(argv[++i], nullptr, 10));
            hasExpectAsmD32 = true;
        } else if (std::strcmp(argv[i], "--expect-max-latency") == 0 && i + 1 < argc) {
            expectMaxLatency = static_cast<UINT>(std::strtoul(argv[++i], nullptr, 10));
            if (expectMaxLatency == 0) {
                checkLatencyDisabled = true;
            }
        } else if (std::strcmp(argv[i], "--expect-latency-only") == 0 && i + 1 < argc) {
            expectLatencyOnly = static_cast<UINT>(std::strtoul(argv[++i], nullptr, 10));
        } else if (std::strcmp(argv[i], "--print-front-cull-vs-hash") == 0) {
            printFrontCullHash = true;
        } else if (std::strcmp(argv[i], "--expect-front-cull") == 0) {
            expectFrontCull = true;
        } else if (std::strcmp(argv[i], "--check-atlas-fallback") == 0) {
            checkAtlasFallback = true;
        } else if (std::strcmp(argv[i], "--expect-affinity-unchanged") == 0) {
            expectAffinityUnchanged = true;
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
    if (!hasExpectAsmD32) {
        expectAsmD32 = expectD32;
    }
    CHECK(expectAsmD32 <= 1, "expectAsmD32 must be 0 or 1");

    SetEnvironmentVariableW(L"EU_SHADOW_PROXY_TEST", L"1");

    DWORD_PTR originalProcessMask = 0;
    DWORD_PTR systemMask = 0;
    if (expectAffinityUnchanged) {
        CHECK(GetProcessAffinityMask(GetCurrentProcess(), &originalProcessMask, &systemMask),
              "could not read original test process affinity");
    }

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

    if (checkAtlasFallback) {
        const D3D_FEATURE_LEVEL requested = D3D_FEATURE_LEVEL_10_0;
        D3D_FEATURE_LEVEL actual{};
        ID3D11Device* device = nullptr;
        CHECK_HR(pCreateDevice(nullptr, D3D_DRIVER_TYPE_WARP, nullptr, 0, &requested, 1,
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
    ID3D11Device* origDevice = nullptr;
    ID3D11DeviceContext* origImmCtx = nullptr;
    CHECK_HR(pCreateDevice(nullptr, D3D_DRIVER_TYPE_WARP, nullptr, 0,
                           fls, 2, D3D11_SDK_VERSION,
                           &origDevice, &actualFl, &origImmCtx),
             "D3D11CreateDevice(WARP) failed");
    CHECK(origDevice != nullptr && origImmCtx != nullptr, "Null device or immediate context");

    // Reproduce WoT's IDXGIDevice -> IDXGIAdapter -> IDXGIFactory & IDXGIDevice -> ID3D11Device round-trip.
    IDXGIDevice* dxgiDev = nullptr;
    CHECK_HR(origDevice->QueryInterface(kIID_IDXGIDevice, reinterpret_cast<void**>(&dxgiDev)),
             "QueryInterface(IID_IDXGIDevice) failed");

    if (expectMaxLatency > 0 || checkLatencyDisabled) {
        IDXGIDevice1* dxgiDev1 = nullptr;
        CHECK_HR(origDevice->QueryInterface(kIID_IDXGIDevice1, reinterpret_cast<void**>(&dxgiDev1)),
                 "QueryInterface(IID_IDXGIDevice1) failed");
        UINT gotLat = 0;
        CHECK_HR(dxgiDev1->GetMaximumFrameLatency(&gotLat), "GetMaximumFrameLatency failed");
        if (expectMaxLatency > 0) {
            CHECK(gotLat == expectMaxLatency, "Initial GetMaximumFrameLatency did not match expectMaxLatency");
            CHECK_HR(dxgiDev1->SetMaximumFrameLatency(3), "SetMaximumFrameLatency(3) failed");
            gotLat = 0;
            CHECK_HR(dxgiDev1->GetMaximumFrameLatency(&gotLat), "GetMaximumFrameLatency after override failed");
            CHECK(gotLat == expectMaxLatency, "SetMaximumFrameLatency(3) was not clamped to expectMaxLatency");
        } else {
            if (expectLatencyOnly > 0) {
                CHECK(gotLat == expectLatencyOnly, "Enabled=0 did not apply MaxFrameLatency (latency-only path)");
            }
            CHECK_HR(dxgiDev1->SetMaximumFrameLatency(3), "SetMaximumFrameLatency(3) in disabled mode failed");
            gotLat = 0;
            CHECK_HR(dxgiDev1->GetMaximumFrameLatency(&gotLat), "GetMaximumFrameLatency in disabled mode failed");
            CHECK(gotLat == 3, "Disabled proxy still forced MaxFrameLatency instead of keeping 3");
        }
        SafeRelease(dxgiDev1);
    }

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
        CHECK(expectFrontCull ? cullDepth > 0.999f : (cullDepth > 0.49f && cullDepth < 0.51f),
              expectFrontCull ? "Listed VS was not front-face culled in the shadow pass"
                              : "Unlisted VS changed culling in the shadow pass");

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
        std::printf("[PASS] FrontCullCasterVS %s\n", expectFrontCull ? "flips culling" : "unlisted: unchanged");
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
    const char* psCmpSrc =
        "Texture2D<float> t0 : register(t0);\n"
        "SamplerComparisonState s0 : register(s0);\n"
        "float4 main() : SV_Target {\n"
        "    float lit = t0.SampleCmpLevelZero(s0, float2(0.75, 1.0 / 6.0), 0.20);\n"
        "    float shadowed = t0.SampleCmpLevelZero(s0, float2(0.75, 1.0 / 6.0), 0.30);\n"
        "    float outside = t0.SampleCmpLevelZero(s0, float2(0.25, 1.0 / 6.0), 0.50);\n"
        "    return float4(lit, shadowed, outside, 1.0);\n"
        "}\n";
    ID3DBlob* cmpBlob = nullptr;
    CHECK_HR(pD3DCompile(psCmpSrc, std::strlen(psCmpSrc), "psCmp", nullptr, nullptr,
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
        const float expectedPatchedBias = proxyEnabled ? -0.00005f : origBias;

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

    // 5f) ASM static shadow atlas (kind=3: 4096x4096, 6144x4096, 8192x4096) D32 promotion + 1x viewport check.
    {
        auto verifyAsmAtlas = [&](UINT w, UINT h, bool testDraw) -> bool {
            ID3D11Texture2D* asmTex = makeTex2D(
                w, h, DXGI_FORMAT_R16_TYPELESS,
                D3D11_BIND_DEPTH_STENCIL | D3D11_BIND_SHADER_RESOURCE);
            if (!asmTex) {
                std::fprintf(stderr, "[FAIL] CreateTexture2D(%ux%u R16_TYPELESS) failed\n", w, h);
                return false;
            }
            D3D11_TEXTURE2D_DESC asmDesc{};
            asmTex->GetDesc(&asmDesc);
            if (asmDesc.Width != w || asmDesc.Height != h) {
                std::fprintf(stderr, "[FAIL] ASM atlas %ux%u scaled unexpectedly to %ux%u\n",
                             w, h, asmDesc.Width, asmDesc.Height);
                SafeRelease(asmTex);
                return false;
            }
            DXGI_FORMAT expectedTexFmt = expectAsmD32 ? DXGI_FORMAT_R32_TYPELESS : DXGI_FORMAT_R16_TYPELESS;
            if (asmDesc.Format != expectedTexFmt) {
                std::fprintf(stderr, "[FAIL] ASM atlas %ux%u format=%u expected=%u\n",
                             w, h, static_cast<unsigned>(asmDesc.Format), static_cast<unsigned>(expectedTexFmt));
                SafeRelease(asmTex);
                return false;
            }

            D3D11_DEPTH_STENCIL_VIEW_DESC asmDsvDesc{};
            asmDsvDesc.Format = DXGI_FORMAT_D16_UNORM;
            asmDsvDesc.ViewDimension = D3D11_DSV_DIMENSION_TEXTURE2D;
            ID3D11DepthStencilView* asmDsv = nullptr;
            if (FAILED(device->CreateDepthStencilView(asmTex, &asmDsvDesc, &asmDsv)) || !asmDsv) {
                std::fprintf(stderr, "[FAIL] CreateDepthStencilView(%ux%u ASM) failed\n", w, h);
                SafeRelease(asmTex);
                return false;
            }
            D3D11_DEPTH_STENCIL_VIEW_DESC gotAsmDsv{};
            asmDsv->GetDesc(&gotAsmDsv);
            DXGI_FORMAT expectedDsvFmt = expectAsmD32 ? DXGI_FORMAT_D32_FLOAT : DXGI_FORMAT_D16_UNORM;
            if (gotAsmDsv.Format != expectedDsvFmt) {
                std::fprintf(stderr, "[FAIL] ASM DSV %ux%u format=%u expected=%u\n",
                             w, h, static_cast<unsigned>(gotAsmDsv.Format), static_cast<unsigned>(expectedDsvFmt));
                SafeRelease(asmDsv);
                SafeRelease(asmTex);
                return false;
            }

            D3D11_SHADER_RESOURCE_VIEW_DESC asmSrvDesc{};
            asmSrvDesc.Format = DXGI_FORMAT_R16_UNORM;
            asmSrvDesc.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
            asmSrvDesc.Texture2D.MipLevels = 1;
            ID3D11ShaderResourceView* asmSrv = nullptr;
            if (FAILED(device->CreateShaderResourceView(asmTex, &asmSrvDesc, &asmSrv)) || !asmSrv) {
                std::fprintf(stderr, "[FAIL] CreateShaderResourceView(%ux%u ASM) failed\n", w, h);
                SafeRelease(asmDsv);
                SafeRelease(asmTex);
                return false;
            }
            D3D11_SHADER_RESOURCE_VIEW_DESC gotAsmSrv{};
            asmSrv->GetDesc(&gotAsmSrv);
            DXGI_FORMAT expectedSrvFmt = expectAsmD32 ? DXGI_FORMAT_R32_FLOAT : DXGI_FORMAT_R16_UNORM;
            if (gotAsmSrv.Format != expectedSrvFmt) {
                std::fprintf(stderr, "[FAIL] ASM SRV %ux%u format=%u expected=%u\n",
                             w, h, static_cast<unsigned>(gotAsmSrv.Format), static_cast<unsigned>(expectedSrvFmt));
                SafeRelease(asmSrv);
                SafeRelease(asmDsv);
                SafeRelease(asmTex);
                return false;
            }

            if (testDraw) {
                D3D11_VIEWPORT asmVp{1024.0f, 512.0f, 2048.0f, 2048.0f, 0.0f, 1.0f};
                D3D11_RECT asmSc{1024, 512, 3072, 2560};
                immCtx->ClearDepthStencilView(asmDsv, D3D11_CLEAR_DEPTH, 1.0f, 0);
                immCtx->OMSetRenderTargets(0, nullptr, asmDsv);
                immCtx->RSSetViewports(1, &asmVp);
                immCtx->RSSetScissorRects(1, &asmSc);
                immCtx->RSSetState(biasRs);
                immCtx->OMSetDepthStencilState(dsState, 0);
                immCtx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
                immCtx->VSSetShader(vsQuad, nullptr, 0);
                immCtx->PSSetShader(nullptr, nullptr, 0);

                UINT gotAsmNumVp = 1;
                D3D11_VIEWPORT gotAsmVp{};
                immCtx->RSGetViewports(&gotAsmNumVp, &gotAsmVp);
                if (gotAsmNumVp != 1 || gotAsmVp.TopLeftX != 1024.0f || gotAsmVp.TopLeftY != 512.0f ||
                    gotAsmVp.Width != 2048.0f || gotAsmVp.Height != 2048.0f) {
                    std::fprintf(stderr, "[FAIL] RSGetViewports on ASM DSV %ux%u did not stay 1x\n", w, h);
                    immCtx->OMSetRenderTargets(0, nullptr, nullptr);
                    SafeRelease(asmSrv);
                    SafeRelease(asmDsv);
                    SafeRelease(asmTex);
                    return false;
                }

                immCtx->Draw(6, 0);
                immCtx->OMSetRenderTargets(0, nullptr, nullptr);

                ID3D11Texture2D* asmStaging = makeTex2D(
                    w, h, expectedTexFmt, 0, D3D11_USAGE_STAGING, D3D11_CPU_ACCESS_READ);
                if (!asmStaging) {
                    std::fprintf(stderr, "[FAIL] Failed to create ASM staging texture\n");
                    SafeRelease(asmSrv);
                    SafeRelease(asmDsv);
                    SafeRelease(asmTex);
                    return false;
                }
                immCtx->CopyResource(asmStaging, asmTex);

                D3D11_MAPPED_SUBRESOURCE mappedAsm{};
                if (FAILED(immCtx->Map(asmStaging, 0, D3D11_MAP_READ, 0, &mappedAsm))) {
                    std::fprintf(stderr, "[FAIL] Map(asmStaging) failed\n");
                    SafeRelease(asmStaging);
                    SafeRelease(asmSrv);
                    SafeRelease(asmDsv);
                    SafeRelease(asmTex);
                    return false;
                }
                const uint8_t* baseAsm = static_cast<const uint8_t*>(mappedAsm.pData);
                const UINT inX = 1024 + 16;
                const UINT inY = 512 + 16;
                const UINT outX = 16;
                const UINT outY = 16;
                float asmIn = 0.0f;
                float asmOut = 0.0f;
                if (expectAsmD32) {
                    asmIn = *reinterpret_cast<const float*>(
                        baseAsm + static_cast<size_t>(inY) * mappedAsm.RowPitch + static_cast<size_t>(inX) * 4);
                    asmOut = *reinterpret_cast<const float*>(
                        baseAsm + static_cast<size_t>(outY) * mappedAsm.RowPitch + static_cast<size_t>(outX) * 4);
                } else {
                    uint16_t rawIn = *reinterpret_cast<const uint16_t*>(
                        baseAsm + static_cast<size_t>(inY) * mappedAsm.RowPitch + static_cast<size_t>(inX) * 2);
                    uint16_t rawOut = *reinterpret_cast<const uint16_t*>(
                        baseAsm + static_cast<size_t>(outY) * mappedAsm.RowPitch + static_cast<size_t>(outX) * 2);
                    asmIn = static_cast<float>(rawIn) / 65535.0f;
                    asmOut = static_cast<float>(rawOut) / 65535.0f;
                }
                immCtx->Unmap(asmStaging, 0);
                SafeRelease(asmStaging);

                bool depthOk = expectAsmD32
                    ? (std::fabs(asmIn - 0.25f) < 1e-5f)
                    : (asmIn >= 0.249f && asmIn <= 0.255f);
                if (!depthOk || asmOut <= 0.999f) {
                    std::fprintf(stderr, "[FAIL] ASM %ux%u draw depth mismatch: in=%.6f out=%.6f\n",
                                 w, h, asmIn, asmOut);
                    SafeRelease(asmSrv);
                    SafeRelease(asmDsv);
                    SafeRelease(asmTex);
                    return false;
                }
            }

            SafeRelease(asmSrv);
            SafeRelease(asmDsv);
            SafeRelease(asmTex);
            return true;
        };

        CHECK(verifyAsmAtlas(6144, 4096, true), "ASM 6144x4096 atlas verification failed");
        CHECK(verifyAsmAtlas(4096, 4096, true), "ASM 4096x4096 atlas verification failed");
        CHECK(verifyAsmAtlas(8192, 4096, false), "ASM 8192x4096 atlas verification failed");
    }

    // 6) Clean COM Release lifecycle down to refcount 0.
    immCtx->ClearState();
    immCtx->Flush();

    SafeRelease(atlas16Srv);
    SafeRelease(atlas16Dsv);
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

    ULONG finalRef = device->Release();
    device = nullptr;
    CHECK(finalRef == 0, "proxyDevice refcount was not 0 after final Release()");

    DestroyWindow(hwnd);
    UnregisterClassW(wc.lpszClassName, wc.hInstance);
    FreeLibrary(compilerMod);
    FreeLibrary(d3d11Mod);

    if (expectAffinityUnchanged) {
        DWORD_PTR finalProcessMask = 0;
        CHECK(GetProcessAffinityMask(GetCurrentProcess(), &finalProcessMask, &systemMask),
              "could not read final test process affinity");
        CHECK(originalProcessMask == finalProcessMask, "passthrough changed test process affinity");
    }

    std::printf(
        "[PASS] scale=%u treeScale=%u d32=%u (immDepth=%.6f, defDepth=%.6f, nonShadow=%.6f, d16Or32Depth=%.6f)\n",
        expectedScale, expectedTreeScale, expectD32, insideImm, insideDef, nonShadowDepthPx, inside16);
    return 0;
}
