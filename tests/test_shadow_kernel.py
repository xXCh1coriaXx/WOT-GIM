"""The injected shadow filter, checked as instruction streams (no game files needed)."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "shadows"))

import shadow_kernel as sk  # noqa: E402


def _filter(layout, registers, bias):
    return list(sk._pcf(registers, layout.atlas_slot, layout.clamp_unit_uv, bias))


def _count(instructions, opcode):
    return sum(sk._opcode(words) == opcode for words in instructions)


class FilterTests(unittest.TestCase):
    def setUp(self):
        self.tank = _filter(sk.STOCK_LAYOUTS[7], sk.PCF_BLEND_PRIMARY_9, "compute")
        self.tree = _filter(sk.STOCK_LAYOUTS[17], sk.PCF_SINGLE_CASCADE, "none")

    def test_one_linear_tap_covers_four_texels(self):
        self.assertEqual(_count(self.tank, sk.SAMPLE_C_LZ), (sk.DYNAMIC_TAPS // 2) ** 2)
        self.assertEqual(_count(self.tree, sk.SAMPLE_C_LZ), (sk.TREE_TAPS // 2) ** 2)

    def test_pair_taps_weigh_texels_like_one_tap_per_texel(self):
        for texels in (sk.DYNAMIC_TAPS, sk.TREE_TAPS):
            for f in (0.0, 0.25, 0.7, 0.999):
                pairs = [(2 - f, 1 / (2 - f)), (1 + f, texels - 1 - 1 / (1 + f))]
                pairs[1:1] = [(2, 2 * i + 0.5) for i in range(1, texels // 2 - 1)]
                weights = [0.0] * (texels + 1)
                for weight, position in pairs:
                    texel = int(position)
                    weights[texel] += weight * (1 - (position - texel))
                    weights[texel + 1] += weight * (position - texel)
                for actual, expected in zip(weights, [1 - f] + [1] * (texels - 2) + [f, 0], strict=True):
                    self.assertAlmostEqual(actual, expected)

    def test_only_tank_edges_are_sharpened(self):
        self.assertEqual(self.tank[-1][0] & (0x7FF | sk.SATURATE), sk.MAD | sk.SATURATE)
        self.assertEqual(sk._opcode(self.tree[-1]), sk.MIN)
        self.assertEqual(_count(self.tree, sk.RSQ), 0)

    def test_tank_bounds_are_read_once_and_stay_inside_the_tile(self):
        relative = [words for words in self.tank if any(word >> 20 == 0x062 for word in words[1:])]
        self.assertEqual([sk._opcode(words) for words in relative], [sk.ADD])
        # The stock bounds are inset by 12 texels, so some margin must remain.
        for margin, size in zip(sk.BOUNDS_MARGIN, (2048, 3072)):
            self.assertLess(margin, 12 / size)

    def test_registers_fit_the_declared_temps(self):
        self.assertEqual(len({sk.SCRATCH, sk.TEXEL, sk.GRADIENT, sk.DERIVATIVE, sk.BOUNDS, sk.SECONDARY, sk.PAIR, sk.TAP}), 8)
        for program, last in ((self.tank, sk.PAIR), (self.tree, sk.TAP)):
            written = {words[2] for words in program if words[1] >> 12 == 0x100}
            self.assertEqual(max(written), last)


class NearBlendTests(unittest.TestCase):
    def _mul_sat(self, *values):
        return sk._instruction(sk.MUL | sk.SATURATE, sk._dest(3, "xyw"), sk._temp(3, "xyxw"),
                               sk._float_literal(*values))

    def test_only_the_near_cascade_distance_changes(self):
        far = self._mul_sat(1 / 7, 1 / 7, 1 / 7, 0)
        program = [far, self._mul_sat(0.25, 0.25, 0, 0.25)]
        sk._shorten_near_blend(program)
        self.assertEqual(program, [far, self._mul_sat(1, 1, 0, 1)])

    def test_an_unknown_program_is_refused(self):
        with self.assertRaisesRegex(ValueError, "blend distance"):
            sk._shorten_near_blend([self._mul_sat(1 / 7, 1 / 7, 1 / 7, 0)])


if __name__ == "__main__":
    unittest.main()
