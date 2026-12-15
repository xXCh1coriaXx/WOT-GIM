"""FSR 4.1 replays: lab checks, replay checks and copies, lifecycle reporting and separation from normal play.

Everything runs against a fake lab in a temporary folder. The session script is a stand-in that only prints.
"""

import hashlib
import importlib
import json
import os
import struct
import sys
import tempfile
import threading
import types
import unittest
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

from textures.scripts import app_paths  # noqa: E402
from unified.replay_lab import fsr_mods, fsr_replay, rtss_watch  # noqa: E402

FAKE_SESSION = """
import os, pathlib, sys
mode = os.environ.get("FAKE_FSR_MODE", "ok")
dll = pathlib.Path(os.environ["FAKE_FSR_DLL"])
replay = pathlib.Path(sys.argv[1])
print("replay", replay.name, "present" if replay.is_file() else "missing", sys.argv[2][:8], "game", sys.argv[3])
if sys.argv[4:] == ["capture"]:
    # The capture proxy logs RenderDoc loading next to the game; F10 then writes a frame.
    log = pathlib.Path(sys.argv[0]).parent / "FSR41-Replay-C1/win64/eu_shadow_proxy.log"
    log.write_bytes(b"RenderDoc: loaded, F10 captures")
    pathlib.Path(os.environ["WOTGIM_RENDERDOC_OUT"] + "_frame77.rdc").write_bytes(b"rdc")
    print("capture with", pathlib.Path(os.environ["WOTGIM_RENDERDOC"]).name)
if mode == "stuck":
    dll.write_bytes(b"amd proxy")
if mode in ("fail", "stuck"):
    sys.exit("Replay test incomplete. Client exit 3")
print("AMD sharpening 0.15, WoT sharpening disabled on 92 frames")
"""

BUSY_CHECK = fsr_replay._busy  # the real function, before FakeLab mocks it


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def wotreplay(version="2.4.2.1", map_name="05_prohorovka"):
    meta = json.dumps({"mapName": map_name, "mapDisplayName": "Prokhorovka", "playerVehicle": "ussr-R45_IS-7",
                       "clientVersionFromExe": version}).encode()
    return struct.pack("<III", 0x11343212, 1, len(meta)) + meta


class FakeLab(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.lab = self.root / "fsr41-lab"
        self.client = self.root / "FSR41-Replay-C1"
        self.wrapper = self.root / "fake_session.py"
        observer = self.lab / "gate-c/replay-build/d3d11.dll"
        self.cliff = self.client / "replays/cliff.wotreplay"
        for path, data in ((self.wrapper, FAKE_SESSION.encode()), (observer, b"observer"),
                           (self.client / "win64/d3d11.dll", b"observer"), (self.cliff, wotreplay("2.4.2.0"))):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        for name in ("mods/2.4.2.1", "res_mods/2.4.2.1"):
            (self.client / name).mkdir(parents=True)
        self.live = self.root / "live_game"
        (self.live / "replays").mkdir(parents=True)
        self.replay = self.live / "replays/battle.wotreplay"
        self.replay.write_bytes(wotreplay())
        runtime = {"fsr41-lab/gate-c/replay-build/d3d11.dll": sha(b"observer")}
        capture_dll = self.lab / "gate-c/amd-capture-build/d3d11.dll"
        capture_dll.parent.mkdir(parents=True)
        capture_dll.write_bytes(b"capture proxy")
        capture = {"fsr41-lab/gate-c/amd-capture-build/d3d11.dll": sha(b"capture proxy")}
        self.renderdoc = self.root / "renderdoc/renderdoc.dll"
        self.renderdoc.parent.mkdir()
        self.renderdoc.write_bytes(b"rd")
        self.enterContext(mock.patch.object(fsr_replay, "_renderdoc", return_value=self.renderdoc))
        for name, value in (("WORKSPACE", self.root), ("LAB", self.lab), ("CLIENT", self.client),
                            ("RUNTIME", runtime), ("CAPTURE_RUNTIME", capture), ("WRAPPER", self.wrapper)):
            self.enterContext(mock.patch.object(fsr_replay, name, value))
        self.enterContext(mock.patch.object(app_paths, "DATA_ROOT", str(self.root / "data")))
        self.enterContext(mock.patch.object(fsr_replay, "_busy", return_value=""))
        self.enterContext(mock.patch.object(rtss_watch, "entries", return_value=None))
        fsr_replay._digest.cache_clear()

    def run_fsr(self, mode="ok", replay=None, mods=True, frames=""):
        env = {"FAKE_FSR_MODE": mode, "FAKE_FSR_DLL": str(self.client / "win64/d3d11.dll")}
        with mock.patch.dict(os.environ, env):
            return fsr_replay.run(str(self.live), str(replay or self.replay), mods, frames)


class FsrStatusTests(FakeLab):
    def test_a_verified_lab_is_available(self):
        state = fsr_replay.status(str(self.live))
        self.assertEqual(state, {"installed": True, "available": True, "reason": "", "capture": True,
                                 "capture_reason": ""})

    def test_f10_frames_need_the_verified_capture_build(self):
        (self.lab / "gate-c/amd-capture-build/d3d11.dll").write_bytes(b"other")
        state = fsr_replay.status(str(self.live))
        self.assertTrue(state["available"])
        self.assertFalse(state["capture"])
        self.assertIn("amd-capture-build/d3d11.dll isn't the verified version", state["capture_reason"])

    def test_missing_lab_is_not_offered(self):
        with mock.patch.object(fsr_replay, "LAB", self.root / "absent"):
            state = fsr_replay.status(str(self.live))
        self.assertFalse(state["installed"])
        self.assertFalse(state["available"])
        self.assertIn("aren't on this PC", state["reason"])

    def test_changed_or_missing_runtime_files_are_rejected(self):
        observer = self.lab / "gate-c/replay-build/d3d11.dll"
        observer.write_bytes(b"changed")
        self.assertIn("isn't the verified version", fsr_replay.problem(str(self.live), cached=False))
        observer.unlink()
        self.assertIn("is missing", fsr_replay.problem(str(self.live), cached=False))

    def test_hard_links_are_rejected(self):
        os.link(self.lab / "gate-c/replay-build/d3d11.dll", self.root / "elsewhere.dll")
        self.assertIn("is a link", fsr_replay.problem(str(self.live), cached=False))

    def test_the_live_game_and_mods_in_the_copy_are_rejected(self):
        for live in (self.client, self.client / "win64", self.root):
            with self.subTest(live=live):
                self.assertIn("overlaps the game folder", fsr_replay.problem(str(live)))
        (self.client / "mods/2.4.2.1/zzz_wotgim_core.wotmod").write_bytes(b"x")
        self.assertIn("must be empty, but they have mods/2.4.2.1/zzz_wotgim_core.wotmod",
                      fsr_replay.problem(str(self.live)))


class ReplayCheckTests(FakeLab):
    def test_any_2_4_2_replay_is_accepted(self):
        for version in ("2.4.2.1", "2.4.2.0"):
            self.replay.write_bytes(wotreplay(version))
            self.assertEqual(fsr_replay.check_replay(str(self.replay))["map_name"], "05_prohorovka")

    def test_other_versions_broken_files_and_odd_paths_are_refused(self):
        self.replay.write_bytes(wotreplay("1.28.1.0"))
        with self.assertRaisesRegex(ValueError, "recorded in 1.28.1"):
            fsr_replay.check_replay(str(self.replay))
        self.replay.write_bytes(b"not a replay")
        with self.assertRaisesRegex(ValueError, "isn't a readable replay"):
            fsr_replay.check_replay(str(self.replay))
        for path in ("", "battle.wotreplay", str(self.live / "x.txt")):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "Choose a .wotreplay"):
                fsr_replay.check_replay(path)
        with self.assertRaisesRegex(ValueError, "missing"):
            fsr_replay.check_replay(str(self.live / "replays/gone.wotreplay"))


class FsrRunTests(FakeLab):
    def test_the_exact_replay_is_copied_for_the_run_and_removed_after(self):
        result = self.run_fsr()
        self.assertTrue(result["proxy_restored"])
        log = Path(result["log"]).read_text(encoding="utf-8")
        self.assertIn(f"replay battle.wotreplay present {sha(wotreplay())[:8]}", log)
        self.assertIn("92 frames", log)
        self.assertFalse((self.client / "replays/battle.wotreplay").exists())
        self.assertTrue(self.replay.is_file())
        self.assertEqual(sorted(p.name for p in (self.client / "replays").iterdir()), ["cliff.wotreplay"])

    def test_f10_frames_are_saved_with_what_made_them(self):
        frames = self.root / "frames"
        result = self.run_fsr(mods=False, frames=str(frames))
        saved = [Path(path) for path in result["frames"]]
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].parent, frames)
        self.assertRegex(saved[0].name, r"^wot_\d{8}_\d{6}_fsr_[0-9a-f]{8}_frame77\.rdc$")
        about = json.loads(saved[0].with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual((about["replay"], about["mods"]), ("battle.wotreplay", False))
        self.assertIn("FSR 4.1.2", about["fsr"])
        log = Path(result["log"]).read_text(encoding="utf-8")
        self.assertIn("capture with renderdoc.dll", log)
        self.assertIn("Saved 1 FSR frame for the Frame Inspector.", log)

    def test_without_f10_renderdoc_never_reaches_the_game(self):
        with mock.patch.dict(os.environ, {"WOTGIM_RENDERDOC": str(self.renderdoc)}):
            result = self.run_fsr()
        self.assertEqual(result["frames"], [])
        log = Path(result["log"]).read_text(encoding="utf-8")
        self.assertNotIn("capture", log.splitlines()[0])
        self.assertNotIn("capture with", log)

    def test_f10_frames_are_refused_without_the_capture_build_or_renderdoc(self):
        with mock.patch.object(fsr_replay.subprocess, "Popen") as popen:
            (self.lab / "gate-c/amd-capture-build/d3d11.dll").write_bytes(b"other")
            with self.assertRaisesRegex(RuntimeError, "amd-capture-build/d3d11.dll isn't the verified version"):
                fsr_replay.run(str(self.live), str(self.replay), True, str(self.root / "frames"))
            (self.lab / "gate-c/amd-capture-build/d3d11.dll").write_bytes(b"capture proxy")
            self.renderdoc.unlink()
            with self.assertRaisesRegex(RuntimeError, "needs RenderDoc"):
                fsr_replay.run(str(self.live), str(self.replay), True, str(self.root / "frames"))
        popen.assert_not_called()

    def test_frame_watch_reports_ready_and_each_finished_frame(self):
        frames, log = self.root / "frames", self.client / "win64/eu_shadow_proxy.log"
        frames.mkdir()
        watch = fsr_replay.FrameWatch(frames, "wot_x", log)
        with mock.patch("builtins.print") as said:
            watch.sample()
            log.write_bytes(b"RenderDoc: loaded, F10 captures")
            (frames / "wot_x_frame1.rdc").write_bytes(b"12")
            watch.sample()  # still growing as far as the watch knows
            watch.sample()
            watch.sample()
        lines = [call.args[0] for call in said.call_args_list]
        self.assertEqual(lines, ["F10 is ready. Pause the replay, click inside the game, then press F10 once.",
                                 "Saved frame wot_x_frame1.rdc. Press F10 for another, or close the game."])

    def test_the_game_folder_is_passed_on_and_required(self):
        log = Path(self.run_fsr()["log"]).read_text(encoding="utf-8")
        self.assertIn(f"game {self.live}", log)
        with mock.patch.object(fsr_replay.subprocess, "Popen") as popen, \
                self.assertRaisesRegex(RuntimeError, "Set your game folder"):
            fsr_replay.run("", str(self.replay))
        popen.assert_not_called()

    def test_without_mods_no_game_folder_is_needed_or_passed_on(self):
        with mock.patch.object(fsr_replay, "problem", return_value=""), \
                mock.patch.dict(os.environ, {"FAKE_FSR_MODE": "ok", "FAKE_FSR_DLL": str(self.client / "win64/d3d11.dll")}):
            result = fsr_replay.run("", str(self.replay), mods=False)
        log = Path(result["log"]).read_text(encoding="utf-8")
        self.assertIn("RTSS wasn't running", result["rtss"])
        self.assertTrue(log.splitlines()[0].endswith(f"{fsr_replay.WRAPPER} {self.client / 'replays' / self.replay.name} "
                                                     f"{sha(self.replay.read_bytes())} "))

    def test_mod_copies_left_by_an_interrupted_run_are_removed_first(self):
        leftover = self.client / "mods/2.4.2.1/zzz_wotgim_core.wotmod"
        leftover.write_bytes(b"core")
        (self.client / fsr_mods.MANIFEST).write_text(json.dumps({"mods/2.4.2.1/zzz_wotgim_core.wotmod": 4}),
                                                     encoding="utf-8")
        self.assertEqual(fsr_replay.problem(str(self.live)), "")
        self.run_fsr()
        self.assertFalse(leftover.exists())
        self.assertFalse((self.client / fsr_mods.MANIFEST).exists())

    def test_a_replay_already_in_the_copy_is_used_in_place_and_kept(self):
        self.run_fsr(replay=self.cliff)
        self.assertTrue(self.cliff.is_file())
        same = self.client / "replays/battle.wotreplay"
        same.write_bytes(wotreplay())
        self.run_fsr()
        self.assertTrue(same.is_file())

    def test_a_different_file_with_the_same_name_is_never_overwritten(self):
        other = self.client / "replays/battle.wotreplay"
        other.write_bytes(wotreplay("2.4.2.0", "02_malinovka"))
        with self.assertRaisesRegex(RuntimeError, "already has a different file"):
            self.run_fsr()
        self.assertEqual(other.read_bytes(), wotreplay("2.4.2.0", "02_malinovka"))

    def test_rejected_checks_or_a_busy_client_never_start_anything(self):
        with mock.patch.object(fsr_replay.subprocess, "Popen") as popen:
            (self.lab / "gate-c/replay-build/d3d11.dll").write_bytes(b"other")
            with self.assertRaisesRegex(RuntimeError, "not started.*verified version"):
                self.run_fsr()
            (self.lab / "gate-c/replay-build/d3d11.dll").write_bytes(b"observer")
            with mock.patch.object(fsr_replay, "_busy", return_value="Close fsr41c2.exe first."), \
                    self.assertRaisesRegex(RuntimeError, "Close fsr41c2.exe first"):
                self.run_fsr()
            self.replay.write_bytes(wotreplay("1.28.1.0"))
            with self.assertRaisesRegex(RuntimeError, "not started.*recorded in 1.28.1"):
                self.run_fsr()
        popen.assert_not_called()
        self.assertFalse((self.client / "replays/battle.wotreplay").exists())

    def test_busy_check_names_running_clients_and_workers(self):
        from unified import running_instances

        with mock.patch.object(running_instances, "running_process_names",
                               return_value={"worldoftanks.exe", "fsr41c2.exe"}):
            reason = BUSY_CHECK()
        self.assertIn("worldoftanks.exe", reason)
        self.assertIn("fsr41c2.exe", reason)
        with mock.patch.object(running_instances, "running_process_names", return_value={"explorer.exe"}):
            self.assertEqual(BUSY_CHECK(), "")

    def test_launch_failure_reports_the_lab_reason_restoration_and_removes_the_copy(self):
        with self.assertRaisesRegex(RuntimeError, "Client exit 3.*original proxy again"):
            self.run_fsr("fail")
        self.assertFalse((self.client / "replays/battle.wotreplay").exists())

    def test_an_unrestored_proxy_is_reported(self):
        with self.assertRaisesRegex(RuntimeError, "still has the FSR proxy"):
            self.run_fsr("stuck")
        self.assertFalse(fsr_replay.proxy_restored())


class LabWrapperTests(unittest.TestCase):
    """fsr_session.py keeps the lab's preflight and lifecycle, swaps the replay and brings the player's mods."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.client = self.root / "client"
        (self.client / "replays").mkdir(parents=True)
        for name in ("mods/2.4.2.1", "res_mods/2.4.2.1"):
            (self.client / name).mkdir(parents=True)
        self.live = self.root / "live"
        (self.live / "mods/2.4.2.1/configs").mkdir(parents=True)
        (self.live / "mods/2.4.2.1/zzz_wotgim_core.wotmod").write_bytes(b"core")
        (self.live / "mods/2.4.2.1/configs/x.json").write_bytes(b"{}")
        self.cliff = self.client / "replays/cliff.wotreplay"
        self.chosen = self.client / "replays/battle.wotreplay"
        self.cliff.write_bytes(b"cliff")
        self.chosen.write_bytes(b"battle")
        self.seen = []
        lab = types.SimpleNamespace(CLIENT=self.client, REPLAY=self.cliff,
                                    digest=lambda path: sha(Path(path).read_bytes()))

        def lab_preflight():
            # The lab's own check: no files at all in the copy's mod folders.
            self.assertEqual(fsr_mods.foreign_files(self.client) + list(fsr_mods._manifest(self.client)), [])
            self.seen.append(("preflight", lab.REPLAY))

        def lab_replay():
            lab.preflight()
            self.seen.append(("replay", lab.REPLAY, runner.BUILD,
                              sorted(fsr_mods._manifest(self.client)),
                              (self.client / "mods/2.4.2.1/zzz_wotgim_core.wotmod").is_file()))
            if self.fail_replay:
                raise RuntimeError("Client exit 3")

        lab.preflight = lab_preflight
        runner = types.SimpleNamespace(HERE=self.root / "gate-c", BUILD=None, replay=lab_replay)
        self.lab, self.runner, self.fail_replay = lab, runner, False
        self.enterContext(mock.patch.dict(sys.modules, {"session": lab, "c3_session": runner, "fsr_mods": fsr_mods}))
        sys.modules.pop("unified.replay_lab.fsr_session", None)
        self.wrapper = importlib.import_module("unified.replay_lab.fsr_session")
        self.addCleanup(sys.modules.pop, "unified.replay_lab.fsr_session", None)

    def main(self):
        self.wrapper.main([str(self.chosen), sha(b"battle"), str(self.live)])

    def test_lab_preflight_then_mods_then_the_amd_session_with_the_chosen_replay(self):
        self.main()
        self.assertEqual(self.seen, [
            ("preflight", self.cliff),
            ("replay", self.chosen, self.root / "gate-c/amd-build",
             ["mods/2.4.2.1/configs/x.json", "mods/2.4.2.1/zzz_wotgim_core.wotmod"], True)])
        self.assertEqual(self.lab.REPLAY, self.chosen)

    def test_capture_uses_the_capture_build_and_nothing_else_is_accepted(self):
        self.wrapper.main([str(self.chosen), sha(b"battle"), "", "capture"])
        self.assertEqual(self.seen[-1][2], self.root / "gate-c/amd-capture-build")
        with self.assertRaisesRegex(ValueError, "Expected the replay path"):
            self.wrapper.main([str(self.chosen), sha(b"battle"), "", "other"])

    def test_an_empty_game_folder_starts_without_mods(self):
        self.wrapper.main([str(self.chosen), sha(b"battle"), ""])
        self.assertEqual(self.seen[-1][3:], ([], False))

    def test_the_mod_copies_are_removed_after_the_session_even_when_it_fails(self):
        self.fail_replay = True
        with self.assertRaisesRegex(RuntimeError, "Client exit 3"):
            self.main()
        self.assertEqual([p for p in (self.client / "mods").rglob("*") if p.is_file()], [])
        self.assertFalse((self.client / "mods/2.4.2.1/configs").exists())
        self.assertTrue((self.client / "mods/2.4.2.1").is_dir())
        self.assertFalse((self.client / fsr_mods.MANIFEST).exists())
        self.assertTrue((self.live / "mods/2.4.2.1/zzz_wotgim_core.wotmod").is_file())

    def test_the_chosen_replay_must_be_the_verified_file_in_the_copy(self):
        self.assertEqual(self.wrapper.chosen_replay_problem(self.chosen, sha(b"battle")), "")
        self.assertIn("Unexpected file", self.wrapper.chosen_replay_problem(self.chosen, sha(b"other")))
        outside = self.root / "battle.wotreplay"
        outside.write_bytes(b"battle")
        self.assertIn("must be in", self.wrapper.chosen_replay_problem(outside, sha(b"battle")))
        os.link(self.chosen, self.root / "link.wotreplay")
        self.assertIn("Unexpected file", self.wrapper.chosen_replay_problem(self.chosen, sha(b"battle")))
        with self.assertRaisesRegex(ValueError, "Expected the replay path"):
            self.wrapper.main([str(self.chosen), sha(b"battle")])


class ModStagingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.client, self.live = self.root / "client", self.root / "live"
        (self.client / "mods/2.4.2.1").mkdir(parents=True)
        (self.live / "mods/2.4.2.1").mkdir(parents=True)
        (self.live / "res_mods/2.4.2.1/scripts").mkdir(parents=True)
        (self.live / "mods/2.4.2.1/a.wotmod").write_bytes(b"a" * 10)
        (self.live / "res_mods/2.4.2.1/scripts/b.pyc").write_bytes(b"b")

    def test_stage_copies_both_folders_and_unstage_removes_only_those_copies(self):
        self.assertEqual(fsr_mods.stage(self.client, self.live, "2.4.2.1"), (2, 11))
        self.assertEqual((self.client / "res_mods/2.4.2.1/scripts/b.pyc").read_bytes(), b"b")
        self.assertEqual(fsr_mods.foreign_files(self.client), [])
        (self.client / "mods/2.4.2.1/someone_elses.wotmod").write_bytes(b"x")
        self.assertEqual(fsr_mods.foreign_files(self.client), ["mods/2.4.2.1/someone_elses.wotmod"])
        self.assertEqual(fsr_mods.unstage(self.client), 2)
        self.assertTrue((self.client / "mods/2.4.2.1/someone_elses.wotmod").is_file())
        self.assertFalse((self.client / "res_mods/2.4.2.1/scripts").exists())
        self.assertEqual(fsr_mods.unstage(self.client), 0)

    def test_a_file_already_in_the_copy_is_never_overwritten(self):
        (self.client / "mods/2.4.2.1/a.wotmod").write_bytes(b"mine")
        with self.assertRaisesRegex(ValueError, "already has mods/2.4.2.1/a.wotmod"):
            fsr_mods.stage(self.client, self.live, "2.4.2.1")
        self.assertEqual((self.client / "mods/2.4.2.1/a.wotmod").read_bytes(), b"mine")

    def test_a_changed_copy_or_an_unsafe_manifest_entry_is_left_alone(self):
        fsr_mods.stage(self.client, self.live, "2.4.2.1")
        (self.client / "mods/2.4.2.1/a.wotmod").write_bytes(b"edited")
        outside = self.root / "keep.txt"
        outside.write_bytes(b"k")
        manifest = json.loads((self.client / fsr_mods.MANIFEST).read_text(encoding="utf-8"))
        manifest["mods/../../keep.txt"] = 1
        (self.client / fsr_mods.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
        self.assertEqual(fsr_mods.unstage(self.client), 1)
        self.assertEqual((self.client / "mods/2.4.2.1/a.wotmod").read_bytes(), b"edited")
        self.assertTrue(outside.is_file())

    def test_a_game_without_mods_loads_nothing(self):
        self.assertEqual(fsr_mods.stage(self.client, self.root / "empty", "2.4.2.1"), (0, 0))
        self.assertEqual(fsr_mods.describe(0, 0), "no mod files")
        self.assertEqual(fsr_mods.describe(2, 1024 ** 3), "2 mod files (1.0 GB)")


class RtssWatchTests(unittest.TestCase):
    EXE = r"D:\FSR41-Replay-C1\win64\WorldOfTanks.exe"

    def watch(self, *samples):
        watch = rtss_watch.Watch(Path(self.EXE))
        for sample in samples:
            with mock.patch.object(rtss_watch, "entries", return_value=sample):
                watch.sample()
        return watch.summary()

    def test_each_outcome_is_named(self):
        self.assertIn("wasn't running", self.watch(None, None))
        self.assertIn("never hooked the game", self.watch([(1, r"C:\other\WorldOfTanks.exe", 7, 160.0)]))
        self.assertIn("counted no frames", self.watch([(1, self.EXE.lower(), 0, 0.0)]))
        drawn = self.watch(*[[(1, self.EXE, 7, fps)] for fps in (150.0, 164.0, 165.0)])
        self.assertIn("RTSS drew its overlay into the game (D3D11)", drawn)
        self.assertIn("median 164, lowest 150, over 3 samples", drawn)
        long_run = self.watch(*[[(1, self.EXE, 7, fps)] for fps in (1.0, *[165.0] * 80, 140.0)])
        self.assertIn("median 165, 5% low 165, over 82 samples", long_run)

    def test_a_short_run_still_checks_once_whether_rtss_is_there(self):
        watch = rtss_watch.Watch(Path(self.EXE), period=60)
        with mock.patch.object(rtss_watch, "entries", return_value=[]):
            watch.start()
            self.assertIn("never hooked", watch.stop())

    def test_the_real_shared_memory_reader_never_fails(self):
        listed = rtss_watch.entries()
        self.assertTrue(listed is None or all(len(item) == 4 for item in listed))


class SeparationTests(unittest.TestCase):
    def test_normal_play_apply_and_replays_never_reference_the_fsr_path(self):
        for relative in ("unified/unified_core.py", "unified/replay_lab/store.py", "unified/replay_lab/package.py",
                         "unified/web/capture_session.py", "unified/web/shadows_api.py", "unified/web/jobs.py"):
            with self.subTest(relative):
                self.assertNotIn("fsr", (ROOT / relative).read_text(encoding="utf-8").casefold())


class FsrRouteTests(FakeLab):
    def setUp(self):
        super().setUp()
        from unified import web_gui  # noqa: PLC0415

        self.web_gui = web_gui
        (self.live / "version.xml").write_text("<version.xml><version> v.2.4.2.1 #1011 </version></version.xml>",
                                               encoding="utf-8")
        cfg = self.root / "config.json"
        cfg.write_text(json.dumps({"game_dir": str(self.live), "paths": {
            "custom_folders": True, "out_dir": str(self.root / "MOD"), "cache_dir": str(self.root / "cache"),
            "ov_cache_dir": str(self.root / "ov")}}), encoding="utf-8")
        self.enterContext(mock.patch.dict(os.environ, {"WOT_GIM_REPLAY_LAB_DIR": str(self.root / "lab_state")}))
        self.server, self.port = web_gui.start_server(port=0, config_path=str(cfg))
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close(), thread.join(timeout=3)))
        self.token = self.request("GET", "/api/session")[1]["token"]

    def request(self, method, path, body=None):
        headers = {"Content-Type": "application/json"}
        if method != "GET":
            headers["X-Session-Token"] = self.token
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=10)) as conn:
            conn.request(method, path, body=None if body is None else json.dumps(body).encode(), headers=headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read().decode("utf-8"))

    def wait_idle(self):
        manager = self.server.RequestHandlerClass.job_manager
        for _ in range(200):
            if not manager._running:
                return
            threading.Event().wait(0.02)
        self.fail("job did not finish")

    def test_status_is_listed_with_the_replays(self):
        status, body = self.request("GET", "/api/replay-lab?limit=1")
        self.assertEqual(status, 200)
        self.assertTrue(body["fsr_replay"]["available"])

    def test_start_runs_the_job_for_the_chosen_replay(self):
        runner = mock.Mock(return_value={"ok": True})
        with mock.patch.object(self.web_gui, "run_fsr_replay", runner, create=True):
            status, body = self.request("POST", "/api/replay-lab/fsr", {"replay_path": str(self.replay)})
            self.assertEqual((status, body["started"]), (202, "fsr_replay"))
            self.wait_idle()
        runner.assert_called_once_with(str(self.live), str(self.replay), True, "")
        runner.reset_mock()
        with mock.patch.object(self.web_gui, "run_fsr_replay", runner, create=True):
            body = {"replay_path": str(self.replay), "mods": False}
            self.assertEqual(self.request("POST", "/api/replay-lab/fsr", body)[0], 202)
            self.wait_idle()
            self.assertEqual(self.request("POST", "/api/replay-lab/fsr", {**body, "mods": "no"})[0], 400)
        runner.assert_called_once_with(str(self.live), str(self.replay), False, "")

    def test_f10_frames_go_to_the_app_frames_folder(self):
        runner = mock.Mock(return_value={"ok": True})
        from unified.web.capture_api import capture_folder  # noqa: PLC0415

        folder = str(capture_folder(json.loads((self.root / "config.json").read_text(encoding="utf-8"))))
        with mock.patch.object(self.web_gui, "run_fsr_replay", runner, create=True):
            body = {"replay_path": str(self.replay), "capture": True}
            self.assertEqual(self.request("POST", "/api/replay-lab/fsr", body)[0], 202)
            self.wait_idle()
            self.assertEqual(self.request("POST", "/api/replay-lab/fsr", {**body, "capture": "yes"})[0], 400)
            (self.lab / "gate-c/amd-capture-build/d3d11.dll").write_bytes(b"other")
            fsr_replay._digest.cache_clear()
            status, answer = self.request("POST", "/api/replay-lab/fsr", body)
            self.assertEqual(status, 400)
            self.assertIn("amd-capture-build", answer["error"])
        runner.assert_called_once_with(str(self.live), str(self.replay), True, folder)

    def test_unusable_replays_and_an_unavailable_lab_are_refused_before_any_job(self):
        runner = mock.Mock()
        self.replay.write_bytes(wotreplay("1.28.1.0"))
        with mock.patch.object(self.web_gui, "run_fsr_replay", runner, create=True):
            status, body = self.request("POST", "/api/replay-lab/fsr", {"replay_path": str(self.replay)})
            self.assertEqual(status, 400)
            self.assertIn("recorded in 1.28.1", body["error"])
            status, body = self.request("POST", "/api/replay-lab/fsr", {})
            self.assertEqual(status, 400)
            with mock.patch.object(fsr_replay, "LAB", self.root / "absent"):
                status, body = self.request("POST", "/api/replay-lab/fsr", {"replay_path": str(self.cliff)})
            self.assertEqual(status, 400)
            self.assertIn("aren't on this PC", body["error"])
        runner.assert_not_called()

    def test_normal_replay_launch_never_runs_fsr(self):
        runner = mock.Mock()
        with mock.patch.object(self.web_gui, "run_fsr_replay", runner, create=True), \
                mock.patch.object(self.web_gui, "is_wot_running", return_value=False), \
                mock.patch.object(self.web_gui, "launch_replay", return_value={"pid": 1, "replay_path": str(self.replay)}):
            status, _ = self.request("POST", "/api/replay-lab/launch", {"replay_path": str(self.replay)})
        self.assertEqual(status, 200)
        runner.assert_not_called()


if __name__ == "__main__":
    unittest.main()
