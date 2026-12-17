"""Texture-cache damage scan and quarantine (textures.scripts.cache_integrity)."""

import tempfile
import unittest
from pathlib import Path

from PIL import Image

from textures.scripts import cache_integrity


class CacheIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache = self.root / "cache_upscaled"
        (self.cache / "attachments").mkdir(parents=True)

    def png(self, name, size=(8, 8), folder=None):
        path = (folder or self.cache) / name
        Image.new("RGBA", size, (10, 20, 30, 255)).save(path, format="PNG")
        return path

    def test_scan_finds_each_kind_of_damage_and_leaves_good_files(self):
        good = self.png("aaaa_model_8x8.png")
        attachment = self.png("tex_16x16.png", (16, 16), self.cache / "attachments")
        wrong = self.png("bbbb_model_16x16.png", (8, 8))
        cut = self.png("cccc_model_8x8.png")
        cut.write_bytes(cut.read_bytes()[:-20])
        flipped = self.png("dddd_model_8x8.png")
        raw = bytearray(flipped.read_bytes())
        idat = raw.index(b"IDAT")
        raw[idat + 6] ^= 0xFF
        flipped.write_bytes(bytes(raw))
        empty = self.cache / "eeee_model_8x8.png"
        empty.write_bytes(b"")
        temp = self.cache / ".texture-cache-123.png"
        temp.write_bytes(b"partial")
        att_temp = self.cache / "attachments" / "tex.4242.tmp.png"
        att_temp.write_bytes(b"partial")

        report = cache_integrity.scan([str(self.cache), str(self.cache / "attachments")])
        reasons = {Path(item["path"]).name: item["reason"] for item in report["damaged"]}
        self.assertEqual(report["checked"], 6)
        self.assertEqual(set(reasons), {wrong.name, cut.name, flipped.name, empty.name})
        self.assertIn("name says 16x16", reasons[wrong.name])
        self.assertEqual(reasons[empty.name], "empty file")
        self.assertEqual(sorted(Path(p).name for p in report["temps"]), sorted([temp.name, att_temp.name]))

        result = cache_integrity.quarantine(report, str(self.root / "cache_quarantine"))
        self.assertEqual((result["moved"], result["removed_temps"]), (4, 2))
        self.assertTrue(good.is_file() and attachment.is_file())
        self.assertFalse(any(Path(item["path"]).exists() for item in report["damaged"]))
        self.assertEqual(len(list(Path(result["dest"]).iterdir())), 4)  # set aside, never deleted
        self.assertEqual(cache_integrity.scan([str(self.cache)])["damaged"], [])

    def test_missing_folder_and_clean_cache(self):
        self.png("aaaa_model_8x8.png")
        report = cache_integrity.scan([str(self.cache), str(self.root / "nope"), ""])
        self.assertEqual((report["checked"], report["damaged"], report["temps"]), (1, [], []))
        self.assertEqual(cache_integrity.quarantine(report, str(self.root / "q")),
                         {"moved": 0, "removed_temps": 0, "dest": ""})
        self.assertFalse((self.root / "q").exists())


if __name__ == "__main__":
    unittest.main()
