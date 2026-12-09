"""Performance tab: the recorder helper process, its routes and the page. Never records a real program."""
import http.client
import json
import os
import queue
import re
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for part in ("unified", "perf", "textures/scripts"):
    sys.path.insert(0, str(ROOT / part))

import app_paths  # noqa: E402
import record_battle as rb  # noqa: E402
import web_gui  # noqa: E402
from unified.web import perf_api  # noqa: E402

# Speaks the same protocol as record_battle.py --serve, without a hotkey, sounds or PresentMon.
FAKE_RECORDER = '''
import json, sys
def say(state, **more): print(json.dumps({"state": state, "message": "", **more}), flush=True)
say("ready", hotkey=True)
for line in sys.stdin:
    if line.strip() == "start": say("recording", started=1.0)
    elif line.strip() == "stop": say("saving"); say("ready", saved="C:/x/battle_20261209_213000")
    elif line.strip() == "quit": break
'''
SUMMARY = {"frames": {"seconds": 60.0, "avg_fps": 100.0, "low_1pct_fps": 60.0}, "spikes": {"count": 2}, "verdict": ["GPU"]}


def wait_for(check, timeout=15.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


class PerformanceRouteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        script = root / "fake_recorder.py"
        script.write_text(FAKE_RECORDER, encoding="utf-8")
        self.captures = root / "perf_captures"
        config = root / "config.json"
        config.write_text(json.dumps({"game_dir": str(root), "paths": {"storage_root": str(root)}}), encoding="utf-8")
        patcher = mock.patch.object(perf_api, "RECORDER_SCRIPT", str(script))
        patcher.start()
        self.addCleanup(patcher.stop)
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

    def act(self, action):
        return self.call("POST", "/api/performance/recorder", {"action": action}, self.token)[0]

    def wait_state(self, state):
        self.assertTrue(wait_for(lambda: self.call("GET", "/api/performance")[1]["state"] == state),
                        self.call("GET", "/api/performance")[1])
        return self.call("GET", "/api/performance")[1]

    def add_recording(self, name, summary=True):
        folder = self.captures / name
        folder.mkdir(parents=True)
        if summary:
            (folder / "summary.json").write_text(json.dumps(SUMMARY), encoding="utf-8")

    def test_off_until_turned_on_then_start_stop_and_off(self):
        self.assertEqual(self.call("GET", "/api/performance")[1]["state"], "off")
        self.assertEqual(self.act("stop"), 200)
        self.assertEqual(self.call("GET", "/api/performance")[1]["state"], "off")
        self.assertEqual(self.act("on"), 200)
        self.wait_state("ready")
        self.act("start")
        self.assertEqual(self.wait_state("recording")["started"], 1.0)
        self.act("stop")
        self.assertTrue(self.wait_state("ready")["saved"].endswith("battle_20261209_213000"))
        self.act("off")
        self.assertNotIn("error", self.wait_state("off"))

    def test_start_turns_the_recorder_on(self):
        self.act("start")
        self.wait_state("recording")

    def test_control_needs_the_session_token_and_a_known_action(self):
        self.assertEqual(self.call("POST", "/api/performance/recorder", {"action": "on"})[0], 403)
        self.assertEqual(self.act("delete"), 400)
        self.assertEqual(self.call("GET", "/api/performance")[1]["state"], "off")

    def test_restart_waits_for_a_recording(self):
        self.act("start")
        self.wait_state("recording")
        with mock.patch.object(web_gui, "_spawn_replacement_gui") as spawn:
            self.assertEqual(self.call("POST", "/api/restart", {}, self.token)[0], 409)
        spawn.assert_not_called()

    def test_a_crashed_recorder_says_why(self):
        Path(perf_api.RECORDER_SCRIPT).write_text("raise SystemExit('no such thing')", encoding="utf-8")
        self.act("on")
        self.assertTrue(wait_for(lambda: "error" in self.call("GET", "/api/performance")[1]))
        status = self.call("GET", "/api/performance")[1]
        self.assertEqual(status["state"], "off")
        self.assertIn("no such thing", status["message"])

    def test_recordings_newest_first(self):
        self.assertEqual(self.call("GET", "/api/performance/recordings")[1]["recordings"], [])
        self.add_recording("battle_20261208_200000")
        self.add_recording("battle_20261209_200000", summary=False)
        self.add_recording("something_else")
        data = self.call("GET", "/api/performance/recordings")[1]
        self.assertEqual([r["name"] for r in data["recordings"]], ["battle_20261209_200000", "battle_20261208_200000"])
        self.assertTrue(data["recordings"][0]["failed"])
        self.assertEqual(data["recordings"][1]["avg_fps"], 100.0)

    def test_reading_one_recording(self):
        self.add_recording("battle_20261208_200000")
        read = lambda name: self.call("GET", f"/api/performance/recording?name={name}")  # noqa: E731
        self.assertEqual(read("battle_20261208_200000"), (200, SUMMARY))
        self.assertEqual(read("battle_20200101_000000")[0], 404)
        self.assertEqual(read("..%2F..%2Fconfig")[0], 400)

    def test_code_reload_keeps_a_running_recording_and_replaces_an_idle_one(self):
        class OldRecorder(perf_api.BattleRecorder):
            """Same class from before a reload."""
        old = OldRecorder("x")
        server = SimpleNamespace(battle_recorder=old)
        old._status = {"state": "recording"}
        self.assertIs(perf_api.recorder_for(server, "x"), old)
        old._status = {"state": "off"}
        self.assertIs(type(perf_api.recorder_for(server, "x")), perf_api.BattleRecorder)


class RecorderLoopTests(unittest.TestCase):
    def run_loop(self, commands, begin):
        seen = []
        recorder = rb.Recorder(begin, None, lambda state, message, **more: seen.append((state, message, more)))
        recorder.commands = queue.SimpleQueue()
        for command in commands:
            recorder.commands.put(command)
        with mock.patch.object(rb, "signal"):
            recorder.run()
        return seen

    def test_quit_saves_a_running_recording(self):
        capture = mock.Mock(dir=Path("battle_x"))
        capture.finished.return_value = ""
        seen = self.run_loop(["start", "quit"], lambda: capture)
        self.assertEqual([s[0] for s in seen], ["ready", "recording", "saving", "ready"])
        capture.stop.assert_called_once()
        capture.finish.assert_called_once()
        self.assertEqual(seen[-1][2]["saved"], "battle_x")

    def test_a_failed_start_is_reported_and_the_loop_goes_on(self):
        def begin():
            raise rb.CaptureError("the game is not running")
        seen = self.run_loop(["start", "quit"], begin)
        self.assertIn("the game is not running", seen[-1][1])
        self.assertTrue(seen[-1][2]["error"])

    def test_child_processes_never_share_the_command_pipe(self):
        # A child that inherits the pipe hangs on start while another thread reads it.
        source = (ROOT / "perf" / "record_battle.py").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"subprocess\.(?:run|Popen)\(", source)), source.count("stdin=subprocess.DEVNULL"))


class PerformancePageTests(unittest.TestCase):
    def test_every_id_used_exists(self):
        static = ROOT / "unified" / "gui_static"
        script = (static / "js" / "performance.js").read_text(encoding="utf-8")
        ids = set(re.findall(r'id="([\w-]+)"', (static / "index.html").read_text(encoding="utf-8") + script))
        self.assertEqual(set(re.findall(r'\$\("([\w-]+)"\)', script)) - ids, set())

    def test_recordings_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(app_paths.perf_captures_dir({"paths": {"storage_root": folder}}), os.path.join(folder, "perf_captures"))
            gone = os.path.join(folder, "gone")
            self.assertEqual(app_paths.perf_captures_dir({"paths": {"storage_root": gone}}), os.path.join(app_paths.DATA_ROOT, "perf_captures"))


if __name__ == "__main__":
    unittest.main()
