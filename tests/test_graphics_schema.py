"""Single-source-of-truth tests for graphics_settings.json across Python, JS, and Rust."""

import json
import runpy
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from unified.core import schema as py_schema
from tests._rust_host import RustHostServer

REPO_ROOT = Path(__file__).resolve().parents[1]
GENERATOR = runpy.run_path(str(REPO_ROOT / "scripts/dev/graphics_schema.py"))


class GraphicsSchemaTests(unittest.TestCase):
    def test_python_and_json_schema_match(self):
        raw = json.loads((REPO_ROOT / "schema" / "graphics_settings.json").read_text(encoding="utf-8"))
        self.assertEqual(raw, py_schema.GRAPHICS_SCHEMA)
        self.assertNotIn("atlas_scale", py_schema.NATIVE_FEATURE_KEYS)
        self.assertEqual(
            set(py_schema.NATIVE_FEATURE_KEYS),
            {"screen_space_reflections", "ssr_surface_reflections", "ssr_water_reflections", "ssr_water_shader", "exe_shadow_patch", "extend_shadow_detail", "universal_atlas", "sharp_scenery_shadows", "sniper_shadow_focus", "own_tank_sss", "fast_taa", "foliage_cull", "cpu_opt"},
        )
        self.assertNotIn("terrain_visuals", py_schema.CLIENT_SPECIFIC_KEYS)
        self.assertIn("dynamic_shadows", py_schema.CLIENT_SPECIFIC_KEYS)

    def test_js_graphics_schema_matches_json(self):
        js_path = REPO_ROOT / "unified" / "gui_static" / "js" / "graphics_schema.js"
        node = shutil.which("node") or str(REPO_ROOT / "tools" / "node" / "node.exe")
        out = subprocess.check_output(
            [
                node,
                "--input-type=module",
                "-e",
                f"import {{ DEFAULT_GRAPHICS_SCHEMA, programOptionKeys, graphicsOptionKeys }} from {json.dumps(js_path.as_uri())}; "
                "console.log(JSON.stringify({schema: DEFAULT_GRAPHICS_SCHEMA, prog: programOptionKeys(), gfx: graphicsOptionKeys()}));",
            ],
            text=True,
        )
        js_data = json.loads(out)
        self.assertEqual(js_data["schema"], py_schema.GRAPHICS_SCHEMA)
        self.assertEqual(js_data["prog"], list(py_schema.NATIVE_FEATURE_KEYS))

    def test_rust_bootstrap_and_schema_endpoint_match_json(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg_path.write_text(json.dumps({"schema_version": 1, "game_dir": tmp, "tanks": []}), encoding="utf-8")
            with RustHostServer(cfg_path, data_dir=tmp) as host:
                st1, boot, _ = host.request("GET", "/api/bootstrap")
                self.assertEqual(st1, 200)
                self.assertEqual(boot["graphics_schema"], py_schema.GRAPHICS_SCHEMA)
                st2, schema_res, _ = host.request("GET", "/api/schema")
                self.assertEqual(st2, 200)
                self.assertEqual(schema_res["graphics"], py_schema.GRAPHICS_SCHEMA)
                self.assertEqual(schema_res["config_and_textures"]["schema_version"], py_schema.CURRENT_SCHEMA_VERSION)


class GeneratedCopiesTests(unittest.TestCase):
    """scripts/dev/graphics_schema.py writes every other copy of a setting's name, default and limits."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("SCHEMA", "JS", "HTML", "README", "DOC"):
            path = self.root / GENERATOR[name]
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO_ROOT / GENERATOR[name], path)

    def edit(self, key, **changes):
        path = self.root / GENERATOR["SCHEMA"]
        schema = json.loads(path.read_text(encoding="utf-8"))
        next(o for o in schema["options"] if o["key"] == key).update(changes)
        path.write_text(json.dumps(schema), encoding="utf-8")

    def test_checked_in_copies_match_the_schema(self):
        self.assertEqual(list(GENERATOR["render"]()), [], "run: python scripts/dev/graphics_schema.py")

    def test_one_label_edit_reaches_every_copy(self):
        self.edit("fast_taa", label="TAA <V7> & \\1")
        changed = GENERATOR["render"](self.root)
        self.assertEqual(set(changed), {GENERATOR[n] for n in ("JS", "HTML", "README", "DOC")})
        self.assertIn("<strong>TAA &lt;V7&gt; &amp; \\1</strong>", changed[GENERATOR["HTML"]])
        self.assertIn("<!--opt:fast_taa-->**TAA <V7> & \\1**", changed[GENERATOR["README"]])
        for text in changed.values():
            self.assertNotIn("<strong>TAA V7</strong>", text)

    def test_limits_and_default_reach_the_slider(self):
        self.edit("taa_sharpness", default=2, allowed_values=list(range(1, 13)))
        page = GENERATOR["render"](self.root)[GENERATOR["HTML"]]
        self.assertIn('id="shTaaSharpness" min="1" max="12" step="1" value="2"', page)
        self.assertIn('for="shTaaSharpness">2</output>', page)

    def test_what_it_cannot_write_is_an_error(self):
        self.edit("atlas_scale", allowed_values=[2, 3, 4, 5])
        with self.assertRaisesRegex(SystemExit, "edit the choices by hand"):
            GENERATOR["render"](self.root)
        self.edit("atlas_scale", allowed_values=[2, 3, 4])
        self.edit("fast_taa", dom_id="shGone")
        with self.assertRaisesRegex(SystemExit, "expected one place, found 0"):
            GENERATOR["render"](self.root)
