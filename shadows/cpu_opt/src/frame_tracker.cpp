#include "frame_tracker.h"
#include "config.h"
#include "hook_utils.h"
#include "os_sched.h"

#include <intrin.h>
#include <dxgi1_2.h>
#include <d3d11.h>
#include <stdio.h>
#include <string.h>

namespace {

struct FrameRecord {
    uint64_t idx;
    uint64_t qpcStart;
    double frameMs;
    double workMs;
    double presentMs;
    DWORD tid;
    uint64_t mainCycles;    // CPU cycles of the main thread since the last frame
    uint64_t presentCycles; // and of the thread that presents
    int mainCore;           // processor each last ran on, -1 if unknown
    int presentCore;
};

static constexpr size_t kMaxFrames = 524288;
static FrameRecord* g_frames = nullptr;
static volatile LONG64 g_writeIdx = 0;
static volatile LONG64 g_flushIdx = 0;

static LARGE_INTEGER g_qpcFreq = {};
static double g_invFreqMs = 0.0;
static volatile LONG64 g_frameCount = 0;
static volatile uint64_t g_prevEnterQpc = 0;
static volatile uint64_t g_prevExitQpc = 0;
static volatile DWORD g_renderTid = 0;
static DWORD g_mainTid = 0;
static HANDLE g_mainThread = nullptr;
static uint64_t g_prevMainCycles = 0, g_prevPresentCycles = 0;
static volatile LONG g_mainCore = -1;
static uint64_t g_tsc0 = 0, g_qpc0 = 0;  // for cycles to ms

static HANDLE g_writerThread = nullptr;
static HANDLE g_stopEvent = nullptr;
static FILE* g_csvFile = nullptr;

using PFN_GetProcAddress = FARPROC(WINAPI*)(HMODULE, LPCSTR);
using PFN_PeekMessage = BOOL(WINAPI*)(LPMSG, HWND, UINT, UINT, UINT);
using PFN_CreateDXGIFactory = HRESULT(WINAPI*)(REFIID, void**);
using PFN_CreateDXGIFactory1 = HRESULT(WINAPI*)(REFIID, void**);
using PFN_CreateDXGIFactory2 = HRESULT(WINAPI*)(UINT, REFIID, void**);
using PFN_D3D11CreateDeviceAndSwapChain = HRESULT(WINAPI*)(
    IDXGIAdapter*, D3D_DRIVER_TYPE, HMODULE, UINT, const D3D_FEATURE_LEVEL*, UINT, UINT,
    const DXGI_SWAP_CHAIN_DESC*, IDXGISwapChain**, ID3D11Device**, D3D_FEATURE_LEVEL*, ID3D11DeviceContext**);

using PFN_CreateSwapChain = HRESULT(STDMETHODCALLTYPE*)(IDXGIFactory*, IUnknown*, DXGI_SWAP_CHAIN_DESC*, IDXGISwapChain**);
using PFN_CreateSwapChainForHwnd = HRESULT(STDMETHODCALLTYPE*)(
    IDXGIFactory2*, IUnknown*, HWND, const DXGI_SWAP_CHAIN_DESC1*, const DXGI_SWAP_CHAIN_FULLSCREEN_DESC*,
    IDXGIOutput*, IDXGISwapChain1**);
using PFN_Present = HRESULT(STDMETHODCALLTYPE*)(IDXGISwapChain*, UINT, UINT);
using PFN_Present1 = HRESULT(STDMETHODCALLTYPE*)(IDXGISwapChain1*, UINT, UINT, const DXGI_PRESENT_PARAMETERS*);

static PFN_GetProcAddress g_origGetProcAddress = nullptr;
static PFN_PeekMessage g_origPeekMessageW = nullptr;
static PFN_PeekMessage g_origPeekMessageA = nullptr;

// The main thread pumps messages every frame; only installed to record frames.
static void NoteMainCore() {
    if (GetCurrentThreadId() == g_mainTid) g_mainCore = static_cast<LONG>(GetCurrentProcessorNumber());
}
static BOOL WINAPI Hook_PeekMessageW(LPMSG msg, HWND hwnd, UINT lo, UINT hi, UINT flags) {
    NoteMainCore();
    return g_origPeekMessageW(msg, hwnd, lo, hi, flags);
}
static BOOL WINAPI Hook_PeekMessageA(LPMSG msg, HWND hwnd, UINT lo, UINT hi, UINT flags) {
    NoteMainCore();
    return g_origPeekMessageA(msg, hwnd, lo, hi, flags);
}
static PFN_CreateDXGIFactory g_origCreateDXGIFactory = nullptr;
static PFN_CreateDXGIFactory1 g_origCreateDXGIFactory1 = nullptr;
static PFN_CreateDXGIFactory2 g_origCreateDXGIFactory2 = nullptr;
static PFN_D3D11CreateDeviceAndSwapChain g_origD3D11CreateDeviceAndSwapChain = nullptr;

static PFN_CreateSwapChain g_origCreateSwapChain = nullptr;
static PFN_CreateSwapChainForHwnd g_origCreateSwapChainForHwnd = nullptr;
static PFN_Present g_origPresent = nullptr;
static PFN_Present1 g_origPresent1 = nullptr;

static void RecordFramePresent(uint64_t enterQpc, uint64_t exitQpc) {
    DWORD curTid = GetCurrentThreadId();
    if (g_renderTid == 0 || (g_renderTid == g_mainTid && curTid != g_mainTid)) {
        g_renderTid = curTid;
        NotifyRenderThreadDiscovered(curTid);
        OptLog(1, "Render thread discovered: tid=%lu (mainTid=%lu)",
               static_cast<unsigned long>(g_renderTid), static_cast<unsigned long>(g_mainTid));
    }

    // Single Present producer on x86-64: aligned 64-bit stores are atomic without lock xchg.
    uint64_t prevEnter = g_prevEnterQpc;
    uint64_t prevExit = g_prevExitQpc;
    g_prevEnterQpc = enterQpc;
    g_prevExitQpc = exitQpc;
    _WriteBarrier();
    g_frameCount = g_frameCount + 1;

    if (!g_frames) return;
    ULONG64 mainCycles = 0, presentCycles = 0;
    if (g_mainThread) QueryThreadCycleTime(g_mainThread, &mainCycles);
    QueryThreadCycleTime(GetCurrentThread(), &presentCycles);
    const uint64_t mainUsed = mainCycles - g_prevMainCycles;
    const uint64_t presentUsed = presentCycles - g_prevPresentCycles;
    g_prevMainCycles = mainCycles;
    g_prevPresentCycles = presentCycles;
    if (prevEnter == 0) return;

    LONG64 idx = g_writeIdx;
    if (static_cast<size_t>(idx) >= kMaxFrames) return;

    FrameRecord& rec = g_frames[idx];
    rec.idx = static_cast<uint64_t>(idx);
    rec.qpcStart = prevEnter;
    rec.frameMs = static_cast<double>(enterQpc - prevEnter) * g_invFreqMs;
    rec.workMs = static_cast<double>(enterQpc - prevExit) * g_invFreqMs;
    rec.presentMs = static_cast<double>(exitQpc - enterQpc) * g_invFreqMs;
    rec.tid = g_renderTid;
    rec.mainCycles = mainUsed;
    rec.presentCycles = presentUsed;
    rec.mainCore = static_cast<int>(g_mainCore);
    rec.presentCore = static_cast<int>(GetCurrentProcessorNumber());
    // Single Present producer. Publish only after the CSV row is complete.
    _WriteBarrier();
    g_writeIdx = idx + 1;
}

// The swap chain can still be changing mode at the first loading sample.
static void CheckFullscreen(IDXGISwapChain* chain) {
    if (GetCpuOptConfig().logLevel < 1) return;
    const auto frame = g_frameCount;
    if (frame != 120 && (frame == 0 || (frame & 2047) != 0)) return;
    BOOL fs = FALSE;
    const HRESULT hr = chain->GetFullscreenState(&fs, nullptr);
    OptLog(1, "DXGI SwapChain FullscreenState=%d frame=%lld", SUCCEEDED(hr) && fs ? 1 : 0, frame);
}

static HRESULT STDMETHODCALLTYPE Hook_Present(IDXGISwapChain* self, UINT SyncInterval, UINT Flags) {
    CheckFullscreen(self);
    uint64_t enterQpc = 0;
    if (g_frames) {
        LARGE_INTEGER t0;
        QueryPerformanceCounter(&t0);
        enterQpc = static_cast<uint64_t>(t0.QuadPart);
    }
    HRESULT hr = g_origPresent(self, SyncInterval, Flags);
    LARGE_INTEGER t1;
    QueryPerformanceCounter(&t1);
    RecordFramePresent(enterQpc, static_cast<uint64_t>(t1.QuadPart));
    return hr;
}

static HRESULT STDMETHODCALLTYPE Hook_Present1(
    IDXGISwapChain1* self, UINT SyncInterval, UINT PresentFlags, const DXGI_PRESENT_PARAMETERS* pParams) {
    CheckFullscreen(self);
    uint64_t enterQpc = 0;
    if (g_frames) {
        LARGE_INTEGER t0;
        QueryPerformanceCounter(&t0);
        enterQpc = static_cast<uint64_t>(t0.QuadPart);
    }
    HRESULT hr = g_origPresent1(self, SyncInterval, PresentFlags, pParams);
    LARGE_INTEGER t1;
    QueryPerformanceCounter(&t1);
    RecordFramePresent(enterQpc, static_cast<uint64_t>(t1.QuadPart));
    return hr;
}

static SRWLOCK g_dxgiHookLock = SRWLOCK_INIT;
static void* g_hookedSwapChainVtables[8] = {};
static int g_hookedSwapChainVtableCount = 0;
static void* g_hookedFactoryVtables[8] = {};
static int g_hookedFactoryVtableCount = 0;

static bool TrackNewVtable(void* obj, void** list, int* count, int cap) {
    if (!obj) return false;
    void* vtbl = *reinterpret_cast<void**>(obj);
    if (!vtbl) return false;
    for (int i = 0; i < *count; ++i) {
        if (list[i] == vtbl) return false;
    }
    if (*count < cap) {
        list[(*count)++] = vtbl;
        return true;
    }
    return false;
}

static void HookSwapChainObject(IDXGISwapChain* sc) {
    if (!sc) return;
    AcquireSRWLockExclusive(&g_dxgiHookLock);
    const bool isNew = TrackNewVtable(sc, g_hookedSwapChainVtables, &g_hookedSwapChainVtableCount, 8);
    if (isNew) {
        void* origP = nullptr;
        if (HookVtableSlot(sc, 8, reinterpret_cast<void*>(&Hook_Present), &origP)) {
            if (origP && origP != reinterpret_cast<void*>(&Hook_Present) && !g_origPresent) {
                g_origPresent = reinterpret_cast<PFN_Present>(origP);
            }
            OptLog(1, "Hooked IDXGISwapChain::Present");
        }

        IDXGISwapChain1* sc1 = nullptr;
        const GUID kIID_IDXGISwapChain1 = {0x790a45f7, 0x0d42, 0x4876, {0x98, 0x3a, 0x0a, 0x55, 0xcf, 0xe6, 0xf4, 0xaa}};
        if (SUCCEEDED(sc->QueryInterface(kIID_IDXGISwapChain1, reinterpret_cast<void**>(&sc1))) && sc1) {
            void* origP1 = nullptr;
            if (HookVtableSlot(sc1, 22, reinterpret_cast<void*>(&Hook_Present1), &origP1)) {
                if (origP1 && origP1 != reinterpret_cast<void*>(&Hook_Present1) && !g_origPresent1) {
                    g_origPresent1 = reinterpret_cast<PFN_Present1>(origP1);
                }
                OptLog(1, "Hooked IDXGISwapChain1::Present1");
            }
            sc1->Release();
        }
    }
    ReleaseSRWLockExclusive(&g_dxgiHookLock);
}

static HRESULT STDMETHODCALLTYPE Hook_CreateSwapChain(
    IDXGIFactory* self, IUnknown* pDevice, DXGI_SWAP_CHAIN_DESC* pDesc, IDXGISwapChain** ppSwapChain) {
    HRESULT hr = g_origCreateSwapChain(self, pDevice, pDesc, ppSwapChain);
    if (SUCCEEDED(hr) && ppSwapChain && *ppSwapChain) {
        HookSwapChainObject(*ppSwapChain);
    }
    return hr;
}

static HRESULT STDMETHODCALLTYPE Hook_CreateSwapChainForHwnd(
    IDXGIFactory2* self, IUnknown* pDevice, HWND hWnd, const DXGI_SWAP_CHAIN_DESC1* pDesc,
    const DXGI_SWAP_CHAIN_FULLSCREEN_DESC* pFullscreenDesc, IDXGIOutput* pRestrictToOutput,
    IDXGISwapChain1** ppSwapChain) {
    HRESULT hr = g_origCreateSwapChainForHwnd(
        self, pDevice, hWnd, pDesc, pFullscreenDesc, pRestrictToOutput, ppSwapChain);
    if (SUCCEEDED(hr) && ppSwapChain && *ppSwapChain) {
        HookSwapChainObject(*ppSwapChain);
    }
    return hr;
}

static void HookFactoryObject(void* factory) {
    if (!factory) return;
    AcquireSRWLockExclusive(&g_dxgiHookLock);
    const bool isNew = TrackNewVtable(factory, g_hookedFactoryVtables, &g_hookedFactoryVtableCount, 8);
    if (isNew) {
        auto* unk = static_cast<IUnknown*>(factory);
        void* origCS = nullptr;
        if (HookVtableSlot(unk, 10, reinterpret_cast<void*>(&Hook_CreateSwapChain), &origCS)) {
            if (origCS && origCS != reinterpret_cast<void*>(&Hook_CreateSwapChain) && !g_origCreateSwapChain) {
                g_origCreateSwapChain = reinterpret_cast<PFN_CreateSwapChain>(origCS);
            }
            OptLog(1, "Hooked IDXGIFactory::CreateSwapChain");
        }

        IDXGIFactory2* f2 = nullptr;
        const GUID kIID_IDXGIFactory2 = {0x50c83a1c, 0xe072, 0x4c48, {0x87, 0xb0, 0x36, 0x30, 0xfa, 0x36, 0xa6, 0xd0}};
        if (SUCCEEDED(unk->QueryInterface(kIID_IDXGIFactory2, reinterpret_cast<void**>(&f2))) && f2) {
            void* origCSF = nullptr;
            if (HookVtableSlot(f2, 15, reinterpret_cast<void*>(&Hook_CreateSwapChainForHwnd), &origCSF)) {
                if (origCSF && origCSF != reinterpret_cast<void*>(&Hook_CreateSwapChainForHwnd) && !g_origCreateSwapChainForHwnd) {
                    g_origCreateSwapChainForHwnd = reinterpret_cast<PFN_CreateSwapChainForHwnd>(origCSF);
                }
                OptLog(1, "Hooked IDXGIFactory2::CreateSwapChainForHwnd");
            }
            f2->Release();
        }
    }
    ReleaseSRWLockExclusive(&g_dxgiHookLock);
}

static HRESULT WINAPI Hook_CreateDXGIFactory(REFIID riid, void** ppFactory) {
    HRESULT hr = g_origCreateDXGIFactory(riid, ppFactory);
    if (SUCCEEDED(hr) && ppFactory && *ppFactory) HookFactoryObject(*ppFactory);
    return hr;
}

static HRESULT WINAPI Hook_CreateDXGIFactory1(REFIID riid, void** ppFactory) {
    HRESULT hr = g_origCreateDXGIFactory1(riid, ppFactory);
    if (SUCCEEDED(hr) && ppFactory && *ppFactory) HookFactoryObject(*ppFactory);
    return hr;
}

static HRESULT WINAPI Hook_CreateDXGIFactory2(UINT Flags, REFIID riid, void** ppFactory) {
    HRESULT hr = g_origCreateDXGIFactory2(Flags, riid, ppFactory);
    if (SUCCEEDED(hr) && ppFactory && *ppFactory) HookFactoryObject(*ppFactory);
    return hr;
}

static HRESULT WINAPI Hook_D3D11CreateDeviceAndSwapChain(
    IDXGIAdapter* pAdapter, D3D_DRIVER_TYPE DriverType, HMODULE Software, UINT Flags,
    const D3D_FEATURE_LEVEL* pFeatureLevels, UINT FeatureLevels, UINT SDKVersion,
    const DXGI_SWAP_CHAIN_DESC* pSwapChainDesc, IDXGISwapChain** ppSwapChain,
    ID3D11Device** ppDevice, D3D_FEATURE_LEVEL* pFeatureLevel, ID3D11DeviceContext** ppImmediateContext) {
    HRESULT hr = g_origD3D11CreateDeviceAndSwapChain(
        pAdapter, DriverType, Software, Flags, pFeatureLevels, FeatureLevels, SDKVersion,
        pSwapChainDesc, ppSwapChain, ppDevice, pFeatureLevel, ppImmediateContext);
    if (SUCCEEDED(hr) && ppSwapChain && *ppSwapChain) {
        HookSwapChainObject(*ppSwapChain);
    }
    return hr;
}

static FARPROC WINAPI Hook_GetProcAddress(HMODULE hModule, LPCSTR lpProcName) {
    FARPROC fn = g_origGetProcAddress(hModule, lpProcName);
    if (!fn || reinterpret_cast<uintptr_t>(lpProcName) <= 0xFFFF) return fn;
    const char c0 = lpProcName[0];
    if (c0 != 'C' && c0 != 'D') return fn;

    if (c0 == 'C') {
        if (strcmp(lpProcName, "CreateDXGIFactory") == 0) {
            if (!g_origCreateDXGIFactory) g_origCreateDXGIFactory = reinterpret_cast<PFN_CreateDXGIFactory>(fn);
            return reinterpret_cast<FARPROC>(&Hook_CreateDXGIFactory);
        }
        if (strcmp(lpProcName, "CreateDXGIFactory1") == 0) {
            if (!g_origCreateDXGIFactory1) g_origCreateDXGIFactory1 = reinterpret_cast<PFN_CreateDXGIFactory1>(fn);
            return reinterpret_cast<FARPROC>(&Hook_CreateDXGIFactory1);
        }
        if (strcmp(lpProcName, "CreateDXGIFactory2") == 0) {
            if (!g_origCreateDXGIFactory2) g_origCreateDXGIFactory2 = reinterpret_cast<PFN_CreateDXGIFactory2>(fn);
            return reinterpret_cast<FARPROC>(&Hook_CreateDXGIFactory2);
        }
    } else if (strcmp(lpProcName, "D3D11CreateDeviceAndSwapChain") == 0) {
        if (!g_origD3D11CreateDeviceAndSwapChain) {
            g_origD3D11CreateDeviceAndSwapChain = reinterpret_cast<PFN_D3D11CreateDeviceAndSwapChain>(fn);
        }
        return reinterpret_cast<FARPROC>(&Hook_D3D11CreateDeviceAndSwapChain);
    }
    return fn;
}

static void FlushFramesToCsv() {
    if (!g_csvFile || !g_frames) return;
    LONG64 target = g_writeIdx;
    if (target > static_cast<LONG64>(kMaxFrames)) target = static_cast<LONG64>(kMaxFrames);
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    const double elapsedMs = static_cast<double>(static_cast<uint64_t>(now.QuadPart) - g_qpc0) * g_invFreqMs;
    const double msPerCycle = elapsedMs > 0 ? elapsedMs / static_cast<double>(__rdtsc() - g_tsc0) : 0.0;
    while (g_flushIdx < target) {
        const FrameRecord& r = g_frames[g_flushIdx];
        fprintf(g_csvFile, "%llu,%llu,%.4f,%.4f,%.4f,%lu,%.4f,%.4f,%d,%d\n",
                static_cast<unsigned long long>(r.idx),
                static_cast<unsigned long long>(r.qpcStart),
                r.frameMs, r.workMs, r.presentMs,
                static_cast<unsigned long>(r.tid),
                static_cast<double>(r.mainCycles) * msPerCycle, static_cast<double>(r.presentCycles) * msPerCycle,
                r.mainCore, r.presentCore);
        ++g_flushIdx;
    }
    fflush(g_csvFile);
}

static DWORD WINAPI FrameWriterThread(LPVOID) {
    while (WaitForSingleObject(g_stopEvent, 1000) == WAIT_TIMEOUT) {
        FlushFramesToCsv();
    }
    FlushFramesToCsv();
    return 0;
}

} // namespace

void InitFrameTracker(DWORD mainThreadId) {
    g_mainTid = mainThreadId;
    QueryPerformanceFrequency(&g_qpcFreq);
    g_invFreqMs = (g_qpcFreq.QuadPart > 0) ? (1000.0 / static_cast<double>(g_qpcFreq.QuadPart)) : 0.0;

    if (GetCpuOptConfig().recordFrames) {
        g_frames = static_cast<FrameRecord*>(
            VirtualAlloc(nullptr, kMaxFrames * sizeof(FrameRecord), MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE));
        wchar_t csvPath[MAX_PATH] = {};
        _snwprintf_s(csvPath, MAX_PATH, _TRUNCATE, L"%s\\wot_cpu_opt_frames.csv", GetWin64Dir());
        g_csvFile = _wfopen(csvPath, L"wb");
        LARGE_INTEGER t0;
        QueryPerformanceCounter(&t0);
        g_qpc0 = static_cast<uint64_t>(t0.QuadPart);
        g_tsc0 = __rdtsc();
        g_mainThread = OpenThread(THREAD_QUERY_LIMITED_INFORMATION, FALSE, mainThreadId);
        if (g_csvFile) {
            fprintf(g_csvFile, "frame_idx,qpc_start,frame_ms,work_ms,present_ms,tid,main_cpu_ms,present_cpu_ms,main_core,present_core\n");
            fflush(g_csvFile);
        }
        g_stopEvent = CreateEventW(nullptr, TRUE, FALSE, nullptr);
        g_writerThread = CreateThread(nullptr, 0, FrameWriterThread, nullptr, 0, nullptr);
    }

    HMODULE hExe = GetModuleHandleW(nullptr);
    if (g_frames) {
        void* orig = nullptr;
        if (HookModuleIAT(hExe, "USER32.dll", "PeekMessageW", reinterpret_cast<void*>(&Hook_PeekMessageW), &orig) && orig) {
            g_origPeekMessageW = reinterpret_cast<PFN_PeekMessage>(orig);
        }
        if (HookModuleIAT(hExe, "USER32.dll", "PeekMessageA", reinterpret_cast<void*>(&Hook_PeekMessageA), &orig) && orig) {
            g_origPeekMessageA = reinterpret_cast<PFN_PeekMessage>(orig);
        }
    }
    void* origGPA = nullptr;
    if (HookModuleIAT(hExe, "KERNEL32.dll", "GetProcAddress", reinterpret_cast<void*>(&Hook_GetProcAddress), &origGPA)) {
        g_origGetProcAddress = reinterpret_cast<PFN_GetProcAddress>(origGPA);
        OptLog(1, "Hooked WorldOfTanks.exe!GetProcAddress IAT");
    } else {
        OptLog(1, "WARNING: Failed to hook WorldOfTanks.exe!GetProcAddress IAT");
    }
}

void ShutdownFrameTracker() {
    if (g_stopEvent) {
        SetEvent(g_stopEvent);
    }
    if (g_writerThread) {
        WaitForSingleObject(g_writerThread, 2000);
        CloseHandle(g_writerThread);
        g_writerThread = nullptr;
    }
    if (g_stopEvent) {
        CloseHandle(g_stopEvent);
        g_stopEvent = nullptr;
    }
    FlushFramesToCsv();
    if (g_csvFile) {
        fclose(g_csvFile);
        g_csvFile = nullptr;
    }
    if (g_frames) {
        VirtualFree(g_frames, 0, MEM_RELEASE);
        g_frames = nullptr;
    }
    if (g_mainThread) {
        CloseHandle(g_mainThread);
        g_mainThread = nullptr;
    }
}

uint64_t GetCurrentFrameStartQpc() { return static_cast<uint64_t>(g_prevEnterQpc); }
uint64_t GetCurrentFrameWorkStartQpc() { return static_cast<uint64_t>(g_prevExitQpc); }
uint64_t GetQpcFreq() { return static_cast<uint64_t>(g_qpcFreq.QuadPart); }
uint64_t GetFrameCount() { return static_cast<uint64_t>(g_frameCount); }
DWORD GetRenderThreadId() { return g_renderTid; }
DWORD GetMainThreadId() { return g_mainTid; }
void SetDiscoveredRenderThreadId(DWORD tid) {
    if (tid != 0 && tid != g_mainTid) {
        g_renderTid = tid;
    }
}
