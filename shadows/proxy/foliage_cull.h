#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stdint.h>

// Foliage occlusion culling (foliage_cull.hlsl; board GPU-011, measured in GPU-005).
//
// SpeedTree leaf draws into the G-buffer get a geometry shader that drops triangles hidden behind
// last frame's depth: a max-depth pyramid built from the engine's linear depth pyramid right after
// the engine builds it. Each frame's jittered view-projection is captured at its first leaf draw, so
// a triangle is reprojected with exactly the view that made the pyramid. Anything uncertain is kept.
// Only the four leaf vertex shaders below and only the main G-buffer depth target: shadow maps,
// reflections and other views draw unchanged.
// Off on NVIDIA cards: on an RTX 2070 it costs about 0.05 ms per frame more than it saves (docs/PERFORMANCE.md).
namespace foliage_cull {

// FNV-1a 64 of speedtree/wg_spt_leaves.10 vertex shaders (EU 2.4.2 F10 captures 2026-12-17).
// Kind 1: depth pre-pass (#4 bushes, #10/#12 grass), PerView in b1.
// Kind 2: shading pass (#9 bushes, #14/#16 grass), PerView in b2.
int VsKind(uint64_t hash);

class Pass {
public:
    Pass() = default;
    ~Pass() { Release(); }
    Pass(const Pass&) = delete;
    Pass& operator=(const Pass&) = delete;

    // OMSetRenderTargets with 4+ targets: the G-buffer. Keeps target 0 (material flags) and the depth view's identity.
    void NoteGBuffer(UINT count, ID3D11RenderTargetView* const* views, ID3D11DepthStencilView* dsv);
    // Before a leaf draw (kind from VsKind) with `dsv` bound. True when the culling GS is bound:
    // call AfterDraw right after the draw.
    bool BeforeDraw(ID3D11Device* device, ID3D11DeviceContext* ctx, int kind, ID3D11DepthStencilView* dsv);
    void AfterDraw(ID3D11DeviceContext* ctx);
    // Right after the engine's depth pyramid draws its first mip from level 0.
    void AfterEnginePyramid(ID3D11Device* device, ID3D11DeviceContext* ctx);
    void ReleaseBorrowedTargets();
    void Release();

private:
    bool EnsurePipeline(ID3D11Device* device);
    bool EnsurePyramid(ID3D11Device* device, UINT width, UINT height);
    void CaptureViewProj(ID3D11DeviceContext* ctx, ID3D11Buffer* perView);
    void ReleasePyramid();

    bool m_failed = false;
    ID3D11GeometryShader* m_gs[2] = {};  // pre-pass, shading pass
    ID3D11ComputeShader* m_csCapture = nullptr;
    ID3D11ComputeShader* m_csBase = nullptr;
    ID3D11ComputeShader* m_csReduce = nullptr;
    ID3D11SamplerState* m_point = nullptr;  // cs_base Gathers
    ID3D11Buffer* m_cullParams = nullptr;  // GS b0
    ID3D11Buffer* m_baseParams = nullptr;  // cs_base b0
    // Captured view-projections (64 bytes each): one being filled this frame, one belonging to the pyramid.
    ID3D11Buffer* m_viewProj[2] = {};
    ID3D11UnorderedAccessView* m_viewProjUav[2] = {};
    ID3D11ShaderResourceView* m_viewProjSrv[2] = {};
    int m_pyramidViewProj = 0;     // index of the pyramid's view-projection
    bool m_capturedThisFrame = false;
    bool m_buildSkipped = false;   // the last engine pyramid came without a leaf draw before it

    // Max-depth pyramid: level 0 = 4 x 4 pixel blocks, power-of-two size.
    ID3D11Texture2D* m_pyramid = nullptr;
    ID3D11ShaderResourceView* m_pyramidSrv = nullptr;  // all levels, for the GS
    static constexpr UINT kMaxLevels = 14;
    ID3D11ShaderResourceView* m_levelSrv[kMaxLevels] = {};
    ID3D11UnorderedAccessView* m_levelUav[kMaxLevels] = {};
    UINT m_levels = 0;
    UINT m_baseWidth = 0;
    UINT m_baseHeight = 0;
    bool m_pyramidValid = false;
    ULONGLONG m_pyramidMs = 0;

    // Engine depth pyramid (identity only: the view holds it).
    ID3D11Texture2D* m_engineDepthTex = nullptr;
    ID3D11ShaderResourceView* m_engineDepthSrv = nullptr;
    // G-buffer 0 (material flags) and the depth view the G-buffer pass binds.
    ID3D11RenderTargetView* m_lastGBufferView = nullptr;  // identity only
    ID3D11Texture2D* m_gbuffer = nullptr;
    ID3D11ShaderResourceView* m_flagSrv = nullptr;
    ID3D11DepthStencilView* m_gbufferDsv = nullptr;  // identity only, compared, never dereferenced

    // GS state saved around a culled draw.
    bool m_bound = false;
    ID3D11GeometryShader* m_savedGs = nullptr;
    ID3D11Buffer* m_savedCb[2] = {};
    ID3D11ShaderResourceView* m_savedSrv[2] = {};
    bool m_loggedActive = false;
};

}  // namespace foliage_cull
