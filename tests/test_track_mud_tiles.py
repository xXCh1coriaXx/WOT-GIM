import struct
import tempfile
import unittest
import zipfile
from pathlib import Path

import numpy as np

from shadows import track_mud_tiles as tiles


def dds(seed: int) -> bytes:
    header = bytearray(128)
    header[:4] = b"DDS "
    struct.pack_into("<IIIIIII", header, 4, 124, 0x1007, tiles.SIZE, tiles.SIZE, tiles.SIZE**2, 0, 11)
    struct.pack_into("<II", header, 76, 32, 4)
    header[84:88] = b"DXT5"
    return bytes(header) + np.random.default_rng(seed).integers(0, 256, tiles.CHAIN_BYTES, np.uint8).tobytes()


class TrackMudTiles(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.client = Path(temp.name)
        (self.client / "res/packages").mkdir(parents=True)
        self.names = sorted({name for colour, height, _ in tiles.TILES for name in (colour, height)})
        self.files = {name: dds(i) for i, name in enumerate(self.names)}

    def pack(self, package, names):
        with zipfile.ZipFile(self.client / "res/packages" / package, "w") as z:
            for name in names:
                z.writestr(f"{tiles.TILE_FOLDER}{name}_AM.dds", self.files[name])

    def test_splices_the_games_blocks_from_any_package(self):
        self.pack("shared_content-part1.pkg", self.names[:4])
        self.pack("01_karelia.pkg", self.names[4:])
        data = tiles.make_tiles(self.client)
        self.assertEqual(len(data), tiles.FILE_BYTES)
        self.assertEqual(struct.unpack_from("<4I", data), (tiles.MAGIC, tiles.VERSION, 5, tiles.TILE_BYTES))
        for i, (colour, height, _) in enumerate(tiles.TILES):
            at = 16 + 32 * len(tiles.TILES) + i * tiles.TILE_BYTES + tiles.HEIGHT_SIZE**2
            block = data[at:at + 16]
            self.assertEqual(block, self.files[height][128:136] + self.files[colour][136:144])
        installed = self.client / "tiles.bin"
        installed.write_bytes(data)
        self.assertTrue(tiles.tiles_valid(installed))
        installed.write_bytes(data[:-1])
        self.assertFalse(tiles.tiles_valid(installed))
        self.assertFalse(tiles.tiles_valid(self.client / "missing.bin"))

    def test_missing_or_changed_textures_are_named(self):
        self.pack("shared_content-part1.pkg", self.names[1:])
        with self.assertRaisesRegex(ValueError, self.names[0]):
            tiles.make_tiles(self.client)
        self.files[self.names[0]] = b"DDS " + bytes(200)
        self.pack("shared_content-part1.pkg", self.names)
        with self.assertRaisesRegex(ValueError, "Unexpected ground texture format"):
            tiles.make_tiles(self.client)


if __name__ == "__main__":
    unittest.main()
