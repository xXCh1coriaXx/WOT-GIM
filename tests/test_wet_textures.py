"""The water map of the wet tanks: tiles, spreads its heights evenly and leaves the dirt as it was."""

from io import BytesIO
from pathlib import Path
import sys
import unittest

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from shadows import wet_textures as wet  # noqa: E402
from textures.scripts.wot_common import build_dds_header  # noqa: E402


def dirt(size: int, blue: int = 0) -> bytes:
    """A DXT5 texture with all mips."""
    out, mips = b"", size.bit_length()
    for level in range(mips):
        picture = BytesIO()
        Image.new("RGBA", (max(4, size >> level),) * 2, (120, 140, blue, 90)).save(picture, "DDS", pixel_format="DXT5")
        out += picture.getvalue()[128:]
    return build_dds_header(size, size, mips, "DXT5") + out


class WetTexturesTest(unittest.TestCase):
    def test_heights_tile_and_cover_even_areas(self):
        heights = wet.water_heights(256)
        self.assertEqual(np.histogram(heights, 16, (0, 1))[0].tolist(), [256 * 256 // 16] * 16)
        for axis in (0, 1):
            first, last = heights.take(0, axis), heights.take(-1, axis)
            self.assertLessEqual(np.abs(first - last).max(), np.abs(np.diff(heights, axis=axis)).max())

    def test_only_blue_changes(self):
        heights = wet.water_heights(64)
        out = wet.add_water(dirt(64), heights)
        self.assertEqual(len(out), 128 + sum(4 * (64 >> level) ** 2 for level in range(7)))
        pixels = np.frombuffer(out[128:], "u1").reshape(-1, 4)
        self.assertEqual(len(np.unique(pixels[:, [0, 1, 3]], axis=0)), 1)
        np.testing.assert_array_equal(pixels[:64 * 64, 2].reshape(64, 64), (heights * 255 + .5).astype("u1"))
        self.assertAlmostEqual(int(pixels[-1, 2]), 127, delta=1)  # the smallest mip: the mean

    def test_an_unknown_texture_is_refused(self):
        heights = wet.water_heights(64)
        for bad in (dirt(64, blue=90), dirt(32), dirt(64)[:-16]):
            with self.assertRaises(ValueError):
                wet.add_water(bad, heights)
