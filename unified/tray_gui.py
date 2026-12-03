"""
tray_gui.py - Zero-dependency Windows system tray controller & chromeless
Edge/Chrome --app= desktop window launcher for WOT G.I.M.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import threading
import webbrowser
from typing import Callable, Optional

if os.name == "nt":
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    WNDPROC = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t,
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
    )

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", ctypes.c_void_p),
            ("hIcon", ctypes.c_void_p),
            ("hCursor", ctypes.c_void_p),
            ("hbrBackground", ctypes.c_void_p),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", ctypes.c_void_p),
        ]

    class POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", ctypes.c_void_p),
            ("message", wintypes.UINT),
            ("wParam", ctypes.c_size_t),
            ("lParam", ctypes.c_ssize_t),
            ("time", wintypes.DWORD),
            ("pt", POINT),
            ("lPrivate", wintypes.DWORD),
        ]

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", ctypes.c_void_p),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", ctypes.c_void_p),
            ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256),
            ("uTimeoutOrVersion", wintypes.UINT),
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
            ("guidItem", GUID),
            ("hBalloonIcon", ctypes.c_void_p),
        ]

    # Strict 64-bit-safe argtypes / restype declarations
    _kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    _kernel32.GetModuleHandleW.restype = ctypes.c_void_p

    _user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    _user32.RegisterClassExW.restype = wintypes.ATOM

    _user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p]
    _user32.UnregisterClassW.restype = wintypes.BOOL

    _user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    _user32.CreateWindowExW.restype = ctypes.c_void_p

    _user32.DestroyWindow.argtypes = [ctypes.c_void_p]
    _user32.DestroyWindow.restype = wintypes.BOOL

    _user32.DefWindowProcW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
    ]
    _user32.DefWindowProcW.restype = ctypes.c_ssize_t

    _user32.PostQuitMessage.argtypes = [ctypes.c_int]
    _user32.PostQuitMessage.restype = None

    _user32.PostMessageW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
    ]
    _user32.PostMessageW.restype = wintypes.BOOL

    _user32.GetMessageW.argtypes = [
        ctypes.POINTER(MSG),
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_uint,
    ]
    _user32.GetMessageW.restype = wintypes.BOOL

    _user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
    _user32.TranslateMessage.restype = wintypes.BOOL

    _user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
    _user32.DispatchMessageW.restype = ctypes.c_ssize_t

    _user32.LoadImageW.argtypes = [
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.c_uint,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    _user32.LoadImageW.restype = ctypes.c_void_p

    _user32.LoadIconW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _user32.LoadIconW.restype = ctypes.c_void_p

    _user32.DestroyIcon.argtypes = [ctypes.c_void_p]
    _user32.DestroyIcon.restype = wintypes.BOOL

    _user32.CreatePopupMenu.argtypes = []
    _user32.CreatePopupMenu.restype = ctypes.c_void_p

    _user32.AppendMenuW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_size_t,
        wintypes.LPCWSTR,
    ]
    _user32.AppendMenuW.restype = wintypes.BOOL

    _user32.SetMenuDefaultItem.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_uint,
    ]
    _user32.SetMenuDefaultItem.restype = wintypes.BOOL

    _user32.DestroyMenu.argtypes = [ctypes.c_void_p]
    _user32.DestroyMenu.restype = wintypes.BOOL

    _user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    _user32.GetCursorPos.restype = wintypes.BOOL

    _user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    _user32.SetForegroundWindow.restype = wintypes.BOOL

    _user32.TrackPopupMenu.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    _user32.TrackPopupMenu.restype = wintypes.BOOL

    _shell32.Shell_NotifyIconW.argtypes = [
        wintypes.DWORD,
        ctypes.POINTER(NOTIFYICONDATAW),
    ]
    _shell32.Shell_NotifyIconW.restype = wintypes.BOOL


ID_OPEN = 1001
ID_APPLY_SYNC = 1002
ID_VERIFY = 1003
ID_QUIT = 1004

_WM_NULL = 0x0000
_WM_DESTROY = 0x0002
_WM_CLOSE = 0x0010
_WM_COMMAND = 0x0111
_WM_USER = 0x0400
_WM_TRAYICON = _WM_USER + 1
_WM_LBUTTONDBLCLK = 0x0203
_WM_RBUTTONUP = 0x0205
_WM_CONTEXTMENU = 0x007B

_NIM_ADD = 0x00000000
_NIM_MODIFY = 0x00000001
_NIM_DELETE = 0x00000002

_NIF_MESSAGE = 0x00000001
_NIF_ICON = 0x00000002
_NIF_TIP = 0x00000004

_IMAGE_ICON = 1
_LR_LOADFROMFILE = 0x00000010
_LR_DEFAULTSIZE = 0x00000040
_IDI_APPLICATION = 32512

_MF_STRING = 0x00000000
_MF_SEPARATOR = 0x00000800
_TPM_RIGHTALIGN = 0x0008
_TPM_BOTTOMALIGN = 0x0020
_TPM_LEFTBUTTON = 0x0000

_TRAY_CLASS_NAME = "WOT_GIM_TRAY_CLASS"
_DEFAULT_ICON_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "gui_static", "favicon.ico"
)


def _find_app_browser() -> Optional[str]:
    """Locate Microsoft Edge, Google Chrome, or Brave Browser executable on Windows."""
    for name in ("msedge.exe", "msedge", "chrome.exe", "chrome", "brave.exe", "brave"):
        found = shutil.which(name)
        if found and os.path.isfile(found):
            return found

    pf86 = os.environ.get("ProgramFiles(x86)", "")
    pf = os.environ.get("ProgramFiles", "")
    local = os.environ.get("LOCALAPPDATA", "")

    candidates = [
        os.path.join(pf86, "Microsoft", "Edge", "Application", "msedge.exe") if pf86 else "",
        os.path.join(pf, "Microsoft", "Edge", "Application", "msedge.exe") if pf else "",
        os.path.join(pf, "Google", "Chrome", "Application", "chrome.exe") if pf else "",
        os.path.join(pf86, "Google", "Chrome", "Application", "chrome.exe") if pf86 else "",
        os.path.join(local, "Google", "Chrome", "Application", "chrome.exe") if local else "",
        os.path.join(local, "BraveSoftware", "Brave-Browser", "Application", "brave.exe") if local else "",
        os.path.join(pf, "BraveSoftware", "Brave-Browser", "Application", "brave.exe") if pf else "",
        os.path.join(pf86, "BraveSoftware", "Brave-Browser", "Application", "brave.exe") if pf86 else "",
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def open_app_window(url: str) -> bool:
    """
    Launch a chromeless Edge/Chrome/Brave --app= desktop window for url.
    Returns True if launched via Edge/Chrome/Brave app mode, False if fallen back
    to webbrowser.open().
    """
    exe = _find_app_browser()
    if exe:
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(
                subprocess, "CREATE_NO_WINDOW", 0x08000000
            )
        subprocess.Popen(
            [exe, f"--app={url}", "--window-size=1360,860"],
            close_fds=True,
            creationflags=flags,
        )
        return True

    webbrowser.open(url)
    return False


class TrayController:
    """Zero-dependency Win32 system tray icon and context menu controller."""

    def __init__(
        self,
        icon_path: Optional[str] = None,
        tooltip: str = "WOT G.I.M",
        on_open: Optional[Callable[[], None]] = None,
        on_apply_sync: Optional[Callable[[], None]] = None,
        on_verify: Optional[Callable[[], None]] = None,
        on_quit: Optional[Callable[[], None]] = None,
    ) -> None:
        self._icon_path = icon_path if icon_path is not None else _DEFAULT_ICON_PATH
        self._tooltip = (tooltip or "WOT G.I.M")[:127]
        self._on_open = on_open
        self._on_apply_sync = on_apply_sync
        self._on_verify = on_verify
        self._on_quit = on_quit

        self._lock = threading.Lock()
        self._stopped = False
        self._hwnd: Optional[int] = None
        self._hicon: Optional[int] = None
        self._owns_icon = False
        self._tray_added = False
        self._wndproc_ref = None

    def dispatch_command(self, cmd_id: int) -> bool:
        """Invoke the callback for cmd_id on a daemon thread."""
        handlers = {
            ID_OPEN: self._on_open,
            ID_APPLY_SYNC: self._on_apply_sync,
            ID_VERIFY: self._on_verify,
            ID_QUIT: self._on_quit,
        }
        if cmd_id not in handlers:
            return False
        cb = handlers[cmd_id]
        if cb is not None:
            threading.Thread(target=cb, daemon=True).start()
        return True

    def update_tooltip(self, text: str) -> None:
        """Update the tray icon tooltip text."""
        with self._lock:
            self._tooltip = (text or "WOT G.I.M")[:127]
            if os.name != "nt" or not self._hwnd or not self._tray_added:
                return
            nid = self._make_nid(_NIF_TIP)
            _shell32.Shell_NotifyIconW(_NIM_MODIFY, ctypes.byref(nid))

    def stop(self) -> None:
        """Thread-safe request to exit the Win32 message loop."""
        with self._lock:
            self._stopped = True
            hwnd = self._hwnd
        if os.name == "nt" and hwnd:
            _user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0)

    def _make_nid(self, flags: int) -> "NOTIFYICONDATAW":
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = 1
        nid.uFlags = flags
        nid.uCallbackMessage = _WM_TRAYICON
        nid.hIcon = self._hicon
        nid.szTip = self._tooltip
        return nid

    def _load_icon(self) -> None:
        if self._icon_path and os.path.isfile(self._icon_path):
            hicon = _user32.LoadImageW(
                None,
                self._icon_path,
                _IMAGE_ICON,
                0,
                0,
                _LR_LOADFROMFILE | _LR_DEFAULTSIZE,
            )
            if hicon:
                self._hicon = hicon
                self._owns_icon = True
                return
        self._hicon = _user32.LoadIconW(None, ctypes.c_void_p(_IDI_APPLICATION))
        self._owns_icon = False

    def _show_context_menu(self, hwnd: int) -> None:
        menu = _user32.CreatePopupMenu()
        if not menu:
            return
        try:
            _user32.AppendMenuW(menu, _MF_STRING, ID_OPEN, "Open WOT G.I.M")
            _user32.AppendMenuW(menu, _MF_STRING, ID_APPLY_SYNC, "Apply & Sync")
            _user32.AppendMenuW(menu, _MF_STRING, ID_VERIFY, "Verify")
            _user32.AppendMenuW(menu, _MF_SEPARATOR, 0, None)
            _user32.AppendMenuW(menu, _MF_STRING, ID_QUIT, "Quit")
            _user32.SetMenuDefaultItem(menu, ID_OPEN, 0)

            pt = POINT()
            _user32.GetCursorPos(ctypes.byref(pt))
            _user32.SetForegroundWindow(hwnd)
            _user32.TrackPopupMenu(
                menu,
                _TPM_RIGHTALIGN | _TPM_BOTTOMALIGN | _TPM_LEFTBUTTON,
                pt.x,
                pt.y,
                0,
                hwnd,
                None,
            )
            _user32.PostMessageW(hwnd, _WM_NULL, 0, 0)
        finally:
            _user32.DestroyMenu(menu)

    def _wnd_proc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == _WM_TRAYICON:
            event = lparam & 0xFFFF
            if event == _WM_LBUTTONDBLCLK:
                self.dispatch_command(ID_OPEN)
                return 0
            if event in (_WM_RBUTTONUP, _WM_CONTEXTMENU):
                self._show_context_menu(hwnd)
                return 0
        elif msg == _WM_COMMAND:
            cmd_id = wparam & 0xFFFF
            self.dispatch_command(cmd_id)
            return 0
        elif msg == _WM_CLOSE:
            _user32.DestroyWindow(hwnd)
            return 0
        elif msg == _WM_DESTROY:
            self._remove_tray_icon(hwnd)
            _user32.PostQuitMessage(0)
            return 0
        return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _remove_tray_icon(self, hwnd: Optional[int]) -> None:
        with self._lock:
            tray_added = self._tray_added
            self._tray_added = False
            cur_hwnd = hwnd or self._hwnd
        if os.name == "nt" and tray_added and cur_hwnd:
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = cur_hwnd
            nid.uID = 1
            _shell32.Shell_NotifyIconW(_NIM_DELETE, ctypes.byref(nid))

    def run(self) -> None:
        """Start the Win32 message loop for the tray icon."""
        if os.name != "nt":
            return

        hinstance = _kernel32.GetModuleHandleW(None)
        self._wndproc_ref = WNDPROC(self._wnd_proc)

        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinstance
        wc.lpszClassName = _TRAY_CLASS_NAME

        _user32.RegisterClassExW(ctypes.byref(wc))
        hwnd = None
        try:
            hwnd = _user32.CreateWindowExW(
                0,
                _TRAY_CLASS_NAME,
                "WOT G.I.M Tray",
                0,
                0,
                0,
                0,
                0,
                None,
                None,
                hinstance,
                None,
            )
            if not hwnd:
                return

            with self._lock:
                self._hwnd = hwnd
                already_stopped = self._stopped

            if already_stopped:
                _user32.DestroyWindow(hwnd)
                return

            self._load_icon()
            nid = self._make_nid(_NIF_MESSAGE | _NIF_ICON | _NIF_TIP)
            if _shell32.Shell_NotifyIconW(_NIM_ADD, ctypes.byref(nid)):
                with self._lock:
                    self._tray_added = True

            msg = MSG()
            while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                _user32.TranslateMessage(ctypes.byref(msg))
                _user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._remove_tray_icon(hwnd)
            with self._lock:
                self._hwnd = None
            if self._hicon and self._owns_icon:
                _user32.DestroyIcon(self._hicon)
            self._hicon = None
            self._owns_icon = False
            _user32.UnregisterClassW(_TRAY_CLASS_NAME, hinstance)
