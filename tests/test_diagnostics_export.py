import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from unified import diagnostics  # noqa: E402
from tests._rust_host import RustHostServer

HOME = "C:\\Users\\Tester"


class SanitizeTests(unittest.TestCase):
    def setUp(self):
        for patcher in (mock.patch.object(diagnostics.os.path, "expanduser", return_value=HOME),
                        mock.patch.object(diagnostics, "_username", return_value="Tester")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.clean = diagnostics.sanitizer()

    def test_home_path_any_case_and_slash_style(self):
        self.assertEqual(self.clean("C:\\Users\\Tester\\AppData"), "%USERPROFILE%\\AppData")
        self.assertEqual(self.clean("c:/users/tester/x"), "%USERPROFILE%/x")
        self.assertEqual(self.clean("C:\\\\Users\\\\Tester\\\\x"), "%USERPROFILE%\\\\x")

    def test_private_fields(self):
        for value in ('Authorization: Bearer abc123', 'accountDBID=abc123', '"token": "abc123"', 'password=abc123'):
            self.assertNotIn("abc123", self.clean(value))
        self.assertEqual(diagnostics.sanitize_config({"accounts": [{"id": 43}], "api_key": "test"}, self.clean), {})

    def test_username_replaced(self):
        self.assertEqual(self.clean("hello tester!"), "hello <user>!")
        self.assertEqual(self.clean("Testers testerA tester_1"), "Testers testerA <user>_1")

    def test_config_drops_secret_keys_at_any_depth(self):
        cfg = {"game_dir": "D:\\Games", "api_token": "t", "nested": {"Password": "p", "keep": "C:\\Users\\Tester\\a",
               "list": [{"csrf_value": 1, "session_id": 2, "ok": 3, "client_Secret": 4}]}}
        out = diagnostics.sanitize_config(cfg, self.clean)
        self.assertEqual(out, {"game_dir": "D:\\Games",
                               "nested": {"keep": "%USERPROFILE%\\a", "list": [{"ok": 3}]}})


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.game = root / "game"
        (self.game / "win64").mkdir(parents=True)
        self.lab = root / "lab"
        self.lab.mkdir()
        self.data = root / "data"
        self.cfg_path = str(root / "config.json")
        self.cfg = {"game_dir": str(self.game), "secret_key": "s", "note": f"{HOME}\\mods"}
        for patcher in (
            mock.patch.object(diagnostics.os.path, "expanduser", return_value=HOME),
            mock.patch.object(diagnostics, "_username", return_value="Tester"),
            mock.patch.object(diagnostics, "ensure_unified_config", return_value=self.cfg),
            mock.patch.object(diagnostics.app_paths, "runtime_paths", return_value={"out_dir": str(root / "mod")}),
            mock.patch.object(diagnostics.app_paths, "DATA_ROOT", str(self.data)),
            mock.patch.dict(os.environ, {"WOT_GIM_REPLAY_LAB_DIR": str(self.lab)}),
            mock.patch("unified.verify_unified.run_unified_verification",
                       return_value={"ok": False, "checks": [{"name": "Core", "ok": False, "detail": f"{HOME}\\x"}]}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _export(self):
        return diagnostics.export_diagnostics(self.cfg_path)

    def test_zip_contents_missing_and_works_during_job(self):
        (self.lab / "studio.log").write_text(f"error at {HOME}\\file by Tester", encoding="utf-8")
        body = self._export()
        self.assertTrue(body["ok"])
        self.assertEqual(body["missing"], ["eu_shadow_proxy.log", "wot_cpu_opt.log"])
        self.assertEqual(body["files"], ["studio.log", "config.json", "verify.txt"])
        self.assertEqual(Path(body["path"]).parent, self.data / "diagnostics")
        self.assertRegex(Path(body["path"]).name, r"^wotgim-diagnostics-\d{8}-\d{6}\.zip$")
        with zipfile.ZipFile(body["path"]) as archive:
            self.assertTrue(all(i.compress_type == zipfile.ZIP_DEFLATED for i in archive.infolist()))
            self.assertEqual(archive.read("studio.log").decode(), "error at %USERPROFILE%\\file by <user>")
            config = json.loads(archive.read("config.json"))
            self.assertEqual(config["game_dir"], "%GAME%")
            self.assertNotIn("secret_key", config)
            self.assertEqual(config["note"], "%USERPROFILE%\\mods")
            verify = archive.read("verify.txt").decode()
            self.assertIn("Latest job status: unknown", verify)
            self.assertIn("WOT G.I.M.", verify)
            self.assertIn("[FAIL] Core: %USERPROFILE%\\x", verify)

    def test_logs_truncated_to_last_mib(self):
        big = b"A" * 2048 + b"B" * diagnostics.MAX_LOG_BYTES
        (self.game / "win64" / "eu_shadow_proxy.log").write_bytes(big)
        (self.game / "win64" / "wot_cpu_opt.log").write_text(f"log at {HOME}\\win64 by Tester", encoding="utf-8")
        body = self._export()
        self.assertIn("eu_shadow_proxy.log", body["files"])
        self.assertIn("wot_cpu_opt.log", body["files"])
        with zipfile.ZipFile(body["path"]) as archive:
            text = archive.read("eu_shadow_proxy.log").decode()
            cpu_log = archive.read("wot_cpu_opt.log").decode()
        self.assertTrue(text.startswith("[truncated"))
        self.assertNotIn("A", text.split("\n", 1)[1])
        self.assertEqual(len(text.split("\n", 1)[1]), diagnostics.MAX_LOG_BYTES)
        self.assertEqual(cpu_log, "log at %USERPROFILE%\\win64 by <user>")

    def test_verification_error_is_recorded(self):
        with mock.patch("unified.verify_unified.run_unified_verification", side_effect=RuntimeError("boom")):
            body = self._export()
        with zipfile.ZipFile(body["path"]) as archive:
            self.assertIn("could not run: RuntimeError: boom", archive.read("verify.txt").decode())

    def test_oserror_propagates_and_rust_route_exports(self):
        with mock.patch.object(diagnostics.os, "makedirs", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                diagnostics.export_diagnostics(self.cfg_path)

    def test_rust_host_diagnostics_export_endpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg_path.write_text(json.dumps({"schema_version": 1, "game_dir": tmp, "tanks": []}), encoding="utf-8")
            with RustHostServer(cfg_path, data_dir=tmp) as host:
                st, body, _ = host.request("POST", "/api/diagnostics/export", body={}, auth=True)
                self.assertEqual(st, 200, body)
                self.assertTrue(body["ok"])
                self.assertTrue(Path(body["path"]).is_file())


if __name__ == "__main__":
    unittest.main()
