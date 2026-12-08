#include "config.h"
#include "trace.h"

#include <math.h>
#include <shellapi.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <wchar.h>

extern "C" const char* const g_fwd_names[FWD_EXPORT_COUNT] = {
    "D3D11CreateDeviceForD3D12",
    "D3DKMTCloseAdapter",
    "D3DKMTDestroyAllocation",
    "D3DKMTDestroyContext",
    "D3DKMTDestroyDevice",
    "D3DKMTDestroySynchronizationObject",
    "D3DKMTPresent",
    "D3DKMTQueryAdapterInfo",
    "D3DKMTSetDisplayPrivateDriverFormat",
    "D3DKMTSignalSynchronizationObject",
    "D3DKMTUnlock",
    "D3DKMTWaitForSynchronizationObject",
    "EnableFeatureLevelUpgrade",
    "OpenAdapter10",
    "OpenAdapter10_2",
    "CreateDirect3D11DeviceFromDXGIDevice",
    "CreateDirect3D11SurfaceFromDXGISurface",
    "D3D11CoreCreateDevice",
    "D3D11CoreCreateLayeredDevice",
    "D3D11CoreGetLayeredDeviceSize",
    "D3D11CoreRegisterLayers",
    "D3D11On12CreateDevice",
    "D3DKMTCreateAllocation",
    "D3DKMTCreateContext",
    "D3DKMTCreateDevice",
    "D3DKMTCreateSynchronizationObject",
    "D3DKMTEscape",
    "D3DKMTGetContextSchedulingPriority",
    "D3DKMTGetDeviceState",
    "D3DKMTGetDisplayModeList",
    "D3DKMTGetMultisampleMethodList",
    "D3DKMTGetRuntimeData",
    "D3DKMTGetSharedPrimaryHandle",
    "D3DKMTLock",
    "D3DKMTOpenAdapterFromHdc",
    "D3DKMTOpenResource",
    "D3DKMTQueryAllocationResidency",
    "D3DKMTQueryResourceInfo",
    "D3DKMTRender",
    "D3DKMTSetAllocationPriority",
    "D3DKMTSetContextSchedulingPriority",
    "D3DKMTSetDisplayMode",
    "D3DKMTSetGammaRamp",
    "D3DKMTSetVidPnSourceOwner",
    "D3DKMTWaitForVerticalBlankEvent",
    "D3DPerformance_BeginEvent",
    "D3DPerformance_EndEvent",
    "D3DPerformance_GetStatus",
    "D3DPerformance_SetMarker",
};

extern "C" void* g_fwd_ptrs[FWD_EXPORT_COUNT] = {};

namespace {

ProxyConfig g_config = {
    true,     // enabled
    true,     // binaryPatch
    3,        // atlasScale
    2,        // treeAtlasScale
    true,     // upgradeDepth32
    -1.0f,    // depthBiasScale
    0.20f,    // slopeBiasScale
    0.20f,    // casterBiasScale
    0.0001f,  // casterFixedBiasCancel
    300.0f,   // dynamicShadowDistance
    50.0f,    // treeShadowDistance
    1,        // maxFrameLatency
    true,     // volumetricGodrays
    true,     // asmStaticShadows
    true,     // upgradeAsmDepth32
    false,    // wrapAllCallers
    false,    // pCoresOnly
    1,        // logLevel
    false,    // trace
    8000,     // traceDraws
    0,        // frontCullVsCount
    {}        // frontCullVs
};

INIT_ONCE g_initOnce = INIT_ONCE_STATIC_INIT;
SRWLOCK g_logLock = SRWLOCK_INIT;
HANDLE g_logFile = INVALID_HANDLE_VALUE;
bool g_isWotExe = false;
bool g_isTankiExe = false;  // RU client: wrapped only for Trace=1, with every change off
bool g_isSupportedWotBuild = false;
bool g_isSafeMode = false;
bool g_isTestEnv = false;

uint32_t ClampScale(uint32_t v) {
    if (v < 1) return 1;
    if (v > 4) return 4;
    return v;
}

float ClampFloat(float v, float lo, float hi, float defVal) {
    if (!isfinite(v)) return defVal;
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}

float ReadIniFloat(const wchar_t* iniPath, const wchar_t* key, float defVal) {
    wchar_t buf[64] = {};
    DWORD len = GetPrivateProfileStringW(L"ShadowProxy", key, L"", buf, 64, iniPath);
    if (len == 0) {
        return defVal;
    }
    wchar_t* endPtr = nullptr;
    float parsed = wcstof(buf, &endPtr);
    if (endPtr == buf) {
        return defVal;
    }
    return parsed;
}

bool CheckExeName(const wchar_t* name) {
    wchar_t exePath[MAX_PATH] = {};
    DWORD len = GetModuleFileNameW(nullptr, exePath, MAX_PATH);
    if (len == 0 || len >= MAX_PATH) {
        return false;
    }
    const wchar_t* base = exePath;
    for (const wchar_t* p = exePath; *p != L'\0'; ++p) {
        if (*p == L'\\' || *p == L'/') {
            base = p + 1;
        }
    }
    return _wcsicmp(base, name) == 0;
}

bool CheckSupportedWotBuild() {
    // EU 2.4.2.1 #1011. The profile installer also verifies the full stock SHA-256.
    const auto* base = reinterpret_cast<const uint8_t*>(GetModuleHandleW(nullptr));
    if (!base) {
        return false;
    }
    const auto* dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(base);
    if (dos->e_magic != IMAGE_DOS_SIGNATURE ||
        dos->e_lfanew < static_cast<LONG>(sizeof(IMAGE_DOS_HEADER)) || dos->e_lfanew > 0x1000) {
        return false;
    }
    const auto* pe = reinterpret_cast<const IMAGE_NT_HEADERS64*>(base + dos->e_lfanew);
    return pe->Signature == IMAGE_NT_SIGNATURE &&
           pe->FileHeader.Machine == IMAGE_FILE_MACHINE_AMD64 &&
           pe->FileHeader.TimeDateStamp == 0x6b08470fu &&
           pe->OptionalHeader.Magic == IMAGE_NT_OPTIONAL_HDR64_MAGIC &&
           pe->OptionalHeader.SizeOfImage == 0x5566000u;
}

bool CheckSafeModeLaunch() {
    int count = 0;
    wchar_t** arguments = CommandLineToArgvW(GetCommandLineW(), &count);
    if (!arguments) {
        return false;
    }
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

bool CheckIsTestEnv() {
    wchar_t envBuf[16] = {};
    DWORD len = GetEnvironmentVariableW(L"EU_SHADOW_PROXY_TEST", envBuf, 16);
    return len == 1 && envBuf[0] == L'1';
}

void BuildSiblingPath(HMODULE selfModule, const wchar_t* filename, wchar_t* outPath, DWORD outCap) {
    outPath[0] = L'\0';
    DWORD len = GetModuleFileNameW(selfModule, outPath, outCap);
    if (len == 0 || len >= outCap) {
        outPath[0] = L'\0';
        return;
    }
    wchar_t* lastSlash = nullptr;
    for (wchar_t* p = outPath; *p != L'\0'; ++p) {
        if (*p == L'\\' || *p == L'/') {
            lastSlash = p;
        }
    }
    if (lastSlash != nullptr) {
        *(lastSlash + 1) = L'\0';
    } else {
        outPath[0] = L'\0';
    }
    wcsncat_s(outPath, outCap, filename, _TRUNCATE);
}

void ApplyPCoreAffinityIfEnabled();

BOOL CALLBACK InitOnceCallback(PINIT_ONCE /*initOnce*/, PVOID param, PVOID* /*context*/) {
    HMODULE selfModule = static_cast<HMODULE>(param);

    g_isWotExe = CheckExeName(L"WorldOfTanks.exe");
    g_isTankiExe = CheckExeName(L"Tanki.exe");
    g_isSupportedWotBuild = g_isWotExe && CheckSupportedWotBuild();
    g_isSafeMode = CheckSafeModeLaunch();
    g_isTestEnv = CheckIsTestEnv();

    wchar_t iniPath[MAX_PATH] = {};
    BuildSiblingPath(selfModule, L"eu_shadow_proxy.ini", iniPath, MAX_PATH);
    if (iniPath[0] != L'\0') {
        g_config.enabled = GetPrivateProfileIntW(L"ShadowProxy", L"Enabled", 1, iniPath) != 0;
        g_config.binaryPatch = GetPrivateProfileIntW(L"ShadowProxy", L"BinaryPatch", 1, iniPath) != 0;
        g_config.atlasScale = ClampScale(GetPrivateProfileIntW(L"ShadowProxy", L"AtlasScale", 3, iniPath));
        g_config.treeAtlasScale = ClampScale(GetPrivateProfileIntW(L"ShadowProxy", L"TreeAtlasScale", 2, iniPath));
        g_config.upgradeDepth32 = GetPrivateProfileIntW(L"ShadowProxy", L"UpgradeDepth32", 1, iniPath) != 0;
        g_config.depthBiasScale = ClampFloat(
            ReadIniFloat(iniPath, L"DepthBiasScale", -1.0f), -1.0f, 10.0f, -1.0f);
        g_config.slopeBiasScale = ClampFloat(
            ReadIniFloat(iniPath, L"SlopeBiasScale", 0.20f), -1.0f, 10.0f, 0.20f);
        g_config.casterBiasScale = ClampFloat(
            ReadIniFloat(iniPath, L"CasterBiasScale", 0.20f), 0.0f, 2.0f, 0.20f);
        g_config.casterFixedBiasCancel = ClampFloat(
            ReadIniFloat(iniPath, L"CasterFixedBiasCancel", 0.0001f), 0.0f, 0.01f, 0.0001f);
        g_config.dynamicShadowDistance = ClampFloat(
            ReadIniFloat(iniPath, L"DynamicShadowDistance", 300.0f), 70.0f, 600.0f, 300.0f);
        g_config.treeShadowDistance = ClampFloat(
            ReadIniFloat(iniPath, L"TreeShadowDistance", 50.0f), 12.0f, 150.0f, 50.0f);
        const int maxLat = static_cast<int>(GetPrivateProfileIntW(L"ShadowProxy", L"MaxFrameLatency", 1, iniPath));
        g_config.maxFrameLatency = (maxLat < 0) ? 0u : (maxLat > 16 ? 16u : static_cast<uint32_t>(maxLat));
        g_config.volumetricGodrays = GetPrivateProfileIntW(L"ShadowProxy", L"VolumetricGodrays", 1, iniPath) != 0;
        g_config.asmStaticShadows = GetPrivateProfileIntW(L"ShadowProxy", L"AsmStaticShadows", 1, iniPath) != 0;
        g_config.upgradeAsmDepth32 = GetPrivateProfileIntW(L"ShadowProxy", L"UpgradeAsmDepth32", 1, iniPath) != 0;
        g_config.wrapAllCallers = GetPrivateProfileIntW(L"ShadowProxy", L"WrapAllCallers", 0, iniPath) != 0;
        g_config.pCoresOnly = GetPrivateProfileIntW(L"ShadowProxy", L"PCoresOnly", 0, iniPath) != 0;
        g_config.logLevel = static_cast<int>(GetPrivateProfileIntW(L"ShadowProxy", L"LogLevel", 1, iniPath));
        g_config.trace = GetPrivateProfileIntW(L"ShadowProxy", L"Trace", 0, iniPath) != 0;
        const UINT draws = GetPrivateProfileIntW(L"ShadowProxy", L"TraceDraws", 8000, iniPath);
        g_config.traceDraws = draws < 100 ? 100u : (draws > 200000 ? 200000u : draws);
        wchar_t list[512] = {};
        GetPrivateProfileStringW(L"ShadowProxy", L"FrontCullCasterVS", L"", list, 512, iniPath);
        for (wchar_t* p = list; *p && g_config.frontCullVsCount < 16;) {
            wchar_t* end = nullptr;
            const unsigned long long h = wcstoull(p, &end, 16);
            if (end == p) {
                ++p;  // separator
                continue;
            }
            if (h != 0) {
                g_config.frontCullVs[g_config.frontCullVsCount++] = h;
            }
            p = end;
        }
    }
    if (!g_config.trace && g_isTankiExe) {
        g_isTankiExe = false;  // never touch the RU client outside a trace
    }
    if (g_config.trace && (g_isTankiExe || !g_config.enabled)) {
        // Observe-only: wrap the device but change nothing the game renders.
        g_config.enabled = true;
        g_config.binaryPatch = false;
        g_config.atlasScale = 1;
        g_config.treeAtlasScale = 1;
        g_config.upgradeDepth32 = false;
        g_config.upgradeAsmDepth32 = false;
        g_config.volumetricGodrays = false;
        g_config.asmStaticShadows = false;
        g_config.maxFrameLatency = 0;
        g_config.pCoresOnly = false;
        if (g_config.logLevel < 1) {
            g_config.logLevel = 1;
        }
    }

    if (g_config.logLevel > 0 && (g_isWotExe || g_isTankiExe || g_config.wrapAllCallers || g_isTestEnv)) {
        wchar_t logPath[MAX_PATH] = {};
        BuildSiblingPath(selfModule, L"eu_shadow_proxy.log", logPath, MAX_PATH);
        if (logPath[0] != L'\0') {
            AcquireSRWLockExclusive(&g_logLock);
            if (g_logFile == INVALID_HANDLE_VALUE) {
                DWORD desiredAccess = FILE_APPEND_DATA;
                DWORD creationDisposition = OPEN_ALWAYS;
                WIN32_FILE_ATTRIBUTE_DATA fad = {};
                if (GetFileAttributesExW(logPath, GetFileExInfoStandard, &fad) &&
                    !(fad.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)) {
                    uint64_t fileSize = (static_cast<uint64_t>(fad.nFileSizeHigh) << 32) |
                                        static_cast<uint64_t>(fad.nFileSizeLow);
                    if (fileSize >= 524288ull) {
                        desiredAccess = GENERIC_WRITE;
                        creationDisposition = CREATE_ALWAYS;
                    }
                }
                g_logFile = CreateFileW(
                    logPath,
                    desiredAccess,
                    FILE_SHARE_READ | FILE_SHARE_WRITE,
                    nullptr,
                    creationDisposition,
                    FILE_ATTRIBUTE_NORMAL,
                    nullptr);
            }
            ReleaseSRWLockExclusive(&g_logLock);
        }
    }

    ProxyLog(
        1,
        "Config: Enabled=%d, BinaryPatch=%d, AtlasScale=%u, TreeAtlasScale=%u, UpgradeDepth32=%d, DepthBiasScale=%.2f, SlopeBiasScale=%.2f, CasterBiasScale=%.2f, CasterFixedBiasCancel=%.6f, DynamicShadowDistance=%.1f, TreeShadowDistance=%.1f, MaxFrameLatency=%u, VolumetricGodrays=%d, AsmStaticShadows=%d, UpgradeAsmDepth32=%d, WrapAllCallers=%d, PCoresOnly=%d, LogLevel=%d",
        g_config.enabled ? 1 : 0,
        g_config.binaryPatch ? 1 : 0,
        g_config.atlasScale,
        g_config.treeAtlasScale,
        g_config.upgradeDepth32 ? 1 : 0,
        static_cast<double>(g_config.depthBiasScale),
        static_cast<double>(g_config.slopeBiasScale),
        static_cast<double>(g_config.casterBiasScale),
        static_cast<double>(g_config.casterFixedBiasCancel),
        static_cast<double>(g_config.dynamicShadowDistance),
        static_cast<double>(g_config.treeShadowDistance),
        g_config.maxFrameLatency,
        g_config.volumetricGodrays ? 1 : 0,
        g_config.asmStaticShadows ? 1 : 0,
        g_config.upgradeAsmDepth32 ? 1 : 0,
        g_config.wrapAllCallers ? 1 : 0,
        g_config.pCoresOnly ? 1 : 0,
        g_config.logLevel);
    for (uint32_t i = 0; i < g_config.frontCullVsCount; ++i) {
        ProxyLog(1, "FrontCullCasterVS[%u]=%016llx", i, static_cast<unsigned long long>(g_config.frontCullVs[i]));
    }
    if (g_config.trace) {
        ProxyLog(1, "Trace mode (%ls client)", g_isTankiExe ? L"RU Tanki.exe" : L"EU");
    }
    if (g_isSafeMode) {
        ProxyLog(1, "Safe Mode (-safe); forwarding D3D11 without TankPort changes");
    } else if (g_isWotExe && !g_isSupportedWotBuild) {
        ProxyLog(1, "Unsupported WorldOfTanks.exe build; forwarding D3D11 without TankPort changes");
    }
    ApplyPCoreAffinityIfEnabled();
    if (g_config.trace && !g_isSafeMode && (g_isTankiExe || g_isSupportedWotBuild || g_isTestEnv)) {
        TraceInit(selfModule);
    }

    return TRUE;
}

void ApplyPCoreAffinityIfEnabled() {
    const bool eligible = g_isWotExe ? g_isSupportedWotBuild : g_isTestEnv;
    if (!g_config.pCoresOnly || g_isSafeMode || !eligible) {
        return;
    }
    if (GetActiveProcessorGroupCount() != 1) {
        ProxyLog(1, "PCoresOnly skipped on a multi-group system; affinity unchanged");
        return;
    }
    DWORD bufBytes = 0;
    if (GetLogicalProcessorInformationEx(RelationProcessorCore, nullptr, &bufBytes) ||
        GetLastError() != ERROR_INSUFFICIENT_BUFFER || bufBytes == 0) {
        ProxyLog(1, "PCoresOnly could not size the core topology; affinity unchanged");
        return;
    }
    BYTE* buf = static_cast<BYTE*>(HeapAlloc(GetProcessHeap(), 0, bufBytes));
    if (!buf) {
        ProxyLog(1, "PCoresOnly could not allocate the core topology; affinity unchanged");
        return;
    }
    if (GetLogicalProcessorInformationEx(
            RelationProcessorCore,
            reinterpret_cast<PSYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX>(buf),
            &bufBytes)) {
        BYTE minClass = 255;
        BYTE maxClass = 0;
        DWORD offset = 0;
        while (offset + sizeof(DWORD) * 2 <= bufBytes) {
            const auto* entry = reinterpret_cast<const SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX*>(buf + offset);
            if (entry->Size == 0 || offset + entry->Size > bufBytes) {
                break;
            }
            if (entry->Relationship == RelationProcessorCore) {
                if (entry->Processor.EfficiencyClass < minClass) minClass = entry->Processor.EfficiencyClass;
                if (entry->Processor.EfficiencyClass > maxClass) maxClass = entry->Processor.EfficiencyClass;
            }
            offset += entry->Size;
        }
        if (maxClass > minClass) {
            DWORD_PTR pMask = 0;
            offset = 0;
            while (offset + sizeof(DWORD) * 2 <= bufBytes) {
                const auto* entry = reinterpret_cast<const SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX*>(buf + offset);
                if (entry->Size == 0 || offset + entry->Size > bufBytes) {
                    break;
                }
                if (entry->Relationship == RelationProcessorCore &&
                    entry->Processor.EfficiencyClass == maxClass) {
                    for (WORD g = 0; g < entry->Processor.GroupCount; ++g) {
                        if (entry->Processor.GroupMask[g].Group == 0) {
                            pMask |= static_cast<DWORD_PTR>(entry->Processor.GroupMask[g].Mask);
                        }
                    }
                }
                offset += entry->Size;
            }
            DWORD_PTR procMask = 0;
            DWORD_PTR sysMask = 0;
            if (GetProcessAffinityMask(GetCurrentProcess(), &procMask, &sysMask)) {
                const DWORD_PTR targetMask = pMask & procMask & sysMask;
                if (targetMask == 0) {
                    ProxyLog(1, "PCoresOnly found no P-cores in the existing affinity mask; affinity unchanged");
                } else if (targetMask != procMask) {
                    if (SetProcessAffinityMask(GetCurrentProcess(), targetMask)) {
                        ProxyLog(1, "Pinned process to P-cores only (mask=0x%llx, efficiencyClass=%u)",
                                 static_cast<unsigned long long>(targetMask), static_cast<unsigned>(maxClass));
                    } else {
                        ProxyLog(1, "PCoresOnly could not apply the requested mask (error=%lu)",
                                 static_cast<unsigned long>(GetLastError()));
                    }
                }
            } else {
                ProxyLog(1, "PCoresOnly could not read the process affinity (error=%lu)",
                         static_cast<unsigned long>(GetLastError()));
            }
        } else {
            ProxyLog(1, "PCoresOnly enabled, but non-hybrid CPU detected; affinity unchanged");
        }
    } else {
        ProxyLog(1, "PCoresOnly could not read the core topology (error=%lu)",
                 static_cast<unsigned long>(GetLastError()));
    }
    HeapFree(GetProcessHeap(), 0, buf);
}

}  // namespace

void InitProxyConfigAndLog(HMODULE selfModule) {
    InitOnceExecuteOnce(&g_initOnce, InitOnceCallback, selfModule, nullptr);
}

const ProxyConfig& GetProxyConfig() {
    return g_config;
}

bool IsSupportedWotBuild() {
    return g_isSupportedWotBuild;
}

static bool IsEligibleCaller(void* returnAddress) {
    if (g_isSafeMode || (g_isWotExe && !g_isSupportedWotBuild)) {
        return false;
    }
    if (g_config.wrapAllCallers || g_isTestEnv || g_isTankiExe) {
        return true;
    }
    if (!g_isWotExe) {
        return false;
    }
    HMODULE callerMod = nullptr;
    if (!GetModuleHandleExW(
            GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
            static_cast<LPCWSTR>(returnAddress),
            &callerMod)) {
        return false;
    }
    return callerMod == GetModuleHandleW(nullptr);
}

bool ShouldWrapCaller(HMODULE /*selfModule*/, void* returnAddress) {
    return g_config.enabled && IsEligibleCaller(returnAddress);
}

bool ShouldApplyLatencyOnly(void* returnAddress) {
    return !g_config.enabled && g_config.maxFrameLatency > 0 && IsEligibleCaller(returnAddress);
}

void ProxyLog(int level, const char* fmt, ...) {
    if (level > g_config.logLevel || g_logFile == INVALID_HANDLE_VALUE) {
        return;
    }

    SYSTEMTIME st = {};
    GetLocalTime(&st);

    char msgBuf[1024];
    int prefixLen = _snprintf_s(
        msgBuf,
        sizeof(msgBuf),
        _TRUNCATE,
        "[%02u:%02u:%02u.%03u][L%d][T%lu] ",
        st.wHour,
        st.wMinute,
        st.wSecond,
        st.wMilliseconds,
        level,
        GetCurrentThreadId());
    if (prefixLen < 0) {
        prefixLen = 0;
    }

    va_list args;
    va_start(args, fmt);
    int bodyLen = _vsnprintf_s(
        msgBuf + prefixLen,
        sizeof(msgBuf) - static_cast<size_t>(prefixLen),
        _TRUNCATE,
        fmt,
        args);
    va_end(args);

    int totalLen = prefixLen + (bodyLen > 0 ? bodyLen : 0);
    if (totalLen + 2 < static_cast<int>(sizeof(msgBuf))) {
        msgBuf[totalLen++] = '\r';
        msgBuf[totalLen++] = '\n';
    }

    AcquireSRWLockExclusive(&g_logLock);
    if (g_logFile != INVALID_HANDLE_VALUE) {
        DWORD written = 0;
        WriteFile(g_logFile, msgBuf, static_cast<DWORD>(totalLen), &written, nullptr);
    }
    ReleaseSRWLockExclusive(&g_logLock);
}

void ShutdownProxyLog() {
    AcquireSRWLockExclusive(&g_logLock);
    if (g_logFile != INVALID_HANDLE_VALUE) {
        CloseHandle(g_logFile);
        g_logFile = INVALID_HANDLE_VALUE;
    }
    ReleaseSRWLockExclusive(&g_logLock);
}
