import io
import json
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "textures" / "scripts"))
sys.path.insert(0, str(ROOT / "unified"))

import build_mod  # noqa: E402
import map_textures  # noqa: E402
import unified_core as core  # noqa: E402
import web_gui  # noqa: E402
import wot_common  # noqa: E402
import wot_discovery  # noqa: E402


def _make_bwst(strings: list[str]) -> bytes:
    blob_parts: list[bytes] = []
    entries: list[tuple[int, int, int]] = []
    offset = 0
    for idx, s in enumerate(strings):
        raw = s.encode("utf-8")
        entries.append((idx + 1, offset, len(raw)))
        blob_parts.append(raw)
        offset += len(raw)
    blob = b"".join(blob_parts)
    bwst = bytearray()
    bwst += struct.pack("<II", 12, len(entries))
    for h, soff, slen in entries:
        bwst += struct.pack("<III", h, soff, slen)
    bwst += struct.pack("<I", len(blob)) + blob
    bwtb = bytearray()
    bwtb += struct.pack("<4sIQII", b"BWTB", 1, 48, 0, 1)
    bwtb += struct.pack("<4sIQQ", b"BWST", 2, 48, len(bwst))
    bwtb += bwst
    return bytes(bwtb)


def _make_atlas_processed(width: int, height: int, slots: list[tuple[int, int, int, int, str]]) -> bytes:
    out = [struct.pack("<4I", 1, width, height, 1)]
    for x0, x1, y0, y1, path in slots:
        out.append(struct.pack("<4I", x0, x1, y0, y1))
        out.append(path.encode("ascii") + b"\x00")
    return b"".join(out)


def _dds_bytes(width: int, height: int, mips: int = 1, fourcc: str = "DXT5", payload_byte: int = 0x55) -> bytes:
    hdr = wot_common.build_dds_header(width, height, mips, fourcc)
    body = b"".join(
        bytes([payload_byte]) * wot_common.calc_dxt_mip_size(max(1, width >> lvl), max(1, height >> lvl), fourcc)
        for lvl in range(mips)
    )
    return hdr + body


class TestMapDiscoveryAndAtlas(unittest.TestCase):
    def test_bwst_and_atlas_binary_parsers(self):
        strings = ["content/Environment/00_Atlases/rock_AM.atlas", "vegetation/Broadleaves/Birch/Birch.srt"]
        self.assertEqual(wot_discovery.parse_bwst_strings(_make_bwst(strings)), strings)
        self.assertEqual(wot_discovery.parse_bwst_strings(b"not-bwtb"), [])

        raw_atlas = _make_atlas_processed(1024, 1024, [
            (0, 512, 0, 512, "content/Environment/00_Tiles/Rock_01_AM.png"),
            (512, 1024, 0, 512, "content/Environment/00_Tiles/Rock_02_AM.png"),
        ])
        parsed = wot_discovery.parse_atlas_processed(raw_atlas)
        self.assertIsNotNone(parsed)
        self.assertEqual((parsed["width"], parsed["height"]), (1024, 1024))
        self.assertEqual(len(parsed["slots"]), 2)

        scaled_2x = wot_discovery.scale_atlas_processed(raw_atlas, 2)
        p2 = wot_discovery.parse_atlas_processed(scaled_2x)
        self.assertEqual((p2["width"], p2["height"]), (2048, 2048))
        self.assertEqual((p2["slots"][1]["x0"], p2["slots"][1]["x1"]), (1024, 2048))

        with self.assertRaises(ValueError):
            wot_discovery.scale_atlas_processed(raw_atlas, 3)

    def test_full_graph_discovery_and_atlas_build_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "game"
            pkgs = game / "res" / "packages"
            pkgs.mkdir(parents=True)

            atlas_entry = "content/Environment/00_Atlases/hd_env_rock_atlas_AM.atlas_processed"
            rock1_hd = "content/Environment/00_Tiles/Rock_01_AM_hd.dds"
            rock1_sd = "content/Environment/00_Tiles/Rock_01_AM.dds"
            rock2_hd = "content/Environment/00_Tiles/Rock_02_AM_hd.dds"
            rock2_sd = "content/Environment/00_Tiles/Rock_02_AM.dds"
            birch_hd = "vegetation/Broadleaves/Birch/Birch_AM_hd.dds"
            birch_sd = "vegetation/Broadleaves/Birch/Birch_AM.dds"
            bark = "vegetation/Broadleaves/Birch/Birch_Bark_AM.dds"
            bark_normal = "vegetation/Broadleaves/Birch/Birch_Bark_NM.dds"
            shrub_bark = "vegetation/Broadleaves/Shrubs/Bush_Wild/Bush_Wild_Bark_AM.dds"
            grass = "vegetation/Grass/Tundra/Tundra_AM.dds"
            prop_bam = "content/Buildings/Prop/Prop_BAM.dds"
            bld_am2 = "content/Buildings/House/House_AM2.dds"
            prefab_am = "content/Decor/Flag/Flag_AM.dds"

            atlas_bin = _make_atlas_processed(1024, 512, [
                (0, 512, 0, 512, "content/Environment/00_Tiles/Rock_01_AM.png"),
                (512, 1024, 0, 512, "content/Environment/00_Tiles/Rock_02_AM.png"),
            ])

            with zipfile.ZipFile(pkgs / "63_tundra.pkg", "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("spaces/63_tundra/space.bin", _make_bwst([
                    "content/Environment/00_Atlases/hd_env_rock_atlas_AM.atlas",
                    "vegetation/Broadleaves/Birch/Birch.srt",
                    shrub_bark,
                    grass,
                    "content/Buildings/Prop/Prop.model",
                    "content/CGFPrefabs/Flag.prefab",
                ]))

            with zipfile.ZipFile(pkgs / "shared_content-part1.pkg", "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr(atlas_entry, atlas_bin)
                zf.writestr("vegetation/Broadleaves/Birch/Birch.srt",
                            b"header\x00Birch_AM.tga\x00Birch_Bark_AM.tga\x00Birch_Bark_NM.tga\x00")
                for entry in (bark, bark_normal, shrub_bark, grass):
                    zf.writestr(entry, _dds_bytes(128, 128, 8))
                zf.writestr("content/Buildings/Prop/Prop.model", b"<nodefullVisual>content/Buildings/Prop/Prop</nodefullVisual>")
                zf.writestr("content/Buildings/Prop/Prop.visual_processed",
                            b"content/Buildings/Prop/Prop_BAM.dds\x00content/Buildings/House/House_AM2.dds\x00")
                zf.writestr("content/CGFPrefabs/Flag.prefab", b"content/Decor/Flag/Flag_AM.dds")
                zf.writestr(rock1_sd, _dds_bytes(256, 256, 9, "DXT5", 0x11))
                zf.writestr(rock2_sd, _dds_bytes(256, 256, 9, "DXT5", 0x22))
                zf.writestr(birch_sd, _dds_bytes(128, 128, 8, "DXT5", 0x33))
                zf.writestr(prop_bam, _dds_bytes(128, 128, 8, "DXT1", 0x44))
                zf.writestr(bld_am2, _dds_bytes(128, 128, 8, "DXT1", 0x55))
                zf.writestr(prefab_am, _dds_bytes(128, 128, 8, "DXT5", 0x66))

            with zipfile.ZipFile(pkgs / "shared_content_hd-part1.pkg", "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr(rock1_hd, _dds_bytes(512, 512, 1, "DXT5", 0x77))
                zf.writestr(rock2_hd, _dds_bytes(512, 512, 1, "DXT5", 0x88))
                zf.writestr(birch_hd, _dds_bytes(256, 256, 1, "DXT5", 0x99))

            catalog = wot_discovery.scan_map_albedo(str(game), "63_tundra", force=True)
            for expected in (rock1_hd, rock2_hd, birch_hd, prop_bam, bld_am2, prefab_am):
                self.assertIn(expected, catalog)
            self.assertEqual(catalog[rock1_hd]["category"], "rocks_cliffs")
            self.assertEqual(catalog[birch_hd]["category"], "vegetation")
            self.assertEqual(catalog[prop_bam]["category"], "buildings")
            self.assertEqual(catalog[prefab_am]["category"], "environment")

            # Selecting one atlas tile expands to include its coupled sibling.
            expanded = wot_discovery.expand_map_atlas_selection(catalog, {rock1_hd}, "63_tundra")
            self.assertEqual(expanded, {rock1_hd, rock2_hd})

            eligible = wot_discovery.eligible_map_textures(catalog, "63_tundra", 2)
            self.assertEqual(set(eligible), {rock1_hd, rock2_hd, bark, bark_normal, prop_bam, bld_am2, prefab_am})
            for entry in (birch_hd, shrub_bark, grass):
                self.assertIn("small vegetation", wot_discovery.map_albedo_blocker(catalog[entry]))
            old_selection = [grass, birch_hd, bark, bark_normal, shrub_bark]
            configured = core.get_configured_maps({"maps": [{"map_id": "63_tundra", "textures": old_selection}]})
            self.assertEqual(configured[0]["textures"], [bark, bark_normal])
            legacy = core.get_configured_maps({"karelia_textures": old_selection})
            self.assertEqual(legacy[0]["textures"], [bark, bark_normal])

            # Build with only rock1_hd passed — build_map_selection auto-expands rock2_hd and patches .atlas_processed.
            out_wotmod = root / "out" / "tundra_albedo.wotmod"
            tundra_spec = wot_discovery.make_map_spec("63_tundra")

            def _fake_extract(_pkgs, _pkg, entries, *_a, **_kw):
                with zipfile.ZipFile(_pkg) as zf:
                    h = wot_common.parse_dds_header(zf.read(entries[0])[:128])
                return Image.new("RGBA", (h["width"], h["height"]), (10, 20, 30, 255))

            def _fake_encode(im, fourcc, _mips, *_a, **_kw):
                buf = io.BytesIO()
                im.save(buf, format="DDS", pixel_format="DXT5" if fourcc == "DXT5" else "DXT1")
                return buf.getvalue()

            with (
                mock.patch.object(map_textures, "DEFAULT_MAP_CACHE_DIR", str(root / "cache")),
                mock.patch.object(map_textures, "_extract_pkg_dds_as_rgba", side_effect=_fake_extract),
                mock.patch.object(map_textures, "_upscale_rgb", side_effect=lambda rgb, *_a, **_kw: rgb.resize((rgb.width * 4, rgb.height * 4))),
                mock.patch.object(map_textures, "_texconv_encode", side_effect=_fake_encode),
            ):
                map_textures.build_map_selection(
                    str(game), tundra_spec, [catalog[rock1_hd]], 2, None, None, output_path=str(out_wotmod),
                )

            ok, detail = map_textures.validate_map_build(str(game), tundra_spec, str(out_wotmod), verify_members=True)
            self.assertTrue(ok, detail)
            manifest = map_textures.read_map_manifest(str(out_wotmod))
            self.assertEqual(manifest["atlases"][atlas_entry]["factor"], 2)
            with zipfile.ZipFile(out_wotmod) as zf:
                built_atlas = wot_discovery.parse_atlas_processed(zf.read(f"res/{atlas_entry}"))
                self.assertEqual((built_atlas["width"], built_atlas["height"]), (2048, 1024))

    def test_map_build_uses_independent_normal_scale(self):
        map_id = "63_tundra"
        albedo = "content/Buildings/Wall_AM.dds"
        normal_sd = "content/Buildings/Wall_ANM.dds"
        normal_hd = "content/Buildings/Wall_ANM_hd.dds"
        config = {"maps": [{"map_id": map_id, "scale": 2}], "defaults": {"map_normal_scale": 4}}
        spec = core.get_configured_maps(config)[0]
        self.assertEqual((spec["scale"], spec["normal_scale"]), (2, 4))
        self.assertNotIn("normal_scale", core.serialize_maps_for_config([spec])[0])
        self.assertEqual(core.serialize_maps_for_config([{**spec, "normal_scale_override": 2}])[0]["normal_scale"], 2)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            packages = root / "res" / "packages"
            packages.mkdir(parents=True)
            out = root / spec["wotmod"]
            with zipfile.ZipFile(packages / f"{map_id}.pkg", "w") as archive:
                archive.writestr(albedo, _dds_bytes(32, 32, 6))
                archive.writestr(normal_sd, _dds_bytes(16, 16, 5))
                archive.writestr(normal_hd, _dds_bytes(32, 32))

            catalog = wot_discovery.scan_map_albedo(tmp, map_id)
            spec["textures"] = [albedo, normal_hd]
            self.assertEqual(set(catalog), set(spec["textures"]))
            self.assertTrue(wot_discovery.is_map_normal(normal_hd))
            self.assertFalse(wot_discovery.is_map_normal("maps/decals_pbs/wall_nm.dds"))

            def encode(image, fmt, mips, *_args, uniform=False, **_kwargs):
                if uniform:
                    return _dds_bytes(*image.size, int(mips), fmt)
                output = io.BytesIO()
                image.save(output, format="DDS", pixel_format=fmt)
                return output.getvalue()

            with (
                mock.patch.object(map_textures, "DEFAULT_MAP_CACHE_DIR", str(root / "cache")),
                mock.patch.object(map_textures, "_extract_pkg_dds_as_rgba",
                                  return_value=Image.new("RGBA", (32, 32), (0, 128, 0, 255))),
                mock.patch.object(map_textures, "_upscale_rgb", side_effect=lambda rgb, *_a, **_kw: rgb),
                mock.patch.object(map_textures, "_normal_map_model", return_value="lanczos"),
                mock.patch.object(map_textures, "_texconv_encode", side_effect=encode),
            ):
                map_textures.build_map_selection(tmp, spec, list(catalog.values()), 2, None, None, output_path=out)

            self.assertEqual(map_textures.read_map_manifest(out)["normal_scale"], 4)
            ok, detail = map_textures.validate_map_build(tmp, spec, out, verify_members=True)
            self.assertTrue(ok, detail)
            with zipfile.ZipFile(out) as archive:
                for entry, size in ((albedo, 64), (normal_hd, 128), (normal_sd, 64)):
                    with self.subTest(entry=entry):
                        info = map_textures.checked_dds(archive.read(f"res/{entry}"))
                        self.assertEqual((info["width"], info["height"]), (size, size))

    def test_merged_maps_atlas_factor_safety(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            atlas_entry = "res/content/Environment/00_Atlases/rock_AM.atlas_processed"
            vanilla_atlas = _make_atlas_processed(1024, 512, [
                (0, 512, 0, 512, "content/Environment/00_Tiles/A_AM.png"),
                (512, 1024, 0, 512, "content/Environment/00_Tiles/B_AM.png"),
            ])
            # Map 1 built at 2x (both A and B are 1024x1024)
            m1 = root / "m1.wotmod"
            with zipfile.ZipFile(m1, "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("meta.xml", map_textures._map_metadata(
                    {"key": "m1", "map_id": "01_m1", "name": "M1"}, 2, {"a": {}}, False,
                    atlases={"content/Environment/00_Atlases/rock_AM.atlas_processed": {"sha256": "0", "factor": 2}},
                ))
                zf.writestr("res/content/Environment/00_Tiles/A_AM_hd.dds", _dds_bytes(1024, 1024, 1, "DXT5"))
                zf.writestr("res/content/Environment/00_Tiles/B_AM_hd.dds", _dds_bytes(1024, 1024, 1, "DXT5"))
                zf.writestr(atlas_entry, wot_discovery.scale_atlas_processed(vanilla_atlas, 2))

            # Map 2 built only tile A at 4x (2048x2048) without B — merged atlas MUST stay 2x!
            m2 = root / "m2.wotmod"
            with zipfile.ZipFile(m2, "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("meta.xml", map_textures._map_metadata(
                    {"key": "m2", "map_id": "02_m2", "name": "M2"}, 4, {"a": {}}, False,
                    atlases={"content/Environment/00_Atlases/rock_AM.atlas_processed": {"sha256": "0", "factor": 4}},
                ))
                zf.writestr("res/content/Environment/00_Tiles/A_AM_hd.dds", _dds_bytes(2048, 2048, 1, "DXT5"))
                zf.writestr(atlas_entry, wot_discovery.scale_atlas_processed(vanilla_atlas, 4))

            merged = root / "merged.wotmod"
            core._write_merged_maps_wotmod(str(merged), [
                ("m1", str(m1), {"name": "M1"}),
                ("m2", str(m2), {"name": "M2"}),
            ])
            with zipfile.ZipFile(merged) as zf:
                p = wot_discovery.parse_atlas_processed(zf.read(atlas_entry))
                self.assertEqual((p["width"], p["height"]), (2048, 1024))

            # Now give Map 2 tile B at 4x as well — merged atlas upgrades to 4x!
            with zipfile.ZipFile(m2, "a", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("res/content/Environment/00_Tiles/B_AM_hd.dds", _dds_bytes(2048, 2048, 1, "DXT5"))
            core._write_merged_maps_wotmod(str(merged), [
                ("m1", str(m1), {"name": "M1"}),
                ("m2", str(m2), {"name": "M2"}),
            ])
            with zipfile.ZipFile(merged) as zf:
                p = wot_discovery.parse_atlas_processed(zf.read(atlas_entry))
                self.assertEqual((p["width"], p["height"]), (4096, 2048))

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
                "shadows": {"dynamic_shadows": False, "water_effects": False, "terrain_visuals": False},
            }
            core.build_unified_core_wotmod(str(game), cfg, str(out_dir))
            with zipfile.ZipFile(out_dir / core.CORE_WOTMOD) as zf:
                patched = wot_common.decode_packed_xml(zf.read("res/system/data/texture_detail_levels.xml"))
            veg = next(c for c in patched.children if c.name == "directory" and wot_common.bw_path_matches(c, "vegetation"))
            self.assertEqual(veg.children[1].find_value("lodMode"), 0)
            cont = next(c for c in patched.children if c.name == "directory" and wot_common.bw_path_matches(c, "content"))
            self.assertEqual(cont.children[1].find_value("lodMode"), 0)

    def test_web_api_map_add_autoselect_cache_preview_and_build_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "game"
            pkgs = game / "res" / "packages"
            mods = game / "mods" / "1"
            pkgs.mkdir(parents=True)
            mods.mkdir(parents=True)
            (game / "paths.xml").write_text("<root><Paths><Path>res/packages</Path></Paths></root>", encoding="utf-8")
            (game / "res" / "engine_config.xml").write_bytes(b"")
            (game / "res" / "streaming_config.xml").write_bytes(b"")

            tex = "content/Buildings/Wall_AM.dds"
            with zipfile.ZipFile(pkgs / "02_malinovka.pkg", "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("spaces/02_malinovka/space.bin", _make_bwst([tex]))
                zf.writestr(tex, _dds_bytes(256, 256, 9, "DXT5"))

            map_cache = root / "cache" / "maps"
            map_cache.mkdir(parents=True)
            cached_png = map_cache / f"Wall_AM_0123456789ab_{map_textures.MODEL}_1024x1024.png"
            Image.new("RGB", (1024, 1024), (20, 40, 60)).save(cached_png, format="PNG")

            cfg_path = root / "config.json"
            cfg_path.write_text(json.dumps({
                "game_dir": str(game),
                "profile": "enthusiast",
                "am_model": map_textures.MODEL,
                "tanks": [],
                "maps": [],
            }), encoding="utf-8")

            with (
                mock.patch.object(web_gui, "DEFAULT_OUT_DIR", str(root / "out")),
                mock.patch.object(web_gui, "DEFAULT_MAP_CACHE_DIR", str(map_cache)),
                mock.patch.object(map_textures, "DEFAULT_MAP_CACHE_DIR", str(map_cache)),
            ):
                server, port = web_gui.start_server(port=0, config_path=str(cfg_path))
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    base = f"http://127.0.0.1:{port}"
                    with urllib.request.urlopen(f"{base}/api/session", timeout=5) as sresp:
                        token = json.load(sresp)["token"]
                    hdrs = {"Content-Type": "application/json", "X-Session-Token": token}

                    req = urllib.request.Request(
                        f"{base}/api/maps/add",
                        data=json.dumps({"map_id": "02_malinovka"}).encode(),
                        headers=hdrs,
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        added = json.load(resp)["map"]
                    self.assertEqual(added["textures"], [tex])

                    with urllib.request.urlopen(f"{base}/api/map-albedo?map=malinovka&rescan=1", timeout=10) as resp:
                        cat = json.load(resp)
                    self.assertEqual(cat["eligible_count"], 1)
                    self.assertEqual(cat["textures"][0]["category"], "buildings")
                    self.assertEqual(cat["textures"][0]["cache_file"], cached_png.name)

                    with urllib.request.urlopen(f"{base}/api/preview?scope=maps&file={cached_png.name}&full=1", timeout=10) as resp:
                        self.assertEqual(resp.status, 200)
                        with Image.open(io.BytesIO(resp.read())) as im:
                            self.assertEqual(im.size, (1024, 1024))

                    events = []

                    def _sync_start(_label, _fn, **kwargs):
                        subjobs = kwargs.get("subjobs") or []
                        for _lbl, _tgt, subfn, *_rest in subjobs:
                            events.append(_lbl)
                            subfn(lambda *_a: None, threading.Event())
                        return True

                    with (
                        mock.patch.object(web_gui.JobManager, "start", side_effect=_sync_start),
                        mock.patch.object(web_gui, "build_map_selection", side_effect=lambda *a, **kw: events.append("built")),
                        mock.patch.object(web_gui, "install_map_package", return_value={"ok": True}) as inst_mock,
                    ):
                        req = urllib.request.Request(
                            f"{base}/api/actions/build",
                            data=json.dumps({"target": "map:malinovka", "install": True}).encode(),
                            headers=hdrs,
                            method="POST",
                        )
                        with urllib.request.urlopen(req, timeout=10) as resp:
                            self.assertEqual(resp.status, 202)
                        self.assertTrue(inst_mock.called)
                        self.assertIn("built", events)

                    # Verify _classify_tank_texture and /api/tank-textures part/skin enrichment
                    self.assertEqual(web_gui._classify_tank_texture("Hull_01_AM"), ("hull", "Hull", None))
                    self.assertEqual(
                        web_gui._classify_tank_texture("_skin/BPXVI_3Dst/Turret_01_ANM"),
                        ("turret", "Turret", "BPXVI_3Dst"),
                    )
                    with mock.patch.object(
                        web_gui,
                        "resolve_tank_textures",
                        return_value=[
                            ("Hull_01_AM", "vehicles_hd.pkg", 512, 512, 2048, 2048, "DXT5", "AM"),
                            ("_skin/MyStyle/Gun_01_ANM", "vehicles_hd.pkg", 512, 512, 1024, 1024, "DXT5", "ANM"),
                        ],
                    ):
                        with urllib.request.urlopen(
                            f"{base}/api/tank-textures?nation=german&vehicle_dir=G73_E50_Ausf_M",
                            timeout=10,
                        ) as resp:
                            tt = json.load(resp)
                    self.assertEqual(tt["skin_dirs"], ["MyStyle"])
                    self.assertEqual(tt["textures"][0]["part"], "hull")
                    self.assertIsNone(tt["textures"][0]["skin"])
                    self.assertEqual(tt["textures"][1]["part"], "gun")
                    self.assertEqual(tt["textures"][1]["skin"], "MyStyle")
                finally:
                    server.shutdown()
                    server.server_close()

    def test_multipart_non_zip64_map_sharding_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "game"
            out = root / "out"
            mods = game / "mods" / "1"
            mods.mkdir(parents=True)
            out.mkdir(parents=True)

            karelia = wot_discovery.make_map_spec("01_karelia")
            tundra = wot_discovery.make_map_spec("63_tundra")
            atlas_entry = "res/content/Environment/00_Atlases/rock_AM.atlas_processed"
            vanilla_atlas = _make_atlas_processed(1024, 512, [
                (0, 512, 0, 512, "content/Environment/00_Tiles/A_AM.png"),
                (512, 1024, 0, 512, "content/Environment/00_Tiles/B_AM.png"),
            ])

            with zipfile.ZipFile(out / karelia["wotmod"], "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("meta.xml", map_textures._map_metadata(karelia, 2, {"a": {}}, False))
                zf.writestr("res/maps/k1.dds", b"A" * 1200)
                zf.writestr("res/maps/k2.dds", b"B" * 1200)

            with zipfile.ZipFile(out / tundra["wotmod"], "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("meta.xml", map_textures._map_metadata(
                    tundra, 2, {"a": {}}, False,
                    atlases={"content/Environment/00_Atlases/rock_AM.atlas_processed": {"sha256": "0", "factor": 2}},
                ))
                zf.writestr("res/content/Environment/00_Tiles/A_AM_hd.dds", _dds_bytes(1024, 1024, 1, "DXT5"))
                zf.writestr("res/content/Environment/00_Tiles/B_AM_hd.dds", _dds_bytes(1024, 1024, 1, "DXT5"))
                zf.writestr(atlas_entry, wot_discovery.scale_atlas_processed(vanilla_atlas, 2))
                zf.writestr("res/maps/t1.dds", b"C" * 1200)

            with (
                mock.patch.object(core, "MAX_WOTMOD_PART_BYTES", 8000),
                mock.patch.object(core, "detect_client_paths", return_value={"valid": True, "mods_dir": str(mods)}),
                mock.patch.object(core, "validate_map_build", return_value=(True, "valid")),
            ):
                # Installing Karelia alone fits in 1 part
                st_k = core.install_map_package(str(game), str(out), karelia)
                self.assertTrue(st_k["installed"])
                self.assertTrue((mods / core.MAPS_ALBEDO_WOTMOD).is_file())
                self.assertFalse((mods / "maps_albedo-part2.wotmod").exists())

                # Adding Tundra pushes merged size over 8000 bytes -> shards into multiple parts!
                st_t = core.install_map_package(str(game), str(out), tundra)
                self.assertTrue(st_t["installed"])
                self.assertTrue(st_t["ok"])
                part1 = mods / core.MAPS_ALBEDO_WOTMOD
                part2 = mods / "maps_albedo-part2.wotmod"
                self.assertTrue(part1.is_file())
                self.assertTrue(part2.is_file())
                self.assertFalse(core._archive_uses_zip64(str(part1)))
                self.assertFalse(core._archive_uses_zip64(str(part2)))

                # Atlas must live in Part 1 and all parts must be ZIP_STORED with disjoint res/ entries
                part_entries = []
                for pp in sorted(mods.glob("maps_albedo*.wotmod")):
                    with zipfile.ZipFile(pp) as zf:
                        self.assertTrue(all(i.compress_type == zipfile.ZIP_STORED for i in zf.infolist()))
                        names = {n for n in zf.namelist() if n.startswith("res/")}
                        part_entries.append(names)
                        if pp == part1:
                            self.assertIn(atlas_entry, names)
                all_res = [n for s in part_entries for n in s]
                self.assertEqual(len(all_res), len(set(all_res)))

                # External edit on Part 2 triggers conflict and refuses removal
                orig_p2 = part2.read_bytes()
                part2.write_bytes(b"tampered")
                self.assertEqual(core.map_package_status(str(game), str(out), tundra)["status"], "conflict")
                with self.assertRaisesRegex(RuntimeError, "unchanged owned"):
                    core.remove_map_package(str(game), str(out), tundra)
                part2.write_bytes(orig_p2)

                # Removing Tundra shrinks back to 1 part and deletes part2+ cleanly
                with mock.patch.object(core, "_save_maps_state", side_effect=OSError("disk error")):
                    with self.assertRaises(OSError):
                        core.remove_map_package(str(game), str(out), tundra)
                # Rollback preserved both parts!
                self.assertTrue(part1.is_file())
                self.assertTrue(part2.is_file())

                st_after = core.remove_map_package(str(game), str(out), tundra)
                self.assertFalse(st_after["installed"])
                self.assertTrue(part1.is_file())
                self.assertFalse(part2.exists())

                # Flagging an existing ZIP64 archive as stale
                with mock.patch.object(core, "_archive_uses_zip64", return_value=True):
                    st_z64 = core.map_package_status(str(game), str(out), karelia)
                    self.assertFalse(st_z64["ok"])
                    self.assertEqual(st_z64["status"], "stale")
                    self.assertIn("ZIP64", st_z64["detail"])

                # Stock restore removes all remaining parts
                with mock.patch.object(core, "_restore_stock_native_files"):
                    res = core.restore_stock(str(game), {"maps": []}, str(out))
                self.assertIn(core.MAPS_ALBEDO_WOTMOD, res["removed_mods"])
                self.assertFalse(part1.exists())

    def test_hybrid_amd_vulkan_and_npu_routing_for_normals(self):
        im = Image.new("RGB", (32, 32), (10, 20, 30))
        vk_out = Image.new("RGB", (128, 128), (11, 22, 33))
        ov_out = Image.new("RGB", (128, 128), (44, 55, 66))
        with (
            mock.patch.object(build_mod, "_should_use_openvino", return_value=True),
            mock.patch.object(build_mod, "_has_realesrgan_model", return_value=True),
            mock.patch.object(build_mod, "_has_non_intel_openvino_gpu", return_value=True),
            mock.patch.object(build_mod, "_has_openvino_npu", return_value=True),
            mock.patch.object(build_mod, "_run_ncnn_locked", return_value=vk_out) as ncnn_mock,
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

    def test_upscaled_top_single_flight_deduplication_and_dxt1_cache_skip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg_path = root / "test.pkg"
            entry = "content/Buildings/Wall_AM.dds"
            with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr(entry, _dds_bytes(8, 8, 4, "DXT1"))

            cache_dir = root / "cache"
            work_a = root / "work_a"
            work_b = root / "work_b"
            work_a.mkdir()
            work_b.mkdir()
            upscale_calls = 0
            calls_lock = threading.Lock()

            def _slow_upscale(rgb_im, *_a, **_kw):
                nonlocal upscale_calls
                with calls_lock:
                    upscale_calls += 1
                time.sleep(0.05)
                return Image.new("RGB", (rgb_im.width * 4, rgb_im.height * 4), (90, 120, 150))

            def _fake_texconv(im, fourcc, mips_arg, *_a, include_header=False, **_kw):
                data = _dds_bytes(im.width, im.height, int(mips_arg), fourcc)
                return data if include_header else data[128:]

            with (
                mock.patch.object(map_textures, "_extract_pkg_dds_as_rgba",
                                  return_value=Image.new("RGBA", (8, 8), (10, 20, 30, 255))) as ext_mock,
                mock.patch.object(map_textures, "_upscale_rgb", side_effect=_slow_upscale),
                mock.patch.object(map_textures, "_texconv_encode", side_effect=_fake_texconv),
            ):
                results = []
                with zipfile.ZipFile(pkg_path) as zf1, zipfile.ZipFile(pkg_path) as zf2:
                    t1 = threading.Thread(target=lambda: results.append(
                        map_textures.upscaled_top({"p": zf1}, "p", entry, tmp, str(work_a), "t1", False, scale=2, cache_dir=str(cache_dir))
                    ))
                    t2 = threading.Thread(target=lambda: results.append(
                        map_textures.upscaled_top({"p": zf2}, "p", entry, tmp, str(work_b), "t2", False, scale=2, cache_dir=str(cache_dir))
                    ))
                    t1.start()
                    t2.start()
                    t1.join(timeout=5)
                    t2.join(timeout=5)
                self.assertEqual(len(results), 2)
                self.assertEqual(upscale_calls, 1)
                self.assertEqual(ext_mock.call_count, 1)

            # Subsequent DXT1 cache hit must not decode vanilla DDS at all
            with (
                mock.patch.object(map_textures, "_extract_pkg_dds_as_rgba",
                                  side_effect=AssertionError("DXT1 cache hit should skip vanilla decode")),
                mock.patch.object(map_textures, "_texconv_encode", side_effect=_fake_texconv),
            ):
                with zipfile.ZipFile(pkg_path) as zf:
                    _src, _info, enc, res = map_textures.upscaled_top(
                        {"p": zf}, "p", entry, tmp, str(work_a), "t3", False, scale=2, cache_dir=str(cache_dir)
                    )
                self.assertEqual((res["width"], res["height"]), (16, 16))
                self.assertGreater(len(enc), 128)

    def test_build_map_selection_reuses_unchanged_dds_from_previous_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game = root / "game"
            pkgs = game / "res" / "packages"
            pkgs.mkdir(parents=True)
            t1 = "content/Buildings/A_AM.dds"
            t2 = "content/Buildings/B_AM.dds"
            with zipfile.ZipFile(pkgs / "02_malinovka.pkg", "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("spaces/02_malinovka/space.bin", _make_bwst([t1, t2]))
                zf.writestr(t1, _dds_bytes(8, 8, 4, "DXT1"))
                zf.writestr(t2, _dds_bytes(8, 8, 4, "DXT1"))

            wot_discovery.scan_map_albedo(str(game), "02_malinovka", force=True)
            catalog = wot_discovery.scan_map_albedo(str(game), "02_malinovka")
            map_spec = wot_discovery.make_map_spec("02_malinovka")
            out_path = root / "out" / map_spec["wotmod"]

            built_entries = []

            def _fake_upscaled_top(archives, pkg, entry, *_a, **_kw):
                built_entries.append(entry)
                src = archives[pkg].read(entry)
                info = map_textures.checked_dds(src)
                enc = _dds_bytes(16, 16, 1, "DXT1")
                return src, info, enc, map_textures.checked_dds(enc)

            with mock.patch.object(map_textures, "upscaled_top", side_effect=_fake_upscaled_top):
                map_textures.build_map_selection(
                    str(game), map_spec, [catalog[t1]], 2, None, None, output_path=out_path,
                )
                self.assertEqual(built_entries, [t1])
                built_entries.clear()

                # Add t2 and rebuild: t1 must be reused from out_path without calling upscaled_top!
                map_textures.build_map_selection(
                    str(game), map_spec, [catalog[t1], catalog[t2]], 2, None, None, output_path=out_path,
                )
                self.assertEqual(built_entries, [t2])

            ok, detail = map_textures.validate_map_build(str(game), map_spec, out_path, verify_members=True)
            self.assertTrue(ok, detail)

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
