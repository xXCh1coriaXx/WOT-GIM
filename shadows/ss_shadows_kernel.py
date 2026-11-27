"""Tank-only screen-space contact shadows for the verified World of Tanks EU shaders.

Patches the four pixel-shader stages (1-4) of ``ss_shadows.{10,11}.dx11.fxo``:
- Replaces the 2x2 screen-space checkerboard jitter in stages 1 and 3 with
  temporal interleaved gradient noise (IGN) in [0, 1) and adjusts the initial
  ray offset so the first step lands at ``origin + (1 - IGN) * fullStep``.
- Gates contact shadows strictly on the 5-bit G-buffer ``dynamicObject == true``
  live-vehicle material ID (``id == 5``, covering ``PBS_tank*``,
  ``PBS_wheel_skinned*``, ``PBS_tank_tracks*``, ``PBS_flag_skinned*``, and
  ``PBS_ext_skinned*``) without modulo-8 folding, excluding ``id == 4``
  (static props/wrecks), buildings, rocks, terrain, and foliage.
- Extends ray-march precision from 8/16 steps to 32 steps, tunes the world-space
  ray length from 0.10 to 0.08 for tight tank contact details, tightens the
  thickness tolerance from 0.02 to 0.015 capped at 0.35, and replaces the
  power-curve fade with a solid-to-70% cubic smoothstep.
"""

from collections import Counter
from hashlib import sha256
from struct import pack, unpack

from shadow_kernel import (
    ADD,
    AND,
    DCL_TEMPS,
    DIV,
    FTOI,
    GE,
    IADD,
    IEQ,
    IF,
    IMAD,
    LT,
    MAD,
    MAX,
    MIN,
    MOV,
    MOVC,
    MUL,
    RET,
    ROUND_NI,
    _checker_bounds,
    _checker_opacity,
    _constant,
    _dest,
    _float_literal,
    _instruction,
    _neg,
    _opcode,
    _parse_program,
    _read_chunks,
    _swizzle,
    _temp,
    _write_chunks,
    _write_program,
)

DP2 = 0x0F
DP3 = 0x10
ENDIF = 0x15
EXP = 0x19
FRC = 0x1A
IGE = 0x21
INE = 0x27
LOG = 0x2F
OR = 0x3C
RSQ = 0x44
SQRT = 0x4B

SS_PATCHED_STAGE_INDICES = frozenset((1, 2, 3, 4))

JITTERED_STAGE_INDICES = frozenset((1, 3))
UNJITTERED_STAGE_INDICES = frozenset((2, 4))

JITTERED_PROGRAM_SHA256 = "02e4dc7e4f3d60aa5cd6d2c97fac88bf0057dd4a6f573ffb401e70972288e934"
UNJITTERED_PROGRAM_SHA256 = "64e08526a3f28a80c97bb89ec5fb3a593d2fe5910ddb331835ba1bf6eb92ddc8"

JITTERED_TEMP_INDEX = 12
UNJITTERED_TEMP_INDEX = 11

OUTPUT_O0 = (0x001020F2, 0)


def _verify_opcodes(instructions, checks):
    for index, expected_op in checks:
        if _opcode(instructions[index]) != expected_op:
            raise ValueError(
                f"Unexpected opcode at instruction {index}: "
                f"expected 0x{expected_op:02x}, got 0x{_opcode(instructions[index]):02x}"
            )


def _smoothstep_fade(target_reg, target_comp, square_comp):
    """Replace exp(log(t) * fade) with solid-to-70% cubic smoothstep."""
    inv_range = 1.0 / 0.30
    bias = -0.70 / 0.30
    return (
        _instruction(MAD, _dest(target_reg, target_comp), _temp(target_reg, target_comp),
                     _float_literal(inv_range), _float_literal(bias)),
        _instruction(MAX, _dest(target_reg, target_comp), _temp(target_reg, target_comp),
                     _float_literal(0.0)),
        _instruction(MIN, _dest(target_reg, target_comp), _temp(target_reg, target_comp),
                     _float_literal(1.0)),
        _instruction(MUL, _dest(target_reg, square_comp), _temp(target_reg, target_comp),
                     _temp(target_reg, target_comp)),
        _instruction(MAD, _dest(target_reg, target_comp), _temp(target_reg, target_comp),
                     _float_literal(-2.0), _float_literal(3.0)),
        _instruction(MUL, _dest(target_reg, target_comp), _temp(target_reg, square_comp),
                     _temp(target_reg, target_comp)),
    )


def _ign_jitter():
    """Compute temporal interleaved gradient noise in r0.z in [0, 1)."""
    v0 = (0x00101000 | _swizzle("xyxx"), 0)
    return (
        _instruction(DP2, _dest(0, "z"), v0, _float_literal(0.06711056, 0.00583715, 0.0, 0.0)),
        _instruction(FRC, _dest(0, "z"), _temp(0, "z")),
        _instruction(MUL, _dest(0, "z"), _temp(0, "z"), _float_literal(52.9829189)),
        _instruction(FRC, _dest(0, "z"), _temp(0, "z")),
        _instruction(MAD, _dest(0, "z"), _constant(0, 1, "y"), _float_literal(0.5), _temp(0, "z")),
        _instruction(FRC, _dest(0, "z"), _temp(0, "z")),
    )


def _patch_jittered(original):
    if len(original) != 147 or _opcode(original[JITTERED_TEMP_INDEX]) != DCL_TEMPS:
        raise ValueError("Unexpected jittered ss_shadows program layout")
    _verify_opcodes(original, (
        (22, ADD), (23, MUL), (24, FRC), (25, LT),
        (46, MAD), (47, FTOI), (48, INE), (49, IF), (50, INE), (51, IF),
        (60, MUL), (61, DIV), (64, MUL),
        (79, AND), (80, ADD), (81, MAD), (82, ADD),
        (92, IGE),
        (133, LOG), (134, MUL), (135, EXP),
    ))
    return [
        *original[:22],
        *_ign_jitter(),
        *original[26:46],
        _instruction(MAD, _dest(0, "w"), _neg(_temp(1, "y")), _float_literal(0.0), _temp(0, "w")),
        original[47],
        _instruction(IEQ, _dest(1, "y"), _temp(0, "w"), (0x4001, 5)),
        original[49],
        _instruction(IEQ, _dest(0, "w"), _temp(0, "w"), (0x4001, 5)),
        original[51],
        *original[52:60],
        _instruction(MUL, _dest(1, "w"), _temp(1, "z"), _float_literal(0.015)),
        _instruction(MIN, _dest(1, "w"), _temp(1, "w"), _float_literal(0.35)),
        _instruction(DIV, _dest(3, "x"), _float_literal(0.08), _constant(2, 28, "x")),
        *original[62:64],
        _instruction(MUL, _dest(3, "y"), _temp(3, "x"), _float_literal(0.03125)),
        *original[65:79],
        _instruction(MAD, _dest(0, "xyz"), _neg(_temp(0, "z")), _temp(3, "yzwy"), _temp(1, "xyzx")),
        _instruction(MOV, _dest(1, "xyz"), _temp(3, "yzwy")),
        *original[83:92],
        _instruction(IGE, _dest(6, "w"), _temp(4, "w"), (0x4001, 32)),
        *original[93:133],
        *_smoothstep_fade(0, "x", "w"),
        *original[136:],
    ]


def _patch_unjittered(original):
    if len(original) != 139 or _opcode(original[UNJITTERED_TEMP_INDEX]) != DCL_TEMPS:
        raise ValueError("Unexpected unjittered ss_shadows program layout")
    _verify_opcodes(original, (
        (41, MAD), (42, FTOI), (43, INE), (44, IF), (45, INE), (46, IF),
        (55, MUL), (56, DIV), (59, MUL),
        (84, IGE),
        (125, LOG), (126, MUL), (127, EXP),
    ))
    return [
        *original[:41],
        _instruction(MAD, _dest(0, "z"), _neg(_temp(0, "w")), _float_literal(0.0), _temp(0, "z")),
        original[42],
        _instruction(IEQ, _dest(0, "w"), _temp(0, "z"), (0x4001, 5)),
        original[44],
        _instruction(IEQ, _dest(0, "z"), _temp(0, "z"), (0x4001, 5)),
        original[46],
        *original[47:55],
        _instruction(MUL, _dest(0, "w"), _temp(1, "z"), _float_literal(0.015)),
        _instruction(MIN, _dest(0, "w"), _temp(0, "w"), _float_literal(0.35)),
        _instruction(DIV, _dest(1, "w"), _float_literal(0.08), _constant(2, 28, "x")),
        *original[57:59],
        _instruction(MUL, _dest(3, "x"), _temp(1, "w"), _float_literal(0.03125)),
        *original[60:84],
        _instruction(IGE, _dest(6, "w"), _temp(4, "w"), (0x4001, 32)),
        *original[85:125],
        *_smoothstep_fade(0, "y", "z"),
        *original[128:],
    ]


def _update_ss_stats(stock_stats, original, patched, temp_count):
    stats = list(unpack("<29I", stock_stats))
    changes = Counter(map(_opcode, patched))
    changes.subtract(map(_opcode, original))

    stats[0] += len(patched) - len(original)
    stats[1] = temp_count
    stats[4] += sum(changes[op] for op in (
        ADD, DIV, DP2, DP3, EXP, FRC, GE, LOG, LT, MAD, MAX, MIN, MUL, ROUND_NI, RSQ, SQRT
    ))
    stats[5] += changes[IADD] + changes[IEQ] + changes[IGE] + changes[IMAD] + changes[INE]
    stats[6] += changes[AND] + changes[OR]
    stats[7] += changes[IF] + changes[RET]
    stats[8] += changes[IF]
    stats[19] += changes[MOV]
    stats[20] += changes[MOVC]
    stats[21] += changes[FTOI] + changes[FRC]
    return pack("<29I", *stats)


def patch_ss_dxbc(stock: bytes, stage_index: int) -> bytes:
    """Patch a stock ss_shadows pixel shader stage (1..4)."""
    if stage_index not in SS_PATCHED_STAGE_INDICES:
        raise ValueError(f"Stage {stage_index} is not a patched ss_shadows stage")

    chunks = _read_chunks(stock)
    program = chunks[b"SHDR"]
    digest = sha256(program).hexdigest()
    version, original = _parse_program(program)

    if stage_index in JITTERED_STAGE_INDICES:
        if digest != JITTERED_PROGRAM_SHA256:
            raise ValueError(f"Stock ss_shadows stage {stage_index} SHDR digest mismatch")
        temp_count = original[JITTERED_TEMP_INDEX][1]
        patched = _patch_jittered(original)
    else:
        if digest != UNJITTERED_PROGRAM_SHA256:
            raise ValueError(f"Stock ss_shadows stage {stage_index} SHDR digest mismatch")
        temp_count = original[UNJITTERED_TEMP_INDEX][1]
        patched = _patch_unjittered(original)

    chunks[b"SHDR"] = _write_program(version, patched)
    chunks[b"STAT"] = _update_ss_stats(chunks[b"STAT"], original, patched, temp_count)
    return _write_chunks(chunks)


def _ss_probe(cell, masks, out_reg, cell_count):
    """Draw a top-left corner checkerboard marker in v2.xy over [0.02, 0.08) x [0.08, 0.14)."""
    scale = cell_count / 0.06
    yield from _checker_bounds(cell, masks, (scale, scale), (-0.02 * scale, -0.08 * scale), cell_count)
    yield _instruction(IF | 0x00040000, _temp(masks, "x"))
    yield from _checker_opacity(cell)
    yield _instruction(MOV, out_reg, _temp(cell, "x"))
    yield _instruction(RET)
    yield _instruction(ENDIF)


def probe_ss_stage(stock: bytes, stage_index: int) -> bytes:
    """Insert a top-left corner coverage probe into a patched ss_shadows stage."""
    base = patch_ss_dxbc(stock, stage_index)
    chunks = _read_chunks(base)
    version, original = _parse_program(chunks[b"SHDR"])

    temp_index = JITTERED_TEMP_INDEX if stage_index in JITTERED_STAGE_INDICES else UNJITTERED_TEMP_INDEX
    if _opcode(original[temp_index]) != DCL_TEMPS:
        raise ValueError("Unexpected dcl_temps position in patched ss_shadows program")
    if _opcode(original[-4]) != MOV or original[-4][1:3] != OUTPUT_O0:
        raise ValueError("Unexpected output instruction in patched ss_shadows program")

    base_temps = original[temp_index][1]
    temp_count = base_temps + 2
    insert_at = temp_index + 1
    cell_count = 2 if stage_index in JITTERED_STAGE_INDICES else 4

    patched = original[:insert_at]
    patched[temp_index] = _instruction(DCL_TEMPS, (temp_count,))
    patched.extend(_ss_probe(base_temps, base_temps + 1, original[-4][1:3], cell_count))
    patched.extend(original[insert_at:])

    chunks[b"SHDR"] = _write_program(version, patched)
    chunks[b"STAT"] = _update_ss_stats(chunks[b"STAT"], original, patched, temp_count)
    return _write_chunks(chunks)
