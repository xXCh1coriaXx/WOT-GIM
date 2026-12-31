"""Wet hulls: darker and glossier paint, running water, and stickers that belong to the paint below them.

Every shader of ``PBS_tank*.10.dx11.fxo`` and ``PBS_wheel_skinned.10.dx11.fxo`` that has the game's wet block gets three edits:

* its wet level, which follows how deep the tank is, and three constants for darker and glossier wet paint;
* ``wet_shading.hlsl``, compiled and inserted after the engine has blended the stickers in;
* painted tanks also get running and still drops from it, placed by the tank's own occlusion map.

Nothing depends on fixed instruction positions: registers are found from the constants around the block.
The ``.11`` effects have no wet shaders. ``PBS_tank_gdr`` has a second waterline and stays stock, and so do the ``preview`` effects.
"""

from pathlib import Path
from struct import pack, unpack

from shadows.asm_kernel import INPUT_CBUFFER, INPUT_SAMPLER, INPUT_TEXTURE, _chunks, _compile, _reflection
from shadows.shadow_kernel import _write_chunks

SOURCE = Path(__file__).with_name("wet_shading.hlsl")
VARIANTS = (
    "", "_colourised", "_crash", "_crash_colourised", "_fade", "_precise_edge", "_skin_scroll", "_skin_scroll_colourised",
    "_skinned", "_skinned_ao", "_skinned_colourised", "_skinned_crash", "_tracks", "_uvtransform_skinned", "_uvtransform_skinned_ao",
)
MEMBERS = (*(f"shaders/std_effects/PBS_tank{variant}.10.dx11.fxo" for variant in VARIANTS),
           "shaders/std_effects/PBS_wheel_skinned.10.dx11.fxo")

ADD, ENDIF, IF, INE, MAD, MAX, MOV, MUL, RET, CUSTOM_DATA = 0, 21, 31, 39, 50, 52, 54, 56, 62, 53
SATURATE, NEGATE = 1 << 13, 0x41
SAMPLES = frozenset((69, 74))  # sample, sample_b
DCL_CBUFFER, DCL_INPUT_PS, DCL_TEMPS = 89, 98, 104
DECLARATIONS = frozenset((*range(88, 107), CUSTOM_DATA, *range(143, 163)))
TEMP, INPUT, OUTPUT, LITERAL, SAMPLER, TEXTURE, CBUFFER, NULL = 0, 1, 2, 4, 6, 7, 8, 13
XYZW = (0, 1, 2, 3)
NORMAL_INPUT = 2  # of tanks; v5.w is the height
FIRST_PATCH_INPUT = 6  # v0 to v5 are the game's own inputs
# The wet line: paint is wet up to level * (WET_REACH + WET_RAGGED * dirt texture), as a share of the tank's height.
WET_REACH, WET_RAGGED = 1.2, .25
# Deep water splashes over the turret and the gun: above SPLASH_START the line rises faster than the level.
SPLASH_START, SPLASH_RISE = .22, 1.8
# Level faces hold water: from DECK_DRY on, the line there moves up to DECK_LEVEL, the roof. Shallow fords stay below it.
DECK_LEVEL, DECK_DRY, DECK_FADE = .9, .17, 5.0
DRAIN_START, DRAIN_SLOPE = .8, .45  # share of the level left on all faces once out of the water: start + slope * level
DARKEN, GLOSS, SOAK = -.4, .84, 8.0  # of soaked paint, stock -.3, .8, 10; SOAK: how easily open plates get there
WET_FADE = 4.5  # 1 / the share of the height over which wet turns to dry


def _bits(value: float) -> int:
    return unpack("<I", pack("<f", value))[0]


def _opcode(instruction) -> int:
    return instruction[0] & 0x7FF


def _parse(program: bytes) -> list[list[int]]:
    words, instructions, at = unpack(f"<{len(program) // 4}I", program), [], 2
    while at < len(words):
        size = words[at + 1] if words[at] & 0x7FF == CUSTOM_DATA else words[at] >> 24 & 0x7F
        if not size:
            raise ValueError("Invalid DXBC instruction length")
        instructions.append(list(words[at:at + size]))
        at += size
    return instructions


def _operands(instruction):
    """(token position, type, index positions, end) of each operand, also of those that index another."""
    found = []

    def read(at):
        start, token = at, instruction[at]
        at += 1
        extended = token
        while extended >> 31:
            extended = instruction[at]
            at += 1
        kind, positions = token >> 12 & 0xFF, []
        if kind == LITERAL:
            found.append((start, kind, positions, at + (1 if token & 3 == 1 else 4)))
            return found[-1][3]
        entry = len(found)
        found.append(None)
        for dimension in range(token >> 20 & 3):
            representation = token >> 22 + 3 * dimension & 7
            if representation in (1, 4):
                raise ValueError("64-bit DXBC index")
            if representation in (0, 3):
                positions.append(at)
                at += 1
            if representation in (2, 3):
                at = read(at)
        found[entry] = (start, kind, positions, at)
        return at

    at, opcode = 1, instruction[0]
    while opcode >> 31:
        opcode = instruction[at]
        at += 1
    while at < len(instruction):
        at = read(at)
    return found


def _direct(instruction):
    """The operands of an instruction without the ones that only index another."""
    direct, end = [], 0
    for operand in _operands(instruction):
        if operand[0] >= end:
            direct.append(operand)
            end = operand[3]
    return direct


def _literals(instruction) -> list[int]:
    return [word for start, kind, _, end in _direct(instruction) if kind == LITERAL for word in instruction[start + 1:end]]


def _component(token: int, channel: int) -> int:
    """The component a source operand reads for a channel: a swizzle or a single one."""
    return token >> 4 + 2 * channel & 3 if token >> 2 & 3 == 1 else token >> 4 & 3


def _target(instruction) -> tuple[int, tuple[int, ...]]:
    """Register and channels the instruction writes."""
    start, kind, positions, _ = _direct(instruction)[0]
    if kind != TEMP:
        raise ValueError("Expected a temporary register")
    return instruction[positions[0]], tuple(c for c in XYZW if instruction[start] >> 4 + c & 1)


def _move(to: int, channels, source: int, components) -> list[int]:
    """mov: component n of ``components`` goes to channel n of ``channels``; the other channels are not written."""
    swizzle = [0] * 4
    for channel, component in zip(channels, components, strict=True):
        swizzle[channel] = component
    return [MOV | 5 << 24, 0x100002 | sum(1 << 4 + c for c in channels), to,
            0x100006 | sum(c << 4 + 2 * i for i, c in enumerate(swizzle)), source]


def _only(items, what: str):
    if len(items) != 1:
        raise ValueError(f"{len(items)} places for {what}, not one")
    return items[0]


def _soak(program: bytes) -> bytes:
    """Darker and glossier wet paint that dries in the open first, by three constants of the game's own wet block."""
    def floats(*values):
        return pack(f"<{len(values)}f", *values)

    waterline = floats(5) + pack("<I", 0x4001) + floats(1)
    if program.count(floats(-.3)) != 1 or program.count(waterline) != 1:
        raise ValueError("The wet block of this shader is not the known one")
    darken, drain = program.index(floats(-.3)), program.index(waterline)
    gloss, edge = program.find(floats(.8), darken, darken + 204), program.rfind(floats(10), drain - 80, drain)
    if min(gloss, edge) < 0:
        raise ValueError("The wet block of this shader is not the known one")
    result = bytearray(program)
    for at, value in ((darken, DARKEN), (gloss, GLOSS), (edge, SOAK)):
        result[at:at + 4] = floats(value)
    return bytes(result)


def _wet_line(body, dirt_slot: int, spare: int) -> None:
    """Wet below a ragged line that follows the depth, then falls as the tank dries.

    ``spare`` keeps the dirt texture's alpha in x and the height below the line in w.

    The game wets the whole tank at half the level: its five instructions are replaced by four, on tanks by thirteen.
    """
    two = {_bits(2), _bits(-1)}
    at = _only([i for i, t in enumerate(body) if _opcode(t) == MAD and t[0] & SATURATE and two <= set(_literals(t))
                and any(kind == CBUFFER for _, kind, _, _ in _direct(t))], "the wet level")
    first, last = at - 2, at + 2
    if [_opcode(t) for t in body[first:last + 1]] != [ADD, MOV, MAD, ADD, MAD]:
        raise ValueError("The wet level of this shader is not the known one")
    level = _only([body[at][start:end] for start, kind, _, end in _direct(body[at]) if kind == CBUFFER], "the wet constant")
    height = _only([body[last][start:end] for start, kind, _, end in _direct(body[last]) if kind == INPUT], "the height")
    if level[0] >> 31 or height[0] >> 31:
        raise ValueError("Unexpected modifiers in the wet level")
    result = body[last][slice(*_direct(body[last])[0][::3])]

    def instruction(opcode, *operands):
        words = [word for operand in operands for word in operand]
        return [opcode | len(words) + 1 << 24, *words]

    def literal(value):
        return [0x4001, _bits(value)]

    # select_1 of a component: cb.z is the depth right now, cb.w the level that dries slowly
    depth = [level[0] & ~0xFFC | 0x8 | 2 << 4, *level[1:]]
    x, y, z, w = ([0x10000A | c << 4, spare] for c in XYZW)
    to_x, to_y, to_z, to_w = ([0x100002 | 16 << c, spare] for c in XYZW)
    lines = [instruction(MAX, to_y, depth, level)]
    if height[1] == NORMAL_INPUT + 3:  # tanks; wheels have another input layout and no level faces
        up = [0x10101A, NORMAL_INPUT]
        lines = [
            instruction(MAD | SATURATE, to_z, level, literal(DRAIN_SLOPE), literal(DRAIN_START)),
            instruction(MUL, to_z, z, level),
            instruction(MAX, to_y, depth, z),
            instruction(MAD | SATURATE, to_z, up, literal(6), literal(-5)),
            instruction(MAD | SATURATE, to_w, y, literal(DECK_FADE), literal(-DECK_FADE * DECK_DRY)),
            instruction(MUL, to_z, z, w),
            instruction(MAD | SATURATE, to_w, y, literal(SPLASH_RISE), literal(-SPLASH_RISE * SPLASH_START)),
            instruction(ADD, to_y, y, w),
            instruction(ADD | SATURATE, to_w, [y[0] | 1 << 31, NEGATE, y[1]], literal(DECK_LEVEL)),
            instruction(MAD, to_y, z, w, y),
        ]
    body[first:last + 1] = [
        *lines,
        instruction(MAD, to_z, x, literal(WET_RAGGED), literal(WET_REACH)),
        instruction(MAD, to_w, y, z, [height[0] | 1 << 31, NEGATE, *height[1:]]),
        instruction(MUL | SATURATE, result, w, literal(WET_FADE)),
    ]
    at = _only([i for i, t in enumerate(body[:first]) if _opcode(t) in SAMPLES
                and any(kind == TEXTURE and t[positions[0]] == dirt_slot for _, kind, positions, _ in _direct(t))][-1:], "the dirt texture")
    register, channels = _target(body[at])
    texture = next(o[0] for o in _direct(body[at]) if o[1] == TEXTURE)
    alpha = _only([c for c in channels if _component(body[at][texture], c) == 3], "the dirt texture's alpha")
    body.insert(at + 1, _move(spare, (0,), register, (alpha,)))


def _wet_paint(body):
    """Where the wet block ends and which register holds how wet the pixel is."""
    darken, minimum, finish = _bits(DARKEN), _bits(-.6), _bits(.1689)
    at = _only([i for i, t in enumerate(body) if {darken, minimum} <= set(_literals(t))], "the wet paint maths")
    operands = _direct(body[at])
    literal = _only([start for start, kind, _, _ in operands if kind == LITERAL and darken in body[at][start + 1:start + 5]], "the wet darkening")
    channel = body[at][literal + 1:literal + 5].index(darken)
    source = operands[1]
    gloss = _only([i for i, t in enumerate(body[at:at + 12], at) if finish in _literals(t)][:1], "the wet gloss maths")
    return gloss + 2, (body[at][source[2][0]], _component(body[at][source[0]], channel))


def _blended(block):
    """What the stickers are blended into: normal, albedo, gloss and metal.

    Some shaders move the paint after the wet block, so only the blending itself tells where it is.
    """
    in_place = {2: [], 3: []}
    for t in block:
        if _opcode(t) == MAD:
            register, channels = _target(t)
            start, kind, positions, _ = _direct(t)[1]
            if kind == TEMP and t[positions[0]] == register and all(_component(t[start], c) == c for c in channels):
                in_place[len(channels)].append((register, channels))
    normal = _only([_target(t) for t in block if _opcode(t) == MUL and len(_target(t)[1]) == 3], "the normal below stickers")
    register, (gloss, metal) = _only(in_place[2], "the finish below stickers")
    return normal, _only(in_place[3], "the paint below stickers"), (register, (gloss,)), (register, (metal,))


def _sticker_block(body, first: int, slot: int, offset: int):
    """First and last instruction of the blending of stickers, and the register that holds their opacity."""
    row, component = offset // 16, offset % 16 // 4
    start = _only([
        i for i, t in enumerate(body) if i > first and _opcode(t) == INE and any(
            kind == CBUFFER and [t[p] for p in positions] == [slot, row] and _component(t[token], 0) == component
            for token, kind, positions, _ in _direct(t))
    ], "the stickers")
    end, depth = start, 0
    while True:
        depth += {IF: 1, ENDIF: -1}.get(_opcode(body[end]), 0)
        if _opcode(body[end]) == ENDIF and not depth:
            break
        end += 1
    clear = body[end - 1]  # else: opacity = 0
    if _opcode(clear) != MOV or _literals(clear)[:1] != [0]:
        raise ValueError("The stickers end in another way than expected")
    register, channels = _target(clear)
    return start, end, (register, _only(channels, "the sticker opacity"))


def _relocate(snippet, temps: int, inputs: int, outputs: int):
    """Give the compiled HLSL registers of its own. Its first six inputs are already the game's."""
    reads = {}
    for instruction in snippet:
        for start, kind, positions, _ in _operands(instruction):
            if kind not in (TEMP, INPUT, OUTPUT, LITERAL, SAMPLER, TEXTURE, CBUFFER, NULL):
                raise ValueError(f"Unexpected operand type {kind} in the water shader")
            index = instruction[positions[0]] if positions else 0
            if kind == TEMP:
                instruction[positions[0]] = temps + index
            elif kind == OUTPUT or kind == INPUT and index >= FIRST_PATCH_INPUT:
                instruction[start] &= ~(0xFF << 12)
                instruction[positions[0]] = outputs + index if kind == OUTPUT else inputs + index - FIRST_PATCH_INPUT
            elif kind == CBUFFER:
                reads[index] = max(reads.get(index, 0), instruction[positions[1]] + 1)
    return reads


def _declare(declarations, snippet_declarations, constants: dict[int, int], temps: int) -> None:
    """Widen the game's declarations to what the water shader reads as well."""
    declared = {}
    for t in declarations:
        if _opcode(t) == DCL_INPUT_PS:
            declared[t[2]] = t
        elif _opcode(t) == DCL_CBUFFER and t[2] in constants:
            t[3] = max(t[3], constants.pop(t[2]))
    if constants:
        raise ValueError("The water shader reads a constant buffer that this shader does not have")
    for t in snippet_declarations:
        if _opcode(t) == DCL_INPUT_PS and t[2] < FIRST_PATCH_INPUT:
            declared[t[2]][1] |= t[1] & 0xF0
    _only([t for t in declarations if _opcode(t) == DCL_TEMPS], "the temporary registers")[1] = temps


def _snippet(registers, constants):
    offsets = constants["$Globals"][1]
    names = {"TILING": "g_detailUVTiling", "DIRT_WET": "g_dirtWetParams", "WATER_LEVEL": "g_waterLevelWS"}
    if registers[INPUT_CBUFFER, "$Globals"] or registers[INPUT_CBUFFER, "PerFrame"] != 1 or constants["PerFrame"][1]["g_time"] != 32:
        raise ValueError("Constant buffers of this shader moved")
    defines = {}
    for define, name in names.items():
        if offsets[name] % 16:
            raise ValueError(f"Unexpected offset of {name}")
        defines[define] = f"c{offsets[name] // 16}"
    # Only painted tanks have a camouflage mask, and only their second map holds occlusion in green.
    water = (INPUT_TEXTURE, "tintMap") in registers and (INPUT_TEXTURE, "excludeMaskAndAOMap") in registers
    if water:
        defines |= {
            "WATER": "1",
            "WRAP": f"s{registers[INPUT_SAMPLER, 'g_globalDirtNormalSml']}",
            "OCCLUSION": f"t{registers[INPUT_TEXTURE, 'excludeMaskAndAOMap']}",
        }
    header = "".join(f"#define {name} {value}\n" for name, value in defines.items())
    code = _chunks(_compile(header.encode("ascii") + SOURCE.read_bytes(), b"ps_5_0"))[b"SHEX"]
    return water, _parse(code)


def is_wet(stock: bytes) -> bool:
    """Whether this is a pixel shader with the game's wet block."""
    return b"SV_Target" in stock and b"g_dirtWetParams" in stock and pack("<f", -.3) in stock


def _assemble(chunks, kind: bytes, version: int, declarations, body, temps: int) -> bytes:
    words = [word for t in (*declarations, *body) for word in t]
    stats = bytearray(chunks[b"STAT"])
    stats[:8] = pack("<2I", len(body), temps)
    program, statistics = pack(f"<{len(words) + 2}I", version, len(words) + 2, *words), bytes(stats)
    name = b"SHEX" if version == 0x50 else kind
    return _write_chunks({name if key == kind else key: program if key == kind else statistics if key == b"STAT" else data
                          for key, data in chunks.items()})


def patch_wet_dxbc(stock: bytes) -> bytes:
    chunks = _chunks(stock)
    kind = b"SHEX" if b"SHEX" in chunks else b"SHDR"
    program = _soak(chunks[kind])
    instructions = _parse(program)
    split = next(i for i, t in enumerate(instructions) if _opcode(t) not in DECLARATIONS)
    declarations, body = instructions[:split], instructions[split:]
    registers, constants = _reflection(chunks[b"RDEF"])
    old_temps = next(t[1] for t in declarations if _opcode(t) == DCL_TEMPS)
    inputs, outputs = old_temps, old_temps + 6
    _wet_line(body, registers[INPUT_TEXTURE, "g_globalDirtNormalSml"], inputs + 3)
    if pack("<f", -.6) not in program:  # the shortened wet block of wheels and some _ao shaders: only the paint
        _only([t for t in declarations if _opcode(t) == DCL_TEMPS], "the temporary registers")[1] = inputs + 4
        return _assemble(chunks, kind, unpack("<I", program[:4])[0], declarations, body, inputs + 4)
    water, snippet = _snippet(registers, constants)

    wet_end, (wet, wet_channel) = _wet_paint(body)
    first, last, (opacity, opacity_channel) = _sticker_block(
        body, wet_end, registers[INPUT_CBUFFER, "PerFrame"], constants["PerFrame"][1]["g_decalsBufferEnable"])
    normal, albedo, gloss, metal = _blended(body[first:last + 1])

    temps = outputs + 3
    code = [t for t in snippet if _opcode(t) not in DECLARATIONS and _opcode(t) != RET]
    reads = _relocate(code, temps, inputs, outputs)
    temps += next(t[1] for t in snippet if _opcode(t) == DCL_TEMPS)
    _declare(declarations, [t for t in snippet if _opcode(t) in DECLARATIONS], reads, temps)

    def load(register, start, source):
        return _move(register, range(start, start + len(source[1])), *source)

    def store(target, register, start):
        return _move(*target, register, range(start, start + len(target[1])))

    new_body = [
        *body[:wet_end], _move(inputs, (3,), wet, (wet_channel,)),
        *body[wet_end:first],
        load(inputs + 4, 0, albedo), load(inputs + 5, 0, gloss), load(inputs + 5, 1, metal),
        *body[first:last + 1],
        load(inputs, 0, albedo), load(inputs + 1, 0, gloss), load(inputs + 1, 1, metal), load(inputs + 2, 0, normal),
        _move(inputs + 4, (3,), opacity, (opacity_channel,)),
        *code,
        store(albedo, outputs, 0), store(gloss, outputs + 1, 0), store(metal, outputs + 1, 1), store(normal, outputs + 2, 0),
        *body[last + 1:],
    ]
    # The inserted code is Shader Model 5. A 4.0 program is valid as 5.0, so all of them become that.
    return _assemble(chunks, kind, 0x50, declarations, new_body, temps)
