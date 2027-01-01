// The real hooks in this process, with real files, mappings and allocations. Nothing of the game.
#include "../src/io_trace.cpp"
#include <cassert>
#include <malloc.h>
#include <process.h>
#include <string>

template <typename T>
static bool EndsWith(const T& text, const T& end) {
    return text.size() >= end.size() && text.compare(text.size() - end.size(), end.size(), end) == 0;
}

static int __cdecl FakeInflate(void* stream, int flush) {
    *reinterpret_cast<uint32_t*>(static_cast<uint8_t*>(stream) + 24) -= 700;
    return flush;
}

static const Frame& Next() {
    static size_t frame = 0;
    IoTraceFrame(frame);
    return g_rows[frame++];
}

static std::string Contents(const wchar_t* path) {
    FILE* f = _wfopen(path, L"rb");
    std::string text;
    for (int c; (c = fgetc(f)) != EOF;) text += static_cast<char>(c);
    fclose(f);
    return text;
}

static DWORD WINAPI Reader(LPVOID path) {
    char buffer[1000];
    DWORD done = 0;
    HANDLE file = CreateFileW(static_cast<const wchar_t*>(path), GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, 0, nullptr);
    assert(ReadFile(file, buffer, sizeof(buffer), &done, nullptr) && done == sizeof(buffer));
    CloseHandle(file);
    return 0;
}

static DWORD WINAPI Writer(LPVOID) {
    FILE* csv = _wfopen(L"rows.csv", L"wb");
    IoTraceCsvHeader(csv);
    fputc('\n', csv);
    IoTraceCsvRow(csv, 1, 1.0);
    fputc('\n', csv);
    fclose(csv);
    return 0;
}

static void Run(LPTHREAD_START_ROUTINE routine, void* argument) {
    HANDLE thread = CreateThread(nullptr, 0, routine, argument, 0, nullptr);
    WaitForSingleObject(thread, INFINITE);
    CloseHandle(thread);
}

int main() {
    wchar_t path[MAX_PATH];
    GetModuleFileNameW(nullptr, path, MAX_PATH);
    if (!wcsstr(path, L"WorldOfTanks.exe")) {  // the settings and the log only exist under the game's name
        assert(CopyFileW(path, L"WorldOfTanks.exe", FALSE));
        return static_cast<int>(_wspawnl(_P_WAIT, L"WorldOfTanks.exe", L"WorldOfTanks.exe", nullptr));
    }
    GetFullPathNameW(L"io trace \x017C.bin", MAX_PATH, path, nullptr);
    FILE* f = _wfopen(path, L"wb");
    const std::string data(200000, 'x');
    fwrite(data.data(), 1, data.size(), f);
    fclose(f);
    assert(g_eventCount == 0 && !g_ntReadFile && !g_rows);  // nothing until it is asked for

    FILE* ini = _wfopen(L"wot_cpu_opt.ini", L"wb");
    assert(!GetCpuOptConfig().ioTrace);
    fputs("[CpuOpt]\nLogLevel=0\nIoTrace=1\n", ini);
    fclose(ini);
    InitCpuOptConfigAndLog(nullptr);
    assert(IsTargetGameExe() && GetCpuOptConfig().ioTrace);

    assert(InitIoTrace(GetCurrentThreadId(), 64));
    assert(g_ntCreateFile && g_ntOpenFile && g_ntReadFile && g_ntWriteFile && g_ntQueryAttributes &&
           g_ntQueryFullAttributes && g_ntCreateSection && g_ntMapView && g_ntAllocate && g_ntClose);
    assert(g_heapAlloc && g_heapReAlloc && g_heapFree && !g_inflate);  // this is not the game's EXE
    Next();

    // Row 1: files
    char buffer[4096];
    DWORD done = 0;
    WIN32_FILE_ATTRIBUTE_DATA attributes;
    assert(GetFileAttributesExW(path, GetFileExInfoStandard, &attributes));
    HANDLE file = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, 0, nullptr);
    assert(file != INVALID_HANDLE_VALUE);
    assert(CreateFileW(L"missing.bin", GENERIC_READ, 0, nullptr, OPEN_EXISTING, 0, nullptr) == INVALID_HANDLE_VALUE);
    assert(GetLastError() == ERROR_FILE_NOT_FOUND);
    assert(ReadFile(file, buffer, 4096, &done, nullptr) && done == 4096);
    assert(ReadFile(file, buffer, 1000, &done, nullptr) && done == 1000);
    const LONG64 secondRead = g_eventCount;
    OVERLAPPED at = {};
    at.Offset = 199000;
    assert(ReadFile(file, buffer, 4096, &done, &at) && done == 1000);
    HANDLE section = CreateFileMappingW(file, nullptr, PAGE_READONLY, 0, 0, nullptr);
    const void* view = MapViewOfFile(section, FILE_MAP_READ, 0, 65536, 1000);
    assert(view && *static_cast<const char*>(view) == 'x');
    const LONG64 mapped = g_eventCount;
    const Frame files = Next();
    assert(files.calls[0][kStat] == 1 && files.calls[0][kOpen] == 2);
    assert(files.calls[0][kRead] == 3 && files.bytes[0][kRead] == 6096 && files.cycles[0][kRead] > 0);
    assert(files.calls[0][kMap] == 2 && files.bytes[0][kMap] >= 1000);
    assert(files.calls[1][kRead] == 0 && files.calls[0][kUnpack] == 0);
    const auto name = [](const Event& e) { return std::wstring(g_nameChars + g_names[e.name].at, g_names[e.name].length); };
    const Event& second = g_events[secondRead - 1];
    assert(second.kind == kRead && second.offset == 4096 && second.bytes == 1000 && EndsWith(name(second), std::wstring(path)));
    assert(g_events[secondRead].offset == 199000 && g_events[secondRead].bytes == 1000);
    const Event& mapping = g_events[mapped - 1];
    assert(mapping.kind == kMap && mapping.offset == 65536 && EndsWith(name(mapping), std::wstring(path)));
    UnmapViewOfFile(view);
    CloseHandle(section);
    CloseHandle(file);
    assert(NameOf(file) == 0);

    // Row 2: another thread's calls are kept apart
    Next();
    LARGE_INTEGER start, end;
    QueryPerformanceCounter(&start);
    Run(Reader, path);
    const Frame& other = Next();
    assert(other.calls[0][kRead] == 0 && other.calls[1][kRead] == 1 && other.bytes[1][kRead] == 1000);
    assert(other.calls[1][kOpen] == 1);

    // Row 3: allocations and unpacking
    void* pages = VirtualAlloc(nullptr, 1 << 20, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE);
    void* volatile large = malloc(300000);
    for (int i = 0; i < 1000; ++i) {
        void* volatile small = malloc(40);
        free(small);
    }
    alignas(8) uint8_t stream[88] = {};
    *reinterpret_cast<uint32_t*>(stream + 24) = 1000;
    g_inflate = &FakeInflate;
    assert(Hook_Inflate(stream, 4) == 4);
    const Frame& memory = Next();
    assert(memory.calls[0][kVirtualAlloc] >= 1 && memory.bytes[0][kVirtualAlloc] >= 1 << 20);
    assert(memory.calls[0][kHeap] >= 1 && memory.bytes[0][kHeap] >= 300000);
    assert(memory.heapCalls >= 2000 && memory.heapCycles > 0);
    assert(memory.calls[0][kUnpack] == 1 && memory.bytes[0][kUnpack] == 700);
    free(large);
    VirtualFree(pages, 0, MEM_RELEASE);
    QueryPerformanceCounter(&end);

    // The writer's own calls do not count; rows have one value per column.
    Next();
    Run(Writer, nullptr);
    const Frame& own = Next();
    assert(own.calls[1][kWrite] == 0);
    const std::string csv = Contents(L"rows.csv");
    const size_t line = csv.find('\n');
    const auto commas = [](const std::string& text) { size_t n = 0; for (char c : text) n += c == ','; return n; };
    assert(commas(csv.substr(0, line)) == 2 * 3 * kKinds + 3 && commas(csv.substr(line)) == commas(csv.substr(0, line)));

    // The log names the files, also with LogLevel=0.
    IoTraceLogFrame(2, static_cast<uint64_t>(start.QuadPart), static_cast<uint64_t>(end.QuadPart), 13.0, 1.0);
    const std::string log = Contents(L"wot_cpu_opt.log");
    const size_t read = log.find("io frame=2 other read ");
    assert(read != std::string::npos);
    const std::string row = log.substr(read, log.find('\n', read) - read);
    assert(row.find(" 1000 B at 0 status 00000000 ") != std::string::npos && EndsWith(row, std::string("io trace \xC5\xBC.bin")));
    assert(log.find("main unpack") != std::string::npos && log.find("4096 B") == std::string::npos);

    // A frame past the last row is dropped; a flood keeps the newest events.
    IoTraceFrame(SIZE_MAX);
    g_writer = 0;
    for (LONG64 i = 0; i < kEvents + 10; ++i) Record(kStat, 1, 0);
    g_writer = GetCurrentThreadId();
    IoTraceLogFrame(7, static_cast<uint64_t>(start.QuadPart), static_cast<uint64_t>(end.QuadPart), 13.0, 1.0);
    assert(g_logged == g_eventCount - kEvents);  // stopped at the first later event
    assert(Contents(L"wot_cpu_opt.log").find("io frame=7 not listed: main 0, other 0, earlier ones lost") != std::string::npos);
    return 0;
}
