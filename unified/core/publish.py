"""Install built packages into the client as one transaction.

Every replaced or removed package is first moved (same-volume rename) into
`<game>/mods/.wotgim_txn/<id>/`, and a journal records each step before it happens.
A failure, cancel or crash leaves the journal behind; `recover()` (run before every
mutating operation) then puts the client back exactly as it was before the apply.
The game reads only `mods/<version>/`, so the backup folder is never loaded.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from shadows.build import write_atomic
from textures.scripts.dds_pipeline import BuildCancelled
from textures.scripts.wot_common import (
    OWNED_META_ID_PREFIXES,
    read_wotmod_meta,
    validate_wotmod_archive,
    validate_wotmod_name,
    wotmod_meta_id,
)

TXN_DIR_NAME = ".wotgim_txn"
JOURNAL_NAME = "journal.json"
MANIFEST_REL = Path(".shadow-port") / "install_manifest.json"
_ATTACHMENTS_META_ID = "wotgim_attachments"
_COPY_CHUNK = 8 << 20


@dataclass(frozen=True)
class Package:
    name: str
    source: str
    owned: Callable[[str], bool]  # True when a file at that path is the package we may replace


def meta_owner(meta_id: str) -> Callable[[str], bool]:
    return lambda path: wotmod_meta_id(read_wotmod_meta(path)) == meta_id


def is_ours(path: str) -> bool:
    """Generic ownership for crash recovery: any WOT G.I.M meta id."""
    found = wotmod_meta_id(read_wotmod_meta(path)) or ""
    return found.startswith(OWNED_META_ID_PREFIXES) or found == _ATTACHMENTS_META_ID


def txn_root(mods_dir: str) -> Path:
    return Path(mods_dir).resolve().parent / TXN_DIR_NAME


def _is_regular(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def _copy_hashed(source: str, dest: str, cancel_event: threading.Event | None) -> str:
    digest = hashlib.sha256()
    with open(source, "rb") as src, open(dest, "wb") as dst:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise BuildCancelled()
            chunk = src.read(_COPY_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            dst.write(chunk)
        dst.flush()
        os.fsync(dst.fileno())
    return digest.hexdigest()


class PackageTransaction:
    def __init__(self, mods_dir: str):
        self.mods_dir = str(Path(mods_dir).resolve())
        self.root = txn_root(self.mods_dir)
        self.id = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
        self.backup_dir = self.root / self.id
        self.steps: list[dict[str, Any]] = []
        self.installed: dict[str, dict[str, Any]] = {}
        self.removed: list[str] = []

    def _write_journal(self) -> None:
        data = {"version": 1, "id": self.id, "mods_dir": self.mods_dir, "steps": self.steps}
        write_atomic(self.root / JOURNAL_NAME, json.dumps(data, indent=1).encode("utf-8"))

    def begin(self) -> None:
        if (self.root / JOURNAL_NAME).exists():
            raise RuntimeError("An earlier install was interrupted and must be rolled back first")
        self.backup_dir.mkdir(parents=True)
        self._write_journal()

    def install(self, package: Package, cancel_event: threading.Event | None = None) -> None:
        name = validate_wotmod_name(package.name)
        target = Path(self.mods_dir) / name
        if os.path.lexists(target) and not (_is_regular(target) and package.owned(str(target))):
            raise ValueError(f"{name} in {self.mods_dir} isn't a WOT G.I.M package, so it was left in place. "
                             "Move it out of the folder to install ours")
        fd, staged = tempfile.mkstemp(prefix=".sync_", suffix=".tmp", dir=self.mods_dir)
        os.close(fd)
        try:
            sha256 = _copy_hashed(package.source, staged, cancel_event)
            try:
                validate_wotmod_archive(staged)
            except ValueError as err:
                raise ValueError(f"{name} failed its integrity check, nothing was installed: {err}") from err
            if not package.owned(staged):
                raise ValueError(f"{package.source} isn't the expected WOT G.I.M package")
            if cancel_event is not None and cancel_event.is_set():
                raise BuildCancelled()
            # Back up only the original: a second step on the same name must not overwrite its backup.
            backup = _is_regular(target) and not (self.backup_dir / name).exists()
            self.steps.append({"kind": "install", "name": name, "backup": backup, "sha256": sha256})
            self._write_journal()
            if backup:
                os.replace(target, self.backup_dir / name)
            os.replace(staged, target)
        finally:
            try:
                os.unlink(staged)
            except FileNotFoundError:
                pass
        stat = target.stat()
        self.installed[name] = {"size": stat.st_size, "sha256": sha256,
                                "owner": wotmod_meta_id(read_wotmod_meta(str(target))) or ""}
        print(f"[SYNC] Installed {target}")

    def remove(self, name: str) -> None:
        """Move a package the caller has already proven ours out of the mods folder."""
        name = validate_wotmod_name(name)
        target = Path(self.mods_dir) / name
        if not _is_regular(target):
            return
        backup = not (self.backup_dir / name).exists()
        self.steps.append({"kind": "remove", "name": name, "backup": backup})
        self._write_journal()
        if backup:
            os.replace(target, self.backup_dir / name)
        else:
            target.unlink()  # our own file from an earlier step; the original is already backed up
        self.removed.append(name)
        print(f"[CLEANUP] Removed {name} from {self.mods_dir}")

    def commit(self) -> None:
        (self.root / JOURNAL_NAME).unlink(missing_ok=True)
        _discard_backups(self.root)

    def rollback(self) -> list[str]:
        return _rollback(self.root, self.mods_dir, self.id, self.steps)


def _discard_backups(root: Path) -> None:
    """Delete backup folders no journal refers to. Everything under `root` is ours by construction."""
    if not root.is_dir() or (root / JOURNAL_NAME).exists():
        return
    for entry in root.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry, ignore_errors=True)
        elif entry.name.endswith(".tmp"):
            entry.unlink(missing_ok=True)
    try:
        root.rmdir()
    except OSError:
        pass


def _installed_by_transaction(target: Path, installs: list[dict[str, Any]]) -> bool:
    if not installs or not _is_regular(target):
        return False
    if "sha256" not in installs[-1]:  # Older journals only recorded package ownership indirectly.
        return is_ours(str(target))
    # A crash can leave the preceding install in place after the next step was journaled.
    with target.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return any(step.get("sha256") == digest for step in installs)


def _rollback(root: Path, mods_dir: str, txn_id: str, steps: Sequence[dict[str, Any]]) -> list[str]:
    """Restore each original once. Keep the journal and unresolved backups on conflict."""
    backup_dir = root / txn_id
    restored: list[str] = []
    problems: list[str] = []
    by_name: dict[str, list[dict[str, Any]]] = {}
    for step in steps:
        name = validate_wotmod_name(step["name"])
        by_name.setdefault(os.path.normcase(name), []).append(step)
    for history in reversed(by_name.values()):
        name = history[0]["name"]
        target = Path(mods_dir) / name
        backup = backup_dir / name
        try:
            had_original = history[0].get("backup")
            if had_original and not os.path.lexists(backup):
                # The original never moved, or a previous rollback already restored it.
                continue
            if had_original and not _is_regular(backup):
                problems.append(f"Cannot restore non-regular backup {backup}")
                continue
            exists = os.path.lexists(target)
            installs = [s for s in history if s["kind"] == "install"]
            if exists and not _installed_by_transaction(target, installs):
                problems.append(f"{target} isn't ours any more or has changed; left in place")
                continue
            if had_original:
                os.replace(backup, target)
                restored.append(name)
            elif exists:
                target.unlink()
                restored.append(name)
        except OSError as err:
            problems.append(f"Could not restore {target}: {err}")
    if problems:
        raise RuntimeError("Rolling back the install was incomplete: " + "; ".join(problems))
    (root / JOURNAL_NAME).unlink(missing_ok=True)
    _discard_backups(root)
    return restored


def recover(mods_dir: str) -> list[str]:
    """Roll back an install interrupted by a crash or power loss. Returns log lines."""
    if not mods_dir:
        return []
    root = txn_root(mods_dir)
    journal = root / JOURNAL_NAME
    if not journal.is_file():
        _discard_backups(root)
        return []
    try:
        data = json.loads(journal.read_text(encoding="utf-8"))
        recorded_dir, txn_id, steps = data["mods_dir"], data["id"], data["steps"]
        if not isinstance(steps, list) or not isinstance(txn_id, str) or os.sep in txn_id or "/" in txn_id:
            raise ValueError("malformed journal")
    except (OSError, ValueError, KeyError, TypeError) as err:
        raise RuntimeError(f"The interrupted-install journal {journal} can't be read ({err}). "
                           f"Check {root} by hand before applying again.") from err
    restored = _rollback(root, recorded_dir, txn_id, steps)
    return [f"Rolled back an interrupted install in {recorded_dir}: restored {len(restored)} package(s)."]


def interrupted_install(game_dir: str) -> str | None:
    """Path of a leftover journal for this client, for status and verification."""
    journal = Path(game_dir) / "mods" / TXN_DIR_NAME / JOURNAL_NAME
    return str(journal) if journal.is_file() else None


# ----- install manifest (what the last applies put into the client) -----

def client_identity(game_dir: str) -> dict[str, str]:
    try:
        root = ET.parse(Path(game_dir) / "version.xml").getroot()
        return {key: (root.findtext(field) or "").strip()
                for key, field in (("version", "version"), ("build", "meta/client"), ("realm", "meta/realm"))}
    except (OSError, ET.ParseError):
        return {"version": "", "build": "", "realm": ""}


def read_manifest(game_dir: str) -> dict[str, Any] | None:
    try:
        data = json.loads((Path(game_dir) / MANIFEST_REL).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("packages"), dict):
        return None
    return data


def update_manifest(game_dir: str, mods_dir: str, installed: dict[str, dict[str, Any]],
                    removed: Sequence[str]) -> None:
    folder = Path(mods_dir).name
    previous = read_manifest(game_dir)
    packages = dict(previous["packages"]) if previous and previous.get("mods_folder") == folder else {}
    for name in removed:
        packages.pop(name, None)
    packages.update(installed)
    path = Path(game_dir) / MANIFEST_REL
    if not packages:
        path.unlink(missing_ok=True)
        return
    data = {"version": 1, "client": client_identity(game_dir), "mods_folder": folder,
            "updated": time.strftime("%Y-%m-%dT%H:%M:%S"), "packages": dict(sorted(packages.items()))}
    write_atomic(path, json.dumps(data, indent=1).encode("utf-8"))


# ----- the one install step both apply paths use -----

def publish(
    deployment: Any,
    packages: Sequence[Package],
    removals: Sequence[str] = (),
    *,
    force_refresh: bool = False,
    native: Callable[[], list[str]] | None = None,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Install `packages`, remove `removals`, refresh vehicle data and apply native files, or change nothing.

    `deployment` is a ClientDeploymentTarget. Ownership of `removals` is the caller's
    proof (sync cleanup rules); installs check `Package.owned` again on the live file.
    """
    from unified.core.planner import sweep_stale_sync_temps

    deployment.require_current(game_closed=True)
    logs = recover(deployment.mods_dir)
    os.makedirs(deployment.mods_dir, exist_ok=True)
    # Callers hold mutation_lock, so any staged copy left in the mods folder is from a dead run.
    sweep_stale_sync_temps(deployment.mods_dir, max_age_sec=0)
    deployment.remember_vehicle_data()
    txn = PackageTransaction(deployment.mods_dir)
    txn.begin()
    total = len(packages) + (1 if removals else 0) + (1 if native else 0)
    done = 0

    def step(message: str) -> None:
        nonlocal done
        done += 1
        if progress_cb:
            progress_cb({"phase": "install", "current": done, "total": total, "message": message})

    native_logs: list[str] = []
    refreshed = False
    try:
        for package in packages:
            deployment.require_current(game_closed=True)
            txn.install(package, cancel_event)
            step(package.name)
        if removals:
            deployment.require_current(game_closed=True)
            for name in removals:
                txn.remove(name)
            step("Cleanup")
        refreshed = deployment.refresh_vehicle_data(force=force_refresh)
        if native is not None:
            if cancel_event is not None and cancel_event.is_set():
                raise BuildCancelled()
            deployment.require_current(game_closed=True)
            native_logs = native()
            step("Game program")
    except BaseException:
        try:
            restored = txn.rollback()
            print(f"[ROLLBACK] Install stopped; restored {len(restored)} package(s). The game is as it was.")
        finally:
            try:
                deployment.refresh_vehicle_data()
            except Exception as err:  # the original error matters more
                print(f"[WARN] {err}")
        raise
    txn.commit()
    update_manifest(deployment.game_dir, deployment.mods_dir, txn.installed, txn.removed)
    return {"logs": logs, "installed": list(txn.installed), "removed": txn.removed,
            "data_cache_refreshed": refreshed, "native_logs": native_logs}


def plan_packages(plan: dict[str, Any], out_dir: str, specs: dict[str, dict[str, Any]]) -> list[Package]:
    """The packages a sync plan installs, in install order (core first), read from out_dir."""
    from textures.scripts.attachment_textures import ATTACHMENT_WOTMOD, is_attachment_archive
    from textures.scripts.wot_common import CAMOS_META_ID, CAMOS_WOTMOD, CORE_META_ID, CORE_WOTMOD, tank_meta_id
    from unified.replay_lab.package import REPLAY_STUDIO_WOTMOD, is_camera_studio_archive

    def at(name: str) -> str:
        return os.path.join(out_dir, name)

    packages: list[Package] = []
    if plan.get("core_build") or plan.get("core_sync"):
        packages.append(Package(CORE_WOTMOD, at(CORE_WOTMOD), meta_owner(CORE_META_ID)))
    for key in (*plan.get("tanks_build", ()), *plan.get("tanks_sync", ())):
        name = specs[key]["wotmod"]
        packages.append(Package(name, at(name), meta_owner(tank_meta_id(key))))
    if plan.get("camos_build") or plan.get("camos_sync"):
        packages.append(Package(CAMOS_WOTMOD, at(CAMOS_WOTMOD), meta_owner(CAMOS_META_ID)))
    if plan.get("attachments_action") in ("build", "sync"):
        packages.append(Package(ATTACHMENT_WOTMOD, at(ATTACHMENT_WOTMOD), is_attachment_archive))
    if plan.get("replay_studio_action") in ("build", "sync"):
        packages.append(Package(REPLAY_STUDIO_WOTMOD, at(REPLAY_STUDIO_WOTMOD), is_camera_studio_archive))
    return packages


def deploy_subjob(
    deployment: Any,
    out_dir: str,
    packages: Sequence[Package],
    *,
    plan: dict[str, Any] | None = None,
    depends_on: Sequence[str] = (),
    native: Callable[[], list[str]] | None = None,
    force_refresh: bool = False,
) -> tuple:
    """The single job step that installs everything built before it (skipped if any build failed)."""

    def _deploy(progress_cb: Any, cancel_event: threading.Event) -> dict[str, Any]:
        from unified.core.planner import _remove_files, sync_cleanup_names

        retired, removals = sync_cleanup_names(deployment.mods_dir, out_dir, plan) if plan else ([], [])
        res = publish(deployment, packages, removals, force_refresh=force_refresh, native=native,
                      cancel_event=cancel_event, progress_cb=progress_cb)
        _remove_files(out_dir, retired)
        for line in res["logs"]:
            print(line)
        for line in res["native_logs"]:
            print(f"[NATIVE] {line}")
        return res

    return ("Install into the game", "deploy", _deploy, {"exclusive": True, "depends_on": list(depends_on)})


def verify_installed(game_dir: str, mods_dir: str) -> dict[str, Any]:
    """Compare the client with the install manifest: interrupted installs, game updates, missing or changed packages.

    Works without out_dir, so it still checks the game after the output folder was cleared.
    Returns {"ok", "game_updated", "problems": [...], "detail"}.
    """
    from textures.scripts.verify_mod import sha256_file

    problems: list[str] = []
    if interrupted_install(game_dir):
        problems.append("An install was interrupted. The next Apply or Restore puts the previous files back")
    manifest = read_manifest(game_dir)
    if manifest is None:
        return {"ok": not problems, "game_updated": False, "problems": problems,
                "detail": "; ".join(problems) or "No install record yet. The next Apply creates it"}
    game_updated = False
    current = client_identity(game_dir)
    recorded = manifest.get("client") or {}
    if (recorded.get("version"), recorded.get("build")) != (current["version"], current["build"]):
        game_updated = True
        problems.append(f"The game was updated since the last Apply ({recorded.get('version') or 'unknown'} -> "
                        f"{current['version'] or 'unknown'}). Apply again")
    folder = Path(mods_dir).name if mods_dir else ""
    if manifest.get("mods_folder") != folder:
        game_updated = True
        problems.append(f"The game now loads mods from {folder or 'an unknown folder'}, not "
                        f"{manifest.get('mods_folder')}. Apply again")
    else:
        for name, facts in manifest["packages"].items():
            path = Path(mods_dir) / name
            if not _is_regular(path):
                problems.append(f"{name} is missing from the game")
            elif path.stat().st_size != facts.get("size") or sha256_file(str(path)) != facts.get("sha256"):
                problems.append(f"{name} was changed or damaged after it was installed")
    count = len(manifest["packages"])
    return {"ok": not problems, "game_updated": game_updated, "problems": problems,
            "detail": "; ".join(problems) or f"{count} installed package(s) match what was installed"}
