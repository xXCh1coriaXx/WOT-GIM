"""HTTP route contract, Rust/Python parity, and worker IPC tests through RustHostServer."""

from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests._rust_host import RustHostServer
from textures.scripts import app_paths
from unified import setup_assistant as sa
from unified.inspector import capture_api
from unified.replay_lab.store import WOTREPLAY_MAGIC_CURRENT

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_minimal_config(path: Path, game_dir: Path, storage_root: Path, **extra: object) -> dict:
    cfg = {
        "schema_version": 1,
        "ui": {"developer_mode": True},
        "game_dir": str(game_dir),
        "tanks": [],
        "paths": {"storage_root": str(storage_root), "custom_folders": False},
        **extra,
    }
    path.write_text(json.dumps(cfg), encoding="utf-8")
    return cfg


class HostRouteContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name).resolve()
        cls.game_dir = cls.root / "game"
        cls.storage_dir = cls.root / "storage"
        (cls.game_dir / "replays").mkdir(parents=True)
        (cls.storage_dir / "cache_upscaled").mkdir(parents=True)
        cls.cfg_path = cls.root / "config.json"
        _write_minimal_config(cls.cfg_path, cls.game_dir, cls.storage_dir, upscale_mode="fast")
        cls.host = RustHostServer(cls.cfg_path, data_dir=cls.root, game_dir=cls.game_dir).start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.host.stop()
        cls._tmp.cleanup()

    def test_protected_post_routes_require_session_token(self) -> None:
        cases = (
            ("/api/config", {"revision": "bad", "config": {}}),
            ("/api/setup/run", {"action": "tools"}),
            ("/api/inspector", {"action": "show", "name": "x.rdc"}),
            ("/api/storage/tanks/clear", {"tank": "germany:G00_Test"}),
            ("/api/actions/build", {"target": "core"}),
            ("/api/open-folder", {"path": str(self.root)}),
        )
        for path, body in cases:
            with self.subTest(path=path):
                code, data, _ = self.host.request("POST", path, body=body, auth=False)
                self.assertEqual(code, 403)
                self.assertIsInstance(data, dict)
                self.assertTrue(data.get("error"), f"Missing error message on 403 for {path}: {data}")

    def test_safe_get_routes_return_expected_schemas(self) -> None:
        expected_keys = {
            "/api/session": ("token",),
            "/api/schema": ("graphics", "config_and_textures"),
            "/api/bootstrap": ("config", "status", "revision"),
            "/api/status": ("sync_plan", "job_running", "config_revision"),
            "/api/config": ("config", "revision", "available_models", "fixed_models"),
            "/api/ui-state": ("tab",),
            "/api/game-running": ("running",),
            "/api/setup": ("items", "pending", "renderdoc_ready"),
            "/api/diagnostics": ("compute", "git"),
            "/api/catalog": ("vehicles", "total"),
            "/api/garage": (),
            "/api/vehicle-facts": (),
            "/api/replay-lab": ("replays_dir", "client_replays", "total", "fsr_replay"),
            "/api/storage": (),
            "/api/maintenance/stale-versions": ("groups",),
            "/api/maintenance/unused-cache": (),
            "/api/storage/tanks": (),
            "/api/inspector": ("renderdoc", "replays", "captures", "capture"),
        }
        for path, keys in expected_keys.items():
            with self.subTest(path=path):
                code, data, _ = self.host.request("GET", path)
                self.assertEqual(code, 200, f"{path} returned {code}: {data}")
                self.assertIsInstance(data, dict, f"{path} did not return JSON object: {data!r}")
                for key in keys:
                    self.assertIn(key, data, f"{path} missing key {key!r}")

    def test_post_routes_return_exact_validation_errors(self) -> None:
        outside_dir = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        cases = (
            ("/api/actions/build", {"target": "--bad"}, 400, "Invalid build target"),
            ("/api/actions/cancel", {}, 409, "There is no active job to cancel"),
            ("/api/setup/run", {"action": "bogus"}, 400, "Unknown setup step"),
            ("/api/storage/migrate", {}, 400, "paths object is required"),
            ("/api/replay-lab/launch", {}, 400, "replay_path is required"),
            (
                "/api/replay-lab/fsr",
                {"replay_path": "a.wotreplay", "mods": "yes"},
                400,
                "mods and capture must be true or false",
            ),
            ("/api/storage/tanks/clear", {}, 400, "tank is required"),
            ("/api/storage/tanks/clear", {"tank": "--flag"}, 400, "Invalid tank key"),
            (
                "/api/inspector",
                {"action": "launch_capture", "replay": "missing.wotreplay"},
                400,
                "The replay file is missing or invalid",
            ),
            ("/api/open-folder", {}, 400, "Folder path is required"),
            ("/api/open-folder", {"path": str(outside_dir)}, 403, "outside WOT G.I.M"),
        )
        for path, body, expected_code, expected_substr in cases:
            with self.subTest(path=path, body=body):
                code, data, _ = self.host.request("POST", path, body=body, auth=True)
                self.assertEqual(code, expected_code, f"{path} {body}: {data}")
                self.assertIsInstance(data, dict)
                self.assertIn(expected_substr, data.get("error", ""))

        code, data, _ = self.host.request("POST", "/api/restart", body={}, auth=True)
        self.assertEqual(code, 200)
        self.assertEqual(data, {"ok": True, "reloaded": True})


class RustPythonParityTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.game_dir = self.root / "game"
        self.storage_dir = self.root / "storage"
        (self.game_dir / "replays").mkdir(parents=True)
        self.storage_dir.mkdir(parents=True)
        self.cfg_path = self.root / "config.json"
        self.cfg = _write_minimal_config(self.cfg_path, self.game_dir, self.storage_dir, upscale_mode="fast")
        self.host = RustHostServer(self.cfg_path, data_dir=self.root, game_dir=self.game_dir).start()
        self.addCleanup(self.host.stop)

    def test_inspector_get_matches_python_capture_tools(self) -> None:
        meta = b'{"mapDisplayName":"Prokhorovka"}'
        (self.game_dir / "replays" / "battle.wotreplay").write_bytes(
            struct.pack("<III", WOTREPLAY_MAGIC_CURRENT, 1, len(meta)) + meta
        )
        status_path = self.game_dir / capture_api.CAPTURE_STATUS
        status_path.parent.mkdir(parents=True, exist_ok=True)
        status_path.write_text(json.dumps({"state": "ready", "message": "F10 is ready."}), encoding="utf-8")

        cap_dir = self.storage_dir / "frame_captures"
        cap_dir.mkdir(parents=True, exist_ok=True)
        (cap_dir / "wot_test.rdc").write_bytes(b"RDOC")
        (cap_dir / "wot_test.json").write_text(
            json.dumps({"replay": "battle.wotreplay", "mods": True, "fsr": False}),
            encoding="utf-8",
        )

        code, rust_data, _ = self.host.request("GET", "/api/inspector")
        self.assertEqual(code, 200)
        py_data = capture_api.CaptureTools().status(self.cfg)

        self.assertEqual(rust_data["renderdoc"], py_data["renderdoc"])
        self.assertEqual(rust_data["replays"], py_data["replays"])
        self.assertEqual(rust_data["capture"], py_data["capture"])
        rust_caps = [(c["name"], c["replay"], c["mods"], c["fsr"]) for c in rust_data["captures"]]
        py_caps = [(c["name"], c["replay"], c["mods"], c["fsr"]) for c in py_data["captures"]]
        self.assertEqual(rust_caps, py_caps)

    def test_setup_get_matches_python_assess_core_states(self) -> None:
        code, rust_setup, _ = self.host.request("GET", "/api/setup")
        self.assertEqual(code, 200)
        with mock.patch.object(app_paths, "DATA_ROOT", str(self.root)):
            py_setup = sa.assess(self.cfg)

        rust_items = {item["id"]: item for item in rust_setup["items"]}
        py_items = {item["id"]: item for item in py_setup["items"]}
        for key in ("tools", "directml", "models", "renderdoc", "game"):
            self.assertEqual(rust_items[key]["state"], py_items[key]["state"], f"mismatch on {key}")
        self.assertEqual(rust_setup["streaming_profile"], py_setup["streaming_profile"])


class WorkerIpcProtocolTests(unittest.TestCase):
    def test_inspector_action_preserves_utf8_stdin_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            _write_minimal_config(cfg_path, root / "game", root / "storage")
            proc = subprocess.run(
                [sys.executable, "-u", "-m", "unified.worker", "--config", str(cfg_path), "inspector-action"],
                input=json.dumps({"action": "show", "name": "nonexistent_\u00fc.rdc"}),
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc.returncode, 1, proc.stderr)
            events = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
            self.assertEqual(events[-1]["event"], "error")
            self.assertEqual(events[-1]["message"], "This frame is gone. Click Refresh")

    def test_cancel_command_on_stdin_triggers_cancellation_for_non_payload_commands(self) -> None:
        import threading
        from unified import worker

        r_fd, w_fd = os.pipe()
        orig_stdin = sys.stdin
        cancel_event = threading.Event()
        try:
            os.write(w_fd, b'{"cmd":"cancel"}\n')
            os.close(w_fd)
            w_fd = -1
            sys.stdin = os.fdopen(r_fd, "r", encoding="utf-8")
            r_fd = -1
            worker._install_cancellation(cancel_event, watch_stdin=True)
            self.assertTrue(cancel_event.wait(timeout=2.0))
        finally:
            sys.stdin.close() if sys.stdin is not orig_stdin else None
            sys.stdin = orig_stdin
            if w_fd >= 0:
                os.close(w_fd)
            if r_fd >= 0:
                os.close(r_fd)


if __name__ == "__main__":
    unittest.main()
