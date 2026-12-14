"""V3 early rejection for the EU full-resolution particle pixel shaders.

Instruction positions and register lifetimes are specific to these DXBC hashes.
Only the executable shader and its statistics change.
"""

import json
from pathlib import Path
from hashlib import sha256
from struct import pack, unpack, unpack_from

from shadows.shadow_kernel import _write_chunks, _write_program

_FXO = json.loads((Path(__file__).resolve().parents[1] / "client_manifest.json").read_text("utf-8"))["particle_sha256"]
_ALPHA = "462d55ea426e4b839df8b0eba9f64fb48799db1c058ed8ac5e1ef7a725ef45cb"
_SIX_WAY = {
    151: "ee510b3b614cf48f7de19bbbc220ad74eb66bad524c25008f6a0f00b16ee5771",
    152: "1b642781572f50669713d117cad54f56b5e84b7093f2bf1febac4ed2ee649fea",
    186: "fb73df1814331abaf4f743085dd5d050280be5eca12ed36b08be678111cff0a4",
    187: "f0cbccfe51b0d842773b413bc2ed455bc1bb710147244dc672a9c3161a2b546d",
    188: "21d58986eab5f41292eb52993f2eafd5ff22160afc7cae3f972eeaca3bb3f682",
}
_DEFAULT_STAGES = frozenset((1463, 1464))


def particle_specs(effect_spec):
    """Use build.EffectSpec without importing the builder during its initialization."""
    return tuple(
        effect_spec(path, digest, count, stages, stages, patch_dxbc, patch_dxbc, shader_model_5=True)
        for path, digest, count, stages in (
            ("shaders/wg_particles/default_particles.10.dx11.fxo",
             _FXO[0], 1493, _DEFAULT_STAGES),
            ("shaders/gpu_particles/six_way_r.10.dx11.fxo",
             _FXO[1], 225, frozenset(_SIX_WAY)),
        )
    )


def _early_depth(code, stage, stats):
    """Move the original eight-instruction soft-depth fade ahead of lighting."""
    short = stage in (151, 152)
    # One-based DXBC instruction numbers. The extra instruction in 152/186/188
    # precedes both the screen-UV calculation and the soft-depth calculation.
    shift = int(stage in (152, 186, 188))
    uv = code[(283 if short else 375) + shift].copy()
    uv[2] = 5  # scratch register, dead at the new UV calculation
    start = (373 if short else 465) + shift
    fade = code[start:start + 8]
    temp = code[42][1]  # dcl_temps; reserve one register until the old fade use
    code[42][1] += 1
    stats[0] += 3  # new UV calculation, zero comparison and discard
    stats[1] += 1

    # Redirect the fade's local temporary operands. The sampled depth lives
    # in r5.z on 151/152 and the new register's .w on the longer variants.
    for instruction, slots in zip(fade, (
        (2,), (2, 4), (2, 6), (2, 4, 6), (), (2, 11), (2, 4), (2, 4, 6)
    ), strict=True):
        for slot in slots:
            instruction[slot] = temp
    fade[4][6] = 5
    fade[4][4] = fade[5][5] = 5 if short else temp
    code[start + (8 if short else 9)][6] = temp  # original alpha multiplication
    channel = 0x10002A if short else 0x10001A  # .z or .y
    test = [0x07000018, 0x100012, temp, channel, temp, 0x4001, 0]  # eq
    kill = [0x0304000D, 0x10000A, temp]  # discard_nz
    del code[start:start + 8]
    if short:
        stats[4] += 2  # retain the tested V3 STAT payload
        code[81:81] = [uv, *fade, test, kill]
    else:
        # Start the depth read before the atlas. r2.z is ready after 62.
        sample = fade.pop(4)
        code[63:63] = [*fade, test, kill]
        code[48:48] = [uv, sample]


def patch_dxbc(stock: bytes, stage: int) -> bytes:
    expected = _ALPHA if stage in _DEFAULT_STAGES else _SIX_WAY.get(stage)
    if expected is None or sha256(stock).hexdigest() != expected:
        raise ValueError(f"Unsupported particle shader at stage {stage}")

    chunks = {}
    for offset in unpack_from("<5I", stock, 32):
        name, size = unpack_from("<4sI", stock, offset)
        chunks[name] = stock[offset + 8:offset + 8 + size]
    program = chunks[b"SHEX"]
    words = unpack(f"<{len(program) // 4}I", program)
    code = [None]  # index 1 is the first declaration
    pos = 2
    while pos < len(words):
        length = (words[pos] >> 24) & 127
        if not length or pos + length > len(words):
            raise ValueError("Invalid particle instruction length")
        code.append(list(words[pos:pos + length]))
        pos += length

    stats = list(unpack_from("<5I", chunks[b"STAT"]))
    if stage in _DEFAULT_STAGES:
        # After atlas interpolation and vertex colour, zero alpha cannot contribute.
        code.insert(32, [0x0300000D, 0x10003A, 1])  # discard_z r1.w
        stats[0] += 1
    else:
        _early_depth(code, stage, stats)
    chunks[b"SHEX"] = _write_program(words[0], code[1:])
    chunks[b"STAT"] = pack("<5I", *stats) + chunks[b"STAT"][20:]
    return _write_chunks(chunks)
