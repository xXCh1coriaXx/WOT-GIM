#include "tbb_opt.h"
#include "config.h"
#include "hook_utils.h"
#include "os_sched.h"

#include <intrin.h>
#include <stdint.h>

namespace {

using PFN_beginthreadex = uintptr_t(__cdecl*)(void*, unsigned, unsigned(__stdcall*)(void*), void*, unsigned, unsigned*);
using PFN_TaskInit = void(__fastcall*)(void* self, int max_threads, uintptr_t reserved);
using PFN_TaskInit1 = void(__fastcall*)(void* self, int max_threads);
using PFN_GlobalCtrlCreate = void(__fastcall*)(void* self);

static PFN_beginthreadex g_origBeginThreadEx = nullptr;
static PFN_TaskInit g_origTaskInit2 = nullptr;
static PFN_TaskInit1 g_origTaskInit1 = nullptr;
static PFN_GlobalCtrlCreate g_origGlobalCtrlCreate = nullptr;

static int g_targetTbbThreads = 4;
static volatile LONG g_workerCount = 0;
static volatile LONG g_workerTids[kMaxTbbWorkers] = {};

struct TbbWorkerTrampolineArg {
    unsigned(__stdcall* realStart)(void*);
    void* realArg;
};

static unsigned __stdcall TbbWorkerEntryWrapper(void* rawArg) {
    auto* arg = static_cast<TbbWorkerTrampolineArg*>(rawArg);
    unsigned(__stdcall* realStart)(void*) = arg->realStart;
    void* realArg = arg->realArg;
    HeapFree(GetProcessHeap(), 0, arg);

    if (GetSchedPolicy().pinWorkers) PinThreadToPCores(GetCurrentThread());
    SetThreadPriority(GetCurrentThread(), GetCpuOptConfig().tbbWorkerPriority == 1 ? THREAD_PRIORITY_ABOVE_NORMAL
                                                                                  : THREAD_PRIORITY_NORMAL);
    InterlockedIncrement(&g_workerCount);
    int slot = 0;
    while (slot < kMaxTbbWorkers &&
           InterlockedCompareExchange(&g_workerTids[slot], static_cast<LONG>(GetCurrentThreadId()), 0) != 0) {
        ++slot;
    }
    const unsigned result = realStart(realArg);
    if (slot < kMaxTbbWorkers) InterlockedExchange(&g_workerTids[slot], 0);
    return result;
}

static uintptr_t __cdecl Hook_TbbBeginThreadEx(
    void* security, unsigned stack_size, unsigned(__stdcall* start_address)(void*),
    void* arglist, unsigned initflag, unsigned* thrdaddr) {
    if (!g_origBeginThreadEx) return 0;
    auto* wrap = static_cast<TbbWorkerTrampolineArg*>(
        HeapAlloc(GetProcessHeap(), 0, sizeof(TbbWorkerTrampolineArg)));
    if (!wrap) {
        return g_origBeginThreadEx(security, stack_size, start_address, arglist, initflag, thrdaddr);
    }
    wrap->realStart = start_address;
    wrap->realArg = arglist;
    const uintptr_t ret = g_origBeginThreadEx(security, stack_size, TbbWorkerEntryWrapper, wrap, initflag, thrdaddr);
    if (ret == 0 || ret == static_cast<uintptr_t>(-1)) {
        HeapFree(GetProcessHeap(), 0, wrap);
    }
    return ret;
}

// Main and TBB workers together when TbbThreads=0: two P cores stay free for render and the driver, as with the 4
// measured on 6 P cores, and more than 4 is not taken without a measurement.
static constexpr int AutoTbbThreads(const CpuTopology& topo) {
    const int free = topo.pPhysicalCount - 2;
    return topo.pPhysicalCount == 0 || free > 4 ? 4 : free < 3 ? 3 : free;
}
static_assert(AutoTbbThreads({{}, 6, 6, 12, 0x3f, 0x3ffc0}) == 4);  // 6 P + 12 E cores
static_assert(AutoTbbThreads({{}, 12, 6, 0, 0xfff, 0}) == 4);      // 6 cores with SMT
static_assert(AutoTbbThreads({{}, 8, 4, 0, 0xff, 0}) == 3);        // 4 cores with SMT
static_assert(AutoTbbThreads({{}, 32, 16, 0, 0, 0}) == 4);
static_assert(AutoTbbThreads({}) == 4);                             // nothing could be read

static int ClampTbbThreads(int requested) {
    if (g_targetTbbThreads <= 0) return requested;
    if (requested <= 0 || requested > g_targetTbbThreads) {
        return g_targetTbbThreads;
    }
    return requested;
}

static void __fastcall Hook_TaskInit2(void* self, int max_threads, uintptr_t reserved) {
    int capped = ClampTbbThreads(max_threads);
    OptLog(1, "tbb::task_scheduler_init::initialize(%d -> %d)", max_threads, capped);
    g_origTaskInit2(self, capped, reserved);
}

static void __fastcall Hook_TaskInit1(void* self, int max_threads) {
    int capped = ClampTbbThreads(max_threads);
    OptLog(1, "tbb::task_scheduler_init::initialize_1(%d -> %d)", max_threads, capped);
    g_origTaskInit1(self, capped);
}

struct TbbGlobalControl {
    size_t my_value;
    void* my_next;
    int32_t my_param; // 0 = max_allowed_parallelism
};

static void __fastcall Hook_GlobalCtrlCreate(void* self) {
    auto* ctrl = static_cast<TbbGlobalControl*>(self);
    if (ctrl && ctrl->my_param == 0 && g_targetTbbThreads > 0) {
        size_t origVal = ctrl->my_value;
        if (origVal > static_cast<size_t>(g_targetTbbThreads)) {
            ctrl->my_value = static_cast<size_t>(g_targetTbbThreads);
            OptLog(1, "tbb::global_control(max_parallelism: %zu -> %zu)", origVal, ctrl->my_value);
        }
    }
    g_origGlobalCtrlCreate(self);
}

// True if main, render and all workers leave a P core free, and E cores can run everything else.
static constexpr bool HasFreePCore(const CpuTopology& topo, int threads, ULONG_PTR allowed) {
    return topo.eCoreCount > 0 && threads + 1 < topo.pPhysicalCount && (allowed & topo.pCoreMask) == topo.pCoreMask;
}
static_assert(HasFreePCore({{}, 6, 6, 12, 0x3f, 0x3ffc0}, 4, 0x3ffff));   // 6 P + 12 E cores
static_assert(!HasFreePCore({{}, 6, 6, 12, 0x3f, 0x3ffc0}, 5, 0x3ffff));  // every P core taken
static_assert(!HasFreePCore({{}, 6, 6, 12, 0x3f, 0x3ffc0}, 4, 0x3));      // the game may use 2 of them only
static_assert(!HasFreePCore({{}, 12, 6, 0, 0xfff, 0}, 4, 0xfff));         // 6 cores with SMT, no E cores
static_assert(!HasFreePCore({}, 4, 0));                                   // nothing could be read

static void PatchTbbSpinWindow(HMODULE hTbb) {
    if (!hTbb) return;
    auto* base = reinterpret_cast<uint8_t*>(hTbb);
    auto* dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(base);
    if (dos->e_magic != IMAGE_DOS_SIGNATURE) return;
    auto* nt = reinterpret_cast<const IMAGE_NT_HEADERS64*>(base + dos->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE ||
        nt->FileHeader.TimeDateStamp != 0x678a5597u ||
        nt->OptionalHeader.SizeOfImage != 0x35000u) {
        return;
    }
    // 0x18e3a: 4c 8d 88 e8 03 00 00  (lea r9, [rax + 0x3e8]) -> 2048 TSC cycles (0x800)
    static const uint8_t kExpected[7] = {0x4c, 0x8d, 0x88, 0xe8, 0x03, 0x00, 0x00};
    static const uint8_t kPatched[7]  = {0x4c, 0x8d, 0x88, 0x00, 0x08, 0x00, 0x00};
    if (PatchMemoryBytes(base + 0x18e3a, kExpected, kPatched, sizeof(kExpected))) {
        OptLog(1, "Patched tbb.dll!0x18e3a spin window (1000 -> 2048 TSC cycles)");
    }
    // A thread without work, main included, starts calling SwitchToThread after 2 tries per other thread plus 2, and a worker
    // leaves about 100 calls later. Let them look about 0.25 ms longer (500 tries), but only with a P core
    // free. With every P core taken it costs 1-3% instead.
    // 0x18e6d: lea eax, [r14*2 + 2]
    static const uint8_t kFewTries[8] = {0x42, 0x8d, 0x04, 0x75, 0x02, 0x00, 0x00, 0x00};
    static const uint8_t kManyTries[8] = {0x42, 0x8d, 0x04, 0x75, 0xf4, 0x01, 0x00, 0x00};
    DWORD_PTR allowed = 0, system = 0;
    if (GetProcessAffinityMask(GetCurrentProcess(), &allowed, &system) &&
        HasFreePCore(GetCpuTopology(), g_targetTbbThreads, allowed) &&
        PatchMemoryBytes(base + 0x18e6d, kFewTries, kManyTries, sizeof(kFewTries))) {
        OptLog(1, "Patched tbb.dll!0x18e6d tries before yielding (+2 -> +500)");
    }
}

} // namespace

void InitTbbOptimizer(HMODULE tbbModOverride, HMODULE callerModOverride) {
    const CpuOptConfig& cfg = GetCpuOptConfig();
    const CpuTopology& topo = GetCpuTopology();
    g_targetTbbThreads = cfg.tbbThreads > 0 ? cfg.tbbThreads : AutoTbbThreads(topo);

    HMODULE hTbb = tbbModOverride ? tbbModOverride : GetModuleHandleW(L"tbb.dll");
    HMODULE hCaller = callerModOverride ? callerModOverride : GetModuleHandleW(nullptr);

    if (hTbb) {
        void* origBt = nullptr;
        if (HookModuleIAT(hTbb, "api-ms-win-crt-runtime-l1-1-0.dll", "_beginthreadex",
                          reinterpret_cast<void*>(&Hook_TbbBeginThreadEx), &origBt)) {
            if (origBt) g_origBeginThreadEx = reinterpret_cast<PFN_beginthreadex>(origBt);
            OptLog(1, "Hooked tbb.dll!_beginthreadex IAT (TBB worker scheduling)");
        }
        if (cfg.tbbSpin != 0) PatchTbbSpinWindow(hTbb);
    }

    if (hCaller) {
        void* origInit2 = nullptr;
        if (HookModuleIAT(hCaller, "tbb.dll", "?initialize@task_scheduler_init@tbb@@QEAAXH_K@Z",
                          reinterpret_cast<void*>(&Hook_TaskInit2), &origInit2)) {
            g_origTaskInit2 = reinterpret_cast<PFN_TaskInit>(origInit2);
        }
        void* origInit1 = nullptr;
        if (HookModuleIAT(hCaller, "tbb.dll", "?initialize@task_scheduler_init@tbb@@QEAAXH@Z",
                          reinterpret_cast<void*>(&Hook_TaskInit1), &origInit1)) {
            g_origTaskInit1 = reinterpret_cast<PFN_TaskInit1>(origInit1);
        }
        void* origGc = nullptr;
        if (HookModuleIAT(hCaller, "tbb.dll", "?internal_create@global_control@interface9@tbb@@AEAAXXZ",
                          reinterpret_cast<void*>(&Hook_GlobalCtrlCreate), &origGc)) {
            g_origGlobalCtrlCreate = reinterpret_cast<PFN_GlobalCtrlCreate>(origGc);
        }
    }

    OptLog(1, "TBB Optimizer initialized (targetThreads=%d)", g_targetTbbThreads);
}

DWORD GetTbbWorkerThreadId(int slot) {
    return static_cast<DWORD>(g_workerTids[slot]);
}

void ShutdownTbbOptimizer() {
}
