import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unified"))
import unified_core as core
import verify_mod
import web_gui


class StatusEfficiencyTests(unittest.TestCase):
    def test_map_statuses_share_package_scan_and_zip_collision_index(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            game, out = root / "client", root / "MOD"
            mods = game / "mods" / "2.4.2.0"
            packages = game / "res" / "packages"
            mods.mkdir(parents=True)
            packages.mkdir(parents=True)
            out.mkdir()
            (packages / "base.pkg").touch()
            maps = [{"key": key, "map_id": key, "name": key, "wotmod": f"{key}_albedo.wotmod",
                     "textures": ["res/texture.dds"]} for key in ("first", "second")]
            for spec in maps:
                (out / spec["wotmod"]).touch()

            merged = mods / core.MAPS_ALBEDO_WOTMOD
            external = mods / "external.wotmod"
            for path, resource in ((merged, "res/texture.dds"), (external, "res/other.dds")):
                with zipfile.ZipFile(path, "w") as archive:
                    archive.writestr(resource, b"sample")
            state = {core._map_key(str(game)): {
                "merged_path": core._map_key(str(merged)),
                "merged_sha256": core.sha256_file(str(merged)),
                "maps": {spec["key"]: {"desired": True} for spec in maps},
            }}
            (out / "maps_install_state.json").write_text(json.dumps(state), encoding="utf-8")

            with (
                mock.patch.object(core, "_packages_signature", wraps=core._packages_signature) as scan,
                mock.patch.object(core.zipfile, "ZipFile", wraps=zipfile.ZipFile) as open_zip,
                mock.patch.object(core, "_validate_map_build_cached", return_value=(True, "valid")),
                mock.patch.object(core, "read_map_manifest", return_value={"scale": 2, "sources": {"res/texture.dds": {}}}),
            ):
                status = core.map_package_statuses(str(game), str(out), maps)
                self.assertEqual(scan.call_count, 1)
                self.assertEqual(open_zip.call_count, 2)
            self.assertTrue(all(result["ok"] and result["installed"] for result in status.values()))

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
