#include "proxy_d3d11.h"
#include "fast_surfaces.h"
#include "config.h"
#include "proxy_shared.h"
#include "shader_override.h"
#include "water_surface.h"

#include <math.h>
#include <string.h>
#include <wchar.h>

// FNV-1a 64 of the creation bytecode, the same id the shader index and FrontCullCasterVS use.
static uint64_t ShaderBytecodeHash(const void* bytecode, SIZE_T length) {
    const uint8_t* p = static_cast<const uint8_t*>(bytecode);
    uint64_t h = 0xcbf29ce484222325ull;
    for (SIZE_T i = 0; i < length; ++i) {
        h ^= p[i];
        h *= 0x100000001b3ull;
    }
    return h;
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateVertexShader(
    const void* pShaderBytecode,
    SIZE_T BytecodeLength,
    ID3D11ClassLinkage* pClassLinkage,
    ID3D11VertexShader** ppVertexShader) {
    HRESULT hr = m_real->CreateVertexShader(pShaderBytecode, BytecodeLength, pClassLinkage, ppVertexShader);
    if (FAILED(hr) || !ppVertexShader || !*ppVertexShader || !pShaderBytecode) {
        return hr;
    }
    const ProxyConfig& cfg = GetProxyConfig();
    if ((cfg.frontCullVsCount == 0 && cfg.zoomCullVsCount == 0 && !cfg.foliageCull && !cfg.losslessGpuOpt) || !cfg.enabled) {
        return hr;
    }
    const uint64_t hash = ShaderBytecodeHash(pShaderBytecode, BytecodeLength);
    if (cfg.losslessGpuOpt) {
        m_waterSkip.RegisterVertexShader(hash, *ppVertexShader);
        m_emptyPasses.RegisterVertexShader(m_real, hash, *ppVertexShader);
    }
    int foliageKind = cfg.foliageCull ? foliage_cull::VsKind(hash) : 0;
    if (foliageKind && shader_override::CardVendor(m_real) == shader_override::kNvidia) {
        foliageKind = 0;  // without its leaf shaders the cull does nothing
        ProxyLog(1, "Foliage cull: off on NVIDIA cards, where it costs more than it saves");
    }
    if (foliageKind) {
        AcquireSRWLockExclusive(&m_frontCullLock);
        const LONG n = m_foliageVsCount;
        if (n < kMaxFoliageVs) {
            (*ppVertexShader)->AddRef();
            m_foliageVs[n] = *ppVertexShader;
            m_foliageVsKind[n] = foliageKind;
            InterlockedExchange(&m_foliageVsCount, n + 1);
        }
        ReleaseSRWLockExclusive(&m_frontCullLock);
        ProxyLog(1, "Foliage cull leaf VS %016llx registered (kind %d, %ld)",
                 static_cast<unsigned long long>(hash), foliageKind, static_cast<long>(n + 1));
        return hr;
    }
    bool listed = false;
    bool zoomOnly = false;
    for (uint32_t i = 0; i < cfg.frontCullVsCount && !listed; ++i) {
        listed = cfg.frontCullVs[i] == hash;
    }
    // The zoom list needs the sniper focus, which drives its fade.
    for (uint32_t i = 0; i < cfg.zoomCullVsCount && !listed && cfg.sniperShadowFocus; ++i) {
        listed = zoomOnly = cfg.zoomCullVs[i] == hash;
    }
    if (!listed) {
        return hr;
    }
    AcquireSRWLockExclusive(&m_frontCullLock);
    const LONG n = m_frontCullVsCount;
    if (n < kMaxFrontCullVs) {
        (*ppVertexShader)->AddRef();
        m_frontCullVs[n] = *ppVertexShader;
        m_frontCullZoomOnly[n] = zoomOnly;
        InterlockedExchange(&m_frontCullVsCount, n + 1);
    }
    ReleaseSRWLockExclusive(&m_frontCullLock);
    ProxyLog(1, "%s caster VS %016llx registered (%ld)", zoomOnly ? "Zoom front-cull" : "Front-cull",
             static_cast<unsigned long long>(hash), static_cast<long>(n + 1));
    return hr;
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateGeometryShader(
    const void* pShaderBytecode,
    SIZE_T BytecodeLength,
    ID3D11ClassLinkage* pClassLinkage,
    ID3D11GeometryShader** ppGeometryShader) {
    return m_real->CreateGeometryShader(pShaderBytecode, BytecodeLength, pClassLinkage, ppGeometryShader);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateGeometryShaderWithStreamOutput(
    const void* pShaderBytecode,
    SIZE_T BytecodeLength,
    const D3D11_SO_DECLARATION_ENTRY* pSODeclaration,
    UINT NumEntries,
    const UINT* pBufferStrides,
    UINT NumStrides,
    UINT RasterizedStream,
    ID3D11ClassLinkage* pClassLinkage,
    ID3D11GeometryShader** ppGeometryShader) {
    return m_real->CreateGeometryShaderWithStreamOutput(
        pShaderBytecode, BytecodeLength, pSODeclaration, NumEntries,
        pBufferStrides, NumStrides, RasterizedStream, pClassLinkage, ppGeometryShader);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreatePixelShader(
    const void* pShaderBytecode,
    SIZE_T BytecodeLength,
    ID3D11ClassLinkage* pClassLinkage,
    ID3D11PixelShader** ppPixelShader) {
    HRESULT hr = m_real->CreatePixelShader(pShaderBytecode, BytecodeLength, pClassLinkage, ppPixelShader);
    if (FAILED(hr) || !ppPixelShader || !*ppPixelShader || !pShaderBytecode || !GetProxyConfig().enabled) {
        return hr;
    }
    const uint64_t hash = ShaderBytecodeHash(pShaderBytecode, BytecodeLength);
    if (GetProxyConfig().losslessGpuOpt) {
        fast_surfaces::Replace(m_real, hash, pShaderBytecode, BytecodeLength, ppPixelShader);  // Fast TAA must still find the smoke's, below
        m_emptyPasses.RegisterShader(m_real, hash, *ppPixelShader);
        m_gradingCopy.RegisterShader(hash, *ppPixelShader);
        m_waterSkip.RegisterPixelShader(hash, *ppPixelShader);
        m_depthRedo.RegisterPixelShader(m_real, hash, *ppPixelShader);
        m_skyLight.RegisterShader(m_real, hash, pShaderBytecode, BytecodeLength, *ppPixelShader);
        m_shadingUpscale.RegisterShader(m_real, hash, *ppPixelShader);
        m_unreadCopy.RegisterShader(m_real, hash, *ppPixelShader);
        m_sceneryShadow.RegisterShader(m_real, hash, *ppPixelShader);
    }
    const fast_taa::Stage taa = fast_taa::IdentifyShader(pShaderBytecode, BytecodeLength);
    if (taa != fast_taa::Stage::None) {
        AcquireSRWLockExclusive(&m_frontCullLock);
        const LONG n = m_taaPsCount;
        if (n < kMaxTaaPs) {
            (*ppPixelShader)->AddRef();
            m_taaPs[n] = *ppPixelShader;
            m_taaPsStage[n] = taa;
            InterlockedExchange(&m_taaPsCount, n + 1);
        }
        ReleaseSRWLockExclusive(&m_frontCullLock);
        ProxyLog(1, "TAA pass %d registered (%ld)", static_cast<int>(taa), static_cast<long>(n + 1));
        return hr;
    }
    const ssr_v34::Stage ssr = ssr_v34::IdentifyShader(pShaderBytecode, BytecodeLength);
    if (ssr != ssr_v34::Stage::None) {
        AcquireSRWLockExclusive(&m_frontCullLock);
        const LONG n = m_ssrPsCount;
        if (n < kMaxSsrPs) {
            (*ppPixelShader)->AddRef();
            m_ssrPs[n] = *ppPixelShader;
            m_ssrPsStage[n] = ssr;
            InterlockedExchange(&m_ssrPsCount, n + 1);
        }
        ReleaseSRWLockExclusive(&m_frontCullLock);
        ProxyLog(1, "SSR pass %d registered (%ld)", static_cast<int>(ssr), static_cast<long>(n + 1));
        return hr;
    }
    if (hash == sniper_focus::kDepthPyramidPs && (GetProxyConfig().sniperShadowFocus || GetProxyConfig().foliageCull)) {
        AcquireSRWLockExclusive(&m_frontCullLock);
        const LONG n = m_depthPyramidPsCount;
        if (n < kMaxDepthPyramidPs) {
            (*ppPixelShader)->AddRef();
            m_depthPyramidPs[n] = *ppPixelShader;
            InterlockedExchange(&m_depthPyramidPsCount, n + 1);
        }
        ReleaseSRWLockExclusive(&m_frontCullLock);
        ProxyLog(1, "Depth pyramid PS registered (%ld)", static_cast<long>(n + 1));
        return hr;
    }
    if (GetProxyConfig().ssrV34 && GetProxyConfig().waterSurface && water_surface::Replace(m_real, hash, ppPixelShader)) {
        return hr;
    }
    if (!cinema::IsGradingShader(hash)) {
        return hr;
    }
    AcquireSRWLockExclusive(&m_frontCullLock);
    const LONG n = m_gradingPsCount;
    if (n < kMaxGradingPs) {
        (*ppPixelShader)->AddRef();
        m_gradingPs[n] = *ppPixelShader;
        InterlockedExchange(&m_gradingPsCount, n + 1);
    }
    ReleaseSRWLockExclusive(&m_frontCullLock);
    ProxyLog(2, "Colour grading PS registered (%ld)", static_cast<long>(n + 1));
    return hr;
}

void STDMETHODCALLTYPE ProxyContext::PSSetShader(
    ID3D11PixelShader* pPixelShader, ID3D11ClassInstance* const* ppClassInstances, UINT NumClassInstances) {
    m_real->PSSetShader(pPixelShader, ppClassInstances, NumClassInstances);
    if (m_isImmediate) m_device->EmptyPasses().BindShader(pPixelShader);
    if (m_isImmediate) m_device->GradingCopy().BindShader(pPixelShader);
    if (m_isImmediate) m_device->WaterSkip().BindShader(pPixelShader);
    if (m_isImmediate) m_device->DepthRedo().BindShader(pPixelShader);
    if (m_isImmediate) m_device->SkyLight().BindShader(pPixelShader);
    if (m_isImmediate) m_device->ShadingUpscale().BindShader(pPixelShader);
    if (m_isImmediate) m_device->UnreadCopy().BindShader(pPixelShader);
    if (m_isImmediate) m_device->SceneryShadow().BindShader(pPixelShader);
    m_gradingBound = m_isImmediate && pPixelShader && m_device->IsGradingPS(pPixelShader);
    const bool pyramid = m_isImmediate && m_device->IsDepthPyramidPS(pPixelShader);
    // Mip 0 is complete when the mip builder first runs: read it once per run of pyramid draws.
    m_pyramidPending = pyramid && (m_pyramidPending || !m_pyramidBound);
    m_pyramidBound = pyramid;
    m_taaStage = m_isImmediate && pPixelShader ? m_device->TaaStage(pPixelShader) : fast_taa::Stage::None;
    m_ssrStage = m_isImmediate && pPixelShader ? m_device->SsrStage(pPixelShader) : ssr_v34::Stage::None;
}

void ProxyContext::FlushOwnTankSSS() {
    if (m_sssState == 1) {
        m_device->FlushOwnTankSSS(m_real);
    }
    m_sssState = 0;
}

void STDMETHODCALLTYPE ProxyContext::DrawIndexed(
    UINT IndexCount, UINT StartIndexLocation, INT BaseVertexLocation) {
    if (m_sssState == 1 && !m_dynAtlasBound) {
        FlushOwnTankSSS();  // the dynamic-shadow run ended on this target
    }
    if (m_taaStage != fast_taa::Stage::None) {
        m_device->GradingCopy().Flush(m_real);
        if (!m_device->BeforeTaaDraw(m_real, m_taaStage)) {
            DrawUnlessEmpty([&] { m_real->DrawIndexed(IndexCount, StartIndexLocation, BaseVertexLocation); });
        } else {
            m_device->EmptyPasses().DrawLeftOut(m_real);
        }
        m_device->AfterTaaDraw(m_real, m_taaStage);
        return;
    }
    if (m_isImmediate) m_device->FlushTaa(m_real);
    if (m_ssrStage != ssr_v34::Stage::None) {
        m_device->GradingCopy().Flush(m_real);
        if (!m_device->BeforeSsrDraw(m_real, m_ssrStage)) {
            DrawUnlessEmpty([&] { m_real->DrawIndexed(IndexCount, StartIndexLocation, BaseVertexLocation); });
        } else {
            m_device->SsrDrawLeftOut(m_real);
        }
        m_device->AfterSsrDraw(m_real, m_ssrStage);
        return;
    }
    if (m_isImmediate && !m_inShadowPass) m_device->ObserveSsrLitTarget(m_real);
    if (BindCasterFill()) {
        m_real->DrawIndexed(IndexCount, StartIndexLocation, BaseVertexLocation);
        ApplyScaledRS();
    }
    auto* original = m_gradingBound ? m_device->BeforeGrading(m_real) : nullptr;
    const bool culled = FoliageBefore();
    DrawUnlessEmpty([&] { m_real->DrawIndexed(IndexCount, StartIndexLocation, BaseVertexLocation); });
    if (culled) {
        m_device->AfterFoliageDraw(m_real);
    }
    if (original) {
        m_device->AfterGrading(m_real, original);
    }
    if (m_pyramidPending) {
        m_pyramidPending = false;
        m_device->AfterDepthPyramid(m_real);
    }
    if (m_dynAtlasBound && !m_inShadowPass && !m_sssState) {
        m_sssState = m_device->NoteDynamicShadowsDraw(m_real) ? 1 : 2;
    }
}

void STDMETHODCALLTYPE ProxyContext::Draw(UINT VertexCount, UINT StartVertexLocation) {
    if (m_sssState == 1 && !m_dynAtlasBound) {
        FlushOwnTankSSS();  // the dynamic-shadow run ended on this target
    }
    if (m_taaStage != fast_taa::Stage::None) {
        m_device->GradingCopy().Flush(m_real);
        if (!m_device->BeforeTaaDraw(m_real, m_taaStage)) {
            DrawUnlessEmpty([&] { m_real->Draw(VertexCount, StartVertexLocation); });
        } else {
            m_device->EmptyPasses().DrawLeftOut(m_real);
        }
        m_device->AfterTaaDraw(m_real, m_taaStage);
        return;
    }
    if (m_isImmediate) m_device->FlushTaa(m_real);
    if (m_ssrStage != ssr_v34::Stage::None) {
        m_device->GradingCopy().Flush(m_real);
        if (!m_device->BeforeSsrDraw(m_real, m_ssrStage)) {
            DrawUnlessEmpty([&] { m_real->Draw(VertexCount, StartVertexLocation); });
        } else {
            m_device->SsrDrawLeftOut(m_real);
        }
        m_device->AfterSsrDraw(m_real, m_ssrStage);
        return;
    }
    if (m_isImmediate && !m_inShadowPass) m_device->ObserveSsrLitTarget(m_real);
    if (BindCasterFill()) {
        m_real->Draw(VertexCount, StartVertexLocation);
        ApplyScaledRS();
    }
    auto* original = m_gradingBound ? m_device->BeforeGrading(m_real) : nullptr;
    DrawUnlessEmpty([&] { m_real->Draw(VertexCount, StartVertexLocation); });
    if (original) {
        m_device->AfterGrading(m_real, original);
    }
    if (m_pyramidPending) {
        m_pyramidPending = false;
        m_device->AfterDepthPyramid(m_real);
    }
    if (m_dynAtlasBound && !m_inShadowPass && !m_sssState) {
        m_sssState = m_device->NoteDynamicShadowsDraw(m_real) ? 1 : 2;
    }
}

