#include "os_sched.h"
#include "config.h"
#include "frame_tracker.h"

#include <avrt.h>

namespace {

static CpuTopology g_topo = {};
static SchedPolicy g_policy = {};  // every lever off until InitOsSched
static DWORD g_mainTid = 0;
static volatile DWORD g_renderTid = 0;
static HANDLE g_mmcssMain = nullptr;
static HANDLE g_mmcssRender = nullptr;
static bool g_timerSet = false;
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

        uint64_t cores = 0; // hybrid CPUs have a single processor group of at most 64
        off = 0;
        while (off < bufLen) {
            auto* info = reinterpret_cast<PSYSTEM_CPU_SET_INFORMATION>(buf + off);
            if (info->Size == 0) break;
            if (info->Type == CpuSetInformation) {
                DWORD id = info->CpuSet.Id;
                BYTE lp = info->CpuSet.LogicalProcessorIndex;
                if (info->CpuSet.EfficiencyClass == maxEff) {
                    if (g_topo.pCoreCount < 64) g_topo.pCoreIds[g_topo.pCoreCount++] = id;
                    if (lp < 64) g_topo.pCoreMask |= (ULONG_PTR(1) << lp);
                    if (info->CpuSet.CoreIndex < 64) cores |= 1ull << info->CpuSet.CoreIndex;
                } else {
                    ++g_topo.eCoreCount;
                    if (lp < 64) g_topo.eCoreMask |= (ULONG_PTR(1) << lp);
                }
            }
            off += info->Size;
        }
        g_topo.pPhysicalCount = __builtin_popcountll(cores);
    }
    HeapFree(GetProcessHeap(), 0, buf);
    OptLog(1, "CPU Topology: %d P-core threads on %d cores (mask=0x%llx), %d E-cores (mask=0x%llx)",
           g_topo.pCoreCount, g_topo.pPhysicalCount, static_cast<unsigned long long>(g_topo.pCoreMask),
           g_topo.eCoreCount, static_cast<unsigned long long>(g_topo.eCoreMask));
}

} // namespace

void InitOsSched(DWORD mainThreadId) {
    g_mainTid = mainThreadId;
    const CpuOptConfig& cfg = GetCpuOptConfig();

    // Always: TBB sizing and its spin patch need the layout whether or not any thread is pinned.
    DiscoverTopology();
    g_policy = ResolveSchedPolicy(cfg, g_topo);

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
        BOOL ok = SetProcessInformation(GetCurrentProcess(), kProcessPowerThrottling, &pts, sizeof(pts));
        OptLog(1, "DisableEcoQoS=%d", ok ? 1 : 0);
    }

    if (cfg.processPriority >= 0 ? cfg.processPriority == 1 : cfg.disableEcoQoS) {
        BOOL ok = SetPriorityClass(GetCurrentProcess(), ABOVE_NORMAL_PRIORITY_CLASS);
        OptLog(1, "PriorityAboveNormal=%d", ok ? 1 : 0);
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

    HANDLE hMain = OpenThread(THREAD_SET_INFORMATION | THREAD_SET_LIMITED_INFORMATION, FALSE, mainThreadId);
    if (hMain) {
        if (g_policy.priority & kSchedMain) SetThreadPriority(hMain, THREAD_PRIORITY_ABOVE_NORMAL);
        if (g_policy.pinMainRender) PinThreadToPCores(hMain);
        CloseHandle(hMain);
    }
    if (g_policy.mmcss & kSchedMain) {  // MMCSS registers the calling thread, which DllMain runs on
        DWORD taskIdx = 0;
        g_mmcssMain = AvSetMmThreadCharacteristicsW(L"Games", &taskIdx);
    }
    OptLog(1, "Scheduling: priority=%d mmcss=%d (1 main, 2 render) pinMainRender=%d pinWorkers=%d MMCSS main=%p",
           g_policy.priority, g_policy.mmcss, g_policy.pinMainRender ? 1 : 0, g_policy.pinWorkers ? 1 : 0, g_mmcssMain);
}

void NotifyRenderThreadDiscovered(DWORD renderThreadId) {
    if (renderThreadId == 0 || renderThreadId == g_mainTid ||
        (!(g_policy.priority & kSchedRender) && !g_policy.pinMainRender)) {
        return;
    }
    if (InterlockedCompareExchange(reinterpret_cast<volatile LONG*>(&g_renderTid),
                                   static_cast<LONG>(renderThreadId), 0) != 0) {
        return;
    }
    HANDLE hRender = OpenThread(THREAD_SET_INFORMATION | THREAD_SET_LIMITED_INFORMATION, FALSE, renderThreadId);
    if (hRender) {
        if (g_policy.priority & kSchedRender) SetThreadPriority(hRender, THREAD_PRIORITY_ABOVE_NORMAL);
        if (g_policy.pinMainRender) PinThreadToPCores(hRender);
        CloseHandle(hRender);
    }
    OptLog(1, "Render thread tid=%lu scheduled", static_cast<unsigned long>(renderThreadId));
}

void BoostRenderCommandThreadCurrent() {
    HANDLE hSelf = GetCurrentThread();
    DWORD tid = GetCurrentThreadId();
    if (g_policy.priority & kSchedRender) SetThreadPriority(hSelf, THREAD_PRIORITY_ABOVE_NORMAL);
    if (g_policy.pinMainRender) PinThreadToPCores(hSelf);
    if ((g_policy.mmcss & kSchedRender) && !InterlockedCompareExchangePointer(&g_mmcssRender, nullptr, nullptr)) {
        DWORD taskIdx = 0;
        HANDLE hMmcss = AvSetMmThreadCharacteristicsW(L"Games", &taskIdx);
        if (hMmcss && InterlockedCompareExchangePointer(&g_mmcssRender, hMmcss, nullptr) != nullptr) {
            AvRevertMmThreadCharacteristics(hMmcss);
        }
    }
    SetDiscoveredRenderThreadId(tid);
    OptLog(1, "Render Command Thread tid=%lu scheduled, MMCSS(Games)=%p", static_cast<unsigned long>(tid), g_mmcssRender);
}

void ShutdownOsSched() {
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
const SchedPolicy& GetSchedPolicy() { return g_policy; }

void PinThreadToPCores(HANDLE hThread) {
    if (!hThread || g_topo.pCoreCount == 0) return;
    SetThreadSelectedCpuSets(hThread, g_topo.pCoreIds, static_cast<ULONG>(g_topo.pCoreCount));
}
