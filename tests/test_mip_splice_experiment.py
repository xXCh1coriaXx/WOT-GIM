import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "textures" / "scripts"))
import mip_splice_experiment as x  # noqa: E402
from wot_common import build_dds_header, calc_dxt_mip_size, write_wotmod_stored  # noqa: E402


def sd_chain(w, h, fourcc):
    """SD payload (levels 1..end) where every byte says its level, so splices are easy to see."""
    levels = max(w, h).bit_length()
    return b"".join(bytes([lv]) * calc_dxt_mip_size(*x.level_dims(w, h, lv), fourcc) for lv in range(1, levels))


class ChainLayoutTests(unittest.TestCase):
    def test_native_level_comes_from_sizes(self):
        self.assertEqual(x.native_level(8192, 8192, 2048, 2048), 2)   # 4x colour
        self.assertEqual(x.native_level(4096, 2048, 2048, 1024), 1)   # 2x normals
        self.assertEqual(x.native_level(4096, 8192, 1024, 2048), 2)
        with self.assertRaises(ValueError):
            x.native_level(4096, 4096, 1024, 2048)
        with self.assertRaises(ValueError):
            x.native_level(1024, 1024, 1024, 1024)  # mip 0 lives in the _hd file

    def test_splice_replaces_only_the_native_level_and_keeps_the_stock_tail(self):
        w, h, fourcc = 16, 16, "DXT1"
        sd = sd_chain(w, h, fourcc)
        original = build_dds_header(4, 4, 1, fourcc) + b"\xee" * 8
        out, why = x.splice_native_level(sd, w, h, fourcc, 2, 2, original)
        self.assertEqual(why, "")
        start, end = x.sd_level_span(w, h, fourcc, 2)
        self.assertEqual((start, end), (32, 40))
        self.assertEqual(len(out), len(sd))
        self.assertEqual(out[:start] + out[end:], sd[:start] + sd[end:])  # badged/upscaled levels and SD tail untouched
        self.assertEqual(out[start:end], b"\xee" * 8)

    def test_incompatible_originals_keep_the_current_path(self):
        w, h = 16, 16
        sd = sd_chain(w, h, "DXT1")
        good = build_dds_header(4, 4, 1, "DXT1") + b"\0" * 8
        cases = {
            "other format": build_dds_header(4, 4, 1, "DXT5") + b"\0" * 16,
            "other size": build_dds_header(8, 4, 1, "DXT1") + b"\0" * 16,
            "truncated": good[:-1],
            "extra mips": build_dds_header(4, 4, 3, "DXT1") + b"\0" * 24,
            "bad header": b"nope" + good[4:],
        }
        for label, original in cases.items():
            with self.subTest(label):
                self.assertIsNone(x.splice_native_level(sd, w, h, "DXT1", 2, 2, original)[0])
        # Level 2 inside the stock tail (A encoded only level 1) must never be replaced.
        self.assertIsNone(x.splice_native_level(sd, w, h, "DXT1", 2, 1, good)[0])
        with self.assertRaises(ValueError):
            x.sd_level_span(w, h, "DXT1", 0)


def bc1_block(c0, c1, indices):
    bits = sum(i << (2 * n) for n, i in enumerate(indices))
    return c0.to_bytes(2, "little") + c1.to_bytes(2, "little") + bits.to_bytes(4, "little")


def bc3_alpha(a0, a1, indices):
    bits = sum(i << (3 * n) for n, i in enumerate(indices))
    return bytes([a0, a1]) + bits.to_bytes(6, "little")


class DecodeTests(unittest.TestCase):
    def test_bc1_four_and_three_colour_blocks_and_block_order(self):
        red, blue = 0xF800, 0x001F
        four = bc1_block(red, blue, [0, 1, 2, 3] * 4)
        three = bc1_block(blue, red, [0, 1, 2, 3] * 4)  # c0 <= c1: index 3 is transparent black
        img = x.decode_bc(four + three, 8, 4, "DXT1")
        self.assertEqual(img.shape, (4, 8, 4))
        np.testing.assert_array_equal(img[0, :4], [[255, 0, 0, 255], [0, 0, 255, 255],
                                                   [170, 0, 85, 255], [85, 0, 170, 255]])
        np.testing.assert_array_equal(img[0, 4:], [[0, 0, 255, 255], [255, 0, 0, 255],
                                                   [127, 0, 127, 255], [0, 0, 0, 0]])

    def test_bc3_alpha_modes_and_colour_always_four(self):
        colour = bc1_block(0x001F, 0xF800, [3] * 16)  # c0 < c1 would be black in BC1, not in BC3
        eight = bc3_alpha(255, 0, [0, 1, 2, 7] + [0] * 12)
        six = bc3_alpha(0, 255, [2, 5, 6, 7] + [0] * 12)
        img = x.decode_bc(eight + colour + six + colour, 8, 4, "DXT5")
        self.assertEqual(list(img[0, :4, 3]), [255, 0, 219, 36])
        self.assertEqual(list(img[0, 4:, 3]), [51, 204, 0, 255])
        np.testing.assert_array_equal(img[0, 0, :3], [170, 0, 85])

    def test_small_levels_are_cropped(self):
        self.assertEqual(x.decode_bc(bc1_block(0, 0, [0] * 16), 2, 1, "DXT1").shape, (1, 2, 4))


class MetricTests(unittest.TestCase):
    def test_consistent_pyramid_has_no_seam(self):
        rng = np.random.default_rng(1)
        upper = rng.integers(0, 256, (8, 8, 4)).astype(np.uint8)
        lower = np.round(x.box_down(upper.astype(np.float64))).astype(np.uint8)
        seam = x.colour_seam(upper, lower)
        self.assertLess(seam["mae"], 0.5)
        self.assertLess(seam["mean_shift"], 0.5)
        self.assertLess(x.stock_downsample_convention(upper, lower)["gamma_mae"], 0.5)

    def test_flat_normals_and_mask_are_measured_from_dxt5nm_channels(self):
        flat = np.zeros((8, 8, 4), np.uint8)
        flat[..., 0], flat[..., 1], flat[..., 3] = 200, 128, 128  # mask in red, Y in green, X in alpha
        lower = flat[:4, :4].copy()
        seam = x.normal_seam(flat, lower)
        self.assertLess(seam["angle_p99"], 0.5)
        self.assertEqual(seam["mask_mae"], 0.0)
        tilted = lower.copy()
        tilted[..., 3] = 255  # X = +1: a 90 degree turn
        self.assertGreater(x.normal_seam(flat, tilted)["angle_mean"], 80)
        tilted[..., 0] = 0
        self.assertEqual(x.normal_seam(flat, tilted)["mask_mae"], 200.0)


class CorrectedMetricTests(unittest.TestCase):
    def test_parallel_non_unit_normals_are_flat(self):
        field = np.zeros((6, 6, 3))
        field[..., 2] = 0.5  # box-averaged normals come out shorter than 1
        self.assertAlmostEqual(x.bumpiness(field), 0.0, places=6)
        self.assertAlmostEqual(float(x._angles(field, field * 3).max()), 0.0, places=6)

    def test_mask_change_counts_texels_and_largest_step(self):
        a = np.zeros((4, 4, 4), np.uint8)
        c = a.copy()
        c[0, 0, 0], c[1, 2, 0], c[3, 3, 1] = 80, 3, 99  # green isn't the mask
        self.assertEqual(x.mask_change(a, c), {"texels": 16, "differ": 2, "max_delta": 80})


class ReadOnlyInputTests(unittest.TestCase):
    def test_missing_or_incomplete_config_is_refused_and_never_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            with self.assertRaises(FileNotFoundError):
                x.read_config(path)
            self.assertFalse(os.path.exists(path))
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"tanks": []}, f)
            with self.assertRaises(ValueError):
                x.read_config(path)

    def test_cached_upscale_is_read_only_when_present_and_the_right_size(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cache.png")
            self.assertIsNone(x.read_cached_upscale(None, (8, 8))[0])
            self.assertIsNone(x.read_cached_upscale(path, (8, 8))[0])
            Image.new("RGB", (8, 4)).save(path)
            image, why = x.read_cached_upscale(path, (8, 8))
            self.assertIsNone(image)
            self.assertIn("8x4", why)
            image, why = x.read_cached_upscale(path, (8, 4))
            self.assertEqual((image.mode, image.size, why), ("RGBA", (8, 4), ""))


def dxt5_block(alpha: bytes, red565: int) -> bytes:
    return alpha + bc1_block(red565, 0, [0] * 16)


class ControlledPackageTests(unittest.TestCase):
    """8x8 normal maps (SD 4x4 chain, native mip 1 = the first SD level) in a fake complete package."""

    META = b"<root><id>local.tank4k.t</id><description>x [recipe:abc]</description></root>"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.base_dir = "res/vehicles/british/GB_T/"
        hd = build_dds_header(8, 8, 1, "DXT5") + b"\x11" * 64
        tail = b"\x22" * 32
        self.a_sd = {name: build_dds_header(4, 4, 3, "DXT5") + dxt5_block(b"\x01" * 8, 0xF800) + tail
                     for name in ("same_ANM", "mask_ANM", "stale_ANM", "wide_ANM", "unsampled_ANM")}
        self.files = {"meta.xml": self.META}
        for name, sd in self.a_sd.items():
            self.files[self.base_dir + name + "_hd.dds"], self.files[self.base_dir + name + ".dds"] = hd, sd
        self.files[self.base_dir + "hull_AM_hd.dds"] = build_dds_header(8, 8, 1, "DXT1") + b"\x33" * 32
        self.files[self.base_dir + "hull_AM.dds"] = build_dds_header(4, 4, 3, "DXT1") + b"\x44" * 24
        self.baseline = os.path.join(self.root, "tank.wotmod")
        write_wotmod_stored(self.baseline, list(self.files.items()))
        self.samples = os.path.join(self.root, "samples")
        rows = {}
        for name in ("same_ANM", "mask_ANM", "stale_ANM", "wide_ANM"):
            a_sd = self.a_sd[name] if name != "stale_ANM" else self.a_sd[name][:-1] + b"\x00"
            b_sd = bytearray(a_sd)
            b_sd[128:136] = b"\x09" * 8  # new normals (alpha block) at mip 1
            if name == "mask_ANM":
                b_sd[136:144] = dxt5_block(b"", 0x0000)  # a different red
            if name == "wide_ANM":
                b_sd[-1] ^= 1  # touches a lower level too
            for variant, sd in (("A", a_sd), ("B", bytes(b_sd))):
                os.makedirs(os.path.join(self.samples, variant), exist_ok=True)
                with open(os.path.join(self.samples, variant, name + "_hd.dds"), "wb") as f:
                    f.write(hd)
                with open(os.path.join(self.samples, variant, name + ".dds"), "wb") as f:
                    f.write(sd)
            rows[name] = {"kind": "ANM", "native_level": 1, "source": "4x4"}
        rows["hull_AM"] = {"kind": "AM", "native_level": 2}
        with open(os.path.join(self.samples, "report.json"), "w", encoding="utf-8") as f:
            json.dump({"textures": rows}, f)

    def test_only_mask_safe_sampled_normals_change_and_everything_is_verified(self):
        out = os.path.join(self.root, "out")
        manifest = x.build_controlled(self.baseline, (self.samples,), out)
        same = self.base_dir + "same_ANM.dds"
        self.assertEqual(list(manifest["changed"]), [same])
        skipped = manifest["skipped"]
        self.assertIn("cutout mask (red) differs in 16 of 16 texels", skipped[self.base_dir + "mask_ANM.dds"])
        self.assertIn("stale", skipped[self.base_dir + "stale_ANM.dds"])
        self.assertIn("more than the native level", skipped[self.base_dir + "wide_ANM.dds"])
        self.assertIn("not sampled", skipped[self.base_dir + "unsampled_ANM.dds"])
        self.assertIn("colour map", skipped[self.base_dir + "hull_AM.dds"])
        with open(os.path.join(out, "A", "tank.wotmod"), "rb") as f, open(self.baseline, "rb") as g:
            self.assertEqual(f.read(), g.read())
        with zipfile.ZipFile(os.path.join(out, "B", "tank.wotmod")) as archive:
            self.assertEqual(archive.namelist(), list(self.files))
            meta = archive.read("meta.xml").decode()
            self.assertIn("<id>local.tank4k.t</id>", meta)
            self.assertNotIn("[recipe:abc]", meta)  # the app's recipe check can't mistake it for a production build
            self.assertEqual(archive.read(same)[128:136], b"\x09" * 8)
            for name, data in self.files.items():
                if name not in (same, "meta.xml"):
                    self.assertEqual(archive.read(name), data, name)
        self.assertEqual(manifest["verified"]["changed"], ["meta.xml", same])

    def test_controlled_requires_native_mip_one_and_matching_source(self):
        report = Path(self.samples, "report.json")
        original = report.read_text()
        for field, value in (("native_level", 2), ("native_level", True), ("source", "2x2")):
            data = json.loads(original)
            data["textures"]["same_ANM"][field] = value
            report.write_text(json.dumps(data))
            with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, "native mip 1"):
                x.build_controlled(self.baseline, (self.samples,), self.root)

    def test_verification_refuses_changes_outside_the_selected_level(self):
        out = os.path.join(self.root, "out")
        x.build_controlled(self.baseline, (self.samples,), out)
        path_a, path_b = os.path.join(out, "A", "tank.wotmod"), os.path.join(out, "B", "tank.wotmod")
        with self.assertRaisesRegex(ValueError, "wasn't selected"):
            x.verify_controlled(self.baseline, path_a, path_b, {})
        with self.assertRaisesRegex(ValueError, "invalid mip 1 span"):
            x.verify_controlled(self.baseline, path_a, path_b, {self.base_dir + "same_ANM.dds": (128, 160)})
        with open(path_a, "ab") as f:
            f.write(b"\0")
        with self.assertRaisesRegex(ValueError, "exact copy"):
            x.verify_controlled(self.baseline, path_a, path_b, {self.base_dir + "same_ANM.dds": (128, 144)})

    def test_broken_pairs_are_refused(self):
        with self.assertRaisesRegex(ValueError, "no HD partner"):
            x.check_pairs({"a.dds": b""})
        with self.assertRaisesRegex(ValueError, "valid HD/SD pair"):
            x.check_pairs({"a_hd.dds": build_dds_header(8, 8, 1, "DXT5") + b"\0" * 64,
                           "a.dds": build_dds_header(4, 4, 2, "DXT5") + b"\0" * 32})
        with self.assertRaisesRegex(ValueError, "no SD partner"):
            x.check_pairs({"a_hd.dds": b""})


class ArchiveTests(unittest.TestCase):
    def test_archive_check_wants_stored_entries_and_whole_chains(self):
        with tempfile.TemporaryDirectory() as tmp:
            hd = build_dds_header(8, 8, 1, "DXT1") + b"\0" * 32
            sd = build_dds_header(4, 4, 3, "DXT1") + b"\0" * 24
            good = os.path.join(tmp, "good.wotmod")
            write_wotmod_stored(good, {"res/a_hd.dds": hd, "res/a.dds": sd}, meta={"id": "t"})
            self.assertTrue(x.archive_valid(good))
            short = os.path.join(tmp, "short.wotmod")
            write_wotmod_stored(short, {"res/a_hd.dds": hd, "res/a.dds": sd[:-8]})
            self.assertFalse(x.archive_valid(short))
            packed = os.path.join(tmp, "packed.wotmod")
            with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("res/a_hd.dds", hd)
            self.assertFalse(x.archive_valid(packed))


if __name__ == "__main__":
    unittest.main()
