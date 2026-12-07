import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "shadows"))

import shadow_patcher_gui as spg  # noqa: E402


def _split(lam, near, far, i, n):
    return lam * near * (far / near) ** (i / n) + (1 - lam) * (near + (far - near) * i / n)


class SplitLambdaTests(unittest.TestCase):
    def test_reference_distance_is_identity(self):
        self.assertEqual(spg.split_lambdas(240.0, True), spg.EXTENDED_DETAIL_LAMBDAS)
        self.assertEqual(spg.split_lambdas(240.0, False), (spg.PATCHED_LAMBDA0, spg.PATCHED_LAMBDA1))

    def test_first_split_keeps_its_distance(self):
        for extended in (True, False):
            ref = spg.split_lambdas(240.0, extended)
            new = spg.split_lambdas(300.0, extended)
            for near in (0.1, 0.5, 2.0):
                for cascades in (3, 4):
                    for lam_ref, lam_new in zip(ref, new):
                        target = _split(lam_ref, near, 240.0, 1, cascades)
                        # Exact at the modelled 0.5 m near plane; within 3.5 % across plausible engine values.
                        self.assertAlmostEqual(_split(lam_new, near, 300.0, 1, cascades), target, delta=0.035 * target)

    def test_patch_regions_use_solved_lambdas(self):
        settings = spg.ProxySettings()
        regions = spg._exe_patch_regions(settings, keep_stock_caster=False, keep_stock_distances=False)
        values = spg.struct.unpack("<4f", regions[spg.OFF_PATCH_C[0] + 0x0C])
        self.assertEqual(values[:2], (300.0, 50.0))
        expected = spg.split_lambdas(300.0, settings.extend_shadow_detail)
        self.assertAlmostEqual(values[2], expected[0], places=5)
        self.assertAlmostEqual(values[3], expected[1], places=5)


if __name__ == "__main__":
    unittest.main()
