#include "io_trace.h"
#include "config.h"
#include "hook_utils.h"

#include <intrin.h>
#include <psapi.h>
#include <string.h>
#include <winternl.h>

// Every file call of every module (the EXE, the C runtime, Python, Wwise) ends in KERNELBASE's imports from ntdll,
// so those pointers are replaced and no code is patched. Heap calls are taken from the C runtime, which serves
// the EXE's and Python's malloc. Only inflate() sits inside the EXE.
// Not seen: page-ins of mapped files, memory the heap takes by itself, and code that calls ntdll directly.

namespace {

enum Kind { kOpen, kStat, kRead, kWrite, kMap, kUnpack, kVirtualAlloc, kHeap, kKinds };
static const char* const kKindNames[kKinds] = {"open", "stat", "read", "write", "map", "unpack", "valloc", "heap"};

static const char* const kWho[2] = {"io", "other"};

constexpr SIZE_T kLargeHeap = 64 * 1024;
constexpr unsigned kHeapSampling = 61;       // one of this many small heap calls is timed; prime, so no pattern fits it
constexpr LONG64 kEvents = 1 << 18;
constexpr uint32_t kNames = 1 << 16;         // also the number of handles that can have a name
constexpr uint32_t kNameChars = 8 << 20;
constexpr int kMaxNameLength = 400;
constexpr int kMainLines = 64, kOtherLines = 32;  // per long frame

struct Totals {
    volatile LONG64 calls[kKinds], bytes[kKinds], cycles[kKinds];
};
struct Frame {
    uint32_t calls[2][kKinds];
    uint64_t bytes[2][kKinds], cycles[2][kKinds];
    uint64_t heapCycles;
    uint32_t heapCalls, pageFaults;
};
struct Event {
    volatile LONG64 number;  // 1 + its place in the sequence; 0 while it is written
    uint64_t endQpc, cycles, bytes;
    int64_t offset;
    uint32_t name;
    LONG status;
    DWORD tid;
    uint8_t kind;
};
struct Name {
    uint32_t hash, at;
    int length;
};

static DWORD g_main = 0;
static volatile DWORD g_writer = 0;  // the thread that writes our CSV and log: its own calls do not count
static Totals g_totals[2] = {};  // the main thread, all others
static Totals g_last[2] = {};
static uint64_t g_heapCalls = 0, g_heapCycles = 0, g_lastHeapCalls = 0, g_lastHeapCycles = 0;  // main thread
static DWORD g_lastFaults = 0;
static Frame* g_rows = nullptr;
static size_t g_maxRows = 0;

static Event* g_events = nullptr;
static volatile LONG64 g_eventCount = 0;
static LONG64 g_logged = 0;  // writer thread: the first event no logged frame has passed

static SRWLOCK g_nameLock = SRWLOCK_INIT;
static Name* g_names = nullptr;
static wchar_t* g_nameChars = nullptr;
static uint32_t g_nameCharCount = 0, g_nameCount = 0;
static volatile LONG* g_handleNames = nullptr;

using PFN_NtCreateFile = NTSTATUS(NTAPI*)(PHANDLE, ACCESS_MASK, POBJECT_ATTRIBUTES, PIO_STATUS_BLOCK, PLARGE_INTEGER,
                                          ULONG, ULONG, ULONG, ULONG, PVOID, ULONG);
using PFN_NtOpenFile = NTSTATUS(NTAPI*)(PHANDLE, ACCESS_MASK, POBJECT_ATTRIBUTES, PIO_STATUS_BLOCK, ULONG, ULONG);
using PFN_NtTransfer = NTSTATUS(NTAPI*)(HANDLE, HANDLE, PVOID, PVOID, PIO_STATUS_BLOCK, PVOID, ULONG, PLARGE_INTEGER,
                                        PULONG);
using PFN_NtQueryAttributes = NTSTATUS(NTAPI*)(POBJECT_ATTRIBUTES, PVOID);
using PFN_NtQueryByName = NTSTATUS(NTAPI*)(POBJECT_ATTRIBUTES, PIO_STATUS_BLOCK, PVOID, ULONG, ULONG);
using PFN_NtQueryInformationFile = NTSTATUS(NTAPI*)(HANDLE, PIO_STATUS_BLOCK, PVOID, ULONG, ULONG);
using PFN_NtCreateSection = NTSTATUS(NTAPI*)(PHANDLE, ACCESS_MASK, POBJECT_ATTRIBUTES, PLARGE_INTEGER, ULONG, ULONG,
                                             HANDLE);
using PFN_NtCreateSectionEx = NTSTATUS(NTAPI*)(PHANDLE, ACCESS_MASK, POBJECT_ATTRIBUTES, PLARGE_INTEGER, ULONG, ULONG,
                                               HANDLE, PVOID, ULONG);
using PFN_NtMapView = NTSTATUS(NTAPI*)(HANDLE, HANDLE, PVOID*, ULONG_PTR, SIZE_T, PLARGE_INTEGER, PSIZE_T, ULONG, ULONG,
                                       ULONG);
using PFN_NtMapViewEx = NTSTATUS(NTAPI*)(HANDLE, HANDLE, PVOID*, PLARGE_INTEGER, PSIZE_T, ULONG, ULONG, PVOID, ULONG);
using PFN_NtAllocate = NTSTATUS(NTAPI*)(HANDLE, PVOID*, ULONG_PTR, PSIZE_T, ULONG, ULONG);
using PFN_NtAllocateEx = NTSTATUS(NTAPI*)(HANDLE, PVOID*, PSIZE_T, ULONG, ULONG, PVOID, ULONG);
using PFN_NtClose = NTSTATUS(NTAPI*)(HANDLE);
using PFN_HeapAlloc = LPVOID(WINAPI*)(HANDLE, DWORD, SIZE_T);
using PFN_HeapReAlloc = LPVOID(WINAPI*)(HANDLE, DWORD, LPVOID, SIZE_T);
using PFN_HeapFree = BOOL(WINAPI*)(HANDLE, DWORD, LPVOID);
using PFN_Inflate = int(__cdecl*)(void* stream, int flush);

static PFN_NtCreateFile g_ntCreateFile = nullptr;
static PFN_NtOpenFile g_ntOpenFile = nullptr;
static PFN_NtTransfer g_ntReadFile = nullptr, g_ntWriteFile = nullptr;
static PFN_NtQueryAttributes g_ntQueryAttributes = nullptr, g_ntQueryFullAttributes = nullptr;
static PFN_NtQueryByName g_ntQueryByName = nullptr;
static PFN_NtQueryInformationFile g_ntQueryInformationFile = nullptr;
static PFN_NtCreateSection g_ntCreateSection = nullptr;
static PFN_NtCreateSectionEx g_ntCreateSectionEx = nullptr;
static PFN_NtMapView g_ntMapView = nullptr;
static PFN_NtMapViewEx g_ntMapViewEx = nullptr;
static PFN_NtAllocate g_ntAllocate = nullptr;
static PFN_NtAllocateEx g_ntAllocateEx = nullptr;
static PFN_NtClose g_ntClose = nullptr;
static PFN_HeapAlloc g_heapAlloc = nullptr;
static PFN_HeapReAlloc g_heapReAlloc = nullptr;
static PFN_HeapFree g_heapFree = nullptr;
static PFN_Inflate g_inflate = nullptr;

static bool IsMain() { return GetCurrentThreadId() == g_main; }

static void AddTo(volatile LONG64& total, uint64_t value, bool main) {
    if (main) total = total + static_cast<LONG64>(value);
    else InterlockedExchangeAdd64(&total, static_cast<LONG64>(value));
}

static void Count(Kind kind, uint64_t cycles, uint64_t bytes) {
    const bool main = IsMain();
    Totals& totals = g_totals[main ? 0 : 1];
    AddTo(totals.calls[kind], 1, main);
    AddTo(totals.bytes[kind], bytes, main);
    AddTo(totals.cycles[kind], cycles, main);
}

static void Record(Kind kind, uint64_t cycles, uint64_t bytes, uint32_t name = 0, int64_t offset = -1, LONG status = 0) {
    const DWORD tid = GetCurrentThreadId();
    if (tid == g_writer) return;
    Count(kind, cycles, bytes);
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    const LONG64 number = InterlockedIncrement64(&g_eventCount);
    Event& e = g_events[(number - 1) % kEvents];
    InterlockedExchange64(&e.number, 0);
    e.endQpc = static_cast<uint64_t>(now.QuadPart);
    e.cycles = cycles;
    e.bytes = bytes;
    e.offset = offset;
    e.name = name;
    e.status = status;
    e.tid = tid;
    e.kind = static_cast<uint8_t>(kind);
    InterlockedExchange64(&e.number, number);
}

// A number for the name; 0 when it has none or the tables are full.
static uint32_t NameId(const UNICODE_STRING* text) {
    if (!text || !text->Buffer || text->Length < sizeof(wchar_t)) return 0;
    int length = text->Length / static_cast<int>(sizeof(wchar_t));
    const wchar_t* chars = text->Buffer;
    if (length > kMaxNameLength) {  // the end says more than the start
        chars += length - kMaxNameLength;
        length = kMaxNameLength;
    }
    uint32_t hash = 2166136261u;
    for (int i = 0; i < length; ++i) hash = (hash ^ chars[i]) * 16777619u;
    uint32_t id = 0;
    AcquireSRWLockExclusive(&g_nameLock);
    for (uint32_t probe = 0; probe < kNames; ++probe) {
        const uint32_t slot = (hash + probe) % kNames;
        if (slot == 0) continue;
        Name& n = g_names[slot];
        if (n.length == 0) {
            if (g_nameCount >= kNames / 2 || g_nameCharCount + length > kNameChars) break;
            memcpy(g_nameChars + g_nameCharCount, chars, length * sizeof(wchar_t));
            n.hash = hash;
            n.at = g_nameCharCount;
            n.length = length;
            g_nameCharCount += length;
            ++g_nameCount;
            id = slot;
            break;
        }
        if (n.hash == hash && n.length == length &&
            memcmp(g_nameChars + n.at, chars, length * sizeof(wchar_t)) == 0) {
            id = slot;
            break;
        }
    }
    ReleaseSRWLockExclusive(&g_nameLock);
    return id;
}

static uint32_t NameId(const OBJECT_ATTRIBUTES* object) { return object ? NameId(object->ObjectName) : 0; }

static volatile LONG* HandleName(HANDLE handle) {
    const uintptr_t slot = reinterpret_cast<uintptr_t>(handle) / 4;
    return slot < kNames ? &g_handleNames[slot] : nullptr;
}
static uint32_t NameOf(HANDLE handle) {
    volatile LONG* name = HandleName(handle);
    return name ? static_cast<uint32_t>(*name) : 0;
}
static void SetName(HANDLE handle, uint32_t id) {
    if (volatile LONG* name = HandleName(handle)) *name = static_cast<LONG>(id);
}

static NTSTATUS NTAPI Hook_NtCreateFile(PHANDLE file, ACCESS_MASK access, POBJECT_ATTRIBUTES object, PIO_STATUS_BLOCK io,
                                        PLARGE_INTEGER size, ULONG attributes, ULONG share, ULONG disposition,
                                        ULONG options, PVOID ea, ULONG eaLength) {
    const uint64_t t0 = __rdtsc();
    const NTSTATUS status = g_ntCreateFile(file, access, object, io, size, attributes, share, disposition, options, ea,
                                           eaLength);
    const uint64_t cycles = __rdtsc() - t0;
    const uint32_t name = NameId(object);
    if (NT_SUCCESS(status)) SetName(*file, name);
    Record(kOpen, cycles, 0, name, -1, status);
    return status;
}

static NTSTATUS NTAPI Hook_NtOpenFile(PHANDLE file, ACCESS_MASK access, POBJECT_ATTRIBUTES object, PIO_STATUS_BLOCK io,
                                      ULONG share, ULONG options) {
    const uint64_t t0 = __rdtsc();
    const NTSTATUS status = g_ntOpenFile(file, access, object, io, share, options);
    const uint64_t cycles = __rdtsc() - t0;
    const uint32_t name = NameId(object);
    if (NT_SUCCESS(status)) SetName(*file, name);
    Record(kOpen, cycles, 0, name, -1, status);
    return status;
}

// Where a finished transfer began. C runtime reads give no offset, so ask for the position they left.
static int64_t OffsetOf(HANDLE file, const LARGE_INTEGER* given, uint64_t done) {
    if (given && given->QuadPart >= 0) return given->QuadPart;
    IO_STATUS_BLOCK io = {};
    LARGE_INTEGER position = {};
    constexpr ULONG kFilePositionInformation = 14;
    if (!g_ntQueryInformationFile ||
        !NT_SUCCESS(g_ntQueryInformationFile(file, &io, &position, sizeof(position), kFilePositionInformation))) {
        return -1;
    }
    return position.QuadPart - static_cast<int64_t>(done);
}

static NTSTATUS Transfer(PFN_NtTransfer original, Kind kind, HANDLE file, HANDLE event, PVOID apc, PVOID context,
                         PIO_STATUS_BLOCK io, PVOID buffer, ULONG length, PLARGE_INTEGER offset, PULONG key) {
    const bool given = offset != nullptr;
    LARGE_INTEGER at = {};
    if (given) at = *offset;
    const uint64_t t0 = __rdtsc();
    const NTSTATUS status = original(file, event, apc, context, io, buffer, length, offset, key);
    const uint64_t cycles = __rdtsc() - t0;
    constexpr NTSTATUS kPending = 0x103;  // overlapped: its status block may already be gone, so count what was asked
    const uint64_t done = status == kPending ? length : NT_SUCCESS(status) ? io->Information : 0;
    const int64_t began = status == kPending || !NT_SUCCESS(status) ? (given ? at.QuadPart : -1)
                                                                    : OffsetOf(file, given ? &at : nullptr, done);
    Record(kind, cycles, done, NameOf(file), began, status);
    return status;
}
static NTSTATUS NTAPI Hook_NtReadFile(HANDLE file, HANDLE event, PVOID apc, PVOID context, PIO_STATUS_BLOCK io,
                                      PVOID buffer, ULONG length, PLARGE_INTEGER offset, PULONG key) {
    return Transfer(g_ntReadFile, kRead, file, event, apc, context, io, buffer, length, offset, key);
}
static NTSTATUS NTAPI Hook_NtWriteFile(HANDLE file, HANDLE event, PVOID apc, PVOID context, PIO_STATUS_BLOCK io,
                                       PVOID buffer, ULONG length, PLARGE_INTEGER offset, PULONG key) {
    return Transfer(g_ntWriteFile, kWrite, file, event, apc, context, io, buffer, length, offset, key);
}

static NTSTATUS NTAPI Hook_NtQueryAttributes(POBJECT_ATTRIBUTES object, PVOID out) {
    const uint64_t t0 = __rdtsc();
    const NTSTATUS status = g_ntQueryAttributes(object, out);
    Record(kStat, __rdtsc() - t0, 0, NameId(object), -1, status);
    return status;
}
static NTSTATUS NTAPI Hook_NtQueryFullAttributes(POBJECT_ATTRIBUTES object, PVOID out) {
    const uint64_t t0 = __rdtsc();
    const NTSTATUS status = g_ntQueryFullAttributes(object, out);
    Record(kStat, __rdtsc() - t0, 0, NameId(object), -1, status);
    return status;
}
static NTSTATUS NTAPI Hook_NtQueryByName(POBJECT_ATTRIBUTES object, PIO_STATUS_BLOCK io, PVOID out, ULONG length,
                                         ULONG type) {
    const uint64_t t0 = __rdtsc();
    const NTSTATUS status = g_ntQueryByName(object, io, out, length, type);
    Record(kStat, __rdtsc() - t0, 0, NameId(object), -1, status);
    return status;
}

static NTSTATUS SectionCreated(PHANDLE section, HANDLE file, NTSTATUS status, uint64_t cycles) {
    const uint32_t name = file ? NameOf(file) : 0;
    if (NT_SUCCESS(status)) SetName(*section, name);
    Record(kMap, cycles, 0, name, -1, status);
    return status;
}
static NTSTATUS NTAPI Hook_NtCreateSection(PHANDLE section, ACCESS_MASK access, POBJECT_ATTRIBUTES object,
                                           PLARGE_INTEGER size, ULONG protection, ULONG attributes, HANDLE file) {
    const uint64_t t0 = __rdtsc();
    const NTSTATUS status = g_ntCreateSection(section, access, object, size, protection, attributes, file);
    return SectionCreated(section, file, status, __rdtsc() - t0);
}
static NTSTATUS NTAPI Hook_NtCreateSectionEx(PHANDLE section, ACCESS_MASK access, POBJECT_ATTRIBUTES object,
                                             PLARGE_INTEGER size, ULONG protection, ULONG attributes, HANDLE file,
                                             PVOID extra, ULONG extraCount) {
    const uint64_t t0 = __rdtsc();
    const NTSTATUS status = g_ntCreateSectionEx(section, access, object, size, protection, attributes, file, extra,
                                                extraCount);
    return SectionCreated(section, file, status, __rdtsc() - t0);
}

static NTSTATUS ViewMapped(HANDLE section, const LARGE_INTEGER* offset, const SIZE_T* size, NTSTATUS status,
                           uint64_t cycles) {
    const bool ok = NT_SUCCESS(status);
    Record(kMap, cycles, ok && size ? *size : 0, NameOf(section), ok && offset ? offset->QuadPart : 0, status);
    return status;
}
static NTSTATUS NTAPI Hook_NtMapView(HANDLE section, HANDLE process, PVOID* base, ULONG_PTR zeroBits, SIZE_T commit,
                                     PLARGE_INTEGER offset, PSIZE_T size, ULONG inherit, ULONG type, ULONG protection) {
    const uint64_t t0 = __rdtsc();
    const NTSTATUS status = g_ntMapView(section, process, base, zeroBits, commit, offset, size, inherit, type, protection);
    return ViewMapped(section, offset, size, status, __rdtsc() - t0);
}
static NTSTATUS NTAPI Hook_NtMapViewEx(HANDLE section, HANDLE process, PVOID* base, PLARGE_INTEGER offset, PSIZE_T size,
                                       ULONG type, ULONG protection, PVOID extra, ULONG extraCount) {
    const uint64_t t0 = __rdtsc();
    const NTSTATUS status = g_ntMapViewEx(section, process, base, offset, size, type, protection, extra, extraCount);
    return ViewMapped(section, offset, size, status, __rdtsc() - t0);
}

static NTSTATUS NTAPI Hook_NtAllocate(HANDLE process, PVOID* base, ULONG_PTR zeroBits, PSIZE_T size, ULONG type,
                                      ULONG protection) {
    const uint64_t t0 = __rdtsc();
    const NTSTATUS status = g_ntAllocate(process, base, zeroBits, size, type, protection);
    Record(kVirtualAlloc, __rdtsc() - t0, NT_SUCCESS(status) && (type & MEM_COMMIT) ? *size : 0, 0, -1, status);
    return status;
}
static NTSTATUS NTAPI Hook_NtAllocateEx(HANDLE process, PVOID* base, PSIZE_T size, ULONG type, ULONG protection,
                                        PVOID extra, ULONG extraCount) {
    const uint64_t t0 = __rdtsc();
    const NTSTATUS status = g_ntAllocateEx(process, base, size, type, protection, extra, extraCount);
    Record(kVirtualAlloc, __rdtsc() - t0, NT_SUCCESS(status) && (type & MEM_COMMIT) ? *size : 0, 0, -1, status);
    return status;
}

// A handle value is used again after this, perhaps for a pipe.
static NTSTATUS NTAPI Hook_NtClose(HANDLE handle) {
    SetName(handle, 0);
    return g_ntClose(handle);
}

// Small heap calls are too many and too short to time each: on the main thread one in 61 stands for the rest.
static bool TimeThisHeapCall() { return IsMain() && ++g_heapCalls % kHeapSampling == 0; }

static LPVOID WINAPI Hook_HeapAlloc(HANDLE heap, DWORD flags, SIZE_T bytes) {
    const bool large = bytes >= kLargeHeap;
    if (!large && !TimeThisHeapCall()) return g_heapAlloc(heap, flags, bytes);
    const uint64_t t0 = __rdtsc();
    LPVOID p = g_heapAlloc(heap, flags, bytes);
    const uint64_t cycles = __rdtsc() - t0;
    if (large) Record(kHeap, cycles, bytes);
    else g_heapCycles += cycles * kHeapSampling;
    return p;
}
static LPVOID WINAPI Hook_HeapReAlloc(HANDLE heap, DWORD flags, LPVOID old, SIZE_T bytes) {
    const bool large = bytes >= kLargeHeap;
    if (!large && !TimeThisHeapCall()) return g_heapReAlloc(heap, flags, old, bytes);
    const uint64_t t0 = __rdtsc();
    LPVOID p = g_heapReAlloc(heap, flags, old, bytes);
    const uint64_t cycles = __rdtsc() - t0;
    if (large) Record(kHeap, cycles, bytes);
    else g_heapCycles += cycles * kHeapSampling;
    return p;
}
static BOOL WINAPI Hook_HeapFree(HANDLE heap, DWORD flags, LPVOID p) {
    if (!TimeThisHeapCall()) return g_heapFree(heap, flags, p);
    const uint64_t t0 = __rdtsc();
    const BOOL ok = g_heapFree(heap, flags, p);
    g_heapCycles += (__rdtsc() - t0) * kHeapSampling;
    return ok;
}

static int __cdecl Hook_Inflate(void* stream, int flush) {
    constexpr size_t kAvailOut = 24;  // z_stream of a 64-bit Windows build
    const auto left = [stream] {
        return stream ? *reinterpret_cast<const uint32_t*>(static_cast<const uint8_t*>(stream) + kAvailOut) : 0u;
    };
    const uint32_t before = left();
    const uint64_t t0 = __rdtsc();
    const int result = g_inflate(stream, flush);
    Record(kUnpack, __rdtsc() - t0, before - left());
    return result;
}

// The EXE's only copy of zlib (1.2.7). Kept here and not in client_manifest.json: nothing shipped uses it.
constexpr unsigned kInflateRva = 0x2e36150;
static const uint8_t kInflatePrologue[16] = {
    0x89, 0x54, 0x24, 0x10, 0x53, 0x55, 0x56, 0x57, 0x41, 0x54, 0x41, 0x55, 0x41, 0x56, 0x41, 0x57
};

static bool HookInflate() {
    uintptr_t base = 0;
    if (!IsExpectedWotExe(&base)) return false;
    void* target = reinterpret_cast<void*>(base + kInflateRva);
    void* original = nullptr;
    if (memcmp(target, kInflatePrologue, sizeof(kInflatePrologue)) != 0) return false;
    // The detour is live before InstallDetour64 returns, but the loader lock keeps the game's code from running yet.
    if (!InstallDetour64(target, reinterpret_cast<void*>(&Hook_Inflate), sizeof(kInflatePrologue), &original)) return false;
    g_inflate = reinterpret_cast<PFN_Inflate>(original);
    return true;
}

template <typename T>
static T* Reserve(size_t count) {
    return static_cast<T*>(VirtualAlloc(nullptr, count * sizeof(T), MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE));
}

static DWORD PageFaults() {
    PROCESS_MEMORY_COUNTERS memory = {};
    return K32GetProcessMemoryInfo(GetCurrentProcess(), &memory, sizeof(memory)) ? memory.PageFaultCount : 0;
}

}  // namespace

bool InitIoTrace(DWORD mainThreadId, size_t maxFrames) {
    g_main = mainThreadId;
    g_maxRows = maxFrames;
    g_rows = Reserve<Frame>(maxFrames);
    g_events = Reserve<Event>(kEvents);
    g_names = Reserve<Name>(kNames);
    g_nameChars = Reserve<wchar_t>(kNameChars);
    g_handleNames = Reserve<LONG>(kNames);
    if (!g_rows || !g_events || !g_names || !g_nameChars || !g_handleNames) return false;
    HMODULE base = GetModuleHandleW(L"KERNELBASE.dll");
    HMODULE crt = GetModuleHandleW(L"ucrtbase.dll");
    g_ntQueryInformationFile = reinterpret_cast<PFN_NtQueryInformationFile>(
        reinterpret_cast<void*>(GetProcAddress(GetModuleHandleW(L"ntdll.dll"), "NtQueryInformationFile")));

    unsigned hooked = 0, wanted = 0;
    const auto hook = [&](HMODULE module, const char* from, const char* function, auto detour, auto* original) {
        ++wanted;
        if (HookModuleIAT(module, from, function, reinterpret_cast<void*>(detour), reinterpret_cast<void**>(original))) {
            ++hooked;
        } else {
            OptLog(0, "WARNING: IoTrace does not see %s", function);
        }
    };
    hook(base, "ntdll.dll", "NtCreateFile", &Hook_NtCreateFile, &g_ntCreateFile);
    hook(base, "ntdll.dll", "NtOpenFile", &Hook_NtOpenFile, &g_ntOpenFile);
    hook(base, "ntdll.dll", "NtReadFile", &Hook_NtReadFile, &g_ntReadFile);
    hook(base, "ntdll.dll", "NtWriteFile", &Hook_NtWriteFile, &g_ntWriteFile);
    hook(base, "ntdll.dll", "NtQueryAttributesFile", &Hook_NtQueryAttributes, &g_ntQueryAttributes);
    hook(base, "ntdll.dll", "NtQueryFullAttributesFile", &Hook_NtQueryFullAttributes, &g_ntQueryFullAttributes);
    hook(base, "ntdll.dll", "NtQueryInformationByName", &Hook_NtQueryByName, &g_ntQueryByName);
    hook(base, "ntdll.dll", "NtCreateSection", &Hook_NtCreateSection, &g_ntCreateSection);
    hook(base, "ntdll.dll", "NtCreateSectionEx", &Hook_NtCreateSectionEx, &g_ntCreateSectionEx);
    hook(base, "ntdll.dll", "NtMapViewOfSection", &Hook_NtMapView, &g_ntMapView);
    hook(base, "ntdll.dll", "NtMapViewOfSectionEx", &Hook_NtMapViewEx, &g_ntMapViewEx);
    hook(base, "ntdll.dll", "NtAllocateVirtualMemory", &Hook_NtAllocate, &g_ntAllocate);
    hook(base, "ntdll.dll", "NtAllocateVirtualMemoryEx", &Hook_NtAllocateEx, &g_ntAllocateEx);
    hook(base, "ntdll.dll", "NtClose", &Hook_NtClose, &g_ntClose);
    hook(crt, "api-ms-win-core-heap-l1-1-0.dll", "HeapAlloc", &Hook_HeapAlloc, &g_heapAlloc);
    hook(crt, "api-ms-win-core-heap-l1-1-0.dll", "HeapReAlloc", &Hook_HeapReAlloc, &g_heapReAlloc);
    hook(crt, "api-ms-win-core-heap-l1-1-0.dll", "HeapFree", &Hook_HeapFree, &g_heapFree);
    OptLog(0, "IoTrace: %u of %u system calls, inflate=%d", hooked, wanted, HookInflate() ? 1 : 0);
    return true;
}

void IoTraceFrame(size_t frame) {
    Frame row = {};
    for (int who = 0; who < 2; ++who) {
        for (int kind = 0; kind < kKinds; ++kind) {
            const auto since = [&](volatile LONG64 (Totals::*field)[kKinds]) {
                const LONG64 now = (g_totals[who].*field)[kind];
                const LONG64 change = now - (g_last[who].*field)[kind];
                (g_last[who].*field)[kind] = now;
                return static_cast<uint64_t>(change);
            };
            row.calls[who][kind] = static_cast<uint32_t>(since(&Totals::calls));
            row.bytes[who][kind] = since(&Totals::bytes);
            row.cycles[who][kind] = since(&Totals::cycles);
        }
    }
    row.heapCalls = static_cast<uint32_t>(g_heapCalls - g_lastHeapCalls);
    row.heapCycles = g_heapCycles - g_lastHeapCycles;
    g_lastHeapCalls = g_heapCalls;
    g_lastHeapCycles = g_heapCycles;
    const DWORD faults = PageFaults();
    row.pageFaults = faults - g_lastFaults;
    g_lastFaults = faults;
    if (frame < g_maxRows) g_rows[frame] = row;
}

void IoTraceCsvHeader(FILE* csv) {
    for (const char* who : kWho) {
        for (const char* kind : kKindNames) fprintf(csv, ",%s_%s_n,%s_%s_kb,%s_%s_ms", who, kind, who, kind, who, kind);
    }
    fprintf(csv, ",io_smallheap_n,io_smallheap_ms,page_faults");
}

void IoTraceCsvRow(FILE* csv, size_t frame, double msPerCycle) {
    g_writer = GetCurrentThreadId();
    const Frame& row = g_rows[frame];
    for (int who = 0; who < 2; ++who) {
        for (int kind = 0; kind < kKinds; ++kind) {
            fprintf(csv, ",%u,%.1f,%.4f", row.calls[who][kind], static_cast<double>(row.bytes[who][kind]) / 1024.0,
                    static_cast<double>(row.cycles[who][kind]) * msPerCycle);
        }
    }
    fprintf(csv, ",%u,%.4f,%u", row.heapCalls, static_cast<double>(row.heapCycles) * msPerCycle, row.pageFaults);
}

void IoTraceLogFrame(uint64_t frame, uint64_t startQpc, uint64_t endQpc, double frameMs, double msPerCycle) {
    const LONG64 count = g_eventCount;
    bool lost = false;
    if (g_logged < count - kEvents) {
        g_logged = count - kEvents;
        lost = true;  // unless the oldest one left is from before this frame
    }
    int lines[2] = {}, left[2] = {};
    OptLog(0, "io frame=%llu %.2f ms", static_cast<unsigned long long>(frame), frameMs);
    for (; g_logged < count; ++g_logged) {
        const Event& slot = g_events[g_logged % kEvents];
        const LONG64 number = slot.number;
        MemoryBarrier();
        const Event e = {number, slot.endQpc, slot.cycles, slot.bytes, slot.offset, slot.name, slot.status, slot.tid, slot.kind};
        MemoryBarrier();
        if (number != g_logged + 1 || slot.number != number) continue;  // still being written, or written over
        if (e.endQpc >= endQpc) break;
        if (e.endQpc < startQpc) {
            lost = false;
            continue;
        }
        const int who = e.tid == g_main ? 0 : 1;
        if (lines[who] >= (who ? kOtherLines : kMainLines)) {
            ++left[who];
            continue;
        }
        ++lines[who];
        char name[3 * kMaxNameLength + 1] = "-";
        if (e.name) {
            const Name& n = g_names[e.name];
            name[WideCharToMultiByte(CP_UTF8, 0, g_nameChars + n.at, n.length, name, sizeof(name) - 1, nullptr, nullptr)] = '\0';
        }
        OptLog(0, "io frame=%llu %s %s %.4f ms %llu B at %lld status %08lx %s", static_cast<unsigned long long>(frame),
               who ? "other" : "main", kKindNames[e.kind], static_cast<double>(e.cycles) * msPerCycle,
               static_cast<unsigned long long>(e.bytes), static_cast<long long>(e.offset),
               static_cast<unsigned long>(e.status), name);
    }
    if (left[0] || left[1] || lost) {
        OptLog(0, "io frame=%llu not listed: main %d, other %d%s", static_cast<unsigned long long>(frame), left[0], left[1],
               lost ? ", earlier ones lost" : "");
    }
}
