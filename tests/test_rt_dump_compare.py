"""Synthetic WTRC comparisons; never reads the installed game or capture store."""
import io
import os
import struct
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import numpy as np
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "shadows"))
import compare_rt_dumps as rt_compare  # noqa: E402


class RenderTargetComparisonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = patch.dict(os.environ, {
            "WOT_GAME_DIR": str(self.root / "nonexistent-fake-game"),
            "WOT_GIM_DATA_DIR": str(self.root / "scratch-data"),
        })
        env.start()
        self.addCleanup(env.stop)
        (self.root / "scratch-data").mkdir()

    def dump(self, name, width, height, fmt, bpp, pixels):
        path = self.root / name
        header = struct.pack("<6I", rt_compare.WTRC_MAGIC, rt_compare.WTRC_VERSION, width, height, fmt, bpp)
        path.write_bytes(header + pixels)
        return path

    def test_exact_proxy_pair_passes_at_one_byte_per_255(self):
        before = self.dump("rt_before_d00018_o0_abcdef0123456789.wtrc", 2, 1, 87, 4,
                           bytes((20, 40, 60, 255, 0, 1, 2, 3)))
        after = self.dump("rt_after_d00018_o0_abcdef0123456789.wtrc", 2, 1, 87, 4,
                          bytes((21, 40, 60, 255, 0, 1, 2, 3)))
        original = before.read_bytes(), after.read_bytes()
        result = rt_compare.compare(before, after)
        self.assertTrue(result["passed"])
        self.assertEqual(result["channel_deltas"]["B"], 1 / 255)
        self.assertEqual(result["changed_pixels"], 0)
        self.assertEqual((before.read_bytes(), after.read_bytes()), original)

    def test_two_byte_channel_change_fails_with_exact_max_delta(self):
        before = self.dump("before.wtrc", 1, 1, 87, 4, bytes((10, 20, 30, 40)))
        after = self.dump("after.wtrc", 1, 1, 87, 4, bytes((12, 20, 30, 40)))
        result = rt_compare.compare(before, after)
        self.assertFalse(result["passed"])
        self.assertEqual(result["max_delta"], 2 / 255)
        self.assertEqual(result["changed_pixels"], 1)

    def test_unique_tagged_capture_folder_pair(self):
        self.dump("rt_before_d00018_o0_abcdef0123456789.wtrc", 1, 1, 87, 4, b"\x00\x00\x00\xff")
        self.dump("rt_after_d00018_o0_abcdef0123456789.wtrc", 1, 1, 87, 4, b"\x00\x00\x00\xff")
        before, after, label = rt_compare._select_pair(self.root)
        self.assertEqual(before.name, "rt_before_d00018_o0_abcdef0123456789.wtrc")
        self.assertEqual(after.name, "rt_after_d00018_o0_abcdef0123456789.wtrc")
        self.assertIn("draw 18", label)

    def test_folder_pair_must_be_unique_and_same_draw_shader(self):
        self.dump("rt_before_d00018_o0_abcdef0123456789.wtrc", 1, 1, 87, 4, b"\x00\x00\x00\xff")
        self.dump("rt_after_d00019_o0_abcdef0123456789.wtrc", 1, 1, 87, 4, b"\x00\x00\x00\xff")
        with self.assertRaisesRegex(ValueError, "same draw"):
            rt_compare._select_pair(self.root)

    def test_two_capture_folders_compare_post_draw_and_check_inputs(self):
        baseline = self.root / "baseline"
        candidate = self.root / "candidate"
        baseline.mkdir()
        candidate.mkdir()
        b0 = baseline / "rt_before_d00018_o0_abcdef0123456789.wtrc"
        b1 = baseline / "rt_after_d00018_o0_abcdef0123456789.wtrc"
        c0 = candidate / "rt_before_d00018_o0_1111111111111111.wtrc"
        c1 = candidate / "rt_after_d00018_o0_1111111111111111.wtrc"
        for path, pixels in ((b0, b"\x05\x06\x07\xff"), (b1, b"\x08\x09\x0a\xff"),
                              (c0, b"\x05\x06\x07\xff"), (c1, b"\x09\x09\x0a\xff")):
            header = struct.pack("<6I", rt_compare.WTRC_MAGIC, 1, 1, 1, 87, 4)
            path.write_bytes(header + pixels)
        with redirect_stdout(io.StringIO()) as output:
            code = rt_compare.main([str(baseline), str(candidate)])
        self.assertEqual(code, 0)
        self.assertIn("Pre-draw input check", output.getvalue())
        self.assertIn("Post-draw output comparison", output.getvalue())
        self.assertIn("Max |delta| B: 1/255", output.getvalue())

    def test_different_pre_draw_inputs_make_folder_comparison_inconclusive(self):
        baseline = self.root / "baseline"
        candidate = self.root / "candidate"
        baseline.mkdir()
        candidate.mkdir()
        for folder, hash_value, before_value in ((baseline, "abcdef0123456789", 0),
                                                  (candidate, "1111111111111111", 2)):
            for role, value in (("before", before_value), ("after", 3)):
                path = folder / f"rt_{role}_d00018_o0_{hash_value}.wtrc"
                path.write_bytes(struct.pack("<6I", rt_compare.WTRC_MAGIC, 1, 1, 1, 87, 4) +
                                 bytes((value, 0, 0, 255)))
        with redirect_stdout(io.StringIO()) as output:
            code = rt_compare.main([str(baseline), str(candidate)])
        self.assertEqual(code, 2)
        self.assertIn("INCONCLUSIVE", output.getvalue())

    def test_two_exact_post_files_allow_different_shader_hashes(self):
        baseline = self.dump("rt_after_d00018_o0_abcdef0123456789.wtrc", 1, 1, 87, 4, b"\x00\x00\x00\xff")
        candidate = self.dump("rt_after_d00019_o0_1111111111111111.wtrc", 1, 1, 87, 4, b"\x00\x00\x00\xff")
        with redirect_stdout(io.StringIO()) as output:
            code = rt_compare.main([str(baseline), str(candidate)])
        self.assertEqual(code, 0)
        self.assertIn("PS hashes may differ", output.getvalue())

    def test_rejects_mismatched_target_dimensions_format_and_bad_payload(self):
        a = self.dump("a.wtrc", 1, 1, 87, 4, b"\x00\x00\x00\xff")
        b = self.dump("b.wtrc", 2, 1, 87, 4, b"\x00" * 8)
        with self.assertRaisesRegex(ValueError, "width"):
            rt_compare.compare(a, b)
        c = self.dump("c.wtrc", 1, 1, 10, 8, np.array([0, 0, 0, 0], dtype="<f2").tobytes())
        with self.assertRaisesRegex(ValueError, "format"):
            rt_compare.compare(a, c)
        bad = self.root / "bad.wtrc"
        bad.write_bytes(struct.pack("<6I", rt_compare.WTRC_MAGIC, 1, 2, 2, 87, 4) + b"\x00")
        with self.assertRaisesRegex(ValueError, "payload"):
            rt_compare._read_dump(bad)

    def test_float_render_targets_use_linear_channel_values(self):
        before = self.dump("f0.wtrc", 1, 1, 54, 2, np.array([0.25], dtype="<f2").tobytes())
        after = self.dump("f1.wtrc", 1, 1, 54, 2, np.array([0.25 + 1 / 255], dtype="<f2").tobytes())
        self.assertTrue(rt_compare.compare(before, after)["passed"])


if __name__ == "__main__":
    unittest.main()
