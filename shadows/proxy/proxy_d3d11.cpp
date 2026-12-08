#include "proxy_d3d11.h"
#include "config.h"
#include "trace.h"

#include <math.h>
#include <string.h>
#include <wchar.h>

namespace {

// Local GUID definitions so we never need -luuid or -ld3d11.
static const GUID kIID_IUnknown = {
    0x00000000, 0x0000, 0x0000, {0xC0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x46}
};
static const GUID kIID_ID3D11Device = {
    0xdb6f6ddb, 0xac77, 0x4e88, {0x82, 0x53, 0x81, 0x9d, 0xf9, 0xbb, 0xf1, 0x40}
};
static const GUID kIID_ID3D11DeviceContext = {
    0xc0bfa96c, 0xe089, 0x44fb, {0x8e, 0xaf, 0x26, 0xf8, 0x79, 0x61, 0x90, 0xda}
};
static const GUID kIID_IDXGIDevice = {
    0x54ec77fa, 0x1377, 0x44e6, {0x8c, 0x32, 0x88, 0xfd, 0x5f, 0x44, 0xc8, 0x4c}
};
static const GUID kIID_IDXGIDevice1 = {
    0x77db970f, 0x6276, 0x48ba, {0xba, 0x28, 0x07, 0x01, 0x43, 0xb4, 0x39, 0x2c}
};
struct ExtIfaceIid {
    GUID iid;
    const char* name;
    volatile LONG logged;
};
// Real extended interfaces are forwarded unwrapped; log the first request of each so
// in-game logs show whether the client uses them.
static ExtIfaceIid g_extIfaces[] = {
    {{0xa04bfb29, 0x08ef, 0x43d6, {0xa4, 0x9c, 0xa9, 0xbd, 0xbd, 0xcb, 0xe6, 0x86}}, "ID3D11Device1", 0},
    {{0x9d06dffa, 0xd1e5, 0x4d07, {0x83, 0xa8, 0x1b, 0xb1, 0x23, 0xf2, 0xf8, 0x41}}, "ID3D11Device2", 0},
    {{0xa05c8c37, 0xd2c6, 0x4732, {0xb3, 0xa0, 0x9c, 0xe0, 0xb0, 0xdc, 0x9a, 0xe6}}, "ID3D11Device3", 0},
    {{0x8992ab71, 0x02e6, 0x4b8d, {0xba, 0x48, 0xb0, 0x56, 0xdc, 0xda, 0x42, 0xc4}}, "ID3D11Device4", 0},
    {{0xbb2c6faa, 0xb5fb, 0x4082, {0x8e, 0x6b, 0x38, 0x8b, 0x8c, 0xfa, 0x90, 0xe1}}, "ID3D11DeviceContext1", 0},
    {{0x420d5b32, 0xb90c, 0x4da4, {0xbe, 0xf0, 0x35, 0x9f, 0x6a, 0x24, 0xa8, 0x3a}}, "ID3D11DeviceContext2", 0},
    {{0xb4e3c01d, 0xe79e, 0x4637, {0x91, 0xb2, 0x51, 0x0e, 0x9f, 0x4c, 0x9b, 0x8f}}, "ID3D11DeviceContext3", 0},
    {{0x917600da, 0xf58c, 0x4c33, {0x98, 0xd8, 0x3e, 0x15, 0xb3, 0x90, 0xfa, 0x24}}, "ID3D11DeviceContext4", 0},
};

static const GUID GUID_EU_SHADOW_ATLAS = {
    0x7a4e8c12, 0x3b5d, 0x4f91, {0xa2, 0x6e, 0x91, 0x4c, 0x80, 0x5f, 0xd3, 0x2b}
};
static const GUID GUID_EU_PERVIEW_CB = {
    0x9c3f1a47, 0x6e82, 0x4b15, {0x8d, 0x24, 0x51, 0x7a, 0x0e, 0x9b, 0xc6, 0x3f}
};

static constexpr uint32_t kPerViewCbSize = 1184u;
static constexpr uint32_t kPerViewShadowAlgoOffset = 1136u;

static bool GuidEquals(REFGUID a, REFGUID b) {
    return memcmp(&a, &b, sizeof(GUID)) == 0;
}

static bool IsShadowDepthFormat(DXGI_FORMAT fmt) {
    switch (fmt) {
        case DXGI_FORMAT_R16_TYPELESS:
        case DXGI_FORMAT_D16_UNORM:
        case DXGI_FORMAT_R24G8_TYPELESS:
        case DXGI_FORMAT_D24_UNORM_S8_UINT:
        case DXGI_FORMAT_R32_TYPELESS:
        case DXGI_FORMAT_D32_FLOAT:
        case DXGI_FORMAT_R32G8X24_TYPELESS:
        case DXGI_FORMAT_D32_FLOAT_S8X24_UINT:
            return true;
        default:
            return false;
    }
}

static bool QueryShadowTag(ID3D11DepthStencilView* pDSV, ShadowAtlasTag* outTag) {
    if (!pDSV || !outTag) {
        return false;
    }
    ShadowAtlasTag tag = {};
    UINT sz = sizeof(tag);
    if (SUCCEEDED(pDSV->GetPrivateData(GUID_EU_SHADOW_ATLAS, &sz, &tag)) &&
        sz == sizeof(tag) &&
        tag.scale > 1) {
        *outTag = tag;
        return true;
    }
    return false;
}

static void LogExtendedIfaceRequest(REFIID riid) {
    for (ExtIfaceIid& e : g_extIfaces) {
        if (memcmp(&e.iid, &riid, sizeof(GUID)) == 0) {
            if (InterlockedCompareExchange(&e.logged, 1, 0) == 0) {
                ProxyLog(1, "Client requested %s via QueryInterface (forwarded to the real object, not wrapped)", e.name);
            }
            return;
        }
    }
}

static bool IsPerViewConstantBuffer(ID3D11Resource* res) {
    if (!res) {
        return false;
    }
    PerViewCbTag tag = {};
    UINT sz = sizeof(tag);
    return SUCCEEDED(res->GetPrivateData(GUID_EU_PERVIEW_CB, &sz, &tag)) &&
           sz == sizeof(tag) &&
           tag.byteWidth == kPerViewCbSize;
}

static LONG g_appliedBinaryPatches = 0;
static bool g_binaryPatchAActive = false;

static void PatchPerViewShadowBias(void* data, uint32_t scale, uint32_t* loggedCount) {
    if (!data || g_binaryPatchAActive) {
        return;
    }
    float* algo = reinterpret_cast<float*>(static_cast<uint8_t*>(data) + kPerViewShadowAlgoOffset);
    float origBias = algo[0];
    if (!isfinite(origBias) || origBias < 0.0f || origBias > 0.05f) {
        return;
    }
    const ProxyConfig& cfg = GetProxyConfig();
    float patchedBias = (origBias * cfg.casterBiasScale) - cfg.casterFixedBiasCancel;
    algo[0] = patchedBias;
    if (loggedCount && *loggedCount < 6) {
        ProxyLog(1, "PerView VS bias [%u]: orig=%.6f -> patched=%.6f (eff_vs_bias=%.6f, scale=%u)",
                 *loggedCount,
                 static_cast<double>(origBias),
                 static_cast<double>(patchedBias),
                 static_cast<double>(patchedBias + 0.0001f),
                 scale);
        ++(*loggedCount);
    }
}

static void ApplyWotBinaryPatches() {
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

    static const uint8_t kPatchedHook[8] = {
        0xE9, 0x53, 0x03, 0xD7, 0x00, 0x90, 0x90, 0x90
    };

    if (cfg.binaryPatch) {
    // Patch A Legacy Heal: restore RVA 0x2abf6d1 to stock if previously patched by legacy epilogue hook
    static const uint8_t kStockBiasEpilogue[15] = {
        0x0F, 0x28, 0xC4, 0xC3,
        0xCC, 0xCC, 0xCC, 0xCC, 0xCC, 0xCC, 0xCC, 0xCC, 0xCC, 0xCC, 0xCC
    };
    static const uint8_t kLegacyPatchedEpilogueTail[10] = {
        0x66, 0x0F, 0x6E, 0xC0, 0xF3, 0x0F, 0x58, 0xC4, 0xC3, 0xCC
    };

    uint8_t* epilogueBytes = base + 0x2abf6d1;
    if (epilogueBytes[0] == 0xB8 &&
        memcmp(epilogueBytes + 5, kLegacyPatchedEpilogueTail, sizeof(kLegacyPatchedEpilogueTail)) == 0) {
        DWORD oldProtHeal = 0;
        if (VirtualProtect(epilogueBytes, sizeof(kStockBiasEpilogue), PAGE_EXECUTE_READWRITE, &oldProtHeal)) {
            memcpy(epilogueBytes, kStockBiasEpilogue, sizeof(kStockBiasEpilogue));
            DWORD dummy = 0;
            VirtualProtect(epilogueBytes, sizeof(kStockBiasEpilogue), oldProtHeal, &dummy);
            FlushInstructionCache(GetCurrentProcess(), epilogueBytes, sizeof(kStockBiasEpilogue));
            ProxyLog(1, "Binary patch A legacy heal: restored RVA 0x2abf6d1 to stock for ASM static shadows");
        }
    }

    // Patch A1 & A2: DynamicShadows-only CPU Caster Vertex-Shader Bias Cancellation
    // A1: RVA 0x2ac9248 (21 bytes) scales per-cascade bias factors
    // A2: RVA 0x2ac9278 (8 bytes) -> RVA 0x38395d0 (26 bytes) trampoline in .text trailing slack
    static const uint8_t kStockHook[8] = {
        0x48, 0x8B, 0x5D, 0x80, 0xF3, 0x0F, 0x11, 0x03
    };
    static const uint8_t kZeroCave[26] = {};
    static const uint8_t kPatchedCaveTail[21] = {
        0x66, 0x0F, 0x6E, 0xC8, // movd xmm1, eax
        0xF3, 0x0F, 0x58, 0xC1, // addss xmm0, xmm1
        0x48, 0x8B, 0x5D, 0x80, // mov rbx, [rbp-0x80]
        0xF3, 0x0F, 0x11, 0x03, // movss [rbx], xmm0
        0xE9, 0x96, 0xFC, 0x28, 0xFF // jmp 0x2ac9280
    };

    const uint8_t* callerBytes = base + 0x2ac9248;
    const bool callerMatches =
        callerBytes[0] == 0xC7 && callerBytes[1] == 0x45 && callerBytes[2] == 0x20 &&
        callerBytes[7] == 0xC7 && callerBytes[8] == 0x45 && callerBytes[9] == 0x24 &&
        callerBytes[14] == 0xC7 && callerBytes[15] == 0x45 && callerBytes[16] == 0x28;

    uint8_t* hookBytes = base + 0x2ac9278;
    const bool hookMatches =
        (memcmp(hookBytes, kStockHook, sizeof(kStockHook)) == 0) ||
        (memcmp(hookBytes, kPatchedHook, sizeof(kPatchedHook)) == 0);

    uint8_t* caveBytes = base + 0x38395d0;
    const bool caveMatches =
        (memcmp(caveBytes, kZeroCave, sizeof(kZeroCave)) == 0) ||
        (caveBytes[0] == 0xB8 &&
         memcmp(caveBytes + 5, kPatchedCaveTail, sizeof(kPatchedCaveTail)) == 0);

    if (callerMatches && hookMatches && caveMatches) {
        // Make every region writable first; write only if all succeeded so Patch A
        // can never end up half-applied.
        uint8_t* callerRw = base + 0x2ac9248;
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
            ProxyLog(1, "Binary patch A applied: DynamicShadows-only trampoline 0x2ac9278->0x38395d0 (scale=%.2f, offset=-%.6f, ASM 0x2abf6c0 kept stock)",
                     static_cast<double>(cfg.casterBiasScale),
                     static_cast<double>(cfg.casterFixedBiasCancel));
        } else {
            ProxyLog(1, "Binary patch A skipped: VirtualProtect failed (error=%lu)", GetLastError());
        }
    } else {
        ProxyLog(1, "Binary patch A skipped: stock/patched byte signature mismatch");
    }

    // Patch B: Remove 100m environment.xml Dynamic Shadow Cap (RVA 0x2ac6a09, 0x2ac6a59, 0x2ac9090)
    static const uint8_t kStockCmovb[4] = { 0x48, 0x0F, 0x42, 0xC8 };
    static const uint8_t kNop4[4] = { 0x0F, 0x1F, 0x40, 0x00 };
    static const uint32_t kCapRvas[3] = { 0x2ac6a09u, 0x2ac6a59u, 0x2ac9090u };

    bool allCapsValid = true;
    for (int i = 0; i < 3; ++i) {
        const uint8_t* p = base + kCapRvas[i];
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
            if (VirtualProtect(base + kCapRvas[i], sizeof(kNop4), PAGE_EXECUTE_READWRITE, &oldProt)) {
                memcpy(base + kCapRvas[i], kNop4, sizeof(kNop4));
                DWORD dummy = 0;
                VirtualProtect(base + kCapRvas[i], sizeof(kNop4), oldProt, &dummy);
                FlushInstructionCache(GetCurrentProcess(), base + kCapRvas[i], sizeof(kNop4));
            } else {
                allPatched = false;
            }
        }
        if (allPatched) {
            ProxyLog(1, "Binary patch B applied: Bypassed 100m environment.xml dynamic shadow cap at RVAs 0x2ac6a09, 0x2ac6a59, 0x2ac9090");
        }
    } else {
        ProxyLog(1, "Binary patch B skipped: stock/patched byte signature mismatch");
    }

    // Patch C: Upgrade DynamicShadows Preset Table (RVA 0x3b9a910, stride 0x38, presets 0..2)
    bool allPresetsValid = true;
    for (uint32_t p = 0; p < 3; ++p) {
        uint8_t* entry = base + 0x3b9a910u + (p * 0x38u);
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
        const float lambda0 = solveLambda(0.82f, cfg.dynamicShadowDistance);
        const float lambda1 = solveLambda(0.68f, cfg.dynamicShadowDistance);
        for (uint32_t p = 0; p < 3; ++p) {
            uint8_t* entry = base + 0x3b9a910u + (p * 0x38u);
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
                DWORD dummy = 0;
                VirtualProtect(entry, 0x38u, oldProt, &dummy);
            } else {
                patchedAny = false;
            }
        }
        if (patchedAny) {
            ProxyLog(1, "Binary patch C applied: DynamicShadows presets 0..2 maxDist->%.1fm, treeDist->%.1fm, lambda=%.4f/%.4f at RVA 0x3b9a910",
                     static_cast<double>(cfg.dynamicShadowDistance),
                     static_cast<double>(cfg.treeShadowDistance),
                     static_cast<double>(lambda0), static_cast<double>(lambda1));
        }
    } else {
        ProxyLog(1, "Binary patch C skipped: stock/patched preset signature mismatch");
    }
    } else if (memcmp(base + 0x2ac9278, kPatchedHook, sizeof(kPatchedHook)) == 0) {
        g_binaryPatchAActive = true;
        ProxyLog(1, "Detected on-disk Patch A trampoline at RVA 0x2ac9278; PerView CB fast-path active");
    }  // if (cfg.binaryPatch)

    // Patch D: Volumetric Godrays Expansion (main table RVA 0x3b9aa28, step table RVA 0x3b9aa68)
    if (cfg.volumetricGodrays) {
        static const uint32_t kStockGodraysMain[6] = { 1u, 256u, 0x42c80000u, 0u, 0u, 0u };
        static const uint32_t kPatchedGodraysMain[6] = { 1u, 256u, 0x43160000u, 1u, 256u, 0x42c80000u };
        static const uint32_t kStockGodraysStep[5] = { 0u, 1u, 1u, 3u, 3u };
        static const uint32_t kPatchedGodraysStep[5] = { 0u, 0u, 1u, 3u, 3u };

        uint8_t* grMain = base + 0x3b9aa28u;
        uint8_t* grStep = base + 0x3b9aa68u;
        const bool mainValid =
            (memcmp(grMain, kStockGodraysMain, sizeof(kStockGodraysMain)) == 0) ||
            (memcmp(grMain, kPatchedGodraysMain, sizeof(kPatchedGodraysMain)) == 0);
        const bool stepValid =
            (memcmp(grStep, kStockGodraysStep, sizeof(kStockGodraysStep)) == 0) ||
            (memcmp(grStep, kPatchedGodraysStep, sizeof(kPatchedGodraysStep)) == 0);

        if (mainValid && stepValid) {
            DWORD oldProtM = 0;
            DWORD oldProtS = 0;
            DWORD dummy = 0;
            if (VirtualProtect(grMain, sizeof(kPatchedGodraysMain), PAGE_READWRITE, &oldProtM)) {
                memcpy(grMain, kPatchedGodraysMain, sizeof(kPatchedGodraysMain));
                VirtualProtect(grMain, sizeof(kPatchedGodraysMain), oldProtM, &dummy);
                if (VirtualProtect(grStep, sizeof(kPatchedGodraysStep), PAGE_READWRITE, &oldProtS)) {
                    memcpy(grStep, kPatchedGodraysStep, sizeof(kPatchedGodraysStep));
                    VirtualProtect(grStep, sizeof(kPatchedGodraysStep), oldProtS, &dummy);
                    ProxyLog(1, "Binary patch D applied: Volumetric Godrays Ultra=150m, High/Max=100m step=0 (RVA 0x3b9aa28)");
                }
            }
        } else {
            ProxyLog(1, "Binary patch D skipped: stock/patched Godrays signature mismatch");
        }
    }

    // Patch E: ASM Static Shadows Upgrade (RVA 0x463b750, presets 0..2, 108 bytes)
    if (cfg.asmStaticShadows) {
        static const uint32_t kStockAsm[27] = {
            20u, 70u, 8u, 767u, 400u, 1600u, 9u, 65282u, 0x01010102u,
            20u, 70u, 8u, 65535u, 400u, 1600u, 9u, 65282u, 0x01000101u,
            20u, 70u, 8u, 65281u, 400u, 1600u, 9u, 65282u, 0x01000101u
        };
        static const uint32_t kPatchedAsm[27] = {
            20u, 70u, 8u, 767u, 400u, 1600u, 9u, 65282u, 0x01010104u,
            20u, 70u, 8u, 767u, 400u, 1600u, 9u, 65282u, 0x01010102u,
            20u, 70u, 8u, 767u, 400u, 1600u, 9u, 65282u, 0x01010102u
        };

        uint8_t* asmTable = base + 0x463b750u;
        const bool asmValid =
            (memcmp(asmTable, kStockAsm, sizeof(kStockAsm)) == 0) ||
            (memcmp(asmTable, kPatchedAsm, sizeof(kPatchedAsm)) == 0);
        if (asmValid) {
            DWORD oldProtAsm = 0;
            DWORD dummy = 0;
            if (VirtualProtect(asmTable, sizeof(kPatchedAsm), PAGE_READWRITE, &oldProtAsm)) {
                memcpy(asmTable, kPatchedAsm, sizeof(kPatchedAsm));
                VirtualProtect(asmTable, sizeof(kPatchedAsm), oldProtAsm, &dummy);
                ProxyLog(1, "Binary patch E applied: ASM static shadows P0=DEM+8192x4096+distantIndex, P1..P2=6144x4096 (RVA 0x463b750)");
            }
        } else {
            ProxyLog(1, "Binary patch E skipped: stock/patched ASM table signature mismatch");
        }
    }
}

} // namespace

// ============================================================================
// ProxyDXGIDevice
// ============================================================================

ProxyDXGIDevice::ProxyDXGIDevice(ProxyDevice* device, IDXGIDevice* realDxgi, IDXGIDevice1* realDxgi1)
    : m_device(device),
      m_realDxgi(realDxgi),
      m_realDxgi1(realDxgi1) {
}

ProxyDXGIDevice::~ProxyDXGIDevice() {
    // m_realDxgi1 (when non-null) aliases the same COM reference as m_realDxgi.
    if (m_realDxgi) {
        m_realDxgi->Release();
        m_realDxgi = nullptr;
        m_realDxgi1 = nullptr;
    }
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::QueryInterface(REFIID riid, void** ppvObject) {
    return m_device->QueryInterface(riid, ppvObject);
}

ULONG STDMETHODCALLTYPE ProxyDXGIDevice::AddRef() {
    return m_device->AddRef();
}

ULONG STDMETHODCALLTYPE ProxyDXGIDevice::Release() {
    return m_device->Release();
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::SetPrivateData(REFGUID guid, UINT data_size, const void* data) {
    return m_realDxgi->SetPrivateData(guid, data_size, data);
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::SetPrivateDataInterface(REFGUID guid, const IUnknown* object) {
    return m_realDxgi->SetPrivateDataInterface(guid, object);
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::GetPrivateData(REFGUID guid, UINT* data_size, void* data) {
    return m_realDxgi->GetPrivateData(guid, data_size, data);
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::GetParent(REFIID riid, void** parent) {
    return m_realDxgi->GetParent(riid, parent);
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::GetAdapter(IDXGIAdapter** adapter) {
    return m_realDxgi->GetAdapter(adapter);
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::CreateSurface(
    const DXGI_SURFACE_DESC* desc,
    UINT surface_count,
    DXGI_USAGE usage,
    const DXGI_SHARED_RESOURCE* shared_resource,
    IDXGISurface** surface) {
    return m_realDxgi->CreateSurface(desc, surface_count, usage, shared_resource, surface);
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::QueryResourceResidency(
    IUnknown* const* resources,
    DXGI_RESIDENCY* residency,
    UINT resource_count) {
    return m_realDxgi->QueryResourceResidency(resources, residency, resource_count);
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::SetGPUThreadPriority(INT priority) {
    return m_realDxgi->SetGPUThreadPriority(priority);
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::GetGPUThreadPriority(INT* priority) {
    return m_realDxgi->GetGPUThreadPriority(priority);
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::SetMaximumFrameLatency(UINT MaxLatency) {
    if (!m_realDxgi1) {
        return E_NOINTERFACE;
    }
    const ProxyConfig& cfg = GetProxyConfig();
    if (cfg.maxFrameLatency > 0) {
        MaxLatency = cfg.maxFrameLatency;
    }
    return m_realDxgi1->SetMaximumFrameLatency(MaxLatency);
}

HRESULT STDMETHODCALLTYPE ProxyDXGIDevice::GetMaximumFrameLatency(UINT* pMaxLatency) {
    if (!m_realDxgi1) {
        return E_NOINTERFACE;
    }
    return m_realDxgi1->GetMaximumFrameLatency(pMaxLatency);
}

// ============================================================================
// ProxyDevice
// ============================================================================

ProxyDevice::ProxyDevice(ID3D11Device* realDevice, ID3D11DeviceContext* realImmediateContext)
    : m_refCount(1),
      m_real(realDevice),
      m_dxgiDev(nullptr),
      m_immCtx(nullptr),
      m_loggedDxgiQI(0),
      m_loggedPerViewCbCount(0),
      m_rsLock(SRWLOCK_INIT),
      m_rsCache(nullptr),
      m_rsCacheCount(0),
      m_rsCacheCap(0),
      m_frontCullLock(SRWLOCK_INIT),
      m_frontCullVsCount(0),
      m_frontCullVs() {
    if (m_real) {
        IDXGIDevice1* realDxgi1 = nullptr;
        IDXGIDevice* realDxgi = nullptr;
        if (SUCCEEDED(m_real->QueryInterface(kIID_IDXGIDevice1, reinterpret_cast<void**>(&realDxgi1))) &&
            realDxgi1) {
            realDxgi = static_cast<IDXGIDevice*>(realDxgi1);
        } else if (SUCCEEDED(m_real->QueryInterface(kIID_IDXGIDevice, reinterpret_cast<void**>(&realDxgi))) &&
                   realDxgi) {
            realDxgi1 = nullptr;
        }
        if (realDxgi) {
            m_dxgiDev = new ProxyDXGIDevice(this, realDxgi, realDxgi1);
        }
        const ProxyConfig& cfg = GetProxyConfig();
        if (realDxgi1 && cfg.maxFrameLatency > 0) {
            HRESULT hrLat = realDxgi1->SetMaximumFrameLatency(cfg.maxFrameLatency);
            ProxyLog(1, "DXGI SetMaximumFrameLatency(%u) -> 0x%08lX",
                     cfg.maxFrameLatency, static_cast<unsigned long>(hrLat));
        }
    }
    m_immCtx = new ProxyContext(this, realImmediateContext, true);
    if (GetProxyConfig().enabled) {
        ApplyWotBinaryPatches();
    }
}

ProxyDevice::~ProxyDevice() {
    for (LONG i = 0; i < m_frontCullVsCount; ++i) {
        m_frontCullVs[i]->Release();
    }
    m_frontCullVsCount = 0;

    if (m_rsCache) {
        for (size_t i = 0; i < m_rsCacheCount; ++i) {
            if (m_rsCache[i].state) {
                m_rsCache[i].state->Release();
            }
        }
        HeapFree(GetProcessHeap(), 0, m_rsCache);
        m_rsCache = nullptr;
        m_rsCacheCount = 0;
        m_rsCacheCap = 0;
    }

    if (m_dxgiDev) {
        delete m_dxgiDev;
        m_dxgiDev = nullptr;
    }

    if (m_immCtx) {
        delete m_immCtx;
        m_immCtx = nullptr;
    }

    if (m_real) {
        m_real->Release();
        m_real = nullptr;
    }
}

ID3D11DeviceContext* ProxyDevice::GetProxyImmediateContextNoAddRef() const {
    return m_immCtx;
}

ID3D11RasterizerState* ProxyDevice::GetBiasAdjustedRS(
    ID3D11RasterizerState* stockRS, uint32_t scale, bool upgraded32, bool frontCull) {
    if (!stockRS || (scale <= 1 && !frontCull)) {
        return stockRS;
    }

    D3D11_RASTERIZER_DESC desc = {};
    stockRS->GetDesc(&desc);
    const D3D11_CULL_MODE origCull = desc.CullMode;
    const INT origDepthBias = desc.DepthBias;
    const FLOAT origSlopeBias = desc.SlopeScaledDepthBias;

    if (scale > 1 && (origDepthBias != 0 || origSlopeBias != 0.0f)) {
        const ProxyConfig& cfg = GetProxyConfig();
        const float invScale = 1.0f / static_cast<float>(scale);
        const float autoSlopeMul = upgraded32 ? (0.5f * invScale) : invScale;
        const float dbMul = (cfg.depthBiasScale >= 0.0f) ? cfg.depthBiasScale : invScale;
        const float sbMul = (cfg.slopeBiasScale >= 0.0f) ? cfg.slopeBiasScale : autoSlopeMul;
        desc.DepthBias = static_cast<INT>(lroundf(static_cast<float>(origDepthBias) * dbMul));
        desc.SlopeScaledDepthBias = origSlopeBias * sbMul;
    }
    if (frontCull) {
        desc.CullMode = D3D11_CULL_FRONT;  // back faces cast: lit faces cannot self-shadow
    }

    if (desc.DepthBias == origDepthBias && desc.SlopeScaledDepthBias == origSlopeBias &&
        desc.CullMode == origCull) {
        return stockRS;
    }

    AcquireSRWLockShared(&m_rsLock);
    for (size_t i = 0; i < m_rsCacheCount; ++i) {
        if (memcmp(&m_rsCache[i].key, &desc, sizeof(desc)) == 0) {
            ID3D11RasterizerState* found = m_rsCache[i].state;
            ReleaseSRWLockShared(&m_rsLock);
            return found;
        }
    }
    ReleaseSRWLockShared(&m_rsLock);

    ID3D11RasterizerState* created = nullptr;
    HRESULT hr = m_real->CreateRasterizerState(&desc, &created);
    if (FAILED(hr) || !created) {
        return stockRS;
    }

    AcquireSRWLockExclusive(&m_rsLock);
    for (size_t i = 0; i < m_rsCacheCount; ++i) {
        if (memcmp(&m_rsCache[i].key, &desc, sizeof(desc)) == 0) {
            ID3D11RasterizerState* existing = m_rsCache[i].state;
            ReleaseSRWLockExclusive(&m_rsLock);
            created->Release();
            return existing;
        }
    }

    if (m_rsCacheCount == m_rsCacheCap) {
        size_t newCap = (m_rsCacheCap == 0) ? 16 : (m_rsCacheCap * 2);
        CachedRS* newArr = nullptr;
        if (m_rsCache) {
            newArr = static_cast<CachedRS*>(
                HeapReAlloc(GetProcessHeap(), 0, m_rsCache, newCap * sizeof(CachedRS)));
        } else {
            newArr = static_cast<CachedRS*>(
                HeapAlloc(GetProcessHeap(), 0, newCap * sizeof(CachedRS)));
        }
        if (!newArr) {
            ReleaseSRWLockExclusive(&m_rsLock);
            created->Release();
            return stockRS;
        }
        m_rsCache = newArr;
        m_rsCacheCap = newCap;
    }

    m_rsCache[m_rsCacheCount].key = desc;
    m_rsCache[m_rsCacheCount].state = created;
    ++m_rsCacheCount;
    ReleaseSRWLockExclusive(&m_rsLock);

    ProxyLog(1, "Cached bias-adjusted RS (scale=%u, d32=%u, Cull=%u->%u, FrontCCW=%u, DepthBias=%d->%d, SlopeBias=%.4f->%.4f, Clamp=%.4f)",
             scale, upgraded32 ? 1u : 0u,
             static_cast<unsigned>(origCull), static_cast<unsigned>(desc.CullMode),
             static_cast<unsigned>(desc.FrontCounterClockwise),
             static_cast<int>(origDepthBias), static_cast<int>(desc.DepthBias),
             static_cast<double>(origSlopeBias), static_cast<double>(desc.SlopeScaledDepthBias),
             static_cast<double>(desc.DepthBiasClamp));
    return created;
}

HRESULT STDMETHODCALLTYPE ProxyDevice::QueryInterface(REFIID riid, void** ppvObject) {
    if (!ppvObject) {
        return E_POINTER;
    }
    if (GuidEquals(riid, kIID_IUnknown) || GuidEquals(riid, kIID_ID3D11Device)) {
        AddRef();
        *ppvObject = static_cast<ID3D11Device*>(this);
        return S_OK;
    }
    if (m_dxgiDev && GuidEquals(riid, kIID_IDXGIDevice)) {
        if (InterlockedCompareExchange(&m_loggedDxgiQI, 1, 0) == 0) {
            ProxyLog(1, "Returned ProxyDXGIDevice for IDXGIDevice QI (preserving ProxyDevice symmetry)");
        }
        AddRef();
        *ppvObject = static_cast<IDXGIDevice*>(m_dxgiDev);
        return S_OK;
    }
    if (m_dxgiDev && m_dxgiDev->HasDxgi1() && GuidEquals(riid, kIID_IDXGIDevice1)) {
        if (InterlockedCompareExchange(&m_loggedDxgiQI, 1, 0) == 0) {
            ProxyLog(1, "Returned ProxyDXGIDevice for IDXGIDevice QI (preserving ProxyDevice symmetry)");
        }
        AddRef();
        *ppvObject = static_cast<IDXGIDevice1*>(m_dxgiDev);
        return S_OK;
    }
    LogExtendedIfaceRequest(riid);
    return m_real->QueryInterface(riid, ppvObject);
}

ULONG STDMETHODCALLTYPE ProxyDevice::AddRef() {
    return static_cast<ULONG>(InterlockedIncrement(&m_refCount));
}

ULONG STDMETHODCALLTYPE ProxyDevice::Release() {
    LONG refs = InterlockedDecrement(&m_refCount);
    if (refs == 0) {
        delete this;
    }
    return static_cast<ULONG>(refs);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateBuffer(
    const D3D11_BUFFER_DESC* pDesc,
    const D3D11_SUBRESOURCE_DATA* pInitialData,
    ID3D11Buffer** ppBuffer) {
    HRESULT hr = m_real->CreateBuffer(pDesc, pInitialData, ppBuffer);
    if (!g_binaryPatchAActive && SUCCEEDED(hr) && pDesc &&
        (pDesc->BindFlags & D3D11_BIND_CONSTANT_BUFFER) &&
        pDesc->ByteWidth == kPerViewCbSize &&
        ppBuffer && *ppBuffer) {
        PerViewCbTag tag = {
            pDesc->ByteWidth,
            static_cast<uint32_t>(pDesc->Usage)
        };
        (*ppBuffer)->SetPrivateData(GUID_EU_PERVIEW_CB, sizeof(tag), &tag);
        LONG idx = InterlockedIncrement(&m_loggedPerViewCbCount) - 1;
        if (idx < 4) {
            ProxyLog(1, "Tagged PerView CB [%ld]: ByteWidth=%u, Usage=%u, CPUAccess=0x%x",
                     idx, pDesc->ByteWidth, static_cast<unsigned>(pDesc->Usage),
                     static_cast<unsigned>(pDesc->CPUAccessFlags));
        }
    }
    return hr;
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateTexture1D(
    const D3D11_TEXTURE1D_DESC* pDesc,
    const D3D11_SUBRESOURCE_DATA* pInitialData,
    ID3D11Texture1D** ppTexture1D) {
    return m_real->CreateTexture1D(pDesc, pInitialData, ppTexture1D);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateTexture2D(
    const D3D11_TEXTURE2D_DESC* pDesc,
    const D3D11_SUBRESOURCE_DATA* pInitialData,
    ID3D11Texture2D** ppTexture2D) {
    if (pDesc &&
        !pInitialData &&
        pDesc->MipLevels == 1 &&
        pDesc->ArraySize == 1 &&
        pDesc->SampleDesc.Count == 1 &&
        pDesc->Usage == D3D11_USAGE_DEFAULT &&
        (pDesc->BindFlags & (D3D11_BIND_DEPTH_STENCIL | D3D11_BIND_SHADER_RESOURCE)) ==
            (D3D11_BIND_DEPTH_STENCIL | D3D11_BIND_SHADER_RESOURCE) &&
        !(pDesc->BindFlags & D3D11_BIND_RENDER_TARGET) &&
        IsShadowDepthFormat(pDesc->Format)) {

        const ProxyConfig& cfg = GetProxyConfig();
        uint32_t scale = 1;
        uint32_t kind = 0;

        if (pDesc->Width == 2048 && pDesc->Height == 3072) {
            scale = cfg.atlasScale;
            kind = 1;
        } else if (pDesc->Width == 512 && pDesc->Height == 1024) {
            scale = cfg.treeAtlasScale;
            kind = 2;
        } else if (cfg.upgradeAsmDepth32 && pDesc->Height == 4096 &&
                   (pDesc->Width == 4096 || pDesc->Width == 6144 || pDesc->Width == 8192)) {
            scale = 1;
            kind = 3;
        }

        if (kind != 0) {
            const uint32_t requestedScale = scale;
            const D3D_FEATURE_LEVEL level = m_real->GetFeatureLevel();
            UINT maxDimension = D3D11_REQ_TEXTURE2D_U_OR_V_DIMENSION;
            if (level < D3D_FEATURE_LEVEL_10_0) {
                maxDimension = level >= D3D_FEATURE_LEVEL_9_3
                    ? D3D_FL9_3_REQ_TEXTURE2D_U_OR_V_DIMENSION
                    : D3D_FL9_1_REQ_TEXTURE2D_U_OR_V_DIMENSION;
            } else if (level < D3D_FEATURE_LEVEL_11_0) {
                maxDimension = 8192;  // D3D10_REQ_TEXTURE2D_U_OR_V_DIMENSION
            }
            while (scale > 1 &&
                   (pDesc->Width * scale > maxDimension || pDesc->Height * scale > maxDimension)) {
                --scale;
            }
            if (scale != requestedScale && ppTexture2D) {
                ProxyLog(1, "Shadow atlas kind=%u: scale %u reduced to %u for feature level 0x%x (max %u)",
                         kind, requestedScale, scale, static_cast<unsigned>(level), maxDimension);
            }

            const bool wantUpgrade32 =
                cfg.upgradeDepth32 &&
                (pDesc->Format == DXGI_FORMAT_R16_TYPELESS || pDesc->Format == DXGI_FORMAT_D16_UNORM);

            if (scale > 1 || wantUpgrade32) {
                D3D11_TEXTURE2D_DESC mod = *pDesc;
                mod.Width *= scale;
                mod.Height *= scale;
                if (wantUpgrade32) {
                    mod.Format = (pDesc->Format == DXGI_FORMAT_D16_UNORM)
                        ? DXGI_FORMAT_D32_FLOAT
                        : DXGI_FORMAT_R32_TYPELESS;
                }

                HRESULT hr = m_real->CreateTexture2D(&mod, pInitialData, ppTexture2D);
                if (SUCCEEDED(hr) && ppTexture2D && *ppTexture2D) {
                    ShadowAtlasTag tag = {
                        pDesc->Width,
                        pDesc->Height,
                        scale,
                        kind,
                        wantUpgrade32 ? 1u : 0u
                    };
                    (*ppTexture2D)->SetPrivateData(GUID_EU_SHADOW_ATLAS, sizeof(tag), &tag);
                    ProxyLog(1, "Shadow atlas tex (kind=%u): %ux%u (fmt=%u) -> %ux%u (fmt=%u, scale=%u, d32=%u, bind=0x%x)",
                             kind, pDesc->Width, pDesc->Height, static_cast<unsigned>(pDesc->Format),
                             mod.Width, mod.Height, static_cast<unsigned>(mod.Format),
                             scale, wantUpgrade32 ? 1u : 0u, static_cast<unsigned>(pDesc->BindFlags));
                }
                return hr;
            }
        }
    }

    if (pDesc && (pDesc->BindFlags & D3D11_BIND_DEPTH_STENCIL) && pDesc->Width >= 512) {
        ProxyLog(2, "Depth tex (not upscaled): %ux%u (fmt=%u, bind=0x%x, mips=%u, arr=%u, msaa=%u)",
                 pDesc->Width, pDesc->Height, static_cast<unsigned>(pDesc->Format),
                 static_cast<unsigned>(pDesc->BindFlags), pDesc->MipLevels, pDesc->ArraySize,
                 pDesc->SampleDesc.Count);
    }

    return m_real->CreateTexture2D(pDesc, pInitialData, ppTexture2D);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateTexture3D(
    const D3D11_TEXTURE3D_DESC* pDesc,
    const D3D11_SUBRESOURCE_DATA* pInitialData,
    ID3D11Texture3D** ppTexture3D) {
    return m_real->CreateTexture3D(pDesc, pInitialData, ppTexture3D);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateShaderResourceView(
    ID3D11Resource* pResource,
    const D3D11_SHADER_RESOURCE_VIEW_DESC* pDesc,
    ID3D11ShaderResourceView** ppSRView) {
    ShadowAtlasTag tag = {};
    UINT sz = sizeof(tag);
    bool hasTag = (pResource &&
                   SUCCEEDED(pResource->GetPrivateData(GUID_EU_SHADOW_ATLAS, &sz, &tag)) &&
                   sz == sizeof(tag));

    if (hasTag && tag.upgradedFormat != 0) {
        D3D11_SHADER_RESOURCE_VIEW_DESC modSrv = {};
        if (pDesc) {
            modSrv = *pDesc;
            if (modSrv.Format == DXGI_FORMAT_R16_UNORM ||
                modSrv.Format == DXGI_FORMAT_R16_FLOAT ||
                modSrv.Format == DXGI_FORMAT_UNKNOWN) {
                modSrv.Format = DXGI_FORMAT_R32_FLOAT;
            }
        } else {
            modSrv.Format = DXGI_FORMAT_R32_FLOAT;
            modSrv.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
            modSrv.Texture2D.MipLevels = 1;
        }
        HRESULT hr = m_real->CreateShaderResourceView(pResource, &modSrv, ppSRView);
        if (SUCCEEDED(hr) && ppSRView && *ppSRView) {
            ProxyLog(1, "Upgraded shadow atlas SRV (kind=%u): fmt %u -> R32_FLOAT",
                     tag.kind, pDesc ? static_cast<unsigned>(pDesc->Format) : 0u);
        } else if (FAILED(hr)) {
            ProxyLog(1, "Failed to upgrade shadow atlas SRV (kind=%u, fmt=%u, hr=0x%08x)",
                     tag.kind, pDesc ? static_cast<unsigned>(pDesc->Format) : 0u,
                     static_cast<unsigned>(hr));
        }
        return hr;
    }

    return m_real->CreateShaderResourceView(pResource, pDesc, ppSRView);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateUnorderedAccessView(
    ID3D11Resource* pResource,
    const D3D11_UNORDERED_ACCESS_VIEW_DESC* pDesc,
    ID3D11UnorderedAccessView** ppUAView) {
    return m_real->CreateUnorderedAccessView(pResource, pDesc, ppUAView);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateRenderTargetView(
    ID3D11Resource* pResource,
    const D3D11_RENDER_TARGET_VIEW_DESC* pDesc,
    ID3D11RenderTargetView** ppRTView) {
    return m_real->CreateRenderTargetView(pResource, pDesc, ppRTView);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateDepthStencilView(
    ID3D11Resource* pResource,
    const D3D11_DEPTH_STENCIL_VIEW_DESC* pDesc,
    ID3D11DepthStencilView** ppDepthStencilView) {
    ShadowAtlasTag tag = {};
    UINT sz = sizeof(tag);
    bool hasTag = (pResource &&
                   SUCCEEDED(pResource->GetPrivateData(GUID_EU_SHADOW_ATLAS, &sz, &tag)) &&
                   sz == sizeof(tag));

    HRESULT hr = E_FAIL;
    if (hasTag && tag.upgradedFormat != 0) {
        D3D11_DEPTH_STENCIL_VIEW_DESC modDsv = {};
        if (pDesc) {
            modDsv = *pDesc;
            if (modDsv.Format == DXGI_FORMAT_D16_UNORM ||
                modDsv.Format == DXGI_FORMAT_UNKNOWN) {
                modDsv.Format = DXGI_FORMAT_D32_FLOAT;
            }
        } else {
            modDsv.Format = DXGI_FORMAT_D32_FLOAT;
            modDsv.ViewDimension = D3D11_DSV_DIMENSION_TEXTURE2D;
        }
        hr = m_real->CreateDepthStencilView(pResource, &modDsv, ppDepthStencilView);
        if (SUCCEEDED(hr) && ppDepthStencilView && *ppDepthStencilView) {
            ProxyLog(1, "Upgraded shadow atlas DSV (kind=%u): fmt %u -> D32_FLOAT",
                     tag.kind, pDesc ? static_cast<unsigned>(pDesc->Format) : 0u);
        } else if (FAILED(hr)) {
            ProxyLog(1, "Failed to upgrade shadow atlas DSV (kind=%u, fmt=%u, hr=0x%08x)",
                     tag.kind, pDesc ? static_cast<unsigned>(pDesc->Format) : 0u,
                     static_cast<unsigned>(hr));
        }
    } else {
        hr = m_real->CreateDepthStencilView(pResource, pDesc, ppDepthStencilView);
    }

    if (SUCCEEDED(hr) && hasTag && (tag.scale > 1 || tag.upgradedFormat != 0) &&
        ppDepthStencilView && *ppDepthStencilView) {
        (*ppDepthStencilView)->SetPrivateData(GUID_EU_SHADOW_ATLAS, sizeof(tag), &tag);
        ProxyLog(2, "Tagged shadow atlas DSV (kind=%u, scale=%u, d32=%u)",
                 tag.kind, tag.scale, tag.upgradedFormat);
    }
    return hr;
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateInputLayout(
    const D3D11_INPUT_ELEMENT_DESC* pInputElementDescs,
    UINT NumElements,
    const void* pShaderBytecodeWithInputSignature,
    SIZE_T BytecodeLength,
    ID3D11InputLayout** ppInputLayout) {
    return m_real->CreateInputLayout(
        pInputElementDescs, NumElements, pShaderBytecodeWithInputSignature, BytecodeLength, ppInputLayout);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateVertexShader(
    const void* pShaderBytecode,
    SIZE_T BytecodeLength,
    ID3D11ClassLinkage* pClassLinkage,
    ID3D11VertexShader** ppVertexShader) {
    HRESULT hr = m_real->CreateVertexShader(pShaderBytecode, BytecodeLength, pClassLinkage, ppVertexShader);
    if (FAILED(hr) || !ppVertexShader || !*ppVertexShader || !pShaderBytecode) {
        return hr;
    }
    if (TraceEnabled()) {
        TraceOnCreateVertexShader(pShaderBytecode, BytecodeLength, *ppVertexShader);
    }
    const ProxyConfig& cfg = GetProxyConfig();
    if (cfg.frontCullVsCount == 0 || !cfg.enabled) {
        return hr;
    }
    const uint64_t hash = ShaderBytecodeHash(pShaderBytecode, BytecodeLength);
    for (uint32_t i = 0; i < cfg.frontCullVsCount; ++i) {
        if (cfg.frontCullVs[i] != hash) {
            continue;
        }
        AcquireSRWLockExclusive(&m_frontCullLock);
        const LONG n = m_frontCullVsCount;
        if (n < kMaxFrontCullVs) {
            (*ppVertexShader)->AddRef();
            m_frontCullVs[n] = *ppVertexShader;
            InterlockedExchange(&m_frontCullVsCount, n + 1);
        }
        ReleaseSRWLockExclusive(&m_frontCullLock);
        ProxyLog(1, "Front-cull caster VS %016llx registered (%ld)", static_cast<unsigned long long>(hash),
                 static_cast<long>(n + 1));
        break;
    }
    return hr;
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateGeometryShader(
    const void* pShaderBytecode,
    SIZE_T BytecodeLength,
    ID3D11ClassLinkage* pClassLinkage,
    ID3D11GeometryShader** ppGeometryShader) {
    return m_real->CreateGeometryShader(pShaderBytecode, BytecodeLength, pClassLinkage, ppGeometryShader);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateGeometryShaderWithStreamOutput(
    const void* pShaderBytecode,
    SIZE_T BytecodeLength,
    const D3D11_SO_DECLARATION_ENTRY* pSODeclaration,
    UINT NumEntries,
    const UINT* pBufferStrides,
    UINT NumStrides,
    UINT RasterizedStream,
    ID3D11ClassLinkage* pClassLinkage,
    ID3D11GeometryShader** ppGeometryShader) {
    return m_real->CreateGeometryShaderWithStreamOutput(
        pShaderBytecode, BytecodeLength, pSODeclaration, NumEntries,
        pBufferStrides, NumStrides, RasterizedStream, pClassLinkage, ppGeometryShader);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreatePixelShader(
    const void* pShaderBytecode,
    SIZE_T BytecodeLength,
    ID3D11ClassLinkage* pClassLinkage,
    ID3D11PixelShader** ppPixelShader) {
    HRESULT hr = m_real->CreatePixelShader(pShaderBytecode, BytecodeLength, pClassLinkage, ppPixelShader);
    if (SUCCEEDED(hr) && ppPixelShader && TraceEnabled()) {
        TraceOnCreatePixelShader(pShaderBytecode, BytecodeLength, *ppPixelShader);
    }
    return hr;
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateHullShader(
    const void* pShaderBytecode,
    SIZE_T BytecodeLength,
    ID3D11ClassLinkage* pClassLinkage,
    ID3D11HullShader** ppHullShader) {
    return m_real->CreateHullShader(pShaderBytecode, BytecodeLength, pClassLinkage, ppHullShader);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateDomainShader(
    const void* pShaderBytecode,
    SIZE_T BytecodeLength,
    ID3D11ClassLinkage* pClassLinkage,
    ID3D11DomainShader** ppDomainShader) {
    return m_real->CreateDomainShader(pShaderBytecode, BytecodeLength, pClassLinkage, ppDomainShader);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateComputeShader(
    const void* pShaderBytecode,
    SIZE_T BytecodeLength,
    ID3D11ClassLinkage* pClassLinkage,
    ID3D11ComputeShader** ppComputeShader) {
    return m_real->CreateComputeShader(pShaderBytecode, BytecodeLength, pClassLinkage, ppComputeShader);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateClassLinkage(ID3D11ClassLinkage** ppLinkage) {
    return m_real->CreateClassLinkage(ppLinkage);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateBlendState(
    const D3D11_BLEND_DESC* pBlendStateDesc,
    ID3D11BlendState** ppBlendState) {
    return m_real->CreateBlendState(pBlendStateDesc, ppBlendState);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateDepthStencilState(
    const D3D11_DEPTH_STENCIL_DESC* pDepthStencilDesc,
    ID3D11DepthStencilState** ppDepthStencilState) {
    return m_real->CreateDepthStencilState(pDepthStencilDesc, ppDepthStencilState);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateRasterizerState(
    const D3D11_RASTERIZER_DESC* pRasterizerDesc,
    ID3D11RasterizerState** ppRasterizerState) {
    return m_real->CreateRasterizerState(pRasterizerDesc, ppRasterizerState);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateSamplerState(
    const D3D11_SAMPLER_DESC* pSamplerDesc,
    ID3D11SamplerState** ppSamplerState) {
    return m_real->CreateSamplerState(pSamplerDesc, ppSamplerState);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateQuery(
    const D3D11_QUERY_DESC* pQueryDesc,
    ID3D11Query** ppQuery) {
    return m_real->CreateQuery(pQueryDesc, ppQuery);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreatePredicate(
    const D3D11_QUERY_DESC* pPredicateDesc,
    ID3D11Predicate** ppPredicate) {
    return m_real->CreatePredicate(pPredicateDesc, ppPredicate);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateCounter(
    const D3D11_COUNTER_DESC* pCounterDesc,
    ID3D11Counter** ppCounter) {
    return m_real->CreateCounter(pCounterDesc, ppCounter);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CreateDeferredContext(
    UINT ContextFlags,
    ID3D11DeviceContext** ppDeferredContext) {
    ID3D11DeviceContext* realDeferred = nullptr;
    HRESULT hr = m_real->CreateDeferredContext(ContextFlags, ppDeferredContext ? &realDeferred : nullptr);
    if (SUCCEEDED(hr) && ppDeferredContext) {
        if (realDeferred) {
            *ppDeferredContext = new ProxyContext(this, realDeferred, false);
        } else {
            *ppDeferredContext = nullptr;
        }
    }
    return hr;
}

HRESULT STDMETHODCALLTYPE ProxyDevice::OpenSharedResource(
    HANDLE hResource,
    REFIID ReturnedInterface,
    void** ppResource) {
    return m_real->OpenSharedResource(hResource, ReturnedInterface, ppResource);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CheckFormatSupport(
    DXGI_FORMAT Format,
    UINT* pFormatSupport) {
    return m_real->CheckFormatSupport(Format, pFormatSupport);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CheckMultisampleQualityLevels(
    DXGI_FORMAT Format,
    UINT SampleCount,
    UINT* pNumQualityLevels) {
    return m_real->CheckMultisampleQualityLevels(Format, SampleCount, pNumQualityLevels);
}

void STDMETHODCALLTYPE ProxyDevice::CheckCounterInfo(D3D11_COUNTER_INFO* pCounterInfo) {
    m_real->CheckCounterInfo(pCounterInfo);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CheckCounter(
    const D3D11_COUNTER_DESC* pDesc,
    D3D11_COUNTER_TYPE* pType,
    UINT* pActiveCounters,
    LPSTR szName,
    UINT* pNameLength,
    LPSTR szUnits,
    UINT* pUnitsLength,
    LPSTR szDescription,
    UINT* pDescriptionLength) {
    return m_real->CheckCounter(
        pDesc, pType, pActiveCounters,
        szName, pNameLength,
        szUnits, pUnitsLength,
        szDescription, pDescriptionLength);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::CheckFeatureSupport(
    D3D11_FEATURE Feature,
    void* pFeatureSupportData,
    UINT FeatureSupportDataSize) {
    return m_real->CheckFeatureSupport(Feature, pFeatureSupportData, FeatureSupportDataSize);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::GetPrivateData(
    REFGUID guid,
    UINT* pDataSize,
    void* pData) {
    return m_real->GetPrivateData(guid, pDataSize, pData);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::SetPrivateData(
    REFGUID guid,
    UINT DataSize,
    const void* pData) {
    return m_real->SetPrivateData(guid, DataSize, pData);
}

HRESULT STDMETHODCALLTYPE ProxyDevice::SetPrivateDataInterface(
    REFGUID guid,
    const IUnknown* pData) {
    return m_real->SetPrivateDataInterface(guid, pData);
}

D3D_FEATURE_LEVEL STDMETHODCALLTYPE ProxyDevice::GetFeatureLevel() {
    return m_real->GetFeatureLevel();
}

UINT STDMETHODCALLTYPE ProxyDevice::GetCreationFlags() {
    return m_real->GetCreationFlags();
}

HRESULT STDMETHODCALLTYPE ProxyDevice::GetDeviceRemovedReason() {
    return m_real->GetDeviceRemovedReason();
}

void STDMETHODCALLTYPE ProxyDevice::GetImmediateContext(ID3D11DeviceContext** ppImmediateContext) {
    if (!ppImmediateContext) {
        return;
    }
    if (m_immCtx) {
        m_immCtx->AddRef();
    }
    *ppImmediateContext = m_immCtx;
}

HRESULT STDMETHODCALLTYPE ProxyDevice::SetExceptionMode(UINT RaiseFlags) {
    return m_real->SetExceptionMode(RaiseFlags);
}

UINT STDMETHODCALLTYPE ProxyDevice::GetExceptionMode() {
    return m_real->GetExceptionMode();
}

// ============================================================================
// ProxyContext
// ============================================================================

ProxyContext::ProxyContext(ProxyDevice* device, ID3D11DeviceContext* realContext, bool isImmediate)
    : m_refCount(1),
      m_device(device),
      m_real(realContext),
      m_isImmediate(isImmediate),
      m_activeShadowScale(1),
      m_activeAtlasWidth(0),
      m_activeAtlasHeight(0),
      m_inShadowPass(false),
      m_activeShadowUpgraded32(false),
      m_frontCull(false),
      m_lastDsv(nullptr),
      m_lastDsvValid(false),
      m_loggedFirstShadowBind(false),
      m_loggedViewportCount(0),
      m_numViewports(0),
      m_rawViewports{},
      m_numScissors(0),
      m_rawScissors{},
      m_rawRS(nullptr),
      m_mappedPerViewRes(nullptr),
      m_mappedPerViewData(nullptr),
      m_loggedPerViewBiasCount(0) {
    if (!m_isImmediate && m_device) {
        m_device->AddRef();
    }
}

ProxyContext::~ProxyContext() {
    if (m_rawRS) {
        m_rawRS->Release();
        m_rawRS = nullptr;
    }
    if (m_real) {
        m_real->Release();
        m_real = nullptr;
    }
    if (!m_isImmediate && m_device) {
        m_device->Release();
        m_device = nullptr;
    }
}

void ProxyContext::ApplyScaledViewports() {
    if (m_numViewports == 0) {
        return;
    }
    if (m_activeShadowScale > 1) {
        D3D11_VIEWPORT scaled[D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE];
        const float s = static_cast<float>(m_activeShadowScale);
        for (UINT i = 0; i < m_numViewports; ++i) {
            const D3D11_VIEWPORT& raw = m_rawViewports[i];
            scaled[i] = raw;
            // Target switches can occur before the game replaces the previous pass's viewport.
            if (raw.TopLeftX >= 0 && raw.TopLeftY >= 0 && raw.Width >= 0 && raw.Height >= 0 &&
                raw.TopLeftX + raw.Width <= static_cast<float>(m_activeAtlasWidth) &&
                raw.TopLeftY + raw.Height <= static_cast<float>(m_activeAtlasHeight)) {
                scaled[i].TopLeftX *= s;
                scaled[i].TopLeftY *= s;
                scaled[i].Width *= s;
                scaled[i].Height *= s;
            }
        }
        if (m_inShadowPass && m_loggedViewportCount < 6) {
            ProxyLog(1, "Shadow VP[%u/%u]: (%.1f,%.1f,%.1f,%.1f) -> (%.1f,%.1f,%.1f,%.1f) [scale=%u]",
                     m_loggedViewportCount, m_numViewports,
                     static_cast<double>(m_rawViewports[0].TopLeftX),
                     static_cast<double>(m_rawViewports[0].TopLeftY),
                     static_cast<double>(m_rawViewports[0].Width),
                     static_cast<double>(m_rawViewports[0].Height),
                     static_cast<double>(scaled[0].TopLeftX),
                     static_cast<double>(scaled[0].TopLeftY),
                     static_cast<double>(scaled[0].Width),
                     static_cast<double>(scaled[0].Height),
                     m_activeShadowScale);
            ++m_loggedViewportCount;
        }
        m_real->RSSetViewports(m_numViewports, scaled);
    } else {
        if (m_inShadowPass && m_loggedViewportCount < 6) {
            ProxyLog(1, "Shadow VP[%u/%u]: (%.1f,%.1f,%.1f,%.1f) -> (%.1f,%.1f,%.1f,%.1f) [scale=%u]",
                     m_loggedViewportCount, m_numViewports,
                     static_cast<double>(m_rawViewports[0].TopLeftX),
                     static_cast<double>(m_rawViewports[0].TopLeftY),
                     static_cast<double>(m_rawViewports[0].Width),
                     static_cast<double>(m_rawViewports[0].Height),
                     static_cast<double>(m_rawViewports[0].TopLeftX),
                     static_cast<double>(m_rawViewports[0].TopLeftY),
                     static_cast<double>(m_rawViewports[0].Width),
                     static_cast<double>(m_rawViewports[0].Height),
                     m_activeShadowScale);
            ++m_loggedViewportCount;
        }
        m_real->RSSetViewports(m_numViewports, m_rawViewports);
    }
}

void ProxyContext::ApplyScaledScissors() {
    if (m_numScissors == 0) {
        return;
    }
    if (m_activeShadowScale > 1) {
        D3D11_RECT scaled[D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE];
        const LONG s = static_cast<LONG>(m_activeShadowScale);
        for (UINT i = 0; i < m_numScissors; ++i) {
            const D3D11_RECT& raw = m_rawScissors[i];
            scaled[i] = raw;
            if (raw.left >= 0 && raw.top >= 0 && raw.right >= raw.left && raw.bottom >= raw.top &&
                raw.right <= static_cast<LONG>(m_activeAtlasWidth) &&
                raw.bottom <= static_cast<LONG>(m_activeAtlasHeight)) {
                scaled[i].left *= s;
                scaled[i].top *= s;
                scaled[i].right *= s;
                scaled[i].bottom *= s;
            }
        }
        m_real->RSSetScissorRects(m_numScissors, scaled);
    } else {
        m_real->RSSetScissorRects(m_numScissors, m_rawScissors);
    }
}

void ProxyContext::ApplyScaledRS() {
    if (!m_rawRS) {
        return;
    }
    if (m_inShadowPass) {
        ID3D11RasterizerState* adj =
            m_device->GetBiasAdjustedRS(m_rawRS, m_activeShadowScale, m_activeShadowUpgraded32, m_frontCull);
        m_real->RSSetState(adj ? adj : m_rawRS);
    } else {
        m_real->RSSetState(m_rawRS);
    }
}

void ProxyContext::ResetTrackedState() {
    m_activeShadowScale = 1;
    m_activeAtlasWidth = 0;
    m_activeAtlasHeight = 0;
    m_inShadowPass = false;
    m_activeShadowUpgraded32 = false;
    m_frontCull = false;
    m_lastDsv = nullptr;
    m_lastDsvValid = false;
    m_numViewports = 0;
    m_numScissors = 0;
    if (m_rawRS) {
        m_rawRS->Release();
        m_rawRS = nullptr;
    }
    m_mappedPerViewRes = nullptr;
    m_mappedPerViewData = nullptr;
}

HRESULT STDMETHODCALLTYPE ProxyContext::QueryInterface(REFIID riid, void** ppvObject) {
    if (!ppvObject) {
        return E_POINTER;
    }
    if (GuidEquals(riid, kIID_IUnknown) || GuidEquals(riid, kIID_ID3D11DeviceContext)) {
        AddRef();
        *ppvObject = static_cast<ID3D11DeviceContext*>(this);
        return S_OK;
    }
    LogExtendedIfaceRequest(riid);
    return m_real->QueryInterface(riid, ppvObject);
}

ULONG STDMETHODCALLTYPE ProxyContext::AddRef() {
    if (m_isImmediate) {
        return m_device->AddRef();
    }
    return static_cast<ULONG>(InterlockedIncrement(&m_refCount));
}

ULONG STDMETHODCALLTYPE ProxyContext::Release() {
    if (m_isImmediate) {
        return m_device->Release();
    }
    LONG refs = InterlockedDecrement(&m_refCount);
    if (refs == 0) {
        delete this;
    }
    return static_cast<ULONG>(refs);
}

void STDMETHODCALLTYPE ProxyContext::GetDevice(ID3D11Device** ppDevice) {
    if (!ppDevice) {
        return;
    }
    m_device->AddRef();
    *ppDevice = m_device;
}

HRESULT STDMETHODCALLTYPE ProxyContext::GetPrivateData(REFGUID guid, UINT* pDataSize, void* pData) {
    return m_real->GetPrivateData(guid, pDataSize, pData);
}

HRESULT STDMETHODCALLTYPE ProxyContext::SetPrivateData(REFGUID guid, UINT DataSize, const void* pData) {
    return m_real->SetPrivateData(guid, DataSize, pData);
}

HRESULT STDMETHODCALLTYPE ProxyContext::SetPrivateDataInterface(REFGUID guid, const IUnknown* pData) {
    return m_real->SetPrivateDataInterface(guid, pData);
}

void STDMETHODCALLTYPE ProxyContext::VSSetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer* const* ppConstantBuffers) {
    m_real->VSSetConstantBuffers(StartSlot, NumBuffers, ppConstantBuffers);
}

void STDMETHODCALLTYPE ProxyContext::PSSetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView* const* ppShaderResourceViews) {
    m_real->PSSetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::PSSetShader(
    ID3D11PixelShader* pPixelShader, ID3D11ClassInstance* const* ppClassInstances, UINT NumClassInstances) {
    m_real->PSSetShader(pPixelShader, ppClassInstances, NumClassInstances);
}

void STDMETHODCALLTYPE ProxyContext::PSSetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState* const* ppSamplers) {
    m_real->PSSetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::VSSetShader(
    ID3D11VertexShader* pVertexShader, ID3D11ClassInstance* const* ppClassInstances, UINT NumClassInstances) {
    m_real->VSSetShader(pVertexShader, ppClassInstances, NumClassInstances);
    const bool frontCull = m_device->IsFrontCullVS(pVertexShader);
    if (frontCull != m_frontCull) {
        m_frontCull = frontCull;
        if (m_inShadowPass) {
            ApplyScaledRS();
        }
    }
}

void STDMETHODCALLTYPE ProxyContext::DrawIndexed(
    UINT IndexCount, UINT StartIndexLocation, INT BaseVertexLocation) {
    TraceOnDraw(m_real, m_isImmediate, "DI", IndexCount);
    m_real->DrawIndexed(IndexCount, StartIndexLocation, BaseVertexLocation);
}

void STDMETHODCALLTYPE ProxyContext::Draw(UINT VertexCount, UINT StartVertexLocation) {
    TraceOnDraw(m_real, m_isImmediate, "D", VertexCount);
    m_real->Draw(VertexCount, StartVertexLocation);
}

HRESULT STDMETHODCALLTYPE ProxyContext::Map(
    ID3D11Resource* pResource, UINT Subresource, D3D11_MAP MapType, UINT MapFlags,
    D3D11_MAPPED_SUBRESOURCE* pMappedResource) {
    HRESULT hr = m_real->Map(pResource, Subresource, MapType, MapFlags, pMappedResource);
    // Per-view CBs are dynamic: only DISCARD/NO_OVERWRITE maps can target them. The
    // GetPrivateData lookup is last because it is the only non-trivial check.
    if (!g_binaryPatchAActive && SUCCEEDED(hr) && Subresource == 0 &&
        (MapType == D3D11_MAP_WRITE_DISCARD || MapType == D3D11_MAP_WRITE_NO_OVERWRITE) &&
        pMappedResource && pMappedResource->pData && IsPerViewConstantBuffer(pResource)) {
        m_mappedPerViewRes = pResource;
        m_mappedPerViewData = pMappedResource->pData;
    }
    return hr;
}

void STDMETHODCALLTYPE ProxyContext::Unmap(ID3D11Resource* pResource, UINT Subresource) {
    if (Subresource == 0 && pResource && pResource == m_mappedPerViewRes && m_mappedPerViewData) {
        if (m_inShadowPass) {
            PatchPerViewShadowBias(m_mappedPerViewData, m_activeShadowScale, &m_loggedPerViewBiasCount);
        }
        m_mappedPerViewRes = nullptr;
        m_mappedPerViewData = nullptr;
    }
    m_real->Unmap(pResource, Subresource);
}

void STDMETHODCALLTYPE ProxyContext::PSSetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer* const* ppConstantBuffers) {
    m_real->PSSetConstantBuffers(StartSlot, NumBuffers, ppConstantBuffers);
}

void STDMETHODCALLTYPE ProxyContext::IASetInputLayout(ID3D11InputLayout* pInputLayout) {
    m_real->IASetInputLayout(pInputLayout);
}

void STDMETHODCALLTYPE ProxyContext::IASetVertexBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer* const* ppVertexBuffers,
    const UINT* pStrides, const UINT* pOffsets) {
    m_real->IASetVertexBuffers(StartSlot, NumBuffers, ppVertexBuffers, pStrides, pOffsets);
}

void STDMETHODCALLTYPE ProxyContext::IASetIndexBuffer(
    ID3D11Buffer* pIndexBuffer, DXGI_FORMAT Format, UINT Offset) {
    m_real->IASetIndexBuffer(pIndexBuffer, Format, Offset);
}

void STDMETHODCALLTYPE ProxyContext::DrawIndexedInstanced(
    UINT IndexCountPerInstance, UINT InstanceCount, UINT StartIndexLocation,
    INT BaseVertexLocation, UINT StartInstanceLocation) {
    TraceOnDraw(m_real, m_isImmediate, "DII", IndexCountPerInstance * InstanceCount);
    m_real->DrawIndexedInstanced(
        IndexCountPerInstance, InstanceCount, StartIndexLocation, BaseVertexLocation, StartInstanceLocation);
}

void STDMETHODCALLTYPE ProxyContext::DrawInstanced(
    UINT VertexCountPerInstance, UINT InstanceCount, UINT StartVertexLocation, UINT StartInstanceLocation) {
    TraceOnDraw(m_real, m_isImmediate, "DIn", VertexCountPerInstance * InstanceCount);
    m_real->DrawInstanced(VertexCountPerInstance, InstanceCount, StartVertexLocation, StartInstanceLocation);
}

void STDMETHODCALLTYPE ProxyContext::GSSetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer* const* ppConstantBuffers) {
    m_real->GSSetConstantBuffers(StartSlot, NumBuffers, ppConstantBuffers);
}

void STDMETHODCALLTYPE ProxyContext::GSSetShader(
    ID3D11GeometryShader* pShader, ID3D11ClassInstance* const* ppClassInstances, UINT NumClassInstances) {
    m_real->GSSetShader(pShader, ppClassInstances, NumClassInstances);
}

void STDMETHODCALLTYPE ProxyContext::IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY Topology) {
    m_real->IASetPrimitiveTopology(Topology);
}

void STDMETHODCALLTYPE ProxyContext::VSSetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView* const* ppShaderResourceViews) {
    m_real->VSSetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::VSSetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState* const* ppSamplers) {
    m_real->VSSetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::Begin(ID3D11Asynchronous* pAsync) {
    m_real->Begin(pAsync);
}

void STDMETHODCALLTYPE ProxyContext::End(ID3D11Asynchronous* pAsync) {
    m_real->End(pAsync);
}

HRESULT STDMETHODCALLTYPE ProxyContext::GetData(
    ID3D11Asynchronous* pAsync, void* pData, UINT DataSize, UINT GetDataFlags) {
    return m_real->GetData(pAsync, pData, DataSize, GetDataFlags);
}

void STDMETHODCALLTYPE ProxyContext::SetPredication(ID3D11Predicate* pPredicate, WINBOOL PredicateValue) {
    m_real->SetPredication(pPredicate, PredicateValue);
}

void STDMETHODCALLTYPE ProxyContext::GSSetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView* const* ppShaderResourceViews) {
    m_real->GSSetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::GSSetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState* const* ppSamplers) {
    m_real->GSSetSamplers(StartSlot, NumSamplers, ppSamplers);
}

bool ProxyContext::UpdateShadowPassState(ID3D11DepthStencilView* pDepthStencilView) {
    if (m_lastDsvValid && pDepthStencilView == m_lastDsv) {
        return false;
    }
    m_lastDsv = pDepthStencilView;
    m_lastDsvValid = true;

    ShadowAtlasTag tag = {};
    bool newInShadow = QueryShadowTag(pDepthStencilView, &tag);
    uint32_t newScale = newInShadow ? tag.scale : 1u;
    bool newUpgraded32 = newInShadow ? (tag.upgradedFormat != 0) : false;
    bool changed = (newInShadow != m_inShadowPass) ||
                   (newScale != m_activeShadowScale) ||
                   (tag.origWidth != m_activeAtlasWidth) || (tag.origHeight != m_activeAtlasHeight) ||
                   (newUpgraded32 != m_activeShadowUpgraded32);

    m_inShadowPass = newInShadow;
    m_activeShadowScale = newScale;
    m_activeAtlasWidth = tag.origWidth;
    m_activeAtlasHeight = tag.origHeight;
    m_activeShadowUpgraded32 = newUpgraded32;

    if (newInShadow && !m_loggedFirstShadowBind) {
        m_loggedFirstShadowBind = true;
        ProxyLog(1, "First shadow pass bound (%s ctx, scale=%u, d32=%u, rawVPs=%u, rawScissors=%u)",
                 m_isImmediate ? "imm" : "def", newScale, newUpgraded32 ? 1u : 0u, m_numViewports, m_numScissors);
    }
    return changed;
}

void STDMETHODCALLTYPE ProxyContext::OMSetRenderTargets(
    UINT NumViews, ID3D11RenderTargetView* const* ppRenderTargetViews, ID3D11DepthStencilView* pDepthStencilView) {
    TraceOnRenderTargetsChange(m_real, m_isImmediate);
    bool changed = UpdateShadowPassState(pDepthStencilView);

    m_real->OMSetRenderTargets(NumViews, ppRenderTargetViews, pDepthStencilView);

    if (changed) {
        ApplyScaledViewports();
        ApplyScaledScissors();
        ApplyScaledRS();
    }
}

void STDMETHODCALLTYPE ProxyContext::OMSetRenderTargetsAndUnorderedAccessViews(
    UINT NumRTVs, ID3D11RenderTargetView* const* ppRenderTargetViews, ID3D11DepthStencilView* pDepthStencilView,
    UINT UAVStartSlot, UINT NumUAVs, ID3D11UnorderedAccessView* const* ppUnorderedAccessViews,
    const UINT* pUAVInitialCounts) {
    if (NumRTVs != D3D11_KEEP_RENDER_TARGETS_AND_DEPTH_STENCIL) {
        TraceOnRenderTargetsChange(m_real, m_isImmediate);
        bool changed = UpdateShadowPassState(pDepthStencilView);

        m_real->OMSetRenderTargetsAndUnorderedAccessViews(
            NumRTVs, ppRenderTargetViews, pDepthStencilView,
            UAVStartSlot, NumUAVs, ppUnorderedAccessViews, pUAVInitialCounts);

        if (changed) {
            ApplyScaledViewports();
            ApplyScaledScissors();
            ApplyScaledRS();
        }
        return;
    }

    m_real->OMSetRenderTargetsAndUnorderedAccessViews(
        NumRTVs, ppRenderTargetViews, pDepthStencilView,
        UAVStartSlot, NumUAVs, ppUnorderedAccessViews, pUAVInitialCounts);
}

void STDMETHODCALLTYPE ProxyContext::OMSetBlendState(
    ID3D11BlendState* pBlendState, const FLOAT BlendFactor[4], UINT SampleMask) {
    m_real->OMSetBlendState(pBlendState, BlendFactor, SampleMask);
}

void STDMETHODCALLTYPE ProxyContext::OMSetDepthStencilState(
    ID3D11DepthStencilState* pDepthStencilState, UINT StencilRef) {
    m_real->OMSetDepthStencilState(pDepthStencilState, StencilRef);
}

void STDMETHODCALLTYPE ProxyContext::SOSetTargets(
    UINT NumBuffers, ID3D11Buffer* const* ppSOTargets, const UINT* pOffsets) {
    m_real->SOSetTargets(NumBuffers, ppSOTargets, pOffsets);
}

void STDMETHODCALLTYPE ProxyContext::DrawAuto() {
    TraceOnDraw(m_real, m_isImmediate, "DA", 0);
    m_real->DrawAuto();
}

void STDMETHODCALLTYPE ProxyContext::DrawIndexedInstancedIndirect(
    ID3D11Buffer* pBufferForArgs, UINT AlignedByteOffsetForArgs) {
    TraceOnDraw(m_real, m_isImmediate, "DIIi", 0);
    m_real->DrawIndexedInstancedIndirect(pBufferForArgs, AlignedByteOffsetForArgs);
}

void STDMETHODCALLTYPE ProxyContext::DrawInstancedIndirect(
    ID3D11Buffer* pBufferForArgs, UINT AlignedByteOffsetForArgs) {
    TraceOnDraw(m_real, m_isImmediate, "DIni", 0);
    m_real->DrawInstancedIndirect(pBufferForArgs, AlignedByteOffsetForArgs);
}

void STDMETHODCALLTYPE ProxyContext::Dispatch(
    UINT ThreadGroupCountX, UINT ThreadGroupCountY, UINT ThreadGroupCountZ) {
    m_real->Dispatch(ThreadGroupCountX, ThreadGroupCountY, ThreadGroupCountZ);
}

void STDMETHODCALLTYPE ProxyContext::DispatchIndirect(
    ID3D11Buffer* pBufferForArgs, UINT AlignedByteOffsetForArgs) {
    m_real->DispatchIndirect(pBufferForArgs, AlignedByteOffsetForArgs);
}

void STDMETHODCALLTYPE ProxyContext::RSSetState(ID3D11RasterizerState* pRasterizerState) {
    if (pRasterizerState != m_rawRS) {
        if (pRasterizerState) {
            pRasterizerState->AddRef();
        }
        if (m_rawRS) {
            m_rawRS->Release();
        }
        m_rawRS = pRasterizerState;
    }

    if (m_inShadowPass && pRasterizerState) {
        ID3D11RasterizerState* adj =
            m_device->GetBiasAdjustedRS(pRasterizerState, m_activeShadowScale, m_activeShadowUpgraded32, m_frontCull);
        m_real->RSSetState(adj ? adj : pRasterizerState);
    } else {
        m_real->RSSetState(pRasterizerState);
    }
}

void STDMETHODCALLTYPE ProxyContext::RSSetViewports(UINT NumViewports, const D3D11_VIEWPORT* pViewports) {
    if (!pViewports || NumViewports == 0) {
        m_numViewports = 0;
        m_real->RSSetViewports(NumViewports, pViewports);
        return;
    }

    UINT count = NumViewports;
    if (count > D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE) {
        count = D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE;
    }
    m_numViewports = count;
    memcpy(m_rawViewports, pViewports, count * sizeof(D3D11_VIEWPORT));

    if (m_inShadowPass) {
        ApplyScaledViewports();
    } else {
        m_real->RSSetViewports(NumViewports, pViewports);
    }
}

void STDMETHODCALLTYPE ProxyContext::RSSetScissorRects(UINT NumRects, const D3D11_RECT* pRects) {
    if (!pRects || NumRects == 0) {
        m_numScissors = 0;
        m_real->RSSetScissorRects(NumRects, pRects);
        return;
    }

    UINT count = NumRects;
    if (count > D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE) {
        count = D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE;
    }
    m_numScissors = count;
    memcpy(m_rawScissors, pRects, count * sizeof(D3D11_RECT));

    if (m_activeShadowScale > 1) {
        ApplyScaledScissors();
    } else {
        m_real->RSSetScissorRects(NumRects, pRects);
    }
}

void STDMETHODCALLTYPE ProxyContext::CopySubresourceRegion(
    ID3D11Resource* pDstResource, UINT DstSubresource, UINT DstX, UINT DstY, UINT DstZ,
    ID3D11Resource* pSrcResource, UINT SrcSubresource, const D3D11_BOX* pSrcBox) {
    m_real->CopySubresourceRegion(
        pDstResource, DstSubresource, DstX, DstY, DstZ, pSrcResource, SrcSubresource, pSrcBox);
}

void STDMETHODCALLTYPE ProxyContext::CopyResource(ID3D11Resource* pDstResource, ID3D11Resource* pSrcResource) {
    m_real->CopyResource(pDstResource, pSrcResource);
}

void STDMETHODCALLTYPE ProxyContext::UpdateSubresource(
    ID3D11Resource* pDstResource, UINT DstSubresource, const D3D11_BOX* pDstBox,
    const void* pSrcData, UINT SrcRowPitch, UINT SrcDepthPitch) {
    if (!g_binaryPatchAActive && m_inShadowPass && DstSubresource == 0 && !pDstBox && pSrcData &&
        IsPerViewConstantBuffer(pDstResource)) {
        alignas(16) uint8_t tempBuf[kPerViewCbSize];
        memcpy(tempBuf, pSrcData, kPerViewCbSize);
        PatchPerViewShadowBias(tempBuf, m_activeShadowScale, &m_loggedPerViewBiasCount);
        m_real->UpdateSubresource(pDstResource, DstSubresource, nullptr, tempBuf, SrcRowPitch, SrcDepthPitch);
        return;
    }
    m_real->UpdateSubresource(pDstResource, DstSubresource, pDstBox, pSrcData, SrcRowPitch, SrcDepthPitch);
}

void STDMETHODCALLTYPE ProxyContext::CopyStructureCount(
    ID3D11Buffer* pDstBuffer, UINT DstAlignedByteOffset, ID3D11UnorderedAccessView* pSrcView) {
    m_real->CopyStructureCount(pDstBuffer, DstAlignedByteOffset, pSrcView);
}

void STDMETHODCALLTYPE ProxyContext::ClearRenderTargetView(
    ID3D11RenderTargetView* pRenderTargetView, const FLOAT ColorRGBA[4]) {
    m_real->ClearRenderTargetView(pRenderTargetView, ColorRGBA);
}

void STDMETHODCALLTYPE ProxyContext::ClearUnorderedAccessViewUint(
    ID3D11UnorderedAccessView* pUnorderedAccessView, const UINT Values[4]) {
    m_real->ClearUnorderedAccessViewUint(pUnorderedAccessView, Values);
}

void STDMETHODCALLTYPE ProxyContext::ClearUnorderedAccessViewFloat(
    ID3D11UnorderedAccessView* pUnorderedAccessView, const FLOAT Values[4]) {
    m_real->ClearUnorderedAccessViewFloat(pUnorderedAccessView, Values);
}

void STDMETHODCALLTYPE ProxyContext::ClearDepthStencilView(
    ID3D11DepthStencilView* pDepthStencilView, UINT ClearFlags, FLOAT Depth, UINT8 Stencil) {
    m_real->ClearDepthStencilView(pDepthStencilView, ClearFlags, Depth, Stencil);
}

void STDMETHODCALLTYPE ProxyContext::GenerateMips(ID3D11ShaderResourceView* pShaderResourceView) {
    m_real->GenerateMips(pShaderResourceView);
}

void STDMETHODCALLTYPE ProxyContext::SetResourceMinLOD(ID3D11Resource* pResource, FLOAT MinLOD) {
    m_real->SetResourceMinLOD(pResource, MinLOD);
}

FLOAT STDMETHODCALLTYPE ProxyContext::GetResourceMinLOD(ID3D11Resource* pResource) {
    return m_real->GetResourceMinLOD(pResource);
}

void STDMETHODCALLTYPE ProxyContext::ResolveSubresource(
    ID3D11Resource* pDstResource, UINT DstSubresource,
    ID3D11Resource* pSrcResource, UINT SrcSubresource, DXGI_FORMAT Format) {
    m_real->ResolveSubresource(pDstResource, DstSubresource, pSrcResource, SrcSubresource, Format);
}

void STDMETHODCALLTYPE ProxyContext::ExecuteCommandList(
    ID3D11CommandList* pCommandList, WINBOOL RestoreContextState) {
    TraceOnExecuteCommandList();
    m_real->ExecuteCommandList(pCommandList, RestoreContextState);
    if (!RestoreContextState) {
        ResetTrackedState();
    }
}

void STDMETHODCALLTYPE ProxyContext::HSSetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView* const* ppShaderResourceViews) {
    m_real->HSSetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::HSSetShader(
    ID3D11HullShader* pHullShader, ID3D11ClassInstance* const* ppClassInstances, UINT NumClassInstances) {
    m_real->HSSetShader(pHullShader, ppClassInstances, NumClassInstances);
}

void STDMETHODCALLTYPE ProxyContext::HSSetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState* const* ppSamplers) {
    m_real->HSSetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::HSSetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer* const* ppConstantBuffers) {
    m_real->HSSetConstantBuffers(StartSlot, NumBuffers, ppConstantBuffers);
}

void STDMETHODCALLTYPE ProxyContext::DSSetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView* const* ppShaderResourceViews) {
    m_real->DSSetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::DSSetShader(
    ID3D11DomainShader* pDomainShader, ID3D11ClassInstance* const* ppClassInstances, UINT NumClassInstances) {
    m_real->DSSetShader(pDomainShader, ppClassInstances, NumClassInstances);
}

void STDMETHODCALLTYPE ProxyContext::DSSetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState* const* ppSamplers) {
    m_real->DSSetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::DSSetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer* const* ppConstantBuffers) {
    m_real->DSSetConstantBuffers(StartSlot, NumBuffers, ppConstantBuffers);
}

void STDMETHODCALLTYPE ProxyContext::CSSetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView* const* ppShaderResourceViews) {
    m_real->CSSetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::CSSetUnorderedAccessViews(
    UINT StartSlot, UINT NumUAVs, ID3D11UnorderedAccessView* const* ppUnorderedAccessViews,
    const UINT* pUAVInitialCounts) {
    m_real->CSSetUnorderedAccessViews(StartSlot, NumUAVs, ppUnorderedAccessViews, pUAVInitialCounts);
}

void STDMETHODCALLTYPE ProxyContext::CSSetShader(
    ID3D11ComputeShader* pComputeShader, ID3D11ClassInstance* const* ppClassInstances, UINT NumClassInstances) {
    m_real->CSSetShader(pComputeShader, ppClassInstances, NumClassInstances);
}

void STDMETHODCALLTYPE ProxyContext::CSSetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState* const* ppSamplers) {
    m_real->CSSetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::CSSetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer* const* ppConstantBuffers) {
    m_real->CSSetConstantBuffers(StartSlot, NumBuffers, ppConstantBuffers);
}

void STDMETHODCALLTYPE ProxyContext::VSGetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer** ppConstantBuffers) {
    m_real->VSGetConstantBuffers(StartSlot, NumBuffers, ppConstantBuffers);
}

void STDMETHODCALLTYPE ProxyContext::PSGetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView** ppShaderResourceViews) {
    m_real->PSGetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::PSGetShader(
    ID3D11PixelShader** ppPixelShader, ID3D11ClassInstance** ppClassInstances, UINT* pNumClassInstances) {
    m_real->PSGetShader(ppPixelShader, ppClassInstances, pNumClassInstances);
}

void STDMETHODCALLTYPE ProxyContext::PSGetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState** ppSamplers) {
    m_real->PSGetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::VSGetShader(
    ID3D11VertexShader** ppVertexShader, ID3D11ClassInstance** ppClassInstances, UINT* pNumClassInstances) {
    m_real->VSGetShader(ppVertexShader, ppClassInstances, pNumClassInstances);
}

void STDMETHODCALLTYPE ProxyContext::PSGetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer** ppConstantBuffers) {
    m_real->PSGetConstantBuffers(StartSlot, NumBuffers, ppConstantBuffers);
}

void STDMETHODCALLTYPE ProxyContext::IAGetInputLayout(ID3D11InputLayout** ppInputLayout) {
    m_real->IAGetInputLayout(ppInputLayout);
}

void STDMETHODCALLTYPE ProxyContext::IAGetVertexBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer** ppVertexBuffers, UINT* pStrides, UINT* pOffsets) {
    m_real->IAGetVertexBuffers(StartSlot, NumBuffers, ppVertexBuffers, pStrides, pOffsets);
}

void STDMETHODCALLTYPE ProxyContext::IAGetIndexBuffer(
    ID3D11Buffer** pIndexBuffer, DXGI_FORMAT* Format, UINT* Offset) {
    m_real->IAGetIndexBuffer(pIndexBuffer, Format, Offset);
}

void STDMETHODCALLTYPE ProxyContext::GSGetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer** ppConstantBuffers) {
    m_real->GSGetConstantBuffers(StartSlot, NumBuffers, ppConstantBuffers);
}

void STDMETHODCALLTYPE ProxyContext::GSGetShader(
    ID3D11GeometryShader** ppGeometryShader, ID3D11ClassInstance** ppClassInstances, UINT* pNumClassInstances) {
    m_real->GSGetShader(ppGeometryShader, ppClassInstances, pNumClassInstances);
}

void STDMETHODCALLTYPE ProxyContext::IAGetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY* pTopology) {
    m_real->IAGetPrimitiveTopology(pTopology);
}

void STDMETHODCALLTYPE ProxyContext::VSGetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView** ppShaderResourceViews) {
    m_real->VSGetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::VSGetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState** ppSamplers) {
    m_real->VSGetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::GetPredication(ID3D11Predicate** ppPredicate, WINBOOL* pPredicateValue) {
    m_real->GetPredication(ppPredicate, pPredicateValue);
}

void STDMETHODCALLTYPE ProxyContext::GSGetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView** ppShaderResourceViews) {
    m_real->GSGetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::GSGetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState** ppSamplers) {
    m_real->GSGetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::OMGetRenderTargets(
    UINT NumViews, ID3D11RenderTargetView** ppRenderTargetViews, ID3D11DepthStencilView** ppDepthStencilView) {
    m_real->OMGetRenderTargets(NumViews, ppRenderTargetViews, ppDepthStencilView);
}

void STDMETHODCALLTYPE ProxyContext::OMGetRenderTargetsAndUnorderedAccessViews(
    UINT NumRTVs, ID3D11RenderTargetView** ppRenderTargetViews, ID3D11DepthStencilView** ppDepthStencilView,
    UINT UAVStartSlot, UINT NumUAVs, ID3D11UnorderedAccessView** ppUnorderedAccessViews) {
    m_real->OMGetRenderTargetsAndUnorderedAccessViews(
        NumRTVs, ppRenderTargetViews, ppDepthStencilView, UAVStartSlot, NumUAVs, ppUnorderedAccessViews);
}

void STDMETHODCALLTYPE ProxyContext::OMGetBlendState(
    ID3D11BlendState** ppBlendState, FLOAT BlendFactor[4], UINT* pSampleMask) {
    m_real->OMGetBlendState(ppBlendState, BlendFactor, pSampleMask);
}

void STDMETHODCALLTYPE ProxyContext::OMGetDepthStencilState(
    ID3D11DepthStencilState** ppDepthStencilState, UINT* pStencilRef) {
    m_real->OMGetDepthStencilState(ppDepthStencilState, pStencilRef);
}

void STDMETHODCALLTYPE ProxyContext::SOGetTargets(UINT NumBuffers, ID3D11Buffer** ppSOTargets) {
    m_real->SOGetTargets(NumBuffers, ppSOTargets);
}

void STDMETHODCALLTYPE ProxyContext::RSGetState(ID3D11RasterizerState** ppRasterizerState) {
    if (!ppRasterizerState) {
        return;
    }
    if (m_inShadowPass) {
        *ppRasterizerState = m_rawRS;
        if (m_rawRS) {
            m_rawRS->AddRef();
        }
        return;
    }
    m_real->RSGetState(ppRasterizerState);
}

void STDMETHODCALLTYPE ProxyContext::RSGetViewports(UINT* pNumViewports, D3D11_VIEWPORT* pViewports) {
    if (!pNumViewports) {
        return;
    }
    if (m_activeShadowScale > 1) {
        if (!pViewports) {
            *pNumViewports = m_numViewports;
            return;
        }
        UINT n = (*pNumViewports < m_numViewports) ? *pNumViewports : m_numViewports;
        for (UINT i = 0; i < n; ++i) {
            pViewports[i] = m_rawViewports[i];
        }
        *pNumViewports = n;
        return;
    }
    m_real->RSGetViewports(pNumViewports, pViewports);
}

void STDMETHODCALLTYPE ProxyContext::RSGetScissorRects(UINT* pNumRects, D3D11_RECT* pRects) {
    if (!pNumRects) {
        return;
    }
    if (m_activeShadowScale > 1) {
        if (!pRects) {
            *pNumRects = m_numScissors;
            return;
        }
        UINT n = (*pNumRects < m_numScissors) ? *pNumRects : m_numScissors;
        for (UINT i = 0; i < n; ++i) {
            pRects[i] = m_rawScissors[i];
        }
        *pNumRects = n;
        return;
    }
    m_real->RSGetScissorRects(pNumRects, pRects);
}

void STDMETHODCALLTYPE ProxyContext::HSGetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView** ppShaderResourceViews) {
    m_real->HSGetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::HSGetShader(
    ID3D11HullShader** ppHullShader, ID3D11ClassInstance** ppClassInstances, UINT* pNumClassInstances) {
    m_real->HSGetShader(ppHullShader, ppClassInstances, pNumClassInstances);
}

void STDMETHODCALLTYPE ProxyContext::HSGetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState** ppSamplers) {
    m_real->HSGetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::HSGetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer** ppConstantBuffers) {
    m_real->HSGetConstantBuffers(StartSlot, NumBuffers, ppConstantBuffers);
}

void STDMETHODCALLTYPE ProxyContext::DSGetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView** ppShaderResourceViews) {
    m_real->DSGetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::DSGetShader(
    ID3D11DomainShader** ppDomainShader, ID3D11ClassInstance** ppClassInstances, UINT* pNumClassInstances) {
    m_real->DSGetShader(ppDomainShader, ppClassInstances, pNumClassInstances);
}

void STDMETHODCALLTYPE ProxyContext::DSGetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState** ppSamplers) {
    m_real->DSGetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::DSGetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer** ppConstantBuffers) {
    m_real->DSGetConstantBuffers(StartSlot, NumBuffers, ppConstantBuffers);
}

void STDMETHODCALLTYPE ProxyContext::CSGetShaderResources(
    UINT StartSlot, UINT NumViews, ID3D11ShaderResourceView** ppShaderResourceViews) {
    m_real->CSGetShaderResources(StartSlot, NumViews, ppShaderResourceViews);
}

void STDMETHODCALLTYPE ProxyContext::CSGetUnorderedAccessViews(
    UINT StartSlot, UINT NumUAVs, ID3D11UnorderedAccessView** ppUnorderedAccessViews) {
    m_real->CSGetUnorderedAccessViews(StartSlot, NumUAVs, ppUnorderedAccessViews);
}

void STDMETHODCALLTYPE ProxyContext::CSGetShader(
    ID3D11ComputeShader** ppComputeShader, ID3D11ClassInstance** ppClassInstances, UINT* pNumClassInstances) {
    m_real->CSGetShader(ppComputeShader, ppClassInstances, pNumClassInstances);
}

void STDMETHODCALLTYPE ProxyContext::CSGetSamplers(
    UINT StartSlot, UINT NumSamplers, ID3D11SamplerState** ppSamplers) {
    m_real->CSGetSamplers(StartSlot, NumSamplers, ppSamplers);
}

void STDMETHODCALLTYPE ProxyContext::CSGetConstantBuffers(
    UINT StartSlot, UINT NumBuffers, ID3D11Buffer** ppConstantBuffers) {
    m_real->CSGetConstantBuffers(StartSlot, NumBuffers, ppConstantBuffers);
}

void STDMETHODCALLTYPE ProxyContext::ClearState() {
    ResetTrackedState();
    m_real->ClearState();
}

void STDMETHODCALLTYPE ProxyContext::Flush() {
    m_real->Flush();
}

D3D11_DEVICE_CONTEXT_TYPE STDMETHODCALLTYPE ProxyContext::GetType() {
    return m_real->GetType();
}

UINT STDMETHODCALLTYPE ProxyContext::GetContextFlags() {
    return m_real->GetContextFlags();
}

HRESULT STDMETHODCALLTYPE ProxyContext::FinishCommandList(
    WINBOOL RestoreDeferredContextState, ID3D11CommandList** ppCommandList) {
    HRESULT hr = m_real->FinishCommandList(RestoreDeferredContextState, ppCommandList);
    if (SUCCEEDED(hr) && !RestoreDeferredContextState) {
        ResetTrackedState();
    }
    return hr;
}

// ============================================================================
// Device wrapping helper
// ============================================================================

void ApplyFrameLatencyOnly(ID3D11Device* realDevice) {
    const ProxyConfig& cfg = GetProxyConfig();
    if (!realDevice || cfg.maxFrameLatency == 0) {
        return;
    }
    IDXGIDevice1* dxgi1 = nullptr;
    if (SUCCEEDED(realDevice->QueryInterface(kIID_IDXGIDevice1, reinterpret_cast<void**>(&dxgi1))) && dxgi1) {
        HRESULT hr = dxgi1->SetMaximumFrameLatency(cfg.maxFrameLatency);
        ProxyLog(1, "Proxy disabled; DXGI SetMaximumFrameLatency(%u) -> 0x%08lX (latency only, device not wrapped)",
                 cfg.maxFrameLatency, static_cast<unsigned long>(hr));
        dxgi1->Release();
    }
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
