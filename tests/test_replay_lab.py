"""Unit tests for Replay Lab (Phase 1 store/mod/core packaging and Phase 2 HTTP API)."""

import importlib
import json
import math
import os
import shutil
import struct
import sys
import tempfile
import threading
import types
import unittest
import zipfile
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
for rel in ("textures/scripts", "shadows", "unified"):
    p = str(REPO_ROOT / rel)

from textures.scripts import app_paths  # noqa: E402
from unified import replay_lab  # noqa: E402
from unified import unified_core  # noqa: E402
from unified import verify_unified  # noqa: E402
from unified import web_gui  # noqa: E402
from textures.scripts import wot_common  # noqa: E402
from unified.garage_sync.py27_pyc import PY27_MAGIC, build_py27_exec_pyc, check_py27_source_syntax  # noqa: E402


def _make_wotreplay_bytes(meta: dict) -> bytes:
    raw = json.dumps(meta).encode("utf-8")
    return struct.pack("<II", 0x11323212, 1) + struct.pack("<I", len(raw)) + raw


class _EventSlot:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, fn):
        if fn not in self.handlers:
            self.handlers.append(fn)
        return self

    def __isub__(self, fn):
        self.handlers = [h for h in self.handlers if h != fn]
        return self

    def fire(self, *args, **kwargs):
        for fn in list(self.handlers):
            fn(*args, **kwargs)


def _settler(mod, cam):
    """Returns a function that runs the camera until its zoom stops moving."""
    now = [1000.0]
    mod._clock = lambda: now[0]

    def settle():
        for _ in range(60):
            now[0] += 0.05
            cam._update()
    return settle


def _install_fake_wot_modules():
    saved = {}
    created_names = [
        "BigWorld",
        "BattleReplay",
        "Keys",
        "Math",
        "math_utils",
        "AvatarInputHandler",
        "AvatarInputHandler.control_modes",
        "AvatarInputHandler.VideoCamera",
        "ReplayEvents",
        "debug_utils",
        "gui",
        "gui.InputHandler",
        "gui.battle_control",
        "gui.battle_control.avatar_getter",
        "gui.battle_control.controllers",
        "gui.battle_control.controllers.prebattle_highlights",
        "gui.battle_control.controllers.prebattle_highlights.controller",
        "gui.game_loading",
        "gui.game_loading.settings",
        "gui.shared",
        "gui.shared.events",
        "helpers",
        "helpers.dependency",
        "messenger",
        "skeletons",
        "skeletons.gui",
        "skeletons.gui.app_loader",
        "frameworks",
        "frameworks.wulf",
        "gui.Scaleform",
        "gui.Scaleform.framework",
    ]
    for name in created_names:
        saved[name] = sys.modules.get(name)

    state = {
        "now": 1000.0,
        "playing": True,
        "recording": False,
        "callbacks": [],
        "next_cb_id": 1,
        "cancelled_cbs": [],
        "toasts": [],
        "quit_called": False,
        "screenshots": [],
        "hud_visible": True,
        "gui_events": [],
        "avatar_vis": [],
        "fov": 1.0472,
        "world_draw": True,
        "world_draw_calls": [],
    }

    class _FakeVec3:
        def __init__(self, x=0.0, y=0.0, z=0.0):
            self.x = float(x)
            self.y = float(y)
            self.z = float(z)

        def __getitem__(self, idx):
            return (self.x, self.y, self.z)[idx]

    class _FakeMatrix:
        def __init__(self, src=None):
            if isinstance(src, _FakeMatrix):
                self.translation = _FakeVec3(src.translation.x, src.translation.y, src.translation.z)
                self.yaw = src.yaw
                self.pitch = src.pitch
                self.roll = src.roll
            else:
                self.translation = _FakeVec3(10.0, 20.0, 30.0)
                self.yaw = 0.5
                self.pitch = -0.1
                self.roll = 0.0
            self.inverted = False

        def invert(self):
            self.inverted = True

    class _FakeVideoCam:
        mouse_calls = []
        update_calls = 0

        def __init__(self):
            self._position = _FakeVec3(10.0, 20.0, 30.0)
            self._ypr = _FakeVec3(0.5, -0.1, 0.0)
            self._movementSensor = SimpleNamespace(
                sensitivity=10.0,
                currentVelocity=_FakeVec3(0.0, 0.0, 0.0),
            )
            self._zoomSensor = SimpleNamespace(currentVelocity=0.0)
            self.cam_set_calls = []
            self._cam = SimpleNamespace(set=lambda mat: self.cam_set_calls.append(mat))
            self.reset_calls = 0
            self.view_provider_calls = []
            self.view_matrix_calls = []
            self.move_delta_on_update = None
            self.fov_on_update = None

        def resetMovement(self):
            self.reset_calls += 1

        def _setupCameraViewProvider(self, ypr, pos):
            self.view_provider_calls.append((ypr, pos))

        def setViewMatrix(self, mat):
            self.view_matrix_calls.append(mat)

        def handleMouseEvent(self, dx, dy, dz):
            _FakeVideoCam.mouse_calls.append((dx, dy, dz))

        def _update(self):
            _FakeVideoCam.update_calls += 1
            if self.fov_on_update is not None:
                proj.fov = float(self.fov_on_update)
            if self.move_delta_on_update is not None:
                self._position = _FakeVec3(
                    self._position.x + self.move_delta_on_update[0],
                    self._position.y + self.move_delta_on_update[1],
                    self._position.z + self.move_delta_on_update[2],
                )

    video_cam = _FakeVideoCam()

    class _FakeAIH:
        def __init__(self):
            self.ctrlModeName = "arcade"
            self.ctrl = SimpleNamespace(camera=video_cam)
            self.mode_changes = []

        def onControlModeChanged(self, mode, **kwargs):
            self.ctrlModeName = mode
            self.mode_changes.append((mode, kwargs))

    aih = _FakeAIH()
    arena = SimpleNamespace(
        arenaType=SimpleNamespace(geometryName="01_karelia", name="Karelia"),
        vehicles={7: {"vehicleType": SimpleNamespace(type=SimpleNamespace(shortUserString="IS-7", name="R45_IS-7"))}},
    )
    player = SimpleNamespace(inputHandler=aih, arena=arena, playerVehicleID=7, inWorld=True, isOnArena=True)
    view_mat = _FakeMatrix()
    view_mat.translation = _FakeVec3(1.0, 2.0, 3.0)
    inv_mat = _FakeMatrix()
    proj = SimpleNamespace(fov=1.0472)

    def _cb(delay, fn):
        cb_id = state["next_cb_id"]
        state["next_cb_id"] += 1
        state["callbacks"].append([cb_id, state["now"] + float(delay), fn, False])
        return cb_id

    def _cancel_cb(cb_id):
        state["cancelled_cbs"].append(cb_id)
        for item in state["callbacks"]:
            if item[0] == cb_id:
                item[3] = True

    def _screenshot(fmt, prefix):
        state["screenshots"].append((fmt, prefix))
        out_dir = os.path.dirname(prefix)
        os.makedirs(out_dir, exist_ok=True)
        Image.new("RGB", (8, 8), (12, 34, 56)).save(prefix + "000.png", format="PNG")

    def _world_draw_enabled(flag):
        state["world_draw"] = bool(flag)
        state["world_draw_calls"].append(bool(flag))

    bw = types.ModuleType("BigWorld")
    bw.player = lambda: player
    bw.camera = lambda: SimpleNamespace(matrix=view_mat, invViewMatrix=inv_mat)
    bw.projection = lambda: proj
    bw.callback = _cb
    bw.cancelCallback = _cancel_cb
    bw.screenShot = _screenshot
    bw.worldDrawEnabled = _world_draw_enabled
    bw.quit = lambda: state.__setitem__("quit_called", True)
    bw.isKeyDown = lambda _k: False

    class _FakeBattleReplay:
        def __init__(self):
            self._BattleReplay__fileName = "C:/replays/match.wotreplay"
            self.isRecording = False
            self.isControllingCamera = True
            self.isTimeWarpInProgress = False
            self.isClientReady = True
            self.currentTime = 83.4
            self.accepted_version = False
            self.orig_version_calls = 0
            self.orig_loading_calls = 0
            self.orig_ready_calls = 0
            self.warped_to = []
            self.speed_idxs = []
            self.mouse_calls = []

        def handleMouseEvent(self, dx, dy, dz):
            self.mouse_calls.append((dx, dy, dz))
            return bool(self.isControllingCamera and dz != 0)

        def _BattleReplay__showInfoMessage(self, msg):
            state["toasts"].append(msg)

        def stopCameraControl(self):
            self.isControllingCamera = False

        def timeWarp(self, t):
            self.warped_to.append(t)

        def setPlaybackSpeedIdx(self, idx):
            self.speed_idxs.append(idx)

        def acceptVersionDiffering(self):
            self.accepted_version = True

        def onClientVersionDiffers(self):
            self.orig_version_calls += 1

        def onBattleLoadingFinished(self):
            self.orig_loading_calls += 1

        def onClientReady(self):
            self.orig_ready_calls += 1

    ctrl = _FakeBattleReplay()
    br_mod = types.ModuleType("BattleReplay")
    br_mod.BattleReplay = _FakeBattleReplay
    br_mod.g_replayCtrl = ctrl
    br_mod.isPlaying = lambda: bool(state["playing"])

    ih_mod = types.ModuleType("gui.InputHandler")
    ih_mod.g_instance = SimpleNamespace(onKeyDown=_EventSlot())

    keys_mod = types.ModuleType("Keys")
    keys_mod.KEY_F3 = 61
    keys_mod.KEY_F8 = 66
    keys_mod.KEY_F9 = 67
    keys_mod.KEY_LCONTROL = 29
    keys_mod.KEY_RCONTROL = 157
    keys_mod.KEY_LALT = 56
    keys_mod.KEY_RALT = 184
    keys_mod.KEY_LSHIFT = 42
    keys_mod.KEY_RSHIFT = 54
    keys_mod.KEY_MIDDLEMOUSE = 258
    keys_mod.KEY_LBRACKET = 26
    keys_mod.KEY_RBRACKET = 27
    keys_mod.KEY_BACKSLASH = 43
    keys_mod.KEY_W = 17
    keys_mod.KEY_S = 31
    keys_mod.KEY_A = 30
    keys_mod.KEY_D = 32
    keys_mod.KEY_Q = 16
    keys_mod.KEY_E = 18
    keys_mod.KEY_R = 19
    keys_mod.KEY_F = 33
    keys_mod.KEY_INSERT = 210
    keys_mod.KEY_DELETE = 211

    math_mod = types.ModuleType("Math")
    math_mod.Matrix = _FakeMatrix
    math_mod.Vector3 = _FakeVec3

    math_utils_mod = types.ModuleType("math_utils")
    math_utils_mod.createRTMatrix = lambda ypr, pos: _FakeMatrix()

    aih_pkg = types.ModuleType("AvatarInputHandler")
    aih_cm = types.ModuleType("AvatarInputHandler.control_modes")
    aih_cm.CTRL_MODE_NAME = SimpleNamespace(VIDEO="video", ARCADE="arcade")
    aih_vc = types.ModuleType("AvatarInputHandler.VideoCamera")
    aih_vc.VideoCamera = _FakeVideoCam

    re_mod = types.ModuleType("ReplayEvents")
    re_mod.g_replayEvents = SimpleNamespace(
        onTimeWarpStart=_EventSlot(),
        onTimeWarpFinish=_EventSlot(),
        onReplayTerminated=_EventSlot(),
    )

    dbg_mod = types.ModuleType("debug_utils")
    dbg_mod.LOG_WARNING = lambda msg: state["toasts"].append("WARN:" + msg)
    dbg_mod.LOG_NOTE = lambda _msg: None

    msg_mod = types.ModuleType("messenger")
    msg_mod.MessengerEntry = SimpleNamespace(
        g_instance=SimpleNamespace(
            gui=SimpleNamespace(addClientMessage=lambda msg: state["toasts"].append(msg))
        )
    )

    class _FakeBattlePage:
        def isGuiVisible(self):
            return state["hud_visible"]

        def _toggleGuiVisible(self):
            state["hud_visible"] = not state["hud_visible"]

    battle_page = _FakeBattlePage()
    app_loader = SimpleNamespace(
        getDefBattleApp=lambda: SimpleNamespace(
            containerManager=SimpleNamespace(getView=lambda _layer: battle_page)
        )
    )
    helpers_pkg = types.ModuleType("helpers")
    dep_mod = types.ModuleType("helpers.dependency")
    dep_mod.instance = lambda _iface: app_loader

    skel_pkg = types.ModuleType("skeletons")
    skel_gui = types.ModuleType("skeletons.gui")
    skel_al = types.ModuleType("skeletons.gui.app_loader")
    skel_al.IAppLoader = object()

    gui_pkg = types.ModuleType("gui")
    gui_pkg.InputHandler = ih_mod
    gui_bc = types.ModuleType("gui.battle_control")
    gui_ag = types.ModuleType("gui.battle_control.avatar_getter")
    gui_ag.setComponentsVisibility = lambda v: state["avatar_vis"].append(v)

    gui_sh = types.ModuleType("gui.shared")
    gui_sh.EVENT_BUS_SCOPE = SimpleNamespace(BATTLE="battle")
    gui_sh.g_eventBus = SimpleNamespace(handleEvent=lambda ev, scope=None: state["gui_events"].append((ev, scope)))

    class _FakeGameEvent:
        GUI_VISIBILITY = "gui_visibility"

        def __init__(self, event_type, ctx):
            self.eventType = event_type
            self.ctx = ctx

    gui_ev = types.ModuleType("gui.shared.events")
    gui_ev.GameEvent = _FakeGameEvent

    fw_pkg = types.ModuleType("frameworks")
    fw_wulf = types.ModuleType("frameworks.wulf")
    fw_wulf.WindowLayer = SimpleNamespace(VIEW="view")

    sf_pkg = types.ModuleType("gui.Scaleform")
    sf_fw = types.ModuleType("gui.Scaleform.framework")
    sf_fw.ViewTypes = SimpleNamespace(VIEW="view")

    class _FakeGameLoadingSettings:
        def getLogos(self):
            return ("wg_logo",)

    gui_gl = types.ModuleType("gui.game_loading")
    gui_gl_settings = types.ModuleType("gui.game_loading.settings")
    gui_gl_settings.GameLoadingSettings = _FakeGameLoadingSettings

    class _FakePrebattleHighlightsController:
        def __init__(self):
            self.orig_start_calls = 0
            self.skip_calls = 0

        def _PrebattleHighlightsController__start(self):
            self.orig_start_calls += 1

        def _PrebattleHighlightsController__skipPrebattleHighlights(self):
            self.skip_calls += 1

    gui_bc_ctrls = types.ModuleType("gui.battle_control.controllers")
    gui_bc_pbh = types.ModuleType("gui.battle_control.controllers.prebattle_highlights")
    gui_bc_pbh_ctrl = types.ModuleType("gui.battle_control.controllers.prebattle_highlights.controller")
    gui_bc_pbh_ctrl.PrebattleHighlightsController = _FakePrebattleHighlightsController

    mapping = {
        "BigWorld": bw,
        "BattleReplay": br_mod,
        "Keys": keys_mod,
        "Math": math_mod,
        "math_utils": math_utils_mod,
        "AvatarInputHandler": aih_pkg,
        "AvatarInputHandler.control_modes": aih_cm,
        "AvatarInputHandler.VideoCamera": aih_vc,
        "ReplayEvents": re_mod,
        "debug_utils": dbg_mod,
        "gui": gui_pkg,
        "gui.InputHandler": ih_mod,
        "gui.battle_control": gui_bc,
        "gui.battle_control.avatar_getter": gui_ag,
        "gui.battle_control.controllers": gui_bc_ctrls,
        "gui.battle_control.controllers.prebattle_highlights": gui_bc_pbh,
        "gui.battle_control.controllers.prebattle_highlights.controller": gui_bc_pbh_ctrl,
        "gui.game_loading": gui_gl,
        "gui.game_loading.settings": gui_gl_settings,
        "gui.shared": gui_sh,
        "gui.shared.events": gui_ev,
        "helpers": helpers_pkg,
        "helpers.dependency": dep_mod,
        "messenger": msg_mod,
        "skeletons": skel_pkg,
        "skeletons.gui": skel_gui,
        "skeletons.gui.app_loader": skel_al,
        "frameworks": fw_pkg,
        "frameworks.wulf": fw_wulf,
        "gui.Scaleform": sf_pkg,
        "gui.Scaleform.framework": sf_fw,
    }
    sys.modules.update(mapping)

    def _advance_time(dt):
        target = state["now"] + dt
        while True:
            due = [
                item for item in state["callbacks"]
                if not item[3] and item[1] <= target + 1e-9
            ]
            if not due:
                break
            due.sort(key=lambda item: (item[1], item[0]))
            item = due[0]
            item[3] = True
            state["now"] = item[1]
            item[2]()
        state["now"] = target

    def _cleanup():
        for name, old in saved.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old

    return {
        "state": state,
        "ctrl": ctrl,
        "aih": aih,
        "player": player,
        "video_cam": video_cam,
        "VideoCamera": _FakeVideoCam,
        "view_mat": view_mat,
        "inv_mat": inv_mat,
        "bw": bw,
        "proj": proj,
        "ih": ih_mod.g_instance,
        "replay_events": re_mod.g_replayEvents,
        "keys": keys_mod,
        "GameLoadingSettings": _FakeGameLoadingSettings,
        "PrebattleHighlightsController": _FakePrebattleHighlightsController,
        "advance_time": _advance_time,
        "cleanup": _cleanup,
    }


class TestReplayLabStore(unittest.TestCase):
    def test_wotreplay_metadata_parser_and_listing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            replays_dir = root / "replays"
            replays_dir.mkdir()

            good = replays_dir / "good.wotreplay"
            good.write_bytes(_make_wotreplay_bytes({
                "mapName": "01_karelia",
                "mapDisplayName": "Karelia",
                "playerVehicle": "ussr-R45_IS-7",
                "clientVersionFromExe": "2.4.2.0",
                "dateTime": "08.12.2026 23:00:00",
                "battleType": 1,
            }))
            bad_magic = replays_dir / "bad.wotreplay"
            bad_magic.write_bytes(b"NOTAREPLAY123456")
            truncated = replays_dir / "temp.wotreplay"
            truncated.write_bytes(struct.pack("<III", 0x11323212, 1, 500) + b"{")

            os.utime(bad_magic, (1000, 1000))
            os.utime(good, (2000, 2000))
            os.utime(truncated, (1500, 1500))

            parsed = replay_lab.parse_wotreplay_metadata(str(good))
            self.assertTrue(parsed["valid"])
            self.assertEqual(parsed["map_name"], "01_karelia")
            self.assertEqual(parsed["map_display_name"], "Karelia")
            self.assertEqual(parsed["vehicle"], "ussr-R45_IS-7")
            self.assertEqual(parsed["replay_version"], "2.4.2.0")
            self.assertEqual(parsed["battle_type"], 1)

            self.assertFalse(replay_lab.parse_wotreplay_metadata(str(bad_magic))["valid"])
            self.assertFalse(replay_lab.parse_wotreplay_metadata(str(truncated))["valid"])

            listed = replay_lab.list_client_replays(str(root), limit=2)
            self.assertEqual([item["filename"] for item in listed], ["good.wotreplay", "temp.wotreplay"])
            for number in range(110):
                (replays_dir / f"more{number}.wotreplay").write_bytes(good.read_bytes())
            self.assertEqual(len(replay_lab.list_client_replays(str(root), limit=0)), 113)

    def test_battle_result_comes_from_the_second_block(self):
        def result_block(winner, **mine):
            entry = {"team": 1, "damageDealt": 3762, "kills": 3, "markOfMastery": 4, **mine}
            return [{"common": {"winnerTeam": winner}, "personal": {"5505": entry, "avatar": {"team": 1}}}, {}, {}]

        def parse(second):
            first = json.dumps({"mapName": "01_karelia"}).encode("utf-8")
            data = struct.pack("<III", 0x11343212, 2, len(first)) + first + second
            path.write_bytes(data)
            return replay_lab.parse_wotreplay_metadata(str(path))

        def packed(block):
            raw = json.dumps(block).encode("utf-8")
            return struct.pack("<I", len(raw)) + raw

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.wotreplay"
            self.assertEqual(parse(packed(result_block(1)))["result"],
                             {"outcome": "win", "damage": 3762, "kills": 3, "mastery": 4})
            self.assertEqual(parse(packed(result_block(2)))["result"]["outcome"], "loss")
            self.assertEqual(parse(packed(result_block(0)))["result"]["outcome"], "draw")
            # A damaged or unknown result leaves it out, but the replay is still listed.
            for broken in (b"", b"\x01", struct.pack("<I", 9999) + b"[]", struct.pack("<I", 2) + b"{x",
                           packed([]), packed({"a": 1}), packed([{"personal": {}, "common": {"winnerTeam": 1}}]),
                           packed(result_block(1, damageDealt=None))):
                with self.subTest(broken=broken[:20]):
                    parsed = parse(broken)
                    self.assertTrue(parsed["valid"])
                    self.assertEqual(parsed["map_name"], "01_karelia")
                    self.assertIsNone(parsed["result"])
            path.write_bytes(_make_wotreplay_bytes({"mapName": "01_karelia"}))
            self.assertIsNone(replay_lab.parse_wotreplay_metadata(str(path))["result"])

    def test_launch_replay_and_is_wot_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            game_dir = Path(tmp) / "wot"
            (game_dir / "win64").mkdir(parents=True)
            exe = game_dir / "win64" / "WorldOfTanks.exe"
            exe.write_bytes(b"MZ")
            replay = game_dir / "replays" / "demo.wotreplay"
            replay.parent.mkdir(parents=True)
            replay.write_bytes(_make_wotreplay_bytes({"mapName": "01_karelia"}))

            with mock.patch("unified.running_instances.is_process_running", return_value=True):
                self.assertTrue(replay_lab.is_wot_running())
                with self.assertRaises(RuntimeError):
                    replay_lab.launch_replay(str(game_dir), str(replay))

            with mock.patch("unified.replay_lab.store.is_wot_running", return_value=False), \
                 mock.patch("unified.replay_lab.store.subprocess.Popen", return_value=SimpleNamespace(pid=4321)) as popen_mock:
                res = replay_lab.launch_replay(str(game_dir), str(replay))
            self.assertTrue(res["ok"])
            self.assertEqual(res["pid"], 4321)
            self.assertEqual(res["replay_path"], str(replay))
            popen_mock.assert_called_once()

    def test_lightweight_status_uses_snapshot_not_tasklist(self):
        with mock.patch("unified.replay_lab.store.subprocess.run") as run_mock, \
             mock.patch("unified.running_instances.is_process_running", return_value=True) as snap_mock:
            self.assertTrue(replay_lab.is_wot_running(lightweight=True))
        run_mock.assert_not_called()
        snap_mock.assert_called_once_with("WorldOfTanks.exe")
        with mock.patch("unified.replay_lab.store.subprocess.run") as run_mock, \
             mock.patch("unified.running_instances.is_process_running", side_effect=OSError):
            self.assertFalse(replay_lab.is_wot_running(lightweight=True))
        run_mock.assert_not_called()

    def test_default_check_and_launch_use_snapshot_and_fail_closed(self):
        with mock.patch("unified.replay_lab.store.subprocess.run") as run_mock, \
             mock.patch("unified.running_instances.is_process_running", return_value=False) as snap_mock:
            self.assertFalse(replay_lab.is_wot_running())
        run_mock.assert_not_called()
        snap_mock.assert_called_once_with("WorldOfTanks.exe")
        with mock.patch("unified.running_instances.is_process_running", return_value=True), \
             self.assertRaises(RuntimeError):
            replay_lab.launch_replay("C:/nowhere", "C:/nowhere/x.wotreplay")
        from unified import running_instances
        with mock.patch("unified.running_instances.is_process_running", side_effect=OSError), \
             self.assertRaises(RuntimeError):
            running_instances.is_wot_running()


class TestReplayCamModAndPackaging(unittest.TestCase):
    def test_mod_passes_py27_syntax_and_no_os_replace(self):
        src_path = REPO_ROOT / "unified" / "replay_lab" / "mod_wotgim_replay_cam.py"
        src = src_path.read_text(encoding="utf-8")
        self.assertNotIn("os.replace", src)
        check_py27_source_syntax(src)
        pyc = build_py27_exec_pyc(src, filename="mod_wotgim_replay_cam.py")
        self.assertEqual(pyc[:4], PY27_MAGIC)

    def test_mod_safety_gate_and_free_cam_hotkeys(self):
        src = (REPO_ROOT / "unified" / "replay_lab" / "mod_wotgim_replay_cam.py").read_text(encoding="utf-8")
        self.assertIn("from gui import InputHandler", src)
        self.assertNotIn("\nimport InputHandler\n", src)

        env = _install_fake_wot_modules()
        try:
            sys.modules.pop("unified.replay_lab.mod_wotgim_replay_cam", None)
            import unified.replay_lab.mod_wotgim_replay_cam as mod

            mod.init()

            def key_ev(key, ctrl=False, alt=False):
                return SimpleNamespace(
                    key=key,
                    isKeyDown=lambda: True,
                    isCtrlDown=lambda: ctrl,
                    isAltDown=lambda: alt,
                )

            # Safety gate: live battle (not playing or recording=True) blocks everything
            env["state"]["playing"] = False
            env["ih"].onKeyDown.fire(key_ev(env["keys"].KEY_F3))
            self.assertEqual(env["aih"].ctrlModeName, "arcade")
            env["state"]["playing"] = True
            env["ctrl"].isRecording = True
            env["ih"].onKeyDown.fire(key_ev(env["keys"].KEY_F3))
            self.assertEqual(env["aih"].ctrlModeName, "arcade")
            env["ctrl"].isRecording = False

            # Ctrl+F3 must NOT toggle free cam, F3 does toggle ON then OFF
            env["ih"].onKeyDown.fire(key_ev(env["keys"].KEY_F3, ctrl=True))
            self.assertEqual(env["aih"].ctrlModeName, "arcade")

            env["ih"].onKeyDown.fire(key_ev(env["keys"].KEY_F3))
            self.assertEqual(env["aih"].ctrlModeName, "video")
            self.assertFalse(env["ctrl"].isControllingCamera)
            self.assertIn("Free Camera ON", env["state"]["toasts"][-1])

            # Repeated F3 key event must NOT toggle back off
            env["ih"].onKeyDown.fire(SimpleNamespace(
                key=env["keys"].KEY_F3,
                isKeyDown=lambda: True,
                isRepeatedEvent=lambda: True,
                isCtrlDown=lambda: False,
                isAltDown=lambda: False,
            ))
            self.assertEqual(env["aih"].ctrlModeName, "video")

            # F3 toggles OFF back to arcade
            env["ih"].onKeyDown.fire(key_ev(env["keys"].KEY_F3))
            self.assertEqual(env["aih"].ctrlModeName, "arcade")

            mod.fini()
            self.assertEqual(env["ih"].onKeyDown.handlers, [])
            self.assertEqual(env["replay_events"].onTimeWarpStart.handlers, [])
            self.assertEqual(env["replay_events"].onTimeWarpFinish.handlers, [])
            self.assertEqual(env["replay_events"].onReplayTerminated.handlers, [])
        finally:
            sys.modules.pop("unified.replay_lab.mod_wotgim_replay_cam", None)
            env["cleanup"]()

    def test_standalone_camera_studio_packaging_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch("shadows.profile_apply.is_wot_running", return_value=False):
            root = Path(tmp)
            pkg_dir = root / "res" / "packages"
            pkg_dir.mkdir(parents=True)
            mods_dir = root / "mods" / "2.4.2.0"
            mods_dir.mkdir(parents=True)
            (root / "version.xml").write_text("<version.xml><version> v.2.4.2.0 #1 </version></version.xml>", encoding="utf-8")
            (root / "res" / "engine_config.xml").write_bytes(
                wot_common.encode_packed_xml(wot_common.BWNode("root", wot_common.TYPE_SECTION))
            )
            with zipfile.ZipFile(pkg_dir / "misc.pkg", "w", compression=zipfile.ZIP_STORED) as zf:
                tdl = wot_common.BWNode("root", wot_common.TYPE_SECTION)
                vdir = wot_common.BWNode("directory", wot_common.TYPE_SECTION)
                vdir.children.append(wot_common.BWNode("path", wot_common.TYPE_STRING, "vehicles"))
                tdl.children.append(vdir)
                zf.writestr("system/data/texture_detail_levels.xml", wot_common.encode_packed_xml(tdl))

            out_dir = root / "out"
            out_dir.mkdir()
            cfg = {
                "game_dir": str(root),
                "profile": "stock",
                "tanks": [],
                "include_camos": False,
                "replay_cam_enabled": True,
                "shadows": {
                    "profile": "stock",
                    "dynamic_shadows": False,
                    "soft_scenery_shadows": False,
                    "water_effects": False,
                    "terrain_visuals": False,
                },
            }

            # Core no longer contains Camera Studio and its signature does not depend on replay_cam_enabled
            core_res = unified_core.build_unified_core_wotmod(str(root), cfg, out_dir=str(out_dir))
            with zipfile.ZipFile(core_res["path"]) as zf:
                self.assertNotIn(unified_core.REPLAY_CAM_MOD_ENTRY, zf.namelist())
                self.assertFalse([name for name in zf.namelist() if "wotgim_studio" in name])
            cfg_off = {**cfg, "replay_cam_enabled": False}
            self.assertTrue(unified_core.core_archive_matches(core_res["path"], str(root), cfg_off))

            # Standalone package build
            studio_res = replay_lab.build_camera_studio_wotmod(str(out_dir))
            studio_path = Path(studio_res["path"])
            self.assertTrue(replay_lab.is_camera_studio_archive(studio_path))
            self.assertTrue(replay_lab.camera_studio_archive_matches(studio_path))
            with zipfile.ZipFile(studio_path) as zf:
                info = zf.getinfo(replay_lab.REPLAY_CAM_MOD_ENTRY)
                self.assertEqual(info.compress_type, zipfile.ZIP_STORED)
                self.assertEqual(zf.read(replay_lab.REPLAY_CAM_MOD_ENTRY)[:4], PY27_MAGIC)
                for name in replay_lab.STUDIO_SCRIPTS:
                    self.assertEqual(zf.read(f"{replay_lab.STUDIO_PACKAGE}/{name}c")[:4], PY27_MAGIC)
                self.assertEqual(zf.read("res/gui/wotgim_studio/back.dds")[:4], b"DDS ")

            # Status before sync -> action == "sync"
            st_before = verify_unified.get_unified_status(str(root), str(out_dir), cfg, prefs_path=str(root / "prefs.xml"))
            self.assertTrue(st_before["replay_studio"]["built"])
            self.assertFalse(st_before["replay_studio"]["installed"])
            self.assertEqual(st_before["replay_studio"]["action"], "sync")

            # Sync via apply_unified
            with mock.patch("shadows.profile_apply.is_wot_running", return_value=False):
                unified_core.apply_unified(str(root), cfg, out_dir=str(out_dir), build_missing_textures=False)
            installed_studio = mods_dir / replay_lab.REPLAY_STUDIO_WOTMOD
            self.assertTrue(installed_studio.is_file())
            st_after = verify_unified.get_unified_status(str(root), str(out_dir), cfg, prefs_path=str(root / "prefs.xml"))
            self.assertTrue(st_after["replay_studio"]["synced"])
            self.assertEqual(st_after["replay_studio"]["action"], "")

            # Disabling removes it cleanly on cleanup
            plan_off = unified_core.plan_sync(str(root), str(out_dir), cfg_off)
            self.assertEqual(plan_off["replay_studio_action"], "remove")
            unified_core.cleanup_sync_packages(str(mods_dir), str(out_dir), plan_off)
            self.assertFalse(installed_studio.exists())

            # restore_stock removes owned archive but preserves unowned archive with same filename
            shutil.copyfile(studio_path, installed_studio)
            self.assertTrue(installed_studio.is_file())
            with mock.patch("shadows.profile_apply.is_wot_running", return_value=False):
                res_restore = unified_core.restore_stock(str(root), cfg, out_dir=str(out_dir))
            self.assertIn(replay_lab.REPLAY_STUDIO_WOTMOD, res_restore["removed_mods"])
            self.assertFalse(installed_studio.exists())

            wot_common.write_wotmod_stored(str(installed_studio), {"res/foreign.txt": b"1"}, meta={"id": "other.mod"})
            st_unowned = replay_lab.camera_studio_package_status(str(out_dir), str(mods_dir), cfg)
            self.assertIn("unowned", st_unowned["error"].lower())
            with mock.patch("shadows.profile_apply.is_wot_running", return_value=False):
                res_unowned = unified_core.restore_stock(str(root), cfg, out_dir=str(out_dir))
            self.assertNotIn(replay_lab.REPLAY_STUDIO_WOTMOD, res_unowned["removed_mods"])
            self.assertTrue(installed_studio.is_file())

    def test_prebattle_f3_bypasses_arena_started_and_passes_view_matrix(self):
        env = _install_fake_wot_modules()
        try:
            sys.modules.pop("unified.replay_lab.mod_wotgim_replay_cam", None)
            mod = importlib.import_module("unified.replay_lab.mod_wotgim_replay_cam")
            mod.init()

            aih = env["aih"]
            aih._AvatarInputHandler__isArenaStarted = False
            aih.ctrlModeName = "strategic"

            def strict_on_mode_changed(mode, **kwargs):
                if not getattr(aih, "_AvatarInputHandler__isArenaStarted", True):
                    return
                aih.ctrlModeName = mode
                aih.mode_changes.append((mode, kwargs))

            aih.onControlModeChanged = strict_on_mode_changed

            key_ev = lambda key: SimpleNamespace(
                key=key,
                isKeyDown=lambda: True,
                isCtrlDown=lambda: False,
                isAltDown=lambda: False,
            )

            env["ih"].onKeyDown.fire(key_ev(env["keys"].KEY_F3))
            self.assertEqual(aih.ctrlModeName, "video")
            self.assertFalse(aih._AvatarInputHandler__isArenaStarted)
            self.assertEqual(len(aih.mode_changes), 1)
            mode, kwargs = aih.mode_changes[0]
            self.assertEqual(mode, "video")
            self.assertAlmostEqual(kwargs["transitionDuration"], 0.0)
            self.assertEqual(kwargs["prevModeName"], "strategic")
            self.assertEqual(kwargs["camMatrix"].translation.x, env["view_mat"].translation.x)
            self.assertIn("Free Camera ON", env["state"]["toasts"][-1])

            # CapsLock+F3 while already in video mode must NOT double-toggle OFF
            env["keys"].KEY_CAPSLOCK = 58
            env["bw"].isKeyDown = lambda k: k == 58
            env["ih"].onKeyDown.fire(key_ev(env["keys"].KEY_F3))
            self.assertEqual(aih.ctrlModeName, "video")
            env["bw"].isKeyDown = lambda _k: False

            # F3 toggles OFF back to strategic even while __isArenaStarted is False
            env["ih"].onKeyDown.fire(key_ev(env["keys"].KEY_F3))
            self.assertEqual(aih.ctrlModeName, "strategic")
            self.assertFalse(aih._AvatarInputHandler__isArenaStarted)

            # If onControlModeChanged refuses video mode, log warning and do NOT toast ON
            aih.onControlModeChanged = lambda *_a, **_kw: None
            toasts_before = len(env["state"]["toasts"])
            env["ih"].onKeyDown.fire(key_ev(env["keys"].KEY_F3))
            self.assertEqual(aih.ctrlModeName, "strategic")
            new_toasts = env["state"]["toasts"][toasts_before:]
            self.assertFalse(any("Free Camera ON" in t for t in new_toasts))
            self.assertTrue(any("WARN:" in t and "Could not enter video mode" in t for t in new_toasts))
            mod.fini()
        finally:
            sys.modules.pop("unified.replay_lab.mod_wotgim_replay_cam", None)
            env["cleanup"]()

    def test_mouse_scroll_fov_zoom_and_alt_speed_and_live_gate(self):
        env = _install_fake_wot_modules()
        try:
            sys.modules.pop("unified.replay_lab.mod_wotgim_replay_cam", None)
            mod = importlib.import_module("unified.replay_lab.mod_wotgim_replay_cam")
            mod.init()

            cam = env["video_cam"]
            env["aih"].ctrlModeName = "video"
            env["proj"].fov = 1.0472
            cam._movementSensor.sensitivity = 10.0
            pressed = set()
            env["bw"].isKeyDown = lambda k: k in pressed

            settle = _settler(mod, cam)

            # Scroll up (dz=+120) zooms IN (smaller FOV) and passes dz=0 to original, with a slower mouse
            cam.handleMouseEvent(3, 4, 120)
            self.assertEqual(env["VideoCamera"].mouse_calls[-1], (1.5, 2.0, 0))
            settle()
            self.assertAlmostEqual(env["proj"].fov, 1.0472 * 0.91, places=5)

            # Scroll down (dz=-120) zooms OUT back to 1.0472
            cam.handleMouseEvent(0, 0, -120)
            settle()
            self.assertAlmostEqual(env["proj"].fov, 1.0472, places=5)
            self.assertEqual(env["VideoCamera"].mouse_calls[-1], (0, 0, 0))

            # Shift+Scroll uses fine step (0.975)
            pressed.add(env["keys"].KEY_LSHIFT)
            cam.handleMouseEvent(0, 0, 120)
            settle()
            self.assertAlmostEqual(env["proj"].fov, 1.0472 * 0.975, places=5)
            pressed.clear()

            # Middle mouse resets FOV to 1.0472
            env["ih"].onKeyDown.fire(SimpleNamespace(
                key=env["keys"].KEY_MIDDLEMOUSE,
                isKeyDown=lambda: True,
                isCtrlDown=lambda: False,
                isAltDown=lambda: False,
            ))
            settle()
            self.assertAlmostEqual(env["proj"].fov, 1.0472, places=5)
            self.assertIn("FOV reset", env["state"]["toasts"][-1])

            # Alt+Scroll changes _movementSensor.sensitivity without touching FOV
            pressed.add(env["keys"].KEY_LALT)
            cam.handleMouseEvent(0, 0, 120)
            self.assertAlmostEqual(env["proj"].fov, 1.0472, places=5)
            self.assertAlmostEqual(cam._movementSensor.sensitivity, 10.0 * 1.15, places=5)
            self.assertEqual(env["VideoCamera"].mouse_calls[-1], (0, 0, 0))
            pressed.clear()

            # Live battle (isPlaying=False) passes dz untouched and leaves FOV & sensitivity unchanged
            fov_before = env["proj"].fov
            sens_before = cam._movementSensor.sensitivity
            env["state"]["playing"] = False
            cam.handleMouseEvent(5, 6, 120)
            self.assertEqual(env["VideoCamera"].mouse_calls[-1], (5, 6, 120))
            self.assertAlmostEqual(env["proj"].fov, fov_before, places=6)
            self.assertAlmostEqual(cam._movementSensor.sensitivity, sens_before, places=6)

            mod.fini()
        finally:
            sys.modules.pop("unified.replay_lab.mod_wotgim_replay_cam", None)
            env["cleanup"]()

    def test_zoom_glides_and_the_mouse_slows_down_with_it(self):
        env = _install_fake_wot_modules()
        try:
            sys.modules.pop("unified.replay_lab.mod_wotgim_replay_cam", None)
            mod = importlib.import_module("unified.replay_lab.mod_wotgim_replay_cam")
            mod.init()
            cam, proj = env["video_cam"], env["proj"]
            env["aih"].ctrlModeName = "video"
            proj.fov = 1.0472
            now = [100.0]
            mod._clock = lambda: now[0]
            cam._update()

            def zoom_in(frame_time):
                """The zoom after each frame of 0.2 seconds, for one scroll step."""
                mod._desired_video_fov = mod._shown_video_fov = proj.fov = 1.0472
                cam.handleMouseEvent(0, 0, 120)
                self.assertAlmostEqual(proj.fov, 1.0472, places=6)
                seen = []
                for _ in range(int(round(0.2 / frame_time))):
                    now[0] += frame_time
                    cam.fov_on_update = 1.0472  # the game writes its own value first
                    cam._update()
                    seen.append(proj.fov)
                return seen

            slow, fast = zoom_in(0.02), zoom_in(0.005)
            for seen in (slow, fast):
                self.assertEqual(seen, sorted(seen, reverse=True))
                self.assertLess(max(a - b for a, b in zip([1.0472] + seen, seen)), 1.0472 * 0.09 * 0.2)
                self.assertGreater(seen[-1], 1.0472 * 0.91)
            self.assertAlmostEqual(slow[-1], fast[-1], places=6)  # the same speed at every frame rate

            proj.fov = mod._FOV_MIN
            cam.handleMouseEvent(100, 0, 0)
            self.assertAlmostEqual(env["VideoCamera"].mouse_calls[-1][0],
                                   50 * math.tan(0.06) / math.tan(0.5236), places=6)
            proj.fov = mod._FOV_MAX
            cam.handleMouseEvent(100, 0, 0)
            self.assertEqual(env["VideoCamera"].mouse_calls[-1][0], 50)
            mod.fini()
        finally:
            sys.modules.pop("unified.replay_lab.mod_wotgim_replay_cam", None)
            env["cleanup"]()

    def test_continuous_ypr_controls_and_level_roll(self):
        env = _install_fake_wot_modules()
        try:
            sys.modules.pop("unified.replay_lab.mod_wotgim_replay_cam", None)
            mod = importlib.import_module("unified.replay_lab.mod_wotgim_replay_cam")
            mod.init()

            cam = env["video_cam"]
            env["aih"].ctrlModeName = "video"
            cam._position = sys.modules["Math"].Vector3(10.0, 20.0, 30.0)
            cam._ypr = sys.modules["Math"].Vector3(0.0, 0.0, 0.0)
            pressed = set()
            env["bw"].isKeyDown = lambda k: k in pressed
            now = [1000.0]

            with mock.patch("unified.replay_lab.mod_wotgim_replay_cam._clock", lambda: now[0]):
                # Prime _last_rot_ts
                cam._update()

                # Roll CW via ']'
                pressed.add(env["keys"].KEY_RBRACKET)
                now[0] += 0.1
                cam._update()
                self.assertAlmostEqual(cam._ypr.z, 0.095, places=5)
                self.assertGreaterEqual(len(cam.view_provider_calls), 1)
                self.assertGreaterEqual(len(cam.cam_set_calls), 1)

                # Roll CCW via '['
                pressed.clear()
                pressed.add(env["keys"].KEY_LBRACKET)
                now[0] += 0.1
                cam._update()
                self.assertAlmostEqual(cam._ypr.z, 0.0, places=5)

                # Alt+W/S/A/D/Q/E adjusts pitch/yaw/roll and suppresses movement drift
                cam.move_delta_on_update = (5.0, 5.0, 5.0)
                cam._movementSensor.currentVelocity = sys.modules["Math"].Vector3(3.0, 4.0, 5.0)
                reset_before = cam.reset_calls
                pressed.clear()
                pressed.update([env["keys"].KEY_LALT, env["keys"].KEY_D, env["keys"].KEY_W, env["keys"].KEY_E])
                now[0] += 0.1
                cam._update()
                self.assertGreater(cam.reset_calls, reset_before)
                vel = cam._movementSensor.currentVelocity
                self.assertEqual((vel.x, vel.y, vel.z), (0.0, 0.0, 0.0))
                self.assertEqual((cam._position.x, cam._position.y, cam._position.z), (10.0, 20.0, 30.0))
                self.assertAlmostEqual(cam._ypr.x, 0.095, places=5)
                self.assertAlmostEqual(cam._ypr.y, -0.095, places=5)
                self.assertAlmostEqual(cam._ypr.z, 0.095, places=5)

                # Pitch clamping at [-1.52, 1.52]
                cam._ypr = sys.modules["Math"].Vector3(0.0, 1.50, 0.0)
                pressed.clear()
                pressed.update([env["keys"].KEY_LALT, env["keys"].KEY_S])
                now[0] += 0.1
                cam._update()
                self.assertAlmostEqual(cam._ypr.y, 1.52, places=5)

                # R key levels roll to 0.0 immediately
                cam._ypr = sys.modules["Math"].Vector3(0.4, 0.2, 0.75)
                pressed.clear()
                env["ih"].onKeyDown.fire(SimpleNamespace(
                    key=env["keys"].KEY_R,
                    isKeyDown=lambda: True,
                    isCtrlDown=lambda: False,
                    isAltDown=lambda: False,
                ))
                self.assertAlmostEqual(cam._ypr.z, 0.0, places=6)
                self.assertIn("Roll leveled", env["state"]["toasts"][-1])

                # Live battle leaves _ypr untouched
                env["state"]["playing"] = False
                cam._ypr = sys.modules["Math"].Vector3(0.1, 0.2, 0.3)
                pressed.update([env["keys"].KEY_RBRACKET])
                now[0] += 0.1
                cam._update()
                self.assertAlmostEqual(cam._ypr.z, 0.3, places=6)

            mod.fini()
        finally:
            sys.modules.pop("unified.replay_lab.mod_wotgim_replay_cam", None)
            env["cleanup"]()

    def test_battle_replay_handle_mouse_event_scroll_zoom_even_when_controlling_camera(self):
        env = _install_fake_wot_modules()
        try:
            sys.modules.pop("unified.replay_lab.mod_wotgim_replay_cam", None)
            mod = importlib.import_module("unified.replay_lab.mod_wotgim_replay_cam")
            mod.init()

            ctrl = env["ctrl"]
            cam = env["video_cam"]
            ctrl.isControllingCamera = True
            env["aih"].ctrlModeName = "video"
            env["proj"].fov = 1.0472
            cam._zoomSensor.currentVelocity = 2.5
            cam._movementSensor.sensitivity = 10.0
            pressed = set()
            env["bw"].isKeyDown = lambda k: k in pressed

            # Scroll via BattleReplay.handleMouseEvent with dx=dy=0 consumes event, updates FOV, zeroes zoomSensor
            settle = _settler(mod, cam)
            handled = ctrl.handleMouseEvent(0, 0, 120)
            self.assertTrue(handled)
            settle()
            self.assertAlmostEqual(env["proj"].fov, 1.0472 * 0.91, places=5)
            self.assertEqual(cam._zoomSensor.currentVelocity, 0.0)
            self.assertEqual(ctrl.mouse_calls, [])

            # Scroll with dx/dy non-zero forwards dz=0 to original BattleReplay.handleMouseEvent
            ctrl.handleMouseEvent(5, -3, 120)
            expected_fov = 1.0472 * 0.91 * 0.91
            settle()
            self.assertAlmostEqual(env["proj"].fov, expected_fov, places=5)
            self.assertEqual(ctrl.mouse_calls[-1], (5, -3, 0))

            # VideoCamera._update preserves _desired_video_fov even if vanilla _update resets proj.fov
            cam.fov_on_update = 1.0472
            cam._update()
            self.assertAlmostEqual(env["proj"].fov, expected_fov, places=5)

            # Built-in FOV key (Insert) lets vanilla _update change FOV and syncs _desired_video_fov
            pressed.add(env["keys"].KEY_INSERT)
            cam.fov_on_update = 0.77
            cam._update()
            self.assertAlmostEqual(env["proj"].fov, 0.77, places=5)
            pressed.clear()
            cam.fov_on_update = 1.0472
            cam._update()
            self.assertAlmostEqual(env["proj"].fov, 0.77, places=5)
            cam.fov_on_update = None

            # Alt+Scroll via BattleReplay.handleMouseEvent adjusts sensitivity without changing FOV
            pressed.add(env["keys"].KEY_LALT)
            ctrl.handleMouseEvent(0, 0, 120)
            self.assertAlmostEqual(env["proj"].fov, 0.77, places=5)
            self.assertAlmostEqual(cam._movementSensor.sensitivity, 10.0 * 1.15, places=5)
            pressed.clear()

            # Outside video mode (arcade), BattleReplay.handleMouseEvent passes dz=120 through untouched
            env["aih"].ctrlModeName = "arcade"
            self.assertTrue(ctrl.handleMouseEvent(1, 2, 120))
            self.assertEqual(ctrl.mouse_calls[-1], (1, 2, 120))
            self.assertAlmostEqual(env["proj"].fov, 0.77, places=5)

            # Live battle passes dz=120 untouched even in video mode
            env["aih"].ctrlModeName = "video"
            env["state"]["playing"] = False
            self.assertTrue(ctrl.handleMouseEvent(4, 5, 120))
            self.assertEqual(ctrl.mouse_calls[-1], (4, 5, 120))
            self.assertAlmostEqual(env["proj"].fov, 0.77, places=5)

            mod.fini()
            # Unhooked handleMouseEvent delegates directly to original
            env["state"]["playing"] = True
            self.assertTrue(ctrl.handleMouseEvent(0, 0, 120))
            self.assertEqual(ctrl.mouse_calls[-1], (0, 0, 120))
        finally:
            sys.modules.pop("unified.replay_lab.mod_wotgim_replay_cam", None)
            env["cleanup"]()



class TestReplayLabHTTPAPI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.game_dir = self.root / "wot"
        self.out_dir = self.root / "MOD"
        self.cache_dir = self.root / "cache"
        self.ov_dir = self.root / "ov_cache"
        self.lab_dir = self.root / "replay_lab"
        for d in (self.game_dir / "replays", self.out_dir, self.cache_dir, self.ov_dir, self.lab_dir):
            d.mkdir(parents=True, exist_ok=True)
        (self.game_dir / "version.xml").write_text(
            "<version.xml><version> v.2.4.2.0 #1 </version></version.xml>", encoding="utf-8"
        )
        self.replay_file = self.game_dir / "replays" / "match_01.wotreplay"
        self.replay_file.write_bytes(_make_wotreplay_bytes({
            "mapName": "01_karelia",
            "mapDisplayName": "Karelia",
            "playerVehicle": "ussr-R45_IS-7",
            "clientVersionFromExe": "2.4.2.0",
            "dateTime": "08.12.2026 23:00:00",
            "battleType": 1,
        }))

        self.cfg_path = self.root / "config.json"
        self.cfg_path.write_text(json.dumps({
            "game_dir": str(self.game_dir),
            "profile": "high",
            "tanks": [
                {"key": "is_7", "enabled": True},
                {"key": "maus", "enabled": False},
            ],
            "include_camos": True,
            "replay_cam_enabled": True,
            "shadows": {
                "profile": "universal",
                "atlas_scale": 4,
                "dynamic_shadows": True,
                "water_effects": True,
                "terrain_visuals": True,
            },
            "paths": {
                "custom_folders": True,
                "out_dir": str(self.out_dir),
                "cache_dir": str(self.cache_dir),
                "ov_cache_dir": str(self.ov_dir),
            },
        }), encoding="utf-8")

        self.env_patch = mock.patch.dict(os.environ, {"WOT_GIM_REPLAY_LAB_DIR": str(self.lab_dir)})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

        self.server, self.port = web_gui.start_server(port=0, config_path=str(self.cfg_path))
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)
        self.token = self._get("/api/session")[1]["token"]

    def _stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def _request(self, method: str, path: str, body=None, *, token: str | None = None, parse_json: bool = True):
        headers = {}
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token is not None:
            headers["X-Session-Token"] = token
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
            conn.request(method, path, body=payload, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            hdrs = dict(resp.getheaders())
        data = json.loads(raw.decode("utf-8")) if parse_json else raw
        return resp.status, data, hdrs

    def _get(self, path: str, *, parse_json: bool = True):
        status, data, _ = self._request("GET", path, parse_json=parse_json)
        return status, data

    def _post(self, path: str, body=None, *, include_token: bool = True):
        status, data, _ = self._request(
            "POST", path, body=body if body is not None else {}, token=self.token if include_token else None
        )
        return status, data

    def _patch(self, path: str, body: dict):
        status, data, _ = self._request("PATCH", path, body=body, token=self.token)
        return status, data

    def test_config_replay_cam_toggle_and_ui_startup_tab(self):
        self.assertEqual(web_gui._patch_label("replay_cam_enabled"), "Camera Studio Mod")
        prefs = app_paths.normalize_ui_prefs({"startup_tab": "replays"})
        self.assertEqual(prefs["startup_tab"], "replays")

        status, cfg_res = self._get("/api/config")
        self.assertEqual(status, 200)
        rev = cfg_res["revision"]

        status, bad = self._patch("/api/config", {
            "base_revision": rev,
            "patch": {"replay_cam_enabled": "yes"},
        })
        self.assertEqual(status, 400)

        status, patched = self._patch("/api/config", {
            "base_revision": rev,
            "patch": {"replay_cam_enabled": False},
        })
        self.assertEqual(status, 200)
        self.assertFalse(patched["config"]["replay_cam_enabled"])

    def test_get_replay_lab_route_and_removed_routes(self):
        with mock.patch.object(web_gui, "is_wot_running", return_value=False):
            status, state = self._get("/api/replay-lab")
        self.assertEqual(status, 200)
        self.assertTrue(state["enabled"])
        self.assertFalse(state["studio"]["built"])
        self.assertEqual(state["studio"]["action"], "build")
        self.assertEqual(state["replays_dir"], str(self.game_dir / "replays"))
        self.assertEqual(len(state["client_replays"]), 1)
        self.assertEqual(state["client_replays"][0]["filename"], "match_01.wotreplay")
        self.assertFalse(state["wot_running"])
        self.assertIn("client_version", state)
        (self.game_dir / "replays" / "match_02.wotreplay").write_bytes(
            (self.game_dir / "replays" / "match_01.wotreplay").read_bytes())
        self.assertEqual(len(self._get("/api/replay-lab")[1]["client_replays"]), 2)
        self.assertEqual(len(self._get("/api/replay-lab?limit=1")[1]["client_replays"]), 1)
        for bad in ("-1", "many"):
            self.assertEqual(self._get(f"/api/replay-lab?limit={bad}")[0], 400)

        # Build and sync standalone package -> studio.synced becomes True
        (self.game_dir / "res" / "packages").mkdir(parents=True, exist_ok=True)
        (self.game_dir / "res" / "packages" / "misc.pkg").write_bytes(b"")
        res_build = replay_lab.build_camera_studio_wotmod(str(self.out_dir))
        mods_dir = self.game_dir / "mods" / "2.4.2.0"
        mods_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(res_build["path"], mods_dir / replay_lab.REPLAY_STUDIO_WOTMOD)
        with mock.patch.object(web_gui, "is_wot_running", return_value=True) as running_mock:
            status, state2 = self._get("/api/replay-lab")
        running_mock.assert_called_once_with(lightweight=True)
        self.assertEqual(status, 200)
        self.assertTrue(state2["studio"]["synced"])
        self.assertTrue(state2["wot_running"])

        # Removed scene/capture routes return 404
        self.assertEqual(self._get("/api/replay-lab/capture-image?scene=a&file=b.png")[0], 404)
        self.assertEqual(self._post("/api/replay-lab/scenes", {})[0], 404)
        self.assertEqual(self._post("/api/replay-lab/scenes/delete", {})[0], 404)
        self.assertEqual(self._post("/api/replay-lab/captures/delete", {})[0], 404)

    def test_map_icon_and_replay_enrichment_and_blast_wave(self):
        from unified.replay_lab import blast_wave

        # Enrichment adds vehicle_dir, vehicle_display_name, battle_type_name
        enriched = replay_lab.enrich_client_replays([{
            "map_name": "01_karelia",
            "map_display_name": "Karelia",
            "vehicle": "uk-GB94_Centurion_Mk5-1_RAAC",
            "battle_type": 1,
        }], str(self.game_dir))
        self.assertEqual(enriched[0]["vehicle_dir"], "GB94_Centurion_Mk5-1_RAAC")
        self.assertEqual(enriched[0]["vehicle_display_name"], "Centurion Mk5-1 RAAC")
        self.assertEqual(enriched[0]["battle_type_name"], "Random Battle")
        names = [replay_lab.enrich_client_replays([{"battle_type": number}], "")[0]["battle_type_name"]
                 for number in (49, 42, 27, 24, 109, 9999)]
        self.assertEqual(names, ["Onslaught", "Arcade Cabinet", "Frontline", "Grand Battle", "Last Stand", ""])

        # Map icon route serves PNG from gui*.pkg and rejects invalid/missing
        import io
        gui_pkg = self.game_dir / "res" / "packages" / "gui-part1.pkg"
        gui_pkg.parent.mkdir(parents=True, exist_ok=True)
        buf = io.BytesIO()
        Image.new("RGB", (8, 8), (20, 80, 40)).save(buf, format="PNG")
        png_bytes = buf.getvalue()
        with zipfile.ZipFile(gui_pkg, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("gui/maps/icons/map/small/01_karelia.png", png_bytes)

        status, raw, hdrs = self._request("GET", "/api/map-icon?map=01_karelia", parse_json=False)
        self.assertEqual(status, 200)
        self.assertEqual(raw, png_bytes)
        self.assertEqual(hdrs.get("Content-Type"), "image/png")
        self.assertEqual(self._get("/api/map-icon?map=../evil")[0], 404)
        self.assertEqual(self._get("/api/map-icon?map=missing_map")[0], 404)

        # Blast wave amplification and replay-only packaging
        sample_prefab = json.dumps({
            "objects": {
                "name": "simple_shot",
                "children": [{
                    "name": "Impulses_Vector_Field_Forward",
                    "components": {
                        "BW::EffectInitPropertyCalcComponent": {
                            "calcs": [{
                                "componentPropertyDest/propertyPath": "particleSize",
                                "componentPropertyCalcExpr/expression": {
                                    "__ctype__": "BW::variables::ConstantFloatExpression",
                                    "__cvalue__": {"floatValue": 10.0},
                                },
                            }, {
                                "componentPropertyDest/propertyPath": "lifeTime",
                                "componentPropertyCalcExpr/expression": {
                                    "__ctype__": "BW::variables::ConstantFloatExpression",
                                    "__cvalue__": {"floatValue": 2.0},
                                },
                            }]
                        },
                        "BW::Particle": {"startSpeed": {"x": 1.0, "y": 1.0}},
                    },
                }],
            }
        }).encode("utf-8")
        amplified = json.loads(blast_wave.amplify_shot_prefab(sample_prefab).decode("utf-8"))
        vf_node = amplified["objects"]["children"][0]
        calculations = vf_node["components"]["BW::EffectInitPropertyCalcComponent"]["calcs"]
        size, life = [calc["componentPropertyCalcExpr/expression"]["__cvalue__"]["floatValue"] for calc in calculations]
        self.assertAlmostEqual(size, 52.0, places=2)
        self.assertAlmostEqual(life, 3.5, places=2)
        self.assertAlmostEqual(vf_node["components"]["BW::Particle"]["startSpeed"]["x"], 2.9, places=2)

        packages = self.game_dir / "res" / "packages"
        packages.mkdir(parents=True, exist_ok=True)
        stock = "content/EffectPrefabs/regular/shot/simple_shot.prefab"
        dual = "content/EffectPrefabs/dualgun/shot/simple_shot_dualgun.prefab"
        with zipfile.ZipFile(packages / "particles-part1.pkg", "w") as archive:
            archive.writestr(stock, sample_prefab)
        with zipfile.ZipFile(packages / "shared_content_sandbox-part1.pkg", "w") as archive:
            archive.writestr(dual, json.dumps({"objects": {"prefab": stock}}))
        with zipfile.ZipFile(packages / "misc.pkg", "w") as archive:
            archive.writestr("system/data/gpu_wind.xml", b"stock")
        entries = blast_wave.entries(str(self.game_dir))
        replay_stock = blast_wave.REPLAY_PREFAB_ROOT + stock[len(blast_wave.PREFAB_ROOT):]
        replay_dual = blast_wave.REPLAY_PREFAB_ROOT + dual[len(blast_wave.PREFAB_ROOT):]
        self.assertEqual(set(entries), {"res/" + replay_stock, "res/" + replay_dual})
        self.assertEqual(json.loads(entries["res/" + replay_dual])["objects"]["prefab"], replay_stock)

    def test_browse_replay_browser_desktop_and_tk_helper(self):
        # Missing token rejected
        status, _ = self._post("/api/replay-lab/browse-replay", {}, include_token=False)
        self.assertEqual(status, 403)

        # Cancelled browse
        with mock.patch.object(web_gui, "_browse_replay_file", return_value="") as browse_mock:
            status, res = self._post("/api/replay-lab/browse-replay", {"initial_dir": str(self.game_dir)})
        self.assertEqual(status, 200)
        self.assertEqual(res, {"cancelled": True, "path": ""})
        browse_mock.assert_called_once_with(str(self.game_dir))

        # Selected replay returns metadata
        with mock.patch.object(web_gui, "_browse_replay_file", return_value=str(self.replay_file)):
            status, res = self._post("/api/replay-lab/browse-replay", {})
        self.assertEqual(status, 200)
        self.assertFalse(res["cancelled"])
        self.assertEqual(res["path"], str(self.replay_file))
        self.assertTrue(res["metadata"]["valid"])
        self.assertEqual(res["metadata"]["map_display_name"], "Karelia")

        # Desktop mode uses server.desktop_browse_file (OPEN_DIALOG via DesktopWindowShell.browse_file)
        shell = web_gui.DesktopWindowShell(
            self.server.RequestHandlerClass.job_manager,
            fallback_open=lambda: None,
            fallback_quit=lambda: None,
        )
        fake_window = mock.MagicMock()
        fake_window.create_file_dialog.return_value = [str(self.replay_file)]
        shell.attach(fake_window)
        self.server.desktop_browse_file = shell.browse_file
        try:
            fake_webview = types.SimpleNamespace(OPEN_DIALOG=10)
            with mock.patch.dict(sys.modules, {"webview": fake_webview}):
                status, res = self._post("/api/replay-lab/browse-replay", {"initial_dir": str(self.game_dir)})
            self.assertEqual(status, 200)
            self.assertFalse(res["cancelled"])
            self.assertEqual(res["path"], os.path.normpath(str(self.replay_file)))
            fake_window.create_file_dialog.assert_called_once()
            self.assertEqual(fake_window.create_file_dialog.call_args.args[0], 10)
        finally:
            self.server.desktop_browse_file = None

        # Direct _browse_replay_file uses filedialog.askopenfilename with .wotreplay filter
        fake_root = mock.MagicMock()
        fake_tk = types.SimpleNamespace(Tk=mock.MagicMock(return_value=fake_root))
        fake_fd = types.SimpleNamespace(
            askopenfilename=mock.MagicMock(return_value=str(self.replay_file)),
            askdirectory=mock.MagicMock(),
        )
        fake_tk.filedialog = fake_fd
        with mock.patch.dict(sys.modules, {"tkinter": fake_tk, "tkinter.filedialog": fake_fd}):
            chosen = web_gui._browse_replay_file(str(self.game_dir / "replays"))
        self.assertEqual(chosen, os.path.normpath(str(self.replay_file)))
        self.assertEqual(
            fake_fd.askopenfilename.call_args.kwargs["filetypes"],
            [("World of Tanks Replay", "*.wotreplay"), ("All Files", "*.*")],
        )
        fake_root.destroy.assert_called_once()

    def test_launch_route_and_errors(self):
        # WoT running -> 409
        with mock.patch.object(web_gui, "is_wot_running", return_value=True):
            status, err_body = self._post("/api/replay-lab/launch", {"replay_path": str(self.replay_file)})
        self.assertEqual(status, 409)
        self.assertIn("Close World of Tanks", err_body["error"])

        # Missing replay_path -> 400
        with mock.patch.object(web_gui, "is_wot_running", return_value=False):
            status, _ = self._post("/api/replay-lab/launch", {})
        self.assertEqual(status, 400)

        # Valid launch -> 200
        with mock.patch.object(web_gui, "is_wot_running", return_value=False), \
             mock.patch.object(web_gui, "launch_replay", return_value={"ok": True, "pid": 111, "replay_path": str(self.replay_file)}) as launch_mock:
            status, res = self._post("/api/replay-lab/launch", {"replay_path": str(self.replay_file)})
        self.assertEqual(status, 200)
        self.assertTrue(res["ok"])
        self.assertEqual(res["pid"], 111)
        self.assertEqual(res["replay_path"], str(self.replay_file))
        launch_mock.assert_called_once_with(str(self.game_dir), str(self.replay_file))

        # FileNotFoundError from launch_replay -> 400
        with mock.patch.object(web_gui, "is_wot_running", return_value=False), \
             mock.patch.object(web_gui, "launch_replay", side_effect=FileNotFoundError("WorldOfTanks.exe not found")):
            status, _ = self._post("/api/replay-lab/launch", {"replay_path": str(self.replay_file)})
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
