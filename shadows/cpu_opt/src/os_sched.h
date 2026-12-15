#pragma once
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <stdint.h>

struct CpuTopology {
    DWORD pCoreIds[64];
    int pCoreCount;
    DWORD eCoreIds[64];
    int eCoreCount;
    ULONG_PTR pCoreMask;
    ULONG_PTR eCoreMask;
};

void InitOsSched(DWORD mainThreadId);
void ShutdownOsSched();
void NotifyRenderThreadDiscovered(DWORD renderThreadId);
void BoostRenderCommandThreadCurrent();
const CpuTopology& GetCpuTopology();
void PinThreadToPCores(HANDLE hThread);
void PinThreadToECores(HANDLE hThread);
