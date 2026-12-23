#pragma once
#include <stdint.h>

// Decides when a HUD update may wait for a later frame. Pure logic: main thread only, times in ms.
namespace ui_pacer {

constexpr double kSpikeMarginMs = 0.6;     // above normal work for this to count as a spike
constexpr double kSpikeFloorMs = 3.0;      // cheap frames never defer
constexpr double kBaselineStepMs = 0.02;   // per update, so lone spikes barely move the baseline
constexpr double kMaxDeferMs = 40.0;       // plus the frame before and after: about 50 ms at 165 FPS
constexpr float kMaxCatchUpSec = 0.033f;

// Normal frame work when a HUD movie updates. Follows a lasting load change. One per movie:
// a later movie's figure includes the cost of those updated before it.
struct Baseline {
    double ms = 0.0;

    void Observe(double workMs) {
        if (ms <= 0.0) {
            ms = workMs;
        } else {
            const double diff = workMs - ms;
            ms += diff > kBaselineStepMs ? kBaselineStepMs : diff < -kBaselineStepMs ? -kBaselineStepMs : diff;
        }
    }
    bool IsSpike(double workMs) const {
        return ms > 0.0 && workMs >= kSpikeFloorMs && workMs >= ms + kSpikeMarginMs;
    }
};

struct Deferral {
    bool active = false;
    double sinceMs = 0.0;
    float pendingDt = 0.0f;

    // Once the limit is reached, updates run every frame until the spike ends, so load cannot cause a beat.
    bool ShouldDefer(bool spike, double nowMs) {
        if (!spike) {
            active = false;
            return false;
        }
        if (!active) {
            active = true;
            sinceMs = nowMs;
        }
        return nowMs - sinceMs < kMaxDeferMs;
    }
    // Animation time for an update that runs. Whatever exceeds the catch-up limit stays pending.
    float TakeDt(float dt) {
        const float total = dt + pendingDt;
        const float limit = dt > kMaxCatchUpSec ? dt : kMaxCatchUpSec;
        const float step = total < limit ? total : limit;
        pendingDt = total - step;
        return step;
    }
};

} // namespace ui_pacer
