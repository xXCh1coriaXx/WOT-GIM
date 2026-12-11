"""Tests for the pywebview/WebView2 desktop mode in unified/web_gui.py.

No real window, MessageBox or WebView2 runtime is used: webview, the confirm
callback, user32, _open_ui and tray_gui are all mocked.
"""

import contextlib
import http.client
import json
import os
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
from contextlib import closing, redirect_stdout
from io import StringIO
from unittest import mock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
for _p in (os.path.join(REPO_ROOT, "textures", "scripts"), os.path.join(REPO_ROOT, "shadows"),
           os.path.join(REPO_ROOT, "unified")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import tray_gui  # noqa: E402
import web_gui  # noqa: E402

_STATE_DIR = tempfile.TemporaryDirectory()
_STATE_PATCH = mock.patch.object(web_gui, "GUI_STATE_PATH", os.path.join(_STATE_DIR.name, "gui_state.json"))


def setUpModule():
    # No test here may touch the user's real %LOCALAPPDATA% GUI state.
    _STATE_PATCH.start()


def tearDownModule():
    _STATE_PATCH.stop()
    _STATE_DIR.cleanup()


class FakeServer:
    """Minimal stand-in for _LocalHTTPServer."""

    def __init__(self, serve_returns=True):
        self.RequestHandlerClass = types.SimpleNamespace(job_manager=mock.MagicMock())
        self.desktop_activate = None
        self.server_port = 1234
        self._serve_returns = serve_returns
        self._stop = threading.Event()
        self.shutdown = mock.MagicMock(side_effect=lambda: self._stop.set())
        self.server_close = mock.MagicMock()

    def serve_forever(self):
        if not self._serve_returns:
            self._stop.wait(5)


def _quiet():
    return redirect_stdout(StringIO())


class LoadDesktopBackendTests(unittest.TestCase):
    def _fake_modules(self, renderer):
        webview = types.ModuleType("webview")
        platforms = types.ModuleType("webview.platforms")
        winforms = types.ModuleType("webview.platforms.winforms")
        winforms.renderer = renderer
        webview.platforms = platforms
        platforms.winforms = winforms
        return {"webview": webview, "webview.platforms": platforms, "webview.platforms.winforms": winforms}, webview

    def test_import_failure_returns_none_with_message(self):
        out = StringIO()
        with mock.patch.dict(sys.modules, {"webview": None}), redirect_stdout(out):
            self.assertIsNone(web_gui._load_desktop_backend())
        self.assertEqual(len(out.getvalue().strip().splitlines()), 1)
        self.assertIn("Desktop window unavailable", out.getvalue())

    def test_winforms_failure_returns_none(self):
        mods, _ = self._fake_modules("edgechromium")
        mods["webview.platforms.winforms"] = None  # import raises ImportError
        del mods["webview.platforms"].winforms
        out = StringIO()
        with mock.patch.dict(sys.modules, mods), redirect_stdout(out):
            self.assertIsNone(web_gui._load_desktop_backend())
        self.assertEqual(len(out.getvalue().strip().splitlines()), 1)

    def test_mshtml_renderer_returns_none(self):
        mods, _ = self._fake_modules("mshtml")
        out = StringIO()
        with mock.patch.dict(sys.modules, mods), redirect_stdout(out):
            self.assertIsNone(web_gui._load_desktop_backend())
        self.assertEqual(len(out.getvalue().strip().splitlines()), 1)
        self.assertIn("WebView2", out.getvalue())

    def test_edgechromium_returns_module(self):
        mods, webview = self._fake_modules("edgechromium")
        with mock.patch.dict(sys.modules, mods), _quiet():
            self.assertIs(web_gui._load_desktop_backend(), webview)


class MainLaunchModeTests(unittest.TestCase):
    def _run_main(self, argv, backend, server=None, after=None):
        server = server or FakeServer()
        names = {
            "start_server": mock.patch.object(web_gui, "start_server", return_value=(server, 1234)),
            "backend": mock.patch.object(web_gui, "_load_desktop_backend", return_value=backend),
            "run_desktop": mock.patch.object(web_gui, "_run_desktop"),
            "attach": mock.patch.object(web_gui, "_attach_auto_shutdown"),
            "open_ui": mock.patch.object(web_gui, "_open_ui"),
        }
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(sys, "argv", ["web_gui.py"] + argv))
            stack.enter_context(_quiet())
            started = {name: stack.enter_context(p) for name, p in names.items()}
            web_gui.main()
            if after is not None:
                after(started)
        return server, started

    def test_desktop_tray_uses_desktop_backend_without_tab_monitor(self):
        backend = object()
        server, m = self._run_main(["--desktop", "--tray"], backend)
        self.assertIsNone(m["start_server"].call_args.kwargs["auto_shutdown_grace"])
        m["run_desktop"].assert_called_once()
        args, kwargs = m["run_desktop"].call_args
        self.assertIs(args[0], backend)
        self.assertIs(args[1], server)
        self.assertEqual(args[2], "http://127.0.0.1:1234/")
        self.assertTrue(kwargs["tray_enabled"])
        self.assertFalse(kwargs["debug"])
        self.assertEqual(kwargs["idle_grace"], 3.0)
        m["attach"].assert_not_called()
        m["open_ui"].assert_not_called()

    def test_debug_flag_is_forwarded(self):
        _, m = self._run_main(["--desktop", "--debug"], object())
        self.assertTrue(m["run_desktop"].call_args.kwargs["debug"])
        self.assertFalse(m["run_desktop"].call_args.kwargs["tray_enabled"])
        self.assertEqual(m["run_desktop"].call_args.kwargs["idle_grace"], 5.0)

    def test_desktop_fallback_attaches_monitor_and_opens_app_window(self):
        server = FakeServer()
        fake_tray = mock.MagicMock()
        timers = []

        def make_timer(delay, fn):
            timers.append(fn)
            return mock.MagicMock()

        with mock.patch.object(tray_gui, "TrayController", return_value=fake_tray) as tray_cls, \
                mock.patch.object(web_gui.threading, "Timer", side_effect=make_timer):
            _, m = self._run_main(["--desktop", "--tray"], None, server,
                                  after=lambda m: timers[0]())
        m["run_desktop"].assert_not_called()
        self.assertIsNone(m["start_server"].call_args.kwargs["auto_shutdown_grace"])
        m["attach"].assert_called_once_with(server, 3.0)
        tray_cls.assert_called_once()
        fake_tray.run.assert_called_once()
        self.assertEqual(len(timers), 1)
        m["open_ui"].assert_called_once_with("http://127.0.0.1:1234/", True)
        server.server_close.assert_called_once()
        server.RequestHandlerClass.job_manager.shutdown.assert_called_once()

    def test_desktop_fallback_without_tray_uses_default_grace(self):
        server = FakeServer()
        with mock.patch.object(web_gui.threading, "Timer", return_value=mock.MagicMock()):
            _, m = self._run_main(["--desktop"], None, server)
        m["attach"].assert_called_once_with(server, 5.0)
        server.server_close.assert_called_once()

    def test_legacy_flags_unchanged(self):
        server = FakeServer()
        fake_tray = mock.MagicMock()
        with mock.patch.object(tray_gui, "TrayController", return_value=fake_tray), \
                mock.patch.object(web_gui.threading, "Timer", return_value=mock.MagicMock()):
            _, m = self._run_main(
                ["--open", "--tray", "--auto-shutdown", "--idle-grace", "3"], object(), server)
        self.assertEqual(m["start_server"].call_args.kwargs["auto_shutdown_grace"], 3)
        m["backend"].assert_not_called()
        m["run_desktop"].assert_not_called()
        m["attach"].assert_not_called()


class RunDesktopTests(unittest.TestCase):
    class _Event:
        def __init__(self):
            self.handlers = []

        def __iadd__(self, handler):
            self.handlers.append(handler)
            return self

    def _webview(self, start_side_effect=None):
        window = mock.MagicMock()
        window.events = types.SimpleNamespace(before_show=self._Event(), closing=self._Event())
        webview = mock.MagicMock()
        webview.create_window.return_value = window
        webview.start.side_effect = start_side_effect
        return webview, window

    def _run(self, webview, server, idle_grace=None):
        with mock.patch.object(web_gui, "_open_ui") as open_ui, \
                mock.patch.object(web_gui, "_attach_auto_shutdown") as attach, \
                mock.patch.object(web_gui.ctypes, "windll", create=True), _quiet():
            web_gui._run_desktop(webview, server, "http://127.0.0.1:1234/", config_path="x.json",
                                 tray_enabled=False, debug=False, idle_grace=idle_grace)
        return open_ui, attach

    def test_happy_path_cleans_up(self):
        server = FakeServer()
        seen = {}
        webview, window = self._webview(
            start_side_effect=lambda **kw: seen.update(activate=server.desktop_activate, kw=kw))
        open_ui, attach = self._run(webview, server, idle_grace=3.0)
        self.assertTrue(callable(seen["activate"]))
        self.assertEqual(seen["kw"]["gui"], "edgechromium")
        self.assertFalse(seen["kw"]["debug"])
        webview.create_window.assert_called_once()
        self.assertEqual(len(window.events.before_show.handlers), 2)  # hwnd capture + placement restore
        self.assertEqual(len(window.events.closing.handlers), 1)
        server.RequestHandlerClass.job_manager.shutdown.assert_called_once()
        server.shutdown.assert_called_once()
        server.server_close.assert_called_once()
        self.assertIsNone(server.desktop_activate)
        self.assertIsNone(server.desktop_quit)
        open_ui.assert_not_called()
        attach.assert_not_called()

    def test_start_failure_falls_back_to_browser_window(self):
        server = FakeServer()
        webview, _ = self._webview(start_side_effect=RuntimeError("no webview2"))
        out = StringIO()
        with redirect_stdout(out):
            open_ui, attach = self._run(webview, server, idle_grace=3.0)
        attach.assert_called_once_with(server, 3.0)
        open_ui.assert_called_once_with("http://127.0.0.1:1234/", True)
        server.RequestHandlerClass.job_manager.shutdown.assert_called_once()
        server.shutdown.assert_called_once()
        server.server_close.assert_called_once()
        self.assertIsNone(server.desktop_activate)
        self.assertIsNone(server.desktop_quit)

    def test_start_failure_without_idle_grace_skips_monitor(self):
        server = FakeServer()
        webview, _ = self._webview(start_side_effect=RuntimeError("boom"))
        open_ui, attach = self._run(webview, server, idle_grace=None)
        attach.assert_not_called()
        open_ui.assert_called_once_with("http://127.0.0.1:1234/", True)


class DesktopWindowShellTests(unittest.TestCase):
    def setUp(self):
        self.jobs = web_gui.JobManager(max_parallel=1)
        self.addCleanup(self._release_all)
        self.release = threading.Event()
        self.started = threading.Event()
        self.cancel_seen = threading.Event()
        self.confirm = mock.MagicMock(return_value=True)
        self.fallback_open = mock.MagicMock()
        self.fallback_quit = mock.MagicMock()
        self.shell = web_gui.DesktopWindowShell(
            self.jobs, fallback_open=self.fallback_open, fallback_quit=self.fallback_quit,
            confirm=self.confirm)

    def _release_all(self):
        self.release.set()
        self.jobs.shutdown()

    def _job(self, progress_cb, cancel_event):
        self.started.set()
        while not (self.release.is_set() or cancel_event.is_set()):
            cancel_event.wait(0.01)
        if cancel_event.is_set():
            self.cancel_seen.set()
        return None

    def _start_job(self):
        self.assertTrue(self.jobs.start("blocking", self._job))
        self.assertTrue(self.started.wait(5))

    def test_idle_close_skips_confirm_and_refuses_new_jobs(self):
        self.assertTrue(self.shell.on_closing(mock.MagicMock()))
        self.confirm.assert_not_called()
        self.assertFalse(self.jobs.start("late", lambda p, c: None))
        self.assertFalse(self.shell.activate())

    def test_declined_close_keeps_job_running(self):
        self._start_job()
        self.confirm.return_value = False
        self.assertFalse(self.shell.on_closing(mock.MagicMock()))
        self.confirm.assert_called_once()
        time.sleep(0.02)
        self.assertTrue(self.jobs.is_running())
        self.assertFalse(self.cancel_seen.is_set())
        window = mock.MagicMock()
        self.shell.attach(window)
        self.assertTrue(self.shell.activate())

    def test_confirmed_close_cancels_job_and_shutdown_returns(self):
        self._start_job()
        self.confirm.return_value = True
        self.assertTrue(self.shell.on_closing(mock.MagicMock()))
        self.confirm.assert_called_once()
        self.assertTrue(self.cancel_seen.wait(5))
        self.assertFalse(self.shell.activate())
        done = threading.Thread(target=self.jobs.shutdown)
        done.start()
        done.join(5)
        self.assertFalse(done.is_alive())
        self.assertFalse(self.jobs.is_running())

    def test_confirm_receives_captured_hwnd(self):
        window = mock.MagicMock()
        window.native.Handle.ToInt64.return_value = 4242
        self.shell.attach(window)
        self.shell._capture_hwnd(window)
        self._start_job()
        self.shell.on_closing(window)
        self.confirm.assert_called_once_with(4242)

    def test_quit_destroys_window_when_attached(self):
        window = mock.MagicMock()
        self.shell.attach(window)
        self.shell.quit()
        window.destroy.assert_called_once()
        self.fallback_quit.assert_not_called()

    def test_quit_and_open_use_fallbacks_when_detached(self):
        window = mock.MagicMock()
        self.shell.attach(window)
        self.shell.detach()
        self.shell.quit()
        self.fallback_quit.assert_called_once()
        window.destroy.assert_not_called()
        self.shell.open_ui()
        self.fallback_open.assert_called_once()

    def test_open_ui_activates_when_attached(self):
        self.shell.attach(mock.MagicMock())
        with mock.patch.object(self.shell, "activate") as activate:
            self.shell.open_ui()
        activate.assert_called_once()
        self.fallback_open.assert_not_called()

    def test_unsaved_edits_declined_keeps_window_open_and_resets_force_quit(self):
        confirm_unsaved = mock.MagicMock(return_value=False)
        shell = web_gui.DesktopWindowShell(
            self.jobs,
            fallback_open=self.fallback_open,
            fallback_quit=self.fallback_quit,
            confirm=self.confirm,
            has_unsaved=lambda: True,
            confirm_unsaved=confirm_unsaved,
        )
        window = mock.MagicMock()
        window.native.Handle.ToInt64.return_value = 9001
        shell.attach(window)
        shell._capture_hwnd(window)
        shell._force_quit = True
        self.assertFalse(shell.on_closing(window))
        confirm_unsaved.assert_called_once_with(9001)
        self.assertFalse(shell._force_quit)
        self.assertTrue(self.jobs.start("still-allowed", lambda p, c: None))

    def test_unsaved_edits_confirmed_allows_close_and_skips_when_clean_or_minimizing_to_tray(self):
        confirm_unsaved = mock.MagicMock(return_value=True)
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as fh:
                json.dump({"ui": {"minimize_to_tray": True}}, fh)

            # Minimize to tray skips confirm_unsaved even when dirty
            tray_shell = web_gui.DesktopWindowShell(
                self.jobs,
                fallback_open=self.fallback_open,
                fallback_quit=self.fallback_quit,
                has_unsaved=lambda: True,
                confirm_unsaved=confirm_unsaved,
                config_path=cfg_path,
                tray_enabled=True,
            )
            window = mock.MagicMock()
            self.assertFalse(tray_shell.on_closing(window))
            window.hide.assert_called_once()
            confirm_unsaved.assert_not_called()

        # Clean shell skips confirm_unsaved and closes
        clean_shell = web_gui.DesktopWindowShell(
            self.jobs,
            fallback_open=self.fallback_open,
            fallback_quit=self.fallback_quit,
            has_unsaved=lambda: False,
            confirm_unsaved=confirm_unsaved,
        )
        self.assertTrue(clean_shell.on_closing(mock.MagicMock()))
        confirm_unsaved.assert_not_called()

        # Dirty shell confirmed closes
        dirty_shell = web_gui.DesktopWindowShell(
            self.jobs,
            fallback_open=self.fallback_open,
            fallback_quit=self.fallback_quit,
            has_unsaved=lambda: True,
            confirm_unsaved=confirm_unsaved,
        )
        self.assertTrue(dirty_shell.on_closing(mock.MagicMock()))
        confirm_unsaved.assert_called_once()


class SingleInstanceActivationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        cfg = os.path.join(self.tmp.name, "config.json")
        self.server, self.port = web_gui.start_server(port=0, config_path=cfg)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.server.shutdown()
        self.thread.join(5)
        self.server.RequestHandlerClass.job_manager.shutdown()
        self.server.server_close()

    def _post(self, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("POST", web_gui.DESKTOP_ACTIVATE_PATH, body=b"{}", headers=headers or {})
            resp = conn.getresponse()
            resp.read()
            return resp.status
        finally:
            conn.close()

    def test_404_without_desktop_window(self):
        self.assertIsNone(self.server.desktop_activate)
        self.assertEqual(self._post(), 404)

    def test_200_when_activate_succeeds(self):
        cb = mock.MagicMock(return_value=True)
        self.server.desktop_activate = cb
        self.assertEqual(self._post(), 200)
        cb.assert_called_once()

    def test_409_when_window_is_closing(self):
        cb = mock.MagicMock(return_value=False)
        self.server.desktop_activate = cb
        self.assertEqual(self._post(), 409)
        cb.assert_called_once()

    def test_403_for_any_origin_header(self):
        cb = mock.MagicMock(return_value=True)
        self.server.desktop_activate = cb
        self.assertEqual(self._post({"Origin": f"http://127.0.0.1:{self.port}"}), 403)
        self.assertEqual(self._post({"Origin": "http://evil.example"}), 403)
        cb.assert_not_called()

    def test_403_for_wrong_host(self):
        cb = mock.MagicMock(return_value=True)
        self.server.desktop_activate = cb
        self.assertEqual(self._post({"Host": "evil.example"}), 403)
        self.assertEqual(self._post({"Host": "127.0.0.1:1"}), 403)
        cb.assert_not_called()

    def test_other_post_still_requires_session_token(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("POST", "/api/other", body=b"{}")
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 403)
        finally:
            conn.close()

    def test_activate_running_window_helper(self):
        with mock.patch.object(web_gui, "_win_user32") as user32:
            self.assertEqual(web_gui._activate_running_window(self.port), 404)
            self.server.desktop_activate = lambda: True
            self.assertEqual(web_gui._activate_running_window(self.port), 200)
            self.server.desktop_activate = lambda: False
            self.assertEqual(web_gui._activate_running_window(self.port), 409)
        user32.return_value.AllowSetForegroundWindow.assert_called_with(web_gui._ASFW_ANY)

    def test_activate_running_window_closed_port_returns_none(self):
        with closing(socket.socket()) as s:
            s.bind(("127.0.0.1", 0))
            closed = s.getsockname()[1]
        with mock.patch.object(web_gui, "_win_user32"):
            self.assertIsNone(web_gui._activate_running_window(closed, timeout=0.1))


class ShutdownEndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        cfg = os.path.join(self.tmp.name, "config.json")
        self.server, self.port = web_gui.start_server(port=0, config_path=cfg)
        self.jobs = self.server.RequestHandlerClass.job_manager
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)

    def _stop(self):
        if self.thread.is_alive():
            self.server.shutdown()
            self.thread.join(5)
        self.jobs.shutdown()
        self.server.server_close()

    def _request(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, data
        finally:
            conn.close()

    def _post_shutdown(self):
        _, token_body = self._request("GET", "/api/session")
        token = json.loads(token_body)["token"]
        return self._request("POST", "/api/shutdown", {"X-Session-Token": token, "Content-Type": "application/json"}, b"{}")[0]

    def test_desktop_quit_hook_runs_without_stopping_server(self):
        called = threading.Event()
        self.server.desktop_quit = called.set
        self.assertEqual(self._post_shutdown(), 200)
        self.assertTrue(called.wait(5))
        time.sleep(0.02)
        self.assertTrue(self.thread.is_alive())
        self.assertEqual(self._request("GET", "/api/session")[0], 200)
        self.assertTrue(self.jobs.start("still-open", lambda p, c: None))

    def test_without_desktop_quit_server_shuts_down(self):
        self.assertIsNone(self.server.desktop_quit)
        self.assertEqual(self._post_shutdown(), 200)
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())
        self.assertFalse(self.jobs.start("late", lambda p, c: None))

    def _post_restart(self):
        _, token_body = self._request("GET", "/api/session")
        token = json.loads(token_body)["token"]
        return self._request("POST", "/api/restart", {"X-Session-Token": token, "Content-Type": "application/json"}, b"{}")

    def test_restart_spawns_replacement_then_quits_desktop(self):
        called = threading.Event()
        self.server.desktop_quit = called.set
        with mock.patch.object(web_gui, "_spawn_replacement_gui") as spawn:
            self.assertEqual(self._post_restart()[0], 200)
        spawn.assert_called_once_with()
        self.assertTrue(called.wait(5))

    def test_restart_without_desktop_stops_server(self):
        with mock.patch.object(web_gui, "_spawn_replacement_gui") as spawn:
            self.assertEqual(self._post_restart()[0], 200)
        spawn.assert_called_once_with()
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())

    def test_restart_refused_while_job_runs(self):
        release = threading.Event()
        self.addCleanup(release.set)
        self.assertTrue(self.jobs.start("busy", lambda p, c: release.wait(5)))
        with mock.patch.object(web_gui, "_spawn_replacement_gui") as spawn:
            status, _ = self._post_restart()
        self.assertEqual(status, 409)
        spawn.assert_not_called()
        self.assertTrue(self.thread.is_alive())

    def test_restart_spawn_failure_keeps_server_running(self):
        with mock.patch.object(web_gui, "_spawn_replacement_gui", side_effect=OSError("denied")):
            status, body = self._post_restart()
        self.assertEqual(status, 500)
        self.assertIn("denied", json.loads(body)["error"])
        time.sleep(0.02)
        self.assertTrue(self.thread.is_alive())
        self.assertTrue(self.jobs.start("still-open", lambda p, c: None))

    def test_restart_requires_session_token(self):
        with mock.patch.object(web_gui, "_spawn_replacement_gui") as spawn:
            status, _ = self._request("POST", "/api/restart", {"Content-Type": "application/json"}, b"{}")
        self.assertEqual(status, 403)
        spawn.assert_not_called()


class RestartProcessTests(unittest.TestCase):
    def test_spawn_replacement_launches_entry_script_when_run_as_main(self):
        # Launched as a script, web_gui is __main__ and absent from sys.modules under its own name.
        shell = web_gui._desktop_shell_mod
        loaded = {k: v for k, v in sys.modules.items() if k not in ("web_gui", "unified.web_gui", "unified_web_gui")}
        with mock.patch.dict(sys.modules, loaded, clear=True), mock.patch.object(shell.subprocess, "Popen") as popen:
            shell._spawn_replacement_gui()
        self.assertEqual(os.path.normcase(popen.call_args.args[0][1]), os.path.normcase(os.path.abspath(web_gui.__file__)))

    def test_spawn_replacement_reuses_arguments_and_passes_wait_pid(self):
        argv = ["unified/web_gui.py", "--desktop", "--tray"]
        with mock.patch.object(sys, "argv", argv), mock.patch.object(web_gui.subprocess, "Popen") as popen:
            web_gui._spawn_replacement_gui()
        cmd = popen.call_args.args[0]
        kwargs = popen.call_args.kwargs
        self.assertEqual(cmd, [sys.executable, os.path.abspath(web_gui.__file__), "--desktop", "--tray"])
        self.assertEqual(kwargs["env"][web_gui.RESTART_WAIT_ENV], str(os.getpid()))
        self.assertEqual(kwargs["cwd"], os.getcwd())
        self.assertNotIn(web_gui.RESTART_WAIT_ENV, os.environ)
        if os.name == "nt":
            self.assertTrue(kwargs["creationflags"] & web_gui.subprocess.DETACHED_PROCESS)

    def test_wait_for_process_exit(self):
        child = web_gui.subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.assertFalse(web_gui._wait_for_process_exit(child.pid, 0.05))
        finally:
            child.kill()
        self.assertTrue(web_gui._wait_for_process_exit(child.pid, 5))
        child.wait(5)
        self.assertTrue(web_gui._wait_for_process_exit(os.getpid(), 0))

    def test_main_waits_for_previous_instance_before_binding(self):
        order = []
        env = {web_gui.RESTART_WAIT_ENV: "4242"}
        with mock.patch.dict(os.environ, env),                 mock.patch.object(sys, "argv", ["web_gui.py", "--desktop"]),                 mock.patch.object(web_gui, "_wait_for_process_exit",
                                  side_effect=lambda pid, timeout: order.append(("wait", pid)) or True),                 mock.patch.object(web_gui, "start_server",
                                  side_effect=lambda **kw: order.append(("bind",)) or (_ for _ in ()).throw(
                                      web_gui.WorkspaceAlreadyOpen(None))),                 _quiet():
            web_gui.main()
            self.assertNotIn(web_gui.RESTART_WAIT_ENV, os.environ)
        self.assertEqual(order, [("wait", 4242), ("bind",)])

    def test_restarted_browser_mode_does_not_open_second_tab(self):
        server = mock.MagicMock()
        with mock.patch.dict(os.environ, {web_gui.RESTART_WAIT_ENV: "4242"}),                 mock.patch.object(sys, "argv", ["web_gui.py", "--open"]),                 mock.patch.object(web_gui, "_wait_for_process_exit", return_value=True),                 mock.patch.object(web_gui, "start_server", return_value=(server, 8742)),                 mock.patch.object(web_gui, "_open_ui") as open_ui,                 mock.patch.object(web_gui.threading, "Timer") as timer, _quiet():
            web_gui.main()
        timer.assert_not_called()
        open_ui.assert_not_called()


class _Rect:
    def __init__(self, x, y, w, h):
        self.X, self.Y, self.Width, self.Height = x, y, w, h

    @staticmethod
    def Intersect(a, b):
        x1, y1 = max(a.X, b.X), max(a.Y, b.Y)
        x2, y2 = min(a.X + a.Width, b.X + b.Width), min(a.Y + a.Height, b.Y + b.Height)
        return _Rect(x1, y1, max(0, x2 - x1), max(0, y2 - y1))


def _fake_winforms(screens):
    """Stand-ins for the pythonnet System.Drawing / System.Windows.Forms names the shell uses."""
    system = types.ModuleType("System")
    drawing = types.ModuleType("System.Drawing")
    drawing.Rectangle = _Rect
    windows = types.ModuleType("System.Windows")
    forms = types.ModuleType("System.Windows.Forms")
    forms.FormStartPosition = types.SimpleNamespace(Manual="Manual", CenterScreen="CenterScreen")
    forms.FormWindowState = types.SimpleNamespace(Normal="Normal", Maximized="Maximized", Minimized="Minimized")
    forms.Screen = types.SimpleNamespace(AllScreens=[types.SimpleNamespace(WorkingArea=r) for r in screens])
    return {"System": system, "System.Drawing": drawing, "System.Windows": windows, "System.Windows.Forms": forms}


class GuiStateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "sub", "gui_state.json")
        patcher = mock.patch.object(web_gui, "GUI_STATE_PATH", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.screens = [_Rect(0, 0, 2560, 1400)]

    def test_state_round_trip_merges_keys(self):
        self.assertEqual(web_gui._load_gui_state(), {})
        web_gui._update_gui_state(tab="shadows")
        web_gui._update_gui_state(window={"x": 1})
        self.assertEqual(web_gui._load_gui_state(), {"tab": "shadows", "window": {"x": 1}})
        self.assertEqual([n for n in os.listdir(os.path.dirname(self.path)) if n.endswith(".tmp")], [])

    def test_corrupt_state_file_is_ignored(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        self.assertEqual(web_gui._load_gui_state(), {})
        web_gui._update_gui_state(tab="tanks")
        self.assertEqual(web_gui._load_gui_state(), {"tab": "tanks"})

    def test_valid_ui_tab(self):
        for tab in ("tanks", "vehicles", "shadows", "catalog", "settings"):
            self.assertTrue(web_gui._valid_ui_tab(tab))
        for tab in ("", "x" * 33, "Tanks", "a\"b", None, 3, "../x"):
            self.assertFalse(web_gui._valid_ui_tab(tab))

    def _form(self, state="Normal", bounds=(0, 0, 0, 0), restore=(0, 0, 0, 0)):
        return types.SimpleNamespace(WindowState=state, Bounds=_Rect(*bounds), RestoreBounds=_Rect(*restore),
                                     StartPosition="CenterScreen")

    def _restore(self, form):
        with mock.patch.dict(sys.modules, _fake_winforms(self.screens)):
            web_gui.DesktopWindowShell._restore_placement(types.SimpleNamespace(native=form))

    def _save(self, form, hwnd=None):
        shell = web_gui.DesktopWindowShell(mock.MagicMock(), fallback_open=lambda: None, fallback_quit=lambda: None)
        shell._hwnd = hwnd
        with mock.patch.dict(sys.modules, _fake_winforms(self.screens)):
            shell._save_placement(types.SimpleNamespace(native=form))

    def test_restore_applies_saved_bounds_and_maximized(self):
        web_gui._update_gui_state(window={"x": 300, "y": 120, "width": 1500, "height": 900, "maximized": True})
        form = self._form()
        self._restore(form)
        self.assertEqual(form.StartPosition, "Manual")
        self.assertEqual((form.Bounds.X, form.Bounds.Y, form.Bounds.Width, form.Bounds.Height), (300, 120, 1500, 900))
        self.assertEqual(form.WindowState, "Maximized")

    def test_restore_ignores_offscreen_tiny_or_missing_state(self):
        for saved in (None, {"x": 5000, "y": 100, "width": 1200, "height": 800},
                      {"x": 100, "y": -500, "width": 1200, "height": 300},
                      {"x": 10, "y": 10, "width": 50, "height": 50}, {"x": "a"}):
            if saved is not None:
                web_gui._update_gui_state(window=saved)
            form = self._form()
            self._restore(form)
            self.assertEqual(form.StartPosition, "CenterScreen", saved)
            self.assertEqual(form.WindowState, "Normal", saved)

    def test_save_normal_uses_bounds(self):
        self._save(self._form("Normal", bounds=(40, 50, 1400, 900), restore=(1, 2, 3, 4)))
        self.assertEqual(web_gui._load_gui_state()["window"],
                         {"x": 40, "y": 50, "width": 1400, "height": 900, "maximized": False})

    def test_save_maximized_uses_restore_bounds(self):
        self._save(self._form("Maximized", bounds=(-8, -8, 2576, 1416), restore=(200, 100, 1360, 860)))
        self.assertEqual(web_gui._load_gui_state()["window"],
                         {"x": 200, "y": 100, "width": 1360, "height": 860, "maximized": True})

    def test_save_minimized_asks_win32_whether_it_restores_maximized(self):
        with mock.patch.object(web_gui, "_restores_to_maximized", return_value=True) as probe:
            self._save(self._form("Minimized", bounds=(-32000, -32000, 160, 28), restore=(200, 100, 1360, 860)), hwnd=77)
        probe.assert_called_once_with(77)
        self.assertTrue(web_gui._load_gui_state()["window"]["maximized"])
        self.assertEqual(web_gui._load_gui_state()["window"]["x"], 200)

    def test_closing_saves_placement_only_when_close_proceeds(self):
        jobs = mock.MagicMock()
        jobs.is_running.return_value = True
        confirm = mock.MagicMock(return_value=False)
        shell = web_gui.DesktopWindowShell(jobs, fallback_open=lambda: None, fallback_quit=lambda: None, confirm=confirm)
        window = types.SimpleNamespace(native=self._form("Normal", bounds=(40, 50, 1400, 900)))
        with mock.patch.object(shell, "_save_placement") as save:
            self.assertFalse(shell.on_closing(window))
            save.assert_not_called()
            confirm.return_value = True
            self.assertTrue(shell.on_closing(window))
            save.assert_called_once_with(window)


class UiStateEndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.object(web_gui, "GUI_STATE_PATH", os.path.join(self.tmp.name, "gui_state.json"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.server, self.port = web_gui.start_server(port=0, config_path=os.path.join(self.tmp.name, "config.json"))
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.server.shutdown()
        self.thread.join(5)
        self.server.RequestHandlerClass.job_manager.shutdown()
        self.server.server_close()

    def _request(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read() or b"{}")
        finally:
            conn.close()

    def _post_tab(self, tab, token=True):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-Session-Token"] = self._request("GET", "/api/session")[1]["token"]
        return self._request("POST", "/api/ui-state", headers, json.dumps({"tab": tab}).encode())[0]

    def test_tab_round_trip(self):
        self.assertEqual(self._request("GET", "/api/ui-state"), (200, {"tab": None}))
        self.assertEqual(self._post_tab("shadows"), 200)
        self.assertEqual(self._request("GET", "/api/ui-state"), (200, {"tab": "shadows"}))

    def test_invalid_tab_and_missing_token_rejected(self):
        self.assertEqual(self._post_tab("<script>"), 400)
        self.assertEqual(self._post_tab("shadows", token=False), 403)
        self.assertEqual(self._request("GET", "/api/ui-state"), (200, {"tab": None}))

    def test_settings_section_round_trip(self):
        token = self._request("GET", "/api/session")[1]["token"]
        headers = {"Content-Type": "application/json", "X-Session-Token": token}

        def post(section):
            return self._request("POST", "/api/ui-state", headers, json.dumps({"settings_section": section}).encode())[0]

        self.assertEqual(self._request("GET", "/api/ui-state"), (200, {"tab": None}))
        self.assertEqual(post("storage"), 200)
        self.assertEqual(self._request("GET", "/api/ui-state"), (200, {"tab": None, "settings_section": "storage"}))
        self.assertEqual(post("<script>"), 400)
        self.assertEqual(self._request("GET", "/api/ui-state")[1]["settings_section"], "storage")

    def test_dirty_flag_only_updates_server_state(self):
        token = self._request("GET", "/api/session")[1]["token"]
        headers = {"Content-Type": "application/json", "X-Session-Token": token}
        self.assertFalse(self.server.has_unsaved_edits)
        self.assertEqual(self._request("POST", "/api/ui-state", headers, json.dumps({"dirty": True}).encode())[0], 200)
        self.assertTrue(self.server.has_unsaved_edits)
        self.assertEqual(self._request("POST", "/api/ui-state", headers, json.dumps({"dirty": False}).encode())[0], 200)
        self.assertFalse(self.server.has_unsaved_edits)


class SecondLaunchTests(unittest.TestCase):
    def _launch(self, status):
        with mock.patch.object(sys, "argv", ["web_gui.py", "--desktop"]), \
                mock.patch.object(web_gui, "start_server", side_effect=web_gui.WorkspaceAlreadyOpen(1234)), \
                mock.patch.object(web_gui, "_activate_running_window", return_value=status) as activate, \
                mock.patch.object(web_gui, "_open_ui") as open_ui, _quiet():
            web_gui.main()
        activate.assert_called_once_with(1234)
        return open_ui

    def test_status_200_focuses_existing_window_only(self):
        self._launch(200).assert_not_called()

    def test_status_404_opens_browser_window(self):
        self._launch(404).assert_called_once_with("http://127.0.0.1:1234/", True)

    def test_status_none_opens_browser_window(self):
        self._launch(None).assert_called_once_with("http://127.0.0.1:1234/", True)

    def test_status_409_does_nothing(self):
        self._launch(409).assert_not_called()


if __name__ == "__main__":
    unittest.main()
