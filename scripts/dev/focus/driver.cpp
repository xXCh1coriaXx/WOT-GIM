#include <chrono>
static FocusPull pull;
extern "C" __declspec(dllexport) double step(Cell* grid, float tan, unsigned now,
                                           int repeat, float* out) {
    if (!now) pull = FocusPull();
    auto start = std::chrono::steady_clock::now();
    for (int n = 0; n < repeat; ++n) {
        float a = 0, b = 0;
        bool tank = false;
        PickBand(grid, 160, 90, tan, &a, &b, &tank);
        pull.Update(a, b, tank, now + 10000 + n * 16, false);
        for (int i = 0; i < 3; ++i) {
            if (!SniperSlice(i, tan, .25f, 600, 600, pull.smoothNear, pull.smoothFar,
                             out + 2*i, out + 2*i+1)) return -1;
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
    float a, b;
    if (SniperSlice(0, .4f, .25f, 600, 600, 30, 60, &a, &b)) return -1;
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
