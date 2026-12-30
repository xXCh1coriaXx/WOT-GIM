"""Frame Inspector tab: F10 captures and the page. Never starts a real program."""
import io
import json
import re
import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent

from PIL import Image  # noqa: E402
from frame_inspector import engine  # noqa: E402
from unified.replay_lab.store import WOTREPLAY_MAGIC, WOTREPLAY_MAGIC_CURRENT  # noqa: E402
from unified.inspector import capture_api, capture_session  # noqa: E402
from tests._rust_host import RustHostServer  # noqa: E402

TOOLS = "/api/inspector"


class InspectorRouteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.replays = self.root / "replays"
        self.replays.mkdir()
        config = self.root / "config.json"
        config.write_text(json.dumps({"schema_version": 1, "ui": {"developer_mode": True}, "game_dir": str(self.root), "paths": {"storage_root": str(self.root)}}), encoding="utf-8")
        self.host = RustHostServer(config, data_dir=self.root, game_dir=self.root).start()
        self.addCleanup(self.host.stop)
        self.token = self.host.token
        self.cfg = {"ui": {"developer_mode": True}, "game_dir": str(self.root), "paths": {"storage_root": str(self.root)}}
        self.tools = capture_api.CaptureTools()

    def call(self, method, path, body=None, token=""):
        return self.host.request(method, path, body=body, auth=bool(token))[:2]

    def act(self, action, **fields):
        return self.call("POST", TOOLS, {"action": action, **fields}, self.token)

    def add_replay(self, name, magic=WOTREPLAY_MAGIC_CURRENT):
        metadata = b'{"mapDisplayName":"Glacier"}'
        (self.replays / name).write_bytes(struct.pack("<III", magic, 1, len(metadata)) + metadata)
        return self.replays / name

    def add_frame(self, name, **about):
        folder = self.root / "frame_captures"
        folder.mkdir(exist_ok=True)
        screen = io.BytesIO()
        Image.new("RGB", (640, 360), (200, 40, 40)).save(screen, "JPEG")
        head = struct.pack("<4s4xII16sHHI", b"RDOC", 0x102, 0, b"1.47", 640, 360, len(screen.getvalue()))
        (folder / name).write_bytes(head + screen.getvalue() + b"frame data")
        if about:
            (folder / name).with_suffix(".json").write_text(json.dumps(about), encoding="utf-8")
        return folder / name

    def test_lists_replays_and_frames_and_opens_a_replay(self):
        replay = self.add_replay("glacier.wotreplay", WOTREPLAY_MAGIC)
        self.add_replay("current.wotreplay")
        (self.replays / "temp.wotreplay").touch()
        frame = self.add_frame("wot_1_frame2.rdc", replay="glacier.wotreplay", mods=False)
        code, tools = self.call("GET", TOOLS)
        self.assertEqual(code, 200)
        self.assertCountEqual([x["name"] for x in tools["replays"]], ["glacier.wotreplay", "current.wotreplay"])
        self.assertEqual([(x["path"], x["replay"], x["mods"]) for x in tools["captures"]],
                         [(str(frame), "glacier.wotreplay", False)])
        with mock.patch.object(capture_api, "open_replay") as launch:
            self.tools.action(self.cfg, {"action": "launch", "replay": replay.name})
            launch.assert_called_once_with(self.root, replay)
            code, body = self.act("launch", replay="../config.json")
            self.assertEqual(code, 400)
            self.assertIn("Choose a replay", body.get("error", ""))
        code, body = self.act("delete")
        self.assertEqual(code, 400)
        self.assertEqual(body.get("error"), "Unknown inspector action")

    def test_show_in_folder_selects_the_frame(self):
        frame = self.add_frame("wot_1_frame2.rdc")
        with mock.patch.object(capture_api.subprocess, "Popen") as explorer:
            self.tools.action(self.cfg, {"action": "show", "name": frame.name})
            explorer.assert_called_once_with(["explorer", f"/select,{frame}"], creationflags=capture_api.DETACHED)
            for bad in ("gone.rdc", "../config.json", 'a" & calc.rdc', None):
                with self.assertRaises(ValueError):
                    self.tools.action(self.cfg, {"action": "show", "name": bad})
            explorer.assert_called_once()

    def test_picture_comes_from_the_frame_itself(self):
        self.add_frame("wot_1_frame2.rdc")
        config = {"game_dir": str(self.root), "paths": {"storage_root": str(self.root)}}
        with Image.open(io.BytesIO(capture_api.picture(config, "wot_1_frame2.rdc"))) as image:
            self.assertEqual(image.size, (320, 180))
        self.assertEqual(self.call("GET", TOOLS + "/picture?name=..%2Fconfig.json")[0], 404)
        self.assertEqual(self.call("GET", TOOLS + "/picture?name=gone.rdc")[0], 404)

    def test_malformed_sidecars_do_not_break_capture_list(self):
        frame = self.add_frame("wot_1_frame2.rdc")
        frame.with_suffix(".json").write_text("null", encoding="utf-8")
        code, result = self.call("GET", TOOLS)
        self.assertEqual(code, 200)
        self.assertEqual(result["captures"][0]["replay"], "")

    def test_existing_replay_becomes_selectable_when_its_header_is_written(self):
        (self.replays / "running.wotreplay").touch()
        self.assertEqual(self.call("GET", TOOLS)[1]["replays"], [])
        self.add_replay("running.wotreplay")
        self.assertEqual(self.call("GET", TOOLS)[1]["replays"],
                         [{"name": "running.wotreplay", "label": "Glacier"}])

    def test_capture_and_cleanup_of_a_cut_short_one_use_the_helper(self):
        replay = self.add_replay("glacier.wotreplay")
        with mock.patch.object(capture_api, "is_wot_running", return_value=False), \
             mock.patch.object(capture_api.engine, "ready", return_value=False) as renderdoc, \
             mock.patch.object(capture_api.subprocess, "Popen") as launch:
            launch.return_value.poll.return_value = 0
            with self.assertRaisesRegex(ValueError, "Install RenderDoc"):
                self.tools.action(self.cfg, {"action": "launch_capture", "replay": replay.name})
            renderdoc.return_value = True
            self.tools.action(self.cfg, {"action": "launch_capture", "replay": replay.name},
                              config_path=str(self.root / "config.json"))
            self.assertEqual(launch.call_args.args[0][-4:-2], ["--config", str(self.root / "config.json")])
            self.assertEqual(launch.call_args.args[0][2:6], ["-m", "unified.inspector.capture_session", str(self.root), str(replay)])
            self.assertEqual(launch.call_args.args[0][-2:], ["--capture", str(self.root / "frame_captures")])
            self.tools.action(self.cfg, {"action": "launch_capture", "replay": replay.name, "mods": False})
            self.assertEqual(launch.call_args.args[0][-1], "--without-mods")
            (self.root / capture_api.PROFILE_STATE / capture_api.REPLAY_PENDING).touch()
            self.tools.action(self.cfg, {"action": "launch", "replay": replay.name})
            self.assertNotIn("--capture", launch.call_args.args[0])
            launch.return_value.poll.return_value = None
            with self.assertRaisesRegex(ValueError, "Close the current replay"):
                self.tools.action(self.cfg, {"action": "launch", "replay": replay.name})
        status = self.root / capture_api.CAPTURE_STATUS
        status.write_text(json.dumps({"state": "ready", "message": "F10 is ready."}), encoding="utf-8")
        self.assertEqual(self.call("GET", TOOLS)[1]["capture"]["state"], "ready")

    def test_post_inspector_preserves_stdin_payload_through_worker(self):
        code, body = self.act("launch_capture", replay="missing.wotreplay", mods=True)
        self.assertEqual(code, 400)
        self.assertEqual(body.get("error"), "The replay file is missing or invalid")
        code, body = self.act("show", name="gone.rdc")
        self.assertEqual(code, 400)
        self.assertEqual(body.get("error"), "This frame is gone. Click Refresh")


class CaptureSessionTests(unittest.TestCase):
    def test_settings_change_inside_the_proxy_section_only(self):
        ini = b"[ShadowProxy]\r\nEnabled=1\r\nLogLevel=2\r\n[Other]\r\nEnabled=1\r\n"
        self.assertEqual(capture_session._change_ini(ini, {b"enabled": b"Enabled=0"}),
                         b"[ShadowProxy]\r\nLogLevel=2\r\nEnabled=0\r\n[Other]\r\nEnabled=1\r\n")

    def test_temporary_proxy_restores_on_success_and_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = Path(tmp).resolve()
            target = client / capture_session.INI
            target.parent.mkdir()
            target.write_bytes(b"original")
            transaction = capture_session.ProfileTransaction(client, {capture_session.INI})
            for fail in (False, True):
                try:
                    with transaction.temporary({capture_session.INI: b"one session"}):
                        self.assertEqual(target.read_bytes(), b"one session")
                        if fail:
                            raise RuntimeError("replay exited")
                except RuntimeError as err:
                    self.assertTrue(fail)
                    self.assertEqual(str(err), "replay exited")
                self.assertEqual(target.read_bytes(), b"original")
                self.assertFalse(transaction.pending.exists())


class RenderDocSessionTests(unittest.TestCase):
    INI = b"[ShadowProxy]\r\nEnabled=1\r\nLogLevel=0\r\n"
    BUILD = b"build with RenderDoc: loaded"

    def run_session(self, steps, log=b"RenderDoc: loaded, F10 captures", installed=True, mods=True, staged=False):
        """Fake one replay. Each step is what the frame file holds at the next check; b"" means no file."""
        with tempfile.TemporaryDirectory() as tmp:
            client = Path(tmp).resolve()
            (client / "win64").mkdir()
            build = client / "build"
            build.mkdir()
            (build / "d3d11.dll").write_bytes(self.BUILD)
            (build / "eu_shadow_proxy.ini").write_bytes(self.INI)
            files = {capture_session.DLL: b"installed", capture_session.INI: self.INI} if installed else {}
            for name, data in files.items():
                (client / name).write_bytes(data)
            folder, seen, messages = client / "frames", {}, []
            stage = client / "stage" if staged else folder

            def play(_client, _replay, env, *, mods):
                seen.update(mods=mods, dll=(client / capture_session.DLL).read_bytes(),
                            ini=(client / capture_session.INI).read_bytes())
                (client / capture_session.LOG).write_bytes(log)
                left = iter(steps)

                def poll():
                    data = next(left, None)
                    if data:
                        Path(env["WOTGIM_RENDERDOC_OUT"] + "_frame1.rdc").write_bytes(data)
                    return 0 if data is None else None
                return SimpleNamespace(poll=poll)

            status = capture_session._status
            with mock.patch.multiple(capture_session, PROXY_BUILD=build, open_replay=play,
                                     ensure_wot_not_running=mock.DEFAULT, ensure_dll_is_ours=mock.DEFAULT,
                                     staging_folder=lambda _folder: stage), \
                 mock.patch.object(capture_session.time, "sleep"), \
                 mock.patch.object(capture_session, "_status", side_effect=lambda out, state, text, **extra: (
                     messages.append(text), status(out, state, text, **extra))):
                capture_session.run_capture(client, client / "a.wotreplay", client / "status.json", client / "MOD",
                                            folder, mods=mods)
            self.assertEqual({name: (client / name).read_bytes() for name in (capture_session.DLL, capture_session.INI)
                              if (client / name).is_file()}, files)
            about = [json.loads(path.read_text(encoding="utf-8")) for path in folder.glob("*_frame1.json")]
            return json.loads((client / "status.json").read_text(encoding="utf-8")), messages, seen, about

    def test_session_reports_the_result_and_restores_the_files(self):
        done, _, seen, about = self.run_session([b"frame"])
        self.assertEqual(done["state"], "finished")
        self.assertTrue(done["path"].endswith("_frame1.rdc"))
        self.assertEqual(seen, {"mods": True, "dll": self.BUILD, "ini": b"[ShadowProxy]\r\nEnabled=1\r\nLogLevel=1\r\n"})
        self.assertEqual(about, [{"replay": "a.wotreplay", "mods": True, "proxy": {"Enabled": "1", "LogLevel": "1"}}])
        self.assertIn("without a saved frame", self.run_session([b""])[0]["message"])
        self.assertIn("did not load", self.run_session([b""], log=b"")[0]["message"])

    def test_without_our_proxy_or_mods_the_game_stays_stock(self):
        _, _, seen, about = self.run_session([b"frame"], installed=False, mods=False)
        self.assertIn(b"Enabled=0", seen["ini"])
        self.assertIs(seen["mods"], False)
        self.assertIs(about[0]["mods"], False)

    def test_without_mods_disables_proxy_and_keeps_camera_studio(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = Path(tmp).resolve()
            (client / "win64").mkdir()
            (client / "mods/2.4.2.2").mkdir(parents=True)
            (client / "res_mods/2.4.2.2").mkdir(parents=True)
            (client / "mods/2.4.2.2/wotgim_camera_studio.wotmod").write_bytes(b"cam")
            (client / "mods/2.4.2.2/zzz_wotgim_core.wotmod").write_bytes(b"core")
            (client / "res_mods/2.4.2.2/extra.txt").write_bytes(b"x")
            build = client / "build"
            build.mkdir()
            (build / "d3d11.dll").write_bytes(self.BUILD)
            (build / "eu_shadow_proxy.ini").write_bytes(self.INI)
            (client / capture_session.DLL).write_bytes(b"installed")
            (client / capture_session.INI).write_bytes(self.INI)
            seen = {}

            def play(_client, _replay, env, *, mods):
                seen["mods"] = mods
                seen["ini"] = (client / capture_session.INI).read_bytes()
                seen["active_mods"] = sorted(p.name for p in (client / "mods/2.4.2.2").iterdir())
                seen["active_res_mods"] = sorted(p.name for p in (client / "res_mods/2.4.2.2").iterdir())
                (client / capture_session.LOG).write_bytes(b"RenderDoc: loaded")
                Path(env["WOTGIM_RENDERDOC_OUT"] + "_frame1.rdc").write_bytes(b"frame")
                steps = iter([None, 0])
                return SimpleNamespace(poll=lambda: next(steps, 0))

            with mock.patch.multiple(capture_session, PROXY_BUILD=build, open_replay=play,
                                     ensure_wot_not_running=mock.DEFAULT, ensure_dll_is_ours=mock.DEFAULT,
                                     staging_folder=lambda folder: folder), \
                 mock.patch.object(capture_session.time, "sleep"):
                capture_session.run_capture(client, client / "a.wotreplay", client / "status.json",
                                            client / "MOD", client / "frames", mods=False)
            self.assertIn(b"Enabled=0", seen["ini"])
            self.assertIs(seen["mods"], True)
            self.assertEqual(seen["active_mods"], ["wotgim_camera_studio.wotmod"])
            self.assertEqual(seen["active_res_mods"], [])
            self.assertEqual(sorted(p.name for p in (client / "mods/2.4.2.2").iterdir()),
                             ["wotgim_camera_studio.wotmod", "zzz_wotgim_core.wotmod"])
            self.assertEqual(sorted(p.name for p in (client / "res_mods/2.4.2.2").iterdir()), ["extra.txt"])

    def test_frame_counts_as_saved_only_when_it_stops_growing(self):
        messages = self.run_session([b"", b"a", b"ab", b"ab", b"ab"])[1]
        self.assertEqual([m.split(".")[0] for m in messages[2:4]], ["Saving the frame", "Saved 1 frame"])
        self.assertEqual(len(messages), 5)

    def test_frames_saved_on_the_fast_drive_move_to_the_capture_folder(self):
        with mock.patch.object(capture_session, "_spawn_background_move", return_value=False):
            done, messages, _, about = self.run_session([b"frame"], staged=True)
        self.assertEqual(done["state"], "finished")
        self.assertEqual(Path(done["path"]).parent.name, "frames")
        self.assertTrue(any(m.startswith("Moving 1 frame to") for m in messages))
        self.assertEqual(len(about), 1)

    def test_staged_frames_can_move_in_background_and_release_lock_immediately(self):
        calls = []

        def fake_spawn(staging, folder, prefix, about):
            calls.append((staging, folder, prefix, about))
            capture_session.move_staged_frames(staging, folder, prefix, about)
            return True

        with mock.patch.object(capture_session, "_spawn_background_move", side_effect=fake_spawn):
            done, messages, _, about = self.run_session([b"frame"], staged=True)
        self.assertEqual(done["state"], "finished")
        self.assertIn("in the background", done["message"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(about), 1)

    def test_staging_stays_in_the_capture_folder_on_the_same_drive(self):
        folder = capture_session.ROOT / "scratch" / "frames"
        self.assertEqual(capture_session.staging_folder(folder), folder)

    def test_without_mods_starts_the_game_in_safe_mode(self):
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(capture_session, "ensure_wot_not_running"), \
             mock.patch.object(capture_session.subprocess, "Popen") as launch:
            exe = Path(tmp) / "WorldOfTanks.exe"
            exe.touch()
            capture_session.open_replay(Path(tmp), Path("a.wotreplay"), mods=False)
            self.assertEqual(launch.call_args.args[0], [str(exe), "-safe", "a.wotreplay"])


class EngineTests(unittest.TestCase):
    def test_thumbnail_rejects_an_invalid_size_before_reading_the_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            capture = Path(tmp) / "bad.rdc"
            capture.write_bytes(struct.pack("<4s4xII16sHHI", b"RDOC", 0x102, 0, b"1.47", 640, 360, 0xffffffff))
            with self.assertRaisesRegex(ValueError, "invalid screen picture size"):
                engine.thumbnail(capture)

    def test_first_start_questions_are_answered_but_a_choice_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(engine.os.environ, {"APPDATA": tmp}):
            path = Path(tmp) / "qrenderdoc" / "UI.config"
            engine.silence()
            # RenderDoc rejects a settings file without its format marker.
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")),
                             {"rdocConfigData": 1, "Analytics_TotalOptOut": True, "CheckUpdate_AllowChecks": False})
            path.write_text('{"Analytics_TotalOptOut": false, "CheckUpdate_AllowChecks": false, "Other": 1}',
                            encoding="utf-8")
            engine.silence()
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")),
                             {"rdocConfigData": 1, "Analytics_TotalOptOut": False, "CheckUpdate_AllowChecks": False,
                              "Other": 1})


class InspectorPageTests(unittest.TestCase):
    def test_every_id_used_exists(self):
        static = ROOT / "unified" / "gui_static"
        # The panel itself is shown by shell.js; everything inside it belongs to inspector.js.
        script = (static / "js" / "inspector.js").read_text(encoding="utf-8")
        page = (static / "index.html").read_text(encoding="utf-8")
        ids = set(re.findall(r'id="([\w-]+)"', page))
        self.assertEqual(set(re.findall(r'\$\("([\w-]+)"\)', script)) - ids, set())
        # The panel's own id is shown by shell.js; everything inside it belongs to inspector.js.
        panel = page[page.index('id="panel-inspector"') + 20:page.index('id="panel-settings"')]
        unused = {i for i in re.findall(r'id="([\w-]+)"', panel) if f'"{i}"' not in script and f'="{i}"' not in panel.replace(f'id="{i}"', "", 1)}
        self.assertEqual(unused, set())


if __name__ == "__main__":
    unittest.main()
