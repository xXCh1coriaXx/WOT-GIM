#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stdint.h>

// Speeds up the core mod's scenery shadow filter (shadows/asm_soft.hlsl) where a pixel is in full shadow: there it reads
// up to 20 blocks of texels to find what one could tell. This class keeps a small texture with the highest depth around
// each place in the scenery atlas, and draws with a build of the same filter that asks it first. The game renews a few
// tiles of the atlas every few frames; each such draw is repeated to mark the tiles it touches in a tiny texture.
// In sunny scenes the question costs more than it saves, so now and then a count of the dark pixels decides which of the
// two builds draws. NVIDIA only: untimed on other brands.
namespace scenery_shadow {

// Everything but RegisterShader and Disable runs on the immediate context's thread.
class Pass {
public:
    void RegisterShader(ID3D11Device* device, uint64_t hash, ID3D11PixelShader* shader);  // any thread
    void BindShader(ID3D11PixelShader* shader);
    void SetDepthTarget(ID3D11DepthStencilView* view);
    void Cleared(ID3D11DepthStencilView* view);
    void Written(ID3D11Resource* resource);  // a copy or an update
    void MarkAll() { m_allStale = true; }    // any write may have happened
    void StateCleared();                     // nothing stays bound
    // Before every draw. True: the caller draws once more, then calls EndMark.
    bool BeginMark(ID3D11DeviceContext* ctx);
    void EndMark(ID3D11DeviceContext* ctx);
    // Around every draw.
    void Before(ID3D11DeviceContext* ctx);
    void After(ID3D11DeviceContext* ctx);
    void Disable() { m_off = true; }  // the game can now write textures unseen; any thread
    void Release();

private:
    static constexpr int kMaxShaders = 12;
    struct Entry {
        ID3D11PixelShader* game;
        ID3D11PixelShader* ours;
        UINT atlasSlot;
    };

    bool Adopt(ID3D11DeviceContext* ctx, ID3D11ShaderResourceView* atlas);
    bool Update(ID3D11DeviceContext* ctx);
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
    bool m_allStale = false;
    bool m_anyDrawn = false;
    bool m_drawsAtlas = false;

    // Is enough of the screen dark?
    ID3D11ComputeShader* m_countCs = nullptr;
    ID3D11Buffer* m_dark = nullptr;
    ID3D11Buffer* m_darkRead = nullptr;
    ID3D11UnorderedAccessView* m_darkUav = nullptr;
    UINT m_counted = 0;   // pixels looked at by the count on its way; 0: none
    UINT m_draws = 0;
    bool m_worthIt = true;

    bool m_ourPass = false;
    bool m_swapped = false;
    ID3D11ShaderResourceView* m_savedView = nullptr;
    struct {  // the game's, during a mark
        ID3D11DepthStencilView* depth;
        ID3D11PixelShader* ps;
        ID3D11RasterizerState* raster;
    } m_saved = {};
};

}  // namespace scenery_shadow
