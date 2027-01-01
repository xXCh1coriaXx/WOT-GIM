import re
import unittest
from pathlib import Path

from PIL import Image

STATIC = Path(__file__).resolve().parents[1] / "unified/gui_static"


class ComparisonAssets(unittest.TestCase):
    def test_galleries_match_their_files(self):
        source = (STATIC / "comparison.js").read_text(encoding="utf-8")
        table = source.split("const GALLERIES = {", 1)[1].split("\n};", 1)[0]
        galleries = re.findall(r"^  (\w+): \{(.*?)^  \},", table, re.S | re.M)
        self.assertEqual({name for name, _ in galleries}, {"shadows", "ssr", "taa", "wet", "wakes", "mud", "blur"})
        for name, body in galleries:
            variants = re.search(r'files: \["(\w+)", "(\w+)"\]', body).groups()
            scenes = re.findall(r'file: "(\w+)"', body)
            expected = {f"{scene}-{variant}.webp" for scene in scenes for variant in variants}
            self.assertEqual({p.name for p in (STATIC / name).iterdir()}, expected)
            for scene in scenes:
                with self.subTest(gallery=name, scene=scene):
                    images = [Image.open(STATIC / name / f"{scene}-{v}.webp") for v in variants]
                    self.assertEqual(images[0].size, images[1].size)
                    for image in images:
                        with image:
                            if "A" in image.getbands():
                                self.assertEqual(image.getchannel("A").getextrema(), (255, 255))
