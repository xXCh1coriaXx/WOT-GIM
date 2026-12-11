"""Host-side store for WOT G.I.M Replay Lab (.wotreplay metadata, listing, and direct launch)."""

from __future__ import annotations

import json
import os
import re
import struct
import subprocess
from pathlib import Path
from typing import Any, Dict, List

WOTREPLAY_MAGIC = 0x11323212
WOTREPLAY_MAGIC_CURRENT = 0x11343212

BATTLE_TYPE_NAMES: Dict[int, str] = {
    1: "Random Battle",
    2: "Training",
    4: "Company",
    5: "Tournament",
    7: "Rated",
    13: "Grand Battle",
    16: "Skirmish",
    17: "Advance",
    20: "Global Map",
    24: "Ranked",
    27: "Frontline",
    29: "Steel Hunter",
    42: "Onslaught",
}


def replay_lab_dir() -> Path:
    """Return the Replay Lab data directory (respecting WOT_GIM_REPLAY_LAB_DIR override)."""
    override = os.environ.get("WOT_GIM_REPLAY_LAB_DIR")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return Path(base) / "WOT-GIM" / "replay_lab"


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
        "date_time": "",
        "battle_type": None,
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
        "date_time": date_time,
        "battle_type": battle_type,
        "valid": True,
    })
    return result


def extract_vehicle_dir(raw_vehicle: str) -> str:
    """Strip nation prefix ('uk-GB94_...' or 'uk:GB94_...') to get vehicle_dir."""
    text = str(raw_vehicle or "").strip()
    if not text:
        return ""
    m = re.match(r"^[a-zA-Z]+[-:](.+)$", text)
    return m.group(1) if m else text


def _clean_vehicle_fallback(vehicle_dir: str) -> str:
    text = re.sub(r"^[A-Za-z]+\d+_", "", vehicle_dir or "")
    return text.replace("_", " ").strip() or vehicle_dir


def enrich_client_replays(replays: List[Dict[str, Any]], game_dir: str) -> List[Dict[str, Any]]:
    """Enrich replay metadata with friendly vehicle names, tiers, nations, and battle types."""
    by_dir: Dict[str, Dict[str, Any]] = {}
    if game_dir:
        try:
            from wot_discovery import scan_vehicle_catalog  # noqa: PLC0415

            for item in scan_vehicle_catalog(game_dir):
                vdir = str(item.get("vehicle_dir") or "").casefold()
                if vdir:
                    by_dir.setdefault(vdir, item)
        except Exception:
            pass

    enriched: List[Dict[str, Any]] = []
    for r in replays:
        item = dict(r)
        vdir = extract_vehicle_dir(item.get("vehicle", ""))
        item["vehicle_dir"] = vdir
        cat = by_dir.get(vdir.casefold()) if vdir else None
        if cat:
            item["vehicle_display_name"] = cat.get("display_name") or _clean_vehicle_fallback(vdir)
            item["vehicle_nation"] = cat.get("nation") or ""
            item["vehicle_tier"] = cat.get("tier")
        else:
            item["vehicle_display_name"] = _clean_vehicle_fallback(vdir) if vdir else ""
            item["vehicle_nation"] = ""
            item["vehicle_tier"] = None
        bt = item.get("battle_type")
        try:
            bt_int = int(bt) if bt is not None else None
        except (TypeError, ValueError):
            bt_int = None
        item["battle_type_name"] = BATTLE_TYPE_NAMES.get(bt_int, "") if bt_int is not None else ""
        enriched.append(item)
    return enriched


def list_client_replays(game_dir: str, limit: int = 100) -> List[Dict[str, Any]]:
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


def launch_replay(game_dir: str, replay_path: str) -> Dict[str, Any]:
    """Launch WorldOfTanks.exe detached with the chosen .wotreplay file."""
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
    }
