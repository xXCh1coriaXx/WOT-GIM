"""Unit tests for texture_mod."""

import hashlib
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from unittest import mock

TEXTURE_MOD_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_unified_scripts = os.path.join(TEXTURE_MOD_DIR, "textures", "scripts")
SCRIPTS_DIR = _unified_scripts if os.path.isdir(_unified_scripts) else os.path.join(TEXTURE_MOD_DIR, "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import wot_common  # noqa: E402
import wot_discovery  # noqa: E402
import build_mod  # noqa: E402
import web_gui  # noqa: E402


class TestWotCommon(unittest.TestCase):
    def test_dxt_mip_and_total_size(self):
        self.assertEqual(wot_common.calc_dxt_mip_size(4, 4, "DXT1"), 8)
        self.assertEqual(wot_common.calc_dxt_mip_size(4, 4, "DXT5"), 16)
        self.assertEqual(wot_common.calc_dxt_mip_size(1, 1, "DXT5"), 16)
        total = wot_common.calc_total_dds_size(8, 8, 2, "DXT5")
        # 128-byte DDS header + 8x8 (64) + 4x4 (16) => 208
        self.assertEqual(total, 208)

    def test_dds_header_roundtrip(self):
        hdr = wot_common.build_dds_header(1024, 512, 11, "DXT5")
        self.assertEqual(len(hdr), 128)
        parsed = wot_common.parse_dds_header(hdr)
        self.assertEqual(parsed["width"], 1024)
        self.assertEqual(parsed["height"], 512)
        self.assertEqual(parsed["mips"], 11)
        self.assertEqual(parsed["fourcc"], "DXT5")

    def test_detect_wot_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(wot_common.detect_wot_version(tmp), "2.4.2.0")
            with open(os.path.join(tmp, "version.xml"), "w", encoding="utf-8") as f:
                f.write("<version.xml><version> v.2.4.2.0 #993 </version></version.xml>")
            self.assertEqual(wot_common.detect_wot_version(tmp), "2.4.2.0")

    def test_write_wotmod_stored_deterministic(self):
        entries = {
            "res/b.txt": b"bravo",
            "res/a.txt": b"alpha",
        }
        with tempfile.TemporaryDirectory() as tmp:
            p1 = os.path.join(tmp, "one.wotmod")
            p2 = os.path.join(tmp, "two.wotmod")
            wot_common.write_wotmod_stored(p1, entries)
            wot_common.write_wotmod_stored(p2, entries)
            with open(p1, "rb") as f1, open(p2, "rb") as f2:
                h1 = hashlib.sha256(f1.read()).hexdigest()
                h2 = hashlib.sha256(f2.read()).hexdigest()
            self.assertEqual(h1, h2)
            with zipfile.ZipFile(p1, "r") as zf:
                for info in zf.infolist():
                    self.assertEqual(info.compress_type, zipfile.ZIP_STORED)

    def test_vram_profiles(self):
        self.assertIn("enthusiast", wot_common.VRAM_PROFILES)
        self.assertIn("midrange", wot_common.VRAM_PROFILES)
        self.assertEqual(wot_common.VRAM_PROFILES["enthusiast"]["nolimits"], 8192)
        self.assertEqual(wot_common.VRAM_PROFILES["enthusiast"]["textures_tanks"], 4096)
        self.assertEqual(wot_common.VRAM_PROFILES["midrange"]["nolimits"], 4100)
        self.assertEqual(wot_common.VRAM_PROFILES["midrange"]["textures_tanks"], 2000)


class TestBuildMod(unittest.TestCase):
    def test_texconv_encode_wrap_flag(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            im = Image.new("RGBA", (8, 8), (10, 20, 30, 255))
            dds_path = os.path.join(tmp, "test_tc_in.dds")

            def fake_run(cmd, **_kwargs):
                with open(dds_path, "wb") as df:
                    df.write(b"DDS " + b"\x00" * 140)
                return mock.MagicMock(returncode=0, stdout="", stderr="")

            with mock.patch("subprocess.run", side_effect=fake_run) as m_run:
                payload = build_mod._texconv_encode(
                    im, "DXT5", "0", "texconv.exe", tmp, "test", wrap=True
                )
                self.assertEqual(len(payload), 16)
                called_cmd = m_run.call_args[0][0]
                self.assertIn("-wrap", called_cmd)

    def test_src_textures_override_and_anm_normalization(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = os.path.join(tmp, "cache")
            src_dir = os.path.join(tmp, "src_textures")
            work_dir = os.path.join(tmp, "work")
            os.makedirs(cache_dir, exist_ok=True)
            os.makedirs(src_dir, exist_ok=True)
            os.makedirs(work_dir, exist_ok=True)

            base_name = "hull_ANM"
            cache_png = os.path.join(cache_dir, f"{base_name}_8x8.png")
            src_png = os.path.join(src_dir, f"{base_name}.png")

            # Cache has red=0, green=0, blue=255, alpha=0
            Image.new("RGBA", (8, 8), (0, 0, 255, 0)).save(cache_png)
            # src_textures override has red=200 (cutout), green=128, blue=99, alpha=128
            Image.new("RGBA", (8, 8), (200, 128, 99, 128)).save(src_png)

            with open(cache_png, "rb") as f:
                cache_before = f.read()

            found = build_mod._find_custom_override(src_dir, base_name, "texconv.exe", work_dir)
            self.assertIsNotNone(found)
            found_path, img = found
            self.assertEqual(os.path.abspath(found_path), os.path.abspath(src_png))

            # Verify ANM normalization zeroes Blue while preserving Red cutout mask
            norm = build_mod._normalize_dxt5nm(img)
            r, g, b, a = norm.getpixel((0, 0))
            self.assertEqual(r, 200)
            self.assertEqual(b, 0)

            with open(cache_png, "rb") as f:
                cache_after = f.read()
            self.assertEqual(cache_before, cache_after)

    def test_packed_section_roundtrip_real_tdl(self):
        misc_pkg = os.path.join(build_mod.DEFAULT_GAME_DIR, "res", "packages", "misc.pkg")
        if not os.path.isfile(misc_pkg):
            self.skipTest(f"misc.pkg not found at {misc_pkg}")
        with zipfile.ZipFile(misc_pkg, "r") as zf:
            raw = zf.read("system/data/texture_detail_levels.xml")
        node1 = wot_common.decode_packed_xml(raw)
        enc1 = wot_common.encode_packed_xml(node1)
        node2 = wot_common.decode_packed_xml(enc1)
        enc2 = wot_common.encode_packed_xml(node2)
        self.assertEqual(node1, node2)
        self.assertEqual(enc1, enc2)

    def test_stamp_mip_badges_dynamic_labels(self):
        from PIL import Image

        self.assertEqual(build_mod._compute_mip_badge_tag((2048, 2048), 0), "2K MIP0")
        self.assertEqual(build_mod._compute_mip_badge_tag((4096, 4096), 0), "4K MIP0")
        self.assertEqual(build_mod._compute_mip_badge_tag((2048, 1024), 1), "2K MIP1")
        self.assertEqual(build_mod._compute_mip_badge_tag((512, 512), 3), "512 MIP3")

        im_2k = Image.new("RGBA", (2048, 2048), (128, 128, 128, 255))
        im_4k = Image.new("RGBA", (4096, 4096), (128, 128, 128, 255))
        stamped_2k = build_mod.stamp_mip_badges(im_2k, "Cruiser_Mk_IV_guns_AM", 0)
        stamped_4k = build_mod.stamp_mip_badges(im_4k, "Cruiser_Mk_IV_hull_01_AM", 0)
        self.assertEqual(stamped_2k.size, (2048, 2048))
        self.assertEqual(stamped_4k.size, (4096, 4096))

    def test_cache_name_legacy_fallback(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = os.path.join(tmp, "cache")
            work_dir = os.path.join(tmp, "work")
            os.makedirs(cache_dir, exist_ok=True)
            os.makedirs(work_dir, exist_ok=True)

            base_name = "Test_hull_01_AM"
            legacy_png = os.path.join(cache_dir, f"{base_name}_16x16.png")
            Image.new("RGBA", (16, 16), (11, 22, 33, 255)).save(legacy_png)

            # Default model ("ultrasharp-4x") should hit legacy cache
            im_default = build_mod.get_source_rgba(
                rel_base_no_ext=base_name,
                pkg_name="dummy.pkg",
                nation="british",
                vehicle_dir="GB59_Cruiser_Mk_IV",
                target_w=16,
                target_h=16,
                tex_type="AM",
                cache_dir=cache_dir,
                game_dir=tmp,
                pkg_zips={},
                texconv_path="texconv.exe",
                esr_path="realesrgan.exe",
                use_ai=True,
                rebuild_cache=False,
                work_dir=work_dir,
                am_model="ultrasharp-4x",
                src_textures_dir=None,
            )
            self.assertEqual(im_default.getpixel((0, 0)), (11, 22, 33, 255))

            # Non-default model should ignore legacy cache and attempt extraction (FileNotFoundError on dummy.pkg)
            with self.assertRaises(FileNotFoundError):
                build_mod.get_source_rgba(
                    rel_base_no_ext=base_name,
                    pkg_name="dummy.pkg",
                    nation="british",
                    vehicle_dir="GB59_Cruiser_Mk_IV",
                    target_w=16,
                    target_h=16,
                    tex_type="AM",
                    cache_dir=cache_dir,
                    game_dir=tmp,
                    pkg_zips={},
                    texconv_path="texconv.exe",
                    esr_path="realesrgan.exe",
                    use_ai=True,
                    rebuild_cache=False,
                    work_dir=work_dir,
                    am_model="custom-other-model",
                    src_textures_dir=None,
                )

    def test_write_wotmod_stored_with_meta_xml(self):
        entries = {"res/test.txt": b"hello"}
        meta = {
            "id": "local.tank4k.test",
            "version": "1.1.0",
            "name": "Test & <Mod>",
            "description": "Deterministic meta test",
        }
        with tempfile.TemporaryDirectory() as tmp:
            p1 = os.path.join(tmp, "m1.wotmod")
            p2 = os.path.join(tmp, "m2.wotmod")
            wot_common.write_wotmod_stored(p1, entries, meta=meta)
            wot_common.write_wotmod_stored(p2, entries, meta=meta)
            with open(p1, "rb") as f1, open(p2, "rb") as f2:
                self.assertEqual(f1.read(), f2.read())
            with zipfile.ZipFile(p1, "r") as zf:
                self.assertIn("meta.xml", zf.namelist())
                meta_text = zf.read("meta.xml").decode("utf-8")
                self.assertIn("<id>local.tank4k.test</id>", meta_text)
                self.assertIn("<version>1.1.0</version>", meta_text)
                self.assertIn("Test &amp; &lt;Mod&gt;", meta_text)

    def test_tdl_base_auto_merge_from_wotmod(self):
        with tempfile.TemporaryDirectory() as tmp:
            game_dir = os.path.join(tmp, "game")
            mods_dir = os.path.join(game_dir, "mods", "2.4.2.0")
            os.makedirs(os.path.join(game_dir, "res"), exist_ok=True)
            os.makedirs(mods_dir, exist_ok=True)

            # Minimal streaming_config.xml & engine_config.xml
            s_root = wot_common.BWNode("root", wot_common.TYPE_SECTION)
            with open(os.path.join(game_dir, "res", "streaming_config.xml"), "wb") as f:
                f.write(wot_common.encode_packed_xml(s_root))
            e_root = wot_common.BWNode("root", wot_common.TYPE_SECTION)
            with open(os.path.join(game_dir, "res", "engine_config.xml"), "wb") as f:
                f.write(wot_common.encode_packed_xml(e_root))

            # Base mod texture_detail_levels.xml with a custom marker directory under vehicles
            tdl_root = wot_common.BWNode("root", wot_common.TYPE_SECTION)
            v_dir = wot_common.BWNode("directory", wot_common.TYPE_SECTION)
            v_dir.children.append(wot_common.BWNode("path", wot_common.TYPE_STRING, "vehicles"))
            custom_nation = wot_common.BWNode("directory", wot_common.TYPE_SECTION)
            custom_nation.children.append(wot_common.BWNode("path", wot_common.TYPE_STRING, "custom_marker_nation"))
            v_dir.children.append(custom_nation)
            tdl_root.children.append(v_dir)

            base_wotmod = os.path.join(mods_dir, "zz_eu_visual_optimizations.wotmod")
            wot_common.write_wotmod_stored(
                base_wotmod,
                {"res/system/data/texture_detail_levels.xml": wot_common.encode_packed_xml(tdl_root)},
            )

            out_wotmod = os.path.join(tmp, wot_common.STREAMING_WOTMOD)
            build_mod.build_streaming_wotmod(
                game_dir=game_dir,
                out_path=out_wotmod,
                profile="enthusiast",
                mods_dir=mods_dir,
            )
            with zipfile.ZipFile(out_wotmod, "r") as zf:
                namelist = set(zf.namelist())
                self.assertIn("res/engine_config.xml", namelist)
                self.assertIn("res/streaming_config.xml", namelist)
                self.assertIn("res/system/data/texture_detail_levels.xml", namelist)
                merged = wot_common.decode_packed_xml(zf.read("res/system/data/texture_detail_levels.xml"))
            v_node = next(c for c in merged.children if c.name == "directory" and c.find_value("path") == "vehicles")
            nation_paths = [c.find_value("path") for c in v_node.children if c.name == "directory"]
            self.assertIn("custom_marker_nation", nation_paths)
            self.assertIn("british", nation_paths)
            self.assertIn("italy", nation_paths)
            self.assertIn("german", nation_paths)


class TestWotDiscovery(unittest.TestCase):
    def test_detect_client_paths_paths_xml_and_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg_dir = os.path.join(tmp, "res", "packages")
            os.makedirs(pkg_dir, exist_ok=True)
            p1 = os.path.join(pkg_dir, "vehicles_level_04_hd.pkg")
            p2 = os.path.join(pkg_dir, "misc.pkg")
            with zipfile.ZipFile(p1, "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("dummy.txt", b"1")
            with zipfile.ZipFile(p2, "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("dummy.txt", b"2")

            # Fallback to version.xml + res/packages/*.pkg when paths.xml is absent
            with open(os.path.join(tmp, "version.xml"), "w", encoding="utf-8") as f:
                f.write("<version.xml><version> v.2.4.1.0 #100 </version></version.xml>")
            fb = wot_discovery.detect_client_paths(tmp)
            self.assertTrue(fb["valid"])
            self.assertEqual(fb["source"], "fallback")
            self.assertEqual(fb["version"], "2.4.1.0")
            self.assertEqual(os.path.normpath(fb["mods_dir"]), os.path.normpath(os.path.join(tmp, "mods", "2.4.1.0")))
            self.assertEqual(len(fb["packages"]), 2)

            # paths.xml takes precedence over version.xml
            with open(os.path.join(tmp, "paths.xml"), "w", encoding="utf-8") as f:
                f.write(
                    "<root><Paths>"
                    "<Path mask=\"*.wotmod\">./mods/2.4.3.0</Path>"
                    "</Paths><Packages>"
                    "<Package>./res/packages/vehicles_level_04_hd.pkg</Package>"
                    "</Packages></root>"
                )
            px = wot_discovery.detect_client_paths(tmp)
            self.assertTrue(px["valid"])
            self.assertEqual(px["source"], "paths.xml")
            self.assertEqual(px["version"], "2.4.3.0")
            self.assertEqual(os.path.normpath(px["mods_dir"]), os.path.normpath(os.path.join(tmp, "mods", "2.4.3.0")))
            self.assertEqual([os.path.basename(p) for p in px["packages"]], ["vehicles_level_04_hd.pkg"])

    def test_compute_smart_4k_target_parity_with_seeded_tanks(self):
        for tank_key in ("cruiser_iv", "felice", "e50m"):
            for rel_base, _pkg, vw, vh, expected_tw, expected_th, _fourcc, _ttype in wot_common.TANK_SPECS[tank_key]["textures"]:
                tw, th = wot_discovery.compute_smart_4k_target(rel_base, vw, vh)
                self.assertEqual(
                    (tw, th),
                    (expected_tw, expected_th),
                    f"Mismatch for {tank_key}:{rel_base} ({vw}x{vh})",
                )

    def test_scan_vehicle_catalog_and_resolve_tank_textures_mock_pkgs(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg_dir = os.path.join(tmp, "res", "packages")
            os.makedirs(pkg_dir, exist_ok=True)
            with open(os.path.join(tmp, "version.xml"), "w", encoding="utf-8") as f:
                f.write("<version.xml><version> v.2.4.3.0 #1 </version></version.xml>")

            hdr_2k_dxt1 = wot_common.build_dds_header(2048, 2048, 1, "DXT1") + b"\x00" * 16
            hdr_1k_dxt5 = wot_common.build_dds_header(1024, 1024, 1, "DXT5") + b"\x00" * 16
            hdr_512_dxt1 = wot_common.build_dds_header(512, 512, 1, "DXT1") + b"\x00" * 16

            lvl_pkg = os.path.join(pkg_dir, "vehicles_level_04_hd.pkg")
            with zipfile.ZipFile(lvl_pkg, "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("vehicles/british/GB59_Cruiser_Mk_IV/Cruiser_Mk_IV_hull_01_AM_hd.dds", hdr_2k_dxt1)
                zf.writestr("vehicles/british/GB59_Cruiser_Mk_IV/Cruiser_Mk_IV_turret_01_ANM_hd.dds", hdr_1k_dxt5)
                zf.writestr("vehicles/british/GB59_Cruiser_Mk_IV/Cruiser_Mk_IV_chassis_01_AM_hd.dds", hdr_1k_dxt5)
                zf.writestr("vehicles/british/GB59_Cruiser_Mk_IV/crash/Cruiser_Mk_IV_hull_01_AM_hd.dds", hdr_2k_dxt1)
                zf.writestr("vehicles/british/GB59_Cruiser_Mk_IV/_proxy_AM_hd.dds", hdr_2k_dxt1)
                zf.writestr("vehicles/british/normal/dummy_AM_hd.dds", hdr_2k_dxt1)

            part_pkg = os.path.join(pkg_dir, "particles_hd.pkg")
            with zipfile.ZipFile(part_pkg, "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("vehicles/british/GB59_Cruiser_Mk_IV/_skins/Test_3DSt/leafs_AM_hd.dds", hdr_512_dxt1)
                zf.writestr("vehicles/british/GB59_Cruiser_Mk_IV/_skins/Test_3DSt/chassis_01_AM_hd.dds", hdr_512_dxt1)

            catalog = wot_discovery.scan_vehicle_catalog(tmp, force=True)
            self.assertEqual(len(catalog), 1)
            entry = catalog[0]
            self.assertEqual(entry["nation"], "british")
            self.assertEqual(entry["vehicle_dir"], "GB59_Cruiser_Mk_IV")
            self.assertEqual(entry["display_name"], "Cruiser Mk IV")
            self.assertEqual(entry["tier"], 4)
            self.assertTrue(entry["has_3d_styles"])
            self.assertEqual(entry["skin_dirs"], ["Test_3DSt"])

            # Default excludes chassis
            tex_default = wot_discovery.resolve_tank_textures(tmp, "british", "GB59_Cruiser_Mk_IV")
            bases_default = [t[0] for t in tex_default]
            self.assertEqual(
                bases_default,
                [
                    "Cruiser_Mk_IV_hull_01_AM",
                    "Cruiser_Mk_IV_turret_01_ANM",
                    "_skins/Test_3DSt/leafs_AM",
                ],
            )
            # Turret 1024x1024 -> 4096x4096, 512x512 -> 2048x2048
            by_base = {t[0]: t for t in tex_default}
            self.assertEqual(by_base["Cruiser_Mk_IV_turret_01_ANM"][4:6], (4096, 4096))
            self.assertEqual(by_base["_skins/Test_3DSt/leafs_AM"][4:6], (2048, 2048))

            # include_skins_chassis includes only that skin's chassis
            tex_skin_ch = wot_discovery.resolve_tank_textures(
                tmp, "british", "GB59_Cruiser_Mk_IV", include_skins_chassis=["Test_3DSt"]
            )
            self.assertIn("_skins/Test_3DSt/chassis_01_AM", [t[0] for t in tex_skin_ch])
            self.assertNotIn("Cruiser_Mk_IV_chassis_01_AM", [t[0] for t in tex_skin_ch])

            # include_chassis=True includes all chassis
            tex_all_ch = wot_discovery.resolve_tank_textures(
                tmp, "british", "GB59_Cruiser_Mk_IV", include_chassis=True
            )
            self.assertIn("Cruiser_Mk_IV_chassis_01_AM", [t[0] for t in tex_all_ch])

    def test_config_seeding_save_load_and_patch_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            game_dir = os.path.join(tmp, "game")
            out_dir = os.path.join(tmp, "MOD")
            pkg_dir = os.path.join(game_dir, "res", "packages")
            mods_243 = os.path.join(game_dir, "mods", "2.4.3.0")
            os.makedirs(pkg_dir, exist_ok=True)
            os.makedirs(out_dir, exist_ok=True)
            os.makedirs(mods_243, exist_ok=True)

            # Minimal game files + paths.xml pointing to 2.4.3.0
            with open(os.path.join(game_dir, "paths.xml"), "w", encoding="utf-8") as f:
                f.write(
                    "<root><Paths><Path mask=\"*.wotmod\">./mods/2.4.3.0</Path></Paths>"
                    "<Packages><Package>./res/packages/misc.pkg</Package></Packages></root>"
                )
            s_root = wot_common.BWNode("root", wot_common.TYPE_SECTION)
            with open(os.path.join(game_dir, "res", "streaming_config.xml"), "wb") as f:
                f.write(wot_common.encode_packed_xml(s_root))
            e_root = wot_common.BWNode("root", wot_common.TYPE_SECTION)
            with open(os.path.join(game_dir, "res", "engine_config.xml"), "wb") as f:
                f.write(wot_common.encode_packed_xml(e_root))

            tdl_root = wot_common.BWNode("root", wot_common.TYPE_SECTION)
            v_dir = wot_common.BWNode("directory", wot_common.TYPE_SECTION)
            v_dir.children.append(wot_common.BWNode("path", wot_common.TYPE_STRING, "vehicles"))
            tdl_root.children.append(v_dir)
            with zipfile.ZipFile(os.path.join(pkg_dir, "misc.pkg"), "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("system/data/texture_detail_levels.xml", wot_common.encode_packed_xml(tdl_root))

            # Seed config.json when missing, then modify & reload
            cfg_path = os.path.join(tmp, "config.json")
            cfg = wot_discovery.load_config(cfg_path)
            self.assertTrue(os.path.isfile(cfg_path))
            self.assertEqual([t["key"] for t in cfg["tanks"]], ["cruiser_iv", "felice", "e50m"])

            cfg["game_dir"] = game_dir
            cfg["include_camos"] = False
            for t in cfg["tanks"]:
                t["enabled"] = (t["key"] == "cruiser_iv")
            wot_discovery.save_config(cfg, cfg_path)
            reloaded = wot_discovery.load_config(cfg_path)
            self.assertEqual(reloaded["game_dir"], game_dir)
            self.assertFalse(reloaded["include_camos"])

            # Pre-create cruiser_iv_4k.wotmod in out_dir and a stale disabled mod in mods/2.4.3.0
            wot_common.write_wotmod_stored(os.path.join(out_dir, "cruiser_iv_4k.wotmod"), {"res/a.txt": b"ok"})
            wot_common.write_wotmod_stored(os.path.join(mods_243, "felice_4k.wotmod"), {"res/old.txt": b"old"})

            res = build_mod.patch_sync(game_dir=game_dir, config=reloaded, out_dir=out_dir)
            self.assertEqual(res["version"], "2.4.3.0")
            self.assertTrue(os.path.isfile(os.path.join(mods_243, wot_common.STREAMING_WOTMOD)))
            self.assertTrue(os.path.isfile(os.path.join(mods_243, "cruiser_iv_4k.wotmod")))
            self.assertFalse(os.path.isfile(os.path.join(mods_243, "felice_4k.wotmod")))


class TestWebGui(unittest.TestCase):
    def test_rest_endpoints_and_preview_path_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            cfg = wot_discovery.default_config(game_dir=os.path.join(tmp, "missing_game"))
            wot_discovery.save_config(cfg, cfg_path)

            server, _ = web_gui.start_server(port=0, config_path=cfg_path)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{port}"
            try:
                for ep in ("/api/status", "/api/config", "/api/catalog"):
                    with urllib.request.urlopen(base + ep, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        data = json.loads(resp.read().decode("utf-8"))
                        self.assertIsInstance(data, dict)

                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(base + "/api/preview?file=../README.md", timeout=5)
                self.assertEqual(ctx.exception.code, 400)
                ctx.exception.close()
            finally:
                server.shutdown()
                server.server_close()
                t.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
