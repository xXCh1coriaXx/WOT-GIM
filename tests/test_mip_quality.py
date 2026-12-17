"""Hermetic tests for DXT5nm per-mip resize and the ANM stock-SD mip path in tank_packer.

No GPU, no texconv.exe, no game: source RGBA, the encoder and vanilla SD reads are faked.
"""
import contextlib
import hashlib
import math
import os
import random
import tempfile
import unittest
import zipfile
from unittest import mock

from PIL import Image

from textures.scripts import tank_packer as tp
from textures.scripts.dds_pipeline import _resize_dxt5nm, plan_vanilla_sd_reuse
from textures.scripts.wot_common import build_dds_header, calc_dxt_mip_size, calc_total_dds_size, parse_dds_header

BOX = Image.Resampling.BOX
LANCZOS = Image.Resampling.LANCZOS


def _enc8(v):
    return max(0, min(255, round((v + 1.0) * 127.5)))


def dxt5nm_like(seed, w, h, long_chance=0.0, max_r=1.0):
    """RGBA: R = binary 16px checker mask, G = Y, B = random, A = X. Some vectors may exceed |v| = 1."""
    rng = random.Random(seed)
    pixels = []
    for y in range(h):
        for x in range(w):
            r = rng.uniform(1.0, 1.4) if rng.random() < long_chance else rng.uniform(0.0, max_r)
            ang = rng.uniform(0.0, 2.0 * math.pi)
            red = 255 if ((x // 16) + (y // 16)) % 2 else 0
            pixels.append((red, _enc8(r * math.sin(ang)), rng.randrange(256), _enc8(r * math.cos(ang))))
    im = Image.new("RGBA", (w, h))
    im.putdata(pixels)
    return im


def fake_source(**kw):
    """Deterministic RGBA seeded by texture name and target size."""
    w, h = kw['target_w'], kw['target_h']
    rng = random.Random(kw['rel_base_no_ext'])
    return Image.frombytes('RGBA', (w, h), bytes(rng.getrandbits(8) for _ in range(w * h * 4)))


def _levels(w, h, mips_arg):
    count = int(max(w, h)).bit_length() if str(mips_arg) == '0' else int(mips_arg)
    return [(max(1, w >> i), max(1, h >> i)) for i in range(count)]


def fake_payload(im, fourcc, mips_arg):
    total = sum(calc_dxt_mip_size(lw, lh, fourcc) for lw, lh in _levels(im.size[0], im.size[1], mips_arg))
    seed = hashlib.sha256(im.tobytes() + fourcc.encode() + mips_arg.encode()).digest()
    return (seed * (total // len(seed) + 1))[:total]


def _vanilla_sd(fourcc, w=16, h=8):
    """Stock SD DDS: full chain, payload filled with 0xAB so the tail is recognisable."""
    mips = int(math.log2(max(w, h))) + 1
    hdr = build_dds_header(w, h, mips, fourcc, pitch_or_linear=calc_dxt_mip_size(w, h, fourcc), is_hd=False)
    return hdr + b"\xAB" * (calc_total_dds_size(w, h, mips, fourcc) - 128)


class ResizeDxt5nmTests(unittest.TestCase):
    SIZES = [(128, 64), (64, 32), (1, 1)]

    def test_unit_clamp_blue_zero_and_mask_box(self):
        src = dxt5nm_like(1, 256, 128, long_chance=0.2)
        for size in self.SIZES:
            with self.subTest(size=size):
                out = _resize_dxt5nm(src, size)
                self.assertEqual(out.mode, 'RGBA')
                self.assertEqual(out.size, size)
                self.assertEqual(set(out.getchannel('B').tobytes()), {0})
                for a, g in zip(out.getchannel('A').tobytes(), out.getchannel('G').tobytes()):
                    x, y = a / 255.0 * 2.0 - 1.0, g / 255.0 * 2.0 - 1.0
                    self.assertLessEqual(x * x + y * y, 1.005)

    def test_red_mask_is_box_filtered(self):
        src = dxt5nm_like(2, 256, 128, long_chance=0.2)
        for size in self.SIZES:
            with self.subTest(size=size):
                out = _resize_dxt5nm(src, size)
                self.assertEqual(out.getchannel('R').tobytes(),
                                 src.getchannel('R').resize(size, BOX).tobytes())

    def test_xy_are_lanczos_when_no_clamp(self):
        src = dxt5nm_like(3, 256, 128, long_chance=0.0, max_r=0.6)
        for size in self.SIZES:
            with self.subTest(size=size):
                out = _resize_dxt5nm(src, size)
                self.assertEqual(out.getchannel('A').tobytes(),
                                 src.getchannel('A').resize(size, LANCZOS).tobytes())
                self.assertEqual(out.getchannel('G').tobytes(),
                                 src.getchannel('G').resize(size, LANCZOS).tobytes())


class AnmSdPathTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name
        self.game = os.path.join(self.root, 'game')
        os.makedirs(os.path.join(self.game, 'res', 'packages'))
        env = {'WOT_GIM_DATA_DIR': os.path.join(self.root, 'data'), 'WOT_GAME_DIR': self.game}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_plan_fourcc_mismatch_returns_reason(self):
        self.assertEqual(plan_vanilla_sd_reuse(_vanilla_sd('DXT5'), 32, 16, 6, 'DXT5'), (1, ''))
        added, reason = plan_vanilla_sd_reuse(_vanilla_sd('DXT1'), 32, 16, 6, 'DXT5')
        self.assertIsNone(added)
        self.assertIn('fourcc', reason)

    def test_build_anm_per_level_encode_and_stock_tail(self):
        spec = {'nation': 'british', 'vehicle_dir': 'GB01_Test', 'wotmod': 'test.wotmod', 'textures': [
            ('T_hull_ANM', 'vehicles_level_10_hd.pkg', 16, 8, 64, 32, 'DXT5', 'ANM'),
            ('T_hull_AM', 'vehicles_level_10_hd.pkg', 16, 8, 64, 32, 'DXT1', 'AM'),
        ]}
        vanilla = {'T_hull_ANM': _vanilla_sd('DXT5'), 'T_hull_AM': _vanilla_sd('DXT1')}
        calls = []

        def record_encode(im, fourcc, mips_arg, texconv_path, work_dir, tag, **kw):
            payload = fake_payload(im, fourcc, mips_arg)
            calls.append({'tag': tag, 'size': im.size, 'mips': mips_arg, 'uniform': kw.get('uniform'),
                          'image': im.tobytes(), 'payload': payload})
            return payload

        def read_vanilla(pkg_zips, pkg_lock, game_dir, pkg_name, nation, vehicle_dir, rel_base_no_ext):
            return vanilla[rel_base_no_ext]

        out = os.path.join(self.root, 'out')
        os.makedirs(out)
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(tp, 'get_source_rgba', new=fake_source))
            stack.enter_context(mock.patch.object(tp, '_texconv_encode', new=record_encode))
            stack.enter_context(mock.patch.object(tp, '_read_vanilla_sd', new=read_vanilla))
            stack.enter_context(mock.patch.object(tp, 'pin_current_thread_ecores', new=lambda *a, **k: False))
            stack.enter_context(mock.patch.object(tp, 'tank_recipe_digest', new=lambda *a, **k: 'test-digest'))
            path = tp.build_texture_wotmod(
                'test', game_dir=self.game, out_dir=out, cache_dir=os.path.join(self.root, 'cache'),
                src_textures_dir=None, cpu_workers=1, e_cores_only=False, tank_spec=spec)

        # ANM: one encode per level 0..added_sd (added_sd == 1 for 64x32 target vs 16x8 stock SD).
        anm = [c for c in calls if 'T_hull_ANM' in c['tag']]
        self.assertEqual([c['size'] for c in anm], [(64, 32), (32, 16)])
        self.assertTrue(all(c['mips'] == '1' and c['uniform'] is True for c in anm))
        mip1 = _resize_dxt5nm(fake_source(rel_base_no_ext='T_hull_ANM', target_w=64, target_h=32), (32, 16))
        self.assertEqual(anm[1]['image'], mip1.tobytes())

        with zipfile.ZipFile(path) as archive:
            sd_anm = archive.read('res/vehicles/british/GB01_Test/T_hull_ANM.dds')
            sd_am = archive.read('res/vehicles/british/GB01_Test/T_hull_AM.dds')
        hdr = parse_dds_header(sd_anm[:128])
        self.assertEqual((hdr['width'], hdr['height'], hdr['mips']), (32, 16, 6))
        self.assertEqual(hdr['expected_size'], len(sd_anm))
        self.assertEqual(len(sd_anm), calc_total_dds_size(32, 16, 6, 'DXT5'))
        self.assertEqual(sd_anm[128:128 + len(anm[1]['payload'])], anm[1]['payload'])
        self.assertTrue(sd_anm.endswith(vanilla['T_hull_ANM'][128:]))

        # AM: single encode of only the 2 newly generated mips (0..added_sd -> mips "2").
        am = [c for c in calls if 'T_hull_AM' in c['tag']]
        self.assertEqual([(c['size'], c['mips']) for c in am], [((64, 32), '2')])
        self.assertTrue(sd_am.endswith(vanilla['T_hull_AM'][128:]))
        self.assertEqual(parse_dds_header(sd_am[:128])['expected_size'], len(sd_am))


if __name__ == '__main__':
    unittest.main()
