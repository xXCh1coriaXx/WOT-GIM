#include "../src/config.h"
#include "../src/frame_tracker.h"
#include "../src/profiler.h"
#include "../src/tbb_opt.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <tlhelp32.h>

static CpuOptConfig g_cfg;
static volatile LONG64 g_frame = 0, g_workStart = 0;
static DWORD g_mainTid = 0;

const CpuOptConfig& GetCpuOptConfig() { return g_cfg; }
const wchar_t* GetWin64Dir() { return L"."; }
void OptLog(int, const char*, ...) {}
uint64_t GetFrameCount() { return static_cast<uint64_t>(g_frame); }
uint64_t GetCurrentFrameWorkStartQpc() { return static_cast<uint64_t>(g_workStart); }
DWORD GetMainThreadId() { return g_mainTid; }
DWORD GetRenderThreadId() { return 0; }
static DWORD g_workerTid = 0;
DWORD GetTbbWorkerThreadId(int slot) { return slot == 1 ? g_workerTid : 0; }
static DWORD WINAPI Worker(LPVOID) { Sleep(INFINITE); return 0; }
static uint64_t Now() {
    LARGE_INTEGER t;
    QueryPerformanceCounter(&t);
    return static_cast<uint64_t>(t.QuadPart);
}
uint64_t GetQpcFreq() {
    LARGE_INTEGER f;
    QueryPerformanceFrequency(&f);
    return static_cast<uint64_t>(f.QuadPart);
}

static int ThreadCount() {
    int count = 0;
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
    THREADENTRY32 entry = {};
    entry.dwSize = sizeof(entry);
    for (BOOL ok = Thread32First(snap, &entry); ok; ok = Thread32Next(snap, &entry))
        count += entry.th32OwnerProcessID == GetCurrentProcessId();
    CloseHandle(snap);
    return count;
}

// "off": Profile=0 adds no thread. "on": runs 3 ms frames with a 90 ms hitch every 100, until killed.
// "steady": the same frames, every one sampled into the .jsonl.
int main(int argc, char** argv) {
    g_mainTid = GetCurrentThreadId();
    g_cfg.spikeThresholdMs = 8.5;
    g_cfg.profileStartMs = 2.0;
    g_cfg.profileFromFrame = 60;  // the first hitch, near frame 50, must be ignored
    const bool steady = argc > 1 && strcmp(argv[1], "steady") == 0;
    g_cfg.profile = steady || (argc > 1 && strcmp(argv[1], "on") == 0);
    g_cfg.profileEveryMs = steady ? 2.0 : 0.0;
    const int before = ThreadCount();
    InitSpikeProfiler();
    if (!g_cfg.profile) {
        assert(ThreadCount() == before);
        ShutdownSpikeProfiler();
        return 0;
    }
    assert(CreateThread(nullptr, 0, Worker, nullptr, 0, &g_workerTid));
    const uint64_t freq = GetQpcFreq();
    for (int i = 0;; ++i) {
        const uint64_t start = Now();
        g_workStart = static_cast<LONG64>(start);
        g_frame = g_frame + 1;
        const uint64_t ms = i % 100 == 50 ? 90 : 3;
        while (Now() - start < freq * ms / 1000) {}
    }
}
