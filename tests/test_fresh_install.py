"""A new install must start from neutral defaults plus what it detects on that PC, never the developer's setup."""

import json
import contextlib
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

from textures.scripts import hw_compute  # noqa: E402
from textures.scripts import wot_discovery  # noqa: E402
from textures.scripts import wot_locate  # noqa: E402

GIB = 1 << 30


def _make_client(root):
    os.makedirs(root, exist_ok=True)
    for name in ("WorldOfTanks.exe", "version.xml", "paths.xml"):
        with open(os.path.join(root, name), "w", encoding="utf-8") as fh:
            fh.write("x")
    return root


class DefaultConfigTests(unittest.TestCase):
    def test_defaults_are_machine_neutral(self):
        cfg = wot_discovery.default_config()
        self.assertEqual(cfg["tanks"], [])
        self.assertEqual(cfg["profile"], "stock")
        self.assertEqual(cfg["compute_mode"], "auto")
        self.assertEqual(cfg["game_dir"], wot_locate.FALLBACK_GAME_DIR)
        dumped = json.dumps(cfg).lower()
        for personal in ("world_of_tanks_eu_(2)", "admin", "cruiser", "felice", "e50"):
            self.assertNotIn(personal, dumped)

    def test_vram_profile_thresholds(self):
        cases = [(None, "stock"), (0, "stock"), (4 * GIB, "stock"), (int(7.9 * GIB), "midrange"),
                 (12 * GIB, "midrange"), (16_977_985_536, "enthusiast"), (24 * GIB, "enthusiast")]
        for vram, expected in cases:
            self.assertEqual(wot_discovery.vram_streaming_profile(vram), expected, vram)

    def test_first_run_uses_detected_game_dir_and_vram(self):
        with mock.patch.object(wot_locate, "default_game_dir", return_value=r"D:\WoT"), \
                mock.patch.object(hw_compute, "detect_dedicated_vram_bytes", return_value=8 * GIB):
            cfg = wot_discovery.first_run_config()
        self.assertEqual(cfg["game_dir"], r"D:\WoT")
        self.assertEqual(cfg["profile"], "midrange")
        self.assertEqual(cfg["tanks"], [])
        self.assertEqual(wot_discovery.selected_camo_paths(cfg), set())

    def test_older_config_without_camo_list_keeps_preset_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"game_dir": r"C:\Mine", "tanks": []}, fh)
            cfg = wot_discovery.load_config(path)
        self.assertNotIn("camo_textures", cfg)
        self.assertEqual(wot_discovery.selected_camo_paths(cfg), set(wot_discovery._CAMO_PRESETS))
        self.assertGreater(len(wot_discovery._CAMO_PRESETS), 0)

    def test_missing_config_file_is_created_from_first_run_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            with mock.patch.object(wot_locate, "default_game_dir", return_value=r"E:\Games\WoT"), \
                    mock.patch.object(hw_compute, "detect_dedicated_vram_bytes", return_value=None):
                cfg = wot_discovery.load_config(path)
            with open(path, encoding="utf-8") as fh:
                saved = json.load(fh)
        self.assertEqual(saved, cfg)
        self.assertEqual((cfg["game_dir"], cfg["profile"], cfg["tanks"]), (r"E:\Games\WoT", "stock", []))

    def test_existing_config_is_kept_and_not_redetected(self):
        mine = {"game_dir": r"C:\Mine", "profile": "enthusiast", "compute_mode": "gpu+npu",
                "tanks": [{"key": "x", "nation": "ussr", "vehicle_dir": "R1"}]}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(mine, fh)
            with mock.patch.object(wot_locate, "default_game_dir") as find_dir, \
                    mock.patch.object(hw_compute, "detect_dedicated_vram_bytes") as find_vram:
                cfg = wot_discovery.load_config(path)
        find_dir.assert_not_called()
        find_vram.assert_not_called()
        for key, value in {**mine, "compute_mode": "auto"}.items():
            self.assertEqual(cfg[key], value)
        self.assertEqual(cfg["anm_model"], "4x-Normal-RG0-DXT5nm")  # missing keys still filled in


class UninstallRestoreTests(unittest.TestCase):
    def test_only_the_installed_configuration_can_select_the_restore_target(self):
        from unified.uninstall_restore import main

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data, game, output = root / "data", root / "game", root / "packages"
            data.mkdir()
            game.mkdir()
            (root / "install.json").write_text(json.dumps({"data_dir": str(data)}), encoding="utf-8-sig")
            config = data / "config.json"
            core = types.SimpleNamespace(
                app_paths=types.SimpleNamespace(resolve_storage_paths=lambda cfg: {"out_dir": str(output)}),
                ensure_unified_config=mock.Mock(),
                mutation_lock=mock.Mock(side_effect=lambda *args: contextlib.nullcontext()),
                restore_stock=mock.Mock(return_value={"errors": [], "ok": True}),
            )
            with mock.patch.dict(sys.modules, {"unified.unified_core": core}), \
                    mock.patch.dict(os.environ, {"WOT_GAME_DIR": str(root), "WOT_GIM_DATA_DIR": str(root)}):
                config.write_text("{}", encoding="utf-8")
                self.assertEqual(main(root), 0)
                core.restore_stock.assert_not_called()
                config.write_text(json.dumps({"game_dir": str(game)}), encoding="utf-8")
                self.assertEqual(main(root), 0)
                self.assertEqual(os.environ["WOT_GIM_DATA_DIR"], str(data))
            core.ensure_unified_config.assert_called_once_with(str(config))
            core.mutation_lock.assert_called_once_with(str(game), str(output))
            core.restore_stock.assert_called_once_with(str(game), core.ensure_unified_config.return_value, out_dir=str(output))


class InstallerSettingsTests(unittest.TestCase):
    """Both faults made every uninstall stop, and neither shows when running from source."""

    def test_installed_python_finds_the_app_scripts(self):
        text = Path(REPO_ROOT, "installer", "build_installer.py").read_text(encoding="utf-8")
        self.assertIn('"..\\nimport site\\n"', text)

    def test_uninstaller_can_follow_a_moved_game_folder(self):
        script = Path(REPO_ROOT, "installer", "wot-gim.iss").read_text(encoding="utf-8")
        self.assertIn("RedirectionGuard=no", script)
        self.assertIn("PrivilegesRequired=lowest", script)

    def test_uninstaller_scopes_running_host_check_to_app_dir(self):
        script = Path(REPO_ROOT, "installer", "wot-gim.iss").read_text(encoding="utf-8")
        self.assertIn(r"{app}\wot-gim.exe", script)
        self.assertNotIn("is_process_running(''wot-gim.exe'')", script)


class LocateGameDirTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name

    def test_is_game_dir_requires_client_files(self):
        self.assertFalse(wot_locate.is_game_dir(""))
        self.assertFalse(wot_locate.is_game_dir(self.root))
        self.assertTrue(wot_locate.is_game_dir(_make_client(os.path.join(self.root, "wot"))))

    def test_find_game_dirs_validates_and_dedupes_registry_first(self):
        good = _make_client(os.path.join(self.root, "A"))
        other = _make_client(os.path.join(self.root, "B"))
        missing = os.path.join(self.root, "gone")
        with mock.patch.object(wot_locate, "_registry_install_locations",
                               return_value=[f'"{good}"', missing, good.upper() + os.sep]), \
                mock.patch.object(wot_locate.glob, "glob", return_value=[other, good]):
            self.assertEqual(wot_locate.find_game_dirs(), [good, other])
            with open(os.path.join(good, "version.xml"), "w", encoding="utf-8") as file:
                file.write("<version.xml><version> v.9.9.9.9 Common Test #1 </version></version.xml>")
            self.assertEqual(wot_locate.find_game_dirs(), [other, good])

    def test_default_game_dir_order(self):
        good = _make_client(os.path.join(self.root, "A"))
        with mock.patch.dict(os.environ, {"WOT_GAME_DIR": r"Z:\Env"}):
            self.assertEqual(wot_locate.default_game_dir(), r"Z:\Env")
        with mock.patch.dict(os.environ), mock.patch.object(wot_locate, "find_game_dir", return_value=good):
            os.environ.pop("WOT_GAME_DIR", None)
            self.assertEqual(wot_locate.default_game_dir(), good)
        with mock.patch.dict(os.environ), mock.patch.object(wot_locate, "find_game_dir", return_value=""):
            os.environ.pop("WOT_GAME_DIR", None)
            self.assertEqual(wot_locate.default_game_dir(), wot_locate.FALLBACK_GAME_DIR)

    @unittest.skipUnless(sys.platform == "win32", "registry lookup is Windows-only")
    def test_registry_reads_only_world_of_tanks_entries(self):
        entries = {
            "WGC.EU": {"DisplayName": "World of Tanks EU", "InstallLocation": r"C:\Games\World_of_Tanks_EU"},
            "Steam App 1407200": {"DisplayName": "World of Tanks", "InstallLocation": r"D:\Steam\WoT"},
            "Other": {"DisplayName": "Some Game", "InstallLocation": r"C:\Other"},
            "NoLocation": {"DisplayName": "World of Tanks NA"},
        }

        class _Key:
            def __init__(self, data):
                self.data = data

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        fake = types.SimpleNamespace(HKEY_CURRENT_USER="HKCU", HKEY_LOCAL_MACHINE="HKLM", KEY_READ=1,
                                     KEY_WOW64_64KEY=2, KEY_WOW64_32KEY=4)

        def open_key(parent, name, reserved=0, access=1):
            if parent == "HKCU":
                return _Key(entries)
            if parent == "HKLM":
                raise OSError("no access")
            return _Key(parent.data[name])

        def enum_key(key, index):
            names = list(key.data)
            if index >= len(names):
                raise OSError("done")
            return names[index]

        def query(key, name):
            if name not in key.data:
                raise OSError(name)
            return key.data[name], 1

        fake.OpenKey, fake.EnumKey, fake.QueryValueEx = open_key, enum_key, query
        with mock.patch.dict(sys.modules, {"winreg": fake}):
            self.assertEqual(wot_locate._registry_install_locations(),
                             [r"C:\Games\World_of_Tanks_EU", r"D:\Steam\WoT"])


class ToolDefaultsTests(unittest.TestCase):
    def test_shadow_tools_use_detected_client(self):
        from shadows import build as shadows_build  # noqa: PLC0415

        with mock.patch.dict(os.environ, {"WOT_GAME_DIR": r"Q:\Client"}):
            self.assertEqual(str(shadows_build._detected_client()), r"Q:\Client")

    def test_vram_probe_returns_bytes_or_none(self):
        vram = hw_compute.detect_dedicated_vram_bytes()
        self.assertTrue(vram is None or (isinstance(vram, int) and vram >= 0))


if __name__ == "__main__":
    unittest.main()
