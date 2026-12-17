#include "proxy_d3d11.h"
#include "config.h"
#include "proxy_shared.h"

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
    if (cfg.frontCullVsCount == 0 || !cfg.enabled) {
        return hr;
    }
    const uint64_t hash = ShaderBytecodeHash(pShaderBytecode, BytecodeLength);
    for (uint32_t i = 0; i < cfg.frontCullVsCount; ++i) {
        if (cfg.frontCullVs[i] != hash) {
            continue;
        }
        AcquireSRWLockExclusive(&m_frontCullLock);
        const LONG n = m_frontCullVsCount;
        if (n < kMaxFrontCullVs) {
            (*ppVertexShader)->AddRef();
            m_frontCullVs[n] = *ppVertexShader;
            InterlockedExchange(&m_frontCullVsCount, n + 1);
        }
        ReleaseSRWLockExclusive(&m_frontCullLock);
        ProxyLog(1, "Front-cull caster VS %016llx registered (%ld)", static_cast<unsigned long long>(hash),
                 static_cast<long>(n + 1));
        break;
    }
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
    if (hash == sniper_focus::kDepthPyramidPs && GetProxyConfig().sniperShadowFocus) {
        AcquireSRWLockExclusive(&m_frontCullLock);
        const LONG n = m_depthPyramidPsCount;
        if (n < kMaxDepthPyramidPs) {
            (*ppPixelShader)->AddRef();
            m_depthPyramidPs[n] = *ppPixelShader;
            InterlockedExchange(&m_depthPyramidPsCount, n + 1);
        }
        ReleaseSRWLockExclusive(&m_frontCullLock);
        ProxyLog(1, "Depth pyramid PS registered (%ld, sniper focus)", static_cast<long>(n + 1));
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
    m_gradingBound = m_isImmediate && pPixelShader && m_device->IsGradingPS(pPixelShader);
    const bool pyramid = m_isImmediate && m_device->IsDepthPyramidPS(pPixelShader);
    // Mip 0 is complete when the mip builder first runs: read it once per run of pyramid draws.
    m_pyramidPending = pyramid && (m_pyramidPending || !m_pyramidBound);
    m_pyramidBound = pyramid;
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
    auto* original = m_gradingBound ? m_device->BeforeGrading(m_real) : nullptr;
    m_real->DrawIndexed(IndexCount, StartIndexLocation, BaseVertexLocation);
    if (original) {
        m_device->AfterGrading(m_real, original);
    }
    if (BindCasterFill()) {
        m_real->DrawIndexed(IndexCount, StartIndexLocation, BaseVertexLocation);
        ApplyScaledRS();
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
    auto* original = m_gradingBound ? m_device->BeforeGrading(m_real) : nullptr;
    m_real->Draw(VertexCount, StartVertexLocation);
    if (original) {
        m_device->AfterGrading(m_real, original);
    }
    if (BindCasterFill()) {
        m_real->Draw(VertexCount, StartVertexLocation);
        ApplyScaledRS();
    }
    if (m_pyramidPending) {
        m_pyramidPending = false;
        m_device->AfterDepthPyramid(m_real);
    }
    if (m_dynAtlasBound && !m_inShadowPass && !m_sssState) {
        m_sssState = m_device->NoteDynamicShadowsDraw(m_real) ? 1 : 2;
    }
}

