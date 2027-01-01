#include "sniper_focus.h"

#include "config.h"
#include "shader_override.h"
#include "generated_manifest.h"
#include "tank_probe_dxbc.h"

#include <math.h>
#include <string.h>

namespace sniper_focus {
static float FadeBetween(float value, float start, float end);
namespace {


// Zoomed views only: horizontal half-angle under ~22 degrees (arcade is ~43, sniper 2x ~12).
constexpr float kMaxZoomTan = 0.40f;
// The moderate-zoom captures have tan = 0.422. Preserve the normal arcade fit at
// 0.62 and above, with a continuous transition for close vehicle receivers.
constexpr float kFocusMaxTan = 0.62f;
// Split balance anchor: closer ground is rarely in a zoomed view and still gets covered.
constexpr float kBalanceStart = 10.0f;
// The sharp tile has twice the texels per side of the other two (2048 vs 1024 logical).
constexpr float kSharpTileRatio = 2.0f;

// Screen-matched band: half its depth per half screen width at the focus depth. 2.1 makes the
// band's sphere about 2.4 x the half width, one shadow texel per screen pixel at 2560 px across.
// 60% of it lies behind the focus, where the coarse far tile takes over, and mid and far overlap
// the band by 15% of its half depth so the cascade blend happens inside it (frames 16278, 22623:
// 8.8 mm band, 177 mm behind). Widely separated layers use the other two tiles.
constexpr float kBandDepthPerWidth = 2.1f;
constexpr float kMinBandHalf = 6.0f;
constexpr float kBandBehind = 0.6f;
constexpr float kTileOverlap = 0.15f;
constexpr float kMaxBandGrowth = 2.0f;
constexpr float kEdgeMargin = 1.1f;      // past the percentiles: edge content stays out of the blend
constexpr int kBins = 256;               // retain ~3.3% bins over the extended tank depth range
constexpr float kUnknownTan = 0.2f;      // band sizing before the first zoomed fit
// Scene picks: the central part of the view, 20th-80th percentile, needing 30% usable depth.
constexpr float kSceneSigma = 0.25f;     // of the half view, ~the central quarter
constexpr float kSceneLow = 0.2f;
constexpr float kSceneHigh = 0.8f;
constexpr float kMinCoverage = 0.3f;
// Tank picks: any tank in view (G-buffer material ID 5 in tank_probe.hlsl). An occupied cell
// needs several tank pixels, and all screen positions have the same weight.
constexpr float kTankCellShare = 0.045f;
constexpr float kMinTankCells = 0.5f;    // tank share summed over cells: half a cell of tank
constexpr float kTankLow = 0.1f;
constexpr float kTankHigh = 0.9f;
constexpr ULONGLONG kTankHoldMs = 220;  // after the last tank leaves the view
constexpr ULONGLONG kZoomGoneMs = 250;
// Zoom-only casters fade over the same time as the focus settles after a zoom-in.
constexpr float kZoomFadeMs = 350.0f;
constexpr float kCameraNear = 0.25f;
constexpr float kMinFocus = kCameraNear;
constexpr float kMinSceneFocus = 15.0f;
constexpr float kMaxFocus = 1200.0f;
constexpr float kCloseVehicleDepth = 35.0f;
constexpr float kSplitKeepDepth = 42.0f;  // an existing split lasts until its front vehicle is here
// Focus pull: refocus once a band end at least this far off (log ratio, ~15%) holds this long,
// then glide there with this time constant. Without readings, hold the last band this long.
constexpr float kRefocusLog = 0.15f;
constexpr ULONGLONG kRefocusHoldMs = 90;
constexpr float kGlideSeconds = 0.20f;
constexpr ULONGLONG kForgetMs = 3000;

// Wide views of a close vehicle. At 2560 px a near tile that ends at E has 0.48 E / z screen pixels
// per texel at depth z, so 5 x the depth where the vehicle starts is about 2.4 pixels there.
constexpr float kWideReach = 5.0f;
constexpr float kMinWideEnd = 5.0f;       // ground around the vehicle stays out of the middle tile
constexpr float kMaxWideVehicle = 40.0f;  // the engine ends its near tile at 20 m, inside the arcade camera's range
constexpr float kWideShrink = 0.75f;      // refit when this much shorter
constexpr ULONGLONG kWideShrinkMs = 300;
constexpr float kSteadyGuard = 0.08f;     // of the range, added on each side of a held one
constexpr float kSteadyMaxGrowth = 1.35f;

// The cascade loop passes per-cascade records at this + 0xA8 + 36 * i (arg 9) and the light
// direction at this + 0xAE0 (arg 6); the stable fit keeps rbp, so the hook stub hands it over.
// Arg 7 is the sunward pull-back (500 m), read only after the first corner call.
constexpr uint32_t kFrameArg6 = 0x138;
constexpr uint32_t kFrameArg7 = 0x140;
constexpr uint32_t kFrameArg9 = 0x150;
constexpr float kMaxPullBack = 4000.0f;
constexpr float kExtensionStep = 25.0f;
constexpr intptr_t kRecordsFromLightDir = 0xAE0 - 0xA8;
constexpr intptr_t kRecordStride = 36;

using CornerFn = void (*)(float* corners, const float* matrix);
CornerFn g_corners = nullptr;

// The render thread publishes a complete layout; cascade jobs must never read a
// new primary endpoint paired with an old foreground endpoint.
struct PublishedFocus {
    float nearDepth = 0.0f;
    float farDepth = 0.0f;
    float middleFar = 0.0f;
    bool vehicle = false;
    float wideEnd = 0.0f;
};
SRWLOCK g_focusLock = SRWLOCK_INIT;
PublishedFocus g_focus;
void PublishFocus(const PublishedFocus& focus) {
    AcquireSRWLockExclusive(&g_focusLock);
    g_focus = focus;
    ReleaseSRWLockExclusive(&g_focusLock);
}
volatile LONG g_tanBits = 0;       // last perspective tan, written by the sharp tile's fit
volatile LONG64 g_zoomTick = 0;       // last zoomed fit of the sharp tile (ms)
volatile LONG64 g_focusTick = 0;      // last perspective view, at any zoom
volatile LONG g_stockNearBits = 0; // where the engine ended the near tile
volatile LONG g_loggedFocus = 0;
volatile LONG g_zoomFadeBits = 0;  // eased ZoomFade(), written by the render thread
float g_zoomFadeLinear = 0.0f;      // render thread only
ULONGLONG g_zoomFadeMs = 0;
volatile LONG g_loggedReach = 0;
volatile LONG g_loggedTank = 0;

// The stable fit asks for the corners twice per cascade (sphere, then ortho extents) on one
// thread; engine jobs fit cascades on several threads at once.
struct Pending {
    bool active;
    float from;
    float to;
    float lateralScale;
};
thread_local Pending t_pending = {false, 0.0f, 0.0f, 1.0f};

struct Vec3 {
    float x, y, z;
};
Vec3 Load(const float* c, int i) { return {c[3 * i], c[3 * i + 1], c[3 * i + 2]}; }
Vec3 Sub(Vec3 a, Vec3 b) { return {a.x - b.x, a.y - b.y, a.z - b.z}; }
Vec3 Add(Vec3 a, Vec3 b) { return {a.x + b.x, a.y + b.y, a.z + b.z}; }
Vec3 Mul(Vec3 a, float s) { return {a.x * s, a.y * s, a.z * s}; }
float Dot(Vec3 a, Vec3 b) { return a.x * b.x + a.y * b.y + a.z * b.z; }
float Len(Vec3 a) { return sqrtf(Dot(a, a)); }

Vec3 QuadCentre(const float* c, int base) {
    Vec3 s = {0.0f, 0.0f, 0.0f};
    for (int i = 0; i < 4; ++i) {
        s = Add(s, Load(c, base + i));
    }
    return Mul(s, 0.25f);
}

struct Frustum {
    Vec3 apex;
    Vec3 dir;
    SliceInfo slice;
};

bool FrustumOf(const float* corners, Frustum* out) {
    // Quads: indices 0-3 and 4-7 (bit 2). Within a quad, bit 0 flips x.
    const float widthA = Len(Sub(Load(corners, 0), Load(corners, 1)));
    const float widthB = Len(Sub(Load(corners, 4), Load(corners, 5)));
    const bool aNear = widthA < widthB;
    const float wn = aNear ? widthA : widthB;
    const float wf = aNear ? widthB : widthA;
    const Vec3 nearC = QuadCentre(corners, aNear ? 0 : 4);
    const Vec3 farC = QuadCentre(corners, aNear ? 4 : 0);
    const float length = Len(Sub(farC, nearC));
    if (!(wf - wn > 1e-5f) || !(length > 1e-3f)) {
        return false;  // not a perspective slice
    }
    out->slice.nearDist = length * wn / (wf - wn);
    out->slice.farDist = out->slice.nearDist + length;
    // During replay startup nearly parallel planes can reconstruct an apex
    // millions of metres away. Keep the engine fit outside our usable range.
    if (!(out->slice.farDist <= kMaxPullBack)) {
        return false;
    }
    out->slice.tanHalf = 0.5f * wf / out->slice.farDist;
    out->dir = Mul(Sub(farC, nearC), 1.0f / length);
    out->apex = Sub(nearC, Mul(out->dir, out->slice.nearDist));
    return true;
}

int CascadeIndex(const uint8_t* frame) {
    uintptr_t lightDir = 0;
    uintptr_t record = 0;
    memcpy(&lightDir, frame + kFrameArg6, sizeof(lightDir));
    memcpy(&record, frame + kFrameArg9, sizeof(record));
    const intptr_t offset = static_cast<intptr_t>(record - lightDir) + kRecordsFromLightDir;
    if (offset < 0 || offset % kRecordStride != 0 || offset / kRecordStride > 2) {
        return -1;
    }
    return static_cast<int>(offset / kRecordStride);
}

float LoadFloat(const volatile LONG& bits) {
    const LONG v = bits;
    float f = 0.0f;
    memcpy(&f, &v, sizeof(f));
    return f;
}

void StoreFloat(volatile LONG& bits, float f) {
    LONG v = 0;
    memcpy(&v, &f, sizeof(v));
    InterlockedExchange(&bits, v);
}

void ExtendPullBack(const float* corners, uint8_t* frame) {
    const float extra = SunwardExtension(corners);
    if (!(extra > 0.0f)) {
        return;
    }
    float pullBack = 0.0f;
    memcpy(&pullBack, frame + kFrameArg7, sizeof(pullBack));
    if (!(pullBack >= 0.0f && pullBack < kMaxPullBack)) {
        return;
    }
    pullBack = fminf(pullBack + extra, kMaxPullBack);
    memcpy(frame + kFrameArg7, &pullBack, sizeof(pullBack));
    if (InterlockedCompareExchange(&g_loggedReach, 1, 0) == 0) {
        ProxyLog(1, "Shadow cascades: sunward pull-back extended (+%.0f m)", static_cast<double>(extra));
    }
}

void SphereCornerHook(float* corners, const float* matrix, uint8_t* frame) {
    g_corners(corners, matrix);
    t_pending.active = false;
    Frustum f;
    const int index = CascadeIndex(frame);
    if (index < 0 || !FrustumOf(corners, &f)) {
        return;
    }
    if (index == 0) {
        const LONG64 now = static_cast<LONG64>(GetTickCount64());
        if (f.slice.tanHalf < kMaxZoomTan) {
            InterlockedExchange64(&g_zoomTick, now);
        }
        InterlockedExchange64(&g_focusTick, now);
        StoreFloat(g_tanBits, f.slice.tanHalf);
        StoreFloat(g_stockNearBits, f.slice.farDist);
    }
    AcquireSRWLockShared(&g_focusLock);
    const PublishedFocus focus = g_focus;
    ReleaseSRWLockShared(&g_focusLock);
    const float shadowDistance = GetProxyConfig().dynamicShadowDistance;
    float stockFrom = f.slice.nearDist;
    float stockTo = f.slice.farDist;
    WideSlice(index, focus.wideEnd, shadowDistance, &stockFrom, &stockTo);
    float from = stockFrom;
    float to = stockTo;
    // Keep peripheral fittings out of the box blend and include a small guard
    // for the two-frame-old probe. Both sphere and extent fits use the same rays.
    const bool vehicleTile = focus.vehicle && (index == 0 || (index == 1 && focus.middleFar < kCloseVehicleDepth));
    const float lateralScale = vehicleTile ?
        1.0f + 0.10f * (1.0f - FadeBetween(f.slice.tanHalf, 0.45f, kFocusMaxTan)) : 1.0f;
    const bool sniper = SniperSlice(index, f.slice.tanHalf, stockFrom, stockTo, shadowDistance,
                                    focus.nearDepth, focus.farDepth, &from, &to, focus.middleFar, focus.vehicle);
    if (!sniper) {
        from = stockFrom;
        to = stockTo;
    }
    if ((sniper || from != f.slice.nearDist || to != f.slice.farDist) && Reslice(corners, from, to, lateralScale)) {
        t_pending = {true, from, to, lateralScale};
        if (sniper && index == 0 && focus.farDepth > 0.0f && InterlockedCompareExchange(&g_loggedFocus, 1, 0) == 0) {
            ProxyLog(1, "Sniper focus band active: %.1f-%.1f m (tan %.3f)", static_cast<double>(from),
                     static_cast<double>(to), static_cast<double>(f.slice.tanHalf));
        }
    }
    ExtendPullBack(corners, frame);
}

void ExtentCornerHook(float* corners, const float* matrix, uint8_t*) {
    g_corners(corners, matrix);
    if (t_pending.active) {
        t_pending.active = false;
        Reslice(corners, t_pending.from, t_pending.to, t_pending.lateralScale);
    }
}

// rel32 jumps need a stub within 2 GB of the call site.
uint8_t* AllocateNear(uint8_t* target, SIZE_T size) {
    SYSTEM_INFO si;
    GetSystemInfo(&si);
    const uintptr_t gran = si.dwAllocationGranularity;
    const uintptr_t origin = reinterpret_cast<uintptr_t>(target);
    const uintptr_t lo = origin > 0x7FF00000u ? origin - 0x7FF00000u : gran;
    const uintptr_t hi = origin + 0x7FF00000u;
    for (uintptr_t addr = (lo + gran - 1) & ~(gran - 1); addr < hi;) {
        MEMORY_BASIC_INFORMATION mbi;
        if (!VirtualQuery(reinterpret_cast<void*>(addr), &mbi, sizeof(mbi))) {
            break;
        }
        const uintptr_t regionEnd = reinterpret_cast<uintptr_t>(mbi.BaseAddress) + mbi.RegionSize;
        if (mbi.State == MEM_FREE && regionEnd - addr >= size) {
            void* p = VirtualAlloc(reinterpret_cast<void*>(addr), size, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE);
            if (p) {
                return static_cast<uint8_t*>(p);
            }
        }
        addr = (regionEnd + gran - 1) & ~(gran - 1);
    }
    return nullptr;
}

using HookFn = void (*)(float*, const float*, uint8_t*);

// The stub passes the stable fit's frame pointer as the third argument:
// mov r8, rbp; jmp [rip+0]; dq hook.
bool Redirect(uint8_t* call, uint8_t* fn, uint8_t* stub, HookFn hook) {
    int32_t rel = 0;
    memcpy(&rel, call + 1, sizeof(rel));
    if (call[0] != 0xE8 || call + 5 + rel != fn) {
        return false;
    }
    static const uint8_t kStub[9] = {0x49, 0x89, 0xE8, 0xFF, 0x25, 0x00, 0x00, 0x00, 0x00};
    const uint64_t target = reinterpret_cast<uint64_t>(hook);
    memcpy(stub, kStub, sizeof(kStub));
    memcpy(stub + sizeof(kStub), &target, sizeof(target));
    return true;
}

}  // namespace

bool DescribeSlice(const float corners[24], SliceInfo* out) {
    Frustum f;
    if (!FrustumOf(corners, &f)) {
        return false;
    }
    *out = f.slice;
    return true;
}

bool Reslice(float corners[24], float nearDepth, float farDepth, float lateralScale) {
    Frustum f;
    if (!FrustumOf(corners, &f) || !(nearDepth > 0.0f) || !(farDepth > nearDepth)) {
        return false;
    }
    float moved[24];
    for (int i = 0; i < 8; ++i) {
        const Vec3 ray = Sub(Load(corners, i), f.apex);
        const float depth = Dot(ray, f.dir);
        if (!(depth > 1e-4f)) {
            return false;
        }
        // Each corner keeps its own ray; only its depth moves to the new near or far plane.
        const bool onNear = depth < 0.5f * (f.slice.nearDist + f.slice.farDist);
        const Vec3 p = Add(f.apex, Mul(ray, (onNear ? nearDepth : farDepth) / depth));
        moved[3 * i + 0] = p.x;
        moved[3 * i + 1] = p.y;
        moved[3 * i + 2] = p.z;
    }
    for (int base = 0; lateralScale != 1.0f && base < 8; base += 4) {
        const Vec3 centre = QuadCentre(moved, base);
        for (int i = base; i < base + 4; ++i) {
            const Vec3 padded = Add(centre, Mul(Sub(Load(moved, i), centre), lateralScale));
            moved[3 * i] = padded.x;
            moved[3 * i + 1] = padded.y;
            moved[3 * i + 2] = padded.z;
        }
    }
    memcpy(corners, moved, sizeof(moved));
    return true;
}

float SunwardExtension(const float corners[24]) {
    Frustum f;
    if (!FrustumOf(corners, &f)) {
        return 0.0f;
    }
    Vec3 centre = {0.0f, 0.0f, 0.0f};
    for (int i = 0; i < 8; ++i) {
        centre = Add(centre, Load(corners, i));
    }
    centre = Mul(centre, 0.125f);
    // Light view z grows away from the sun. The fit puts the near plane 515 m sunward of the
    // sphere's centre (frames 33900-34926).
    const float beyond = centre.z - f.apex.z;
    return beyond > 0.0f ? ceilf(beyond / kExtensionStep) * kExtensionStep : 0.0f;
}

static float FadeBetween(float value, float start, float end) {
    const float t = fminf(1.0f, fmaxf(0.0f, (value - start) / (end - start)));
    return t * t * (3.0f - 2.0f * t);
}

float MiddleEnd(float bandNear, float bandFar, float foregroundFar, float shadowDistance, float tanHalf) {
    if (foregroundFar > 0.0f) {
        return fminf(foregroundFar, shadowDistance - 1.0f);
    }
    // A close primary band leaves the middle tile available for ordinary scene
    // detail beyond the vehicle. Retaining this coverage avoids moving the coarse
    // far tile up to the tank when there is no separate target.
    const float reserve = shadowDistance * 0.25f;
    const float moderateEnd = fminf(reserve, sqrtf(shadowDistance * fmaxf(bandFar, 1.0f)) * 1.25f);
    const float nearBandEnd = reserve + FadeBetween(tanHalf, 0.25f, 0.40f) * (moderateEnd - reserve);
    const float overlap = kTileOverlap * 0.5f * (bandFar - bandNear);
    const float closeReserve = 1.0f - FadeBetween(bandFar, 25.0f, 60.0f);
    return fminf(shadowDistance - 1.0f, fmaxf(bandNear + overlap, nearBandEnd * closeReserve));
}

float HandoverEnd(float middleEnd, float foregroundFar, float pickNear, float smoothNear) {
    const bool gliding = foregroundFar <= 0.0f && smoothNear > pickNear + 1.0f;
    return gliding && middleEnd > 0.0f ? fmaxf(middleEnd, kSplitKeepDepth + 6.0f) : middleEnd;
}

void WideSlice(int index, float wideEnd, float shadowDistance, float* nearDist, float* farDist) {
    if (!(wideEnd > kCameraNear)) {
        return;
    }
    // A little past the engine's end is not worth a change.
    if (index < 2) {
        const float stockEnd = index == 0 ? *farDist : *nearDist;
        if (wideEnd > stockEnd && wideEnd <= 1.15f * stockEnd) {
            wideEnd = stockEnd;
        }
    }
    // The middle tile ends where its start and the far tile's start are about equally coarse.
    const float middleEnd = 1.1f * sqrtf(wideEnd * shadowDistance);
    if (index == 0) {
        *farDist = fmaxf(wideEnd, *nearDist + 1.0f);
    } else if (index == 1) {
        *nearDist = 0.85f * wideEnd;
        *farDist = fminf(*farDist, middleEnd);
    } else if (index == 2) {
        *nearDist = fminf(*nearDist, 0.9f * middleEnd);
    }
}

bool SniperSlice(int index, float tanHalf, float nearDist, float engineFar, float shadowDistance,
                 float bandNear, float bandFar, float* from, float* to,
                 float middleFar, bool vehicle) {
    if (!(tanHalf > 0.0f && tanHalf < kFocusMaxTan) || index < 0 || index > 2 ||
        !(shadowDistance > 4.0f * kBalanceStart)) {
        return false;
    }
    const float target = shadowDistance / kBalanceStart;
    // Full strength over the whole zoomed range: a partly faded band pulls the sharp tile off a
    // distant target and drops it onto the far tile.
    const float narrowWeight = 1.0f - FadeBetween(tanHalf, kMaxZoomTan, 0.50f);
    float weight = narrowWeight;
    if (bandNear > 0.0f && bandFar > bandNear && bandNear < shadowDistance - 1.0f) {
        const float bandTo = fminf(bandFar, shadowDistance);
        const float midTo = fmaxf(kCameraNear + 1.0f, fminf(shadowDistance - 1.0f,
            middleFar > 0.0f ? middleFar : MiddleEnd(bandNear, bandTo, 0.0f, shadowDistance, tanHalf)));
        const float close = vehicle ? 1.0f - FadeBetween(fminf(bandTo, midTo), 25.0f, 45.0f) : 0.0f;
        const float wideWeight = 1.0f - FadeBetween(tanHalf, 0.45f, kFocusMaxTan);
        weight += close * (wideWeight - weight);
        // The middle tile covers the camera when the sharp tile moves off it.
        // Move the sharp tile back to the camera before interpolating to the
        // engine's ordered splits, so there is no uncovered near plane.
        const float placement = 1.0f - FadeBetween(tanHalf, 0.25f, 0.32f);
        const float bandFrom = kCameraNear + placement * (fmaxf(kCameraNear, bandNear) - kCameraNear);
        const float midOverlap = fmaxf(1.0f, 0.075f * midTo);
        if (index == 0) {
            *from = bandFrom;
            *to = bandTo;
        } else if (index == 1) {
            *from = kCameraNear;
            *to = midTo;
        } else {
            // The broad tile also covers the gap between independent vehicle layers.
            // If the sharp band overlaps the middle, the union extends coverage
            // and the far tile can retain the tighter original distant fit.
            const float bridge = placement * FadeBetween(midTo - bandFrom, 0.0f,
                fmaxf(0.5f, 0.075f * (bandTo - bandFrom)));
            const float extension = bridge * fmaxf(0.0f, bandTo - midTo);
            const float sharpOverlap = fmaxf(1.0f, 0.075f * (bandTo - bandFrom));
            const float overlap = midOverlap + FadeBetween(extension, 0.0f, midOverlap) * (sharpOverlap - midOverlap);
            const float farStart = midTo + extension - overlap;
            *from = fmaxf(kCameraNear, fminf(farStart, engineFar - 1.0f));
            *to = engineFar;
        }
        if (!(weight > 0.0f)) return false;
        *from = nearDist + weight * (*from - nearDist);
        *to = engineFar + weight * (*to - engineFar);
        return *to > *from;
    }
    if (!(weight > 0.0f)) return false;
    // No focus: even texels per screen pixel. Each cascade's sphere is about as wide as its slice
    // is long, so with ratios x = end / start, (x - 1) / tile size must match: the mid and far
    // tiles share x, the sharp one gets 2x - 1. Solve start * (2x - 1) * x^2 = shadow distance.
    float lo = 1.0f;
    float hi = 64.0f;
    for (int i = 0; i < 40; ++i) {
        const float x = 0.5f * (lo + hi);
        if ((kSharpTileRatio * (x - 1.0f) + 1.0f) * x * x < target) {
            lo = x;
        } else {
            hi = x;
        }
    }
    const float x = 0.5f * (lo + hi);
    const float nearEnd = kBalanceStart * (kSharpTileRatio * (x - 1.0f) + 1.0f);
    const float midEnd = nearEnd * x;
    *from = index == 0 ? nearDist : (index == 1 ? nearEnd : midEnd);
    *to = index == 0 ? nearEnd : (index == 1 ? midEnd : engineFar);  // the far tile keeps the engine's far plane
    *from = nearDist + weight * (*from - nearDist);
    *to = engineFar + weight * (*to - engineFar);
    return *to > *from;
}

namespace {

// Band from a log-depth histogram: [low, high] percentiles with margin, at least the screen-matched
// band around the weighted median, at most kMaxBandGrowth times its log depth.
void BandFromHistogram(const float* hist, float weight, float tanHalf, float low, float high,
                       float* bandNear, float* bandFar) {
    const float logMin = logf(kMinFocus);
    const float logSpan = logf(kMaxFocus) - logMin;
    auto binDepth = [&](float b) { return expf(logMin + logSpan * b / kBins); };
    auto percentile = [&](float q) {
        float acc = 0.0f;
        for (int b = 0; b < kBins; ++b) {
            if (acc + hist[b] >= q * weight && hist[b] > 0.0f) {
                return binDepth(static_cast<float>(b) + (q * weight - acc) / hist[b]);
            }
            acc += hist[b];
        }
        return binDepth(static_cast<float>(kBins));
    };
    const float tan = tanHalf > 0.0f ? tanHalf : kUnknownTan;
    const float median = percentile(0.5f);
    const float half = fmaxf(kMinBandHalf, kBandDepthPerWidth * median * tan);
    const float stdNear = fmaxf(kCameraNear, median - 2.0f * half * (1.0f - kBandBehind));
    const float stdFar = median + 2.0f * half * kBandBehind;
    float lo = fminf(stdNear, percentile(low) / kEdgeMargin);
    float hi = fmaxf(stdFar, percentile(high) * kEdgeMargin);
    const float maxLog = kMaxBandGrowth * logf(stdFar / stdNear);
    if (logf(hi / lo) > maxLog) {
        // Too deep to stay sharp: keep the window of that depth holding the most weight.
        const int span = static_cast<int>(maxLog / logSpan * kBins) > 0 ? static_cast<int>(maxLog / logSpan * kBins) : 1;
        float best = -1.0f;
        int bestStart = 0;
        float run = 0.0f;
        for (int b = 0; b < kBins; ++b) {
            run += hist[b];
            if (b >= span) {
                run -= hist[b - span];
            }
            if (b >= span - 1 && run > best) {
                best = run;
                bestStart = b - span + 1;
            }
        }
        lo = binDepth(static_cast<float>(bestStart));
        hi = lo * expf(maxLog);
    }
    *bandNear = lo;
    *bandFar = hi;
}

// Bin edges of the log-depth histogram, computed once: PickWideEnd walks them many times per readback.
const struct VehicleBinDepths {
    float depth[kBins + 1];
    VehicleBinDepths() {
        for (int bin = 0; bin <= kBins; ++bin) {
            depth[bin] = expf(logf(kMinFocus) + (logf(kMaxFocus) - logf(kMinFocus)) * bin / kBins);
        }
    }
} kVehicleBins;

float VehicleBinDepth(int bin) {
    return kVehicleBins.depth[bin];
}

float VehicleMargin(float depth, float span) {
    // Cover thin fittings, the surface behind them and nearby ground contact,
    // including motion during the two-frame probe readback.
    // A wide band already absorbs depth motion. Give narrow targets the larger
    // relative guard without excessively widening a shared multi-vehicle band.
    const float wide = fminf(1.0f, fmaxf(0.0f, (span - 8.0f) / 17.0f));
    return fmaxf(0.8f, depth * (0.03f - 0.015f * wide)) + 0.05f * span;
}

// The end of a near tile that holds the nearest vehicles, the engine's own end when that suits them.
float PickWideEnd(const float* hist, float stockNearEnd) {
    if (!(stockNearEnd > kCameraNear)) {
        return 0.0f;
    }
    auto weightTo = [hist](float depth) {
        float weight = 0.0f;
        for (int bin = 0; bin < kBins && VehicleBinDepth(bin + 1) <= depth; ++bin) {
            weight += hist[bin];
        }
        return weight;
    };
    // Where the bin that reaches this share of the weight starts.
    auto depthOf = [hist](float share, float weight) {
        float acc = 0.0f;
        for (int bin = 0; bin < kBins; ++bin) {
            acc += hist[bin];
            if (acc >= share * weight) {
                return VehicleBinDepth(bin);
            }
        }
        return 0.0f;
    };
    float weight = weightTo(stockNearEnd);
    if (weight < kMinTankCells) {
        weight = weightTo(kMaxWideVehicle);
        if (weight < kMinTankCells) {
            return 0.0f;
        }
    }
    const float start = depthOf(0.10f, weight);
    // One vehicle across or just past the engine's split stays whole in the near tile.
    const float reach = fmaxf(stockNearEnd, fminf(kMaxWideVehicle, 1.6f * start + 4.0f));
    const float back = VehicleBinDepth(1) / VehicleBinDepth(0) * depthOf(0.97f, weightTo(reach));
    return fmaxf(fminf(stockNearEnd, fmaxf(kMinWideEnd, kWideReach * start)), 1.1f * back + 0.5f);
}

constexpr float kExposedShare = 0.5f;  // refit once this much of the vehicle margin is used up

void VehicleBand(const float* hist, float weight, float tanHalf, bool wasSplit, float* bandNear,
                 float* bandFar, float* foregroundFar) {
    // Hysteresis: an existing split survives looser limits than a new one needs, so a vehicle
    // moving around one of them does not swap tiles.
    const float maxFront = wasSplit ? kSplitKeepDepth : kCloseVehicleDepth;
    const float minGap = wasSplit ? 8.0f : 12.0f;
    const float minCells = wasSplit ? 0.25f : 0.5f;
    constexpr float minSupport = 0.12f;  // retain thin peripheral fittings and small vehicle silhouettes
    int first = -1;
    int last = -1;
    int split = -1;
    int targetStart = -1;
    float bestRatio = wasSplit ? 1.6f : 2.0f;
    float cumulative = 0.0f;
    for (int bin = 0; bin < kBins; ++bin) {
        if (hist[bin] >= minSupport) {
            if (first < 0) first = bin;
            if (last >= 0) {
                const float front = VehicleBinDepth(last + 1);
                const float back = VehicleBinDepth(bin);
                const float ratio = back / front;
                // Split only a genuinely separated foreground layer. A single tank
                // or adjacent vehicles (including at the screen edges) share a band.
                if (front < maxFront && back - front > minGap && ratio > bestRatio &&
                    cumulative >= minCells && weight - cumulative >= minCells) {
                    bestRatio = ratio;
                    split = last;
                    targetStart = bin;
                }
            }
            last = bin;
        }
        cumulative += hist[bin];
    }
    if (first < 0) {
        BandFromHistogram(hist, weight, tanHalf, kTankLow, kTankHigh, bandNear, bandFar);
        return;
    }
    if (split >= 0) {
        const float front = VehicleBinDepth(split + 1);
        *foregroundFar = front + VehicleMargin(front, front);
        first = targetStart;
    }
    const float lo = VehicleBinDepth(first);
    const float hi = VehicleBinDepth(last + 1);
    // There may be many far-separated vehicles in a battlefield view. Bound the
    // target band's growth in that case; the other tiles retain full coverage.
    if (hi / lo > 2.0f && hi - lo > 60.0f) {
        float targetHist[kBins] = {};
        float targetWeight = 0.0f;
        for (int bin = first; bin <= last; ++bin) {
            targetHist[bin] = hist[bin];
            targetWeight += hist[bin];
        }
        BandFromHistogram(targetHist, targetWeight, tanHalf, kTankLow, kTankHigh, bandNear, bandFar);
        return;
    }
    const float margin = VehicleMargin(hi, hi - lo);
    *bandNear = fmaxf(kCameraNear, lo - margin);
    *bandFar = hi + margin;
}

int BinOf(float depth, float logMin, float invLogSpan) {
    // All callers pass positive normal floats. Split off the exponent and
    // use log(m) = 2 atanh((m-1)/(m+1)), with 1 <= m < 2. The remainder
    // after x^7 is below 0.00042 bins. Resolve boundary cases with logf.
    uint32_t bits;
    memcpy(&bits, &depth, sizeof(bits));
    const int exponent = static_cast<int>(bits >> 23) - 127;
    bits = (bits & 0x7fffffu) | 0x3f800000u;
    float m;
    memcpy(&m, &bits, sizeof(m));
    const float x = (m - 1.0f) / (m + 1.0f);
    const float q = x * x;
    const float ln = exponent * 0.69314718056f +
        2.0f * x * (1.0f + q * (1.0f/3 + q * (1.0f/5 + q * (1.0f/7))));
    const float pos = (ln - logMin) * invLogSpan;
    int bin = static_cast<int>(pos);
    if (fabsf(pos - bin - 0.5f) > 0.497f) {
        bin = static_cast<int>((logf(depth) - logMin) * invLogSpan);
    }
    return bin < 0 ? 0 : (bin >= kBins ? kBins - 1 : bin);
}

const struct PickBandConstants {
    float logMin;
    float invLogSpan;
    float gx[AimProbe::kGridW];
    float gy[AimProbe::kGridH];
    float sceneTotal;
    PickBandConstants() {
        logMin = logf(kMinFocus);
        invLogSpan = static_cast<float>(kBins) / (logf(kMaxFocus) - logMin);
        const float cx = 0.5f * static_cast<float>(AimProbe::kGridW - 1);
        const float cy = 0.5f * static_cast<float>(AimProbe::kGridH - 1);
        const float invHalfW = 1.0f / (0.5f * static_cast<float>(AimProbe::kGridW));
        const float invHalfH = 1.0f / (0.5f * static_cast<float>(AimProbe::kGridH));
        const float inv2s2 = 1.0f / (2.0f * kSceneSigma * kSceneSigma);
        for (int x = 0; x < static_cast<int>(AimProbe::kGridW); ++x) {
            const float u = (static_cast<float>(x) - cx) * invHalfW;
            gx[x] = expf(-(u * u) * inv2s2);
        }
        sceneTotal = 0.0f;
        for (int y = 0; y < static_cast<int>(AimProbe::kGridH); ++y) {
            const float v = (static_cast<float>(y) - cy) * invHalfH;
            gy[y] = expf(-(v * v) * inv2s2);
            for (int x = 0; x < static_cast<int>(AimProbe::kGridW); ++x) {
                sceneTotal += gx[x] * gy[y];
            }
        }
    }
} kPickConst;

}  // namespace

bool PickBand(const Cell* cells, int width, int height, float tanHalf, float* bandNear, float* bandFar,
              bool* tankLock, float* foregroundFar, float stockNearEnd, float* wideEnd) {
    const bool wasSplit = *foregroundFar > 0.0f;
    *tankLock = false;
    *foregroundFar = 0.0f;
    if (width <= 0 || height <= 0) {
        return false;
    }
    const float logMin = kPickConst.logMin;
    const float invLogSpan = kPickConst.invLogSpan;
    float tankHist[kBins] = {};
    float tankWeight = 0.0f;
    float tankCells = 0.0f;
    const int total = width * height;
    // Pass 1: scan tank cells only. When tankCells >= kMinTankCells (most battle frames),
    // the scene histogram is unused and skipped completely.
    for (int i = 0; i < total; ++i) {
        const Cell& c = cells[i];
        if (c.tankShare >= kTankCellShare && c.tankDepth >= kMinFocus && c.tankDepth < kMaxFocus) {
            const float w = c.tankShare;
            const int tankBin = BinOf(c.tankDepth, logMin, invLogSpan);
            tankHist[tankBin] += w;
            tankWeight += w;
            tankCells += w;
        }
    }
    if (wideEnd) {
        *wideEnd = tankCells >= (kMinTankCells - 1e-4f) ? PickWideEnd(tankHist, stockNearEnd) : 0.0f;
    }
    if (tankCells >= kMinTankCells) {
        VehicleBand(tankHist, tankWeight, tanHalf, wasSplit, bandNear, bandFar, foregroundFar);
        *tankLock = true;
        return true;
    }

    // Pass 2: scene fallback (only when no live tank has enough coverage).
    float sceneHist[kBins] = {};
    float sceneWeight = 0.0f;
    float occupied = 0.0f;
    float sceneTotal = 0.0f;
    if (width == static_cast<int>(AimProbe::kGridW) && height == static_cast<int>(AimProbe::kGridH)) {
        sceneTotal = kPickConst.sceneTotal;
        for (int y = 0; y < height; ++y) {
            const float gy = kPickConst.gy[y];
            const Cell* row = cells + y * width;
            for (int x = 0; x < width; ++x) {
                const Cell& c = row[x];
                if (c.sceneShare > 0.0f && c.sceneDepth >= kMinSceneFocus && c.sceneDepth < kMaxFocus) {
                    const float g = kPickConst.gx[x] * gy;
                    const float weight = (g + 0.025f) * c.sceneShare;
                    const int bin = BinOf(c.sceneDepth, logMin, invLogSpan);
                    sceneHist[bin] += weight;
                    occupied += weight;
                    sceneWeight += g * c.sceneShare;
                }
            }
        }
    } else {
        const float cx = 0.5f * static_cast<float>(width - 1);
        const float cy = 0.5f * static_cast<float>(height - 1);
        const float invHalfW = 1.0f / (0.5f * static_cast<float>(width));
        const float invHalfH = 1.0f / (0.5f * static_cast<float>(height));
        const float inv2s2 = 1.0f / (2.0f * kSceneSigma * kSceneSigma);
        float gx[AimProbe::kGridW];
        const bool useLut = (width <= static_cast<int>(AimProbe::kGridW));
        if (useLut) {
            for (int x = 0; x < width; ++x) {
                const float u = (static_cast<float>(x) - cx) * invHalfW;
                gx[x] = expf(-(u * u) * inv2s2);
            }
        }
        for (int y = 0; y < height; ++y) {
            const float v = (static_cast<float>(y) - cy) * invHalfH;
            const float v2 = v * v;
            const float gy = expf(-v2 * inv2s2);
            const Cell* row = cells + y * width;
            for (int x = 0; x < width; ++x) {
                const float u = (static_cast<float>(x) - cx) * invHalfW;
                const float r2 = u * u + v2;
                const float g = useLut ? (gx[x] * gy) : expf(-r2 * inv2s2);
                sceneTotal += g;
                const Cell& c = row[x];
                if (c.sceneShare > 0.0f && c.sceneDepth >= kMinSceneFocus && c.sceneDepth < kMaxFocus) {
                    const float weight = (g + 0.025f) * c.sceneShare;
                    const int bin = BinOf(c.sceneDepth, logMin, invLogSpan);
                    sceneHist[bin] += weight;
                    occupied += weight;
                    sceneWeight += g * c.sceneShare;
                }
            }
        }
    }
    if (!(sceneWeight >= kMinCoverage * sceneTotal)) {
        return false;  // mostly sky or out of range
    }
    BandFromHistogram(sceneHist, occupied, tanHalf, kSceneLow, kSceneHigh, bandNear, bandFar);
    return true;
}

void SteadyRange::Update(float wantedFrom, float wantedTo) {
    if (!(wantedTo > wantedFrom)) {
        *this = SteadyRange();
        return;
    }
    const float span = wantedTo - wantedFrom;
    if (from > wantedFrom || to < wantedTo || to - from > kSteadyMaxGrowth * span) {
        from = fmaxf(kCameraNear, wantedFrom - kSteadyGuard * span);
        to = wantedTo + kSteadyGuard * span;
    }
}

void WideEnd::Update(float wanted, ULONGLONG nowMs) {
    // No vehicle is as short-lived as an occlusion or as long as a new view: wait either way.
    const bool shorter = wanted > 0.0f && (end == 0.0f || wanted < kWideShrink * end);
    const bool gone = wanted <= 0.0f && end > 0.0f;
    if (wanted > end && end > 0.0f) {
        end = 1.1f * wanted;
        since = 0;
    } else if (!shorter && !gone) {
        since = 0;
    } else if (since == 0) {
        since = nowMs;
    } else if (nowMs - since >= kWideShrinkMs) {
        end = gone ? 0.0f : 1.1f * wanted;
        since = 0;
    }
}

void FocusPull::Update(float pickNear, float pickFar, bool tankLock, ULONGLONG now, bool snap) {
    const bool usable = pickNear > 0.0f && pickFar > pickNear;
    const float dt = last != 0 ? static_cast<float>(now - last) * 0.001f : 0.0f;
    auto off = [tankLock](float a, float b, float c, float d) {
        if (tankLock) {
            // A relative-depth dead zone can exceed a narrow vehicle band's
            // entire width at high zoom. Scale the hold to the fitted span.
            const float tolerance = fmaxf(0.20f, fmaxf(0.12f * (d - c), 0.035f * 0.5f * (c + d)));
            return fmaxf(fabsf(a - c), fabsf(b - d)) > tolerance;
        }
        return fmaxf(fabsf(logf(a / c)), fabsf(logf(b / d))) > kRefocusLog;
    };
    auto jump = [&]() {
        targetNear = smoothNear = candNear = pickNear;
        targetFar = smoothFar = candFar = pickFar;
        candidateSince = now;
    };
    if (usable && tankLock) {
        tankSeen = now;
        tankHeld = true;
    } else if (tankHeld && now - tankSeen < kTankHoldMs) {
        last = now;  // never integrate an entire occlusion in one frame
        return;
    } else {
        tankHeld = false;
    }
    if (!usable) {
        if (last != 0 && now - last > kForgetMs) {
            *this = FocusPull();
        }
        return;
    }
    last = now;
    if (targetFar <= 0.0f || snap) {
        jump();  // first view or zoom-in: at once
        return;
    }
    // The margin around the vehicles is nearly used up. This can happen inside the dead zone.
    const bool exposed = tankLock && pickNear < targetFar && pickFar > targetNear &&
        (pickNear < targetNear - kExposedShare * VehicleMargin(targetNear, targetFar - targetNear) ||
         pickFar > targetFar + kExposedShare * VehicleMargin(targetFar, targetFar - targetNear));
    if (exposed || off(pickNear, pickFar, targetNear, targetFar)) {
        if (exposed) {
            // Expand towards new vehicle surfaces immediately. The trailing edge
            // contracts only after a stable pick, so reversals do not pulse the fit.
            targetNear = fminf(targetNear, pickNear);
            targetFar = fmaxf(targetFar, pickFar);
            candNear = pickNear;
            candFar = pickFar;
            candidateSince = now;
        } else if (off(pickNear, pickFar, candNear, candFar)) {
            candNear = pickNear;
            candFar = pickFar;
            candidateSince = now;
        } else if (now - candidateSince >= (tankLock ? 80 : kRefocusHoldMs)) {
            // A stable, disjoint depth cut should not spend a second gliding
            // through empty space. The foreground has its own independent pull.
            if (tankLock && (targetNear > 2.0f * candFar || candNear > 2.0f * targetFar)) {
                jump();
                return;
            }
            targetNear = candNear;
            targetFar = candFar;
        }
    } else {
        candNear = targetNear;
        candFar = targetFar;
        candidateSince = now;
    }
    // Move the leading edge first. A stalled readback must not turn into a cut.
    const float step = fminf(dt, 0.04f);
    const float expand = 1.0f - expf(-step / (tankLock ? 0.055f : 0.085f));
    const float shrink = 1.0f - expf(-step / kGlideSeconds);
    auto glide = [step](float a, float b, float k) {
        const float limit = 5.0f * step;
        return a * expf(fmaxf(-limit, fminf(limit, logf(b / a) * k)));
    };
    smoothNear = glide(smoothNear, targetNear, targetNear < smoothNear ? expand : shrink);
    smoothFar = glide(smoothFar, targetFar, targetFar > smoothFar ? expand : shrink);
}

void Install(uint8_t* base) {
    if (!GetProxyConfig().sniperShadowFocus) {
        return;
    }
    uint8_t* calls[2] = {base + RVA_SNIPER_CORNER_CALL, base + RVA_SNIPER_RANGE_CALL};
    uint8_t* fn = base + RVA_FIT_CORNERS;
    static const uint8_t kFnPrologue[6] = {0x40, 0x53, 0x48, 0x83, 0xEC, 0x70};  // push rbx; sub rsp, 70h
    uint8_t* stubs = AllocateNear(fn, 64);
    if (memcmp(fn, kFnPrologue, sizeof(kFnPrologue)) != 0 || !stubs ||
        !Redirect(calls[0], fn, stubs, &SphereCornerHook) ||
        !Redirect(calls[1], fn, stubs + 32, &ExtentCornerHook)) {
        if (stubs) {
            VirtualFree(stubs, 0, MEM_RELEASE);
        }
        ProxyLog(1, "Shadow cascade hooks skipped: stable-fit corner calls do not match this build");
        return;
    }
    g_corners = reinterpret_cast<CornerFn>(fn);
    DWORD old = 0;
    VirtualProtect(stubs, 64, PAGE_EXECUTE_READ, &old);
    FlushInstructionCache(GetCurrentProcess(), stubs, 64);

    // Both call sites lie in one function: patch them together or not at all.
    uint8_t* lo = calls[0] + 1;
    const SIZE_T span = static_cast<SIZE_T>(calls[1] + 5 - lo);
    if (!VirtualProtect(lo, span, PAGE_EXECUTE_READWRITE, &old)) {
        VirtualFree(stubs, 0, MEM_RELEASE);
        ProxyLog(1, "Shadow cascade hooks skipped: VirtualProtect failed (error=%lu)", GetLastError());
        return;
    }
    for (int i = 0; i < 2; ++i) {
        const int32_t rel = static_cast<int32_t>(stubs + 32 * i - (calls[i] + 5));
        memcpy(calls[i] + 1, &rel, sizeof(rel));
    }
    DWORD dummy = 0;
    VirtualProtect(lo, span, old, &dummy);
    FlushInstructionCache(GetCurrentProcess(), lo, span);
    ProxyLog(1, "Shadow cascade hooks installed at RVAs 0x%x, 0x%x", RVA_SNIPER_CORNER_CALL, RVA_SNIPER_RANGE_CALL);
}

void AimProbe::NoteRenderTargets(UINT count, ID3D11RenderTargetView* const* views) {
    if (count < 4 || !views || !views[0] || !views[1] || !views[2] || !views[3] ||
        views[0] == m_lastGBufferView) {
        return;
    }
    m_lastGBufferView = views[0];
    ID3D11Resource* res = nullptr;
    views[0]->GetResource(&res);
    ID3D11Texture2D* tex = nullptr;
    if (!res || FAILED(res->QueryInterface(__uuidof(ID3D11Texture2D), reinterpret_cast<void**>(&tex)))) {
        SafeRelease(res);
        return;
    }
    SafeRelease(res);
    D3D11_TEXTURE2D_DESC desc;
    tex->GetDesc(&desc);
    const bool bgra = desc.Format == DXGI_FORMAT_B8G8R8A8_UNORM || desc.Format == DXGI_FORMAT_B8G8R8A8_TYPELESS;
    constexpr UINT kGBufferBind = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
    if (!bgra || (desc.BindFlags & kGBufferBind) != kGBufferBind ||
        desc.SampleDesc.Count != 1 || desc.Width < 640 || tex == m_gbuffer) {
        tex->Release();
        return;
    }
    SafeRelease(m_flagSrv);
    SafeRelease(m_gbuffer);
    m_gbuffer = tex;  // keeps the reference; its view is made on first use
}

bool AimProbe::EnsurePipeline(ID3D11Device* device) {
    if (m_ps) {
        return true;
    }
    if (m_failed) {
        return false;
    }
    D3D11_BUFFER_DESC cb = {};
    cb.ByteWidth = 16;
    cb.Usage = D3D11_USAGE_DYNAMIC;
    cb.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
    cb.CPUAccessFlags = D3D11_CPU_ACCESS_WRITE;
    D3D11_DEPTH_STENCIL_DESC depth = {};  // no depth test, no depth write, no stencil
    depth.DepthWriteMask = D3D11_DEPTH_WRITE_MASK_ZERO;
    depth.DepthFunc = D3D11_COMPARISON_ALWAYS;
    D3D11_TEXTURE2D_DESC grid = {};
    grid.Width = kGridW;
    grid.Height = kGridH;
    grid.MipLevels = 1;
    grid.ArraySize = 1;
    grid.Format = DXGI_FORMAT_R32G32B32A32_FLOAT;
    grid.SampleDesc.Count = 1;
    grid.Usage = D3D11_USAGE_DEFAULT;
    grid.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_UNORDERED_ACCESS;
    D3D11_TEXTURE2D_DESC staging = grid;
    staging.Usage = D3D11_USAGE_STAGING;
    staging.BindFlags = 0;
    staging.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    D3D11_TEXTURE2D_DESC sums = grid;
    sums.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
    D3D11_BLEND_DESC add = {};
    add.RenderTarget[0] = {TRUE, D3D11_BLEND_ONE, D3D11_BLEND_ONE, D3D11_BLEND_OP_ADD,
                           D3D11_BLEND_ONE, D3D11_BLEND_ONE, D3D11_BLEND_OP_ADD, D3D11_COLOR_WRITE_ENABLE_ALL};
    ID3D11Texture2D* sumsTex = nullptr;
    bool ok = SUCCEEDED(CREATE_PROXY_SHADER(device, CreateVertexShader, kTankProbeVs, &m_vs)) &&
              SUCCEEDED(CREATE_PROXY_SHADER(device, CreatePixelShader, kTankProbeSumPs, &m_sumPs)) &&
              SUCCEEDED(CREATE_PROXY_SHADER(device, CreatePixelShader, kTankProbePs, &m_ps)) &&
              SUCCEEDED(device->CreateBlendState(&add, &m_addBlend)) &&
              SUCCEEDED(device->CreateTexture2D(&sums, nullptr, &sumsTex)) &&
              SUCCEEDED(device->CreateRenderTargetView(sumsTex, nullptr, &m_sumsRtv)) &&
              SUCCEEDED(device->CreateShaderResourceView(sumsTex, nullptr, &m_sumsSrv)) &&
              SUCCEEDED(device->CreateBuffer(&cb, nullptr, &m_cb)) &&
              SUCCEEDED(device->CreateDepthStencilState(&depth, &m_noDepth)) &&
              SUCCEEDED(device->CreateTexture2D(&grid, nullptr, &m_grid)) &&
              SUCCEEDED(device->CreateRenderTargetView(m_grid, nullptr, &m_gridRtv));
    SafeRelease(sumsTex);  // its views hold it
    for (UINT i = 0; ok && i < kRing; ++i) {
        ok = SUCCEEDED(device->CreateTexture2D(&staging, nullptr, &m_staging[i]));
    }
    if (!ok) {
        ProxyLog(1, "Sniper focus: tank probe unavailable (could not create its GPU objects)");
        Release();
        m_failed = true;
        return false;
    }
    // Faster than the two drawn passes on both brands (RTX 2070; RX 9070 XT: 0.075 -> 0.023 ms with parallel tree reduction).
    const UINT vendor = shader_override::CardVendor(device);
    if ((vendor == shader_override::kNvidia || vendor == shader_override::kAmd) &&
        SUCCEEDED(device->CreateUnorderedAccessView(m_grid, nullptr, &m_gridUav))) {
        if (vendor == shader_override::kAmd) {
            CREATE_PROXY_SHADER(device, CreateComputeShader, kTankProbeAmdCs, &m_cs);
        } else {
            CREATE_PROXY_SHADER(device, CreateComputeShader, kTankProbeCs, &m_cs);  // on failure the pixel passes stay
        }
    }
    ProxyLog(1, "Sniper focus: tank probe ready");
    return true;
}

// The same grid as Reduce, in one compute pass. The game's compute state goes back as it was.
void AimProbe::ReduceCompute(ID3D11DeviceContext* ctx, ID3D11ShaderResourceView* depth) {
    const UINT keep = static_cast<UINT>(-1);
    ID3D11RenderTargetView* rtvs[D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT] = {};
    ID3D11DepthStencilView* dsv = nullptr;
    ID3D11ComputeShader* cs = nullptr;
    ID3D11ShaderResourceView* srvs[2] = {};
    ID3D11UnorderedAccessView* uav = nullptr;
    ID3D11Buffer* cbs[3] = {};
    ID3D11Buffer* perView = nullptr;  // bound for the pyramid draw: its far plane scales the depth
    ctx->PSGetConstantBuffers(2, 1, &perView);
    ctx->OMGetRenderTargets(D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT, rtvs, &dsv);
    ctx->CSGetShader(&cs, nullptr, nullptr);
    ctx->CSGetShaderResources(0, 2, srvs);
    ctx->CSGetUnorderedAccessViews(0, 1, &uav);
    ctx->CSGetConstantBuffers(0, 3, cbs);

    ID3D11ShaderResourceView* inputs[2] = {depth, m_flagSrv};
    ctx->OMSetRenderTargets(0, nullptr, nullptr);  // unbinds the pyramid level before reading it
    ctx->CSSetShader(m_cs, nullptr, 0);
    ctx->CSSetShaderResources(0, 2, inputs);
    ctx->CSSetUnorderedAccessViews(0, 1, &m_gridUav, &keep);
    ctx->CSSetConstantBuffers(0, 1, &m_cb);
    ctx->CSSetConstantBuffers(2, 1, &perView);
    ctx->Dispatch(kGridW, kGridH, 1);

    ctx->CSSetUnorderedAccessViews(0, 1, &uav, &keep);
    ctx->CSSetShaderResources(0, 2, srvs);  // before the pyramid level is a target again
    ctx->CSSetShader(cs, nullptr, 0);
    ctx->CSSetConstantBuffers(0, 3, cbs);
    ctx->OMSetRenderTargets(D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT, rtvs, dsv);
    for (ID3D11RenderTargetView*& v : rtvs) {
        SafeRelease(v);
    }
    SafeRelease(dsv);
    SafeRelease(cs);
    for (ID3D11ShaderResourceView*& v : srvs) {
        SafeRelease(v);
    }
    SafeRelease(uav);
    for (ID3D11Buffer*& v : cbs) {
        SafeRelease(v);
    }
    SafeRelease(perView);
}

void AimProbe::Reduce(ID3D11DeviceContext* ctx, ID3D11ShaderResourceView* depth, UINT usedW, UINT usedH) {
    const UINT params[4] = {(usedW + kGridW - 1) / kGridW, (usedH + kGridH - 1) / kGridH, usedW, usedH};
    D3D11_MAPPED_SUBRESOURCE mapped;
    if (FAILED(ctx->Map(m_cb, 0, D3D11_MAP_WRITE_DISCARD, 0, &mapped))) {
        return;
    }
    memcpy(mapped.pData, params, sizeof(params));
    ctx->Unmap(m_cb, 0);
    if (m_cs && params[0] <= kComputeCell && params[1] <= kComputeCell) {
        ReduceCompute(ctx, depth);
        return;
    }

    // Keep the game's state: everything set here goes back as it was.
    ID3D11RenderTargetView* rtvs[D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT] = {};
    ID3D11DepthStencilView* dsv = nullptr;
    ID3D11InputLayout* layout = nullptr;
    D3D11_PRIMITIVE_TOPOLOGY topology;
    ID3D11VertexShader* vs = nullptr;
    ID3D11HullShader* hs = nullptr;
    ID3D11DomainShader* ds = nullptr;
    ID3D11GeometryShader* gs = nullptr;
    ID3D11PixelShader* ps = nullptr;
    ID3D11ShaderResourceView* srvs[3] = {};
    ID3D11Buffer* cb = nullptr;
    ID3D11BlendState* blend = nullptr;
    FLOAT blendFactor[4];
    UINT sampleMask = 0;
    ID3D11DepthStencilState* depthState = nullptr;
    UINT stencilRef = 0;
    ID3D11RasterizerState* raster = nullptr;
    UINT viewports = D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE;
    D3D11_VIEWPORT saved[D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE];
    ctx->OMGetRenderTargets(D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT, rtvs, &dsv);
    ctx->IAGetInputLayout(&layout);
    ctx->IAGetPrimitiveTopology(&topology);
    ctx->VSGetShader(&vs, nullptr, nullptr);
    ctx->HSGetShader(&hs, nullptr, nullptr);
    ctx->DSGetShader(&ds, nullptr, nullptr);
    ctx->GSGetShader(&gs, nullptr, nullptr);
    ctx->PSGetShader(&ps, nullptr, nullptr);
    ctx->PSGetShaderResources(0, 3, srvs);
    ctx->PSGetConstantBuffers(0, 1, &cb);
    ctx->OMGetBlendState(&blend, blendFactor, &sampleMask);
    ctx->OMGetDepthStencilState(&depthState, &stencilRef);
    ctx->RSGetState(&raster);
    ctx->RSGetViewports(&viewports, saved);

    const D3D11_VIEWPORT whole = {0.0f, 0.0f, static_cast<float>(kGridW), static_cast<float>(kGridH), 0.0f, 1.0f};
    ID3D11ShaderResourceView* inputs[3] = {depth, m_flagSrv, nullptr};
    const FLOAT zero[4] = {};
    ctx->OMSetRenderTargets(1, &m_sumsRtv, nullptr);  // unbinds the pyramid level before reading it
    ctx->ClearRenderTargetView(m_sumsRtv, zero);
    ctx->IASetInputLayout(nullptr);
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    ctx->VSSetShader(m_vs, nullptr, 0);
    ctx->HSSetShader(nullptr, nullptr, 0);
    ctx->DSSetShader(nullptr, nullptr, 0);
    ctx->GSSetShader(nullptr, nullptr, 0);
    ctx->PSSetShader(m_sumPs, nullptr, 0);
    ctx->PSSetShaderResources(0, 3, inputs);
    ctx->PSSetConstantBuffers(0, 1, &m_cb);
    ctx->OMSetBlendState(m_addBlend, nullptr, 0xffffffffu);
    ctx->OMSetDepthStencilState(m_noDepth, 0);
    ctx->RSSetState(nullptr);
    ctx->RSSetViewports(1, &whole);
    ctx->DrawInstanced(3, ((params[0] + kBlockW - 1) / kBlockW) * ((params[1] + kBlockH - 1) / kBlockH), 0, 0);

    ctx->OMSetRenderTargets(1, &m_gridRtv, nullptr);
    ctx->PSSetShader(m_ps, nullptr, 0);
    ctx->PSSetShaderResources(2, 1, &m_sumsSrv);
    ctx->OMSetBlendState(nullptr, nullptr, 0xffffffffu);
    ctx->Draw(3, 0);

    ID3D11ShaderResourceView* none[3] = {};
    ctx->PSSetShaderResources(0, 3, none);  // before the pyramid level is a target again
    ctx->OMSetRenderTargets(D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT, rtvs, dsv);
    ctx->IASetInputLayout(layout);
    ctx->IASetPrimitiveTopology(topology);
    ctx->VSSetShader(vs, nullptr, 0);
    ctx->HSSetShader(hs, nullptr, 0);
    ctx->DSSetShader(ds, nullptr, 0);
    ctx->GSSetShader(gs, nullptr, 0);
    ctx->PSSetShader(ps, nullptr, 0);
    ctx->PSSetShaderResources(0, 3, srvs);
    ctx->PSSetConstantBuffers(0, 1, &cb);
    ctx->OMSetBlendState(blend, blendFactor, sampleMask);
    ctx->OMSetDepthStencilState(depthState, stencilRef);
    ctx->RSSetState(raster);
    ctx->RSSetViewports(viewports, saved);
    for (ID3D11RenderTargetView*& v : rtvs) {
        SafeRelease(v);
    }
    SafeRelease(dsv);
    SafeRelease(layout);
    SafeRelease(vs);
    SafeRelease(hs);
    SafeRelease(ds);
    SafeRelease(gs);
    SafeRelease(ps);
    for (ID3D11ShaderResourceView*& v : srvs) {
        SafeRelease(v);
    }
    SafeRelease(cb);
    SafeRelease(blend);
    SafeRelease(depthState);
    SafeRelease(raster);
}

// Linear progress toward `zoomed` over dtMs.
static float StepZoomFade(float linear, bool zoomed, float dtMs) {
    const float delta = fminf(fmaxf(dtMs, 0.0f), kZoomFadeMs) / kZoomFadeMs;
    return zoomed ? fminf(linear + delta, 1.0f) : fmaxf(linear - delta, 0.0f);
}

float ZoomFade() {
    const float test = GetProxyConfig().testZoomFade;
    return test >= 0.0f ? fminf(test, 1.0f) : LoadFloat(g_zoomFadeBits);
}

static double QpcToMs() {
    static const double scale = []() {
        LARGE_INTEGER freq;
        QueryPerformanceFrequency(&freq);
        return 1000.0 / static_cast<double>(freq.QuadPart);
    }();
    return scale;
}

void AimProbe::AfterPyramidDraw(ID3D11Device* device, ID3D11DeviceContext* ctx) {
    // Keep the original wreck-caster fade gate independent of the wider vehicle
    // focus gate.
    const ULONGLONG now = GetTickCount64();
    const LONG64 zoomTick = g_zoomTick;
    const bool zoomed = zoomTick != 0 && now - static_cast<ULONGLONG>(zoomTick) <= kZoomGoneMs;
    const LONG64 focusTick = g_focusTick;
    const bool adaptive = focusTick != 0 && now - static_cast<ULONGLONG>(focusTick) <= kZoomGoneMs;
    {
        LARGE_INTEGER ticks;
        QueryPerformanceCounter(&ticks);
        const auto ms = static_cast<ULONGLONG>(ticks.QuadPart * QpcToMs());
        const float dt = g_zoomFadeMs ? static_cast<float>(ms - g_zoomFadeMs) : 0.0f;
        g_zoomFadeMs = ms;
        g_zoomFadeLinear = StepZoomFade(g_zoomFadeLinear, zoomed, dt);
        const float t = g_zoomFadeLinear;
        StoreFloat(g_zoomFadeBits, t * t * (3.0f - 2.0f * t));  // smoothstep: no kink at either end
    }
    if (!adaptive) {
        EnsurePipeline(device);  // ahead of the first zoom, which would otherwise wait for the shaders
        if (m_filled > 0) {
            m_filled = 0;
            m_next = 0;
            m_pull = FocusPull();
            m_middlePull = FocusPull();
            m_band = m_middle = SteadyRange();
            m_wideEnd = WideEnd();
            m_foregroundFar = 0.0f;
            PublishFocus({});
        }
        return;
    }

    ID3D11RenderTargetView* rtv = nullptr;
    ctx->OMGetRenderTargets(1, &rtv, nullptr);
    if (!rtv) {
        return;
    }
    // Dynamic resolution renders into the top-left part of the pyramid: the viewport of this mip
    // draw, against the mip's full size, gives the used share.
    D3D11_RENDER_TARGET_VIEW_DESC rd;
    rtv->GetDesc(&rd);
    const UINT drawMip = rd.ViewDimension == D3D11_RTV_DIMENSION_TEXTURE2D ? rd.Texture2D.MipSlice : 0;
    UINT viewports = 1;
    D3D11_VIEWPORT vp = {};
    ctx->RSGetViewports(&viewports, &vp);
    ID3D11Resource* res = nullptr;
    rtv->GetResource(&res);
    rtv->Release();
    if (!res) {
        return;
    }
    UINT depthW = 0;
    UINT depthH = 0;
    if (m_depthSrv && res == static_cast<ID3D11Resource*>(m_depthTex)) {
        // m_depthSrv holds a reference to m_depthTex, so pointer identity is ABA-safe.
        res->Release();
        if (drawMip < 1 || !EnsurePipeline(device)) {
            return;
        }
        depthW = m_depthWidth;
        depthH = m_depthHeight;
    } else {
        ID3D11Texture2D* tex = nullptr;
        const HRESULT qi = res->QueryInterface(__uuidof(ID3D11Texture2D), reinterpret_cast<void**>(&tex));
        res->Release();
        if (FAILED(qi) || !tex) {
            return;
        }
        D3D11_TEXTURE2D_DESC desc;
        tex->GetDesc(&desc);
        const bool r32 = desc.Format == DXGI_FORMAT_R32_FLOAT || desc.Format == DXGI_FORMAT_R32_TYPELESS;
        if (!r32 || drawMip < 1 || desc.Width < 640 || !EnsurePipeline(device)) {
            tex->Release();
            return;  // reads level 0, so wait for the first level built from it
        }
        SafeRelease(m_depthSrv);
        D3D11_SHADER_RESOURCE_VIEW_DESC sv = {};
        sv.Format = DXGI_FORMAT_R32_FLOAT;
        sv.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
        sv.Texture2D.MostDetailedMip = 0;
        sv.Texture2D.MipLevels = 1;
        if (FAILED(device->CreateShaderResourceView(tex, &sv, &m_depthSrv))) {
            tex->Release();
            return;
        }
        m_depthTex = tex;  // identity only: the view holds the texture
        m_depthWidth = depthW = desc.Width;
        m_depthHeight = depthH = desc.Height;
        tex->Release();
    }
    if (m_gbuffer && !m_flagSrv) {
        D3D11_TEXTURE2D_DESC gd;
        m_gbuffer->GetDesc(&gd);
        D3D11_SHADER_RESOURCE_VIEW_DESC sv = {};
        sv.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
        sv.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
        sv.Texture2D.MipLevels = 1;
        if (gd.Width != depthW || gd.Height != depthH ||
            FAILED(device->CreateShaderResourceView(m_gbuffer, &sv, &m_flagSrv))) {
            SafeRelease(m_gbuffer);  // not the screen's G-buffer: wait for the next one
            m_lastGBufferView = nullptr;
        }
    }

    // Oldest grid first: it was queued two frames ago, so this rarely has to wait.
    if (m_filled == kRing) {
        D3D11_MAPPED_SUBRESOURCE mapped;
        ID3D11Texture2D* oldest = m_staging[m_next];
        if (FAILED(ctx->Map(oldest, 0, D3D11_MAP_READ, D3D11_MAP_FLAG_DO_NOT_WAIT, &mapped))) {
            return;  // still in flight: keep the ring as it is
        }
        const Cell* gridPtr = nullptr;
        static Cell cells[kGridW * kGridH];  // render thread only
        if (mapped.RowPitch == kGridW * sizeof(Cell)) {
            gridPtr = static_cast<const Cell*>(mapped.pData);
        } else {
            for (UINT y = 0; y < kGridH; ++y) {
                memcpy(&cells[y * kGridW], static_cast<const uint8_t*>(mapped.pData) + y * mapped.RowPitch,
                       kGridW * sizeof(Cell));
            }
            gridPtr = cells;
        }
        float pickNear = 0.0f;
        float pickFar = 0.0f;
        bool tankLock = false;
        float wideEnd = 0.0f;
        const float tanHalf = LoadFloat(g_tanBits);
        if (!PickBand(gridPtr, kGridW, kGridH, tanHalf, &pickNear, &pickFar,
                      &tankLock, &m_foregroundFar, LoadFloat(g_stockNearBits), &wideEnd)) {
            pickNear = pickFar = 0.0f;
        }
        ctx->Unmap(oldest, 0);
        // GetTickCount64 can repeat across several frames at high refresh.
        // Keep the coarse clock for zoom detection only.
        LARGE_INTEGER ticks;
        QueryPerformanceCounter(&ticks);
        const auto ms = static_cast<ULONGLONG>(ticks.QuadPart * QpcToMs());
        m_pull.Update(pickNear, pickFar, tankLock, ms, false);
        const float middleEnd = pickFar > pickNear ?
            MiddleEnd(pickNear, pickFar, m_foregroundFar, GetProxyConfig().dynamicShadowDistance, tanHalf) : 0.0f;
        m_middlePull.Update(kCameraNear, HandoverEnd(middleEnd, m_foregroundFar, pickNear, m_pull.smoothNear),
                            tankLock, ms, false);
        m_band.Update(m_pull.smoothNear, m_pull.smoothFar);
        m_middle.Update(m_middlePull.smoothNear, m_middlePull.smoothFar);
        m_wideEnd.Update(wideEnd, ms);
        PublishFocus({m_band.from, m_band.to, m_middle.to, m_pull.tankHeld, m_wideEnd.end});
        if (tankLock && InterlockedCompareExchange(&g_loggedTank, 1, 0) == 0) {
            ProxyLog(1, "Sniper focus: tank lock %.1f-%.1f m", static_cast<double>(pickNear),
                     static_cast<double>(pickFar));
        }
    }
    const float drawW = static_cast<float>((depthW >> drawMip) ? (depthW >> drawMip) : 1);
    const float drawH = static_cast<float>((depthH >> drawMip) ? (depthH >> drawMip) : 1);
    const float shareX = viewports == 1 && vp.Width > 0.0f ? fminf(vp.Width / drawW, 1.0f) : 1.0f;
    const float shareY = viewports == 1 && vp.Height > 0.0f ? fminf(vp.Height / drawH, 1.0f) : 1.0f;
    Reduce(ctx, m_depthSrv, static_cast<UINT>(static_cast<float>(depthW) * shareX),
           static_cast<UINT>(static_cast<float>(depthH) * shareY));
    ctx->CopyResource(m_staging[m_next], m_grid);
    m_next = (m_next + 1) % kRing;
    if (m_filled < kRing) {
        ++m_filled;
    }
}

void AimProbe::ReleaseBorrowedTargets() {
    SafeRelease(m_depthSrv);
    m_depthTex = nullptr;
    m_depthWidth = m_depthHeight = 0;
    SafeRelease(m_flagSrv);
    SafeRelease(m_gbuffer);
    m_lastGBufferView = nullptr;
}

void AimProbe::Release() {
    SafeRelease(m_vs);
    SafeRelease(m_sumPs);
    SafeRelease(m_ps);
    SafeRelease(m_cs);
    SafeRelease(m_gridUav);
    SafeRelease(m_cb);
    SafeRelease(m_noDepth);
    SafeRelease(m_addBlend);
    SafeRelease(m_sumsRtv);
    SafeRelease(m_sumsSrv);
    SafeRelease(m_gridRtv);
    SafeRelease(m_grid);
    for (UINT i = 0; i < kRing; ++i) {
        SafeRelease(m_staging[i]);
    }
    m_next = m_filled = 0;
    m_pull = FocusPull();
    m_middlePull = FocusPull();
    m_band = m_middle = SteadyRange();
    m_wideEnd = WideEnd();
    m_foregroundFar = 0.0f;
    PublishFocus({});
    ReleaseBorrowedTargets();
}

}  // namespace sniper_focus
