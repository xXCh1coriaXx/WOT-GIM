"""Patch WoT EU trackSlip_effects.xml so all tanks emit shallow-water physical effects.

In the verified WoT EU client, the non-player (isPC=false) branch of the 5 tracked tank groups
inside scripts/item_defs/vehicles/common/trackSlip_effects.xml wraps every shallow-water
(isUnderWater=0) speed selector inside a single-child <type>range</type><variable>deltaR</variable>
(or deltaL) selector (20 wrappers total). Because TrackScroll::setExternal is only populated
for the player vehicle in WorldOfTanks.exe, CustomEffect.RangeSelectorDesc.getActiveEffects
evaluates `not keyValue` (0.0) and drops all shallow-water wake/displacement/foam particles
for all non-player tanks.

Stripping those 20 spurious deltaR/deltaL wrappers brings all 11 shared tank groups into
exact structural parity with Lesta RU.

The EU client saves parsed vehicle rules in data.wgpdc. G.I.M. refreshes that
cache when the installed override changes so the client reads this XML again.
"""

from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import struct
import zipfile

from build import DEFAULT_CLIENT, check_client, package_recipe, reuse_mod_package, validate_mod_package, write_atomic

PACKED_SECTION_MAGIC = b"EN\xa1b\x00"
TRACKSLIP_PKG_MEMBER = "scripts/item_defs/vehicles/common/trackSlip_effects.xml"
TRACKSLIP_WOTMOD_MEMBER = "res/" + TRACKSLIP_PKG_MEMBER
DEFAULT_OUT_WOTMOD = Path(__file__).resolve().parent / "dist/zz_eu_all_tanks_water_effects.wotmod"
WATER_PACKAGE_RECIPE = package_recipe("build.py", "patch_water_effects.py")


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


def _decode_leaf(dtype: int, raw: bytes) -> str:
    if dtype == 1:
        return raw.decode("latin1", errors="replace")
    if dtype == 2:
        if not raw:
            return "0"
        if len(raw) == 1:
            return str(struct.unpack("<b", raw)[0])
        if len(raw) == 2:
            return str(struct.unpack("<h", raw)[0])
        if len(raw) == 4:
            return str(struct.unpack("<i", raw)[0])
        if len(raw) == 8:
            return str(struct.unpack("<q", raw)[0])
        return raw.hex()
    if dtype == 3:
        if len(raw) % 4 == 0 and raw:
            vals = struct.unpack(f"<{len(raw) // 4}f", raw)
            return " ".join(f"{v:.4g}" for v in vals)
        return raw.hex()
    if dtype == 4:
        return "true" if raw == b"\x01" else "false"
    if dtype == 5:
        return base64.b64encode(raw).decode("ascii")
    return raw.hex()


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


def encode_packed_xml(magic: bytes, strings: list[bytes], root: PackedNode) -> bytes:
    """Serialize (magic, string_table, root_node) back to BigWorld PackedSection bytes."""
    str_blob = b"".join(s + b"\x00" for s in strings) + b"\x00"
    return magic + str_blob + _encode_section(root)


def _node_name(node: PackedNode, str_names: list[str]) -> str:
    if 0 <= node.name_idx < len(str_names):
        return str_names[node.name_idx]
    return ""


def _unwrap_water_delta_selectors(node: PackedNode, str_names: list[str], in_water: bool = False) -> int:
    """Remove spurious single-child deltaR/deltaL range wrappers inside <key>water</key>."""
    unwrapped = 0
    is_water_node = in_water or any(
        not c.is_section and _node_name(c, str_names) == "key" and _decode_leaf(c.ctype, c.own_data) == "water"
        for c in node.children
    )

    if is_water_node and _node_name(node, str_names) == "selector":
        leaf_map = {
            _node_name(c, str_names): _decode_leaf(c.ctype, c.own_data)
            for c in node.children
            if not c.is_section
        }
        sec_children = [c for c in node.children if c.is_section]
        if (
            leaf_map.get("type") == "range"
            and leaf_map.get("variable") in ("deltaR", "deltaL")
            and len(sec_children) == 1
            and _node_name(sec_children[0], str_names) == "selector"
        ):
            inner = sec_children[0]
            outer_keys = [c for c in node.children if not c.is_section and _node_name(c, str_names) == "key"]
            inner_rest = [c for c in inner.children if not (not c.is_section and _node_name(c, str_names) == "key")]
            node.children = outer_keys + inner_rest
            unwrapped += 1

    for child in node.children:
        if child.is_section:
            unwrapped += _unwrap_water_delta_selectors(child, str_names, is_water_node)

    return unwrapped


def count_water_delta_selectors(node: PackedNode, str_names: list[str], in_water: bool = False) -> int:
    """Count remaining deltaR/deltaL variable nodes inside <key>water</key> blocks."""
    is_water_node = in_water or any(
        not c.is_section and _node_name(c, str_names) == "key" and _decode_leaf(c.ctype, c.own_data) == "water"
        for c in node.children
    )
    count = 0
    if is_water_node and any(
        not c.is_section
        and _node_name(c, str_names) == "variable"
        and _decode_leaf(c.ctype, c.own_data) in ("deltaR", "deltaL")
        for c in node.children
    ):
        count += 1
    for child in node.children:
        if child.is_section:
            count += count_water_delta_selectors(child, str_names, is_water_node)
    return count


def _extract_effect_water_trees(raw: bytes) -> dict[str, list]:
    """Return {effect_group_name: [decoded <key>water</key> subtrees]} for parity comparison."""
    _, strings, root = parse_packed_xml(raw)
    str_names = [s.decode("latin1", errors="replace") for s in strings]

    def to_simple_tree(node: PackedNode) -> list:
        out = []
        for child in node.children:
            cname = _node_name(child, str_names)
            if child.is_section:
                out.append((cname, to_simple_tree(child)))
            else:
                out.append((cname, _decode_leaf(child.ctype, child.own_data)))
        return out

    def find_water_subtrees(simple_tree: list) -> list:
        if any(k == "key" and v == "water" for k, v in simple_tree if not isinstance(v, list)):
            return [simple_tree]
        found = []
        for _, v in simple_tree:
            if isinstance(v, list):
                found.extend(find_water_subtrees(v))
        return found

    effects_node = next((c for c in root.children if c.is_section and _node_name(c, str_names) == "effects"), None)
    if effects_node is None:
        return {}
    return {
        _node_name(group, str_names): find_water_subtrees(to_simple_tree(group))
        for group in effects_node.children
        if group.is_section
    }


def _strip_water_from_simple_trees(raw: bytes) -> dict[str, object]:
    """Extract all top-level sections and all non-water leaves so we can prove non-water data is untouched."""
    _, strings, root = parse_packed_xml(raw)
    str_names = [s.decode("latin1", errors="replace") for s in strings]

    def walk(node: PackedNode, in_water: bool = False):
        if any(not c.is_section and _node_name(c, str_names) == "key" and _decode_leaf(c.ctype, c.own_data) == "water" for c in node.children):
            return ("WATER_PLACEHOLDER",)
        out = []
        for c in node.children:
            cname = _node_name(c, str_names)
            if c.is_section:
                out.append((cname, walk(c, in_water)))
            else:
                out.append((cname, _decode_leaf(c.ctype, c.own_data)))
        return out

    return {_node_name(c, str_names): walk(c) for c in root.children}


def patch_trackslip_bytes(raw: bytes) -> tuple[bytes, int]:
    """Verify round-trip integrity on stock input, unwrap water delta wrappers, and re-verify."""
    magic, strings, root = parse_packed_xml(raw)
    if encode_packed_xml(magic, strings, root) != raw:
        raise RuntimeError("PackedSection round-trip mismatch on unmodified input")

    str_names = [s.decode("latin1", errors="replace") for s in strings]
    unwrapped = _unwrap_water_delta_selectors(root, str_names)
    patched = encode_packed_xml(magic, strings, root)

    # Re-parse patched bytes to verify zero structural defects and zero remaining deltaR/deltaL under water
    v_magic, v_strings, v_root = parse_packed_xml(patched)
    if encode_packed_xml(v_magic, v_strings, v_root) != patched:
        raise RuntimeError("Patched PackedSection round-trip failed")
    v_names = [s.decode("latin1", errors="replace") for s in v_strings]
    remaining = count_water_delta_selectors(v_root, v_names)
    if remaining != 0:
        raise RuntimeError(f"Expected 0 remaining deltaR/deltaL selectors under water, found {remaining}")

    if _strip_water_from_simple_trees(raw) != _strip_water_from_simple_trees(patched):
        raise RuntimeError("Non-water structure changed unexpectedly during patching")

    return patched, unwrapped


def _read_stock_trackslip(client: Path) -> bytes:
    check_client(client)
    scripts_pkg = client / "res/packages/scripts.pkg"
    if not scripts_pkg.is_file():
        raise FileNotFoundError(f"Missing scripts.pkg: {scripts_pkg}")

    with zipfile.ZipFile(scripts_pkg, "r") as zin:
        return zin.read(TRACKSLIP_PKG_MEMBER)


def _build_water_package(stock_bytes: bytes) -> tuple[bytes, int]:
    patched_bytes, unwrapped_count = patch_trackslip_bytes(stock_bytes)
    if unwrapped_count <= 0:
        raise RuntimeError(f"Expected >0 deltaR/deltaL water wrappers to unwrap, got {unwrapped_count}")

    output = BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as zout:
        zout.writestr(zipfile.ZipInfo(TRACKSLIP_WOTMOD_MEMBER), patched_bytes)
    return output.getvalue(), unwrapped_count


def verified_water_package(client: Path) -> bytes:
    stock = _read_stock_trackslip(client)
    return reuse_mod_package(
        "water", (stock,), {TRACKSLIP_WOTMOD_MEMBER}, WATER_PACKAGE_RECIPE,
        lambda: _build_water_package(stock)[0],
    )


def build_water_effects_wotmod(client: Path, out_wotmod: Path) -> tuple[int, str]:
    """Build uncompressed .wotmod overriding trackSlip_effects.xml for all-tanks shallow water effects."""
    contents, unwrapped_count = _build_water_package(_read_stock_trackslip(client))
    validate_mod_package(contents, {TRACKSLIP_WOTMOD_MEMBER})
    write_atomic(out_wotmod, contents)
    return unwrapped_count, sha256(contents).hexdigest()


def verify_water_wotmod(wotmod_path: Path, ru_scripts_pkg: Path | None = None) -> dict[str, object]:
    """Verify the built .wotmod structure, compression, water selectors, and optional RU parity."""
    if not wotmod_path.is_file():
        raise FileNotFoundError(f"Missing wotmod: {wotmod_path}")

    with zipfile.ZipFile(wotmod_path, "r") as z:
        infos = z.infolist()
        members = [i.filename for i in infos]
        if members != [TRACKSLIP_WOTMOD_MEMBER]:
            raise RuntimeError(f"Unexpected wotmod members: {members}")
        if infos[0].compress_type != zipfile.ZIP_STORED:
            raise RuntimeError(f"wotmod entry must use ZIP_STORED, got {infos[0].compress_type}")
        patched_bytes = z.read(TRACKSLIP_WOTMOD_MEMBER)

    magic, strings, root = parse_packed_xml(patched_bytes)
    if encode_packed_xml(magic, strings, root) != patched_bytes:
        raise RuntimeError("Patched PackedSection round-trip failed")

    str_names = [s.decode("latin1", errors="replace") for s in strings]
    remaining = count_water_delta_selectors(root, str_names)
    if remaining != 0:
        raise RuntimeError(f"Remaining deltaR/deltaL selectors under water: {remaining}")

    result: dict[str, object] = {
        "wotmod_path": str(wotmod_path),
        "wotmod_bytes": wotmod_path.stat().st_size,
        "xml_bytes": len(patched_bytes),
        "remaining_delta_wrappers": remaining,
        "sha256": sha256(patched_bytes).hexdigest(),
    }

    if ru_scripts_pkg is not None and ru_scripts_pkg.is_file():
        with zipfile.ZipFile(ru_scripts_pkg, "r") as zru:
            ru_bytes = zru.read(TRACKSLIP_PKG_MEMBER)
        eu_trees = _extract_effect_water_trees(patched_bytes)
        ru_trees = _extract_effect_water_trees(ru_bytes)
        shared = sorted(set(eu_trees) & set(ru_trees))
        matched = [k for k in shared if eu_trees[k] == ru_trees[k]]
        mismatched = [k for k in shared if eu_trees[k] != ru_trees[k]]
        result["ru_shared_groups"] = len(shared)
        result["ru_matched_groups"] = len(matched)
        result["ru_mismatched_groups"] = mismatched

    return result


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=Path, default=DEFAULT_CLIENT, help="WoT EU client directory")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_WOTMOD, help="Output .wotmod path")
    parser.add_argument(
        "--verify-ru",
        type=Path,
        default=None,
        help="Optional Lesta RU scripts.pkg to verify 1:1 structural parity of water blocks",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    unwrapped, wotmod_sha = build_water_effects_wotmod(args.client, args.out)
    print(f"Built {args.out} ({args.out.stat().st_size} bytes, SHA-256={wotmod_sha})")
    print(f"Unwrapped shallow-water deltaR/deltaL wrappers: {unwrapped}")
    summary = verify_water_wotmod(args.out, args.verify_ru)
    print(f"Verified PackedSection: xml_bytes={summary['xml_bytes']}, remaining_delta_wrappers={summary['remaining_delta_wrappers']}")
    if "ru_shared_groups" in summary:
        print(f"RU parity check: {summary['ru_matched_groups']}/{summary['ru_shared_groups']} shared tank groups match identically")
        if summary["ru_mismatched_groups"]:
            print(f"MISMATCHED GROUPS: {summary['ru_mismatched_groups']}")
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
