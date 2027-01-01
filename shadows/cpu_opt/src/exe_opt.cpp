#include "playlist.h"
#include "exe_opt.h"
#include "config.h"
#include "frame_tracker.h"
#include "hook_utils.h"
#include "hidden_ui.h"
#include "key_hash.h"
#include "generated_manifest.h"
#include "os_sched.h"
#include "ui_pacer.h"

#include <stdint.h>
#include <initializer_list>
#include <string.h>

namespace {

using PFN_RenderSystemDeviceAccess = void* (__fastcall*)(void* self, int arg2);

static PFN_RenderSystemDeviceAccess g_origRenderSystemDeviceAccess = nullptr;

using PFN_ScaleformUpdate = void(__fastcall*)(void* self, float dt);
using PFN_CndWake = int(__cdecl*)(void* cnd);

static bool g_battleUi = false;
static DWORD g_uiMainTid = 0;
static PFN_ScaleformUpdate g_origScaleformUpdate = nullptr;
static PFN_CndWake g_origCndBroadcast = nullptr;
static PFN_CndWake g_origCndSignal = nullptr;
static void* volatile g_renderCondvar = nullptr;
static volatile LONG g_renderCmdBoosted = 0;

static unsigned long long g_sfDeferred = 0;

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

// Render thread only: see hidden_ui.h.
using PFN_GfxUpdateTransform = void(__fastcall*)(uint8_t* node, void* hal, void* data, void* args, unsigned flags);
using PFN_GfxNodeChanges = void(__fastcall*)(void* hal, void* context, uint8_t** pages, bool viewportChanged);
using PFN_GfxQueueUpdate = void(__fastcall*)(uint8_t* root, uint8_t* node, unsigned flags);
using PFN_GfxNodeData = const uint8_t*(__fastcall*)(void* entry);
static PFN_GfxUpdateTransform g_origUpdateTransform = nullptr;
static PFN_GfxNodeChanges g_origNodeChanges = nullptr;
static PFN_GfxQueueUpdate g_fnQueueUpdate = nullptr;
static PFN_GfxNodeData g_fnNodeData = nullptr;

static void __fastcall Hook_GfxUpdateTransform(uint8_t* node, void* hal, void* data, void* args, unsigned flags) {
    if (!hidden_ui::CanSkip(node)) g_origUpdateTransform(node, hal, data, args, flags);
}

static void __fastcall Hook_GfxNodeChanges(void* hal, void* context, uint8_t** pages, bool viewportChanged) {
    hidden_ui::QueueShown(*pages, [](uint8_t* node) {
        return (g_fnNodeData(hidden_ui::At<void*>(node, 0x28))[0xa] & 1) != 0;
    }, g_fnQueueUpdate);
    g_origNodeChanges(hal, context, pages, viewportChanged);
}

// See key_hash.h. Only the draw recorder's call is remembered: loading hashes other, long data on many threads.
static const void* g_pipelineHashReturn = nullptr;
static volatile LONG g_keyMemos = 0;
static thread_local key_hash::Memo* t_keyMemo = nullptr;
static thread_local bool t_keyMemoAsked = false;

static __attribute__((noinline)) void MakeKeyMemo() {
    t_keyMemoAsked = true;
    // Never freed: the main thread and the workers record, and they live as long as the game.
    if (InterlockedIncrement(&g_keyMemos) > 32) return;
    t_keyMemo = static_cast<key_hash::Memo*>(
        VirtualAlloc(nullptr, sizeof(key_hash::Memo), MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE));
}

static uint64_t __fastcall Hook_HashBytes(const uint8_t* bytes, size_t size) {
    if (__builtin_return_address(0) != g_pipelineHashReturn) return key_hash::Fnv1a(bytes, size);
    if (!t_keyMemoAsked) MakeKeyMemo();
    return t_keyMemo ? t_keyMemo->Hash(bytes, size) : key_hash::Fnv1a(bytes, size);
}

static uint8_t* g_optRebuildTail = nullptr;
using PFN_GfxNode = void(__fastcall*)(uint8_t* node);
static PFN_GfxNode g_fnUpdateText = nullptr;
static PFN_GfxNode g_origChildrenOpt = nullptr;
static playlist::WalkOrder g_playOrders[4], g_textOrders[4];
static unsigned g_oldestPlayOrder = 0, g_oldestTextOrder = 0;
static unsigned long long g_sfOptFastLinks = 0;
static unsigned long long g_sfOptFallbacks = 0;
static unsigned long long g_sfMarkCalls = 0;

struct SfSlot {
    void* obj;
    ui_pacer::Baseline baseline;
    ui_pacer::Deferral deferral;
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
        s->baseline = {};
        s->deferral = {};
        return s;
    }
    return nullptr;
}

// The crosshair must never lag. A movie whose name cannot be read counts as one.
static bool MayDeferMovie(const void* self) {
    uintptr_t p1 = *reinterpret_cast<const uintptr_t*>(static_cast<const uint8_t*>(self) + 0x1e0);
    if (p1 <= 0x10000ULL) return false;
    uintptr_t p2 = *reinterpret_cast<const uintptr_t*>(p1 + 0x18);
    if (p2 <= 0x10000ULL) return false;
    const uint8_t* strObj = reinterpret_cast<const uint8_t*>(p2 + 8);
    size_t sz = *reinterpret_cast<const size_t*>(strObj + 0x10);
    size_t cap = *reinterpret_cast<const size_t*>(strObj + 0x18);
    if (sz == 0 || sz >= 256 || cap < sz) return false;
    const char* str = (cap > 15) ? *reinterpret_cast<const char* const*>(strObj)
                                 : reinterpret_cast<const char*>(strObj);
    if (!str) return false;
    char name[256];
    memcpy(name, str, sz);
    name[sz] = '\0';
    return strstr(name, "Crosshair") == nullptr && strstr(name, "crosshair") == nullptr;
}

static double NowMs() {
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    return static_cast<double>(now.QuadPart) * 1000.0 / static_cast<double>(GetQpcFreq());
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
    const double workMs = GetFrameWorkMs();
    slot->baseline.Observe(workMs);
    const bool spike = slot->baseline.IsSpike(workMs) && MayDeferMovie(self);
    if (slot->deferral.ShouldDefer(spike, NowMs())) {
        slot->deferral.pendingDt += dt;
        ++g_sfDeferred;
        return;
    }
    g_origScaleformUpdate(self, slot->deferral.TakeDt(dt));
}

static volatile LONG g_enableCondvarRecord = 0;
static volatile LONG g_fn2a24880Hooked = 0;

// fn_2a24880 (RenderSystemDeviceAccess) detour: UiPaceOpt takes the render condvar from it for the boost.
static void* __fastcall Hook_RenderSystemDeviceAccess(void* self, int arg2) {
    if (g_enableCondvarRecord && g_renderCondvar == nullptr && self != nullptr) {
        void* cnd = static_cast<uint8_t*>(self) + 0xf0;
        InterlockedCompareExchangePointer(&g_renderCondvar, cnd, nullptr);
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

static void __fastcall UpdateChangedText(uint8_t* movie) {
    auto* order = GetCurrentThreadId() == g_uiMainTid
        ? &playlist::WalkOrder::Begin(g_textOrders, g_oldestTextOrder, movie) : nullptr;
    playlist::UpdateChangedText(movie, order, g_fnUpdateText);
}

// Refreshes the play-list state of every child, reading each one. Fetch them together instead of one by one.
static void __fastcall Hook_GfxChildrenOpt(uint8_t* node) {
    auto* child = *reinterpret_cast<uint8_t* const* const*>(node + 0xd8);
    const uint64_t count = *reinterpret_cast<const uint64_t*>(node + 0xe0);
    for (uint64_t i = 0; i < count && i < 32; ++i) {
        const uint8_t* c = child[i * 2];
        playlist::Prefetch(c);
        playlist::Prefetch(c + 0x6a);
        playlist::Prefetch(c + 0xb8);
    }
    g_origChildrenOpt(node);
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

    auto& order = playlist::WalkOrder::Begin(g_playOrders, g_oldestPlayOrder, movieImpl);
    uint8_t* node = *reinterpret_cast<uint8_t* const*>(movieImpl + 0x5330);
    while (node != nullptr) {
        uint8_t* next = *reinterpret_cast<uint8_t* const*>(node + 0xa0);
        for (const uint8_t* soon : {order.Visit(node), static_cast<const uint8_t*>(next)}) {
            if (!soon) continue;
            playlist::Prefetch(soon);
            playlist::Prefetch(soon + 0x40);
            playlist::Prefetch(soon + 0x80);
            playlist::Prefetch(soon + 0xc0);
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

unsigned long long GetDeferredHudUpdates() { return g_sfDeferred; }

void SetBattleUiActive(bool active) {
    if (GetCurrentThreadId() != g_uiMainTid || active == g_battleUi) return;
    g_battleUi = active;
    // Movie addresses, baselines and pending dt belong to one arena only.
    g_sfSlotCount = 0;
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

    static const uint8_t kSfPrologue[14] = {
        0x40, 0x53, 0x48, 0x83, 0xec, 0x30, 0x0f, 0x29, 0x74, 0x24, 0x20, 0x48, 0x8b, 0xd9
    };
    void* sfTarget = reinterpret_cast<void*>(imgBase + RVA_CPU_SCALEFORM_TICK);
    if (memcmp(sfTarget, kSfPrologue, sizeof(kSfPrologue)) == 0) {
        void* tramp = nullptr;
        if (InstallDetour64(sfTarget, reinterpret_cast<void*>(&Hook_ScaleformUpdate),
                            sizeof(kSfPrologue), &tramp)) {
            g_origScaleformUpdate = reinterpret_cast<PFN_ScaleformUpdate>(tramp);
            OptLog(1, "Detoured fn_2372cd0 (FlashGUIComponent::update spike pacer)");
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

    // The text list walk sits inside a larger function: r13 must end up 0, rbx and rdi are dead after it.
    static const uint8_t kTextWalk[] = {
        0x49,0x8b,0x9f,0x78,0x53,0x00,0x00, 0x49,0x8d,0x87,0x70,0x53,0x00,0x00, 0x48,0x85,0xc0, 0x48,0x8d,0x78,0xf0,
        0x41,0xbd,0x00,0x00,0x00,0x00, 0x49,0x0f,0x44,0xfd, 0x48,0x3b,0xdf, 0x74,0x17, 0x44,0x38,0xab,0xd0,0x00,0x00,0x00,
        0x7d,0x08, 0x48,0x8b,0xcb, 0xe8,0xd3,0x6a,0x07,0x00, 0x48,0x8b,0x5b,0x18, 0xeb,0xe4
    };
    uint8_t textCall[] = {
        0x45,0x33,0xed, 0x49,0x8b,0xcf, 0x48,0xb8,0,0,0,0,0,0,0,0, 0xff,0xd0, 0xeb,0 // xor r13d,r13d; rcx = movie; call; skip the rest
    };
    textCall[sizeof(textCall) - 1] = sizeof(kTextWalk) - sizeof(textCall);
    PFN_GfxNode updateChangedText = &UpdateChangedText;
    memcpy(textCall + 8, &updateChangedText, sizeof(updateChangedText));
    auto* textWalk = reinterpret_cast<uint8_t*>(imgBase + RVA_CPU_GFX_TEXT_LIST_WALK);
    int32_t updateText; // the walk's own call, at 0x30
    memcpy(&updateText, kTextWalk + 0x31, sizeof(updateText));
    g_fnUpdateText = reinterpret_cast<PFN_GfxNode>(textWalk + 0x35 + updateText);
    const bool textOk = memcmp(textWalk, kTextWalk, sizeof(kTextWalk)) == 0 &&
                        PatchMemoryBytes(textWalk, nullptr, textCall, sizeof(textCall));

    static const uint8_t kChildrenPrologue[17] = {
        0x40,0x55, 0x41,0x56, 0x41,0x57, 0x48,0x83,0xec,0x20, 0x44,0x8b,0xb1,0xb8,0x00,0x00,0x00
    };
    auto* childrenOpt = reinterpret_cast<uint8_t*>(imgBase + RVA_CPU_GFX_CHILDREN_OPT);
    void* tChildren = nullptr;
    const bool childrenOk = memcmp(childrenOpt, kChildrenPrologue, sizeof(kChildrenPrologue)) == 0 &&
                            InstallDetour64(childrenOpt, reinterpret_cast<void*>(&Hook_GfxChildrenOpt),
                                            sizeof(kChildrenPrologue), &tChildren);
    g_origChildrenOpt = reinterpret_cast<PFN_GfxNode>(tChildren);
    OptLog(1, "GFx list prefetch: text=%d children=%d", textOk, childrenOk);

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

void InitHiddenUiSkip() {
    uintptr_t imgBase = 0;
    if (!IsExpectedWotExe(&imgBase)) {
        OptLog(1, "Hidden HUD skip off: EXE signature mismatch");
        return;
    }
    static const uint8_t kUpdatePrologue[15] = {
        0x48, 0x8b, 0xc4, 0x4c, 0x89, 0x40, 0x18, 0x48, 0x89, 0x50, 0x10, 0x48, 0x89, 0x48, 0x08
    };
    static const uint8_t kChangesPrologue[15] = {
        0x44, 0x88, 0x4c, 0x24, 0x20, 0x48, 0x89, 0x54, 0x24, 0x10, 0x53, 0x56, 0x57, 0x41, 0x56
    };
    static const uint8_t kQueuePrologue[13] = {
        0x83, 0x7a, 0x4c, 0x00, 0x7c, 0x17, 0x48, 0x8b, 0x81, 0xb0, 0x00, 0x00, 0x00
    };
    static const uint8_t kDataPrologue[13] = {
        0x4c, 0x8b, 0xc1, 0x48, 0xb8, 0x67, 0x66, 0x66, 0x66, 0x66, 0x66, 0x66, 0x66
    };
    void* update = reinterpret_cast<void*>(imgBase + RVA_CPU_GFX_UPDATE_TRANSFORM);
    void* changes = reinterpret_cast<void*>(imgBase + RVA_CPU_GFX_NODE_CHANGES);
    g_fnQueueUpdate = reinterpret_cast<PFN_GfxQueueUpdate>(imgBase + RVA_CPU_GFX_QUEUE_UPDATE);
    g_fnNodeData = reinterpret_cast<PFN_GfxNodeData>(imgBase + RVA_CPU_GFX_NODE_DATA);
    void *origChanges = nullptr, *origUpdate = nullptr;
    // The update on showing goes in first: alone it is harmless, but the skip needs it.
    bool ok = memcmp(update, kUpdatePrologue, sizeof(kUpdatePrologue)) == 0 &&
              memcmp(changes, kChangesPrologue, sizeof(kChangesPrologue)) == 0 &&
              memcmp(reinterpret_cast<void*>(g_fnQueueUpdate), kQueuePrologue, sizeof(kQueuePrologue)) == 0 &&
              memcmp(reinterpret_cast<const void*>(g_fnNodeData), kDataPrologue, sizeof(kDataPrologue)) == 0 &&
              InstallDetour64(changes, reinterpret_cast<void*>(&Hook_GfxNodeChanges), sizeof(kChangesPrologue), &origChanges);
    if (ok) {
        g_origNodeChanges = reinterpret_cast<PFN_GfxNodeChanges>(origChanges);
        ok = InstallDetour64(update, reinterpret_cast<void*>(&Hook_GfxUpdateTransform), sizeof(kUpdatePrologue), &origUpdate);
        g_origUpdateTransform = reinterpret_cast<PFN_GfxUpdateTransform>(origUpdate);
    }
    OptLog(1, "Hidden HUD skip=%d", ok);
}

void InitPipelineHash() {
    uintptr_t imgBase = 0;
    if (!IsExpectedWotExe(&imgBase)) {
        OptLog(1, "Pipeline hash off: EXE signature mismatch");
        return;
    }
    static const uint8_t kHash[] = { // all of it: 64-bit FNV-1a
        0x45,0x33,0xc9, 0x48,0xb8,0x25,0x23,0x22,0x84,0xe4,0x9c,0xf2,0xcb, 0x48,0x85,0xd2, 0x74,0x22,
        0x49,0xba,0xb3,0x01,0x00,0x00,0x00,0x01,0x00,0x00, 0x0f,0x1f,0x40,0x00,
        0x46,0x0f,0xb6,0x04,0x09, 0x49,0xff,0xc1, 0x49,0x33,0xc0, 0x49,0x0f,0xaf,0xc2, 0x4c,0x3b,0xca, 0x72,0xec, 0xc3
    };
    auto* hash = reinterpret_cast<uint8_t*>(imgBase + RVA_CPU_HASH_BYTES);
    auto* call = reinterpret_cast<uint8_t*>(imgBase + RVA_CPU_PIPELINE_HASH_CALL);
    int32_t distance;
    memcpy(&distance, call + 1, sizeof(distance));
    g_pipelineHashReturn = call + 5;
    void* unused = nullptr;
    const bool ok = memcmp(hash, kHash, sizeof(kHash)) == 0 && *call == 0xe8 && call + 5 + distance == hash &&
                    InstallDetour64(hash, reinterpret_cast<void*>(&Hook_HashBytes), 16, &unused);
    OptLog(1, "Pipeline hash=%d", ok);
}

void ShutdownUiPacer() {
    if (GetCpuOptConfig().uiPaceOpt) {
        OptLog(1, "UiPacer stats: sfDeferred=%llu wwiseBgLoaded=%ld wwiseAsyncUnloads=%ld sfOptFast=%llu sfOptFallback=%llu sfMark=%llu",
               g_sfDeferred,
               static_cast<long>(g_wwiseBgLoaded), static_cast<long>(g_wwiseAsyncUnloads),
               g_sfOptFastLinks, g_sfOptFallbacks, g_sfMarkCalls);
    }
}
