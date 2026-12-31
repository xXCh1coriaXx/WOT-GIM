"""The wet hull shaders: which game shaders are changed, and what every one of them must keep."""

import os
import unittest
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from struct import pack, unpack
from zipfile import ZipFile

from shadows import build, wet_shading as wet
from shadows.asm_kernel import INPUT_TEXTURE, _chunks, _reflection
from shadows.effect import extract_stages

PACKAGE = Path(os.environ.get("WOT_GAME_DIR", r"C:\Games\World_of_Tanks_EU_(2)")) / "res/packages/shaders.pkg"
ADD, ELSE, IF, LD = 0, 18, wet.IF, 45
UNMOVED = (0, 1, 2)
STICKER_PAINT = ("g_decalsBuffer2", "g_decalsBuffer0")
CONSTANTS = {-.3: wet.DARKEN, .8: wet.GLOSS, 10: wet.SOAK}
WET_LEVEL = [ADD, wet.MOV, wet.MAD, ADD, wet.MAD]
TANK_LINE = [wet.MAD, wet.MUL, wet.MAX, wet.MAD, wet.MAD, wet.MUL, wet.MAD, ADD, ADD, wet.MAD, wet.MAD, wet.MAD, wet.MUL]
FLAT, STEEP = 1.0, 0.0  # vertical part of the surface normal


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


def wet_level(instructions) -> int:
    """Where the game's five instructions for the wet level start."""
    two = {wet._bits(2), wet._bits(-1)}
    at, = (i for i, t in enumerate(instructions) if wet._opcode(t) == wet.MAD and two <= set(wet._literals(t))
           and any(o[1] == wet.CBUFFER for o in wet._direct(t)))
    return at - 2


def temp_reads(t):
    """(register, component) of everything the instruction may read from temporary registers."""
    for start, kind, positions, _ in wet._operands(t):
        if kind == wet.TEMP and (start != wet._direct(t)[0][0] or wet._opcode(t) in (IF, wet.INE)):
            yield from ((t[positions[0]], wet._component(t[start], c)) for c in range(4))


def writes(t):
    operands = wet._direct(t)
    if operands and operands[0][1] == wet.TEMP and wet._opcode(t) != IF:
        register, channels = wet._target(t)
        return {(register, c) for c in channels}
    return set()


def wetness(line, depth: float, level: float, up: float, height: float, dirt: float = 0.0) -> float:
    """Run the instructions of the wet line for one pixel; anything they should not read raises a KeyError."""
    spare = wet._target(line[0])[0]
    known = {(wet.TEMP, spare, 0): dirt, (wet.INPUT, wet.NORMAL_INPUT, 1): up, (wet.INPUT, wet.NORMAL_INPUT + 3, 3): height}

    def value(t, operand, channel):
        start, kind, positions, end = operand
        if kind == wet.LITERAL:
            return unpack("<f", pack("<I", t[start + 1 if end - start == 2 else start + 1 + channel]))[0]
        component = wet._component(t[start], channel)
        found = {2: depth, 3: level}[component] if kind == wet.CBUFFER else known[kind, t[positions[0]], component]
        return -found if t[start] >> 31 and t[start + 1] == wet.NEGATE else found

    for t in line:
        target, *sources = wet._direct(t)
        register, (channel,) = wet._target(t)
        a, b, *c = (value(t, source, channel) for source in sources)
        result = {wet.MAD: lambda: a * b + c[0], wet.MUL: lambda: a * b, ADD: lambda: a + b, wet.MAX: lambda: max(a, b)}[wet._opcode(t)]()
        known[target[1], register, channel] = min(max(result, 0.0), 1.0) if t[0] & wet.SATURATE else result
    return result if not line[-1][0] & wet.SATURATE else min(max(result, 0.0), 1.0)


@unittest.skipUnless(PACKAGE.is_file(), f"World of Tanks not found at {PACKAGE}")
class WetShadingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with ZipFile(PACKAGE) as package:
            cls.stock = {member: package.read(member) for member in wet.MEMBERS}

    def test_the_manifest_holds_the_stock_effects(self):
        self.assertEqual([sha256(fxo).hexdigest() for fxo in self.stock.values()], build._CLIENT_MANIFEST["wet_tank_sha256"])

    def test_the_inserted_code_uses_the_right_registers(self):
        """All _fade and _ao shaders, which move the paint after the wet block, and every 16th of the others."""
        for member, fxo in self.stock.items():
            shaders = [blob for blob in wet_stages(fxo) if wet.pack("<f", -.6) in blob]
            for blob in shaders[::1 if "_fade" in member or "_ao" in member else 16]:
                with self.subTest(effect=member, shader=sha256(blob).hexdigest()[:8]):
                    self.check_registers(blob)

    def check_registers(self, blob):
        """Tell the registers from the textures of the stickers by name and compare them with the inserted moves."""
        chunks = _chunks(blob)
        names = {slot: key[1] for key, slot in _reflection(chunks[b"RDEF"])[0].items() if key[0] == INPUT_TEXTURE}
        loaded, blended, dirt, normal, wetness, opacity, alpha, darkened = {}, {}, None, None, None, None, None, False
        previous = []
        for t in body(blob):
            operands, opcode = wet._direct(t), wet._opcode(t)
            if opcode == LD or opcode in wet.SAMPLES:
                texture = next(o for o in operands if o[1] == wet.TEXTURE)
                name, (register, channels) = names[t[texture[2][0]]], wet._target(t)
                components = tuple(wet._component(t[texture[0]], c) for c in channels)
                if opcode == LD:
                    loaded[register] = name
                    if name == "g_decalsBuffer2":
                        alpha = register, (channels[components.index(3)],)
                elif name == "g_globalDirtNormalSml":
                    dirt = register, (channels[components.index(3)],)
            elif opcode == ELSE and alpha and opacity is None:
                opacity = next((to for to, source in moves([previous]) if source == alpha), alpha)
            elif opcode == wet.MAD and operands[3][1] == wet.TEMP and loaded.get(t[operands[3][2][0]]) in STICKER_PAINT:
                blended.setdefault(loaded[t[operands[3][2][0]]], wet._target(t))
            elif opcode == wet.MAD and wet._bits(-.6) in wet._literals(t):
                darkened = True
            elif opcode == wet.MUL and darkened and wetness is None and operands[1][1] == operands[2][1] == wet.TEMP:
                factors = [(t[o[2][0]], (wet._component(t[o[0]], wet._target(t)[1][0]),)) for o in operands[1:]]
                if len(wet._target(t)[1]) == 1 and factors[0] == factors[1]:
                    wetness = factors[0]  # the game squares it for the gloss
            elif opcode == ADD and loaded and normal is None and len(wet._target(t)[1]) == 3:
                start, _, positions, _ = operands[1]  # sticker normal minus the normal below it
                normal = t[positions[0]], tuple(wet._component(t[start], c) for c in wet._target(t)[1])
            previous = t
        register, (gloss, metal) = blended["g_decalsBuffer0"]
        expected = [blended["g_decalsBuffer2"], (register, (gloss,)), (register, (metal,))]

        inputs = next(t[1] for t in wet._parse(chunks[b"SHEX" if b"SHEX" in chunks else b"SHDR"]) if wet._opcode(t) == wet.DCL_TEMPS)
        outputs = inputs + 6
        changed = list(moves(body(wet.patch_wet_dxbc(blob))))
        results = [(outputs, UNMOVED), (outputs + 1, (0,)), (outputs + 1, (1,)), (outputs + 2, UNMOVED)]
        self.assertEqual([to for to, source in changed if source in results and to[0] < inputs], [*expected, normal])
        # The same registers go in, before the stickers (paint) and after them.
        for start in (inputs + 4, inputs):
            into = [(start, UNMOVED), (start + 1, (0,)), (start + 1, (1,))]
            self.assertEqual([source for to, source in changed if to in into], expected)
        self.assertEqual([source for to, source in changed if to == (inputs, (3,))], [wetness])
        self.assertEqual([source for to, source in changed if to == (inputs + 4, (3,))], [opacity])
        self.assertEqual([source for to, source in changed if to == (inputs + 3, (0,))], [dirt])

    def test_the_wet_line_replaces_nothing_that_is_read_later(self):
        for member, fxo in self.stock.items():
            for blob in wet_stages(fxo):
                with self.subTest(effect=member, shader=sha256(blob).hexdigest()[:8]):
                    code = body(blob)
                    start = wet_level(code)
                    end = start + len(WET_LEVEL)
                    self.assertEqual([wet._opcode(t) for t in code[start:end]], WET_LEVEL)
                    lost = set().union(*map(writes, code[start:end - 1])) - writes(code[end - 1])
                    depth = 0
                    for t in code[end:]:
                        self.assertFalse(lost & set(temp_reads(t)))
                        depth += {IF: 1, wet.ENDIF: -1}.get(wet._opcode(t), 0)
                        if not depth:
                            lost -= writes(t)

    def test_the_wet_line_of_every_tank_shader(self):
        """Fords stay below the decks, deep water reaches the gun, and level faces dry last."""
        for member, fxo in self.stock.items():
            if "wheel" in member:
                continue
            for blob in wet_stages(fxo):
                with self.subTest(effect=member, shader=sha256(blob).hexdigest()[:8]):
                    code = body(blob)
                    start = wet_level(code) + 1  # the dirt texture's alpha is copied before it
                    slots = _reflection(_chunks(blob)[b"RDEF"])[0]
                    wet._wet_line(code, slots[INPUT_TEXTURE, "g_globalDirtNormalSml"], 99)
                    line = code[start:start + len(TANK_LINE)]
                    self.assertEqual([wet._opcode(t) for t in line], TANK_LINE)
                    for up in (STEEP, FLAT):
                        self.assertEqual(wetness(line, 0, 0, up, .05), 0)       # dry tank
                        self.assertEqual(wetness(line, .15, .15, up, .5), 0)    # ford: decks, turret and gun stay dry
                        self.assertGreater(wetness(line, .47, .47, up, .8), .5)  # deep: turret and gun are wet
                    self.assertGreater(wetness(line, .15, .15, STEEP, .05), .5)  # ford: the running gear is wet
                    for level in (.45, .35, .3, .25):  # drying: never drier on a deck than on a side of the same height
                        self.assertGreaterEqual(wetness(line, 0, level, FLAT, .5), wetness(line, 0, level, STEEP, .5))
                    self.assertGreater(wetness(line, 0, .26, FLAT, .5), wetness(line, 0, .26, STEEP, .5))
                    falling = [wetness(line, 0, level / 100, STEEP, .3) for level in range(47, -1, -1)]
                    self.assertEqual(falling, sorted(falling, reverse=True))

    def test_only_painted_hulls_get_water(self):
        for name, water in (("tank_tracks", False), ("tank_colourised", True)):
            blob = wet_stages(self.stock[effect(name)])[0]
            before, after = _chunks(blob), _chunks(wet.patch_wet_dxbc(blob))
            self.assertEqual(b"excludeMaskAndAOMap" in before[b"RDEF"] and b"tintMap" in before[b"RDEF"], water)
            self.assertGreater(len(after[b"SHEX"]) - len(before.get(b"SHEX", before.get(b"SHDR"))), 5000 if water else 0)

    def test_wheels_only_get_the_wet_line_and_other_constants(self):
        for blob in wet_stages(self.stock[effect("wheel_skinned")]):
            before, after = body(blob), body(wet.patch_wet_dxbc(blob))
            start = wet_level(before)
            copy = next(i for i, (old, new) in enumerate(zip(before, after)) if old != new)
            self.assertLess(copy, start)
            self.assertEqual(wet._opcode(after.pop(copy)), wet.MOV)
            self.assertEqual([wet._opcode(t) for t in after[start:start + 4]], [wet.MAX, wet.MAD, wet.MAD, wet.MUL])
            del before[start:start + 5], after[start:start + 4]
            changes = {a: b for old, new in zip(before, after, strict=True) for a, b in zip(old, new, strict=True) if a != b}
            self.assertEqual(changes, {wet._bits(a): wet._bits(b) for a, b in CONSTANTS.items()})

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
