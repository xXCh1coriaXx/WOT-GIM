#include "proxy_d3d11.h"
#include "config.h"
#include "proxy_shared.h"

#include <math.h>
#include <string.h>
#include <wchar.h>

#include "generated_manifest.h"
#include "scenery_detail.h"

struct ExtIfaceIid {
    GUID iid;
    const char* name;
    volatile LONG logged;
};
// These interfaces lead around the proxy; log the first request of each so
// in-game logs show whether the client uses them.
static ExtIfaceIid g_extIfaces[] = {
    {{0xa04bfb29, 0x08ef, 0x43d6, {0xa4, 0x9c, 0xa9, 0xbd, 0xbd, 0xcb, 0xe6, 0x86}}, "ID3D11Device1", 0},
    {{0x9d06dffa, 0xd1e5, 0x4d07, {0x83, 0xa8, 0x1b, 0xb1, 0x23, 0xf2, 0xf8, 0x41}}, "ID3D11Device2", 0},
    {{0xa05c8c37, 0xd2c6, 0x4732, {0xb3, 0xa0, 0x9c, 0xe0, 0xb0, 0xdc, 0x9a, 0xe6}}, "ID3D11Device3", 0},
    {{0x8992ab71, 0x02e6, 0x4b8d, {0xba, 0x48, 0xb0, 0x56, 0xdc, 0xda, 0x42, 0xc4}}, "ID3D11Device4", 0},
    {{0x8ffde202, 0xa0e7, 0x45df, {0x9e, 0x01, 0xe8, 0x37, 0x80, 0x1b, 0x5e, 0xa0}}, "ID3D11Device5", 0},
    {{0xbb2c6faa, 0xb5fb, 0x4082, {0x8e, 0x6b, 0x38, 0x8b, 0x8c, 0xfa, 0x90, 0xe1}}, "ID3D11DeviceContext1", 0},
    {{0x420d5b32, 0xb90c, 0x4da4, {0xbe, 0xf0, 0x35, 0x9f, 0x6a, 0x24, 0xa8, 0x3a}}, "ID3D11DeviceContext2", 0},
    {{0xb4e3c01d, 0xe79e, 0x4637, {0x91, 0xb2, 0x51, 0x0e, 0x9f, 0x4c, 0x9b, 0x8f}}, "ID3D11DeviceContext3", 0},
    {{0x917600da, 0xf58c, 0x4c33, {0x98, 0xd8, 0x3e, 0x15, 0xb3, 0x90, 0xfa, 0x24}}, "ID3D11DeviceContext4", 0},
};

bool LogExtendedIfaceRequest(REFIID riid) {
    for (ExtIfaceIid& e : g_extIfaces) {
        if (memcmp(&e.iid, &riid, sizeof(GUID)) == 0) {
            if (InterlockedCompareExchange(&e.logged, 1, 0) == 0) {
                ProxyLog(1, "Client requested %s via QueryInterface (not wrapped)", e.name);
            }
            return true;
        }
    }
    return false;
}

static LONG g_appliedBinaryPatches = 0;
bool g_binaryPatchAActive = false;
void ApplyWotBinaryPatches() {
    if (InterlockedCompareExchange(&g_appliedBinaryPatches, 1, 0) != 0) {
        return;
    }

    const ProxyConfig& cfg = GetProxyConfig();
    if (!cfg.enabled || !IsSupportedWotBuild()) {
        return;
    }

    HMODULE hExe = GetModuleHandleW(nullptr);
    if (!hExe) {
        return;
    }
    uint8_t* base = reinterpret_cast<uint8_t*>(hExe);

    static const uint8_t kPatchedHook[8] = {  // jmp cave
        0xE9, static_cast<uint8_t>(static_cast<uint32_t>(kPatchA2HookRel) >> 0), static_cast<uint8_t>(static_cast<uint32_t>(kPatchA2HookRel) >> 8), static_cast<uint8_t>(static_cast<uint32_t>(kPatchA2HookRel) >> 16), static_cast<uint8_t>(static_cast<uint32_t>(kPatchA2HookRel) >> 24), 0x90, 0x90, 0x90
    };

    if (cfg.binaryPatch) {
    // Patch A Legacy Heal: restore RVA_LEGACY_A2 to stock if previously patched by legacy epilogue hook
    static const uint8_t kStockBiasEpilogue[15] = {
        0x0F, 0x28, 0xC4, 0xC3,
        0xCC, 0xCC, 0xCC, 0xCC, 0xCC, 0xCC, 0xCC, 0xCC, 0xCC, 0xCC, 0xCC
    };
    static const uint8_t kLegacyPatchedEpilogueTail[10] = {
        0x66, 0x0F, 0x6E, 0xC0, 0xF3, 0x0F, 0x58, 0xC4, 0xC3, 0xCC
    };

    uint8_t* epilogueBytes = base + RVA_LEGACY_A2;
    if (epilogueBytes[0] == 0xB8 &&
        memcmp(epilogueBytes + 5, kLegacyPatchedEpilogueTail, sizeof(kLegacyPatchedEpilogueTail)) == 0) {
        DWORD oldProtHeal = 0;
        if (VirtualProtect(epilogueBytes, sizeof(kStockBiasEpilogue), PAGE_EXECUTE_READWRITE, &oldProtHeal)) {
            memcpy(epilogueBytes, kStockBiasEpilogue, sizeof(kStockBiasEpilogue));
            DWORD dummy = 0;
            VirtualProtect(epilogueBytes, sizeof(kStockBiasEpilogue), oldProtHeal, &dummy);
            FlushInstructionCache(GetCurrentProcess(), epilogueBytes, sizeof(kStockBiasEpilogue));
            ProxyLog(1, "Binary patch A legacy heal: restored RVA 0x%x to stock for ASM static shadows", RVA_LEGACY_A2);
        }
    }

    // Patch A1 & A2: DynamicShadows-only CPU Caster Vertex-Shader Bias Cancellation
    // A1: RVA_PATCH_A1 (21 bytes) scales per-cascade bias factors
    // A2: RVA_PATCH_A2_HOOK (8 bytes) -> RVA_PATCH_A2_CAVE (26 bytes) trampoline in .text trailing slack
    static const uint8_t kStockHook[8] = {
        0x48, 0x8B, 0x5D, 0x80, 0xF3, 0x0F, 0x11, 0x03
    };
    static const uint8_t kZeroCave[26] = {};
    static const uint8_t kPatchedCaveTail[21] = {
        0x66, 0x0F, 0x6E, 0xC8, // movd xmm1, eax
        0xF3, 0x0F, 0x58, 0xC1, // addss xmm0, xmm1
        0x48, 0x8B, 0x5D, 0x80, // mov rbx, [rbp-0x80]
        0xF3, 0x0F, 0x11, 0x03, // movss [rbx], xmm0
        0xE9, static_cast<uint8_t>(static_cast<uint32_t>(kPatchA2BackRel) >> 0), static_cast<uint8_t>(static_cast<uint32_t>(kPatchA2BackRel) >> 8), static_cast<uint8_t>(static_cast<uint32_t>(kPatchA2BackRel) >> 16), static_cast<uint8_t>(static_cast<uint32_t>(kPatchA2BackRel) >> 24) // jmp hook + 8
    };

    const uint8_t* callerBytes = base + RVA_PATCH_A1;
    const bool callerMatches =
        callerBytes[0] == 0xC7 && callerBytes[1] == 0x45 && callerBytes[2] == 0x20 &&
        callerBytes[7] == 0xC7 && callerBytes[8] == 0x45 && callerBytes[9] == 0x24 &&
        callerBytes[14] == 0xC7 && callerBytes[15] == 0x45 && callerBytes[16] == 0x28;

    uint8_t* hookBytes = base + RVA_PATCH_A2_HOOK;
    const bool hookMatches =
        (memcmp(hookBytes, kStockHook, sizeof(kStockHook)) == 0) ||
        (memcmp(hookBytes, kPatchedHook, sizeof(kPatchedHook)) == 0);

    uint8_t* caveBytes = base + RVA_PATCH_A2_CAVE;
    const bool caveMatches =
        (memcmp(caveBytes, kZeroCave, sizeof(kZeroCave)) == 0) ||
        (caveBytes[0] == 0xB8 &&
         memcmp(caveBytes + 5, kPatchedCaveTail, sizeof(kPatchedCaveTail)) == 0);

    if (callerMatches && hookMatches && caveMatches) {
        // Make every region writable first; write only if all succeeded so Patch A
        // can never end up half-applied.
        uint8_t* callerRw = base + RVA_PATCH_A1;
        struct Region { uint8_t* p; SIZE_T n; DWORD old; bool ok; };
        Region regions[3] = {
            { callerRw, 21, 0, false },
            { caveBytes, sizeof(kZeroCave), 0, false },
            { hookBytes, sizeof(kPatchedHook), 0, false },
        };
        bool allWritable = true;
        for (Region& r : regions) {
            r.ok = VirtualProtect(r.p, r.n, PAGE_EXECUTE_READWRITE, &r.old) != 0;
            allWritable = allWritable && r.ok;
        }
        if (allWritable) {
            float scaled15 = 1.5f * cfg.casterBiasScale;
            float scaled10 = 1.0f * cfg.casterBiasScale;
            memcpy(callerRw + 3, &scaled15, sizeof(float));
            memcpy(callerRw + 10, &scaled15, sizeof(float));
            memcpy(callerRw + 17, &scaled10, sizeof(float));

            float negCancel = -cfg.casterFixedBiasCancel;
            uint8_t cave[26] = {};
            cave[0] = 0xB8;
            memcpy(cave + 1, &negCancel, sizeof(float));
            memcpy(cave + 5, kPatchedCaveTail, sizeof(kPatchedCaveTail));
            memcpy(caveBytes, cave, sizeof(cave));

            memcpy(hookBytes, kPatchedHook, sizeof(kPatchedHook));
            g_binaryPatchAActive = true;
        }
        for (Region& r : regions) {
            if (r.ok) {
                DWORD dummy = 0;
                VirtualProtect(r.p, r.n, r.old, &dummy);
                if (allWritable) {
                    FlushInstructionCache(GetCurrentProcess(), r.p, r.n);
                }
            }
        }
        if (allWritable) {
            ProxyLog(1, "Binary patch A applied: DynamicShadows-only trampoline 0x%x->0x%x (scale=%.2f, offset=-%.6f, ASM epilogue kept stock)",
                     RVA_PATCH_A2_HOOK, RVA_PATCH_A2_CAVE,
                     static_cast<double>(cfg.casterBiasScale),
                     static_cast<double>(cfg.casterFixedBiasCancel));
        } else {
            ProxyLog(1, "Binary patch A skipped: VirtualProtect failed (error=%lu)", GetLastError());
        }
    } else {
        ProxyLog(1, "Binary patch A skipped: stock/patched byte signature mismatch");
    }

    // Patch B: Remove 100m environment.xml Dynamic Shadow Cap (RVA_PATCH_B)
    static const uint8_t kStockCmovb[4] = { 0x48, 0x0F, 0x42, 0xC8 };
    static const uint8_t kNop4[4] = { 0x0F, 0x1F, 0x40, 0x00 };

    bool allCapsValid = true;
    for (int i = 0; i < 3; ++i) {
        const uint8_t* p = base + RVA_PATCH_B[i];
        if (memcmp(p, kStockCmovb, sizeof(kStockCmovb)) != 0 &&
            memcmp(p, kNop4, sizeof(kNop4)) != 0) {
            allCapsValid = false;
            break;
        }
    }
    if (allCapsValid) {
        bool allPatched = true;
        for (int i = 0; i < 3; ++i) {
            DWORD oldProt = 0;
            if (VirtualProtect(base + RVA_PATCH_B[i], sizeof(kNop4), PAGE_EXECUTE_READWRITE, &oldProt)) {
                memcpy(base + RVA_PATCH_B[i], kNop4, sizeof(kNop4));
                DWORD dummy = 0;
                VirtualProtect(base + RVA_PATCH_B[i], sizeof(kNop4), oldProt, &dummy);
                FlushInstructionCache(GetCurrentProcess(), base + RVA_PATCH_B[i], sizeof(kNop4));
            } else {
                allPatched = false;
            }
        }
        if (allPatched) {
            ProxyLog(1, "Binary patch B applied: Bypassed 100m environment.xml dynamic shadow cap at RVAs 0x%x, 0x%x, 0x%x",
                     RVA_PATCH_B[0], RVA_PATCH_B[1], RVA_PATCH_B[2]);
        }
    } else {
        ProxyLog(1, "Binary patch B skipped: stock/patched byte signature mismatch");
    }

    // Patch C: Upgrade DynamicShadows Preset Table (RVA_PATCH_C, stride 0x38, presets 0..2)
    bool allPresetsValid = true;
    for (uint32_t p = 0; p < 3; ++p) {
        uint8_t* entry = base + RVA_PATCH_C[p];
        uint32_t enabledFlag = 0;
        float maxDist = 0.0f;
        memcpy(&enabledFlag, entry, sizeof(uint32_t));
        memcpy(&maxDist, entry + 0x0cu, sizeof(float));
        if (enabledFlag != 1u || !isfinite(maxDist) || maxDist < 70.0f || maxDist > 600.0f) {
            allPresetsValid = false;
            break;
        }
    }
    if (allPresetsValid) {
        bool patchedAny = true;
        // Re-solve the 240 m-tuned split lambdas so the first cascade keeps its distance
        // (matches split_lambdas() in shadow_patcher_gui.py).
        auto solveLambda = [](float lam, float farDist) {
            const auto logS = [](float f) { return 0.5f * powf(f / 0.5f, 0.25f); };
            const auto linS = [](float f) { return 0.5f + (f - 0.5f) * 0.25f; };
            const float target = lam * logS(240.0f) + (1.0f - lam) * linS(240.0f);
            const float denom = logS(farDist) - linS(farDist);
            const float v = fabsf(denom) > 1e-6f ? (target - linS(farDist)) / denom : lam;
            return v < 0.0f ? 0.0f : (v > 0.99f ? 0.99f : v);
        };
        const float lambda0 = solveLambda(0.782f, cfg.dynamicShadowDistance);
        const float lambda1 = solveLambda(0.68f, cfg.dynamicShadowDistance);
        for (uint32_t p = 0; p < 3; ++p) {
            uint8_t* entry = base + RVA_PATCH_C[p];
            DWORD oldProt = 0;
            if (VirtualProtect(entry, 0x38u, PAGE_READWRITE, &oldProt)) {
                memcpy(entry + 0x0cu, &cfg.dynamicShadowDistance, sizeof(float));
                float curTreeDist = 0.0f;
                memcpy(&curTreeDist, entry + 0x10u, sizeof(float));
                if (curTreeDist >= 12.0f) {
                    memcpy(entry + 0x10u, &cfg.treeShadowDistance, sizeof(float));
                }
                memcpy(entry + 0x14u, &lambda0, sizeof(float));
                memcpy(entry + 0x18u, &lambda1, sizeof(float));
                // +0x1D: per-cascade stable-fit mask. Stock 0xFE leaves the nearest
                // (own-vehicle) cascade unsnapped and camera-sized, so it crawls.
                if (entry[0x1du] == 0xFEu) {
                    entry[0x1du] = 0xFFu;
                }
                DWORD dummy = 0;
                VirtualProtect(entry, 0x38u, oldProt, &dummy);
            } else {
                patchedAny = false;
            }
        }
        if (patchedAny) {
            ProxyLog(1, "Binary patch C applied: DynamicShadows presets 0..2 maxDist->%.1fm, treeDist->%.1fm, lambda=%.4f/%.4f, stable near cascade at RVA 0x%x",
                     static_cast<double>(cfg.dynamicShadowDistance),
                     static_cast<double>(cfg.treeShadowDistance),
                     static_cast<double>(lambda0), static_cast<double>(lambda1), RVA_PATCH_C[0]);
        }
    } else {
        ProxyLog(1, "Binary patch C skipped: stock/patched preset signature mismatch");
    }
    } else if (memcmp(base + RVA_PATCH_A2_HOOK, kPatchedHook, sizeof(kPatchedHook)) == 0) {
        g_binaryPatchAActive = true;
        ProxyLog(1, "Detected on-disk Patch A trampoline at RVA 0x%x; PerView CB fast-path active", RVA_PATCH_A2_HOOK);
    }  // if (cfg.binaryPatch)

    // Stable fit for the nearest (own-vehicle) cascade, in memory, so it does not depend on the
    // on-disk exe patch: preset byte +0x1D is the per-cascade stable-fit mask (stock 0xFE).
    // The sniper focus hook lives in that fit, so it needs this too.
    if (cfg.binaryPatch || cfg.sniperShadowFocus) {
        uint32_t stabilized = 0;
        for (uint32_t p = 0; p < 3; ++p) {
            uint8_t* mask = base + RVA_PATCH_C[p] + 0x1du;
            DWORD oldProt = 0;
            if ((*mask == 0xFEu || *mask == 0xFFu) && VirtualProtect(mask, 1, PAGE_READWRITE, &oldProt)) {
                *mask = 0xFFu;
                DWORD dummy = 0;
                VirtualProtect(mask, 1, oldProt, &dummy);
                ++stabilized;
            }
        }
        ProxyLog(1, "Stable near shadow cascade: %u/3 presets", stabilized);
    }

    // Not under BinaryPatch: the Universal profile turns that off but keeps this option.
    if (cfg.sceneryDistanceDetail) {
        static const char* const kResult[] = {"stock", "applied", "already applied",
                                              "skipped: stock byte signature mismatch",
                                              "skipped: VirtualProtect failed"};
        const scenery_detail::Result r = scenery_detail::Apply(base);
        ProxyLog(1, "Scenery distance detail (16384x12288 ASM atlas, near 640 m, rings 128/64/16 m, distant 1600/800/400 m): %s",
                 kResult[static_cast<int>(r)]);
    }
    sniper_focus::Install(base);
}


bool GuidEquals(REFGUID a, REFGUID b) {
    return memcmp(&a, &b, sizeof(GUID)) == 0;
}

void WrapD3D11Device(ID3D11Device** ppDevice, ID3D11DeviceContext** ppImmediateContext) {
    if (!ppDevice || !*ppDevice) {
        return;
    }

    ID3D11Device* realDev = *ppDevice;
    ID3D11DeviceContext* realImmCtx = nullptr;
    if (ppImmediateContext && *ppImmediateContext) {
        realImmCtx = *ppImmediateContext;
    } else {
        realDev->GetImmediateContext(&realImmCtx);
    }

    ProxyDevice* proxyDev = new ProxyDevice(realDev, realImmCtx);
    *ppDevice = proxyDev;

    if (ppImmediateContext) {
        ID3D11DeviceContext* proxyImm = proxyDev->GetProxyImmediateContextNoAddRef();
        if (proxyImm) {
            proxyImm->AddRef();
        }
        *ppImmediateContext = proxyImm;
    }
}
