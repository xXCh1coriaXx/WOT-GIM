"""Performance workbench actions for the local web UI."""

import base64
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import uuid
from datetime import datetime
from ctypes import wintypes
from functools import lru_cache
from pathlib import Path

import app_paths
from build import write_atomic
from replay_lab.store import is_wot_running, list_client_replays, parse_wotreplay_metadata
from unified.web.capture_session import BASE_CORE, DETACHED, HASH, PROFILE_STATE, REPLAY_PENDING, ROOT, TEST_CORE, open_replay

BATTLE = r"battle_\d{8}_\d{6}"
CHECKPOINT = r"checkpoint\d+_\d{8}"
TRACE = r"cap_\d{8}_\d{6}"
BENCHMARK = r"benchmark_\d{8}_\d{6}_[a-f0-9]{8}"
ACTIVE_BENCHMARK = {"starting", "running", "waiting"}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LIMIT = 50


def _named_path(folder: Path, name: str, pattern: str) -> Path:
    if not isinstance(name, str) or not re.fullmatch(pattern, name):
        raise ValueError("Invalid capture name")
    target = (folder / name).resolve()
    if not target.is_relative_to(folder.resolve()):
        raise ValueError("Capture is outside the configured folder")
    return target


def _recent(folder: Path, pattern: str) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted((entry for entry in folder.iterdir() if re.fullmatch(pattern, entry.name)), reverse=True)[:LIMIT]


def _entry(root: Path, path: Path) -> dict:
    return {"name": path.relative_to(root).as_posix(), "path": str(path)}


def _recordings(root: Path) -> list[dict]:
    folders = [root, *_recent(root, CHECKPOINT)]
    saved = [path for folder in folders for path in _recent(folder, BATTLE) if (path / "summary.json").is_file()]
    return [_entry(root, path) for path in sorted(saved, key=lambda p: p.name, reverse=True)[:LIMIT]]


def _etl_traces(root: Path) -> list[dict]:
    folders = [root, *_recent(root, CHECKPOINT)]
    saved = [path for folder in folders for path in _recent(folder, r"(?:wpr|baseline)_\d{6,20}\.etl")
             if path.is_file()]
    return [_entry(root, path) for path in sorted(saved, key=lambda p: p.stat().st_mtime, reverse=True)[:LIMIT]]


def _traces(root: Path) -> list[dict]:
    return [{**_entry(root, path), "selected": any(path.glob("rt_after_d*_o0_*.wtrc"))}
            for path in _recent(root, TRACE) if (path / "pass_timings.csv").is_file()]


def _candidate(folder: Path) -> Path | None:
    return next((checkpoint for checkpoint in _recent(folder, r"checkpoint1_\d{8}")
                 if all((checkpoint / item).is_file() for item in ("capture-manifest.json", BASE_CORE, TEST_CORE))), None)


@lru_cache(maxsize=8)
def _replay_list(client: Path, _directory_stamp: int) -> list[dict]:
    return [{"name": item["filename"], "label": item["map_display_name"] or item["filename"]}
            for item in list_client_replays(str(client)) if item["valid"]]


def _replay(client: Path, name: str) -> Path:
    if not isinstance(name, str) or not name:
        raise ValueError("Choose a replay first")
    path = Path(name)
    if not path.is_absolute():
        if path.name != name:
            raise ValueError("Choose a replay from the client list or the file picker")
        path = client / "replays" / name
    if path.suffix.casefold() != ".wotreplay" or not parse_wotreplay_metadata(str(path))["valid"]:
        raise ValueError("The replay file is missing or invalid")
    return path.resolve(strict=True)


def _compare(script: str, first: Path, second: Path, repeats: dict[str, Path]) -> dict:
    paths = [first, second, *repeats.values()]
    if len(set(paths)) != len(paths) or not all(path.is_dir() for path in paths):
        raise ValueError("Choose different saved captures for each run")
    extra = [argument for side, path in repeats.items() for argument in (f"--dir-{side}", str(path))]
    result = subprocess.run([sys.executable, "-B", str(ROOT / "perf" / script), str(first), str(second), *extra],
                            capture_output=True, encoding="utf-8", errors="replace", timeout=60,
                            creationflags=NO_WINDOW)
    if result.stdout.strip():
        return {"comparison": result.stdout.strip(), "passed": result.returncode == 0}
    raise ValueError(result.stderr.strip().splitlines()[-1] if result.stderr.strip() else "Comparison failed")


def _ps_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _ps_payload(script: str) -> str:
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def _wpr_process(path: Path) -> subprocess.Popen:
    system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    ps = system / "WindowsPowerShell/v1.0/powershell.exe"
    wpr = _ps_literal(str(system / "wpr.exe"))
    instance = _ps_literal("WotGim" + path.stem.replace("_", ""))
    inner = (
        f"Start-Sleep -Seconds 8\n& {wpr} -start GeneralProfile -start VirtualAllocation -filemode -instancename {instance}\n"
        "if ($LASTEXITCODE -ne 0) { exit 1 }\n"
        f"try {{ Start-Sleep -Seconds 30 }} finally {{ & {wpr} -stop {_ps_literal(str(path))} -instancename {instance} }}\n"
        "exit $LASTEXITCODE"
    )
    outer = (f"$p = Start-Process -FilePath {_ps_literal(str(ps))} -Verb RunAs -WindowStyle Hidden -Wait -PassThru "
             f"-ErrorAction Stop -ArgumentList '-NoProfile','-NonInteractive','-EncodedCommand','{_ps_payload(inner)}'\n"
             "exit $p.ExitCode")
    return subprocess.Popen([str(ps), "-NoProfile", "-NonInteractive", "-EncodedCommand", _ps_payload(outer)],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=NO_WINDOW)


def _worker_alive(pid: int) -> bool:
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = wintypes.DWORD()
        return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
    finally:
        kernel.CloseHandle(handle)


class CaptureTools:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.capture = None
        self.wpr = None
        self.wpr_path = None
        self.benchmark = None

    def benchmark_status(self, folder: Path) -> dict:
        try:
            state = json.loads((folder / "benchmark-status.json").read_text(encoding="utf-8"))
            path = _named_path(folder, Path(state["path"]).name, BENCHMARK)
            if state["state"] in ACTIVE_BENCHMARK:
                pid = state.get("worker_pid")
                ended = (self.benchmark.poll() is not None if self.benchmark is not None else
                         type(pid) is int and not _worker_alive(pid))
                if ended:
                    state.update(state="error", message="The benchmark worker exited early. Saved captures were kept.")
            report = path / "report.md"
            if report.is_file():
                with report.open(encoding="utf-8") as handle:
                    state["report"] = handle.read(24_000)
            return state
        except (OSError, KeyError, TypeError, ValueError):
            return {"state": "off", "message": ""}

    def status(self, config: dict) -> dict:
        client = Path(config["game_dir"])
        folder = Path(app_paths.perf_captures_dir(config))
        state = {"state": "off", "message": ""}
        if self.wpr is not None:
            code = self.wpr.poll()
            if code is None:
                state = {"state": "recording", "message": "Approve the Windows prompt, then return to combat. Recording starts 8 seconds after approval."}
            elif code == 0 and self.wpr_path.is_file():
                state = {"state": "saved", "message": "WPR trace saved.", "path": str(self.wpr_path)}
            else:
                state = {"state": "error", "message": "WPR did not save a trace. Check the Windows prompt and try again."}
        capture = {"state": "off", "message": ""}
        try:
            capture = json.loads((folder / "replay-capture.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            if self.capture is not None:
                capture = ({"state": "starting", "message": "Starting the F10 replay."}
                           if self.capture.poll() is None else
                           {"state": "error", "message": "The F10 capture helper exited before it reported its status."})
        replay_folder = client / "replays"
        replays = _replay_list(client, replay_folder.stat().st_mtime_ns) if replay_folder.is_dir() else []
        staged = _candidate(folder)
        checkpoint_replay = staged / "replay.wotreplay" if staged is not None else None
        if checkpoint_replay is not None and checkpoint_replay.is_file():
            replays = [{"name": str(checkpoint_replay.resolve()), "label": "Checkpoint replay"}, *replays]
        return {"replays": replays,
                "recordings": _recordings(folder), "traces": _traces(client / "win64/shadow_trace"),
                "etl": _etl_traces(folder),
                "wpr": state, "capture": capture,
                "candidate": {"available": staged is not None, "label": "9-tap tree shadows"},
                "benchmark": self.benchmark_status(folder)}

    def action(self, config: dict, data: dict) -> dict:
        client = Path(config["game_dir"]).resolve()
        folder = Path(app_paths.perf_captures_dir(config))
        action = data.get("action")
        if action in ("compare_recordings", "compare_traces"):
            repeats = {}
            if action == "compare_recordings":
                source, pattern, script = folder, rf"(?:{CHECKPOINT}/)?{BATTLE}", "compare_captures.py"
                repeats = {key: _named_path(source, data[key], pattern) for key in ("a2", "b2") if data.get(key)}
            else:
                source, pattern, script = client / "win64/shadow_trace", TRACE, "compare_rt_dumps.py"
            return _compare(script, *(_named_path(source, data.get(key), pattern) for key in ("a", "b")), repeats)
        with self.lock:
            benchmark = self.benchmark_status(folder)
            busy = benchmark["state"] in ACTIVE_BENCHMARK
            if action == "cancel_benchmark":
                if not busy:
                    raise ValueError("No replay benchmark is running")
                run = _named_path(folder, Path(benchmark["path"]).name, BENCHMARK)
                (run / "cancel").touch()
                return self.status(config)
            if busy:
                raise ValueError("Wait for the replay benchmark to finish or cancel it first")
            if action == "benchmark":
                if (is_wot_running() or (self.capture is not None and self.capture.poll() is None)
                        or (self.wpr is not None and self.wpr.poll() is None)):
                    raise ValueError("Close World of Tanks and finish any current capture before benchmarking")
                replay = _replay(client, data.get("replay"))
                run = folder / (datetime.now().strftime("benchmark_%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:8])
                run.mkdir(parents=True)
                latched_replay = run / replay.name
                shutil.copyfile(replay, latched_replay)
                config_path = run / "config.json"
                write_atomic(config_path, json.dumps(config).encode("utf-8"))
                status = folder / "benchmark-status.json"
                write_atomic(status, json.dumps({"state": "starting", "message": "Starting the replay benchmark.",
                                                 "path": str(run)}).encode("utf-8"))
                mod_out = app_paths.resolve_storage_paths(config)["out_dir"]
                args = [sys.executable, "-B", str(ROOT / "perf/replay_benchmark.py"), str(client), str(latched_replay),
                        str(run), str(status), str(config_path), str(mod_out)]
                if data.get("wpr") is True:
                    args.append("--wpr")
                try:
                    with (run / "worker.log").open("w", encoding="utf-8") as log:
                        self.benchmark = subprocess.Popen(args, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log,
                                                          stderr=subprocess.STDOUT, creationflags=DETACHED)
                except OSError:
                    write_atomic(status, json.dumps({"state": "error", "path": str(run),
                                                     "message": "Could not start the benchmark worker."}).encode("utf-8"))
                    raise
                return self.status(config)
            if action in ("launch", "launch_trace"):
                if self.capture is not None and self.capture.poll() is None:
                    raise ValueError("Close the current replay first")
                replay = _replay(client, data.get("replay"))
                trace = action == "launch_trace"
                variant = data.get("checkpoint_core", "")
                if variant not in ("", "baseline", "candidate"):
                    raise ValueError("Unknown checkpoint core selection")
                staged = _candidate(folder) if variant else None
                if variant and staged is None:
                    raise ValueError("The checkpoint core files are missing")
                pending = client / PROFILE_STATE / REPLAY_PENDING
                if not (trace or staged is not None or pending.is_file()):
                    open_replay(client, replay)
                else:
                    if is_wot_running():
                        raise ValueError("Close World of Tanks before launching the replay")
                    shader = data.get("shader") or ""
                    if not isinstance(shader, str) or (shader and (not HASH.fullmatch(shader) or not int(shader, 16))):
                        raise ValueError("The shader must be a nonzero 16-digit hash")
                    folder.mkdir(parents=True, exist_ok=True)
                    status = folder / "replay-capture.json"
                    status.unlink(missing_ok=True)
                    mod_out = app_paths.resolve_storage_paths(config)["out_dir"]
                    options = (["--trace"] if trace else []) + (["--shader", shader] if shader else [])
                    if staged is not None:
                        options.extend(["--checkpoint", str(staged), "--variant", variant])
                    self.capture = subprocess.Popen(
                        [sys.executable, "-B", str(ROOT / "unified/web/capture_session.py"), str(client), str(replay),
                         str(status), str(mod_out), *options], cwd=ROOT, stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=DETACHED)
            elif action == "wpr":
                if self.wpr is not None and self.wpr.poll() is None:
                    raise ValueError("A WPR recording is already running")
                if not is_wot_running():
                    raise ValueError("Open a replay before recording WPR")
                folder.mkdir(parents=True, exist_ok=True)
                self.wpr_path = folder / datetime.now().strftime("wpr_%Y%m%d%H%M%S%f.etl")
                self.wpr = _wpr_process(self.wpr_path)
            else:
                raise ValueError("Unknown performance action")
            return self.status(config)


def capture_tools_for(server) -> CaptureTools:
    current = getattr(server, "capture_tools", None)
    if type(current) is CaptureTools:
        return current
    fresh = CaptureTools()
    if current is not None:
        with current.lock:
            fresh.lock = current.lock
            fresh.capture = current.capture
            fresh.wpr = current.wpr
            fresh.wpr_path = current.wpr_path
            fresh.benchmark = getattr(current, "benchmark", None)
    server.capture_tools = fresh
    return fresh
