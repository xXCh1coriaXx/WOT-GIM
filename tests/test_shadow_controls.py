"""Shadow/native control semantics: config migration, core toggles, native settings, proxy ini ownership."""

import itertools
import json
import os
import sys
import tempfile
import types
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

from shadows import patch_water_effects  # noqa: E402
from shadows import profile_apply as spg  # noqa: E402
from shadows import wet_tanks  # noqa: E402
import shadows  # noqa: E402
from unified import unified_core as core  # noqa: E402
from textures.scripts import wot_common  # noqa: E402
from tests._rust_host import RustHostServer  # noqa: E402

TERRAIN = "res/system/data/terrain2.xml"
TRACKSLIP = patch_water_effects.TRACKSLIP_WOTMOD_MEMBER
WET_PRESETS = {f"res/{member}" for members in wet_tanks.WET_PRESETS.values() for member in members}


from unified.core import deployer as core_deployer, recipe as core_recipe  # noqa: E402

class NormalizeShadowsTests(unittest.TestCase):
    def test_stock_taa_survives_legacy_ini_and_package_selection(self):
        from shadows import build, proxy_config
        with tempfile.TemporaryDirectory() as tmp:
            ini = Path(tmp) / "proxy.ini"
            for entry, enabled in (("", False), ("FastTAA=0", False), ("FastTAA=1", True)):
                ini.write_text("[ShadowProxy]\n" + entry + "\n", encoding="utf-8")
                self.assertEqual(proxy_config.load_ini(ini).fast_taa, enabled)
        self.assertFalse(core.normalize_shadows({})["fast_taa"])
        paths = [s.path for s in build.EFFECT_SPECS]
        for enabled in (False, True):
            paths.extend(core_recipe._shader_members(core.normalize_shadows(
                {"universal_atlas": True, "fast_taa": enabled})))
        self.assertFalse(any("/anti_aliasing/taa." in path for path in paths))


    def test_previous_standalone_taa_layout_can_be_upgraded(self):
        old = {f"res/shaders/anti_aliasing/taa.{level}.dx11.fxo" for level in (10, 11)}
        current = spg.shader_resources()
        self.assertFalse(old & current)
        with tempfile.TemporaryDirectory() as tmp:
            package = Path(tmp) / spg.MOD_NAME
            for extra in (old, set(), {"unexpected"}):
                with zipfile.ZipFile(package, "w") as archive:
                    for member in current | extra:
                        archive.writestr(member, b"fixture")
                self.assertEqual(spg.shader_variant(package)[1],
                                 set() if "unexpected" in extra else current | extra)

    def test_existing_profiles_keep_their_shader_choices(self):
        for enabled in (False, True):
            old = {"dynamic_shadows": enabled}
            self.assertEqual(core.normalize_shadows(old)["dynamic_shadows"], enabled)
            self.assertFalse(core.normalize_shadows(old)["screen_space_reflections"])

    def test_either_old_reflection_option_migrates_to_the_one_switch(self):
        for ssr in (False, True):
            for v2 in (False, True):
                for v3 in (False, True):
                    for atlas in (False, True):
                        with self.subTest(ssr=ssr, v2=v2, v3=v3, atlas=atlas):
                            got = core.normalize_shadows({"screen_space_reflections": ssr, "ssr_v2": v2, "ssr_v3": v3, "universal_atlas": atlas})
                            self.assertEqual(got["screen_space_reflections"], (ssr or v2 or v3) and atlas)
                            self.assertNotIn("ssr_v2", got)
                            self.assertNotIn("ssr_v3", got)
                            self.assertEqual(core.normalize_shadows(got), got)

    def test_reflection_parts_follow_their_parent_and_old_profiles_keep_both_kinds(self):
        parts = ("ssr_surface_reflections", "ssr_water_reflections", "ssr_water_shader")
        old = core.normalize_shadows({"screen_space_reflections": True, "universal_atlas": True})
        self.assertEqual([old[part] for part in parts], [True, True, False])
        for parent in (False, True):
            for values in itertools.product((False, True), repeat=3):
                with self.subTest(parent=parent, values=values):
                    got = core.normalize_shadows({"screen_space_reflections": parent, "universal_atlas": True, **dict(zip(parts, values))})
                    self.assertEqual(tuple(got[part] for part in parts), values if parent else (False,) * 3)
                    self.assertEqual(core.normalize_shadows(got), got)

    def test_the_new_wake_needs_the_water_option_and_is_off_by_default(self):
        on = {"screen_space_reflections": True, "universal_atlas": True, "ssr_water_shader": True}
        self.assertFalse(core.normalize_shadows(on)["water_wakes"])
        self.assertTrue(core.normalize_shadows({**on, "water_wakes": True})["water_wakes"])
        for missing in on:
            self.assertFalse(core.normalize_shadows({**on, "water_wakes": True, missing: False})["water_wakes"])

    def test_removed_settings_are_dropped(self):
        old = {"profile": "universal", "cpu_io_tuning": True, "frame_pacing": True, "p_cores_only": True,
               "volumetric_godrays": True, "asm_static_shadows": True, "ambient_occlusion": True,
               "atlas_scale": 4, "exe_shadow_patch": True}
        shadows = core.normalize_shadows(old)
        self.assertEqual(set(shadows), set(core.DEFAULT_SHADOWS_CONFIG))
        self.assertEqual(shadows["atlas_scale"], 4)
        self.assertTrue(shadows["exe_shadow_patch"])

    def test_old_stock_profile_keeps_native_features_off(self):
        shadows = core.normalize_shadows(
            {"profile": "stock", "water_effects": True, **{k: True for k in core.NATIVE_FEATURE_KEYS}})
        self.assertFalse(any(shadows[k] for k in core.NATIVE_FEATURE_KEYS))
        self.assertTrue(shadows["water_effects"])

    def test_cpu_opt_defaults_on_for_new_and_old_configs(self):
        self.assertTrue(core.DEFAULT_SHADOWS_CONFIG["cpu_opt"])
        self.assertTrue(core.normalize_shadows({})["cpu_opt"])
        self.assertTrue(core.normalize_shadows({"dynamic_shadows": True})["cpu_opt"])
        self.assertFalse(core.normalize_shadows({"dynamic_shadows": True, "cpu_opt": False})["cpu_opt"])
        self.assertFalse(core.normalize_shadows({"profile": "stock"})["cpu_opt"])

    def test_experimental_cpu_switches_are_off_unless_saved_on(self):
        for key in ("spread_bone_uploads", "pipeline_hash_opt"):
            self.assertIs(core.normalize_shadows({})[key], False)
            self.assertIs(core.normalize_shadows({"universal_atlas": True, "cpu_opt": True})[key], False)
            self.assertIs(core.normalize_shadows({key: True})[key], True)

    def test_non_dict_gives_defaults_and_does_not_mutate_defaults(self):
        for raw in (None, [], "x", 5):
            self.assertEqual(core.normalize_shadows(raw), core.DEFAULT_SHADOWS_CONFIG)
        merged = core.normalize_shadows({"atlas_scale": 4})
        merged["atlas_scale"] = 2
        self.assertEqual(core.DEFAULT_SHADOWS_CONFIG["atlas_scale"], 3)


class AnyNativeEnabledTests(unittest.TestCase):
    def test_each_native_feature_enables_native(self):
        for key in core.NATIVE_FEATURE_KEYS:
            self.assertTrue(core._any_native_enabled({key: True}), key)

    def test_removed_features_do_not(self):
        self.assertFalse(core._any_native_enabled(
            {"cpu_opt": False, "cpu_io_tuning": True, "p_cores_only": True,
             "volumetric_godrays": True, "asm_static_shadows": True}))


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
        fake_build.make_mod = lambda *a, members, **k: self._zip_bytes({f"res/{path}": b"fxo" for path in members})
        fake_build.check_client = lambda client: None  # the verified client build
        self.fake_build = fake_build
        for patcher in (
            mock.patch.object(shadows, "build", fake_build, create=True),
            mock.patch.dict(sys.modules, {"shadows.build": fake_build}),
            mock.patch.object(core_recipe, "_patch_terrain2_bytes", side_effect=lambda raw: (raw, None)),
            mock.patch.object(patch_water_effects, "verified_water_package",
                              side_effect=lambda client: self._zip_bytes({TRACKSLIP: b"water"})),
            mock.patch.object(core_recipe, "make_wet_tank_presets", return_value=dict.fromkeys(WET_PRESETS, b"wet")),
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
        base = {"dynamic_shadows": False, "soft_scenery_shadows": False, "water_effects": False, "terrain_visuals": False}
        cfg = {"game_dir": str(self.game), "profile": profile, "tanks": [], "shadows": {**base, **shadows}}
        res = core.build_unified_core_wotmod(str(self.game), cfg, out_dir=str(self.out))
        with zipfile.ZipFile(res["path"]) as zf:
            names = set(zf.namelist())
            engine = wot_common.decode_packed_xml(zf.read("res/engine_config.xml"))
            streaming = (wot_common.decode_packed_xml(zf.read("res/streaming_config.xml"))
                         if "res/streaming_config.xml" in names else None)
        return names, engine, streaming

    def test_streaming_uses_vram_profile_with_precache_off(self):
        _, engine, streaming = self._build(frame_pacing=True, cpu_io_tuning=True)  # removed settings are ignored
        self.assertEqual(engine.find_value("renderer/StreamedTexturePrecache/Mode"), "OFF")
        self.assertIsNone(engine.find_value("animation/streamCacheSizeKB"))
        self.assertIsNone(engine.find_value("soundMgr/WWISE_adv_profile/memoryManager_64bit/IOPoolSize"))
        self.assertEqual(streaming.find_value("loadrate"), core.VRAM_PROFILES["enthusiast"]["loadrate"])

    def test_stock_vram_profile_leaves_streaming_config_alone(self):
        names, engine, _ = self._build(profile="stock")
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

    def test_water_surface_adds_foam_textures_only_with_its_parent(self):
        foam = {f"res/{member}" for members in core_recipe.FOAM_MEMBERS.values() for member in members}
        with mock.patch.object(core_recipe, "make_foam_textures", return_value=dict.fromkeys(foam, b"foam")) as make:
            on = {"universal_atlas": True, "screen_space_reflections": True, "ssr_water_shader": True}
            self.assertLessEqual(foam, self._build(**on)[0])
            for off in ({**on, "ssr_water_shader": False}, {**on, "screen_space_reflections": False}, {**on, "universal_atlas": False}):
                self.assertFalse(foam & self._build(**off)[0])
            self.assertEqual(make.call_count, 1)

    def test_patch_day_build_leaves_out_only_client_specific_parts(self):
        def fail(client):
            raise ValueError("Expected client")

        self.fake_build.check_client = fail
        cfg = {"game_dir": str(self.game), "profile": "enthusiast", "tanks": [], "shadows": {
            "dynamic_shadows": True, "water_effects": True, "soft_scenery_shadows": True, "terrain_visuals": False,
            "universal_atlas": True, "screen_space_reflections": True, "ssr_water_shader": True}}
        res = core.build_unified_core_wotmod(str(self.game), cfg, str(self.out))
        names = set(res["entries"])
        self.assertFalse([n for n in names if n.startswith("res/shaders/")])
        self.assertFalse(({TRACKSLIP} | WET_PRESETS) & names)
        self.assertIn("res/engine_config.xml", names)
        self.assertIn("res/system/data/texture_detail_levels.xml", names)
        self.assertFalse([n for n in names if "/foam_" in n])
        self.assertIn("water_effects", res["warnings"][0])
        self.assertTrue(cfg["shadows"]["dynamic_shadows"], "the saved setting must stay on")

    def test_each_toggle_is_independent(self):
        names, _, _ = self._build(dynamic_shadows=True)
        self.assertTrue(any(n.startswith("res/shaders/") for n in names))
        self.assertFalse(({TRACKSLIP} | WET_PRESETS) & names)
        self.assertNotIn(TERRAIN, names)
        names, _, _ = self._build(water_effects=True)
        self.assertLessEqual({TRACKSLIP} | WET_PRESETS, names)
        self.assertFalse(any(n.startswith("res/shaders/") for n in names))
        names, _, _ = self._build(terrain_visuals=True)
        self.assertIn(TERRAIN, names)
        self.assertNotIn(TRACKSLIP, names)

    def test_shader_switches_are_independent(self):
        signatures = set()
        combinations = 1 << len(core.SHADER_MEMBERS)
        for bits in range(combinations):
            options = {key: bool(bits & (1 << i)) for i, key in enumerate(core.SHADER_MEMBERS)}
            names, _, _ = self._build(ambient_occlusion=True, **options)
            self.assertFalse(any(name.startswith("res/shaders/ssao/") for name in names))
            for key, paths in core.SHADER_MEMBERS.items():
                for path in paths:
                    self.assertEqual(f"res/{path}" in names, options[key])
            signatures.add(core._core_config_signature(str(self.game), {"shadows": options}))
        self.assertEqual(len(signatures), combinations)

    def test_particle_optimization_is_off_by_default_and_old_profiles_keep_it_off(self):
        self.assertFalse(core.DEFAULT_SHADOWS_CONFIG["particle_optimization"])
        old = {"dynamic_shadows": True, "screen_space_reflections": True, "soft_scenery_shadows": True}
        self.assertFalse(core.normalize_shadows(old)["particle_optimization"])
        self.assertTrue(core.normalize_shadows({**old, "particle_optimization": True})["particle_optimization"])
        particle = {f"res/{path}" for path in core.SHADER_MEMBERS["particle_optimization"]}
        self.assertFalse(particle & self._build(dynamic_shadows=True)[0])
        names = self._build(particle_optimization=True)[0]
        self.assertLessEqual(particle, names)
        self.assertNotIn("res/shaders/shadow/dynamic_shadows.10.dx11.fxo", names)

    def test_particle_kernel_is_part_of_the_core_fingerprint(self):
        cfg = {"shadows": {"particle_optimization": True}}
        before = core._core_config_signature(str(self.game), cfg)
        real = core._core_source
        def source(path, *members):
            return "changed" if path.replace("\\", "/").endswith("shadows/particle_kernel.py") else real(path, *members)

        with mock.patch.object(core_recipe, "_core_source", side_effect=source):
            self.assertNotEqual(core._core_config_signature(str(self.game), cfg), before)

    def test_soft_scenery_shadows_are_on_by_default_and_change_the_signature(self):
        self.assertTrue(core.normalize_shadows({})["soft_scenery_shadows"])
        members = {f"res/{member}": b"fxo" for member in core.SCENERY_SHADOW_MEMBERS}
        self.fake_build.make_soft_scenery_shadows = lambda client: members
        self.assertFalse(set(members) & self._build()[0])
        self.assertLessEqual(set(members), self._build(soft_scenery_shadows=True)[0])
        signatures = {core._core_config_signature(str(self.game), {"shadows": {"soft_scenery_shadows": value}})
                      for value in (False, True)}
        self.assertEqual(len(signatures), 2)

    def test_wet_tank_shading_is_off_by_default_and_changes_the_signature(self):
        self.assertFalse(core.normalize_shadows({})["wet_tank_shading"])
        members = {f"res/{member}": b"fxo" for member in core_recipe.WET_SHADER_MEMBERS}
        self.fake_build.make_wet_tank_shading = lambda client: members
        dirt = {f"res/{member}" for names in core_recipe.DIRT_MEMBERS.values() for member in names}
        with mock.patch.object(core_recipe, "make_wet_textures", return_value=dict.fromkeys(dirt, b"dirt")):
            self.assertFalse((set(members) | dirt) & self._build()[0])
            self.assertLessEqual(set(members) | dirt, self._build(wet_tank_shading=True)[0])
        signatures = {core._core_config_signature(str(self.game), {"shadows": {"wet_tank_shading": value}})
                      for value in (False, True)}
        self.assertEqual(len(signatures), 2)

    def test_the_sharper_scenery_atlas_is_off_by_default_and_not_part_of_the_core(self):
        self.assertFalse(core.normalize_shadows({})["sharp_scenery_shadows"])
        signatures = {core._core_config_signature(str(self.game), {"shadows": {
            "soft_scenery_shadows": False, "sharp_scenery_shadows": value}}) for value in (False, True)}
        self.assertEqual(len(signatures), 1)

    def test_own_tank_sss_is_off_by_default_and_not_part_of_the_core(self):
        self.assertFalse(core.normalize_shadows({})["own_tank_sss"])
        signatures = {core._core_config_signature(str(self.game), {"shadows": {
            "soft_scenery_shadows": False, "own_tank_sss": value}}) for value in (False, True)}
        self.assertEqual(len(signatures), 1)

    def test_track_blur_is_off_by_default_and_not_part_of_the_core(self):
        self.assertFalse(core.normalize_shadows({})["track_blur"])
        signatures = {core._core_config_signature(str(self.game), {"shadows": {"track_blur": on, "track_blur_strength": strength}})
                      for on in (False, True) for strength in (1, 10)}
        self.assertEqual(len(signatures), 1)

    def test_track_mud_is_off_by_default_and_not_part_of_the_core(self):
        self.assertFalse(core.normalize_shadows({})["track_mud"])
        signatures = {core._core_config_signature(str(self.game), {"shadows": {"track_mud": value}}) for value in (False, True)}
        self.assertEqual(len(signatures), 1)

    def test_removed_settings_are_dropped(self):
        for key in ("contact_shadows", "ground_relief"):
            self.assertNotIn(key, core.normalize_shadows({key: True}))
        # A config that still has Detailed Ground Relief on builds the same core as one without it.
        self.assertFalse(any(name.startswith("res/shaders/") for name in self._build(ground_relief=True)[0]))


class ApplyNativeProfileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.game = Path(self.temp.name) / "game"
        self.mods = self.game / "mods" / "1"
        self.mods.mkdir(parents=True)
        patcher = mock.patch.object(core_deployer, "detect_client_paths",
                                    return_value={"valid": True, "mods_dir": str(self.mods), "version": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _apply(self, shadows):
        with mock.patch.object(spg, "apply_profile", return_value=["ok"]) as apply:
            core.apply_native_profile(str(self.game), {"shadows": shadows}, str(Path(self.temp.name) / "out"))
        apply.assert_called_once()
        return apply.call_args.args[2]

    def test_native_settings_passed(self):
        s = self._apply({"exe_shadow_patch": True, "extend_shadow_detail": True, "universal_atlas": True,
                         "atlas_scale": 4, "cpu_opt": False, "max_frame_latency": 7})  # a removed setting
        self.assertTrue(s.universal_shadow_patch and s.extend_shadow_detail and s.universal_atlas)
        self.assertFalse(s.cpu_opt)
        self.assertTrue(self._apply({"cpu_opt": True}).cpu_opt)
        self.assertFalse(s.spread_bone_uploads or s.pipeline_hash_opt)
        self.assertTrue(self._apply({"universal_atlas": True, "spread_bone_uploads": True}).spread_bone_uploads)
        self.assertTrue(self._apply({"cpu_opt": True, "pipeline_hash_opt": True}).pipeline_hash_opt)
        self.assertEqual(s.atlas_scale, 4)
        self.assertFalse(s.scenery_distance_detail)
        self.assertTrue(s.sniper_shadow_focus)
        self.assertFalse(self._apply({"universal_atlas": True, "sniper_shadow_focus": False}).sniper_shadow_focus)
        self.assertFalse(core.normalize_shadows({"profile": "stock", "universal_atlas": True})["sniper_shadow_focus"])
        self.assertFalse(s.own_tank_sss)
        self.assertTrue(self._apply({"universal_atlas": True, "sharp_scenery_shadows": True}).scenery_distance_detail)
        self.assertTrue(self._apply({"universal_atlas": True, "own_tank_sss": True}).own_tank_sss)
        self.assertFalse(s.track_mud)
        self.assertTrue(self._apply({"universal_atlas": True, "track_mud": True}).track_mud)
        self.assertEqual((s.track_blur, s.track_blur_strength), (False, 5))
        blurred = self._apply({"universal_atlas": True, "track_blur": True, "track_blur_strength": 8})
        self.assertEqual((blurred.track_blur, blurred.track_blur_strength), (True, 8))
        self.assertNotIn("max_frame_latency", core.normalize_shadows({"max_frame_latency": 7}))


class ProxyIniTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_round_trip_preserves_values(self):
        for atlas in (2, 3, 4):
            ini = self.root / f"p_{atlas}.ini"
            spg.save_ini(ini, spg.ProxySettings(atlas_scale=atlas))
            self.assertEqual(spg.load_ini(ini).atlas_scale, atlas)
        for scenery in (False, True):
            ini = self.root / f"scenery_{int(scenery)}.ini"
            ini.write_text("[ShadowProxy]\n; old 2x atlas\nSceneryAtlasScale=2\n", encoding="utf-8")
            spg.save_ini(ini, spg.ProxySettings(scenery_distance_detail=scenery))
            text = ini.read_text(encoding="utf-8")
            self.assertIn(f"SceneryDistanceDetail={int(scenery)}", text)
            self.assertNotIn("SceneryAtlasScale", text)
            self.assertEqual(spg.load_ini(ini).scenery_distance_detail, scenery)
        for focus in (False, True):
            ini = self.root / f"focus_{int(focus)}.ini"
            spg.save_ini(ini, spg.ProxySettings(sniper_shadow_focus=focus))
            self.assertIn(f"SniperShadowFocus={int(focus)}", ini.read_text(encoding="utf-8"))
            self.assertEqual(spg.load_ini(ini).sniper_shadow_focus, focus)
        for own_tank in (False, True):
            ini = self.root / f"own_tank_{int(own_tank)}.ini"
            spg.save_ini(ini, spg.ProxySettings(own_tank_sss=own_tank))
            self.assertIn(f"OwnTankSSS={1 if own_tank else 0}", ini.read_text(encoding="utf-8"))
            self.assertEqual(spg.load_ini(ini).own_tank_sss, own_tank)
        for spread in (False, True):
            ini = self.root / f"spread_{int(spread)}.ini"
            spg.save_ini(ini, spg.ProxySettings(spread_bone_uploads=spread))
            self.assertIn(f"SpreadBoneUploads={int(spread)}", ini.read_text(encoding="utf-8"))
            self.assertEqual(spg.load_ini(ini).spread_bone_uploads, spread)
        for mud in (False, True):
            ini = self.root / f"mud_{int(mud)}.ini"
            spg.save_ini(ini, spg.ProxySettings(track_mud=mud))
            self.assertIn(f"TrackMud={int(mud)}", ini.read_text(encoding="utf-8"))
            self.assertEqual(spg.load_ini(ini).track_mud, mud)
        for blur, strength in ((False, 1), (True, 10)):
            ini = self.root / f"blur_{strength}.ini"
            spg.save_ini(ini, spg.ProxySettings(track_blur=blur, track_blur_strength=strength))
            self.assertIn(f"TrackBlur={int(blur)}\nTrackBlurStrength={strength}\n", ini.read_text(encoding="utf-8"))
            loaded = spg.load_ini(ini)
            self.assertEqual((loaded.track_blur, loaded.track_blur_strength), (blur, strength))

    def test_saving_over_an_older_ini_drops_removed_keys(self):
        ini = self.root / "old.ini"
        ini.write_text("[ShadowProxy]\n; Pin to P-cores\nPCoresOnly=1\n\n; Godrays\nVolumetricGodrays=1\n"
                       "AsmStaticShadows=1\nUpgradeAsmDepth32=1\nFoliageOcclusionCull=1\n; Frame queue\nMaxFrameLatency=1\n; Old recorder\nTrace=1\nTraceDraws=500\n"
                       "; Keep me\nMyOwnKey=500\n", encoding="utf-8")
        spg.save_ini(ini, spg.ProxySettings(atlas_scale=4))
        text = ini.read_text(encoding="utf-8")
        for gone in ("PCoresOnly", "P-cores", "Godrays", "Asm", "Foliage", "MaxFrameLatency", "Frame queue", "Trace", "Old recorder"):
            self.assertNotIn(gone, text)
        self.assertIn("; Keep me\nMyOwnKey=500", text.replace("\r\n", "\n"))
        self.assertEqual(spg.load_ini(ini).atlas_scale, 4)

    @unittest.skipUnless((spg.PROJECT_DIR / "dist/proxy/eu_shadow_proxy.ini").is_file(), "needs a built proxy")
    def test_apply_removes_developer_shader_directory(self):
        ini = self.root / spg.INI_REL_PATH
        ini.parent.mkdir()
        ini.write_text("[ShadowProxy]\nShaderDir=C:\\trial\n  SHADERDIR = other\nMyOwnKey=1\n", encoding="utf-8")
        settings = spg.ProxySettings(universal_atlas=True, universal_shadow_patch=False)
        with (mock.patch.object(spg, "inspect_exe_binary", return_value=types.SimpleNamespace(state="STOCK")),
              mock.patch.object(spg, "inspect_engine_config", return_value={"state": "STOCK"}),
              mock.patch.object(spg, "inspect_streaming_config", return_value={"state": "STOCK"}),
              mock.patch.object(spg, "_matches_verified_exe", return_value=True)):
            files = spg.stage_client_files(self.root, self.root / "stage", settings,
                                           profile="universal", streaming_mode="stock")
        self.assertNotIn(b"shaderdir", files[spg.INI_REL_PATH].lower())
        self.assertIn(b"MyOwnKey=1", files[spg.INI_REL_PATH])
        self.assertNotIn("shaderdir", (spg.PROJECT_DIR / "proxy/eu_shadow_proxy.ini").read_text().lower())

    @unittest.skipUnless((spg.PROJECT_DIR / "dist/proxy/eu_shadow_proxy.ini").is_file(), "needs a built proxy")
    def test_ground_textures_are_installed_only_with_track_mud(self):
        for on in (False, True):
            settings = spg.ProxySettings(universal_atlas=True, universal_shadow_patch=False, track_mud=on)
            with (self.subTest(on),
                  mock.patch.object(spg, "inspect_exe_binary", return_value=types.SimpleNamespace(state="STOCK")),
                  mock.patch.object(spg, "inspect_engine_config", return_value={"state": "STOCK"}),
                  mock.patch.object(spg, "inspect_streaming_config", return_value={"state": "STOCK"}),
                  mock.patch.object(spg, "_matches_verified_exe", return_value=True),
                  mock.patch.object(spg, "make_tiles", return_value=b"tiles") as make):
                files = spg.stage_client_files(self.root, self.root / f"stage{on}", settings,
                                               profile="universal", streaming_mode="stock")
            self.assertEqual(make.called, on)
            self.assertEqual(files[spg.TRACK_MUD_REL_PATH], b"tiles" if on else None)
            self.assertIn(b"TrackMud=%d" % on, files[spg.INI_REL_PATH])

    @unittest.skipUnless(spg.DIST_PROXY_DLL.is_file() and spg.DIST_CPU_OPT_DLL.is_file(), "needs a built proxy and CPU optimizer")
    def test_apply_writes_the_experimental_cpu_switches(self):
        for spread, pipeline_hash in itertools.product((False, True), repeat=2):
            settings = spg.ProxySettings(universal_atlas=True, universal_shadow_patch=False, cpu_opt=True,
                                         spread_bone_uploads=spread, pipeline_hash_opt=pipeline_hash)
            with (self.subTest(spread=spread, pipeline_hash=pipeline_hash),
                  mock.patch.object(spg, "inspect_exe_binary", return_value=types.SimpleNamespace(state="STOCK")),
                  mock.patch.object(spg, "inspect_engine_config", return_value={"state": "STOCK"}),
                  mock.patch.object(spg, "inspect_streaming_config", return_value={"state": "STOCK"}),
                  mock.patch.object(spg, "_matches_verified_exe", return_value=True)):
                files = spg.stage_client_files(self.root, self.root / f"stage{spread}{pipeline_hash}", settings,
                                               profile="universal", streaming_mode="stock")
                self.assertIn(b"\nSpreadBoneUploads=%d" % spread, files[spg.INI_REL_PATH])
                self.assertIn(b"\nPipelineHashOpt=%d" % pipeline_hash, files[spg.CPU_OPT_INI_REL_PATH])

    def test_generated_ini_is_recognised_and_foreign_content_is_not(self):
        ini = self.root / "eu_shadow_proxy.ini"
        spg.save_ini(ini, spg.ProxySettings(atlas_scale=4))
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

    @unittest.skipUnless((spg.PROJECT_DIR / "dist/proxy/eu_shadow_proxy.ini").is_file(), "needs a built proxy")
    def test_shipped_template_is_recognised(self):
        ini = self.root / "eu_shadow_proxy.ini"
        from shadows.proxy_config import DIST_PROXY_INI
        ini.write_bytes(DIST_PROXY_INI.read_bytes())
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
        self.cpu_dll = self.game / "win64" / "version.dll"
        self.cpu_ini = self.game / "win64" / "wot_cpu_opt.ini"
        patcher = mock.patch.object(core_deployer, "detect_client_paths",
                                    return_value={"valid": True, "mods_dir": str(self.mods), "version": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _restore(self):
        with mock.patch.object(spg, "is_wot_running", return_value=False), \
             mock.patch.object(spg, "ensure_game_closed"):
            return core.restore_stock(str(self.game), {}, str(self.out))

    def test_generated_ini_is_removed(self):
        spg.save_ini(self.ini, spg.ProxySettings(atlas_scale=2))
        self.cpu_dll.write_bytes(b"MZ" + "wot_cpu_opt.ini".encode("utf-16-le"))
        self.cpu_ini.write_text("[CpuOpt]\nEnabled=1\nRecordFrames=0\n", encoding="utf-8")
        result = self._restore()
        self.assertFalse(self.ini.exists(), result)
        self.assertFalse(self.cpu_dll.exists(), result)
        self.assertFalse(self.cpu_ini.exists(), result)
        self.assertTrue(any("eu_shadow_proxy.ini" in line for line in result["native_logs"]))
        self.assertTrue(any("version.dll" in line for line in result["native_logs"]))
        self.assertTrue(any("wot_cpu_opt.ini" in line for line in result["native_logs"]))
        self.assertFalse(result["errors"])

    def test_foreign_ini_is_preserved_with_a_note(self):
        spg.save_ini(self.ini, spg.ProxySettings())
        edited = self.ini.read_bytes() + b"SomeOtherTool=1\n"
        self.ini.write_bytes(edited)
        self.cpu_dll.write_bytes(b"foreign version.dll")
        self.cpu_ini.write_text("[CpuOpt]\nEnabled=1\nForeignKey=1\n", encoding="utf-8")
        result = self._restore()
        self.assertEqual(self.ini.read_bytes(), edited)
        self.assertEqual(self.cpu_dll.read_bytes(), b"foreign version.dll")
        self.assertTrue(any("Preserved unowned native file" in e and "eu_shadow_proxy.ini" in e
                            for e in result["notes"]), result["notes"])
        self.assertTrue(any("Preserved unowned native file" in e and "version.dll" in e
                            for e in result["notes"]), result["notes"])
        self.assertTrue(any("Preserved unowned native file" in e and "wot_cpu_opt.ini" in e
                            for e in result["notes"]), result["notes"])
        self.assertTrue(result["ok"], result["errors"])


class ConfigEndpointTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cfg_path = os.path.join(self.temp.name, "config.json")
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump({"schema_version": 1, "game_dir": self.temp.name, "profile": "enthusiast", "tanks": []}, f)
        self.host = RustHostServer(self.cfg_path, data_dir=self.temp.name).start()
        self.addCleanup(self.host.stop)
        self.base = f"http://127.0.0.1:{self.host.port}"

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

    def test_sniper_focus_round_trip(self):
        for enabled in (True, False):
            with self._post(lambda s, enabled=enabled: s.update(universal_atlas=True, sniper_shadow_focus=enabled)) as response:
                self.assertEqual(json.load(response)["config"]["shadows"]["sniper_shadow_focus"], enabled)

    def test_removed_settings_are_dropped_on_save(self):
        with self._post(lambda s: s.update(profile="universal", cpu_io_tuning=True, p_cores_only="yes")) as response:
            saved = json.load(response)["config"]["shadows"]
        self.assertEqual(set(saved), set(core.DEFAULT_SHADOWS_CONFIG))
        with open(self.cfg_path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["shadows"], saved)

    def test_non_bool_toggle_is_rejected(self):
        for bad in ("yes", 1, None):
            with self.subTest(bad=bad):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    self._post(lambda s, bad=bad: s.__setitem__("universal_atlas", bad))
                self.assertEqual(ctx.exception.code, 400)
                ctx.exception.close()


if __name__ == "__main__":
    unittest.main()
