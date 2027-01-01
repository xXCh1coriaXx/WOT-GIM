#pragma once
// The game looks up a pipeline state for every draw it records, by an FNV-1a hash over the shader switches. FNV takes
// one byte at a time, each waiting for the one before: about 4 cycles a byte. The same few blobs come back all the
// time, so each thread keeps the last ones with their hash. A blob is compared in full, so the result is always FNV's.
#include <emmintrin.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <windows.h>

namespace key_hash {

inline uint64_t Fnv1a(const uint8_t* p, size_t n) {
    uint64_t h = 0xcbf29ce484222325ull;
    for (size_t i = 0; i < n; ++i) h = (h ^ p[i]) * 0x100000001b3ull;
    return h;
}

// For one thread. All zero is an empty one.
class Memo {
    static constexpr size_t kSets = 128, kMin = 16;

    struct Entry {
        uint64_t hash;
        uint32_t size;  // 0: unused
        uint32_t newer;  // in the first entry of a set: the one written last
        uint8_t data[496];
    };
    static_assert(sizeof(Entry) == 512, "entries should start on a cache line");

    alignas(64) Entry m_sets[kSets][2];

    static uint64_t Load(const uint8_t* p) {
        uint64_t v;
        memcpy(&v, p, sizeof(v));
        return v;
    }

    static uint64_t Fold(uint64_t a, uint64_t b) {
        const auto product = static_cast<unsigned __int128>(a) * b;
        return static_cast<uint64_t>(product) ^ static_cast<uint64_t>(product >> 64);
    }

    // Any good spread will do: it only picks the set.
    static size_t SetOf(const uint8_t* p, size_t n) {
        uint64_t sum = n, a = 0x9e3779b97f4a7c15ull;
        for (size_t i = 0; i + 16 < n; i += 16, a += 0x632be59bd9b4e01aull) {
            sum += Fold(Load(p + i) ^ a, Load(p + i + 8) ^ 0xe7037ed1a0b428dbull);
        }
        sum += Fold(Load(p + n - 16) ^ 0x8ebc6af09c88c6e3ull, Load(p + n - 8) ^ 0x589965cc75374cc3ull);
        return (sum ^ sum >> 32) % kSets;
    }

    static bool Same(const Entry& e, const uint8_t* p, size_t n) {
        if (e.size != n) return false;
        auto differ = [&](size_t i) {
            return _mm_xor_si128(_mm_loadu_si128(reinterpret_cast<const __m128i*>(e.data + i)),
                                 _mm_loadu_si128(reinterpret_cast<const __m128i*>(p + i)));
        };
        __m128i all = differ(n - 16);
        for (size_t i = 0; i + 16 < n; i += 16) all = _mm_or_si128(all, differ(i));
        return _mm_movemask_epi8(_mm_cmpeq_epi8(all, _mm_setzero_si128())) == 0xffff;
    }

public:
    static constexpr size_t kMax = sizeof(Entry::data);

    uint64_t Hash(const uint8_t* p, size_t n) {
        if (n < kMin || n > kMax) return Fnv1a(p, n);
        Entry* set = m_sets[SetOf(p, n)];
        if (Same(set[0], p, n)) return set[0].hash;
        if (Same(set[1], p, n)) return set[1].hash;
        const uint32_t oldest = set[0].newer ^ 1;
        set[0].newer = oldest;
        Entry& e = set[oldest];
        memcpy(e.data, p, n);
        e.size = static_cast<uint32_t>(n);
        return e.hash = Fnv1a(e.data, n);
    }
};

inline volatile LONG g_memos = 0;
inline thread_local Memo* t_memo = nullptr;
inline thread_local bool t_asked = false;

__attribute__((noinline)) inline void MakeMemo() {
    t_asked = true;
    // Never freed: the main thread and the workers record, and they live as long as the game.
    if (InterlockedIncrement(&g_memos) > 32) return;
    t_memo = static_cast<Memo*>(VirtualAlloc(nullptr, sizeof(Memo), MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE));
}

// FNV-1a, out of this thread's memory if it can.
inline uint64_t Remembered(const uint8_t* p, size_t n) {
    if (!t_asked) MakeMemo();
    return t_memo ? t_memo->Hash(p, n) : Fnv1a(p, n);
}

} // namespace key_hash
