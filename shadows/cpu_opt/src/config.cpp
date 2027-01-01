#include "config.h"
#include "generated_manifest.h"
#include <shellapi.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

namespace {

static CpuOptConfig g_cfg;
static wchar_t g_win64Dir[MAX_PATH] = {};
static wchar_t g_logPath[MAX_PATH] = {};
static CRITICAL_SECTION g_logCs;
static bool g_logCsInit = false;
static FILE* g_logFile = nullptr;
static bool g_isWotExe = false;
static LARGE_INTEGER g_qpcFreq = {};
static LARGE_INTEGER g_qpcStart = {};

static void TrimStr(char* s) {
    char* p = s;
    while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') ++p;
    if (p != s) memmove(s, p, strlen(p) + 1);
    size_t len = strlen(s);
    while (len > 0 && (s[len - 1] == ' ' || s[len - 1] == '\t' || s[len - 1] == '\r' || s[len - 1] == '\n')) {
        s[--len] = '\0';
    }
}

static bool ParseBoolVal(const char* v) {
    return (strcmp(v, "1") == 0 || _stricmp(v, "true") == 0 || _stricmp(v, "yes") == 0);
}

// "auto" or -1 gives -1.
static int ParseAutoBool(const char* v) {
    if (_stricmp(v, "auto") == 0 || strcmp(v, "-1") == 0) return -1;
    return ParseBoolVal(v) ? 1 : 0;
}

// Which threads: "main", "render", 1 for both, 0 for neither, or auto.
static int ParseThreadMask(const char* v) {
    if (_stricmp(v, "main") == 0) return kSchedMain;
    if (_stricmp(v, "render") == 0) return kSchedRender;
    const int on = ParseAutoBool(v);
    return on == 1 ? kSchedMain | kSchedRender : on;
}

static bool CheckSafeModeLaunch() {
    int count = 0;
    wchar_t** arguments = CommandLineToArgvW(GetCommandLineW(), &count);
    if (!arguments) return false;
    bool safeMode = false;
    for (int i = 1; i < count; ++i) {
        if (wcscmp(arguments[i], L"-safe") == 0) {
            safeMode = true;
            break;
        }
    }
    LocalFree(arguments);
    return safeMode;
}

static void ParseIniFileImpl(const wchar_t* iniPath) {
    FILE* f = _wfopen(iniPath, L"rb");
    if (!f) return;
    char line[512];
    while (fgets(line, sizeof(line), f)) {
        char* semi = strchr(line, ';');
        if (semi) *semi = '\0';
        char* hash = strchr(line, '#');
        if (hash) *hash = '\0';
        TrimStr(line);
        if (line[0] == '\0' || line[0] == '[') continue;
        char* eq = strchr(line, '=');
        if (!eq) continue;
        *eq = '\0';
        char* key = line;
        char* val = eq + 1;
        TrimStr(key);
        TrimStr(val);

        if (_stricmp(key, "Enabled") == 0) g_cfg.enabled = ParseBoolVal(val);
        else if (_stricmp(key, "LogLevel") == 0) g_cfg.logLevel = atoi(val);
        else if (_stricmp(key, "RecordFrames") == 0) g_cfg.recordFrames = ParseBoolVal(val);
        else if (_stricmp(key, "IoTrace") == 0) g_cfg.ioTrace = ParseBoolVal(val);
        else if (_stricmp(key, "Profile") == 0) g_cfg.profile = ParseBoolVal(val);
        else if (_stricmp(key, "SpikeThresholdMs") == 0) {
            double d = atof(val);
            if (d >= 1.0 && d <= 100.0) g_cfg.spikeThresholdMs = d;
        }
        else if (_stricmp(key, "ProfileStartMs") == 0) {
            double d = atof(val);
            if (d >= 0.0 && d <= 100.0) g_cfg.profileStartMs = d;
        }
        else if (_stricmp(key, "ProfileFromFrame") == 0) {
            int n = atoi(val);
            if (n >= 0) g_cfg.profileFromFrame = n;
        }
        else if (_stricmp(key, "ProfileEveryMs") == 0) {
            double d = atof(val);
            if (d >= 0.0 && d <= 100.0) g_cfg.profileEveryMs = d;
        }
        else if (_stricmp(key, "TimerRes05ms") == 0) g_cfg.timerRes05ms = ParseBoolVal(val);
        else if (_stricmp(key, "DisableEcoQoS") == 0) g_cfg.disableEcoQoS = ParseBoolVal(val);
        else if (_stricmp(key, "ProcessPriority") == 0) g_cfg.processPriority = ParseAutoBool(val);
        else if (_stricmp(key, "ThreadPriority") == 0) g_cfg.threadPriority = ParseThreadMask(val);
        else if (_stricmp(key, "Mmcss") == 0) g_cfg.mmcss = ParseThreadMask(val);
        else if (_stricmp(key, "PinMainRender") == 0) g_cfg.pinMainRender = ParseAutoBool(val);
        else if (_stricmp(key, "PinTbbWorkers") == 0) g_cfg.pinTbbWorkers = ParseAutoBool(val);
        else if (_stricmp(key, "PinThreads") == 0) g_cfg.pinThreads = ParseAutoBool(val);
        else if (_stricmp(key, "TbbOptimize") == 0) g_cfg.tbbOptimize = ParseBoolVal(val);
        else if (_stricmp(key, "TbbThreads") == 0) g_cfg.tbbThreads = atoi(val);
        else if (_stricmp(key, "TbbSpin") == 0) g_cfg.tbbSpin = ParseAutoBool(val);
        else if (_stricmp(key, "TbbWorkerPriority") == 0) g_cfg.tbbWorkerPriority = ParseAutoBool(val);
        else if (_stricmp(key, "PythonGcOpt") == 0) g_cfg.pythonGcOpt = ParseBoolVal(val);
        else if (_stricmp(key, "PythonEnterOpt") == 0) g_cfg.pythonEnterOpt = ParseBoolVal(val);
        else if (_stricmp(key, "MarkerIdleOpt") == 0) g_cfg.markerIdleOpt = ParseBoolVal(val);
        else if (_stricmp(key, "MarkerHealthOpt") == 0) g_cfg.markerHealthOpt = ParseBoolVal(val);
        else if (_stricmp(key, "PythonRefOpt") == 0) g_cfg.pythonRefOpt = ParseBoolVal(val);
        else if (_stricmp(key, "PythonCacheOpt") == 0) g_cfg.pythonCacheOpt = ParseBoolVal(val);
        else if (_stricmp(key, "UiPaceOpt") == 0) g_cfg.uiPaceOpt = ParseBoolVal(val);
        else if (_stricmp(key, "UiHiddenOpt") == 0) g_cfg.uiHiddenOpt = ParseBoolVal(val);
    }
    fclose(f);
}

} // namespace

void InitCpuOptConfigAndLog(HMODULE selfModule) {
    wchar_t exePath[MAX_PATH] = {};
    GetModuleFileNameW(nullptr, exePath, MAX_PATH);
    const wchar_t* exeBase = wcsrchr(exePath, L'\\');
    exeBase = exeBase ? (exeBase + 1) : exePath;
    g_isWotExe = (_wcsicmp(exeBase, L"WorldOfTanks.exe") == 0);
    if (!g_isWotExe) {
        return;
    }

    QueryPerformanceFrequency(&g_qpcFreq);
    QueryPerformanceCounter(&g_qpcStart);

    InitializeCriticalSection(&g_logCs);
    g_logCsInit = true;

    wchar_t modPath[MAX_PATH] = {};
    GetModuleFileNameW(selfModule, modPath, MAX_PATH);
    wchar_t* slash = wcsrchr(modPath, L'\\');
    if (slash) {
        *slash = L'\0';
        wcscpy_s(g_win64Dir, MAX_PATH, modPath);
    } else {
        wcscpy_s(g_win64Dir, MAX_PATH, L".");
    }

    wchar_t iniPath[MAX_PATH] = {};
    _snwprintf_s(iniPath, MAX_PATH, _TRUNCATE, L"%s\\wot_cpu_opt.ini", g_win64Dir);
    ParseIniFileImpl(iniPath);

    _snwprintf_s(g_logPath, MAX_PATH, _TRUNCATE, L"%s\\wot_cpu_opt.log", g_win64Dir);
    if (g_cfg.logLevel > 0 || g_cfg.ioTrace) {  // IoTrace lists file names there
        g_logFile = _wfopen(g_logPath, L"wb");
    }

    OptLog(1, "wot-cpu-opt initialized (Enabled=%d, RecordFrames=%d, Profile=%d, SpikeMs=%.1f)",
           g_cfg.enabled ? 1 : 0, g_cfg.recordFrames ? 1 : 0, g_cfg.profile ? 1 : 0, g_cfg.spikeThresholdMs);
    if (CheckSafeModeLaunch()) {
        g_cfg.enabled = false;
        OptLog(1, "Safe Mode (-safe); forwarding version.dll without CPU optimizer hooks");
    }
}

void ParseCpuOptIni(const wchar_t* iniPath) { ParseIniFileImpl(iniPath); }
const CpuOptConfig& GetCpuOptConfig() { return g_cfg; }
const wchar_t* GetWin64Dir() { return g_win64Dir; }
bool IsTargetGameExe() { return g_isWotExe; }

void OptLog(int level, const char* fmt, ...) {
    if (!g_logCsInit || level > g_cfg.logLevel || !g_logFile) return;
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    double sec = (g_qpcFreq.QuadPart > 0)
        ? static_cast<double>(now.QuadPart - g_qpcStart.QuadPart) / static_cast<double>(g_qpcFreq.QuadPart)
        : 0.0;

    EnterCriticalSection(&g_logCs);
    if (g_logFile) {
        fprintf(g_logFile, "[%8.3f] ", sec);
        va_list args;
        va_start(args, fmt);
        vfprintf(g_logFile, fmt, args);
        va_end(args);
        fputc('\n', g_logFile);
        fflush(g_logFile);
    }
    LeaveCriticalSection(&g_logCs);
}

void CloseOptLog() {
    if (!g_logCsInit) return;
    EnterCriticalSection(&g_logCs);
    if (g_logFile) {
        fflush(g_logFile);
        fclose(g_logFile);
        g_logFile = nullptr;
    }
    LeaveCriticalSection(&g_logCs);
}

bool IsExpectedWotExe(uintptr_t* outImageBase) {
    HMODULE hExe = GetModuleHandleW(nullptr);
    if (!hExe) return false;
    auto* base = reinterpret_cast<const uint8_t*>(hExe);
    auto* dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(base);
    if (dos->e_magic != IMAGE_DOS_SIGNATURE) return false;
    auto* nt = reinterpret_cast<const IMAGE_NT_HEADERS64*>(base + dos->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE) return false;
    if (nt->FileHeader.TimeDateStamp != kClientTimestamp ||
        nt->OptionalHeader.SizeOfImage != kClientImageSize) {
        OptLog(1, "EXE mismatch: timestamp=0x%x size=0x%x",
               nt->FileHeader.TimeDateStamp, nt->OptionalHeader.SizeOfImage);
        return false;
    }
    if (outImageBase) *outImageBase = reinterpret_cast<uintptr_t>(base);
    return true;
}
