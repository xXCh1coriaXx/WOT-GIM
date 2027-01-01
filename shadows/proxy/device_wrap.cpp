#include "proxy_d3d11.h"
#include "config.h"
#include "proxy_shared.h"
#include "shader_override.h"

#include <math.h>
#include <string.h>
#include <wchar.h>

// Local GUID definitions so we never need -luuid or -ld3d11.
static const GUID kIID_IUnknown = {
    0x00000000, 0x0000, 0x0000, {0xC0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x46}
};
static const GUID kIID_ID3D11Device = {
    0xdb6f6ddb, 0xac77, 0x4e88, {0x82, 0x53, 0x81, 0x9d, 0xf9, 0xbb, 0xf1, 0x40}
};
static const GUID kIID_IDXGIDevice = {
    0x54ec77fa, 0x1377, 0x44e6, {0x8c, 0x32, 0x88, 0xfd, 0x5f, 0x44, 0xc8, 0x4c}
};
static const GUID kIID_IDXGIDevice1 = {
    0x77db970f, 0x6276, 0x48ba, {0xba, 0x28, 0x07, 0x01, 0x43, 0xb4, 0x39, 0x2c}
};
// ============================================================================
// ProxyDXGIDevice
// ============================================================================

ProxyDXGIDevice::ProxyDXGIDevice(ProxyDevice* device, IDXGIDevice* realDxgi, IDXGIDevice1* realDxgi1)
    : m_device(device),
      m_realDxgi(realDxgi),
      m_realDxgi1(realDxgi1) {
}

ProxyDXGIDevice::~ProxyDXGIDevice() {
    // m_realDxgi1 (when non-null) aliases the same COM reference as m_realDxgi.
    if (m_realDxgi) {
        m_realDxgi->Release();
        m_realDxgi = nullptr;
        m_realDxgi1 = nullptr;
    }
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::QueryInterface(REFIID riid, void** ppvObject) {
    return m_device->QueryInterface(riid, ppvObject);
}

ULONG STDMETHODCALLTYPE ProxyDXGIDevice::AddRef() {
    return m_device->AddRef();
}

ULONG STDMETHODCALLTYPE ProxyDXGIDevice::Release() {
    return m_device->Release();
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::SetPrivateData(REFGUID guid, UINT data_size, const void* data) {
    return m_realDxgi->SetPrivateData(guid, data_size, data);
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::SetPrivateDataInterface(REFGUID guid, const IUnknown* object) {
    return m_realDxgi->SetPrivateDataInterface(guid, object);
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::GetPrivateData(REFGUID guid, UINT* data_size, void* data) {
    return m_realDxgi->GetPrivateData(guid, data_size, data);
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::GetParent(REFIID riid, void** parent) {
    return m_realDxgi->GetParent(riid, parent);
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::GetAdapter(IDXGIAdapter** adapter) {
    return m_realDxgi->GetAdapter(adapter);
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::CreateSurface(
    const DXGI_SURFACE_DESC* desc,
    UINT surface_count,
    DXGI_USAGE usage,
    const DXGI_SHARED_RESOURCE* shared_resource,
    IDXGISurface** surface) {
    return m_realDxgi->CreateSurface(desc, surface_count, usage, shared_resource, surface);
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::QueryResourceResidency(
    IUnknown* const* resources,
    DXGI_RESIDENCY* residency,
    UINT resource_count) {
    return m_realDxgi->QueryResourceResidency(resources, residency, resource_count);
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::SetGPUThreadPriority(INT priority) {
    return m_realDxgi->SetGPUThreadPriority(priority);
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::GetGPUThreadPriority(INT* priority) {
    return m_realDxgi->GetGPUThreadPriority(priority);
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::SetMaximumFrameLatency(UINT MaxLatency) {
    if (!m_realDxgi1) {
        return E_NOINTERFACE;
    }
    return m_realDxgi1->SetMaximumFrameLatency(MaxLatency);
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::GetMaximumFrameLatency(UINT* pMaxLatency) {
    if (!m_realDxgi1) {
        return E_NOINTERFACE;
    }
    return m_realDxgi1->GetMaximumFrameLatency(pMaxLatency);
}

// ============================================================================
// ProxyDevice
// ============================================================================

ProxyDevice::ProxyDevice(ID3D11Device* realDevice, ID3D11DeviceContext* realImmediateContext)
    : m_refCount(1),
      m_real(realDevice),
      m_dxgiDev(nullptr),
      m_immCtx(nullptr),
      m_loggedDxgiQI(0),
      m_loggedPerViewCbCount(0),
      m_rsLock(SRWLOCK_INIT),
      m_rsCache(nullptr),
      m_rsCacheCount(0),
      m_rsCacheCap(0),
      m_frontCullLock(SRWLOCK_INIT),
      m_frontCullVsCount(0),
      m_frontCullVs(),
      m_frontCullZoomOnly(),
      m_gradingPsCount(0),
      m_gradingPs(),
      m_taaPsCount(0),
      m_taaPs(),
      m_taaPsStage(),
      m_ssrPsCount(0),
      m_ssrPs(),
      m_ssrPsStage(),
      m_depthPyramidPsCount(0),
      m_depthPyramidPs(),
      m_perViewCbCacheCount(0),
      m_perViewCbCache(),
      m_shadowDsvFastCount(0),
      m_shadowDsvFastOverflow(0),
      m_shadowDsvFast(),
      m_dynAtlasSrvCount(0),
      m_dynAtlasSrvs() {
    if (m_real) {
        IDXGIDevice1* realDxgi1 = nullptr;
        IDXGIDevice* realDxgi = nullptr;
        if (SUCCEEDED(m_real->QueryInterface(kIID_IDXGIDevice1, reinterpret_cast<void**>(&realDxgi1))) &&
            realDxgi1) {
            realDxgi = static_cast<IDXGIDevice*>(realDxgi1);
        } else if (SUCCEEDED(m_real->QueryInterface(kIID_IDXGIDevice, reinterpret_cast<void**>(&realDxgi))) &&
                   realDxgi) {
            realDxgi1 = nullptr;
        }
        if (realDxgi) {
            m_dxgiDev = new ProxyDXGIDevice(this, realDxgi, realDxgi1);
        }
    }
    m_dsvEvictLink->dev = this;
    // On Intel, RepeatedUploads leaves stale rows (test_proxy --check-copies, UHD Graphics); the cause is not known.
    if (m_real && shader_override::CardVendor(m_real) == shader_override::kIntel) m_repeatedUploads.Disable();
    m_immCtx = new ProxyContext(this, realImmediateContext, true);
    if (GetProxyConfig().enabled) {
        ApplyWotBinaryPatches();
    }
}

ProxyDevice::~ProxyDevice() {
    AcquireSRWLockExclusive(&m_dsvEvictLink->lock);
    m_dsvEvictLink->dev = nullptr;
    ReleaseSRWLockExclusive(&m_dsvEvictLink->lock);
    m_dsvEvictLink->Release();
    for (LONG i = 0; i < m_frontCullVsCount; ++i) {
        m_frontCullVs[i]->Release();
    }
    m_frontCullVsCount = 0;
    m_cinema.Release();
    m_ownTankSSS.Release();
    for (LONG i = 0; i < m_gradingPsCount; ++i) {
        m_gradingPs[i]->Release();
    }
    m_gradingPsCount = 0;
    m_emptyPasses.Release();
    m_gradingCopy.Release();
    m_waterSkip.Release();
    m_depthRedo.Release();
    m_skyLight.Release();
    m_shadingUpscale.Release();
    m_unreadCopy.Release();
    m_sceneryShadow.Release();
    m_trackMud.Release();
    m_trackBlur.Release();
    m_wetAge.Release();
    m_repeatedUploads.Clear();
    m_boneUploads.Release();
    m_fastTaa.Release();
    for (LONG i = 0; i < m_taaPsCount; ++i) {
        m_taaPs[i]->Release();
    }
    m_taaPsCount = 0;
    m_ssrV34.Release();
    for (LONG i = 0; i < m_ssrPsCount; ++i) {
        m_ssrPs[i]->Release();
    }
    m_ssrPsCount = 0;
    m_aimProbe.Release();
    for (LONG i = 0; i < m_depthPyramidPsCount; ++i) {
        m_depthPyramidPs[i]->Release();
    }
    m_depthPyramidPsCount = 0;
    for (LONG i = 0; i < m_perViewCbCacheCount; ++i) {
        m_perViewCbCache[i]->Release();
    }
    m_perViewCbCacheCount = 0;

    if (m_rsCache) {
        for (size_t i = 0; i < m_rsCacheCount; ++i) {
            if (m_rsCache[i].state) {
                m_rsCache[i].state->Release();
            }
        }
        HeapFree(GetProcessHeap(), 0, m_rsCache);
        m_rsCache = nullptr;
        m_rsCacheCount = 0;
        m_rsCacheCap = 0;
    }

    if (m_dxgiDev) {
        delete m_dxgiDev;
        m_dxgiDev = nullptr;
    }

    if (m_immCtx) {
        delete m_immCtx;
        m_immCtx = nullptr;
    }

    if (m_real) {
        m_real->Release();
        m_real = nullptr;
    }
}

ID3D11DeviceContext* ProxyDevice::GetProxyImmediateContextNoAddRef() const {
    return m_immCtx;
}

bool ProxyDevice::StopLeavingOut() {
    m_emptyPasses.Disable();
    m_gradingCopy.Disable();
    m_waterSkip.Disable();
    m_depthRedo.Disable();
    m_skyLight.Disable();
    m_unreadCopy.Disable();
    m_sceneryShadow.Disable();
    m_repeatedUploads.Disable();
    if (m_boneUploads.Disable(m_immCtx ? m_immCtx->Real() : nullptr)) return true;
    ProxyLog(1, "SpreadBoneUploads: refused it to another thread for now, the game's buffers are not put back yet");
    return false;
}

HRESULT STDMETHODCALLTYPE ProxyDevice::QueryInterface(REFIID riid, void** ppvObject) {
    if (!ppvObject) {
        return E_POINTER;
    }
    if (GuidEquals(riid, kIID_IUnknown) || GuidEquals(riid, kIID_ID3D11Device)) {
        AddRef();
        *ppvObject = static_cast<ID3D11Device*>(this);
        return S_OK;
    }
    if (m_dxgiDev && GuidEquals(riid, kIID_IDXGIDevice)) {
        if (InterlockedCompareExchange(&m_loggedDxgiQI, 1, 0) == 0) {
            ProxyLog(1, "Returned ProxyDXGIDevice for IDXGIDevice QI (preserving ProxyDevice symmetry)");
        }
        AddRef();
        *ppvObject = static_cast<IDXGIDevice*>(m_dxgiDev);
        return S_OK;
    }
    if (m_dxgiDev && m_dxgiDev->HasDxgi1() && GuidEquals(riid, kIID_IDXGIDevice1)) {
        if (InterlockedCompareExchange(&m_loggedDxgiQI, 1, 0) == 0) {
            ProxyLog(1, "Returned ProxyDXGIDevice for IDXGIDevice QI (preserving ProxyDevice symmetry)");
        }
        AddRef();
        *ppvObject = static_cast<IDXGIDevice1*>(m_dxgiDev);
        return S_OK;
    }
    if (LogExtendedIfaceRequest(riid) && !StopLeavingOut()) {
        *ppvObject = nullptr;
        return E_NOINTERFACE;
    }
    return m_real->QueryInterface(riid, ppvObject);
}

ULONG STDMETHODCALLTYPE ProxyDevice::AddRef() {
    return static_cast<ULONG>(InterlockedIncrement(&m_refCount));
}

ULONG STDMETHODCALLTYPE ProxyDevice::Release() {
    LONG refs = InterlockedDecrement(&m_refCount);
    if (refs == 0) {
        delete this;
    }
    return static_cast<ULONG>(refs);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateInputLayout(
    const D3D11_INPUT_ELEMENT_DESC* pInputElementDescs,
    UINT NumElements,
    const void* pShaderBytecodeWithInputSignature,
    SIZE_T BytecodeLength,
    ID3D11InputLayout** ppInputLayout) {
    return m_real->CreateInputLayout(
        pInputElementDescs, NumElements, pShaderBytecodeWithInputSignature, BytecodeLength, ppInputLayout);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateHullShader(
    const void* pShaderBytecode,
    SIZE_T BytecodeLength,
    ID3D11ClassLinkage* pClassLinkage,
    ID3D11HullShader** ppHullShader) {
    return m_real->CreateHullShader(pShaderBytecode, BytecodeLength, pClassLinkage, ppHullShader);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateDomainShader(
    const void* pShaderBytecode,
    SIZE_T BytecodeLength,
    ID3D11ClassLinkage* pClassLinkage,
    ID3D11DomainShader** ppDomainShader) {
    return m_real->CreateDomainShader(pShaderBytecode, BytecodeLength, pClassLinkage, ppDomainShader);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateComputeShader(
    const void* pShaderBytecode,
    SIZE_T BytecodeLength,
    ID3D11ClassLinkage* pClassLinkage,
    ID3D11ComputeShader** ppComputeShader) {
    return m_real->CreateComputeShader(pShaderBytecode, BytecodeLength, pClassLinkage, ppComputeShader);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateClassLinkage(ID3D11ClassLinkage** ppLinkage) {
    return m_real->CreateClassLinkage(ppLinkage);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateBlendState(
    const D3D11_BLEND_DESC* pBlendStateDesc,
    ID3D11BlendState** ppBlendState) {
    return m_real->CreateBlendState(pBlendStateDesc, ppBlendState);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateDepthStencilState(
    const D3D11_DEPTH_STENCIL_DESC* pDepthStencilDesc,
    ID3D11DepthStencilState** ppDepthStencilState) {
    return m_real->CreateDepthStencilState(pDepthStencilDesc, ppDepthStencilState);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateRasterizerState(
    const D3D11_RASTERIZER_DESC* pRasterizerDesc,
    ID3D11RasterizerState** ppRasterizerState) {
    return m_real->CreateRasterizerState(pRasterizerDesc, ppRasterizerState);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateSamplerState(
    const D3D11_SAMPLER_DESC* pSamplerDesc,
    ID3D11SamplerState** ppSamplerState) {
    const HRESULT hr = m_real->CreateSamplerState(pSamplerDesc, ppSamplerState);
    if (SUCCEEDED(hr) && ppSamplerState && *ppSamplerState && pSamplerDesc &&
        GetProxyConfig().logLevel >= 1 && pSamplerDesc->ComparisonFunc != 0 &&
        D3D11_DECODE_IS_COMPARISON_FILTER(pSamplerDesc->Filter)) {
        static SRWLOCK lock = SRWLOCK_INIT;
        static D3D11_SAMPLER_DESC seen[8] = {};
        static unsigned count = 0;
        AcquireSRWLockExclusive(&lock);
        if (count < sizeof(seen) / sizeof(seen[0])) {
            unsigned i = 0;
            for (; i < count; ++i) {
                if (memcmp(&seen[i], pSamplerDesc, sizeof(*pSamplerDesc)) == 0) {
                    break;
                }
            }
            if (i == count) {
                seen[count++] = *pSamplerDesc;
                ProxyLog(1, "Comparison sampler %u: Filter=0x%02x ComparisonFunc=%u", count,
                         static_cast<unsigned>(pSamplerDesc->Filter),
                         static_cast<unsigned>(pSamplerDesc->ComparisonFunc));
            }
        }
        ReleaseSRWLockExclusive(&lock);
    }
    return hr;
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateQuery(
    const D3D11_QUERY_DESC* pQueryDesc,
    ID3D11Query** ppQuery) {
    return m_real->CreateQuery(pQueryDesc, ppQuery);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreatePredicate(
    const D3D11_QUERY_DESC* pPredicateDesc,
    ID3D11Predicate** ppPredicate) {
    return m_real->CreatePredicate(pPredicateDesc, ppPredicate);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateCounter(
    const D3D11_COUNTER_DESC* pCounterDesc,
    ID3D11Counter** ppCounter) {
    return m_real->CreateCounter(pCounterDesc, ppCounter);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateDeferredContext(
    UINT ContextFlags,
    ID3D11DeviceContext** ppDeferredContext) {
    ID3D11DeviceContext* realDeferred = nullptr;
    HRESULT hr = m_real->CreateDeferredContext(ContextFlags, ppDeferredContext ? &realDeferred : nullptr);
    if (SUCCEEDED(hr) && ppDeferredContext) {
        if (realDeferred) {
            *ppDeferredContext = new ProxyContext(this, realDeferred, false);
        } else {
            *ppDeferredContext = nullptr;
        }
    }
    return hr;
}

HRESULT STDMETHODCALLTYPE ProxyDevice::OpenSharedResource(
    HANDLE hResource,
    REFIID ReturnedInterface,
    void** ppResource) {
    return m_real->OpenSharedResource(hResource, ReturnedInterface, ppResource);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CheckFormatSupport(
    DXGI_FORMAT Format,
    UINT* pFormatSupport) {
    return m_real->CheckFormatSupport(Format, pFormatSupport);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CheckMultisampleQualityLevels(
    DXGI_FORMAT Format,
    UINT SampleCount,
    UINT* pNumQualityLevels) {
    return m_real->CheckMultisampleQualityLevels(Format, SampleCount, pNumQualityLevels);
}

void STDMETHODCALLTYPE ProxyDevice::CheckCounterInfo(D3D11_COUNTER_INFO* pCounterInfo) {
    m_real->CheckCounterInfo(pCounterInfo);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CheckCounter(
    const D3D11_COUNTER_DESC* pDesc,
    D3D11_COUNTER_TYPE* pType,
    UINT* pActiveCounters,
    LPSTR szName,
    UINT* pNameLength,
    LPSTR szUnits,
    UINT* pUnitsLength,
    LPSTR szDescription,
    UINT* pDescriptionLength) {
    return m_real->CheckCounter(
        pDesc, pType, pActiveCounters,
        szName, pNameLength,
        szUnits, pUnitsLength,
        szDescription, pDescriptionLength);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CheckFeatureSupport(
    D3D11_FEATURE Feature,
    void* pFeatureSupportData,
    UINT FeatureSupportDataSize) {
    return m_real->CheckFeatureSupport(Feature, pFeatureSupportData, FeatureSupportDataSize);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::GetPrivateData(
    REFGUID guid,
    UINT* pDataSize,
    void* pData) {
    return m_real->GetPrivateData(guid, pDataSize, pData);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::SetPrivateData(
    REFGUID guid,
    UINT DataSize,
    const void* pData) {
    return m_real->SetPrivateData(guid, DataSize, pData);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::SetPrivateDataInterface(
    REFGUID guid,
    const IUnknown* pData) {
    return m_real->SetPrivateDataInterface(guid, pData);
}

D3D_FEATURE_LEVEL STDMETHODCALLTYPE ProxyDevice::GetFeatureLevel() {
    return m_real->GetFeatureLevel();
}

UINT STDMETHODCALLTYPE ProxyDevice::GetCreationFlags() {
    return m_real->GetCreationFlags();
}

HRESULT STDMETHODCALLTYPE ProxyDevice::GetDeviceRemovedReason() {
    return m_real->GetDeviceRemovedReason();
}

void STDMETHODCALLTYPE ProxyDevice::GetImmediateContext(ID3D11DeviceContext** ppImmediateContext) {
    if (!ppImmediateContext) {
        return;
    }
    if (m_immCtx) {
        m_immCtx->AddRef();
    }
    *ppImmediateContext = m_immCtx;
}

HRESULT STDMETHODCALLTYPE ProxyDevice::SetExceptionMode(UINT RaiseFlags) {
    return m_real->SetExceptionMode(RaiseFlags);
}

UINT STDMETHODCALLTYPE ProxyDevice::GetExceptionMode() {
    return m_real->GetExceptionMode();
}
