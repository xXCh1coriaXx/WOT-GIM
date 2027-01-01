#pragma once
#include <d3d11.h>
#include <emmintrin.h>
#include <malloc.h>
#include <stdint.h>
#include <x86intrin.h>
#include <cstring>
#include <new>

#include "config.h"

// The game rewrites thousands of constant buffers per frame with Map(WRITE_DISCARD), often with the bytes they already
// hold. Each of these maps takes new memory from the driver, which makes the game wait once it runs out.
// The game and the proxy's own patches get plain memory instead. Unmap leaves the driver alone when nothing changed, and
// otherwise maps, copies and unmaps in one go. Plain memory is also fast to read; the driver's is not.
// Immediate context only, on its thread, except for the notifiers.
struct ConstantCounters {
    uint64_t maps, bytes;            // discards served from plain memory
    uint64_t same, sameBytes;        // of these, left out
    uint64_t realMaps, realTicks;    // Map calls on the driver, and their time in TSC ticks (LogLevel 1 and up)
    uint64_t failed;                 // of these, refused by the driver
    uint64_t frames;                 // ClearState calls
    uint64_t buffers, memory;        // shadowed now, and the memory for them
};
extern ConstantCounters g_constantCounters;  // dllmain logs the totals; a profiler may read them from outside

class ConstantShadow {
    static constexpr UINT kBuckets = 4096, kMaxBuffers = 8192, kMaxSize = 65536;
    static constexpr uint64_t kMaxMemory = 64u << 20;

    struct Entry {
        ID3D11Resource* buffer;
        Entry *next, *nextDead;
        uint8_t *game, *sent;  // what the game writes into; what the GPU's buffer holds if epoch is the current one
        UINT size;
        uint32_t epoch;
        uint32_t changed;  // writes sent in a row
        bool mapped;
        bool refused;   // the driver refused the last real map: the next one goes straight to it, so the game sees why
        bool skipped;   // left out since the last real map
        bool excluded;  // mapped with NO_OVERWRITE once
    };

    // Shared with every notifier: a buffer can outlive this object, which then closes the link.
    struct Link {
        volatile LONG ref = 1;
        SRWLOCK lock = SRWLOCK_INIT;
        bool open = true;
        Entry* dead = nullptr;
        void Release() {
            if (InterlockedDecrement(&ref) == 0) delete this;
        }
    };

    // Held by the buffer as private data, so it goes with the buffer, on any thread and before its address is used again.
    class Notifier final : public IUnknown {
    public:
        Notifier(Link* link, Entry* entry) : m_link(link), m_entry(entry) { InterlockedIncrement(&link->ref); }
        HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void** out) override {
            static constexpr GUID kUnknown = {0, 0, 0, {0xC0, 0, 0, 0, 0, 0, 0, 0x46}};
            if (!out) return E_POINTER;
            const bool ok = memcmp(&riid, &kUnknown, sizeof(GUID)) == 0;
            *out = ok ? static_cast<IUnknown*>(this) : nullptr;
            if (ok) AddRef();
            return ok ? S_OK : E_NOINTERFACE;
        }
        ULONG STDMETHODCALLTYPE AddRef() override { return static_cast<ULONG>(InterlockedIncrement(&m_ref)); }
        ULONG STDMETHODCALLTYPE Release() override {
            const LONG left = InterlockedDecrement(&m_ref);
            if (left == 0) {
                AcquireSRWLockExclusive(&m_link->lock);
                if (m_link->open) {
                    m_entry->nextDead = m_link->dead;
                    __atomic_store_n(&m_link->dead, m_entry, __ATOMIC_RELEASE);
                }
                ReleaseSRWLockExclusive(&m_link->lock);
                m_link->Release();
                delete this;
            }
            return static_cast<ULONG>(left);
        }

    private:
        ~Notifier() = default;
        volatile LONG m_ref = 1;
        Link* m_link;
        Entry* m_entry;
    };

    Entry* m_table[kBuckets] = {};
    Entry* m_last = nullptr;  // Unmap mostly follows its Map
    Link* m_link = new (std::nothrow) Link;
    uint32_t m_epoch = 1;  // an entry with another one: the GPU's bytes are not known
    bool m_off = false;
    const bool m_timed = GetProxyConfig().logLevel >= 1;
    ConstantCounters m_reported = {};
    uint64_t m_reportTsc = 0;
    LARGE_INTEGER m_reportTime = {};

    static UINT Bucket(const void* p) {
        return static_cast<UINT>((reinterpret_cast<uintptr_t>(p) >> 4) * 0x9E3779B97F4A7C15ull >> 52);
    }

    void DropDead() {
        AcquireSRWLockExclusive(&m_link->lock);
        Entry* dead = m_link->dead;
        m_link->dead = nullptr;
        ReleaseSRWLockExclusive(&m_link->lock);
        m_last = nullptr;
        while (dead) {
            Entry* const e = dead;
            dead = e->nextDead;
            for (Entry** at = &m_table[Bucket(e->buffer)]; *at; at = &(*at)->next) {
                if (*at != e) continue;
                *at = e->next;
                break;
            }
            --g_constantCounters.buffers;
            g_constantCounters.memory -= 2 * e->size;
            _aligned_free(e);
        }
    }

    Entry* Find(ID3D11Resource* resource) {
        if (!m_link || !resource) return nullptr;
        if (__atomic_load_n(&m_link->dead, __ATOMIC_ACQUIRE)) DropDead();
        if (m_last && m_last->buffer == resource) return m_last;
        for (Entry* e = m_table[Bucket(resource)]; e; e = e->next) {
            if (e->buffer == resource) return m_last = e;
        }
        return nullptr;
    }

    Entry* Add(ID3D11Resource* resource) {
        static constexpr GUID kNotifier = {0x5b0e1c8a, 0x7c52, 0x4f0e, {0x9a, 0x41, 0x2d, 0x6c, 0x1f, 0x83, 0xb7, 0x0c}};
        D3D11_RESOURCE_DIMENSION kind;
        resource->GetType(&kind);
        if (kind != D3D11_RESOURCE_DIMENSION_BUFFER) return nullptr;
        D3D11_BUFFER_DESC desc;
        static_cast<ID3D11Buffer*>(resource)->GetDesc(&desc);
        if (desc.Usage != D3D11_USAGE_DYNAMIC || desc.BindFlags != D3D11_BIND_CONSTANT_BUFFER || desc.ByteWidth > kMaxSize ||
            desc.ByteWidth % 16 || g_constantCounters.buffers >= kMaxBuffers ||
            g_constantCounters.memory + 2 * desc.ByteWidth > kMaxMemory) {
            return nullptr;
        }
        constexpr size_t kHeader = (sizeof(Entry) + 63) & ~size_t{63};
        auto* const memory = static_cast<uint8_t*>(_aligned_malloc(kHeader + 2 * desc.ByteWidth, 64));
        if (!memory) return nullptr;
        memset(memory, 0, kHeader + 2 * desc.ByteWidth);
        auto* const e = reinterpret_cast<Entry*>(memory);
        auto* const notifier = new (std::nothrow) Notifier(m_link, e);
        if (!notifier) {
            _aligned_free(memory);
            return nullptr;
        }
        Entry*& first = m_table[Bucket(resource)];
        *e = {resource, first, nullptr, memory + kHeader, memory + kHeader + desc.ByteWidth, desc.ByteWidth, 0, 0, false, false, false, false};
        first = e;
        ++g_constantCounters.buffers;
        g_constantCounters.memory += 2 * desc.ByteWidth;
        const bool kept = SUCCEEDED(resource->SetPrivateDataInterface(kNotifier, notifier));
        notifier->Release();  // not kept: this drops the entry again at the next Find
        return kept ? m_last = e : nullptr;
    }

    HRESULT RealMap(ID3D11DeviceContext* ctx, ID3D11Resource* resource, D3D11_MAPPED_SUBRESOURCE* out) {
        const uint64_t from = m_timed ? __rdtsc() : 0;
        const HRESULT hr = ctx->Map(resource, 0, D3D11_MAP_WRITE_DISCARD, 0, out);
        if (m_timed) g_constantCounters.realTicks += __rdtsc() - from;
        ++g_constantCounters.realMaps;
        g_constantCounters.failed += FAILED(hr);
        return hr;
    }

    void Send(ID3D11DeviceContext* ctx, Entry* e) {
        D3D11_MAPPED_SUBRESOURCE real = {};
        e->refused = FAILED(RealMap(ctx, e->buffer, &real)) || !real.pData;
        e->epoch = 0;
        if (e->refused) return;
        memcpy(real.pData, e->game, e->size);
        ctx->Unmap(e->buffer, 0);
        e->skipped = false;
        // A buffer that always changes is compared only now and then, to save the second copy.
        const uint32_t before = e->changed++;
        if (before >= 16 && before % 64) return;
        memcpy(e->sent, e->game, e->size);
        e->epoch = m_epoch;
    }

public:
    ConstantShadow() = default;
    ConstantShadow(const ConstantShadow&) = delete;
    ConstantShadow& operator=(const ConstantShadow&) = delete;
    ~ConstantShadow() {
        if (!m_link) return;
        AcquireSRWLockExclusive(&m_link->lock);
        m_link->open = false;
        ReleaseSRWLockExclusive(&m_link->lock);
        m_link->Release();
        for (Entry* e : m_table) {
            while (e) {
                Entry* const next = e->next;
                --g_constantCounters.buffers;
                g_constantCounters.memory -= 2 * e->size;
                _aligned_free(e);
                e = next;
            }
        }
    }

    // Both 16-byte aligned, and the size is a multiple of 16.
    static bool Same(const uint8_t* a, const uint8_t* b, size_t size) {
        const auto differs = [&](size_t at) {
            return _mm_xor_si128(_mm_load_si128(reinterpret_cast<const __m128i*>(a + at)),
                                 _mm_load_si128(reinterpret_cast<const __m128i*>(b + at)));
        };
        const __m128i zero = _mm_setzero_si128();
        size_t i = 0;
        for (; i + 64 <= size; i += 64) {
            const __m128i any = _mm_or_si128(_mm_or_si128(differs(i), differs(i + 16)), _mm_or_si128(differs(i + 32), differs(i + 48)));
            if (_mm_movemask_epi8(_mm_cmpeq_epi8(any, zero)) != 0xffff) return false;
        }
        for (; i < size; i += 16) {
            if (_mm_movemask_epi8(_mm_cmpeq_epi8(differs(i), zero)) != 0xffff) return false;
        }
        return true;
    }

    // The game can use the buffers unseen from here on. A buffer it has mapped now is still finished by Unmap.
    void Disable() { m_off = true; }

    // Map(resource, 0, WRITE_DISCARD, 0, out). False: not ours, map it as usual.
    bool Map(ID3D11DeviceContext* ctx, ID3D11Resource* resource, D3D11_MAPPED_SUBRESOURCE* out, HRESULT* hr) {
        if (m_off || !resource) return false;
        Entry* e = Find(resource);
        if (!e && m_link) e = Add(resource);
        if (!e || e->excluded) return false;
        *hr = S_OK;
        if (e->refused) {
            *hr = RealMap(ctx, resource, out);
            e->refused = FAILED(*hr);
            return true;
        }
        e->mapped = true;
        *out = {e->game, e->size, e->size};
        ++g_constantCounters.maps;
        g_constantCounters.bytes += e->size;
        return true;
    }

    // False: not mapped by Map() above, unmap it as usual.
    bool Unmap(ID3D11DeviceContext* ctx, ID3D11Resource* resource) {
        Entry* const e = Find(resource);
        if (!e || !e->mapped) return false;
        e->mapped = false;
        if (e->epoch == m_epoch && Same(e->game, e->sent, e->size)) {
            e->skipped = true;
            e->changed = 0;
            ++g_constantCounters.same;
            g_constantCounters.sameBytes += e->size;
        } else {
            Send(ctx, e);
        }
        return true;
    }

    // Before a map with NO_OVERWRITE: the game then counts on its last discard having given it unused memory.
    void BeforeNoOverwrite(ID3D11DeviceContext* ctx, ID3D11Resource* resource) {
        Entry* const e = Find(resource);
        if (!e || e->excluded || e->mapped) return;
        if (e->skipped && e->epoch == m_epoch) {
            memcpy(e->game, e->sent, e->size);
            Send(ctx, e);
        }
        e->excluded = true;
    }

    // The buffer was written in another way.
    void Written(ID3D11Resource* resource) {
        if (Entry* const e = Find(resource)) e->epoch = 0;
    }
    // Any buffer may have been.
    void AllWritten() {
        if (++m_epoch == 0) m_epoch = 1;  // a game would need years
    }

    // ClearState. Logs the averages of every ten seconds or so.
    void EndFrame() {
        ConstantCounters& c = g_constantCounters;
        if (++c.frames % 256 || GetProxyConfig().logLevel < 1) return;
        LARGE_INTEGER now, hz;
        QueryPerformanceCounter(&now);
        QueryPerformanceFrequency(&hz);
        const uint64_t tsc = __rdtsc();
        const double seconds = static_cast<double>(now.QuadPart - m_reportTime.QuadPart) / static_cast<double>(hz.QuadPart);
        if (m_reportTsc && seconds < 10) return;
        if (m_reportTsc && c.maps > m_reported.maps) {
            const double frames = static_cast<double>(c.frames - m_reported.frames), maps = static_cast<double>(c.maps - m_reported.maps);
            ProxyLog(1, "Constant buffers: %.0f frames, per frame %.1f discards, %.1f KB, %.1f real maps taking %.3f ms; "
                        "left out %.1f%% of discards, %.1f%% of bytes; refused %llu; shadowed %llu buffers, %.1f KB",
                     frames, maps / frames, static_cast<double>(c.bytes - m_reported.bytes) / frames / 1024,
                     static_cast<double>(c.realMaps - m_reported.realMaps) / frames,
                     static_cast<double>(c.realTicks - m_reported.realTicks) / static_cast<double>(tsc - m_reportTsc) * seconds * 1000 / frames,
                     static_cast<double>(c.same - m_reported.same) / maps * 100,
                     static_cast<double>(c.sameBytes - m_reported.sameBytes) / static_cast<double>(c.bytes - m_reported.bytes) * 100,
                     static_cast<unsigned long long>(c.failed), static_cast<unsigned long long>(c.buffers),
                     static_cast<double>(c.memory) / 1024);
        }
        m_reported = c;
        m_reportTsc = tsc;
        m_reportTime = now;
    }
};
