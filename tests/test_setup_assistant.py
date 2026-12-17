"""Setup Assistant: per-PC recommendations, verified downloads, and the app/data folder split."""

import contextlib
import hashlib
import http.client
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

from textures.scripts import app_paths  # noqa: E402
from unified import setup_assistant as sa  # noqa: E402
from unified import web_gui  # noqa: E402

GIB = 1 << 30
AMD = {"name": "AMD Radeon RX 9070 XT", "vendor": "AMD", "vendor_id": 0x1002, "vram_bytes": 16 * GIB}


class AppPathsTests(unittest.TestCase):
    def test_checkout_keeps_data_next_to_code(self):
        with mock.patch.dict(os.environ), mock.patch.object(app_paths, "INSTALL_MARKER", os.path.join(REPO_ROOT, "nope.json")):
            os.environ.pop(app_paths.DATA_DIR_ENV, None)
            self.assertEqual(app_paths.resolve_data_root(), app_paths.APP_ROOT)

    def test_install_marker_and_env_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = os.path.join(tmp, "install.json")
            with open(marker, "w", encoding="utf-8") as fh:
                json.dump({"data_dir": os.path.join(tmp, "data"), "version": "9.9.9"}, fh)
            with mock.patch.dict(os.environ), mock.patch.object(app_paths, "INSTALL_MARKER", marker):
                os.environ.pop(app_paths.DATA_DIR_ENV, None)
                self.assertEqual(app_paths.resolve_data_root(), os.path.join(tmp, "data"))
                self.assertTrue(app_paths.is_installed())
                os.environ[app_paths.DATA_DIR_ENV] = os.path.join(tmp, "env")
                self.assertEqual(app_paths.resolve_data_root(), os.path.join(tmp, "env"))

    def test_broken_marker_falls_back_to_app_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = os.path.join(tmp, "install.json")
            with open(marker, "w", encoding="utf-8") as fh:
                fh.write("{broken")
            with mock.patch.dict(os.environ), mock.patch.object(app_paths, "INSTALL_MARKER", marker):
                os.environ.pop(app_paths.DATA_DIR_ENV, None)
                self.assertEqual(app_paths.resolve_data_root(), app_paths.APP_ROOT)

    def test_version_file(self):
        with open(os.path.join(REPO_ROOT, "VERSION"), encoding="utf-8") as fh:
            self.assertEqual(app_paths.app_version(), fh.read().strip())


class AssessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.cfg = {"game_dir": os.path.join(self.tmp, "no_game"), "profile": "stock",
                    "am_model": "ultrasharp-4x", "anm_model": "4x-Normal-RG0-DXT5nm"}
        self.patches = {
            "list_gpu_adapters": mock.patch.object(sa.hw_compute, "list_gpu_adapters", return_value=[AMD]),
            "directml_version": mock.patch.object(sa, "directml_version", return_value=None),
            "webview2_version": mock.patch.object(sa, "webview2_version", return_value="140.0"),
            "vcredist_installed": mock.patch.object(sa, "vcredist_installed", return_value=True),
            "missing_tools": mock.patch.object(sa, "missing_tools", return_value=[]),
            "missing_models": mock.patch.object(sa, "missing_models",
                                                return_value=[]),
        }
        self.mocks = {name: p.start() for name, p in self.patches.items()}
        for p in self.patches.values():
            self.addCleanup(p.stop)
        data = mock.patch.object(app_paths, "DATA_ROOT", self.tmp)
        data.start()
        self.addCleanup(data.stop)

    def _items(self):
        result = sa.assess(self.cfg)
        return {item["id"]: item for item in result["items"]}, result["pending"]

    def test_fast_skips_runtime_and_models(self):
        self.cfg["upscale_mode"] = "fast"
        items, pending = self._items()
        self.assertEqual(pending, [])
        for key in ("directml", "models"):
            self.assertEqual(items[key]["state"], "optional")
        self.mocks["missing_models"].assert_not_called()
        self.mocks["directml_version"].assert_not_called()

    def test_runtime_blocks_models(self):
        self.mocks["missing_models"].return_value = ["am"]
        items, pending = self._items()
        self.assertEqual(pending, ["directml"])
        self.assertTrue(items["models"]["blocked"])

    def test_missing_tools_blocks_models(self):
        self.mocks["directml_version"].return_value = "2026.4.1"
        self.mocks["missing_tools"].return_value = ["texconv.exe"]
        self.mocks["missing_models"].return_value = ["am"]
        items, pending = self._items()
        self.assertEqual(items["tools"]["state"], "action")
        self.assertEqual(items["models"]["blocked"], "Download the texture converter first.")
        self.assertEqual(pending, ["tools"])

    def test_ready_pc_has_nothing_pending(self):
        self.mocks["directml_version"].return_value = "2026.4.1"
        items, pending = self._items()
        self.assertEqual(pending, [])
        self.assertEqual({items[k]["state"] for k in ("gpu", "directml", "tools", "models", "webview2")}, {"ok"})
        self.assertEqual(items["game"]["action"], "set-game-dir")

    def test_missing_vcredist_and_webview2_are_flagged_with_links(self):
        self.mocks["vcredist_installed"].return_value = False
        self.mocks["webview2_version"].return_value = None
        items, _ = self._items()
        self.assertEqual(items["vcredist"]["link"], sa.VCREDIST_URL)
        self.assertEqual(items["webview2"]["state"], "warning")

    def test_the_detected_card_and_fitting_profile_are_reported(self):
        result = sa.assess(self.cfg)
        self.assertEqual(result["gpus"], [{"name": AMD["name"], "vram_bytes": 16 * GIB}])
        self.assertEqual(result["streaming_profile"], "enthusiast")
        self.mocks["list_gpu_adapters"].return_value = []
        result = sa.assess(self.cfg)
        self.assertEqual((result["gpus"], result["streaming_profile"]), ([], "stock"))

    def test_vram_note_mentions_profile_mismatch(self):
        items, _ = self._items()
        self.assertIn("enthusiast", items["vram"]["detail"])
        self.assertIn("your setting: stock", items["vram"]["detail"])


class MissingModelsTests(unittest.TestCase):
    def test_selective_install_uses_span_only(self):
        from textures.scripts import setup_models as models
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(models, "download_bytes", return_value=b"weights") as fetch, mock.patch.object(models, "build_span_onnx") as build:
            build.side_effect = lambda src, dst, verify: dst.write_bytes(src.read_bytes())
            models.install_onnx_models(tmp, models=[models.SPAN_MODEL_NAME])
            models.install_onnx_models(tmp, models=[models.SPAN_MODEL_NAME])
            models.install_onnx_models(tmp, models=[])
            fetch.assert_called_once()
            build.assert_called_once()
            self.assertEqual([p.name for p in Path(tmp).iterdir()], [models.SPAN_MODEL_NAME + ".onnx"])

    def test_required_models_by_mode(self):
        from textures.scripts import setup_models as models
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sa, "ONNX_MODELS_DIR", tmp):
            self.assertEqual(sa.missing_models({}), list(models.MODELS))
            self.assertEqual(sa.missing_models({"upscale_mode": "fast"}), [])
            self.assertEqual(sa.missing_models({"upscale_mode": "light"}), [models.SPAN_MODEL_NAME])
            Path(tmp, models.SPAN_MODEL_NAME + ".onnx").write_bytes(b"span")
            self.assertEqual(sa.missing_models({"upscale_mode": "light"}), [])
            self.assertEqual(len(sa.missing_models({})), 2)


class _FakeResponse(io.BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class DownloadTests(unittest.TestCase):
    def test_cancelled_download_skips_the_network(self):
        cancel = threading.Event()
        cancel.set()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sa.urllib.request, "urlopen") as opener:
            with self.assertRaises(sa.BuildCancelled):
                sa._download("https://example.invalid/x", "0" * 64, os.path.join(tmp, "tool.exe"),
                             lambda m: None, cancel)
            opener.assert_not_called()

    def test_checksum_mismatch_discards_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "sub", "tool.exe")
            with mock.patch.object(sa.urllib.request, "urlopen", return_value=_FakeResponse(b"evil")):
                with self.assertRaisesRegex(RuntimeError, "Checksum mismatch"):
                    sa._download("https://example.invalid/x", "0" * 64, dest, lambda m: None, None)
            self.assertFalse(os.path.exists(dest))
            self.assertEqual(os.listdir(os.path.dirname(dest)), [])

    def test_verified_download_lands(self):
        data = b"good bytes"
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "tool.exe")
            with mock.patch.object(sa.urllib.request, "urlopen", return_value=_FakeResponse(data)):
                sa._download("https://example.invalid/x", hashlib.sha256(data).hexdigest(), dest, lambda m: None, None)
            with open(dest, "rb") as fh:
                self.assertEqual(fh.read(), data)

    def test_install_tools_only_downloads_texconv(self):
        with mock.patch.object(sa, "DEFAULT_TEXCONV", "missing-texconv.exe"), mock.patch.object(sa, "_download") as fetch:
            sa._install_tools(print, None)
            fetch.assert_called_once_with(sa.TEXCONV_URL, sa.TEXCONV_SHA256, "missing-texconv.exe", print, None)

    def test_install_renderdoc_replaces_the_whole_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "tools" / "renderdoc"
            target.mkdir(parents=True)
            (target / "old.dll").touch()

            def fake_download(url, sha, dest, emit, cancel):
                with zipfile.ZipFile(dest, "w") as zf:
                    for member in ("qrenderdoc.exe", "renderdoc.dll", "plugins/a.dll"):
                        zf.writestr("RenderDoc_1.47_64/" + member, member)

            with mock.patch.multiple(sa.frame_engine, TOOL_DIR=target, DLL=target / "renderdoc.dll",
                                     APP=target / "qrenderdoc.exe"), \
                    mock.patch.object(sa, "_download", side_effect=fake_download):
                self.assertFalse(sa.frame_engine.ready())
                sa.run_action("renderdoc", {})
                self.assertTrue(sa.frame_engine.ready())
            self.assertTrue((target / "plugins" / "a.dll").is_file())
            self.assertFalse((target / "old.dll").exists())
            self.assertEqual([p.name for p in target.parent.iterdir()], ["renderdoc"])

    def test_failed_renderdoc_publish_restores_existing_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "renderdoc"
            target.mkdir()
            old = target / "old.dll"
            old.write_bytes(b"old")
            rename = os.rename

            def fake_download(url, sha, dest, emit, cancel):
                with zipfile.ZipFile(dest, "w") as archive:
                    for member in ("qrenderdoc.exe", "renderdoc.dll"):
                        archive.writestr(member, member)

            def fail_publish(src, dest):
                if Path(src).name == "unpacked":
                    raise PermissionError("test publish failure")
                return rename(src, dest)

            with mock.patch.multiple(sa.frame_engine, TOOL_DIR=target, DLL=target / "renderdoc.dll",
                                     APP=target / "qrenderdoc.exe"), \
                    mock.patch.object(sa, "_download", side_effect=fake_download), \
                    mock.patch.object(sa.os, "rename", side_effect=fail_publish):
                with self.assertRaisesRegex(PermissionError, "test publish failure"):
                    sa._install_renderdoc(lambda m: None, None)
            self.assertEqual(old.read_bytes(), b"old")
            self.assertEqual([p.name for p in target.parent.iterdir()], ["renderdoc"])


class RunActionTests(unittest.TestCase):
    def test_unknown_action_rejected(self):
        with self.assertRaises(ValueError):
            sa.run_action("format-c", {})

    def test_forwarded_prints_do_not_recurse(self):
        messages = []

        def fake_models(cfg, emit, cancel):
            with contextlib.redirect_stdout(sa._LineForwarder(emit)):
                print("[OK] model downloaded")
            return "done"

        with mock.patch.object(sa, "_install_models", side_effect=fake_models), \
                contextlib.redirect_stdout(io.StringIO()):
            result = sa.run_action("models", {}, progress_cb=lambda p: messages.append(p["message"]))
        self.assertTrue(result["ok"])
        self.assertIn("[OK] model downloaded", messages)

    def test_one_setup_step_at_a_time(self):
        self.assertTrue(sa._ACTION_LOCK.acquire(blocking=False))
        try:
            with self.assertRaisesRegex(RuntimeError, "Another setup step"):
                sa.run_action("tools", {})
        finally:
            sa._ACTION_LOCK.release()


class RunningInstancesTests(unittest.TestCase):
    def test_finds_child_under_interpreter_folder_and_skips_self(self):
        import subprocess
        from unified import running_instances

        folder = os.path.dirname(sys.executable)
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            pids = [pid for pid, _ in running_instances.processes_under(folder, exclude_pid=os.getpid())]
            self.assertIn(child.pid, pids)
            self.assertNotIn(os.getpid(), pids)
        finally:
            child.kill()
            child.wait(5)

    def test_process_snapshot_finds_this_interpreter_by_name(self):
        from unified import running_instances

        self.assertTrue(running_instances.is_process_running(os.path.basename(sys.executable).upper()))
        self.assertFalse(running_instances.is_process_running("no-such-program-wotgim.exe"))

    def test_unrelated_folder_reports_nothing(self):
        from unified import running_instances

        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(running_instances.main([tmp]), 0)


class SetupEndpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        state = mock.patch.object(web_gui, "GUI_STATE_PATH", os.path.join(self.tmp.name, "gui_state.json"))
        state.start()
        self.addCleanup(state.stop)
        cfg = os.path.join(self.tmp.name, "config.json")
        with open(cfg, "w", encoding="utf-8") as fh:
            json.dump({"game_dir": os.path.join(self.tmp.name, "no_game"), "tanks": []}, fh)
        self.server, self.port = web_gui.start_server(port=0, config_path=cfg)
        self.jobs = self.server.RequestHandlerClass.job_manager
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.server.shutdown()
        self.thread.join(5)
        self.jobs.shutdown()
        self.server.server_close()

    def _request(self, method, path, body=None, token=True):
        headers = {"Content-Type": "application/json"}
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            if token:
                conn.request("GET", "/api/session")
                headers["X-Session-Token"] = json.loads(conn.getresponse().read())["token"]
            conn.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=headers)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read() or b"{}")
        finally:
            conn.close()

    def test_get_setup_returns_checklist(self):
        with mock.patch.object(sa, "assess", return_value={"items": [{"id": "gpu"}], "pending": []}) as assess:
            status, data = self._request("GET", "/api/setup")
        self.assertEqual((status, data["items"][0]["id"]), (200, "gpu"))
        self.assertEqual(assess.call_args.args[0]["game_dir"], os.path.join(self.tmp.name, "no_game"))

    def test_run_rejects_unknown_and_unauthenticated(self):
        self.assertEqual(self._request("POST", "/api/setup/run", {"action": "rm"})[0], 400)
        self.assertEqual(self._request("POST", "/api/setup/run", {"action": "tools"}, token=False)[0], 403)

    def test_run_starts_a_job(self):
        ran = threading.Event()

        def fake_run(action, cfg, progress_cb=None, cancel_event=None):
            self.assertEqual(action, "models")
            ran.set()
            return {"ok": True, "message": "done"}

        with mock.patch.object(sa, "run_action", side_effect=fake_run):
            self.assertEqual(self._request("POST", "/api/setup/run", {"action": "models"})[0], 202)
            self.assertTrue(ran.wait(5))
            deadline = time.monotonic() + 5
            while self.jobs.is_running() and time.monotonic() < deadline:
                time.sleep(0.02)
        self.assertFalse(self.jobs.is_running())


if __name__ == "__main__":
    unittest.main()
