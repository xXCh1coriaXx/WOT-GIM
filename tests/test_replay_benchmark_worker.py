"""Synthetic replay benchmark worker tests; no game, capture or process access."""
import csv
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile
from hashlib import sha256

ROOT = Path(__file__).resolve().parents[1]
for part in ('', 'perf', 'unified', 'shadows', 'textures/scripts'):
    sys.path.insert(0, str(ROOT / part))
with tempfile.TemporaryDirectory() as import_dir, patch.dict(os.environ, {
        'WOT_GAME_DIR': str(Path(import_dir) / 'fake-game'),
        'WOT_GIM_DATA_DIR': str(Path(import_dir) / 'data')}):
    import replay_benchmark as worker  # noqa: E402


class ReplayBenchmarkWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        environment = patch.dict(os.environ, {'WOT_GAME_DIR': str(self.root / 'fake-game'),
                                               'WOT_GIM_DATA_DIR': str(self.root / 'data')})
        environment.start()
        self.addCleanup(environment.stop)

    def write_csv(self, name, column, values):
        with (self.root / name).open('w', encoding='utf-8', newline='') as fh:
            writer = csv.writer(fh)
            writer.writerow([column, 'value'])
            writer.writerows((v, str(v)) for v in values)

    def read_times(self, name):
        with (self.root / name).open(encoding='utf-8', newline='') as fh:
            return [int(row[0]) for row in list(csv.reader(fh))[1:]]

    def capture(self):
        return SimpleNamespace(dir=self.root, meta={'qpc_start': 0, 'qpc_stop': 10000,
                                                    'qpc_frequency': 1000})

    def test_trim_excludes_outside_combat_and_preserves_bounds(self):
        self.write_csv('frames.csv', 'CPUStartQPC', [0, 1999, 2000, 3500, 7000, 7001, 10000])
        self.write_csv('samples.csv', 'qpc', [1000, 2000, 4000, 7000, 9000])
        capture = self.capture()
        self.assertEqual(worker._trim_combat(capture, 2000, 7000), 5)
        self.assertEqual(self.read_times('frames.csv'), [2000, 3500, 7000])
        self.assertEqual(self.read_times('samples.csv'), [2000, 4000, 7000])
        self.assertEqual((capture.meta['raw_qpc_start'], capture.meta['raw_qpc_stop']), (0, 10000))
        self.assertEqual((capture.meta['qpc_start'], capture.meta['qpc_stop']), (2000, 7000))
        self.assertEqual(json.loads((self.root / 'meta.json').read_text())['qpc_stop'], 7000)

    def test_trim_rejects_missing_frame_boundaries(self):
        for values in ([4001, 5000, 7000], [2000, 3000, 5999]):
            with self.subTest(values=values):
                self.write_csv('frames.csv', 'CPUStartQPC', values)
                capture = self.capture()
                with self.assertRaisesRegex(ValueError, 'missed the start or end'):
                    worker._trim_combat(capture, 2000, 7000)
                self.assertEqual(self.read_times('frames.csv'), values)
        with self.assertRaisesRegex(ValueError, 'does not cover'):
            worker._trim_combat(capture, -1, 7000)

    def test_trim_rejects_missing_frames_file(self):
        self.write_csv('samples.csv', 'qpc', [2000, 4000, 7000])
        with self.assertRaises(ValueError):
            worker._trim_combat(self.capture(), 2000, 7000)

    def test_verdict_requires_repeats_and_separated_ranges(self):
        def runs(*values):
            return [{'ft_p99': v, 'ft_p99_9': None, 'gpu_p99': None} for v in values]
        self.assertNotEqual(worker._performance_verdict(runs(10), runs(5)), 'Measured improvement')
        self.assertEqual(worker._performance_verdict(runs(10, 11), runs(8, 9)), 'Measured improvement')
        self.assertEqual(worker._performance_verdict(runs(10, 11), runs(9, 10.5)), 'No measurable improvement')
        self.assertEqual(worker._performance_verdict(runs(8, 9), runs(10, 11)), 'Performance regression')
        baseline = [{'ft_p99': 10, 'ft_p99_9': 4, 'gpu_p99': None}] * 2
        candidate = [{'ft_p99': 8, 'ft_p99_9': 6, 'gpu_p99': None}] * 2
        self.assertEqual(worker._performance_verdict(baseline, candidate), 'Mixed performance results')

    def test_benchmark_rebases_both_stages_without_changing_installed_assets(self):
        def fx(stage):
            data = io.BytesIO()
            with ZipFile(data, 'w') as archive:
                archive.writestr('effect', b'\n'.join([b'unrelated'] * 18 + [stage] + [b'unrelated'] * 2))
                archive.writestr('aux', b'keep this effect member')
            return data.getvalue()

        def replace(data, stages):
            lines = data.splitlines()
            lines[18] = stages[18]
            return b'\n'.join(lines)

        resources = [f'{worker.DYNAMIC}.{version}.dx11.fxo' for version in (10, 11)]
        stock = fx(b'verified-stock')
        specs = [SimpleNamespace(path=name, sha256=sha256(stock).hexdigest(), stage_count=21) for name in resources]
        stock_path = self.root / 'shaders.pkg'
        stock_path.write_bytes(worker._archive(dict.fromkeys(resources, stock)))
        installed = {'meta.xml': b'new build signature', 'res/engine_config.xml': b'changed settings',
                     worker.CAMERA_MOD: b'new installed Replay Lab'}
        installed.update({'res/' + name: fx(b'36-tap') for name in resources})
        with patch.object(worker, 'EFFECT_SPECS', specs), patch.object(worker, 'extract_stages', bytes.splitlines), \
             patch.object(worker, 'replace_stages', replace), \
             patch.object(worker, 'patch_dxbc', side_effect=lambda _stock, _index, paired=False: b'9-tap' if paired else b'36-tap'):
            builds = worker._benchmark_cores(worker._archive(installed), stock_path, b'temporary bridge')
            for variant, target in (('baseline', b'36-tap'), ('candidate', b'9-tap')):
                package, shader = builds[variant]
                self.assertEqual(shader, f'{worker.fnv1a64(target):016x}')
                with ZipFile(io.BytesIO(package)) as archive:
                    self.assertEqual(archive.read('meta.xml'), installed['meta.xml'])
                    self.assertEqual(archive.read('res/engine_config.xml'), installed['res/engine_config.xml'])
                    self.assertEqual(archive.read(worker.CAMERA_MOD), b'temporary bridge')
                    for name in resources:
                        with ZipFile(io.BytesIO(archive.read('res/' + name))) as effect:
                            self.assertEqual(effect.read('effect').splitlines()[18], target)
                            self.assertEqual(effect.read('aux'), b'keep this effect member')
            installed['res/' + resources[0]] = fx(b'unknown')
            with self.assertRaisesRegex(ValueError, 'unfamiliar'):
                worker._benchmark_cores(worker._archive(installed), stock_path, b'temporary bridge')

    def test_replay_run_closes_only_owned_child_before_restoration_on_error(self):
        output = self.root / 'output'
        output.mkdir()
        client = self.root / 'client'
        client.mkdir()
        game = SimpleNamespace(pid=4321, exited=False)
        game.poll = lambda: 0 if game.exited else None
        events = []
        class Transaction:
            @contextmanager
            def temporary(self, desired, expected):
                events.append(('apply', desired, expected))
                try:
                    yield
                finally:
                    events.append(('restore', game.exited))
        def close_owned(child):
            self.assertIs(child, game)
            events.append(('close', child.pid))
            child.exited = True
        def write_job(data, *, directory):
            directory.mkdir()
            (directory / 'active_job.json').write_text(json.dumps(data), encoding='utf-8')
        bench = worker.Benchmark(client, self.root / 'input.wotreplay', output, self.root / 'status.json', wpr=False)
        lab = output / 'run-1' / 'replay-lab'
        with patch.object(worker, 'ensure_wot_not_running'), \
             patch.object(worker, 'write_active_job', side_effect=write_job), \
             patch.object(worker, 'open_replay', return_value=game) as open_replay, \
             patch.object(worker, '_close_owned', side_effect=close_owned), \
             patch.object(worker, 'is_wot_running', return_value=False), patch.object(worker.time, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, 'synthetic failure'):
                with bench.replay_run(output / 'run-1', 'combat', Transaction(),
                                      {Path('core'): b'candidate'}, {Path('core'): b'original'}):
                    raise RuntimeError('synthetic failure')
        open_replay.assert_called_once_with(client, self.root / 'input.wotreplay',
                                            extra_env={'WOT_GIM_REPLAY_LAB_DIR': str(lab)})
        self.assertEqual(events[1:], [('close', 4321), ('restore', True)])
        self.assertFalse((lab / 'active_job.json').exists())


if __name__ == '__main__':
    unittest.main()
