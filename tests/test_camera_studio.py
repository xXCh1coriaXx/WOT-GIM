"""Camera studio panel inside a simulated replay. The fake GUI is as strict as the game's about names and kinds."""
import enum
import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for part in ("", "unified", "textures/scripts", "shadows", "tests"):
    sys.path.insert(0, str(ROOT / part))

import replay_lab  # noqa: E402,F401
from garage_sync.py27_pyc import check_py27_source_syntax  # noqa: E402
from test_replay_lab import _install_fake_wot_modules  # noqa: E402

STUDIO = ROOT / "unified/replay_lab/studio"
LEFT_BUTTON, CTRL = 256, 29


def _strict_gui(cursor):
    kinds = {name: enum.Enum(name, values) for name, values in {
        "eHAnchor": "LEFT CENTER RIGHT", "eVAnchor": "TOP CENTER BOTTOM", "eMaterialFX": "ADD BLEND",
        "ePositionMode": "LEGACY PIXEL CLIP", "eSizeMode": "LEGACY PIXEL CLIP"}.items()}
    roots = []

    class Simple:
        ALLOWED = {"horizontalAnchor": kinds["eHAnchor"], "verticalAnchor": kinds["eVAnchor"],
                   "materialFX": kinds["eMaterialFX"], "horizontalPositionMode": kinds["ePositionMode"],
                   "verticalPositionMode": kinds["ePositionMode"], "widthMode": kinds["eSizeMode"],
                   "heightMode": kinds["eSizeMode"], "position": 3, "size": 2, "colour": 4, "visible": bool}

        def __init__(self, texture):
            assert isinstance(texture, str)
            self.__dict__.update(width=0.1, height=0.1)

        def __setattr__(self, name, value):
            kind = self.ALLOWED[name]
            if isinstance(kind, int):
                assert isinstance(value, tuple) and len(value) == kind and all(isinstance(v, float) for v in value), (name, value)
            else:
                assert isinstance(value, kind), (name, value)
            self.__dict__[name] = value

    class Text(Simple):
        ALLOWED = {**Simple.ALLOWED, "text": str, "font": str}

        def __init__(self, text):
            super().__init__(text)
            self.text = text

    for name, kind in kinds.items():
        setattr(Simple, name, kind)
    gui = types.ModuleType("GUI")
    gui.Simple, gui.Text, gui.roots = Simple, Text, roots
    gui.addRoot, gui.delRoot = roots.append, roots.remove
    gui.screenResolution = lambda: (2560, 1440)
    gui.mcursor = lambda: SimpleNamespace(position=cursor)
    return gui


class StudioTests(unittest.TestCase):
    def setUp(self):
        self.env = env = _install_fake_wot_modules()
        self.addCleanup(env["cleanup"])
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.log = Path(folder.name) / "studio_test.log"
        patcher = mock.patch.dict("os.environ", WOT_GIM_REPLAY_LAB_DIR=folder.name)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.cursor, self.down, self.calls = [0.0, 0.0], set(), []
        self.gui = _strict_gui(self.cursor)
        keys = env["keys"]
        for number, name in enumerate(("F4", "F5", "F6", "F7"), 62):
            setattr(keys, "KEY_" + name, number)
        keys.KEY_LEFTMOUSE = LEFT_BUTTON
        bw = env["bw"]
        bw.isKeyDown = lambda key: key in self.down

        def record(name, *replies):
            return lambda *args: (self.calls.append((name, *args)), *replies)[-1]
        bw.PyCustomizationHelper = lambda *args: SimpleNamespace(**{
            name: record(name) for name in ("setDOFenabled", "setDOFparams", "setMotionBlurAmount", "setMotionBlurEnabled")})
        settings = SimpleNamespace(getVignetteSettings=lambda: (1.0, 2.0, 3.0, 0.25), setVignetteSettings=record("vignette"))
        bw.WGRenderSettings = lambda: settings
        bw.getColorSaturation, bw.setColorSaturation = (lambda: 0.8), record("saturation")
        sys.modules["Math"].Vector4 = lambda *args: tuple(args[0]) if len(args) == 1 else args
        self.forced = 0

        def force(flags):
            self.forced = flags
            self.calls.append(("cursor", flags))
        env["player"].setForcedGuiControlMode = force
        env["player"].isForcedGuiControlMode = lambda: bool(self.forced & 1)
        sys.modules["gui"].GUI_CTRL_MODE_FLAG = SimpleNamespace(CURSOR_DETACHED=0, CURSOR_ATTACHED=1, CURSOR_VISIBLE=2)

        self.replay = env["ctrl"]
        self.replay._BattleReplay__playbackSpeedModifiers = (0.0, 0.25, 1.0, 2.0)
        self.replay._BattleReplay__playbackSpeedIdx = 2
        self.replay._BattleReplay__replayCtrl = SimpleNamespace(playbackSpeed=1.0)
        self.replay.resetPlaybackSpeedIdx = lambda: self.replay.setPlaybackSpeedIdx(2)
        self.game_keys = []
        type(self.replay).handleKeyEvent = lambda _self, *args: bool(self.game_keys.append(args))

        spec = importlib.util.spec_from_file_location("gui.mods.wotgim_studio", STUDIO / "__init__.py",
                                                      submodule_search_locations=[str(STUDIO)])
        self.studio = importlib.util.module_from_spec(spec)
        mods = types.ModuleType("gui.mods")
        mods.wotgim_studio = self.studio
        modules = {"GUI": self.gui, "gui.mods": mods, "gui.mods.wotgim_studio": self.studio}
        for name in ("gui.mods.wotgim_studio.panel", "gui.mods.wotgim_studio.effects", "replay_lab.mod_wotgim_replay_cam"):
            sys.modules.pop(name, None)
            self.addCleanup(sys.modules.pop, name, None)
        patcher = mock.patch.dict(sys.modules, modules)
        patcher.start()
        self.addCleanup(patcher.stop)
        spec.loader.exec_module(self.studio)
        self.mod = importlib.import_module("replay_lab.mod_wotgim_replay_cam")
        self.mod.init()
        self.addCleanup(self.mod.fini)
        env["aih"].ctrlModeName = "video"

    def press(self, name, repeat=False):
        return self.replay.handleKeyEvent(True, getattr(self.env["keys"], "KEY_" + name), 0, repeat, None)

    def point(self, x, y):
        self.cursor[:] = x / 2560 * 2 - 1, 1 - y / 1440 * 2

    def tick(self):
        self.studio._tick()

    def click(self, text):
        page = self.studio._page
        self.click_at(page.panel, page.buttons[text].box)

    def click_at(self, panel, box):
        self.point(panel.x + box.x + box.width / 2, panel.y + box.y + box.height / 2)
        self.tick()
        self.down.add(LEFT_BUTTON)
        self.tick()
        self.down.discard(LEFT_BUTTON)
        self.tick()

    def open(self):
        patcher = mock.patch.object(self.mod, "_schedule_cb", lambda *_: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.env["video_cam"]._update()
        self.down.add(CTRL)
        self.tick()
        self.click_at(self.studio._launcher.panel, self.studio._launcher.panel.controls[0].box)
        self.assertTrue(self.studio.is_open(), self.log.read_text() if self.log.exists() else "")

    def test_opens_in_front_of_the_game_and_closes_cleanly(self):
        self.open()
        self.assertTrue(self.gui.roots)
        for piece in self.gui.roots:
            self.assertLess(piece.position[2], 0.1)
            self.assertTrue(-1 <= piece.position[0] <= 1 and -1 <= piece.position[1] <= 1)
        self.press("F4")
        self.assertFalse(self.studio.is_open())
        self.assertEqual(len(self.gui.roots), 2)  # the small button stays
        self.studio.sleep()
        self.assertEqual(self.gui.roots, [])
        self.assertEqual(self.calls[-1], ("cursor", 0))
        self.assertIn("closed", self.log.read_text())

    def test_every_button_works_and_everything_is_put_back(self):
        self.open()
        for text in list(self.studio._page.buttons):
            if text != "Pause":
                self.click(text)
                self.assertTrue(self.studio._page.buttons[text].on, text)
        self.assertNotIn("failed", self.log.read_text())
        self.assertFalse(self.env["state"]["hud_visible"])
        self.assertEqual(self.replay._BattleReplay__replayCtrl.playbackSpeed, 0.15)
        self.click("Pause")
        self.assertEqual(self.replay.speed_idxs[-1], 0)
        self.assertFalse(self.studio._page.buttons["Speed 0.15x"].on)
        self.calls.clear()
        self.press("F4")
        self.assertTrue(self.env["state"]["hud_visible"])
        self.assertEqual(self.replay.speed_idxs[-1], 2)
        for expected in (("setDOFenabled", False), ("setMotionBlurAmount", 0.12), ("setMotionBlurEnabled", False),
                         ("vignette", (1.0, 2.0, 3.0, 0.25)), ("saturation", 0.8)):
            self.assertIn(expected, self.calls)

    def test_one_failing_effect_does_not_stop_the_others(self):
        self.open()
        self.env["bw"].PyCustomizationHelper = mock.Mock(side_effect=RuntimeError("not in a replay"))
        self.click("Blurred background")
        self.assertIn("failed", self.studio._page.status.piece.text)
        self.assertIn("not in a replay", self.log.read_text())
        self.click("Vignette")
        self.assertIn(("vignette", (0.0, 0.0, 0.0, 0.5)), self.calls)

    def test_slider_follows_the_cursor_until_release(self):
        self.open()
        page = self.studio._page
        box = page.slider.box
        start = page.panel.x + box.x + 6, page.panel.y + box.y + 20
        self.point(*start)
        self.tick()
        self.down.add(LEFT_BUTTON)
        self.tick()
        self.assertAlmostEqual(page.focus, 2.0)
        self.point(2000, 1400)  # outside, still held
        self.tick()
        self.assertAlmostEqual(page.focus, 100.0)
        self.down.discard(LEFT_BUTTON)
        self.tick()
        self.point(*start)
        self.tick()
        self.assertAlmostEqual(page.focus, 100.0)

    def test_title_drags_the_window_but_not_off_the_screen(self):
        self.open()
        page = self.studio._page
        before = [piece.position for piece in self.gui.roots[2:]]
        self.point(page.panel.x + 100, page.panel.y + 20)
        self.tick()
        self.down.add(LEFT_BUTTON)
        self.tick()
        self.point(page.panel.x + 100 + 300, page.panel.y + 20 + 50)
        self.tick()
        self.assertEqual((round(page.panel.x), round(page.panel.y)), (360, 240))
        for old, new in zip(before, [piece.position for piece in self.gui.roots[2:]]):
            self.assertAlmostEqual(new[0] - old[0], 300 / 2560 * 2)
            self.assertAlmostEqual(old[1] - new[1], 50 / 1440 * 2)
        self.point(2559, 1439)
        self.tick()
        self.assertEqual((page.panel.x + page.WIDTH, page.panel.y + page.HEIGHT), (2560, 1440))
        self.down.discard(LEFT_BUTTON)
        self.press("F4")
        self.press("F4")
        self.assertEqual(self.studio._page.panel.x, 2560 - page.WIDTH)  # it opens where it was

    def test_mouse_only_with_ctrl(self):
        self.open()
        launcher = self.studio._launcher.panel
        self.assertTrue(launcher.visible)
        self.down.discard(CTRL)
        self.tick()
        self.assertEqual(self.calls[-1], ("cursor", 0))
        self.assertFalse(launcher.visible)
        self.click("Vignette")
        self.assertFalse(self.studio._page.buttons["Vignette"].on)
        self.down.add(CTRL)
        self.click("Vignette")
        self.assertTrue(self.studio._page.buttons["Vignette"].on)

    def test_the_games_own_ctrl_cursor_is_left_alone(self):
        self.open()
        self.down.discard(CTRL)
        self.tick()
        self.calls.clear()
        self.forced = 3  # the game did it first
        self.down.add(CTRL)
        self.tick()
        self.forced = 0
        self.down.discard(CTRL)
        self.tick()
        self.assertEqual(self.calls, [])

    def test_a_crash_while_running_stops_it_once(self):
        self.open()
        self.gui.mcursor = mock.Mock(side_effect=RuntimeError("no cursor"))
        self.tick()
        self.assertEqual(self.gui.roots, [])
        for _ in range(3):
            self.env["video_cam"]._update()
        self.assertEqual(self.gui.mcursor.call_count, 1)
        self.assertEqual(self.log.read_text().count("no cursor"), 1)

    def test_our_keys_stay_away_from_the_game(self):
        self.open()
        for name in ("F5", "F6", "F7"):
            self.assertTrue(self.press(name))
            self.assertIn(name + " works", self.studio._page.status.piece.text)
        self.assertEqual(self.game_keys, [])
        self.press("W")
        self.assertEqual(len(self.game_keys), 1)

    def test_nothing_happens_in_a_live_battle(self):
        self.env["state"]["playing"] = False
        self.assertFalse(self.press("F4"))
        self.assertFalse(self.studio.is_open())
        self.assertEqual(len(self.game_keys), 1)

    def test_leaving_the_free_camera_closes_the_panel(self):
        self.open()
        self.env["aih"].ctrlModeName = "arcade"
        self.tick()
        self.assertFalse(self.studio.is_open())
        self.assertEqual(self.gui.roots, [])

    def test_failed_opening_leaves_nothing_behind(self):
        with mock.patch.object(self.gui, "Text", side_effect=RuntimeError("no font")), \
             mock.patch.object(self.mod, "_schedule_cb", lambda *_: None):
            self.press("F4")
        self.assertFalse(self.studio.is_open())
        self.assertEqual(self.gui.roots, [])
        self.assertIn("no font", self.log.read_text())
        self.assertIn("could not open", self.env["state"]["toasts"][-1])


class PackagingTests(unittest.TestCase):
    def test_scripts_run_on_the_games_python(self):
        import unified_core
        self.assertEqual(sorted(unified_core.STUDIO_SCRIPTS), sorted(path.name for path in STUDIO.glob("*.py")))
        for path in STUDIO.glob("*.py"):
            check_py27_source_syntax(path.read_text(encoding="utf-8"))

    def test_white_texture_is_a_whole_dds(self):
        data = (STUDIO / "white.dds").read_bytes()
        self.assertEqual((data[:4], len(data)), (b"DDS ", 128 + 4 * 4 * 4))


if __name__ == "__main__":
    unittest.main()
