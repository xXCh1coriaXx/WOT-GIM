"""Texture classification, DDS dimension inspection, and lazy-loaded preview/thumbnail helpers."""

import functools
import io
import zipfile
from pathlib import Path
from typing import Any, Dict, Optional

from textures.scripts import app_paths
from textures.scripts.wot_common import normalize_tank_wotmod, parse_dds_header

DEFAULT_OUT_DIR = app_paths.OUT_DIR

def _classify_tank_texture(rel_base: str) -> tuple[str, str, Optional[str]]:
    """Return (part_id, part_label, skin_name) for a tank texture rel_base."""
    parts = rel_base.replace("\\", "/").split("/")
    skin_name = parts[1] if len(parts) >= 3 and parts[0].lower() in ("_skin", "_skins") else None
    stem = parts[-1].lower()
    if "hull" in stem:
        return "hull", "Hull", skin_name
    if "turret" in stem:
        return "turret", "Turret", skin_name
    if "gun" in stem or "cannon" in stem:
        return "gun", "Gun", skin_name
    if "chassis" in stem or "track" in stem:
        return "chassis", "Chassis", skin_name
    return "other", "Other", skin_name


def _archive_dds_dims(archive_path: Optional[Path]) -> Dict[str, tuple[int, int]]:
    """Return {member_name: (width, height)} for DDS entries inside a .wotmod archive."""
    if not archive_path:
        return {}
    try:
        archive_path = Path(archive_path)
        stamp = archive_path.stat()
        return _read_archive_dds_dims(
            archive_path, (stamp.st_dev, stamp.st_ino, stamp.st_mtime_ns, stamp.st_size),
        )
    except (OSError, zipfile.BadZipFile):
        return {}


@functools.lru_cache(maxsize=64)
def _read_archive_dds_dims(archive_path: Path, stamp: tuple[int, ...]) -> Dict[str, tuple[int, int]]:
    del stamp
    dims: Dict[str, tuple[int, int]] = {}
    with zipfile.ZipFile(archive_path, "r") as zf:
        for name in zf.namelist():
            if not name.lower().endswith(".dds"):
                continue
            try:
                with zf.open(name, "r") as fh:
                    hdr = parse_dds_header(fh.read(128))
                dims[name] = (hdr["width"], hdr["height"])
            except (ValueError, KeyError, zipfile.BadZipFile):
                continue
    return dims


def _configured_tank(config: Dict[str, Any], nation: str, vehicle_dir: str) -> Dict[str, Any]:
    return next((tank for tank in config.get("tanks", [])
                 if tank.get("nation") == nation and tank.get("vehicle_dir") == vehicle_dir), {})


def _local_file(directory: str, filename: str, suffix: str) -> Optional[Path]:
    if (not filename.lower().endswith(suffix) or ".." in filename
            or any(char in filename for char in ("/", "\\", ":", "\0"))):
        return None
    root = Path(directory).resolve()
    path = (root / filename).resolve()
    return path if path.parent == root else None


def _built_texture_archive(tank: Dict[str, Any], out_dir: str = DEFAULT_OUT_DIR) -> Optional[Path]:
    key = tank.get("key")
    if not key:
        return None
    return _local_file(out_dir, normalize_tank_wotmod(key, tank.get("wotmod")), ".wotmod")


_NORMAL_PREVIEW_SUFFIXES = (
    "_anm_hd.dds", "_anm.dds",
    "_nm_hd.dds", "_nm.dds",
    "_banm_hd.dds", "_banm.dds",
    "_bnm_hd.dds", "_bnm.dds",
)


def _is_normal_preview_entry(entry: str) -> bool:
    return entry.lower().endswith(_NORMAL_PREVIEW_SUFFIXES)


def _reconstruct_dxt5nm_preview(image: Any) -> Any:
    """Reconstruct a standard tangent-space RGB normal preview from WoT DXT5nm (X=Alpha, Y=Green)."""
    import numpy as np
    from PIL import Image

    arr = np.asarray(image.convert("RGBA"), dtype=np.float32)
    nx = (arr[:, :, 3] / 255.0) * 2.0 - 1.0
    ny = (arr[:, :, 1] / 255.0) * 2.0 - 1.0
    nz = np.sqrt(np.clip(1.0 - nx * nx - ny * ny, 0.0, 1.0))
    rgb = np.stack(
        [
            np.clip((nx * 0.5 + 0.5) * 255.0 + 0.5, 0.0, 255.0),
            np.clip((ny * 0.5 + 0.5) * 255.0 + 0.5, 0.0, 255.0),
            np.clip((nz * 0.5 + 0.5) * 255.0 + 0.5, 0.0, 255.0),
        ],
        axis=2,
    ).astype(np.uint8)
    return Image.fromarray(rgb, mode="RGB")


_CAMO_PREVIEW_BASE_RGB = (42.0, 44.0, 41.0)


def _apply_camo_palette_preview(image: Any, palette: tuple[tuple[int, int, int, int], ...]) -> Any:
    """Render a WoT RGBA channel-weight camo mask using its 4-color (c0..c3) palette."""
    import numpy as np
    from PIL import Image

    arr = np.asarray(image.convert("RGBA"), dtype=np.float32) / 255.0
    colors = np.asarray(palette, dtype=np.float32) / 255.0
    c_rgb = colors[:, :3]
    c_a = colors[:, 3]
    alpha = np.clip(np.tensordot(arr, c_a, axes=([2], [0])), 0.0, 1.0)
    camo_rgb = np.tensordot(arr, c_rgb * c_a[:, None], axes=([2], [0]))
    base = np.asarray(_CAMO_PREVIEW_BASE_RGB, dtype=np.float32) / 255.0
    out = np.clip(base * (1.0 - alpha[:, :, None]) + camo_rgb, 0.0, 1.0)
    return Image.fromarray((out * 255.0 + 0.5).astype(np.uint8), mode="RGB")


def _encode_texture_png(
    image: Any,
    thumbnail: bool = False,
    normal_map: bool = False,
    palette: tuple[tuple[int, int, int, int], ...] = (),
) -> bytes:
    from PIL import Image

    if image.width * image.height > 64 * 1024 * 1024:
        raise ValueError("Texture is too large to preview")
    buf = io.BytesIO()
    if len(palette) == 4:
        preview = _apply_camo_palette_preview(image, palette)
        preview.thumbnail((112, 112) if thumbnail else (2048, 2048), Image.Resampling.LANCZOS)
    elif normal_map:
        image.thumbnail((112, 112) if thumbnail else (2048, 2048), Image.Resampling.LANCZOS)
        preview = _reconstruct_dxt5nm_preview(image)
    else:
        image.thumbnail((112, 112) if thumbnail else (2048, 2048), Image.Resampling.LANCZOS)
        preview = image if image.mode == "RGB" else image.convert("RGB")
    preview.save(buf, format="PNG", compress_level=1)
    return buf.getvalue()


@functools.lru_cache(maxsize=256)
def _cached_thumbnail_png(
    archive: str,
    entry: str,
    mtime_ns: int,
    normal_map: bool = False,
    palette: tuple[tuple[int, int, int, int], ...] = (),
) -> bytes:
    from PIL import Image

    del mtime_ns
    with zipfile.ZipFile(archive) as zf, zf.open(entry) as dds, Image.open(dds) as image:
        return _encode_texture_png(image, thumbnail=True, normal_map=normal_map, palette=palette)


@functools.lru_cache(maxsize=256)
def _cached_vehicle_icon_png(archive: str, entry: str, mtime_ns: int) -> bytes:
    del mtime_ns
    with zipfile.ZipFile(archive) as zf:
        return zf.read(entry)
