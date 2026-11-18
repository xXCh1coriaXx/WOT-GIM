"""Compact PCF for the EU 2.4.1.1 #993 dynamic-shadow pixel shaders.

Only the filtering section of each stock shader is replaced. The stock
projection, atlas bindings, cascade selection, blend and final fade remain in
the shader, as do the original declarations, signatures and reflection data.
"""

from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from math import cos, pi, sin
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


def _ring(radius, count, rotation):
    return tuple(
        (radius * cos(angle), radius * sin(angle), 1)
        for angle in (rotation + index * 2 * pi / count for index in range(count))
    )


# Offsets scale with the engine's existing g_kernelSize.xy. A fixed rotation
# avoids screen-space noise or dependence on a frame counter. The detailed
# filter doubles the center contribution to keep contact edges defined.
COMPACT_KERNEL = _ring(0.65, 3, pi / 2)
DETAILED_KERNEL = ((0.0, 0.0, 2),) + _ring(1.05, 8, pi / 8)

ADD, AND, DIV, IF, LT, MAD, MIN, MAX, MOV, MOVC, MUL, SAMPLE_C_LZ, SAMPLE_L = (
    0x00, 0x01, 0x0E, 0x1F, 0x31, 0x32, 0x33, 0x34, 0x36, 0x37,
    0x38, 0x47, 0x48,
)
COMPONENTS = "xyzw"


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


def _dest(index, components):
    mask = sum(1 << COMPONENTS.index(component) for component in components)
    return 0x00100002 | (mask << 4), index


def _float_literal(*values):
    # Treat mathematically zero offsets as exact zeros.
    values = tuple(0.0 if abs(value) < 1e-12 else value for value in values)
    bits = unpack(f"<{len(values)}I", pack(f"<{len(values)}f", *values))
    return (0x4001 if len(values) == 1 else 0x4002, *bits)


def _bounds(cascade, components):
    # cb0[cascade + 49] is g_cascadeBounds[cascade] (min.xy, max.zw).
    return 0x06208000 | _swizzle(components), 0, 49, *_temp(*cascade)


def _pcf(kernel, registers):
    """Generate clamp(uv + g_kernelSize.xy * offset, bounds) and compare taps."""
    coords = registers.coordinates
    uv = _temp(registers.projection, "xyxy")
    depth = _temp(registers.projection, registers.depth_component)
    scale = 0x00208000 | _swizzle("xyxy"), 0, 5
    depth_atlas = 0x00107000 | _swizzle("xxxx"), 2
    comparison_sampler = 0x00106000, 1
    visibility = _temp(*registers.visibility)

    # Pack pairs of UVs in a single vector and clamp both with the same bounds.
    for index in range(0, len(kernel), 2):
        taps = kernel[index:index + 2]
        offsets = (*taps[0][:2], *taps[-1][:2])
        yield _instruction(MAD, _dest(coords, "xyzw"), scale, _float_literal(*offsets), uv)
        yield _instruction(MAX, _dest(coords, "xyzw"), _temp(coords, "xyzw"),
                           _bounds(registers.cascade, "xyxy"))
        yield _instruction(MIN, _dest(coords, "xyzw"), _temp(coords, "xyzw"),
                           _bounds(registers.cascade, "zwzw"))
        for pair_index, (_, _, weight) in enumerate(taps):
            first_tap = index == 0 and pair_index == 0
            sample_register = registers.visibility if first_tap else registers.sample
            sample_uv = _temp(coords, "xyxx" if pair_index == 0 else "zwzz")
            yield _instruction(SAMPLE_C_LZ, _dest(*sample_register), sample_uv,
                               depth_atlas, comparison_sampler, depth)
            if not first_tap or weight == 2:
                yield _instruction(ADD, _dest(*registers.visibility),
                                   visibility, _temp(*sample_register))

    total_weight = sum(weight for _, _, weight in kernel)
    yield _instruction(MUL, _dest(*registers.result), visibility,
                       _float_literal(1 / total_weight))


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


def _update_stats(stock_stats, original, patched):
    stats = list(unpack("<29I", stock_stats))
    changes = Counter(map(_opcode, patched))
    changes.subtract(map(_opcode, original))

    # Only these categories change. All declarations, array operations,
    # signed-integer work and the visibility/discard tail are kept verbatim.
    stats[0] += len(patched) - len(original)
    stats[4] += sum(changes[op] for op in (ADD, DIV, LT, MAD, MIN, MAX, MUL))
    stats[6] += changes[AND]
    stats[7] += changes[IF]
    stats[8] += changes[IF]
    stats[15] += changes[SAMPLE_L]
    stats[16] += changes[SAMPLE_C_LZ]
    stats[19] += changes[MOV]
    stats[20] += changes[MOVC]
    return pack("<29I", *stats)


def _patch_program(program, stock_stats, config, kernel):
    if sha256(program).hexdigest() != config.program_sha256:
        raise ValueError("Stock shader program does not match EU 2.4.1.1 #993")

    version, original = _parse_program(program)
    patched = original[:config.filter_start]
    if config.blend_start:
        patched.extend(_pcf(kernel, BLEND_PRIMARY))
        patched.extend(original[config.blend_start:config.blend_start + 3])
        patched.extend(_pcf(kernel, BLEND_SECONDARY))
        patched.extend(original[config.blend_else:config.blend_else + 3])
    else:
        patched.extend(_pcf(kernel, SINGLE_CASCADE))
    patched.extend(original[config.filter_end:])

    payload = b"".join(pack(f"<{len(inst)}I", *inst) for inst in patched)
    program = pack("<II", version, len(payload) // 4 + 2) + payload
    return program, _update_stats(stock_stats, original, patched)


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
