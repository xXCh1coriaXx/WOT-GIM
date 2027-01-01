#pragma once
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>

void InitPythonOptimizer();
void InitPythonPatches();  // from DllMain only: nothing may have run Python yet
void ShutdownPythonOptimizer();
const char* GetPythonOptimizerScript();
