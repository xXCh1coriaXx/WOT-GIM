"""Sharper shore foam for the water surface shader: the new mip, the untouched stock mips, and the core package."""

from io import BytesIO
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image, ImageChops, ImageStat

from shadows import foam_textures as foam
from textures.scripts.wot_common import build_dds_header, parse_dds_header
from unified.core import recipe

SIZE = 64


def stock_foam(fourcc="DXT5"):
    """A tiling pattern in alpha with every mip of a real foam texture's layout."""
    levels = []
    for level in range(7):
        side = SIZE >> level
        im = Image.new("RGBA", (side, side))
        im.putdata([(200, 210, 220, 255 if ((x << level) // 8 + (y << level) // 8) % 2 else 20)
                    for y in range(side) for x in range(side)])
        out = BytesIO()
        im.save(out, "DDS", pixel_format="DXT5")
        levels.append(out.getvalue()[128:])
    return build_dds_header(SIZE, SIZE, 7, fourcc) + b"".join(levels) + b"\0" * 48  # the game's files end in padding


class FoamTextureTests(unittest.TestCase):
    def test_adds_one_sharper_mip_and_keeps_the_stock_ones(self):
        stock = stock_foam()
        new = foam.sharpen_foam(stock)
        info = parse_dds_header(new)
        self.assertEqual((info["width"], info["height"], info["mips"], info["fourcc"]), (2 * SIZE, 2 * SIZE, 8, "DXT5"))
        self.assertEqual(info["actual_size"], info["expected_size"])
        self.assertEqual(new[128 + 4 * SIZE * SIZE:], stock[128:-48])
        big = Image.open(BytesIO(new)).convert("RGBA").split()[3]
        small = Image.open(BytesIO(stock)).convert("RGBA").split()[3]
        self.assertAlmostEqual(ImageStat.Stat(big).mean[0], ImageStat.Stat(small).mean[0], delta=5)
        # Tiling: the pattern shifted by half its size is still smooth where the edges now meet.
        shifted = ImageChops.offset(small.resize(big.size, Image.Resampling.BICUBIC), SIZE, SIZE)
        gap = ImageChops.difference(ImageChops.offset(big, SIZE, SIZE), shifted)
        middle = gap.crop((SIZE - 4, 0, SIZE + 4, 2 * SIZE))
        self.assertLess(ImageStat.Stat(middle).mean[0], ImageStat.Stat(gap).mean[0] * 1.5 + 1)

    def test_alpha_blocks_keep_a_smooth_ramp(self):
        ramp = np.add.outer(np.arange(SIZE) * 3, np.arange(SIZE)).astype(np.uint8)
        blocks = np.zeros((SIZE * SIZE // 16, 2), "<u8")
        blocks[:, 0] = foam._alpha_blocks(ramp)
        shown = Image.open(BytesIO(build_dds_header(SIZE, SIZE, 1, "DXT5") + blocks.tobytes())).convert("RGBA").split()[3]
        self.assertLessEqual(np.abs(np.asarray(shown, int) - ramp).max(), 1)

    def test_refuses_an_unknown_layout(self):
        for bad in (stock_foam("DXT1"), stock_foam()[:-200], b"DDS "):
            with self.assertRaises(ValueError):
                foam.sharpen_foam(bad)

    def test_the_core_signature_follows_the_foam_sources_only_when_switched_on(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(recipe, "client_matches_manifest", return_value=True):
            packages = Path(tmp) / "res" / "packages"
            packages.mkdir(parents=True)

            def write(data):
                for package, members in foam.FOAM_MEMBERS.items():
                    with zipfile.ZipFile(packages / package, "w") as archive:
                        for member in members:
                            archive.writestr(member, data)
                recipe._core_source_fingerprint.cache_clear()

            def signature(on, reflections=True):
                shadows = {"universal_atlas": True, "screen_space_reflections": reflections, "ssr_water_shader": on}
                return recipe._core_config_signature(tmp, json.loads(json.dumps({"shadows": shadows, "tanks": []})))

            write(b"one")
            on, off = signature(True), signature(False)
            self.assertNotEqual(on, off)
            self.assertEqual(signature(True, reflections=False), off)
            write(b"two")
            self.assertNotEqual(signature(True), on)
            self.assertEqual(signature(False), off)


if __name__ == "__main__":
    unittest.main()
