#pragma once
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>

void InitTbbOptimizer(HMODULE tbbModOverride = nullptr, HMODULE callerModOverride = nullptr);
void ShutdownTbbOptimizer();

// For the spike profiler: 0 = no worker in this slot.
constexpr int kMaxTbbWorkers = 8;
DWORD GetTbbWorkerThreadId(int slot);
