"""Host-side store for WOT G.I.M Replay Lab (.wotreplay metadata, scenes, captures, and jobs)."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

WOTREPLAY_MAGIC = 0x11323212
WOTREPLAY_MAGIC_CURRENT = 0x11343212
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")


def replay_lab_dir() -> Path:
    """Return the Replay Lab data directory (respecting WOT_GIM_REPLAY_LAB_DIR override)."""
    override = os.environ.get("WOT_GIM_REPLAY_LAB_DIR")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return Path(base) / "WOT-GIM" / "replay_lab"


def _scenes_file() -> Path:
    return replay_lab_dir() / "scenes.json"


def _captures_root() -> Path:
    return replay_lab_dir() / "captures"


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _validate_segment(value: str, label: str) -> str:
    text = str(value or "").strip()
    if (
        not text
        or text in (".", "..")
        or "/" in text
        or "\\" in text
        or ":" in text
        or "\x00" in text
        or not _SAFE_SEGMENT_RE.match(text)
    ):
        raise ValueError(f"Invalid {label}: {value!r}")
    return text


def parse_wotreplay_metadata(path: str) -> Dict[str, Any]:
    """Parse header + first JSON metadata block from a .wotreplay file."""
    p = Path(path)
    result: Dict[str, Any] = {
        "path": str(p),
        "filename": p.name,
        "size": 0,
        "map_name": "",
        "map_display_name": "",
        "vehicle": "",
        "replay_version": "",
        "client_build": "",
        "date_time": "",
        "battle_type": None,
        "combat_seconds": None,
        "valid": False,
    }
    try:
        st = p.stat()
        result["size"] = int(st.st_size)
        if st.st_size < 12:
            return result
        with p.open("rb") as fh:
            header = fh.read(8)
            if len(header) < 8:
                return result
            magic, block_count = struct.unpack("<II", header)
            if magic not in (WOTREPLAY_MAGIC, WOTREPLAY_MAGIC_CURRENT) or block_count < 1:
                return result
            len_bytes = fh.read(4)
            if len(len_bytes) < 4:
                return result
            (json_len,) = struct.unpack("<I", len_bytes)
            if json_len == 0 or json_len > st.st_size - 12 or json_len > 16 * 1024 * 1024:
                return result
            raw_json = fh.read(json_len)
            if len(raw_json) < json_len:
                return result
            if block_count > 1:
                try:
                    length_bytes = fh.read(4)
                    (length,) = struct.unpack("<I", length_bytes)
                    if 0 < length <= min(st.st_size - fh.tell(), 16 * 1024 * 1024):
                        detail = json.loads(fh.read(length))
                        if isinstance(detail, list) and detail and isinstance(detail[0], dict):
                            duration = detail[0].get("common", {}).get("duration")
                            if isinstance(duration, (int, float)) and 0 < duration <= 1800:
                                result["combat_seconds"] = duration
                except (ValueError, TypeError, AttributeError, struct.error):
                    pass  # Some recordings omit the results block.
        meta = json.loads(raw_json.decode("utf-8"))
        if not isinstance(meta, dict):
            return result
    except (OSError, ValueError, struct.error, UnicodeDecodeError):
        return result

    map_name = str(meta.get("mapName") or "")
    map_display = str(meta.get("mapDisplayName") or map_name or "")
    vehicle = str(meta.get("playerVehicle") or meta.get("vehicle") or "")
    replay_ver = str(
        meta.get("clientVersionFromExe")
        or meta.get("clientVersionFromXml")
        or meta.get("version")
        or ""
    )
    date_time = str(meta.get("dateTime") or "")
    battle_type = meta.get("battleType")

    result.update({
        "map_name": map_name,
        "map_display_name": map_display,
        "vehicle": vehicle,
        "replay_version": replay_ver,
        "client_build": str(meta.get("clientVersionFromXml") or ""),
        "date_time": date_time,
        "battle_type": battle_type,
        "valid": True,
    })
    return result


def _validate_vec3(raw: Any, label: str) -> List[float]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 3:
        raise ValueError(f"{label} must be a 3-element float sequence")
    out: List[float] = []
    for item in raw:
        try:
            val = float(item)
        except (TypeError, ValueError) as err:
            raise ValueError(f"{label} element must be numeric: {item!r}") from err
        if not math.isfinite(val):
            raise ValueError(f"{label} element must be finite: {item!r}")
        out.append(val)
    return out


def _validate_scene(scene_data: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(scene_data, dict):
        raise ValueError("scene_data must be a mapping")

    scene = dict(scene_data)
    raw_id = scene.get("id")
    if raw_id is None or str(raw_id).strip() == "":
        scene_id = f"scene_{uuid.uuid4().hex[:12]}"
    else:
        scene_id = _validate_segment(str(raw_id), "scene id")
    scene["id"] = scene_id

    try:
        time_sec = float(scene.get("time_sec", 0.0))
    except (TypeError, ValueError) as err:
        raise ValueError("time_sec must be numeric") from err
    if not math.isfinite(time_sec) or time_sec < 0.0:
        raise ValueError(f"time_sec must be >= 0, got {time_sec!r}")
    scene["time_sec"] = time_sec

    cam_raw = scene.get("camera")
    if cam_raw is None and ("pos" in scene or "ypr" in scene or "fov" in scene):
        cam_raw = {
            "pos": scene.pop("pos", None),
            "ypr": scene.pop("ypr", None),
            "fov": scene.pop("fov", None),
        }
    if not isinstance(cam_raw, dict):
        raise ValueError("scene camera must be a mapping with pos, ypr, and fov")

    pos = _validate_vec3(cam_raw.get("pos"), "camera.pos")
    ypr = _validate_vec3(cam_raw.get("ypr"), "camera.ypr")
    try:
        fov = float(cam_raw.get("fov"))
    except (TypeError, ValueError) as err:
        raise ValueError("camera.fov must be numeric") from err
    if not math.isfinite(fov) or not (0.1 < fov < 3.0):
        raise ValueError(f"camera.fov must be in (0.1, 3.0), got {fov!r}")

    scene["camera"] = {"pos": pos, "ypr": ypr, "fov": fov}

    replay_path = str(scene.get("replay_path") or "").strip()
    if replay_path:
        scene["replay_path"] = replay_path
        scene["replay_filename"] = Path(replay_path).name
        meta_keys = ("map_name", "map_display_name", "vehicle", "replay_version")
        if any(not str(scene.get(k) or "").strip() for k in meta_keys) and Path(replay_path).is_file():
            meta = parse_wotreplay_metadata(replay_path)
            if meta.get("valid"):
                for k in meta_keys:
                    if not str(scene.get(k) or "").strip() and meta.get(k):
                        scene[k] = meta[k]

    now = int(time.time())
    scene.setdefault("created_at", now)
    scene["updated_at"] = now
    return scene


def load_scenes() -> List[Dict[str, Any]]:
    """Load saved replay scenes from scenes.json (empty list if missing or invalid)."""
    path = _scenes_file()
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(raw, list):
        return [s for s in raw if isinstance(s, dict)]
    if isinstance(raw, dict) and isinstance(raw.get("scenes"), list):
        return [s for s in raw["scenes"] if isinstance(s, dict)]
    return []


def save_scenes(scenes: List[Dict[str, Any]]) -> None:
    """Validate and atomically persist scenes to scenes.json."""
    validated = [_validate_scene(s) for s in scenes]
    _atomic_write_json(_scenes_file(), {"version": 1, "scenes": validated})


def upsert_scene(scene_data: Dict[str, Any]) -> Dict[str, Any]:
    """Insert or update a scene in scenes.json and return the validated record."""
    validated = _validate_scene(scene_data)
    scenes = load_scenes()
    for idx, existing in enumerate(scenes):
        if existing.get("id") == validated["id"]:
            if "created_at" in existing and "created_at" not in scene_data:
                validated["created_at"] = existing["created_at"]
            scenes[idx] = validated
            break
    else:
        scenes.append(validated)
    _atomic_write_json(_scenes_file(), {"version": 1, "scenes": scenes})
    return validated


def delete_scene(scene_id: str, delete_captures: bool = False) -> bool:
    """Delete a scene by id (and optionally its capture directory). Returns True if found."""
    sid = _validate_segment(scene_id, "scene id")
    scenes = load_scenes()
    kept = [s for s in scenes if s.get("id") != sid]
    removed = len(kept) != len(scenes)
    if removed:
        _atomic_write_json(_scenes_file(), {"version": 1, "scenes": kept})
    if removed and delete_captures:
        cap_dir = (_captures_root() / sid).resolve()
        root = _captures_root().resolve()
        if cap_dir.parent == root and cap_dir.is_dir():
            shutil.rmtree(cap_dir, ignore_errors=True)
    return removed


def resolve_capture_path(scene_id: str, filename: str) -> Path:
    """Resolve a capture PNG path with strict path-traversal and .png-only guards."""
    sid = _validate_segment(scene_id, "scene id")
    fname = _validate_segment(filename, "filename")
    if not fname.lower().endswith(".png"):
        raise ValueError(f"Capture filename must end with .png: {filename!r}")
    root = _captures_root().resolve()
    target = (root / sid / fname).resolve()
    if target.parent.parent != root or target.parent.name != sid or target.name != fname:
        raise ValueError("Resolved capture path escapes captures directory")
    return target


def list_captures(scene_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """List PNG captures (optionally filtered to one scene_id), newest first."""
    root = _captures_root()
    if not root.is_dir():
        return []
    if scene_id is not None:
        sid = _validate_segment(scene_id, "scene id")
        dirs = [root / sid] if (root / sid).is_dir() else []
    else:
        dirs = [p for p in root.iterdir() if p.is_dir()]

    items: List[Dict[str, Any]] = []
    for folder in dirs:
        sid = folder.name
        for entry in folder.iterdir():
            if not entry.is_file() or not entry.name.lower().endswith(".png"):
                continue
            try:
                st = entry.stat()
            except OSError:
                continue
            meta = None
            sidecar = entry.with_suffix(".json")
            if sidecar.is_file():
                try:
                    meta = json.loads(sidecar.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    meta = None
            items.append({
                "scene_id": sid,
                "filename": entry.name,
                "path": str(entry),
                "size": int(st.st_size),
                "mtime": float(st.st_mtime),
                "meta": meta,
            })

    items.sort(key=lambda item: (item["mtime"], item["filename"]), reverse=True)
    return items


def delete_capture(scene_id: str, filename: str) -> bool:
    """Delete a capture PNG and its optional JSON sidecar. Returns True if PNG existed."""
    target = resolve_capture_path(scene_id, filename)
    existed = target.is_file()
    if existed:
        target.unlink()
    sidecar = target.with_suffix(".json")
    if sidecar.is_file():
        try:
            sidecar.unlink()
        except OSError:
            pass
    return existed


def list_client_replays(game_dir: str, limit: int = 40) -> List[Dict[str, Any]]:
    """Scan <game_dir>/replays/*.wotreplay newest-first and parse metadata."""
    if not game_dir:
        return []
    replays_dir = Path(game_dir) / "replays"
    if not replays_dir.is_dir():
        return []
    candidates: List[tuple[float, Path]] = []
    for entry in replays_dir.iterdir():
        if entry.is_file() and entry.name.lower().endswith(".wotreplay"):
            try:
                candidates.append((entry.stat().st_mtime, entry))
            except OSError:
                continue
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    if limit > 0:
        candidates = candidates[:limit]
    out: List[Dict[str, Any]] = []
    for mtime, entry in candidates:
        info = parse_wotreplay_metadata(str(entry))
        info["mtime"] = float(mtime)
        out.append(info)
    return out


def is_wot_running() -> bool:
    """Return True if WorldOfTanks.exe is currently running."""
    try:
        res = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq WorldOfTanks.exe", "/NH"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "worldoftanks.exe" in (res.stdout or "").lower()


def write_active_job(job: Dict[str, Any], *, directory: Path | None = None) -> Path:
    """Atomically write active_job.json into the Replay Lab directory."""
    if not isinstance(job, dict):
        raise ValueError("job must be a mapping")
    payload = dict(job)
    payload.setdefault("created_at", int(time.time()))
    job_path = (directory or replay_lab_dir()) / "active_job.json"
    _atomic_write_json(job_path, payload)
    return job_path


def launch_replay(game_dir: str, replay_path: str, job: Dict[str, Any]) -> Dict[str, Any]:
    """Write active_job.json and launch WorldOfTanks.exe detached with the replay file."""
    if is_wot_running():
        raise RuntimeError("WorldOfTanks.exe is already running; close the client before launching a replay")
    client_root = Path(game_dir)
    wot_exe = client_root / "win64" / "WorldOfTanks.exe"
    if not wot_exe.is_file():
        wot_exe = client_root / "WorldOfTanks.exe"
    if not wot_exe.is_file():
        raise FileNotFoundError(f"WorldOfTanks.exe not found under {game_dir}")

    replay = Path(replay_path)
    if replay.suffix.lower() != ".wotreplay":
        raise ValueError(f"Replay file must have .wotreplay extension: {replay_path}")
    if not replay.is_file():
        raise FileNotFoundError(f"Replay file not found: {replay_path}")

    payload = dict(job or {})
    payload.setdefault("replay_path", str(replay))
    payload.setdefault("replay_filename", replay.name)
    job_path = write_active_job(payload)

    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    proc = subprocess.Popen(
        [str(wot_exe), str(replay)],
        cwd=str(client_root),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )
    return {
        "ok": True,
        "pid": proc.pid,
        "exe": str(wot_exe),
        "replay_path": str(replay),
        "job_path": str(job_path),
    }
