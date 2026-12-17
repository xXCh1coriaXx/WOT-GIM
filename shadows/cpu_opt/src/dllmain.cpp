#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>

#include "config.h"
#include "frame_tracker.h"
#include "profiler.h"
#include "os_sched.h"
#include "tbb_opt.h"
#include "alloc_opt.h"
#include "exe_opt.h"
#include "py_opt.h"

namespace {

static constexpr unsigned int kVersionExportCount = 17;
static const char* const kVersionExportNames[kVersionExportCount] = {
    "GetFileVersionInfoA",
    "GetFileVersionInfoByHandle",
    "GetFileVersionInfoExA",
    "GetFileVersionInfoExW",
    "GetFileVersionInfoSizeA",
    "GetFileVersionInfoSizeExA",
    "GetFileVersionInfoSizeExW",
    "GetFileVersionInfoSizeW",
    "GetFileVersionInfoW",
    "VerFindFileA",
    "VerFindFileW",
    "VerInstallFileA",
    "VerInstallFileW",
    "VerLanguageNameA",
    "VerLanguageNameW",
    "VerQueryValueA",
    "VerQueryValueW",
};

static HMODULE g_selfModule = nullptr;
static INIT_ONCE g_realDllOnce = INIT_ONCE_STATIC_INIT;
static HMODULE g_realVersion = nullptr;

static BOOL CALLBACK LoadRealVersionCallback(PINIT_ONCE, PVOID, PVOID*) {
    wchar_t sysDir[MAX_PATH] = {};
    UINT len = GetSystemDirectoryW(sysDir, MAX_PATH);
    if (len == 0 || len >= MAX_PATH - 16) return TRUE;
    wcscat_s(sysDir, MAX_PATH, L"\\version.dll");
    g_realVersion = LoadLibraryW(sysDir);
    return TRUE;
}

} // namespace

extern "C" void* g_fwd_ptrs[kVersionExportCount] = {};

extern "C" void* resolve_version_export(unsigned int idx) {
    if (idx >= kVersionExportCount) return nullptr;
    InitOnceExecuteOnce(&g_realDllOnce, LoadRealVersionCallback, nullptr, nullptr);
    if (!g_realVersion) return nullptr;
    void* fn = reinterpret_cast<void*>(GetProcAddress(g_realVersion, kVersionExportNames[idx]));
    InterlockedExchangePointer(&g_fwd_ptrs[idx], fn);
    return fn;
}

BOOL APIENTRY DllMain(HMODULE hModule, DWORD reason, LPVOID lpvReserved) {
    if (reason == DLL_PROCESS_ATTACH) {
        g_selfModule = hModule;
        DisableThreadLibraryCalls(hModule);
        InitCpuOptConfigAndLog(hModule);
        if (IsTargetGameExe() && GetCpuOptConfig().enabled) {
            DWORD mainTid = GetCurrentThreadId();
            const CpuOptConfig& cfg = GetCpuOptConfig();
            if (cfg.customAllocator) InitCustomAllocator();
            InitOsSched(mainTid);
            if (cfg.tbbOptimize) InitTbbOptimizer();
            if (cfg.renderSyncOpt) InitExeOptimizer(mainTid);
            if (cfg.uiPaceOpt) InitUiPacer(mainTid);
            InitPythonOptimizer();
            InitFrameTracker(mainTid);
            InitSpikeProfiler();
        }
    } else if (reason == DLL_PROCESS_DETACH) {
        // When lpvReserved != nullptr the process is terminating and OS has already
        // killed background threads (possibly while holding CRT/heap/log locks).
        // Never wait on threads, flush FILE* streams, or VirtualFree shared buffers here.
        if (lpvReserved == nullptr && IsTargetGameExe()) {
            ShutdownSpikeProfiler();
            ShutdownFrameTracker();
            ShutdownPythonOptimizer();
            ShutdownUiPacer();
            ShutdownExeOptimizer();
            ShutdownTbbOptimizer();
            ShutdownOsSched();
            ShutdownCustomAllocator();
            CloseOptLog();
        }
    }
    return TRUE;
}
