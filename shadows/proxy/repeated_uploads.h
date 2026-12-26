#pragma once
#include <d3d11.h>
#include <cstring>
#include <vector>

#include "pass_checks.h"

// The game copies two small index textures to the GPU every frame, though they rarely change. This leaves out a copy
// from a small staging texture that holds the same bytes as at its last copy to the same place.
// Immediate context only.
class RepeatedUploads {
    static constexpr int kSources = 4;
    static constexpr UINT kMaxSize = 64, kMips = 8;
    struct Source {
        ID3D11Texture2D* texture = nullptr;
        ID3D11Resource* copy = nullptr;  // holds the same bytes, or null
        UINT mips = 0, rowBytes = 0, height = 0;
        std::vector<BYTE> bytes[kMips];
    };
    Source m_sources[kSources];
    Source* m_mapped = nullptr;
    UINT m_mip = 0;
    D3D11_MAPPED_SUBRESOURCE m_data = {};
    bool m_off = false;

    Source* Find(ID3D11Resource* resource) {
        for (Source& s : m_sources) {
            if (s.texture && s.texture == resource) return &s;
        }
        return nullptr;
    }

    Source* Add(ID3D11Resource* resource) {
        D3D11_RESOURCE_DIMENSION kind;
        resource->GetType(&kind);
        if (kind != D3D11_RESOURCE_DIMENSION_TEXTURE2D) return nullptr;
        auto* texture = static_cast<ID3D11Texture2D*>(resource);
        D3D11_TEXTURE2D_DESC desc;
        texture->GetDesc(&desc);
        if (desc.Usage != D3D11_USAGE_STAGING || desc.Format != DXGI_FORMAT_R32G32B32A32_FLOAT || desc.Width > kMaxSize ||
            desc.Height > kMaxSize || desc.MipLevels > kMips || desc.ArraySize != 1) {
            return nullptr;
        }
        Source* free = nullptr;
        for (Source& s : m_sources) {
            if (!s.texture && !free) free = &s;
        }
        if (!free) return nullptr;
        texture->AddRef();
        free->texture = texture;
        free->mips = desc.MipLevels;
        free->rowBytes = desc.Width * 16;
        free->height = desc.Height;
        return free;
    }

    static void Forget(Source& s) {
        if (s.copy) s.copy->Release();
        s.copy = nullptr;
    }

public:
    RepeatedUploads() = default;
    RepeatedUploads(const RepeatedUploads&) = delete;
    RepeatedUploads& operator=(const RepeatedUploads&) = delete;
    ~RepeatedUploads() { Clear(); }

    // After a successful Map that can write.
    void Mapped(ID3D11Resource* resource, UINT mip, const D3D11_MAPPED_SUBRESOURCE* data) {
        if (m_off || !resource || !data) return;
        Source* const source = Find(resource);
        if (m_mapped) {  // two at once: nothing is known about the first
            Forget(*m_mapped);
            m_mapped = nullptr;
            if (source) Forget(*source);
            return;
        }
        m_mapped = source ? source : Add(resource);
        m_mip = mip;
        m_data = *data;
    }

    // Before Unmap, while the bytes can still be read.
    void Unmapping(ID3D11Resource* resource, UINT mip) {
        if (!m_mapped || m_mapped->texture != resource || m_mip != mip) return;
        Source& s = *m_mapped;
        m_mapped = nullptr;
        const UINT row = s.rowBytes >> mip > 16 ? s.rowBytes >> mip : 16, rows = s.height >> mip ? s.height >> mip : 1;
        std::vector<BYTE>& bytes = s.bytes[mip];
        const bool first = bytes.empty();
        if (first) bytes.resize(static_cast<size_t>(row) * rows);
        bool same = !first;
        for (UINT y = 0; y < rows; ++y) {
            const BYTE* const from = static_cast<const BYTE*>(m_data.pData) + static_cast<size_t>(y) * m_data.RowPitch;
            BYTE* const kept = bytes.data() + static_cast<size_t>(y) * row;
            if (same && !memcmp(kept, from, row)) continue;
            same = false;
            memcpy(kept, from, row);
        }
        if (!same) Forget(s);
    }

    // The GPU writes `resource` in another way than a whole copy.
    void Written(ID3D11Resource* resource) {
        for (Source& s : m_sources) {
            if (s.copy && (s.copy == resource || s.texture == resource)) Forget(s);
        }
    }

    // True: `to` already holds these bytes. Otherwise the caller copies them.
    bool Skip(ID3D11Resource* to, ID3D11Resource* from) {
        Source* const source = m_off || !to ? nullptr : Find(from);
        if (source && source->copy == to && source != m_mapped) return true;
        Written(to);
        if (source && source != m_mapped) {
            Forget(*source);
            to->AddRef();
            source->copy = to;
        }
        return false;
    }

    void Clear() {
        for (Source& s : m_sources) {
            Forget(s);
            if (s.texture) s.texture->Release();
            s = Source();
        }
        m_mapped = nullptr;
    }

    // The game can write textures unseen from now on.
    void Disable() { m_off = true; }
};
