#!/usr/bin/env python3
"""Offline experiment, never used by the app: put the original HD payload back at its native mip level.

Variant A is the shipping chain: upscaled levels from texconv, then the stock SD tail byte for byte.
Variant B keeps every A byte except the one level whose size equals the original HD texture
(mip 2 for 4x colour, mip 1 for 2x normals), which becomes the game's own HD payload.

Reads the game packages and existing cached upscales only (a cache miss skips the texture; nothing is
upscaled, renamed or written to the cache). Writes A/B(/C) DDS pairs, one stored .wotmod per variant
and report.json under --out. --blend t adds variant C: colour level n moved t of the way to the original.

    python textures/scripts/mip_splice_experiment.py --tank cruiser_iv --only hull_01 --out scratch/mip_splice
"""

import argparse
import json
import os
import sys
import tempfile
import zipfile
from typing import Any, Dict, Optional, Tuple

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_mod as b  # noqa: E402
from wot_common import build_dds_header, calc_dxt_mip_size, parse_dds_header, write_wotmod_stored  # noqa: E402


# --- chain layout ---------------------------------------------------------------------------

def level_dims(width: int, height: int, level: int) -> Tuple[int, int]:
    return max(1, width >> level), max(1, height >> level)


def native_level(target_w: int, target_h: int, src_w: int, src_h: int) -> int:
    """Index in the full chain whose size is the original HD size. Raises when none is (or it is mip 0)."""
    levels = max(target_w, target_h).bit_length()
    for level in range(1, levels):
        if level_dims(target_w, target_h, level) == (src_w, src_h):
            return level
    raise ValueError(f"no level of {target_w}x{target_h} is {src_w}x{src_h}")


def sd_level_span(target_w: int, target_h: int, fourcc: str, level: int) -> Tuple[int, int]:
    """(start, end) of full-chain `level` (>= 1) inside an SD payload, which starts at level 1."""
    if level < 1:
        raise ValueError("mip 0 lives in the _hd file")
    start = sum(calc_dxt_mip_size(*level_dims(target_w, target_h, i), fourcc) for i in range(1, level))
    return start, start + calc_dxt_mip_size(*level_dims(target_w, target_h, level), fourcc)


def splice_native_level(sd_payload: bytes, target_w: int, target_h: int, fourcc: str, level: int,
                        new_levels: int, original_hd: bytes) -> Tuple[Optional[bytes], str]:
    """Variant B's SD payload, or (None, reason) when the original can't replace `level` exactly.

    `new_levels` is how many SD levels A encoded itself (plan_vanilla_sd_reuse's added_levels); only those
    may change, so the stock tail stays byte for byte.
    """
    if not 1 <= level <= new_levels:
        return None, f"level {level} is not one of the {new_levels} newly encoded SD levels"
    try:
        info = parse_dds_header(original_hd[:128])
    except ValueError as exc:
        return None, f"bad original header ({exc})"
    want = level_dims(target_w, target_h, level)
    if info["fourcc"] != fourcc:
        return None, f"original is {info['fourcc']}, chain is {fourcc}"
    if (info["width"], info["height"]) != want:
        return None, f"original is {info['width']}x{info['height']}, level {level} is {want[0]}x{want[1]}"
    if info["mips"] != 1 or len(original_hd) != info["expected_size"]:
        return None, f"original has {info['mips']} mips and {len(original_hd)} bytes, expected 1 mip and {info['expected_size']}"
    return replace_level(sd_payload, target_w, target_h, fourcc, level, original_hd[128:])


def replace_level(sd_payload: bytes, target_w: int, target_h: int, fourcc: str, level: int,
                  payload: bytes) -> Tuple[Optional[bytes], str]:
    start, end = sd_level_span(target_w, target_h, fourcc, level)
    if len(sd_payload) < end or len(payload) != end - start:
        return None, "payload sizes don't match the chain"
    return sd_payload[:start] + payload + sd_payload[end:], ""


# --- BC1 / BC3 decoding (gamma-space bytes, as the hardware sees UNORM) ----------------------

def _expand565(c: np.ndarray) -> np.ndarray:
    r, g, bl = (c >> 11) & 31, (c >> 5) & 63, c & 31
    return np.stack([(r << 3) | (r >> 2), (g << 2) | (g >> 4), (bl << 3) | (bl >> 2)], axis=-1).astype(np.int32)


def _colour_texels(blocks: np.ndarray, always_four: bool) -> np.ndarray:
    """(n, 16, 4) uint8 from (n, 8) uint8 BC1 colour blocks."""
    c0 = blocks[:, 0].astype(np.uint32) | (blocks[:, 1].astype(np.uint32) << 8)
    c1 = blocks[:, 2].astype(np.uint32) | (blocks[:, 3].astype(np.uint32) << 8)
    bits = blocks[:, 4:8].copy().view("<u4")[:, 0]
    p0, p1 = _expand565(c0), _expand565(c1)
    four = np.ones(len(blocks), bool) if always_four else c0 > c1
    pal = np.zeros((len(blocks), 4, 4), np.int32)
    pal[:, 0, :3], pal[:, 1, :3] = p0, p1
    pal[:, 2, :3] = np.where(four[:, None], (2 * p0 + p1 + 1) // 3, (p0 + p1) // 2)
    pal[:, 3, :3] = np.where(four[:, None], (p0 + 2 * p1 + 1) // 3, 0)
    pal[:, :3, 3] = 255
    pal[:, 3, 3] = np.where(four, 255, 0)
    idx = (bits[:, None] >> (2 * np.arange(16, dtype=np.uint32))) & 3
    return np.take_along_axis(pal, idx[:, :, None].astype(np.intp), axis=1).astype(np.uint8)


def _alpha_texels(blocks: np.ndarray) -> np.ndarray:
    """(n, 16) uint8 from (n, 8) uint8 BC3 alpha blocks."""
    a0, a1 = blocks[:, 0].astype(np.int32), blocks[:, 1].astype(np.int32)
    bits = np.zeros(len(blocks), np.uint64)
    for i in range(6):
        bits |= blocks[:, 2 + i].astype(np.uint64) << np.uint64(8 * i)
    eight = a0 > a1
    pal = np.zeros((len(blocks), 8), np.int32)
    pal[:, 0], pal[:, 1] = a0, a1
    for i in range(1, 7):
        pal[:, 1 + i] = np.where(eight, ((7 - i) * a0 + i * a1 + 3) // 7,
                                 ((5 - i) * a0 + i * a1 + 2) // 5 if i < 5 else (0 if i == 5 else 255))
    idx = (bits[:, None] >> (np.uint64(3) * np.arange(16, dtype=np.uint64))) & np.uint64(7)
    return np.take_along_axis(pal, idx.astype(np.intp), axis=1).astype(np.uint8)


def decode_bc(payload: bytes, width: int, height: int, fourcc: str) -> np.ndarray:
    """One mip level of DXT1/DXT5 to (height, width, 4) uint8 RGBA."""
    bw, bh = max(1, (width + 3) // 4), max(1, (height + 3) // 4)
    size = 8 if fourcc == "DXT1" else 16
    raw = np.frombuffer(payload, np.uint8, count=bw * bh * size).reshape(-1, size)
    if fourcc == "DXT1":
        texels = _colour_texels(raw, always_four=False)
    elif fourcc == "DXT5":
        texels = _colour_texels(raw[:, 8:], always_four=True)
        texels[:, :, 3] = _alpha_texels(raw[:, :8])
    else:
        raise ValueError(f"unsupported fourcc {fourcc}")
    image = texels.reshape(bh, bw, 4, 4, 4).transpose(0, 2, 1, 3, 4).reshape(bh * 4, bw * 4, 4)
    return image[:height, :width]


# --- measurements ---------------------------------------------------------------------------

def box_down(a: np.ndarray) -> np.ndarray:
    h, w = a.shape[0] // 2, a.shape[1] // 2
    return a[:2 * h, :2 * w].reshape(h, 2, w, 2, -1).mean(axis=(1, 3))


def _blur3(a: np.ndarray) -> np.ndarray:
    p = np.pad(a, [(1, 1), (1, 1)] + [(0, 0)] * (a.ndim - 2), mode="wrap")
    return sum(p[y:y + a.shape[0], x:x + a.shape[1]] for y in range(3) for x in range(3)) / 9.0


def detail(rgb: np.ndarray) -> float:
    """Fine-detail contrast: std of luma minus its 3x3 mean, in 8-bit units."""
    luma = rgb[..., :3].astype(np.float64) @ np.array([0.2126, 0.7152, 0.0722])
    return float((luma - _blur3(luma)).std())


def srgb_to_linear(x: np.ndarray) -> np.ndarray:
    x = x / 255.0
    return np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(x: np.ndarray) -> np.ndarray:
    return 255.0 * np.where(x <= 0.0031308, x * 12.92, 1.055 * np.power(np.maximum(x, 0), 1 / 2.4) - 0.055)


def colour_seam(upper: np.ndarray, lower: np.ndarray) -> Dict[str, float]:
    """How much `lower` differs from a 2x2 box average of `upper` (what trilinear blends between)."""
    down = box_down(upper[..., :3].astype(np.float64))
    low = lower[..., :3].astype(np.float64)
    return {"mae": round(float(np.abs(down - low).mean()), 3),
            "mean_shift": round(float(np.abs(down.mean(axis=(0, 1)) - low.mean(axis=(0, 1))).max()), 3),
            "detail_upper_down": round(detail(down), 3), "detail_lower": round(detail(low), 3)}


def decode_normals(rgba: np.ndarray) -> np.ndarray:
    """WoT DXT5nm: X in alpha, Y in green, Z rebuilt. (h, w, 3) unit vectors."""
    x = rgba[..., 3].astype(np.float64) / 127.5 - 1.0
    y = rgba[..., 1].astype(np.float64) / 127.5 - 1.0
    z = np.sqrt(np.clip(1.0 - x * x - y * y, 0.0, 1.0))
    v = np.stack([x, y, z], axis=-1)
    return v / np.linalg.norm(v, axis=-1, keepdims=True)


def _unit(v: np.ndarray) -> np.ndarray:
    return v / np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), 1e-9)


def _angles(a: np.ndarray, c: np.ndarray) -> np.ndarray:
    """Angle between directions; both sides are normalised, since box-averaged normals are shorter than 1."""
    a, c = _unit(a), _unit(c)
    return np.degrees(np.arccos(np.clip((a * c).sum(axis=-1), -1.0, 1.0)))


def bumpiness(v: np.ndarray) -> float:
    """Mean angle between each normal and its 3x3 neighbourhood mean, in degrees."""
    return float(_angles(_blur3(v), v).mean())


def normal_seam(upper: np.ndarray, lower: np.ndarray) -> Dict[str, float]:
    down = box_down(decode_normals(upper))
    low = decode_normals(lower)
    angle = _angles(down, low)
    mask = np.abs(box_down(upper[..., :1].astype(np.float64))[..., 0] - lower[..., 0].astype(np.float64))
    return {"angle_mean": round(float(angle.mean()), 3), "angle_p95": round(float(np.percentile(angle, 95)), 3),
            "angle_p99": round(float(np.percentile(angle, 99)), 3), "mask_mae": round(float(mask.mean()), 3),
            "bump_upper_down": round(bumpiness(down), 3), "bump_lower": round(bumpiness(low), 3)}


def mask_change(a: np.ndarray, c: np.ndarray) -> Dict[str, int]:
    """Decoded red (WoT cutout mask) compared texel by texel: how many differ and by how much at most."""
    delta = np.abs(a[..., 0].astype(np.int16) - c[..., 0].astype(np.int16))
    return {"texels": int(delta.size), "differ": int(np.count_nonzero(delta)), "max_delta": int(delta.max())}


def same_level(a: np.ndarray, c: np.ndarray, kind: str) -> Dict[str, Any]:
    if kind == "ANM":
        angle = _angles(decode_normals(a), decode_normals(c))
        return {"angle_mean": round(float(angle.mean()), 3), "angle_p95": round(float(np.percentile(angle, 95)), 3),
                "mask": mask_change(a, c)}
    diff = np.abs(a[..., :3].astype(np.float64) - c[..., :3])
    return {"mae": round(float(diff.mean()), 3), "detail_a": round(detail(a), 3), "detail_b": round(detail(c), 3)}


def stock_downsample_convention(hd: np.ndarray, sd: np.ndarray) -> Dict[str, float]:
    """Which 2x2 average matches the game's own HD->SD step better: gamma bytes or linear light."""
    rgb = hd[..., :3].astype(np.float64)
    gamma = box_down(rgb)
    linear = linear_to_srgb(box_down(srgb_to_linear(rgb)))
    low = sd[..., :3].astype(np.float64)
    return {"gamma_mae": round(float(np.abs(gamma - low).mean()), 3),
            "linear_mae": round(float(np.abs(linear - low).mean()), 3)}


def chain_level(hd_payload: bytes, sd_payload: bytes, w: int, h: int, fourcc: str, level: int) -> np.ndarray:
    if level == 0:
        return decode_bc(hd_payload, w, h, fourcc)
    start, end = sd_level_span(w, h, fourcc, level)
    return decode_bc(sd_payload[start:end], *level_dims(w, h, level), fourcc)


def measure(hd: bytes, sds: Dict[str, bytes], w: int, h: int, fourcc: str, kind: str, n: int) -> Dict[str, Any]:
    """Seams on both sides of level n for each variant; only level n differs between variants."""
    seam = normal_seam if kind == "ANM" else colour_seam
    shared = {lv: chain_level(hd, sds["A"], w, h, fourcc, lv) for lv in (n - 1, n + 1)}
    native = {name: chain_level(hd, sd, w, h, fourcc, n) for name, sd in sds.items()}
    out: Dict[str, Any] = {"native_level": n}
    for name, level in native.items():
        out[name] = {"upper_seam": seam(shared[n - 1], level), "lower_seam": seam(level, shared[n + 1])}
        if name != "A":
            out[f"A_vs_{name}_at_native"] = same_level(native["A"], level, kind)
    if kind == "AM" and "B" in native:
        out["stock_hd_to_sd"] = stock_downsample_convention(native["B"], shared[n + 1])
    return out


# --- building the two variants --------------------------------------------------------------

def read_config(path: str) -> Dict[str, Any]:
    """config.json as it is. Unlike load_config, never creates or rewrites it."""
    if not os.path.isfile(path):
        raise FileNotFoundError(f"{path} does not exist; this experiment never creates one")
    with open(path, encoding="utf-8") as f:
        config = json.load(f)
    if not isinstance(config, dict) or not config.get("game_dir"):
        raise ValueError(f"{path} has no game_dir")
    return config


def read_cached_upscale(path: Optional[str], size: Tuple[int, int]):
    """The cached PNG itself, or (None, reason). Never falls back to overrides, migration or upscaling."""
    from PIL import Image
    if path is None or not os.path.isfile(path):
        return None, "no current cached upscale"
    with Image.open(path) as f:
        if f.size != size:
            return None, f"cached upscale is {f.size[0]}x{f.size[1]}, expected {size[0]}x{size[1]}"
        return f.convert("RGBA"), ""

def _read_member(pkg_zips: Dict[str, zipfile.ZipFile], game_dir: str, pkg: str, member: str) -> bytes:
    if pkg not in pkg_zips:
        pkg_zips[pkg] = zipfile.ZipFile(os.path.join(game_dir, "res", "packages", pkg))
    return pkg_zips[pkg].read(member)


def run(tank: str, only: str, out: str, config_path: str, kinds: Tuple[str, ...] = ("AM", "ANM"),
        blend: float = 0.0) -> Dict[str, Any]:
    config = read_config(config_path)
    game_dir = config["game_dir"]
    spec = b.resolve_active_tank_specs(config, game_dir)[tank]
    nation, vehicle = spec["nation"], spec["vehicle_dir"]
    am_model, anm_model = config.get("am_model", b.DEFAULT_AM_MODEL), config.get("anm_model", b.DEFAULT_ANM_MODEL)
    cached = set(os.listdir(b.DEFAULT_CACHE_DIR))
    deployed = os.path.join(b.DEFAULT_OUT_DIR, spec["wotmod"])
    deployed_zip = zipfile.ZipFile(deployed) if os.path.isfile(deployed) else None
    os.makedirs(out, exist_ok=True)
    pkg_zips: Dict[str, zipfile.ZipFile] = {}
    report: Dict[str, Any] = {"tank": tank, "textures": {}}
    entries: Dict[str, Dict[str, bytes]] = {"A": {}, "B": {}, "C": {}}
    try:
        for rel, pkg, vw, vh, tw, th, fourcc, kind in spec["textures"]:
            if only and only.casefold() not in rel.casefold():
                continue
            row: Dict[str, Any] = {"size": f"{tw}x{th}", "source": f"{vw}x{vh}", "fourcc": fourcc, "kind": kind}
            report["textures"][rel] = row
            model = anm_model if kind == "ANM" else am_model
            if not b._has_ai_model(b.DEFAULT_REALESRGAN, model, use_npu=config.get("use_npu", True)):
                row["skipped"] = f"model {model} isn't installed, so the build would not use the AI cache"
                continue
            png = b.find_tank_cache_path(game_dir, nation, vehicle, rel, pkg, model, tw, th,
                                         cached_names=cached, cache_dir=b.DEFAULT_CACHE_DIR)
            if png is not None and png != b.tank_cache_path(game_dir, nation, vehicle, rel, pkg, model, tw, th,
                                                            b.DEFAULT_CACHE_DIR):
                png = None  # a legacy name; migrating it would rename a cache file
            im, why = read_cached_upscale(png, (tw, th))
            if im is None:
                row["skipped"] = why
                continue
            base = f"vehicles/{nation}/{vehicle}/{rel}"
            original_hd = _read_member(pkg_zips, game_dir, pkg, base + "_hd.dds")
            vanilla_sd = b._read_vanilla_sd(pkg_zips, None, game_dir, pkg, nation, vehicle, rel)
            mips = max(tw, th).bit_length()
            added, why = (None, "no stock SD") if vanilla_sd is None else b.plan_vanilla_sd_reuse(
                vanilla_sd, tw // 2, th // 2, mips - 1, fourcc)
            if added is None:
                row["skipped"] = f"A has no stock SD tail: {why}"
                continue
            n = native_level(tw, th, vw, vh)
            s0 = calc_dxt_mip_size(tw, th, fourcc)
            with tempfile.TemporaryDirectory(dir=out) as work:
                full = b._texconv_encode(im, fourcc, "0", b.DEFAULT_TEXCONV, work, "a", uniform=kind == "ANM")
                sd_a = full[s0:s0 + sum(calc_dxt_mip_size(*level_dims(tw, th, i), fourcc) for i in range(1, 1 + added))] \
                    + vanilla_sd[128:]
                sds = {"A": sd_a}
                sds["B"], reason = (splice_native_level(sd_a, tw, th, fourcc, n, added, original_hd)
                                    if kind in kinds else (None, f"{kind} isn't in --kinds"))
                if kind == "AM" and blend and sds["B"] is not None:
                    sds["C"], _ = replace_level(sd_a, tw, th, fourcc, n, blend_level(
                        sd_a, original_hd, tw, th, fourcc, n, blend, work))
            hd_payload = full[:s0]
            hd_file = build_dds_header(tw, th, 1, fourcc, pitch_or_linear=s0, is_hd=True) + hd_payload
            sd_hdr = build_dds_header(tw // 2, th // 2, mips - 1, fourcc,
                                      pitch_or_linear=calc_dxt_mip_size(tw // 2, th // 2, fourcc))
            vfs = f"res/{base}"
            if deployed_zip is not None:
                try:
                    row["A_matches_deployed"] = (deployed_zip.read(vfs + "_hd.dds") == hd_file
                                                 and deployed_zip.read(vfs + ".dds") == sd_hdr + sd_a)
                except KeyError:
                    row["A_matches_deployed"] = "not in deployed package"
            if sds["B"] is None:
                row["B"] = f"kept current path: {reason}"
            sds = {name: sd for name, sd in sds.items() if sd is not None}
            for variant in entries:
                sd = sds.get(variant, sd_a)  # a texture without this variant keeps A, so each archive is whole
                entries[variant][vfs + "_hd.dds"], entries[variant][vfs + ".dds"] = hd_file, sd_hdr + sd
            if len(sds) == 1:
                continue
            row.update(measure(hd_payload, sds, tw, th, fourcc, kind, n))
            if "B" in sds:
                row["checks"] = check_pair(sd_a, sds["B"], tw, th, fourcc, n, original_hd)
            for variant, sd in sds.items():
                stem = os.path.join(out, variant, rel)
                os.makedirs(os.path.dirname(stem), exist_ok=True)
                with open(stem + "_hd.dds", "wb") as f:
                    f.write(hd_file)
                with open(stem + ".dds", "wb") as f:
                    f.write(sd_hdr + sd)
    finally:
        for zf in pkg_zips.values():
            zf.close()
        if deployed_zip is not None:
            deployed_zip.close()
    for variant, files in entries.items():
        if files and (variant != "C" or blend):
            path = os.path.join(out, f"{variant}_{spec['wotmod']}")
            write_wotmod_stored(path, files, meta={"id": f"local.tank4k.experiment.{variant.lower()}.{tank}",
                                                   "name": f"Mip splice experiment {variant}"})
            report[f"{variant}_archive"] = {"path": path, "stored_and_valid": archive_valid(path)}
    with open(os.path.join(out, "report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1)
    return report


def blend_level(sd_a: bytes, original_hd: bytes, w: int, h: int, fourcc: str, n: int, t: float,
                work: str) -> bytes:
    """Variant C: A's level n moved `t` of the way toward the original, encoded as one level by texconv.

    Both inputs are already BC-decoded, so C carries one extra round of compression."""
    from PIL import Image
    lw, lh = level_dims(w, h, n)
    ours = chain_level(b"", sd_a, w, h, fourcc, n).astype(np.float64)
    theirs = decode_bc(original_hd[128:], lw, lh, fourcc).astype(np.float64)
    mixed = np.clip(np.round(ours * (1 - t) + theirs * t), 0, 255).astype(np.uint8)
    return b._texconv_encode(Image.fromarray(mixed, "RGBA"), fourcc, "1", b.DEFAULT_TEXCONV, work, "c")


def check_pair(sd_a: bytes, sd_b: bytes, w: int, h: int, fourcc: str, n: int, original_hd: bytes) -> Dict[str, bool]:
    start, end = sd_level_span(w, h, fourcc, n)
    return {"same_length": len(sd_a) == len(sd_b),
            "only_native_level_differs": sd_a[:start] == sd_b[:start] and sd_a[end:] == sd_b[end:],
            "native_level_is_original": sd_b[start:end] == original_hd[128:]}


def archive_valid(path: str) -> bool:
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None or any(i.compress_type != zipfile.ZIP_STORED for i in archive.infolist()):
            return False
        for name in archive.namelist():
            if name.endswith(".dds"):
                data = archive.read(name)
                info = parse_dds_header(data[:128])
                if info["expected_size"] != len(data) or info["mips"] != (1 if name.endswith("_hd.dds")
                                                                         else max(info["width"], info["height"]).bit_length()):
                    return False
    return True


# --- re-measuring saved samples, and one controlled normal-only package ---------------------

def _read(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def _pair(folder: str, rel: str) -> Tuple[bytes, bytes]:
    return _read(os.path.join(folder, rel + "_hd.dds")), _read(os.path.join(folder, rel + ".dds"))


def remeasure(samples: str) -> Dict[str, Any]:
    """Measure the saved A/B DDS pairs again (no game, cache or texconv), both transitions per map."""
    with open(os.path.join(samples, "report.json"), encoding="utf-8") as f:
        report = json.load(f)
    out: Dict[str, Any] = {}
    for rel, row in report["textures"].items():
        if "native_level" not in row:
            continue
        hd, sd_a = _pair(os.path.join(samples, "A"), rel)
        sd_b = _read(os.path.join(samples, "B", rel + ".dds"))
        info = parse_dds_header(hd[:128])
        out[rel] = {"kind": row["kind"], **measure(hd[128:], {"A": sd_a[128:], "B": sd_b[128:]}, info["width"],
                                                   info["height"], info["fourcc"], row["kind"], row["native_level"])}
    return out


def check_pairs(files: Dict[str, bytes]) -> None:
    """Every _hd.dds has its SD partner at half size: same format, 1 HD level, a full SD chain, exact lengths."""
    for name, data in files.items():
        if not name.endswith("_hd.dds"):
            if name.endswith(".dds") and name[:-4] + "_hd.dds" not in files:
                raise ValueError(f"{name} has no HD partner")
            continue
        sd_name = name[:-len("_hd.dds")] + ".dds"
        if sd_name not in files:
            raise ValueError(f"{name} has no SD partner")
        hd, sd = parse_dds_header(data[:128]), parse_dds_header(files[sd_name][:128])
        if (hd["fourcc"], hd["width"], hd["height"], hd["mips"]) != (sd["fourcc"], 2 * sd["width"], 2 * sd["height"], 1) \
                or sd["mips"] != max(sd["width"], sd["height"]).bit_length() \
                or len(data) != hd["expected_size"] or len(files[sd_name]) != sd["expected_size"]:
            raise ValueError(f"{name} and {sd_name} don't form a valid HD/SD pair")


EXPERIMENT_RECIPE = "[recipe:experiment-anm-native-mip1-"


def build_controlled(baseline: str, samples: Tuple[str, ...], out: str) -> Dict[str, Any]:
    """A = exact copy of the baseline package. B = A with ANM mip 1 replaced by the game's own HD payload,
    only for sampled normal maps whose decoded red channel stays identical. Everything else stays byte for byte."""
    import shutil
    with zipfile.ZipFile(baseline) as archive:
        infos = archive.infolist()
        files = {i.filename: archive.read(i) for i in infos}
    names = [i.filename for i in infos]
    if len(set(names)) != len(names) or any(i.compress_type != zipfile.ZIP_STORED for i in infos):
        raise ValueError(f"{baseline} has repeated names or compressed entries")
    check_pairs(files)
    manifest: Dict[str, Any] = {"baseline": baseline, "changed": {}, "skipped": {}}
    replaced: Dict[str, Tuple[bytes, int, int]] = {}
    for folder in samples:
        with open(os.path.join(folder, "report.json"), encoding="utf-8") as f:
            report = json.load(f)
        for rel, row in report["textures"].items():
            member = next((n for n in names if n.endswith(f"/{rel}.dds")), None)
            if member is None:
                manifest["skipped"][rel] = "not in the baseline package"
            elif row["kind"] != "ANM":
                manifest["skipped"][member] = "colour map: stays A"
            elif "native_level" not in row:
                manifest["skipped"][member] = f"no sample: {row.get('skipped') or row.get('B')}"
            elif _pair(os.path.join(folder, "A"), rel) != (files[member[:-4] + "_hd.dds"], files[member]):
                manifest["skipped"][member] = "stale sample: scratch A differs from the baseline"
            else:
                hd = parse_dds_header(files[member[:-4] + "_hd.dds"][:128])
                w, h, fourcc = hd["width"], hd["height"], hd["fourcc"]
                if (not member.endswith("_ANM.dds") or fourcc != "DXT5"
                        or type(row["native_level"]) is not int or row["native_level"] != 1
                        or row.get("source") != f"{w // 2}x{h // 2}"):
                    raise ValueError(f"{member} is not a 2x DXT5 normal map with native mip 1")
                n = 1
                sd_a, sd_b = files[member], _read(os.path.join(folder, "B", rel + ".dds"))
                start, end = (128 + x for x in sd_level_span(w, h, fourcc, n))
                if len(sd_b) != len(sd_a) or sd_b[:start] != sd_a[:start] or sd_b[end:] != sd_a[end:]:
                    manifest["skipped"][member] = "sample B changes more than the native level"
                    continue
                mask = mask_change(chain_level(b"", sd_a[128:], w, h, fourcc, n), chain_level(b"", sd_b[128:], w, h, fourcc, n))
                if mask["differ"]:
                    manifest["skipped"][member] = (f"cutout mask (red) differs in {mask['differ']} of {mask['texels']} "
                                                   f"texels, up to {mask['max_delta']}/255: stays A")
                    continue
                replaced[member] = (sd_b, start, end)
                manifest["changed"][member] = f"mip {n} ({start}-{end}) is the game's own HD payload; red identical"
    for name in names:
        if name.endswith("_ANM.dds") and name not in replaced and name not in manifest["skipped"]:
            manifest["skipped"][name] = "not sampled: stays A"
    meta = files["meta.xml"].decode("utf-8")
    if "[recipe:" not in meta:
        raise ValueError("baseline meta.xml has no recipe tag")
    files_b = {**files, **{m: data for m, (data, _, _) in replaced.items()},
               "meta.xml": meta.replace("[recipe:", EXPERIMENT_RECIPE, 1).encode("utf-8")}
    name = os.path.basename(baseline)
    path_a, path_b = os.path.join(out, "A", name), os.path.join(out, "B", name)
    os.makedirs(os.path.dirname(path_a), exist_ok=True)
    shutil.copyfile(baseline, path_a)
    write_wotmod_stored(path_b, [(n, files_b[n]) for n in names])
    manifest["verified"] = verify_controlled(baseline, path_a, path_b, {m: (s, e) for m, (_, s, e) in replaced.items()})
    with open(os.path.join(out, name + ".manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=1)
    return manifest


def verify_controlled(baseline: str, path_a: str, path_b: str, spans: Dict[str, Tuple[int, int]]) -> Dict[str, Any]:
    """Raises unless A is the baseline byte for byte and B differs only in the named levels and the recipe tag."""
    if _read(path_a) != _read(baseline):
        raise ValueError("A is not an exact copy of the baseline")
    with zipfile.ZipFile(baseline) as base, zipfile.ZipFile(path_b) as var:
        names = [i.filename for i in var.infolist()]
        if names != [i.filename for i in base.infolist()] or len(set(names)) != len(names):
            raise ValueError("B doesn't hold exactly the baseline's members")
        if var.testzip() is not None or any(i.compress_type != zipfile.ZIP_STORED for i in var.infolist()):
            raise ValueError("B isn't a whole stored archive")
        files = {n: var.read(n) for n in names}
        check_pairs(files)
        changed = []
        for n in names:
            old, new = base.read(n), files[n]
            if old == new:
                continue
            changed.append(n)
            if n == "meta.xml":
                if new.decode("utf-8") != old.decode("utf-8").replace("[recipe:", EXPERIMENT_RECIPE, 1):
                    raise ValueError("meta.xml changed beyond the recipe tag")
            elif n not in spans:
                raise ValueError(f"{n} changed but wasn't selected")
            else:
                start, end = spans[n]
                sd = parse_dds_header(old[:128])
                if (not n.endswith("_ANM.dds") or sd["fourcc"] != "DXT5"
                        or (start, end) != (128, 128 + calc_dxt_mip_size(sd["width"], sd["height"], "DXT5"))):
                    raise ValueError(f"{n} has an invalid mip 1 span")
                if len(old) != len(new) or old[:start] != new[:start] or old[end:] != new[end:]:
                    raise ValueError(f"{n} changed outside its native level")
    return {"members": len(names), "changed": changed, "stored": True, "pairs_valid": True}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--remeasure", metavar="SAMPLES", nargs="+",
                        help="measure saved sample folders again instead of building samples")
    parser.add_argument("--controlled", metavar="BASELINE.wotmod",
                        help="build controlled A/B packages from this complete package and the --remeasure samples")
    parser.add_argument("--tank", help="tank key from config.json")
    parser.add_argument("--only", default="", help="only textures whose path contains this")
    parser.add_argument("--out", required=True, help="scratch folder (never the game or MOD folder)")
    parser.add_argument("--config", default=b.DEFAULT_CONFIG_PATH)
    parser.add_argument("--kinds", default="AM,ANM", help="texture kinds variant B splices (AM, ANM)")
    parser.add_argument("--blend", type=float, default=0.0,
                        help="also build variant C: colour level n blended this far toward the original (0-1)")
    args = parser.parse_args()
    out = os.path.abspath(args.out)
    for guarded in (b.DEFAULT_OUT_DIR, b.DEFAULT_CACHE_DIR):
        if os.path.normcase(out).startswith(os.path.normcase(os.path.abspath(guarded))):
            parser.error(f"--out must not be inside {guarded}")
    if args.remeasure:
        os.makedirs(out, exist_ok=True)
        if args.controlled:
            result: Dict[str, Any] = build_controlled(os.path.abspath(args.controlled), tuple(args.remeasure), out)
        else:
            result = {folder: remeasure(folder) for folder in args.remeasure}
            with open(os.path.join(out, "remeasured.json"), "w", encoding="utf-8") as f:
                json.dump(result, f, indent=1)
        print(json.dumps(result, indent=1))
        return
    if not args.tank:
        parser.error("--tank is required when building samples")
    config = read_config(args.config)
    if os.path.normcase(out).startswith(os.path.normcase(os.path.abspath(config["game_dir"]))):
        parser.error("--out must not be inside the game folder")
    kinds = tuple(k.strip().upper() for k in args.kinds.split(",") if k.strip())
    print(json.dumps(run(args.tank, args.only, out, args.config, kinds, args.blend), indent=1))


if __name__ == "__main__":
    main()
