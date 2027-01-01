"""Wet tanks: soaked paint with running water and drops low on the hull, and stickers that belong to the paint below them.

Every pixel shader of ``PBS_tank*.10.dx11.fxo`` and ``PBS_wheel_skinned.10.dx11.fxo`` that has the game's wet block gets one of two edits:

* ``wet_shading.hlsl``, compiled and inserted after the engine has blended the stickers in. The game's own wet paint stays
  below it. Wheels and tracks get a short version;
* shaders with a shortened wet block: only a wet level that follows how deep the tank is.

The water needs the place on the tank, which pixel shaders do not know. Four outputs of the vertex shaders of tanks have
a free component: ``patch_vertex_dxbc`` puts the vertex's own position there and how far it faces the side.

Nothing depends on fixed instruction positions: registers are found from the constants around the block.
The ``.11`` effects have no wet shaders. ``PBS_tank_gdr`` has a second waterline and stays stock, and so do the ``preview`` effects.
"""

from pathlib import Path
from struct import pack, pack_into, unpack, unpack_from

from shadows.asm_kernel import INPUT_CBUFFER, INPUT_SAMPLER, INPUT_TEXTURE, _chunks, _compile, _reflection
from shadows.shadow_kernel import _write_chunks

SOURCE = Path(__file__).with_name("wet_shading.hlsl")
VARIANTS = (
    "", "_colourised", "_crash", "_crash_colourised", "_fade", "_precise_edge", "_skin_scroll", "_skin_scroll_colourised",
    "_skinned", "_skinned_ao", "_skinned_colourised", "_skinned_crash", "_tracks", "_uvtransform_skinned", "_uvtransform_skinned_ao",
)
MEMBERS = (*(f"shaders/std_effects/PBS_tank{variant}.10.dx11.fxo" for variant in VARIANTS),
           "shaders/std_effects/PBS_wheel_skinned.10.dx11.fxo")

ADD, AND, ENDIF, IF, INE, MAD, MAX, MOV, MUL, RET, UTOF, CUSTOM_DATA = 0, 1, 21, 31, 39, 50, 52, 54, 56, 62, 86, 53
SATURATE, NEGATE = 1 << 13, 0x41
SAMPLES = frozenset((69, 74))  # sample, sample_b
DCL_CBUFFER, DCL_INPUT_PS, DCL_OUTPUT, DCL_TEMPS = 89, 98, 101, 104
DECLARATIONS = frozenset((*range(88, 107), CUSTOM_DATA, *range(143, 163)))
TEMP, INPUT, OUTPUT, LITERAL, SAMPLER, TEXTURE, CBUFFER, NULL = 0, 1, 2, 4, 6, 7, 8, 13
XYZW = (0, 1, 2, 3)
NORMAL_INPUT = 2  # of tanks; v5.w is the height
FIRST_PATCH_INPUT = 7  # v0 to v6 are the game's own inputs
# Outputs of the vertex shaders, {TEXCOORD: register}, whose w carries the place on the tank and the x of its normal.
PLACE = {1: 2, 2: 3, 3: 4, 5: 6}
# The wet line: paint is wet up to level * (WET_REACH + WET_RAGGED * dirt texture), as a share of the tank's height.
WET_REACH, WET_RAGGED, WET_TOP = 1.5, .25, .66
# Deep water splashes over the turret and the gun: above SPLASH_START the line rises faster than the level.
SPLASH_START, SPLASH_RISE = .22, .7
# Level faces hold water: from DECK_DRY on, the line there moves up to DECK_LEVEL, the roof. Shallow fords stay below it.
DECK_LEVEL, DECK_DRY, DECK_FADE = .9, .17, 5.0
DRAIN_START, DRAIN_SLOPE = .8, .45  # share of the level left on all faces once out of the water: start + slope * level
DRY_ENDS, DRY_FADE = 26.0, 12.0  # seconds out of the water until a tank is dry, and over which the game's own wet paint fades
DARKEN = -.3  # the game's own, to find its wet paint
AGE_CHUNK = b"WGWA"  # in the patched vertex shaders, for proxy/wet_age.cpp: size of $Globals, then where the time goes, the tank's matrix is and the tilt goes
WET_FADE = 14.0  # 1 / the share of the height over which wet turns to dry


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


def _wet_line(body, dirt_slot: int, spare: int, short: bool, age: int) -> None:
    """Wet below a ragged line that follows the depth, then falls as the tank dries.

    ``spare`` keeps the dirt texture's alpha in x, the height in y and the height below the line in w.

    The game wets the whole tank at half the level and lets it fade evenly. That stays the least: paint is wet where either says so.
    Both end with the time in $Globals at ``age``, which is 0 without the proxy.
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
    register, channels = _target(body[last])
    line = [0x10000A | _only(channels, "the wet line") << 4, register]

    def instruction(opcode, *operands):
        words = [word for operand in operands for word in operand]
        return [opcode | len(words) + 1 << 24, *words]

    def literal(value):
        return [0x4001, _bits(value)]

    # select_1 of a component: cb.z is the depth right now, cb.w the level that dries slowly
    depth = [level[0] & ~0xFFC | 0x8 | 2 << 4, *level[1:]]
    x, y, z, w = ([0x10000A | c << 4, spare] for c in XYZW)
    to_x, to_y, to_z, to_w = ([0x100002 | 16 << c, spare] for c in XYZW)
    clock = [level[0], level[1], age // 16]  # its w, like the level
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
    dry = [
        instruction(AND, to_z, clock, [0x4001, 0x3FFFF]),
        instruction(UTOF, to_z, z),
        instruction(MAD | SATURATE, to_z, z, literal(-1 / 1024 / DRY_FADE), literal(DRY_ENDS / DRY_FADE)),
        instruction(MUL, result, line, z),
    ]
    body[last + 1:last + 1] = [*dry, instruction(MOV, to_y, height)] if not short else [
        *lines,
        instruction(MAD, to_z, x, literal(WET_RAGGED), literal(WET_REACH)),
        instruction(MAD, to_w, y, z, [height[0] | 1 << 31, NEGATE, *height[1:]]),
        instruction(MUL | SATURATE, to_z, w, literal(WET_FADE)),
        instruction(MAD | SATURATE, to_y, height, literal(-5), literal(5 * WET_TOP)),
        instruction(MUL, to_z, z, y),
        instruction(MAX, result, line, z),
        *dry,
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
    """Give the compiled HLSL registers of its own. Its first seven inputs are already the game's."""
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


def age_offset(offsets) -> int:
    """Four bytes of $Globals that the game leaves free. The proxy (proxy/wet_age.cpp) writes there how long the tank is out of the water."""
    offset = offsets["g_dirtWetParams"] + 44
    if offset % 16 != 12 or offset in offsets.values() or offsets.get("g_dirtLevel") != offset - 4:
        raise ValueError("The gap for the time since the water is gone")
    return offset


def free_places(rdef: bytes) -> tuple[int, ...]:
    """The first six gaps of four bytes in $Globals, for how the tank tilted lately. The proxy fills them too."""
    count, at = unpack_from("<2I", rdef)
    entry = 40 if rdef[28:32] == b"RD11" else 24
    for buffer in range(at, at + 24 * count, 24):
        name, variables, first, size = unpack_from("<4I", rdef, buffer)
        if rdef[name:rdef.index(0, name)] == b"$Globals":
            taken = set()
            for variable in range(first, first + entry * variables, entry):
                _, start, length = unpack_from("<3I", rdef, variable)
                taken.update(range(start // 4, (start + length + 3) // 4))
            free = [4 * i for i in range(size // 4) if i not in taken]
            if len(free) < 7:       # the last one is for the time
                raise ValueError("No room for the tilt of the tank")
            return tuple(free[:6])
    raise ValueError("This shader has no $Globals")


def _snippet(registers, constants, places, chassis: bool):
    offsets = constants["$Globals"][1]
    names = {"DIRT_WET": "g_dirtWetParams", "WATER_LEVEL": "g_waterLevelWS"}
    if registers[INPUT_CBUFFER, "$Globals"] or registers[INPUT_CBUFFER, "PerFrame"] != 1 or constants["PerFrame"][1]["g_time"] != 32 \
            or constants["PerFrame"][1]["g_sunLight"] != 544 or constants["PerView"][1]["g_cameraPos"] != 1040:
        raise ValueError("Constant buffers of this shader moved")
    defines = {name: globals()[name] for name in (
        "WET_REACH", "WET_RAGGED", "WET_TOP", "WET_FADE", "SPLASH_START", "SPLASH_RISE", "DECK_LEVEL", "DECK_DRY", "DECK_FADE",
        "DRAIN_START", "DRAIN_SLOPE", "DRY_ENDS", "DRY_FADE")}
    for define, name in names.items():
        if offsets[name] % 16:
            raise ValueError(f"Unexpected offset of {name}")
        defines[define] = f"c{offsets[name] // 16}"
    defines["WET_AGE"] = f"c{age_offset(offsets) // 16}"
    defines |= {f"WET_WAY{i}": f"c{place // 16}.{'xyzw'[place % 16 // 4]}" for i, place in enumerate(places)}
    if "g_world" not in offsets:
        defines["TURRET"] = 1       # skinned effects draw turrets and guns
    defines["VIEW"] = f"b{registers[INPUT_CBUFFER, 'PerView']}"
    defines |= {"WATER_MAP": f"t{registers[INPUT_TEXTURE, 'g_globalDirtNormalSml']}", "WRAP": f"s{registers[INPUT_SAMPLER, 'g_globalDirtNormalSml']}"}
    if (INPUT_TEXTURE, "excludeMaskAndAOMap") in registers:
        defines["OCCLUSION"] = f"t{registers[INPUT_TEXTURE, 'excludeMaskAndAOMap']}"
    if "g_detailUVTiling" in offsets:
        defines["TILING"] = f"c{offsets['g_detailUVTiling'] // 16}"
    if chassis:
        defines["CHASSIS"] = 1
    header = "".join(f"#define {name} {value}\n" for name, value in defines.items())
    code = _chunks(_compile(header.encode("ascii") + SOURCE.read_bytes(), b"ps_5_0"))[b"SHEX"]
    return _parse(code)


def _signature(chunk: bytes):
    """(name and number, register, where its component mask is) of each input or output."""
    for at in range(8, 8 + 24 * unpack_from("<I", chunk)[0], 24):
        name, number, _, _, register = unpack_from("<5I", chunk, at)
        yield chunk[name:chunk.index(0, name)].decode() + str(number), register, at + 20


def _widen(chunk: bytes, *, read: bool) -> bytes:
    """A signature in which the four places also have a w. Of inputs its second mask says what is read, of outputs what is not written."""
    result, left = bytearray(chunk), {f"TEXCOORD{number}": register for number, register in PLACE.items()}
    for name, register, mask in _signature(chunk):
        if name in left:
            if left.pop(name) != register or chunk[mask] != 7:
                raise ValueError(f"Unexpected {name} of this shader")
            pack_into("<2B", result, mask, 15, chunk[mask + 1] | 8 if read else chunk[mask + 1] & 7)
    if left:
        raise ValueError("This shader does not pass the normal on")
    return bytes(result)


def has_place(stock: bytes) -> bool:
    """Whether this is a vertex shader that draws what the wet pixel shaders shade."""
    chunks = _chunks(stock)
    program = chunks.get(b"SHEX") or chunks.get(b"SHDR")
    if unpack_from("<I", program)[0] >> 16 != 1:
        return False
    outputs = {name: register for name, register, _ in _signature(chunks[b"OSGN"])}
    return "TEXCOORD6" in outputs


def is_chassis(member: str) -> bool:
    """Whether an effect draws wheels or tracks. The hull is not skinned, and turret and gun are nearly always ``_colourised``."""
    return "_tracks" in member or "_skinned" in member and "_colourised" not in member


def _short(program: bytes) -> bool:
    """Whether this is the shortened wet block of wheels and some _ao shaders. They only get the wet line."""
    return pack("<f", -.6) not in program


def with_place(stock: bytes) -> bytes:
    """The stock shader with the signature its patched version has, and in vertex shaders the place of the time."""
    chunks = _chunks(stock)
    if not is_wet(stock):
        chunks[b"OSGN"] = _widen(chunks[b"OSGN"], read=False)
        size, offsets = _reflection(chunks[b"RDEF"])[1]["$Globals"]
        # Skinned effects do not know their tank's matrix, and get what the proxy saw in its hull.
        chunks[AGE_CHUNK] = pack("<9I", size, age_offset(offsets), offsets.get("g_world", 0), *free_places(chunks[b"RDEF"]))
    elif not _short(chunks.get(b"SHEX") or chunks[b"SHDR"]):
        chunks[b"ISGN"] = _widen(chunks[b"ISGN"], read=True)
    return _write_chunks(chunks)


def patch_vertex_dxbc(stock: bytes) -> bytes:
    """Pass on where on the tank a vertex is, before bones and the tank's own movement, and the x of its normal there."""
    chunks = _chunks(with_place(stock))
    kind = b"SHEX" if b"SHEX" in chunks else b"SHDR"
    instructions = _parse(chunks[kind])
    split = next(i for i, t in enumerate(instructions) if _opcode(t) not in DECLARATIONS)
    declarations, body = instructions[:split], instructions[split:]
    if [_opcode(t) for t in body].count(RET) != 1 or _opcode(body[-1]) != RET:
        raise ValueError("This vertex shader ends in more than one place")
    inputs = {name: register for name, register, _ in _signature(chunks[b"ISGN"])}
    temporary = _only([t for t in declarations if _opcode(t) == DCL_TEMPS], "the temporary registers")
    spare, temporary[1] = temporary[1], temporary[1] + 1
    for register in PLACE.values():
        _only([t for t in declarations if _opcode(t) == DCL_OUTPUT and t[2] == register], "an output")[1] |= 1 << 7

    def write(number, opcode, *operands):
        words = [0x102082, PLACE[number], *operands]
        return [opcode | len(words) + 1 << 24, *words]

    position, packed, value = inputs["POSITION0"], inputs["NORMAL0"], [0x10000A, spare]
    body[-1:-1] = [
        *(write(number, MOV, 0x10100A | axis << 4, position) for number, axis in ((1, 0), (2, 1), (3, 2))),
        [AND | 7 << 24, 0x100012, spare, 0x10100A, packed, 0x4001, 255],
        [UTOF | 5 << 24, 0x100012, spare, *value],
        write(5, MAD, *value, 0x4001, _bits(2 / 254), 0x4001, _bits(-1)),
    ]
    return _assemble(chunks, kind, unpack_from("<I", chunks[kind])[0], declarations, body, spare + 1)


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


def patch_wet_dxbc(stock: bytes, chassis: bool = False) -> bytes:
    chunks = _chunks(with_place(stock))
    kind = b"SHEX" if b"SHEX" in chunks else b"SHDR"
    program = chunks[kind]
    instructions = _parse(program)
    split = next(i for i, t in enumerate(instructions) if _opcode(t) not in DECLARATIONS)
    declarations, body = instructions[:split], instructions[split:]
    registers, constants = _reflection(chunks[b"RDEF"])
    old_temps = next(t[1] for t in declarations if _opcode(t) == DCL_TEMPS)
    inputs, outputs = old_temps, old_temps + 6
    size, offsets = constants["$Globals"]
    _wet_line(body, registers[INPUT_TEXTURE, "g_globalDirtNormalSml"], inputs + 3, _short(program), age_offset(offsets))
    constant = _only([t for t in declarations if _opcode(t) == DCL_CBUFFER and t[2] == registers[INPUT_CBUFFER, "$Globals"]], "the constants")
    constant[3] = max(constant[3], age_offset(offsets) // 16 + 1)
    if _short(program):
        _only([t for t in declarations if _opcode(t) == DCL_TEMPS], "the temporary registers")[1] = inputs + 4
        return _assemble(chunks, kind, unpack("<I", program[:4])[0], declarations, body, inputs + 4)
    snippet = _snippet(registers, constants, free_places(chunks[b"RDEF"]), chassis)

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
        load(inputs + 5, 0, gloss), load(inputs + 5, 1, metal),
        *body[first:last + 1],
        load(inputs, 0, albedo), load(inputs + 1, 0, gloss), load(inputs + 1, 1, metal), load(inputs + 2, 0, normal),
        _move(inputs + 4, (3,), opacity, (opacity_channel,)),
        *code,
        store(albedo, outputs, 0), store(gloss, outputs + 1, 0), store(metal, outputs + 1, 1), store(normal, outputs + 2, 0),
        *body[last + 1:],
    ]
    # The inserted code is Shader Model 5. A 4.0 program is valid as 5.0, so all of them become that.
    return _assemble(chunks, kind, 0x50, declarations, new_body, temps)
