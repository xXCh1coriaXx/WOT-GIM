"""Single-source-of-truth tests for graphics_settings.json across Python, JS, and Rust."""

import json
import shutil
import subprocess
import unittest
from pathlib import Path

from unified.core import schema as py_schema
from tests._rust_host import RustHostServer

REPO_ROOT = Path(__file__).resolve().parents[1]


class GraphicsSchemaTests(unittest.TestCase):
    def test_python_and_json_schema_match(self):
        raw = json.loads((REPO_ROOT / "schema" / "graphics_settings.json").read_text(encoding="utf-8"))
        self.assertEqual(raw, py_schema.GRAPHICS_SCHEMA)
        self.assertNotIn("atlas_scale", py_schema.NATIVE_FEATURE_KEYS)
        self.assertEqual(
            set(py_schema.NATIVE_FEATURE_KEYS),
            {"exe_shadow_patch", "extend_shadow_detail", "universal_atlas", "sharp_scenery_shadows", "sniper_shadow_focus", "own_tank_sss", "fast_taa", "foliage_cull", "ssr_v2", "ssr_v3", "cpu_opt"},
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
