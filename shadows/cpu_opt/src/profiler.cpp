#include "profiler.h"
#include "config.h"
#include "frame_tracker.h"
#include "tbb_opt.h"

#include <intrin.h>
#define PSAPI_VERSION 2  // EnumProcessModules from kernel32, no psapi.dll import
#include <psapi.h>
#include <stdio.h>
#include <string.h>

// Two modes. By default only frames that reach SpikeThresholdMs are kept, in wot_cpu_opt_profile.json, rewritten
// every few seconds. With ProfileEveryMs above 0 every frame is sampled at that interval and the samples are appended
// to wot_cpu_opt_profile.jsonl. Both name each thread's CPU cycles, so a waiting thread can be told from a busy one.

namespace {

static HANDLE g_profThread = nullptr;
static HANDLE g_saveThread = nullptr;
static HANDLE g_profStop = nullptr;

struct PyFrameInfo {
    char func[48];
    char file[64];
};

static constexpr int kMaxDepth = 20;
static constexpr int kMaxPyDepth = 12;
static constexpr const char* kRoles[] = {"main", "render", "worker"};

// SYSTEM_THREAD_INFORMATION, what NtQueryInformationThread class 40 returns.
struct ThreadInfo {
    LARGE_INTEGER kernelTime, userTime, createTime;
    ULONG waitTime;
    PVOID startAddress;
    HANDLE processId, threadId;
    LONG priority, basePriority;
    ULONG contextSwitches, state, waitReason;
};
static_assert(sizeof(ThreadInfo) == 0x50);

struct Sample {
    uint64_t frameIdx;
    uint64_t qpc;
    uint64_t cycles;  // the thread's CPU cycles so far
    double elapsedMs;
    DWORD tid;
    uint32_t switches;   // the thread's context switches so far
    uint16_t pausedUs;   // how long the thread was suspended for this sample
    uint8_t state;       // 1 ready, 2 running, 5 waiting; 255 unknown
    uint8_t waitReason;  // only while waiting
    uint8_t priority;    // current, with any boost
    uint8_t role;
    uint8_t depth;
    uint8_t pyDepth;
    uint16_t py[kMaxPyDepth];  // g_pyNames
    uint64_t rips[kMaxDepth];
};

static constexpr int kMaxSamples = 262144;    // a ring when every frame is sampled: saved every few seconds
static constexpr int kMaxPollsPerFrame = 128;  // about 1 ms apart, so a 75 ms hitch is covered to its end
static constexpr DWORD kSaveIntervalMs = 5000;
static constexpr int kMaxPyNames = 8192;
static constexpr int kMaxModules = 256;

static Sample* g_samples = nullptr;
static bool g_ring = false;
static int g_sampleCount = 0;             // profiler thread only
static volatile LONG g_keptSamples = 0;   // samples below this never change; the save thread reads them

static PyFrameInfo* g_pyNames = nullptr;  // written by the profiler thread before a kept sample refers to it
static int g_pyNameCount = 0;

struct Module {
    HMODULE handle;
    char key[64];
    char path[MAX_PATH * 2];
    bool written;  // to the .jsonl
};
static Module* g_modules = nullptr;  // save thread only
static int g_moduleCount = 0;

static uint64_t g_tsc0 = 0, g_qpc0 = 0;
using PFN_NtQueryInformationThread = LONG(NTAPI*)(HANDLE, ULONG, PVOID, ULONG, PULONG);
static PFN_NtQueryInformationThread g_queryThread = nullptr;
static void** g_pyThreadStateCurrent = nullptr;

static uint64_t Qpc() {
    LARGE_INTEGER t;
    QueryPerformanceCounter(&t);
    return static_cast<uint64_t>(t.QuadPart);
}

static double TscPerMs() {
    const uint64_t ticks = Qpc() - g_qpc0;
    const uint64_t freq = GetQpcFreq();
    return ticks && freq ? static_cast<double>(__rdtsc() - g_tsc0) / (static_cast<double>(ticks) * 1000.0 / freq) : 0.0;
}

static bool SafeReadPtr(uintptr_t addr, uintptr_t* out) {
    if (addr < 0x10000ULL) return false;
    SIZE_T n = 0;
    return ReadProcessMemory(GetCurrentProcess(), reinterpret_cast<LPCVOID>(addr), out, sizeof(*out), &n) && n == sizeof(*out);
}

static bool SafeReadPyStr(uintptr_t pyStrObj, char* out, size_t cap) {
    if (pyStrObj < 0x10000ULL || cap == 0) return false;
    SIZE_T n = 0;
    // PyStringObject.ob_sval is at +0x20 (verified against python27.dll)
    if (!ReadProcessMemory(GetCurrentProcess(), reinterpret_cast<LPCVOID>(pyStrObj + 0x20), out, cap - 1, &n) || n == 0) {
        return false;
    }
    out[cap - 1] = '\0';
    return out[0] != '\0';
}

static int CapturePythonStack(PyFrameInfo* out, int maxDepth) {
    if (!g_pyThreadStateCurrent) {
        HMODULE hPy = GetModuleHandleW(L"python27.dll");
        if (hPy) {
            g_pyThreadStateCurrent = reinterpret_cast<void**>(GetProcAddress(hPy, "_PyThreadState_Current"));
        }
    }
    if (!g_pyThreadStateCurrent) return 0;

    uintptr_t tstate = 0;
    if (!SafeReadPtr(reinterpret_cast<uintptr_t>(g_pyThreadStateCurrent), &tstate) || !tstate) return 0;

    // PyThreadState.frame = +0x10; PyFrameObject.f_back = +0x18; PyFrameObject.f_code = +0x20
    uintptr_t frame = 0;
    if (!SafeReadPtr(tstate + 0x10, &frame) || !frame) return 0;

    int depth = 0;
    while (frame && depth < maxDepth) {
        uintptr_t code = 0;
        if (!SafeReadPtr(frame + 0x20, &code) || !code) break;
        uintptr_t fnObj = 0, nmObj = 0;
        SafeReadPtr(code + 0x50, &fnObj); // co_filename
        SafeReadPtr(code + 0x58, &nmObj); // co_name

        char fnBuf[64] = "?";
        char nmBuf[48] = "?";
        if (fnObj) {
            char tmp[128] = {};
            if (SafeReadPyStr(fnObj, tmp, sizeof(tmp))) {
                const char* slash = strrchr(tmp, '/');
                const char* bslash = strrchr(tmp, '\\');
                const char* base = (slash && bslash) ? ((slash > bslash) ? slash + 1 : bslash + 1)
                                 : (slash ? slash + 1 : (bslash ? bslash + 1 : tmp));
                strncpy_s(fnBuf, sizeof(fnBuf), base, _TRUNCATE);
            }
        }
        if (nmObj) {
            SafeReadPyStr(nmObj, nmBuf, sizeof(nmBuf));
        }
        strncpy_s(out[depth].file, sizeof(out[depth].file), fnBuf, _TRUNCATE);
        strncpy_s(out[depth].func, sizeof(out[depth].func), nmBuf, _TRUNCATE);
        ++depth;

        uintptr_t nextFrame = 0;
        if (!SafeReadPtr(frame + 0x18, &nextFrame) || nextFrame == frame) break;
        frame = nextFrame;
    }
    return depth;
}

// The index of this Python function in g_pyNames, adding it if new.
static uint16_t PyNameId(const PyFrameInfo& info) {
    for (int i = 0; i < g_pyNameCount; ++i) {
        if (strcmp(g_pyNames[i].func, info.func) == 0 && strcmp(g_pyNames[i].file, info.file) == 0) {
            return static_cast<uint16_t>(i);
        }
    }
    if (g_pyNameCount == kMaxPyNames) return 0;
    g_pyNames[g_pyNameCount] = info;
    return static_cast<uint16_t>(g_pyNameCount++);
}

// What the walk needs from each loaded module, so that no system call but GetThreadContext runs while a thread is
// suspended. The modules are pinned: an unload would leave their unwind data unmapped under the walk.
struct Image {
    uintptr_t base, end;
    const RUNTIME_FUNCTION* functions;
    size_t count;
};
static constexpr int kMaxImages = 512;
static Image g_images[kMaxImages];  // profiler thread only, sorted by base
static int g_imageCount = 0;
static uintptr_t g_python = 0;      // python27.dll's base
static bool g_missed = false;       // an address outside every known module: look for new ones

static void RefreshImages() {
    HMODULE modules[kMaxImages];
    DWORD bytes = 0;
    if (!EnumProcessModules(GetCurrentProcess(), modules, sizeof(modules), &bytes)) return;
    const int found = static_cast<int>(bytes / sizeof(HMODULE));
    int count = 0;
    for (int i = 0; i < found && i < kMaxImages; ++i) {
        HMODULE pinned = nullptr;
        if (!GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_PIN,
                                reinterpret_cast<LPCWSTR>(modules[i]), &pinned) || pinned != modules[i]) {
            continue;
        }
        auto* base = reinterpret_cast<const uint8_t*>(pinned);
        auto* dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(base);
        if (dos->e_magic != IMAGE_DOS_SIGNATURE) continue;
        auto* nt = reinterpret_cast<const IMAGE_NT_HEADERS64*>(base + dos->e_lfanew);
        if (nt->Signature != IMAGE_NT_SIGNATURE || nt->OptionalHeader.Magic != IMAGE_NT_OPTIONAL_HDR64_MAGIC) continue;
        const IMAGE_DATA_DIRECTORY& dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_EXCEPTION];
        Image image = {reinterpret_cast<uintptr_t>(base), reinterpret_cast<uintptr_t>(base) + nt->OptionalHeader.SizeOfImage,
                       nullptr, 0};
        if (dir.VirtualAddress && dir.Size >= sizeof(RUNTIME_FUNCTION)) {
            image.functions = reinterpret_cast<const RUNTIME_FUNCTION*>(base + dir.VirtualAddress);
            image.count = dir.Size / sizeof(RUNTIME_FUNCTION);
        }
        int at = count++;
        for (; at > 0 && g_images[at - 1].base > image.base; --at) g_images[at] = g_images[at - 1];
        g_images[at] = image;
    }
    g_imageCount = count;
    g_python = reinterpret_cast<uintptr_t>(GetModuleHandleW(L"python27.dll"));
}

static const Image* ImageAt(uintptr_t rip) {
    int low = 0, high = g_imageCount;
    while (low < high) {
        const int mid = (low + high) / 2;
        if (rip < g_images[mid].base) high = mid;
        else if (rip >= g_images[mid].end) low = mid + 1;
        else return &g_images[mid];
    }
    return nullptr;
}

static const RUNTIME_FUNCTION* FunctionAt(const Image& image, uintptr_t rip) {
    const DWORD rva = static_cast<DWORD>(rip - image.base);
    size_t low = 0, high = image.count;
    while (low < high) {
        const size_t mid = low + (high - low) / 2;
        if (rva < image.functions[mid].BeginAddress) high = mid;
        else if (rva >= image.functions[mid].EndAddress) low = mid + 1;
        else return &image.functions[mid];
    }
    return nullptr;
}

static int CaptureThreadStack(HANDLE hThread, const NT_TIB* stack, uint64_t* outRips, int maxDepth, bool capturePy,
                              PyFrameInfo* outPy, int* outPyDepth, uint64_t* outPaused) {
    if (!hThread || !stack || maxDepth <= 0) return 0;
    CONTEXT ctx = {};
    ctx.ContextFlags = CONTEXT_FULL;
    const uint64_t before = Qpc();
    if (SuspendThread(hThread) == static_cast<DWORD>(-1)) return 0;
    int count = 0;
    bool python = false;
    if (GetThreadContext(hThread, &ctx)) {
        // The thread is stopped, so its stack and these two bounds hold still.
        const uintptr_t limit = reinterpret_cast<uintptr_t>(stack->StackLimit);
        const uintptr_t base = reinterpret_cast<uintptr_t>(stack->StackBase);
        while (count < maxDepth && ctx.Rip) {
            outRips[count++] = ctx.Rip;
            const Image* image = ImageAt(ctx.Rip);
            if (!image) g_missed = true;
            else python |= image->base == g_python;
            if (ctx.Rsp < limit || ctx.Rsp > base - sizeof(uint64_t)) break;
            const RUNTIME_FUNCTION* rf = image ? FunctionAt(*image, ctx.Rip) : nullptr;
            if (!rf) {  // a leaf: its return address is on top of the stack
                ctx.Rip = *reinterpret_cast<const uint64_t*>(ctx.Rsp);
                ctx.Rsp += 8;
            } else {
                void* handlerData = nullptr;
                DWORD64 establisherFrame = 0;
                RtlVirtualUnwind(UNW_FLAG_NHANDLER, image->base, ctx.Rip, const_cast<PRUNTIME_FUNCTION>(rf), &ctx,
                                 &handlerData, &establisherFrame, nullptr);
            }
        }
    }
    // Only for stacks inside Python: reading its frames costs many calls.
    if (capturePy && python && outPy && outPyDepth) *outPyDepth = CapturePythonStack(outPy, kMaxPyDepth);
    ResumeThread(hThread);
    *outPaused = Qpc() - before;
    return count;
}

// The thread's TEB starts with its stack bounds.
static const NT_TIB* StackOf(HANDLE hThread) {
    struct {
        LONG exitStatus;
        const NT_TIB* teb;
        PVOID unused[4];
    } basic = {};
    return g_queryThread && g_queryThread(hThread, 0, &basic, sizeof(basic), nullptr) >= 0 ? basic.teb : nullptr;
}

// Adds one sample of a thread. False when it could not be read or the buffer is full.
static bool Capture(HANDLE hThread, const NT_TIB* stack, DWORD tid, uint8_t role, uint64_t frameIdx, uint64_t qpc,
                    double elapsedMs) {
    if (!hThread || (!g_ring && g_sampleCount >= kMaxSamples)) return false;
    Sample& s = g_samples[g_sampleCount % kMaxSamples];
    PyFrameInfo py[kMaxPyDepth] = {};
    int pyDepth = 0;
    ThreadInfo info = {};  // read before the thread is suspended, so the state is its own
    const bool known = g_queryThread && g_queryThread(hThread, 40, &info, sizeof(info), nullptr) >= 0;
    uint64_t paused = 0;
    const int depth = CaptureThreadStack(hThread, stack, s.rips, kMaxDepth, role == 0, py, &pyDepth, &paused);
    if (depth <= 0) return false;
    const uint64_t pausedUs = paused * 1000000 / GetQpcFreq();
    ULONG64 cycles = 0;
    QueryThreadCycleTime(hThread, &cycles);
    s.frameIdx = frameIdx;
    s.qpc = qpc;
    s.cycles = cycles;
    s.elapsedMs = elapsedMs;
    s.tid = tid;
    s.switches = info.contextSwitches;
    s.pausedUs = static_cast<uint16_t>(pausedUs > 0xffff ? 0xffff : pausedUs);
    s.state = known ? static_cast<uint8_t>(info.state) : 255;
    s.waitReason = static_cast<uint8_t>(info.waitReason);
    s.priority = static_cast<uint8_t>(info.priority);
    s.role = role;
    s.depth = static_cast<uint8_t>(depth);
    s.pyDepth = static_cast<uint8_t>(pyDepth);
    for (int i = 0; i < pyDepth; ++i) s.py[i] = PyNameId(py[i]);
    ++g_sampleCount;
    return true;
}

static DWORD WINAPI ProfilerThread(LPVOID) {
    const double everyMs = GetCpuOptConfig().profileEveryMs;
    const double threshMs = GetCpuOptConfig().spikeThresholdMs;
    const double startCfg = GetCpuOptConfig().profileStartMs;
    const double startMs = (startCfg > 0.0 && startCfg < threshMs) ? startCfg : threshMs;
    const uint64_t fromFrame = static_cast<uint64_t>(GetCpuOptConfig().profileFromFrame);
    const uint64_t freq = GetQpcFreq();
    const double invFreqMs = (freq > 0) ? (1000.0 / static_cast<double>(freq)) : 0.0;
    constexpr DWORD kAccess = THREAD_SUSPEND_RESUME | THREAD_GET_CONTEXT | THREAD_QUERY_INFORMATION;

    HANDLE hMain = nullptr;
    HANDLE hRender = nullptr;
    DWORD lastRenderTid = 0;
    HANDLE hWorkers[kMaxTbbWorkers] = {};
    DWORD workerTids[kMaxTbbWorkers] = {};
    const NT_TIB* mainStack = nullptr;
    const NT_TIB* renderStack = nullptr;
    const NT_TIB* workerStacks[kMaxTbbWorkers] = {};
    uint64_t refreshed = 0;

    uint64_t lastFrameSampled = 0;
    int pollsThisFrame = 0;
    uint32_t random = 0x9E3779B9u;

    // Wake close to the work threshold. A 1 ms polling interval misses short overruns.
    HANDLE timer = CreateWaitableTimerExW(nullptr, nullptr, CREATE_WAITABLE_TIMER_HIGH_RESOLUTION, TIMER_ALL_ACCESS);
    HANDLE waits[] = {g_profStop, timer};
    double delayMs = 1.0;
    for (;;) {
        LARGE_INTEGER due;
        due.QuadPart = -static_cast<LONGLONG>(delayMs * 10000.0);
        if (timer && SetWaitableTimer(timer, &due, 0, nullptr, nullptr, FALSE)) {
            if (WaitForMultipleObjects(2, waits, FALSE, INFINITE) != WAIT_OBJECT_0 + 1) break;
        } else if (WaitForSingleObject(g_profStop, 1) != WAIT_TIMEOUT) break;
        delayMs = 1.0;
        if (!hMain && GetMainThreadId() != 0) {
            hMain = OpenThread(kAccess, FALSE, GetMainThreadId());
            mainStack = hMain ? StackOf(hMain) : nullptr;
        }
        DWORD rTid = GetRenderThreadId();
        if (rTid != 0 && rTid != GetMainThreadId() && rTid != lastRenderTid) {
            if (hRender) CloseHandle(hRender);
            hRender = OpenThread(kAccess, FALSE, rTid);
            renderStack = hRender ? StackOf(hRender) : nullptr;
            lastRenderTid = rTid;
        }

        uint64_t wStart = GetCurrentFrameWorkStartQpc();
        uint64_t fIdx = GetFrameCount();
        if (wStart == 0 || fIdx < fromFrame) continue;

        const uint64_t now = Qpc();
        double elapsedMs = static_cast<double>(now - wStart) * invFreqMs;
        if (everyMs > 0.0) {
            random ^= random << 13;
            random ^= random >> 17;
            random ^= random << 5;
            delayMs = everyMs * (0.5 + (random % 1024) / 1024.0);  // jittered, so frames are not sampled in step
        } else {
            if (elapsedMs < startMs) {
                // Allow the normal 165 Hz Present (6.06 ms) to return before suspending either thread.
                delayMs = startMs - elapsedMs + 0.12;
                continue;
            }
            if (fIdx != lastFrameSampled) {
                lastFrameSampled = fIdx;
                pollsThisFrame = 0;
                g_sampleCount = g_keptSamples;  // drop a previous frame that ended below the threshold
            }
            if (pollsThisFrame >= kMaxPollsPerFrame) continue;
            ++pollsThisFrame;
        }
        if (!g_ring && g_sampleCount + 2 + kMaxTbbWorkers > kMaxSamples) continue;

        if (!g_imageCount || (g_missed && now - refreshed > freq)) {  // at most once a second
            RefreshImages();
            g_missed = false;
            refreshed = now;
        }

        // In spike mode a thread is read only while the same frame is still running.
        const auto sameFrame = [&] {
            return everyMs > 0.0 || (GetFrameCount() == fIdx && GetCurrentFrameWorkStartQpc() == wStart);
        };
        Capture(hMain, mainStack, GetMainThreadId(), 0, fIdx, now, elapsedMs);
        if (sameFrame()) Capture(hRender, renderStack, lastRenderTid, 1, fIdx, now, elapsedMs);
        for (int w = 0; w < kMaxTbbWorkers; ++w) {
            const DWORD tid = GetTbbWorkerThreadId(w);
            if (tid != workerTids[w]) {
                if (hWorkers[w]) CloseHandle(hWorkers[w]);
                hWorkers[w] = tid ? OpenThread(kAccess, FALSE, tid) : nullptr;
                workerStacks[w] = hWorkers[w] ? StackOf(hWorkers[w]) : nullptr;
                workerTids[w] = tid;
            }
            if (sameFrame()) Capture(hWorkers[w], workerStacks[w], tid, 2, fIdx, now, elapsedMs);
        }
        if (everyMs > 0.0 || elapsedMs >= threshMs) InterlockedExchange(&g_keptSamples, g_sampleCount);
        else if (threshMs - elapsedMs < 1.0) delayMs = threshMs - elapsedMs + 0.12;  // a poll just past it keeps short overruns
    }

    if (timer) CloseHandle(timer);
    if (hMain) CloseHandle(hMain);
    if (hRender) CloseHandle(hRender);
    for (HANDLE h : hWorkers) {
        if (h) CloseHandle(h);
    }
    return 0;
}

static void WriteEscaped(FILE* f, const char* text) {
    for (const char* p = text; *p; ++p) {
        const unsigned char c = static_cast<unsigned char>(*p);
        if (c == '"' || c == '\\') fputc('\\', f);
        if (c >= 0x20 && c < 0x7f) fputc(c, f);
    }
}

// The module that holds an address, named by its file name, with a suffix if two files share it.
static const Module* ModuleOf(uint64_t rip) {
    HMODULE handle = nullptr;
    if (!GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                            reinterpret_cast<LPCWSTR>(static_cast<uintptr_t>(rip)), &handle) || !handle) {
        return nullptr;
    }
    for (int i = 0; i < g_moduleCount; ++i) {
        if (g_modules[i].handle == handle) return &g_modules[i];
    }
    if (g_moduleCount == kMaxModules) return nullptr;
    Module& m = g_modules[g_moduleCount];
    wchar_t path[MAX_PATH] = {};
    GetModuleFileNameW(handle, path, MAX_PATH);
    const wchar_t* base = wcsrchr(path, L'\\');
    base = base ? (base + 1) : path;
    m.handle = handle;
    m.written = false;
    WideCharToMultiByte(CP_UTF8, 0, path, -1, m.path, sizeof(m.path), nullptr, nullptr);
    char name[48] = {};
    WideCharToMultiByte(CP_UTF8, 0, base, -1, name, sizeof(name) - 1, nullptr, nullptr);
    int same = 1;
    for (int i = 0; i < g_moduleCount; ++i) {
        same += _strnicmp(g_modules[i].key, name, strlen(name)) == 0 &&
                (g_modules[i].key[strlen(name)] == '\0' || g_modules[i].key[strlen(name)] == '~');
    }
    if (same > 1) _snprintf_s(m.key, sizeof(m.key), _TRUNCATE, "%s~%d", name, same);
    else strcpy_s(m.key, sizeof(m.key), name);
    ++g_moduleCount;
    return &m;
}

static void WriteSample(FILE* f, const Sample& s) {
    fprintf(f, "{\"frame\": %llu, \"qpc\": %llu, \"elapsed_ms\": %.2f, \"tid\": %lu, \"role\": \"%s\", \"cycles\": %llu, "
               "\"switches\": %u, \"state\": %u, \"wait\": %u, \"priority\": %u, \"paused_us\": %u, \"stack\": [",
            static_cast<unsigned long long>(s.frameIdx), static_cast<unsigned long long>(s.qpc), s.elapsedMs,
            static_cast<unsigned long>(s.tid), kRoles[s.role], static_cast<unsigned long long>(s.cycles), s.switches,
            s.state, s.waitReason, s.priority, s.pausedUs);
    for (int j = 0; j < s.depth; ++j) {
        const Module* m = ModuleOf(s.rips[j]);
        fprintf(f, "%s\"", j ? ", " : "");
        WriteEscaped(f, m ? m->key : "<unknown>");
        fprintf(f, "+0x%llx\"", static_cast<unsigned long long>(
            m ? s.rips[j] - reinterpret_cast<uintptr_t>(m->handle) : s.rips[j]));
    }
    fprintf(f, "], \"py_stack\": [");
    for (int j = 0; j < s.pyDepth; ++j) {
        fprintf(f, "%s\"", j ? ", " : "");
        WriteEscaped(f, g_pyNames[s.py[j]].file);
        fputc(':', f);
        WriteEscaped(f, g_pyNames[s.py[j]].func);
        fputc('"', f);
    }
    fprintf(f, "]}");
}

static void OutputPath(wchar_t (&path)[MAX_PATH], const wchar_t* name) {
    _snwprintf_s(path, MAX_PATH, _TRUNCATE, L"%s\\%s", GetWin64Dir(), name);
}

// A kill can land mid-write, so readers only ever see a finished file.
static bool WriteProfileJson(int count) {
    wchar_t outPath[MAX_PATH] = {};
    wchar_t tmpPath[MAX_PATH] = {};
    OutputPath(outPath, L"wot_cpu_opt_profile.json");
    OutputPath(tmpPath, L"wot_cpu_opt_profile.json.tmp");
    FILE* f = _wfopen(tmpPath, L"wb");
    if (!f) return false;
    fprintf(f, "{\n  \"qpc_freq\": %llu,\n  \"tsc_per_ms\": %.0f,\n  \"sample_count\": %d,\n  \"samples\": [\n",
            static_cast<unsigned long long>(GetQpcFreq()), TscPerMs(), count);
    for (int i = 0; i < count; ++i) {
        fputs("    ", f);
        WriteSample(f, g_samples[i]);
        fprintf(f, "%s\n", (i + 1 < count) ? "," : "");
    }
    fprintf(f, "  ],\n  \"modules\": {");
    for (int i = 0; i < g_moduleCount; ++i) {
        fprintf(f, "%s\n    \"", i ? "," : "");
        WriteEscaped(f, g_modules[i].key);
        fputs("\": \"", f);
        WriteEscaped(f, g_modules[i].path);
        fputc('"', f);
    }
    fprintf(f, "\n  }\n}\n");
    const bool written = !ferror(f);
    if (fclose(f) != 0 || !written) return false;
    return MoveFileExW(tmpPath, outPath, MOVEFILE_REPLACE_EXISTING) != FALSE;
}

// Appends samples [from, to). A module's line comes before the first sample that names it.
static bool AppendProfileLines(FILE* f, int from, int to) {
    for (int i = from; i < to; ++i) {
        const Sample& s = g_samples[i % kMaxSamples];
        for (int j = 0; j < s.depth; ++j) {
            const Module* found = ModuleOf(s.rips[j]);
            if (!found || found->written) continue;
            Module& m = g_modules[found - g_modules];
            fputs("{\"module\": \"", f);
            WriteEscaped(f, m.key);
            fputs("\", \"path\": \"", f);
            WriteEscaped(f, m.path);
            fputs("\"}\n", f);
            m.written = true;
        }
        WriteSample(f, s);
        fputc('\n', f);
    }
    return fflush(f) == 0 && !ferror(f);
}

// A separate thread, so a hitch during a save is still sampled. A normal game exit kills the process
// without a DLL unload, so the periodic save is the one that counts.
static DWORD WINAPI SaveThread(LPVOID) {
    const double everyMs = GetCpuOptConfig().profileEveryMs;
    FILE* lines = nullptr;
    if (everyMs > 0.0) {
        wchar_t path[MAX_PATH] = {};
        OutputPath(path, L"wot_cpu_opt_profile.jsonl");
        lines = _wfopen(path, L"wb");
    }
    int saved = everyMs > 0.0 ? 0 : -1;
    bool header = false;
    bool stopping = false;
    while (!stopping) {
        stopping = WaitForSingleObject(g_profStop, kSaveIntervalMs) != WAIT_TIMEOUT;
        const int count = static_cast<int>(g_keptSamples);
        if (everyMs <= 0.0) {
            if (count != saved && WriteProfileJson(count)) saved = count;
        } else if (lines && count != saved) {
            if (!header) {  // only now: the TSC rate needs some seconds behind it
                fprintf(lines, "{\"qpc_freq\": %llu, \"tsc_per_ms\": %.0f, \"every_ms\": %.2f}\n",
                        static_cast<unsigned long long>(GetQpcFreq()), TscPerMs(), everyMs);
                header = true;
            }
            if (AppendProfileLines(lines, saved, count)) saved = count;
        }
    }
    if (lines) fclose(lines);
    OptLog(1, "Wrote %d profiler stack samples", saved);
    return 0;
}

} // namespace

void InitSpikeProfiler() {
    if (!GetCpuOptConfig().profile) return;
    g_samples = static_cast<Sample*>(
        VirtualAlloc(nullptr, kMaxSamples * sizeof(Sample), MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE));
    g_pyNames = static_cast<PyFrameInfo*>(
        VirtualAlloc(nullptr, kMaxPyNames * sizeof(PyFrameInfo), MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE));
    g_modules = static_cast<Module*>(
        VirtualAlloc(nullptr, kMaxModules * sizeof(Module), MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE));
    if (!g_samples || !g_pyNames || !g_modules) return;
    g_ring = GetCpuOptConfig().profileEveryMs > 0.0;
    if (HMODULE ntdll = GetModuleHandleW(L"ntdll.dll")) {
        g_queryThread = reinterpret_cast<PFN_NtQueryInformationThread>(GetProcAddress(ntdll, "NtQueryInformationThread"));
    }
    g_tsc0 = __rdtsc();
    g_qpc0 = Qpc();
    g_profStop = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    g_profThread = CreateThread(nullptr, 0, ProfilerThread, nullptr, 0, nullptr);
    g_saveThread = CreateThread(nullptr, 0, SaveThread, nullptr, 0, nullptr);
    if (g_profThread) {
        SetThreadPriority(g_profThread, THREAD_PRIORITY_HIGHEST);
    }
    if (g_saveThread) SetThreadPriority(g_saveThread, THREAD_PRIORITY_BELOW_NORMAL);
    OptLog(1, "Profiler started (threshold=%.1f ms, every=%.1f ms)", GetCpuOptConfig().spikeThresholdMs,
           GetCpuOptConfig().profileEveryMs);
}

void ShutdownSpikeProfiler() {
    if (!g_profStop) return;
    SetEvent(g_profStop);
    HANDLE* const threads[] = {&g_profThread, &g_saveThread};
    for (HANDLE* thread : threads) {
        if (!*thread) continue;
        WaitForSingleObject(*thread, 2000);
        CloseHandle(*thread);
        *thread = nullptr;
    }
    CloseHandle(g_profStop);
    g_profStop = nullptr;
    VirtualFree(g_samples, 0, MEM_RELEASE);
    VirtualFree(g_pyNames, 0, MEM_RELEASE);
    VirtualFree(g_modules, 0, MEM_RELEASE);
    g_samples = nullptr;
    g_pyNames = nullptr;
    g_modules = nullptr;
}
