import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]

from unified import unified_core as core  # noqa: E402
from unified import web_gui  # noqa: E402
from textures.scripts import wot_common  # noqa: E402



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
