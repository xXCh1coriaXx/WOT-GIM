import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "unified"))
import unified_core as core  # noqa: E402
import verify_unified as vu  # noqa: E402
import shadow_patcher_gui as spg  # noqa: E402
from wot_common import VRAM_PROFILES  # noqa: E402


def exe(**kw):
    base = dict(state="STOCK", details="", dynamic_dist=70.0, tree_dist=12.0, caster_bias_scale=1.0,
                caster_fixed_cancel=0.0, godrays_patched=False, asm_patched=False,
                extended_shadow_detail=False, target_shadow_focus=False)
    base.update(kw)
    return SimpleNamespace(**base)


def ini(**kw):
    base = dict(enabled=False, atlas_scale=3, max_frame_latency=1, p_cores_only=False,
                volumetric_godrays=False, asm_static_shadows=False)
    base.update(kw)
    return SimpleNamespace(**base)


def cfg(**kw):
    return core.normalize_shadows(kw)


class NativeFixture(unittest.TestCase):
    """Temp client with dummy EXE/DLL/INI; the spg inspection functions are mocked."""

    def setUp(self):
        for cache in (vu._NATIVE_EXE_CACHE, vu._NATIVE_INI_CACHE, vu._NATIVE_PROXY_CACHE):
            cache.clear()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.game = Path(tmp.name)
        (self.game / "win64").mkdir()
        (self.game / "win64" / "WorldOfTanks.exe").write_bytes(b"exe")
        self.dll = self.game / "win64" / "d3d11.dll"
        self.ini_path = self.game / "win64" / "eu_shadow_proxy.ini"

    def inspect(self, shadows, exe_info=None, ini_cfg=None, proxy=None):
        """Run the facts collector. proxy: None (no DLL) or (current, recognized)."""
        for cache in (vu._NATIVE_EXE_CACHE, vu._NATIVE_INI_CACHE, vu._NATIVE_PROXY_CACHE):
            cache.clear()
        for path in (self.dll, self.ini_path):
            path.unlink(missing_ok=True)
        if proxy is not None:
            self.dll.write_bytes(b"dll")
        if ini_cfg is not None:
            self.ini_path.write_text("[ShadowProxy]\n", encoding="utf-8")
        with (
            mock.patch.object(spg, "inspect_exe_binary", return_value=exe_info or exe()),
            mock.patch.object(spg, "load_ini", return_value=ini_cfg),
            mock.patch.object(spg, "proxy_artifact_status", return_value=proxy or (False, False)),
        ):
            return vu._native_shadow_facts(str(self.game), shadows, client_version=vu.SHADOW_CLIENT_VERSION)

    def features(self, shadows, vram="enthusiast", synced=True, **inspect_kw):
        native, facts = self.inspect(shadows, **inspect_kw)
        return vu._shadow_feature_states(shadows, vram, synced, native, facts), native


class VfsFeatureTests(NativeFixture):
    def test_each_vfs_state(self):
        on, _ = self.features(cfg(cpu_io_tuning=True), synced=True)
        self.assertEqual(on["cpu_io_tuning"]["state"], "applied")
        self.assertEqual(on["dynamic_shadows"]["state"], "applied")
        pending, _ = self.features(cfg(cpu_io_tuning=True), synced=False)
        self.assertEqual(pending["cpu_io_tuning"]["state"], "pending")
        self.assertEqual(pending["cpu_io_tuning"]["detail"], "Save & Apply to deploy")
        off, _ = self.features(cfg(water_effects=False), synced=True)
        self.assertEqual(off["water_effects"]["state"], "off")
        removal, _ = self.features(cfg(water_effects=False), synced=False)
        self.assertEqual(removal["water_effects"]["state"], "pending")
        self.assertEqual(removal["water_effects"]["detail"], "Removal pending until the next apply")

    def test_frame_pacing_inactive_with_stock_vram_profile(self):
        stock, _ = self.features(cfg(frame_pacing=True), vram="stock")
        self.assertEqual(stock["frame_pacing"]["state"], "inactive")
        self.assertEqual(stock["frame_pacing"]["detail"], "Needs a VRAM streaming profile")
        active, _ = self.features(cfg(frame_pacing=True), vram="enthusiast")
        self.assertEqual(active["frame_pacing"]["state"], "applied")

    def test_key_set_and_order(self):
        feats, _ = self.features(cfg())
        self.assertEqual(list(feats), [
            "dynamic_shadows", "water_effects", "terrain_visuals", "cpu_io_tuning", "frame_pacing",
            "exe_shadow_patch", "extend_shadow_detail", "volumetric_godrays", "asm_static_shadows",
            "universal_atlas", "p_cores_only", "max_frame_latency"])


class NativeFeatureTests(NativeFixture):
    def test_applied_pending_removal_off(self):
        patched = exe(state="SHADOWS_ONLY", dynamic_dist=300.0, tree_dist=50.0)
        applied, _ = self.features(cfg(exe_shadow_patch=True), exe_info=patched)
        self.assertEqual(applied["exe_shadow_patch"]["state"], "applied")
        pending, _ = self.features(cfg(exe_shadow_patch=True))
        self.assertEqual(pending["exe_shadow_patch"]["state"], "pending")
        removal, _ = self.features(cfg(exe_shadow_patch=False), exe_info=patched)
        self.assertEqual(removal["exe_shadow_patch"]["state"], "pending")
        self.assertEqual(removal["exe_shadow_patch"]["detail"], "Removal pending until the next apply")
        off, _ = self.features(cfg())
        self.assertEqual(off["exe_shadow_patch"]["state"], "off")

    def test_blocked_reports_reason_only_when_enabled(self):
        feats, native = self.features(cfg(extend_shadow_detail=True))
        self.assertEqual(native["blocked_reason"], "Extended detailed shadows require Extended Shadow Distances")
        self.assertEqual(feats["extend_shadow_detail"]["state"], "blocked")
        self.assertEqual(feats["extend_shadow_detail"]["detail"], native["blocked_reason"])
        self.assertEqual(feats["volumetric_godrays"]["state"], "off")

    def test_godrays_need_ini_flag_when_proxy_installed(self):
        patched = exe(state="VISUALS_ONLY", godrays_patched=True)
        exe_only, _ = self.features(cfg(volumetric_godrays=True), exe_info=patched)
        self.assertEqual(exe_only["volumetric_godrays"]["state"], "applied")
        stale_ini, _ = self.features(cfg(volumetric_godrays=True), exe_info=patched,
                                     ini_cfg=ini(volumetric_godrays=False), proxy=(True, True))
        self.assertEqual(stale_ini["volumetric_godrays"]["state"], "pending")
        good_ini, _ = self.features(cfg(volumetric_godrays=True), exe_info=patched,
                                    ini_cfg=ini(volumetric_godrays=True), proxy=(True, True))
        self.assertEqual(good_ini["volumetric_godrays"]["state"], "applied")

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

    def test_shadow_profile_stock_is_off_unless_effect_remains(self):
        clean, native = self.features(cfg(profile="stock", exe_shadow_patch=True, p_cores_only=True, universal_atlas=True))
        self.assertFalse(native["any_enabled"])
        for key in ("exe_shadow_patch", "universal_atlas", "p_cores_only", "extend_shadow_detail"):
            self.assertEqual(clean[key]["state"], "off", key)
        self.assertEqual(clean["max_frame_latency"]["state"], "inactive")
        patched = exe(state="SHADOWS_ONLY", dynamic_dist=300.0)
        leftover, _ = self.features(cfg(profile="stock", exe_shadow_patch=True), exe_info=patched)
        self.assertEqual(leftover["exe_shadow_patch"]["state"], "pending")
        self.assertEqual(leftover["exe_shadow_patch"]["detail"], "Removal pending until the next apply")

    def test_inspection_failure_reports_pending_instead_of_raising(self):
        with (
            mock.patch.object(spg, "inspect_exe_binary", side_effect=OSError("locked")),
            mock.patch.object(spg, "load_ini", return_value=None),
            mock.patch.object(spg, "proxy_artifact_status", return_value=(False, False)),
        ):
            native, facts = vu._native_shadow_facts(
                str(self.game), cfg(exe_shadow_patch=True), client_version=vu.SHADOW_CLIENT_VERSION)
        feats = vu._shadow_feature_states(cfg(exe_shadow_patch=True), "enthusiast", True, native, facts)
        self.assertEqual(feats["exe_shadow_patch"], {"state": "pending", "detail": "Could not inspect client"})


class PCoresAndLatencyTests(NativeFixture):
    def test_p_cores_only_states(self):
        shadows = cfg(p_cores_only=True)
        ok, _ = self.features(shadows, ini_cfg=ini(p_cores_only=True), proxy=(True, True))
        self.assertEqual(ok["p_cores_only"]["state"], "applied")
        missing, _ = self.features(shadows)
        self.assertEqual(missing["p_cores_only"]["state"], "pending")
        removal, _ = self.features(cfg(), ini_cfg=ini(p_cores_only=True), proxy=(True, True))
        self.assertEqual(removal["p_cores_only"]["state"], "pending")

    def test_old_config_with_cpu_io_tuning_migrates_to_p_cores_only(self):
        shadows = core.normalize_shadows({"cpu_io_tuning": True})
        self.assertTrue(shadows["p_cores_only"])
        native, _ = self.inspect(shadows)
        self.assertTrue(native["any_enabled"])
        self.assertFalse(native["proxy_matches"])  # no proxy installed yet -> needs apply
        self.assertTrue(native["needs_apply"])
        explicit = core.normalize_shadows({"cpu_io_tuning": True, "p_cores_only": False})
        self.assertFalse(explicit["p_cores_only"])

    def test_max_frame_latency_states(self):
        inactive, _ = self.features(cfg(max_frame_latency=2))
        self.assertEqual(inactive["max_frame_latency"]["state"], "inactive")
        self.assertIn("D3D11 proxy", inactive["max_frame_latency"]["detail"])
        shadows = cfg(p_cores_only=True, max_frame_latency=2)
        applied, _ = self.features(shadows, ini_cfg=ini(p_cores_only=True, max_frame_latency=2), proxy=(True, True))
        self.assertEqual(applied["max_frame_latency"]["state"], "applied")
        pending, _ = self.features(shadows, ini_cfg=ini(p_cores_only=True, max_frame_latency=1), proxy=(True, True))
        self.assertEqual(pending["max_frame_latency"]["state"], "pending")


class ProxyStateTests(NativeFixture):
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


class CoreFramePacingVerificationTests(unittest.TestCase):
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
                return vu._check_unified_core(tmp, config, {})

    def base(self, **shadows):
        return {"profile": "enthusiast", "shadows": {
            "dynamic_shadows": False, "water_effects": False, "terrain_visuals": False, **shadows}}

    PAST = "Missing content or vehicles directory"  # first failure after the streaming checks

    def test_pacing_expects_auto_precache_and_loadrate_60(self):
        config = self.base(frame_pacing=True)
        self.assertEqual(self.check(config, "AUTO", 60), (False, f"{self.PAST} in texture_detail_levels.xml"))
        ok, detail = self.check(config, "OFF", 60)
        self.assertFalse(ok)
        self.assertIn("StreamedTexturePrecache/Mode='OFF', expected 'AUTO'", detail)
        self.assertEqual(self.check(config, "AUTO", VRAM_PROFILES["enthusiast"]["loadrate"] + 1)[1],
                         "streaming loadrate != 60")

    def test_no_pacing_expects_off_precache_and_vram_loadrate(self):
        lr = VRAM_PROFILES["enthusiast"]["loadrate"]
        config = self.base(frame_pacing=False)
        self.assertEqual(self.check(config, "OFF", lr)[1], f"{self.PAST} in texture_detail_levels.xml")
        self.assertIn("expected 'OFF'", self.check(config, "AUTO", lr)[1])

    def test_pacing_with_stock_vram_profile_is_inert(self):
        config = self.base(frame_pacing=True)
        config["profile"] = "stock"
        ok, detail = self.check(config, "OFF", 0)
        self.assertEqual(detail, f"{self.PAST} in texture_detail_levels.xml")


if __name__ == "__main__":
    unittest.main()
