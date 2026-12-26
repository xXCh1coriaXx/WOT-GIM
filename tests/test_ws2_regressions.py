"""Focused regression tests for Workstream 2 backend & texture pipeline robustness."""

import os
import shutil
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from PIL import Image

from textures.scripts import (
    attachment_textures,
    camo_packer,
    tank_packer,
    verify_mod,
    wot_common,
    wot_discovery,
)
from unified import worker
from unified.core import deployer, planner, storage


class WorkerProtocolTests(unittest.TestCase):
    def test_parallel_log_fragments_do_not_mix(self):
        emitter = mock.Mock()
        stream = worker._LogStream(emitter)
        stream.write("foreground")
        other = threading.Thread(target=stream.write, args=("background\r\n",))
        other.start()
        other.join()
        stream.write("\n")
        stream.flush()
        self.assertCountEqual([c.kwargs["line"] for c in emitter.emit.call_args_list],
                              ["foreground", "background"])

    def test_scheduler_stops_on_unresolvable_dependencies(self):
        for deps in (["missing"], ["self"]):
            with self.subTest(deps=deps):
                cancel = threading.Event()
                timer = threading.Timer(0.5, cancel.set)
                timer.start()
                try:
                    with self.assertRaisesRegex(ValueError, "dependencies"):
                        worker._run_subjobs([("job", "self", mock.Mock(), {"depends_on": deps})],
                                            mock.Mock(), cancel)
                finally:
                    timer.cancel()

    def test_emitter_failure_releases_scheduler_slot(self):
        emitter = mock.Mock()
        def emit(event, **payload):
            if payload.get("status") == "running":
                raise BrokenPipeError("closed")
        emitter.emit.side_effect = emit
        # Bound the wait even if a failed worker leaves active_count nonzero.
        original = threading.Condition.wait
        def bounded(condition, timeout=None):
            if timeout == 0.1 and not original(condition, timeout=0.25):
                raise AssertionError("scheduler stalled")
            return True if timeout == 0.1 else original(condition, timeout)
        job = mock.Mock()
        with mock.patch.object(threading.Condition, "wait", bounded):
            with self.assertRaises(BrokenPipeError):
                worker._run_subjobs([("job", "job", job)], emitter, threading.Event())
        job.assert_not_called()

    def test_failed_communication_reaps_child_and_closes_pipes(self):
        import sys
        from textures.scripts import hw_compute
        proc = hw_compute.subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"],
                                           stdout=hw_compute.subprocess.PIPE, stderr=hw_compute.subprocess.PIPE)
        try:
            with mock.patch.object(hw_compute.subprocess, "Popen", return_value=proc), \
                    mock.patch.object(proc, "communicate", side_effect=OSError("read failed")):
                with self.assertRaisesRegex(OSError, "read failed"):
                    hw_compute.run_subprocess_ecore(["unused"], e_cores_only=False)
            self.assertIsNotNone(proc.poll())
            self.assertTrue(proc.stdout.closed and proc.stderr.closed)
        finally:
            proc.kill()
            proc.wait()
            proc.stdout.close()
            proc.stderr.close()

    def test_worker_subjobs_emits_plan_and_subjob_events_with_v1(self):
        emitted = []

        class _Emitter:
            def emit(self, event, **payload):
                emitted.append({"v": 1, "event": event, **payload})

        subjobs = [
            ("Core", "core", lambda pcb, ce: {"ok": True}),
            ("Tank A", "tank_a", lambda pcb, ce: pcb({"current": 1, "total": 2, "message": "step"}), {"depends_on": ["core"]}),
        ]
        res = worker._run_subjobs(subjobs, _Emitter(), threading.Event())
        self.assertEqual(res["errors"], [])
        self.assertFalse(res["cancelled"])
        plan_ev = next(e for e in emitted if e["event"] == "plan")
        self.assertEqual([j["target"] for j in plan_ev["jobs"]], ["core", "tank_a"])
        sub_events = [e for e in emitted if e["event"] == "subjob"]
        self.assertTrue(any(e["target"] == "core" and e["status"] == "done" for e in sub_events))
        self.assertTrue(any(e["target"] == "tank_a" and e["status"] == "done" for e in sub_events))


    def test_core_build_finishes_before_gpu_jobs_start(self):
        """The core's D3D11 WARP shader checks overlapping DirectML reset the GPU and stalled Apply."""
        events, lock = [], threading.Lock()

        def job(name, secs):
            def run(pcb, ce):
                with lock:
                    events.append(("start", name))
                threading.Event().wait(secs)
                with lock:
                    events.append(("end", name))
            return run

        class _Emitter:
            def emit(self, event, **payload):
                pass

        subjobs = [("Graphics pack", "core", job("core", 0.2), worker._CORE_ALONE),
                   ("Tank", "tank_a", job("tank_a", 0.01)), ("Camouflages", "camos", job("camos", 0.01))]
        with mock.patch.object(worker.hw_compute, "detect_cpu_topology", return_value={"recommended_workers": 9}):
            res = worker._run_subjobs(subjobs, _Emitter(), threading.Event())
        self.assertEqual(res["errors"], [])
        self.assertEqual(events[:2], [("start", "core"), ("end", "core")])
        self.assertEqual(len(events), 6)

    def test_max_parallel_subjobs_bounds(self):
        self.assertEqual(worker._max_parallel_subjobs(4), 1)
        self.assertEqual(worker._max_parallel_subjobs(7), 1)
        self.assertEqual(worker._max_parallel_subjobs(8), 2)
        self.assertEqual(worker._max_parallel_subjobs(10), 2)
        self.assertEqual(worker._max_parallel_subjobs(16), 2)

class ShadowsRoutesAndApiTests(unittest.TestCase):
    def test_build_attachments_target_invokes_build_attachments(self):
        from argparse import Namespace
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "game"
            (game / "res" / "packages").mkdir(parents=True)
            (game / "mods" / "2.4.2.1").mkdir(parents=True)
            (game / "paths.xml").write_text('<root><Path mask="*.wotmod">mods/2.4.2.1</Path></root>', encoding="utf-8")
            cfg_path = root / "config.json"
            cfg = {"schema_version": 1, "game_dir": str(game), "tanks": [], "attachment_ids": [10]}
            cfg_path.write_text(__import__("json").dumps(cfg), encoding="utf-8")
            build_att = mock.Mock()
            ops = {
                "load_rt": mock.Mock(),
                "balanced_cpu": lambda _n: 1,
                "build_tank": mock.Mock(side_effect=AssertionError("should not build tank")),
                "build_core": mock.Mock(),
                "build_camos": mock.Mock(),
                "build_attachments": build_att,
                "build_replay_studio": mock.Mock(),
            }
            emitter = mock.Mock()
            done = {"logs": [], "native_logs": [], "installed": {}, "removed": [], "data_cache_refreshed": False}
            with mock.patch.object(worker, "_build_runtime", return_value=ops), \
                 mock.patch.object(worker, "_runtime_paths", return_value={"out_dir": str(root / "MOD"), "cache_dir": str(root / "cache")}), \
                 mock.patch("unified.core.publish.publish", return_value=done) as publish:
                rc = worker._run_build(Namespace(config=str(cfg_path), target="attachments", mark=None), emitter, threading.Event())
            self.assertEqual(rc, 0)
            build_att.assert_called_once()
            publish.assert_called_once()  # the build is installed by the deploy step that follows it

    def test_apply_sync_cleanup_only_remembers_vehicle_data_and_runs_native_in_deploy(self):
        from argparse import Namespace
        from unified import unified_core, verify_unified
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            cfg = {"schema_version": 1, "game_dir": "client", "tanks": [], "shadows": {"cpu_opt": True}}
            cfg_path.write_text(__import__("json").dumps(cfg), encoding="utf-8")
            deployment = mock.Mock(game_dir="client", mods_dir="client/mods")
            plan = dict(
                valid=True, native_apply=True, total_actions=1, core_build=False, core_sync=False,
                data_cache_refresh=True, superseded_remove=["zz_eu_all_tanks_water_effects.wotmod"],
                tanks_remove=[], camos_remove=False, tanks_build=[], tanks_sync=[],
                camos_build=False, camos_sync=False,
            )
            native_st = {"exe_matches": True, "proxy_matches": True, "cpu_opt_matches": False, "any_enabled": True}
            seen = []
            with mock.patch.object(unified_core, "ensure_unified_config", return_value=cfg), \
                 mock.patch.object(worker, "_runtime_paths", return_value={"out_dir": str(root / "out"), "cache_dir": str(root / "cache")}), \
                 mock.patch.object(unified_core.ClientDeploymentTarget, "capture", return_value=deployment), \
                 mock.patch.object(verify_unified, "_inspect_native_shadow", return_value=native_st), \
                 mock.patch.object(unified_core, "plan_sync", return_value=plan), \
                 mock.patch.object(unified_core, "resolve_albedo_tank_specs", return_value={}), \
                 mock.patch.object(unified_core, "apply_native_profile", return_value=["cpu"]), \
                 mock.patch.object(worker, "_run_subjobs", side_effect=lambda subjobs, *_a: seen.extend(subjobs) or
                                   {"errors": [], "cancelled": False, "data_cache_refreshed": False}):
                rc = worker._run_apply_core(Namespace(config=str(cfg_path), apply_native=True), mock.Mock(), threading.Event())
                self.assertEqual(rc, 0)
                self.assertEqual([j[1] for j in seen], ["deploy"])

                call_order = []
                deployment.remember_vehicle_data.side_effect = lambda: call_order.append("remember")
                deployment.refresh_vehicle_data.side_effect = lambda **_k: call_order.append("refresh") or True
                with mock.patch("unified.core.planner.sync_cleanup_names",
                                return_value=([], ["zz_eu_all_tanks_water_effects.wotmod"])), \
                     mock.patch("unified.core.publish.PackageTransaction") as txn_cls, \
                     mock.patch("unified.core.publish.recover", return_value=[]), \
                     mock.patch("unified.core.publish.update_manifest"), \
                     mock.patch("unified.core.publish.os.makedirs"):
                    txn = txn_cls.return_value
                    txn.installed, txn.removed = {}, ["zz_eu_all_tanks_water_effects.wotmod"]
                    txn.remove.side_effect = lambda *_a: call_order.append("cleanup")
                    res = seen[0][2](None, threading.Event())
            self.assertTrue(res["data_cache_refreshed"])
            self.assertEqual(res["native_logs"], ["cpu"])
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
                with self.assertRaisesRegex(ValueError, "already exists and differs"):
                    storage.migrate_storage_folders(old_paths, new_paths, move_files=True)

            self.assertEqual(Path(dst_file).read_bytes(), b"BBBBBBBB")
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


    def test_corrupt_cached_png_rebuilds_in_camo_and_tank_packers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = root / "cache"
            work = root / "work"
            cache.mkdir()
            work.mkdir()

            # Camo corrupt cache rebuild
            corrupt_camo = cache / "camo_key_fast_16x16.png"
            corrupt_camo.write_bytes(b"\x89PNG\r\n\x1a\ncorrupt")
            with mock.patch.object(camo_packer, "_extract_pkg_dds_as_rgba", return_value=Image.new("RGBA", (8, 8), (1, 2, 3, 255))):
                im = camo_packer.get_camo_rgba(
                    "vehicles/russian/Camouflage/c.dds", "p.pkg", 16, 16, "CAMO_RGB",
                    str(cache), str(root), {}, "texconv.exe",
                    upscale_mode="fast", rebuild_cache=False, work_dir=str(work), src_textures_dir=None,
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
                str(root), "british", "GB01_Test", "hull_AM", "t.pkg", "fast", 16, 16, str(cache)
            )
            Path(tank_cache).write_bytes(b"corrupt png")
            with mock.patch.object(tank_packer, "_extract_pkg_dds_as_rgba", return_value=Image.new("RGBA", (8, 8), (4, 5, 6, 255))):
                t_im = tank_packer.get_source_rgba(
                    "hull_AM", "t.pkg", "british", "GB01_Test", 16, 16, "AM",
                    str(cache), str(root), {}, "texconv.exe",
                    upscale_mode="fast", rebuild_cache=False, work_dir=str(work), src_textures_dir=None,
                )
            self.assertEqual(t_im.size, (16, 16))
            with Image.open(tank_cache) as rebuilt_t:
                self.assertEqual(rebuilt_t.size, (16, 16))

    def test_attachment_forwards_gpu_and_scale(self):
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
            self.assertEqual(up_mock.call_args.kwargs["scale"], 2)

            self.assertEqual(up_mock.call_args.kwargs["gpu_id"], 3)



    def test_discovery_cache_creates_missing_parent_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = os.path.join(tmp, "nested", "MOD", ".discovery_cache.json")
            with mock.patch.object(wot_discovery, "_DISCOVERY_CACHE_FILE", cache_file):
                wot_discovery._save_discovery_disk_locked()
            self.assertTrue(os.path.isfile(cache_file))


if __name__ == "__main__":
    unittest.main()
