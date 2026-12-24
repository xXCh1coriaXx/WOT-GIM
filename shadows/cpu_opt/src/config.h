#pragma once
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <stdint.h>

struct CpuOptConfig {
    bool enabled = true;
    int logLevel = 1;
    bool recordFrames = false;
    bool profile = false;
    double spikeThresholdMs = 7.0;
    double profileStartMs = 0.0;  // 0: start at spikeThresholdMs
    int profileFromFrame = 4500;  // skips map loading and most of the countdown

    // Track A: OS Scheduling & Hybrid CPU
    bool timerRes05ms = false;
    bool disableEcoQoS = false;
    bool pinThreads = false;

    // Track B: TBB
    bool tbbOptimize = false;
    int tbbThreads = 0;

    // Track C: Allocator
    bool customAllocator = false;

    // Track D: Python GC & Enter AoI
    bool pythonGcOpt = false;
    bool pythonEnterOpt = false;
    bool markerIdleOpt = false;
    bool markerHealthOpt = false;

    // Track E: Render Sync & Proxy
    bool renderSyncOpt = false;

    // Track F: UI Frame-Budget Pacing
    bool uiPaceOpt = false;

    // Automation helper
    int autoExitBattleSec = 0;
};

void InitCpuOptConfigAndLog(HMODULE selfModule);
const CpuOptConfig& GetCpuOptConfig();
const wchar_t* GetWin64Dir();
void OptLog(int level, const char* fmt, ...);
void CloseOptLog();
bool IsTargetGameExe();
bool IsExpectedWotExe(uintptr_t* outImageBase);
