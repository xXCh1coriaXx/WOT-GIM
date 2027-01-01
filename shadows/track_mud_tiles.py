"""Ground textures for the 3D track mud (proxy/track_mud.cpp), made at Apply from the player's own game files.

One file next to the proxy holds seven tiles: mud, dry soil, snow and sand, then the soil on snow maps, grass and stones. Each has the
game's own compressed colour of one terrain tile and the height of another, spliced block by block without recompressing.
"""

from functools import lru_cache
from io import BytesIO
from pathlib import Path
import struct
import zipfile

import numpy as np
from PIL import Image

TILE_FOLDER = "maps/landscape/00_AllTerrain3_tiles/"
# (colour tile, height tile, -1 where bright heights mark cracks), in the order of track_mud::Material, then as in LayerOf in track_mud.cpp.
TILES: tuple[tuple[str, str, int], ...] = (
    ("Soil_Dirt_Pebbles_01", "Mud_Soil_02", 1),
    ("ClayDryCracked_02_00353", "Ground_cracks_01", -1),
    ("Snow_Step_01", "SnowBigClods_01_00316", 1),
    ("SandDesert_03_00344", "Soil_Damaged_Big_01", 1),
    ("Soil_Dirt_Pebbles_01", "Soil_Damaged_Big_10", 1),
    ("Grass_Lawn_Green_22", "Grass_Lawn_Green_22", 1),
    ("PBS_River_Rock_01", "PBS_River_Rock_01", 1),
)
MAGIC, VERSION = 0x54544757, 2
SIZE, HEIGHT_SIZE = 1024, 256
CHAIN_BYTES = 1398128  # BC3, 11 mips
TILE_BYTES = HEIGHT_SIZE**2 + CHAIN_BYTES
FILE_BYTES = 16 + 32 * len(TILES) + TILE_BYTES * len(TILES)


def _packages(client: Path) -> list[Path]:
    folder = client / "res/packages"
    shared = sorted(folder.glob("shared_content*.pkg"))
    return shared + sorted(set(folder.glob("*.pkg")) - set(shared))


def _read_tiles(client: Path) -> dict[str, bytes]:
    wanted = {name for colour, height, _ in TILES for name in (colour, height)}
    found: dict[str, bytes] = {}
    for path in _packages(client):
        with zipfile.ZipFile(path) as package:
            members = set(package.namelist())
            for name in sorted(wanted - found.keys()):
                member = f"{TILE_FOLDER}{name}_AM.dds"
                if member in members:
                    found[name] = package.read(member)
        if found.keys() == wanted:
            break
    if missing := wanted - found.keys():
        raise ValueError(f"This game version lacks ground textures for 3D mud and snow on tracks, turn that option off: {', '.join(sorted(missing))}")
    return found


def _chain(name: str, dds: bytes) -> np.ndarray:
    size = struct.unpack_from("<II", dds, 12)
    if dds[:4] != b"DDS " or size != (SIZE, SIZE) or dds[84:88] != b"DXT5" or len(dds) != 128 + CHAIN_BYTES:
        raise ValueError(f"3D mud and snow on tracks cannot read this game version's ground textures, turn that option off: {name}")
    return np.frombuffer(dds, np.uint8, offset=128).reshape(-1, 16)


def _tile(files: dict[str, bytes], colour: str, height: str, sign: int) -> tuple[bytes, bytes]:
    blocks = _chain(colour, files[colour]).copy()
    blocks[:, :8] = _chain(height, files[height])[:, :8]  # BC3: alpha half, colour half
    mean = np.asarray(Image.open(BytesIO(files[colour])).convert("RGB"), np.float64).mean((0, 1)) / 255
    raw = np.asarray(Image.open(BytesIO(files[height])).convert("RGBA"))[..., 3].astype(np.float64)
    scale = sign * 42 / raw.std()
    bias = 0.5 - scale * raw.mean() / 255
    # The mesh builder's copy: a quarter of the size, zero mean, unit deviation, in 1/32.
    step = SIZE // HEIGHT_SIZE
    low = np.clip(raw / 255 * scale + bias, 0, 1).reshape(HEIGHT_SIZE, step, HEIGHT_SIZE, step).mean((1, 3))
    heights = np.clip(np.rint((low - low.mean()) / low.std() * 32), -127, 127).astype(np.int8)
    return struct.pack("<8f", scale, bias, *mean, 0, 0, 0), heights.tobytes() + blocks.tobytes()


@lru_cache(maxsize=1)
def _build(client: Path, _packages_seen: tuple[tuple[str, int, int], ...]) -> bytes:
    files = _read_tiles(client)
    tiles = [_tile(files, *tile) for tile in TILES]
    data = b"".join((file_header(),
                     *(header for header, _ in tiles), *(body for _, body in tiles)))
    if len(data) != FILE_BYTES:
        raise ValueError("3D track mud textures have the wrong size")
    return data


def make_tiles(client: Path) -> bytes:
    """Contents of win64/eu_shadow_track_mud.bin."""
    client = client.resolve()
    return _build(client, tuple((path.name, stat.st_size, stat.st_mtime_ns)
                                for path in _packages(client) for stat in (path.stat(),)))


def file_header() -> bytes:
    return struct.pack("<4I", MAGIC, VERSION, len(TILES), TILE_BYTES)


def tiles_valid(path: Path) -> bool:
    """Whether the installed file is complete and of this version."""
    try:
        with path.open("rb") as handle:
            return handle.read(16) == file_header() and path.stat().st_size == FILE_BYTES
    except OSError:
        return False
