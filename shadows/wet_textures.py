"""The height of water for the wet tank shaders (wet_shading.hlsl), in the unused blue channel of the game's dirt textures.

Every tank already samples the dirt normal map of its map, so the water needs no texture of its own. It is computed here,
not painted: thin ridges that split and join, which pass for runs when stretched and for the rims of puddles when not.
"""

from io import BytesIO
from pathlib import Path
import struct
import zipfile

import numpy as np
from PIL import Image

from textures.scripts.wot_common import parse_dds_header

# Client package -> dirt normal maps that the environments of battle maps name.
DIRT_MEMBERS: dict[str, tuple[str, ...]] = {
    "shared_content-part1.pkg": ("vehicles/russian/Tank_detail/Dirt2NM.dds",),
    "shared_content_sandbox-part1.pkg": ("vehicles/russian/Tank_detail/Dirt3NM.dds",),
}
SIZE = 1024  # as WATER_MAP_SIZE in the shader


def water_heights(size: int = SIZE) -> np.ndarray:
    """A tiling height map from 0 to 1 in which every height covers the same area."""
    waves = np.fft.fftfreq(size) * size
    frequency = np.hypot(*np.meshgrid(waves, waves))

    def noise(center: float, width: float, seed: int) -> np.ndarray:
        spectrum = np.fft.fft2(np.random.default_rng(seed).standard_normal((size, size)))
        bell = np.exp(-(np.log(np.maximum(frequency, .01) / center) / width) ** 2)
        values = np.fft.ifft2(spectrum * bell * (frequency > 0)).real
        return values / values.std()

    base = noise(7, .4, 1) + .28 * noise(17.5, .4, 2)
    slope = np.hypot(np.roll(base, -1, 0) - np.roll(base, 1, 0), np.roll(base, -1, 1) - np.roll(base, 1, 1)) / 2
    # Ridges where the noise crosses zero, as wide everywhere: the noise over its slope is about the distance to them.
    distance = np.minimum(np.abs(base) / (slope + .25 * slope.mean()), 60)
    heights = -np.hypot(distance, 4) + 3 * noise(5, .5, 5)
    heights = np.fft.ifft2(np.fft.fft2(heights) * np.exp(-(frequency / 110) ** 2)).real
    even = np.empty(size * size)
    even[np.argsort(heights.ravel(), kind="stable")] = (np.arange(size * size) + .5) / (size * size)
    return even.reshape(size, size)


def add_water(stock: bytes, heights: np.ndarray) -> bytes:
    """A DXT5 dirt texture, unpacked, with the height of water in blue. The other channels stay as the game sees them."""
    info = parse_dds_header(stock)
    if (info["fourcc"], info["width"], info["height"]) != ("DXT5", *heights.shape) or len(stock) != info["expected_size"]:
        raise ValueError(f"Unexpected dirt texture: {info}")
    header = bytearray(stock[:128])
    out, at, size = [], 128, info["width"]
    for _ in range(info["mips"]):
        blocks = max(4, size)
        struct.pack_into("<2I", header, 12, blocks, blocks)
        struct.pack_into("<I", header, 28, 1)
        length = blocks * blocks
        level = np.array(Image.open(BytesIO(bytes(header) + stock[at:at + length])).convert("RGBA"))[:size, :size]
        if level[..., 2].any():
            raise ValueError("The blue channel of the dirt texture is in use")
        level[..., 2] = heights * 255 + .5
        out.append(level.tobytes())
        at += length
        if size > 1:
            size //= 2
            heights = heights.reshape(size, 2, size, 2).mean((1, 3))
    header = bytearray(stock[:128])
    struct.pack_into("<I", header, 8, 0x2100F)  # flags: a pitch instead of a block size
    struct.pack_into("<I", header, 20, info["width"] * 4)
    struct.pack_into("<2I4s5I", header, 76, 32, 0x41, b"\0" * 4, 32, 0xFF, 0xFF00, 0xFF0000, 0xFF000000)
    return bytes(header) + b"".join(out)


def make_wet_textures(client: Path) -> dict[str, bytes]:
    """Package entries (res/...) built from the client's own textures."""
    heights, entries = water_heights(), {}
    for package, members in DIRT_MEMBERS.items():
        with zipfile.ZipFile(client / "res" / "packages" / package) as archive:
            for member in members:
                entries[f"res/{member}"] = add_water(archive.read(member), heights)
    return entries
