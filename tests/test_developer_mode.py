"""Offline developer-mode contracts. No launch, download or real board."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests._rust_host import RustHostServer
from unified.inspector import capture_api


class DeveloperModeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = self.root / "config.json"
        self.gui = self.root / "gui.json"
        self.game = self.root / "game"
        self.game.mkdir()
        self.frames = self.root / "frame_captures"
        self.frames.mkdir()
        self.frame = self.frames / "sample.rdc"
        self.frame.write_bytes(b"fixture")
        self.original = {"schema_version": 1, "game_dir": str(self.game), "shadows": {"diagnostic_logs": False},
                         "ui": {"remember_window": False}, "paths": {"storage_root": str(self.root)}}
        self.cfg.write_text(json.dumps(self.original))
        self.env = {"WOT_GIM_GUI_STATE_PATH": str(self.gui), "WOT_GIM_ENGINEERING_CONNECTOR": "",
                    "WOT_GIM_DEVELOPER_MODE": "1", "WOT_GAME_DIR": str(self.game), "WOT_GIM_DATA_DIR": str(self.root)}

    def start(self):
        host = RustHostServer(self.cfg, data_dir=self.root, game_dir=self.game, extra_env=self.env).start()
        self.addCleanup(host.stop)
        return host

    def test_welcome_only_for_missing_config_and_only_once(self):
        host = self.start()
        self.assertFalse(host.request("GET", "/api/bootstrap")[1]["ui_state"]["first_launch"])
        self.cfg.unlink()
        self.assertTrue(host.request("GET", "/api/bootstrap")[1]["ui_state"]["first_launch"])
        self.assertEqual(host.request("POST", "/api/ui-state", {"interface_mode": "bad"}, auth=True)[0], 400)
        self.assertEqual(host.request("POST", "/api/ui-state", {"interface_mode": "simple", "welcome_done": True}, auth=True)[0], 200)
        ui = host.request("GET", "/api/bootstrap")[1]["ui_state"]
        self.assertFalse(ui["first_launch"])
        self.assertEqual(ui["interface_mode"], "simple")
        self.assertFalse(self.cfg.exists())

    def test_palette_is_ui_only_and_survives_restart(self):
        host = self.start()
        self.assertEqual(host.request("POST", "/api/ui-state", {"palette": "unknown"}, auth=True)[0], 400)
        for palette in ("olive", "steel", "gunmetal", "brass"):
            self.assertEqual(host.request("POST", "/api/ui-state", {"palette": palette}, auth=True)[0], 200)
            self.assertEqual(host.request("GET", "/api/ui-state")[1]["palette"], palette)
        host.stop()
        self.assertEqual(self.start().request("GET", "/api/bootstrap")[1]["ui_state"]["palette"], "brass")
        self.assertEqual(json.loads(self.cfg.read_text()), self.original)

    def test_default_restart_disable_and_stale_state(self):
        host = self.start()
        self.assertEqual(host.request("POST", "/api/developer-mode", {"enabled": True}, auth=False)[0], 403)
        self.assertEqual(host.request("POST", "/api/developer-mode", {"enabled": "true"}, auth=True)[0], 400)
        self.assertEqual(host.request("GET", "/api/inspector")[0], 404)
        self.assertEqual(host.request("POST", "/api/developer-mode", {"enabled": True}, auth=True)[0], 200)
        host.stop()
        host = self.start()
        self.assertEqual(host.request("GET", "/api/inspector")[1]["captures"][0]["name"], self.frame.name)
        self.assertFalse(host.request("GET", "/api/engineering")[1]["connected"])
        self.assertEqual(host.request("POST", "/api/engineering", {}, auth=True)[0], 404)
        self.assertEqual(host.request("GET", "/api/engineering/ui.js")[0], 404)
        self.gui.write_text(json.dumps({"tab": "inspector", "replayF10": True, "capture": True, "window": {"x": 4}}))
        self.assertEqual(host.request("POST", "/api/developer-mode", {"enabled": False}, auth=True)[0], 200)
        self.assertEqual(json.loads(self.gui.read_text()), {"window": {"x": 4}})
        self.assertEqual(json.loads(self.cfg.read_text()), self.original)
        host.stop()
        host = self.start()
        for path in ("/api/inspector", "/api/inspector/picture?name=sample.rdc", "/api/engineering/ui.css"):
            self.assertEqual(host.request("GET", path)[0], 404)
        for path, body in [("/api/inspector", {"action": "launch_capture", "replay": "fixture.wotreplay"}),
                           ("/api/replay-lab/fsr", {"capture": True, "replay_path": "fixture.wotreplay"}),
                           ("/api/setup/run", {"action": "renderdoc"})]:
            self.assertEqual(host.request("POST", path, body, auth=True)[0], 404)
        self.assertEqual(self.frame.read_bytes(), b"fixture")
        self.assertEqual(list(self.game.iterdir()), [])

    def test_stale_worker_flags_fail_before_dispatch(self):
        for args in (["fsr-replay", "--capture", "--replay-path", "fixture.wotreplay"],
                     ["inspector-action"], ["inspector-picture", "--name", self.frame.name], ["fsr-status"]):
            result = subprocess.run([sys.executable, "-B", "-m", "unified.worker", "--config", str(self.cfg), *args],
                                    input='{"action":"launch_capture"}', text=True, capture_output=True,
                                    env=os.environ | self.env, timeout=15)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Developer mode is off", result.stdout)

    def test_detached_helper_rejects_stale_args_before_touching_files(self):
        for config in ([], ["--config", str(self.cfg)]):
            result = subprocess.run(
                [sys.executable, "-B", "-m", "unified.inspector.capture_session", str(self.game),
                 "fixture.wotreplay", str(self.game / "status.json"), str(self.root / "mods"),
                 *config, "--capture", str(self.frames)], capture_output=True, text=True, timeout=15,
                env=os.environ | self.env,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("Developer mode is off", result.stderr)
            self.assertEqual(list(self.game.iterdir()), [])
            self.assertEqual(self.frame.read_bytes(), b"fixture")

    def test_capture_helper_never_starts_when_disabled(self):
        with mock.patch.object(capture_api, "_replay", return_value=self.game / "fixture.wotreplay"), \
             mock.patch.object(capture_api.subprocess, "Popen") as launch:
            with self.assertRaisesRegex(ValueError, "Developer mode is off"):
                capture_api.CaptureTools().action(self.original, {"action": "launch_capture"})
            launch.assert_not_called()
