import itertools
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
from unified import unified_core as core  # noqa: E402
from unified import verify_unified as vu  # noqa: E402
from shadows import build as shadows_build  # noqa: E402
from shadows import profile_apply as spg  # noqa: E402
from shadows import track_mud_tiles  # noqa: E402
from textures.scripts.wot_common import VRAM_PROFILES  # noqa: E402


def exe(**kw):
    base = dict(state="STOCK", details="", dynamic_dist=70.0, tree_dist=12.0, caster_bias_scale=1.0,
                caster_fixed_cancel=0.0, godrays_patched=False, asm_patched=False,
                extended_shadow_detail=False, target_shadow_focus=False, fixed_split_weights=False)
    base.update(kw)
    return SimpleNamespace(**base)


def ini(**kw):
    base = dict(enabled=False, atlas_scale=3, fast_taa=False, taa_sharpness=3, ssr_v34=False,
                ssr_surfaces=True, ssr_water_rec=True, water_surface=False, water_wakes=False)
    base.update(kw)
    return SimpleNamespace(**base)


def cfg(**kw):
    return core.normalize_shadows(kw)


class NativeFixture(unittest.TestCase):
    """Temp client with dummy EXE/DLL/INI; the spg inspection functions are mocked."""

    def setUp(self):
        for cache in (vu._NATIVE_EXE_CACHE, vu._NATIVE_INI_CACHE, vu._NATIVE_PROXY_CACHE, vu._NATIVE_CPU_OPT_CACHE):
            cache.clear()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.game = Path(tmp.name)
        (self.game / "win64").mkdir()
        (self.game / "win64" / "WorldOfTanks.exe").write_bytes(b"exe")
        self.dll = self.game / "win64" / "d3d11.dll"
        self.ini_path = self.game / "win64" / "eu_shadow_proxy.ini"
        self.cpu_dll = self.game / "win64" / "version.dll"
        self.cpu_ini_path = self.game / "win64" / "wot_cpu_opt.ini"

    def inspect(self, shadows, exe_info=None, ini_cfg=None, proxy=None, cpu_opt=None, cpu_ini="[CpuOpt]\nEnabled=1\n"):
        """Run the facts collector. proxy/cpu_opt: None (no DLL) or (current, recognized)."""
        for cache in (vu._NATIVE_EXE_CACHE, vu._NATIVE_INI_CACHE, vu._NATIVE_PROXY_CACHE, vu._NATIVE_CPU_OPT_CACHE):
            cache.clear()
        for path in (self.dll, self.ini_path, self.cpu_dll, self.cpu_ini_path):
            path.unlink(missing_ok=True)
        if proxy is not None:
            self.dll.write_bytes(b"dll")
        if ini_cfg is not None:
            self.ini_path.write_text("[ShadowProxy]\n", encoding="utf-8")
        if cpu_opt is not None:
            self.cpu_dll.write_bytes(b"version")
            if cpu_ini is not None:
                self.cpu_ini_path.write_text(cpu_ini, encoding="utf-8")
        with (
            mock.patch.object(spg, "inspect_exe_binary", return_value=exe_info or exe()),
            mock.patch.object(spg, "load_ini", return_value=ini_cfg),
            mock.patch.object(spg, "proxy_artifact_status", return_value=proxy or (False, False)),
            mock.patch.object(spg, "cpu_opt_artifact_status", return_value=cpu_opt or (False, False)),
        ):
            return vu._native_shadow_facts(str(self.game), shadows, client_version=vu.SHADOW_CLIENT_VERSION)

    def features(self, shadows, synced=True, **inspect_kw):
        native, facts = self.inspect(shadows, **inspect_kw)
        return vu._shadow_feature_states(shadows, synced, native, facts), native


class VfsFeatureTests(NativeFixture):
    def test_each_vfs_state(self):
        on, _ = self.features(cfg(terrain_visuals=True), synced=True)
        self.assertEqual(on["terrain_visuals"]["state"], "applied")
        self.assertEqual(on["dynamic_shadows"]["state"], "applied")
        pending, _ = self.features(cfg(terrain_visuals=True), synced=False)
        self.assertEqual(pending["terrain_visuals"]["state"], "pending")
        self.assertEqual(pending["terrain_visuals"]["detail"], "Apply to game to use this")
        off, _ = self.features(cfg(water_effects=False), synced=True)
        self.assertEqual(off["water_effects"]["state"], "off")
        removal, _ = self.features(cfg(water_effects=False), synced=False)
        self.assertEqual(removal["water_effects"]["state"], "pending")
        self.assertEqual(removal["water_effects"]["detail"], "Goes away at the next apply")

    def test_off_option_without_an_installed_pack_has_nothing_to_remove(self):
        native, facts = self.inspect(cfg())
        feats = vu._shadow_feature_states(cfg(water_effects=False), False, native, facts, core_installed=False)
        self.assertEqual(feats["water_effects"], {"state": "off", "detail": "Not turned on"})

    def test_key_set_and_order(self):
        feats, _ = self.features(cfg())
        self.assertEqual(list(feats), [
            "dynamic_shadows", "soft_scenery_shadows",
            "water_effects", "terrain_visuals", "particle_optimization", "wet_tank_shading",
            "screen_space_reflections", "ssr_surface_reflections", "ssr_water_reflections", "ssr_water_shader", "water_wakes",
            "exe_shadow_patch", "extend_shadow_detail", "universal_atlas",
            "sharp_scenery_shadows", "sniper_shadow_focus", "own_tank_sss", "track_mud", "track_blur", "fast_taa",
            "spread_bone_uploads", "cpu_opt", "pipeline_hash_opt"])

    def test_particle_optimization_states_and_duplicate_standalone_mods(self):
        off, _ = self.features(cfg())
        self.assertEqual(off["particle_optimization"]["state"], "off")
        on, _ = self.features(cfg(particle_optimization=True))
        self.assertEqual(on["particle_optimization"]["state"], "applied")
        native, facts = self.inspect(cfg(particle_optimization=True))
        dup = vu._shadow_feature_states(cfg(particle_optimization=True), True, native, facts,
                                        particle_duplicates=["WOT-GIM-particles-v3.wotmod"])
        self.assertEqual(dup["particle_optimization"]["state"], "conflict")
        self.assertIn("WOT-GIM-particles-v3.wotmod", dup["particle_optimization"]["detail"])
        ignored = vu._shadow_feature_states(cfg(), True, native, facts, particle_duplicates=["x.wotmod"])
        self.assertEqual(ignored["particle_optimization"]["state"], "off")


class ParticleOverrideConflictTests(unittest.TestCase):
    def test_finds_standalone_packages_and_loose_files_but_not_our_own(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        mods = Path(tmp) / "mods" / "2.4.2.1"
        mods.mkdir(parents=True)
        member = "res/" + core.SHADER_MEMBERS["particle_optimization"][0]
        for name in ("WOT-GIM-particles-v2-EU.wotmod", core.CORE_WOTMOD, "wotgim_tank_x.wotmod", "other.wotmod"):
            with zipfile.ZipFile(mods / name, "w") as zf:
                zf.writestr(member if name != "other.wotmod" else "res/readme.txt", b"x")
        (mods / "broken.wotmod").write_bytes(b"not a zip")
        self.assertEqual(core.particle_override_conflicts(str(mods)), ["WOT-GIM-particles-v2-EU.wotmod"])
        loose = Path(tmp) / "res_mods" / "2.4.2.1" / core.SHADER_MEMBERS["particle_optimization"][0]
        loose.parent.mkdir(parents=True)
        loose.write_bytes(b"x")
        self.assertEqual(core.particle_override_conflicts(str(mods))[1],
                         "res_mods/" + core.SHADER_MEMBERS["particle_optimization"][0])
        self.assertEqual(core.particle_override_conflicts(""), [])
        self.assertEqual(core.particle_override_conflicts(str(Path(tmp) / "missing")), [])


class NativeFeatureTests(NativeFixture):
    def test_applied_pending_removal_off(self):
        patched = exe(state="SHADOWS_ONLY", dynamic_dist=600.0, tree_dist=12.0, fixed_split_weights=True)
        applied, _ = self.features(cfg(exe_shadow_patch=True), exe_info=patched)
        self.assertEqual(applied["exe_shadow_patch"]["state"], "applied")
        previous = exe(state="SHADOWS_ONLY", dynamic_dist=600.0)
        upgrade, _ = self.features(cfg(exe_shadow_patch=True), exe_info=previous)
        self.assertEqual(upgrade["exe_shadow_patch"]["state"], "pending")
        pending, _ = self.features(cfg(exe_shadow_patch=True))
        self.assertEqual(pending["exe_shadow_patch"]["state"], "pending")
        removal, _ = self.features(cfg(exe_shadow_patch=False), exe_info=patched)
        self.assertEqual(removal["exe_shadow_patch"]["state"], "pending")
        self.assertEqual(removal["exe_shadow_patch"]["detail"], "Goes away at the next apply")
        off, _ = self.features(cfg())
        self.assertEqual(off["exe_shadow_patch"]["state"], "off")

    def test_blocked_reports_reason_only_when_enabled(self):
        feats, native = self.features(cfg(extend_shadow_detail=True))
        self.assertEqual(native["blocked_reason"], "Extended detailed shadows require Extended Shadow Distances")
        self.assertEqual(feats["extend_shadow_detail"]["state"], "blocked")
        self.assertEqual(feats["extend_shadow_detail"]["detail"], native["blocked_reason"])
        self.assertEqual(feats["universal_atlas"]["state"], "off")

    def test_exe_still_holding_removed_patches_needs_apply(self):
        for leftover in ({"godrays_patched": True}, {"asm_patched": True}):
            with self.subTest(leftover):
                only, _ = self.inspect(cfg(), exe_info=exe(state="VISUALS_ONLY", **leftover))
                self.assertTrue(only["needs_apply"])
                mixed, _ = self.inspect(cfg(exe_shadow_patch=True), exe_info=exe(
                    state="PATCHED", dynamic_dist=600.0, tree_dist=12.0, **leftover))
                self.assertTrue(mixed["needs_apply"])

    def test_universal_atlas_requires_proxy_ini_scale_and_caster(self):
        caster = exe(state="CASTER_ONLY", caster_bias_scale=0.2, caster_fixed_cancel=0.0001)
        shadows = cfg(universal_atlas=True, atlas_scale=3)
        ok, _ = self.features(shadows, exe_info=caster, ini_cfg=ini(enabled=True, atlas_scale=3), proxy=(True, True))
        self.assertEqual(ok["universal_atlas"]["state"], "applied")
        wrong_scale, _ = self.features(shadows, exe_info=caster, ini_cfg=ini(enabled=True, atlas_scale=2),
                                       proxy=(True, True))
        self.assertEqual(wrong_scale["universal_atlas"]["state"], "pending")
        legacy, _ = self.features(shadows, exe_info=caster, ini_cfg=ini(enabled=True), proxy=(False, True))
        self.assertEqual(legacy["universal_atlas"]["state"], "pending")
        removal, _ = self.features(cfg(), exe_info=caster, ini_cfg=ini(enabled=True), proxy=(True, True))
        self.assertEqual(removal["universal_atlas"]["state"], "pending")

    def test_sharper_scenery_shadows_need_the_matching_proxy_setting(self):
        caster = exe(state="CASTER_ONLY", caster_bias_scale=0.2, caster_fixed_cancel=0.0001)
        for wanted in (False, True):
            for installed in (False, True):
                shadows = cfg(universal_atlas=True, sharp_scenery_shadows=wanted, cpu_opt=False)
                feats, native = self.features(shadows, exe_info=caster, proxy=(True, True),
                                              ini_cfg=ini(enabled=True, scenery_distance_detail=installed))
                matches = installed == wanted
                self.assertEqual(feats["universal_atlas"]["state"], "applied" if matches else "pending")
                self.assertEqual(native["needs_apply"], not matches)

    def test_own_tank_sss_needs_the_matching_proxy_setting(self):
        caster = exe(state="CASTER_ONLY", caster_bias_scale=0.2, caster_fixed_cancel=0.0001)
        for wanted in (False, True):
            for installed in (False, True):
                shadows = cfg(universal_atlas=True, own_tank_sss=wanted, cpu_opt=False)
                feats, native = self.features(shadows, exe_info=caster, proxy=(True, True),
                                              ini_cfg=ini(enabled=True, own_tank_sss=installed))
                matches = installed == wanted
                self.assertEqual(feats["universal_atlas"]["state"], "applied" if matches else "pending")
                self.assertEqual(native["needs_apply"], not matches)

    def test_spread_bone_uploads_needs_the_matching_proxy_setting(self):
        caster = exe(state="CASTER_ONLY", caster_bias_scale=0.2, caster_fixed_cancel=0.0001)
        for wanted, installed in itertools.product((False, True), repeat=2):
            with self.subTest(wanted=wanted, installed=installed):
                shadows = cfg(universal_atlas=True, spread_bone_uploads=wanted, cpu_opt=False)
                feats, native = self.features(shadows, exe_info=caster, proxy=(True, True),
                                              ini_cfg=ini(enabled=True, spread_bone_uploads=installed))
                self.assertEqual(native["needs_apply"], installed != wanted)
                self.assertEqual(feats["spread_bone_uploads"]["state"],
                                 "pending" if installed != wanted else "applied" if wanted else "off")

    def test_pipeline_hash_needs_the_matching_cpu_optimizer_setting(self):
        for wanted, installed in itertools.product((False, True), repeat=2):
            with self.subTest(wanted=wanted, installed=installed):
                feats, native = self.features(cfg(cpu_opt=True, pipeline_hash_opt=wanted), cpu_opt=(True, True),
                                              cpu_ini=f"[CpuOpt]\nEnabled=1\nPipelineHashOpt={int(installed)}\n")
                self.assertEqual(native["needs_apply"], installed != wanted)
                self.assertEqual(native["cpu_opt_matches"], installed == wanted)
                self.assertEqual(feats["pipeline_hash_opt"]["state"],
                                 "pending" if installed != wanted else "applied" if wanted else "off")

    def test_track_mud_needs_the_proxy_setting_and_the_ground_textures(self):
        caster = exe(state="CASTER_ONLY", caster_bias_scale=0.2, caster_fixed_cancel=0.0001)
        tiles = self.game / "win64/eu_shadow_track_mud.bin"
        for wanted, installed, content in itertools.product((False, True), (False, True), (None, b"damaged", "good")):
            with self.subTest(wanted=wanted, installed=installed, content=content):
                textures = content == "good"
                tiles.unlink(missing_ok=True)
                if content is not None:
                    tiles.write_bytes(track_mud_tiles.file_header() if textures else content)
                if textures:
                    os.truncate(tiles, track_mud_tiles.FILE_BYTES)
                shadows = cfg(universal_atlas=True, track_mud=wanted, cpu_opt=False)
                feats, native = self.features(shadows, exe_info=caster, proxy=(True, True),
                                              ini_cfg=ini(enabled=True, track_mud=installed))
                matches = (installed and textures) == wanted
                self.assertEqual(native["needs_apply"], not matches)
                self.assertEqual(feats["track_mud"]["state"], "applied" if wanted and matches else "off" if matches else "pending")

    def test_track_blur_needs_the_matching_proxy_setting(self):
        caster = exe(state="CASTER_ONLY", caster_bias_scale=0.2, caster_fixed_cancel=0.0001)
        for wanted, installed, strength in itertools.product((False, True), (False, True), (5, 8)):
            with self.subTest(wanted=wanted, installed=installed, strength=strength):
                shadows = cfg(universal_atlas=True, track_blur=wanted, cpu_opt=False)
                feats, native = self.features(shadows, exe_info=caster, proxy=(True, True),
                                              ini_cfg=ini(enabled=True, track_blur=installed, track_blur_strength=strength))
                matches = installed == wanted and strength == 5
                self.assertEqual(native["needs_apply"], not matches)
                self.assertEqual(feats["universal_atlas"]["state"], "applied" if matches else "pending")
                self.assertEqual(feats["track_blur"]["state"],
                                 "off" if not wanted and not installed else "applied" if wanted == installed else "pending")

    def test_ssr_v34_needs_the_matching_proxy_setting(self):
        caster = exe(state="CASTER_ONLY", caster_bias_scale=0.2, caster_fixed_cancel=0.0001)
        for wanted in (False, True):
            for installed in (False, True):
                with self.subTest(wanted=wanted, installed=installed):
                    shadows = cfg(universal_atlas=True, screen_space_reflections=wanted, cpu_opt=False)
                    feats, native = self.features(shadows, exe_info=caster, proxy=(True, True),
                                                  ini_cfg=ini(enabled=True, ssr_v34=installed))
                    state = ("applied" if installed else "pending") if wanted else ("pending" if installed else "off")
                    self.assertEqual(feats["screen_space_reflections"]["state"], state)
                    self.assertEqual(native["needs_apply"], installed != wanted)

    def test_every_reflection_part_needs_its_own_proxy_setting(self):
        caster = exe(state="CASTER_ONLY", caster_bias_scale=0.2, caster_fixed_cancel=0.0001)
        fields = {"ssr_surface_reflections": "ssr_surfaces", "ssr_water_reflections": "ssr_water_rec",
                  "ssr_water_shader": "water_surface"}
        for want in itertools.product((False, True), repeat=3):
            for have in itertools.product((False, True), repeat=3):
                with self.subTest(want=want, have=have):
                    shadows = cfg(universal_atlas=True, screen_space_reflections=True, cpu_opt=False,
                                  **dict(zip(fields, want)))
                    feats, native = self.features(
                        shadows, exe_info=caster, proxy=(True, True),
                        ini_cfg=ini(enabled=True, ssr_v34=True, **dict(zip(fields.values(), have))))
                    self.assertEqual(native["needs_apply"], want != have)
                    for key, wanted, installed in zip(fields, want, have):
                        state = ("applied" if installed else "pending") if wanted else ("pending" if installed else "off")
                        self.assertEqual(feats[key]["state"], state)

    def test_the_new_wake_needs_its_own_proxy_setting_and_the_water(self):
        caster = exe(state="CASTER_ONLY", caster_bias_scale=0.2, caster_fixed_cancel=0.0001)
        for want, water, have in itertools.product((False, True), repeat=3):
            with self.subTest(want=want, water=water, have=have):
                shadows = cfg(universal_atlas=True, screen_space_reflections=True, ssr_surface_reflections=True,
                              ssr_water_reflections=True, ssr_water_shader=True, water_wakes=want, cpu_opt=False)
                feats, native = self.features(shadows, exe_info=caster, proxy=(True, True),
                                              ini_cfg=ini(enabled=True, ssr_v34=True, water_surface=water, water_wakes=have))
                runs = water and have
                self.assertEqual(native["needs_apply"], not water or runs != want)
                self.assertEqual(feats["water_wakes"]["state"],
                                 ("applied" if runs else "pending") if want else ("pending" if runs else "off"))

    def test_sniper_shadow_focus_needs_the_matching_proxy_setting(self):
        caster = exe(state="CASTER_ONLY", caster_bias_scale=0.2, caster_fixed_cancel=0.0001)
        for wanted in (False, True):
            for installed in (False, True):
                shadows = cfg(universal_atlas=True, sniper_shadow_focus=wanted, cpu_opt=False)
                feats, native = self.features(shadows, exe_info=caster, proxy=(True, True),
                                              ini_cfg=ini(enabled=True, sniper_shadow_focus=installed))
                matches = installed == wanted
                self.assertEqual(feats["universal_atlas"]["state"], "applied" if matches else "pending")
                self.assertEqual(native["needs_apply"], not matches)

    def test_cpu_opt_states(self):
        pending, native_p = self.features(cfg(cpu_opt=True))
        self.assertEqual(pending["cpu_opt"]["state"], "pending")
        self.assertTrue(native_p["needs_apply"])
        applied, native_ok = self.features(cfg(cpu_opt=True), cpu_opt=(True, True))
        self.assertEqual(applied["cpu_opt"]["state"], "applied")
        self.assertFalse(native_ok["needs_apply"])
        self.assertEqual(native_ok["cpu_opt_state"], "current")
        outdated, native_old = self.features(cfg(cpu_opt=True), cpu_opt=(False, True))
        self.assertEqual(outdated["cpu_opt"]["state"], "pending")
        self.assertTrue(native_old["needs_apply"])
        self.assertEqual(native_old["cpu_opt_state"], "outdated")
        removal, native_rem = self.features(cfg(cpu_opt=False), cpu_opt=(True, True))
        self.assertEqual(removal["cpu_opt"]["state"], "pending")
        self.assertEqual(removal["cpu_opt"]["detail"], "Goes away at the next apply")
        self.assertTrue(native_rem["needs_apply"])
        off, native_off = self.features(cfg(cpu_opt=False))
        self.assertEqual(off["cpu_opt"]["state"], "off")
        self.assertFalse(native_off["needs_apply"])

    def test_shadow_profile_stock_is_off_unless_effect_remains(self):
        clean, native = self.features(cfg(profile="stock", exe_shadow_patch=True, universal_atlas=True))
        self.assertFalse(native["any_enabled"])
        for key in ("exe_shadow_patch", "universal_atlas", "extend_shadow_detail", "cpu_opt"):
            self.assertEqual(clean[key]["state"], "off", key)
        patched = exe(state="SHADOWS_ONLY", dynamic_dist=300.0)
        leftover, _ = self.features(cfg(profile="stock", exe_shadow_patch=True), exe_info=patched)
        self.assertEqual(leftover["exe_shadow_patch"]["state"], "pending")
        self.assertEqual(leftover["exe_shadow_patch"]["detail"], "Goes away at the next apply")

    def test_inspection_failure_reports_pending_instead_of_raising(self):
        with (
            mock.patch.object(spg, "inspect_exe_binary", side_effect=OSError("locked")),
            mock.patch.object(spg, "load_ini", return_value=None),
            mock.patch.object(spg, "proxy_artifact_status", return_value=(False, False)),
        ):
            native, facts = vu._native_shadow_facts(
                str(self.game), cfg(exe_shadow_patch=True), client_version=vu.SHADOW_CLIENT_VERSION)
        feats = vu._shadow_feature_states(cfg(exe_shadow_patch=True), True, native, facts)
        self.assertEqual(feats["exe_shadow_patch"], {"state": "pending", "detail": "Couldn't check the game"})


class ProxyStateTests(NativeFixture):
    def test_proxy_source_id_covers_the_shader_folders(self):
        (self.game / "build_proxy.py").write_bytes(b"build\r\n")
        (self.game / "config.cpp").write_bytes(b"config\n")
        for folder, name in (("main", "a.hlsl"), ("main", "b.hlsli"), ("nvidia", "a.hlsl"), ("amd", "a.hlsl")):
            (self.game / "shaders" / folder).mkdir(parents=True, exist_ok=True)
            (self.game / "shaders" / folder / name).write_bytes(f"{folder}\r\n".encode())
        self.assertEqual(spg.proxy_source_id(self.game), "6e4b6b5f320e")  # as in status.rs

    def test_proxy_stamp_is_metadata_only(self):
        for sample in (b"foreign", spg.PROXY_INI_MARKER, b"WOTGIM-BUILD:bad:0123456789ab\0"):
            self.dll.write_bytes(sample)
            self.assertIsNone(spg.proxy_build_id(self.dll))
        (self.game / "build_proxy.py").write_bytes(b"build\r\n")
        source = self.game / "config.cpp"
        source.write_bytes(b"config\n")
        self.assertEqual(spg.proxy_source_id(self.game), "5645578b1a27")
        app = self.game / "app.dll"
        for rev in ("0123456789ab", "0123456789ab-dirty", "unknown"):
            stamp = f"{rev}:5645578b1a27"
            self.dll.write_bytes(f"MZ\0WOTGIM-BUILD:{stamp}\0more".encode())
            self.assertEqual(spg.proxy_build_id(self.dll), stamp)
            self.assertEqual(spg.proxy_artifact_status(self.dll), (False, False))
        app.write_bytes(self.dll.read_bytes())
        with mock.patch.object(spg, "DIST_PROXY_DLL", app), mock.patch.object(spg, "PROXY_DIR", self.game):
            self.assertFalse(spg.proxy_build_status(self.dll)["proxy_build_stale"])
            source.write_bytes(b"changed")
            self.assertTrue(spg.proxy_build_status(self.dll)["proxy_build_stale"])

    def test_apply_logs_the_installed_stamp_only_after_writing(self):
        (self.game / spg.MOD_FOLDER).mkdir(parents=True)
        stamp = "WOTGIM-BUILD:0123456789ab:5645578b1a27"
        settings = spg.ProxySettings(use_wotmod=False, use_water_mod=False, use_visual_mod=False)
        with (mock.patch.object(spg, "ensure_game_closed"),
              mock.patch.object(spg, "check_client"),
              mock.patch.object(spg, "check_managed_assets"),
              mock.patch.object(spg, "stage_client_files",
                                side_effect=lambda *a, **kw: {spg.DLL_REL_PATH: stamp.encode() + b"\0"})):
            preview = spg.apply_profile(self.game, "universal", settings, preview=True)
            self.assertFalse(any(stamp in line for line in preview))
            logs = spg.apply_profile(self.game, "universal", settings)
            self.assertIn(f"Installed shadow proxy {stamp}", logs)
            self.assertEqual(self.dll.read_bytes(), stamp.encode() + b"\0")

    def test_all_proxy_states(self):
        expected = {
            "absent": None,
            "current": (True, True),
            "outdated": (False, True),
            "unrecognized": (False, False),
        }
        for name, proxy in expected.items():
            with self.subTest(name):
                for cache in (vu._NATIVE_EXE_CACHE, vu._NATIVE_INI_CACHE, vu._NATIVE_PROXY_CACHE):
                    cache.clear()
                if self.dll.exists():
                    self.dll.unlink()
                native, _ = self.inspect(cfg(), proxy=proxy)
                self.assertEqual(native["proxy_state"], name)

    def test_proxy_status_is_cached_by_file_identity(self):
        self.dll.write_bytes(b"dll")
        with mock.patch.object(spg, "proxy_artifact_status", return_value=(True, True)) as status:
            vu._proxy_status_cached(spg, self.dll)
            vu._proxy_status_cached(spg, self.dll)
            self.assertEqual(status.call_count, 1)
            self.dll.write_bytes(b"dll changed")
            vu._proxy_status_cached(spg, self.dll)
            self.assertEqual(status.call_count, 2)


class FakeNode:
    def __init__(self, values):
        self.values = values
        self.children = []

    def find_value(self, path):
        return self.values.get(path)

    def find(self, name):
        return None


class CoreStreamingVerificationTests(unittest.TestCase):
    def check(self, config, engine_mode, loadrate):
        vram = VRAM_PROFILES["enthusiast"]
        nodes = {
            b"engine": FakeNode({"renderer/StreamedTexturePrecache/Mode": engine_mode,
                                 "renderer/maxDetailDistance": 150}),
            b"stream": FakeNode({"loadrate": loadrate, "textures/tanks": vram["textures_tanks"]}),
            b"tdl": FakeNode({}),
        }
        with tempfile.TemporaryDirectory() as tmp:
            with zipfile.ZipFile(Path(tmp) / core.CORE_WOTMOD, "w", zipfile.ZIP_STORED) as zf:
                zf.writestr("meta.xml", b"m")
                zf.writestr("res/engine_config.xml", b"engine")
                zf.writestr("res/streaming_config.xml", b"stream")
                zf.writestr("res/system/data/texture_detail_levels.xml", b"tdl")
            with mock.patch.object(vu, "decode_packed_xml", side_effect=lambda data: nodes[bytes(data)]):
                return vu._check_unified_core(tmp, config, {}, tmp)

    def base(self, **shadows):
        return {"profile": "enthusiast", "shadows": {
            "dynamic_shadows": False, "soft_scenery_shadows": False, "water_effects": False, "terrain_visuals": False, **shadows}}

    PAST = "Missing content or vehicles directory"  # first failure after the streaming checks

    def test_expects_off_precache_and_vram_loadrate(self):
        lr = VRAM_PROFILES["enthusiast"]["loadrate"]
        config = self.base()
        self.assertEqual(self.check(config, "OFF", lr)[1], f"{self.PAST} in texture_detail_levels.xml")
        self.assertIn("expected 'OFF'", self.check(config, "AUTO", lr)[1])
        self.assertEqual(self.check(config, "OFF", lr + 1)[1], f"streaming loadrate != {lr}")

    def test_stock_vram_profile_skips_streaming_checks(self):
        config = self.base()
        config["profile"] = "stock"
        ok, detail = self.check(config, "OFF", 0)
        self.assertEqual(detail, f"{self.PAST} in texture_detail_levels.xml")


class CoreSignatureVerificationTests(unittest.TestCase):
    """Full Verify uses the same core signature as Apply, so an outdated graphics pack can't pass."""

    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.config = {"profile": "stock", "shadows": {
            "dynamic_shadows": True, "screen_space_reflections": False, "soft_scenery_shadows": False,
            "water_effects": False, "terrain_visuals": False}}
        tdl = FakeNode({})
        tdl.children = [SimpleNamespace(name="directory", path="content"),
                        SimpleNamespace(name="directory", path="vehicles", children=[])]
        nodes = {b"engine": FakeNode({"renderer/StreamedTexturePrecache/Mode": "OFF",
                                      "renderer/maxDetailDistance": 150}), b"tdl": tdl}
        self.enterContext(mock.patch.object(vu, "decode_packed_xml", side_effect=lambda data: nodes[bytes(data)]))
        self.enterContext(mock.patch.object(vu, "bw_path_matches", side_effect=lambda node, path: node.path == path))
        self.client_check = self.enterContext(mock.patch.object(shadows_build, "check_client"))

    def check(self, signature="current", extra=()):
        if signature == "current":
            signature = core._core_config_signature(self.tmp, self.config)
        sig = f" [core-sig:{signature}]" if signature else ""
        with zipfile.ZipFile(Path(self.tmp) / core.CORE_WOTMOD, "w", zipfile.ZIP_STORED) as zf:
            zf.writestr("meta.xml", f"<root><id>{core.CORE_META_ID}</id><description>core{sig}</description></root>")
            zf.writestr("res/engine_config.xml", b"engine")
            zf.writestr("res/system/data/texture_detail_levels.xml", b"tdl")
            for member in (*core.SHADER_MEMBERS["dynamic_shadows"], *extra):
                zf.writestr(f"res/{member}", b"shader")
        return vu._check_unified_core(self.tmp, self.config, {}, self.tmp)

    def test_current_signature_passes(self):
        ok, detail = self.check()
        self.assertTrue(ok, detail)

    def test_patch_day_core_without_client_shaders_passes(self):
        """A changed client pauses the shaders: a core built without them is current, an old one is not."""
        self.client_check.side_effect = ValueError("Expected client")
        ok, detail = self.check()
        self.assertFalse(ok)
        self.assertIn("don't use", detail)
        signature = core._core_config_signature(self.tmp, self.config)
        with zipfile.ZipFile(Path(self.tmp) / core.CORE_WOTMOD, "w", zipfile.ZIP_STORED) as zf:
            zf.writestr("meta.xml", f"<root><id>{core.CORE_META_ID}</id><description>core [core-sig:{signature}]"
                                    "</description></root>")
            zf.writestr("res/engine_config.xml", b"engine")
            zf.writestr("res/system/data/texture_detail_levels.xml", b"tdl")
        ok, detail = vu._check_unified_core(self.tmp, self.config, {}, self.tmp)
        self.assertTrue(ok, detail)
        self.assertTrue(self.config["shadows"]["dynamic_shadows"], "the saved setting must stay on")

    def test_stale_signature_asks_for_a_rebuild(self):
        ok, detail = self.check("0123456789abcdef")
        self.assertFalse(ok)
        self.assertIn("out of date", detail)
        self.assertIn("Apply to rebuild", detail)

    def test_missing_signature_asks_for_a_rebuild(self):
        ok, detail = self.check(None)
        self.assertFalse(ok)
        self.assertIn("no build signature", detail)

    def test_obsolete_ambient_occlusion_shaders_fail_even_with_a_current_signature(self):
        ok, detail = self.check(extra=("shaders/ssao/ao.10.dx11.fxo", "shaders/ssao/ao.11.dx11.fxo"))
        self.assertFalse(ok)
        self.assertIn("shaders/ssao/ao.10.dx11.fxo", detail)

    def test_wet_tank_presets_match_the_water_effects_switch(self):
        members = [member for names in vu.WET_PRESETS.values() for member in names]
        self.assertIn("wet tank presets that are switched off", self.check(extra=members)[1])
        self.config["shadows"]["water_effects"] = True
        effects = "scripts/item_defs/vehicles/common/trackSlip_effects.xml"
        ok, detail = self.check(extra=(effects, *members[1:]))
        self.assertFalse(ok)
        self.assertIn(f"Missing entries in {core.CORE_WOTMOD}: ['res/{members[0]}']", detail)
        ok, detail = self.check(extra=(effects, *members))
        self.assertTrue(ok, detail)

    def test_feature_membership_is_exact_for_enabled_and_disabled_features(self):
        ok, detail = self.check(extra=core.SCENERY_SHADOW_MEMBERS)  # soft scenery shadows are off
        self.assertFalse(ok)
        self.assertIn("asm.10", detail)
        self.config["shadows"]["soft_scenery_shadows"] = True  # now on, but missing from the pack
        ok, detail = self.check()
        self.assertFalse(ok)
        self.assertIn("Missing entries", detail)


if __name__ == "__main__":
    unittest.main()
