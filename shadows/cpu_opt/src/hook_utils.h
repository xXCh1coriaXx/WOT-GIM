#pragma once
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <stdint.h>
#include <stddef.h>

bool HookModuleIAT(HMODULE mod, const char* targetDll, const char* funcName, void* hookFunc, void** outOrig);
bool HookVtableSlot(void* obj, size_t slotIdx, void* hookFunc, void** outOrig);
bool PatchMemoryBytes(void* addr, const void* expected, const void* replacement, size_t len);
bool InstallDetour64(void* target, void* detour, size_t stolenLen, void** outTrampoline);
