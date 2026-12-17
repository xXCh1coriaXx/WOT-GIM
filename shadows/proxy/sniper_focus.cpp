#include "sniper_focus.h"

#include "config.h"
#include "generated_manifest.h"
#include "tank_probe_dxbc.h"

#include <math.h>
#include <string.h>

namespace sniper_focus {
namespace {


// Zoomed views only: horizontal half-angle under ~22 degrees (arcade is ~43, sniper 2x ~12).
constexpr float kMaxZoomTan = 0.40f;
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
constexpr int kBins = 128;               // log-depth histogram over [kMinFocus, kMaxFocus]
constexpr float kUnknownTan = 0.2f;      // band sizing before the first zoomed fit
// Scene picks: the central part of the view, 20th-80th percentile, needing 30% usable depth.
constexpr float kSceneSigma = 0.25f;     // of the half view, ~the central quarter
constexpr float kSceneLow = 0.2f;
constexpr float kSceneHigh = 0.8f;
constexpr float kMinCoverage = 0.3f;
// Tank picks: any tank in view (G-buffer flag 5 in tank_probe.hlsl). A cell counts from 8% tank
// pixels up, which ignores the odd flagged pixel on foliage edges; the centre only mildly wins.
constexpr float kTankCellShare = 0.08f;
constexpr float kMinTankCells = 0.5f;    // tank share summed over cells: half a cell of tank
constexpr float kTankLow = 0.1f;
constexpr float kTankHigh = 0.9f;
constexpr ULONGLONG kTankHoldMs = 220;  // after the last tank leaves the view
constexpr ULONGLONG kZoomGoneMs = 250;
constexpr float kCameraNear = 0.25f;
constexpr float kMinFocus = 15.0f;
constexpr float kMaxFocus = 1200.0f;
// Focus pull: refocus once a band end at least this far off (log ratio, ~15%) holds this long,
// then glide there with this time constant. Without readings, hold the last band this long.
constexpr float kRefocusLog = 0.15f;
constexpr ULONGLONG kRefocusHoldMs = 90;
constexpr float kGlideSeconds = 0.20f;
constexpr ULONGLONG kForgetMs = 3000;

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

volatile LONG g_bandNearBits = 0;  // smoothed band (float bits), written by the render thread
volatile LONG g_bandFarBits = 0;
volatile LONG g_tanBits = 0;       // last zoomed tan, written by the sharp tile's fit
volatile LONG64 g_zoomTick = 0;       // last zoomed fit of the sharp tile (ms)
volatile LONG g_loggedFocus = 0;
volatile LONG g_loggedReach = 0;
volatile LONG g_loggedTank = 0;

// The stable fit asks for the corners twice per cascade (sphere, then ortho extents) on one
// thread; engine jobs fit cascades on several threads at once.
struct Pending {
    bool active;
    float from;
    float to;
};
thread_local Pending t_pending = {false, 0.0f, 0.0f};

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
    if (index == 0 && f.slice.tanHalf < kMaxZoomTan) {
        const LONG64 now = static_cast<LONG64>(GetTickCount64());
        InterlockedExchange64(&g_zoomTick, now);
        StoreFloat(g_tanBits, f.slice.tanHalf);
    }
    const float bandNear = LoadFloat(g_bandNearBits);
    const float bandFar = LoadFloat(g_bandFarBits);
    float from = 0.0f;
    float to = 0.0f;
    if (SniperSlice(index, f.slice.tanHalf, f.slice.nearDist, f.slice.farDist,
                    GetProxyConfig().dynamicShadowDistance, bandNear, bandFar, &from, &to) &&
        Reslice(corners, from, to)) {
        t_pending = {true, from, to};
        if (index == 0 && bandFar > 0.0f && InterlockedCompareExchange(&g_loggedFocus, 1, 0) == 0) {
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
        Reslice(corners, t_pending.from, t_pending.to);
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

bool Reslice(float corners[24], float nearDepth, float farDepth) {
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

bool SniperSlice(int index, float tanHalf, float nearDist, float engineFar, float shadowDistance,
                 float bandNear, float bandFar, float* from, float* to) {
    if (!(tanHalf > 0.0f && tanHalf < kMaxZoomTan) || index < 0 || index > 2 ||
        !(shadowDistance > 4.0f * kBalanceStart)) {
        return false;
    }
    const float target = shadowDistance / kBalanceStart;
    if (bandNear > 0.0f && bandFar > bandNear && bandFar <= 2.0f * kMaxFocus) {
        // Sharp tile: the focus band. The mid tile covers the camera up to the band, the far
        // tile everything behind it, each reaching into the band so their blends hide there.
        const float bandFrom = fmaxf(kCameraNear, bandNear);
        const float bandTo = bandFar;
        const float overlap = kTileOverlap * 0.5f * (bandTo - bandFrom);
        if (index == 0) {
            *from = bandFrom;
            *to = bandTo;
        } else if (index == 1) {
            *from = kCameraNear;  // whatever the engine gave the mid tile
            *to = fmaxf(bandFrom + overlap, kCameraNear + 1.0f);
        } else {
            *from = fminf(bandTo - overlap, engineFar - 1.0f);
            *to = engineFar;
        }
        return *to > *from;
    }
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
    if (fabsf(pos - bin - 0.5f) > 0.499f) {
        bin = static_cast<int>((logf(depth) - logMin) * invLogSpan);
    }
    return bin < 0 ? 0 : (bin >= kBins ? kBins - 1 : bin);
}

}  // namespace

bool PickBand(const Cell* cells, int width, int height, float tanHalf, float* bandNear, float* bandFar,
              bool* tankLock) {
    *tankLock = false;
    if (width <= 0 || height <= 0) {
        return false;
    }
    float tankHist[kBins] = {};
    float viewHist[kBins] = {};
    float sceneHist[kBins] = {};
    float tankWeight = 0.0f;
    float tankCells = 0.0f;
    float sceneWeight = 0.0f;
    float occupied = 0.0f;
    float sceneTotal = 0.0f;
    const float cx = 0.5f * static_cast<float>(width - 1);
    const float cy = 0.5f * static_cast<float>(height - 1);
    const float invHalfW = 1.0f / (0.5f * static_cast<float>(width));
    const float invHalfH = 1.0f / (0.5f * static_cast<float>(height));
    const float inv2s2 = 1.0f / (2.0f * kSceneSigma * kSceneSigma);
    const float logMin = logf(kMinFocus);
    const float invLogSpan = static_cast<float>(kBins) / (logf(kMaxFocus) - logMin);

    // Separable Gaussian LUT: width + height expf calls instead of width * height.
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
            const Cell& c = row[x];
            int tankBin = -1;
            if (c.tankShare >= kTankCellShare && c.tankDepth >= kMinFocus && c.tankDepth < kMaxFocus) {
                const float w = c.tankShare / (1.0f + 2.0f * r2);
                tankBin = BinOf(c.tankDepth, logMin, invLogSpan);
                tankHist[tankBin] += w;
                tankWeight += w;
                tankCells += c.tankShare;
            }
            const float g = useLut ? (gx[x] * gy) : expf(-r2 * inv2s2);
            sceneTotal += g;
            if (c.sceneShare > 0.0f && c.sceneDepth >= kMinFocus && c.sceneDepth < kMaxFocus) {
                // Give peripheral geometry a floor without letting sky trigger focus.
                const float weight = (g + 0.025f) * c.sceneShare;
                const int bin = tankBin >= 0 && c.sceneDepth == c.tankDepth
                    ? tankBin : BinOf(c.sceneDepth, logMin, invLogSpan);
                viewHist[bin] += c.sceneShare;
                sceneHist[bin] += weight;
                occupied += weight;
                sceneWeight += g * c.sceneShare;
            }
        }
    }
    if (tankCells >= kMinTankCells) {
        BandFromHistogram(tankHist, tankWeight, tanHalf, kTankLow, kTankHigh, bandNear, bandFar);
        // Try translating the band towards occupied neighbours. Hold its
        // bounding sphere radius fixed (16:9). Never drop a covered tank bin.
        const float near0 = *bandNear, far0 = *bandFar;
        const float half = 0.5f * (far0 - near0);
        const float tan = tanHalf > 0.0f ? tanHalf : kUnknownTan;
        const float slope2 = tan * tan * (1.0f + (9.0f / 16.0f) * (9.0f / 16.0f));
        const float radius2 = half * half + slope2 * far0 * far0;
        auto position = [&](float depth) { return (logf(depth) - logMin) * invLogSpan; };
        auto fraction = [](int bin, float left, float right) {
            return fmaxf(0.0f, fminf(right, bin + 1.0f) - fmaxf(left, float(bin)));
        };
        const float start = position(near0), end = position(far0);
        float bestGain = 0.0f;
        for (int step = -2; step <= 2; ++step) {
            if (!step) continue;
            const float hi = far0 + step * 0.1f * half;
            const float width2 = radius2 - slope2 * hi * hi;
            if (!(width2 > 0.0f)) continue;
            const float lo = fmaxf(kCameraNear, hi - 2.0f * sqrtf(width2));
            if (lo > near0 + half || lo < near0 - half) continue;
            const float left = position(lo), right = position(hi);
            const int first = static_cast<int>(fmaxf(0.0f, fminf(start, left)));
            const int last = static_cast<int>(fminf(kBins - 1.0f, fmaxf(end, right)));
            float gain = 0.0f;
            for (int b = first; b <= last; ++b) {
                const float delta = fraction(b, left, right) - fraction(b, start, end);
                if (delta < 0 && tankHist[b] > 0) {
                    gain = -1;
                    break;
                }
                gain += delta * viewHist[b];
            }
            if (gain > bestGain + 0.005f * width * height) {
                bestGain = gain;
                *bandNear = lo;
                *bandFar = hi;
            }
        }
        *tankLock = true;
        return true;
    }
    if (!(sceneWeight >= kMinCoverage * sceneTotal)) {
        return false;  // mostly sky or out of range
    }
    BandFromHistogram(sceneHist, occupied, tanHalf, kSceneLow, kSceneHigh, bandNear, bandFar);
    return true;
}

void FocusPull::Update(float pickNear, float pickFar, bool tankLock, ULONGLONG now, bool snap) {
    const bool usable = pickNear > 0.0f && pickFar > pickNear;
    const float dt = last != 0 ? static_cast<float>(now - last) * 0.001f : 0.0f;
    auto off = [tankLock](float a, float b, float c, float d) {
        return fmaxf(fabsf(logf(a / c)), fabsf(logf(b / d))) > (tankLock ? 0.065f : kRefocusLog);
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
    if (off(pickNear, pickFar, targetNear, targetFar)) {
        if (off(pickNear, pickFar, candNear, candFar)) {
            candNear = pickNear;
            candFar = pickFar;
            candidateSince = now;
        } else if (now - candidateSince >= (tankLock ? 32 : kRefocusHoldMs)) {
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
    const float expand = 1.0f - expf(-step / 0.085f);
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

template <typename T>
void SafeRelease(T*& p) {
    if (p) {
        p->Release();
        p = nullptr;
    }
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
    grid.BindFlags = D3D11_BIND_RENDER_TARGET;
    D3D11_TEXTURE2D_DESC staging = grid;
    staging.Usage = D3D11_USAGE_STAGING;
    staging.BindFlags = 0;
    staging.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    bool ok = SUCCEEDED(device->CreateVertexShader(kTankProbeVs, sizeof(kTankProbeVs), nullptr, &m_vs)) &&
              SUCCEEDED(device->CreatePixelShader(kTankProbePs, sizeof(kTankProbePs), nullptr, &m_ps)) &&
              SUCCEEDED(device->CreateBuffer(&cb, nullptr, &m_cb)) &&
              SUCCEEDED(device->CreateDepthStencilState(&depth, &m_noDepth)) &&
              SUCCEEDED(device->CreateTexture2D(&grid, nullptr, &m_grid)) &&
              SUCCEEDED(device->CreateRenderTargetView(m_grid, nullptr, &m_gridRtv));
    for (UINT i = 0; ok && i < kRing; ++i) {
        ok = SUCCEEDED(device->CreateTexture2D(&staging, nullptr, &m_staging[i]));
    }
    if (!ok) {
        ProxyLog(1, "Sniper focus: tank probe unavailable (could not create its GPU objects)");
        Release();
        m_failed = true;
        return false;
    }
    return true;
}

void AimProbe::Reduce(ID3D11DeviceContext* ctx, ID3D11ShaderResourceView* depth, UINT usedW, UINT usedH) {
    const UINT params[4] = {(usedW + kGridW - 1) / kGridW, (usedH + kGridH - 1) / kGridH, usedW, usedH};
    D3D11_MAPPED_SUBRESOURCE mapped;
    if (FAILED(ctx->Map(m_cb, 0, D3D11_MAP_WRITE_DISCARD, 0, &mapped))) {
        return;
    }
    memcpy(mapped.pData, params, sizeof(params));
    ctx->Unmap(m_cb, 0);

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
    ID3D11ShaderResourceView* srvs[2] = {};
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
    ctx->PSGetShaderResources(0, 2, srvs);
    ctx->PSGetConstantBuffers(0, 1, &cb);
    ctx->OMGetBlendState(&blend, blendFactor, &sampleMask);
    ctx->OMGetDepthStencilState(&depthState, &stencilRef);
    ctx->RSGetState(&raster);
    ctx->RSGetViewports(&viewports, saved);

    const D3D11_VIEWPORT whole = {0.0f, 0.0f, static_cast<float>(kGridW), static_cast<float>(kGridH), 0.0f, 1.0f};
    ID3D11ShaderResourceView* inputs[2] = {depth, m_flagSrv};
    ctx->OMSetRenderTargets(1, &m_gridRtv, nullptr);  // unbinds the pyramid level before reading it
    ctx->IASetInputLayout(nullptr);
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    ctx->VSSetShader(m_vs, nullptr, 0);
    ctx->HSSetShader(nullptr, nullptr, 0);
    ctx->DSSetShader(nullptr, nullptr, 0);
    ctx->GSSetShader(nullptr, nullptr, 0);
    ctx->PSSetShader(m_ps, nullptr, 0);
    ctx->PSSetShaderResources(0, 2, inputs);
    ctx->PSSetConstantBuffers(0, 1, &m_cb);
    ctx->OMSetBlendState(nullptr, nullptr, 0xffffffffu);
    ctx->OMSetDepthStencilState(m_noDepth, 0);
    ctx->RSSetState(nullptr);
    ctx->RSSetViewports(1, &whole);
    ctx->Draw(3, 0);

    ID3D11ShaderResourceView* none[2] = {};
    ctx->PSSetShaderResources(0, 2, none);  // before the pyramid level is a target again
    ctx->OMSetRenderTargets(D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT, rtvs, dsv);
    ctx->IASetInputLayout(layout);
    ctx->IASetPrimitiveTopology(topology);
    ctx->VSSetShader(vs, nullptr, 0);
    ctx->HSSetShader(hs, nullptr, 0);
    ctx->DSSetShader(ds, nullptr, 0);
    ctx->GSSetShader(gs, nullptr, 0);
    ctx->PSSetShader(ps, nullptr, 0);
    ctx->PSSetShaderResources(0, 2, srvs);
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
    SafeRelease(srvs[0]);
    SafeRelease(srvs[1]);
    SafeRelease(cb);
    SafeRelease(blend);
    SafeRelease(depthState);
    SafeRelease(raster);
}

void AimProbe::AfterPyramidDraw(ID3D11Device* device, ID3D11DeviceContext* ctx) {
    // Only zoomed views use the focus band: skip GPU reduce, staging DMA, and CPU histogram in arcade/garage.
    const ULONGLONG now = GetTickCount64();
    const LONG64 zoomTick = g_zoomTick;
    if (zoomTick == 0 || now - static_cast<ULONGLONG>(zoomTick) > kZoomGoneMs) {
        if (m_filled > 0) {
            m_filled = 0;
            m_next = 0;
            m_pull = FocusPull();
            StoreFloat(g_bandNearBits, 0.0f);
            StoreFloat(g_bandFarBits, 0.0f);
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
    ID3D11Texture2D* tex = nullptr;
    if (!res || FAILED(res->QueryInterface(__uuidof(ID3D11Texture2D), reinterpret_cast<void**>(&tex)))) {
        SafeRelease(res);
        return;
    }
    SafeRelease(res);
    D3D11_TEXTURE2D_DESC desc;
    tex->GetDesc(&desc);
    const bool r32 = desc.Format == DXGI_FORMAT_R32_FLOAT || desc.Format == DXGI_FORMAT_R32_TYPELESS;
    if (!r32 || drawMip < 1 || desc.Width < 640 || !EnsurePipeline(device)) {
        tex->Release();
        return;  // reads level 0, so wait for the first level built from it
    }
    if (tex != m_depthTex) {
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
    }
    tex->Release();
    if (m_gbuffer && !m_flagSrv) {
        D3D11_TEXTURE2D_DESC gd;
        m_gbuffer->GetDesc(&gd);
        D3D11_SHADER_RESOURCE_VIEW_DESC sv = {};
        sv.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
        sv.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
        sv.Texture2D.MipLevels = 1;
        if (gd.Width != desc.Width || gd.Height != desc.Height ||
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
        static Cell cells[kGridW * kGridH];  // render thread only
        for (UINT y = 0; y < kGridH; ++y) {
            memcpy(&cells[y * kGridW], static_cast<const uint8_t*>(mapped.pData) + y * mapped.RowPitch,
                   kGridW * sizeof(Cell));
        }
        ctx->Unmap(oldest, 0);
        float pickNear = 0.0f;
        float pickFar = 0.0f;
        bool tankLock = false;
        if (!PickBand(cells, kGridW, kGridH, LoadFloat(g_tanBits), &pickNear, &pickFar, &tankLock)) {
            pickNear = pickFar = 0.0f;
        }
        // GetTickCount64 can repeat across several frames at high refresh.
        // Keep the coarse clock for zoom detection only.
        LARGE_INTEGER ticks, frequency;
        QueryPerformanceCounter(&ticks);
        QueryPerformanceFrequency(&frequency);
        const auto ms = static_cast<ULONGLONG>(ticks.QuadPart * (1000.0 / frequency.QuadPart));
        m_pull.Update(pickNear, pickFar, tankLock, ms, false);
        StoreFloat(g_bandNearBits, m_pull.smoothNear);
        StoreFloat(g_bandFarBits, m_pull.smoothFar);
        if (tankLock && InterlockedCompareExchange(&g_loggedTank, 1, 0) == 0) {
            ProxyLog(1, "Sniper focus: tank lock %.1f-%.1f m", static_cast<double>(pickNear),
                     static_cast<double>(pickFar));
        }
    }
    const float drawW = static_cast<float>((desc.Width >> drawMip) ? (desc.Width >> drawMip) : 1);
    const float drawH = static_cast<float>((desc.Height >> drawMip) ? (desc.Height >> drawMip) : 1);
    const float shareX = viewports == 1 && vp.Width > 0.0f ? fminf(vp.Width / drawW, 1.0f) : 1.0f;
    const float shareY = viewports == 1 && vp.Height > 0.0f ? fminf(vp.Height / drawH, 1.0f) : 1.0f;
    Reduce(ctx, m_depthSrv, static_cast<UINT>(static_cast<float>(desc.Width) * shareX),
           static_cast<UINT>(static_cast<float>(desc.Height) * shareY));
    ctx->CopyResource(m_staging[m_next], m_grid);
    m_next = (m_next + 1) % kRing;
    if (m_filled < kRing) {
        ++m_filled;
    }
}

void AimProbe::ReleaseBorrowedTargets() {
    SafeRelease(m_depthSrv);
    m_depthTex = nullptr;
    SafeRelease(m_flagSrv);
    SafeRelease(m_gbuffer);
    m_lastGBufferView = nullptr;
}

void AimProbe::Release() {
    SafeRelease(m_vs);
    SafeRelease(m_ps);
    SafeRelease(m_cb);
    SafeRelease(m_noDepth);
    SafeRelease(m_gridRtv);
    SafeRelease(m_grid);
    for (UINT i = 0; i < kRing; ++i) {
        SafeRelease(m_staging[i]);
    }
    m_next = m_filled = 0;
    m_pull = FocusPull();
    ReleaseBorrowedTargets();
}

}  // namespace sniper_focus
