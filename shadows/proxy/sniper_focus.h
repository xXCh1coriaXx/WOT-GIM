#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stdint.h>

// Cascade layout fixes in the engine's stable cascade fit (EU captures 2026-12-15).
//
// 1. Sunward reach, every view. The engine starts each cascade's light-depth range 500 m
//    sunward of where its slice begins, so the far cascade reached only ~160 m toward the sun
//    while the near one reached ~480 m: tall or flying casters (the Redshire airship) shadowed
//    one cascade and not the next, and their shadows came and went with distance (frames
//    32334-33585). The fit's sunward pull-back (500 m past the sphere) grows by however far the
//    sphere's sunward edge lies beyond the camera, so every cascade, and its caster culling,
//    reaches as far toward the sun as the nearest one.
//
// 2. Sniper layout, zoomed views. The engine's arcade splits leave the sharp tile on a 1 m strip
//    ahead of the camera. While zoomed, the sharp tile covers a depth band across the whole
//    screen. Tank flags anchor the fit. Occupied scene depths can shift it
//    within a fixed projected radius. Both edges glide after a short hold.
//    Culling, matrices and selection boxes stay the engine's: only the slice corners change.
namespace sniper_focus {

// FNV-1a 64 of auxiliary/hierarchical_z.10/.11 #8, which builds the linear depth pyramid's mips.
constexpr uint64_t kDepthPyramidPs = 0x433ba88fb1ce5e05ull;

// Redirects both corner calls in the engine's stable cascade fit. Needs the stable bit for every
// cascade (preset mask 0xFF), otherwise a cascade never reaches the hooks.
void Install(uint8_t* exeBase);

// Hold brief occlusions, debounce changed picks and glide both edges in log depth.
struct FocusPull {
    float targetNear = 0.0f, targetFar = 0.0f;
    float smoothNear = 0.0f, smoothFar = 0.0f;
    float candNear = 0.0f, candFar = 0.0f;
    ULONGLONG candidateSince = 0;
    ULONGLONG last = 0;
    ULONGLONG tankSeen = 0;
    bool tankHeld = false;
    void Update(float pickNear, float pickFar, bool tankLock, ULONGLONG nowMs, bool snap);
};

// Right after the depth pyramid is built, reduces the whole view on the GPU into a 160 x 90 grid
// (tank_probe.hlsl: tank share and depth, scene share and depth per cell, from the pyramid and
// the G-buffer's material flags), reads the grid back two frames late without waiting, picks the
// band and runs the focus pull.
class AimProbe {
public:
    // The G-buffer pass binds 4 render targets; target 0 holds the material flags in alpha.
    void NoteRenderTargets(UINT count, ID3D11RenderTargetView* const* views);
    void AfterPyramidDraw(ID3D11Device* device, ID3D11DeviceContext* ctx);
    void ReleaseBorrowedTargets();
    void Release();

    static constexpr UINT kGridW = 160;
    static constexpr UINT kGridH = 90;

private:
    bool EnsurePipeline(ID3D11Device* device);
    void Reduce(ID3D11DeviceContext* ctx, ID3D11ShaderResourceView* depth, UINT usedW, UINT usedH);

    static constexpr UINT kRing = 3;
    bool m_failed = false;
    ID3D11VertexShader* m_vs = nullptr;
    ID3D11PixelShader* m_ps = nullptr;
    ID3D11Buffer* m_cb = nullptr;
    ID3D11DepthStencilState* m_noDepth = nullptr;
    ID3D11Texture2D* m_grid = nullptr;
    ID3D11RenderTargetView* m_gridRtv = nullptr;
    ID3D11Texture2D* m_staging[kRing] = {};
    UINT m_next = 0;
    UINT m_filled = 0;
    FocusPull m_pull;
    ID3D11Texture2D* m_depthTex = nullptr;  // identity of the pyramid the SRV below views
    ID3D11ShaderResourceView* m_depthSrv = nullptr;
    ID3D11RenderTargetView* m_lastGBufferView = nullptr;  // identity only, not held
    ID3D11Texture2D* m_gbuffer = nullptr;
    ID3D11ShaderResourceView* m_flagSrv = nullptr;
};

// ---- Pure math, exposed for the test harness ----

struct SliceInfo {
    float nearDist;  // view depth of the slice's near plane
    float farDist;
    float tanHalf;   // horizontal half-angle tangent
};
// corners: 8 x float3 in light view space (z away from the sun), index bit 0 = x sign,
// bit 1 = y sign, bit 2 = near/far plane.
bool DescribeSlice(const float corners[24], SliceInfo* out);
// Slides each corner along its own view ray so the slice spans [nearDepth, farDepth].
bool Reslice(float corners[24], float nearDepth, float farDepth);
// Metres to add to the fit's sunward pull-back (which starts at the sphere centre, the corners'
// centroid): how far that centre lies beyond the camera along the light, in 25 m steps.
float SunwardExtension(const float corners[24]);

// Depth range [*from, *to] for cascade `index` (0 = sharp tile) of a zoomed view; band
// [bandNear, bandFar] from the focus pull, 0 = none.
bool SniperSlice(int index, float tanHalf, float nearDist, float engineFar, float shadowDistance,
                 float bandNear, float bandFar, float* from, float* to);

// One grid cell of tank_probe.hlsl.
struct Cell {
    float tankShare;
    float tankDepth;
    float sceneShare;
    float sceneDepth;
};
// Keep the tank fit and include nearby occupied scene layers with bounded growth.
// Without tank support, use a centre-weighted scene histogram with a peripheral floor.
bool PickBand(const Cell* cells, int width, int height, float tanHalf, float* bandNear, float* bandFar,
              bool* tankLock);

}  // namespace sniper_focus
