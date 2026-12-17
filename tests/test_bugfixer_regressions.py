"""Targeted regression tests for replay_lab, garage_sync, shadows, and installer."""

import json
import struct
import tempfile
import unittest
import unittest.mock
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

from unified.replay_lab import store as replay_store
from unified.garage_sync.py27_pyc import PY27_MAGIC, build_py27_exec_pyc, check_py27_source_syntax
from unified.garage_sync.reader import load_garage_snapshot
from shadows.profile_transaction import ProfileTransaction


class TestReplayLabStore(unittest.TestCase):
    def test_parse_wotreplay_metadata_valid_and_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.wotreplay"
            bad.write_bytes(b"not-a-replay")
            self.assertFalse(replay_store.parse_wotreplay_metadata(str(bad))["valid"])

            payload = json.dumps({"mapName": "01_karelia", "playerVehicle": "germany:E50_Ausf_M"}).encode("utf-8")
            good = Path(tmp) / "good.wotreplay"
            good.write_bytes(struct.pack("<III", replay_store.WOTREPLAY_MAGIC, 1, len(payload)) + payload)
            parsed = replay_store.parse_wotreplay_metadata(str(good))
            self.assertTrue(parsed["valid"])
            self.assertEqual(parsed["map_name"], "01_karelia")
            self.assertEqual(parsed["vehicle"], "germany:E50_Ausf_M")

    def test_launch_replay_rejects_non_wotreplay(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = Path(tmp)
            (client / "WorldOfTanks.exe").write_bytes(b"MZ")
            bad_replay = client / "not_a_replay.txt"
            bad_replay.write_text("hi", encoding="utf-8")
            with self.assertRaises(ValueError):
                replay_store.launch_replay(str(client), str(bad_replay))


class TestGarageSync(unittest.TestCase):
    def test_py27_syntax_guard_and_pyc_header(self):
        with self.assertRaises(ValueError):
            check_py27_source_syntax("x = f'{1 + 1}'\n")
        with self.assertRaises(ValueError):
            check_py27_source_syntax("x: int = 1\n")
        pyc = build_py27_exec_pyc("x = 1\n", timestamp=42)
        self.assertTrue(pyc.startswith(PY27_MAGIC + struct.pack("<I", 42)))

    def test_load_garage_snapshot_handles_missing_and_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.json"
            self.assertIsNone(load_garage_snapshot(str(missing)))
            bad = Path(tmp) / "bad.json"
            bad.write_text("{not json", encoding="utf-8")
            self.assertIsNone(load_garage_snapshot(str(bad)))

    def test_match_garage_snapshot_handles_non_numeric_tier_and_style_id(self):
        from unittest.mock import patch
        from unified.garage_sync.reader import match_garage_snapshot

        with tempfile.TemporaryDirectory() as tmp:
            snap = Path(tmp) / "snap.json"
            snap.write_text(json.dumps({
                "version": 1,
                "vehicles": [{
                    "vehicle_dir": "R01_MS_1",
                    "display_name": "MS-1",
                    "tier": "X",
                    "styles": [{"id": "bad", "name": "Test"}],
                    "camos": [],
                    "attachments": [],
                }],
            }), encoding="utf-8")
            with patch("unified.garage_sync.reader._camo_lookup", return_value={}), \
                 patch("unified.garage_sync.reader.resolve_attachment_assets", return_value={}):
                res = match_garage_snapshot(tmp, str(snap))
            self.assertTrue(res["available"])
            self.assertEqual(res["vehicles"]["R01_MS_1"]["tier"], 0)
            self.assertEqual(res["vehicles"]["R01_MS_1"]["styles"][0]["id"], 0)

    def test_resolve_models_normalizes_leading_slashes(self):
        from unified.garage_sync.attachments import _resolve_models

        index = {}
        # Leading slash/backslash should not cause a miss when checking index
        records, blocked = _resolve_models(index, ["\\vehicles\\test_am.dds"])
        self.assertEqual(records, [])
        self.assertTrue(blocked)


class TestShadowsProfileTransaction(unittest.TestCase):
    def test_profile_transaction_rejects_escaping_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = Path(tmp)
            with self.assertRaises(ValueError):
                ProfileTransaction(client, {Path("../escape.txt")})

    def test_first_apply_works_without_a_snapshot_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = Path(tmp).resolve()
            managed = Path("win64/new.ini")
            (client / "win64").mkdir()
            transaction = ProfileTransaction(client, {managed})
            self.assertEqual(transaction.apply({managed: b"data"}), [managed])
            self.assertEqual((client / managed).read_bytes(), b"data")
            self.assertEqual(transaction.read_previous(), {managed: None})


class TestTerrainBlendingPackage(unittest.TestCase):
    def setUp(self):
        import io
        import zipfile
        from textures.scripts.packed_xml import serialize_packed_xml, parse_packed_xml
        from textures.scripts import wot_common

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.client = Path(tmp.name)
        node = wot_common.BWNode("terrain2.xml", wot_common.TYPE_SECTION)
        node.children.append(wot_common.BWNode("blendGlobalThreshold", wot_common.TYPE_FLOAT, 0.5))
        raw = wot_common.encode_packed_xml(node)
        self.assertEqual(serialize_packed_xml(*parse_packed_xml(raw)), raw)
        packages = self.client / "res/packages"
        packages.mkdir(parents=True)
        with zipfile.ZipFile(packages / "misc.pkg", "w") as zf:
            zf.writestr("system/data/terrain2.xml", raw)
        self.zipfile, self.io = zipfile, io

    def _build(self):
        from shadows import patch_xml_optimizations as visuals

        out = self.client / "visual.wotmod"
        with unittest.mock.patch.object(visuals, "check_client"):
            visuals.build_visual_xml_wotmod(self.client, out)
        return visuals, out.read_bytes()

    def test_package_holds_only_the_terrain_setting(self):
        visuals, contents = self._build()
        with self.zipfile.ZipFile(self.io.BytesIO(contents)) as zf:
            self.assertEqual(zf.namelist(), ["res/system/data/terrain2.xml"])
        self.assertEqual(visuals.verify_visual_wotmod_bytes(self.client, contents),
                         {"valid": True, "up_to_date": True})

    def test_package_with_the_old_texture_rules_is_recognized_as_outdated(self):
        visuals, contents = self._build()
        buf = self.io.BytesIO(contents)
        with self.zipfile.ZipFile(buf, "a") as zf:
            zf.writestr("res/system/data/texture_detail_levels.xml", b"old rules")
        self.assertEqual(visuals.verify_visual_wotmod_bytes(self.client, buf.getvalue()),
                         {"valid": True, "up_to_date": False})


class VerifyCamoDeadlockGuardTests(unittest.TestCase):
    def test_check_camos_preimports_before_pool_and_detaches_texconv_stdin(self):
        import inspect
        from textures.scripts import verify_mod

        pool_src = inspect.getsource(verify_mod._check_camos_wotmod)
        dds_src = inspect.getsource(verify_mod._check_camo_dds)
        self.assertLess(pool_src.index("import numpy"), pool_src.index("with ThreadPoolExecutor"))
        self.assertLess(pool_src.index("from PIL import Image"), pool_src.index("with ThreadPoolExecutor"))
        self.assertIn("stdin=subprocess.DEVNULL", dds_src)
        self.assertIn("timeout=30", dds_src)

    def test_worker_stdin_watcher_does_not_deadlock_numpy_and_handles_cancel(self):
        import subprocess
        import sys

        code = (
            "import threading; from unified import worker; "
            "ev = threading.Event(); worker._install_cancellation(ev); "
            "import numpy; print('NP_OK', flush=True); "
            "assert ev.wait(timeout=4), 'cancel not received'; print('CANCEL_OK', flush=True)"
        )
        p = subprocess.Popen(
            [sys.executable, "-u", "-c", code],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            line1 = p.stdout.readline().strip()
            self.assertEqual(line1, "NP_OK")
            p.stdin.write('{"cmd":"cancel"}\n')
            p.stdin.flush()
            line2 = p.stdout.readline().strip()
            self.assertEqual(line2, "CANCEL_OK")
            self.assertEqual(p.wait(timeout=5), 0)
        finally:
            if p.poll() is None:
                p.kill()
            for pipe in (p.stdin, p.stdout, p.stderr):
                if pipe is not None:
                    pipe.close()


if __name__ == "__main__":
    unittest.main()
