"""Lossless BigWorld PackedSection reader and writer, retaining raw payloads and string order."""

from __future__ import annotations

from dataclasses import dataclass
import struct

PACKED_SECTION_MAGIC = b"EN\xa1b\x00"


@dataclass
class PackedNode:
    """Mutable BigWorld PackedSection node."""

    name_idx: int
    ctype: int  # 0 for nested section, 1..5 for leaf value
    own_type: int  # type nibble stored in own header (for sections)
    own_data: bytes
    children: list[PackedNode]

    @property
    def is_section(self) -> bool:
        return self.ctype == 0


def _parse_section(buf: bytes, name_idx: int = -1) -> PackedNode:
    if len(buf) < 6:
        raise ValueError(f"Truncated PackedSection header ({len(buf)} bytes)")
    num_children, own_desc = struct.unpack_from("<HI", buf, 0)
    own_type = (own_desc >> 28) & 0xF
    own_end = own_desc & 0x0FFFFFFF
    hdr_end = 6 + 6 * num_children
    if hdr_end + own_end > len(buf):
        raise ValueError("PackedSection own_data exceeds buffer bounds")

    own_data = buf[hdr_end : hdr_end + own_end]
    prev_end = own_end
    children: list[PackedNode] = []

    for i in range(num_children):
        c_name_idx, c_desc = struct.unpack_from("<HI", buf, 6 + 6 * i)
        c_type = (c_desc >> 28) & 0xF
        c_end = c_desc & 0x0FFFFFFF
        if c_end < prev_end or hdr_end + c_end > len(buf):
            raise ValueError(f"Invalid child bounds at index {i}: prev={prev_end}, end={c_end}, len={len(buf)}")
        c_bytes = buf[hdr_end + prev_end : hdr_end + c_end]
        if c_type == 0:
            children.append(_parse_section(c_bytes, c_name_idx))
        else:
            children.append(PackedNode(name_idx=c_name_idx, ctype=c_type, own_type=c_type, own_data=c_bytes, children=[]))
        prev_end = c_end

    if hdr_end + prev_end != len(buf):
        raise ValueError(f"Trailing bytes in PackedSection: parsed {hdr_end + prev_end} != {len(buf)}")
    return PackedNode(name_idx=name_idx, ctype=0, own_type=own_type, own_data=own_data, children=children)


def _encode_section(node: PackedNode) -> bytes:
    num_children = len(node.children)
    if num_children > 0xFFFF:
        raise ValueError(f"Too many children in PackedSection node: {num_children}")
    header_parts = [struct.pack("<HI", num_children, ((node.own_type & 0xF) << 28) | len(node.own_data))]
    payloads = [node.own_data]
    cursor = len(node.own_data)

    for child in node.children:
        c_bytes = _encode_section(child) if child.is_section else child.own_data
        cursor += len(c_bytes)
        if cursor > 0x0FFFFFFF:
            raise ValueError(f"PackedSection offset overflow: {cursor}")
        header_parts.append(struct.pack("<HI", child.name_idx, ((child.ctype & 0xF) << 28) | cursor))
        payloads.append(c_bytes)

    return b"".join(header_parts) + b"".join(payloads)


def parse_packed_xml(raw: bytes) -> tuple[bytes, list[bytes], PackedNode]:
    """Parse a BigWorld PackedSection blob into (magic, string_table, root_node)."""
    if len(raw) < 6 or raw[:5] != PACKED_SECTION_MAGIC:
        raise ValueError(f"Unexpected PackedSection magic: {raw[:8]!r}")
    pos = 5
    strings: list[bytes] = []
    while pos < len(raw):
        end = raw.find(b"\x00", pos)
        if end == -1:
            raise ValueError("Unterminated string table in PackedSection")
        if end == pos:
            pos += 1
            break
        strings.append(raw[pos:end])
        pos = end + 1
    root = _parse_section(raw[pos:], name_idx=-1)
    return raw[:5], strings, root


def serialize_packed_xml(magic: bytes, strings: list[bytes], root: PackedNode) -> bytes:
    """Serialize (magic, string_table, root_node) back to BigWorld PackedSection bytes."""
    str_blob = b"".join(s + b"\x00" for s in strings) + b"\x00"
    return magic + str_blob + _encode_section(root)
