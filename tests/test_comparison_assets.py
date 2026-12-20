from pathlib import Path
import unittest

from PIL import Image


class ComparisonAssets(unittest.TestCase):
    def test_taa_captures_are_opaque(self):
        gallery = Path(__file__).resolve().parents[1] / "unified/gui_static/taa"
        for scene in ("Steppes", "Formation", "Ruins", "Cliff"):
            for variant in ("Stock", "V3-7", "V4-7", "V4A-7"):
                path = gallery / f"{scene}-{variant}.webp"
                with self.subTest(asset=path.name), Image.open(path) as image:
                    self.assertEqual(image.size, (2560, 1369))
                    if "A" in image.getbands() or "transparency" in image.info:
                        self.assertEqual(image.convert("RGBA").getchannel("A").getextrema(), (255, 255))
