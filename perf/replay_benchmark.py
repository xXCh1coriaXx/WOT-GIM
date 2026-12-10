"""Run a shadow-filter A/B on one replay and restore the installed files after each run."""

import argparse
import csv
import ctypes
import json
import os
import re
import shutil
import sys
import time
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from ctypes import wintypes
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZIP_STORED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path[:0] = [str(ROOT / part) for part in ("", "unified", "shadows", "textures/scripts")]

from build import EFFECT_SPECS, write_atomic
from compare_captures import capture_metrics, render
from compare_rt_dumps import main as compare_pixels, _select_pair
from effect import extract_stages, replace_stages
from garage_sync.py27_pyc import build_py27_exec_pyc
from profile_transaction import ProfileTransaction, profile_lock, read_file
from record_battle import Capture, GAME_EXE, find_presentmon
from replay_lab.store import is_wot_running, parse_wotreplay_metadata, write_active_job
from shadow_kernel import patch_dxbc
from shadows.proxy.build_proxy import ensure_dll_is_ours, ensure_wot_not_running
from unified.web.capture_api import _wpr_process
from trace_analyze import fnv1a64
from unified.web.capture_session import (DLL, DYNAMIC, INI, PROXY_BUILD, REPLAY_PENDING, TRACE_DIR, _capture_ini,
                                         _client_core, _trace_results, open_replay)
from wot_lock import mutation_lock

CAMERA_MOD = "res/scripts/client/gui/mods/mod_wotgim_replay_cam.pyc"
ACTIVE_TIMEOUT = 18 * 60  # a normal battle has a 15-minute combat limit


class Cancelled(RuntimeError):
    pass


def _close_owned(game) -> bool:
    """Send the normal Windows close request to visible windows of our child only."""
    user32 = ctypes.windll.user32
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    sent = False

    @callback
    def close(hwnd, _context):
        nonlocal sent
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == game.pid and game.poll() is None and user32.IsWindowVisible(hwnd):
            sent |= bool(user32.PostMessageW(hwnd, 0x0010, 0, 0))  # WM_CLOSE
        return True

    user32.EnumWindows.argtypes = (callback, wintypes.LPARAM)
    if game.poll() is None:
        user32.EnumWindows(close, 0)
    return sent


def _archive(entries: dict[str, bytes]) -> bytes:
    result = BytesIO()
    with ZipFile(result, "w", compression=ZIP_STORED, allowZip64=False) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    if result.tell() >= 2**31:
        raise ValueError("The replay core exceeds the 2 GiB archive limit")
    return result.getvalue()


def _benchmark_cores(package: bytes | None, stock_pkg: Path, bridge: bytes) -> dict[str, tuple[bytes, str]]:
    """Rebase the test onto the installed core, changing just the bridge and tested stage."""
    if package is None:
        raise ValueError("Build and apply the G.I.M. core with dynamic shadows before benchmarking.")
    with ZipFile(BytesIO(package)) as installed:
        names = installed.namelist()
        if len(set(names)) != len(names) or any(entry.compress_type != ZIP_STORED for entry in installed.infolist()):
            raise ValueError("The installed G.I.M. core is invalid. Rebuild and apply it before benchmarking.")
        entries = {name: installed.read(name) for name in names}
    entries[CAMERA_MOD] = bridge
    variants = {name: entries.copy() for name in ("baseline", "candidate")}
    shaders = {name: set() for name in variants}
    with ZipFile(stock_pkg) as stock:
        for spec in (spec for spec in EFFECT_SPECS if spec.path.startswith(DYNAMIC + ".")):
            name = "res/" + spec.path
            if name not in entries:
                raise ValueError("The installed G.I.M. core has no dynamic shadows. Enable them and apply the core.")
            stock_fxo = stock.read(spec.path)
            if sha256(stock_fxo).hexdigest() != spec.sha256:
                raise ValueError(f"This client has an unsupported stock shadow effect ({spec.path}).")
            with ZipFile(BytesIO(stock_fxo)) as original:
                stage = extract_stages(original.read("effect"))[18]
            replacements = {"baseline": patch_dxbc(stage, 18, paired=False),
                            "candidate": patch_dxbc(stage, 18, paired=True)}
            with ZipFile(BytesIO(entries[name])) as installed:
                contents = installed.read("effect")
                current = extract_stages(contents)
                if len(current) != spec.stage_count or current[18] not in replacements.values():
                    raise ValueError(f"The installed shadow filter is unfamiliar ({spec.path}). Rebuild the G.I.M. core first.")
                for variant, replacement in replacements.items():
                    shaders[variant].add(f"{fnv1a64(replacement):016x}")
                    result = BytesIO()
                    with ZipFile(result, "w", allowZip64=False) as output:
                        for item in installed.infolist():
                            payload = replace_stages(contents, {18: replacement}) if item.filename == "effect" else installed.read(item)
                            output.writestr(item, payload)
                    variants[variant][name] = result.getvalue()
    if any(len(ids) != 1 for ids in shaders.values()):
        raise ValueError("The benchmark shadow stage differs between the two installed effect variants.")
    return {variant: (_archive(data), shaders[variant].pop()) for variant, data in variants.items()}


def _trim_combat(capture: Capture, first: int, last: int) -> float:
    """Use replay QPC edges for all recorder streams and retain the original recorder bounds."""
    meta = capture.meta
    if not (meta["qpc_start"] <= first < last <= meta["qpc_stop"]):
        raise ValueError("The recorder does not cover the full combat interval")
    if not (capture.dir / "frames.csv").is_file():
        raise ValueError("PresentMon produced no frames.csv for the combat interval")
    frequency = meta["qpc_frequency"]
    for path in sorted(capture.dir.glob("*.csv")):
        frame_data = path.name == "frames.csv"
        column = "CPUStartQPC" if frame_data else "qpc"
        staged = path.with_suffix(".tmp")
        try:
            with path.open(encoding="utf-8-sig", newline="") as old, staged.open("w", encoding="utf-8", newline="") as new:
                reader, writer = csv.reader(old), csv.writer(new)
                header = next(reader, [])
                index = header.index(column)
                writer.writerow(header)
                low = high = None
                for row in reader:
                    try:
                        stamp = int(row[index])
                    except (ValueError, IndexError):
                        continue
                    if first <= stamp <= last:
                        low = stamp if low is None else min(low, stamp)
                        high = stamp if high is None else max(high, stamp)
                        writer.writerow(row)
            if frame_data and (low is None or high is None or low > first + frequency or high < last - frequency):
                raise ValueError("PresentMon missed the start or end of combat")
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)
    meta.update(raw_qpc_start=meta["qpc_start"], raw_qpc_stop=meta["qpc_stop"], qpc_start=first, qpc_stop=last)
    (capture.dir / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    return (last - first) / frequency


def _performance_verdict(baseline: list[dict], candidate: list[dict]) -> str:
    """Require repeat ranges to separate and decline gains with a countervailing regression."""
    if len(baseline) < 2 or len(candidate) < 2:
        return "Performance comparison inconclusive: not enough repeated runs"
    faster, slower = [], []
    for key in ("ft_p99", "ft_p99_9", "gpu_p99"):
        a, b = [run[key] for run in baseline], [run[key] for run in candidate]
        if None in (*a, *b):
            continue
        if max(b) < min(a):
            faster.append(key)
        if min(b) > max(a):
            slower.append(key)
    if slower:
        return "Performance regression" if not faster else "Mixed performance results"
    if faster:
        return "Measured improvement"
    return "No measurable improvement"


class Benchmark:
    def __init__(self, client: Path, replay: Path, output: Path, status: Path, *, wpr: bool):
        self.client, self.replay = client, replay
        self.output, self.status_file, self.wpr = output, status, wpr
        self.report = output / "report.md"
        self.cancel = output / "cancel"

    def status(self, state: str, message: str, verdict: str = "") -> None:
        attrs = {"state": state, "message": message, "path": str(self.output), "verdict": verdict,
                 "worker_pid": os.getpid()}
        if self.report.exists():
            attrs["report"] = str(self.report)
        write_atomic(self.status_file, json.dumps(attrs).encode("utf-8"))

    def note(self, text: str) -> None:
        with self.report.open("a", encoding="utf-8") as report:
            report.write(text + "\n\n")

    def check_cancel(self) -> None:
        if self.cancel.exists():
            raise Cancelled("Benchmark cancelled")

    def wait(self, game, check, timeout: float, description: str):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.check_cancel()
            value = check()
            if value is not None:
                return value
            if game.poll() is not None:
                raise RuntimeError(f"Replay exited before {description}")
            time.sleep(0.1)
        raise TimeoutError(f"Timed out waiting for {description}")

    def signal(self, game, folder: Path, state: str, timeout: float):
        def read():
            try:
                value = json.loads((folder / "benchmark-state.json").read_text(encoding="utf-8"))
            except (FileNotFoundError, ValueError):
                return None
            if value.get("id") != folder.name:
                return None
            if value.get("state") == "error":
                raise RuntimeError(value.get("message", "Replay benchmark signal failed"))
            return value if value.get("state") == state else None
        return self.wait(game, read, timeout, state)

    @contextmanager
    def replay_run(self, folder: Path, kind: str, transaction: ProfileTransaction, desired: dict,
                   original: dict, scene: dict | None = None):
        self.check_cancel()
        ensure_wot_not_running()
        folder.mkdir()
        lab = folder / "replay-lab"
        with transaction.temporary(desired, expected={name: original[name] for name in desired}):
            payload = {"mode": "benchmark", "benchmark_kind": kind, "benchmark_id": folder.name,
                       "benchmark_dir": str(folder), "replay_path": str(self.replay), **(scene or {})}
            write_active_job(payload, directory=lab)
            game = None
            try:
                game = open_replay(self.client, self.replay, extra_env={"WOT_GIM_REPLAY_LAB_DIR": str(lab)})
                yield game
            finally:
                if game is not None:
                    until = time.monotonic() + 15
                    requested = False
                    try:
                        while game.poll() is None and time.monotonic() < until:
                            if not requested:
                                requested = _close_owned(game)
                            time.sleep(0.5)
                    except (OSError, ctypes.ArgumentError) as error:
                        print(f"Could not send the replay close request: {error}", file=sys.stderr)
                    if game.poll() is None or is_wot_running():
                        try:
                            self.status("waiting", "Close the replay window to finish restoring the previous files.")
                        except OSError as error:
                            print(f"Could not update the benchmark state: {error}", file=sys.stderr)
                        while game.poll() is None or is_wot_running():
                            time.sleep(1)
                (lab / "active_job.json").unlink(missing_ok=True)
        if any(read_file(self.client / path) != original[path] for path in desired):
            raise RuntimeError("Game files changed outside G.I.M. The external changes were preserved.")

    def visual(self, variant, label, scene, core, builds, proxy, ini, transaction, original):
        package, shader = builds[variant]
        folder = self.output / label
        trigger = folder / "trace.trigger"
        desired = {core: package, DLL: proxy, INI: _capture_ini(ini, shader, trigger=trigger)}
        traces = self.client / TRACE_DIR
        previous = _trace_results(traces, shader)
        self.status("running", f"{variant.title()} image capture")
        with self.replay_run(folder, "visual", transaction, desired, original, scene) as game:
            settled = self.signal(game, folder, "scene_ready", 120)
            if not isinstance(settled.get("camera"), dict) or abs(settled["time_sec"] - scene["time_sec"]) > 0.35:
                raise ValueError("The replay did not settle at the requested camera time")
            trigger.touch(exist_ok=False)

            def captured():
                matches = _trace_results(traces, shader)
                return next((p for p, stamp in matches.items() if stamp != previous.get(p)), None)

            capture = self.wait(game, captured, 40, "the paired render-target files")
            for path in (*_select_pair(capture)[:2], capture / "pass_timings.csv"):
                shutil.copyfile(path, folder / path.name)
        return folder, {"time_sec": settled["time_sec"], "camera": settled["camera"]}

    def combat(self, variant, index, core, builds, ini, transaction, original, presentmon, config):
        folder = self.output / f"{variant}-{index}"
        desired = {core: builds[variant][0]}
        if original[INI] is not None:
            desired[INI] = _capture_ini(ini, "")
        self.status("running", f"{variant.title()} full combat run {index} of 2")
        with self.replay_run(folder, "combat", transaction, desired, original) as game:
            self.signal(game, folder, "ready", 90)
            recording = Capture(GAME_EXE, folder, presentmon, str(self.client), config, pid=game.pid)
            try:
                (folder / "benchmark-go").touch(exist_ok=False)
                end = self.signal(game, folder, "finished", ACTIVE_TIMEOUT)
                early = recording.finished()
                if early and early != "the game closed":
                    raise RuntimeError(early)
            finally:
                recording.stop()
            seconds = _trim_combat(recording, end["start_qpc"], end["end_qpc"])
            if "start_time_sec" in end and "end_time_sec" in end:
                replay_seconds = end["end_time_sec"] - end["start_time_sec"]
                if abs(seconds - replay_seconds) > max(1.0, replay_seconds * 0.02):
                    raise ValueError("Replay ran at a different speed than the 1x benchmark requires")
        recording.finish()
        self.note(f"- {variant.title()} run {index}: {seconds:.2f} seconds of combat, `{recording.dir.relative_to(self.output)}`")
        settings = {key: recording.meta.get(key) for key in ("rtss_fps_limit", "game_settings", "proxy_ini", "proxy_loaded_config")}
        return capture_metrics(recording.dir), seconds, settings

    def diagnostic(self, core, builds, ini, transaction, original):
        folder = self.output / "wpr-run"
        desired = {core: builds["baseline"][0]}
        if original[INI] is not None:
            desired[INI] = _capture_ini(ini, "")
        path = self.output / f"wpr_{self.output.name.removeprefix('benchmark_')}.etl"
        self.status("running", "Optional WPR replay. Approve Windows access if prompted.")
        with self.replay_run(folder, "combat", transaction, desired, original) as game:
            self.signal(game, folder, "ready", 90)
            (folder / "benchmark-go").touch(exist_ok=False)
            self.signal(game, folder, "combat", 90)
            process = _wpr_process(path)
            code = self.wait(game, process.poll, 120, "the optional WPR trace")
            if code != 0 or not path.is_file():
                raise RuntimeError("Windows Performance Recorder did not save its trace")
            if (folder / "benchmark-state.json").is_file():
                state = json.loads((folder / "benchmark-state.json").read_text(encoding="utf-8"))
                if state.get("state") != "combat":
                    raise RuntimeError("The WPR trace finished outside active combat")
        self.note(f"Optional WPR diagnostic saved as `{path.name}`.")

    def run(self, config: dict, mod_out: Path) -> str:
        meta = parse_wotreplay_metadata(str(self.replay))
        self.note(f"# Replay benchmark\n\nReplay: `{self.replay.name}`  \nSHA-256: `{sha256(self.replay.read_bytes()).hexdigest()}`")
        version = _client_core(self.client).parts[1]
        client_version = re.search(r"\bv\.(\d+(?:\.\d+){2,3})(?:\s*#(\d+))?", meta["client_build"])
        if not meta["valid"] or not client_version or client_version.group(1) != version:
            raise ValueError("The replay does not identify the configured EU client version")
        installed_build = ElementTree.parse(self.client / "version.xml").findtext("version", "")
        if client_version.group(2) and "#" + client_version.group(2) not in installed_build.split():
            raise ValueError("The replay was recorded on a different client build")
        presentmon = find_presentmon()
        if not presentmon:
            raise RuntimeError("PresentMon is required for the replay benchmark")
        with mutation_lock(str(self.client), str(mod_out)), profile_lock(self.client):
            ensure_wot_not_running()
            core = _client_core(self.client)
            transaction = ProfileTransaction(self.client, {DLL, INI, core}, pending_name=REPLAY_PENDING)
            transaction.recover()
            ensure_dll_is_ours(self.client / DLL, "temporarily replace")
            original = {name: read_file(self.client / name) for name in (core, DLL, INI)}
            bridge = build_py27_exec_pyc((ROOT / "unified/replay_lab/mod_wotgim_replay_cam.py").read_text(encoding="utf-8"),
                                        filename="mod_wotgim_replay_cam.py")
            builds = _benchmark_cores(original[core], self.client / "res/packages/shaders.pkg", bridge)
            proxy = (PROXY_BUILD / DLL.name).read_bytes()
            if b"TraceTriggerFile" not in proxy and "TraceTriggerFile".encode("utf-16-le") not in proxy:
                raise RuntimeError("Build the automatic capture proxy before running the benchmark")
            ini = original[INI] or (PROXY_BUILD / INI.name).read_bytes()
            if original[DLL] is None:
                ini = _capture_ini(ini, "", passthrough=True)
            duration = meta.get("combat_seconds")
            visual_time = min(45.0, duration / 2.0) if duration else 45.0
            baseline, scene = self.visual("baseline", f"{self.output.name}-visual-A", {"time_sec": visual_time},
                                          core, builds, proxy, ini, transaction, original)
            candidate, _ = self.visual("candidate", f"{self.output.name}-visual-B", scene,
                                       core, builds, proxy, ini, transaction, original)
            comparison = StringIO()
            with redirect_stdout(comparison), redirect_stderr(comparison):
                pixels = compare_pixels([str(baseline), str(candidate)])
            self.note("## Image comparison\n\n```text\n" + comparison.getvalue().strip() + "\n```")
            if pixels:
                return "Image comparison inconclusive" if pixels == 2 else "Image tolerance failed"
            metrics = {"baseline": [], "candidate": []}
            durations = []
            settings = []
            for variant in ("baseline", "candidate", "candidate", "baseline"):
                result, seconds, config_seen = self.combat(variant, len(metrics[variant]) + 1, core, builds, ini,
                                                           transaction, original, presentmon, config)
                durations.append(seconds)
                settings.append(config_seen)
                metrics[variant].append(result)
            self.note("## Performance\n\n" + render(metrics["baseline"], metrics["candidate"]))
            if self.wpr:
                try:
                    self.diagnostic(core, builds, ini, transaction, original)
                except (OSError, RuntimeError) as error:
                    if isinstance(error, Cancelled):
                        raise
                    self.note(f"Optional WPR diagnostic did not finish: {error}")
            if max(durations) - min(durations) > max(1.0, min(durations) * 0.02):
                return "Performance comparison inconclusive: combat durations differ"
            if duration and any(abs(seconds - duration) > max(3.0, duration * 0.02) for seconds in durations):
                return "Performance comparison inconclusive: combat coverage differs from the replay results"
            if any(run != settings[0] for run in settings[1:]):
                return "Performance comparison inconclusive: game or cap settings changed"
            return _performance_verdict(metrics["baseline"], metrics["candidate"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("client", "replay", "output", "status", "config", "mod_out"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--wpr", action="store_true")
    args = parser.parse_args()
    job = Benchmark(args.client, args.replay, args.output, args.status, wpr=args.wpr)
    try:
        job.status("starting", "Validating the replay and preparing both builds from the installed core.")
        verdict = job.run(json.loads(args.config.read_text(encoding="utf-8-sig")), args.mod_out)
    except Cancelled as error:
        job.note(str(error))
        job.status("cancelled", str(error))
        return 0
    except Exception as error:
        job.note(f"Benchmark stopped: {error}")
        job.status("error", str(error))
        return 1
    job.note(f"## Verdict\n\n{verdict}. Previous files restored.")
    job.status("finished", "Results saved. Previous files restored.", verdict)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
