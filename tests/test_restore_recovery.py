"""Restore and uninstall after game updates, with other tools' files, and with damaged state (MAINT-006, MAINT-008)."""

import contextlib
import json
import os
import struct
import sys
import tempfile
import types
import unittest
import xml.etree.ElementTree as ET
from hashlib import sha256
from pathlib import Path
from unittest import mock
from zipfile import ZIP_DEFLATED, ZipFile

from shadows import profile_apply as spg
from shadows import track_mud_tiles
from tests._rust_host import RustHostServer
from textures.scripts import app_paths, attachment_textures
from textures.scripts.wot_common import CORE_META_ID, write_wotmod_stored
from unified import uninstall_restore, verify_unified
from unified import unified_core as core
from unified.core import deployer, planner
from unified.core.errors import ConfigVersionError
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
        with (self.game / spg.TRACK_MUD_REL_PATH).open("wb") as tiles:
            tiles.write(struct.pack("<4I", track_mud_tiles.MAGIC, track_mud_tiles.VERSION,
                                    len(track_mud_tiles.TILES), track_mud_tiles.TILE_BYTES))
            tiles.truncate(track_mud_tiles.FILE_BYTES)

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

    def test_apply_skips_program_options_the_new_version_does_not_support(self):
        self.write_natives()
        self.updated_client()
        before = self.names()
        with mock.patch.object(spg, "apply_profile") as apply:
            logs = deployer.apply_native_profile(str(self.game), {"shadows": {"exe_shadow_patch": True}}, str(self.out))
        apply.assert_not_called()
        self.assertEqual(self.names(), before)
        self.assertTrue(any("skipped" in line for line in logs), logs)

    def test_plan_removes_our_files_when_every_program_option_is_off(self):
        self.write_natives()
        for shadows, removes in (({"cpu_opt": False}, True), ({"cpu_opt": True}, False)):
            with self.subTest(shadows):
                native = verify_unified._inspect_native_shadow(str(self.game), shadows, client_version="9.9.9.9")
                plan = core.plan_sync(str(self.game), str(self.out), {"shadows": shadows}, native_status=native)
                self.assertEqual(plan["native_apply"], removes)
                self.assertEqual(bool(plan["native_blocked_reason"]), not removes)

    def test_app_status_plans_the_same_removal(self):
        self.write_natives()
        self.updated_client()
        for cpu_opt in (False, True):
            with self.subTest(cpu_opt=cpu_opt):
                self.check_both_plans("9.9.9.9", {"cpu_opt": cpu_opt}, applies=not cpu_opt, blocked=cpu_opt)

    def check_both_plans(self, mods_version, shadows, *, applies, blocked):
        """The app's own status and the Python one must plan the same Game program step."""
        (self.game / "paths.xml").write_text(
            f"<root><Paths><Path>./mods/{mods_version}</Path></Paths></root>", encoding="utf-8")
        native = verify_unified._inspect_native_shadow(str(self.game), shadows, client_version=mods_version)
        python = core.plan_sync(str(self.game), str(self.out), {"shadows": shadows}, native_status=native)
        config = self.root / "config.json"
        config.write_text(json.dumps({"schema_version": 1, "game_dir": str(self.game), "tanks": [],
                                      "shadows": shadows}), encoding="utf-8")
        with RustHostServer(config, data_dir=self.root, game_dir=self.game) as host:
            rust = host.request("GET", "/api/status?diagnostics=0", auth=True)[1]["sync_plan"]
        for name, plan in (("python", python), ("rust", rust)):
            self.assertEqual((plan["native_apply"], bool(plan["native_blocked_reason"])), (applies, blocked), name)

    def test_plans_ignore_other_tools_dlls(self):
        (self.win64 / "WorldOfTanks.exe").write_bytes(b"a newer game build")
        for name in ("d3d11.dll", "version.dll"):
            (self.win64 / name).write_bytes(b"ReShade")
        self.updated_client()
        self.check_both_plans("9.9.9.9", {"cpu_opt": False}, applies=False, blocked=False)

    def test_new_build_with_the_same_mods_folder_is_another_version(self):
        self.write_natives()
        self.updated_client()
        for cpu_opt in (False, True):
            with self.subTest(cpu_opt=cpu_opt):
                self.check_both_plans(verify_unified.SHADOW_CLIENT_VERSION, {"cpu_opt": cpu_opt},
                                      applies=not cpu_opt, blocked=cpu_opt)

    @staticmethod
    def attachment_meta():
        root = ET.Element("root")
        ET.SubElement(root, "id").text = "wotgim_attachments"
        root.append(ET.Comment(attachment_textures._PREFIX + "x"))
        return root

    def test_restore_cleans_older_version_folders(self):
        self.stock_world()
        (self.win64 / "WorldOfTanks.exe").write_bytes(STOCK)
        old = self.game / "mods" / "0.9"
        old.mkdir()
        write_wotmod_stored(str(old / core.CORE_WOTMOD), {"res/a.txt": b"1"},
                            meta={"id": CORE_META_ID, "version": "1", "name": "x", "description": "x"})
        ET.ElementTree(self.attachment_meta()).write(self.root / "meta.xml")
        with ZipFile(old / "wotgim_attachments.wotmod", "w") as archive:
            archive.write(self.root / "meta.xml", "meta.xml")
        (old / "other.wotmod").write_bytes(b"someone else's")
        locked = bytearray((old / "wotgim_attachments.wotmod").read_bytes())
        locked[6] |= 1  # The "encrypted" flag, in the file header and in the directory.
        locked[locked.index(b"PK\x01\x02") + 8] |= 1
        (old / "a_locked.wotmod").write_bytes(locked)
        foreign = ["a_locked.wotmod", "b_gbk.wotmod", "c_unknown.wotmod", "d_damaged.wotmod", "other.wotmod"]
        for name, encoding in (("b_gbk.wotmod", "gbk"), ("c_unknown.wotmod", "no-such-encoding")):
            with ZipFile(old / name, "w") as archive:
                archive.writestr("meta.xml", f'<?xml version="1.0" encoding="{encoding}"?><root><id>x</id></root>')
        with ZipFile(old / "d_damaged.wotmod", "w", ZIP_DEFLATED) as archive:
            archive.writestr("meta.xml", "<root>" + "x" * 500 + "</root>")
        damaged = bytearray((old / "d_damaged.wotmod").read_bytes())
        damaged[30 + len("meta.xml")] = 0xFF  # The first compressed byte: an invalid block type.
        (old / "d_damaged.wotmod").write_bytes(damaged)
        (self.mods / "d_damaged.wotmod").write_bytes(damaged)
        result = self.restore()
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(sorted(p.name for p in old.iterdir()), foreign)
        self.assertTrue((self.mods / "d_damaged.wotmod").is_file())
        self.assertIn(f"0.9/{core.CORE_WOTMOD}", result["removed_mods"])

    def test_restore_lists_what_it_left_on_an_updated_client(self):
        self.write_natives()
        self.updated_client()
        ours = self.game / spg.LOOSE_TDL_REL_PATH
        ours.parent.mkdir(parents=True)
        ours.write_bytes(b"rules")
        (self.game / spg.LOOSE_TDL_HASH).parent.mkdir(parents=True)
        (self.game / spg.LOOSE_TDL_HASH).write_bytes(sha256(b"rules").hexdigest().encode())
        result = self.restore()
        self.assertTrue(result["ok"], result["errors"])
        self.assertTrue(any("texture_detail_levels.xml remains" in note for note in result["notes"]), result["notes"])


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

    def test_foreign_files_without_a_saved_profile_are_notes(self):
        self.stock_world()
        self.write_natives(exe=STOCK)
        (self.win64 / "d3d11.dll").write_bytes(b"ReShade")
        result = self.restore()
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(self.names(), ["WorldOfTanks.exe", "d3d11.dll"])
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

    def test_settings_from_a_newer_version_do_not_block(self):
        self.configure(self.game)
        fake = self.fake_core()
        fake.ensure_unified_config.side_effect = ConfigVersionError("newer settings")
        self.assertEqual(uninstall_restore.main(self.app), 0)
        self.assertEqual(fake.restore_stock.call_args.args[:2], (str(self.game), {}))

    def test_damaged_config_still_restores_recorded_clients(self):
        self.write_natives()
        (self.data / uninstall_restore.APPLIED_CLIENTS_NAME).write_text(
            json.dumps({"clients": [str(self.game)]}), encoding="utf-8")
        fake = self.fake_core()
        for text in ("{half", '{"game_dir": 5}', '{"game_dir": "relative"}'):
            with self.subTest(text):
                fake.restore_stock.reset_mock()
                (self.data / "config.json").write_text(text, encoding="utf-8")
                self.assertEqual(uninstall_restore.main(self.app), 0)
                self.assertEqual(fake.restore_stock.call_args.args[:2], (str(self.game), {}))
        fake.ensure_unified_config.assert_not_called()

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

    def test_undo_copies_go_only_after_a_clean_restore(self):
        (self.win64 / "WorldOfTanks.exe").write_bytes(STOCK)
        state = self.game / ".shadow-port" / "1"
        state.mkdir(parents=True)
        undo = [state / "previous.zip", state / "WorldOfTanks.exe.bak"]
        for path in (*undo, state / "other.txt"):
            path.write_bytes(b"x")
        self.configure(self.game)
        fake = self.fake_core()
        fake.restore_stock.return_value = {"ok": False, "errors": ["busy"]}
        self.assertEqual(uninstall_restore.main(self.app), 1)
        self.assertTrue(all(path.is_file() for path in undo))
        fake.restore_stock.return_value = {"ok": True, "errors": []}
        self.assertEqual(uninstall_restore.main(self.app), 0)
        self.assertEqual([path.name for path in state.iterdir()], ["other.txt"])

    def test_shared_data_stays_for_the_other_edition(self):
        (self.win64 / "WorldOfTanks.exe").write_bytes(STOCK)
        self.configure(self.game)
        for name in ("gui_state.json", "cache_upscaled/a.png", "MOD/zz_tank.wotmod"):
            path = self.data / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"x")
        before = {path: path.read_bytes() for path in self.data.rglob("*") if path.is_file()}
        applied = self.data / uninstall_restore.APPLIED_CONFIG_NAME
        applied.write_text("{}", encoding="utf-8")
        fake = self.fake_core()
        fake.restore_stock.return_value = {"ok": False, "errors": ["busy"]}
        self.assertEqual(uninstall_restore.main(self.app), 1)
        self.assertTrue(applied.is_file())
        fake.restore_stock.return_value = {"ok": True, "errors": []}
        self.assertEqual(uninstall_restore.main(self.app), 0)
        after = {path: path.read_bytes() for path in self.data.rglob("*") if path.is_file()}
        self.assertEqual(after, before)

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
