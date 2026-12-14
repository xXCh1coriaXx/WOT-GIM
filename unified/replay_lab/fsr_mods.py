"""Copy the player's own mods into the FSR replay copy for one run, and take exactly those copies out again.

The lab's preflight wants empty mod folders, so fsr_session.py copies them in after that check and removes
them when the session ends. A manifest next to the folders lists every copy, so an interrupted run can be
cleaned up later without touching anything else. Standard library only: fsr_session.py imports this inside
the lab's own Python context.
"""

import json
import shutil
from pathlib import Path

MANIFEST = "fsr-staged-mods.json"
CLIENT_MANIFEST = json.loads((Path(__file__).resolve().parents[2] / "client_manifest.json").read_text(encoding="utf-8"))
VERSION = CLIENT_MANIFEST["MOD_DIRECTORY"]
FOLDERS = ("mods", "res_mods")


def _manifest(client: Path) -> dict:
    try:
        data = json.loads((client / MANIFEST).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as err:
        raise ValueError(f"Can't read {client / MANIFEST}: {err}") from err
    if not isinstance(data, dict):
        raise ValueError(f"{client / MANIFEST} is damaged")
    return data


def _safe(relative: str) -> bool:
    parts = relative.split("/")
    return len(parts) >= 3 and parts[0] in FOLDERS and all(part not in ("", ".", "..") for part in parts)


def foreign_files(client: Path) -> list[str]:
    """Files in the copy's mod folders that no FSR run put there."""
    ours = set(_manifest(client))
    found = []
    for folder in FOLDERS:
        root = client / folder
        if root.is_dir():
            found += [path.relative_to(client).as_posix() for path in root.rglob("*")
                      if path.is_file() and path.relative_to(client).as_posix() not in ours]
    return sorted(found)


def stage(client: Path, live: Path, version: str) -> tuple[int, int]:
    """Copy live/<mods|res_mods>/<version> into the copy. Returns (files, bytes)."""
    plan = {}
    for folder in FOLDERS:
        source = live / folder / version
        if not source.is_dir():
            continue
        for path in sorted(source.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            relative = f"{folder}/{version}/{path.relative_to(source).as_posix()}"
            if (client / relative).exists():
                raise ValueError(f"The replay copy already has {relative}")
            plan[relative] = path
    sizes = {relative: path.stat().st_size for relative, path in plan.items()}
    # Written first, so a copy that stops halfway can still be taken out.
    (client / MANIFEST).write_text(json.dumps(sizes, indent=1), encoding="utf-8")
    for relative, path in plan.items():
        target = client / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        if target.stat().st_size != sizes[relative]:
            raise OSError(f"{relative} changed while it was copied")
    return len(plan), sum(sizes.values())


def unstage(client: Path) -> int:
    """Remove every copy the manifest lists, then the manifest. Returns how many files were removed."""
    listed = _manifest(client)
    removed = 0
    folders = set()
    for relative, size in listed.items():
        path = client / relative
        if not _safe(relative) or path.is_symlink() or not path.is_file():
            continue
        if path.stat().st_size == size:
            path.unlink()
            removed += 1
            folders.update(path.parents)
    for folder in sorted(folders, key=lambda p: len(p.parts), reverse=True):
        # Only folders a run created inside a version folder, and only when nothing else is left in them.
        if folder.is_relative_to(client) and len(folder.relative_to(client).parts) > 2:
            try:
                folder.rmdir()
            except OSError:
                pass
    (client / MANIFEST).unlink(missing_ok=True)
    return removed


def describe(files: int, size: int) -> str:
    return f"{files} mod files ({size / 1024 ** 3:.1f} GB)" if files else "no mod files"

