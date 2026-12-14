import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
from textures.scripts import build_mod as b
from textures.scripts.wot_common import build_dds_header, calc_dxt_mip_size, parse_dds_header


def _vanilla_dds(w, h, mips, fourcc, fill=0xAB):
    size = sum(calc_dxt_mip_size(max(1, w >> i), max(1, h >> i), fourcc) for i in range(mips))
    return build_dds_header(w, h, mips, fourcc) + bytes([fill]) * size


from textures.scripts import dds_pipeline as texture_dds_pipeline  # noqa: E402
from textures.scripts import tank_packer as texture_tank_packer  # noqa: E402
from textures.scripts import upscale_runner as texture_upscale_runner  # noqa: E402

class VanillaSdPlanTests(unittest.TestCase):
    def test_plan_matches_and_rejects(self):
        # Our SD 8x8 with 4 mips; vanilla SD 4x4 with 3 mips -> one new level.
        self.assertEqual(b.plan_vanilla_sd_reuse(_vanilla_dds(4, 4, 3, 'DXT1'), 8, 8, 4, 'DXT1'), (1, ''))
        self.assertEqual(b.plan_vanilla_sd_reuse(_vanilla_dds(8, 8, 4, 'DXT1'), 8, 8, 4, 'DXT1')[0], 0)
        self.assertIsNone(b.plan_vanilla_sd_reuse(_vanilla_dds(4, 4, 3, 'DXT5'), 8, 8, 4, 'DXT1')[0])
        self.assertIsNone(b.plan_vanilla_sd_reuse(_vanilla_dds(4, 4, 2, 'DXT1'), 8, 8, 4, 'DXT1')[0])
        self.assertIsNone(b.plan_vanilla_sd_reuse(_vanilla_dds(16, 16, 5, 'DXT1'), 8, 8, 4, 'DXT1')[0])
        self.assertIsNone(b.plan_vanilla_sd_reuse(_vanilla_dds(4, 4, 3, 'DXT1')[:-1], 8, 8, 4, 'DXT1')[0])


class TankBuildFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.pkgdir = self.root / 'res' / 'packages'
        self.pkgdir.mkdir(parents=True)
        self.out = self.root / 'out'
        self.out.mkdir()
        self.spec = {'nation': 'british', 'vehicle_dir': 'GB01_Test', 'wotmod': 'test.wotmod',
                     'textures': [('hull_AM', 'src_hd.pkg', 8, 8, 16, 16, 'DXT1', 'AM')]}
        self.vanilla_sd = _vanilla_dds(4, 4, 3, 'DXT1', fill=0x5A)
        with zipfile.ZipFile(self.pkgdir / 'src_hd.pkg', 'w') as archive:
            archive.writestr('vehicles/british/GB01_Test/hull_AM_hd.dds', _vanilla_dds(8, 8, 1, 'DXT1'))
        with zipfile.ZipFile(self.pkgdir / 'src.pkg', 'w') as archive:
            archive.writestr('vehicles/british/GB01_Test/hull_AM.dds', self.vanilla_sd)

    def build(self, spec=None, **kwargs):
        src_size = (spec["textures"][0][4], spec["textures"][0][5]) if spec else (16, 16)
        def chain(w, h):
            # Full mip chain size for a w x h image, like texconv -m 0.
            total = 0
            while True:
                total += calc_dxt_mip_size(w, h, 'DXT1')
                if w == 1 and h == 1:
                    return total
                w, h = max(1, w // 2), max(1, h // 2)

        with mock.patch.object(texture_tank_packer, 'get_source_rgba', return_value=Image.new('RGBA', src_size)), \
             mock.patch.object(texture_tank_packer, '_texconv_encode', side_effect=lambda *a, **k: bytes([0x11]) * (
                 calc_dxt_mip_size(*a[0].size, 'DXT1') if a[2] == '1' else chain(*a[0].size))):
            return b.build_texture_wotmod('test', game_dir=str(self.root), out_dir=str(self.out),
                                          cache_dir=str(self.out), tank_spec=spec or self.spec,
                                          src_textures_dir=None, **kwargs)


class TankBuildTests(TankBuildFixture):
    def test_sd_low_mips_are_vanilla_bytes(self):
        with zipfile.ZipFile(self.build()) as archive:
            sd = archive.read('res/vehicles/british/GB01_Test/hull_AM.dds')
            hd = archive.read('res/vehicles/british/GB01_Test/hull_AM_hd.dds')
        info = parse_dds_header(sd[:128])
        self.assertEqual((info['width'], info['height'], info['mips']), (8, 8, 4))
        self.assertEqual(sd[-len(self.vanilla_sd[128:]):], self.vanilla_sd[128:])
        self.assertEqual(parse_dds_header(hd[:128])['width'], 16)
        self.assertEqual(len(sd), info['expected_size'])

    def test_badges_mark_only_upscaled_levels_over_vanilla(self):
        # 2x upscale (8x8 -> 16x16): only MIP0 (16x16) is strictly upscaled; MIP1 (8x8) is vanilla HD.
        calls = []
        real = b.stamp_mip_badges
        with mock.patch.object(texture_tank_packer, 'stamp_mip_badges', side_effect=lambda im, n, lvl, **k: calls.append(lvl) or real(im, n, lvl, **k)):
            with zipfile.ZipFile(self.build(mark_badges=True)) as archive:
                sd = archive.read('res/vehicles/british/GB01_Test/hull_AM.dds')
        self.assertEqual(calls, [0])
        self.assertEqual(sd[-len(self.vanilla_sd[128:]):], self.vanilla_sd[128:])
        self.assertEqual(len(sd), parse_dds_header(sd[:128])['expected_size'])

    def test_badges_mark_mip0_and_mip1_on_4x_upscale(self):
        # 4x upscale (8x8 -> 32x32): MIP0 (32) + MIP1 (16) are strictly upscaled; MIP2 (8) is vanilla HD.
        spec_4x = dict(self.spec, textures=[('hull_AM', 'src_hd.pkg', 8, 8, 32, 32, 'DXT1', 'AM')])
        calls = []
        real = b.stamp_mip_badges
        with mock.patch.object(texture_tank_packer, 'stamp_mip_badges', side_effect=lambda im, n, lvl, **k: calls.append(lvl) or real(im, n, lvl, **k)):
            with zipfile.ZipFile(self.build(spec_4x, mark_badges=True)) as archive:
                sd = archive.read('res/vehicles/british/GB01_Test/hull_AM.dds')
        self.assertEqual(sorted(calls), [0, 1])
        self.assertEqual(sd[-len(self.vanilla_sd[128:]):], self.vanilla_sd[128:])
        self.assertEqual(len(sd), parse_dds_header(sd[:128])['expected_size'])

    def test_vanilla_sd_found_across_split_package_parts(self):
        # e.g. vehicles_level_09_hd-part2.pkg -> SD in vehicles_level_09-part1.pkg
        spec = dict(self.spec, textures=[('hull_AM', 'lvl_hd-part2.pkg', 8, 8, 16, 16, 'DXT1', 'AM')])
        with zipfile.ZipFile(self.pkgdir / 'lvl_hd-part2.pkg', 'w') as archive:
            archive.writestr('vehicles/british/GB01_Test/hull_AM_hd.dds', _vanilla_dds(8, 8, 1, 'DXT1'))
        with zipfile.ZipFile(self.pkgdir / 'lvl-part1.pkg', 'w') as archive:
            archive.writestr('vehicles/british/GB01_Test/hull_AM.dds', self.vanilla_sd)
        with zipfile.ZipFile(self.build(spec)) as archive:
            sd = archive.read('res/vehicles/british/GB01_Test/hull_AM.dds')
        self.assertEqual(sd[-len(self.vanilla_sd[128:]):], self.vanilla_sd[128:])

    def test_missing_vanilla_sd_falls_back_to_regeneration(self):
        spec = dict(self.spec, textures=[('hull_AM', 'other_hd.pkg', 8, 8, 16, 16, 'DXT1', 'AM')])
        with zipfile.ZipFile(self.pkgdir / 'other_hd.pkg', 'w') as archive:
            archive.writestr('vehicles/british/GB01_Test/hull_AM_hd.dds', _vanilla_dds(8, 8, 1, 'DXT1'))
        with zipfile.ZipFile(self.build(spec)) as archive:
            sd = archive.read('res/vehicles/british/GB01_Test/hull_AM.dds')
        self.assertNotIn(bytes([0x5A]) * 8, sd)
        self.assertEqual(len(sd), parse_dds_header(sd[:128])['expected_size'])


class TankCacheIdentityTests(TankBuildFixture):
    def setUp(self):
        super().setUp()
        self.models = self.root / 'models'
        self.models.mkdir()
        self.esr = str(self.root / 'tools' / 'esr.exe')
        for name in ('am', 'other'):
            (self.models / f'{name}.param').write_bytes(name.encode() + b'-param')
            (self.models / f'{name}.bin').write_bytes(name.encode() + b'-bin')
        (self.root / 'tools').mkdir()
        (self.root / 'tools' / 'esr.exe').write_bytes(b'x')
        (self.root / 'tools' / 'models').mkdir()
        for f in self.models.iterdir():
            (self.root / 'tools' / 'models' / f.name).write_bytes(f.read_bytes())
        patcher = mock.patch.object(texture_tank_packer, 'ov_upscaler', None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_identity_ignores_unrelated_models(self):
        before = b._tank_model_identity('am', self.esr)
        other = self.root / 'tools' / 'models' / 'other.bin'
        other.write_bytes(b'changed')
        os.utime(other, ns=(1, 1))
        (self.root / 'tools' / 'models' / 'brand_new.bin').write_bytes(b'x')
        self.assertEqual(before, b._tank_model_identity('am', self.esr))
        (self.root / 'tools' / 'models' / 'am.bin').write_bytes(b'different weights')
        self.assertNotEqual(before, b._tank_model_identity('am', self.esr))

    def test_legacy_cache_is_migrated_not_regenerated(self):
        args = (str(self.root), 'british', 'GB01_Test', 'hull_AM', 'src_hd.pkg', 'am', 16, 16, str(self.out))
        new = b.tank_cache_path(*args, esr_path=self.esr)
        legacy = b.tank_cache_path(*args, esr_path=self.esr, legacy=True)
        self.assertNotEqual(new, legacy)
        Image.new('RGBA', (16, 16), (9, 8, 7, 255)).save(legacy)
        self.assertEqual(os.path.basename(b.find_tank_cache_path(
            *args[:-1], cached_names={os.path.basename(legacy)}, cache_dir=str(self.out), esr_path=self.esr)),
            os.path.basename(legacy))
        kwargs = dict(rel_base_no_ext='hull_AM', pkg_name='src_hd.pkg', nation='british',
                      vehicle_dir='GB01_Test', target_w=16, target_h=16, tex_type='AM',
                      cache_dir=str(self.out), game_dir=str(self.root), pkg_zips={},
                      texconv_path='', esr_path=self.esr, use_ai=True, rebuild_cache=False,
                      work_dir=str(self.root), src_textures_dir=None, am_model='am')
        with mock.patch.object(texture_upscale_runner, '_has_ai_model', return_value=True), \
             mock.patch.object(texture_dds_pipeline, '_extract_pkg_dds_as_rgba', side_effect=AssertionError('re-upscaled')):
            im = b.get_source_rgba(**kwargs)
        self.assertEqual(im.getpixel((0, 0)), (9, 8, 7, 255))
        self.assertTrue(os.path.isfile(new))
        self.assertFalse(os.path.exists(legacy))


class CacheReportTests(unittest.TestCase):
    def test_stem_normalisation_and_safe_move(self):
        from textures.scripts import cache_report as cr
        self.assertEqual(cr._stem_key('Foo_01_AM_hd'), cr._stem_key('foo_01_am'))
        self.assertEqual(cr._stem_key('Foo_01_NM'), cr._stem_key('Foo_01_AM_hd'))
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / 'cache'
            (cache / 'attachments').mkdir(parents=True)
            (cache / 'attachments' / 'a.png').write_bytes(b'x')
            report = {'cache_dir': str(cache), 'orphans': [{'path': 'attachments/a.png'}]}
            with self.assertRaises(ValueError):
                cr.move_orphans(report, str(cache / 'inside'))
            self.assertEqual(cr.move_orphans(report, str(Path(tmp) / 'out')), 1)
            self.assertTrue((Path(tmp) / 'out' / 'attachments' / 'a.png').is_file())


if __name__ == '__main__':
    unittest.main()
