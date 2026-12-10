"""Performance tab: opening WoT Perf, F10 captures and the page. Never starts a real program."""
import http.client
import json
import re
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for part in ("unified", "textures/scripts"):
    sys.path.insert(0, str(ROOT / part))

import web_gui  # noqa: E402
from replay_lab.store import WOTREPLAY_MAGIC, WOTREPLAY_MAGIC_CURRENT  # noqa: E402
from unified.web import capture_api, capture_session  # noqa: E402

TOOLS = "/api/performance/tools"


class PerformanceRouteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.replays = self.root / "replays"
        self.replays.mkdir()
        config = self.root / "config.json"
        config.write_text(json.dumps({"game_dir": str(self.root), "paths": {"storage_root": str(self.root)}}), encoding="utf-8")
        self.server, self.port = web_gui.start_server(port=0, config_path=str(config))
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.token = self.call("GET", "/api/session")[1]["token"]

    def call(self, method, path, body=None, token=""):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            conn.request(method, path, None if body is None else json.dumps(body),
                         {"X-Session-Token": token, "Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def act(self, action, **fields):
        return self.call("POST", TOOLS, {"action": action, **fields}, self.token)

    def add_replay(self, name, magic=WOTREPLAY_MAGIC_CURRENT):
        metadata = b'{"mapDisplayName":"Glacier"}'
        (self.replays / name).write_bytes(struct.pack("<III", magic, 1, len(metadata)) + metadata)
        return self.replays / name

    def add_capture(self, name):
        folder = self.root / "win64/shadow_trace" / name
        folder.mkdir(parents=True)
        (folder / "pass_timings.csv").touch()
        (folder / "rt_after_d00001_o0_10a615d950cdad46.wtrc").touch()
        return folder

    def test_wot_perf_opens_with_the_configured_game(self):
        exe = self.root / "wotperf.exe"
        with mock.patch.object(capture_api, "WOT_PERF", (self.root / "missing.exe", exe)), \
             mock.patch.object(capture_api.subprocess, "Popen") as launch:
            self.assertFalse(self.call("GET", TOOLS)[1]["wot_perf_installed"])
            code, answer = self.act("open_wot_perf")
            self.assertEqual(code, 400)
            self.assertIn("isn't installed", answer["error"])
            exe.touch()
            self.assertEqual(self.call("POST", TOOLS, {"action": "open_wot_perf"})[0], 403)
            launch.assert_not_called()
            code, answer = self.act("open_wot_perf")
            self.assertEqual((code, answer["wot_perf_installed"]), (200, True))
            self.assertEqual(launch.call_args.args[0], [str(exe), "--game-dir", str(self.root)])

    def test_lists_replays_and_captures_and_opens_a_replay(self):
        replay = self.add_replay("glacier.wotreplay", WOTREPLAY_MAGIC)
        self.add_replay("current.wotreplay")
        (self.replays / "temp.wotreplay").touch()
        self.add_capture("cap_20261210_005808")
        code, tools = self.call("GET", TOOLS)
        self.assertEqual(code, 200)
        self.assertCountEqual([x["name"] for x in tools["replays"]], ["glacier.wotreplay", "current.wotreplay"])
        self.assertTrue(tools["traces"][0]["selected"])
        with mock.patch.object(capture_api, "open_replay") as launch:
            self.assertEqual(self.act("launch", replay=replay.name)[0], 200)
            launch.assert_called_once_with(self.root, replay)
            self.assertEqual(self.act("launch", replay="../config.json")[0], 400)
        self.assertEqual(self.act("delete")[0], 400)

    def test_capture_and_cleanup_of_a_cut_short_one_use_the_helper(self):
        replay = self.add_replay("glacier.wotreplay")
        with mock.patch.object(capture_api, "is_wot_running", return_value=False), \
             mock.patch.object(capture_api.subprocess, "Popen") as launch:
            launch.return_value.poll.return_value = 0
            self.assertEqual(self.act("launch_trace", replay=replay.name)[0], 200)
            self.assertEqual(launch.call_args.args[0][3:5], [str(self.root), str(replay)])
            self.assertEqual(launch.call_args.args[0][-1], "--trace")
            (self.root / capture_api.PROFILE_STATE / capture_api.REPLAY_PENDING).touch()
            self.assertEqual(self.act("launch", replay=replay.name)[0], 200)
            self.assertNotIn("--trace", launch.call_args.args[0])
            launch.return_value.poll.return_value = None
            self.assertEqual(self.act("launch", replay=replay.name)[0], 400)
        status = self.root / capture_api.CAPTURE_STATUS
        status.write_text(json.dumps({"state": "ready", "message": "F10 is ready."}), encoding="utf-8")
        self.assertEqual(self.call("GET", TOOLS)[1]["capture"]["state"], "ready")

    def test_comparing_captures(self):
        a, b = self.add_capture("cap_20261210_005808"), self.add_capture("cap_20261210_005809")
        result = SimpleNamespace(stdout="same\n", stderr="", returncode=0)
        with mock.patch.object(capture_api.subprocess, "run", return_value=result) as compare:
            self.assertEqual(self.act("compare_traces", a=a.name, b=b.name), (200, {"comparison": "same", "passed": True}))
            self.assertTrue(Path(compare.call_args.args[0][2]).is_file())
            self.assertEqual(compare.call_args.args[0][-2:], [str(a), str(b)])
            self.assertEqual(self.act("compare_traces", a=a.name, b=a.name)[0], 400)
            self.assertEqual(self.act("compare_traces", a="../config.json", b=b.name)[0], 400)


class CaptureSessionTests(unittest.TestCase):
    def test_trace_keys_change_inside_the_proxy_section_only(self):
        ini = b"[ShadowProxy]\r\nEnabled=1\r\nLogLevel=2\r\nTrace=0\r\n[Other]\r\nTrace=0\r\n"
        staged = capture_session._capture_ini(ini, "10a615d950cdad46")
        self.assertIn(b"Enabled=1\r\nLogLevel=2\r\nTrace=1\r\nTraceCapturePS=10a615d950cdad46\r\n", staged)
        self.assertTrue(staged.endswith(b"[Other]\r\nTrace=0\r\n"))

    def test_temporary_proxy_restores_on_success_and_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = Path(tmp).resolve()
            target = client / capture_session.INI
            target.parent.mkdir()
            target.write_bytes(b"original")
            transaction = capture_session.ProfileTransaction(client, {capture_session.INI})
            for fail in (False, True):
                try:
                    with transaction.temporary({capture_session.INI: b"one session"}):
                        self.assertEqual(target.read_bytes(), b"one session")
                        if fail:
                            raise RuntimeError("replay exited")
                except RuntimeError as err:
                    self.assertTrue(fail)
                    self.assertEqual(str(err), "replay exited")
                self.assertEqual(target.read_bytes(), b"original")
                self.assertFalse(transaction.pending.exists())


class PerformancePageTests(unittest.TestCase):
    def test_every_id_used_exists(self):
        static = ROOT / "unified" / "gui_static"
        script = (static / "js" / "performance.js").read_text(encoding="utf-8")
        page = (static / "index.html").read_text(encoding="utf-8")
        ids = set(re.findall(r'id="([\w-]+)"', page))
        self.assertEqual(set(re.findall(r'\$\("([\w-]+)"\)', script)) - ids, set())
        panel = page[page.index('id="panel-performance"'):page.index('id="panel-settings"')]
        unused = {i for i in re.findall(r'id="([\w-]+)"', panel) if f'"{i}"' not in script and f'="{i}"' not in panel.replace(f'id="{i}"', "", 1)}
        self.assertEqual(unused, set())


if __name__ == "__main__":
    unittest.main()
