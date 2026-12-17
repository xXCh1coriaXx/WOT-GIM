import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image

from textures.scripts import wot_common, wot_discovery
from tests._rust_host import RustHostServer


def _camo_node(texture: str, c0: str, c1: str, c2: str, c3: str) -> wot_common.BWNode:
    camo = wot_common.BWNode("camouflage", wot_common.TYPE_SECTION)
    camo.children.append(wot_common.BWNode("texture", wot_common.TYPE_STRING, texture))
    palettes = wot_common.BWNode("palettes", wot_common.TYPE_SECTION)
    pal = wot_common.BWNode("palette", wot_common.TYPE_SECTION)
    for name, val in (("c0", c0), ("c1", c1), ("c2", c2), ("c3", c3)):
        pal.children.append(wot_common.BWNode(name, wot_common.TYPE_STRING, val))
    palettes.children.append(pal)
    camo.children.append(palettes)
    return camo


def _packed_camo_list(*camos: wot_common.BWNode) -> bytes:
    root = wot_common.BWNode("list.xml", wot_common.TYPE_SECTION)
    group = wot_common.BWNode("itemGroup", wot_common.TYPE_SECTION)
    group.children.extend(camos)
    root.children.append(group)
    return wot_common.encode_packed_xml(root)


class CamoPalettePreviewTests(unittest.TestCase):
    def test_camo_labels_parses_non_identity_palettes_and_skips_identity_rgb(self):
        masked_tex = "vehicles/russian/Camouflage/lunar_NY.dds"
        rgb_tex = "vehicles/russian/Camouflage/mapbox_summer.dds"
        xml_bytes = _packed_camo_list(
            _camo_node(masked_tex, "79 82 40 255", "89 41 26 255", "138 114 81 255", "194 171 136 255"),
            _camo_node(rgb_tex, "255 0 0 255", "0 255 0 255", "0 0 255 255", "0 0 0 255"),
        )
        labels = {}
        palettes = {}
        wot_discovery._camo_labels(xml_bytes, labels, Path("."), palettes)
        self.assertEqual(
            palettes[masked_tex.casefold()],
            ((79, 82, 40, 255), (89, 41, 26, 255), (138, 114, 81, 255), (194, 171, 136, 255)),
        )
        self.assertNotIn(rgb_tex.casefold(), palettes)

    def test_scan_camos_and_rust_preview_for_palette_masked_camos(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "res" / "packages").mkdir(parents=True)
            (root / "mods" / "2.4.2.1").mkdir(parents=True)
            (root / "paths.xml").write_text(
                "<root><Paths><Path mask='*.wotmod'>./mods/2.4.2.1</Path></Paths>"
                "<Packages><Package>./res/packages/camos.pkg</Package></Packages></root>",
                encoding="utf-8",
            )
            (root / "version.xml").write_text("<version.xml><version>v.2.4.2.1 #1</version></version.xml>", encoding="utf-8")
            masked_entry = "vehicles/russian/Camouflage/masked_test.dds"
            rgb_entry = "vehicles/russian/Camouflage/rgb_test.dds"
            dds = wot_common.build_dds_header(64, 64, 1, "DXT5") + b"\x00" * (16 * 16 * 16)
            xml_bytes = _packed_camo_list(
                _camo_node(masked_entry, "75 47 41 255", "120 106 82 255", "226 226 226 216", "0 0 0 0"),
                _camo_node(rgb_entry, "255 0 0 255", "0 255 0 255", "0 0 255 255", "0 0 0 255"),
            )
            with zipfile.ZipFile(root / "res" / "packages" / "camos.pkg", "w") as zf:
                zf.writestr("scripts/item_defs/customization/camouflages/list.xml", xml_bytes)
                zf.writestr(masked_entry, dds)
                zf.writestr(rgb_entry, dds)
            catalog = wot_discovery.scan_camo_catalog(str(root), force=True)
            self.assertEqual(
                catalog[masked_entry].palette,
                ((75, 47, 41, 255), (120, 106, 82, 255), (226, 226, 226, 216), (0, 0, 0, 0)),
            )
            self.assertEqual(catalog[rgb_entry].palette, ())

            cfg_path = root / "config.json"
            cfg_path.write_text(json.dumps({"schema_version": 1, "game_dir": str(root), "tanks": []}), encoding="utf-8")
            with RustHostServer(cfg_path, data_dir=root, game_dir=root) as host:
                st, camos_res, _ = host.request("GET", "/api/camo-textures")
                self.assertEqual(st, 200)
                self.assertGreaterEqual(len(camos_res["textures"]), 2)
                st2, png_bytes, hdrs = host.request("GET", f"/api/texture-image?variant=vanilla&entry={masked_entry}&thumb=1")
                self.assertEqual(st2, 200)
                self.assertEqual(hdrs.get("content-type"), "image/png")
                out = Image.open(io.BytesIO(png_bytes))
                self.assertEqual(out.mode, "RGB")
