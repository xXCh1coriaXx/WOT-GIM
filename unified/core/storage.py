
import ctypes
from ctypes import wintypes
import hashlib
import tempfile
import os
import shutil
import stat
import threading
from typing import Any, Callable, Sequence

from textures.scripts.app_paths import long_path
from textures.scripts.build_mod import (
    BuildCancelled,
)


from unified.core.config import (
    _emit,
)


_STORAGE_MIGRATE_KEYS = ("cache_dir", "out_dir")
_MIGRATION_FREE_MARGIN_BYTES = 512 * 1024 * 1024


def _is_link_or_junction(path: str) -> bool:
    if not path:
        return False
    abs_p = os.path.abspath(path)
    return os.path.islink(abs_p) or (
        os.path.exists(abs_p) and os.path.normcase(os.path.realpath(abs_p)) != os.path.normcase(long_path(abs_p))
    )


def _nearest_existing_parent(path: str) -> str:
    probe = os.path.abspath(path)
    while probe and not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            return ""
        probe = parent
    return probe


def _volume_mount_key(probe: str) -> str:
    """Return canonical volume root (handling Windows mount points) or drive fallback."""
    if os.name == "nt":
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            get_vol = kernel32.GetVolumePathNameW
            get_vol.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
            get_vol.restype = wintypes.BOOL
            buf = ctypes.create_unicode_buffer(max(len(probe) + 2, 260))
            if get_vol(probe, buf, len(buf)):
                return os.path.normcase(buf.value)
        except (OSError, AttributeError):
            pass
    drive = os.path.splitdrive(probe)[0]
    return os.path.normcase(drive) if drive else os.path.normcase(probe)


def _file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def migrate_storage_folders(
    old_paths: dict[str, Any],
    new_paths: dict[str, Any],
    *,
    move_files: bool = True,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Validate and optionally copy files from changed storage folders without deleting sources."""
    if cancel_event is not None and cancel_event.is_set():
        raise BuildCancelled()

    changed: list[tuple[str, str, str]] = []
    new_norms: dict[str, tuple[str, str]] = {}
    for key in _STORAGE_MIGRATE_KEYS:
        old_raw = str(old_paths.get(key) or "").strip()
        new_raw = str(new_paths.get(key) or "").strip()
        if not new_raw:
            raise ValueError(f"Destination path for {key} cannot be empty")
        new_abs = os.path.abspath(new_raw)
        if os.path.exists(new_abs) and not os.path.isdir(new_abs):
            raise ValueError(f"Destination for {key} is not a directory: {new_abs}")
        new_real_norm = os.path.normcase(os.path.realpath(new_abs))
        for prev_key, (prev_abs, prev_norm) in new_norms.items():
            if new_real_norm == prev_norm or new_real_norm.startswith(prev_norm + os.sep) or prev_norm.startswith(new_real_norm + os.sep):
                raise ValueError(f"Storage folders {prev_key} and {key} cannot overlap or nest ({prev_abs} <-> {new_abs})")
        new_norms[key] = (new_abs, new_real_norm)

        if not old_raw:
            continue
        old_abs = os.path.abspath(old_raw)
        old_real_norm = os.path.normcase(os.path.realpath(old_abs))
        if old_real_norm == new_real_norm:
            continue
        old_abs_norm = os.path.normcase(old_abs)
        new_abs_norm = os.path.normcase(new_abs)
        if (
            new_real_norm.startswith(old_real_norm + os.sep)
            or old_real_norm.startswith(new_real_norm + os.sep)
            or new_abs_norm.startswith(old_abs_norm + os.sep)
            or old_abs_norm.startswith(new_abs_norm + os.sep)
        ):
            raise ValueError(f"Destination and source cannot be nested for {key}: {old_abs} <-> {new_abs}")
        changed.append((key, old_abs, new_abs))

    changed_keys = [k for k, _, _ in changed]
    # A destination inside another source may itself be scheduled for deletion.
    for key, old_dir, _ in changed:
        source = os.path.normcase(os.path.realpath(old_dir))
        for other, (_, target) in new_norms.items():
            if other == key or os.path.splitdrive(source)[0] != os.path.splitdrive(target)[0]:
                continue
            if os.path.commonpath((source, target)) in (source, target):
                raise ValueError(f"Destination for {other} cannot overlap the source for {key}")
    if not move_files or not changed:
        return {
            "moved": False,
            "changed_keys": changed_keys,
            "copied_count": 0,
            "skipped_count": 0,
            "copied_bytes": 0,
            "copied_sources": [],
        }

    plan_groups: list[dict[str, Any]] = []
    copy_queue: list[tuple[dict[str, Any], str, str, str, int]] = []
    needed_by_mount: dict[str, tuple[str, int]] = {}
    skipped_count = 0

    for key, old_dir, new_dir in changed:
        group: dict[str, Any] = {"key": key, "src_root": old_dir, "dst_root": new_dir, "files": []}
        plan_groups.append(group)
        if not os.path.isdir(old_dir):
            continue
        probe = _nearest_existing_parent(new_dir)
        mount_key = _volume_mount_key(probe) if probe else ""
        for root, _dirs, filenames in os.walk(old_dir, followlinks=False):
            if cancel_event is not None and cancel_event.is_set():
                raise BuildCancelled()
            for fname in filenames:
                src_file = os.path.join(root, fname)
                if os.path.islink(src_file):
                    continue
                rel = os.path.relpath(src_file, old_dir)
                dst_file = os.path.join(new_dir, rel)
                src_size = os.path.getsize(src_file)
                if (
                    os.path.isfile(dst_file)
                    and not os.path.islink(dst_file)
                    and os.path.getsize(dst_file) == src_size
                    and _file_sha256(src_file) == _file_sha256(dst_file)
                ):
                    skipped_count += 1
                    group["files"].append((src_file, dst_file, src_size))
                    continue
                if os.path.lexists(dst_file):
                    # Planning happens before the first copy, so nothing has moved yet.
                    raise ValueError(
                        f"Cannot move storage: {dst_file} already exists and differs from {src_file}. "
                        "Rename or remove one of them, then try again."
                    )
                copy_queue.append((group, rel, src_file, dst_file, src_size))
                if probe:
                    prev_probe, prev_need = needed_by_mount.get(mount_key, (probe, 0))
                    needed_by_mount[mount_key] = (prev_probe, prev_need + src_size)

    for _mount_key, (probe, needed) in needed_by_mount.items():
        if needed <= 0:
            continue
        free_bytes = shutil.disk_usage(probe).free
        required = needed + _MIGRATION_FREE_MARGIN_BYTES
        if free_bytes < required:
            raise RuntimeError(
                f"Insufficient free space at {probe}: need {required} bytes "
                f"(including 512 MiB buffer), only {free_bytes} bytes available"
            )

    total_files = len(copy_queue)
    copied_count = 0
    copied_bytes = 0
    _emit(progress_cb, "migrate", 0, max(1, total_files), "Preparing storage migration")

    for idx, (group, rel, src_file, dst_file, src_size) in enumerate(copy_queue, 1):
        if cancel_event is not None and cancel_event.is_set():
            raise BuildCancelled()
        dst_parent = os.path.dirname(dst_file)
        os.makedirs(dst_parent, exist_ok=True)
        fd, tmp_dst = tempfile.mkstemp(prefix=".mig_", suffix=".tmp", dir=dst_parent)
        os.close(fd)
        try:
            shutil.copy2(src_file, tmp_dst)
            if cancel_event is not None and cancel_event.is_set():
                raise BuildCancelled()
            # A different writer can create the target after planning.
            if os.name == "nt":
                os.rename(tmp_dst, dst_file)
            else:
                os.link(tmp_dst, dst_file)
        finally:
            if os.path.exists(tmp_dst):
                try:
                    os.unlink(tmp_dst)
                except OSError:
                    pass
        if not os.path.isfile(dst_file) or os.path.getsize(dst_file) != src_size:
            raise RuntimeError(f"Copied file verification failed for {dst_file}")
        group["files"].append((src_file, dst_file, src_size))
        copied_count += 1
        copied_bytes += src_size
        _emit(progress_cb, "migrate", idx, total_files, f"Copied {rel}")

    if total_files == 0:
        _emit(progress_cb, "migrate", 1, 1, "No files needed copying")

    copied_sources = [g for g in plan_groups if g["files"]]
    return {
        "moved": True,
        "changed_keys": changed_keys,
        "copied_count": copied_count,
        "skipped_count": skipped_count,
        "copied_bytes": copied_bytes,
        "copied_sources": copied_sources,
    }


def _migration_version(path: str) -> tuple[int, ...]:
    info = os.stat(path, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or _is_link_or_junction(path):
        raise OSError(f"Unsafe storage migration path: {path}")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def finalize_storage_migration_cleanup(copied_sources: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Delete verified source files after migration, skipping symlink/junction source roots."""
    removed_count = 0
    removed_bytes = 0
    skipped_junctions: list[str] = []
    errors: list[str] = []

    for group in copied_sources or ():
        src_root = str(group.get("src_root") or "")
        if not src_root:
            continue
        if _is_link_or_junction(src_root):
            print(f"[MIGRATE] Skipping cleanup for symlink/junction source root: {src_root}")
            skipped_junctions.append(src_root)
            continue
        for src_file, dst_file, expected_size in group.get("files") or ():
            try:
                dst = _migration_version(dst_file)
                if dst[2] != expected_size:
                    errors.append(f"Destination verification failed before cleanup: {dst_file}")
                    continue
                src = _migration_version(src_file)
                if (
                    src[2] != expected_size
                    or src[:2] == dst[:2]
                    or _file_sha256(dst_file) != _file_sha256(src_file)
                    or dst != _migration_version(dst_file)
                    or src != _migration_version(src_file)
                ):
                    errors.append(f"Storage files changed or aliased, keeping source: {src_file}")
                    continue
                try:
                    os.unlink(src_file)
                except PermissionError:  # Windows read-only files
                    if os.name != "nt" or dst != _migration_version(dst_file) or src != _migration_version(src_file):
                        raise
                    os.chmod(src_file, stat.S_IWRITE)
                    os.unlink(src_file)
                removed_count += 1
                removed_bytes += expected_size
            except OSError as err:
                errors.append(f"Could not remove {src_file}: {err}")

        if os.path.isdir(src_root) and not _is_link_or_junction(src_root):
            for root, _dirs, _files in os.walk(src_root, topdown=False, followlinks=False):
                if os.path.islink(root):
                    continue
                try:
                    if not os.listdir(root):
                        os.rmdir(root)
                except OSError:
                    pass

    return {
        "removed_count": removed_count,
        "removed_bytes": removed_bytes,
        "skipped_junctions": skipped_junctions,
        "errors": errors,
    }
