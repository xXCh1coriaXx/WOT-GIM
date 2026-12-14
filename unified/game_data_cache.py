"""Track which installed water rules the EU client's vehicle cache can contain."""

import json
import stat
import time
import zipfile
from pathlib import Path

from shadows.build import write_atomic
from shadows.patch_water_effects import TRACKSLIP_WOTMOD_MEMBER
from textures.scripts.wot_common import CORE_WOTMOD

STOCK = "stock"
REFRESH_ERROR = "Couldn't refresh the game's data cache. Close World of Tanks and the launcher, then apply again."


def installed_override(mods_dir: str | Path) -> str:
    try:
        with zipfile.ZipFile(Path(mods_dir) / CORE_WOTMOD) as package:
            member = package.getinfo(TRACKSLIP_WOTMOD_MEMBER)
            return f"{member.CRC:08x}:{member.file_size}"
    except (OSError, KeyError, zipfile.BadZipFile):
        return STOCK


def _record_path(game_dir: str | Path) -> Path:
    return Path(game_dir) / ".shadow-port" / "data_cache.json"


def _read_record(game_dir: str | Path) -> tuple[str, str, int] | None:
    try:
        data = json.loads(_record_path(game_dir).read_bytes())
        version, override, since_ns = data["mods_version"], data["override"], data["since_ns"]
        if isinstance(version, str) and isinstance(override, str) and type(since_ns) is int and since_ns >= 0:
            return version, override, since_ns
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def _cache_mtime(cache: Path) -> int | None:
    try:
        info = cache.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISREG(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        return info.st_mtime_ns
    return None


def _stale(mtime: int, record: tuple[str, str, int] | None, version: str, override: str) -> bool:
    if record is None:
        return override != STOCK
    return record[:2] != (version, override) or mtime < record[2]


def is_stale(game_dir: str | Path, mods_version: str, override: str, *, previous_override: str = STOCK) -> bool:
    mtime = _cache_mtime(Path(game_dir) / "data.wgpdc")
    if mtime is None:
        return False
    record = _read_record(game_dir)
    return _stale(mtime, record, mods_version, override) or (record is None and previous_override != STOCK)


def _write_record(game_dir: str | Path, version: str, override: str, since_ns: int) -> None:
    data = {"mods_version": version, "override": override, "since_ns": since_ns}
    write_atomic(_record_path(game_dir), json.dumps(data).encode("utf-8"))


def remember_installed_override(game_dir: str | Path, mods_version: str, override: str) -> None:
    """Keep evidence of an untracked override before replacing or removing it."""
    if override != STOCK and _read_record(game_dir) is None:
        mtime = _cache_mtime(Path(game_dir) / "data.wgpdc")
        _write_record(game_dir, mods_version, override, max(time.time_ns(), (mtime or 0) + 1))


def refresh(game_dir: str | Path, mods_version: str, override: str, *, force: bool = False) -> bool:
    """Record the invalidation before deleting, so a failed deletion can be retried."""
    cache = Path(game_dir) / "data.wgpdc"
    try:
        mtime = _cache_mtime(cache)
        record = _read_record(game_dir)
        if record is None and override == STOCK and not force:
            return False
        if force or record is None or record[:2] != (mods_version, override):
            _write_record(game_dir, mods_version, override, max(time.time_ns(), (mtime or 0) + 1))
        if mtime is not None and (force or _stale(mtime, record, mods_version, override)):
            # Recheck the file type before deleting in case the path was replaced.
            if _cache_mtime(cache) is not None:
                cache.unlink(missing_ok=True)
                return True
        return False
    except OSError as err:
        raise RuntimeError(REFRESH_ERROR) from err


def restore_stock(game_dir: str | Path, mods_version: str) -> None:
    record = _read_record(game_dir)
    if record is not None and (record[1] != STOCK or is_stale(game_dir, mods_version, STOCK)):
        refresh(game_dir, mods_version, STOCK)
    _record_path(game_dir).unlink(missing_ok=True)
