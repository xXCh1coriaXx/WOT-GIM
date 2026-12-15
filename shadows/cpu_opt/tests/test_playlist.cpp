#include "../src/playlist.h"
#include <cassert>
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
int main() {
    Test<0x90>(); Test<0xa8>();
}
