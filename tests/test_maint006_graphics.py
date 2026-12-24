"""MAINT-006 graphics/texture regressions."""
import configparser
import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shadows.proxy_config import CPU_OPT_INI_KEYS, RETIRED_INI_KEYS
from textures.scripts import setup_models, wot_discovery, wot_lock

ROOT = Path(__file__).resolve().parents[1]


class CpuOptIniKeyTests(unittest.TestCase):
    def test_every_shipped_key_is_recognised(self):
        parser = configparser.ConfigParser()
        parser.read(ROOT / "shadows" / "cpu_opt" / "wot_cpu_opt.ini", encoding="utf-8")
        keys = {key for section in parser.sections() for key in parser[section]}
        self.assertEqual(keys - CPU_OPT_INI_KEYS - set(RETIRED_INI_KEYS), set())


class WorkDirSweepTests(unittest.TestCase):
    def test_sweeps_only_our_private_work_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            for name in (".gim-work-abc123", "tmpabc123", "other"):
                (out / name).mkdir()
                (out / name / "leftover.dds").write_bytes(b"x")
            (out / ".gim-work-file").write_bytes(b"x")
            wot_lock.remove_stale_build_temp_files(tmp)
            self.assertEqual(sorted(p.name for p in out.iterdir()), [".gim-work-file", "other", "tmpabc123"])

    def test_builders_use_the_private_prefix(self):
        for name in ("tank_packer.py", "camo_packer.py", "attachment_textures.py", "build_mod.py"):
            text = (ROOT / "textures" / "scripts" / name).read_text("utf-8")
            calls = [line for line in text.splitlines()
                     if "TemporaryDirectory(dir=" in line and "dir=old.parent" not in line]  # that one is in the PNG cache
            self.assertEqual(calls, [], name)


class CamoOverrideSignatureTests(unittest.TestCase):
    def setUp(self):
        self.spec = wot_discovery.CamoTexture(**{
            field: {"entry": "vehicles/camouflage/summer.dds", "texture_type": "AM", "cache_key": "k",
                    "target_width": 2048, "target_height": 2048, "encoding": "BC1"}.get(field, "")
            for field in wot_discovery.CamoTexture.__dataclass_fields__})

    def test_only_an_existing_override_changes_the_signature(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty = wot_discovery.camo_source_signatures([self.spec], src_textures_dir=tmp)
            missing = wot_discovery.camo_source_signatures([self.spec], src_textures_dir=str(Path(tmp, "no")))
            self.assertEqual(empty, missing)
            self.assertTrue(empty[self.spec.entry].endswith(":r%s" % wot_discovery.CAMO_RECIPE_VERSION))
            Path(tmp, "summer.png").write_bytes(b"one")
            first = wot_discovery.camo_source_signatures([self.spec], src_textures_dir=tmp)
            self.assertEqual(first[self.spec.entry],
                             f"{empty[self.spec.entry]}:o.png-{hashlib.sha256(b'one').hexdigest()}")
            Path(tmp, "summer.png").write_bytes(b"two")
            self.assertNotEqual(first, wot_discovery.camo_source_signatures([self.spec], src_textures_dir=tmp))


class _Response(io.BytesIO):
    status = 200


class ModelPinTests(unittest.TestCase):
    def test_hash_mismatch_is_refused_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(setup_models.urllib.request, "urlopen", lambda *a, **k: _Response(b"tampered")), \
                mock.patch.object(setup_models, "build_srvgg_onnx") as build:
            keep = Path(tmp, "keep.onnx")
            keep.write_bytes(b"keep")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                setup_models.install_onnx_models(tmp, models=[setup_models.SRVGG_MODEL_NAME])
            build.assert_not_called()
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["keep.onnx"])

    def test_srvgg_source_is_an_immutable_revision(self):
        self.assertRegex(setup_models.SRVGG_URL, r"/[0-9a-f]{40}/models/$")


if __name__ == "__main__":
    unittest.main()
