"""Smooth PCF for the verified World of Tanks EU dynamic-shadow pixel shaders.

The stock projection, atlas bindings, cascade selection and fade range remain in
the shader. The filter is a box convolved with bilinear weights (4x4 texels for
dynamic shadows, 6x6 for trees), sized from resinfo on the bound atlas, so shadow
edges ramp smoothly instead of stair-stepping when a cascade is magnified. The
game's comparison sampler (SS_DEPTH_ATLAS) is linear, so one tap covers 2x2
texels: 4 and 9 taps in place of 16 and 36, for the same picture. Signatures and reflection data are
retained.

Dynamic-shadow stages also sharpen magnified edges, sample up to the real tile
border and ease cascade transitions (EU captures of 2026-12-10:
the 6x6 filter was as wide as a handrail, and the stock bounds put solid false
shadows on the player's own turret in close-ups).

Dynamic-shadow stages (not trees) also take a receiver slope-scaled bias: the
receiver's depth slope per atlas texel comes from screen derivatives of its
shadow coordinates, and the comparison depth moves toward the light by
RECEIVER_SLOPE_BIAS texels of that slope (capped near 0.5 cm on the proxy's atlases, 2 cm on
the stock one). The caster pass bias is
too small for the filter footprint, so lit armour shadowed itself in a
per-triangle pattern (EU captures 135158, 140209-140216). The secondary
cascade takes derivatives before its branch. Only pixels that blend maps
need the second slope calculation and filter.
"""

from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from math import sin
from struct import pack, unpack, unpack_from


TEMP_DECLARATION_INDEX = 12
CAMERA_RECONSTRUCTION_INDEX = 18
PCF_TEMP_DECLARATION_INDEX = 10
PCF_CAMERA_RECONSTRUCTION_INDEX = 16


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
PCF_BLEND_PRIMARY_3 = FilterRegisters(0, "z", (4, "x"), 2, (1, "z"), (1, "w"), (0, "y"))
PCF_BLEND_SECONDARY_3 = FilterRegisters(2, "z", (1, "x"), 4, (1, "z"), (1, "w"), (0, "z"))
PCF_BLEND_PRIMARY_9 = FilterRegisters(0, "z", (4, "x"), 2, (1, "z"), (1, "w"), (0, "x"))
PCF_BLEND_SECONDARY_9 = FilterRegisters(2, "z", (1, "x"), 4, (1, "z"), (1, "w"), (0, "y"))
PCF_SINGLE_CASCADE = FilterRegisters(0, "z", (1, "y"), 2, (1, "z"), (1, "w"), (0, "x"))


@dataclass(frozen=True)
class StockLayout:
    program_sha256: str
    filter_start: int
    filter_end: int
    blend_start: int = 0
    blend_else: int = 0
    atlas_slot: int = 2
    temp_declaration_index: int = TEMP_DECLARATION_INDEX
    camera_reconstruction_index: int = CAMERA_RECONSTRUCTION_INDEX
    primary_registers: FilterRegisters = SINGLE_CASCADE
    secondary_registers: FilterRegisters | None = None
    tail_fix: str = ""
    clamp_unit_uv: bool = False
    receiver_bias: bool = True


# Instruction indices in the stock SHDR token streams. The two EU effects
# contain identical programs at these indices. For blended variants, keep the
# three instructions at blend_start (hoist the projection fetch above test and if)
# and the three at blend_else (else, default visibility, endif).
STOCK_LAYOUTS = {
    1: StockLayout("a410cefdc23af8d5fc5334e476f1da42115f3f10e62a083118f8a1712b4f21e4",
                   96, 338, 270, 331,
                   primary_registers=BLEND_PRIMARY, secondary_registers=BLEND_SECONDARY),
    2: StockLayout("7bb50e873c751491e0aec01004f10fd7e269170285e9896898b80e77d75cf256",
                   75, 252),
    3: StockLayout("5c99c802f458eb8c65a7cac4ca8f1a75e408a7a9183048d58fd22bf0863656d5",
                   96, 464, 363, 457,
                   primary_registers=BLEND_PRIMARY, secondary_registers=BLEND_SECONDARY),
    4: StockLayout("7dbb892d9282e6c4be681c54e0a00cdbc51f041bbea6a5cfd2a1ac6308bf0d0b",
                   75, 345),
    5: StockLayout("7ff1997dafa91a0cbb1af6796660a04315f07a82a9d3721ebf1098d69756d5b2",
                   94, 125, 106, 121,
                   atlas_slot=1,
                   temp_declaration_index=PCF_TEMP_DECLARATION_INDEX,
                   camera_reconstruction_index=PCF_CAMERA_RECONSTRUCTION_INDEX,
                   primary_registers=PCF_BLEND_PRIMARY_3,
                   secondary_registers=PCF_BLEND_SECONDARY_3,
                   tail_fix="blend_diff"),
    6: StockLayout("12d22a0143c5df90ca1150a2e2b876cbc7e6152459a1fa6ec2f654afaef0d33e",
                   73, 88,
                   atlas_slot=1,
                   temp_declaration_index=PCF_TEMP_DECLARATION_INDEX,
                   camera_reconstruction_index=PCF_CAMERA_RECONSTRUCTION_INDEX,
                   primary_registers=PCF_SINGLE_CASCADE,
                   tail_fix="single_fade"),
    7: StockLayout("e348170181432d7ebe2ed49ae919350d550044e2f500616d7fcf9a6960df9ad2",
                   94, 164, 126, 161,
                   atlas_slot=1,
                   temp_declaration_index=PCF_TEMP_DECLARATION_INDEX,
                   camera_reconstruction_index=PCF_CAMERA_RECONSTRUCTION_INDEX,
                   primary_registers=PCF_BLEND_PRIMARY_9,
                   secondary_registers=PCF_BLEND_SECONDARY_9),
    8: StockLayout("e9c3ec965c3e4a80afd7ed8708209bc41eeb3d960baafc540d9f53751c255e8e",
                   73, 105,
                   atlas_slot=1,
                   temp_declaration_index=PCF_TEMP_DECLARATION_INDEX,
                   camera_reconstruction_index=PCF_CAMERA_RECONSTRUCTION_INDEX,
                   primary_registers=PCF_SINGLE_CASCADE),
    9: StockLayout("a6055535be5008a3559281bfa2cba61733adee4fc3108a499d8ce79fab594234",
                   136, 378, 310, 371,
                   primary_registers=BLEND_PRIMARY, secondary_registers=BLEND_SECONDARY),
    10: StockLayout("795947409f6f5c80d321e71e7d008827915e256fdcb14ebdf0c86531cb547221",
                    101, 278),
    11: StockLayout("d07d890632548ce0d73841fd9fff20a121122d36fa1e87ddab0e48081a056f20",
                    136, 504, 403, 497,
                    primary_registers=BLEND_PRIMARY, secondary_registers=BLEND_SECONDARY),
    12: StockLayout("e3781107bde1db40feb65677c7931506e84cdc7b0ef5bab0c17dc98e64a56c00",
                    101, 371),
    13: StockLayout("dd8ab4b98d64df7c051cdb36659fd6b40a32a3fadb36a80090df662a086c3ace",
                    134, 165, 146, 161,
                    atlas_slot=1,
                    temp_declaration_index=PCF_TEMP_DECLARATION_INDEX,
                    camera_reconstruction_index=PCF_CAMERA_RECONSTRUCTION_INDEX,
                    primary_registers=PCF_BLEND_PRIMARY_3,
                    secondary_registers=PCF_BLEND_SECONDARY_3,
                    tail_fix="blend_diff"),
    14: StockLayout("663935c0be3eab4c3a864b3e50aa4259905f220b1e1371defc42bdc730d7e777",
                    99, 114,
                    atlas_slot=1,
                    temp_declaration_index=PCF_TEMP_DECLARATION_INDEX,
                    camera_reconstruction_index=PCF_CAMERA_RECONSTRUCTION_INDEX,
                    primary_registers=PCF_SINGLE_CASCADE,
                    tail_fix="single_fade"),
    15: StockLayout("49de11b1e080c1217b3c231a6d7e07f5abbcda326d4d7ddeade7e57640884f0f",
                    134, 204, 166, 201,
                    atlas_slot=1,
                    temp_declaration_index=PCF_TEMP_DECLARATION_INDEX,
                    camera_reconstruction_index=PCF_CAMERA_RECONSTRUCTION_INDEX,
                    primary_registers=PCF_BLEND_PRIMARY_9,
                    secondary_registers=PCF_BLEND_SECONDARY_9),
    16: StockLayout("e8cb399243896e0158726b6936b92fec28f75d3dee18e456999761cb0f61e0fd",
                    99, 131,
                    atlas_slot=1,
                    temp_declaration_index=PCF_TEMP_DECLARATION_INDEX,
                    camera_reconstruction_index=PCF_CAMERA_RECONSTRUCTION_INDEX,
                    primary_registers=PCF_SINGLE_CASCADE),
    17: StockLayout("060ae17aac3faf9d9982d0b2ad59cfc26fd99361863eeb2fe7e0641e0e2d606e",
                    52, 53,
                    atlas_slot=1,
                    temp_declaration_index=PCF_TEMP_DECLARATION_INDEX,
                    camera_reconstruction_index=PCF_CAMERA_RECONSTRUCTION_INDEX,
                    primary_registers=PCF_SINGLE_CASCADE,
                    clamp_unit_uv=True,
                    receiver_bias=False),
    18: StockLayout("e7ac8023aeb58b6df15811f20cab8c7d2f777cf0129cb6ebbb16ea805cc29061",
                    60, 70,
                    atlas_slot=1,
                    temp_declaration_index=PCF_TEMP_DECLARATION_INDEX,
                    camera_reconstruction_index=PCF_CAMERA_RECONSTRUCTION_INDEX,
                    primary_registers=PCF_SINGLE_CASCADE,
                    tail_fix="tree_fade",
                    clamp_unit_uv=True,
                    receiver_bias=False),
}
TREE_STAGE_INDICES = frozenset((17, 18))
PATCHED_STAGE_INDICES = frozenset(idx for idx in STOCK_LAYOUTS if idx not in TREE_STAGE_INDICES)
COVERAGE_STAGE_INDICES = PATCHED_STAGE_INDICES


# Texels per axis (even). Weights per axis are (1 - f, 1, ..., 1, f) / (taps - 1) on
# texels floor(t) - taps / 2 + 1 .. floor(t) + taps / 2, where t is the receiver
# in texel-centre units, so the footprint stays centred on the receiver.
DYNAMIC_TAPS = 4
TREE_TAPS = 6

# Start easing the visibility curve once the filter spans this many pixels.
# At twice that width use full smoothstep (peak slope 1.5, no clipping).
SHARP_EDGE_PIXELS = 1.5
# Up to this many smoothsteps in a row on magnified edges: 2 reaches peak slope 2.25 at three
# times SHARP_EDGE_PIXELS, still monotonic. The stable own-vehicle cascade (7.5 mm texels,
# EU captures 2026-12-15) is ~4 px per texel in close-ups, so one smoothstep left soft edges.
SHARPEN_PASSES = 2.0

# The stock bounds in cb0[49 + cascade] keep 12 texels of the 2048x3072 atlas free on every
# side for its wide filter. Clamping there moves the taps of receivers near the border onto
# unrelated texels. Give back all but half a texel.
BOUNDS_MARGIN = (11.5 / 2048, 11.5 / 3072)

# The near cascade blends into the next one over this share of its box half-size (stock: a flat
# 4 m), kept between these limits: ~2 m on the arcade box (half ~14 m), where the next cascade's
# texels are ten times larger, and several metres on the sniper focus band (half 30-40 m),
# where a 2 m fade left a visible seam (EU captures 16278, 22623).
NEAR_BLEND_SHARE = 0.15
NEAR_BLEND_MIN_METRES = 0.25  # compact vehicle bands and their small screen-edge guard
NEAR_BLEND_MAX_METRES = 8.0
STOCK_NEAR_BLEND_METRES = 4.0
NEAR_CASCADE_HALF_ROW = 29  # cb0: g_cascadeData[7 * 2 + 6], the near cascade box half-extents
MIDDLE_CASCADE_HALF_ROW = 22
MIDDLE_BLEND_SHARE = 0.20
STOCK_MIDDLE_BLEND_METRES = 7.0

ADD = 0x00
AND = 0x01
DERIV_RTX = 0x0B
DERIV_RTY = 0x0C
DIV = 0x0E
DP2 = 0x0F
DP3 = 0x10
ELSE = 0x12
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
RESINFO = 0x3D
RET = 0x3E
ROUND_NI = 0x41
RSQ = 0x44
SAMPLE_C_LZ = 0x47
SAMPLE_L = 0x48
DCL_TEMPS = 0x68
COMPONENTS = "xyzw"

# The stock programs use r0 to r6. SCRATCH holds the bilinear fraction (xy) and
# the texel (zw) per cascade; TEXEL.xy keeps the atlas texel size across both
# cascades and TEXEL.z accumulates one tap row.
SCRATCH = 7
TEXEL = 8
# Receiver bias: GRADIENT.x carries |dz/du| + |dz/dv| (per texel) from _receiver_slope
# to its filter, DERIVATIVE is scratch. TEXEL.w is the biased comparison depth.
# GRADIENT.y carries the edge sharpening factor, BOUNDS the widened tile bounds.
GRADIENT = 9
DERIVATIVE = 10
BOUNDS = 11
# Weights of the first and last texel pair per axis, and a tap position (tree stages only).
PAIR = 12
TAP = 13

SATURATE = 0x2000  # opcode flag: clamp the result to [0, 1]

# Comparison depth moves toward the light by this many texels of receiver depth slope.
RECEIVER_SLOPE_BIAS = 3.0
# Largest total bias in depth units (EU cascades: ~0.0017 per metre). Grazing receivers and
# silhouettes would otherwise push it far enough to erase contact shadows (fender on tracks).
# Rigid tank casters are front-culled by the proxy (FrontCullCasterVS), so the cap can be tight.
RECEIVER_BIAS_LIMIT = 8.5e-6  # about 0.5 cm
# Without the proxy the atlas keeps its stock 2048-texel width, casters keep their front faces and
# depth stays 24-bit: the tight cap left diagonal stripes on lit armour (replay frames 16734
# draw 5585, 23460 draw 3814). The shader picks this looser cap from the atlas width it reads.
STOCK_ATLAS_BIAS_LIMIT = 3.5e-5  # about 2 cm
# The high-quality vehicle stage (shadow_resolve.hlsl) lets the cap grow with the cascade's texel on the
# proxy's atlases, up to a length that still keeps a coarse cascade's shadows on their own vehicle.
RECEIVER_BIAS_TEXELS = 4.0
RECEIVER_BIAS_MAX_METRES = 0.08
SCALED_ATLAS_MIN_WIDTH = 2500  # the proxy's atlases are 4096 texels wide or more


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


def _atlas_texel_size(atlas_slot):
    """TEXEL.xy = 1 / atlas size, read from the bound atlas (any proxy scale)."""
    yield _instruction(RESINFO, _dest(SCRATCH, "xy"), (0x4001, 0),
                       (0x00107000 | _swizzle("xyzw"), atlas_slot))
    yield _instruction(DIV, _dest(TEXEL, "xy"),
                       _float_literal(1.0, 1.0, 1.0, 1.0), _temp(SCRATCH, "xyxx"))


def _abs(operand):
    return operand[0] | 0x80000000, 0x81, *operand[1:]


def _receiver_derivatives(projection, depth_component):
    """Keep projected texels for the filter and take derivatives before branching."""
    uv = _temp(SCRATCH, "xyxx")
    depth = _temp(projection, depth_component)
    yield _instruction(DIV, _dest(SCRATCH, "xy"), _temp(projection, "xyxx"), _temp(TEXEL, "xyxx"))
    yield _instruction(DERIV_RTX, _dest(GRADIENT, "xy"), uv)
    yield _instruction(DERIV_RTY, _dest(DERIVATIVE, "zw"), _temp(SCRATCH, "xxxy"))
    yield _instruction(DERIV_RTX, _dest(GRADIENT, "z"), depth)
    yield _instruction(DERIV_RTY, _dest(GRADIENT, "w"), depth)


def _receiver_slope():
    """Solve the receiver plane for slope bias (x) and sharpening strength (y)."""
    a, b = DERIVATIVE, GRADIENT
    yield _instruction(MUL, _dest(a, "x"), _temp(b, "x"), _temp(a, "w"))
    yield _instruction(MAD, _dest(a, "x"), _neg(_temp(b, "y")), _temp(a, "z"), _temp(a, "x"))  # det
    yield _instruction(MUL, _dest(a, "y"), _temp(b, "z"), _temp(a, "w"))
    yield _instruction(MAD, _dest(a, "y"), _neg(_temp(b, "y")), _temp(b, "w"), _temp(a, "y"))  # dz/du * det
    yield _instruction(MUL, _dest(a, "w"), _temp(b, "x"), _temp(b, "w"))
    yield _instruction(MAD, _dest(a, "w"), _neg(_temp(b, "z")), _temp(a, "z"), _temp(a, "w"))  # dz/dv * det
    yield _instruction(DIV, _dest(b, "xy"), _temp(a, "ywyy"), _temp(a, "xxxx"))
    yield _instruction(ADD, _dest(b, "x"), _abs(_temp(b, "x")), _abs(_temp(b, "y")))
    yield _instruction(MUL, _dest(b, "x"), _temp(b, "x"), _float_literal(RECEIVER_SLOPE_BIAS))
    yield _instruction(LT, _dest(a, "y"), _float_literal(1.0 / SCALED_ATLAS_MIN_WIDTH), _temp(TEXEL, "x"))
    yield _instruction(MOVC, _dest(a, "y"), _temp(a, "y"),
                       _float_literal(STOCK_ATLAS_BIAS_LIMIT), _float_literal(RECEIVER_BIAS_LIMIT))
    # min returns the non-NaN operand, so a degenerate Jacobian ends at the limit.
    yield _instruction(MIN, _dest(b, "x"), _temp(b, "x"), _temp(a, "y"))
    # The edge is DYNAMIC_TAPS - 1 texels wide, and 1 / sqrt(|det|) is screen pixels per texel.
    yield _instruction(RSQ, _dest(b, "y"), _abs(_temp(a, "x")))
    yield _instruction(MAD, _dest(b, "y"), _temp(b, "y"),
                       _float_literal((DYNAMIC_TAPS - 1) / SHARP_EDGE_PIXELS), _float_literal(-1.0))
    yield _instruction(MAX, _dest(b, "y"), _temp(b, "y"), _float_literal(0.0))
    yield _instruction(MIN, _dest(b, "y"), _temp(b, "y"), _float_literal(SHARPEN_PASSES))


def _pcf(registers, atlas_slot=2, clamp_unit_uv=False, receiver_bias="none"):
    """Filter atlas visibility with a bilinear-weighted box, one linear comparison tap per 2x2 texels.

    Along one axis the taps cover texel pairs. The first pair has texel weights (1 - f, 1), the last
    one (1, f) and the others (1, 1), so a linear tap between the two texels, scaled by their sum,
    returns the same value as two point taps. 4x4 texels take 4 taps and 6x6 take 9.

    "prepared" reuses the secondary derivatives taken before the blend branch.
    """
    taps = TREE_TAPS if clamp_unit_uv else DYNAMIC_TAPS
    first_texel = 1.5 - taps / 2  # centre of the first texel relative to floor(t)
    uv = registers.coordinates
    depth = _temp(registers.projection, registers.depth_component)
    if receiver_bias != "none":
        if receiver_bias == "compute":
            yield from _receiver_derivatives(registers.projection, registers.depth_component)
        elif receiver_bias != "prepared":
            raise ValueError(f"Unsupported receiver_bias {receiver_bias!r}")
        yield from _receiver_slope()
        yield _instruction(ADD, _dest(TEXEL, "w"), _neg(_temp(GRADIENT, "x")), depth)
        depth = _temp(TEXEL, "w")
    depth_atlas = 0x00107000 | _swizzle("xxxx"), atlas_slot
    comparison_sampler = 0x00106000, 1
    visibility = _temp(*registers.visibility)
    sample = _temp(*registers.sample)

    # t = uv * size - 0.5; SCRATCH.xy = frac(t), SCRATCH.zw = floor(t).
    if receiver_bias == "none":
        yield _instruction(DIV, _dest(SCRATCH, "xy"),
                           _temp(registers.projection, "xyxx"), _temp(TEXEL, "xyxx"))
    yield _instruction(ADD, _dest(SCRATCH, "xy"),
                       _temp(SCRATCH, "xyxx"), _float_literal(-0.5, -0.5, 0.0, 0.0))
    yield _instruction(ROUND_NI, _dest(SCRATCH, "zw"), _temp(SCRATCH, "xxxy"))
    yield _instruction(ADD, _dest(SCRATCH, "xy"),
                       _temp(SCRATCH, "xyxx"), _neg(_temp(SCRATCH, "zwzz")))

    # PAIR = weight of the first (xy) and last (zw) texel pair. Their taps sit 1 / (2 - f) after
    # the first texel and 1 / (1 + f) before the last one.
    last = first_texel + taps - 1
    yield _instruction(MAD, _dest(PAIR, "xyzw"), _temp(SCRATCH, "xyxy"),
                       _float_literal(-1.0, -1.0, 1.0, 1.0), _float_literal(2.0, 2.0, 1.0, 1.0))
    yield _instruction(DIV, _dest(uv, "xyzw"), _float_literal(1.0, 1.0, -1.0, -1.0), _temp(PAIR, "xyzw"))
    yield _instruction(ADD, _dest(uv, "xyzw"), _temp(uv, "xyzw"), _temp(SCRATCH, "zwzw"))
    yield _instruction(ADD, _dest(uv, "xyzw"), _temp(uv, "xyzw"),
                       _float_literal(first_texel, first_texel, last, last))
    yield _instruction(MUL, _dest(uv, "xyzw"), _temp(uv, "xyzw"), _temp(TEXEL, "xyxy"))

    # Tree stages (CB0[23] only) clamp to [0, 1] rather than reading cb0[49 + cascade].
    if clamp_unit_uv:
        min_uv, max_uv = _float_literal(0.0), _float_literal(1.0)
    else:
        u, v = BOUNDS_MARGIN
        yield _instruction(ADD, _dest(BOUNDS, "xyzw"), _relative_constant(49, registers.cascade, "xyzw"),
                           _float_literal(-u, -v, u, v))
        min_uv, max_uv = _temp(BOUNDS, "xyxy"), _temp(BOUNDS, "zwzw")
    yield _instruction(MAX, _dest(uv, "xyzw"), _temp(uv, "xyzw"), min_uv)
    yield _instruction(MIN, _dest(uv, "xyzw"), _temp(uv, "xyzw"), max_uv)
    columns = [(_temp(PAIR, "x"), uv, "x"), (_temp(PAIR, "z"), uv, "z")]
    rows = [(_temp(PAIR, "y"), uv, "y"), (_temp(PAIR, "w"), uv, "w")]
    if taps == 6:  # the middle pair: both texels count fully
        yield _instruction(ADD, _dest(SCRATCH, "zw"), _temp(SCRATCH, "zzzw"),
                           _float_literal(0.0, 0.0, first_texel + 2.5, first_texel + 2.5))
        yield _instruction(MUL, _dest(SCRATCH, "zw"), _temp(SCRATCH, "zzzw"), _temp(TEXEL, "xxxy"))
        yield _instruction(MAX, _dest(SCRATCH, "zw"), _temp(SCRATCH, "zzzw"), min_uv)
        yield _instruction(MIN, _dest(SCRATCH, "zw"), _temp(SCRATCH, "zzzw"), max_uv)
        columns.insert(1, (_float_literal(2.0), SCRATCH, "z"))
        rows.insert(1, (_float_literal(2.0), SCRATCH, "w"))

    row = _temp(TEXEL, "z")
    for y, (row_weight, row_register, v) in enumerate(rows):
        for x, (weight, column_register, u) in enumerate(columns):
            if column_register == row_register:
                tap = _temp(column_register, u + v + "xx")
            else:
                tap = _temp(TAP, "xyxx")
                yield _instruction(MOV, _dest(TAP, "x"), _temp(column_register, u))
                yield _instruction(MOV, _dest(TAP, "y"), _temp(row_register, v))
            yield _instruction(SAMPLE_C_LZ, _dest(*registers.sample), tap,
                               depth_atlas, comparison_sampler, depth)
            if x == 0:
                yield _instruction(MUL, _dest(TEXEL, "z"), sample, weight)
            else:
                yield _instruction(MAD, _dest(TEXEL, "z"), sample, weight, row)
        if y == 0:
            yield _instruction(MUL, _dest(*registers.visibility), row, row_weight)
        else:
            yield _instruction(MAD, _dest(*registers.visibility), row, row_weight, visibility)

    yield _instruction(MUL, _dest(*registers.visibility), visibility, _float_literal(1.0 / (taps - 1) ** 2))
    if receiver_bias == "none":
        yield _instruction(MIN, _dest(*registers.result), visibility, _float_literal(1.0))
        return
    # Lerp from v to smoothstep(v), then from that to smoothstep(smoothstep(v)): weights
    # min(s, 1) and s - min(s, 1). Unlike a clamped contrast gain, this keeps weak coverage on
    # thin details. Reuse the now-dead row accumulator and pair weights.
    first, second, eased = _temp(PAIR, "x"), _temp(PAIR, "y"), _temp(PAIR, "z")
    yield _instruction(MIN, _dest(PAIR, "x"), _temp(GRADIENT, "y"), _float_literal(1.0))
    yield _instruction(ADD, _dest(PAIR, "y"), _temp(GRADIENT, "y"), _neg(first))
    for weight, source, target in ((first, visibility, _dest(PAIR, "z")),
                                   (second, eased, _dest(*registers.result))):
        yield _instruction(MAD, _dest(TEXEL, "z"), _neg(source), source, source)
        yield _instruction(MUL, _dest(TEXEL, "z"), row, weight)
        yield _instruction(MAD, _dest(GRADIENT, "y"), source, _float_literal(2.0), _float_literal(-1.0))
        yield _instruction(MAD | SATURATE, target, row, _temp(GRADIENT, "y"), source)


def _ease_transitions(instructions, blended):
    """Ease the stock edge weights after the box-distance reduction, before selection."""
    if blended:
        _shorten_middle_blend(instructions)
        _shorten_near_blend(instructions)
        weights = [(2, "z"), (2, "z"), (4, "z")]
        distance = _temp(1, "w")
    else:
        weights = [(2, "x")]
        distance = _temp(2, "x")
    start = 0
    for reg, component in weights:
        dst = _dest(reg, component)
        t = _temp(reg, component)
        edge = _instruction(ADD, dst, _neg(distance), _float_literal(1.0))
        start = instructions.index(edge, start) + 1
        # t*t*(3-2*t) keeps both endpoints and the original far fade range.
        instructions[start:start] = [
            _instruction(MAD, _dest(SCRATCH, "x"), t, _float_literal(-2.0), _float_literal(3.0)),
            _instruction(MUL, dst, t, t),
            _instruction(MUL, dst, t, _temp(SCRATCH, "x")),
        ]


def _shorten_near_blend(instructions):
    """Size the near cascade's blend from its box: the one `mul_sat r, r, 0.25` per stage.

    SCRATCH.x = 1 / clamp(NEAR_BLEND_SHARE * max(half.x, half.y), min, max) replaces the literal.
    """
    stock, = _float_literal(1.0 / STOCK_NEAR_BLEND_METRES)[1:]
    matches = [i for i, words in enumerate(instructions)
               if _opcode(words) == MUL and words[0] & SATURATE and words.count(stock) == 3]
    if len(matches) != 1:
        raise ValueError("Unexpected near-cascade blend distance in stock shader program")
    _scale_box_blend(instructions, matches[0], NEAR_CASCADE_HALF_ROW, NEAR_BLEND_SHARE, NEAR_BLEND_MAX_METRES)


def _shorten_middle_blend(instructions):
    """The second 7 m edge is the middle tile; the first is the distant fade."""
    stock, = _float_literal(1.0 / STOCK_MIDDLE_BLEND_METRES)[1:]
    matches = [i for i, words in enumerate(instructions)
               if _opcode(words) == MUL and words[0] & SATURATE and words.count(stock) == 3]
    if len(matches) != 2:
        raise ValueError("Unexpected middle-cascade blend distance in stock shader program")
    _scale_box_blend(instructions, matches[1], MIDDLE_CASCADE_HALF_ROW, MIDDLE_BLEND_SHARE,
                     STOCK_MIDDLE_BLEND_METRES)


def _scale_box_blend(instructions, index, half_row, share, max_metres):
    words = instructions[index]
    if len(words) != 10 or words[5] != 0x4002:  # dst (2) + temp source (2) + vec4 literal (5)
        raise ValueError("Unexpected cascade blend operands in stock shader program")
    blend = _temp(SCRATCH, "x")
    instructions[index:index + 1] = [
        _instruction(MAX, _dest(SCRATCH, "x"), _constant(0, half_row, "x"),
                     _constant(0, half_row, "y")),
        _instruction(MUL, _dest(SCRATCH, "x"), blend, _float_literal(share)),
        _instruction(MAX, _dest(SCRATCH, "x"), blend, _float_literal(NEAR_BLEND_MIN_METRES)),
        _instruction(MIN, _dest(SCRATCH, "x"), blend, _float_literal(max_metres)),
        _instruction(DIV, _dest(SCRATCH, "x"), _float_literal(1.0), blend),
        _instruction(MUL | SATURATE, (words[1], words[2]), (words[3], words[4]), _temp(SCRATCH, "xxxx")),
    ]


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


def _update_stats(stock_stats, original, patched, temp_count):
    stats = list(unpack("<29I", stock_stats))
    changes = Counter(map(_opcode, patched))
    changes.subtract(map(_opcode, original))

    # Retain stock input/output declarations and array-operation counters.
    stats[0] += len(patched) - len(original)
    stats[1] = temp_count
    stats[4] += sum(changes[op] for op in (
        ADD, DERIV_RTX, DERIV_RTY, DIV, DP2, DP3, GE, LT, MAD, MIN, MAX, MUL, ROUND_NI, RSQ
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


def _patch_program(program, stock_stats, config):
    if sha256(program).hexdigest() != config.program_sha256:
        raise ValueError("Stock shader program does not match the verified EU shader")

    version, original = _parse_program(program)
    if _opcode(original[config.temp_declaration_index]) != DCL_TEMPS:
        raise ValueError("Unexpected dcl_temps position in stock shader program")
    if _opcode(original[config.camera_reconstruction_index]) != MAD:
        raise ValueError("Unexpected camera reconstruction instruction in stock shader program")
    temp_count = TAP + 1 if config.clamp_unit_uv else PAIR + 1
    patched = original[:config.filter_start]
    patched[config.temp_declaration_index] = _instruction(DCL_TEMPS, (temp_count,))
    if config.receiver_bias:
        _ease_transitions(patched, bool(config.blend_start))
    patched.extend(_atlas_texel_size(config.atlas_slot))
    bias = "compute" if config.receiver_bias else "none"
    patched.extend(_pcf(config.primary_registers, config.atlas_slot, config.clamp_unit_uv, bias))
    if config.blend_start:
        if config.secondary_registers is None:
            raise ValueError("Blended shader layout requires secondary registers")
        test, branch, fetch = original[config.blend_start:config.blend_start + 3]
        secondary = config.secondary_registers
        if _opcode(fetch) != MOV or fetch[2] != secondary.projection:
            raise ValueError("Unexpected secondary projection fetch in stock shader program")
        # The verified fetch targets r2.xyz or r3.xyw, preserving the fade in r3.z.
        # Only the derivatives must run for the whole quad before the branch.
        patched.append(fetch)
        patched.extend(_receiver_derivatives(secondary.projection, secondary.depth_component))
        patched.extend((test, branch))
        patched.extend(_pcf(secondary, config.atlas_slot, config.clamp_unit_uv, "prepared"))
        patched.extend(original[config.blend_else:config.blend_else + 3])
    if config.tail_fix == "blend_diff":
        patched.append(_instruction(ADD, _dest(0, "x"), _neg(_temp(0, "y")), _temp(0, "z")))
    elif config.tail_fix == "single_fade":
        patched.append(_instruction(ADD, _dest(0, "y"), _neg(_temp(0, "x")), _float_literal(1)))
        patched.extend(original[config.filter_end - 3:config.filter_end - 1])
        patched.append(_instruction(ADD, _dest(0, "x"), _temp(0, "y"), _temp(0, "x")))
    elif config.tail_fix == "tree_fade":
        patched.append(_instruction(ADD, _dest(0, "y"), _neg(_temp(0, "x")), _float_literal(1.0)))
        patched.append(_instruction(MAD, _dest(0, "x"), _temp(0, "w"), _temp(0, "y"), _temp(0, "x")))
    elif config.tail_fix:
        raise ValueError(f"Unsupported tail_fix {config.tail_fix!r}")
    patched.extend(original[config.filter_end:])

    return _write_program(version, patched), _update_stats(stock_stats, original, patched, temp_count)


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
    """Replace the stock PCSS or PCF sampling code in a supported stock DXBC shader."""
    config = STOCK_LAYOUTS.get(stage_index)
    if config is None:
        raise ValueError(f"Stage {stage_index} has no compact shadow filter")
    chunks = _read_chunks(stock)
    chunks[b"SHDR"], chunks[b"STAT"] = _patch_program(
        chunks[b"SHDR"], chunks[b"STAT"], config
    )
    return _write_chunks(chunks)


def probe_stage(stock: bytes, stage_index: int) -> bytes:
    """Show whether this receiver selects the revised filter or a stock route."""
    if stage_index not in COVERAGE_STAGE_INDICES:
        raise ValueError(f"Stage {stage_index} has no coverage probe")
    layout = STOCK_LAYOUTS[stage_index]
    base = patch_dxbc(stock, stage_index)
    chunks = _read_chunks(base)
    version, original = _parse_program(chunks[b"SHDR"])
    temp_index = layout.temp_declaration_index
    if _opcode(original[temp_index]) != DCL_TEMPS:
        raise ValueError("Unexpected dcl_temps position in probe shader program")
    base_temps = original[temp_index][1]
    temp_count = base_temps + 2
    insert_at = layout.camera_reconstruction_index
    cell_count = 5 if stage_index in TREE_STAGE_INDICES else 3

    patched = original[:insert_at]
    patched[temp_index] = _instruction(DCL_TEMPS, (temp_count,))
    patched.extend(_coverage_probe(base_temps, base_temps + 1, original[-3:], cell_count))
    patched.extend(original[insert_at:])
    chunks[b"SHDR"] = _write_program(version, patched)
    chunks[b"STAT"] = _update_stats(chunks[b"STAT"], original, patched, temp_count)
    return _write_chunks(chunks)
