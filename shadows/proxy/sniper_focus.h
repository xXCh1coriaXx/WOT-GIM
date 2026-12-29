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
// 2. Adaptive vehicle layout. The sharp tile covers a whole-screen vehicle depth band.
//    When close vehicles and a separated target are visible together, the middle tile
//    independently covers the foreground and the sharp tile retains the target. The far
//    tile overlaps the middle tile, covering the space between the two vehicle layers.
//
// 3. Wide views of a very close vehicle (free camera on a hull or cupola). The stock near tile
//    runs to 20-30 m, 10-20 screen pixels per texel on a vehicle 0.5-5 m away. It ends just past
//    that vehicle instead, and also when the vehicle stands across or just past the stock end,
//    where backing the camera up would otherwise drop it onto the middle tile.
//
// Culling, matrices and selection boxes stay the engine's: only the slice corners change.
namespace sniper_focus {

// FNV-1a 64 of auxiliary/hierarchical_z.10/.11 #8, which builds the linear depth pyramid's mips.
constexpr uint64_t kDepthPyramidPs = 0x433ba88fb1ce5e05ull;

// Redirects both corner calls in the engine's stable cascade fit. Needs the stable bit for every
// cascade (preset mask 0xFF), otherwise a cascade never reaches the hooks.
void Install(uint8_t* exeBase);

// 0..1: how far ZoomFrontCullCasterVS casters are faded in. Rises while zoomed and falls after,
// eased over kZoomFadeMs; updated once a frame by the depth pyramid hook.
float ZoomFade();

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

// Holds a fitted range still while the wanted one moves inside it. A cascade whose range changes
// also changes its texel size, which moves every shadow edge: a slow drift then becomes a few
// small steps instead of a change in every frame.
struct SteadyRange {
    float from = 0.0f, to = 0.0f;
    void Update(float wantedFrom, float wantedTo);
};

// The near tile's end in wide views: grows at once, shrinks after a stable pick. 0 = stock.
struct WideEnd {
    float end = 0.0f;
    ULONGLONG since = 0;  // the wanted end has been much shorter since then, 0 = it is not
    void Update(float wanted, ULONGLONG nowMs);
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
    static constexpr UINT kBlockW = 16;  // pixels one instance of the sum pass covers (tank_probe.hlsl kBlock)
    static constexpr UINT kBlockH = 8;
    static constexpr UINT kComputeCell = 16;  // largest cell side in pixels that kTankProbeCs.hlsl covers

private:
    bool EnsurePipeline(ID3D11Device* device);
    void Reduce(ID3D11DeviceContext* ctx, ID3D11ShaderResourceView* depth, UINT usedW, UINT usedH);
    void ReduceCompute(ID3D11DeviceContext* ctx, ID3D11ShaderResourceView* depth);

    static constexpr UINT kRing = 3;
    bool m_failed = false;
    ID3D11VertexShader* m_vs = nullptr;
    ID3D11PixelShader* m_sumPs = nullptr;
    ID3D11PixelShader* m_ps = nullptr;
    ID3D11ComputeShader* m_cs = nullptr;  // both pixel passes in one; NVIDIA and AMD, null elsewhere
    ID3D11UnorderedAccessView* m_gridUav = nullptr;
    ID3D11Buffer* m_cb = nullptr;
    ID3D11DepthStencilState* m_noDepth = nullptr;
    ID3D11BlendState* m_addBlend = nullptr;
    ID3D11RenderTargetView* m_sumsRtv = nullptr;
    ID3D11ShaderResourceView* m_sumsSrv = nullptr;
    ID3D11Texture2D* m_grid = nullptr;
    ID3D11RenderTargetView* m_gridRtv = nullptr;
    ID3D11Texture2D* m_staging[kRing] = {};
    UINT m_next = 0;
    UINT m_filled = 0;
    FocusPull m_pull;
    FocusPull m_middlePull;
    SteadyRange m_band;
    SteadyRange m_middle;
    WideEnd m_wideEnd;
    float m_foregroundFar = 0.0f;  // last pick's foreground layer, 0 = no split
    ID3D11Texture2D* m_depthTex = nullptr;  // identity of the pyramid the SRV below views
    UINT m_depthWidth = 0;
    UINT m_depthHeight = 0;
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
bool Reslice(float corners[24], float nearDepth, float farDepth, float lateralScale = 1.0f);
// Metres to add to the fit's sunward pull-back (which starts at the sphere centre, the corners'
// centroid): how far that centre lies beyond the camera along the light, in 25 m steps.
float SunwardExtension(const float corners[24]);

// Depth range [*from, *to] for cascade `index` (0 = sharp tile) of a zoomed view; band
// [bandNear, bandFar] from the focus pull, 0 = none.
bool SniperSlice(int index, float tanHalf, float nearDist, float engineFar, float shadowDistance,
                 float bandNear, float bandFar, float* from, float* to,
                 float middleFar = 0.0f, bool vehicle = false);

// Stock depth range of cascade `index` in a view whose near tile ends at wideEnd (0 = stock).
void WideSlice(int index, float wideEnd, float shadowDistance, float* nearDist, float* farDist);

// Desired middle tile end from the primary fit, or the separate foreground layer.
float MiddleEnd(float bandNear, float bandFar, float foregroundFar, float shadowDistance, float tanHalf);

// When a split ends, keeps the middle tile over the foreground vehicle until the sharp tile's
// near edge (smoothNear) has glided to it.
float HandoverEnd(float middleEnd, float foregroundFar, float pickNear, float smoothNear);

// One grid cell of tank_probe.hlsl.
struct Cell {
    float tankShare;
    float tankDepth;
    float sceneShare;
    float sceneDepth;
};
// Keep the tank fit and include nearby occupied scene layers with bounded growth.
// Without tank support, use a centre-weighted scene histogram with a peripheral floor.
// *foregroundFar is in/out: pass the previous pick's value (0 = no split) for split hysteresis.
// *wideEnd: where the near tile should end in a wide view, 0 = no vehicle before stockNearEnd.
bool PickBand(const Cell* cells, int width, int height, float tanHalf, float* bandNear, float* bandFar,
              bool* tankLock, float* foregroundFar, float stockNearEnd = 0.0f, float* wideEnd = nullptr);

}  // namespace sniper_focus
