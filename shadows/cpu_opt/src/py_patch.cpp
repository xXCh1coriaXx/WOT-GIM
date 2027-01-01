#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <string.h>

#include "py_patch.h"

namespace {
// python27.dll of EU #1011. The hash covers the code section, so every address below is exact.
constexpr uint32_t kTimestamp = 0x678a5608, kImageSize = 0x579000;
constexpr uint32_t kText = 0x1000, kTextSize = 0x279018;
constexpr uint64_t kTextHash = 0xf926db1a3c5b1efcull;

// Wargaming's Python calls an empty function at every reference count change: it loads a hook, finds none and returns.
constexpr uint32_t kDecRef = 0x1096c0, kIncRef = 0x1096d0;
constexpr int kRefCalls = 7256;
constexpr uint32_t kHooks = 0x542650, kHookCount = 15;  // BW_Py_setHooks; the client only ever clears them
constexpr uint8_t kNop5[5] = {0x0f, 0x1f, 0x44, 0x00, 0x00};

// _PyType_Lookup's cache of 24-byte entries, indexed by the low bits of (name hash ^ type version).
constexpr uint32_t kCache = 0x5283d0, kOldEntries = 4096, kNewEntries = 16384, kEntry = 24;
constexpr uint32_t kCacheRefs[] = {0x9d2b7, 0x9ca63, 0x9ca6a, 0x9d856, 0x9d85d};  // rel32: table, and two start/end pairs
constexpr uint32_t kCacheMasks[] = {0x9d2e4, 0x9d3f1};

uint64_t HashText(const uint8_t* text) {
    uint64_t h = 0xcbf29ce484222325ull, word;
    for (uint32_t i = 0; i + 8 <= kTextSize; i += 8) {
        memcpy(&word, text + i, 8);
        h = (h ^ word) * 0x100000001b3ull;
    }
    return h;
}

bool IsKnown(const uint8_t* py) {
    auto* dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(py);
    if (dos->e_magic != IMAGE_DOS_SIGNATURE) return false;
    auto* nt = reinterpret_cast<const IMAGE_NT_HEADERS64*>(py + dos->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE || nt->FileHeader.TimeDateStamp != kTimestamp ||
        nt->OptionalHeader.SizeOfImage != kImageSize || HashText(py + kText) != kTextHash) return false;
    auto* hooks = reinterpret_cast<void* const*>(py + kHooks);
    for (uint32_t i = 0; i < kHookCount; ++i) if (hooks[i]) return false;
    return true;
}

int32_t Rel32(const uint8_t* at) {
    int32_t v;
    memcpy(&v, at, 4);
    return v;
}

int RemoveRefCalls(uint8_t* py) {
    auto next = [&](uint32_t& at) {
        for (; at + 5 <= kText + kTextSize; ++at) {
            const uint32_t target = at + 5 + static_cast<uint32_t>(Rel32(py + at + 1));
            if (py[at] == 0xe8 && (target == kDecRef || target == kIncRef)) return true;
        }
        return false;
    };
    int found = 0;
    for (uint32_t at = kText; next(at); at += 5) ++found;
    if (found != kRefCalls) return 0;
    for (uint32_t at = kText; next(at); at += 5) memcpy(py + at, kNop5, 5);
    return found;
}

// The code reaches the table by rel32, so it must lie within 2 GB of every reference.
uint8_t* AllocAbove(const uint8_t* py, size_t size) {
    SYSTEM_INFO si;
    GetSystemInfo(&si);
    const uintptr_t step = si.dwAllocationGranularity, end = reinterpret_cast<uintptr_t>(py) + 0x7f000000 - size;
    uintptr_t at = (reinterpret_cast<uintptr_t>(py) + kImageSize + step - 1) & ~(step - 1);
    MEMORY_BASIC_INFORMATION info;
    while (at < end && VirtualQuery(reinterpret_cast<void*>(at), &info, sizeof(info))) {
        const uintptr_t regionEnd = reinterpret_cast<uintptr_t>(info.BaseAddress) + info.RegionSize;
        if (info.State == MEM_FREE && regionEnd - at >= size) {
            if (auto* p = VirtualAlloc(reinterpret_cast<void*>(at), size, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE))
                return static_cast<uint8_t*>(p);
        }
        at = (regionEnd + step - 1) & ~(step - 1);
    }
    return nullptr;
}

bool EnlargeCache(uint8_t* py) {
    for (uint32_t i = 0; i < kOldEntries * kEntry; ++i) if (py[kCache + i]) return false;  // Python has run
    uint8_t* table = AllocAbove(py, kNewEntries * kEntry);
    if (!table) return false;
    for (uint32_t at : kCacheRefs) {
        uint32_t offset = at + 4 + static_cast<uint32_t>(Rel32(py + at)) - kCache;
        if (offset >= kOldEntries * kEntry) offset += (kNewEntries - kOldEntries) * kEntry;  // end of a loop
        const int32_t rel = static_cast<int32_t>(table + offset - (py + at + 4));
        memcpy(py + at, &rel, 4);
    }
    const uint32_t mask = kNewEntries - 1;
    for (uint32_t at : kCacheMasks) memcpy(py + at, &mask, 4);
    return true;
}
} // namespace

PyPatchResult PatchPython(uint8_t* py, bool refCalls, bool cache) {
    PyPatchResult r;
    if (!py || !IsKnown(py)) return r;
    r.known = true;
    DWORD old = 0;
    if (!VirtualProtect(py + kText, kTextSize, PAGE_EXECUTE_READWRITE, &old)) return r;
    if (refCalls) r.refCalls = RemoveRefCalls(py);
    if (cache) r.cache = EnlargeCache(py);
    VirtualProtect(py + kText, kTextSize, old, &old);
    FlushInstructionCache(GetCurrentProcess(), py + kText, kTextSize);
    return r;
}
