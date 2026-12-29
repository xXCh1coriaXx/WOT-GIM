#include <chrono>
// A common ordered engine-split model for the angular transition and wide control.
static const float kStock[] = {.25f, 20.0f, 90.0f, 600.0f};
static FocusPull pull;
#ifdef VEHICLE_FOCUS_LAYOUT
static FocusPull middle;
static float foreground;
#endif
#ifdef STEADY_RANGE
static SteadyRange steadyBand, steadyMiddle;
static WideEnd wideEnd;
#endif
extern "C" __declspec(dllexport) double step(Cell* grid, float tan, unsigned now,
                                           int repeat, float* out) {
    if (!now) {
        pull = FocusPull();
#ifdef VEHICLE_FOCUS_LAYOUT
        middle = FocusPull();
        foreground = 0;
#endif
#ifdef STEADY_RANGE
        steadyBand = steadyMiddle = SteadyRange();
        wideEnd = WideEnd();
#endif
    }
    auto start = std::chrono::steady_clock::now();
    for (int n = 0; n < repeat; ++n) {
        float a = 0, b = 0;
        bool tank = false;
#ifdef VEHICLE_FOCUS_LAYOUT
        float wanted = 0;
        PickBand(grid, 160, 90, tan, &a, &b, &tank, &foreground
#ifdef STEADY_RANGE
                 , kStock[1], &wanted
#endif
                 );
        pull.Update(a, b, tank, now + 10000 + n * 16, false);
        middle.Update(.25f, HandoverEnd(b > a ? MiddleEnd(a, b, foreground, 600, tan) : 0,
                                        foreground, a, pull.smoothNear),
                      tank, now + 10000 + n * 16, false);
#else
        PickBand(grid, 160, 90, tan, &a, &b, &tank);
        pull.Update(a, b, tank, now + 10000 + n * 16, false);
#endif
        float bandNear = pull.smoothNear, bandFar = pull.smoothFar;
#ifdef VEHICLE_FOCUS_LAYOUT
        float middleFar = middle.smoothFar;
#endif
#ifdef STEADY_RANGE
        steadyBand.Update(bandNear, bandFar);
        steadyMiddle.Update(middle.smoothNear, middle.smoothFar);
        wideEnd.Update(wanted, now + 10000 + n * 16);
        bandNear = steadyBand.from;
        bandFar = steadyBand.to;
        middleFar = steadyMiddle.to;
#endif
        for (int i = 0; i < 3; ++i) {
            float from = kStock[i], to = kStock[i+1];
#ifdef STEADY_RANGE
            WideSlice(i, wideEnd.end, 600, &from, &to);
#endif
            if (!SniperSlice(i, tan, from, to, 600, bandNear, bandFar,
                             out + 2*i, out + 2*i+1
#ifdef VEHICLE_FOCUS_LAYOUT
                             , middleFar, pull.tankHeld
#endif
                             )) {
                out[2*i] = from;
                out[2*i+1] = to;
            }
        }
        out[6] = a;
        out[7] = b;
    }
    auto elapsed = std::chrono::steady_clock::now() - start;
    for (int tile = 0; tile < 3; ++tile) {
        float corners[24];
        for (int i = 0; i < 8; ++i) {
            float d = out[2*tile + (i >> 2)];
            corners[3*i] = (i&1 ? tan : -tan)*d;
            corners[3*i+1] = (i&2 ? tan : -tan)*d*.5625f;
            corners[3*i+2] = d;
        }
        float extra = SunwardExtension(corners);
        if (extra + .1f < .5f*(out[2*tile]+out[2*tile+1]) || extra > 3500) return -2;
        if (!tile) out[8] = extra;
    }
    return std::chrono::duration<double, std::micro>(elapsed).count()/repeat;
}

// Verify every representable positive input to the histogram, including boundaries.
extern "C" __declspec(dllexport) int validate() {
#ifdef CHECK_STARTUP_SLICE
    // Nearly parallel startup planes must not look like a zoomed perspective camera.
    float parallel[24];
    for (int i = 0; i < 8; ++i) {
        parallel[3*i] = (i&1 ? 1.f : -1.f) * (i < 4 ? 50.f : 50.0001f);
        parallel[3*i+1] = i&2 ? 25.f : -25.f;
        parallel[3*i+2] = i < 4 ? 1.f : 150.f;
    }
    SliceInfo startup;
    if (DescribeSlice(parallel, &startup) || SunwardExtension(parallel) != 0.f) return -20;
#endif
    float a, b;
    if (SniperSlice(0, .5f, .25f, 600, 600, 30, 60, &a, &b)) return -1;
#ifdef VEHICLE_FOCUS_LAYOUT
    if (SniperSlice(0, .62f, .25f, 20, 600, 3, 10, &a, &b, 80, true)) return -2;
    if (!SniperSlice(0, .422f, .25f, 20, 600, 3, 9, &a, &b, 80, true) || b > 9.001f) return -3;
    static Cell grid[160 * 90];
    memset(grid, 0, sizeof(grid));
    grid[45 * 160 + 2] = {1, 5, 0, 0};  // close, at the edge, with no background support
    bool tank = false;
    float foreground = 0;
    if (!PickBand(grid, 160, 90, .104f, &a, &b, &tank, &foreground) || !tank ||
        !(a < 5 && b > 5) || foreground != 0) return -4;
    grid[45 * 160 + 158] = {1, 140, 1, 140};
    if (!PickBand(grid, 160, 90, .104f, &a, &b, &tank, &foreground) || !tank ||
        !(a < 140 && b > 140 && foreground > 5 && foreground < 10)) return -5;
    float corners[24];
    for (int i = 0; i < 8; ++i) {
        const float depth = i < 4 ? .25f : 20.0f;
        corners[3*i] = (i&1 ? .2f : -.2f) * depth;
        corners[3*i+1] = (i&2 ? .1125f : -.1125f) * depth;
        corners[3*i+2] = depth;
    }
    SliceInfo slice{};
    if (!Reslice(corners, 3, 8, 1.1f) || !DescribeSlice(corners, &slice) ||
        fabsf(slice.nearDist - 3) > .001f || fabsf(slice.farDist - 8) > .001f ||
        fabsf(slice.tanHalf - .22f) > .001f) return -6;
#ifndef BASELINE_PULL
    // A distant vehicle keeps the full sharp band through the whole zoomed range.
    for (float t = .05f; t < .4f; t += .01f) {
        if (!SniperSlice(0, t, .25f, 20, 600, 135, 145, &a, &b, 150, true) || b < 144.9f) return -7;
    }
    // Vehicles drifting around a split limit, or driving through it, never drop to the far tile or swap tiles repeatedly.
    static const float drift[][4] = {  // start, sway, target, m/s
        {35, 1.5f, 80, 0}, {35, 1.5f, 140, 0}, {12, .8f, 25, 0}, {20, 4, 140, 0},
        {8, 0, 80, 6.5f}, {8, 0, 140, 6.5f}, {8, 0, 300, 6.5f}, {8, 0, 140, 12}, {8, 0, 300, 12},
        {60, 0, 140, -6.5f}, {60, 0, 300, -12}};
    static float out[9];
    for (const auto& c : drift) {
        int last = -1, swaps = 0;
        for (int frame = 0; frame < 480; ++frame) {
            const float z = c[0] + c[1] * sinf(frame * 3.14159f / 60) + c[3] * frame / 60;
            if (z < 5 || z > 62) break;
            memset(grid, 0, sizeof(grid));
            for (int y = 45; y < 55; ++y) {
                for (int x = 0; x < 10; ++x) {
                    grid[y * 160 + 20 + x] = {1, z, 1, z};
                    grid[y * 160 + 110 + x] = {1, c[2], 1, c[2]};
                }
            }
            if (step(grid, .2f, frame * 1000 / 60, 1, out) < 0) return -8;
            const int tile = z >= out[0] && z <= out[1] ? 0 : z >= out[2] && z <= out[3] ? 1 : 2;
            // Past the split limit one bounded sharp tile cannot reach both this ally and 300 m.
            const bool targetLost = c[2] <= 140 && (c[2] < out[0] || c[2] > out[1]);
            if (tile == 2 || targetLost) return -9;
            swaps += last >= 0 && tile != last;
            last = tile;
        }
        if (swaps > 1) return -10;
    }
#endif
#endif
#ifdef STEADY_RANGE
    // A held range covers the wanted one, does not follow a small drift, and never gets much wider than it.
    SteadyRange held;
    int moves = 0;
    for (int frame = 0; frame < 600; ++frame) {
        const float z = 30 + 4 * frame / 600.f + .3f * sinf(frame * .1f), before = held.from;
        held.Update(z, z + 12);
        moves += held.from != before;
        if (held.from > z || held.to < z + 12 || held.to - held.from > 12 * kSteadyMaxGrowth) return -11;
    }
    if (moves > 8) return -12;
    held.Update(0, 0);
    if (held.to != 0) return -13;
    // Wide views: the three slices still overlap from the camera to the shadow distance.
    for (float end = kMinWideEnd; end < 48; end += .5f) {
        float s0[2] = {.25f, 20}, s1[2] = {20, 90}, s2[2] = {90, 600};
        WideSlice(0, end, 600, s0, s0 + 1);
        WideSlice(1, end, 600, s1, s1 + 1);
        WideSlice(2, end, 600, s2, s2 + 1);
        if (s0[0] != .25f || s0[1] > fmaxf(20, end) || s1[0] > s0[1] || s2[0] > s1[1] || s2[1] != 600) return -14;
    }
    // The near end waits before it first shortens or lets go, and grows at once.
    // A vehicle backing away through the engine's split stays in the near tile, and few steps follow it.
    {
        static float out[9];
        static Cell cells[160 * 90];
        int steps = 0;
        float last = 0;
        for (int frame = 0; frame < 900; ++frame) {
            const float z = 9 + 24.f * frame / 900;
            memset(cells, 0, sizeof(cells));
            for (int y = 45; y < 55; ++y)
                for (int x = 0; x < 20; ++x) cells[y * 160 + 70 + x] = {1, z + .3f * x, 1, z + .3f * x};
            if (step(cells, .92f, frame * 1000 / 60, 1, out) < 0) return -21;
            steps += frame && out[1] != last;
            last = out[1];
            if (z + 5.7f > out[1]) return -22;
        }
        if (steps > 8) return -23;
        // Coming to rest at 10 m gives the engine's end back.
        memset(cells, 0, sizeof(cells));
        for (int x = 0; x < 200; ++x) cells[(45 + x / 20) * 160 + 70 + x % 20] = {1, 10, 1, 10};
        for (int frame = 0; frame < 60; ++frame) step(cells, .92f, 16000 + frame * 16, 1, out);
        if (out[1] != 20) return -24;
        step(cells, .92f, 0, 1, out);
    }
    WideEnd w;
    w.Update(5, 1000);
    if (w.end != 0) return -15;
    w.Update(5, 1000 + kWideShrinkMs);
    if (w.end < 5) return -16;
    w.Update(12, 1400);
    if (w.end < 12) return -17;
    w.Update(0, 1500);
    if (w.end < 12) return -18;
    w.Update(0, 1500 + kWideShrinkMs);
    if (w.end != 0) return -19;
#endif
    const float start = logf(kMinFocus), scale = kBins/(logf(kMaxFocus)-start);
    uint32_t bits;
    memcpy(&bits, &kMinFocus, sizeof(bits));
    for (;; ++bits) {
        float depth;
        memcpy(&depth, &bits, sizeof(depth));
        if (depth >= kMaxFocus) break;
        int exact = static_cast<int>((logf(depth)-start)*scale);
        if (BinOf(depth,start,scale) != (exact >= kBins ? kBins-1 : exact)) return 1;
    }
    return 0;
}
