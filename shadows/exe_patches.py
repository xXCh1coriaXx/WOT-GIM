"""Stock executable inspection and shadow patch byte operations."""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from shadows.proxy_config import ProxySettings, _clamp_float
from unified.running_instances import is_wot_running as is_wot_running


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


_CLIENT_MANIFEST = json.loads((Path(__file__).resolve().parents[1] / "client_manifest.json").read_text(encoding="utf-8"))

STOCK_EXE_SHA256 = _CLIENT_MANIFEST["STOCK_EXE_SHA256"]
CLIENT_VERSION = _CLIENT_MANIFEST["CLIENT_VERSION"]  # "v.2.4.2.1 #1011", for messages

OFF_PATCH_A1 = _CLIENT_MANIFEST["OFF_PATCH_A1"]

STOCK_PATCH_A1 = bytes.fromhex("c745200000c03fc745240000c03fc745280000803f")

OFF_LEGACY_A2 = _CLIENT_MANIFEST["OFF_LEGACY_A2"]

STOCK_LEGACY_A2 = bytes.fromhex("0f28c4c3" + "cc" * 11)

LEGACY_A2_TAIL = bytes.fromhex("660f6ec0f30f58c4c3cc")

OFF_PATCH_A2_HOOK = _CLIENT_MANIFEST["OFF_PATCH_A2_HOOK"]

STOCK_PATCH_A2_HOOK = bytes.fromhex("488b5d80f30f1103")

OFF_PATCH_A2_CAVE = _CLIENT_MANIFEST["OFF_PATCH_A2_CAVE"]

# Hook and cave both sit in .text, so file-offset distances equal RVA distances.
PATCHED_PATCH_A2_HOOK = b"\xe9" + struct.pack("<i", OFF_PATCH_A2_CAVE - (OFF_PATCH_A2_HOOK + 5)) + b"\x90" * 3

STOCK_PATCH_A2_CAVE = bytes(26)

PATCHED_A2_CAVE_TAIL = (bytes.fromhex("660f6ec8f30f58c1488b5d80f30f1103e9")  # ...; jmp back to hook + 8
                        + struct.pack("<i", (OFF_PATCH_A2_HOOK + 8) - (OFF_PATCH_A2_CAVE + 26)))

OFF_PATCH_B = tuple(_CLIENT_MANIFEST["OFF_PATCH_B"])

STOCK_PATCH_B = bytes.fromhex("480f42c8")

PATCHED_PATCH_B = bytes.fromhex("0f1f4000")

OFF_PATCH_C = tuple(_CLIENT_MANIFEST["OFF_PATCH_C"])

STOCK_PATCH_C_01 = struct.pack("<4f", 70.0, 12.0, 0.6, 0.4)

STOCK_PATCH_C_2 = struct.pack("<4f", 70.0, 0.0, 0.6, 0.4)

PATCHED_LAMBDA0 = 0.782

PATCHED_LAMBDA1 = 0.68

EXTENDED_DETAIL_LAMBDAS = (PATCHED_LAMBDA0, 0.56)

PREVIOUS_DETAIL_LAMBDAS = (0.70, 0.56)

SPLIT_REFERENCE_DISTANCE = 240.0
_SPLIT_NEAR, _SPLIT_CASCADES = 0.5, 4

def split_lambdas(distance: float, extended: bool, lambda0: float = PATCHED_LAMBDA0) -> tuple[float, float]:
    """Patch C lambdas that keep the 240 m split-1 distance (split_i = l*log + (1-l)*lin)."""
    def splits(far: float) -> tuple[float, float]:
        return (_SPLIT_NEAR * (far / _SPLIT_NEAR) ** (1.0 / _SPLIT_CASCADES),
                _SPLIT_NEAR + (far - _SPLIT_NEAR) / _SPLIT_CASCADES)

    ref_log, ref_lin = splits(SPLIT_REFERENCE_DISTANCE)
    log_s, lin_s = splits(distance)
    pair = (lambda0, EXTENDED_DETAIL_LAMBDAS[1]) if extended else (lambda0, PATCHED_LAMBDA1)
    return tuple(  # type: ignore[return-value]
        round(min(max((lam * ref_log + (1.0 - lam) * ref_lin - lin_s) / (log_s - lin_s), 0.0), 0.99), 4)
        for lam in pair
    )

SPLIT_WEIGHT_PATCHES = (
    (_CLIENT_MANIFEST["OFF_SPLIT_WEIGHT_PATCHES"][0], bytes.fromhex("f30f59cf"), bytes.fromhex("0f1f4000")),  # keep selected xmm1
    (_CLIENT_MANIFEST["OFF_SPLIT_WEIGHT_PATCHES"][1], bytes.fromhex("f30f597b30"), bytes.fromhex("f30f107b30")),  # load lambda1 into xmm7
)

TARGET_SHADOW_FOCUS_RANGE = 28.0

_FOCUS_LOAD_DISP = struct.pack("<i", _CLIENT_MANIFEST["SHADOW_FOCUS_LOAD_DISP"])  # rip-relative, moves per client

TARGET_SHADOW_FOCUS_PADDING = 3.0

SHADOW_FOCUS_PATCHES = (
    # Read the camera-target cutoff directly instead of scaling it by the map cap.
    (_CLIENT_MANIFEST["OFF_SHADOW_FOCUS_PATCHES"][0], bytes.fromhex("f30f5905") + _FOCUS_LOAD_DISP,
     bytes.fromhex("f30f1005") + _FOCUS_LOAD_DISP),
    (_CLIENT_MANIFEST["OFF_SHADOW_FOCUS_PATCHES"][1], struct.pack("<2f", 12.0, 0.5),
     struct.pack("<2f", TARGET_SHADOW_FOCUS_RANGE, TARGET_SHADOW_FOCUS_PADDING)),
    # Alternate camera path bypasses the new first-split check.
    (_CLIENT_MANIFEST["OFF_SHADOW_FOCUS_PATCHES"][2], bytes.fromhex("755f"), bytes.fromhex("756c")),
    # Fall through to the existing far-plane setup. On return from the split
    # calculator, enter here to check that a second split actually exists.
    (_CLIENT_MANIFEST["OFF_SHADOW_FOCUS_PATCHES"][3], bytes.fromhex("f30f104360488d43600f2f4324"),
     bytes.fromhex("eb0b 83bb4c01000002 7243 eb43")),
    # Extend the first split only if the target plus its padding fits before
    # the second split. Keep the calculated split when it already reaches farther.
    (_CLIENT_MANIFEST["OFF_SHADOW_FOCUS_PATCHES"][4], bytes.fromhex("410f2ff2764af30f117544eb43 f30f104360488d43600f2f4324"),
     bytes.fromhex("ebbe f30f5f7544 f30f117544 eb42 f30f104548 0f2fc6 7638 ebe8")),
)

# Preset byte +0x1D is the engine's per-cascade "stable fit" bitmask (bit i = cascade i,
# nearest first). Stock 0xFE leaves the nearest (own-vehicle) cascade on the tight
# per-frame fit, whose size follows the camera and is not texel-snapped, so tank
# shadows crawl whenever the camera or vehicle moves. 0xFF gives it the engine's own
# bounding-sphere fit with texel snapping (EU captures 2026-12-15).
STABLE_CASCADE_MASK_OFFSET = 0x1D
STOCK_STABLE_CASCADE_MASK = b"\xfe"
PATCHED_STABLE_CASCADE_MASK = b"\xff"
STABLE_NEAR_CASCADE_PATCHES = tuple(
    (offset + STABLE_CASCADE_MASK_OFFSET, STOCK_STABLE_CASCADE_MASK, PATCHED_STABLE_CASCADE_MASK)
    for offset in OFF_PATCH_C
)

OFF_PATCH_D_MAIN = _CLIENT_MANIFEST["OFF_PATCH_D_MAIN"]

STOCK_PATCH_D_MAIN = struct.pack("<IIfIIf", 1, 256, 100.0, 0, 0, 0.0)

PATCHED_PATCH_D_MAIN = struct.pack("<IIfIIf", 1, 256, 150.0, 1, 256, 100.0)

OFF_PATCH_D_STEP = _CLIENT_MANIFEST["OFF_PATCH_D_STEP"]

STOCK_PATCH_D_STEP = struct.pack("<5I", 0, 1, 1, 3, 3)

PATCHED_PATCH_D_STEP = struct.pack("<5I", 0, 0, 1, 3, 3)

OFF_PATCH_E_ASM = _CLIENT_MANIFEST["OFF_PATCH_E_ASM"]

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
    fixed_split_weights: bool = False
    stable_near_cascade: bool = False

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
    min_size = max(
        OFF_PATCH_E_ASM + len(STOCK_PATCH_E_ASM),
        *(offset + len(stock) for offset, stock, _ in SHADOW_FOCUS_PATCHES),
    )
    if size < min_size:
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
        weights = []
        for offset, stock, _ in SPLIT_WEIGHT_PATCHES:
            f.seek(offset)
            weights.append(f.read(len(stock)))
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
        struct.pack("<2f", *split_lambdas(c0_vals[0], True, 0.82)),
        struct.pack("<2f", *EXTENDED_DETAIL_LAMBDAS),
        struct.pack("<2f", 0.82, EXTENDED_DETAIL_LAMBDAS[1]),
        struct.pack("<2f", *PREVIOUS_DETAIL_LAMBDAS),
    )
    standard_splits = any(
        abs(c0_vals[2] - l0) < 0.01 and abs(c0_vals[3] - l1) < 0.01
        for l0, l1 in (
            split_lambdas(c0_vals[0], False),
            split_lambdas(c0_vals[0], False, 0.82),
            (PATCHED_LAMBDA0, PATCHED_LAMBDA1),
            (0.82, PATCHED_LAMBDA1),
        )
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

    fixed_weights = weights == [tuned for _, _, tuned in SPLIT_WEIGHT_PATCHES]
    if weights != [stock for _, stock, _ in SPLIT_WEIGHT_PATCHES] and not (fixed_weights and b_patched and c_patched):
        return BinaryInspection("MISMATCH", "Unrecognized dynamic shadow split weights")

    masks = [c[STABLE_CASCADE_MASK_OFFSET:STABLE_CASCADE_MASK_OFFSET + 1] for c in cs]
    stable_near = masks == [PATCHED_STABLE_CASCADE_MASK] * len(masks)
    if masks != [STOCK_STABLE_CASCADE_MASK] * len(masks) and not (stable_near and c_patched):
        return BinaryInspection("MISMATCH", "Unrecognized shadow cascade stability mask")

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
            f"All offsets (A-E) match stock EU {CLIENT_VERSION}",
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
            + (", Fixed split weights" if fixed_weights else "")
            + (f", Camera-target focus={TARGET_SHADOW_FOCUS_RANGE:g}m" if focus_patched else "")
            + (", Stable near cascade" if stable_near else ""),
            dynamic_dist=c0_vals[0],
            tree_dist=c0_vals[1],
            caster_bias_scale=round(caster_scale, 4),
            caster_fixed_cancel=fixed_cancel,
            godrays_patched=d_patched,
            asm_patched=e_patched,
            extended_shadow_detail=extended_shadow_detail,
            target_shadow_focus=focus_patched,
            fixed_split_weights=fixed_weights,
            stable_near_cascade=stable_near,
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
    legacy_note = f", LegacyA2=NEEDS_HEAL (0x{OFF_LEGACY_A2:x})" if legacy_a2_old else ""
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


STOCK_EXE_REGIONS = {
    OFF_PATCH_A1: STOCK_PATCH_A1,
    OFF_LEGACY_A2: STOCK_LEGACY_A2,
    OFF_PATCH_A2_HOOK: STOCK_PATCH_A2_HOOK,
    OFF_PATCH_A2_CAVE: STOCK_PATCH_A2_CAVE,
    **{offset: STOCK_PATCH_B for offset in OFF_PATCH_B},
    **dict(zip((offset + 0x0C for offset in OFF_PATCH_C), (STOCK_PATCH_C_01, STOCK_PATCH_C_01, STOCK_PATCH_C_2), strict=True)),
    **{offset: stock for offset, stock, _ in SHADOW_FOCUS_PATCHES},
    **{offset: stock for offset, stock, _ in SPLIT_WEIGHT_PATCHES},
    **{offset: stock for offset, stock, _ in STABLE_NEAR_CASCADE_PATCHES},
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
        regions.update({offset: tuned for offset, _, tuned in SPLIT_WEIGHT_PATCHES})
        regions.update({offset: tuned for offset, _, tuned in STABLE_NEAR_CASCADE_PATCHES})
        for offset in OFF_PATCH_B:
            regions[offset] = PATCHED_PATCH_B
        for offset, distance in zip(OFF_PATCH_C, (tree_dist, tree_dist, 0.0), strict=True):
            regions[offset + 0x0C] = struct.pack("<4f", dyn_dist, distance, *splits)
        if settings.extend_shadow_detail:
            regions.update({offset: tuned for offset, _, tuned in SHADOW_FOCUS_PATCHES})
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
        raise ValueError(f"Universal shadow tuning requires the verified EU {CLIENT_VERSION} executable")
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
        f"{caster_description})"
    )


def restore_stock_exe(exe_path: Path) -> str:
    info = inspect_exe_binary(exe_path)
    if info.state in ("MISSING", "MISMATCH"):
        raise RuntimeError(f"Cannot restore {exe_path}: {info.details}")
    _write_exe_regions(exe_path, STOCK_EXE_REGIONS)
    return f"Restored WorldOfTanks.exe to exact stock EU {CLIENT_VERSION} bytes"

