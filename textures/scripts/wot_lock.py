"""Cross-process exclusion for client and shared build output mutations."""

from contextlib import contextmanager, ExitStack
import hashlib
import msvcrt
import os
import tempfile

from unified.core.errors import BusyError


@contextmanager
def mutation_lock(game_dir: str, out_dir: str, *extra_dirs: str):
    """Serialize mutations sharing any locked client, output, or storage directory across processes."""
    keys = sorted({
        os.path.normcase(os.path.realpath(os.path.abspath(path)))
        for path in (game_dir, out_dir, *extra_dirs)
        if path
    })
    with ExitStack() as stack:
        for key in keys:
            digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
            lock = stack.enter_context(open(os.path.join(tempfile.gettempdir(), f"wot-gim-{digest}.lock"), "a+b"))
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as err:
                raise BusyError("Another WOT G.I.M operation is using this client or output directory") from err
            def unlock(handle=lock):
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            stack.callback(unlock)
        yield


# Staging files our builders create in the output folder; an interrupted build leaves them behind.
_BUILD_TEMP_FILES = ((".tank-", ".wotmod.tmp"), (".unified-core-", ".tmp"), (".camera-studio-", ".tmp"))


def remove_stale_build_temp_files(out_dir: str) -> list:
    """Delete our leftover staging files from `out_dir`. Call it only while holding `mutation_lock`.

    Matches only the exact prefix and suffix of our own files, regular files only, no recursion.
    Files that can't be deleted are skipped. Returns the removed paths.
    """
    removed = []
    try:
        entries = list(os.scandir(out_dir))
    except OSError:
        return removed
    for entry in entries:
        if not any(entry.name.startswith(p) and entry.name.endswith(s) for p, s in _BUILD_TEMP_FILES):
            continue
        try:
            if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                continue
            os.remove(entry.path)
            removed.append(entry.path)
        except OSError:
            continue
    return removed
