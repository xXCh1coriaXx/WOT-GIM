#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stdint.h>

#include "used_tiles.h"

// Leaves out full-screen passes that cannot change the picture because their input is entirely zero: tank outlines
// with no outline on screen, lens flare with nothing bright, the interface layer while it is blank.
// A texture counts as zero for certain (just cleared) or on condition that a GPU predicate saw no samples drawn into it.
// The condition follows the zero through the blurs. Any write this class cannot account for makes a texture unknown.
namespace empty_pass {

struct PassInfo;

// Everything but RegisterShader runs on the immediate context's thread.
class Skipper {
public:
    void RegisterShader(ID3D11Device* device, uint64_t hash, ID3D11PixelShader* shader);  // any thread
    void RegisterVertexShader(ID3D11Device* device, uint64_t hash, ID3D11VertexShader* shader);  // any thread
    void BindShader(ID3D11PixelShader* shader) {
        m_shader = shader;
        m_pass = nullptr;
        const LONG n = __atomic_load_n(&m_shaderCount, __ATOMIC_ACQUIRE);
        if (!shader || n == 0) return;
        for (LONG i = 0; i < n; ++i) {
            if (m_shaders[i] == shader) m_pass = m_passes[i];
        }
    }
    void SetTargets(ID3D11DeviceContext* ctx, UINT count, ID3D11RenderTargetView* const* views);
    void Cleared(ID3D11DeviceContext* ctx, ID3D11RenderTargetView* view, const FLOAT color[4]);
    void Written(ID3D11Resource* resource);
    // Around every draw. Before returns false if the draw must be left out.
    bool Before(ID3D11DeviceContext* ctx) {
        if (__atomic_load_n(&m_off, __ATOMIC_RELAXED)) return true;
        if (!m_pass && (!m_targetCount || !m_targets[0] || m_open != kNone ||
                        (m_zeroCount == 0 && m_targets[0] != m_interfaceOut))) {
            return true;
        }
        return BeforeSlow(ctx);
    }
    void After(ID3D11DeviceContext* ctx) {
        if (m_predicated || m_counting || m_dropping || m_tiles.Active()) AfterSlow(ctx);
    }
    void DrawLeftOut(ID3D11DeviceContext* ctx);  // our pass stood in for this draw and wrote its targets
    void DropFrame(ID3D11DeviceContext* ctx);  // forgets all but the interface layer
    void DropAll(ID3D11DeviceContext* ctx);
    void EndFrame(ID3D11DeviceContext* ctx);   // ClearState: nothing stays bound
    void Disable() { __atomic_store_n(&m_off, true, __ATOMIC_RELAXED); }  // the game can now write textures unseen; any thread
    void Release();

private:
    bool BeforeSlow(ID3D11DeviceContext* ctx);
    void AfterSlow(ID3D11DeviceContext* ctx);
    static constexpr int kMaxShaders = 32, kMaxZeros = 24, kMaxWatched = 8, kMaxTargets = D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT;
    static constexpr int kFramePredicates = 16, kInterfacePredicate = kFramePredicates, kCertain = -1, kNone = -2;
    struct Zero {
        ID3D11Resource* resource;  // owns a reference
        int predicate;             // index, or kCertain
    };

    Zero* Find(ID3D11Resource* resource);
    bool SetZero(ID3D11Resource* resource, int predicate);
    void Watch(ID3D11Resource* resource);
    int NewPredicate(ID3D11DeviceContext* ctx, int index);
    void OpenCount(ID3D11DeviceContext* ctx, int predicate);
    void CloseCount(ID3D11DeviceContext* ctx);
    void OtherDraw(ID3D11DeviceContext* ctx);
    void ClearTarget(ID3D11DeviceContext* ctx);
    bool LeaveOut(ID3D11DeviceContext* ctx, int predicate);
    bool SkipPass(ID3D11DeviceContext* ctx);
    void DropClearShapes(ID3D11DeviceContext* ctx);
    bool CountPass(ID3D11DeviceContext* ctx, bool interfaceLayer);
    void LogSkip();

    volatile bool m_off = false;
    // Shaders are registered from loading threads: a slot is written before the count that publishes it.
    SRWLOCK m_lock = SRWLOCK_INIT;
    volatile LONG m_shaderCount = 0;
    ID3D11PixelShader* m_shaders[kMaxShaders] = {};
    const PassInfo* m_passes[kMaxShaders] = {};
    ID3D11PixelShader* m_lensCount = nullptr;       // the game's shader, with zero pixels discarded
    ID3D11PixelShader* m_interfaceCount = nullptr;

    ID3D11VertexShader* volatile m_shapesVs = nullptr;
    ID3D11GeometryShader* m_shapesGs = nullptr;  // NVIDIA only: untimed on other brands
    bool m_dropping = false;

    const PassInfo* m_pass = nullptr;
    ID3D11PixelShader* m_shader = nullptr;
    UINT m_targetCount = 0;
    ID3D11Resource* m_targets[kMaxTargets] = {};  // bound, so alive; compared and used only while bound
    Zero m_zeros[kMaxZeros] = {};
    int m_zeroCount = 0;
    ID3D11Resource* m_watched[kMaxWatched] = {};  // compared only: inputs worth following from their clear
    int m_nextWatched = 0;
    ID3D11Predicate* m_predicates[kFramePredicates + 1] = {};
    int m_nextPredicate = 0;
    int m_open = kNone;  // predicate counting the draws into m_targets[0]
    bool m_predicated = false;
    // On NVIDIA a tank outline is smoothed and laid over the picture only in the tiles around it.
    used_tiles::Pass m_tiles;
    bool m_counting = false;
    // The interface layer rarely changes: its result stays valid over frames until one of the two is written. It is still
    // redone every few frames, so a write that went unseen cannot last.
    static constexpr uint32_t kInterfaceFrames = 8;
    uint32_t m_frame = 0;
    ID3D11Resource* m_interfaceIn = nullptr;
    ID3D11Resource* m_interfaceOut = nullptr;
    bool m_interfaceValid = false;
    uint32_t m_logged = 0;
};

}  // namespace empty_pass