from itertools import product
from pathlib import Path
import unittest

from PIL import Image


class ComparisonAssets(unittest.TestCase):
    def test_taa_captures_are_opaque(self):
        gallery = Path(__file__).resolve().parents[1] / "unified/gui_static/taa"
        sizes = {"Glacier": (2560, 1440), "Cliff": (2560, 1440), "Swamp": (2560, 1369)}
        for scene, variant in product(sizes, ("Stock", "V7")):
            path = gallery / f"{scene}-{variant}.webp"
            with self.subTest(asset=path.name), Image.open(path) as image:
                self.assertEqual(image.size, sizes[scene])
                if "A" in image.getbands() or "transparency" in image.info:
                    self.assertEqual(image.convert("RGBA").getchannel("A").getextrema(), (255, 255))
