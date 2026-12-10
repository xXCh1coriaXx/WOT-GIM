"""Performance tab: opens the WoT Perf app and takes F10 shader captures."""

import json
import re
import subprocess
import sys
import threading
from functools import lru_cache
from pathlib import Path

import app_paths
from replay_lab.store import is_wot_running, list_client_replays, parse_wotreplay_metadata
from unified.web.capture_session import DETACHED, HASH, PROFILE_STATE, REPLAY_PENDING, ROOT, open_replay

# In an installed G.I.M., in a source checkout, and in a wot-perf folder next to the checkout.
WOT_PERF = (ROOT / "wot-perf/wotperf.exe", ROOT / "wot-perf/target/release/wotperf.exe",
            ROOT.parent / "wot-perf/target/release/wotperf.exe")
TRACE = r"cap_\d{8}_\d{6}"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LIMIT = 50
CAPTURE_STATUS = PROFILE_STATE / "replay-capture.json"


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


def _traces(root: Path) -> list[dict]:
    return [{**_entry(root, path), "selected": any(path.glob("rt_after_d*_o0_*.wtrc"))}
            for path in _recent(root, TRACE) if (path / "pass_timings.csv").is_file()]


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


def _compare(first: Path, second: Path) -> dict:
    if first == second or not (first.is_dir() and second.is_dir()):
        raise ValueError("Choose two different saved captures")
    result = subprocess.run([sys.executable, "-B", str(ROOT / "shadows/compare_rt_dumps.py"), str(first), str(second)],
                            capture_output=True, encoding="utf-8", errors="replace", timeout=60,
                            creationflags=NO_WINDOW)
    if result.stdout.strip():
        return {"comparison": result.stdout.strip(), "passed": result.returncode == 0}
    raise ValueError(result.stderr.strip().splitlines()[-1] if result.stderr.strip() else "Comparison failed")


def _wot_perf() -> Path | None:
    return next((exe for exe in WOT_PERF if exe.is_file()), None)


def _open_wot_perf(client: Path) -> None:
    """Start WoT Perf's window. It asks Windows for admin rights by itself."""
    exe = _wot_perf()
    if exe is None:
        raise ValueError("WoT Perf isn't installed. Run the G.I.M. installer again and choose to install it.")
    subprocess.Popen([str(exe), "--game-dir", str(client)], cwd=exe.parent, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=DETACHED)


class CaptureTools:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.capture = None

    def status(self, config: dict) -> dict:
        client = Path(config["game_dir"])
        capture = {"state": "off", "message": ""}
        try:
            capture = json.loads((client / CAPTURE_STATUS).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            if self.capture is not None:
                capture = ({"state": "starting", "message": "Starting the F10 replay."}
                           if self.capture.poll() is None else
                           {"state": "error", "message": "The F10 capture helper exited before it reported its status."})
        replay_folder = client / "replays"
        replays = _replay_list(client, replay_folder.stat().st_mtime_ns) if replay_folder.is_dir() else []
        return {"replays": replays, "traces": _traces(client / "win64/shadow_trace"), "capture": capture,
                "wot_perf_installed": _wot_perf() is not None}

    def action(self, config: dict, data: dict) -> dict:
        client = Path(config["game_dir"]).resolve()
        action = data.get("action")
        if action == "open_wot_perf":
            _open_wot_perf(client)
        elif action == "compare_traces":
            return _compare(*(_named_path(client / "win64/shadow_trace", data.get(key), TRACE) for key in ("a", "b")))
        elif action in ("launch", "launch_trace"):
            with self.lock:
                self._launch(config, client, data, trace=action == "launch_trace")
        else:
            raise ValueError("Unknown performance action")
        return self.status(config)

    def _launch(self, config: dict, client: Path, data: dict, *, trace: bool) -> None:
        if self.capture is not None and self.capture.poll() is None:
            raise ValueError("Close the current replay first")
        replay = _replay(client, data.get("replay"))
        # A capture that was cut short left its settings behind. The helper puts the old ones back first.
        if not trace and not (client / PROFILE_STATE / REPLAY_PENDING).is_file():
            open_replay(client, replay)
            return
        if is_wot_running():
            raise ValueError("Close World of Tanks before launching the replay")
        shader = data.get("shader") or ""
        if not isinstance(shader, str) or (shader and (not HASH.fullmatch(shader) or not int(shader, 16))):
            raise ValueError("The shader must be a nonzero 16-digit hash")
        status = client / CAPTURE_STATUS
        status.parent.mkdir(parents=True, exist_ok=True)
        status.unlink(missing_ok=True)
        mod_out = app_paths.resolve_storage_paths(config)["out_dir"]
        options = (["--trace"] if trace else []) + (["--shader", shader] if shader else [])
        self.capture = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "unified/web/capture_session.py"), str(client), str(replay),
             str(status), str(mod_out), *options], cwd=ROOT, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=DETACHED)


def capture_tools_for(server) -> CaptureTools:
    current = getattr(server, "capture_tools", None)
    if type(current) is CaptureTools:
        return current
    fresh = CaptureTools()
    if current is not None:
        with current.lock:
            fresh.lock = current.lock
            fresh.capture = current.capture
    server.capture_tools = fresh
    return fresh
