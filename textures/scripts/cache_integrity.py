"""Find damaged texture-cache files and set them aside.

A cache PNG is damaged when it is empty, fails PNG chunk CRC/structure checks (truncated
or corrupted on disk), or its pixel size differs from the `_{W}x{H}.png` in its name.
Leftover staging files from killed builds are reported as temps. Damaged PNGs are only
ever moved to a quarantine folder (the next build remakes them); temps are deleted.
"""
from __future__ import annotations

import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Iterable

_SIZE_RE = re.compile(r"_(\d+)x(\d+)\.png$", re.IGNORECASE)


def is_staging_temp(name: str) -> bool:
    """Our own staging names: tank/camo `.texture-cache-*.png`, attachment `*.<thread>.tmp.png`, `*.tmp`."""
    low = name.lower()
    return (low.startswith(".texture-cache-") and low.endswith(".png")) or low.endswith(".tmp.png") or low.endswith(".tmp")


def check_png(path: str) -> str | None:
    """Why `path` is unusable as a cache entry, or None when it is fine."""
    from PIL import Image, UnidentifiedImageError

    try:
        if os.path.getsize(path) == 0:
            return "empty file"
        with Image.open(path) as image:
            size = image.size
            image.verify()
    except (OSError, SyntaxError, ValueError, UnidentifiedImageError) as err:
        return f"unreadable ({err})"
    match = _SIZE_RE.search(os.path.basename(path))
    if match and size != (int(match.group(1)), int(match.group(2))):
        return f"is {size[0]}x{size[1]}, its name says {match.group(1)}x{match.group(2)}"
    return None


def scan(cache_dirs: Iterable[str], progress_cb: Callable[[dict[str, Any]], None] | None = None,
         cancel_event: Any = None) -> dict[str, Any]:
    files: list[str] = []
    temps: list[str] = []
    for root in dict.fromkeys(os.path.abspath(d) for d in cache_dirs if d):
        if not os.path.isdir(root):
            continue
        for entry in os.scandir(root):
            if entry.is_symlink() or not entry.is_file():
                continue
            if is_staging_temp(entry.name):
                temps.append(entry.path)
            elif entry.name.lower().endswith(".png"):
                files.append(entry.path)
    damaged: list[dict[str, Any]] = []
    for index, path in enumerate(files, 1):
        if cancel_event is not None and cancel_event.is_set():
            from textures.scripts.dds_pipeline import BuildCancelled

            raise BuildCancelled()
        reason = check_png(path)
        if reason:
            damaged.append({"path": path, "reason": reason, "bytes": os.path.getsize(path)})
            print(f"[DAMAGED] {os.path.basename(path)}: {reason}")
        if progress_cb and (index % 25 == 0 or index == len(files)):
            progress_cb({"phase": "cache-check", "current": index, "total": len(files), "message": "Checking upscales"})
    return {"checked": len(files), "damaged": damaged, "temps": temps}


def quarantine(report: dict[str, Any], dest_root: str) -> dict[str, Any]:
    """Give each batch a unique timestamped folder and delete staging temps."""
    dest = None
    moved = 0
    for item in report["damaged"]:
        source = Path(item["path"])
        if not source.is_file():
            continue
        if dest is None:
            Path(dest_root).mkdir(parents=True, exist_ok=True)
            dest = Path(tempfile.mkdtemp(prefix=time.strftime("%Y%m%d-%H%M%S") + "-", dir=dest_root))
        target = dest / source.name
        suffix = 1
        while target.exists():
            target = dest / f"{suffix}-{source.name}"
            suffix += 1
        shutil.move(str(source), str(target))
        moved += 1
    removed = 0
    for path in report["temps"]:
        try:
            os.remove(path)
            removed += 1
        except OSError:
            pass
    return {"moved": moved, "removed_temps": removed, "dest": str(dest) if moved else ""}
