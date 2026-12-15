#include "alloc_opt.h"
#include "config.h"
#include "hook_utils.h"

#include <psapi.h>
#include <stdlib.h>
#include <string.h>

namespace {

static constexpr size_t kArenaSize = size_t(2) << 30; // 2 GiB virtual reservation (0 RAM until committed)
static constexpr size_t kBlockShift = 16;             // 64 KiB blocks
static constexpr size_t kBlockSize = size_t(1) << kBlockShift;
static constexpr size_t kBlockMask = kBlockSize - 1;
static constexpr size_t kMaxBlocks = kArenaSize >> kBlockShift; // 32768 blocks

static constexpr int kNumBins = 20;
static constexpr size_t kBinSizes[kNumBins] = {
    16, 32, 48, 64, 96, 128, 192, 256, 384, 512,
    768, 1024, 1536, 2048, 3072, 4096, 6144, 8192, 12288, 16384
};

struct FreeNode {
    FreeNode* next;
};

struct alignas(64) BlockHeader {
    SLIST_HEADER remoteFree; // 16-byte aligned for Win64 SLIST
    FreeNode* localFree;
    BlockHeader* nextInBin;
    uint32_t objSize;
    uint32_t ownerTid;
    uint32_t bumpOff;
    uint32_t capCount;
    volatile LONG liveCount;
    int binIdx;
};
static_assert(sizeof(BlockHeader) <= 64, "BlockHeader must fit in 64 bytes");

struct alignas(16) RemoteEntry {
    SLIST_ENTRY entry;
};

struct TlsHeap {
    BlockHeader* active[kNumBins];
    DWORD tid;
};

static uint8_t* g_arenaBase = nullptr;
static volatile LONG g_nextBlock = 0;
static SLIST_HEADER g_recycleBlocks;
static DWORD g_tlsIdx = TLS_OUT_OF_INDEXES;
static volatile LONG g_initialized = 0;
static HMODULE g_selfMod = nullptr;

using PFN_malloc = void* (__cdecl*)(size_t);
using PFN_calloc = void* (__cdecl*)(size_t, size_t);
using PFN_realloc = void* (__cdecl*)(void*, size_t);
using PFN_free = void(__cdecl*)(void*);
using PFN_msize = size_t(__cdecl*)(void*);
using PFN_recalloc = void* (__cdecl*)(void*, size_t, size_t);
using PFN_aligned_malloc = void* (__cdecl*)(size_t, size_t);
using PFN_aligned_realloc = void* (__cdecl*)(void*, size_t, size_t);
using PFN_aligned_free = void(__cdecl*)(void*);
using PFN_aligned_msize = size_t(__cdecl*)(void*, size_t, size_t);

static PFN_malloc g_origMalloc = &malloc;
static PFN_calloc g_origCalloc = &calloc;
static PFN_realloc g_origRealloc = &realloc;
static PFN_free g_origFree = &free;
static PFN_msize g_origMsize = &_msize;
static PFN_aligned_malloc g_origAlignedMalloc = &_aligned_malloc;
static PFN_aligned_realloc g_origAlignedRealloc = &_aligned_realloc;
static PFN_aligned_free g_origAlignedFree = &_aligned_free;
static PFN_aligned_msize g_origAlignedMsize = &_aligned_msize;

static int SizeToBin(size_t sz) {
    if (sz <= 16) return 0;
    if (sz <= 128) {
        if (sz <= 32) return 1;
        if (sz <= 48) return 2;
        if (sz <= 64) return 3;
        if (sz <= 96) return 4;
        return 5;
    }
    for (int i = 6; i < kNumBins; ++i) {
        if (sz <= kBinSizes[i]) return i;
    }
    return -1;
}

static TlsHeap* GetTlsHeap() {
    if (g_tlsIdx == TLS_OUT_OF_INDEXES) return nullptr;
    auto* heap = static_cast<TlsHeap*>(TlsGetValue(g_tlsIdx));
    if (!heap) {
        heap = static_cast<TlsHeap*>(VirtualAlloc(nullptr, sizeof(TlsHeap), MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE));
        if (heap) {
            heap->tid = GetCurrentThreadId();
            TlsSetValue(g_tlsIdx, heap);
        }
    }
    return heap;
}

static BlockHeader* AllocNewBlock(int binIdx, DWORD tid) {
    uint8_t* mem = nullptr;
    PSLIST_ENTRY recycled = InterlockedPopEntrySList(&g_recycleBlocks);
    if (recycled) {
        mem = reinterpret_cast<uint8_t*>(recycled);
    } else {
        LONG idx = InterlockedIncrement(&g_nextBlock) - 1;
        if (idx < 0 || static_cast<size_t>(idx) >= kMaxBlocks) {
            return nullptr;
        }
        mem = g_arenaBase + (static_cast<size_t>(idx) << kBlockShift);
        if (!VirtualAlloc(mem, kBlockSize, MEM_COMMIT, PAGE_READWRITE)) {
            return nullptr;
        }
    }
    auto* hdr = reinterpret_cast<BlockHeader*>(mem);
    InitializeSListHead(&hdr->remoteFree);
    hdr->localFree = nullptr;
    hdr->nextInBin = nullptr;
    hdr->objSize = static_cast<uint32_t>(kBinSizes[binIdx]);
    hdr->ownerTid = tid;
    hdr->bumpOff = 64;
    hdr->capCount = static_cast<uint32_t>((kBlockSize - 64) / hdr->objSize);
    hdr->liveCount = 0;
    hdr->binIdx = binIdx;
    return hdr;
}

static void* __cdecl Hook_recalloc(void* ptr, size_t count, size_t size) {
    if (count > 0 && size > SIZE_MAX / count) return nullptr;
    size_t total = count * size;
    if (!ptr) return OptCalloc(count, size);
    if (IsOptAllocation(ptr)) {
        size_t oldSz = OptMsize(ptr);
        void* np = OptRealloc(ptr, total);
        if (np && total > oldSz) {
            memset(static_cast<uint8_t*>(np) + oldSz, 0, total - oldSz);
        }
        return np;
    }
    void* np = OptMalloc(total);
    if (np) {
        size_t oldSz = g_origMsize(ptr);
        size_t copySz = (oldSz < total) ? oldSz : total;
        memcpy(np, ptr, copySz);
        if (total > copySz) memset(static_cast<uint8_t*>(np) + copySz, 0, total - copySz);
        g_origFree(ptr);
        return np;
    }
    return nullptr;
}

static void* __cdecl Hook_aligned_malloc(size_t size, size_t alignment) {
    if (alignment <= 16) return OptMalloc(size);
    return g_origAlignedMalloc(size, alignment);
}

static void __cdecl Hook_aligned_free(void* ptr) {
    if (!ptr) return;
    if (IsOptAllocation(ptr)) {
        OptFree(ptr);
        return;
    }
    g_origAlignedFree(ptr);
}

static void* __cdecl Hook_aligned_realloc(void* ptr, size_t size, size_t alignment) {
    if (alignment <= 16 && (!ptr || IsOptAllocation(ptr))) {
        return OptRealloc(ptr, size);
    }
    if (ptr && IsOptAllocation(ptr)) {
        void* np = g_origAlignedMalloc(size, alignment);
        if (!np) return nullptr;
        size_t oldSz = OptMsize(ptr);
        memcpy(np, ptr, (oldSz < size) ? oldSz : size);
        OptFree(ptr);
        return np;
    }
    return g_origAlignedRealloc(ptr, size, alignment);
}

static size_t __cdecl Hook_aligned_msize(void* ptr, size_t alignment, size_t offset) {
    if (!ptr) return 0;
    if (IsOptAllocation(ptr)) {
        return OptMsize(ptr);
    }
    return g_origAlignedMsize(ptr, alignment, offset);
}

static bool ShouldHookModule(HMODULE mod, wchar_t* outBase, size_t cap) {
    if (!mod || mod == g_selfMod) return false;
    wchar_t path[MAX_PATH] = {};
    DWORD n = GetModuleFileNameW(mod, path, MAX_PATH);
    if (n == 0) return false;
    const wchar_t* slash = wcsrchr(path, L'\\');
    const wchar_t* base = slash ? (slash + 1) : path;
    wcscpy_s(outBase, cap, base);
    // Only hook game EXE and non-Windows DLLs (or MSVCP140 in win64)
    if (wcsstr(path, L"\\Windows\\") != nullptr || wcsstr(path, L"\\WINDOWS\\") != nullptr) {
        return false;
    }
    return true;
}

static void HookModuleCrtHeap(HMODULE mod, const char* modName) {
    if (!mod || mod == g_selfMod) return;
    static const char* const crtDlls[] = {
        "api-ms-win-crt-heap-l1-1-0.dll",
        "ucrtbase.dll",
        "MSVCR120.dll",
        "MSVCR110.dll",
        "MSVCR100.dll",
        "MSVCR90.dll",
    };
    int hooked = 0;
    for (const char* dll : crtDlls) {
        void* orig = nullptr;
        if (HookModuleIAT(mod, dll, "malloc", reinterpret_cast<void*>(&OptMalloc), &orig)) {
            if (orig && g_origMalloc == &malloc) g_origMalloc = reinterpret_cast<PFN_malloc>(orig);
            ++hooked;
        }
        if (HookModuleIAT(mod, dll, "calloc", reinterpret_cast<void*>(&OptCalloc), &orig)) {
            if (orig && g_origCalloc == &calloc) g_origCalloc = reinterpret_cast<PFN_calloc>(orig);
            ++hooked;
        }
        if (HookModuleIAT(mod, dll, "realloc", reinterpret_cast<void*>(&OptRealloc), &orig)) {
            if (orig && g_origRealloc == &realloc) g_origRealloc = reinterpret_cast<PFN_realloc>(orig);
            ++hooked;
        }
        if (HookModuleIAT(mod, dll, "free", reinterpret_cast<void*>(&OptFree), &orig)) {
            if (orig && g_origFree == &free) g_origFree = reinterpret_cast<PFN_free>(orig);
            ++hooked;
        }
        if (HookModuleIAT(mod, dll, "_msize", reinterpret_cast<void*>(&OptMsize), &orig)) {
            if (orig && g_origMsize == &_msize) g_origMsize = reinterpret_cast<PFN_msize>(orig);
            ++hooked;
        }
        if (HookModuleIAT(mod, dll, "_recalloc", reinterpret_cast<void*>(&Hook_recalloc), &orig)) {
            ++hooked;
        }
        if (HookModuleIAT(mod, dll, "_aligned_malloc", reinterpret_cast<void*>(&Hook_aligned_malloc), &orig)) {
            if (orig && g_origAlignedMalloc == &_aligned_malloc) g_origAlignedMalloc = reinterpret_cast<PFN_aligned_malloc>(orig);
            ++hooked;
        }
        if (HookModuleIAT(mod, dll, "_aligned_realloc", reinterpret_cast<void*>(&Hook_aligned_realloc), &orig)) {
            if (orig && g_origAlignedRealloc == &_aligned_realloc) g_origAlignedRealloc = reinterpret_cast<PFN_aligned_realloc>(orig);
            ++hooked;
        }
        if (HookModuleIAT(mod, dll, "_aligned_free", reinterpret_cast<void*>(&Hook_aligned_free), &orig)) {
            if (orig && g_origAlignedFree == &_aligned_free) g_origAlignedFree = reinterpret_cast<PFN_aligned_free>(orig);
            ++hooked;
        }
        if (HookModuleIAT(mod, dll, "_aligned_msize", reinterpret_cast<void*>(&Hook_aligned_msize), &orig)) {
            if (orig && g_origAlignedMsize == &_aligned_msize) g_origAlignedMsize = reinterpret_cast<PFN_aligned_msize>(orig);
            ++hooked;
        }
    }
    if (hooked > 0) {
        OptLog(1, "Hooked %d CRT heap IAT slots in %s", hooked, modName);
    }
}

struct LdrDllNotificationData {
    ULONG Flags;
    const void* FullDllName;
    const void* BaseDllName;
    PVOID DllBase;
    ULONG SizeOfImage;
};
using PFN_LdrDllNotification = void(CALLBACK*)(ULONG Reason, const LdrDllNotificationData* Data, PVOID Context);
using PFN_LdrRegisterDllNotification = LONG(NTAPI*)(ULONG Flags, PFN_LdrDllNotification Func, PVOID Ctx, PVOID* Cookie);

static PVOID g_ldrCookie = nullptr;
static void CALLBACK OnDllLoaded(ULONG reason, const LdrDllNotificationData* data, PVOID) {
    if (reason != 1 || !data || !data->DllBase) return; // 1 = LDR_DLL_NOTIFICATION_REASON_LOADED
    HMODULE mod = static_cast<HMODULE>(data->DllBase);
    wchar_t wbase[MAX_PATH] = {};
    if (ShouldHookModule(mod, wbase, MAX_PATH)) {
        char utf8[MAX_PATH] = {};
        WideCharToMultiByte(CP_UTF8, 0, wbase, -1, utf8, MAX_PATH, nullptr, nullptr);
        HookModuleCrtHeap(mod, utf8);
    }
}

} // namespace

bool IsOptAllocation(const void* ptr) {
    if (!g_arenaBase || !ptr) return false;
    uintptr_t off = reinterpret_cast<uintptr_t>(ptr) - reinterpret_cast<uintptr_t>(g_arenaBase);
    return off < kArenaSize;
}

void* OptMalloc(size_t size) {
    if (!g_initialized) return g_origMalloc(size);
    if (size == 0) size = 1;
    int bin = SizeToBin(size);
    if (bin < 0) return g_origMalloc(size);

    TlsHeap* tls = GetTlsHeap();
    if (!tls) return g_origMalloc(size);

    BlockHeader* hdr = tls->active[bin];
    if (hdr) {
        if (hdr->localFree) {
            FreeNode* n = hdr->localFree;
            hdr->localFree = n->next;
            InterlockedIncrement(&hdr->liveCount);
            return n;
        }
        if (hdr->bumpOff + hdr->objSize <= kBlockSize) {
            void* p = reinterpret_cast<uint8_t*>(hdr) + hdr->bumpOff;
            hdr->bumpOff += hdr->objSize;
            InterlockedIncrement(&hdr->liveCount);
            return p;
        }
        PSLIST_ENTRY list = InterlockedFlushSList(&hdr->remoteFree);
        if (list) {
            FreeNode* head = nullptr;
            while (list) {
                PSLIST_ENTRY nxt = list->Next;
                auto* fn = reinterpret_cast<FreeNode*>(list);
                fn->next = head;
                head = fn;
                list = nxt;
            }
            FreeNode* res = head;
            hdr->localFree = res->next;
            InterlockedIncrement(&hdr->liveCount);
            return res;
        }
        for (BlockHeader* b = hdr->nextInBin; b != nullptr; b = b->nextInBin) {
            if (b->localFree) {
                FreeNode* n = b->localFree;
                b->localFree = n->next;
                InterlockedIncrement(&b->liveCount);
                return n;
            }
            PSLIST_ENTRY rlist = InterlockedFlushSList(&b->remoteFree);
            if (rlist) {
                FreeNode* head = nullptr;
                while (rlist) {
                    PSLIST_ENTRY nxt = rlist->Next;
                    auto* fn = reinterpret_cast<FreeNode*>(rlist);
                    fn->next = head;
                    head = fn;
                    rlist = nxt;
                }
                FreeNode* res = head;
                b->localFree = res->next;
                InterlockedIncrement(&b->liveCount);
                return res;
            }
        }
    }

    BlockHeader* nb = AllocNewBlock(bin, tls->tid);
    if (!nb) return g_origMalloc(size);
    nb->nextInBin = tls->active[bin];
    tls->active[bin] = nb;
    void* p = reinterpret_cast<uint8_t*>(nb) + nb->bumpOff;
    nb->bumpOff += nb->objSize;
    InterlockedIncrement(&nb->liveCount);
    return p;
}

void* OptCalloc(size_t count, size_t size) {
    if (count > 0 && size > SIZE_MAX / count) return nullptr;
    size_t total = count * size;
    if (total == 0) total = 1;
    if (!g_initialized || SizeToBin(total) < 0) {
        return g_origCalloc(count, size);
    }
    void* p = OptMalloc(total);
    if (p) memset(p, 0, total);
    return p;
}

void OptFree(void* ptr) {
    if (!ptr) return;
    if (!IsOptAllocation(ptr)) {
        g_origFree(ptr);
        return;
    }
    auto* hdr = reinterpret_cast<BlockHeader*>(reinterpret_cast<uintptr_t>(ptr) & ~kBlockMask);
    if (GetCurrentThreadId() == hdr->ownerTid) {
        auto* fn = static_cast<FreeNode*>(ptr);
        fn->next = hdr->localFree;
        hdr->localFree = fn;
    } else {
        auto* re = static_cast<RemoteEntry*>(ptr);
        InterlockedPushEntrySList(&hdr->remoteFree, &re->entry);
    }
    InterlockedDecrement(&hdr->liveCount);
}

size_t OptMsize(void* ptr) {
    if (!ptr) return 0;
    if (!IsOptAllocation(ptr)) {
        return g_origMsize(ptr);
    }
    auto* hdr = reinterpret_cast<BlockHeader*>(reinterpret_cast<uintptr_t>(ptr) & ~kBlockMask);
    return hdr->objSize;
}

void* OptRealloc(void* ptr, size_t newSize) {
    if (!ptr) return OptMalloc(newSize);
    if (newSize == 0) {
        OptFree(ptr);
        return nullptr;
    }
    if (!IsOptAllocation(ptr)) {
        if (SizeToBin(newSize) < 0) {
            return g_origRealloc(ptr, newSize);
        }
        size_t oldSz = g_origMsize(ptr);
        void* np = OptMalloc(newSize);
        if (!np) return nullptr;
        memcpy(np, ptr, (oldSz < newSize) ? oldSz : newSize);
        g_origFree(ptr);
        return np;
    }
    auto* hdr = reinterpret_cast<BlockHeader*>(reinterpret_cast<uintptr_t>(ptr) & ~kBlockMask);
    if (newSize <= hdr->objSize) {
        return ptr;
    }
    void* np = OptMalloc(newSize);
    if (!np) return nullptr;
    memcpy(np, ptr, hdr->objSize);
    OptFree(ptr);
    return np;
}

void InitCustomAllocator() {
    if (InterlockedCompareExchange(&g_initialized, 1, 0) != 0) return;

    GetModuleHandleExW(
        GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
        reinterpret_cast<LPCWSTR>(&InitCustomAllocator), &g_selfMod);

    InitializeSListHead(&g_recycleBlocks);
    g_tlsIdx = TlsAlloc();
    g_arenaBase = static_cast<uint8_t*>(
        VirtualAlloc(nullptr, kArenaSize, MEM_RESERVE, PAGE_NOACCESS));
    if (!g_arenaBase || g_tlsIdx == TLS_OUT_OF_INDEXES) {
        OptLog(1, "WARNING: Failed to reserve 2 GiB allocator arena");
        g_initialized = 0;
        return;
    }
    OptLog(1, "Custom lock-free TLS slab allocator reserved 2 GiB at %p", g_arenaBase);

    HMODULE mods[256] = {};
    DWORD needed = 0;
    if (EnumProcessModules(GetCurrentProcess(), mods, sizeof(mods), &needed)) {
        DWORD count = needed / sizeof(HMODULE);
        if (count > 256) count = 256;
        for (DWORD i = 0; i < count; ++i) {
            wchar_t wbase[MAX_PATH] = {};
            if (ShouldHookModule(mods[i], wbase, MAX_PATH)) {
                char utf8[MAX_PATH] = {};
                WideCharToMultiByte(CP_UTF8, 0, wbase, -1, utf8, MAX_PATH, nullptr, nullptr);
                HookModuleCrtHeap(mods[i], utf8);
            }
        }
    }

    HMODULE ntdll = GetModuleHandleW(L"ntdll.dll");
    if (ntdll) {
        auto reg = reinterpret_cast<PFN_LdrRegisterDllNotification>(
            GetProcAddress(ntdll, "LdrRegisterDllNotification"));
        if (reg) {
            reg(0, OnDllLoaded, nullptr, &g_ldrCookie);
        }
    }
}

void ShutdownCustomAllocator() {
}
