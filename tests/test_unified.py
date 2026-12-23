"""Unit tests for WoT Unified Mod V1 (unified_core, verify_unified, RustHostServer)."""

import io
import json
import os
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

from textures.scripts import build_mod  # noqa: E402
from textures.scripts import wot_common  # noqa: E402
from unified import unified_core  # noqa: E402
from unified import verify_unified  # noqa: E402
from textures.scripts import wot_discovery  # noqa: E402
from tests._rust_host import RustHostServer  # noqa: E402

def _auth_headers(base):
    with urllib.request.urlopen(f"{base}/api/session", timeout=5) as response:
        token = json.load(response)["token"]
    return {"Content-Type": "application/json", "X-Session-Token": token}


GAME_DIR = os.environ.get("WOT_GAME_DIR", r"c:\Games\World_of_Tanks_EU_(2)")


from unified.core import deployer as core_deployer, planner as core_planner  # noqa: E402
from textures.scripts import camo_packer as texture_camo_packer  # noqa: E402

class TestUnifiedCore(unittest.TestCase):
    @unittest.skipUnless(os.path.isfile(os.path.join(GAME_DIR, "res", "packages", "misc.pkg")), "Requires client misc.pkg")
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
                self.assertIn("res/shaders/shadow/dynamic_shadows.11.dx11.fxo", names)
                self.assertNotIn("res/shaders/std_effects/ssr.10.dx11.fxo", names)
                self.assertFalse(any("ss_shadows" in n for n in names))

                # Verify unified texture_detail_levels.xml has map lodMode=0
                tdl = wot_common.decode_packed_xml(zf.read("res/system/data/texture_detail_levels.xml"))
                c_dir = next(c for c in tdl.children if c.name == "directory" and wot_common.bw_path_matches(c, "content"))
                m_dir = next(c for c in tdl.children if c.name == "directory" and wot_common.bw_path_matches(c, "maps"))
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
            tank_meta = {"id": wot_common.tank_meta_id("cruiser_iv")}
            wot_common.write_wotmod_stored(tank_archive, {am: b"1", anm: b"old"}, meta=tank_meta)
            camo = wot_common.CAMO_SPECS[0][0]
            packages = Path(client_dir) / "res" / "packages"
            packages.mkdir(parents=True)
            with zipfile.ZipFile(packages / "shared_content.pkg", "w") as zf:
                zf.writestr(camo, wot_common.build_dds_header(512, 512, 1, "DXT5"))
            signatures = wot_discovery.camo_source_signatures(wot_discovery.resolve_camo_specs(client_dir, {camo}))
            wot_common.write_wotmod_stored(os.path.join(out_dir, wot_common.CAMOS_WOTMOD), {
                f"res/{camo}": b"2",
                "camos-source.json": json.dumps(signatures).encode(),
            }, meta={"id": wot_common.CAMOS_META_ID})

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
                wot_common.write_wotmod_stored(p, {"res/engine_config.xml": b"eng"}, meta={"id": wot_common.CORE_META_ID})
                return {"wotmod": unified_core.CORE_WOTMOD, "path": p, "size": 100, "entries": ["res/engine_config.xml"], "warnings": []}

            spec = {"wotmod": "wotgim_tank_cruiser_iv.wotmod", "nation": "british", "vehicle_dir": "GB59_Cruiser_Mk_IV",
                    "textures": [("hull_AM", "", 1, 1, 2, 2, "DXT1", "AM"),
                                 ("hull_ANM", "", 1, 1, 2, 2, "DXT5", "ANM")]}

            def _fake_tank(**kwargs):
                self.assertEqual([tex[-1] for tex in kwargs["tank_spec"]["textures"]], ["AM", "ANM"])
                wot_common.write_wotmod_stored(tank_archive, {am: b"1", anm: b"2"}, meta=tank_meta)
                return tank_archive

            with (
                mock.patch.object(core_deployer, "detect_client_paths", return_value={"valid": True, "version": "2.4.2.0", "mods_dir": mods_dir}),
                mock.patch.object(core_planner, "resolve_active_tank_specs", return_value={"cruiser_iv": spec}),
                mock.patch.object(core_deployer, "build_unified_core_wotmod", side_effect=_fake_core),
                mock.patch.object(core_deployer, "build_texture_wotmod", side_effect=_fake_tank) as build,
            ):
                res = unified_core.apply_unified(client_dir, cfg, out_dir=out_dir, apply_native=False)
            build.assert_called_once()
            with zipfile.ZipFile(os.path.join(mods_dir, "wotgim_tank_cruiser_iv.wotmod")) as deployed:
                self.assertEqual(set(deployed.namelist()), {am, anm, "meta.xml"})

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
    def test_full_resolution_texture_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            packages = root / "res" / "packages"
            packages.mkdir(parents=True)
            pkg = "vehicles_level_04_hd.pkg"
            entry = "vehicles/british/Test_Tank/_skin/Test/Hull_AM_hd.dds"
            snapshot = root / "garage.json"
            snapshot.write_text(json.dumps({"version": 1, "vehicles": [
                {"vehicle_dir": "Test_Tank", "styles": [{"models_set": "Test"}]}
            ]}), encoding="utf-8")
            self.enterContext(mock.patch.dict(os.environ, WOT_GIM_GARAGE_SNAPSHOT=str(snapshot)))
            tank = {"key": "test", "nation": "british", "vehicle_dir": "Test_Tank"}
            cfg = root / "config.json"
            camo, camo_pkg = "vehicles/russian/Camouflage/patch_added.dds", "new_content.pkg"
            hd = camo.replace(".dds", "_hd.dds")
            cfg.write_text(json.dumps({
                "game_dir": tmp,
                "tanks": [tank],
                "camo_textures": [camo],
                "paths": {"custom_folders": True, "cache_dir": tmp, "out_dir": tmp},
            }), encoding="utf-8")
            for archive, member, size in (
                (packages / pkg, entry, (1024, 512)),
                (root / "wotgim_tank_test.wotmod", f"res/{entry}", (4096, 2048)),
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
            cache_path = Path(build_mod.tank_cache_path(tmp, "british", "Test_Tank", "_skin/Test/Hull_AM", pkg,
                                                       wot_discovery.DEFAULT_AM_MODEL, 4096, 2048, cache_dir=tmp))
            cache = cache_path.name
            preview = Image.new("RGBA", (4096, 2048), (10, 30, 200, 140))
            preview.save(cache_path)

            with RustHostServer(str(cfg), data_dir=tmp, game_dir=tmp) as host:
                base = f"http://127.0.0.1:{host.port}"
                query = urlencode({"nation": "british", "vehicle_dir": "Test_Tank"})
                with urllib.request.urlopen(f"{base}/api/tank-textures?{query}", timeout=10) as response:
                    texture, = json.load(response)["textures"]
                self.assertTrue(texture["built"])

                with urllib.request.urlopen(f"{base}/api/camo-textures", timeout=10) as response:
                    camos = json.load(response)["textures"]
                self.assertEqual([item["entry"] for item in camos if item["selected"]], [camo])
                with urllib.request.urlopen(f"{base}/api/vehicle-icon?vehicle=Test_Tank", timeout=10) as response:
                    self.assertEqual(response.read(), icon.getvalue())
                for endpoint, size in (
                    ("/api/texture-image?" + urlencode({"entry": entry, "pkg": pkg, "variant": "vanilla"}), (1024, 512)),
                    ("/api/texture-image?" + urlencode({"entry": entry, "variant": "built"}), (4096, 2048)),
                    ("/api/texture-image?" + urlencode({"entry": camo, "pkg": camo_pkg, "variant": "vanilla"}), (512, 512)),
                    ("/api/texture-image?" + urlencode({"entry": camo, "variant": "built"}), (2048, 2048)),
                    (f"/api/preview?file={cache}&full=1", (4096, 2048)),
                    (f"/api/preview?file={cache}", (112, 56)),
                ):
                    with self.subTest(endpoint=endpoint):
                        with urllib.request.urlopen(base + endpoint, timeout=10) as response:
                            with Image.open(io.BytesIO(response.read())) as image:
                                self.assertEqual(image.size, size)
                                self.assertIn(image.mode, ("RGB", "RGBA"))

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

                specs = wot_discovery.resolve_camo_specs(tmp, {camo}, 2)
                self.assertEqual([spec.entry for spec in specs], [camo])
                self.assertEqual(specs[0].source, hd)
                self.assertEqual(specs[0].target_width, 1024)

                added = "vehicles/russian/Camouflage/new_with_patch.dds"
                with zipfile.ZipFile(packages / "patch.pkg", "w") as zf:
                    zf.writestr(added, wot_common.build_dds_header(512, 512, 1, "DXT5"))
                with urllib.request.urlopen(f"{base}/api/status?rescan=1", timeout=10) as response:
                    response.read()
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

    def test_attachment_apply_builds_shared_archive_once_and_preserves_foreign_file(self):
        from textures.scripts import attachment_textures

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
                mock.patch.object(core_planner, "resolve_attachment_assets", return_value=resolved),
                mock.patch.object(attachment_textures, "upscaled_top", side_effect=upscale) as encode,
            ):
                assets = unified_core.resolve_selected_attachment_textures(str(game), [25, 30])
                built_path = attachment_textures.build_attachment_wotmod(
                    str(game), str(out), assets,
                    upscale_mode="ai", compute_mode="auto",
                    cache_dir=str(root / "cache"),
                )
                self.assertTrue(built_path and os.path.isfile(built_path))
                from unified.core import publish
                publish.publish(unified_core.ClientDeploymentTarget.capture(str(game)),
                                publish.plan_packages({"attachments_action": "build"}, str(out), {}))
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
            wot_common.write_wotmod_stored(
                str(mods / wot_common.CAMOS_WOTMOD),
                {"res/vehicles/skins/camouflage/removed.dds": b"DDS "},
                meta={"id": "local.tank4k.camos", "version": "1.1.0", "name": "Camos", "description": "Test"},
            )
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

            with RustHostServer(str(cfg_path), data_dir=tmp, game_dir=tmp) as host:
                base = f"http://127.0.0.1:{host.port}"
                with urllib.request.urlopen(f"{base}/api/catalog", timeout=5) as response:
                    self.assertEqual(json.load(response)["total"], 1)
                with zipfile.ZipFile(vehicle_pkg, "a") as archive:
                    archive.writestr("vehicles/british/GB02_Test/Hull_AM_hd.dds", b"")

                with urllib.request.urlopen(f"{base}/api/status", timeout=5) as response:
                    self.assertNotIn("maps", json.load(response))
                with urllib.request.urlopen(f"{base}/api/status?rescan=1", timeout=5) as response:
                    self.assertIn("sync_plan", json.load(response))

                with urllib.request.urlopen(f"{base}/api/catalog", timeout=5) as response:
                    self.assertEqual(json.load(response)["total"], 2)

    def test_rest_endpoints_and_preview_traversal_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({"game_dir": tmp, "profile": "enthusiast", "tanks": []}, f)

            with RustHostServer(cfg_path, data_dir=tmp, game_dir=tmp) as host:
                port = host.port
                base = f"http://127.0.0.1:{port}"
                st = json.loads(urllib.request.urlopen(f"{base}/api/status").read())
                self.assertIn("core", st)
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
                        ("/api/missing", b"{}", 404),
                        ("/api/actions/cancel", b"{", 400),
                    ):
                        with self.subTest(path=path, body=body):
                            conn.request("POST", path, body=body, headers=_auth_headers(base))
                            response = conn.getresponse()
                            self.assertEqual(response.status, expected)
                            json.load(response)
                            if expected != 400:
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

    def test_legacy_config_wotmod_normalization_and_xml_detection(self):
        from shadows import patch_xml_optimizations as pxo

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            cfg_path.write_text(json.dumps({
                "game_dir": str(root),
                "tanks": [
                    {"key": "e50m", "wotmod": "e50m_4k.wotmod", "nation": "german", "vehicle_dir": "G73_E50_Ausf_M"},
                    {"key": "custom", "wotmod": "my_custom_pack.wotmod", "nation": "german", "vehicle_dir": "G01_Custom"},
                ],
            }), encoding="utf-8")
            loaded = wot_discovery.load_config(str(cfg_path))
            self.assertEqual(loaded["tanks"][0]["wotmod"], "wotgim_tank_e50m.wotmod")
            self.assertEqual(loaded["tanks"][1]["wotmod"], "my_custom_pack.wotmod")
            self.assertEqual(
                wot_discovery.get_tank_spec_dict({"key": "felice", "wotmod": "felice_4k.wotmod", "nation": "italy", "vehicle_dir": "It35_Felice"}, str(root))["wotmod"],
                "wotgim_tank_felice.wotmod",
            )

            mods_dir = root / "mods" / pxo.MOD_DIRECTORY
            mods_dir.mkdir(parents=True)
            (mods_dir / "wotgim_tank_e50m.wotmod").write_bytes(b"")
            self.assertTrue(pxo.has_4k_texture_mods(root))
            (mods_dir / "wotgim_tank_e50m.wotmod").unlink()
            (mods_dir / "zzz_wotgim_streaming.wotmod").write_bytes(b"")
            self.assertTrue(pxo.has_4k_texture_mods(root))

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
                        "tanks": [
                            {"key": "cruiser_iv", "name": "Cruiser Mk IV", "vehicle_id": "GB59_Cruiser_Mk_IV", "nation": "british", "vehicle_dir": "vehicles/british/GB59_Cruiser_Mk_IV", "wotmod": "wotgim_tank_cruiser_iv.wotmod", "enabled": True},
                            {"key": "felice", "name": "Felice", "vehicle_id": "It35_Felice", "nation": "italy", "vehicle_dir": "vehicles/italy/It35_Felice", "wotmod": "wotgim_tank_felice.wotmod", "enabled": True, "mark_badges": True},
                        ],
                    },
                    f,
                )

            with RustHostServer(cfg_path, data_dir=tmp, game_dir=tmp) as host:
                base = f"http://127.0.0.1:{host.port}"
                loaded_cfg = wot_discovery.load_config(cfg_path)
                self.assertEqual(
                    {t["key"]: bool(t.get("mark_badges", False)) for t in loaded_cfg["tanks"]},
                    {"cruiser_iv": False, "felice": True},
                )

                current = json.load(urllib.request.urlopen(f"{base}/api/config"))
                self.assertNotIn("mark_badges", current["config"])
                new_config = {**current["config"], "mark_badges": True, "tanks": []}
                save_req = urllib.request.Request(
                    f"{base}/api/config",
                    data=json.dumps({"config": new_config, "revision": current["revision"]}).encode("utf-8"),
                    headers=_auth_headers(base),
                    method="POST",
                )
                saved_res = json.loads(urllib.request.urlopen(save_req, timeout=5).read())
                self.assertNotIn("mark_badges", saved_res["config"])

    def test_legacy_config_wotmod_normalization_and_xml_detection(self):
        from shadows import patch_xml_optimizations as pxo

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            cfg_path.write_text(json.dumps({
                "game_dir": str(root),
                "tanks": [
                    {"key": "e50m", "wotmod": "e50m_4k.wotmod", "nation": "german", "vehicle_dir": "G73_E50_Ausf_M"},
                    {"key": "custom", "wotmod": "my_custom_pack.wotmod", "nation": "german", "vehicle_dir": "G01_Custom"},
                ],
            }), encoding="utf-8")
            loaded = wot_discovery.load_config(str(cfg_path))
            self.assertEqual(loaded["tanks"][0]["wotmod"], "wotgim_tank_e50m.wotmod")
            self.assertEqual(loaded["tanks"][1]["wotmod"], "my_custom_pack.wotmod")
            self.assertEqual(
                wot_discovery.get_tank_spec_dict({"key": "felice", "wotmod": "felice_4k.wotmod", "nation": "italy", "vehicle_dir": "It35_Felice"}, str(root))["wotmod"],
                "wotgim_tank_felice.wotmod",
            )

            mods_dir = root / "mods" / pxo.MOD_DIRECTORY
            mods_dir.mkdir(parents=True)
            (mods_dir / "wotgim_tank_e50m.wotmod").write_bytes(b"")
            self.assertTrue(pxo.has_4k_texture_mods(root))
            (mods_dir / "wotgim_tank_e50m.wotmod").unlink()
            (mods_dir / "zzz_wotgim_streaming.wotmod").write_bytes(b"")
            self.assertTrue(pxo.has_4k_texture_mods(root))

    def test_legacy_config_wotmod_normalization_and_xml_detection(self):
        from shadows import patch_xml_optimizations as pxo

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            cfg_path.write_text(json.dumps({
                "game_dir": str(root),
                "tanks": [
                    {"key": "e50m", "wotmod": "e50m_4k.wotmod", "nation": "german", "vehicle_dir": "G73_E50_Ausf_M"},
                    {"key": "custom", "wotmod": "my_custom_pack.wotmod", "nation": "german", "vehicle_dir": "G01_Custom"},
                ],
            }), encoding="utf-8")
            loaded = wot_discovery.load_config(str(cfg_path))
            self.assertEqual(loaded["tanks"][0]["wotmod"], "wotgim_tank_e50m.wotmod")
            self.assertEqual(loaded["tanks"][1]["wotmod"], "my_custom_pack.wotmod")
            self.assertEqual(
                wot_discovery.get_tank_spec_dict({"key": "felice", "wotmod": "felice_4k.wotmod", "nation": "italy", "vehicle_dir": "It35_Felice"}, str(root))["wotmod"],
                "wotgim_tank_felice.wotmod",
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
        np.asarray(m1)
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

            with mock.patch.object(texture_camo_packer, "get_camo_rgba", return_value=fake_img), \
                 mock.patch.object(texture_camo_packer, "_texconv_encode", side_effect=_fake_texconv):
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
        from textures.scripts import verify_mod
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

        from textures.scripts import dml_upscaler
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(InterruptedError):
            dml_upscaler.upscale_rgb_cpu(None, "test", cancel_event=cancel)

    def test_legacy_compute_migration(self):
        for mode in ("gpu+npu", "gpu+npu+cpu", "gpu+cpu", "auto-no-npu", "npu", "npu+cpu"):
            self.assertEqual(unified_core.effective_compute_mode(mode), "cpu" if mode.startswith("npu") else "auto")

    def test_security_hardening_preview_cache_and_duplicate_tank_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({
                    "game_dir": tmp,
                    "profile": "enthusiast",
                    "tanks": [],
                    "paths": {"custom_folders": True, "cache_dir": tmp, "out_dir": tmp},
                }, f)
            png_path = os.path.join(tmp, "cached_4k.png")
            Image.new("RGBA", (64, 64), (1, 2, 3, 200)).save(png_path, format="PNG")

            with RustHostServer(cfg_path, data_dir=tmp, game_dir=tmp) as host:
                port = host.port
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

                # Sibling-prefix traversal guard in static file serving
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(f"{base}/static/../gui_static_secret/leak.txt", timeout=5)
                self.assertIn(ctx.exception.code, (400, 404))

                # /api/preview?full=1 streams raw PNG bytes with Cache-Control: private, max-age=300
                with urllib.request.urlopen(f"{base}/api/preview?file=cached_4k.png&full=1", timeout=5) as resp:
                    self.assertEqual(resp.headers.get("Cache-Control"), "private, max-age=300")
                    with open(png_path, "rb") as f:
                        self.assertEqual(resp.read(), f.read())

    def test_legacy_config_wotmod_normalization_and_xml_detection(self):
        from shadows import patch_xml_optimizations as pxo

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            cfg_path.write_text(json.dumps({
                "game_dir": str(root),
                "tanks": [
                    {"key": "e50m", "wotmod": "e50m_4k.wotmod", "nation": "german", "vehicle_dir": "G73_E50_Ausf_M"},
                    {"key": "custom", "wotmod": "my_custom_pack.wotmod", "nation": "german", "vehicle_dir": "G01_Custom"},
                ],
            }), encoding="utf-8")
            loaded = wot_discovery.load_config(str(cfg_path))
            self.assertEqual(loaded["tanks"][0]["wotmod"], "wotgim_tank_e50m.wotmod")
            self.assertEqual(loaded["tanks"][1]["wotmod"], "my_custom_pack.wotmod")
            self.assertEqual(
                wot_discovery.get_tank_spec_dict({"key": "felice", "wotmod": "felice_4k.wotmod", "nation": "italy", "vehicle_dir": "It35_Felice"}, str(root))["wotmod"],
                "wotgim_tank_felice.wotmod",
            )

            mods_dir = root / "mods" / pxo.MOD_DIRECTORY
            mods_dir.mkdir(parents=True)
            (mods_dir / "wotgim_tank_e50m.wotmod").write_bytes(b"")
            self.assertTrue(pxo.has_4k_texture_mods(root))
            (mods_dir / "wotgim_tank_e50m.wotmod").unlink()
            (mods_dir / "zzz_wotgim_streaming.wotmod").write_bytes(b"")
            self.assertTrue(pxo.has_4k_texture_mods(root))

    def test_4x_falls_back_to_2x_when_exceeding_4096(self):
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
                    "soft_scenery_shadows": False,
                    "water_effects": False,
                    "terrain_visuals": False,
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

            with mock.patch.object(core_planner, "resolve_albedo_tank_specs", side_effect=_resolve), \
                 mock.patch.object(core_deployer, "resolve_albedo_tank_specs", side_effect=_resolve), \
                 mock.patch.object(core_deployer, "build_texture_wotmod", side_effect=fake_build_tank):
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
                cfg["profile"] = "midrange"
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
                    "soft_scenery_shadows": False,
                    "water_effects": False,
                    "terrain_visuals": False,
                    "exe_shadow_patch": False,
                    "extend_shadow_detail": False,
                    "universal_atlas": False,
                },
                "tanks": [],
                "paths": {"custom_folders": True, "cache_dir": str(tmp), "out_dir": str(out_dir)},
            }
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

            with mock.patch.object(unified_core, "DEFAULT_OUT_DIR", str(out_dir)):
                unified_core.apply_unified(str(game_dir), cfg, out_dir=str(out_dir), apply_native=False)

                with RustHostServer(str(cfg_path), data_dir=str(tmp), game_dir=str(game_dir)) as host:
                    base = f"http://127.0.0.1:{host.port}"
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

                    with urllib.request.urlopen(f"{base}/api/config", timeout=5) as response:
                        snapshot = json.load(response)
                    with urllib.request.urlopen(f"{base}/api/status?diagnostics=0", timeout=5) as response:
                        status = json.load(response)
                    self.assertEqual(status["config_revision"], snapshot["revision"])
                    before_preview = cfg_path.read_bytes()
                    request = urllib.request.Request(
                        f"{base}/api/sync-plan",
                        data=json.dumps({"base_revision": snapshot["revision"], "base": snapshot["config"],
                                         "patch": {"profile": "midrange"}}).encode(),
                        headers=_auth_headers(base),
                        method="POST",
                    )
                    with urllib.request.urlopen(request, timeout=5) as response:
                        plan = json.load(response)["plan"]
                    self.assertIn("core_build", plan)
                    self.assertFalse(plan["core_sync"])
                    self.assertEqual(cfg_path.read_bytes(), before_preview)
                    self.assertTrue(unified_core.plan_sync(str(game_dir), str(out_dir), {**cfg, "profile": "midrange"})["core_build"])

                    # Remove built core archive -> apply-core should dispatch exactly 1 subjob (Unified Core)
                    (out_dir / unified_core.CORE_WOTMOD).unlink()
                    cfg["profile"] = "midrange"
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
                        self.assertTrue(body2.get("ok"))
                        self.assertEqual(body2.get("started"), "apply")

                    import time
                    deadline = time.monotonic() + 10.0
                    while time.monotonic() < deadline:
                        with urllib.request.urlopen(f"{base}/api/status?diagnostics=0", timeout=5) as st_resp:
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

    def test_failed_web_core_keeps_existing_shadow_before_cleanup_and_native_apply(self):
        from unified import worker as unified_worker

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            game_dir, mods_dir = self._make_synthetic_client(root)
            out_dir = root / "MOD"
            out_dir.mkdir()
            predecessor = mods_dir / "zz_eu_dynamic_tank_shadows.wotmod"
            wot_common.write_wotmod_stored(str(predecessor), {"res/shadow": b"working"})
            expected = predecessor.read_bytes()
            (out_dir / predecessor.name).write_bytes(expected)
            config_path = root / "config.json"
            config_path.write_text(json.dumps({
                "game_dir": str(game_dir),
                "tanks": [],
                "include_camos": False,
                "replay_cam_enabled": False,
                "paths": {"custom_folders": True, "cache_dir": str(root / "cache"), "out_dir": str(out_dir)},
            }), encoding="utf-8")

            buf = io.StringIO()
            emitter = unified_worker._JsonLineEmitter(buf)
            subjobs = [
                ("Unified Core", "core", lambda _pcb, _ce: (_ for _ in ()).throw(RuntimeError("Unexpected stock FXO hash")), {}),
                ("Cleanup", "cleanup", lambda _pcb, _ce: unified_core.cleanup_sync_packages(str(mods_dir), str(out_dir), {"superseded_remove": [predecessor.name]}), {"depends_on": ["core"]}),
                ("Native Shadows", "native", lambda _pcb, _ce: (_ for _ in ()).throw(AssertionError("native must not run")), {"depends_on": ["core"]}),
            ]
            outcomes = unified_worker._run_subjobs(subjobs, emitter, threading.Event())
            events = [json.loads(line) for line in buf.getvalue().splitlines() if line.strip()]
            final_statuses = {e["target"]: e["status"] for e in events if e.get("event") == "subjob"}
            self.assertEqual(predecessor.read_bytes(), expected)
            self.assertTrue(outcomes["errors"])
            self.assertEqual(final_statuses,
                             {"core": "error", "cleanup": "skipped", "native": "skipped"})

    def test_core_engine_xml_leaves_cpu_and_io_stock(self):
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
                    "soft_scenery_shadows": False,
                    "water_effects": False,
                    "terrain_visuals": False,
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
                self.assertEqual(e_node.find_value("animation/streamCacheSizeKB"), None)
                self.assertEqual(e_node.find_value("soundMgr/WWISE_adv_profile/memoryManager_64bit/IOPoolSize"), None)
                self.assertEqual(e_node.find_value("soundMgr/WWISE_adv_profile/memoryManager_64bit/IOGranularity"), None)
                self.assertNotIn("res/system/data/hierarchical_depth_settings.xml", zf.namelist())

    def test_favicon_and_sse_initial_state_on_rust_host(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({"game_dir": tmp, "profile": "enthusiast", "tanks": []}, f)
            with RustHostServer(cfg_path, data_dir=tmp, game_dir=tmp) as host:
                base = f"http://127.0.0.1:{host.port}"
                with urllib.request.urlopen(f"{base}/favicon.ico", timeout=5) as fav:
                    self.assertEqual(fav.status, 200)
                    self.assertIn("image/x-icon", fav.headers.get("Content-Type", ""))

                with closing(HTTPConnection("127.0.0.1", host.port, timeout=5)) as conn:
                    conn.request("GET", "/api/events")
                    with closing(conn.getresponse()) as resp:
                        self.assertEqual(resp.status, 200)
                        line = resp.fp.readline()
                        self.assertTrue(line.startswith(b"event: state"))

                shut = json.loads(
                    urllib.request.urlopen(urllib.request.Request(f"{base}/api/shutdown", method="POST", headers=_auth_headers(base))).read()
                )
                self.assertTrue(shut["ok"])

    def test_legacy_config_wotmod_normalization_and_xml_detection(self):
        from shadows import patch_xml_optimizations as pxo

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.json"
            cfg_path.write_text(json.dumps({
                "game_dir": str(root),
                "tanks": [
                    {"key": "e50m", "wotmod": "e50m_4k.wotmod", "nation": "german", "vehicle_dir": "G73_E50_Ausf_M"},
                    {"key": "custom", "wotmod": "my_custom_pack.wotmod", "nation": "german", "vehicle_dir": "G01_Custom"},
                ],
            }), encoding="utf-8")
            loaded = wot_discovery.load_config(str(cfg_path))
            self.assertEqual(loaded["tanks"][0]["wotmod"], "wotgim_tank_e50m.wotmod")
            self.assertEqual(loaded["tanks"][1]["wotmod"], "my_custom_pack.wotmod")
            self.assertEqual(
                wot_discovery.get_tank_spec_dict({"key": "felice", "wotmod": "felice_4k.wotmod", "nation": "italy", "vehicle_dir": "It35_Felice"}, str(root))["wotmod"],
                "wotgim_tank_felice.wotmod",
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
