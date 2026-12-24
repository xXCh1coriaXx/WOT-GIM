import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from unified import unified_core as core
from unified import game_data_cache as cache
from shadows import build as shadows_build
from shadows import profile_apply as spg
from unified import verify_unified as verify
from unified import worker

SUPPORTED_MODS = json.loads((Path(__file__).resolve().parents[1] / "client_manifest.json").read_text("utf-8"))["MOD_DIRECTORY"].split()[0]


from unified.core import planner as core_planner  # noqa: E402

class VehicleDataCacheTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.game = root / "game"
        self.mods = self.game / "mods" / "2.4.2.1"
        self.mods.mkdir(parents=True)
        packages = self.game / "res" / "packages"
        packages.mkdir(parents=True)
        (packages / "fixture.pkg").touch()
        (self.game / "paths.xml").write_text(
            '<root><Path mask="*.wotmod">mods/2.4.2.1</Path></root>', encoding="utf-8"
        )
        self.out = root / "out"
        self.out.mkdir()
        self.data = self.game / "data.wgpdc"
        self.record = self.game / ".shadow-port" / "data_cache.json"
        self.version = self.mods.name
        self.cfg = {"game_dir": str(self.game), "tanks": [], "include_camos": False, "replay_cam_enabled": False,
                    "shadows": {"water_effects": True}}
        self.enterContext(mock.patch.object(spg, "is_wot_running", return_value=False))
        self.client_check = self.enterContext(mock.patch.object(shadows_build, "check_client"))
        self.enterContext(mock.patch.object(core_planner, "core_archive_matches", return_value=True))
        self.enterContext(mock.patch.object(verify, "core_archive_matches", return_value=True))
        self.make_core(self.mods)
        shutil.copyfile(self.mods / core.CORE_WOTMOD, self.out / core.CORE_WOTMOD)
        self.data.write_bytes(b"old game cache")
        os.utime(self.data, (1, 1))

    def make_core(self, directory, *, water=True, shader=b"shader"):
        entries = {"res/shader.fxo": shader}
        if water:
            entries[cache.TRACKSLIP_WOTMOD_MEMBER] = b"updated trail rules"
        core.write_wotmod_stored(str(directory / core.CORE_WOTMOD), entries, meta={"id": core.CORE_META_ID})

    def plan(self):
        return core.plan_sync(str(self.game), str(self.out), self.cfg)

    def apply(self):
        return core.apply_unified(str(self.game), self.cfg, str(self.out))

    def remake_cache(self):
        self.data.write_bytes(b"new game cache")
        since = json.loads(self.record.read_bytes())["since_ns"]
        os.utime(self.data, ns=(since, since + 1_000_000))

    def test_existing_install_refreshes_once(self):
        plan = self.plan()
        self.assertTrue(plan["data_cache_refresh"])
        self.assertEqual(plan["total_actions"], 1)
        self.assertTrue(self.apply()["data_cache_refreshed"])
        self.assertFalse(self.data.exists())
        record = json.loads(self.record.read_bytes())
        self.assertEqual(record["mods_version"], self.version)
        self.assertEqual(record["override"], cache.installed_override(self.mods))
        self.remake_cache()
        self.assertFalse(self.plan()["data_cache_refresh"])
        self.assertFalse(self.apply()["data_cache_refreshed"])
        self.assertTrue(self.data.exists())
        self.assertEqual(json.loads(self.record.read_bytes()), record)

    def test_new_patch_invalidates_untracked_stock_cache(self):
        self.make_core(self.mods, water=False)
        self.assertTrue(self.plan()["data_cache_refresh"])
        self.assertTrue(self.apply()["data_cache_refreshed"])
        self.assertFalse(self.data.exists())

    def test_disabling_patch_invalidates_even_without_a_record(self):
        self.cfg["shadows"]["water_effects"] = False
        self.make_core(self.out, water=False)
        self.assertTrue(self.plan()["data_cache_refresh"])
        self.assertTrue(self.apply()["data_cache_refreshed"])
        self.assertEqual(json.loads(self.record.read_bytes())["override"], "stock")
        self.remake_cache()
        self.assertFalse(self.apply()["data_cache_refreshed"])
        self.assertTrue(self.data.exists())

    def test_client_version_change_is_stale(self):
        self.apply()
        self.remake_cache()
        new_mods = self.mods.with_name("2.4.2.2")
        shutil.copytree(self.mods, new_mods)
        (self.game / "paths.xml").write_text(
            '<root><Path mask="*.wotmod">mods/2.4.2.2</Path></root>', encoding="utf-8"
        )
        self.assertTrue(self.plan()["data_cache_refresh"])
        self.assertTrue(self.apply()["data_cache_refreshed"])

    def test_locked_cache_has_actionable_error_and_is_retried(self):
        unlink = Path.unlink

        def lock_cache(path, *args, **kwargs):
            if path == self.data:
                raise PermissionError("locked")
            return unlink(path, *args, **kwargs)

        with mock.patch.object(Path, "unlink", lock_cache):
            with self.assertRaisesRegex(RuntimeError, "Close World of Tanks and the launcher"):
                self.apply()
        self.assertTrue(self.record.is_file())
        self.assertTrue(self.plan()["data_cache_refresh"])
        self.assertTrue(self.apply()["data_cache_refreshed"])

    def test_damaged_record_and_wrong_cache_types(self):
        self.record.parent.mkdir()
        self.record.write_bytes(b"invalid JSON")
        self.assertTrue(self.plan()["data_cache_refresh"])
        self.data.unlink()
        self.assertFalse(self.plan()["data_cache_refresh"])
        self.data.mkdir()
        self.assertFalse(self.plan()["data_cache_refresh"])
        self.assertFalse(self.apply()["data_cache_refreshed"])
        self.assertTrue(self.data.is_dir())

    def test_cache_link_is_left_alone(self):
        self.data.unlink()
        target = self.out / "untouched"
        target.write_bytes(b"target")
        try:
            self.data.symlink_to(target)
        except OSError:
            self.skipTest("Creating symlinks requires local permissions")
        self.assertFalse(self.plan()["data_cache_refresh"])
        self.assertFalse(cache.refresh(self.game, self.version, "stock", force=True))
        self.assertTrue(self.data.is_symlink())
        self.assertEqual(target.read_bytes(), b"target")

    def test_unrelated_core_update_keeps_cache_but_force_refresh_deletes_it(self):
        self.apply()
        self.remake_cache()
        self.make_core(self.out, shader=b"another shader")
        self.assertTrue(self.plan()["core_sync"])
        self.assertFalse(self.plan()["data_cache_refresh"])
        self.assertFalse(self.apply()["data_cache_refreshed"])
        self.assertTrue(self.data.exists())
        self.assertTrue(core.ClientDeploymentTarget.capture(str(self.game)).refresh_vehicle_data(force=True))
        self.assertFalse(self.data.exists())

    def test_restore_stock_clears_patch_cache_and_keeps_other_mods(self):
        foreign = self.mods / "another.wotmod"
        foreign.write_bytes(b"foreign mod")
        result = core.restore_stock(str(self.game), self.cfg, str(self.out))
        self.assertEqual(result["removed_mods"], [core.CORE_WOTMOD])
        self.assertFalse(result["errors"])
        self.assertFalse(self.data.exists())
        self.assertFalse(self.record.exists())
        self.assertEqual(foreign.read_bytes(), b"foreign mod")

    def test_restore_without_patch_keeps_stock_cache(self):
        self.make_core(self.mods, water=False)
        shutil.copyfile(self.mods / core.CORE_WOTMOD, self.out / core.CORE_WOTMOD)
        result = core.restore_stock(str(self.game), self.cfg, str(self.out))
        self.assertFalse(result["errors"])
        self.assertTrue(self.data.is_file())

    def test_restore_with_preserved_core_leaves_cache_alone(self):
        self.make_core(self.mods, shader=b"third-party edit")
        result = core.restore_stock(str(self.game), self.cfg, str(self.out))
        self.assertIn("Preserved", result["errors"][0])
        self.assertTrue(self.data.is_file())
        self.assertFalse(self.record.exists())

    def test_running_game_preserves_cache(self):
        with mock.patch.object(spg, "is_wot_running", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "Close World of Tanks"):
                self.apply()
            self.assertFalse(core.restore_stock(str(self.game), self.cfg, str(self.out))["ok"])
        self.assertTrue(self.data.is_file())
        self.assertFalse(self.record.exists())

    def test_refresh_only_web_apply_and_feature_status(self):
        def get_status():
            return verify.get_unified_status(str(self.game), str(self.out), self.cfg,
                                             prefs_path=str(self.game / "preferences.xml"), include_diagnostics=False)

        before = get_status()
        self.assertEqual(before["sync_plan"]["total_actions"], 1)
        self.assertEqual(before["shadow_features"]["water_effects"],
                         {"state": "pending", "detail": "Apply to game to use this"})
        from argparse import Namespace
        seen_subjobs = []
        res = None

        def fake_run_subjobs(subjobs, emitter, cancel_event):
            seen_subjobs.extend(subjobs)
            nonlocal res
            for item in subjobs:
                res = item[2](None, cancel_event)
            return {"data_cache_refreshed": bool(res and res.get("data_cache_refreshed")), "errors": [], "cancelled": False}

        emitter = mock.Mock()
        with mock.patch.object(worker, "ensure_unified_config", return_value=self.cfg, create=True), \
             mock.patch("unified.unified_core.ensure_unified_config", return_value=self.cfg), \
             mock.patch.object(worker, "_runtime_paths", return_value={"out_dir": str(self.out), "cache_dir": str(self.out)}), \
             mock.patch.object(worker, "_run_subjobs", side_effect=fake_run_subjobs):
            rc = worker._run_apply_core(Namespace(config="config.json", apply_native=False), emitter, mock.Mock(is_set=lambda: False))
        self.assertEqual(rc, 0)
        self.assertEqual([item[1] for item in seen_subjobs], ["deploy"])
        self.assertTrue(res["data_cache_refreshed"])
        self.assertFalse(self.data.exists())
        self.assertEqual(get_status()["shadow_features"]["water_effects"]["state"], "applied")

    def test_patch_day_pauses_client_specific_options_in_status(self):
        def status():
            return verify.get_unified_status(str(self.game), str(self.out), self.cfg,
                                             prefs_path=str(self.game / "preferences.xml"), include_diagnostics=False)

        self.assertEqual(status()["client_patch"], {"match": True, "verified_version": SUPPORTED_MODS, "paused": []})
        self.client_check.side_effect = ValueError("Expected client")
        self.cfg["shadows"]["exe_shadow_patch"] = True
        current = status()
        self.assertFalse(current["client_patch"]["match"])
        from unified.core.schema import CLIENT_SPECIFIC_KEYS, NATIVE_FEATURE_KEYS
        shadows = core.normalize_shadows(self.cfg["shadows"])
        expected = [key for key in (*CLIENT_SPECIFIC_KEYS, *NATIVE_FEATURE_KEYS) if shadows[key]]
        self.assertEqual(current["client_patch"]["paused"], expected)
        self.assertIn("exe_shadow_patch", expected)
        self.assertNotIn("terrain_visuals", expected)
        self.assertEqual(current["shadow_features"]["water_effects"]["state"], "paused")
        self.assertTrue(self.cfg["shadows"]["water_effects"], "the saved setting must stay on")

    def test_installation_check_reports_stale_cache(self):
        def cache_check():
            with mock.patch.object(verify, "_read_preferences_tq", return_value=(False, None, "fixture")):
                report = verify.run_unified_verification(str(self.out), str(self.game), self.cfg)
            return next(check for check in report["checks"] if check["name"] == "Vehicle data cache")

        self.assertFalse(cache_check()["ok"])
        self.apply()
        self.assertTrue(cache_check()["ok"])


class PackageOwnershipPlanTests(unittest.TestCase):
    """Core, tank and camouflage publication never replaces a package that isn't provably ours."""

    setUp = VehicleDataCacheTests.setUp
    make_core = VehicleDataCacheTests.make_core
    plan = VehicleDataCacheTests.plan
    apply = VehicleDataCacheTests.apply

    def occupy(self, name, meta_id=None, payload=b"theirs"):
        path = self.mods / name
        core.write_wotmod_stored(str(path), {"res/other.txt": payload},
                                 meta=None if meta_id is None else {"id": meta_id})
        return path

    def test_foreign_or_unlabelled_core_is_reported_and_never_replaced(self):
        self.make_core(self.out, shader=b"newer shader")
        for meta_id in ("someone.else.core", None):
            with self.subTest(meta_id=meta_id):
                installed = self.occupy(core.CORE_WOTMOD, meta_id)
                before = installed.read_bytes()
                plan = self.plan()
                self.assertFalse(plan["core_sync"] or plan["core_build"])
                self.assertIn(core.CORE_WOTMOD, plan["package_errors"][0])
                with self.assertRaisesRegex(ValueError, "Another mod already uses"):
                    self.apply()
                self.assertEqual(installed.read_bytes(), before)

    def test_blocked_core_keeps_its_predecessor_and_defers_native_apply(self):
        self.occupy(core.CORE_WOTMOD, "another.mod")
        self.occupy(core.SUPERSEDED_WOTMODS[0], core.CORE_META_ID)
        plan = core.plan_sync(str(self.game), str(self.out), self.cfg,
                              native_status={"needs_apply": True, "version_match": True})
        self.assertTrue(plan["package_errors"])
        self.assertEqual(plan["superseded_remove"], [])
        self.assertFalse(plan["native_apply"])

    def test_foreign_build_output_blocks_publication_before_build(self):
        path = self.out / core.CORE_WOTMOD
        core.write_wotmod_stored(str(path), {"res/file.txt": b"other"}, meta={"id": "other.mod"})
        plan = self.plan()
        self.assertIn(str(self.out), plan["package_errors"][0])
        self.assertFalse(plan["core_build"] or plan["core_sync"])

    def test_unreadable_core_is_preserved(self):
        self.make_core(self.out, shader=b"newer shader")
        installed = self.mods / core.CORE_WOTMOD
        installed.write_bytes(b"not a zip")
        self.assertIn("can't be read", self.plan()["package_errors"][0])
        with self.assertRaises(ValueError):
            self.apply()
        self.assertEqual(installed.read_bytes(), b"not a zip")

    def test_tank_and_camo_destinations_are_checked_before_publication(self):
        spec = {"key": "t1", "wotmod": "wotgim_tank_t1.wotmod", "nation": "n", "vehicle_dir": "v", "textures": []}
        core.write_wotmod_stored(str(self.out / spec["wotmod"]), {"res/a.dds": b"ours"},
                                 meta={"id": core.tank_meta_id("t1")})
        self.occupy(spec["wotmod"], core.tank_meta_id("other_tank"))
        self.enterContext(mock.patch.object(core_planner, "resolve_albedo_tank_specs", return_value={"t1": spec}))
        self.enterContext(mock.patch.object(core_planner, "tank_archive_matches", return_value=True))
        plan = self.plan()
        self.assertEqual(plan["tanks_sync"], [])
        self.assertTrue(any(spec["wotmod"] in error for error in plan["package_errors"]))

        # Our own older copy of the same package is replaced normally.
        self.occupy(spec["wotmod"], core.tank_meta_id("t1"), b"older")
        plan = self.plan()
        self.assertEqual(plan["tanks_sync"], ["t1"])
        self.assertEqual(plan["package_errors"], [])

        self.cfg.update(include_camos=True)
        self.enterContext(mock.patch.object(core_planner, "selected_camo_paths", return_value={"camo.dds"}))
        self.enterContext(mock.patch.object(core_planner, "resolve_camo_specs", return_value=[]))
        self.enterContext(mock.patch.object(core_planner, "camo_archive_matches", return_value=False))
        self.occupy(core.CAMOS_WOTMOD, "someone.else.camos")
        plan = self.plan()
        self.assertFalse(plan["camos_build"])
        self.assertTrue(any(core.CAMOS_WOTMOD in error for error in plan["package_errors"]))


class RustPatchDayStatusTests(unittest.TestCase):
    """The Rust host lists the paused options, so the patch-day banner shows after a game update."""

    def status_for(self, mods_version):
        import tempfile
        from tests._rust_host import RustHostServer
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        game = root / "game"
        (game / "res" / "packages").mkdir(parents=True)
        (game / "res" / "packages" / "dummy.pkg").write_bytes(b"PK")
        (game / "mods" / mods_version).mkdir(parents=True)
        (game / "paths.xml").write_text(f'<root><Paths><Path mask="*.wotmod">mods/{mods_version}</Path></Paths>'
                                        '<Packages><Package>res/packages/dummy.pkg</Package></Packages></root>',
                                        encoding="utf-8")
        (game / "version.xml").write_text(f"<version.xml><version> v.{mods_version} #1 </version></version.xml>",
                                          encoding="utf-8")
        cfg = root / "config.json"
        cfg.write_text(json.dumps({"schema_version": 1, "game_dir": str(game), "tanks": [],
                                   "shadows": {"water_effects": True, "cpu_opt": True, "terrain_visuals": True}}),
                       encoding="utf-8")
        with RustHostServer(cfg, data_dir=root / "data", game_dir=game) as host:
            status, data, _ = host.request("GET", "/api/status")
        self.assertEqual(status, 200)
        return data

    def test_paused_options_listed_only_after_a_game_update(self):
        self.assertEqual(self.status_for(SUPPORTED_MODS)["client_patch"]["paused"], [])
        patch = self.status_for("9.9.9.9")["client_patch"]
        self.assertFalse(patch["match"])
        self.assertIn("water_effects", patch["paused"])
        self.assertIn("cpu_opt", patch["paused"])
        self.assertNotIn("terrain_visuals", patch["paused"])  # not tied to the client version
