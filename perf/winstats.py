"""System counters for the battle recorder, read straight from Windows (stdlib only).

Everything here asks the kernel for system-wide statistics. No handle to any other process is
opened, so the game is never touched. Times are CPU milliseconds unless stated otherwise.
"""
from __future__ import annotations

import ctypes
import struct
from ctypes import wintypes as w

_ntdll = ctypes.WinDLL("ntdll")
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_nt_query = _ntdll.NtQuerySystemInformation
_nt_query.argtypes = [ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
_nt_query.restype = ctypes.c_long
_STATUS_INFO_LENGTH_MISMATCH = -1073741820
_PROCESS_INFO, _PROCESSOR_TIMES = 5, 8

# SYSTEM_PROCESS_INFORMATION (x64): next, thread count, private working set, hard faults, thread
# high mark, cycles, create, user, kernel, name length, name pointer.
_PROC = struct.Struct("<IIqIIQqqqHH4xQ")
_PROC_PID, _PROC_FAULTS, _PROC_WS, _PROC_PRIVATE, _PROC_IO = 80, 128, 144, 200, 232
_PROC_SIZE = 256
# SYSTEM_THREAD_INFORMATION: kernel, user, create, wait time, start, pid, tid, prio, base prio, switches.
_THREAD = struct.Struct("<qqqI4xQQQiiIII4x")
_CORE = struct.Struct("<qqqqqI4x")


def qpc() -> int:
    value = ctypes.c_longlong()
    _k32.QueryPerformanceCounter(ctypes.byref(value))
    return value.value


def qpc_frequency() -> int:
    value = ctypes.c_longlong()
    _k32.QueryPerformanceFrequency(ctypes.byref(value))
    return value.value


class Proc:
    __slots__ = ("pid", "name", "cpu", "hard_faults", "faults", "ws", "private", "read", "write",
                 "created", "offset", "thread_count")


class ProcessTable:
    """One kernel call returns every process and thread; only the fields we keep are decoded."""

    def __init__(self) -> None:
        self._buf = ctypes.create_string_buffer(2 << 20)
        self._names: dict[tuple[int, int], str] = {}

    def snapshot(self) -> list[Proc]:
        needed = ctypes.c_ulong()
        while True:
            status = _nt_query(_PROCESS_INFO, self._buf, len(self._buf), ctypes.byref(needed))
            if status != _STATUS_INFO_LENGTH_MISMATCH:
                break
            self._buf = ctypes.create_string_buffer(needed.value + (1 << 20))
        if status < 0:
            raise OSError(f"NtQuerySystemInformation failed: 0x{status & 0xffffffff:08x}")
        buf, out, names, offset = self._buf, [], {}, 0
        while True:
            (nxt, threads, _priv_ws, hard, _high, _cycles, created, user, kernel,
             name_len, _name_max, name_ptr) = _PROC.unpack_from(buf, offset)
            p = Proc()
            p.pid = struct.unpack_from("<Q", buf, offset + _PROC_PID)[0]
            key = (p.pid, created)
            name = self._names.get(key)
            if name is None:
                name = ctypes.wstring_at(name_ptr, name_len // 2) if name_ptr else ("Idle" if p.pid == 0 else "System")
            p.name = names[key] = name
            p.cpu = (user + kernel) / 1e4
            p.created, p.hard_faults, p.offset, p.thread_count = created, hard, offset, threads
            p.faults = struct.unpack_from("<I", buf, offset + _PROC_FAULTS)[0]
            p.ws = struct.unpack_from("<Q", buf, offset + _PROC_WS)[0]
            p.private = struct.unpack_from("<Q", buf, offset + _PROC_PRIVATE)[0]
            p.read, p.write = struct.unpack_from("<qq", buf, offset + _PROC_IO)
            out.append(p)
            if not nxt:
                break
            offset += nxt
        self._names = names
        return out

    def threads(self, proc: Proc) -> dict[int, tuple[float, int, int]]:
        """tid -> (cpu ms, context switches, creation time) for a process of the LAST snapshot."""
        out, base = {}, proc.offset + _PROC_SIZE
        for i in range(proc.thread_count):
            t = _THREAD.unpack_from(self._buf, base + i * _THREAD.size)
            out[t[6]] = ((t[0] + t[1]) / 1e4, t[9], t[2])
        return out


def core_times(count: int) -> list[tuple[float, float]]:
    """(idle ms, interrupt+DPC ms) per logical processor since boot."""
    buf = ctypes.create_string_buffer(_CORE.size * count)
    got = ctypes.c_ulong()
    status = _nt_query(_PROCESSOR_TIMES, buf, len(buf), ctypes.byref(got))
    if status < 0:
        raise OSError(f"processor times failed: 0x{status & 0xffffffff:08x}")
    out = []
    for i in range(got.value // _CORE.size):
        idle, _kernel, _user, dpc, interrupt, _n = _CORE.unpack_from(buf, i * _CORE.size)
        out.append((idle / 1e4, (dpc + interrupt) / 1e4))
    return out


def core_classes(count: int) -> list[int]:
    """Efficiency class per logical processor (higher = faster core), or [] when unknown."""
    needed = ctypes.c_ulong()
    fn = _k32.GetSystemCpuSetInformation
    fn.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong), w.HANDLE, ctypes.c_ulong]
    fn(None, 0, ctypes.byref(needed), None, 0)
    buf = ctypes.create_string_buffer(max(needed.value, 1))
    if not fn(buf, len(buf), ctypes.byref(needed), None, 0):
        return []
    out, offset = [0] * count, 0
    while offset + 32 <= needed.value:
        size, _kind, _id, _group, logical, _core, _llc, _numa, eff = struct.unpack_from("<IIIHBBBBB", buf, offset)
        if logical < count:
            out[logical] = eff
        offset += size
    return out


class _MemoryStatus(ctypes.Structure):
    _fields_ = [("length", w.DWORD), ("load", w.DWORD)] + [
        (n, ctypes.c_ulonglong) for n in ("total", "avail", "commit_limit", "commit_avail", "v", "va", "vx")]


def memory() -> tuple[int, int, int, int]:
    """(total RAM, available RAM, commit limit, commit available) in bytes."""
    m = _MemoryStatus(length=ctypes.sizeof(_MemoryStatus))
    _k32.GlobalMemoryStatusEx(ctypes.byref(m))
    return m.total, m.avail, m.commit_limit, m.commit_avail


_k32.CreateFileW.restype = w.HANDLE
_k32.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
_k32.DeviceIoControl.argtypes = [w.HANDLE, w.DWORD, ctypes.c_void_p, w.DWORD, ctypes.c_void_p, w.DWORD,
                                 ctypes.POINTER(w.DWORD), ctypes.c_void_p]
_k32.CloseHandle.argtypes = [w.HANDLE]
_INVALID = w.HANDLE(-1).value


def _ioctl(handle, code: int, size: int) -> bytes | None:
    out, got = ctypes.create_string_buffer(size), w.DWORD()
    ok = _k32.DeviceIoControl(handle, code, None, 0, out, size, ctypes.byref(got), None)
    return out.raw[:got.value] if ok else None


def _open_device(path: str):
    # Zero access rights: enough for statistics, needs no admin, can't read or write the disk.
    handle = _k32.CreateFileW(path, 0, 3, None, 3, 0, None)
    return None if handle in (None, _INVALID) else handle


class Disks:
    """Physical-disk counters for the drives behind the given letters."""

    def __init__(self, letters: str = "CDEFGHIJKLMNOPQRSTUVWXYZAB") -> None:
        self._handles: dict[str, int] = {}
        numbers: dict[int, str] = {}
        for letter in letters:
            volume = _open_device(f"\\\\.\\{letter}:")
            if volume is None:
                continue
            raw = _ioctl(volume, 0x2D1080, 12)  # IOCTL_STORAGE_GET_DEVICE_NUMBER
            _k32.CloseHandle(volume)
            if raw and len(raw) == 12:
                kind, number, _part = struct.unpack("<III", raw)
                if kind == 7:  # FILE_DEVICE_DISK
                    numbers[number] = numbers.get(number, "") + letter
        for number, names in sorted(numbers.items()):
            handle = _open_device(f"\\\\.\\PhysicalDrive{number}")
            if handle is not None:
                self._handles[names] = handle

    def read(self) -> dict[str, tuple[int, int, float, int]]:
        """letters -> (bytes read, bytes written, read ms, reads)."""
        out = {}
        for names, handle in self._handles.items():
            raw = _ioctl(handle, 0x70020, 88)  # IOCTL_DISK_PERFORMANCE
            if raw and len(raw) >= 48:
                read, written, read_time, _wt, _idle, reads = struct.unpack_from("<qqqqqI", raw)
                out[names] = (read, written, read_time / 1e4, reads)
        return out

    def close(self) -> None:
        for handle in self._handles.values():
            _k32.CloseHandle(handle)
        self._handles = {}


class _CounterValue(ctypes.Structure):
    _fields_ = [("status", w.DWORD), ("value", ctypes.c_double)]


class _CounterItem(ctypes.Structure):
    _fields_ = [("name", w.LPWSTR), ("fmt", _CounterValue)]


class GpuCounters:
    """Windows' own GPU counters (what Task Manager shows), through PDH."""

    PATHS = {
        "engine": r"\GPU Engine(*)\Utilization Percentage",
        "proc_dedicated": r"\GPU Process Memory(*)\Dedicated Usage",
        "proc_shared": r"\GPU Process Memory(*)\Shared Usage",
        "dedicated": r"\GPU Adapter Memory(*)\Dedicated Usage",
        "shared": r"\GPU Adapter Memory(*)\Shared Usage",
    }

    def __init__(self) -> None:
        self._pdh = ctypes.WinDLL("pdh")
        self._pdh.PdhAddEnglishCounterW.argtypes = [w.HANDLE, w.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(w.HANDLE)]
        self._pdh.PdhCollectQueryData.argtypes = [w.HANDLE]
        self._pdh.PdhCloseQuery.argtypes = [w.HANDLE]
        self._pdh.PdhGetFormattedCounterArrayW.argtypes = [
            w.HANDLE, w.DWORD, ctypes.POINTER(w.DWORD), ctypes.POINTER(w.DWORD), ctypes.c_void_p]
        self._query = w.HANDLE()
        if self._pdh.PdhOpenQueryW(None, None, ctypes.byref(self._query)):
            raise OSError("PdhOpenQuery failed")
        self._counters = {}
        for key, path in self.PATHS.items():
            handle = w.HANDLE()
            if self._pdh.PdhAddEnglishCounterW(self._query, path, None, ctypes.byref(handle)) == 0:
                self._counters[key] = handle
        if not self._counters:
            self.close()
            raise OSError("Windows has no GPU counters")
        self._pdh.PdhCollectQueryData(self._query)

    def read(self) -> dict[str, dict[str, float]]:
        self._pdh.PdhCollectQueryData(self._query)
        return {key: self._array(handle) for key, handle in self._counters.items()}

    def _array(self, handle) -> dict[str, float]:
        fmt = 0x200 | 0x8000  # PDH_FMT_DOUBLE | NOCAP100
        size, count = w.DWORD(), w.DWORD()
        self._pdh.PdhGetFormattedCounterArrayW(handle, fmt, ctypes.byref(size), ctypes.byref(count), None)
        if not size.value:
            return {}
        size.value += 4096  # instances can appear between the two calls
        buf = ctypes.create_string_buffer(size.value)
        if self._pdh.PdhGetFormattedCounterArrayW(handle, fmt, ctypes.byref(size), ctypes.byref(count), buf):
            return {}
        items = ctypes.cast(buf, ctypes.POINTER(_CounterItem))
        out: dict[str, float] = {}
        for i in range(count.value):
            if items[i].fmt.status in (0, 1) and items[i].fmt.value:
                out[items[i].name] = out.get(items[i].name, 0.0) + items[i].fmt.value
        return out

    def close(self) -> None:
        if self._query:
            self._pdh.PdhCloseQuery(self._query)
            self._query = w.HANDLE()
