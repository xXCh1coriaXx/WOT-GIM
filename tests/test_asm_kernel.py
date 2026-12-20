"""The compiled scenery and reflection shaders, built from the game's own shaders when a client is installed."""

from io import BytesIO
import os
from pathlib import Path
from struct import unpack
import unittest
from unittest import mock
from zipfile import ZipFile


from shadows import asm_kernel  # noqa: E402
from shadows import build  # noqa: E402
from shadows import shadow_kernel as sk  # noqa: E402
from shadows.effect import extract_stages  # noqa: E402

PACKAGE = Path(os.environ.get("WOT_GAME_DIR", r"C:\Games\World_of_Tanks_EU_(2)")) / "res/packages/shaders.pkg"


def _stages(fxo: bytes) -> list[bytes]:
    with ZipFile(BytesIO(fxo)) as archive:
        return extract_stages(archive.read("effect"))


def _opcodes(program: bytes) -> list[int]:
    words = unpack(f"<{len(program) // 4}I", program)
    found, position = [], 2
    while position < len(words):
        token = words[position]
        found.append(token & 0x7FF)
        size = (token >> 24) & 0x7F
        position += size or words[position + 1]  # custom data blocks give their length in the next word
    return found


DERIV_COARSE = {0x0B, 0x0C, 0x7A, 0x7C}  # deriv_rtx/rty and their _coarse forms


class StageTests(unittest.TestCase):
    def test_unverified_ssr_variant_is_refused(self):
        with self.assertRaisesRegex(ValueError, "no reflection patch"):
            asm_kernel.patch_ssr_dxbc(b"", 3)

    def test_other_taa_stages_are_refused(self):
        for stage in (2, 6, 9):  # other resolve variants, the half-res scalar TAA, the input pass
            with self.assertRaisesRegex(ValueError, "no anti-aliasing patch"):
                asm_kernel.patch_taa_dxbc(b"", stage)

    def test_other_stages_are_refused(self):
        for stage in (12, 19, 31):  # lower shadow quality, and the variants the game never selects
            with self.assertRaisesRegex(ValueError, "no soft filter"):
                asm_kernel.patch_asm_dxbc(b"", stage)


@unittest.skipUnless(PACKAGE.is_file(), f"World of Tanks not found at {PACKAGE}")
def _precise_adds(program):
    words = [int.from_bytes(program[i:i + 4], "little") for i in range(0, len(program), 4)]
    at, count = 2, 0
    while at < len(words):
        opcode = words[at] & 0x7FF
        count += opcode == 0 and bool(words[at] >> 19 & 15)  # add, precise mask in bits 19-22
        at += words[at + 1] if opcode == 0x35 else words[at] >> 24 & 0x7F
    return count


class BuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with ZipFile(PACKAGE) as package:
            cls.stock = [(spec, package.read(spec.path)) for spec in build.SCENERY_SHADOW_SPECS]

    def test_only_the_six_highest_quality_stages_change(self):
        for spec, stock_fxo in self.stock:
            with self.subTest(spec.path), mock.patch("builtins.print"):
                stock, built = _stages(stock_fxo), _stages(build.build_effect(spec, stock_fxo))
                changed = {index for index, pair in enumerate(zip(stock, built, strict=True)) if pair[0] != pair[1]}
                self.assertEqual(changed, {13, 14, 15, 16, 17, 18})
                for index in changed:
                    before, after = asm_kernel._chunks(stock[index]), asm_kernel._chunks(built[index])
                    for name in (b"RDEF", b"ISGN", b"OSGN"):
                        self.assertEqual(before[name], after[name])
                    # Pixels of a 2x2 quad share their blocker search through fine derivatives. A coarse
                    # one gives both rows the same difference and the texel grid shows as dashed lines.
                    self.assertFalse(DERIV_COARSE & set(_opcodes(after[b"SHEX"])))

    def test_only_the_ssr_raymarch_and_temporal_resolve_change(self):
        spec = next(s for s in build.EFFECT_SPECS if s.patch_fn is asm_kernel.patch_ssr_dxbc)
        with ZipFile(PACKAGE) as package:
            stock = package.read(spec.path)
        before, after = _stages(stock), _stages(build.build_effect(spec, stock))
        self.assertEqual([i for i, (a, b) in enumerate(zip(before, after, strict=True)) if a != b], [2, 8])
        for shader in (before[2], after[2]):
            resolve = sk._parse_program(sk._read_chunks(shader)[b"SHDR"])[1]
            self.assertEqual(list(map(sk._opcode, resolve)).count(sk.SAMPLE_L), 11)
        program = sk._parse_program(sk._read_chunks(after[8])[b"SHDR"])[1]
        ops = list(map(sk._opcode, program))
        loop = ops[ops.index(0x30):ops.index(0x16)]  # loop .. endloop
        self.assertEqual(loop.count(sk.SAMPLE_L), 1)
        self.assertTrue(set(loop).isdisjoint({sk.DIV, 0x4B, 0x45}))  # div, sqrt, implicit sample

    def test_only_the_taa_resolve_and_output_change(self):
        specs = [s for s in build.TAA_EXPERIMENT_SPECS if s.patch_fn is asm_kernel.patch_taa_dxbc]
        self.assertEqual(len(specs), 2)
        for spec in specs:
            with self.subTest(spec.path), ZipFile(PACKAGE) as package, mock.patch("builtins.print"):
                stock = package.read(spec.path)
                before, after = _stages(stock), _stages(build.build_effect(spec, stock))
                self.assertEqual([i for i, (a, b) in enumerate(zip(before, after, strict=True)) if a != b], [1, 10])
                resolve = list(map(sk._opcode, sk._parse_program(sk._read_chunks(after[1])[b"SHDR"])[1]))
                self.assertEqual(resolve.count(sk.SAMPLE_L), 21)  # 9 colour, 6 depth, motion, 5 history

    def test_the_lean_shadow_resolves_keep_the_stock_interface(self):
        for name, expected, lean in (("dynamic_shadows", set(range(1, 17)) | {18}, {7, 18}), ("volumetric_shadows", {1}, {1})):
            specs = [s for s in build.EFFECT_SPECS if f"/{name}." in s.path]
            self.assertEqual(len(specs), 2)
            for spec in specs:
                with self.subTest(spec.path), ZipFile(PACKAGE) as package, mock.patch("builtins.print"):
                    stock = package.read(spec.path)
                    before, after = _stages(stock), _stages(build.build_effect(spec, stock))
                self.assertEqual({i for i, pair in enumerate(zip(before, after, strict=True)) if pair[0] != pair[1]}, expected)
                for index in lean:
                    old, new = asm_kernel._chunks(before[index]), asm_kernel._chunks(after[index])
                    for chunk in (b"RDEF", b"ISGN", b"OSGN"):
                        self.assertEqual(old[chunk], new[chunk])
                    # The vehicle filter must stay strict (instructions marked precise), or its edges change.
                    self.assertEqual(_precise_adds(new[b"SHEX"]) > 0, index == 7)

    def test_a_changed_vehicle_shadow_program_is_refused(self):
        with ZipFile(PACKAGE) as package:
            stock = _stages(package.read(build.EFFECT_SPECS[0].path))
        for stage, other in ((7, 8), (18, 17)):
            with self.subTest(stage), self.assertRaisesRegex(ValueError, "verified EU shader"):
                asm_kernel.patch_dynamic_dxbc(stock[other], stage)
        with self.assertRaisesRegex(ValueError, "no resolve"):
            asm_kernel.patch_volumetric_dxbc(b"", 0)

    def test_a_shader_with_other_inputs_is_refused(self):
        stock = _stages(self.stock[0][1])[17]
        with mock.patch.object(asm_kernel, "_registers", side_effect=[[("sv_position", 0, 0)], [("sv_position", 0, 1)]]):
            with self.assertRaisesRegex(ValueError, "signature"):
                asm_kernel.patch_asm_dxbc(stock, 17)


if __name__ == "__main__":
    unittest.main()
