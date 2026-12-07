#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <stdint.h>

struct ProxyConfig {
    bool enabled;
    bool binaryPatch;
    uint32_t atlasScale;
    uint32_t treeAtlasScale;
    bool upgradeDepth32;
    float depthBiasScale;
    float slopeBiasScale;
    float casterBiasScale;
    float casterFixedBiasCancel;
    float dynamicShadowDistance;
    float treeShadowDistance;
    uint32_t maxFrameLatency;
    bool volumetricGodrays;
    bool asmStaticShadows;
    bool upgradeAsmDepth32;
    bool wrapAllCallers;
    bool pCoresOnly;
    int logLevel;
};

constexpr unsigned int FWD_EXPORT_COUNT = 49;

extern "C" const char* const g_fwd_names[FWD_EXPORT_COUNT];
extern "C" void* g_fwd_ptrs[FWD_EXPORT_COUNT];

void InitProxyConfigAndLog(HMODULE selfModule);
const ProxyConfig& GetProxyConfig();
bool IsSupportedWotBuild();
bool ShouldWrapCaller(HMODULE selfModule, void* returnAddress);
bool ShouldApplyLatencyOnly(void* returnAddress);
void ProxyLog(int level, const char* fmt, ...);
void ShutdownProxyLog();
