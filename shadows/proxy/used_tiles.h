#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>

// Limits a full-screen pass to the tiles of the screen where its input is not zero. The card drops the other tiles by
// a depth test before the pixel shader runs. The game's own geometry draws, so a pixel that is drawn gets the same result.
// NVIDIA only: untimed on other brands. All on the immediate context's thread.
namespace used_tiles {

class Pass {
public:
    // Around a draw into a target that is already zero wherever input 0 is zero. No depth test of the game's (Replaces).
    void Begin(ID3D11DeviceContext* ctx);
    void End(ID3D11DeviceContext* ctx);
    bool Active() const { return m_limited; }
    void Release();

private:
    bool Mark(ID3D11DeviceContext* ctx, UINT width, UINT height);
    bool Ensure(ID3D11DeviceContext* ctx, const D3D11_TEXTURE2D_DESC& picture);

    bool m_failed = false;
    ID3D11VertexShader* m_vs = nullptr;
    ID3D11GeometryShader* m_gs = nullptr;
    ID3D11DepthStencilState* m_write = nullptr;
    ID3D11DepthStencilState* m_test = nullptr;
    ID3D11RasterizerState* m_raster = nullptr;
    ID3D11DepthStencilView* m_tiles = nullptr;  // depth 1 in used tiles, else 0
    UINT m_width = 0, m_height = 0;

    bool m_limited = false;
    D3D11_VIEWPORT m_savedView = {};
    struct {  // the game's, while limited
        ID3D11RenderTargetView* target;
        ID3D11DepthStencilView* depth;
        ID3D11DepthStencilState* state;
        UINT ref;
    } m_saved = {};
};

}  // namespace used_tiles
