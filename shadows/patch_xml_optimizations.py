"""Patch WoT EU PackedSection XML files for 4K texture streaming and visual upgrades.

Streaming (engine_config.xml and streaming_config.xml on disk with build-specific stock backups).

Terrain blending (zz_eu_visual_optimizations.wotmod via VFS override):
- system/data/terrain2.xml: <blendGlobalThreshold> 0.5 -> 1.0
"""

from __future__ import annotations

import argparse
import json
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import struct
import xml.etree.ElementTree as ET
import zipfile

from shadows.build import (
    CLIENT_VERSION, DEFAULT_CLIENT, MOD_DIRECTORY, PROFILE_STATE, ModPackageIndex, check_client,
    validate_mod_package, write_atomic,
)
from textures.scripts.packed_xml import PackedNode, parse_packed_xml, serialize_packed_xml
from shadows.patch_water_effects import (
    _decode_leaf,
    _node_name,
)

DEFAULT_VISUAL_WOTMOD = Path(__file__).resolve().parent / "dist/zz_eu_visual_optimizations.wotmod"
TDL_PKG_MEMBER = "system/data/texture_detail_levels.xml"
TERRAIN2_PKG_MEMBER = "system/data/terrain2.xml"
ENGINE_BACKUP = PROFILE_STATE / "engine_config.xml.bak"
STREAMING_BACKUP = PROFILE_STATE / "streaming_config.xml.bak"
_CLIENT_MANIFEST = json.loads((Path(__file__).resolve().parents[1] / "client_manifest.json").read_text(encoding="utf-8"))
STOCK_ENGINE_SHA256 = _CLIENT_MANIFEST["STOCK_ENGINE_SHA256"]
STOCK_STREAMING_SHA256 = _CLIENT_MANIFEST["STOCK_STREAMING_SHA256"]

STREAMING_MODES = ("stock", "midrange", "enthusiast")
STREAMING_PRECACHE_DEFAULT = "OFF"

STREAMING_TARGETS = {
    "midrange": {
        "nolimits": 4100,
        "flatteningFactor": 4,
        "loadrate": 60,
        "textures_content": 1024,
        "textures_buildingTiles": 0,
        "textures_tanks": 2000,
        "geometry_static": 0,
        "geometry_tanks": 256,
    },
    "enthusiast": {
        "nolimits": 8192,
        "flatteningFactor": 4,
        "loadrate": 120,
        "textures_content": 2048,
        "textures_buildingTiles": 0,
        "textures_tanks": 4096,
        "geometry_static": 0,
        "geometry_tanks": 512,
    },
}

ENGINE_STOCK = {
    "enableBalanceCPU": True,
    "gameface_maxThreads": 4,
    "gameface_minThreads": 2,
    "gameface_cpuCoresThreshold": 1,
    "log_maxSizeKB": 20000,
    "log_trimToKB": 16384,
    "log_messageLength": 16384,
}

# CPU values written by earlier versions. Only recognised, so they can be restored to stock.
LEGACY_ENGINE_CPU = {
    "enableBalanceCPU": False,
    "gameface_maxThreads": 2,
    "gameface_minThreads": 1,
    "gameface_cpuCoresThreshold": 5,
    "log_maxSizeKB": 2048,
    "log_trimToKB": 512,
    "log_messageLength": 8192,
}

ENGINE_STREAMING_INTS = {
    ("renderer", "maxDetailDistance"): 150,
    ("webBrowser", "maxFrameRate"): 30,
}

def _encode_int(val: int) -> bytes:
    if val == 0:
        return b""
    if -128 <= val <= 127:
        return struct.pack("<b", val)
    if -32768 <= val <= 32767:
        return struct.pack("<h", val)
    return struct.pack("<i", val)


def _encode_bool(val: bool) -> bytes:
    return b"\x01" if val else b""


def _encode_float_like(orig_ctype: int, val: float) -> tuple[int, bytes]:
    if orig_ctype == 3:
        return 3, struct.pack("<f", val)
    return 1, f"{val:.1f}".encode("latin1")


def _find_child(node: PackedNode, str_names: list[str], name: str) -> PackedNode | None:
    for child in node.children:
        if _node_name(child, str_names) == name:
            return child
    return None


def _get_leaf_by_path(root: PackedNode, str_names: list[str], path: tuple[str, ...]) -> PackedNode | None:
    cur: PackedNode | None = root
    for part in path:
        if cur is None:
            return None
        cur = _find_child(cur, str_names, part)
    return cur


def _set_leaf_int(root: PackedNode, str_names: list[str], path: tuple[str, ...], val: int) -> None:
    leaf = _get_leaf_by_path(root, str_names, path)
    if leaf is None or leaf.is_section:
        raise KeyError(f"Missing integer XML leaf: {'/'.join(path)}")
    leaf.ctype = 2
    leaf.own_type = 2
    leaf.own_data = _encode_int(val)


def _set_leaf_bool(root: PackedNode, str_names: list[str], path: tuple[str, ...], val: bool) -> None:
    leaf = _get_leaf_by_path(root, str_names, path)
    if leaf is None or leaf.is_section:
        raise KeyError(f"Missing boolean XML leaf: {'/'.join(path)}")
    leaf.ctype = 4
    leaf.own_type = 4
    leaf.own_data = _encode_bool(val)


def _set_leaf_str(root: PackedNode, str_names: list[str], path: tuple[str, ...], val: str) -> None:
    leaf = _get_leaf_by_path(root, str_names, path)
    if leaf is None or leaf.is_section:
        raise KeyError(f"Missing string XML leaf: {'/'.join(path)}")
    leaf.ctype = 1
    leaf.own_type = 1
    leaf.own_data = val.encode("latin1")


def _mods_dir(client: Path) -> Path:
    version_file = client / "version.xml"
    if version_file.is_file():
        try:
            ver_text = (ET.parse(version_file).findtext("version") or "").strip()
            parts = ver_text.lstrip("v.").split()
            if parts and (client / "mods" / parts[0]).is_dir():
                return client / "mods" / parts[0]
        except ET.ParseError:
            pass
    return client / "mods" / MOD_DIRECTORY


def has_4k_texture_mods(client: Path, *, mod_index: ModPackageIndex | None = None) -> bool:
    """Return True if WOT G.I.M tank/streaming texture archives exist under mods/<MOD_DIRECTORY>/."""
    mods_dir = _mods_dir(client)
    if not mods_dir.is_dir():
        return False
    paths = (
        (package.path for package in mod_index.packages if package.path.parent == mods_dir)
        if mod_index is not None and mod_index.folder == mods_dir else mods_dir.glob("*.wotmod")
    )
    for path in paths:
        low = path.name.casefold()
        if (
            low in ("z_tank_4k_streaming.wotmod", "zzz_tank_4k_streaming.wotmod", "zzz_wotgim_streaming.wotmod")
            or low.endswith("_4k.wotmod")
            or low.startswith("wotgim_tank_")
        ):
            return True
    return False


def _read_precache_mode(root: PackedNode, str_names: list[str]) -> str | None:
    leaf = _get_leaf_by_path(root, str_names, ("renderer", "StreamedTexturePrecache", "Mode"))
    if leaf is None or leaf.is_section:
        return None
    return _decode_leaf(leaf.ctype, leaf.own_data)


def _has_engine_streaming_tuning(root: PackedNode, str_names: list[str]) -> bool:
    for path, value in ENGINE_STREAMING_INTS.items():
        leaf = _get_leaf_by_path(root, str_names, path)
        if leaf is None or leaf.ctype != 2 or leaf.own_data != _encode_int(value):
            return False
    section = _get_leaf_by_path(root, str_names, ("renderer", "streaming"))
    if section is None or not section.is_section:
        return False
    leaves = [child for child in section.children if not child.is_section]
    return bool(leaves) and all(child.ctype == 2 and child.own_data == _encode_int(1) for child in leaves)


def _apply_engine_streaming_tuning(root: PackedNode, str_names: list[str]) -> None:
    _set_leaf_str(root, str_names, ("renderer", "StreamedTexturePrecache", "Mode"), STREAMING_PRECACHE_DEFAULT)
    for path, value in ENGINE_STREAMING_INTS.items():
        _set_leaf_int(root, str_names, path, value)

    streaming_sec = _get_leaf_by_path(root, str_names, ("renderer", "streaming"))
    if streaming_sec is None or not streaming_sec.is_section:
        raise KeyError("Missing section: renderer/streaming")
    for child in streaming_sec.children:
        if not child.is_section:
            child.ctype = 2
            child.own_type = 2
            child.own_data = _encode_int(1)


def _read_engine_values(root: PackedNode, str_names: list[str]) -> dict[str, object]:
    def _read_int(path: tuple[str, ...]) -> int:
        leaf = _get_leaf_by_path(root, str_names, path)
        if leaf is None:
            raise KeyError(f"Missing int leaf: {'/'.join(path)}")
        return int(_decode_leaf(leaf.ctype, leaf.own_data))

    def _read_bool(path: tuple[str, ...]) -> bool:
        leaf = _get_leaf_by_path(root, str_names, path)
        if leaf is None:
            raise KeyError(f"Missing bool leaf: {'/'.join(path)}")
        return _decode_leaf(leaf.ctype, leaf.own_data) == "true"

    return {
        "enableBalanceCPU": _read_bool(("enableBalanceCPU",)),
        "gameface_maxThreads": _read_int(("gameface", "taskSystem", "maxThreads")),
        "gameface_minThreads": _read_int(("gameface", "taskSystem", "minThreads")),
        "gameface_cpuCoresThreshold": _read_int(("gameface", "taskSystem", "cpuCoresThreshold")),
        "log_maxSizeKB": _read_int(("logging", "file", "maxSizeKB")),
        "log_trimToKB": _read_int(("logging", "file", "trimToKB")),
        "log_messageLength": _read_int(("logging", "file", "messageLength")),
    }


def inspect_engine_config(client: Path) -> dict[str, object]:
    """Inspect res/engine_config.xml state (OPTIMIZED, STREAMING_ONLY, STOCK, CUSTOM, MISMATCH, or MISSING)."""
    cfg_path = client / "res/engine_config.xml"
    bak_path = client / ENGINE_BACKUP
    if not cfg_path.is_file():
        return {
            "state": "MISSING",
            "details": f"Not found: {cfg_path}",
            "bak_exists": bak_path.is_file(),
            "cpu_optimized": False,
            "precache_off": False,
        }

    try:
        raw = cfg_path.read_bytes()
        _, strings, root = parse_packed_xml(raw)
        str_names = [s.decode("latin1", errors="replace") for s in strings]
        vals = _read_engine_values(root, str_names)
        precache_mode = _read_precache_mode(root, str_names)
        streaming_tuned = _has_engine_streaming_tuning(root, str_names)
    except Exception as exc:
        return {
            "state": "MISMATCH",
            "details": str(exc),
            "bak_exists": bak_path.is_file(),
            "cpu_optimized": False,
            "precache_off": False,
        }

    cpu_optimized = vals == LEGACY_ENGINE_CPU
    precache_off = precache_mode == STREAMING_PRECACHE_DEFAULT

    if cpu_optimized:
        state = "OPTIMIZED"
    elif vals == ENGINE_STOCK and (streaming_tuned or precache_off):
        state = "STREAMING_ONLY"
    elif sha256(raw).hexdigest() == STOCK_ENGINE_SHA256:
        state = "STOCK"
    else:
        state = "CUSTOM"

    details = (
        f"BalanceCPU={int(bool(vals['enableBalanceCPU']))}, "
        f"Gameface={vals['gameface_minThreads']}..{vals['gameface_maxThreads']} (thr={vals['gameface_cpuCoresThreshold']}), "
        f"Log={vals['log_trimToKB']}/{vals['log_maxSizeKB']}KB"
    )
    if precache_mode is not None:
        details += f", Precache={precache_mode}"
    return {
        "state": state,
        "details": details,
        "values": vals,
        "bak_exists": bak_path.is_file(),
        "cpu_optimized": cpu_optimized,
        "precache_off": precache_off,
        "precache_mode": precache_mode,
        "streaming_tuned": streaming_tuned,
    }


def _verified_config_baseline(config: Path, backup: Path, stock_sha256: str) -> bytes:
    if not config.is_file():
        raise FileNotFoundError(f"Missing {config}")
    source = backup if backup.is_file() else config
    contents = source.read_bytes()
    if sha256(contents).hexdigest() != stock_sha256:
        raise ValueError(f"{source} does not match the verified {CLIENT_VERSION} stock {config.name}")
    return contents


def _restore_config(config: Path, backup: Path, stock_sha256: str) -> str:
    current = config.read_bytes()
    if sha256(current).hexdigest() == stock_sha256:
        return f"{config.name} already matches verified {CLIENT_VERSION} stock"

    contents = _verified_config_baseline(config, backup, stock_sha256)
    write_atomic(config, contents)
    if config.read_bytes() != contents:
        raise RuntimeError(f"{config.name} restore checksum mismatch")
    return f"Restored {config.name} from its verified {CLIENT_VERSION} backup"


def patch_engine_config(client: Path, *, streaming_mode: str = "stock") -> str:
    """Apply the 4K streaming edits to res/engine_config.xml (or restore when streaming_mode=='stock')."""
    if streaming_mode not in STREAMING_MODES:
        raise ValueError(f"Unsupported streaming_mode: {streaming_mode!r}")
    if streaming_mode == "stock":
        return restore_engine_config(client)

    cfg_path = client / "res/engine_config.xml"
    bak_path = client / ENGINE_BACKUP
    raw = _verified_config_baseline(cfg_path, bak_path, STOCK_ENGINE_SHA256)
    magic, strings, root = parse_packed_xml(raw)
    if serialize_packed_xml(magic, strings, root) != raw:
        raise RuntimeError("engine_config.xml PackedSection round-trip mismatch")

    str_names = [s.decode("latin1", errors="replace") for s in strings]
    _apply_engine_streaming_tuning(root, str_names)

    patched = serialize_packed_xml(magic, strings, root)

    v_magic, v_strings, v_root = parse_packed_xml(patched)
    if serialize_packed_xml(v_magic, v_strings, v_root) != patched:
        raise RuntimeError("Patched engine_config.xml round-trip check failed")
    v_names = [s.decode("latin1", errors="replace") for s in v_strings]
    if (
        _read_precache_mode(v_root, v_names) != STREAMING_PRECACHE_DEFAULT
        or not _has_engine_streaming_tuning(v_root, v_names)
    ):
        raise RuntimeError("Patched engine_config.xml streaming values did not verify")

    if not bak_path.is_file():
        write_atomic(bak_path, raw)
    write_atomic(cfg_path, patched)
    return f"Patched res/engine_config.xml (Streaming={streaming_mode}, Precache={STREAMING_PRECACHE_DEFAULT})"


def restore_engine_config(client: Path) -> str:
    """Restore res/engine_config.xml to the verified stock bytes for this build."""
    return _restore_config(client / "res/engine_config.xml", client / ENGINE_BACKUP, STOCK_ENGINE_SHA256)


def _read_streaming_values(root: PackedNode, str_names: list[str]) -> dict[str, int]:
    def _read_int(path: tuple[str, ...]) -> int:
        leaf = _get_leaf_by_path(root, str_names, path)
        if leaf is None:
            raise KeyError(f"Missing int leaf: {'/'.join(path)}")
        return int(_decode_leaf(leaf.ctype, leaf.own_data))

    return {
        "nolimits": _read_int(("nolimits",)),
        "flatteningFactor": _read_int(("flatteningFactor",)),
        "loadrate": _read_int(("loadrate",)),
        "textures_content": _read_int(("textures", "content")),
        "textures_buildingTiles": _read_int(("textures", "buildingTiles")),
        "textures_tanks": _read_int(("textures", "tanks")),
        "geometry_static": _read_int(("geometry", "static")),
        "geometry_tanks": _read_int(("geometry", "tanks")),
    }


def _apply_streaming_values(root: PackedNode, str_names: list[str], vals: dict[str, int]) -> None:
    _set_leaf_int(root, str_names, ("nolimits",), int(vals["nolimits"]))
    _set_leaf_int(root, str_names, ("flatteningFactor",), int(vals["flatteningFactor"]))
    _set_leaf_int(root, str_names, ("loadrate",), int(vals["loadrate"]))
    _set_leaf_int(root, str_names, ("textures", "content"), int(vals["textures_content"]))
    _set_leaf_int(root, str_names, ("textures", "buildingTiles"), int(vals["textures_buildingTiles"]))
    _set_leaf_int(root, str_names, ("textures", "tanks"), int(vals["textures_tanks"]))
    _set_leaf_int(root, str_names, ("geometry", "static"), int(vals["geometry_static"]))
    _set_leaf_int(root, str_names, ("geometry", "tanks"), int(vals["geometry_tanks"]))


def _strip_children_named(node: PackedNode, str_names: list[str], name: str) -> int:
    removed = 0
    kept: list[PackedNode] = []
    for child in node.children:
        if _node_name(child, str_names) == name:
            removed += 1
        else:
            if child.is_section:
                removed += _strip_children_named(child, str_names, name)
            kept.append(child)
    node.children = kept
    return removed


def _has_child_named(node: PackedNode, str_names: list[str], name: str) -> bool:
    for child in node.children:
        if _node_name(child, str_names) == name:
            return True
        if child.is_section and _has_child_named(child, str_names, name):
            return True
    return False


def inspect_streaming_config(client: Path) -> dict[str, object]:
    """Inspect res/streaming_config.xml state (ENTHUSIAST, MIDRANGE, STOCK, CUSTOM, MISMATCH, or MISSING)."""
    cfg_path = client / "res/streaming_config.xml"
    bak_path = client / STREAMING_BACKUP
    if not cfg_path.is_file():
        return {
            "state": "MISSING",
            "mode": "missing",
            "details": f"Not found: {cfg_path}",
            "bak_exists": bak_path.is_file(),
        }

    try:
        raw = cfg_path.read_bytes()
        _, strings, root = parse_packed_xml(raw)
        str_names = [s.decode("latin1", errors="replace") for s in strings]
        vals = _read_streaming_values(root, str_names)
        has_min_scale = _has_child_named(root, str_names, "minScale")
    except Exception as exc:
        return {
            "state": "MISMATCH",
            "mode": "mismatch",
            "details": str(exc),
            "bak_exists": bak_path.is_file(),
        }

    loadrate = vals["loadrate"]
    mode = "stock" if sha256(raw).hexdigest() == STOCK_STREAMING_SHA256 else "custom"
    if not has_min_scale:
        for name, target in STREAMING_TARGETS.items():
            if vals == {**target, "loadrate": loadrate}:
                mode = name
                break

    details = (
        f"nolimits={vals['nolimits']}, loadrate={vals['loadrate']}, "
        f"textures(content={vals['textures_content']}, tanks={vals['textures_tanks']}), "
        f"geometry(tanks={vals['geometry_tanks']})"
    )
    return {
        "state": mode.upper(),
        "mode": mode,
        "loadrate": loadrate,
        "details": details,
        "values": vals,
        "bak_exists": bak_path.is_file(),
    }


def patch_streaming_config(client: Path, mode: str = "enthusiast") -> str:
    """Patch res/streaming_config.xml for 4K streaming budgets (or restore when mode=='stock')."""
    if mode not in STREAMING_MODES:
        raise ValueError(f"Unsupported streaming mode: {mode!r}")
    if mode == "stock":
        return restore_streaming_config(client)

    cfg_path = client / "res/streaming_config.xml"
    bak_path = client / STREAMING_BACKUP
    raw = _verified_config_baseline(cfg_path, bak_path, STOCK_STREAMING_SHA256)
    magic, strings, root = parse_packed_xml(raw)
    if serialize_packed_xml(magic, strings, root) != raw:
        raise RuntimeError("streaming_config.xml PackedSection round-trip mismatch")

    str_names = [s.decode("latin1", errors="replace") for s in strings]
    _strip_children_named(root, str_names, "minScale")
    target = STREAMING_TARGETS[mode]
    _apply_streaming_values(root, str_names, target)
    patched = serialize_packed_xml(magic, strings, root)

    v_magic, v_strings, v_root = parse_packed_xml(patched)
    if serialize_packed_xml(v_magic, v_strings, v_root) != patched:
        raise RuntimeError("Patched streaming_config.xml round-trip check failed")
    v_names = [s.decode("latin1", errors="replace") for s in v_strings]
    if _read_streaming_values(v_root, v_names) != target or _has_child_named(v_root, v_names, "minScale"):
        raise RuntimeError("Patched streaming_config.xml values did not verify")

    if not bak_path.is_file():
        write_atomic(bak_path, raw)
    write_atomic(cfg_path, patched)
    return (
        f"Patched res/streaming_config.xml ({mode}: nolimits={target['nolimits']}, "
        f"loadrate={target['loadrate']}, textures.tanks={target['textures_tanks']})"
    )


def restore_streaming_config(client: Path) -> str:
    """Restore res/streaming_config.xml to the verified stock bytes for this build."""
    return _restore_config(client / "res/streaming_config.xml", client / STREAMING_BACKUP, STOCK_STREAMING_SHA256)


def _patch_terrain2_bytes(raw: bytes) -> tuple[bytes, float]:
    magic, strings, root = parse_packed_xml(raw)
    if serialize_packed_xml(magic, strings, root) != raw:
        raise RuntimeError("terrain2.xml PackedSection round-trip mismatch")

    str_names = [s.decode("latin1", errors="replace") for s in strings]
    leaf = _get_leaf_by_path(root, str_names, ("blendGlobalThreshold",))
    if leaf is None or leaf.is_section:
        raise KeyError("Missing blendGlobalThreshold in terrain2.xml")

    new_ctype, new_data = _encode_float_like(leaf.ctype, 1.0)
    leaf.ctype = new_ctype
    leaf.own_type = new_ctype
    leaf.own_data = new_data

    patched = serialize_packed_xml(magic, strings, root)
    v_magic, v_strings, v_root = parse_packed_xml(patched)
    if serialize_packed_xml(v_magic, v_strings, v_root) != patched:
        raise RuntimeError("Patched terrain2.xml round-trip check failed")
    v_names = [s.decode("latin1", errors="replace") for s in v_strings]
    v_leaf = _get_leaf_by_path(v_root, v_names, ("blendGlobalThreshold",))
    if v_leaf is None:
        raise RuntimeError("Missing blendGlobalThreshold after reparsing terrain2.xml")
    verified_val = float(_decode_leaf(v_leaf.ctype, v_leaf.own_data))
    if abs(verified_val - 1.0) > 1e-4:
        raise RuntimeError(f"Expected blendGlobalThreshold==1.0, got {verified_val}")
    return patched, verified_val


def build_visual_xml_wotmod(client: Path, out_wotmod: Path) -> dict[str, object]:
    """Build an uncompressed .wotmod with the terrain2.xml blending upgrade."""
    check_client(client)
    misc_pkg = client / "res/packages/misc.pkg"
    if not misc_pkg.is_file():
        raise FileNotFoundError(f"Missing misc.pkg: {misc_pkg}")

    with zipfile.ZipFile(misc_pkg, "r") as zin:
        terrain, blend_threshold = _patch_terrain2_bytes(zin.read(TERRAIN2_PKG_MEMBER))

    member = f"res/{TERRAIN2_PKG_MEMBER}"
    output = BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as zout:
        zout.writestr(zipfile.ZipInfo(member), terrain)

    contents = output.getvalue()
    validate_mod_package(contents, {member})
    write_atomic(out_wotmod, contents)
    return {
        "wotmod_path": str(out_wotmod),
        "size": len(contents),
        "sha256": sha256(contents).hexdigest(),
        "blend_threshold": blend_threshold,
    }


def verify_visual_wotmod_bytes(client: Path, contents: bytes) -> dict[str, bool]:
    """Check an installed visual .wotmod. Older builds that also carry texture rules are valid but outdated."""
    terrain_member = f"res/{TERRAIN2_PKG_MEMBER}"
    try:
        with zipfile.ZipFile(BytesIO(contents), "r") as zin:
            outdated = f"res/{TDL_PKG_MEMBER}" in zin.namelist()
            validate_mod_package(
                contents, {terrain_member, f"res/{TDL_PKG_MEMBER}"} if outdated else {terrain_member})
            terrain_bytes = zin.read(terrain_member)

        magic, strings, root = parse_packed_xml(terrain_bytes)
        names = [s.decode("latin1", errors="replace") for s in strings]
        leaf = _get_leaf_by_path(root, names, ("blendGlobalThreshold",))
        if (
            serialize_packed_xml(magic, strings, root) != terrain_bytes
            or leaf is None
            or leaf.is_section
            or abs(float(_decode_leaf(leaf.ctype, leaf.own_data)) - 1.0) > 1e-4
        ):
            return {"valid": False, "up_to_date": False}
    except Exception:
        return {"valid": False, "up_to_date": False}

    try:
        with zipfile.ZipFile(client / "res/packages/misc.pkg", "r") as zin:
            expected, _ = _patch_terrain2_bytes(zin.read(TERRAIN2_PKG_MEMBER))
    except Exception:
        return {"valid": True, "up_to_date": False}
    return {"valid": True, "up_to_date": not outdated and terrain_bytes == expected}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=Path, default=DEFAULT_CLIENT, help="WoT EU client directory")
    parser.add_argument("--out", type=Path, default=DEFAULT_VISUAL_WOTMOD, help="Output visual .wotmod path")
    parser.add_argument("--restore-engine", action="store_true", help="Restore res/engine_config.xml to stock")
    parser.add_argument(
        "--streaming-mode",
        choices=STREAMING_MODES,
        default="stock",
        help="Optional 4K streaming preset for streaming_config.xml and engine_config.xml",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    summary = build_visual_xml_wotmod(args.client, args.out)
    print(
        f"Built {summary['wotmod_path']} ({summary['size']} bytes, SHA-256={summary['sha256']}, "
        f"blendGlobalThreshold={summary['blend_threshold']})"
    )
    if args.streaming_mode != "stock":
        print(patch_engine_config(args.client, streaming_mode=args.streaming_mode))
        print(patch_streaming_config(args.client, mode=args.streaming_mode))
    elif args.restore_engine:
        print(restore_engine_config(args.client))
    ec = inspect_engine_config(args.client)
    sc = inspect_streaming_config(args.client)
    print(f"engine_config.xml: {ec['state']} ({ec['details']}, bak={ec['bak_exists']})")
    print(f"streaming_config.xml: {sc['state']} ({sc['details']}, bak={sc['bak_exists']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
