#include "os_sched.h"
#include "config.h"
#include "frame_tracker.h"

#include <avrt.h>
#include <tlhelp32.h>
#include <string.h>

namespace {

static CpuTopology g_topo = {};
static DWORD g_mainTid = 0;
static volatile DWORD g_renderTid = 0;
static HANDLE g_mmcssMain = nullptr;
static HANDLE g_mmcssRender = nullptr;
static bool g_timerSet = false;
static HANDLE g_bgThread = nullptr;
static HANDLE g_bgStop = nullptr;
static uintptr_t g_wotBase = 0;
static bool g_wotVerified = false;

using PFN_NtSetTimerResolution = LONG(NTAPI*)(ULONG DesiredResolution, BOOLEAN SetResolution, PULONG CurrentResolution);
static PFN_NtSetTimerResolution g_ntSetTimer = nullptr;

// MinGW headers may omit ProcessPowerThrottling / PROCESS_POWER_THROTTLING_STATE
struct OptPowerThrottlingState {
    ULONG Version;
    ULONG ControlMask;
    ULONG StateMask;
};
static constexpr PROCESS_INFORMATION_CLASS kProcessPowerThrottling = static_cast<PROCESS_INFORMATION_CLASS>(4);
static constexpr ULONG kPowerThrottlingExecutionSpeed = 0x1;

static void DiscoverTopology() {
    memset(&g_topo, 0, sizeof(g_topo));
    ULONG bufLen = 0;
    GetSystemCpuSetInformation(nullptr, 0, &bufLen, GetCurrentProcess(), 0);
    if (bufLen == 0) return;

    auto* buf = static_cast<uint8_t*>(HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, bufLen));
    if (!buf) return;

    if (GetSystemCpuSetInformation(reinterpret_cast<PSYSTEM_CPU_SET_INFORMATION>(buf), bufLen, &bufLen, GetCurrentProcess(), 0)) {
        uint8_t maxEff = 0;
        ULONG off = 0;
        while (off < bufLen) {
            auto* info = reinterpret_cast<PSYSTEM_CPU_SET_INFORMATION>(buf + off);
            if (info->Size == 0) break;
            if (info->Type == CpuSetInformation && info->CpuSet.EfficiencyClass > maxEff) {
                maxEff = info->CpuSet.EfficiencyClass;
            }
            off += info->Size;
        }

        off = 0;
        while (off < bufLen) {
            auto* info = reinterpret_cast<PSYSTEM_CPU_SET_INFORMATION>(buf + off);
            if (info->Size == 0) break;
            if (info->Type == CpuSetInformation) {
                DWORD id = info->CpuSet.Id;
                BYTE lp = info->CpuSet.LogicalProcessorIndex;
                if (info->CpuSet.EfficiencyClass == maxEff && maxEff > 0) {
                    if (g_topo.pCoreCount < 64) g_topo.pCoreIds[g_topo.pCoreCount++] = id;
                    if (lp < 64) g_topo.pCoreMask |= (ULONG_PTR(1) << lp);
                } else if (maxEff > 0) {
                    if (g_topo.eCoreCount < 64) g_topo.eCoreIds[g_topo.eCoreCount++] = id;
                    if (lp < 64) g_topo.eCoreMask |= (ULONG_PTR(1) << lp);
                } else {
                    if (g_topo.pCoreCount < 64) g_topo.pCoreIds[g_topo.pCoreCount++] = id;
                    if (lp < 64) g_topo.pCoreMask |= (ULONG_PTR(1) << lp);
                }
            }
            off += info->Size;
        }
    }
    HeapFree(GetProcessHeap(), 0, buf);
    OptLog(1, "CPU Topology: %d P-cores (mask=0x%llx), %d E-cores (mask=0x%llx)",
           g_topo.pCoreCount, static_cast<unsigned long long>(g_topo.pCoreMask),
           g_topo.eCoreCount, static_cast<unsigned long long>(g_topo.eCoreMask));
}

static bool IsBackgroundNoiseModule(const wchar_t* modName) {
    if (!modName) return false;
    return (_wcsicmp(modName, L"libcef.dll") == 0 ||
            _wcsicmp(modName, L"chrome_elf.dll") == 0 ||
            _wcsicmp(modName, L"vivoxsdk_x64.dll") == 0 ||
            _wcsicmp(modName, L"ortp_x64.dll") == 0 ||
            _wcsicmp(modName, L"wot_voip.dll") == 0);
}

using PFN_NtQueryInformationThread = LONG(NTAPI*)(HANDLE, ULONG, PVOID, ULONG, PULONG);
static PFN_NtQueryInformationThread g_ntQueryThread = nullptr;
using PFN_GetThreadDescription = HRESULT(WINAPI*)(HANDLE, PWSTR*);
static PFN_GetThreadDescription g_getThreadDesc = nullptr;

static void ClassifyAndPinExistingThreads() {
    if (!g_ntQueryThread) {
        HMODULE ntdll = GetModuleHandleW(L"ntdll.dll");
        if (ntdll) {
            g_ntQueryThread = reinterpret_cast<PFN_NtQueryInformationThread>(
                GetProcAddress(ntdll, "NtQueryInformationThread"));
        }
    }
    if (!g_getThreadDesc) {
        HMODULE k32 = GetModuleHandleW(L"kernel32.dll");
        if (k32) {
            g_getThreadDesc = reinterpret_cast<PFN_GetThreadDescription>(
                GetProcAddress(k32, "GetThreadDescription"));
        }
    }
    if (!g_ntQueryThread) return;

    DWORD pid = GetCurrentProcessId();
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
    if (snap == INVALID_HANDLE_VALUE) return;

    THREADENTRY32 te = {};
    te.dwSize = sizeof(te);
    int offloaded = 0;
    static bool s_loggedDescs = false;
    bool logDescsNow = !s_loggedDescs;
    if (Thread32First(snap, &te)) {
        do {
            if (te.th32OwnerProcessID != pid) continue;
            if (te.th32ThreadID == g_mainTid || te.th32ThreadID == g_renderTid) continue;

            HANDLE hT = OpenThread(THREAD_QUERY_INFORMATION | THREAD_SET_INFORMATION | THREAD_SET_LIMITED_INFORMATION, FALSE, te.th32ThreadID);
            if (!hT) continue;

            bool isRender = false;
            if (g_getThreadDesc && (g_renderTid == 0 || logDescsNow)) {
                PWSTR desc = nullptr;
                if (SUCCEEDED(g_getThreadDesc(hT, &desc)) && desc) {
                    if (logDescsNow && desc[0] != L'\0') {
                        OptLog(1, "Thread tid=%lu desc=%ls", static_cast<unsigned long>(te.th32ThreadID), desc);
                    }
                    if (_wcsicmp(desc, L"Render") == 0) {
                        isRender = true;
                    }
                    LocalFree(desc);
                }
            }

            PVOID startAddr = nullptr;
            // ThreadQuerySetWin32StartAddress = 9
            if (isRender || (g_ntQueryThread(hT, 9, &startAddr, sizeof(startAddr), nullptr) == 0 && startAddr)) {
                if (isRender || (g_wotVerified && reinterpret_cast<uintptr_t>(startAddr) == g_wotBase + 0x5934d0u)) {
                    if (InterlockedCompareExchange(reinterpret_cast<volatile LONG*>(&g_renderTid),
                                                   static_cast<LONG>(te.th32ThreadID), 0) == 0) {
                        SetThreadPriority(hT, THREAD_PRIORITY_ABOVE_NORMAL);
                        PinThreadToPCores(hT);
                        SetDiscoveredRenderThreadId(te.th32ThreadID);
                        OptLog(1, "Real Render thread (%s) tid=%lu pinned to P-cores",
                               isRender ? "desc=Render" : "fn_5934d0",
                               static_cast<unsigned long>(te.th32ThreadID));
                    }
                    CloseHandle(hT);
                    continue;
                }
                if (startAddr && g_topo.eCoreCount > 0 && g_topo.eCoreMask != 0) {
                    HMODULE hMod = nullptr;
                    if (GetModuleHandleExW(
                            GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                            static_cast<LPCWSTR>(startAddr), &hMod) && hMod) {
                        wchar_t path[MAX_PATH] = {};
                        GetModuleFileNameW(hMod, path, MAX_PATH);
                        const wchar_t* base = wcsrchr(path, L'\\');
                        base = base ? (base + 1) : path;
                        if (IsBackgroundNoiseModule(base)) {
                            PinThreadToECores(hT);
                            ++offloaded;
                        }
                    }
                }
            }
            CloseHandle(hT);
        } while (Thread32Next(snap, &te));
    }
    CloseHandle(snap);
    if (offloaded > 0) {
        OptLog(2, "Offloaded %d background/CEF/VOIP threads to E-cores", offloaded);
    }
    if (logDescsNow) s_loggedDescs = true;
}

static DWORD WINAPI BgThreadClassifier(LPVOID) {
    if (WaitForSingleObject(g_bgStop, 500) == WAIT_TIMEOUT) {
        ClassifyAndPinExistingThreads();
    }
    while (WaitForSingleObject(g_bgStop, 3000) == WAIT_TIMEOUT) {
        ClassifyAndPinExistingThreads();
    }
    return 0;
}

} // namespace

void InitOsSched(DWORD mainThreadId) {
    g_mainTid = mainThreadId;
    g_wotVerified = IsExpectedWotExe(&g_wotBase);
    const CpuOptConfig& cfg = GetCpuOptConfig();

    if (cfg.timerRes05ms) {
        HMODULE ntdll = GetModuleHandleW(L"ntdll.dll");
        if (ntdll) {
            g_ntSetTimer = reinterpret_cast<PFN_NtSetTimerResolution>(
                GetProcAddress(ntdll, "NtSetTimerResolution"));
            if (g_ntSetTimer) {
                ULONG cur = 0;
                LONG st = g_ntSetTimer(5000, TRUE, &cur);
                g_timerSet = (st == 0);
                OptLog(1, "NtSetTimerResolution(0.5ms): status=0x%lx cur=%.3f ms", st, cur / 10000.0);
            }
        }
    }

    if (cfg.disableEcoQoS) {
        OptPowerThrottlingState pts = {};
        pts.Version = 1;
        pts.ControlMask = kPowerThrottlingExecutionSpeed;
        pts.StateMask = 0;
        BOOL ok1 = SetProcessInformation(GetCurrentProcess(), kProcessPowerThrottling, &pts, sizeof(pts));
        BOOL ok2 = SetPriorityClass(GetCurrentProcess(), ABOVE_NORMAL_PRIORITY_CLASS);
        OptLog(1, "DisableEcoQoS=%d PriorityAboveNormal=%d", ok1 ? 1 : 0, ok2 ? 1 : 0);
    }

    {
        HANDLE heaps[64] = {};
        DWORD nHeaps = GetProcessHeaps(64, heaps);
        DWORD enabledLfh = 0;
        for (DWORD i = 0; i < nHeaps && i < 64; ++i) {
            ULONG lfh = 2;
            if (HeapSetInformation(heaps[i], HeapCompatibilityInformation, &lfh, sizeof(lfh))) {
                ++enabledLfh;
            }
        }
        OptLog(1, "LFH enabled on %lu/%lu process heaps",
               static_cast<unsigned long>(enabledLfh), static_cast<unsigned long>(nHeaps));
    }

    if (cfg.pinThreads) {
        DiscoverTopology();
        HANDLE hMain = OpenThread(THREAD_SET_INFORMATION | THREAD_SET_LIMITED_INFORMATION, FALSE, mainThreadId);
        if (hMain) {
            SetThreadPriority(hMain, THREAD_PRIORITY_ABOVE_NORMAL);
            PinThreadToPCores(hMain);
            CloseHandle(hMain);
        }
        DWORD taskIdx = 0;
        g_mmcssMain = AvSetMmThreadCharacteristicsW(L"Games", &taskIdx);
        OptLog(1, "Main thread assigned to all P-cores + MMCSS(Games)=%p", g_mmcssMain);

        if (g_topo.eCoreCount > 0) {
            g_bgStop = CreateEventW(nullptr, TRUE, FALSE, nullptr);
            g_bgThread = CreateThread(nullptr, 0, BgThreadClassifier, nullptr, 0, nullptr);
        }
    }
}

void NotifyRenderThreadDiscovered(DWORD renderThreadId) {
    if (!GetCpuOptConfig().pinThreads || renderThreadId == 0 || renderThreadId == g_mainTid) return;
    if (InterlockedCompareExchange(reinterpret_cast<volatile LONG*>(&g_renderTid),
                                   static_cast<LONG>(renderThreadId), 0) != 0) {
        return;
    }
    HANDLE hRender = OpenThread(THREAD_SET_INFORMATION | THREAD_SET_LIMITED_INFORMATION, FALSE, renderThreadId);
    if (hRender) {
        SetThreadPriority(hRender, THREAD_PRIORITY_ABOVE_NORMAL);
        PinThreadToPCores(hRender);
        CloseHandle(hRender);
    }
    OptLog(1, "Render thread tid=%lu assigned to all P-cores",
           static_cast<unsigned long>(renderThreadId));
}

void BoostRenderCommandThreadCurrent() {
    HANDLE hSelf = GetCurrentThread();
    DWORD tid = GetCurrentThreadId();
    SetThreadPriority(hSelf, THREAD_PRIORITY_ABOVE_NORMAL);
    PinThreadToPCores(hSelf);
    if (!g_mmcssRender) {
        DWORD taskIdx = 0;
        g_mmcssRender = AvSetMmThreadCharacteristicsW(L"Games", &taskIdx);
    }
    SetDiscoveredRenderThreadId(tid);
    OptLog(1, "Render Command Thread tid=%lu assigned to all P-cores + ABOVE_NORMAL + MMCSS(Games)=%p",
           static_cast<unsigned long>(tid), g_mmcssRender);
}

void ShutdownOsSched() {
    if (g_bgStop) SetEvent(g_bgStop);
    if (g_bgThread) {
        WaitForSingleObject(g_bgThread, 1500);
        CloseHandle(g_bgThread);
        g_bgThread = nullptr;
    }
    if (g_bgStop) {
        CloseHandle(g_bgStop);
        g_bgStop = nullptr;
    }
    if (g_mmcssMain) {
        AvRevertMmThreadCharacteristics(g_mmcssMain);
        g_mmcssMain = nullptr;
    }
    if (g_mmcssRender) {
        AvRevertMmThreadCharacteristics(g_mmcssRender);
        g_mmcssRender = nullptr;
    }
    if (g_timerSet && g_ntSetTimer) {
        ULONG cur = 0;
        g_ntSetTimer(5000, FALSE, &cur);
        g_timerSet = false;
    }
}

const CpuTopology& GetCpuTopology() { return g_topo; }

void PinThreadToPCores(HANDLE hThread) {
    if (!hThread || g_topo.pCoreCount == 0) return;
    SetThreadSelectedCpuSets(hThread, g_topo.pCoreIds, static_cast<ULONG>(g_topo.pCoreCount));
}

void PinThreadToECores(HANDLE hThread) {
    if (!hThread || g_topo.eCoreCount == 0) return;
    SetThreadSelectedCpuSets(hThread, g_topo.eCoreIds, static_cast<ULONG>(g_topo.eCoreCount));
}
