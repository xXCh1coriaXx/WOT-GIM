"""Patch WoT EU PackedSection XML files for CPU stutter hygiene and visual upgrades.

Bundle 1 (engine_config.xml on disk with a build-specific stock backup):
- enableBalanceCPU: true -> false (stops legacy CPU affinity thread pinning)
- gameface/taskSystem: maxThreads=2, minThreads=1, cpuCoresThreshold=5
- logging/file: maxSizeKB=2048, trimToKB=512, messageLength=8192

Bundle 2 (zz_eu_visual_optimizations.wotmod via VFS override):
- system/data/texture_detail_levels.xml: protect _LM.dds, _(POS|ROT)_VAT.dds, and
  _(GRAD|RAMP).dds with <allowSplit>false</allowSplit> (keeps EU DXT1/DXT5 formats)
- system/data/terrain2.xml: <blendGlobalThreshold> 0.5 -> 1.0
"""

from __future__ import annotations

import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import struct
import xml.etree.ElementTree as ET
import zipfile

from build import (
    CLIENT_VERSION, DEFAULT_CLIENT, MOD_DIRECTORY, PROFILE_STATE, ModPackageIndex, check_client,
    index_mod_packages, validate_mod_package, write_atomic,
)
from patch_water_effects import (
    PackedNode,
    _decode_leaf,
    _node_name,
    encode_packed_xml,
    parse_packed_xml,
)

DEFAULT_VISUAL_WOTMOD = Path(__file__).resolve().parent / "dist/zz_eu_visual_optimizations.wotmod"
DEFAULT_TARGET_VISUAL_MOD = "zz_eu_visual_optimizations.wotmod"
TDL_PKG_MEMBER = "system/data/texture_detail_levels.xml"
TERRAIN2_PKG_MEMBER = "system/data/terrain2.xml"
ENGINE_BACKUP = PROFILE_STATE / "engine_config.xml.bak"
STREAMING_BACKUP = PROFILE_STATE / "streaming_config.xml.bak"
STOCK_ENGINE_SHA256 = "3c17faff73370936db1caef05adf01a5915e516101fe2812d891e04395981fb7"
STOCK_STREAMING_SHA256 = "2efc2270258a170522e3853017ad1bb589c9552ed67437014c99d72de6f43553"

STREAMING_MODES = ("stock", "midrange", "enthusiast")
FRAME_PACING_PRECACHE = "AUTO"
FRAME_PACING_LOADRATE = 60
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

ENGINE_TARGET = {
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
    ("animation", "streamCacheSizeKB"): 131072,
    ("webBrowser", "maxFrameRate"): 30,
}

CONTENT_PROTECT_PATTERNS = (
    r".*_LM\.dds",
    r".*_(POS|ROT)_VAT\.dds",
    r".*_(GRAD|RAMP)\.dds",
)
VEHICLES_PROTECT_PATTERNS = (
    r".*_(POS|ROT)_VAT\.dds",
    r".*_(GRAD|RAMP)\.dds",
)


def _ensure_string(strings: list[bytes], name: str) -> int:
    raw_name = name.encode("latin1")
    for idx, item in enumerate(strings):
        if item == raw_name:
            return idx
    strings.append(raw_name)
    return len(strings) - 1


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


def _apply_engine_streaming_tuning(root: PackedNode, str_names: list[str], precache_mode: str) -> None:
    _set_leaf_str(root, str_names, ("renderer", "StreamedTexturePrecache", "Mode"), precache_mode)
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

    wwise_64 = _get_leaf_by_path(root, str_names, ("soundMgr", "WWISE_adv_profile", "memoryManager_64bit"))
    if wwise_64 is not None and wwise_64.is_section:
        if _find_child(wwise_64, str_names, "IOPoolSize") is not None:
            _set_leaf_int(root, str_names, ("soundMgr", "WWISE_adv_profile", "memoryManager_64bit", "IOPoolSize"), 32)
        if _find_child(wwise_64, str_names, "IOGranularity") is not None:
            _set_leaf_int(root, str_names, ("soundMgr", "WWISE_adv_profile", "memoryManager_64bit", "IOGranularity"), 64)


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


def _apply_engine_values(root: PackedNode, str_names: list[str], vals: dict[str, object]) -> None:
    _set_leaf_bool(root, str_names, ("enableBalanceCPU",), bool(vals["enableBalanceCPU"]))
    _set_leaf_int(root, str_names, ("gameface", "taskSystem", "maxThreads"), int(vals["gameface_maxThreads"]))
    _set_leaf_int(root, str_names, ("gameface", "taskSystem", "minThreads"), int(vals["gameface_minThreads"]))
    _set_leaf_int(
        root, str_names, ("gameface", "taskSystem", "cpuCoresThreshold"), int(vals["gameface_cpuCoresThreshold"])
    )
    _set_leaf_int(root, str_names, ("logging", "file", "maxSizeKB"), int(vals["log_maxSizeKB"]))
    _set_leaf_int(root, str_names, ("logging", "file", "trimToKB"), int(vals["log_trimToKB"]))
    _set_leaf_int(root, str_names, ("logging", "file", "messageLength"), int(vals["log_messageLength"]))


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

    cpu_optimized = vals == ENGINE_TARGET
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


def patch_engine_config(
    client: Path, *, optimize_cpu: bool = True, streaming_mode: str = "stock",
    precache_mode: str = STREAMING_PRECACHE_DEFAULT,
) -> str:
    """Apply Bundle 1 CPU/stutter and/or 4K streaming precache edits to res/engine_config.xml."""
    if streaming_mode not in STREAMING_MODES:
        raise ValueError(f"Unsupported streaming_mode: {streaming_mode!r}")
    if precache_mode not in (STREAMING_PRECACHE_DEFAULT, FRAME_PACING_PRECACHE):
        raise ValueError(f"Unsupported precache mode: {precache_mode!r}")
    if not optimize_cpu and streaming_mode == "stock":
        return restore_engine_config(client)

    cfg_path = client / "res/engine_config.xml"
    bak_path = client / ENGINE_BACKUP
    raw = _verified_config_baseline(cfg_path, bak_path, STOCK_ENGINE_SHA256)
    magic, strings, root = parse_packed_xml(raw)
    if encode_packed_xml(magic, strings, root) != raw:
        raise RuntimeError("engine_config.xml PackedSection round-trip mismatch")

    str_names = [s.decode("latin1", errors="replace") for s in strings]
    if optimize_cpu:
        _apply_engine_values(root, str_names, ENGINE_TARGET)
    if streaming_mode != "stock":
        _apply_engine_streaming_tuning(root, str_names, precache_mode)

    patched = encode_packed_xml(magic, strings, root)

    v_magic, v_strings, v_root = parse_packed_xml(patched)
    if encode_packed_xml(v_magic, v_strings, v_root) != patched:
        raise RuntimeError("Patched engine_config.xml round-trip check failed")
    v_names = [s.decode("latin1", errors="replace") for s in v_strings]
    if optimize_cpu and _read_engine_values(v_root, v_names) != ENGINE_TARGET:
        raise RuntimeError("Patched engine_config.xml CPU values did not verify")
    if streaming_mode != "stock" and (
        _read_precache_mode(v_root, v_names) != precache_mode or not _has_engine_streaming_tuning(v_root, v_names)
    ):
        raise RuntimeError("Patched engine_config.xml streaming values did not verify")

    if not bak_path.is_file():
        write_atomic(bak_path, raw)
    write_atomic(cfg_path, patched)
    summary_parts = []
    if optimize_cpu:
        summary_parts.append("BalanceCPU=false, Gameface=1..2/thr=5, Log=512/2048KB")
    if streaming_mode != "stock":
        summary_parts.append(f"Streaming={streaming_mode}, Precache={precache_mode}")
    return f"Optimized res/engine_config.xml ({'; '.join(summary_parts)})"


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


def frame_pacing_is_active(engine: dict[str, object], streaming: dict[str, object]) -> bool:
    return (
        engine.get("streaming_tuned") is True
        and engine.get("precache_mode") == FRAME_PACING_PRECACHE
        and streaming.get("mode") in STREAMING_TARGETS
        and streaming.get("loadrate") == FRAME_PACING_LOADRATE
    )


def patch_streaming_config(client: Path, mode: str = "enthusiast", *, loadrate: int | None = None) -> str:
    """Patch res/streaming_config.xml for 4K streaming budgets (or restore when mode=='stock')."""
    if mode not in STREAMING_MODES:
        raise ValueError(f"Unsupported streaming mode: {mode!r}")
    if mode == "stock":
        return restore_streaming_config(client)

    cfg_path = client / "res/streaming_config.xml"
    bak_path = client / STREAMING_BACKUP
    raw = _verified_config_baseline(cfg_path, bak_path, STOCK_STREAMING_SHA256)
    magic, strings, root = parse_packed_xml(raw)
    if encode_packed_xml(magic, strings, root) != raw:
        raise RuntimeError("streaming_config.xml PackedSection round-trip mismatch")

    str_names = [s.decode("latin1", errors="replace") for s in strings]
    _strip_children_named(root, str_names, "minScale")
    target = dict(STREAMING_TARGETS[mode])
    if loadrate is not None:
        target["loadrate"] = loadrate
    _apply_streaming_values(root, str_names, target)
    patched = encode_packed_xml(magic, strings, root)

    v_magic, v_strings, v_root = parse_packed_xml(patched)
    if encode_packed_xml(v_magic, v_strings, v_root) != patched:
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


def _add_no_split_rules(
    dir_node: PackedNode,
    strings: list[bytes],
    str_names: list[str],
    patterns: tuple[str, ...],
) -> int:
    rule_idx = _ensure_string(strings, "rule")
    allow_split_idx = _ensure_string(strings, "allowSplit")
    pattern_idx = _ensure_string(strings, "pattern")
    str_names[:] = [s.decode("latin1", errors="replace") for s in strings]

    existing: set[str] = set()
    for child in dir_node.children:
        if child.is_section and _node_name(child, str_names) == "rule":
            pat_leaf = _find_child(child, str_names, "pattern")
            if pat_leaf is not None and not pat_leaf.is_section:
                existing.add(_decode_leaf(pat_leaf.ctype, pat_leaf.own_data))

    added = 0
    for pat in patterns:
        if pat in existing:
            continue
        rule_node = PackedNode(
            name_idx=rule_idx,
            ctype=0,
            own_type=1,
            own_data=b"",
            children=[
                PackedNode(
                    name_idx=allow_split_idx,
                    ctype=4,
                    own_type=4,
                    own_data=_encode_bool(False),
                    children=[],
                ),
                PackedNode(
                    name_idx=pattern_idx,
                    ctype=1,
                    own_type=1,
                    own_data=pat.encode("latin1"),
                    children=[],
                ),
            ],
        )
        dir_node.children.append(rule_node)
        added += 1
    return added


def _patch_texture_detail_levels_bytes(raw: bytes) -> tuple[bytes, int]:
    magic, strings, root = parse_packed_xml(raw)
    if encode_packed_xml(magic, strings, root) != raw:
        raise RuntimeError("texture_detail_levels.xml PackedSection round-trip mismatch")

    str_names = [s.decode("latin1", errors="replace") for s in strings]
    dir_map: dict[str, PackedNode] = {}
    for child in root.children:
        if child.is_section and _node_name(child, str_names) == "directory":
            path_leaf = _find_child(child, str_names, "path")
            if path_leaf is not None and not path_leaf.is_section:
                dir_map[_decode_leaf(path_leaf.ctype, path_leaf.own_data)] = child

    if "content" not in dir_map or "vehicles" not in dir_map:
        raise KeyError("Expected 'content' and 'vehicles' directories in texture_detail_levels.xml")

    added = 0
    added += _add_no_split_rules(dir_map["content"], strings, str_names, CONTENT_PROTECT_PATTERNS)
    added += _add_no_split_rules(dir_map["vehicles"], strings, str_names, VEHICLES_PROTECT_PATTERNS)

    patched = encode_packed_xml(magic, strings, root)
    v_magic, v_strings, v_root = parse_packed_xml(patched)
    if encode_packed_xml(v_magic, v_strings, v_root) != patched:
        raise RuntimeError("Patched texture_detail_levels.xml round-trip check failed")
    return patched, added


def _patch_terrain2_bytes(raw: bytes) -> tuple[bytes, float]:
    magic, strings, root = parse_packed_xml(raw)
    if encode_packed_xml(magic, strings, root) != raw:
        raise RuntimeError("terrain2.xml PackedSection round-trip mismatch")

    str_names = [s.decode("latin1", errors="replace") for s in strings]
    leaf = _get_leaf_by_path(root, str_names, ("blendGlobalThreshold",))
    if leaf is None or leaf.is_section:
        raise KeyError("Missing blendGlobalThreshold in terrain2.xml")

    new_ctype, new_data = _encode_float_like(leaf.ctype, 1.0)
    leaf.ctype = new_ctype
    leaf.own_type = new_ctype
    leaf.own_data = new_data

    patched = encode_packed_xml(magic, strings, root)
    v_magic, v_strings, v_root = parse_packed_xml(patched)
    if encode_packed_xml(v_magic, v_strings, v_root) != patched:
        raise RuntimeError("Patched terrain2.xml round-trip check failed")
    v_names = [s.decode("latin1", errors="replace") for s in v_strings]
    v_leaf = _get_leaf_by_path(v_root, v_names, ("blendGlobalThreshold",))
    if v_leaf is None:
        raise RuntimeError("Missing blendGlobalThreshold after reparsing terrain2.xml")
    verified_val = float(_decode_leaf(v_leaf.ctype, v_leaf.own_data))
    if abs(verified_val - 1.0) > 1e-4:
        raise RuntimeError(f"Expected blendGlobalThreshold==1.0, got {verified_val}")
    return patched, verified_val


def find_base_tdl_source(
    client: Path,
    *,
    target_mod_name: str = DEFAULT_TARGET_VISUAL_MOD,
    mod_index: ModPackageIndex | None = None,
) -> tuple[bytes, str | None]:
    """Find the highest-priority texture_detail_levels.xml base before target_mod_name, or fall back to misc.pkg."""
    mods_dir = _mods_dir(client)
    target_key = target_mod_name.casefold()
    tdl_member_key = f"res/{TDL_PKG_MEMBER}".casefold()

    if mod_index is None or mod_index.folder != mods_dir or tdl_member_key not in mod_index.read_members:
        mod_index = index_mod_packages(mods_dir, read_members={tdl_member_key})
    providers = sorted(mod_index.providers(tdl_member_key), key=lambda package: package.path.name.casefold())
    selected = None
    for package in providers:
        other = package.path
        if other.parent != mods_dir or other.name.casefold() == target_key or tdl_member_key not in package.extracted:
            continue
        if other.name.casefold() > target_key:
            raise ValueError(f"{other.name} sorts after {target_mod_name} and would override res/{TDL_PKG_MEMBER}")
        selected = other, package.extracted[tdl_member_key]
    if selected is not None:
        other, raw = selected
        magic, strings, root = parse_packed_xml(raw)
        if encode_packed_xml(magic, strings, root) != raw:
            raise RuntimeError(f"{other.name} res/{TDL_PKG_MEMBER} PackedSection round-trip mismatch")
        return raw, other.name

    misc_pkg = client / "res/packages/misc.pkg"
    if not misc_pkg.is_file():
        raise FileNotFoundError(f"Missing misc.pkg: {misc_pkg}")
    with zipfile.ZipFile(misc_pkg, "r") as zin:
        raw = zin.read(TDL_PKG_MEMBER)
    return raw, None


def has_tankport_tdl_rules(raw: bytes) -> bool:
    """Return True if raw PackedSection XML contains all TankPort TDL no-split rules."""
    try:
        _, strings, root = parse_packed_xml(raw)
        str_names = [s.decode("latin1", errors="replace") for s in strings]
        dir_map: dict[str, PackedNode] = {}
        for child in root.children:
            if child.is_section and _node_name(child, str_names) == "directory":
                path_leaf = _find_child(child, str_names, "path")
                if path_leaf is not None and not path_leaf.is_section:
                    dir_map[_decode_leaf(path_leaf.ctype, path_leaf.own_data)] = child
        if "content" not in dir_map or "vehicles" not in dir_map:
            return False

        def _patterns_in(dir_node: PackedNode) -> set[str]:
            pats: set[str] = set()
            for child in dir_node.children:
                if child.is_section and _node_name(child, str_names) == "rule":
                    pat_leaf = _find_child(child, str_names, "pattern")
                    if pat_leaf is not None and not pat_leaf.is_section:
                        pats.add(_decode_leaf(pat_leaf.ctype, pat_leaf.own_data))
            return pats

        return (
            set(CONTENT_PROTECT_PATTERNS).issubset(_patterns_in(dir_map["content"]))
            and set(VEHICLES_PROTECT_PATTERNS).issubset(_patterns_in(dir_map["vehicles"]))
        )
    except Exception:
        return False


def build_layered_tdl_bytes(client: Path, *, mod_index: ModPackageIndex | None = None) -> tuple[bytes, str | None, int]:
    """Build merged texture_detail_levels.xml bytes layered onto any earlier VFS .wotmod."""
    base_tdl, merged_mod_name = find_base_tdl_source(client, mod_index=mod_index)
    textures, rules_added = _patch_texture_detail_levels_bytes(base_tdl)
    return textures, merged_mod_name, rules_added


def build_visual_xml_wotmod(
    client: Path, out_wotmod: Path, *, include_textures: bool = True, mod_index: ModPackageIndex | None = None,
) -> dict[str, object]:
    """Build uncompressed .wotmod with EU-safe Bundle 2 texture & terrain2 XML upgrades."""
    check_client(client)
    misc_pkg = client / "res/packages/misc.pkg"
    if not misc_pkg.is_file():
        raise FileNotFoundError(f"Missing misc.pkg: {misc_pkg}")

    with zipfile.ZipFile(misc_pkg, "r") as zin:
        terrain, blend_threshold = _patch_terrain2_bytes(zin.read(TERRAIN2_PKG_MEMBER))

    entries = {}
    rules_added = 0
    merged_mod_name: str | None = None
    if include_textures:
        base_tdl, merged_mod_name = find_base_tdl_source(client, mod_index=mod_index)
        textures, rules_added = _patch_texture_detail_levels_bytes(base_tdl)
        entries[f"res/{TDL_PKG_MEMBER}"] = textures
    entries[f"res/{TERRAIN2_PKG_MEMBER}"] = terrain

    output = BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as zout:
        for name, data in entries.items():
            zout.writestr(zipfile.ZipInfo(name), data)

    contents = output.getvalue()
    validate_mod_package(contents, entries.keys())
    write_atomic(out_wotmod, contents)
    return {
        "wotmod_path": str(out_wotmod),
        "size": len(contents),
        "sha256": sha256(contents).hexdigest(),
        "rules_added": rules_added,
        "blend_threshold": blend_threshold,
        "merged_from": merged_mod_name,
    }


def verify_visual_wotmod_bytes(
    client: Path, contents: bytes, *, mod_index: ModPackageIndex | None = None,
) -> dict[str, object]:
    """Verify visual .wotmod bytes against terrain2.xml and layered texture_detail_levels.xml."""
    terrain_member = f"res/{TERRAIN2_PKG_MEMBER}"
    tdl_member = f"res/{TDL_PKG_MEMBER}"
    has_textures = False
    try:
        with zipfile.ZipFile(BytesIO(contents), "r") as zin:
            names = zin.namelist()
            has_textures = tdl_member in names
            expected_members = {terrain_member, tdl_member} if has_textures else {terrain_member}
            if (
                len(names) != len(expected_members)
                or set(names) != expected_members
                or any(info.compress_type != zipfile.ZIP_STORED for info in zin.infolist())
                or zin.testzip() is not None
            ):
                return {"valid": False, "up_to_date": False, "has_textures": has_textures, "merged_from": None}
            terrain_bytes = zin.read(terrain_member)
            tdl_bytes = zin.read(tdl_member) if has_textures else None

        t_magic, t_strings, t_root = parse_packed_xml(terrain_bytes)
        if encode_packed_xml(t_magic, t_strings, t_root) != terrain_bytes:
            return {"valid": False, "up_to_date": False, "has_textures": has_textures, "merged_from": None}
        t_names = [s.decode("latin1", errors="replace") for s in t_strings]
        t_leaf = _get_leaf_by_path(t_root, t_names, ("blendGlobalThreshold",))
        if t_leaf is None or t_leaf.is_section:
            return {"valid": False, "up_to_date": False, "has_textures": has_textures, "merged_from": None}
        blend_val = float(_decode_leaf(t_leaf.ctype, t_leaf.own_data))
        if abs(blend_val - 1.0) > 1e-4:
            return {"valid": False, "up_to_date": False, "has_textures": has_textures, "merged_from": None}

        if tdl_bytes is not None:
            d_magic, d_strings, d_root = parse_packed_xml(tdl_bytes)
            if encode_packed_xml(d_magic, d_strings, d_root) != tdl_bytes:
                return {"valid": False, "up_to_date": False, "has_textures": has_textures, "merged_from": None}
    except Exception:
        return {"valid": False, "up_to_date": False, "has_textures": has_textures, "merged_from": None}

    terrain_up_to_date = False
    misc_pkg = client / "res/packages/misc.pkg"
    if misc_pkg.is_file():
        try:
            with zipfile.ZipFile(misc_pkg, "r") as zin:
                expected_terrain, _ = _patch_terrain2_bytes(zin.read(TERRAIN2_PKG_MEMBER))
            terrain_up_to_date = terrain_bytes == expected_terrain
        except Exception:
            terrain_up_to_date = False

    if not has_textures:
        return {
            "valid": True,
            "up_to_date": terrain_up_to_date,
            "has_textures": False,
            "merged_from": None,
        }

    try:
        base_tdl, base_merged_from = find_base_tdl_source(client, mod_index=mod_index)
        expected_tdl, _ = _patch_texture_detail_levels_bytes(base_tdl)
        tdl_up_to_date = tdl_bytes == expected_tdl
        merged_from = base_merged_from if tdl_up_to_date else None
    except Exception:
        tdl_up_to_date = False
        merged_from = None

    return {
        "valid": True,
        "up_to_date": terrain_up_to_date and tdl_up_to_date,
        "has_textures": True,
        "merged_from": merged_from,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=Path, default=DEFAULT_CLIENT, help="WoT EU client directory")
    parser.add_argument("--out", type=Path, default=DEFAULT_VISUAL_WOTMOD, help="Output visual .wotmod path")
    parser.add_argument("--patch-engine", action="store_true", help="Apply Bundle 1 edits to res/engine_config.xml")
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
        f"rules_added={summary['rules_added']}, blendGlobalThreshold={summary['blend_threshold']}, "
        f"merged_from={summary['merged_from']})"
    )
    if args.patch_engine or args.streaming_mode != "stock":
        print(
            patch_engine_config(
                args.client,
                optimize_cpu=args.patch_engine,
                streaming_mode=args.streaming_mode,
            )
        )
        if args.streaming_mode != "stock":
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
