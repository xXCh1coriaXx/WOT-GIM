import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]

from textures.scripts import build_mod  # noqa: E402
from unified import unified_core as core  # noqa: E402
from unified import web_gui  # noqa: E402
from textures.scripts import wot_common  # noqa: E402


from textures.scripts import upscale_runner as texture_upscale_runner  # noqa: E402

class TestCoreTdlAndNormalPreviews(unittest.TestCase):
    def test_core_tdl_patches_vegetation_and_bam_lodmode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "game"
            pkgs = game / "res" / "packages"
            pkgs.mkdir(parents=True)
            (game / "res" / "engine_config.xml").write_bytes(wot_common.encode_packed_xml(wot_common.BWNode("root", wot_common.TYPE_SECTION)))
            (game / "res" / "streaming_config.xml").write_bytes(wot_common.encode_packed_xml(wot_common.BWNode("root", wot_common.TYPE_SECTION)))

            tdl = wot_common.BWNode("root", wot_common.TYPE_SECTION)
            vdir = wot_common.BWNode("directory", wot_common.TYPE_SECTION)
            vdir.children.append(wot_common.BWNode("path", wot_common.TYPE_STRING, "vehicles"))
            cdir = wot_common.BWNode("directory", wot_common.TYPE_SECTION)
            cdir.children.append(wot_common.BWNode("path", wot_common.TYPE_STRING, "content"))
            c_rule = wot_common.BWNode("rule", wot_common.TYPE_SECTION)
            c_rule.children.append(wot_common.BWNode("pattern", wot_common.TYPE_STRING, r".*_BAM\.dds"))
            c_rule.children.append(wot_common.BWNode("lodMode", wot_common.TYPE_INT, 4))
            cdir.children.append(c_rule)
            veg_dir = wot_common.BWNode("directory", wot_common.TYPE_SECTION)
            veg_dir.children.append(wot_common.BWNode("path", wot_common.TYPE_STRING, "vegetation"))
            veg_rule = wot_common.BWNode("rule", wot_common.TYPE_SECTION)
            veg_rule.children.append(wot_common.BWNode("pattern", wot_common.TYPE_STRING, ".*"))
            veg_rule.children.append(wot_common.BWNode("lodMode", wot_common.TYPE_INT, 1))
            veg_dir.children.append(veg_rule)
            tdl.children.extend([vdir, cdir, veg_dir])

            with zipfile.ZipFile(pkgs / "misc.pkg", "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("system/data/texture_detail_levels.xml", wot_common.encode_packed_xml(tdl))

            out_dir = root / "out"
            cfg = {
                "game_dir": str(game),
                "profile": "enthusiast",
                "tanks": [],
                "shadows": {"dynamic_shadows": False, "soft_scenery_shadows": False, "water_effects": False, "terrain_visuals": False},
            }
            core.build_unified_core_wotmod(str(game), cfg, str(out_dir))
            with zipfile.ZipFile(out_dir / core.CORE_WOTMOD) as zf:
                patched = wot_common.decode_packed_xml(zf.read("res/system/data/texture_detail_levels.xml"))
            veg = next(c for c in patched.children if c.name == "directory" and wot_common.bw_path_matches(c, "vegetation"))
            self.assertEqual(veg.children[1].find_value("lodMode"), 0)
            cont = next(c for c in patched.children if c.name == "directory" and wot_common.bw_path_matches(c, "content"))
            self.assertEqual(cont.children[1].find_value("lodMode"), 0)

    def test_hybrid_amd_vulkan_and_npu_routing_for_normals(self):
        im = Image.new("RGB", (32, 32), (10, 20, 30))
        vk_out = Image.new("RGB", (128, 128), (11, 22, 33))
        ov_out = Image.new("RGB", (128, 128), (44, 55, 66))
        with (
            mock.patch.object(texture_upscale_runner, "_should_use_dml", return_value=False),
            mock.patch.object(texture_upscale_runner, "_should_use_openvino", return_value=True),
            mock.patch.object(texture_upscale_runner, "_has_realesrgan_model", return_value=True),
            mock.patch.object(texture_upscale_runner, "_has_non_intel_openvino_gpu", return_value=True),
            mock.patch.object(texture_upscale_runner, "_has_openvino_npu", return_value=True),
            mock.patch.object(texture_upscale_runner, "_run_ncnn_locked", return_value=vk_out) as ncnn_mock,
            mock.patch.object(build_mod.ov_upscaler, "upscale_rgb_openvino", return_value=ov_out) as ov_mock,
        ):
            out1 = build_mod._upscale_rgb(im, __file__, "4x-Normal-RG0-DXT5nm", compute_mode="gpu+npu")
            self.assertIs(out1, vk_out)
            ncnn_mock.assert_called_once()
            ov_mock.assert_not_called()

            # When Vulkan lock is busy, concurrent normal overflows to NPU-only (never OpenCL GPU)
            build_mod._NCNN_LOCK.acquire()
            try:
                out2 = build_mod._upscale_rgb(im, __file__, "4x-Normal-RG0-DXT5nm", compute_mode="gpu+npu")
            finally:
                build_mod._NCNN_LOCK.release()
            self.assertIs(out2, ov_out)
            self.assertEqual(ov_mock.call_args.kwargs["compute_mode"], "npu")

            # Lightweight albedo model continues using OpenVINO gpu+npu directly
            ncnn_mock.reset_mock()
            ov_mock.reset_mock()
            out3 = build_mod._upscale_rgb(im, __file__, "4x-PBRify_UpscalerSPANV4", compute_mode="gpu+npu")
            self.assertIs(out3, ov_out)
            ncnn_mock.assert_not_called()
            self.assertEqual(ov_mock.call_args.kwargs["compute_mode"], "gpu+npu")

    def test_reconstruct_dxt5nm_preview_handles_standard_and_birch_blue_channels(self):
        self.assertTrue(web_gui._is_normal_preview_entry("content/Buildings/Wall_ANM_hd.dds"))
        self.assertTrue(web_gui._is_normal_preview_entry("res/vegetation/Birch_Bold_Bark_NM_hd.dds"))
        self.assertFalse(web_gui._is_normal_preview_entry("content/Buildings/Wall_AM_hd.dds"))

        for blue_val in (0, 255):
            im = Image.new("RGBA", (8, 8), (0, 128, blue_val, 128))
            out = web_gui._reconstruct_dxt5nm_preview(im)
            self.assertEqual(out.mode, "RGB")
            r, g, b = out.getpixel((4, 4))
            self.assertAlmostEqual(r, 128, delta=2)
            self.assertAlmostEqual(g, 128, delta=2)
            self.assertGreaterEqual(b, 250)


if __name__ == "__main__":
    unittest.main()
