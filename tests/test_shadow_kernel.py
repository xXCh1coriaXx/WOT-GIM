"""The injected shadow filter, checked as instruction streams (no game files needed)."""

import unittest


from shadows import shadow_kernel as sk  # noqa: E402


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

    def test_magnification_blends_to_smoothstep_without_clipping_faint_edges(self):
        # The normalized PCF result v is adjusted by strength * v*(1-v)*(2*v-1).
        v = sk._temp(*sk.PCF_BLEND_PRIMARY_9.visibility)
        row = sk._temp(sk.TEXEL, "z")
        strength = sk._temp(sk.GRADIENT, "y")
        self.assertIn(sk._instruction(sk.MAD | sk.SATURATE, sk._dest(sk.GRADIENT, "y"),
                                      strength, sk._float_literal(2), sk._float_literal(-1)), self.tank)
        self.assertEqual(self.tank[-4:], [
            sk._instruction(sk.MAD, sk._dest(sk.TEXEL, "z"), sk._neg(v), v, v),
            sk._instruction(sk.MUL, sk._dest(sk.TEXEL, "z"), row, strength),
            sk._instruction(sk.MAD, sk._dest(sk.GRADIENT, "y"), v, sk._float_literal(2), sk._float_literal(-1)),
            sk._instruction(sk.MAD | sk.SATURATE, sk._dest(*sk.PCF_BLEND_PRIMARY_9.result), row, strength, v),
        ])

    def test_secondary_filter_reuses_unconditional_derivatives(self):
        layout = sk.STOCK_LAYOUTS[7]
        regs = layout.secondary_registers
        setup = list(sk._receiver_derivatives(regs.projection, regs.depth_component))
        branch = _filter(layout, regs, "prepared")
        self.assertEqual([sk._opcode(op) for op in setup],
                         [sk.DIV, sk.DERIV_RTX, sk.DERIV_RTY, sk.DERIV_RTX, sk.DERIV_RTY])
        self.assertEqual(setup + branch, _filter(layout, regs, "compute"))
        self.assertEqual(_count(branch, sk.SAMPLE_C_LZ), 4)
        self.assertEqual(_count(branch, sk.RSQ), 1)

    def test_tank_bounds_are_read_once_and_stay_inside_the_tile(self):
        relative = [words for words in self.tank if any(word >> 20 == 0x062 for word in words[1:])]
        self.assertEqual([sk._opcode(words) for words in relative], [sk.ADD])
        # The stock bounds are inset by 12 texels, so some margin must remain.
        for margin, size in zip(sk.BOUNDS_MARGIN, (2048, 3072)):
            self.assertLess(margin, 12 / size)

    def test_bias_cap_follows_the_atlas_width(self):
        # FSR replays run the stock 2048-texel atlas without front-culled casters: a 0.5 cm cap
        # striped lit armour there. The proxy's atlases are 4096+ texels and keep the tight cap.
        limit = sk._temp(sk.DERIVATIVE, "y")
        self.assertIn(sk._instruction(sk.LT, sk._dest(sk.DERIVATIVE, "y"),
                                      sk._float_literal(1.0 / sk.SCALED_ATLAS_MIN_WIDTH), sk._temp(sk.TEXEL, "x")), self.tank)
        self.assertIn(sk._instruction(sk.MOVC, sk._dest(sk.DERIVATIVE, "y"), limit,
                                      sk._float_literal(sk.STOCK_ATLAS_BIAS_LIMIT),
                                      sk._float_literal(sk.RECEIVER_BIAS_LIMIT)), self.tank)
        self.assertIn(sk._instruction(sk.MIN, sk._dest(sk.GRADIENT, "x"), sk._temp(sk.GRADIENT, "x"), limit), self.tank)
        for width, scaled in ((2048, False), (4096, True), (6144, True), (8192, True)):
            self.assertEqual(1.0 / sk.SCALED_ATLAS_MIN_WIDTH < 1.0 / width, not scaled, width)
        self.assertGreater(sk.STOCK_ATLAS_BIAS_LIMIT, sk.RECEIVER_BIAS_LIMIT)

    def test_registers_fit_the_declared_temps(self):
        self.assertEqual(len({sk.SCRATCH, sk.TEXEL, sk.GRADIENT, sk.DERIVATIVE, sk.BOUNDS, sk.PAIR, sk.TAP}), 7)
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
        self.assertEqual(program, [far, self._mul_sat(0.5, 0.5, 0, 0.5)])

    def test_ease_only_the_distance_weights_in_each_layout(self):
        for blended in (False, True):
            with self.subTest(blended=blended):
                distance = sk._temp(1, "w") if blended else sk._temp(2, "x")
                weights = [(2, "z"), (2, "z"), (4, "z")] if blended else [(2, "x")]
                program = [self._mul_sat(0.25, 0.25, 0, 0.25)] if blended else []
                for target in weights:
                    program.append(sk._instruction(sk.ADD, sk._dest(*target), sk._neg(distance),
                                                   sk._float_literal(1)))
                sk._ease_transitions(program, blended)
                for i, target in enumerate(weights):
                    start = int(blended) + 4 * i + 1
                    curve = program[start:start + 3]
                    self.assertEqual([sk._opcode(op) for op in curve], [sk.MAD, sk.MUL, sk.MUL])
                    self.assertEqual(curve[-1][1:3], sk._dest(*target))
                    self.assertEqual(curve[0][-4:], sk._float_literal(-2) + sk._float_literal(3))

    def test_an_unknown_program_is_refused(self):
        with self.assertRaisesRegex(ValueError, "blend distance"):
            sk._shorten_near_blend([self._mul_sat(1 / 7, 1 / 7, 1 / 7, 0)])


if __name__ == "__main__":
    unittest.main()
