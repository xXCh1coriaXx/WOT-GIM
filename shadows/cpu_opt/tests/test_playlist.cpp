#include "../src/playlist.h"
#include <cassert>
#include <vector>
template<unsigned Offset> void Test() {
    alignas(8) uint8_t start[256]{}, a[256]{}, removed[256]{}, b[256]{};
    auto set = [](uint8_t* p, uint8_t* n){ *reinterpret_cast<uint8_t**>(p+Offset)=n; };
    set(start,a);
    set(a,removed);
    a[0x6d]=2;
    a[0x6b]=4;
    a[0x70]=3;
    b[0x34]=0x81;
    int calls=0;
    auto cleanup=[&](uint8_t* sub) {
        assert(sub==a+8 && sub[0x34]==2);
        ++calls;
        set(a,b);
    };
    playlist::MarkTail<Offset>(start,cleanup);
    playlist::MarkTail<Offset>(start,cleanup);
    assert(calls==1 && a[0x70]==1 && !removed[0x34] && b[0x34]==0x83);
    set(start,nullptr);
    playlist::MarkTail<Offset>(start,cleanup);
}

struct Movie {
    std::vector<uint8_t> memory = std::vector<uint8_t>(0x5400);
    std::vector<std::vector<uint8_t>> texts;
    uint8_t* movie() { return memory.data(); }
    static void Set(uint8_t* p, uint8_t* n) { *reinterpret_cast<uint8_t**>(p) = n; }
    void Chain(const std::vector<int>& order) {
        uint8_t* link = movie() + 0x5378;
        for (int i : order) { Set(link, texts[i].data()); link = texts[i].data() + 0x18; }
        Set(link, movie() + 0x5360);
    }
};

// Every changed text is updated once, in list order, whatever the remembered order says.
void TestText() {
    static playlist::WalkOrder orders[2];
    unsigned oldest = 0;
    Movie m;
    m.texts.assign(5000, std::vector<uint8_t>(0xd8)); // more than one order holds
    std::vector<int> all, some;
    for (int i = 0; i < 5000; ++i) all.push_back(i);
    for (int i = 4999; i >= 0; i -= 7) some.push_back(i);
    auto check = [&](const std::vector<int>& order, bool remember) {
        m.Chain(order);
        std::vector<uint8_t*> want, got;
        for (size_t i = 0; i < order.size(); i += 3) {
            auto* t = m.texts[order[i]].data();
            t[0xd0] = 0x95;
            want.push_back(t);
        }
        auto* slot = remember ? &playlist::WalkOrder::Begin(orders, oldest, m.movie()) : nullptr;
        playlist::UpdateChangedText(m.movie(), slot, [&](uint8_t* t) { got.push_back(t); t[0xd0] &= 0x7f; });
        assert(got == want);
        for (auto* t : want) assert(t[0xd0] == 0x15);
    };
    check({}, true);
    check(all, true);
    check(some, true);
    check(all, false);
    check(all, true);

    // An update may unlink the texts after it, so the next link is read afterwards.
    m.Chain({0, 1, 2});
    for (int i : {0, 1, 2}) m.texts[i][0xd0] = 0x80;
    std::vector<uint8_t*> seen;
    playlist::UpdateChangedText(m.movie(), nullptr, [&](uint8_t* t) {
        seen.push_back(t);
        Movie::Set(m.texts[0].data() + 0x18, m.texts[2].data());
    });
    assert((seen == std::vector<uint8_t*>{m.texts[0].data(), m.texts[2].data()}));

    // The hint is the node seen a few steps later in the last walk of the same owner; owners share no slot.
    int a = 0, b = 0, c = 0;
    uint8_t nodes[40]{};
    auto walk = [&](int* owner) {
        auto& o = playlist::WalkOrder::Begin(orders, oldest, owner);
        int hits = 0;
        for (int i = 0; i < 40; ++i) hits += o.Visit(nodes + i) == nodes + i + 12;
        return hits;
    };
    oldest = 0;
    walk(&a); walk(&b);
    assert(walk(&a) == 28 && walk(&b) == 28);
    walk(&c); // takes the slot of a
    assert(walk(&b) == 28 && walk(&c) == 28);

    // A list longer than the order gets no hint past its end. c holds the first slot, so a read past it would find the next slot.
    static uint8_t many[5000];
    auto& full = playlist::WalkOrder::Begin(orders, oldest, &c);
    for (int i = 0; i < 5000; ++i) {
        const bool hint = full.Visit(many + i) != nullptr;
        assert(i < 4084 || !hint);
    }
}

int main() {
    TestText();
    Test<0x90>(); Test<0xa8>();
}
