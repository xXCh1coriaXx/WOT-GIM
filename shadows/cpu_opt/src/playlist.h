#pragma once
#include <stdint.h>
#include <immintrin.h>

namespace playlist {
inline uint8_t* Link(uint8_t* node, unsigned offset) {
    return *reinterpret_cast<uint8_t**>(node + offset);
}

inline void Prefetch(const uint8_t* p) { _mm_prefetch(reinterpret_cast<const char*>(p), _MM_HINT_T0); }

// These lists rarely change, but each node is a cache miss that hides the next one. The order of the last walk tells
// which nodes come next. It is only a prefetch hint, never dereferenced: a stale entry costs nothing but the hint.
class WalkOrder {
public:
    // Call for every node in turn; returns the node expected a few steps later, or null.
    const uint8_t* Visit(const uint8_t* node) {
        if (at_ >= kMax) return nullptr;
        if (nodes_[at_] != node) nodes_[at_] = node;
        const unsigned ahead = ++at_ + kAhead - 1;
        return ahead < kMax ? nodes_[ahead] : nullptr;
    }

    // One order per list owner. An owner without a slot takes over the oldest one.
    template<unsigned Slots>
    static WalkOrder& Begin(WalkOrder (&orders)[Slots], unsigned& oldest, const void* owner) {
        WalkOrder* order = nullptr;
        for (auto& o : orders) if (o.owner_ == owner) order = &o;
        if (!order) {
            order = &orders[oldest];
            oldest = (oldest + 1) % Slots;
            order->owner_ = owner;
        }
        order->at_ = 0;
        return *order;
    }

private:
    static constexpr unsigned kMax = 4096, kAhead = 12;
    const void* owner_;
    unsigned at_;
    const uint8_t* nodes_[kMax];
};

// GFx keeps every text field of a movie in one list and visits all of them each frame to find the few that changed.
template<class Update>
inline void UpdateChangedText(uint8_t* movie, WalkOrder* order, Update update) {
    uint8_t* const end = movie + 0x5360;
    for (auto* text = Link(movie, 0x5378); text != end; text = Link(text, 0x18)) {
        if (auto* ahead = order ? order->Visit(text) : nullptr) {
            Prefetch(ahead);
            Prefetch(ahead + 0xd0);
        }
        if (text[0xd0] & 0x80) update(text);
    }
}

// Several walks start at different nodes of one list, so the hint for a node is found by its address: the node that came
// a few steps later in the last walk over it. Never dereferenced; an old hint or a clash costs one useless prefetch.
class JumpHints {
    static constexpr unsigned kAhead = 12, kBits = 13;
public:
    class Walk {
    public:
        explicit Walk(JumpHints& hints) : hints_(hints) {}
        const uint8_t* Visit(const uint8_t* node) {
            const uint8_t** slot = hints_.Slot(node);
            const uint8_t** const behind = slots_[at_];
            if (behind && *behind != node) *behind = node;
            slots_[at_] = slot;
            at_ = (at_ + 1) % kAhead;
            return *slot;
        }
    private:
        JumpHints& hints_;
        const uint8_t** slots_[kAhead]{};
        unsigned at_ = 0;
    };

private:
    const uint8_t** Slot(const uint8_t* node) {
        return &next_[(reinterpret_cast<uintptr_t>(node) >> 4) * 0x9e3779b97f4a7c15ull >> (64 - kBits)];
    }
    const uint8_t* next_[1u << kBits]{};
};

// Both #1011 variants read the outgoing link *after* possible timeline cleanup.
template<unsigned Offset, class Cleanup>
inline void MarkTail(uint8_t* node, JumpHints& hints, Cleanup cleanup) {
    JumpHints::Walk walk(hints);
    auto* cur = Link(node, Offset);
    while (cur) {
        if (auto* ahead = walk.Visit(cur)) {
            Prefetch(ahead + 0x34);
            Prefetch(ahead + 0x6d);
            Prefetch(ahead + Offset);
        }
        auto* next = Link(cur, Offset);
        if (next) {
            Prefetch(next + Offset);
            Prefetch(next + 0x6d);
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
