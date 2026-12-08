"""Unit and integration tests for WoT Unified V1 server enhancements."""

import gzip
import hashlib
import importlib.util
import os
import statistics
import sys
import tempfile
import threading
import time
import unittest
import webbrowser
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from unittest import mock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
UNIFIED_DIR = os.path.join(REPO_ROOT, "unified")
TEXTURES_SCRIPTS = os.path.join(REPO_ROOT, "textures", "scripts")
SHADOWS_DIR = os.path.join(REPO_ROOT, "shadows")
for _p in (TEXTURES_SCRIPTS, SHADOWS_DIR, UNIFIED_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import tray_gui  # noqa: E402
import unified_core  # noqa: E402
import verify_mod  # noqa: E402
import verify_unified  # noqa: E402

_spec = importlib.util.spec_from_file_location("unified_web_gui_enh", os.path.join(UNIFIED_DIR, "web_gui.py"))
assert _spec and _spec.loader
unified_web_gui = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(unified_web_gui)

LIVE_GAME_DIR = os.environ.get("WOT_GAME_DIR", r"C:\Games\World_of_Tanks_EU_(2)")


class TestSha256DiskCache(unittest.TestCase):
    def setUp(self):
        self._orig_cache_file = verify_mod._SHA256_CACHE_FILE
        self._orig_env = os.environ.get("WOT_GIM_HASH_CACHE_PATH")
        verify_mod.clear_sha256_cache(remove_disk=False)

    def tearDown(self):
        verify_mod.clear_sha256_cache(remove_disk=False)
        verify_mod._SHA256_CACHE_FILE = self._orig_cache_file
        if self._orig_env is None:
            os.environ.pop("WOT_GIM_HASH_CACHE_PATH", None)
        else:
            os.environ["WOT_GIM_HASH_CACHE_PATH"] = self._orig_env

    def test_persisted_sha256_cache_hit_and_invalidation(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = os.path.join(tmp, "hash_cache.json")
            target_file = os.path.join(tmp, "sample.bin")
            os.environ["WOT_GIM_HASH_CACHE_PATH"] = cache_file
            verify_mod._SHA256_CACHE_FILE = None

            with open(target_file, "wb") as f:
                f.write(b"alpha-content-1234")

            digest1 = verify_mod.sha256_file(target_file)
            self.assertEqual(digest1, hashlib.sha256(b"alpha-content-1234").hexdigest())
            self.assertTrue(os.path.isfile(cache_file))

            # Clear in-memory cache; disk cache should satisfy lookup without re-hashing
            verify_mod.clear_sha256_cache(remove_disk=False)
            with mock.patch("hashlib.sha256", side_effect=AssertionError("should not re-hash on disk cache hit")):
                digest2 = verify_mod.sha256_file(target_file)
            self.assertEqual(digest2, digest1)

            # Changing content & size invalidates immediately
            with open(target_file, "wb") as f:
                f.write(b"beta-content-567890")
            digest3 = verify_mod.sha256_file(target_file)
            self.assertNotEqual(digest3, digest1)
            self.assertEqual(digest3, hashlib.sha256(b"beta-content-567890").hexdigest())

            # Same size but bumped mtime_ns also invalidates and re-hashes
            st = os.stat(target_file)
            os.utime(target_file, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))
            with mock.patch("hashlib.sha256", wraps=hashlib.sha256) as sha_spy:
                digest4 = verify_mod.sha256_file(target_file)
            self.assertEqual(digest4, digest3)
            self.assertEqual(sha_spy.call_count, 1)


class TestServerCompressionAndEtag(unittest.TestCase):
    def _request(self, port: int, path: str, headers: dict):
        with closing(HTTPConnection("127.0.0.1", port, timeout=10)) as conn:
            conn.request("GET", path, headers=headers)
            with closing(conn.getresponse()) as resp:
                body = resp.read()
                return resp.status, dict(resp.getheaders()), body

    def test_gzip_brotli_identity_etag_and_exclusions(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                f.write('{"game_dir": "", "profile": "enthusiast", "tanks": [], "maps": [], "note": "' + ("x" * 256) + '"}')

            srv, port = unified_web_gui.start_server(port=0, config_path=cfg_path)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                # 1. /app.js, /api/status, /api/config with gzip vs identity
                for path in ("/app.js", "/api/status", "/api/config"):
                    with self.subTest(path=path):
                        st_id, hdr_id, raw_body = self._request(port, path, {"Accept-Encoding": "identity"})
                        self.assertEqual(st_id, 200)
                        self.assertIsNone(hdr_id.get("Content-Encoding"))
                        self.assertGreaterEqual(len(raw_body), 1024)

                        st_gz, hdr_gz, gz_body = self._request(port, path, {"Accept-Encoding": "gzip"})
                        self.assertEqual(st_gz, 200)
                        self.assertEqual(hdr_gz.get("Content-Encoding"), "gzip")
                        self.assertIn("Accept-Encoding", hdr_gz.get("Vary", ""))
                        self.assertEqual(gzip.decompress(gz_body), raw_body)
                        self.assertLess(int(hdr_gz["Content-Length"]), len(raw_body))

                # 2. /app.js with identity matches exact raw bytes on disk
                _, _, app_raw = self._request(port, "/app.js", {"Accept-Encoding": "identity"})
                disk_app = Path(UNIFIED_DIR, "gui_static", "app.js").read_bytes()
                self.assertEqual(app_raw, disk_app)

                # 3. Brotli preferred when _BROTLI_MOD is available
                fake_br = mock.MagicMock()
                fake_br.compress.side_effect = lambda data, quality=4: b"BR:" + data
                with mock.patch.object(unified_web_gui, "_BROTLI_MOD", fake_br):
                    st_br, hdr_br, br_body = self._request(port, "/app.js", {"Accept-Encoding": "br, gzip"})
                self.assertEqual(st_br, 200)
                self.assertEqual(hdr_br.get("Content-Encoding"), "br")
                self.assertEqual(br_body, b"BR:" + disk_app)

                # 4. ETag / If-None-Match -> 304 Not Modified with empty body
                st_first, hdr_first, _ = self._request(port, "/app.js", {"Accept-Encoding": "gzip"})
                self.assertEqual(st_first, 200)
                etag = hdr_first.get("ETag")
                self.assertTrue(etag)
                st_304, _, body_304 = self._request(
                    port, "/app.js", {"Accept-Encoding": "gzip", "If-None-Match": etag}
                )
                self.assertEqual(st_304, 304)
                self.assertEqual(body_304, b"")

                # 5. /favicon.ico is NOT compressed
                st_fav, hdr_fav, _ = self._request(port, "/favicon.ico", {"Accept-Encoding": "gzip"})
                self.assertEqual(st_fav, 200)
                self.assertIsNone(hdr_fav.get("Content-Encoding"))

                # 6. /api/events (SSE) is NOT compressed
                with closing(HTTPConnection("127.0.0.1", port, timeout=10)) as conn:
                    conn.request("GET", "/api/events", headers={"Accept-Encoding": "gzip"})
                    with closing(conn.getresponse()) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(resp.getheader("Content-Type"), "text/event-stream")
                        self.assertIsNone(resp.getheader("Content-Encoding"))
            finally:
                srv.shutdown()
                srv.server_close()
                t.join(timeout=2)


class TestTrayAndAppWindow(unittest.TestCase):
    def test_tray_controller_dispatch_commands(self):
        ev_open = threading.Event()
        ev_apply = threading.Event()
        ev_verify = threading.Event()
        ev_quit = threading.Event()

        ctrl = tray_gui.TrayController(
            on_open=ev_open.set,
            on_apply_sync=ev_apply.set,
            on_verify=ev_verify.set,
            on_quit=ev_quit.set,
        )
        for cmd_id, ev in (
            (tray_gui.ID_OPEN, ev_open),
            (tray_gui.ID_APPLY_SYNC, ev_apply),
            (tray_gui.ID_VERIFY, ev_verify),
            (tray_gui.ID_QUIT, ev_quit),
        ):
            self.assertTrue(ctrl.dispatch_command(cmd_id))
            self.assertTrue(ev.wait(timeout=2.0), f"Callback for cmd_id={cmd_id} did not fire")

        self.assertFalse(ctrl.dispatch_command(99999))

    def test_open_app_window_browser_and_fallback(self):
        url = "http://127.0.0.1:8742"
        fake_exe = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

        with (
            mock.patch.object(tray_gui.shutil, "which", side_effect=lambda n: fake_exe if "msedge" in n else None),
            mock.patch.object(tray_gui.os.path, "isfile", side_effect=lambda p: p == fake_exe),
            mock.patch.object(tray_gui.subprocess, "Popen") as popen_mock,
            mock.patch.object(webbrowser, "open") as wb_mock,
        ):
            self.assertTrue(tray_gui.open_app_window(url))
            popen_mock.assert_called_once()
            self.assertEqual(
                popen_mock.call_args[0][0],
                [fake_exe, f"--app={url}", "--window-size=1360,860"],
            )
            wb_mock.assert_not_called()

        with (
            mock.patch.object(tray_gui.shutil, "which", return_value=None),
            mock.patch.object(tray_gui.os.path, "isfile", return_value=False),
            mock.patch.object(webbrowser, "open") as wb_mock,
        ):
            self.assertFalse(tray_gui.open_app_window(url))
            wb_mock.assert_called_once_with(url)

    def test_open_ui_fallback_opens_browser_only_once(self):
        import web_gui

        url = "http://127.0.0.1:8742/"
        with (
            mock.patch.object(tray_gui, "_find_app_browser", return_value=None),
            mock.patch.object(webbrowser, "open") as wb_mock,
        ):
            web_gui._open_ui(url, app_window=True)
            wb_mock.assert_called_once_with(url)

    def test_find_app_browser_detects_brave(self):
        url = "http://127.0.0.1:8742"
        local_app = r"C:\Users\Test\AppData\Local"
        brave_exe = os.path.join(local_app, "BraveSoftware", "Brave-Browser", "Application", "brave.exe")

        with (
            mock.patch.object(tray_gui.shutil, "which", return_value=None),
            mock.patch.dict(tray_gui.os.environ, {"LOCALAPPDATA": local_app, "ProgramFiles": "", "ProgramFiles(x86)": ""}, clear=False),
            mock.patch.object(tray_gui.os.path, "isfile", side_effect=lambda p: p == brave_exe),
            mock.patch.object(tray_gui.subprocess, "Popen") as popen_mock,
            mock.patch.object(webbrowser, "open") as wb_mock,
        ):
            self.assertEqual(tray_gui._find_app_browser(), brave_exe)
            self.assertTrue(tray_gui.open_app_window(url))
            popen_mock.assert_called_once()
            self.assertEqual(
                popen_mock.call_args[0][0],
                [brave_exe, f"--app={url}", "--window-size=1360,860"],
            )
            wb_mock.assert_not_called()

    def test_web_gui_main_tray_instantiation_and_quit(self):
        import json
        import sys
        import tray_gui
        import web_gui

        with tempfile.TemporaryDirectory() as td:
            cfg_path = os.path.join(td, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({"game_dir": td, "tanks": [], "maps": []}, f)

            def _run_and_quit(tray_self):
                tray_self._on_quit()

            with (
                mock.patch.object(sys, "argv", ["web_gui.py", "--tray", "--no-open", "--port", "0", "--config", cfg_path]),
                mock.patch.object(tray_gui.TrayController, "run", _run_and_quit),
            ):
                web_gui.main()

    def test_all_subprocess_calls_pass_creationflags(self):
        import ast
        from pathlib import Path

        roots = [
            Path(REPO_ROOT) / "unified",
            Path(REPO_ROOT) / "textures" / "scripts",
            Path(REPO_ROOT) / "shadows",
        ]
        missing = []
        for root in roots:
            for py_file in root.rglob("*.py"):
                tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
                for node in ast.walk(tree):
                    if not isinstance(node, ast.Call):
                        continue
                    func = node.func
                    is_subproc = (
                        isinstance(func, ast.Attribute)
                        and isinstance(func.value, ast.Name)
                        and func.value.id == "subprocess"
                        and func.attr in ("run", "Popen", "call", "check_call", "check_output")
                    )
                    if is_subproc and not any(kw.arg == "creationflags" for kw in node.keywords):
                        missing.append(f"{py_file.relative_to(REPO_ROOT)}:{node.lineno}")
        self.assertEqual(missing, [], f"Subprocess calls missing creationflags: {missing}")

    def test_openvino_uses_intel_amd_gpu_rejects_nvidia_and_texconv_uses_gpu_for_bc7(self):
        import tempfile
        from PIL import Image
        import ov_upscaler
        import build_mod

        class _FakeCore:
            def __init__(self, props):
                self._props = props

            def get_property(self, dev, prop):
                return self._props.get((dev, prop), "")

        amd_core = _FakeCore({("GPU", "DEVICE_ARCHITECTURE"): "GPU: vendor=0x1002 arch=gfx1201", ("GPU", "FULL_DEVICE_NAME"): "gfx1201 (dGPU)"})
        nv_core = _FakeCore({("GPU", "DEVICE_ARCHITECTURE"): "GPU: vendor=0x10de", ("GPU", "FULL_DEVICE_NAME"): "NVIDIA GeForce RTX 4080"})
        intel_core = _FakeCore({("GPU", "DEVICE_ARCHITECTURE"): "GPU: vendor=0x8086", ("GPU", "FULL_DEVICE_NAME"): "Intel(R) Arc(TM) Graphics"})

        self.assertTrue(ov_upscaler._is_openvino_gpu_supported(amd_core, "GPU"))
        self.assertFalse(ov_upscaler._is_openvino_gpu_supported(nv_core, "GPU"))
        self.assertTrue(ov_upscaler._is_openvino_gpu_supported(intel_core, "GPU"))
        self.assertEqual(ov_upscaler._expand_device_token("GPU", ["CPU", "GPU", "NPU"], amd_core), ["GPU"])
        self.assertEqual(ov_upscaler._expand_device_token("GPU", ["CPU", "GPU", "NPU"], nv_core), [])
        self.assertFalse(ov_upscaler._is_intel_gpu(amd_core, "GPU"))
        self.assertTrue(ov_upscaler._is_intel_gpu(intel_core, "GPU"))
        self.assertEqual(ov_upscaler._expand_device_token("GPU", ["CPU", "GPU", "NPU"], intel_core), ["GPU"])

        with tempfile.TemporaryDirectory() as td:
            im = Image.new("RGBA", (4, 4), (0, 0, 0, 255))
            seen_cmds = []

            def _fake_run(cmd, **_kwargs):
                seen_cmds.append(cmd)
                dds_path = os.path.join(td, "t_tc_in.dds")
                with open(dds_path, "wb") as f:
                    f.write(b"\x00" * 160)
                return mock.Mock(returncode=0, stdout="", stderr="")

            with mock.patch.object(build_mod, "run_subprocess_ecore", side_effect=_fake_run):
                build_mod._texconv_encode(im, "BC7_UNORM", "1", "texconv.exe", td, "t", gpu_id=0)
                build_mod._texconv_encode(im, "DXT5", "1", "texconv.exe", td, "t", gpu_id=0)

            self.assertIn("-gpu", seen_cmds[0])
            self.assertNotIn("-gpu", seen_cmds[1])

    def test_tank_specs_include_anm_and_exclude_destroyed(self):
        import zipfile
        import wot_discovery

        self.assertTrue(wot_discovery.is_excluded_tank_texture("crash/Hull_AM_hd.dds"))
        self.assertTrue(wot_discovery.is_excluded_tank_texture("Type64_SH_damage_AM_hd.dds"))
        self.assertTrue(wot_discovery.is_excluded_tank_texture("Type64_SH_damage_ANM_hd.dds"))
        self.assertTrue(wot_discovery.is_excluded_tank_texture("destroyed/hull_AM_hd.dds"))
        self.assertFalse(wot_discovery.is_excluded_tank_texture("Cruiser_Mk_IV_hull_01_AM"))
        self.assertFalse(wot_discovery.is_excluded_tank_texture("Cruiser_Mk_IV_hull_01_ANM"))

        cfg = unified_core.ensure_unified_config()
        if os.path.isdir(LIVE_GAME_DIR):
            specs = unified_core.resolve_albedo_tank_specs(cfg, LIVE_GAME_DIR, include_disabled=True)
            for key, spec in specs.items():
                types = {t[-1] for t in spec["textures"]}
                self.assertEqual(types, {"AM", "ANM"}, f"{key} should include both AM and ANM")
                self.assertFalse(any(wot_discovery.is_excluded_tank_texture(t[0]) for t in spec["textures"]))

        # Old AM-only archive must fail tank_archive_matches when spec includes ANM
        with tempfile.TemporaryDirectory() as td:
            old_zip = os.path.join(td, "wotgim_tank_cruiser_iv.wotmod")
            with zipfile.ZipFile(old_zip, "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("meta.xml", "<root><id>local.tank4k.cruiser</id></root>")
                zf.writestr("res/vehicles/british/GB59_Cruiser_Mk_IV/Cruiser_Mk_IV_hull_01_AM_hd.dds", b"\x00")
                zf.writestr("res/vehicles/british/GB59_Cruiser_Mk_IV/Cruiser_Mk_IV_hull_01_AM.dds", b"\x00")
            spec_with_anm = {
                "nation": "british",
                "vehicle_dir": "GB59_Cruiser_Mk_IV",
                "textures": [
                    ("Cruiser_Mk_IV_hull_01_AM", "pkg", 1, 1, 2, 2, "DXT1", "AM"),
                    ("Cruiser_Mk_IV_hull_01_ANM", "pkg", 1, 1, 2, 2, "DXT5", "ANM"),
                ],
            }
            self.assertFalse(unified_core.tank_archive_matches(old_zip, spec_with_anm, False))

    def test_p_cores_only_ini_and_native_status(self):
        import shadow_patcher_gui as spg

        with tempfile.TemporaryDirectory() as td:
            ini_path = Path(td) / "eu_shadow_proxy.ini"
            spg.save_ini(ini_path, spg.ProxySettings(universal_atlas=True, p_cores_only=True))
            loaded = spg.load_ini(ini_path)
            self.assertTrue(loaded.p_cores_only)
            spg.save_ini(ini_path, spg.ProxySettings(universal_atlas=True, p_cores_only=False))
            self.assertFalse(spg.load_ini(ini_path).p_cores_only)


class TestWarmStatusLatency(unittest.TestCase):
    @unittest.skipUnless(os.path.isdir(LIVE_GAME_DIR), f"Live WoT client not found at {LIVE_GAME_DIR}")
    def test_warm_api_status_latency_under_10ms(self):
        cfg = unified_core.ensure_unified_config()
        out_dir = os.path.join(REPO_ROOT, "MOD")

        # Warm caches
        verify_unified.get_unified_status(LIVE_GAME_DIR, out_dir, cfg)

        samples_ms = []
        for _ in range(5):
            t0 = time.perf_counter()
            st = verify_unified.get_unified_status(LIVE_GAME_DIR, out_dir, cfg)
            dt_ms = (time.perf_counter() - t0) * 1000.0
            self.assertIn("core", st)
            samples_ms.append(dt_ms)

        median_ms = statistics.median(samples_ms)
        print(f"[BENCH] warm get_unified_status median={median_ms:.2f} ms (samples={[round(x, 2) for x in samples_ms]})")
        self.assertLess(median_ms, 10.0)


if __name__ == "__main__":
    unittest.main()
