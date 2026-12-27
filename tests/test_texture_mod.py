"""Unit tests for texture_mod."""

import hashlib
import os
import tempfile
import unittest
import zipfile
from unittest import mock

TEXTURE_MOD_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_unified_scripts = os.path.join(TEXTURE_MOD_DIR, "textures", "scripts")
SCRIPTS_DIR = _unified_scripts if os.path.isdir(_unified_scripts) else os.path.join(TEXTURE_MOD_DIR, "scripts")

from textures.scripts import wot_common  # noqa: E402
from textures.scripts import wot_discovery  # noqa: E402
from textures.scripts import build_mod  # noqa: E402
from textures.scripts import hw_compute  # noqa: E402


from textures.scripts import dds_pipeline as texture_dds_pipeline, tank_packer as texture_tank_packer  # noqa: E402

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

            with mock.patch.object(texture_dds_pipeline, "run_subprocess_ecore", side_effect=fake_run) as m_run:
                payload = build_mod._texconv_encode(
                    im, "DXT5", "0", "texconv.exe", tmp, "test", wrap=True
                )
                self.assertEqual(len(payload), 16)
                called_cmd = m_run.call_args[0][0]
                self.assertIn("-wrap", called_cmd)

    def test_texconv_encode_uses_cached_png_without_tga_write(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = os.path.join(tmp, "cache")
            work_dir = os.path.join(tmp, "work")
            os.makedirs(cache_dir, exist_ok=True)
            os.makedirs(work_dir, exist_ok=True)
            png_path = os.path.join(cache_dir, "cached_tex.png")
            im = Image.new("RGBA", (8, 8), (10, 20, 30, 255))
            im.save(png_path, format="PNG")
            im.info["gim_cache_path"] = png_path
            expected_dds = os.path.join(work_dir, "001_test_cached_tex.dds")

            def fake_run(cmd, **_kwargs):
                self.assertFalse(any(name.endswith(".tga") for name in os.listdir(work_dir)))
                with open(expected_dds, "wb") as df:
                    df.write(b"DDS " + b"\x00" * 140)
                return mock.MagicMock(returncode=0, stdout="", stderr="")

            with mock.patch.object(texture_dds_pipeline, "run_subprocess_ecore", side_effect=fake_run) as m_run:
                payload = build_mod._texconv_encode(
                    im, "DXT1", "2", "texconv.exe", work_dir, "001_test"
                )
            self.assertEqual(len(payload), 16)
            called_cmd = m_run.call_args[0][0]
            self.assertIn("-px", called_cmd)
            self.assertIn("001_test_", called_cmd)
            self.assertIn(png_path, called_cmd)
            self.assertTrue(os.path.isfile(png_path))
            self.assertFalse(os.path.exists(expected_dds))

    def test_texconv_encode_dxt1_fallback_writes_rgb_tga(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            im = Image.new("RGBA", (8, 8), (10, 20, 30, 255))
            tga_path = os.path.join(tmp, "fallback_tc_in.tga")
            dds_path = os.path.join(tmp, "fallback_tc_in.dds")
            seen_modes = []

            def fake_run(cmd, **_kwargs):
                with Image.open(tga_path) as opened:
                    seen_modes.append(opened.mode)
                with open(dds_path, "wb") as df:
                    df.write(b"DDS " + b"\x00" * 140)
                return mock.MagicMock(returncode=0, stdout="", stderr="")

            with mock.patch.object(texture_dds_pipeline, "run_subprocess_ecore", side_effect=fake_run):
                build_mod._texconv_encode(im, "DXT1", "1", "texconv.exe", tmp, "fallback")
            self.assertEqual(seen_modes, ["RGB"])

    def test_stamp_mip_badges_clears_cached_path(self):
        from PIL import Image

        im = Image.new("RGBA", (64, 64), (20, 40, 60, 255))
        im.info["gim_cache_path"] = "C:/fake/cache.png"
        badged = texture_dds_pipeline.stamp_mip_badges(im, "Hull_AM", 0)
        self.assertNotIn("gim_cache_path", badged.info)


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
        self.assertEqual(build_mod._compute_mip_badge_tag((2048, 1024), 1), "2Kx1K MIP1")
        self.assertEqual(build_mod._compute_mip_badge_tag((4096, 2048), 0), "4Kx2K MIP0")
        self.assertEqual(build_mod._compute_mip_badge_tag((1024, 4096), 0), "1Kx4K MIP0")
        self.assertEqual(build_mod._compute_mip_badge_tag((512, 512), 3), "512 MIP3")

        im_2k = Image.new("RGBA", (2048, 2048), (128, 128, 128, 255))
        im_4k = Image.new("RGBA", (4096, 4096), (128, 128, 128, 255))
        stamped_2k = build_mod.stamp_mip_badges(im_2k, "Cruiser_Mk_IV_guns_AM", 0)
        stamped_4k = build_mod.stamp_mip_badges(im_4k, "Cruiser_Mk_IV_hull_01_AM", 0)
        self.assertEqual(stamped_2k.size, (2048, 2048))
        self.assertEqual(stamped_4k.size, (4096, 4096))

    def test_unqualified_legacy_cache_is_preserved_but_not_reused(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as tmp:
            legacy = os.path.join(tmp, "Test_hull_01_AM_16x16.png")
            Image.new("RGBA", (16, 16), (11, 22, 33, 255)).save(legacy)
            with self.assertRaises(FileNotFoundError):
                build_mod.get_source_rgba(
                    "Test_hull_01_AM", "dummy.pkg", "british", "GB59_Cruiser_Mk_IV",
                    16, 16, "AM", tmp, tmp, {}, "texconv.exe", False, tmp, src_textures_dir=None,
                )
            self.assertTrue(os.path.isfile(legacy))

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


class TestTexconvEncode(unittest.TestCase):
    def _command(self, **kwargs):
        from PIL import Image
        calls = []

        def fake_run(cmd, **_):
            calls.append(cmd)
            out_dir = cmd[cmd.index("-o") + 1]
            with open(os.path.join(out_dir, "t_tc_in.dds"), "wb") as f:
                f.write(bytes(160))
            return mock.Mock(returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(texture_dds_pipeline, "run_subprocess_ecore", fake_run):
            build_mod._texconv_encode(Image.new("RGBA", (8, 8)), "DXT5", "1", "texconv.exe", tmp, "t", **kwargs)
        return calls[0]

    def test_uniform_weighting_only_for_data_textures(self):
        self.assertNotIn("-bc", self._command())
        cmd = self._command(uniform=True)
        self.assertEqual(cmd[cmd.index("-bc") + 1], "u")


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

    def test_compute_tank_target_scales_and_clamping(self):
        self.assertIsNone(wot_discovery.compute_tank_target(1024, 1024, 1))
        self.assertEqual(wot_discovery.compute_tank_target(512, 512, 2), (1024, 1024))
        self.assertEqual(wot_discovery.compute_tank_target(512, 512, 4), (2048, 2048))
        self.assertEqual(wot_discovery.compute_tank_target(1024, 1024, 4), (4096, 4096))
        self.assertEqual(wot_discovery.compute_tank_target(2048, 2048, 4), (8192, 8192))
        self.assertEqual(wot_discovery.compute_tank_target(2048, 1024, 2), (4096, 2048))
        self.assertEqual(wot_discovery.compute_tank_target(2048, 1024, 4), (8192, 4096))
        self.assertEqual(wot_discovery.compute_tank_target(1024, 2048, 4), (4096, 8192))
        self.assertEqual(wot_discovery.compute_tank_target(4096, 2048, 4), (8192, 4096))
        self.assertEqual(wot_discovery.compute_tank_target(4096, 1024, 4), (8192, 2048))
        self.assertEqual(wot_discovery.compute_tank_target(4096, 4096, 4), (8192, 8192))
        self.assertEqual(wot_discovery.compute_tank_target(2048, 2048, 2), (4096, 4096))
        self.assertEqual(wot_discovery.compute_tank_target(8192, 8192, 4), (8192, 8192))
        self.assertEqual(wot_discovery.compute_tank_target(1024, 512, 4), (4096, 2048))
        with self.assertRaises(ValueError):
            wot_discovery.compute_tank_target(1024, 1024, 3)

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
                zf.writestr("vehicles/british/GB59_Cruiser_Mk_IV/_skin/Unused/turret_AM_hd.dds", hdr_512_dxt1)
                zf.writestr("vehicles/british/GB59_Cruiser_Mk_IV/_skin/Unused/chassis_01_AM_hd.dds", hdr_512_dxt1)

            catalog = wot_discovery.scan_vehicle_catalog(tmp, force=True)
            self.assertEqual(len(catalog), 1)
            entry = catalog[0]
            self.assertEqual(entry["nation"], "british")
            self.assertEqual(entry["vehicle_dir"], "GB59_Cruiser_Mk_IV")
            self.assertEqual(entry["display_name"], "Cruiser Mk IV")
            self.assertEqual(entry["tier"], 4)
            self.assertTrue(entry["has_3d_styles"])
            self.assertEqual(entry["skin_dirs"], ["Test_3DSt", "Unused"])

            # Default excludes chassis
            tex_default = wot_discovery.resolve_tank_textures(tmp, "british", "GB59_Cruiser_Mk_IV", equipped=["test_3dst"])
            bases_default = [t[0] for t in tex_default]
            self.assertEqual(
                bases_default,
                [
                    "Cruiser_Mk_IV_hull_01_AM",
                    "Cruiser_Mk_IV_turret_01_ANM",
                    "_skins/Test_3DSt/leafs_AM",
                ],
            )
            # Default am_scale=4, anm_scale=2: 1024 ANM -> 2048, 512 AM -> 2048, 2048 AM -> 8192
            by_base = {t[0]: t for t in tex_default}
            self.assertEqual(by_base["Cruiser_Mk_IV_hull_01_AM"][4:6], (8192, 8192))
            self.assertEqual(by_base["Cruiser_Mk_IV_turret_01_ANM"][4:6], (2048, 2048))
            self.assertEqual(by_base["_skins/Test_3DSt/leafs_AM"][4:6], (2048, 2048))

            tex_4x_anm = wot_discovery.resolve_tank_textures(
                tmp, "british", "GB59_Cruiser_Mk_IV", am_scale=2, anm_scale=4, equipped=["Test_3DSt"]
            )
            by_base_4x = {t[0]: t for t in tex_4x_anm}
            self.assertEqual(by_base_4x["Cruiser_Mk_IV_hull_01_AM"][4:6], (4096, 4096))
            self.assertEqual(by_base_4x["Cruiser_Mk_IV_turret_01_ANM"][4:6], (4096, 4096))
            self.assertEqual(by_base_4x["_skins/Test_3DSt/leafs_AM"][4:6], (1024, 1024))

            tex_stock_anm = wot_discovery.resolve_tank_textures(
                tmp, "british", "GB59_Cruiser_Mk_IV", am_scale=4, anm_scale=1
            )
            self.assertNotIn("Cruiser_Mk_IV_turret_01_ANM", [t[0] for t in tex_stock_anm])

            # include_skins_chassis includes only that skin's chassis
            tex_skin_ch = wot_discovery.resolve_tank_textures(
                tmp, "british", "GB59_Cruiser_Mk_IV", include_skins_chassis=["Test_3DSt", "Unused"], equipped=["Test_3DSt"]
            )
            self.assertIn("_skins/Test_3DSt/chassis_01_AM", [t[0] for t in tex_skin_ch])
            self.assertNotIn("Cruiser_Mk_IV_chassis_01_AM", [t[0] for t in tex_skin_ch])

            # Even with chassis enabled, no snapshot means no optional styles.
            tex_all_ch = wot_discovery.resolve_tank_textures(
                tmp, "british", "GB59_Cruiser_Mk_IV", include_chassis=True
            )
            self.assertIn("Cruiser_Mk_IV_chassis_01_AM", [t[0] for t in tex_all_ch])
            self.assertFalse(any(t[0].startswith("_skin") for t in tex_all_ch))
            switched = wot_discovery.resolve_tank_textures(
                tmp, "british", "GB59_Cruiser_Mk_IV", include_chassis=True, equipped=["Unused"]
            )
            self.assertEqual([t[0] for t in switched if t[0].startswith("_skin")],
                             ["_skin/Unused/chassis_01_AM", "_skin/Unused/turret_AM"])

            # The package builder follows the snapshot, even with old chassis picks.
            tank = {"key": "cruiser", "vehicle_dir": entry["vehicle_dir"], "nation": "british",
                    "include_skins_chassis": ["Unused", "Test_3DSt"]}
            snapshot = {"vehicles": [{"vehicle_dir": entry["vehicle_dir"],
                                      "styles": [{"models_set": "TEST_3DST"}]}]}
            with mock.patch("unified.garage_sync.reader.load_garage_snapshot", return_value=snapshot):
                spec = texture_dds_pipeline.resolve_active_tank_specs({"tanks": [tank]}, tmp)["cruiser"]
            self.assertEqual([t[0] for t in spec["textures"] if t[0].startswith("_skin")],
                             ["_skins/Test_3DSt/chassis_01_AM", "_skins/Test_3DSt/leafs_AM"])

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

            # A missing config.json is created with no tanks; add two, modify & reload
            cfg_path = os.path.join(tmp, "config.json")
            cfg = wot_discovery.load_config(cfg_path)
            self.assertTrue(os.path.isfile(cfg_path))
            self.assertEqual(cfg["tanks"], [])

            cfg["game_dir"] = game_dir
            cfg["include_camos"] = False
            cfg["tanks"] = [
                {"key": "cruiser_iv", "wotmod": "wotgim_tank_cruiser_iv.wotmod", "nation": "british",
                 "vehicle_dir": "GB59_Cruiser_Mk_IV", "enabled": True},
                {"key": "felice", "wotmod": "wotgim_tank_felice.wotmod", "nation": "italy",
                 "vehicle_dir": "It35_Felice", "enabled": False},
            ]
            cfg["profile"] = "enthusiast"  # not whatever this PC's graphics card suggests
            wot_discovery.save_config(cfg, cfg_path)
            reloaded = wot_discovery.load_config(cfg_path)
            self.assertEqual(reloaded["game_dir"], game_dir)
            self.assertFalse(reloaded["include_camos"])

            # Pre-create wotgim_tank_cruiser_iv.wotmod in out_dir and a stale disabled mod in mods/2.4.3.0
            wot_common.write_wotmod_stored(os.path.join(out_dir, "wotgim_tank_cruiser_iv.wotmod"), {"res/a.txt": b"ok"},
                                           meta={"id": wot_common.tank_meta_id("cruiser_iv")})
            wot_common.write_wotmod_stored(os.path.join(mods_243, "wotgim_tank_felice.wotmod"), {"res/old.txt": b"old"},
                                           meta={"id": wot_common.tank_meta_id("felice")})
            # A foreign package under a legacy name is not ours and must survive the cleanup.
            foreign = os.path.join(mods_243, wot_common.LEGACY_WOTMODS[0])
            wot_common.write_wotmod_stored(foreign, {"res/x.txt": b"x"}, meta={"id": "someone.else"})

            with mock.patch.object(build_mod, "_ensure_game_closed") as closed:
                res = build_mod.patch_sync(game_dir=game_dir, config=reloaded, out_dir=out_dir)
            closed.assert_called()
            self.assertEqual(res["version"], "2.4.3.0")
            self.assertTrue(os.path.isfile(os.path.join(mods_243, wot_common.STREAMING_WOTMOD)))
            self.assertTrue(os.path.isfile(os.path.join(mods_243, "wotgim_tank_cruiser_iv.wotmod")))
            self.assertFalse(os.path.isfile(os.path.join(mods_243, "wotgim_tank_felice.wotmod")))
            self.assertTrue(os.path.isfile(foreign))


class TestHwCompute(unittest.TestCase):
    def test_non_hybrid_cpu_gets_lower_priority_without_pinning(self):
        k32 = mock.MagicMock()
        topo = {"hybrid": False, "e_core_mask": 0xFFF}
        with mock.patch.object(hw_compute.sys, "platform", "win32"), \
                mock.patch.object(hw_compute, "detect_cpu_topology", return_value=topo), \
                mock.patch.object(hw_compute, "get_kernel32", return_value=k32):
            self.assertTrue(hw_compute.pin_current_thread_ecores(True))
        k32.SetThreadPriority.assert_called_once()
        k32.SetThreadAffinityMask.assert_not_called()

    def test_detect_cpu_topology_and_e_core_mask(self):
        topo = hw_compute.detect_cpu_topology()
        for key in ("hybrid", "e_cores", "p_cores", "e_core_mask", "total_cores", "recommended_workers"):
            self.assertIn(key, topo)
        self.assertGreater(topo["total_cores"], 0)
        self.assertGreater(topo["e_core_mask"], 0)
        self.assertGreaterEqual(topo["recommended_workers"], 2)
        if topo["hybrid"]:
            expected_mask = sum(1 << c for c in topo["e_cores"])
            self.assertEqual(topo["e_core_mask"], expected_mask)
            self.assertTrue(set(topo["e_cores"]).isdisjoint(set(topo["p_cores"])))




class TestModelMergingAndParallelBuild(unittest.TestCase):
    def test_list_installed_models_only_onnx(self):
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            for name in ("b.onnx", "a.onnx", "ignore.bin", "ignore.xml"):
                Path(tmp, name).write_bytes(b"x")
            with mock.patch("textures.scripts.dml_upscaler.ONNX_MODELS_DIR", tmp):
                self.assertEqual(wot_discovery.list_installed_models(), ["a", "b"])

    @unittest.skipUnless(os.path.isfile(build_mod.DEFAULT_TEXCONV), "needs tools/texconv.exe")
    def test_parallel_build_texture_wotmod_mocked(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = os.path.join(tmp, "MOD")
            cache_dir = os.path.join(tmp, "cache")
            os.makedirs(out_dir, exist_ok=True)
            os.makedirs(cache_dir, exist_ok=True)

            spec = {
                "key": "mock_tank",
                "wotmod": "wotgim_tank_mock_tank.wotmod",
                "nation": "british",
                "vehicle_dir": "GB99_Mock",
                "textures": [
                    ("Mock_hull_01_AM", "dummy.pkg", 8, 8, 16, 16, "DXT1", "AM"),
                    ("Mock_turret_01_ANM", "dummy.pkg", 8, 8, 16, 16, "DXT5", "ANM"),
                ],
            }
            package_dir = os.path.join(tmp, "res", "packages")
            os.makedirs(package_dir)
            with zipfile.ZipFile(os.path.join(package_dir, "dummy.pkg"), "w") as archive:
                for item in spec["textures"]:
                    archive.writestr(f"vehicles/british/GB99_Mock/{item[0]}_hd.dds", b"fixture")
            events = []

            def fake_get_source(**kwargs):
                return Image.new("RGBA", (kwargs["target_w"], kwargs["target_h"]), (100, 150, 200, 255))

            def fake_texconv(im, fourcc, mips_arg, texconv_path, work_dir, tag, wrap=False, e_cores_only=True, uniform=False):
                w, h = im.size
                mips = 5  # 16 -> 8 -> 4 -> 2 -> 1
                total = sum(wot_common.calc_dxt_mip_size(max(1, w >> i), max(1, h >> i), fourcc) for i in range(mips))
                return b"\xaa" * total

            with (
                mock.patch.object(texture_tank_packer, "get_source_rgba", side_effect=fake_get_source),
                mock.patch.object(texture_dds_pipeline, "_texconv_encode", side_effect=fake_texconv),
                mock.patch.object(texture_tank_packer, "pin_current_thread_ecores", return_value=True) as m_pin,
            ):
                wotmod_path = build_mod.build_texture_wotmod(
                    tank_key="mock_tank",
                    game_dir=tmp,
                    out_dir=out_dir,
                    cache_dir=cache_dir,
                    tank_spec=spec,
                    progress_cb=events.append,
                    e_cores_only=True,
                    cpu_workers=2,
                )

            self.assertTrue(os.path.isfile(wotmod_path))
            self.assertGreaterEqual(m_pin.call_count, 2)
            self.assertEqual([e["current"] for e in events if e["phase"] == "texture"], [1, 2])
            with zipfile.ZipFile(wotmod_path, "r") as zf:
                names = set(zf.namelist())
                for info in zf.infolist():
                    self.assertEqual(info.compress_type, zipfile.ZIP_STORED)
                self.assertIn("res/vehicles/british/GB99_Mock/Mock_hull_01_AM_hd.dds", names)
                self.assertIn("res/vehicles/british/GB99_Mock/Mock_hull_01_AM.dds", names)
                self.assertIn("res/vehicles/british/GB99_Mock/Mock_turret_01_ANM_hd.dds", names)
                self.assertIn("res/vehicles/british/GB99_Mock/Mock_turret_01_ANM.dds", names)


if __name__ == "__main__":
    unittest.main()
