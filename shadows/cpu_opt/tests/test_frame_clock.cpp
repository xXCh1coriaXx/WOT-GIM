// Exercise the real Present accounting without DXGI or a game process.
#include "../src/frame_tracker.cpp"
#include <cassert>

unsigned long long GetDeferredHudUpdates() { return 0; }

int main() {
    g_renderTid = GetCurrentThreadId();
    g_invFreqMs = 0.001;
    for (unsigned i = 0; i <= 600; ++i) {
        RecordFramePresent(100 + 6000 * i, 1100 + 6000 * i);
        assert(GetFrameCount() == i + 1 && g_writeIdx == 0);
    }
    assert(!g_frames && GetCurrentFrameWorkStartQpc() == 3601100);
    FrameRecord row{};
    g_writeIdx = 0;
    g_frames = &row;
    RecordFramePresent(3606100, 3607100);
    assert(GetFrameCount() == 602 && g_writeIdx == 1 && row.idx == 0);
    assert(row.workMs == 5 && row.presentMs == 1 && row.frameMs == 6);
    // No main thread here (its id and handle are unset), so nothing is charged to it or to a render thread yet.
    assert(row.mainCycles == 0 && row.renderCycles == 0 && row.mainCore == -1);
    g_writeIdx = 0;
    RecordFramePresent(3612100, 3613100);
    assert(row.renderCycles > 0);  // this thread, known as the render thread since the last frame
}
