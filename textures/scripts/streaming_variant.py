#!/usr/bin/env python3
"""Offline experiment helper, never used by the app: a copy of the core mod with one streaming setting changed.

Every entry stays byte for byte except res/streaming_config.xml (loadrate) and res/engine_config.xml
(texture precache mode). STOCK precache copies the game's own node (it stores AUTO as raw bytes).
The copy is written under --out/<label>/zzz_wotgim_core.wotmod. Nothing is installed: swapping it into
the game for a live test is the user's step, and the app's Apply restores the shipping file.

    python textures/scripts/streaming_variant.py --loadrate 90 --out scratch/rdna4_experiments/streaming
    python textures/scripts/streaming_variant.py --loadrate 120 --precache STOCK --out ...
"""

import argparse
import json
import os
import tempfile
import zipfile
from typing import Any

from textures.scripts.wot_common import (  # noqa: E402
    CORE_WOTMOD, TYPE_INT, TYPE_NAMES, TYPE_STRING, decode_packed_xml, encode_packed_xml, write_wotmod_stored,
)

STREAMING, ENGINE, PRECACHE = "res/streaming_config.xml", "res/engine_config.xml", "renderer/StreamedTexturePrecache/Mode"


def make_variant(core: str, stock_engine: str, out: str, loadrate: int, precache: str) -> tuple[str, dict[str, object]]:
    """Writes the variant and returns (path, the two settings as read back from it)."""
    if loadrate < 1:
        raise ValueError("loadrate must be positive")
    if precache not in ("OFF", "STOCK"):
        raise ValueError("precache is OFF or STOCK")
    with zipfile.ZipFile(core) as archive:
        entries: list[tuple[str, bytes]] = [(i.filename, archive.read(i)) for i in archive.infolist()]
    names = [name for name, _ in entries]
    if len(set(names)) != len(names):
        raise ValueError("duplicate core archive entries")
    if STREAMING not in names or ENGINE not in names:
        raise ValueError(f"{core} has no {STREAMING} or {ENGINE}")
    patched = []
    for name, data in entries:
        if name == STREAMING:
            node = decode_packed_xml(data)
            node.set_value("loadrate", loadrate, TYPE_INT)
            data = encode_packed_xml(node)
        elif name == ENGINE:
            node = decode_packed_xml(data)
            if precache == "OFF":
                expected_mode = (TYPE_STRING, "OFF")
            else:
                with open(stock_engine, "rb") as f:
                    stock = decode_packed_xml(f.read()).find(PRECACHE)
                if stock is None:
                    raise ValueError(f"{stock_engine} has no {PRECACHE}")
                expected_mode = (stock.val_type, stock.value)
            node.set_value(PRECACHE, expected_mode[1], expected_mode[0])
            data = encode_packed_xml(node)
        patched.append((name, data))
    label = f"loadrate{loadrate}_precache{precache.lower()}"
    path = os.path.join(out, label, CORE_WOTMOD)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with tempfile.TemporaryDirectory(dir=os.path.dirname(path)) as staging:
        candidate = os.path.join(staging, CORE_WOTMOD)
        write_wotmod_stored(candidate, patched)
        read_back = _validate_variant(candidate, entries, loadrate, expected_mode)
        os.replace(candidate, path)
    return path, read_back


def _validate_variant(path: str, entries: list[tuple[str, bytes]], loadrate: int,
                      expected_mode: tuple[int, object]) -> dict[str, object]:
    with zipfile.ZipFile(path) as archive:
        names = [name for name, _ in entries]
        if [i.filename for i in archive.infolist()] != names or any(
                i.compress_type != zipfile.ZIP_STORED for i in archive.infolist()):
            raise ValueError("variant archive failed validation")
        changed = [n for (n, old) in entries if archive.read(n) != old]
        if not set(changed) <= {STREAMING, ENGINE}:
            raise ValueError(f"unexpected changes: {changed}")
        rate = decode_packed_xml(archive.read(STREAMING)).find("loadrate")
        mode = decode_packed_xml(archive.read(ENGINE)).find(PRECACHE)
        if rate is None or (rate.val_type, rate.value) != (TYPE_INT, loadrate):
            raise ValueError("loadrate readback mismatch")
        if mode is None or (mode.val_type, mode.value) != expected_mode:
            raise ValueError("precache readback mismatch")
        return {"loadrate": rate.value, "precache": mode.value}


def inspect_variant(baseline: str, variant: str) -> dict[str, object]:
    """What a variant holds against the baseline core mod: changed entries and both settings from the packed XML."""
    with zipfile.ZipFile(baseline) as base, zipfile.ZipFile(variant) as var:
        names = [i.filename for i in var.infolist()]
        if names != [i.filename for i in base.infolist()] or len(set(names)) != len(names):
            raise ValueError(f"{variant} doesn't hold the same entries as {baseline}")
        if var.testzip() is not None or any(i.compress_type != zipfile.ZIP_STORED for i in var.infolist()):
            raise ValueError(f"{variant} isn't a whole stored archive")
        changed = [n for n in names if var.read(n) != base.read(n)]
        mode = decode_packed_xml(var.read(ENGINE)).find(PRECACHE)
        return {"changed": changed,
                "loadrate": decode_packed_xml(var.read(STREAMING)).find_value("loadrate"),
                "precache": None if mode is None else mode.value,
                "precache_type": None if mode is None else TYPE_NAMES[mode.val_type]}


def read_config(path: str) -> dict[str, Any]:
    """config.json as it is. Unlike load_config, never creates or rewrites it."""
    if not os.path.isfile(path):
        raise FileNotFoundError(f"{path} does not exist; this experiment never creates one")
    with open(path, encoding="utf-8") as f:
        config = json.load(f)
    if not isinstance(config, dict) or not config.get("game_dir"):
        raise ValueError(f"{path} has no game_dir")
    return config


def main() -> None:
    from textures.scripts import build_mod as b

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--loadrate", type=int)
    parser.add_argument("--check", metavar="DIR", help="only report what every variant under DIR changes")
    parser.add_argument("--precache", choices=("OFF", "STOCK"), default="OFF")
    parser.add_argument("--core", default=os.path.join(b.DEFAULT_OUT_DIR, CORE_WOTMOD), help="built core mod to copy")
    parser.add_argument("--out", help="scratch folder (never the game or MOD folder)")
    args = parser.parse_args()
    if args.check:
        for label in sorted(os.listdir(args.check)):
            variant = os.path.join(args.check, label, CORE_WOTMOD)
            if os.path.isfile(variant):
                print(label, inspect_variant(args.core, variant))
        return
    if args.loadrate is None or not args.out:
        parser.error("--loadrate and --out are required unless --check is given")
    config = read_config(b.DEFAULT_CONFIG_PATH)
    game_dir = config.get("game_dir") or b.DEFAULT_GAME_DIR
    out = os.path.abspath(args.out)
    for guarded in (b.DEFAULT_OUT_DIR, game_dir):
        if os.path.normcase(out).startswith(os.path.normcase(os.path.abspath(guarded))):
            parser.error(f"--out must not be inside {guarded}")
    path, read_back = make_variant(args.core, os.path.join(game_dir, "res", "engine_config.xml"), out,
                                   args.loadrate, args.precache)
    print(f"{path}: {read_back}")


if __name__ == "__main__":
    main()
