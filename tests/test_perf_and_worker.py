"""Tests for backend performance caches, lazy imports, worker CLI, JobManager, and bootstrap/route safety."""

import http.client
import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from textures.scripts import app_paths, attachment_textures, hw_compute, verify_mod, wot_common, wot_discovery
from unified import running_instances, setup_assistant, web_gui
from unified.garage_sync import attachments
from unified.replay_lab import blast_wave, store as replay_store
from unified.web import jobs as web_jobs
from unified.web.game_art import _all_nation_facts, vehicle_facts


def _fake_dds(width: int = 16, height: int = 16, fourcc: str = "DXT5") -> bytes:
    hdr = bytearray(wot_common.build_dds_header(width, height, 1, fourcc, is_hd=True))
    payload_len = wot_common.calc_dxt_mip_size(width, height, fourcc)
    return bytes(hdr) + (b"\x00" * payload_len)


def _make_wotreplay(meta: dict) -> bytes:
    raw = json.dumps(meta).encode("utf-8")
    return struct.pack("<III", replay_store.WOTREPLAY_MAGIC_CURRENT, 1, len(raw)) + raw


class TestAttachmentIndexCache(unittest.TestCase):
    def tearDown(self):
        attachments.clear_attachment_discovery_cache()

    def test_disk_cache_retains_only_relevant_entries_and_clears_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "game"
            data_dir = root / "data"
            pkgs = game / "res" / "packages"
            pkgs.mkdir(parents=True)
            data_dir.mkdir(parents=True)

            # Build list.xml -> model -> visual -> DDS, plus unrelated noise entries
            list_root = wot_common.BWNode("root", wot_common.TYPE_SECTION)
            grp = wot_common.BWNode("itemGroup", wot_common.TYPE_SECTION)
            att = wot_common.BWNode("attachment", wot_common.TYPE_SECTION)
            att.children.extend([
                wot_common.BWNode("id", wot_common.TYPE_INT, 42),
                wot_common.BWNode("name", wot_common.TYPE_STRING, "Banner"),
                wot_common.BWNode("modelName", wot_common.TYPE_STRING, "content/att/banner.model"),
            ])
            grp.children.append(att)
            list_root.children.append(grp)

            model_root = wot_common.BWNode("root", wot_common.TYPE_SECTION)
            model_root.children.append(wot_common.BWNode("nodefullVisual", wot_common.TYPE_STRING, "content/att/banner"))

            vis_root = wot_common.BWNode("root", wot_common.TYPE_SECTION)
            vis_root.children.append(wot_common.BWNode("Texture", wot_common.TYPE_STRING, "content/att/banner_AM.dds"))

            with zipfile.ZipFile(pkgs / "scripts.pkg", "w") as zf:
                zf.writestr("scripts/item_defs/customization/attachments/list.xml", wot_common.encode_packed_xml(list_root))
            with zipfile.ZipFile(pkgs / "misc.pkg", "w") as zf:
                zf.writestr("content/att/banner.model", wot_common.encode_packed_xml(model_root))
                zf.writestr("content/att/banner.visual_processed", wot_common.encode_packed_xml(vis_root))
                zf.writestr("content/att/banner_AM.dds", _fake_dds(16, 16, "DXT1"))
                zf.writestr("vehicles/noise/unrelated_AM.dds", _fake_dds(16, 16, "DXT1"))
                zf.writestr("vehicles/noise/unrelated.model", b"x")

            with mock.patch.dict(os.environ, {app_paths.DATA_DIR_ENV: str(data_dir)}):
                attachments.clear_attachment_discovery_cache()
                res1 = attachments.resolve_attachment_assets(str(game), [42])
                self.assertEqual(len(res1[42]["textures"]), 1)
                idx_file = data_dir / "attachment_index.json"
                self.assertTrue(idx_file.is_file())
                disk = json.loads(idx_file.read_text(encoding="utf-8"))
                self.assertNotIn("vehicles/noise/unrelated_am.dds", disk["entries"])
                self.assertNotIn("vehicles/noise/unrelated.model", disk["entries"])
                self.assertIn("content/att/banner_am.dds", disk["entries"])

                # Simulate cold memory with warm disk cache: _scan_relevant_entries must NOT run
                attachments._resolve_item.cache_clear()
                attachments._definition_cache.cache_clear()
                with attachments._INDEX_LOCK:
                    attachments._INDEX_MEM.clear()
                with mock.patch.object(attachments, "_scan_relevant_entries", side_effect=AssertionError("should hit disk")):
                    res2 = attachments.resolve_attachment_assets(str(game), [42])
                self.assertEqual(res2[42]["textures"], res1[42]["textures"])

                attachments.clear_attachment_discovery_cache()
                self.assertFalse(idx_file.exists())


class TestBlastWaveDiskCache(unittest.TestCase):
    def tearDown(self):
        blast_wave.clear_source_cache()

    def test_only_changed_pkg_opened_on_cold_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "game"
            data_dir = root / "data"
            pkgs = game / "res" / "packages"
            pkgs.mkdir(parents=True)
            data_dir.mkdir(parents=True)

            with zipfile.ZipFile(pkgs / "particles-part1.pkg", "w") as zf:
                zf.writestr("content/EffectPrefabs/groundwave.prefab", "{}")
            with zipfile.ZipFile(pkgs / "other.pkg", "w") as zf:
                zf.writestr("content/other.prefab", "{}")

            with mock.patch.dict(os.environ, {app_paths.DATA_DIR_ENV: str(data_dir)}):
                blast_wave.clear_source_cache()
                first = blast_wave._locate_sources(str(game))
                self.assertEqual(len(first), 1)
                self.assertTrue((data_dir / "blast_wave_sources.json").is_file())

                # Cold memory + warm disk cache -> zero packages opened
                blast_wave._locate_sources_cached.cache_clear()
                with mock.patch.object(blast_wave, "_scan_pkg_for_sources", side_effect=AssertionError("should not open unchanged pkgs")):
                    second = blast_wave._locate_sources(str(game))
                self.assertEqual(second, first)

                # Mutate only other.pkg -> only other.pkg is opened
                with zipfile.ZipFile(pkgs / "other.pkg", "a") as zf:
                    zf.writestr(blast_wave.GROUNDWAVE_FOLDER + "extra.prefab", "{}")
                blast_wave._locate_sources_cached.cache_clear()
                with mock.patch.object(blast_wave, "_scan_pkg_for_sources", wraps=blast_wave._scan_pkg_for_sources) as spy:
                    third = blast_wave._locate_sources(str(game))
                self.assertEqual(spy.call_count, 1)
                self.assertEqual(spy.call_args[0][1], "other.pkg")
                self.assertEqual(len(third), 2)


class TestReplayDiskCacheAndPagination(unittest.TestCase):
    def tearDown(self):
        replay_store.clear_replay_metadata_cache()

    def test_disk_cache_and_pagination(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "game"
            replays = game / "replays"
            lab_dir = root / "lab"
            replays.mkdir(parents=True)
            lab_dir.mkdir(parents=True)

            for i in range(4):
                p = replays / f"r{i}.wotreplay"
                p.write_bytes(_make_wotreplay({"mapName": f"m{i}", "playerVehicle": "ussr-R01_MS_1"}))
                os.utime(p, (1000 + i * 10, 1000 + i * 10))

            with mock.patch.dict(os.environ, {"WOT_GIM_REPLAY_LAB_DIR": str(lab_dir)}):
                replay_store.clear_replay_metadata_cache()
                all_warm = replay_store.list_client_replays(str(game), limit=0)
                self.assertEqual(len(all_warm), 4)
                items, total = replay_store.list_client_replays_page(str(game), limit=2, offset=1)
                self.assertEqual(total, 4)
                self.assertEqual([x["filename"] for x in items], ["r2.wotreplay", "r1.wotreplay"])
                self.assertTrue((lab_dir / "replay_meta_cache.json").is_file())

                # Cold memory, warm disk cache -> _parse_metadata not called
                with replay_store._REPLAY_META_LOCK:
                    replay_store._REPLAY_META_MEM.clear()
                    replay_store._REPLAY_DISK_DATA.clear()
                    replay_store._REPLAY_DISK_LOADED_PATH = None
                with mock.patch.object(replay_store, "_parse_metadata", side_effect=AssertionError("should hit disk cache")):
                    all_items = replay_store.list_client_replays(str(game), limit=0)
                self.assertEqual(len(all_items), 4)


class TestLazyImportsAndBoundedCaches(unittest.TestCase):
    def test_web_gui_import_does_not_load_numpy_pil_or_openvino(self):
        code = (
            "import sys; import unified.web_gui; "
            "print(int('numpy' in sys.modules), int('PIL' in sys.modules), int('openvino' in sys.modules))"
        )
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
        self.assertEqual(proc.stdout.strip(), "0 0 0")

    def test_zip_toc_cache_is_bounded_at_32_and_compact(self):
        wot_common.clear_zip_toc_cache()
        with tempfile.TemporaryDirectory() as tmp:
            for i in range(40):
                p = os.path.join(tmp, f"p{i}.pkg")
                with zipfile.ZipFile(p, "w") as zf:
                    zf.writestr(f"e{i}.txt", b"x")
                toc = wot_common.get_zip_toc(p)
                self.assertFalse(hasattr(toc, "infolist"))
            self.assertLessEqual(len(wot_common._ZIP_TOC_CACHE), 32)
        wot_common.clear_zip_toc_cache()

    def test_batch_sha256_and_discovery_flush_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            hash_file = os.path.join(tmp, ".hash_cache.json")
            files = []
            for i in range(3):
                fp = os.path.join(tmp, f"f{i}.bin")
                Path(fp).write_bytes(f"data-{i}".encode())
                files.append(fp)
            verify_mod.clear_sha256_cache()
            with mock.patch.object(verify_mod, "_SHA256_CACHE_FILE", hash_file), \
                 mock.patch.object(verify_mod, "_save_sha256_cache_locked", wraps=verify_mod._save_sha256_cache_locked) as save_spy:
                with verify_mod.batch_sha256_cache():
                    for fp in files:
                        verify_mod.sha256_file(fp)
                    self.assertEqual(save_spy.call_count, 0)
                self.assertEqual(save_spy.call_count, 1)
            verify_mod.clear_sha256_cache()

        with mock.patch.object(wot_discovery, "_save_discovery_disk_locked", wraps=wot_discovery._save_discovery_disk_locked) as dspy:
            with wot_discovery.batch_discovery_cache():
                with wot_discovery._DISCOVERY_CACHE_LOCK:
                    wot_discovery._DISCOVERY_DISK_DIRTY = True
                    wot_discovery._mark_or_flush_discovery_disk_locked()
                    self.assertEqual(dspy.call_count, 0)
            self.assertEqual(dspy.call_count, 1)

    def test_attachment_locks_and_dds_header_cache_bounded(self):
        with attachment_textures._CACHE_LOCKS_GUARD:
            attachment_textures._CACHE_LOCKS.clear()
        for i in range(300):
            attachment_textures._cache_lock_for(Path(f"C:/nonexistent/item_{i}.png"))
        with attachment_textures._CACHE_LOCKS_GUARD:
            self.assertLessEqual(len(attachment_textures._CACHE_LOCKS), 256)
            attachment_textures._CACHE_LOCKS.clear()

    def test_vehicle_facts_opens_scripts_pkg_once(self):
        _all_nation_facts.cache_clear()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkgs = root / "res" / "packages"
            pkgs.mkdir(parents=True)
            with zipfile.ZipFile(pkgs / "scripts.pkg", "w") as zf:
                node = wot_common.BWNode("list", wot_common.TYPE_SECTION)
                zf.writestr("scripts/item_defs/vehicles/usa/list.xml", wot_common.encode_packed_xml(node))
            with mock.patch("unified.web.game_art.zipfile.ZipFile", wraps=zipfile.ZipFile) as zspy:
                vehicle_facts(str(root))
            self.assertEqual(zspy.call_count, 1)

    def test_is_wot_running_uses_toolhelp32_without_tasklist(self):
        with mock.patch("subprocess.run", side_effect=AssertionError("tasklist forbidden")), \
             mock.patch.object(running_instances, "is_process_running", return_value=False) as snap:
            self.assertFalse(running_instances.is_wot_running())
        snap.assert_called_once_with("WorldOfTanks.exe")


class TestWorkerAndComputeProbe(unittest.TestCase):
    def test_probe_compute_subprocess_and_disk_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {app_paths.DATA_DIR_ENV: tmp}):
                hw_compute.clear_compute_probe_cache()
                fake_sig = {"openvino_version": "2026.0.0", "adapters": [{"name": "TestGPU", "vendor_id": 0x8086, "vram_bytes": 1 << 30}]}
                fake_stdout = json.dumps({"event": "result", "ok": True, "data": {
                    "openvino_devices": ["CPU", "GPU"], "npu_available": False, "igpu_available": True,
                }}) + "\n"
                with mock.patch.object(hw_compute, "_compute_probe_signature", return_value=fake_sig), \
                     mock.patch.object(hw_compute.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=fake_stdout)) as run_mock:
                    first = hw_compute.detect_compute_devices()
                    self.assertEqual(first["openvino_devices"], ["CPU", "GPU"])
                    self.assertTrue(first["igpu_available"])
                    self.assertEqual(run_mock.call_count, 1)

                    # Cold memory cache, warm disk cache -> no subprocess spawned
                    hw_compute._detect_compute_devices_cached.cache_clear()
                    second = hw_compute.detect_compute_devices()
                    self.assertEqual(second["openvino_devices"], ["CPU", "GPU"])
                    self.assertEqual(run_mock.call_count, 1)
                hw_compute.clear_compute_probe_cache()

    def test_worker_cli_probe_compute_and_verify_json_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            Path(cfg_path).write_text(json.dumps({"game_dir": os.path.join(tmp, "nogame"), "tanks": []}), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-m", "unified.worker", "--config", cfg_path, "verify"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            events = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
            self.assertTrue(any(e["event"] == "progress" for e in events))
            self.assertEqual(events[-1]["event"], "result")
            self.assertIn("checks", events[-1])

    def test_worker_attachment_assets_reports_textures_for_the_rust_host(self):
        from unified import worker as unified_worker

        resolved = {7: {"name": "Cus_7_Lamp", "blocked_reason": "", "textures": [
            {"entry": "c/lamp_AM_hd.dds", "package": "p.pkg", "width": 512, "height": 256, "format": "DXT1", "crc": 1}]}}
        emitter = mock.MagicMock()
        args = mock.Mock(ids="7,x,", config="cfg.json")
        with mock.patch.object(unified_worker, "load_config", return_value={"game_dir": "G"}), \
             mock.patch("unified.garage_sync.attachments.resolve_attachment_assets", return_value=resolved) as resolve:
            self.assertEqual(unified_worker._run_attachment_assets(args, emitter), 0)
        resolve.assert_called_once_with("G", [7])
        data = emitter.emit.call_args.kwargs["data"]
        self.assertEqual(data, {"7": {"name": "Cus_7_Lamp", "textures": [
            {"entry": "c/lamp_AM_hd.dds", "package": "p.pkg", "width": 512, "height": 256, "format": "DXT1"}]}})

    def test_job_manager_releases_lock_on_cleanup_error_and_does_not_hijack_stdout(self):
        mgr = web_jobs.JobManager(max_parallel=1)
        orig_out = sys.stdout
        with mock.patch.object(web_jobs, "remove_stale_build_temp_files", side_effect=OSError("disk error")), \
             mock.patch.object(web_jobs, "mutation_lock") as lock_fn:
            lock_ctx = mock.MagicMock()
            lock_fn.return_value = lock_ctx
            with self.assertRaises(OSError):
                mgr.start("x", lambda *_: None, lock_key="g", lock_out_dir="o")
            lock_ctx.__enter__.assert_called_once()
            lock_ctx.__exit__.assert_called_once()

        seen_stdout = []
        done = threading.Event()

        def _fn(_pcb, _ce):
            seen_stdout.append(sys.stdout is orig_out)
            done.set()

        self.assertTrue(mgr.start("check-stdout", _fn))
        self.assertTrue(done.wait(3))
        self.assertEqual(seen_stdout, [True])
        mgr.shutdown()


class TestBootstrapAndRouteSafety(unittest.TestCase):
    def _req(self, port: int, method: str, path: str, body: dict | None = None, token: str = "") -> tuple[int, dict]:
        headers = {"Accept-Encoding": "identity"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token:
            headers["X-Session-Token"] = token
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, json.loads(raw.decode("utf-8"))
        finally:
            conn.close()

    def test_bootstrap_shape_setup_readonly_and_open_folder_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "game"
            storage = root / "storage"
            outside = root / "outside"
            game.mkdir()
            storage.mkdir()
            outside.mkdir()
            cfg_path = root / "config.json"
            cfg_path.write_text(json.dumps({
                "game_dir": str(game),
                "profile": "stock",
                "tanks": [],
                "paths": {"storage_root": str(storage), "custom_folders": False},
            }), encoding="utf-8")

            server, port = web_gui.start_server(0, str(cfg_path))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                st, sess = self._req(port, "GET", "/api/session")
                self.assertEqual(st, 200)
                token = sess["token"]

                st, boot = self._req(port, "GET", "/api/bootstrap")
                self.assertEqual(st, 200)
                for key in ("config", "revision", "status", "ui_state", "garage_summary", "game_running", "available_models", "fixed_models"):
                    self.assertIn(key, boot)
                self.assertNotIn("git", boot["status"])
                self.assertNotIn("compute", boot["status"])

                # GET /api/setup must not create missing cache_dir
                expected_cache = storage / "cache_upscaled"
                self.assertFalse(expected_cache.exists())
                with mock.patch.object(setup_assistant.hw_compute, "detect_compute_devices",
                                       return_value={"openvino_devices": []}):
                    st, _ = self._req(port, "GET", "/api/setup")
                self.assertEqual(st, 200)
                self.assertFalse(expected_cache.exists())

                # POST /api/open-folder blocks paths outside app/storage/game_dir
                # TEMP may live under the checkout. Give the fixture its own app root
                # so "outside" stays outside even in a fully isolated scratch run.
                with mock.patch.object(app_paths, "APP_ROOT", str(root / "app")), \
                        mock.patch.object(web_gui.os, "startfile", create=True) as blocked:
                    st_out, err_out = self._req(port, "POST", "/api/open-folder", {"path": str(outside)}, token=token)
                blocked.assert_not_called()
                self.assertEqual(st_out, 403)
                self.assertIn("outside", err_out["error"].lower())

                with mock.patch.object(web_gui.os, "startfile", create=True) as start_mock:
                    st_in, _ = self._req(port, "POST", "/api/open-folder", {"path": str(storage)}, token=token)
                self.assertEqual(st_in, 200)
                start_mock.assert_called_once()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)

    def test_setup_assistant_assess_does_not_makedirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing_cache = Path(tmp) / "missing_parent" / "cache_upscaled"
            cfg = {"game_dir": "", "profile": "stock", "paths": {"custom_folders": True, "cache_dir": str(missing_cache)}}
            with mock.patch.object(setup_assistant.hw_compute, "list_gpu_adapters", return_value=[]), \
                 mock.patch.object(setup_assistant, "openvino_version", return_value=None):
                setup_assistant.assess(cfg)
            self.assertFalse(missing_cache.parent.exists())


if __name__ == "__main__":
    unittest.main()
