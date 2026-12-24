"""Restore and uninstall after game updates, with other tools' files, and with damaged state (MAINT-006)."""

import contextlib
import json
import os
import sys
import tempfile
import types
import unittest
from hashlib import sha256
from pathlib import Path
from unittest import mock

from shadows import profile_apply as spg
from textures.scripts import app_paths
from unified import uninstall_restore
from unified import unified_core as core
from unified.core import deployer, planner
from unified.core.storage import migrate_storage_folders

ROOT = Path(__file__).resolve().parents[1]
STOCK = b"fake stock exe"
OUR_PROXY = b"MZ" + "eu_shadow_proxy.ini".encode("utf-16-le")
OUR_CPU = b"MZ" + "wot_cpu_opt.ini".encode("utf-16-le")


class ClientFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.game = self.root / "game"
        self.mods = self.game / "mods" / "1"
        self.out = self.root / "out"
        self.win64 = self.game / "win64"
        for folder in (self.mods, self.out, self.win64):
            folder.mkdir(parents=True)
        client = {"valid": True, "mods_dir": str(self.mods), "version": "1"}
        for owner in (deployer, planner):
            self.enterContext(mock.patch.object(owner, "detect_client_paths", return_value=client))
        for name in ("is_wot_running", "ensure_game_closed"):
            self.enterContext(mock.patch.object(spg, name, return_value=False))

    def write_natives(self, exe=b"a newer game build"):
        (self.win64 / "WorldOfTanks.exe").write_bytes(exe)
        (self.win64 / "d3d11.dll").write_bytes(OUR_PROXY)
        (self.win64 / "version.dll").write_bytes(OUR_CPU)
        spg.save_ini(self.win64 / "eu_shadow_proxy.ini", spg.ProxySettings())
        (self.win64 / "wot_cpu_opt.ini").write_text("[CpuOpt]\nEnabled=1\n", encoding="utf-8")

    def updated_client(self):
        (self.game / "version.xml").write_text(
            "<root><version>v.9.9.9.9 #1</version><meta><client>1</client><realm>EU</realm></meta></root>",
            encoding="utf-8")

    def saved_profile(self):
        snapshot = self.game / spg.PROFILE_STATE / "previous.zip"
        snapshot.parent.mkdir(parents=True)
        snapshot.write_bytes(b"fixture")

    def stock_world(self):
        """A supported client whose EXE and configs verify as stock."""
        self.enterContext(mock.patch.object(spg, "check_client"))
        self.enterContext(mock.patch.object(spg, "STOCK_EXE_SHA256", sha256(STOCK).hexdigest()))
        for name in ("inspect_engine_config", "inspect_streaming_config"):
            self.enterContext(mock.patch.object(spg, name, return_value={"state": "STOCK"}))

    def restore(self):
        return core.restore_stock(str(self.game), {}, str(self.out))

    def names(self):
        return sorted(p.name for p in self.win64.iterdir())


class GameUpdateTests(ClientFixture):
    def check_clean(self, result):
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(self.names(), ["WorldOfTanks.exe"])
        self.assertEqual((self.win64 / "WorldOfTanks.exe").read_bytes(), b"a newer game build")
        self.assertTrue(any("WorldOfTanks.exe" in note for note in result["notes"]), result["notes"])

    def test_restore_without_saved_profile(self):
        self.write_natives()
        self.updated_client()
        self.check_clean(self.restore())

    def test_saved_profile_is_never_applied_across_versions(self):
        self.write_natives()
        self.updated_client()
        self.saved_profile()
        with mock.patch.object(spg, "restore_previous") as previous:
            result = self.restore()
        previous.assert_not_called()
        self.check_clean(result)

    def test_supported_client_with_unknown_exe_stays_an_error(self):
        self.write_natives()
        with mock.patch.object(spg, "check_client"):
            result = self.restore()
        self.assertFalse(result["ok"])
        self.assertEqual(self.names(), ["WorldOfTanks.exe"])

    def test_apply_with_nothing_native_removes_our_files(self):
        self.write_natives()
        self.updated_client()
        logs = deployer.apply_native_profile(str(self.game), {"shadows": {"cpu_opt": False}}, str(self.out))
        self.assertEqual(self.names(), ["WorldOfTanks.exe"])
        self.assertTrue(any("d3d11.dll" in line for line in logs), logs)


class OtherFilesTests(ClientFixture):
    def test_foreign_proxy_does_not_stop_our_cleanup(self):
        self.stock_world()
        self.write_natives(exe=STOCK)
        (self.win64 / "d3d11.dll").write_bytes(b"ReShade")
        self.saved_profile()
        result = self.restore()
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(self.names(), ["WorldOfTanks.exe", "d3d11.dll"])
        self.assertEqual((self.win64 / "d3d11.dll").read_bytes(), b"ReShade")
        self.assertTrue(any("d3d11.dll" in note for note in result["notes"]), result["notes"])

    def test_failed_profile_restore_still_removes_our_files(self):
        self.stock_world()
        self.write_natives(exe=STOCK)
        self.saved_profile()
        with mock.patch.object(spg, "restore_previous", side_effect=OSError("disk full")):
            result = self.restore()
        self.assertEqual(self.names(), ["WorldOfTanks.exe"])
        self.assertTrue(any("disk full" in note for note in result["notes"]), result)

    def _restore_with_loose_texture_rules(self, *, ours, engine="CUSTOM"):
        self.stock_world()
        (self.win64 / "WorldOfTanks.exe").write_bytes(STOCK)
        self.saved_profile()
        path = self.game / spg.LOOSE_TDL_REL_PATH
        path.parent.mkdir(parents=True)
        path.write_bytes(b"rules")
        if ours:
            (self.game / spg.LOOSE_TDL_HASH).write_bytes(sha256(b"rules").hexdigest().encode())
        with mock.patch.object(spg, "restore_previous", return_value=[]), \
                mock.patch.object(spg, "inspect_engine_config", return_value={"state": engine}):
            result = self.restore()
        self.assertEqual(path.read_bytes(), b"rules")
        return result

    def test_external_rules_and_custom_engine_config_are_notes(self):
        result = self._restore_with_loose_texture_rules(ours=False)
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(len(result["notes"]), 2, result["notes"])

    def test_our_own_leftover_and_tuned_config_stay_errors(self):
        result = self._restore_with_loose_texture_rules(ours=True, engine="OPTIMIZED")
        self.assertFalse(result["ok"])
        self.assertIn("texture_detail_levels.xml remains", result["errors"][0])
        self.assertIn("engine configuration", result["errors"][0])


class UninstallTests(ClientFixture):
    def setUp(self):
        super().setUp()
        self.data = self.root / "data"
        self.app = self.root / "app"
        self.data.mkdir()
        self.app.mkdir()
        (self.app / "install.json").write_text(json.dumps({"data_dir": str(self.data)}), encoding="utf-8")
        self.enterContext(mock.patch.dict(os.environ, {"WOT_GIM_DATA_DIR": str(self.data)}))

    def configure(self, game_dir):
        (self.data / "config.json").write_text(json.dumps({"game_dir": str(game_dir)}), encoding="utf-8")

    def fake_core(self):
        fake = types.SimpleNamespace(
            app_paths=types.SimpleNamespace(resolve_storage_paths=lambda cfg: {"out_dir": str(self.out)}),
            ensure_unified_config=mock.Mock(return_value={}),
            mutation_lock=lambda *args: contextlib.nullcontext(),
            restore_stock=mock.Mock(return_value={"errors": [], "ok": True}),
        )
        self.enterContext(mock.patch.dict(sys.modules, {"unified.unified_core": fake}))
        return fake

    def test_game_folder_left_without_the_game_does_not_block(self):
        self.configure(self.game)
        fake = self.fake_core()
        fake.restore_stock.return_value = {"errors": ["Invalid World of Tanks client directory"], "ok": False}
        self.assertEqual(uninstall_restore.main(self.app), 0)

    def test_damaged_config_is_reported_separately(self):
        for text in ("", "{half", "[]"):
            (self.data / "config.json").write_text(text, encoding="utf-8")
            self.assertEqual(uninstall_restore.main(self.app), uninstall_restore.CONFIG_UNREADABLE, repr(text))

    def test_every_client_apply_wrote_to_is_restored(self):
        clients = [self.root / name for name in ("eu", "ct", "gone")]
        for client in clients[:2]:
            (client / "win64").mkdir(parents=True)
            (client / "win64" / "WorldOfTanks.exe").write_bytes(b"exe")
        with mock.patch.object(app_paths, "is_installed", return_value=True), \
                mock.patch.object(app_paths, "DATA_ROOT", str(self.data)):
            for client in clients:
                deployer.record_applied_client(str(client))
            deployer.record_applied_client(str(clients[0]))
        self.configure(clients[1])
        fake = self.fake_core()
        self.assertEqual(uninstall_restore.main(self.app), 0)
        restored = [Path(c.args[0]).name for c in fake.restore_stock.call_args_list]
        self.assertEqual(restored, ["ct", "eu"])

    def test_apply_records_the_client_before_writing(self):
        deployment = core.ClientDeploymentTarget(str(self.game), str(self.mods), (), "1")
        with mock.patch.object(deployer, "record_applied_client") as record, \
                mock.patch.object(core.ClientDeploymentTarget, "require_current"), \
                mock.patch.object(deployer.game_data_cache, "remember_installed_override"), \
                mock.patch.object(deployer.game_data_cache, "installed_override"):
            deployment.remember_vehicle_data()
        record.assert_called_once_with(str(self.game))

    def test_installer_asks_before_skipping_the_restore(self):
        text = (ROOT / "installer" / "wot-gim.iss").read_text(encoding="utf-8")
        body = text[text.index("function InitializeUninstall"):]
        self.assertIn(f"Code = {uninstall_restore.CONFIG_UNREADABLE}", body)
        self.assertIn("UninstallSilent", body)
        self.assertIn("MB_YESNO or MB_DEFBUTTON2, IDNO", body)


class StorageMoveTests(ClientFixture):
    def test_different_file_at_destination_refuses_before_moving(self):
        old, new = self.root / "old", self.root / "new"
        old.mkdir()
        new.mkdir()
        (old / "a.txt").write_bytes(b"first")
        (old / "notes.txt").write_bytes(b"old notes")
        (new / "notes.txt").write_bytes(b"their notes")
        with self.assertRaisesRegex(ValueError, "notes.txt"):
            migrate_storage_folders({"out_dir": str(old), "cache_dir": str(self.out)},
                                    {"out_dir": str(new), "cache_dir": str(self.out)})
        self.assertEqual([p.name for p in new.iterdir()], ["notes.txt"])
        self.assertEqual((new / "notes.txt").read_bytes(), b"their notes")


if __name__ == "__main__":
    unittest.main()
