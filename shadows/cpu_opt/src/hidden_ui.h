#pragma once
#include <stdint.h>

// Scaleform draws nothing below a hidden container, yet moving anything above it recomputes every element
// inside: 83% of that work in a battle. The walk stops at a hidden container, and the container gets one
// full update when it is shown again. To check positions against a full walk, take each record's length from
// the table at rva 0x45e2480 (5 bytes per format); a fixed length reports false errors.
namespace hidden_ui {
template<class T> inline T& At(uint8_t* p, unsigned offset) { return *reinterpret_cast<T*>(p + offset); }

// Render node +0x4a: bit 0 = visible, bit 6 = part of a mask, which is used even when hidden.
inline bool CanSkip(uint8_t* node) { return (At<uint16_t>(node, 0x4a) & 0x41) == 0; }

constexpr uint32_t kVisibleChanged = 4;
constexpr unsigned kFullUpdate = 3;  // position and colour

// Change pages: +0 next page, +8 entry count, +0x10 32-byte entries (+0 element, +0x18 change bits),
// +0x3f0 one "unused" byte per entry. Runs before the game applies the changes, so an element whose
// render node is not attached yet is left out: when its parent attaches it, the game queues the same update.
template<class IsVisible, class Queue>
inline void QueueShown(uint8_t* page, IsVisible isVisible, Queue queue) {
    for (; page; page = At<uint8_t*>(page, 0)) {
        const uint32_t count = At<uint32_t>(page, 8);
        for (uint32_t i = 0; i < count; ++i) {
            uint8_t* entry = page + 0x10 + i * 32;
            if (page[0x3f0 + i] || !(At<uint32_t>(entry, 0x18) & kVisibleChanged)) continue;
            uint8_t* element = At<uint8_t*>(entry, 0);
            uint8_t* node = element ? At<uint8_t*>(element, 0x28) : nullptr;
            uint8_t* root = node ? At<uint8_t*>(node, 0x20) : nullptr;
            if (root && isVisible(node)) queue(root, node, kFullUpdate);
        }
    }
}
} // namespace hidden_ui