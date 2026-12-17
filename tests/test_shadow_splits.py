import unittest


from shadows import exe_patches as spg  # noqa: E402


def _split(lam, near, far, i, n):
    return lam * near * (far / near) ** (i / n) + (1 - lam) * (near + (far - near) * i / n)


class SplitLambdaTests(unittest.TestCase):
    def test_cliff_wide_views_keep_splits_in_front_of_camera(self):
        # EU Cliff 23081 and 30407, before the camera-target adjustment.
        weight = spg.split_lambdas(600.0, True)[0]
        for scale, index, behind in ((1.2812, 1, -31.4), (1.54652, 2, -104.46)):
            self.assertAlmostEqual(_split(weight * scale, 0.25, 600, index, 3), behind, delta=0.01)
        for extended in (False, True):
            for weight in spg.split_lambdas(600.0, extended):
                first, second = (_split(weight, 0.25, 600, i, 3) for i in (1, 2))
                self.assertTrue(0.25 < first < second < 600)

    def test_both_camera_paths_use_preset_only_for_tuned_distances(self):
        for enabled, keep_stock in ((True, False), (True, True), (False, False)):
            settings = spg.ProxySettings(binary_patch=enabled)
            regions = spg._exe_patch_regions(settings, keep_stock_caster=True, keep_stock_distances=keep_stock)
            tuned = enabled and not keep_stock
            self.assertEqual(regions[spg.SPLIT_WEIGHT_PATCHES[0][0]], bytes.fromhex("0f1f4000" if tuned else "f30f59cf"))
            self.assertEqual(regions[spg.SPLIT_WEIGHT_PATCHES[1][0]], bytes.fromhex("f30f107b30" if tuned else "f30f597b30"))

    def test_near_cascade_uses_stable_fit_only_with_tuned_distances(self):
        # Preset byte +0x1D: bit 0 = nearest (own-vehicle) cascade, EU captures 2026-12-15.
        offsets = [offset + 0x1D for offset in spg.OFF_PATCH_C]
        for enabled, keep_stock in ((True, False), (True, True), (False, False)):
            settings = spg.ProxySettings(binary_patch=enabled)
            regions = spg._exe_patch_regions(settings, keep_stock_caster=True, keep_stock_distances=keep_stock)
            expected = b"\xff" if enabled and not keep_stock else b"\xfe"
            self.assertEqual([regions[offset] for offset in offsets], [expected] * 3)
        self.assertEqual({spg.STOCK_EXE_REGIONS[offset] for offset in offsets}, {b"\xfe"})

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
        self.assertEqual(values[:2], (600.0, 12.0))
        expected = spg.split_lambdas(600.0, settings.extend_shadow_detail)
        self.assertAlmostEqual(values[2], expected[0], places=5)
        self.assertAlmostEqual(values[3], expected[1], places=5)


if __name__ == "__main__":
    unittest.main()
