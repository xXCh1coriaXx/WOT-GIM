import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'unified'))
from web_gui import JobManager


class JobManagerRegressionTests(unittest.TestCase):
    def wait_done(self, manager):
        deadline = time.monotonic() + 5
        while manager.is_running() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertFalse(manager.is_running())

    def test_failed_prerequisite_skips_deployment(self):
        manager = JobManager(max_parallel=2)
        deployed = []
        def fail(_progress, _cancel):
            raise RuntimeError('build failed')
        jobs = [('build', 'map:a', fail),
                ('deploy', 'deploy', lambda *_: deployed.append(True), {'depends_on': ['map:a']})]
        self.assertTrue(manager.start('batch', lambda *_: None, subjobs=jobs))
        self.wait_done(manager)
        self.assertEqual([j['status'] for j in manager.snapshot()], ['error', 'skipped'])
        self.assertFalse(deployed)
        self.assertFalse(manager.state()['last_outcome']['ok'])

    def test_exclusive_barrier_prevents_overtaking(self):
        manager = JobManager(max_parallel=2)
        started = threading.Event()
        release = threading.Event()
        events = []
        def first(*_):
            started.set()
            release.wait(5)
        def barrier(*_):
            events.append('barrier')
        def later(*_):
            events.append('later')
        jobs = [('first', 'a', first), ('barrier', 'b', barrier, {'exclusive': True}), ('later', 'c', later)]
        self.assertTrue(manager.start('batch', lambda *_: None, subjobs=jobs))
        self.assertTrue(started.wait(2))
        time.sleep(.05)
        self.assertEqual(events, [])
        release.set()
        self.wait_done(manager)
        self.assertEqual(events, ['barrier', 'later'])

    def test_overflow_disconnect_and_shutdown_admission(self):
        manager = JobManager(max_parallel=1)
        subscriber = manager.subscribe()
        for _ in range(257):
            manager.emit('log', {'line': 'x'})
        self.assertIsNone(subscriber.get_nowait())
        manager.shutdown()
        self.assertFalse(manager.start('late', lambda *_: None))


if __name__ == '__main__':
    unittest.main()
