import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

from textures.scripts import camo_packer, tank_packer, wot_discovery
from textures.scripts.fast_upscaler import upscale_dxt5nm_fast, upscale_rgb_fast


class TestFastUpscaler(unittest.TestCase):
    def setUp(self):
        self.rgb = np.random.default_rng(42).integers(0, 256, (9, 15, 3), dtype=np.uint8)

    def test_scales_and_local_bounds(self):
        im = Image.fromarray(self.rgb)
        for scale in (2, 4):
            size = (im.width * scale, im.height * scale)
            base = upscale_rgb_fast(im, scale, sharpen=False)
            self.assertEqual(base.tobytes(), im.resize(size, Image.Resampling.LANCZOS).tobytes())
            sharpened = upscale_rgb_fast(im, scale)
            self.assertEqual(sharpened.size, size)
            self.assertNotEqual(base.tobytes(), sharpened.tobytes())
            pixels = np.pad(np.asarray(base), ((1, 1), (1, 1), (0, 0)), mode="edge")
            window = np.lib.stride_tricks.sliding_window_view(pixels, (3, 3), axis=(0, 1))
            self.assertTrue(np.all(np.asarray(sharpened) >= window.min(axis=(-1, -2))))
            self.assertTrue(np.all(np.asarray(sharpened) <= window.max(axis=(-1, -2))))

    def test_wrapped_edges_match_center_of_repeated_pattern(self):
        tiled = Image.fromarray(np.tile(self.rgb, (3, 3, 1)))
        for sharpen in (True, False):
            center = upscale_rgb_fast(tiled, sharpen=sharpen).crop((30, 18, 60, 36))
            wrapped = upscale_rgb_fast(Image.fromarray(self.rgb), wrap=True, sharpen=sharpen)
            np.testing.assert_array_equal(wrapped, center)

    def test_dxt5nm_layout_and_normalization(self):
        src = Image.new("RGBA", (2, 1), (0, 255, 91, 255))
        src.putpixel((1, 0), (255, 255, 44, 255))
        out = np.asarray(upscale_dxt5nm_fast(src, (8, 4)))
        np.testing.assert_array_equal(out[0, :, 0], [0] * 4 + [255] * 4)
        self.assertFalse(out[:, :, 2].any())
        xy = out[:, :, [3, 1]].astype(np.float32) / 127.5 - 1
        np.testing.assert_allclose(np.linalg.norm(xy, axis=2), 1, atol=0.006)

    def test_fixed_models_by_mode(self):
        for mode, expected in {
            "ai": [wot_discovery.DEFAULT_AM_MODEL, wot_discovery.DEFAULT_ANM_MODEL, wot_discovery.DEFAULT_MASK_MODEL],
            "light": [wot_discovery.DEFAULT_AM_MODEL, "lanczos", "lanczos"],
            "fast": ["fast", "lanczos", "lanczos"],
        }.items():
            self.assertEqual([tank_packer.texture_model(k, mode) for k in ("AM", "ANM", "GMM")], expected)
        self.assertEqual(wot_discovery.effective_tank_am_scale({}, {"upscale_mode": "fast"}), 2)
        self.assertEqual(wot_discovery.effective_tank_am_scale({"am_scale": 4}, {"upscale_mode": "fast"}), 4)


class TestMigration(unittest.TestCase):
    def test_legacy_config_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "config.json")
            for mode in ("npu", "npu+cpu", "gpu+npu", "gpu+npu+cpu", "gpu+cpu", "auto-no-npu"):
                path.write_text(json.dumps({"compute_mode": mode, "use_npu": True, "extra": 7,
                                            "paths": {"ov_cache_dir": "old", "cache_dir": "keep"}}))
                cfg = wot_discovery.load_config(path)
                self.assertEqual(cfg["compute_mode"], "cpu" if mode.startswith("npu") else "auto")
                self.assertEqual(cfg["upscale_mode"], "ai")
                self.assertNotIn("use_npu", cfg)
                self.assertNotIn("ov_cache_dir", cfg["paths"])
                self.assertEqual(cfg["paths"]["cache_dir"], "keep")
                wot_discovery.save_config(cfg, path)
                self.assertEqual(wot_discovery.load_config(path), cfg)
                self.assertEqual(cfg["extra"], 7)

    def test_legacy_camo_lookup_preserves_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = Path(tmp, "source_4xLSDIRCompactC3~ab01cd23_16x16.png")
            Image.new("RGBA", (16, 16), (9, 8, 7, 6)).save(old)
            before = old.read_bytes()
            with mock.patch.object(camo_packer, "_extract_pkg_dds_as_rgba", side_effect=AssertionError):
                im = camo_packer.get_camo_rgba("cam.dds", "p.pkg", 16, 16, "CAMO_MASK", tmp, tmp, {},
                                                "", False, tmp, src_textures_dir=None, cache_key="source")
            self.assertEqual(im.getpixel((0, 0)), (9, 8, 7, 6))
            self.assertEqual(old.read_bytes(), before)
            for name in ("other_4xLSDIRCompactC3~onnx-new_16x16.png", "source_other~onnx-new_16x16.png",
                         "source_4xLSDIRCompactC3~onnx-new_32x32.png"):
                self.assertFalse(tank_packer.migrate_legacy_tank_cache(Path(tmp, name)))
