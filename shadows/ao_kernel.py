"""Full-precision depth for the screen-space ambient occlusion of the verified EU shaders.

Stages 1, 2 and 4 of ``ssao/ao.{10,11}.dx11.fxo`` take their occlusion taps from
``g_LowPrecisionDepthTexturePOINTSampler`` (t0): a half-resolution R16_FLOAT copy of the
hierarchical-Z map. Sixteen-bit floats keep about 11 bits of the depth value, so a distant
surface collapses into a few depth terraces. SSAO reads every terrace step as an occluder:
dark arcs across walls and towers, as large as the terraces get on screen, so sniper zoom
magnifies them. Captured on a zoomed water tower: 551 distinct R32F depths, 15 after R16F.

The same stages already bind that R32_FLOAT hierarchical-Z map (``g_hierarchicalZMap``, t2).
Each tap reads it instead, with the same sampler, coordinates and level 0, when the camera is
zoomed in. The map is eight times larger in memory, which triples the cost of the pass, and
without zoom the steps are too small to matter: over the saved frames the result then differs by
1 of 255 steps on average. So wider views keep the stock copy. Every pixel of a frame takes the
same side of that branch.

Stage 3 uses ao_horizon.hlsl to compute elevation from squared distance. In zoom it reads
precise depth for the two inner taps in each direction and the copy for the two outer ones.
Reflection, signatures and bindings are unchanged.
"""

from pathlib import Path

from asm_kernel import replace_program
from shadow_kernel import (
    DCL_TEMPS, ELSE, ENDIF, IF, LT, MUL, SAMPLE_L, _abs, _constant, _dest, _float_literal, _instruction, _opcode,
    _parse_program, _read_chunks, _temp, _update_stats, _write_chunks, _write_program,
)

AO_SOURCE = Path(__file__).with_name("ao_horizon.hlsl")
AO_PATCHED_STAGE_INDICES = frozenset((1, 2, 3, 4))
LOW_PRECISION_DEPTH_SLOT = 0
HIERARCHICAL_Z_SLOT = 2
OPERAND_RESOURCE = 7
DECLARATIONS = range(0x58, 0x6B)

# Read exact depth when half the vertical view angle is under this tangent (a 44 degree view).
# The game's normal camera is 53 degrees or wider and its weakest sniper zoom 30 or narrower.
ZOOMED_TANGENT = 0.4
PER_VIEW = 3
CAMERA_CORNER_ROW = 40  # g_cameraDirsVS: view-space corner of the far plane, in metres
FAR_PLANE_ROW = 70  # g_farPlane.x: distance of that plane


def _operand_length(words, position):
    """Dwords used by the SM4 operand starting at ``words[position]``."""
    token = words[position]
    length = 1 + (token >> 31)  # an extended operand token follows when bit 31 is set
    if (token >> 12) & 0xFF in (4, 5):  # immediate32 / immediate64 literal
        count = (1, 4)[(token & 3) == 2]
        return length + count * (2 if (token >> 12) & 0xFF == 5 else 1)
    for dimension in range((token >> 20) & 3):
        representation = (token >> (22 + 3 * dimension)) & 7
        if representation in (0, 1):  # immediate32, immediate64
            length += 1 + representation
        elif representation in (2, 3):  # relative, immediate32 + relative
            length += (representation == 3) + _operand_length(words, position + length + (representation == 3))
        else:
            raise ValueError(f"Unsupported operand index representation {representation}")
    return length


def _resource_operand(instruction):
    """Index of the resource-slot dword in a sample_l instruction."""
    position = 1
    while instruction[position - 1] >> 31:  # extended opcode tokens
        position += 1
    for _ in range(2):  # destination, address
        position += _operand_length(instruction, position)
    token = instruction[position]
    if (token >> 12) & 0xFF != OPERAND_RESOURCE or (token >> 20) & 3 != 1 or token >> 31:
        raise ValueError("Unexpected sample_l resource operand")
    return position + 1


def patch_ao_dxbc(stock: bytes, stage_index: int) -> bytes:
    if stage_index not in AO_PATCHED_STAGE_INDICES:
        raise ValueError(f"SSAO stage {stage_index} has no full-precision depth patch")
    chunks = _read_chunks(stock)
    if stage_index == 3:
        return replace_program(chunks, AO_SOURCE.read_bytes(), b"ps_4_0")
    version, parsed = _parse_program(chunks[b"SHDR"])
    body = next(i for i, instruction in enumerate(parsed) if _opcode(instruction) not in DECLARATIONS)
    temps, = (i for i, instruction in enumerate(parsed[:body]) if _opcode(instruction) == DCL_TEMPS)
    zoomed = parsed[temps][1]  # a register of our own
    patched = parsed[:body]
    patched[temps] = _instruction(DCL_TEMPS, (zoomed + 1,))
    patched.append(_instruction(MUL, _dest(zoomed, "x"), _constant(PER_VIEW, FAR_PLANE_ROW, "x"),
                                _float_literal(ZOOMED_TANGENT)))
    patched.append(_instruction(LT, _dest(zoomed, "x"), _abs(_constant(PER_VIEW, CAMERA_CORNER_ROW, "y")),
                                _temp(zoomed, "x")))
    redirected = 0
    for instruction in parsed[body:]:
        slot = _resource_operand(instruction) if _opcode(instruction) == SAMPLE_L else 0
        if not slot or instruction[slot] != LOW_PRECISION_DEPTH_SLOT:
            patched.append(instruction)
            continue
        exact = (*instruction[:slot], HIERARCHICAL_Z_SLOT, *instruction[slot + 1:])
        patched += [_instruction(IF | 0x00040000, _temp(zoomed, "x")), exact, _instruction(ELSE), instruction,
                    _instruction(ENDIF)]
        redirected += 1
    if redirected == 0:
        raise ValueError(f"SSAO stage {stage_index} has no low-precision depth taps")
    chunks[b"SHDR"] = _write_program(version, patched)
    chunks[b"STAT"] = _update_stats(chunks[b"STAT"], parsed, patched, zoomed + 1)
    return _write_chunks(chunks)
