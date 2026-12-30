"""The wet hull shaders: which game shaders are changed, and what every one of them must keep."""

import os
import unittest
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from shadows import build, wet_shading
from shadows.asm_kernel import _chunks
from shadows.effect import extract_stages

PACKAGE = Path(os.environ.get("WOT_GAME_DIR", r"C:\Games\World_of_Tanks_EU_(2)")) / "res/packages/shaders.pkg"
STICKERS_AND_PAINT, PAINTED, SHORTENED = "_tracks", "_colourised", "_skinned_ao"


def stages(fxo: bytes) -> list[bytes]:
    with ZipFile(BytesIO(fxo)) as archive:
        return extract_stages(archive.read("effect"))


@unittest.skipUnless(PACKAGE.is_file(), f"World of Tanks not found at {PACKAGE}")
class WetShadingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with ZipFile(PACKAGE) as package:
            cls.stock = {variant: package.read(member) for variant, member in zip(wet_shading.VARIANTS, wet_shading.MEMBERS)}

    def test_the_manifest_holds_the_stock_effects(self):
        self.assertEqual([sha256(fxo).hexdigest() for fxo in self.stock.values()], build._CLIENT_MANIFEST["wet_tank_sha256"])

    def test_each_kind_of_shader_keeps_its_interface_and_only_painted_hulls_get_water(self):
        for variant, water in ((STICKERS_AND_PAINT, False), (PAINTED, True), (SHORTENED, False)):
            wet = [blob for blob in dict.fromkeys(stages(self.stock[variant])) if wet_shading.is_wet(blob)]
            for blob in (wet[0], wet[-1]):
                with self.subTest(variant=variant):
                    before, after = _chunks(blob), _chunks(wet_shading.patch_wet_dxbc(blob))
                    for name in (b"RDEF", b"ISGN", b"OSGN"):
                        self.assertEqual(after[name], before[name])
                    self.assertEqual(b"excludeMaskAndAOMap" in before[b"RDEF"] and b"tintMap" in before[b"RDEF"], water)
                    program = next(after[name] for name in (b"SHEX", b"SHDR") if name in after)
                    stock_program = next(before[name] for name in (b"SHEX", b"SHDR") if name in before)
                    self.assertGreater(len(program) - len(stock_program), 1500 if water else -1)

    def test_an_effect_builds_and_validates(self):
        path = wet_shading.MEMBERS[wet_shading.VARIANTS.index(STICKERS_AND_PAINT)]
        original = self.stock[STICKERS_AND_PAINT]
        before = stages(original)
        wet = frozenset(i for i, blob in enumerate(before) if wet_shading.is_wet(blob))
        spec = build.EffectSpec(path, sha256(original).hexdigest(), len(before), wet, wet,
                                lambda blob, _: wet_shading.patch_wet_dxbc(blob), lambda blob, _: blob, shader_model_5=True)
        after = stages(build.build_effect(spec, original))
        self.assertEqual({i for i, (a, b) in enumerate(zip(before, after, strict=True)) if a != b}, wet)

    def test_other_and_already_patched_shaders_are_refused(self):
        blob = next(blob for blob in stages(self.stock[PAINTED]) if wet_shading.is_wet(blob))
        with self.assertRaises(ValueError):
            wet_shading.patch_wet_dxbc(wet_shading.patch_wet_dxbc(blob))


if __name__ == "__main__":
    unittest.main()
