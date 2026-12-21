#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stdint.h>

#include "water_planar.h"

// SSR v2.7 (DEV-007). Recognises the
// ssr.10 trace (#8) and resolve (#2) by their RDEF+ISGN+OSGN hash. With SSRv2=1, before the trace a compute pass
// (ssr_v2_ppr.hlsl) mirrors the scene across the water plane into a key texture bound as t3, and the trace/resolve
// pixel shaders are swapped for ssr_v2_trace and ssr_v2_resolve. The two v2 shaders only work as a pair (the trace flags water hits with a negative depth), so
// the resolve is swapped only after a swapped trace. SSRv2=0 runs the .fxo passes and only times them.
namespace ssr_v2 {

enum class Stage { None, Trace, Resolve, WaterMerge };

Stage IdentifyShader(const void* bytecode, SIZE_T length);

class Pass {
public:
    Pass() = default;
    ~Pass() { Release(); }
    Pass(const Pass&) = delete;
    Pass& operator=(const Pass&) = delete;

    // Before the game's draw of an SSR pass on the immediate context. Always returns false: the game's draw runs
    // with the swapped shader.
    bool BeforeDraw(ID3D11Device* device, ID3D11DeviceContext* ctx, Stage stage);
    // After the game's draw: restores the swapped state.
    void AfterDraw(ID3D11DeviceContext* ctx, Stage stage);
    void Release();

private:
    struct UintTex {
        ID3D11Texture2D* texture = nullptr;
        ID3D11ShaderResourceView* srv = nullptr;
        ID3D11UnorderedAccessView* uav = nullptr;
    };
    struct HistoryTex {
        ID3D11Texture2D* texture = nullptr;
        ID3D11ShaderResourceView* srv = nullptr;
    };
    void ClearHistory();
    bool EnsureHistory(ID3D11Device* device, UINT width, UINT height);
    bool SaveHistory(ID3D11DeviceContext* ctx, ID3D11ShaderResourceView* hits);
    struct Timer {
        ID3D11Query* disjoint = nullptr;
        ID3D11Query* start = nullptr;
        ID3D11Query* end = nullptr;
        int state = 0;
    };
    static constexpr int kTimers = 4;

    bool EnsurePipeline(ID3D11Device* device);
    bool EnsureResources(ID3D11Device* device, ID3D11DeviceContext* ctx, UINT width, UINT height);
    bool Project(ID3D11DeviceContext* ctx, ID3D11ShaderResourceView* depth);
    void Disable(const char* reason);
    void TimerBegin(ID3D11Device* device, ID3D11DeviceContext* ctx);
    void TimerEnd(ID3D11DeviceContext* ctx);
    void TimerCollect(ID3D11DeviceContext* ctx);

    bool SavePlanarCamera(ID3D11Device* device, ID3D11DeviceContext* ctx);
    bool BindWaterMerge(ID3D11Device* device, ID3D11DeviceContext* ctx);
    void ClearPlanarFrame();

    water_planar::Scene* m_planar = nullptr;
    bool m_planarInit = false;
    bool m_planarCameraValid = false;
    bool m_swappedMerge = false;
    ID3D11Buffer* m_planarFrame = nullptr;
    ID3D11Buffer* m_planarView = nullptr;
    ID3D11Resource* m_resolvedPlanar = nullptr;
    ID3D11ShaderResourceView* m_planarDepth = nullptr;
    ID3D11ShaderResourceView* m_planarHits = nullptr;
    ID3D11ShaderResourceView* m_savedMergeSrvs[3] = {};
    ID3D11Buffer* m_savedMergeCbs[3] = {};

    bool m_failed = false;
    bool m_sizeWarned = false;
    ID3D11PixelShader* m_psTrace = nullptr;
    ID3D11PixelShader* m_psResolve = nullptr;
    ID3D11ComputeShader* m_csProject = nullptr;

    UintTex m_nearest;   // per-pixel key: asuint(view depth of the nearest mirrored point), ~0 = nothing
    UintTex m_level[2];  // 1x1 water height, written this frame / read next frame
    int m_levelCur = 0;
    UINT m_width = 0;
    UINT m_height = 0;

    // The game's PS state around a swapped draw.
    bool m_swappedTrace = false;
    bool m_swappedResolve = false;
    bool m_traceDone = false;  // a v2 trace ran: the next resolve must be v2 too
    ID3D11PixelShader* m_savedPs = nullptr;
    ID3D11ShaderResourceView* m_savedT3 = nullptr;
    ID3D11ShaderResourceView* m_savedResolveSrvs[3] = {};
    ID3D11ShaderResourceView* m_currentDepth = nullptr;
    HistoryTex m_previousDepth, m_previousHits;
    bool m_historyValid = false;
    bool m_historyResources = false;

    Timer m_timers[kTimers];
    int m_timerNext = 0;
    int m_timerOpen = -1;
    double m_timeSum = 0.0;
    uint32_t m_timeCount = 0;
    ULONGLONG m_nextReportMs = 0;
};

}  // namespace ssr_v2
