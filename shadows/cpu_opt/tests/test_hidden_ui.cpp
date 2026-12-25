#include "../src/hidden_ui.h"
#include <cassert>
#include <vector>
using hidden_ui::At;

struct Page {
    alignas(8) uint8_t bytes[0x410]{};
    void Add(uint8_t* element, uint32_t changes, bool unused = false) {
        uint32_t& n = At<uint32_t>(bytes, 8);
        At<uint8_t*>(bytes, 0x10 + n * 32) = element;
        At<uint32_t>(bytes, 0x28 + n * 32) = changes;
        bytes[0x3f0 + n++] = unused;
    }
};
struct Element {
    alignas(8) uint8_t bytes[0x40]{}, node[0x60]{};
    Element(uint8_t* root, bool visible) {
        At<uint8_t*>(bytes, 0x28) = node;
        At<uint8_t*>(node, 0x20) = root;
        node[0] = visible;
    }
};

int main() {
    alignas(8) uint8_t node[0x60]{};
    for (unsigned flags = 0; flags < 0x800; ++flags) {
        At<uint16_t>(node, 0x4a) = static_cast<uint16_t>(flags);
        assert(hidden_ui::CanSkip(node) == (!(flags & 1) && !(flags & 0x40)));
    }

    uint8_t root[8]{};
    Element shown(root, true), hidden(root, false), detached(nullptr, true), moved(root, true), last(root, true);
    alignas(8) uint8_t noNode[0x40]{};
    Page first, second;
    At<uint8_t*>(first.bytes, 0) = second.bytes;
    first.Add(moved.bytes, 0x7e24fb);  // every handled change except visibility
    first.Add(shown.bytes, 4);
    first.Add(hidden.bytes, 4);
    first.Add(detached.bytes, 4);
    first.Add(noNode, 4);
    first.Add(nullptr, 4);
    first.Add(moved.bytes, 4, true);
    while (At<uint32_t>(second.bytes, 8) < 30) second.Add(moved.bytes, 1);
    second.Add(last.bytes, 7);  // the 31st and last slot of a page

    std::vector<uint8_t*> queued;
    auto visible = [](uint8_t* n) { return n[0] != 0; };
    auto queue = [&](uint8_t* r, uint8_t* n, unsigned flags) {
        assert(r == root && flags == 3);
        queued.push_back(n);
    };
    hidden_ui::QueueShown(first.bytes, visible, queue);
    assert((queued == std::vector<uint8_t*>{shown.node, last.node}));
    hidden_ui::QueueShown(nullptr, visible, queue);
    assert(queued.size() == 2);
}