"""Unit tests for Replay Lab (Phase 1 store/mod/core packaging and Phase 2 HTTP API)."""

import importlib
import json
import math
import os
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
    if p not in sys.path:
        sys.path.insert(0, p)

import app_paths  # noqa: E402
import replay_lab  # noqa: E402
import unified_core  # noqa: E402
import verify_unified  # noqa: E402
import web_gui  # noqa: E402
import wot_common  # noqa: E402
from garage_sync.py27_pyc import PY27_MAGIC, build_py27_exec_pyc, check_py27_source_syntax  # noqa: E402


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

    def test_scenes_crud_validation_and_captures_security(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_env = os.environ.get("WOT_GIM_REPLAY_LAB_DIR")
            os.environ["WOT_GIM_REPLAY_LAB_DIR"] = tmp
            try:
                with self.assertRaises(ValueError):
                    replay_lab.upsert_scene({"time_sec": -1, "camera": {"pos": [0, 0, 0], "ypr": [0, 0, 0], "fov": 1.0}})
                with self.assertRaises(ValueError):
                    replay_lab.upsert_scene({"time_sec": 10, "camera": {"pos": [0, 0], "ypr": [0, 0, 0], "fov": 1.0}})
                with self.assertRaises(ValueError):
                    replay_lab.upsert_scene({"time_sec": 10, "camera": {"pos": [0, 0, 0], "ypr": [0, 0, 0], "fov": 5.0}})

                saved = replay_lab.upsert_scene({
                    "id": "scene_01",
                    "name": "Bridge Shot",
                    "time_sec": 42.5,
                    "camera": {"pos": [1.0, 2.0, 3.0], "ypr": [0.1, 0.2, 0.0], "fov": 1.05},
                })
                self.assertEqual(saved["id"], "scene_01")
                self.assertEqual(len(replay_lab.load_scenes()), 1)

                updated = replay_lab.upsert_scene({
                    "id": "scene_01",
                    "name": "Bridge Shot v2",
                    "time_sec": 44.0,
                    "camera": {"pos": [4.0, 5.0, 6.0], "ypr": [0.1, 0.2, 0.0], "fov": 1.1},
                })
                self.assertEqual(updated["created_at"], saved["created_at"])
                self.assertEqual(replay_lab.load_scenes()[0]["name"], "Bridge Shot v2")

                for bad_sid, bad_file in (("../etc", "a.png"), ("scene_01", "../x.png"), ("scene_01", "shot.jpg")):
                    with self.assertRaises(ValueError):
                        replay_lab.resolve_capture_path(bad_sid, bad_file)

                cap_path = replay_lab.resolve_capture_path("scene_01", "shot1.png")
                cap_path.parent.mkdir(parents=True, exist_ok=True)
                Image.new("RGB", (4, 4)).save(cap_path, format="PNG")
                cap_path.with_suffix(".json").write_text(json.dumps({"scene_id": "scene_01"}), encoding="utf-8")

                caps = replay_lab.list_captures("scene_01")
                self.assertEqual(len(caps), 1)
                self.assertEqual(caps[0]["meta"]["scene_id"], "scene_01")

                self.assertTrue(replay_lab.delete_capture("scene_01", "shot1.png"))
                self.assertFalse(cap_path.exists())
                self.assertFalse(cap_path.with_suffix(".json").exists())

                self.assertTrue(replay_lab.delete_scene("scene_01", delete_captures=True))
                self.assertEqual(replay_lab.load_scenes(), [])
                self.assertFalse((Path(tmp) / "captures" / "scene_01").exists())
            finally:
                if old_env is None:
                    os.environ.pop("WOT_GIM_REPLAY_LAB_DIR", None)
                else:
                    os.environ["WOT_GIM_REPLAY_LAB_DIR"] = old_env

    def test_launch_replay_and_is_wot_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_env = os.environ.get("WOT_GIM_REPLAY_LAB_DIR")
            os.environ["WOT_GIM_REPLAY_LAB_DIR"] = os.path.join(tmp, "lab")
            try:
                game_dir = Path(tmp) / "wot"
                (game_dir / "win64").mkdir(parents=True)
                exe = game_dir / "win64" / "WorldOfTanks.exe"
                exe.write_bytes(b"MZ")
                replay = game_dir / "replays" / "demo.wotreplay"
                replay.parent.mkdir(parents=True)
                replay.write_bytes(_make_wotreplay_bytes({"mapName": "01_karelia"}))

                with mock.patch("replay_lab.store.subprocess.run", return_value=SimpleNamespace(stdout="WorldOfTanks.exe   1234 Console")):
                    self.assertTrue(replay_lab.is_wot_running())
                    with self.assertRaises(RuntimeError):
                        replay_lab.launch_replay(str(game_dir), str(replay), {"mode": "capture"})

                with mock.patch("replay_lab.store.is_wot_running", return_value=False), \
                     mock.patch("replay_lab.store.subprocess.Popen", return_value=SimpleNamespace(pid=4321)) as popen_mock:
                    res = replay_lab.launch_replay(str(game_dir), str(replay), {"mode": "capture", "auto_accept_version": True})
                self.assertTrue(res["ok"])
                self.assertEqual(res["pid"], 4321)
                popen_mock.assert_called_once()
                job_data = json.loads((Path(tmp) / "lab" / "active_job.json").read_text(encoding="utf-8"))
                self.assertEqual(job_data["mode"], "capture")
                self.assertEqual(job_data["replay_filename"], "demo.wotreplay")
            finally:
                if old_env is None:
                    os.environ.pop("WOT_GIM_REPLAY_LAB_DIR", None)
                else:
                    os.environ["WOT_GIM_REPLAY_LAB_DIR"] = old_env

    def test_upsert_scene_auto_enriches_wotreplay_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_env = os.environ.get("WOT_GIM_REPLAY_LAB_DIR")
            os.environ["WOT_GIM_REPLAY_LAB_DIR"] = os.path.join(tmp, "lab")
            try:
                replay = Path(tmp) / "karelia_is7.wotreplay"
                replay.write_bytes(_make_wotreplay_bytes({
                    "mapName": "01_karelia",
                    "mapDisplayName": "Karelia",
                    "playerVehicle": "ussr-R45_IS-7",
                    "clientVersionFromExe": "2.4.2.1",
                }))
                saved = replay_lab.upsert_scene({
                    "id": "enrich_01",
                    "name": "Bridge",
                    "replay_path": str(replay),
                    "time_sec": 12.0,
                    "camera": {"pos": [0.0, 10.0, 0.0], "ypr": [0.0, 0.0, 0.0], "fov": 1.0},
                })
                self.assertEqual(saved["replay_filename"], "karelia_is7.wotreplay")
                self.assertEqual(saved["map_name"], "01_karelia")
                self.assertEqual(saved["map_display_name"], "Karelia")
                self.assertEqual(saved["vehicle"], "ussr-R45_IS-7")
                self.assertEqual(saved["replay_version"], "2.4.2.1")

                # Pre-filled metadata fields are preserved
                saved2 = replay_lab.upsert_scene({
                    "id": "enrich_02",
                    "name": "Custom",
                    "replay_path": str(replay),
                    "map_display_name": "Custom Karelia",
                    "time_sec": 15.0,
                    "camera": {"pos": [0.0, 10.0, 0.0], "ypr": [0.0, 0.0, 0.0], "fov": 1.0},
                })
                self.assertEqual(saved2["map_display_name"], "Custom Karelia")
                self.assertEqual(saved2["map_name"], "01_karelia")
            finally:
                if old_env is None:
                    os.environ.pop("WOT_GIM_REPLAY_LAB_DIR", None)
                else:
                    os.environ["WOT_GIM_REPLAY_LAB_DIR"] = old_env


class TestReplayCamModAndPackaging(unittest.TestCase):
    def test_mod_passes_py27_syntax_and_no_os_replace(self):
        src_path = REPO_ROOT / "unified" / "replay_lab" / "mod_wotgim_replay_cam.py"
        src = src_path.read_text(encoding="utf-8")
        self.assertNotIn("os.replace", src)
        check_py27_source_syntax(src)
        pyc = build_py27_exec_pyc(src, filename="mod_wotgim_replay_cam.py")
        self.assertEqual(pyc[:4], PY27_MAGIC)

    def test_mod_safety_gate_hotkeys_and_scene_job_runner(self):
        env = _install_fake_wot_modules()
        old_lab = os.environ.get("WOT_GIM_REPLAY_LAB_DIR")
        old_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["WOT_GIM_REPLAY_LAB_DIR"] = tmp
            win64_dir = Path(tmp) / "game" / "win64"
            win64_dir.mkdir(parents=True)
            os.chdir(str(win64_dir))
            try:
                sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
                import replay_lab.mod_wotgim_replay_cam as mod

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

                # Ctrl+F8 saves scene
                env["ih"].onKeyDown.fire(key_ev(env["keys"].KEY_F8, ctrl=True))
                scenes = replay_lab.load_scenes()
                self.assertEqual(len(scenes), 1)
                self.assertAlmostEqual(scenes[0]["time_sec"], 83.4, places=2)
                self.assertEqual(scenes[0]["vehicle"], "IS-7")
                self.assertIn("Saved scene @ 01:23.4", env["state"]["toasts"][-1])

                # Ctrl+F9 saves manual screenshot + sidecar JSON
                env["ih"].onKeyDown.fire(key_ev(env["keys"].KEY_F9, ctrl=True))
                env["advance_time"](0.2)
                caps = replay_lab.list_captures(scenes[0]["id"])
                self.assertEqual(len(caps), 1)
                self.assertTrue(caps[0]["meta"]["manual"])
                self.assertEqual(env["state"]["toasts"][-1], "WOT G.I.M: Screenshot saved")

                # F3 toggles OFF back to arcade
                env["ih"].onKeyDown.fire(key_ev(env["keys"].KEY_F3))
                self.assertEqual(env["aih"].ctrlModeName, "arcade")

                # Deterministic scene job runner
                out_png = os.path.join(tmp, "captures", "scene_job", "render.png")
                replay_lab.write_active_job({
                    "mode": "scene",
                    "scene_id": "scene_job",
                    "replay_filename": "match.wotreplay",
                    "auto_accept_version": True,
                    "time_sec": 55.0,
                    "camera": {"pos": [1.0, 2.0, 3.0], "ypr": [0.2, -0.3, 0.0], "fov": 0.9},
                    "hud_visible": False,
                    "capture": True,
                    "capture_path": out_png,
                    "quit_after": True,
                })

                env["ctrl"].onClientVersionDiffers()
                self.assertTrue(env["ctrl"].accepted_version)

                with mock.patch("replay_lab.mod_wotgim_replay_cam.time.time", lambda: env["state"]["now"]):
                    env["ctrl"].onBattleLoadingFinished()
                    self.assertFalse((Path(tmp) / "active_job.json").exists())
                    self.assertEqual(env["ctrl"].warped_to, [])
                    env["advance_time"](0.6)
                    self.assertEqual(env["ctrl"].warped_to, [55.0])

                    env["ctrl"].isTimeWarpInProgress = True
                    env["advance_time"](0.5)
                    env["ctrl"].isTimeWarpInProgress = False
                    env["replay_events"].onTimeWarpFinish.fire()
                    env["advance_time"](2.5)

                self.assertIn(0, env["ctrl"].speed_idxs)
                self.assertEqual(env["aih"].ctrlModeName, "video")
                self.assertAlmostEqual(env["proj"].fov, 0.9, places=4)
                self.assertFalse(env["state"]["hud_visible"])
                self.assertTrue(os.path.isfile(out_png))
                self.assertTrue(os.path.isfile(out_png[:-4] + ".json"))
                self.assertTrue(env["state"]["quit_called"])

                mod.fini()
                self.assertEqual(env["ih"].onKeyDown.handlers, [])
                self.assertEqual(env["replay_events"].onTimeWarpFinish.handlers, [])
                self.assertEqual(env["replay_events"].onReplayTerminated.handlers, [])
            finally:
                os.chdir(old_cwd)
                sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
                env["cleanup"]()
                if old_lab is None:
                    os.environ.pop("WOT_GIM_REPLAY_LAB_DIR", None)
                else:
                    os.environ["WOT_GIM_REPLAY_LAB_DIR"] = old_lab

    def test_mod_uses_gui_input_handler_and_web_gui_job_keys(self):
        src = (REPO_ROOT / "unified" / "replay_lab" / "mod_wotgim_replay_cam.py").read_text(encoding="utf-8")
        self.assertIn("from gui import InputHandler", src)
        self.assertNotIn("\nimport InputHandler\n", src)

        env = _install_fake_wot_modules()
        old_lab = os.environ.get("WOT_GIM_REPLAY_LAB_DIR")
        old_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                os.environ["WOT_GIM_REPLAY_LAB_DIR"] = tmp
                win64_dir = Path(tmp) / "game" / "win64"
                win64_dir.mkdir(parents=True)
                os.chdir(str(win64_dir))
                sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
                mod = importlib.import_module("replay_lab.mod_wotgim_replay_cam")
                mod.init()
                env["state"]["playing"] = True
                out_png = os.path.join(tmp, "captures", "scene_web", "cap_web.png")
                replay_lab.write_active_job({
                    "mode": "scene",
                    "scene_id": "scene_web",
                    "replay_filename": "match.wotreplay",
                    "time_sec": 0.0,
                    "camera": {"pos": [2.0, 3.0, 4.0], "ypr": [0.1, -0.2, 0.0], "fov": 0.85},
                    "hide_hud": True,
                    "auto_screenshot": True,
                    "screenshot_out": out_png,
                    "auto_close": True,
                    "meta": {"label": "Ultra Web", "profile": "enthusiast"},
                })
                with mock.patch("replay_lab.mod_wotgim_replay_cam.time.time", lambda: env["state"]["now"]):
                    env["ctrl"].onBattleLoadingFinished()
                    env["advance_time"](5.0)
                self.assertTrue(os.path.isfile(out_png))
                meta = json.loads(Path(out_png[:-4] + ".json").read_text(encoding="utf-8"))
                self.assertEqual(meta["label"], "Ultra Web")
                self.assertEqual(meta["profile"], "enthusiast")
                self.assertTrue(env["state"]["quit_called"])
                mod.fini()
            finally:
                os.chdir(old_cwd)
                sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
                env["cleanup"]()
                if old_lab is None:
                    os.environ.pop("WOT_GIM_REPLAY_LAB_DIR", None)
                else:
                    os.environ["WOT_GIM_REPLAY_LAB_DIR"] = old_lab

    def test_core_packs_replay_cam_and_status_surfaces_installed(self):
        with tempfile.TemporaryDirectory() as tmp:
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
                "shadows": {
                    "profile": "stock",
                    "dynamic_shadows": False,
                    "contact_shadows": False,
                    "water_effects": False,
                    "terrain_visuals": False,
                },
            }

            core_res = unified_core.build_unified_core_wotmod(str(root), cfg, out_dir=str(out_dir))
            with zipfile.ZipFile(core_res["path"]) as zf:
                info = zf.getinfo(unified_core.REPLAY_CAM_MOD_ENTRY)
                self.assertEqual(info.compress_type, zipfile.ZIP_STORED)
                self.assertEqual(zf.read(unified_core.REPLAY_CAM_MOD_ENTRY)[:4], PY27_MAGIC)
                for name in unified_core.STUDIO_SCRIPTS:
                    self.assertEqual(zf.read(f"{unified_core.STUDIO_PACKAGE}/{name}c")[:4], PY27_MAGIC)
                self.assertEqual(zf.read("res/gui/wotgim_studio/white.dds")[:4], b"DDS ")

            st_before = verify_unified.get_unified_status(str(root), str(out_dir), cfg, prefs_path=str(root / "prefs.xml"))
            self.assertFalse(st_before["core"]["replay_cam_installed"])

            # Deploy core to mods_dir -> replay_cam_installed becomes True
            (mods_dir / unified_core.CORE_WOTMOD).write_bytes(Path(core_res["path"]).read_bytes())
            st_after = verify_unified.get_unified_status(str(root), str(out_dir), cfg, prefs_path=str(root / "prefs.xml"))
            self.assertTrue(st_after["core"]["replay_cam_installed"])

            # Disabled config omits REPLAY_CAM_MOD_ENTRY and changes signature
            cfg_off = {**cfg, "replay_cam_enabled": False}
            self.assertFalse(unified_core.core_archive_matches(core_res["path"], str(root), cfg_off))
            core_off = unified_core.build_unified_core_wotmod(str(root), cfg_off, out_dir=str(out_dir))
            with zipfile.ZipFile(core_off["path"]) as zf:
                self.assertNotIn(unified_core.REPLAY_CAM_MOD_ENTRY, zf.namelist())
                self.assertFalse([name for name in zf.namelist() if "wotgim_studio" in name])

    def test_prebattle_f3_bypasses_arena_started_and_passes_view_matrix(self):
        env = _install_fake_wot_modules()
        try:
            sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
            mod = importlib.import_module("replay_lab.mod_wotgim_replay_cam")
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
            sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
            env["cleanup"]()

    def test_video_camera_ctrl_underscore_cam_read_and_apply(self):
        env = _install_fake_wot_modules()
        try:
            sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
            mod = importlib.import_module("replay_lab.mod_wotgim_replay_cam")
            mod.init()

            raw_set_calls = []

            class _CamOnly:
                def __init__(self):
                    self._position = sys.modules["Math"].Vector3(55.0, 66.0, 77.0)
                    self._ypr = sys.modules["Math"].Vector3(1.1, -0.25, 0.05)
                    self._cam = SimpleNamespace(set=lambda mat: raw_set_calls.append(mat))
                    self.reset_calls = 0
                    self.view_provider_calls = []

                def resetMovement(self):
                    self.reset_calls += 1

                def _setupCameraViewProvider(self, ypr, pos):
                    self.view_provider_calls.append((ypr, pos))

            cam_only = _CamOnly()
            env["aih"].ctrl = SimpleNamespace(_cam=cam_only)
            env["aih"].ctrlModeName = "video"

            pose = mod._read_camera_pose()
            self.assertEqual(pose["pos"], [55.0, 66.0, 77.0])
            self.assertEqual(pose["ypr"], [1.1, -0.25, 0.05])

            mod._apply_camera_pose({
                "pos": [11.0, 22.0, 33.0],
                "ypr": [0.3, -0.4, 0.1],
                "fov": 0.95,
            })
            self.assertEqual([cam_only._position.x, cam_only._position.y, cam_only._position.z], [11.0, 22.0, 33.0])
            self.assertEqual([cam_only._ypr.x, cam_only._ypr.y, cam_only._ypr.z], [0.3, -0.4, 0.1])
            self.assertEqual(cam_only.reset_calls, 1)
            self.assertEqual(len(cam_only.view_provider_calls), 1)
            self.assertEqual(len(raw_set_calls), 1)
            self.assertTrue(raw_set_calls[0].inverted)
            self.assertAlmostEqual(env["proj"].fov, 0.95, places=4)
            mod.fini()
        finally:
            sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
            env["cleanup"]()

    def test_take_screenshot_cwd_screenshots_fallback(self):
        env = _install_fake_wot_modules()
        old_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                cwd_dir = Path(tmp) / "wot_cwd"
                shots_dir = cwd_dir / "screenshots"
                shots_dir.mkdir(parents=True)
                old_shot = shots_dir / "old_000.png"
                Image.new("RGB", (4, 4), (1, 2, 3)).save(old_shot, format="PNG")
                os.utime(old_shot, (1000.0, 1000.0))

                os.chdir(str(cwd_dir))
                sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
                mod = importlib.import_module("replay_lab.mod_wotgim_replay_cam")
                mod.init()

                def fallback_screenshot(_fmt, _prefix):
                    new_shot = shots_dir / "shot_001.png"
                    Image.new("RGB", (8, 8), (99, 88, 77)).save(new_shot, format="PNG")

                env["bw"].screenShot = fallback_screenshot
                out_png = str(Path(tmp) / "captures" / "scene_x" / "cap.png")
                results = []
                mod._take_screenshot(out_png, {"scene_id": "scene_x"}, on_done=lambda ok: results.append(ok))
                env["advance_time"](0.3)

                self.assertEqual(results, [True])
                self.assertTrue(os.path.isfile(out_png))
                self.assertTrue(os.path.isfile(out_png[:-4] + ".json"))
                self.assertTrue(old_shot.is_file())
                mod.fini()
            finally:
                os.chdir(old_cwd)
                sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
                env["cleanup"]()

    def test_deferred_world_ready_scene_launch_and_rewind_dedup(self):
        env = _install_fake_wot_modules()
        old_lab = os.environ.get("WOT_GIM_REPLAY_LAB_DIR")
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["WOT_GIM_REPLAY_LAB_DIR"] = tmp
            try:
                sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
                mod = importlib.import_module("replay_lab.mod_wotgim_replay_cam")
                mod.init()

                env["ctrl"].isClientReady = False
                env["player"].inWorld = False
                env["player"].isOnArena = False

                replay_lab.write_active_job({
                    "mode": "scene",
                    "scene_id": "scene_wait",
                    "replay_filename": "match.wotreplay",
                    "time_sec": 42.0,
                    "camera": {"pos": [3.0, 4.0, 5.0], "ypr": [0.4, -0.1, 0.0], "fov": 0.95},
                    "hud_visible": True,
                })

                with mock.patch("replay_lab.mod_wotgim_replay_cam.time.time", lambda: env["state"]["now"]):
                    env["ctrl"].onBattleLoadingFinished()
                    self.assertFalse((Path(tmp) / "active_job.json").exists())
                    self.assertIsNotNone(mod._pending_job)
                    self.assertEqual(mod._job_phase, "waiting_ready")
                    self.assertEqual(env["ctrl"].warped_to, [])

                    env["advance_time"](1.0)
                    self.assertEqual(env["ctrl"].warped_to, [])

                    # Only isClientReady=True is not enough while inWorld=False
                    env["ctrl"].isClientReady = True
                    env["advance_time"](0.5)
                    self.assertEqual(env["ctrl"].warped_to, [])

                    # Once world is ready, must wait 0.08s settle buffer before timeWarp
                    env["player"].inWorld = True
                    env["player"].isOnArena = True
                    env["advance_time"](0.04)
                    self.assertEqual(env["ctrl"].warped_to, [])

                    env["advance_time"](0.15)
                    self.assertEqual(env["ctrl"].warped_to, [42.0])
                    self.assertEqual(mod._job_phase, "warping")
                    self.assertFalse(env["state"]["world_draw"])
                    self.assertEqual(env["state"]["world_draw_calls"], [False])

                    # Rewind triggers a second onClientReady / onBattleLoadingFinished -> must NOT restart job
                    env["ctrl"].onClientReady()
                    env["ctrl"].onBattleLoadingFinished()
                    self.assertEqual(env["ctrl"].warped_to, [42.0])

                    env["advance_time"](2.5)
                    self.assertEqual(mod._job_phase, "done")
                    self.assertEqual(env["ctrl"].warped_to, [42.0])
                    self.assertTrue(env["state"]["world_draw"])
                    self.assertEqual(env["state"]["world_draw_calls"], [False, True])
                    env["ctrl"].onClientReady()
                    self.assertEqual(env["ctrl"].warped_to, [42.0])

                # Also verify capture mode waits for _is_world_ready() before showing ready toast
                mod._cleanup_job_state()
                env["ctrl"].isClientReady = False
                toasts_before = len(env["state"]["toasts"])
                replay_lab.write_active_job({
                    "mode": "capture",
                    "replay_filename": "match.wotreplay",
                })
                with mock.patch("replay_lab.mod_wotgim_replay_cam.time.time", lambda: env["state"]["now"]):
                    env["ctrl"].onClientReady()
                    self.assertEqual(mod._job_phase, "waiting_ready")
                    self.assertEqual(len(env["state"]["toasts"]), toasts_before)
                    env["advance_time"](0.5)
                    self.assertEqual(len(env["state"]["toasts"]), toasts_before)

                    env["ctrl"].isClientReady = True
                    env["advance_time"](0.3)
                    self.assertEqual(mod._job_phase, "done")
                    self.assertIn("Replay ready", env["state"]["toasts"][-1])

                mod.fini()
            finally:
                sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
                env["cleanup"]()
                if old_lab is None:
                    os.environ.pop("WOT_GIM_REPLAY_LAB_DIR", None)
                else:
                    os.environ["WOT_GIM_REPLAY_LAB_DIR"] = old_lab

    def test_relative_screenshot_path_from_win64_cwd(self):
        env = _install_fake_wot_modules()
        old_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                game_dir = Path(tmp) / "wot_game"
                win64_dir = game_dir / "win64"
                shots_dir = game_dir / "screenshots"
                win64_dir.mkdir(parents=True)
                os.chdir(str(win64_dir))

                sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
                mod = importlib.import_module("replay_lab.mod_wotgim_replay_cam")
                mod.init()

                seen_calls = []

                def win64_relative_screenshot(fmt, file_mask):
                    seen_calls.append((fmt, file_mask))
                    target_dir = os.path.normpath(os.path.join(os.getcwd(), os.path.dirname(file_mask)))
                    os.makedirs(target_dir, exist_ok=True)
                    fname = os.path.basename(file_mask) + "000.png"
                    Image.new("RGB", (8, 8), (50, 60, 70)).save(os.path.join(target_dir, fname), format="PNG")

                env["bw"].screenShot = win64_relative_screenshot
                out_png = str(Path(tmp) / "captures" / "scene_rel" / "shot.png")
                done = []
                mod._take_screenshot(out_png, {"scene_id": "scene_rel"}, on_done=lambda ok: done.append(ok))
                env["advance_time"](0.3)

                self.assertEqual(done, [True])
                self.assertEqual(len(seen_calls), 1)
                fmt, mask = seen_calls[0]
                self.assertEqual(fmt, "png")
                self.assertFalse(os.path.isabs(mask))
                self.assertTrue(mask.startswith("./../screenshots/wotgim_cap_"))
                self.assertTrue(os.path.isfile(out_png))
                self.assertTrue(os.path.isfile(out_png[:-4] + ".json"))
                meta = json.loads(Path(out_png[:-4] + ".json").read_text(encoding="utf-8"))
                self.assertEqual(meta["scene_id"], "scene_rel")
                self.assertEqual(list(shots_dir.glob("*.png")), [])
                mod.fini()
            finally:
                os.chdir(old_cwd)
                sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
                env["cleanup"]()

    def test_mouse_scroll_fov_zoom_and_alt_speed_and_live_gate(self):
        env = _install_fake_wot_modules()
        try:
            sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
            mod = importlib.import_module("replay_lab.mod_wotgim_replay_cam")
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
            sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
            env["cleanup"]()

    def test_zoom_glides_and_the_mouse_slows_down_with_it(self):
        env = _install_fake_wot_modules()
        try:
            sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
            mod = importlib.import_module("replay_lab.mod_wotgim_replay_cam")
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
            sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
            env["cleanup"]()

    def test_continuous_ypr_controls_and_level_roll(self):
        env = _install_fake_wot_modules()
        try:
            sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
            mod = importlib.import_module("replay_lab.mod_wotgim_replay_cam")
            mod.init()

            cam = env["video_cam"]
            env["aih"].ctrlModeName = "video"
            cam._position = sys.modules["Math"].Vector3(10.0, 20.0, 30.0)
            cam._ypr = sys.modules["Math"].Vector3(0.0, 0.0, 0.0)
            pressed = set()
            env["bw"].isKeyDown = lambda k: k in pressed
            now = [1000.0]

            with mock.patch("replay_lab.mod_wotgim_replay_cam._clock", lambda: now[0]):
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
            sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
            env["cleanup"]()

    def test_battle_replay_handle_mouse_event_scroll_zoom_even_when_controlling_camera(self):
        env = _install_fake_wot_modules()
        try:
            sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
            mod = importlib.import_module("replay_lab.mod_wotgim_replay_cam")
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
            sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
            env["cleanup"]()

    def test_intro_skip_logos_pbh_world_draw_and_rewind_terminated_survival(self):
        env = _install_fake_wot_modules()
        old_lab = os.environ.get("WOT_GIM_REPLAY_LAB_DIR")
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["WOT_GIM_REPLAY_LAB_DIR"] = tmp
            try:
                sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
                mod = importlib.import_module("replay_lab.mod_wotgim_replay_cam")
                mod.init()

                gls = env["GameLoadingSettings"]()
                pbh = env["PrebattleHighlightsController"]()

                # Without active_job: logos and prebattle highlights run normally
                self.assertEqual(gls.getLogos(), ("wg_logo",))
                pbh._PrebattleHighlightsController__start()
                self.assertEqual(pbh.orig_start_calls, 1)
                self.assertEqual(pbh.skip_calls, 0)

                # With fresh active_job: logos are skipped and PBH skips directly
                replay_lab.write_active_job({
                    "mode": "scene",
                    "scene_id": "scene_intro",
                    "replay_filename": "match.wotreplay",
                    "time_sec": 35.0,
                    "camera": {"pos": [4.0, 5.0, 6.0], "ypr": [0.2, -0.1, 0.0], "fov": 0.92},
                })
                self.assertEqual(gls.getLogos(), ())
                pbh._PrebattleHighlightsController__start()
                self.assertEqual(pbh.orig_start_calls, 1)
                self.assertEqual(pbh.skip_calls, 1)

                with mock.patch("replay_lab.mod_wotgim_replay_cam.time.time", lambda: env["state"]["now"]):
                    env["ctrl"].onBattleLoadingFinished()
                    env["advance_time"](0.1)
                    self.assertEqual(mod._job_phase, "warping")
                    self.assertFalse(env["state"]["world_draw"])
                    self.assertFalse(env["state"]["hud_visible"])

                    # Rewind fires onReplayTerminated mid-warp -> must be ignored!
                    env["replay_events"].onReplayTerminated.fire()
                    self.assertEqual(mod._job_phase, "warping")
                    self.assertIsNotNone(mod._pending_job)
                    self.assertFalse(env["state"]["world_draw"])

                    # Warp finishes -> settles scene, restores worldDrawEnabled(True) & default HUD visible=True
                    env["replay_events"].onTimeWarpFinish.fire()
                    env["advance_time"](0.25)
                    self.assertEqual(mod._job_phase, "done")
                    self.assertTrue(env["state"]["world_draw"])
                    self.assertEqual(env["state"]["world_draw_calls"], [False, True])
                    self.assertTrue(env["state"]["hud_visible"])
                    self.assertEqual(env["aih"].ctrlModeName, "video")
                    self.assertAlmostEqual(env["proj"].fov, 0.92, places=4)

                # After warp finishes, onReplayTerminated cleans up job state normally
                env["replay_events"].onReplayTerminated.fire()
                self.assertIsNone(mod._job_phase)
                self.assertIsNone(mod._pending_job)

                mod.fini()
                # Hooks restored after fini()
                self.assertEqual(gls.getLogos(), ("wg_logo",))
                pbh._PrebattleHighlightsController__start()
                self.assertEqual(pbh.orig_start_calls, 2)
            finally:
                sys.modules.pop("replay_lab.mod_wotgim_replay_cam", None)
                env["cleanup"]()
                if old_lab is None:
                    os.environ.pop("WOT_GIM_REPLAY_LAB_DIR", None)
                else:
                    os.environ["WOT_GIM_REPLAY_LAB_DIR"] = old_lab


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
                {"key": "ussr:R45_IS-7", "enabled": True},
                {"key": "germany:G42_Maus", "enabled": False},
            ],
            "include_camos": True,
            "replay_cam_enabled": True,
            "shadows": {
                "profile": "universal",
                "atlas_scale": 4,
                "dynamic_shadows": True,
                "contact_shadows": True,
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
        self.assertEqual(web_gui._patch_label("replay_cam_enabled"), "Replay Free Camera Mod")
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

    def test_get_replay_lab_and_capture_image_routes(self):
        with mock.patch.object(web_gui, "is_wot_running", return_value=False):
            status, state = self._get("/api/replay-lab")
        self.assertEqual(status, 200)
        self.assertTrue(state["enabled"])
        self.assertFalse(state["core_has_mod"])
        self.assertEqual(state["scenes"], [])
        self.assertEqual(state["captures"], [])
        self.assertEqual(len(state["client_replays"]), 1)
        self.assertEqual(state["client_replays"][0]["filename"], "match_01.wotreplay")
        self.assertFalse(state["wot_running"])
        self.assertEqual(state["data_dir"], str(self.lab_dir))

        # Write a core archive containing REPLAY_CAM_MOD_ENTRY
        core_path = self.out_dir / unified_core.CORE_WOTMOD
        with zipfile.ZipFile(core_path, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr(unified_core.REPLAY_CAM_MOD_ENTRY, b"pyc")
        with mock.patch.object(web_gui, "is_wot_running", return_value=True):
            status, state2 = self._get("/api/replay-lab")
        self.assertEqual(status, 200)
        self.assertTrue(state2["core_has_mod"])
        self.assertTrue(state2["wot_running"])

        # Capture image serving + validation + 404
        cap_path = replay_lab.resolve_capture_path("scene_a", "shot.png")
        cap_path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (4, 4), (10, 20, 30)).save(cap_path, format="PNG")
        png_bytes = cap_path.read_bytes()

        status, raw, hdrs = self._request(
            "GET", "/api/replay-lab/capture-image?scene=scene_a&file=shot.png", parse_json=False
        )
        self.assertEqual(status, 200)
        self.assertEqual(raw, png_bytes)
        self.assertEqual(hdrs.get("Content-Type"), "image/png")
        self.assertEqual(hdrs.get("Cache-Control"), "private, max-age=60")

        self.assertEqual(self._get("/api/replay-lab/capture-image?scene=scene_a&file=missing.png")[0], 404)
        self.assertEqual(self._get("/api/replay-lab/capture-image?scene=../etc&file=shot.png")[0], 400)
        self.assertEqual(self._get("/api/replay-lab/capture-image?scene=scene_a&file=shot.jpg")[0], 400)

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

    def test_scenes_and_captures_crud_routes(self):
        # Invalid scene -> 400
        status, _ = self._post("/api/replay-lab/scenes", {"time_sec": -5})
        self.assertEqual(status, 400)

        # Valid scene -> 200
        status, created = self._post("/api/replay-lab/scenes", {
            "id": "bridge_01",
            "name": "Bridge Shot",
            "replay_path": str(self.replay_file),
            "time_sec": 75.5,
            "camera": {"pos": [1, 2, 3], "ypr": [0.1, -0.2, 0.0], "fov": 1.0},
            "hud_visible": False,
        })
        self.assertEqual(status, 200)
        self.assertEqual(created["scene"]["id"], "bridge_01")
        self.assertEqual(len(created["scenes"]), 1)

        # Capture delete: invalid -> 400, missing -> 404, existing -> 200
        self.assertEqual(self._post("/api/replay-lab/captures/delete", {"scene_id": "../bad", "file": "a.png"})[0], 400)
        self.assertEqual(self._post("/api/replay-lab/captures/delete", {"scene_id": "bridge_01", "file": "nope.png"})[0], 404)

        cap_path = replay_lab.resolve_capture_path("bridge_01", "shot1.png")
        cap_path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (4, 4)).save(cap_path, format="PNG")
        cap_path.with_suffix(".json").write_text("{}", encoding="utf-8")

        status, del_cap = self._post("/api/replay-lab/captures/delete", {"scene_id": "bridge_01", "file": "shot1.png"})
        self.assertEqual(status, 200)
        self.assertEqual(del_cap, {"ok": True})
        self.assertFalse(cap_path.exists())

        # Scene delete: missing -> 404, existing with delete_captures -> 200
        self.assertEqual(self._post("/api/replay-lab/scenes/delete", {"id": "missing"})[0], 404)
        status, del_scene = self._post("/api/replay-lab/scenes/delete", {"id": "bridge_01", "delete_captures": True})
        self.assertEqual(status, 200)
        self.assertEqual(del_scene, {"ok": True, "scenes": []})
        self.assertFalse((self.lab_dir / "captures" / "bridge_01").exists())

    def test_launch_route_capture_scene_and_errors(self):
        # WoT running -> 409
        with mock.patch.object(web_gui, "is_wot_running", return_value=True):
            status, err_body = self._post("/api/replay-lab/launch", {"mode": "capture", "replay_path": str(self.replay_file)})
        self.assertEqual(status, 409)
        self.assertIn("Close World of Tanks", err_body["error"])

        # Missing replay_path in capture mode -> 400
        with mock.patch.object(web_gui, "is_wot_running", return_value=False):
            status, _ = self._post("/api/replay-lab/launch", {"mode": "capture"})
        self.assertEqual(status, 400)

        # Valid capture launch -> 200
        with mock.patch.object(web_gui, "is_wot_running", return_value=False), \
             mock.patch.object(web_gui, "launch_replay", return_value={"ok": True, "pid": 111}) as launch_mock:
            status, res = self._post("/api/replay-lab/launch", {"mode": "capture", "replay_path": str(self.replay_file)})
        self.assertEqual(status, 200)
        self.assertTrue(res["ok"])
        self.assertEqual(res["mode"], "capture")
        self.assertIsNone(res["screenshot_out"])
        launch_mock.assert_called_once_with(
            str(self.game_dir),
            str(self.replay_file),
            {"mode": "capture", "replay_path": str(self.replay_file), "auto_accept_version": True},
        )

        # Missing scene -> 404
        with mock.patch.object(web_gui, "is_wot_running", return_value=False):
            status, _ = self._post("/api/replay-lab/launch", {"mode": "scene", "scene_id": "missing_scene"})
        self.assertEqual(status, 404)

        # Save a scene and launch with auto_screenshot + meta snapshot
        self._post("/api/replay-lab/scenes", {
            "id": "scene_snap",
            "name": "Bridge",
            "replay_path": str(self.replay_file),
            "time_sec": 30.0,
            "camera": {"pos": [1, 2, 3], "ypr": [0.1, 0.2, 0.0], "fov": 1.0},
            "hud_visible": True,
        })
        with mock.patch.object(web_gui, "is_wot_running", return_value=False), \
             mock.patch.object(web_gui, "launch_replay", return_value={"ok": True, "pid": 222}) as launch_mock:
            status, res = self._post("/api/replay-lab/launch", {
                "mode": "scene",
                "scene_id": "scene_snap",
                "hide_hud": True,
                "auto_screenshot": True,
                "auto_close": True,
                "label": "Ultra High Test",
            })
        self.assertEqual(status, 200)
        self.assertTrue(res["ok"])
        self.assertEqual(res["mode"], "scene")
        self.assertIsNotNone(res["screenshot_out"])
        self.assertTrue(res["screenshot_out"].endswith(".png"))
        self.assertIn("scene_snap", res["screenshot_out"])

        job_arg = launch_mock.call_args.args[2]
        self.assertEqual(job_arg["mode"], "scene")
        self.assertEqual(job_arg["scene_id"], "scene_snap")
        self.assertFalse(job_arg["hud_visible"])
        self.assertTrue(job_arg["hide_hud"])
        self.assertTrue(job_arg["capture"])
        self.assertTrue(job_arg["quit_after"])
        self.assertEqual(job_arg["capture_path"], res["screenshot_out"])
        self.assertEqual(job_arg["meta"], {
            "label": "Ultra High Test",
            "profile": "high",
            "atlas_scale": 4,
            "tanks_count": 1,
            "include_camos": True,
            "replay_cam_enabled": True,
        })

        # FileNotFoundError from launch_replay -> 400
        with mock.patch.object(web_gui, "is_wot_running", return_value=False), \
             mock.patch.object(web_gui, "launch_replay", side_effect=FileNotFoundError("WorldOfTanks.exe not found")):
            status, _ = self._post("/api/replay-lab/launch", {"mode": "capture", "replay_path": str(self.replay_file)})
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
