"""The agent's frame tool: names, screen check, shader templates and output. Never starts RenderDoc."""
import ctypes
import io
import json
import re
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from frame_inspector import engine, frame, shaders  # noqa: E402

SHADER = """
struct Light { float4 color; float3 direction; float power; };
cbuffer Globals : register(b0) { row_major float4x4 g_matrix; float g_unused; float g_strength; Light g_lights[2]; };
Texture2D<float4> g_color : register(t0);
SamplerState g_sampler : register(s0);
float4 main(float4 position : SV_Position, float2 uv : TEXCOORD0) : SV_Target0
{ return mul(g_color.Sample(g_sampler, uv), g_matrix) * g_strength + g_lights[1].color; }
"""


def compiled(source=SHADER, profile=b"ps_5_0") -> bytes:
    """The shader, with its names kept, from the compiler Windows ships."""
    out, errors, data = ctypes.c_void_p(), ctypes.c_void_p(), source.encode()
    result = ctypes.WinDLL("d3dcompiler_47.dll").D3DCompile(
        data, ctypes.c_size_t(len(data)), None, None, None, b"main", profile, 0, 0, ctypes.byref(out), ctypes.byref(errors))
    if result:
        raise AssertionError("test shader does not compile")
    table = ctypes.cast(ctypes.cast(out, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    pointer = ctypes.WINFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p)(table[3])(out)
    size = ctypes.WINFUNCTYPE(ctypes.c_size_t, ctypes.c_void_p)(table[4])(out)
    code = ctypes.string_at(pointer, size)
    ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])(out)
    return code


class ShaderTests(unittest.TestCase):
    def test_template_compiles_and_keeps_names_and_places(self):
        text = shaders.listing(compiled())
        template = shaders.template(text, "ps")
        self.assertEqual(shaders.compile_errors(template, "ps_5_0"), "")
        self.assertIn("float g_strength : packoffset(c4.y);", template)
        self.assertRegex(template, r"g_unused : packoffset\(c4\);  // not used here")
        self.assertIn("Texture2D<float4> g_color : register(t0);", template)
        self.assertIn("SamplerState g_sampler : register(s0);", template)
        self.assertIn("g_unused", shaders.unused(text))
        self.assertNotIn("g_strength", shaders.unused(text))

    def test_listing_keeps_exact_numbers_and_finds_unread_textures(self):
        text = shaders.listing(compiled("""
            Texture2D<float4> a : register(t0); Texture2D<float4> b : register(t3); float w, h;
            float4 main(float4 p : SV_Position) : SV_Target { return a.Load(int3(p.xy, 0)) * min(p.x, 8.5e-6) + 0.25; }"""))
        number, = re.findall(r"min .*l\(([^)]+)\)", text)
        self.assertAlmostEqual(float(number), 8.5e-6, places=12)
        self.assertIn("0.250000", text)
        self.assertEqual(shaders.unread(text), set())
        self.assertEqual(shaders.unread(text.replace("dcl_temps", "dcl_resource_texture2d (float,float,float,float) t3\ndcl_temps")), {3})

    def test_sampler_uses_join_textures_with_their_bias_lod_or_gradients(self):
        text = shaders.listing(compiled("""
            Texture2D<float4> albedo : register(t0); Texture2D<float4> mask : register(t1); Texture2D<float> depth : register(t2);
            SamplerState aniso : register(s0); SamplerComparisonState shadow : register(s2);
            float4 main(float4 p : SV_Position, float2 uv : TEXCOORD0) : SV_Target {
              return albedo.Sample(aniso, uv) + mask.SampleBias(aniso, uv, 2.0) + albedo.SampleGrad(aniso, uv, ddx(uv) * 2, ddy(uv))
                + mask.SampleLevel(aniso, uv * 3, 0) + depth.SampleCmp(shadow, uv, p.z); }"""))
        uses = shaders.sampler_uses(text)
        self.assertEqual({(u["texture"], u["op"]) for u in uses[0]},
                         {(0, "sample"), (1, "sample_b"), (0, "sample_d"), (1, "sample_l")})
        self.assertIn({"texture": 1, "op": "sample_b", "extra": "l(2.000000)"}, uses[0])
        self.assertEqual([u["op"] for u in uses[2]], ["sample_c"])
        rows = frame._samples(text, 0)
        self.assertIn("t0 albedo", rows)
        self.assertIn("t1 mask (sample_b l(2.000000))", rows)
        self.assertEqual(frame._samples(text, 5), "nothing: bound, but the code never samples through it")

    def test_compile_errors_are_reported(self):
        self.assertIn("nothere", shaders.compile_errors("float4 main() : SV_Target { return nothere; }", "ps_5_0"))

    def test_names_list_every_file_and_tell_stock_from_mod(self):
        stock, changed = compiled(), compiled(SHADER.replace("* g_strength", "* 2"))
        inner = io.BytesIO()
        with zipfile.ZipFile(inner, "w") as z:
            z.writestr("effect", b"head" + stock)
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp)
            (game / "res/packages").mkdir(parents=True)
            (game / "mods/2.0").mkdir(parents=True)
            with zipfile.ZipFile(game / shaders.STOCK, "w") as z:
                z.writestr("shaders/a/one.fxo", inner.getvalue())
                z.writestr("shaders/b/two.fxo", b"xx" + changed[:8] + stock)
            with zipfile.ZipFile(game / "mods/2.0/my.wotmod", "w") as z:
                z.writestr("res/shaders/a/one.fxo", changed)
            names = shaders.game_files(game)
            self.assertEqual(names[stock[4:20].hex()], {"stock": ["a/one.fxo#0", "b/two.fxo#0"], "mod": []})
            self.assertEqual(names[changed[4:20].hex()], {"stock": [], "mod": ["my.wotmod: a/one.fxo#0"]})
            self.assertEqual(shaders.stock_shader(game, "a/one.fxo#0"), stock)


class CaptureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder / "wot_frame10.rdc"

    def capture(self, screen: Image.Image) -> frame.Capture:
        """A frame file that holds only the picture of the real screen."""
        picture = io.BytesIO()
        screen.convert("RGB").save(picture, "JPEG", quality=90)
        jpeg = picture.getvalue()
        self.path.write_bytes(b"RDOC".ljust(32, b"\0") + struct.pack("<HHI", *screen.size, len(jpeg)) + jpeg)
        with mock.patch.object(frame, "frames_folder", return_value=self.folder):
            return frame.Capture("frame10")

    def test_screen_check_marks_only_the_wrong_part(self):
        real = Image.linear_gradient("L").resize((640, 360)).convert("RGB")
        replay = real.resize((1280, 720))
        cap = self.capture(real)
        replay.save(cap.files / "replay.png")
        self.assertEqual(cap._check_screen(cap.files / "replay.png")["areas"], [])
        ImageDraw.Draw(replay).rectangle((0, 0, 319, 159), fill=(255, 0, 0))
        replay.save(cap.files / "replay.png")
        bad = cap._check_screen(cap.files / "replay.png")
        (x, y, width, height), = bad["areas"]
        self.assertEqual((x, y), (0, 0))
        self.assertTrue(320 <= width <= 360 and 160 <= height <= 200, bad["areas"])
        cap._index = json.loads(json.dumps({"mismatch": bad}))
        self.assertIn("does NOT match", cap.warning()["warning"])
        self.assertIn("around this pixel", cap.warning(10, 10)["warning"])
        self.assertEqual(cap.warning(1000, 600), {})
        self.assertTrue((cap.files / "screen_mismatch.png").is_file())

    def test_shader_names_say_shared_and_changed(self):
        cap = self.capture(Image.new("RGB", (64, 64)))
        cap._index = {"shaders": {
            "aa": {"stock": ["long/name.10.dx11.fxo#3", "a/b.10.dx11.fxo#1"], "mod": []},
            "bb": {"stock": [], "mod": ["my.wotmod: a/b.10.dx11.fxo#2"]},
            "cc": {"stock": ["a/b.10.dx11.fxo#4"], "mod": ["my.wotmod: a/b.10.dx11.fxo#4"]},
            "0123456789": {"stock": [], "mod": []}}}
        self.assertEqual([cap.shader_name(k) for k in (*cap.index["shaders"], None)],
                         ["a/b.10#1 (shared by 2 effects)", "a/b.10#2 [changed by mod]", "a/b.10#4", "unnamed 01234567", "none"])

    def test_samplers_group_one_object_across_shaders_and_cache_the_replay(self):
        cap = self.capture(Image.new("RGB", (64, 64)))
        folder = cap.files / "shaders"
        folder.mkdir()
        (folder / "aa.dxbc").write_bytes(compiled())
        (folder / "bb.dxbc").write_bytes(compiled())
        cap._index = {"stamp": [7], "shaders": {"aa": {"stock": ["tank.10.dx11.fxo#1"], "mod": []},
                                                "bb": {"stock": ["house.10.dx11.fxo#2"], "mod": []}},
                      "events": [{"event": 1, "kind": "draw", "ps": "aa"}, {"event": 2, "kind": "draw", "ps": "bb"},
                                 {"event": 3, "kind": "draw", "ps": "bb"}]}
        aniso = {"filter": "Anisotropic", "max_anisotropy": 8.0}
        facts = {"objects": {"95": aniso, "12": {"filter": "Linear", "max_anisotropy": 0.0}},
                 "uses": [[1, "ps", 0, 95, "g_sampler"], [2, "ps", 0, 95, "g_sampler"], [3, "ps", 0, 95, "g_sampler"],
                          [3, "ps", 1, 12, "other"]]}
        args = SimpleNamespace(frame="frame10", anisotropic=True, limit=5)
        with mock.patch.object(frame, "Capture", return_value=cap), mock.patch.object(cap, "warning", return_value={}), \
                mock.patch.object(cap, "ask", return_value=facts) as ask:
            first = frame.cmd_samplers(args)
            second = frame.cmd_samplers(args)
        self.assertEqual(ask.call_count, 1)
        self.assertEqual(first, second)
        row, = first["samplers"]
        self.assertEqual((row["object"], row["draws"], row["shaders"]), (95, 3, 2))
        self.assertEqual([(u["shader"], u["slot"], u["draws"], u["samples"]) for u in row["users"]],
                         [("house.10#2", "s0", 2, ["t0 g_color"]), ("tank.10#1", "s0", 1, ["t0 g_color"])])

    def test_unknown_frame_is_explained(self):
        with mock.patch.object(frame, "frames_folder", return_value=self.folder):
            with self.assertRaisesRegex(frame.Problem, "0 frames match"):
                frame.Capture("nope")

    def test_missing_renderdoc_points_to_the_app(self):
        cap = self.capture(Image.new("RGB", (64, 64)))
        with mock.patch.object(engine, "ready", return_value=False), self.assertRaisesRegex(frame.Problem, "Settings > Advanced"):
            cap.ask("index")


class OutputTests(unittest.TestCase):
    def test_output_is_json_on_few_lines(self):
        value = {"a": [1, 2], "empty": [], "rows": [{"event": i, "text": "x" * 60} for i in range(5)]}
        text = frame.show(value)
        self.assertEqual(json.loads(text), {"a": [1, 2], "rows": value["rows"]})
        self.assertLess(len(text.splitlines()), 12)

    def test_errors_are_one_json_line(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch.object(frame, "cmd_list", side_effect=frame.Problem("why")):
            self.assertEqual(frame.main(["list"]), 1)
        self.assertEqual(json.loads(out.getvalue()), {"error": "why"})

    def test_only_long_blur_chains_are_folded(self):
        def row(number, blur):
            return {"pass": number, "events": str(number), "draws": 1, "into": [f"#{number}"], "gpu_ms": 0.1, "_resize": blur}
        rows = frame._fold_blurs([row(i, blur) for i, blur in enumerate([False, True, True, False, True, True, True])])
        self.assertEqual([r["pass"] for r in rows], [0, 1, 2, 3, "4-6"])
        self.assertEqual((rows[-1]["draws"], rows[-1]["into"], rows[-1]["gpu_ms"]), (3, ["#6"], 0.3))
        self.assertFalse(any("_resize" in r for r in rows))

    def test_rounding_and_padding_are_not_changes(self):
        for a, b, same in ((1.0, 1.000001, True), ([1.0, 2e-17], [1.0, 2e-9], True), (8.5e-6, 2.5e-5, False), (64, 127, False),
                           (float("inf"), float("inf"), True), ([1.0], [1.0, 2.0], False)):
            self.assertEqual(frame._same_value(a, b), same, (a, b))

    def test_camera_values_are_recognised(self):
        for name in ("g_viewProjMat", "g_textureMat1", "g_csmInvTextureMat[2]", "g_cameraPosLS", "g_time"):
            self.assertTrue(frame.FOLLOWS_CAMERA.search(name), name)
        for name in ("g_materialUsage", "g_packedParams0", "g_penumbraParams", "g_kernelSize"):
            self.assertFalse(frame.FOLLOWS_CAMERA.search(name), name)

    def test_changed_picture_is_measured(self):
        with tempfile.TemporaryDirectory() as tmp:
            one, two, out = (Path(tmp) / name for name in ("a.png", "b.png", "d.png"))
            picture = Image.new("RGB", (100, 100))
            picture.save(one)
            ImageDraw.Draw(picture).rectangle((10, 20, 19, 29), fill=(40, 0, 0))
            picture.save(two)
            numbers = SimpleNamespace(**frame._compare_pictures(one, two, out))
        self.assertEqual((numbers.changed_percent, numbers.biggest_change, numbers.area), (1.0, 40, [10, 20, 10, 10]))


if __name__ == "__main__":
    unittest.main()
