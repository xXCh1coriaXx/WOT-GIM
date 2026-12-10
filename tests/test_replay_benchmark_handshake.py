import importlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from test_replay_lab import _install_fake_wot_modules


class BenchmarkHandshakeTests(unittest.TestCase):
    def setUp(self):
        self.env = _install_fake_wot_modules()
        sys.modules.pop('replay_lab.mod_wotgim_replay_cam', None)
        self.mod = importlib.import_module('replay_lab.mod_wotgim_replay_cam')
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.env['cleanup'])
        self.addCleanup(lambda: sys.modules.pop('replay_lab.mod_wotgim_replay_cam', None))
        self.addCleanup(self.mod._cleanup_job_state)
        self.periods = SimpleNamespace(BATTLE=3, AFTERBATTLE=4)
        self.period = 2
        self.mod._benchmark_period = lambda: (self.period, self.periods)
        self.mod._benchmark_frequency = lambda: 1000
        self.mod._benchmark_qpc = lambda: self.qpc
        self.qpc = 10000
        self.job = {'mode': 'benchmark', 'benchmark_id': 'case-1',
                    'benchmark_dir': self.temp.name, 'benchmark_kind': 'combat',
                    'replay_path': self.env['ctrl']._BattleReplay__fileName}

    def state(self):
        return json.loads((Path(self.temp.name) / 'benchmark-state.json').read_text())

    def start(self):
        self.mod._benchmark_prepare(self.job)
        self.mod._benchmark_start(self.job)
        self.assertEqual(self.state()['state'], 'ready')

    def test_combat_armed_before_start_and_verified_completion(self):
        self.start()
        (Path(self.temp.name) / 'benchmark-go').touch()
        self.mod._benchmark_poll_combat()
        self.period = 3
        self.env['ctrl'].currentTime = 10
        self.mod._benchmark_poll_combat()
        self.assertEqual(self.state()['start_qpc'], 10000)
        self.period = 4
        self.qpc = 20000
        self.env['ctrl'].currentTime = 20
        self.mod._benchmark_poll_combat()
        state = self.state()
        self.assertEqual(state['state'], 'finished')
        self.assertEqual((state['start_qpc'], state['end_qpc']), (10000, 20000))

    def test_combat_start_before_armed_fails_closed(self):
        self.start()
        (Path(self.temp.name) / 'benchmark-go').touch()
        self.period = 3
        self.mod._benchmark_poll_combat()
        self.assertEqual(self.state()['state'], 'error')
        self.assertNotIn('start_qpc', self.state())

    def test_speed_mismatch_fails_closed(self):
        self.start()
        (Path(self.temp.name) / 'benchmark-go').touch()
        self.mod._benchmark_poll_combat()
        self.period = 3
        self.env['ctrl'].currentTime = 10
        self.mod._benchmark_poll_combat()
        self.period = 4
        self.qpc = 20000
        self.env['ctrl'].currentTime = 15
        self.mod._benchmark_poll_combat()
        self.assertEqual(self.state()['state'], 'error')

    def test_visual_requires_matching_paused_clock_and_camera(self):
        self.mod._benchmark_prepare(self.job)
        self.mod._job_phase = 'benchmark_settling'
        self.env['ctrl'].currentTime = 10
        pose = {'pos': [1, 2, 3], 'ypr': [0, 0, 0], 'fov': 1.0}
        self.mod._read_camera_pose = lambda: pose
        self.mod._benchmark_visual_ready({'time_sec': 10, 'camera': pose}, 10)
        self.assertEqual(self.state()['state'], 'scene_ready')
        self.mod._job_phase = 'benchmark_settling'
        self.env['ctrl'].currentTime = 11
        self.mod._benchmark_visual_ready({'time_sec': 10}, 10)
        self.assertEqual(self.state()['state'], 'error')

    def test_replay_path_mismatch_rejected(self):
        self.job['replay_path'] = 'C:/different/match.wotreplay'
        with self.assertRaises(ValueError):
            self.mod._benchmark_prepare(self.job)


if __name__ == '__main__':
    unittest.main()
