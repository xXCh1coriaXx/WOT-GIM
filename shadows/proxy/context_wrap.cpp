#include "proxy_d3d11.h"
#include "config.h"
#include "proxy_shared.h"

#include <math.h>
#include <string.h>

namespace {
const GUID kIID_IUnknown = {
    0x00000000, 0x0000, 0x0000, {0xC0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x46}
};
const GUID kIID_ID3D11DeviceContext = {
    0xc0bfa96c, 0xe089, 0x44fb, {0x8e, 0xaf, 0x26, 0xf8, 0x79, 0x61, 0x90, 0xda}
};
}

ProxyContext::ProxyContext(ProxyDevice* device, ID3D11DeviceContext* realContext, bool isImmediate)
    : m_refCount(1),
      m_device(device),
      m_real(realContext),
      m_isImmediate(isImmediate),
      m_activeShadowScale(1),
      m_activeAtlasWidth(0),
      m_activeAtlasHeight(0),
      m_inShadowPass(false),
      m_activeShadowUpgraded32(false),
      m_frontCull(false),
      m_fillStep(0),
      m_gradingBound(false),
      m_pyramidBound(false),
      m_pyramidPending(false),
      m_taaStage(fast_taa::Stage::None),
      m_ssrStage(ssr_v34::Stage::None),
      m_notLitTarget(false),
      m_trackMud(isImmediate && device && GetProxyConfig().enabled && GetProxyConfig().trackMud ? &device->TrackMud() : nullptr),
      m_trackBlur(isImmediate && device && GetProxyConfig().enabled && GetProxyConfig().trackBlur ? &device->TrackBlur() : nullptr),
      m_boneUploads(isImmediate && device && GetProxyConfig().enabled && GetProxyConfig().spreadBoneUploads ? &device->Bones() : nullptr),
      m_wetAge(isImmediate && device && GetProxyConfig().enabled ? &device->WetAge() : nullptr),
      m_ownTankSSS(isImmediate && GetProxyConfig().ownTankSSS),
      m_dynAtlasBound(0),
      m_sssState(0),
      m_lastDsv(nullptr),
      m_lastDsvValid(false),
      m_lastVS(nullptr),
      m_loggedFirstShadowBind(false),
      m_loggedViewportCount(0),
      m_numViewports(0),
      m_rawViewports{},
      m_numScissors(0),
      m_rawScissors{},
      m_rsFastCache{},
      m_activeRS(nullptr),
      m_rawRS(nullptr),
      m_mappedPerViewRes(nullptr),
      m_mappedPerViewData(nullptr),
      m_loggedPerViewBiasCount(0) {
    if (!m_isImmediate && m_device) {
        m_device->AddRef();
    }
}

ProxyContext::~ProxyContext() {
    for (size_t i = 0; i < kRsFastCacheSize; ++i) {
        if (m_rsFastCache[i].stockRS) {
            m_rsFastCache[i].stockRS->Release();
            m_rsFastCache[i].stockRS = nullptr;
        }
    }
    m_rawRS = nullptr;
    m_activeRS = nullptr;
    if (m_real) {
        m_real->Release();
        m_real = nullptr;
    }
    if (!m_isImmediate && m_device) {
        m_device->Release();
        m_device = nullptr;
    }
}

void ProxyContext::ApplyScaledViewports() {
    if (m_numViewports == 0) {
        return;
    }
    if (m_activeShadowScale > 1) {
        D3D11_VIEWPORT scaled[D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE];
        const float s = static_cast<float>(m_activeShadowScale);
        for (UINT i = 0; i < m_numViewports; ++i) {
            const D3D11_VIEWPORT& raw = m_rawViewports[i];
            scaled[i] = raw;
            // Target switches can occur before the game replaces the previous pass's viewport.
            if (raw.TopLeftX >= 0 && raw.TopLeftY >= 0 && raw.Width >= 0 && raw.Height >= 0 &&
                raw.TopLeftX + raw.Width <= static_cast<float>(m_activeAtlasWidth) &&
                raw.TopLeftY + raw.Height <= static_cast<float>(m_activeAtlasHeight)) {
                scaled[i].TopLeftX *= s;
                scaled[i].TopLeftY *= s;
                scaled[i].Width *= s;
                scaled[i].Height *= s;
            }
        }
        if (m_inShadowPass && m_loggedViewportCount < 6) {
            ProxyLog(1, "Shadow VP[%u/%u]: (%.1f,%.1f,%.1f,%.1f) -> (%.1f,%.1f,%.1f,%.1f) [scale=%u]",
                     m_loggedViewportCount, m_numViewports,
                     static_cast<double>(m_rawViewports[0].TopLeftX),
                     static_cast<double>(m_rawViewports[0].TopLeftY),
                     static_cast<double>(m_rawViewports[0].Width),
                     static_cast<double>(m_rawViewports[0].Height),
                     static_cast<double>(scaled[0].TopLeftX),
                     static_cast<double>(scaled[0].TopLeftY),
                     static_cast<double>(scaled[0].Width),
                     static_cast<double>(scaled[0].Height),
                     m_activeShadowScale);
            ++m_loggedViewportCount;
        }
        m_real->RSSetViewports(m_numViewports, scaled);
    } else {
        if (m_inShadowPass && m_loggedViewportCount < 6) {
            ProxyLog(1, "Shadow VP[%u/%u]: (%.1f,%.1f,%.1f,%.1f) -> (%.1f,%.1f,%.1f,%.1f) [scale=%u]",
                     m_loggedViewportCount, m_numViewports,
                     static_cast<double>(m_rawViewports[0].TopLeftX),
                     static_cast<double>(m_rawViewports[0].TopLeftY),
                     static_cast<double>(m_rawViewports[0].Width),
                     static_cast<double>(m_rawViewports[0].Height),
                     static_cast<double>(m_rawViewports[0].TopLeftX),
                     static_cast<double>(m_rawViewports[0].TopLeftY),
                     static_cast<double>(m_rawViewports[0].Width),
                     static_cast<double>(m_rawViewports[0].Height),
                     m_activeShadowScale);
            ++m_loggedViewportCount;
        }
        m_real->RSSetViewports(m_numViewports, m_rawViewports);
    }
}

void ProxyContext::ApplyScaledScissors() {
    if (m_numScissors == 0) {
        return;
    }
    if (m_activeShadowScale > 1) {
        D3D11_RECT scaled[D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE];
        const LONG s = static_cast<LONG>(m_activeShadowScale);
        for (UINT i = 0; i < m_numScissors; ++i) {
            const D3D11_RECT& raw = m_rawScissors[i];
            scaled[i] = raw;
            if (raw.left >= 0 && raw.top >= 0 && raw.right >= raw.left && raw.bottom >= raw.top &&
                raw.right <= static_cast<LONG>(m_activeAtlasWidth) &&
                raw.bottom <= static_cast<LONG>(m_activeAtlasHeight)) {
                scaled[i].left *= s;
                scaled[i].top *= s;
                scaled[i].right *= s;
                scaled[i].bottom *= s;
            }
        }
        m_real->RSSetScissorRects(m_numScissors, scaled);
    } else {
        m_real->RSSetScissorRects(m_numScissors, m_rawScissors);
    }
}

void ProxyContext::ApplyScaledRS() {
    if (!m_rawRS) {
        return;
    }
    if (!m_inShadowPass) {
        m_real->RSSetState(m_rawRS);
        return;
    }
    RsFastEntry& e = *m_activeRS;
    if (e.scale != m_activeShadowScale || e.upgraded32 != m_activeShadowUpgraded32) {
        e.scale = m_activeShadowScale;
        e.upgraded32 = m_activeShadowUpgraded32;
        memset(e.adjRS, 0, sizeof(e.adjRS));
        memset(e.fillRS, 0, sizeof(e.fillRS));
    }
    // Adjusted states are retained by the device cache.
    auto& adjusted = e.adjRS[m_frontCull ? 1 : 0];
    if (!adjusted) {
        adjusted = m_device->GetBiasAdjustedRS(m_rawRS, e.scale, e.upgraded32, m_frontCull ? 1 : 0);
        if (!adjusted) adjusted = m_rawRS;
    }
    m_real->RSSetState(adjusted);
}

// Before a front-culled caster draw: bind the fill state so the caller can draw it once more. The caller
// restores the caster state with ApplyScaledRS(). Depth keeps the nearer surface in either order; the
// fill is nearer on any closed part, so drawn first it spares the back faces their alpha test.
bool ProxyContext::BindCasterFillSlow() {
    if (!m_rawRS || !m_activeRS) {
        return false;
    }
    RsFastEntry& e = *m_activeRS;
    if (e.scale != m_activeShadowScale || e.upgraded32 != m_activeShadowUpgraded32) {
        return false;  // ApplyScaledRS has not seen this pass yet
    }
    auto& fill = e.fillRS[m_fillStep];
    if (!fill) {
        fill = m_device->GetBiasAdjustedRS(m_rawRS, e.scale, e.upgraded32, 2, m_fillStep);
        if (!fill) fill = m_rawRS;
    }
    if (fill == m_rawRS) {
        return false;
    }
    m_real->RSSetState(fill);
    return true;
}

void ProxyContext::ResetTrackedState() {
    m_activeShadowScale = 1;
    m_activeAtlasWidth = 0;
    m_activeAtlasHeight = 0;
    m_inShadowPass = false;
    m_activeShadowUpgraded32 = false;
    m_frontCull = false;
    m_gradingBound = false;
    m_pyramidBound = false;
    m_pyramidPending = false;
    m_taaStage = fast_taa::Stage::None;
    m_ssrStage = ssr_v34::Stage::None;
    m_notLitTarget = false;
    m_dynAtlasBound = 0;
    m_sssState = 0;
    m_lastDsv = nullptr;
    m_lastDsvValid = false;
    m_lastVS = nullptr;
    m_numViewports = 0;
    m_numScissors = 0;
    m_rawRS = nullptr;
    m_activeRS = nullptr;
    m_mappedPerViewRes = nullptr;
    m_mappedPerViewData = nullptr;
}

HRESULT STDMETHODCALLTYPE ProxyContext::QueryInterface(REFIID riid, void** ppvObject) {
    if (!ppvObject) {
        return E_POINTER;
    }
    if (GuidEquals(riid, kIID_IUnknown) || GuidEquals(riid, kIID_ID3D11DeviceContext)) {
        AddRef();
        *ppvObject = static_cast<ID3D11DeviceContext*>(this);
        return S_OK;
    }
    // Writes through the real context go unseen.
    if (LogExtendedIfaceRequest(riid) && !m_device->StopLeavingOut()) {
        *ppvObject = nullptr;
        return E_NOINTERFACE;
    }
    return m_real->QueryInterface(riid, ppvObject);
}

ULONG STDMETHODCALLTYPE ProxyContext::AddRef() {
    if (m_isImmediate) {
        return m_device->AddRef();
    }
    return static_cast<ULONG>(InterlockedIncrement(&m_refCount));
}

ULONG STDMETHODCALLTYPE ProxyContext::Release() {
    if (m_isImmediate) {
        return m_device->Release();
    }
    LONG refs = InterlockedDecrement(&m_refCount);
    if (refs == 0) {
        delete this;
    }
    return static_cast<ULONG>(refs);
}

void STDMETHODCALLTYPE ProxyContext::GetDevice(ID3D11Device** ppDevice) {
    if (!ppDevice) {
        return;
    }
    m_device->AddRef();
    *ppDevice = m_device;
}

HRESULT STDMETHODCALLTYPE ProxyContext::GetPrivateData(REFGUID guid, UINT* pDataSize, void* pData) {
    return m_real->GetPrivateData(guid, pDataSize, pData);
}

HRESULT STDMETHODCALLTYPE ProxyContext::SetPrivateData(REFGUID guid, UINT DataSize, const void* pData) {
    return m_real->SetPrivateData(guid, DataSize, pData);
}

HRESULT STDMETHODCALLTYPE ProxyContext::SetPrivateDataInterface(REFGUID guid, const IUnknown* pData) {
    return m_real->SetPrivateDataInterface(guid, pData);
}

void STDMETHODCALLTYPE ProxyContext::VSSetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer* const* ppConstantBuffers) {
    if (m_trackMud) m_trackMud->Flush(m_real);
    m_real->VSSetConstantBuffers(StartSlot, NumBuffers,
        BoneUploads::Binding(m_boneUploads, m_real, BoneUploads::VS, StartSlot, NumBuffers, ppConstantBuffers));
}

void STDMETHODCALLTYPE ProxyContext::PSSetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView* const* ppShaderResourceViews) {
    if (m_isImmediate) m_device->UnreadCopy().BeforeRead(m_real, NumViews, ppShaderResourceViews);
    m_real->PSSetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
    if (m_ownTankSSS && NumViews > 0 && StartSlot <= 2u && StartSlot + NumViews > 1u) {
        const UINT end = StartSlot + NumViews;
        for (UINT slot = (StartSlot > 1u ? StartSlot : 1u); slot < end && slot <= 2u; ++slot) {
            ID3D11ShaderResourceView* srv =
                ppShaderResourceViews ? ppShaderResourceViews[slot - StartSlot] : nullptr;
            const uint8_t bit = static_cast<uint8_t>(1u << (slot - 1u));
            if (srv && m_device->IsDynShadowAtlasSrv(srv)) {
                m_dynAtlasBound |= bit;
            } else {
                m_dynAtlasBound &= static_cast<uint8_t>(~bit);
            }
        }
    }
}

void STDMETHODCALLTYPE ProxyContext::PSSetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState* const* ppSamplers) {
    m_real->PSSetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::VSSetShader(
    ID3D11VertexShader* pVertexShader, ID3D11ClassInstance* const* ppClassInstances, UINT NumClassInstances) {
    m_real->VSSetShader(pVertexShader, ppClassInstances, NumClassInstances);
    m_lastVS = pVertexShader;
    if (m_trackMud) m_trackMud->BindShader(m_device->Real(), m_real, pVertexShader);
    if (m_trackBlur) m_trackBlur->BindShader(pVertexShader);
    if (m_wetAge) m_wetAge->BindShader(pVertexShader);
    if (m_inShadowPass) {
        const bool before = m_frontCull;
        UpdateCasterCull(pVertexShader);
        if (m_frontCull != before) {
            ApplyScaledRS();
        }
    }
}

void ProxyContext::UpdateCasterCull(ID3D11VertexShader* vs) {
    const int kind = vs ? m_device->CasterCullKind(vs) : 0;
    m_fillStep = kind == 1 ? ProxyDevice::kFillSteps
               : kind == 2 ? static_cast<int>(lroundf(sniper_focus::ZoomFade() * ProxyDevice::kFillSteps))
                           : 0;
    m_frontCull = m_fillStep > 0;
}

namespace {
LONG redirected = 0;
LONG slowWrites = 0;
LONGLONG maxWriteTicks = 0;
}

void LogSlowMaps() {
    ProxyLog(1, "Staging redirected=%ld slowWrites=%ld maxWriteTicks=%lld",
             redirected, slowWrites, maxWriteTicks);
}

HRESULT STDMETHODCALLTYPE ProxyContext::Map(
    ID3D11Resource* pResource, UINT Subresource, D3D11_MAP MapType, UINT MapFlags,
    D3D11_MAPPED_SUBRESOURCE* pMappedResource) {
    if (m_isImmediate && MapType == D3D11_MAP_WRITE && !Subresource && !MapFlags && pMappedResource) {
        const bool timeMap = GetProxyConfig().logLevel >= 2;
        LARGE_INTEGER before = {}, after = {};
        if (timeMap) QueryPerformanceCounter(&before);
        bool routed = m_upload.begin(m_real, pResource, pMappedResource);
        HRESULT result = routed ? S_OK : m_real->Map(pResource, Subresource, MapType, MapFlags, pMappedResource);
        if (routed) ++redirected;
        else m_upload.invalidate(pResource);
        if (!routed && SUCCEEDED(result) && GetProxyConfig().losslessGpuOpt) m_device->Uploads().Mapped(pResource, Subresource, pMappedResource);
        if (timeMap) {
            QueryPerformanceCounter(&after);
            LONGLONG ticks = after.QuadPart - before.QuadPart;
            if (ticks >= 3000) ++slowWrites;
            if (ticks > maxWriteTicks) maxWriteTicks = ticks;
        }
        return result;
    }
    if (MapType != D3D11_MAP_READ) m_upload.invalidate(pResource);
    if (m_trackMud) m_trackMud->BeforeMap(m_real, pResource);
    HRESULT hr = S_OK;
    if (!m_boneUploads || !m_boneUploads->Map(m_real, pResource, Subresource, MapType, MapFlags, pMappedResource, &hr)) {
        hr = m_real->Map(pResource, Subresource, MapType, MapFlags, pMappedResource);
    }
    if (m_isImmediate && SUCCEEDED(hr) && (MapType == D3D11_MAP_WRITE || MapType == D3D11_MAP_READ_WRITE) &&
        GetProxyConfig().losslessGpuOpt) {
        m_device->Uploads().Mapped(pResource, Subresource, pMappedResource);
    }
    // Per-view CBs are dynamic: only DISCARD/NO_OVERWRITE maps can target them. The
    // GetPrivateData lookup is last because it is the only non-trivial check.
    if (!g_binaryPatchAActive && SUCCEEDED(hr) && Subresource == 0 &&
        (MapType == D3D11_MAP_WRITE_DISCARD || MapType == D3D11_MAP_WRITE_NO_OVERWRITE) &&
        pMappedResource && pMappedResource->pData) {
        bool overflow = false;
        if (m_device->IsPerViewCbFast(pResource, &overflow) || (overflow && IsPerViewConstantBuffer(pResource))) {
            m_mappedPerViewRes = pResource;
            m_mappedPerViewData = pMappedResource->pData;
        }
    }
    if (m_trackMud && MapType == D3D11_MAP_WRITE_DISCARD && SUCCEEDED(hr) && pMappedResource) {
        m_trackMud->Mapped(pResource, pMappedResource->pData);
    }
    if (m_wetAge && MapType == D3D11_MAP_WRITE_DISCARD && SUCCEEDED(hr) && pMappedResource) {
        m_wetAge->Mapped(pResource, pMappedResource->pData);
    }
    return hr;
}

void STDMETHODCALLTYPE ProxyContext::Unmap(ID3D11Resource* pResource, UINT Subresource) {
    if (!Subresource && m_upload.finish(m_real, pResource)) return;
    if (Subresource == 0 && pResource && pResource == m_mappedPerViewRes && m_mappedPerViewData) {
        if (m_inShadowPass) {
            PatchPerViewShadowBias(m_mappedPerViewData, m_activeShadowScale, &m_loggedPerViewBiasCount);
        }
        m_mappedPerViewRes = nullptr;
        m_mappedPerViewData = nullptr;
    }
    if (m_isImmediate) m_device->Uploads().Unmapping(pResource, Subresource);
    if (m_wetAge) m_wetAge->Unmapping(pResource);
    if (m_trackMud && m_trackMud->Unmapping(m_real, pResource)) return;
    if (m_boneUploads && m_boneUploads->Unmap(m_real, pResource, Subresource)) return;
    m_real->Unmap(pResource, Subresource);
}

void STDMETHODCALLTYPE ProxyContext::PSSetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer* const* ppConstantBuffers) {
    if (m_trackMud) m_trackMud->Flush(m_real);
    m_real->PSSetConstantBuffers(StartSlot, NumBuffers,
        BoneUploads::Binding(m_boneUploads, m_real, BoneUploads::PS, StartSlot, NumBuffers, ppConstantBuffers));
}

void STDMETHODCALLTYPE ProxyContext::IASetInputLayout(ID3D11InputLayout* pInputLayout) {
    m_real->IASetInputLayout(pInputLayout);
}

void STDMETHODCALLTYPE ProxyContext::IASetVertexBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer* const* ppVertexBuffers,
    const UINT* pStrides, const UINT* pOffsets) {
    m_real->IASetVertexBuffers(StartSlot, NumBuffers, ppVertexBuffers, pStrides, pOffsets);
}

void STDMETHODCALLTYPE ProxyContext::IASetIndexBuffer(
    ID3D11Buffer* pIndexBuffer, DXGI_FORMAT Format, UINT Offset) {
    m_real->IASetIndexBuffer(pIndexBuffer, Format, Offset);
}

void STDMETHODCALLTYPE ProxyContext::DrawIndexedInstanced(
    UINT IndexCountPerInstance, UINT InstanceCount, UINT StartIndexLocation,
    INT BaseVertexLocation, UINT StartInstanceLocation) {
    if (m_trackMud) m_trackMud->Flush(m_real);
    if (m_isImmediate) m_device->FlushTaa(m_real);
    if (m_sssState == 1) {
        FlushOwnTankSSS();
    }
    if (BindCasterFill()) {
        m_real->DrawIndexedInstanced(
            IndexCountPerInstance, InstanceCount, StartIndexLocation, BaseVertexLocation, StartInstanceLocation);
        ApplyScaledRS();
    }
    DrawUnlessEmpty([&] {
        m_real->DrawIndexedInstanced(
            IndexCountPerInstance, InstanceCount, StartIndexLocation, BaseVertexLocation, StartInstanceLocation);
    });
    if (m_trackBlur) {
        m_trackBlur->AfterDraw(m_real, IndexCountPerInstance, InstanceCount, StartIndexLocation, BaseVertexLocation, StartInstanceLocation);
    }
    if (m_trackMud) {
        m_trackMud->AfterDraw(m_real, IndexCountPerInstance, InstanceCount, StartIndexLocation, BaseVertexLocation, StartInstanceLocation, m_trackBlur);
    }
}

void STDMETHODCALLTYPE ProxyContext::DrawInstanced(
    UINT VertexCountPerInstance, UINT InstanceCount, UINT StartVertexLocation, UINT StartInstanceLocation) {
    if (m_trackMud) m_trackMud->Flush(m_real);
    if (m_isImmediate) m_device->FlushTaa(m_real);
    if (m_sssState == 1) {
        FlushOwnTankSSS();
    }
    if (BindCasterFill()) {
        m_real->DrawInstanced(VertexCountPerInstance, InstanceCount, StartVertexLocation, StartInstanceLocation);
        ApplyScaledRS();
    }
    DrawUnlessEmpty([&] {
        m_real->DrawInstanced(VertexCountPerInstance, InstanceCount, StartVertexLocation, StartInstanceLocation);
    });
}

void STDMETHODCALLTYPE ProxyContext::GSSetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer* const* ppConstantBuffers) {
    if (m_trackMud) m_trackMud->Flush(m_real);
    m_real->GSSetConstantBuffers(StartSlot, NumBuffers,
        BoneUploads::Binding(m_boneUploads, m_real, BoneUploads::GS, StartSlot, NumBuffers, ppConstantBuffers));
}

void STDMETHODCALLTYPE ProxyContext::GSSetShader(
    ID3D11GeometryShader* pShader, ID3D11ClassInstance* const* ppClassInstances, UINT NumClassInstances) {
    m_real->GSSetShader(pShader, ppClassInstances, NumClassInstances);
}

void STDMETHODCALLTYPE ProxyContext::IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY Topology) {
    m_real->IASetPrimitiveTopology(Topology);
}

void STDMETHODCALLTYPE ProxyContext::VSSetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView* const* ppShaderResourceViews) {
    m_real->VSSetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::VSSetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState* const* ppSamplers) {
    m_real->VSSetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::Begin(ID3D11Asynchronous* pAsync) {
    m_real->Begin(pAsync);
}

void STDMETHODCALLTYPE ProxyContext::End(ID3D11Asynchronous* pAsync) {
    m_queryPolls.Forget(pAsync);
    m_real->End(pAsync);
}

HRESULT STDMETHODCALLTYPE ProxyContext::GetData(
    ID3D11Asynchronous* pAsync, void* pData, UINT DataSize, UINT GetDataFlags) {
    const bool poll = GetDataFlags == 0;
    if (poll && !m_queryPolls.MayFlush(pAsync)) {
        GetDataFlags = D3D11_ASYNC_GETDATA_DONOTFLUSH;
    }
    const HRESULT hr = m_real->GetData(pAsync, pData, DataSize, GetDataFlags);
    if (hr != S_FALSE) {
        m_queryPolls.Forget(pAsync);
    } else if (poll) {
        m_queryPolls.NotePending(pAsync);
    }
    return hr;
}

void STDMETHODCALLTYPE ProxyContext::SetPredication(ID3D11Predicate* pPredicate, WINBOOL PredicateValue) {
    m_real->SetPredication(pPredicate, PredicateValue);
}

void STDMETHODCALLTYPE ProxyContext::GSSetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView* const* ppShaderResourceViews) {
    m_real->GSSetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::GSSetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState* const* ppSamplers) {
    m_real->GSSetSamplers(StartSlot, NumSamplers, ppSamplers);
}

bool ProxyContext::UpdateShadowPassState(ID3D11DepthStencilView* pDepthStencilView) {
    if (m_lastDsvValid && pDepthStencilView == m_lastDsv) {
        return false;
    }
    m_lastDsv = pDepthStencilView;
    m_lastDsvValid = true;

    ShadowAtlasTag tag = {};
    const bool tagged = pDepthStencilView ? m_device->QueryShadowTagFast(pDepthStencilView, &tag) : false;
    bool newInShadow = tagged;
    uint32_t newScale = tagged ? tag.scale : 1u;
    bool newUpgraded32 = newInShadow ? (tag.upgradedFormat != 0) : false;
    bool changed = (newInShadow != m_inShadowPass) ||
                   (newScale != m_activeShadowScale) ||
                   (tag.origWidth != m_activeAtlasWidth) || (tag.origHeight != m_activeAtlasHeight) ||
                   (newUpgraded32 != m_activeShadowUpgraded32);

    m_inShadowPass = newInShadow;
    m_activeShadowScale = newScale;
    m_activeAtlasWidth = tag.origWidth;
    m_activeAtlasHeight = tag.origHeight;
    m_activeShadowUpgraded32 = newUpgraded32;
    if (newInShadow && changed) {
        UpdateCasterCull(m_lastVS);
    } else if (!newInShadow) {
        m_frontCull = false;
    }

    if (newInShadow && !m_loggedFirstShadowBind) {
        m_loggedFirstShadowBind = true;
        ProxyLog(1, "First shadow pass bound (%s ctx, scale=%u, d32=%u, rawVPs=%u, rawScissors=%u)",
                 m_isImmediate ? "imm" : "def", newScale, newUpgraded32 ? 1u : 0u, m_numViewports, m_numScissors);
    }
    return changed;
}

void STDMETHODCALLTYPE ProxyContext::OMSetRenderTargets(
    UINT NumViews, ID3D11RenderTargetView* const* ppRenderTargetViews, ID3D11DepthStencilView* pDepthStencilView) {
    FlushOwnTankSSS();
    m_notLitTarget = false;
    bool changed = UpdateShadowPassState(pDepthStencilView);

    m_real->OMSetRenderTargets(NumViews, ppRenderTargetViews, pDepthStencilView);
    if (m_isImmediate) m_device->EmptyPasses().SetTargets(m_real, NumViews, ppRenderTargetViews);
    if (m_isImmediate) m_device->SceneryShadow().SetDepthTarget(pDepthStencilView);
    if (m_isImmediate && NumViews >= 4) {
        m_device->NoteRenderTargets(NumViews, ppRenderTargetViews);
    }

    if (changed) {
        ApplyScaledViewports();
        ApplyScaledScissors();
        ApplyScaledRS();
    }
}

void STDMETHODCALLTYPE ProxyContext::OMSetRenderTargetsAndUnorderedAccessViews(
    UINT NumRTVs, ID3D11RenderTargetView* const* ppRenderTargetViews, ID3D11DepthStencilView* pDepthStencilView,
    UINT UAVStartSlot, UINT NumUAVs, ID3D11UnorderedAccessView* const* ppUnorderedAccessViews,
    const UINT* pUAVInitialCounts) {
    if (m_isImmediate && NumUAVs != D3D11_KEEP_UNORDERED_ACCESS_VIEWS) {
        m_device->UnreadCopy().BeforeRead(m_real, NumUAVs, ppUnorderedAccessViews);
    }
    if (NumRTVs != D3D11_KEEP_RENDER_TARGETS_AND_DEPTH_STENCIL) {
        FlushOwnTankSSS();
        m_notLitTarget = false;
        bool changed = UpdateShadowPassState(pDepthStencilView);

        m_real->OMSetRenderTargetsAndUnorderedAccessViews(
            NumRTVs, ppRenderTargetViews, pDepthStencilView,
            UAVStartSlot, NumUAVs, ppUnorderedAccessViews, pUAVInitialCounts);
        if (m_isImmediate) m_device->EmptyPasses().SetTargets(m_real, NumRTVs, ppRenderTargetViews);
        if (m_isImmediate) m_device->SceneryShadow().SetDepthTarget(pDepthStencilView);
        if (m_isImmediate && NumRTVs >= 4) {
            m_device->NoteRenderTargets(NumRTVs, ppRenderTargetViews);
        }

        if (changed) {
            ApplyScaledViewports();
            ApplyScaledScissors();
            ApplyScaledRS();
        }
        return;
    }

    m_real->OMSetRenderTargetsAndUnorderedAccessViews(
        NumRTVs, ppRenderTargetViews, pDepthStencilView,
        UAVStartSlot, NumUAVs, ppUnorderedAccessViews, pUAVInitialCounts);
}

void STDMETHODCALLTYPE ProxyContext::OMSetBlendState(
    ID3D11BlendState* pBlendState, const FLOAT BlendFactor[4], UINT SampleMask) {
    m_real->OMSetBlendState(pBlendState, BlendFactor, SampleMask);
}

void STDMETHODCALLTYPE ProxyContext::OMSetDepthStencilState(
    ID3D11DepthStencilState* pDepthStencilState, UINT StencilRef) {
    m_real->OMSetDepthStencilState(pDepthStencilState, StencilRef);
}

void STDMETHODCALLTYPE ProxyContext::SOSetTargets(
    UINT NumBuffers, ID3D11Buffer* const* ppSOTargets, const UINT* pOffsets) {
    m_real->SOSetTargets(NumBuffers, ppSOTargets, pOffsets);
}

void STDMETHODCALLTYPE ProxyContext::DrawAuto() {
    if (m_trackMud) m_trackMud->Flush(m_real);
    if (m_isImmediate) m_device->FlushTaa(m_real);
    DrawUnlessEmpty([&] { m_real->DrawAuto(); });
}

void STDMETHODCALLTYPE ProxyContext::DrawIndexedInstancedIndirect(
    ID3D11Buffer* pBufferForArgs, UINT AlignedByteOffsetForArgs) {
    if (m_trackMud) m_trackMud->Flush(m_real);
    if (m_isImmediate) m_device->FlushTaa(m_real);
    DrawUnlessEmpty([&] { m_real->DrawIndexedInstancedIndirect(pBufferForArgs, AlignedByteOffsetForArgs); });
}

void STDMETHODCALLTYPE ProxyContext::DrawInstancedIndirect(
    ID3D11Buffer* pBufferForArgs, UINT AlignedByteOffsetForArgs) {
    if (m_trackMud) m_trackMud->Flush(m_real);
    if (m_isImmediate) m_device->FlushTaa(m_real);
    DrawUnlessEmpty([&] { m_real->DrawInstancedIndirect(pBufferForArgs, AlignedByteOffsetForArgs); });
}

void STDMETHODCALLTYPE ProxyContext::Dispatch(
    UINT ThreadGroupCountX, UINT ThreadGroupCountY, UINT ThreadGroupCountZ) {
    if (m_trackMud) m_trackMud->Flush(m_real);
    if (m_isImmediate) m_device->FlushPasses(m_real);
    m_real->Dispatch(ThreadGroupCountX, ThreadGroupCountY, ThreadGroupCountZ);
}

void STDMETHODCALLTYPE ProxyContext::DispatchIndirect(
    ID3D11Buffer* pBufferForArgs, UINT AlignedByteOffsetForArgs) {
    if (m_trackMud) m_trackMud->Flush(m_real);
    if (m_isImmediate) m_device->FlushPasses(m_real);
    m_real->DispatchIndirect(pBufferForArgs, AlignedByteOffsetForArgs);
}

void STDMETHODCALLTYPE ProxyContext::RSSetState(ID3D11RasterizerState* pRasterizerState) {
    if (pRasterizerState != m_rawRS) {
        // A slot owns one reference. Rebinding a cached state requires no COM traffic.
        m_activeRS = nullptr;
        if (pRasterizerState) {
            uintptr_t key = reinterpret_cast<uintptr_t>(pRasterizerState);
            auto& e = m_rsFastCache[((key >> 5) ^ (key >> 12)) % kRsFastCacheSize];
            if (e.stockRS != pRasterizerState) {
                pRasterizerState->AddRef();
                if (e.stockRS) e.stockRS->Release();
                e = {};
                e.stockRS = pRasterizerState;
            }
            m_activeRS = &e;
        }
        m_rawRS = pRasterizerState;
    }

    if (m_inShadowPass && pRasterizerState) {
        ApplyScaledRS();
    } else {
        m_real->RSSetState(pRasterizerState);
    }
}

void STDMETHODCALLTYPE ProxyContext::RSSetViewports(UINT NumViewports, const D3D11_VIEWPORT* pViewports) {
    if (!pViewports || NumViewports == 0) {
        m_numViewports = 0;
        m_real->RSSetViewports(NumViewports, pViewports);
        return;
    }

    UINT count = NumViewports;
    if (count > D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE) {
        count = D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE;
    }
    m_numViewports = count;
    memcpy(m_rawViewports, pViewports, count * sizeof(D3D11_VIEWPORT));

    if (m_inShadowPass || m_activeShadowScale > 1) {
        ApplyScaledViewports();
    } else {
        m_real->RSSetViewports(NumViewports, pViewports);
    }
}

void STDMETHODCALLTYPE ProxyContext::RSSetScissorRects(UINT NumRects, const D3D11_RECT* pRects) {
    if (!pRects || NumRects == 0) {
        m_numScissors = 0;
        m_real->RSSetScissorRects(NumRects, pRects);
        return;
    }

    UINT count = NumRects;
    if (count > D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE) {
        count = D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE;
    }
    m_numScissors = count;
    memcpy(m_rawScissors, pRects, count * sizeof(D3D11_RECT));

    if (m_activeShadowScale > 1) {
        ApplyScaledScissors();
    } else {
        m_real->RSSetScissorRects(NumRects, pRects);
    }
}

void STDMETHODCALLTYPE ProxyContext::CopySubresourceRegion(
    ID3D11Resource* pDstResource, UINT DstSubresource, UINT DstX, UINT DstY, UINT DstZ,
    ID3D11Resource* pSrcResource, UINT SrcSubresource, const D3D11_BOX* pSrcBox) {
    if (m_trackMud) m_trackMud->Flush(m_real);
    if (m_boneUploads) m_boneUploads->BeforeUse(m_real, pDstResource);
    if (m_boneUploads) m_boneUploads->BeforeUse(m_real, pSrcResource);
    if (m_isImmediate) m_device->FlushTaa(m_real);
    if (m_isImmediate) m_device->ResourceWritten(pDstResource);
    m_upload.invalidate(pDstResource);
    if (m_isImmediate) m_device->UnreadCopy().BeforeRead(m_real, pSrcResource);
    if (m_isImmediate) m_device->Uploads().Written(pDstResource);
    if (m_isImmediate) {
        if (DstSubresource || DstX || DstY || DstZ || SrcSubresource) {
            m_device->GradingCopy().Flush(m_real);
        } else if (m_device->GradingCopy().SkipCopy(m_real, pDstResource, pSrcResource, pSrcBox)) {
            return;
        }
    }
    m_real->CopySubresourceRegion(
        pDstResource, DstSubresource, DstX, DstY, DstZ, pSrcResource, SrcSubresource, pSrcBox);
}

void STDMETHODCALLTYPE ProxyContext::CopyResource(ID3D11Resource* pDstResource, ID3D11Resource* pSrcResource) {
    if (m_trackMud) m_trackMud->Flush(m_real);
    if (m_boneUploads) m_boneUploads->BeforeUse(m_real, pDstResource);
    if (m_boneUploads) m_boneUploads->BeforeUse(m_real, pSrcResource);
    if (m_isImmediate) m_device->FlushTaa(m_real);
    if (m_isImmediate) m_device->ResourceWritten(pDstResource);
    m_upload.invalidate(pDstResource);
    if (m_isImmediate) m_device->UnreadCopy().BeforeRead(m_real, pSrcResource);
    if (m_isImmediate && GetProxyConfig().losslessGpuOpt && m_device->Uploads().Skip(m_real, pDstResource, pSrcResource)) return;
    if (m_isImmediate && m_device->GradingCopy().SkipCopy(m_real, pDstResource, pSrcResource, nullptr)) return;
    m_real->CopyResource(pDstResource, pSrcResource);
}

void STDMETHODCALLTYPE ProxyContext::UpdateSubresource(
    ID3D11Resource* pDstResource, UINT DstSubresource, const D3D11_BOX* pDstBox,
    const void* pSrcData, UINT SrcRowPitch, UINT SrcDepthPitch) {
    if (m_trackMud) m_trackMud->Flush(m_real);
    if (m_boneUploads) m_boneUploads->BeforeUse(m_real, pDstResource);
    if (m_isImmediate) m_device->ResourceWritten(pDstResource);
    if (m_isImmediate) m_device->GradingCopy().BeforeUpdate(m_real, pDstResource);
    if (m_isImmediate) m_device->Uploads().Written(pDstResource);
    m_upload.invalidate(pDstResource);
    if (!g_binaryPatchAActive && m_inShadowPass && DstSubresource == 0 && !pDstBox && pSrcData) {
        bool overflow = false;
        const bool isPerView = m_device->IsPerViewCbFast(pDstResource, &overflow) ||
                               (overflow && IsPerViewConstantBuffer(pDstResource));
        if (isPerView) {
            alignas(16) uint8_t tempBuf[kPerViewCbSize];
            memcpy(tempBuf, pSrcData, kPerViewCbSize);
            PatchPerViewShadowBias(tempBuf, m_activeShadowScale, &m_loggedPerViewBiasCount);
            m_real->UpdateSubresource(pDstResource, DstSubresource, nullptr, tempBuf, SrcRowPitch, SrcDepthPitch);
            return;
        }
    }
    m_real->UpdateSubresource(pDstResource, DstSubresource, pDstBox, pSrcData, SrcRowPitch, SrcDepthPitch);
}

void STDMETHODCALLTYPE ProxyContext::CopyStructureCount(
    ID3D11Buffer* pDstBuffer, UINT DstAlignedByteOffset, ID3D11UnorderedAccessView* pSrcView) {
    if (m_trackMud) m_trackMud->Flush(m_real);
    if (m_boneUploads) m_boneUploads->BeforeUse(m_real, pDstBuffer);
    m_upload.invalidate(pDstBuffer);
    m_real->CopyStructureCount(pDstBuffer, DstAlignedByteOffset, pSrcView);
}

void STDMETHODCALLTYPE ProxyContext::ClearRenderTargetView(
    ID3D11RenderTargetView* pRenderTargetView, const FLOAT ColorRGBA[4]) {
    if (m_isImmediate) m_device->FlushTaa(m_real);
    if (m_isImmediate) m_device->GradingCopy().BeforeClear(m_real, pRenderTargetView);
    if (m_isImmediate) m_device->DepthRedo().BeforeClear(m_real, pRenderTargetView, m_device->WaterSkip());
    m_real->ClearRenderTargetView(pRenderTargetView, ColorRGBA);
    if (m_isImmediate) m_device->DepthRedo().AfterClear(m_real);
    if (m_isImmediate) m_device->EmptyPasses().Cleared(m_real, pRenderTargetView, ColorRGBA);
}

void STDMETHODCALLTYPE ProxyContext::ClearUnorderedAccessViewUint(
    ID3D11UnorderedAccessView* pUnorderedAccessView, const UINT Values[4]) {
    m_real->ClearUnorderedAccessViewUint(pUnorderedAccessView, Values);
}

void STDMETHODCALLTYPE ProxyContext::ClearUnorderedAccessViewFloat(
    ID3D11UnorderedAccessView* pUnorderedAccessView, const FLOAT Values[4]) {
    m_real->ClearUnorderedAccessViewFloat(pUnorderedAccessView, Values);
}

void STDMETHODCALLTYPE ProxyContext::ClearDepthStencilView(
    ID3D11DepthStencilView* pDepthStencilView, UINT ClearFlags, FLOAT Depth, UINT8 Stencil) {
    if (m_isImmediate) m_device->SceneryShadow().Cleared(pDepthStencilView);
    if (m_isImmediate) m_device->DepthRedo().BeforeClear(m_real, pDepthStencilView, m_device->WaterSkip());
    m_real->ClearDepthStencilView(pDepthStencilView, ClearFlags, Depth, Stencil);
    if (m_isImmediate) m_device->DepthRedo().AfterClear(m_real);
}

void STDMETHODCALLTYPE ProxyContext::GenerateMips(ID3D11ShaderResourceView* pShaderResourceView) {
    if (m_isImmediate) m_device->FlushPasses(m_real);
    m_real->GenerateMips(pShaderResourceView);
}

void STDMETHODCALLTYPE ProxyContext::SetResourceMinLOD(ID3D11Resource* pResource, FLOAT MinLOD) {
    m_real->SetResourceMinLOD(pResource, MinLOD);
}

FLOAT STDMETHODCALLTYPE ProxyContext::GetResourceMinLOD(ID3D11Resource* pResource) {
    return m_real->GetResourceMinLOD(pResource);
}

void STDMETHODCALLTYPE ProxyContext::ResolveSubresource(
    ID3D11Resource* pDstResource, UINT DstSubresource,
    ID3D11Resource* pSrcResource, UINT SrcSubresource, DXGI_FORMAT Format) {
    if (m_isImmediate) m_device->FlushPasses(m_real);
    if (m_isImmediate) m_device->ResourceWritten(pDstResource);
    m_real->ResolveSubresource(pDstResource, DstSubresource, pSrcResource, SrcSubresource, Format);
}

void STDMETHODCALLTYPE ProxyContext::ExecuteCommandList(
    ID3D11CommandList* pCommandList, WINBOOL RestoreContextState) {
    if (m_trackMud) m_trackMud->Flush(m_real);
    if (m_isImmediate) m_device->FlushPasses(m_real);
    if (m_isImmediate) m_device->EmptyPasses().DropAll(m_real);
    if (m_isImmediate) m_device->UnreadCopy().BeforeCommandList(m_real);
    if (m_isImmediate) m_device->SkyLight().MarkStale();
    if (m_isImmediate) m_device->DepthRedo().EndFrame();
    if (m_isImmediate) m_device->Uploads().Clear();
    if (m_isImmediate) m_device->SceneryShadow().MarkAll();
    m_upload.invalidate();
    FlushOwnTankSSS();
    if (m_boneUploads) m_boneUploads->BeforeAnyUse(m_real);
    m_real->ExecuteCommandList(pCommandList, RestoreContextState);
    if (!RestoreContextState) {
        if (m_boneUploads) m_boneUploads->StateCleared();
        if (m_trackMud) m_trackMud->BindShader(m_device->Real(), m_real, nullptr);
        if (m_trackBlur) m_trackBlur->BindShader(nullptr);
        if (m_wetAge) m_wetAge->BindShader(nullptr);
        if (m_isImmediate) m_device->EmptyPasses().EndFrame(m_real);
        if (m_isImmediate) m_device->GradingCopy().BindShader(nullptr);
        if (m_isImmediate) m_device->WaterSkip().EndFrame(m_real);
        if (m_isImmediate) m_device->DepthRedo().EndFrame();
        if (m_isImmediate) m_device->UnreadCopy().EndFrame();
        if (m_isImmediate) m_device->SceneryShadow().StateCleared();
        if (m_isImmediate) m_device->SkyLight().BindShader(nullptr);
        if (m_isImmediate) m_device->ShadingUpscale().BindShader(nullptr);
        ResetTrackedState();
    }
}

void STDMETHODCALLTYPE ProxyContext::HSSetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView* const* ppShaderResourceViews) {
    m_real->HSSetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::HSSetShader(
    ID3D11HullShader* pHullShader, ID3D11ClassInstance* const* ppClassInstances, UINT NumClassInstances) {
    m_real->HSSetShader(pHullShader, ppClassInstances, NumClassInstances);
}

void STDMETHODCALLTYPE ProxyContext::HSSetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState* const* ppSamplers) {
    m_real->HSSetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::HSSetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer* const* ppConstantBuffers) {
    if (m_trackMud) m_trackMud->Flush(m_real);
    m_real->HSSetConstantBuffers(StartSlot, NumBuffers,
        BoneUploads::Binding(m_boneUploads, m_real, BoneUploads::HS, StartSlot, NumBuffers, ppConstantBuffers));
}

void STDMETHODCALLTYPE ProxyContext::DSSetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView* const* ppShaderResourceViews) {
    m_real->DSSetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::DSSetShader(
    ID3D11DomainShader* pDomainShader, ID3D11ClassInstance* const* ppClassInstances, UINT NumClassInstances) {
    m_real->DSSetShader(pDomainShader, ppClassInstances, NumClassInstances);
}

void STDMETHODCALLTYPE ProxyContext::DSSetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState* const* ppSamplers) {
    m_real->DSSetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::DSSetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer* const* ppConstantBuffers) {
    if (m_trackMud) m_trackMud->Flush(m_real);
    m_real->DSSetConstantBuffers(StartSlot, NumBuffers,
        BoneUploads::Binding(m_boneUploads, m_real, BoneUploads::DS, StartSlot, NumBuffers, ppConstantBuffers));
}

void STDMETHODCALLTYPE ProxyContext::CSSetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView* const* ppShaderResourceViews) {
    if (m_isImmediate) m_device->UnreadCopy().BeforeRead(m_real, NumViews, ppShaderResourceViews);
    m_real->CSSetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::CSSetUnorderedAccessViews(
    UINT StartSlot, UINT NumUAVs, ID3D11UnorderedAccessView* const* ppUnorderedAccessViews,
    const UINT* pUAVInitialCounts) {
    if (m_isImmediate) m_device->UnreadCopy().BeforeRead(m_real, NumUAVs, ppUnorderedAccessViews);
    m_real->CSSetUnorderedAccessViews(StartSlot, NumUAVs, ppUnorderedAccessViews, pUAVInitialCounts);
}

void STDMETHODCALLTYPE ProxyContext::CSSetShader(
    ID3D11ComputeShader* pComputeShader, ID3D11ClassInstance* const* ppClassInstances, UINT NumClassInstances) {
    m_real->CSSetShader(pComputeShader, ppClassInstances, NumClassInstances);
}

void STDMETHODCALLTYPE ProxyContext::CSSetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState* const* ppSamplers) {
    m_real->CSSetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::CSSetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer* const* ppConstantBuffers) {
    if (m_trackMud) m_trackMud->Flush(m_real);
    m_real->CSSetConstantBuffers(StartSlot, NumBuffers,
        BoneUploads::Binding(m_boneUploads, m_real, BoneUploads::CS, StartSlot, NumBuffers, ppConstantBuffers));
}

void STDMETHODCALLTYPE ProxyContext::VSGetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer** ppConstantBuffers) {
    m_real->VSGetConstantBuffers(StartSlot, NumBuffers, ppConstantBuffers);
    if (m_boneUploads) m_boneUploads->Bound(NumBuffers, ppConstantBuffers);
}

void STDMETHODCALLTYPE ProxyContext::PSGetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView** ppShaderResourceViews) {
    m_real->PSGetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::PSGetShader(
    ID3D11PixelShader** ppPixelShader, ID3D11ClassInstance** ppClassInstances, UINT* pNumClassInstances) {
    m_real->PSGetShader(ppPixelShader, ppClassInstances, pNumClassInstances);
}

void STDMETHODCALLTYPE ProxyContext::PSGetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState** ppSamplers) {
    m_real->PSGetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::VSGetShader(
    ID3D11VertexShader** ppVertexShader, ID3D11ClassInstance** ppClassInstances, UINT* pNumClassInstances) {
    m_real->VSGetShader(ppVertexShader, ppClassInstances, pNumClassInstances);
}

void STDMETHODCALLTYPE ProxyContext::PSGetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer** ppConstantBuffers) {
    m_real->PSGetConstantBuffers(StartSlot, NumBuffers, ppConstantBuffers);
    if (m_boneUploads) m_boneUploads->Bound(NumBuffers, ppConstantBuffers);
}

void STDMETHODCALLTYPE ProxyContext::IAGetInputLayout(ID3D11InputLayout** ppInputLayout) {
    m_real->IAGetInputLayout(ppInputLayout);
}

void STDMETHODCALLTYPE ProxyContext::IAGetVertexBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer** ppVertexBuffers, UINT* pStrides, UINT* pOffsets) {
    m_real->IAGetVertexBuffers(StartSlot, NumBuffers, ppVertexBuffers, pStrides, pOffsets);
}

void STDMETHODCALLTYPE ProxyContext::IAGetIndexBuffer(
    ID3D11Buffer** pIndexBuffer, DXGI_FORMAT* Format, UINT* Offset) {
    m_real->IAGetIndexBuffer(pIndexBuffer, Format, Offset);
}

void STDMETHODCALLTYPE ProxyContext::GSGetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer** ppConstantBuffers) {
    m_real->GSGetConstantBuffers(StartSlot, NumBuffers, ppConstantBuffers);
    if (m_boneUploads) m_boneUploads->Bound(NumBuffers, ppConstantBuffers);
}

void STDMETHODCALLTYPE ProxyContext::GSGetShader(
    ID3D11GeometryShader** ppGeometryShader, ID3D11ClassInstance** ppClassInstances, UINT* pNumClassInstances) {
    m_real->GSGetShader(ppGeometryShader, ppClassInstances, pNumClassInstances);
}

void STDMETHODCALLTYPE ProxyContext::IAGetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY* pTopology) {
    m_real->IAGetPrimitiveTopology(pTopology);
}

void STDMETHODCALLTYPE ProxyContext::VSGetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView** ppShaderResourceViews) {
    m_real->VSGetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::VSGetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState** ppSamplers) {
    m_real->VSGetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::GetPredication(ID3D11Predicate** ppPredicate, WINBOOL* pPredicateValue) {
    m_real->GetPredication(ppPredicate, pPredicateValue);
}

void STDMETHODCALLTYPE ProxyContext::GSGetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView** ppShaderResourceViews) {
    m_real->GSGetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::GSGetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState** ppSamplers) {
    m_real->GSGetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::OMGetRenderTargets(
    UINT NumViews, ID3D11RenderTargetView** ppRenderTargetViews, ID3D11DepthStencilView** ppDepthStencilView) {
    m_real->OMGetRenderTargets(NumViews, ppRenderTargetViews, ppDepthStencilView);
}

void STDMETHODCALLTYPE ProxyContext::OMGetRenderTargetsAndUnorderedAccessViews(
    UINT NumRTVs, ID3D11RenderTargetView** ppRenderTargetViews, ID3D11DepthStencilView** ppDepthStencilView,
    UINT UAVStartSlot, UINT NumUAVs, ID3D11UnorderedAccessView** ppUnorderedAccessViews) {
    m_real->OMGetRenderTargetsAndUnorderedAccessViews(
        NumRTVs, ppRenderTargetViews, ppDepthStencilView, UAVStartSlot, NumUAVs, ppUnorderedAccessViews);
}

void STDMETHODCALLTYPE ProxyContext::OMGetBlendState(
    ID3D11BlendState** ppBlendState, FLOAT BlendFactor[4], UINT* pSampleMask) {
    m_real->OMGetBlendState(ppBlendState, BlendFactor, pSampleMask);
}

void STDMETHODCALLTYPE ProxyContext::OMGetDepthStencilState(
    ID3D11DepthStencilState** ppDepthStencilState, UINT* pStencilRef) {
    m_real->OMGetDepthStencilState(ppDepthStencilState, pStencilRef);
}

void STDMETHODCALLTYPE ProxyContext::SOGetTargets(UINT NumBuffers, ID3D11Buffer** ppSOTargets) {
    m_real->SOGetTargets(NumBuffers, ppSOTargets);
}

void STDMETHODCALLTYPE ProxyContext::RSGetState(ID3D11RasterizerState** ppRasterizerState) {
    if (!ppRasterizerState) {
        return;
    }
    if (m_inShadowPass) {
        *ppRasterizerState = m_rawRS;
        if (m_rawRS) {
            m_rawRS->AddRef();
        }
        return;
    }
    m_real->RSGetState(ppRasterizerState);
}

void STDMETHODCALLTYPE ProxyContext::RSGetViewports(UINT* pNumViewports, D3D11_VIEWPORT* pViewports) {
    if (!pNumViewports) {
        return;
    }
    if (m_activeShadowScale > 1) {
        if (!pViewports) {
            *pNumViewports = m_numViewports;
            return;
        }
        UINT n = (*pNumViewports < m_numViewports) ? *pNumViewports : m_numViewports;
        for (UINT i = 0; i < n; ++i) {
            pViewports[i] = m_rawViewports[i];
        }
        *pNumViewports = n;
        return;
    }
    m_real->RSGetViewports(pNumViewports, pViewports);
}

void STDMETHODCALLTYPE ProxyContext::RSGetScissorRects(UINT* pNumRects, D3D11_RECT* pRects) {
    if (!pNumRects) {
        return;
    }
    if (m_activeShadowScale > 1) {
        if (!pRects) {
            *pNumRects = m_numScissors;
            return;
        }
        UINT n = (*pNumRects < m_numScissors) ? *pNumRects : m_numScissors;
        for (UINT i = 0; i < n; ++i) {
            pRects[i] = m_rawScissors[i];
        }
        *pNumRects = n;
        return;
    }
    m_real->RSGetScissorRects(pNumRects, pRects);
}

void STDMETHODCALLTYPE ProxyContext::HSGetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView** ppShaderResourceViews) {
    m_real->HSGetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::HSGetShader(
    ID3D11HullShader** ppHullShader, ID3D11ClassInstance** ppClassInstances, UINT* pNumClassInstances) {
    m_real->HSGetShader(ppHullShader, ppClassInstances, pNumClassInstances);
}

void STDMETHODCALLTYPE ProxyContext::HSGetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState** ppSamplers) {
    m_real->HSGetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::HSGetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer** ppConstantBuffers) {
    m_real->HSGetConstantBuffers(StartSlot, NumBuffers, ppConstantBuffers);
    if (m_boneUploads) m_boneUploads->Bound(NumBuffers, ppConstantBuffers);
}

void STDMETHODCALLTYPE ProxyContext::DSGetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView** ppShaderResourceViews) {
    m_real->DSGetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::DSGetShader(
    ID3D11DomainShader** ppDomainShader, ID3D11ClassInstance** ppClassInstances, UINT* pNumClassInstances) {
    m_real->DSGetShader(ppDomainShader, ppClassInstances, pNumClassInstances);
}

void STDMETHODCALLTYPE ProxyContext::DSGetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState** ppSamplers) {
    m_real->DSGetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::DSGetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer** ppConstantBuffers) {
    m_real->DSGetConstantBuffers(StartSlot, NumBuffers, ppConstantBuffers);
    if (m_boneUploads) m_boneUploads->Bound(NumBuffers, ppConstantBuffers);
}

void STDMETHODCALLTYPE ProxyContext::CSGetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView** ppShaderResourceViews) {
    m_real->CSGetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::CSGetUnorderedAccessViews(
    UINT StartSlot, UINT NumUAVs, ID3D11UnorderedAccessView** ppUnorderedAccessViews) {
    m_real->CSGetUnorderedAccessViews(StartSlot, NumUAVs, ppUnorderedAccessViews);
}

void STDMETHODCALLTYPE ProxyContext::CSGetShader(
    ID3D11ComputeShader** ppComputeShader, ID3D11ClassInstance** ppClassInstances, UINT* pNumClassInstances) {
    m_real->CSGetShader(ppComputeShader, ppClassInstances, pNumClassInstances);
}

void STDMETHODCALLTYPE ProxyContext::CSGetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState** ppSamplers) {
    m_real->CSGetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::CSGetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer** ppConstantBuffers) {
    m_real->CSGetConstantBuffers(StartSlot, NumBuffers, ppConstantBuffers);
    if (m_boneUploads) m_boneUploads->Bound(NumBuffers, ppConstantBuffers);
}

void STDMETHODCALLTYPE ProxyContext::ClearState() {
    if (m_isImmediate) m_device->FlushPasses(m_real);
    if (m_trackMud) m_trackMud->BindShader(m_device->Real(), m_real, nullptr);
    if (m_trackBlur) m_trackBlur->BindShader(nullptr);
    if (m_wetAge) m_wetAge->BindShader(nullptr);
    FlushOwnTankSSS();
    ResetTrackedState();
    if (m_isImmediate && m_device) {
        m_device->ReleaseBorrowedTargets();
    }
    if (m_isImmediate) m_device->EmptyPasses().EndFrame(m_real);
    if (m_isImmediate) m_device->GradingCopy().BindShader(nullptr);
    if (m_isImmediate) m_device->WaterSkip().EndFrame(m_real);
    if (m_isImmediate) m_device->DepthRedo().EndFrame();
    if (m_isImmediate) m_device->UnreadCopy().EndFrame();
    if (m_isImmediate) m_device->SceneryShadow().StateCleared();
    if (m_isImmediate) m_device->SkyLight().BindShader(nullptr);
    if (m_isImmediate) m_device->ShadingUpscale().BindShader(nullptr);
    if (m_boneUploads) m_boneUploads->StateCleared();
    m_real->ClearState();
}

void STDMETHODCALLTYPE ProxyContext::Flush() {
    if (m_trackMud) m_trackMud->Flush(m_real);
    m_real->Flush();
}

D3D11_DEVICE_CONTEXT_TYPE STDMETHODCALLTYPE ProxyContext::GetType() {
    return m_real->GetType();
}

UINT STDMETHODCALLTYPE ProxyContext::GetContextFlags() {
    return m_real->GetContextFlags();
}

HRESULT STDMETHODCALLTYPE ProxyContext::FinishCommandList(
    WINBOOL RestoreDeferredContextState, ID3D11CommandList** ppCommandList) {
    HRESULT hr = m_real->FinishCommandList(RestoreDeferredContextState, ppCommandList);
    if (SUCCEEDED(hr) && !RestoreDeferredContextState) {
        ResetTrackedState();
    }
    return hr;
}

// ============================================================================
// Device wrapping helper
// ============================================================================

