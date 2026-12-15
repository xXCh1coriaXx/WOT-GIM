#pragma once
#include <stdint.h>
#include <immintrin.h>

namespace playlist {
inline uint8_t* Link(uint8_t* node, unsigned offset) {
    return *reinterpret_cast<uint8_t**>(node + offset);
}

// Both #1011 variants read the outgoing link *after* possible timeline cleanup.
template<unsigned Offset, class Cleanup>
inline void MarkTail(uint8_t* node, Cleanup cleanup) {
    auto* cur = Link(node, Offset);
    while (cur) {
        auto* next = Link(cur, Offset);
        if (next) {
            _mm_prefetch(reinterpret_cast<const char*>(next + Offset), _MM_HINT_T0);
            _mm_prefetch(reinterpret_cast<const char*>(next + 0x6d), _MM_HINT_T0);
        }
        auto* sub = cur + cur[0x6d] * 4u;
        if (!(sub[0x34] & 2)) {
            sub[0x34] |= 2;
        }
        if ((cur[0x6b] & 4) && (sub[0x68] & 2)) {
            cleanup(sub);
            sub[0x68] &= ~2u;
            next = Link(cur, Offset);
        }
        cur = next;
    }
}
} // namespace playlist
