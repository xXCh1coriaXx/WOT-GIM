import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "unified"))
import unified_core as core
import wot_discovery


class TestMapLifecycle(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.game = root / "game"
        self.out = root / "output"
        self.mods = self.game / "mods" / "1"
        self.mods.mkdir(parents=True)
        self.out.mkdir()
        self.karelia = wot_discovery.make_map_spec("01_karelia")
        self.tundra = wot_discovery.make_map_spec("63_tundra")
        with zipfile.ZipFile(self.out / self.karelia["wotmod"], "w") as archive:
            archive.writestr("res/maps/example.dds", b"texture")
        self.paths = mock.patch.object(core, "detect_client_paths", return_value={"valid": True, "mods_dir": str(self.mods)})
        self.validator = mock.patch.object(core, "validate_map_build", return_value=(True, "valid"))
        self.paths.start()
        self.validate = self.validator.start()
        self.addCleanup(self.paths.stop)
        self.addCleanup(self.validator.stop)

    def test_install_remove_preserves_local_build_and_external_edits(self):
        game, out, mods = self.game, self.out, self.mods
        assert core.install_map_package(str(game), str(out), self.karelia)["installed"]
        target = mods / core.MAPS_WOTMOD
        target.write_bytes(b"external edit")
        with self.assertRaisesRegex(RuntimeError, "unchanged owned"):
            core.remove_map_package(str(game), str(out), self.karelia)
        assert target.read_bytes() == b"external edit"
        assert core.map_package_status(str(game), str(out), self.karelia)["status"] == "conflict"
        target.unlink()
        assert not core.remove_map_package(str(game), str(out), self.karelia)["desired"]
        assert (out / self.karelia["wotmod"]).exists()
        assert core._sync_map_package(str(game), str(out), self.karelia)["status"] == "removed"

    def test_sync_revalidates_and_deactivates_stale_owned_package(self):
        game, out, mods, validate = self.game, self.out, self.mods, self.validate
        core.install_map_package(str(game), str(out), self.karelia)
        validate.return_value = (False, "source changed")
        result = core._sync_map_package(str(game), str(out), self.karelia)
        assert not result["ok"] and result["desired"] and "source changed" in result["detail"]
        assert not (mods / core.MAPS_WOTMOD).exists()

    def test_collision_and_unowned_destination_are_never_replaced(self):
        game, out, mods = self.game, self.out, self.mods
        other = mods / "other.wotmod"
        with zipfile.ZipFile(other, "w") as archive:
            archive.writestr("res/maps/example.dds", b"other")
        with self.assertRaisesRegex(RuntimeError, "collision"):
            core.install_map_package(str(game), str(out), self.karelia)
        other.unlink()
        target = mods / core.MAPS_WOTMOD
        target.write_bytes(b"unowned")
        with self.assertRaisesRegex(RuntimeError, "unchanged owned"):
            core.install_map_package(str(game), str(out), self.karelia)
        assert target.read_bytes() == b"unowned"

    def test_patch_version_carry_forward(self):
        game, out, mods = self.game, self.out, self.mods
        core.install_map_package(str(game), str(out), self.karelia)
        next_mods = game / "mods" / "2"
        next_mods.mkdir()
        with mock.patch.object(core, "detect_client_paths", return_value={"valid": True, "mods_dir": str(next_mods)}):
            result = core._sync_map_package(str(game), str(out), self.karelia)
            assert result["ok"] and result["installed"]
            assert (next_mods / core.MAPS_WOTMOD).exists()

    def test_sync_carries_approved_package_after_local_rebuild(self):
        game, out, mods = self.game, self.out, self.mods
        core.install_map_package(str(game), str(out), self.karelia)
        approved = (mods / core.MAPS_WOTMOD).read_bytes()
        with zipfile.ZipFile(out / self.karelia["wotmod"], "w") as archive:
            archive.writestr("res/maps/example.dds", b"new build")
        status = core.map_package_status(str(game), str(out), self.karelia)
        assert status["ok"] and status["local_differs"]
        next_mods = game / "mods" / "2"
        next_mods.mkdir()
        with mock.patch.object(core, "detect_client_paths", return_value={"valid": True, "mods_dir": str(next_mods)}):
            assert core._sync_map_package(str(game), str(out), self.karelia)["ok"]
            assert (next_mods / core.MAPS_WOTMOD).read_bytes() == approved

    def test_state_save_failure_restores_owned_package(self):
        game, out, mods = self.game, self.out, self.mods
        core.install_map_package(str(game), str(out), self.karelia)
        target = mods / core.MAPS_WOTMOD
        approved = target.read_bytes()
        with zipfile.ZipFile(out / self.karelia["wotmod"], "w") as archive:
            archive.writestr("res/maps/example.dds", b"new build")
        with mock.patch.object(core, "_save_maps_state", side_effect=OSError("disk error")):
            with self.assertRaisesRegex(OSError, "disk error"):
                core.install_map_package(str(game), str(out), self.karelia)
        assert target.read_bytes() == approved
        assert core.map_package_status(str(game), str(out), self.karelia)["installed"]

    def test_state_save_failure_on_first_install_removes_unowned_copy(self):
        with mock.patch.object(core, "_save_maps_state", side_effect=OSError("disk error")):
            with self.assertRaisesRegex(OSError, "disk error"):
                core.install_map_package(str(self.game), str(self.out), self.karelia)
        assert not (self.mods / core.MAPS_WOTMOD).exists()

    def test_interrupted_publish_recovers_prior_owned_package(self):
        core.install_map_package(str(self.game), str(self.out), self.karelia)
        target = self.mods / core.MAPS_WOTMOD
        old = target.read_bytes()
        with zipfile.ZipFile(self.out / self.karelia["wotmod"], "w") as archive:
            archive.writestr("res/maps/example.dds", b"new build")
        with mock.patch.object(core, "_save_maps_state", side_effect=SystemExit("interrupted")):
            with self.assertRaises(SystemExit):
                core.install_map_package(str(self.game), str(self.out), self.karelia)
        self.assertNotEqual(target.read_bytes(), old)
        core._recover_map_transaction(str(self.game), str(self.out))
        self.assertEqual(target.read_bytes(), old)
        self.assertFalse((self.out / ".maps-transaction.json").exists())
        with zipfile.ZipFile(target) as archive:
            self.assertTrue(all(item.compress_type == zipfile.ZIP_STORED for item in archive.infolist()))

    def test_recovery_preserves_external_edit(self):
        core.install_map_package(str(self.game), str(self.out), self.karelia)
        target = self.mods / core.MAPS_WOTMOD
        with mock.patch.object(core, "_save_maps_state", side_effect=SystemExit("interrupted")):
            with self.assertRaises(SystemExit):
                core.remove_map_package(str(self.game), str(self.out), self.karelia)
        target.write_bytes(b"external edit")
        with self.assertRaisesRegex(RuntimeError, "changed during"):
            core._recover_map_transaction(str(self.game), str(self.out))
        self.assertEqual(target.read_bytes(), b"external edit")
        self.assertTrue((self.out / ".maps-transaction.json").exists())

    def test_stock_restore_removes_recorded_map_without_configuration(self):
        import shadow_patcher_gui as spg
        core.install_map_package(str(self.game), str(self.out), self.karelia)
        with mock.patch.object(spg, "is_wot_running", return_value=False):
            result = core.restore_stock(str(self.game), {"maps": []}, str(self.out))
        self.assertTrue(result["ok"], result["errors"])
        self.assertFalse((self.mods / core.MAPS_WOTMOD).exists())
        self.assertTrue((self.out / self.karelia["wotmod"]).exists())

    def test_installing_tundra_removes_legacy_tundra_2k_package(self):
        legacy = self.mods / "tundra_albedo_2k.wotmod"
        with zipfile.ZipFile(legacy, "w") as archive:
            archive.writestr("res/maps/example.dds", b"legacy")
        with zipfile.ZipFile(self.out / self.tundra["wotmod"], "w") as archive:
            archive.writestr("res/maps/example.dds", b"new tundra")
        res = core.install_map_package(str(self.game), str(self.out), self.tundra)
        self.assertTrue(res["installed"])
        self.assertFalse(legacy.exists())
        self.assertTrue((self.mods / core.MAPS_WOTMOD).exists())

    def test_restore_stock_respects_custom_out_dir(self):
        core.install_map_package(str(self.game), str(self.out), self.karelia)
        self.assertTrue((self.mods / core.MAPS_WOTMOD).exists())
        res = core.restore_stock(str(self.game), {"tanks": []}, out_dir=str(self.out))
        self.assertTrue(res["ok"])
        self.assertIn(core.MAPS_WOTMOD, res["removed_mods"])
        self.assertFalse((self.mods / core.MAPS_WOTMOD).exists())
        self.assertFalse(core.map_package_status(str(self.game), str(self.out), self.karelia)["desired"])

    def test_two_wotgim_map_packages_merge_and_dedup_into_maps_albedo(self):
        import verify_unified

        shared_entry = "res/content/buildings/00_detail_sets/detail_set_am_city_02_am.dds"
        with zipfile.ZipFile(self.out / self.tundra["wotmod"], "w") as archive:
            archive.writestr("meta.xml", "<root><id>local.wotgim.map.tundra</id></root>")
            archive.writestr(shared_entry, b"tundra-2x")
            archive.writestr("res/maps/tundra_only.dds", b"tundra-only")
        with zipfile.ZipFile(self.out / self.karelia["wotmod"], "w") as archive:
            archive.writestr("meta.xml", "<root><id>local.wotgim.map.karelia</id></root>")
            archive.writestr(shared_entry, b"karelia-4x-larger-payload")
            archive.writestr("res/maps/karelia_only.dds", b"karelia-only")

        res1 = core.install_map_package(str(self.game), str(self.out), self.tundra)
        res2 = core.install_map_package(str(self.game), str(self.out), self.karelia)
        self.assertTrue(res1["installed"] and res2["installed"])
        merged = self.mods / core.MAPS_WOTMOD
        self.assertTrue(merged.exists())
        self.assertFalse((self.mods / self.tundra["wotmod"]).exists())
        self.assertFalse((self.mods / self.karelia["wotmod"]).exists())

        with zipfile.ZipFile(merged, "r") as zf:
            names = zf.namelist()
            self.assertEqual(names.count(shared_entry), 1)
            self.assertEqual(zf.read(shared_entry), b"karelia-4x-larger-payload")
            self.assertIn("res/maps/tundra_only.dds", names)
            self.assertIn("res/maps/karelia_only.dds", names)
            self.assertTrue(all(info.compress_type == zipfile.ZIP_STORED for info in zf.infolist()))

        with zipfile.ZipFile(self.out / core.CORE_WOTMOD, "w") as zf:
            zf.writestr("meta.xml", "<root/>")
        with zipfile.ZipFile(self.mods / core.CORE_WOTMOD, "w") as zf:
            zf.writestr("meta.xml", "<root/>")
        ok_sync, detail = verify_unified._check_sync_and_collisions(str(self.out), str(self.mods), {}, include_camos=False)
        self.assertTrue(ok_sync, detail)
        self.assertIn("0 VFS collisions", detail)

        # Removing Tundra keeps wotgim_maps.wotmod with Karelia; removing Karelia deletes it
        core.remove_map_package(str(self.game), str(self.out), self.tundra)
        self.assertTrue(merged.exists())
        with zipfile.ZipFile(merged, "r") as zf:
            self.assertNotIn("res/maps/tundra_only.dds", zf.namelist())
            self.assertIn("res/maps/karelia_only.dds", zf.namelist())
        core.remove_map_package(str(self.game), str(self.out), self.karelia)
        self.assertFalse(merged.exists())

    def test_legacy_maps_albedo_parts_migrate_cleanly_to_wotgim_maps(self):
        import json

        legacy1 = self.mods / "maps_albedo.wotmod"
        legacy2 = self.mods / "maps_albedo-part2.wotmod"
        for lp in (legacy1, legacy2):
            with zipfile.ZipFile(lp, "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("meta.xml", "<root><id>local.wotgim.maps</id></root>")
                zf.writestr("res/maps/old.dds", b"legacy")

        state = {
            core._map_key(str(self.game)): {
                "maps": {
                    "karelia": {
                        "desired": True,
                        "map_id": "01_karelia",
                        "name": "Karelia",
                        "wotmod": "karelia_albedo.wotmod",
                        "source_sha256": core._map_hash(str(self.out / self.karelia["wotmod"])),
                    }
                },
                "merged_path": core._map_key(str(legacy1)),
                "merged_sha256": core._map_hash(str(legacy1)),
                "merged_parts": [
                    {"filename": "maps_albedo.wotmod", "path": core._map_key(str(legacy1)), "sha256": core._map_hash(str(legacy1))},
                    {"filename": "maps_albedo-part2.wotmod", "path": core._map_key(str(legacy2)), "sha256": core._map_hash(str(legacy2))},
                ],
            }
        }
        (self.out / "maps_install_state.json").write_text(json.dumps(state), encoding="utf-8")

        st = core.map_package_status(str(self.game), str(self.out), self.karelia)
        self.assertEqual(st["status"], "missing")
        self.assertIn(core.MAPS_WOTMOD, st["detail"])

        cfg = {
            "maps": [{
                "key": "karelia",
                "map_id": "01_karelia",
                "name": "Karelia",
                "wotmod": "wotgim_map_karelia.wotmod",
                "enabled": True,
                "scale": 2,
                "textures": ["res/maps/example.dds"],
            }],
        }
        with mock.patch.object(core, "read_map_manifest", return_value={"scale": 2, "sources": ["res/maps/example.dds"], "marked": False}):
            statuses = core.deploy_configured_maps(str(self.game), str(self.out), cfg)
        self.assertTrue(statuses["karelia"]["installed"])
        self.assertTrue((self.mods / core.MAPS_WOTMOD).is_file())
        self.assertFalse(legacy1.exists())
        self.assertFalse(legacy2.exists())
        saved_state = json.loads((self.out / "maps_install_state.json").read_text(encoding="utf-8"))
        saved_parts = saved_state[core._map_key(str(self.game))]["merged_parts"]
        self.assertEqual([p["filename"] for p in saved_parts], [core.MAPS_WOTMOD])
