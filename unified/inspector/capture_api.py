"""Frame Inspector tab: takes and lists F10 frame captures."""

import json
import re
import subprocess
import sys
import threading
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from textures.scripts import app_paths
from frame_inspector import engine
from unified.replay_lab.store import is_wot_running, list_client_replays, parse_wotreplay_metadata
from unified.inspector.capture_session import DETACHED, MODS_STASH, PROFILE_STATE, REPLAY_PENDING, ROOT, open_replay

LIMIT = 50
CAPTURE_STATUS = PROFILE_STATE / "replay-capture.json"


def capture_folder(config: dict) -> Path:
    return Path(app_paths.resolve_storage_paths(config)["storage_root"] or app_paths.DATA_ROOT) / "frame_captures"


def _captures(folder: Path) -> list[dict]:
    found = []
    for path in folder.glob("*.rdc"):
        try:
            stat = path.stat()
        except OSError:
            continue
        try:
            about = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            about = {}
        if not isinstance(about, dict):
            about = {}
        found.append({"name": path.name, "path": str(path), "bytes": stat.st_size, "saved": stat.st_mtime,
                      "replay": about.get("replay", ""), "mods": about.get("mods"),
                      "fsr": bool(about.get("fsr"))})
    return sorted(found, key=lambda item: item["saved"], reverse=True)[:LIMIT]


@lru_cache(maxsize=LIMIT)
def _small_picture(path: Path, _stamp: int) -> bytes:
    from PIL import Image  # noqa: PLC0415

    with Image.open(BytesIO(engine.thumbnail(path))) as image:
        image.draft("RGB", (480, 270))
        image.thumbnail((320, 180))
        out = BytesIO()
        image.save(out, "PNG")
        return out.getvalue()


def _frame(config: dict, name: str) -> Path:
    if not isinstance(name, str) or not re.fullmatch(r"[\w-]+\.rdc", name):
        raise ValueError("Invalid capture name")
    path = capture_folder(config) / name
    if not path.is_file():
        raise ValueError("This frame is gone. Click Refresh")
    return path


def picture(config: dict, name: str) -> bytes:
    """A small copy of the screen stored in one capture."""
    path = _frame(config, name)
    return _small_picture(path, path.stat().st_mtime_ns)


def _replay_list(client: Path) -> list[dict]:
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


class CaptureTools:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.capture = None

    def status(self, config: dict) -> dict:
        client = Path(config["game_dir"])
        capture = {"state": "off", "message": ""}
        try:
            saved = json.loads((client / CAPTURE_STATUS).read_text(encoding="utf-8"))
            if isinstance(saved, dict) and saved.get("state") in ("starting", "ready", "finished", "error"):
                capture = saved
        except (OSError, ValueError):
            pass
        if self.capture is not None:
            running = self.capture.poll() is None
            if running and capture["state"] == "off":
                capture = {"state": "starting", "message": "Starting the F10 replay."}
            elif not running and capture["state"] in ("off", "starting", "ready"):
                capture = {"state": "error", "message": "The F10 capture helper exited before finishing."}
        return {"replays": _replay_list(client), "captures": _captures(capture_folder(config)), "capture": capture,
                "renderdoc": engine.ready()}

    def action(self, config: dict, data: dict, *, config_path: str = "") -> dict:
        client = Path(config["game_dir"]).resolve()
        action = data.get("action")
        if action in ("launch", "launch_capture"):
            with self.lock:
                self._launch(config, client, data, capture=action == "launch_capture", config_path=config_path)
        elif action == "show":
            subprocess.Popen(["explorer", f"/select,{_frame(config, data.get('name'))}"], creationflags=DETACHED)
        else:
            raise ValueError("Unknown inspector action")
        return self.status(config)

    def _launch(self, config: dict, client: Path, data: dict, *, capture: bool, config_path: str) -> None:
        if self.capture is not None and self.capture.poll() is None:
            raise ValueError("Close the current replay first")
        replay = _replay(client, data.get("replay"))
        if not app_paths.is_developer_mode(config):
            raise ValueError("Developer mode is off. Turn it on in Settings > Advanced first")
        # A capture that was cut short left its settings behind. The helper puts the old ones back first.
        if not capture and not (client / PROFILE_STATE / REPLAY_PENDING).is_file() and not (client / MODS_STASH).is_dir():
            open_replay(client, replay)
            return
        if is_wot_running():
            raise ValueError("Close World of Tanks before launching the replay")
        if capture and not engine.ready():
            raise ValueError("Install RenderDoc under Replays first")
        status = client / CAPTURE_STATUS
        status.parent.mkdir(parents=True, exist_ok=True)
        status.unlink(missing_ok=True)
        mod_out = app_paths.resolve_storage_paths(config)["out_dir"]
        options = ["--config", config_path, "--capture", str(capture_folder(config))] if capture else []
        if capture and data.get("mods") is False:
            options.append("--without-mods")
        self.capture = subprocess.Popen(
            [sys.executable, "-B", "-m", "unified.inspector.capture_session", str(client), str(replay),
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
