#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <dxgi.h>
#include <stdint.h>
#include <new>

#include "cinema.h"
#include "config.h"
#include "empty_pass.h"
#include "grading_copy.h"
#include "repeated_uploads.h"
#include "scenery_shadow.h"
#include "unread_copy.h"
#include "water_skip.h"
#include "depth_redo.h"
#include "shading_upscale.h"
#include "sky_light.h"
#include "fast_taa.h"
#include "ssr_v34.h"
#include "foliage_cull.h"
#include "own_tank_sss.h"
#include "query_polls.h"
#include "sniper_focus.h"
#include "staging_upload.h"

bool GuidEquals(REFGUID a, REFGUID b);

struct ShadowAtlasTag {
    uint32_t origWidth;
    uint32_t origHeight;
    uint32_t scale;
    uint32_t kind;           // 1 = dynamic depthAtlas (2048x3072), 2 = treeDepthAtlas (512x1024),
                             // 3 = scenery atlas (4096/6144/8192 x 4096), resolution only
    uint32_t upgradedFormat; // 1 = R16_TYPELESS/D16_UNORM upgraded to R32_TYPELESS/D32_FLOAT
};

struct PerViewCbTag {
    uint32_t byteWidth;
    uint32_t usage;
};

struct ShadowAtlasTag;
bool QueryShadowTag(ID3D11DepthStencilView* pDSV, ShadowAtlasTag* outTag);
class ProxyContext;
class ProxyDXGIDevice;

class ProxyDevice final : public ID3D11Device {
public:
    ProxyDevice(ID3D11Device* realDevice, ID3D11DeviceContext* realImmediateContext);
    ~ProxyDevice();

    ProxyDevice(const ProxyDevice&) = delete;
    ProxyDevice& operator=(const ProxyDevice&) = delete;

    ID3D11DeviceContext* GetProxyImmediateContextNoAddRef() const;
    // casterCull: 0 stock, 1 front faces culled, 2 the fill pass of a front-culled caster.
    // fillStep (fill pass only): its depth push in kFillSteps, 0 = none (the stock caster again).
    static constexpr int kFillSteps = 16;
    ID3D11RasterizerState* GetBiasAdjustedRS(ID3D11RasterizerState* stockRS, uint32_t scale, bool upgraded32,
                                             int casterCull, int fillStep = kFillSteps);
    // 0 = stock culling, 1 = FrontCullCasterVS, 2 = ZoomFrontCullCasterVS.
    int CasterCullKind(ID3D11VertexShader* vs) const {
        const LONG n = __atomic_load_n(&m_frontCullVsCount, __ATOMIC_ACQUIRE);  // published after its slot is written
        if (!vs || n == 0) return 0;
        for (LONG i = 0; i < n; ++i) {
            if (m_frontCullVs[i] == vs) {
                return m_frontCullZoomOnly[i] ? 2 : 1;
            }
        }
        return 0;
    }
    bool IsDepthPyramidPS(ID3D11PixelShader* ps) const {
        const LONG n = __atomic_load_n(&m_depthPyramidPsCount, __ATOMIC_ACQUIRE);  // published after its slot is written
        if (!ps || n == 0) {
            return false;
        }
        for (LONG i = 0; i < n; ++i) {
            if (m_depthPyramidPs[i] == ps) {
                return true;
            }
        }
        return false;
    }
    void AfterDepthPyramid(ID3D11DeviceContext* realImmediate) {
        if (GetProxyConfig().foliageCull) {
            m_foliageCull.AfterEnginePyramid(m_real, realImmediate);
        }
        if (GetProxyConfig().sniperShadowFocus) {
            m_aimProbe.AfterPyramidDraw(m_real, realImmediate);
        }
    }
    // 0 = not a leaf VS, else foliage_cull::VsKind of it.
    int FoliageVsKind(ID3D11VertexShader* vs) const {
        const LONG n = __atomic_load_n(&m_foliageVsCount, __ATOMIC_ACQUIRE);  // published after its slot is written
        if (!vs || n == 0) return 0;
        for (LONG i = 0; i < n; ++i) {
            if (m_foliageVs[i] == vs) {
                return m_foliageVsKind[i];
            }
        }
        return 0;
    }
    void NoteFoliageTargets(UINT count, ID3D11RenderTargetView* const* views, ID3D11DepthStencilView* dsv) {
        m_foliageCull.NoteGBuffer(count, views, dsv);
    }
    bool BeforeFoliageDraw(ID3D11DeviceContext* ctx, int kind, ID3D11DepthStencilView* dsv) {
        return m_foliageCull.BeforeDraw(m_real, ctx, kind, dsv);
    }
    void AfterFoliageDraw(ID3D11DeviceContext* ctx) { m_foliageCull.AfterDraw(ctx); }
    bool NoteDynamicShadowsDraw(ID3D11DeviceContext* realImmediate) {
        return m_ownTankSSS.NoteDynamicShadowsDraw(m_real, realImmediate);
    }
    void FlushOwnTankSSS(ID3D11DeviceContext* realImmediate) { m_ownTankSSS.Flush(realImmediate); }
    void NoteRenderTargets(UINT count, ID3D11RenderTargetView* const* views) {
        m_aimProbe.NoteRenderTargets(count, views);
        m_ownTankSSS.NoteRenderTargets(count, views);
    }
    void ReleaseBorrowedTargets() {
        m_aimProbe.ReleaseBorrowedTargets();
        m_ownTankSSS.ReleaseBorrowedTargets();
        m_foliageCull.ReleaseBorrowedTargets();
        m_ssrV34.ReleaseBorrowedTargets();
    }
    bool IsDynShadowAtlasSrv(ID3D11ShaderResourceView* srv) const {
        const LONG n = __atomic_load_n(&m_dynAtlasSrvCount, __ATOMIC_ACQUIRE);
        if (!srv || n == 0) {
            return false;
        }
        for (LONG i = 0; i < n; ++i) {
            if (__atomic_load_n(&m_dynAtlasSrvs[i], __ATOMIC_RELAXED) == srv) {
                return true;
            }
        }
        return false;
    }
    void RecordDynShadowAtlasSrv(ID3D11ShaderResourceView* srv) {
        if (!srv) {
            return;
        }
        AcquireSRWLockExclusive(&m_frontCullLock);
        const LONG n = m_dynAtlasSrvCount;
        LONG emptySlot = -1;
        for (LONG i = 0; i < n; ++i) {
            ID3D11ShaderResourceView* cur = m_dynAtlasSrvs[i];
            if (cur == srv) {
                ReleaseSRWLockExclusive(&m_frontCullLock);
                return;
            }
            if (!cur && emptySlot < 0) {
                emptySlot = i;
            }
        }
        if (emptySlot >= 0) {
            InterlockedExchangePointer(reinterpret_cast<PVOID volatile*>(&m_dynAtlasSrvs[emptySlot]), srv);
        } else if (n < kMaxDynAtlasSrvs) {
            InterlockedExchangePointer(reinterpret_cast<PVOID volatile*>(&m_dynAtlasSrvs[n]), srv);
            InterlockedExchange(&m_dynAtlasSrvCount, n + 1);
        }
        ReleaseSRWLockExclusive(&m_frontCullLock);
    }
    void ForgetDynShadowAtlasSrv(ID3D11ShaderResourceView* srv) {
        if (!srv) {
            return;
        }
        const LONG n = __atomic_load_n(&m_dynAtlasSrvCount, __ATOMIC_ACQUIRE);
        for (LONG i = 0; i < n; ++i) {
            if (__atomic_load_n(&m_dynAtlasSrvs[i], __ATOMIC_RELAXED) == srv) {
                AcquireSRWLockExclusive(&m_frontCullLock);
                for (LONG j = 0; j < m_dynAtlasSrvCount; ++j) {
                    if (m_dynAtlasSrvs[j] == srv) {
                        InterlockedExchangePointer(reinterpret_cast<PVOID volatile*>(&m_dynAtlasSrvs[j]), nullptr);
                    }
                }
                ReleaseSRWLockExclusive(&m_frontCullLock);
                return;
            }
        }
    }
    fast_taa::Stage TaaStage(ID3D11PixelShader* ps) const {
        const LONG n = __atomic_load_n(&m_taaPsCount, __ATOMIC_ACQUIRE);  // published after its slot is written
        if (!ps || n == 0) return fast_taa::Stage::None;
        for (LONG i = 0; i < n; ++i) {
            if (m_taaPs[i] == ps) {
                return m_taaPsStage[i];
            }
        }
        return fast_taa::Stage::None;
    }
    // Before GPU work that is not a TAA pass (constant-buffer maps are fine: the game makes some between #9 and #1).
    void FlushTaa(ID3D11DeviceContext* ctx) { m_fastTaa.Flush(ctx); }
    // Before GPU work that is not a draw.
    void FlushPasses(ID3D11DeviceContext* ctx) {
        m_fastTaa.Flush(ctx);
        m_gradingCopy.Flush(ctx);
    }
    grading_copy::Pass& GradingCopy() { return m_gradingCopy; }
    // The game has a way past this proxy: it can use textures unseen.
    void StopLeavingOut() {
        m_emptyPasses.Disable();
        m_gradingCopy.Disable();
        m_waterSkip.Disable();
        m_depthRedo.Disable();
        m_skyLight.Disable();
        m_unreadCopy.Disable();
        m_sceneryShadow.Disable();
        m_repeatedUploads.Disable();
    }
    empty_pass::Skipper& EmptyPasses() { return m_emptyPasses; }
    water_skip::Pass& WaterSkip() { return m_waterSkip; }
    depth_redo::Pass& DepthRedo() { return m_depthRedo; }
    sky_light::Pass& SkyLight() { return m_skyLight; }
    shading_upscale::Pass& ShadingUpscale() { return m_shadingUpscale; }
    unread_copy::Pass& UnreadCopy() { return m_unreadCopy; }
    scenery_shadow::Pass& SceneryShadow() { return m_sceneryShadow; }
    RepeatedUploads& Uploads() { return m_repeatedUploads; }
    // The game copies into a resource or updates it, on the immediate context.
    void ResourceWritten(ID3D11Resource* resource) {
        m_emptyPasses.Written(resource);
        m_depthRedo.Written(resource);
        m_skyLight.Written(resource);
        m_sceneryShadow.Written(resource);
    }
    bool BeforeTaaDraw(ID3D11DeviceContext* ctx, fast_taa::Stage stage) { return m_fastTaa.BeforeDraw(m_real, ctx, stage); }
    void AfterTaaDraw(ID3D11DeviceContext* ctx, fast_taa::Stage stage) { m_fastTaa.AfterDraw(ctx, stage); }
    ssr_v34::Stage SsrStage(ID3D11PixelShader* ps) const {
        const LONG n = __atomic_load_n(&m_ssrPsCount, __ATOMIC_ACQUIRE);
        if (!ps || n == 0) return ssr_v34::Stage::None;
        for (LONG i = 0; i < n; ++i) {
            if (m_ssrPs[i] == ps) {
                return m_ssrPsStage[i];
            }
        }
        return ssr_v34::Stage::None;
    }
    bool BeforeSsrDraw(ID3D11DeviceContext* ctx, ssr_v34::Stage stage) { return m_ssrV34.BeforeDraw(m_real, ctx, stage, m_waterSkip.Hidden()); }
    // Our reflection filters stood in for a draw: they wrote these two.
    void SsrDrawLeftOut(ID3D11DeviceContext* ctx) {
        EmptyPasses().DrawLeftOut(ctx);
        EmptyPasses().Written(m_ssrV34.SsrTarget());
        EmptyPasses().Written(m_ssrV34.WaterTarget());
    }
    void AfterSsrDraw(ID3D11DeviceContext* ctx, ssr_v34::Stage stage) { m_ssrV34.AfterDraw(ctx, stage); }
    // Sets *notLit once the bound target is known not to be the water's: one look per target, not per draw.
    void ObserveSsrLitTarget(ID3D11DeviceContext* ctx, bool* notLit) {
        if (*notLit || !m_ssrV34.NeedsLitCapture()) return;
        ID3D11RenderTargetView* rtv = nullptr;
        ctx->OMGetRenderTargets(1, &rtv, nullptr);
        *notLit = !rtv || !m_ssrV34.ObserveLitTarget(ctx, rtv);
        if (rtv) rtv->Release();
    }
    bool IsGradingPS(ID3D11PixelShader* ps) const {
        const LONG n = __atomic_load_n(&m_gradingPsCount, __ATOMIC_ACQUIRE);  // published after its slot is written
        if (!ps || n == 0) return false;
        for (LONG i = 0; i < n; ++i) {
            if (m_gradingPs[i] == ps) {
                return true;
            }
        }
        return false;
    }
    bool IsPerViewCbFast(ID3D11Resource* res, bool* outOverflow) const {
        const LONG n = __atomic_load_n(&m_perViewCbCacheCount, __ATOMIC_ACQUIRE);
        if (n >= kMaxPerViewCbs) {
            *outOverflow = true;
            return false;
        }
        *outOverflow = false;
        for (LONG i = 0; i < n; ++i) {
            if (m_perViewCbCache[i] == res) {
                return true;
            }
        }
        return false;
    }
    // Shared with every notifier: a view can outlive the device wrapper, which clears dev.
    struct DsvEvictLink {
        volatile LONG ref = 1;
        SRWLOCK lock = SRWLOCK_INIT;
        ProxyDevice* dev = nullptr;
        void Release() {
            if (InterlockedDecrement(&ref) == 0) delete this;
        }
    };
    void RecordShadowDsvFast(ID3D11DepthStencilView* dsv, const ShadowAtlasTag& tag) {
        if (!dsv || (tag.scale <= 1 && tag.upgradedFormat == 0)) {
            return;
        }
        // Weak destroy-notifier attached to the DSV via SetPrivateDataInterface
        // evicts its slot when the game releases the DSV (prevents heap-reuse ABA
        // without holding a strong reference that could block ResizeBuffers).
        class DsvEvictNotifier final : public IUnknown {
        public:
            DsvEvictNotifier(DsvEvictLink* link, ID3D11DepthStencilView* target)
                : m_ref(1), m_link(link), m_target(target) {
                InterlockedIncrement(&link->ref);
            }
            HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void** ppv) override {
                if (!ppv) return E_POINTER;
                if (riid == IID_IUnknown) {
                    *ppv = static_cast<IUnknown*>(this);
                    AddRef();
                    return S_OK;
                }
                *ppv = nullptr;
                return E_NOINTERFACE;
            }
            ULONG STDMETHODCALLTYPE AddRef() override { return InterlockedIncrement(&m_ref); }
            ULONG STDMETHODCALLTYPE Release() override {
                ULONG r = InterlockedDecrement(&m_ref);
                if (r == 0) {
                    AcquireSRWLockExclusive(&m_link->lock);
                    if (m_link->dev) m_link->dev->EvictShadowDsvFast(m_target);
                    ReleaseSRWLockExclusive(&m_link->lock);
                    m_link->Release();
                    delete this;
                }
                return r;
            }
        private:
            volatile LONG m_ref;
            DsvEvictLink* m_link;
            ID3D11DepthStencilView* m_target;
        };
        static const GUID kGuidDsvEvict = {
            0x71c9c53a, 0x9b42, 0x4f78, {0x8e, 0x2c, 0x3b, 0x15, 0x67, 0xd4, 0x9a, 0x02}
        };
        AcquireSRWLockExclusive(&m_frontCullLock);
        LONG n = m_shadowDsvFastCount;
        if (n > kShadowDsvFastCap) n = kShadowDsvFastCap;
        LONG slot = -1;
        for (LONG i = 0; i < n; ++i) {
            if (m_shadowDsvFast[i].dsv == dsv) {
                m_shadowDsvFast[i].tag = tag;
                ReleaseSRWLockExclusive(&m_frontCullLock);
                return;
            }
            if (m_shadowDsvFast[i].dsv == nullptr && slot < 0) {
                slot = i;
            }
        }
        if (slot >= 0) {
            const LONG s0 = m_shadowDsvFast[slot].seq;
            __atomic_store_n(&m_shadowDsvFast[slot].seq, s0 + 1, __ATOMIC_RELEASE);
            m_shadowDsvFast[slot].tag = tag;
            __atomic_store_n(&m_shadowDsvFast[slot].dsv, dsv, __ATOMIC_RELAXED);
            __atomic_store_n(&m_shadowDsvFast[slot].seq, s0 + 2, __ATOMIC_RELEASE);
        } else if (n < kShadowDsvFastCap) {
            m_shadowDsvFast[n].seq = 0;
            m_shadowDsvFast[n].tag = tag;
            __atomic_store_n(&m_shadowDsvFast[n].dsv, dsv, __ATOMIC_RELAXED);
            __atomic_store_n(&m_shadowDsvFastCount, n + 1, __ATOMIC_RELEASE);
        } else {
            __atomic_store_n(&m_shadowDsvFastOverflow, 1, __ATOMIC_RELEASE);
        }
        ReleaseSRWLockExclusive(&m_frontCullLock);
        auto* notifier = new (std::nothrow) DsvEvictNotifier(m_dsvEvictLink, dsv);
        if (notifier) {
            dsv->SetPrivateDataInterface(kGuidDsvEvict, notifier);
            notifier->Release();
        }
    }
    void EvictShadowDsvFast(ID3D11DepthStencilView* dsv) {
        if (!dsv) return;
        AcquireSRWLockExclusive(&m_frontCullLock);
        LONG n = m_shadowDsvFastCount;
        if (n > kShadowDsvFastCap) n = kShadowDsvFastCap;
        for (LONG i = 0; i < n; ++i) {
            if (m_shadowDsvFast[i].dsv == dsv) {
                const LONG s0 = m_shadowDsvFast[i].seq;
                __atomic_store_n(&m_shadowDsvFast[i].seq, s0 + 1, __ATOMIC_RELEASE);
                __atomic_store_n(&m_shadowDsvFast[i].dsv, nullptr, __ATOMIC_RELAXED);
                __atomic_store_n(&m_shadowDsvFast[i].seq, s0 + 2, __ATOMIC_RELEASE);
            }
        }
        ReleaseSRWLockExclusive(&m_frontCullLock);
    }
    bool QueryShadowTagFast(ID3D11DepthStencilView* dsv, ShadowAtlasTag* outTag) const {
        if (!dsv || !outTag) {
            return false;
        }
        LONG n = __atomic_load_n(&m_shadowDsvFastCount, __ATOMIC_ACQUIRE);
        if (n > kShadowDsvFastCap) n = kShadowDsvFastCap;
        bool torn = false;
        for (LONG i = 0; i < n; ++i) {
            const LONG s1 = __atomic_load_n(&m_shadowDsvFast[i].seq, __ATOMIC_ACQUIRE);
            if (s1 & 1) {
                torn = true;
                continue;
            }
            ID3D11DepthStencilView* cached = __atomic_load_n(&m_shadowDsvFast[i].dsv, __ATOMIC_RELAXED);
            if (cached == dsv) {
                const ShadowAtlasTag tag = m_shadowDsvFast[i].tag;
                const LONG s2 = __atomic_load_n(&m_shadowDsvFast[i].seq, __ATOMIC_ACQUIRE);
                if (s1 == s2) {
                    *outTag = tag;
                    return true;
                }
                torn = true;
            }
        }
        if (torn || __atomic_load_n(&m_shadowDsvFastOverflow, __ATOMIC_ACQUIRE) != 0) {
            return QueryShadowTag(dsv, outTag);
        }
        return false;
    }
    ID3D11RenderTargetView* BeforeGrading(ID3D11DeviceContext* ctx) { return m_cinema.BeforeGrading(m_real, ctx); }
    bool CinemaActive() const { return m_cinema.Active(); }
    void AfterGrading(ID3D11DeviceContext* ctx, ID3D11RenderTargetView* original) { m_cinema.AfterGrading(ctx, original); }

    // IUnknown (3 methods)
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void** ppvObject) override;
    ULONG STDMETHODCALLTYPE AddRef() override;
    ULONG STDMETHODCALLTYPE Release() override;

    // ID3D11Device (40 methods; 43 total with IUnknown)
    HRESULT STDMETHODCALLTYPE CreateBuffer(
        const D3D11_BUFFER_DESC* pDesc,
        const D3D11_SUBRESOURCE_DATA* pInitialData,
        ID3D11Buffer** ppBuffer) override;

    HRESULT STDMETHODCALLTYPE CreateTexture1D(
        const D3D11_TEXTURE1D_DESC* pDesc,
        const D3D11_SUBRESOURCE_DATA* pInitialData,
        ID3D11Texture1D** ppTexture1D) override;

    HRESULT STDMETHODCALLTYPE CreateTexture2D(
        const D3D11_TEXTURE2D_DESC* pDesc,
        const D3D11_SUBRESOURCE_DATA* pInitialData,
        ID3D11Texture2D** ppTexture2D) override;

    HRESULT STDMETHODCALLTYPE CreateTexture3D(
        const D3D11_TEXTURE3D_DESC* pDesc,
        const D3D11_SUBRESOURCE_DATA* pInitialData,
        ID3D11Texture3D** ppTexture3D) override;

    HRESULT STDMETHODCALLTYPE CreateShaderResourceView(
        ID3D11Resource* pResource,
        const D3D11_SHADER_RESOURCE_VIEW_DESC* pDesc,
        ID3D11ShaderResourceView** ppSRView) override;

    HRESULT STDMETHODCALLTYPE CreateUnorderedAccessView(
        ID3D11Resource* pResource,
        const D3D11_UNORDERED_ACCESS_VIEW_DESC* pDesc,
        ID3D11UnorderedAccessView** ppUAView) override;

    HRESULT STDMETHODCALLTYPE CreateRenderTargetView(
        ID3D11Resource* pResource,
        const D3D11_RENDER_TARGET_VIEW_DESC* pDesc,
        ID3D11RenderTargetView** ppRTView) override;

    HRESULT STDMETHODCALLTYPE CreateDepthStencilView(
        ID3D11Resource* pResource,
        const D3D11_DEPTH_STENCIL_VIEW_DESC* pDesc,
        ID3D11DepthStencilView** ppDepthStencilView) override;

    HRESULT STDMETHODCALLTYPE CreateInputLayout(
        const D3D11_INPUT_ELEMENT_DESC* pInputElementDescs,
        UINT NumElements,
        const void* pShaderBytecodeWithInputSignature,
        SIZE_T BytecodeLength,
        ID3D11InputLayout** ppInputLayout) override;

    HRESULT STDMETHODCALLTYPE CreateVertexShader(
        const void* pShaderBytecode,
        SIZE_T BytecodeLength,
        ID3D11ClassLinkage* pClassLinkage,
        ID3D11VertexShader** ppVertexShader) override;

    HRESULT STDMETHODCALLTYPE CreateGeometryShader(
        const void* pShaderBytecode,
        SIZE_T BytecodeLength,
        ID3D11ClassLinkage* pClassLinkage,
        ID3D11GeometryShader** ppGeometryShader) override;

    HRESULT STDMETHODCALLTYPE CreateGeometryShaderWithStreamOutput(
        const void* pShaderBytecode,
        SIZE_T BytecodeLength,
        const D3D11_SO_DECLARATION_ENTRY* pSODeclaration,
        UINT NumEntries,
        const UINT* pBufferStrides,
        UINT NumStrides,
        UINT RasterizedStream,
        ID3D11ClassLinkage* pClassLinkage,
        ID3D11GeometryShader** ppGeometryShader) override;

    HRESULT STDMETHODCALLTYPE CreatePixelShader(
        const void* pShaderBytecode,
        SIZE_T BytecodeLength,
        ID3D11ClassLinkage* pClassLinkage,
        ID3D11PixelShader** ppPixelShader) override;

    HRESULT STDMETHODCALLTYPE CreateHullShader(
        const void* pShaderBytecode,
        SIZE_T BytecodeLength,
        ID3D11ClassLinkage* pClassLinkage,
        ID3D11HullShader** ppHullShader) override;

    HRESULT STDMETHODCALLTYPE CreateDomainShader(
        const void* pShaderBytecode,
        SIZE_T BytecodeLength,
        ID3D11ClassLinkage* pClassLinkage,
        ID3D11DomainShader** ppDomainShader) override;

    HRESULT STDMETHODCALLTYPE CreateComputeShader(
        const void* pShaderBytecode,
        SIZE_T BytecodeLength,
        ID3D11ClassLinkage* pClassLinkage,
        ID3D11ComputeShader** ppComputeShader) override;

    HRESULT STDMETHODCALLTYPE CreateClassLinkage(
        ID3D11ClassLinkage** ppLinkage) override;

    HRESULT STDMETHODCALLTYPE CreateBlendState(
        const D3D11_BLEND_DESC* pBlendStateDesc,
        ID3D11BlendState** ppBlendState) override;

    HRESULT STDMETHODCALLTYPE CreateDepthStencilState(
        const D3D11_DEPTH_STENCIL_DESC* pDepthStencilDesc,
        ID3D11DepthStencilState** ppDepthStencilState) override;

    HRESULT STDMETHODCALLTYPE CreateRasterizerState(
        const D3D11_RASTERIZER_DESC* pRasterizerDesc,
        ID3D11RasterizerState** ppRasterizerState) override;

    HRESULT STDMETHODCALLTYPE CreateSamplerState(
        const D3D11_SAMPLER_DESC* pSamplerDesc,
        ID3D11SamplerState** ppSamplerState) override;

    HRESULT STDMETHODCALLTYPE CreateQuery(
        const D3D11_QUERY_DESC* pQueryDesc,
        ID3D11Query** ppQuery) override;

    HRESULT STDMETHODCALLTYPE CreatePredicate(
        const D3D11_QUERY_DESC* pPredicateDesc,
        ID3D11Predicate** ppPredicate) override;

    HRESULT STDMETHODCALLTYPE CreateCounter(
        const D3D11_COUNTER_DESC* pCounterDesc,
        ID3D11Counter** ppCounter) override;

    HRESULT STDMETHODCALLTYPE CreateDeferredContext(
        UINT ContextFlags,
        ID3D11DeviceContext** ppDeferredContext) override;

    HRESULT STDMETHODCALLTYPE OpenSharedResource(
        HANDLE hResource,
        REFIID ReturnedInterface,
        void** ppResource) override;

    HRESULT STDMETHODCALLTYPE CheckFormatSupport(
        DXGI_FORMAT Format,
        UINT* pFormatSupport) override;

    HRESULT STDMETHODCALLTYPE CheckMultisampleQualityLevels(
        DXGI_FORMAT Format,
        UINT SampleCount,
        UINT* pNumQualityLevels) override;

    void STDMETHODCALLTYPE CheckCounterInfo(
        D3D11_COUNTER_INFO* pCounterInfo) override;

    HRESULT STDMETHODCALLTYPE CheckCounter(
        const D3D11_COUNTER_DESC* pDesc,
        D3D11_COUNTER_TYPE* pType,
        UINT* pActiveCounters,
        LPSTR szName,
        UINT* pNameLength,
        LPSTR szUnits,
        UINT* pUnitsLength,
        LPSTR szDescription,
        UINT* pDescriptionLength) override;

    HRESULT STDMETHODCALLTYPE CheckFeatureSupport(
        D3D11_FEATURE Feature,
        void* pFeatureSupportData,
        UINT FeatureSupportDataSize) override;

    HRESULT STDMETHODCALLTYPE GetPrivateData(
        REFGUID guid,
        UINT* pDataSize,
        void* pData) override;

    HRESULT STDMETHODCALLTYPE SetPrivateData(
        REFGUID guid,
        UINT DataSize,
        const void* pData) override;

    HRESULT STDMETHODCALLTYPE SetPrivateDataInterface(
        REFGUID guid,
        const IUnknown* pData) override;

    D3D_FEATURE_LEVEL STDMETHODCALLTYPE GetFeatureLevel() override;
    UINT STDMETHODCALLTYPE GetCreationFlags() override;
    HRESULT STDMETHODCALLTYPE GetDeviceRemovedReason() override;

    void STDMETHODCALLTYPE GetImmediateContext(
        ID3D11DeviceContext** ppImmediateContext) override;

    HRESULT STDMETHODCALLTYPE SetExceptionMode(UINT RaiseFlags) override;
    UINT STDMETHODCALLTYPE GetExceptionMode() override;

private:
    struct CachedRS {
        D3D11_RASTERIZER_DESC key;
        ID3D11RasterizerState* state;
    };

    volatile LONG m_refCount;
    ID3D11Device* m_real;
    ProxyDXGIDevice* m_dxgiDev;
    ProxyContext* m_immCtx;
    volatile LONG m_loggedDxgiQI;
    volatile LONG m_loggedPerViewCbCount;

    SRWLOCK m_rsLock;
    CachedRS* m_rsCache;
    size_t m_rsCacheCount;
    size_t m_rsCacheCap;

    // Vertex shaders matching ProxyConfig::frontCullVs. Each holds a reference so
    // a pointer can never be reused by another shader; append-only.
    static constexpr LONG kMaxFrontCullVs = 64;
    SRWLOCK m_frontCullLock;
    volatile LONG m_frontCullVsCount;
    ID3D11VertexShader* m_frontCullVs[kMaxFrontCullVs];
    bool m_frontCullZoomOnly[kMaxFrontCullVs];  // from ZoomFrontCullCasterVS

    // The game's colour grading pixel shaders: the cinema filter draws after them. Same rules as above.
    static constexpr LONG kMaxGradingPs = 32;
    volatile LONG m_gradingPsCount;
    ID3D11PixelShader* m_gradingPs[kMaxGradingPs];
    // anti_aliasing/taa #9, #1 and #10 (.10 and .11 effects): Fast TAA replaces them.
    static constexpr LONG kMaxTaaPs = 12;
    volatile LONG m_taaPsCount;
    ID3D11PixelShader* m_taaPs[kMaxTaaPs];
    fast_taa::Stage m_taaPsStage[kMaxTaaPs];
    static constexpr LONG kMaxSsrPs = 32;
    volatile LONG m_ssrPsCount;
    ID3D11PixelShader* m_ssrPs[kMaxSsrPs];
    ssr_v34::Stage m_ssrPsStage[kMaxSsrPs];
    // The depth pyramid's mip builder: the sniper focus reduces the view right after it.
    // The .10 and .11 effects may each create an object from identical bytecode.
    static constexpr LONG kMaxDepthPyramidPs = 8;
    volatile LONG m_depthPyramidPsCount;
    ID3D11PixelShader* m_depthPyramidPs[kMaxDepthPyramidPs];
    sniper_focus::AimProbe m_aimProbe;
    // SpeedTree leaf vertex shaders for the foliage cull (foliage_cull::VsKind). Same rules as above.
    static constexpr LONG kMaxFoliageVs = 16;
    volatile LONG m_foliageVsCount;
    ID3D11VertexShader* m_foliageVs[kMaxFoliageVs];
    int m_foliageVsKind[kMaxFoliageVs];
    foliage_cull::Pass m_foliageCull;
    static constexpr LONG kMaxPerViewCbs = 32;
    volatile LONG m_perViewCbCacheCount;
    ID3D11Resource* m_perViewCbCache[kMaxPerViewCbs];
    static constexpr LONG kShadowDsvFastCap = 16;
    struct ShadowDsvFastEntry {
        volatile LONG seq;
        ID3D11DepthStencilView* volatile dsv;
        ShadowAtlasTag tag;
    };
    DsvEvictLink* m_dsvEvictLink = new DsvEvictLink;
    volatile LONG m_shadowDsvFastCount;
    volatile LONG m_shadowDsvFastOverflow;
    ShadowDsvFastEntry m_shadowDsvFast[kShadowDsvFastCap];
    static constexpr LONG kMaxDynAtlasSrvs = 16;
    volatile LONG m_dynAtlasSrvCount;
    ID3D11ShaderResourceView* volatile m_dynAtlasSrvs[kMaxDynAtlasSrvs];
    own_tank_sss::Pass m_ownTankSSS;
    cinema::Filter m_cinema;
    fast_taa::Pass m_fastTaa;
    empty_pass::Skipper m_emptyPasses;
    grading_copy::Pass m_gradingCopy;
    water_skip::Pass m_waterSkip;
    depth_redo::Pass m_depthRedo;
    sky_light::Pass m_skyLight;
    shading_upscale::Pass m_shadingUpscale;
    unread_copy::Pass m_unreadCopy;
    scenery_shadow::Pass m_sceneryShadow;
    RepeatedUploads m_repeatedUploads;
    ssr_v34::Pass m_ssrV34;
};

class ProxyDXGIDevice final : public IDXGIDevice1 {
public:
    ProxyDXGIDevice(ProxyDevice* device, IDXGIDevice* realDxgi, IDXGIDevice1* realDxgi1);
    ~ProxyDXGIDevice();

    ProxyDXGIDevice(const ProxyDXGIDevice&) = delete;
    ProxyDXGIDevice& operator=(const ProxyDXGIDevice&) = delete;

    bool HasDxgi1() const { return m_realDxgi1 != nullptr; }

    // IUnknown (3 methods)
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void** ppvObject) override;
    ULONG STDMETHODCALLTYPE AddRef() override;
    ULONG STDMETHODCALLTYPE Release() override;

    // IDXGIObject (4 methods)
    HRESULT STDMETHODCALLTYPE SetPrivateData(REFGUID guid, UINT data_size, const void* data) override;
    HRESULT STDMETHODCALLTYPE SetPrivateDataInterface(REFGUID guid, const IUnknown* object) override;
    HRESULT STDMETHODCALLTYPE GetPrivateData(REFGUID guid, UINT* data_size, void* data) override;
    HRESULT STDMETHODCALLTYPE GetParent(REFIID riid, void** parent) override;

    // IDXGIDevice (5 methods)
    HRESULT STDMETHODCALLTYPE GetAdapter(IDXGIAdapter** adapter) override;
    HRESULT STDMETHODCALLTYPE CreateSurface(
        const DXGI_SURFACE_DESC* desc,
        UINT surface_count,
        DXGI_USAGE usage,
        const DXGI_SHARED_RESOURCE* shared_resource,
        IDXGISurface** surface) override;
    HRESULT STDMETHODCALLTYPE QueryResourceResidency(
        IUnknown* const* resources,
        DXGI_RESIDENCY* residency,
        UINT resource_count) override;
    HRESULT STDMETHODCALLTYPE SetGPUThreadPriority(INT priority) override;
    HRESULT STDMETHODCALLTYPE GetGPUThreadPriority(INT* priority) override;

    // IDXGIDevice1 (2 methods; 14 total)
    HRESULT STDMETHODCALLTYPE SetMaximumFrameLatency(UINT MaxLatency) override;
    HRESULT STDMETHODCALLTYPE GetMaximumFrameLatency(UINT* pMaxLatency) override;

private:
    ProxyDevice* m_device;
    IDXGIDevice* m_realDxgi;
    IDXGIDevice1* m_realDxgi1;
};

class ProxyContext final : public ID3D11DeviceContext {
public:
    ProxyContext(ProxyDevice* device, ID3D11DeviceContext* realContext, bool isImmediate);
    ~ProxyContext();

    ProxyContext(const ProxyContext&) = delete;
    ProxyContext& operator=(const ProxyContext&) = delete;

    // IUnknown (3 methods)
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void** ppvObject) override;
    ULONG STDMETHODCALLTYPE AddRef() override;
    ULONG STDMETHODCALLTYPE Release() override;

    // ID3D11DeviceChild (4 methods)
    void STDMETHODCALLTYPE GetDevice(ID3D11Device** ppDevice) override;
    HRESULT STDMETHODCALLTYPE GetPrivateData(REFGUID guid, UINT* pDataSize, void* pData) override;
    HRESULT STDMETHODCALLTYPE SetPrivateData(REFGUID guid, UINT DataSize, const void* pData) override;
    HRESULT STDMETHODCALLTYPE SetPrivateDataInterface(REFGUID guid, const IUnknown* pData) override;

    // ID3D11DeviceContext (108 methods; 115 total with IUnknown + ID3D11DeviceChild)
    void STDMETHODCALLTYPE VSSetConstantBuffers(
        UINT StartSlot, UINT NumBuffers, ID3D11Buffer* const* ppConstantBuffers) override;
    void STDMETHODCALLTYPE PSSetShaderResources(
        UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView* const* ppShaderResourceViews) override;
    void STDMETHODCALLTYPE PSSetShader(
        ID3D11PixelShader* pPixelShader, ID3D11ClassInstance* const* ppClassInstances, UINT NumClassInstances) override;
    void STDMETHODCALLTYPE PSSetSamplers(
        UINT StartSlot, UINT NumSamplers, ID3D11SamplerState* const* ppSamplers) override;
    void STDMETHODCALLTYPE VSSetShader(
        ID3D11VertexShader* pVertexShader, ID3D11ClassInstance* const* ppClassInstances, UINT NumClassInstances) override;
    void STDMETHODCALLTYPE DrawIndexed(
        UINT IndexCount, UINT StartIndexLocation, INT BaseVertexLocation) override;
    void STDMETHODCALLTYPE Draw(
        UINT VertexCount, UINT StartVertexLocation) override;
    HRESULT STDMETHODCALLTYPE Map(
        ID3D11Resource* pResource, UINT Subresource, D3D11_MAP MapType, UINT MapFlags, D3D11_MAPPED_SUBRESOURCE* pMappedResource) override;
    void STDMETHODCALLTYPE Unmap(
        ID3D11Resource* pResource, UINT Subresource) override;
    void STDMETHODCALLTYPE PSSetConstantBuffers(
        UINT StartSlot, UINT NumBuffers, ID3D11Buffer* const* ppConstantBuffers) override;
    void STDMETHODCALLTYPE IASetInputLayout(
        ID3D11InputLayout* pInputLayout) override;
    void STDMETHODCALLTYPE IASetVertexBuffers(
        UINT StartSlot, UINT NumBuffers, ID3D11Buffer* const* ppVertexBuffers, const UINT* pStrides, const UINT* pOffsets) override;
    void STDMETHODCALLTYPE IASetIndexBuffer(
        ID3D11Buffer* pIndexBuffer, DXGI_FORMAT Format, UINT Offset) override;
    void STDMETHODCALLTYPE DrawIndexedInstanced(
        UINT IndexCountPerInstance, UINT InstanceCount, UINT StartIndexLocation, INT BaseVertexLocation, UINT StartInstanceLocation) override;
    void STDMETHODCALLTYPE DrawInstanced(
        UINT VertexCountPerInstance, UINT InstanceCount, UINT StartVertexLocation, UINT StartInstanceLocation) override;
    void STDMETHODCALLTYPE GSSetConstantBuffers(
        UINT StartSlot, UINT NumBuffers, ID3D11Buffer* const* ppConstantBuffers) override;
    void STDMETHODCALLTYPE GSSetShader(
        ID3D11GeometryShader* pShader, ID3D11ClassInstance* const* ppClassInstances, UINT NumClassInstances) override;
    void STDMETHODCALLTYPE IASetPrimitiveTopology(
        D3D11_PRIMITIVE_TOPOLOGY Topology) override;
    void STDMETHODCALLTYPE VSSetShaderResources(
        UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView* const* ppShaderResourceViews) override;
    void STDMETHODCALLTYPE VSSetSamplers(
        UINT StartSlot, UINT NumSamplers, ID3D11SamplerState* const* ppSamplers) override;
    void STDMETHODCALLTYPE Begin(
        ID3D11Asynchronous* pAsync) override;
    void STDMETHODCALLTYPE End(
        ID3D11Asynchronous* pAsync) override;
    HRESULT STDMETHODCALLTYPE GetData(
        ID3D11Asynchronous* pAsync, void* pData, UINT DataSize, UINT GetDataFlags) override;
    void STDMETHODCALLTYPE SetPredication(
        ID3D11Predicate* pPredicate, WINBOOL PredicateValue) override;
    void STDMETHODCALLTYPE GSSetShaderResources(
        UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView* const* ppShaderResourceViews) override;
    void STDMETHODCALLTYPE GSSetSamplers(
        UINT StartSlot, UINT NumSamplers, ID3D11SamplerState* const* ppSamplers) override;
    void STDMETHODCALLTYPE OMSetRenderTargets(
        UINT NumViews, ID3D11RenderTargetView* const* ppRenderTargetViews, ID3D11DepthStencilView* pDepthStencilView) override;
    void STDMETHODCALLTYPE OMSetRenderTargetsAndUnorderedAccessViews(
        UINT NumRTVs, ID3D11RenderTargetView* const* ppRenderTargetViews, ID3D11DepthStencilView* pDepthStencilView,
        UINT UAVStartSlot, UINT NumUAVs, ID3D11UnorderedAccessView* const* ppUnorderedAccessViews, const UINT* pUAVInitialCounts) override;
    void STDMETHODCALLTYPE OMSetBlendState(
        ID3D11BlendState* pBlendState, const FLOAT BlendFactor[4], UINT SampleMask) override;
    void STDMETHODCALLTYPE OMSetDepthStencilState(
        ID3D11DepthStencilState* pDepthStencilState, UINT StencilRef) override;
    void STDMETHODCALLTYPE SOSetTargets(
        UINT NumBuffers, ID3D11Buffer* const* ppSOTargets, const UINT* pOffsets) override;
    void STDMETHODCALLTYPE DrawAuto() override;
    void STDMETHODCALLTYPE DrawIndexedInstancedIndirect(
        ID3D11Buffer* pBufferForArgs, UINT AlignedByteOffsetForArgs) override;
    void STDMETHODCALLTYPE DrawInstancedIndirect(
        ID3D11Buffer* pBufferForArgs, UINT AlignedByteOffsetForArgs) override;
    void STDMETHODCALLTYPE Dispatch(
        UINT ThreadGroupCountX, UINT ThreadGroupCountY, UINT ThreadGroupCountZ) override;
    void STDMETHODCALLTYPE DispatchIndirect(
        ID3D11Buffer* pBufferForArgs, UINT AlignedByteOffsetForArgs) override;
    void STDMETHODCALLTYPE RSSetState(
        ID3D11RasterizerState* pRasterizerState) override;
    void STDMETHODCALLTYPE RSSetViewports(
        UINT NumViewports, const D3D11_VIEWPORT* pViewports) override;
    void STDMETHODCALLTYPE RSSetScissorRects(
        UINT NumRects, const D3D11_RECT* pRects) override;
    void STDMETHODCALLTYPE CopySubresourceRegion(
        ID3D11Resource* pDstResource, UINT DstSubresource, UINT DstX, UINT DstY, UINT DstZ,
        ID3D11Resource* pSrcResource, UINT SrcSubresource, const D3D11_BOX* pSrcBox) override;
    void STDMETHODCALLTYPE CopyResource(
        ID3D11Resource* pDstResource, ID3D11Resource* pSrcResource) override;
    void STDMETHODCALLTYPE UpdateSubresource(
        ID3D11Resource* pDstResource, UINT DstSubresource, const D3D11_BOX* pDstBox,
        const void* pSrcData, UINT SrcRowPitch, UINT SrcDepthPitch) override;
    void STDMETHODCALLTYPE CopyStructureCount(
        ID3D11Buffer* pDstBuffer, UINT DstAlignedByteOffset, ID3D11UnorderedAccessView* pSrcView) override;
    void STDMETHODCALLTYPE ClearRenderTargetView(
        ID3D11RenderTargetView* pRenderTargetView, const FLOAT ColorRGBA[4]) override;
    void STDMETHODCALLTYPE ClearUnorderedAccessViewUint(
        ID3D11UnorderedAccessView* pUnorderedAccessView, const UINT Values[4]) override;
    void STDMETHODCALLTYPE ClearUnorderedAccessViewFloat(
        ID3D11UnorderedAccessView* pUnorderedAccessView, const FLOAT Values[4]) override;
    void STDMETHODCALLTYPE ClearDepthStencilView(
        ID3D11DepthStencilView* pDepthStencilView, UINT ClearFlags, FLOAT Depth, UINT8 Stencil) override;
    void STDMETHODCALLTYPE GenerateMips(
        ID3D11ShaderResourceView* pShaderResourceView) override;
    void STDMETHODCALLTYPE SetResourceMinLOD(
        ID3D11Resource* pResource, FLOAT MinLOD) override;
    FLOAT STDMETHODCALLTYPE GetResourceMinLOD(
        ID3D11Resource* pResource) override;
    void STDMETHODCALLTYPE ResolveSubresource(
        ID3D11Resource* pDstResource, UINT DstSubresource,
        ID3D11Resource* pSrcResource, UINT SrcSubresource, DXGI_FORMAT Format) override;
    void STDMETHODCALLTYPE ExecuteCommandList(
        ID3D11CommandList* pCommandList, WINBOOL RestoreContextState) override;
    void STDMETHODCALLTYPE HSSetShaderResources(
        UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView* const* ppShaderResourceViews) override;
    void STDMETHODCALLTYPE HSSetShader(
        ID3D11HullShader* pHullShader, ID3D11ClassInstance* const* ppClassInstances, UINT NumClassInstances) override;
    void STDMETHODCALLTYPE HSSetSamplers(
        UINT StartSlot, UINT NumSamplers, ID3D11SamplerState* const* ppSamplers) override;
    void STDMETHODCALLTYPE HSSetConstantBuffers(
        UINT StartSlot, UINT NumBuffers, ID3D11Buffer* const* ppConstantBuffers) override;
    void STDMETHODCALLTYPE DSSetShaderResources(
        UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView* const* ppShaderResourceViews) override;
    void STDMETHODCALLTYPE DSSetShader(
        ID3D11DomainShader* pDomainShader, ID3D11ClassInstance* const* ppClassInstances, UINT NumClassInstances) override;
    void STDMETHODCALLTYPE DSSetSamplers(
        UINT StartSlot, UINT NumSamplers, ID3D11SamplerState* const* ppSamplers) override;
    void STDMETHODCALLTYPE DSSetConstantBuffers(
        UINT StartSlot, UINT NumBuffers, ID3D11Buffer* const* ppConstantBuffers) override;
    void STDMETHODCALLTYPE CSSetShaderResources(
        UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView* const* ppShaderResourceViews) override;
    void STDMETHODCALLTYPE CSSetUnorderedAccessViews(
        UINT StartSlot, UINT NumUAVs, ID3D11UnorderedAccessView* const* ppUnorderedAccessViews, const UINT* pUAVInitialCounts) override;
    void STDMETHODCALLTYPE CSSetShader(
        ID3D11ComputeShader* pComputeShader, ID3D11ClassInstance* const* ppClassInstances, UINT NumClassInstances) override;
    void STDMETHODCALLTYPE CSSetSamplers(
        UINT StartSlot, UINT NumSamplers, ID3D11SamplerState* const* ppSamplers) override;
    void STDMETHODCALLTYPE CSSetConstantBuffers(
        UINT StartSlot, UINT NumBuffers, ID3D11Buffer* const* ppConstantBuffers) override;
    void STDMETHODCALLTYPE VSGetConstantBuffers(
        UINT StartSlot, UINT NumBuffers, ID3D11Buffer** ppConstantBuffers) override;
    void STDMETHODCALLTYPE PSGetShaderResources(
        UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView** ppShaderResourceViews) override;
    void STDMETHODCALLTYPE PSGetShader(
        ID3D11PixelShader** ppPixelShader, ID3D11ClassInstance** ppClassInstances, UINT* pNumClassInstances) override;
    void STDMETHODCALLTYPE PSGetSamplers(
        UINT StartSlot, UINT NumSamplers, ID3D11SamplerState** ppSamplers) override;
    void STDMETHODCALLTYPE VSGetShader(
        ID3D11VertexShader** ppVertexShader, ID3D11ClassInstance** ppClassInstances, UINT* pNumClassInstances) override;
    void STDMETHODCALLTYPE PSGetConstantBuffers(
        UINT StartSlot, UINT NumBuffers, ID3D11Buffer** ppConstantBuffers) override;
    void STDMETHODCALLTYPE IAGetInputLayout(
        ID3D11InputLayout** ppInputLayout) override;
    void STDMETHODCALLTYPE IAGetVertexBuffers(
        UINT StartSlot, UINT NumBuffers, ID3D11Buffer** ppVertexBuffers, UINT* pStrides, UINT* pOffsets) override;
    void STDMETHODCALLTYPE IAGetIndexBuffer(
        ID3D11Buffer** pIndexBuffer, DXGI_FORMAT* Format, UINT* Offset) override;
    void STDMETHODCALLTYPE GSGetConstantBuffers(
        UINT StartSlot, UINT NumBuffers, ID3D11Buffer** ppConstantBuffers) override;
    void STDMETHODCALLTYPE GSGetShader(
        ID3D11GeometryShader** ppGeometryShader, ID3D11ClassInstance** ppClassInstances, UINT* pNumClassInstances) override;
    void STDMETHODCALLTYPE IAGetPrimitiveTopology(
        D3D11_PRIMITIVE_TOPOLOGY* pTopology) override;
    void STDMETHODCALLTYPE VSGetShaderResources(
        UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView** ppShaderResourceViews) override;
    void STDMETHODCALLTYPE VSGetSamplers(
        UINT StartSlot, UINT NumSamplers, ID3D11SamplerState** ppSamplers) override;
    void STDMETHODCALLTYPE GetPredication(
        ID3D11Predicate** ppPredicate, WINBOOL* pPredicateValue) override;
    void STDMETHODCALLTYPE GSGetShaderResources(
        UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView** ppShaderResourceViews) override;
    void STDMETHODCALLTYPE GSGetSamplers(
        UINT StartSlot, UINT NumSamplers, ID3D11SamplerState** ppSamplers) override;
    void STDMETHODCALLTYPE OMGetRenderTargets(
        UINT NumViews, ID3D11RenderTargetView** ppRenderTargetViews, ID3D11DepthStencilView** ppDepthStencilView) override;
    void STDMETHODCALLTYPE OMGetRenderTargetsAndUnorderedAccessViews(
        UINT NumRTVs, ID3D11RenderTargetView** ppRenderTargetViews, ID3D11DepthStencilView** ppDepthStencilView,
        UINT UAVStartSlot, UINT NumUAVs, ID3D11UnorderedAccessView** ppUnorderedAccessViews) override;
    void STDMETHODCALLTYPE OMGetBlendState(
        ID3D11BlendState** ppBlendState, FLOAT BlendFactor[4], UINT* pSampleMask) override;
    void STDMETHODCALLTYPE OMGetDepthStencilState(
        ID3D11DepthStencilState** ppDepthStencilState, UINT* pStencilRef) override;
    void STDMETHODCALLTYPE SOGetTargets(
        UINT NumBuffers, ID3D11Buffer** ppSOTargets) override;
    void STDMETHODCALLTYPE RSGetState(
        ID3D11RasterizerState** ppRasterizerState) override;
    void STDMETHODCALLTYPE RSGetViewports(
        UINT* pNumViewports, D3D11_VIEWPORT* pViewports) override;
    void STDMETHODCALLTYPE RSGetScissorRects(
        UINT* pNumRects, D3D11_RECT* pRects) override;
    void STDMETHODCALLTYPE HSGetShaderResources(
        UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView** ppShaderResourceViews) override;
    void STDMETHODCALLTYPE HSGetShader(
        ID3D11HullShader** ppHullShader, ID3D11ClassInstance** ppClassInstances, UINT* pNumClassInstances) override;
    void STDMETHODCALLTYPE HSGetSamplers(
        UINT StartSlot, UINT NumSamplers, ID3D11SamplerState** ppSamplers) override;
    void STDMETHODCALLTYPE HSGetConstantBuffers(
        UINT StartSlot, UINT NumBuffers, ID3D11Buffer** ppConstantBuffers) override;
    void STDMETHODCALLTYPE DSGetShaderResources(
        UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView** ppShaderResourceViews) override;
    void STDMETHODCALLTYPE DSGetShader(
        ID3D11DomainShader** ppDomainShader, ID3D11ClassInstance** ppClassInstances, UINT* pNumClassInstances) override;
    void STDMETHODCALLTYPE DSGetSamplers(
        UINT StartSlot, UINT NumSamplers, ID3D11SamplerState** ppSamplers) override;
    void STDMETHODCALLTYPE DSGetConstantBuffers(
        UINT StartSlot, UINT NumBuffers, ID3D11Buffer** ppConstantBuffers) override;
    void STDMETHODCALLTYPE CSGetShaderResources(
        UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView** ppShaderResourceViews) override;
    void STDMETHODCALLTYPE CSGetUnorderedAccessViews(
        UINT StartSlot, UINT NumUAVs, ID3D11UnorderedAccessView** ppUnorderedAccessViews) override;
    void STDMETHODCALLTYPE CSGetShader(
        ID3D11ComputeShader** ppComputeShader, ID3D11ClassInstance** ppClassInstances, UINT* pNumClassInstances) override;
    void STDMETHODCALLTYPE CSGetSamplers(
        UINT StartSlot, UINT NumSamplers, ID3D11SamplerState** ppSamplers) override;
    void STDMETHODCALLTYPE CSGetConstantBuffers(
        UINT StartSlot, UINT NumBuffers, ID3D11Buffer** ppConstantBuffers) override;
    void STDMETHODCALLTYPE ClearState() override;
    void STDMETHODCALLTYPE Flush() override;
    D3D11_DEVICE_CONTEXT_TYPE STDMETHODCALLTYPE GetType() override;
    UINT STDMETHODCALLTYPE GetContextFlags() override;
    HRESULT STDMETHODCALLTYPE FinishCommandList(
        WINBOOL RestoreDeferredContextState, ID3D11CommandList** ppCommandList) override;

private:
    bool UpdateShadowPassState(ID3D11DepthStencilView* pDepthStencilView);
    void ApplyScaledViewports();
    void ApplyScaledScissors();
    void ApplyScaledRS();
    bool BindCasterFill() {
        return (m_inShadowPass && m_frontCull) ? BindCasterFillSlow() : false;
    }
    bool BindCasterFillSlow();
    void ResetTrackedState();

    volatile LONG m_refCount;
    ProxyDevice* m_device;
    ID3D11DeviceContext* m_real;
    bool m_isImmediate;

    uint32_t m_activeShadowScale;
    uint32_t m_activeAtlasWidth;
    uint32_t m_activeAtlasHeight;
    bool m_inShadowPass;
    bool m_activeShadowUpgraded32;
    bool m_frontCull;  // bound VS is a FrontCullCasterVS (or a zoom-only one, faded in)
    int m_fillStep;    // its fill pass push, ProxyDevice::kFillSteps for FrontCullCasterVS
    void UpdateCasterCull(ID3D11VertexShader* vs);
    bool m_gradingBound;  // bound PS is the game's colour grading (immediate context only)
    bool m_pyramidBound;  // bound PS builds the depth pyramid (immediate context only)
    bool m_pyramidPending;  // first pyramid draw of this run not seen yet
    fast_taa::Stage m_taaStage;  // bound PS is a TAA pass (immediate context only)
    ssr_v34::Stage m_ssrStage;  // bound PS is an SSR pass (immediate context only)
    bool m_notLitTarget;  // the bound target was seen and is not the water's (immediate context only)
    bool m_ownTankSSS;  // immediate context && GetProxyConfig().ownTankSSS
    int m_foliageKind;  // bound VS is a leaf VS (foliage_cull::VsKind), immediate context only
    bool FoliageBefore();
    template <class DrawFn> void DrawUnlessEmpty(DrawFn draw);
    uint8_t m_dynAtlasBound;  // bit 0 = PS t1, bit 1 = PS t2 bound to dynamic shadow atlas SRV
    // Own-tank SSS for the current render-target binding: 0 = unchecked, 1 = pending, 2 = rejected.
    uint8_t m_sssState;
    void FlushOwnTankSSS() {
        if (m_sssState) {
            if (m_sssState == 1) {
                m_device->FlushOwnTankSSS(m_real);
            }
            m_sssState = 0;
        }
    }
    ID3D11DepthStencilView* m_lastDsv;
    bool m_lastDsvValid;
    ID3D11VertexShader* m_lastVS;
    bool m_loggedFirstShadowBind;
    uint32_t m_loggedViewportCount;
    UINT m_numViewports;
    D3D11_VIEWPORT m_rawViewports[D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE];
    UINT m_numScissors;
    D3D11_RECT m_rawScissors[D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE];
    struct RsFastEntry {
        ID3D11RasterizerState* stockRS;
        ID3D11RasterizerState* adjRS[2];  // stock-culled, front-culled caster
        // Fill pass by push step (index 0 unused): a zoom fade switches states with no device lookup.
        ID3D11RasterizerState* fillRS[ProxyDevice::kFillSteps + 1];
        uint32_t scale;
        bool upgraded32;
    };
    static constexpr size_t kRsFastCacheSize = 16;
    RsFastEntry m_rsFastCache[kRsFastCacheSize];
    StagingUpload m_upload;
    RsFastEntry* m_activeRS;
    ID3D11RasterizerState* m_rawRS;
    ID3D11Resource* m_mappedPerViewRes;
    void* m_mappedPerViewData;
    uint32_t m_loggedPerViewBiasCount;
    QueryPolls m_queryPolls;
};

void WrapD3D11Device(ID3D11Device** ppDevice, ID3D11DeviceContext** ppImmediateContext);

void LogSlowMaps();

// Every draw of the game goes through here, so the classes that leave work out see what is drawn where.
template <class DrawFn> void ProxyContext::DrawUnlessEmpty(DrawFn draw) {
    if (!m_isImmediate) {
        draw();
        return;
    }
    empty_pass::Skipper& skipper = m_device->EmptyPasses();
    grading_copy::Pass& gradingCopy = m_device->GradingCopy();
    water_skip::Pass& waterSkip = m_device->WaterSkip();
    scenery_shadow::Pass& sceneryShadow = m_device->SceneryShadow();
    if (m_device->UnreadCopy().Skip(m_real)) return;
    gradingCopy.BeforeDraw(m_real, m_device->CinemaActive());
    if (waterSkip.BeginCount(m_real)) {
        draw();
        waterSkip.EndCount(m_real);
    }
    waterSkip.Before(m_real);
    m_device->DepthRedo().Before(m_real, waterSkip);
    if (sceneryShadow.BeginMark(m_real)) {
        draw();
        sceneryShadow.EndMark(m_real);
    }
    sceneryShadow.Before(m_real);
    m_device->SkyLight().Before(m_real);
    m_device->ShadingUpscale().Before(m_real);
    if (skipper.Before(m_real)) draw();
    m_device->ShadingUpscale().After(m_real);
    m_device->SkyLight().After(m_real);
    sceneryShadow.After(m_real);
    skipper.After(m_real);
    m_device->DepthRedo().After(m_real);
    waterSkip.After(m_real);
    gradingCopy.AfterDraw(m_real);
}
