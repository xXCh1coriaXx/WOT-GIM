#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <dxgi.h>

#include "config.h"
#include "proxy_d3d11.h"

namespace {

static HMODULE g_selfModule = nullptr;
static INIT_ONCE g_realDllOnce = INIT_ONCE_STATIC_INIT;
static HMODULE g_realD3D11 = nullptr;
static PFN_D3D11_CREATE_DEVICE g_realCreateDevice = nullptr;
static PFN_D3D11_CREATE_DEVICE_AND_SWAP_CHAIN g_realCreateDeviceAndSwapChain = nullptr;

static BOOL CALLBACK LoadRealD3D11Callback(PINIT_ONCE, PVOID, PVOID*) {
    wchar_t sysDir[MAX_PATH] = {};
    UINT len = GetSystemDirectoryW(sysDir, MAX_PATH);
    if (len == 0 || len >= MAX_PATH - 16) {
        return TRUE;
    }

    const wchar_t suffix[] = L"\\d3d11.dll";
    for (UINT i = 0; i < sizeof(suffix) / sizeof(suffix[0]); ++i) {
        sysDir[len + i] = suffix[i];
    }

    g_realD3D11 = LoadLibraryW(sysDir);
    if (g_realD3D11) {
        g_realCreateDevice = reinterpret_cast<PFN_D3D11_CREATE_DEVICE>(
            GetProcAddress(g_realD3D11, "D3D11CreateDevice"));
        g_realCreateDeviceAndSwapChain = reinterpret_cast<PFN_D3D11_CREATE_DEVICE_AND_SWAP_CHAIN>(
            GetProcAddress(g_realD3D11, "D3D11CreateDeviceAndSwapChain"));
    }
    return TRUE;
}

static void EnsureRealD3D11Loaded() {
    InitOnceExecuteOnce(&g_realDllOnce, LoadRealD3D11Callback, nullptr, nullptr);
}

#include "renderdoc_loader.h"

} // namespace

extern "C" void* resolve_d3d11_export(unsigned int idx) {
    if (idx >= FWD_EXPORT_COUNT) {
        return nullptr;
    }
    EnsureRealD3D11Loaded();
    if (!g_realD3D11) {
        return nullptr;
    }
    void* fn = reinterpret_cast<void*>(GetProcAddress(g_realD3D11, g_fwd_names[idx]));
    InterlockedExchangePointer(&g_fwd_ptrs[idx], fn);
    return fn;
}

extern "C" HRESULT WINAPI proxy_D3D11CreateDevice(
    IDXGIAdapter* pAdapter,
    D3D_DRIVER_TYPE DriverType,
    HMODULE Software,
    UINT Flags,
    const D3D_FEATURE_LEVEL* pFeatureLevels,
    UINT FeatureLevels,
    UINT SDKVersion,
    ID3D11Device** ppDevice,
    D3D_FEATURE_LEVEL* pFeatureLevel,
    ID3D11DeviceContext** ppImmediateContext) {
    InitProxyConfigAndLog(g_selfModule);
    EnsureRealD3D11Loaded();
    MaybeLoadRenderDoc(ppDevice != nullptr, __builtin_return_address(0));
    if (!g_realCreateDevice) {
        return E_FAIL;
    }
    if (g_createDepth && g_sysCreateDevice) {
        return g_sysCreateDevice(
            pAdapter, DriverType, Software, Flags,
            pFeatureLevels, FeatureLevels, SDKVersion,
            ppDevice, pFeatureLevel, ppImmediateContext);
    }

    ++g_createDepth;
    HRESULT hr = g_realCreateDevice(
        pAdapter, DriverType, Software, Flags,
        pFeatureLevels, FeatureLevels, SDKVersion,
        ppDevice, pFeatureLevel, ppImmediateContext);
    --g_createDepth;

    if (SUCCEEDED(hr) && ppDevice && *ppDevice) {
        void* retAddr = __builtin_return_address(0);
        if (ShouldWrapCaller(g_selfModule, retAddr)) {
            ID3D11Device* below = *ppDevice;
            WrapD3D11Device(ppDevice, ppImmediateContext);
            HookSwapChain(below, *ppDevice);
            const ProxyConfig& cfg = GetProxyConfig();
            ProxyLog(1, "Wrapped D3D11CreateDevice (atlasScale=%u, treeAtlasScale=%u, driverType=%u)",
                     cfg.atlasScale, cfg.treeAtlasScale, static_cast<unsigned>(DriverType));
        }
    }

    return hr;
}

extern "C" HRESULT WINAPI proxy_D3D11CreateDeviceAndSwapChain(
    IDXGIAdapter* pAdapter,
    D3D_DRIVER_TYPE DriverType,
    HMODULE Software,
    UINT Flags,
    const D3D_FEATURE_LEVEL* pFeatureLevels,
    UINT FeatureLevels,
    UINT SDKVersion,
    const DXGI_SWAP_CHAIN_DESC* pSwapChainDesc,
    IDXGISwapChain** ppSwapChain,
    ID3D11Device** ppDevice,
    D3D_FEATURE_LEVEL* pFeatureLevel,
    ID3D11DeviceContext** ppImmediateContext) {
    InitProxyConfigAndLog(g_selfModule);
    EnsureRealD3D11Loaded();
    MaybeLoadRenderDoc(ppDevice != nullptr, __builtin_return_address(0));
    if (!g_realCreateDeviceAndSwapChain) {
        return E_FAIL;
    }
    if (g_createDepth && g_sysCreateDeviceAndSwapChain) {
        return g_sysCreateDeviceAndSwapChain(
            pAdapter, DriverType, Software, Flags,
            pFeatureLevels, FeatureLevels, SDKVersion,
            pSwapChainDesc, ppSwapChain, ppDevice, pFeatureLevel, ppImmediateContext);
    }

    ++g_createDepth;
    HRESULT hr = g_realCreateDeviceAndSwapChain(
        pAdapter, DriverType, Software, Flags,
        pFeatureLevels, FeatureLevels, SDKVersion,
        pSwapChainDesc, ppSwapChain, ppDevice, pFeatureLevel, ppImmediateContext);
    --g_createDepth;

    if (SUCCEEDED(hr) && ppDevice && *ppDevice) {
        void* retAddr = __builtin_return_address(0);
        if (ShouldWrapCaller(g_selfModule, retAddr)) {
            ID3D11Device* below = *ppDevice;
            WrapD3D11Device(ppDevice, ppImmediateContext);
            HookSwapChain(below, *ppDevice);
            const ProxyConfig& cfg = GetProxyConfig();
            ProxyLog(1, "Wrapped D3D11CreateDeviceAndSwapChain (atlasScale=%u, treeAtlasScale=%u, driverType=%u)",
                     cfg.atlasScale, cfg.treeAtlasScale, static_cast<unsigned>(DriverType));
        }
    }

    return hr;
}

extern "C" BOOL WINAPI DllMain(HINSTANCE hinstDLL, DWORD fdwReason, LPVOID lpvReserved) {
    if (fdwReason == DLL_PROCESS_ATTACH) {
        g_selfModule = hinstDLL;
        DisableThreadLibraryCalls(hinstDLL);
    } else if (fdwReason == DLL_PROCESS_DETACH) {
        LogSlowMaps();
        if (!lpvReserved) {
            ShutdownProxyLog();
        }
    }
    return TRUE;
}
