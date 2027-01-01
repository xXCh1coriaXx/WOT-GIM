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
    static constexpr int kSources = 16, kCopies = 8;
    static constexpr UINT kMinSize = 8192;  // the bones take 12288 bytes, now and then 16384; the small ones less than 6000
    static constexpr UINT kSlots = D3D11_COMMONSHADER_CONSTANT_BUFFER_API_SLOT_COUNT;
    struct Source {
        ID3D11Buffer* copies[kCopies];  // [0] is the game's own. The reference keeps its address from being used again
        int current;                    // the copy that holds what the game wrote last
        bool mapped, noCopies;
        bool copied;                    // the graphics card may still have to fill [0]
        uint16_t slots[kStages];        // where the game has it bound
        uint16_t everVs, everOther;     // for the log: every slot it was ever bound in
    };
    Source m_sources[kSources] = {};
    volatile LONG m_count = 0;  // published after its source is written: the game creates buffers on any thread
    volatile LONG m_off = 0;
    volatile LONG m_settled = 0;  // off, and every buffer of the game is bound and up to date
    SRWLOCK m_lock = SRWLOCK_INIT;
    volatile DWORD m_thread = 0;  // of the last Map
    uint64_t m_discards = 0, m_others = 0, m_settles = 0;  // for the log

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

    // A write with NO_OVERWRITE does not wait for the graphics card: a copy still to come would undo it.
    static void WaitForCopy(ID3D11DeviceContext* ctx, Source& s) {
        if (!s.copied) return;
        s.copied = false;
        ID3D11Device* device = nullptr;
        ctx->GetDevice(&device);
        const D3D11_QUERY_DESC desc{D3D11_QUERY_EVENT, 0};
        ID3D11Query* done = nullptr;
        if (SUCCEEDED(device->CreateQuery(&desc, &done))) {
            ctx->End(done);
            while (ctx->GetData(done, nullptr, 0, 0) == S_FALSE) SwitchToThread();
            done->Release();
        }
        device->Release();
    }

    void Settle(ID3D11DeviceContext* ctx, Source& s) {
        if (s.mapped) return;
        if (!s.current) {
            if (Off()) WaitForCopy(ctx, s);  // put back while still on, without waiting
            return;
        }
        ID3D11Predicate* predicate = nullptr;  // the game may have told the graphics card to skip copies for now
        BOOL skipIf = FALSE;
        ctx->GetPredication(&predicate, &skipIf);
        if (predicate) ctx->SetPredication(nullptr, FALSE);
        ctx->CopyResource(s.copies[0], s.copies[s.current]);
        if (predicate) {
            ctx->SetPredication(predicate, skipIf);
            predicate->Release();
        }
        ++m_settles;
        s.copied = true;
        Use(ctx, s, 0);
        if (Off()) WaitForCopy(ctx, s);  // the next write may go unseen
    }

    // On the thread that uses the context, once the feature is off.
    void Stop(ID3D11DeviceContext* ctx) {
        if (m_settled) return;
        bool settled = true;
        for (int i = 0, n = Count(); i < n; ++i) {
            Settle(ctx, m_sources[i]);
            settled &= !m_sources[i].current;  // a mapped one waits for its Unmap
        }
        if (settled) __atomic_store_n(&m_settled, 1, __ATOMIC_RELEASE);
    }

public:
    // What to bind in place of what the game binds.
    class Binding {
    public:
        Binding(BoneUploads* uploads, ID3D11DeviceContext* ctx, Stage stage, UINT start, UINT count,
                ID3D11Buffer* const* buffers)
            : m_use(buffers) {
            if (uploads && uploads->Off()) uploads->Stop(ctx);
            if (!uploads || !buffers || start >= kSlots || count > kSlots - start) return;
            const UINT range = ((1u << count) - 1) << start;
            for (int i = 0, n = uploads->Count(); i < n; ++i) {
                Source& s = uploads->m_sources[i];
                UINT hits = 0;
                for (UINT k = 0; k < count; ++k) {
                    if (buffers[k] == s.copies[0]) hits |= 1u << (start + k);
                }
                s.slots[stage] = static_cast<uint16_t>((s.slots[stage] & ~range) | hits);
                if (!hits) continue;
                (stage == VS ? s.everVs : s.everOther) |= static_cast<uint16_t>(hits);
                if (!s.current) continue;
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
        } else {
            ProxyLog(1, "SpreadBoneUploads: more than %d large buffers, this one stays as it is", kSources);
        }
        ReleaseSRWLockExclusive(&m_lock);
    }

    // Returns false if the resource is not one of these buffers.
    bool Map(ID3D11DeviceContext* ctx, ID3D11Resource* resource, UINT subresource, D3D11_MAP type, UINT flags,
             D3D11_MAPPED_SUBRESOURCE* out, HRESULT* hr) {
        Source* s = Find(resource);
        if (!s) return false;
        // Locked, so that Disable on another thread sees this thread, or this thread sees that the feature is off.
        const DWORD thread = GetCurrentThreadId();
        if (m_thread != thread) __atomic_exchange_n(&m_thread, thread, __ATOMIC_SEQ_CST);
        const bool off = Off();
        int copy = s->current;
        if (type == D3D11_MAP_WRITE_DISCARD && !subresource && out && !s->mapped) {
            copy = !off && MakeCopies(*s) ? (copy + 1) % kCopies : 0;
        } else {
            ++m_others;
            if (!copy && type != D3D11_MAP_WRITE_DISCARD) WaitForCopy(ctx, *s);
        }
        *hr = ctx->Map(s->copies[copy], subresource, type, flags, out);
        if (FAILED(*hr)) return true;
        s->mapped = true;
        if (!copy) s->copied = false;  // waited for, or a fresh one after a discard
        if (copy != s->current) Use(ctx, *s, copy);
        if (copy && ((++m_discards & 0xFFFFF) == 0 || m_discards == 1000)) {
            ProxyLog(1, "SpreadBoneUploads: %llu writes, %llu maps of another type, put back %llu times",
                     static_cast<unsigned long long>(m_discards), static_cast<unsigned long long>(m_others),
                     static_cast<unsigned long long>(m_settles));
            for (int i = 0, n = Count(); i < n; ++i) {
                D3D11_BUFFER_DESC desc;
                m_sources[i].copies[0]->GetDesc(&desc);
                ProxyLog(1, "SpreadBoneUploads: %u bytes, bound in vertex shader slots %04x, in other shaders %04x",
                         desc.ByteWidth, m_sources[i].everVs, m_sources[i].everOther);
            }
        }
        return true;
    }

    bool Unmap(ID3D11DeviceContext* ctx, ID3D11Resource* resource, UINT subresource) {
        Source* s = Find(resource);
        if (!s) return false;
        ctx->Unmap(s->copies[s->current], subresource);
        if (!subresource) s->mapped = false;
        if (Off()) Stop(ctx);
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

    // Before the game can use the buffers unseen. False: not yet. Only the thread that uses the context may put the
    // game's buffers back, and does so the next time it binds a constant buffer or ends a write.
    bool Disable(ID3D11DeviceContext* ctx) {
        __atomic_exchange_n(&m_off, 1, __ATOMIC_SEQ_CST);
        if (!m_thread || !ctx) return true;  // no write was moved yet, and none will be
        if (m_thread == GetCurrentThreadId()) Stop(ctx);
        return __atomic_load_n(&m_settled, __ATOMIC_ACQUIRE) != 0;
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
