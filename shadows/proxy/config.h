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
    bool wrapAllCallers;
    int logLevel;
    // Shadow casters whose vertex shader (FNV-1a 64 of its bytecode) is listed
    // here are rasterized with front faces culled (back-face casters).
    uint32_t frontCullVsCount;
    uint64_t frontCullVs[16];
    // Sniper focus band and sunward cascade reach (sniper_focus.cpp).
    bool sniperShadowFocus;
    // Scenery shadow detail that falls off more slowly with distance (scenery_detail.cpp).
    bool sceneryDistanceDetail;
    // Full-resolution own-tank screen-space shadows (own_tank_sss.cpp).
    bool ownTankSSS;
};

constexpr unsigned int FWD_EXPORT_COUNT = 49;

extern "C" const char* const g_fwd_names[FWD_EXPORT_COUNT];
extern "C" void* g_fwd_ptrs[FWD_EXPORT_COUNT];

void InitProxyConfigAndLog(HMODULE selfModule);
const ProxyConfig& GetProxyConfig();
bool IsSupportedWotBuild();
bool IsGameCaller(void* returnAddress);  // the game itself, on a supported build
bool ShouldWrapCaller(HMODULE selfModule, void* returnAddress);
void ProxyLog(int level, const char* fmt, ...);
void ShutdownProxyLog();
