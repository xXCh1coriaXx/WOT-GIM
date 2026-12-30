#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stddef.h>
#include <stdint.h>

// Full-resolution Own-Tank Screen-Space Shadows (SSS).
//
// Injected directly into #2512 (g_ssShadowMapSml, B8G8R8A8_UNORM, channel R = sun shadow)
// right after shadow/dynamic_shadows draws, using D3D11_BLEND_OP_MAX (shader writes 0 to G/B/A, so only R can change).
// Reads own-tank world OBBs from the Python 2.7 tracker's shared memory mapping
// (`Local\WotGimOwnTank_<pid>`, or env `WOTGIM_OWN_TANK_SHM` in tests), falling back to a
// close-range arcade filter only when the mapping is absent or stale. While a replay plays, the tracker says so
// and a costlier full-screen shader draws contact shadows for every tank instead.
namespace own_tank_sss {

constexpr uint32_t kShmMagic = 0x544F4757u;  // "WGOT" little-endian
constexpr uint32_t kShmVersion = 1u;
constexpr uint32_t kMaxObbs = 3u;
constexpr uint32_t kFlagActive = 1u;  // the own-tank OBBs are valid
constexpr uint32_t kFlagReplay = 2u;  // a battle replay is playing

struct OwnTankObb {
    float center[4];  // xyz = world center, w = 0
    float axisX[4];   // xyz = unit world axis X, w = 1.0f / halfExtentX
    float axisY[4];   // xyz = unit world axis Y, w = 1.0f / halfExtentY
    float axisZ[4];   // xyz = unit world axis Z, w = 1.0f / halfExtentZ
};
static_assert(sizeof(OwnTankObb) == 64, "OwnTankObb must be 64 bytes");

struct OwnTankShm {
    uint32_t magic;        // 'WGOT' = 0x544F4757
    uint32_t version;      // 1
    uint32_t pid;          // GetCurrentProcessId()
    uint32_t seq;          // seqlock: odd while writing, even when stable
    uint64_t timestampMs;  // Unix epoch ms (Python time.time() * 1000)
    uint32_t flags;        // kFlagActive | kFlagReplay; no kFlagActive = no own tank (skip SSS unless a replay plays)
    uint32_t obbCount;     // 0..3 (Hull, Turret, Gun)
    OwnTankObb obbs[3];    // 192 bytes -> total 224 bytes (in 256-byte mapping)
};
static_assert(sizeof(OwnTankShm) == 224, "OwnTankShm must be 224 bytes");
static_assert(offsetof(OwnTankShm, seq) == 12, "OwnTankShm::seq offset mismatch");
static_assert(offsetof(OwnTankShm, timestampMs) == 16, "OwnTankShm::timestampMs offset mismatch");
static_assert(offsetof(OwnTankShm, obbs) == 32, "OwnTankShm::obbs offset mismatch");

class Pass {
public:
    Pass() = default;
    ~Pass() { Release(); }
    Pass(const Pass&) = delete;
    Pass& operator=(const Pass&) = delete;

    // Called from OMSetRenderTargets when count >= 4; captures G-buffer0 (matID) & G-buffer1 (normals).
    void NoteRenderTargets(UINT count, ID3D11RenderTargetView* const* views);
    // Called after a Draw/DrawIndexed on the immediate context while the dynamic shadow atlas is bound,
    // once per render-target binding. Validates the target, snapshots t0/cb1/cb2 and returns true when
    // the pass should run at the end of this dynamic-shadow run.
    bool NoteDynamicShadowsDraw(ID3D11Device* device, ID3D11DeviceContext* ctx);
    // Runs the pass once, before the game changes render targets, clears state or draws without the
    // atlas. Every reader of g_ssShadowMapSml must unbind it first, so it always sees the result.
    void Flush(ID3D11DeviceContext* ctx);
    void ReleaseBorrowedTargets();
    void Release();

private:
    enum class ShmState {
        Fallback,  // shm absent or stale -> close-range arcade fallback (mode = 0)
        Skip,      // shm fresh, no active OBB -> skip SSS completely
        UseObb,    // shm fresh and active -> use OBBs (mode = 1)
        Replay,    // shm fresh and a replay is playing -> every tank, whole screen
    };

    void EnsureShmOpen(ULONGLONG nowMs);
    ShmState ReadShm(ULONGLONG nowMs, uint32_t* outObbCount, OwnTankObb outObbs[3]);
    bool EnsurePipeline(ID3D11Device* device);
    bool EnsureReplayBuffers(ID3D11Device* device, UINT tilesX, UINT tilesY);
    void ReleaseReplayBuffers();
    bool EnsureGBufferSrvs(ID3D11Device* device);
    void ReleaseSnapshot();

    // Shared memory reader (zero syscalls per frame once mapped)
    HANDLE m_shmHandle = nullptr;
    const volatile uint8_t* m_shmView = nullptr;
    OwnTankShm m_lastShm = {};  // last stable read, used when the game is caught writing
    ULONGLONG m_nextOpenMs = 0;
    uint32_t m_pid = 0;

    // GPU pipeline objects (created lazily on first use)
    bool m_failed = false;
    int m_loggedState = -1;  // last ShmState logged
    ID3D11VertexShader* m_vs = nullptr;
    ID3D11PixelShader* m_ps = nullptr;
    ID3D11PixelShader* m_replayPs = nullptr;
    ID3D11VertexShader* m_replayVs = nullptr;
    bool m_replayBlocks = false;  // m_replayVs draws a rectangle per block of tiles, not one for the screen
    ID3D11ComputeShader* m_replayTilesCs = nullptr;
    ID3D11ComputeShader* m_replayDilateCs = nullptr;
    ID3D11Buffer* m_cb = nullptr;
    ID3D11BlendState* m_blendMaxR = nullptr;
    ID3D11DepthStencilState* m_noDepth = nullptr;

    // Replay tile-culling buffers (lazily created only in replay mode; ~360 KB at 1440p)
    UINT m_replayTilesX = 0;
    UINT m_replayTilesY = 0;
    bool m_replayBuffersFailed = false;
    ID3D11Buffer* m_replayBoundsInit = nullptr;
    ID3D11Buffer* m_replayBoundsBuf = nullptr;
    ID3D11ShaderResourceView* m_replayBoundsSrv = nullptr;
    ID3D11UnorderedAccessView* m_replayBoundsUav = nullptr;
    ID3D11Texture2D* m_replayTankRaw = nullptr;
    ID3D11ShaderResourceView* m_replayTankRawSrv = nullptr;
    ID3D11UnorderedAccessView* m_replayTankRawUav = nullptr;
    ID3D11Texture2D* m_replayTank2x2 = nullptr;
    ID3D11ShaderResourceView* m_replayTank2x2Srv = nullptr;
    ID3D11UnorderedAccessView* m_replayTank2x2Uav = nullptr;
    ID3D11Texture2D* m_replayTank32 = nullptr;
    ID3D11ShaderResourceView* m_replayTank32Srv = nullptr;
    ID3D11UnorderedAccessView* m_replayTank32Uav = nullptr;

    // Borrowed G-buffer targets (released in ReleaseBorrowedTargets for ResizeBuffers safety)
    ID3D11RenderTargetView* m_lastGb0View = nullptr;  // identity only, not held
    ID3D11RenderTargetView* m_lastGb1View = nullptr;  // identity only, not held
    ID3D11Texture2D* m_gb0 = nullptr;
    ID3D11Texture2D* m_gb1 = nullptr;
    ID3D11ShaderResourceView* m_gb0Srv = nullptr;
    ID3D11ShaderResourceView* m_gb1Srv = nullptr;
    UINT m_gbWidth = 0;
    UINT m_gbHeight = 0;

    // Snapshot taken at the first dynamic-shadow draw of a run (held until Flush).
    ID3D11RenderTargetView* m_snapRtv = nullptr;
    ID3D11ShaderResourceView* m_snapHiz = nullptr;
    ID3D11Buffer* m_snapCbs[2] = {};  // PerFrame (b1), PerView (b2)
    UINT m_snapWidth = 0;
    UINT m_snapHeight = 0;
    ShmState m_snapState = ShmState::Fallback;
    uint32_t m_snapObbCount = 0;
    OwnTankObb m_snapObbs[3] = {};
};

}  // namespace own_tank_sss
