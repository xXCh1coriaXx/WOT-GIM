#!/usr/bin/env python3
"""
build_mod.py - Unified builder for World of Tanks 4K Texture Mod suite (Cruiser IV, Felice, E 50 Ausf. M, and Camos).

Builds:
1. zzz_wotgim_streaming.wotmod (PackedSection binary XMLs for streaming & precache bypass across all 3 tanks).
2. wotgim_tank_cruiser_iv.wotmod, wotgim_tank_felice.wotmod, wotgim_tank_e50m.wotmod (4K textures, split into paired *_hd.dds and *.dds).
3. wotgim_camos.wotmod (4K/2K seamless unsplit camouflage textures with full mip chains).
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import io
import math
import re
import json
import shutil
import argparse
import hashlib
import tempfile
import threading
import time
from collections import deque
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Collection, Dict, List, Optional, Tuple, Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from hw_compute import (
    detect_cpu_topology,
    pin_current_thread_ecores,
    run_subprocess_ecore,
)
try:
    import ov_upscaler
except ImportError:
    ov_upscaler = None

_NCNN_LOCK = threading.Lock()

from wot_common import (
    STREAMING_WOTMOD,
    STREAMING_META_ID,
    CAMOS_WOTMOD,
    CAMOS_META_ID,
    LEGACY_WOTMODS,
    OWNED_META_ID_PREFIXES,
    TANK_SPECS,
    VRAM_PROFILES,
    BWNode,
    TYPE_SECTION,
    TYPE_STRING,
    TYPE_INT,
    TYPE_BOOL,
    bw_path_matches,
    calc_dxt_mip_size,
    build_dds_header,
    parse_dds_header,
    decode_packed_xml,
    encode_packed_xml,
    write_wotmod_stored,
    detect_wot_version,
    normalize_tank_wotmod,
    package_owner_error,
    read_wotmod_meta,
    tank_meta_id,
    tank_package_names,
    validate_wotmod_name,
    wotmod_meta_id,
)
from wot_lock import mutation_lock, remove_stale_build_temp_files
from wot_discovery import (
    DEFAULT_AM_MODEL,
    DEFAULT_ANM_MODEL,
    DEFAULT_CONFIG_PATH,
    DEFAULT_MASK_MODEL,
    CamoTexture,
    camo_source_signatures,
    detect_client_paths,
    get_tank_spec_dict,
    load_config,
    resolve_camo_specs,
)


class BuildCancelled(Exception):
    """Raised when a build or sync operation is cancelled via cancel_event."""


def _check_cancel(cancel_event: Optional[threading.Event]) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise BuildCancelled("Operation cancelled by user")


def _emit_progress(progress_cb: Optional[Callable[[Dict[str, Any]], None]], event: Dict[str, Any]) -> None:
    if progress_cb is not None:
        progress_cb(event)


def resolve_active_tank_specs(
    config: Optional[Dict[str, Any]],
    game_dir: str,
    include_disabled: bool = False,
) -> Dict[str, Dict[str, Any]]:
    """Resolves tank specs from config.json via wot_discovery, falling back to TANK_SPECS."""
    if config is None or "tanks" not in config or not isinstance(config["tanks"], list):
        return dict(TANK_SPECS)
    tank_package_names(config["tanks"])
    specs: Dict[str, Dict[str, Any]] = {}
    for entry in config["tanks"]:
        if not include_disabled and not entry.get("enabled", True):
            continue
        spec = get_tank_spec_dict(entry, game_dir, config=config)
        specs[spec["key"]] = spec
    return specs

from pathlib import Path

from wot_locate import default_game_dir

DEFAULT_GAME_DIR = default_game_dir()
_script_path = Path(__file__).resolve()
DEFAULT_MOD_REPO_DIR = str(
    _script_path.parents[2]
    if len(_script_path.parents) > 2
    and ((_script_path.parents[2] / "cache_upscaled").exists() or (_script_path.parents[2] / "textures" / "scripts").exists())
    else _script_path.parents[1]
)
from app_paths import CACHE_DIR as _DATA_CACHE_DIR, OUT_DIR as _DATA_OUT_DIR

DEFAULT_OUT_DIR = _DATA_OUT_DIR
DEFAULT_SRC_TEXTURES_DIR = os.path.join(DEFAULT_MOD_REPO_DIR, "src_textures")
DEFAULT_TEXCONV = os.path.join(DEFAULT_MOD_REPO_DIR, "tools", "texconv.exe")
DEFAULT_REALESRGAN = os.path.join(DEFAULT_MOD_REPO_DIR, "tools", "realesrgan", "realesrgan-ncnn-vulkan.exe")
DEFAULT_CACHE_DIR = _DATA_CACHE_DIR

MIP_MARKER_REGIONS: Dict[str, List[Tuple[float, float, float, float]]] = {
    "Cruiser_Mk_IV_hull_01_AM": [
        (0.36, 0.045, 0.58, 0.125),   # Hull engine deck / roof
        (0.42, 0.443, 0.58, 0.470),   # Left track fender
        (0.42, 0.503, 0.58, 0.530),   # Right track fender
    ],
    "Cruiser_Mk_IV_turret_01_AM": [
        (0.38, 0.305, 0.62, 0.355),   # Turret side plate A
        (0.38, 0.415, 0.62, 0.465),   # Turret side plate B
        (0.32, 0.055, 0.52, 0.115),   # Turret roof plate
    ],
    "Cruiser_Mk_IV_guns_AM": [
        (0.35, 0.450, 0.65, 0.550),   # Gun / mantlet area
    ],
}

DEFAULT_AM_MARKER_REGIONS: List[Tuple[float, float, float, float]] = [
    (0.08, 0.10, 0.34, 0.18),
    (0.37, 0.10, 0.63, 0.18),
    (0.66, 0.10, 0.92, 0.18),
    (0.08, 0.46, 0.34, 0.54),
    (0.37, 0.46, 0.63, 0.54),
    (0.66, 0.46, 0.92, 0.54),
    (0.22, 0.76, 0.48, 0.84),
    (0.52, 0.76, 0.78, 0.84),
]

CAMO_MARKER_REGIONS: List[Tuple[float, float, float, float]] = [
    (0.06, 0.10, 0.34, 0.18),
    (0.56, 0.34, 0.84, 0.42),
    (0.14, 0.60, 0.42, 0.68),
    (0.62, 0.82, 0.90, 0.90),
]

MIP_BADGE_STYLES = {
    0: {"bg": (0, 230, 118, 255), "fg": (0, 0, 0, 255), "border": (0, 0, 0, 255)},
    1: {"bg": (255, 214, 0, 255), "fg": (0, 0, 0, 255), "border": (0, 0, 0, 255)},
    2: {"bg": (255, 59, 48, 255), "fg": (255, 255, 255, 255), "border": (255, 255, 255, 255)},
    3: {"bg": (213, 0, 249, 255), "fg": (255, 255, 255, 255), "border": (255, 255, 255, 255)},
}

BADGE_RULES_TAG = "[badge-rules:2]"

# ==============================================================================
# Streaming WOTMOD Builder
# ==============================================================================

def build_streaming_wotmod(
    game_dir: str = DEFAULT_GAME_DIR,
    out_path: str = os.path.join(DEFAULT_OUT_DIR, STREAMING_WOTMOD),
    profile: str = "enthusiast",
    mods_dir: Optional[str] = None,
    tank_specs: Optional[Dict[str, Dict[str, Any]]] = None,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> str:
    """Builds zzz_wotgim_streaming.wotmod with PackedSection binary XMLs for active tanks.

    Packages res/system/data/texture_detail_levels.xml (auto-merged with any installed .wotmod
    such as zz_eu_visual_optimizations.wotmod), res/streaming_config.xml, and res/engine_config.xml.
    """
    import zipfile

    _check_cancel(cancel_event)
    if profile not in VRAM_PROFILES:
        raise ValueError(f"Unknown VRAM profile: {profile}. Expected one of {list(VRAM_PROFILES.keys())}")
    if mods_dir is None:
        mods_dir = os.path.join(game_dir, "mods", detect_wot_version(game_dir))
    active_specs = tank_specs if tank_specs is not None else TANK_SPECS
    vram = VRAM_PROFILES[profile]

    _emit_progress(progress_cb, {"phase": "streaming", "current": 0, "total": 4, "message": f"Building {STREAMING_WOTMOD} ({profile})"})
    print(f"\n[BUILD] Generating {out_path} (profile={profile}, tanks={len(active_specs)})...")

    # 1. streaming_config.xml
    orig_streaming = os.path.join(game_dir, "res", "streaming_config.xml")
    with open(orig_streaming, "rb") as f:
        s_node = decode_packed_xml(f.read())

    s_node.set_value("enabled", True, TYPE_BOOL)
    s_node.set_value("flatteningFactor", vram["flatteningFactor"], TYPE_INT)
    s_node.set_value("nolimits", vram["nolimits"], TYPE_INT)
    s_node.set_value("loadrate", vram["loadrate"], TYPE_INT)
    s_node.set_value("textures/content", vram["textures_content"], TYPE_INT)
    s_node.set_value("textures/buildingTiles", 0, TYPE_INT)
    s_node.set_value("textures/tanks", vram["textures_tanks"], TYPE_INT)
    s_node.set_value("geometry/static", 0, TYPE_INT)
    s_node.set_value("geometry/tanks", vram["geometry_tanks"], TYPE_INT)
    mem_limits = s_node.find("memory_limits")
    if mem_limits is not None:
        for mem_prof in mem_limits.children:
            mem_prof.children = [c for c in mem_prof.children if c.name != "minScale"]
    s_node.children = [c for c in s_node.children if c.name != "minScale"]
    packed_streaming = encode_packed_xml(s_node)

    # 2. engine_config.xml
    orig_engine = os.path.join(game_dir, "res", "engine_config.xml")
    with open(orig_engine, "rb") as f:
        e_node = decode_packed_xml(f.read())

    streaming_node = e_node.find("renderer/streaming")
    if streaming_node is not None and streaming_node.children:
        for child in streaming_node.children:
            child.val_type = TYPE_INT
            child.value = 1
    else:
        for tier in ("MAX", "HIGH", "MEDIUM", "LOW", "MIN"):
            e_node.set_value(f"renderer/streaming/{tier}", 1, TYPE_INT)

    e_node.set_value("renderer/StreamedTexturePrecache/Mode", "OFF", TYPE_STRING)
    e_node.set_value("renderer/maxDetailDistance", 150, TYPE_INT)
    packed_engine = encode_packed_xml(e_node)

    # 3. texture_detail_levels.xml (auto-merge from installed mods or fallback to misc.pkg)
    _check_cancel(cancel_event)
    _emit_progress(progress_cb, {"phase": "streaming", "current": 2, "total": 4, "message": "Merging texture_detail_levels.xml"})
    tdl_node: Optional[BWNode] = None
    if mods_dir and os.path.isdir(mods_dir):
        own_packages = {
            STREAMING_WOTMOD,
            CAMOS_WOTMOD,
            *LEGACY_WOTMODS,
            *(spec["wotmod"] for spec in TANK_SPECS.values()),
            *(spec["wotmod"] for spec in active_specs.values()),
        }
        tdl_candidates: List[Tuple[str, bytes]] = []
        for fname in sorted(os.listdir(mods_dir)):
            if not fname.lower().endswith(".wotmod") or fname in own_packages:
                continue
            fpath = os.path.join(mods_dir, fname)
            if not os.path.isfile(fpath):
                continue
            try:
                with zipfile.ZipFile(fpath, "r") as zf_mod:
                    if "res/system/data/texture_detail_levels.xml" in zf_mod.namelist():
                        tdl_candidates.append((fname, zf_mod.read("res/system/data/texture_detail_levels.xml")))
            except (zipfile.BadZipFile, OSError):
                continue

        if len(tdl_candidates) == 1:
            base_name_mod, raw_tdl = tdl_candidates[0]
            tdl_node = decode_packed_xml(raw_tdl)
            print(f"  [XML] Using base texture_detail_levels from {base_name_mod}")
        elif len(tdl_candidates) > 1:
            base_name_mod, raw_tdl = tdl_candidates[-1]
            tdl_node = decode_packed_xml(raw_tdl)
            found_names = ", ".join(name for name, _ in tdl_candidates)
            print(f"  [WARN] Multiple base texture_detail_levels.xml found ({found_names}); using {base_name_mod}")

    if tdl_node is None:
        misc_pkg = os.path.join(game_dir, "res", "packages", "misc.pkg")
        with zipfile.ZipFile(misc_pkg, "r") as zf_misc:
            tdl_node = decode_packed_xml(zf_misc.read("system/data/texture_detail_levels.xml"))

    def make_rule(pattern: str, allow_split: bool, lod_mode: int, category: Optional[str] = None, priority: Optional[int] = None) -> BWNode:
        rule = BWNode("rule", TYPE_SECTION)
        rule.children.append(BWNode("allowSplit", TYPE_BOOL, allow_split))
        if category is not None:
            rule.children.append(BWNode("category", TYPE_STRING, category))
        rule.children.append(BWNode("lodMode", TYPE_INT, lod_mode))
        if priority is not None:
            rule.children.append(BWNode("streamingPriority", TYPE_INT, priority))
        rule.children.append(BWNode("pattern", TYPE_STRING, pattern))
        return rule

    v_dir = next((c for c in tdl_node.children if c.name == "directory" and bw_path_matches(c, "vehicles")), None)
    if not v_dir:
        raise RuntimeError("Could not find <directory><path>vehicles in texture_detail_levels.xml")

    # For every active tank: find or create nation directory, then add tank rules
    for tank_key, spec in active_specs.items():
        _check_cancel(cancel_event)
        nation = spec["nation"]
        vdir = spec["vehicle_dir"]

        nation_node = next((c for c in v_dir.children if c.name == "directory" and bw_path_matches(c, nation)), None)
        if not nation_node:
            nation_node = BWNode("directory", TYPE_SECTION)
            nation_node.children.append(BWNode("path", TYPE_STRING, nation))
            v_dir.children.append(nation_node)
            print(f"  [XML] Created missing nation directory <path>{nation}</path> under vehicles")

        # Remove any existing directory matching vehicle_dir under nation
        nation_node.children = [c for c in nation_node.children if not (c.name == "directory" and bw_path_matches(c, vdir))]

        # Add vehicle directory with streaming catch-all .* FIRST, followed by non-split exclusions
        tank_node = BWNode("directory", TYPE_SECTION)
        tank_node.children.append(BWNode("path", TYPE_STRING, vdir))
        tank_node.children.append(make_rule(".*", allow_split=True, lod_mode=0, category="tanks", priority=100))
        tank_node.children.append(make_rule(r".*_HangarShadowMap\.dds$", allow_split=False, lod_mode=0))
        tank_node.children.append(make_rule(r".*_ID\.dds$", allow_split=False, lod_mode=0))
        tank_node.children.append(make_rule(r".*_T2DA\.dds$", allow_split=False, lod_mode=0))
        nation_node.children.append(tank_node)
        print(f"  [XML] Registered streaming rules for {nation}/{vdir}")

    packed_tdl = encode_packed_xml(tdl_node)

    # 4. Package into .wotmod
    _check_cancel(cancel_event)
    _emit_progress(progress_cb, {"phase": "streaming", "current": 3, "total": 4, "message": f"Writing {STREAMING_WOTMOD}"})
    entries = {
        "res/system/data/texture_detail_levels.xml": packed_tdl,
        "res/streaming_config.xml": packed_streaming,
        "res/engine_config.xml": packed_engine,
    }
    tank_names = ", ".join(spec.get("display_name", spec["vehicle_dir"]) for spec in active_specs.values())
    folder = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(folder, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as work_dir:
        staged = os.path.join(work_dir, STREAMING_WOTMOD)
        sz = write_wotmod_stored(staged, entries, meta={
            "id": STREAMING_META_ID,
            "version": "1.2.0",
            "name": "Tank 4K Streaming Config",
            "description": f"4K texture streaming and detail-level rules for {tank_names or 'configured tanks'}.",
        })
        _check_cancel(cancel_event)
        replace_owned_package(staged, out_path, STREAMING_META_ID)
    _emit_progress(progress_cb, {"phase": "streaming", "current": 4, "total": 4, "message": f"Built {STREAMING_WOTMOD}"})
    print(f"[OK] Wrote {out_path} ({sz} bytes, ZIP_STORED)")
    return out_path

# ==============================================================================
# Texture Processing Helpers & Real-ESRGAN
# ==============================================================================

def _find_bold_font(size: int) -> ImageFont.ImageFont:
    for path in [r"C:\Windows\Fonts\arialbd.ttf", r"C:\Windows\Fonts\segoeuib.ttf", "arialbd.ttf"]:
        try:
            return ImageFont.truetype(path, size=max(8, size))
        except OSError:
            continue
    return ImageFont.load_default()


def _format_dim_token(edge: int) -> str:
    return f"{edge // 1024}K" if edge >= 1024 and edge % 1024 == 0 else str(edge)


def _compute_mip_badge_tag(size: Tuple[int, int], mip_level: int) -> str:
    """Computes size-correct badge label (e.g. '4K MIP0', '4Kx2K MIP0', '512 MIP3')."""
    w, h = size
    if w == h:
        return f"{_format_dim_token(w)} MIP{mip_level}"
    return f"{_format_dim_token(w)}x{_format_dim_token(h)} MIP{mip_level}"


def stamp_mip_badges(im: Image.Image, tex_name: str, mip_level: int, *, label: str = "") -> Image.Image:
    """Stamps color-coded resolution badges onto exterior flat plates."""
    if mip_level not in MIP_BADGE_STYLES:
        return im
    style = MIP_BADGE_STYLES[mip_level]
    regions = MIP_MARKER_REGIONS.get(tex_name, DEFAULT_AM_MARKER_REGIONS)
    if not regions:
        return im

    out = im.copy()
    draw = ImageDraw.Draw(out)
    w, h = out.size
    tag = _compute_mip_badge_tag(out.size, mip_level)
    if label:
        tag = f"{label} {tag}"

    for x0n, y0n, x1n, y1n in regions:
        x0 = max(0, min(w - 1, int(round(x0n * w))))
        y0 = max(0, min(h - 1, int(round(y0n * h))))
        x1 = min(w, max(x0 + 4, int(round(x1n * w))))
        y1 = min(h, max(y0 + 4, int(round(y1n * h))))
        bw, bh = x1 - x0, y1 - y0
        if bw < 4 or bh < 4:
            continue
        border_w = max(2, min(bw, bh) // 16)

        draw.rectangle([x0, y0, x1 - 1, y1 - 1], fill=style["bg"], outline=style["border"], width=border_w)

        font_size = max(8, int(bh * 0.55))
        font = _find_bold_font(font_size)
        bbox = draw.textbbox((0, 0), tag, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        while (tw > bw * 0.86 or th > bh * 0.72) and font_size > 8:
            font_size = max(8, int(font_size * 0.82))
            font = _find_bold_font(font_size)
            bbox = draw.textbbox((0, 0), tag, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]

        tx = x0 + (bw - tw) // 2 - bbox[0]
        ty = y0 + (bh - th) // 2 - bbox[1]
        draw.text((tx, ty), tag, fill=style["fg"], font=font)

    return out


def stamp_camo_mip_badges(im: Image.Image, tex_type: str, mip_level: int) -> Image.Image:
    """Blends camo-harmonized stencil MIP badges into CAMO_RGB or CAMO_MASK textures."""
    if mip_level not in MIP_BADGE_STYLES:
        return im

    arr = np.array(im.convert("RGBA"), dtype=np.float32, copy=True)
    h, w = arr.shape[:2]
    tag = _compute_mip_badge_tag((w, h), mip_level)

    active: List[int] = []
    if tex_type == "CAMO_MASK":
        active = [c for c in range(4) if float(arr[:, :, c].max() - arr[:, :, c].min()) > 1.0]
        if len(active) < 2:
            active = [0, 1, 2]

    for x0n, y0n, x1n, y1n in CAMO_MARKER_REGIONS:
        x0 = max(0, min(w - 1, int(round(x0n * w))))
        y0 = max(0, min(h - 1, int(round(y0n * h))))
        x1 = min(w, max(x0 + 4, int(round(x1n * w))))
        y1 = min(h, max(y0 + 4, int(round(y1n * h))))
        bw, bh = x1 - x0, y1 - y0
        if bw < 4 or bh < 4:
            continue
        border_w = max(1, min(bw, bh) // 18)

        box_im = Image.new("L", (bw, bh), 0)
        ImageDraw.Draw(box_im).rectangle([0, 0, bw - 1, bh - 1], fill=255)
        border_im = Image.new("L", (bw, bh), 0)
        ImageDraw.Draw(border_im).rectangle([0, 0, bw - 1, bh - 1], outline=255, width=border_w)

        text_im = Image.new("L", (bw, bh), 0)
        tdraw = ImageDraw.Draw(text_im)
        font_size = max(8, int(bh * 0.55))
        font = _find_bold_font(font_size)
        bbox = tdraw.textbbox((0, 0), tag, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        while (tw > bw * 0.86 or th > bh * 0.72) and font_size > 8:
            font_size = max(8, int(font_size * 0.82))
            font = _find_bold_font(font_size)
            bbox = tdraw.textbbox((0, 0), tag, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        tx = (bw - tw) // 2 - bbox[0]
        ty = (bh - th) // 2 - bbox[1]
        tdraw.text((tx, ty), tag, fill=255, font=font)

        box_m = (np.asarray(box_im, dtype=np.float32) / 255.0)[:, :, None]
        border_m = (np.asarray(border_im, dtype=np.float32) / 255.0)[:, :, None]
        text_m = (np.asarray(text_im, dtype=np.float32) / 255.0)[:, :, None]

        if tex_type == "CAMO_MASK":
            patch = arr[y0:y1, x0:x1, :]
            dom_ch = max(active, key=lambda c: float(patch[:, :, c].mean()))
            others = [c for c in active if c != dom_ch]
            contrast_ch = others[mip_level % len(others)]

            bg_target = patch.mean(axis=(0, 1)).copy()
            for c in active:
                bg_target[c] = 210.0 if c == dom_ch else 30.0
            fg_target = patch.mean(axis=(0, 1)).copy()
            for c in active:
                fg_target[c] = 240.0 if c == contrast_ch else 15.0

            for c in active:
                p_ch = patch[:, :, c:c + 1]
                p_ch = p_ch * (1.0 - 0.35 * box_m) + bg_target[c] * (0.35 * box_m)
                p_ch = p_ch * (1.0 - 0.65 * border_m) + fg_target[c] * (0.65 * border_m)
                p_ch = p_ch * (1.0 - 0.82 * text_m) + fg_target[c] * (0.82 * text_m)
                patch[:, :, c:c + 1] = p_ch
            arr[y0:y1, x0:x1, :] = patch
        else:
            patch = arr[y0:y1, x0:x1, :3]
            mean_rgb = patch.mean(axis=(0, 1))
            p15 = np.percentile(patch, 15, axis=(0, 1))
            p85 = np.percentile(patch, 85, axis=(0, 1))
            luma = float(0.299 * mean_rgb[0] + 0.587 * mean_rgb[1] + 0.114 * mean_rgb[2])
            mip_accent = np.array(MIP_BADGE_STYLES[mip_level]["bg"][:3], dtype=np.float32)
            camo_tint = 0.72 * mean_rgb + 0.28 * mip_accent

            if luma >= 120.0:
                bg_col = 0.75 * p15 + 0.25 * camo_tint
                fg_col = 0.80 * np.maximum(p85, 215.0) + 0.20 * camo_tint
            else:
                bg_col = 0.75 * np.minimum(p15, 45.0) + 0.25 * camo_tint
                fg_col = 0.78 * np.maximum(p85, 195.0) + 0.22 * camo_tint
            border_col = 0.55 * fg_col + 0.45 * camo_tint

            patch = patch * (1.0 - 0.38 * box_m) + bg_col * (0.38 * box_m)
            patch = patch * (1.0 - 0.62 * border_m) + border_col * (0.62 * border_m)
            patch = patch * (1.0 - 0.84 * text_m) + fg_col * (0.84 * text_m)
            arr[y0:y1, x0:x1, :3] = patch

    return Image.fromarray(np.clip(np.round(arr), 0, 255).astype(np.uint8), "RGBA")


def _normalize_dxt5nm(im: Image.Image) -> Image.Image:
    """Clamps WoT DXT5nm normal vectors (X in Alpha, Y in Green) to unit circle, preserving Red cutout mask."""
    arr = np.array(im.convert("RGBA"), dtype=np.uint8, copy=True)
    x = (arr[:, :, 3].astype(np.float32) / 255.0) * 2.0 - 1.0
    y = (arr[:, :, 1].astype(np.float32) / 255.0) * 2.0 - 1.0
    len_sq = x * x + y * y
    mask = len_sq > 1.0
    if np.any(mask):
        scale = 1.0 / np.sqrt(len_sq[mask])
        x[mask] *= scale
        y[mask] *= scale
        arr[:, :, 3] = np.clip(np.round((x + 1.0) * 127.5), 0, 255).astype(np.uint8)
        arr[:, :, 1] = np.clip(np.round((y + 1.0) * 127.5), 0, 255).astype(np.uint8)
    arr[:, :, 2] = 0
    return Image.fromarray(arr, "RGBA")


def _resize_rgba_unpremultiplied(im: Image.Image, size: Tuple[int, int]) -> Image.Image:
    """Resizes RGB and Alpha channels independently so Alpha=0 does not zero out RGB channels."""
    rgba = im.convert("RGBA")
    if rgba.size == size:
        return rgba
    rgb = rgba.convert("RGB").resize(size, Image.Resampling.LANCZOS)
    alpha = rgba.getchannel("A").resize(size, Image.Resampling.LANCZOS)
    return Image.merge("RGBA", (*rgb.split(), alpha))


def _has_realesrgan_model(esr_path: str, model_name: str) -> bool:
    """Returns True if the NCNN .bin (and .param) model files exist beside realesrgan-ncnn-vulkan.exe."""
    if not esr_path:
        return False
    models_dir = os.path.join(os.path.dirname(esr_path), "models")
    return (
        os.path.isfile(os.path.join(models_dir, f"{model_name}.bin"))
        and os.path.isfile(os.path.join(models_dir, f"{model_name}.param"))
    )


def _has_ai_model(esr_path: str, model_name: str, use_npu: bool = True) -> bool:
    """Returns True if model_name is available via OpenVINO or NCNN."""
    if ov_upscaler is not None:
        try:
            if ov_upscaler.has_openvino_model(model_name):
                return True
        except Exception:
            pass
    return _has_realesrgan_model(esr_path, model_name)


def _run_realesrgan_rgb(
    rgb_im: Image.Image,
    esr_path: str,
    model: str,
    scale: str,
    tile_size: int = 256,
    work_dir: Optional[str] = None,
    tag: str = "img",
    gpu_id: int = 0,
    e_cores_only: bool = True,
) -> Image.Image:
    """Runs realesrgan-ncnn-vulkan.exe on an RGB image with explicit GPU ID and tile-size fallback."""
    owned_tmp: Optional[tempfile.TemporaryDirectory] = None
    if work_dir is None:
        os.makedirs(DEFAULT_CACHE_DIR, exist_ok=True)
        owned_tmp = tempfile.TemporaryDirectory(dir=DEFAULT_CACHE_DIR)
        actual_work_dir = owned_tmp.name
    else:
        actual_work_dir = work_dir

    in_arr = np.asarray(rgb_im.convert("RGB"))
    in_is_nonflat = bool(np.any(in_arr != in_arr[0, 0]))
    in_png = os.path.join(actual_work_dir, f"{tag}_in.png")
    out_png = os.path.join(actual_work_dir, f"{tag}_out.png")
    rgb_im.save(in_png, format="PNG", compress_level=1)

    tile_candidates = [tile_size]
    for fallback_tile in (128, 64):
        if tile_size == 0 or (fallback_tile < tile_size and fallback_tile not in tile_candidates):
            tile_candidates.append(fallback_tile)

    def _run_once(t_sz: int) -> Image.Image:
        if os.path.isfile(out_png):
            try:
                os.remove(out_png)
            except OSError:
                pass
        cmd = [
            esr_path,
            "-i", in_png,
            "-o", out_png,
            "-n", model,
            "-s", str(scale),
            "-t", str(t_sz),
            "-g", str(gpu_id),
            "-j", "4:4:4",
            "-f", "png",
        ]
        res = run_subprocess_ecore(
            cmd,
            cwd=os.path.dirname(esr_path),
            e_cores_only=e_cores_only,
            text=True,
        )
        if res.returncode != 0 or not os.path.isfile(out_png):
            raise RuntimeError(
                f"Real-ESRGAN failed on {tag} (model={model}, tile={t_sz}, gpu={gpu_id}, exit {res.returncode}): "
                f"{res.stderr}\n{res.stdout}"
            )
        with Image.open(out_png) as f:
            out_im = f.convert("RGB")
        out_arr = np.asarray(out_im)
        if in_is_nonflat and bool(np.all(out_arr == out_arr[0, 0])):
            raise RuntimeError("Real-ESRGAN produced flat degenerate output (Intel Vulkan FP16 overflow)")
        return out_im

    last_err: Optional[RuntimeError] = None
    try:
        for idx, t_sz in enumerate(tile_candidates):
            try:
                return _run_once(t_sz)
            except RuntimeError as err:
                last_err = err
                if idx + 1 < len(tile_candidates):
                    print(f"      [WARN] Real-ESRGAN tile={t_sz} failed on {tag}; retrying with tile={tile_candidates[idx + 1]}...")
        assert last_err is not None
        raise last_err
    finally:
        for p in (in_png, out_png):
            if os.path.isfile(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
        if owned_tmp is not None:
            owned_tmp.cleanup()


def _run_realesrgan_rgb_tileable(
    rgb_im: Image.Image,
    esr_path: str,
    model: str,
    scale: str = "4",
    pad_px: int = 16,
    tile_size: int = 256,
    work_dir: Optional[str] = None,
    tag: str = "img",
    gpu_id: int = 0,
    e_cores_only: bool = True,
) -> Image.Image:
    """Wrap-pads an RGB tile texture before Real-ESRGAN upscaling and crops margins for seamless UV tiling."""
    if pad_px <= 0:
        return _run_realesrgan_rgb(
            rgb_im, esr_path, model, scale, tile_size, work_dir, tag, gpu_id=gpu_id, e_cores_only=e_cores_only
        )
    arr = np.asarray(rgb_im.convert("RGB"))
    padded_arr = np.pad(arr, ((pad_px, pad_px), (pad_px, pad_px), (0, 0)), mode="wrap")
    padded_im = Image.fromarray(padded_arr, "RGB")
    up_padded = _run_realesrgan_rgb(
        padded_im, esr_path, model, scale, tile_size, work_dir, tag, gpu_id=gpu_id, e_cores_only=e_cores_only
    )
    crop_px = pad_px * int(scale)
    return up_padded.crop((crop_px, crop_px, up_padded.width - crop_px, up_padded.height - crop_px))


def _has_openvino_gpu() -> bool:
    """True when OpenVINO drives a GPU (Intel iGPU/Arc or AMD dGPU), so NCNN is not needed for it."""
    if ov_upscaler is None:
        return False
    try:
        return any(d.startswith("GPU") for d in ov_upscaler.discover_accelerators(include_cpu=False))
    except Exception:
        return False


def _has_non_intel_openvino_gpu() -> bool:
    """True when OpenVINO's GPU is non-Intel (e.g. AMD OpenCL where Vulkan NCNN FP16 is faster on heavy models)."""
    if ov_upscaler is None:
        return False
    try:
        return bool(ov_upscaler.has_non_intel_openvino_gpu())
    except Exception:
        return False


def _has_openvino_npu() -> bool:
    """True when OpenVINO exposes an Intel NPU device."""
    if ov_upscaler is None:
        return False
    try:
        return bool(ov_upscaler.has_openvino_npu())
    except Exception:
        return False


def effective_texture_compute_mode(compute_mode: str, use_npu: bool) -> str:
    mode = "+".join(part.strip().lower() for part in (compute_mode or "auto").split("+") if part.strip()) or "auto"
    if use_npu:
        return mode
    if mode == "auto":
        return "auto-no-npu"
    return "+".join(part for part in mode.split("+") if part != "npu") or "gpu"


def _should_use_openvino(model: str, esr_path: str, use_npu: bool, compute_mode: str) -> bool:
    """Decides whether to route AI upscaling to OpenVINO vs Vulkan NCNN."""
    if ov_upscaler is None or not ov_upscaler.has_openvino_model(model):
        return False
    mode = (compute_mode or "auto").strip().lower()
    if not use_npu and mode == "npu":
        return False
    if mode in ("cpu", "npu", "npu+cpu", "cpu+npu"):
        return True
    if mode in ("gpu", "auto-no-npu") and not _has_openvino_gpu():
        if esr_path and os.path.isfile(esr_path) and _has_realesrgan_model(esr_path, model):
            return False
    if ov_upscaler.has_hardware_accelerator():
        return True
    if esr_path and os.path.isfile(esr_path) and _has_realesrgan_model(esr_path, model):
        return False
    return True


def _run_ncnn_locked(
    rgb_im: Image.Image,
    esr_path: str,
    model: str,
    *,
    scale: str,
    pad_px: int,
    tile_size: int,
    work_dir: Optional[str],
    tag: str,
    gpu_id: int,
    e_cores_only: bool,
) -> Image.Image:
    if wrap := (pad_px > 0):
        return _run_realesrgan_rgb_tileable(
            rgb_im,
            esr_path,
            model,
            scale=scale,
            pad_px=pad_px,
            tile_size=tile_size,
            work_dir=work_dir,
            tag=tag,
            gpu_id=gpu_id,
            e_cores_only=e_cores_only,
        )
    return _run_realesrgan_rgb(
        rgb_im,
        esr_path,
        model,
        scale=scale,
        tile_size=tile_size,
        work_dir=work_dir,
        tag=tag,
        gpu_id=gpu_id,
        e_cores_only=e_cores_only,
    )


# Per-tile context for OpenVINO tiles. 16 px is below the receptive field of SPAN/Compact
# models and can leave faint grid seams every tile step; 24 px costs ~16% more tiles.
OV_TILE_PAD = 24

_OV_INFLIGHT_LOCK = threading.Lock()
_OV_INFLIGHT = 0


def _upscale_rgb(
    rgb_im: Image.Image,
    esr_path: str,
    model: str,
    scale: str = "4",
    tile_size: int = 256,
    work_dir: Optional[str] = None,
    tag: str = "img",
    gpu_id: int = 0,
    wrap: bool = False,
    pad_px: int = 16,
    e_cores_only: bool = True,
    use_npu: bool = True,
    compute_mode: str = "auto",
    cancel_event: Optional[threading.Event] = None,
) -> Image.Image:
    """Routes RGB AI upscaling across Intel NPU (OpenVINO) and dGPU (Vulkan NCNN) in parallel."""
    global _OV_INFLIGHT
    _check_cancel(cancel_event)
    compute_mode = effective_texture_compute_mode(compute_mode, use_npu)
    mode = compute_mode
    use_ov = _should_use_openvino(model, esr_path, use_npu, compute_mode)
    has_ncnn = bool(esr_path and os.path.isfile(esr_path) and _has_realesrgan_model(esr_path, model))
    if not use_ov and mode in ("cpu", "npu", "npu+cpu", "cpu+npu"):
        raise RuntimeError(f"Model {model} is unavailable for compute mode {mode}")

    # Heavy normal-map RRDB models run ~2x faster on AMD dGPU via Vulkan NCNN FP16 than AMD OpenCL FP32;
    # when NPU is also active, overflow concurrent textures onto NPU/CPU while Vulkan owns the dGPU.
    if model.startswith("4x-Normal") and has_ncnn and _has_non_intel_openvino_gpu():
        has_npu = _has_openvino_npu()
        multi_modes = ("auto", "gpu+npu", "npu+gpu", "gpu+npu+cpu", "cpu+gpu+npu")
        if mode in ("gpu", "auto-no-npu") or (mode in multi_modes and not has_npu):
            with _NCNN_LOCK:
                return _run_ncnn_locked(
                    rgb_im,
                    esr_path,
                    model,
                    scale=scale,
                    pad_px=(pad_px if wrap else 0),
                    tile_size=tile_size,
                    work_dir=work_dir,
                    tag=tag,
                    gpu_id=gpu_id,
                    e_cores_only=e_cores_only,
                )
        if mode in multi_modes and has_npu:
            if _NCNN_LOCK.acquire(blocking=False):
                try:
                    return _run_ncnn_locked(
                        rgb_im,
                        esr_path,
                        model,
                        scale=scale,
                        pad_px=(pad_px if wrap else 0),
                        tile_size=tile_size,
                        work_dir=work_dir,
                        tag=tag,
                        gpu_id=gpu_id,
                        e_cores_only=e_cores_only,
                    )
                finally:
                    _NCNN_LOCK.release()
            ov_mode = "npu+cpu" if "cpu" in mode else "npu"
            with _OV_INFLIGHT_LOCK:
                _OV_INFLIGHT += 1
            try:
                return ov_upscaler.upscale_rgb_openvino(
                    rgb_im,
                    model_name=model,
                    compute_mode=ov_mode,
                    tile_size=tile_size,
                    pad=max(pad_px, OV_TILE_PAD),
                    wrap=wrap,
                    e_cores_only=e_cores_only,
                    cancel_event=cancel_event,
                )
            except InterruptedError as exc:
                raise BuildCancelled(str(exc)) from exc
            finally:
                with _OV_INFLIGHT_LOCK:
                    _OV_INFLIGHT -= 1

    # Dual-accelerator fan-out: when OpenVINO NPU is already busy with another texture and has no GPU
    # of its own, opportunistically offload a concurrent texture to the dGPU via Vulkan NCNN.
    with _OV_INFLIGHT_LOCK:
        ov_busy = _OV_INFLIGHT > 0
    if (
        use_ov
        and ov_busy
        and has_ncnn
        and mode in ("auto", "gpu+npu", "npu+gpu", "gpu+npu+cpu", "cpu+gpu+npu")
        and not _has_openvino_gpu()
        and _NCNN_LOCK.acquire(blocking=False)
    ):
        try:
            return _run_ncnn_locked(
                rgb_im,
                esr_path,
                model,
                scale=scale,
                pad_px=(pad_px if wrap else 0),
                tile_size=tile_size,
                work_dir=work_dir,
                tag=tag,
                gpu_id=gpu_id,
                e_cores_only=e_cores_only,
            )
        finally:
            _NCNN_LOCK.release()

    if use_ov:
        with _OV_INFLIGHT_LOCK:
            _OV_INFLIGHT += 1
        try:
            return ov_upscaler.upscale_rgb_openvino(
                rgb_im,
                model_name=model,
                compute_mode=compute_mode,
                tile_size=tile_size,
                pad=max(pad_px, OV_TILE_PAD),
                wrap=wrap,
                e_cores_only=e_cores_only,
                cancel_event=cancel_event,
            )
        except InterruptedError as exc:
            raise BuildCancelled(str(exc)) from exc
        finally:
            with _OV_INFLIGHT_LOCK:
                _OV_INFLIGHT -= 1
    with _NCNN_LOCK:
        return _run_ncnn_locked(
            rgb_im,
            esr_path,
            model,
            scale=scale,
            pad_px=(pad_px if wrap else 0),
            tile_size=tile_size,
            work_dir=work_dir,
            tag=tag,
            gpu_id=gpu_id,
            e_cores_only=e_cores_only,
        )


def _extract_pkg_dds_as_rgba(
    pkg_zips: Dict[str, Any],
    pkg_name: str,
    entry_candidates: List[str],
    game_dir: str,
    texconv_path: str,
    work_dir: str,
    base_name: str,
    pkg_lock: Optional[threading.Lock] = None,
    e_cores_only: bool = True,
) -> Image.Image:
    """Extracts the first matching DDS entry from a .pkg archive and decodes it to an RGBA PIL image."""
    import zipfile

    def _read_entry() -> bytes:
        if pkg_name not in pkg_zips:
            pkg_full = os.path.join(game_dir, "res", "packages", pkg_name)
            if not os.path.isfile(pkg_full):
                raise FileNotFoundError(f"Package not found: {pkg_full}")
            pkg_zips[pkg_name] = zipfile.ZipFile(pkg_full, "r")
        zf = pkg_zips[pkg_name]
        for candidate in entry_candidates:
            try:
                return zf.read(candidate)
            except KeyError:
                continue
        raise FileNotFoundError(f"None of {entry_candidates} found in {pkg_name}")

    if pkg_lock is not None:
        with pkg_lock:
            raw_dds = _read_entry()
    else:
        raw_dds = _read_entry()

    return _decode_dds_as_rgba(raw_dds, texconv_path, work_dir, base_name, e_cores_only=e_cores_only)


def _decode_dds_as_rgba(raw_dds: bytes, texconv_path: str, work_dir: str, base_name: str,
                        *, e_cores_only: bool = True) -> Image.Image:
    if len(raw_dds) >= 88 and raw_dds[84:88] != b"DX10":
        try:
            with Image.open(io.BytesIO(raw_dds)) as opened:
                return opened.convert("RGBA")
        except Exception:
            pass

    temp_dds = os.path.join(work_dir, f"{base_name}_vanilla.dds")
    with open(temp_dds, "wb") as f:
        f.write(raw_dds)

    cmd = [texconv_path, "-ft", "tga", "-y", "-o", work_dir, temp_dds]
    run_subprocess_ecore(cmd, e_cores_only=e_cores_only, check=True)
    temp_png = os.path.join(work_dir, f"{base_name}_vanilla.tga")
    with Image.open(temp_png) as f:
        src_im = f.convert("RGBA")
    for p in (temp_dds, temp_png):
        try:
            os.remove(p)
        except OSError:
            pass
    return src_im


def _find_custom_override(
    src_textures_dir: Optional[str],
    base_name: str,
    texconv_path: str,
    work_dir: str,
    e_cores_only: bool = True,
    identity: Optional[str] = None,
) -> Optional[Tuple[str, Image.Image]]:
    """Checks src_textures/ for a user-supplied custom override texture."""
    if not src_textures_dir or not os.path.isdir(src_textures_dir):
        return None
    candidates = [
        f"{base_name}.png",
        f"{base_name}.tga",
        f"{base_name}.dds",
        f"{base_name}_hd.png",
        f"{base_name}_hd.tga",
        f"{base_name}_hd.dds",
    ]
    for fname in candidates:
        path = os.path.join(src_textures_dir, *(identity.split("/") if identity else []), fname)
        if not os.path.isfile(path):
            continue
        ext = Path(fname).suffix.lower()
        if ext == ".dds":
            with tempfile.TemporaryDirectory(dir=work_dir) as tmp_sub:
                cmd = [texconv_path, "-ft", "tga", "-y", "-o", tmp_sub, path]
                res = run_subprocess_ecore(cmd, e_cores_only=e_cores_only, text=True)
                out_png = os.path.join(tmp_sub, f"{Path(fname).stem}.tga")
                if res.returncode != 0 or not os.path.isfile(out_png):
                    raise RuntimeError(f"texconv decode failed on custom override {path}: {res.stderr}\n{res.stdout}")
                with Image.open(out_png) as opened:
                    im = opened.convert("RGBA")
            return path, im
        with Image.open(path) as opened:
            im = opened.convert("RGBA")
        return path, im
    return None


def _texconv_encode(
    im: Image.Image,
    fourcc: str,
    mips_arg: str,
    texconv_path: str,
    work_dir: str,
    tag: str,
    wrap: bool = False,
    e_cores_only: bool = True,
    include_header: bool = False,
    gpu_id: int = 0,
    uniform: bool = False,
) -> bytes:
    """Encode a PIL image to DDS, returning the payload by default.

    ``uniform`` disables texconv's perceptual (luminance) channel weighting for BC1-3; use it
    for data textures (packed normals, camo masks) whose channels are not colour.
    """
    # Uncompressed TGA feeds texconv byte-identical pixels ~10x faster than writing a PNG.
    if im.mode in ("RGB", "RGBA"):
        in_png = os.path.join(work_dir, f"{tag}_tc_in.tga")
        im.save(in_png, format="TGA")
    else:
        in_png = os.path.join(work_dir, f"{tag}_tc_in.png")
        im.save(in_png, format="PNG", compress_level=1)
    out_dds = os.path.join(work_dir, f"{tag}_tc_in.dds")
    cmd = [texconv_path, "-f", fourcc, "-m", mips_arg, "-sepalpha"]
    if fourcc.upper().startswith(("BC7", "BC6H")):
        cmd.extend(["-gpu", str(gpu_id)])
    if wrap:
        cmd.append("-wrap")
    if uniform:
        cmd.extend(["-bc", "u"])
    cmd.extend(["-y", "-o", work_dir, in_png])
    res = run_subprocess_ecore(cmd, e_cores_only=e_cores_only, text=True)
    if res.returncode != 0 or not os.path.isfile(out_dds):
        raise RuntimeError(f"texconv failed on {tag}: {res.stderr}\n{res.stdout}")
    with open(out_dds, "rb") as f:
        data = f.read()
    try:
        os.remove(in_png)
        os.remove(out_dds)
    except OSError:
        pass
    return data if include_header else data[128:]


@lru_cache(maxsize=2048)
def _tank_source_digest(pkg_path: str, stamp: tuple, member: str, crc: int, size: int):
    import zipfile
    with zipfile.ZipFile(pkg_path) as archive:
        return hashlib.sha256(archive.read(member)).hexdigest()


def _model_artifact_identity(models, esr_path: str = DEFAULT_REALESRGAN) -> str:
    """Fingerprint model availability and file metadata without reading model weights."""
    ncnn_dir = os.path.join(os.path.dirname(esr_path), "models") if esr_path else ""
    ov_dir = ov_upscaler.OV_MODELS_DIR if ov_upscaler is not None else ""
    records = []
    for model in sorted(set(models)):
        for backend, directory, extensions in (("ncnn", ncnn_dir, (".param", ".bin")),
                                               ("openvino", ov_dir, (".xml", ".bin"))):
            for ext in extensions:
                path = os.path.join(directory, model + ext) if directory else ""
                try:
                    stat = os.stat(path)
                    stamp = (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
                except OSError:
                    stamp = None
                records.append((model, backend, ext, stamp))
    return hashlib.sha256(json.dumps(records, separators=(",", ":")).encode()).hexdigest()[:16]


def _legacy_tank_model_identity(model: str, esr_path: str = DEFAULT_REALESRGAN) -> str:
    """Pre-content-hash cache identity (stat of the model plus four unrelated models). Migration only."""
    if model == "lanczos":
        return "lanczos"
    dependencies = (model, "realesrgan-x4plus", "realesr-animevideov3", "realesr-animevideov3-x2", "4xLSDIRCompactC3")
    return f"{model}~{_model_artifact_identity(dependencies, esr_path)}"


@lru_cache(maxsize=256)
def _model_file_sha256(path: str, size: int, mtime_ns: int) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tank_model_identity(model: str, esr_path: str = DEFAULT_REALESRGAN) -> str:
    """Identity of only the selected model, by content hash of whichever backend files exist."""
    if model == "lanczos":
        return "lanczos"
    ncnn_dir = os.path.join(os.path.dirname(esr_path), "models") if esr_path else ""
    ov_dir = ov_upscaler.OV_MODELS_DIR if ov_upscaler is not None else ""
    records = []
    for backend, directory, extensions in (("ncnn", ncnn_dir, (".param", ".bin")),
                                           ("openvino", ov_dir, (".xml", ".bin"))):
        for ext in extensions:
            if not directory:
                continue
            path = os.path.join(directory, model + ext)
            try:
                stat = os.stat(path)
                records.append((backend, ext, _model_file_sha256(path, stat.st_size, stat.st_mtime_ns)))
            except OSError:
                continue
    return f"{model}~{hashlib.sha256(json.dumps(records, separators=(',', ':')).encode()).hexdigest()[:16]}"


def tank_cache_path(game_dir: str, nation: str, vehicle_dir: str, rel_base_no_ext: str,
                    pkg_name: str, model: str, target_w: int, target_h: int,
                    cache_dir: str = DEFAULT_CACHE_DIR, *, esr_path: str = DEFAULT_REALESRGAN,
                    legacy: bool = False) -> str:
    import zipfile
    pkg_path = os.path.abspath(os.path.join(game_dir, "res", "packages", pkg_name))
    st = os.stat(pkg_path)
    names = (f"vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}_hd.dds",
             f"vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}.dds")
    with zipfile.ZipFile(pkg_path) as archive:
        info = next((archive.getinfo(name) for name in names if name in archive.NameToInfo), None)
        if info is None:
            raise FileNotFoundError(f"None of {names} found in {pkg_path}")
        member, crc, size = info.filename, info.CRC, info.file_size
    digest = _tank_source_digest(pkg_path, (st.st_size, st.st_mtime_ns, st.st_ctime_ns), member, crc, size)
    identity = hashlib.sha256(member.casefold().encode("utf-8")).hexdigest()[:16]
    model_id = (_legacy_tank_model_identity if legacy else _tank_model_identity)(model, esr_path)
    return os.path.join(cache_dir, f"{identity}_{digest[:20]}_{model_id}_{target_w}x{target_h}.png")


def migrate_legacy_tank_cache(path: str, *legacy_args, **legacy_kwargs) -> bool:
    """If `path` is missing but its legacy-keyed twin exists, rename it into place (no re-upscaling)."""
    if os.path.isfile(path):
        return True
    try:
        legacy_path = tank_cache_path(*legacy_args, **legacy_kwargs, legacy=True)
        if legacy_path == path or not os.path.isfile(legacy_path):
            return False
        os.replace(legacy_path, path)
    except OSError:
        return os.path.isfile(path)
    print(f"    [CACHE MIGRATE] {os.path.basename(legacy_path)} -> {os.path.basename(path)}")
    return True


def find_tank_cache_path(game_dir: str, nation: str, vehicle_dir: str, rel_base_no_ext: str,
                         pkg_name: str, model: str, target_w: int, target_h: int,
                         *, cached_names: Collection[str], cache_dir: str = DEFAULT_CACHE_DIR,
                         esr_path: str = DEFAULT_REALESRGAN) -> Optional[str]:
    prefix = f"vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}"
    suffixes = tuple(f"_{identity}_{target_w}x{target_h}.png"
                     for identity in {_tank_model_identity(model, esr_path), _legacy_tank_model_identity(model, esr_path)})
    identities = {hashlib.sha256((prefix + ext).casefold().encode("utf-8")).hexdigest()[:16]
                  for ext in ("_hd.dds", ".dds")}
    if not any(name[:16] in identities and name.endswith(suffixes) for name in cached_names):
        return None
    args = (game_dir, nation, vehicle_dir, rel_base_no_ext, pkg_name, model, target_w, target_h, cache_dir)
    for legacy in (False, True):
        path = tank_cache_path(*args, esr_path=esr_path, legacy=legacy)
        if os.path.isfile(path):
            return path
    return None


@lru_cache(maxsize=16)
def _tank_package_index(pkg_path: str, stamp: tuple) -> Dict[str, tuple[int, int]]:
    import zipfile
    with zipfile.ZipFile(pkg_path) as archive:
        return {info.filename: (info.CRC, info.file_size) for info in archive.infolist()}


def tank_recipe_digest(game_dir: str, spec: Dict[str, Any], am_model: str, anm_model: str,
                       src_textures_dir: Optional[str] = DEFAULT_SRC_TEXTURES_DIR, *,
                       esr_path: str = DEFAULT_REALESRGAN) -> str:
    import zipfile
    nation, vehicle = spec["nation"], spec["vehicle_dir"]
    sources = []
    archives = {}
    override_root = Path(src_textures_dir) if src_textures_dir and Path(src_textures_dir).is_dir() else None
    override_dirs = {}
    for item in spec["textures"]:
        rel, package = item[:2]
        names = [f"vehicles/{nation}/{vehicle}/{rel}_hd.dds", f"vehicles/{nation}/{vehicle}/{rel}.dds"]
        if package not in archives:
            pkg_path = os.path.abspath(os.path.join(game_dir, "res", "packages", package))
            st = os.stat(pkg_path)
            stamp = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
            # Very recent writes can share Windows timestamp granularity; inspect them freshly.
            if time.time_ns() - st.st_mtime_ns < 2_000_000_000:
                with zipfile.ZipFile(pkg_path) as archive:
                    archives[package] = {info.filename: (info.CRC, info.file_size) for info in archive.infolist()}
            else:
                archives[package] = _tank_package_index(pkg_path, stamp)
        index = archives[package]
        name = next((name for name in names if name in index), None)
        if name is None:
            raise FileNotFoundError(f"No source member for {rel} in {package}")
        source = (name.casefold(), *index[name])
        base = Path(rel).name
        identity = "/".join((nation, vehicle, *rel.replace("\\", "/").split("/")[:-1]))
        override = None
        if override_root is not None:
            directory = override_root.joinpath(*identity.split("/"))
            if directory not in override_dirs:
                override_dirs[directory] = directory.is_dir()
            if override_dirs[directory]:
                for ext in (".png", ".tga", ".dds", "_hd.png", "_hd.tga", "_hd.dds"):
                    path = directory / (base + ext)
                    if path.is_file():
                        override = (ext, hashlib.sha256(path.read_bytes()).hexdigest())
                        break
        sources.append((list(item), source, override))
    models = (am_model, anm_model, DEFAULT_MASK_MODEL)
    payload = {"version": 7, "nation": nation, "vehicle": vehicle, "am": am_model,
               "anm": anm_model, "model_artifacts": [_tank_model_identity(m, esr_path) for m in models], "sources": sources}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _save_cache_png(image: Image.Image, path: str) -> None:
    fd, staged = tempfile.mkstemp(prefix=".texture-cache-", suffix=".png", dir=os.path.dirname(path))
    os.close(fd)
    try:
        image.save(staged, format="PNG", compress_level=1)
        os.replace(staged, path)
    finally:
        if os.path.exists(staged):
            os.unlink(staged)


def get_source_rgba(
    rel_base_no_ext: str,
    pkg_name: str,
    nation: str,
    vehicle_dir: str,
    target_w: int,
    target_h: int,
    tex_type: str,
    cache_dir: str,
    game_dir: str,
    pkg_zips: Dict[str, Any],
    texconv_path: str,
    esr_path: str,
    use_ai: bool,
    rebuild_cache: bool,
    work_dir: str,
    am_model: str = DEFAULT_AM_MODEL,
    anm_model: str = DEFAULT_ANM_MODEL,
    gpu_id: int = 0,
    src_textures_dir: Optional[str] = DEFAULT_SRC_TEXTURES_DIR,
    fourcc: str = "DXT5",
    e_cores_only: bool = True,
    use_npu: bool = True,
    compute_mode: str = "auto",
    cpu_workers: int = 0,
    work_tag: Optional[str] = None,
    pkg_lock: Optional[threading.Lock] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Image.Image:
    """
    Retrieves or generates target RGBA image for texture.
    Checks qualified custom override and source-aware cache before upscaling vanilla textures.
    """
    base_name = Path(rel_base_no_ext).name
    tag = work_tag or base_name
    override_dir = "/".join((nation, vehicle_dir, *rel_base_no_ext.replace("\\", "/").split("/")[:-1]))
    override = _find_custom_override(src_textures_dir, base_name, texconv_path, work_dir, e_cores_only=e_cores_only, identity=override_dir)
    if override is not None:
        override_path, im = override
        if im.size != (target_w, target_h):
            im = _resize_rgba_unpremultiplied(im, (target_w, target_h))
        if tex_type == "ANM":
            im = _normalize_dxt5nm(im)
        print(f"    [CUSTOM OVERRIDE] Using {os.path.basename(override_path)} ({target_w}x{target_h})")
        return im

    requested_model = anm_model if tex_type == "ANM" else am_model
    has_ai = use_ai and _has_ai_model(esr_path, requested_model, use_npu=use_npu)
    model_token = requested_model if has_ai else "lanczos"
    cached_png = tank_cache_path(game_dir, nation, vehicle_dir, rel_base_no_ext, pkg_name,
                                 model_token, target_w, target_h, cache_dir, esr_path=esr_path)
    if not rebuild_cache and migrate_legacy_tank_cache(
            cached_png, game_dir, nation, vehicle_dir, rel_base_no_ext, pkg_name,
            model_token, target_w, target_h, cache_dir, esr_path=esr_path):
        print(f"    [CACHE HIT] Loaded {os.path.basename(cached_png)}")
        with Image.open(cached_png) as f:
            return f.convert("RGBA")

    # 3. Extract vanilla source from .pkg
    src_im = _extract_pkg_dds_as_rgba(
        pkg_zips=pkg_zips,
        pkg_name=pkg_name,
        entry_candidates=[
            f"vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}_hd.dds",
            f"vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}.dds",
        ],
        game_dir=game_dir,
        texconv_path=texconv_path,
        work_dir=work_dir,
        base_name=tag,
        pkg_lock=pkg_lock,
        e_cores_only=e_cores_only,
    )

    src_w, src_h = src_im.size
    # 4. Upscaling (Fallback or AI)
    if not has_ai:
        print(f"    [LANCZOS] Upscaling {base_name} ({src_w}x{src_h} -> {target_w}x{target_h})...")
        out = _resize_rgba_unpremultiplied(src_im, (target_w, target_h))
        if tex_type == "ANM":
            out = _normalize_dxt5nm(out)
        _save_cache_png(out, cached_png)
        return out

    scale_factor = max(target_w // src_w, target_h // src_h)
    print(f"    [AI UPSCALE] {base_name} ({src_w}x{src_h} -> {target_w}x{target_h}, scale={scale_factor})...")

    if tex_type == "ANM":
        # Packed RG0 normal map: X in Alpha (R), Y in Green (G), Blue=0
        src_arr = np.asarray(src_im)
        packed_rgb = np.stack(
            [src_arr[:, :, 3], src_arr[:, :, 1], np.zeros(src_arr.shape[:2], dtype=np.uint8)],
            axis=2,
        )
        packed_im = Image.fromarray(packed_rgb, "RGB")
        selected_anm_model = anm_model
        s_arg = "4"

        try:
            up_rgb = _upscale_rgb(
                packed_im, esr_path, selected_anm_model, s_arg, 256, work_dir, f"{tag}_anm",
                gpu_id=gpu_id, e_cores_only=e_cores_only, use_npu=use_npu,
                compute_mode=compute_mode, cancel_event=cancel_event,
            )
        except RuntimeError as exc:
            if "flat degenerate output" not in str(exc) or gpu_id == -1:
                raise
            up_rgb = _upscale_rgb(
                packed_im, esr_path, selected_anm_model, s_arg, 256, work_dir, f"{tag}_anm_cpu",
                gpu_id=-1, e_cores_only=e_cores_only, use_npu=False,
                compute_mode="gpu", cancel_event=cancel_event,
            )

        up_arr = np.asarray(up_rgb)
        if np.any(packed_rgb != packed_rgb[0, 0]) and bool(np.all(up_arr == up_arr[0, 0])):
            raise RuntimeError(f"Refusing to cache flat degenerate ANM output for {base_name}")
        res_arr = np.zeros((up_arr.shape[0], up_arr.shape[1], 4), dtype=np.uint8)
        res_arr[:, :, 3] = up_arr[:, :, 0]  # X
        res_arr[:, :, 1] = up_arr[:, :, 1]  # Y
        res_arr[:, :, 2] = 0                # Blue = 0

        # Preserve or upscale Red channel (WoT alpha cutout / opacity mask)
        r_chan = src_arr[:, :, 0]
        if r_chan.min() == r_chan.max():
            res_arr[:, :, 0] = r_chan[0, 0]
        elif _has_ai_model(esr_path, DEFAULT_MASK_MODEL, use_npu=use_npu):
            up_r = _upscale_rgb(
                Image.fromarray(r_chan).convert("RGB"),
                esr_path,
                DEFAULT_MASK_MODEL,
                "4",
                256,
                work_dir,
                f"{tag}_r",
                gpu_id=gpu_id,
                e_cores_only=e_cores_only,
                use_npu=use_npu,
                compute_mode=compute_mode,
                cancel_event=cancel_event,
            )
            if up_r.size != (up_arr.shape[1], up_arr.shape[0]):
                up_r = up_r.resize((up_arr.shape[1], up_arr.shape[0]), Image.Resampling.LANCZOS)
            res_arr[:, :, 0] = np.asarray(up_r)[:, :, 0]
        else:
            up_r = Image.fromarray(r_chan).resize((up_arr.shape[1], up_arr.shape[0]), Image.Resampling.LANCZOS)
            res_arr[:, :, 0] = np.asarray(up_r)

        out = Image.fromarray(res_arr, "RGBA")
        if out.size != (target_w, target_h):
            out = _resize_rgba_unpremultiplied(out, (target_w, target_h))
        im = _normalize_dxt5nm(out)
    else:
        # AM Albedo / Metallicity
        out_rgb = _upscale_rgb(
            src_im.convert("RGB"),
            esr_path,
            am_model,
            "4",
            256,
            work_dir,
            f"{tag}_rgb",
            gpu_id=gpu_id,
            e_cores_only=e_cores_only,
            use_npu=use_npu,
            compute_mode=compute_mode,
            cancel_event=cancel_event,
        )

        # Preserve alpha channel if present (skip AI alpha pass for DXT1)
        src_alpha = np.asarray(src_im)[:, :, 3]
        if fourcc == "DXT5" and src_alpha.min() < 250 and _has_ai_model(esr_path, DEFAULT_MASK_MODEL, use_npu=use_npu):
            a_im = Image.fromarray(src_alpha).convert("RGB")
            up_a = _upscale_rgb(
                a_im,
                esr_path,
                DEFAULT_MASK_MODEL,
                "4",
                256,
                work_dir,
                f"{tag}_a",
                gpu_id=gpu_id,
                e_cores_only=e_cores_only,
                use_npu=use_npu,
                compute_mode=compute_mode,
                cancel_event=cancel_event,
            )
            if up_a.size != out_rgb.size:
                up_a = up_a.resize(out_rgb.size, Image.Resampling.LANCZOS)
            out_rgba = Image.merge("RGBA", (*out_rgb.split(), up_a.split()[0]))
        elif src_alpha.min() < 250:
            up_a = src_im.getchannel("A").resize(out_rgb.size, Image.Resampling.LANCZOS)
            out_rgba = Image.merge("RGBA", (*out_rgb.split(), up_a))
        else:
            out_rgba = out_rgb.convert("RGBA")

        if out_rgba.size != (target_w, target_h):
            out_rgba = _resize_rgba_unpremultiplied(out_rgba, (target_w, target_h))
        im = out_rgba

    _save_cache_png(im, cached_png)
    return im


def _camo_mask_model(esr_path: str, use_npu: bool) -> Optional[str]:
    if _has_ai_model(esr_path, DEFAULT_MASK_MODEL, use_npu=use_npu):
        return DEFAULT_MASK_MODEL
    return None


def camo_cache_model(tex_type: str, am_model: str, esr_path: str, use_npu: bool) -> Tuple[str, bool]:
    if tex_type == "CAMO_MASK":
        mask_model = _camo_mask_model(esr_path, use_npu)
        return (mask_model, True) if mask_model else ("lanczos", False)
    if _has_ai_model(esr_path, am_model, use_npu=use_npu):
        return am_model, False
    return "lanczos", False

def get_camo_rgba(
    vfs_rel_dds: str,
    pkg_name: str,
    target_w: int,
    target_h: int,
    tex_type: str,
    cache_dir: str,
    game_dir: str,
    pkg_zips: Dict[str, Any],
    texconv_path: str,
    esr_path: str,
    use_ai: bool,
    rebuild_cache: bool,
    work_dir: str,
    am_model: str = DEFAULT_AM_MODEL,
    gpu_id: int = 0,
    src_textures_dir: Optional[str] = DEFAULT_SRC_TEXTURES_DIR,
    e_cores_only: bool = True,
    use_npu: bool = True,
    compute_mode: str = "auto",
    cpu_workers: int = 0,
    work_tag: Optional[str] = None,
    pkg_lock: Optional[threading.Lock] = None,
    source_entry: Optional[str] = None,
    cache_key: Optional[str] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Image.Image:
    """Retrieves custom override, cached 4K/2K PNG, or extracts and seamlessly wrap-upscales a vanilla camouflage DDS."""
    base_name = Path(vfs_rel_dds).stem
    tag = work_tag or base_name
    override = _find_custom_override(src_textures_dir, base_name, texconv_path, work_dir, e_cores_only=e_cores_only)
    if override is not None:
        override_path, im = override
        if im.size != (target_w, target_h):
            im = _resize_rgba_unpremultiplied(im, (target_w, target_h))
        print(f"    [CUSTOM OVERRIDE] Using {os.path.basename(override_path)} ({target_w}x{target_h})")
        return im

    model_token, allow_legacy_fallback = (
        camo_cache_model(tex_type, am_model, esr_path, use_npu) if use_ai else ("lanczos", False)
    )

    cache_key = cache_key or base_name
    cached_png = os.path.join(cache_dir, f"{cache_key}_{model_token}_{target_w}x{target_h}.png")
    legacy_cached_png = os.path.join(cache_dir, f"{cache_key}_{target_w}x{target_h}.png")

    if not rebuild_cache and os.path.isfile(cached_png):
        print(f"    [CACHE HIT] Loaded {os.path.basename(cached_png)}")
        with Image.open(cached_png) as f:
            return f.convert("RGBA")

    if not rebuild_cache and allow_legacy_fallback and os.path.isfile(legacy_cached_png):
        print(f"    [CACHE HIT LEGACY] Loaded {os.path.basename(legacy_cached_png)}")
        with Image.open(legacy_cached_png) as f:
            return f.convert("RGBA")

    src_im = _extract_pkg_dds_as_rgba(
        pkg_zips=pkg_zips,
        pkg_name=pkg_name,
        entry_candidates=[source_entry or vfs_rel_dds],
        game_dir=game_dir,
        texconv_path=texconv_path,
        work_dir=work_dir,
        base_name=tag,
        pkg_lock=pkg_lock,
        e_cores_only=e_cores_only,
    )
    src_w, src_h = src_im.size
    ai_available = use_ai and model_token != "lanczos" and _has_ai_model(esr_path, model_token, use_npu=use_npu)

    if not ai_available:
        print(f"    [LANCZOS] Upscaling camo {base_name} ({src_w}x{src_h} -> {target_w}x{target_h})...")
        im = _resize_rgba_unpremultiplied(src_im, (target_w, target_h))
        _save_cache_png(im, os.path.join(cache_dir, f"{cache_key}_lanczos_{target_w}x{target_h}.png"))
        return im

    print(f"    [AI UPSCALE CAMO] {base_name} ({src_w}x{src_h} -> {target_w}x{target_h}, type={tex_type})...")

    if tex_type == "CAMO_MASK":
        src_arr = np.asarray(src_im)
        res_arr = np.zeros((target_h, target_w, 4), dtype=np.uint8)
        for ch_idx in range(4):
            ch = src_arr[:, :, ch_idx]
            if ch.min() == ch.max():
                res_arr[:, :, ch_idx] = ch[0, 0]
            else:
                up_ch = _upscale_rgb(
                    Image.fromarray(ch).convert("RGB"),
                    esr_path,
                    model_token,
                    "4",
                    tile_size=256,
                    work_dir=work_dir,
                    tag=f"{tag}_c{ch_idx}",
                    gpu_id=gpu_id,
                    wrap=True,
                    pad_px=16,
                    e_cores_only=e_cores_only,
                    use_npu=use_npu,
                    compute_mode=compute_mode,
                    cancel_event=cancel_event,
                )
                if up_ch.size != (target_w, target_h):
                    up_ch = up_ch.resize((target_w, target_h), Image.Resampling.LANCZOS)
                res_arr[:, :, ch_idx] = np.asarray(up_ch)[:, :, 0]
        im = Image.fromarray(res_arr, "RGBA")
    else:
        out_rgb = _upscale_rgb(
            src_im.convert("RGB"),
            esr_path,
            am_model,
            "4",
            tile_size=256,
            work_dir=work_dir,
            tag=f"{tag}_rgb",
            gpu_id=gpu_id,
            wrap=True,
            pad_px=16,
            e_cores_only=e_cores_only,
            use_npu=use_npu,
            compute_mode=compute_mode,
            cancel_event=cancel_event,
        )
        src_alpha = np.asarray(src_im)[:, :, 3]
        mask_model = _camo_mask_model(esr_path, use_npu)
        if src_alpha.min() == src_alpha.max():
            alpha_im = Image.new("L", out_rgb.size, int(src_alpha[0, 0]))
            out_rgba = Image.merge("RGBA", (*out_rgb.split(), alpha_im))
        elif src_alpha.min() < 250 and mask_model:
            up_a = _upscale_rgb(
                Image.fromarray(src_alpha).convert("RGB"),
                esr_path,
                mask_model,
                "4",
                tile_size=256,
                work_dir=work_dir,
                tag=f"{tag}_a",
                gpu_id=gpu_id,
                wrap=True,
                pad_px=16,
                e_cores_only=e_cores_only,
                use_npu=use_npu,
                compute_mode=compute_mode,
                cancel_event=cancel_event,
            )
            if up_a.size != out_rgb.size:
                up_a = up_a.resize(out_rgb.size, Image.Resampling.LANCZOS)
            out_rgba = Image.merge("RGBA", (*out_rgb.split(), up_a.split()[0]))
        elif src_alpha.min() < 250:
            up_a = src_im.getchannel("A").resize(out_rgb.size, Image.Resampling.LANCZOS)
            out_rgba = Image.merge("RGBA", (*out_rgb.split(), up_a))
        else:
            out_rgba = out_rgb.convert("RGBA")

        if out_rgba.size != (target_w, target_h):
            out_rgba = _resize_rgba_unpremultiplied(out_rgba, (target_w, target_h))
        im = out_rgba

    _save_cache_png(im, cached_png)
    return im

# ==============================================================================
# Texture WOTMOD Builder
# ==============================================================================

def _resolve_worker_count(cpu_workers: int, e_cores_only: bool, item_count: int) -> int:
    if item_count <= 1:
        return 1
    if cpu_workers and cpu_workers > 0:
        return max(1, min(cpu_workers, item_count))
    topo = detect_cpu_topology()
    workers = topo["recommended_workers"] if e_cores_only else max(2, min(16, topo["total_cores"]))
    return max(1, min(workers, item_count))


def plan_vanilla_sd_reuse(vanilla_sd: bytes, sd_w: int, sd_h: int, sd_mips: int,
                          fourcc: str) -> Tuple[Optional[int], str]:
    """Decide whether vanilla SD mips can be reused as the tail of our SD chain.

    Returns (added_levels, reason). added_levels is the number of leading SD levels that
    must be newly encoded; the remaining levels are the vanilla payload byte for byte.
    None means fall back to full regeneration (reason says why).
    """
    try:
        info = parse_dds_header(vanilla_sd[:128])
    except ValueError as exc:
        return None, f"bad vanilla SD header ({exc})"
    if info["fourcc"] != fourcc:
        return None, f"fourcc {info['fourcc']} != {fourcc}"
    if info["expected_size"] != len(vanilla_sd):
        return None, "vanilla SD size does not match its header"
    for added in range(sd_mips):
        if (max(1, sd_w >> added), max(1, sd_h >> added)) == (info["width"], info["height"]):
            if sd_mips - added == info["mips"]:
                return added, ""
            break
    return None, f"dims {info['width']}x{info['height']}x{info['mips']} do not line up with {sd_w}x{sd_h}x{sd_mips}"


def _read_vanilla_sd(pkg_zips: Dict[str, Any], pkg_lock: Optional[threading.Lock], game_dir: str,
                     pkg_name: str, nation: str, vehicle_dir: str, rel_base_no_ext: str) -> Optional[bytes]:
    """Reads the stock SD (full mip chain) DDS; the SD lives in the sibling package without `_hd`."""
    import zipfile
    member = f"vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}.dds"
    # SD lives in the non-HD sibling; split packages don't share part numbers
    # (e.g. vehicles_level_09_hd-part2.pkg -> vehicles_level_09-part1/-part2.pkg).
    level = re.sub(r"(_hd)?(-part\d+)?\.pkg$", "", pkg_name)
    pkg_dir = os.path.join(game_dir, "res", "packages")
    try:
        siblings = sorted(
            name for name in os.listdir(pkg_dir)
            if re.fullmatch(re.escape(level) + r"(-part\d+)?\.pkg", name)
        )
    except OSError:
        siblings = []
    candidates = siblings + [pkg_name]
    for name in candidates:
        with (pkg_lock or threading.Lock()):
            if name not in pkg_zips:
                path = os.path.join(game_dir, "res", "packages", name)
                if not os.path.isfile(path):
                    continue
                pkg_zips[name] = zipfile.ZipFile(path, "r")
            try:
                return pkg_zips[name].read(member)
            except KeyError:
                continue
    return None


def build_texture_wotmod(
    tank_key: str,
    game_dir: str = DEFAULT_GAME_DIR,
    out_dir: str = DEFAULT_OUT_DIR,
    cache_dir: str = DEFAULT_CACHE_DIR,
    texconv_path: str = DEFAULT_TEXCONV,
    esr_path: str = DEFAULT_REALESRGAN,
    use_ai: bool = True,
    mark_badges: bool = False,
    rebuild_cache: bool = False,
    am_model: str = DEFAULT_AM_MODEL,
    anm_model: str = DEFAULT_ANM_MODEL,
    gpu_id: int = 0,
    src_textures_dir: Optional[str] = DEFAULT_SRC_TEXTURES_DIR,
    tank_spec: Optional[Dict[str, Any]] = None,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    e_cores_only: bool = True,
    use_npu: bool = True,
    compute_mode: str = "auto",
    cpu_workers: int = 0,
) -> str:
    """Builds the 4K texture .wotmod for a tank key or dynamic tank_spec."""
    import zipfile

    if tank_spec is not None:
        spec = tank_spec
    elif tank_key in TANK_SPECS:
        spec = TANK_SPECS[tank_key]
    else:
        raise ValueError(f"Unknown tank_key: {tank_key}")

    out_path = os.path.join(out_dir, normalize_tank_wotmod(tank_key, spec["wotmod"]))
    nation = spec["nation"]
    vehicle_dir = spec["vehicle_dir"]
    textures = spec["textures"]
    workers = _resolve_worker_count(cpu_workers, e_cores_only, len(textures))

    print(
        f"\n[BUILD] Generating {out_path} ({tank_key}, {len(textures)} pairs, "
        f"mark={mark_badges}, use_ai={use_ai}, am={am_model}, anm={anm_model}, "
        f"gpu={gpu_id}, workers={workers}, e_cores_only={e_cores_only}, compute={compute_mode})..."
    )
    os.makedirs(cache_dir, exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)

    recipe_digest = tank_recipe_digest(game_dir, spec, am_model, anm_model, src_textures_dir, esr_path=esr_path)
    pkg_zips: Dict[str, zipfile.ZipFile] = {}
    pkg_lock = threading.Lock()
    progress_lock = threading.Lock()
    completed_count = 0

    def _process_one(idx: int, item: Tuple[Any, ...], work_dir: str) -> Tuple[int, str, bytes, str, bytes]:
        nonlocal completed_count
        _check_cancel(cancel_event)
        pin_current_thread_ecores(e_cores_only)
        rel_base_no_ext, pkg_name, vw, vh, target_w, target_h, fourcc, tex_type = item
        base_name = Path(rel_base_no_ext).name
        work_tag = f"{idx:03d}_{base_name}"
        print(f"  [{idx:02d}/{len(textures):02d}] Processing {rel_base_no_ext} ({target_w}x{target_h}, {fourcc})...")

        im = get_source_rgba(
            rel_base_no_ext=rel_base_no_ext,
            pkg_name=pkg_name,
            nation=nation,
            vehicle_dir=vehicle_dir,
            target_w=target_w,
            target_h=target_h,
            tex_type=tex_type,
            cache_dir=cache_dir,
            game_dir=game_dir,
            pkg_zips=pkg_zips,
            texconv_path=texconv_path,
            esr_path=esr_path,
            use_ai=use_ai,
            rebuild_cache=rebuild_cache,
            work_dir=work_dir,
            am_model=am_model,
            anm_model=anm_model,
            gpu_id=gpu_id,
            src_textures_dir=src_textures_dir,
            fourcc=fourcc,
            e_cores_only=e_cores_only,
            use_npu=use_npu,
            compute_mode=compute_mode,
            cpu_workers=cpu_workers,
            work_tag=work_tag,
            pkg_lock=pkg_lock,
            cancel_event=cancel_event,
        )

        _check_cancel(cancel_event)
        total_mips = int(math.log2(max(target_w, target_h))) + 1
        mip_sizes = [calc_dxt_mip_size(max(1, target_w >> i), max(1, target_h >> i), fourcc) for i in range(total_mips)]

        # Reuse stock SD mips (byte for byte) for every level at or below vanilla SD size.
        sd_w = max(1, target_w // 2)
        sd_h = max(1, target_h // 2)
        vanilla_sd = _read_vanilla_sd(pkg_zips, pkg_lock, game_dir, pkg_name, nation, vehicle_dir, rel_base_no_ext)
        added_sd, why = (None, "no vanilla SD found") if vanilla_sd is None else plan_vanilla_sd_reuse(
            vanilla_sd, sd_w, sd_h, total_mips - 1, fourcc)
        if added_sd is None:
            print(f"    [SD REGEN] {base_name}: {why}; regenerating all SD mips")
        else:
            print(f"    [SD VANILLA] {base_name}: reusing {total_mips - 1 - added_sd} stock SD mips, encoding {added_sd} new")

        def _enc(image, mips, suffix):
            return _texconv_encode(image, fourcc, mips, texconv_path, work_dir, f"{work_tag}_{suffix}",
                                   e_cores_only=e_cores_only, uniform=tex_type == "ANM")

        def _level_image(level, badged: bool):
            lw, lh = max(1, target_w >> level), max(1, target_h >> level)
            base = im if level == 0 else _resize_rgba_unpremultiplied(im, (lw, lh))
            return stamp_mip_badges(base, base_name, level) if badged else base

        scale_x = max(1, target_w // max(1, vw))
        scale_y = max(1, target_h // max(1, vh))
        extra_mips = max(scale_x, scale_y).bit_length() - 1

        if added_sd is not None and mark_badges and tex_type == "AM":
            # Badges mark ONLY strictly upscaled levels above vanilla HD (0 <= i < extra_mips).
            # Levels at or below vanilla HD resolution stay unbadged.
            levels = [_enc(_level_image(i, i < extra_mips), "1", f"m{i}") for i in range(added_sd + 1)]
            mip0_payload = levels[0]
            sd_payload = b"".join(levels[1:]) + vanilla_sd[128:]
        elif added_sd is not None:
            full_payload = _texconv_encode(im, fourcc, "0", texconv_path, work_dir, work_tag,
                                           e_cores_only=e_cores_only, uniform=tex_type == "ANM")
            mip0_payload = full_payload[: mip_sizes[0]]
            new_end = mip_sizes[0] + sum(mip_sizes[1:1 + added_sd])
            sd_payload = full_payload[mip_sizes[0]:new_end] + vanilla_sd[128:]
        elif mark_badges and tex_type == "AM" and extra_mips > 0 and total_mips > extra_mips:
            badged_levels = [_enc(_level_image(i, True), "1", f"m{i}") for i in range(extra_mips)]
            tail = _enc(_level_image(extra_mips, False), "0", f"m{extra_mips}")
            mip0_payload = badged_levels[0]
            sd_payload = b"".join(badged_levels[1:]) + tail
        else:
            full_payload = _texconv_encode(im, fourcc, "0", texconv_path, work_dir, work_tag,
                                           e_cores_only=e_cores_only, uniform=tex_type == "ANM")
            mip0_payload = full_payload[: mip_sizes[0]]
            sd_payload = full_payload[mip_sizes[0] :]

        hd_hdr = build_dds_header(target_w, target_h, 1, fourcc, pitch_or_linear=mip_sizes[0], is_hd=True)
        vfs_hd = f"res/vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}_hd.dds"

        sd_hdr = build_dds_header(sd_w, sd_h, total_mips - 1, fourcc, pitch_or_linear=mip_sizes[1], is_hd=False)
        vfs_sd = f"res/vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}.dds"

        with progress_lock:
            completed_count += 1
            _emit_progress(
                progress_cb,
                {
                    "phase": "texture",
                    "tank": tank_key,
                    "current": completed_count,
                    "total": len(textures),
                    "message": f"{tank_key}: {base_name} ({target_w}x{target_h})",
                },
            )
        return idx, vfs_hd, hd_hdr + mip0_payload, vfs_sd, sd_hdr + sd_payload

    def ordered_entries(work_dir):
        with ThreadPoolExecutor(max_workers=workers) as executor:
            items = iter(enumerate(textures, start=1))
            pending = deque()
            for _ in range(workers):
                item = next(items, None)
                if item is not None:
                    pending.append(executor.submit(_process_one, *item, work_dir))
            while pending:
                _check_cancel(cancel_event)
                _idx, hd_name, hd, sd_name, sd = pending.popleft().result()
                _check_cancel(cancel_event)
                yield hd_name, hd
                yield sd_name, sd
                item = next(items, None)
                if item is not None:
                    pending.append(executor.submit(_process_one, *item, work_dir))

    fd, staged = tempfile.mkstemp(prefix=".tank-", suffix=".wotmod.tmp", dir=out_dir)
    os.close(fd)
    try:
        with tempfile.TemporaryDirectory(dir=out_dir) as work_dir:
            sz = write_wotmod_stored(
                staged, ordered_entries(work_dir),
                meta={
                    "id": tank_meta_id(tank_key),
                    "version": "1.1.0",
                    "name": f"4K Textures - {vehicle_dir}",
                    "description": f"4K AI-upscaled HD/SD textures for {nation}/{vehicle_dir}.{' [MIP badges] ' + BADGE_RULES_TAG if mark_badges else ''} [recipe:{recipe_digest}]",
                },
            )
        _check_cancel(cancel_event)
        with zipfile.ZipFile(staged) as archive:
            expected = {f"res/vehicles/{nation}/{vehicle_dir}/{item[0]}{suffix}.dds"
                        for item in textures for suffix in ("", "_hd")}
            if len(archive.infolist()) != len(expected) + 1 or set(archive.namelist()) != expected | {"meta.xml"} or any(
                info.compress_type != zipfile.ZIP_STORED for info in archive.infolist()
            ) or archive.testzip() is not None:
                raise ValueError("Staged tank archive failed validation")
            for item in textures:
                rel, _package, _vw, _vh, width, height, fourcc, _kind = item
                mips = int(math.log2(max(width, height))) + 1
                for suffix, dims, levels in (("_hd", (width, height), 1),
                                              ("", (max(1, width // 2), max(1, height // 2)), mips - 1)):
                    name = f"res/vehicles/{nation}/{vehicle_dir}/{rel}{suffix}.dds"
                    with archive.open(name) as stream:
                        header = parse_dds_header(stream.read(128))
                    if (header["width"], header["height"], header["mips"], header["fourcc"]) != (*dims, levels, fourcc) or archive.getinfo(name).file_size != header["expected_size"]:
                        raise ValueError(f"Invalid staged tank texture: {name}")
        _check_cancel(cancel_event)
        replace_owned_package(staged, out_path, tank_meta_id(tank_key))
    finally:
        for zf in pkg_zips.values():
            zf.close()
        if os.path.exists(staged):
            os.unlink(staged)
    print(f"[OK] Wrote {out_path} ({sz} bytes, {len(textures) * 2} DDS files, ZIP_STORED)")
    return out_path



def build_camos_wotmod(
    game_dir: str = DEFAULT_GAME_DIR,
    out_dir: str = DEFAULT_OUT_DIR,
    cache_dir: str = DEFAULT_CACHE_DIR,
    texconv_path: str = DEFAULT_TEXCONV,
    esr_path: str = DEFAULT_REALESRGAN,
    use_ai: bool = True,
    rebuild_cache: bool = False,
    am_model: str = DEFAULT_AM_MODEL,
    gpu_id: int = 0,
    src_textures_dir: Optional[str] = DEFAULT_SRC_TEXTURES_DIR,
    camo_specs: Optional[List[CamoTexture]] = None,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    e_cores_only: bool = True,
    use_npu: bool = True,
    compute_mode: str = "auto",
    cpu_workers: int = 0,
    mark_badges: bool = False,
) -> str:
    """Builds wotgim_camos.wotmod containing seamless, unsplit, full-mip camouflage DDS textures."""
    import zipfile

    camos = camo_specs if camo_specs is not None else resolve_camo_specs(game_dir)
    if not camos:
        raise ValueError("Select at least one available camouflage texture")
    entries = [entry.casefold() for item in camos for entry in item.output_entries]
    if len(set(entries)) != len(entries):
        raise ValueError("Duplicate camouflage texture output")
    out_path = os.path.join(out_dir, CAMOS_WOTMOD)
    workers = _resolve_worker_count(cpu_workers, e_cores_only, len(camos))
    print(
        f"\n[BUILD] Generating {out_path} ({len(camos)} camos, "
        f"mark={mark_badges}, use_ai={use_ai}, am={am_model}, gpu={gpu_id}, workers={workers}, "
        f"e_cores_only={e_cores_only}, compute={compute_mode})..."
    )
    os.makedirs(cache_dir, exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)

    pkg_zips: Dict[str, zipfile.ZipFile] = {}
    pkg_lock = threading.Lock()
    progress_lock = threading.Lock()
    completed_count = 0

    def _process_camo(idx: int, item: CamoTexture, work_dir: str) -> list[tuple[str, bytes]]:
        nonlocal completed_count
        _check_cancel(cancel_event)
        pin_current_thread_ecores(e_cores_only)
        vfs_rel_dds, pkg_name = item.entry, item.package
        target_w, target_h, encoding, tex_type = item.target_width, item.target_height, item.encoding, item.texture_type
        base_name = Path(vfs_rel_dds).stem
        work_tag = f"{idx:03d}_{base_name}"
        print(f"  [{idx:02d}/{len(camos):02d}] Processing {vfs_rel_dds} ({target_w}x{target_h}, {encoding}, {tex_type})...")

        im = get_camo_rgba(
            vfs_rel_dds=vfs_rel_dds,
            pkg_name=pkg_name,
            target_w=target_w,
            target_h=target_h,
            tex_type=tex_type,
            cache_dir=cache_dir,
            game_dir=game_dir,
            pkg_zips=pkg_zips,
            texconv_path=texconv_path,
            esr_path=esr_path,
            use_ai=use_ai,
            rebuild_cache=rebuild_cache,
            work_dir=work_dir,
            am_model=am_model,
            gpu_id=gpu_id,
            src_textures_dir=src_textures_dir,
            e_cores_only=e_cores_only,
            use_npu=use_npu,
            compute_mode=compute_mode,
            cpu_workers=cpu_workers,
            work_tag=work_tag,
            pkg_lock=pkg_lock,
            source_entry=item.source,
            cache_key=item.cache_key,
            cancel_event=cancel_event,
        )

        _check_cancel(cancel_event)
        total_mips = int(math.log2(max(target_w, target_h))) + 1
        dx10 = encoding.startswith("BC7_")
        fourcc = "DX10" if dx10 else encoding
        hdr_len = 148 if dx10 else 128

        def encode(image: Image.Image, levels: int, tag: str) -> bytes:
            data = _texconv_encode(image, encoding, str(levels), texconv_path, work_dir, tag,
                                   wrap=True, e_cores_only=e_cores_only, include_header=True,
                                   uniform=tex_type == "CAMO_MASK")
            header = parse_dds_header(data[:128])
            expected_mips = levels or max(image.size).bit_length()
            if ((header["width"], header["height"], header["mips"], header["fourcc"])
                    != (*image.size, expected_mips, fourcc)
                    or len(data) != header["expected_size"] + hdr_len - 128):
                raise ValueError(f"Invalid encoded camouflage texture: {vfs_rel_dds}")
            if dx10 and int.from_bytes(data[128:132], "little") != (99 if encoding.endswith("_SRGB") else 98):
                raise ValueError(f"Unexpected DXGI format for camouflage texture: {vfs_rel_dds}")
            return data

        extra_mips = max(
            max(1, target_w // max(1, item.width)),
            max(1, target_h // max(1, item.height)),
        ).bit_length() - 1
        if mark_badges and extra_mips > 0 and total_mips > extra_mips:
            ext = b""
            badged_payloads: List[bytes] = []
            for level in range(extra_mips):
                lw, lh = max(1, target_w >> level), max(1, target_h >> level)
                lvl_im = im if level == 0 else _resize_rgba_unpremultiplied(im, (lw, lh))
                stamped = stamp_camo_mip_badges(lvl_im, tex_type, level)
                enc = encode(stamped, 1, f"{work_tag}_m{level}")
                if level == 0:
                    ext = enc[128:hdr_len]
                badged_payloads.append(enc[hdr_len:])
            tail_w, tail_h = max(1, target_w >> extra_mips), max(1, target_h >> extra_mips)
            tail_im = _resize_rgba_unpremultiplied(im, (tail_w, tail_h))
            tail_payload = encode(tail_im, 0, f"{work_tag}_m{extra_mips}")[hdr_len:]
            payload = b"".join(badged_payloads) + tail_payload
        else:
            encoded = encode(im, 0, work_tag)
            ext = encoded[128:hdr_len]
            payload = encoded[hdr_len:]
        mip0_size = calc_dxt_mip_size(target_w, target_h, fourcc)
        if item.split:
            hd = build_dds_header(target_w, target_h, 1, fourcc, is_hd=True) + ext + payload[:mip0_size]
            sd = build_dds_header(max(1, target_w // 2), max(1, target_h // 2), total_mips - 1, fourcc)
            outputs = [(f"res/{item.entry}", sd + ext + payload[mip0_size:]), (f"res/{item.source}", hd)]
        else:
            header = build_dds_header(target_w, target_h, total_mips, fourcc)
            outputs = [(f"res/{item.entry}", header + ext + payload)]

        with progress_lock:
            completed_count += 1
            _emit_progress(
                progress_cb,
                {
                    "phase": "camos",
                    "current": completed_count,
                    "total": len(camos),
                    "message": f"camo: {base_name} ({target_w}x{target_h})",
                },
            )
        return outputs

    def camo_entries(work_dir: str):
        camo_iter = enumerate(camos, start=1)
        in_flight = deque()
        with ThreadPoolExecutor(max_workers=workers) as executor:
            try:
                for _ in range(workers):
                    nxt = next(camo_iter, None)
                    if nxt is None:
                        break
                    idx, item = nxt
                    in_flight.append(executor.submit(_process_camo, idx, item, work_dir))

                while in_flight:
                    _check_cancel(cancel_event)
                    future = in_flight.popleft()
                    yield from future.result()
                    nxt = next(camo_iter, None)
                    if nxt is not None:
                        idx, item = nxt
                        in_flight.append(executor.submit(_process_camo, idx, item, work_dir))
            except BaseException:
                for pending in in_flight:
                    pending.cancel()
                raise
        yield "camos-source.json", json.dumps(camo_source_signatures(camos), sort_keys=True).encode("utf-8")

    try:
        with tempfile.TemporaryDirectory(dir=out_dir) as work_dir:
            temp_archive = os.path.join(work_dir, CAMOS_WOTMOD)
            sz = write_wotmod_stored(temp_archive, camo_entries(work_dir), meta={
                "id": CAMOS_META_ID,
                "version": "1.1.0",
                "name": "4K Camouflages",
                "description": f"Seamless AI-upscaled camouflage textures.{' [MIP badges] ' + BADGE_RULES_TAG if mark_badges else ''}",
            })
            _check_cancel(cancel_event)
            replace_owned_package(temp_archive, out_path, CAMOS_META_ID)
    finally:
        for zf in pkg_zips.values():
            zf.close()
    count = sum(len(item.output_entries) for item in camos)
    print(f"[OK] Wrote {out_path} ({sz} bytes, {count} DDS files, ZIP_STORED)")
    return out_path

# ==============================================================================
# CLI Entrypoint & Cleanup
# ==============================================================================

def _ensure_game_closed() -> None:
    shadows_dir = os.path.join(DEFAULT_MOD_REPO_DIR, "shadows")
    if shadows_dir not in sys.path:
        sys.path.insert(0, shadows_dir)
    import shadow_patcher_gui

    shadow_patcher_gui.ensure_game_closed()


def replace_owned_package(staged: str, dst: str, meta_id: str) -> None:
    """Recheck ownership after the build or copy, just before publication."""
    conflict = package_owner_error(dst, meta_id)
    if conflict:
        raise ValueError(conflict)
    os.replace(staged, dst)


def atomic_copy(src: str, dst: str, *, cancel_event: Optional[threading.Event] = None,
                publish: Optional[Callable[[str, str], None]] = None) -> None:
    """Copy src over dst through a flushed temp file in dst's folder, creating that folder if needed."""
    dst_dir = os.path.dirname(os.path.abspath(dst))
    os.makedirs(dst_dir, exist_ok=True)
    fd, tmp_dst = tempfile.mkstemp(prefix=".sync_", suffix=".tmp", dir=dst_dir)
    os.close(fd)
    try:
        shutil.copyfile(src, tmp_dst)
        # Flush before the rename so a crash can't leave a renamed but truncated package.
        with open(tmp_dst, "rb+") as handle:
            handle.flush()
            os.fsync(handle.fileno())
        _check_cancel(cancel_event)
        (publish or os.replace)(tmp_dst, dst)
    finally:
        if os.path.exists(tmp_dst):
            try:
                os.unlink(tmp_dst)
            except OSError:
                pass


def remove_owned_package(directory: str, name: str, meta_id: Optional[str] = None) -> bool:
    """Delete directory/name only if its meta.xml id is `meta_id` (or any WOT G.I.M id when None)."""
    path = os.path.join(directory, validate_wotmod_name(name))
    if os.path.islink(path) or not os.path.isfile(path):
        return False
    found = wotmod_meta_id(read_wotmod_meta(path)) or ""
    owned = found == meta_id if meta_id is not None else found.startswith(OWNED_META_ID_PREFIXES)
    if not owned:
        print(f"[KEEP] {path} isn't provably a WOT G.I.M package; left in place")
        return False
    os.remove(path)
    print(f"[CLEANUP] Removed {path}")
    return True


def clean_legacy_wotmods(target_dir: str) -> List[str]:
    """Removes legacy 8K .wotmod files that carry a WOT G.I.M package id."""
    removed: List[str] = []
    if not os.path.isdir(target_dir):
        return removed
    for legacy_name in LEGACY_WOTMODS:
        try:
            if remove_owned_package(target_dir, legacy_name):
                removed.append(legacy_name)
        except OSError as err:
            print(f"[WARN] Could not remove legacy file {os.path.join(target_dir, legacy_name)}: {err}")
    return removed


def _sync_wotmod(
    src_path: str,
    wotmod_name: str,
    out_dir: str,
    no_sync: bool,
    mods_dir: str,
    cancel_event: Optional[threading.Event] = None,
    *,
    meta_id: str,
    prune_legacy: bool = True,
) -> bool:
    """Publishes a built .wotmod into the client mods folder (creating it) unless disabled.

    Never replaces a package whose meta.xml id isn't `meta_id`. Returns True when copied.
    """
    if no_sync or not mods_dir or (
            os.path.normcase(os.path.abspath(out_dir)) == os.path.normcase(os.path.abspath(mods_dir))):
        return False
    _check_cancel(cancel_event)
    dest = os.path.join(mods_dir, validate_wotmod_name(wotmod_name))
    conflict = package_owner_error(dest, meta_id)
    if conflict:
        raise ValueError(conflict)

    def publish(staged: str, target: str) -> None:
        if wotmod_meta_id(read_wotmod_meta(staged)) != meta_id:
            raise ValueError(f"{src_path} isn't the expected WOT G.I.M package")
        replace_owned_package(staged, target, meta_id)

    atomic_copy(src_path, dest, cancel_event=cancel_event, publish=publish)
    if prune_legacy:
        clean_legacy_wotmods(mods_dir)
    print(f"[SYNC] Synced to {dest}")
    return True


def patch_sync(
    game_dir: str,
    config: Dict[str, Any],
    out_dir: str = DEFAULT_OUT_DIR,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Detects active WoT patch via paths.xml, rebuilds streaming wotmod, builds only missing enabled wotmods,
    syncs all enabled wotmods to mods/<ver>/, and removes legacy & disabled managed wotmods."""
    _check_cancel(cancel_event)
    client_info = detect_client_paths(game_dir)
    if not client_info.get("valid") or not client_info.get("mods_dir"):
        raise RuntimeError(f"Invalid World of Tanks client directory: {game_dir}")

    mods_dir = client_info["mods_dir"]
    version = client_info["version"]
    active_specs = resolve_active_tank_specs(config, game_dir, include_disabled=False)
    profile = config.get("profile", "enthusiast")
    am_model = config.get("am_model", DEFAULT_AM_MODEL)
    anm_model = config.get("anm_model", DEFAULT_ANM_MODEL)
    gpu_id = int(config.get("gpu_id", 0))
    include_camos = bool(config.get("include_camos", True))
    mark_badges = bool(config.get("mark_badges", False))
    enabled_wotmods = {STREAMING_WOTMOD: STREAMING_META_ID}
    enabled_wotmods.update((spec["wotmod"], tank_meta_id(t_key)) for t_key, spec in active_specs.items())
    if include_camos:
        enabled_wotmods[CAMOS_WOTMOD] = CAMOS_META_ID
    # A foreign package in the way stops the sync before anything is built or changed.
    for w_name, meta_id in enabled_wotmods.items():
        conflict = package_owner_error(os.path.join(mods_dir, w_name), meta_id)
        if conflict:
            raise ValueError(conflict)
    _ensure_game_closed()
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(mods_dir, exist_ok=True)

    built: List[str] = []
    synced: List[str] = []
    removed: List[str] = []

    print(f"\n[PATCH SYNC] Target WoT v{version} ({mods_dir})")
    _emit_progress(progress_cb, {"phase": "patch_sync", "current": 0, "total": 4, "message": f"Syncing for WoT v{version}"})

    # 1. Always rebuild streaming wotmod against active patch & companion mods
    s_out = os.path.join(out_dir, STREAMING_WOTMOD)
    build_streaming_wotmod(
        game_dir=game_dir,
        out_path=s_out,
        profile=profile,
        mods_dir=mods_dir,
        tank_specs=active_specs,
        progress_cb=progress_cb,
        cancel_event=cancel_event,
    )
    built.append(STREAMING_WOTMOD)

    # 2. Ensure all enabled tank .wotmods exist in out_dir (build only missing ones)
    for t_key, spec in active_specs.items():
        _check_cancel(cancel_event)
        w_name = spec["wotmod"]
        w_path = os.path.join(out_dir, w_name)
        if not os.path.isfile(w_path):
            print(f"[PATCH SYNC] Missing {w_name} in {out_dir}; building...")
            build_texture_wotmod(
                tank_key=t_key,
                game_dir=game_dir,
                out_dir=out_dir,
                use_ai=True,
                mark_badges=mark_badges,
                rebuild_cache=False,
                am_model=am_model,
                anm_model=anm_model,
                gpu_id=gpu_id,
                tank_spec=spec,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
            )
            built.append(w_name)

    if include_camos:
        _check_cancel(cancel_event)
        c_path = os.path.join(out_dir, CAMOS_WOTMOD)
        if not os.path.isfile(c_path):
            print(f"[PATCH SYNC] Missing {CAMOS_WOTMOD} in {out_dir}; building...")
            build_camos_wotmod(
                game_dir=game_dir,
                out_dir=out_dir,
                use_ai=True,
                rebuild_cache=False,
                am_model=am_model,
                gpu_id=gpu_id,
                progress_cb=progress_cb,
                cancel_event=cancel_event,
            )
            built.append(CAMOS_WOTMOD)

    # 3. Copy enabled wotmods to mods/<ver>/
    _check_cancel(cancel_event)
    _emit_progress(progress_cb, {"phase": "patch_sync", "current": 2, "total": 4, "message": f"Copying mods to {mods_dir}"})
    for w_name, meta_id in enabled_wotmods.items():
        _ensure_game_closed()
        if _sync_wotmod(os.path.join(out_dir, w_name), w_name, out_dir, False, mods_dir, cancel_event,
                        meta_id=meta_id, prune_legacy=False):
            synced.append(w_name)

    # 4. Remove legacy and disabled managed wotmods from mods/<ver>/, but only provably ours
    _check_cancel(cancel_event)
    _emit_progress(progress_cb, {"phase": "patch_sync", "current": 3, "total": 4, "message": "Cleaning legacy & disabled mods"})
    _ensure_game_closed()
    clean_legacy_wotmods(out_dir)
    package_names = tank_package_names(config.get("tanks", []))
    retired: Dict[str, Optional[str]] = dict.fromkeys(LEGACY_WOTMODS)
    for entry in config.get("tanks", []):
        if not entry.get("enabled", True) and entry.get("key") in package_names:
            retired[package_names[entry["key"]]] = tank_meta_id(entry["key"])
    if not include_camos:
        retired[CAMOS_WOTMOD] = CAMOS_META_ID
    enabled_low = {name.casefold() for name in enabled_wotmods}

    for w_name, meta_id in sorted(retired.items()):
        if w_name.casefold() in enabled_low:
            continue
        try:
            if remove_owned_package(mods_dir, w_name, meta_id):
                removed.append(w_name)
        except OSError as err:
            print(f"[WARN] Could not remove {os.path.join(mods_dir, w_name)}: {err}")

    _emit_progress(progress_cb, {"phase": "patch_sync", "current": 4, "total": 4, "message": f"Patch sync complete (v{version})"})
    return {
        "ok": True,
        "version": version,
        "mods_dir": mods_dir,
        "built": built,
        "synced": synced,
        "removed": removed,
    }


def main():
    parser = argparse.ArgumentParser(description="World of Tanks 4K Mod Suite Unified Builder")
    parser.add_argument("--all", action="store_true", help="Build streaming, tank texture, and camo wotmods")
    parser.add_argument("--streaming", action="store_true", help=f"Build {STREAMING_WOTMOD}")
    parser.add_argument("--textures", action="store_true", help="Build texture wotmod(s)")
    parser.add_argument("--patch-sync", action="store_true", help="Rebuild streaming mod, build missing enabled mods, and sync to active WoT patch")
    parser.add_argument("--config", default=None, help=f"Path to config.json (default: {DEFAULT_CONFIG_PATH})")
    parser.add_argument(
        "--tank",
        default="all",
        help="Specify tank key, 'camos', or 'all' to build textures for (default: all)",
    )
    parser.add_argument("--mark", action="store_true", help="Stamp MIP level resolution badges (default: clean unmarked)")
    parser.add_argument("--no-ai", action="store_true", help="Disable Real-ESRGAN and fall back to Lanczos")
    parser.add_argument("--rebuild-cache", action="store_true", help="Ignore existing AI upscaled PNG cache")
    parser.add_argument("--am-model", default=None, help=f"Upscale model for _AM albedo textures (default: {DEFAULT_AM_MODEL})")
    parser.add_argument("--anm-model", default=None, help=f"Upscale model for _ANM normal textures (default: {DEFAULT_ANM_MODEL})")
    parser.add_argument("--gpu-id", type=int, default=None, help="Vulkan GPU device index for Real-ESRGAN (default: from config or 0)")
    parser.add_argument("--game-dir", default=None, help="World of Tanks game installation directory")
    parser.add_argument("--out-dir", default=DEFAULT_OUT_DIR, help="Directory to save generated .wotmod files")
    parser.add_argument("--no-sync", action="store_true", help="Do not copy output wotmods to game client directory")
    parser.add_argument("--all-cores", action="store_true", help="Use all CPU cores instead of pinning workers to E-cores")
    parser.add_argument("--no-npu", action="store_true", help="Disable OpenVINO NPU/iGPU upscaling and use NCNN Vulkan")
    parser.add_argument(
        "--compute-mode",
        choices=["gpu+npu", "npu", "gpu"],
        default="gpu+npu",
        help="OpenVINO compute target for AI upscaling (default: gpu+npu)",
    )
    parser.add_argument("--workers", type=int, default=0, help="Number of CPU worker threads (0 = auto)")
    parser.add_argument(
        "--profile",
        choices=["enthusiast", "midrange"],
        default=None,
        help="VRAM streaming budget profile (default: from config or enthusiast)",
    )
    args = parser.parse_args()

    e_cores_only = not args.all_cores
    use_npu = not args.no_npu
    compute_mode = args.compute_mode
    cpu_workers = max(0, args.workers)

    if not (args.all or args.streaming or args.textures or args.patch_sync):
        parser.print_help()
        sys.exit(1)
    if args.patch_sync and args.no_sync:
        parser.error("--patch-sync installs into the game, so it can't be used with --no-sync")

    cfg_path = args.config or DEFAULT_CONFIG_PATH
    config = load_config(cfg_path) if (args.config or os.path.isfile(cfg_path)) else None

    game_dir = args.game_dir or (config.get("game_dir") if config else None) or DEFAULT_GAME_DIR
    profile = args.profile or (config.get("profile") if config else None) or "enthusiast"
    am_model = args.am_model or (config.get("am_model") if config else None) or DEFAULT_AM_MODEL
    anm_model = args.anm_model or (config.get("anm_model") if config else None) or DEFAULT_ANM_MODEL
    gpu_id = args.gpu_id if args.gpu_id is not None else int(config.get("gpu_id", 0) if config else 0)
    mark_badges = args.mark or (bool(config.get("mark_badges", False)) if config and not args.mark else False)

    with mutation_lock(game_dir, args.out_dir):
        remove_stale_build_temp_files(args.out_dir)
        if args.patch_sync:
            cfg_for_sync = config if config is not None else load_config(cfg_path)
            cfg_for_sync["game_dir"] = game_dir
            cfg_for_sync["profile"] = profile
            cfg_for_sync["am_model"] = am_model
            cfg_for_sync["anm_model"] = anm_model
            cfg_for_sync["gpu_id"] = gpu_id
            patch_sync(game_dir=game_dir, config=cfg_for_sync, out_dir=args.out_dir)
            print("\n[SUCCESS] Patch sync completed successfully.")
            return

        client_info = detect_client_paths(game_dir)
        mods_dir = client_info["mods_dir"] if client_info.get("mods_dir") else os.path.join(game_dir, "mods", detect_wot_version(game_dir))
        active_specs = resolve_active_tank_specs(config, game_dir, include_disabled=False)
        all_specs = resolve_active_tank_specs(config, game_dir, include_disabled=True)

        os.makedirs(args.out_dir, exist_ok=True)
        clean_legacy_wotmods(args.out_dir)

        def sync(src: str, name: str, meta_id: str) -> None:
            if not args.no_sync:
                _ensure_game_closed()
            _sync_wotmod(src, name, args.out_dir, args.no_sync, mods_dir=mods_dir, meta_id=meta_id)

        if args.all or args.streaming:
            s_out = os.path.join(args.out_dir, STREAMING_WOTMOD)
            build_streaming_wotmod(
                game_dir=game_dir,
                out_path=s_out,
                profile=profile,
                mods_dir=mods_dir,
                tank_specs=active_specs,
            )
            sync(s_out, STREAMING_WOTMOD, STREAMING_META_ID)

        if args.all or args.textures:
            include_camos = bool(config.get("include_camos", True)) if config else True
            if args.tank == "all":
                tanks_to_build = list(active_specs.keys())
                build_camos = include_camos
            elif args.tank == "camos":
                tanks_to_build = []
                build_camos = True
            else:
                if args.tank not in all_specs:
                    raise SystemExit(f"Unknown tank key: {args.tank}. Available: {', '.join(sorted(all_specs.keys()))}")
                tanks_to_build = [args.tank]
                build_camos = False

            for t_key in tanks_to_build:
                spec = all_specs[t_key]
                t_out = build_texture_wotmod(
                    tank_key=t_key,
                    game_dir=game_dir,
                    out_dir=args.out_dir,
                    use_ai=not args.no_ai,
                    mark_badges=mark_badges,
                    rebuild_cache=args.rebuild_cache,
                    am_model=am_model,
                    anm_model=anm_model,
                    gpu_id=gpu_id,
                    tank_spec=spec,
                    e_cores_only=e_cores_only,
                    use_npu=use_npu,
                    compute_mode=compute_mode,
                    cpu_workers=cpu_workers,
                )
                sync(t_out, spec["wotmod"], tank_meta_id(t_key))

            if build_camos:
                c_out = build_camos_wotmod(
                    game_dir=game_dir,
                    out_dir=args.out_dir,
                    use_ai=not args.no_ai,
                    rebuild_cache=args.rebuild_cache,
                    am_model=am_model,
                    gpu_id=gpu_id,
                    e_cores_only=e_cores_only,
                    use_npu=use_npu,
                    compute_mode=compute_mode,
                    cpu_workers=cpu_workers,
                )
                sync(c_out, CAMOS_WOTMOD, CAMOS_META_ID)

        print("\n[SUCCESS] Build operations completed successfully.")


if __name__ == "__main__":
    main()
