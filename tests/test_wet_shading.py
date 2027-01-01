"""The wet hull shaders: which game shaders are changed, and what every one of them must keep."""

import os
import re
import unittest
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from struct import pack, unpack, unpack_from
from types import SimpleNamespace
from zipfile import ZipFile

from shadows import build, wet_shading as wet
from shadows.asm_kernel import INPUT_CBUFFER, INPUT_TEXTURE, _chunks, _reflection
from shadows.effect import extract_stages

PACKAGE = Path(os.environ.get("WOT_GAME_DIR", r"C:\Games\World_of_Tanks_EU_(2)")) / "res/packages/shaders.pkg"
ADD, ELSE, IF, LD = 0, 18, wet.IF, 45
UNMOVED = (0, 1, 2)
STICKER_PAINT = ("g_decalsBuffer2", "g_decalsBuffer0")
WET_LEVEL = [ADD, wet.MOV, wet.MAD, ADD, wet.MAD]
FLAT, SLOPE, STEEP = 1.0, .8, 0.0  # vertical part of the surface normal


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


def wetness(line, depth: float, level: float, up: float, height: float, dirt: float = 0.0, game: float = 0.0, since: float = 0.0) -> float:
    """Run the instructions of the wet line for one pixel; anything they should not read raises a KeyError."""
    spare = wet._target(line[0])[0]
    known = {(wet.TEMP, spare, 0): dirt, (wet.INPUT, wet.NORMAL_INPUT, 1): up}
    known.update({(wet.TEMP, *at): game for at in writes(line[-1])})
    for t in line:
        for start, kind, positions, _ in wet._direct(t)[1:]:
            if kind == wet.INPUT and t[positions[0]] != wet.NORMAL_INPUT:
                known.update({(kind, t[positions[0]], c): height for c in range(4)})

    def value(t, operand, channel):
        start, kind, positions, end = operand
        if kind == wet.LITERAL:
            return unpack("<f", pack("<I", t[start + 1 if end - start == 2 else start + 1 + channel]))[0]
        component = wet._component(t[start], channel)
        if kind == wet.CBUFFER:
            found = round(since * 1024) | 1 << 26 if wet._opcode(t) == wet.AND else {2: depth, 3: level}[component]
        else:
            found = known[kind, t[positions[0]], component]
        if t[start] >> 31 and t[start + 1] != wet.NEGATE:
            raise ValueError("Unexpected modifier in the wet line")
        return -found if t[start] >> 31 else found

    for t in line:
        target, *sources = wet._direct(t)
        register, (channel,) = wet._target(t)
        a, b, *c = (*(value(t, source, channel) for source in sources), None)
        result = {wet.MAD: lambda: a * b + c[0], wet.MUL: lambda: a * b, ADD: lambda: a + b, wet.MAX: lambda: max(a, b),
                  wet.AND: lambda: a & wet._bits(b), wet.UTOF: lambda: float(a)}[wet._opcode(t)]()
        known[target[1], register, channel] = min(max(result, 0.0), 1.0) if t[0] & wet.SATURATE else result
    return result


def saturate(x: float) -> float:
    return min(max(x, 0.0), 1.0)


def smoothstep(low: float, high: float, x: float) -> float:
    share = saturate((x - low) / (high - low))
    return share * share * (3 - 2 * share)


def hlsl(start: str, end: str, result: str, **inputs) -> float:
    """Run the plain arithmetic between two places of the shader."""
    source = wet.SOURCE.read_text(encoding="utf-8")
    names = {name: float(value) for name, value in re.findall(r"#define (\w+) ([\d.]+)\b", source)}
    names |= {name: getattr(wet, name) for name in re.findall(r"\b[A-Z]+_[A-Z]+\b", source) if isinstance(getattr(wet, name, None), float)}
    names |= {"saturate": saturate, "smoothstep": smoothstep, "max": max, **inputs}
    code = source[source.index(start):]
    for line in code[:code.index(end)].splitlines():
        line = re.sub(r"^float ", "", line.split("//")[0].strip())
        for statement in re.split(r"[;,] (?=\w+ =)|;", line):
            exec(statement, names)
    return names[result]


def below(depth: float, level: float, up: float, height: float, dirt: float = 0.0) -> float:
    """How far a place of the hull lies below its wet line, as a share of the tank's height."""
    pixel = SimpleNamespace(N=SimpleNamespace(y=up), below=SimpleNamespace(x=dirt, y=height), world=SimpleNamespace(y=0))
    return hlsl("    // The wet line follows the depth, splashes", "    [branch]", "below", i=pixel,
                dirtWet=SimpleNamespace(z=depth, w=level), waterLevel=SimpleNamespace(x=0))


def guessed_age(depth: float, level: float) -> float:
    """Seconds since the tank left the water, as the shader guesses them without the proxy."""
    return hlsl("        // No proxy: guess", "    }", "since", dirtWet=SimpleNamespace(z=depth, w=level), pow=pow)


def after(seconds: float, name: str) -> float:
    """What the hull shows that long after a place came out of the water: its dryness, or the share of streams or trickles."""
    place = {"ageAt": lambda _: seconds, "i": SimpleNamespace(below=SimpleNamespace(y=.3))}
    if name in ("dryness", "pour"):
        return hlsl("    // Out of the water it first pours off", "    // Low parts were", name, **place)
    return hlsl("        float streams =", "        [branch] if (streams", name, age=seconds, dryness=after(seconds, "dryness"), source=0)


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
        # The same registers go in, before the stickers (only the finish) and after them.
        for start, sources in ((inputs + 4, expected[1:]), (inputs, expected)):
            into = [(start, UNMOVED), (start + 1, (0,)), (start + 1, (1,))]
            self.assertEqual([source for to, source in changed if to in into], sources)
        self.assertEqual([source for to, source in changed if to == (inputs, (3,))], [wetness])
        self.assertEqual([source for to, source in changed if to == (inputs + 4, (3,))], [opacity])
        self.assertEqual([source for to, source in changed if to == (inputs + 3, (0,))], [dirt])

    def short_line(self, blob):
        """The line added to a shader with a shortened wet block, in which nothing else may change."""
        before, after = body(blob), body(wet.patch_wet_dxbc(blob))
        copy = next(i for i, (old, new) in enumerate(zip(before, after)) if old != new)
        start = wet_level(before) + len(WET_LEVEL)
        self.assertLess(copy, start)
        self.assertEqual(wet._opcode(after.pop(copy)), wet.MOV)
        line = after[start:start + len(after) - len(before)]
        self.assertEqual(before, after[:start] + after[start + len(line):])
        registers, constants = _reflection(_chunks(blob)[b"RDEF"])
        level = registers[INPUT_CBUFFER, "$Globals"], constants["$Globals"][1]["g_dirtWetParams"] // 16
        clock = level[0], wet.age_offset(constants["$Globals"][1]) // 16
        self.assertEqual({tuple(t[p] for p in o[2]) for t in line for o in wet._direct(t) if o[1] == wet.CBUFFER}, {level, clock})
        self.assertEqual(wet._target(line[-1]), wet._target(before[start - 1]))
        return line

    def test_short_wet_blocks_get_a_wet_line_and_keep_the_game_s_level(self):
        for member, fxo in self.stock.items():
            for blob in filter(wet._short, wet_stages(fxo)):
                with self.subTest(effect=member, shader=sha256(blob).hexdigest()[:8]):
                    line = self.short_line(blob)
                    self.assertEqual(wetness(line, 0, 0, STEEP, .05), 0)
                    self.assertGreater(wetness(line, .15, .15, STEEP, .05), .5)
                    self.assertEqual(wetness(line, .15, .15, STEEP, .5), 0)
                    self.assertEqual(wetness(line, .47, .47, STEEP, .9), 0)  # high up the game's own level is all there is
                    self.assertAlmostEqual(wetness(line, .47, .47, STEEP, .9, game=.4), .4)
                    self.assertGreaterEqual(wetness(line, 0, 0, STEEP, .05, game=.4), .4)
                    self.assertAlmostEqual(wetness(line, 0, .47, STEEP, .9, game=.4, since=10), .4)
                    self.assertAlmostEqual(wetness(line, 0, .47, STEEP, .9, game=.4, since=20), .2)
                    self.assertEqual(wetness(line, 0, .47, STEEP, .05, game=.4, since=26.01), 0)

    def test_the_wet_line_of_the_hull(self):
        """Fords stay below the decks, deep water reaches the gun, and level faces dry last."""
        for up in (STEEP, FLAT):
            self.assertLessEqual(below(0, 0, up, .05), 0)       # dry tank
            self.assertLess(below(.15, .15, up, .5), 0)         # ford: decks, turret and gun stay dry
            self.assertGreater(below(.47, .47, up, .8), 0)      # deep: turret and gun are wet
        self.assertGreater(below(.15, .15, STEEP, .05), 0)      # ford: the running gear is wet
        for level in (.45, .35, .3, .25):  # drying: never drier on a deck than on a side of the same height
            self.assertGreaterEqual(below(0, level, FLAT, .5), below(0, level, STEEP, .5))
        self.assertGreater(below(0, .26, FLAT, .5), below(0, .26, STEEP, .5))
        self.assertEqual(below(0, .26, SLOPE, .5), below(0, .26, STEEP, .5))  # not a deck
        self.assertLess(below(0, .2, STEEP, .2), below(.2, .2, STEEP, .2))    # out of the water
        self.assertGreater(below(.15, .15, STEEP, .19, dirt=1), below(.15, .15, STEEP, .19))
        falling = [below(0, level / 100, STEEP, .3) for level in range(47, -1, -1)]
        self.assertEqual(falling, sorted(falling, reverse=True))

    def test_wheels_and_tracks_get_the_short_version(self):
        sizes = {}
        for name in ("tank", "tank_colourised", "tank_skinned_colourised", "tank_skinned", "tank_tracks"):
            blob, chassis = wet_stages(self.stock[effect(name)])[0], wet.is_chassis(effect(name))
            sizes[name] = chassis, len(body(wet.patch_wet_dxbc(blob, chassis))) - len(body(blob))
        self.assertEqual([chassis for chassis, _ in sizes.values()], [False, False, False, True, True])
        self.assertLess(max(size for chassis, size in sizes.values() if chassis),
                        min(size for chassis, size in sizes.values() if not chassis) / 3)

    def test_the_water_shader_reads_what_it_is_given(self):
        """Components read of the six inputs the patch fills, in the order of ``patch_wet_dxbc``."""
        rdef = _chunks(wet_stages(self.stock[effect("tank_colourised")])[0])[b"RDEF"]
        snippet = wet._snippet(*_reflection(rdef), wet.free_places(rdef), chassis=False)
        read = {}
        for t in snippet:
            if wet._opcode(t) in wet.DECLARATIONS:
                continue
            channels = [c for c in range(4) if t[wet._direct(t)[0][0]] >> 4 + c & 1] if wet._direct(t) else []
            for start, kind, positions, _ in wet._direct(t)[1:]:
                if kind == wet.INPUT and t[positions[0]] >= wet.FIRST_PATCH_INPUT:
                    read.setdefault(t[positions[0]] - wet.FIRST_PATCH_INPUT, set()).update(wet._component(t[start], c) for c in channels)
        every = {0, 1, 2, 3}  # finish and normal are copied whole, the patch stores only what it filled
        self.assertEqual(read, {0: every, 1: every, 2: every, 3: {0, 1}, 4: {3}, 5: {0, 1}})

    def test_without_the_proxy_the_time_since_the_water_comes_from_the_level(self):
        ages = [guessed_age(0, level / 100) for level in range(76, 0, -1)]
        self.assertEqual(ages[0], 0)
        self.assertEqual(ages, sorted(ages))
        self.assertGreater(ages[-1], 66)                    # dry in the end
        self.assertLess(guessed_age(0, .74), 2)             # climbing out
        for speed_bonus in (.026, .043, .069):              # 3, 5 and 8 m/s: no step when the depth jumps to 0
            self.assertEqual(guessed_age(speed_bonus, .74), guessed_age(0, .74))
        for depth in (.1, .2, .47, 1):
            self.assertEqual(guessed_age(depth, depth), 0)  # standing in water
            self.assertEqual(guessed_age(depth, .49), 0)    # dried a while, then into a ford

    def test_water_runs_off_as_a_sheet_then_in_streams_then_in_trickles(self):
        for seconds, streams, trickles in ((.3, 0, 0), (1.5, 1, 0), (4, 0, 1), (12, 0, 1)):
            with self.subTest(seconds=seconds):
                self.assertEqual((after(seconds, "streams") > .2, after(seconds, "trickles") > .1), (streams, trickles))
        self.assertGreater(after(4, "trickles"), 2 * after(20, "trickles"))
        self.assertEqual(after(26, "trickles"), 0)
        for name in ("streams", "trickles"):                # blends, never switches: no frame at 60 FPS changes much
            shares = [after(frame / 60, name) for frame in range(600)]
            self.assertLess(max(abs(b - a) for a, b in zip(shares, shares[1:])), .03)

    def test_soaked_paint_dries_after_the_streams(self):
        dryness = [after(seconds, "dryness") for seconds in range(0, 70)]
        self.assertEqual(dryness, sorted(dryness))
        self.assertEqual((dryness[4], dryness[25] < 1, dryness[26]), (0, True, 1))
        self.assertEqual((after(0, "pour"), after(2, "pour")), (1, 0))

    def test_the_shader_only_reads_the_two_levels_of_the_wetness(self):
        """The game and the track mud option change x and y of ``g_dirtWetParams``."""
        self.assertEqual(set(re.findall(r"dirtWet\.(\w+)", wet.SOURCE.read_text(encoding="utf-8"))), {"z", "w"})

    def test_vertex_shaders_pass_on_the_place_on_the_tank(self):
        with ZipFile(BytesIO(self.stock[effect("tank_colourised")])) as archive:
            stages = [blob for blob in dict.fromkeys(extract_stages(archive.read("effect"))) if wet.has_place(blob)]
        self.assertTrue(stages)
        for blob in stages:
            before, after = body(blob), body(wet.patch_vertex_dxbc(blob))
            added = len(after) - len(before)
            self.assertEqual(after[:len(before) - 1] + after[-1:], before)
            written = [(t[2], t[1] >> 4 & 15) for t in after[len(before) - 1:-1] if wet._direct(t)[0][1] == wet.OUTPUT]
            self.assertEqual((added, written), (6, [(wet.PLACE[number], 8) for number in (1, 2, 3, 5)]))

    def test_the_place_of_the_time_since_the_water_is_free_in_every_effect(self):
        for member in wet.MEMBERS:
            with ZipFile(BytesIO(self.stock[member])) as archive:
                stages = list(dict.fromkeys(extract_stages(archive.read("effect"))))
            pixel = [blob for blob in stages if wet.is_wet(blob)]
            vertex = [blob for blob in stages if wet.has_place(blob)] if "wheel" not in member else []
            places = set()
            for blob in pixel + vertex:
                size, offsets = _reflection(_chunks(blob)[b"RDEF"])[1]["$Globals"]
                free = wet.free_places(_chunks(blob)[b"RDEF"])
                self.assertNotIn(wet.age_offset(offsets), free)
                places.add((size, wet.age_offset(offsets), offsets.get("g_world", 0), *free))
            with self.subTest(effect=member):
                self.assertEqual(len(places), 1)
                for blob in vertex[:1]:
                    self.assertEqual({unpack_from("<9I", _chunks(wet.patch_vertex_dxbc(blob))[wet.AGE_CHUNK])}, places)

    def test_effects_build_and_validate(self):
        for path in (effect("tank_tracks"), effect("tank_colourised"), effect("wheel_skinned")):
            with self.subTest(effect=path):
                original = self.stock[path]
                spec = build._wet_tank_spec(path, original, wet.patch_wet_dxbc, wet.patch_vertex_dxbc)
                with ZipFile(BytesIO(original)) as archive:
                    before = extract_stages(archive.read("effect"))
                with ZipFile(BytesIO(build.build_effect(spec, original))) as archive:
                    after = extract_stages(archive.read("effect"))
                changed = {i for i, blob in enumerate(before) if wet.is_wet(blob) or "wheel" not in path and wet.has_place(blob)}
                self.assertEqual({i for i, (a, b) in enumerate(zip(before, after, strict=True)) if a != b}, changed)

    def test_already_patched_shaders_are_refused(self):
        blob = wet_stages(self.stock[effect("tank_colourised")])[0]
        with self.assertRaises(ValueError):
            wet.patch_wet_dxbc(wet.patch_wet_dxbc(blob))


if __name__ == "__main__":
    unittest.main()
