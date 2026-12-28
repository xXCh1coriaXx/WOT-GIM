"""Camera studio panel inside a simulated replay. The fake GUI is as strict as the game's about names and kinds."""
import ast
import base64
import enum
import functools
import importlib.util
import io
import json
import math
import sys
import tempfile
import types
import unittest
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent

from unified import replay_lab  # noqa: E402,F401
from textures.scripts import wot_common  # noqa: E402
from PIL import Image  # noqa: E402
from unified.garage_sync.py27_pyc import check_py27_source_syntax  # noqa: E402
from test_replay_lab import _install_fake_wot_modules  # noqa: E402

STUDIO = ROOT / "unified/replay_lab/studio"
LEFT_BUTTON, CTRL = 256, 29


def with_paths(test):
    """Camera paths are put away for now. Their tests switch them on, so they stay ready to return."""
    @functools.wraps(test)
    def run(self):
        with mock.patch.object(sys.modules["gui.mods.wotgim_studio.options"], "PATHS", True):
            test(self)
    return run


def with_tank_audio(test):
    """The studio's own tank sounds are put away for now. Their tests switch them on, like the paths."""
    @functools.wraps(test)
    def run(self):
        with mock.patch.object(sys.modules["gui.mods.wotgim_studio.options"], "TANK_AUDIO", True):
            test(self)
    return run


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


def motion_scale(metres, ends=(10.0, 120.0)):
    """Where a slider on a doubling scale (like Nearby range) sits for this many metres."""
    return math.log(metres / ends[0]) / math.log(ends[1] / ends[0])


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
        patcher = mock.patch.dict(sys.modules, ctypes=None, _ctypes=None)  # the game's Python does not have them
        patcher.start()
        self.addCleanup(patcher.stop)

        self.cursor, self.down, self.calls = [0.0, 0.0], set(), []
        self.gui = _strict_gui(self.cursor)
        keys = env["keys"]
        keys.KEY_RIGHTMOUSE = 257
        keys.KEY_F4, keys.KEY_F5, keys.KEY_F6, keys.KEY_F7, keys.KEY_LEFTMOUSE, keys.KEY_T = 62, 63, 64, 65, LEFT_BUTTON, 20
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
        self.game_explosions, self.deaths = [], []
        explosions, deaths = self.game_explosions, self.deaths

        class ProjectileMover:
            def add(self, shot_id, *args):
                return shot_id

            def _ProjectileMover__addExplosionEffect(self, position, proj, velocityDir, speed):
                explosions.append(position)

        class Vehicle:
            def _Vehicle__onVehicleDeath(self, isDeadStarted=False):
                deaths.append((self.id, isDeadStarted))

            def showAmmoBayEffect(self, mode, fireballVolume, projectedTurretSpeed):
                deaths.append((self.id, "ammo"))
        vehicles = types.ModuleType("Vehicle")
        vehicles.Vehicle = Vehicle
        self.Vehicle = Vehicle
        projectiles.ProjectileMover = ProjectileMover
        self.projectile_mover = ProjectileMover()
        self.under_cursor = None
        projectiles.collideDynamicAndStatic = lambda *_: None if self.ahead is None else (
            Point(), self.under_cursor and SimpleNamespace(isVehicle=lambda: True, entity=self.under_cursor))
        self.add_tanks()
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
        self.turret_sounds = []

        def sound_object(name, _matrix):
            sound = SimpleNamespace(name=name, volume=1.0, rtpc={}, playing=[])
            sound.setRTPC = sound.rtpc.__setitem__
            sound.play = sound.playing.append
            sound.stopAll = sound.playing.clear
            self.turret_sounds.append(sound)
            return sound
        sounds = types.ModuleType("SoundGroups")
        game = self.game_volume = dict.fromkeys(("master", "vehicles", "effects", "ambient", "voice", "music", "gui"), 0.8)
        sounds.g_instance = SimpleNamespace(
            WWgetSoundObject=sound_object, getVolume=game.__getitem__, getMasterVolume=lambda: game["master"],
            setMasterVolume=lambda value: game.__setitem__("master", value),
            setVolume=lambda name, value, save: game.__setitem__(name, value) if save else None)
        modules = {"Vehicle": vehicles, "SoundGroups": sounds, "GUI": self.gui, "AvatarInputHandler.cameras": cameras, "ProjectileMover": projectiles, "gui.mods": mods, "gui.mods.wotgim_studio": self.studio}
        for name in ("gui.mods.wotgim_studio.panel", "gui.mods.wotgim_studio.effects", "gui.mods.wotgim_studio.motion",
                     "gui.mods.wotgim_studio.film", "gui.mods.wotgim_studio.path", "gui.mods.wotgim_studio.tank",
                     "gui.mods.wotgim_studio.options", "gui.mods.wotgim_studio.tabs", "replay_lab.mod_wotgim_replay_cam"):
            sys.modules.pop(name, None)
            self.addCleanup(sys.modules.pop, name, None)
        patcher = mock.patch.dict(sys.modules, modules)
        patcher.start()
        self.addCleanup(patcher.stop)
        spec.loader.exec_module(self.studio)
        self.mod = importlib.import_module("unified.replay_lab.mod_wotgim_replay_cam")
        self.flora, self.real_spawn_flora = [], self.mod._spawn_flora
        patcher = mock.patch.object(self.mod, "_spawn_flora", lambda size, pos: self.flora.append((size, tuple(pos))))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.mod.init()
        self.addCleanup(self.mod.fini)
        env["aih"].ctrlModeName = "video"
        self.now = 500.0
        self.studio._clock = lambda: self.now
        patcher = mock.patch.object(self.mod, "_schedule_cb", lambda *_: None)  # the tests run every frame themselves
        patcher.start()
        self.addCleanup(patcher.stop)

    def add_tanks(self):
        vector = sys.modules["Math"].Vector3

        class Matrix:
            def __init__(self, other=None, place=(0.0, 0.0, 0.0), yaw=0.0):
                if other is not None:
                    place, yaw = tuple(other.translation[i] for i in range(3)), other.yaw
                self.place, self.yaw = place, yaw
                self.pitch = 0.0 if other is None else other.pitch
                self.roll = 0.0 if other is None else other.roll
                self.back = False

            translation = property(lambda self: vector(*self.place))

            def invert(self):
                self.back = True

            def applyPoint(self, point):
                x, y, z = point.x, point.y, point.z
                c, s = math.cos(self.yaw), math.sin(self.yaw)
                if self.back:
                    x, y, z = x - self.place[0], y - self.place[1], z - self.place[2]
                    return vector(x * c - z * s, y, z * c + x * s)
                return vector(x * c + z * s + self.place[0], y + self.place[1], z * c - x * s + self.place[2])
        self.Matrix = sys.modules["Math"].Matrix = Matrix
        self.tanks = {number: SimpleNamespace(id=number, isStarted=True, typeDescriptor=None, matrix=Matrix(None, place),
                                              appearance=SimpleNamespace(turretMatrix="turret", gunMatrix="gun"))
                      for number, place in ((7, (0.0, 0.0, 50.0)), (8, (30.0, 0.0, 0.0)), (9, (0.0, 0.0, -80.0)))}
        kind = lambda name: SimpleNamespace(type=SimpleNamespace(shortUserString=name, name=name))  # noqa: E731
        self.env["player"].arena.vehicles = {
            7: {"vehicleType": kind("IS-7"), "name": "me", "team": 1}, 8: {"vehicleType": kind("Leox"), "name": "foe", "team": 2},
            9: {"vehicleType": kind("Kame"), "name": "pal", "team": 1}, 10: {"vehicleType": kind("T30"), "name": "unseen", "team": 2}}
        self.env["bw"].entity = self.tanks.get
        aiming = types.ModuleType("AvatarInputHandler.AimingSystems")
        self.turret_yaw = 0.0
        aiming.getTurretMatrixProvider = lambda _kind, hull, _turret: Matrix(None, hull.place, hull.yaw + self.turret_yaw)
        aiming.getGunMatrixProvider = lambda _kind, turret, _gun: turret
        sys.modules["AvatarInputHandler"].AimingSystems = aiming

    def camera_at(self, x, y, z, yaw=0.0, pitch=0.0):
        self.mod._clock = lambda: self.now
        camera, vector = self.env["video_cam"], sys.modules["Math"].Vector3
        camera._position, camera._ypr = vector(x, y, z), vector(yaw, pitch, 0.0)
        return camera

    def frames(self, seconds):
        for _ in range(int(seconds * 50)):
            self.now += 0.02
            self.env["video_cam"]._update()
            self.studio._studio.tick()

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
        left, width = (control.bar + 5, control.long - 10) if type(control).__name__ == "Slider" else (control.x, control.width)
        self.point(panel.x + left + across * width, panel.y + control.y + control.height / 2)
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
                self.assertEqual(len(self.gui.roots), 3)  # the small button stays: rim, face, text
        self.studio.sleep()
        self.assertEqual(self.gui.roots, [])
        self.assertEqual(self.calls[-1], ("cursor", 0))
        self.assertEqual(self.problems(), "")

    def test_every_colour_has_a_texture(self):
        from unified.replay_lab import studio_art
        seen = set()
        for tab in ("Camera", "Time", "Look"):
            self.open(tab)
            if tab == "Look":
                self.click("Grid")
                self.click("2.39:1")
                self.hold(self.control("Dark edges"))
                seen |= self.textures()
                self.down.discard(LEFT_BUTTON)
                self.tick()
            for control in list(self.window.controls):
                for hover in (True, False):
                    control.paint(hover)
                    seen |= self.textures()
            self.press("F4")
        self.assertEqual({name.split("/")[-1][:-4] for name in seen}, set(studio_art.COLOURS))

    def test_every_text_fits_and_every_control_explains_itself(self):
        from PIL import ImageFont
        from unified.replay_lab import studio_art
        if not studio_art.WINDOWS_FONT.is_file():
            self.skipTest("needs the Windows font")
        self.mod._clock = lambda: self.now
        fonts = {}
        for style, kind in studio_art.FONT_STYLES.items():
            fonts[style] = ImageFont.truetype(str(studio_art.WINDOWS_FONT), 22)
            fonts[style].set_variation_by_name(kind)
        self.open("Tank")
        pages = ["Camera", "Audio", "Time", "Look", "Film", "35mm Film", "Tank", "Lock on", "Circle", "Attach", "Cupola", "Other tanks too"]
        for page in pages:
            self.click(page)
            window = self.window
            self.assertLess(window.height, 900, page)
            labels = [part for part in window.parts if hasattr(part, "text")]
            spans = []
            for label in labels:
                long = fonts[label.style].getlength(label.text)
                left = label.x - {"LEFT": 0, "CENTER": long / 2, "RIGHT": long}[label.piece.horizontalAnchor.name]
                self.assertTrue(8 <= left and left + long <= window.width - 8, (page, label.text))
                spans.append((label.y, left, left + long, label.text))
            for i, (y, left, right, text) in enumerate(spans):
                for other in spans[i + 1:]:
                    if abs(other[0] - y) < 16 and text and other[3]:
                        self.assertTrue(right + 4 <= other[1] or other[2] + 4 <= left, (page, text, other[3]))
            for control in window.controls:
                self.assertLessEqual(fonts["text"].getlength(control.hint), window.width - 36, control.hint)
                kind = type(control).__name__
                if kind == "Button":
                    self.assertLessEqual(fonts["text"].getlength(control.label.text) + 8, control.width, control.label.text)
                if kind == "Slider":
                    self.assertLess(fonts["text"].getlength(control.label.text), 200, control.label.text)
        self.assertEqual(self.problems(), "")

    def legend_texts(self):
        """The Keys page's lines, key then meaning, or None when another page is up."""
        if self.window is None or "Game's own" not in [part.text for part in self.window.parts if hasattr(part, "text")]:
            return None
        return [part.text for part in self.window.parts if hasattr(part, "text") and part.text
                and (part.x, part.style) in ((18.0, "text"), (228.0, "text")) and part.text != self.window.hint_text]

    def test_the_keys_page_takes_the_place_of_the_other_pages(self):
        self.open("Camera")
        self.assertIsNone(self.legend_texts())
        self.assertIn("Flying speed", [part.text for part in self.window.parts if hasattr(part, "text")])
        self.click("Keys")
        self.assertIsNotNone(self.legend_texts())
        texts = [part.text for part in self.window.parts if hasattr(part, "text")]
        self.assertFalse({"Mouse speed", "Reset camera", "Save settings"} & set(texts))
        self.click("Time")  # a page brings the tabs back
        self.assertIsNone(self.legend_texts())
        self.click("Keys")
        self.press("F4")  # closing the window puts the keys away
        self.assertIsNone(self.window)
        self.press("F4")
        self.assertIsNone(self.legend_texts())
        self.assertEqual(self.problems(), "")

    def test_the_keys_are_the_ones_the_code_binds(self):
        self.open("Camera")
        self.click("Keys")  # in the free camera the flying keys come first
        self.assertEqual(self.legend_texts(), [
            "W A S D Q E", "Fly the camera", "Alt + W A S D", "Turn the camera", "[ ]  or  Alt + Q E", "Tilt the picture",
            "Shift", "Turn and tilt more slowly", "R  or  \\", "Level the picture", "Wheel", "Zoom, finer with Shift",
            "Middle click", "Normal zoom", "Alt + wheel", "Flying speed", "T", "Lock on to a tank, or let go"])
        self.click("Replay")
        self.assertEqual(self.legend_texts()[:6], [
            "F3", "Free camera on or off", "F4", "Open or close this window", "Ctrl", "Hold it to use the mouse"])
        self.click("Game's own")
        self.assertIn("From the game's settings, not tried in a replay.", self.legend_texts())
        keys = self.env["keys"]
        for name in ("F3", "F4", "T", "R", "LBRACKET", "RBRACKET", "LALT", "LSHIFT"):
            self.assertTrue(hasattr(keys, "KEY_" + name), name)

    @with_paths
    def test_path_keys_are_in_the_legend_only_when_paths_are_on(self):
        self.open("Camera")
        self.click("Keys")
        self.assertEqual(self.legend_texts()[-6:], ["F5", "Add a path point", "F6", "Fly the path", "F7", "Fly the path, clean"])

    def test_every_key_line_fits_the_window(self):
        from PIL import ImageFont
        from unified.replay_lab import studio_art
        if not studio_art.WINDOWS_FONT.is_file():
            self.skipTest("needs the Windows font")
        fonts = {}
        for style, kind in studio_art.FONT_STYLES.items():
            fonts[style] = ImageFont.truetype(str(studio_art.WINDOWS_FONT), 22)
            fonts[style].set_variation_by_name(kind)
        for paths in (False, True):
            with mock.patch.object(sys.modules["gui.mods.wotgim_studio.options"], "PATHS", paths):
                self.open("Tank")
                for group in ("Replay", "Free camera", "Game's own"):
                    self.click("Keys")
                    self.click(group)
                    self.check_key_lines(fonts)
                self.press("F4")
        self.assertEqual(self.problems(), "")

    def check_key_lines(self, fonts):
                window = self.window
                self.assertLess(window.height, 900)
                self.assertLessEqual(window.y + window.height, 1440)
                for label in (part for part in window.parts if hasattr(part, "text")):
                    long = fonts[label.style].getlength(label.text)
                    left = label.x - {"LEFT": 0, "CENTER": long / 2, "RIGHT": long}[label.piece.horizontalAnchor.name]
                    self.assertTrue(8 <= left and left + long <= window.width - 8, label.text)
                keys = [part for part in window.parts if hasattr(part, "text") and part.colour == (238.0, 232.0, 212.0, 255.0)
                        and part.x == 18.0 and part.style == "text"]
                self.assertGreaterEqual(len(keys), 8)
                for key in keys:  # a key's name must stop before the words next to it
                    self.assertLess(key.x + fonts["text"].getlength(key.text), 18.0 + 210 - 8, key.text)
                for control in window.controls:
                    self.assertLessEqual(fonts["text"].getlength(control.hint), window.width - 36, control.hint)

    def test_the_hint_line_follows_the_mouse(self):
        self.open("Camera")
        window = self.window
        mouse = self.control("Mouse speed")
        self.point(window.x + mouse.x + 5, window.y + mouse.y + 20)
        self.tick()
        self.assertEqual(window.hint.text, mouse.hint)
        self.down.add(LEFT_BUTTON)  # on the name, not on the bar
        before = self.studio.settings["mouse"]
        self.tick()
        self.point(window.x + mouse.bar + mouse.long, window.y + mouse.y + 20)
        self.tick()
        self.down.discard(LEFT_BUTTON)
        self.tick()
        self.assertEqual(self.studio.settings["mouse"], before)
        self.down.discard(CTRL)
        self.tick()
        self.assertIn("Hold Ctrl", window.hint.text)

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
        self.assertTrue({"Time", "Look", "Open the free camera  F3", "Speed"} <= names)
        self.assertFalse({"Camera", "Tank", "Mouse speed"} & names)
        self.assertTrue({"Audio", "Keys"} <= names)  # volumes and keys work in the normal view too
        self.click("Look")
        self.click("Dark edges", 1.0)
        self.assertIn(("vignette", (0.0, 0.0, 0.0, 1.0)), self.calls)
        self.click("Open the free camera  F3")
        self.assertEqual(self.env["aih"].ctrlModeName, "video")
        self.tick()
        self.click("Camera")
        self.control("Mouse speed")
        self.click("Leave")
        self.tick()
        self.assertNotEqual(self.env["aih"].ctrlModeName, "video")
        self.control("Open the free camera  F3")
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
        self.assertAlmostEqual(self.env["video_cam"]._movementSensor.sensitivity, 0.2)
        self.env["video_cam"]._movementSensor.sensitivity = 120.0  # the number keys and Alt+scroll do this
        self.tick()
        self.assertAlmostEqual(self.control("Flying speed").value, 1.0)
        self.click("Tilt", 1.0)
        self.assertAlmostEqual(self.env["video_cam"]._ypr.z, 0.785398, places=4)
        self.click("Level")
        self.assertEqual(self.env["video_cam"]._ypr.z, 0.0)
        self.assertEqual(self.problems(), "")

    def test_a_pause_keeps_the_speed_you_chose(self):
        self.open("Time")
        replay = sys.modules["BattleReplay"].g_replayCtrl
        clock = replay._BattleReplay__replayCtrl
        self.click("0.5x")  # smooth changes: the clock eases there
        for _ in range(80):
            self.now += 0.05
            self.tick()
        self.assertEqual(clock.playbackSpeed, 0.5)
        self.click("Pause")
        self.tick()
        self.click("Pause")
        self.tick()
        self.assertEqual(clock.playbackSpeed, 0.5)
        replay.setPlaybackSpeedIdx(0)  # the game's own Space key
        self.tick()
        replay.resetPlaybackSpeedIdx()
        self.assertNotEqual(clock.playbackSpeed, 0.5)
        self.tick()
        self.assertEqual(clock.playbackSpeed, 0.5)
        replay.setPlaybackSpeedIdx(0)
        self.tick()
        replay.setPlaybackSpeedIdx(3)  # another speed picked with the arrow keys wins
        self.tick()
        self.assertEqual(clock.playbackSpeed, replay._BattleReplay__playbackSpeedModifiers[3])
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
        self.click("0.8x")
        self.assertEqual(ctrl.playbackSpeed, 0.8)
        self.click("2x")
        self.assertEqual(ctrl.playbackSpeed, 2.0)
        self.click("Pause")
        self.assertEqual(self.replay.speed_idxs[-1], 0)
        self.click("0.1x")
        self.assertEqual(ctrl.playbackSpeed, 0.1)
        self.assertNotEqual(self.replay._BattleReplay__playbackSpeedIdx, 0)
        self.assertEqual(self.problems(), "")

    def test_motion_presets_restore_custom(self):
        self.open()
        settings = self.studio.settings
        settings.update(smooth=0.37, impact=0.78)
        self.click("Action")
        self.assertGreater(settings["impact"], 1)
        self.click("Steady")
        self.assertEqual(settings["impact"], 0)
        self.click("Custom")
        self.assertEqual((settings["smooth"], settings["impact"]), (0.37, 0.78))

    def test_guarded_rewind(self):
        self.open("Time")
        self.click("Back")
        self.assertAlmostEqual(self.replay.warped_to[-1], 78.4)
        self.click("Back")
        self.assertEqual(len(self.replay.warped_to), 1)
        self.tick(2)
        self.click("3 s")
        self.click("Back")
        self.assertAlmostEqual(self.replay.warped_to[-1], 80.4)
        self.tick(2)
        self.click("Position", 0.02)
        self.assertEqual(len(self.replay.warped_to), 2)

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
        self.assertIn(("vignette", (0.0, 0.0, 0.0, 1.0)), self.calls)

    def test_warns_once_that_a_long_rewind_can_crash(self):
        said = []
        patcher = mock.patch.object(self.mod, "_notify", said.append)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.open("Camera")
        self.assertIn("Rewinding over 10 s can crash the game.",
                      [part.text for part in self.window.parts if hasattr(part, "text")])
        events = self.env["replay_events"]
        events.isTimeWarp = True
        events.onTimeWarpStart.fire()
        events.isTimeWarp = False
        events.onTimeWarpFinish.fire()
        self.tick()
        self.assertTrue(self.studio._studio.awake, self.problems())
        self.assertEqual(sum("restart the replay" in text for text in said), 1, said)

    def test_countdown_rewind_retries_until_camera_and_replay_are_ready(self):
        self.open("Camera")
        self.click("Flying speed", 0.8)
        orig = self.camera_at(8.0, 4.0, 3.0, yaw=0.1, pitch=0.3)
        orig._ypr.z = 0.25
        self.mod._desired_video_fov = 0.5
        self.replay._BattleReplay__replayCtrl.playbackSpeed = 0.5
        studio = self.studio._studio
        events = self.env["replay_events"]
        events.isTimeWarp = events.isLastWarpRewind = True
        events.onTimeWarpStart.fire()
        self.assertEqual(self.env["aih"].ctrlModeName, "arcade")
        with mock.patch.object(self.mod, "_get_input_handler", side_effect=AssertionError("old camera touched")):
            orig._update()
            orig.handleMouseEvent(1, 2, 120)
        events.onReplayTerminated.fire()

        self.env["state"]["playing"] = False
        self.replay.isClientReady = False
        self.replay.currentTime = 0
        self.env["aih"].ctrlModeName = "arcade"
        recreated_camera = type(orig)()
        self.env["aih"].ctrl.camera = recreated_camera
        self.replay._BattleReplay__replayCtrl.playbackSpeed = 1.0
        pending = []
        with mock.patch.object(self.mod, "_schedule_cb", side_effect=lambda delay, fn, *_: pending.append((delay, fn))):
            events.onTimeWarpFinish.fire()
            self.assertIs(self.studio._studio, studio)
            self.assertIsNone(self.window)
            self.assertEqual(pending[0][0], 0.1)
            self.env["state"]["playing"] = True
            self.replay.isClientReady = True
            pending[0][1]()
            self.assertIsNone(self.window)  # the client clears the event flag after notifying listeners
            events.isTimeWarp = False
            pending[-1][1]()
        self.assertIsNotNone(self.window)
        self.assertEqual(self.env["aih"].ctrlModeName, "video")
        self.assertEqual(tuple(recreated_camera._position), (8.0, 4.0, 3.0))
        self.assertAlmostEqual(recreated_camera._ypr.z, 0.25)
        self.assertAlmostEqual(recreated_camera._movementSensor.sensitivity, orig._movementSensor.sensitivity)
        self.assertAlmostEqual(self.mod._desired_video_fov, 0.5)
        self.assertAlmostEqual(studio.time.speed(), 0.5)
        self.assertEqual(self.problems(), "")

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

    @with_paths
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
        self.click("Delete path")
        self.click("Delete path")
        self.click("Delete path")
        self.assertEqual(json.loads((self.log.parent / "movies.json").read_text()), {})
        self.assertEqual(self.problems(), "")

    @with_paths
    def test_paths_belong_to_their_battle(self):
        self.env["player"].arenaUniqueID = 111
        self.make_path()
        self.studio.sleep()
        self.env["player"].arenaUniqueID = 222  # the next battle, saved as replay_last_battle.wotreplay too
        self.open("Path")
        self.assertEqual(self.studio._studio.film.points, [])

    @with_paths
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

    @with_paths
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

    @with_paths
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

    @with_paths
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

    @with_paths
    def test_leaving_the_free_camera_ends_the_flight(self):
        self.make_path()
        self.press("F6")
        self.replay_runs(1)
        self.env["aih"].ctrlModeName = "arcade"
        self.tick()
        self.assertFalse(self.studio._studio.film.active)

    @with_paths
    def test_clean_playback_ignores_f4_and_restores_a_hidden_hud(self):
        self.make_path()
        self.env["state"]["hud_visible"] = False
        self.press("F7")
        roots = len(self.gui.roots)
        self.press("F4")
        self.assertIsNone(self.window)
        self.assertEqual(len(self.gui.roots), roots)
        self.replay_runs(14)
        self.assertIsNotNone(self.window)
        self.assertFalse(self.env["state"]["hud_visible"])

    @with_paths
    def test_4x_path_can_start_on_first_keyframe_and_pause(self):
        self.mod._clock = lambda: self.now
        self.open("Path")
        self.put(0, 100, 4)
        self.put(20, 112, 4)
        self.replay.currentTime = 100
        self.press("F6")
        self.replay_runs(0.5)
        self.click("Time")
        self.click("Pause")
        self.assertEqual(self.studio._studio.time.speed(), 0.0)
        pos = self.env["video_cam"]._position.x
        self.replay_runs(0.75)
        self.assertAlmostEqual(self.env["video_cam"]._position.x, pos)
        self.click("Pause")
        self.replay_runs(4)
        self.assertAlmostEqual(self.env["video_cam"]._position.x, 20.0)
        self.assertEqual(self.problems(), "")

    @with_paths
    def test_path_retime_undo_and_save_retry(self):
        self.make_path()
        film = self.studio._studio.film
        self.replay.currentTime = 101.0
        self.click("Retime here")
        self.assertEqual([p["time"] for p in film.points], [100.0, 101.0, 102.0])
        self.click("Undo")
        self.assertEqual([p["time"] for p in film.points], [100.0, 102.0, 104.0])
        with mock.patch.object(film.store, "save", side_effect=OSError("test I/O failure")):
            self.click("Delete")
        self.assertTrue(film.changed)
        self.assertEqual(len(film.store.load()[film.key][0]["points"]), 3)
        self.tick(seconds=2.1)
        self.assertFalse(film.changed)
        self.assertEqual(len(film.store.load()[film.key][0]["points"]), 2)

    @with_paths
    def test_any_save_failure_keeps_the_point_and_waits_before_retrying(self):
        self.mod._clock = lambda: self.now
        self.open("Path")
        film = self.studio._studio.film
        with mock.patch.object(film.store, "save", side_effect=ImportError("No module named _ctypes")) as save:
            self.put(0.0, 100.0)
            for _ in range(50):
                self.tick()
            self.assertEqual(save.call_count, 1)
        self.assertIn("_ctypes", self.env["state"]["toasts"][-1])
        self.control("Replace")  # the list shows the point
        self.tick(seconds=2.1)
        self.assertFalse(film.changed)

    @with_paths
    def test_damaged_paths_are_set_aside_and_the_backup_is_used(self):
        self.make_path()
        film, saved = self.studio._studio.film, self.log.parent / "movies.json"
        self.studio.sleep()
        for damage in ("{oops", "[]"):
            saved.write_text(damage)
            self.open("Path")
            self.assertEqual(len(self.studio._studio.film.points), 2)  # the version before the last point
            self.assertEqual((self.log.parent / "movies.json.damaged").read_text(), damage)
            self.put(9.0, 110.0)
            self.assertEqual(len(json.loads(saved.read_text())[film.key][0]["points"]), 3)
            self.click("Delete")
            self.put(9.0, 110.0)
            self.studio.sleep()

    @with_paths
    def test_damaged_paths_without_a_backup_do_not_block_saving(self):
        (self.log.parent / "movies.json").write_text("{oops")
        self.open("Path")
        self.put(0.0, 100.0)
        self.assertFalse(self.studio._studio.film.changed)
        self.assertEqual(len(json.loads((self.log.parent / "movies.json").read_text())), 1)

    def test_a_failed_swap_keeps_the_old_file(self):
        target = self.log.parent / "movies.json"
        self.mod._write_json(str(target), {"old": 1})
        rename = self.mod.os.rename

        def fail_new(source, to):
            if source.endswith(".tmp"):
                raise OSError("locked")
            rename(source, to)
        with mock.patch.object(self.mod.os, "rename", fail_new), self.assertRaises(OSError):
            self.mod._write_json(str(target), {"new": 1})
        self.assertEqual(json.loads(target.read_text()), {"old": 1})
        self.assertEqual(list(self.log.parent.glob("*.tmp")), [])

    @with_paths
    def test_bad_saved_entry_leaves_other_paths_available(self):
        self.make_path()
        film = self.studio._studio.film
        saved = film.store.load()
        saved[film.key].insert(0, {"points": False})
        film.store.save(saved)
        self.studio.sleep()
        self.open("Path")
        self.assertEqual(len(self.studio._studio.film.points), 3)

    @with_paths
    def test_undo_and_redo_go_back_several_steps(self):
        self.make_path()
        film = self.studio._studio.film
        self.click("Delete")
        self.click("Even speed")
        self.click("Curve", 0.0)
        self.assertEqual((len(film.points), film.path["even"], film.path["curve"]), (2, True, 0.0))
        self.click("Undo")
        self.assertEqual((len(film.points), film.path["even"], film.path["curve"]), (2, True, 1.0))
        self.click("Undo")
        self.click("Undo")
        self.assertEqual((len(film.points), film.path["even"]), (3, False))
        for _ in range(3):
            self.click("Redo")
        self.assertEqual((len(film.points), film.path["even"], film.path["curve"]), (2, True, 0.0))
        self.click("Redo")  # nothing left
        self.click("Undo")
        self.click("Soft start and stop")  # a new edit ends the redo
        self.click("Redo")
        self.assertEqual((film.path["soft"], film.path["curve"]), (False, 1.0))
        self.assertEqual(film.store.load()[film.key][0]["soft"], False)
        self.assertEqual(self.problems(), "")

    @with_paths
    def test_one_drag_is_one_undo_step(self):
        self.make_path()
        film = self.studio._studio.film
        steps = len(film.undone)
        self.hold(self.control("Curve"), 0.8)
        for across in (0.6, 0.4, 0.2):
            slider = self.control("Curve")
            self.point(self.window.x + slider.bar + 5 + across * (slider.long - 10), self.window.y + slider.y + 20)
            self.tick()
        self.down.discard(LEFT_BUTTON)
        self.tick()
        self.assertAlmostEqual(film.path["curve"], 0.2, places=2)
        self.assertEqual(len(film.undone), steps + 1)

    @with_paths
    def test_preview_moves_the_camera_but_not_the_replay(self):
        self.make_path()
        self.click("Soft start and stop")
        camera = self.env["video_cam"]
        self.click("Preview", 0.5)
        self.assertAlmostEqual(camera._position.x, 10.0, delta=0.1)
        self.click("Preview", 1.0)
        self.assertAlmostEqual(camera._position.x, 20.0, places=5)
        self.frames(0.2)
        self.assertAlmostEqual(camera._position.x, 20.0, places=5)
        self.assertEqual((self.replay.currentTime, self.replay.warped_to), (104.0, []))
        self.assertFalse(self.studio._studio.film.active)
        self.assertEqual(self.problems(), "")

    @with_paths
    def test_preview_lets_go_of_an_attached_tank(self):
        self.make_path()
        self.studio._studio.tank.choose(7)
        self.studio._studio.tank.set_mode("Ride")
        self.click("Preview", 1.0)
        self.frames(0.2)
        self.assertAlmostEqual(self.env["video_cam"]._position.x, 20.0, places=5)

    @with_paths
    def test_path_keeps_looking_at_a_tank(self):
        self.make_path()
        self.studio._studio.tank.choose(7)
        self.click("Look at tank")
        self.studio.sleep()
        self.open("Path")  # saved with the path
        film, camera = self.studio._studio.film, self.env["video_cam"]
        self.assertEqual(film.path["look"], 7)

        def off():
            spot = self.tanks[7].matrix.place
            return abs(math.atan2(spot[0] - camera._position.x, spot[2] - camera._position.z) - camera._ypr.x)
        self.click("Preview", 0.5)
        self.assertLess(off(), 1e-6)
        self.press("F6")
        for step in range(30):
            self.tanks[7].matrix = self.Matrix(None, (step * 0.5, 0.0, 50.0))
            self.replay_runs(0.1)
            self.assertLess(off(), 0.05)
        turn, hidden = camera._ypr.x, self.tanks.pop(7)
        self.replay_runs(0.1)
        self.assertLess(abs(camera._ypr.x - turn), 0.05)  # it aims where the tank was
        self.tanks[7] = hidden
        self.assertTrue(film.active)
        self.assertEqual(self.problems(), "")

    @with_paths
    def test_a_tank_that_appears_during_the_flight_is_turned_to_softly(self):
        self.make_path()
        self.studio._studio.tank.choose(8)
        self.click("Look at tank")
        hidden = self.tanks.pop(8)
        self.press("F6")
        self.replay_runs(1.5)
        camera = self.env["video_cam"]
        saved = self.studio._studio.film.points[0]["ypr"][0]
        self.assertAlmostEqual(camera._ypr.x, saved)  # not seen yet: the saved view
        self.tanks[8] = hidden
        turns = [saved]
        for _ in range(60):
            self.replay_runs(1 / 60)
            turns.append(camera._ypr.x)
        self.assertLess(max(abs(b - a) for a, b in zip(turns, turns[1:])), 0.3)
        self.assertGreater(turns[-1], 1.4)

    @with_paths
    def test_focus_from_points_beats_automatic_focus(self):
        self.mod._clock = lambda: self.now
        self.open("Look")
        self.click("Blur")
        self.click("Path")
        self.ahead = 5.0
        self.put(0.0, 100.0)
        self.ahead = 50.0
        self.put(10.0, 104.0)
        film, look = self.studio._studio.film, self.studio._studio.look
        self.assertEqual([point["focus"] for point in film.points], [5.0, 50.0])
        self.assertEqual(look["auto"], "Centre")
        self.ahead = 150.0
        self.press("F6")
        self.replay_runs(3)
        self.assertGreater(look["focus"], 100.0)  # off: it follows the centre
        self.press("F6")
        self.click("Focus from points")
        self.press("F6")
        seen = []
        for _ in range(45):
            self.replay_runs(0.1)
            if film.active:
                seen.append(look["focus"])
        self.assertAlmostEqual(min(seen), 5.0, delta=0.1)
        self.assertAlmostEqual(max(seen), 50.0, delta=1.0)
        self.assertEqual(self.problems(), "")

    @with_paths
    def test_paths_saved_by_an_older_version_still_open(self):
        self.make_path()
        film = self.studio._studio.film
        saved = film.store.load()
        saved[film.key] = [{"points": saved[film.key][0]["points"], "curve": 1.0, "soft": True, "tank": 0}]
        film.store.save(saved)
        self.studio.sleep()
        self.open("Path")
        entry = self.studio._studio.film.path
        self.assertEqual((len(entry["points"]), entry["even"], entry["look"], entry["rack"]), (3, False, 0, False))
        self.press("F6")
        self.assertAlmostEqual(self.replay_runs(12)[-1][1], 20.0, places=3)

    @with_paths
    def test_the_path_tab_fits_on_the_screen(self):
        self.make_path()
        for time in range(106, 120, 2):
            self.put(1.0, float(time))
        self.studio._studio.tank.choose(7)
        self.click("Look at tank")
        self.assertLess(self.window.height, 1100)

    @with_paths
    def test_one_point_is_not_a_path(self):
        self.open("Path")
        self.put(0.0, 100.0)
        self.press("F6")
        self.assertFalse(self.studio._studio.film.active)
        self.assertIn("two points", self.env["state"]["toasts"][-1])

    @with_paths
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

    @with_paths
    def test_long_lists_show_the_selected_point(self):
        self.open("Path")
        for i in range(12):
            self.put(float(i), 100.0 + i)
        self.control("12")
        self.assertLessEqual(self.window.height, 1000)

    # --- tanks ---

    def aims_at(self, camera, number, height=1.5):
        place = self.tanks[number].matrix.place
        way = [place[0] - camera._position.x, place[1] + height - camera._position.y, place[2] - camera._position.z]
        far = math.hypot(*way)
        yaw, pitch = camera._ypr.x, camera._ypr.y
        ahead = math.sin(yaw) * math.cos(pitch), -math.sin(pitch), math.cos(yaw) * math.cos(pitch)
        return math.degrees(math.acos(min(1.0, sum(a * b for a, b in zip(way, ahead)) / far))) < 0.2

    def test_t_locks_on_and_lets_go(self):
        self.open("Tank")
        self.studio.settings["others"] = True
        camera = self.camera_at(0.0, 3.0, 0.0, yaw=0.2)
        self.press("T")
        self.assertIn("IS-7", self.env["state"]["toasts"][-1])
        self.frames(1)
        self.assertTrue(self.aims_at(camera, 7))
        camera.move_delta_on_update = (0.2, 0.0, 0.0)  # flying on while it stays in the middle
        self.frames(1)
        camera.move_delta_on_update = None
        self.assertTrue(self.aims_at(camera, 7))
        self.assertGreater(camera._position.x, 5)
        self.press("T")
        before = camera._ypr.x
        self.tanks[7].matrix = self.Matrix(None, (90.0, 0.0, 0.0))
        self.frames(1)
        self.assertEqual(camera._ypr.x, before)
        self.camera_at(0.0, 3.0, 0.0, yaw=0.9)
        self.press("T")
        self.assertIn("point the camera", self.env["state"]["toasts"][-1])
        self.assertEqual(self.problems(), "")

    def test_t_finds_the_own_tank_from_anywhere(self):
        self.open("Tank")
        camera = self.camera_at(30.0, 3.0, -10.0, yaw=3.0)  # looking away, next to another tank
        self.press("T")
        self.assertEqual((self.studio._studio.tank.number, self.studio._studio.tank.mode), (7, "Look"))
        self.frames(3)
        self.assertTrue(self.aims_at(camera, 7))
        self.press("T")
        self.assertEqual(self.studio._studio.tank.mode, "")
        self.tanks.pop(7)
        self.press("T")
        self.assertIn("not here", self.env["state"]["toasts"][-1])
        self.assertEqual(self.studio._studio.tank.mode, "")
        self.assertEqual(self.problems(), "")

    def test_choosing_by_click_by_arrows_and_mine(self):
        self.open("Tank")
        with self.assertRaises(AssertionError):
            self.control("Mine")  # one tank, nothing to choose
        self.under_cursor = self.tanks[8]
        self.point(1500, 700)
        self.tick()
        self.down.add(LEFT_BUTTON)
        self.tick()
        self.down.discard(LEFT_BUTTON)
        self.tick()
        self.assertEqual(self.studio._studio.tank.number, 0)
        self.click("Other tanks too")
        tank = self.studio._studio.tank
        self.under_cursor = self.tanks[8]
        self.point(1500, 700)
        self.tick()
        self.down.add(LEFT_BUTTON)
        self.tick()
        self.down.discard(LEFT_BUTTON)
        self.tick()
        self.assertEqual(tank.number, 8)
        order = []
        for _ in range(3):
            self.click(">")
            order.append(tank.number)
        self.assertEqual(order, [7, 9, 8])  # our team first, and never the hidden one
        self.click("Mine")
        self.assertEqual(tank.number, 7)
        self.click("Aim height") if tank.mode else self.click("Lock on")
        self.assertEqual((tank.number, tank.mode), (7, "Look"))
        self.click(">")
        self.assertNotEqual(tank.number, 7)
        self.click("Other tanks too")  # and back to the own one
        self.assertEqual((tank.number, tank.mode), (7, "Look"))
        self.press("F4")
        self.assertIn('"others": false', (self.log.parent / "studio.json").read_text())
        self.assertEqual(self.problems(), "")

    def test_circling_keeps_the_distance_and_turns(self):
        self.open("Tank")
        camera = self.camera_at(0.0, 1.5, 30.0)
        tank = self.studio._studio.tank
        tank.choose(7)
        self.click("Circle")
        self.frames(0.5)
        self.assertAlmostEqual(tank.distance, 20.0, places=3)
        tank.spin = math.radians(45)
        self.frames(2)
        self.assertTrue(self.aims_at(camera, 7))
        self.assertAlmostEqual(math.dist((camera._position.x, camera._position.z), (0, 50)), 20.0, delta=0.1)
        self.assertAlmostEqual(math.degrees(tank.angle), 90.0, delta=1.5)
        camera.move_delta_on_update = (0.2, 0.0, 0.0)  # forwards now, so closer
        self.frames(0.5)
        self.assertLess(tank.distance, 17)

    def test_attached_camera_goes_where_the_tank_goes(self):
        self.open("Tank")
        camera = self.camera_at(0.0, 2.0, 47.0)
        self.studio._studio.tank.choose(7)
        self.click("Attach")
        self.frames(0.1)
        self.tanks[7].matrix = self.Matrix(None, (10.0, 1.0, 50.0), math.pi / 2)
        self.frames(0.1)
        self.assertAlmostEqual(camera._position.x, 7.0, places=5)  # still 3 m behind it
        self.assertAlmostEqual(camera._position.y, 3.0, places=5)
        self.assertAlmostEqual(camera._position.z, 50.0, places=5)
        self.assertAlmostEqual(camera._ypr.x, math.pi / 2, places=5)
        self.click("Turret")
        self.frames(0.1)
        self.turret_yaw = 0.5
        self.frames(0.1)
        self.assertAlmostEqual(camera._ypr.x, math.pi / 2 + 0.5, places=5)
        hidden = self.tanks.pop(7)
        self.frames(0.1)
        hidden.matrix = self.Matrix(None, (500.0, 0.0, 0.0))
        self.tanks[7] = hidden  # seen again somewhere else: no leap across the map
        self.frames(0.1)
        self.assertLess(camera._position.x, 20)
        self.assertEqual(self.problems(), "")

    @with_paths
    def test_a_path_can_move_with_a_tank(self):
        self.mod._clock = lambda: self.now
        self.open("Tank")
        self.studio._studio.tank.choose(7)
        self.click("Path")
        self.click("Move with the chosen tank")
        self.put(-5.0, 100.0)
        self.put(5.0, 104.0)
        self.tanks[7].matrix = self.Matrix(None, (200.0, 0.0, 50.0))  # 200 m further on
        self.press("F6")
        places = [x for time, x, _, _ in self.replay_runs(8) if time >= 100.0]
        self.assertAlmostEqual(min(places), 195.0, places=3)
        self.assertAlmostEqual(places[-1], 205.0, places=3)
        self.assertEqual(self.problems(), "")

    @with_paths
    def test_missing_path_tank_cancels_clean_playback_and_returns_the_hud(self):
        self.mod._clock = lambda: self.now
        self.open("Tank")
        self.studio._studio.tank.choose(7)
        self.click("Path")
        self.click("Move with the chosen tank")
        self.put(1.0, 10.0)
        self.put(2.0, 20.0)
        self.tanks.pop(7)
        self.press("F7")
        self.replay_runs(4.0)
        self.assertFalse(self.studio._studio.film.active)
        self.assertTrue(self.env["state"]["hud_visible"])
        self.assertIsNotNone(self.window)
        self.assertTrue(any("unavailable at the start" in s for s in self.env["state"]["toasts"]))

    def engine(self, number):
        """The sound of one tank, with a separate object for its tracks (0) and its engine (1)."""
        sounds = {0: SimpleNamespace(volume=1.0), 1: SimpleNamespace(volume=1.0)}
        audition = mock.Mock(getSoundObject=sounds.get, sounds=sounds)
        self.tanks[number].appearance.engineAudition = audition
        self.tanks[number].typeDescriptor = SimpleNamespace(
            turret=SimpleNamespace(turretRotatorSoundManual="tur_mech_trav", rotationSpeed=0.5, weight=9000.0))
        return audition

    def volumes(self, audition):
        return [round(sound.volume, 2) for sound in audition.sounds.values()]

    def listen(self, seconds=2.0, speed=0.0, number=7):
        """Let the sounds settle while the tank drives on and the camera rides along."""
        camera, vector = self.env["video_cam"], sys.modules["Math"].Vector3
        for _ in range(int(round(seconds / 0.11))):
            x, y, z = self.tanks[number].matrix.place
            step = speed * 0.11 * self.replay._BattleReplay__replayCtrl.playbackSpeed
            self.tanks[number].matrix.place = (x + step, y, z)
            place = camera._position
            camera._position = vector(place.x + step, place.y, place.z)
            self.tick(0.11)

    def test_the_audio_tab_has_the_games_own_volumes(self):
        audition = self.engine(7)
        self.open("Audio")
        self.camera_at(0.0, 2.5, 50.0)  # inside the tank
        self.frames(1.0)
        audition.onCameraChanged.assert_not_called()
        self.assertEqual(self.turret_sounds, [])
        labels = [part.text for part in self.window.parts if hasattr(part, "text")]
        self.assertNotIn("Reset audio", labels)
        self.assertNotIn("Sounds from inside the tank", labels)
        for name, key in (("Everything", "master"), ("Vehicles", "vehicles"), ("Effects", "effects"), ("Ambience", "ambient"),
                          ("Voice", "voice"), ("Music", "music"), ("Interface", "gui")):
            self.click(name, 0.0)
            self.assertEqual(self.game_volume[key], 0.0, name)
            slider = self.control(name)
            self.point(self.window.x + slider.bar + 5, self.window.y + slider.y + slider.height / 2)
            self.down.add(self.env["keys"].KEY_RIGHTMOUSE)
            self.tick()
            self.down.clear()
            self.down.add(CTRL)
            self.tick()
            self.assertEqual(self.game_volume[key], 0.8, name)  # back to what the replay found
        self.assertEqual(self.problems(), "")

    @with_tank_audio
    def test_tank_audio_and_ground_rumble_never_share_a_frame(self):
        """Both loop over every tank; on one frame together they made a microstutter every 0.1 s."""
        self.open("Tank")
        self.camera_at(4.5, 0.8, 50.0)
        studio, ran = self.studio._studio, []
        for name in ("update_tank_audio", "update_rumble"):
            real = getattr(studio, name)
            setattr(studio, name, lambda real=real, name=name: (ran.append((self.now, name)), real()))
        self.frames(2.0)
        frames = {}
        for when, name in ran:
            frames.setdefault(when, set()).add(name)
        self.assertTrue(all(len(names) == 1 for names in frames.values()), frames)
        for name in ("update_tank_audio", "update_rumble"):
            self.assertTrue(14 <= sum(1 for _, n in ran if n == name) <= 21, ran)
        self.assertEqual(self.problems(), "")

    @with_tank_audio
    def test_interior_tank_audio_follows_distance_and_releases_on_rewind(self):
        self.open("Tank")
        audition = self.engine(7)
        self.camera_at(4.7, 0.8, 50.0)  # the hull ends at 1.6: 3.1 m away
        self.tick(0.11)
        audition.onCameraChanged.assert_not_called()
        self.camera_at(4.5, 0.8, 50.0)
        self.tick(0.11)
        audition.onCameraChanged.assert_called_once_with("sniper", 7)
        self.assertTrue(1.0 < self.volumes(audition)[1] < 4.0)  # it comes in softly
        self.camera_at(5.2, 0.8, 50.0)  # a little further keeps it
        self.tick(0.11)
        audition.onCameraChanged.assert_called_once()
        self.camera_at(5.5, 0.8, 50.0)
        self.tick(0.11)
        audition.onCameraChanged.assert_called_with("video", 0)
        tracks, engine = self.volumes(audition)  # outside now, one of the tanks nearby
        self.assertTrue(1.0 < engine < tracks < 3.0, (tracks, engine))
        self.camera_at(3.0, 0.8, 50.0)
        self.tick(0.11)
        audition.onCameraChanged.assert_called_with("sniper", 7)
        events = self.env["replay_events"]
        events.onTimeWarpStart.fire()
        audition.onCameraChanged.assert_called_with("video", 0)
        self.assertEqual(self.volumes(audition), [1.0, 1.0])
        events.onTimeWarpFinish.fire()
        audition.onCameraChanged.assert_called_with("sniper", 7)
        self.click("Audio")
        self.click("Sounds from inside the tank")
        audition.onCameraChanged.assert_called_with("video", 0)
        self.assertEqual(self.volumes(audition), [1.0, 1.0])
        self.assertEqual(self.problems(), "")

    @with_tank_audio
    def test_cupola_engine_grows_louder_when_driving_even_at_max_idle(self):
        audition = self.engine(7)
        other = self.engine(8)
        self.open("Audio")
        studio = self.studio._studio
        studio.tank.mode, studio.tank.number = "Cupola", 7
        self.studio.settings["others"] = True
        self.camera_at(30.0, 2.5, 0.0)
        self.listen()
        self.assertAlmostEqual(self.volumes(audition)[1], 1.95)
        other.onCameraChanged.assert_not_called()
        self.studio.settings.update(engine=2.0, idle=2.0)
        self.listen()
        idle = self.volumes(audition)[1]
        self.assertAlmostEqual(idle, 7.8)
        self.listen(2.0, speed=10.0)
        self.assertAlmostEqual(self.volumes(audition)[1], 9.6, places=2)
        studio.tank.mode = ""
        self.listen()
        self.assertEqual(self.volumes(audition)[1], 1.0)

    @with_tank_audio
    def test_a_standing_tank_keeps_an_audible_engine(self):
        audition = self.engine(7)
        self.open("Audio")
        self.camera_at(0.0, 2.5, 50.0)
        self.listen()
        self.assertEqual(self.volumes(audition), [8.0, 6.0])  # at rest
        self.listen(0.5, speed=10.0)
        self.assertLess(self.volumes(audition)[1], 2.5)  # the drive is loud by itself, so the lift goes at once
        self.listen(3.0, speed=10.0)
        self.assertEqual(self.volumes(audition), [4.0, 1.5])
        self.replay._BattleReplay__replayCtrl.playbackSpeed = 0.1
        self.listen(3.0, speed=10.0)
        self.assertEqual(self.volumes(audition), [4.0, 1.5])  # slow motion is not standing still
        self.studio._studio.time.pause(True)
        self.listen(1.0)
        self.assertEqual(self.volumes(audition), [4.0, 1.5])  # and neither is a pause
        self.studio._studio.time.pause(False)
        self.replay._BattleReplay__replayCtrl.playbackSpeed = 1.0
        self.listen(0.33)
        self.assertLess(self.volumes(audition)[1], 4.0)  # back little by little
        self.listen(5.0)
        self.assertEqual(self.volumes(audition), [8.0, 6.0])
        self.click("Engine at idle", 0.0)
        self.tick(0.11)
        self.assertTrue(0.0 < self.volumes(audition)[1] < 6.0)
        self.frames(0.5)
        self.assertEqual(self.volumes(audition)[1], 0.0)
        self.click("Engine at idle", 1.0)
        self.click("Engine", 1.0)
        self.frames(0.7)
        self.assertEqual(self.volumes(audition)[1], 16.0)  # the game takes no more
        self.assertEqual(self.problems(), "")

    @with_tank_audio
    def test_turret_is_loud_and_follows_its_turning_speed(self):
        self.engine(7)
        self.open("Tank")
        self.camera_at(0.0, 2.5, 50.0)
        control = self.replay._BattleReplay__replayCtrl

        def turn(rate, seconds=2.0):
            for _ in range(int(seconds / 0.05)):
                self.turret_yaw += rate * 0.05 * control.playbackSpeed
                self.tick(0.05)
            return self.turret_sounds[0].rtpc["RTPC_ext_turret_speed"]
        self.assertEqual(turn(0.0), 0.0)
        first, second = self.turret_sounds
        self.assertEqual((first.playing, first.volume), (["tur_mech_trav"], 16.0))
        self.assertEqual((second.playing, second.volume), (["tur_mech_trav"], 0.0))
        self.assertEqual((first.rtpc["RTPC_ext_turret_weight"], first.rtpc["RTPC_ext_turret_damaged"]), (9.0, 0.0))
        self.assertAlmostEqual(turn(0.5), 1.0, delta=0.03)  # as fast as it can
        self.assertAlmostEqual(turn(-0.05), 0.4, delta=0.03)  # a tenth of that, either way, and still well heard
        self.assertAlmostEqual(turn(3.0), 1.0, delta=0.01)
        control.playbackSpeed = 0.1
        self.assertAlmostEqual(turn(0.5), 1.0, delta=0.03)  # the same in slow motion
        self.studio._studio.time.pause(True)
        self.assertEqual(turn(0.0), 0.0)
        self.studio._studio.time.pause(False)
        self.camera_at(30.0, 2.5, 50.0)
        self.tick(0.11)
        self.assertEqual((first.playing, second.playing), ([], []))
        self.assertEqual(len(self.turret_sounds), 2)
        self.assertEqual(self.problems(), "")

    @with_tank_audio
    def test_audio_tab_sets_the_sounds_while_they_play(self):
        audition = self.engine(7)
        self.open("Audio")
        status = lambda: self.studio._studio.audio_status.text  # noqa: E731
        self.assertEqual("You hear 1 nearby tank", status())  # 50 m away
        self.click("Nearby range", 0.0)
        self.tick(0.11)
        self.tick()
        self.assertIn("within 3.0 m of your tank", status())
        self.camera_at(3.0, 0.8, 50.0)
        self.tick(0.11)
        self.tick()
        self.assertIn("IS-7", status())
        self.click("Turret turning", 1.0)
        self.click("Tracks", 0.0)
        self.click("Engine", 0.75)
        self.listen(1.5)
        self.tick()
        self.assertEqual([sound.volume for sound in self.turret_sounds], [16.0, 16.0])
        tracks, engine = self.volumes(audition)
        self.assertEqual(tracks, 0.0)
        self.assertAlmostEqual(engine, 9.0, delta=0.1)
        self.click("Engine", 0.51)  # the middle holds on to 100%
        self.assertEqual(self.studio.settings["engine"], 1.0)
        self.click("Heard from", 1.0)
        self.camera_at(16.0, 0.8, 50.0)  # 14.4 m
        self.tick(0.11)
        self.tick()
        self.assertIn("IS-7", status())
        self.press("F4")
        saved = json.loads((self.log.parent / "studio.json").read_text())
        self.assertEqual((saved["turret"], saved["tracks"], saved["engine"], saved["heard"]), (2.0, 0.0, 1.0, 15.0))
        self.press("F4")
        self.click("Reset audio")
        self.assertEqual([self.studio.settings[name] for name in ("turret", "tracks", "engine", "heard", "nearby_range")],
                         [1.0, 1.0, 1.0, 3.0, 55.0])
        self.assertIsNone(self.studio._studio.tank_audio.audition)  # 3 m again
        self.click("Sounds from inside the tank")
        self.assertIn("Off", status())
        self.tanks[7].health = 0
        self.click("Sounds from inside the tank")
        self.assertIn("destroyed", status())
        self.assertEqual(self.problems(), "")

    @with_tank_audio
    def test_only_the_own_tank_is_heard_from_the_inside(self):
        mine, other = self.engine(7), self.engine(8)
        self.open("Audio")
        self.camera_at(30.0, 2.5, 0.0)  # on top of another one
        self.tick(0.11)
        other.onCameraChanged.assert_not_called()
        mine.onCameraChanged.assert_not_called()
        self.frames(0.1)
        self.assertGreater(self.volumes(other)[0], 2.0)  # its outside sounds, lifted
        self.assertEqual([sound.name for sound in self.turret_sounds], ["wotgim_near_turret_8_0"])
        self.assertEqual(self.problems(), "")

    @with_tank_audio
    def test_turret_sound_failure_keeps_the_interior_sound(self):
        audition = self.engine(7)
        self.open("Tank")
        with mock.patch.object(sys.modules["SoundGroups"].g_instance, "WWgetSoundObject", side_effect=TypeError("no")):
            self.camera_at(2.0, 0.8, 50.0)
            for _ in range(20):
                self.tick(0.11)
        audition.onCameraChanged.assert_called_once_with("sniper", 7)
        self.assertEqual(self.volumes(audition), [8.0, 6.0])
        self.assertEqual(self.problems().count("TypeError"), 1)

    @with_tank_audio
    def test_interior_audio_follows_the_nearest_tank_without_choosing_one(self):
        self.studio.settings["others"] = True
        mine, other = self.engine(7), self.engine(8)
        self.tanks[8].matrix = self.Matrix(None, (8.0, 0.0, 50.0))  # hulls 4.8 m apart
        self.env["video_cam"]._update()  # only the free camera, the window was never opened
        self.assertIsNone(self.window)
        self.assertEqual((self.studio._studio.tank.mode, self.studio._studio.tank.number), ("", 0))
        self.camera_at(3.6, 0.8, 50.0)
        self.tick(0.11)
        mine.onCameraChanged.assert_called_once_with("sniper", 7)
        other.onCameraChanged.assert_not_called()
        self.camera_at(4.2, 0.8, 50.0)  # just past the middle: no change yet
        self.tick(0.11)
        other.onCameraChanged.assert_not_called()
        self.camera_at(5.0, 0.8, 50.0)
        self.tick(0.11)
        mine.onCameraChanged.assert_called_with("video", 0)
        other.onCameraChanged.assert_called_once_with("sniper", 8)
        self.assertTrue(1.0 < self.volumes(mine)[1] < 2.0)  # outside, 3.4 m away
        self.assertGreater(self.volumes(other)[1], 2.0)
        self.tanks[8].health = 0  # destroyed: the other one is 2.9 m away
        self.camera_at(4.5, 0.8, 50.0)
        self.tick(0.11)
        mine.onCameraChanged.assert_called_with("sniper", 7)
        self.assertEqual(self.problems(), "")

    @with_tank_audio
    def test_nearby_tanks_are_lifted_by_distance_and_given_back(self):
        mine, near, far = self.engine(7), self.engine(8), self.engine(9)
        self.tanks[8].matrix = self.Matrix(None, (0.0, 0.0, 70.0))
        self.tanks[9].matrix = self.Matrix(None, (0.0, 0.0, 95.0))
        self.open("Audio")
        self.camera_at(3.0, 0.8, 50.0)  # inside our own tank
        self.listen(1.0)
        mine.onCameraChanged.assert_called_once_with("sniper", 7)
        near.onCameraChanged.assert_not_called()
        far.onCameraChanged.assert_not_called()
        close, distant = self.volumes(near), self.volumes(far)
        self.assertTrue(1.0 < distant[0] < close[0] < 3.0, (close, distant))  # 16.8 and 41.8 m from their armour
        self.assertTrue(1.0 < distant[1] < close[1] < 2.0, (close, distant))
        self.studio._studio.tick()
        self.assertEqual(self.studio._studio.audio_status.text, "You hear IS-7  me  + 2 nearby tanks")
        turrets = [sound.name for sound in self.turret_sounds]
        self.assertEqual(turrets, ["wotgim_turret_7_0", "wotgim_turret_7_1", "wotgim_near_turret_8_0"])  # 9 is too far
        self.click("Nearby tanks", 0.0)  # 0% silences them by how near they are
        self.listen(1.0)
        self.assertTrue(self.volumes(near)[0] < self.volumes(far)[0] < 1.0)
        self.click("Nearby tanks", 0.5)
        self.click("Nearby range", motion_scale(30.0))
        self.listen(1.0)
        self.assertEqual(self.volumes(far), [1.0, 1.0])  # out of range
        self.assertGreater(self.volumes(near)[0], 1.0)
        self.env["replay_events"].onTimeWarpStart.fire()
        for audition in (mine, near, far):
            self.assertEqual(self.volumes(audition), [1.0, 1.0])
        self.assertTrue(all(sound.playing == [] for sound in self.turret_sounds))
        self.env["replay_events"].onTimeWarpFinish.fire()
        self.listen(0.5)
        self.assertGreater(self.volumes(near)[0], 1.0)
        self.click("Sounds from inside the tank")
        for audition in (mine, near, far):
            self.assertEqual(self.volumes(audition), [1.0, 1.0])
        self.assertEqual(self.problems(), "")

    @with_tank_audio
    def test_nearby_tank_that_leaves_or_dies_is_dropped_quietly(self):
        self.engine(7)
        near = self.engine(8)
        self.tanks[8].matrix = self.Matrix(None, (0.0, 0.0, 60.0))
        self.open("Audio")
        self.camera_at(3.0, 0.8, 50.0)
        self.listen(0.5)
        self.assertGreater(self.volumes(near)[0], 1.0)
        self.tanks[8].health = 0
        self.listen(0.3)
        self.assertEqual(self.volumes(near), [1.0, 1.0])
        self.assertEqual(self.turret_sounds[-1].playing, [])
        del self.tanks[8].health
        self.listen(0.3)
        self.assertGreater(self.volumes(near)[0], 1.0)
        near.__bool__ = mock.Mock(return_value=False)  # the game took it away in the middle of a frame
        self.tanks.pop(8)
        self.listen(0.3)
        self.assertEqual(self.studio._studio.tank_audio.nearby, {})
        self.assertEqual(self.problems(), "")

    @with_tank_audio
    def test_nearby_lift_falls_off_smoothly_and_ends_at_the_range(self):
        rolloff = sys.modules["gui.mods.wotgim_studio.tank"].rolloff
        self.assertEqual(rolloff(0.0, 55.0), 1.0)
        self.assertAlmostEqual(rolloff(12.0, 55.0), 0.5)
        shares = [rolloff(metres * 0.5, 55.0) for metres in range(0, 112)]
        self.assertTrue(all(a >= b for a, b in zip(shares, shares[1:])))
        self.assertTrue(all(a - b < 0.04 for a, b in zip(shares, shares[1:])))  # no step, not even at the edge
        self.assertEqual((rolloff(55.0, 55.0), rolloff(80.0, 55.0)), (0.0, 0.0))

    @with_tank_audio
    def test_only_the_nearest_tanks_are_lifted(self):
        auditions = [self.engine(number) for number in (7, 8, 9)]
        self.tanks[8].matrix = self.Matrix(None, (0.0, 0.0, 60.0))
        self.tanks[9].matrix = self.Matrix(None, (0.0, 0.0, 75.0))
        tank = sys.modules["gui.mods.wotgim_studio.tank"]
        self.open("Audio")
        with mock.patch.object(tank, "NEARBY_COUNT", 1), mock.patch.object(tank, "NEARBY_TURRETS", 0):
            self.camera_at(0.0, 0.8, 30.0)  # 18.4, 28.4 and 43.4 m from their armour
            self.listen(0.5)
        self.assertGreater(self.volumes(auditions[0])[0], 1.0)
        self.assertEqual(self.volumes(auditions[1]), [1.0, 1.0])
        self.assertEqual(self.volumes(auditions[2]), [1.0, 1.0])
        self.assertEqual(self.turret_sounds, [])

    def test_cupola_seat_can_be_moved_and_stays_on_the_turret(self):
        self.open("Tank")
        camera, vector = self.env["video_cam"], sys.modules["Math"].Vector3
        self.click("Cupola")
        self.frames(0.1)
        hatch = camera._position

        def fly(x, y, z, roll=0.0):
            """One frame in which the player flies and rolls."""
            before = [vector(*(getattr(v, a) for a in "xyz")) for v in (camera._position, camera._ypr)]
            camera._position = vector(before[0].x + x, before[0].y + y, before[0].z + z)
            camera._ypr = vector(before[1].x, before[1].y, before[1].z + roll)
            self.now += 0.02
            self.studio.steady(camera, before, 0.02)
        fly(1.0, 2.0, 0.0)
        moved = camera._position
        self.assertAlmostEqual(moved.x - hatch.x, 0.3, places=5)  # slower than free flight
        self.assertAlmostEqual(moved.y - hatch.y, 0.6, places=5)
        self.frames(0.5)
        self.assertAlmostEqual(camera._position.x, moved.x, places=5)  # it stays there

        self.turret_yaw = math.pi / 2
        self.tanks[7].matrix = self.Matrix(None, (100.0, 0.0, 50.0))
        self.frames(0.1)
        part, offset = sys.modules["gui.mods.wotgim_studio.tank"].detect_cupola(self.tanks[7])
        turn = math.pi / 2 if part == "Turret" else 0.0
        x, z = offset[0] + 0.3, offset[2]
        self.assertAlmostEqual(camera._position.x, 100.0 + x * math.cos(turn) + z * math.sin(turn), places=4)
        self.assertAlmostEqual(camera._position.z, 50.0 + z * math.cos(turn) - x * math.sin(turn), places=4)

        fly(0.0, 0.0, 0.0, roll=0.2)
        self.frames(0.2)
        self.assertAlmostEqual(camera._ypr.z, 0.2, places=5)
        self.click("Back to the hatch")
        self.frames(0.1)
        self.assertAlmostEqual(camera._position.y, hatch.y, places=4)
        self.click("Face forward")
        self.frames(0.1)
        self.assertAlmostEqual(camera._ypr.z, 0.0, places=5)
        self.assertEqual(self.problems(), "")

    def test_oscillating_turret_carries_the_cupola_and_attach_with_the_gun(self):
        tank_mod = sys.modules["gui.mods.wotgim_studio.tank"]
        tank_mod.clear_cache()
        found = self.tanks[7]
        found.typeDescriptor = SimpleNamespace(
            turret=SimpleNamespace(name="FL", tags=frozenset(["oscillating"]), materials={}, gunPosition=(0.0, 0.5, 0.2)),
            gun=SimpleNamespace(materials={}))
        boxes = {2: ((-1.0, 0.0, -1.5), (1.0, 0.6, 1.2)), 3: ((-1.0, -0.3, -1.6), (1.0, 0.8, 5.0))}
        seen = []
        found.appearance.collisions = SimpleNamespace(
            getBoundingBox=boxes.get, collideLocal=lambda idx, start, _end: seen.append((idx, start.z)))
        self.assertEqual(tank_mod.detect_cupola(found)[0], "Gun")
        self.assertEqual({idx for idx, _ in seen}, {3})
        self.assertLess(max(z for _, z in seen), 1.0)  # the barrel is left out

        lift = [0.0]
        aiming = sys.modules["AvatarInputHandler"].AimingSystems
        aiming.getGunMatrixProvider = lambda _kind, turret, _gun: self.Matrix(
            None, (turret.place[0], turret.place[1] + lift[0], turret.place[2]))
        self.open("Tank")
        camera = self.camera_at(0.0, 2.0, 50.0)
        for mode in ("Cupola", "Attach"):
            self.click(mode)
            if mode == "Attach":
                self.studio._studio.tank.part = "Turret"
            self.frames(0.1)
            before = float(camera._position.y)
            lift[0] += 0.4
            self.frames(0.1)
            self.assertAlmostEqual(camera._position.y, before + 0.4, places=4)
        self.assertEqual(self.problems(), "")

    def test_cupola_ignores_rendered_node_jitter(self):
        found = self.tanks[7]
        rendered = self.Matrix(None, (0.0, 0.0, 50.0))
        found.appearance.compoundModel = SimpleNamespace(node=lambda name: rendered)
        self.open("Tank")
        camera = self.camera_at(0.0, 0.0, 50.0)
        self.click("Cupola")
        self.click("Keep the horizon level")
        self.frames(0.1)
        x, y, z = float(camera._position.x), float(camera._position.y), float(camera._position.z)
        pitch, roll = float(camera._ypr.y), float(camera._ypr.z)
        rendered.place = (0.0, 0.3, 50.2)
        rendered.pitch, rendered.roll = 0.22, -0.15
        self.frames(0.02)
        self.assertAlmostEqual(camera._position.x, x)
        self.assertAlmostEqual(camera._position.y, y)
        self.assertAlmostEqual(camera._position.z, z)
        self.assertAlmostEqual(camera._ypr.y, pitch)
        self.assertAlmostEqual(camera._ypr.z, roll)

    def test_cupola_rolls_with_the_tank_only_when_asked(self):
        self.open("Tank")
        camera = self.env["video_cam"]
        self.click("Cupola")
        self.tanks[7].matrix.roll = 0.15
        part_matrix = sys.modules["gui.mods.wotgim_studio.tank"].part_matrix

        def leaning(found, part="Hull"):
            place = part_matrix(found, part)
            place.roll = 0.15
            return place
        with mock.patch.object(sys.modules["gui.mods.wotgim_studio.tank"], "part_matrix", leaning):
            self.frames(0.1)
            self.assertAlmostEqual(camera._ypr.z, 0.0)
            self.click("Keep the horizon level")
            self.frames(0.5)
            self.assertAlmostEqual(camera._ypr.z, 0.15, places=5)
            self.click("Keep the horizon level")
            self.frames(0.5)
            self.assertAlmostEqual(camera._ypr.z, 0.0, places=5)

    def test_destroyed_tank_retains_attachment_when_rewound(self):
        self.open("Tank")
        camera = self.camera_at(0.0, 2.0, 47.0)
        self.click("Attach")
        self.frames(0.1)
        target = self.tanks[7]
        target.health = 0
        target.matrix = self.Matrix(None, (200.0, 0.0, 50.0))
        self.env["aih"].ctrlModeName = "arcade"
        self.frames(0.1)
        self.assertEqual(self.env["aih"].ctrlModeName, "video")
        self.assertEqual(tuple(camera._position), (0.0, 2.0, 47.0))
        self.assertIn("destroyed", self.studio._studio.tank_status.text)
        self.env["replay_events"].onTimeWarpStart.fire()
        target.health = 100
        target.matrix = self.Matrix(None, (20.0, 0.0, 50.0))
        self.env["replay_events"].onTimeWarpFinish.fire()
        self.frames(0.1)
        self.assertEqual(tuple(camera._position), (20.0, 2.0, 47.0))
        tank = self.studio._studio.tank
        self.assertEqual((tank.mode, tank.number), ("Ride", 7))
        self.assertEqual(self.problems(), "")

    def test_blur_can_focus_on_the_tank(self):
        self.open("Look")
        self.env["bw"].camera = lambda: SimpleNamespace(invViewMatrix=self.Matrix(None, (0.0, 1.5, 10.0)))
        self.click("Blur")
        self.click("On tank")
        for _ in range(100):
            self.tick()
        self.assertAlmostEqual(self.studio._studio.look["focus"], 40.0, places=3)  # no choice: our own
        self.studio._studio.tank.choose(8)
        for _ in range(100):
            self.tick()
        self.assertAlmostEqual(self.studio._studio.look["focus"], math.hypot(30, 10), places=3)
        self.tanks.clear()
        self.tick()
        self.assertEqual(self.problems(), "")

    def test_cupola_detection_tiers_and_first_person_tracking(self):
        tank_mod = sys.modules["gui.mods.wotgim_studio.tank"]
        tank_mod.clear_cache()

        class _Cols:
            def __init__(self, hits):
                self.hits = hits

            def getBoundingBox(self, _idx):
                return ((-1.2, 0.0, -1.5), (1.2, 1.2, 1.4))

            def collideLocal(self, _idx, start, _end):
                key = (round(start.x, 1), round(start.z, 1))
                return self.hits.get(key)

        # Tier 1: surveyingDevice matKind
        survey_mat = SimpleNamespace(extra=SimpleNamespace(name="surveyingDevice"), name="")
        veh_t1 = SimpleNamespace(
            id=77,
            typeDescriptor=SimpleNamespace(turret=SimpleNamespace(name="T1", tags=(), materials={9: survey_mat})),
            appearance=SimpleNamespace(collisions=_Cols({(0.0, -0.1): (0.4, 0, 9)})),
        )
        part1, pos1 = tank_mod.detect_cupola(veh_t1)
        self.assertEqual(part1, "Turret")
        self.assertGreater(pos1[1], 1.2)

        # Tier 2: roof cluster (rejecting single-ray antenna spike)
        tank_mod.clear_cache()

        class _ColsT2:
            def getBoundingBox(self, _idx):
                return ((-1.2, 0.0, -1.5), (1.2, 1.2, 1.4))

            def collideLocal(self, _idx, start, _end):
                if start.x < -0.9 and start.z < -1.1:
                    return (0.05, 0, 1)  # single antenna spike
                if -0.05 <= start.x <= 0.35 and -0.2 <= start.z <= 0.15:
                    return (0.5, 0, 1)   # solid cupola roof cluster
                return None

        veh_t2 = SimpleNamespace(
            id=78,
            typeDescriptor=SimpleNamespace(turret=SimpleNamespace(name="T2", tags=(), materials={})),
            appearance=SimpleNamespace(collisions=_ColsT2()),
        )
        cols = veh_t2.appearance.collisions
        with mock.patch.object(cols, "collideLocal", wraps=cols.collideLocal) as rays:
            part2, pos2 = tank_mod.detect_cupola(veh_t2)
            self.assertEqual(rays.call_count, 34)
            tank_mod.detect_cupola(veh_t2)
            self.assertEqual(rays.call_count, 34)
        self.assertEqual(part2, "Turret")
        self.assertGreater(pos2[0], 0.05)

        # Tier 3: turretless hull fallback
        tank_mod.clear_cache()
        veh_t3 = SimpleNamespace(
            id=79,
            typeDescriptor=SimpleNamespace(turret=SimpleNamespace(name="T3", tags=("turretless",), materials={})),
            appearance=SimpleNamespace(),
        )
        part3, _ = tank_mod.detect_cupola(veh_t3)
        self.assertEqual(part3, "Hull")

        # Cupola 1st-person mode tracks tank & Face forward resets yaw
        self.open("Tank")
        self.click("Cupola")
        self.assertEqual(self.studio._studio.tank.mode, "Cupola")
        self.frames(0.1)
        self.assertEqual(self.studio._studio.tank.cupola_part, "Hull")
        self.click("Eye height", 0.0)
        self.assertAlmostEqual(self.studio._studio.tank.cupola_height, -2.0, places=5)
        cam = self.studio._studio.camera()
        self.studio._studio.tank.reset_cupola_view(cam)
        self.assertAlmostEqual(cam._ypr.y, 0.0, places=5)

    def test_each_projectile_in_a_burst_kicks_the_mounted_camera(self):
        self.open("Tank")
        cam = self.camera_at(0, 0, 0)
        self.click("Attach")
        vector = sys.modules["Math"].Vector3
        muzzle, velocity = vector(0, 0, 2), vector(0, 0, 900)
        for shot in (10, 11, 12):
            self.assertEqual(self.projectile_mover.add(shot, None, 0, 0, muzzle, velocity, muzzle, 1000, 0, 120, 7), shot)
            self.frames(0.08)
            turn, place = cam.view_provider_calls[-1]
            self.assertLess(turn.y, -0.02)
            self.assertLess(place.z, -0.05)
            self.frames(0.92)
        self.replay.isTimeWarpInProgress = True
        impulse = self.studio._studio.impulse
        impulse.clear()
        self.projectile_mover.add(13, None, 0, 0, muzzle, velocity, muzzle, 1000, 0, 120, 7)
        self.assertTrue(impulse.idle)

    def test_shot_and_hit_impulse_reactions(self):
        self.open("Camera")
        cam = self.studio._studio.camera()
        base_pos = (cam._position.x, cam._position.y, cam._position.z)
        self.studio.on_shot(1, (0.0, 1.5, 45.0), (0.0, 0.0, 1.0), 120.0)
        self.studio.on_hit(1, (0.0, 1.5, 42.0), (0.0, 0.0, 1.0), 120.0)
        self.assertFalse(self.studio._studio.impulse.idle)
        self.tick(0.05)
        cam._update()
        # Base camera position never drifts
        self.assertEqual((cam._position.x, cam._position.y, cam._position.z), base_pos)

    def shown_offset(self):
        camera = self.env["video_cam"]
        turn, place = camera.view_provider_calls[-1]
        return [getattr(place, axis) - getattr(camera._position, axis) for axis in "xyz"] + [
            getattr(turn, axis) - getattr(camera._ypr, axis) for axis in "xyz"]

    def assertSameMovement(self, first, second):
        self.assertGreater(max(map(abs, first)), 0.002)
        for a, b in zip(first, second):  # the sound arrives on a whole frame, up to 0.02 s apart
            self.assertAlmostEqual(a, b, delta=0.2 * max(map(abs, first)))

    def test_a_distant_shot_shakes_the_camera_in_replay_time(self):
        self.open("Camera")
        self.camera_at(0.0, 0.0, 0.0)
        control = self.replay._BattleReplay__replayCtrl
        offsets = []
        for speed in (1.0, 0.1):
            self.studio._studio.impulse.clear()
            control.playbackSpeed = speed
            self.studio.on_shot(8, (0.0, 0.0, 60.0), (0.0, 0.0, -1.0), 150.0)
            self.frames(0.14 / speed)  # the sound needs 0.17 s of the replay
            self.assertEqual(max(map(abs, self.shown_offset())), 0.0)
            self.frames(0.1 / speed)
            offsets.append(self.shown_offset())
        self.assertSameMovement(*offsets)

    def test_shot_reaction_stands_still_with_the_world(self):
        self.open("Camera")
        self.camera_at(0.0, 0.0, 0.0)
        control = self.replay._BattleReplay__replayCtrl
        self.studio.on_shot(8, (0.0, 0.0, 5.0), (0.0, 0.0, -1.0), 120.0)
        self.frames(0.06)
        before = self.shown_offset()
        self.assertGreater(max(map(abs, before)), 0.002)
        self.studio._studio.time.pause(True)
        self.frames(1.0)
        self.assertEqual(self.shown_offset(), before)
        self.studio._studio.time.pause(False)
        control.playbackSpeed = 0.0  # how a path stops the world
        self.frames(1.0)
        self.assertEqual(self.shown_offset(), before)
        control.playbackSpeed = 1.0
        self.frames(3.0)
        self.assertLess(max(map(abs, self.shown_offset())), 0.0001)

    def test_tank_movement_is_as_strong_in_slow_motion(self):
        self.open("Tank")
        self.camera_at(0.0, 2.0, 47.0)
        self.click("Attach")
        self.studio.settings["motion"] = 1.0
        control, peaks = self.replay._BattleReplay__replayCtrl, []
        for speed in (1.0, 0.1):
            control.playbackSpeed = speed
            self.studio._studio.tank_motion.clear()
            peak = 0.0
            for frame in range(int(100 / speed)):
                second = frame * 0.02 * speed
                matrix = self.Matrix(None, (0.0, 0.0, 50.0 + 8.0 * second))
                matrix.pitch = 0.05 * math.sin(6.0 * second)
                self.tanks[7].matrix = matrix
                with mock.patch.object(self.studio._studio.tank, "reaction_pose",
                                       lambda _number: (7, matrix.place, (0.0, matrix.pitch, 0.0))):  # noqa: B023
                    self.frames(0.02)
                peak = max(peak, abs(self.shown_offset()[4]))
            peaks.append(peak)
        self.assertGreater(peaks[0], 0.002)
        self.assertAlmostEqual(peaks[1] / peaks[0], 1.0, delta=0.1)

    def test_hand_held_shake_keeps_real_time(self):
        self.open("Camera")
        self.camera_at(0.0, 0.0, 0.0)
        self.studio.settings["shake"] = 1.0
        self.studio._studio.time.pause(True)
        self.frames(0.1)
        before = self.shown_offset()
        self.frames(0.5)
        self.assertNotEqual(self.shown_offset(), before)

    def test_fixed_mount_is_still_and_reacts_to_firing_and_directional_hits(self):
        self.open("Camera")
        self.studio.settings["shake"] = 1.0
        self.click("Fixed")
        self.press("F4")
        self.assertTrue(json.loads((self.log.parent / "studio.json").read_text())["fixed"])
        self.press("F4")
        self.camera_at(0, 0, 0)
        self.click("Tank")
        self.click("Attach")
        self.frames(0.1)
        self.assertEqual(self.shown_offset(), [0.0] * 6)
        impulse = self.studio._studio.impulse
        self.studio.on_shot(7, (0, 0, 2), (0, 0, 1), 120)
        self.frames(0.04)
        self.assertLess(self.shown_offset()[2], 0)
        for side in (-1, 1):
            impulse.clear()
            self.studio.on_hit(7, (0, 0, 2), (side, 0, 0), 120)
            self.assertGreater(side * impulse.pvel[0], 0)
            self.assertLess(side * impulse.avel[2], 0)
        fixed_roll, fixed_rate = abs(impulse.avel[2]), impulse.omega
        self.click("Camera")
        self.click("Handheld")
        impulse.clear()
        self.studio.on_hit(7, (0, 0, 2), (1, 0, 0), 120)
        self.assertGreater(abs(impulse.avel[2]), fixed_roll)
        self.assertLess(impulse.omega, fixed_rate)

    def test_mounted_recoil_and_nearby_blast_are_distinct(self):
        self.open("Tank")
        self.camera_at(0, 0, 0)
        self.click("Attach")
        impulse = self.studio._studio.impulse
        self.studio.on_shot(7, (0.0, 0.0, 2.0), (0.0, 0.0, 1.0), 120.0)
        self.assertLess(impulse.pvel[2], -2.0)
        self.assertLess(impulse.avel[1], -1.0)
        impulse.clear()
        self.studio.on_shot(8, (0.0, 0.0, 30.0), (0.0, 0.0, -1.0), 120.0)
        self.assertEqual(impulse.step(0.04)[0], (0.0, 0.0, 0.0))
        position, angles = impulse.step(0.08)
        self.assertLess(position[2], -0.02)
        self.assertLess(angles[1], -0.01)

    def test_compare_reset_and_internal_redraw_do_not_save(self):
        self.open("Look")
        studio = self.studio._studio
        with mock.patch.object(studio, "save_settings") as save:
            self.click("Blur")
            self.click("By hand")
            self.click("Dark edges", 0.6)
            self.click("2.39:1")
            self.click("Film")
            self.click("Golden")
            self.click("Sharpness", 0.4)
            before = dict(studio.look)
            self.hold(self.control("Compare"))
            self.assertTrue(studio.comparing)
            self.assertIsNone(self.cinema_state())
            self.assertFalse(studio.frame.visible)
            self.assertNotIn("blur", studio.effects._undo)
            self.down.discard(LEFT_BUTTON)
            self.tick()
            self.assertFalse(studio.comparing)
            self.assertIsNotNone(self.cinema_state())
            self.assertTrue(studio.frame.visible)
            self.assertIn("blur", studio.effects._undo)
            self.assertEqual(studio.look, before)
            self.click("Reset film")
            self.assertIsNone(self.cinema_state())
            for key, value in before.items():
                if not key.startswith("cinema"):
                    self.assertEqual(studio.look[key], value)
            save.assert_not_called()
            self.press("F4")
            save.assert_called_once()
        self.assertEqual(self.problems(), "")

    def test_slider_fine_drag_and_right_click(self):
        self.open("Film")
        slider = self.control("Sharpness")
        self.down.add(self.env["keys"].KEY_LSHIFT)
        self.hold(slider, 0.2)
        self.cursor[0] += 0.4 * (slider.long - 10) * 2 / 2560
        self.tick()
        self.assertAlmostEqual(slider.read(), 0.1, places=3)
        self.assertEqual(self.window.backdrop.colour, "back_drag")
        self.down.discard(LEFT_BUTTON)
        self.tick()
        self.assertEqual(self.window.backdrop.colour, "back")
        self.down.add(self.env["keys"].KEY_RIGHTMOUSE)
        self.tick()
        self.assertEqual(slider.read(), 0.0)

    def test_camera_tab_during_null_camera_and_resize_without_frame(self):
        self.open()
        studio = self.studio._studio
        with mock.patch.object(studio, "camera", return_value=None):
            studio.open_window("Camera")
            self.click("Tilt")
            self.click("Flying speed")
        studio.frame.close()
        studio.frame = None
        with mock.patch.object(self.gui, "screenResolution", return_value=(1920, 1080)):
            self.tick()
            self.assertEqual((self.window.screen.width, studio.launcher.screen.height), (1920, 1080))
        self.assertEqual(self.problems(), "")

    def test_cross_focus_and_sample_rate(self):
        effects = sys.modules["gui.mods.wotgim_studio.effects"]
        with mock.patch.object(effects, "hit", side_effect=[(v, None) for v in (2, 50, 49, 51, 52)]):
            self.assertEqual(effects.hit_cross(), (50, None))
        tank = object()
        with mock.patch.object(effects, "hit", side_effect=[(3, tank)] + [(50, None)] * 4):
            self.assertEqual(effects.hit_cross(), (3, tank))
        self.open("Look")
        self.click("Blur")
        studio = self.studio._studio
        studio.focus_check = 0
        with mock.patch.object(studio, "focus_target", return_value=(55, 0)) as target:
            for i in range(165):
                studio.focus_ahead(1 / 165, i / 165)
            self.assertTrue(23 <= target.call_count <= 25)
            target.return_value = (56, 0)
            studio.focus_ahead(0.1, 2)
            self.assertEqual(studio._af_target[0], 55)

    def test_focus_includes_gun_and_handles_missing_gun(self):
        self.open("Tank")
        tank = sys.modules["gui.mods.wotgim_studio.tank"]
        self.tanks[7].appearance.compoundModel = object()
        matrix = SimpleNamespace(translation=(0, 0, 0), applyVector=lambda v: v)
        def corners(found, part):
            return [(0, 0, {"Hull": 10, "Turret": 12, "Gun": 20}[part])]
        with mock.patch.object(tank.Math, "Matrix", return_value=matrix), \
                mock.patch.object(tank, "_part_world_corners", side_effect=corners) as parts:
            self.assertEqual(self.studio._studio.tank.focus_bounds(), (15, 5))
            parts.side_effect = lambda v, p: [] if p == "Gun" else corners(v, p)
            self.assertEqual(self.studio._studio.tank.focus_bounds(), (11, 1))

    def test_shared_mapping_ack_and_deactivation(self):
        import mmap
        import os
        import struct
        self.open("Film")
        before = set(self.log.parent.iterdir())
        self.click("35mm Film")
        with mmap.mmap(-1, 96, tagname=r"Local\WotGimCinema_%d" % os.getpid()) as view:
            seq = struct.unpack_from("<I", view, 12)[0]
            self.assertEqual(seq % 2, 0)
            self.assertFalse(self.studio._studio.cinema.acknowledged())
            struct.pack_into("<I", view, 24, seq)
            self.tick()
            self.assertEqual(self.studio._studio.film_status.text, "Film filter active")
            self.click("Off")
            self.assertEqual(struct.unpack_from("<II", view, 12), (seq + 2, 0))
            self.assertEqual(struct.unpack_from("<I", view, 24)[0], seq)
        self.assertEqual(set(self.log.parent.iterdir()), before)

    def cinema_state(self):
        import struct
        view = self.studio._studio and self.studio._studio.cinema.mapping
        if view is not None:
            return struct.unpack("<4s7I16f", view[:])

    def test_a_film_publishes_to_the_proxy_and_rests_with_the_studio(self):
        import os
        self.open("Film")
        self.assertIsNone(self.cinema_state())
        self.click("35mm Film")
        magic, version, pid, seq, active, pulse_id, ack, _, strength, grain, halation, fringe, warmth, *rest = self.cinema_state()
        self.assertEqual((magic, version, pid, pulse_id), (b"WGCF", 2, os.getpid(), 0))
        self.assertEqual((seq % 2, active), (0, 1))
        self.assertEqual((strength, grain, warmth), (1.0, 0.5, mock.ANY))
        self.assertAlmostEqual(warmth, 0.3, places=5)
        self.assertAlmostEqual(rest[2], 0.0)  # no blast yet
        self.click("Off")
        self.assertIsNone(self.cinema_state())
        self.click("Fury")
        self.camera_at(0.0, 0.0, 0.0)
        self.studio.on_ground_explosion((0.0, 0.0, 6.0), 152.0, True)
        pulse_id, pulse = self.cinema_state()[5], self.cinema_state()[15]
        self.assertEqual(pulse_id, 1)
        self.assertGreater(pulse, 0.1)
        self.studio.sleep(ending=True)
        self.assertIsNone(self.cinema_state())
        self.assertEqual(self.problems(), "")

    def test_the_film_strength_slider_at_zero_turns_the_filter_off(self):
        self.open("Film")
        self.click("Golden")
        self.assertIsNotNone(self.cinema_state())
        self.click("Filter strength", 0.0)
        self.assertIsNone(self.cinema_state())
        self.click("Filter strength", 0.5)
        self.assertAlmostEqual(self.cinema_state()[8], 0.5, delta=0.05)
        self.studio._studio.suspend()  # a rewind rebuilds the world: the filter rests with the studio
        self.assertIsNone(self.cinema_state())

    def test_sharpness_works_without_a_film(self):
        self.open("Film")
        self.click("Sharpness", 0.6)
        fields = self.cinema_state()
        self.assertEqual(fields[8], 0.0)  # no film
        self.assertAlmostEqual(fields[19], 0.6, delta=0.05)
        self.click("Fury")
        self.assertAlmostEqual(self.cinema_state()[19], 0.6, delta=0.05)  # a film keeps it
        self.click("Off")
        self.click("Sharpness", 0.0)
        self.assertIsNone(self.cinema_state())
        self.assertEqual(self.studio._stored_look(dict(self.studio._studio.look, cinema_sharpen=0.3))["cinema_sharpen"], 0.3)

    def test_looks_saved_before_films_existed_have_no_film(self):
        old = dict(blur=True, strength=0.4, focus=20.0, vignette=0.2, Brightness=1.0, Contrast=1.0, Saturation=1.0)
        self.assertEqual(self.studio._stored_look(old)["cinema"], "Off")
        kept = self.studio._stored_look(dict(old, cinema="Cold Steel", cinema_grain=1.5, cinema_warmth=-3.0))
        self.assertEqual((kept["cinema"], kept["cinema_grain"]), ("Cold Steel", 1.5))
        self.assertAlmostEqual(kept["cinema_warmth"], -0.6)  # out of range: the film's own
        self.assertEqual(self.studio._stored_look(dict(old, cinema="Technicolor"))["cinema"], "Off")

    def test_shake_dies_away_with_distance(self):
        self.open("Camera")
        self.camera_at(0.0, 0.0, 0.0)
        impulse, motion = self.studio._studio.impulse, sys.modules["gui.mods.wotgim_studio.motion"]

        def push(distance):
            impulse.clear()
            self.studio.on_explosion(8, (0.0, 0.0, distance), 150.0)
            return max([abs(item[1][2]) for item in impulse.queue] or [0.0])

        near, middle, far = push(15.0), push(60.0), push(100.0)
        self.assertLess(middle, 0.1 * near)
        self.assertLess(far, 0.01 * near)
        self.assertEqual(push(motion.SHAKE_FAR + 1.0), 0.0)
        impulse.clear()
        self.studio.on_shot(8, (0.0, 0.0, motion.SHAKE_FAR + 1.0), (0.0, 0.0, -1.0), 150.0)
        self.assertEqual(impulse.queue, [])

    def test_bigger_calibres_shake_longer_and_carry_farther(self):
        self.open("Camera")
        self.camera_at(0.0, 0.0, 0.0)
        impulse = self.studio._studio.impulse

        def lasts(caliber, distance):
            impulse.clear()
            self.studio.on_shot(8, (0.0, 0.0, distance), (0.0, 0.0, -1.0), caliber)
            moving = [i for i in range(600) if max(map(abs, impulse.step(1.0 / 120)[1])) > 0.001]
            return (moving[-1] - moving[0]) / 120.0 if moving else 0.0

        small, medium, big = lasts(37.0, 10.0), lasts(100.0, 10.0), lasts(152.0, 10.0)
        self.assertLess(small, 0.5 * medium)
        self.assertLess(medium, 0.8 * big)
        self.assertEqual(lasts(37.0, 80.0), 0.0)
        self.assertGreater(lasts(152.0, 80.0), 0.0)

    def test_ground_blast_thumps_through_the_ground_before_the_air_arrives(self):
        self.open("Camera")
        self.camera_at(0.0, 0.0, 0.0)
        impulse, motion = self.studio._studio.impulse, sys.modules["gui.mods.wotgim_studio.motion"]
        self.studio.on_ground_explosion((0.0, 0.0, 60.0), 152.0, True)  # ground 0.05 s, air 0.175 s
        impulse.step(0.08)
        concussion, weight = impulse.layers[motion.CONCUSSION], impulse.layers[motion.WEIGHT]
        self.assertNotEqual(concussion.pvel[1], 0.0)  # the thump: up and down
        self.assertEqual(concussion.pvel[2], 0.0)  # the push of the air is still on its way
        self.assertTrue(weight.idle)
        impulse.step(0.094)
        self.assertTrue(weight.idle)
        impulse.step(0.002)
        self.assertLess(concussion.pvel[2], 0.0)  # pushed away from the blast
        self.assertFalse(weight.idle)
        self.assertEqual(self.flora, [("large", (0.0, 0.0, 60.0))])
        self.assertEqual(self.problems(), "")

    def test_a_shell_passing_close_whips_the_camera_when_it_goes_by(self):
        self.open("Camera")
        self.camera_at(0.0, 0.0, 0.0)
        impulse, motion = self.studio._studio.impulse, sys.modules["gui.mods.wotgim_studio.motion"]
        transient = impulse.layers[motion.TRANSIENT]
        self.studio.on_flyby(8, (4.0, 0.0, -300.0), (0.0, 0.0, 1000.0), 120.0)  # 4 m to the right, 0.3 s away
        self.assertEqual(len(impulse.queue), 2)
        adrenaline = self.studio._studio.adrenaline
        self.assertEqual(adrenaline.step(0.299), 0.0)
        adrenaline.step(0.002)
        impulse.step(0.299)
        self.assertTrue(transient.idle)
        impulse.step(0.002)
        self.assertLess(transient.pvel[0], 0.0)  # away from the shell
        self.assertGreater(self.studio._studio.adrenaline.level, 0.0)
        for start in ((40.0, 0.0, -300.0), (4.0, 0.0, -10.0), (4.0, 0.0, 300.0)):  # far, fired close by, flying away
            impulse.clear()
            self.studio.on_flyby(8, start, (0.0, 0.0, 1000.0), 120.0)
            self.assertEqual(impulse.queue, [])

    def test_flora_blasts_are_near_few_and_sized_by_caliber(self):
        self.open("Camera")
        self.camera_at(0.0, 0.0, 0.0)
        studio = self.studio._studio
        studio.flora((0.0, 0.0, 200.0), 100.0)  # too far
        for caliber in (37.0, 100.0, 152.0, 30.0, 30.0, 30.0):
            self.now += 0.13
            studio.flora((0.0, 0.0, 50.0), caliber)
        self.assertEqual([size for size, _ in self.flora], ["small", "medium", "large", "small"])  # 4 a second
        self.now += 1.0
        self.studio.settings["impact"] = 0.0
        studio.flora((0.0, 0.0, 50.0), 100.0)
        self.studio.settings["impact"] = 1.0
        self.replay.isTimeWarpInProgress = True
        studio.flora((0.0, 0.0, 50.0), 100.0)
        self.assertEqual(len(self.flora), 4)

    def test_close_blast_punches_the_lens_wider_and_it_springs_back(self):
        self.open("Camera")
        camera = self.camera_at(0.0, 0.0, 0.0)
        self.frames(0.1)
        projection = sys.modules["BigWorld"].projection()
        set_fov = projection.fov
        self.studio.on_ground_explosion((0.0, 0.0, 6.0), 152.0, True)
        widest = 0.0
        for _ in range(40):
            self.frames(0.02)
            widest = max(widest, projection.fov - set_fov)
        self.assertGreater(widest, math.radians(0.3))
        self.assertLessEqual(widest, math.radians(1.81))
        self.frames(2.0)
        self.assertAlmostEqual(projection.fov, set_fov, places=4)
        self.assertIsNotNone(camera)

    def test_ground_hits_and_destroyed_tanks_reach_the_studio_and_hooks_come_off(self):
        self.open("Camera")
        self.camera_at(0.0, 0.0, 0.0)
        vector = sys.modules["Math"].Vector3
        self.projectile_mover._ProjectileMover__addExplosionEffect(
            vector(0.0, 0.0, 20.0), {"caliber": 105.0, "shellType": "HIGH_EXPLOSIVE"}, vector(0.0, 0.0, 1.0), 900.0)
        self.assertEqual(self.game_explosions[-1].z, 20.0)  # the game's own effect still plays
        self.assertEqual(self.flora[-1][0], "medium")
        tank = self.Vehicle()
        tank.id, tank.position = 8, vector(0.0, 0.0, 30.0)
        self.now += 1.0
        tank._Vehicle__onVehicleDeath(True)  # was dead before the replay showed it
        self.assertEqual(len(self.flora), 1)
        tank._Vehicle__onVehicleDeath(False)
        self.assertEqual(self.flora[-1][0], "large")
        tank.showAmmoBayEffect(0, 1.0, 0.0)
        self.assertEqual(self.deaths, [(8, True), (8, False), (8, "ammo")])
        self.assertFalse(self.studio._studio.impulse.idle)
        self.mod.fini()
        self.assertEqual(self.Vehicle._Vehicle__onVehicleDeath.__name__, "_Vehicle__onVehicleDeath")
        self.assertEqual(self.Vehicle.showAmmoBayEffect.__name__, "showAmmoBayEffect")
        self.assertEqual(type(self.projectile_mover)._ProjectileMover__addExplosionEffect.__name__,
                         "_ProjectileMover__addExplosionEffect")
        self.assertEqual(self.problems(), "")

    def test_flora_prefab_spawns_only_when_the_package_has_it(self):
        spawned = []
        cgf = types.ModuleType("CGF")
        cgf.loadAndCreatePrefab = lambda path, space, place: spawned.append((path, space, place.z))
        resmgr = types.ModuleType("ResMgr")
        resmgr.isFile = lambda path: path.endswith("_large.prefab")
        self.env["player"].spaceID = 3
        with mock.patch.dict(sys.modules, {"CGF": cgf, "ResMgr": resmgr}):
            self.assertTrue(self.real_spawn_flora("large", (0.0, 0.0, 5.0)))
            self.assertFalse(self.real_spawn_flora("small", (0.0, 0.0, 5.0)))
        self.assertEqual(spawned, [("content/EffectPrefabs/wotgim_replay/explosion_flora_blast_large.prefab", 3, 5.0)])

    def test_reset_camera_restores_tuning_and_keeps_position(self):
        self.open("Camera")
        cam = self.camera_at(4.0, 3.0, 2.0)
        cam._ypr.z = 0.3
        self.mod._desired_video_fov = 0.32
        self.click("Flying speed", 0.8)
        self.click("Tank movement", 1.0)
        self.click("Reset camera")
        self.assertEqual(tuple(cam._position), (4.0, 3.0, 2.0))
        self.assertEqual(cam._ypr.z, 0)
        self.assertEqual(cam._movementSensor.sensitivity, 10.0)
        self.assertEqual(self.studio.settings["motion"], 0.25)
        self.assertAlmostEqual(self.mod._desired_video_fov, self.mod._FOV_DEFAULT)

    def test_nothing_is_asked_during_a_jump(self):
        self.open("Look")
        self.click("Blur")
        self.replay.isTimeWarpInProgress = True
        sys.modules["ProjectileMover"].collideDynamicAndStatic = mock.Mock(side_effect=AttributeError("no player"))
        self.tick()
        self.assertEqual(self.problems(), "")

    # --- look ---

    def test_every_look_is_put_back(self):
        self.open("Look")
        for text in ("Blur", "Dark edges", "Brightness", "Contrast", "Saturation", "Grid", "1:1", "Hide HUD"):
            self.click(text, 0.0 if text == "Saturation" else 0.9)
        self.assertEqual(self.problems(), "")
        self.assertFalse(self.env["state"]["hud_visible"])
        self.assertIn(("Saturation", 0.0), self.calls)
        self.calls.clear()
        self.mod._toggle_free_camera()  # leaving the free camera keeps the look
        self.tick()
        self.assertEqual(self.calls, [])
        self.mod._cleanup_state()  # the replay ended
        self.assertTrue(self.env["state"]["hud_visible"])
        self.assertEqual(self.replay.speed_idxs[-1], 2)
        for expected in (("setDOFenabled", False), ("vignette", (1.0, 2.0, 3.0, 0.25)), ("Saturation", 0.8),
                         ("Contrast", 0.8), ("Brightness", 0.8)):
            self.assertIn(expected, self.calls)

    def test_focus_follows_the_centre_until_the_slider_is_used(self):
        self.open("Look")
        self.click("Blur")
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
        self.click("Blur")
        self.click("Blur")  # retry while the unavailable controls stay collapsed
        self.assertEqual(self.problems().count("not in a replay"), 1)
        self.assertFalse(self.studio._studio.look["blur"])
        self.click("Dark edges", 1.0)
        self.assertIn(("vignette", (0.0, 0.0, 0.0, 1.0)), self.calls)

    def test_look_reset_then_reapply_still_restores_brightness(self):
        self.open("Look")
        value = [0.8]
        self.env["bw"].getColorBrightness = lambda: value[0]
        self.env["bw"].setColorBrightness = lambda amount: value.__setitem__(0, amount)
        self.click("Brightness", 1.0)
        self.click("Reset look")
        self.assertEqual(value[0], 0.8)
        self.click("Brightness", 0.8)
        self.assertGreater(value[0], 0.8)
        self.studio.sleep()
        self.assertEqual(value[0], 0.8)

    def test_a_look_can_be_saved_and_used_in_another_replay(self):
        self.open("Look")
        self.click("Empty 2")  # nothing saved yet
        self.assertIn("nothing is saved", self.env["state"]["toasts"][-1])
        self.click("Blur")
        self.click("Far only")
        self.click("Dark edges", 0.5)
        self.click("Contrast", 1.0)
        self.click("2.39:1")
        self.click("Save")
        self.click("Empty 2")
        self.control("Look 2")
        self.studio.sleep(ending=True)

        self.env["player"].arenaUniqueID = 222
        self.open("Look")
        look = self.studio._studio.look
        self.assertEqual((look["blur"], look["bars"], look["Contrast"]), (False, "", 1.0))  # a new replay is neutral
        self.click("Brightness", 1.0)
        self.calls.clear()
        self.click("Look 2")
        self.assertEqual((look["blur"], look["blur_mode"], look["bars"]), (True, "Far", "2.39:1"))
        self.assertAlmostEqual(look["vignette"], 0.5, places=2)
        self.assertEqual((look["Contrast"], look["Brightness"]), (2.0, 1.0))
        self.assertIn(("setDOFenabled", True), self.calls)
        self.assertIn(("Brightness", 0.8), self.calls)  # back to the player's own
        self.assertAlmostEqual(next(c[1] for c in self.calls if c[0] == "Contrast"), 1.6)
        self.assertTrue(look["hud"])
        self.calls.clear()
        self.studio.sleep(ending=True)  # and all of it ends with the replay
        self.assertIn(("Contrast", 0.8), self.calls)
        self.assertIn(("setDOFenabled", False), self.calls)
        self.assertEqual(self.problems(), "")

    def test_paths_are_put_away(self):
        self.mod._clock = lambda: self.now
        self.open()
        for tab in ("Camera", "Tank", "Time", "Look"):
            self.click(tab)
            with self.assertRaises(AssertionError):
                self.control("Path")
        for key in ("F5", "F6", "F7"):
            self.assertFalse(self.press(key), key)  # the game may have them
        self.assertEqual((self.studio._studio.film.points, self.studio._studio.film.active), ([], False))
        self.studio.settings["tab"] = "Path"  # left there by an older version
        self.studio._studio.open_window()
        self.control("Save settings")
        self.assertEqual(self.problems(), "")

    def test_saved_settings_start_the_next_replay(self):
        self.mod._clock = lambda: self.now
        self.open("Look")
        self.click("Contrast", 1.0)
        self.click("2.39:1")
        self.click("Blur")
        self.click("Far only")
        self.click("Blur")
        self.click("Tank")
        self.click("Cupola")
        self.click("Keep the horizon level")
        self.click("Eye height", 1.0)
        self.frames(0.1)
        self.click("Look")
        self.click("Blur strength", 1.0)  # of Cupola only
        self.env["video_cam"]._movementSensor.sensitivity = 25.0
        self.click("Save settings")
        self.assertIn("settings saved", self.env["state"]["toasts"][-1])
        self.assertEqual(self.problems(), "")
        self.studio.sleep(ending=True)

        self.env["player"].arenaUniqueID = 222
        self.env["video_cam"]._movementSensor.sensitivity = 10.0
        self.calls.clear()
        self.open("Look")
        studio = self.studio._studio
        look, tank = studio.look, studio.tank
        self.assertEqual((look["blur"], look["blur_mode"], look["strength"]), (False, "Far", 0.5))
        self.assertEqual((look["Contrast"], look["bars"], look["hud"]), (2.0, "2.39:1", True))
        self.assertIn("Contrast", [call[0] for call in self.calls])
        self.assertNotIn(("setDOFenabled", True), self.calls)
        self.assertEqual((tank.mode, tank.number, tank.level), ("", 0, False))  # no tank is chosen for the player
        self.assertAlmostEqual(tank.cupola_height, 0.8)
        self.assertEqual(self.env["video_cam"]._movementSensor.sensitivity, 25.0)
        self.click("Tank")
        self.click("Cupola")
        self.frames(0.1)
        self.assertEqual((look["blur"], look["blur_mode"], look["strength"]), (True, "Near", 1.0))
        self.assertEqual(self.problems(), "")

    def test_damaged_saved_settings_are_left_out(self):
        (self.log.parent / "defaults.json").write_text(json.dumps({
            "look": {"blur": True}, "cupola": 5, "flying": 1e9,
            "tank": {"cupola_height": 99, "soft": "x", "level": 3, "part": "Moon", "height": 1.5}}))
        self.open()
        studio = self.studio._studio
        fresh = type(studio.tank)()
        self.assertFalse(studio.look["blur"])
        self.assertEqual(studio.other_blur, studio.cupola_blur())
        self.assertIsNone(studio.saved_flying)
        self.assertEqual(studio.tank.options(), dict(fresh.options(), height=1.5))
        self.assertEqual(self.problems(), "")
        self.studio.sleep(ending=True)
        (self.log.parent / "defaults.json").write_text("[1]")
        self.env["player"].arenaUniqueID = 222
        self.open()

    def test_cupola_has_its_own_blur(self):
        self.mod._clock = lambda: self.now
        self.open("Tank")
        look = self.studio._studio.look
        shown = lambda: (look["blur"], look["blur_mode"], look["strength"])  # noqa: E731
        self.assertEqual((look["auto"], look["focus"]), ("Centre", 15.0))
        self.assertEqual(shown(), (False, "Both", 0.5))
        self.calls.clear()
        seen = []
        effects = sys.modules["gui.mods.wotgim_studio.effects"]
        effects.collideDynamicAndStatic = lambda _start, _end, ignore, *_: seen.append(tuple(ignore))
        self.click("Cupola")
        self.frames(0.2)
        self.assertEqual(shown(), (True, "Near", 0.0))
        self.assertIn(("setDOFenabled", True), self.calls)
        self.assertEqual((look["auto"], look["focus"]), ("", 2.0))
        self.click("Look")
        self.click("On centre")
        self.frames(0.2)
        self.assertIn((7,), seen)  # it looks past its own tank
        self.click("Blur")  # the player does not want it
        self.assertEqual(shown(), (False, "Near", 0.0))
        self.click("Tank")
        self.click("Cupola")  # out, and in again
        self.frames(0.1)
        self.assertEqual(shown(), (False, "Both", 0.5))
        self.click("Cupola")
        self.frames(0.1)
        self.assertEqual(shown(), (False, "Near", 0.0))
        self.click("Look")
        self.calls.clear()
        self.click("Reset look")
        self.assertEqual(shown(), (True, "Near", 0.0))
        self.assertEqual([c for c in self.calls if c[0] == "setDOFenabled"][-1], ("setDOFenabled", True))
        self.click("Tank")
        self.click("Cupola")
        self.frames(0.1)
        self.assertEqual(shown(), (False, "Both", 0.5))
        self.assertEqual([c for c in self.calls if c[0] == "setDOFenabled"][-1], ("setDOFenabled", False))
        self.assertEqual(self.problems(), "")

    def test_damaged_saved_looks_are_left_out(self):
        good = dict(blur=True, blur_mode="?", auto="Tank", focus=15.0, strength=0.5, vignette=0.0, bars="4:3",
                    Brightness=1.0, Contrast=1.0, Saturation=1.0)
        (self.log.parent / "looks.json").write_text(json.dumps({
            "1": good, "2": dict(good, strength=float("nan")), "3": dict(good, focus=-1), "4": "no", "9": good}))
        self.open("Look")
        self.assertEqual(sorted(self.studio._studio.looks), ["1"])
        self.click("Look 1")
        look = self.studio._studio.look
        self.assertEqual((look["blur_mode"], look["auto"], look["bars"]), ("Both", "Tank", ""))
        self.assertEqual(self.problems(), "")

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

    def test_boosted_gun_assets_are_selected_only_during_replay(self):
        desc = namedtuple("GunEffect", "explosion groundwave")
        item = namedtuple("Effect", "prefab")
        stock_path = "content/EffectPrefabs/regular/shot/simple_shot.prefab"
        replay_path = "content/EffectPrefabs/wotgim_replay/regular/shot/simple_shot.prefab"
        stock = desc(item(stock_path), item("content/EffectPrefabs/groundwave.prefab"))
        exists = mock.Mock(side_effect=lambda path: path == replay_path)
        tags = frozenset(["pixie"])
        # Same shape as the game's resolveGunPrefabEffects: (effects, excludeTags), or (None, None).
        select = self.mod._replay_gun_prefab(lambda effect: (effect, tags if effect else None), exists)
        self.env["state"]["playing"] = False
        self.assertIs(select(stock)[0], stock)
        exists.assert_not_called()
        self.env["state"]["playing"] = True
        self.assertEqual(select(None), (None, None))
        replay_effect, excluded = select(stock)
        self.assertIs(excluded, tags)
        self.assertEqual(replay_effect.explosion.prefab, replay_path)
        self.assertIs(replay_effect.groundwave, stock.groundwave)
        self.assertEqual(stock.explosion.prefab, stock_path)
        self.env["state"]["playing"] = False
        self.assertIs(select(stock)[0], stock)


class MotionTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("studio_motion", STUDIO / "motion.py")
        self.motion = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.motion)

    def test_noise_is_smooth_repeatable_and_in_range(self):
        noise, drift = self.motion.noise, self.motion.drift
        samples = [noise(i * 0.01, 3) for i in range(1000)]
        self.assertTrue(all(-1.0 <= value <= 1.0 for value in samples))
        self.assertLess(max(abs(a - b) for a, b in zip(samples, samples[1:])), 0.05)  # no jumps at whole numbers
        self.assertEqual(samples, [noise(i * 0.01, 3) for i in range(1000)])
        self.assertNotEqual(samples[:50], [noise(i * 0.01, 4) for i in range(50)])
        self.assertTrue(all(-1.0 <= drift(i * 0.37, 0.4, 1) <= 1.0 for i in range(500)))
        self.assertEqual(self.motion.shake(3.0, 0.0), (0.0, 0.0, 0.0))
        calm, shaken = self.motion.shake(3.0, 1.0), self.motion.shake(3.0, 1.0, 1.0)
        self.assertNotEqual(calm, shaken)
        self.assertLess(abs(shaken[0] - calm[0]), math.radians(0.1))

    def test_closest_approach_of_a_shell(self):
        seconds, miss = self.motion.closest_approach((3.0, 4.0, -500.0), (0.0, 0.0, 1000.0), (0.0, 0.0, 0.0))
        self.assertAlmostEqual(seconds, 0.5)
        self.assertAlmostEqual(miss, 5.0)
        self.assertIsNone(self.motion.closest_approach((0.0, 0.0, 10.0), (0.0, 0.0, 1000.0), (0.0, 0.0, 0.0)))
        self.assertIsNone(self.motion.closest_approach((0.0, 0.0, 10.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)))

    def test_delayed_punch_and_adrenaline(self):
        punch, operator = self.motion.Punch(), self.motion.Adrenaline()
        punch.kick(0.02, 0.25)
        operator.excite(0.7, 0.25)
        self.assertEqual(punch.step(0.24), 0.0)
        self.assertEqual(operator.step(0.4, 0.24), 0.0)
        self.assertGreater(punch.step(0.02), 0.0)
        self.assertEqual(operator.step(0.02), 0.7)
        punch.kick(0.02, 0.1)
        punch.clear()
        self.assertEqual(punch.step(0.12), 0.0)

    def test_punch_reaches_the_width_asked_then_settles(self):
        for rate in (30, 60, 240):
            punch, widest = self.motion.Punch(), 0.0
            punch.kick(math.radians(1.2))
            for _ in range(rate * 2):
                widest = max(widest, punch.step(1.0 / rate))
            self.assertAlmostEqual(widest, math.radians(1.2), delta=math.radians(0.05) * (240 / rate))
            self.assertLess(abs(punch.x), 1e-4)

    def test_adrenaline_holds_then_calms_in_about_three_seconds(self):
        shaken = self.motion.Adrenaline()
        shaken.excite(0.8)
        shaken.excite(0.3)  # a smaller scare does not calm it
        self.assertEqual(shaken.step(0.4), 0.8)
        levels = [shaken.step(0.1) for _ in range(30)]
        self.assertLess(levels[-1], 0.05)
        self.assertEqual(levels, sorted(levels, reverse=True))

    def test_every_impulse_layer_is_the_same_at_every_frame_rate(self):
        ends = []
        for rate in (30, 150):
            impulse = self.motion.Impulse()
            for layer in (self.motion.TRANSIENT, self.motion.CONCUSSION, self.motion.WEIGHT):
                impulse.kick((0.3, 0.2, -0.1), (0.1, -0.2, 0.05), 0.0, 2 * math.pi * 13.0, 0.3, layer)
            for _ in range(rate // 10):
                impulse.step(1.0 / rate)
            ends.append([v for layer in impulse.layers for v in layer.pos + layer.ypr])
        for a, b in zip(*ends):
            self.assertAlmostEqual(a, b, places=6)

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

    def test_blur_ranges_modes_and_tank_sharp_zone(self):
        # Tank never blurred: nearStart + nearDist <= focus - half_depth
        ns, nd, fs, _ = self.motion.blur_ranges(25.0, 1.0, mode="Both", half_depth=3.0)
        self.assertLessEqual(ns + nd, 22.0)
        self.assertGreaterEqual(fs, 28.0)

        far_only = self.motion.blur_ranges(25.0, 0.8, mode="Far")
        self.assertEqual(far_only[0], -1.0)
        self.assertLess(far_only[1], 0.01)

        near_only = self.motion.blur_ranges(25.0, 0.8, mode="Near")
        self.assertGreater(near_only[2], 50000.0)

    def test_impulse_framerate_independence_and_delay(self):
        peaks = []
        for rate in (30, 240):
            imp = self.motion.Impulse()
            imp.kick((1.0, 0.0, 0.0), (0.0, -0.2, 0.0))
            peak = 0.0
            for _ in range(rate):
                pos, _ = imp.step(1.0 / rate)
                peak = max(peak, pos[0])
            peaks.append(peak)
        self.assertAlmostEqual(peaks[0], peaks[1], delta=0.01)

        delayed = self.motion.Impulse()
        delayed.kick((2.0, 0.0, 0.0), (0.0, 0.0, 0.0), delay=0.2)
        self.assertEqual(delayed.step(0.1)[0], (0.0, 0.0, 0.0))
        self.assertNotEqual(delayed.step(0.2)[0], (0.0, 0.0, 0.0))

    def test_tank_motion_responds_to_driving_and_ignores_a_replay_jump(self):
        peaks = []
        for rate in (30, 240):
            suspension = self.motion.TankMotion()
            samples = [suspension.step((7, (0, 0, 10 * i / rate), (0, 0.12 * i / rate, 0)), 1 / rate)
                       for i in range(rate)]
            peaks.append(max(abs(row[4]) for row in samples))
            self.assertEqual(suspension.step((7, (0, 0, 800), (0, 0, 0)), 1 / rate), (0.0,) * 6)
        self.assertGreater(min(peaks), 0.001)
        self.assertLess(max(peaks), 0.003)
        self.assertAlmostEqual(*peaks, delta=0.0002)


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

    def test_uneven_spacing_preserves_a_stationary_segment(self):
        points = [self.point(0, 0), self.point(1, 10), self.point(11, 10)]
        for soft in (True, False):
            track = self.path.Track(points, 1.0, soft)
            for tenth in range(10, 111):
                self.assertAlmostEqual(track.view(tenth / 10)[0][0], 10.0)

    def circle(self, times):
        points = [self.point(time, 0.0, math.radians(45 * i)) for i, time in enumerate(times)]
        for i, point in enumerate(points):
            point["pos"] = [20 * math.sin(math.radians(45 * i)), 5.0, 20 * math.cos(math.radians(45 * i))]
        return points

    def flown(self, track, steps=1000):
        places = [track.view(track.length * i / steps)[0] for i in range(steps + 1)]
        return places, [math.dist(a, b) * steps / track.length for a, b in zip(places, places[1:])]

    def test_a_circle_stays_round(self):
        places, pace = self.flown(self.path.Track(self.circle((0, 3, 6, 9, 12)), 1.0, False))
        self.assertTrue(all(19.4 < math.hypot(x, z) < 20.1 for x, _, z in places))
        self.assertLess(max(pace) / min(pace), 1.1)
        places, _ = self.flown(self.path.Track(self.circle((0, 1, 6, 8, 12)), 1.0, False))  # in a hurry, then slow
        self.assertTrue(all(18.5 < math.hypot(x, z) < 21.5 for x, _, z in places))

    def test_even_speed_ignores_uneven_times(self):
        for soft in (False, True):
            track = self.path.Track(self.circle((0, 1, 6, 8, 12)), 1.0, soft, True)
            places, pace = self.flown(track)
            for at, end in ((0, 0), (-1, 4)):
                self.assertLess(math.dist(places[at], track.points[end]["pos"]), 1e-6)
            steady = pace[150:-150]
            self.assertLess(max(steady) / min(steady), 1.03)
            self.assertLess(max(abs(b - a) for a, b in zip(pace, pace[1:])), 0.15)
            if soft:
                self.assertLess(pace[0] + pace[-1], 0.2)

    def test_even_speed_does_not_jump_over_a_turn_on_the_spot(self):
        points = [self.point(0, 0), self.point(2, 10), self.point(4, 10, 1.5), self.point(6, 20, 1.5)]
        track = self.path.Track(points, 1.0, False, True)
        turns = [track.view(i / 100)[1][0] for i in range(601)]
        self.assertLess(max(abs(b - a) for a, b in zip(turns, turns[1:])), 0.03)
        for points in ([self.point(0, 5), self.point(2, 5)], [self.point(0, 5)]):  # nothing moves at all
            self.assertAlmostEqual(self.path.Track(points, 1.0, True, True).view(1.0)[0][0], 5.0)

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
        from unified import unified_core
        self.assertEqual(sorted(unified_core.STUDIO_SCRIPTS), sorted(path.name for path in STUDIO.glob("*.py")))
        for path in STUDIO.glob("*.py"):
            check_py27_source_syntax(path.read_text(encoding="utf-8"))

    def test_cinema_state_matches_the_proxy(self):
        import struct
        spec = importlib.util.spec_from_file_location("studio_cinema", STUDIO / "cinema.py")
        cinema = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cinema)
        header = (ROOT / "shadows/proxy/cinema.h").read_text(encoding="utf-8")
        self.assertEqual(struct.calcsize(cinema.FORMAT), 96)
        self.assertIn("sizeof(StateShm) == 96", header)
        self.assertIn("0x46434757u", header)  # WGCF, little-endian
        self.assertEqual(struct.unpack("<I", cinema.MAGIC)[0], 0x46434757)
        for name in cinema.NAMES:
            self.assertEqual(len(cinema.pack(cinema.film(name), 1)), 96)

    def test_scripts_only_import_modules_the_game_has(self):
        # All of these have been seen working in the game. It lacks others, such as ctypes.
        known = {"mmap", "copy", "json", "math", "os", "struct", "sys", "tempfile", "time", "traceback"}
        for path in (*STUDIO.glob("*.py"), STUDIO.parent / "mod_wotgim_replay_cam.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else (
                    [node.module] if isinstance(node, ast.ImportFrom) and not node.level else [])
                used = {name.split(".")[0] for name in names} & sys.stdlib_module_names
                self.assertLessEqual(used, known, path.name)

    def test_letters_match_their_texture(self):
        from unified.replay_lab import studio_art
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
