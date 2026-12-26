"""Shore foam textures at twice their size, for the water surface shader (proxy/shaders/main/water_surface.hlsl).

The game's 512 px foam is stretched over about 1.6 screen pixels per texel near the camera, which blurs it. Only the new
largest mip is ours: a sharpened 2x copy. The stock mips follow it unchanged, so foam looks the same from further away.
"""

from io import BytesIO
from pathlib import Path
import zipfile

import numpy as np
from PIL import Image, ImageFilter

from textures.scripts.wot_common import build_dds_header, calc_dxt_mip_size, calc_total_dds_size, parse_dds_header

# Client package -> foam textures of water maps. foam_ice_2 is 1024 px already and stays stock.
FOAM_MEMBERS: dict[str, tuple[str, ...]] = {
    "shared_content-part1.pkg": ("maps/water/foam_3.dds",),
    "shared_content-part2.pkg": ("maps/water/foam_ice_1.dds",),
    "shared_content_sandbox-part1.pkg": ("maps/water/foam_5.dds",),
    "shared_content_sandbox-part2.pkg": ("maps/water/foam_4.dds", "maps/water/foam_river_3.dds"),
}


def _alpha_blocks(alpha: np.ndarray) -> np.ndarray:
    """DXT5 alpha blocks (8 steps between each block's extremes). Pillow's own leave visible 4x4 blocks in thin foam."""
    height, width = alpha.shape
    pixels = alpha.reshape(height // 4, 4, width // 4, 4).swapaxes(1, 2).reshape(-1, 16).astype(np.int32)
    high, low = pixels.max(1), pixels.min(1)
    span = np.maximum(high - low, 1)[:, None]
    step = ((high[:, None] - pixels) * 14 + span) // (2 * span)  # 0 = high ... 7 = low
    code = np.where(step == 0, 0, np.where(step == 7, 1, step + 1)).astype(np.uint64)
    code[high == low] = 0
    bits = (code << (np.arange(16, dtype=np.uint64) * np.uint64(3))).sum(1, dtype=np.uint64)
    return (bits << np.uint64(16)) | (low.astype(np.uint64) << np.uint64(8)) | high.astype(np.uint64)


def sharpen_foam(stock: bytes) -> bytes:
    """A DXT5 foam texture with one more mip on top, twice the size of the old largest one."""
    info = parse_dds_header(stock)
    size, mips = info["width"], info["mips"]
    if info["fourcc"] != "DXT5" or info["height"] != size or len(stock) < info["expected_size"]:
        raise ValueError(f"Unexpected foam texture: {info}")
    image = Image.open(BytesIO(stock)).convert("RGBA")
    margin = 16  # the pattern tiles, so the filters must see across its edges
    tiled = Image.new("RGBA", (size + 2 * margin,) * 2)
    for x in (margin - size, margin, margin + size):
        for y in (margin - size, margin, margin + size):
            tiled.paste(image, (x, y))
    # Channels apart: Pillow would otherwise weight the colours with the foam in alpha.
    large = [channel.resize((2 * tiled.width,) * 2, Image.Resampling.LANCZOS)
             .filter(ImageFilter.UnsharpMask(radius=1.2, percent=120, threshold=0))
             .crop((2 * margin, 2 * margin, 2 * (margin + size), 2 * (margin + size)))
             for channel in tiled.split()]
    encoded = BytesIO()
    Image.merge("RGBA", large).save(encoded, "DDS", pixel_format="DXT5")
    blocks = np.frombuffer(encoded.getvalue()[128:], "<u8").reshape(-1, 2).copy()
    blocks[:, 0] = _alpha_blocks(np.asarray(large[3]))  # the shader reads only alpha
    level = blocks.tobytes()
    if len(level) != calc_dxt_mip_size(2 * size, 2 * size, "DXT5"):
        raise RuntimeError("The foam texture encoder wrote an unexpected size")
    out = build_dds_header(2 * size, 2 * size, mips + 1, "DXT5") + level + stock[128:info["expected_size"]]
    assert len(out) == calc_total_dds_size(2 * size, 2 * size, mips + 1, "DXT5")
    return out


def make_foam_textures(client: Path) -> dict[str, bytes]:
    """Package entries (res/...) built from the client's own textures."""
    entries = {}
    for package, members in FOAM_MEMBERS.items():
        with zipfile.ZipFile(client / "res" / "packages" / package) as archive:
            for member in members:
                entries[f"res/{member}"] = sharpen_foam(archive.read(member))
    return entries
