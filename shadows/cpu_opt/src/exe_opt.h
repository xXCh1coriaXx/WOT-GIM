#pragma once
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>

void InitExeOptimizer(DWORD mainThreadId);
void ShutdownExeOptimizer();
void InitUiPacer(DWORD mainThreadId);
void ShutdownUiPacer();
void SetBattleUiActive(bool active);
