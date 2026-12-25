"""Shader blob helpers: the FNV-1a 64 hash the proxy uses, and a DXBC blob finder."""
from __future__ import annotations

import struct


def fnv1a64(data: bytes) -> int:
    h = 0xcbf29ce484222325
    for b in data:
        h = ((h ^ b) * 0x100000001b3) & 0xFFFFFFFFFFFFFFFF
    return h


def dxbc_blobs(data: bytes):
    o = 0
    while (o := data.find(b"DXBC", o)) >= 0 and o + 28 <= len(data):
        size = struct.unpack_from("<I", data, o + 24)[0]
        if 32 < size <= len(data) - o:
            yield data[o:o + size]
            o += size
        else:
            o += 4
