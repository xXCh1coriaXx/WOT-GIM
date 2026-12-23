"""Developer-only FSR 4.1.2 replays that use the external lab next to the repository.

Normal play, Apply and normal replays never call run(); status() only reads files. The lab's own scripts
swap the proxy of a separate replay copy of the client, run the DX12 worker and put everything back. This
module checks that every lab file is the verified one and that the chosen replay suits the copy, copies the
replay into the copy for the run, and starts fsr_session.py, which runs the lab's session for that replay.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

from unified.replay_lab import fsr_mods, rtss_watch
from unified.replay_lab.store import parse_wotreplay_metadata

# The optional lab sits beside the repository unless WOT_GIM_WORKSPACE_ROOT names another folder (http_server.rs
# applies the same rule).
WORKSPACE = Path(os.environ.get("WOT_GIM_WORKSPACE_ROOT") or Path(__file__).resolve().parents[3]).resolve()
LAB = WORKSPACE / "fsr41-lab"
CLIENT = WORKSPACE / "FSR41-Replay-C1"
SESSION = Path("fsr41-lab/gate-c/c3_session.py")
WRAPPER = Path(__file__).resolve().with_name("fsr_session.py")
CLIENT_MANIFEST = json.loads((Path(__file__).resolve().parents[2] / "client_manifest.json").read_text(encoding="utf-8"))
GAME_VERSION = ".".join(CLIENT_MANIFEST["MOD_DIRECTORY"].split(".")[:3])
# The lab's own pinned test replay. Its preflight still checks it, so it stays in the copy.
REPLAY = Path("FSR41-Replay-C1/replays/20261211_1846_italy-It38_Donnola_18_cliff.wotreplay")
OBSERVER_DLL = Path("FSR41-Replay-C1/win64/d3d11.dll")
LOG_NAME = "fsr_replay.log"

# The AMD Native AA build (sharpness 0.15, WoT sharpening zeroed on routed frames) and the scripts that passed
# 92/92 fixture frames. Relative to WORKSPACE. A rebuilt lab must be verified again before these change.
RUNTIME = {
    "fsr41-lab/gate-c/session.py": "73682b91c1fd6a14a170857835bf9ee801012cf22c088f3a4a51ac1436cb982f",
    str(SESSION.as_posix()): "b29821b163b764ead469720cc63fcba99827afacd50bf03313e61f77f600a780",
    "fsr41-evaluation/fsr41_eval.py": "31898b4fddb9bf1e3482a645b7d6ffe679ee62d19603effd1a5e166c1a277399",
    "fsr41-lab/gate-c/amd-build/d3d11.dll": "49c2eb234a43436b5b8d55199a426e748ca63f65fac57dd1fc77b636eeeb0633",
    "fsr41-lab/gate-c/amd-build/fsr41c2.exe": "199fd94120a9ac335048ae655ebf047bfe228c164d0cd608e7c3e1a3edaee9a2",
    "fsr41-lab/gate-c/amd-build/D3D12/D3D12Core.dll": "156098a8827828f378fc62d1a148b44cd062429e7dec14f109540f7b5b2048df",
    "fsr41-lab/gate-c/amd-build/D3D12/d3d12SDKLayers.dll": "c88965578df1e99c12beb178c77aee0c0359c85f0f50e506cb08afe12ec10cdd",
    "fsr41-lab/third_party/ffx/bin/amd_fidelityfx_loader_dx12.dll": "e2191d3c0828be45eb8affd4e3ec0378f2293adc345b772a7170edcf3b021ecb",
    "fsr41-lab/third_party/ffx/bin/amd_fidelityfx_upscaler_dx12.dll": "aad4fccccb29084a655f9a4f9f613bd22c8c03fb4a0f8840148cc6543b4ccace",
    "fsr41-lab/gate-c/replay-build/d3d11.dll": "f913793d98515c6352a369b97fed4f47b68516337d0a85d444bca846f49100e5",
    "fsr41-lab/gate-c/replay-build/eu_shadow_proxy.ini": "91c0744ec4959eb67c723d79a8c37cd8f7d851e1db0d5b45deecea7baec3d5a6",
    "FSR41-Replay-C1/win64/WorldOfTanks.exe": "19719934fe1a737ce6dca8a88f5f9dac3bb15cc899fa900f1683d1310a0fdcaf",
    str(REPLAY.as_posix()): "8838ed5bf553d169796a0ea7dfb60acfc53f1b27f27328c1660098b047504666",
}
# The same build plus the RenderDoc loader, for F10 frames in FSR replays. Built by the lab's build_capture.py,
# whose fixture checks that FSR still reaches a frame RenderDoc saves. Needed only when F10 is on.
CAPTURE_RUNTIME = {
    "fsr41-lab/gate-c/amd-capture-build/d3d11.dll": "306c6ce250f50b9c4f453c8bf2864858aafa1bdc76cc7ceaf797303c04ba647e",
    "fsr41-lab/gate-c/amd-capture-build/fsr41c2.exe": "199fd94120a9ac335048ae655ebf047bfe228c164d0cd608e7c3e1a3edaee9a2",
    "fsr41-lab/gate-c/amd-capture-build/D3D12/D3D12Core.dll": "156098a8827828f378fc62d1a148b44cd062429e7dec14f109540f7b5b2048df",
    "fsr41-lab/gate-c/amd-capture-build/D3D12/d3d12SDKLayers.dll": "c88965578df1e99c12beb178c77aee0c0359c85f0f50e506cb08afe12ec10cdd",
}
RENDERDOC_LOADED = b"RenderDoc: loaded"
BUSY = ("worldoftanks.exe", "fsr41c2.exe", "fsr41c2_debug.exe")


@lru_cache(maxsize=32)
def _digest(path: str, _size: int, _mtime_ns: int) -> str:
    with open(path, "rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _file_problem(relative: str, expected: str, *, cached: bool) -> str:
    path = WORKSPACE / relative
    try:
        info = path.lstat()
        if not path.is_file() or path.resolve() != path or info.st_nlink != 1:
            return f"{relative} is a link or not a regular file."
        actual = (_digest(str(path), info.st_size, info.st_mtime_ns) if cached
                  else _digest.__wrapped__(str(path), 0, 0))
    except FileNotFoundError:
        return f"{relative} is missing."
    except OSError as err:
        return f"Can't read {relative}: {err}."
    return "" if actual == expected else f"{relative} isn't the verified version."


def _inside(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents


def problem(game_dir: str, *, cached: bool = True, capture: bool = False) -> str:
    """Why the FSR replay (with F10 frames when capture is on) can't run, or "" when every check passes."""
    if not LAB.is_dir() or not CLIENT.is_dir():
        return (f"FSR 4.1 replays need the {LAB.name} and {CLIENT.name} folders, which aren't in {WORKSPACE}. "
                "Set WOT_GIM_WORKSPACE_ROOT if they're elsewhere.")
    if sys.version_info < (3, 11):
        return "The FSR 4.1 lab needs Python 3.11 or newer."
    try:
        client = CLIENT.resolve(strict=True)
        live = Path(game_dir).resolve() if game_dir else None
    except OSError as err:
        return f"Can't check the replay copy: {err}."
    if client != CLIENT:
        return "The replay copy of the game is a link."
    if live is not None and (_inside(live, client) or _inside(client, live)):
        return "The replay copy overlaps the game folder in Settings. It must be a separate copy."
    # Your own mods are copied in for each run; anything else in the copy's mod folders is unknown.
    try:
        foreign = fsr_mods.foreign_files(client)
    except ValueError as err:
        return f"{err}."
    if foreign:
        return f"The replay copy's mod folders must be empty, but they have {foreign[0]}."
    for relative, expected in (RUNTIME | CAPTURE_RUNTIME if capture else RUNTIME).items():
        found = _file_problem(relative, expected, cached=cached)
        if found:
            return found
    return ""


def status(game_dir: str) -> Dict[str, Any]:
    reason = problem(game_dir)
    capture = "" if reason else problem(game_dir, capture=True)
    return {"installed": LAB.is_dir() and CLIENT.is_dir(), "available": not reason, "reason": reason,
            "capture": not reason and not capture, "capture_reason": capture}


def _log_path() -> Path:
    from textures.scripts import app_paths  # noqa: PLC0415

    return Path(app_paths.DATA_ROOT) / LOG_NAME


def _busy() -> str:
    try:
        from unified import running_instances  # noqa: PLC0415

        names = running_instances.running_process_names()
    except OSError as err:
        return f"Can't check running programs: {err}."
    running = [name for name in BUSY if name in names]
    return f"Close {', '.join(running)} first." if running else ""


def proxy_restored() -> bool:
    return not _file_problem(OBSERVER_DLL.as_posix(), RUNTIME["fsr41-lab/gate-c/replay-build/d3d11.dll"],
                             cached=False)


def check_replay(replay_path: str) -> Dict[str, Any]:
    """The replay's metadata when the replay copy of the game can play it, else ValueError with the reason."""
    source = Path(replay_path) if replay_path else None
    if source is None or not source.is_absolute() or source.suffix.casefold() != ".wotreplay":
        raise ValueError("Choose a .wotreplay file")
    if source.is_symlink() or not source.is_file():
        raise ValueError(f"{source.name} is missing or is a link")
    metadata = parse_wotreplay_metadata(str(source))
    if not metadata["valid"]:
        raise ValueError(f"{source.name} isn't a readable replay")
    recorded = ".".join(metadata["replay_version"].split(".")[:3])
    if recorded != GAME_VERSION:
        raise ValueError(f"{source.name} was recorded in {recorded or 'an unknown version'}. "
                         f"The FSR replay copy is {GAME_VERSION}, so it can't play it.")
    return metadata


def _stage_replay(source: Path) -> tuple[Path, str, bool]:
    """Put the exact replay into the copy's replays folder: (path, SHA-256, whether we copied it)."""
    expected = _digest.__wrapped__(str(source), 0, 0)
    folder = CLIENT / "replays"
    target = folder / source.name
    if source.resolve() == target:
        return target, expected, False
    if target.exists():
        if target.is_file() and not target.is_symlink() and _digest.__wrapped__(str(target), 0, 0) == expected:
            return target, expected, False
        raise RuntimeError(f"The replay copy already has a different file named {source.name}. Rename the replay.")
    staging = target.with_name(target.name + ".gim-tmp")
    try:
        shutil.copyfile(source, staging)
        if _digest.__wrapped__(str(staging), 0, 0) != expected:
            raise RuntimeError(f"{source.name} changed while it was copied")
        os.replace(staging, target)
    finally:
        staging.unlink(missing_ok=True)
    return target, expected, True


def run(game_dir: str, replay_path: str, mods: bool = True, frames: str = "") -> Dict[str, Any]:
    """Play one replay with FSR 4.1.2, with or without the player's mods. Blocks until the game exits.

    With a frames folder (from the app's settings, never from the browser), RenderDoc loads too and F10 saves
    a frame there for the Frame Inspector."""
    reason = problem(game_dir, cached=False, capture=bool(frames)) or _busy()
    if not reason and frames and not _renderdoc().is_file():
        reason = "Saving frames needs RenderDoc. Choose Save frames with F10 under Replays to set it up."
    if not reason and mods and not (game_dir and Path(game_dir).is_dir()):
        reason = "Set your game folder in Settings first, so your mods can be loaded."
    if reason:
        raise RuntimeError(f"FSR replay not started. {reason}")
    try:
        metadata = check_replay(replay_path)
    except ValueError as err:
        raise RuntimeError(f"FSR replay not started. {err}.") from err
    # Mod copies left by an interrupted run would fail the lab's empty-folder check.
    fsr_mods.unstage(CLIENT)
    replay, digest, copied = _stage_replay(Path(replay_path))
    try:
        return _run_session(game_dir if mods else "", replay, digest, metadata,
                            Path(frames) if frames else None, mods)
    finally:
        if copied:
            replay.unlink(missing_ok=True)
        fsr_mods.unstage(CLIENT)  # normally the session already did this


def _renderdoc() -> Path:
    from frame_inspector import engine  # noqa: PLC0415

    return engine.DLL


class FrameWatch(threading.Thread):
    """Says when F10 is ready and when each frame is saved, while an FSR replay runs with RenderDoc."""

    def __init__(self, folder: Path, prefix: str, proxy_log: Path, period: float = 1.0) -> None:
        super().__init__(daemon=True)
        self.folder, self.prefix, self.proxy_log, self.period = folder, prefix, proxy_log, period
        self.started = time.time()
        self.stopped = threading.Event()
        self.ready = False
        self.saved: List[Path] = []
        self.sizes: Dict[Path, int] = {}

    def _loaded(self) -> bool:
        try:
            # A log left by an earlier run doesn't count.
            return (self.proxy_log.stat().st_mtime >= self.started - 1
                    and RENDERDOC_LOADED in self.proxy_log.read_bytes())
        except OSError:
            return False

    def sample(self) -> None:
        if not self.ready and self._loaded():
            self.ready = True
            print("F10 is ready. Pause the replay, click inside the game, then press F10 once.", flush=True)
        previous, self.sizes = self.sizes, {}
        for path in self.folder.glob(f"{self.prefix}*.rdc"):
            try:
                self.sizes[path] = path.stat().st_size
            except OSError:
                continue
        # RenderDoc writes about 1 GB per frame. A file counts as saved once it stops growing.
        for path, size in sorted(self.sizes.items()):
            if size and previous.get(path) == size and path not in self.saved:
                self.saved.append(path)
                print(f"Saved frame {path.name}. Press F10 for another, or close the game.", flush=True)

    def run(self) -> None:
        while not self.stopped.wait(self.period):
            self.sample()

    def stop(self) -> List[Path]:
        self.stopped.set()
        self.join(timeout=self.period + 1)
        self.sample()
        return sorted((path for path, size in self.sizes.items() if size), key=lambda path: path.stat().st_mtime)


def _proxy_settings() -> Dict[str, str]:
    try:
        text = (CLIENT / "win64" / "eu_shadow_proxy.ini").read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return {}
    pairs = (line.partition("=") for line in text.splitlines() if line[:1].isalpha() and "=" in line)
    return {key.strip(): value.strip() for key, _, value in pairs}


def _run_session(game_dir: str, replay: Path, digest: str, metadata: Dict[str, Any],
                 frames: Optional[Path] = None, mods: bool = True) -> Dict[str, Any]:
    log = _log_path()
    log.parent.mkdir(parents=True, exist_ok=True)
    env = {key: value for key, value in os.environ.items()
           if key not in ("EU_SHADOW_PROXY_TEST", "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP",
                          "WOTGIM_RENDERDOC", "WOTGIM_RENDERDOC_OUT")}
    # -E and -s keep outside Python settings out; the lab imports its neighbour session.py, so not -I.
    # An empty game folder tells the session not to load any mods.
    command = [sys.executable, "-B", "-E", "-s", "-X", "utf8", str(WRAPPER), str(replay), digest, game_dir]
    where = metadata["map_display_name"] or metadata["map_name"] or replay.name
    frame_watch = None
    if frames is not None:
        # The lab passes its environment on to the game; the capture proxy loads RenderDoc from it.
        frames.mkdir(parents=True, exist_ok=True)
        prefix = time.strftime("wot_%Y%m%d_%H%M%S_fsr_") + uuid.uuid4().hex[:8]
        env.update(WOTGIM_RENDERDOC=str(_renderdoc()), WOTGIM_RENDERDOC_OUT=str(frames / prefix))
        command.append("capture")
        frame_watch = FrameWatch(frames, prefix, CLIENT / "win64" / "eu_shadow_proxy.log")
    print(f"Starting {where} with FSR 4.1.2{' and RenderDoc for F10 frames' if frames else ''}. "
          "Close World of Tanks normally when the replay ends.", flush=True)
    last = ""
    watch = rtss_watch.Watch(CLIENT / "win64" / "WorldOfTanks.exe")
    watch.start()
    if frame_watch:
        frame_watch.start()
    with log.open("w", encoding="utf-8", errors="replace") as out:
        out.write(f"{datetime.now().isoformat(timespec='seconds')} {' '.join(command)}\n")
        try:
            with subprocess.Popen(command, cwd=CLIENT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
                for line in process.stdout:
                    line = line.rstrip()
                    out.write(line + "\n")
                    out.flush()
                    if line:
                        print(line, flush=True)
                        last = line
                code = process.wait()
        finally:
            rtss = watch.stop()
            saved = frame_watch.stop() if frame_watch else []
        out.write(rtss + "\n")
        if frame_watch:
            about = json.dumps({"replay": replay.name, "mods": mods, "fsr": "FSR 4.1.2 Native AA, AMD sharpening 0.15",
                                "proxy": _proxy_settings()}, indent=1)
            for frame in saved:
                frame.with_suffix(".json").write_text(about, encoding="utf-8")
            note = (f"Saved {len(saved)} FSR frame{'s' * (len(saved) != 1)} for the Frame Inspector." if saved else
                    "No frame was saved." if frame_watch.ready else "RenderDoc didn't load, so F10 couldn't save frames.")
            out.write(note + "\n")
    print(rtss, flush=True)
    if frame_watch:
        print(note, flush=True)
    restored = proxy_restored()
    restore_note = ("The replay copy has its original proxy again." if restored else
                    "The replay copy still has the FSR proxy. The next FSR replay puts the original back first.")
    if code or not restored:
        raise RuntimeError(f"{last or f'The FSR replay stopped with code {code}.'} {restore_note} Log: {log}")
    print(restore_note, flush=True)
    return {"ok": True, "log": str(log), "proxy_restored": True, "rtss": rtss,
            "frames": [str(frame) for frame in saved]}
