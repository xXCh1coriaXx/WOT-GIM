import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'shadows'))
import shadow_patcher_gui as gui


class Widget:
    def __init__(self, state='normal'):
        self.state = state
    def cget(self, name):
        return self.state
    def configure(self, *, state):
        self.state = state


class Root:
    def __init__(self):
        self.callbacks = []
    def after(self, delay, callback):
        self.callbacks.append(callback)


class BackgroundUiTests(unittest.TestCase):
    def setUp(self):
        self.app = gui.ShadowPatcherApp.__new__(gui.ShadowPatcherApp)
        self.app.root = Root()
        self.app._busy = False
        self.app.var_log_line = mock.Mock()
        self.app._editable_widgets = [Widget(), Widget('disabled')]
        for name in ('btn_enable', 'btn_preview', 'btn_recommended', 'btn_restore', 'btn_refresh', 'entry_client', 'btn_browse'):
            setattr(self.app, name, Widget('disabled' if name == 'btn_restore' else 'normal'))

    def poll_until_finished(self):
        deadline = time.monotonic() + 3
        while self.app._busy and time.monotonic() < deadline:
            self.app.root.callbacks.pop(0)()
            time.sleep(.005)
        self.assertFalse(self.app._busy)

    def test_worker_does_not_block_and_completion_runs_on_ui_thread(self):
        release = threading.Event()
        started = threading.Event()
        main_thread = threading.get_ident()
        completed = []
        def task():
            started.set()
            release.wait(2)
            return threading.get_ident()
        self.app._run_background(task, lambda result: completed.append((result, threading.get_ident())), 'Failed')
        self.assertTrue(started.wait(1))
        self.assertTrue(self.app._busy)
        self.assertEqual(self.app.btn_enable.state, 'disabled')
        self.assertTrue(all(widget.state == 'disabled' for widget in self.app._editable_widgets))
        release.set()
        self.poll_until_finished()
        self.assertNotEqual(completed[0][0], main_thread)
        self.assertEqual(completed[0][1], main_thread)
        self.assertEqual(self.app.btn_enable.state, 'normal')
        self.assertEqual(self.app.btn_restore.state, 'disabled')
        self.assertEqual([widget.state for widget in self.app._editable_widgets], ['normal', 'disabled'])

    def test_failure_is_reported_and_controls_restored(self):
        def fail():
            raise ValueError('fixture failure')
        with mock.patch.object(gui.messagebox, 'showerror') as error:
            self.app._run_background(fail, mock.Mock(), 'Failed')
            self.poll_until_finished()
        error.assert_called_once_with('Failed', 'fixture failure')
        self.assertEqual(self.app.btn_enable.state, 'normal')


if __name__ == '__main__':
    unittest.main()
