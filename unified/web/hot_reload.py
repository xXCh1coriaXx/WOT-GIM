"""In-place code reload: re-imports the app behind the running server, window and tray."""

import gc
import importlib
import os
import subprocess
import sys
import threading
import typing
from http.server import ThreadingHTTPServer
from typing import Any, Dict, Tuple

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_CODE_ROOTS = tuple(os.path.normcase(os.path.join(_REPO_ROOT, *rel)) + os.sep
                    for rel in (("unified",), ("textures",), ("shadows",), ("frame_inspector",)))
# Code that live objects depend on: the window, tray and server loop, or loaded DirectML models.
# Editing any of these needs a new process. desktop_shell is still re-imported for the new
# handlers; it is listed because the open window keeps running the copy it started with.
_PROCESS_FILES = tuple(os.path.normcase(os.path.join(_REPO_ROOT, *rel.split("/"))) for rel in (
    "client_manifest.json", "unified/web_gui.py", "unified/tray_gui.py", "unified/web/hot_reload.py", "unified/web/desktop_shell.py",
    "textures/scripts/dml_upscaler.py", "textures/scripts/fast_upscaler.py", "textures/scripts/hw_compute.py"))
_KEEP_FILES = frozenset(p for p in _PROCESS_FILES if not p.endswith("desktop_shell.py"))
_LOCK = threading.Lock()


class _ReloadBusy(RuntimeError):
    """A job is running, so its code cannot be replaced."""


def _process_stamp() -> Tuple[Any, ...]:
    stamps = []
    for path in _PROCESS_FILES:
        try:
            st = os.stat(path)
            stamps.append((st.st_mtime_ns, st.st_size))
        except OSError:
            stamps.append(None)
    return tuple(stamps)


_STARTUP_STAMP = _process_stamp()


def _app_modules() -> Dict[str, Any]:
    found = {}
    for name, mod in list(sys.modules.items()):
        path = getattr(mod, "__file__", None)
        if name == "__main__" or not isinstance(path, str):
            continue
        path = os.path.normcase(os.path.abspath(path))
        if path.startswith(_CODE_ROOTS) and path not in _KEEP_FILES:
            found[name] = mod
    return found


def _restore_modules(modules: Dict[str, Any]) -> None:
    for name in _app_modules():
        sys.modules.pop(name, None)
    sys.modules.update(modules)
    for name, mod in modules.items():
        parent, _, child = name.rpartition(".")
        if parent in sys.modules:
            setattr(sys.modules[parent], child, mod)


def _release(modules: Dict[str, Any]) -> None:
    """Free replaced modules and their package indexes, about 130 MB per reload."""
    for mod in modules.values():
        for value in list(vars(mod).values()):
            if hasattr(value, "cache_clear") and getattr(value, "__module__", None) == mod.__name__:
                value.cache_clear()
    modules["textures.scripts.wot_common"].clear_zip_toc_cache()
    # typing memoizes every Tuple[..., SomeClass], and a class keeps its whole module alive.
    for clear in getattr(typing, "_cleanups", ()):
        clear()
    modules.clear()
    gc.collect()


def _check_fresh_start() -> None:
    """Import the app in a throwaway process, so a restart never trades a working app for a broken one."""
    probe = subprocess.run(
        [sys.executable, "-c", "import unified.web_gui"], cwd=_REPO_ROOT,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if probe.returncode != 0:
        lines = probe.stderr.decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError(lines[-1] if lines else f"exit code {probe.returncode}")


def reload_app(server: ThreadingHTTPServer, config_path: str) -> bool:
    """Swap freshly imported code into server. False if the edits need a new process instead.

    Raises _ReloadBusy while a job runs, or whatever the new code raised on import. In both
    cases the old code stays in place and keeps serving.
    """
    with _LOCK:
        old_jobs = server.RequestHandlerClass.job_manager
        if old_jobs.is_running():
            raise _ReloadBusy
        if _process_stamp() != _STARTUP_STAMP:
            _check_fresh_start()
            return False
        old_modules = _app_modules()
        importlib.invalidate_caches()
        try:
            for name in old_modules:
                sys.modules.pop(name, None)
            # Requests and the window still running old code must exclude the new code's writes, so
            # both share the old locks. This one is set first: other modules import it by name.
            importlib.import_module("textures.scripts.wot_discovery").CONFIG_IO_LOCK = old_modules["textures.scripts.wot_discovery"].CONFIG_IO_LOCK
            handler = importlib.import_module("unified.web.handler")
            shell = importlib.import_module("unified.web.desktop_shell")
            jobs = importlib.import_module("unified.web.jobs").JobManager()
            handler_cls = handler.make_handler(config_path, jobs)
            importlib.import_module("unified.setup_assistant")  # imported on first use, so check it loads now
            shell._GUI_STATE_LOCK = old_modules["unified.web.desktop_shell"]._GUI_STATE_LOCK
            # Last step that can fail: a job may have started during the import.
            if not old_jobs.retire():
                raise _ReloadBusy
        except BaseException:
            _restore_modules(old_modules)
            raise
        server.RequestHandlerClass = handler_cls
        rebind = getattr(server, "desktop_rebind_jobs", None)
        if rebind is not None:
            rebind(jobs)
        monitor = getattr(server, "auto_shutdown_monitor", None)
        if monitor is not None:
            monitor.stop()
            shell._attach_auto_shutdown(server, monitor._grace_sec)
        old_jobs.close_streams()
        _release(old_modules)
        return True
