#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stdint.h>

// Fast TSSAA. The game runs three full-screen passes of anti_aliasing/taa: #9 (HDR into TAA space, RGBA16F),
// #1 (resolve into an RGBA16F history) and #10 (back into HDR). With FastTAA=1, #9 is skipped and #1 and #10 draw
// with our shaders (fast_taa.hlsl): the resolve reads the HDR target itself, keeps the game's history and counts its
// samples in the alpha. The resolve also writes the depth it saw into a texture of ours, so that the next frame can
// tell history of this surface from history of something that stood in front of it. Should anything else use the GPU before #1, or #1 be bound in an unknown way, #9 is drawn late.
// FastTAA=0 keeps the game's passes. The GPU time from #9 to #10 is logged every 30 s either way.
namespace fast_taa {

enum class Stage { None, Pre, Resolve, Output, Particles };

// Recognises the TAA pixel shaders by their reflection and signatures (RDEF, ISGN, OSGN), which
// shadows/build.py keeps when it replaces #1 and #10, so stock and patched effects both match.
Stage IdentifyShader(const void* bytecode, SIZE_T length);

// The game's four sub-pixel camera offsets: a writable table in WorldOfTanks.exe that one function reads once a frame
// (entry = frame % 4) and copies for everything that uses the jitter. TAAJitter=16 refines it: each pass over the four
// entries gets its own small shift, for 16 positions with one per 1/16 pixel in x and in y. Memory only.
class JitterTable {
public:
    void Advance();  // once per frame
    void Restore();

private:
    SRWLOCK m_lock = SRWLOCK_INIT;
    float* m_table = nullptr;
    bool m_searched = false;
    uint32_t m_frame = 0;
};

class Pass {
public:
    Pass() = default;
    ~Pass() { Release(); }
    Pass(const Pass&) = delete;
    Pass& operator=(const Pass&) = delete;

    // Before the game's draw of a TAA pass on the immediate context. True = skip the game's draw.
    bool BeforeDraw(ID3D11Device* device, ID3D11DeviceContext* ctx, Stage stage);
    // After the game's draw (or its skip): puts back what BeforeDraw changed.
    void AfterDraw(ID3D11DeviceContext* ctx, Stage stage);
    // Draws a skipped #9 now, before other GPU work could read its target or change its input.
    void Flush(ID3D11DeviceContext* ctx) { if (m_target) DrawSkipped(ctx); }
    // Drops the targets borrowed for this frame (ResizeBuffers, ClearState).
    void ReleaseFrame();
    void Release();

private:
    struct Timer {
        ID3D11Query* disjoint = nullptr;
        ID3D11Query* start = nullptr;
        ID3D11Query* end = nullptr;
        int state = 0;  // 0 free, 1 begun, 2 ended (waiting for the GPU)
    };
    static constexpr int kTimers = 4;

    bool EnsurePipeline(ID3D11Device* device);
    bool DeferPre(ID3D11Device* device, ID3D11DeviceContext* ctx);
    void DrawSkipped(ID3D11DeviceContext* ctx);
    bool SwapResolve(ID3D11Device* device, ID3D11DeviceContext* ctx);
    bool EnsureDepth(ID3D11Device* device, UINT width, UINT height);
    void ReleaseDepth();
    void ReleaseSaved();
    void Disable(const char* reason);
    void TimerBegin(ID3D11Device* device, ID3D11DeviceContext* ctx);
    void TimerEnd(ID3D11DeviceContext* ctx);
    void TimerCollect(ID3D11DeviceContext* ctx);

    bool m_failed = false;
    bool m_lateLogged = false;
    ID3D11PixelShader* m_resolvePs = nullptr;
    ID3D11PixelShader* m_outputPs = nullptr;
    ID3D11VertexShader* m_triangle = nullptr;
    ID3D11Buffer* m_cb = nullptr;
    ID3D11SamplerState* m_point = nullptr;
    ID3D11SamplerState* m_linear = nullptr;

    // The skipped #9 of this frame, as it was bound (held until #1). m_target set = pending.
    ID3D11RenderTargetView* m_target = nullptr;
    ID3D11ShaderResourceView* m_preSrv[2] = {};  // HDR, average luminance
    ID3D11PixelShader* m_prePs = nullptr;
    ID3D11Buffer* m_preCb[2] = {};
    ID3D11SamplerState* m_preSampler[2] = {};
    D3D11_VIEWPORT m_viewport = {};
    ID3D11ShaderResourceView* m_particles = nullptr;  // resolve_oit#4's g_revealage, this frame
    bool m_resolved = false;  // #1 drew with our shader, so #10 must too

    // Depth of the last two resolves (R16F each): one is read, the other written. Not valid = the next resolve reads
    // zeros, which drops all history.
    ID3D11RenderTargetView* m_depthRtv[2] = {};
    ID3D11ShaderResourceView* m_depthSrv[2] = {};
    UINT m_depthWidth = 0, m_depthHeight = 0;
    int m_depthLast = 0;
    bool m_depthValid = false;

    // Game state put back after #1 (targets, blend, t0, t5..t7, s0, s2) and #10 (b4).
    Stage m_swapped = Stage::None;
    ID3D11PixelShader* m_savedPs = nullptr;
    ID3D11RenderTargetView* m_savedTarget = nullptr;
    ID3D11DepthStencilView* m_savedDsv = nullptr;
    ID3D11BlendState* m_savedBlend = nullptr;
    FLOAT m_savedFactor[4] = {};
    UINT m_savedMask = 0;
    ID3D11ShaderResourceView* m_savedSrv[4] = {};
    ID3D11SamplerState* m_savedSampler[2] = {};
    ID3D11Buffer* m_savedCb = nullptr;

    JitterTable m_jitter;

    Timer m_timers[kTimers];
    int m_timerNext = 0;
    int m_timerOpen = -1;
    double m_timeSum = 0.0;
    uint32_t m_timeCount = 0;
    ULONGLONG m_nextReportMs = 0;
};

}  // namespace fast_taa
