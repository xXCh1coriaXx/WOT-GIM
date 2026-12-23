import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image

from textures.scripts import attachment_textures as assets
from textures.scripts import tank_packer
from textures.scripts.dds_pipeline import TextureProgress
from textures.scripts.wot_common import build_dds_header, calc_dxt_mip_size


class OverhaulTests(unittest.TestCase):
    def test_normal_clamp_matches_float32_for_every_xy_pair(self):
        import numpy as np
        from textures.scripts.dds_pipeline import _normalize_dxt5nm

        x, y = np.indices((256, 256), dtype=np.uint8)
        source = np.stack((x ^ y, y, x, x), axis=2)
        actual = np.asarray(_normalize_dxt5nm(Image.fromarray(source)))
        xf = x.astype(np.float32) / 255.0 * 2.0 - 1.0
        yf = y.astype(np.float32) / 255.0 * 2.0 - 1.0
        length_sq = xf * xf + yf * yf
        mask = length_sq > 1
        scale = 1.0 / np.sqrt(length_sq[mask])
        for channel, values in ((3, xf), (1, yf)):
            values[mask] *= scale
            expected = np.clip(np.round((values + 1.0) * 127.5), 0, 255).astype(np.uint8)
            np.testing.assert_array_equal(actual[:, :, channel], expected)
        np.testing.assert_array_equal(actual[:, :, 0], x ^ y)
        self.assertFalse(actual[:, :, 2].any())

    def test_bad_cache_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "image.png"
            for mode, size in (("RGB", (4, 4)), ("RGBA", (8, 8))):
                Image.new(mode, size).save(path)
                with self.assertRaises(OSError):
                    tank_packer._load_cache_png(path, (4, 4))
            path.write_bytes(b"partial")
            with self.assertRaises(OSError):
                tank_packer._load_cache_png(path, (4, 4))

    def test_model_replacement_changes_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = Path(tmp) / "normal.onnx"
            def key():
                return assets._cached_png(tmp, "hull", "digest", "normal", dict(width=16, height=16), 2)[0]
            with patch.object(tank_packer.dml_upscaler, "model_path", return_value=str(model)):
                model.write_bytes(b"first")
                before = key()
                model.write_bytes(b"second")
                self.assertNotEqual(before, key())

    def test_normal_mips_and_warm_decode(self):
        with tempfile.TemporaryDirectory() as tmp:
            for suffix in ("ANM", "NM"):
                entry = f"object_{suffix}.dds"
                levels = []
                def encode(image, fmt, count, *args, levels=levels, **kwargs):
                    self.assertEqual(count, "1")
                    self.assertTrue(kwargs["uniform"])
                    levels.append((image.size, image.getpixel((0, 0))[2]))
                    return bytes(calc_dxt_mip_size(*image.size, fmt))

                with ZipFile(Path(tmp) / "a.pkg", "w") as archive:
                    archive.writestr(entry, build_dds_header(8, 8, 1, "DXT5") + bytes(64))
                source = Image.new("RGBA", (8, 8), (255, 128, 57, 128))
                with ZipFile(Path(tmp) / "a.pkg") as archive, patch.object(
                    assets, "_decode_dds_as_rgba", return_value=source
                ) as decode, patch.object(assets, "_texconv_encode", side_effect=encode):
                    for warm in (False, True):
                        result = assets.upscaled_companion(
                            {"pkg": archive}, "pkg", entry, tmp, "test", scale=4,
                            cache_dir=tmp, upscale_mode="fast")
                        self.assertEqual(result[-1]["cache_hit"], warm)
                    self.assertEqual(decode.call_count, 1 if suffix == "ANM" else 2)
                    blue = 57 if suffix == "NM" else 0
                    self.assertEqual(levels, [((32, 32), blue), ((16, 16), blue)] * 2)

    def test_camo_mask_channels_and_corrupt_cache_recovery(self):
        from textures.scripts import camo_packer
        source = Image.new("RGBA", (8, 8), (9, 17, 38, 0))
        source.putpixel((0, 0), (9, 17, 38, 255))
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            camo_packer, "_extract_pkg_dds_as_rgba", return_value=source
        ) as extract:
            def build():
                return camo_packer.get_camo_rgba(
                    "mask.dds", "test.pkg", 16, 16, "CAMO_MASK", tmp, tmp, {}, "", False, tmp,
                    src_textures_dir=None, upscale_mode="fast")
            first = build()
            self.assertEqual(first.getextrema()[:3], ((9, 9), (17, 17), (38, 38)))
            self.assertEqual(first.tobytes(), build().tobytes())
            self.assertEqual(extract.call_count, 1)
            next(Path(tmp).glob("*.png")).write_bytes(b"partial")
            self.assertEqual(first.tobytes(), build().tobytes())
            self.assertEqual(extract.call_count, 2)

    def test_progress(self):
        stats = TextureProgress(4)
        for i in range(1, 5):
            event = stats.completed(i, "hull", i % 2 == 0)
            self.assertEqual(event["cache_hits"], i // 2)
            self.assertEqual(event["eta_s"] is not None, i == 3)
