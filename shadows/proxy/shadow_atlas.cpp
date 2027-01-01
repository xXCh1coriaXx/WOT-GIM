#include "proxy_d3d11.h"
#include "config.h"
#include "proxy_shared.h"

#include <math.h>
#include <string.h>
#include <wchar.h>

static const GUID GUID_EU_SHADOW_ATLAS = {
    0x7a4e8c12, 0x3b5d, 0x4f91, {0xa2, 0x6e, 0x91, 0x4c, 0x80, 0x5f, 0xd3, 0x2b}
};
static const GUID GUID_EU_PERVIEW_CB = {
    0x9c3f1a47, 0x6e82, 0x4b15, {0x8d, 0x24, 0x51, 0x7a, 0x0e, 0x9b, 0xc6, 0x3f}
};

static constexpr uint32_t kPerViewShadowAlgoOffset = 1136u;

static bool IsShadowDepthFormat(DXGI_FORMAT fmt) {
    switch (fmt) {
        case DXGI_FORMAT_R16_TYPELESS:
        case DXGI_FORMAT_D16_UNORM:
        case DXGI_FORMAT_R24G8_TYPELESS:
        case DXGI_FORMAT_D24_UNORM_S8_UINT:
        case DXGI_FORMAT_R32_TYPELESS:
        case DXGI_FORMAT_D32_FLOAT:
        case DXGI_FORMAT_R32G8X24_TYPELESS:
        case DXGI_FORMAT_D32_FLOAT_S8X24_UINT:
            return true;
        default:
            return false;
    }
}

bool QueryShadowTag(ID3D11DepthStencilView* pDSV, ShadowAtlasTag* outTag) {
    if (!pDSV || !outTag) {
        return false;
    }
    ShadowAtlasTag tag = {};
    UINT sz = sizeof(tag);
    if (SUCCEEDED(pDSV->GetPrivateData(GUID_EU_SHADOW_ATLAS, &sz, &tag)) &&
        sz == sizeof(tag) &&
        (tag.scale > 1 || tag.upgradedFormat != 0)) {
        *outTag = tag;
        return true;
    }
    return false;
}

bool IsPerViewConstantBuffer(ID3D11Resource* res) {
    if (!res) {
        return false;
    }
    PerViewCbTag tag = {};
    UINT sz = sizeof(tag);
    return SUCCEEDED(res->GetPrivateData(GUID_EU_PERVIEW_CB, &sz, &tag)) &&
           sz == sizeof(tag) &&
           tag.byteWidth == kPerViewCbSize;
}

void PatchPerViewShadowBias(void* data, uint32_t scale, uint32_t* loggedCount) {
    if (!data || g_binaryPatchAActive) {
        return;
    }
    float* algo = reinterpret_cast<float*>(static_cast<uint8_t*>(data) + kPerViewShadowAlgoOffset);
    float origBias = algo[0];
    if (!isfinite(origBias) || origBias < 0.0f || origBias > 0.05f) {
        return;
    }
    const ProxyConfig& cfg = GetProxyConfig();
    float patchedBias = (origBias * cfg.casterBiasScale) - cfg.casterFixedBiasCancel;
    algo[0] = patchedBias;
    if (loggedCount && *loggedCount < 6) {
        ProxyLog(1, "PerView VS bias [%u]: orig=%.6f -> patched=%.6f (eff_vs_bias=%.6f, scale=%u)",
                 *loggedCount,
                 static_cast<double>(origBias),
                 static_cast<double>(patchedBias),
                 static_cast<double>(patchedBias + 0.0001f),
                 scale);
        ++(*loggedCount);
    }
}

ID3D11RasterizerState* ProxyDevice::GetBiasAdjustedRS(
    ID3D11RasterizerState* stockRS, uint32_t scale, bool upgraded32, int casterCull, int fillStep) {
    if (!stockRS || (scale <= 1 && casterCull == 0)) {
        return stockRS;
    }

    D3D11_RASTERIZER_DESC desc = {};
    stockRS->GetDesc(&desc);
    const D3D11_CULL_MODE origCull = desc.CullMode;
    const INT origDepthBias = desc.DepthBias;
    const FLOAT origSlopeBias = desc.SlopeScaledDepthBias;

    if (scale > 1 && (origDepthBias != 0 || origSlopeBias != 0.0f)) {
        const ProxyConfig& cfg = GetProxyConfig();
        const float invScale = 1.0f / static_cast<float>(scale);
        const float autoSlopeMul = upgraded32 ? (0.5f * invScale) : invScale;
        const float dbMul = (cfg.depthBiasScale >= 0.0f) ? cfg.depthBiasScale : invScale;
        const float sbMul = (cfg.slopeBiasScale >= 0.0f) ? cfg.slopeBiasScale : autoSlopeMul;
        desc.DepthBias = static_cast<INT>(lroundf(static_cast<float>(origDepthBias) * dbMul));
        desc.SlopeScaledDepthBias = origSlopeBias * sbMul;
    }
    if (casterCull == 1) {
        desc.CullMode = D3D11_CULL_FRONT;  // back faces cast: lit faces cannot self-shadow
    } else if (casterCull == 2) {
        // Fill pass: the lit faces again, about 10 cm deeper. Depth keeps the nearer of the two, so a
        // closed part still casts from its back faces and only a single-sided shell (a gun mantlet),
        // which has no back face there, casts from this one. One unit is about 0.04 mm in every
        // cascade on a float atlas (measured on frame 17335) and 1/65536 of the range on D16.
        // A zoom-only caster fades in by growing this push from 0, where the fill pass is the stock
        // caster again and the depth is unchanged, so its self-shadow fades out with no pop.
        desc.CullMode = D3D11_CULL_BACK;
        desc.DepthBias += ((upgraded32 ? 3000 : 12) * fillStep + kFillSteps / 2) / kFillSteps;
    }

    if (desc.DepthBias == origDepthBias && desc.SlopeScaledDepthBias == origSlopeBias &&
        desc.CullMode == origCull) {
        return stockRS;
    }

    AcquireSRWLockShared(&m_rsLock);
    for (size_t i = 0; i < m_rsCacheCount; ++i) {
        if (memcmp(&m_rsCache[i].key, &desc, sizeof(desc)) == 0) {
            ID3D11RasterizerState* found = m_rsCache[i].state;
            ReleaseSRWLockShared(&m_rsLock);
            return found;
        }
    }
    ReleaseSRWLockShared(&m_rsLock);

    ID3D11RasterizerState* created = nullptr;
    HRESULT hr = m_real->CreateRasterizerState(&desc, &created);
    if (FAILED(hr) || !created) {
        return stockRS;
    }
    if (casterCull == 2 && fillStep == kFillSteps) {
        ProxyLog(1, "Caster fill state: float atlas=%d, depth bias %d, slope %.2f", upgraded32 ? 1 : 0,
                 desc.DepthBias, static_cast<double>(desc.SlopeScaledDepthBias));
    }

    AcquireSRWLockExclusive(&m_rsLock);
    for (size_t i = 0; i < m_rsCacheCount; ++i) {
        if (memcmp(&m_rsCache[i].key, &desc, sizeof(desc)) == 0) {
            ID3D11RasterizerState* existing = m_rsCache[i].state;
            ReleaseSRWLockExclusive(&m_rsLock);
            created->Release();
            return existing;
        }
    }

    if (m_rsCacheCount == m_rsCacheCap) {
        size_t newCap = (m_rsCacheCap == 0) ? 16 : (m_rsCacheCap * 2);
        CachedRS* newArr = nullptr;
        if (m_rsCache) {
            newArr = static_cast<CachedRS*>(
                HeapReAlloc(GetProcessHeap(), 0, m_rsCache, newCap * sizeof(CachedRS)));
        } else {
            newArr = static_cast<CachedRS*>(
                HeapAlloc(GetProcessHeap(), 0, newCap * sizeof(CachedRS)));
        }
        if (!newArr) {
            ReleaseSRWLockExclusive(&m_rsLock);
            created->Release();
            return stockRS;
        }
        m_rsCache = newArr;
        m_rsCacheCap = newCap;
    }

    m_rsCache[m_rsCacheCount].key = desc;
    m_rsCache[m_rsCacheCount].state = created;
    ++m_rsCacheCount;
    ReleaseSRWLockExclusive(&m_rsLock);

    ProxyLog(1, "Cached bias-adjusted RS (scale=%u, d32=%u, Cull=%u->%u, FrontCCW=%u, DepthBias=%d->%d, SlopeBias=%.4f->%.4f, Clamp=%.4f)",
             scale, upgraded32 ? 1u : 0u,
             static_cast<unsigned>(origCull), static_cast<unsigned>(desc.CullMode),
             static_cast<unsigned>(desc.FrontCounterClockwise),
             static_cast<int>(origDepthBias), static_cast<int>(desc.DepthBias),
             static_cast<double>(origSlopeBias), static_cast<double>(desc.SlopeScaledDepthBias),
             static_cast<double>(desc.DepthBiasClamp));
    return created;
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateBuffer(
    const D3D11_BUFFER_DESC* pDesc,
    const D3D11_SUBRESOURCE_DATA* pInitialData,
    ID3D11Buffer** ppBuffer) {
    HRESULT hr = m_real->CreateBuffer(pDesc, pInitialData, ppBuffer);
    if (GetProxyConfig().spreadBoneUploads && SUCCEEDED(hr) && pDesc && ppBuffer && *ppBuffer) m_boneUploads.Created(*pDesc, *ppBuffer);
    if (!g_binaryPatchAActive && SUCCEEDED(hr) && pDesc &&
        (pDesc->BindFlags & D3D11_BIND_CONSTANT_BUFFER) &&
        pDesc->ByteWidth == kPerViewCbSize &&
        ppBuffer && *ppBuffer) {
        PerViewCbTag tag = {
            pDesc->ByteWidth,
            static_cast<uint32_t>(pDesc->Usage)
        };
        (*ppBuffer)->SetPrivateData(GUID_EU_PERVIEW_CB, sizeof(tag), &tag);
        LONG slot = m_perViewCbCacheCount;
        if (slot < kMaxPerViewCbs) {
            AcquireSRWLockExclusive(&m_frontCullLock);
            if (m_perViewCbCacheCount < kMaxPerViewCbs) {
                (*ppBuffer)->AddRef();
                m_perViewCbCache[m_perViewCbCacheCount] = *ppBuffer;
                MemoryBarrier();
                InterlockedIncrement(&m_perViewCbCacheCount);
            }
            ReleaseSRWLockExclusive(&m_frontCullLock);
        }
        LONG idx = InterlockedIncrement(&m_loggedPerViewCbCount) - 1;
        if (idx < 4) {
            ProxyLog(1, "Tagged PerView CB [%ld]: ByteWidth=%u, Usage=%u, CPUAccess=0x%x",
                     idx, pDesc->ByteWidth, static_cast<unsigned>(pDesc->Usage),
                     static_cast<unsigned>(pDesc->CPUAccessFlags));
        }
    }
    return hr;
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateTexture1D(
    const D3D11_TEXTURE1D_DESC* pDesc,
    const D3D11_SUBRESOURCE_DATA* pInitialData,
    ID3D11Texture1D** ppTexture1D) {
    return m_real->CreateTexture1D(pDesc, pInitialData, ppTexture1D);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateTexture2D(
    const D3D11_TEXTURE2D_DESC* pDesc,
    const D3D11_SUBRESOURCE_DATA* pInitialData,
    ID3D11Texture2D** ppTexture2D) {
    // Scenery distance detail: log the scenery atlas (R16 depth) and index (RGBA32F, mipped)
    // sizes, so the log shows whether the engine picked up the wider setup (16384x12288, 256).
    if (pDesc && ppTexture2D && GetProxyConfig().sceneryDistanceDetail && pDesc->ArraySize == 1 &&
        ((pDesc->Format == DXGI_FORMAT_R16_TYPELESS && pDesc->Width >= 4096 && pDesc->Height >= 4096 &&
          (pDesc->BindFlags & D3D11_BIND_DEPTH_STENCIL)) ||
         (pDesc->Format == DXGI_FORMAT_R32G32B32A32_FLOAT && pDesc->MipLevels > 1 &&
          pDesc->Width == pDesc->Height && pDesc->Width >= 32 && pDesc->Width <= 256))) {
        ProxyLog(1, "Scenery shadow %s %ux%u, %u mips", pDesc->Format == DXGI_FORMAT_R16_TYPELESS ? "atlas" : "index",
                 pDesc->Width, pDesc->Height, pDesc->MipLevels);
    }
    if (pDesc &&
        !pInitialData &&
        pDesc->MipLevels == 1 &&
        pDesc->ArraySize == 1 &&
        pDesc->SampleDesc.Count == 1 &&
        pDesc->Usage == D3D11_USAGE_DEFAULT &&
        (pDesc->BindFlags & (D3D11_BIND_DEPTH_STENCIL | D3D11_BIND_SHADER_RESOURCE)) ==
            (D3D11_BIND_DEPTH_STENCIL | D3D11_BIND_SHADER_RESOURCE) &&
        !(pDesc->BindFlags & D3D11_BIND_RENDER_TARGET) &&
        IsShadowDepthFormat(pDesc->Format)) {

        const ProxyConfig& cfg = GetProxyConfig();
        uint32_t scale = 1;
        uint32_t kind = 0;

        if (pDesc->Width == 2048 && pDesc->Height == 3072) {
            scale = cfg.atlasScale;
            kind = 1;
        } else if (pDesc->Width == 512 && pDesc->Height == 1024) {
            scale = cfg.treeAtlasScale;
            kind = 2;
        }

        if (kind != 0) {
            const uint32_t requestedScale = scale;
            const D3D_FEATURE_LEVEL level = m_real->GetFeatureLevel();
            UINT maxDimension = D3D11_REQ_TEXTURE2D_U_OR_V_DIMENSION;
            if (level < D3D_FEATURE_LEVEL_10_0) {
                maxDimension = level >= D3D_FEATURE_LEVEL_9_3
                    ? D3D_FL9_3_REQ_TEXTURE2D_U_OR_V_DIMENSION
                    : D3D_FL9_1_REQ_TEXTURE2D_U_OR_V_DIMENSION;
            } else if (level < D3D_FEATURE_LEVEL_11_0) {
                maxDimension = 8192;  // D3D10_REQ_TEXTURE2D_U_OR_V_DIMENSION
            }
            while (scale > 1 &&
                   (pDesc->Width * scale > maxDimension || pDesc->Height * scale > maxDimension)) {
                --scale;
            }
            if (scale != requestedScale && ppTexture2D) {
                ProxyLog(1, "Shadow atlas kind=%u: scale %u reduced to %u for feature level 0x%x (max %u)",
                         kind, requestedScale, scale, static_cast<unsigned>(level), maxDimension);
            }

            const bool wantUpgrade32 =
                cfg.upgradeDepth32 &&
                (pDesc->Format == DXGI_FORMAT_R16_TYPELESS || pDesc->Format == DXGI_FORMAT_D16_UNORM);

            if (scale > 1 || wantUpgrade32) {
                D3D11_TEXTURE2D_DESC mod = *pDesc;
                mod.Width *= scale;
                mod.Height *= scale;
                if (wantUpgrade32) {
                    mod.Format = (pDesc->Format == DXGI_FORMAT_D16_UNORM)
                        ? DXGI_FORMAT_D32_FLOAT
                        : DXGI_FORMAT_R32_TYPELESS;
                }

                HRESULT hr = m_real->CreateTexture2D(&mod, pInitialData, ppTexture2D);
                if (SUCCEEDED(hr) && ppTexture2D && *ppTexture2D) {
                    ShadowAtlasTag tag = {
                        pDesc->Width,
                        pDesc->Height,
                        scale,
                        kind,
                        wantUpgrade32 ? 1u : 0u
                    };
                    (*ppTexture2D)->SetPrivateData(GUID_EU_SHADOW_ATLAS, sizeof(tag), &tag);
                    ProxyLog(1, "Shadow atlas tex (kind=%u): %ux%u (fmt=%u) -> %ux%u (fmt=%u, scale=%u, d32=%u, bind=0x%x)",
                             kind, pDesc->Width, pDesc->Height, static_cast<unsigned>(pDesc->Format),
                             mod.Width, mod.Height, static_cast<unsigned>(mod.Format),
                             scale, wantUpgrade32 ? 1u : 0u, static_cast<unsigned>(pDesc->BindFlags));
                }
                if (SUCCEEDED(hr)) {
                    return hr;
                }
                ProxyLog(0, "Shadow atlas kind=%u: %ux%u failed (0x%08lx), using the game's size",
                         kind, mod.Width, mod.Height, static_cast<unsigned long>(hr));
            }
            if (kind == 1) {
                HRESULT hr = m_real->CreateTexture2D(pDesc, pInitialData, ppTexture2D);
                if (SUCCEEDED(hr) && ppTexture2D && *ppTexture2D) {
                    ShadowAtlasTag tag = {
                        pDesc->Width,
                        pDesc->Height,
                        1u,
                        kind,
                        0u
                    };
                    (*ppTexture2D)->SetPrivateData(GUID_EU_SHADOW_ATLAS, sizeof(tag), &tag);
                    ProxyLog(2, "Tagged unscaled dynamic shadow atlas tex: %ux%u (fmt=%u)",
                             pDesc->Width, pDesc->Height, static_cast<unsigned>(pDesc->Format));
                }
                return hr;
            }
        }
    }

    if (pDesc && (pDesc->BindFlags & D3D11_BIND_DEPTH_STENCIL) && pDesc->Width >= 512) {
        ProxyLog(2, "Depth tex (not upscaled): %ux%u (fmt=%u, bind=0x%x, mips=%u, arr=%u, msaa=%u)",
                 pDesc->Width, pDesc->Height, static_cast<unsigned>(pDesc->Format),
                 static_cast<unsigned>(pDesc->BindFlags), pDesc->MipLevels, pDesc->ArraySize,
                 pDesc->SampleDesc.Count);
    }

    // SSR v3.4: inject D3D11_BIND_UNORDERED_ACCESS on multi-mip half-res reflection targets so fused
    // compute filters can write mips 1..3 in-place; transparently fall back to original desc if refused.
    if (!pInitialData && ppTexture2D && ssr_v34::ShouldInjectFilterUav(pDesc)) {
        D3D11_TEXTURE2D_DESC mod = *pDesc;
        mod.BindFlags |= D3D11_BIND_UNORDERED_ACCESS;
        HRESULT hr = m_real->CreateTexture2D(&mod, pInitialData, ppTexture2D);
        if (SUCCEEDED(hr) && *ppTexture2D) {
            return hr;
        }
    }

    return m_real->CreateTexture2D(pDesc, pInitialData, ppTexture2D);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateTexture3D(
    const D3D11_TEXTURE3D_DESC* pDesc,
    const D3D11_SUBRESOURCE_DATA* pInitialData,
    ID3D11Texture3D** ppTexture3D) {
    return m_real->CreateTexture3D(pDesc, pInitialData, ppTexture3D);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateShaderResourceView(
    ID3D11Resource* pResource,
    const D3D11_SHADER_RESOURCE_VIEW_DESC* pDesc,
    ID3D11ShaderResourceView** ppSRView) {
    // Only shadow depth atlases need special handling. Explicit color and BC
    // views can go straight to D3D11 without querying the resource's tag.
    if (pDesc && pDesc->Format != DXGI_FORMAT_R16_UNORM &&
        pDesc->Format != DXGI_FORMAT_R16_FLOAT && pDesc->Format != DXGI_FORMAT_R32_FLOAT &&
        pDesc->Format != DXGI_FORMAT_R24_UNORM_X8_TYPELESS &&
        pDesc->Format != DXGI_FORMAT_R32_FLOAT_X8X24_TYPELESS &&
        pDesc->Format != DXGI_FORMAT_UNKNOWN) {
        HRESULT hr = m_real->CreateShaderResourceView(pResource, pDesc, ppSRView);
        if (SUCCEEDED(hr) && ppSRView && *ppSRView && m_dynAtlasSrvCount > 0) {
            ForgetDynShadowAtlasSrv(*ppSRView);
        }
        return hr;
    }

    ShadowAtlasTag tag = {};
    UINT sz = sizeof(tag);
    bool hasTag = (pResource &&
                   SUCCEEDED(pResource->GetPrivateData(GUID_EU_SHADOW_ATLAS, &sz, &tag)) &&
                   sz == sizeof(tag));

    if (hasTag && tag.upgradedFormat != 0) {
        D3D11_SHADER_RESOURCE_VIEW_DESC modSrv = {};
        if (pDesc) {
            modSrv = *pDesc;
            if (modSrv.Format == DXGI_FORMAT_R16_UNORM ||
                modSrv.Format == DXGI_FORMAT_R16_FLOAT ||
                modSrv.Format == DXGI_FORMAT_UNKNOWN) {
                modSrv.Format = DXGI_FORMAT_R32_FLOAT;
            }
        } else {
            modSrv.Format = DXGI_FORMAT_R32_FLOAT;
            modSrv.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
            modSrv.Texture2D.MipLevels = 1;
        }
        HRESULT hr = m_real->CreateShaderResourceView(pResource, &modSrv, ppSRView);
        if (SUCCEEDED(hr) && ppSRView && *ppSRView) {
            if (tag.kind == 1) {
                RecordDynShadowAtlasSrv(*ppSRView);
            }
            ProxyLog(1, "Upgraded shadow atlas SRV (kind=%u): fmt %u -> R32_FLOAT",
                     tag.kind, pDesc ? static_cast<unsigned>(pDesc->Format) : 0u);
        } else if (FAILED(hr)) {
            ProxyLog(1, "Failed to upgrade shadow atlas SRV (kind=%u, fmt=%u, hr=0x%08x)",
                     tag.kind, pDesc ? static_cast<unsigned>(pDesc->Format) : 0u,
                     static_cast<unsigned>(hr));
        }
        return hr;
    }

    HRESULT hr = m_real->CreateShaderResourceView(pResource, pDesc, ppSRView);
    if (SUCCEEDED(hr) && ppSRView && *ppSRView) {
        if (hasTag && tag.kind == 1) {
            RecordDynShadowAtlasSrv(*ppSRView);
        } else if (m_dynAtlasSrvCount > 0) {
            ForgetDynShadowAtlasSrv(*ppSRView);
        }
    }
    return hr;
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateUnorderedAccessView(
    ID3D11Resource* pResource,
    const D3D11_UNORDERED_ACCESS_VIEW_DESC* pDesc,
    ID3D11UnorderedAccessView** ppUAView) {
    return m_real->CreateUnorderedAccessView(pResource, pDesc, ppUAView);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateRenderTargetView(
    ID3D11Resource* pResource,
    const D3D11_RENDER_TARGET_VIEW_DESC* pDesc,
    ID3D11RenderTargetView** ppRTView) {
    return m_real->CreateRenderTargetView(pResource, pDesc, ppRTView);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateDepthStencilView(
    ID3D11Resource* pResource,
    const D3D11_DEPTH_STENCIL_VIEW_DESC* pDesc,
    ID3D11DepthStencilView** ppDepthStencilView) {
    ShadowAtlasTag tag = {};
    UINT sz = sizeof(tag);
    bool hasTag = (pResource &&
                   SUCCEEDED(pResource->GetPrivateData(GUID_EU_SHADOW_ATLAS, &sz, &tag)) &&
                   sz == sizeof(tag));

    HRESULT hr = E_FAIL;
    if (hasTag && tag.upgradedFormat != 0) {
        D3D11_DEPTH_STENCIL_VIEW_DESC modDsv = {};
        if (pDesc) {
            modDsv = *pDesc;
            if (modDsv.Format == DXGI_FORMAT_D16_UNORM ||
                modDsv.Format == DXGI_FORMAT_UNKNOWN) {
                modDsv.Format = DXGI_FORMAT_D32_FLOAT;
            }
        } else {
            modDsv.Format = DXGI_FORMAT_D32_FLOAT;
            modDsv.ViewDimension = D3D11_DSV_DIMENSION_TEXTURE2D;
        }
        hr = m_real->CreateDepthStencilView(pResource, &modDsv, ppDepthStencilView);
        if (SUCCEEDED(hr) && ppDepthStencilView && *ppDepthStencilView) {
            ProxyLog(1, "Upgraded shadow atlas DSV (kind=%u): fmt %u -> D32_FLOAT",
                     tag.kind, pDesc ? static_cast<unsigned>(pDesc->Format) : 0u);
        } else if (FAILED(hr)) {
            ProxyLog(1, "Failed to upgrade shadow atlas DSV (kind=%u, fmt=%u, hr=0x%08x)",
                     tag.kind, pDesc ? static_cast<unsigned>(pDesc->Format) : 0u,
                     static_cast<unsigned>(hr));
        }
    } else {
        hr = m_real->CreateDepthStencilView(pResource, pDesc, ppDepthStencilView);
    }

    if (SUCCEEDED(hr) && hasTag && (tag.scale > 1 || tag.upgradedFormat != 0) &&
        ppDepthStencilView && *ppDepthStencilView) {
        (*ppDepthStencilView)->SetPrivateData(GUID_EU_SHADOW_ATLAS, sizeof(tag), &tag);
        RecordShadowDsvFast(*ppDepthStencilView, tag);
        ProxyLog(2, "Tagged shadow atlas DSV (kind=%u, scale=%u, d32=%u)",
                 tag.kind, tag.scale, tag.upgradedFormat);
    }
    return hr;
}
