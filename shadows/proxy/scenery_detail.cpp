#include "scenery_detail.h"

#include "generated_manifest.h"

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <emmintrin.h>
#include <float.h>
#include <string.h>

namespace scenery_detail {
namespace {

constexpr uint32_t kMaxSite = 159;
constexpr uint32_t kSiteCount = 11;

struct Site {
    uint32_t rva;
    uint32_t n;
    uint8_t stock[kMaxSite];
    uint8_t patched[kMaxSite];
};

void PutU32(uint8_t* p, uint32_t v) { memcpy(p, &v, 4); }
void PutF32(uint8_t* p, float v) { memcpy(p, &v, 4); }

void Floats(Site& s, uint32_t rva, const float* stock, const float* patched, uint32_t count) {
    s.rva = rva;
    s.n = count * 4;
    for (uint32_t i = 0; i < count; ++i) {
        PutF32(s.stock + 4 * i, stock[i]);
        PutF32(s.patched + 4 * i, patched[i]);
    }
}

void Bytes(Site& s, uint32_t rva, const uint8_t* stock, uint32_t n) {
    s.rva = rva;
    s.n = n;
    memcpy(s.stock, stock, n);
    memcpy(s.patched, stock, n);
}

// movss xmm6, [rip+disp] at RVA_ASM_RADIUS_LOAD; its stock target holds 2.0.
constexpr uint8_t kRadiusLoad[8] = {0xF3, 0x0F, 0x10, 0x35,
    static_cast<uint8_t>(static_cast<uint32_t>(kAsmRadiusStockDisp) >> 0), static_cast<uint8_t>(static_cast<uint32_t>(kAsmRadiusStockDisp) >> 8), static_cast<uint8_t>(static_cast<uint32_t>(kAsmRadiusStockDisp) >> 16), static_cast<uint8_t>(static_cast<uint32_t>(kAsmRadiusStockDisp) >> 24)};

// The index build (RVA_ASM_INDEX_FILL lies in its row fill).
constexpr uint32_t kRvaClear = RVA_ASM_INDEX_FILL - 0x8C0;  // arguments of the memset of the whole index
constexpr uint32_t kRvaRect = RVA_ASM_INDEX_FILL - 0x50;    // fills one node's square on its mip and all finer ones
constexpr uint32_t kRvaEnd = RVA_ASM_INDEX_FILL + 0x23F;    // after the last node
constexpr uint32_t kBeginStub = 35, kEndStub = 52;          // offsets of the other two calls in the fill loop's bytes

constexpr uint8_t kClearStock[12] = {
    0x4C, 0x63, 0x81, 0x2C, 0x02, 0x00, 0x00, 0x33, 0xD2, 0x49, 0x8B, 0xCD};
constexpr uint8_t kRectStock[159] = {
    0x44, 0x8B, 0x8B, 0x28, 0x02, 0x00, 0x00, 0x41, 0x8B, 0xCA, 0x41, 0xD3, 0xF9, 0x41, 0x8B, 0xF7,
    0xD3, 0xFE, 0x41, 0x8B, 0xC1, 0x0F, 0xAF, 0xC6, 0x45, 0x8B, 0xDC, 0x41, 0xD3, 0xFB, 0x41, 0x8B,
    0xFE, 0xD3, 0xFF, 0x49, 0x8B, 0xCD, 0x48, 0x63, 0xD0, 0x48, 0xC1, 0xE2, 0x04, 0x49, 0x03, 0x10,
    0x4C, 0x8B, 0x45, 0x80, 0x49, 0xD3, 0xF8, 0x3B, 0xF7, 0x7F, 0x49, 0x49, 0x63, 0xC3, 0x4D, 0x63,
    0xD9, 0x49, 0xC1, 0xE3, 0x04, 0x2B, 0xFE, 0x44, 0x8D, 0x4F, 0x01, 0x0F, 0x1F, 0x44, 0x00, 0x00,
    0x49, 0x3B, 0xC0, 0x7F, 0x26, 0x48, 0x8B, 0xF0, 0x49, 0x8B, 0xC8, 0x48, 0x2B, 0xC8, 0x48, 0xC1,
    0xE6, 0x04, 0x48, 0x03, 0xF2, 0x48, 0xC1, 0xE1, 0x04, 0x48, 0x83, 0xC1, 0x07, 0x48, 0xC1, 0xE9,
    0x03, 0x48, 0x8D, 0x7E, 0x10, 0x0F, 0x11, 0x06, 0xF3, 0x48, 0xA5, 0x49, 0x03, 0xD3, 0x49, 0x83,
    0xE9, 0x01, 0x75, 0xCC, 0x4C, 0x8B, 0x44, 0x24, 0x38, 0x49, 0xFF, 0xCD, 0x49, 0x83, 0xE8, 0x08,
    0x41, 0x83, 0xEA, 0x01, 0x4C, 0x89, 0x44, 0x24, 0x38, 0x0F, 0x89, 0x61, 0xFF, 0xFF, 0xFF};
constexpr uint8_t kEndStock[9] = {
    0x44, 0x0F, 0x28, 0xBC, 0x24, 0x00, 0x01, 0x00, 0x00};
constexpr uint8_t kCullStock[61] = {
    0xB9, 0x40, 0x00, 0x00, 0x00, 0x48, 0x8D, 0x44, 0x24, 0x20, 0x8B, 0xD1, 0x45, 0x33, 0xE4, 0x90,
    0x4C, 0x89, 0x20, 0x48, 0x8D, 0x40, 0x08, 0x48, 0x83, 0xEA, 0x01, 0x75, 0xF3, 0x48, 0x8D, 0x84,
    0x24, 0x20, 0x02, 0x00, 0x00, 0x66, 0x66, 0x66, 0x0F, 0x1F, 0x84, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x4C, 0x89, 0x20, 0x48, 0x8D, 0x40, 0x08, 0x48, 0x83, 0xE9, 0x01, 0x75, 0xF3};
// xor r12d, r12d; xorps xmm0, xmm0; rax = rsp+0x20, rcx = rsp+0x420; 4x movaps [rax], xmm0; add rax, 64; cmp; jne
constexpr uint8_t kCullClear[43] = {
    0x45, 0x33, 0xE4, 0x0F, 0x57, 0xC0, 0x48, 0x8D, 0x44, 0x24, 0x20, 0x48, 0x8D, 0x8C, 0x24, 0x20,
    0x04, 0x00, 0x00, 0x0F, 0x29, 0x00, 0x0F, 0x29, 0x40, 0x10, 0x0F, 0x29, 0x40, 0x20, 0x0F, 0x29,
    0x40, 0x30, 0x48, 0x83, 0xC0, 0x40, 0x48, 0x3B, 0xC1, 0x75, 0xE8};

// One index build. Nodes arrive from the coarsest mip to the finest.
struct IndexBuild {
    __m128i* mip[16];
    int width;  // of mip 0
    int level;  // finest mip that is complete so far
    bool lazy;  // false: unexpected layout, work like the engine
};
thread_local IndexBuild t_index;

template <typename T>
T Field(const uint8_t* obj, uint32_t offset) {
    T v;
    memcpy(&v, obj + offset, sizeof(v));
    return v;
}

void FillSquare(int level, int x0, int y0, int x1, __m128i texel) {
    const int width = t_index.width >> level;
    const int first = x0 >> level, last = x1 >> level, top = y0 >> level;
    __m128i* row = t_index.mip[level] + static_cast<ptrdiff_t>(top) * width;
    for (int y = first; y <= last; ++y, row += width) {  // a square: the engine rejects anything else
        for (int x = first; x <= last; ++x) {
            _mm_storeu_si128(row + x, texel);
        }
    }
}

// The next finer mip starts as the coarser one doubled: what writing every node into all finer mips leaves there.
void CompleteTo(int level) {
    while (t_index.level > level) {
        const int width = t_index.width >> t_index.level;
        const __m128i* src = t_index.mip[t_index.level--];
        __m128i* dst = t_index.mip[t_index.level];
        for (int y = 0; y < width; ++y, dst += 2 * width) {
            for (int x = 0; x < width; ++x, dst += 2) {
                const __m128i texel = _mm_loadu_si128(src++);
                _mm_storeu_si128(dst, texel);
                _mm_storeu_si128(dst + 1, texel);
                _mm_storeu_si128(dst + 2 * width, texel);
                _mm_storeu_si128(dst + 2 * width + 1, texel);
            }
        }
    }
}

void IndexBegin(const uint8_t* obj, uint8_t* dest) {
    const int levels = Field<int>(obj, 0x218);
    const int width = Field<int>(obj, 0x228);
    const int64_t size = Field<int>(obj, 0x22C);
    t_index.width = width;
    t_index.level = levels;
    t_index.lazy = false;
    int64_t used = 0;
    if (levels >= 0 && levels < 16 && width > 0 && width <= 16384) {
        int64_t texels = static_cast<int64_t>(width) * width;
        for (int i = 0; i <= levels; ++i, texels /= 4) {
            t_index.mip[i] = reinterpret_cast<__m128i*>(dest + used);
            used += texels * 16;
        }
        // No nodes: the engine returns right after the clear, without IndexEnd.
        t_index.lazy = width % (1 << levels) == 0 && used <= size &&
                       Field<uint64_t>(obj, 0x1F0) != Field<uint64_t>(obj, 0x1F8);
    }
    const size_t keep = t_index.lazy ? reinterpret_cast<uint8_t*>(t_index.mip[levels]) - dest : 0;
    memset(dest + keep, 0, static_cast<size_t>(size) - keep);
}

void IndexRect(const void* texel, int level, int x0, int y0, int x1) {
    const __m128i value = _mm_loadu_si128(static_cast<const __m128i*>(texel));
    if (t_index.lazy) {
        CompleteTo(level);
        FillSquare(level, x0, y0, x1, value);
        return;
    }
    for (; level >= 0; --level) {
        FillSquare(level, x0, y0, x1, value);
    }
}

void IndexEnd() {
    if (t_index.lazy) {
        CompleteTo(0);
    }
}

// mov rax, target; call rax
void PutCall(uint8_t* p, uintptr_t target) {
    p[0] = 0x48;
    p[1] = 0xB8;
    memcpy(p + 2, &target, 8);
    p[10] = 0xFF;
    p[11] = 0xD0;
}

void PutJump(uint8_t* p, uint32_t from, uint32_t to) {
    p[0] = 0xE9;
    PutU32(p + 1, to - (from + 5));
}

void BuildSites(Site* s) {
    memset(s, 0, sizeof(Site) * kSiteCount);
    // Highest-quality preset, +0x00: near root 20 m, near half-width 70 -> 310, near grid 8 -> 32 (index span 640 m).
    const uint8_t preset[12] = {20, 0, 0, 0, 70, 0, 0, 0, 8, 0, 0, 0};
    Bytes(s[0], RVA_PATCH_E_ASM, preset, sizeof(preset));
    PutU32(s[0].patched + 4, 310);
    PutU32(s[0].patched + 8, 32);
    // +0x1c: distant levels 2 -> 3 (+0x1d unchanged).
    const uint8_t levels[2] = {2, 0xFF};
    Bytes(s[1], RVA_PATCH_E_ASM + 0x1c, levels, sizeof(levels));
    s[1].patched[0] = 3;
    // Split rings, squared metres: a node splits while the focus is nearer than table[level + 1].
    const float nearStock[5] = {FLT_MAX, 32.0f * 32.0f, 24.0f * 24.0f, 8.0f * 8.0f, 4.0f * 4.0f};
    const float nearWide[5] = {FLT_MAX, 128.0f * 128.0f, 64.0f * 64.0f, 16.0f * 16.0f, 4.0f * 4.0f};
    Floats(s[2], RVA_ASM_SPLIT_TABLES[0], nearStock, nearWide, 5);
    // Distant table; its 4th slot is alignment padding (no references) that level 3 now reads.
    // The recursion stops at the preset's level count before it reads past that.
    const float farStock[4] = {FLT_MAX, 800.0f * 800.0f, 300.0f * 300.0f, 0.0f};
    const float farWide[4] = {FLT_MAX, 1600.0f * 1600.0f, 800.0f * 800.0f, 400.0f * 400.0f};
    Floats(s[3], RVA_ASM_SPLIT_TABLES[1], farStock, farWide, 4);
    // Atlas: mov ecx, 0x1800 (width) -> 0x4000; mov dword [rsi+0xc8], 0x1000 (height) -> 0x3000 (16384x12288, 3072 tiles).
    const uint8_t width[5] = {0xB9, 0x00, 0x18, 0x00, 0x00};
    Bytes(s[4], RVA_ASM_ATLAS_SIZE[0], width, sizeof(width));
    s[4].patched[2] = 0x40;
    const uint8_t height[10] = {0xC7, 0x86, 0xC8, 0x00, 0x00, 0x00, 0x00, 0x10, 0x00, 0x00};
    Bytes(s[5], RVA_ASM_ATLAS_SIZE[1], height, sizeof(height));
    s[5].patched[7] = 0x30;
    // Near radius = half-width x lerp(2.0, 1.0, camera value): load the engine's 1.0 instead.
    Bytes(s[6], RVA_ASM_RADIUS_LOAD, kRadiusLoad, sizeof(kRadiusLoad));
    PutU32(s[6].patched + 4, RVA_ASM_ONE_CONST - (RVA_ASM_RADIUS_LOAD + 8));
    // The wider index has 16x the stock texels, rebuilt on the CPU while the main thread waits. The engine clears it
    // and then writes each node into its own mip and every finer one, so most texels are written several times.
    // Three jumps hand that to IndexBegin/IndexRect/IndexEnd, which write each texel about once (same bytes).
    // The engine's fill loop is dead afterwards and holds the code that makes the calls.
    Bytes(s[7], kRvaRect, kRectStock, sizeof(kRectStock));
    uint8_t* const code = s[7].patched;
    memset(code, 0xCC, sizeof(kRectStock));
    // mov [rsp+0x20], esi (last x); lea rcx, [rsp+0x70] (texel); edx = level, r8d = first x, r9d = first y
    const uint8_t rectArgs[18] = {0x89, 0x74, 0x24, 0x20, 0x48, 0x8D, 0x4C, 0x24, 0x70,
                                  0x44, 0x89, 0xD2, 0x45, 0x89, 0xE0, 0x45, 0x89, 0xF9};
    memcpy(code, rectArgs, sizeof(rectArgs));
    PutCall(code + 18, reinterpret_cast<uintptr_t>(&IndexRect));
    PutJump(code + 30, kRvaRect + 30, kRvaRect + sizeof(kRectStock));
    PutCall(code + kBeginStub, reinterpret_cast<uintptr_t>(&IndexBegin));  // rcx, rdx: still the two arguments
    PutJump(code + kBeginStub + 12, kRvaRect + kBeginStub + 12, kRvaClear + sizeof(kClearStock) + 5);  // past call memset
    PutCall(code + kEndStub, reinterpret_cast<uintptr_t>(&IndexEnd));
    memcpy(code + kEndStub + 12, kEndStock, sizeof(kEndStock));
    PutJump(code + kEndStub + 21, kRvaRect + kEndStub + 21, kRvaEnd + sizeof(kEndStock));
    Bytes(s[8], kRvaClear, kClearStock, sizeof(kClearStock));
    memset(s[8].patched, 0x90, sizeof(kClearStock));
    PutJump(s[8].patched, kRvaClear, kRvaRect + kBeginStub);
    Bytes(s[9], kRvaEnd, kEndStock, sizeof(kEndStock));
    memset(s[9].patched, 0x90, sizeof(kEndStock));
    PutJump(s[9].patched, kRvaEnd, kRvaRect + kEndStub);

    // The box/frustum test runs for every node and clears two 512-byte stack buffers 8 bytes at a time: use 64.
    Bytes(s[10], RVA_ASM_CULL_CLEAR, kCullStock, sizeof(kCullStock));
    memset(s[10].patched, 0x90, sizeof(kCullStock));
    memcpy(s[10].patched, kCullClear, sizeof(kCullClear));
}

bool FloatAt(const uint8_t* base, uint32_t rva, float want) {
    float v = 0.0f;
    memcpy(&v, base + rva, 4);
    return v == want;
}

// Stock when some site needs writing, AlreadyApplied when none does.
Result Verify(const uint8_t* base, const Site* s) {
    int32_t stockDisp = 0;
    memcpy(&stockDisp, kRadiusLoad + 4, 4);
    if (!FloatAt(base, RVA_ASM_ONE_CONST, 1.0f) ||
        !FloatAt(base, static_cast<uint32_t>(RVA_ASM_RADIUS_LOAD + 8 + stockDisp), 2.0f)) {
        return Result::Mismatch;
    }
    bool pending = false;
    for (uint32_t i = 0; i < kSiteCount; ++i) {
        const uint8_t* p = base + s[i].rva;
        if (memcmp(p, s[i].stock, s[i].n) == 0) {
            pending = true;
        } else if (memcmp(p, s[i].patched, s[i].n) != 0) {
            return Result::Mismatch;
        }
    }
    return pending ? Result::Stock : Result::AlreadyApplied;
}

bool IsExecutable(DWORD protect) {
    return (protect & (PAGE_EXECUTE | PAGE_EXECUTE_READ | PAGE_EXECUTE_READWRITE | PAGE_EXECUTE_WRITECOPY)) != 0;
}

}  // namespace

Result Check(const uint8_t* base) {
    Site s[kSiteCount];
    BuildSites(s);
    return Verify(base, s);
}

Result Apply(uint8_t* base) {
    Site s[kSiteCount];
    BuildSites(s);
    const Result state = Verify(base, s);
    if (state != Result::Stock) {
        return state;
    }
    // Unprotect every site first, so a failure leaves the image untouched.
    DWORD old[kSiteCount] = {};
    bool exec[kSiteCount] = {};
    uint32_t opened = 0;
    for (; opened < kSiteCount; ++opened) {
        MEMORY_BASIC_INFORMATION mbi = {};
        uint8_t* p = base + s[opened].rva;
        if (!VirtualQuery(p, &mbi, sizeof(mbi))) {
            break;
        }
        exec[opened] = IsExecutable(mbi.Protect);
        if (!VirtualProtect(p, s[opened].n, exec[opened] ? PAGE_EXECUTE_READWRITE : PAGE_READWRITE, &old[opened])) {
            break;
        }
    }
    const bool ok = opened == kSiteCount;
    if (ok) {
        for (uint32_t i = 0; i < kSiteCount; ++i) {
            memcpy(base + s[i].rva, s[i].patched, s[i].n);
        }
    }
    // Sites share pages: restore in reverse so each page ends on its first, original protection.
    for (uint32_t i = opened; i-- > 0;) {
        uint8_t* p = base + s[i].rva;
        DWORD dummy = 0;
        VirtualProtect(p, s[i].n, old[i], &dummy);
        if (ok && exec[i]) {
            FlushInstructionCache(GetCurrentProcess(), p, s[i].n);
        }
    }
    return ok ? Result::Applied : Result::ProtectFailed;
}

}  // namespace scenery_detail
