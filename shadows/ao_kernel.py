"""Full-precision depth for the screen-space ambient occlusion of the verified EU shaders.

Stages 1-4 of ``ssao/ao.{10,11}.dx11.fxo`` take their occlusion taps from
``g_LowPrecisionDepthTexturePOINTSampler`` (t0): a half-resolution R16_FLOAT copy of the
hierarchical-Z map. Sixteen-bit floats keep about 11 bits of the depth value, so a distant
surface collapses into a few depth terraces. SSAO reads every terrace step as an occluder:
dark arcs across walls and towers, as large as the terraces get on screen, so sniper zoom
magnifies them. Captured on a zoomed water tower: 551 distinct R32F depths, 15 after R16F.

The same stages already bind that R32_FLOAT hierarchical-Z map (``g_hierarchicalZMap``, t2).
The patch points each tap's ``sample_l`` at t2 instead of t0, keeping its point sampler,
coordinates and level 0, so taps read exact depth. Reflection, signatures and bindings are
unchanged; the engine still fills t0, which no patched instruction reads.
"""

from shadow_kernel import SAMPLE_L, _opcode, _parse_program, _read_chunks, _write_chunks, _write_program

AO_PATCHED_STAGE_INDICES = frozenset((1, 2, 3, 4))
LOW_PRECISION_DEPTH_SLOT = 0
HIERARCHICAL_Z_SLOT = 2
OPERAND_RESOURCE = 7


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
    version, parsed = _parse_program(chunks[b"SHDR"])
    instructions = [list(instruction) for instruction in parsed]
    redirected = 0
    for instruction in instructions:
        if _opcode(instruction) != SAMPLE_L:
            continue
        slot = _resource_operand(instruction)
        if instruction[slot] == LOW_PRECISION_DEPTH_SLOT:
            instruction[slot] = HIERARCHICAL_Z_SLOT
            redirected += 1
    if redirected == 0:
        raise ValueError(f"SSAO stage {stage_index} has no low-precision depth taps")
    chunks[b"SHDR"] = _write_program(version, instructions)
    return _write_chunks(chunks)
