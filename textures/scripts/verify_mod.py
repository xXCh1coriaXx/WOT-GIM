#!/usr/bin/env python3
"""
verify_mod.py - Verification suite for World of Tanks 4K Texture Mod suite (Cruiser IV, Felice, E 50 Ausf. M).

Validates:
1. preferences.xml: TEXTURE_QUALITY activeOption == 0.
2. zzz_tank_4k_streaming.wotmod:
   - ZIP_STORED (compress_type == 0), 3 PackedSection XMLs.
   - engine_config.xml: renderer/StreamedTexturePrecache/Mode == 'OFF', renderer/streaming/{MAX..MIN} == 1, maxDetailDistance == 150.
   - streaming_config.xml: flatteningFactor=4, minScale absent, enthusiast defaults (nolimits=8192, textures/tanks=4096).
   - texture_detail_levels.xml: valid rules for all 3 tanks (GB59_Cruiser_Mk_IV, It35_Felice, G73_E50_Ausf_M).
3. Texture .wotmods (cruiser_iv_4k.wotmod, felice_4k.wotmod, e50m_4k.wotmod, camos_4k.wotmod):
   - ZIP_STORED (compress_type == 0).
   - HD: dims == 2 * SD, mips == 1, FourCC match, exact byte size.
   - SD / camos: full mip chain down to 1x1, FourCC match, exact byte size.
4. SHA256 sync check and absence of legacy .wotmods in MOD/ and auto-detected game mods/<version>/.
5. ANM channel & normal validation:
   - E 50 Ausf. M _ANM textures with _ANM.r cutout/opacity masks preserve Red channel (max >= 200).
   - Cruiser_Mk_IV, Felice, and non-cutout E 50 Ausf. M _ANM textures have R == 0.
   - All _ANM textures have B == 0 and unit-circle (X=Alpha, Y=Green) tangent normals.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import math
import json
import stat
import hashlib
import threading
import zipfile
import argparse
import tempfile
import subprocess
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
import xml.etree.ElementTree as ET
from typing import Callable, Dict, Any, List, Optional, Tuple

import numpy as np
from PIL import Image

from wot_common import (
    STREAMING_WOTMOD,
    CAMOS_WOTMOD,
    LEGACY_WOTMODS,
    TANK_SPECS,
    CAMO_SPECS,
    VRAM_PROFILES,
    bw_path_matches,
    calc_dxt_mip_size,
    decode_packed_xml,
    detect_wot_version,
    parse_dds_header,
)
from wot_discovery import (
    DEFAULT_CONFIG_PATH,
    CamoTexture,
    detect_client_paths,
    get_tank_spec_dict,
    load_config,
)

from pathlib import Path

DEFAULT_GAME_DIR = os.environ.get("WOT_GAME_DIR", r"c:\Games\World_of_Tanks_EU_(2)")
DEFAULT_CLIENT_MODS_DIR = os.path.join(DEFAULT_GAME_DIR, "mods", detect_wot_version(DEFAULT_GAME_DIR))
_script_path = Path(__file__).resolve()
DEFAULT_REPO_DIR = str(
    _script_path.parents[2]
    if len(_script_path.parents) > 2
    and ((_script_path.parents[2] / "cache_upscaled").exists() or (_script_path.parents[2] / "textures" / "scripts").exists())
    else _script_path.parents[1]
)
DEFAULT_REPO_MODS_DIR = os.path.join(DEFAULT_REPO_DIR, "MOD")
DEFAULT_CACHE_DIR = os.path.join(DEFAULT_REPO_DIR, "cache_upscaled")
DEFAULT_TEXCONV = os.path.join(DEFAULT_REPO_DIR, "tools", "texconv.exe")
_APPDATA = os.environ.get("APPDATA", r"C:\Users\ADMIN\AppData\Roaming")
DEFAULT_PREFS_FILE = os.path.join(_APPDATA, "Wargaming.net", "WorldOfTanks", "preferences.xml")


def _resolve_tank_specs(
    config: Optional[Dict[str, Any]],
    game_dir: str,
    include_disabled: bool = False,
) -> Dict[str, Dict[str, Any]]:
    if not config or not config.get("tanks"):
        return dict(TANK_SPECS)
    specs: Dict[str, Dict[str, Any]] = {}
    for entry in config["tanks"]:
        if not include_disabled and not entry.get("enabled", True):
            continue
        spec = get_tank_spec_dict(entry, game_dir)
        specs[spec["key"]] = spec
    return specs


_PREFS_LOCK = threading.Lock()
_PREFS_CACHE: "OrderedDict[Tuple[str, int, int], Tuple[bool, Optional[int], str]]" = OrderedDict()
_PREFS_CACHE_MAX = 16


def _read_preferences_tq(prefs_path: str = DEFAULT_PREFS_FILE) -> Tuple[bool, Optional[int], str]:
    """Returns (ok, texture_quality_value, detail_message)."""
    try:
        st = os.stat(prefs_path)
        if not stat.S_ISREG(st.st_mode):
            return False, None, f"preferences.xml not found at {prefs_path}"
    except OSError:
        return False, None, f"preferences.xml not found at {prefs_path}"

    key = (os.path.normcase(os.path.abspath(prefs_path)), st.st_size, st.st_mtime_ns)
    with _PREFS_LOCK:
        cached = _PREFS_CACHE.get(key)
        if cached is not None:
            _PREFS_CACHE.move_to_end(key)
            return cached

    try:
        tree = ET.parse(prefs_path)
        root = tree.getroot()
        result: Optional[Tuple[bool, Optional[int], str]] = None
        for entry in root.findall(".//entry"):
            label = entry.find("label")
            if label is not None and label.text and label.text.strip() == "TEXTURE_QUALITY":
                opt = entry.find("activeOption")
                if opt is not None and opt.text:
                    tq_val = int(opt.text.strip())
                    if tq_val == 0:
                        result = (True, 0, "TEXTURE_QUALITY activeOption == 0 (Maximum)")
                    else:
                        result = (False, tq_val, f"TEXTURE_QUALITY activeOption == {tq_val}, expected 0 (Maximum)")
                    break
        if result is None:
            result = (False, None, "TEXTURE_QUALITY entry not found in preferences.xml")
    except Exception as err:
        return False, None, f"Error parsing preferences.xml: {err}"

    with _PREFS_LOCK:
        _PREFS_CACHE[key] = result
        _PREFS_CACHE.move_to_end(key)
        while len(_PREFS_CACHE) > _PREFS_CACHE_MAX:
            _PREFS_CACHE.popitem(last=False)
    return result


_SHA256_LOCK = threading.Lock()
_SHA256_CACHE: "OrderedDict[Tuple[str, int, int], str]" = OrderedDict()
_SHA256_CACHE_MAX = 512
_SHA256_CACHE_FILE: Optional[str] = None
_SHA256_CACHE_LOADED_PATH: Optional[str] = None


def _sha256_cache_path() -> str:
    if _SHA256_CACHE_FILE:
        return _SHA256_CACHE_FILE
    env_path = os.environ.get("WOT_GIM_HASH_CACHE_PATH", "").strip()
    if env_path:
        return env_path
    return os.path.join(DEFAULT_REPO_MODS_DIR, ".hash_cache.json")


def _load_sha256_cache_locked(cache_path: str) -> None:
    global _SHA256_CACHE_LOADED_PATH
    if _SHA256_CACHE_LOADED_PATH == cache_path:
        return
    _SHA256_CACHE_LOADED_PATH = cache_path
    if not os.path.isfile(cache_path):
        return
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or data.get("version") != 1:
            return
        entries = data.get("entries")
        if not isinstance(entries, list):
            return
        for item in entries[-_SHA256_CACHE_MAX:]:
            if not isinstance(item, dict):
                continue
            p = item.get("path")
            sz = item.get("size")
            mt = item.get("mtime_ns")
            dig = item.get("sha256")
            if (
                isinstance(p, str)
                and type(sz) is int
                and type(mt) is int
                and isinstance(dig, str)
                and len(dig) == 64
            ):
                k = (os.path.normcase(os.path.abspath(p)), sz, mt)
                _SHA256_CACHE[k] = dig
                _SHA256_CACHE.move_to_end(k)
        while len(_SHA256_CACHE) > _SHA256_CACHE_MAX:
            _SHA256_CACHE.popitem(last=False)
    except Exception:
        pass


def _save_sha256_cache_locked(cache_path: str) -> None:
    try:
        abs_cache = os.path.abspath(cache_path)
        parent = os.path.dirname(abs_cache)
        explicit = bool(_SHA256_CACHE_FILE or os.environ.get("WOT_GIM_HASH_CACHE_PATH", "").strip())
        if not os.path.isdir(parent):
            if explicit:
                os.makedirs(parent, exist_ok=True)
            else:
                return
        payload = {
            "version": 1,
            "entries": [
                {"path": k[0], "size": k[1], "mtime_ns": k[2], "sha256": v}
                for k, v in list(_SHA256_CACHE.items())[-_SHA256_CACHE_MAX:]
            ],
        }
        fd, tmp_path = tempfile.mkstemp(prefix=".hash_cache_", suffix=".tmp", dir=parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, separators=(",", ":"))
            os.replace(tmp_path, abs_cache)
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
    except Exception:
        pass


def clear_sha256_cache(remove_disk: bool = False) -> None:
    global _SHA256_CACHE_LOADED_PATH
    with _SHA256_LOCK:
        _SHA256_CACHE.clear()
        _SHA256_CACHE_LOADED_PATH = None
        if remove_disk:
            cache_path = _sha256_cache_path()
            try:
                if os.path.isfile(cache_path):
                    os.unlink(cache_path)
            except OSError:
                pass


_SUBPROCESS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def sha256_file(path: str) -> str:
    st = os.stat(path)
    key = (os.path.normcase(os.path.abspath(path)), st.st_size, st.st_mtime_ns)
    cache_path = _sha256_cache_path()
    with _SHA256_LOCK:
        _load_sha256_cache_locked(cache_path)
        cached = _SHA256_CACHE.get(key)
        if cached is not None:
            _SHA256_CACHE.move_to_end(key)
            return cached

    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    digest = h.hexdigest()

    with _SHA256_LOCK:
        _load_sha256_cache_locked(cache_path)
        _SHA256_CACHE[key] = digest
        _SHA256_CACHE.move_to_end(key)
        while len(_SHA256_CACHE) > _SHA256_CACHE_MAX:
            _SHA256_CACHE.popitem(last=False)
        _save_sha256_cache_locked(cache_path)
    return digest


def check_preferences(prefs_path: str = DEFAULT_PREFS_FILE) -> bool:
    """1. check_preferences(): TEXTURE_QUALITY == 0."""
    print("\n[CHECK 1/5] Validating Preferences XML...")
    ok, _tq, detail = _read_preferences_tq(prefs_path)
    print(f"  [{'OK' if ok else 'FAIL'}] {detail}")
    return ok


def check_streaming_wotmod(
    mod_dir: str = DEFAULT_REPO_MODS_DIR,
    profile: str = "enthusiast",
    tank_specs: Optional[Dict[str, Dict[str, Any]]] = None,
) -> bool:
    """
    2. check_streaming_wotmod(mod_dir, profile): verify zzz_tank_4k_streaming.wotmod
    (ZIP_STORED, 3 XMLs, Mode == 'OFF', renderer/streaming/* == 1, maxDetailDistance == 150,
    streaming_config profile, and texture_detail_levels.xml rules for all active tanks).
    """
    active_specs = tank_specs if tank_specs is not None else TANK_SPECS
    vram_cfg = VRAM_PROFILES[profile]
    wotmod_path = os.path.join(mod_dir, STREAMING_WOTMOD)
    print(f"\n[CHECK 2/5] Validating Streaming Mod (profile={profile}): {wotmod_path}...")
    if not os.path.isfile(wotmod_path):
        print(f"  [FAIL] Streaming mod file not found: {wotmod_path}")
        return False

    with zipfile.ZipFile(wotmod_path, "r") as zf:
        # Check ZIP_STORED
        for info in zf.infolist():
            if info.compress_type != zipfile.ZIP_STORED:
                print(f"  [FAIL] {info.filename} is compressed (type={info.compress_type}), must be ZIP_STORED (0)")
                return False

        namelist = set(zf.namelist())
        expected_xmls = {
            "res/engine_config.xml",
            "res/streaming_config.xml",
            "res/system/data/texture_detail_levels.xml",
        }
        missing_xmls = sorted(expected_xmls - namelist)
        if missing_xmls:
            print(f"  [FAIL] Missing expected XMLs in {STREAMING_WOTMOD}: {missing_xmls}")
            return False

        # 1. engine_config.xml
        e_node = decode_packed_xml(zf.read("res/engine_config.xml"))
        mode_val = e_node.find_value("renderer/StreamedTexturePrecache/Mode")
        if mode_val != "OFF":
            print(f"  [FAIL] StreamedTexturePrecache/Mode != 'OFF' (got {mode_val!r})")
            return False
        for preset in ["MAX", "HIGH", "MEDIUM", "LOW", "MIN"]:
            v = e_node.find_value(f"renderer/streaming/{preset}")
            if v != 1:
                print(f"  [FAIL] renderer/streaming/{preset} != 1 (got {v})")
                return False
        mdd_val = e_node.find_value("renderer/maxDetailDistance")
        if mdd_val != 150:
            print(f"  [FAIL] renderer/maxDetailDistance != 150 (got {mdd_val})")
            return False
        print("  [OK] res/engine_config.xml verified (Mode='OFF', streaming/*=1, maxDetailDistance=150)")

        # 2. streaming_config.xml
        s_node = decode_packed_xml(zf.read("res/streaming_config.xml"))

        ff_val = s_node.find_value("flatteningFactor")
        if ff_val is None or int(ff_val) != 4:
            print(f"  [FAIL] flatteningFactor != 4 (got {ff_val})")
            return False

        min_scale = s_node.find("minScale")
        if min_scale is not None:
            print(f"  [FAIL] minScale is present in streaming_config.xml (value={min_scale.value}), expected absent")
            return False
        mem_limits = s_node.find("memory_limits")
        if mem_limits is not None:
            for mem_prof in mem_limits.children:
                if mem_prof.find("minScale") is not None:
                    print(f"  [FAIL] minScale is present under memory_limits/{mem_prof.name}")
                    return False

        nolimits_val = s_node.find_value("nolimits")
        if nolimits_val is None or int(nolimits_val) != vram_cfg["nolimits"]:
            print(f"  [FAIL] nolimits != {vram_cfg['nolimits']} (got {nolimits_val})")
            return False

        lr_val = s_node.find_value("loadrate")
        if lr_val is None or int(lr_val) != vram_cfg["loadrate"]:
            print(f"  [FAIL] loadrate != {vram_cfg['loadrate']} (got {lr_val})")
            return False

        tanks_val = s_node.find_value("textures/tanks")
        if tanks_val is None or int(tanks_val) != vram_cfg["textures_tanks"]:
            print(f"  [FAIL] textures/tanks != {vram_cfg['textures_tanks']} (got {tanks_val})")
            return False

        content_val = s_node.find_value("textures/content")
        if content_val is None or int(content_val) != vram_cfg["textures_content"]:
            print(f"  [FAIL] textures/content != {vram_cfg['textures_content']} (got {content_val})")
            return False

        geom_val = s_node.find_value("geometry/tanks")
        if geom_val is None or int(geom_val) != vram_cfg["geometry_tanks"]:
            print(f"  [FAIL] geometry/tanks != {vram_cfg['geometry_tanks']} (got {geom_val})")
            return False

        print(f"  [OK] res/streaming_config.xml verified (flatteningFactor=4, minScale absent, nolimits={nolimits_val}, loadrate={lr_val}, tanks={tanks_val}, content={content_val}, geom={geom_val})")

        # 3. texture_detail_levels.xml
        t_node = decode_packed_xml(zf.read("res/system/data/texture_detail_levels.xml"))
        v_dir = next((c for c in t_node.children if c.name == "directory" and bw_path_matches(c, "vehicles")), None)
        if not v_dir:
            print("  [FAIL] vehicles directory node missing in texture_detail_levels.xml")
            return False

        for tank_key, spec in active_specs.items():
            nation = spec["nation"]
            vdir = spec["vehicle_dir"]
            nation_node = next((c for c in v_dir.children if c.name == "directory" and bw_path_matches(c, nation)), None)
            if not nation_node:
                print(f"  [FAIL] Missing nation node <path>{nation}</path> in texture_detail_levels.xml")
                return False
            tank_node = next((c for c in nation_node.children if c.name == "directory" and bw_path_matches(c, vdir)), None)
            if not tank_node:
                print(f"  [FAIL] Missing tank node <path>{vdir}</path> under {nation} in texture_detail_levels.xml")
                return False

            patterns = [r.find_value("pattern") for r in tank_node.children if r.name == "rule"]
            if ".*" not in patterns:
                print(f"  [FAIL] Missing catch-all (.*) streaming rule for {vdir}")
                return False
            if r".*_HangarShadowMap\.dds$" not in patterns:
                print(f"  [FAIL] Missing HangarShadowMap exclusion rule for {vdir}")
                return False
            if r".*_ID\.dds$" not in patterns:
                print(f"  [FAIL] Missing ID exclusion rule for {vdir}")
                return False
            if r".*_T2DA\.dds$" not in patterns:
                print(f"  [FAIL] Missing T2DA exclusion rule for {vdir}")
                return False

            # In BigWorld TextureDetailLevels, rules inside a <directory> are evaluated sequentially.
            # Later rules override earlier ones. Catch-all '.*' MUST precede specific exclusions
            # so that non-split textures (HangarShadowMap, ID, T2DA) are not overridden to allowSplit=True.
            star_idx = patterns.index(".*")
            for excl in [r".*_HangarShadowMap\.dds$", r".*_ID\.dds$", r".*_T2DA\.dds$"]:
                if star_idx > patterns.index(excl):
                    print(f"  [FAIL] Inverted rule order in {vdir}: '.*' must precede exclusion {excl}")
                    return False
            print(f"  [OK] texture_detail_levels.xml verified for {nation}/{vdir} (rule order validated)")

    return True


def _check_camos_wotmod(mod_dir: str, texconv_path: str = DEFAULT_TEXCONV,
                        camo_specs: Optional[list[CamoTexture]] = None) -> Tuple[bool, int]:
    """Validates camos_4k.wotmod headers, full mip chain, byte sizes, and non-empty channels."""
    wotmod_path = os.path.join(mod_dir, CAMOS_WOTMOD)
    if not os.path.isfile(wotmod_path):
        print(f"  [FAIL] Required camo mod file not found: {wotmod_path}")
        return False, 0
    if not os.path.isfile(texconv_path):
        print(f"  [FAIL] texconv.exe not found at: {texconv_path}")
        return False, 0

    all_passed = True
    checked = 0
    presets = {spec[0]: spec[-1] for spec in CAMO_SPECS}
    if camo_specs is None:
        specs = [(entry, w, h, fmt, False) for entry, _pkg, _vw, _vh, w, h, fmt, _kind in CAMO_SPECS]
    else:
        specs = []
        for camo in camo_specs:
            w, h = camo.target_width, camo.target_height
            if camo.split:
                specs.extend(((camo.source, w, h, camo.encoding, True),
                              (camo.entry, max(1, w // 2), max(1, h // 2), camo.encoding, False)))
            else:
                specs.append((camo.entry, w, h, camo.encoding, False))
    print(f"  -> Checking {CAMOS_WOTMOD} ({len(specs)} DDS files)...")
    with zipfile.ZipFile(wotmod_path, "r") as zf:
        namelist = set(zf.namelist())
        expected = {f"res/{spec[0]}" for spec in specs}
        extra = {entry for entry in namelist if entry.startswith("res/") and entry.lower().endswith(".dds")} - expected
        if extra:
            print(f"    [FAIL] Unselected camouflage textures in {CAMOS_WOTMOD}: {', '.join(sorted(extra))}")
            all_passed = False
        for info in zf.infolist():
            if info.compress_type != zipfile.ZIP_STORED:
                print(f"    [FAIL] {info.filename} is compressed (type={info.compress_type}), must be ZIP_STORED (0)")
                return False, checked

        with tempfile.TemporaryDirectory() as td:
            for vfs_rel_dds, target_w, target_h, encoding, mip0_only in specs:
                vfs_entry = f"res/{vfs_rel_dds}"
                if vfs_entry not in namelist:
                    print(f"    [FAIL] Missing camo entry in {CAMOS_WOTMOD}: {vfs_entry}")
                    all_passed = False
                    continue

                dds_bytes = zf.read(vfs_entry)
                hdr = parse_dds_header(dds_bytes)
                dx10 = encoding.startswith("BC7_")
                fourcc = "DX10" if dx10 else encoding
                header_size = 148 if dx10 else 128
                exp_mips = 1 if mip0_only else int(math.log2(max(target_w, target_h))) + 1
                exp_caps = 0x1000 if exp_mips == 1 else 0x00401008

                if hdr["width"] != target_w or hdr["height"] != target_h:
                    print(f"    [FAIL] {vfs_entry} dims {hdr['width']}x{hdr['height']} != {target_w}x{target_h}")
                    all_passed = False
                if hdr["mips"] != exp_mips:
                    print(f"    [FAIL] {vfs_entry} mips {hdr['mips']} != {exp_mips}")
                    all_passed = False
                if hdr["fourcc"] != fourcc:
                    print(f"    [FAIL] {vfs_entry} fourcc {hdr['fourcc']} != {fourcc}")
                    all_passed = False
                if dx10 and int.from_bytes(dds_bytes[128:132], "little") != (99 if encoding.endswith("_SRGB") else 98):
                    print(f"    [FAIL] {vfs_entry} DXGI format differs from {encoding}")
                    all_passed = False
                if hdr["caps"] != exp_caps:
                    print(f"    [FAIL] {vfs_entry} caps 0x{hdr['caps']:08X} != 0x{exp_caps:08X}")
                    all_passed = False
                expected_size = hdr["expected_size"] + (header_size - 128)
                if hdr["actual_size"] != expected_size:
                    print(f"    [FAIL] {vfs_entry} size {hdr['actual_size']} != {expected_size}")
                    all_passed = False

                stem = Path(vfs_rel_dds).stem
                tmp_dds = os.path.join(td, f"{stem}.dds")
                tmp_png = os.path.join(td, f"{stem}.png")
                with open(tmp_dds, "wb") as f:
                    f.write(dds_bytes)
                res = subprocess.run([texconv_path, "-ft", "png", "-y", "-o", td, tmp_dds], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, creationflags=_SUBPROCESS_FLAGS)
                if res.returncode != 0 or not os.path.isfile(tmp_png):
                    print(f"    [FAIL] texconv decode failed for {vfs_entry}")
                    all_passed = False
                    continue

                with Image.open(tmp_png) as im_dec:
                    arr = np.asarray(im_dec.convert("RGBA"))

                # Verify mip1 preserves RGB independently of alpha (catches alpha-premultiplied mip corruption)
                if hdr["mips"] >= 2:
                    import io as _io
                    import struct as _st
                    cw0, ch0 = target_w, target_h
                    mip0_sz = calc_dxt_mip_size(cw0, ch0, fourcc)
                    cw1, ch1 = max(1, cw0 // 2), max(1, ch0 // 2)
                    mip1_sz = calc_dxt_mip_size(cw1, ch1, fourcc)
                    m1_hdr = bytearray(dds_bytes[:header_size])
                    _st.pack_into("<I", m1_hdr, 12, ch1)
                    _st.pack_into("<I", m1_hdr, 16, cw1)
                    _st.pack_into("<I", m1_hdr, 20, mip1_sz)
                    _st.pack_into("<I", m1_hdr, 28, 1)
                    mip_start = header_size + mip0_sz
                    m1_arr = np.asarray(Image.open(_io.BytesIO(bytes(m1_hdr) + dds_bytes[mip_start : mip_start + mip1_sz])).convert("RGBA"))
                    for ch_i in range(4):
                        drift = abs(float(m1_arr[:, :, ch_i].mean()) - float(arr[:, :, ch_i].mean()))
                        if drift > 6.0:
                            print(f"    [FAIL] {stem} mip1 channel {'RGBA'[ch_i]} drifted from mip0 by {drift:.1f}")
                            all_passed = False

                for fp in (tmp_dds, tmp_png):
                    try:
                        os.remove(fp)
                    except OSError:
                        pass

                tex_type = presets.get(vfs_rel_dds)
                if tex_type == "CAMO_MASK":
                    active_chs = [0, 1, 2] if stem == "Bovington_camo" else [0, 1, 2, 3]
                    for ch_i in active_chs:
                        ch_arr = arr[:, :, ch_i]
                        if float(ch_arr.std()) <= 5.0 or int(ch_arr.max()) < 200:
                            print(f"    [FAIL] {stem} channel {'RGBA'[ch_i]} degraded (std={ch_arr.std():.1f}, max={ch_arr.max()})")
                            all_passed = False
                    if stem == "Bovington_camo" and int(arr[:, :, 3].min()) != 255:
                        print(f"    [FAIL] {stem} constant A channel altered (min={arr[:,:,3].min()})")
                        all_passed = False
                elif tex_type == "CAMO_RGB":
                    for ch_i in (0, 1, 2):
                        ch_arr = arr[:, :, ch_i]
                        if float(ch_arr.std()) <= 5.0 or int(ch_arr.max()) < 150:
                            print(f"    [FAIL] {stem} channel {'RGB'[ch_i]} degraded (std={ch_arr.std():.1f}, max={ch_arr.max()})")
                            all_passed = False
                    if int(arr[:, :, 3].max()) < 230:
                        print(f"    [FAIL] {stem} Alpha channel unexpectedly low (max={arr[:,:,3].max()})")
                        all_passed = False

                checked += 1

    print(f"    Verified {checked}/{len(specs)} camos in {CAMOS_WOTMOD}")
    return all_passed and checked == len(specs), checked


def check_texture_wotmods(
    mod_dir: str = DEFAULT_REPO_MODS_DIR,
    target_tank: Optional[str] = None,
    texconv_path: str = DEFAULT_TEXCONV,
    tank_specs: Optional[Dict[str, Dict[str, Any]]] = None,
    include_camos: bool = True,
    camo_specs: Optional[list[CamoTexture]] = None,
) -> bool:
    """
    3. check_texture_wotmods(mod_dir): verify tank and camo .wotmod(s)
    - ZIP_STORED
    - Split tank DDS: HD == 2 * SD dimensions, mipMapCount=1 on _hd.dds, full mip chain on .dds
    - Unsplit camo DDS: full mip chain down to 1x1, exact byte sizes, preserved RGBA channels
    """
    active_specs = tank_specs if tank_specs is not None else TANK_SPECS
    print(f"\n[CHECK 3/5] Validating Texture Mod(s) in {mod_dir}...")
    if target_tank == "camos":
        tanks_to_check = []
        check_camos = True
    elif target_tank and target_tank != "all":
        tanks_to_check = [target_tank]
        check_camos = False
    else:
        tanks_to_check = list(active_specs.keys())
        check_camos = include_camos

    all_passed = True
    total_pairs_checked = 0

    for t_key in tanks_to_check:
        spec = active_specs[t_key]
        wotmod_name = spec["wotmod"]
        wotmod_path = os.path.join(mod_dir, wotmod_name)
        nation = spec["nation"]
        vehicle_dir = spec["vehicle_dir"]
        textures = spec["textures"]

        if not os.path.isfile(wotmod_path):
            print(f"  [FAIL] Required texture mod file not found: {wotmod_path}")
            return False

        print(f"  -> Checking {wotmod_name} ({t_key}, {len(textures)} pairs)...")
        with zipfile.ZipFile(wotmod_path, "r") as zf:
            namelist = set(zf.namelist())
            for info in zf.infolist():
                if info.compress_type != zipfile.ZIP_STORED:
                    print(f"    [FAIL] {info.filename} is compressed (type={info.compress_type}), must be ZIP_STORED (0)")
                    return False

            for rel_base_no_ext, pkg_name, vanilla_w, vanilla_h, target_w, target_h, fourcc, tex_type in textures:
                hd_entry = f"res/vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}_hd.dds"
                sd_entry = f"res/vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}.dds"

                if hd_entry not in namelist or sd_entry not in namelist:
                    print(f"    [FAIL] Missing pair in {wotmod_name}: {hd_entry} or {sd_entry}")
                    all_passed = False
                    continue

                hd_hdr = parse_dds_header(zf.read(hd_entry))
                sd_hdr = parse_dds_header(zf.read(sd_entry))

                # Validate HD properties
                if hd_hdr["width"] != target_w or hd_hdr["height"] != target_h:
                    print(f"    [FAIL] HD dims {hd_hdr['width']}x{hd_hdr['height']} != expected {target_w}x{target_h}")
                    all_passed = False
                if hd_hdr["mips"] != 1:
                    print(f"    [FAIL] HD mips {hd_hdr['mips']} != 1 on {hd_entry}")
                    all_passed = False
                if hd_hdr["fourcc"] != fourcc:
                    print(f"    [FAIL] HD fourcc {hd_hdr['fourcc']} != {fourcc} on {hd_entry}")
                    all_passed = False
                if hd_hdr["actual_size"] != hd_hdr["expected_size"]:
                    print(f"    [FAIL] HD byte size mismatch on {hd_entry} ({hd_hdr['actual_size']} != {hd_hdr['expected_size']})")
                    all_passed = False

                # Validate SD properties
                exp_sd_w = max(1, target_w // 2)
                exp_sd_h = max(1, target_h // 2)
                exp_sd_mips = int(math.log2(max(target_w, target_h)))  # total_mips - 1
                if sd_hdr["width"] != exp_sd_w or sd_hdr["height"] != exp_sd_h:
                    print(f"    [FAIL] SD dims {sd_hdr['width']}x{sd_hdr['height']} != expected {exp_sd_w}x{exp_sd_h}")
                    all_passed = False
                if sd_hdr["mips"] != exp_sd_mips:
                    print(f"    [FAIL] SD mips {sd_hdr['mips']} != {exp_sd_mips} on {sd_entry}")
                    all_passed = False
                if sd_hdr["fourcc"] != fourcc:
                    print(f"    [FAIL] SD fourcc {sd_hdr['fourcc']} != {fourcc} on {sd_entry}")
                    all_passed = False
                if sd_hdr["actual_size"] != sd_hdr["expected_size"]:
                    print(f"    [FAIL] SD byte size mismatch on {sd_entry} ({sd_hdr['actual_size']} != {sd_hdr['expected_size']})")
                    all_passed = False

                # Validate HD == 2 * SD relationship
                if hd_hdr["width"] != 2 * sd_hdr["width"] or hd_hdr["height"] != 2 * sd_hdr["height"]:
                    print(f"    [FAIL] HD is not strictly 2 * SD for {rel_base_no_ext}")
                    all_passed = False

                total_pairs_checked += 1

            print(f"    [OK] Verified {len(textures)} pairs ({len(textures)*2} DDS entries) in {wotmod_name}")

    total_camos_checked = 0
    if check_camos:
        camos_ok, total_camos_checked = _check_camos_wotmod(mod_dir, texconv_path=texconv_path, camo_specs=camo_specs)
        if not camos_ok:
            all_passed = False

    if total_pairs_checked == 0 and total_camos_checked == 0:
        print("  [WARN] No texture mod files were checked!")
        return False

    return all_passed


def check_sync(
    mod_dir: str = DEFAULT_REPO_MODS_DIR,
    game_mod_dir: str = DEFAULT_CLIENT_MODS_DIR,
    target_tank: Optional[str] = None,
    no_sync_check: bool = False,
    tank_specs: Optional[Dict[str, Dict[str, Any]]] = None,
    include_camos: bool = True,
) -> bool:
    """
    4. check_sync(mod_dir, game_mod_dir):
    Verify SHA256 match for built .wotmods, assert none of LEGACY_WOTMODS remain in MOD/ or client mods,
    and check for cross-package VFS path collisions across all *.wotmod in game_mod_dir.
    """
    active_specs = tank_specs if tank_specs is not None else TANK_SPECS
    print(f"\n[CHECK 4/5] Verifying Sync & Legacy Cleanliness...")
    if no_sync_check:
        print("  [SKIP] Client SHA256 sync & VFS collision check skipped (--no-sync-check).")
        return True

    all_clean = True

    # Check that legacy wotmods do NOT exist in repo or client
    for legacy in LEGACY_WOTMODS:
        for d, label in [(mod_dir, "Repo"), (game_mod_dir, "Game Client")]:
            p = os.path.join(d, legacy)
            if os.path.isfile(p):
                print(f"  [FAIL] Legacy file still present in {label}: {p}")
                all_clean = False
            else:
                print(f"  [OK] Legacy file absent from {label}: {legacy}")

    wotmods_to_check = [STREAMING_WOTMOD]
    if target_tank == "camos":
        wotmods_to_check.append(CAMOS_WOTMOD)
    elif target_tank and target_tank != "all":
        wotmods_to_check.append(active_specs[target_tank]["wotmod"])
    else:
        wotmods_to_check.extend(active_specs[tk]["wotmod"] for tk in active_specs)
        if include_camos:
            wotmods_to_check.append(CAMOS_WOTMOD)

    for wotmod_name in wotmods_to_check:
        f_repo = os.path.join(mod_dir, wotmod_name)
        f_client = os.path.join(game_mod_dir, wotmod_name)
        if not os.path.isfile(f_repo):
            print(f"  [FAIL] {wotmod_name} missing from repo dir: {f_repo}")
            all_clean = False
        elif not os.path.isfile(f_client):
            print(f"  [FAIL] {wotmod_name} missing from game client dir: {f_client}")
            all_clean = False
        else:
            h_repo = sha256_file(f_repo)
            h_client = sha256_file(f_client)
            match = h_repo == h_client
            print(f"  {wotmod_name}: match={match} ({h_repo[:16]}...)")
            if not match:
                all_clean = False

    # Cross-package VFS collision check across all *.wotmod in game_mod_dir
    if os.path.isdir(game_mod_dir):
        vfs_owners: Dict[str, str] = {}
        conflicts: List[Tuple[str, str, str]] = []
        for wotmod_path in sorted(Path(game_mod_dir).glob("*.wotmod")):
            with zipfile.ZipFile(wotmod_path, "r") as zf:
                for info in zf.infolist():
                    if not info.filename.endswith("/") and info.filename.lower() != "meta.xml":
                        key = info.filename.lower()
                        if key in vfs_owners:
                            pair = {vfs_owners[key], wotmod_path.name}
                            if key == "res/system/data/texture_detail_levels.xml" and pair == {
                                STREAMING_WOTMOD,
                                "zz_eu_visual_optimizations.wotmod",
                            }:
                                print(
                                    f"  [INFO] Deliberate VFS overlap: {info.filename} in "
                                    f"{vfs_owners[key]} and {wotmod_path.name} (superset, loads last)"
                                )
                                vfs_owners[key] = wotmod_path.name
                            else:
                                conflicts.append((info.filename, vfs_owners[key], wotmod_path.name))
                        else:
                            vfs_owners[key] = wotmod_path.name
        if conflicts:
            for path, first, second in conflicts[:10]:
                print(f"  [FAIL] VFS collision: {path} in both {first} and {second}")
            all_clean = False
        else:
            print(f"  [OK] Zero VFS path collisions across all *.wotmod in {game_mod_dir}")
    else:
        print(f"  [FAIL] Client mods directory not found: {game_mod_dir}")
        all_clean = False

    return all_clean


def check_marks(
    mod_dir: str = DEFAULT_REPO_MODS_DIR,
    texconv_path: str = DEFAULT_TEXCONV,
    target_tank: Optional[str] = None,
    tank_specs: Optional[Dict[str, Dict[str, Any]]] = None,
) -> bool:
    """
    Optional check: inspects _AM_hd.dds (MIP0) and _AM.dds (MIP1) across all tank _AM texture pairs
    to confirm stamped green MIP0 ~(0,230,118) and yellow MIP1 ~(255,214,0) badge pixels exist.
    """
    active_specs = tank_specs if tank_specs is not None else TANK_SPECS
    if target_tank == "camos":
        print("\n[CHECK MARKS] Skipping MIP badge check for camos-only target.")
        return True
    print(f"\n[CHECK MARKS] Inspecting stamped MIP resolution badges across _AM textures in {mod_dir}...")
    if not os.path.isfile(texconv_path):
        print(f"  [FAIL] texconv.exe not found at: {texconv_path}")
        return False

    tanks_to_check = [target_tank] if target_tank and target_tank != "all" else list(active_specs.keys())
    all_passed = True
    total_am_checked = 0

    for t_key in tanks_to_check:
        spec = active_specs[t_key]
        wotmod_name = spec["wotmod"]
        wotmod_path = os.path.join(mod_dir, wotmod_name)
        nation = spec["nation"]
        vehicle_dir = spec["vehicle_dir"]
        textures = spec["textures"]

        if not os.path.isfile(wotmod_path):
            print(f"  [FAIL] Required texture mod file not found: {wotmod_path}")
            return False

        am_textures = [t for t in textures if t[7] == "AM"]
        print(f"  -> Inspecting {wotmod_name} ({t_key}, {len(am_textures)} _AM textures)...")

        with zipfile.ZipFile(wotmod_path, "r") as zf:
            namelist = set(zf.namelist())
            with tempfile.TemporaryDirectory() as td:
                for idx, (rel_base_no_ext, pkg_name, vanilla_w, vanilla_h, target_w, target_h, fourcc, tex_type) in enumerate(am_textures, start=1):
                    base_name = Path(rel_base_no_ext).name
                    hd_entry = f"res/vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}_hd.dds"
                    sd_entry = f"res/vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}.dds"

                    if hd_entry not in namelist or sd_entry not in namelist:
                        print(f"    [FAIL] Missing pair in {wotmod_name}: {hd_entry} or {sd_entry}")
                        all_passed = False
                        continue

                    # Extract DDS files to temp
                    hd_tmp = os.path.join(td, f"{base_name}_hd.dds")
                    sd_tmp = os.path.join(td, f"{base_name}.dds")
                    with open(hd_tmp, "wb") as f:
                        f.write(zf.read(hd_entry))
                    with open(sd_tmp, "wb") as f:
                        f.write(zf.read(sd_entry))

                    # Decompress via texconv to PNG
                    res_hd = subprocess.run([texconv_path, "-ft", "png", "-y", "-o", td, hd_tmp], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, creationflags=_SUBPROCESS_FLAGS)
                    res_sd = subprocess.run([texconv_path, "-ft", "png", "-y", "-o", td, sd_tmp], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, creationflags=_SUBPROCESS_FLAGS)

                    png_hd = os.path.join(td, f"{base_name}_hd.png")
                    png_sd = os.path.join(td, f"{base_name}.png")

                    if not os.path.isfile(png_hd) or not os.path.isfile(png_sd):
                        print(f"    [FAIL] texconv conversion failed for {base_name}: HD={os.path.isfile(png_hd)}, SD={os.path.isfile(png_sd)}")
                        all_passed = False
                        continue

                    # Check MIP0 green ~(0, 230, 118) in HD
                    with Image.open(png_hd) as im_hd:
                        arr_hd = np.array(im_hd.convert("RGB"))
                    diff_green = np.sqrt(
                        (arr_hd[:, :, 0].astype(float) - 0.0) ** 2
                        + (arr_hd[:, :, 1].astype(float) - 230.0) ** 2
                        + (arr_hd[:, :, 2].astype(float) - 118.0) ** 2
                    )
                    green_count = int(np.count_nonzero(diff_green < 35.0))

                    # Check MIP1 yellow ~(255, 214, 0) in SD top mip
                    with Image.open(png_sd) as im_sd:
                        arr_sd = np.array(im_sd.convert("RGB"))
                    diff_yellow = np.sqrt(
                        (arr_sd[:, :, 0].astype(float) - 255.0) ** 2
                        + (arr_sd[:, :, 1].astype(float) - 214.0) ** 2
                        + (arr_sd[:, :, 2].astype(float) - 0.0) ** 2
                    )
                    yellow_count = int(np.count_nonzero(diff_yellow < 35.0))

                    # Clean up temp files for this texture pair
                    for f_p in (hd_tmp, sd_tmp, png_hd, png_sd):
                        try:
                            os.remove(f_p)
                        except OSError:
                            pass

                    if green_count >= 50 and yellow_count >= 50:
                        print(f"    [{idx:02d}/{len(am_textures):02d}] [OK] {base_name}: MIP0 green={green_count} px, MIP1 yellow={yellow_count} px")
                        total_am_checked += 1
                    else:
                        print(f"    [{idx:02d}/{len(am_textures):02d}] [FAIL] {base_name}: MIP0 green={green_count} px (expected >=50), MIP1 yellow={yellow_count} px (expected >=50)")
                        all_passed = False

    expected_am_total = sum(
        sum(1 for t in active_specs[tk]["textures"] if t[7] == "AM")
        for tk in tanks_to_check
    )
    print(f"\n  [CHECK MARKS SUMMARY] Verified {total_am_checked} / {expected_am_total} _AM texture pairs with valid MIP0 & MIP1 badges.")
    if total_am_checked != expected_am_total:
        print(f"  [FAIL] Expected {expected_am_total} _AM pairs, but verified {total_am_checked}")
        return False

    return all_passed


def _vanilla_anm_has_cutout(
    pkg_zips: Dict[str, zipfile.ZipFile],
    game_dir: str,
    pkg_name: str,
    nation: str,
    vehicle_dir: str,
    rel_base_no_ext: str,
    texconv_path: str,
    work_dir: str,
    cache: Dict[str, bool],
) -> bool:
    """Checks vanilla _ANM_hd.dds (or _ANM.dds) Red channel from .pkg to determine if it carries a cutout mask."""
    cache_key = f"{nation}/{vehicle_dir}/{rel_base_no_ext}"
    if cache_key in cache:
        return cache[cache_key]

    pkg_path = os.path.join(game_dir, "res", "packages", pkg_name)
    if not os.path.isfile(pkg_path):
        cache[cache_key] = False
        return False

    if pkg_name not in pkg_zips:
        pkg_zips[pkg_name] = zipfile.ZipFile(pkg_path, "r")
    zf = pkg_zips[pkg_name]
    names = set(zf.namelist())
    candidates = [
        f"vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}_hd.dds",
        f"vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}.dds",
    ]
    entry = next((c for c in candidates if c in names), None)
    if entry is None:
        cache[cache_key] = False
        return False

    stem = Path(rel_base_no_ext).name
    tmp_dds = os.path.join(work_dir, f"van_{stem}.dds")
    tmp_png = os.path.join(work_dir, f"van_{stem}.png")
    with open(tmp_dds, "wb") as f:
        f.write(zf.read(entry))
    res = subprocess.run([texconv_path, "-ft", "png", "-y", "-o", work_dir, tmp_dds], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, creationflags=_SUBPROCESS_FLAGS)
    has_cutout = False
    if res.returncode == 0 and os.path.isfile(tmp_png):
        with Image.open(tmp_png) as im_van:
            van_arr = np.asarray(im_van.convert("RGBA"))
            has_cutout = int(van_arr[:, :, 0].max()) > 0
    for fp in (tmp_dds, tmp_png):
        try:
            os.remove(fp)
        except OSError:
            pass
    cache[cache_key] = has_cutout
    return has_cutout


def check_anm_channels(
    mod_dir: str = DEFAULT_REPO_MODS_DIR,
    texconv_path: str = DEFAULT_TEXCONV,
    target_tank: Optional[str] = None,
    tank_specs: Optional[Dict[str, Dict[str, Any]]] = None,
    game_dir: str = DEFAULT_GAME_DIR,
) -> bool:
    """
    5. check_anm_channels(mod_dir, texconv_path): decodes all _ANM _hd.dds textures
    to verify DXT5nm channel packing and dynamic vanilla-compared _ANM.r cutout mask preservation:
      - Vanilla _ANM textures with Red > 0 (cutout mask): decoded Red channel max >= 200.
      - Vanilla _ANM textures with Red == 0: decoded Red channel == 0 (R_min == 0 and R_max == 0).
      - All _ANM textures: Blue channel == 0 (B_max == 0) and unit-circle (X=Alpha, Y=Green) normals.
    """
    active_specs = tank_specs if tank_specs is not None else TANK_SPECS
    print(f"\n[CHECK 5/5] Validating _ANM Channels, Cutout Masks & Unit-Circle Normals in {mod_dir}...")
    if target_tank == "camos":
        print("  [OK] Skipping _ANM validation for camos-only target.")
        return True
    if not os.path.isfile(texconv_path):
        print(f"  [FAIL] texconv.exe not found at: {texconv_path}")
        return False

    tanks_to_check = [target_tank] if target_tank and target_tank != "all" else list(active_specs.keys())
    all_passed = True
    total_anm_checked = 0
    expected_anm_total = sum(
        sum(1 for t in active_specs[tk]["textures"] if t[7] == "ANM")
        for tk in tanks_to_check
    )
    pkg_zips: Dict[str, zipfile.ZipFile] = {}
    cutout_cache: Dict[str, bool] = {}

    try:
        for t_key in tanks_to_check:
            spec = active_specs[t_key]
            wotmod_name = spec["wotmod"]
            wotmod_path = os.path.join(mod_dir, wotmod_name)
            nation = spec["nation"]
            vehicle_dir = spec["vehicle_dir"]
            anm_textures = [t for t in spec["textures"] if t[7] == "ANM"]

            if not os.path.isfile(wotmod_path):
                print(f"  [FAIL] Required texture mod file not found: {wotmod_path}")
                return False

            print(f"  -> Inspecting {wotmod_name} ({t_key}, {len(anm_textures)} _ANM _hd.dds textures)...")

            with zipfile.ZipFile(wotmod_path, "r") as zf:
                namelist = set(zf.namelist())
                with tempfile.TemporaryDirectory() as td:
                    for idx, (rel_base_no_ext, pkg_name, _vw, _vh, _tw, _th, _fourcc, _ttype) in enumerate(anm_textures, start=1):
                        base_name = Path(rel_base_no_ext).name
                        hd_entry = f"res/vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}_hd.dds"

                        if hd_entry not in namelist:
                            print(f"    [FAIL] Missing HD entry in {wotmod_name}: {hd_entry}")
                            all_passed = False
                            continue

                        hd_tmp = os.path.join(td, f"{base_name}_hd.dds")
                        png_hd = os.path.join(td, f"{base_name}_hd.png")
                        with open(hd_tmp, "wb") as f:
                            f.write(zf.read(hd_entry))

                        res_hd = subprocess.run(
                            [texconv_path, "-ft", "png", "-y", "-o", td, hd_tmp],
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            text=True,
                            creationflags=_SUBPROCESS_FLAGS,
                        )
                        if res_hd.returncode != 0 or not os.path.isfile(png_hd):
                            print(f"    [FAIL] texconv conversion failed for {base_name}_hd.dds (exit {res_hd.returncode})")
                            all_passed = False
                            continue

                        with Image.open(png_hd) as im_hd:
                            arr = np.asarray(im_hd.convert("RGBA"))

                        for f_p in (hd_tmp, png_hd):
                            try:
                                os.remove(f_p)
                            except OSError:
                                pass

                        has_cutout = _vanilla_anm_has_cutout(
                            pkg_zips, game_dir, pkg_name, nation, vehicle_dir,
                            rel_base_no_ext, texconv_path, td, cutout_cache,
                        )

                        r_min = int(arr[:, :, 0].min())
                        r_max = int(arr[:, :, 0].max())
                        b_min = int(arr[:, :, 2].min())
                        b_max = int(arr[:, :, 2].max())

                        x = (arr[:, :, 3].astype(np.float32) / 255.0) * 2.0 - 1.0
                        y = (arr[:, :, 1].astype(np.float32) / 255.0) * 2.0 - 1.0
                        radius = np.sqrt(x * x + y * y)
                        p99 = float(np.percentile(radius, 99))
                        frac_gt_110 = float(np.mean(radius > 1.10))
                        rad_max = float(radius.max())
                        std_x = float(x.std())
                        std_y = float(y.std())

                        reasons: List[str] = []
                        if has_cutout:
                            if r_max < 200:
                                reasons.append(f"R_max={r_max} < 200 (_ANM.r cutout mask lost)")
                        else:
                            if r_min != 0 or r_max != 0:
                                reasons.append(f"R=[{r_min},{r_max}] != [0,0]")

                        if b_min != 0 or b_max != 0:
                            reasons.append(f"B=[{b_min},{b_max}] != [0,0]")

                        if p99 > 1.06 or frac_gt_110 > 0.005 or rad_max >= 1.30:
                            reasons.append(
                                f"non-unit normals (p99={p99:.4f}, >1.10={frac_gt_110*100:.3f}%, max={rad_max:.4f})"
                            )
                        if std_x <= 0.02 or std_y <= 0.02:
                            reasons.append(f"degenerate normal variance (std_x={std_x:.4f}, std_y={std_y:.4f})")

                        if reasons:
                            print(f"    [{idx:02d}/{len(anm_textures):02d}] [FAIL] {base_name}: {'; '.join(reasons)}")
                            all_passed = False
                        else:
                            mask_note = "cutout" if has_cutout else "zero"
                            print(
                                f"    [{idx:02d}/{len(anm_textures):02d}] [OK] {base_name}: "
                                f"R=[{r_min},{r_max}] ({mask_note}), B=[{b_min},{b_max}], "
                                f"p99={p99:.4f}, max={rad_max:.4f}"
                            )
                            total_anm_checked += 1
    finally:
        for zf in pkg_zips.values():
            try:
                zf.close()
            except Exception:
                pass

    print(f"\n  [ANM CHECK SUMMARY] Verified {total_anm_checked} / {expected_anm_total} _ANM _hd.dds textures.")
    if total_anm_checked != expected_anm_total:
        return False

    return all_passed


@lru_cache(maxsize=8)
def _last_precache_line(log_path: str, file_stamp: tuple[int, ...]) -> Optional[str]:
    last_match = None
    with open(log_path, "r", encoding="utf-8", errors="ignore") as stream:
        for line in stream:
            if "streamedtextureprecache" in line.lower():
                last_match = line.strip()
    return last_match


def _check_game_log_precache(game_dir: str) -> Dict[str, Any]:
    """Inspect the latest precache message, reusing the result for an unchanged log."""
    log_path = os.path.join(os.path.normcase(os.path.abspath(game_dir)), "game.log")
    try:
        st = os.stat(log_path)
        line = _last_precache_line(log_path, (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns))
    except OSError:
        line = None
    enabled_zero = None if line is None else any(
        token in line.lower() for token in ("enabled = 0", "enabled=0", "mode = off", "mode=off")
    )
    return {"enabled_zero": enabled_zero, "line": line}


def get_health_status(
    game_dir: str,
    out_dir: str,
    config: Dict[str, Any],
    prefs_path: str = DEFAULT_PREFS_FILE,
    cache_dir: str = DEFAULT_CACHE_DIR,
) -> Dict[str, Any]:
    """Returns structured health/sync status JSON for the Web GUI /api/status endpoint."""
    client_info = detect_client_paths(game_dir)
    mods_dir = client_info.get("mods_dir", "")
    version = client_info.get("version", "")
    valid_client = bool(client_info.get("valid", False))

    include_camos = bool(config.get("include_camos", True))
    tanks_cfg = config.get("tanks", [])

    def _inspect_wotmod(w_name: str) -> Dict[str, Any]:
        repo_path = os.path.join(out_dir, w_name)
        client_path = os.path.join(mods_dir, w_name) if mods_dir else ""
        repo_exists = os.path.isfile(repo_path)
        client_exists = bool(client_path and os.path.isfile(client_path))
        repo_size = os.path.getsize(repo_path) if repo_exists else 0
        client_size = os.path.getsize(client_path) if client_exists else 0
        repo_sha = sha256_file(repo_path) if repo_exists else None
        client_sha = sha256_file(client_path) if client_exists else None
        synced = bool(repo_exists and client_exists and repo_sha == client_sha)
        return {
            "name": w_name,
            "filename": w_name,
            "exists": repo_exists or client_exists,
            "repo_exists": repo_exists,
            "client_exists": client_exists,
            "size": repo_size or client_size,
            "repo_size": repo_size,
            "client_size": client_size,
            "synced": synced,
            "repo_sha256": repo_sha,
            "client_sha256": client_sha,
        }

    streaming_info = _inspect_wotmod(STREAMING_WOTMOD)
    camos_info = _inspect_wotmod(CAMOS_WOTMOD)
    tanks_status: Dict[str, Dict[str, Any]] = {}
    wotmods_list: List[Dict[str, Any]] = [streaming_info]

    managed_names = {STREAMING_WOTMOD, CAMOS_WOTMOD, *LEGACY_WOTMODS}
    enabled_checks: List[Dict[str, Any]] = [streaming_info]

    for t in tanks_cfg:
        w_name = t.get("wotmod") or f"{t['key']}_4k.wotmod"
        managed_names.add(w_name)
        info = _inspect_wotmod(w_name)
        tanks_status[t["key"]] = info
        if t.get("enabled", True):
            wotmods_list.append(info)
            enabled_checks.append(info)

    if include_camos:
        wotmods_list.append(camos_info)
        enabled_checks.append(camos_info)

    if all(w["synced"] for w in enabled_checks) and enabled_checks:
        sync_state = "synced"
    elif any(not w["repo_exists"] for w in enabled_checks):
        sync_state = "missing"
    else:
        sync_state = "outdated"

    prefs_ok, tq_val, prefs_detail = _read_preferences_tq(prefs_path)
    precache_info = _check_game_log_precache(game_dir)

    companion_mods: List[Dict[str, Any]] = []
    if mods_dir and os.path.isdir(mods_dir):
        for fname in sorted(os.listdir(mods_dir)):
            if not fname.lower().endswith(".wotmod") or fname in managed_names:
                continue
            fpath = os.path.join(mods_dir, fname)
            if not os.path.isfile(fpath):
                continue
            has_tdl = False
            try:
                with zipfile.ZipFile(fpath, "r") as zf:
                    has_tdl = "res/system/data/texture_detail_levels.xml" in zf.namelist()
            except (zipfile.BadZipFile, OSError):
                pass
            companion_mods.append({
                "name": fname,
                "has_texture_detail_levels": has_tdl,
                "note": "Auto-merged into zzz_tank_4k_streaming.wotmod (loads last)" if has_tdl else "",
            })

    file_count = 0
    total_bytes = 0
    if os.path.isdir(cache_dir):
        for entry in os.scandir(cache_dir):
            if entry.is_file() and entry.name.lower().endswith(".png"):
                file_count += 1
                total_bytes += entry.stat().st_size

    return {
        "client": {
            "valid": valid_client,
            "version": version,
            "mods_dir": mods_dir,
            "game_dir": game_dir,
            "source": client_info.get("source", ""),
        },
        "game_dir": game_dir,
        "game_dir_valid": valid_client,
        "version": version,
        "mods_dir": mods_dir,
        "sync_state": sync_state,
        "sync_status": sync_state,
        "wotmods": wotmods_list,
        "streaming_wotmod": streaming_info,
        "tanks": tanks_status,
        "camos": camos_info,
        "preferences": {"ok": prefs_ok, "texture_quality": tq_val, "detail": prefs_detail, "path": prefs_path},
        "texture_quality": tq_val,
        "game_log_precache": precache_info,
        "precache_ok": precache_info["enabled_zero"],
        "companion_mods": companion_mods,
        "cache_stats": {"file_count": file_count, "total_bytes": total_bytes},
    }


def run_full_verification(
    repo_dir: str,
    game_dir: str,
    config: Optional[Dict[str, Any]],
    profile: Optional[str] = None,
    check_marks_flag: bool = False,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    target_tank: str = "all",
    no_sync_check: bool = False,
    texconv_path: str = DEFAULT_TEXCONV,
    client_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Runs all verification checks and returns structured {"ok": bool, "checks": [...]}."""
    active_profile = profile or (config.get("profile") if config else None) or "enthusiast"
    include_camos = bool(config.get("include_camos", True)) if config else True
    active_specs = _resolve_tank_specs(config, game_dir, include_disabled=False)
    all_specs = _resolve_tank_specs(config, game_dir, include_disabled=True)
    specs_for_check = all_specs if (target_tank and target_tank not in ("all", "camos")) else active_specs

    client_info = detect_client_paths(game_dir)
    actual_client_dir = client_dir or client_info.get("mods_dir") or os.path.join(game_dir, "mods", detect_wot_version(game_dir))
    vram_cfg = VRAM_PROFILES[active_profile]

    total_steps = 6 if check_marks_flag else 5
    checks: List[Dict[str, Any]] = []

    def _step(idx: int, label: str) -> None:
        if progress_cb:
            progress_cb({"phase": "verify", "current": idx, "total": total_steps, "message": label})

    _step(1, "Checking preferences.xml")
    ok_prefs = check_preferences()
    checks.append({"name": "Preferences XML (TEXTURE_QUALITY=0)", "ok": ok_prefs, "detail": "TEXTURE_QUALITY activeOption == 0" if ok_prefs else "Set Texture Quality to Maximum (0)"})

    _step(2, f"Checking {STREAMING_WOTMOD}")
    ok_streaming = check_streaming_wotmod(repo_dir, profile=active_profile, tank_specs=active_specs)
    checks.append({
        "name": "Streaming WOTMOD",
        "ok": ok_streaming,
        "detail": f"ZIP_STORED, {active_profile} (nolimits={vram_cfg['nolimits']}, tanks={vram_cfg['textures_tanks']}, {len(active_specs)} tanks)",
    })

    _step(3, "Checking texture & camo .wotmods")
    ok_textures = check_texture_wotmods(repo_dir, target_tank=target_tank, texconv_path=texconv_path, tank_specs=specs_for_check, include_camos=include_camos)
    checks.append({"name": "Textures & Camos WOTMOD(s)", "ok": ok_textures, "detail": "ZIP_STORED, HD==2*SD, full-mip camos, exact byte sizes"})

    _step(4, "Checking client SHA256 sync & VFS collisions")
    ok_sync = check_sync(repo_dir, actual_client_dir, target_tank=target_tank, no_sync_check=no_sync_check, tank_specs=specs_for_check, include_camos=include_camos)
    checks.append({"name": "Game Client SHA256 Sync & Legacy Cleanup", "ok": ok_sync, "detail": f"Client dir: {actual_client_dir}"})

    _step(5, "Checking _ANM channels & cutout masks")
    ok_anm = check_anm_channels(repo_dir, texconv_path=texconv_path, target_tank=target_tank, tank_specs=specs_for_check, game_dir=game_dir)
    checks.append({"name": "ANM Channels & Cutout Masks", "ok": ok_anm, "detail": "Dynamic vanilla _ANM.r cutout match, B=0, unit-circle XY"})

    ok_marks = True
    if check_marks_flag:
        _step(6, "Checking stamped MIP badges")
        ok_marks = check_marks(repo_dir, texconv_path=texconv_path, target_tank=target_tank, tank_specs=specs_for_check)
        checks.append({"name": "Stamped MIP Badges", "ok": ok_marks, "detail": "MIP0 green, MIP1 yellow"})

    overall_ok = all(c["ok"] for c in checks)
    return {"ok": overall_ok, "checks": checks}


def main():
    parser = argparse.ArgumentParser(description="World of Tanks 4K Mod Suite Verification Tool")
    parser.add_argument("--repo-dir", default=DEFAULT_REPO_MODS_DIR, help="Repo MOD directory")
    parser.add_argument("--game-dir", default=None, help="World of Tanks root directory")
    parser.add_argument("--client-dir", default=None, help="Client mods directory (overrides --game-dir auto-detection)")
    parser.add_argument("--config", default=None, help=f"Path to config.json (default: {DEFAULT_CONFIG_PATH})")
    parser.add_argument(
        "--profile",
        choices=["enthusiast", "midrange"],
        default=None,
        help="VRAM streaming profile to validate against (default: from config or enthusiast)",
    )
    parser.add_argument("--no-sync-check", action="store_true", help="Skip client SHA256 sync and VFS collision check")
    parser.add_argument(
        "--tank",
        default="all",
        help="Specific tank key, 'camos', or 'all' to verify textures for (default: all)",
    )
    parser.add_argument("--check-marks", action="store_true", help="Inspect all tank _AM texture pairs for stamped MIP0 green and MIP1 yellow badges")
    parser.add_argument("--texconv", default=DEFAULT_TEXCONV, help="Path to texconv.exe")
    args = parser.parse_args()

    cfg_path = args.config or DEFAULT_CONFIG_PATH
    config = load_config(cfg_path) if (args.config or os.path.isfile(cfg_path)) else None
    game_dir = args.game_dir or (config.get("game_dir") if config else None) or DEFAULT_GAME_DIR
    profile = args.profile or (config.get("profile") if config else None) or "enthusiast"

    result = run_full_verification(
        repo_dir=args.repo_dir,
        game_dir=game_dir,
        config=config,
        profile=profile,
        check_marks_flag=args.check_marks,
        target_tank=args.tank,
        no_sync_check=args.no_sync_check,
        texconv_path=args.texconv,
        client_dir=args.client_dir,
    )

    print("\n" + "=" * 60)
    print(" VERIFICATION SUMMARY")
    print("=" * 60)
    for chk in result["checks"]:
        print(f"[{'PASS' if chk['ok'] else 'FAIL'}] {chk['name']} ({chk['detail']})")
    print("=" * 60)

    if result["ok"]:
        print("[SUCCESS] ALL VERIFICATIONS PASSED CLEANLY!\n")
        sys.exit(0)
    else:
        print("[FAIL] One or more verification checks failed!\n")
        sys.exit(1)


if __name__ == "__main__":
    main()
