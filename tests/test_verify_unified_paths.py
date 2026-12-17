import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from unified import verify_unified
from textures.scripts.wot_common import CORE_META_ID, write_wotmod_stored


class VerifyOutputFolderTests(unittest.TestCase):
    def _verify(self, tmp, **kwargs):
        with mock.patch.object(verify_unified, "_read_preferences_tq", return_value=(True, 0, "ok")):
            return verify_unified.run_unified_verification(game_dir=tmp, **kwargs)

    def _core_detail(self, result):
        return next(c["detail"] for c in result["checks"] if c["name"] == "Graphics pack")

    def test_explicit_out_dir_is_used_as_given(self):
        with tempfile.TemporaryDirectory() as tmp:
            packages = os.path.join(tmp, "packages")
            result = self._verify(tmp, config={"game_dir": tmp, "tanks": [], "include_camos": False}, out_dir=packages)
            check = next(c for c in result["checks"] if c["name"] == "Graphics pack")
            self.assertEqual(check["repair"], "core_build")
            self.assertIn(packages, self._core_detail(result))
            self.assertNotIn(os.path.join(packages, "MOD"), self._core_detail(result))

    def test_default_out_dir_comes_from_config_storage_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            packages = os.path.join(tmp, "packages")
            cfg = {"game_dir": tmp, "tanks": [], "include_camos": False,
                   "paths": {"custom_folders": True, "out_dir": packages}}
            result = self._verify(tmp, config=cfg)
            self.assertIn(packages, self._core_detail(result))


class SyncStateTests(unittest.TestCase):
    def _state(self, tmp, install_core, tanks):
        out_dir = os.path.join(tmp, "out")
        mods_dir = os.path.join(tmp, "mods")
        os.makedirs(out_dir)
        os.makedirs(mods_dir)
        core = os.path.join(out_dir, verify_unified.CORE_WOTMOD)
        write_wotmod_stored(core, {"res/engine_config.xml": b"core"}, meta={"id": CORE_META_ID})
        if install_core:
            Path(mods_dir, verify_unified.CORE_WOTMOD).write_bytes(Path(core).read_bytes())
        client = {"valid": True, "version": "1", "mods_dir": mods_dir, "game_dir": tmp}
        cfg = {"game_dir": tmp, "include_camos": False, "tanks": tanks}
        with (
            mock.patch.object(verify_unified, "detect_client_paths", return_value=client),
            mock.patch.object(verify_unified, "core_archive_matches", return_value=True),
            mock.patch.object(verify_unified, "resolve_albedo_tank_specs", return_value={}),
        ):
            return verify_unified.get_unified_status(
                tmp, out_dir, cfg, prefs_path=os.path.join(tmp, "prefs.xml"), include_diagnostics=False)

    def test_other_pending_work_is_outdated_not_missing(self):
        tank = {"key": "t1", "vehicle_dir": "t1", "enabled": True}
        with tempfile.TemporaryDirectory() as tmp:
            status = self._state(tmp, install_core=True, tanks=[tank])
        self.assertTrue(status["sync_plan"]["total_actions"] > 0)
        self.assertEqual(status["sync_state"], "outdated")

    def test_core_not_installed_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            status = self._state(tmp, install_core=False, tanks=[])
        self.assertEqual(status["sync_state"], "missing")


if __name__ == "__main__":
    unittest.main()
