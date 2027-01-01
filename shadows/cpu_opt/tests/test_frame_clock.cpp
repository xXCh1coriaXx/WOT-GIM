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

    // With IoTrace each row has as many values as the header; without it nothing is added.
    g_csvFile = fopen("frames.csv", "wb");
    FlushFramesToCsv();
    assert(ftell(g_csvFile) > 0 && InitIoTrace(GetCurrentThreadId(), 4));
    g_ioTrace = true;
    IoTraceCsvHeader(g_csvFile);
    fputc('\n', g_csvFile);
    FrameRecord rows[2] = {row};
    g_frames = rows;
    RecordFramePresent(3632100, 3633100);  // 20 ms: also takes the way to the log
    assert(g_writeIdx == 2 && rows[1].frameMs == 20);
    FlushFramesToCsv();
    fclose(g_csvFile);
    FILE* csv = fopen("frames.csv", "rb");
    int commas[3] = {}, line = 0;
    for (int c; (c = fgetc(csv)) != EOF;) {
        if (c == '\n') ++line;
        else if (c == ',' && line < 3) ++commas[line];
    }
    fclose(csv);
    assert(line == 3 && commas[0] == 8 && commas[2] == commas[0] + commas[1] && commas[1] == 51);
}
