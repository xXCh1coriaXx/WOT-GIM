#pragma once
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <stdint.h>

constexpr int kSchedMain = 1;
constexpr int kSchedRender = 2;

struct CpuOptConfig {
    bool enabled = true;
    int logLevel = 1;
    bool recordFrames = false;
    bool ioTrace = false;  // with recordFrames: file, unpack and allocation columns (see io_trace.h)
    bool profile = false;
    double spikeThresholdMs = 7.0;
    double profileStartMs = 0.0;  // 0: start at spikeThresholdMs
    int profileFromFrame = 4500;  // skips map loading and most of the countdown
    double profileEveryMs = 0.0;  // above 0: sample every frame at this interval instead of only long ones

    // Track A: OS Scheduling & Hybrid CPU. -1 = auto, chosen from the CPU layout (see ResolveSchedPolicy).
    // ThreadPriority and Mmcss are masks: kSchedMain, kSchedRender.
    bool timerRes05ms = false;
    bool disableEcoQoS = false;
    int processPriority = -1;  // ABOVE_NORMAL process class; auto follows disableEcoQoS
    int threadPriority = -1;   // ABOVE_NORMAL thread priority
    int mmcss = -1;            // MMCSS "Games"
    int pinMainRender = -1;    // CpuSets of the performance cores
    int pinTbbWorkers = -1;
    int pinThreads = -1;       // old INI key: sets the four above when they are absent

    // Track B: TBB
    bool tbbOptimize = false;
    int tbbThreads = 0;          // 0 = auto
    int tbbSpin = -1;            // the tbb.dll spin patches; auto = on
    int tbbWorkerPriority = -1;  // 1 = ABOVE_NORMAL; auto = NORMAL

    // Track D: Python GC & Enter AoI
    bool pythonGcOpt = false;
    bool pythonEnterOpt = false;
    bool markerIdleOpt = false;
    bool markerHealthOpt = false;
    bool pythonRefOpt = false;    // no calls of the interpreter's empty reference count hooks
    bool pythonCacheOpt = false;  // larger method cache

    // Track F: UI Frame-Budget Pacing
    bool uiPaceOpt = false;
    bool uiHiddenOpt = false;
};

void InitCpuOptConfigAndLog(HMODULE selfModule);
void ParseCpuOptIni(const wchar_t* iniPath);  // for tests: applies an INI over the current settings
const CpuOptConfig& GetCpuOptConfig();
const wchar_t* GetWin64Dir();
void OptLog(int level, const char* fmt, ...);
void CloseOptLog();
bool IsTargetGameExe();
bool IsExpectedWotExe(uintptr_t* outImageBase);
