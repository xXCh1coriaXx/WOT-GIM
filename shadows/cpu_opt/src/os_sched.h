#pragma once
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <stdint.h>

#include "config.h"

struct CpuTopology {
    DWORD pCoreIds[64];
    int pCoreCount;     // logical processors, so 2 per P core with SMT
    int pPhysicalCount; // P cores
    int eCoreCount;
    ULONG_PTR pCoreMask;
    ULONG_PTR eCoreMask;
};

struct SchedPolicy {
    int priority;  // kSchedMain, kSchedRender
    int mmcss;     // kSchedMain, kSchedRender
    bool pinMainRender;
    bool pinWorkers;
};

// A lever set in the INI wins. PinThreads, the old key that bundled all four, comes next, with the exact behaviour it
// had: at 0 the render command thread kept its priority and MMCSS. Without either, the CPU layout decides. Without
// E cores the set of P cores is every processor, so pinning is skipped.
constexpr SchedPolicy ResolveSchedPolicy(const CpuOptConfig& cfg, const CpuTopology& topo) {
    constexpr int kBoth = kSchedMain | kSchedRender;
    const int legacy = cfg.pinThreads;
    const int threadsAuto = legacy == 0 ? kSchedRender : kBoth;
    const bool pinAuto = legacy >= 0 ? legacy == 1 : topo.eCoreCount > 0;
    return {
        cfg.threadPriority >= 0 ? cfg.threadPriority : threadsAuto,
        cfg.mmcss >= 0 ? cfg.mmcss : threadsAuto,
        cfg.pinMainRender >= 0 ? cfg.pinMainRender == 1 : pinAuto,
        cfg.pinTbbWorkers >= 0 ? cfg.pinTbbWorkers == 1 : pinAuto,
    };
}

void InitOsSched(DWORD mainThreadId);
void ShutdownOsSched();
void NotifyRenderThreadDiscovered(DWORD renderThreadId);
void BoostRenderCommandThreadCurrent();
const CpuTopology& GetCpuTopology();
const SchedPolicy& GetSchedPolicy();
void PinThreadToPCores(HANDLE hThread);
