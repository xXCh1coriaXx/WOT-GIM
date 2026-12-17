import tempfile
import unittest
from pathlib import Path
from unittest import mock

from unified import unified_core as core
from textures.scripts import verify_mod
from unified import verify_unified


class StatusEfficiencyTests(unittest.TestCase):
    def test_dashboard_status_skips_git_and_device_probes(self):
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            mock.patch.object(verify_unified, "get_git_info") as git,
            mock.patch.object(verify_unified.hw_compute, "detect_compute_devices") as compute,
        ):
            status = verify_unified.get_unified_status(temp_dir, temp_dir, {}, include_diagnostics=False)
        git.assert_not_called()
        compute.assert_not_called()
        self.assertIn("sync_plan", status)
        self.assertNotIn("git", status)
        self.assertNotIn("compute", status)

    def test_dashboard_lists_built_and_installed_wotmods_for_the_active_client(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            game, output = root / "game", root / "build"
            active = game / "mods" / "active"
            old = game / "mods" / "old"
            packages = game / "res" / "packages"
            for directory in (active, old, packages, output):
                directory.mkdir(parents=True)
            (game / "paths.xml").write_text(
                '<root><Path mask="*.wotmod">mods/active</Path></root>', encoding="utf-8"
            )
            (packages / "client.pkg").touch()
            (output / "local.WOTMOD").write_bytes(b"built")
            (output / "shared.wotmod").write_bytes(b"local")
            (output / "archive.wotmod.tmp").touch()
            (output / "directory.wotmod").mkdir()
            (active / "shared.wotmod").write_bytes(b"installed")
            (active / "third-party.wotmod").touch()
            (old / "old.wotmod").touch()

            status = verify_unified.get_unified_status(str(game), str(output), {}, include_diagnostics=False)
            self.assertEqual(status["wotmod_files"], {
                "output": {"local.WOTMOD": 5, "shared.wotmod": 5},
                "installed": {"shared.wotmod": 9, "third-party.wotmod": 0},
            })
            self.assertEqual(status["replay_studio"]["wotmod"], core.REPLAY_STUDIO_WOTMOD)
            self.assertEqual(status["attachments"]["wotmod"], core.ATTACHMENT_WOTMOD)

    def test_precache_log_reuses_stamp_and_tracks_replacement_and_append(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            log = Path(temp_dir) / "game.log"
            log.write_text("StreamedTexturePrecache enabled = 0\n", encoding="utf-8")
            before = verify_mod._last_precache_line.cache_info()
            self.assertTrue(verify_mod._check_game_log_precache(temp_dir)["enabled_zero"])
            self.assertTrue(verify_mod._check_game_log_precache(temp_dir)["enabled_zero"])
            self.assertEqual(verify_mod._last_precache_line.cache_info().hits, before.hits + 1)

            with log.open("a", encoding="utf-8") as stream:
                stream.write("StreamedTexturePrecache enabled=1\n")
            self.assertFalse(verify_mod._check_game_log_precache(temp_dir)["enabled_zero"])
            replacement = log.with_name("new.log")
            replacement.write_text("Empty of precache markers.\n", encoding="utf-8")
            replacement.replace(log)
            self.assertIsNone(verify_mod._check_game_log_precache(temp_dir)["enabled_zero"])

    def test_changed_client_metadata_invalidates_accepted_target(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            metadata = Path(temp_dir) / "version.xml"
            metadata.write_text("build one", encoding="utf-8")
            target = core.ClientDeploymentTarget.capture(temp_dir)
            target.require_current()
            metadata.write_text("build number two", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "client changed"):
                target.require_current()


if __name__ == "__main__":
    unittest.main()
