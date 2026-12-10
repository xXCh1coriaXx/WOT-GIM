"""Camera studio panel inside a simulated replay. The fake GUI is as strict as the game's about names and kinds."""
import base64
import enum
import importlib.util
import io
import json
import math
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
import wot_common  # noqa: E402
from PIL import Image  # noqa: E402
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
                   "heightMode": kinds["eSizeMode"], "position": 3, "size": 2, "visible": bool, "textureName": str}

        def __init__(self, texture):
            assert isinstance(texture, str)
            if type(self) is Simple:
                self.textureName = texture

        def __setattr__(self, name, value):
            kind = self.ALLOWED[name]
            if isinstance(kind, int):
                assert isinstance(value, tuple) and len(value) == kind and all(isinstance(v, float) for v in value), (name, value)
            else:
                assert isinstance(value, kind), (name, value)
            self.__dict__[name] = value

    class Text(Simple):
        ALLOWED = {**Simple.ALLOWED, "text": str, "font": str, "colour": 4}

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
        self.log = Path(folder.name) / "studio.log"
        patcher = mock.patch.dict("os.environ", WOT_GIM_REPLAY_LAB_DIR=folder.name)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.cursor, self.down, self.calls = [0.0, 0.0], set(), []
        self.gui = _strict_gui(self.cursor)
        keys = env["keys"]
        keys.KEY_F4, keys.KEY_F5, keys.KEY_F6, keys.KEY_F7, keys.KEY_LEFTMOUSE = 62, 63, 64, 65, LEFT_BUTTON
        bw = env["bw"]
        bw.isKeyDown = lambda key: key in self.down

        def record(name, *replies):
            return lambda *args: (self.calls.append((name, *args)), *replies)[-1]
        bw.PyCustomizationHelper = lambda *args: SimpleNamespace(**{
            name: record(name) for name in ("setDOFenabled", "setDOFparams", "setMotionBlurAmount", "setMotionBlurEnabled")})
        settings = SimpleNamespace(getVignetteSettings=lambda: (1.0, 2.0, 3.0, 0.25), setVignetteSettings=record("vignette"))
        bw.WGRenderSettings = lambda: settings
        for name in ("Brightness", "Contrast", "Saturation"):
            setattr(bw, "getColor" + name, lambda: 0.8)
            setattr(bw, "setColor" + name, record(name))
        self.ahead = 15.0
        ray = SimpleNamespace(normalise=lambda: None, scale=lambda _: SimpleNamespace(__radd__=None))

        class Point:
            length = property(lambda _point: self.ahead)
            __add__ = __sub__ = lambda point, _other: point
        cameras = types.ModuleType("AvatarInputHandler.cameras")
        cameras.getWorldRayAndPoint = lambda _x, _y: (ray, Point())
        projectiles = types.ModuleType("ProjectileMover")
        projectiles.collideDynamicAndStatic = lambda *_: None if self.ahead is None else (Point(), None)
        sys.modules["AvatarInputHandler"].cameras = cameras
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
        self.replay._BattleReplay__replayCtrl = SimpleNamespace(playbackSpeed=1.0, getTimeMark=lambda mark: 600.0)
        sys.modules["BattleReplay"].REPLAY_TIME_MARK_REPLAY_FINISHED = 1

        def set_speed(index):
            self.replay.speed_idxs.append(index)
            self.replay._BattleReplay__playbackSpeedIdx = index
            self.replay._BattleReplay__replayCtrl.playbackSpeed = (0.0, 0.25, 1.0, 2.0)[index]
        self.replay.setPlaybackSpeedIdx = set_speed
        self.replay.resetPlaybackSpeedIdx = lambda: set_speed(2)
        self.game_keys = []
        type(self.replay).handleKeyEvent = lambda _self, *args: bool(self.game_keys.append(args))

        spec = importlib.util.spec_from_file_location("gui.mods.wotgim_studio", STUDIO / "__init__.py",
                                                      submodule_search_locations=[str(STUDIO)])
        self.studio = importlib.util.module_from_spec(spec)
        mods = types.ModuleType("gui.mods")
        mods.wotgim_studio = self.studio
        modules = {"GUI": self.gui, "AvatarInputHandler.cameras": cameras, "ProjectileMover": projectiles, "gui.mods": mods, "gui.mods.wotgim_studio": self.studio}
        for name in ("gui.mods.wotgim_studio.panel", "gui.mods.wotgim_studio.effects", "gui.mods.wotgim_studio.motion",
                     "gui.mods.wotgim_studio.film", "gui.mods.wotgim_studio.path", "replay_lab.mod_wotgim_replay_cam"):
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
        self.now = 500.0
        self.studio._clock = lambda: self.now
        patcher = mock.patch.object(self.mod, "_schedule_cb", lambda *_: None)  # the tests run every frame themselves
        patcher.start()
        self.addCleanup(patcher.stop)

    def press(self, name, repeat=False):
        return self.replay.handleKeyEvent(True, getattr(self.env["keys"], "KEY_" + name), 0, repeat, None)

    def point(self, x, y):
        self.cursor[:] = x / 2560 * 2 - 1, 1 - y / 1440 * 2

    def tick(self, seconds=0.02):
        self.now += seconds
        self.studio._studio.tick()

    @property
    def window(self):
        return self.studio._studio.window

    def control(self, text, panel=None):
        """A button by its text, or a slider by its name."""
        panel = panel or self.window
        for control in panel.controls:
            labels = [part for part in panel.parts if hasattr(part, "text") and control.holds(part.x, part.y)]
            if any(label.text == text for label in labels) and type(control).__name__ != "Title":
                return control
        self.fail(f"no {text!r}")

    def hold(self, control, across=0.5, panel=None):
        panel = panel or self.window
        inset = 5 if type(control).__name__ == "Slider" else 0
        self.point(panel.x + control.x + inset + across * (control.width - 2 * inset), panel.y + control.y + control.height / 2)
        self.tick()
        self.down.add(LEFT_BUTTON)
        self.tick()

    def click(self, text, across=0.5, panel=None):
        self.hold(self.control(text, panel), across, panel)
        self.down.discard(LEFT_BUTTON)
        self.tick()

    def open(self, tab="Camera"):
        self.env["video_cam"]._update()
        self.down.add(CTRL)
        self.tick()
        self.click("Studio", panel=self.studio._studio.launcher)
        self.assertIsNotNone(self.window, self.problems())
        self.click(tab)
        self.assertEqual(self.problems(), "")

    def problems(self):
        return self.log.read_text() if self.log.exists() else ""

    def textures(self):
        return {piece.textureName for piece in self.gui.roots if hasattr(piece, "textureName")}

    # --- window ---

    def test_opens_in_front_of_the_game_and_closes_cleanly(self):
        for tab in ("Camera", "Time", "Look"):
            with self.subTest(tab):
                self.open(tab)
                for piece in self.gui.roots:
                    self.assertLess(piece.position[2], 0.1)
                    self.assertTrue(-1 <= piece.position[0] <= 1 and -1 <= piece.position[1] <= 1)
                self.assertLessEqual(self.window.y + self.window.height, 1440)
                self.press("F4")
                self.assertIsNone(self.window)
                self.assertEqual(len(self.gui.roots), 2)  # the small button stays
        self.studio.sleep()
        self.assertEqual(self.gui.roots, [])
        self.assertEqual(self.calls[-1], ("cursor", 0))
        self.assertEqual(self.problems(), "")

    def test_every_colour_has_a_texture(self):
        from replay_lab import studio_art
        seen = set()
        for tab in ("Camera", "Time", "Look"):
            self.open(tab)
            if tab == "Look":
                self.click("Grid")
                self.click("2.39:1")
            for control in list(self.window.controls):
                for hover in (True, False):
                    control.paint(hover)
                    seen |= self.textures()
            self.press("F4")
        self.assertEqual({name.split("/")[-1][:-4] for name in seen}, set(studio_art.COLOURS))

    def test_title_drags_the_window_but_not_off_the_screen(self):
        self.open()
        title = next(control for control in self.window.controls if type(control).__name__ == "Title")
        self.hold(title, 0.3)
        x, y = self.window.x, self.window.y
        self.cursor[0] += 300 / 2560 * 2
        self.cursor[1] -= 50 / 1440 * 2
        self.tick()
        self.assertEqual((round(self.window.x - x), round(self.window.y - y)), (300, 50))
        self.point(2559, 1439)
        self.tick()
        self.assertEqual((self.window.x + self.window.width, self.window.y + self.window.height), (2560, 1440))
        self.down.discard(LEFT_BUTTON)
        self.press("F4")
        self.press("F4")
        self.assertEqual(self.window.x + self.window.width, 2560)  # it opens where it was
        self.assertIn('"x"', (self.log.parent / "studio.json").read_text())

    def test_mouse_only_with_ctrl(self):
        self.open("Look")
        launcher = self.studio._studio.launcher
        self.assertTrue(launcher.visible)
        self.down.discard(CTRL)
        self.tick()
        self.assertEqual(self.calls[-1], ("cursor", 0))
        self.assertFalse(launcher.visible)
        self.click("Grid")
        self.assertFalse(self.studio._studio.look["grid"])
        self.down.add(CTRL)
        self.tick()
        self.click("Grid")
        self.assertTrue(self.studio._studio.look["grid"])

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

    def test_works_without_the_free_camera(self):
        self.env["aih"].ctrlModeName = "arcade"
        self.down.add(CTRL)
        self.assertFalse(self.press("LCONTROL"))  # the game still gets its Ctrl
        self.click("Studio", panel=self.studio._studio.launcher)
        names = {part.text for part in self.window.parts if hasattr(part, "text")}
        self.assertTrue({"Time", "Look", "Free cam", "Speed"} <= names)
        self.assertFalse({"Camera", "Mouse speed"} & names)
        self.click("Look")
        self.click("Dark edges", 1.0)
        self.assertIn(("vignette", (0.0, 0.0, 0.0, 1.0)), self.calls)
        self.click("Free cam")
        self.assertEqual(self.env["aih"].ctrlModeName, "video")
        self.tick()
        self.click("Camera")
        self.control("Mouse speed")
        self.click("Leave")
        self.tick()
        self.assertNotEqual(self.env["aih"].ctrlModeName, "video")
        self.control("Free cam")
        self.assertEqual(self.studio._studio.look["vignette"], 1.0)
        self.assertEqual(self.problems(), "")

    def test_a_replay_without_a_player_waits(self):
        self.open("Look")
        self.replay.isClientReady = False
        self.tick()
        self.assertEqual(self.gui.roots, [])
        self.press("LCONTROL")
        self.assertEqual(self.gui.roots, [])
        self.replay.isClientReady = True
        self.press("LCONTROL")
        self.assertIsNotNone(self.window)
        self.assertEqual(self.problems(), "")

    # --- camera ---

    def test_mouse_speed_and_zoom_sliders(self):
        self.open()
        self.click("Mouse speed", 1.0)
        self.env["video_cam"].handleMouseEvent(10, 0, 0)
        self.assertAlmostEqual(self.env["VideoCamera"].mouse_calls[-1][0], 15.0)
        self.click("Zoom", 1.0)
        self.assertAlmostEqual(self.mod._desired_video_fov, self.mod._FOV_MIN)
        self.click("Normal zoom")
        self.assertAlmostEqual(self.mod._desired_video_fov, self.mod._FOV_DEFAULT)
        self.click("Flying speed", 0.0)
        self.assertAlmostEqual(self.env["video_cam"]._movementSensor.sensitivity, 0.5)
        self.env["video_cam"]._movementSensor.sensitivity = 60.0  # the number keys and Alt+scroll do this
        self.tick()
        self.assertAlmostEqual(self.control("Flying speed").value, 1.0)
        self.click("Tilt", 1.0)
        self.assertAlmostEqual(self.env["video_cam"]._ypr.z, 0.785398, places=4)
        self.click("Level")
        self.assertEqual(self.env["video_cam"]._ypr.z, 0.0)
        self.assertEqual(self.problems(), "")

    def test_smooth_movement_arrives_later_but_at_the_same_place(self):
        self.open()
        camera = self.env["video_cam"]
        self.mod._clock = lambda: self.now
        camera._update()
        self.studio.settings["smooth"] = 1.0
        start = camera._position.x
        camera.move_delta_on_update = (10.0, 0.0, 0.0)
        self.now += 0.02
        camera._update()
        self.assertTrue(0 < camera._position.x - start < 1)
        camera.move_delta_on_update = None
        for _ in range(400):
            self.now += 0.02
            camera._update()
        self.assertAlmostEqual(camera._position.x - start, 10.0, places=3)

    def test_shake_never_moves_the_camera_away(self):
        self.open()
        camera = self.env["video_cam"]
        self.studio.settings["shake"] = 1.0
        before = camera._ypr.x, camera._ypr.y
        shown = []
        for _ in range(50):
            self.now += 0.1
            camera._update()
            shown.append(camera.view_provider_calls[-1][0].x)
        self.assertAlmostEqual(camera._ypr.x, before[0])
        self.assertAlmostEqual(camera._ypr.y, before[1])
        self.assertTrue(0.002 < max(shown) - min(shown) < 0.04)

    # --- time ---

    def test_speed_pause_and_smooth_changes(self):
        self.open("Time")
        ctrl = self.replay._BattleReplay__replayCtrl
        self.click("0.25x")
        speeds = [ctrl.playbackSpeed]
        for _ in range(150):
            self.tick()
            speeds.append(ctrl.playbackSpeed)
        self.assertEqual(speeds, sorted(speeds, reverse=True))
        self.assertTrue(0.5 < speeds[0] < 1.0)
        self.assertEqual(speeds[-1], 0.25)
        self.click("Smooth changes")
        self.click("2x")
        self.assertEqual(ctrl.playbackSpeed, 2.0)
        self.click("Pause")
        self.assertEqual(self.replay.speed_idxs[-1], 0)
        self.click("0.1x")
        self.assertEqual(ctrl.playbackSpeed, 0.1)
        self.assertNotEqual(self.replay._BattleReplay__playbackSpeedIdx, 0)
        self.assertEqual(self.problems(), "")

    def test_jumps(self):
        self.open("Time")
        self.click("+10 s")
        self.assertAlmostEqual(self.replay.warped_to[-1], 93.4)
        self.hold(self.control("Position"), 0.5)
        self.assertEqual(len(self.replay.warped_to), 1)  # only once the mouse lets go
        self.down.discard(LEFT_BUTTON)
        self.tick()
        self.assertAlmostEqual(self.replay.warped_to[-1], 300.0, delta=2)

    def test_a_jump_keeps_the_window_and_the_look(self):
        self.open("Look")
        self.click("Dark edges", 1.0)
        self.calls.clear()
        self.replay.isTimeWarpInProgress = True
        self.studio.sleep()
        self.assertEqual(self.gui.roots, [])
        self.replay.isTimeWarpInProgress = False
        self.env["replay_events"].onTimeWarpFinish.fire()
        self.assertIsNotNone(self.window)
        self.assertEqual(self.studio._studio.look["vignette"], 1.0)
        self.assertNotIn("vignette", [call[0] for call in self.calls])

    # --- paths ---

    def put(self, x, time, speed=1.0):
        camera = self.env["video_cam"]
        camera._position = sys.modules["Math"].Vector3(x, 5.0, 0.0)
        self.replay.currentTime = time
        self.replay._BattleReplay__replayCtrl.playbackSpeed = speed
        self.press("F5")

    def replay_runs(self, seconds, rate=60, grain=0.1):
        """The replay plays at the speed it is told, and its clock moves in steps. Returns what the camera did."""
        ctrl, camera, seen = self.replay._BattleReplay__replayCtrl, self.env["video_cam"], []
        exact = getattr(self, "exact", self.replay.currentTime)
        for _ in range(int(seconds * rate)):
            if self.replay.warped_to:
                exact = self.replay.warped_to.pop()
                self.replay.warped_to.clear()
            exact += ctrl.playbackSpeed / rate
            self.replay.currentTime = exact // grain * grain
            self.now += 1 / rate
            camera._update()
            self.studio._studio.tick()
            self.exact = exact
            seen.append((self.replay.currentTime, camera._position.x, ctrl.playbackSpeed, self.env["state"]["hud_visible"]))
        return seen

    def make_path(self):
        self.mod._clock = lambda: self.now
        self.open("Path")
        self.put(0.0, 100.0)
        self.put(10.0, 102.0, 0.5)
        self.put(20.0, 104.0)

    def test_points_are_kept_in_order_and_saved(self):
        self.make_path()
        self.put(5.0, 101.0)
        film = self.studio._studio.film
        self.assertEqual([point["time"] for point in film.points], [100.0, 101.0, 102.0, 104.0])
        self.assertEqual(film.selected, 1)
        self.click("Delete")
        self.assertEqual(len(film.points), 3)
        self.click("New")
        self.put(1.0, 50.0)
        self.studio.sleep()
        self.open("Path")
        film = self.studio._studio.film
        self.assertEqual([len(entry["points"]) for entry in film.paths], [3, 1])
        self.assertIsNot(film.paths[0]["points"], None)
        self.click("Delete all")
        self.click("Delete all")
        self.click("Delete all")
        self.assertEqual(json.loads((self.log.parent / "movies.json").read_text()), {})
        self.assertEqual(self.problems(), "")

    def test_paths_belong_to_their_battle(self):
        self.env["player"].arenaUniqueID = 111
        self.make_path()
        self.studio.sleep()
        self.env["player"].arenaUniqueID = 222  # the next battle, saved as replay_last_battle.wotreplay too
        self.open("Path")
        self.assertEqual(self.studio._studio.film.points, [])

    def test_play_follows_the_path_smoothly(self):
        self.make_path()
        self.press("F6")
        seen = self.replay_runs(12)
        self.assertIsNotNone(self.window)
        places = [x for _, x, _, _ in seen]
        self.assertEqual(places, sorted(places))
        steps = [b - a for a, b in zip(places, places[1:])]
        self.assertLess(max(steps), 0.2)  # no jump, although the clock moves in steps of 0.1 s
        self.assertAlmostEqual(places[-1], 20.0, places=3)
        film = self.studio._studio.film
        track = sys.modules["gui.mods.wotgim_studio.path"].Track(film.points)
        for time, x, _, _ in seen:  # never more than 0.15 s away from the action
            if 100 < time < 104:
                self.assertTrue(track.view(time - 100.15)[0][0] - 1e-6 <= x <= track.view(time - 99.85)[0][0] + 1e-6, time)
        speeds = [speed for time, _, speed, _ in seen if 101.5 < time < 102.4]
        self.assertTrue(0.4 < min(speeds) < 0.6)
        self.assertFalse(self.studio._studio.film.active)
        self.assertEqual(self.replay.speed_idxs[-1], 0)  # paused at the end
        self.assertEqual(self.problems(), "")

    def test_two_points_at_the_same_moment_stop_the_world(self):
        self.mod._clock = lambda: self.now
        self.open("Path")
        self.put(0.0, 100.0)
        self.put(10.0, 102.0)
        self.put(20.0, 102.0)
        self.put(30.0, 104.0)
        self.control("2")
        self.press("F6")
        seen = self.replay_runs(12)
        still = [x for _, x, speed, _ in seen if speed == 0.0 and 10.01 < x < 19.99]
        self.assertAlmostEqual(len(still) / 60, 3.0, delta=0.4)
        self.assertEqual({time for time, x, speed, _ in seen if speed == 0.0 and 10.01 < x < 19.99}, {still and max(
            time for time, x, speed, _ in seen if speed == 0.0 and x < 19.99)})
        self.assertAlmostEqual(seen[-1][1], 30.0, places=3)

    def test_recording_hides_everything_and_counts_down(self):
        self.make_path()
        self.press("F7")
        self.assertEqual(self.replay.warped_to, [97.0])
        self.assertIsNone(self.window)
        numbers = []
        for _ in range(16):
            seen = self.replay_runs(0.2)
            numbers.append(self.studio._studio.count.parts[0].text if self.studio._studio.count else "")
            if self.studio._studio.film.active:
                self.assertFalse(seen[-1][3])
                self.assertFalse(self.studio._studio.launcher.visible)
        self.assertEqual([n for n in dict.fromkeys(numbers)], ["3", "2", "1", ""])
        self.replay_runs(12)
        self.assertFalse(self.studio._studio.film.active)
        self.assertIsNotNone(self.window)
        self.assertTrue(self.env["state"]["hud_visible"])
        self.assertEqual(self.problems(), "")

    def test_recording_survives_the_jump_back(self):
        self.make_path()
        self.press("F7")
        self.replay.isTimeWarpInProgress = True
        self.env["aih"].ctrlModeName = "arcade"
        self.studio.sleep()
        self.replay.isTimeWarpInProgress = False
        self.env["state"]["hud_visible"] = True  # the game builds its screen again
        self.env["aih"].ctrlModeName = "video"
        self.env["replay_events"].onTimeWarpFinish.fire()
        self.assertFalse(self.replay_runs(1)[-1][3])
        self.assertIsNone(self.window)
        self.replay_runs(14)
        self.assertIsNotNone(self.window)

    def test_leaving_the_free_camera_ends_the_flight(self):
        self.make_path()
        self.press("F6")
        self.replay_runs(1)
        self.env["aih"].ctrlModeName = "arcade"
        self.tick()
        self.assertFalse(self.studio._studio.film.active)

    def test_one_point_is_not_a_path(self):
        self.open("Path")
        self.put(0.0, 100.0)
        self.press("F6")
        self.assertFalse(self.studio._studio.film.active)
        self.assertIn("two points", self.env["state"]["toasts"][-1])

    def test_sliders_save_once_when_let_go(self):
        self.make_path()
        with mock.patch.object(self.mod, "_write_json", side_effect=self.mod._write_json) as write:
            self.hold(self.control("Curve"), 0.0)
            self.tick()
            movies = [call for call in write.call_args_list if "movies" in call.args[0]]
            self.assertEqual(movies, [])
            self.down.discard(LEFT_BUTTON)
            self.tick()
            self.tick()
            movies = [call for call in write.call_args_list if "movies" in call.args[0]]
            self.assertEqual(len(movies), 1)
        self.assertEqual(self.studio._studio.film.path["curve"], 0.0)

    def test_long_lists_show_the_selected_point(self):
        self.open("Path")
        for i in range(12):
            self.put(float(i), 100.0 + i)
        self.control("12")
        self.assertLessEqual(self.window.height, 1000)

    # --- look ---

    def test_every_look_is_put_back(self):
        self.open("Look")
        for text in ("Blur background", "Dark edges", "Brightness", "Contrast", "Saturation", "Grid", "1:1", "Hide HUD"):
            self.click(text, 0.0 if text == "Saturation" else 0.9)
        self.assertEqual(self.problems(), "")
        self.assertFalse(self.env["state"]["hud_visible"])
        self.assertIn(("Saturation", 0.0), self.calls)
        self.calls.clear()
        self.mod._toggle_free_camera()  # leaving the free camera keeps the look
        self.tick()
        self.assertEqual(self.calls, [])
        self.mod._cleanup_job_state()  # the replay ended
        self.assertTrue(self.env["state"]["hud_visible"])
        self.assertEqual(self.replay.speed_idxs[-1], 2)
        for expected in (("setDOFenabled", False), ("vignette", (1.0, 2.0, 3.0, 0.25)), ("Saturation", 0.8),
                         ("Contrast", 0.8), ("Brightness", 0.8)):
            self.assertIn(expected, self.calls)

    def test_focus_follows_the_centre_until_the_slider_is_used(self):
        self.open("Look")
        self.click("Blur background")
        self.ahead = 50.0
        for _ in range(100):
            self.tick()
        self.assertAlmostEqual(self.studio._studio.look["focus"], 50.0, places=3)
        self.ahead = None  # sky
        for _ in range(200):
            self.tick()
        self.assertAlmostEqual(self.studio._studio.look["focus"], 200.0, places=3)
        self.click("Focus", 0.0)
        for _ in range(20):
            self.tick()
        self.assertAlmostEqual(self.studio._studio.look["focus"], 2.0)

    def test_bars_leave_the_right_shape(self):
        self.open("Look")
        for name, shape in (("2.39:1", 2.39), ("1:1", 1.0), ("9:16", 9 / 16)):
            self.click(name)
            bars = [part for part in self.studio._studio.frame.parts if part.colour == "black"]
            self.assertEqual(len(bars), 2)
            wide = 2560 - sum(bar.width for bar in bars if bar.height == 1440)
            high = 1440 - sum(bar.height for bar in bars if bar.width == 2560)
            self.assertAlmostEqual(wide / high, shape, places=3)
        self.click("9:16")
        self.assertEqual(self.studio._studio.frame.parts, [])

    # --- when things go wrong ---

    def test_one_failing_effect_does_not_stop_the_others(self):
        self.open("Look")
        self.env["bw"].PyCustomizationHelper = mock.Mock(side_effect=RuntimeError("not in a replay"))
        self.click("Blur background")
        self.click("Blur strength")
        self.assertEqual(self.problems().count("not in a replay"), 2)  # once each
        self.click("Dark edges", 1.0)
        self.assertIn(("vignette", (0.0, 0.0, 0.0, 1.0)), self.calls)

    def test_a_crash_leaves_the_free_camera_working(self):
        self.open()
        self.gui.mcursor = mock.Mock(side_effect=RuntimeError("no cursor"))
        self.tick()
        self.assertEqual(self.gui.roots, [])
        for _ in range(3):
            self.env["video_cam"]._update()
        self.assertEqual(self.gui.mcursor.call_count, 1)
        self.assertEqual(self.problems().count("no cursor"), 1)

    def test_a_broken_settings_file_is_ignored(self):
        (self.log.parent / "studio.json").write_text("{oops")
        self.studio.init(self.mod)
        (self.log.parent / "studio.json").write_text('{"mouse": "fast", "smooth": 1, "tab": "Nope"}')
        self.studio.init(self.mod)
        self.assertEqual((self.studio.settings["mouse"], self.studio.settings["smooth"]), (0.5, 1.0))
        self.open()

    def test_nothing_happens_in_a_live_battle(self):
        self.env["state"]["playing"] = False
        self.assertFalse(self.press("F4"))
        self.assertIsNone(self.studio._studio)
        self.assertEqual(len(self.game_keys), 1)


class MotionTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("studio_motion", STUDIO / "motion.py")
        self.motion = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.motion)

    def test_glide_is_the_same_at_every_frame_rate(self):
        ends = []
        for rate in (30, 240):
            glide, place = self.motion.Glide(), 0.0
            glide.left[0] = 1.0
            for _ in range(rate // 5):
                place += glide.step([0.0] * 6, 0.5, 1 / rate)[0]
            ends.append(place)
        self.assertAlmostEqual(*ends, places=9)

    def test_turning_past_the_back_takes_the_short_way(self):
        self.assertAlmostEqual(self.motion.wrap(6.2 - 0.1), 6.1 - 6.283185307, places=6)

    def test_clock(self):
        self.assertEqual([self.motion.clock(t) for t in (0, 59.97, 60, 134.56, -1)],
                         ["00:00.0", "00:59.9", "01:00.0", "02:14.5", "00:00.0"])

    def test_scale_and_back(self):
        for value in (0.05, 0.3, 4.0):
            self.assertAlmostEqual(self.motion.from_scale(self.motion.on_scale(value, (0.05, 4.0)), (0.05, 4.0)), value)

    def test_stronger_blur_starts_closer_to_the_focus(self):
        weak, strong = self.motion.blur_ranges(20.0, 0.0), self.motion.blur_ranges(20.0, 1.0)
        self.assertTrue(weak[0] < strong[0] < 20 < strong[2] < weak[2])
        self.assertLess(strong[3], weak[3])


class TrackTests(unittest.TestCase):
    def setUp(self):
        package = types.ModuleType("studio_pure")
        package.__path__ = [str(STUDIO)]
        with mock.patch.dict(sys.modules, {"studio_pure": package}):
            self.path = importlib.import_module("studio_pure.path")

    def point(self, time, x, yaw=0.0, fov=1.0, speed=1.0, freeze=3.0):
        return dict(time=time, pos=[x, 0.0, 0.0], ypr=[yaw, 0.0, 0.0], fov=fov, speed=speed, freeze=freeze, focus=10.0)

    def test_passes_every_point_without_jumps_in_speed(self):
        points = [self.point(0, 0), self.point(1, 4), self.point(3, 5), self.point(3.5, 9), self.point(6, 2)]
        track = self.path.Track(points, 1.0, True)
        for knot, point in zip(track.knots, points):
            self.assertAlmostEqual(track.view(knot)[0][0], point["pos"][0], places=9)
        places = [track.view(i / 1000)[0][0] for i in range(6001)]
        pace = [(b - a) * 1000 for a, b in zip(places, places[1:])]
        self.assertLess(max(abs(b - a) for a, b in zip(pace, pace[1:])), 0.2)
        self.assertLess(abs(pace[0]) + abs(pace[-1]), 0.1)  # soft start and stop

    def test_straight_lines(self):
        track = self.path.Track([self.point(0, 0), self.point(1, 4), self.point(3, 0)], 0.0, False)
        self.assertAlmostEqual(track.view(0.5)[0][0], 2.0)
        self.assertAlmostEqual(track.view(2.0)[0][0], 2.0)

    def test_turns_the_short_way(self):
        track = self.path.Track([self.point(0, 0, math.radians(179)), self.point(1, 0, math.radians(-179))])
        self.assertAlmostEqual(math.degrees(track.view(0.5)[1][0]), 180.0, places=6)

    def test_zoom_and_speed_change_by_ratio(self):
        track = self.path.Track([self.point(0, 0, fov=0.25, speed=0.1), self.point(1, 0, fov=1.0, speed=1.0)], 0.0)
        self.assertAlmostEqual(track.view(0.5)[2], 0.5)
        self.assertAlmostEqual(track.speed(0.5), math.sqrt(0.1))

    def test_the_flight_is_the_same_at_30_and_240_frames(self):
        ends = []
        for rate in (30, 240):
            run = self.path.Run(self.path.Track([self.point(10, 0), self.point(14, 8, speed=0.25), self.point(16, 20)]))
            now = 9.5
            for _ in range(int(4.0 * rate)):
                run.step(now, 1 / rate)
                now += run.speed / rate
            ends.append(run.track.view(run.second)[0][0])
        self.assertAlmostEqual(*ends, delta=0.1)


class PackagingTests(unittest.TestCase):
    def test_scripts_run_on_the_games_python(self):
        import unified_core
        self.assertEqual(sorted(unified_core.STUDIO_SCRIPTS), sorted(path.name for path in STUDIO.glob("*.py")))
        for path in STUDIO.glob("*.py"):
            check_py27_source_syntax(path.read_text(encoding="utf-8"))

    def test_letters_match_their_texture(self):
        from replay_lab import studio_art
        if not studio_art.WINDOWS_FONT.is_file():
            self.skipTest("no Windows font")
        description, texture = studio_art.font("text", 22)
        made = {node.name: node.value for node in wot_common.decode_packed_xml(description).children[1].children}
        numbers = {name: [int(text[i:i + 4], 16) for i in range(0, len(text), 4)]
                   for name in ("uvs", "widths") for text in [base64.b64encode(made[name]).decode()]}
        letter = ord("H") - studio_art.FIRST
        x, y = numbers["uvs"][2 * letter:2 * letter + 2]
        with Image.open(io.BytesIO(texture)) as image:
            self.assertEqual(image.size, tuple(made["mapDimensions"]))
            ink = image.getchannel("A").crop((x, y, x + numbers["widths"][letter], y + made["height"])).getbbox()
        self.assertTrue(ink and ink[2] - ink[0] > 8 and ink[3] - ink[1] > 13, ink)


if __name__ == "__main__":
    unittest.main()
