"""Standalone packager for the WOT G.I.M Camera Studio replay mod (wotgim_camera_studio.wotmod)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, Optional

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
for _extra in (
    os.path.join(REPO_ROOT, "textures", "scripts"),
    os.path.join(REPO_ROOT, "unified"),
    REPO_ROOT,
):
    if _extra not in sys.path:
        sys.path.insert(0, _extra)

import app_paths  # noqa: E402
from build_mod import BuildCancelled  # noqa: E402
from verify_mod import sha256_file  # noqa: E402
from wot_common import write_wotmod_stored  # noqa: E402

try:
    from garage_sync.py27_pyc import build_py27_exec_pyc  # noqa: E402
except ImportError:
    from unified.garage_sync.py27_pyc import build_py27_exec_pyc  # noqa: E402

try:
    from replay_lab import blast_wave, studio_art  # noqa: E402
except ImportError:
    from unified.replay_lab import blast_wave, studio_art  # noqa: E402

REPLAY_STUDIO_WOTMOD = "wotgim_camera_studio.wotmod"
REPLAY_STUDIO_META_ID = "local.wotgim.camera_studio"
REPLAY_CAM_MOD_ENTRY = "res/scripts/client/gui/mods/mod_wotgim_replay_cam.pyc"
STUDIO_PACKAGE = "res/scripts/client/gui/mods/wotgim_studio"
STUDIO_SCRIPTS = ("__init__.py", "effects.py", "film.py", "motion.py", "options.py", "panel.py", "path.py",
                  "tabs.py", "tank.py")


@lru_cache(maxsize=256)
def _cached_file_fingerprint(norm_path: str, size: int, mtime_ns: int) -> Dict[str, Any]:
    return {"size": size, "sha256": sha256_file(norm_path)}


def _file_fingerprint(path: str) -> Any:
    try:
        st = os.stat(path)
        norm = os.path.normcase(os.path.abspath(path))
        return _cached_file_fingerprint(norm, st.st_size, st.st_mtime_ns)
    except OSError:
        return None


def camera_studio_signature(game_dir: Optional[str] = None) -> str:
    """Return a deterministic 16-hex-char fingerprint of all Camera Studio sources and art inputs."""
    relatives = (
        "unified/replay_lab/mod_wotgim_replay_cam.py",
        "unified/replay_lab/blast_wave.py",
        "unified/replay_lab/studio_art.py",
        "unified/replay_lab/package.py",
        "unified/garage_sync/py27_pyc.py",
        *(f"unified/replay_lab/studio/{name}" for name in STUDIO_SCRIPTS),
    )
    sources = {rel: _file_fingerprint(os.path.join(REPO_ROOT, rel)) for rel in relatives}
    payload = {
        "sources": sources,
        "has_windows_font": bool(studio_art.WINDOWS_FONT.is_file()),
        "blast_wave": blast_wave.source_fingerprint(game_dir),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]


@lru_cache(maxsize=256)
def _cached_meta_xml(norm_path: str, size: int, mtime_ns: int) -> Optional[str]:
    try:
        with zipfile.ZipFile(norm_path, "r") as zf:
            return zf.read("meta.xml").decode("utf-8", errors="ignore")
    except (OSError, KeyError, zipfile.BadZipFile):
        return None


def _read_meta_xml(path: str | Path) -> Optional[str]:
    try:
        st = os.stat(path)
        norm = os.path.normcase(os.path.abspath(str(path)))
        return _cached_meta_xml(norm, st.st_size, st.st_mtime_ns)
    except OSError:
        return None


def is_camera_studio_archive(path: str | Path) -> bool:
    """Return True if `path` is a .wotmod owned by WOT G.I.M Camera Studio."""
    meta_xml = _read_meta_xml(path)
    return meta_xml is not None and f"<id>{REPLAY_STUDIO_META_ID}</id>" in meta_xml


def camera_studio_archive_matches(path: str | Path, game_dir: Optional[str] = None) -> bool:
    """Return True if `path` is an owned Camera Studio archive matching current sources."""
    meta_xml = _read_meta_xml(path)
    if meta_xml is None or f"<id>{REPLAY_STUDIO_META_ID}</id>" not in meta_xml:
        return False
    return f"[studio-sig:{camera_studio_signature(game_dir)}]" in meta_xml


def _emit(progress_cb: Optional[Callable[[Dict[str, Any]], None]], current: int, total: int, message: str) -> None:
    if progress_cb is not None:
        progress_cb({"phase": "replay_studio", "current": current, "total": total, "message": message})


def build_camera_studio_wotmod(
    out_dir: str | Path,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    game_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Build standalone uncompressed wotgim_camera_studio.wotmod into `out_dir`."""
    out_path = Path(out_dir) / REPLAY_STUDIO_WOTMOD
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists() and not is_camera_studio_archive(out_path):
        raise ValueError(f"Refusing to overwrite an unrecognized archive: {out_path}")

    _emit(progress_cb, 0, 3, f"Compiling {REPLAY_STUDIO_WOTMOD}")
    entries: Dict[str, bytes] = {}
    mod_src_path = Path(REPO_ROOT) / "unified" / "replay_lab" / "mod_wotgim_replay_cam.py"
    entries[REPLAY_CAM_MOD_ENTRY] = build_py27_exec_pyc(
        mod_src_path.read_text(encoding="utf-8"),
        filename="mod_wotgim_replay_cam.py",
    )

    studio_dir = Path(REPO_ROOT) / "unified" / "replay_lab" / "studio"
    for name in STUDIO_SCRIPTS:
        if cancel_event is not None and cancel_event.is_set():
            raise BuildCancelled()
        src_text = (studio_dir / name).read_text(encoding="utf-8")
        entries[f"{STUDIO_PACKAGE}/{name}c"] = build_py27_exec_pyc(src_text, filename=f"wotgim_studio/{name}")

    _emit(progress_cb, 1, 3, "Generating Camera Studio textures, fonts & blast wave")
    entries.update(studio_art.entries())
    entries.update(blast_wave.entries(game_dir))

    sig = camera_studio_signature(game_dir)
    _emit(progress_cb, 2, 3, f"Writing {REPLAY_STUDIO_WOTMOD}")
    fd, staged = tempfile.mkstemp(prefix=".camera-studio-", suffix=".tmp", dir=str(out_path.parent))
    os.close(fd)
    try:
        size = write_wotmod_stored(
            staged,
            entries,
            meta={
                "id": REPLAY_STUDIO_META_ID,
                "version": app_paths.app_version(),
                "name": "WOT G.I.M Camera Studio",
                "description": f"Standalone Replay Free Camera & Camera Studio [studio-sig:{sig}]",
            },
        )
        if cancel_event is not None and cancel_event.is_set():
            raise BuildCancelled()
        os.replace(staged, out_path)
    finally:
        if os.path.exists(staged):
            try:
                os.unlink(staged)
            except OSError:
                pass

    _emit(progress_cb, 3, 3, f"Built {REPLAY_STUDIO_WOTMOD}")
    return {
        "wotmod": REPLAY_STUDIO_WOTMOD,
        "path": str(out_path),
        "size": size,
        "entries": len(entries),
        "signature": sig,
    }


def camera_studio_package_status(
    out_dir: str,
    mods_dir: str,
    config: Dict[str, Any],
    game_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Inspect build and client-sync status of wotgim_camera_studio.wotmod."""
    enabled = bool(config.get("replay_cam_enabled", True))
    resolved_game_dir = game_dir if game_dir is not None else config.get("game_dir")
    local = Path(out_dir) / REPLAY_STUDIO_WOTMOD
    installed_path = Path(mods_dir) / REPLAY_STUDIO_WOTMOD if mods_dir else None
    status: Dict[str, Any] = {
        "enabled": enabled,
        "wotmod": REPLAY_STUDIO_WOTMOD,
        "built": False,
        "installed": False,
        "synced": False,
        "size": 0,
        "action": "",
        "error": "",
    }
    if installed_path and installed_path.is_file():
        status["installed"] = is_camera_studio_archive(installed_path)
        if not status["installed"]:
            if enabled:
                status["error"] = f"An unowned package uses the name {REPLAY_STUDIO_WOTMOD}"
            return status

    if not enabled:
        if status["installed"]:
            status["action"] = "remove"
            status["size"] = installed_path.stat().st_size
        return status

    if local.is_file() and not is_camera_studio_archive(local):
        status["error"] = f"An unowned local package uses the name {REPLAY_STUDIO_WOTMOD}"
        return status

    built = local.is_file() and camera_studio_archive_matches(local, resolved_game_dir)
    status["built"] = built
    if local.is_file():
        status["size"] = local.stat().st_size
    elif status["installed"] and installed_path is not None:
        status["size"] = installed_path.stat().st_size

    same_dir = bool(
        mods_dir and os.path.normcase(os.path.abspath(str(out_dir))) == os.path.normcase(os.path.abspath(str(mods_dir)))
    )
    if not built:
        status["action"] = "build"
    elif mods_dir and not same_dir:
        if not status["installed"] or installed_path is None or sha256_file(str(local)) != sha256_file(str(installed_path)):
            status["action"] = "sync"

    status["synced"] = bool(built and (status["installed"] or same_dir) and not status["action"])
    return status


def sync_camera_studio_package(
    source: str | Path,
    mods_dir: str,
    cancel_event: Optional[threading.Event] = None,
) -> None:
    """Atomically copy an owned Camera Studio .wotmod into the client mods directory."""
    if cancel_event is not None and cancel_event.is_set():
        raise BuildCancelled()
    target = Path(mods_dir) / REPLAY_STUDIO_WOTMOD
    if target.is_file() and not is_camera_studio_archive(target):
        raise ValueError(f"An unowned package uses the name {REPLAY_STUDIO_WOTMOD}")
    if not is_camera_studio_archive(source):
        raise ValueError(f"Camera Studio archive is missing or unrecognized: {source}")
    if Path(source).resolve() != target.resolve():
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_dst = tempfile.mkstemp(prefix=".sync_", suffix=".tmp", dir=str(target.parent))
        os.close(fd)
        try:
            shutil.copyfile(str(source), tmp_dst)
            with open(tmp_dst, "rb+") as handle:
                handle.flush()
                os.fsync(handle.fileno())
            if cancel_event is not None and cancel_event.is_set():
                raise BuildCancelled()
            os.replace(tmp_dst, target)
        finally:
            if os.path.exists(tmp_dst):
                try:
                    os.unlink(tmp_dst)
                except OSError:
                    pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Build standalone wotgim_camera_studio.wotmod")
    parser.add_argument("--out", default=os.path.join(REPO_ROOT, "MOD"), help="Output directory for .wotmod")
    parser.add_argument("--game", default=None, help="Optional WoT client directory to include amplified shot blast wave")
    args = parser.parse_args()
    res = build_camera_studio_wotmod(args.out, game_dir=args.game)
    print(f"Built {res['path']} ({res['size']} bytes, {res['entries']} entries, sig={res['signature']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
