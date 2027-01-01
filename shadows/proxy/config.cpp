#include "config.h"
#include "generated_manifest.h"
#include "proxy_build.h"
#include "shader_override.h"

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
    1,        // treeAtlasScale
    true,     // upgradeDepth32
    -1.0f,    // depthBiasScale
    0.20f,    // slopeBiasScale
    0.20f,    // casterBiasScale
    0.0001f,  // casterFixedBiasCancel
    600.0f,   // dynamicShadowDistance
    12.0f,    // treeShadowDistance
    false,    // wrapAllCallers
    1,        // logLevel
    0,        // frontCullVsCount
    {},       // frontCullVs
    0,        // zoomCullVsCount
    {},       // zoomCullVs
    -1.0f,    // testZoomFade
    true,     // sniperShadowFocus
    false,    // sceneryDistanceDetail
    false,    // ownTankSSS
    false,    // fastTaa
    0,        // taaSharpness
    false,    // taaJitter16
    false,    // ssrV34
    false,    // ssrSurfaces
    false,    // ssrWaterRec
    false,    // waterSurface
    false,    // waterWakes
    false,    // losslessGpuOpt
    false,    // trackMud
    false,    // trackBlur
    5,        // trackBlurStrength
    false     // spreadBoneUploads
};

INIT_ONCE g_initOnce = INIT_ONCE_STATIC_INIT;
SRWLOCK g_logLock = SRWLOCK_INIT;
HANDLE g_logFile = INVALID_HANDLE_VALUE;
bool g_isWotExe = false;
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

// Comma-separated hex hashes, up to 16; zero and junk are skipped.
uint32_t ParseHashList(wchar_t* list, uint64_t (&out)[16]) {
    uint32_t count = 0;
    for (wchar_t* p = list; *p && count < 16;) {
        wchar_t* end = nullptr;
        const unsigned long long h = wcstoull(p, &end, 16);
        if (end == p) {
            ++p;  // separator
            continue;
        }
        if (h != 0) {
            out[count++] = h;
        }
        p = end;
    }
    return count;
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
           pe->FileHeader.TimeDateStamp == kClientTimestamp &&
           pe->OptionalHeader.Magic == IMAGE_NT_OPTIONAL_HDR64_MAGIC &&
           pe->OptionalHeader.SizeOfImage == kClientImageSize;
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

BOOL CALLBACK InitOnceCallback(PINIT_ONCE /*initOnce*/, PVOID param, PVOID* /*context*/) {
    HMODULE selfModule = static_cast<HMODULE>(param);

    g_isWotExe = CheckExeName(L"WorldOfTanks.exe");
    g_isSupportedWotBuild = g_isWotExe && CheckSupportedWotBuild();
    g_isSafeMode = CheckSafeModeLaunch();
    g_isTestEnv = CheckIsTestEnv();

    wchar_t iniPath[MAX_PATH] = {};
    BuildSiblingPath(selfModule, L"eu_shadow_proxy.ini", iniPath, MAX_PATH);
    if (iniPath[0] != L'\0') {
        g_config.enabled = GetPrivateProfileIntW(L"ShadowProxy", L"Enabled", 1, iniPath) != 0;
        g_config.binaryPatch = GetPrivateProfileIntW(L"ShadowProxy", L"BinaryPatch", 1, iniPath) != 0;
        g_config.atlasScale = ClampScale(GetPrivateProfileIntW(L"ShadowProxy", L"AtlasScale", 3, iniPath));
        g_config.treeAtlasScale = ClampScale(GetPrivateProfileIntW(L"ShadowProxy", L"TreeAtlasScale", 1, iniPath));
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
            ReadIniFloat(iniPath, L"DynamicShadowDistance", 600.0f), 70.0f, 600.0f, 600.0f);
        g_config.treeShadowDistance = ClampFloat(
            ReadIniFloat(iniPath, L"TreeShadowDistance", 12.0f), 12.0f, 150.0f, 12.0f);
        g_config.wrapAllCallers = GetPrivateProfileIntW(L"ShadowProxy", L"WrapAllCallers", 0, iniPath) != 0;
        g_config.logLevel = static_cast<int>(GetPrivateProfileIntW(L"ShadowProxy", L"LogLevel", 1, iniPath));
        g_config.sniperShadowFocus = GetPrivateProfileIntW(L"ShadowProxy", L"SniperShadowFocus", 1, iniPath) != 0;
        g_config.ownTankSSS = GetPrivateProfileIntW(L"ShadowProxy", L"OwnTankSSS", 0, iniPath) != 0;
        g_config.sceneryDistanceDetail = GetPrivateProfileIntW(L"ShadowProxy", L"SceneryDistanceDetail", 0, iniPath) != 0;
        g_config.fastTaa = GetPrivateProfileIntW(L"ShadowProxy", L"FastTAA", 0, iniPath) != 0;
        const UINT sharpness = GetPrivateProfileIntW(L"ShadowProxy", L"TAASharpness", 0, iniPath);
        g_config.taaSharpness = sharpness > 10 ? 10 : sharpness;
        g_config.taaJitter16 = GetPrivateProfileIntW(L"ShadowProxy", L"TAAJitter", 4, iniPath) == 16;
        g_config.ssrV34 = GetPrivateProfileIntW(L"ShadowProxy", L"SSRv34", 0, iniPath) != 0;
        g_config.ssrSurfaces = GetPrivateProfileIntW(L"ShadowProxy", L"SSRSurfaces", 1, iniPath) != 0;
        g_config.ssrWaterRec = GetPrivateProfileIntW(L"ShadowProxy", L"SSRWaterRec", 1, iniPath) != 0;
        g_config.waterSurface = GetPrivateProfileIntW(L"ShadowProxy", L"WaterSurfaceShader", 0, iniPath) != 0;
        g_config.waterWakes = GetPrivateProfileIntW(L"ShadowProxy", L"WaterWakes", 0, iniPath) != 0;
        g_config.losslessGpuOpt = GetPrivateProfileIntW(L"ShadowProxy", L"LosslessGpuOpt", 1, iniPath) != 0;
        g_config.trackMud = GetPrivateProfileIntW(L"ShadowProxy", L"TrackMud", 0, iniPath) != 0;
        g_config.trackBlur = GetPrivateProfileIntW(L"ShadowProxy", L"TrackBlur", 0, iniPath) != 0;
        const UINT strength = GetPrivateProfileIntW(L"ShadowProxy", L"TrackBlurStrength", 5, iniPath);
        g_config.trackBlurStrength = strength < 1 ? 1 : strength > 10 ? 10 : strength;
        g_config.spreadBoneUploads = GetPrivateProfileIntW(L"ShadowProxy", L"SpreadBoneUploads", 0, iniPath) != 0;
        wchar_t list[512] = {};
        GetPrivateProfileStringW(L"ShadowProxy", L"FrontCullCasterVS", L"", list, 512, iniPath);
        g_config.frontCullVsCount = ParseHashList(list, g_config.frontCullVs);
        // PBS_tank_crash_colourised #515, PBS_tank_crash #515 (wrecks, frame 44399 2026-12-17).
        GetPrivateProfileStringW(L"ShadowProxy", L"ZoomFrontCullCasterVS", L"bf57233d44d36595, fd9597e734c15dae",
                                 list, 512, iniPath);
        g_config.zoomCullVsCount = ParseHashList(list, g_config.zoomCullVs);
        if (g_isTestEnv) {
            g_config.testZoomFade = ReadIniFloat(iniPath, L"TestZoomFade", -1.0f);
        }
    }

    wchar_t shaderDir[MAX_PATH] = {};
    const bool allowOverrides = g_isSupportedWotBuild || g_isTestEnv || (!g_isWotExe && g_config.wrapAllCallers);
    if (iniPath[0] && g_config.enabled && !g_isSafeMode && allowOverrides) {
        DWORD length = GetPrivateProfileStringW(L"ShadowProxy", L"ShaderDir", L"", shaderDir, MAX_PATH, iniPath);
        if (length == MAX_PATH - 1) shaderDir[0] = L'\0';
    }
    // Track mud always leaves its status, so a missing link shows without diagnostic logs.
    const bool logStatus = g_config.trackMud && g_config.enabled;
    if ((g_config.logLevel > 0 || shaderDir[0] || logStatus) && (g_isWotExe || g_config.wrapAllCallers || g_isTestEnv)) {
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

    ProxyLog(shaderDir[0] ? 0 : 1, "%s", PROXY_BUILD);
    if (shaderDir[0]) shader_override::Load(shaderDir);
    ProxyLog(
        1,
        "Config: Enabled=%d, BinaryPatch=%d, AtlasScale=%u, TreeAtlasScale=%u, SceneryDistanceDetail=%d, UpgradeDepth32=%d, DepthBiasScale=%.2f, SlopeBiasScale=%.2f, CasterBiasScale=%.2f, CasterFixedBiasCancel=%.6f, DynamicShadowDistance=%.1f, TreeShadowDistance=%.1f, OwnTankSSS=%d, FastTAA=%d, TAASharpness=%u, TAAJitter=%d, SSRv34=%d, SSRSurfaces=%d, SSRWaterRec=%d, WaterSurfaceShader=%d, WaterWakes=%d, SniperShadowFocus=%d, LosslessGpuOpt=%d, TrackMud=%d, TrackBlur=%d, TrackBlurStrength=%u, SpreadBoneUploads=%d, WrapAllCallers=%d, LogLevel=%d",
        g_config.enabled ? 1 : 0,
        g_config.binaryPatch ? 1 : 0,
        g_config.atlasScale,
        g_config.treeAtlasScale,
        g_config.sceneryDistanceDetail ? 1 : 0,
        g_config.upgradeDepth32 ? 1 : 0,
        static_cast<double>(g_config.depthBiasScale),
        static_cast<double>(g_config.slopeBiasScale),
        static_cast<double>(g_config.casterBiasScale),
        static_cast<double>(g_config.casterFixedBiasCancel),
        static_cast<double>(g_config.dynamicShadowDistance),
        static_cast<double>(g_config.treeShadowDistance),
        g_config.ownTankSSS ? 1 : 0,
        g_config.fastTaa ? 1 : 0,
        g_config.taaSharpness,
        g_config.taaJitter16 ? 16 : 4,
        g_config.ssrV34 ? 1 : 0,
        g_config.ssrSurfaces ? 1 : 0,
        g_config.ssrWaterRec ? 1 : 0,
        g_config.waterSurface ? 1 : 0,
        g_config.waterWakes ? 1 : 0,
        g_config.sniperShadowFocus ? 1 : 0,
        g_config.losslessGpuOpt ? 1 : 0,
        g_config.trackMud ? 1 : 0,
        g_config.trackBlur ? 1 : 0,
        g_config.trackBlurStrength,
        g_config.spreadBoneUploads ? 1 : 0,
        g_config.wrapAllCallers ? 1 : 0,
        g_config.logLevel);
    for (uint32_t i = 0; i < g_config.frontCullVsCount; ++i) {
        ProxyLog(1, "FrontCullCasterVS[%u]=%016llx", i, static_cast<unsigned long long>(g_config.frontCullVs[i]));
    }
    for (uint32_t i = 0; i < g_config.zoomCullVsCount; ++i) {
        ProxyLog(1, "ZoomFrontCullCasterVS[%u]=%016llx", i, static_cast<unsigned long long>(g_config.zoomCullVs[i]));
    }
    if (logStatus) {
        const bool runs = !g_isSafeMode && (!g_isWotExe || g_isSupportedWotBuild);
        ProxyLog(0, "Track mud status: %s", runs ? "started" : "inactive");
    }
    if (g_isSafeMode) {
        ProxyLog(1, "Safe Mode (-safe); forwarding D3D11 without TankPort changes");
    } else if (g_isWotExe && !g_isSupportedWotBuild) {
        ProxyLog(1, "Unsupported WorldOfTanks.exe build; forwarding D3D11 without TankPort changes");
    }

    return TRUE;
}

}  // namespace

void InitProxyConfigAndLog(HMODULE selfModule) {
    InitOnceExecuteOnce(&g_initOnce, InitOnceCallback, selfModule, nullptr);
}

const ProxyConfig& GetProxyConfig() {
    return g_config;
}

bool GetSiblingPath(const wchar_t* filename, wchar_t* path, DWORD capacity) {
    HMODULE self = nullptr;
    GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                       reinterpret_cast<LPCWSTR>(&GetSiblingPath), &self);
    if (!self) return false;
    BuildSiblingPath(self, filename, path, capacity);
    return path[0] != L'\0';
}

bool IsSupportedWotBuild() {
    return g_isSupportedWotBuild;
}

bool IsGameCaller(void* returnAddress) {
    if (g_isWotExe && !g_isSupportedWotBuild) {
        return false;
    }
    if (g_config.wrapAllCallers || g_isTestEnv) {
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
    return g_config.enabled && !g_isSafeMode && IsGameCaller(returnAddress);
}

void ProxyLog(int level, const char* fmt, ...) {
    // Level zero is for the track mud status and explicit developer shader trials.
    if (level != 0 && (level > g_config.logLevel || g_logFile == INVALID_HANDLE_VALUE)) {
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

    if (level == 0 && g_logFile == INVALID_HANDLE_VALUE) {
        msgBuf[totalLen] = '\0';
        OutputDebugStringA(msgBuf);
        return;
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
