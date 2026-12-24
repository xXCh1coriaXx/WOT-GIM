"""Tests for scripts/dev/quick_check.py isolation, path safety, and fixture validation."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.dev import quick_check

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_fake_game(base: Path, version: str, build: str, exe_bytes: bytes = b"EXE", eng_bytes: bytes = b"ENG", strm_bytes: bytes = b"STRM") -> dict:
    base.mkdir(parents=True, exist_ok=True)
    (base / "win64").mkdir(parents=True, exist_ok=True)
    (base / "res" / "packages").mkdir(parents=True, exist_ok=True)
    (base / "version.xml").write_text(
        f"<version.xml><version>{version}</version><meta><client>{build}</client><realm>EU</realm></meta></version.xml>",
        encoding="utf-8",
    )
    (base / "win64" / "WorldOfTanks.exe").write_bytes(exe_bytes)
    (base / "res" / "engine_config.xml").write_bytes(eng_bytes)
    (base / "res" / "streaming_config.xml").write_bytes(strm_bytes)
    for pkg in ("shaders.pkg", "misc.pkg", "scripts.pkg"):
        (base / "res" / "packages" / pkg).write_bytes(b"PKG")
    return {
        "CLIENT_VERSION": version,
        "CLIENT_BUILD": build,
        "MOD_DIRECTORY": "2.4.2.2",
        "STOCK_EXE_SHA256": hashlib.sha256(exe_bytes).hexdigest(),
        "STOCK_ENGINE_SHA256": hashlib.sha256(eng_bytes).hexdigest(),
        "STOCK_STREAMING_SHA256": hashlib.sha256(strm_bytes).hexdigest(),
    }


class QuickCheckIsolationTests(unittest.TestCase):
    def test_rejects_traversal_and_windows_junction_with_zero_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "scratch"
            outside = Path(tmp) / "outside"
            root.mkdir()
            outside.mkdir()

            with self.assertRaises(ValueError):
                quick_check.validate_within_root(root, root / ".." / "outside" / "game", "game_dir")

            junction = root / "junc_escape"
            if os.name == "nt":
                subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(outside)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                with self.assertRaises(ValueError):
                    quick_check.validate_within_root(root, junction / "game", "game_dir")

            proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts/dev/quick_check.py"),
                    "--fast",
                    "--scratch-root",
                    str(root),
                    "--game-dir",
                    str(outside / "escaped_game"),
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse((outside / "escaped_game").exists())

    def test_outdated_fixture_refreshes_from_valid_source_or_blocks_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            fixture_root = t / "fixtures"
            fixture_root.mkdir()
            valid_src = t / "valid_src"
            stale_src = t / "stale_src"
            manifest = _make_fake_game(valid_src, "v.2.4.2.2 #1018", "2683203")
            _make_fake_game(stale_src, "v.2.4.2.1 #1011", "2672068")

            # Stale source cannot stage
            store_dir, issues = quick_check._stage_fixture_store(fixture_root, manifest, stale_src, "r1")
            self.assertTrue(any("version_mismatch" in i for i in issues), issues)
            self.assertFalse((store_dir / "fixture_ready.json").exists())

            # No matching source reports missing input
            _, no_src_issues = quick_check._stage_fixture_store(fixture_root, manifest, None, "r2")
            self.assertIn("fixture_source:no_matching_local_source", no_src_issues)

            # Valid source stages immutable read-only store
            store_dir, ok_issues = quick_check._stage_fixture_store(fixture_root, manifest, valid_src, "r3")
            self.assertEqual(ok_issues, [])
            self.assertTrue((store_dir / "fixture_ready.json").is_file())
            self.assertTrue(quick_check._fixture_store_valid(store_dir, manifest))

    def test_insufficient_disk_space_aborts_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            fixture_root = t / "fixtures"
            fixture_root.mkdir()
            valid_src = t / "valid_src"
            manifest = _make_fake_game(valid_src, "v.2.4.2.2 #1018", "2683203")

            fake_usage = shutil._ntuple_diskusage(1024, 1024, 1024)
            with mock.patch.object(quick_check.shutil, "disk_usage", return_value=fake_usage):
                store_dir, issues = quick_check._stage_fixture_store(fixture_root, manifest, valid_src, "lowdisk")
            self.assertTrue(any("insufficient_disk_space" in i for i in issues), issues)
            self.assertFalse(store_dir.exists())

    def test_interrupted_refresh_and_stale_lock_recover_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            fixture_root = t / "fixtures"
            fixture_root.mkdir()
            valid_src = t / "valid_src"
            manifest = _make_fake_game(valid_src, "v.2.4.2.2 #1018", "2683203")

            # Simulate dead worker leaving .staging-<dead_pid> and stale .fixture.lock
            dead_staging = fixture_root / ".staging-999999-old"
            dead_staging.mkdir()
            (dead_staging / "partial.tmp").write_text("corrupt", encoding="utf-8")
            (fixture_root / ".fixture.lock").write_text(json.dumps({"pid": 999999, "run_id": "dead"}), encoding="utf-8")

            with mock.patch.object(quick_check, "_pid_alive", return_value=False):
                store_dir, issues = quick_check._stage_fixture_store(fixture_root, manifest, valid_src, "recover")
            self.assertEqual(issues, [])
            self.assertFalse(dead_staging.exists())
            self.assertFalse((fixture_root / ".fixture.lock").exists())
            self.assertTrue(quick_check._fixture_store_valid(store_dir, manifest))

    def test_missing_converter_reported_in_json_report_while_fast_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            scratch = t / "scratch"
            scratch.mkdir()
            report = scratch / "report.json"
            env = dict(os.environ)
            for k in ("WOT_GAME_DIR", "WOT_GIM_DATA_DIR", "WOT_SCRATCH_ROOT"):
                env.pop(k, None)
            env["WOT_TEXCONV_PATH"] = str(t / "missing_texconv.exe")
            proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts/dev/quick_check.py"),
                    "--fast",
                    "--scratch-root",
                    str(scratch),
                    "--run-id",
                    "conv-check",
                    "--json-report",
                    str(report),
                ],
                cwd=REPO_ROOT,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            data = json.loads(report.read_text(encoding="utf-8"))
            self.assertTrue(data["independent_passed"])
            self.assertTrue(any(m.startswith("converter:") for m in data["missing_inputs"]), data)

    def test_ruff_runs_as_ci_does_and_is_skipped_only_when_not_importable(self):
        with mock.patch.object(quick_check.shutil, "which", return_value=None):  # not on PATH
            self.assertEqual(quick_check.ruff_command(), [sys.executable, "-m", "ruff", "check", "."])
        with mock.patch.object(quick_check.importlib.util, "find_spec", return_value=None):
            self.assertIsNone(quick_check.ruff_command())


if __name__ == "__main__":
    unittest.main()
