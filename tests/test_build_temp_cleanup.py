import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "unified"))
sys.path.insert(0, str(ROOT / "textures" / "scripts"))
from web_gui import JobManager
from wot_lock import remove_stale_build_temp_files

OURS = (".tank-ab12.wotmod.tmp", ".unified-core-x9.tmp", ".camera-studio-q.tmp")
KEEP = ("zzz_wotgim_core.wotmod", ".tank-ab12.wotmod", ".tank-ab12.tmp", "tank-ab12.wotmod.tmp",
        ".unified-core-x9.wotmod", ".other.tmp", "notes.txt")


class BuildTempCleanupTests(unittest.TestCase):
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
            manager = JobManager(max_parallel=1)
            started = manager.start("build", lambda *_: seen.append(sorted(os.listdir(out))),
                                    lock_key=game, lock_out_dir=out)
            self.assertTrue(started)
            deadline = time.monotonic() + 5
            while manager.is_running() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(seen, [sorted(KEEP)])


if __name__ == "__main__":
    unittest.main()
