// Runs the client's own python27.dll before and after the patches. Usage: test_py_patch <python27.dll> <mode>
#include "../src/py_patch.h"
#include <windows.h>
#include <stdio.h>
#include <string.h>
#include <vector>

#define CHECK(x) do { if (!(x)) { printf("FAIL line %d: %s\n", __LINE__, #x); return 1; } } while (0)

static const char* const kWork = R"PY(
import sys
def work():
    out = []
    # 9000 (type, name) pairs: more than the stock cache holds, and the indexes use every bit of the larger one
    types = [type('T%d' % i, (object,), dict(('a%d' % j, i * j) for j in range(30))) for i in range(300)]
    names = ['a%d' % j for j in range(30)]
    for turn in range(3):
        for t in types:
            o = t()
            for n in names: out.append(getattr(o, n))
        # a changed class must never be answered from the cache
        for i, t in enumerate(types):
            t.a7 = (turn, i)
            assert t().a7 == (turn, i) and t.a7 == (turn, i)
            del t.a7
            assert not hasattr(t(), 'a7')
            t.a7 = i * 7
    sys._clear_type_cache()
    for t in types: out.append(t().a29)
    return out
got = work()
want = [i * j for i in range(300) for j in range(30)] * 3 + [i * 29 for i in range(300)]
assert got == want
# reference counts stay balanced
class K(object):
    def f(self, *a, **k): return a, k
x = object()
def churn():
    k = K()
    for i in range(2000):
        try: k.f(x, [x], y=x) and {1: x}[2]
        except KeyError: pass
before = sys.getrefcount(x)
churn()
assert sys.getrefcount(x) == before
died = []
class D(object):
    def __del__(self): died.append(1)
d = D(); e = d; del d; assert not died
del e; assert died == [1]
)PY";

int main(int argc, char** argv) {
    if (argc != 3) return 2;
    const bool ref = strchr(argv[2], 'r'), cache = strchr(argv[2], 'c');
    HMODULE mod = LoadLibraryA(argv[1]);
    CHECK(mod);
    auto* py = reinterpret_cast<uint8_t*>(mod);
    auto proc = [&](const char* name) { return reinterpret_cast<uint8_t*>(GetProcAddress(mod, name)); };
    auto* dec = proc("BW_Py_DEC_REF");
    auto* inc = proc("BW_Py_INC_REF");
    constexpr uint32_t text = 0x1000, size = 0x279018;
    const std::vector<uint8_t> stock(py + text, py + text + size);
    auto same = [&] { return !memcmp(stock.data(), py + text, size); };
    auto poke = [&](uint8_t* at, uint8_t value) {
        DWORD old;
        VirtualProtect(at, 1, PAGE_EXECUTE_READWRITE, &old);
        *at = value;
        VirtualProtect(at, 1, old, &old);
    };

    // Any other code or an installed hook: hands off.
    for (uint32_t at : {0u, 0x9c2e3u, size - 32}) {
        const uint8_t was = py[text + at];
        poke(py + text + at, was ^ 1);
        const auto r = PatchPython(py, true, true);
        poke(py + text + at, was);
        CHECK(!r.known && !r.refCalls && !r.cache && same());
    }
    auto setHooks = reinterpret_cast<void (*)(void* const*)>(proc("BW_Py_setHooks"));
    void* hooks[15] = {};
    for (int i = 0; i < 15; ++i) {
        hooks[i] = py;
        setHooks(hooks);
        CHECK(!PatchPython(py, true, true).known && same());
        hooks[i] = nullptr;
    }
    setHooks(hooks);

    const auto r = PatchPython(py, ref, cache);
    CHECK(r.known && r.refCalls == (ref ? 7256 : 0) && r.cache == cache);
    // Exactly the calls of the two hooks are gone, and nothing but the cache references changed besides.
    const uint8_t nop[5] = {0x0f, 0x1f, 0x44, 0, 0};
    int others = 0;
    for (uint32_t i = 0; i < size;) {
        int32_t rel = 0;
        if (i + 5 <= size) memcpy(&rel, &stock[i + 1], 4);
        const uint8_t* target = py + text + i + 5 + rel;
        if (i + 5 <= size && stock[i] == 0xe8 && (target == dec || target == inc)) {
            CHECK(!memcmp(py + text + i, ref ? nop : &stock[i], 5));
            i += 5;
        } else {
            others += stock[i] != py[text + i];
            ++i;
        }
    }
    CHECK(!memcmp(py + 0x9d2e4, py + 0x9d3f1, 4));  // lookups search where results are stored
    CHECK(cache ? others > 0 && others <= 28 : others == 0);
    MEMORY_BASIC_INFORMATION info;
    VirtualQuery(py + text, &info, sizeof(info));
    CHECK(info.Protect == PAGE_EXECUTE_READ);

    for (const char* flag : {"Py_NoSiteFlag", "Py_IgnoreEnvironmentFlag", "Py_DontWriteBytecodeFlag"})
        *reinterpret_cast<int*>(proc(flag)) = 1;
    reinterpret_cast<void (*)(int)>(proc("Py_InitializeEx"))(0);
    CHECK(!reinterpret_cast<int (*)(const char*)>(proc("PyRun_SimpleString"))(kWork));
    // The stock table is in use exactly when it was not replaced.
    bool used = false;
    for (uint32_t i = 0; i < 4096 * 24; ++i) used |= py[0x5283d0 + i] != 0;
    CHECK(used != cache);
    reinterpret_cast<void (*)()>(proc("Py_Finalize"))();
    return 0;
}
