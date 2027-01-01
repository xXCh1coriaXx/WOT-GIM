"""Native settings from config.json to the game: every layer reads the same examples (tests/shared)."""

import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from shadows import profile_apply as spg
from shadows import track_mud_tiles
from shadows.proxy_config import ProxySettings, load_ini, save_ini
from tests._rust_host import RustHostServer, write_version_xml
from unified import verify_unified as vu
from unified.core import deployer
from unified.core.config import normalize_shadows
from unified.core.schema import GRAPHICS_SCHEMA, shadow_int

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = json.loads((ROOT / "tests/shared/native_settings.json").read_text(encoding="utf-8"))
OPTION = next(o for o in GRAPHICS_SCHEMA["options"] if o["key"] == "taa_sharpness")
ATLAS = next(o for o in GRAPHICS_SCHEMA["options"] if o["key"] == "atlas_scale")
LIVE_VERSION = vu.SHADOW_CLIENT_VERSION
# The proxy options every status example shares, as the INI Apply writes for them.
ON = {"universal_atlas": True, "atlas_scale": 3, "fast_taa": True, "screen_space_reflections": False,
      "sniper_shadow_focus": True, "cpu_opt": False, "diagnostic_logs": True}
ON_INI = "Enabled=1\nAtlasScale=3\nFastTAA=1\nSniperShadowFocus=1\nTAASharpness=3\nLogLevel=1\n"


def ini_bytes(case):
    if "whole" in case:
        return case["whole"].encode()
    return ("[ShadowProxy]\n" + case["text"] + ON_INI).encode(case.get("encoding", "utf-8"))


class NativeSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def game(self, version=""):
        game = self.tmp / "game"
        (game / "win64").mkdir(parents=True, exist_ok=True)
        (game / "win64/WorldOfTanks.exe").write_bytes(b"exe")
        # Status compares the installed DLL with the app's own when that is built.
        dll = spg.DIST_PROXY_DLL
        (game / "win64/d3d11.dll").write_bytes(dll.read_bytes() if dll.is_file() else b"dll")
        dll = spg.DIST_CPU_OPT_DLL
        (game / "win64/version.dll").write_bytes(dll.read_bytes() if dll.is_file() else b"dll")
        with (game / spg.TRACK_MUD_REL_PATH).open("wb") as tiles:  # status reads only the header and the size
            tiles.write(track_mud_tiles.file_header())
            tiles.truncate(track_mud_tiles.FILE_BYTES)
        write_version_xml(game, version)
        return game

    def python_check(self, game, shadows, version=LIVE_VERSION):
        for cache in (vu._NATIVE_EXE_CACHE, vu._NATIVE_INI_CACHE, vu._NATIVE_PROXY_CACHE, vu._NATIVE_CPU_OPT_CACHE):
            cache.clear()
        exe = SimpleNamespace(state="CASTER_ONLY", dynamic_dist=70.0, tree_dist=50.0, fixed_split_weights=False,
                              caster_bias_scale=0.2, caster_fixed_cancel=0.0001, extended_shadow_detail=False,
                              target_shadow_focus=False)
        with (mock.patch.object(spg, "inspect_exe_binary", return_value=exe),
              mock.patch.object(spg, "proxy_artifact_status", return_value=(True, True)),
              mock.patch.object(spg, "cpu_opt_artifact_status", return_value=(True, True))):
            return vu._native_shadow_facts(str(game), normalize_shadows(shadows), client_version=version)[0]

    def test_examples_cover_the_schema_limits(self):
        want = {c["shadows"].get("taa_sharpness") for c in EXAMPLES["saved"]}
        low, high = OPTION["allowed_values"][0], OPTION["allowed_values"][-1]
        self.assertLessEqual({low, high, low - 1, high + 1, OPTION["default"]}, want)
        self.assertEqual({c["want"] for c in EXAMPLES["saved"] if not c["shadows"]}, {OPTION["default"]})
        self.assertEqual(ProxySettings().taa_sharpness, OPTION["default"])
        low, high = ATLAS["allowed_values"][0], ATLAS["allowed_values"][-1]
        self.assertLessEqual({low, high, low - 1, high + 1, ATLAS["default"]},
                             {c["shadows"].get("atlas_scale") for c in EXAMPLES["saved_atlas"]})

    def test_python_reads_saved_values_and_apply_writes_them(self):
        ini = self.tmp / "eu_shadow_proxy.ini"
        cases = [("taa_sharpness", "TAASharpness", c) for c in EXAMPLES["saved"]]
        cases += [("atlas_scale", "AtlasScale", c) for c in EXAMPLES["saved_atlas"]]
        for key, ini_key, case in cases:
            with self.subTest(case["name"], key=key):
                self.assertEqual(shadow_int(normalize_shadows(case["shadows"]), key), case["want"])
                with (mock.patch.object(spg, "apply_profile", return_value=[]) as apply,
                      mock.patch.object(deployer, "detect_client_paths",
                                        return_value={"valid": True, "mods_dir": str(self.tmp)})):
                    shadows = {k: v for k, v in ON.items() if k != key} | case["shadows"]
                    deployer.apply_native_profile(str(self.tmp), {"shadows": shadows}, str(self.tmp))
                save_ini(ini, apply.call_args.args[2])
                self.assertIn(f"{ini_key}={case['want']}\n", ini.read_text(encoding="utf-8"))
                self.assertEqual(getattr(load_ini(ini), key), case["want"])

    def test_python_repairs_saved_switches(self):
        for case in EXAMPLES["saved_switches"]:
            with self.subTest(case["name"]):
                self.assertLessEqual(case["want"].items(), normalize_shadows(case["shadows"]).items())

    def test_python_reads_the_cpu_optimizer_ini_as_it_does(self):
        ini = self.tmp / "wot_cpu_opt.ini"
        self.assertEqual(vu._cpu_opt_ini(ini), (False, 1, False))
        for case in EXAMPLES["cpu_ini"]:
            with self.subTest(case["name"]):
                ini.write_bytes(case["text"].encode())
                enabled, level, pipeline_hash = vu._cpu_opt_ini(ini)
                self.assertEqual((enabled, level > 0, pipeline_hash),
                                 (case["enabled"], case["logs"], case.get("pipeline_hash", False)))

    def test_apply_keeps_and_updates_an_ini_in_any_windows_encoding(self):
        ini = self.tmp / "eu_shadow_proxy.ini"
        for encoding in ("utf-8", "utf-8-sig", "utf-16", "cp1252"):
            with self.subTest(encoding):
                ini.write_bytes("[ShadowProxy]\n; caf\u00e9\nAtlasScale=2\nTAAJitter=16\n".encode(encoding))
                if encoding != "utf-8-sig":  # the mark hides the section, for the game too
                    self.assertEqual(load_ini(ini).atlas_scale, 2)
                save_ini(ini, ProxySettings(atlas_scale=4, tree_shadow_distance=20.0))
                text = ini.read_text(encoding="utf-8")
                self.assertTrue(text.startswith("[ShadowProxy]\n; caf\u00e9\nAtlasScale=4\nTAAJitter=16\n"), text)
                self.assertEqual((load_ini(ini).atlas_scale, load_ini(ini).tree_shadow_distance), (4, 20.0))

    def test_no_repair_turns_a_switch_on(self):
        switches = [o["key"] for o in GRAPHICS_SCHEMA["options"] if o["type"] == "bool"]
        for value in (0, 1, None, "", "true", [], {}):
            with self.subTest(value=value):
                shadows = normalize_shadows(dict.fromkeys(switches, value))
                self.assertEqual([key for key in switches if shadows[key] is not False], [])

    def test_apply_stops_on_an_ini_it_cannot_decode(self):
        ini = self.tmp / "eu_shadow_proxy.ini"
        for encoding in ("utf-16-le", "utf-16-be"):
            with self.subTest(encoding):
                ini.write_bytes(("\ufeff" * (encoding == "utf-16-be") + "[ShadowProxy]\nTAAJitter=16\n").encode(encoding))
                before = ini.read_bytes()
                with self.assertRaisesRegex(ValueError, "Save it as UTF-8"):
                    save_ini(ini, ProxySettings())
                self.assertEqual(ini.read_bytes(), before)

    def test_a_bad_saved_value_is_repaired_but_never_accepted(self):
        config = self.tmp / "config.json"
        bad = {"taa_sharpness": 11, "atlas_scale": "abc", "fast_taa": "true", "diagnostic_logs": 0}
        repaired = {"taa_sharpness": 10, "atlas_scale": 3, "fast_taa": False, "diagnostic_logs": False}
        config.write_text(json.dumps({"schema_version": 1, "game_dir": str(self.tmp), "tanks": [], "shadows": bad}),
                          encoding="utf-8")
        with RustHostServer(config, data_dir=self.tmp) as host:
            def save(patch):
                got = host.request("GET", "/api/config", auth=True)[1]
                self.assertLessEqual(repaired.items(), got["config"]["shadows"].items())
                body = {"base_revision": got["revision"], "base": got["config"], "patch": patch}
                return host.request("PATCH", "/api/config", body=body, auth=True)[0]

            for key, value in bad.items():
                with self.subTest(key):
                    self.assertEqual(save({"shadows": {key: value}}), 400)
            self.assertEqual(json.loads(config.read_text(encoding="utf-8"))["shadows"], bad)  # nothing written yet
            self.assertEqual(save({"e_cores_only": False}), 200)
        saved = json.loads(config.read_text(encoding="utf-8"))["shadows"]
        self.assertLessEqual(repaired.items(), saved.items())

    def test_python_reads_the_ini_as_the_proxy_does(self):
        ini = self.tmp / "eu_shadow_proxy.ini"
        for case in EXAMPLES["ini"]:
            with self.subTest(case["name"]):
                ini.write_text(case["lines"], encoding="utf-8")
                self.assertEqual(load_ini(ini).taa_sharpness, case["runs"])

    def test_the_ui_reads_saved_values_with_and_without_a_host_schema(self):
        js = (ROOT / "unified/gui_static/js/graphics_schema.js").as_uri()
        node = shutil.which("node") or str(ROOT / "tools/node/node.exe")
        code = (f"import {{ getGraphicsSchema, shadowInt }} from {json.dumps(js)};"
                "const [schema, keys] = JSON.parse(process.argv[1]);"
                "const read = (state, key, v) =>"
                " shadowInt(getGraphicsSchema(state).options.find((o) => o.key === key), v[key]);"
                "console.log(JSON.stringify([null, {}, { graphicsSchema: null }, { graphicsSchema: { options: [] } },"
                " { graphicsSchema: schema }].map((s) => Object.entries(keys).map(([key, saved]) =>"
                " saved.map((v) => read(s, key, v))))));")
        keys = {"taa_sharpness": EXAMPLES["saved"], "atlas_scale": EXAMPLES["saved_atlas"]}
        out = subprocess.check_output([node, "--input-type=module", "-e", code, "--", json.dumps(
            [GRAPHICS_SCHEMA, {key: [c["shadows"] for c in cases] for key, cases in keys.items()}])], text=True)
        for got in json.loads(out):
            self.assertEqual(got, [[c["want"] for c in cases] for cases in keys.values()])

    def test_the_atlas_buttons_show_and_keep_the_value_in_use(self):
        js = (ROOT / "unified/gui_static/js").as_uri()
        node = shutil.which("node") or str(ROOT / "tools/node/node.exe")
        code = ("const radios = [2, 3, 4].map((v) => ({ value: String(v), checked: false }));"
                "globalThis.document = { getElementById: (id) => (id.startsWith('native') ? {} : null),"
                " querySelectorAll: (q) => (q.includes('atlasScale') ? radios : []),"
                " querySelector: () => radios.find((r) => r.checked) };"
                f"const {{ state }} = await import('{js}/state.js');"
                f"const {{ renderShadows, collectShadowsConfig }} = await import('{js}/shadows.js');"
                "console.log(JSON.stringify(JSON.parse(process.argv[1]).map((shadows) => {"
                " state.draft = { shadows }; renderShadows();"
                " return [radios.filter((r) => r.checked).map((r) => Number(r.value)), collectShadowsConfig().atlas_scale];"
                "})));")
        cases = EXAMPLES["saved_atlas"]
        out = subprocess.check_output([node, "--input-type=module", "-e", code, "--",
                                       json.dumps([c["shadows"] for c in cases])], text=True)
        self.assertEqual(json.loads(out), [[[c["want"]], c["want"]] for c in cases])

    def test_status_and_verification_agree_on_the_same_game_folder(self):
        game, config = self.game(), self.tmp / "config.json"
        ini = game / "win64/eu_shadow_proxy.ini"

        def lines(case):
            return case["lines"] + ("" if case["lines"].startswith("TAA") else ON_INI.replace("TAASharpness=3\n", ""))

        # Every INI against the value it runs with and one it does not; every saved value against its own INI.
        cases = [(c["name"], {**ON, "taa_sharpness": want}, lines(c).encode(), want == c["runs"] and "[Shadow" in c["lines"])
                 for c in EXAMPLES["ini"] for want in (c["runs"], (c["runs"] + 1) % 11)]
        cases += [(c["name"], {**ON, **c["shadows"]}, f"[ShadowProxy]\nTAASharpness={ini_value}\n{ON_INI}".encode(), ini_value == c["want"])
                  for c in EXAMPLES["saved"] for ini_value in (c["want"], (c["want"] + 1) % 11)]
        no_atlas = {k: v for k, v in ON.items() if k != "atlas_scale"}
        cases += [(c["name"], {**no_atlas, **c["shadows"]}, f"[ShadowProxy]\nAtlasScale={ini_value}\n{ON_INI}".encode(),
                   ini_value == c["want"]) for c in EXAMPLES["saved_atlas"] for ini_value in (2, 3, 4)]
        cases += [(c["name"], {**ON, **c["shadows"]}, ini_bytes(c), c["matches"]) for c in EXAMPLES["folders"]]
        # A repaired switch against an INI with the repaired value.
        cases += [(c["name"], {**ON, "fast_taa": False, **c["shadows"]},
                   f"[ShadowProxy]\nFastTAA={int(c['want'].get('fast_taa', False))}\n"
                   f"LogLevel={int(c['want'].get('diagnostic_logs', True))}\n{ON_INI}".encode(), True)
                  for c in EXAMPLES["saved_switches"] if c["want"].keys() <= {"fast_taa", "diagnostic_logs"}]

        def write(shadows):
            config.write_text(json.dumps({"schema_version": 1, "game_dir": str(game), "tanks": [], "shadows": shadows}),
                              encoding="utf-8")

        write(ON)
        with RustHostServer(config, data_dir=self.tmp, game_dir=game) as host:
            for name, shadows, content, matches in cases:
                with self.subTest(name, saved=shadows):
                    write(shadows)
                    ini.write_bytes(content)
                    with closing(HTTPConnection("127.0.0.1", host.port, timeout=30)) as conn:
                        conn.request("GET", "/api/status?diagnostics=0", headers={"X-Session-Token": host.token})
                        rust = json.loads(conn.getresponse().read())["native_shadow"]
                    python = self.python_check(game, shadows)
                    self.assertEqual(rust["proxy_matches"], matches, "Rust status")
                    self.assertEqual(python["proxy_matches"], matches, "Python verification")
                    # The stand-in EXE is a mismatch for the host; the Python check mocks its inspection.
                    self.assertNotIn("Client v", rust["blocked_reason"])
                    self.assertEqual(python["blocked_reason"], "")

    def test_status_and_verification_agree_on_the_cpu_optimizer(self):
        game, config = self.game(), self.tmp / "config.json"
        ini = game / "win64/wot_cpu_opt.ini"
        (game / "win64/eu_shadow_proxy.ini").write_text("[ShadowProxy]\n" + ON_INI, encoding="utf-8")
        config.write_text("{}", encoding="utf-8")
        with RustHostServer(config, data_dir=self.tmp, game_dir=game) as host:
            for logs, pipeline_hash in itertools.product((True, False), (False, True)):
                shadows = {**ON, "cpu_opt": True, "diagnostic_logs": logs, "pipeline_hash_opt": pipeline_hash}
                config.write_text(json.dumps({"schema_version": 1, "game_dir": str(game), "tanks": [],
                                              "shadows": shadows}), encoding="utf-8")
                for case in EXAMPLES["cpu_ini"]:
                    with self.subTest(case["name"], logs=logs, pipeline_hash=pipeline_hash):
                        ini.write_bytes(case["text"].encode())
                        rust = host.request("GET", "/api/status?diagnostics=0", auth=True)[1]["native_shadow"]
                        matches = (case["enabled"] and case["logs"] == logs
                                   and case.get("pipeline_hash", False) == pipeline_hash)
                        self.assertEqual(rust["cpu_opt_matches"], matches, "Rust status")
                        self.assertEqual(self.python_check(game, shadows)["cpu_opt_matches"], matches, "Python verification")

    def test_an_unsupported_client_blocks_both(self):
        game, config = self.game("v.9.9.9.9 #1"), self.tmp / "config.json"
        shadows = {**ON, "taa_sharpness": 10}
        (game / "win64/eu_shadow_proxy.ini").write_text("[ShadowProxy]\nTAASharpness=10\n" + ON_INI, encoding="utf-8")
        config.write_text(json.dumps({"schema_version": 1, "game_dir": str(game), "tanks": [], "shadows": shadows}),
                          encoding="utf-8")
        with RustHostServer(config, data_dir=self.tmp, game_dir=game) as host:
            _, status, _ = host.request("GET", "/api/status?diagnostics=0", auth=True)
        python = self.python_check(game, shadows, "9.9.9.9")
        for native in (status["native_shadow"], python):
            self.assertFalse(native["version_match"])
            self.assertTrue(native["blocked_reason"])
        self.assertEqual(status["shadow_features"]["fast_taa"]["state"], "paused")

    @unittest.skipUnless(spg.DIST_PROXY_DLL.is_file(), "needs a built proxy")
    def test_the_built_proxy_runs_with_the_expected_values(self):
        cases = [(c["name"], c["lines"].encode(), {"TAASharpness": c["runs"]}) for c in EXAMPLES["ini"]]
        cases += [(c["name"], ini_bytes(c), c["runs"]) for c in EXAMPLES["folders"]]
        folders = [self.tmp / str(index) for index in range(len(cases))]
        for folder, (_, content, _) in zip(folders, cases):
            folder.mkdir()
            shutil.copy2(spg.DIST_PROXY_DLL, folder / "d3d11.dll")
            (folder / "eu_shadow_proxy.ini").write_bytes(content)
        # D3D11CoreCreateDevice's wrapper reads the INI first; the null arguments then make the call fail.
        code = ("import ctypes, sys\n"
                "for folder in sys.argv[1:]:\n"
                "    ctypes.WinDLL(folder + r'\\d3d11.dll').D3D11CreateDevice(None, 0, None, 0, None, 0, 0, None, None, None)\n")
        subprocess.run([sys.executable, "-c", code, *map(str, folders)],
                       check=True, env={**os.environ, "EU_SHADOW_PROXY_TEST": "1"}, timeout=60)
        for folder, (name, _, runs) in zip(folders, cases):
            with self.subTest(name):
                log = folder / "eu_shadow_proxy.log"
                self.assertEqual(log.is_file(), runs.get("logs", True))
                text = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
                for key, value in runs.items():
                    if key != "logs":
                        self.assertEqual(int(re.search(rf"[ ,]{key}=(\d+)", text)[1]), value, key)


if __name__ == "__main__":
    unittest.main()
