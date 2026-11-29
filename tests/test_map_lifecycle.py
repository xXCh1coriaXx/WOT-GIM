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
        target = mods / self.karelia["wotmod"]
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
        assert not (mods / self.karelia["wotmod"]).exists()

    def test_collision_and_unowned_destination_are_never_replaced(self):
        game, out, mods = self.game, self.out, self.mods
        other = mods / "other.wotmod"
        with zipfile.ZipFile(other, "w") as archive:
            archive.writestr("res/maps/example.dds", b"other")
        with self.assertRaisesRegex(RuntimeError, "collision"):
            core.install_map_package(str(game), str(out), self.karelia)
        other.unlink()
        target = mods / self.karelia["wotmod"]
        target.write_bytes(b"unowned")
        with self.assertRaisesRegex(RuntimeError, "not an unchanged owned"):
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
            assert (next_mods / self.karelia["wotmod"]).exists()

    def test_sync_carries_approved_package_after_local_rebuild(self):
        game, out, mods = self.game, self.out, self.mods
        core.install_map_package(str(game), str(out), self.karelia)
        approved = (mods / self.karelia["wotmod"]).read_bytes()
        with zipfile.ZipFile(out / self.karelia["wotmod"], "w") as archive:
            archive.writestr("res/maps/example.dds", b"new build")
        status = core.map_package_status(str(game), str(out), self.karelia)
        assert status["ok"] and status["local_differs"]
        next_mods = game / "mods" / "2"
        next_mods.mkdir()
        with mock.patch.object(core, "detect_client_paths", return_value={"valid": True, "mods_dir": str(next_mods)}):
            assert core._sync_map_package(str(game), str(out), self.karelia)["ok"]
            assert (next_mods / self.karelia["wotmod"]).read_bytes() == approved

    def test_state_save_failure_restores_owned_package(self):
        game, out, mods = self.game, self.out, self.mods
        core.install_map_package(str(game), str(out), self.karelia)
        target = mods / self.karelia["wotmod"]
        approved = target.read_bytes()
        with zipfile.ZipFile(out / self.karelia["wotmod"], "w") as archive:
            archive.writestr("res/maps/example.dds", b"new build")
        with mock.patch.object(core, "_save_map_state", side_effect=OSError("disk error")):
            with self.assertRaisesRegex(OSError, "disk error"):
                core.install_map_package(str(game), str(out), self.karelia)
        assert target.read_bytes() == approved
        assert core.map_package_status(str(game), str(out), self.karelia)["installed"]

    def test_state_save_failure_on_first_install_removes_unowned_copy(self):
        with mock.patch.object(core, "_save_map_state", side_effect=OSError("disk error")):
            with self.assertRaisesRegex(OSError, "disk error"):
                core.install_map_package(str(self.game), str(self.out), self.karelia)
        assert not (self.mods / self.karelia["wotmod"]).exists()

    def test_installing_tundra_removes_legacy_tundra_2k_package(self):
        legacy = self.mods / "tundra_albedo_2k.wotmod"
        with zipfile.ZipFile(legacy, "w") as archive:
            archive.writestr("res/maps/example.dds", b"legacy")
        with zipfile.ZipFile(self.out / self.tundra["wotmod"], "w") as archive:
            archive.writestr("res/maps/example.dds", b"new tundra")
        res = core.install_map_package(str(self.game), str(self.out), self.tundra)
        self.assertTrue(res["installed"])
        self.assertFalse(legacy.exists())
        self.assertTrue((self.mods / self.tundra["wotmod"]).exists())

    def test_restore_stock_respects_custom_out_dir(self):
        core.install_map_package(str(self.game), str(self.out), self.karelia)
        self.assertTrue((self.mods / self.karelia["wotmod"]).exists())
        res = core.restore_stock(str(self.game), {"tanks": []}, out_dir=str(self.out))
        self.assertTrue(res["ok"])
        self.assertIn(self.karelia["wotmod"], res["removed_mods"])
        self.assertFalse((self.mods / self.karelia["wotmod"]).exists())
        self.assertFalse(core.map_package_status(str(self.game), str(self.out), self.karelia)["desired"])

    def test_two_wotgim_map_packages_allow_shared_textures(self):
        import verify_unified

        shared_entry = "res/content/buildings/00_detail_sets/detail_set_am_city_02_am.dds"
        with zipfile.ZipFile(self.out / self.tundra["wotmod"], "w") as archive:
            archive.writestr("meta.xml", "<root><id>local.wotgim.map.tundra</id></root>")
            archive.writestr(shared_entry, b"tundra-shared")
        with zipfile.ZipFile(self.out / self.karelia["wotmod"], "w") as archive:
            archive.writestr("meta.xml", "<root><id>local.wotgim.map.karelia</id></root>")
            archive.writestr(shared_entry, b"karelia-shared")

        res1 = core.install_map_package(str(self.game), str(self.out), self.tundra)
        res2 = core.install_map_package(str(self.game), str(self.out), self.karelia)
        self.assertTrue(res1["installed"] and res2["installed"])
        st1 = core.map_package_status(str(self.game), str(self.out), self.tundra)
        st2 = core.map_package_status(str(self.game), str(self.out), self.karelia)
        self.assertTrue(st1["ok"] and st1["installed"])
        self.assertTrue(st2["ok"] and st2["installed"])

        ok_sync, detail = verify_unified._check_sync_and_collisions(str(self.out), str(self.mods), {}, include_camos=False)
        self.assertFalse(ok_sync)  # missing core in temp mods dir
        # Seed core mod to verify the collision check specifically passes with shared map textures
        (self.out / core.CORE_WOTMOD).write_bytes(b"core")
        (self.mods / core.CORE_WOTMOD).write_bytes(b"core")
        ok_sync, detail = verify_unified._check_sync_and_collisions(str(self.out), str(self.mods), {}, include_camos=False)
        self.assertTrue(ok_sync, detail)
        self.assertIn("0 VFS collisions", detail)
        self.assertIn("shared map textures", detail)
