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
    // Front-culled like the list above, but only while zoomed, faded in with the zoom
    // (sniper_focus::ZoomFade). Default: the rigid wreck casters (PBS_tank_crash*, #515).
    uint32_t zoomCullVsCount;
    uint64_t zoomCullVs[16];
    // Test builds only (WARP harness): a fixed zoom fade, below 0 = live zoom state.
    float testZoomFade;
    // Sniper focus band and sunward cascade reach (sniper_focus.cpp).
    bool sniperShadowFocus;
    // Scenery shadow detail that falls off more slowly with distance (scenery_detail.cpp).
    bool sceneryDistanceDetail;
    // Full-resolution own-tank screen-space shadows (own_tank_sss.cpp).
    bool ownTankSSS;
    // Our TSSAA in place of the game's taa#9/#1/#10 (fast_taa.cpp); 0 = the game's own passes.
    bool fastTaa;
    // Fast TAA sharpening, 0 (none) to 10 (full RCAS strength).
    uint32_t taaSharpness;
    // Fast TAA with 16 sub-pixel camera positions instead of the game's 4 (changes its table in memory).
    bool taaJitter16;
    // SSR v3.5: unified water + ice/glossy reflections with fused compute filters and receiver recovery (ssr_v34.cpp).
    bool ssrV34;
    // Parts of SSR v3.5: ice and glossy surfaces, recovered water reflections. Without a part the game's own passes run.
    bool ssrSurfaces;
    bool ssrWaterRec;
    // Our water surface shader in place of the game's (water_surface.cpp). Needs ssrV34.
    bool waterSurface;
    // The same shader with the new wake and foam around tanks. Needs waterSurface.
    bool waterWakes;
    // Same picture for less GPU work (empty_pass.cpp, fast_surfaces.cpp).
    bool losslessGpuOpt;
    // 3D mud, snow and sand on tracks and road wheels (track_mud.cpp).
    bool trackMud;
    // Motion blur on tracks and road wheels only (track_blur.cpp).
    bool trackBlur;
    unsigned int trackBlurStrength;  // tenths of 1/80 s that the shutter is open
    // Experimental: same picture with fewer waits in the graphics driver (bone_uploads.h).
    bool spreadBoneUploads;
};

constexpr unsigned int FWD_EXPORT_COUNT = 49;

extern "C" const char* const g_fwd_names[FWD_EXPORT_COUNT];
extern "C" void* g_fwd_ptrs[FWD_EXPORT_COUNT];

void InitProxyConfigAndLog(HMODULE selfModule);
const ProxyConfig& GetProxyConfig();
// Path of a file next to this DLL.
bool GetSiblingPath(const wchar_t* filename, wchar_t* path, DWORD capacity);
bool IsSupportedWotBuild();
bool IsGameCaller(void* returnAddress);  // the game itself, on a supported build
bool ShouldWrapCaller(HMODULE selfModule, void* returnAddress);
void ProxyLog(int level, const char* fmt, ...);
void ShutdownProxyLog();
