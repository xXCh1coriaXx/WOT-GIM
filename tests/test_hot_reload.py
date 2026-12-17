"""In-place reload, run against a throwaway copy of the app so its code can be edited.

The reload replaces entries in sys.modules, so every scenario runs in its own process.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_PRELUDE = r'''
import functools, http.client, json, os, sys, threading, time
root = sys.argv[1]
from unified import web_gui
cfg = os.path.join(root, "data", "config.json")
server, port = web_gui.start_server(port=0, config_path=cfg)
server.reload_app = functools.partial(web_gui.reload_app, server, cfg)
threading.Thread(target=server.serve_forever, daemon=True).start()
first_jobs = server.RequestHandlerClass.job_manager

def call(conn, method, path, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Session-Token"] = token
    conn.request(method, path, body=b"{}" if method == "POST" else None, headers=headers)
    res = conn.getresponse()
    return res.status, json.loads(res.read())

def edit(rel, text):
    with open(os.path.join(root, *rel.split("/")), "a", encoding="utf-8") as fh:
        fh.write(text)

conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
token = call(conn, "GET", "/api/session")[1]["token"]
'''


class HotReloadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.join(tmp.name, "app")
        for rel in ("unified", "textures/scripts", "shadows", "frame_inspector"):
            shutil.copytree(os.path.join(REPO, *rel.split("/")), os.path.join(self.root, *rel.split("/")),
                            ignore=lambda d, names: [n for n in names if not n.endswith((".py", ".hlsl"))
                                                     and not os.path.isdir(os.path.join(d, n)) or n == "__pycache__"])
        shutil.copy(os.path.join(REPO, "client_manifest.json"), self.root)
        shutil.copy(os.path.join(REPO, "VERSION"), self.root)
        os.makedirs(os.path.join(self.root, "data"))

    def _run(self, body):
        env = dict(os.environ, WOT_GIM_DATA_DIR=os.path.join(self.root, "data"),
                   WOT_GAME_DIR=os.path.join(self.root, "game"), LOCALAPPDATA=os.path.join(self.root, "data"),
                   PYTHONIOENCODING="utf-8")
        proc = subprocess.run([sys.executable, "-c", _PRELUDE + textwrap.dedent(body), self.root],
                              cwd=self.root, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_edit_goes_live_on_the_same_process_port_and_connection(self):
        self._run('''
            import unified.web.handler as old_handler
            dml = sys.modules["textures.scripts.dml_upscaler"]
            rebound = []
            server.desktop_rebind_jobs = rebound.append
            stream = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            stream.request("GET", "/api/events")
            events = stream.getresponse()
            for value in (41, 42):
                edit("textures/scripts/wot_discovery.py", f"\\nRELOAD_MARK = {value}\\n")
                assert call(conn, "POST", "/api/restart", token) == (200, {"ok": True, "reloaded": True})
                new = call(conn, "GET", "/api/session")[1]["token"]  # same kept-alive connection
                assert new != token, "old code answered after the reload"
                token = new
                assert sys.modules["textures.scripts.wot_discovery"].RELOAD_MARK == value
            assert events.read().startswith(b"event: state"), "the old event stream must end"
            assert sys.modules["unified.web.handler"] is not old_handler
            assert sys.modules["textures.scripts.dml_upscaler"] is dml, "loaded models must survive"
            assert first_jobs.subscribe().get_nowait() is None, "a late subscriber must be sent away"
            from unified.web import config_api, desktop_shell, handler, shadows_api
            for mod in (handler, config_api, shadows_api, sys.modules["textures.scripts.wot_discovery"]):
                assert mod.CONFIG_IO_LOCK is old_handler.CONFIG_IO_LOCK, mod
            assert desktop_shell._GUI_STATE_LOCK is web_gui._desktop_shell_mod._GUI_STATE_LOCK
            jobs = server.RequestHandlerClass.job_manager
            assert rebound[-1] is jobs and jobs is not first_jobs
            assert not first_jobs.start("late", lambda p, c: None)
            assert jobs.start("works", lambda p, c: None)
            # First generation (held by web_gui) and the current one; the one in between must be freed.
            import gc
            gc.collect()
            copies = [o for o in gc.get_objects() if type(o) is dict and o.get("__name__") == "wot_common" and "ZipToc" in o]
            assert len(copies) <= 2, f"{len(copies)} generations still in memory"
        ''')

    def test_broken_code_keeps_the_old_version_serving(self):
        self._run('''
            before = {n: m for n, m in sys.modules.items() if n.startswith("unified.") or n == "unified_core"}
            edit("unified/unified_core.py", "\\nraise RuntimeError('broken edit')\\n")
            status, body = call(conn, "POST", "/api/restart", token)
            assert status == 500 and "broken edit" in body["error"], body
            assert call(conn, "GET", "/api/session")[1]["token"] == token
            assert all(sys.modules[n] is m for n, m in before.items())
            assert first_jobs.start("still-open", lambda p, c: None)
        ''')

    def test_running_job_blocks_the_reload(self):
        self._run('''
            release = threading.Event()
            assert first_jobs.start("busy", lambda p, c: release.wait(30))
            assert call(conn, "POST", "/api/restart", token)[0] == 409
            assert call(conn, "GET", "/api/session")[1]["token"] == token
            release.set()
        ''')

    def test_window_code_edit_restarts_only_if_it_loads(self):
        self._run('''
            spawned = []
            web_gui._spawn_replacement_gui = lambda: spawned.append(1)
            quits = threading.Event()
            server.desktop_quit = quits.set
            path = os.path.join(root, "unified", "web", "desktop_shell.py")
            good = open(path, encoding="utf-8").read()
            edit("unified/web/desktop_shell.py", "\\ndef broken(\\n")
            status, body = call(conn, "POST", "/api/restart", token)
            assert status == 500 and "SyntaxError" in body["error"], body
            assert not spawned and not quits.is_set()
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(good + "\\n# edited\\n")
            assert call(conn, "POST", "/api/restart", token) == (200, {"ok": True})
            assert spawned == [1] and quits.wait(5)
        ''')

    def test_browser_mode_keeps_its_auto_shutdown(self):
        self._run('''
            web_gui._attach_auto_shutdown(server, 0.2)
            old = server.auto_shutdown_monitor
            assert call(conn, "POST", "/api/restart", token)[1]["reloaded"]
            new = server.auto_shutdown_monitor
            assert new is not old and old._stopped and new._grace_sec == 0.2
            assert new._job_mgr is server.RequestHandlerClass.job_manager
        ''')


if __name__ == "__main__":
    unittest.main()
