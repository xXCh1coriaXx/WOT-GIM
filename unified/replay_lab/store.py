"""Host-side store for WOT G.I.M Replay Lab (.wotreplay metadata, listing, and direct launch)."""

from __future__ import annotations

import json
import math
import os
import re
import stat
import struct
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List

WOTREPLAY_MAGIC = 0x11323212
WOTREPLAY_MAGIC_CURRENT = 0x11343212

# The game's ARENA_BONUS_TYPE numbers, which is what a replay stores as battleType.
BATTLE_TYPE_NAMES: Dict[int, str] = {
    1: "Random Battle", 46: "Random Battle",
    2: "Training",
    4: "Tournament", 14: "Tournament", 15: "Tournament", 31: "Tournament",
    5: "Clan Battle",
    7: "Team Battle",
    9: "Special Event", 26: "Special Event", 33: "Special Event", 106: "Special Event",
    13: "Global Map",
    20: "Skirmish",
    21: "Advance",
    22: "Ranked",
    24: "Grand Battle", 25: "Grand Battle",
    27: "Frontline", 28: "Frontline",
    29: "Steel Hunter", 30: "Steel Hunter", 34: "Steel Hunter", 35: "Steel Hunter",
    37: "Recon Mission",
    38: "Topography",
    39: "Art of Strategy", 40: "Art of Strategy", 41: "Art of Strategy",
    42: "Arcade Cabinet",
    43: "Onslaught", 47: "Onslaught", 48: "Onslaught", 49: "Onslaught",
    100: "Story Mode", 104: "Story Mode",
    101: "Halloween", 102: "Halloween", 103: "Halloween",
    107: "Last Stand", 108: "Last Stand", 109: "Last Stand",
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
    try:
        info = p.stat()
        return _parse_metadata(p, info.st_size if stat.S_ISREG(info.st_mode) else 0)
    except OSError:
        return _parse_metadata(p, 0)


def _read_json_block(fh, size: int) -> Any:
    """The JSON block at the file position, or None when its length doesn't fit the file."""
    (json_len,) = struct.unpack("<I", fh.read(4))
    if json_len == 0 or json_len > size - fh.tell() or json_len > 16 * 1024 * 1024:
        return None
    return json.loads(fh.read(json_len).decode("utf-8"))


def _battle_result(block: Any) -> Dict[str, Any] | None:
    """The player's result from the second block, which a replay only has if the battle was played to the end."""
    try:
        personal = block[0]["personal"]
        mine = [entry for key, entry in personal.items() if key != "avatar"]
        winner = int(block[0]["common"]["winnerTeam"])
        return {
            "outcome": "draw" if winner == 0 else "win" if winner == int(mine[0]["team"]) else "loss",
            "damage": sum(int(entry["damageDealt"]) for entry in mine),
            "kills": sum(int(entry["kills"]) for entry in mine),
            "mastery": max(int(entry["markOfMastery"]) for entry in mine),  # 0 none, 1 third class ... 4 Ace Tanker
        }
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return None


def _parse_metadata(p: Path, size: int) -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "path": str(p),
        "filename": p.name,
        "size": size,
        "map_name": "",
        "map_display_name": "",
        "vehicle": "",
        "replay_version": "",
        "date_time": "",
        "battle_type": None,
        "result": None,
        "valid": False,
    }
    try:
        if size < 12:
            return result
        with p.open("rb") as fh:
            header = fh.read(8)
            if len(header) < 8:
                return result
            magic, block_count = struct.unpack("<II", header)
            if magic not in (WOTREPLAY_MAGIC, WOTREPLAY_MAGIC_CURRENT) or block_count < 1:
                return result
            meta = _read_json_block(fh, size)
            if not isinstance(meta, dict):
                return result
            if block_count > 1:
                try:
                    result["result"] = _battle_result(_read_json_block(fh, size))
                except (ValueError, struct.error, RecursionError):
                    pass  # a damaged result must not hide the replay
    except (ValueError, struct.error, RecursionError):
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
    if not isinstance(battle_type, (int, float, str)) or (
            isinstance(battle_type, float) and not math.isfinite(battle_type)):
        battle_type = None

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
        except (TypeError, ValueError, OverflowError):
            bt_int = None
        item["battle_type_name"] = BATTLE_TYPE_NAMES.get(bt_int, "") if bt_int is not None else ""
        enriched.append(item)
    return enriched


@lru_cache(maxsize=20000)  # a full folder can hold thousands, and reading them again takes seconds
def _listed_metadata(path: Path, size: int, _mtime_ns: int) -> Dict[str, Any]:
    return _parse_metadata(path, size)


def list_client_replays(game_dir: str, limit: int = 100) -> List[Dict[str, Any]]:
    """Scan <game_dir>/replays/*.wotreplay newest-first and parse metadata. A limit of 0 lists them all."""
    if not game_dir:
        return []
    replays_dir = Path(game_dir) / "replays"
    candidates: List[tuple[os.stat_result, Path]] = []
    try:
        with os.scandir(replays_dir) as entries:
            for entry in entries:
                if not entry.name.casefold().endswith(".wotreplay"):
                    continue
                try:
                    info = entry.stat()
                except OSError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    candidates.append((info, Path(entry.path)))
    except OSError:
        return []
    candidates.sort(key=lambda pair: pair[0].st_mtime_ns, reverse=True)
    if limit > 0:
        candidates = candidates[:limit]
    out: List[Dict[str, Any]] = []
    for info, entry in candidates:
        try:
            metadata = _listed_metadata(entry, info.st_size, info.st_mtime_ns)
        except OSError:
            metadata = _parse_metadata(entry, 0)
        out.append({**metadata, "mtime": info.st_mtime})
    return out


def is_wot_running(*, lightweight: bool = False) -> bool:
    """Return True if WorldOfTanks.exe is currently running.

    ``lightweight`` is for status/display polling: one in-memory process snapshot, no tasklist subprocess.
    Anything that installs or mutates keeps the default tasklist check.
    """
    if lightweight:
        import running_instances
        try:
            return running_instances.is_process_running("WorldOfTanks.exe")
        except OSError:
            return False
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
