"""Open a replay in which F10 saves a whole frame with RenderDoc, then put the user's files back."""

import argparse
from contextlib import contextmanager
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

from shadows.build import PROFILE_STATE as PROFILE_STATE, write_atomic
from frame_inspector import engine
from shadows.profile_transaction import ProfileTransaction, profile_lock, read_file
from shadows.proxy.build_proxy import ensure_dll_is_ours, ensure_wot_not_running
from textures.scripts.wot_lock import mutation_lock

DLL = Path("win64/d3d11.dll")
INI = Path("win64/eu_shadow_proxy.ini")
LOG = Path("win64/eu_shadow_proxy.log")
PROXY_BUILD = ROOT / "shadows/dist/proxy"
DETACHED = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
REPLAY_PENDING = "replay-capture.zip"
MODS_STASH = PROFILE_STATE / "replay-mods-stash"
CAMERA_STUDIO_MOD = "wotgim_camera_studio.wotmod"
LOADED = b"RenderDoc: loaded"
# RenderDoc writes each ~1 GB frame while the game waits. A slow capture drive (USB HDD) stalls it for
# a minute per burst, so frames go to the app's own drive first and move after the game closes.
STAGING = ROOT / "scratch/capture_staging"
STAGING_MIN_FREE = 64 << 30


def staging_folder(folder: Path) -> Path:
    """The app's drive when the capture folder is on another drive with room to spare, else the folder."""
    if ROOT.drive.lower() == folder.resolve().drive.lower():
        return folder
    try:
        if shutil.disk_usage(ROOT).free < STAGING_MIN_FREE:
            return folder
    except OSError:
        return folder
    return STAGING


def open_replay(client: Path, replay: Path, env: dict | None = None, *, mods: bool = True) -> subprocess.Popen:
    ensure_wot_not_running()
    exe = client / "win64/WorldOfTanks.exe"
    if not exe.is_file():
        exe = client / "WorldOfTanks.exe"
    if not exe.is_file():
        raise FileNotFoundError("WorldOfTanks.exe is missing from the configured client")
    options = [] if mods else ["-safe"]
    return subprocess.Popen([str(exe), *options, str(replay)], cwd=exe.parent, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=DETACHED)


def _change_ini(raw: bytes, changes: dict[bytes, bytes]) -> bytes:
    changes = dict(changes)
    lines = raw.splitlines()
    header = next((i for i, line in enumerate(lines) if line.lstrip(b"\xef\xbb\xbf").strip().lower()
                   == b"[shadowproxy]"), None)
    if header is None:
        raise ValueError("The proxy INI has no [ShadowProxy] section")
    end = next((i for i in range(header + 1, len(lines)) if lines[i].lstrip().startswith(b"[")), len(lines))
    section = lines[header + 1:end]
    if not any(re.fullmatch(rb"\s*LogLevel\s*=\s*[1-9][0-9]*\s*", line, re.I) for line in section):
        changes[b"loglevel"] = b"LogLevel=1"
    section = [line for line in section if line.partition(b"=")[0].strip().lower() not in changes]
    newline = b"\r\n" if b"\r\n" in raw else b"\n"
    return newline.join([*lines[:header + 1], *section, *changes.values(), *lines[end:]]) + newline


def _status(output: Path, state: str, message: str, *, capture: Path | None = None) -> None:
    result = {"state": state, "message": message}
    if capture is not None:
        result["path"] = str(capture)
    write_atomic(output, json.dumps(result).encode("utf-8"))


def move_staged_frames(staging: Path, folder: Path, prefix: str, about: bytes) -> list[Path]:
    """Move one session's uniquely prefixed RDC files from staging to the capture folder."""
    frames = [path for path in sorted(staging.glob(f"{prefix}*.rdc"), key=lambda p: p.stat().st_mtime)
              if path.stat().st_size > 0]
    moved = []
    for frame in frames:
        dest = folder / frame.name
        moved_path = Path(shutil.move(str(frame), str(dest)))
        write_atomic(moved_path.with_suffix(".json"), about)
        moved.append(moved_path)
    return moved


def _spawn_background_move(staging: Path, folder: Path, prefix: str, about: bytes) -> bool:
    """Offload slow cross-drive RDC moves to a detached process so the next capture can start immediately."""
    meta = staging / f"{prefix}.move.json"
    write_atomic(meta, about)
    try:
        subprocess.Popen(
            [sys.executable, "-B", "-m", "unified.inspector.capture_session",
             "--move-staged", str(staging), str(folder), prefix, str(meta)],
            cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=DETACHED,
        )
        return True
    except OSError:
        meta.unlink(missing_ok=True)
        return False


def _settings(ini: bytes) -> dict[str, str]:
    lines = (line.partition("=") for line in ini.decode("utf-8-sig", "replace").splitlines()
             if line[:1].isalpha() and "=" in line)
    return {key.strip(): value.strip() for key, _, value in lines}


def _recover_stashed_mods(client: Path) -> None:
    stash = client / MODS_STASH
    if not stash.is_dir():
        return
    for root_name in ("mods", "res_mods"):
        stashed_root = stash / root_name
        if not stashed_root.is_dir():
            continue
        for version_dir in list(stashed_root.iterdir()):
            if not version_dir.is_dir():
                continue
            target_dir = client / root_name / version_dir.name
            target_dir.mkdir(parents=True, exist_ok=True)
            for item in list(version_dir.iterdir()):
                dest = target_dir / item.name
                if not dest.exists():
                    os.replace(item, dest)
            try:
                version_dir.rmdir()
            except OSError:
                pass
        try:
            stashed_root.rmdir()
        except OSError:
            pass
    try:
        stash.rmdir()
    except OSError:
        pass


@contextmanager
def _camera_studio_only(client: Path, *, enabled: bool):
    """When capturing without mods, keep Camera Studio active by stashing other mods in-place."""
    _recover_stashed_mods(client)
    if not enabled:
        yield False
        return
    mods_root = client / "mods"
    has_camera = mods_root.is_dir() and any(
        (ver / CAMERA_STUDIO_MOD).is_file() for ver in mods_root.iterdir() if ver.is_dir()
    )
    if not has_camera:
        yield False
        return
    stash = client / MODS_STASH
    try:
        for root_name in ("mods", "res_mods"):
            root_dir = client / root_name
            if not root_dir.is_dir():
                continue
            for ver in root_dir.iterdir():
                if not ver.is_dir():
                    continue
                for item in list(ver.iterdir()):
                    if root_name == "mods" and item.name.lower() == CAMERA_STUDIO_MOD:
                        continue
                    dest_dir = stash / root_name / ver.name
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    os.replace(item, dest_dir / item.name)
        yield True
    finally:
        _recover_stashed_mods(client)


def run_capture(client: Path, replay: Path, output: Path, mod_out: Path, folder: Path, *, mods: bool = True) -> None:
    with mutation_lock(str(client), str(mod_out)), profile_lock(client):
        ensure_wot_not_running()
        _recover_stashed_mods(client)
        transaction = ProfileTransaction(client, {DLL, INI}, pending_name=REPLAY_PENDING)
        transaction.recover()
        ensure_dll_is_ours(client / DLL, "temporarily replace")
        capture_dll = (PROXY_BUILD / DLL.name).read_bytes()
        if LOADED not in capture_dll:
            raise RuntimeError("The bundled shadow proxy is too old to capture frames. Rebuild it first")
        original = {DLL: read_file(client / DLL), INI: read_file(client / INI)}
        # Without mods or without the user's own proxy, ours only carries RenderDoc and changes nothing drawn.
        changes = {} if (mods and original[DLL] is not None) else {b"enabled": b"Enabled=0"}
        ini = _change_ini(original[INI] if original[INI] is not None else (PROXY_BUILD / INI.name).read_bytes(), changes)
        folder.mkdir(parents=True, exist_ok=True)
        staging = staging_folder(folder)
        staging.mkdir(parents=True, exist_ok=True)
        prefix = time.strftime("wot_%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:8]
        env = dict(os.environ, WOTGIM_RENDERDOC=str(engine.DLL),
                   WOTGIM_RENDERDOC_OUT=str(staging / prefix))
        about = json.dumps({"replay": replay.name, "mods": mods, "proxy": _settings(ini)}, indent=1).encode("utf-8")
        log_path = client / LOG
        try:
            log_start = log_path.stat().st_size
        except FileNotFoundError:
            log_start = 0

        def session_log() -> bytes:
            try:
                with log_path.open("rb") as log:
                    if os.fstat(log.fileno()).st_size >= log_start:
                        log.seek(log_start)
                    return log.read()
            except OSError:
                return b""

        def session_frames() -> dict[Path, os.stat_result]:
            frames = {}
            for path in staging.glob(f"{prefix}*.rdc"):
                try:
                    frames[path] = path.stat()
                except OSError:
                    continue
            return frames

        with transaction.temporary({DLL: capture_dll, INI: ini}, expected=original), \
             _camera_studio_only(client, enabled=not mods) as keep_camera:
            _status(output, "starting", "Loading the replay with RenderDoc. This takes longer than usual.")
            game = open_replay(client, replay, env, mods=mods or keep_camera)
            ready, sizes, shown = False, {}, (0, False)
            try:
                while game.poll() is None:
                    if not ready and LOADED in session_log():
                        ready = True
                        _status(output, "ready", "F10 is ready. Pause the replay, click inside the game, then press F10 "
                                "for one frame or F11 for a burst.")
                    # RenderDoc writes about 1 GB per frame. A file counts as saved once it stops growing.
                    previous, sizes = sizes, {path: stat.st_size for path, stat in session_frames().items()}
                    saved = sum(size > 0 and previous.get(path) == size for path, size in sizes.items())
                    if shown != (shown := (saved, saved < len(sizes))):
                        _status(output, "ready", "Saving the frame. Keep the game open." if shown[1] else
                                f"Saved {saved} frame{'s' * (saved != 1)}. Press F10 for another, or close the game.")
                    time.sleep(1)
            except BaseException:
                # The replay may still have the proxy open. Restore after it releases the files.
                game.wait()
                raise
        write_atomic(folder / "last_session.log", session_log())
        frames = [path for path, stat in sorted(session_frames().items(), key=lambda pair: pair[1].st_mtime)
                  if stat.st_size > 0]
        restored_ok = not any(read_file(client / relative) != data for relative, data in original.items())
        if staging != folder and frames:
            if _spawn_background_move(staging, folder, prefix, about):
                _status(output, "finished" if restored_ok else "error",
                        f"Saved {len(frames)} frame{'s' * (len(frames) != 1)}. They go to {folder} in the background. "
                        f"Your files were restored — you can launch the next replay now."
                        if restored_ok else
                        "The replay closed. Files changed outside this capture and those edits were preserved.",
                        capture=folder / frames[-1].name)
                return
            _status(output, "ready", f"Moving {len(frames)} frame{'s' * (len(frames) != 1)} to {folder}.")
            try:
                frames = move_staged_frames(staging, folder, prefix, about)
            except OSError as error:
                frames = [frame for frame in frames if frame.exists()] + list(folder.glob(f"{prefix}*.rdc"))
                for frame in frames:
                    write_atomic(frame.with_suffix(".json"), about)
                _status(output, "error", f"Could not move every frame to {folder} ({error}). "
                        f"The rest are in {staging}. Your files were restored.")
                return
        else:
            for frame in frames:
                write_atomic(frame.with_suffix(".json"), about)
        if not restored_ok:
            _status(output, "error", "The replay closed. Files changed outside this capture and those edits were preserved.")
        elif frames:
            _status(output, "finished", f"Saved {', '.join(path.name for path in frames)}. Your files were restored.",
                    capture=frames[-1])
        elif ready:
            _status(output, "error", "The replay closed without a saved frame. Your files were restored.")
        else:
            _status(output, "error", "RenderDoc did not load before the replay closed. Your files were restored.")


def run_plain(client: Path, replay: Path, output: Path, mod_out: Path) -> None:
    """Open a replay normally after a capture session that was cut short left its files behind."""
    with mutation_lock(str(client), str(mod_out)), profile_lock(client):
        ensure_wot_not_running()
        _recover_stashed_mods(client)
        ProfileTransaction(client, {DLL, INI}, pending_name=REPLAY_PENDING).recover()
        open_replay(client, replay)
        _status(output, "finished", "Replay opened. The prior files were restored.")


if __name__ == "__main__":
    if len(sys.argv) == 6 and sys.argv[1] == "--move-staged":
        staging_dir, dest_dir, session_prefix, meta_path = (
            Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], Path(sys.argv[5])
        )
        try:
            about_bytes = meta_path.read_bytes()
            move_staged_frames(staging_dir, dest_dir, session_prefix, about_bytes)
        finally:
            meta_path.unlink(missing_ok=True)
        raise SystemExit(0)
    parser = argparse.ArgumentParser(description=__doc__)
    for label in ("game", "replay", "status", "out_dir"):
        parser.add_argument(label, type=Path)
    parser.add_argument("--config", type=Path, help="saved desktop preferences for this capture")
    parser.add_argument("--capture", type=Path, metavar="FOLDER", help="save F10 frames here")
    parser.add_argument("--without-mods", action="store_true")
    args = parser.parse_args()
    if args.capture:
        # The detached process can start after the user has switched modes.
        from textures.scripts.app_paths import is_developer_mode

        try:
            cfg = json.loads(args.config.read_text(encoding="utf-8-sig")) if args.config else None
        except (OSError, ValueError):
            cfg = None
        if not is_developer_mode(cfg):
            parser.error("Developer mode is off")
    try:
        if args.capture:
            run_capture(args.game, args.replay, args.status, args.out_dir, args.capture, mods=not args.without_mods)
        else:
            run_plain(args.game, args.replay, args.status, args.out_dir)
    except Exception as error:
        _status(args.status, "error", str(error))
        raise SystemExit(1) from error
