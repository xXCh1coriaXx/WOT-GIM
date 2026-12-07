import os
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'textures' / 'scripts'))
import build_mod as b
import wot_common


class TextureIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.pkgdir = self.root / 'res' / 'packages'
        self.pkgdir.mkdir(parents=True)
        self.out = self.root / 'out'
        self.out.mkdir()
        self.spec = {'nation': 'british', 'vehicle_dir': 'GB01_Test', 'wotmod': 'test.wotmod',
                     'textures': [('hull_AM', 'source.pkg', 8, 8, 16, 16, 'DXT1', 'AM')]}
        self.write_source(b'initial')

    def write_source(self, data):
        with zipfile.ZipFile(self.pkgdir / 'source.pkg', 'w') as archive:
            archive.writestr('vehicles/british/GB01_Test/hull_AM_hd.dds', data)

    def test_source_and_model_change_recipe_and_cache(self):
        args = (str(self.root), self.spec, 'am', 'anm')
        recipe = b.tank_recipe_digest(*args, src_textures_dir=None)
        cache_args = (str(self.root), 'british', 'GB01_Test', 'hull_AM', 'source.pkg', 'am', 16, 16)
        first = b.tank_cache_path(*cache_args, cache_dir=str(self.out))
        Path(first).touch()
        self.assertNotEqual(recipe, b.tank_recipe_digest(str(self.root), self.spec, 'new', 'anm', None))
        self.write_source(b'changed')
        self.assertNotEqual(recipe, b.tank_recipe_digest(*args, src_textures_dir=None))
        self.assertNotEqual(first, b.tank_cache_path(*cache_args, cache_dir=str(self.out)))
        self.assertIsNone(b.find_tank_cache_path(*cache_args, cached_names={Path(first).name}, cache_dir=str(self.out)))

    def test_lanczos_cache_is_not_saved_under_ai_model(self):
        kwargs = dict(rel_base_no_ext='hull_AM', pkg_name='source.pkg', nation='british',
                      vehicle_dir='GB01_Test', target_w=16, target_h=16, tex_type='AM',
                      cache_dir=str(self.out), game_dir=str(self.root), pkg_zips={},
                      texconv_path='', esr_path='', use_ai=True, rebuild_cache=False,
                      work_dir=str(self.root), src_textures_dir=None, am_model='model')
        with mock.patch.object(b, 'ov_upscaler', None), \
             mock.patch.object(b, '_extract_pkg_dds_as_rgba', return_value=Image.new('RGBA', (8,8), (1,2,3,255))):
            b.get_source_rgba(**kwargs)
        lanczos = b.tank_cache_path(str(self.root), 'british', 'GB01_Test', 'hull_AM', 'source.pkg', 'lanczos', 16, 16, str(self.out))
        ai = b.tank_cache_path(str(self.root), 'british', 'GB01_Test', 'hull_AM', 'source.pkg', 'model', 16, 16, str(self.out))
        self.assertTrue(os.path.isfile(lanczos))
        self.assertFalse(os.path.exists(ai))

    def test_cancel_during_encoding_preserves_previous_archive(self):
        target = self.out / 'test.wotmod'
        target.write_bytes(b'previous')
        cancel = threading.Event()
        def encode(*args, **kwargs):
            cancel.set()
            return bytes(sum(wot_common.calc_dxt_mip_size(max(1,16 >> i), max(1,16 >> i), 'DXT1') for i in range(5)))
        with mock.patch.object(b, 'get_source_rgba', return_value=Image.new('RGBA', (16,16))), \
             mock.patch.object(b, '_texconv_encode', side_effect=encode):
            with self.assertRaises(b.BuildCancelled):
                b.build_texture_wotmod('test', game_dir=str(self.root), out_dir=str(self.out),
                                       cache_dir=str(self.out), tank_spec=self.spec, cancel_event=cancel,
                                       src_textures_dir=None)
        self.assertEqual(target.read_bytes(), b'previous')

    def test_successful_tank_has_recipe_and_stored_members(self):
        def encode(*args, **kwargs):
            return bytes(sum(wot_common.calc_dxt_mip_size(max(1,16 >> i), max(1,16 >> i), 'DXT1') for i in range(5)))
        with mock.patch.object(b, 'get_source_rgba', return_value=Image.new('RGBA', (16,16))), \
             mock.patch.object(b, '_texconv_encode', side_effect=encode):
            result = b.build_texture_wotmod('test', game_dir=str(self.root), out_dir=str(self.out),
                                            cache_dir=str(self.out), tank_spec=self.spec, src_textures_dir=None)
        recipe = b.tank_recipe_digest(str(self.root), self.spec, b.DEFAULT_AM_MODEL, b.DEFAULT_ANM_MODEL, None)
        with zipfile.ZipFile(result) as archive:
            self.assertIn(f'[recipe:{recipe}]', archive.read('meta.xml').decode())
            self.assertTrue(all(info.compress_type == zipfile.ZIP_STORED for info in archive.infolist()))
            self.assertIsNone(archive.testzip())

    def test_cancelled_sync_preserves_existing_destination(self):
        source = self.root / 'new.wotmod'
        source.write_bytes(b'new')
        dest = self.out / 'test.wotmod'
        dest.write_bytes(b'old')
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(b.BuildCancelled):
            b._sync_wotmod(str(source), dest.name, str(self.root), False, str(self.out), cancel)
        self.assertEqual(dest.read_bytes(), b'old')

    def test_npu_disabled_is_removed_from_dispatch_mode(self):
        self.assertEqual(b.effective_texture_compute_mode('gpu+npu', False), 'gpu')
        self.assertEqual(b.effective_texture_compute_mode('auto', False), 'auto-no-npu')

    def test_uniform_color_is_not_mistaken_for_nonflat_input(self):
        from PIL import Image as PILImage
        def run(cmd, **kwargs):
            src = cmd[cmd.index('-i') + 1]
            dst = cmd[cmd.index('-o') + 1]
            with PILImage.open(src) as image:
                image.convert('RGB').save(dst)
            return mock.Mock(returncode=0)
        with mock.patch.object(b, 'run_subprocess_ecore', side_effect=run):
            result = b._run_realesrgan_rgb(Image.new('RGB', (4,4), (128,128,0)), 'fake.exe', 'm', '4')
        self.assertEqual(result.getpixel((0,0)), (128,128,0))


if __name__ == '__main__':
    unittest.main()
