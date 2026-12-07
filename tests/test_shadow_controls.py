"""Shadow/native control semantics: config migration, core toggles, native settings, proxy ini ownership."""

import importlib.util
import json
import os
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
for _p in (os.path.join(REPO_ROOT, "textures", "scripts"), os.path.join(REPO_ROOT, "shadows"),
           os.path.join(REPO_ROOT, "unified")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import patch_water_effects  # noqa: E402
import shadow_patcher_gui as spg  # noqa: E402
import unified_core as core  # noqa: E402
import wot_common  # noqa: E402

_spec = importlib.util.spec_from_file_location("shadow_controls_web_gui", os.path.join(REPO_ROOT, "unified", "web_gui.py"))
assert _spec and _spec.loader
web_gui = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(web_gui)

TERRAIN = "res/system/data/terrain2.xml"
TRACKSLIP = patch_water_effects.TRACKSLIP_WOTMOD_MEMBER


class NormalizeShadowsTests(unittest.TestCase):
    def test_old_config_migrates_cpu_io_tuning(self):
        self.assertTrue(core.normalize_shadows({"cpu_io_tuning": True})["p_cores_only"])
        self.assertFalse(core.normalize_shadows({"cpu_io_tuning": False})["p_cores_only"])
        self.assertFalse(core.normalize_shadows({})["p_cores_only"])

    def test_explicit_p_cores_only_wins(self):
        self.assertFalse(core.normalize_shadows({"cpu_io_tuning": True, "p_cores_only": False})["p_cores_only"])
        self.assertTrue(core.normalize_shadows({"cpu_io_tuning": False, "p_cores_only": True})["p_cores_only"])

    def test_non_dict_gives_defaults_and_does_not_mutate_defaults(self):
        for raw in (None, [], "x", 5):
            self.assertEqual(core.normalize_shadows(raw), core.DEFAULT_SHADOWS_CONFIG)
        merged = core.normalize_shadows({"atlas_scale": 4})
        merged["atlas_scale"] = 2
        self.assertEqual(core.DEFAULT_SHADOWS_CONFIG["atlas_scale"], 3)


class AnyNativeEnabledTests(unittest.TestCase):
    def test_stock_profile_is_never_native(self):
        shadows = {"profile": "stock", **{k: True for k in core.NATIVE_FEATURE_KEYS}}
        self.assertFalse(core._any_native_enabled(shadows))

    def test_p_cores_only_alone_enables_native(self):
        self.assertTrue(core._any_native_enabled({"profile": "universal", "p_cores_only": True}))

    def test_cpu_io_tuning_alone_does_not(self):
        self.assertFalse(core._any_native_enabled({"profile": "universal", "cpu_io_tuning": True, "p_cores_only": False}))

    def test_old_config_with_cpu_io_tuning_migrates_to_native(self):
        self.assertTrue(core._any_native_enabled({"profile": "universal", "cpu_io_tuning": True}))


class CoreBuildToggleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.game = self.root / "client"
        mods = self.game / "mods" / "2.4.2.0"
        res = self.game / "res"
        pkg = res / "packages"
        mods.mkdir(parents=True)
        pkg.mkdir(parents=True)
        self.out = self.root / "MOD"
        self.out.mkdir()
        with zipfile.ZipFile(pkg / "01_dummy.pkg", "w"):
            pass
        (self.game / "paths.xml").write_text(
            "<root><Paths><Path mask='*.wotmod'>./mods/2.4.2.0</Path></Paths>"
            "<Packages><Package>./res/packages/01_dummy.pkg</Package></Packages></root>", encoding="utf-8")
        (self.game / "version.xml").write_text(
            "<version.xml><version>v.2.4.2.0 #1007</version></version.xml>", encoding="utf-8")
        tdl = wot_common.BWNode("texture_detail_levels.xml", wot_common.TYPE_SECTION)
        for name in ("vehicles", "content", "maps"):
            node = wot_common.BWNode("directory", wot_common.TYPE_SECTION)
            node.children.append(wot_common.BWNode("path", wot_common.TYPE_STRING, name))
            rule = wot_common.BWNode("rule", wot_common.TYPE_SECTION)
            rule.children.append(wot_common.BWNode("pattern", wot_common.TYPE_STRING, ".*"))
            rule.children.append(wot_common.BWNode("lodMode", wot_common.TYPE_INT, 1))
            node.children.append(rule)
            tdl.children.append(node)
        with zipfile.ZipFile(pkg / "misc.pkg", "w") as zf:
            zf.writestr("system/data/texture_detail_levels.xml", wot_common.encode_packed_xml(tdl))
            zf.writestr("system/data/terrain2.xml", b"terrain")
        (res / "engine_config.xml").write_bytes(
            wot_common.encode_packed_xml(wot_common.BWNode("engine_config.xml", wot_common.TYPE_SECTION)))
        (res / "streaming_config.xml").write_bytes(
            wot_common.encode_packed_xml(wot_common.BWNode("streaming_config.xml", wot_common.TYPE_SECTION)))

        fake_build = types.ModuleType("build")
        fake_build.make_mod = lambda *a, **k: self._zip_bytes({"res/shaders/shadow/dynamic.fxo": b"fxo"})
        for patcher in (
            mock.patch.dict(sys.modules, {"build": fake_build}),
            mock.patch.object(core, "_patch_terrain2_bytes", side_effect=lambda raw: (raw, None)),
            mock.patch.object(patch_water_effects, "verified_water_package",
                              side_effect=lambda client: self._zip_bytes({TRACKSLIP: b"water"})),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def _zip_bytes(members):
        import io
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            for name, data in members.items():
                zf.writestr(name, data)
        return buf.getvalue()

    def _build(self, profile="enthusiast", **shadows):
        base = {"dynamic_shadows": False, "water_effects": False, "terrain_visuals": False}
        cfg = {"game_dir": str(self.game), "profile": profile, "tanks": [], "shadows": {**base, **shadows}}
        res = core.build_unified_core_wotmod(str(self.game), cfg, out_dir=str(self.out))
        with zipfile.ZipFile(res["path"]) as zf:
            names = set(zf.namelist())
            engine = wot_common.decode_packed_xml(zf.read("res/engine_config.xml"))
            streaming = (wot_common.decode_packed_xml(zf.read("res/streaming_config.xml"))
                         if "res/streaming_config.xml" in names else None)
        return names, engine, streaming

    def test_frame_pacing_on_with_vram_profile(self):
        _, engine, streaming = self._build(frame_pacing=True)
        self.assertEqual(engine.find_value("renderer/StreamedTexturePrecache/Mode"), "AUTO")
        self.assertEqual(streaming.find_value("loadrate"), 60)

    def test_frame_pacing_off(self):
        _, engine, streaming = self._build(frame_pacing=False)
        self.assertEqual(engine.find_value("renderer/StreamedTexturePrecache/Mode"), "OFF")
        self.assertEqual(streaming.find_value("loadrate"), core.VRAM_PROFILES["enthusiast"]["loadrate"])

    def test_frame_pacing_with_stock_vram_profile_is_inactive(self):
        names, engine, _ = self._build(profile="stock", frame_pacing=True)
        self.assertEqual(engine.find_value("renderer/StreamedTexturePrecache/Mode"), "OFF")
        self.assertNotIn("res/streaming_config.xml", names)

    def test_vfs_toggles_off_omit_entries(self):
        names, _, _ = self._build()
        self.assertFalse(any(n.startswith("res/shaders/") for n in names))
        self.assertNotIn(TRACKSLIP, names)
        self.assertNotIn(TERRAIN, names)

    def test_vfs_toggles_on_include_entries(self):
        names, _, _ = self._build(dynamic_shadows=True, water_effects=True, terrain_visuals=True)
        self.assertTrue(any(n.startswith("res/shaders/") and n.endswith(".fxo") for n in names))
        self.assertIn(TRACKSLIP, names)
        self.assertIn(TERRAIN, names)

    def test_each_toggle_is_independent(self):
        names, _, _ = self._build(dynamic_shadows=True)
        self.assertTrue(any(n.startswith("res/shaders/") for n in names))
        self.assertNotIn(TRACKSLIP, names)
        self.assertNotIn(TERRAIN, names)
        names, _, _ = self._build(water_effects=True)
        self.assertIn(TRACKSLIP, names)
        self.assertFalse(any(n.startswith("res/shaders/") for n in names))
        names, _, _ = self._build(terrain_visuals=True)
        self.assertIn(TERRAIN, names)
        self.assertNotIn(TRACKSLIP, names)

    def test_cpu_io_tuning_controls_engine_io_pools(self):
        paths = ("animation/streamCacheSizeKB",
                 "soundMgr/WWISE_adv_profile/memoryManager_64bit/IOPoolSize",
                 "soundMgr/WWISE_adv_profile/memoryManager_64bit/IOGranularity")
        _, off, _ = self._build(cpu_io_tuning=False)
        for path in paths:
            self.assertIsNone(off.find_value(path), path)
        _, on, _ = self._build(cpu_io_tuning=True)
        self.assertEqual([on.find_value(p) for p in paths], [131072, 32, 64])


class ApplyNativeProfileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.game = Path(self.temp.name) / "game"
        self.mods = self.game / "mods" / "1"
        self.mods.mkdir(parents=True)
        patcher = mock.patch.object(core, "detect_client_paths",
                                    return_value={"valid": True, "mods_dir": str(self.mods), "version": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _apply(self, shadows):
        with mock.patch.object(spg, "apply_profile", return_value=["ok"]) as apply:
            core.apply_native_profile(str(self.game), {"shadows": shadows}, str(Path(self.temp.name) / "out"))
        apply.assert_called_once()
        return apply.call_args.args[2]

    def test_p_cores_only_passed_through(self):
        self.assertTrue(self._apply({"p_cores_only": True}).p_cores_only)
        self.assertFalse(self._apply({"exe_shadow_patch": True, "p_cores_only": False}).p_cores_only)

    def test_old_config_with_only_cpu_io_tuning_migrates(self):
        self.assertTrue(self._apply({"cpu_io_tuning": True}).p_cores_only)

    def test_other_native_settings_passed(self):
        s = self._apply({"p_cores_only": True, "volumetric_godrays": True, "asm_static_shadows": True,
                         "atlas_scale": 4, "max_frame_latency": 7})
        self.assertTrue(s.volumetric_godrays)
        self.assertTrue(s.asm_static_shadows)
        self.assertEqual((s.atlas_scale, s.max_frame_latency), (4, 7))


class ProxyIniTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_round_trip_preserves_values(self):
        for latency in (0, 2, 16):
            for atlas in (2, 3, 4):
                ini = self.root / f"p_{latency}_{atlas}.ini"
                settings = spg.ProxySettings(max_frame_latency=latency, atlas_scale=atlas, p_cores_only=True,
                                             volumetric_godrays=True, asm_static_shadows=True)
                spg.save_ini(ini, settings)
                loaded = spg.load_ini(ini)
                self.assertEqual(loaded.max_frame_latency, latency)
                self.assertEqual(loaded.atlas_scale, atlas)
                self.assertTrue(loaded.p_cores_only)
                self.assertTrue(loaded.volumetric_godrays)
                self.assertTrue(loaded.asm_static_shadows)
        off = self.root / "off.ini"
        spg.save_ini(off, spg.ProxySettings(p_cores_only=False, volumetric_godrays=False, asm_static_shadows=False))
        loaded = spg.load_ini(off)
        self.assertFalse(loaded.p_cores_only or loaded.volumetric_godrays or loaded.asm_static_shadows)

    def test_generated_ini_is_recognised_and_foreign_content_is_not(self):
        ini = self.root / "eu_shadow_proxy.ini"
        spg.save_ini(ini, spg.ProxySettings(max_frame_latency=2, atlas_scale=4, p_cores_only=True,
                                            volumetric_godrays=True, asm_static_shadows=True))
        generated = ini.read_bytes()
        self.assertTrue(core._proxy_ini_is_generated(spg, ini))
        ini.write_bytes(generated + b"; my own note\n")  # comments are not ownership evidence
        self.assertTrue(core._proxy_ini_is_generated(spg, ini))
        ini.write_bytes(generated + b"SomeOtherTool=1\n")
        self.assertFalse(core._proxy_ini_is_generated(spg, ini))
        ini.write_bytes(generated + b"[OtherSection]\n")
        self.assertFalse(core._proxy_ini_is_generated(spg, ini))
        ini.write_bytes(b"; empty\n[ShadowProxy]\n")
        self.assertFalse(core._proxy_ini_is_generated(spg, ini))
        self.assertFalse(core._proxy_ini_is_generated(spg, self.root / "missing.ini"))

    def test_older_template_layout_is_recognised(self):
        # Inis written from an older template keep older comments and append newer keys at the end.
        ini = self.root / "eu_shadow_proxy.ini"
        ini.write_text("; old proxy template\n[ShadowProxy]\nEnabled=1\nAtlasScale=3\n"
                       "MaxFrameLatency=2\nLogLevel=1\nPCoresOnly=1\n", encoding="utf-8")
        self.assertTrue(core._proxy_ini_is_generated(spg, ini))

    def test_shipped_template_is_recognised(self):
        ini = self.root / "eu_shadow_proxy.ini"
        ini.write_bytes(spg.DIST_PROXY_INI.read_bytes())
        self.assertTrue(core._proxy_ini_is_generated(spg, ini))


class RestoreProxyIniTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.game = root / "game"
        self.mods = self.game / "mods" / "1"
        self.out = root / "out"
        self.mods.mkdir(parents=True)
        self.out.mkdir()
        (self.game / "win64").mkdir()
        self.ini = self.game / "win64" / "eu_shadow_proxy.ini"
        patcher = mock.patch.object(core, "detect_client_paths",
                                    return_value={"valid": True, "mods_dir": str(self.mods), "version": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _restore(self):
        with mock.patch.object(spg, "is_wot_running", return_value=False), \
             mock.patch.object(spg, "ensure_game_closed"):
            return core.restore_stock(str(self.game), {}, str(self.out))

    def test_generated_ini_is_removed(self):
        spg.save_ini(self.ini, spg.ProxySettings(max_frame_latency=3, atlas_scale=2, p_cores_only=True))
        result = self._restore()
        self.assertFalse(self.ini.exists(), result)
        self.assertTrue(any("eu_shadow_proxy.ini" in line for line in result["native_logs"]))
        self.assertFalse(any("eu_shadow_proxy.ini" in line for line in result["errors"]))

    def test_foreign_ini_is_preserved_with_error(self):
        spg.save_ini(self.ini, spg.ProxySettings(p_cores_only=True))
        edited = self.ini.read_bytes() + b"SomeOtherTool=1\n"
        self.ini.write_bytes(edited)
        result = self._restore()
        self.assertEqual(self.ini.read_bytes(), edited)
        self.assertTrue(any("Preserved unowned native file" in e and "eu_shadow_proxy.ini" in e
                            for e in result["errors"]), result["errors"])


class ConfigEndpointTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cfg_path = os.path.join(self.temp.name, "config.json")
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump({"game_dir": self.temp.name, "profile": "enthusiast", "tanks": []}, f)
        self.server, port = web_gui.start_server(port=0, config_path=self.cfg_path)
        self.base = f"http://127.0.0.1:{port}"
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(self._stop, thread)

    def _stop(self, thread):
        self.server.shutdown()
        thread.join(5)
        self.server.RequestHandlerClass.job_manager.shutdown()
        self.server.server_close()

    def _post(self, mutate):
        current = json.load(urllib.request.urlopen(f"{self.base}/api/config", timeout=5))
        config = current["config"]
        mutate(config["shadows"])
        with urllib.request.urlopen(f"{self.base}/api/session", timeout=5) as response:
            token = json.load(response)["token"]
        req = urllib.request.Request(
            f"{self.base}/api/config",
            data=json.dumps({"config": config, "revision": current["revision"]}).encode(),
            headers={"Content-Type": "application/json", "X-Session-Token": token},
            method="POST",
        )
        return urllib.request.urlopen(req, timeout=5)

    def test_missing_p_cores_only_is_migrated_from_cpu_io_tuning(self):
        def mutate(shadows):
            shadows.pop("p_cores_only", None)
            shadows["cpu_io_tuning"] = True
        with self._post(mutate) as response:
            saved = json.load(response)["config"]["shadows"]
        self.assertIs(saved["p_cores_only"], True)
        with open(self.cfg_path, encoding="utf-8") as f:
            self.assertIs(json.load(f)["shadows"]["p_cores_only"], True)

    def test_explicit_p_cores_only_is_kept(self):
        def mutate(shadows):
            shadows["cpu_io_tuning"] = True
            shadows["p_cores_only"] = False
        with self._post(mutate) as response:
            self.assertIs(json.load(response)["config"]["shadows"]["p_cores_only"], False)

    def test_non_bool_p_cores_only_is_rejected(self):
        for bad in ("yes", 1, None):
            with self.subTest(bad=bad):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    self._post(lambda s, bad=bad: s.__setitem__("p_cores_only", bad))
                self.assertEqual(ctx.exception.code, 400)
                ctx.exception.close()


if __name__ == "__main__":
    unittest.main()
