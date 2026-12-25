import argparse
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
from textures.scripts import wot_discovery
from textures.scripts.wot_lock import BusyError, mutation_lock, remove_stale_build_temp_files
from unified import unified_core as core, worker

OURS = (".tank-ab12.wotmod.tmp", ".unified-core-x9.tmp", ".camera-studio-q.tmp")
KEEP = ("zzz_wotgim_core.wotmod", ".tank-ab12.wotmod", ".tank-ab12.tmp", "tank-ab12.wotmod.tmp",
        ".unified-core-x9.wotmod", ".other.tmp", "notes.txt")


class BuildTempCleanupTests(unittest.TestCase):
    def test_build_respects_shared_cache_before_sweeping_or_starting_jobs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "out"
            out.mkdir()
            self._make(out)
            paths = {"out_dir": str(out), "cache_dir": str(root / "cache"),
                     "attachment_cache_dir": str(root / "cache" / "attachments")}
            cfg = {"game_dir": str(root / "game")}
            with mock.patch.object(core, "ensure_unified_config", return_value=cfg), \
                    mock.patch.object(core.ClientDeploymentTarget, "capture", return_value=mock.Mock(mods_dir=None)), \
                    mock.patch.object(worker, "_build_runtime", return_value={"build_attachments": None}), \
                    mock.patch.object(worker, "_runtime_paths", return_value=paths), \
                    mock.patch.object(worker, "_run_subjobs") as run:
                for target, key in (("tank", "cache_dir"), ("attachments", "attachment_cache_dir")):
                    args = argparse.Namespace(target=target, config="unused", mark=False)
                    with self.subTest(target=target), mutation_lock(str(root / "other"), paths[key]):
                        with self.assertRaises(BusyError):
                            worker._run_build(args, mock.Mock(), threading.Event())
                        run.assert_not_called()
                        self.assertTrue((out / OURS[0]).exists())

    def _make(self, out):
        for name in OURS + KEEP:
            Path(out, name).write_bytes(b"x")

    def test_removes_only_our_temp_files(self):
        with tempfile.TemporaryDirectory() as out:
            self._make(out)
            folder = Path(out, ".tank-dir.wotmod.tmp")
            folder.mkdir()
            Path(folder, "inner.tmp").write_bytes(b"x")
            removed = remove_stale_build_temp_files(out)
            self.assertEqual(sorted(os.path.basename(p) for p in removed), sorted(OURS))
            self.assertEqual(sorted(os.listdir(out)), sorted(KEEP + (folder.name,)))
            self.assertTrue(Path(folder, "inner.tmp").is_file())

    def test_undeletable_file_and_missing_folder_are_ignored(self):
        with tempfile.TemporaryDirectory() as out:
            self._make(out)
            locked = Path(out, OURS[0])
            with open(locked, "rb"):  # Windows refuses to delete an open file
                removed = remove_stale_build_temp_files(out)
            self.assertNotIn(str(locked), removed)
            self.assertEqual(remove_stale_build_temp_files(os.path.join(out, "missing")), [])

    def test_build_job_cleans_the_output_folder_once_it_holds_the_lock(self):
        with tempfile.TemporaryDirectory() as out, tempfile.TemporaryDirectory() as game:
            self._make(out)
            seen = []

            def subjobs(*_args):
                with self.assertRaises(BusyError), mutation_lock(game, out):
                    pass
                seen.extend(sorted(os.listdir(out)))
                return {"cancelled": False, "errors": [], "data_cache_refreshed": False}

            with mock.patch.object(core, "ensure_unified_config", return_value={"game_dir": game}), \
                 mock.patch.object(core.ClientDeploymentTarget, "capture", return_value=mock.Mock(mods_dir=None)), \
                 mock.patch.object(wot_discovery, "selected_camo_paths", return_value=[]), \
                 mock.patch.object(worker, "_build_runtime", return_value={"build_replay_studio": None}), \
                 mock.patch.object(worker, "_runtime_paths", return_value={"out_dir": out}), \
                 mock.patch.object(worker, "_run_subjobs", side_effect=subjobs):
                args = argparse.Namespace(target="replay_studio", config="unused", mark=False)
                self.assertEqual(worker._run_build(args, mock.Mock(), threading.Event()), 0)
            self.assertEqual(seen, sorted(KEEP))


if __name__ == "__main__":
    unittest.main()
