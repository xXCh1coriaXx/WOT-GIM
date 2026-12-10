"""List processes started from the given folders: an install's own Python (GUI, tray, shadow tool) and WoT Perf.

The uninstaller runs this before touching anything: removing files under a running
interpreter leaves a half-deleted install behind. Exit code 3 means something is still running.
"""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
EXIT_RUNNING = 3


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
    folders = argv or [os.path.dirname(sys.executable)]
    running = [found for folder in folders for found in processes_under(folder, exclude_pid=os.getpid())]
    for pid, path in running:
        print(f"{pid}\t{path}")
    return EXIT_RUNNING if running else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
