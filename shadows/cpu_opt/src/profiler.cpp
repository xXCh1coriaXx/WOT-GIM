#include "profiler.h"
#include "config.h"
#include "frame_tracker.h"
#include "tbb_opt.h"

#include <stdio.h>
#include <string.h>

namespace {

static HANDLE g_profThread = nullptr;
static HANDLE g_saveThread = nullptr;
static HANDLE g_profStop = nullptr;

struct StackEntry {
    char modName[48];
    uint64_t rva;
};

struct PyFrameInfo {
    char func[48];
    char file[64];
};

static constexpr int kMaxPyDepth = 12;

struct SpikeSample {
    uint64_t frameIdx;
    uint64_t qpc;
    double elapsedMs;
    DWORD tid;
    const char* role;
    int depth;
    StackEntry frames[20];
    int pyDepth;
    PyFrameInfo pyFrames[kMaxPyDepth];
};

static constexpr int kMaxSpikeSamples = 65536;
static constexpr int kMaxPollsPerFrame = 128;  // about 1 ms apart, so a 75 ms hitch is covered to its end
static constexpr DWORD kSaveIntervalMs = 5000;
static SpikeSample* g_samples = nullptr;
static int g_sampleCount = 0;             // profiler thread only
static volatile LONG g_keptSamples = 0;   // samples below this never change; the save thread reads them

static void** g_pyThreadStateCurrent = nullptr;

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

static void FormatModuleRva(DWORD64 rip, char* outMod, size_t outModCap, uint64_t* outRva) {
    HMODULE hMod = nullptr;
    if (GetModuleHandleExW(
            GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
            reinterpret_cast<LPCWSTR>(static_cast<uintptr_t>(rip)),
            &hMod) && hMod) {
        wchar_t path[MAX_PATH] = {};
        GetModuleFileNameW(hMod, path, MAX_PATH);
        const wchar_t* base = wcsrchr(path, L'\\');
        base = base ? (base + 1) : path;
        WideCharToMultiByte(CP_UTF8, 0, base, -1, outMod, static_cast<int>(outModCap), nullptr, nullptr);
        *outRva = static_cast<uint64_t>(rip - reinterpret_cast<uintptr_t>(hMod));
    } else {
        strcpy_s(outMod, outModCap, "<unknown>");
        *outRva = rip;
    }
}

// Lock-free PE .pdata binary search so we never invoke RtlLookupFunctionEntry
// (which acquires internal loader/dynamic-function-table locks) while a game
// thread is suspended.
static PRUNTIME_FUNCTION LookupPdataLockFree(DWORD64 rip, DWORD64* outImgBase) {
    if (!rip || !outImgBase) return nullptr;
    MEMORY_BASIC_INFORMATION mbi = {};
    if (VirtualQuery(reinterpret_cast<LPCVOID>(rip), &mbi, sizeof(mbi)) == 0 ||
        !mbi.AllocationBase || mbi.Type != MEM_IMAGE) {
        return nullptr;
    }
    auto* base = static_cast<const uint8_t*>(mbi.AllocationBase);
    auto* dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(base);
    if (dos->e_magic != IMAGE_DOS_SIGNATURE || dos->e_lfanew < 0 || dos->e_lfanew > 0x10000) {
        return nullptr;
    }
    auto* nt = reinterpret_cast<const IMAGE_NT_HEADERS64*>(base + dos->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE ||
        nt->OptionalHeader.Magic != IMAGE_NT_OPTIONAL_HDR64_MAGIC) {
        return nullptr;
    }
    const IMAGE_DATA_DIRECTORY& dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_EXCEPTION];
    if (!dir.VirtualAddress || dir.Size < sizeof(RUNTIME_FUNCTION)) {
        return nullptr;
    }
    const DWORD64 imgBase = reinterpret_cast<DWORD64>(base);
    if (rip < imgBase) return nullptr;
    const DWORD rva = static_cast<DWORD>(rip - imgBase);
    auto* table = reinterpret_cast<const RUNTIME_FUNCTION*>(base + dir.VirtualAddress);
    size_t lo = 0;
    size_t hi = dir.Size / sizeof(RUNTIME_FUNCTION);
    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        const RUNTIME_FUNCTION& entry = table[mid];
        if (rva < entry.BeginAddress) {
            hi = mid;
        } else if (rva >= entry.EndAddress) {
            lo = mid + 1;
        } else {
            *outImgBase = imgBase;
            return const_cast<PRUNTIME_FUNCTION>(&table[mid]);
        }
    }
    return nullptr;
}

static int CaptureThreadStack(HANDLE hThread, uint64_t* outRips, int maxDepth, bool capturePy, PyFrameInfo* outPy, int* outPyDepth) {
    if (!hThread || maxDepth <= 0) return 0;
    CONTEXT ctx = {};
    ctx.ContextFlags = CONTEXT_FULL;
    if (SuspendThread(hThread) == static_cast<DWORD>(-1)) return 0;
    BOOL ok = GetThreadContext(hThread, &ctx);
    int count = 0;
    if (capturePy && outPy && outPyDepth) {
        *outPyDepth = CapturePythonStack(outPy, kMaxPyDepth);
    }
    if (ok) {
        for (int i = 0; i < maxDepth; ++i) {
            if (ctx.Rip == 0) break;
            outRips[count++] = ctx.Rip;
            DWORD64 imgBase = 0;
            PRUNTIME_FUNCTION rf = LookupPdataLockFree(ctx.Rip, &imgBase);
            if (!rf) {
                DWORD64 retAddr = 0;
                SIZE_T bytesRead = 0;
                if (!ReadProcessMemory(GetCurrentProcess(), reinterpret_cast<LPCVOID>(ctx.Rsp), &retAddr, sizeof(retAddr), &bytesRead) ||
                    bytesRead != sizeof(retAddr)) {
                    break;
                }
                ctx.Rip = retAddr;
                ctx.Rsp += 8;
            } else {
                void* handlerData = nullptr;
                DWORD64 establisherFrame = 0;
                RtlVirtualUnwind(UNW_FLAG_NHANDLER, imgBase, ctx.Rip, rf, &ctx, &handlerData, &establisherFrame, nullptr);
            }
        }
    }
    ResumeThread(hThread);
    return count;
}

static DWORD WINAPI ProfilerThread(LPVOID) {
    const double threshMs = GetCpuOptConfig().spikeThresholdMs;
    const double startCfg = GetCpuOptConfig().profileStartMs;
    const double startMs = (startCfg > 0.0 && startCfg < threshMs) ? startCfg : threshMs;
    const uint64_t fromFrame = static_cast<uint64_t>(GetCpuOptConfig().profileFromFrame);
    const uint64_t freq = GetQpcFreq();
    const double invFreqMs = (freq > 0) ? (1000.0 / static_cast<double>(freq)) : 0.0;

    HANDLE hMain = nullptr;
    HANDLE hRender = nullptr;
    DWORD lastRenderTid = 0;
    HANDLE hWorkers[kMaxTbbWorkers] = {};
    DWORD workerTids[kMaxTbbWorkers] = {};

    uint64_t lastFrameSampled = 0;
    int pollsThisFrame = 0;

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
            hMain = OpenThread(THREAD_SUSPEND_RESUME | THREAD_GET_CONTEXT | THREAD_QUERY_INFORMATION,
                               FALSE, GetMainThreadId());
        }
        DWORD rTid = GetRenderThreadId();
        if (rTid != 0 && rTid != GetMainThreadId() && rTid != lastRenderTid) {
            if (hRender) CloseHandle(hRender);
            hRender = OpenThread(THREAD_SUSPEND_RESUME | THREAD_GET_CONTEXT | THREAD_QUERY_INFORMATION,
                                 FALSE, rTid);
            lastRenderTid = rTid;
        }

        uint64_t wStart = GetCurrentFrameWorkStartQpc();
        uint64_t fIdx = GetFrameCount();
        if (wStart == 0 || fIdx < fromFrame) continue;

        LARGE_INTEGER now;
        QueryPerformanceCounter(&now);
        double elapsedMs = static_cast<double>(static_cast<uint64_t>(now.QuadPart) - wStart) * invFreqMs;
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
        if (pollsThisFrame >= kMaxPollsPerFrame || g_sampleCount + 2 + kMaxTbbWorkers > kMaxSpikeSamples) continue;
        ++pollsThisFrame;

        if (hMain) {
            uint64_t rips[20] = {};
            PyFrameInfo pyF[kMaxPyDepth] = {};
            int pyD = 0;
            int depth = CaptureThreadStack(hMain, rips, 20, true, pyF, &pyD);
            if (depth > 0) {
                SpikeSample& s = g_samples[g_sampleCount++];
                s.frameIdx = fIdx;
                s.qpc = static_cast<uint64_t>(now.QuadPart);
                s.elapsedMs = elapsedMs;
                s.tid = GetMainThreadId();
                s.role = "main";
                s.depth = depth;
                s.pyDepth = pyD;
                for (int i = 0; i < depth; ++i) {
                    FormatModuleRva(rips[i], s.frames[i].modName, sizeof(s.frames[i].modName), &s.frames[i].rva);
                }
                for (int i = 0; i < pyD; ++i) {
                    s.pyFrames[i] = pyF[i];
                }
            }
        }
        if (hRender && GetFrameCount() == fIdx && GetCurrentFrameWorkStartQpc() == wStart) {
            uint64_t rips[20] = {};
            int depth = CaptureThreadStack(hRender, rips, 20, false, nullptr, nullptr);
            if (depth > 0) {
                SpikeSample& s = g_samples[g_sampleCount++];
                s.frameIdx = fIdx;
                s.qpc = static_cast<uint64_t>(now.QuadPart);
                s.elapsedMs = elapsedMs;
                s.tid = lastRenderTid;
                s.role = "render";
                s.depth = depth;
                s.pyDepth = 0;
                for (int i = 0; i < depth; ++i) {
                    FormatModuleRva(rips[i], s.frames[i].modName, sizeof(s.frames[i].modName), &s.frames[i].rva);
                }
            }
        }
        for (int w = 0; w < kMaxTbbWorkers; ++w) {
            const DWORD tid = GetTbbWorkerThreadId(w);
            if (tid != workerTids[w]) {
                if (hWorkers[w]) CloseHandle(hWorkers[w]);
                hWorkers[w] = tid ? OpenThread(THREAD_SUSPEND_RESUME | THREAD_GET_CONTEXT | THREAD_QUERY_INFORMATION,
                                               FALSE, tid) : nullptr;
                workerTids[w] = tid;
            }
            if (!hWorkers[w] || GetFrameCount() != fIdx || GetCurrentFrameWorkStartQpc() != wStart) continue;
            uint64_t rips[20] = {};
            const int depth = CaptureThreadStack(hWorkers[w], rips, 20, false, nullptr, nullptr);
            if (depth <= 0) continue;
            SpikeSample& s = g_samples[g_sampleCount++];
            s.frameIdx = fIdx;
            s.qpc = static_cast<uint64_t>(now.QuadPart);
            s.elapsedMs = elapsedMs;
            s.tid = tid;
            s.role = "worker";
            s.depth = depth;
            s.pyDepth = 0;
            for (int i = 0; i < depth; ++i) {
                FormatModuleRva(rips[i], s.frames[i].modName, sizeof(s.frames[i].modName), &s.frames[i].rva);
            }
        }
        if (elapsedMs >= threshMs) InterlockedExchange(&g_keptSamples, g_sampleCount);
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

// A kill can land mid-write, so readers only ever see a finished file.
static bool WriteProfileJson(int count) {
    wchar_t outPath[MAX_PATH] = {};
    wchar_t tmpPath[MAX_PATH] = {};
    _snwprintf_s(outPath, MAX_PATH, _TRUNCATE, L"%s\\wot_cpu_opt_profile.json", GetWin64Dir());
    _snwprintf_s(tmpPath, MAX_PATH, _TRUNCATE, L"%s\\wot_cpu_opt_profile.json.tmp", GetWin64Dir());
    FILE* f = _wfopen(tmpPath, L"wb");
    if (!f) return false;
    fprintf(f, "{\n  \"qpc_freq\": %llu,\n  \"sample_count\": %d,\n  \"samples\": [\n",
            static_cast<unsigned long long>(GetQpcFreq()), count);
    for (int i = 0; i < count; ++i) {
        const SpikeSample& s = g_samples[i];
        fprintf(f, "    {\"frame\": %llu, \"qpc\": %llu, \"elapsed_ms\": %.2f, \"tid\": %lu, \"role\": \"%s\", \"stack\": [",
                static_cast<unsigned long long>(s.frameIdx), static_cast<unsigned long long>(s.qpc), s.elapsedMs,
                static_cast<unsigned long>(s.tid), s.role);
        for (int j = 0; j < s.depth; ++j) {
            fprintf(f, "%s\"%s+0x%llx\"", j ? ", " : "",
                    s.frames[j].modName, static_cast<unsigned long long>(s.frames[j].rva));
        }
        fprintf(f, "], \"py_stack\": [");
        for (int j = 0; j < s.pyDepth; ++j) {
            fprintf(f, "%s\"%s:%s\"", j ? ", " : "", s.pyFrames[j].file, s.pyFrames[j].func);
        }
        fprintf(f, "]}%s\n", (i + 1 < count) ? "," : "");
    }
    fprintf(f, "  ]\n}\n");
    const bool written = !ferror(f);
    if (fclose(f) != 0 || !written) return false;
    return MoveFileExW(tmpPath, outPath, MOVEFILE_REPLACE_EXISTING) != FALSE;
}

// A separate thread, so a hitch during a save is still sampled. A normal game exit kills the process
// without a DLL unload, so the periodic save is the one that counts.
static DWORD WINAPI SaveThread(LPVOID) {
    int saved = -1;
    bool stopping = false;
    while (!stopping) {
        stopping = WaitForSingleObject(g_profStop, kSaveIntervalMs) != WAIT_TIMEOUT;
        const int count = static_cast<int>(g_keptSamples);
        if (count != saved && WriteProfileJson(count)) saved = count;
    }
    OptLog(1, "Wrote %d spike stack samples to wot_cpu_opt_profile.json", saved);
    return 0;
}

} // namespace

void InitSpikeProfiler() {
    if (!GetCpuOptConfig().profile) return;
    g_samples = static_cast<SpikeSample*>(
        VirtualAlloc(nullptr, kMaxSpikeSamples * sizeof(SpikeSample), MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE));
    if (!g_samples) return;
    g_profStop = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    g_profThread = CreateThread(nullptr, 0, ProfilerThread, nullptr, 0, nullptr);
    g_saveThread = CreateThread(nullptr, 0, SaveThread, nullptr, 0, nullptr);
    if (g_profThread) {
        SetThreadPriority(g_profThread, THREAD_PRIORITY_HIGHEST);
    }
    if (g_saveThread) SetThreadPriority(g_saveThread, THREAD_PRIORITY_BELOW_NORMAL);
    OptLog(1, "Spike profiler started (threshold=%.1f ms)", GetCpuOptConfig().spikeThresholdMs);
}

void ShutdownSpikeProfiler() {
    if (!g_samples) return;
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
    g_samples = nullptr;
}
