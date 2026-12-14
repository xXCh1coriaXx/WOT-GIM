"""List WOT G.I.M processes started from an install's own Python (GUI, tray, shadow tool).

The uninstaller runs this before touching anything: removing files under a running
interpreter leaves a half-deleted install behind. Exit code 3 means something is still running.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from ctypes import wintypes

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
EXIT_RUNNING = 3
TH32CS_SNAPPROCESS = 0x2
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


def _image_path(pid: int) -> str | None:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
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


class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def is_process_running(image_name: str) -> bool:
    """Whether a process with this executable name runs. One in-memory snapshot, no subprocess, so it is cheap to poll."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.Process32FirstW.argtypes = kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot in (None, INVALID_HANDLE_VALUE):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        wanted = image_name.lower()
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            if entry.szExeFile.lower() == wanted:
                return True
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        return False
    finally:
        kernel32.CloseHandle(snapshot)


def is_wot_running(*, lightweight: bool = False) -> bool:
    """Fail closed for mutations. Display-only polling uses a process snapshot."""
    if lightweight:
        try:
            return is_process_running("WorldOfTanks.exe")
        except OSError:
            return False
    try:
        result = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq WorldOfTanks.exe", "/NH"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError("Could not check whether World of Tanks is running") from error
    if result.returncode:
        raise RuntimeError("Could not check whether World of Tanks is running")
    return "worldoftanks.exe" in (result.stdout or "").lower()


def processes_under(folder: str, *, exclude_pid: int | None = None) -> list[tuple[int, str]]:
    """(pid, image path) of every process whose executable lives inside ``folder``."""
    prefix = os.path.normcase(os.path.abspath(folder)).rstrip("\\/") + os.sep
    found = []
    for pid in _all_pids():
        if pid in (0, exclude_pid):
            continue
        path = _image_path(pid)
        if path and os.path.normcase(path).startswith(prefix):
            found.append((pid, path))
    return found


def main(argv: list[str]) -> int:
    folder = argv[0] if argv else os.path.dirname(sys.executable)
    running = processes_under(folder, exclude_pid=os.getpid())
    for pid, path in running:
        print(f"{pid}\t{path}")
    return EXIT_RUNNING if running else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
