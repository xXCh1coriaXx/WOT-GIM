#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stdint.h>

// Camera Studio's cinema filter: a film look drawn right after the game's colour grading writes the
// screen, so the interface stays clean. It runs only while the replay studio keeps its state file,
// %LOCALAPPDATA%\WOT-GIM\replay_lab\cinema_filter.bin, written by this very game process.
namespace cinema {

constexpr uint32_t kMagic = 0x46434757u;  // "WGCF"
constexpr uint32_t kVersion = 1u;

#pragma pack(push, 1)
struct StateFile {
    uint32_t magic;
    uint32_t version;
    uint32_t pid;      // the game process that wrote it; any other process ignores the file
    uint32_t pulseId;  // changes once per blast: the exposure flare starts then
    float strength, grain, halation, fringe;
    float warmth, contrast, vignette, pulse;
    float shadowTint[3];
    float lightTint[3];
    float saturation;
    float sharpen;     // 0..1, also without a film (strength 0)
};
#pragma pack(pop)
static_assert(sizeof(StateFile) == 80, "cinema_filter.bin is 80 bytes");

// A pixel shader of post_processing/wg_color_grading (the passes that write the finished picture).
bool IsGradingShader(uint64_t bytecodeHash);

class Filter {
public:
    Filter() = default;
    ~Filter() { Release(); }
    Filter(const Filter&) = delete;
    Filter& operator=(const Filter&) = delete;

    // Called right after a grading draw on the immediate context. Cheap while the filter is off.
    void AfterGrading(ID3D11Device* device, ID3D11DeviceContext* ctx);
    void Release();

private:
    bool Poll();
    bool EnsurePipeline(ID3D11Device* device);
    bool EnsureCopy(ID3D11Device* device, const D3D11_TEXTURE2D_DESC& desc, DXGI_FORMAT viewFormat);
    void Draw(ID3D11DeviceContext* ctx, UINT width, UINT height);

    // State file
    wchar_t m_path[MAX_PATH] = {};
    bool m_pathReady = false;
    ULONGLONG m_nextPoll = 0;
    FILETIME m_stamp = {};
    bool m_active = false;
    StateFile m_state = {};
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
    ID3D11Texture2D* m_copy = nullptr;
    ID3D11ShaderResourceView* m_copySrv = nullptr;
    D3D11_TEXTURE2D_DESC m_copyDesc = {};
    DXGI_FORMAT m_copyViewFormat = DXGI_FORMAT_UNKNOWN;
};

}  // namespace cinema
