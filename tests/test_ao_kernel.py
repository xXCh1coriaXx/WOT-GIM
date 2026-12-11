"""The ambient occlusion patch, built from the game's own shaders when a client is installed."""

from io import BytesIO
import os
from pathlib import Path
import sys
import unittest
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "shadows"))

import ao_kernel as ak  # noqa: E402
from effect import extract_stages  # noqa: E402
import shadow_kernel as sk  # noqa: E402

PACKAGE = Path(os.environ.get("WOT_GAME_DIR", r"C:\Games\World_of_Tanks_EU_(2)")) / "res/packages/shaders.pkg"


@unittest.skipUnless(PACKAGE.is_file(), f"World of Tanks not found at {PACKAGE}")
class AmbientOcclusionTests(unittest.TestCase):
    @staticmethod
    def _program(dxbc):
        return sk._parse_program(sk._read_chunks(dxbc)[b"SHDR"])[1]

    def _slots(self, program):
        return [words[ak._resource_operand(words)] for words in program if sk._opcode(words) == sk.SAMPLE_L]

    def test_every_tap_has_a_stock_and_an_exact_read(self):
        with ZipFile(PACKAGE) as package:
            for level in ("10", "11"):
                with ZipFile(BytesIO(package.read(f"shaders/ssao/ao.{level}.dx11.fxo"))) as archive:
                    stages = extract_stages(archive.read("effect"))
                for stage, taps in ((1, 8), (2, 16), (3, 16), (4, 32)):
                    with self.subTest(level=level, stage=stage):
                        stock, patched = self._program(stages[stage]), self._program(ak.patch_ao_dxbc(stages[stage], stage))
                        before, after = self._slots(stock), self._slots(patched)
                        self.assertEqual(before.count(ak.LOW_PRECISION_DEPTH_SLOT), taps)
                        self.assertEqual(after.count(ak.LOW_PRECISION_DEPTH_SLOT), taps)
                        self.assertEqual(after.count(ak.HIERARCHICAL_Z_SLOT) - before.count(ak.HIERARCHICAL_Z_SLOT), taps)
                        # The zoom test comes first, so that every tap can use it.
                        first = next(i for i, words in enumerate(patched) if sk._opcode(words) not in ak.DECLARATIONS)
                        self.assertEqual([sk._opcode(words) for words in patched[first:first + 2]], [sk.MUL, sk.LT])

    def test_other_stages_are_refused(self):
        with self.assertRaisesRegex(ValueError, "no full-precision"):
            ak.patch_ao_dxbc(b"", 9)


if __name__ == "__main__":
    unittest.main()
