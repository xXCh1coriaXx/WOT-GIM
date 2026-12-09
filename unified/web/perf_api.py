"""Performance tab: runs the battle recorder as a helper process and lists its recordings.

The recorder (perf/record_battle.py --serve) is a separate process, so builds and reloads here can't
disturb a recording. When this app exits, the helper sees its input close, saves and quits.
"""

import json
import os
import re
import subprocess
import sys
import threading
from functools import lru_cache
from typing import Any, Dict, List

import app_paths

RECORDER_SCRIPT = os.path.join(app_paths.APP_ROOT, "perf", "record_battle.py")
HOTKEY = "F11"
MAX_LISTED = 50
_NAME = re.compile(r"battle_\d{8}_\d{6}")


class BattleRecorder:
    """One helper process. State: off, starting, ready, recording or saving."""

    def __init__(self, config_path: str) -> None:
        self._config_path = config_path
        self._lock = threading.Lock()
        self._proc: Any = None
        self._status: Dict[str, Any] = {"state": "off"}

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {"hotkey_name": HOTKEY, **self._status}

    @property
    def busy(self) -> bool:
        return self.status()["state"] in ("recording", "saving")

    def send(self, action: str) -> None:
        """on, off, start or stop. Starting turns the recorder on first."""
        if action not in ("on", "off", "start", "stop"):
            raise ValueError("Unknown recorder action")
        with self._lock:
            if action == "off":
                if self._proc is not None:
                    self._write("quit")
                return
            if self._proc is None:
                if action == "stop":
                    return
                self._spawn()
            if action != "on":
                self._write(action)

    def close(self, timeout: float = 5.0) -> None:
        with self._lock:
            proc = self._proc
            if proc is None:
                return
            self._write("quit")
        try:
            proc.wait(timeout)
        except subprocess.TimeoutExpired:
            pass  # still saving a recording; it quits by itself

    def _write(self, line: str) -> None:
        try:
            self._proc.stdin.write(line + "\n")
            self._proc.stdin.flush()
        except (OSError, ValueError):
            pass  # it just exited; the reader thread reports that

    def _spawn(self) -> None:
        self._proc = subprocess.Popen(
            [sys.executable, "-B", RECORDER_SCRIPT, "--serve", "--hotkey", HOTKEY, "--config", self._config_path],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self._status = {"state": "starting"}
        threading.Thread(target=self._read, args=(self._proc,), name="battle-recorder", daemon=True).start()

    def _read(self, proc: Any) -> None:
        other = ""
        for line in proc.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                event = None
            if not isinstance(event, dict):
                other = line.strip() or other
                continue
            with self._lock:
                self._status = {"hotkey": self._status.get("hotkey", True),
                                "saved": self._status.get("saved"), **event}
        code = proc.wait()
        proc.stdout.close()
        with self._lock:
            if self._proc is proc:
                self._proc = None
                failed = {"error": True, "message": f"The recorder stopped. {other}".strip()} if code else {}
                self._status = {"state": "off", "saved": self._status.get("saved"), **failed}


def recorder_for(server: Any, config_path: str) -> BattleRecorder:
    """The server's recorder. It outlives a code reload; an idle one is swapped for the new code."""
    current = getattr(server, "battle_recorder", None)
    if current is not None and (type(current) is BattleRecorder or current.busy):
        return current
    fresh = BattleRecorder(config_path)
    if current is not None:
        was_on = current.status()["state"] != "off"
        current.close()
        if was_on:
            fresh.send("on")
    server.battle_recorder = fresh
    return fresh


@lru_cache(maxsize=64)
def _headline(path: str, _mtime_ns: int) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    frames = data["frames"]
    return {"seconds": frames["seconds"], "avg_fps": frames["avg_fps"], "low_1pct_fps": frames["low_1pct_fps"],
            "spikes": data["spikes"]["count"]}


def list_recordings(folder: str) -> List[Dict[str, Any]]:
    """Newest first. A recording without a readable report has "failed" set."""
    try:
        names = sorted((n for n in os.listdir(folder) if _NAME.fullmatch(n)), reverse=True)[:MAX_LISTED]
    except OSError:
        return []
    out = []
    for name in names:
        path = os.path.join(folder, name)
        item: Dict[str, Any] = {"name": name, "path": path}
        summary = os.path.join(path, "summary.json")
        try:
            item.update(_headline(summary, os.stat(summary).st_mtime_ns))
        except (OSError, ValueError, KeyError, TypeError):
            item["failed"] = True
        out.append(item)
    return out


def read_recording(folder: str, name: str) -> Dict[str, Any]:
    if not _NAME.fullmatch(name):
        raise ValueError("Invalid recording name")
    with open(os.path.join(folder, name, "summary.json"), "r", encoding="utf-8") as fh:
        return json.load(fh)
