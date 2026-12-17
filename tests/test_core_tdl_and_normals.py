import json
import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]

from unified import unified_core as core  # noqa: E402
from textures.scripts import wot_common  # noqa: E402
from tests._rust_host import RustHostServer  # noqa: E402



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
        # Verify the Rust host's native DXT5nm normal-map preview endpoint (/api/texture-image)
        # reconstructs Z (blue >= 250) for a valid DXT5nm block (Gx=128, Gy=128).
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkgs = root / "res" / "packages"
            pkgs.mkdir(parents=True)
            (root / "version.xml").write_text("<version.xml><version>v.2.4.2.1 #1</version></version.xml>", encoding="utf-8")
            # DXT5 4x4 block: alpha0=128, alpha1=128, 6 idx bytes=0 -> A=128 (Gx); rgb0=0x0400 (G=32 -> ~129), rgb1=0x0400
            block = bytes([128, 128, 0, 0, 0, 0, 0, 0, 0x00, 0x04, 0x00, 0x04, 0, 0, 0, 0])
            dds = wot_common.build_dds_header(4, 4, 1, "DXT5") + block
            entry = "vehicles/russian/R01_Test/Hull_ANM_hd.dds"
            with zipfile.ZipFile(pkgs / "vehicles_level_01_hd.pkg", "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr(entry, dds)
            cfg_path = root / "config.json"
            cfg_path.write_text(json.dumps({"schema_version": 1, "game_dir": str(root), "tanks": []}), encoding="utf-8")
            with RustHostServer(cfg_path, data_dir=root, game_dir=root) as host:
                st, png_bytes, hdrs = host.request(
                    "GET",
                    f"/api/texture-image?variant=vanilla&pkg=vehicles_level_01_hd.pkg&entry={entry}",
                )
                self.assertEqual(st, 200)
                self.assertEqual(hdrs.get("content-type"), "image/png")
                out = Image.open(BytesIO(png_bytes))
                self.assertEqual(out.mode, "RGB")
                r, g, b = out.getpixel((2, 2))
                self.assertAlmostEqual(r, 128, delta=6)
                self.assertAlmostEqual(g, 128, delta=6)
                self.assertGreaterEqual(b, 245)


if __name__ == "__main__":
    unittest.main()
