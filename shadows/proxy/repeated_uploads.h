#pragma once
#include <d3d11.h>
#include <cstring>
#include <vector>

#include "config.h"
#include "pass_checks.h"

// The game copies a small index texture to the GPU every frame, though it rarely changes. This leaves out a copy from
// a small staging texture that holds the same bytes as at its last copy to the same place.
// Staging memory is very slow to read, so the game writes into plain memory instead, and only changed rows go on.
// Immediate context only.
class RepeatedUploads {
    static constexpr int kSources = 4, kMaxAdds = 256;
    static constexpr UINT kMaxSize = 36, kMips = 6;  // the bigger one, 64 wide, changes in most frames
    struct Mip {
        std::vector<BYTE> game, sent;  // what the game writes into; what the staging texture holds
        D3D11_MAPPED_SUBRESOURCE real = {};  // while mapped
    };
    struct Source {
        ID3D11Texture2D* texture = nullptr;
        ID3D11Resource* copy = nullptr;  // holds the same bytes, or null
        UINT height = 0;
        Mip mips[kMips];

        bool IsMapped() const {
            for (const Mip& m : mips) {
                if (m.real.pData) return true;
            }
            return false;
        }
    };
    Source m_sources[kSources];
    int m_next = 0, m_adds = 0;
    bool m_logged = false;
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
        if (kind != D3D11_RESOURCE_DIMENSION_TEXTURE2D || m_adds >= kMaxAdds) return nullptr;
        auto* texture = static_cast<ID3D11Texture2D*>(resource);
        D3D11_TEXTURE2D_DESC desc;
        texture->GetDesc(&desc);
        if (desc.Usage != D3D11_USAGE_STAGING || desc.CPUAccessFlags != D3D11_CPU_ACCESS_WRITE ||
            desc.Format != DXGI_FORMAT_R32G32B32A32_FLOAT || desc.Width > kMaxSize || desc.Height > kMaxSize ||
            desc.MipLevels > kMips || desc.ArraySize != 1 || desc.MiscFlags != 0) {
            return nullptr;
        }
        Source& oldest = m_sources[m_next];  // loading screens leave textures behind that never come again
        if (oldest.IsMapped()) return nullptr;
        m_next = (m_next + 1) % kSources;
        ++m_adds;
        Drop(oldest);
        texture->AddRef();
        oldest.texture = texture;
        oldest.height = desc.Height;
        return &oldest;
    }

    static void Forget(Source& s) {
        if (s.copy) s.copy->Release();
        s.copy = nullptr;
    }

    static void Drop(Source& s) {
        Forget(s);
        if (s.texture) s.texture->Release();
        s = Source();
    }

public:
    RepeatedUploads() = default;
    RepeatedUploads(const RepeatedUploads&) = delete;
    RepeatedUploads& operator=(const RepeatedUploads&) = delete;
    ~RepeatedUploads() {
        for (Source& s : m_sources) Drop(s);
    }

    // After a successful Map that can write. Gives the game our memory instead.
    void Mapped(ID3D11Resource* resource, UINT mip, D3D11_MAPPED_SUBRESOURCE* data) {
        if (m_off || !resource || !data || !data->pData) return;
        Source* source = Find(resource);
        if (!source) source = Add(resource);
        if (!source) return;
        Mip& m = source->mips[mip];
        const UINT rows = source->height >> mip ? source->height >> mip : 1;
        const size_t size = static_cast<size_t>(data->RowPitch) * rows;
        if (m.game.size() != size) {
            const BYTE* const now = static_cast<const BYTE*>(data->pData);
            m.game.assign(now, now + size);
            m.sent = m.game;
        }
        m.real = *data;
        data->pData = m.game.data();
    }

    // Before Unmap.
    void Unmapping(ID3D11Resource* resource, UINT mip) {
        Source* const source = Find(resource);
        if (!source || mip >= kMips || !source->mips[mip].real.pData) return;
        Mip& m = source->mips[mip];
        const size_t pitch = m.real.RowPitch;
        for (size_t at = 0; at < m.game.size(); at += pitch) {
            if (!memcmp(&m.sent[at], &m.game[at], pitch)) continue;
            memcpy(&m.sent[at], &m.game[at], pitch);
            memcpy(static_cast<BYTE*>(m.real.pData) + at, &m.game[at], pitch);
            Forget(*source);
        }
        m.real = {};
    }

    // The GPU writes `resource` in another way than a whole copy.
    void Written(ID3D11Resource* resource) {
        for (Source& s : m_sources) {
            if (s.texture && s.texture == resource) {
                Drop(s);
            } else if (s.copy && s.copy == resource) {
                Forget(s);
            }
        }
    }

    // True: `to` already holds these bytes. Otherwise the caller copies them.
    bool Skip(ID3D11DeviceContext* ctx, ID3D11Resource* to, ID3D11Resource* from) {
        if (!to) return false;
        Source* const source = m_off ? nullptr : Find(from);
        if (source && source->copy == to) {
            if (!m_logged) ProxyLog(2, "Repeated upload: first one left out");
            m_logged = true;
            return true;
        }
        Written(to);
        if (source) {
            Forget(*source);
            if (pass_checks::EnginePredicates(ctx)) return false;  // the GPU may leave this copy out
            to->AddRef();
            source->copy = to;
        }
        return false;
    }

    // Lets go of the textures. One the game is still writing keeps its memory.
    void Clear() {
        for (Source& s : m_sources) {
            Forget(s);
            if (!s.IsMapped()) Drop(s);
        }
    }

    // The game can write textures unseen from now on.
    void Disable() { m_off = true; }
};
