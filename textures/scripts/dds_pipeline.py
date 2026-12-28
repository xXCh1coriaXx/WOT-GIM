from __future__ import annotations

import functools
import os

import io
import re
import struct
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Any

if TYPE_CHECKING:
    from PIL import Image, ImageFont

from textures.scripts.hw_compute import (
    detect_cpu_topology,
    run_subprocess_ecore,
)
from textures.scripts.wot_common import (
    TANK_SPECS,
    parse_dds_header,
    package_owner_error,
    tank_package_names,
)
from textures.scripts.wot_discovery import (
    batch_discovery_cache,
    get_tank_spec_dict,
    is_excluded_tank_texture,
)

from textures.scripts.app_paths import CACHE_DIR as _DATA_CACHE_DIR, OUT_DIR as _DATA_OUT_DIR
from unified.core.errors import CancelledError


class BuildCancelled(CancelledError):
    """Raised when a build or sync operation is cancelled via cancel_event."""

    def __init__(self, message: str = "Operation cancelled by user", **kwargs: Any) -> None:
        super().__init__(message, **kwargs)


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise BuildCancelled("Operation cancelled by user")


class TextureProgress:
    """Called under each packer's completion lock."""
    def __init__(self, total):
        from time import monotonic
        self.started = monotonic()
        self.total = total
        self.hits = 0

    def completed(self, current, name, hit):
        from time import monotonic
        self.hits += int(hit)
        elapsed = monotonic() - self.started
        remaining = self.total - current
        eta = round(elapsed * remaining / current) if current >= 3 and remaining else None
        message = f"{name} | {self.hits} cached, {remaining} left"
        if eta is not None:
            message += f" (~{eta}s)"
        return dict(message=message, cache_hits=self.hits, elapsed_s=round(elapsed, 2),
                    eta_s=eta, texture_stage="encoded")


def _emit_progress(progress_cb: Callable[[dict[str, Any]], None] | None, event: dict[str, Any]) -> None:
    if progress_cb is not None:
        progress_cb(event)


def resolve_active_tank_specs(
    config: dict[str, Any] | None,
    game_dir: str,
    include_disabled: bool = False,
) -> dict[str, dict[str, Any]]:
    """Resolves canonical AM+ANM tank specs from config.json via wot_discovery, falling back to TANK_SPECS."""
    if config is None or "tanks" not in config or not isinstance(config["tanks"], list):
        return dict(TANK_SPECS)
    tank_package_names(config["tanks"])
    from unified.garage_sync.reader import equipped_styles

    styles = equipped_styles()
    specs: dict[str, dict[str, Any]] = {}
    with batch_discovery_cache():
        for entry in config["tanks"]:
            if not include_disabled and not entry.get("enabled", True):
                continue
            spec = get_tank_spec_dict(entry, game_dir, config=config, equipped=styles.get(entry["vehicle_dir"], set()))
            spec["textures"] = [
                item for item in spec["textures"]
                if item[-1] in ("AM", "ANM") and not is_excluded_tank_texture(item[0])
            ]
            specs[spec["key"]] = spec
    return specs

def __getattr__(name: str) -> Any:
    if name == "DEFAULT_GAME_DIR":
        from textures.scripts.wot_locate import default_game_dir

        val = default_game_dir()
        globals()["DEFAULT_GAME_DIR"] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


_script_path = Path(__file__).resolve()
DEFAULT_MOD_REPO_DIR = str(
    _script_path.parents[2]
    if len(_script_path.parents) > 2
    and ((_script_path.parents[2] / "cache_upscaled").exists() or (_script_path.parents[2] / "textures" / "scripts").exists())
    else _script_path.parents[1]
)
DEFAULT_OUT_DIR = _DATA_OUT_DIR
DEFAULT_SRC_TEXTURES_DIR = os.path.join(DEFAULT_MOD_REPO_DIR, "src_textures")
DEFAULT_TEXCONV = os.path.join(DEFAULT_MOD_REPO_DIR, "tools", "texconv.exe")
DEFAULT_CACHE_DIR = _DATA_CACHE_DIR

MIP_MARKER_REGIONS: dict[str, list[tuple[float, float, float, float]]] = {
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

DEFAULT_AM_MARKER_REGIONS: list[tuple[float, float, float, float]] = [
    (0.08, 0.10, 0.34, 0.18),
    (0.37, 0.10, 0.63, 0.18),
    (0.66, 0.10, 0.92, 0.18),
    (0.08, 0.46, 0.34, 0.54),
    (0.37, 0.46, 0.63, 0.54),
    (0.66, 0.46, 0.92, 0.54),
    (0.22, 0.76, 0.48, 0.84),
    (0.52, 0.76, 0.78, 0.84),
]

CAMO_MARKER_REGIONS: list[tuple[float, float, float, float]] = [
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

def _find_bold_font(size: int) -> ImageFont.ImageFont:
    from PIL import ImageFont

    for path in [r"C:\Windows\Fonts\arialbd.ttf", r"C:\Windows\Fonts\segoeuib.ttf", "arialbd.ttf"]:
        try:
            return ImageFont.truetype(path, size=max(8, size))
        except OSError:
            continue
    return ImageFont.load_default()


def _format_dim_token(edge: int) -> str:
    return f"{edge // 1024}K" if edge >= 1024 and edge % 1024 == 0 else str(edge)


def _compute_mip_badge_tag(size: tuple[int, int], mip_level: int) -> str:
    """Computes size-correct badge label (e.g. '4K MIP0', '4Kx2K MIP0', '512 MIP3')."""
    w, h = size
    if w == h:
        return f"{_format_dim_token(w)} MIP{mip_level}"
    return f"{_format_dim_token(w)}x{_format_dim_token(h)} MIP{mip_level}"


def stamp_mip_badges(im: Image.Image, tex_name: str, mip_level: int, *, label: str = "") -> Image.Image:
    """Stamps color-coded resolution badges onto exterior flat plates."""
    from PIL import ImageDraw

    if mip_level not in MIP_BADGE_STYLES:
        return im
    style = MIP_BADGE_STYLES[mip_level]
    regions = MIP_MARKER_REGIONS.get(tex_name, DEFAULT_AM_MARKER_REGIONS)
    if not regions:
        return im

    out = im.copy()
    out.info.pop("gim_cache_path", None)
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
    import numpy as np
    from PIL import Image, ImageDraw

    if mip_level not in MIP_BADGE_STYLES:
        return im

    arr = np.array(im.convert("RGBA"), dtype=np.float32, copy=True)
    h, w = arr.shape[:2]
    tag = _compute_mip_badge_tag((w, h), mip_level)

    active: list[int] = []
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


@functools.lru_cache(maxsize=1)
def _normal_table():
    """Compute the original float32 clamp once for all 65,536 packed X/Y pairs."""
    import numpy as np

    arr = np.zeros((256, 256, 4), dtype=np.uint8)
    arr[:, :, 3] = np.arange(256, dtype=np.uint8)[:, None]
    arr[:, :, 1] = np.arange(256, dtype=np.uint8)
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
    return arr[:, :, 3].copy(), arr[:, :, 1].copy()


def _normalize_dxt5nm(im: Image.Image) -> Image.Image:
    from PIL import Image
    import numpy as np

    arr = np.array(im if im.mode == "RGBA" else im.convert("RGBA"), copy=True)
    tx, ty = _normal_table()
    for start in range(0, im.height, 256):
        block = arr[start:start + 256]
        x, y = block[:, :, 3], block[:, :, 1]
        x[:], y[:] = tx[x, y], ty[x, y]
    arr[:, :, 2] = 0
    return Image.fromarray(arr, "RGBA")


def _ai_normal(src, size, upscale):
    """Pack X/Y for the fixed RG0 model, then restore the independent cutout mask."""
    from PIL import Image

    packed = Image.merge("RGB", (src.getchannel("A"), src.getchannel("G"), Image.new("L", src.size)))
    up = upscale(packed)
    if up.size != size:
        up = up.resize(size, Image.Resampling.LANCZOS)
    if all(lo == hi for lo, hi in up.getextrema()) and any(lo != hi for lo, hi in packed.getextrema()):
        raise RuntimeError("Refusing to use flat degenerate normal-map output")
    red = src.getchannel("R").resize(size, Image.Resampling.NEAREST)
    return Image.merge("RGBA", (red, up.getchannel("G"), Image.new("L", size), up.getchannel("R")))


# DDS_HEADER_DXT10 as the game ships it: BC7_UNORM (98), 2D texture, one slice.
DX10_BC7_HEADER = struct.pack("<IIIII", 98, 3, 0, 1, 0)


def dds_payload_offset(fourcc: str) -> int:
    """Byte offset of the first mip: DX10 files carry 20 more header bytes."""
    return 148 if fourcc == "DX10" else 128


def _resize_rgba_unpremultiplied(im: Image.Image, size: tuple[int, int]) -> Image.Image:
    """Resizes RGB and Alpha channels independently so Alpha=0 does not zero out RGB channels."""
    from PIL import Image

    rgba = im.convert("RGBA")
    if rgba.size == size:
        return rgba
    rgb = rgba.convert("RGB").resize(size, Image.Resampling.LANCZOS)
    alpha = rgba.getchannel("A").resize(size, Image.Resampling.LANCZOS)
    return Image.merge("RGBA", (*rgb.split(), alpha))


def _resize_dxt5nm(im: Image.Image, size: tuple[int, int], keep_blue: bool = False) -> Image.Image:
    """Downscales a WoT DXT5nm map for one mip level: X (alpha) / Y (green) Lanczos then unit-clamped,
    red cutout mask box-filtered like texconv's own mips, blue = 0.
    BC7 maps store data in blue, so ``keep_blue`` carries it over.

    On real tank maps this cut the seam against the stock SD tail by 5-7% vs texconv mips.
    """
    from PIL import Image

    r, g, source_blue, a = im.convert("RGBA").split()
    lanczos = Image.Resampling.LANCZOS
    blue = Image.new("L", size, 0)
    out = _normalize_dxt5nm(Image.merge("RGBA", (r.resize(size, Image.Resampling.BOX), g.resize(size, lanczos), blue, a.resize(size, lanczos))))
    if keep_blue:
        red, green, _blue, alpha = out.split()
        out = Image.merge("RGBA", (red, green, source_blue.resize(size, Image.Resampling.BOX), alpha))
    return out


def _extract_pkg_dds_as_rgba(
    pkg_zips: dict[str, Any],
    pkg_name: str,
    entry_candidates: list[str],
    game_dir: str,
    texconv_path: str,
    work_dir: str,
    base_name: str,
    pkg_lock: threading.Lock | None = None,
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
    from PIL import Image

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
    src_textures_dir: str | None,
    base_name: str,
    texconv_path: str,
    work_dir: str,
    e_cores_only: bool = True,
    identity: str | None = None,
) -> tuple[str, Image.Image] | None:
    """Checks src_textures/ for a user-supplied custom override texture."""
    from PIL import Image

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
    cached_src = im.info.get("gim_cache_path")
    created_input = True
    if isinstance(cached_src, str) and os.path.isfile(cached_src):
        in_png = cached_src
        created_input = False
        prefix = f"{tag}_"
        out_dds = os.path.join(work_dir, f"{prefix}{Path(cached_src).stem}.dds")
    else:
        prefix = ""
        # Uncompressed TGA feeds texconv byte-identical pixels ~10x faster than writing a PNG.
        if im.mode in ("RGB", "RGBA"):
            in_png = os.path.join(work_dir, f"{tag}_tc_in.tga")
            src_im = im.convert("RGB") if (fourcc.upper() == "DXT1" and im.mode == "RGBA") else im
            src_im.save(in_png, format="TGA")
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
    if prefix:
        cmd.extend(["-px", prefix])
    cmd.extend(["-y", "-o", work_dir, in_png])
    res = run_subprocess_ecore(cmd, e_cores_only=e_cores_only, text=True)
    if res.returncode != 0 or not os.path.isfile(out_dds):
        raise RuntimeError(f"texconv failed on {tag}: {res.stderr}\n{res.stdout}")
    with open(out_dds, "rb") as f:
        data = f.read()
    try:
        if created_input:
            os.remove(in_png)
        os.remove(out_dds)
    except OSError:
        pass
    return data if include_header else data[128:]


def _resolve_worker_count(cpu_workers: int, e_cores_only: bool, item_count: int) -> int:
    if item_count <= 1:
        return 1
    if cpu_workers and cpu_workers > 0:
        return max(1, min(cpu_workers, item_count))
    topo = detect_cpu_topology()
    workers = topo["recommended_workers"] if e_cores_only else max(2, min(16, topo["total_cores"]))
    return max(1, min(workers, item_count))


def plan_vanilla_sd_reuse(vanilla_sd: bytes, sd_w: int, sd_h: int, sd_mips: int,
                          fourcc: str) -> tuple[int | None, str]:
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
    offset = dds_payload_offset(fourcc)
    if info["expected_size"] + offset - 128 != len(vanilla_sd):
        return None, "vanilla SD size does not match its header"
    if fourcc == "DX10" and vanilla_sd[128:148] != DX10_BC7_HEADER:
        return None, "vanilla SD is not BC7_UNORM"
    for added in range(sd_mips):
        if (max(1, sd_w >> added), max(1, sd_h >> added)) == (info["width"], info["height"]):
            if sd_mips - added == info["mips"]:
                return added, ""
            break
    return None, f"dims {info['width']}x{info['height']}x{info['mips']} do not line up with {sd_w}x{sd_h}x{sd_mips}"


@functools.lru_cache(maxsize=8)
def _package_listing_at(pkg_dir: str, _mtime_ns: int) -> tuple[str, ...]:
    return tuple(sorted(os.listdir(pkg_dir)))


def _package_listing(pkg_dir: str) -> tuple[str, ...]:
    """Sorted res/packages listing, cached until the directory changes (one scan per build, not per texture)."""
    try:
        return _package_listing_at(pkg_dir, os.stat(pkg_dir).st_mtime_ns)
    except OSError:
        return ()


def _read_vanilla_sd(pkg_zips: dict[str, Any], pkg_lock: threading.Lock | None, game_dir: str,
                     pkg_name: str, nation: str, vehicle_dir: str, rel_base_no_ext: str) -> bytes | None:
    """Reads the stock SD (full mip chain) DDS; the SD lives in the sibling package without `_hd`."""
    import zipfile
    member = f"vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}.dds"
    # SD lives in the non-HD sibling; split packages don't share part numbers
    # (e.g. vehicles_level_09_hd-part2.pkg -> vehicles_level_09-part1/-part2.pkg).
    level = re.sub(r"(_hd)?(-part\d+)?\.pkg$", "", pkg_name)
    pkg_dir = os.path.join(game_dir, "res", "packages")
    siblings = [
        name for name in _package_listing(pkg_dir)
        if re.fullmatch(re.escape(level) + r"(-part\d+)?\.pkg", name)
    ]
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


def check_package_size(staged) -> None:
    if os.path.getsize(staged) >= 2**31:
        raise ValueError("A texture package must be smaller than 2 GiB. Choose a lower detail setting.")


def replace_owned_package(staged: str, dst: str, meta_id: str) -> None:
    """Recheck ownership after the build or copy, just before publication."""
    check_package_size(staged)
    conflict = package_owner_error(dst, meta_id)
    if conflict:
        raise ValueError(conflict)
    os.replace(staged, dst)
