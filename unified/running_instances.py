"""List WOT G.I.M processes started from an install's own Python (GUI, tray, shadow tool).

The uninstaller runs this before touching anything: removing files under a running
interpreter leaves a half-deleted install behind. Exit code 3 means something is still running.
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
from ctypes import wintypes

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
EXIT_RUNNING = 3
TH32CS_SNAPPROCESS = 0x2
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


_KERNEL32_LOCK = threading.Lock()
_KERNEL32_MOD = None


def _kernel32():
    global _KERNEL32_MOD
    with _KERNEL32_LOCK:
        if _KERNEL32_MOD is None:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.QueryFullProcessImageNameW.argtypes = [
                wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
            ]
            k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
            k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
            k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
            k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
            k32.Process32FirstW.restype = wintypes.BOOL
            k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
            k32.Process32NextW.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL
            _KERNEL32_MOD = k32
        return _KERNEL32_MOD


def _image_path(pid: int) -> str | None:
    kernel32 = _kernel32()
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        size = wintypes.DWORD(32768)
        buf = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return None
        return buf.value
    finally:
        kernel32.CloseHandle(handle)


def _all_pids() -> list[int]:
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    count = 4096
    while True:
        pids = (wintypes.DWORD * count)()
        needed = wintypes.DWORD()
        if not psapi.EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(needed)):
            raise ctypes.WinError(ctypes.get_last_error())
        if needed.value < ctypes.sizeof(pids):
            return [pids[i] for i in range(needed.value // ctypes.sizeof(wintypes.DWORD))]
        count *= 2


def running_process_names() -> set[str]:
    """Lowercase executable names of all running processes via a single Toolhelp32 snapshot."""
    kernel32 = _kernel32()
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot in (None, INVALID_HANDLE_VALUE):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        names: set[str] = set()
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            names.add(entry.szExeFile.lower())
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        return names
    finally:
        kernel32.CloseHandle(snapshot)


def is_process_running(image_name: str) -> bool:
    """Whether a process with this executable name runs. One in-memory snapshot, no subprocess, so it is cheap to poll."""
    return image_name.lower() in running_process_names()


def is_wot_running(*, lightweight: bool = False) -> bool:
    """Fail closed for mutations. Uses Toolhelp32 process snapshot on Windows."""
    try:
        return is_process_running("WorldOfTanks.exe")
    except OSError as error:
        if lightweight:
            return False
        raise RuntimeError("Could not check whether World of Tanks is running") from error


def processes_matching(targets: list[str], *, exclude_pid: int | None = None) -> list[tuple[int, str]]:
    """(pid, image path) of every process matching any exact executable path or folder in ``targets``."""
    normalized = [os.path.normcase(os.path.abspath(t)).rstrip("\\/") for t in targets]
    exact = set(normalized)
    prefixes = tuple(t + os.sep for t in normalized)
    found = []
    for pid in _all_pids():
        if pid in (0, exclude_pid):
            continue
        path = _image_path(pid)
        if not path:
            continue
        norm = os.path.normcase(path)
        if norm in exact or norm.startswith(prefixes):
            found.append((pid, path))
    return found


def processes_under(folder: str, *, exclude_pid: int | None = None) -> list[tuple[int, str]]:
    """(pid, image path) of every process whose executable lives inside ``folder``."""
    return processes_matching([folder], exclude_pid=exclude_pid)


def main(argv: list[str]) -> int:
    targets = argv if argv else [os.path.dirname(sys.executable)]
    running = processes_matching(targets, exclude_pid=os.getpid())
    for pid, path in running:
        print(f"{pid}\t{path}")
    return EXIT_RUNNING if running else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
