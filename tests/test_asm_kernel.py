"""The soft scenery shadow shaders, built from the game's own shaders when a client is installed."""

from io import BytesIO
import os
from pathlib import Path
import sys
import unittest
from unittest import mock
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "shadows"))

import asm_kernel  # noqa: E402
import build  # noqa: E402
from effect import extract_stages  # noqa: E402

PACKAGE = Path(os.environ.get("WOT_GAME_DIR", r"C:\Games\World_of_Tanks_EU_(2)")) / "res/packages/shaders.pkg"


def _stages(fxo: bytes) -> list[bytes]:
    with ZipFile(BytesIO(fxo)) as archive:
        return extract_stages(archive.read("effect"))


class StageTests(unittest.TestCase):
    def test_other_stages_are_refused(self):
        for stage in (12, 19, 31):  # lower shadow quality, and the variants the game never selects
            with self.assertRaisesRegex(ValueError, "no soft filter"):
                asm_kernel.patch_asm_dxbc(b"", stage)


@unittest.skipUnless(PACKAGE.is_file(), f"World of Tanks not found at {PACKAGE}")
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

    def test_a_shader_with_other_inputs_is_refused(self):
        stock = _stages(self.stock[0][1])[17]
        with mock.patch.object(asm_kernel, "_registers", side_effect=[[("sv_position", 0, 0)], [("sv_position", 0, 1)]]):
            with self.assertRaisesRegex(ValueError, "signature"):
                asm_kernel.patch_asm_dxbc(stock, 17)


if __name__ == "__main__":
    unittest.main()
