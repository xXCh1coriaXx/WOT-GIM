import json
import os
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unified"))
import unified_core as core
import verify_mod
import verify_unified
import web_gui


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

    def test_texture_dimensions_refresh_when_archive_is_replaced(self):
        def write_archive(path, width):
            dds = bytearray(128)
            dds[:4] = b"DDS "
            struct.pack_into("<IIIIIII", dds, 4, 124, 0x81007, 4, width, 16, 0, 1)
            struct.pack_into("<II4s", dds, 76, 32, 4, b"DXT5")
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("texture.dds", dds)

        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir, "test.wotmod")
            replacement = path.with_suffix(".tmp")
            write_archive(path, 4)
            first = web_gui._archive_dds_dims(path)
            self.assertEqual(first, {"texture.dds": (4, 4)})
            self.assertIs(web_gui._archive_dds_dims(path), first)
            stamp = path.stat()
            write_archive(replacement, 8)
            os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            replacement.replace(path)
            self.assertEqual(web_gui._archive_dds_dims(path), {"texture.dds": (8, 4)})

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

    def test_duplicate_workspace_reports_existing_bound_port(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config = str(Path(temp_dir) / "config.json")
            server, port = web_gui.start_server(0, config)
            try:
                with self.assertRaises(web_gui.WorkspaceAlreadyOpen) as duplicate:
                    web_gui.start_server(0, config)
                self.assertEqual(duplicate.exception.port, port)
            finally:
                server.server_close()


if __name__ == "__main__":
    unittest.main()
