"""Unit and integration tests for WoT Unified V1 server enhancements."""

import gzip
import hashlib
import os
import statistics
import tempfile
import time
import unittest
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from unittest import mock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
UNIFIED_DIR = os.path.join(REPO_ROOT, "unified")
TEXTURES_SCRIPTS = os.path.join(REPO_ROOT, "textures", "scripts")
SHADOWS_DIR = os.path.join(REPO_ROOT, "shadows")

from unified import unified_core  # noqa: E402
from textures.scripts import verify_mod  # noqa: E402
from tests._rust_host import RustHostServer  # noqa: E402

LIVE_GAME_DIR = os.environ.get("WOT_GAME_DIR", r"C:\Games\World_of_Tanks_EU_(2)")


from textures.scripts import dds_pipeline as texture_dds_pipeline  # noqa: E402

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

    def test_gzip_identity_etag_security_and_exclusions(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                f.write('{"game_dir": "", "profile": "enthusiast", "tanks": [], "note": "' + ("x" * 256) + '"}')

            with RustHostServer(cfg_path, data_dir=tmp) as host:
                port = host.port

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

                # 3. ETag / If-None-Match -> 304 Not Modified with empty body
                st_first, hdr_first, _ = self._request(port, "/app.js", {"Accept-Encoding": "gzip"})
                self.assertEqual(st_first, 200)
                etag = hdr_first.get("ETag")
                self.assertTrue(etag)
                st_304, _, body_304 = self._request(
                    port, "/app.js", {"Accept-Encoding": "gzip", "If-None-Match": etag}
                )
                self.assertEqual(st_304, 304)
                self.assertEqual(body_304, b"")

                # 4. /favicon.ico is NOT compressed
                st_fav, hdr_fav, _ = self._request(port, "/favicon.ico", {"Accept-Encoding": "gzip"})
                self.assertEqual(st_fav, 200)
                self.assertIsNone(hdr_fav.get("Content-Encoding"))

                # 5. /api/events (SSE) is NOT compressed and supports Last-Event-ID
                with closing(HTTPConnection("127.0.0.1", port, timeout=10)) as conn:
                    conn.request("GET", "/api/events", headers={"Accept-Encoding": "gzip", "Last-Event-ID": "0"})
                    with closing(conn.getresponse()) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(resp.getheader("Content-Type"), "text/event-stream")
                        self.assertIsNone(resp.getheader("Content-Encoding"))

                # 6. Security: missing/wrong X-Session-Token -> 403; invalid Host -> 403
                st_notok, _, _ = host.request("POST", "/api/config", {"profile": "stock"}, auth=False)
                self.assertEqual(st_notok, 403)
                st_badtok, _, _ = host.request(
                    "POST", "/api/config", {"profile": "stock"},
                    headers={"X-Session-Token": "wrong-token"},
                )
                self.assertEqual(st_badtok, 403)
                st_host, _, _ = self._request(port, "/api/session", {"Host": "evil.example.com"})
                self.assertEqual(st_host, 403)


class TestSubprocessAndTextureRules(unittest.TestCase):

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

    def test_texconv_uses_gpu_for_bc7(self):
        import tempfile
        from PIL import Image
        from textures.scripts import build_mod

        with tempfile.TemporaryDirectory() as td:
            im = Image.new("RGBA", (4, 4), (0, 0, 0, 255))
            seen_cmds = []

            def _fake_run(cmd, **_kwargs):
                seen_cmds.append(cmd)
                dds_path = os.path.join(td, "t_tc_in.dds")
                with open(dds_path, "wb") as f:
                    f.write(b"\x00" * 160)
                return mock.Mock(returncode=0, stdout="", stderr="")

            with mock.patch.object(texture_dds_pipeline, "run_subprocess_ecore", side_effect=_fake_run):
                build_mod._texconv_encode(im, "BC7_UNORM", "1", "texconv.exe", td, "t", gpu_id=0)
                build_mod._texconv_encode(im, "DXT5", "1", "texconv.exe", td, "t", gpu_id=0)

            self.assertIn("-gpu", seen_cmds[0])
            self.assertNotIn("-gpu", seen_cmds[1])

    def test_tank_specs_include_anm_and_exclude_destroyed(self):
        import zipfile
        from textures.scripts import wot_discovery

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


class TestWarmStatusLatency(unittest.TestCase):
    @unittest.skipUnless(os.path.isdir(LIVE_GAME_DIR), f"Live WoT client not found at {LIVE_GAME_DIR}")
    def test_warm_api_status_latency_under_10ms(self):
        import json as _json
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                _json.dump({
                    "game_dir": LIVE_GAME_DIR,
                    "tanks": [],
                    "paths": {"storage_root": tmp, "custom_folders": False},
                }, f)

            with RustHostServer(cfg_path, data_dir=tmp, game_dir=LIVE_GAME_DIR) as host:
                with closing(HTTPConnection("127.0.0.1", host.port, timeout=10)) as conn:
                    # Warm caches
                    conn.request("GET", "/api/status?diagnostics=0", headers={"Accept-Encoding": "identity"})
                    with closing(conn.getresponse()) as resp:
                        self.assertEqual(resp.status, 200)
                        resp.read()

                    samples_ms = []
                    for _ in range(5):
                        t0 = time.perf_counter()
                        conn.request("GET", "/api/status?diagnostics=0", headers={"Accept-Encoding": "identity"})
                        with closing(conn.getresponse()) as resp:
                            self.assertEqual(resp.status, 200)
                            st = _json.loads(resp.read().decode("utf-8"))
                        dt_ms = (time.perf_counter() - t0) * 1000.0
                        self.assertIn("core", st)
                        samples_ms.append(dt_ms)

                median_ms = statistics.median(samples_ms)
                print(f"[BENCH] warm Rust /api/status median={median_ms:.2f} ms (samples={[round(x, 2) for x in samples_ms]})")
                self.assertLess(median_ms, 10.0)


if __name__ == "__main__":
    unittest.main()
