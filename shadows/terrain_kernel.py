"""Finer ground relief near the camera.

``AdaptiveMeshTessellation`` in ``terrain/terrain2_5_adaptive_mesh.10.dx11.fxo`` bends the ground
with a height map out to 120 m, but only subdivides it where tanks have left track marks. All other
ground keeps its coarse mesh, so small bumps are lost. Two stages decide this:

* Vertex stage 0 fades a "near camera" weight to zero at 15 m.
* Hull stage 1 uses that weight only where the track-mark mask is at least 0.001.

The patch moves the fade to ``NEAR_DETAIL_METRES`` and drops the mask threshold to zero. The game
still lowers the detail with distance and stops at 70 m, so the subdivision limit is unchanged.
Both edits replace literals in place; code size, reflection, signatures and bindings stay the same.
"""

from struct import pack

from shadows.shadow_kernel import dxbc_checksum

NEAR_DETAIL_METRES = 60.0
# stage: (stock literal, replacement, dword positions in the stock DXBC)
TERRAIN_LITERALS = {
    0: (15.0, NEAR_DETAIL_METRES, (4591, 4603)),
    1: (0.001, 0.0, (2327, 2328, 2329, 2330)),
}


def patch_terrain_dxbc(stock: bytes, stage_index: int) -> bytes:
    if stage_index not in TERRAIN_LITERALS:
        raise ValueError(f"Terrain stage {stage_index} has no ground relief patch")
    old, new, positions = TERRAIN_LITERALS[stage_index]
    if stock[:4] != b"DXBC" or stock[4:20] != dxbc_checksum(stock):
        raise ValueError("Invalid stock DXBC checksum")
    patched = bytearray(stock)
    for position in positions:
        offset = 4 * position
        if patched[offset:offset + 4] != pack("<f", old):
            raise ValueError(f"Unexpected literal in terrain stage {stage_index} at dword {position}")
        patched[offset:offset + 4] = pack("<f", new)
    patched[4:20] = dxbc_checksum(bytes(patched))
    return bytes(patched)
