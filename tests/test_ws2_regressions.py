"""Focused regression tests for Workstream 2 backend & texture pipeline robustness."""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from PIL import Image

from textures.scripts import (
    attachment_textures,
    camo_packer,
    ov_upscaler,
    tank_packer,
    upscale_runner,
    verify_mod,
    wot_common,
    wot_discovery,
)
from unified.core import deployer, planner, storage
from unified.web import jobs, shadows_api
from unified.web.routes import shadows as shadows_routes


class WorkerJobManagerTests(unittest.TestCase):
    def _wait_done(self, mgr: jobs.JobManager) -> None:
        deadline = time.monotonic() + 10.0
        while mgr.is_running() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(mgr.is_running())

    def test_start_worker_heavy_stderr_does_not_deadlock(self):
        mgr = jobs.JobManager(max_parallel=1)
        self.addCleanup(mgr.shutdown)
        logs = []
        mgr.emit = lambda ev, payload: logs.append(payload) if ev == "log" else None

        # Emit >128 KiB on stderr before writing the stdout JSON result line.
        child_code = (
            "import json, sys\n"
            "for i in range(1500):\n"
            "    sys.stderr.write(f'stderr-warning-{i:04d}-' + 'x'*100 + '\\n')\n"
            "sys.stderr.flush()\n"
            "sys.stdout.write(json.dumps({'event':'result','ok':True,'message':'done'}) + '\\n')\n"
            "sys.stdout.flush()\n"
        )
        real_popen = subprocess.Popen

        def spawn_script(_cmd, **kwargs):
            return real_popen([sys.executable, "-c", child_code], **kwargs)

        with mock.patch.object(jobs.subprocess, "Popen", side_effect=spawn_script):
            self.assertTrue(mgr.start_worker("Heavy stderr", ["verify"]))
            self._wait_done(mgr)

        state = mgr.state()
        self.assertTrue(state["last_outcome"]["ok"])
        warn_lines = [entry for entry in logs if entry.get("level") == "warn" and "stderr-warning-" in entry.get("line", "")]
        self.assertEqual(len(warn_lines), 1500)

    def test_start_worker_early_cancel_delivers_cancel_to_stdin(self):
        mgr = jobs.JobManager(max_parallel=1)
        self.addCleanup(mgr.shutdown)

        child_code = (
            "import json, sys\n"
            "line = sys.stdin.readline()\n"
            "got = json.loads(line) if line else {}\n"
            "cancelled = got.get('cmd') == 'cancel'\n"
            "if cancelled:\n"
            "    sys.stdout.write(json.dumps({'event':'error','message':'Cancelled','cancelled':True}) + '\\n')\n"
            "else:\n"
            "    sys.stdout.write(json.dumps({'event':'result','ok':True}) + '\\n')\n"
            "sys.stdout.flush()\n"
        )
        real_popen = subprocess.Popen

        def spawn_and_race_cancel(_cmd, **kwargs):
            proc = real_popen([sys.executable, "-c", child_code], **kwargs)
            # Trigger cancel before _worker_loop sets self._worker_proc = proc.
            mgr.cancel()
            return proc

        with mock.patch.object(jobs.subprocess, "Popen", side_effect=spawn_and_race_cancel):
            self.assertTrue(mgr.start_worker("Early cancel", ["verify"]))
            self._wait_done(mgr)

        outcome = mgr.state()["last_outcome"]
        self.assertFalse(outcome["ok"])
        self.assertTrue(outcome.get("cancelled"))


class ShadowsRoutesAndApiTests(unittest.TestCase):
    def test_build_route_dispatches_attachments_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "game"
            (game / "res" / "packages").mkdir(parents=True)
            (game / "mods" / "2.4.2.1").mkdir(parents=True)
            (game / "paths.xml").write_text('<root><Path mask="*.wotmod">mods/2.4.2.1</Path></root>', encoding="utf-8")
            cfg = {"game_dir": str(game), "tanks": [], "attachment_ids": [10]}
            sent = []
            jm = mock.Mock()
            jm.start.return_value = True
            req = SimpleNamespace(
                config_file_path=str(root / "config.json"),
                job_manager=jm,
                _send_json=lambda code, body: sent.append((code, body)),
            )
            build_att = mock.Mock()
            ops = {
                "balanced_cpu_workers": lambda _n: 1,
                "build_single_tank": mock.Mock(side_effect=AssertionError("should not build tank")),
                "build_core": mock.Mock(),
                "build_camos": mock.Mock(),
                "build_attachments": build_att,
                "build_replay_studio": mock.Mock(),
            }
            with mock.patch.object(shadows_routes, "ensure_unified_config", return_value=cfg), \
                 mock.patch.object(shadows_routes, "_runtime_paths", return_value={"out_dir": str(root / "MOD")}), \
                 mock.patch.object(shadows_routes, "_make_build_runtime", return_value=ops):
                shadows_routes.post_api_actions_build(req, {"target": "attachments"})

            self.assertEqual(sent, [(202, {"ok": True, "started": "build:attachments"})])
            self.assertEqual(jm.start.call_args.args[0], "3D Attachments")
            self.assertEqual(jm.start.call_args.kwargs["target"], "attachments")
            run_fn = jm.start.call_args.args[1]
            pcb = mock.Mock()
            ce = threading.Event()
            run_fn(pcb, ce)
            build_att.assert_called_once_with(pcb, ce)

    def test_apply_sync_cleanup_only_remembers_vehicle_data_and_labels_cpu_opt(self):
        cfg = {"game_dir": "client", "tanks": [], "shadows": {"cpu_opt": True}}
        deployment = mock.Mock(game_dir="client", mods_dir="client/mods")
        plan = dict(
            valid=True, native_apply=True, total_actions=1, core_build=False, core_sync=False,
            data_cache_refresh=True, superseded_remove=["zz_eu_all_tanks_water_effects.wotmod"],
            tanks_remove=[], camos_remove=False, tanks_build=[], tanks_sync=[],
            camos_build=False, camos_sync=False,
        )
        native_st = {"exe_matches": True, "proxy_matches": True, "cpu_opt_matches": False, "any_enabled": True}
        jm = mock.Mock()
        jm.start.return_value = True

        with mock.patch.object(shadows_api, "ensure_unified_config", return_value=cfg), \
             mock.patch.object(shadows_api, "_runtime_paths", return_value={"out_dir": "out"}), \
             mock.patch.object(shadows_api.ClientDeploymentTarget, "capture", return_value=deployment), \
             mock.patch.object(shadows_api, "_wg", side_effect=lambda _n, d: d), \
             mock.patch.object(shadows_api, "_inspect_native_shadow", return_value=native_st), \
             mock.patch.object(shadows_api, "plan_sync", return_value=plan), \
             mock.patch.object(shadows_api, "resolve_albedo_tank_specs", return_value={}), \
             mock.patch.object(shadows_api, "cleanup_sync_packages") as cleanup_mock:
            status, _ = shadows_api._dispatch_apply_sync("config.json", jm)
            self.assertEqual(status, 202)
            subjobs = jm.start.call_args.kwargs["subjobs"]
            cleanup_job = next(j for j in subjobs if j[1] == "cleanup")
            native_job = next(j for j in subjobs if j[1] == "native")
            self.assertEqual(native_job[0], "CPU optimizer")

            call_order = []
            deployment.remember_vehicle_data.side_effect = lambda: call_order.append("remember")
            cleanup_mock.side_effect = lambda *_a: call_order.append("cleanup")
            deployment.refresh_vehicle_data.side_effect = lambda: call_order.append("refresh") or True
            res = cleanup_job[2](None, threading.Event())
        self.assertEqual(res, {"data_cache_refreshed": True})
        self.assertEqual(call_order, ["remember", "cleanup", "refresh"])


class DeployerPlannerStorageTests(unittest.TestCase):
    def test_restore_stock_removes_owned_core_when_mod_dir_missing_or_same_as_mods(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "game"
            mods = game / "mods" / "2.4.2.1"
            missing_out = root / "deleted_MOD"
            mods.mkdir(parents=True)
            (game / "res" / "packages").mkdir(parents=True)
            (game / "res" / "packages" / "dummy.pkg").write_bytes(b"PK")
            (game / "paths.xml").write_text(
                '<root><Paths><Path mask="*.wotmod">mods/2.4.2.1</Path></Paths>'
                '<Packages><Package>res/packages/dummy.pkg</Package></Packages></root>',
                encoding="utf-8",
            )

            core_pkg = mods / wot_common.CORE_WOTMOD
            camo_pkg = mods / wot_common.CAMOS_WOTMOD
            wot_common.write_wotmod_stored(str(core_pkg), {"res/a.txt": b"1"}, meta={"id": wot_common.CORE_META_ID})
            wot_common.write_wotmod_stored(str(camo_pkg), {"res/b.txt": b"2"}, meta={"id": wot_common.CAMOS_META_ID})

            with mock.patch("shadows.profile_apply.is_wot_running", return_value=False), \
                 mock.patch("shadows.profile_apply.ensure_game_closed"):
                res = deployer.restore_stock(str(game), {"tanks": []}, out_dir=str(missing_out))

            self.assertTrue(res["ok"], res["errors"])
            self.assertEqual(sorted(res["removed_mods"]), sorted([wot_common.CORE_WOTMOD, wot_common.CAMOS_WOTMOD]))
            self.assertFalse(core_pkg.exists())
            self.assertFalse(camo_pkg.exists())

            # When out_dir == mods_dir, owned CORE_WOTMOD is still removed while foreign is preserved
            wot_common.write_wotmod_stored(str(core_pkg), {"res/a.txt": b"1"}, meta={"id": wot_common.CORE_META_ID})
            wot_common.write_wotmod_stored(str(camo_pkg), {"res/b.txt": b"2"}, meta={"id": "foreign.mod"})
            with mock.patch("shadows.profile_apply.is_wot_running", return_value=False), \
                 mock.patch("shadows.profile_apply.ensure_game_closed"):
                res_same = deployer.restore_stock(str(game), {"tanks": []}, out_dir=str(mods))
            self.assertFalse(res_same["ok"])
            self.assertEqual(res_same["removed_mods"], [wot_common.CORE_WOTMOD])
            self.assertFalse(core_pkg.exists())
            self.assertTrue(camo_pkg.exists())

    def test_migrate_storage_does_not_skip_same_size_content_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_dir = os.path.join(tmp, "old")
            new_dir = os.path.join(tmp, "new")
            old_paths = {"cache_dir": os.path.join(old_dir, "c"), "out_dir": os.path.join(old_dir, "o"), "ov_cache_dir": os.path.join(old_dir, "v")}
            new_paths = {"cache_dir": os.path.join(new_dir, "c"), "out_dir": os.path.join(new_dir, "o"), "ov_cache_dir": os.path.join(new_dir, "v")}
            os.makedirs(old_paths["cache_dir"], exist_ok=True)
            os.makedirs(new_paths["cache_dir"], exist_ok=True)

            src_file = os.path.join(old_paths["cache_dir"], "item.png")
            dst_file = os.path.join(new_paths["cache_dir"], "item.png")
            Path(src_file).write_bytes(b"AAAAAAAA")
            Path(dst_file).write_bytes(b"BBBBBBBB")  # same 8-byte size, different content

            plenty = shutil._ntuple_diskusage(100 << 30, 10 << 30, 90 << 30)
            with mock.patch.object(storage.shutil, "disk_usage", return_value=plenty):
                res = storage.migrate_storage_folders(old_paths, new_paths, move_files=True)

            self.assertEqual(res["copied_count"], 1)
            self.assertEqual(res["skipped_count"], 0)
            self.assertEqual(Path(dst_file).read_bytes(), b"AAAAAAAA")
            self.assertEqual(Path(src_file).read_bytes(), b"AAAAAAAA")

    def test_plan_sync_records_invalid_tank_package_names_in_package_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "game"
            mods = game / "mods" / "2.4.2.1"
            out = root / "out"
            mods.mkdir(parents=True)
            out.mkdir()
            (game / "res" / "packages").mkdir(parents=True)
            (game / "res" / "packages" / "dummy.pkg").write_bytes(b"PK")
            (game / "paths.xml").write_text(
                '<root><Paths><Path mask="*.wotmod">mods/2.4.2.1</Path></Paths>'
                '<Packages><Package>res/packages/dummy.pkg</Package></Packages></root>',
                encoding="utf-8",
            )
            facts = planner.SyncArchiveFacts(
                client_info={"valid": True, "mods_dir": str(mods), "version": "2.4.2.1"},
                matching_copies={wot_common.CORE_WOTMOD: True},
                core_matches=True,
                tank_matches={},
                active_specs={},
                camos_error="",
                camos_match=True,
            )
            bad_cfg = {
                "game_dir": str(game),
                "include_camos": False,
                "replay_cam_enabled": False,
                "tanks": [{"key": "dup"}, {"key": "dup"}],
            }
            res = planner.plan_sync(str(game), str(out), bad_cfg, archive_facts=facts)
            self.assertTrue(res["valid"])
            self.assertTrue(any("Duplicate tank key" in err for err in res["package_errors"]))


class TexturePipelineRobustnessTests(unittest.TestCase):
    def test_verify_mod_check_camo_dds_skips_pil_mip1_on_dx10_bc7(self):
        with tempfile.TemporaryDirectory() as tmp:
            w, h = 8, 8
            hdr = wot_common.build_dds_header(w, h, 4, "DX10")
            dx10_ext = (98).to_bytes(4, "little") + (3).to_bytes(4, "little") + (0).to_bytes(4, "little") + (1).to_bytes(4, "little") + (0).to_bytes(4, "little")
            payload = b"\x00" * sum(wot_common.calc_dxt_mip_size(max(1, w >> i), max(1, h >> i), "DX10") for i in range(4))
            dds_bytes = hdr + dx10_ext + payload

            def fake_texconv(cmd, **_kwargs):
                out_dir = cmd[cmd.index("-o") + 1]
                Image.new("RGBA", (w, h), (10, 20, 30, 255)).save(os.path.join(out_dir, "bc7_test.tga"))
                return mock.Mock(returncode=0, stdout="", stderr="")

            spec = ("vehicles/russian/Camouflage/bc7_test.dds", w, h, "BC7_UNORM", False)
            with mock.patch.object(verify_mod.subprocess, "run", side_effect=fake_texconv):
                lines, ok, counted = verify_mod._check_camo_dds(spec, dds_bytes, tmp, "texconv.exe", {})

            self.assertTrue(ok, lines)
            self.assertEqual(counted, 1)

    def test_verify_mod_check_sync_handles_corrupt_foreign_wotmod(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "MOD"
            mods_dir = root / "mods"
            out_dir.mkdir()
            mods_dir.mkdir()
            wot_common.write_wotmod_stored(str(out_dir / wot_common.STREAMING_WOTMOD), {"res/a.txt": b"1"})
            wot_common.write_wotmod_stored(str(mods_dir / wot_common.STREAMING_WOTMOD), {"res/a.txt": b"1"})
            (mods_dir / "corrupt_foreign.wotmod").write_bytes(b"not a valid zip")

            ok = verify_mod.check_sync(
                mod_dir=str(out_dir),
                game_mod_dir=str(mods_dir),
                tank_specs={},
                include_camos=False,
            )
            self.assertTrue(ok)

    def test_ov_upscaler_drains_workers_on_tile_error_and_caches_cpu_fallback(self):
        ov_upscaler.reset_tile_pools()
        self.addCleanup(ov_upscaler.reset_tile_pools)

        # 1. Multi-tile error: ensure queued/in-flight tiles drain so job.remaining == 0 when error raises.
        in_flight_started = threading.Event()
        allow_finish = threading.Event()

        def fake_run_tile(dev, infer_req, job, task, **_kwargs):
            y0, x0 = task[0], task[1]
            if (y0, x0) == (0, 0):
                in_flight_started.wait(timeout=2.0)
                raise RuntimeError("tile 0 failed")
            in_flight_started.set()
            allow_finish.wait(timeout=2.0)
            job.out_arr[0, 0] = 1

        src = Image.new("RGB", (400, 200), (10, 20, 30))
        with mock.patch.object(ov_upscaler, "_resolve_devices", return_value=["GPU.0", "GPU.1"]), \
             mock.patch.object(ov_upscaler, "_get_compiled_model", return_value=mock.Mock(create_infer_request=lambda: mock.Mock())), \
             mock.patch.object(ov_upscaler, "_run_tile", side_effect=fake_run_tile):
            # Release second worker shortly after tile 0 fails; upscale_rgb_openvino must wait for it.
            threading.Timer(0.05, allow_finish.set).start()
            with self.assertRaisesRegex(RuntimeError, "tile 0 failed"):
                ov_upscaler.upscale_rgb_openvino(src, "m", tile_size=256, pad=16, e_cores_only=False)
        self.assertTrue(allow_finish.is_set())

        # 2. CPU fallback InferRequest is cached per worker across multiple NaN GPU tiles.
        ov_upscaler.reset_tile_pools()
        cpu_create_calls = 0

        class _NanReq:
            def infer(self, feeds):
                inp = feeds[0]
                return {0: np.full((1, 3, inp.shape[2] * 4, inp.shape[3] * 4), np.nan, dtype=np.float32)}

        class _OkReq:
            def infer(self, feeds):
                inp = feeds[0]
                return {0: np.repeat(np.repeat(inp, 4, axis=2), 4, axis=3)}

        def fake_get_compiled(model_name, dev, models_dir=None):
            if dev == "CPU":
                def make_cpu():
                    nonlocal cpu_create_calls
                    cpu_create_calls += 1
                    return _OkReq()
                return mock.Mock(create_infer_request=make_cpu)
            return mock.Mock(create_infer_request=lambda: _NanReq())

        nonflat = Image.new("RGB", (300, 100), (10, 20, 30))
        nonflat.putpixel((0, 0), (200, 210, 220))
        nonflat.putpixel((299, 99), (200, 210, 220))
        with mock.patch.object(ov_upscaler, "_resolve_devices", return_value=["GPU"]), \
             mock.patch.object(ov_upscaler, "_get_compiled_model", side_effect=fake_get_compiled):
            out = ov_upscaler.upscale_rgb_openvino(nonflat, "m", tile_size=256, pad=16, e_cores_only=False)
        self.assertEqual(out.size, (1200, 400))
        self.assertEqual(cpu_create_calls, 1)

    def test_corrupt_cached_png_rebuilds_in_camo_and_tank_packers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = root / "cache"
            work = root / "work"
            cache.mkdir()
            work.mkdir()

            # Camo corrupt cache rebuild
            corrupt_camo = cache / "camo_key_lanczos_16x16.png"
            corrupt_camo.write_bytes(b"\x89PNG\r\n\x1a\ncorrupt")
            with mock.patch.object(camo_packer, "_find_custom_override", return_value=None), \
                 mock.patch.object(camo_packer, "_extract_pkg_dds_as_rgba", return_value=Image.new("RGBA", (8, 8), (1, 2, 3, 255))):
                im = camo_packer.get_camo_rgba(
                    "vehicles/russian/Camouflage/c.dds", "p.pkg", 16, 16, "CAMO_RGB",
                    str(cache), str(root), {}, "texconv.exe", "esr.exe",
                    use_ai=False, rebuild_cache=False, work_dir=str(work), src_textures_dir=None,
                    cache_key="camo_key",
                )
            self.assertEqual(im.size, (16, 16))
            with Image.open(corrupt_camo) as rebuilt:
                self.assertEqual(rebuilt.size, (16, 16))

            # Tank corrupt cache rebuild
            pkg_dir = root / "res" / "packages"
            pkg_dir.mkdir(parents=True)
            with zipfile.ZipFile(pkg_dir / "t.pkg", "w") as zf:
                zf.writestr("vehicles/british/GB01_Test/hull_AM_hd.dds", b"DDS ")
            tank_cache = tank_packer.tank_cache_path(
                str(root), "british", "GB01_Test", "hull_AM", "t.pkg", "lanczos", 16, 16, str(cache)
            )
            Path(tank_cache).write_bytes(b"corrupt png")
            with mock.patch.object(tank_packer, "_extract_pkg_dds_as_rgba", return_value=Image.new("RGBA", (8, 8), (4, 5, 6, 255))):
                t_im = tank_packer.get_source_rgba(
                    "hull_AM", "t.pkg", "british", "GB01_Test", 16, 16, "AM",
                    str(cache), str(root), {}, "texconv.exe", "esr.exe",
                    use_ai=False, rebuild_cache=False, work_dir=str(work), src_textures_dir=None,
                )
            self.assertEqual(t_im.size, (16, 16))
            with Image.open(tank_cache) as rebuilt_t:
                self.assertEqual(rebuilt_t.size, (16, 16))

    def test_attachment_forwards_work_tag_gpu_and_upscale_runner_checks_ov_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "p.pkg"
            entry = "content/att/box_AM.dds"
            dds = wot_common.build_dds_header(8, 8, 1, "DXT1") + b"\x00" * wot_common.calc_dxt_mip_size(8, 8, "DXT1")
            with zipfile.ZipFile(pkg, "w") as zf:
                zf.writestr(entry, dds)
            with zipfile.ZipFile(pkg, "r") as zf:
                with mock.patch.object(attachment_textures, "_decode_dds_as_rgba", return_value=Image.new("RGBA", (8, 8), (1, 2, 3, 255))), \
                     mock.patch.object(attachment_textures, "_upscale_rgb", return_value=Image.new("RGB", (16, 16), (1, 2, 3))) as up_mock, \
                     mock.patch.object(attachment_textures, "_texconv_encode", return_value=wot_common.build_dds_header(16, 16, 1, "DXT1") + b"\x00" * wot_common.calc_dxt_mip_size(16, 16, "DXT1")):
                    attachment_textures.upscaled_top(
                        {str(pkg): zf}, str(pkg), entry, str(root), "att_tag", False,
                        cache_dir=str(root / "cache"), eff_scale_override=2, gpu_id=3,
                    )
            self.assertEqual(up_mock.call_args.kwargs["work_dir"], str(root))
            self.assertEqual(up_mock.call_args.kwargs["tag"], "att_tag")
            self.assertEqual(up_mock.call_args.kwargs["gpu_id"], 3)

        with mock.patch.object(upscale_runner.ov_upscaler, "has_openvino_model", return_value=True), \
             mock.patch.object(upscale_runner, "_has_realesrgan_model", return_value=False), \
             mock.patch.object(upscale_runner, "_openvino_importable", return_value=False):
            self.assertFalse(upscale_runner._has_ai_model("esr.exe", "m"))

    def test_discovery_cache_creates_missing_parent_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = os.path.join(tmp, "nested", "MOD", ".discovery_cache.json")
            with mock.patch.object(wot_discovery, "_DISCOVERY_CACHE_FILE", cache_file):
                wot_discovery._save_discovery_disk_locked()
            self.assertTrue(os.path.isfile(cache_file))


if __name__ == "__main__":
    unittest.main()
