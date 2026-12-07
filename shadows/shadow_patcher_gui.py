"""TankPort for WoT EU — Lesta quality-of-life and visual ports."""

from __future__ import annotations

import argparse
import math
import queue
import threading
from dataclasses import dataclass, replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tempfile import TemporaryDirectory
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from build import (
    CLIENT_VERSION,
    DEFAULT_CLIENT,
    EFFECT_SPECS,
    MOD_DIRECTORY,
    MOD_NAME,
    PROJECT_DIR,
    PROFILE_STATE,
    ModPackageIndex,
    active_effects,
    check_client,
    index_mod_packages,
    make_mod,
    scan_resource_conflicts,
    validate_mod_package,
    write_atomic,
)
from resource_probe import MOD_RESOURCE
from profile_transaction import ProfileTransaction, profile_lock, read_file
from proxy.build_proxy import verify_proxy_pe
from patch_water_effects import (
    TRACKSLIP_WOTMOD_MEMBER,
    verified_water_package,
)
from patch_xml_optimizations import (
    ENGINE_BACKUP,
    FRAME_PACING_LOADRATE,
    FRAME_PACING_PRECACHE,
    STREAMING_MODES,
    STREAMING_BACKUP,
    STREAMING_PRECACHE_DEFAULT,
    TDL_PKG_MEMBER,
    TERRAIN2_PKG_MEMBER,
    build_layered_tdl_bytes,
    build_visual_xml_wotmod,
    frame_pacing_is_active,
    has_4k_texture_mods,
    has_tankport_tdl_rules,
    inspect_engine_config,
    inspect_streaming_config,
    patch_engine_config,
    patch_streaming_config,
    restore_engine_config,
    restore_streaming_config,
    verify_visual_wotmod_bytes,
)

MOD_FOLDER = Path("mods") / MOD_DIRECTORY
MOD_REL_PATH = MOD_FOLDER / MOD_NAME
WATER_MOD_REL_PATH = MOD_FOLDER / "zz_eu_all_tanks_water_effects.wotmod"
VISUAL_MOD_REL_PATH = MOD_FOLDER / "zz_eu_visual_optimizations.wotmod"
LOOSE_TDL_REL_PATH = Path("res_mods") / MOD_DIRECTORY / TDL_PKG_MEMBER
LOOSE_TDL_HASH = PROFILE_STATE / "texture_detail_levels.sha256"
DIST_WOTMOD = PROJECT_DIR / "dist" / MOD_NAME
DIST_WATER_WOTMOD = PROJECT_DIR / "dist" / WATER_MOD_REL_PATH.name
DIST_VISUAL_WOTMOD = PROJECT_DIR / "dist" / VISUAL_MOD_REL_PATH.name
DIST_PROXY_DLL = PROJECT_DIR / "dist/proxy/d3d11.dll"
DIST_PROXY_INI = PROJECT_DIR / "dist/proxy/eu_shadow_proxy.ini"
LEGACY_PROXY_SHA256 = {
    "8555786bccb30ed5d490b44fc1e853e3251e46166301e1aaea47ee545858311d",
    "be4bbbe7aa3ef8e4e76658857996d401ac1e545d6c2e27b424d581a991932c0c",
    "5bbd662ed3220f4b4c9d654aa2b2036a95b113f15b9f36964a7ceee1960678aa",
    "e7edcd1506daa8a6d8d09d25617c78bd93ab3c694f7820ce061f652d749b059f",
    "fe7c655a2b7315cc7d3a9d1e9241580f14019d500c805f896340a5d409d82cc9",
    "141e71cc54984ebe36476d1293a9177d2afaa55b2393925dc8161d3226ef4427",
    "751475d40df46e4ec9fa3837d6c9615fe83be436d5a89462038be12d58a3c02b",
    "23480dfe370c1cfc0f0fec5a13969bbf42b1e9dc828168023e1d311ef9d7ebe8",
}
STOCK_EXE_SHA256 = "19719934fe1a737ce6dca8a88f5f9dac3bb15cc899fa900f1683d1310a0fdcaf"
EXE_REL_PATH = Path("win64/WorldOfTanks.exe")
EXE_BACKUP = PROFILE_STATE / "WorldOfTanks.exe.bak"
DLL_REL_PATH = Path("win64/d3d11.dll")
INI_REL_PATH = Path("win64/eu_shadow_proxy.ini")
ENGINE_REL_PATH = Path("res/engine_config.xml")
STREAMING_REL_PATH = Path("res/streaming_config.xml")
MANAGED_FILES = {
    EXE_REL_PATH, EXE_BACKUP, DLL_REL_PATH, INI_REL_PATH,
    ENGINE_REL_PATH, ENGINE_BACKUP, STREAMING_REL_PATH, STREAMING_BACKUP,
    MOD_REL_PATH, WATER_MOD_REL_PATH, VISUAL_MOD_REL_PATH, LOOSE_TDL_REL_PATH, LOOSE_TDL_HASH,
}
WATER_RESOURCES = {TRACKSLIP_WOTMOD_MEMBER}
TEXTURE_RESOURCE = f"res/{TDL_PKG_MEMBER}"
TERRAIN_RESOURCE = f"res/{TERRAIN2_PKG_MEMBER}"
VISUAL_RESOURCES = {TEXTURE_RESOURCE, TERRAIN_RESOURCE}
UNIVERSAL_ATLAS_SCALES = (2, 3, 4)

# Verified file offsets in EU 2.4.2.1 #1011 (build 2672068) win64/WorldOfTanks.exe
OFF_PATCH_A1 = 0x2AC8648  # RVA 0x2ac9248, 21 bytes: mov [rbp+0x20/24/28], 1.5f/1.5f/1.0f
STOCK_PATCH_A1 = bytes.fromhex("c745200000c03fc745240000c03fc745280000803f")

OFF_LEGACY_A2 = 0x2ABEAD1  # RVA 0x2abf6d1 (must remain stock so ASM static shadows are untouched)
STOCK_LEGACY_A2 = bytes.fromhex("0f28c4c3" + "cc" * 11)
LEGACY_A2_TAIL = bytes.fromhex("660f6ec0f30f58c4c3cc")

OFF_PATCH_A2_HOOK = 0x2AC8678  # RVA 0x2ac9278 (8 bytes: mov rbx, [rbp-0x80]; movss [rbx], xmm0)
STOCK_PATCH_A2_HOOK = bytes.fromhex("488b5d80f30f1103")
PATCHED_PATCH_A2_HOOK = bytes.fromhex("e95303d700909090")  # jmp 0x38395d0; nop; nop; nop

OFF_PATCH_A2_CAVE = 0x38389D0  # RVA 0x38395d0 (26 bytes in .text trailing slack)
STOCK_PATCH_A2_CAVE = bytes(26)
PATCHED_A2_CAVE_TAIL = bytes.fromhex("660f6ec8f30f58c1488b5d80f30f1103e996fc28ff")

OFF_PATCH_B = (0x2AC5E09, 0x2AC5E59, 0x2AC8490)  # RVAs 0x2ac6a09, 0x2ac6a59, 0x2ac9090
STOCK_PATCH_B = bytes.fromhex("480f42c8")  # cmovb rcx, rax
PATCHED_PATCH_B = bytes.fromhex("0f1f4000")  # nop dword ptr [rax]

# DynamicShadows preset table: RVA 0x3b9a910 + p*0x38, +0x0c..+0x1b (16 bytes)
OFF_PATCH_C = (0x3B99310, 0x3B99348, 0x3B99380)
STOCK_PATCH_C_01 = struct.pack("<4f", 70.0, 12.0, 0.6, 0.4)
STOCK_PATCH_C_2 = struct.pack("<4f", 70.0, 0.0, 0.6, 0.4)
PATCHED_LAMBDA0 = 0.82
PATCHED_LAMBDA1 = 0.68
# The EU split routine at RVA 0x2ae1690 mixes linear and logarithmic depth.
# Lower weights move the calculated interior splits away from the camera.
EXTENDED_DETAIL_LAMBDAS = (PATCHED_LAMBDA0, 0.56)
PREVIOUS_DETAIL_LAMBDAS = (0.70, 0.56)
# The lambdas above were tuned at this far plane. Farther distances re-solve them
# so the first split stays at the same metres: only the outer cascades stretch.
SPLIT_REFERENCE_DISTANCE = 240.0
_SPLIT_NEAR, _SPLIT_CASCADES = 0.5, 4  # result varies < 0.005 over near 0.1-2 m, 3-4 cascades


def split_lambdas(distance: float, extended: bool) -> tuple[float, float]:
    """Patch C lambdas that keep the 240 m split-1 distance (split_i = l*log + (1-l)*lin)."""
    def splits(far: float) -> tuple[float, float]:
        return (_SPLIT_NEAR * (far / _SPLIT_NEAR) ** (1.0 / _SPLIT_CASCADES),
                _SPLIT_NEAR + (far - _SPLIT_NEAR) / _SPLIT_CASCADES)

    ref_log, ref_lin = splits(SPLIT_REFERENCE_DISTANCE)
    log_s, lin_s = splits(distance)
    pair = EXTENDED_DETAIL_LAMBDAS if extended else (PATCHED_LAMBDA0, PATCHED_LAMBDA1)
    return tuple(  # type: ignore[return-value]
        round(min(max((lam * ref_log + (1.0 - lam) * ref_lin - lin_s) / (log_s - lin_s), 0.0), 0.99), 4)
        for lam in pair
    )

TARGET_SHADOW_FOCUS_RANGE = 28.0
TARGET_SHADOW_FOCUS_PADDING = 3.0
# With Patch B active, both calls already use the configured dynamic shadow distance.
# Reuse their unused environment-cap setup for the first-split check. Keep all
# branches within the original function so its unwind information still applies.
SHADOW_FOCUS_PATCHES = (
    # Read the camera-target cutoff directly instead of scaling it by the map cap.
    (0x2AC5B5E, bytes.fromhex("f30f5905ca55b701"), bytes.fromhex("f30f1005ca55b701")),
    (0x4639F30, struct.pack("<2f", 12.0, 0.5),
     struct.pack("<2f", TARGET_SHADOW_FOCUS_RANGE, TARGET_SHADOW_FOCUS_PADDING)),
    # Alternate camera path bypasses the new first-split check.
    (0x2AC5DD2, bytes.fromhex("755f"), bytes.fromhex("756c")),
    # Fall through to the existing far-plane setup. On return from the split
    # calculator, enter here to check that a second split actually exists.
    (0x2AC5DE4, bytes.fromhex("f30f104360488d43600f2f4324"),
     bytes.fromhex("eb0b 83bb4c01000002 7243 eb43")),
    # Extend the first split only if the target plus its padding fits before
    # the second split. Keep the calculated split when it already reaches farther.
    (0x2AC5E26, bytes.fromhex("410f2ff2764af30f117544eb43 f30f104360488d43600f2f4324"),
     bytes.fromhex("ebbe f30f5f7544 f30f117544 eb42 f30f104548 0f2fc6 7638 ebe8")),
)

OFF_PATCH_D_MAIN = 0x3B99428
STOCK_PATCH_D_MAIN = struct.pack("<IIfIIf", 1, 256, 100.0, 0, 0, 0.0)
PATCHED_PATCH_D_MAIN = struct.pack("<IIfIIf", 1, 256, 150.0, 1, 256, 100.0)
OFF_PATCH_D_STEP = 0x3B99468
STOCK_PATCH_D_STEP = struct.pack("<5I", 0, 1, 1, 3, 3)
PATCHED_PATCH_D_STEP = struct.pack("<5I", 0, 0, 1, 3, 3)

OFF_PATCH_E_ASM = 0x4639950
STOCK_PATCH_E_ASM = struct.pack(
    "<9I9I9I",
    20, 70, 8, 767, 400, 1600, 9, 65282, 0x01010102,
    20, 70, 8, 65535, 400, 1600, 9, 65282, 0x01000101,
    20, 70, 8, 65281, 400, 1600, 9, 65282, 0x01000101,
)
PATCHED_PATCH_E_ASM = struct.pack(
    "<9I9I9I",
    20, 70, 8, 767, 400, 1600, 9, 65282, 0x01010104,
    20, 70, 8, 767, 400, 1600, 9, 65282, 0x01010102,
    20, 70, 8, 767, 400, 1600, 9, 65282, 0x01010102,
)


@dataclass
class ProxySettings:
    enabled: bool = True
    binary_patch: bool = True
    patch_disk: bool = True
    atlas_scale: int = 3
    tree_atlas_scale: int = 2
    upgrade_depth32: bool = True
    depth_bias_scale: float = -1.0
    slope_bias_scale: float = 0.20
    caster_bias_scale: float = 0.20
    caster_fixed_bias_cancel: float = 0.0001
    dynamic_shadow_distance: float = 300.0
    tree_shadow_distance: float = 50.0
    max_frame_latency: int = 2
    volumetric_godrays: bool = True
    asm_static_shadows: bool = True
    upgrade_asm_depth32: bool = True
    optimize_engine_config: bool | None = None
    streaming_mode: str | None = None
    frame_pacing: bool = False
    wrap_all_callers: bool = False
    p_cores_only: bool = False
    log_level: int = 1
    use_wotmod: bool = True
    use_water_mod: bool = True
    use_visual_mod: bool = True
    use_ss_shadows: bool = False
    universal_shadow_patch: bool = True
    extend_shadow_detail: bool = False
    universal_atlas: bool = False


@dataclass
class BinaryInspection:
    state: str  # "STOCK", "CASTER_ONLY", "SHADOWS_ONLY", "VISUALS_ONLY", "PATCHED", "PARTIAL", "MISMATCH", "MISSING"
    details: str
    dynamic_dist: float | None = None
    tree_dist: float | None = None
    caster_bias_scale: float | None = None
    caster_fixed_cancel: float | None = None
    godrays_patched: bool = False
    asm_patched: bool = False
    extended_shadow_detail: bool = False
    target_shadow_focus: bool = False


def _clamp_float(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


def _clamp_int(val: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(val)))


def is_wot_running() -> bool:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq WorldOfTanks.exe", "/NH"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
            check=False,
        )
    except OSError as error:
        raise RuntimeError("Could not check whether World of Tanks is running") from error
    if res.returncode:
        raise RuntimeError("Could not check whether World of Tanks is running")
    return "worldoftanks.exe" in (res.stdout or "").lower()


def _file_sha256(path: Path) -> str:
    h = sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def inspect_exe_binary(exe_path: Path) -> BinaryInspection:
    if not exe_path.is_file():
        return BinaryInspection("MISSING", f"Not found: {exe_path}")

    size = exe_path.stat().st_size
    if size < OFF_PATCH_E_ASM + len(STOCK_PATCH_E_ASM):
        return BinaryInspection("MISMATCH", f"Unexpected executable size ({size} bytes)")

    with exe_path.open("rb") as f:
        f.seek(OFF_PATCH_A1)
        a1 = f.read(21)
        f.seek(OFF_LEGACY_A2)
        legacy_a2 = f.read(15)
        f.seek(OFF_PATCH_A2_HOOK)
        a2_hook = f.read(8)
        f.seek(OFF_PATCH_A2_CAVE)
        a2_cave = f.read(26)
        bs = []
        for off in OFF_PATCH_B:
            f.seek(off)
            bs.append(f.read(4))
        cs = []
        for off in OFF_PATCH_C:
            f.seek(off)
            cs.append(f.read(0x20))
        focus_blocks = []
        for offset, stock, _ in SHADOW_FOCUS_PATCHES:
            f.seek(offset)
            focus_blocks.append(f.read(len(stock)))
        f.seek(OFF_PATCH_D_MAIN)
        d_main = f.read(len(STOCK_PATCH_D_MAIN))
        f.seek(OFF_PATCH_D_STEP)
        d_step = f.read(len(STOCK_PATCH_D_STEP))
        f.seek(OFF_PATCH_E_ASM)
        e_asm = f.read(len(STOCK_PATCH_E_ASM))

    a1_stock = a1 == STOCK_PATCH_A1
    a1_patched = (
        len(a1) == 21
        and a1[0:3] == b"\xc7\x45\x20"
        and a1[7:10] == b"\xc7\x45\x24"
        and a1[14:17] == b"\xc7\x45\x28"
        and not a1_stock
    )
    if not (a1_stock or a1_patched):
        return BinaryInspection("MISMATCH", f"Patch A1 signature mismatch at 0x{OFF_PATCH_A1:x}")

    legacy_a2_stock = legacy_a2 == STOCK_LEGACY_A2
    legacy_a2_old = len(legacy_a2) == 15 and legacy_a2[0] == 0xB8 and legacy_a2[5:15] == LEGACY_A2_TAIL
    if not (legacy_a2_stock or legacy_a2_old):
        return BinaryInspection("MISMATCH", f"Patch A2 signature mismatch at 0x{OFF_LEGACY_A2:x}")

    a2_hook_stock = a2_hook == STOCK_PATCH_A2_HOOK
    a2_hook_patched = a2_hook == PATCHED_PATCH_A2_HOOK
    if not (a2_hook_stock or a2_hook_patched):
        return BinaryInspection("MISMATCH", f"Trampoline hook mismatch at 0x{OFF_PATCH_A2_HOOK:x}")

    a2_cave_stock = a2_cave == STOCK_PATCH_A2_CAVE
    a2_cave_patched = len(a2_cave) == 26 and a2_cave[0] == 0xB8 and a2_cave[5:26] == PATCHED_A2_CAVE_TAIL
    if not (a2_cave_stock or a2_cave_patched):
        return BinaryInspection("MISMATCH", f"Trampoline cave mismatch at 0x{OFF_PATCH_A2_CAVE:x}")

    b_stock = all(b == STOCK_PATCH_B for b in bs)
    b_patched = all(b == PATCHED_PATCH_B for b in bs)
    if not (b_stock or b_patched or all(b in (STOCK_PATCH_B, PATCHED_PATCH_B) for b in bs)):
        return BinaryInspection("MISMATCH", "Patch B signature mismatch (100m cap CMOVB)")

    c0_flag = struct.unpack_from("<I", cs[0], 0)[0]
    c1_flag = struct.unpack_from("<I", cs[1], 0)[0]
    c2_flag = struct.unpack_from("<I", cs[2], 0)[0]
    if (c0_flag, c1_flag, c2_flag) != (1, 1, 1):
        return BinaryInspection("MISMATCH", "Patch C preset table header mismatch")

    c0_vals = struct.unpack_from("<4f", cs[0], 0x0C)
    c2_vals = struct.unpack_from("<4f", cs[2], 0x0C)
    c_stock = (
        cs[0][0x0C:0x1C] == STOCK_PATCH_C_01
        and cs[1][0x0C:0x1C] == STOCK_PATCH_C_01
        and cs[2][0x0C:0x1C] == STOCK_PATCH_C_2
    )
    extended_shadow_detail = cs[0][0x14:0x1C] in (
        struct.pack("<2f", *split_lambdas(c0_vals[0], True)),
        struct.pack("<2f", *EXTENDED_DETAIL_LAMBDAS),
        struct.pack("<2f", *PREVIOUS_DETAIL_LAMBDAS),
    )
    standard_splits = any(
        abs(c0_vals[2] - l0) < 0.01 and abs(c0_vals[3] - l1) < 0.01
        for l0, l1 in (split_lambdas(c0_vals[0], False), (PATCHED_LAMBDA0, PATCHED_LAMBDA1))
    )
    c_patched = (
        not c_stock
        and 70.0 <= c0_vals[0] <= 600.0
        and 12.0 <= c0_vals[1] <= 150.0
        and (standard_splits or extended_shadow_detail)
        and cs[1][0x0C:0x1C] == cs[0][0x0C:0x1C]
        and abs(c2_vals[0] - c0_vals[0]) < 0.01
        and c2_vals[1] == 0.0
        and (not extended_shadow_detail or cs[2][0x14:0x1C] == cs[0][0x14:0x1C])
    )
    if not (c_stock or c_patched):
        return BinaryInspection("MISMATCH", "Patch C preset values unrecognized")

    focus_stock = all(data == patch[1] for data, patch in zip(focus_blocks, SHADOW_FOCUS_PATCHES, strict=True))
    focus_patched = all(data == patch[2] for data, patch in zip(focus_blocks, SHADOW_FOCUS_PATCHES, strict=True))
    if not (focus_stock or (focus_patched and b_patched and c_patched and extended_shadow_detail)):
        return BinaryInspection("MISMATCH", "Camera-target shadow split patch is unrecognized")

    d_main_stock = d_main == STOCK_PATCH_D_MAIN
    d_main_patched = d_main == PATCHED_PATCH_D_MAIN
    if not (d_main_stock or d_main_patched):
        return BinaryInspection("MISMATCH", f"Patch D godray table mismatch at 0x{OFF_PATCH_D_MAIN:x}")

    d_step_stock = d_step == STOCK_PATCH_D_STEP
    d_step_patched = d_step == PATCHED_PATCH_D_STEP
    if not (d_step_stock or d_step_patched):
        return BinaryInspection("MISMATCH", f"Patch D godray step table mismatch at 0x{OFF_PATCH_D_STEP:x}")

    d_stock = d_main_stock and d_step_stock
    d_patched = d_main_patched and d_step_patched
    d_valid = d_stock or d_patched

    e_stock = e_asm == STOCK_PATCH_E_ASM
    e_patched = e_asm == PATCHED_PATCH_E_ASM
    if not (e_stock or e_patched):
        return BinaryInspection("MISMATCH", f"Patch E ASM table mismatch at 0x{OFF_PATCH_E_ASM:x}")

    caster_scale = struct.unpack_from("<f", a1, 17)[0]
    if a2_cave_patched:
        neg_cancel = struct.unpack_from("<f", a2_cave, 1)[0]
        fixed_cancel = round(-neg_cancel, 6)
    elif legacy_a2_old:
        neg_cancel = struct.unpack_from("<f", legacy_a2, 1)[0]
        fixed_cancel = round(-neg_cancel, 6)
    else:
        fixed_cancel = 0.0

    godray_label = "RU" if d_patched else ("Partial" if not d_stock else "Stock")
    asm_label = "RU" if e_patched else "Stock"

    if a1_stock and legacy_a2_stock and a2_hook_stock and a2_cave_stock and b_stock and c_stock and d_stock and e_stock:
        return BinaryInspection(
            "STOCK",
            "All offsets (A-E) match stock EU 2.4.2.1 #1011",
            dynamic_dist=70.0,
            tree_dist=12.0,
            caster_bias_scale=1.0,
            caster_fixed_cancel=0.0,
            godrays_patched=False,
            asm_patched=False,
        )
    caster_stock = a1_stock and legacy_a2_stock and a2_hook_stock and a2_cave_stock
    caster_patched = a1_patched and legacy_a2_stock and a2_hook_patched and a2_cave_patched
    if caster_patched and b_stock and c_stock and d_valid:
        return BinaryInspection(
            "CASTER_ONLY" if d_stock and e_stock else "PATCHED",
            f"CasterScale={caster_scale:.2f}, FixedCancel={fixed_cancel:.6f}, stock distances"
            + ("" if d_stock and e_stock else f", Godrays={godray_label}, ASM={asm_label}"),
            dynamic_dist=70.0, tree_dist=12.0, caster_bias_scale=round(caster_scale, 4),
            caster_fixed_cancel=fixed_cancel,
            godrays_patched=d_patched,
            asm_patched=e_patched,
        )
    if b_patched and c_patched and d_valid and (caster_patched or caster_stock):
        return BinaryInspection(
            "SHADOWS_ONLY" if d_stock and e_stock else "PATCHED",
            f"CasterScale={caster_scale:.2f}, FixedCancel={fixed_cancel:.6f}, "
            f"MaxDist={c0_vals[0]:.1f}m, TreeDist={c0_vals[1]:.1f}m, "
            f"Godrays={godray_label}, ASM={asm_label}"
            + (", Detailed shadow range extended" if extended_shadow_detail else "")
            + (f", Camera-target focus={TARGET_SHADOW_FOCUS_RANGE:g}m" if focus_patched else ""),
            dynamic_dist=c0_vals[0],
            tree_dist=c0_vals[1],
            caster_bias_scale=round(caster_scale, 4),
            caster_fixed_cancel=fixed_cancel,
            godrays_patched=d_patched,
            asm_patched=e_patched,
            extended_shadow_detail=extended_shadow_detail,
            target_shadow_focus=focus_patched,
        )
    if caster_stock and b_stock and c_stock and d_valid and (d_patched or e_patched):
        return BinaryInspection(
            "VISUALS_ONLY",
            f"Stock distances, Godrays={godray_label}, ASM={asm_label}",
            dynamic_dist=70.0,
            tree_dist=12.0,
            caster_bias_scale=1.0,
            caster_fixed_cancel=0.0,
            godrays_patched=d_patched,
            asm_patched=e_patched,
        )
    a2_trampoline_patched = a2_hook_patched and a2_cave_patched
    legacy_note = ", LegacyA2=NEEDS_HEAL (0x2ab3ff1)" if legacy_a2_old else ""
    return BinaryInspection(
        "PARTIAL",
        f"Mixed state (A1={a1_patched}, A2Trampoline={a2_trampoline_patched}, B={b_patched}, C={c_patched}, "
        f"Godrays={godray_label}, ASM={asm_label}{legacy_note})",
        dynamic_dist=c0_vals[0],
        tree_dist=c0_vals[1],
        caster_bias_scale=round(caster_scale, 4),
        caster_fixed_cancel=fixed_cancel,
        godrays_patched=d_patched,
        asm_patched=e_patched,
    )


def load_ini(ini_path: Path) -> ProxySettings:
    s = ProxySettings()
    if not ini_path.is_file():
        return s
    kv: dict[str, str] = {}
    in_section = False
    for raw_line in ini_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith((";", "#")):
            continue
        if line.startswith("[") and line.endswith("]"):
            in_section = line[1:-1].strip().lower() == "shadowproxy"
            continue
        if in_section and "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip().lower()] = v.strip()

    def _bool(key: str, default: bool) -> bool:
        val = kv.get(key.lower())
        if val is None:
            return default
        try:
            return int(val) != 0
        except ValueError:
            return val.lower() in ("true", "yes", "on")

    def _int(key: str, default: int, lo: int, hi: int) -> int:
        val = kv.get(key.lower())
        if val is None:
            return default
        try:
            return _clamp_int(int(float(val)), lo, hi)
        except ValueError:
            return default

    def _float(key: str, default: float, lo: float, hi: float) -> float:
        val = kv.get(key.lower())
        if val is None:
            return default
        try:
            parsed = float(val)
        except ValueError:
            return default
        return _clamp_float(parsed, lo, hi) if math.isfinite(parsed) else default

    s.enabled = _bool("Enabled", s.enabled)
    s.binary_patch = _bool("BinaryPatch", s.binary_patch)
    s.atlas_scale = _int("AtlasScale", s.atlas_scale, 1, 4)
    s.tree_atlas_scale = _int("TreeAtlasScale", s.tree_atlas_scale, 1, 4)
    s.upgrade_depth32 = _bool("UpgradeDepth32", s.upgrade_depth32)
    s.depth_bias_scale = _float("DepthBiasScale", s.depth_bias_scale, -1.0, 10.0)
    s.slope_bias_scale = _float("SlopeBiasScale", s.slope_bias_scale, -1.0, 10.0)
    s.caster_bias_scale = _float("CasterBiasScale", s.caster_bias_scale, 0.0, 2.0)
    s.caster_fixed_bias_cancel = _float("CasterFixedBiasCancel", s.caster_fixed_bias_cancel, 0.0, 0.01)
    s.dynamic_shadow_distance = _float("DynamicShadowDistance", s.dynamic_shadow_distance, 70.0, 600.0)
    s.tree_shadow_distance = _float("TreeShadowDistance", s.tree_shadow_distance, 12.0, 150.0)
    s.max_frame_latency = _int("MaxFrameLatency", s.max_frame_latency, 0, 16)
    s.volumetric_godrays = _bool("VolumetricGodrays", s.volumetric_godrays)
    s.asm_static_shadows = _bool("AsmStaticShadows", s.asm_static_shadows)
    s.upgrade_asm_depth32 = _bool("UpgradeAsmDepth32", s.upgrade_asm_depth32)
    s.wrap_all_callers = _bool("WrapAllCallers", s.wrap_all_callers)
    s.p_cores_only = _bool("PCoresOnly", s.p_cores_only)
    s.log_level = _int("LogLevel", s.log_level, 0, 2)
    s.universal_atlas = kv.get("profile", "").casefold() == "universal"
    return s


def save_ini(ini_path: Path, s: ProxySettings) -> None:
    updates = {
        "Profile": "Universal" if s.universal_atlas else "Replay",
        "Enabled": "1" if s.enabled else "0",
        "BinaryPatch": "1" if s.binary_patch else "0",
        "AtlasScale": str(_clamp_int(s.atlas_scale, 1, 4)),
        "TreeAtlasScale": str(_clamp_int(s.tree_atlas_scale, 1, 4)),
        "UpgradeDepth32": "1" if s.upgrade_depth32 else "0",
        "DepthBiasScale": f"{_clamp_float(s.depth_bias_scale, -1.0, 10.0):.2f}",
        "SlopeBiasScale": f"{_clamp_float(s.slope_bias_scale, -1.0, 10.0):.2f}",
        "CasterBiasScale": f"{_clamp_float(s.caster_bias_scale, 0.0, 2.0):.2f}",
        "CasterFixedBiasCancel": f"{_clamp_float(s.caster_fixed_bias_cancel, 0.0, 0.01):.4f}",
        "DynamicShadowDistance": f"{_clamp_float(s.dynamic_shadow_distance, 70.0, 600.0):.1f}",
        "TreeShadowDistance": f"{_clamp_float(s.tree_shadow_distance, 12.0, 150.0):.1f}",
        "MaxFrameLatency": str(_clamp_int(s.max_frame_latency, 0, 16)),
        "VolumetricGodrays": "1" if s.volumetric_godrays else "0",
        "AsmStaticShadows": "1" if s.asm_static_shadows else "0",
        "UpgradeAsmDepth32": "1" if s.upgrade_asm_depth32 else "0",
        "WrapAllCallers": "1" if s.wrap_all_callers else "0",
        "PCoresOnly": "1" if s.p_cores_only else "0",
        "LogLevel": str(_clamp_int(s.log_level, 0, 2)),
    }

    source = ini_path if ini_path.is_file() else DIST_PROXY_INI
    lines = source.read_text(encoding="utf-8").splitlines() if source.is_file() else []
    if not any(line.strip().casefold() == "[shadowproxy]" for line in lines):
        lines.extend(("", "[ShadowProxy]"))

    seen: set[str] = set()
    out_lines: list[str] = []
    in_section = False
    section_end_idx = None
    kv_re = re.compile(r"^([A-Za-z0-9_]+)\s*=")

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_section and section_end_idx is None:
                section_end_idx = len(out_lines)
            in_section = stripped[1:-1].strip().lower() == "shadowproxy"
            out_lines.append(line)
            continue
        if in_section:
            m = kv_re.match(stripped)
            if m:
                raw_key = m.group(1)
                match_key = next((k for k in updates if k.lower() == raw_key.lower()), None)
                if match_key is not None:
                    out_lines.append(f"{match_key}={updates[match_key]}")
                    seen.add(match_key)
                    continue
        out_lines.append(line)

    if in_section or section_end_idx is None:
        section_end_idx = len(out_lines)

    missing = [f"{k}={v}" for k, v in updates.items() if k not in seen]
    if missing:
        out_lines[section_end_idx:section_end_idx] = missing

    write_atomic(ini_path, ("\n".join(out_lines) + "\n").encode("utf-8"))


STOCK_EXE_REGIONS = {
    OFF_PATCH_A1: STOCK_PATCH_A1,
    OFF_LEGACY_A2: STOCK_LEGACY_A2,
    OFF_PATCH_A2_HOOK: STOCK_PATCH_A2_HOOK,
    OFF_PATCH_A2_CAVE: STOCK_PATCH_A2_CAVE,
    **{offset: STOCK_PATCH_B for offset in OFF_PATCH_B},
    **dict(zip((offset + 0x0C for offset in OFF_PATCH_C), (STOCK_PATCH_C_01, STOCK_PATCH_C_01, STOCK_PATCH_C_2), strict=True)),
    **{offset: stock for offset, stock, _ in SHADOW_FOCUS_PATCHES},
    OFF_PATCH_D_MAIN: STOCK_PATCH_D_MAIN,
    OFF_PATCH_D_STEP: STOCK_PATCH_D_STEP,
    OFF_PATCH_E_ASM: STOCK_PATCH_E_ASM,
}


def _exe_patch_regions(
    settings: ProxySettings, *, keep_stock_caster: bool, keep_stock_distances: bool,
) -> dict[int, bytes]:
    regions = STOCK_EXE_REGIONS.copy()
    if settings.binary_patch and not keep_stock_caster:
        scale = _clamp_float(settings.caster_bias_scale, 0.0, 2.0)
        cancel = _clamp_float(settings.caster_fixed_bias_cancel, 0.0, 0.01)
        regions.update({
            OFF_PATCH_A1: (
                b"\xc7\x45\x20" + struct.pack("<f", 1.5 * scale)
                + b"\xc7\x45\x24" + struct.pack("<f", 1.5 * scale)
                + b"\xc7\x45\x28" + struct.pack("<f", scale)
            ),
            OFF_PATCH_A2_HOOK: PATCHED_PATCH_A2_HOOK,
            OFF_PATCH_A2_CAVE: b"\xb8" + struct.pack("<f", -cancel) + PATCHED_A2_CAVE_TAIL,
        })
    if settings.binary_patch and not keep_stock_distances:
        dyn_dist = _clamp_float(settings.dynamic_shadow_distance, 70.0, 600.0)
        tree_dist = _clamp_float(settings.tree_shadow_distance, 12.0, 150.0)
        splits = split_lambdas(dyn_dist, settings.extend_shadow_detail)
        for offset in OFF_PATCH_B:
            regions[offset] = PATCHED_PATCH_B
        for offset, distance in zip(OFF_PATCH_C, (tree_dist, tree_dist, 0.0), strict=True):
            regions[offset + 0x0C] = struct.pack("<4f", dyn_dist, distance, *splits)
        if settings.extend_shadow_detail:
            regions.update({offset: tuned for offset, _, tuned in SHADOW_FOCUS_PATCHES})
    if settings.volumetric_godrays:
        regions.update({OFF_PATCH_D_MAIN: PATCHED_PATCH_D_MAIN, OFF_PATCH_D_STEP: PATCHED_PATCH_D_STEP})
    if settings.asm_static_shadows:
        regions[OFF_PATCH_E_ASM] = PATCHED_PATCH_E_ASM
    return regions


def _write_exe_regions(exe_path: Path, regions: dict[int, bytes]) -> None:
    with exe_path.open("r+b") as executable:
        for offset, contents in regions.items():
            executable.seek(offset)
            executable.write(contents)


def _matches_verified_exe(exe_path: Path, requested: dict[int, bytes]) -> bool:
    """Verify an exact patch and hash the stock image without creating a copy."""
    with exe_path.open("rb") as executable:
        for offset, contents in requested.items():
            executable.seek(offset)
            if executable.read(len(contents)) != contents:
                return False

        executable.seek(0)
        digest = sha256()
        for offset, stock in sorted(STOCK_EXE_REGIONS.items()):
            remaining = offset - executable.tell()
            while remaining > 0:
                chunk = executable.read(min(remaining, 1024 * 1024))
                if not chunk:
                    raise OSError(f"Unexpected end of {exe_path} while verifying the executable")
                digest.update(chunk)
                remaining -= len(chunk)
            if executable.read(len(stock)) != requested[offset]:
                raise RuntimeError(f"{exe_path} changed while it was being verified")
            digest.update(stock)
        for chunk in iter(lambda: executable.read(1024 * 1024), b""):
            digest.update(chunk)

    if digest.hexdigest() != STOCK_EXE_SHA256:
        raise ValueError("Universal shadow tuning requires the verified EU #1011 executable")
    return True


def patch_exe_on_disk(
    exe_path: Path, s: ProxySettings, *, keep_stock_caster: bool = False, keep_stock_distances: bool = False
) -> str:
    info = inspect_exe_binary(exe_path)
    if info.state in ("MISSING", "MISMATCH"):
        raise RuntimeError(f"Cannot patch {exe_path}: {info.details}")

    regions = _exe_patch_regions(s, keep_stock_caster=keep_stock_caster, keep_stock_distances=keep_stock_distances)
    _write_exe_regions(exe_path, regions)

    dyn_dist, tree_dist = struct.unpack_from("<2f", regions[OFF_PATCH_C[0] + 0x0C])
    if keep_stock_caster or not s.binary_patch:
        caster_description = "Caster=Stock"
    else:
        scale = _clamp_float(s.caster_bias_scale, 0.0, 2.0)
        cancel = _clamp_float(s.caster_fixed_bias_cancel, 0.0, 0.01)
        caster_description = f"CasterScale={scale:.2f}, FixedCancel={cancel:.4f}"
    return (
        f"Patched WorldOfTanks.exe on disk "
        f"(DynDist={dyn_dist:.1f}m, TreeDist={tree_dist:.1f}m, "
        f"{caster_description}, "
        f"Godrays={'RU' if s.volumetric_godrays else 'Stock'}, "
        f"ASM={'RU' if s.asm_static_shadows else 'Stock'})"
    )


def restore_stock_exe(exe_path: Path) -> str:
    info = inspect_exe_binary(exe_path)
    if info.state in ("MISSING", "MISMATCH"):
        raise RuntimeError(f"Cannot restore {exe_path}: {info.details}")
    _write_exe_regions(exe_path, STOCK_EXE_REGIONS)
    return "Restored WorldOfTanks.exe to exact stock EU 2.4.2.1 #1011 bytes"


def shader_resources(include_ss_shadows: bool = False, probe: bool = False) -> set[str]:
    resources = {f"res/{spec.path}" for spec in active_effects(include_ss_shadows)}
    if probe:
        resources.add(MOD_RESOURCE)
    return resources


def shader_variant(path: Path) -> tuple[str, set[str]]:
    if not path.is_file():
        return "Not installed", set()
    try:
        with ZipFile(path) as package:
            members = set(package.namelist())
        contact = any(f"res/{spec.path}" in members for spec in EFFECT_SPECS if spec.is_ss_shadow)
        probe = MOD_RESOURCE in members
        expected = shader_resources(contact, probe)
        validate_mod_package(path.read_bytes(), expected)
    except (BadZipFile, OSError, ValueError):
        return "Unrecognized package", set()
    name = "Diagnostic probe" if probe else "Dynamic shadows"
    if contact:
        name += " + tank contact shadows"
    return name, expected


def visual_package_resources(contents: bytes) -> set[str]:
    with ZipFile(BytesIO(contents)) as package:
        resources = VISUAL_RESOURCES if TEXTURE_RESOURCE in package.namelist() else {TERRAIN_RESOURCE}
    validate_mod_package(contents, resources)
    return resources


PROXY_INI_MARKER = "eu_shadow_proxy.ini".encode("utf-16-le")


def proxy_artifact_status(path: Path) -> tuple[bool, bool]:
    if not path.is_file():
        return False, False
    installed = _file_sha256(path)
    current = DIST_PROXY_DLL.is_file() and installed == _file_sha256(DIST_PROXY_DLL)
    # An earlier local build leaves dist/ once rebuilt; it still embeds this proxy's INI name.
    ours = current or installed in LEGACY_PROXY_SHA256 or PROXY_INI_MARKER in path.read_bytes()
    return current, ours


def _loose_tdl_digest(contents: bytes) -> bytes:
    return sha256(contents).hexdigest().encode("ascii")


def _layered_loose_tdl(client: Path, *, mod_index: ModPackageIndex | None = None) -> tuple[bytes, str] | None:
    try:
        contents, source, _ = build_layered_tdl_bytes(client, mod_index=mod_index)
    except (BadZipFile, IndexError, KeyError, OSError, RuntimeError, ValueError, struct.error):
        return None
    return (contents, source) if source is not None else None


def _loose_tdl_is_external(
    client: Path, contents: bytes | None, layered: tuple[bytes, str] | None = None,
    *, mod_index: ModPackageIndex | None = None,
) -> bool:
    if contents is None:
        return False
    recorded = read_file(client / LOOSE_TDL_HASH)
    if recorded is not None:
        return recorded != _loose_tdl_digest(contents)

    # Older installs have no digest. Only adopt an exact reproduction of an
    # installed terrain-only package's loose merge.
    if not has_tankport_tdl_rules(contents):
        return True
    visual = read_file(client / VISUAL_MOD_REL_PATH)
    if visual is None:
        return True
    try:
        if visual_package_resources(visual) != {TERRAIN_RESOURCE}:
            return True
    except (BadZipFile, ValueError):
        return True
    if layered is None:
        layered = _layered_loose_tdl(client, mod_index=mod_index)
    return layered is None or contents != layered[0]


def _effective_streaming_mode(
    client: Path, profile: str, settings: ProxySettings, *, mod_index: ModPackageIndex | None = None,
) -> str:
    if profile == "stock":
        return "stock"
    if settings.streaming_mode is not None:
        if settings.streaming_mode not in STREAMING_MODES:
            raise ValueError(f"Unsupported streaming mode: {settings.streaming_mode!r}")
        return settings.streaming_mode
    return "enthusiast" if has_4k_texture_mods(client, mod_index=mod_index) else "stock"


def collect_status(client: Path) -> dict[str, object]:
    exe_path = client / "win64/WorldOfTanks.exe"
    bak_path = client / EXE_BACKUP
    dll_path = client / "win64/d3d11.dll"
    ini_path = client / "win64/eu_shadow_proxy.ini"
    mod_path = client / MOD_REL_PATH
    water_mod_path = client / WATER_MOD_REL_PATH
    visual_mod_path = client / VISUAL_MOD_REL_PATH

    exe_info = inspect_exe_binary(exe_path)
    ini_settings = load_ini(ini_path)
    dll_ok, dll_recognized = proxy_artifact_status(dll_path)
    water_mod_ok = matches_artifact(water_mod_path, DIST_WATER_WOTMOD)
    engine_cfg = inspect_engine_config(client)
    streaming_cfg = inspect_streaming_config(client)
    mod_index = index_mod_packages(client / MOD_FOLDER, read_members={TEXTURE_RESOURCE})
    has_4k = has_4k_texture_mods(client, mod_index=mod_index)
    shader_name, shader_members = shader_variant(mod_path)
    shader_contact = shader_resources(True).issubset(shader_members)
    shader_artifact_folder = DIST_WOTMOD.parent
    if MOD_RESOURCE in shader_members:
        shader_artifact_folder /= "probe"
    if shader_contact:
        shader_artifact_folder /= "contact"
    shader_artifact = shader_artifact_folder / MOD_NAME
    mod_ok = matches_artifact(mod_path, shader_artifact)
    conflict_targets = {MOD_NAME: shader_members or shader_resources()}
    if water_mod_path.is_file():
        conflict_targets[WATER_MOD_REL_PATH.name] = WATER_RESOURCES
    visual_mod_ok = False
    visual_variant = "Not installed"
    if visual_mod_path.is_file():
        visual_bytes = visual_mod_path.read_bytes()
        try:
            members = visual_package_resources(visual_bytes)
        except (BadZipFile, OSError, ValueError):
            visual_variant = "Unrecognized package"
        else:
            conflict_targets[VISUAL_MOD_REL_PATH.name] = members
            vinfo = verify_visual_wotmod_bytes(client, visual_bytes, mod_index=mod_index)
            loose_bytes = read_file(client / LOOSE_TDL_REL_PATH)
            layered = _layered_loose_tdl(client, mod_index=mod_index) if not vinfo["has_textures"] else None
            if not vinfo["valid"]:
                visual_variant = "Unrecognized package"
            elif _loose_tdl_is_external(client, loose_bytes, layered, mod_index=mod_index):
                visual_mod_ok = bool(vinfo["up_to_date"])
                visual_variant = "Terrain only (external texture override preserved)"
            elif vinfo["has_textures"]:
                visual_mod_ok = bool(vinfo["up_to_date"])
                visual_variant = "Terrain and textures"
            elif layered is not None and loose_bytes == layered[0]:
                visual_mod_ok = bool(vinfo["up_to_date"])
                visual_variant = f"Terrain + textures (res_mods over {layered[1]})"
            elif layered is not None and loose_bytes is not None:
                visual_variant = f"Terrain + stale res_mods merge ({layered[1]})"
            elif layered is not None:
                visual_variant = f"Terrain only (res_mods merge missing for {layered[1]})"
            else:
                visual_mod_ok = bool(vinfo["up_to_date"])
                visual_variant = "Terrain only"
    raw_conflicts = (
        scan_resource_conflicts(client, conflict_targets, mod_index=mod_index)
        if mod_index.folder.is_dir() else []
    )
    conflicts = [c.message for c in raw_conflicts]

    return {
        "client": str(client),
        "wot_running": is_wot_running(),
        "exe_state": exe_info.state,
        "exe_details": exe_info.details,
        "godrays_patched": exe_info.godrays_patched,
        "asm_patched": exe_info.asm_patched,
        "dynamic_dist": exe_info.dynamic_dist,
        "extended_shadow_detail": exe_info.extended_shadow_detail,
        "bak_exists": bak_path.is_file(),
        "dll_installed": dll_path.is_file(),
        "dll_up_to_date": dll_ok,
        "dll_recognized": dll_recognized,
        "ini_exists": ini_path.is_file(),
        "ini": ini_settings,
        "mod_installed": mod_path.is_file(),
        "mod_up_to_date": mod_ok,
        "shader_variant": shader_name,
        "shader_contact": shader_contact,
        "shader_reference_available": shader_artifact.is_file(),
        "conflicts": conflicts,
        "pending_profile": (client / PROFILE_STATE / "pending.zip").is_file(),
        "previous_profile": (client / PROFILE_STATE / "previous.zip").is_file(),
        "water_mod_installed": water_mod_path.is_file(),
        "water_mod_up_to_date": water_mod_ok,
        "visual_mod_installed": visual_mod_path.is_file(),
        "visual_mod_up_to_date": visual_mod_ok,
        "visual_variant": visual_variant,
        "engine_config": engine_cfg,
        "streaming_config": streaming_cfg,
        "frame_pacing": frame_pacing_is_active(engine_cfg, streaming_cfg),
        "has_4k_mods": has_4k,
    }


PROFILE_NAMES = {"universal": "Universal", "replay": "Replay Original", "stock": "Stock"}
STREAMING_LABELS = {
    "stock": "Stock",
    "midrange": "Midrange (8 GB VRAM)",
    "enthusiast": "Enthusiast (16 GB+ VRAM)",
}
STREAMING_FROM_LABEL = {label: key for key, label in STREAMING_LABELS.items()}


def matches_artifact(installed: Path, artifact: Path) -> bool:
    return installed.is_file() and artifact.is_file() and _file_sha256(installed) == _file_sha256(artifact)


def ensure_game_closed() -> None:
    if is_wot_running():
        raise RuntimeError("Close World of Tanks before switching profiles")


def check_managed_assets(client: Path) -> None:
    dll = client / DLL_REL_PATH
    if dll.exists() and not proxy_artifact_status(dll)[1]:
        raise ValueError(f"Cannot identify {dll} as this project's proxy. Move it out of win64 before switching.")
    if (client / MOD_REL_PATH).exists() and not shader_variant(client / MOD_REL_PATH)[1]:
        raise ValueError(f"Unrecognized shader package at {client / MOD_REL_PATH}")
    water = read_file(client / WATER_MOD_REL_PATH)
    if water is not None:
        validate_mod_package(water, WATER_RESOURCES)
    visual = read_file(client / VISUAL_MOD_REL_PATH)
    if visual is not None:
        visual_package_resources(visual)


def stage_client_files(
    client: Path,
    stage: Path,
    settings: ProxySettings,
    *,
    profile: str,
    optimize_engine: bool,
    streaming_mode: str,
) -> dict[Path, bytes | None]:
    exe_info = inspect_exe_binary(client / EXE_REL_PATH)
    if exe_info.state in ("MISSING", "MISMATCH"):
        raise ValueError(f"Unsupported game executable: {exe_info.details}")
    engine = inspect_engine_config(client)
    if engine["state"] in ("MISSING", "MISMATCH"):
        raise ValueError(f"Cannot validate engine_config.xml: {engine['details']}")
    streaming = inspect_streaming_config(client)
    if streaming["state"] in ("MISSING", "MISMATCH"):
        raise ValueError(f"Cannot validate streaming_config.xml: {streaming['details']}")

    frame_pacing = streaming_mode != "stock" and settings.frame_pacing
    precache = FRAME_PACING_PRECACHE if frame_pacing else STREAMING_PRECACHE_DEFAULT
    loadrate = FRAME_PACING_LOADRATE if frame_pacing else None

    desired = {DLL_REL_PATH: None, INI_REL_PATH: None}
    replay = profile == "replay"
    universal = profile == "universal"
    universal_atlas = universal and settings.universal_atlas
    if universal_atlas and settings.atlas_scale not in UNIVERSAL_ATLAS_SCALES:
        raise ValueError("Choose a 2×, 3×, or 4× atlas for Universal.")
    if replay or universal_atlas or (universal and settings.p_cores_only):
        try:
            verify_proxy_pe(DIST_PROXY_DLL)
        except (struct.error, IndexError, UnicodeError) as error:
            raise ValueError(f"Invalid proxy DLL: {DIST_PROXY_DLL}") from error
        desired[DLL_REL_PATH] = DIST_PROXY_DLL.read_bytes()
        staged_ini = stage / INI_REL_PATH
        if (client / INI_REL_PATH).is_file():
            staged_ini.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(client / INI_REL_PATH, staged_ini)
        proxy_settings = replace(settings, enabled=True, universal_atlas=False) if replay else ProxySettings(
            enabled=universal_atlas,
            universal_atlas=universal_atlas,
            binary_patch=False,
            atlas_scale=settings.atlas_scale,
            caster_bias_scale=1.0,
            caster_fixed_bias_cancel=0.0,
            max_frame_latency=settings.max_frame_latency,
            volumetric_godrays=settings.volumetric_godrays,
            asm_static_shadows=settings.asm_static_shadows,
            upgrade_asm_depth32=settings.upgrade_asm_depth32,
            p_cores_only=settings.p_cores_only,
        )
        save_ini(staged_ini, proxy_settings)
        desired[INI_REL_PATH] = staged_ini.read_bytes()

    universal_shadow_patch = universal and settings.universal_shadow_patch
    if settings.extend_shadow_detail and not universal_shadow_patch:
        raise ValueError("Extended detailed shadows require Universal's extended shadow distances.")
    patch_replay_exe = replay and settings.patch_disk
    any_uni_exe = universal and (
        universal_shadow_patch
        or universal_atlas
        or settings.volumetric_godrays
        or settings.asm_static_shadows
    )
    patch_exe = any_uni_exe or patch_replay_exe
    shadow_settings = ProxySettings(
        volumetric_godrays=settings.volumetric_godrays,
        asm_static_shadows=settings.asm_static_shadows,
        extend_shadow_detail=settings.extend_shadow_detail,
    )
    exe_matches = any_uni_exe and _matches_verified_exe(
        client / EXE_REL_PATH,
        _exe_patch_regions(
            shadow_settings,
            keep_stock_caster=not universal_atlas,
            keep_stock_distances=not universal_shadow_patch,
        ),
    )
    if not exe_matches and (patch_exe or exe_info.state != "STOCK"):
        staged_exe = stage / EXE_REL_PATH
        staged_exe.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(client / EXE_REL_PATH, staged_exe)
        if exe_info.state != "STOCK":
            restore_stock_exe(staged_exe)
        if _file_sha256(staged_exe) != STOCK_EXE_SHA256:
            raise ValueError(f"Shadow tuning requires the verified stock executable for {CLIENT_VERSION}")
        if any_uni_exe:
            patch_exe_on_disk(
                staged_exe,
                shadow_settings,
                keep_stock_caster=not universal_atlas,
                keep_stock_distances=not universal_shadow_patch,
            )
            has_visuals = settings.volumetric_godrays or settings.asm_static_shadows
            if universal_shadow_patch:
                expected = ("PATCHED",) if has_visuals else ("SHADOWS_ONLY",)
            elif universal_atlas:
                expected = ("PATCHED",) if has_visuals else ("CASTER_ONLY",)
            else:
                expected = ("VISUALS_ONLY",)
        elif patch_replay_exe:
            patch_exe_on_disk(staged_exe, settings)
            expected = ("STOCK", "SHADOWS_ONLY", "VISUALS_ONLY", "PARTIAL", "PATCHED")
        else:
            expected = ("STOCK",)
        staged_info = inspect_exe_binary(staged_exe)
        if staged_info.state not in expected or (
            any_uni_exe
            and (
                (staged_info.caster_bias_scale, staged_info.caster_fixed_cancel)
                != ((0.2, 0.0001) if universal_atlas else (1.0, 0.0))
                or staged_info.godrays_patched != settings.volumetric_godrays
                or staged_info.asm_patched != settings.asm_static_shadows
                or staged_info.extended_shadow_detail != settings.extend_shadow_detail
                or staged_info.target_shadow_focus != settings.extend_shadow_detail
            )
        ):
            raise ValueError("Staged executable did not verify")
        desired[EXE_REL_PATH] = staged_exe.read_bytes()
        if patch_exe and exe_info.state == "STOCK" and (not (client / EXE_BACKUP).exists() or _file_sha256(client / EXE_BACKUP) != STOCK_EXE_SHA256):
            desired[EXE_BACKUP] = (client / EXE_REL_PATH).read_bytes()

    if optimize_engine or streaming_mode != "stock" or engine["state"] in ("OPTIMIZED", "STREAMING_ONLY"):
        staged_engine = stage / ENGINE_REL_PATH
        staged_engine.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(client / ENGINE_REL_PATH, staged_engine)
        if (client / ENGINE_BACKUP).is_file():
            (stage / ENGINE_BACKUP).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(client / ENGINE_BACKUP, stage / ENGINE_BACKUP)
        if optimize_engine or streaming_mode != "stock":
            patch_engine_config(
                stage, optimize_cpu=optimize_engine, streaming_mode=streaming_mode, precache_mode=precache,
            )
        else:
            restore_engine_config(stage)
        if optimize_engine:
            expected_eng = ("OPTIMIZED",)
        elif streaming_mode != "stock":
            expected_eng = ("STREAMING_ONLY",)
        else:
            expected_eng = ("STOCK", "CUSTOM")
        staged_eng = inspect_engine_config(stage)
        if staged_eng["state"] not in expected_eng or (
            streaming_mode != "stock"
            and (staged_eng["precache_mode"] != precache or not staged_eng["streaming_tuned"])
        ):
            raise ValueError("Staged engine configuration did not verify")
        desired[ENGINE_REL_PATH] = staged_engine.read_bytes()
        if (stage / ENGINE_BACKUP).is_file() and not (client / ENGINE_BACKUP).is_file():
            desired[ENGINE_BACKUP] = (stage / ENGINE_BACKUP).read_bytes()

    if streaming_mode != "stock" or streaming["state"] in ("MIDRANGE", "ENTHUSIAST"):
        staged_streaming = stage / STREAMING_REL_PATH
        staged_streaming.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(client / STREAMING_REL_PATH, staged_streaming)
        if (client / STREAMING_BACKUP).is_file():
            (stage / STREAMING_BACKUP).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(client / STREAMING_BACKUP, stage / STREAMING_BACKUP)
        if streaming_mode != "stock":
            patch_streaming_config(stage, streaming_mode, loadrate=loadrate)
        else:
            restore_streaming_config(stage)
        expected_strm = (streaming_mode.upper(),) if streaming_mode != "stock" else ("STOCK", "CUSTOM")
        staged_strm = inspect_streaming_config(stage)
        if staged_strm["state"] not in expected_strm or (
            loadrate is not None and staged_strm["loadrate"] != loadrate
        ):
            raise ValueError("Staged streaming configuration did not verify")
        desired[STREAMING_REL_PATH] = staged_streaming.read_bytes()
        if (stage / STREAMING_BACKUP).is_file() and not (client / STREAMING_BACKUP).is_file():
            desired[STREAMING_BACKUP] = (stage / STREAMING_BACKUP).read_bytes()

    return desired


def apply_profile(client: Path, profile: str, settings: ProxySettings, *, probe: bool = False,
                  shader_package: bytes | None = None, preview: bool = False,
                  excluded_conflict: tuple[Path, str] | None = None) -> list[str]:
    name = PROFILE_NAMES[profile]
    client = client.resolve()
    with profile_lock(client):
        ensure_game_closed()
        check_client(client)
        transaction = ProfileTransaction(client, MANAGED_FILES)
        if preview and transaction.pending.is_file():
            raise RuntimeError("An interrupted profile switch needs recovery. Use Restore Previous before previewing.")
        recovered = not preview and transaction.recover()
        check_managed_assets(client)
        if not (client / MOD_FOLDER).is_dir():
            raise ValueError(f"Missing EU mod folder: {client / MOD_FOLDER}")
        replay = profile == "replay"
        enabled = profile != "stock"
        optimize_engine = enabled and (
            replay if settings.optimize_engine_config is None else settings.optimize_engine_config
        )
        mod_index = index_mod_packages(client / MOD_FOLDER, read_members={TEXTURE_RESOURCE}) if enabled else None
        eff_streaming_mode = _effective_streaming_mode(client, profile, settings, mod_index=mod_index)
        frame_pacing = enabled and settings.frame_pacing
        if frame_pacing and eff_streaming_mode == "stock":
            raise ValueError("Select Midrange or Enthusiast texture streaming to use the frame-pacing preset.")
        use_shader = enabled and settings.use_wotmod
        use_water = enabled and settings.use_water_mod
        use_visual = enabled and settings.use_visual_mod
        loose_tdl = read_file(client / LOOSE_TDL_REL_PATH)
        layered = _layered_loose_tdl(client, mod_index=mod_index) if use_visual else None
        external_loose_tdl = _loose_tdl_is_external(client, loose_tdl, layered, mod_index=mod_index)
        if external_loose_tdl:
            layered = None
        resources = {}
        if use_shader:
            resources[MOD_NAME] = shader_resources(settings.use_ss_shadows, probe)
        if use_water:
            resources[WATER_MOD_REL_PATH.name] = WATER_RESOURCES
        if use_visual:
            if layered is not None:
                resources[VISUAL_MOD_REL_PATH.name] = {TERRAIN_RESOURCE}
            else:
                resources[VISUAL_MOD_REL_PATH.name] = VISUAL_RESOURCES
        conflict_index = mod_index
        if excluded_conflict is not None:
            excluded_path, expected_digest = excluded_conflict
            excluded_path = excluded_path.resolve()
            if not excluded_path.is_file() or _file_sha256(excluded_path) != expected_digest:
                raise RuntimeError("Unified core changed before conflict inspection")
            conflict_index = ModPackageIndex(mod_index.folder, tuple(
                package for package in mod_index.packages if package.path.resolve() != excluded_path
            ), mod_index.read_members)
        conflicts = scan_resource_conflicts(
            client, resources, replaced_loose=None if external_loose_tdl else client / LOOSE_TDL_REL_PATH,
            mod_index=conflict_index,
        )
        texture_conflicts = [conflict.message for conflict in conflicts if conflict.resource == TEXTURE_RESOURCE]
        blocking = [conflict.message for conflict in conflicts if conflict.resource != TEXTURE_RESOURCE]
        if blocking:
            raise ValueError("\n".join(blocking))

        tuning_changes = []
        with TemporaryDirectory(prefix="shadow-port-") as temp:
            stage = Path(temp)
            desired = stage_client_files(
                client,
                stage,
                settings,
                profile=profile,
                optimize_engine=optimize_engine,
                streaming_mode=eff_streaming_mode,
            )
            if preview:
                for path, inspect, key, label in (
                    (ENGINE_REL_PATH, inspect_engine_config, "precache_mode", "Texture precache"),
                    (STREAMING_REL_PATH, inspect_streaming_config, "loadrate", "Streaming loadrate"),
                ):
                    if path in desired:
                        current = inspect(client).get(key)
                        planned = inspect(stage).get(key)
                        if current != planned:
                            tuning_changes.append(f"{label}: {current} -> {planned}")
            desired.update({MOD_REL_PATH: None, WATER_MOD_REL_PATH: None, VISUAL_MOD_REL_PATH: None})
            if not external_loose_tdl:
                desired[LOOSE_TDL_REL_PATH] = None
                desired[LOOSE_TDL_HASH] = None
            if use_shader:
                if shader_package is None:
                    shader_package = make_mod(
                        client, probe=probe, include_ss_shadows=settings.use_ss_shadows, reuse_verified=True,
                    )
                else:
                    validate_mod_package(shader_package, resources[MOD_NAME])
                desired[MOD_REL_PATH] = shader_package
            if use_water:
                desired[WATER_MOD_REL_PATH] = verified_water_package(client)
            if use_visual:
                visual = stage / VISUAL_MOD_REL_PATH.name
                if layered is not None:
                    build_visual_xml_wotmod(client, visual, include_textures=False)
                    layered_tdl, _ = layered
                    desired[LOOSE_TDL_REL_PATH] = layered_tdl
                    desired[LOOSE_TDL_HASH] = _loose_tdl_digest(layered_tdl)
                else:
                    build_visual_xml_wotmod(
                        client, visual, include_textures=not texture_conflicts, mod_index=mod_index,
                    )
                desired[VISUAL_MOD_REL_PATH] = visual.read_bytes()
        if preview:
            changes = []
            for relative, contents in desired.items():
                current = read_file(client / relative)
                if current == contents:
                    continue
                action = "Remove" if contents is None else "Add" if current is None else "Update"
                changes.append(f"{action} {relative}")
        else:
            ensure_game_closed()
            changes = transaction.apply(desired, expected={LOOSE_TDL_REL_PATH: loose_tdl})

    logs = ["Recovered an interrupted profile switch."] if recovered else []
    if preview:
        logs.append(f"{name} preview" if changes else f"{name} preview (no file changes)")
    else:
        logs.append(f"{name} active" if changes else f"{name} already active")
    if profile == "universal" and settings.universal_shadow_patch:
        logs.append(f"Extended shadow distances ({settings.dynamic_shadow_distance:g} m dynamic, {settings.tree_shadow_distance:g} m trees).")
        if settings.extend_shadow_detail:
            logs.append("Tighter near shadow cascade with extended second cascade.")
            logs.append(f"Camera-target shadow focus up to {TARGET_SHADOW_FOCUS_RANGE:g} m.")
    if profile == "universal" and settings.universal_atlas:
        logs.append(f"Universal atlas proxy ({settings.atlas_scale}× D32 requested) with executable caster alignment.")
    if enabled and eff_streaming_mode != "stock":
        logs.append(f"4K texture streaming profile ({eff_streaming_mode}).")
    if frame_pacing:
        logs.append(f"Frame-pacing preset (precache {FRAME_PACING_PRECACHE}, loadrate {FRAME_PACING_LOADRATE}).")
    logs.extend(tuning_changes)
    if layered is not None:
        logs.append(f"Texture rules from {layered[1]} with TankPort rules layered in res_mods.")
    elif use_visual and not texture_conflicts:
        logs.append(f"Texture rules from {VISUAL_MOD_REL_PATH.name}.")
    if external_loose_tdl:
        logs.append(f"Keep external texture override {LOOSE_TDL_REL_PATH}.")
    if texture_conflicts:
        logs.append("Terrain only. Existing texture rules take precedence.")
        logs.extend(texture_conflicts)
    logs.extend(str(path) for path in changes)
    return logs


def restore_previous(client: Path) -> list[str]:
    client = client.resolve()
    with profile_lock(client):
        ensure_game_closed()
        check_client(client)
        transaction = ProfileTransaction(client, MANAGED_FILES)
        if transaction.recover():
            return ["Restored the configuration from before the interrupted switch."]
        check_managed_assets(client)
        desired = transaction.read_previous()
        previous_proxy = desired.get(DLL_REL_PATH)
        skipped_legacy_proxy = previous_proxy is not None and sha256(previous_proxy).hexdigest() in LEGACY_PROXY_SHA256
        if skipped_legacy_proxy:
            desired[DLL_REL_PATH] = None
            desired[INI_REL_PATH] = None
        loose_tdl = read_file(client / LOOSE_TDL_REL_PATH)
        kept_loose_tdl = False
        if LOOSE_TDL_REL_PATH in desired or LOOSE_TDL_HASH in desired:
            if _loose_tdl_is_external(client, loose_tdl):
                desired.pop(LOOSE_TDL_REL_PATH, None)
                desired.pop(LOOSE_TDL_HASH, None)
                kept_loose_tdl = True
            elif LOOSE_TDL_REL_PATH in desired:
                desired.setdefault(LOOSE_TDL_HASH, None)
        changes = transaction.apply(desired, expected={LOOSE_TDL_REL_PATH: loose_tdl})
    logs = ["Restored previous configuration."]
    if skipped_legacy_proxy:
        logs.append("Skipped the previous build's Direct3D proxy.")
    if kept_loose_tdl:
        logs.append(f"Kept external texture override {LOOSE_TDL_REL_PATH}.")
    return [*logs, *(str(path) for path in changes)]


BADGE_STYLES = {
    "green": {"bg": "#e6f4ea", "fg": "#137333", "bd": "#a8dab5"},
    "gray": {"bg": "#f1f3f4", "fg": "#5f6368", "bd": "#dadce0"},
    "amber": {"bg": "#fef7e0", "fg": "#b06000", "bd": "#f6d57a"},
    "red": {"bg": "#fce8e6", "fg": "#c5221f", "bd": "#f3b7b3"},
    "blue": {"bg": "#e8f0fe", "fg": "#1967d2", "bd": "#aecbfa"},
}

PROFILE_DESCRIPTIONS = {
    "universal": (
        "Recommended",
        "green",
        "Recommended for normal play: Safe everyday setup combining visual, shadow, and engine "
        "improvements with automatic backup and one-click rollback.",
    ),
    "replay": (
        "Offline / Tuning",
        "blue",
        "Offline replays & tuning: Exposes full shadow-distance, bias, and atlas-scale controls "
        "for offline replay testing and screenshots.",
    ),
    "stock": (
        "Clean Restore",
        "gray",
        "Stock: Cleanly restores World of Tanks EU to unmodified stock files.",
    ),
}

OPTION_HELP: dict[str, tuple[str, str, str, str]] = {
    "profile_universal": (
        "Universal Profile (Recommended for normal play)",
        "Applies safe everyday shadow, water, terrain, godray, and engine improvements with automatic backups and one-click rollback.",
        "GPU cost depends on the selected D32 atlas scale.",
        f"mods\\{MOD_DIRECTORY}\\*.wotmod, WorldOfTanks.exe (.bak created), res\\*.xml, win64\\d3d11.dll (if atlas/latency enabled)",
    ),
    "profile_replay": (
        "Replay Original Profile (Offline replays & tuning)",
        "Unlocks full shadow-distance, vertex-shader bias, rasterizer slope bias, and custom 1×–4× shadow atlas controls.",
        "Higher GPU/VRAM usage at 3×–4× atlas scales; ideal for screenshots and offline replays.",
        f"win64\\d3d11.dll, win64\\eu_shadow_proxy.ini, WorldOfTanks.exe (.bak), mods\\{MOD_DIRECTORY}\\*.wotmod, res\\*.xml",
    ),
    "profile_stock": (
        "Stock Profile (Clean Restore)",
        "Removes TankPort mods and proxy files, and cleanly restores WorldOfTanks.exe and XML configs back to unmodified EU stock.",
        "Restores baseline stock game performance and visuals.",
        "Restores WorldOfTanks.exe, res\\engine_config.xml, res\\streaming_config.xml; removes TankPort mods & d3d11.dll",
    ),
    "water": (
        "Shallow-water effects",
        "Ports Lesta shallow-water waves, wakes, and splash effects so every tank interacts dynamically with water.",
        "Negligible GPU cost.",
        f"mods\\{MOD_DIRECTORY}\\{WATER_MOD_REL_PATH.name}",
    ),
    "visual": (
        "Terrain and textures",
        "Upgrades terrain detail blending and stops distant tank textures from turning blurry; merges cleanly if 4K tank mods are present.",
        "Negligible GPU cost; keeps crisp textures visible slightly farther out.",
        f"mods\\{MOD_DIRECTORY}\\{VISUAL_MOD_REL_PATH.name} (and res_mods\\{MOD_DIRECTORY}\\system\\data\\texture_detail_levels.xml if merged)",
    ),
    "ss_shadows": (
        "Tank contact shadows (Experimental — off by default)",
        "Adds screen-space ground contact shadows under live vehicles (G-buffer ID 5). Can produce dark halos/artifacts around tanks; OFF is recommended for most players.",
        "Low–moderate GPU cost; experimental visual tradeoff.",
        f"mods\\{MOD_DIRECTORY}\\{MOD_NAME} (includes ss_shadows shaders)",
    ),
    "godrays": (
        "Volumetric godrays (150 m Ultra + High/Max unlock)",
        "Extends volumetric sunbeam range to 150 m on Ultra and unlocks godray quality on High/Max graphics presets.",
        "Low GPU cost on modern GPUs.",
        "win64\\WorldOfTanks.exe (.bak created) or in-memory via win64\\d3d11.dll",
    ),
    "asm_shadows": (
        "ASM static shadows upgrade (+ 32-bit D32 with atlas proxy)",
        "Upgrades static terrain and building shadow maps across presets (and uses 32-bit D32 precision when the Direct3D proxy is active).",
        "Negligible–low GPU cost; sharper distant static shadows.",
        "win64\\WorldOfTanks.exe (.bak created) and win64\\eu_shadow_proxy.ini (if proxy active)",
    ),
    "universal_shadow_patch": (
        "Tune executable shadows (300 m dynamic, 50 m trees)",
        "Extends dynamic shadow draw distance from 70 m (100 m cap) to 300 m and tree shadows from 12 m to 50 m.",
        "Low GPU cost; eliminates close-range shadow pop-in.",
        "win64\\WorldOfTanks.exe (automatic .exe.bak backup created before patching)",
    ),
    "universal_atlas": (
        "D32 shadow atlas (Direct3D proxy)",
        "Scales the main shadow atlas with 32-bit floating-point depth and applies caster and rasterizer bias tuning.",
        "Larger atlases use more GPU time and VRAM. 3× is the default.",
        "win64\\d3d11.dll, win64\\eu_shadow_proxy.ini, win64\\WorldOfTanks.exe (.bak created)",
    ),
    "extend_shadow_detail": (
        "Keep detailed shadows farther out",
        f"Extends the camera-target shadow focus to {TARGET_SHADOW_FOCUS_RANGE:g} m and moves dynamic cascade boundaries farther out.",
        "A larger near cascade covers more ground and may slightly soften close-up shadow edges.",
        "win64\\WorldOfTanks.exe (uses the existing shadow preset table)",
    ),
    "optimize_engine": (
        "Optimize engine CPU and I/O settings",
        "Balances CPU thread scheduling, optimizes Gameface UI worker threads, and trims excessive log growth for smoother frame pacing.",
        "Improves CPU smoothness & reduces micro-stutters.",
        "res\\engine_config.xml (res\\engine_config.xml.bak backup created automatically)",
    ),
    "max_latency": (
        "Low-latency present queue (MaxFrameLatency=1, with Direct3D proxy)",
        "Caps DXGI swap-chain frame queueing to 1 frame ahead for snappier mouse/turret responsiveness (requires Direct3D proxy enabled).",
        "Negligible FPS impact; reduces input latency.",
        "win64\\d3d11.dll, win64\\eu_shadow_proxy.ini",
    ),
    "streaming_mode": (
        "Texture streaming & 4K precache profile",
        "Raises texture streaming budgets and disables slow precache bottlenecks so 4K tank skins load rapidly without blurry pop-in.",
        "Stock: baseline | Midrange: 8 GB VRAM | Enthusiast: needs 16 GB+ VRAM.",
        "res\\streaming_config.xml (.bak created) and precache flags in res\\engine_config.xml",
    ),
    "binary_patch": (
        "Apply Binary Patch (Caster VS Alignment + 300m Distance Unlock)",
        "Applies shadow distance unlock and vertex-shader caster bias alignment (either on disk or in-memory via the Direct3D proxy).",
        "Low GPU cost; prevents detached or floating tank shadows.",
        "win64\\WorldOfTanks.exe (.bak) or in-memory via win64\\d3d11.dll",
    ),
    "patch_disk": (
        "Patch WorldOfTanks.exe Directly on Disk",
        "Writes binary shadow/godray/ASM edits directly into WorldOfTanks.exe instead of patching only in memory at startup.",
        "No FPS difference vs in-memory; creates WorldOfTanks.exe.bak first.",
        "win64\\WorldOfTanks.exe and win64\\WorldOfTanks.exe.bak",
    ),
    "use_wotmod": (
        "Install dynamic-shadow shader package",
        "Installs TankPort's custom DX11 shadow filtering shaders (tightened PCF kernel + smoothstep + auto atlas scaling).",
        "Negligible GPU cost; fixes shadow acne and softens edges.",
        f"mods\\{MOD_DIRECTORY}\\{MOD_NAME}",
    ),
    "dyn_dist": (
        "Dynamic Shadow Distance (m)",
        "Maximum distance in meters where vehicles and dynamic objects cast real-time shadows (stock: 70–100 m, recommended: 300.0 m).",
        "Slight GPU cost at extreme distances (300 m keeps near cascades unchanged).",
        "win64\\WorldOfTanks.exe / win64\\eu_shadow_proxy.ini",
    ),
    "tree_dist": (
        "Tree Shadow Distance (m)",
        "Distance in meters where foliage and trees cast dynamic shadows (stock: 12.0 m, recommended: 50.0 m).",
        "Low GPU cost; 50 m blends naturally; near cascades stay unchanged.",
        "win64\\WorldOfTanks.exe / win64\\eu_shadow_proxy.ini",
    ),
    "caster_scale": (
        "Caster VS Bias Scale",
        "Scales the vertex-shader shadow caster bias to match higher-resolution atlases (stock: 1.00, recommended: 0.20 with 3× atlas).",
        "Zero FPS impact; reduces gaps between tank hulls/tracks and shadows.",
        "win64\\WorldOfTanks.exe / win64\\eu_shadow_proxy.ini",
    ),
    "fixed_cancel": (
        "Cancel Hardcoded +0.0001 VS Bias",
        "Cancels the game's hardcoded 60 mm vertex-shader depth offset via an executable trampoline (stock: 0.0000, recommended: 0.0001).",
        "Zero FPS impact; eliminates floating track/turret shadow gaps.",
        "win64\\WorldOfTanks.exe / win64\\eu_shadow_proxy.ini",
    ),
    "slope_scale": (
        "Rasterizer Slope Bias Scale",
        "Scales Direct3D rasterizer slope-scaled depth bias during shadow-map rendering (stock: 1.00, recommended: 0.20).",
        "Zero FPS impact; fine-tunes shadow self-shadowing vs peter-panning.",
        "win64\\eu_shadow_proxy.ini (read by win64\\d3d11.dll)",
    ),
    "atlas_scale": (
        "Shadow Atlas Scale (1–4×)",
        "Multiplies shadow-map atlas dimensions (2× = 4096×6144 test, 3× = 6144×9216 crisp RU match, 4× = ultra).",
        "3× needs ~8 GB+ VRAM; 4× has steep VRAM/GPU cost.",
        "win64\\eu_shadow_proxy.ini (read by win64\\d3d11.dll)",
    ),
    "upgrade_d32": (
        "Upgrade Shadow Atlas to 32-bit D32_FLOAT",
        "Upgrades shadow-map depth precision from 16-bit D16 to 32-bit floating-point D32_FLOAT to eliminate shadow banding.",
        "Uses ~2× shadow-map VRAM; eliminates shimmering & precision stripes.",
        "win64\\eu_shadow_proxy.ini (read by win64\\d3d11.dll)",
    ),
    "browse": (
        "Browse for WoT EU Folder",
        "Opens a folder picker to point TankPort at your World of Tanks EU installation directory (containing win64\\WorldOfTanks.exe).",
        "Read-only scan; immediately refreshes installation status.",
        "No files modified",
    ),
    "recommended": (
        "Recommended Setup (Preview TankPort 2.0 Sweet Spot)",
        "Pre-selects Universal with 3× D32 Atlas, 300 m/50 m shadows, Water, Terrain & Textures, Godrays, ASM Static Shadows, Engine CPU, Low Latency, Contact Shadows OFF, and auto-detected 4K Streaming.",
        "Balanced TankPort 2.0 sweet spot; nothing is written to disk until you click Apply Profile.",
        "Preview only — click Apply Profile to write changes",
    ),
    "apply": (
        "Apply Profile",
        "Safely backs up stock files first, validates mod conflicts, and atomically applies the selected profile and checkboxes to your WoT EU folder.",
        "Close World of Tanks before applying; full rollback snapshot is saved.",
        "Managed TankPort files inside the selected WoT EU folder",
    ),
    "restore": (
        "Restore Previous",
        "Reverts your WoT EU folder to the exact snapshot saved right before your previous TankPort profile change.",
        "Restores previous files cleanly with zero leftover edits.",
        f"Restores files recorded in .shadow-port\\{MOD_DIRECTORY}\\previous.zip",
    ),
    "refresh": (
        "Refresh Status",
        "Re-scans the selected WoT EU folder on disk and updates every status badge, summary, and UI checkbox.",
        "Read-only scan; modifies no files.",
        "No files modified",
    ),
    "tech_details": (
        "Show Technical Details",
        "Expands a detailed diagnostic panel showing exact byte-patch states, INI flags, XML tuning values, backup paths, and recovery state.",
        "Read-only view for advanced troubleshooting.",
        "No files modified",
    ),
}


class _Tooltip:
    """Lightweight delayed hover tooltip that stays inside screen bounds."""

    def __init__(self, widget: tk.Widget, text: str | object) -> None:
        self.widget = widget
        self._text_source = text
        self._after_id: str | None = None
        self._tip_win: tk.Toplevel | None = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        widget.bind("<Destroy>", self._hide, add="+")

    def _resolve_text(self) -> str:
        if callable(self._text_source):
            return str(self._text_source())
        return str(self._text_source)

    def _schedule(self, _event=None) -> None:
        self._cancel()
        self._after_id = self.widget.after(420, self._show)

    def _cancel(self) -> None:
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None

    def _show(self) -> None:
        self._after_id = None
        text = self._resolve_text().strip()
        if not text or not self.widget.winfo_exists():
            return
        self._destroy_window()
        win = tk.Toplevel(self.widget)
        win.wm_overrideredirect(True)
        try:
            win.wm_attributes("-topmost", True)
        except tk.TclError:
            pass
        frame = tk.Frame(win, bg="#1f2937", bd=1, relief="solid", padx=8, pady=5)
        frame.pack()
        lbl = tk.Label(
            frame,
            text=text,
            justify="left",
            wraplength=360,
            bg="#1f2937",
            fg="#f8fafc",
            font=("Segoe UI", 8),
        )
        lbl.pack()
        win.update_idletasks()
        x = self.widget.winfo_rootx() + 18
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        sw = win.winfo_screenwidth()
        sh = win.winfo_screenheight()
        ww = win.winfo_reqwidth()
        wh = win.winfo_reqheight()
        if x + ww > sw - 8:
            x = max(8, sw - ww - 8)
        if y + wh > sh - 8:
            y = max(8, self.widget.winfo_rooty() - wh - 4)
        win.wm_geometry(f"+{x}+{y}")
        self._tip_win = win

    def _destroy_window(self) -> None:
        if self._tip_win is not None:
            try:
                self._tip_win.destroy()
            except tk.TclError:
                pass
            self._tip_win = None

    def _hide(self, _event=None) -> None:
        self._cancel()
        self._destroy_window()


class ShadowPatcherApp:
    def __init__(self, root: tk.Tk, client: Path) -> None:
        self.root = root
        self.client = client
        self.root.title(f"TankPort for WoT EU — {MOD_DIRECTORY}")
        self.root.resizable(True, True)
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)

        style = ttk.Style(self.root)
        try:
            if "vista" in style.theme_names():
                style.theme_use("vista")
        except tk.TclError:
            pass
        style.configure("TLabel", font=("Segoe UI", 9))
        style.configure("TCheckbutton", font=("Segoe UI", 9))
        style.configure("TButton", font=("Segoe UI", 9))
        style.configure("TLabelframe.Label", font=("Segoe UI", 9, "bold"), foreground="#1f2937")
        style.configure("TNotebook.Tab", font=("Segoe UI", 9, "bold"), padding=(12, 4))

        self.var_client = tk.StringVar(value=str(client))
        self.var_exe_status = tk.StringVar()
        self.var_proxy_status = tk.StringVar()
        self.var_engine_status = tk.StringVar()
        self.var_streaming_status = tk.StringVar()
        self.var_mod_status = tk.StringVar()
        self.var_water_mod_status = tk.StringVar()
        self.var_visual_mod_status = tk.StringVar()
        self.var_bak_status = tk.StringVar()
        self.var_conflicts = tk.StringVar()
        self.var_show_tech = tk.BooleanVar(value=False)
        self.var_tech_details = tk.StringVar(value="")

        self.var_profile = tk.StringVar(value=PROFILE_NAMES["universal"])
        self.var_profile_badge = tk.StringVar()
        self.var_profile_desc = tk.StringVar()

        self.var_help_title = tk.StringVar()
        self.var_help_changes = tk.StringVar()
        self.var_help_impact = tk.StringVar()
        self.var_help_files = tk.StringVar()

        self.var_binary_patch = tk.BooleanVar(value=True)
        self.var_patch_disk = tk.BooleanVar(value=True)
        self.var_max_latency_1 = tk.BooleanVar(value=True)
        self.var_optimize_engine = tk.BooleanVar(value=True)
        self.var_streaming_mode = tk.StringVar(value=STREAMING_LABELS["stock"])
        self.var_frame_pacing = tk.BooleanVar(value=False)
        self.var_godrays = tk.BooleanVar(value=True)
        self.var_asm_shadows = tk.BooleanVar(value=True)
        self.var_use_visual_mod = tk.BooleanVar(value=True)
        self.var_use_wotmod = tk.BooleanVar(value=True)
        self.var_use_water_mod = tk.BooleanVar(value=True)
        self.var_use_ss_shadows = tk.BooleanVar(value=False)
        self.var_universal_shadow_patch = tk.BooleanVar(value=True)
        self.var_universal_atlas = tk.BooleanVar(value=False)
        self.var_universal_atlas_scale = tk.StringVar(value="3")
        self.var_extend_shadow_detail = tk.BooleanVar(value=False)
        self.var_dyn_dist = tk.StringVar(value="300.0")
        self.var_tree_dist = tk.StringVar(value="50.0")
        self.var_caster_scale = tk.StringVar(value="0.20")
        self.var_fixed_cancel = tk.StringVar(value="0.0001")
        self.var_slope_scale = tk.StringVar(value="0.20")
        self.var_atlas_scale = tk.StringVar(value="3")
        self.var_upgrade_d32 = tk.BooleanVar(value=True)
        self.var_log_line = tk.StringVar(value="Ready.")

        self._badge_widgets: dict[str, tk.Label] = {}
        self._status_tooltips: dict[str, str] = {}
        self._tooltips: list[_Tooltip] = []
        self._wrap_targets: list[tuple[tk.Widget, int]] = []

        self._busy = False
        self._build_ui()
        self._editable_widgets = []
        pending = list(self.root.winfo_children())
        while pending:
            widget = pending.pop()
            pending.extend(widget.winfo_children())
            if isinstance(widget, (ttk.Entry, ttk.Combobox, ttk.Spinbox, ttk.Checkbutton,
                                   ttk.Radiobutton, tk.Entry, tk.Checkbutton, tk.Radiobutton, tk.Scale)):
                self._editable_widgets.append(widget)
        self.root.protocol("WM_DELETE_WINDOW", self._close_window)
        self.refresh_status(sync_fields=True, sync_profile=True)
        self._show_help("profile_universal")

        self.root.update_idletasks()
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        req_w = max(880, self.body_frame.winfo_reqwidth() + 8)
        req_h = self.body_frame.winfo_reqheight() + self.bottom_frame.winfo_reqheight() + 8
        init_w = min(req_w, max(760, screen_w - 40))
        init_h = min(req_h, max(540, screen_h - 110))
        self.root.geometry(f"{init_w}x{init_h}")
        self.root.minsize(min(780, screen_w - 40), min(520, screen_h - 120))
        self.root.bind("<Configure>", self._on_window_resize, add="+")
        self.root.after_idle(self._sync_scroll_region)

    def _add_tooltip(self, widget: tk.Widget, text: str | object) -> None:
        self._tooltips.append(_Tooltip(widget, text))

    def _bind_help(self, widget: tk.Widget, help_key: str) -> None:
        widget.bind("<Enter>", lambda _e, k=help_key: self._show_help(k), add="+")
        widget.bind("<FocusIn>", lambda _e, k=help_key: self._show_help(k), add="+")

    def _show_help(self, help_key: str) -> None:
        entry = OPTION_HELP.get(help_key)
        if entry is None:
            return
        title, changes, impact, files = entry
        self.var_help_title.set(title)
        self.var_help_changes.set(changes)
        self.var_help_impact.set(impact)
        self.var_help_files.set(files)

    def _set_badge(self, key: str, label: str, tone: str) -> None:
        widget = self._badge_widgets[key]
        palette = BADGE_STYLES[tone]
        widget.config(
            text=label,
            bg=palette["bg"],
            fg=palette["fg"],
            highlightbackground=palette["bd"],
        )

    def _sync_scroll_region(self, _event=None) -> None:
        if not hasattr(self, "scroll_canvas"):
            return
        self.scroll_canvas.configure(scrollregion=self.scroll_canvas.bbox("all"))
        req_h = self.body_frame.winfo_reqheight()
        vis_h = self.scroll_canvas.winfo_height()
        if vis_h > 1 and req_h > vis_h + 2:
            self.vbar.grid()
        else:
            self.vbar.grid_remove()
            self.scroll_canvas.yview_moveto(0.0)

    def _on_canvas_configure(self, event) -> None:
        self.scroll_canvas.itemconfigure(self._canvas_window_id, width=event.width)
        self._sync_scroll_region()

    def _on_mousewheel(self, event) -> None:
        if not self.vbar.winfo_ismapped():
            return
        delta = int(-1 * (event.delta / 120)) if event.delta else 0
        if delta:
            self.scroll_canvas.yview_scroll(delta, "units")

    def _on_window_resize(self, event=None) -> None:
        if event is not None and event.widget is not self.root:
            return
        width = max(760, self.root.winfo_width())
        for widget, reserve in self._wrap_targets:
            try:
                widget.config(wraplength=max(360, width - reserve))
            except tk.TclError:
                pass
        self._sync_scroll_region()

    def _toggle_tech_details(self) -> None:
        if self.var_show_tech.get():
            self.tech_frame.grid()
        else:
            self.tech_frame.grid_remove()
        self.root.update_idletasks()
        screen_h = self.root.winfo_screenheight()
        cur_w = max(self.root.winfo_width(), self.root.winfo_reqwidth())
        need_h = self.body_frame.winfo_reqheight() + self.bottom_frame.winfo_reqheight() + 8
        target_h = min(need_h, max(540, screen_h - 110))
        if abs(target_h - self.root.winfo_height()) > 4:
            self.root.geometry(f"{cur_w}x{target_h}")
        self.root.update_idletasks()
        self._sync_scroll_region()

    def _build_ui(self) -> None:
        # Row 0: Scrollable body container (auto-hides scrollbar when everything fits)
        body_wrap = ttk.Frame(self.root)
        body_wrap.grid(row=0, column=0, sticky="nsew")
        body_wrap.columnconfigure(0, weight=1)
        body_wrap.rowconfigure(0, weight=1)

        try:
            bg_color = ttk.Style(self.root).lookup("TFrame", "background") or self.root.cget("bg")
        except tk.TclError:
            bg_color = self.root.cget("bg")
        self.scroll_canvas = tk.Canvas(body_wrap, highlightthickness=0, bd=0, background=bg_color)
        self.scroll_canvas.grid(row=0, column=0, sticky="nsew")
        self.vbar = ttk.Scrollbar(body_wrap, orient="vertical", command=self.scroll_canvas.yview)
        self.vbar.grid(row=0, column=1, sticky="ns")
        self.scroll_canvas.configure(yscrollcommand=self.vbar.set)

        self.body_frame = ttk.Frame(self.scroll_canvas, padding=(12, 8, 12, 4))
        self.body_frame.columnconfigure(0, weight=1)
        self._canvas_window_id = self.scroll_canvas.create_window((0, 0), window=self.body_frame, anchor="nw")
        self.scroll_canvas.bind("<Configure>", self._on_canvas_configure, add="+")
        self.body_frame.bind("<Configure>", self._sync_scroll_region, add="+")
        self.root.bind_all("<MouseWheel>", self._on_mousewheel, add="+")
        self.vbar.grid_remove()

        main = self.body_frame

        # Client Path Row
        path_frame = ttk.Frame(main)
        path_frame.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        path_frame.columnconfigure(1, weight=1)
        ttk.Label(path_frame, text="WoT EU Folder:", font=("Segoe UI", 9, "bold")).grid(
            row=0, column=0, sticky="w"
        )
        entry_client = self.entry_client = ttk.Entry(path_frame, textvariable=self.var_client)
        entry_client.grid(row=0, column=1, padx=(8, 6), sticky="ew")
        entry_client.bind("<Return>", lambda _e: self.refresh_status(sync_fields=True, sync_profile=True))
        btn_browse = self.btn_browse = ttk.Button(path_frame, text="Browse...", command=self.on_browse, width=10)
        btn_browse.grid(row=0, column=2, sticky="e")
        self._bind_help(btn_browse, "browse")
        self._add_tooltip(btn_browse, "Choose your World of Tanks EU folder (contains win64\\WorldOfTanks.exe).")

        # Status Frame
        status_frame = ttk.LabelFrame(main, text="Current Installation Status", padding=(10, 4, 10, 5))
        status_frame.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        status_frame.columnconfigure(2, weight=1)

        status_rows = (
            ("exe", "Game Executable", self.var_exe_status),
            ("proxy", "Direct3D Proxy", self.var_proxy_status),
            ("engine", "Engine CPU & I/O", self.var_engine_status),
            ("streaming", "4K Texture Streaming", self.var_streaming_status),
            ("mod", "Shadow Shaders", self.var_mod_status),
            ("water", "Shallow Water Effects", self.var_water_mod_status),
            ("visual", "Terrain & Textures", self.var_visual_mod_status),
            ("bak", "Automatic Backup", self.var_bak_status),
        )
        for idx, (key, title, var) in enumerate(status_rows):
            lbl_name = ttk.Label(status_frame, text=f"{title}:", font=("Segoe UI", 9, "bold"))
            lbl_name.grid(row=idx, column=0, sticky="w", pady=0)

            badge = tk.Label(
                status_frame,
                text="—",
                font=("Segoe UI", 8, "bold"),
                width=12,
                anchor="center",
                padx=4,
                pady=0,
                highlightthickness=1,
                relief="flat",
            )
            badge.grid(row=idx, column=1, sticky="w", padx=(10, 8), pady=1)
            self._badge_widgets[key] = badge

            lbl_summary = tk.Label(
                status_frame,
                textvariable=var,
                font=("Segoe UI", 9),
                fg="#1f2937",
                anchor="w",
                justify="left",
            )
            lbl_summary.grid(row=idx, column=2, sticky="ew", pady=0)
            self._wrap_targets.append((lbl_summary, 300))

            tip_fn = lambda k=key: self._status_tooltips.get(k, "")
            for w in (lbl_name, badge, lbl_summary):
                self._add_tooltip(w, tip_fn)

        self.lbl_conflicts = tk.Label(
            status_frame,
            textvariable=self.var_conflicts,
            wraplength=760,
            justify="left",
            anchor="w",
            fg="#9a3412",
            bg="#fff7ed",
            padx=8,
            pady=3,
            highlightthickness=1,
            highlightbackground="#fdba74",
            font=("Segoe UI", 8),
        )
        self.lbl_conflicts.grid(row=8, column=0, columnspan=3, sticky="ew", pady=(3, 1))
        self.lbl_conflicts.grid_remove()
        self._wrap_targets.append((self.lbl_conflicts, 60))

        tech_toggle_row = ttk.Frame(status_frame)
        tech_toggle_row.grid(row=9, column=0, columnspan=3, sticky="ew", pady=(3, 0))
        tech_toggle_row.columnconfigure(1, weight=1)
        chk_tech = ttk.Checkbutton(
            tech_toggle_row,
            text="Show technical details",
            variable=self.var_show_tech,
            command=self._toggle_tech_details,
        )
        chk_tech.grid(row=0, column=0, sticky="w")
        self._bind_help(chk_tech, "tech_details")
        self._add_tooltip(chk_tech, "Reveal raw binary offsets, INI flags, XML metrics, and backup paths.")
        ttk.Label(
            tech_toggle_row,
            text="Hover any status row or option for details",
            foreground="#64748b",
            font=("Segoe UI", 8),
        ).grid(row=0, column=1, sticky="e")

        self.tech_frame = tk.Frame(
            status_frame,
            bg="#f8fafc",
            highlightthickness=1,
            highlightbackground="#cbd5e1",
            padx=6,
            pady=4,
        )
        self.tech_frame.grid(row=10, column=0, columnspan=3, sticky="ew", pady=(4, 1))
        self.tech_frame.columnconfigure(0, weight=1)
        self.txt_tech_details = tk.Text(
            self.tech_frame,
            height=6,
            font=("Consolas", 8),
            bg="#f8fafc",
            fg="#334155",
            bd=0,
            highlightthickness=0,
            wrap="word",
            state="disabled",
            cursor="arrow",
        )
        self.txt_tech_details.grid(row=0, column=0, sticky="ew")
        tech_scroll = ttk.Scrollbar(self.tech_frame, orient="vertical", command=self.txt_tech_details.yview)
        tech_scroll.grid(row=0, column=1, sticky="ns")
        self.txt_tech_details.configure(yscrollcommand=tech_scroll.set)
        self.tech_frame.grid_remove()

        # Profile Selector + Description Banner
        profile_card = tk.Frame(
            main,
            bg="#f8fafc",
            highlightthickness=1,
            highlightbackground="#cbd5e1",
            padx=10,
            pady=5,
        )
        profile_card.grid(row=2, column=0, sticky="ew", pady=(0, 6))
        profile_card.columnconfigure(2, weight=1)

        tk.Label(
            profile_card,
            text="Profile:",
            font=("Segoe UI", 9, "bold"),
            bg="#f8fafc",
            fg="#0f172a",
        ).grid(row=0, column=0, sticky="w")

        self.profile_selector = ttk.Combobox(
            profile_card,
            values=tuple(PROFILE_NAMES.values()),
            textvariable=self.var_profile,
            state="readonly",
            width=20,
        )
        self.profile_selector.grid(row=0, column=1, padx=(8, 8), sticky="w")
        self.profile_selector.bind("<<ComboboxSelected>>", self._update_profile_controls)
        self.profile_selector.bind("<Enter>", lambda _e: self._show_profile_help(), add="+")
        self.profile_selector.bind("<FocusIn>", lambda _e: self._show_profile_help(), add="+")

        self.lbl_profile_badge = tk.Label(
            profile_card,
            textvariable=self.var_profile_badge,
            font=("Segoe UI", 8, "bold"),
            padx=7,
            pady=1,
            highlightthickness=1,
        )
        self.lbl_profile_badge.grid(row=0, column=2, sticky="w")

        self.lbl_profile_desc = tk.Label(
            profile_card,
            textvariable=self.var_profile_desc,
            font=("Segoe UI", 8),
            bg="#f8fafc",
            fg="#334155",
            justify="left",
            anchor="w",
            wraplength=810,
        )
        self.lbl_profile_desc.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(3, 0))
        self._wrap_targets.append((self.lbl_profile_desc, 56))

        # Tabs
        self.tabs = ttk.Notebook(main)
        self.tabs.grid(row=3, column=0, sticky="ew", pady=(0, 6))
        options = ttk.Frame(self.tabs, padding=(10, 6, 10, 6))
        engine = ttk.Frame(self.tabs, padding=(10, 6, 10, 6))
        cfg_frame = ttk.Frame(self.tabs, padding=(10, 6, 10, 6))
        options.columnconfigure(0, weight=1)
        engine.columnconfigure(0, weight=1)
        cfg_frame.columnconfigure(2, weight=1)
        self.tabs.add(options, text="Visuals")
        self.tabs.add(engine, text="Engine")
        self.tabs.add(cfg_frame, text="Offline replay")
        self.tabs.enable_traversal()
        self.tabs.bind("<<NotebookTabChanged>>", lambda _e: self.root.after_idle(self._sync_scroll_region), add="+")

        # Visuals Tab
        self.optional_controls = []
        visual_items = (
            (
                "Shallow-water effects",
                "Adds Lesta water waves, wakes, and splashes to all tanks.",
                self.var_use_water_mod,
                "water",
                False,
            ),
            (
                "Terrain and textures",
                "Improves terrain detail and prevents blurry tank textures (auto-merges with 4K mods).",
                self.var_use_visual_mod,
                "visual",
                False,
            ),
            (
                "Tank contact shadows (Experimental — off by default)",
                "Adds ground contact shadows under vehicles — can cause dark halos/artifacts; keep OFF for most players.",
                self.var_use_ss_shadows,
                "ss_shadows",
                False,
            ),
            (
                "Volumetric godrays (150 m Ultra + High/Max unlock)",
                "Extends volumetric sunbeam range to 150 m and unlocks godrays on High/Max presets.",
                self.var_godrays,
                "godrays",
                False,
            ),
            (
                "ASM static shadows upgrade (+ 32-bit D32 with atlas proxy)",
                "Sharpens distant terrain & building static shadows (uses 32-bit depth when proxy is enabled).",
                self.var_asm_shadows,
                "asm_shadows",
                False,
            ),
        )
        row_cursor = 0
        for label, subtitle, variable, help_key, _ in visual_items:
            control = ttk.Checkbutton(options, text=label, variable=variable)
            control.grid(row=row_cursor, column=0, sticky="w", pady=(1, 0))
            sub_lbl = ttk.Label(options, text=subtitle, foreground="#57606a", font=("Segoe UI", 8))
            sub_lbl.grid(row=row_cursor + 1, column=0, sticky="w", padx=(20, 0), pady=(0, 2))
            self._wrap_targets.append((sub_lbl, 80))
            self._bind_help(control, help_key)
            self._bind_help(sub_lbl, help_key)
            self.optional_controls.append(control)
            row_cursor += 2

        self.universal_shadow_control = ttk.Checkbutton(
            options,
            text="Tune executable shadows (300 m dynamic, 50 m trees)",
            variable=self.var_universal_shadow_patch,
            command=self._update_shadow_quality_controls,
        )
        self.universal_shadow_control.grid(row=row_cursor, column=0, sticky="w", pady=(1, 0))
        sub_ushadow = ttk.Label(
            options,
            text="Extends tank shadow reach from 70 m to 300 m and tree shadows from 12 m to 50 m.",
            foreground="#57606a",
            font=("Segoe UI", 8),
        )
        sub_ushadow.grid(row=row_cursor + 1, column=0, sticky="w", padx=(20, 0), pady=(0, 2))
        self._wrap_targets.append((sub_ushadow, 80))
        self._bind_help(self.universal_shadow_control, "universal_shadow_patch")
        self._bind_help(sub_ushadow, "universal_shadow_patch")
        row_cursor += 2

        self.extended_shadow_detail_control = ttk.Checkbutton(
            options, text="Keep detailed shadows farther out", variable=self.var_extend_shadow_detail,
        )
        self.extended_shadow_detail_control.grid(row=row_cursor, column=0, sticky="w", pady=(1, 2))
        self._bind_help(self.extended_shadow_detail_control, "extend_shadow_detail")
        self._add_tooltip(self.extended_shadow_detail_control, "Keeps the camera target in the fine shadow cascade farther out when it fits.")
        row_cursor += 1

        atlas_row = ttk.Frame(options)
        atlas_row.grid(row=row_cursor, column=0, sticky="w", pady=(1, 0))
        self.universal_atlas_control = ttk.Checkbutton(
            atlas_row,
            text="D32 shadow atlas (Direct3D proxy)",
            variable=self.var_universal_atlas,
            command=self._update_shadow_quality_controls,
        )
        self.universal_atlas_control.grid(row=0, column=0, sticky="w")
        ttk.Label(atlas_row, text="Scale (×)").grid(row=0, column=1, padx=(12, 4))
        self.universal_atlas_combo = ttk.Combobox(
            atlas_row, state="readonly", width=3, values=tuple(str(scale) for scale in UNIVERSAL_ATLAS_SCALES),
            textvariable=self.var_universal_atlas_scale,
        )
        self.universal_atlas_combo.grid(row=0, column=2)
        sub_uatlas = ttk.Label(
            options,
            text="Main atlas memory at 2×, 3×, or 4× D32 is 96, 216, or 384 MiB per texture before driver overhead.",
            foreground="#57606a",
            font=("Segoe UI", 8),
        )
        sub_uatlas.grid(row=row_cursor + 1, column=0, sticky="w", padx=(20, 0), pady=(0, 1))
        self._wrap_targets.append((sub_uatlas, 80))
        self._bind_help(self.universal_atlas_control, "universal_atlas")
        self._bind_help(self.universal_atlas_combo, "universal_atlas")
        self._bind_help(sub_uatlas, "universal_atlas")

        # Engine Tab
        self.engine_control = ttk.Checkbutton(
            engine,
            text="Optimize engine CPU and I/O settings",
            variable=self.var_optimize_engine,
        )
        self.engine_control.grid(row=0, column=0, sticky="w", pady=(2, 0))
        sub_eng = ttk.Label(
            engine,
            text="Tunes CPU thread balancing, Gameface UI worker threads, and log limits to reduce stutters.",
            foreground="#57606a",
            font=("Segoe UI", 8),
        )
        sub_eng.grid(row=1, column=0, sticky="w", padx=(20, 0), pady=(0, 6))
        self._wrap_targets.append((sub_eng, 80))
        self._bind_help(self.engine_control, "optimize_engine")
        self._bind_help(sub_eng, "optimize_engine")

        self.latency_control = ttk.Checkbutton(
            engine,
            text="Low-latency present queue (MaxFrameLatency=1, with Direct3D proxy)",
            variable=self.var_max_latency_1,
        )
        self.latency_control.grid(row=2, column=0, sticky="w", pady=(2, 0))
        sub_lat = ttk.Label(
            engine,
            text="Limits GPU frame queueing to 1 frame for snappier mouse/turret response when the Direct3D proxy is active.",
            foreground="#57606a",
            font=("Segoe UI", 8),
        )
        sub_lat.grid(row=3, column=0, sticky="w", padx=(20, 0), pady=(0, 8))
        self._wrap_targets.append((sub_lat, 80))
        self._bind_help(self.latency_control, "max_latency")
        self._bind_help(sub_lat, "max_latency")

        streaming_row = ttk.Frame(engine)
        streaming_row.grid(row=4, column=0, sticky="w", pady=(2, 0))
        lbl_strm = ttk.Label(streaming_row, text="Texture streaming & 4K precache profile:", font=("Segoe UI", 9, "bold"))
        lbl_strm.grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.streaming_combo = ttk.Combobox(
            streaming_row,
            values=tuple(STREAMING_LABELS.values()),
            textvariable=self.var_streaming_mode,
            state="readonly",
            width=26,
        )
        self.streaming_combo.grid(row=0, column=1, sticky="w")
        self.streaming_combo.bind("<<ComboboxSelected>>", self._update_frame_pacing_control)
        sub_strm = ttk.Label(
            engine,
            text="Sets the texture and geometry streaming budgets.",
            foreground="#57606a",
            font=("Segoe UI", 8),
        )
        sub_strm.grid(row=5, column=0, sticky="w", padx=(2, 0), pady=(2, 4))
        self._wrap_targets.append((sub_strm, 80))
        for w in (lbl_strm, self.streaming_combo, sub_strm):
            self._bind_help(w, "streaming_mode")

        self.frame_pacing_control = ttk.Checkbutton(
            engine, text="Smooth combat streaming", variable=self.var_frame_pacing,
        )
        self.frame_pacing_control.grid(row=6, column=0, sticky="w", pady=(2, 0))
        pacing_note = ttk.Label(
            engine,
            text=(
                f"Uses {FRAME_PACING_PRECACHE} texture precache and streaming rate "
                f"{FRAME_PACING_LOADRATE}. Battle loading may take longer."
            ),
            foreground="#57606a",
            font=("Segoe UI", 8),
        )
        pacing_note.grid(row=7, column=0, sticky="w", padx=(20, 0), pady=(0, 4))
        self._wrap_targets.append((pacing_note, 80))

        # Offline Replay Tab
        ttk.Label(
            cfg_frame,
            text="Select the Replay Original profile above to enable these advanced offline replay & tuning controls.",
            foreground="#475569",
            font=("Segoe UI", 8),
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 4))

        toggles = [
            ("Apply Binary Patch (Caster VS Alignment + 300m Distance Unlock)", self.var_binary_patch, "binary_patch"),
            ("Patch WorldOfTanks.exe Directly on Disk (creates .bak backup)", self.var_patch_disk, "patch_disk"),
            ("Install dynamic-shadow shader package", self.var_use_wotmod, "use_wotmod"),
        ]
        for row_idx, (text, var, help_key) in enumerate(toggles, start=1):
            chk = ttk.Checkbutton(cfg_frame, text=text, variable=var)
            chk.grid(row=row_idx, column=0, columnspan=3, sticky="w", pady=1)
            self._bind_help(chk, help_key)

        rows = [
            ("Dynamic Shadow Distance (m):", self.var_dyn_dist, "(stock: 70.0 / 100m cap, recommended: 300.0)", "dyn_dist"),
            ("Tree Shadow Distance (m):", self.var_tree_dist, "(stock: 12.0, recommended: 50.0)", "tree_dist"),
            ("Caster VS Bias Scale:", self.var_caster_scale, "(stock: 1.00, recommended: 0.20)", "caster_scale"),
            ("Cancel Hardcoded +0.0001 VS Bias:", self.var_fixed_cancel, "(stock: 0.0000, removes 60mm offset: 0.0001)", "fixed_cancel"),
            ("Rasterizer Slope Bias Scale:", self.var_slope_scale, "(stock: 1.00, recommended: 0.20)", "slope_scale"),
        ]
        base_row = 1 + len(toggles)
        for idx, (label, var, hint, help_key) in enumerate(rows, start=base_row):
            lbl = ttk.Label(cfg_frame, text=label)
            lbl.grid(row=idx, column=0, sticky="w", pady=1)
            ent = ttk.Entry(cfg_frame, textvariable=var, width=10)
            ent.grid(row=idx, column=1, sticky="w", padx=(8, 8), pady=1)
            hlbl = ttk.Label(cfg_frame, text=hint, foreground="#57606a", font=("Segoe UI", 8))
            hlbl.grid(row=idx, column=2, sticky="w", pady=1)
            for w in (lbl, ent, hlbl):
                self._bind_help(w, help_key)

        atlas_row = base_row + len(rows)
        lbl_atlas = ttk.Label(cfg_frame, text="Shadow Atlas Scale (1-4):")
        lbl_atlas.grid(row=atlas_row, column=0, sticky="w", pady=2)
        atlas_sub = ttk.Frame(cfg_frame)
        atlas_sub.grid(row=atlas_row, column=1, columnspan=2, sticky="w", padx=(8, 0), pady=2)
        spin_atlas = ttk.Spinbox(atlas_sub, from_=1, to=4, textvariable=self.var_atlas_scale, width=6)
        spin_atlas.grid(row=0, column=0, sticky="w")
        lbl_atlas_hint = ttk.Label(atlas_sub, text="(2× test, 3× original)", foreground="#57606a", font=("Segoe UI", 8))
        lbl_atlas_hint.grid(row=0, column=1, padx=(6, 12))
        chk_d32 = ttk.Checkbutton(atlas_sub, text="Upgrade to 32-bit D32_FLOAT", variable=self.var_upgrade_d32)
        chk_d32.grid(row=0, column=2, sticky="w")
        for w in (lbl_atlas, spin_atlas, lbl_atlas_hint):
            self._bind_help(w, "atlas_scale")
        self._bind_help(chk_d32, "upgrade_d32")

        # Interactive "What This Does" Option Details Card (Fixed height — never jumps layout)
        help_frame = ttk.LabelFrame(main, text="What This Does (Option Details)", padding=(10, 4, 10, 5))
        help_frame.grid(row=4, column=0, sticky="ew", pady=(0, 2))
        help_frame.columnconfigure(1, weight=1)

        tk.Label(
            help_frame,
            textvariable=self.var_help_title,
            font=("Segoe UI", 9, "bold"),
            fg="#0f172a",
            anchor="w",
        ).grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 2))

        ttk.Label(help_frame, text="In-game change:", font=("Segoe UI", 8, "bold"), foreground="#475569").grid(
            row=1, column=0, sticky="nw", padx=(0, 8)
        )
        lbl_h_changes = tk.Label(
            help_frame,
            textvariable=self.var_help_changes,
            font=("Segoe UI", 8),
            fg="#1e293b",
            anchor="nw",
            justify="left",
            height=2,
            wraplength=700,
        )
        lbl_h_changes.grid(row=1, column=1, sticky="ew")
        self._wrap_targets.append((lbl_h_changes, 160))

        ttk.Label(help_frame, text="FPS / VRAM impact:", font=("Segoe UI", 8, "bold"), foreground="#475569").grid(
            row=2, column=0, sticky="nw", padx=(0, 8)
        )
        lbl_h_impact = tk.Label(
            help_frame,
            textvariable=self.var_help_impact,
            font=("Segoe UI", 8, "bold"),
            fg="#137333",
            anchor="nw",
            justify="left",
            height=1,
            wraplength=700,
        )
        lbl_h_impact.grid(row=2, column=1, sticky="ew")
        self._wrap_targets.append((lbl_h_impact, 160))

        ttk.Label(help_frame, text="Files touched:", font=("Segoe UI", 8, "bold"), foreground="#475569").grid(
            row=3, column=0, sticky="nw", padx=(0, 8)
        )
        lbl_h_files = tk.Label(
            help_frame,
            textvariable=self.var_help_files,
            font=("Segoe UI", 8),
            fg="#475569",
            anchor="nw",
            justify="left",
            height=1,
            wraplength=700,
        )
        lbl_h_files.grid(row=3, column=1, sticky="ew")
        self._wrap_targets.append((lbl_h_files, 160))

        # Row 1: Pinned Action Bar + Footer (opaque frame always visible regardless of scroll/DPI)
        self.bottom_frame = tk.Frame(self.root, bg=bg_color, padx=12, pady=4)
        self.bottom_frame.grid(row=1, column=0, sticky="ew")
        self.bottom_frame.columnconfigure(0, weight=1)
        self.bottom_frame.lift()

        ttk.Separator(self.bottom_frame, orient="horizontal").grid(row=0, column=0, sticky="ew", pady=(0, 6))

        btn_frame = ttk.Frame(self.bottom_frame)
        btn_frame.grid(row=1, column=0, sticky="ew", pady=(0, 4))

        self.btn_enable = tk.Button(
            btn_frame,
            text="Apply Profile",
            command=self.on_enable,
            bg="#1e7e34",
            fg="white",
            activebackground="#155d27",
            activeforeground="white",
            font=("Segoe UI", 10, "bold"),
            padx=14,
            pady=4,
            relief="raised",
            cursor="hand2",
        )
        self.btn_enable.grid(row=0, column=0, padx=(0, 8))
        self._bind_help(self.btn_enable, "apply")
        self._add_tooltip(self.btn_enable, "Backup stock files if needed and apply the selected profile to disk.")

        self.btn_preview = ttk.Button(btn_frame, text="Preview Changes", command=lambda: self.on_enable(preview=True))
        self.btn_preview.grid(row=0, column=1, padx=(0, 8), ipady=3)
        self._add_tooltip(self.btn_preview, "Show the planned file changes and which texture rules will be used.")

        self.btn_recommended = tk.Button(
            btn_frame,
            text="Recommended Setup",
            command=self.on_recommended_setup,
            bg="#0b57d0",
            fg="white",
            activebackground="#0842a0",
            activeforeground="white",
            font=("Segoe UI", 9, "bold"),
            padx=12,
            pady=4,
            relief="raised",
            cursor="hand2",
        )
        self.btn_recommended.grid(row=0, column=2, padx=(0, 8))
        self._bind_help(self.btn_recommended, "recommended")
        self._add_tooltip(
            self.btn_recommended,
            "Stage the TankPort 2.0 sweet spot in the UI (preview only until you click Apply Profile).",
        )

        self.btn_restore = ttk.Button(btn_frame, text="Restore Previous", command=self.on_restore)
        self.btn_restore.grid(row=0, column=3, padx=(0, 8), ipady=3)
        self._bind_help(self.btn_restore, "restore")
        self._add_tooltip(self.btn_restore, "Roll back to the snapshot saved before your last profile change.")

        self.btn_refresh = ttk.Button(
            btn_frame,
            text="Refresh Status",
            command=lambda: self.refresh_status(sync_fields=True),
        )
        self.btn_refresh.grid(row=0, column=4, ipady=3)
        self._bind_help(self.btn_refresh, "refresh")
        self._add_tooltip(self.btn_refresh, "Re-read the WoT EU folder and refresh status indicators.")

        lbl_footer = ttk.Label(self.bottom_frame, textvariable=self.var_log_line, foreground="#334155", font=("Segoe UI", 8))
        lbl_footer.grid(row=2, column=0, sticky="ew", pady=(1, 0))
        self._wrap_targets.append((lbl_footer, 40))

        self.replay_controls = [
            widget for parent in (cfg_frame, atlas_sub) for widget in parent.winfo_children()
            if isinstance(widget, (ttk.Checkbutton, ttk.Entry, ttk.Spinbox))
        ]
        self._update_profile_controls()

    def _selected_profile_key(self) -> str:
        current = self.var_profile.get()
        return next((k for k, v in PROFILE_NAMES.items() if v == current), "universal")

    def _show_profile_help(self) -> None:
        self._show_help(f"profile_{self._selected_profile_key()}")

    def _update_profile_controls(self, event=None) -> None:
        profile = self.var_profile.get()
        key = self._selected_profile_key()
        badge_text, tone, desc = PROFILE_DESCRIPTIONS[key]
        palette = BADGE_STYLES[tone]
        self.var_profile_badge.set(badge_text)
        self.lbl_profile_badge.config(
            bg=palette["bg"],
            fg=palette["fg"],
            highlightbackground=palette["bd"],
        )
        self.var_profile_desc.set(desc)
        if event is not None:
            self._show_help(f"profile_{key}")

        for widget in self.replay_controls:
            widget.state(["!disabled"] if profile == PROFILE_NAMES["replay"] else ["disabled"])
        for widget in (*self.optional_controls, self.engine_control, self.latency_control, self.streaming_combo):
            widget.state(["disabled"] if profile == PROFILE_NAMES["stock"] else ["!disabled"])
        for widget in (self.universal_shadow_control, self.universal_atlas_control):
            widget.state(["!disabled"] if profile == PROFILE_NAMES["universal"] else ["disabled"])
        self._update_shadow_quality_controls()
        self._update_frame_pacing_control()

    def _update_shadow_quality_controls(self) -> None:
        universal = self._selected_profile_key() == "universal"
        self.universal_atlas_combo.state(["!disabled"] if universal and self.var_universal_atlas.get() else ["disabled"])
        self.extended_shadow_detail_control.state(
            ["!disabled"] if universal and self.var_universal_shadow_patch.get() else ["disabled"]
        )

    def _update_frame_pacing_control(self, _event=None) -> None:
        available = (
            self._selected_profile_key() != "stock" and self.var_streaming_mode.get() != STREAMING_LABELS["stock"]
        )
        self.frame_pacing_control.state(["!disabled"] if available else ["disabled"])

    def on_browse(self) -> None:
        current = self._current_client()
        initial = str(current) if current.is_dir() else None
        chosen = filedialog.askdirectory(
            parent=self.root,
            initialdir=initial,
            title="Select World of Tanks EU Client Folder",
        )
        if not chosen:
            return
        self.var_client.set(str(Path(chosen)))
        self.refresh_status(sync_fields=True, sync_profile=True)
        self.var_log_line.set(f"Loaded status for {chosen}")

    def on_recommended_setup(self) -> None:
        client = self._current_client()
        has_4k = has_4k_texture_mods(client)
        self.var_profile.set(PROFILE_NAMES["universal"])
        self.var_universal_atlas.set(True)
        self.var_universal_atlas_scale.set("3")
        self.var_universal_shadow_patch.set(True)
        self.var_use_water_mod.set(True)
        self.var_use_visual_mod.set(True)
        self.var_godrays.set(True)
        self.var_asm_shadows.set(True)
        self.var_use_ss_shadows.set(False)
        self.var_optimize_engine.set(True)
        self.var_max_latency_1.set(True)
        self.var_streaming_mode.set(STREAMING_LABELS["enthusiast" if has_4k else "stock"])
        self.var_binary_patch.set(True)
        self.var_patch_disk.set(True)
        self.var_use_wotmod.set(True)
        self.var_dyn_dist.set("300.0")
        self.var_tree_dist.set("50.0")
        self.var_caster_scale.set("0.20")
        self.var_fixed_cancel.set("0.0001")
        self.var_slope_scale.set("0.20")
        self.var_atlas_scale.set("3")
        self.var_upgrade_d32.set(True)
        self._update_profile_controls()
        self._show_help("recommended")
        strm_note = "Enthusiast (4K mods detected)" if has_4k else "Stock (no 4K mods detected)"
        self.var_log_line.set(
            f"Recommended TankPort 2.0 setup staged (4K streaming: {strm_note}). "
            "No files written yet — click Apply Profile to install."
        )

    def _current_client(self) -> Path:
        return Path(self.var_client.get().strip() or str(DEFAULT_CLIENT))

    def _read_fields(self, client: Path) -> ProxySettings:
        s = load_ini(client / "win64/eu_shadow_proxy.ini")
        if s.universal_atlas:
            s = ProxySettings()
        s.binary_patch = bool(self.var_binary_patch.get())
        s.patch_disk = bool(self.var_patch_disk.get())
        s.max_frame_latency = 1 if self.var_max_latency_1.get() else 0
        s.optimize_engine_config = bool(self.var_optimize_engine.get())
        s.streaming_mode = STREAMING_FROM_LABEL.get(self.var_streaming_mode.get(), "stock")
        s.frame_pacing = s.streaming_mode != "stock" and self.var_frame_pacing.get()
        s.volumetric_godrays = bool(self.var_godrays.get())
        s.asm_static_shadows = bool(self.var_asm_shadows.get())
        s.use_visual_mod = bool(self.var_use_visual_mod.get())
        s.use_wotmod = bool(self.var_use_wotmod.get())
        s.use_water_mod = bool(self.var_use_water_mod.get())
        s.use_ss_shadows = bool(self.var_use_ss_shadows.get())
        s.dynamic_shadow_distance = _clamp_float(float(self.var_dyn_dist.get()), 70.0, 600.0)
        s.tree_shadow_distance = _clamp_float(float(self.var_tree_dist.get()), 12.0, 150.0)
        s.caster_bias_scale = _clamp_float(float(self.var_caster_scale.get()), 0.0, 2.0)
        s.caster_fixed_bias_cancel = _clamp_float(float(self.var_fixed_cancel.get()), 0.0, 0.01)
        s.slope_bias_scale = float(self.var_slope_scale.get())
        s.atlas_scale = _clamp_int(int(float(self.var_atlas_scale.get())), 1, 4)
        s.upgrade_depth32 = bool(self.var_upgrade_d32.get())
        return s

    def _close_window(self) -> None:
        if self._busy:
            self.var_log_line.set("Please wait for the current operation to finish.")
        else:
            self.root.destroy()

    def _run_background(self, task, complete, failure_title: str) -> None:
        if self._busy:
            return
        self._busy = True
        controls = list(dict.fromkeys((self.btn_enable, self.btn_preview, self.btn_recommended,
                                       self.btn_restore, self.btn_refresh, self.btn_browse,
                                       *self._editable_widgets)))
        previous = ["disabled" if (widget.instate(["disabled"]) if isinstance(widget, ttk.Widget)
                                   else str(widget.cget("state")) == "disabled") else "normal"
                    for widget in controls]
        for widget in controls:
            if isinstance(widget, ttk.Widget):
                widget.state(["disabled"])
            else:
                widget.configure(state="disabled")
        self.var_log_line.set("Working...")
        results = queue.Queue(maxsize=1)

        def run():
            try:
                results.put((True, task()))
            except Exception as exc:
                results.put((False, exc))

        def poll():
            try:
                success, value = results.get_nowait()
            except queue.Empty:
                self.root.after(50, poll)
                return
            self._busy = False
            for widget, state in zip(controls, previous):
                if isinstance(widget, ttk.Widget):
                    widget.state(["disabled" if state == "disabled" else "!disabled"])
                else:
                    widget.configure(state=state)
            if success:
                complete(value)
            else:
                self.var_log_line.set(f"Error: {value}")
                messagebox.showerror(failure_title, str(value))

        threading.Thread(target=run, daemon=False).start()
        self.root.after(50, poll)

    def refresh_status(self, *, sync_fields: bool = False, sync_profile: bool = False) -> None:
        client = self._current_client()
        self._run_background(lambda: collect_status(client),
                             lambda st: self._render_status(st, sync_fields=sync_fields, sync_profile=sync_profile),
                             "Status Failed")

    def _render_status(self, st, *, sync_fields: bool = False, sync_profile: bool = False) -> None:
        ini: ProxySettings = st["ini"]  # type: ignore[assignment]
        eng: dict[str, object] = st["engine_config"]  # type: ignore[assignment]
        strm: dict[str, object] = st["streaming_config"]  # type: ignore[assignment]

        # 1. Executable
        exe_state = str(st["exe_state"])
        if exe_state in ("PATCHED", "SHADOWS_ONLY", "CASTER_ONLY", "VISUALS_ONLY"):
            parts = []
            dyn = st.get("dynamic_dist")
            if dyn and float(dyn) > 70.0:  # type: ignore[arg-type]
                parts.append(f"{float(dyn):.0f} m tank shadows")  # type: ignore[arg-type]
            else:
                parts.append("stock shadow range")
            if exe_state in ("PATCHED", "CASTER_ONLY"):
                parts.append("aligned caster bias")
            if st["godrays_patched"]:
                parts.append("150 m godrays")
            if st["asm_patched"]:
                parts.append("ASM static shadows")
            badge_lbl = "OPTIMIZED" if exe_state == "PATCHED" else "ACTIVE"
            self._set_badge("exe", badge_lbl, "green")
            self.var_exe_status.set("Active — " + ", ".join(parts))
            self._status_tooltips["exe"] = f"Executable state: {exe_state}\n{st['exe_details']}"
        elif exe_state == "STOCK":
            self._set_badge("exe", "STOCK", "gray")
            self.var_exe_status.set(f"Unmodified EU {MOD_DIRECTORY} executable (70 m shadows, stock lighting)")
            self._status_tooltips["exe"] = str(st["exe_details"])
        elif exe_state == "PARTIAL":
            self._set_badge("exe", "PARTIAL", "amber")
            self.var_exe_status.set("Partially patched executable — apply Universal or Restore Previous")
            self._status_tooltips["exe"] = str(st["exe_details"])
        else:
            self._set_badge("exe", exe_state, "red")
            msg = "WorldOfTanks.exe not found in win64\\ (check WoT EU Folder)" if exe_state == "MISSING" else str(st["exe_details"])
            self.var_exe_status.set(msg)
            self._status_tooltips["exe"] = str(st["exe_details"])

        # 2. Proxy d3d11.dll
        if st["dll_installed"] and not st["dll_recognized"]:
            self._set_badge("proxy", "CONFLICT", "red")
            self.var_proxy_status.set("Unrecognized win64\\d3d11.dll found (not installed by TankPort)")
            self._status_tooltips["proxy"] = "Another tool's d3d11.dll is present in win64\\."
        elif st["dll_installed"] and ini.enabled:
            d32_txt = "32-bit D32" if ini.upgrade_depth32 else "16-bit D16"
            feats = [f"{ini.atlas_scale}× {d32_txt} shadow atlas"]
            if ini.max_frame_latency > 0:
                feats.append("low-latency queue")
            if ini.binary_patch:
                feats.append("in-memory patches")
            if ini.asm_static_shadows and ini.upgrade_asm_depth32:
                feats.append("D32 static shadows")
            if st["dll_up_to_date"]:
                self._set_badge("proxy", f"{ini.atlas_scale}× {'D32' if ini.upgrade_depth32 else 'D16'} ON", "green")
                suffix = ""
            else:
                self._set_badge("proxy", "UPDATE", "amber")
                suffix = " (proxy DLL update available)"
            self.var_proxy_status.set("Enabled — " + ", ".join(feats) + suffix)
            self._status_tooltips["proxy"] = (
                f"Mode: {'Universal atlas' if ini.universal_atlas else 'Replay'}\n"
                f"AtlasScale={ini.atlas_scale}, D32={int(ini.upgrade_depth32)}, "
                f"MaxFrameLatency={ini.max_frame_latency}, BinaryPatch={int(ini.binary_patch)}"
            )
        elif st["dll_installed"]:
            self._set_badge("proxy", "PAUSED", "amber")
            self.var_proxy_status.set("Proxy DLL is installed, but disabled in eu_shadow_proxy.ini")
            self._status_tooltips["proxy"] = "Enabled=0 in win64\\eu_shadow_proxy.ini"
        else:
            self._set_badge("proxy", "OFF", "gray")
            if exe_state in ("STOCK", "SHADOWS_ONLY", "VISUALS_ONLY") and st["mod_installed"]:
                self.var_proxy_status.set("Off (Universal is running safely without the Direct3D proxy)")
            else:
                self.var_proxy_status.set("Optional D32 atlas proxy is off")
            self._status_tooltips["proxy"] = "win64\\d3d11.dll is not installed."

        # 3. Engine Config
        eng_state = str(eng["state"])
        precache_note = f" | Texture precache {eng['precache_mode']}" if eng.get("precache_mode") else ""
        if eng_state == "OPTIMIZED":
            self._set_badge("engine", "OPTIMIZED", "green")
            self.var_engine_status.set(f"CPU thread balancing, Gameface UI threads & log trimming active{precache_note}")
        elif eng_state == "STREAMING_ONLY":
            self._set_badge("engine", "4K TUNED", "green")
            self.var_engine_status.set(f"Stock CPU settings and 4K streaming tuning{precache_note}")
        elif eng_state == "STOCK":
            self._set_badge("engine", "STOCK", "gray")
            self.var_engine_status.set("Default World of Tanks CPU and I/O settings")
        elif eng_state == "CUSTOM":
            self._set_badge("engine", "CUSTOM", "amber")
            self.var_engine_status.set("Custom engine_config.xml values detected")
        else:
            self._set_badge("engine", "MISSING" if "Missing" in str(eng["details"]) else "ERROR", "red")
            self.var_engine_status.set("Could not inspect res\\engine_config.xml")
        self._status_tooltips["engine"] = f"{eng_state}: {eng['details']} (backup={eng['bak_exists']})"

        # 4. Streaming Config
        strm_state = str(strm["state"])
        pacing_note = " | Smooth combat streaming" if st["frame_pacing"] else ""
        if strm_state == "ENTHUSIAST":
            self._set_badge("streaming", "16 GB+ 4K", "green")
            self.var_streaming_status.set(f"Enthusiast budget | Streaming rate {strm['loadrate']}{pacing_note}")
        elif strm_state == "MIDRANGE":
            self._set_badge("streaming", "8 GB 4K", "green")
            self.var_streaming_status.set(f"Midrange budget | Streaming rate {strm['loadrate']}{pacing_note}")
        elif strm_state == "STOCK":
            if st.get("has_4k_mods"):
                self._set_badge("streaming", "NOTICE", "amber")
                self.var_streaming_status.set("Stock limits — 4K tank mods detected (Enthusiast profile recommended)")
            else:
                self._set_badge("streaming", "STOCK", "gray")
                self.var_streaming_status.set("Default texture streaming limits")
        elif strm_state == "CUSTOM":
            self._set_badge("streaming", "CUSTOM", "amber")
            self.var_streaming_status.set("Custom streaming_config.xml budgets detected")
        else:
            self._set_badge("streaming", "MISSING" if "Missing" in str(strm["details"]) else "ERROR", "red")
            self.var_streaming_status.set("Could not inspect res\\streaming_config.xml")
        self._status_tooltips["streaming"] = f"{strm_state}: {strm['details']} (backup={strm['bak_exists']}, 4k_mods={st['has_4k_mods']})"

        # 5. Shadow Shaders
        if st["mod_installed"]:
            outdated = bool(st["shader_reference_available"] and not st["mod_up_to_date"])
            self._set_badge("mod", "UPDATE" if outdated else "ACTIVE", "amber" if outdated else "green")
            contact_txt = "with experimental tank contact shadows" if st["shader_contact"] else "contact shadows off"
            sync_txt = " — rebuild available" if outdated else ""
            self.var_mod_status.set(f"{st['shader_variant']} ({contact_txt}){sync_txt}")
            self._status_tooltips["mod"] = f"Package: mods\\{MOD_DIRECTORY}\\{MOD_NAME} (up_to_date={st['mod_up_to_date']})"
        else:
            self._set_badge("mod", "OFF", "gray")
            self.var_mod_status.set("Not installed (using stock game shadow shaders)")
            self._status_tooltips["mod"] = f"Expected package: mods\\{MOD_DIRECTORY}\\{MOD_NAME}"

        # 6. Shallow Water Mod
        if st["water_mod_installed"]:
            up_to_date = bool(st["water_mod_up_to_date"])
            self._set_badge("water", "ACTIVE" if up_to_date else "UPDATE", "green" if up_to_date else "amber")
            sync_txt = "" if up_to_date else " (update available)"
            self.var_water_mod_status.set(f"Lesta shallow-water waves & splashes enabled for all tanks{sync_txt}")
            self._status_tooltips["water"] = f"Package: {WATER_MOD_REL_PATH} (up_to_date={up_to_date})"
        else:
            self._set_badge("water", "OFF", "gray")
            self.var_water_mod_status.set("Not installed (using stock water splash effects)")
            self._status_tooltips["water"] = f"Package: {WATER_MOD_REL_PATH}"

        # 7. Visual XML Mod
        if st["visual_mod_installed"]:
            variant = str(st["visual_variant"])
            if variant == "Unrecognized package":
                self._set_badge("visual", "ERROR", "red")
                self.var_visual_mod_status.set("Unrecognized visual optimizations package in mods folder")
            elif not st["visual_mod_up_to_date"]:
                self._set_badge("visual", "UPDATE", "amber")
                self.var_visual_mod_status.set(f"{variant} — update available")
            else:
                self._set_badge("visual", "ACTIVE", "green")
                self.var_visual_mod_status.set(f"Active — {variant}")
            self._status_tooltips["visual"] = f"Package: {VISUAL_MOD_REL_PATH} ({variant}, up_to_date={st['visual_mod_up_to_date']})"
        else:
            self._set_badge("visual", "OFF", "gray")
            self.var_visual_mod_status.set("Not installed (using stock terrain & texture detail rules)")
            self._status_tooltips["visual"] = f"Package: {VISUAL_MOD_REL_PATH}"

        # 8. Backup & Recovery
        if st["bak_exists"] and st["previous_profile"]:
            self._set_badge("bak", "READY", "green")
            self.var_bak_status.set("Stock executable backup saved; one-click Restore Previous ready")
        elif st["bak_exists"]:
            self._set_badge("bak", "SAVED", "green")
            self.var_bak_status.set("Stock executable backup saved (win64\\WorldOfTanks.exe.bak)")
        else:
            self._set_badge("bak", "NONE YET", "gray")
            self.var_bak_status.set("Not yet created (auto-created automatically on first disk patch)")
        self._status_tooltips["bak"] = f"EXE backup: {st['bak_exists']}, Previous snapshot: {st['previous_profile']}, Pending: {st['pending_profile']}"

        # Technical Details Drawer
        if st["ini_exists"]:
            ini_line1 = (
                f"{'Universal atlas' if ini.universal_atlas else 'Replay'} | "
                f"Enabled={int(ini.enabled)}, BinaryPatch={int(ini.binary_patch)}, "
                f"AtlasScale={ini.atlas_scale}, D32={int(ini.upgrade_depth32)}, "
                f"DynDist={ini.dynamic_shadow_distance}, TreeDist={ini.tree_shadow_distance}"
            )
            ini_line2 = (
                f"        CasterScale={ini.caster_bias_scale}, FixedCancel={ini.caster_fixed_bias_cancel}, "
                f"SlopeScale={ini.slope_bias_scale}, MaxFrameLatency={ini.max_frame_latency}, "
                f"Godrays={int(ini.volumetric_godrays)}, ASM={int(ini.asm_static_shadows)}, AsmD32={int(ini.upgrade_asm_depth32)}"
            )
            ini_block = f"INI:    {ini_line1}\n{ini_line2}"
        else:
            ini_block = "INI:    win64\\eu_shadow_proxy.ini not installed"
        tech_lines = [
            f"Client: {st['client']} | WoT Running: {st['wot_running']}",
            f"EXE:    {exe_state} — {st['exe_details']}",
            f"Proxy:  installed={st['dll_installed']}, recognized={st['dll_recognized']}, up_to_date={st['dll_up_to_date']}",
            ini_block,
            f"Engine: {eng_state} — {eng['details']} (bak={eng['bak_exists']})",
            f"Stream: {strm_state} — {strm['details']} (bak={strm['bak_exists']}, 4K={st['has_4k_mods']})",
            f"Mods:   Shader={st['shader_variant']} (ok={st['mod_up_to_date']}) | Water={st['water_mod_installed']} (ok={st['water_mod_up_to_date']})",
            f"Visual: {st['visual_variant']} (ok={st['visual_mod_up_to_date']})",
            f"Backup: exe_bak={st['bak_exists']}, previous_snapshot={st['previous_profile']}, pending={st['pending_profile']}",
        ]
        tech_text = "\n".join(tech_lines)
        self.var_tech_details.set(tech_text)
        self.txt_tech_details.configure(state="normal")
        self.txt_tech_details.delete("1.0", "end")
        self.txt_tech_details.insert("1.0", tech_text)
        self.txt_tech_details.configure(state="disabled")

        notices = list(st["conflicts"])
        if st["pending_profile"]:
            notices.append("Interrupted profile switch detected. Click Restore Previous to recover cleanly.")
        if st["wot_running"]:
            notices.append("World of Tanks is currently running — close the game before clicking Apply Profile or Restore Previous.")
        self.var_conflicts.set("\n".join(notices))
        if notices:
            self.lbl_conflicts.grid()
        else:
            self.lbl_conflicts.grid_remove()

        self.btn_restore.state(["!disabled"] if st["pending_profile"] or st["previous_profile"] else ["disabled"])
        if sync_profile:
            if st["dll_recognized"] and ini.enabled and not ini.universal_atlas:
                self.var_profile.set(PROFILE_NAMES["replay"])
            else:
                self.var_profile.set(PROFILE_NAMES["universal"])
            self._update_profile_controls()

        if sync_fields:
            universal_atlas_active = bool(st["dll_recognized"] and ini.enabled and ini.universal_atlas)
            self.var_universal_atlas.set(universal_atlas_active)
            atlas_scale = ini.atlas_scale if universal_atlas_active and ini.atlas_scale in UNIVERSAL_ATLAS_SCALES else 3
            self.var_universal_atlas_scale.set(str(atlas_scale))
            replay_ini_active = bool(st["dll_recognized"] and ini.enabled and not ini.universal_atlas)
            if ini.universal_atlas:
                ini = ProxySettings()
            self.var_binary_patch.set(ini.binary_patch)
            self.var_max_latency_1.set(ini.max_frame_latency > 0)
            self.var_optimize_engine.set(bool(eng.get("cpu_optimized", eng_state == "OPTIMIZED")))
            strm_mode = str(strm.get("mode", "stock"))
            if strm_mode in ("midrange", "enthusiast"):
                self.var_streaming_mode.set(STREAMING_LABELS[strm_mode])
            elif not st["mod_installed"] and not st["visual_mod_installed"] and exe_state == "STOCK" and st.get("has_4k_mods"):
                self.var_streaming_mode.set(STREAMING_LABELS["enthusiast"])
            else:
                self.var_streaming_mode.set(STREAMING_LABELS["stock"])
            self.var_frame_pacing.set(bool(st["frame_pacing"]))
            self._update_frame_pacing_control()
            if replay_ini_active:
                self.var_godrays.set(ini.volumetric_godrays)
                self.var_asm_shadows.set(ini.asm_static_shadows)
            elif exe_state != "STOCK":
                self.var_godrays.set(bool(st["godrays_patched"]))
                self.var_asm_shadows.set(bool(st["asm_patched"]))
            elif st["mod_installed"]:
                self.var_godrays.set(False)
                self.var_asm_shadows.set(False)
            else:
                self.var_godrays.set(True)
                self.var_asm_shadows.set(True)
            if exe_state in ("SHADOWS_ONLY", "PATCHED"):
                self.var_universal_shadow_patch.set((st.get("dynamic_dist") or 70.0) > 70.0)
            elif st["mod_installed"] and exe_state in ("STOCK", "CASTER_ONLY", "VISUALS_ONLY"):
                self.var_universal_shadow_patch.set(False)
            else:
                self.var_universal_shadow_patch.set(True)
            self.var_extend_shadow_detail.set(bool(st["extended_shadow_detail"]))
            self._update_shadow_quality_controls()
            self.var_use_visual_mod.set(bool(st["visual_mod_installed"]))
            self.var_use_wotmod.set(bool(st["mod_installed"]))
            self.var_use_water_mod.set(bool(st["water_mod_installed"]))
            self.var_use_ss_shadows.set(bool(st["shader_contact"]))
            self.var_dyn_dist.set(f"{ini.dynamic_shadow_distance:.1f}")
            self.var_tree_dist.set(f"{ini.tree_shadow_distance:.1f}")
            self.var_caster_scale.set(f"{ini.caster_bias_scale:.2f}")
            self.var_fixed_cancel.set(f"{ini.caster_fixed_bias_cancel:.4f}")
            self.var_slope_scale.set(f"{ini.slope_bias_scale:.2f}")
            self.var_atlas_scale.set(str(ini.atlas_scale))
            self.var_upgrade_d32.set(ini.upgrade_depth32)

    def on_enable(self, *, preview: bool = False) -> None:
        client = self._current_client()
        try:
            profile = next(key for key, name in PROFILE_NAMES.items() if name == self.var_profile.get())
            if profile == "replay":
                settings = self._read_fields(client)
            else:
                streaming_mode = STREAMING_FROM_LABEL.get(self.var_streaming_mode.get(), "stock")
                settings = ProxySettings(
                    use_water_mod=self.var_use_water_mod.get(),
                    use_visual_mod=self.var_use_visual_mod.get(),
                    use_ss_shadows=self.var_use_ss_shadows.get(),
                    universal_shadow_patch=self.var_universal_shadow_patch.get(),
                    extend_shadow_detail=(
                        profile == "universal" and self.var_universal_shadow_patch.get()
                        and self.var_extend_shadow_detail.get()
                    ),
                    universal_atlas=self.var_universal_atlas.get(),
                    atlas_scale=int(self.var_universal_atlas_scale.get()),
                    volumetric_godrays=self.var_godrays.get(),
                    asm_static_shadows=self.var_asm_shadows.get(),
                    max_frame_latency=1 if self.var_max_latency_1.get() else 0,
                    optimize_engine_config=self.var_optimize_engine.get(),
                    streaming_mode=streaming_mode,
                    frame_pacing=streaming_mode != "stock" and self.var_frame_pacing.get(),
                )
        except Exception as exc:
            self.var_log_line.set(f"Error: {exc}")
            messagebox.showerror("Preview Failed" if preview else "Patch Failed", str(exc))
            return

        def complete(logs):
            if not preview:
                self.refresh_status(sync_fields=True)
                self.var_log_line.set(" | ".join(logs))
            messagebox.showinfo("Preview Changes" if preview else "Profile Applied", "\n".join(logs))

        self._run_background(lambda: apply_profile(client, profile, settings, preview=preview), complete,
                             "Preview Failed" if preview else "Patch Failed")

    def on_restore(self) -> None:
        client = self._current_client()

        def complete(logs):
            self.refresh_status(sync_fields=True, sync_profile=True)
            self.var_log_line.set(" | ".join(logs))
            messagebox.showinfo("Configuration Restored", "\n".join(logs))

        self._run_background(lambda: restore_previous(client), complete, "Restore Failed")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=Path, default=DEFAULT_CLIENT, help="Path to WoT EU client root")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--status", action="store_true", help="Print status and exit")
    group.add_argument("--profile", choices=PROFILE_NAMES, help="Apply Universal, offline Replay Original, or Stock")
    group.add_argument("--restore-previous", action="store_true", help="Restore the previous configuration")
    group.add_argument("--enable", action="store_true", help="Alias for --profile replay")
    group.add_argument("--disable", action="store_true", help="Alias for --profile stock")
    parser.add_argument("--dry-run", action="store_true", help="Preview a profile switch without applying it")
    water = parser.add_mutually_exclusive_group()
    water.add_argument("--with-water", dest="water", action="store_true", default=None, help="Include the shallow-water port")
    water.add_argument("--no-water-mod", dest="water", action="store_false", help="Omit the shallow-water port")
    visual = parser.add_mutually_exclusive_group()
    visual.add_argument("--with-visual", dest="visual", action="store_true", default=None, help="Include the terrain and texture port")
    visual.add_argument("--no-visual-mod", dest="visual", action="store_false", help="Omit the terrain and texture port")
    parser.add_argument("--with-ss-shadows", action="store_true", help="Include tank-only contact shadows")
    parser.add_argument("--no-universal-shadow-patch", action="store_true",
                        help="Use the stock executable with Universal")
    detail = parser.add_mutually_exclusive_group()
    detail.add_argument("--extend-shadow-detail", dest="extend_shadow_detail", action="store_true", default=None,
                        help="Move dynamic shadow cascade splits farther out with Universal")
    detail.add_argument("--no-extend-shadow-detail", dest="extend_shadow_detail", action="store_false",
                        help="Use the usual Universal dynamic shadow cascade splits")
    parser.add_argument("--with-universal-atlas", action="store_true",
                        help="Enable the D32 Direct3D atlas proxy with Universal (default scale: 3x)")
    parser.add_argument("--probe", action="store_true", help="Install the diagnostic shadow package")
    parser.add_argument("--atlas-scale", type=int, choices=range(1, 5),
                        help="Atlas scale: 2x-4x with --with-universal-atlas, 1x-4x for Replay Original")
    depth = parser.add_mutually_exclusive_group()
    depth.add_argument("--depth32", dest="depth32", action="store_true", default=None, help="Use D32 for the replay atlas")
    depth.add_argument("--depth16", dest="depth32", action="store_false", help="Keep stock D16 for the replay atlas")
    parser.add_argument("--no-wotmod", action="store_true", help="Omit the shadow package from the replay profile")
    engine = parser.add_mutually_exclusive_group()
    engine.add_argument("--engine-config", dest="engine_config", action="store_true", default=None,
                        help="Enable CPU and I/O tuning with Universal or Replay Original")
    engine.add_argument("--no-engine-config", dest="engine_config", action="store_false",
                        help="Use stock engine tuning")
    parser.add_argument("--streaming-profile", choices=STREAMING_MODES, default=None,
                        help="4K texture streaming and precache profile (default: auto-detect 4K mods)")
    pacing = parser.add_mutually_exclusive_group()
    pacing.add_argument("--frame-pacing", dest="frame_pacing", action="store_true", default=None,
                        help="Use AUTO precache and streaming rate 60 with Midrange or Enthusiast")
    pacing.add_argument("--no-frame-pacing", dest="frame_pacing", action="store_false",
                        help="Use the selected streaming profile's original precache and rate")
    godrays = parser.add_mutually_exclusive_group()
    godrays.add_argument("--with-godrays", dest="godrays", action="store_true", default=None,
                         help="Enable volumetric godrays (150m Ultra + High/Max unlock)")
    godrays.add_argument("--no-godrays", dest="godrays", action="store_false",
                         help="Use stock volumetric godrays")
    asm = parser.add_mutually_exclusive_group()
    asm.add_argument("--with-asm-shadows", dest="asm_shadows", action="store_true", default=None,
                     help="Enable ASM static shadow upgrade (+ D32 with atlas proxy)")
    asm.add_argument("--no-asm-shadows", dest="asm_shadows", action="store_false",
                     help="Use stock ASM static shadows")
    latency = parser.add_mutually_exclusive_group()
    latency.add_argument("--low-latency", dest="low_latency", action="store_true", default=None,
                         help="Set MaxFrameLatency=1 when the Direct3D proxy is active")
    latency.add_argument("--no-low-latency", dest="low_latency", action="store_false",
                         help="Use stock frame queueing (MaxFrameLatency=0)")
    args = parser.parse_args()
    if args.dry_run and not (args.profile or args.enable or args.disable):
        parser.error("--dry-run requires --profile, --enable, or --disable")
    return args


def main() -> int:
    args = parse_args()
    client = args.client

    profile = "replay" if args.enable else "stock" if args.disable else args.profile
    if profile or args.restore_previous:
        try:
            if args.restore_previous:
                logs = restore_previous(client)
            else:
                replay = profile == "replay"
                settings = load_ini(client / INI_REL_PATH) if replay else ProxySettings()
                if replay and settings.universal_atlas:
                    settings = ProxySettings()
                if args.enable and not settings.binary_patch:
                    settings.binary_patch = True
                    settings.volumetric_godrays = True
                    settings.asm_static_shadows = True
                    settings.max_frame_latency = settings.max_frame_latency or 1
                settings.enabled = True
                settings.use_wotmod = not args.no_wotmod
                settings.use_water_mod = replay if args.water is None else args.water
                settings.use_visual_mod = replay if args.visual is None else args.visual
                settings.use_ss_shadows = args.with_ss_shadows
                settings.universal_shadow_patch = not args.no_universal_shadow_patch
                if args.extend_shadow_detail is not None:
                    settings.extend_shadow_detail = args.extend_shadow_detail
                elif profile == "universal" and settings.universal_shadow_patch:
                    settings.extend_shadow_detail = inspect_exe_binary(client / EXE_REL_PATH).extended_shadow_detail
                settings.universal_atlas = args.with_universal_atlas
                settings.optimize_engine_config = args.engine_config
                settings.streaming_mode = args.streaming_profile
                settings.frame_pacing = bool(args.frame_pacing)
                if profile != "stock" and (args.frame_pacing is None or args.streaming_profile is None):
                    streaming = inspect_streaming_config(client)
                    installed_pacing = frame_pacing_is_active(inspect_engine_config(client), streaming)
                    if args.frame_pacing is None:
                        settings.frame_pacing = installed_pacing and settings.streaming_mode != "stock"
                    if (
                        settings.streaming_mode is None and (installed_pacing or settings.frame_pacing)
                        and streaming.get("mode") in ("midrange", "enthusiast")
                    ):
                        settings.streaming_mode = str(streaming["mode"])
                if args.godrays is not None:
                    settings.volumetric_godrays = args.godrays
                if args.asm_shadows is not None:
                    settings.asm_static_shadows = args.asm_shadows
                if args.low_latency is not None:
                    settings.max_frame_latency = 1 if args.low_latency else 0
                if args.atlas_scale is not None:
                    settings.atlas_scale = args.atlas_scale
                elif profile == "universal" and settings.universal_atlas:
                    installed_ini = load_ini(client / INI_REL_PATH)
                    if installed_ini.universal_atlas and installed_ini.atlas_scale in UNIVERSAL_ATLAS_SCALES:
                        settings.atlas_scale = installed_ini.atlas_scale
                if args.depth32 is not None:
                    settings.upgrade_depth32 = args.depth32
                logs = apply_profile(client, profile, settings, probe=args.probe, preview=args.dry_run)
        except (BadZipFile, ParseError, KeyError, OSError, RuntimeError, ValueError) as error:
            print(f"Profile change failed: {error}", file=sys.stderr)
            return 1
        print("\n".join(logs))
        return 0

    if args.status:
        st = collect_status(client)
        ini: ProxySettings = st["ini"]  # type: ignore[assignment]
        eng: dict[str, object] = st["engine_config"]  # type: ignore[assignment]
        strm: dict[str, object] = st["streaming_config"]  # type: ignore[assignment]
        print(f"Client:            {st['client']}")
        print(f"WoT Running:       {st['wot_running']}")
        print(f"WorldOfTanks.exe:  {st['exe_state']} ({st['exe_details']})")
        print(f"Backup (.bak):     {st['bak_exists']}")
        print(f"Engine Config:     {eng['state']} ({eng['details']}, bak={eng['bak_exists']})")
        print(f"Streaming Config:  {strm['state']} ({strm['details']}, bak={strm['bak_exists']})")
        print(f"Frame pacing:      {'Smooth combat streaming' if st['frame_pacing'] else 'Streaming profile defaults'}")
        print(f"Proxy d3d11.dll:   installed={st['dll_installed']}, "
              f"recognized={st['dll_recognized']}, up_to_date={st['dll_up_to_date']}")
        if st["ini_exists"]:
            mode = "Universal atlas" if ini.universal_atlas else "Replay"
            print(f"Proxy INI:         {mode}, Enabled={int(ini.enabled)}, BinaryPatch={int(ini.binary_patch)}, "
                  f"AtlasScale={ini.atlas_scale}, D32={int(ini.upgrade_depth32)}, "
                  f"DynDist={ini.dynamic_shadow_distance}, TreeDist={ini.tree_shadow_distance}, "
                  f"CasterScale={ini.caster_bias_scale}, FixedCancel={ini.caster_fixed_bias_cancel}, "
                  f"MaxFrameLatency={ini.max_frame_latency}, Godrays={int(ini.volumetric_godrays)}, "
                  f"ASM={int(ini.asm_static_shadows)}, UpgradeAsmDepth32={int(ini.upgrade_asm_depth32)}")
        else:
            print("Proxy INI:         Not installed")
        match = st["mod_up_to_date"] if st["shader_reference_available"] else "reference unavailable"
        print(f"Shader .wotmod:    {st['shader_variant']}, matches local variant={match}")
        print(f"Water .wotmod:     installed={st['water_mod_installed']}, up_to_date={st['water_mod_up_to_date']}")
        print(f"Visual .wotmod:    {st['visual_variant']}, matches full build={st['visual_mod_up_to_date']}")
        print(f"Profile recovery:  previous={st['previous_profile']}, pending={st['pending_profile']}")
        for conflict in st["conflicts"]:
            print(f"Resource conflict: {conflict}")
        return 0

    try:
        import ctypes
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

    root = tk.Tk()
    ShadowPatcherApp(root, client)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
