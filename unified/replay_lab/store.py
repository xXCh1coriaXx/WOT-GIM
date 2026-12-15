"""Host-side store for WOT G.I.M Replay Lab (.wotreplay metadata, listing, and direct launch)."""

from __future__ import annotations

import json
import math
import os
import re
import stat
import struct
import subprocess
import tempfile
import threading
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Tuple

from textures.scripts import app_paths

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
            from textures.scripts.wot_discovery import scan_vehicle_catalog  # noqa: PLC0415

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


_REPLAY_META_LOCK = threading.Lock()
_REPLAY_META_MEM_MAX = 2048
_REPLAY_META_DISK_MAX = 4096
_REPLAY_META_MEM: "OrderedDict[Tuple[str, int, int], Dict[str, Any]]" = OrderedDict()
_REPLAY_DISK_LOADED_PATH: str | None = None
_REPLAY_DISK_DATA: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()


def _replay_meta_cache_path() -> Path:
    if os.environ.get("WOT_GIM_REPLAY_LAB_DIR"):
        return Path(os.environ["WOT_GIM_REPLAY_LAB_DIR"]) / "replay_meta_cache.json"
    if os.environ.get(app_paths.DATA_DIR_ENV, "").strip() or app_paths.is_installed():
        return Path(app_paths.resolve_data_root()) / "replay_meta_cache.json"
    return replay_lab_dir() / "replay_meta_cache.json"


def _should_persist_replays(replays_dir: Path) -> bool:
    if os.environ.get("WOT_GIM_REPLAY_LAB_DIR") or os.environ.get(app_paths.DATA_DIR_ENV, "").strip():
        return True
    tmp = os.path.normcase(os.path.abspath(tempfile.gettempdir()))
    norm = os.path.normcase(os.path.abspath(str(replays_dir)))
    return not (norm == tmp or norm.startswith(tmp + os.sep))


def _replay_disk_key(filename: str, size: int, mtime_ns: int) -> str:
    return f"{filename}\0{size}\0{mtime_ns}"


def _load_replay_disk_locked(cache_file: Path) -> None:
    global _REPLAY_DISK_LOADED_PATH
    key_path = str(cache_file)
    if _REPLAY_DISK_LOADED_PATH == key_path:
        return
    _REPLAY_DISK_LOADED_PATH = key_path
    _REPLAY_DISK_DATA.clear()
    if not cache_file.is_file():
        return
    try:
        raw = json.loads(cache_file.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("version") != 1:
            return
        entries = raw.get("entries")
        if not isinstance(entries, dict):
            return
        for k, v in list(entries.items())[-_REPLAY_META_DISK_MAX:]:
            if isinstance(k, str) and isinstance(v, dict):
                _REPLAY_DISK_DATA[k] = v
    except (OSError, ValueError, TypeError):
        pass


def _save_replay_disk_locked(cache_file: Path) -> None:
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        while len(_REPLAY_DISK_DATA) > _REPLAY_META_DISK_MAX:
            _REPLAY_DISK_DATA.popitem(last=False)
        payload = {"version": 1, "entries": dict(_REPLAY_DISK_DATA)}
        fd, tmp_path = tempfile.mkstemp(prefix=".replay_meta_", suffix=".tmp", dir=str(cache_file.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, separators=(",", ":"))
            os.replace(tmp_path, cache_file)
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
    except OSError:
        pass


def clear_replay_metadata_cache() -> None:
    global _REPLAY_DISK_LOADED_PATH
    with _REPLAY_META_LOCK:
        _REPLAY_META_MEM.clear()
        _REPLAY_DISK_DATA.clear()
        _REPLAY_DISK_LOADED_PATH = None
        _listed_metadata.cache_clear()
        try:
            cache_file = _replay_meta_cache_path()
            if cache_file.is_file():
                cache_file.unlink()
        except OSError:
            pass


@lru_cache(maxsize=2048)  # bounded LRU; full folder persists across restarts via replay_meta_cache.json
def _listed_metadata(path: Path, size: int, _mtime_ns: int) -> Dict[str, Any]:
    return _parse_metadata(path, size)


def list_client_replays_page(game_dir: str, limit: int = 100, offset: int = 0) -> Tuple[List[Dict[str, Any]], int]:
    """Scan <game_dir>/replays/*.wotreplay newest-first, returning (page, total). limit=0 returns all."""
    if not game_dir:
        return [], 0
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
        return [], 0
    total = len(candidates)
    candidates.sort(key=lambda pair: pair[0].st_mtime_ns, reverse=True)
    if offset > 0:
        candidates = candidates[offset:]
    if limit > 0:
        candidates = candidates[:limit]

    use_disk = _should_persist_replays(replays_dir)
    cache_file = _replay_meta_cache_path()
    if use_disk:
        with _REPLAY_META_LOCK:
            _load_replay_disk_locked(cache_file)

    out: List[Dict[str, Any]] = []
    disk_dirty = False
    new_disk_entries: List[Tuple[str, Dict[str, Any]]] = []

    for info, entry in candidates:
        mem_key = (entry.name, info.st_size, info.st_mtime_ns)
        metadata: Dict[str, Any] | None = None
        with _REPLAY_META_LOCK:
            cached_mem = _REPLAY_META_MEM.get(mem_key)
            if cached_mem is not None:
                _REPLAY_META_MEM.move_to_end(mem_key)
                metadata = {**cached_mem, "path": str(entry)}
            elif use_disk:
                dkey = _replay_disk_key(entry.name, info.st_size, info.st_mtime_ns)
                cached_disk = _REPLAY_DISK_DATA.get(dkey)
                if cached_disk is not None:
                    _REPLAY_DISK_DATA.move_to_end(dkey)
                    metadata = {**cached_disk, "path": str(entry)}
                    _REPLAY_META_MEM[mem_key] = metadata
                    _REPLAY_META_MEM.move_to_end(mem_key)
                    while len(_REPLAY_META_MEM) > _REPLAY_META_MEM_MAX:
                        _REPLAY_META_MEM.popitem(last=False)

        if metadata is None:
            try:
                metadata = _parse_metadata(entry, info.st_size)
            except OSError:
                metadata = _parse_metadata(entry, 0)
            with _REPLAY_META_LOCK:
                _REPLAY_META_MEM[mem_key] = metadata
                _REPLAY_META_MEM.move_to_end(mem_key)
                while len(_REPLAY_META_MEM) > _REPLAY_META_MEM_MAX:
                    _REPLAY_META_MEM.popitem(last=False)
            if use_disk:
                dkey = _replay_disk_key(entry.name, info.st_size, info.st_mtime_ns)
                compact = {k: v for k, v in metadata.items() if k != "path"}
                new_disk_entries.append((dkey, compact))
                disk_dirty = True

        out.append({**metadata, "mtime": info.st_mtime})

    if use_disk and disk_dirty:
        with _REPLAY_META_LOCK:
            _load_replay_disk_locked(cache_file)
            for dkey, compact in new_disk_entries:
                _REPLAY_DISK_DATA[dkey] = compact
                _REPLAY_DISK_DATA.move_to_end(dkey)
            _save_replay_disk_locked(cache_file)

    return out, total


def list_client_replays(game_dir: str, limit: int = 100, offset: int = 0) -> List[Dict[str, Any]]:
    """Scan <game_dir>/replays/*.wotreplay newest-first and parse metadata. A limit of 0 lists them all."""
    replays, _total = list_client_replays_page(game_dir, limit=limit, offset=offset)
    return replays


def is_wot_running(*, lightweight: bool = False) -> bool:
    """Keep replay status available if Windows process enumeration is unavailable."""
    from unified import running_instances
    try:
        return running_instances.is_wot_running(lightweight=lightweight)
    except RuntimeError:
        return False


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
