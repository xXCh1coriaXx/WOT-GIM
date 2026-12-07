"""Cross-process exclusion for client and shared build output mutations."""

from contextlib import contextmanager, ExitStack
import hashlib
import msvcrt
import os
import tempfile


@contextmanager
def mutation_lock(game_dir: str, out_dir: str):
    """Serialize mutations sharing either the client or output directory across processes."""
    keys = sorted({os.path.normcase(os.path.realpath(os.path.abspath(path))) for path in (game_dir, out_dir)})
    with ExitStack() as stack:
        for key in keys:
            digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
            lock = stack.enter_context(open(os.path.join(tempfile.gettempdir(), f"wot-gim-{digest}.lock"), "a+b"))
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as err:
                raise RuntimeError("Another WOT G.I.M operation is using this client or output directory") from err
            def unlock(handle=lock):
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            stack.callback(unlock)
        yield
