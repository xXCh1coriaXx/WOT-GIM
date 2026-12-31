"""The wet hull shaders: which game shaders are changed, and what every one of them must keep."""

import os
import unittest
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from shadows import build, wet_shading as wet
from shadows.asm_kernel import INPUT_TEXTURE, _chunks, _reflection
from shadows.effect import extract_stages

PACKAGE = Path(os.environ.get("WOT_GAME_DIR", r"C:\Games\World_of_Tanks_EU_(2)")) / "res/packages/shaders.pkg"
ADD, LD = 0, 45
UNMOVED = (0, 1, 2)


def effect(name: str) -> str:
    return f"shaders/std_effects/PBS_{name}.10.dx11.fxo"


def wet_stages(fxo: bytes) -> list[bytes]:
    with ZipFile(BytesIO(fxo)) as archive:
        return [blob for blob in dict.fromkeys(extract_stages(archive.read("effect"))) if wet.is_wet(blob)]


def body(blob: bytes):
    chunks = _chunks(blob)
    return [t for t in wet._parse(chunks[b"SHEX" if b"SHEX" in chunks else b"SHDR"]) if wet._opcode(t) not in wet.DECLARATIONS]


def moves(instructions):
    """((register, channels), (register, components)) of each mov between temporary registers."""
    for t in instructions:
        operands = wet._direct(t)
        if wet._opcode(t) == wet.MOV and [o[1] for o in operands] == [wet.TEMP] * 2:
            register, channels = wet._target(t)
            start, _, positions, _ = operands[1]
            yield (register, channels), (t[positions[0]], tuple(wet._component(t[start], c) for c in channels))


@unittest.skipUnless(PACKAGE.is_file(), f"World of Tanks not found at {PACKAGE}")
class WetShadingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with ZipFile(PACKAGE) as package:
            cls.stock = {member: package.read(member) for member in wet.MEMBERS}

    def test_the_manifest_holds_the_stock_effects(self):
        self.assertEqual([sha256(fxo).hexdigest() for fxo in self.stock.values()], build._CLIENT_MANIFEST["wet_tank_sha256"])

    def test_the_result_goes_back_to_what_the_stickers_were_blended_into(self):
        """Told from the textures of the stickers by name. _fade and _ao move the paint after the wet block."""
        for name in ("tank_fade", "tank_skinned_ao", "tank_colourised", "tank_tracks"):
            shaders = [blob for blob in wet_stages(self.stock[effect(name)]) if wet.pack("<f", -.6) in blob]
            for blob in shaders[::1 if name != "tank_colourised" else 8]:
                with self.subTest(effect=name, shader=sha256(blob).hexdigest()[:8]):
                    names = {slot: key[1] for key, slot in _reflection(_chunks(blob)[b"RDEF"])[0].items() if key[0] == INPUT_TEXTURE}
                    loaded, blended, normal = {}, {}, None
                    for t in body(blob):
                        operands = wet._direct(t)
                        if wet._opcode(t) == LD:
                            texture = next(o for o in operands if o[1] == wet.TEXTURE)
                            loaded[wet._target(t)[0]] = names[t[texture[2][0]]]
                        elif wet._opcode(t) == wet.MAD and operands[3][1] == wet.TEMP:
                            source = loaded.get(t[operands[3][2][0]])
                            if source in ("g_decalsBuffer2", "g_decalsBuffer0"):
                                blended.setdefault(source, wet._target(t))
                        elif loaded and normal is None and wet._opcode(t) == ADD and len(wet._target(t)[1]) == 3:
                            start, _, positions, _ = operands[1]  # sticker normal minus the normal below it
                            normal = t[positions[0]], tuple(wet._component(t[start], c) for c in wet._target(t)[1])
                    register, (gloss, metal) = blended["g_decalsBuffer0"]
                    expected = [blended["g_decalsBuffer2"], (register, (gloss,)), (register, (metal,))]

                    temps = next(t[1] for t in wet._parse(_chunks(blob)[b"SHEX" if b"SHEX" in _chunks(blob) else b"SHDR"])
                                 if wet._opcode(t) == wet.DCL_TEMPS)
                    changed = list(moves(body(wet.patch_wet_dxbc(blob))))
                    outputs = temps + 6
                    results = [(outputs, UNMOVED), (outputs + 1, (0,)), (outputs + 1, (1,)), (outputs + 2, UNMOVED)]
                    self.assertEqual([to for to, source in changed if source in results and to[0] < temps], [*expected, normal])
                    # The same registers go in, before the stickers (paint) and after them.
                    for start in (temps + 4, temps):
                        into = [(start, UNMOVED), (start + 1, (0,)), (start + 1, (1,))]
                        self.assertEqual([source for to, source in changed if to in into], expected)

    def test_only_painted_hulls_get_water(self):
        for name, water in (("tank_tracks", False), ("tank_colourised", True)):
            blob = wet_stages(self.stock[effect(name)])[0]
            before, after = _chunks(blob), _chunks(wet.patch_wet_dxbc(blob))
            self.assertEqual(b"excludeMaskAndAOMap" in before[b"RDEF"] and b"tintMap" in before[b"RDEF"], water)
            self.assertGreater(len(after[b"SHEX"]) - len(before.get(b"SHEX", before.get(b"SHDR"))), 5000 if water else 0)

    def test_wheels_only_get_other_constants(self):
        for blob in wet_stages(self.stock[effect("wheel_skinned")]):
            patched = wet.patch_wet_dxbc(blob)
            self.assertEqual(len(patched), len(blob))
            self.assertEqual(sum(a != b for a, b in zip(body(blob), body(patched), strict=True)), 4)

    def test_an_effect_builds_and_validates(self):
        path = effect("tank_tracks")
        original = self.stock[path]
        with ZipFile(BytesIO(original)) as archive:
            before = extract_stages(archive.read("effect"))
        indices = frozenset(i for i, blob in enumerate(before) if wet.is_wet(blob))
        spec = build.EffectSpec(path, sha256(original).hexdigest(), len(before), indices, indices,
                                lambda blob, _: wet.patch_wet_dxbc(blob), lambda blob, _: blob, shader_model_5=True)
        with ZipFile(BytesIO(build.build_effect(spec, original))) as archive:
            after = extract_stages(archive.read("effect"))
        self.assertEqual({i for i, (a, b) in enumerate(zip(before, after, strict=True)) if a != b}, indices)

    def test_already_patched_shaders_are_refused(self):
        blob = wet_stages(self.stock[effect("tank_colourised")])[0]
        with self.assertRaises(ValueError):
            wet.patch_wet_dxbc(wet.patch_wet_dxbc(blob))


if __name__ == "__main__":
    unittest.main()
