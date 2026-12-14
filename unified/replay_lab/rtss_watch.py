"""Read-only look at RivaTuner Statistics Server during an FSR replay.

RTSS lists every process whose rendering it hooked in its shared memory (RTSSSharedMemoryV2), with the
graphics API and frame counters (SDK: Include/RTSSSharedMemory.h). Its hook DLL is loaded into almost every
program, so that alone proves nothing; an entry with D3D11 frames means RTSS drew its overlay into the game.
Nothing is written: the mapping is opened read-only and only if RTSS created it.
"""

import ctypes
import statistics
import struct
import sys
import threading
from ctypes import wintypes
from pathlib import Path
from typing import List, Optional, Tuple

NAME = "RTSSSharedMemoryV2"
SIGNATURE = 0x52545353  # "RTSS"
FILE_MAP_READ = 0x0004
APIS = {1: "OpenGL", 2: "DirectDraw", 3: "D3D8", 4: "D3D9", 5: "D3D9Ex", 6: "D3D10", 7: "D3D11", 8: "D3D12",
        9: "D3D12 AFR", 10: "Vulkan"}


def entries() -> Optional[List[Tuple[int, str, int, float]]]:
    """(process ID, executable path, API flag, frames per second) per hooked process; None when RTSS isn't running."""
    if sys.platform != "win32":
        return None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenFileMappingW.restype = wintypes.HANDLE
    kernel.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.MapViewOfFile.restype = ctypes.c_void_p
    kernel.MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
    kernel.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenFileMappingW(FILE_MAP_READ, False, NAME)
    if not handle:
        return None
    view = kernel.MapViewOfFile(handle, FILE_MAP_READ, 0, 0, 0)
    try:
        if not view:
            return None
        signature, _version, size, offset, count = struct.unpack("<5I", ctypes.string_at(view, 20))
        if signature != SIGNATURE or size < 284 or count > 1024:
            return None
        found = []
        for index in range(count):
            base = view + offset + index * size
            (pid,) = struct.unpack("<I", ctypes.string_at(base, 4))
            if not pid:
                continue
            name = ctypes.string_at(base + 4, 260).split(b"\0", 1)[0].decode("mbcs", "replace")
            flags, time0, time1, frames, _frame_time = struct.unpack("<5I", ctypes.string_at(base + 264, 20))
            fps = 1000.0 * frames / (time1 - time0) if time0 and time1 > time0 else 0.0
            found.append((pid, name, flags & 0xFFFF, fps))
        return found
    finally:
        if view:
            kernel.UnmapViewOfFile(view)
        kernel.CloseHandle(handle)


class Watch(threading.Thread):
    """Samples RTSS every few seconds for one executable until stop() is called."""

    def __init__(self, exe: Path, period: float = 5.0) -> None:
        super().__init__(daemon=True)
        self.exe = str(exe).casefold()
        self.period = period
        self.stopped = threading.Event()
        self.running = False  # RTSS was seen at least once
        self.apis: set = set()
        self.fps: List[float] = []

    def sample(self) -> None:
        listed = entries()
        if listed is None:
            return
        self.running = True
        for _pid, name, api, fps in listed:
            if name.casefold() == self.exe:
                self.apis.add(api)
                if api and fps > 0:
                    self.fps.append(fps)

    def run(self) -> None:
        while not self.stopped.wait(self.period):
            try:
                self.sample()
            except (OSError, ValueError, struct.error):
                pass

    def stop(self) -> str:
        self.stopped.set()
        self.join(timeout=self.period + 1)
        if not self.running:  # a run shorter than one period still learns whether RTSS is there
            try:
                self.sample()
            except (OSError, ValueError, struct.error):
                pass
        return self.summary()

    def summary(self) -> str:
        if not self.running:
            return "RTSS wasn't running, so there was no overlay or RTSS frame cap."
        if not self.apis:
            return "RTSS was running but never hooked the game's rendering, so it couldn't draw its overlay or cap FPS."
        names = ", ".join(sorted(APIS.get(api, "no graphics API") for api in self.apis))
        if not self.fps:
            return f"RTSS hooked the game ({names}) but counted no frames there, so its overlay wasn't drawn."
        # Loading and exit give single near-zero samples, so a long run reports its 5% low instead of the minimum.
        if len(self.fps) >= 20:
            low = f"5% low {statistics.quantiles(self.fps, n=20)[0]:.0f}"
        else:
            low = f"lowest {min(self.fps):.0f}"
        return (f"RTSS drew its overlay into the game ({names}). FPS seen by RTSS: median "
                f"{statistics.median(self.fps):.0f}, {low}, over {len(self.fps)} samples.")
