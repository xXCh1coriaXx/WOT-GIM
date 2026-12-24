#include "scenery_detail.h"

#include "generated_manifest.h"

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <float.h>
#include <string.h>

namespace scenery_detail {
namespace {

constexpr uint32_t kMaxSite = 43;
constexpr uint32_t kSiteCount = 8;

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
    // The wider index is 16x the stock texels, refilled on the CPU while the main thread waits. The engine fills each
    // row with an overlapping rep movsq, which is slow; write the same 16-byte texel (xmm0) in a plain loop instead.
    // rdx = row, rax..r8 = first..last texel; rcx, rsi and rdi are dead afterwards.
    const uint8_t fillStock[43] = {
        0x49, 0x3B, 0xC0, 0x7F, 0x26, 0x48, 0x8B, 0xF0, 0x49, 0x8B, 0xC8, 0x48, 0x2B, 0xC8, 0x48, 0xC1,
        0xE6, 0x04, 0x48, 0x03, 0xF2, 0x48, 0xC1, 0xE1, 0x04, 0x48, 0x83, 0xC1, 0x07, 0x48, 0xC1, 0xE9,
        0x03, 0x48, 0x8D, 0x7E, 0x10, 0x0F, 0x11, 0x06, 0xF3, 0x48, 0xA5};
    const uint8_t fillLoop[43] = {
        0x48, 0x8B, 0xF0, 0x49, 0x2B, 0xF0, 0x7F, 0x23, 0x49, 0x8B, 0xC8, 0x48, 0xC1, 0xE1, 0x04, 0x48,
        0x03, 0xCA, 0x48, 0xC1, 0xE6, 0x04, 0x0F, 0x11, 0x04, 0x31, 0x48, 0x83, 0xC6, 0x10, 0x7E, 0xF6,
        0x0F, 0x1F, 0x44, 0x00, 0x00, 0x66, 0x0F, 0x1F, 0x44, 0x00, 0x00};
    Bytes(s[7], RVA_ASM_INDEX_FILL, fillStock, sizeof(fillStock));
    memcpy(s[7].patched, fillLoop, sizeof(fillLoop));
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
