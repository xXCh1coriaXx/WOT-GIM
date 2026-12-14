import os
import shutil
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
from textures.scripts import build_mod as b
from textures.scripts import wot_common
from textures.scripts import wot_discovery


from textures.scripts import camo_packer as texture_camo_packer  # noqa: E402
from textures.scripts import tank_packer as texture_tank_packer  # noqa: E402
from textures.scripts import upscale_runner as texture_upscale_runner  # noqa: E402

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
        with mock.patch.object(texture_tank_packer, 'ov_upscaler', None), \
             mock.patch.object(texture_tank_packer, '_extract_pkg_dds_as_rgba', return_value=Image.new('RGBA', (8,8), (1,2,3,255))):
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
        with mock.patch.object(texture_tank_packer, 'get_source_rgba', return_value=Image.new('RGBA', (16,16))), \
             mock.patch.object(texture_tank_packer, '_texconv_encode', side_effect=encode):
            with self.assertRaises(b.BuildCancelled):
                b.build_texture_wotmod('test', game_dir=str(self.root), out_dir=str(self.out),
                                       cache_dir=str(self.out), tank_spec=self.spec, cancel_event=cancel,
                                       src_textures_dir=None)
        self.assertEqual(target.read_bytes(), b'previous')

    def test_successful_tank_has_recipe_and_stored_members(self):
        def encode(*args, **kwargs):
            return bytes(sum(wot_common.calc_dxt_mip_size(max(1,16 >> i), max(1,16 >> i), 'DXT1') for i in range(5)))
        with mock.patch.object(texture_tank_packer, 'get_source_rgba', return_value=Image.new('RGBA', (16,16))), \
             mock.patch.object(texture_tank_packer, '_texconv_encode', side_effect=encode):
            result = b.build_texture_wotmod('test', game_dir=str(self.root), out_dir=str(self.out),
                                            cache_dir=str(self.out), tank_spec=self.spec, src_textures_dir=None)
        recipe = b.tank_recipe_digest(str(self.root), self.spec, b.DEFAULT_AM_MODEL, b.DEFAULT_ANM_MODEL, None)
        with zipfile.ZipFile(result) as archive:
            self.assertIn(f'[recipe:{recipe}]', archive.read('meta.xml').decode())
            self.assertTrue(all(info.compress_type == zipfile.ZIP_STORED for info in archive.infolist()))
            self.assertIsNone(archive.testzip())

    def test_tank_discovery_sees_package_replacement(self):
        (self.root / 'version.xml').write_text('<version.xml><version>v.2.4.3.0 #1</version></version.xml>')
        package = self.pkgdir / 'vehicles_level_04_hd.pkg'
        def write_texture(part):
            data = wot_common.build_dds_header(8, 8, 1, 'DXT1') + bytes(32)
            with zipfile.ZipFile(package, 'w') as archive:
                archive.writestr(f'vehicles/british/GB01_Test/{part}_AM_hd.dds', data)

        write_texture('hull')
        first = wot_discovery.resolve_tank_textures(str(self.root), 'british', 'GB01_Test')
        write_texture('turret')
        second = wot_discovery.resolve_tank_textures(str(self.root), 'british', 'GB01_Test')
        self.assertEqual([texture[0] for texture in first], ['hull_AM'])
        self.assertEqual([texture[0] for texture in second], ['turret_AM'])

    def test_incomplete_camo_payload_preserves_previous_archive(self):
        target = self.out / wot_common.CAMOS_WOTMOD
        target.write_bytes(b'previous')
        entry = 'vehicles/british/Camouflage/test.dds'
        camo = wot_discovery.CamoTexture(
            entry=entry, source=entry, package='source.pkg', width=8, height=8,
            target_width=16, target_height=16, encoding='DXT1', texture_type='CAMO_RGB',
            cache_key='test', name='Test', aliases=(), nation='british', split=False,
        )
        header = wot_common.build_dds_header(16, 16, 5, 'DXT1')
        with mock.patch.object(texture_camo_packer, 'get_camo_rgba', return_value=Image.new('RGBA', (16, 16))), \
             mock.patch.object(texture_camo_packer, '_texconv_encode', return_value=header):
            with self.assertRaisesRegex(ValueError, 'Invalid encoded camouflage texture'):
                b.build_camos_wotmod(game_dir=str(self.root), out_dir=str(self.out),
                                     cache_dir=str(self.out), camo_specs=[camo], src_textures_dir=None)
        self.assertEqual(target.read_bytes(), b'previous')

    def package(self, path, meta_id, payload=b'new'):
        b.write_wotmod_stored(str(path), {'res/a.dds': payload}, meta={'id': meta_id})
        return path

    def test_cancelled_sync_preserves_existing_destination(self):
        source = self.package(self.root / 'new.wotmod', b.CAMOS_META_ID)
        dest = self.package(self.out / 'test.wotmod', b.CAMOS_META_ID, b'old')
        before = dest.read_bytes()
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(b.BuildCancelled):
            b._sync_wotmod(str(source), dest.name, str(self.root), False, str(self.out), cancel,
                           meta_id=b.CAMOS_META_ID)
        self.assertEqual(dest.read_bytes(), before)

    def test_unified_sync_leaves_legacy_names_for_ownership_checked_cleanup(self):
        source = self.package(self.root / 'new.wotmod', b.CAMOS_META_ID)
        legacy = self.out / next(iter(b.LEGACY_WOTMODS))
        legacy.write_bytes(b'foreign')
        b._sync_wotmod(str(source), source.name, str(self.root), False, str(self.out),
                       meta_id=b.CAMOS_META_ID, prune_legacy=False)
        self.assertEqual((self.out / source.name).read_bytes(), source.read_bytes())
        self.assertEqual(legacy.read_bytes(), b'foreign')

    def test_sync_never_replaces_foreign_unreadable_or_unlabelled_packages(self):
        source = self.package(self.root / 'new.wotmod', b.tank_meta_id('t1'))
        foreign = self.package(self.root / 'foreign.wotmod', 'someone.else.mod')
        unlabelled = self.root / 'unlabelled.wotmod'
        b.write_wotmod_stored(str(unlabelled), {'res/a.dds': b'x'})
        other_tank = self.package(self.root / 'other.wotmod', b.tank_meta_id('t2'))
        ambiguous = self.root / 'ambiguous.wotmod'
        b.write_wotmod_stored(str(ambiguous), {
            'meta.xml': b'<root><id>local.tank4k.t1</id><id>someone.else</id></root>'})
        for blocker in (foreign, unlabelled, other_tank, ambiguous, None):
            dest = self.out / 'wotgim_tank_t1.wotmod'
            if blocker is None:
                dest.write_bytes(b'not a zip')
            else:
                shutil.copyfile(blocker, dest)
            before = dest.read_bytes()
            with self.assertRaises(ValueError):
                b._sync_wotmod(str(source), dest.name, str(self.root), False, str(self.out),
                               meta_id=b.tank_meta_id('t1'))
            self.assertEqual(dest.read_bytes(), before)
        self.assertFalse(any(p.name.startswith('.sync_') for p in self.out.iterdir()))

    def test_sync_rechecks_ownership_after_copying(self):
        source = self.package(self.root / 'source.wotmod', b.CAMOS_META_ID)
        dest = self.out / b.CAMOS_WOTMOD
        copy = shutil.copyfile

        def copy_with_concurrent_install(src, staged):
            copy(src, staged)
            self.package(dest, 'other.mod')

        with mock.patch.object(shutil, 'copyfile', side_effect=copy_with_concurrent_install), \
                self.assertRaisesRegex(ValueError, 'Another mod'):
            b._sync_wotmod(str(source), dest.name, str(self.root), False, str(self.out), meta_id=b.CAMOS_META_ID)
        self.assertEqual(b.wotmod_meta_id(b.read_wotmod_meta(dest)), 'other.mod')
        self.assertFalse(list(self.out.glob('.sync_*.tmp')))

    def test_direct_tank_build_rejects_reserved_or_escaping_output_names(self):
        for name in (b.CAMOS_WOTMOD, '../escape.wotmod'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                b.build_texture_wotmod('test', game_dir=str(self.root), out_dir=str(self.out),
                                       tank_spec=dict(self.spec, wotmod=name))

    def test_sync_replaces_own_package_and_creates_missing_mods_folder(self):
        source = self.package(self.root / 'new.wotmod', b.CAMOS_META_ID)
        mods = self.out / 'mods' / '9.9.9'
        self.assertTrue(b._sync_wotmod(str(source), b.CAMOS_WOTMOD, str(self.root), False, str(mods),
                                       meta_id=b.CAMOS_META_ID))
        self.package(source, b.CAMOS_META_ID, b'newer')
        b._sync_wotmod(str(source), b.CAMOS_WOTMOD, str(self.root), False, str(mods), meta_id=b.CAMOS_META_ID)
        self.assertEqual((mods / b.CAMOS_WOTMOD).read_bytes(), source.read_bytes())
        with self.assertRaises(ValueError):
            b._sync_wotmod(str(source), '..\\escape.wotmod', str(self.root), False, str(mods),
                           meta_id=b.CAMOS_META_ID)
        with self.assertRaises(ValueError):  # the source itself must be the expected package
            b._sync_wotmod(str(source), b.CAMOS_WOTMOD, str(self.root), False, str(mods),
                           meta_id=b.STREAMING_META_ID)

    def test_legacy_cleanup_only_removes_provably_owned_packages(self):
        legacy = list(b.LEGACY_WOTMODS)
        self.package(self.out / legacy[0], b.STREAMING_META_ID)
        self.package(self.out / legacy[1], 'someone.else.mod')
        (self.out / legacy[2]).write_bytes(b'not a zip')
        self.assertEqual(b.clean_legacy_wotmods(str(self.out)), [legacy[0]])
        self.assertTrue((self.out / legacy[1]).exists())
        self.assertTrue((self.out / legacy[2]).exists())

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
        with mock.patch.object(texture_upscale_runner, 'run_subprocess_ecore', side_effect=run):
            result = b._run_realesrgan_rgb(Image.new('RGB', (4,4), (128,128,0)), 'fake.exe', 'm', '4')
        self.assertEqual(result.getpixel((0,0)), (128,128,0))


if __name__ == '__main__':
    unittest.main()
