#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stdint.h>

// Draws the core mod's scenery shadows (shadows/asm_soft.hlsl) with a faster version of that filter:
// shaders/nvidia/scenery_shadow.hlsl on NVIDIA, shaders/main/scenery_shadow_amd.hlsl on AMD. It is built for
// the two sizes the atlas can have, so nothing is swapped until the game's constants have told which one this is.
// On NVIDIA, where a pixel is in full shadow, the filter reads up to 20 blocks of texels to find what one could tell.
// This class keeps a small texture with the highest depth around each place in the atlas, for a second build that asks
// it first. The game renews a few tiles of the atlas every few frames; each such draw is repeated to mark the tiles it
// touches in a tiny texture. In sunny scenes the question costs more than it saves, so now and then a count of the dark
// pixels decides which of the two builds draws. On AMD, only the filter swap runs (no highest-depth or counting passes).
namespace scenery_shadow {

// Everything but RegisterShader and Disable runs on the immediate context's thread.
class Pass {
public:
    void RegisterShader(ID3D11Device* device, uint64_t hash, ID3D11PixelShader* shader);  // any thread
    void BindShader(ID3D11PixelShader* shader) {
        m_bound = nullptr;
        const LONG n = __atomic_load_n(&m_count, __ATOMIC_ACQUIRE);
        if (!shader || n == 0) return;
        for (LONG i = 0; i < n; ++i) {
            if (m_entries[i].game == shader) m_bound = &m_entries[i];
        }
    }
    void SetDepthTarget(ID3D11DepthStencilView* view) {
        if (!m_tracksAtlas || view == m_lastDsv) return;
        SetDepthTargetSlow(view);
    }
    void Cleared(ID3D11DepthStencilView* view) {
        if (m_tracksAtlas && view) ClearedSlow(view);
    }
    void Written(ID3D11Resource* resource) {
        if (m_tracksAtlas && resource == m_atlas) MarkAll();
    }
    void MarkAll() { m_allStale = true; }    // any write may have happened
    void StateCleared();                     // nothing stays bound
    // Before every draw. True: the caller draws once more, then calls EndMark.
    bool BeginMark(ID3D11DeviceContext* ctx) {
        if (!m_drawsAtlas || __atomic_load_n(&m_off, __ATOMIC_RELAXED) || m_allStale || !m_drawnUav) return false;
        if (!m_worthIt) {  // nothing reads the marks; everything is renewed once the shortcut is used again
            m_allStale = true;
            return false;
        }
        return BeginMarkSlow(ctx);
    }
    void EndMark(ID3D11DeviceContext* ctx);
    // Around every draw.
    void Before(ID3D11DeviceContext* ctx) {
        if (!m_bound || __atomic_load_n(&m_off, __ATOMIC_RELAXED)) return;
        BeforeSlow(ctx);
    }
    void After(ID3D11DeviceContext* ctx) {
        if (!m_ourPass) return;
        AfterSlow(ctx);
    }
    void Disable() { __atomic_store_n(&m_off, true, __ATOMIC_RELAXED); }  // the game can now write textures unseen; any thread
    void Release();

private:
    void SetDepthTargetSlow(ID3D11DepthStencilView* view);
    void ClearedSlow(ID3D11DepthStencilView* view);
    bool BeginMarkSlow(ID3D11DeviceContext* ctx);
    void BeforeSlow(ID3D11DeviceContext* ctx);
    void AfterSlow(ID3D11DeviceContext* ctx);
    static constexpr int kMaxShaders = 16, kDetails = 2;
    struct Entry {
        ID3D11PixelShader* game;
        ID3D11PixelShader* ours[kDetails][2];  // [atlas texels per stock texel - 1][asks for the highest depth]
        UINT atlasSlot;
        bool useHighest;  // true on NVIDIA (highest-depth shortcut), false on AMD (filter-only swap, no extra passes)
    };

    bool Adopt(ID3D11DeviceContext* ctx, ID3D11ShaderResourceView* atlas);
    bool Update(ID3D11DeviceContext* ctx);
    bool FindDetail(ID3D11DeviceContext* ctx);
    void ReleaseAtlas();
    void Count(ID3D11DeviceContext* ctx);
    void ReadCount(ID3D11DeviceContext* ctx);

    volatile bool m_off = false;
    SRWLOCK m_lock = SRWLOCK_INIT;  // an entry is written before the count that publishes it
    volatile LONG m_count = 0;
    Entry m_entries[kMaxShaders] = {};
    const Entry* m_bound = nullptr;

    ID3D11ComputeShader* m_cs = nullptr;
    ID3D11PixelShader* m_drawnPs = nullptr;
    ID3D11RasterizerState* m_everything = nullptr;
    ID3D11Resource* m_atlas = nullptr;  // owns a reference, so no other texture can take its address
    ID3D11ShaderResourceView* m_atlasView = nullptr;
    ID3D11ShaderResourceView* m_highest = nullptr;
    ID3D11UnorderedAccessView* m_highestUav = nullptr;
    ID3D11ShaderResourceView* m_drawn = nullptr;  // above 0 where the game drew since the last update
    ID3D11UnorderedAccessView* m_drawnUav = nullptr;
    UINT m_groupsX = 0, m_groupsY = 0;
    UINT m_width = 0, m_height = 0;               // of the atlas
    UINT m_detail = 0;                            // atlas texels per stock texel; 0: not known yet
    ID3D11Buffer* m_constantsRead = nullptr;      // the game's constants on their way
    bool m_allStale = false;
    bool m_anyDrawn = false;
    bool m_drawsAtlas = false;
    bool m_tracksAtlas = false;  // true only when NVIDIA highest-depth atlas tracking is active
    ID3D11DepthStencilView* m_lastDsv = nullptr;  // identity cache, cleared on StateCleared/ReleaseAtlas

    // Is enough of the screen dark?
    ID3D11ComputeShader* m_countCs = nullptr;
    ID3D11Buffer* m_dark = nullptr;
    ID3D11Buffer* m_darkRead = nullptr;
    ID3D11UnorderedAccessView* m_darkUav = nullptr;
    UINT m_counted = 0;   // pixels looked at by the count on its way; 0: none
    UINT m_draws = 0;
    bool m_worthIt = true;
    UINT m_marks = 0;     // draws repeated since m_worthIt last changed

    bool m_ourPass = false;
    bool m_swapped = false;
    bool m_asked = false;  // with the highest depth bound
    ID3D11ShaderResourceView* m_savedView = nullptr;
    struct {  // the game's, during a mark
        ID3D11DepthStencilView* depth;
        ID3D11PixelShader* ps;
        ID3D11RasterizerState* raster;
    } m_saved = {};
};

}  // namespace scenery_shadow
