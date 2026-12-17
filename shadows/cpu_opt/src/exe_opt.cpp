#include "playlist.h"
#include "exe_opt.h"
#include "config.h"
#include "frame_tracker.h"
#include "hook_utils.h"
#include "generated_manifest.h"
#include "os_sched.h"

#include <intrin.h>
#include <stdint.h>
#include <string.h>

namespace {

static DWORD g_mainTid = 0;
static LARGE_INTEGER g_qpcFreq = {};
static uint64_t g_spinBudgetTicks = 0;

using PFN_WaitForSingleObject = DWORD(WINAPI*)(HANDLE, DWORD);
using PFN_RenderSystemDeviceAccess = void* (__fastcall*)(void* self, int arg2);

static PFN_WaitForSingleObject g_origWFSO = &WaitForSingleObject;
static PFN_RenderSystemDeviceAccess g_origRenderSystemDeviceAccess = nullptr;

using PFN_CohtmlModelSync = void(__fastcall*)(void* self);
using PFN_ScaleformUpdate = void(__fastcall*)(void* self, float dt);
using PFN_CndWake = int(__cdecl*)(void* cnd);

static bool g_battleUi = false;
static DWORD g_uiMainTid = 0;
static PFN_CohtmlModelSync g_origCohtmlSync = nullptr;
static PFN_ScaleformUpdate g_origScaleformUpdate = nullptr;
static PFN_CndWake g_origCndBroadcast = nullptr;
static PFN_CndWake g_origCndSignal = nullptr;
static void* volatile g_renderCondvar = nullptr;
static volatile LONG g_renderCmdBoosted = 0;

static uint32_t g_cohtmlSkipStreak = 0;
static unsigned long long g_cohtmlDeferred = 0;
static unsigned long long g_sfDeferred = 0;
static unsigned long long g_sfEmergencyDeferred = 0;

// V11 Wwise async load/unload
using PFN_SoundResLoaderBg = void(__fastcall*)(void* self, void* bgTaskMgr);
using PFN_LoadBankVector = void(__fastcall*)(void* bankVec);
using PFN_UnloadBankVector = void(__fastcall*)(void* bankVec);
using PFN_WwiseBankCb = void(__cdecl*)(uint32_t bankId, const void* inMemPtr, int res, void* cookie);
using PFN_WwiseUnloadBankAsync = uint32_t(__fastcall*)(uint32_t bankId, const void* inMemPtr, PFN_WwiseBankCb cb, void* cookie, uint32_t bankType);

static PFN_SoundResLoaderBg g_origSoundResLoaderBg = nullptr;
static PFN_LoadBankVector g_fnLoadBankVector = nullptr;
static PFN_UnloadBankVector g_origUnloadBankVector = nullptr;
static PFN_WwiseUnloadBankAsync g_fnWwiseUnloadBankAsync = nullptr;
static volatile LONG g_wwiseBgLoaded = 0;
static volatile LONG g_wwiseAsyncUnloads = 0;

static void __cdecl NoopWwiseBankCb(uint32_t, const void*, int, void*) {}

// V11 Scaleform GFx O(N) playlist rebuild + AS3 MarkPlayList read-only guard
using PFN_GfxAdvancePlayList = void(__fastcall*)(void* movieImpl, uint8_t nextFrame, float frameCatchUp);
using PFN_GfxAddToOptPlayList = void(__fastcall*)(void* node);
using PFN_GfxRemoveFromList = void(__fastcall*)(void* node);
using PFN_As3NotifyHash = void(__fastcall*)(void* hash, uint32_t key);
using PFN_As3GotoCleanup = void(__fastcall*)(void* sub, int frame);

static PFN_GfxAdvancePlayList g_origAdvance = nullptr;
static void (__fastcall* g_origMark)(void*) = nullptr;
static PFN_GfxAddToOptPlayList g_fnAddToOptPlayList = nullptr;
static PFN_GfxRemoveFromList g_origRemoveFromPlayList = nullptr;
static PFN_GfxRemoveFromList g_origRemoveFromOptPlayList = nullptr;
static PFN_As3NotifyHash g_fnAs3NotifyHash = nullptr;
static PFN_As3GotoCleanup g_fnAs3GotoCleanup = nullptr;

static uint8_t* g_optRebuildTail = nullptr;
static unsigned long long g_sfOptFastLinks = 0;
static unsigned long long g_sfOptFallbacks = 0;
static unsigned long long g_sfMarkCalls = 0;

struct SfSlot {
    void* obj;
    float pendingDt;
    uint32_t skipStreak;
    bool isCrosshair;
    bool nameChecked;
};
static SfSlot g_sfSlots[32] = {};
static int g_sfSlotCount = 0;

static inline double GetFrameWorkMs() {
    uint64_t start = GetCurrentFrameWorkStartQpc();
    uint64_t freq = GetQpcFreq();
    if (start == 0 || freq == 0) return 0.0;
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    if (static_cast<uint64_t>(now.QuadPart) <= start) return 0.0;
    return (static_cast<double>(static_cast<uint64_t>(now.QuadPart) - start) * 1000.0) /
           static_cast<double>(freq);
}

static SfSlot* FindOrAddSfSlot(void* self) {
    for (int i = 0; i < g_sfSlotCount; ++i) {
        if (g_sfSlots[i].obj == self) return &g_sfSlots[i];
    }
    if (g_sfSlotCount < 32) {
        SfSlot* s = &g_sfSlots[g_sfSlotCount++];
        s->obj = self;
        s->pendingDt = 0.0f;
        s->skipStreak = 0;
        s->isCrosshair = false;
        s->nameChecked = false;
        return s;
    }
    return nullptr;
}

static void CheckCrosshairMovie(SfSlot* slot, void* self) {
    slot->nameChecked = true;
    int slotIdx = static_cast<int>(slot - g_sfSlots);
    char nameBuf[128] = {};
    uintptr_t p1 = *reinterpret_cast<const uintptr_t*>(static_cast<const uint8_t*>(self) + 0x1e0);
    if (p1 > 0x10000ULL) {
        uintptr_t p2 = *reinterpret_cast<const uintptr_t*>(p1 + 0x18);
        if (p2 > 0x10000ULL) {
            const uint8_t* strObj = reinterpret_cast<const uint8_t*>(p2 + 8);
            size_t sz = *reinterpret_cast<const size_t*>(strObj + 0x10);
            size_t cap = *reinterpret_cast<const size_t*>(strObj + 0x18);
            if (sz > 0 && sz < 256 && cap >= sz) {
                const char* str = (cap > 15)
                    ? *reinterpret_cast<const char* const*>(strObj)
                    : reinterpret_cast<const char*>(strObj);
                if (str) {
                    size_t copyLen = sz < 127 ? sz : 127;
                    memcpy(nameBuf, str, copyLen);
                    nameBuf[copyLen] = '\0';
                    slot->isCrosshair = (strstr(nameBuf, "Crosshair") != nullptr || strstr(nameBuf, "crosshair") != nullptr);
                }
            }
        }
    }
    OptLog(1, "SfSlot[%d]: %s (crosshair=%d)",
           slotIdx, nameBuf[0] ? nameBuf : "<unknown>",
           slot->isCrosshair ? 1 : 0);
}

static void __fastcall Hook_CohtmlModelSync(void* self) {
    if (GetCurrentThreadId() != g_uiMainTid) return g_origCohtmlSync(self);
    if (g_battleUi && GetFrameCount() >= 600) {
        const double workMs = GetFrameWorkMs();
        if ((workMs >= 3.8 && g_cohtmlSkipStreak < 2) || (workMs >= 5.2 && g_cohtmlSkipStreak < 6)) {
            ++g_cohtmlSkipStreak;
            ++g_cohtmlDeferred;
            return;
        }
    }
    g_cohtmlSkipStreak = 0;
    g_origCohtmlSync(self);
}

static void __fastcall Hook_ScaleformUpdate(void* self, float dt) {
    if (!self || GetCurrentThreadId() != g_uiMainTid || !g_battleUi || GetFrameCount() < 600) {
        g_origScaleformUpdate(self, dt);
        return;
    }
    SfSlot* slot = FindOrAddSfSlot(self);
    if (!slot) {
        g_origScaleformUpdate(self, dt);
        return;
    }
    if (!slot->nameChecked) {
        CheckCrosshairMovie(slot, self);
    }
    if (slot->isCrosshair) {
        g_origScaleformUpdate(self, dt);
        return;
    }
    const double workMs = GetFrameWorkMs();
    const bool normalDefer = (workMs >= 3.8 && slot->skipStreak < 2);
    const bool emergDefer = (!normalDefer && workMs >= 5.2 && slot->skipStreak < 6);
    if (normalDefer || emergDefer) {
        slot->pendingDt += dt;
        ++slot->skipStreak;
        ++g_sfDeferred;
        if (emergDefer) ++g_sfEmergencyDeferred;
        return;
    }
    float totalDt = dt + slot->pendingDt;
    slot->pendingDt = 0.0f;
    slot->skipStreak = 0;
    if (totalDt > 0.0160f) totalDt = 0.0160f;
    g_origScaleformUpdate(self, totalDt);
}

static DWORD WINAPI Hook_WaitForSingleObject(HANDLE hHandle, DWORD dwMilliseconds) {
    if (dwMilliseconds == INFINITE && GetCurrentThreadId() == g_mainTid && hHandle != nullptr) {
        for (int i = 0; i < 6; ++i) {
            DWORD r = g_origWFSO(hHandle, 0);
            if (r != WAIT_TIMEOUT) return r;
            _mm_pause();
            _mm_pause();
            _mm_pause();
            _mm_pause();
        }
    }
    return g_origWFSO(hHandle, dwMilliseconds);
}

static volatile LONG g_enableRenderPreSpin = 0;
static volatile LONG g_enableCondvarRecord = 0;
static volatile LONG g_fn2a24880Hooked = 0;

// Shared fn_2a24880 (RenderSystemDeviceAccess) detour so both RenderSyncOpt
// (35us lock-free pre-spin) and UiPaceOpt (render condvar capture for boost)
// can run simultaneously without colliding on the same prologue.
static void* __fastcall Hook_RenderSystemDeviceAccess(void* self, int arg2) {
    if (g_enableCondvarRecord && g_renderCondvar == nullptr && self != nullptr) {
        void* cnd = static_cast<uint8_t*>(self) + 0xf0;
        InterlockedCompareExchangePointer(&g_renderCondvar, cnd, nullptr);
    }
    if (g_enableRenderPreSpin && self && g_spinBudgetTicks > 0) {
        auto* devPtr = *reinterpret_cast<void* const*>(static_cast<const uint8_t*>(self) + 0x8);
        if (devPtr) {
            auto* pending = reinterpret_cast<volatile uint64_t*>(static_cast<uint8_t*>(self) + 0x98);
            if (*pending != 0) {
                LARGE_INTEGER t0, t1;
                QueryPerformanceCounter(&t0);
                do {
                    _mm_pause();
                    if (*pending == 0) break;
                    QueryPerformanceCounter(&t1);
                } while (static_cast<uint64_t>(t1.QuadPart - t0.QuadPart) < g_spinBudgetTicks);
            }
        }
    }
    return g_origRenderSystemDeviceAccess(self, arg2);
}

static bool EnsureFn2a24880Detoured(uintptr_t imgBase) {
    if (InterlockedCompareExchange(&g_fn2a24880Hooked, 0, 0) != 0) {
        return true;
    }
    static const uint8_t kExpectedPrologue[20] = {
        0x48, 0x89, 0x5c, 0x24, 0x08,
        0x48, 0x89, 0x6c, 0x24, 0x10,
        0x48, 0x89, 0x74, 0x24, 0x18,
        0x57, 0x41, 0x56, 0x41, 0x57
    };
    void* target = reinterpret_cast<void*>(imgBase + RVA_CPU_RENDER_DEVICE_ACCESS);
    if (memcmp(target, kExpectedPrologue, sizeof(kExpectedPrologue)) != 0) {
        OptLog(1, "WARNING: fn_2a24880 prologue mismatch; skipping detour");
        return false;
    }
    void* tramp = nullptr;
    if (!InstallDetour64(target, reinterpret_cast<void*>(&Hook_RenderSystemDeviceAccess),
                         sizeof(kExpectedPrologue), &tramp)) {
        return false;
    }
    g_origRenderSystemDeviceAccess = reinterpret_cast<PFN_RenderSystemDeviceAccess>(tramp);
    InterlockedExchange(&g_fn2a24880Hooked, 1);
    return true;
}

} // namespace

void InitExeOptimizer(DWORD mainThreadId) {
    g_mainTid = mainThreadId;
    QueryPerformanceFrequency(&g_qpcFreq);
    g_spinBudgetTicks = static_cast<uint64_t>(g_qpcFreq.QuadPart) * 35ULL / 1000000ULL;

    uintptr_t imgBase = 0;
    if (!IsExpectedWotExe(&imgBase)) {
        OptLog(1, "ExeOptimizer skipped: EXE signature mismatch");
        return;
    }

    HMODULE hExe = GetModuleHandleW(nullptr);
    void* orig = nullptr;
    if (HookModuleIAT(hExe, "KERNEL32.dll", "WaitForSingleObject",
                      reinterpret_cast<void*>(&Hook_WaitForSingleObject), &orig)) {
        if (orig) g_origWFSO = reinterpret_cast<PFN_WaitForSingleObject>(orig);
        OptLog(1, "Hooked WorldOfTanks.exe!WaitForSingleObject (hybrid micro-spin on Main Thread)");
    }

    InterlockedExchange(&g_enableRenderPreSpin, 1);
    if (EnsureFn2a24880Detoured(imgBase)) {
        OptLog(1, "Detoured fn_2a24880 (RenderSystemDeviceAccess 35us lock-free pre-spin)");
    }
}

void ShutdownExeOptimizer() {
}

static void TryBoostFromCnd(void* cnd) {
    void* target = g_renderCondvar;
    if (target != nullptr && cnd == target && GetCurrentThreadId() != g_uiMainTid) {
        if (InterlockedCompareExchange(&g_renderCmdBoosted, 1, 0) == 0) {
            BoostRenderCommandThreadCurrent();
            HMODULE hExe = GetModuleHandleW(nullptr);
            if (g_origCndBroadcast) {
                HookModuleIAT(hExe, "MSVCP140.dll", "_Cnd_broadcast",
                              reinterpret_cast<void*>(g_origCndBroadcast), nullptr);
            }
            if (g_origCndSignal) {
                HookModuleIAT(hExe, "MSVCP140.dll", "_Cnd_signal",
                              reinterpret_cast<void*>(g_origCndSignal), nullptr);
            }
        }
    }
}

static int __cdecl Hook_CndBroadcast(void* cnd) {
    TryBoostFromCnd(cnd);
    return g_origCndBroadcast(cnd);
}

static int __cdecl Hook_CndSignal(void* cnd) {
    TryBoostFromCnd(cnd);
    return g_origCndSignal(cnd);
}

static void __fastcall Hook_SoundResourceLoaderBg(void* self, void* bgTaskMgr) {
    if (self != nullptr && g_fnLoadBankVector != nullptr &&
        *reinterpret_cast<void* const*>(static_cast<const uint8_t*>(self) + 0x38) == nullptr) {
        uint8_t* task = *reinterpret_cast<uint8_t* const*>(static_cast<const uint8_t*>(self) + 0x30);
        if (task != nullptr) {
            uint8_t* it = *reinterpret_cast<uint8_t* const*>(task + 0x30);
            uint8_t* end = *reinterpret_cast<uint8_t* const*>(task + 0x38);
            if (it != nullptr && end > it) {
                ptrdiff_t span = end - it;
                if ((span % 16) == 0 && span <= 4096) {
                    for (; it < end; it += 16) {
                        void* bankVec = *reinterpret_cast<void* const*>(it);
                        if (bankVec != nullptr) {
                            g_fnLoadBankVector(bankVec);
                            InterlockedIncrement(&g_wwiseBgLoaded);
                        }
                    }
                }
            }
        }
    }
    g_origSoundResLoaderBg(self, bgTaskMgr);
}

static void __fastcall Hook_WwiseUnloadBankVector(void* bankVec) {
    if (bankVec != nullptr && g_fnWwiseUnloadBankAsync != nullptr &&
        GetCurrentThreadId() == g_uiMainTid && GetFrameCount() >= 600) {
        uint8_t* cur = *reinterpret_cast<uint8_t* const*>(bankVec);
        uint8_t* end = *reinterpret_cast<uint8_t* const*>(static_cast<const uint8_t*>(bankVec) + 8);
        if (cur != nullptr && end > cur) {
            ptrdiff_t span = end - cur;
            if ((span % 0x58) == 0 && span <= 0x58 * 256) {
                for (; cur < end; cur += 0x58) {
                    uint32_t bankId = *reinterpret_cast<const uint32_t*>(cur + 0x40);
                    uint8_t isPackage = *(cur + 0x51);
                    if (bankId != 0 && isPackage == 0) {
                        g_fnWwiseUnloadBankAsync(bankId, nullptr, &NoopWwiseBankCb, nullptr, 0);
                        *reinterpret_cast<uint32_t*>(cur + 0x40) = 0;
                        InterlockedIncrement(&g_wwiseAsyncUnloads);
                    }
                }
            }
        }
    }
    g_origUnloadBankVector(bankVec);
}

static inline void UpdateOptRebuildTailBeforeRemove(void* node) {
    if (node != nullptr && node == g_optRebuildTail) {
        g_optRebuildTail = *reinterpret_cast<uint8_t* const*>(static_cast<const uint8_t*>(node) + 0xa8);
    }
}

static void __fastcall Hook_RemoveFromPlayList(void* node) {
    UpdateOptRebuildTailBeforeRemove(node);
    g_origRemoveFromPlayList(node);
}

static void __fastcall Hook_RemoveFromOptPlayList(void* node) {
    UpdateOptRebuildTailBeforeRemove(node);
    g_origRemoveFromOptPlayList(node);
}

static void __fastcall Hook_GfxAdvancePlayList(void* rawMovieImpl, uint8_t nextFrame, float frameCatchUp) {
    if (GetCurrentThreadId() != g_uiMainTid || !g_battleUi)
        return g_origAdvance(rawMovieImpl, nextFrame, frameCatchUp);
    auto* movieImpl = static_cast<uint8_t*>(rawMovieImpl);
    if (!movieImpl) return;

    if (nextFrame != 0) {
        void* p18 = *reinterpret_cast<void* const*>(movieImpl + 0x18);
        using PFN_VtblE8 = void(__fastcall*)(void*);
        (*reinterpret_cast<PFN_VtblE8**>(p18))[0xe8 / 8](p18);
    }

    uint32_t f5340 = *reinterpret_cast<const uint32_t*>(movieImpl + 0x5340);
    if ((f5340 >> 19) & 1u) {
        *reinterpret_cast<uint32_t*>(movieImpl + 0x5340) = f5340 & ~(1u << 19);
        uint32_t f5344 = *reinterpret_cast<uint32_t*>(movieImpl + 0x5344) ^ 8u;
        *reinterpret_cast<uint32_t*>(movieImpl + 0x5344) = f5344;
        uint32_t curParity = (f5344 >> 3) & 1u;
        *reinterpret_cast<void**>(movieImpl + 0x5330) = nullptr;

        uint8_t* prevTail = g_optRebuildTail;
        g_optRebuildTail = nullptr;

        uint8_t* node = *reinterpret_cast<uint8_t* const*>(movieImpl + 0x5328);
        while (node != nullptr) {
            uint8_t* next = *reinterpret_cast<uint8_t* const*>(node + 0x98);
            if (next != nullptr) {
                _mm_prefetch(reinterpret_cast<const char*>(next), _MM_HINT_T0);
                _mm_prefetch(reinterpret_cast<const char*>(next + 0x40), _MM_HINT_T0);
                _mm_prefetch(reinterpret_cast<const char*>(next + 0x80), _MM_HINT_T0);
                _mm_prefetch(reinterpret_cast<const char*>(next + 0xc0), _MM_HINT_T0);
                uint8_t* next2 = *reinterpret_cast<uint8_t* const*>(next + 0x98);
                if (next2 != nullptr) {
                    _mm_prefetch(reinterpret_cast<const char*>(next2 + 0x80), _MM_HINT_T0);
                }
            }

            uint32_t fb8 = *reinterpret_cast<uint32_t*>(node + 0xb8);
            uint32_t mParity = (*reinterpret_cast<const uint32_t*>(movieImpl + 0x5344) >> 3) & 1u;
            bool inOpt = ((fb8 >> 21) & 1u) != 0 && ((((fb8 >> 23) ^ mParity) & 1u) == 0);
            if (!inOpt) {
                fb8 = (fb8 & ~(1u << 21)) & ~(1u << 23);
                fb8 |= (curParity << 23);
                *reinterpret_cast<uint32_t*>(node + 0xb8) = fb8;
                *reinterpret_cast<void**>(node + 0xa8) = nullptr;
                *reinterpret_cast<void**>(node + 0xa0) = nullptr;
            }

            if (!((*(node + 0x6a) >> 6) & 1u) && !((*(node + 0x88) >> 5) & 1u)) {
                if (!inOpt) {
                    using PFN_Vtbl340 = int(__fastcall*)(void*, int);
                    int wantOpt = (*reinterpret_cast<PFN_Vtbl340**>(node))[0x340 / 8](node, 0);
                    if (wantOpt == 1) {
                        fb8 = *reinterpret_cast<uint32_t*>(node + 0xb8);
                        uint16_t w6a = *reinterpret_cast<const uint16_t*>(node + 0x6a);
                        uint32_t cur5340 = *reinterpret_cast<const uint32_t*>(movieImpl + 0x5340);
                        uint32_t nowParity = (*reinterpret_cast<const uint32_t*>(movieImpl + 0x5344) >> 3) & 1u;
                        bool canAdd = !((fb8 >> 21) & 1u) && !((cur5340 >> 19) & 1u) &&
                                      !(w6a & 0x10u) && !(w6a & 0x1000u) &&
                                      (*reinterpret_cast<const int32_t*>(node + 0x2c) >= -1) &&
                                      (*reinterpret_cast<void* const*>(node + 0x98) != nullptr ||
                                       *reinterpret_cast<void* const*>(node + 0x90) != nullptr ||
                                       *reinterpret_cast<void* const*>(movieImpl + 0x5328) == node);
                        if (canAdd) {
                            if (g_optRebuildTail == nullptr && *reinterpret_cast<void* const*>(movieImpl + 0x5330) == nullptr) {
                                *reinterpret_cast<void**>(node + 0xa0) = nullptr;
                                *reinterpret_cast<void**>(node + 0xa8) = nullptr;
                                *reinterpret_cast<void**>(movieImpl + 0x5330) = node;
                                fb8 = ((fb8 | (1u << 21)) & ~(1u << 22) & ~(1u << 23)) | (nowParity << 23);
                                *reinterpret_cast<uint32_t*>(node + 0xb8) = fb8;
                                g_optRebuildTail = node;
                                ++g_sfOptFastLinks;
                            } else if (g_optRebuildTail != nullptr &&
                                       (((*reinterpret_cast<const uint32_t*>(g_optRebuildTail + 0xb8) >> 21) & 1u) != 0) &&
                                       ((((*reinterpret_cast<const uint32_t*>(g_optRebuildTail + 0xb8) >> 23) ^ nowParity) & 1u) == 0) &&
                                       *reinterpret_cast<void* const*>(g_optRebuildTail + 0xa0) == nullptr) {
                                *reinterpret_cast<void**>(node + 0xa0) = nullptr;
                                *reinterpret_cast<void**>(node + 0xa8) = g_optRebuildTail;
                                *reinterpret_cast<void**>(g_optRebuildTail + 0xa0) = node;
                                fb8 = ((fb8 | (1u << 21)) & ~(1u << 22) & ~(1u << 23)) | (nowParity << 23);
                                *reinterpret_cast<uint32_t*>(node + 0xb8) = fb8;
                                g_optRebuildTail = node;
                                ++g_sfOptFastLinks;
                            } else {
                                g_fnAddToOptPlayList(node);
                                ++g_sfOptFallbacks;
                                uint32_t nfb8 = *reinterpret_cast<const uint32_t*>(node + 0xb8);
                                uint32_t postParity = (*reinterpret_cast<const uint32_t*>(movieImpl + 0x5344) >> 3) & 1u;
                                if (((nfb8 >> 21) & 1u) && ((((nfb8 >> 23) ^ postParity) & 1u) == 0) &&
                                    *reinterpret_cast<void* const*>(node + 0xa0) == nullptr) {
                                    g_optRebuildTail = node;
                                }
                            }
                        } else if ((fb8 >> 21) & 1u) {
                            *reinterpret_cast<uint32_t*>(node + 0xb8) = fb8 & ~(1u << 22);
                        }
                    }
                }
                if (nextFrame != 0 || ((*reinterpret_cast<const uint32_t*>(node + 0xb8) >> 20) & 1u)) {
                    using PFN_Vtbl240 = void(__fastcall*)(void*, uint8_t, float);
                    (*reinterpret_cast<PFN_Vtbl240**>(node))[0x240 / 8](node, nextFrame, frameCatchUp);
                }
            }
            node = next;
        }
        g_optRebuildTail = prevTail;
        *reinterpret_cast<uint32_t*>(movieImpl + 0x5344) &= ~2u;
        return;
    }

    uint8_t* node = *reinterpret_cast<uint8_t* const*>(movieImpl + 0x5330);
    while (node != nullptr) {
        uint8_t* next = *reinterpret_cast<uint8_t* const*>(node + 0xa0);
        if (next != nullptr) {
            _mm_prefetch(reinterpret_cast<const char*>(next), _MM_HINT_T0);
            _mm_prefetch(reinterpret_cast<const char*>(next + 0x40), _MM_HINT_T0);
            _mm_prefetch(reinterpret_cast<const char*>(next + 0x80), _MM_HINT_T0);
            _mm_prefetch(reinterpret_cast<const char*>(next + 0xc0), _MM_HINT_T0);
            uint8_t* next2 = *reinterpret_cast<uint8_t* const*>(next + 0xa0);
            if (next2 != nullptr) {
                _mm_prefetch(reinterpret_cast<const char*>(next2 + 0x80), _MM_HINT_T0);
            }
        }
        uint16_t w6a = *reinterpret_cast<const uint16_t*>(node + 0x6a);
        if (!(w6a & 0x10u)) {
            uint32_t fb8 = *reinterpret_cast<const uint32_t*>(node + 0xb8);
            if ((fb8 >> 21) & 1u) {
                if ((fb8 >> 22) & 1u) {
                    Hook_RemoveFromOptPlayList(node);
                } else if (!(w6a & 0x40u) && (nextFrame != 0 || ((fb8 >> 20) & 1u)) && !(*(node + 0x88) & 0x20u)) {
                    using PFN_Vtbl240 = void(__fastcall*)(void*, uint8_t, float);
                    (*reinterpret_cast<PFN_Vtbl240**>(node))[0x240 / 8](node, nextFrame, frameCatchUp);
                }
            }
        }
        node = next;
    }
    *reinterpret_cast<uint32_t*>(movieImpl + 0x5344) &= ~2u;
}

static void __fastcall Hook_As3MarkPlayList(void* rawNode) {
    if (GetCurrentThreadId() != g_uiMainTid || !g_battleUi) return g_origMark(rawNode);
    auto* node = static_cast<uint8_t*>(rawNode);
    if (!node) return;
    ++g_sfMarkCalls;

    uint8_t* p20 = *reinterpret_cast<uint8_t* const*>(node + 0x20);
    uint8_t* movieImpl = *reinterpret_cast<uint8_t* const*>(p20 + 0x10);
    uint8_t* movieRoot = *reinterpret_cast<uint8_t* const*>(movieImpl + 0x18);
    g_fnAs3NotifyHash(movieRoot + 0x188, 0x1000015u);

    // Notification can rebind the playlist. Keep the original root for the closing notify.
    movieImpl = playlist::Link(playlist::Link(node, 0x20), 0x10);
    auto cleanup = [](uint8_t* sub) {
        void* obj = playlist::Link(sub, 0x18);
        using Frame = int(__fastcall*)(void*);
        int frame = (*reinterpret_cast<Frame**>(obj))[0x360 / 8](obj);
        g_fnAs3GotoCleanup(sub, frame);
    };
    if (movieImpl[0x5342] & 8)
        playlist::MarkTail<0x90>(node, cleanup);
    else
        playlist::MarkTail<0xa8>(node, cleanup);
    g_fnAs3NotifyHash(movieRoot + 0x188, 0x1000016u);
}

void SetBattleUiActive(bool active) {
    if (GetCurrentThreadId() != g_uiMainTid || active == g_battleUi) return;
    g_battleUi = active;
    // Movie addresses and accumulated dt belong to one arena only.
    g_sfSlotCount = 0;
    g_cohtmlSkipStreak = 0;
    OptLog(1, "Battle UI pacing active=%d", active);
}

void InitUiPacer(DWORD mainThreadId) {
    g_uiMainTid = mainThreadId;
    uintptr_t imgBase = 0;
    if (!IsExpectedWotExe(&imgBase)) {
        OptLog(1, "UiPacer skipped: EXE signature mismatch");
        return;
    }

    HMODULE hExe = GetModuleHandleW(nullptr);
    void* orig = nullptr;

    // EU #1011 GFx render traversal. Prefetch the next sibling while visiting
    // this child. Preserve the low flag bits in edi, clear them in the node
    // and test bit 9 directly. Both successors overwrite rcx before use.
    static const uint8_t oldWalk[] = {
        0x41,0x8b,0x4c,0x24,0x4c,0x4c,0x8b,0xf0,0x8b,0xf9,0x41,0x8b,0xd5,0x83,0xe1,0xfc,
        0x83,0xe7,0x03,0x41,0x89,0x4c,0x24,0x4c,0x41,0x0b,0xfd,0x0f,0xb7,0x40,0x0a,
        0x83,0xe2,0x40,0x66,0xc1,0xe8,0x09,0xa8,0x01
    };
    static const uint8_t newWalk[] = {
        0x49,0x8b,0x4c,0x24,0x18, 0x0f,0x18,0x49,0x28, // rcx = next, prefetcht0 [rcx+28h]
        0x4c,0x8b,0xf0, 0x41,0x8b,0x7c,0x24,0x4c,
        0x41,0x83,0x64,0x24,0x4c,0xfc, 0x83,0xe7,0x03, 0x41,0x0b,0xfd,
        0x41,0x8b,0xd5, 0x83,0xe2,0x40, 0x41,0xf6,0x46,0x0b,0x02
    };
    static_assert(sizeof(oldWalk) == sizeof(newWalk), "GFx loop length");
    bool prefetched = PatchMemoryBytes(reinterpret_cast<void*>(imgBase + RVA_CPU_PREFETCH_PATCH),
                                       oldWalk, newWalk, sizeof(oldWalk));
    OptLog(1, "GFx sibling prefetch=%d", prefetched);

    InterlockedExchange(&g_enableCondvarRecord, 1);
    if (EnsureFn2a24880Detoured(imgBase)) {
        if (HookModuleIAT(hExe, "MSVCP140.dll", "_Cnd_broadcast",
                          reinterpret_cast<void*>(&Hook_CndBroadcast), &orig) && orig) {
            g_origCndBroadcast = reinterpret_cast<PFN_CndWake>(orig);
        }
        if (HookModuleIAT(hExe, "MSVCP140.dll", "_Cnd_signal",
                          reinterpret_cast<void*>(&Hook_CndSignal), &orig) && orig) {
            g_origCndSignal = reinterpret_cast<PFN_CndWake>(orig);
        }
        OptLog(1, "Hooked fn_2a24880 + _Cnd_broadcast/_Cnd_signal for Render Command Thread boost");
    }

    static const uint8_t kCohtmlPrologue[14] = {
        0x48, 0x89, 0x5c, 0x24, 0x08, 0x57, 0x48, 0x83, 0xec, 0x20, 0x48, 0x8b, 0x79, 0x18
    };
    void* cohtmlTarget = reinterpret_cast<void*>(imgBase + RVA_CPU_COHTML_TICK);
    if (memcmp(cohtmlTarget, kCohtmlPrologue, sizeof(kCohtmlPrologue)) == 0) {
        void* tramp = nullptr;
        if (InstallDetour64(cohtmlTarget, reinterpret_cast<void*>(&Hook_CohtmlModelSync),
                            sizeof(kCohtmlPrologue), &tramp)) {
            g_origCohtmlSync = reinterpret_cast<PFN_CohtmlModelSync>(tramp);
            OptLog(1, "Detoured fn_4e7f70 (CohtmlModelSync frame-budget pacer)");
        }
    } else {
        OptLog(1, "WARNING: fn_4e7f70 prologue mismatch; skipping Cohtml pacer");
    }

    static const uint8_t kSfPrologue[14] = {
        0x40, 0x53, 0x48, 0x83, 0xec, 0x30, 0x0f, 0x29, 0x74, 0x24, 0x20, 0x48, 0x8b, 0xd9
    };
    void* sfTarget = reinterpret_cast<void*>(imgBase + RVA_CPU_SCALEFORM_TICK);
    if (memcmp(sfTarget, kSfPrologue, sizeof(kSfPrologue)) == 0) {
        void* tramp = nullptr;
        if (InstallDetour64(sfTarget, reinterpret_cast<void*>(&Hook_ScaleformUpdate),
                            sizeof(kSfPrologue), &tramp)) {
            g_origScaleformUpdate = reinterpret_cast<PFN_ScaleformUpdate>(tramp);
            OptLog(1, "Detoured fn_2372cd0 (FlashGUIComponent::update frame-budget pacer)");
        }
    } else {
        OptLog(1, "WARNING: fn_2372cd0 prologue mismatch; skipping Scaleform pacer");
    }

    // V11 #1: Wwise background SoundBank preload (Sound::ResourceLoader vtable[+0x08] at 0x3b45d90)
    static const uint8_t kLoadVecHead[10] = {0x48, 0x89, 0x5c, 0x24, 0x10, 0x48, 0x89, 0x6c, 0x24, 0x18};
    uint64_t expectedResBg = static_cast<uint64_t>(imgBase + RVA_CPU_SOUND_RES_BG);
    uint64_t hookResBg = reinterpret_cast<uint64_t>(&Hook_SoundResourceLoaderBg);
    if (memcmp(reinterpret_cast<void*>(imgBase + RVA_CPU_LOAD_BANK_VECTOR), kLoadVecHead, sizeof(kLoadVecHead)) == 0 &&
        PatchMemoryBytes(reinterpret_cast<void*>(imgBase + RVA_CPU_SOUND_RES_LOADER_VTBL_BG), &expectedResBg, &hookResBg, sizeof(expectedResBg))) {
        g_fnLoadBankVector = reinterpret_cast<PFN_LoadBankVector>(imgBase + RVA_CPU_LOAD_BANK_VECTOR);
        g_origSoundResLoaderBg = reinterpret_cast<PFN_SoundResLoaderBg>(imgBase + RVA_CPU_SOUND_RES_BG);
        OptLog(1, "Hooked Sound::ResourceLoader::doBackgroundTask (vtable 0x3b45d90 -> bg SoundBank preload)");
    } else {
        OptLog(1, "WARNING: Sound::ResourceLoader vtable/target mismatch; skipping bg SoundBank preload");
    }

    // V11 #1b: Wwise async UnloadBank on Main Thread (0x25e03a0 -> 0x3449580)
    static const uint8_t kUnloadVecPrologue[20] = {
        0x48, 0x89, 0x5c, 0x24, 0x10, 0x48, 0x89, 0x6c, 0x24, 0x18,
        0x48, 0x89, 0x74, 0x24, 0x20, 0x57, 0x41, 0x56, 0x41, 0x57
    };
    static const uint8_t kUnloadAsyncHead[10] = {0x48, 0x8b, 0xc4, 0x48, 0x81, 0xec, 0x98, 0x00, 0x00, 0x00};
    void* unloadVecTarget = reinterpret_cast<void*>(imgBase + RVA_CPU_UNLOAD_BANK_VECTOR);
    if (memcmp(unloadVecTarget, kUnloadVecPrologue, sizeof(kUnloadVecPrologue)) == 0 &&
        memcmp(reinterpret_cast<void*>(imgBase + RVA_CPU_WWISE_UNLOAD_ASYNC), kUnloadAsyncHead, sizeof(kUnloadAsyncHead)) == 0) {
        void* tramp = nullptr;
        if (InstallDetour64(unloadVecTarget, reinterpret_cast<void*>(&Hook_WwiseUnloadBankVector),
                            sizeof(kUnloadVecPrologue), &tramp)) {
            g_origUnloadBankVector = reinterpret_cast<PFN_UnloadBankVector>(tramp);
            g_fnWwiseUnloadBankAsync = reinterpret_cast<PFN_WwiseUnloadBankAsync>(imgBase + RVA_CPU_WWISE_UNLOAD_ASYNC);
            OptLog(1, "Detoured fn_25e03a0 (Wwise async UnloadBank)");
        }
    } else {
        OptLog(1, "WARNING: fn_25e03a0/0x3449580 mismatch; skipping async UnloadBank");
    }

    // V12/V13: OcclusionQuery 0x32cef20 left stock (early abort causes 0xffff overdraw).

    // V11 #3a: Scaleform GFx O(N) playlist rebuild (0x17e9d70 + 0x184ca80 + 0x184cb90)
    static const uint8_t kAdvListPrologue[15] = {
        0x40, 0x55, 0x56, 0x48, 0x83, 0xec, 0x38, 0x0f, 0x29, 0x74, 0x24, 0x20, 0x0f, 0x28, 0xf2
    };
    static const uint8_t kRemListPrologue[14] = {
        0x48, 0x8b, 0x41, 0x20, 0x45, 0x33, 0xc9, 0x44, 0x8b, 0x81, 0xb8, 0x00, 0x00, 0x00
    };
    static const uint8_t kRemOptPrologue[14] = {
        0x48, 0x8b, 0x41, 0x20, 0x8b, 0x91, 0xb8, 0x00, 0x00, 0x00, 0x4c, 0x8b, 0x40, 0x10
    };
    void* advListTarget = reinterpret_cast<void*>(imgBase + RVA_CPU_GFX_ADVANCE_PLAYLIST);
    void* remListTarget = reinterpret_cast<void*>(imgBase + RVA_CPU_GFX_REMOVE_PLAYLIST);
    void* remOptTarget  = reinterpret_cast<void*>(imgBase + RVA_CPU_GFX_REMOVE_OPT_PLAYLIST);
    if (memcmp(advListTarget, kAdvListPrologue, sizeof(kAdvListPrologue)) == 0 &&
        memcmp(remListTarget, kRemListPrologue, sizeof(kRemListPrologue)) == 0 &&
        memcmp(remOptTarget,  kRemOptPrologue,  sizeof(kRemOptPrologue))  == 0) {
        void *tAdv = nullptr, *tRem = nullptr, *tRemOpt = nullptr;
        auto restorePrologue = [](void* addr, const uint8_t* bytes, size_t len) {
            DWORD oldProt = 0;
            if (VirtualProtect(addr, len, PAGE_EXECUTE_READWRITE, &oldProt)) {
                memcpy(addr, bytes, len);
                FlushInstructionCache(GetCurrentProcess(), addr, len);
                DWORD dummy = 0;
                VirtualProtect(addr, len, oldProt, &dummy);
            }
        };
        bool okRem = InstallDetour64(remListTarget, reinterpret_cast<void*>(&Hook_RemoveFromPlayList), sizeof(kRemListPrologue), &tRem);
        if (okRem) g_origRemoveFromPlayList = reinterpret_cast<PFN_GfxRemoveFromList>(tRem);
        bool okRemOpt = okRem && InstallDetour64(remOptTarget, reinterpret_cast<void*>(&Hook_RemoveFromOptPlayList), sizeof(kRemOptPrologue), &tRemOpt);
        if (okRemOpt) g_origRemoveFromOptPlayList = reinterpret_cast<PFN_GfxRemoveFromList>(tRemOpt);
        bool okAdv = okRemOpt && InstallDetour64(advListTarget, reinterpret_cast<void*>(&Hook_GfxAdvancePlayList), sizeof(kAdvListPrologue), &tAdv);
        if (okAdv) {
            g_origAdvance = reinterpret_cast<PFN_GfxAdvancePlayList>(tAdv);
            g_fnAddToOptPlayList = reinterpret_cast<PFN_GfxAddToOptPlayList>(imgBase + RVA_CPU_GFX_ADD_OPT_PLAYLIST);
            OptLog(1, "Detoured GFx AdvancePlayList (0x17e9d70 O(N) tail rebuild) + Remove hooks");
        } else {
            if (okRemOpt) {
                restorePrologue(remOptTarget, kRemOptPrologue, sizeof(kRemOptPrologue));
                g_origRemoveFromOptPlayList = nullptr;
            }
            if (okRem) {
                restorePrologue(remListTarget, kRemListPrologue, sizeof(kRemListPrologue));
                g_origRemoveFromPlayList = nullptr;
            }
            OptLog(1, "WARNING: GFx AdvancePlayList partial detour failed; rolled back");
        }
    } else {
        OptLog(1, "WARNING: GFx AdvancePlayList prologue mismatch; skipping O(N) rebuild");
    }

    // Scaleform AS3 MarkPlayList with link reload after cleanup (0x19deaf0)
    static const uint8_t kMarkListPrologue[15] = {
        0x48, 0x89, 0x5c, 0x24, 0x08, 0x48, 0x89, 0x74, 0x24, 0x10, 0x57, 0x48, 0x83, 0xec, 0x20
    };
    void* markListTarget = reinterpret_cast<void*>(imgBase + RVA_CPU_AS3_MARK_PLAYLIST);
    if (memcmp(markListTarget, kMarkListPrologue, sizeof(kMarkListPrologue)) == 0) {
        g_fnAs3NotifyHash = reinterpret_cast<PFN_As3NotifyHash>(imgBase + RVA_CPU_AS3_NOTIFY_HASH);
        g_fnAs3GotoCleanup = reinterpret_cast<PFN_As3GotoCleanup>(imgBase + RVA_CPU_AS3_GOTO_CLEANUP);
        void* tMark = nullptr;
        if (InstallDetour64(markListTarget, reinterpret_cast<void*>(&Hook_As3MarkPlayList),
                            sizeof(kMarkListPrologue), &tMark)) {
            g_origMark = reinterpret_cast<decltype(g_origMark)>(tMark);
            OptLog(1, "Detoured AS3 MarkPlayList (0x19deaf0 cleanup-safe traversal)");
        }
    } else {
        OptLog(1, "WARNING: AS3 MarkPlayList prologue mismatch; skipping");
    }
}

void ShutdownUiPacer() {
    if (GetCpuOptConfig().uiPaceOpt) {
        OptLog(1, "UiPacer stats: cohtmlDeferred=%llu sfDeferred=%llu sfEmerg=%llu wwiseBgLoaded=%ld wwiseAsyncUnloads=%ld sfOptFast=%llu sfOptFallback=%llu sfMark=%llu",
               g_cohtmlDeferred, g_sfDeferred, g_sfEmergencyDeferred,
               static_cast<long>(g_wwiseBgLoaded), static_cast<long>(g_wwiseAsyncUnloads),
               g_sfOptFastLinks, g_sfOptFallbacks, g_sfMarkCalls);
    }
}
