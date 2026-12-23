#include "../src/ui_pacer.h"
#include <cassert>
#include <cmath>
#include <initializer_list>

using namespace ui_pacer;

struct Sim {
    Baseline base;
    Deferral d;
    double now = 0, lastRun = 0, maxLag = 0, inDt = 0, outDt = 0;
    int deferred = 0;
    bool Frame(double work, double frameMs = 6.06) {
        now += frameMs;
        base.Observe(work);
        const float dt = static_cast<float>(frameMs / 1000.0);
        inDt += dt;
        if (d.ShouldDefer(base.IsSpike(work), now)) {
            d.pendingDt += dt;
            ++deferred;
            return true;
        }
        const float step = d.TakeDt(dt);
        assert(step >= dt && step <= (dt > kMaxCatchUpSec ? dt : kMaxCatchUpSec));
        outDt += step;
        if (now - lastRun > maxLag) maxLag = now - lastRun;
        lastRun = now;
        return false;
    }
};

int main() {
    // Steady load never defers, below and above the old fixed 3.8/5.2 ms limits.
    for (double work : {2.0, 4.5, 5.5, 9.0}) {
        Sim s;
        for (int i = 0; i < 2000; ++i) assert(!s.Frame(work));
    }
    // Lone spikes defer once and barely move the baseline.
    {
        Sim s;
        for (int i = 1; i <= 2000; ++i) assert(s.Frame(i % 50 ? 4.5 : 9.0) == (i % 50 == 0));
        assert(std::fabs(s.base.ms - 4.5) < 0.03);
        assert(std::fabs(s.inDt - s.outDt - s.d.pendingDt) < 1e-3);
    }
    // A lasting load step defers for at most the limit, then runs every frame.
    {
        Sim s;
        for (int i = 0; i < 500; ++i) s.Frame(4.0);
        int lastDefer = 0;
        for (int i = 0; i < 1000; ++i) if (s.Frame(7.0)) lastDefer = i;
        assert(lastDefer < 8 && s.deferred == lastDefer + 1);
        assert(s.maxLag <= 50.0 + 6.06);
        assert(!s.base.IsSpike(7.0));
        assert(s.d.pendingDt < 1e-6f && std::fabs(s.inDt - s.outDt) < 1e-3);
    }
    // Eight movies in one frame, each starting after the ones before it: no false spikes,
    // and in a real spike each waits for at most the limit.
    {
        Sim movie[8];
        for (int i = 0; i < 1000; ++i)
            for (int m = 0; m < 8; ++m) assert(!movie[m].Frame(4.0 + 0.2 * m));
        for (int m = 0; m < 8; ++m) assert(movie[m].Frame(7.0 + 0.2 * m));
        for (int i = 0; i < 100; ++i)
            for (int m = 0; m < 8; ++m) movie[m].Frame(7.0 + 0.2 * m);
        for (const Sim& s : movie) assert(s.deferred <= 8 && s.maxLag <= 50.0 + 6.06);
    }
    // Slow frames keep their own dt, a paused clock adds none, cheap spikes do not count.
    {
        Deferral d;
        d.pendingDt = 0.02f;
        assert(d.TakeDt(0.1f) == 0.1f && std::fabs(d.pendingDt - 0.02f) < 1e-6f);
        assert(std::fabs(d.TakeDt(0.0f) - 0.02f) < 1e-6f && d.pendingDt == 0.0f);
        Baseline b;
        assert(!b.IsSpike(20.0));
        b.Observe(1.0);
        assert(!b.IsSpike(2.9) && b.IsSpike(3.0));
        b.Observe(9.0);
        assert(std::fabs(b.ms - 1.02) < 1e-9);
    }
}
