#pragma once

#include "proxy_d3d11.h"

constexpr uint32_t kPerViewCbSize = 1184u;

extern bool g_binaryPatchAActive;
bool GuidEquals(REFGUID a, REFGUID b);
bool QueryShadowTag(ID3D11DepthStencilView* pDSV, ShadowAtlasTag* outTag);
// True when riid is an extended device/context interface, which the game then uses unwrapped.
bool LogExtendedIfaceRequest(REFIID riid);
bool IsPerViewConstantBuffer(ID3D11Resource* res);
void PatchPerViewShadowBias(void* data, uint32_t scale, uint32_t* loggedCount);
void ApplyWotBinaryPatches();
