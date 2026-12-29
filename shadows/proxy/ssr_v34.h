#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stdint.h>

// SSR v3.5 (SSR-020): unified Water + Ice/Glossy SSR with fused compute filters and
// receiver-driven water recovery. Replaces legacy SSR v2.7, SSR v3.1, and water_planar.
// - Trace & Resolve: fast fixed-point distance march + midpoint refinement + outer-2% edgeFade64
//   + virtual-depth temporal resolve with receiver clip.w disocclusion check.
// - Fused filters: replaces 12 native ssr_filter draws and 12 native water_filter draws with
//   3 CS dispatches each when target textures carry D3D11_BIND_UNORDERED_ACCESS (injected by
//   ProxyDevice::CreateTexture2D), gracefully falling back to native filter draws otherwise.
// - Water recovery: tile/coarse/packet/receivers CS + merge PS over open water (halfDepth < 0),
//   resolution-independent via GPU-packed Cam CB with Phase 4 camera-cut invalidation.
namespace ssr_v34 {

enum class Stage {
    None,
    HalfDepth,
    Trace,
    Resolve,
    FilterDown,
    FilterCopy,
    FilterBlur,
    WaterMerge,
};

Stage IdentifyShader(const void* bytecode, SIZE_T length);

// Returns true when CreateTexture2D should attempt adding D3D11_BIND_UNORDERED_ACCESS so
// fused compute filters can write mips 1..3 directly with zero copies.
bool ShouldInjectFilterUav(const D3D11_TEXTURE2D_DESC* desc);

class Pass {
public:
    Pass() = default;
    ~Pass() { Release(); }
    Pass(const Pass&) = delete;
    Pass& operator=(const Pass&) = delete;

    // Before a draw on the immediate context. Returns true to SKIP the game's draw (used when
    // fused compute filters replace the 12 native filter draws).
    // hiddenWater: a predicate that skips the water's work if no water is on screen, or null (water_skip.h).
    bool BeforeDraw(ID3D11Device* device, ID3D11DeviceContext* ctx, Stage stage, ID3D11Predicate* hiddenWater);
    void AfterDraw(ID3D11DeviceContext* ctx, Stage stage);
    // Called on non-SSR draws to detect water_base (full-res lit scene capture before water).
    bool NeedsLitCapture() const { return m_resolveDone && !m_litSceneSrv && !m_failed; }
    // False when `rtv` can't be the water's target, whatever is bound with it.
    bool ObserveLitTarget(ID3D11DeviceContext* ctx, ID3D11RenderTargetView* rtv);
    ID3D11Resource* SsrTarget() const { return m_ssrResource; }
    ID3D11Resource* WaterTarget() const { return m_waterResource; }
    void ReleaseBorrowedTargets();
    void Release();

private:
    struct Tex2D {
        ID3D11Texture2D* texture = nullptr;
        ID3D11ShaderResourceView* srv = nullptr;
        ID3D11ShaderResourceView* srv0 = nullptr;
        ID3D11UnorderedAccessView* uav0 = nullptr;
        ID3D11UnorderedAccessView* uav2 = nullptr;
        ID3D11RenderTargetView* rtv0 = nullptr;
    };
    struct MipViews {
        ID3D11Resource* resource = nullptr;
        UINT width = 0;
        UINT height = 0;
        UINT mips = 0;
        DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN;
        ID3D11ShaderResourceView* srv[4] = {};
        ID3D11UnorderedAccessView* uav[4] = {};
    };
    struct Timer {
        ID3D11Query* disjoint = nullptr;
        ID3D11Query* start = nullptr;
        ID3D11Query* end = nullptr;
        int state = 0;
    };
    static constexpr int kTimers = 4;

    bool EnsurePipeline(ID3D11Device* device);
    bool EnsureResources(ID3D11Device* device, ID3D11DeviceContext* ctx, UINT fullW, UINT fullH, UINT halfW, UINT halfH);
    bool EnsureMipViews(ID3D11Device* device, ID3D11Resource* resource, MipViews& cache, DXGI_FORMAT expectedFmt);
    void ReleaseMipViews(MipViews& cache);
    void ReleaseTex(Tex2D& t);
    void ClearFrameRefs();
    void Disable(const char* reason);

    bool PackCamera(ID3D11DeviceContext* ctx, ID3D11Buffer* perFrame, ID3D11Buffer* perView);
    void DispatchFusedFilter(ID3D11DeviceContext* ctx, MipViews& views, bool isSsr);
    // One step early, beside the reflections of solid surfaces. Not if the water may turn out to be hidden.
    bool WaterStepsEarly() const { return m_hadWaterLastFrame && !m_waterCanHide; }
    void DispatchTileFine(ID3D11DeviceContext* ctx);
    void DispatchTileCoarse(ID3D11DeviceContext* ctx);
    void DispatchPacket(ID3D11DeviceContext* ctx);
    void DispatchReceivers(ID3D11DeviceContext* ctx);

    void TimerBegin(ID3D11Device* device, ID3D11DeviceContext* ctx);
    void TimerEnd(ID3D11DeviceContext* ctx);
    void TimerCollect(ID3D11DeviceContext* ctx);

    bool m_failed = false;
    bool m_sizeWarned = false;

    ID3D11PixelShader* m_psTrace = nullptr;
    ID3D11PixelShader* m_psResolve = nullptr;
    ID3D11PixelShader* m_psMerge = nullptr;
    ID3D11ComputeShader* m_csFilterSsr = nullptr;
    ID3D11ComputeShader* m_csFilterWater = nullptr;
    ID3D11ComputeShader* m_csPackCam = nullptr;
    ID3D11ComputeShader* m_csTile = nullptr;
    ID3D11ComputeShader* m_csCoarse = nullptr;
    ID3D11ComputeShader* m_csPacket = nullptr;
    ID3D11ComputeShader* m_csReceivers = nullptr;
    ID3D11SamplerState* m_linearClamp = nullptr;

    ID3D11Buffer* m_dimsCb = nullptr;
    ID3D11Buffer* m_camCb = nullptr;
    ID3D11Buffer* m_camUavBuf = nullptr;
    ID3D11UnorderedAccessView* m_camUav = nullptr;
    ID3D11Buffer* m_prevCamBuf = nullptr;
    ID3D11UnorderedAccessView* m_prevCamUav = nullptr;

    Tex2D m_tiles;
    Tex2D m_crossings;
    Tex2D m_kept[2];
    Tex2D m_prevDepth[2];
    int m_turn = 0;
    int m_depthTurn = 0;
    bool m_depthWritten = false;
    bool m_historyValid = false;
    bool m_resetCam = true;
    int m_historyLogged = -1;
    bool m_receiversLogged = false;

    UINT m_fullW = 0;
    UINT m_fullH = 0;
    UINT m_halfW = 0;
    UINT m_halfH = 0;
    UINT m_tileW = 0;
    UINT m_tileH = 0;
    UINT m_coarseW = 0;
    UINT m_coarseH = 0;

    // Per-frame captured SRVs/resources from game passes (released on next Trace or Release()).
    ID3D11ShaderResourceView* m_fullDepthSrv = nullptr;
    ID3D11ShaderResourceView* m_halfDepthSrv = nullptr;
    ID3D11ShaderResourceView* m_gb1Srv = nullptr;
    ID3D11ShaderResourceView* m_directHitsSrv = nullptr;
    ID3D11ShaderResourceView* m_prevColorSrv = nullptr;
    ID3D11ShaderResourceView* m_litSceneSrv = nullptr;
    ID3D11Resource* m_ssrResource = nullptr;
    ID3D11Resource* m_hitsResource = nullptr;
    ID3D11Resource* m_waterResource = nullptr;
    ID3D11Resource* m_waterPongResource = nullptr;
    MipViews m_ssrViews;
    MipViews m_waterViews;

    bool m_traceDone = false;
    bool m_resolveDone = false;
    bool m_camPacked = false;
    bool m_tiledFine = false;
    bool m_tiledCoarse = false;
    bool m_packetDone = false;
    bool m_ssrFilterDone = false;
    bool m_waterFilterDone = false;
    bool m_hadWaterLastFrame = false;
    bool m_sawWaterThisFrame = false;
    bool m_waterCanHide = false;  // the last water came with a predicate

    // Saved PS state around swapped draws.
    bool m_swappedTrace = false;
    bool m_swappedResolve = false;
    bool m_swappedMerge = false;
    ID3D11PixelShader* m_savedPs = nullptr;
    ID3D11ShaderResourceView* m_savedResolveSrvs[2] = {};
    ID3D11ShaderResourceView* m_savedMergeT11 = nullptr;
    ID3D11Buffer* m_savedMergeCb7 = nullptr;

    Timer m_timers[kTimers];
    int m_timerNext = 0;
    int m_timerOpen = -1;
    double m_timeSum = 0.0;
    uint32_t m_timeCount = 0;
    ULONGLONG m_nextReportMs = 0;
};

}  // namespace ssr_v34
