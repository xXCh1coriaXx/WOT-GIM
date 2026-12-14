"""Desktop WebView2 shell, single-instance activation, auto-shutdown, and GUI state."""

import ctypes
import hashlib
import http.client
import importlib
import json
import msvcrt
import os
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional

from textures.scripts.attachment_textures import DEFAULT_ATTACHMENT_CACHE_DIR
from textures.scripts.build_mod import DEFAULT_CACHE_DIR, DEFAULT_OUT_DIR
from textures.scripts.wot_discovery import DEFAULT_CONFIG_PATH, load_config, normalize_ui_prefs
from textures.scripts import app_paths
from textures.scripts import ov_upscaler
from unified.web.jobs import JobManager


STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "gui_static")
# This module only defines functions, so a restart must launch the entry script, not __file__.
_ASFW_ANY = -1
_MB_YESNO = 0x00000004
_MB_ICONWARNING = 0x00000030
_MB_DEFBUTTON2 = 0x00000100
_IDYES = 6
_SW_SHOW = 5
_SW_RESTORE = 9
_DESKTOP_APP_ID = "WotGim.Desktop.1"
_CLOSE_WHILE_JOB_PROMPT = "A build or verification job is still running. Cancel it and close WOT G.I.M?"
_CLOSE_WITH_UNSAVED_PROMPT = "You have unsaved configuration changes. Discard them and close WOT G.I.M?"
_DESKTOP_TITLE = "WOT G.I.M"
_DESKTOP_ICON = os.path.join(STATIC_DIR, "favicon.ico")
DESKTOP_ACTIVATE_PATH = "/api/desktop/activate"
# Set on the replacement process started by /api/restart: the PID it must outlive before binding.
RESTART_WAIT_ENV = "WOT_GIM_RESTART_WAIT_PID"
_RESTART_WAIT_TIMEOUT_SEC = 60.0
# Per-user GUI state that outlives the process: desktop window placement and the last open tab.
GUI_STATE_PATH = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "WOT-GIM", "gui_state.json")
_GUI_STATE_LOCK = threading.Lock()
_UI_TAB_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")


_FACADE_ENTRIES: List[tuple[Dict[str, Any], Dict[str, Any]]] = []


def _wg(name: str, default: Any) -> Any:
    """Resolve a symbol through whichever web_gui facade was monkeypatched by tests."""
    for g, orig in reversed(_FACADE_ENTRIES):
        if name in g and g[name] is not orig.get(name):
            return g[name]
    for mod_name in ("web_gui", "unified.web_gui", "unified_web_gui"):
        mod = sys.modules.get(mod_name)
        if mod is not None and hasattr(mod, name):
            return getattr(mod, name)
    return default


def _load_gui_state() -> Dict[str, Any]:
    path = _wg("GUI_STATE_PATH", GUI_STATE_PATH)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _update_gui_state(**changes: Any) -> None:
    """Merge changes into the state file, written atomically. Failures are logged, never raised."""
    path = _wg("GUI_STATE_PATH", GUI_STATE_PATH)
    with _GUI_STATE_LOCK:
        data = _load_gui_state()
        data.update(changes)
        tmp = f"{path}.{os.getpid()}.tmp"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
            os.replace(tmp, path)
        except OSError as err:
            print(f"[GUI] Could not save GUI state: {err}")
            try:
                os.remove(tmp)
            except OSError:
                pass


def _valid_ui_tab(tab: Any) -> bool:
    return isinstance(tab, str) and 0 < len(tab) <= 32 and set(tab) <= _UI_TAB_CHARS


def _spawn_replacement_gui() -> None:
    """Start a detached copy of this GUI with the same arguments; it waits for this process to exit."""
    env = dict(os.environ)
    env[RESTART_WAIT_ENV] = str(os.getpid())
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(
        # As a module: works from a source checkout without an install, and with the installer's ._pth.
        [sys.executable, "-m", "unified.web_gui", *sys.argv[1:]],
        cwd=os.getcwd(),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=flags,
    )


def _wait_for_process_exit(pid: int, timeout: float) -> bool:
    """Block until pid exits. True if it exited (or never existed), False on timeout."""
    if pid <= 0 or pid == os.getpid():
        return True
    if os.name == "nt":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
        kernel32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        kernel32.WaitForSingleObject.restype = ctypes.c_uint32
        kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
        synchronize = 0x00100000
        handle = kernel32.OpenProcess(synchronize, False, pid)
        if not handle:
            return True  # Already gone (or not ours to wait on).
        try:
            return kernel32.WaitForSingleObject(handle, int(max(0.0, timeout) * 1000)) == 0
        finally:
            kernel32.CloseHandle(handle)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            return True
        time.sleep(0.1)
    return False


def _runtime_paths(cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    default_ov = (
        app_paths.OV_CACHE_DIR
        if getattr(ov_upscaler, "_OV_CACHE_DIR_SET", False)
        else ov_upscaler.OV_CACHE_DIR
    )
    resolved = app_paths.resolve_storage_paths(
        cfg,
        default_out_dir=_wg("DEFAULT_OUT_DIR", DEFAULT_OUT_DIR),
        default_cache_dir=_wg("DEFAULT_CACHE_DIR", DEFAULT_CACHE_DIR),
        default_ov_cache_dir=default_ov,
    )
    if os.path.normcase(os.path.abspath(resolved["cache_dir"])) == os.path.normcase(os.path.abspath(DEFAULT_CACHE_DIR)):
        resolved["attachment_cache_dir"] = DEFAULT_ATTACHMENT_CACHE_DIR
    return resolved


def _resolve_initial_dir(initial_dir: str) -> str:
    expanded = os.path.expandvars(initial_dir.strip()) if isinstance(initial_dir, str) and initial_dir.strip() else ""
    return expanded if (expanded and os.path.isdir(expanded)) else ""


def _run_tk_file_dialog(dialog_attr: str, initial_dir: str, **kwargs: Any) -> str:
    try:
        import tkinter as tk  # noqa: PLC0415
        from tkinter import filedialog  # noqa: PLC0415
    except ImportError as err:
        raise RuntimeError("Picker is unavailable in this environment") from err
    root = tk.Tk()
    try:
        root.withdraw()
        root.attributes("-topmost", True)
        directory = _resolve_initial_dir(initial_dir)
        if directory:
            kwargs["initialdir"] = directory
        selected = getattr(filedialog, dialog_attr)(**kwargs)
        return os.path.normpath(selected) if selected else ""
    finally:
        root.destroy()


def _tk_browse_folder(initial_dir: str = "", title: str = "Select Folder") -> str:
    return _run_tk_file_dialog("askdirectory", initial_dir, title=title or "Select Folder")


def _browse_replay_file(initial_dir: str = "") -> str:
    """Open a native file picker for .wotreplay files via tkinter."""
    return _run_tk_file_dialog(
        "askopenfilename",
        initial_dir,
        title="Select World of Tanks Replay",
        filetypes=[("World of Tanks Replay", "*.wotreplay"), ("All Files", "*.*")],
    )


class AutoShutdownMonitor:
    """Shuts down the local server when no browser tab or active job remains."""

    def __init__(
        self,
        server: ThreadingHTTPServer,
        job_mgr: JobManager,
        *,
        grace_sec: float = 5.0,
        initial_timeout_sec: float = 60.0,
    ) -> None:
        self._server = server
        self._job_mgr = job_mgr
        self._grace_sec = max(0.05, float(grace_sec))
        self._initial_timeout_sec = max(0.05, float(initial_timeout_sec))
        self._lock = threading.Lock()
        self._timer: Optional[threading.Timer] = None
        self._had_client = False
        self._stopped = False
        self._job_mgr._on_activity_change = self.refresh
        self.refresh()

    def refresh(self) -> None:
        with self._lock:
            if self._stopped:
                return
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            if self._job_mgr.subscriber_count() > 0:
                self._had_client = True
                return
            if self._job_mgr.is_running():
                return
            delay = self._grace_sec if self._had_client else self._initial_timeout_sec
            timer = threading.Timer(delay, self._trigger_shutdown)
            timer.daemon = True
            self._timer = timer
            timer.start()

    def _trigger_shutdown(self) -> None:
        with self._lock:
            if self._stopped:
                return
            if self._job_mgr.subscriber_count() > 0 or self._job_mgr.is_running():
                return
            self._stopped = True
            self._timer = None
        self._server.shutdown()

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None


class _LocalHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"
    # Set by desktop mode to the window's focus callback; served at DESKTOP_ACTIVATE_PATH.
    desktop_activate: Optional[Callable[[], bool]] = None
    # Set by desktop mode so /api/shutdown closes the window instead of leaving it on a dead server.
    desktop_quit: Optional[Callable[[], None]] = None
    # Set by desktop mode so /api/browse-folder uses pywebview's folder dialog.
    desktop_browse_folder: Optional[Callable[[str, str], str]] = None
    # Set by desktop mode so /api/replay-lab/browse-replay uses pywebview's open-file dialog.
    desktop_browse_file: Optional[Callable[[str], str]] = None
    # Set by web_gui.main: swaps in edited code without a new process. False means a restart is needed.
    reload_app: Optional[Callable[[], bool]] = None
    # Set by desktop mode so an in-place reload points the window at the new job manager.
    desktop_rebind_jobs: Optional[Callable[[JobManager], None]] = None
    # Updated by POST /api/ui-state {"dirty": bool} and read by DesktopWindowShell.on_closing.
    has_unsaved_edits: bool = False

    def server_close(self) -> None:
        monitor = getattr(self, "auto_shutdown_monitor", None)
        if monitor is not None:
            monitor.stop()
            self.auto_shutdown_monitor = None
        super().server_close()
        guard = getattr(self, "workspace_guard", None)
        if guard is not None:
            self.workspace_guard = None
            guard.seek(0)
            msvcrt.locking(guard.fileno(), msvcrt.LK_UNLCK, 1)
            guard.close()


class WorkspaceAlreadyOpen(RuntimeError):
    def __init__(self, port: Optional[int]) -> None:
        self.port = port
        address = f" at http://127.0.0.1:{port}/" if port is not None else ""
        super().__init__(f"WOT G.I.M is already using this configuration{address}")


def start_server(
    port: int = 8742,
    config_path: str = DEFAULT_CONFIG_PATH,
    *,
    auto_shutdown_grace: Optional[float] = None,
    initial_timeout_sec: float = 60.0,
) -> tuple[ThreadingHTTPServer, int]:
    """Bind ThreadingHTTPServer strictly to 127.0.0.1, auto-incrementing up to +20 if busy."""
    workspace = os.path.normcase(os.path.realpath(os.path.abspath(config_path)))
    digest = hashlib.sha256(workspace.encode("utf-8")).hexdigest()
    lock_path = os.path.join(tempfile.gettempdir(), f"wot-gim-gui-{digest}.lock")
    guard = os.fdopen(os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_BINARY), "r+b")
    guard.seek(0)
    try:
        msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError as err:
        with guard:
            guard.seek(1)
            try:
                existing_port = int(guard.read(5))
            except (OSError, ValueError):
                existing_port = 0
        raise WorkspaceAlreadyOpen(existing_port if 0 < existing_port <= 65535 else None) from err
    try:
        guard.seek(1)
        guard.truncate()
        from unified.web.handler import make_handler
        job_mgr = JobManager()
        handler_cls = make_handler(config_path, job_mgr)
        last_err: Optional[OSError] = None
        for candidate in range(port, min(port + 21, 65536)):
            try:
                server = _LocalHTTPServer(("127.0.0.1", candidate), handler_cls)
            except OSError as err:
                last_err = err
                continue
            try:
                guard.seek(1)
                guard.write(str(server.server_port).encode("ascii"))
                guard.flush()
            except OSError:
                server.server_close()
                raise
            server.workspace_guard = guard
            if auto_shutdown_grace is not None:
                server.auto_shutdown_monitor = AutoShutdownMonitor(
                    server,
                    job_mgr,
                    grace_sec=auto_shutdown_grace,
                    initial_timeout_sec=initial_timeout_sec,
                )
            return server, server.server_port
        raise RuntimeError(f"Could not bind to a loopback port starting at {port}: {last_err}")
    except BaseException:
        guard.close()
        raise


def _open_ui(url: str, app_window: bool) -> None:
    if app_window:
        try:
            from unified import tray_gui  # noqa: PLC0415

            tray_gui.open_app_window(url)
            return
        except Exception:
            pass
    webbrowser.open(url)


def _attach_auto_shutdown(server: ThreadingHTTPServer, grace_sec: float) -> None:
    server.auto_shutdown_monitor = AutoShutdownMonitor(
        server, server.RequestHandlerClass.job_manager, grace_sec=grace_sec
    )


class _WindowPlacement(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint), ("flags", ctypes.c_uint), ("showCmd", ctypes.c_uint),
                ("ptMinPosition", ctypes.c_long * 2), ("ptMaxPosition", ctypes.c_long * 2),
                ("rcNormalPosition", ctypes.c_long * 4)]


def _restores_to_maximized(hwnd: Optional[int]) -> bool:
    """For a minimized window: True if restoring it would maximize it (WPF_RESTORETOMAXIMIZED)."""
    if not hwnd:
        return False
    placement = _WindowPlacement()
    placement.length = ctypes.sizeof(_WindowPlacement)
    try:
        if not _win_user32().GetWindowPlacement(ctypes.c_void_p(hwnd), ctypes.byref(placement)):
            return False
    except Exception:
        return False
    return bool(placement.flags & 0x2)


def _win_user32() -> Any:
    from ctypes import wintypes  # noqa: PLC0415

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.IsIconic.argtypes = [ctypes.c_void_p]
    user32.IsIconic.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
    user32.AllowSetForegroundWindow.restype = wintypes.BOOL
    user32.MessageBoxW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
    user32.MessageBoxW.restype = ctypes.c_int
    return user32


def _load_desktop_backend() -> Optional[Any]:
    """Return the pywebview module if a WebView2 desktop window can run, else None."""
    try:
        import webview  # noqa: PLC0415
        from webview.platforms import winforms  # noqa: PLC0415
    except Exception as err:  # ImportError, or pythonnet/.NET failing to load
        print(f"[GUI] Desktop window unavailable ({type(err).__name__}: {err}); using a browser window instead")
        return None
    # Without WebView2, pywebview silently falls back to MSHTML (IE), which cannot run the UI.
    if getattr(winforms, "renderer", None) != "edgechromium":
        print("[GUI] Desktop window unavailable (Microsoft Edge WebView2 runtime not found); using a browser window instead")
        return None
    return webview


def _confirm_close_while_job_running(hwnd: Optional[int]) -> bool:
    flags = _MB_YESNO | _MB_ICONWARNING | _MB_DEFBUTTON2
    return _win_user32().MessageBoxW(hwnd, _CLOSE_WHILE_JOB_PROMPT, _DESKTOP_TITLE, flags) == _IDYES


def _confirm_close_with_unsaved_edits(hwnd: Optional[int]) -> bool:
    flags = _MB_YESNO | _MB_ICONWARNING | _MB_DEFBUTTON2
    return _win_user32().MessageBoxW(hwnd, _CLOSE_WITH_UNSAVED_PROMPT, _DESKTOP_TITLE, flags) == _IDYES


class DesktopWindowShell:
    """Owns the pywebview window: focus requests, close confirmation and tray actions.

    In desktop mode the process lives until this window closes, which replaces
    AutoShutdownMonitor, so an SSE reconnect (e.g. a page reload) cannot stop the server.
    """

    def __init__(
        self,
        job_mgr: JobManager,
        *,
        fallback_open: Callable[[], None],
        fallback_quit: Callable[[], None],
        confirm: Callable[[Optional[int]], bool] = _confirm_close_while_job_running,
        has_unsaved: Optional[Callable[[], bool]] = None,
        confirm_unsaved: Callable[[Optional[int]], bool] = _confirm_close_with_unsaved_edits,
        config_path: str = DEFAULT_CONFIG_PATH,
        tray_enabled: bool = False,
    ) -> None:
        self._job_mgr = job_mgr
        self._fallback_open = fallback_open
        self._fallback_quit = fallback_quit
        self._confirm = confirm
        self._has_unsaved = has_unsaved or (lambda: False)
        self._confirm_unsaved = confirm_unsaved
        self._config_path = config_path
        self._tray_enabled = bool(tray_enabled)
        self._force_quit = False
        self._lock = threading.Lock()
        self._window: Any = None
        self._hwnd: Optional[int] = None
        self._closing = False

    def _read_ui_prefs(self) -> Dict[str, Any]:
        if not self._config_path or not os.path.isfile(self._config_path):
            return normalize_ui_prefs(None)
        try:
            return normalize_ui_prefs(load_config(self._config_path).get("ui"))
        except Exception:
            return normalize_ui_prefs(None)

    def attach(self, window: Any) -> None:
        with self._lock:
            self._window = window
        window.events.before_show += self._capture_hwnd
        window.events.before_show += self._maybe_restore_placement
        window.events.closing += self.on_closing

    def rebind_jobs(self, job_mgr: JobManager) -> None:
        self._job_mgr = job_mgr

    def detach(self) -> None:
        with self._lock:
            self._window = None
            self._hwnd = None

    def _capture_hwnd(self, window: Any) -> None:
        # before_show runs on the GUI thread, where WinForms allows reading Handle.
        try:
            hwnd = int(window.native.Handle.ToInt64())
        except Exception:
            return
        with self._lock:
            self._hwnd = hwnd

    def _maybe_restore_placement(self, window: Any) -> None:
        if not self._read_ui_prefs().get("remember_window", True):
            return
        self._restore_placement(window)

    @staticmethod
    def _restore_placement(window: Any) -> None:
        """before_show handler (GUI thread): reopen where the window was last closed.

        WinForms bounds are physical pixels, so they round-trip exactly. A rectangle that no
        longer overlaps a connected screen enough to grab the title bar is ignored.
        """
        saved = _load_gui_state().get("window")
        if not isinstance(saved, dict):
            return
        try:
            x, y, width, height = (int(saved[key]) for key in ("x", "y", "width", "height"))
        except (KeyError, TypeError, ValueError):
            return
        if width < 200 or height < 150:
            return
        try:
            from System.Drawing import Rectangle  # noqa: PLC0415 - loaded by pywebview's WinForms backend
            from System.Windows.Forms import FormStartPosition, FormWindowState, Screen  # noqa: PLC0415

            form = window.native
            rect = Rectangle(x, y, width, height)
            title_bar = Rectangle(x, y, width, 40)
            visible = (Rectangle.Intersect(screen.WorkingArea, title_bar) for screen in Screen.AllScreens)
            if not any(part.Width >= 120 and part.Height >= 20 for part in visible):
                return
            form.StartPosition = FormStartPosition.Manual
            form.Bounds = rect
            if saved.get("maximized") is True:
                form.WindowState = FormWindowState.Maximized
        except Exception as err:
            print(f"[GUI] Could not restore the window position: {err}")

    def _save_placement(self, window: Any) -> None:
        """Record the restored (un-maximized) bounds and whether the window was maximized."""
        if not self._read_ui_prefs().get("remember_window", True):
            return
        try:
            from System.Windows.Forms import FormWindowState  # noqa: PLC0415

            form = window.native
            state = form.WindowState
            bounds = form.Bounds if state == FormWindowState.Normal else form.RestoreBounds
            maximized = state == FormWindowState.Maximized
            if state == FormWindowState.Minimized:
                maximized = _wg("_restores_to_maximized", _restores_to_maximized)(self._hwnd)
            placement = {"x": int(bounds.X), "y": int(bounds.Y), "width": int(bounds.Width),
                         "height": int(bounds.Height), "maximized": bool(maximized)}
        except Exception as err:
            print(f"[GUI] Could not read the window position: {err}")
            return
        if placement["width"] > 0 and placement["height"] > 0:
            _update_gui_state(window=placement)

    def on_closing(self, window: Any = None) -> bool:
        """pywebview closing handler, run on the GUI thread. False keeps the window open."""
        ui = self._read_ui_prefs()
        if not self._force_quit and self._tray_enabled and ui.get("minimize_to_tray"):
            with self._lock:
                current = window if window is not None else self._window
            if current is not None:
                if ui.get("remember_window", True):
                    self._save_placement(current)
                try:
                    current.hide()
                except Exception as err:
                    print(f"[GUI] Could not hide the desktop window: {err}")
            return False
        if self._job_mgr.is_running():
            with self._lock:
                hwnd = self._hwnd
            if not self._confirm(hwnd):
                with self._lock:
                    self._force_quit = False
                return False
        if self._has_unsaved():
            with self._lock:
                hwnd = self._hwnd
            if not self._confirm_unsaved(hwnd):
                with self._lock:
                    self._force_quit = False
                return False
        with self._lock:
            self._closing = True
            current = window if window is not None else self._window
        if current is not None and ui.get("remember_window", True):
            self._save_placement(current)
        # Refuse new jobs and cancel a running one. The caller of webview.start()
        # then waits in JobManager.shutdown() until the job stops at a safe point.
        self._job_mgr.close_admission()
        return True

    def browse_folder(self, initial_dir: str = "", title: str = "Select Folder") -> str:
        """Open pywebview folder picker dialog on the attached window."""
        del title
        with self._lock:
            window = self._window
        if window is None:
            return _tk_browse_folder(initial_dir)
        import webview  # noqa: PLC0415

        dialog_type = getattr(webview, "FOLDER_DIALOG", None)
        if dialog_type is None and hasattr(webview, "FileDialog"):
            dialog_type = webview.FileDialog.FOLDER
        directory = _resolve_initial_dir(initial_dir)
        result = window.create_file_dialog(dialog_type, directory=directory)
        if isinstance(result, (list, tuple)) and result:
            return str(result[0])
        if isinstance(result, str):
            return result
        return ""

    def browse_file(self, initial_dir: str = "") -> str:
        """Open pywebview file picker dialog for .wotreplay files on the attached window."""
        with self._lock:
            window = self._window
        if window is None:
            return _browse_replay_file(initial_dir)
        import webview  # noqa: PLC0415

        dialog_type = getattr(webview, "OPEN_DIALOG", None)
        if dialog_type is None and hasattr(webview, "FileDialog"):
            dialog_type = webview.FileDialog.OPEN
        directory = _resolve_initial_dir(initial_dir)
        result = window.create_file_dialog(
            dialog_type,
            directory=directory,
            allow_multiple=False,
            file_types=("World of Tanks Replay (*.wotreplay)", "All files (*.*)"),
        )
        if isinstance(result, (list, tuple)) and result:
            return os.path.normpath(str(result[0]))
        if isinstance(result, str) and result:
            return os.path.normpath(result)
        return ""

    def activate(self) -> bool:
        """Bring the window to the front from any thread. False once closing has begun.

        Before the window exists there is nothing to focus: the new window takes focus itself.
        """
        with self._lock:
            if self._closing:
                return False
            if self._window is None:
                return True
        threading.Thread(target=self._bring_to_front, name="gui-activate", daemon=True).start()
        return True

    def _bring_to_front(self) -> None:
        with self._lock:
            window, hwnd = self._window, self._hwnd
        if window is None:
            return
        try:
            if hwnd:
                user32 = _wg("_win_user32", _win_user32)()
                user32.ShowWindow(hwnd, _SW_RESTORE if user32.IsIconic(hwnd) else _SW_SHOW)
                user32.SetForegroundWindow(hwnd)
            else:
                window.restore()
                window.show()
        except Exception as err:
            print(f"[GUI] Could not focus the desktop window: {err}")

    def open_ui(self) -> None:
        """Tray "Open": focus the window, or open a browser window after a fallback."""
        with self._lock:
            has_window = self._window is not None
        if has_window:
            self.activate()
        else:
            self._fallback_open()

    def quit(self) -> None:
        """Tray "Quit": close the window through on_closing, so a running job still asks first."""
        with self._lock:
            self._force_quit = True
            window = self._window
        if window is None:
            self._fallback_quit()
        else:
            window.destroy()


def _activate_running_window(port: int, timeout: float = 3.0) -> Optional[int]:
    """Ask the instance on port to focus its desktop window. Returns the HTTP status or None."""
    if os.name == "nt":
        try:
            # This launcher holds the user's foreground right; hand it to the running instance.
            _wg("_win_user32", _win_user32)().AllowSetForegroundWindow(_ASFW_ANY)
        except Exception:
            pass
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("POST", DESKTOP_ACTIVATE_PATH, body=b"{}", headers={"Content-Type": "application/json"})
        return conn.getresponse().status
    except (OSError, http.client.HTTPException):
        return None
    finally:
        conn.close()


def _start_tray_job(server: ThreadingHTTPServer, name: str, config_path: str) -> None:
    """Resolve the job starter and manager per click, so the tray follows in-place reloads."""
    api = importlib.import_module("unified.web.shadows_api")
    getattr(api, name)(config_path, server.RequestHandlerClass.job_manager)


def _run_desktop(
    webview: Any,
    server: ThreadingHTTPServer,
    url: str,
    *,
    config_path: str,
    tray_enabled: bool,
    debug: bool,
    idle_grace: Optional[float],
) -> None:
    """Serve on a background thread and run the WebView2 window on the main thread.

    pywebview must own the main thread. The tray keeps its own Win32 message loop on
    a separate thread: TrayController.run() creates its hidden window on the calling
    thread, and Win32 message queues are per-thread, so the two loops never compete.
    If the window cannot start, the browser fallback (with AutoShutdownMonitor when
    idle_grace is set) takes over.
    """
    shell = DesktopWindowShell(
        server.RequestHandlerClass.job_manager,
        fallback_open=lambda: _open_ui(url, True),
        fallback_quit=server.shutdown,
        has_unsaved=lambda: bool(getattr(server, "has_unsaved_edits", False)),
        config_path=config_path,
        tray_enabled=tray_enabled,
    )
    # Hooks go in before serving, so a second launch never sees a desktop instance as a browser one.
    server.desktop_activate = shell.activate
    server.desktop_quit = shell.quit
    server.desktop_browse_folder = shell.browse_folder
    server.desktop_browse_file = shell.browse_file
    server.desktop_rebind_jobs = shell.rebind_jobs
    server_thread = threading.Thread(target=server.serve_forever, name="gui-http", daemon=True)
    server_thread.start()
    tray = tray_thread = None
    if tray_enabled:
        from unified import tray_gui  # noqa: PLC0415

        tray = tray_gui.TrayController(
            on_open=shell.open_ui,
            on_apply_sync=lambda: _start_tray_job(server, "start_apply_sync_job", config_path),
            on_verify=lambda: _start_tray_job(server, "start_verify_job", config_path),
            on_quit=shell.quit,
        )
        tray_thread = threading.Thread(target=tray.run, name="gui-tray", daemon=True)
        tray_thread.start()
    try:
        try:
            try:
                # Own taskbar identity, so the button shows our icon instead of pythonw's.
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(_DESKTOP_APP_ID)
            except Exception:
                pass
            window = webview.create_window(
                _DESKTOP_TITLE,
                url,
                width=1360,
                height=860,
                min_size=(1024, 640),
                text_select=True,
                background_color="#100f0d",
            )
            shell.attach(window)
            webview.start(
                gui="edgechromium",
                debug=debug,
                icon=_DESKTOP_ICON if os.path.isfile(_DESKTOP_ICON) else None,
            )
        except Exception as err:
            server.desktop_activate = server.desktop_quit = server.desktop_browse_folder = server.desktop_browse_file = None
            shell.detach()
            print(f"[GUI] Desktop window failed to start ({type(err).__name__}: {err}); using a browser window instead")
            if idle_grace is not None:
                _wg("_attach_auto_shutdown", _attach_auto_shutdown)(server, idle_grace)
            _wg("_open_ui", _open_ui)(url, True)
            while server_thread.is_alive():
                server_thread.join(0.5)
    except KeyboardInterrupt:
        print("\n[GUI] Shutting down...")
    finally:
        server.desktop_activate = server.desktop_quit = server.desktop_browse_folder = server.desktop_browse_file = None
        # Keep the tray icon while a cancelled job reaches a safe stopping point.
        server.RequestHandlerClass.job_manager.shutdown()
        if tray is not None:
            tray.stop()
        server.shutdown()
        server.server_close()
        if tray_thread is not None:
            tray_thread.join(2.0)
