"""Reader and surgical DXBC replacement for ARIEDX11 v7 effect payloads.

Pass the uncompressed ``effect`` ZIP member, not the enclosing FXO ZIP. Indices
are the order in the effect's shader-record table. This deliberately accepts
only the validated contiguous-record layout and fails closed for other layouts.
"""
import struct
import zlib


def _u32(data, offset):
    return struct.unpack_from('<I', data, offset)[0]


def _put32(data, offset, value):
    struct.pack_into('<I', data, offset, value)


def _crc(data):
    return zlib.crc32(data) & 0xffffffff


def _validate_dxbc(blob):
    if len(blob) < 32 or blob[:4] != b'DXBC' or _u32(blob, 24) != len(blob):
        raise ValueError('invalid DXBC signature or declared size')
    count = _u32(blob, 28)
    if count > (len(blob) - 32) // 4:
        raise ValueError('invalid DXBC chunk table')
    table_end = 32 + count * 4
    spans = []
    for i in range(count):
        offset = _u32(blob, 32 + i * 4)
        if offset < table_end or offset + 8 > len(blob):
            raise ValueError('invalid DXBC chunk offset')
        end = offset + 8 + _u32(blob, offset + 4)
        if end > len(blob):
            raise ValueError('invalid DXBC chunk length')
        spans.append((offset, end))
    spans.sort()
    if any(a[1] > b[0] for a, b in zip(spans, spans[1:])):
        raise ValueError('overlapping DXBC chunks')


def _parse(effect):
    if not isinstance(effect, bytes):
        raise TypeError('effect must be bytes')
    if len(effect) < 84 or effect[:8] != b'ARIEDX11' or _u32(effect, 8) != 7:
        raise ValueError('expected ARIEDX11 v7')
    check = bytearray(effect)
    check[12:16] = b'\0' * 4
    if _crc(check) != _u32(effect, 12):
        raise ValueError('effect CRC32 mismatch')
    base = _u32(effect, 20)
    table = _u32(effect, 60)
    if base != 84 or table < base or table + 4 > len(effect):
        raise ValueError('unsupported effect section layout')
    count = _u32(effect, table)
    if table + 4 + 8 * count != len(effect):
        raise ValueError('unsupported shader table layout')
    records = []
    previous_end = None
    for i in range(count):
        pos, length = struct.unpack_from('<II', effect, table + 4 + 8 * i)
        if length < 52 or pos < base or pos + length > table or (previous_end is not None and pos != previous_end):
            raise ValueError('invalid or noncontiguous shader record')
        if effect[pos:pos + 8] != b'ARISDX11' or _u32(effect, pos + 8) != 4:
            raise ValueError('unsupported shader record')
        if struct.unpack_from('<i', effect, pos + 20)[0] != base - pos or not 24 <= _u32(effect, pos + 24) <= length:
            raise ValueError('invalid shader record back-reference or length')
        blob_pos = pos + 52
        size = _u32(effect, pos + 40)
        if _u32(effect, pos + 36) != 24 or _u32(effect, pos + 44) != size + 24:
            raise ValueError('invalid shader payload length')
        if not size + 24 <= _u32(effect, pos + 48) <= length - 28 or blob_pos + size > pos + length:
            raise ValueError('invalid shader payload boundary')
        blob = effect[blob_pos:blob_pos + size]
        _validate_dxbc(blob)
        if _crc(blob) != _u32(effect, pos + 16):
            raise ValueError('shader CRC32 mismatch')
        records.append((pos, length, blob))
        previous_end = pos + length
    if records and previous_end != table:
        raise ValueError('gap before shader table')
    return table, records


def extract_stages(effect: bytes) -> list[bytes]:
    """Return DXBC blobs in shader-table order, validating wrapper checksums."""
    return [record[2] for record in _parse(effect)[1]]


def replace_stages(effect: bytes, replacements: dict[int, bytes]) -> bytes:
    """Replace selected shaders, updating record offsets, sizes and CRC32s.

    Replacement DXBC containers must already contain their own valid DXBC
    checksum; this function does not generate or validate that checksum.
    """
    table, records = _parse(effect)
    if not isinstance(replacements, dict):
        raise TypeError('replacements must be a dictionary')
    for index, blob in replacements.items():
        if type(index) is not int or not 0 <= index < len(records):
            raise ValueError('shader index out of range')
        if not isinstance(blob, bytes):
            raise TypeError('replacement shaders must be bytes')
        _validate_dxbc(blob)
    if all(replacements.get(i, old) == old for i, (_, _, old) in enumerate(records)):
        return effect
    output = bytearray(effect[:records[0][0]])
    entries = []
    for i, (pos, length, old) in enumerate(records):
        blob = replacements.get(i, old)
        delta = len(blob) - len(old)
        record = bytearray(effect[pos:pos + length])
        record[52:52 + len(old)] = blob
        new_pos = len(output)
        _put32(record, 16, _crc(blob))
        struct.pack_into('<i', record, 20, 84 - new_pos)
        for offset in (24, 40, 44, 48):
            _put32(record, offset, _u32(effect, pos + offset) + delta)
        entries.append((new_pos, len(record)))
        output.extend(record)
    new_table = len(output)
    output.extend(struct.pack('<I', len(entries)))
    for entry in entries:
        output.extend(struct.pack('<II', *entry))
    _put32(output, 60, new_table)
    _put32(output, 12, 0)
    _put32(output, 12, _crc(output))
    result = bytes(output)
    _parse(result)
    return result
