"""Record performance while you play: press F11 to start, F11 again to stop.

  python perf/record_battle.py                     # wait for the hotkey (Record_Battle.bat does this)
  python perf/record_battle.py --now 60            # record for 60 seconds straight away, no hotkey

Frame times come from Intel PresentMon (Windows event tracing). CPU, thread, process, disk and GPU
numbers come from Windows' own counters. Nothing is injected into the game and no handle to it is
opened here. Nothing runs until you start a recording. See perf/BATTLE_CAPTURES.md.
"""
from __future__ import annotations

import argparse
import csv
import ctypes
import glob
import gzip
import json
import os
import platform
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import winreg
import winsound
from ctypes import wintypes as w
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path[:0] = [str(HERE), str(REPO / "textures" / "scripts")]

import app_paths  # noqa: E402
import winstats  # noqa: E402
import wot_locate  # noqa: E402

GAME_EXE = "WorldOfTanks.exe"
SESSION = "WOTGIM_BattleCapture"
SAMPLE_S = 0.1
GPU_EVERY = 5            # GPU counters every 5th sample (0.5 s)
MAX_MINUTES = 25         # a battle is at most 15; this only catches a forgotten recording
RTSS_DIR = os.path.join(os.environ.get("ProgramFiles(x86)", ""), "RivaTuner Statistics Server")
RTSS_PRESENTMON = r"Plugins\Client\PresentMonDataProvider\PresentMon-2*-x64.exe"
NO_WINDOW = subprocess.CREATE_NO_WINDOW

SYSTEM_COLS = ["qpc", "cpu_pct", "interrupt_pct", "game_cpu_ms", "game_read_bytes", "game_hard_faults",
               "game_page_faults", "game_ws_bytes", "game_private_bytes", "ram_avail_bytes", "commit_avail_bytes"]

# Graphics settings worth keeping from preferences.xml. The file also holds account data, which is left out.
PREF_TAGS = ("windowMode", "windowedWidth", "windowedHeight", "borderlessWidth", "borderlessHeight",
             "fullscreenWidth", "fullscreenHeight", "fullscreenRefresh", "waitVSync", "tripleBuffering",
             "currentPreset", "deviceName", "deviceGUIDGraphicsAPI", "gpuMemory")


# ---------------------------------------------------------------- settings snapshot

def find_presentmon() -> str:
    """PresentMon 2.x console build: WOT_GIM_PRESENTMON, tools/presentmon, or RivaTuner's signed copy."""
    candidates = [os.environ.get("WOT_GIM_PRESENTMON", "")]
    candidates += sorted(glob.glob(str(REPO / "tools" / "presentmon" / "PresentMon-2*-x64.exe")), reverse=True)
    candidates += sorted(glob.glob(os.path.join(glob.escape(RTSS_DIR), RTSS_PRESENTMON)), reverse=True)
    return next((c for c in candidates if c and os.path.isfile(c)), "")


def parse_preferences(text: str) -> dict:
    out = {}
    for tag in PREF_TAGS:
        m = re.search(rf"<{tag}>\s*([^<]*?)\s*</{tag}>", text)
        if m:
            out[tag] = m.group(1)
    quality = dict(re.findall(r"<entry>\s*<label>\s*(\w+)\s*</label>\s*<activeOption>\s*(-?\d+)\s*</activeOption>", text))
    if quality:
        out["options"] = {k: int(v) for k, v in quality.items()}
    return out


def parse_ini(text: str) -> dict:
    return dict(re.findall(r"^([A-Za-z]\w*)=(.*?)\s*$", text, re.M))


def _text(path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""


def _reg(path: str, name: str):
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def gpus() -> list[dict]:
    base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    out = []
    for i in range(16):
        name = _reg(rf"{base}\{i:04d}", "DriverDesc")
        vram = _reg(rf"{base}\{i:04d}", "HardwareInformation.qwMemorySize")
        if name and isinstance(vram, int) and vram:
            out.append({"name": name, "driver": _reg(rf"{base}\{i:04d}", "DriverVersion"), "vram_bytes": vram})
    return out


def rtss_fps_limit(exe: str) -> float | None:
    """RivaTuner's FPS cap for this program (0 = no cap), or None when RivaTuner isn't running.

    It matters because RivaTuner waits inside the game, so PresentMon counts that wait as CPU work.
    """
    if not find_pid("RTSS.exe"):
        return None
    for name in (f"{exe}.cfg", "Global"):
        ini = parse_ini(_text(os.path.join(RTSS_DIR, "Profiles", name)))
        if "Limit" in ini:
            try:
                return float(ini["Limit"]) / (float(ini.get("LimitDenominator", 1)) or 1)
            except ValueError:
                return None
    return None


def settings_snapshot(game_dir: str, cfg: dict, include_game: bool = True) -> dict:
    cores = os.cpu_count() or 1
    total_ram = winstats.memory()[0]
    user32 = ctypes.windll.user32
    snap = {
        "system": {
            "cpu": (_reg(r"HARDWARE\DESCRIPTION\System\CentralProcessor\0", "ProcessorNameString") or "").strip(),
            "logical_processors": cores,
            "core_class": winstats.core_classes(cores),
            "ram_bytes": total_ram,
            "gpus": gpus(),
            "windows": platform.version(),
            "desktop": [user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)],
        },
        "gim_version": app_paths.app_version(),
        "gim_config": {k: cfg.get(k) for k in ("shadows", "defaults", "camo_scale", "include_camos")},
    }
    if not include_game:
        return snap
    win64 = Path(game_dir) / "win64"
    m = re.search(r"<version>\s*([^<]*?)\s*</version>", _text(Path(game_dir) / "version.xml"))
    snap["game_version"] = m.group(1) if m else None
    ini = win64 / "eu_shadow_proxy.ini"
    snap["proxy_ini"] = parse_ini(_text(ini))
    snap["proxy_ini_modified"] = ini.stat().st_mtime if ini.is_file() else None
    # What the running game actually loaded, as opposed to what the ini says now.
    log_lines = [line for line in _text(win64 / "eu_shadow_proxy.log").splitlines() if "Config: Enabled=" in line]
    snap["proxy_loaded_config"] = log_lines[-1].split("Config: ", 1)[1] if log_lines else None
    snap["game_settings"] = parse_preferences(
        _text(Path(os.environ.get("APPDATA", "")) / "Wargaming.net" / "WorldOfTanks" / "preferences.xml"))
    number = re.search(r"\d+(?:\.\d+){3}", snap["game_version"] or "")
    mods = Path(game_dir) / "mods" / number.group(0) if number else None
    snap["mods"] = sorted(({"file": p.name, "bytes": p.stat().st_size} for p in mods.rglob("*.wotmod")),
                          key=lambda x: x["file"]) if mods and mods.is_dir() else []
    return snap


# ---------------------------------------------------------------- sampling

class Sampler(threading.Thread):
    """Writes what changed every 0.1 s. Each row covers the interval that ENDS at its qpc."""

    def __init__(self, pid: int, out: Path) -> None:
        super().__init__(daemon=True)
        self.pid, self.out, self.halt = pid, out, threading.Event()
        self.error: str | None = None
        self.game_exited = False
        self.samples = 0
        self.busy_s = 0.0
        self.thread_created: dict[int, int] = {}

    def run(self) -> None:
        try:
            self._run()
        except Exception as exc:  # recorded in meta.json, and the analyser reports it
            self.error = f"{type(exc).__name__}: {exc}"

    def _run(self) -> None:
        cores = os.cpu_count() or 1
        freq = winstats.qpc_frequency()
        table, disks = winstats.ProcessTable(), winstats.Disks()
        try:
            gpu = winstats.GpuCounters()
        except OSError:
            gpu = None
        disk_names = list(disks.read())
        files = {n: open(self.out / f"{n}.csv", "w", newline="", encoding="utf-8")
                 for n in ("system", "threads", "processes", "gpu")}
        write = {n: csv.writer(f).writerow for n, f in files.items()}
        write["system"](SYSTEM_COLS + [f"core{i}_pct" for i in range(cores)]
                        + [f"disk_{d}_{k}" for d in disk_names for k in ("read_bytes", "write_bytes", "read_ms", "reads")])
        write["threads"](["qpc", "tid", "cpu_ms", "switches"])
        write["processes"](["qpc", "pid", "name", "cpu_ms", "read_bytes", "write_bytes", "hard_faults"])
        write["gpu"](["qpc", "kind", "pid", "engine", "value"])
        prev = None
        next_at = time.perf_counter()
        try:
            while True:
                began = time.perf_counter()
                now, procs, core = winstats.qpc(), table.snapshot(), winstats.core_times(cores)
                disk, mem = disks.read(), winstats.memory()
                game = next((p for p in procs if p.pid == self.pid), None)
                if game is None:
                    self.game_exited = True
                    break
                threads = table.threads(game)
                table_now = {(p.pid, p.created): (p.cpu, p.read, p.write, p.hard_faults) for p in procs}
                if prev:
                    self._write(write, prev, now, freq, procs, table_now, core, disk, mem, game, threads, disk_names)
                    self.samples += 1
                    if gpu and self.samples % GPU_EVERY == 0:
                        self._write_gpu(write["gpu"], now, gpu.read())
                prev = (now, table_now, core, disk, (game.cpu, game.read, game.hard_faults, game.faults), threads)
                for tid, t in threads.items():
                    self.thread_created.setdefault(tid, t[2])
                self.busy_s += time.perf_counter() - began
                next_at = max(next_at + SAMPLE_S, time.perf_counter())
                if self.halt.wait(next_at - time.perf_counter()):
                    break
        finally:
            for f in files.values():
                f.close()
            disks.close()
            if gpu:
                gpu.close()

    def _write(self, write, prev, now, freq, procs, table_now, core, disk, mem, game, threads, disk_names) -> None:
        t0, old, core0, disk0, game0, threads0 = prev
        ms = (now - t0) * 1000 / freq
        busy = [max(0.0, min(100.0, 100 * (1 - (b[0] - a[0]) / ms))) for a, b in zip(core0, core)]
        irq = 100 * sum(b[1] - a[1] for a, b in zip(core0, core)) / ms / len(core)
        row = [now, round(sum(busy) / len(busy), 1), round(irq, 2), round(game.cpu - game0[0], 1),
               game.read - game0[1], (game.hard_faults - game0[2]) & 0xFFFFFFFF, (game.faults - game0[3]) & 0xFFFFFFFF,
               game.ws, game.private, mem[1], mem[3]] + [round(b) for b in busy]
        for name in disk_names:
            a, b = disk0.get(name), disk.get(name)
            row += [round(y - x, 1) for x, y in zip(a, b)] if a and b else [""] * 4
        write["system"](row)
        for tid, (cpu, switches, _created) in threads.items():
            cpu0, switches0, _ = threads0.get(tid, (0.0, 0, 0))
            if cpu > cpu0:
                write["threads"]([now, tid, round(cpu - cpu0, 1), (switches - switches0) & 0xFFFFFFFF])
        for p in procs:
            if p.pid in (0, self.pid):
                continue
            key = (p.pid, p.created)
            a, b = old.get(key, (0.0, 0, 0, 0)), table_now[key]
            if b[0] > a[0] or b[1] - a[1] > 65536 or b[2] - a[2] > 65536 or b[3] != a[3]:
                write["processes"]([now, p.pid, p.name, round(b[0] - a[0], 1), b[1] - a[1], b[2] - a[2],
                                    (b[3] - a[3]) & 0xFFFFFFFF])

    @staticmethod
    def _write_gpu(write, now, values) -> None:
        for kind, items in values.items():
            for name, value in items.items():
                if kind == "engine" and value < 0.5:
                    continue
                pid = re.match(r"pid_(\d+)_", name)
                # Per-process memory matters for the game and the big users only.
                if kind.startswith("proc_") and value < 64 << 20:
                    continue
                engine = re.search(r"engtype_(.*)$", name)
                luid = re.search(r"luid_(0x\w+_0x\w+)_phys", name)
                write([now, kind, pid.group(1) if pid else "",
                       engine.group(1) if engine else (luid.group(1) if luid else ""), round(value, 1)])


# ---------------------------------------------------------------- one capture

def find_pid(exe: str) -> int:
    """PID of the largest process with this name (0 when it isn't running)."""
    matches = [p for p in winstats.ProcessTable().snapshot() if p.name.lower() == exe.lower()]
    return max(matches, key=lambda p: p.ws).pid if matches else 0


class CaptureError(RuntimeError):
    pass


class Capture:
    def __init__(self, exe: str, root: Path, presentmon: str, game_dir: str, cfg: dict,
                 pid: int = 0, max_minutes: float = MAX_MINUTES) -> None:
        if not presentmon:
            raise CaptureError("PresentMon was not found. See perf/BATTLE_CAPTURES.md.")
        self.pid = pid or find_pid(exe)
        if not self.pid:
            raise CaptureError(f"{exe} is not running.")
        self.started = datetime.now()
        self.dir = root / f"battle_{self.started:%Y%m%d_%H%M%S}"
        self.dir.mkdir(parents=True)
        self.presentmon, self.frames = presentmon, self.dir / "frames.csv"
        self._log = open(self.dir / "presentmon.log", "w", encoding="utf-8")
        self._stop_lock = threading.Lock()
        self._stopped = False
        self._limit = time.monotonic() + max_minutes * 60
        self.meta = {"format": 1, "exe": exe, "pid": self.pid, "started": self.started.isoformat(timespec="seconds"),
                     "qpc_start": winstats.qpc(), "qpc_frequency": winstats.qpc_frequency(), "sample_seconds": SAMPLE_S,
                     "presentmon": os.path.basename(presentmon), "rtss_fps_limit": rtss_fps_limit(exe)}
        # Sampling starts before PresentMon and ends after it, so every frame has CPU data.
        self.sampler = Sampler(self.pid, self.dir)
        self.sampler.start()
        # --timed is a safety net: PresentMon ends by itself even if this script is killed.
        self.proc = subprocess.Popen(
            [presentmon, "--process_id", str(self.pid), "--output_file", str(self.frames), "--qpc_time",
             "--v2_metrics", "--no_console_stats", "--session_name", SESSION, "--stop_existing_session",
             "--timed", str(int(max_minutes * 60 + 60)), "--terminate_after_timed"],
            stdout=self._log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        try:  # a refused trace session exits at once
            self.proc.wait(0.7)
        except subprocess.TimeoutExpired:
            pass
        else:
            self.sampler.halt.set()
            self.sampler.join(5)
            self._log.close()
            raise CaptureError("PresentMon stopped at once: " + self._clean_log()[-400:])
        self.meta.update(settings_snapshot(game_dir, cfg, include_game=exe.lower() == GAME_EXE.lower()))

    def _clean_log(self) -> str:
        """PresentMon logs in UTF-16; keep it as plain text."""
        path = self.dir / "presentmon.log"
        text = _text(path).replace("\0", "").replace("\ufffd", "").strip()
        path.write_text(text + "\n", encoding="utf-8")
        return text

    def finished(self) -> str:
        """Why the capture should end by itself, or ''."""
        if not self.sampler.is_alive():
            return "the game closed" if self.sampler.game_exited else f"sampling failed ({self.sampler.error})"
        if self.proc.poll() is not None:
            return "PresentMon stopped early"
        return "the time limit was reached" if time.monotonic() > self._limit else ""

    def stop(self) -> None:
        with self._stop_lock:
            if self._stopped:
                return
            self._stopped = True
            self.meta["qpc_stop"] = winstats.qpc()
            self.meta["ended_early"] = self.finished() or None
            subprocess.run([self.presentmon, "--terminate_existing_session", "--session_name", SESSION],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=NO_WINDOW, timeout=10)
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.meta["presentmon_killed"] = True
            self.sampler.halt.set()
            self.sampler.join(5)
            self._log.close()
            self._clean_log()
            self.meta.update(samples=self.sampler.samples, sampler_error=self.sampler.error,
                             sampler_busy_seconds=round(self.sampler.busy_s, 3),
                             thread_created={str(t): c for t, c in self.sampler.thread_created.items()})
            (self.dir / "meta.json").write_text(json.dumps(self.meta, indent=1), encoding="utf-8")

    def finish(self) -> None:
        """Compress the raw data and write the report, at idle priority since you may still be playing."""
        kernel = ctypes.windll.kernel32
        kernel.GetCurrentProcess.restype = w.HANDLE
        me = w.HANDLE(kernel.GetCurrentProcess())
        kernel.SetPriorityClass(me, 0x40)  # IDLE_PRIORITY_CLASS
        try:
            for path in sorted(self.dir.glob("*.csv")):
                with open(path, "rb") as src, gzip.open(f"{path}.gz", "wb", compresslevel=5) as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
                path.unlink()
            subprocess.run([sys.executable, str(HERE / "analyze_battle.py"), str(self.dir)],
                           creationflags=NO_WINDOW | subprocess.IDLE_PRIORITY_CLASS,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, check=True)
        finally:
            kernel.SetPriorityClass(me, 0x20)  # NORMAL_PRIORITY_CLASS


# ---------------------------------------------------------------- hotkey and signals

KEY_CODES = {f"F{i}": 0x6F + i for i in range(1, 25)} | {"PAUSE": 0x13, "SCROLLLOCK": 0x91, "INSERT": 0x2D}
MODIFIERS = {"ALT": (1, 0x12), "CTRL": (2, 0x11), "SHIFT": (4, 0x10)}


def parse_hotkey(text: str) -> tuple[int, list[int]]:
    """'CTRL+F11' -> (RegisterHotKey modifier flags, virtual keys with the main key last)."""
    parts = [p.strip().upper() for p in text.split("+")]
    if parts[-1] not in KEY_CODES or any(p not in MODIFIERS for p in parts[:-1]):
        raise ValueError(f"Unknown hotkey: {text}")
    if parts[-1] == "F10":
        raise ValueError("F10 takes the graphics capture. Pick another key.")
    return (sum(MODIFIERS[p][0] for p in parts[:-1]),
            [MODIFIERS[p][1] for p in parts[:-1]] + [KEY_CODES[parts[-1]]])


class Hotkey:
    """RegisterHotKey, plus polling in case the game's raw input hides the key from Windows.

    The graphics capture's F10 uses the same polling, and that works in battle.
    """

    def __init__(self, text: str) -> None:
        self._user = ctypes.WinDLL("user32", use_last_error=True)
        flags, self._keys = parse_hotkey(text)
        if not self._user.RegisterHotKey(None, 1, flags | 0x4000, self._keys[-1]):  # MOD_NOREPEAT
            raise CaptureError(f"{text} is already taken by another program, or the recorder is already open.")
        self._down, self._last = False, 0.0

    def pressed(self) -> bool:
        msg, hit = w.MSG(), False
        while self._user.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            hit |= msg.message == 0x0312  # WM_HOTKEY
        down = all(self._user.GetAsyncKeyState(k) & 0x8000 for k in self._keys)
        hit |= down and not self._down
        self._down = down
        if hit and time.monotonic() - self._last > 1.0:
            self._last = time.monotonic()
            return True
        return False

    def close(self) -> None:
        self._user.UnregisterHotKey(None, 1)


TONES = {"start": [(880, 130), (1320, 220)], "stop": [(1320, 130), (880, 130), (660, 220)], "error": [(220, 600)]}


def signal(kind: str) -> None:
    def play() -> None:
        for freq, ms in TONES[kind]:
            try:
                winsound.Beep(freq, ms)
            except RuntimeError:
                return
    threading.Thread(target=play, daemon=False).start()


# ---------------------------------------------------------------- command line

def load_config(path: str = app_paths.CONFIG_PATH) -> dict:
    try:
        return json.loads(_text(path) or "{}")
    except ValueError:
        return {}


class Recorder:
    """Waits for the hotkey, or for start/stop from the app, and runs one capture at a time.

    notify(state, message, **details) is called on every change. States: ready, recording, saving.
    """

    def __init__(self, begin, hotkey: Hotkey | None, notify) -> None:
        self._begin, self._hotkey, self._notify = begin, hotkey, notify
        self.commands: queue.SimpleQueue[str] = queue.SimpleQueue()
        self.capture: Capture | None = None

    def run(self, note: str = "") -> None:
        self._notify("ready", note, hotkey=self._hotkey is not None)
        while True:
            time.sleep(0.03)
            pressed = self._hotkey.pressed() if self._hotkey else False
            try:
                command = self.commands.get_nowait()
            except queue.Empty:
                command = ""
            if command == "quit":
                self.finish("")
                return
            if self.capture:
                reason = self.capture.finished()
                if pressed or reason or command == "stop":
                    self.finish(f"It ended by itself because {reason}." if reason else "")
            elif pressed or command == "start":
                self.start()

    def start(self) -> None:
        try:
            self.capture = self._begin()
        except (CaptureError, OSError) as exc:
            signal("error")
            self._notify("ready", f"Not recording: {exc}", error=True)
            return
        signal("start")
        self._notify("recording", "", started=time.time())

    def finish(self, note: str) -> None:
        capture, self.capture = self.capture, None
        if not capture:
            return
        capture.stop()
        signal("stop")
        self._notify("saving", note)
        try:
            capture.finish()
        except (OSError, subprocess.CalledProcessError) as exc:
            self._notify("ready", f"The recording is saved, but the report failed: {exc}", error=True, saved=str(capture.dir))
        else:
            self._notify("ready", note, saved=str(capture.dir))


def run_console(begin, hotkey_name: str, root: Path) -> None:
    def notify(state: str, message: str, **details) -> None:
        if message:
            print(message)
        if state == "recording":
            print(f"Recording... {hotkey_name} to stop.")
        elif state == "saving":
            print("Stopped. Writing the report...")
        if details.get("saved"):
            print(f"Saved: {details['saved']}\n")

    hotkey = Hotkey(hotkey_name)
    recorder = Recorder(begin, hotkey, notify)

    @ctypes.WINFUNCTYPE(w.BOOL, w.DWORD)
    def on_close(event: int) -> int:
        capture = recorder.capture
        if event >= 2 and capture:  # window closed, log off or shutdown: keep the data
            capture.stop()
        return 0
    ctypes.windll.kernel32.SetConsoleCtrlHandler(on_close, True)
    print(f"Ready. In battle, press {hotkey_name} to start recording and {hotkey_name} again to stop.")
    print("Two rising beeps = started. Three falling beeps = stopped. One low tone = it didn't start.")
    print(f"Recordings go to {root}\nNothing is recorded until you press it. Close this window when you're done.\n")
    try:
        recorder.run()
    except KeyboardInterrupt:
        recorder.finish("")
    finally:
        hotkey.close()


def run_for_app(begin, hotkey_name: str) -> None:
    """Driven by WOT G.I.M: commands on stdin, one JSON status per line on stdout.

    When the app closes, stdin ends. A running recording is then stopped, saved and analysed.
    """
    def notify(state: str, message: str, **details) -> None:
        try:
            print(json.dumps({"state": state, "message": message, **details}), flush=True)
        except OSError:
            pass  # the app is gone; finish the work anyway

    hotkey, warning = None, ""
    try:
        hotkey = Hotkey(hotkey_name)
    except CaptureError as exc:
        warning = str(exc)
    recorder = Recorder(begin, hotkey, notify)

    def read_commands() -> None:
        for line in sys.stdin:
            recorder.commands.put(line.strip())
        recorder.commands.put("quit")
    threading.Thread(target=read_commands, daemon=True).start()
    try:
        recorder.run(warning)
    finally:
        if hotkey:
            hotkey.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="Record performance during a battle.")
    ap.add_argument("--hotkey", default="F11")
    ap.add_argument("--out", help="folder for captures (default: <storage folder>/perf_captures)")
    ap.add_argument("--now", type=float, metavar="SECONDS", help="record straight away for this long, then exit")
    ap.add_argument("--exe", default=GAME_EXE, help="process to record")
    ap.add_argument("--config", default=app_paths.CONFIG_PATH, help="path to config.json")
    ap.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)  # started by the app
    args = ap.parse_args()

    cfg = load_config(args.config)
    root = Path(args.out) if args.out else Path(app_paths.perf_captures_dir(cfg))

    def begin() -> Capture:
        # Read again each time: the app's settings can change while the recorder waits.
        now = load_config(args.config)
        game_dir = os.environ.get("WOT_GAME_DIR") or now.get("game_dir") or wot_locate.find_game_dir()
        return Capture(args.exe, root, find_presentmon(), game_dir, now)

    if args.now:
        capture = begin()
        end = time.monotonic() + args.now
        while time.monotonic() < end and not capture.finished():
            time.sleep(0.1)
        capture.stop()
        capture.finish()
        print(f"Saved: {capture.dir}")
    elif args.serve:
        run_for_app(begin, args.hotkey)
    else:
        if not find_presentmon():
            raise CaptureError("PresentMon was not found. See perf/BATTLE_CAPTURES.md.")
        run_console(begin, args.hotkey, root)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (CaptureError, ValueError) as exc:
        print(exc)
        sys.exit(1)
