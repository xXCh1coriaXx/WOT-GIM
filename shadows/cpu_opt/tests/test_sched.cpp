// Which scheduling levers are on, from the INI and the CPU layout.
#include "../src/config.h"
#include "../src/os_sched.h"
#include <assert.h>
#include <stdio.h>

static constexpr CpuTopology kHybrid{{}, 6, 6, 12, 0x3f, 0x3ffc0};  // 6 P + 12 E cores
static constexpr CpuTopology kSmt{{}, 12, 6, 0, 0xfff, 0};          // 6 cores with SMT
static constexpr int kBoth = kSchedMain | kSchedRender;

static bool Is(const SchedPolicy& p, int priority, int mmcss, bool pinMainRender, bool pinWorkers) {
    return p.priority == priority && p.mmcss == mmcss && p.pinMainRender == pinMainRender && p.pinWorkers == pinWorkers;
}

static SchedPolicy FromIni(const char* text, const CpuTopology& topo) {
    const wchar_t* path = L"sched_test.ini";
    FILE* f = _wfopen(path, L"wb");
    assert(f);
    fputs(text, f);
    fclose(f);
    // Each case starts from the defaults: the parser only overrides what the file names.
    ParseCpuOptIni(L"sched_reset.ini");
    ParseCpuOptIni(path);
    return ResolveSchedPolicy(GetCpuOptConfig(), topo);
}

int main() {
    CpuOptConfig cfg;
    assert(Is(ResolveSchedPolicy(cfg, kHybrid), kBoth, kBoth, true, true));
    assert(Is(ResolveSchedPolicy(cfg, kSmt), kBoth, kBoth, false, false));  // the P core set is every processor
    cfg.pinThreads = 1;
    assert(Is(ResolveSchedPolicy(cfg, kHybrid), kBoth, kBoth, true, true));
    cfg.pinThreads = 0;  // as before: the render command thread keeps priority and MMCSS
    assert(Is(ResolveSchedPolicy(cfg, kHybrid), kSchedRender, kSchedRender, false, false));
    cfg.mmcss = kBoth;
    cfg.pinMainRender = 1;
    assert(Is(ResolveSchedPolicy(cfg, kHybrid), kSchedRender, kBoth, true, false));

    FILE* reset = _wfopen(L"sched_reset.ini", L"wb");
    assert(reset);
    fputs("PinThreads=auto\nThreadPriority=auto\nMmcss=auto\nPinMainRender=auto\nPinTbbWorkers=auto\n"
          "ProcessPriority=auto\nTbbSpin=auto\nTbbWorkerPriority=auto\n", reset);
    fclose(reset);

    assert(Is(FromIni("[CpuOpt]\nThreadPriority=main\nMmcss=render\nPinTbbWorkers=0\n", kHybrid),
              kSchedMain, kSchedRender, true, false));
    assert(Is(FromIni("ThreadPriority=0\nMmcss=1\nPinMainRender=1\n", kSmt), 0, kBoth, true, false));
    assert(Is(FromIni("PinThreads=0\n", kHybrid), kSchedRender, kSchedRender, false, false));
    FromIni("ProcessPriority=0\nTbbSpin=0\nTbbWorkerPriority=1\nProfileEveryMs=4\n", kSmt);
    const CpuOptConfig& read = GetCpuOptConfig();
    assert(read.processPriority == 0 && read.tbbSpin == 0 && read.tbbWorkerPriority == 1 && read.profileEveryMs == 4.0);
}
