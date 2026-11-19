"""Compact PCF for the EU 2.4.1.1 #993 dynamic-shadow pixel shaders.

The stock projection, atlas bindings, cascade selection, blend and final fade
remain in the shader. Receiver derivatives are captured before discard and
used in the replacement filters. Signatures and reflection data are retained.
"""

from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from math import cos, pi, sin, sqrt
from struct import pack, unpack, unpack_from


@dataclass(frozen=True)
class StockLayout:
    program_sha256: str
    filter_start: int
    filter_end: int
    blend_start: int = 0
    blend_else: int = 0


# Instruction indices in the stock SHDR token streams. The two EU effects
# contain identical programs at these indices. For blended variants, keep the
# three instructions at blend_start (test, if and secondary projection fetch)
# and the three at blend_else (else, default visibility, endif).
STOCK_LAYOUTS = {
    1: StockLayout("a410cefdc23af8d5fc5334e476f1da42115f3f10e62a083118f8a1712b4f21e4",
                   96, 338, 270, 331),
    2: StockLayout("7bb50e873c751491e0aec01004f10fd7e269170285e9896898b80e77d75cf256",
                   75, 252),
    3: StockLayout("5c99c802f458eb8c65a7cac4ca8f1a75e408a7a9183048d58fd22bf0863656d5",
                   96, 464, 363, 457),
    4: StockLayout("7dbb892d9282e6c4be681c54e0a00cdbc51f041bbea6a5cfd2a1ac6308bf0d0b",
                   75, 345),
    9: StockLayout("a6055535be5008a3559281bfa2cba61733adee4fc3108a499d8ce79fab594234",
                   136, 378, 310, 371),
    10: StockLayout("795947409f6f5c80d321e71e7d008827915e256fdcb14ebdf0c86531cb547221",
                    101, 278),
    11: StockLayout("d07d890632548ce0d73841fd9fff20a121122d36fa1e87ddab0e48081a056f20",
                    136, 504, 403, 497),
    12: StockLayout("e3781107bde1db40feb65677c7931506e84cdc7b0ef5bab0c17dc98e64a56c00",
                    101, 371),
}
PATCHED_STAGE_INDICES = frozenset(STOCK_LAYOUTS)
DETAILED_STAGE_INDICES = frozenset((3, 4, 11, 12))

# Stock receiver stages that the production filter leaves untouched.
COVERAGE_PROGRAM_SHA256 = {
    5: "7ff1997dafa91a0cbb1af6796660a04315f07a82a9d3721ebf1098d69756d5b2",
    6: "12d22a0143c5df90ca1150a2e2b876cbc7e6152459a1fa6ec2f654afaef0d33e",
    7: "e348170181432d7ebe2ed49ae919350d550044e2f500616d7fcf9a6960df9ad2",
    8: "e9c3ec965c3e4a80afd7ed8708209bc41eeb3d960baafc540d9f53751c255e8e",
    13: "dd8ab4b98d64df7c051cdb36659fd6b40a32a3fadb36a80090df662a086c3ace",
    14: "663935c0be3eab4c3a864b3e50aa4259905f220b1e1371defc42bdc730d7e777",
    15: "49de11b1e080c1217b3c231a6d7e07f5abbcda326d4d7ddeade7e57640884f0f",
    16: "e8cb399243896e0158726b6936b92fec28f75d3dee18e456999761cb0f61e0fd",
    17: "060ae17aac3faf9d9982d0b2ad59cfc26fd99361863eeb2fe7e0641e0e2d606e",
    18: "e7ac8023aeb58b6df15811f20cab8c7d2f777cf0129cb6ebbb16ea805cc29061",
}
COVERAGE_STAGE_INDICES = PATCHED_STAGE_INDICES | frozenset(COVERAGE_PROGRAM_SHA256)


def _ring(radius, count, rotation):
    return tuple(
        (radius * cos(angle), radius * sin(angle), 1)
        for angle in (rotation + index * 2 * pi / count for index in range(count))
    )


# Offsets scale with the engine's existing g_kernelSize.xy. With no temporal
# rotation, the footprint is centered on the receiver in every frame.
COMPACT_DIAGONAL = 0.65 / sqrt(2)
COMPACT_KERNEL = (
    (0.0, 0.0, 2),
    (COMPACT_DIAGONAL, COMPACT_DIAGONAL, 1),
    (-COMPACT_DIAGONAL, -COMPACT_DIAGONAL, 1),
)
DETAILED_KERNEL = ((0.0, 0.0, 2),) + _ring(1.05, 8, pi / 8)

MAX_DEPTH_DISCONTINUITY = 0.025
MIN_RELATIVE_DETERMINANT = 0.01
MAX_PLANE_SLOPE = 1e8
MAX_PIXEL_DEPTH_FRACTION = 0.35
CENTER_SHADOW_STRENGTH = 0.6

ADD = 0x00
AND = 0x01
DERIV_RTX = 0x0B
DERIV_RTY = 0x0C
DIV = 0x0E
DP2 = 0x0F
ENDIF = 0x15
FTOI = 0x1B
GE = 0x1D
IADD = 0x1E
IF = 0x1F
IEQ = 0x20
IMAD = 0x23
LT = 0x31
MAD = 0x32
MIN = 0x33
MAX = 0x34
MOV = 0x36
MOVC = 0x37
MUL = 0x38
RET = 0x3E
ROUND_NI = 0x41
SAMPLE_C_LZ = 0x47
SAMPLE_L = 0x48
DCL_TEMPS = 0x68
COMPONENTS = "xyzw"

# The stock programs use r0 to r6. Keep the receiver derivatives live through
# the pass, then reuse the remaining extra registers for each cascade.
RECEIVER = 7
RECEIVER_DX = 8
RECEIVER_DY = 9
CASCADE_ROW = 10
ATLAS_DX = 11
ATLAS_DY = 12
PLANE = 13
SCRATCH = 14
TAP_DELTA = 15
TAP_DEPTH = 16
TEMP_COUNT = TAP_DEPTH + 1

TEMP_DECLARATION_INDEX = 12
CAMERA_RECONSTRUCTION_INDEX = 18


@dataclass(frozen=True)
class FilterRegisters:
    projection: int
    depth_component: str
    cascade: tuple[int, str]
    coordinates: int
    visibility: tuple[int, str]
    sample: tuple[int, str]
    result: tuple[int, str]


BLEND_PRIMARY = FilterRegisters(0, "z", (4, "x"), 2, (3, "x"), (3, "y"), (2, "x"))
BLEND_SECONDARY = FilterRegisters(3, "w", (1, "x"), 4, (1, "z"), (1, "w"), (2, "y"))
SINGLE_CASCADE = FilterRegisters(0, "z", (1, "y"), 2, (3, "x"), (3, "y"), (1, "y"))


def _instruction(opcode, *operands):
    words = tuple(word for operand in operands for word in operand)
    return ((len(words) + 1) << 24 | opcode, *words)


def _swizzle(components):
    """Encode a four-component operand with a swizzle or scalar selection."""
    if len(components) == 1:
        return 0xA | (COMPONENTS.index(components) << 4)
    return 0x6 | sum(COMPONENTS.index(c) << (4 + 2 * i) for i, c in enumerate(components))


def _temp(index, components):
    return 0x00100000 | _swizzle(components), index


def _neg(operand):
    return operand[0] | 0x80000000, 0x41, *operand[1:]


def _abs(operand):
    return operand[0] | 0x80000000, 0x81, *operand[1:]


def _dest(index, components):
    mask = sum(1 << COMPONENTS.index(component) for component in components)
    return 0x00100002 | (mask << 4), index


def _float_literal(*values):
    # Treat mathematically zero offsets as exact zeros.
    values = tuple(0.0 if abs(value) < 1e-12 else value for value in values)
    bits = unpack(f"<{len(values)}I", pack(f"<{len(values)}f", *values))
    return (0x4001 if len(values) == 1 else 0x4002, *bits)


def _constant(buffer, row, components):
    return 0x00208000 | _swizzle(components), buffer, row


def _relative_constant(row, index, components):
    return 0x06208000 | _swizzle(components), 0, row, *_temp(*index)


def _receiver_derivatives():
    """Capture camera-relative derivatives before cascade selection/discard."""
    ray = 0x00101000 | _swizzle("xyzx"), 1
    camera_depth = _temp(0, "x")
    far_plane = _constant(2, 70, "x")

    yield _instruction(MUL, _dest(RECEIVER, "xyz"), ray, camera_depth)
    yield _instruction(MOV, _dest(RECEIVER, "w"), camera_depth)
    yield _instruction(DERIV_RTX, _dest(RECEIVER_DX, "xyzw"), _temp(RECEIVER, "xyzw"))
    yield _instruction(DERIV_RTY, _dest(RECEIVER_DY, "xyzw"), _temp(RECEIVER, "xyzw"))

    # Discontinuities in scene depth (e.g. silhouettes) make the receiver
    # plane unreliable. Do not use the correction at those pixels.
    yield _instruction(MAX, _dest(SCRATCH, "x"),
                       _abs(_temp(RECEIVER_DX, "w")), _abs(_temp(RECEIVER_DY, "w")))
    yield _instruction(MUL, _dest(SCRATCH, "y"),
                       camera_depth, _float_literal(MAX_DEPTH_DISCONTINUITY))
    yield _instruction(GE, _dest(RECEIVER, "w"), _temp(SCRATCH, "y"), _temp(SCRATCH, "x"))
    yield _instruction(LT, _dest(SCRATCH, "x"), _float_literal(0), camera_depth)
    yield _instruction(LT, _dest(SCRATCH, "y"), camera_depth, far_plane)
    yield _instruction(AND, _dest(RECEIVER, "w"), _temp(RECEIVER, "w"), _temp(SCRATCH, "x"))
    yield _instruction(AND, _dest(RECEIVER, "w"), _temp(RECEIVER, "w"), _temp(SCRATCH, "y"))


def _projected_plane(cascade):
    """Put the atlas depth gradient in PLANE.xy and its per-tap cap in PLANE.z."""
    # Four affine projection rows start at cb0[9 + 7 * cascade]. Their
    # translation row cancels for derivatives, so only use the linear part.
    yield _instruction(IMAD, _dest(CASCADE_ROW, "x"), _temp(*cascade),
                       (0x4001, 7), (0x4001, 9))
    row_x, row_y, row_z = (
        _relative_constant(offset, (CASCADE_ROW, "x"), "xyzx") for offset in range(3)
    )
    for output, axis in ((ATLAS_DX, RECEIVER_DX), (ATLAS_DY, RECEIVER_DY)):
        yield _instruction(MUL, _dest(output, "xyz"), _temp(axis, "yyyy"), row_y)
        yield _instruction(MAD, _dest(output, "xyz"), _temp(axis, "xxxx"),
                           row_x, _temp(output, "xyzx"))
        yield _instruction(MAD, _dest(output, "xyz"), _temp(axis, "zzzz"),
                           row_z, _temp(output, "xyzx"))

    # Cross the atlas derivatives. The resulting plane is z(u,v) with
    # gradient -N.xy/N.z when the UV Jacobian (N.z) is well conditioned.
    yield _instruction(MUL, _dest(PLANE, "xyz"), _temp(ATLAS_DX, "yzxy"),
                       _temp(ATLAS_DY, "zxyz"))
    yield _instruction(MAD, _dest(PLANE, "xyz"), _neg(_temp(ATLAS_DX, "zxyz")),
                       _temp(ATLAS_DY, "yzxy"), _temp(PLANE, "xyzx"))
    yield _instruction(MAX, _dest(SCRATCH, "x"),
                       _abs(_temp(ATLAS_DX, "x")), _abs(_temp(ATLAS_DX, "y")))
    yield _instruction(MAX, _dest(SCRATCH, "y"),
                       _abs(_temp(ATLAS_DY, "x")), _abs(_temp(ATLAS_DY, "y")))
    yield _instruction(MUL, _dest(SCRATCH, "z"), _temp(SCRATCH, "x"), _temp(SCRATCH, "y"))
    yield _instruction(MUL, _dest(SCRATCH, "z"),
                       _temp(SCRATCH, "z"), _float_literal(MIN_RELATIVE_DETERMINANT))
    yield _instruction(LT, _dest(SCRATCH, "z"),
                       _temp(SCRATCH, "z"), _abs(_temp(PLANE, "z")))
    yield _instruction(AND, _dest(SCRATCH, "z"), _temp(SCRATCH, "z"), _temp(RECEIVER, "w"))
    yield _instruction(DIV, _dest(PLANE, "xy"), _neg(_temp(PLANE, "xyxx")), _temp(PLANE, "z"))
    yield _instruction(LT, _dest(TAP_DELTA, "xy"),
                       _abs(_temp(PLANE, "xyxx")), _float_literal(MAX_PLANE_SLOPE))
    for component in "xy":
        yield _instruction(AND, _dest(SCRATCH, "z"),
                           _temp(SCRATCH, "z"), _temp(TAP_DELTA, component))

    # Limit the displacement in atlas-depth units by the local pixel depth
    # change and the ratio of filter size to projected pixel size.
    yield _instruction(MAX, _dest(SCRATCH, "x"), _temp(SCRATCH, "x"), _temp(SCRATCH, "y"))
    yield _instruction(MAX, _dest(SCRATCH, "y"),
                       _abs(_constant(0, 5, "x")), _abs(_constant(0, 5, "y")))
    yield _instruction(DIV, _dest(SCRATCH, "y"), _temp(SCRATCH, "y"), _temp(SCRATCH, "x"))
    yield _instruction(MIN, _dest(SCRATCH, "y"), _temp(SCRATCH, "y"), _float_literal(1))
    yield _instruction(MAX, _dest(SCRATCH, "x"),
                       _abs(_temp(ATLAS_DX, "z")), _abs(_temp(ATLAS_DY, "z")))
    yield _instruction(MUL, _dest(SCRATCH, "x"),
                       _temp(SCRATCH, "x"), _float_literal(MAX_PIXEL_DEPTH_FRACTION))
    yield _instruction(MUL, _dest(PLANE, "z"), _temp(SCRATCH, "x"), _temp(SCRATCH, "y"))
    yield _instruction(LT, _dest(SCRATCH, "y"), _temp(PLANE, "z"), _float_literal(1))
    yield _instruction(AND, _dest(SCRATCH, "z"), _temp(SCRATCH, "z"), _temp(SCRATCH, "y"))
    yield _instruction(MOVC, _dest(PLANE, "xyz"), _temp(SCRATCH, "zzzz"),
                       _temp(PLANE, "xyzx"), _float_literal(0))


def _comparison_depths(output, coordinates, uv, depth):
    """Calculate references for the actual post-clamp UV displacements."""
    delta_components = {"x": "xy", "y": "zw", "xy": "xyzw"}[output]
    yield _instruction(ADD, _dest(TAP_DELTA, delta_components),
                       _temp(coordinates, "xyzw"), _neg(uv))
    for component in output:
        offset = "xyxx" if component == "x" else "zwzz"
        yield _instruction(DP2, _dest(TAP_DEPTH, component), _temp(PLANE, "xyxx"),
                           _temp(TAP_DELTA, offset))
    yield _instruction(MAX, _dest(TAP_DEPTH, output), _temp(TAP_DEPTH, "xyxx"),
                       _neg(_temp(PLANE, "z")))
    yield _instruction(MIN, _dest(TAP_DEPTH, output), _temp(TAP_DEPTH, "xyxx"),
                       _temp(PLANE, "z"))
    yield _instruction(ADD, _dest(TAP_DEPTH, output), _temp(TAP_DEPTH, "xyxx"), depth)


def _pcf(kernel, registers):
    """Filter atlas visibility at the receiver plane and retain center detail."""
    coords = registers.coordinates
    uv = _temp(registers.projection, "xyxy")
    depth = _temp(registers.projection, registers.depth_component)
    scale = _constant(0, 5, "xyxy")
    depth_atlas = 0x00107000 | _swizzle("xxxx"), 2
    comparison_sampler = 0x00106000, 1
    visibility = _temp(*registers.visibility)

    yield from _projected_plane(registers.cascade)
    # Pack pairs of UVs in a single vector and clamp both with the same bounds.
    min_uv = _relative_constant(49, registers.cascade, "xyxy")
    max_uv = _relative_constant(49, registers.cascade, "zwzw")
    for index in range(0, len(kernel), 2):
        taps = kernel[index:index + 2]
        offsets = (*taps[0][:2], *taps[-1][:2])
        yield _instruction(MAD, _dest(coords, "xyzw"), scale, _float_literal(*offsets), uv)
        yield _instruction(MAX, _dest(coords, "xyzw"), _temp(coords, "xyzw"), min_uv)
        yield _instruction(MIN, _dest(coords, "xyzw"), _temp(coords, "xyzw"), max_uv)
        # The center comparison uses the stock reference, including at tile
        # edges. Only the off-center tap depths are adjusted.
        adjusted = "xy"[int(index == 0):len(taps)]
        yield from _comparison_depths(adjusted, coords, uv, depth)
        for pair_index, (_, _, weight) in enumerate(taps):
            first_tap = index == 0 and pair_index == 0
            sample_register = registers.visibility if first_tap else registers.sample
            sample_uv = _temp(coords, "xyxx" if pair_index == 0 else "zwzz")
            reference_depth = depth if first_tap else _temp(TAP_DEPTH, "xy"[pair_index])
            yield _instruction(SAMPLE_C_LZ, _dest(*sample_register), sample_uv,
                               depth_atlas, comparison_sampler, reference_depth)
            if first_tap:
                yield _instruction(MAD, _dest(SCRATCH, "w"), visibility,
                                   _float_literal(CENTER_SHADOW_STRENGTH),
                                   _float_literal(1 - CENTER_SHADOW_STRENGTH))
            if not first_tap or weight == 2:
                yield _instruction(ADD, _dest(*registers.visibility),
                                   visibility, _temp(*sample_register))

    total_weight = sum(weight for _, _, weight in kernel)
    yield _instruction(MUL, _dest(*registers.result), visibility,
                       _float_literal(1 / total_weight))
    yield _instruction(MIN, _dest(*registers.result), _temp(*registers.result), _temp(SCRATCH, "w"))


def _checker_bounds(cell, masks, uv_scale, uv_offset, cell_count):
    # v2.xy is the same normalized UV used by the stock scene-depth lookup.
    screen_uv = 0x00101000 | _swizzle("xyxx"), 2
    yield _instruction(MAD, _dest(cell, "xy"), screen_uv,
                       _float_literal(*uv_scale, 0, 0), _float_literal(*uv_offset, 0, 0))
    yield _instruction(GE, _dest(masks, "xy"), _temp(cell, "xyxx"), _float_literal(0))
    yield _instruction(LT, _dest(masks, "zw"), _temp(cell, "xxxy"), _float_literal(cell_count))
    yield _instruction(AND, _dest(masks, "xy"), _temp(masks, "xyxx"), _temp(masks, "zwzz"))
    yield _instruction(AND, _dest(masks, "x"), _temp(masks, "x"), _temp(masks, "y"))


def _checker_opacity(cell):
    yield _instruction(ROUND_NI, _dest(cell, "xy"), _temp(cell, "xyxx"))
    yield _instruction(FTOI, _dest(cell, "xy"), _temp(cell, "xyxx"))
    yield _instruction(IADD, _dest(cell, "x"), _temp(cell, "x"), _temp(cell, "y"))
    yield _instruction(AND, _dest(cell, "x"), _temp(cell, "x"), (0x4001, 1))
    yield _instruction(IEQ, _dest(cell, "x"), _temp(cell, "x"), (0x4001, 0))
    yield _instruction(MOVC, _dest(cell, "x"), _temp(cell, "x"),
                       _float_literal(1), _float_literal(0))


def _coverage_probe(cell, masks, tail, cell_count):
    """Return the large checker before the stock program can discard."""
    # The board spans [.45, .65) and [.50, .70), centered at (.55, .60).
    scale = 5 * cell_count
    yield from _checker_bounds(cell, masks, (scale, scale), (-0.45 * scale, -0.50 * scale),
                               cell_count)
    yield _instruction(IF | 0x00040000, _temp(masks, "x"))
    yield from _checker_opacity(cell)
    yield _instruction(MOV, tail[-3][1:3], _temp(cell, "x"))
    yield from tail[-2:]
    yield _instruction(ENDIF)


def _parse_program(program):
    if len(program) < 8 or len(program) % 4:
        raise ValueError("Invalid DXBC program size")
    words = unpack(f"<{len(program) // 4}I", program)
    if words[0] != 0x40 or words[1] != len(words):
        raise ValueError("Expected a Shader Model 4.0 pixel program")

    instructions = []
    position = 2
    while position < len(words):
        size = (words[position] >> 24) & 0x7F
        if not size or position + size > len(words):
            raise ValueError("Invalid DXBC instruction length")
        instructions.append(words[position:position + size])
        position += size
    return words[0], instructions


def _opcode(instruction):
    return instruction[0] & 0x7FF


def _update_stats(stock_stats, original, patched, temp_count=TEMP_COUNT):
    stats = list(unpack("<29I", stock_stats))
    changes = Counter(map(_opcode, patched))
    changes.subtract(map(_opcode, original))

    # Retain stock input/output declarations and array-operation counters.
    stats[0] += len(patched) - len(original)
    stats[1] = temp_count
    stats[4] += sum(changes[op] for op in (
        ADD, DERIV_RTX, DERIV_RTY, DIV, DP2, GE, LT, MAD, MIN, MAX, MUL, ROUND_NI
    ))
    stats[5] += changes[IMAD] + changes[IADD] + changes[IEQ]
    stats[6] += changes[AND]
    stats[7] += changes[IF] + changes[RET]
    stats[8] += changes[IF]
    stats[15] += changes[SAMPLE_L]
    stats[16] += changes[SAMPLE_C_LZ]
    stats[19] += changes[MOV]
    stats[20] += changes[MOVC]
    stats[21] += changes[FTOI]
    return pack("<29I", *stats)


def _write_program(version, instructions):
    payload = b"".join(pack(f"<{len(inst)}I", *inst) for inst in instructions)
    return pack("<II", version, len(payload) // 4 + 2) + payload


def _patch_program(program, stock_stats, config, kernel):
    if sha256(program).hexdigest() != config.program_sha256:
        raise ValueError("Stock shader program does not match EU 2.4.1.1 #993")

    version, original = _parse_program(program)
    patched = original[:CAMERA_RECONSTRUCTION_INDEX]
    patched[TEMP_DECLARATION_INDEX] = _instruction(DCL_TEMPS, (TEMP_COUNT,))
    patched.extend(_receiver_derivatives())
    patched.extend(original[CAMERA_RECONSTRUCTION_INDEX:config.filter_start])
    if config.blend_start:
        patched.extend(_pcf(kernel, BLEND_PRIMARY))
        patched.extend(original[config.blend_start:config.blend_start + 3])
        patched.extend(_pcf(kernel, BLEND_SECONDARY))
        patched.extend(original[config.blend_else:config.blend_else + 3])
    else:
        patched.extend(_pcf(kernel, SINGLE_CASCADE))
    patched.extend(original[config.filter_end:])

    return _write_program(version, patched), _update_stats(stock_stats, original, patched)


MD5_MASK = 0xFFFFFFFF
MD5_INITIAL = (0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476)
MD5_ROUND_CONSTANTS = tuple(int(abs(sin(i + 1)) * 2**32) for i in range(64))
MD5_ROUND_ROTATIONS = (
    (7, 12, 17, 22), (5, 9, 14, 20), (4, 11, 16, 23), (6, 10, 15, 21),
)


def _md5_block(state, block):
    """RFC 1321 compression, used with the alternate DXBC padding below."""
    words = unpack("<16I", block)
    a, b, c, d = state
    for index, constant in enumerate(MD5_ROUND_CONSTANTS):
        round_index = index // 16
        if round_index == 0:
            mix, word_index = (b & c) | (~b & d), index
        elif round_index == 1:
            mix, word_index = (d & b) | (~d & c), (5 * index + 1) % 16
        elif round_index == 2:
            mix, word_index = b ^ c ^ d, (3 * index + 5) % 16
        else:
            mix, word_index = c ^ (b | ~d), (7 * index) % 16
        shift = MD5_ROUND_ROTATIONS[round_index][index % 4]
        value = (a + mix + constant + words[word_index]) & MD5_MASK
        rotated = (value << shift) | (value >> (32 - shift))
        a, b, c, d = d, (b + rotated) & MD5_MASK, b, c
    return tuple((initial + value) & MD5_MASK for initial, value in zip(state, (a, b, c, d)))


def dxbc_checksum(blob: bytes) -> bytes:
    """Compute a retail DXBC checksum from the data after the checksum field.

    The format's MD5 padding is described in AMD's DXBCChecksum.cpp:
    https://github.com/GPUOpen-Archive/common-src-ShaderUtils/blob/master/DX10/DXBCChecksum.cpp
    """
    payload = blob[20:]
    full_blocks = len(payload) & ~63
    state = MD5_INITIAL
    for position in range(0, full_blocks, 64):
        state = _md5_block(state, payload[position:position + 64])

    tail = payload[full_blocks:]
    bit_count = len(payload) * 8
    if len(tail) >= 56:
        state = _md5_block(state, (tail + b"\x80").ljust(64, b"\0"))
        tail = b""
        marker = b""
    else:
        marker = b"\x80"

    last_block = (pack("<I", bit_count) + tail + marker).ljust(60, b"\0")
    last_block += pack("<I", (bit_count >> 2) | 1)
    return pack("<4I", *_md5_block(state, last_block))


def _read_chunks(blob):
    if len(blob) < 52 or blob[:4] != b"DXBC":
        raise ValueError("Invalid stock DXBC header")
    if unpack_from("<III", blob, 20) != (1, len(blob), 5):
        raise ValueError("Unexpected stock DXBC container layout")
    if blob[4:20] != dxbc_checksum(blob):
        raise ValueError("Invalid stock DXBC checksum")

    result = {}
    position = 52
    chunk_names = (b"RDEF", b"ISGN", b"OSGN", b"SHDR", b"STAT")
    offsets = unpack_from("<5I", blob, 32)
    for offset, expected_name in zip(offsets, chunk_names):
        if position != offset or position + 8 > len(blob):
            raise ValueError("Invalid stock DXBC chunk offset")
        name, length = unpack_from("<4sI", blob, position)
        if name != expected_name or position + 8 + length > len(blob):
            raise ValueError("Unexpected stock DXBC chunk")
        result[name] = blob[position + 8:position + 8 + length]
        position += 8 + length
    if position != len(blob):
        raise ValueError("Unexpected stock DXBC trailing data")
    return result


def _write_chunks(chunks):
    container = bytearray(b"DXBC" + bytes(16) + pack("<III", 1, 0, len(chunks)))
    positions = bytearray()
    body = bytearray()
    start = len(container) + 4 * len(chunks)
    for name, payload in chunks.items():
        positions.extend(pack("<I", start + len(body)))
        body.extend(pack("<4sI", name, len(payload)))
        body.extend(payload)
    container[24:28] = pack("<I", start + len(body))
    container += positions + body
    container[4:20] = dxbc_checksum(container)
    return bytes(container)


def patch_dxbc(stock: bytes, stage_index: int) -> bytes:
    """Replace the PCSS sampling code in a supported stock DXBC shader."""
    config = STOCK_LAYOUTS.get(stage_index)
    if config is None:
        raise ValueError(f"Stage {stage_index} has no compact shadow filter")
    kernel = DETAILED_KERNEL if stage_index in DETAILED_STAGE_INDICES else COMPACT_KERNEL
    chunks = _read_chunks(stock)
    chunks[b"SHDR"], chunks[b"STAT"] = _patch_program(
        chunks[b"SHDR"], chunks[b"STAT"], config, kernel
    )
    return _write_chunks(chunks)


def probe_stage(stock: bytes, stage_index: int) -> bytes:
    """Show whether this receiver selects the revised filter or a stock route."""
    if stage_index not in COVERAGE_STAGE_INDICES:
        raise ValueError(f"Stage {stage_index} has no coverage probe")
    layout = STOCK_LAYOUTS.get(stage_index)
    base = patch_dxbc(stock, stage_index) if layout else stock
    chunks = _read_chunks(base)
    program = chunks[b"SHDR"]
    if layout is None and sha256(program).hexdigest() != COVERAGE_PROGRAM_SHA256[stage_index]:
        raise ValueError("Stock coverage shader program does not match EU 2.4.1.1 #993")

    version, original = _parse_program(program)
    declaration_count = 14 if layout else 12
    temp_index = declaration_count - 2
    base_temps = original[temp_index][1]
    temp_count = base_temps + 2
    if layout:
        # Complete the revised pass's unconditional derivative operations
        # before the diagnostic early return can split a pixel quad.
        insert_at = next(i + 1 for i, inst in enumerate(original) if _opcode(inst) == DERIV_RTY)
        cell_count = 3
    else:
        insert_at = declaration_count
        cell_count = 5

    patched = original[:insert_at]
    patched[temp_index] = _instruction(DCL_TEMPS, (temp_count,))
    patched.extend(_coverage_probe(base_temps, base_temps + 1, original[-3:], cell_count))
    patched.extend(original[insert_at:])
    chunks[b"SHDR"] = _write_program(version, patched)
    chunks[b"STAT"] = _update_stats(chunks[b"STAT"], original, patched, temp_count)
    return _write_chunks(chunks)
