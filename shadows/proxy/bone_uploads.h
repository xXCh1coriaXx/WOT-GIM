#pragma once
#include <d3d11.h>

#include "config.h"

// The game sends the bones of every vehicle through one dynamic constant buffer, which it discards thousands of times a
// frame in a big battle. The AMD driver then runs out of fresh memory for that one buffer and waits. This spreads the
// writes over several copies: each discard goes to the next copy, which takes the buffer's place wherever it is bound.
// The game only ever sees its own buffer. Immediate context only.
class BoneUploads {
public:
    enum Stage { VS, PS, GS, HS, DS, CS, kStages };

private:
    static constexpr int kSources = 4, kCopies = 8;
    static constexpr UINT kMinSize = 8192;  // the bones take 12288 bytes, every other one less than 6000
    static constexpr UINT kSlots = D3D11_COMMONSHADER_CONSTANT_BUFFER_API_SLOT_COUNT;
    struct Source {
        ID3D11Buffer* copies[kCopies];  // [0] is the game's own. The reference keeps its address from being used again
        int current;                    // the copy that holds what the game wrote last
        bool mapped, noCopies;
        uint16_t slots[kStages];        // where the game has it bound
    };
    Source m_sources[kSources] = {};
    volatile LONG m_count = 0;  // published after its source is written: the game creates buffers on any thread
    volatile LONG m_off = 0;
    SRWLOCK m_lock = SRWLOCK_INIT;
    DWORD m_thread = 0;
    uint64_t m_discards = 0;

    int Count() const { return static_cast<int>(__atomic_load_n(&m_count, __ATOMIC_ACQUIRE)); }
    bool Off() const { return __atomic_load_n(&m_off, __ATOMIC_ACQUIRE) != 0; }

    Source* Find(const ID3D11Resource* resource) {
        for (int i = 0, n = Count(); i < n; ++i) {
            if (m_sources[i].copies[0] == resource) return &m_sources[i];
        }
        return nullptr;
    }

    static bool MakeCopies(Source& s) {
        if (s.copies[1]) return true;
        if (s.noCopies) return false;
        D3D11_BUFFER_DESC desc;
        s.copies[0]->GetDesc(&desc);
        ID3D11Device* device = nullptr;
        s.copies[0]->GetDevice(&device);
        for (int i = 1; i < kCopies && !s.noCopies; ++i) {
            s.noCopies = FAILED(device->CreateBuffer(&desc, nullptr, &s.copies[i]));
        }
        device->Release();
        if (s.noCopies) ReleaseCopies(s);
        ProxyLog(1, "SpreadBoneUploads: %s for a buffer of %u bytes", s.noCopies ? "no memory" : "8 copies", desc.ByteWidth);
        return !s.noCopies;
    }

    static void ReleaseCopies(Source& s) {
        for (int i = 1; i < kCopies; ++i) {
            if (s.copies[i]) s.copies[i]->Release();
            s.copies[i] = nullptr;
        }
    }

    // Puts a copy in the buffer's place, wherever the game has it bound.
    static void Use(ID3D11DeviceContext* ctx, Source& s, int copy) {
        s.current = copy;
        ID3D11Buffer* const* buffer = &s.copies[copy];
        for (int stage = 0; stage < kStages; ++stage) {
            for (UINT bits = s.slots[stage]; bits; bits &= bits - 1) {
                const UINT slot = static_cast<UINT>(__builtin_ctz(bits));
                switch (stage) {
                case VS: ctx->VSSetConstantBuffers(slot, 1, buffer); break;
                case PS: ctx->PSSetConstantBuffers(slot, 1, buffer); break;
                case GS: ctx->GSSetConstantBuffers(slot, 1, buffer); break;
                case HS: ctx->HSSetConstantBuffers(slot, 1, buffer); break;
                case DS: ctx->DSSetConstantBuffers(slot, 1, buffer); break;
                case CS: ctx->CSSetConstantBuffers(slot, 1, buffer); break;
                }
            }
        }
    }

    static void Settle(ID3D11DeviceContext* ctx, Source& s) {
        if (!s.current || s.mapped) return;
        ctx->CopyResource(s.copies[0], s.copies[s.current]);
        Use(ctx, s, 0);
    }

public:
    // What to bind in place of what the game binds.
    class Binding {
    public:
        Binding(BoneUploads* uploads, Stage stage, UINT start, UINT count, ID3D11Buffer* const* buffers) : m_use(buffers) {
            if (!uploads || !buffers || start >= kSlots || count > kSlots - start) return;
            const UINT range = ((1u << count) - 1) << start;
            for (int i = 0, n = uploads->Count(); i < n; ++i) {
                Source& s = uploads->m_sources[i];
                UINT hits = 0;
                for (UINT k = 0; k < count; ++k) {
                    if (buffers[k] == s.copies[0]) hits |= 1u << (start + k);
                }
                s.slots[stage] = static_cast<uint16_t>((s.slots[stage] & ~range) | hits);
                if (!hits || !s.current) continue;
                if (m_use == buffers) {
                    for (UINT k = 0; k < count; ++k) m_own[k] = buffers[k];
                    m_use = m_own;
                }
                for (UINT k = 0; k < count; ++k) {
                    if (hits >> (start + k) & 1) m_own[k] = s.copies[s.current];
                }
            }
        }
        operator ID3D11Buffer* const*() const { return m_use; }

    private:
        ID3D11Buffer* const* m_use;
        ID3D11Buffer* m_own[kSlots];
    };

    void Created(const D3D11_BUFFER_DESC& desc, ID3D11Buffer* buffer) {
        if (desc.Usage != D3D11_USAGE_DYNAMIC || desc.BindFlags != D3D11_BIND_CONSTANT_BUFFER || desc.MiscFlags ||
            desc.ByteWidth < kMinSize) {
            return;
        }
        AcquireSRWLockExclusive(&m_lock);
        if (m_count < kSources) {
            buffer->AddRef();
            m_sources[m_count].copies[0] = buffer;
            __atomic_store_n(&m_count, m_count + 1, __ATOMIC_RELEASE);
        }
        ReleaseSRWLockExclusive(&m_lock);
    }

    // Returns false if the resource is not one of these buffers.
    bool Map(ID3D11DeviceContext* ctx, ID3D11Resource* resource, UINT subresource, D3D11_MAP type, UINT flags,
             D3D11_MAPPED_SUBRESOURCE* out, HRESULT* hr) {
        Source* s = Find(resource);
        if (!s) return false;
        m_thread = GetCurrentThreadId();
        int copy = s->current;
        if (type == D3D11_MAP_WRITE_DISCARD && !subresource && out && !s->mapped) {
            copy = !Off() && MakeCopies(*s) ? (copy + 1) % kCopies : 0;
        } else if (Off()) {
            Settle(ctx, *s);
            copy = s->current;
        }
        *hr = ctx->Map(s->copies[copy], subresource, type, flags, out);
        if (FAILED(*hr)) return true;
        s->mapped = true;
        if (copy != s->current) Use(ctx, *s, copy);
        if (copy && ((++m_discards & 0xFFFFF) == 0 || m_discards == 1000)) {
            ProxyLog(1, "SpreadBoneUploads: %llu writes", static_cast<unsigned long long>(m_discards));
        }
        return true;
    }

    bool Unmap(ID3D11DeviceContext* ctx, ID3D11Resource* resource, UINT subresource) {
        Source* s = Find(resource);
        if (!s) return false;
        ctx->Unmap(s->copies[s->current], subresource);
        if (!subresource) s->mapped = false;
        if (Off()) Settle(ctx, *s);
        return true;
    }

    // Before the game uses a resource in any other way.
    void BeforeUse(ID3D11DeviceContext* ctx, ID3D11Resource* resource) {
        if (Source* s = Find(resource)) Settle(ctx, *s);
    }
    // Before a command list, which may use any of them.
    void BeforeAnyUse(ID3D11DeviceContext* ctx) {
        for (int i = 0, n = Count(); i < n; ++i) Settle(ctx, m_sources[i]);
    }

    // The game asked what is bound: it must get its own buffer.
    void Bound(UINT count, ID3D11Buffer** buffers) {
        for (UINT k = 0; buffers && k < count; ++k) {
            for (int i = 0, n = Count(); buffers[k] && i < n; ++i) {
                Source& s = m_sources[i];
                if (!s.current || buffers[k] != s.copies[s.current]) continue;
                s.copies[0]->AddRef();
                buffers[k]->Release();
                buffers[k] = s.copies[0];
                break;
            }
        }
    }

    void StateCleared() {
        for (int i = 0, n = Count(); i < n; ++i) {
            for (uint16_t& slots : m_sources[i].slots) slots = 0;
        }
    }

    // The game can use the buffers unseen from now on.
    void Disable() { __atomic_store_n(&m_off, 1, __ATOMIC_RELEASE); }
    // The same, with the context at hand. Another thread must not touch it: then the next write does this.
    void DisableNow(ID3D11DeviceContext* ctx) {
        Disable();
        if (m_thread == GetCurrentThreadId()) BeforeAnyUse(ctx);
    }

    void Release() {
        for (int i = 0, n = Count(); i < n; ++i) {
            ReleaseCopies(m_sources[i]);
            m_sources[i].copies[0]->Release();
            m_sources[i] = {};
        }
        m_count = 0;
    }
};
