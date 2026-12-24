"""Hermetic tests for the overlapped per-texture pipeline in tank_packer.build_texture_wotmod.

No GPU, no texconv.exe, no real game: source RGBA, the encoder, vanilla SD reads and
recipe digest are all replaced with deterministic fakes.
"""
import contextlib
import hashlib
import os
import random
import tempfile
import threading
import time
import unittest
import zipfile
from unittest import mock

from PIL import Image

from textures.scripts import tank_packer as tp
from textures.scripts.dds_pipeline import BuildCancelled
from textures.scripts.wot_common import calc_dxt_mip_size

SPEC_TEXTURES = [
    ('T_hull_AM', 'vehicles_level_10_hd.pkg', 32, 16, 64, 32, 'DXT1', 'AM'),
    ('T_turret_AM', 'vehicles_level_10_hd.pkg', 32, 16, 64, 32, 'DXT1', 'AM'),
    ('T_gun_AM', 'vehicles_level_10_hd.pkg', 16, 16, 32, 32, 'DXT1', 'AM'),
    ('T_hull_ANM', 'vehicles_level_10_hd.pkg', 32, 16, 64, 32, 'DXT5', 'ANM'),
    ('T_turret_ANM', 'vehicles_level_10_hd.pkg', 32, 16, 64, 32, 'DXT5', 'ANM'),
    ('T_track_AM', 'vehicles_level_10_hd.pkg', 16, 8, 32, 16, 'DXT1', 'AM'),
]
SPEC = {'nation': 'british', 'vehicle_dir': 'GB01_Test', 'wotmod': 'test.wotmod', 'textures': SPEC_TEXTURES}


def fake_source(**kw):
    """Deterministic RGBA seeded by texture name and target size."""
    w, h = kw['target_w'], kw['target_h']
    rng = random.Random(kw['rel_base_no_ext'])
    return Image.frombytes('RGBA', (w, h), bytes(rng.getrandbits(8) for _ in range(w * h * 4)))


def _levels(w, h, mips_arg):
    count = int(max(w, h)).bit_length() if str(mips_arg) == '0' else int(mips_arg)
    return [(max(1, w >> i), max(1, h >> i)) for i in range(count)]


def fake_encode(im, fourcc, mips_arg, *args, **kwargs):
    """Returns exactly the DXT byte count for the requested mip chain ("0" = full, "1" = top only)."""
    w, h = im.size
    total = sum(calc_dxt_mip_size(lw, lh, fourcc) for lw, lh in _levels(w, h, mips_arg))
    seed = hashlib.sha256(im.tobytes() + fourcc.encode() + mips_arg.encode()).digest()
    return (seed * (total // len(seed) + 1))[:total]


class PipelineOverlapTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name
        self.game = os.path.join(self.root, 'game')
        os.makedirs(os.path.join(self.game, 'res', 'packages'))
        self.out = os.path.join(self.root, 'out')
        os.makedirs(self.out)
        env = {'WOT_GIM_DATA_DIR': os.path.join(self.root, 'data'), 'WOT_GAME_DIR': self.game}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _build(self, out, cpu_workers, source=fake_source, progress_cb=None, cancel_event=None):
        cache = os.path.join(self.root, 'cache')
        os.makedirs(out, exist_ok=True)
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(tp, 'get_source_rgba', new=source))
            stack.enter_context(mock.patch.object(tp, '_texconv_encode', new=fake_encode))
            stack.enter_context(mock.patch.object(tp, '_read_vanilla_sd', new=lambda *a, **k: None))
            stack.enter_context(mock.patch.object(tp, 'pin_current_thread_ecores', new=lambda *a, **k: False))
            stack.enter_context(mock.patch.object(tp, 'tank_recipe_digest', new=lambda *a, **k: 'test-digest'))
            return tp.build_texture_wotmod(
                'test', game_dir=self.game, out_dir=out, cache_dir=cache, tank_spec=SPEC,
                src_textures_dir=None, cpu_workers=cpu_workers, e_cores_only=False,
                progress_cb=progress_cb, cancel_event=cancel_event)

    def _assert_no_leftovers(self, out):
        self.assertEqual(os.listdir(out), [], 'temp files, work dirs or final .wotmod left behind')

    def _assert_threads_return(self, baseline):
        deadline = time.monotonic() + 2.0
        while threading.active_count() > baseline and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertLessEqual(threading.active_count(), baseline, 'worker threads still alive')

    def test_determinism_serial_vs_parallel(self):
        out1 = os.path.join(self.root, 'out1')
        out4 = os.path.join(self.root, 'out4')
        with zipfile.ZipFile(self._build(out1, 1)) as a, zipfile.ZipFile(self._build(out4, 4)) as b:
            self.assertEqual(a.namelist(), b.namelist())
            self.assertEqual(len(a.namelist()), 2 * len(SPEC_TEXTURES) + 1)
            for info_a, info_b in zip(a.infolist(), b.infolist()):
                self.assertEqual(info_a.compress_type, zipfile.ZIP_STORED)
                self.assertEqual(info_b.compress_type, zipfile.ZIP_STORED)
                self.assertEqual(a.read(info_a.filename), b.read(info_b.filename), info_a.filename)

    def test_concurrency_never_exceeds_cpu_workers(self):
        for workers in (2, 3):
            with self.subTest(workers=workers):
                lock = threading.Lock()
                state = {'now': 0, 'peak': 0}

                def counting_source(_lock=lock, _state=state, **kw):
                    with _lock:
                        _state['now'] += 1
                        _state['peak'] = max(_state['peak'], _state['now'])
                    try:
                        time.sleep(0.02)
                        return fake_source(**kw)
                    finally:
                        with _lock:
                            _state['now'] -= 1

                self._build(os.path.join(self.root, f'conc{workers}'), workers, source=counting_source)
                self.assertLessEqual(state['peak'], workers)
                self.assertEqual(state['now'], 0)

    def test_cancel_mid_build_cleans_up(self):
        baseline = threading.active_count()
        cancel = threading.Event()
        second = SPEC_TEXTURES[1][0]

        def source(**kw):
            if kw['rel_base_no_ext'] == second:
                cancel.set()
            time.sleep(0.01)
            return fake_source(**kw)

        out = os.path.join(self.root, 'cancel')
        with self.assertRaises(BuildCancelled):
            self._build(out, 3, source=source, cancel_event=cancel)
        self._assert_no_leftovers(out)
        self._assert_threads_return(baseline)

    def test_worker_error_propagates_and_cleans_up(self):
        baseline = threading.active_count()
        bad = SPEC_TEXTURES[2][0]

        def source(**kw):
            if kw['rel_base_no_ext'] == bad:
                raise RuntimeError('boom')
            return fake_source(**kw)

        out = os.path.join(self.root, 'error')
        with self.assertRaisesRegex(RuntimeError, 'boom'):
            self._build(out, 3, source=source)
        self._assert_no_leftovers(out)
        self._assert_threads_return(baseline)

    def test_progress_events_are_sequential(self):
        events = []
        out = os.path.join(self.root, 'progress')
        self._build(out, 3, progress_cb=events.append)
        texture_events = [e for e in events if e.get('phase') == 'texture']
        self.assertEqual(len(texture_events), len(SPEC_TEXTURES))
        self.assertEqual([e['current'] for e in texture_events], list(range(1, len(SPEC_TEXTURES) + 1)))
        self.assertTrue(all(e['total'] == len(SPEC_TEXTURES) for e in texture_events))


if __name__ == '__main__':
    unittest.main()
