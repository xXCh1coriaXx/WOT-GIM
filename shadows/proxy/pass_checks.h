#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>

// What a draw with the state bound now can change. Shared by the classes that leave work out of the game's passes.
namespace pass_checks {

void SafeRelease(IUnknown* object);
ID3D11Resource* ResourceOf(ID3D11View* view);  // no reference: the view keeps it
ID3D11Resource* Input(ID3D11DeviceContext* ctx, UINT slot);  // no reference: still bound

// One plain surface that only draws, clears and copies on this device can write. allowUav: the caller sees every binding
// of its unordered access views.
bool Followable(ID3D11Resource* resource, D3D11_TEXTURE2D_DESC* desc, bool allowUav = false);

// overlay: the draw writes no depth or stencil. Otherwise: no depth or stencil test can reject a pixel.
bool DepthAllows(ID3D11DeviceContext* ctx, bool overlay);

// overlay: source zero leaves the target as it is. Otherwise: the draw replaces every channel.
bool BlendAllows(ID3D11DeviceContext* ctx, bool overlay);

// A full-screen draw replaces every pixel of the target (format UNKNOWN = any).
bool Replaces(ID3D11DeviceContext* ctx, ID3D11Resource* target, DXGI_FORMAT format, bool allowUav = false);

bool EnginePredicates(ID3D11DeviceContext* ctx);

}  // namespace pass_checks
