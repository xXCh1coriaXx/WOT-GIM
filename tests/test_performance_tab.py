"""Performance tab: the recorder helper process, its routes and the page. Never records a real program."""
import http.client
from hashlib import sha256
from io import BytesIO
import json
import os
import queue
import re
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent.parent
for part in ("unified", "perf", "textures/scripts"):
    sys.path.insert(0, str(ROOT / part))

import app_paths  # noqa: E402
import record_battle as rb  # noqa: E402
import web_gui  # noqa: E402
from unified.web import capture_api, capture_session, perf_api  # noqa: E402
from replay_lab.store import WOTREPLAY_MAGIC, WOTREPLAY_MAGIC_CURRENT  # noqa: E402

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
        self.root = root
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

    def test_tools_list_replays_and_captures_and_guard_actions(self):
        replays = self.root / "replays"
        replays.mkdir()
        metadata = b'{"mapDisplayName":"Glacier"}'
        (replays / "glacier.wotreplay").write_bytes(struct.pack("<III", WOTREPLAY_MAGIC, 1, len(metadata)) + metadata)
        (replays / "current.wotreplay").write_bytes(struct.pack("<III", WOTREPLAY_MAGIC_CURRENT, 1, len(metadata)) + metadata)
        (replays / "temp.wotreplay").touch()
        name = "checkpoint0_20261210/battle_20261210_001455"
        self.add_recording(name)
        trace = self.root / "win64/shadow_trace/cap_20261210_005808"
        trace.mkdir(parents=True)
        (trace / "pass_timings.csv").touch()
        (trace / "rt_after_d00001_o0_10a615d950cdad46.wtrc").touch()
        status, tools = self.call("GET", "/api/performance/tools")
        self.assertEqual(status, 200)
        self.assertCountEqual([x["name"] for x in tools["replays"]], ["glacier.wotreplay", "current.wotreplay"])
        self.assertEqual([x["name"] for x in tools["recordings"]], [name])
        self.assertTrue(tools["traces"][0]["selected"])
        action = {"action": "launch", "replay": "glacier.wotreplay"}
        with mock.patch.object(capture_api, "open_replay") as launch:
            self.assertEqual(self.call("POST", "/api/performance/tools", action)[0], 403)
            self.assertEqual(self.call("POST", "/api/performance/tools", action, self.token)[0], 200)
            launch.assert_called_once_with(self.root, replays / "glacier.wotreplay")
        wrong = {"action": "compare_recordings", "a": "../config.json", "b": name}
        self.assertEqual(self.call("POST", "/api/performance/tools", wrong, self.token)[0], 400)

    def test_wpr_status_waits_for_a_saved_trace(self):
        process = mock.Mock()
        process.poll.return_value = None
        with mock.patch.object(capture_api, "is_wot_running", return_value=True), \
             mock.patch.object(capture_api, "_wpr_process", return_value=process) as launch:
            status, state = self.call("POST", "/api/performance/tools", {"action": "wpr"}, self.token)
            self.assertEqual(status, 200)
            self.assertEqual(state["wpr"]["state"], "recording")
            self.assertEqual(self.call("POST", "/api/performance/tools", {"action": "wpr"}, self.token)[0], 400)
        path = launch.call_args.args[0]
        path.write_bytes(b"etl")
        process.poll.return_value = 0
        self.assertEqual(self.call("GET", "/api/performance/tools")[1]["wpr"]["path"], str(path))

    def test_candidate_replay_uses_the_temporary_helper(self):
        game_replay = self.root / "replays/glacier.wotreplay"
        game_replay.parent.mkdir()
        payload = b'{"mapDisplayName":"Glacier"}'
        game_replay.write_bytes(struct.pack("<III", WOTREPLAY_MAGIC, 1, len(payload)) + payload)
        action = {"action": "launch", "replay": game_replay.name, "checkpoint_core": "candidate"}
        self.assertEqual(self.call("POST", "/api/performance/tools", action, self.token)[0], 400)
        stage = self.captures / "checkpoint1_20261210"
        for item in ("capture-manifest.json", capture_session.BASE_CORE, capture_session.TEST_CORE):
            (stage / item).parent.mkdir(parents=True, exist_ok=True)
            (stage / item).touch()
        with mock.patch.object(capture_api, "is_wot_running", return_value=False), \
             mock.patch.object(capture_api.subprocess, "Popen") as launch:
            launch.return_value.poll.return_value = None
            code, state = self.call("POST", "/api/performance/tools", action, self.token)
        self.assertEqual(code, 200)
        self.assertTrue(state["candidate"]["available"])
        self.assertEqual(launch.call_args.args[0][-4:], ["--checkpoint", str(stage), "--variant", "candidate"])
        self.assertNotIn("--trace", launch.call_args.args[0])

    def test_benchmark_snapshots_replay_and_can_be_cancelled(self):
        replay = self.root / "glacier.wotreplay"
        metadata = b'{"mapDisplayName":"Glacier"}'
        replay.write_bytes(struct.pack("<III", WOTREPLAY_MAGIC_CURRENT, 1, len(metadata)) + metadata)
        action = {"action": "benchmark", "replay": str(replay)}
        with mock.patch.object(capture_api, "is_wot_running", return_value=False), \
             mock.patch.object(capture_api.subprocess, "Popen") as launch:
            launch.return_value.poll.return_value = None
            code, tools = self.call("POST", "/api/performance/tools", action, self.token)
            self.assertEqual(code, 200)
            self.assertEqual(tools["benchmark"]["state"], "starting")
            path = Path(tools["benchmark"]["path"])
            self.assertEqual((path / replay.name).read_bytes(), replay.read_bytes())
            args = launch.call_args.args[0]
            self.assertIn(str(path / replay.name), args)
            self.assertNotIn("--wpr", args)
            self.assertEqual(self.call("POST", "/api/performance/tools", action, self.token)[0], 400)
            self.assertEqual(self.act("start"), 409)
            self.assertEqual(self.call("POST", "/api/performance/tools", {"action": "cancel_benchmark"}, self.token)[0], 200)
            self.assertTrue((path / "cancel").exists())

    def test_comparison_forwards_distinct_repeat_runs(self):
        names = [f"battle_20261210_00000{i}" for i in range(4)]
        for name in names:
            self.add_recording(name)
        action = dict(zip(("a", "b", "a2", "b2"), names), action="compare_recordings")
        result = SimpleNamespace(stdout="test report", stderr="", returncode=0)
        with mock.patch.object(capture_api.subprocess, "run", return_value=result) as compare:
            self.assertEqual(self.call("POST", "/api/performance/tools", action, self.token),
                             (200, {"comparison": "test report", "passed": True}))
            self.assertEqual(compare.call_args.args[0][-4:],
                             ["--dir-a2", str(self.captures / names[2]), "--dir-b2", str(self.captures / names[3])])
        action["b2"] = action["a2"]
        self.assertEqual(self.call("POST", "/api/performance/tools", action, self.token)[0], 400)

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

    def test_staged_core_is_restored_after_plain_replay(self):
        def core_package(stage, unrelated=b"fixed"):
            effect = BytesIO()
            with ZipFile(effect, "w") as archive:
                archive.writestr("effect", b"\n".join([b"same"] * 18 + [stage] + [b"same"] * 2))
            package = BytesIO()
            with ZipFile(package, "w") as archive:
                archive.writestr("meta.xml", b"core")
                archive.writestr("res/engine_config.xml", unrelated)
                for version in (10, 11):
                    archive.writestr(f"res/{capture_session.DYNAMIC}.{version}.dx11.fxo", effect.getvalue())
            return package.getvalue()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            client = root / "client"
            client.mkdir()
            (client / "version.xml").write_text("<root><version>v.2.4.2.1 #1011</version></root>", encoding="utf-8")
            core = client / "mods/2.4.2.1" / capture_session.CORE_ARCHIVE
            core.parent.mkdir(parents=True)
            baseline, candidate = core_package(b"base"), core_package(b"test")
            core.write_bytes(baseline)
            stage = root / "stage"

            def stage_files(new_package):
                packages = {capture_session.BASE_CORE: baseline, capture_session.TEST_CORE: new_package}
                for name, data in packages.items():
                    target = stage / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                manifest = {"baseline_shader": f"{capture_session.fnv1a64(b'base'):016x}",
                            "candidate_shader": f"{capture_session.fnv1a64(b'test'):016x}",
                            "hashes": {name: sha256(data).hexdigest() for name, data in packages.items()}}
                (stage / "capture-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

            stage_files(candidate)
            output = root / "status.json"
            process = mock.Mock()
            process.wait.side_effect = lambda: self.assertEqual(core.read_bytes(), candidate)
            def replace_stage(data, updates):
                stages = data.splitlines()
                stages[18] = updates[18]
                return b"\n".join(stages)
            with mock.patch.object(capture_session, "extract_stages", side_effect=lambda data: data.splitlines()), \
                 mock.patch.object(capture_session, "replace_stages", side_effect=replace_stage), \
                 mock.patch.object(capture_session, "ensure_wot_not_running"), \
                 mock.patch.object(capture_session, "open_replay", return_value=process) as launch:
                capture_session.run_capture(client, root / "replay.wotreplay", output, root, trace=False,
                                            checkpoint=stage, variant="candidate")
                self.assertEqual(core.read_bytes(), baseline)
                self.assertEqual(json.loads(output.read_text())["state"], "finished")
                core.write_bytes(candidate)
                process.wait.side_effect = lambda: self.assertEqual(core.read_bytes(), baseline)
                capture_session.run_capture(client, root / "replay.wotreplay", output, root, trace=False,
                                            checkpoint=stage, variant="baseline")
                self.assertEqual(core.read_bytes(), candidate)
                core.write_bytes(baseline)
                stage_files(core_package(b"test", unrelated=b"different"))
                with self.assertRaisesRegex(ValueError, "unrelated asset"):
                    capture_session.run_capture(client, root / "replay.wotreplay", output, root, trace=False,
                                                checkpoint=stage, variant="candidate")
                self.assertEqual(launch.call_count, 2)
                self.assertEqual(core.read_bytes(), baseline)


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
