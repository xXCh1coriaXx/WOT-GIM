#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stdint.h>

// Camera Studio's cinema filter: a film look drawn right after the game's colour grading writes the
// screen, so the interface stays clean. Only the replay studio publishes this process-local mapping.
namespace cinema {

constexpr uint32_t kMagic = 0x46434757u;  // "WGCF"
constexpr uint32_t kVersion = 2u;

#pragma pack(push, 1)
struct StateShm {
    uint32_t magic;
    uint32_t version;
    uint32_t pid, seq;
    uint32_t active, pulseId, proxyAck, reserved1;
    float strength, grain, halation, fringe;
    float warmth, contrast, vignette, pulse;
    float shadowTint[3], sharpen;
    float lightTint[3], saturation;
};
#pragma pack(pop)
static_assert(sizeof(StateShm) == 96, "studio/cinema.py ABI");

struct Target {
    ID3D11Texture2D* texture = nullptr;
    ID3D11RenderTargetView* rtv = nullptr;
    ID3D11ShaderResourceView* srv = nullptr;
    void Release();
    bool Create(ID3D11Device* device, UINT w, UINT h, DXGI_FORMAT format);
};

// A pixel shader of post_processing/wg_color_grading (the passes that write the finished picture).
bool IsGradingShader(uint64_t bytecodeHash);

class Filter {
public:
    Filter() = default;
    ~Filter() { Release(); }
    Filter(const Filter&) = delete;
    Filter& operator=(const Filter&) = delete;

    ID3D11RenderTargetView* BeforeGrading(ID3D11Device* device, ID3D11DeviceContext* ctx);
    void AfterGrading(ID3D11DeviceContext* ctx, ID3D11RenderTargetView* original);
    bool Active() const { return m_active && !m_failed; }
    void Release();

private:
    friend struct FilterTest;
    bool Poll();
    bool EnsurePipeline(ID3D11Device* device);
    void ReleaseTargets();
    bool Prepare(ID3D11Device* device, ID3D11DeviceContext* ctx, UINT w, UINT h, DXGI_FORMAT format);
    void Draw(ID3D11DeviceContext* ctx, ID3D11RenderTargetView* original);

    HANDLE m_shmHandle = nullptr;
    volatile StateShm* m_view = nullptr;
    ULONGLONG m_nextOpenRetry = 0;
    uint32_t m_lastSeq = 0;
    bool m_active = false;
    StateShm m_state = {};
    uint32_t m_pulseId = 0;
    double m_pulseStart = -1.0e9;
    float m_pulseAmount = 0.0f;
    uint32_t m_frame = 0;

    // GPU objects, made on first use
    bool m_failed = false;
    ID3D11VertexShader* m_vs = nullptr;
    ID3D11PixelShader* m_ps = nullptr;
    ID3D11Buffer* m_cb = nullptr;
    ID3D11SamplerState* m_sampler = nullptr;
    ID3D11DepthStencilState* m_depth = nullptr;
    Target m_scene, m_bloomA, m_bloomB;
    ID3D11PixelShader *m_extract = nullptr, *m_blurH = nullptr, *m_blurV = nullptr;
    UINT m_width = 0, m_height = 0;
    DXGI_FORMAT m_format = DXGI_FORMAT_UNKNOWN;
    ID3D11RenderTargetView* m_saved[8] = {};
    ID3D11DepthStencilView* m_dsv = nullptr;
    ID3D11RasterizerState* m_raster = nullptr;
    ID3D11BlendState* m_blend = nullptr;
    FLOAT m_factor[4] = {};
    UINT m_mask = 0, m_viewportCount = 0, m_targetCount = 0;
    D3D11_VIEWPORT m_viewports[D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE] = {};
    bool m_redirect = false;
};

}  // namespace cinema
