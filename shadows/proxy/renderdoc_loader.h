#pragma once

// Loads RenderDoc under the proxy for one F10 capture session. Included once, by dllmain.cpp.
// It does nothing unless unified/web/capture_session.py started the game with these variables:
//   WOTGIM_RENDERDOC      path of renderdoc.dll
//   WOTGIM_RENDERDOC_OUT  path prefix of the saved frames
//   WOTGIM_RENDERDOC_FRAMES  optional, frames per F11 burst (2-64, default 8)
//
// RenderDoc has to sit below the proxy, or it would save the shadow maps before they are enlarged:
//   - The game creates two probe devices and then the one it draws with. RenderDoc hooks the game's
//     imports when it loads, so it loads inside the third call, which has already reached the proxy.
//   - RenderDoc looks up the "real" d3d11.dll by name and finds this proxy. g_createDepth sends that
//     second entry to the saved system function. Without it the two call each other forever.
//   - The game passes our device wrapper to CreateSwapChain, and RenderDoc only accepts its own device.

#include <winsock2.h>
#include <wchar.h>
#include "renderdoc_app.h"

static PFN_D3D11_CREATE_DEVICE g_sysCreateDevice = nullptr;
static PFN_D3D11_CREATE_DEVICE_AND_SWAP_CHAIN g_sysCreateDeviceAndSwapChain = nullptr;
static thread_local int g_createDepth = 0;

typedef HRESULT (STDMETHODCALLTYPE *PFN_CreateSwapChain)(IDXGIFactory*, IUnknown*, DXGI_SWAP_CHAIN_DESC*, IDXGISwapChain**);
static PFN_CreateSwapChain g_rdCreateSwapChain = nullptr;
static ID3D11Device* g_rdDevice = nullptr;       // RenderDoc's device, the one under our wrapper
static ID3D11Device* g_wrapperDevice = nullptr;  // what the game holds

static HRESULT STDMETHODCALLTYPE CreateSwapChainBelowProxy(
    IDXGIFactory* self, IUnknown* device, DXGI_SWAP_CHAIN_DESC* desc, IDXGISwapChain** out) {
    static const GUID kDevice = {0xdb6f6ddb, 0xac77, 0x4e88, {0x82, 0x53, 0x81, 0x9d, 0xf9, 0xbb, 0xf1, 0x40}};
    ID3D11Device* d3d = nullptr;
    IUnknown* target = device;
    if (device && SUCCEEDED(device->QueryInterface(kDevice, reinterpret_cast<void**>(&d3d))) && d3d) {
        if (d3d == g_wrapperDevice) {
            target = g_rdDevice;
        }
        d3d->Release();
    }
    return g_rdCreateSwapChain(self, target, desc, out);
}

// Call after the proxy wrapped a device that RenderDoc created.
static void HookSwapChain(ID3D11Device* rdDevice, ID3D11Device* wrapper) {
    static const GUID kDxgiDevice = {0x54ec77fa, 0x1377, 0x44e6, {0x8c, 0x32, 0x88, 0xfd, 0x5f, 0x44, 0xc8, 0x4c}};
    static const GUID kFactory = {0x7b7166ec, 0x21c7, 0x44ae, {0xb2, 0x1a, 0xc9, 0xae, 0x32, 0x1a, 0xe3, 0x69}};
    constexpr size_t kCreateSwapChainSlot = 10;
    if (!g_sysCreateDevice || g_rdCreateSwapChain) {
        return;
    }
    IDXGIDevice* dxgi = nullptr;
    IDXGIAdapter* adapter = nullptr;
    IDXGIFactory* factory = nullptr;
    if (SUCCEEDED(rdDevice->QueryInterface(kDxgiDevice, reinterpret_cast<void**>(&dxgi))) &&
        SUCCEEDED(dxgi->GetAdapter(&adapter)) &&
        SUCCEEDED(adapter->GetParent(kFactory, reinterpret_cast<void**>(&factory)))) {
        void** slot = *reinterpret_cast<void***>(factory) + kCreateSwapChainSlot;
        DWORD old = 0;
        if (VirtualProtect(slot, sizeof(void*), PAGE_READWRITE, &old)) {
            g_rdDevice = rdDevice;
            g_wrapperDevice = wrapper;
            g_rdCreateSwapChain = reinterpret_cast<PFN_CreateSwapChain>(*slot);
            *slot = reinterpret_cast<void*>(CreateSwapChainBelowProxy);
            VirtualProtect(slot, sizeof(void*), old, &old);
        }
    }
    if (factory) factory->Release();
    if (adapter) adapter->Release();
    if (dxgi) dxgi->Release();
}

// RenderDoc listens on the first free port of 38920-38927 for remote control, open to the network.
// Holding all of them while it loads makes it give up, so nothing listens and the firewall never asks.
static HMODULE LoadWithoutNetwork(const wchar_t* dll) {
    constexpr int kPorts = 8;
    WSADATA data;
    if (WSAStartup(MAKEWORD(2, 2), &data) != 0) {
        return nullptr;
    }
    SOCKET held[kPorts];
    bool all = true;
    for (int i = 0; i < kPorts; ++i) {
        held[i] = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
        BOOL on = TRUE;
        setsockopt(held[i], SOL_SOCKET, SO_EXCLUSIVEADDRUSE, reinterpret_cast<const char*>(&on), sizeof(on));
        sockaddr_in address = {};
        address.sin_family = AF_INET;
        address.sin_port = htons(static_cast<u_short>(38920 + i));
        // A port another program already uses is just as unavailable to RenderDoc.
        if (bind(held[i], reinterpret_cast<sockaddr*>(&address), sizeof(address)) != 0 &&
            WSAGetLastError() != WSAEADDRINUSE) {
            all = false;
        }
    }
    HMODULE module = all ? LoadLibraryW(dll) : nullptr;
    for (SOCKET s : held) {
        closesocket(s);
    }
    WSACleanup();
    return module;
}

// F11 saves WOTGIM_RENDERDOC_FRAMES (default 8) consecutive frames, one .rdc each, for temporal work.
// RenderDoc's own key handling only does single frames, so a small thread polls F11 while the game has focus.
static RENDERDOC_API_1_6_0* g_rdApi = nullptr;
static uint32_t g_rdBurstFrames = 8;

static DWORD WINAPI RenderDocBurstKeyThread(void*) {
    bool wasDown = false;
    for (;;) {
        Sleep(20);
        DWORD pid = 0;
        GetWindowThreadProcessId(GetForegroundWindow(), &pid);
        const bool down = pid == GetCurrentProcessId() && (GetAsyncKeyState(VK_F11) & 0x8000) != 0;
        if (down && !wasDown && !g_rdApi->IsFrameCapturing()) {
            g_rdApi->TriggerMultiFrameCapture(g_rdBurstFrames);
            ProxyLog(1, "RenderDoc: F11 burst of %u frames", g_rdBurstFrames);
        }
        wasDown = down;
    }
}

static void StartRenderDocBurstKey(RENDERDOC_API_1_6_0* api) {
    wchar_t text[16];
    const DWORD n = GetEnvironmentVariableW(L"WOTGIM_RENDERDOC_FRAMES", text, 16);
    if (n > 0 && n < 16) {
        const unsigned long v = wcstoul(text, nullptr, 10);
        if (v >= 2 && v <= 64) g_rdBurstFrames = static_cast<uint32_t>(v);
    }
    g_rdApi = api;
    if (HANDLE thread = CreateThread(nullptr, 0, RenderDocBurstKeyThread, nullptr, 0, nullptr)) {
        CloseHandle(thread);
    }
}

static void LoadRenderDoc(const wchar_t* dll) {
    HMODULE module = LoadWithoutNetwork(dll);
    auto getApi = module ? reinterpret_cast<pRENDERDOC_GetAPI>(
        reinterpret_cast<void*>(GetProcAddress(module, "RENDERDOC_GetAPI"))) : nullptr;
    RENDERDOC_API_1_6_0* api = nullptr;
    if (!getApi || getApi(eRENDERDOC_API_Version_1_6_0, reinterpret_cast<void**>(&api)) != 1) {
        ProxyLog(1, "RenderDoc: could not load (error=%lu)", GetLastError());
        return;
    }
    RENDERDOC_InputButton key = eRENDERDOC_Key_F10;
    api->SetCaptureKeys(&key, 1);
    api->SetFocusToggleKeys(nullptr, 0);
    api->SetCaptureOptionU32(eRENDERDOC_Option_CaptureAllCmdLists, 1);
    api->MaskOverlayBits(0, 0);
    api->UnloadCrashHandler();
    wchar_t out[MAX_PATH];
    char outUtf8[MAX_PATH * 3];
    if (GetEnvironmentVariableW(L"WOTGIM_RENDERDOC_OUT", out, MAX_PATH) &&
        WideCharToMultiByte(CP_UTF8, 0, out, -1, outUtf8, sizeof(outUtf8), nullptr, nullptr)) {
        api->SetCaptureFilePathTemplate(outUtf8);
    }
    // Loading patched the system library's exports, so look them up again.
    g_sysCreateDeviceAndSwapChain = g_realCreateDeviceAndSwapChain;
    g_sysCreateDevice = g_realCreateDevice;
    g_realCreateDevice = reinterpret_cast<PFN_D3D11_CREATE_DEVICE>(GetProcAddress(g_realD3D11, "D3D11CreateDevice"));
    g_realCreateDeviceAndSwapChain = reinterpret_cast<PFN_D3D11_CREATE_DEVICE_AND_SWAP_CHAIN>(
        GetProcAddress(g_realD3D11, "D3D11CreateDeviceAndSwapChain"));
    StartRenderDocBurstKey(api);
    ProxyLog(1, "RenderDoc: loaded, F10 captures one frame, F11 %u in a row", g_rdBurstFrames);
}

// Call first in both create functions. `caller` is the game's return address.
static void MaybeLoadRenderDoc(bool wantsDevice, void* caller) {
    constexpr LONG kGameDeviceCall = 3;
    static volatile LONG calls = 0;
    wchar_t dll[MAX_PATH];
    if (g_createDepth || !wantsDevice || !IsGameCaller(caller) ||
        InterlockedIncrement(&calls) != kGameDeviceCall) {
        return;
    }
    const DWORD length = GetEnvironmentVariableW(L"WOTGIM_RENDERDOC", dll, MAX_PATH);
    if (length > 0 && length < MAX_PATH) {
        LoadRenderDoc(dll);
    }
}
