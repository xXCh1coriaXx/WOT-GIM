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
from unittest import mock
from pathlib import Path
from urllib.parse import urlencode

from PIL import Image

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
UNIFIED_DIR = os.path.join(REPO_ROOT, "unified")
TEXTURES_SCRIPTS = os.path.join(REPO_ROOT, "textures", "scripts")
SHADOWS_DIR = os.path.join(REPO_ROOT, "shadows")
for _p in (TEXTURES_SCRIPTS, SHADOWS_DIR, UNIFIED_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import wot_common  # noqa: E402
import unified_core  # noqa: E402
import verify_unified  # noqa: E402
import wot_discovery  # noqa: E402

# Load unified/web_gui.py under a unique module name so it never collides with textures/scripts/web_gui.py
_spec = importlib.util.spec_from_file_location("unified_web_gui", os.path.join(UNIFIED_DIR, "web_gui.py"))
assert _spec and _spec.loader
unified_web_gui = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(unified_web_gui)

GAME_DIR = os.environ.get("WOT_GAME_DIR", r"c:\Games\World_of_Tanks_EU_(2)")


class TestUnifiedCore(unittest.TestCase):
    @unittest.skipUnless(os.path.isdir(GAME_DIR), f"WoT client not found at {GAME_DIR}")
    def test_build_unified_core_wotmod(self):
        cfg = unified_core.ensure_unified_config()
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

                # Verify unified texture_detail_levels.xml has BOTH TankPort's 5 no-split rules AND 4K tank rules
                tdl = wot_common.decode_packed_xml(zf.read("res/system/data/texture_detail_levels.xml"))
                c_dir = next(c for c in tdl.children if c.name == "directory" and wot_common.bw_path_matches(c, "content"))
                v_dir = next(c for c in tdl.children if c.name == "directory" and wot_common.bw_path_matches(c, "vehicles"))
                c_pats = {r.find_value("pattern") for r in c_dir.children if r.name == "rule"}
                v_pats = {r.find_value("pattern") for r in v_dir.children if r.name == "rule"}
                for pat in (r".*_LM\.dds", r".*_(POS|ROT)_VAT\.dds", r".*_(GRAD|RAMP)\.dds"):
                    self.assertIn(pat, c_pats)
                for pat in (r".*_(POS|ROT)_VAT\.dds", r".*_(GRAD|RAMP)\.dds"):
                    self.assertIn(pat, v_pats)

                # Verify engine_config.xml & streaming_config.xml
                eng = wot_common.decode_packed_xml(zf.read("res/engine_config.xml"))
                expected_precache = "AUTO" if cfg["shadows"].get("frame_pacing", False) else "OFF"
                self.assertEqual(eng.find_value("renderer/StreamedTexturePrecache/Mode"), expected_precache)
                self.assertEqual(eng.find_value("renderer/maxDetailDistance"), 150)

                strm = wot_common.decode_packed_xml(zf.read("res/streaming_config.xml"))
                self.assertIsNone(strm.find("minScale"))
                self.assertEqual(strm.find_value("flatteningFactor"), 4)

    def test_apply_unified_cleanup_and_zero_vfs_collisions(self):
        with tempfile.TemporaryDirectory() as tmp:
            client_dir = os.path.join(tmp, "client")
            mods_dir = os.path.join(client_dir, "mods", "2.4.2.0")
            out_dir = os.path.join(tmp, "MOD")
            os.makedirs(mods_dir, exist_ok=True)
            os.makedirs(out_dir, exist_ok=True)

            # Seed superseded .wotmods in client mods_dir and out_dir
            for legacy in ("zz_eu_dynamic_tank_shadows.wotmod", "zz_eu_visual_optimizations.wotmod", "zzz_tank_4k_streaming.wotmod"):
                wot_common.write_wotmod_stored(os.path.join(mods_dir, legacy), {"res/dummy.txt": b"old"})
                wot_common.write_wotmod_stored(os.path.join(out_dir, legacy), {"res/dummy.txt": b"old"})

            # Seed one pre-built tank wotmod & camos_4k.wotmod in out_dir
            wot_common.write_wotmod_stored(os.path.join(out_dir, "cruiser_iv_4k.wotmod"), {"res/vehicles/british/test.dds": b"1"})
            camo = wot_common.CAMO_SPECS[0][0]
            packages = Path(client_dir) / "res" / "packages"
            packages.mkdir(parents=True)
            with zipfile.ZipFile(packages / "shared_content.pkg", "w") as zf:
                zf.writestr(camo, wot_common.build_dds_header(512, 512, 1, "DXT5"))
            signatures = wot_discovery.camo_source_signatures(wot_discovery.resolve_camo_specs(client_dir, {camo}))
            wot_common.write_wotmod_stored(os.path.join(out_dir, "camos_4k.wotmod"), {
                f"res/{camo}": b"2",
                "camos-source.json": json.dumps(signatures).encode(),
            })

            cfg = {
                "game_dir": client_dir,
                "profile": "enthusiast",
                "include_camos": True,
                "camo_textures": [camo],
                "tanks": [{"key": "cruiser_iv", "wotmod": "cruiser_iv_4k.wotmod", "nation": "british", "vehicle_dir": "GB59_Cruiser_Mk_IV", "enabled": True}],
                "shadows": dict(unified_core.DEFAULT_SHADOWS_CONFIG),
            }

            def _fake_core(game_dir, config, out_dir, progress_cb=None):
                p = os.path.join(out_dir, unified_core.CORE_WOTMOD)
                wot_common.write_wotmod_stored(p, {"res/engine_config.xml": b"eng"})
                return {"wotmod": unified_core.CORE_WOTMOD, "path": p, "size": 100, "entries": ["res/engine_config.xml"], "warnings": []}

            with (
                mock.patch.object(unified_core, "detect_client_paths", return_value={"valid": True, "version": "2.4.2.0", "mods_dir": mods_dir}),
                mock.patch.object(unified_core, "resolve_active_tank_specs", return_value={"cruiser_iv": {"wotmod": "cruiser_iv_4k.wotmod", "nation": "british", "vehicle_dir": "GB59_Cruiser_Mk_IV"}}),
                mock.patch.object(unified_core, "build_unified_core_wotmod", side_effect=_fake_core),
            ):
                res = unified_core.apply_unified(client_dir, cfg, out_dir=out_dir, build_missing_textures=False, apply_native=False)

            self.assertTrue(res["ok"])
            self.assertIn(unified_core.CORE_WOTMOD, res["synced"])
            self.assertTrue(os.path.isfile(os.path.join(mods_dir, unified_core.CORE_WOTMOD)))
            for legacy in ("zz_eu_dynamic_tank_shadows.wotmod", "zz_eu_visual_optimizations.wotmod", "zzz_tank_4k_streaming.wotmod"):
                self.assertFalse(os.path.isfile(os.path.join(mods_dir, legacy)))
                self.assertFalse(os.path.isfile(os.path.join(out_dir, legacy)))

            ok_sync, detail = verify_unified._check_sync_and_collisions(
                out_dir,
                mods_dir,
                {"cruiser_iv": {"wotmod": "cruiser_iv_4k.wotmod"}},
                include_camos=True,
            )
            self.assertTrue(ok_sync, detail)


class TestUnifiedWebGUI(unittest.TestCase):
    def test_full_resolution_texture_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            packages = root / "res" / "packages"
            packages.mkdir(parents=True)
            pkg = "vehicles_level_04_hd.pkg"
            entry = "vehicles/british/Test_Tank/_skin/Test/Hull_AM_hd.dds"
            cache = "Hull_AM_ultrasharp-4x_2048x1024.png"
            tank = {"key": "test", "nation": "british", "vehicle_dir": "Test_Tank"}
            cfg = root / "config.json"
            camo, camo_pkg = "vehicles/russian/Camouflage/patch_added.dds", "new_content.pkg"
            hd = camo.replace(".dds", "_hd.dds")
            cfg.write_text(json.dumps({"game_dir": tmp, "tanks": [tank], "camo_textures": [camo]}), encoding="utf-8")
            for archive, member, size in (
                (packages / pkg, entry, (1024, 512)),
                (root / "test_4k.wotmod", f"res/{entry}", (2048, 1024)),
                (packages / camo_pkg, camo, (256, 256)),
                (packages / "new_content_hd.pkg", hd, (512, 512)),
            ):
                data = io.BytesIO()
                Image.new("RGBA", size, (200, 30, 10, 96)).save(data, format="DDS", pixel_format="DXT5")
                with zipfile.ZipFile(archive, "w") as zf:
                    zf.writestr(member, data.getvalue())
            data = io.BytesIO()
            Image.new("RGBA", (2048, 2048), (20, 30, 40, 128)).save(data, format="DDS", pixel_format="DXT5")
            with zipfile.ZipFile(root / wot_common.CAMOS_WOTMOD, "w") as zf:
                zf.writestr(f"res/{camo}", b"sd")
                zf.writestr(f"res/{hd}", data.getvalue())
            icon = io.BytesIO()
            Image.new("RGBA", (160, 100)).save(icon, format="PNG")
            with zipfile.ZipFile(packages / "gui-assets.pkg", "w") as zf:
                zf.writestr("gui/maps/icons/vehicle/uk-Test_Tank.png", icon.getvalue())
            Image.new("RGBA", (2048, 1024), (10, 30, 200, 140)).save(root / cache)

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
                        (f"/api/preview?file={cache}&full=1", (2048, 1024)),
                        (f"/api/preview?file={cache}", (112, 56)),
                    ):
                        with self.subTest(endpoint=endpoint):
                            with urllib.request.urlopen(base + endpoint, timeout=10) as response:
                                with Image.open(io.BytesIO(response.read())) as image:
                                    self.assertEqual(image.size, size)
                                    self.assertEqual(image.mode, "RGB")

                    def run_selected_job(_self, _name, runner):
                        runner(lambda _: None, threading.Event())
                        return True

                    with (
                        mock.patch.object(unified_web_gui.JobManager, "start", new=run_selected_job),
                        mock.patch.object(unified_web_gui, "build_camos_wotmod") as build,
                    ):
                        request = urllib.request.Request(f"{base}/api/actions/build", data=b'{"target":"camos"}')
                        with urllib.request.urlopen(request, timeout=10) as response:
                            self.assertEqual(response.status, 202)
                        specs = build.call_args.kwargs["camo_specs"]
                        self.assertEqual([spec.entry for spec in specs], [camo])
                        self.assertEqual(specs[0].source, hd)

                    added = "vehicles/russian/Camouflage/new_with_patch.dds"
                    with zipfile.ZipFile(packages / "patch.pkg", "w") as zf:
                        zf.writestr(added, wot_common.build_dds_header(512, 512, 1, "DXT5"))
                    with urllib.request.urlopen(f"{base}/api/camo-textures", timeout=10) as response:
                        camos = json.load(response)["textures"]
                    self.assertTrue(any(item["entry"] == added and not item["selected"] for item in camos))
                    request = urllib.request.Request(f"{base}/api/camo-selection",
                                                     data=json.dumps({"camo_textures": [added]}).encode())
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

                cfg_res = json.loads(urllib.request.urlopen(f"{base}/api/config").read())
                self.assertIn("shadows", cfg_res["config"])
                self.assertIn("available_models", cfg_res)

                cat = json.loads(urllib.request.urlopen(f"{base}/api/catalog").read())
                self.assertIn("vehicles", cat)

                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(f"{base}/api/preview?file=../x.png")
                self.assertEqual(ctx.exception.code, 400)

                shut = json.loads(
                    urllib.request.urlopen(urllib.request.Request(f"{base}/api/shutdown", method="POST")).read()
                )
                self.assertTrue(shut["ok"])
            finally:
                srv.shutdown()
                srv.server_close()
                t.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
