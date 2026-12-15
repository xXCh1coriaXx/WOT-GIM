#pragma once
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <stdint.h>

void InitFrameTracker(DWORD mainThreadId);
void ShutdownFrameTracker();

uint64_t GetCurrentFrameStartQpc();
uint64_t GetCurrentFrameWorkStartQpc();
uint64_t GetQpcFreq();
uint64_t GetFrameCount();
DWORD GetRenderThreadId();
DWORD GetMainThreadId();
void SetDiscoveredRenderThreadId(DWORD tid);
