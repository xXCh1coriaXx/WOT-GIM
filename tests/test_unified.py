"""Unit tests for WoT Unified Mod V1 (unified_core, verify_unified, unified/web_gui)."""

import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from contextlib import closing
from http.client import HTTPConnection
from unittest import mock
from pathlib import Path
from urllib.parse import urlencode

import numpy as np
from PIL import Image

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
UNIFIED_DIR = os.path.join(REPO_ROOT, "unified")
TEXTURES_SCRIPTS = os.path.join(REPO_ROOT, "textures", "scripts")
SHADOWS_DIR = os.path.join(REPO_ROOT, "shadows")
for _p in (TEXTURES_SCRIPTS, SHADOWS_DIR, UNIFIED_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import build_mod  # noqa: E402
import map_textures  # noqa: E402
import ov_upscaler  # noqa: E402
import wot_common  # noqa: E402
import unified_core  # noqa: E402
import verify_unified  # noqa: E402
import wot_discovery  # noqa: E402

# Load the unified web GUI under a stable module name for test patches.
_spec = importlib.util.spec_from_file_location("unified_web_gui", os.path.join(UNIFIED_DIR, "web_gui.py"))
assert _spec and _spec.loader
unified_web_gui = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(unified_web_gui)

def _auth_headers(base):
    with urllib.request.urlopen(f"{base}/api/session", timeout=5) as response:
        token = json.load(response)["token"]
    return {"Content-Type": "application/json", "X-Session-Token": token}


GAME_DIR = os.environ.get("WOT_GAME_DIR", r"c:\Games\World_of_Tanks_EU_(2)")


class TestUnifiedCore(unittest.TestCase):
    @unittest.skipUnless(os.path.isdir(GAME_DIR), f"WoT client not found at {GAME_DIR}")
    def test_build_unified_core_wotmod(self):
        cfg = unified_core.ensure_unified_config()
        cfg = {**cfg, "shadows": dict(unified_core.DEFAULT_SHADOWS_CONFIG)}
        with tempfile.TemporaryDirectory() as tmp:
            res = unified_core.build_unified_core_wotmod(GAME_DIR, cfg, out_dir=tmp)
            wotmod_path = res["path"]
            self.assertTrue(os.path.isfile(wotmod_path))
            self.assertEqual(os.path.basename(wotmod_path), unified_core.CORE_WOTMOD)

            with zipfile.ZipFile(wotmod_path, "r") as zf:
                for info in zf.infolist():
                    self.assertEqual(info.compress_type, zipfile.ZIP_STORED)

                names = set(zf.namelist())
                self.assertIn("meta.xml", names)
                self.assertIn("res/system/data/terrain2.xml", names)
                self.assertIn("res/system/data/texture_detail_levels.xml", names)
                self.assertIn("res/engine_config.xml", names)
                self.assertIn("res/streaming_config.xml", names)
                self.assertIn("res/scripts/item_defs/vehicles/common/trackSlip_effects.xml", names)
                self.assertTrue(any(n.startswith("res/shaders/") for n in names))
                self.assertIn("res/shaders/std_effects/ss_shadows.11.dx11.fxo", names)

                # Verify unified texture_detail_levels.xml has BOTH TankPort's 5 no-split rules AND 4K tank rules + map lodMode=0
                tdl = wot_common.decode_packed_xml(zf.read("res/system/data/texture_detail_levels.xml"))
                c_dir = next(c for c in tdl.children if c.name == "directory" and wot_common.bw_path_matches(c, "content"))
                m_dir = next(c for c in tdl.children if c.name == "directory" and wot_common.bw_path_matches(c, "maps"))
                v_dir = next(c for c in tdl.children if c.name == "directory" and wot_common.bw_path_matches(c, "vehicles"))
                c_pats = {r.find_value("pattern") for r in c_dir.children if r.name == "rule"}
                v_pats = {r.find_value("pattern") for r in v_dir.children if r.name == "rule"}
                for pat in (r".*_LM\.dds", r".*_(POS|ROT)_VAT\.dds", r".*_(GRAD|RAMP)\.dds"):
                    self.assertIn(pat, c_pats)
                for pat in (r".*_(POS|ROT)_VAT\.dds", r".*_(GRAD|RAMP)\.dds"):
                    self.assertIn(pat, v_pats)
                c_catch = next(r for r in c_dir.children if r.name == "rule" and r.find_value("pattern") == ".*")
                m_catch = next(r for r in m_dir.children if r.name == "rule" and r.find_value("pattern") == ".*")
                self.assertEqual(c_catch.find_value("lodMode"), 0)
                self.assertEqual(m_catch.find_value("lodMode"), 0)

                # Verify engine_config.xml & streaming_config.xml
                eng = wot_common.decode_packed_xml(zf.read("res/engine_config.xml"))
                self.assertEqual(eng.find_value("renderer/StreamedTexturePrecache/Mode"), "OFF")
                self.assertEqual(eng.find_value("renderer/maxDetailDistance"), 150)

                strm = wot_common.decode_packed_xml(zf.read("res/streaming_config.xml"))
                self.assertIsNone(strm.find("minScale"))
                self.assertEqual(strm.find_value("flatteningFactor"), 4)
                self.assertEqual(strm.find_value("textures/content"), 4096)

    def test_apply_unified_cleanup_and_zero_vfs_collisions(self):
        with tempfile.TemporaryDirectory() as tmp:
            client_dir = os.path.join(tmp, "client")
            mods_dir = os.path.join(client_dir, "mods", "2.4.2.0")
            out_dir = os.path.join(tmp, "MOD")
            os.makedirs(mods_dir, exist_ok=True)
            os.makedirs(out_dir, exist_ok=True)

            # Seed superseded .wotmods in client mods_dir and out_dir
            for legacy in ("zzz_wot_unified_v1_core.wotmod", "zz_eu_dynamic_tank_shadows.wotmod", "zz_eu_visual_optimizations.wotmod", "zzz_tank_4k_streaming.wotmod", "camos_4k.wotmod"):
                wot_common.write_wotmod_stored(os.path.join(mods_dir, legacy), {"res/dummy.txt": b"old"})
                wot_common.write_wotmod_stored(os.path.join(out_dir, legacy), {"res/dummy.txt": b"old"})

            # Seed one pre-built tank wotmod & wotgim_camos.wotmod in out_dir
            tank_archive = os.path.join(out_dir, "wotgim_tank_cruiser_iv.wotmod")
            am = "res/vehicles/british/GB59_Cruiser_Mk_IV/hull_AM_hd.dds"
            anm = am.replace("_AM_", "_ANM_")
            wot_common.write_wotmod_stored(tank_archive, {am: b"1", anm: b"old"})
            camo = wot_common.CAMO_SPECS[0][0]
            packages = Path(client_dir) / "res" / "packages"
            packages.mkdir(parents=True)
            with zipfile.ZipFile(packages / "shared_content.pkg", "w") as zf:
                zf.writestr(camo, wot_common.build_dds_header(512, 512, 1, "DXT5"))
            signatures = wot_discovery.camo_source_signatures(wot_discovery.resolve_camo_specs(client_dir, {camo}))
            wot_common.write_wotmod_stored(os.path.join(out_dir, wot_common.CAMOS_WOTMOD), {
                f"res/{camo}": b"2",
                "camos-source.json": json.dumps(signatures).encode(),
            })

            cfg = {
                "game_dir": client_dir,
                "profile": "enthusiast",
                "include_camos": True,
                "camo_textures": [camo],
                "tanks": [{"key": "cruiser_iv", "wotmod": "wotgim_tank_cruiser_iv.wotmod", "nation": "british", "vehicle_dir": "GB59_Cruiser_Mk_IV", "enabled": True}],
                "shadows": dict(unified_core.DEFAULT_SHADOWS_CONFIG),
            }

            def _fake_core(game_dir, config, out_dir, progress_cb=None, cancel_event=None):
                p = os.path.join(out_dir, unified_core.CORE_WOTMOD)
                wot_common.write_wotmod_stored(p, {"res/engine_config.xml": b"eng"})
                return {"wotmod": unified_core.CORE_WOTMOD, "path": p, "size": 100, "entries": ["res/engine_config.xml"], "warnings": []}

            spec = {"wotmod": "wotgim_tank_cruiser_iv.wotmod", "nation": "british", "vehicle_dir": "GB59_Cruiser_Mk_IV",
                    "textures": [("hull_AM", "", 1, 1, 2, 2, "DXT1", "AM"),
                                 ("hull_ANM", "", 1, 1, 2, 2, "DXT5", "ANM")]}

            def _fake_tank(**kwargs):
                self.assertEqual([tex[-1] for tex in kwargs["tank_spec"]["textures"]], ["AM", "ANM"])
                wot_common.write_wotmod_stored(tank_archive, {am: b"1", anm: b"2"})
                return tank_archive

            with (
                mock.patch.object(unified_core, "detect_client_paths", return_value={"valid": True, "version": "2.4.2.0", "mods_dir": mods_dir}),
                mock.patch.object(unified_core, "resolve_active_tank_specs", return_value={"cruiser_iv": spec}),
                mock.patch.object(unified_core, "build_unified_core_wotmod", side_effect=_fake_core),
                mock.patch.object(unified_core, "build_texture_wotmod", side_effect=_fake_tank) as build,
            ):
                res = unified_core.apply_unified(client_dir, cfg, out_dir=out_dir, apply_native=False)
            build.assert_called_once()
            with zipfile.ZipFile(os.path.join(mods_dir, "wotgim_tank_cruiser_iv.wotmod")) as deployed:
                self.assertEqual(set(deployed.namelist()), {am, anm})

            self.assertTrue(res["ok"])
            self.assertIn(unified_core.CORE_WOTMOD, res["synced"])
            self.assertTrue(os.path.isfile(os.path.join(mods_dir, unified_core.CORE_WOTMOD)))
            for legacy in ("zzz_wot_unified_v1_core.wotmod", "zz_eu_dynamic_tank_shadows.wotmod", "zz_eu_visual_optimizations.wotmod", "zzz_tank_4k_streaming.wotmod", "camos_4k.wotmod"):
                self.assertFalse(os.path.isfile(os.path.join(mods_dir, legacy)))
                self.assertFalse(os.path.isfile(os.path.join(out_dir, legacy)))

            ok_sync, detail = verify_unified._check_sync_and_collisions(
                out_dir,
                mods_dir,
                {"cruiser_iv": {"wotmod": "wotgim_tank_cruiser_iv.wotmod"}},
                include_camos=True,
            )
            self.assertTrue(ok_sync, detail)


class TestUnifiedWebGUI(unittest.TestCase):
    def test_map_selection_scales_2x_and_4x_never_stretching_small_textures(self):
        def dds(width, height, mips, fill):
            header = wot_common.build_dds_header(width, height, mips, "DXT5")
            size = wot_common.parse_dds_header(header)["expected_size"]
            return header + bytes([fill]) * (size - len(header))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root / "63_tundra.pkg"
            decal = "content/Environment/small_256_AM.dds"
            atlas = "maps/landscape/00_AllTerrain3_tiles/ground_AM.dds"
            space_tex = "spaces/63_tundra/mmap.dds"
            original = dds(256, 256, 9, 18)
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr(decal, original)
            catalog = {
                entry: {"entry": entry, "package": str(package), "width": 256, "height": 256,
                        "format": "DXT5", "mips": 9, "split": False, "low": None}
                for entry in (decal, atlas, space_tex)
            }
            self.assertEqual(wot_discovery.map_albedo_blocker(catalog[decal], "63_tundra"), "")
            self.assertIn("Terrain atlas", wot_discovery.map_albedo_blocker(catalog[atlas], "63_tundra"))
            self.assertIn("Map-wide", wot_discovery.map_albedo_blocker(catalog[space_tex], "63_tundra"))
            decal_record = dict(catalog[decal], entry="maps/decals_pbs/road_AM.dds", width=1024, height=1024)
            self.assertIn("Decal atlas", wot_discovery.map_albedo_blocker(decal_record, "63_tundra"))

            tundra_spec = wot_discovery.make_map_spec("63_tundra")
            for scale, expected_edge in ((2, 512), (4, 1024)):
                added = dds(expected_edge, expected_edge, scale.bit_length() - 1, 33)
                out_archive = root / tundra_spec["wotmod"]
                with (
                    mock.patch.object(map_textures, "DEFAULT_MAP_CACHE_DIR", str(root / "map_cache")),
                    mock.patch.object(map_textures, "scan_map_albedo", return_value=catalog),
                    mock.patch.object(map_textures, "upscaled_top", return_value=(
                        original, wot_common.parse_dds_header(original), added, wot_common.parse_dds_header(added),
                    )) as upscale,
                ):
                    map_textures.build_map_selection(
                        tmp, tundra_spec, [catalog[decal]], scale, None, None,
                        output_path=out_archive, compute_mode="gpu+npu", e_cores_only=False,
                    )
                self.assertEqual(upscale.call_args.args[7], "gpu+npu")
                self.assertEqual(upscale.call_args.args[8], scale)
                self.assertFalse(upscale.call_args.kwargs.get("e_cores_only", True))
                with zipfile.ZipFile(out_archive) as archive:
                    built_info = wot_common.parse_dds_header(archive.read(f"res/{decal}"))
                    self.assertEqual((built_info["width"], built_info["height"]), (expected_edge, expected_edge))
                manifest = map_textures.read_map_manifest(out_archive)
                self.assertEqual(manifest["scale"], scale)
                self.assertEqual(manifest["map_id"], "63_tundra")
                with mock.patch.object(map_textures, "scan_map_albedo", return_value=catalog):
                    self.assertTrue(map_textures.validate_map_build(tmp, tundra_spec, out_archive)[0])

    def test_legacy_karelia_manifest_still_validates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root / "01_karelia.pkg"
            entry = "content/Environment/sample_AM.dds"
            header = wot_common.build_dds_header(128, 128, 1, "DXT5")
            stock = header + b"\x11" * (wot_common.parse_dds_header(header)["expected_size"] - 128)
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr(entry, stock)
            out_header = wot_common.build_dds_header(256, 256, 2, "DXT5")
            out_dds = out_header + b"\x22" * (wot_common.parse_dds_header(out_header)["expected_size"] - 128 - len(stock[128:])) + stock[128:]
            import hashlib
            payload = json.dumps({"version": 1, "scale": 2, "sources": {entry: {entry: hashlib.sha256(stock).hexdigest()}}, "marked": False})
            meta = f'<root><id>local.wotgim.karelia</id><!--WOT G.I.M Karelia build\n{payload}--></root>'.encode("utf-8")
            archive_path = root / "wotgim_map_karelia.wotmod"
            with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_STORED) as archive:
                archive.writestr(f"res/{entry}", out_dds)
                archive.writestr("meta.xml", meta)
            catalog = {entry: {"entry": entry, "package": str(package), "width": 128, "height": 128, "format": "DXT5", "mips": 1, "split": False, "low": None}}
            karelia_spec = wot_discovery.make_map_spec("01_karelia")
            with mock.patch.object(map_textures, "scan_map_albedo", return_value=catalog):
                ok, detail = map_textures.validate_map_build(tmp, karelia_spec, archive_path)
            self.assertTrue(ok, detail)

    def test_closed_preview_connection_does_not_send_second_response(self):
        handler_type = unified_web_gui.make_handler("", unified_web_gui.JobManager())
        handler = handler_type.__new__(handler_type)
        handler.path = "/api/preview?file=preview.png"
        handler.headers = {"Host": "127.0.0.1:8742"}
        handler.server = mock.Mock(server_port=8742)
        handler.request_version = "HTTP/1.1"
        handler.send_response = mock.Mock()
        handler.end_headers = mock.Mock(side_effect=ConnectionResetError)
        handler.wfile = mock.Mock()
        handler.close_connection = False

        with tempfile.TemporaryDirectory() as tmp:
            Image.new("RGB", (4, 4)).save(Path(tmp) / "preview.png")
            with mock.patch.object(unified_web_gui, "DEFAULT_CACHE_DIR", tmp):
                handler.do_GET()

                self.assertTrue(handler.close_connection)
                handler.send_response.assert_called_once_with(200)
                handler.wfile.write.assert_not_called()

                handler.send_response.reset_mock()
                handler.end_headers.side_effect = None
                (Path(tmp) / "preview.png").write_bytes(b"invalid PNG")
                handler.do_GET()

                handler.send_response.assert_called_once_with(500)
                self.assertIn(b"Failed to render preview", handler.wfile.write.call_args.args[0])

    def test_full_resolution_texture_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            packages = root / "res" / "packages"
            packages.mkdir(parents=True)
            pkg = "vehicles_level_04_hd.pkg"
            entry = "vehicles/british/Test_Tank/_skin/Test/Hull_AM_hd.dds"
            tank = {"key": "test", "nation": "british", "vehicle_dir": "Test_Tank"}
            cfg = root / "config.json"
            camo, camo_pkg = "vehicles/russian/Camouflage/patch_added.dds", "new_content.pkg"
            hd = camo.replace(".dds", "_hd.dds")
            map_color = "content/Environment/sample_AM.dds"
            map_hd = map_color.replace(".dds", "_hd.dds")
            atlas_tile = "maps/landscape/00_AllTerrain3_tiles/Atlas_sample_AM.dds"
            map_archive = root / "wotgim_map_karelia.wotmod"
            cfg.write_text(json.dumps({"game_dir": tmp, "tanks": [tank], "camo_textures": [camo]}), encoding="utf-8")
            for archive, member, size in (
                (packages / pkg, entry, (1024, 512)),
                (root / "wotgim_tank_test.wotmod", f"res/{entry}", (4096, 2048)),
                (packages / camo_pkg, camo, (256, 256)),
                (packages / "new_content_hd.pkg", hd, (512, 512)),
                (packages / "shared_content.pkg", map_color, (64, 64)),
                (packages / "shared_content_hd.pkg", map_hd, (128, 128)),
            ):
                data = io.BytesIO()
                Image.new("RGBA", size, (200, 30, 10, 96)).save(data, format="DDS", pixel_format="DXT5")
                with zipfile.ZipFile(archive, "w") as zf:
                    zf.writestr(member, data.getvalue())
            with zipfile.ZipFile(packages / "01_karelia.pkg", "w") as zf:
                zf.writestr("spaces/01_karelia/space.bin", map_color.encode())
                zf.writestr("content/Buildings/sample/sample.visual_processed", b"content/Buildings/sample/visual_only_AM.dds")
                zf.writestr("content/Environment/sample_ANM.dds", data.getvalue())
                zf.writestr(atlas_tile, data.getvalue())
            visual_only = "content/Buildings/sample/visual_only_AM.dds"
            with zipfile.ZipFile(packages / "shared_content.pkg", "a") as zf:
                vis_buf = io.BytesIO()
                Image.new("RGBA", (64, 64), (10, 20, 30, 96)).save(vis_buf, format="DDS", pixel_format="DXT5")
                zf.writestr(visual_only, vis_buf.getvalue())
            self.assertIn(visual_only, wot_discovery.scan_map_albedo(tmp, "01_karelia"))
            data = io.BytesIO()
            Image.new("RGBA", (2048, 2048), (20, 30, 40, 128)).save(data, format="DDS", pixel_format="DXT5")
            with zipfile.ZipFile(root / wot_common.CAMOS_WOTMOD, "w") as zf:
                zf.writestr(f"res/{camo}", b"sd")
                zf.writestr(f"res/{hd}", data.getvalue())
            icon = io.BytesIO()
            Image.new("RGBA", (160, 100)).save(icon, format="PNG")
            with zipfile.ZipFile(packages / "gui-assets.pkg", "w") as zf:
                zf.writestr("gui/maps/icons/vehicle/uk-Test_Tank.png", icon.getvalue())
            cache_path = Path(build_mod.tank_cache_path(tmp, "british", "Test_Tank", "_skin/Test/Hull_AM", pkg,
                                                       wot_discovery.DEFAULT_AM_MODEL, 4096, 2048, cache_dir=tmp))
            cache = cache_path.name
            preview = Image.new("RGBA", (4096, 2048), (10, 30, 200, 140))
            preview.save(cache_path)

            srv, port = unified_web_gui.start_server(port=18750, config_path=str(cfg))
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{port}"
                with mock.patch.multiple(unified_web_gui, DEFAULT_OUT_DIR=tmp, DEFAULT_CACHE_DIR=tmp):
                    query = urlencode({"nation": "british", "vehicle_dir": "Test_Tank"})
                    with urllib.request.urlopen(f"{base}/api/tank-textures?{query}", timeout=10) as response:
                        texture, = json.load(response)["textures"]
                    self.assertTrue(texture["built"])
                    self.assertEqual(texture["cache_file"], cache)

                    with urllib.request.urlopen(f"{base}/api/map-albedo?map=karelia", timeout=10) as response:
                        karelia_items = {item["entry"]: item for item in json.load(response)["textures"]}
                    asset = karelia_items[map_hd]
                    self.assertEqual(asset["entry"], map_hd)
                    self.assertFalse(asset["local"])
                    self.assertEqual(asset["vw"], 128)
                    self.assertFalse(karelia_items[atlas_tile]["supported"])
                    self.assertIn("Terrain atlas", karelia_items[atlas_tile]["blocker"])

                    with urllib.request.urlopen(f"{base}/api/camo-textures", timeout=10) as response:
                        camos = json.load(response)["textures"]
                    self.assertEqual([item["entry"] for item in camos if item["selected"]], [camo])
                    self.assertEqual([item["entry"] for item in camos if item["built"]], [camo])
                    with urllib.request.urlopen(f"{base}/api/vehicle-icon?vehicle=Test_Tank", timeout=10) as response:
                        self.assertEqual(response.read(), icon.getvalue())
                    for endpoint, size in (
                        ("/api/texture-image?" + urlencode({"entry": entry, "pkg": pkg, "variant": "vanilla"}), (1024, 512)),
                        ("/api/texture-image?" + urlencode({"entry": entry, "variant": "built"}), (2048, 1024)),
                        ("/api/texture-image?" + urlencode({"entry": camo, "pkg": camo_pkg, "variant": "vanilla"}), (512, 512)),
                        ("/api/texture-image?" + urlencode({"entry": camo, "variant": "built"}), (2048, 2048)),
                        ("/api/texture-image?" + urlencode({"map": "karelia", "entry": map_hd, "variant": "vanilla"}), (128, 128)),
                        ("/api/texture-image?" + urlencode({"map": "karelia", "entry": atlas_tile, "variant": "vanilla"}), (128, 128)),
                        (f"/api/preview?file={cache}&full=1", (4096, 2048)),
                        (f"/api/preview?file={cache}", (112, 56)),
                    ):
                        with self.subTest(endpoint=endpoint):
                            with urllib.request.urlopen(base + endpoint, timeout=10) as response:
                                with Image.open(io.BytesIO(response.read())) as image:
                                    self.assertEqual(image.size, size)
                                    self.assertIn(image.mode, ("RGB", "RGBA"))

                    def run_selected_job(_self, _name, runner, **_kwargs):
                        runner(lambda _: None, threading.Event())
                        return True

                    def extract_map_source(archives, package, members, *_args, **_kwargs):
                        with Image.open(io.BytesIO(archives[package].read(members[0]))) as image:
                            return image.convert("RGBA")

                    encoded_mips = []

                    def encode_map_mip(image, fmt, mips, *_args, **_kwargs):
                        self.assertEqual(mips, "1")
                        self.assertEqual(image.getchannel("A").getextrema(), (96, 96))
                        encoded_mips.append((image.size, image.getpixel((image.width // 10, image.height * 13 // 100))))
                        buf = io.BytesIO()
                        image.save(buf, format="DDS", pixel_format=fmt)
                        return buf.getvalue()[128:]

                    _json_hdr = _auth_headers(base)
                    request = urllib.request.Request(
                        f"{base}/api/camo-selection",
                        data=json.dumps({"camo_textures": [camo], "scale": 2}).encode(),
                        headers=_json_hdr,
                    )
                    with urllib.request.urlopen(request, timeout=10) as response:
                        camo_saved = json.load(response)
                        self.assertEqual(camo_saved["camo_textures"], [camo])
                        self.assertEqual(camo_saved["scale"], 2)
                    request = urllib.request.Request(
                        f"{base}/api/config",
                        data=json.dumps({"config": camo_saved["config"], "revision": camo_saved["revision"]}).encode(),
                        headers=_json_hdr,
                    )
                    with urllib.request.urlopen(request, timeout=10) as response:
                        self.assertEqual(json.load(response)["config"]["camo_textures"], [camo])

                    request = urllib.request.Request(
                        f"{base}/api/map-selection",
                        data=json.dumps({"map": "karelia", "textures": [map_hd], "scale": 4, "normal_scale": 2}).encode(),
                        headers=_json_hdr,
                    )
                    with urllib.request.urlopen(request, timeout=10) as response:
                        map_saved = json.load(response)
                        self.assertEqual((map_saved["map"], map_saved["textures"], map_saved["scale"]), ("karelia", [map_hd], 4))
                    request = urllib.request.Request(
                        f"{base}/api/config",
                        data=json.dumps({"config": map_saved["config"], "revision": map_saved["revision"]}).encode(),
                        headers=_json_hdr,
                    )
                    with urllib.request.urlopen(request, timeout=10) as response:
                        saved_cfg = json.load(response)["config"]
                        saved_map = next(m for m in saved_cfg["maps"] if m["key"] == "karelia")
                        self.assertEqual((saved_map["textures"], saved_map["scale"], saved_map["normal_scale"]), ([map_hd], 4, 2))

                    request = urllib.request.Request(
                        f"{base}/api/map-selection",
                        data=json.dumps({"map": "karelia", "textures": [map_hd], "scale": 3}).encode(),
                        headers=_json_hdr,
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(request, timeout=10)
                    self.assertEqual(ctx.exception.code, 400)
                    request = urllib.request.Request(
                        f"{base}/api/map-selection",
                        data=json.dumps({"map": "karelia", "textures": [atlas_tile], "scale": 2}).encode(),
                        headers=_json_hdr,
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(request, timeout=10)
                    self.assertEqual(ctx.exception.code, 400)
                    self.assertIn(b"Terrain atlas", ctx.exception.read())

                    with (
                        mock.patch.object(unified_web_gui.JobManager, "start", new=run_selected_job),
                        mock.patch.object(unified_web_gui, "build_camos_wotmod") as build,
                        mock.patch.object(map_textures, "DEFAULT_MAP_CACHE_DIR", str(root / "map_cache")),
                        mock.patch.object(map_textures, "_extract_pkg_dds_as_rgba", side_effect=extract_map_source),
                        mock.patch.object(map_textures, "_upscale_rgb", side_effect=lambda rgb, *_args, **_kwargs: rgb) as ov_mock,
                        mock.patch.object(map_textures, "_texconv_encode", side_effect=encode_map_mip),
                    ):
                        request = urllib.request.Request(f"{base}/api/actions/build", data=b'{"target":"camos"}', headers=_json_hdr)
                        with urllib.request.urlopen(request, timeout=10) as response:
                            self.assertEqual(response.status, 202)
                        specs = build.call_args.kwargs["camo_specs"]
                        self.assertEqual([spec.entry for spec in specs], [camo])
                        self.assertEqual(specs[0].source, hd)
                        self.assertEqual(specs[0].target_width, 1024)
                        with self.assertRaises(urllib.error.HTTPError) as ctx:
                            request = urllib.request.Request(
                                f"{base}/api/actions/map-install",
                                data=b'{"map":"karelia"}',
                                headers=_json_hdr,
                                method="POST",
                            )
                            urllib.request.urlopen(request, timeout=10)
                        self.assertEqual(ctx.exception.code, 400)
                        request = urllib.request.Request(f"{base}/api/actions/build", data=b'{"target":"map:karelia","mark":true}', headers=_json_hdr)
                        with urllib.request.urlopen(request, timeout=10) as response:
                            self.assertEqual(response.status, 202)
                        self.assertEqual(ov_mock.call_args.kwargs["compute_mode"], "auto")
                        self.assertTrue(ov_mock.call_args.kwargs["e_cores_only"])
                        manifest = map_textures.read_map_manifest(map_archive)
                        self.assertEqual(manifest["scale"], 4)
                        self.assertTrue(manifest["marked"])
                        # 4x adds two levels above stock; only those carry badges.
                        self.assertEqual(encoded_mips, [((512, 512), (0, 230, 118, 96)), ((256, 256), (255, 214, 0, 96))])
                        self.assertEqual(set(manifest["sources"][map_hd]), {map_hd, map_color})
                        with zipfile.ZipFile(map_archive) as archive:
                            self.assertFalse(archive.comment)
                        query = urlencode({"map": "karelia", "entry": map_hd, "variant": "built"})
                        with urllib.request.urlopen(f"{base}/api/texture-image?{query}", timeout=10) as response:
                            with Image.open(io.BytesIO(response.read())) as image:
                                self.assertEqual(image.size, (512, 512))
                        installed = Path(wot_discovery.detect_client_paths(tmp)["mods_dir"]) / unified_core.MAPS_WOTMOD
                        for action, present in (("install", True), ("remove", False)):
                            request = urllib.request.Request(
                                f"{base}/api/actions/map-{action}",
                                data=b'{"map":"karelia"}',
                                headers=_json_hdr,
                                method="POST",
                            )
                            with urllib.request.urlopen(request, timeout=10) as response:
                                self.assertEqual(response.status, 202)
                            self.assertEqual(installed.exists(), present)
                            self.assertTrue(map_archive.exists())
                            with urllib.request.urlopen(f"{base}/api/status", timeout=10) as response:
                                package = next(m for m in json.load(response)["maps"] if m["key"] == "karelia")
                            self.assertEqual(package["installed"], present)
                            self.assertEqual(package["selected_count"], 1)
                            self.assertEqual(package["scale"], 4)
                            self.assertEqual(package["size"], map_archive.stat().st_size)
                            self.assertTrue(package["built"])
                            self.assertTrue(package["marked"])
                            self.assertFalse(package["rebuild"])
                        with zipfile.ZipFile(packages / "shared_content.pkg", "w") as archive:
                            changed = io.BytesIO()
                            Image.new("RGBA", (64, 64), (20, 170, 30, 96)).save(changed, format="DDS", pixel_format="DXT5")
                            archive.writestr(map_color, changed.getvalue())
                        with urllib.request.urlopen(f"{base}/api/map-albedo?map=karelia", timeout=10) as response:
                            catalog = json.load(response)
                        self.assertTrue(next(item["built"] for item in catalog["textures"] if item["entry"] == map_hd))
                        self.assertTrue(catalog["package"]["rebuild"])
                        karelia_spec = wot_discovery.make_map_spec("01_karelia")
                        ok, detail = map_textures.validate_map_build(tmp, karelia_spec, map_archive)
                        self.assertFalse(ok)
                        self.assertIn("source content or layout changed", detail)

                        with zipfile.ZipFile(packages / "02_malinovka.pkg", "w") as archive:
                            archive.writestr("spaces/02_malinovka/space.bin", b"")
                        with urllib.request.urlopen(f"{base}/api/maps/catalog", timeout=10) as response:
                            client_maps = json.load(response)["maps"]
                        self.assertTrue(any(m["map_id"] == "02_malinovka" and not m["configured"] for m in client_maps))
                        request = urllib.request.Request(
                            f"{base}/api/maps/add",
                            data=b'{"map_id":"02_malinovka"}',
                            headers=_json_hdr,
                            method="POST",
                        )
                        with urllib.request.urlopen(request, timeout=10) as response:
                            added_map = json.load(response)["map"]
                        self.assertEqual(added_map["key"], "malinovka")
                        request = urllib.request.Request(
                            f"{base}/api/maps/options",
                            data=b'{"map":"malinovka","mark_badges":true}',
                            headers=_json_hdr,
                            method="POST",
                        )
                        with urllib.request.urlopen(request, timeout=10) as response:
                            self.assertTrue(json.load(response)["mark_badges"])
                        with urllib.request.urlopen(f"{base}/api/status", timeout=10) as response:
                            mal_pkg = next(m for m in json.load(response)["maps"] if m["key"] == "malinovka")
                        self.assertTrue(mal_pkg["mark_badges"])
                        request = urllib.request.Request(
                            f"{base}/api/maps/remove",
                            data=b'{"map":"malinovka"}',
                            headers=_json_hdr,
                            method="POST",
                        )
                        with urllib.request.urlopen(request, timeout=10) as response:
                            remaining_maps = json.load(response)["maps"]
                        self.assertFalse(any(m["key"] == "malinovka" for m in remaining_maps))

                    added = "vehicles/russian/Camouflage/new_with_patch.dds"
                    with zipfile.ZipFile(packages / "patch.pkg", "w") as zf:
                        zf.writestr(added, wot_common.build_dds_header(512, 512, 1, "DXT5"))
                    with urllib.request.urlopen(f"{base}/api/camo-textures", timeout=10) as response:
                        camos = json.load(response)["textures"]
                    self.assertTrue(any(item["entry"] == added and not item["selected"] for item in camos))
                    request = urllib.request.Request(f"{base}/api/camo-selection",
                                                     data=json.dumps({"camo_textures": [added]}).encode(),
                                                     headers=_json_hdr)
                    with urllib.request.urlopen(request, timeout=10) as response:
                        self.assertEqual(json.load(response)["camo_textures"], [added])
                    self.assertEqual(json.loads(cfg.read_text(encoding="utf-8"))["camo_textures"], [added])
                    original = wot_discovery.resolve_camo_specs(tmp, {added})[0]
                    with zipfile.ZipFile(packages / "patch.pkg", "w") as zf:
                        zf.writestr(added, wot_common.build_dds_header(1024, 1024, 1, "DXT5") + b"changed")
                    patched = wot_discovery.resolve_camo_specs(tmp, {added})[0]
                    self.assertEqual(patched.target_width, 4096)
                    self.assertNotEqual(patched.cache_key, original.cache_key)

                    query = urlencode({"entry": "vehicles/british/../Hull_AM_hd.dds", "pkg": pkg, "variant": "vanilla"})
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(f"{base}/api/texture-image?{query}", timeout=10)
                    self.assertEqual(ctx.exception.code, 400)
            finally:
                srv.shutdown()
                srv.server_close()
                thread.join(timeout=2)

    def test_attachment_apply_builds_shared_archive_once_and_preserves_foreign_file(self):
        import attachment_textures

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game, _ = self._make_synthetic_client(root / "client")
            out = root / "out"
            out.mkdir()
            mods = Path(wot_discovery.detect_client_paths(str(game))["mods_dir"])
            mods.mkdir(parents=True, exist_ok=True)
            config = {"game_dir": str(game), "tanks": [], "include_camos": False, "attachment_ids": [25, 30]}
            config_path = root / "config.json"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            entry = "content/3D_Customization/Test_AM.dds"

            def dds(width, height, mips):
                return wot_common.build_dds_header(width, height, mips, "DXT5") + bytes(sum(
                    wot_common.calc_dxt_mip_size(max(1, width >> level), max(1, height >> level), "DXT5")
                    for level in range(mips)
                ))

            source = root / "source.pkg"
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr(entry, dds(8, 8, 4))
            asset = {"entry": entry, "package": str(source), "width": 8, "height": 8, "split": False, "low": None}
            resolved = {item_id: {"name": str(item_id), "textures": [asset]} for item_id in (25, 30)}

            def upscale(packages, pkg, member, *_args, **_kwargs):
                original = packages[pkg].read(member)
                top = dds(16, 16, 1)
                return original, attachment_textures.checked_dds(original), top, attachment_textures.checked_dds(top)

            with (
                mock.patch.object(unified_core, "resolve_attachment_assets", return_value=resolved),
                mock.patch.object(unified_web_gui, "DEFAULT_OUT_DIR", str(out)),
                mock.patch.object(unified_web_gui.ClientDeploymentTarget, "require_current"),
                mock.patch.object(unified_web_gui, "_inspect_native_shadow", return_value={}),
                mock.patch.object(attachment_textures, "upscaled_top", side_effect=upscale) as encode,
            ):
                manager = mock.Mock()
                status, _ = unified_web_gui._dispatch_apply_sync(str(config_path), manager, apply_native_raw=False)
                self.assertEqual(status, 202)
                jobs = manager.start.call_args.kwargs["subjobs"]
                attachments = [job for job in jobs if job[1] == "attachments"]
                self.assertEqual(len(attachments), 1)
                attachments[0][2](None, threading.Event())
                encode.assert_called_once()
                installed = mods / attachment_textures.ATTACHMENT_WOTMOD
                self.assertTrue(attachment_textures.is_attachment_archive(installed))
                self.assertEqual(unified_core.attachment_package_status(str(game), str(out), str(mods), config)["action"], "")
                deselected = {**config, "attachment_ids": []}
                plan = unified_core.plan_sync(str(game), str(out), deselected)
                self.assertEqual(plan["attachments_action"], "remove")
                unified_core.cleanup_sync_packages(str(mods), str(out), plan)
                self.assertFalse(installed.exists())
                installed.write_bytes(b"foreign")
                self.assertEqual(unified_core.plan_sync(str(game), str(out), deselected)["attachments_action"], "")
                self.assertIn("unowned", unified_core.attachment_package_status(str(game), str(out), str(mods), config)["error"])
                self.assertEqual(installed.read_bytes(), b"foreign")

    def test_missing_selected_camo_does_not_schedule_package_removal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game, _ = self._make_synthetic_client(root / "client")
            out = root / "out"
            out.mkdir()
            mods = Path(wot_discovery.detect_client_paths(str(game))["mods_dir"])
            mods.mkdir(parents=True, exist_ok=True)
            (mods / wot_common.CAMOS_WOTMOD).write_bytes(b"installed selection")
            config = {"game_dir": str(game), "tanks": [], "include_camos": True,
                      "camo_textures": ["vehicles/skins/camouflage/removed.dds"]}
            plan = unified_core.plan_sync(str(game), str(out), config)
            self.assertIn("removed.dds", plan["camos_error"])
            self.assertFalse(plan["camos_remove"])
            self.assertFalse(plan["camos_build"])
            self.assertFalse(plan["camos_sync"])
            self.assertTrue(unified_core.plan_sync(str(game), str(out), {**config, "camo_textures": []})["camos_remove"])

    def test_reload_status_rescans_client_catalogs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            packages = root / "res" / "packages"
            packages.mkdir(parents=True)
            vehicle_pkg = packages / "vehicles_level_04_hd.pkg"
            with zipfile.ZipFile(vehicle_pkg, "w") as archive:
                archive.writestr("vehicles/british/GB01_Test/Hull_AM_hd.dds", b"")
            cfg_path = root / "config.json"
            cfg_path.write_text(json.dumps({"game_dir": tmp, "tanks": []}), encoding="utf-8")

            srv, port = unified_web_gui.start_server(port=0, config_path=str(cfg_path))
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{port}"
                with urllib.request.urlopen(f"{base}/api/catalog", timeout=5) as response:
                    self.assertEqual(json.load(response)["total"], 1)
                with zipfile.ZipFile(vehicle_pkg, "a") as archive:
                    archive.writestr("vehicles/british/GB02_Test/Hull_AM_hd.dds", b"")

                with (
                    mock.patch.object(wot_discovery, "_save_discovery_disk_locked"),
                    mock.patch.object(unified_core, "_save_map_validate_disk_locked"),
                    mock.patch.object(wot_discovery, "scan_camo_catalog", wraps=wot_discovery.scan_camo_catalog) as camos,
                    mock.patch.object(wot_discovery, "scan_map_albedo", wraps=wot_discovery.scan_map_albedo) as maps,
                ):
                    with urllib.request.urlopen(f"{base}/api/status", timeout=5) as response:
                        self.assertIn("maps", json.load(response))
                    camos.assert_not_called()
                    maps.assert_not_called()
                    with urllib.request.urlopen(f"{base}/api/status?rescan=1", timeout=5) as response:
                        self.assertIn("maps", json.load(response))
                    camos.assert_called_once()
                    self.assertEqual({call.args[1] for call in maps.call_args_list}, {"01_karelia", "63_tundra"})

                with urllib.request.urlopen(f"{base}/api/catalog", timeout=5) as response:
                    self.assertEqual(json.load(response)["total"], 2)
            finally:
                srv.shutdown()
                srv.server_close()
                thread.join(timeout=2)

    def test_rest_endpoints_and_preview_traversal_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({"game_dir": tmp, "profile": "enthusiast", "tanks": []}, f)

            srv, port = unified_web_gui.start_server(port=18750, config_path=cfg_path)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{port}"
                st = json.loads(urllib.request.urlopen(f"{base}/api/status").read())
                self.assertIn("core", st)
                self.assertIn("git", st)
                self.assertIn("job_running", st)

                with urllib.request.urlopen(f"{base}/static/comparison.js", timeout=5) as response:
                    self.assertIn(b"export function openTextureComparison", response.read())

                cfg_res = json.loads(urllib.request.urlopen(f"{base}/api/config").read())
                self.assertIn("shadows", cfg_res["config"])
                self.assertIn("available_models", cfg_res)

                cat = json.loads(urllib.request.urlopen(f"{base}/api/catalog").read())
                self.assertIn("vehicles", cat)

                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(f"{base}/api/preview?file=../x.png")
                self.assertEqual(ctx.exception.code, 400)

                with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
                    for path, body, expected in (
                        ("/api/actions/cancel", b"{}", 409),
                        ("/api/actions/verify", b"{}", 202),
                        ("/api/missing", b"{}", 404),
                        ("/api/actions/cancel", b"{", 400),
                    ):
                        with self.subTest(path=path, body=body), mock.patch.object(unified_web_gui.JobManager, "start", return_value=True):
                            conn.request("POST", path, body=body, headers=_auth_headers(base))
                            response = conn.getresponse()
                            self.assertEqual(response.status, expected)
                            json.load(response)
                            socket = conn.sock
                            self.assertIsNotNone(socket)

                            conn.request("GET", "/api/status")
                            response = conn.getresponse()
                            self.assertEqual(response.status, 200)
                            self.assertIn("job_running", json.load(response))
                            self.assertIs(conn.sock, socket)

                shut = json.loads(
                    urllib.request.urlopen(urllib.request.Request(f"{base}/api/shutdown", method="POST", headers=_auth_headers(base))).read()
                )
                self.assertTrue(shut["ok"])
            finally:
                srv.shutdown()
                srv.server_close()
                t.join(timeout=2)

    def test_legacy_config_wotmod_normalization_and_xml_detection(self):
        import patch_xml_optimizations as pxo

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            cfg_path.write_text(json.dumps({
                "game_dir": str(root),
                "tanks": [
                    {"key": "e50m", "wotmod": "e50m_4k.wotmod", "nation": "german", "vehicle_dir": "G73_E50_Ausf_M"},
                    {"key": "custom", "wotmod": "my_custom_pack.wotmod", "nation": "german", "vehicle_dir": "G01_Custom"},
                ],
                "maps": [
                    {"key": "tundra", "map_id": "63_tundra", "wotmod": "tundra_albedo.wotmod"},
                    {"key": "ensk_big", "map_id": "06_ensk_big", "wotmod": "custom_ensk.wotmod"},
                ],
            }), encoding="utf-8")
            loaded = wot_discovery.load_config(str(cfg_path))
            self.assertEqual(loaded["tanks"][0]["wotmod"], "wotgim_tank_e50m.wotmod")
            self.assertEqual(loaded["tanks"][1]["wotmod"], "my_custom_pack.wotmod")
            self.assertEqual(loaded["maps"][0]["wotmod"], "wotgim_map_tundra.wotmod")
            self.assertEqual(loaded["maps"][1]["wotmod"], "custom_ensk.wotmod")
            self.assertEqual(
                wot_discovery.get_tank_spec_dict({"key": "felice", "wotmod": "felice_4k.wotmod", "nation": "italy", "vehicle_dir": "It35_Felice"}, str(root))["wotmod"],
                "wotgim_tank_felice.wotmod",
            )
            self.assertEqual(
                unified_core.get_configured_maps(loaded)[0]["wotmod"],
                "wotgim_map_tundra.wotmod",
            )

            mods_dir = root / "mods" / pxo.MOD_DIRECTORY
            mods_dir.mkdir(parents=True)
            (mods_dir / "wotgim_tank_e50m.wotmod").write_bytes(b"")
            self.assertTrue(pxo.has_4k_texture_mods(root))
            (mods_dir / "wotgim_tank_e50m.wotmod").unlink()
            (mods_dir / "zzz_wotgim_streaming.wotmod").write_bytes(b"")
            self.assertTrue(pxo.has_4k_texture_mods(root))

    def test_job_manager_queues_and_dedups_targets(self):
        mgr = unified_web_gui.JobManager()
        q = mgr.subscribe()
        started = threading.Event()
        release = threading.Event()
        order = []

        def first(pcb, _ce):
            order.append("first")
            started.set()
            release.wait(timeout=5)
            pcb({"phase": "karelia", "current": 1, "total": 1, "message": "done"})


        def second(pcb, _ce):
            order.append("second")
            pcb({"phase": "tundra", "current": 1, "total": 1, "message": "done"})


        def dup(_pcb, _ce):
            order.append("dup")


        self.assertTrue(mgr.start("Karelia Albedo", first, queueable=True, target="map:karelia"))
        self.assertTrue(started.wait(timeout=2))
        self.assertTrue(mgr.start("Tundra Albedo", second, queueable=True, target="map:tundra"))
        self.assertFalse(mgr.start("Tundra Albedo", dup, queueable=True, target="map:tundra"))
        snap = mgr.snapshot()
        self.assertEqual([(j["target"], j["status"]) for j in snap], [("map:karelia", "running"), ("map:tundra", "queued")])
        release.set()
        for _ in range(100):
            if not mgr.is_running():
                break
            threading.Event().wait(0.02)
        self.assertFalse(mgr.is_running())
        self.assertEqual(order, ["first", "second"])
        self.assertEqual([j["status"] for j in mgr.snapshot()], ["done", "done"])
        events = []
        while not q.empty():
            events.append(q.get_nowait())
        self.assertTrue(any("event: queue" in ev for ev in events))
        self.assertTrue(any("event: job_done" in ev for ev in events))
        self.assertTrue(any("event: done" in ev for ev in events))
        mgr.unsubscribe(q)

    def test_job_manager_subjobs_batch_snapshot(self):
        mgr = unified_web_gui.JobManager()
        ran = []

        def batch(_pcb, _ce):
            pass

        subjobs = [
            ("Unified Core", "core", lambda _pcb, _ce: ran.append("core")),
            ("Cruiser Mk IV", "cruiser_iv", lambda _pcb, _ce: ran.append("cruiser_iv")),
        ]
        self.assertTrue(mgr.start("Build (all)", batch, subjobs=subjobs, queueable=True))
        for _ in range(100):
            if not mgr.is_running():
                break
            threading.Event().wait(0.02)
        self.assertFalse(mgr.is_running())
        self.assertCountEqual(ran, ["core", "cruiser_iv"])
        self.assertEqual([(j["target"], j["status"]) for j in mgr.snapshot()], [("core", "done"), ("cruiser_iv", "done")])

    def test_upscaled_top_caches_map_png_across_mip_badge_rebuilds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "01_karelia.pkg"
            entry = "content/Environment/cached_AM.dds"
            buf = io.BytesIO()
            Image.new("RGBA", (64, 64), (40, 120, 200, 180)).save(buf, format="DDS", pixel_format="DXT5")
            with zipfile.ZipFile(pkg, "w") as zf:
                zf.writestr(entry, buf.getvalue())
            cache_dir = root / "cache_maps"
            with zipfile.ZipFile(pkg) as zf:
                pkgs = {str(pkg): zf}
                with (
                    mock.patch.object(map_textures, "DEFAULT_MAP_CACHE_DIR", str(cache_dir)),
                    mock.patch.object(map_textures, "_extract_pkg_dds_as_rgba",
                                      return_value=Image.new("RGBA", (64, 64), (40, 120, 200, 180))),
                    mock.patch.object(map_textures, "_upscale_rgb",
                                      side_effect=lambda rgb, *_a, **_kw: rgb.resize((128, 128))) as ov_mock,
                    mock.patch.object(map_textures, "_texconv_encode",
                                      side_effect=lambda im, fmt, *_a, **_kw: (
                                          (lambda b: (im.save(b, format="DDS", pixel_format=fmt), b.getvalue())[1])(io.BytesIO())
                                          if _kw.get("include_header") else
                                          (lambda b: (im.save(b, format="DDS", pixel_format=fmt), b.getvalue()[128:])[1])(io.BytesIO())
                                      )),
                ):
                    map_textures.upscaled_top(pkgs, str(pkg), entry, tmp, tmp, "m1", False, "gpu+npu", 2, mark_badges=False)
                    map_textures.upscaled_top(pkgs, str(pkg), entry, tmp, tmp, "m2", False, "gpu+npu", 2, mark_badges=True)
            self.assertEqual(ov_mock.call_count, 1)
            self.assertEqual(len(list(cache_dir.glob("*.png"))), 1)

    def test_build_all_ignores_legacy_global_mark_badges_for_unmarked_tanks(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "game_dir": tmp,
                        "profile": "enthusiast",
                        "mark_badges": True,
                        "include_camos": False,
                        "maps": [],
                        "tanks": [
                            {"key": "cruiser_iv", "name": "Cruiser Mk IV", "vehicle_id": "GB59_Cruiser_Mk_IV", "nation": "british", "vehicle_dir": "vehicles/british/GB59_Cruiser_Mk_IV", "wotmod": "wotgim_tank_cruiser_iv.wotmod", "enabled": True},
                            {"key": "felice", "name": "Felice", "vehicle_id": "It35_Felice", "nation": "italy", "vehicle_dir": "vehicles/italy/It35_Felice", "wotmod": "wotgim_tank_felice.wotmod", "enabled": True, "mark_badges": True},
                        ],
                    },
                    f,
                )

            srv, port = unified_web_gui.start_server(port=18751, config_path=cfg_path)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            recorded = {}
            try:
                base = f"http://127.0.0.1:{port}"
                def _fake_build_tank(**kwargs):
                    recorded[kwargs["tank_key"]] = kwargs["mark_badges"]
                    return os.path.join(tmp, f"{kwargs['tank_key']}.wotmod")

                with mock.patch.object(unified_web_gui, "build_unified_core_wotmod", return_value={"path": os.path.join(tmp, "core.wotmod")}), \
                     mock.patch.object(unified_web_gui, "build_texture_wotmod", side_effect=_fake_build_tank), \
                     mock.patch.object(unified_web_gui, "_sync_wotmod", return_value=None):
                    req = urllib.request.Request(
                        f"{base}/api/actions/build",
                        data=json.dumps({"target": "all"}).encode("utf-8"),
                        headers=_auth_headers(base),
                        method="POST",
                    )
                    res = json.loads(urllib.request.urlopen(req, timeout=5).read())
                    self.assertTrue(res["ok"])
                    for _ in range(100):
                        st = json.loads(urllib.request.urlopen(f"{base}/api/status", timeout=5).read())
                        if not st.get("job_running"):
                            break
                        threading.Event().wait(0.05)

                self.assertEqual(recorded, {"cruiser_iv": False, "felice": True})

                current = json.load(urllib.request.urlopen(f"{base}/api/config"))
                new_config = {**current["config"], "mark_badges": True, "tanks": []}
                save_req = urllib.request.Request(
                    f"{base}/api/config",
                    data=json.dumps({"config": new_config, "revision": current["revision"]}).encode("utf-8"),
                    headers=_auth_headers(base),
                    method="POST",
                )
                saved_res = json.loads(urllib.request.urlopen(save_req, timeout=5).read())
                self.assertNotIn("mark_badges", saved_res["config"])
            finally:
                srv.shutdown()
                srv.server_close()
                t.join(timeout=2)

    def test_legacy_config_wotmod_normalization_and_xml_detection(self):
        import patch_xml_optimizations as pxo

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            cfg_path.write_text(json.dumps({
                "game_dir": str(root),
                "tanks": [
                    {"key": "e50m", "wotmod": "e50m_4k.wotmod", "nation": "german", "vehicle_dir": "G73_E50_Ausf_M"},
                    {"key": "custom", "wotmod": "my_custom_pack.wotmod", "nation": "german", "vehicle_dir": "G01_Custom"},
                ],
                "maps": [
                    {"key": "tundra", "map_id": "63_tundra", "wotmod": "tundra_albedo.wotmod"},
                    {"key": "ensk_big", "map_id": "06_ensk_big", "wotmod": "custom_ensk.wotmod"},
                ],
            }), encoding="utf-8")
            loaded = wot_discovery.load_config(str(cfg_path))
            self.assertEqual(loaded["tanks"][0]["wotmod"], "wotgim_tank_e50m.wotmod")
            self.assertEqual(loaded["tanks"][1]["wotmod"], "my_custom_pack.wotmod")
            self.assertEqual(loaded["maps"][0]["wotmod"], "wotgim_map_tundra.wotmod")
            self.assertEqual(loaded["maps"][1]["wotmod"], "custom_ensk.wotmod")
            self.assertEqual(
                wot_discovery.get_tank_spec_dict({"key": "felice", "wotmod": "felice_4k.wotmod", "nation": "italy", "vehicle_dir": "It35_Felice"}, str(root))["wotmod"],
                "wotgim_tank_felice.wotmod",
            )
            self.assertEqual(
                unified_core.get_configured_maps(loaded)[0]["wotmod"],
                "wotgim_map_tundra.wotmod",
            )

            mods_dir = root / "mods" / pxo.MOD_DIRECTORY
            mods_dir.mkdir(parents=True)
            (mods_dir / "wotgim_tank_e50m.wotmod").write_bytes(b"")
            self.assertTrue(pxo.has_4k_texture_mods(root))
            (mods_dir / "wotgim_tank_e50m.wotmod").unlink()
            (mods_dir / "zzz_wotgim_streaming.wotmod").write_bytes(b"")
            self.assertTrue(pxo.has_4k_texture_mods(root))

    def test_build_all_rebuilds_and_installs_every_wanted_map(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({
                    "game_dir": tmp, "profile": "enthusiast", "include_camos": False, "tanks": [],
                    "maps": [
                        {"key": "tundra", "map_id": "63_tundra", "name": "Tundra", "scale": 2, "textures": ["a_AM_hd.dds"]},
                        {"key": "ensk_big", "map_id": "06_ensk_big", "name": "Ensk Big", "scale": 2, "textures": ["b_AM_hd.dds"], "enabled": False},
                        {"key": "karelia", "map_id": "04_karelia", "name": "Karelia", "scale": 2, "textures": []},
                    ],
                }, f)

            srv, port = unified_web_gui.start_server(port=18762, config_path=cfg_path)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            events = []
            try:
                base = f"http://127.0.0.1:{port}"
                with mock.patch.object(unified_web_gui, "build_unified_core_wotmod", return_value={"path": os.path.join(tmp, "core.wotmod")}),                      mock.patch.object(unified_web_gui, "_sync_wotmod", return_value=None),                      mock.patch.object(unified_web_gui, "_map_specs", return_value=[{"entry": "x"}]),                      mock.patch.object(unified_web_gui, "build_map_selection",
                                       side_effect=lambda _g, map_cfg, *_a, **_k: events.append(("build", map_cfg["key"]))),                      mock.patch.object(unified_web_gui, "deploy_configured_maps",
                                       side_effect=lambda *_a, **_k: events.append(("install", None))),                      mock.patch.object(unified_web_gui.ClientDeploymentTarget, "require_current", return_value=None):
                    req = urllib.request.Request(f"{base}/api/actions/build", data=json.dumps({"target": "all"}).encode("utf-8"),
                                                 headers=_auth_headers(base), method="POST")
                    self.assertTrue(json.loads(urllib.request.urlopen(req, timeout=5).read())["ok"])
                    for _ in range(100):
                        if not json.loads(urllib.request.urlopen(f"{base}/api/status", timeout=5).read()).get("job_running"):
                            break
                        threading.Event().wait(0.05)
                self.assertEqual(events, [("build", "tundra"), ("install", None)])
            finally:
                srv.shutdown()
                srv.server_close()
                t.join(timeout=2)

    def test_legacy_config_wotmod_normalization_and_xml_detection(self):
        import patch_xml_optimizations as pxo

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            cfg_path.write_text(json.dumps({
                "game_dir": str(root),
                "tanks": [
                    {"key": "e50m", "wotmod": "e50m_4k.wotmod", "nation": "german", "vehicle_dir": "G73_E50_Ausf_M"},
                    {"key": "custom", "wotmod": "my_custom_pack.wotmod", "nation": "german", "vehicle_dir": "G01_Custom"},
                ],
                "maps": [
                    {"key": "tundra", "map_id": "63_tundra", "wotmod": "tundra_albedo.wotmod"},
                    {"key": "ensk_big", "map_id": "06_ensk_big", "wotmod": "custom_ensk.wotmod"},
                ],
            }), encoding="utf-8")
            loaded = wot_discovery.load_config(str(cfg_path))
            self.assertEqual(loaded["tanks"][0]["wotmod"], "wotgim_tank_e50m.wotmod")
            self.assertEqual(loaded["tanks"][1]["wotmod"], "my_custom_pack.wotmod")
            self.assertEqual(loaded["maps"][0]["wotmod"], "wotgim_map_tundra.wotmod")
            self.assertEqual(loaded["maps"][1]["wotmod"], "custom_ensk.wotmod")
            self.assertEqual(
                wot_discovery.get_tank_spec_dict({"key": "felice", "wotmod": "felice_4k.wotmod", "nation": "italy", "vehicle_dir": "It35_Felice"}, str(root))["wotmod"],
                "wotgim_tank_felice.wotmod",
            )
            self.assertEqual(
                unified_core.get_configured_maps(loaded)[0]["wotmod"],
                "wotgim_map_tundra.wotmod",
            )

            mods_dir = root / "mods" / pxo.MOD_DIRECTORY
            mods_dir.mkdir(parents=True)
            (mods_dir / "wotgim_tank_e50m.wotmod").write_bytes(b"")
            self.assertTrue(pxo.has_4k_texture_mods(root))
            (mods_dir / "wotgim_tank_e50m.wotmod").unlink()
            (mods_dir / "zzz_wotgim_streaming.wotmod").write_bytes(b"")
            self.assertTrue(pxo.has_4k_texture_mods(root))

    def test_stamp_camo_mip_badges_blends_rgb_and_mask(self):
        # CAMO_RGB: olive-tan palette with non-trivial alpha; alpha must be preserved 100%, no neon (0,230,118) blast
        rgb_arr = np.zeros((256, 256, 4), dtype=np.uint8)
        rgb_arr[:, :, :3] = (92, 108, 72)
        rgb_arr[:, :, 3] = 180
        rgb_im = Image.fromarray(rgb_arr, "RGBA")
        m0 = build_mod.stamp_camo_mip_badges(rgb_im, "CAMO_RGB", 0)
        m1 = build_mod.stamp_camo_mip_badges(rgb_im.resize((128, 128)), "CAMO_RGB", 1)
        m0_arr = np.asarray(m0)
        m1_arr = np.asarray(m1)
        self.assertTrue(np.array_equal(m0_arr[:, :, 3], rgb_arr[:, :, 3]))
        self.assertFalse(np.array_equal(m0_arr[:, :, :3], rgb_arr[:, :, :3]))
        self.assertNotEqual(m0.size, m1.size)
        # Ensure no unblended neon green (0, 230, 118) pixel exists
        neon = np.all(m0_arr[:, :, :3] == np.array([0, 230, 118], dtype=np.uint8), axis=-1)
        self.assertFalse(np.any(neon))

        # CAMO_MASK: R & G active, B=0 inactive, A=255 inactive -> inactive channels must remain untouched
        mask_arr = np.zeros((256, 256, 4), dtype=np.uint8)
        mask_arr[:, :128, 0] = 200
        mask_arr[:, 128:, 1] = 190
        mask_arr[:, :, 3] = 255
        mask_im = Image.fromarray(mask_arr, "RGBA")
        marked_mask = build_mod.stamp_camo_mip_badges(mask_im, "CAMO_MASK", 0)
        mm_arr = np.asarray(marked_mask)
        self.assertTrue(np.array_equal(mm_arr[:, :, 2], mask_arr[:, :, 2]))
        self.assertTrue(np.array_equal(mm_arr[:, :, 3], mask_arr[:, :, 3]))
        self.assertFalse(np.array_equal(mm_arr[:, :, :2], mask_arr[:, :, :2]))

    def test_camo_mip_badges_metadata_and_status_rebuild_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game_dir = root / "wot"
            mods_dir = game_dir / "mods" / "2.4.2.0"
            out_dir = root / "MOD"
            cache_dir = root / "cache"
            mods_dir.mkdir(parents=True)
            out_dir.mkdir(parents=True)
            cache_dir.mkdir(parents=True)
            (game_dir / "version.xml").write_text("<version.xml><version>v.2.4.2.0 #1</version></version.xml>", encoding="utf-8")

            camo_entry = "vehicles/russian/Camouflage/test_camo.dds"
            spec = wot_discovery.CamoTexture(
                entry=camo_entry,
                source=camo_entry,
                package=str(root / "vehicles_level_01.pkg"),
                name="test_camo",
                aliases=("test_camo",),
                nation="russian",
                width=64,
                height=64,
                target_width=64,
                target_height=64,
                encoding="DXT5",
                texture_type="CAMO_RGB",
                split=False,
                cache_key="test_camo",
            )
            fake_img = Image.new("RGBA", (64, 64), (100, 120, 80, 255))

            def _fake_texconv(im, fourcc, mips_arg, *_args, **_kwargs):
                w, h = im.size
                cnt = (int(w.bit_length()) if mips_arg == "0" else 1)
                hdr = wot_common.build_dds_header(w, h, cnt, "DXT5")
                payload_size = sum(wot_common.calc_dxt_mip_size(max(1, w >> i), max(1, h >> i), "DXT5") for i in range(cnt))
                return hdr + (b"\x00" * payload_size)

            with mock.patch.object(build_mod, "get_camo_rgba", return_value=fake_img), \
                 mock.patch.object(build_mod, "_texconv_encode", side_effect=_fake_texconv):
                c_out = build_mod.build_camos_wotmod(
                    game_dir=str(game_dir),
                    out_dir=str(out_dir),
                    cache_dir=str(cache_dir),
                    camo_specs=[spec],
                    mark_badges=True,
                )

            self.assertTrue(unified_core.archive_has_mip_badges(c_out))
            cfg = {
                "game_dir": str(game_dir),
                "profile": "enthusiast",
                "include_camos": True,
                "camo_mark_badges": False,
                "camo_textures": [camo_entry],
                "tanks": [],
                "maps": [],
            }
            with mock.patch.object(verify_unified, "camo_archive_matches", return_value=True):
                st = verify_unified.get_unified_status(str(game_dir), str(out_dir), cfg, prefs_path=str(root / "prefs.xml"))
            self.assertTrue(st["camos"]["marked"])
            self.assertTrue(st["camos"]["rebuild"])
            self.assertFalse(st["camos"]["synced"])

    def test_empty_tanks_list_and_perf_caches_and_cancel(self):
        # 1. Explicit empty tanks list must return {} instead of hardcoded TANK_SPECS
        self.assertEqual(build_mod.resolve_active_tank_specs({"tanks": []}, GAME_DIR), {})

        # 2. sha256_file caches by (path, size, mtime_ns) and invalidates when size/content changes
        import verify_mod
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "sample.bin")
            with open(p, "wb") as f:
                f.write(b"abc")
            d1 = verify_mod.sha256_file(p)
            d2 = verify_mod.sha256_file(p)
            self.assertEqual(d1, d2)
            with open(p, "wb") as f:
                f.write(b"abcdef")
            d3 = verify_mod.sha256_file(p)
            self.assertNotEqual(d1, d3)

        # 3. detect_compute_devices caches OpenVINO probing across calls
        import hw_compute
        hw_compute._detect_compute_devices_cached.cache_clear()
        with mock.patch.object(hw_compute, "detect_cpu_topology", return_value={"total_cores": 8, "e_cores": 4, "e_core_mask": 0xF}) as topo_mock:
            a = hw_compute.detect_compute_devices()
            b = hw_compute.detect_compute_devices()
            self.assertEqual(topo_mock.call_count, 1)
            a["openvino_devices"].append("MUTATED")
            self.assertNotIn("MUTATED", b["openvino_devices"])

        # 4. ov_upscaler.upscale_rgb_openvino aborts promptly when cancel_event is set
        import ov_upscaler
        cancel = threading.Event()
        cancel.set()
        fake_compiled = mock.MagicMock()
        with mock.patch.object(ov_upscaler, "_resolve_devices", return_value=["CPU"]), \
             mock.patch.object(ov_upscaler, "_get_compiled_model", return_value=fake_compiled):
            with self.assertRaises(InterruptedError):
                ov_upscaler.upscale_rgb_openvino(
                    Image.new("RGB", (32, 32), (10, 20, 30)),
                    "4x-PBRify_UpscalerSPANV4",
                    cancel_event=cancel,
                )

    def test_security_hardening_preview_cache_and_duplicate_tank_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({"game_dir": tmp, "profile": "enthusiast", "tanks": []}, f)
            png_path = os.path.join(tmp, "cached_4k.png")
            Image.new("RGBA", (64, 64), (1, 2, 3, 200)).save(png_path, format="PNG")

            srv, port = unified_web_gui.start_server(port=18752, config_path=cfg_path)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{port}"
                # Missing session token -> 403
                unauthenticated = urllib.request.Request(f"{base}/api/actions/cancel", data=b"{}", method="POST")
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(unauthenticated, timeout=5)
                self.assertEqual(ctx.exception.code, 403)

                # Cross-origin POST -> 403
                req_origin = urllib.request.Request(
                    f"{base}/api/config",
                    data=b"{}",
                    headers={**_auth_headers(base), "Origin": "https://evil.example"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_origin, timeout=5)
                self.assertEqual(ctx.exception.code, 403)

                # text/plain simple-request CSRF -> 415
                req_ct = urllib.request.Request(
                    f"{base}/api/config",
                    data=b"{}",
                    headers={**_auth_headers(base), "Content-Type": "text/plain"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_ct, timeout=5)
                self.assertEqual(ctx.exception.code, 415)

                # Oversized Content-Length -> 400
                with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
                    conn.putrequest("POST", "/api/config")
                    conn.putheader("Content-Type", "application/json")
                    conn.putheader("X-Session-Token", _auth_headers(base)["X-Session-Token"])
                    conn.putheader("Content-Length", str(5 * 1024 * 1024))
                    conn.endheaders()
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 400)

                # Duplicate tank key -> 400
                dup_payload = {
                    "game_dir": tmp,
                    "tanks": [
                        {"key": "dup", "vehicle_dir": "A1_Dup", "nation": "usa"},
                        {"key": "dup", "vehicle_dir": "B1_Dup", "nation": "uk"},
                    ],
                }
                current = json.load(urllib.request.urlopen(f"{base}/api/config"))
                req_dup = urllib.request.Request(
                    f"{base}/api/config",
                    data=json.dumps({"config": dup_payload, "revision": current["revision"]}).encode(),
                    headers=_auth_headers(base),
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_dup, timeout=5)
                self.assertEqual(ctx.exception.code, 400)

                # Sibling-prefix traversal guard in _serve_static
                with mock.patch.object(unified_web_gui, "STATIC_DIR", os.path.join(tmp, "gui_static")):
                    os.makedirs(os.path.join(tmp, "gui_static"), exist_ok=True)
                    os.makedirs(os.path.join(tmp, "gui_static_secret"), exist_ok=True)
                    with open(os.path.join(tmp, "gui_static_secret", "leak.txt"), "wb") as f:
                        f.write(b"secret")
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(f"{base}/static/../gui_static_secret/leak.txt", timeout=5)
                    self.assertIn(ctx.exception.code, (400, 404))

                # /api/preview?full=1 streams raw PNG bytes with Cache-Control: private, max-age=300
                with mock.patch.object(unified_web_gui, "DEFAULT_CACHE_DIR", tmp):
                    with urllib.request.urlopen(f"{base}/api/preview?file=cached_4k.png&full=1", timeout=5) as resp:
                        self.assertEqual(resp.headers.get("Cache-Control"), "private, max-age=300")
                        with open(png_path, "rb") as f:
                            self.assertEqual(resp.read(), f.read())
            finally:
                srv.shutdown()
                srv.server_close()
                t.join(timeout=2)

    def test_legacy_config_wotmod_normalization_and_xml_detection(self):
        import patch_xml_optimizations as pxo

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            cfg_path.write_text(json.dumps({
                "game_dir": str(root),
                "tanks": [
                    {"key": "e50m", "wotmod": "e50m_4k.wotmod", "nation": "german", "vehicle_dir": "G73_E50_Ausf_M"},
                    {"key": "custom", "wotmod": "my_custom_pack.wotmod", "nation": "german", "vehicle_dir": "G01_Custom"},
                ],
                "maps": [
                    {"key": "tundra", "map_id": "63_tundra", "wotmod": "tundra_albedo.wotmod"},
                    {"key": "ensk_big", "map_id": "06_ensk_big", "wotmod": "custom_ensk.wotmod"},
                ],
            }), encoding="utf-8")
            loaded = wot_discovery.load_config(str(cfg_path))
            self.assertEqual(loaded["tanks"][0]["wotmod"], "wotgim_tank_e50m.wotmod")
            self.assertEqual(loaded["tanks"][1]["wotmod"], "my_custom_pack.wotmod")
            self.assertEqual(loaded["maps"][0]["wotmod"], "wotgim_map_tundra.wotmod")
            self.assertEqual(loaded["maps"][1]["wotmod"], "custom_ensk.wotmod")
            self.assertEqual(
                wot_discovery.get_tank_spec_dict({"key": "felice", "wotmod": "felice_4k.wotmod", "nation": "italy", "vehicle_dir": "It35_Felice"}, str(root))["wotmod"],
                "wotgim_tank_felice.wotmod",
            )
            self.assertEqual(
                unified_core.get_configured_maps(loaded)[0]["wotmod"],
                "wotgim_map_tundra.wotmod",
            )

            mods_dir = root / "mods" / pxo.MOD_DIRECTORY
            mods_dir.mkdir(parents=True)
            (mods_dir / "wotgim_tank_e50m.wotmod").write_bytes(b"")
            self.assertTrue(pxo.has_4k_texture_mods(root))
            (mods_dir / "wotgim_tank_e50m.wotmod").unlink()
            (mods_dir / "zzz_wotgim_streaming.wotmod").write_bytes(b"")
            self.assertTrue(pxo.has_4k_texture_mods(root))

    def test_4x_falls_back_to_2x_when_exceeding_4096_and_validates_mixed_map(self):
        self.assertEqual(wot_discovery.effective_upscale_factor(512, 2048, 4), 2)
        self.assertEqual(wot_discovery.scaled_dimensions(512, 2048, 4), (1024, 4096))
        self.assertEqual(wot_discovery.effective_upscale_factor(2048, 2048, 4), 2)
        self.assertEqual(wot_discovery.scaled_dimensions(2048, 2048, 4), (4096, 4096))
        self.assertEqual(wot_discovery.effective_upscale_factor(512, 512, 4), 4)
        self.assertEqual(wot_discovery.scaled_dimensions(512, 512, 4), (2048, 2048))
        with self.assertRaises(ValueError):
            wot_discovery.scaled_dimensions(4096, 4096, 4)
        with self.assertRaises(ValueError):
            wot_discovery.scaled_dimensions(4096, 4096, 2)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "res" / "packages" / "01_karelia.pkg"
            pkg.parent.mkdir(parents=True)
            wide_entry = "content/Environment/wide_AM.dds"
            small_entry = "content/Environment/small_AM.dds"

            def make_dds(w, h):
                buf = io.BytesIO()
                Image.new("RGBA", (w, h), (90, 120, 60, 255)).save(buf, format="DDS", pixel_format="DXT5")
                return buf.getvalue()

            with zipfile.ZipFile(pkg, "w") as zf:
                zf.writestr("spaces/01_karelia/space.bin", b"")
                zf.writestr(wide_entry, make_dds(2048, 1024))
                zf.writestr(small_entry, make_dds(128, 128))

            catalog = wot_discovery.scan_map_albedo(tmp, "01_karelia")
            assets = [catalog[wide_entry], catalog[small_entry]]
            out_wotmod = root / "karelia_albedo.wotmod"
            map_spec = wot_discovery.make_map_spec("01_karelia")

            def fake_encode(image, fmt, mips, *_args, **_kwargs):
                w, h = image.size
                cnt = int(mips) if int(mips) > 0 else 1
                hdr = wot_common.build_dds_header(w, h, cnt, fmt)
                payload = sum(wot_common.calc_dxt_mip_size(max(1, w >> i), max(1, h >> i), fmt) for i in range(cnt))
                return hdr + (b"\xff" * payload)

            with mock.patch.object(map_textures, "DEFAULT_MAP_CACHE_DIR", str(root / "cache")), \
                 mock.patch.object(map_textures, "_extract_pkg_dds_as_rgba", side_effect=lambda *_a, **_k: Image.new("RGBA", (64, 64), (90, 120, 60, 255))), \
                 mock.patch.object(map_textures, "_upscale_rgb", side_effect=lambda rgb, *_a, **_k: rgb), \
                 mock.patch.object(map_textures, "_texconv_encode", side_effect=fake_encode):
                map_textures.build_map_selection(tmp, map_spec, assets, 4, None, None, output_path=out_wotmod, mark_badges=False)

            ok, detail = map_textures.validate_map_build(tmp, map_spec, out_wotmod)
            self.assertTrue(ok, detail)
            with zipfile.ZipFile(out_wotmod, "r") as zf:
                wide_info = map_textures.checked_dds(zf.read(f"res/{wide_entry}"))
                small_info = map_textures.checked_dds(zf.read(f"res/{small_entry}"))
                self.assertEqual((wide_info["width"], wide_info["height"]), (4096, 2048))
                self.assertEqual((small_info["width"], small_info["height"]), (512, 512))

    def _make_synthetic_client(self, root: Path, version: str = "2.4.2.0"):
        game_dir = root / "client"
        mods_dir = game_dir / "mods" / version
        res_dir = game_dir / "res"
        pkg_dir = res_dir / "packages"
        mods_dir.mkdir(parents=True)
        pkg_dir.mkdir(parents=True)
        with zipfile.ZipFile(pkg_dir / "01_dummy.pkg", "w"):
            pass
        (game_dir / "paths.xml").write_text(
            f"<root><Paths><Path mask='*.wotmod'>./mods/{version}</Path></Paths><Packages><Package>./res/packages/01_dummy.pkg</Package></Packages></root>",
            encoding="utf-8",
        )
        (game_dir / "version.xml").write_text(f"<version.xml><version>v.{version} #1007</version></version.xml>", encoding="utf-8")

        tdl = wot_common.BWNode("texture_detail_levels.xml", wot_common.TYPE_SECTION)
        for d in ("vehicles", "content", "maps"):
            dn = wot_common.BWNode("directory", wot_common.TYPE_SECTION)
            dn.children.append(wot_common.BWNode("path", wot_common.TYPE_STRING, d))
            rule = wot_common.BWNode("rule", wot_common.TYPE_SECTION)
            rule.children.append(wot_common.BWNode("pattern", wot_common.TYPE_STRING, ".*"))
            rule.children.append(wot_common.BWNode("lodMode", wot_common.TYPE_INT, 1))
            dn.children.append(rule)
            tdl.children.append(dn)
        tdl_bytes = wot_common.encode_packed_xml(tdl)
        (res_dir / "system" / "data").mkdir(parents=True)
        (res_dir / "system" / "data" / "texture_detail_levels.xml").write_bytes(tdl_bytes)
        with zipfile.ZipFile(pkg_dir / "misc.pkg", "w") as zf:
            zf.writestr("system/data/texture_detail_levels.xml", tdl_bytes)
        eng = wot_common.BWNode("engine_config.xml", wot_common.TYPE_SECTION)
        (res_dir / "engine_config.xml").write_bytes(wot_common.encode_packed_xml(eng))
        strm = wot_common.BWNode("streaming_config.xml", wot_common.TYPE_SECTION)
        (res_dir / "streaming_config.xml").write_bytes(wot_common.encode_packed_xml(strm))
        return game_dir, mods_dir

    def test_plan_sync_detects_all_deltas_and_reaches_zero_after_apply(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game_dir, mods_dir = self._make_synthetic_client(root)
            out_dir = root / "MOD"
            out_dir.mkdir()

            tank_spec = {
                "key": "cruiser_iv",
                "wotmod": "cruiser_iv_4k.wotmod",
                "nation": "british",
                "vehicle_dir": "GB59_Cruiser_Mk_IV",
                "display_name": "Cruiser IV",
                "textures": [("Hull_01_AM", "vehicles.pkg", 1024, 1024, 4096, 4096, "DXT1", "AM")],
            }
            tank_spec_with_chassis = {
                **tank_spec,
                "textures": [
                    ("Hull_01_AM", "vehicles.pkg", 1024, 1024, 4096, 4096, "DXT1", "AM"),
                    ("Chassis_01_AM", "vehicles.pkg", 512, 512, 2048, 2048, "DXT1", "AM"),
                ],
            }
            with zipfile.ZipFile(game_dir / "res" / "packages" / "vehicles.pkg", "w") as archive:
                for rel_base, *_ in tank_spec_with_chassis["textures"]:
                    archive.writestr(f"vehicles/british/GB59_Cruiser_Mk_IV/{rel_base}_hd.dds", b"DDS " + rel_base.encode())

            cfg = {
                "game_dir": str(game_dir),
                "profile": "enthusiast",
                "include_camos": False,
                "shadows": {
                    "dynamic_shadows": False,
                    "water_effects": False,
                    "terrain_visuals": False,
                    "cpu_io_tuning": False,
                    "frame_pacing": False,
                },
                "tanks": [{
                    "key": "cruiser_iv",
                    "wotmod": "cruiser_iv_4k.wotmod",
                    "nation": "british",
                    "vehicle_dir": "GB59_Cruiser_Mk_IV",
                    "display_name": "Cruiser IV",
                    "enabled": True,
                    "include_chassis": False,
                    "mark_badges": False,
                }],
                "maps": [],
            }

            def fake_build_tank(**kwargs):
                spec = kwargs["tank_spec"]
                mark = kwargs.get("mark_badges", False)
                entries = {}
                for rel_base, *_ in spec["textures"]:
                    entries[f"res/vehicles/{spec['nation']}/{spec['vehicle_dir']}/{rel_base}_hd.dds"] = b"DDS "
                    entries[f"res/vehicles/{spec['nation']}/{spec['vehicle_dir']}/{rel_base}.dds"] = b"DDS "
                out_p = str(out_dir / spec["wotmod"])
                recipe = build_mod.tank_recipe_digest(str(game_dir), spec, kwargs["am_model"], kwargs["anm_model"])
                wot_common.write_wotmod_stored(
                    out_p,
                    entries,
                    meta={
                        "id": f"local.tank4k.{kwargs['tank_key']}",
                        "version": "1.1.0",
                        "name": spec["display_name"],
                        "description": f"Test{' [MIP badges] ' + build_mod.BADGE_RULES_TAG if mark else ''} [recipe:{recipe}]",
                    },
                )
                return out_p

            def _resolve(c, _gd, include_disabled=False):
                t = c["tanks"][0]
                if not include_disabled and not t.get("enabled", True):
                    return {}
                return {"cruiser_iv": tank_spec_with_chassis if t.get("include_chassis") else tank_spec}

            with mock.patch.object(unified_core, "resolve_albedo_tank_specs", side_effect=_resolve), \
                 mock.patch.object(unified_core, "build_texture_wotmod", side_effect=fake_build_tank):
                p0 = unified_core.plan_sync(str(game_dir), str(out_dir), cfg)
                self.assertTrue(p0["core_build"])
                self.assertEqual(p0["tanks_build"], ["cruiser_iv"])
                self.assertGreater(p0["total_actions"], 0)

                unified_core.apply_unified(str(game_dir), cfg, out_dir=str(out_dir), apply_native=False)
                p1 = unified_core.plan_sync(str(game_dir), str(out_dir), cfg)
                self.assertEqual(p1["total_actions"], 0, p1)

                cfg["am_model"] = "different-model"
                self.assertEqual(unified_core.plan_sync(str(game_dir), str(out_dir), cfg)["tanks_build"], ["cruiser_iv"])
                del cfg["am_model"]

                # Core-only change should NOT rebuild tanks
                cfg["shadows"]["cpu_io_tuning"] = True
                p2 = unified_core.plan_sync(str(game_dir), str(out_dir), cfg)
                self.assertTrue(p2["core_build"])
                self.assertEqual(p2["tanks_build"], [])
                self.assertEqual(p2["total_actions"], 1)
                unified_core.apply_unified(str(game_dir), cfg, out_dir=str(out_dir), apply_native=False)
                self.assertEqual(unified_core.plan_sync(str(game_dir), str(out_dir), cfg)["total_actions"], 0)

                # Tank chassis toggle should flag ONLY that tank (not Core)
                cfg["tanks"][0]["include_chassis"] = True
                p3 = unified_core.plan_sync(str(game_dir), str(out_dir), cfg)
                self.assertFalse(p3["core_build"])
                self.assertEqual(p3["tanks_build"], ["cruiser_iv"])
                unified_core.apply_unified(str(game_dir), cfg, out_dir=str(out_dir), apply_native=False)
                self.assertEqual(unified_core.plan_sync(str(game_dir), str(out_dir), cfg)["total_actions"], 0)

                # Tank mark_badges toggle should flag ONLY that tank
                cfg["tanks"][0]["mark_badges"] = True
                p4 = unified_core.plan_sync(str(game_dir), str(out_dir), cfg)
                self.assertFalse(p4["core_build"])
                self.assertEqual(p4["tanks_build"], ["cruiser_iv"])
                unified_core.apply_unified(str(game_dir), cfg, out_dir=str(out_dir), apply_native=False)
                p4_complete = unified_core.plan_sync(str(game_dir), str(out_dir), cfg)
                self.assertEqual(p4_complete["total_actions"], 0, p4_complete)

                # Orphan removed tank archive + unrelated user mod
                wot_common.write_wotmod_stored(
                    str(mods_dir / "old_tank_4k.wotmod"),
                    {"res/vehicles/a.dds": b"1"},
                    meta={"id": "local.tank4k.old_tank", "version": "1.1.0", "name": "Old", "description": "Old"},
                )
                wot_common.write_wotmod_stored(
                    str(mods_dir / "user_xvm.wotmod"),
                    {"res/xvm.txt": b"1"},
                    meta={"id": "com.user.xvm", "version": "1.0.0", "name": "XVM", "description": "User mod"},
                )
                p5 = unified_core.plan_sync(str(game_dir), str(out_dir), cfg)
                self.assertEqual(p5["tanks_remove"], ["old_tank_4k.wotmod"])
                unified_core.apply_unified(str(game_dir), cfg, out_dir=str(out_dir), apply_native=False)
                self.assertFalse((mods_dir / "old_tank_4k.wotmod").exists())
                self.assertTrue((mods_dir / "user_xvm.wotmod").exists())
                self.assertEqual(unified_core.plan_sync(str(game_dir), str(out_dir), cfg)["total_actions"], 0)

                # Native blocked when EXE mismatches / version_match=False
                p_blocked = unified_core.plan_sync(
                    str(game_dir),
                    str(out_dir),
                    cfg,
                    native_status={"needs_apply": True, "version_match": False, "blocked_reason": "EXE MISMATCH"},
                )
                self.assertFalse(p_blocked["native_apply"])
                self.assertEqual(p_blocked["native_blocked_reason"], "EXE MISMATCH")

    def test_map_enabled_toggle_controls_merged_deployment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game_dir, mods_dir = self._make_synthetic_client(root)
            out_dir = root / "MOD"
            out_dir.mkdir()

            def _make_map(map_id, wotmod_name, dds_entry):
                manifest = {"version": 1, "map_id": map_id, "scale": 2, "marked": False, "sources": {dds_entry: {"sha256": "test"}}}
                prefix = map_textures._MANIFEST_PREFIXES[0]
                meta_xml = (
                    f"<root><id>local.wotgim.map.{map_id}</id><version>1.0.0</version>"
                    f"<name>{map_id}</name><description>WOT G.I.M Map build</description>"
                    f"<!--{prefix}{json.dumps(manifest)}--></root>\n"
                ).encode("utf-8")
                wot_common.write_wotmod_stored(
                    str(out_dir / wotmod_name),
                    {
                        f"res/{dds_entry}": b"DDS_DATA",
                        "meta.xml": meta_xml,
                    },
                )

            _make_map("01_karelia", "wotgim_map_karelia.wotmod", "maps/karelia_AM.dds")
            _make_map("04_himmelsdorf", "wotgim_map_himmelsdorf.wotmod", "maps/himmel_AM.dds")

            cfg = {
                "game_dir": str(game_dir),
                "profile": "enthusiast",
                "include_camos": False,
                "shadows": {k: False for k in unified_core.DEFAULT_SHADOWS_CONFIG if isinstance(unified_core.DEFAULT_SHADOWS_CONFIG[k], bool)},
                "tanks": [],
                "maps": [
                    {"key": "karelia", "map_id": "01_karelia", "name": "Karelia", "wotmod": "wotgim_map_karelia.wotmod", "enabled": True, "scale": 2, "mark_badges": False, "textures": ["maps/karelia_AM.dds"]},
                    {"key": "himmelsdorf", "map_id": "04_himmelsdorf", "name": "Himmelsdorf", "wotmod": "wotgim_map_himmelsdorf.wotmod", "enabled": True, "scale": 2, "mark_badges": False, "textures": ["maps/himmel_AM.dds"]},
                ],
            }

            with mock.patch.object(unified_core, "validate_map_build", return_value=(True, "ok")):
                unified_core.apply_unified(str(game_dir), cfg, out_dir=str(out_dir), apply_native=False)
                merged = mods_dir / unified_core.MAPS_WOTMOD
                self.assertTrue(merged.is_file())
                with zipfile.ZipFile(merged, "r") as zf:
                    self.assertIn("res/maps/karelia_AM.dds", zf.namelist())
                    self.assertIn("res/maps/himmel_AM.dds", zf.namelist())
                self.assertEqual(unified_core.plan_sync(str(game_dir), str(out_dir), cfg)["total_actions"], 0)

                # Disable himmelsdorf -> maps_deploy=True, removed from merged archive, local file preserved
                cfg["maps"][1]["enabled"] = False
                p_dis = unified_core.plan_sync(str(game_dir), str(out_dir), cfg)
                self.assertTrue(p_dis["maps_deploy"])
                self.assertEqual(p_dis["maps_build"], [])
                unified_core.deploy_configured_maps(str(game_dir), str(out_dir), cfg)
                with zipfile.ZipFile(merged, "r") as zf:
                    self.assertIn("res/maps/karelia_AM.dds", zf.namelist())
                    self.assertNotIn("res/maps/himmel_AM.dds", zf.namelist())
                self.assertTrue((out_dir / "wotgim_map_himmelsdorf.wotmod").is_file())
                self.assertEqual(unified_core.plan_sync(str(game_dir), str(out_dir), cfg)["total_actions"], 0)

    def test_apply_sync_endpoint_dispatches_only_needed_subjobs_and_short_circuits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game_dir, _mods_dir = self._make_synthetic_client(root)
            out_dir = root / "MOD"
            out_dir.mkdir()
            cfg_path = root / "config.json"
            cfg = {
                "game_dir": str(game_dir),
                "profile": "enthusiast",
                "include_camos": False,
                "shadows": {
                    "dynamic_shadows": False,
                    "water_effects": False,
                    "terrain_visuals": False,
                    "cpu_io_tuning": False,
                    "frame_pacing": False,
                    "exe_shadow_patch": False,
                    "extend_shadow_detail": False,
                    "volumetric_godrays": False,
                    "asm_static_shadows": False,
                    "universal_atlas": False,
                },
                "tanks": [],
                "maps": [],
            }
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

            with mock.patch.object(unified_web_gui, "DEFAULT_OUT_DIR", str(out_dir)), \
                 mock.patch.object(unified_core, "DEFAULT_OUT_DIR", str(out_dir)):
                unified_core.apply_unified(str(game_dir), cfg, out_dir=str(out_dir), apply_native=False)

                srv, port = unified_web_gui.start_server(port=18753, config_path=str(cfg_path))
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    base = f"http://127.0.0.1:{port}"
                    req1 = urllib.request.Request(
                        f"{base}/api/actions/apply-core",
                        data=b"{}",
                        headers=_auth_headers(base),
                        method="POST",
                    )
                    with urllib.request.urlopen(req1, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        body1 = json.loads(resp.read().decode("utf-8"))
                        self.assertTrue(body1.get("already_synced"))

                    # Mutate Core-only setting -> should dispatch exactly 1 subjob (Unified Core)
                    cfg["shadows"]["cpu_io_tuning"] = True
                    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
                    req2 = urllib.request.Request(
                        f"{base}/api/actions/apply-core",
                        data=b"{}",
                        headers=_auth_headers(base),
                        method="POST",
                    )
                    with urllib.request.urlopen(req2, timeout=5) as resp:
                        self.assertEqual(resp.status, 202)
                        body2 = json.loads(resp.read().decode("utf-8"))
                        self.assertEqual(body2.get("subjobs"), 1)

                    import time
                    deadline = time.monotonic() + 5.0
                    while time.monotonic() < deadline:
                        with urllib.request.urlopen(f"{base}/api/status", timeout=5) as st_resp:
                            st = json.loads(st_resp.read().decode("utf-8"))
                            if not st.get("job_running"):
                                break
                        time.sleep(0.05)

                    req3 = urllib.request.Request(
                        f"{base}/api/actions/apply-core",
                        data=b"{}",
                        headers=_auth_headers(base),
                        method="POST",
                    )
                    with urllib.request.urlopen(req3, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        body3 = json.loads(resp.read().decode("utf-8"))
                        self.assertTrue(body3.get("already_synced"))
                finally:
                    srv.shutdown()
                    srv.server_close()
                    t.join(timeout=2)

    def test_failed_web_core_keeps_existing_shadow_before_cleanup_and_native_apply(self):
        import time

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game_dir, mods_dir = self._make_synthetic_client(root)
            out_dir = root / "MOD"
            out_dir.mkdir()
            predecessor = mods_dir / "zz_eu_dynamic_tank_shadows.wotmod"
            wot_common.write_wotmod_stored(str(predecessor), {"res/shadow": b"working"})
            expected = predecessor.read_bytes()
            config_path = root / "config.json"
            config_path.write_text(json.dumps({"game_dir": str(game_dir), "tanks": [], "maps": [],
                                               "include_camos": False}), encoding="utf-8")
            manager = unified_web_gui.JobManager(max_parallel=2)
            with (
                mock.patch.object(unified_web_gui, "DEFAULT_OUT_DIR", str(out_dir)),
                mock.patch.object(unified_web_gui, "_inspect_native_shadow",
                                  return_value={"needs_apply": True, "version_match": True}),
                mock.patch.object(unified_web_gui, "build_unified_core_wotmod",
                                  side_effect=RuntimeError("Unexpected stock FXO hash")),
                mock.patch.object(unified_web_gui, "apply_native_profile") as native,
            ):
                status, _ = unified_web_gui._dispatch_apply_sync(str(config_path), manager)
                self.assertEqual(status, 202)
                deadline = time.monotonic() + 5
                while manager.is_running() and time.monotonic() < deadline:
                    threading.Event().wait(0.01)
                self.assertFalse(manager.is_running())
                native.assert_not_called()
            self.assertEqual(predecessor.read_bytes(), expected)
            self.assertEqual({job["target"]: job["status"] for job in manager.snapshot()},
                             {"core": "error", "cleanup": "skipped", "native": "skipped"})

    def test_ov_upscaler_shared_pool_concurrent_callers_and_cancel(self):
        ov_upscaler.reset_tile_pools()
        try:
            dev_calls = {"GPU": 0, "NPU": 0, "CPU": 0}
            dev_lock = threading.Lock()
            cancel_target = threading.Event()
            cancel_started = threading.Event()

            class _FakeInferReq:
                def __init__(self, dev):
                    self.dev = dev

                def infer(self, inputs):
                    inp = next(iter(inputs.values()))
                    with dev_lock:
                        dev_calls[self.dev] = dev_calls.get(self.dev, 0) + 1
                    # Detect caller #2 by its distinct red channel (20/255) for deterministic cancel test
                    if abs(float(inp[0, 0, 0, 0]) - (20.0 / 255.0)) < 0.01:
                        cancel_started.set()
                        cancel_target.wait(timeout=1.0)
                    out = np.repeat(np.repeat(inp, 4, axis=2), 4, axis=3)
                    return {0: out}

            class _FakeCompiled:
                def __init__(self, dev):
                    self.dev = dev

                def create_infer_request(self):
                    return _FakeInferReq(self.dev)

            def fake_resolve(mode):
                return ["GPU", "NPU", "CPU"] if "cpu" in mode else ["GPU", "NPU"]

            def fake_compile(_model, dev, **_kwargs):
                return _FakeCompiled(dev)

            with mock.patch.object(ov_upscaler, "_resolve_devices", side_effect=fake_resolve), \
                 mock.patch.object(ov_upscaler, "_get_compiled_model", side_effect=fake_compile):

                # 1) 6 concurrent callers on gpu+npu, cancelling caller index 2 mid-flight
                results = {}
                errors = {}
                call_events = {i: (cancel_target if i == 2 else threading.Event()) for i in range(1, 7)}

                def _worker(idx):
                    color = (idx * 10, idx * 20, idx * 30)
                    im = Image.new("RGB", (64, 64), color)
                    try:
                        results[idx] = ov_upscaler.upscale_rgb_openvino(
                            im, "dummy-model", compute_mode="gpu+npu", cancel_event=call_events[idx],
                        )
                    except BaseException as exc:
                        errors[idx] = exc

                threads = [threading.Thread(target=_worker, args=(i,)) for i in range(1, 7)]
                for th in threads:
                    th.start()
                self.assertTrue(cancel_started.wait(timeout=2.0))
                cancel_target.set()
                for th in threads:
                    th.join(timeout=5.0)

                self.assertIsInstance(errors.get(2), InterruptedError)
                for idx in (1, 3, 4, 5, 6):
                    self.assertNotIn(idx, errors)
                    out_im = results[idx]
                    self.assertEqual(out_im.size, (256, 256))
                    self.assertEqual(out_im.getpixel((0, 0)), (idx * 10, idx * 20, idx * 30))
                    self.assertEqual(out_im.getpixel((255, 255)), (idx * 10, idx * 20, idx * 30))

                # 2) CPU straggler guard: 1-tile image (< CPU_STRAGGLER_MIN_QUEUE=4) on gpu+npu+cpu skips CPU
                dev_calls["CPU"] = 0
                small = Image.new("RGB", (64, 64), (77, 88, 99))
                out_small = ov_upscaler.upscale_rgb_openvino(small, "dummy-model", compute_mode="gpu+npu+cpu")
                self.assertEqual(out_small.size, (256, 256))
                self.assertEqual(out_small.getpixel((0, 0)), (77, 88, 99))
                self.assertEqual(dev_calls["CPU"], 0)
        finally:
            ov_upscaler.reset_tile_pools()

    def test_parallel_build_map_selection_deterministic_and_cancellable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            packages = root / "res" / "packages"
            packages.mkdir(parents=True)
            (root / "version.xml").write_text("<version.xml><version> v.2.4.2.0 #1 </version></version.xml>", encoding="utf-8")

            entries = [f"maps/ensk_tile_{i:02d}_AM.dds" for i in range(1, 5)]
            with zipfile.ZipFile(packages / "28_ensk_big.pkg", "w") as zf:
                zf.writestr("spaces/28_ensk_big/space.bin", b"")
                for i, entry in enumerate(entries, start=1):
                    buf = io.BytesIO()
                    Image.new("RGBA", (64, 64), (i * 40, 120, 200, 255)).save(buf, format="DDS", pixel_format="DXT5")
                    zf.writestr(entry, buf.getvalue())

            map_spec = wot_discovery.make_map_spec("28_ensk_big")
            catalog = wot_discovery.scan_map_albedo(str(root), "28_ensk_big")
            assets = [catalog[e] for e in entries]

            def fake_extract(archives, package, members, *_args, **_kwargs):
                with Image.open(io.BytesIO(archives[package].read(members[0]))) as im:
                    return im.convert("RGBA")

            def fake_encode(image, fmt, *_args, **_kwargs):
                buf = io.BytesIO()
                image.save(buf, format="DDS", pixel_format=fmt)
                return buf.getvalue()

            out1 = root / "out1.wotmod"
            out2 = root / "out2.wotmod"
            events = []
            with (
                mock.patch.object(map_textures, "DEFAULT_MAP_CACHE_DIR", str(root / "map_cache")),
                mock.patch.object(map_textures, "_extract_pkg_dds_as_rgba", side_effect=fake_extract),
                mock.patch.object(map_textures, "_upscale_rgb", side_effect=lambda rgb, *_a, **_k: rgb.resize((rgb.width * 2, rgb.height * 2), Image.Resampling.NEAREST)),
                mock.patch.object(map_textures, "_texconv_encode", side_effect=fake_encode),
            ):
                map_textures.build_map_selection(
                    str(root), map_spec, assets, 2, events.append, threading.Event(),
                    output_path=str(out1), cpu_workers=4,
                )
                map_textures.build_map_selection(
                    str(root), map_spec, assets, 2, None, threading.Event(),
                    output_path=str(out2), cpu_workers=4,
                )

            with zipfile.ZipFile(out1) as zf1, zipfile.ZipFile(out2) as zf2:
                self.assertEqual(zf1.namelist(), zf2.namelist())
            ok, detail = map_textures.validate_map_build(str(root), map_spec, out1)
            self.assertTrue(ok, detail)
            self.assertEqual(len(events), 4)
            self.assertEqual(events[-1]["current"], 4)
            self.assertEqual(events[-1]["total"], 4)

            cancel_ev = threading.Event()
            cancel_ev.set()
            with self.assertRaises(build_mod.BuildCancelled):
                map_textures.build_map_selection(
                    str(root), map_spec, assets, 2, None, cancel_ev,
                    output_path=str(root / "cancelled.wotmod"), cpu_workers=4,
                )

    def test_effective_compute_mode_respects_use_npu_flag(self):
        cases = [
            ("", True, "auto"),
            ("auto", True, "auto"),
            ("auto", False, "auto-no-npu"),
            ("gpu+npu", True, "gpu+npu"),
            ("gpu+npu+cpu", True, "gpu+npu+cpu"),
            ("npu", True, "npu"),
            ("gpu", True, "gpu"),
            ("gpu+npu", False, "gpu"),
            ("gpu+npu+cpu", False, "gpu+cpu"),
            ("npu", False, "gpu"),
            ("gpu", False, "gpu"),
        ]
        for mode, use_npu, expected in cases:
            with self.subTest(mode=mode, use_npu=use_npu):
                self.assertEqual(unified_core.effective_compute_mode(mode, use_npu), expected)

    def test_global_scheduler_cross_model_and_adaptive_ewma_guard(self):
        import time

        ov_upscaler.reset_tile_pools()
        try:
            dev_calls = {"GPU": 0, "CPU": 0}
            dev_lock = threading.Lock()

            class _FakeInferReq:
                def __init__(self, dev):
                    self.dev = dev

                def infer(self, inputs):
                    inp = next(iter(inputs.values()))
                    time.sleep(0.08 if self.dev == "CPU" else 0.002)
                    with dev_lock:
                        dev_calls[self.dev] = dev_calls.get(self.dev, 0) + 1
                    out = np.repeat(np.repeat(inp, 4, axis=2), 4, axis=3)
                    return {0: out}

            class _FakeCompiled:
                def __init__(self, dev):
                    self.dev = dev

                def create_infer_request(self):
                    return _FakeInferReq(self.dev)

            with mock.patch.object(ov_upscaler, "_resolve_devices", return_value=["GPU", "CPU"]), \
                 mock.patch.object(ov_upscaler, "_get_compiled_model", side_effect=lambda _m, d, **_kw: _FakeCompiled(d)):

                results = {}
                errors = {}

                def _run(model_name, color):
                    try:
                        im = Image.new("RGB", (512, 512), color)
                        results[model_name] = ov_upscaler.upscale_rgb_openvino(
                            im, model_name, compute_mode="auto",
                        )
                    except BaseException as exc:
                        errors[model_name] = exc

                t1 = threading.Thread(target=_run, args=("model-alpha", (30, 60, 90)))
                t2 = threading.Thread(target=_run, args=("model-beta", (140, 170, 200)))
                t1.start()
                t2.start()
                t1.join(timeout=10.0)
                t2.join(timeout=10.0)

                self.assertEqual(errors, {})
                self.assertEqual(results["model-alpha"].size, (2048, 2048))
                self.assertEqual(results["model-beta"].size, (2048, 2048))
                self.assertEqual(results["model-alpha"].getpixel((0, 0)), (30, 60, 90))
                self.assertEqual(results["model-alpha"].getpixel((2047, 2047)), (30, 60, 90))
                self.assertEqual(results["model-beta"].getpixel((0, 0)), (140, 170, 200))
                self.assertEqual(results["model-beta"].getpixel((2047, 2047)), (140, 170, 200))
                self.assertGreater(dev_calls["GPU"], dev_calls["CPU"])
        finally:
            ov_upscaler.reset_tile_pools()

    def test_job_manager_parallel_targets_with_exclusive_and_dependency_barriers(self):
        import time

        jm = unified_web_gui.JobManager(max_parallel=3)
        lock = threading.Lock()
        active = set()
        events = []
        map_barrier = threading.Barrier(2, timeout=3.0)
        errors = []

        def _cleanup(_pcb, _ce):
            with lock:
                self.assertEqual(active, set())
                active.add("cleanup")
                events.append("cleanup_start")
            time.sleep(0.02)
            with lock:
                active.discard("cleanup")
                events.append("cleanup_end")

        def _core(_pcb, _ce):
            with lock:
                if "cleanup_end" not in events:
                    errors.append("core started before cleanup_end")
                active.add("core")
                events.append("core_start")
            time.sleep(0.02)
            with lock:
                active.discard("core")
                events.append("core_end")

        def _make_map(name):
            def _map_fn(_pcb, _ce):
                with lock:
                    if "cleanup_end" not in events:
                        errors.append(f"{name} started before cleanup_end")
                    active.add(name)
                map_barrier.wait()
                with lock:
                    active.discard(name)
                    events.append(f"{name}_end")
            return _map_fn

        def _deploy(_pcb, _ce):
            with lock:
                if "map_a_end" not in events or "map_b_end" not in events:
                    errors.append(f"maps_deploy started early: {events}")
                events.append("maps_deploy_end")

        def _batch(_pcb, _ce):
            return None

        subjobs = [
            ("Cleanup", "cleanup", _cleanup, {"exclusive": True}),
            ("Core", "core", _core),
            ("Map A", "map:a", _make_map("map_a")),
            ("Map B", "map:b", _make_map("map_b")),
            ("Deploy Maps", "maps_deploy", _deploy, {"depends_on": ["map:a", "map:b"]}),
        ]

        self.assertTrue(jm.start("Batch", _batch, subjobs=subjobs))
        deadline = time.monotonic() + 5.0
        snap = []
        while time.monotonic() < deadline:
            snap = jm.snapshot()
            if len(snap) == 5 and all(j["status"] not in ("queued", "running") for j in snap):
                break
            time.sleep(0.02)

        snap = jm.snapshot()
        self.assertEqual(errors, [])
        self.assertEqual([j["status"] for j in snap], ["done"] * 5)
        self.assertIn("maps_deploy_end", events)

    def test_auto_compute_mode_vulkan_fallback_when_no_ov_accelerator(self):
        im = Image.new("RGB", (32, 32), (10, 20, 30))
        expected_vk = Image.new("RGB", (128, 128), (11, 22, 33))
        expected_ov = Image.new("RGB", (128, 128), (44, 55, 66))

        with (
            mock.patch.object(ov_upscaler, "has_openvino_model", return_value=True),
            mock.patch.object(build_mod, "_has_realesrgan_model", return_value=True),
            mock.patch.object(ov_upscaler, "has_hardware_accelerator", return_value=False),
            mock.patch.object(build_mod, "_run_realesrgan_rgb", return_value=expected_vk) as vk_mock,
            mock.patch.object(ov_upscaler, "upscale_rgb_openvino", return_value=expected_ov) as ov_mock,
        ):
            out = build_mod._upscale_rgb(im, __file__, "ultrasharp-4x", compute_mode="auto")
            self.assertIs(out, expected_vk)
            vk_mock.assert_called_once()
            ov_mock.assert_not_called()

        with (
            mock.patch.object(ov_upscaler, "has_openvino_model", return_value=True),
            mock.patch.object(build_mod, "_has_realesrgan_model", return_value=True),
            mock.patch.object(ov_upscaler, "has_hardware_accelerator", return_value=True),
            mock.patch.object(build_mod, "_run_realesrgan_rgb", return_value=expected_vk) as vk_mock,
            mock.patch.object(ov_upscaler, "upscale_rgb_openvino", return_value=expected_ov) as ov_mock,
        ):
            out = build_mod._upscale_rgb(im, __file__, "ultrasharp-4x", compute_mode="auto")
            self.assertIs(out, expected_ov)
            ov_mock.assert_called_once()
            vk_mock.assert_not_called()

    def test_core_engine_xml_cpu_io_tuning(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game_dir, _mods_dir = self._make_synthetic_client(root)

            out_dir = root / "MOD"
            out_dir.mkdir()
            cfg = {
                "game_dir": str(game_dir),
                "profile": "enthusiast",
                "tanks": [],
                "shadows": {
                    "dynamic_shadows": False,
                    "water_effects": False,
                    "terrain_visuals": False,
                    "cpu_io_tuning": True,
                },
            }
            res = unified_core.build_unified_core_wotmod(str(game_dir), cfg, out_dir=str(out_dir))
            with zipfile.ZipFile(res["path"], "r") as zf:
                e_node = wot_common.decode_packed_xml(zf.read("res/engine_config.xml"))
                self.assertIs(e_node.find_value("renderer/globalIBSize"), None)
                self.assertIs(e_node.find_value("renderer/globalVBSize"), None)
                self.assertIs(e_node.find_value("globalIBSize"), None)
                self.assertIs(e_node.find_value("globalVBSize"), None)
                self.assertIs(e_node.find_value("enableBalanceCPU"), None)
                self.assertEqual(e_node.find_value("animation/streamCacheSizeKB"), 131072)
                self.assertEqual(e_node.find_value("soundMgr/WWISE_adv_profile/memoryManager_64bit/IOPoolSize"), 32)
                self.assertEqual(e_node.find_value("soundMgr/WWISE_adv_profile/memoryManager_64bit/IOGranularity"), 64)
                self.assertNotIn("res/system/data/hierarchical_depth_settings.xml", zf.namelist())

    def test_server_auto_shutdown_after_last_sse_client_disconnects(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({"game_dir": tmp, "profile": "enthusiast", "tanks": []}, f)
            srv, port = unified_web_gui.start_server(
                port=18761,
                config_path=cfg_path,
                auto_shutdown_grace=0.15,
                initial_timeout_sec=10.0,
            )
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{port}"
                with urllib.request.urlopen(f"{base}/favicon.ico", timeout=5) as fav:
                    self.assertEqual(fav.status, 200)
                    self.assertIn("image/x-icon", fav.headers.get("Content-Type", ""))

                with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
                    conn.request("GET", "/api/events")
                    with closing(conn.getresponse()) as resp:
                        self.assertEqual(resp.status, 200)
                        # Read initial state event before disconnecting
                        line = resp.fp.readline()
                        self.assertTrue(line.startswith(b"event: state"))

                # After SSE client disconnects, server should auto-shutdown cleanly within 2s
                t.join(timeout=2.5)
                self.assertFalse(t.is_alive(), "Server did not auto-shutdown after last SSE client closed")
            finally:
                srv.shutdown()
                srv.server_close()
                t.join(timeout=2)

    def test_legacy_config_wotmod_normalization_and_xml_detection(self):
        import patch_xml_optimizations as pxo

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            cfg_path.write_text(json.dumps({
                "game_dir": str(root),
                "tanks": [
                    {"key": "e50m", "wotmod": "e50m_4k.wotmod", "nation": "german", "vehicle_dir": "G73_E50_Ausf_M"},
                    {"key": "custom", "wotmod": "my_custom_pack.wotmod", "nation": "german", "vehicle_dir": "G01_Custom"},
                ],
                "maps": [
                    {"key": "tundra", "map_id": "63_tundra", "wotmod": "tundra_albedo.wotmod"},
                    {"key": "ensk_big", "map_id": "06_ensk_big", "wotmod": "custom_ensk.wotmod"},
                ],
            }), encoding="utf-8")
            loaded = wot_discovery.load_config(str(cfg_path))
            self.assertEqual(loaded["tanks"][0]["wotmod"], "wotgim_tank_e50m.wotmod")
            self.assertEqual(loaded["tanks"][1]["wotmod"], "my_custom_pack.wotmod")
            self.assertEqual(loaded["maps"][0]["wotmod"], "wotgim_map_tundra.wotmod")
            self.assertEqual(loaded["maps"][1]["wotmod"], "custom_ensk.wotmod")
            self.assertEqual(
                wot_discovery.get_tank_spec_dict({"key": "felice", "wotmod": "felice_4k.wotmod", "nation": "italy", "vehicle_dir": "It35_Felice"}, str(root))["wotmod"],
                "wotgim_tank_felice.wotmod",
            )
            self.assertEqual(
                unified_core.get_configured_maps(loaded)[0]["wotmod"],
                "wotgim_map_tundra.wotmod",
            )

            mods_dir = root / "mods" / pxo.MOD_DIRECTORY
            mods_dir.mkdir(parents=True)
            (mods_dir / "wotgim_tank_e50m.wotmod").write_bytes(b"")
            self.assertTrue(pxo.has_4k_texture_mods(root))
            (mods_dir / "wotgim_tank_e50m.wotmod").unlink()
            (mods_dir / "zzz_wotgim_streaming.wotmod").write_bytes(b"")
            self.assertTrue(pxo.has_4k_texture_mods(root))


if __name__ == "__main__":
    unittest.main()
