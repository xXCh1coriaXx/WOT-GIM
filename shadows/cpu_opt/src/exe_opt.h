#pragma once
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>

void InitUiPacer(DWORD mainThreadId);
void ShutdownUiPacer();
void InitHiddenUiSkip();
void InitPipelineHash();
void SetBattleUiActive(bool active);
unsigned long long GetDeferredHudUpdates();  // main thread only
