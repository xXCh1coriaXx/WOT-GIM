"""Whole-frame CPU and GPU time of one replay, for stock against optimized comparisons.

    python scripts/dev/replay_bench.py run stock1 battle.wotreplay --out D:/bench --variant stock
    python scripts/dev/replay_bench.py run opt1 battle.wotreplay --out D:/bench --variant opt --mod core.wotmod
    python scripts/dev/replay_bench.py compare D:/bench --baseline stock1 stock2 --candidate opt1 opt2
    python scripts/dev/replay_bench.py restore

Starts the game, so ask its owner first. Every file it replaces is copied to GAME/.replay_bench_backup before anything
changes and put back afterwards; "restore" does that after a crash or power cut. It closes only the game process it started.

Every variant is measured the same way. version.dll records the frames; for "stock" all its optimizations are off,
the EXE is the stock one, and no proxy or mod package is installed.
  low1_fps, low01_fps   average FPS over the slowest 1% and 0.1% of frames; higher is better
  over7, over12   frames longer than 7 ms and 12 ms in the measured window
  cpu_ms   time from the end of one Present to the start of the next
  main_ms, render_ms   processor time per frame of the main thread, which presents, and of the Render Command Thread
  cpu_speed   processor speed in % of the base clock: runs at different speeds do not compare
  core_ms  processor time of the whole process per frame, over all threads
  gpu_ms   graphics card load times frame time. The load comes from the NVIDIA driver, or MSI Afterburner on other cards,
           and covers the whole card. Without either it uses the Windows "GPU Engine" counter, which was seen to freeze
           during runs on an NVIDIA laptop
Take cpu_ms from a small window, where the graphics card is not the limit, and gpu_ms from full resolution. A window saved
as maximized ignores its size, so pass --pref windowMode=0 --pref isWindowMaximized=false with the size.
--mouse frees the replay camera and swings it hard, the same way in every run; compare it only with other --mouse
runs. Clocks are not locked, so gpu_mhz is reported: compare gpu_ms only between runs with similar clocks.
--cpu-ini is the INI template that belongs to --cpu-dll. --cpu ProfileEveryMs=4 --cpu Profile=1 samples every frame
for scripts/dev/cpu_profile.py; such a run is for finding work, not for timing.
"""
import argparse
import csv
import ctypes
import functools
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from datetime import datetime
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = json.loads((ROOT / "client_manifest.json").read_text(encoding="utf-8"))
GAME = Path(r"C:\Games\World_of_Tanks_EU")
PREFS = Path.home() / "AppData/Roaming/Wargaming.net/WorldOfTanks/preferences.xml"
CPU_DIST = ROOT / "shadows/dist/cpu_opt"
PROXY_DIST = ROOT / "shadows/dist/proxy"
BACKUP = ".replay_bench_backup"
RUN_FILES = ("wot_cpu_opt_frames.csv", "wot_cpu_opt.log", "eu_shadow_proxy.log", "wot_cpu_opt_profile.json",
             "wot_cpu_opt_py.log", "wot_cpu_opt_profile.jsonl")
WIN64_FILES = ("WorldOfTanks.exe", "version.dll", "wot_cpu_opt.ini", "d3d11.dll", "eu_shadow_proxy.ini",
               "eu_shadow_track_mud.bin") + RUN_FILES
SWITCHES = ("TimerRes05ms", "DisableEcoQoS", "ProcessPriority", "ThreadPriority", "Mmcss", "PinMainRender",
            "PinTbbWorkers", "TbbOptimize", "PythonGcOpt", "PythonEnterOpt", "MarkerIdleOpt", "MarkerHealthOpt",
            "PythonRefOpt", "PythonCacheOpt", "UiPaceOpt", "UiHiddenOpt")
BATTLE_START = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+)\].*log battle loading finished", re.M)
METRICS = ("low1_fps", "low01_fps", "over7", "over12", "cpu_ms", "cpu_p99_ms", "main_ms", "main_p99_ms",
           "render_ms", "core_ms", "gpu_ms", "frame_ms", "cpu_speed", "gpu_mhz")

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(ctypes.c_uint64)] * 4
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.SetThreadExecutionState.argtypes = [wintypes.DWORD]


class RawCounter(ctypes.Structure):
    _fields_ = [("status", wintypes.DWORD), ("time", wintypes.FILETIME), ("first", ctypes.c_int64),
                ("second", ctypes.c_int64), ("multi", wintypes.DWORD)]


class RawItem(ctypes.Structure):
    _fields_ = [("name", wintypes.LPWSTR), ("value", RawCounter)]


class GpuBusy:
    """Busy seconds of one process on each GPU engine, of every type: raised priority can move the work to another."""

    def __init__(self, pid):
        self.pdh, self.prefix = ctypes.WinDLL("pdh"), f"pid_{pid}_"
        self.query, self.counter = ctypes.c_void_p(), ctypes.c_void_p()
        self._check(self.pdh.PdhOpenQueryW(None, None, ctypes.byref(self.query)))
        self._check(self.pdh.PdhAddEnglishCounterW(
            self.query, r"\GPU Engine(*)\Running Time", None, ctypes.byref(self.counter)))

    @staticmethod
    def _check(status):
        if status:
            raise OSError(f"PDH error 0x{status & 0xFFFFFFFF:08x}")

    def read(self):
        self._check(self.pdh.PdhCollectQueryData(self.query))
        size, count = wintypes.DWORD(0), wintypes.DWORD(0)
        self.pdh.PdhGetRawCounterArrayW(self.counter, ctypes.byref(size), ctypes.byref(count), None)
        buffer = ctypes.create_string_buffer(size.value)
        self._check(self.pdh.PdhGetRawCounterArrayW(self.counter, ctypes.byref(size), ctypes.byref(count), buffer))
        items = ctypes.cast(buffer, ctypes.POINTER(RawItem))
        return {items[i].name[len(self.prefix):]: items[i].value.first / 1e7
                for i in range(count.value) if items[i].name.startswith(self.prefix)}

    def close(self):
        self.pdh.PdhCloseQuery(self.query)


class CounterValue(ctypes.Structure):
    _fields_ = [("status", wintypes.DWORD), ("value", ctypes.c_double)]


class CpuSpeed:
    """Processor speed in % of the base clock, averaged over the time since the last read."""

    def __init__(self):
        self.pdh, self.query, self.counter = ctypes.WinDLL("pdh"), ctypes.c_void_p(), ctypes.c_void_p()
        GpuBusy._check(self.pdh.PdhOpenQueryW(None, None, ctypes.byref(self.query)))
        GpuBusy._check(self.pdh.PdhAddEnglishCounterW(
            self.query, r"\Processor Information(_Total)\% Processor Performance", None, ctypes.byref(self.counter)))
        self.pdh.PdhCollectQueryData(self.query)

    def read(self):
        value = CounterValue()
        self.pdh.PdhCollectQueryData(self.query)
        status = self.pdh.PdhGetFormattedCounterValue(self.counter, 0x8200, None, ctypes.byref(value))  # double, no cap
        return value.value if not status else None

    def close(self):
        self.pdh.PdhCloseQuery(self.query)


def process_cpu_seconds(handle):
    times = [ctypes.c_uint64() for _ in range(4)]
    if not kernel32.GetProcessTimes(handle, *map(ctypes.byref, times)):
        raise ctypes.WinError(ctypes.get_last_error())
    return (times[2].value + times[3].value) / 1e7


def qpc():
    value = ctypes.c_int64()
    kernel32.QueryPerformanceCounter(ctypes.byref(value))
    return value.value


def qpc_hz():
    value = ctypes.c_int64()
    kernel32.QueryPerformanceFrequency(ctypes.byref(value))
    return value.value


def foreground_pid():
    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(ctypes.windll.user32.GetForegroundWindow(), ctypes.byref(pid))
    return pid.value


def bring_to_front(pid):
    """Minimizing and restoring activates a window that a background process may not bring forward itself."""
    user32 = ctypes.windll.user32
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    windows = []

    def visit(hwnd, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(wintypes.HWND(hwnd)):
            windows.append(hwnd)
        return True

    user32.EnumWindows(enum_proc(visit), 0)
    for hwnd in windows:
        user32.ShowWindow(wintypes.HWND(hwnd), 6)
        user32.ShowWindow(wintypes.HWND(hwnd), 9)
        user32.SetForegroundWindow(wintypes.HWND(hwnd))


class MouseInput(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("data", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("mouse", MouseInput)]


class FastMouse(threading.Thread):
    """Moves the mouse 1000 times a second while the game is in front: full sweeps left and right, slower up and down."""

    MOVE, LEFT_DOWN, LEFT_UP = 0x1, 0x2, 0x4

    def __init__(self, pid):
        super().__init__(daemon=True)
        self.pid, self.stopped, self.sent = pid, threading.Event(), 0

    def send(self, flags, dx=0, dy=0):
        event = Input(0, MouseInput(dx, dy, 0, flags, 0, 0))
        if foreground_pid() == self.pid:
            self.sent += ctypes.windll.user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(event))

    def run(self):
        rect = wintypes.RECT()
        user32 = ctypes.windll.user32
        if foreground_pid() == self.pid and user32.GetWindowRect(user32.GetForegroundWindow(), ctypes.byref(rect)):
            user32.SetCursorPos((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
            self.send(self.LEFT_DOWN)  # a click frees the camera of a replay
            time.sleep(0.05)
            self.send(self.LEFT_UP)
        begin, step = time.perf_counter(), 0
        while not self.stopped.is_set():
            step += 1
            self.send(self.MOVE, 12 if step % 1000 < 500 else -12, 2 if step % 3000 < 1500 else -2)
            time.sleep(max(0, begin + step / 1000 - time.perf_counter()))


def afterburner_state():
    """The same values from MSI Afterburner's shared memory, for cards without NVML. None if it is not running."""
    kernel32.OpenFileMappingW.restype = wintypes.HANDLE
    kernel32.MapViewOfFile.restype = ctypes.c_void_p
    kernel32.MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
    kernel32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
    mapping = kernel32.OpenFileMappingW(4, False, "MAHMSharedMemory")
    if not mapping:
        return None
    view = kernel32.MapViewOfFile(mapping, 4, 0, 0, 0)
    try:
        if not view or ctypes.c_uint32.from_address(view).value != 0x4D41484D:
            return None
        header, count, size = (ctypes.c_uint32.from_address(view + at).value for at in (8, 12, 16))
        values = {}
        for entry in range(view + header, view + header + count * size, size):
            values.setdefault(ctypes.string_at(entry), ctypes.c_float.from_address(entry + 1300).value)
        state = [values[name] for name in (b"Core clock", b"GPU temperature", b"GPU usage")]
        return state if max(state) < 1e5 else None  # a value it cannot read is FLT_MAX
    except KeyError:
        return None
    finally:
        if view:
            kernel32.UnmapViewOfFile(view)
        kernel32.CloseHandle(mapping)


class Nvml:
    """Clock, temperature and load of the first NVIDIA card, read in this process. Starting nvidia-smi for every sample
    slowed the game for about 100 ms each time: a beat of one slow stretch per second in every run's lows."""

    def __init__(self):
        class Utilization(ctypes.Structure):
            _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]

        self.lib = ctypes.WinDLL(str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvml.dll"))
        self.device, self.clock, self.temperature, self.load = ctypes.c_void_p(), ctypes.c_uint(), ctypes.c_uint(), Utilization()
        if self.lib.nvmlInit_v2() or self.lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(self.device)):
            raise OSError("NVML did not start")

    def read(self):
        if (self.lib.nvmlDeviceGetClockInfo(self.device, 0, ctypes.byref(self.clock))
                or self.lib.nvmlDeviceGetTemperature(self.device, 0, ctypes.byref(self.temperature))
                or self.lib.nvmlDeviceGetUtilizationRates(self.device, ctypes.byref(self.load))):
            return None
        return [float(self.clock.value), float(self.temperature.value), float(self.load.gpu)]


@functools.lru_cache(maxsize=1)
def nvml():
    try:
        return Nvml()
    except (OSError, AttributeError):  # no NVIDIA driver
        return None


def gpu_state():
    """Clock in MHz, temperature and load in %, or None if nothing reports them."""
    card = nvml()
    return (card.read() if card else None) or afterburner_state()


def game_running():
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq WorldOfTanks.exe"], capture_output=True, text=True).stdout
    return "WorldOfTanks.exe" in out


def edit_ini(text, changes, source):
    for key, value in changes.items():
        text, n = re.subn(rf"(?m)^{re.escape(key)}=.*?(\r?)$", rf"{key}={value}\g<1>", text)
        if n == 0 and f'"{key}"' in source.read_text(encoding="utf-8"):  # a switch the INI leaves out
            text += f"\n{key}={value}\n"
        elif n != 1:
            raise SystemExit(f"{key}: expected one line in the INI, found {n}")
    return text


def edit_prefs(text, changes):
    for key, value in changes.items():
        text, n = re.subn(rf"(<{re.escape(key)}>)[^<]*(</{re.escape(key)}>)", rf"\g<1>	{value}	\g<2>", text)
        if n != 1:
            raise SystemExit(f"{key}: expected one entry in preferences.xml, found {n}")
    return text


def managed_files(game):
    mods = game / "mods" / MANIFEST["MOD_DIRECTORY"]
    return [game / "win64" / name for name in WIN64_FILES], sorted(mods.glob("*.wotmod")), mods


def backup(game):
    folder = game / BACKUP  # one fixed place, so no run can take another run's files for the originals
    if folder.exists():
        raise SystemExit(f"{folder} exists: an earlier run was not restored. Run: replay_bench.py restore")
    staging = game / (BACKUP + ".partial")
    shutil.rmtree(staging, ignore_errors=True)
    (staging / "win64").mkdir(parents=True)
    (staging / "mods").mkdir()
    win64, packages, _ = managed_files(game)
    for path in win64:
        if path.exists():
            shutil.copy2(path, staging / "win64" / path.name)
    for path in packages:
        shutil.copy2(path, staging / "mods" / path.name)
    shutil.copy2(PREFS, staging / "preferences.xml")
    staging.rename(folder)  # a half-made backup is never used
    return folder


def when_free(action, path):
    """After a crash the game's error monitor holds version.dll for a while."""
    for _ in range(60):
        try:
            return action()
        except PermissionError:
            time.sleep(1)
    raise SystemExit(f"{path} is still in use; close what holds it, then run: replay_bench.py restore")


def restore(game):
    folder = game / BACKUP
    if not folder.exists():
        raise SystemExit("nothing to restore")
    if game_running():
        raise SystemExit("World of Tanks is running; close it, then run: replay_bench.py restore")
    win64, packages, mods = managed_files(game)
    for path in win64:
        saved = folder / "win64" / path.name
        if saved.exists():
            when_free(lambda: shutil.copy2(saved, path), path)
        else:
            when_free(lambda: path.unlink(missing_ok=True), path)
    for path in packages:
        if not (folder / "mods" / path.name).exists():
            path.unlink()
    for saved in (folder / "mods").iterdir():
        shutil.copy2(saved, mods / saved.name)
    shutil.copy2(folder / "preferences.xml", PREFS)
    for saved, path in [(p, game / "win64" / p.name) for p in (folder / "win64").iterdir()] + [
            (p, mods / p.name) for p in (folder / "mods").iterdir()] + [(folder / "preferences.xml", PREFS)]:
        if saved.read_bytes() != path.read_bytes():
            raise SystemExit(f"{path} was not restored; the original is {saved}")
    done = game / (BACKUP + ".done")
    shutil.rmtree(done, ignore_errors=True)
    folder.rename(done)  # in one step: a half-deleted backup would read as "these files did not exist"
    shutil.rmtree(done, ignore_errors=True)
    print("restored the installed files")


def install(args, folder):
    win64 = args.game / "win64"
    for path in managed_files(args.game)[1]:
        path.unlink()
    exe = args.exe or args.game / ".shadow-port" / MANIFEST["MOD_DIRECTORY"] / "WorldOfTanks.exe.bak"
    if not args.exe and sha256(exe.read_bytes()).hexdigest() != MANIFEST["STOCK_EXE_SHA256"]:
        raise SystemExit(f"{exe} is not the stock EXE")
    shutil.copy2(exe, win64 / "WorldOfTanks.exe")
    shutil.copy2(args.cpu_dll, win64 / "version.dll")
    cpu = dict.fromkeys(SWITCHES, "0") if args.variant == "stock" else {}
    cpu |= {"RecordFrames": "1"} | dict(pair.split("=", 1) for pair in args.cpu)
    ini = edit_ini(args.cpu_ini.read_text(encoding="utf-8"), cpu,
                   ROOT / "shadows/cpu_opt/src/config.cpp")
    (win64 / "wot_cpu_opt.ini").write_text(ini, encoding="utf-8", newline="")
    if args.proxy is None:
        (win64 / "d3d11.dll").unlink(missing_ok=True)
        (win64 / "eu_shadow_proxy.ini").unlink(missing_ok=True)
    else:
        shutil.copy2(args.proxy_dll, win64 / "d3d11.dll")
        proxy = edit_ini((PROXY_DIST / "eu_shadow_proxy.ini").read_text(encoding="utf-8"),
                         dict(pair.split("=", 1) for pair in args.proxy), ROOT / "shadows/proxy/config.cpp")
        (win64 / "eu_shadow_proxy.ini").write_text(proxy, encoding="utf-8", newline="")
    for package in args.mod:
        shutil.copy2(package, managed_files(args.game)[2] / package.name)
    prefs = (folder / "preferences.xml").read_bytes().decode("utf-8")
    PREFS.write_bytes(edit_prefs(prefs, {"waitVSync": "false"} | dict(p.split("=", 1) for p in args.pref)).encode())


def battle_start(log, launched):
    if not log.exists():
        return None
    text = log.read_bytes().decode("utf-8", errors="replace")
    times = (datetime.fromisoformat(found[1]) for found in BATTLE_START.finditer(text))
    return next((time for time in times if time >= launched), None)


def keep_screen_on():
    """With the screen off, stock runs slower on some PCs, which makes the saving look bigger than it is in play."""
    kernel32.SetThreadExecutionState(0x80000003)  # until this process ends: keep the PC and the screen on
    for step in (1, -1):  # only input wakes a screen that is already off
        ctypes.windll.user32.mouse_event(1, step, 0, 0, 0)


def play(args, run_dir):
    keep_screen_on()
    log = args.game / "game.log"
    for name in RUN_FILES:
        (args.game / "win64" / name).unlink(missing_ok=True)
    launch_time = datetime.now()
    proc = subprocess.Popen([str(args.game / "win64/WorldOfTanks.exe"), str(args.replay)], cwd=args.game,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    handle, gpu, speed, samples, start, mouse = None, None, None, [], None, None
    try:
        handle, gpu, speed = kernel32.OpenProcess(0x1000, False, proc.pid), GpuBusy(proc.pid), CpuSpeed()
        launched = time.monotonic()
        while True:
            time.sleep(1)
            if proc.poll() is not None:
                raise SystemExit(f"the game exited early with code {proc.returncode}")
            if start is None:
                logged = battle_start(log, launch_time)
                if logged is None:
                    if time.monotonic() - launched > args.load_timeout:
                        raise SystemExit("the battle did not load in time")
                    continue
                start = qpc() - int((datetime.now() - logged).total_seconds() * qpc_hz())
                if foreground_pid() != proc.pid:
                    bring_to_front(proc.pid)
            seconds = (qpc() - start) / qpc_hz()
            if args.mouse and mouse is None and seconds > args.start - 5:
                mouse = FastMouse(proc.pid)
                mouse.start()
            if seconds < args.start - 1.5:
                continue
            samples.append(dict(t=seconds, cpu=process_cpu_seconds(handle), gpu=gpu.read(),
                                state=gpu_state(), speed=speed.read(), front=foreground_pid() == proc.pid))
            if seconds > args.end + 1:
                return dict(start_qpc=start, hz=qpc_hz(), samples=samples, mouse_events=mouse.sent if mouse else 0)
    finally:
        if mouse:
            mouse.stopped.set()
            mouse.join()
        if gpu:
            gpu.close()
        if speed:
            speed.close()
        if handle:
            kernel32.CloseHandle(handle)
        if proc.poll() is None:
            subprocess.run(["taskkill", "/PID", str(proc.pid)], capture_output=True)
            try:
                proc.wait(12)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(20)
        time.sleep(1)
        for name in RUN_FILES:
            if (args.game / "win64" / name).exists():
                shutil.copy2(args.game / "win64" / name, run_dir / name)
        shutil.copy2(PREFS, run_dir / "preferences.after.xml")


def percentile(values, q):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def low_fps(frame_times, share):
    """Average FPS over the slowest share of frames."""
    slowest = sorted(frame_times, reverse=True)[:max(1, int(share * len(frame_times)))]
    return 1000 / statistics.fmean(slowest)


def summarize(raw, frames_csv, begin, end):
    samples = [s for s in raw["samples"] if begin - 1.5 <= s["t"] <= end + 1.5]
    first, last = samples[0], samples[-1]
    low, high = (raw["start_qpc"] + int(s["t"] * raw["hz"]) for s in (first, last))
    with open(frames_csv, newline="", encoding="utf-8") as stream:
        frames = [row for row in csv.DictReader(stream) if row["tid"] and low <= int(row["qpc_start"]) < high]
    if len(frames) < 1000:
        raise SystemExit(f"only {len(frames)} frames in the measured window")
    work = [float(row["work_ms"]) for row in frames]
    gpu = max(last["gpu"][engine] - first["gpu"].get(engine, 0) for engine in last["gpu"])
    clocks, temps, loads = zip(*(s["state"] for s in samples if s["state"])) if any(s["state"] for s in samples) else ((),) * 3
    frame_times = [float(row["frame_ms"]) for row in frames]
    frame_ms = statistics.fmean(frame_times)
    counter_load = gpu / (last["t"] - first["t"])
    load = statistics.fmean(loads) / 100 if loads else counter_load
    speeds = [s["speed"] for s in samples[1:] if s.get("speed")]
    main = [float(row["main_cpu_ms"]) for row in frames if "main_cpu_ms" in row]  # older builds do not record it
    render = [value for row in frames if (value := float(row.get("render_cpu_ms") or 0))]  # 0: thread not known
    return dict(
        frames=len(frames), seconds=round(last["t"] - first["t"], 2),
        low1_fps=low_fps(frame_times, 0.01), low01_fps=low_fps(frame_times, 0.001),
        over7=sum(t > 7 for t in frame_times), over12=sum(t > 12 for t in frame_times),
        main_ms=statistics.fmean(main) if main else None, main_p99_ms=percentile(main, 0.99) if main else None,
        render_ms=statistics.fmean(render) if render else None,
        cpu_speed=statistics.fmean(speeds) if speeds else None,
        cpu_ms=statistics.fmean(work), cpu_median_ms=statistics.median(work), cpu_p99_ms=percentile(work, 0.99),
        core_ms=(last["cpu"] - first["cpu"]) * 1000 / len(frames),
        gpu_ms=load * frame_ms, gpu_load=load, counter_load=counter_load, frame_ms=frame_ms,
        gpu_mhz=statistics.fmean(clocks) if clocks else None, gpu_temp=max(temps) if temps else None,
        background_samples=sum(not s["front"] for s in samples))


def run(args):
    args.replay = args.replay.resolve(strict=True)
    if game_running():
        raise SystemExit("World of Tanks is running; close it first")
    run_dir = args.out / args.label
    run_dir.mkdir(parents=True, exist_ok=False)
    folder = backup(args.game)
    try:
        install(args, folder)
        raw = play(args, run_dir)
    finally:
        restore(args.game)
    raw["options"] = {k: str(v) for k, v in vars(args).items() if k != "func"}
    (run_dir / "raw.json").write_text(json.dumps(raw), encoding="utf-8")
    result = summarize(raw, run_dir / "wot_cpu_opt_frames.csv", args.start, args.end)
    (run_dir / "result.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(json.dumps(result, indent=1))


def compare(args):
    def load(labels):
        return [json.loads((args.out / label / "result.json").read_text(encoding="utf-8")) for label in labels]

    base, cand = load(args.baseline), load(args.candidate)
    print(f"{'metric':<11}{'baseline runs':>24}{'candidate runs':>24}{'change':>9}")
    for key in METRICS:
        b, c = [r.get(key) for r in base], [r.get(key) for r in cand]
        if None in b + c:
            continue
        change = f"{statistics.fmean(c) / statistics.fmean(b) - 1:>+9.1%}" if statistics.fmean(b) else f"{'-':>9}"
        print(f"{key:<11}{' '.join(f'{v:.3f}' for v in b):>24}{' '.join(f'{v:.3f}' for v in c):>24}{change}")
    if len({r["gpu_mhz"] is None for r in base + cand}) > 1:
        print("WARNING: gpu_ms comes from different sources, so it cannot be compared")
    if any(r["background_samples"] for r in base + cand):
        print("WARNING: the game was not in front for part of a run")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(required=True)
    p = commands.add_parser("run")
    p.add_argument("label")
    p.add_argument("replay", type=Path)
    p.add_argument("--out", type=Path, required=True, help="results folder outside Git")
    p.add_argument("--game", type=Path, default=GAME)
    p.add_argument("--variant", choices=("stock", "opt"), required=True)
    p.add_argument("--cpu", action="append", default=[], metavar="KEY=VALUE", help="wot_cpu_opt.ini value")
    p.add_argument("--cpu-dll", type=Path, default=CPU_DIST / "version.dll", help="another build of the CPU optimizer")
    p.add_argument("--cpu-ini", type=Path, default=CPU_DIST / "wot_cpu_opt.ini", help="the INI that build ships")
    p.add_argument("--proxy", nargs="*", metavar="KEY=VALUE", help="install the proxy with these INI values")
    p.add_argument("--proxy-dll", type=Path, default=PROXY_DIST / "d3d11.dll", help="another build of the proxy")
    p.add_argument("--mod", action="append", default=[], type=Path, help="package to install")
    p.add_argument("--exe", type=Path, help="EXE to use instead of the stock one")
    p.add_argument("--pref", action="append", default=[], metavar="KEY=VALUE", help="preferences.xml value")
    p.add_argument("--mouse", action="store_true", help="swing the free camera with a very fast mouse")
    p.add_argument("--start", type=float, default=40, help="seconds after the battle loaded")
    p.add_argument("--end", type=float, default=140)
    p.add_argument("--load-timeout", type=float, default=150)
    p.set_defaults(func=run)
    p = commands.add_parser("compare")
    p.add_argument("out", type=Path)
    p.add_argument("--baseline", nargs="+", required=True)
    p.add_argument("--candidate", nargs="+", required=True)
    p.set_defaults(func=compare)
    p = commands.add_parser("restore")
    p.add_argument("--game", type=Path, default=GAME)
    p.set_defaults(func=lambda args: restore(args.game))
    args = parser.parse_args()
    if args.func is run and args.variant == "stock" and (args.cpu or args.proxy is not None or args.mod or args.exe):
        parser.error("--variant stock takes no --cpu, --proxy, --mod or --exe")
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())
