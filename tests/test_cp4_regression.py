"""Checkpoint 4 regression tests: audio ui-state persistence, silent repeated migration, fresh vs returning."""

import json
import tempfile
import unittest
from pathlib import Path

from tests._rust_host import RustHostServer
from unified.core.migrations import load_and_migrate_config


class TestCheckpoint4Regression(unittest.TestCase):
    def test_optional_sound_that_is_not_installed_is_not_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            cfg_path.write_text(json.dumps({"schema_version": 1, "game_dir": "", "tanks": []}), encoding="utf-8")
            with RustHostServer(cfg_path, data_dir=root, game_dir=root, extra_env={"LOCALAPPDATA": str(root)}) as srv:
                def sound(kind):
                    return srv.request("GET", f"/api/game-audio?kind={kind}")[:2]

                self.assertEqual(sound("ambience"), (204, b""))
                self.assertEqual(sound("click")[0], 404)
                self.assertEqual(sound("unknown")[0], 404)
                (root / "audio").mkdir()
                (root / "audio" / "garage_ambience.wav").write_bytes(b"RIFF")
                self.assertEqual(sound("ambience"), (200, b"RIFF"))

    def test_music_that_came_with_the_app_gives_way_to_the_players_own_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "app"
            (app / "audio").mkdir(parents=True)
            (app / "audio" / "garage_ambience.mp3").write_bytes(b"bundled")
            cfg_path = root / "config.json"
            cfg_path.write_text(json.dumps({"schema_version": 1, "game_dir": "", "tanks": []}), encoding="utf-8")
            env = {"LOCALAPPDATA": str(root), "WOT_GIM_APP_ROOT": str(app)}
            with RustHostServer(cfg_path, data_dir=root, game_dir=root, extra_env=env) as srv:
                def music():
                    return srv.request("GET", "/api/game-audio?kind=ambience")[:2]

                self.assertEqual(music(), (200, b"bundled"))
                (root / "audio").mkdir()
                (root / "audio" / "garage_ambience.wav").write_bytes(b"own")
                self.assertEqual(music(), (200, b"own"))

    def test_audio_ui_state_validation_and_persistence_without_touching_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "game"
            game.mkdir()
            cfg_path = root / "config.json"
            gui_path = root / "gui_state.json"
            original = {"schema_version": 1, "game_dir": str(game), "shadows": {}, "tanks": []}
            cfg_path.write_text(json.dumps(original), encoding="utf-8")
            env = {
                "WOT_GIM_DATA_DIR": str(root),
                "WOT_GAME_DIR": str(game),
                "WOT_GIM_GUI_STATE_PATH": str(gui_path),
            }
            gui_path.write_text(
                json.dumps({"audio": {"sfx": True, "notifications": True, "sfx_volume": 0.25, "notification_volume": 0.6}}),
                encoding="utf-8",
            )
            with RustHostServer(cfg_path, data_dir=root, game_dir=game, extra_env=env) as srv:
                self.assertEqual(srv.request("POST", "/api/ui-state", {"audio": {"ambience_volume": 2.5}}, auth=True)[0], 400)
                self.assertEqual(srv.request("POST", "/api/ui-state", {"audio": {"ambience": "yes"}}, auth=True)[0], 400)
                payload = {
                    "audio": {
                        "muted": False,
                        "ambience": True,
                        "ambience_volume": 0.15,
                    }
                }
                self.assertEqual(
                    srv.request(
                        "POST",
                        "/api/ui-state",
                        {"audio": {**payload["audio"], "sfx": True, "sfx_volume": 2.5, "notification_volume": 0.6}},
                        auth=True,
                    )[0],
                    200,
                )
                self.assertEqual(srv.request("GET", "/api/ui-state")[1]["audio"], payload["audio"])
                self.assertFalse(srv.request("GET", "/api/ui-state")[1]["release_seen"])
                self.assertEqual(srv.request("POST", "/api/ui-state", {"release_seen": "bad"}, auth=True)[0], 400)
                self.assertEqual(srv.request("POST", "/api/ui-state", {"release_seen": True}, auth=True)[0], 200)
                # Partial audio update must preserve omitted keys
                self.assertEqual(srv.request("POST", "/api/ui-state", {"audio": {"muted": True}}, auth=True)[0], 200)
                expected = dict(payload["audio"], muted=True)
                self.assertEqual(srv.request("GET", "/api/ui-state")[1]["audio"], expected)
                payload["audio"] = expected
            # Config.json untouched and audio persists across restart
            self.assertEqual(json.loads(cfg_path.read_text(encoding="utf-8")), original)
            with RustHostServer(cfg_path, data_dir=root, game_dir=game, extra_env=env) as srv2:
                self.assertTrue(srv2.request("GET", "/api/bootstrap")[1]["ui_state"]["release_seen"])
                self.assertEqual(srv2.request("GET", "/api/bootstrap")[1]["ui_state"]["audio"], payload["audio"])

    def test_declined_customization_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            cfg_path.write_text(json.dumps({"schema_version": 1, "game_dir": "", "tanks": []}), encoding="utf-8")
            env = {"WOT_GIM_GUI_STATE_PATH": str(root / "gui_state.json")}
            declined = ["att:12", "vehicles/italy/felice camo.dds"]
            with RustHostServer(cfg_path, data_dir=root, game_dir=root, extra_env=env) as srv:
                for bad in ("att:12", [12], [""], ["x" * 261], ["a\nb"]):
                    self.assertEqual(srv.request("POST", "/api/ui-state", {"declined_customization": bad}, auth=True)[0], 400)
                self.assertEqual(srv.request("POST", "/api/ui-state", {"declined_customization": declined}, auth=True)[0], 200)
                self.assertEqual(srv.request("GET", "/api/ui-state")[1]["declined_customization"], declined)
            with RustHostServer(cfg_path, data_dir=root, game_dir=root, extra_env=env) as srv:
                self.assertEqual(srv.request("GET", "/api/bootstrap")[1]["ui_state"]["declined_customization"], declined)

    def test_silent_migration_is_idempotent_across_two_upgrades(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            legacy_v0 = {
                "game_dir": str(root / "game"),
                "profile": "enthusiast",
                "tanks": [{"key": "e_100", "nation": "germany", "vehicle_dir": "G56_E-100", "enabled": True, "am_scale": 4}],
                "shadows": {"dynamic_shadows": True, "universal_atlas": True, "ssr_v2": True},
                "use_npu": True,
                "compute_mode": "npu+cpu",
            }
            cfg_path.write_text(json.dumps(legacy_v0, indent=2), encoding="utf-8")

            first = load_and_migrate_config(str(cfg_path))
            self.assertEqual(first["schema_version"], 1)
            self.assertEqual(first["compute_mode"], "cpu")
            self.assertTrue(first["shadows"]["screen_space_reflections"])
            self.assertEqual(first["tanks"][0]["am_scale"], 4)
            self.assertNotIn("automation", first)  # Never injects unwanted automation mode on upgrade
            backup = cfg_path.with_name("config.v0.bak.json")
            self.assertTrue(backup.is_file())
            after_first_text = cfg_path.read_text(encoding="utf-8")

            # Repeat migration a second time -> strictly identical, no second backup overwrite, no forced Apply
            second = load_and_migrate_config(str(cfg_path))
            self.assertEqual(first, second)
            self.assertEqual(cfg_path.read_text(encoding="utf-8"), after_first_text)


if __name__ == "__main__":
    unittest.main()
