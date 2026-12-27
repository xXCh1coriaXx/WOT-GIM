"""Build progress moves while a single texture is still being upscaled."""

import threading
import unittest

from textures.scripts import dml_upscaler
from unified.worker import _make_progress_cb


class TestBuildProgress(unittest.TestCase):
    def test_tiles_report_their_share(self):
        import numpy as np

        class Session:
            def run(self, _outputs, feed):
                return [np.zeros((len(feed["input"]), 16, 16, 3), dtype=np.uint8)]

        seen = []
        padded = np.zeros((4, 8, 3), dtype=np.uint8)
        out = np.empty((16, 32, 3), dtype=np.uint8)
        with dml_upscaler.tile_progress(seen.append):
            dml_upscaler._run_tiles(Session(), padded, out, [(0, 0, 4, 4), (0, 4, 4, 4)],
                                    (4, 4), 0, 1, None, threading.Event())
        self.assertEqual(seen, [0.5, 1.0])

    def test_percent_follows_the_fraction_when_given(self):
        events = []

        class Emitter:
            def emit(self, kind, **fields):
                events.append(fields)

        _make_progress_cb(Emitter(), "tank", "Tank")({"current": 0, "total": 6, "fraction": 0.42, "message": "x"})
        self.assertEqual((events[0]["percent"], events[0]["total"]), (42, 6))


if __name__ == "__main__":
    unittest.main()
