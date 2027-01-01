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
import zipfile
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
    for rel, members in quick_check._SLIM_PACKAGES.items():
        with zipfile.ZipFile(base / rel, "w") as package:
            for member in (*members, "content/unread.dds"):
                package.writestr(member, member.encode())
    return {
        "CLIENT_VERSION": version,
        "CLIENT_BUILD": build,
        "MOD_DIRECTORY": "2.4.2.2",
        "STOCK_EXE_SHA256": hashlib.sha256(exe_bytes).hexdigest(),
        "STOCK_ENGINE_SHA256": hashlib.sha256(eng_bytes).hexdigest(),
        "STOCK_STREAMING_SHA256": hashlib.sha256(strm_bytes).hexdigest(),
    }


class QuickCheckIsolationTests(unittest.TestCase):
    def test_budget_and_report_agree_with_exit_status(self):
        for fast, limit in ((True, 10), (False, 45)):
            for elapsed, whole in ((limit, True), (limit + 0.001, True), (limit + 0.001, False)):
                with self.subTest(fast=fast, elapsed=elapsed, whole=whole), tempfile.TemporaryDirectory() as temp:
                    report = Path(temp) / "report.json"
                    args = ["quick_check", "--scratch-root", temp, "--fixture-dir", temp,
                            "--game-dir", str(Path(temp) / "game"), "--data-dir", str(Path(temp) / "data"),
                            "--json-report", str(report)] + (["--fast"] if fast else [])
                    with (
                        mock.patch.object(sys, "argv", args),
                        mock.patch.object(sys, "stdout"),
                        mock.patch.object(os, "environ", os.environ.copy()),
                        mock.patch.object(quick_check, "time") as clock,
                        mock.patch.object(quick_check, "_validate_game_dir", return_value=[]),
                        mock.patch.object(quick_check, "doc_budgets", return_value=True),
                        mock.patch.object(quick_check, "on_every_core", return_value=whole),
                        mock.patch.object(quick_check, "sources", return_value=True),
                        mock.patch.object(quick_check, "run", return_value=True),
                        mock.patch.object(quick_check, "run_python_tests", return_value=True),
                    ):
                        clock.monotonic.side_effect = [0, elapsed]
                        clock.time.return_value = 1
                        status = quick_check.main()
                    result = json.loads(report.read_text(encoding="utf-8"))
                    self.assertEqual(status, int(elapsed > limit and whole))  # part of the CPU: time reported only
                    self.assertEqual(result["passed"], status == 0)
                    self.assertTrue(result["independent_passed"])
                    self.assertEqual(result["budget_exceeded"], elapsed > limit)
                    self.assertEqual(result["budget_sec"], limit)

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

            # Big packages are staged with only the members the build reads, and restaged when that list changes
            rel, members = next(iter(quick_check._SLIM_PACKAGES.items()))
            with zipfile.ZipFile(store_dir / rel) as package:
                self.assertEqual({n: package.read(n) for n in package.namelist()}, {m: m.encode() for m in members})
            with mock.patch.dict(quick_check._SLIM_PACKAGES, {rel: (*members, "content/unread.dds")}):
                self.assertFalse(quick_check._fixture_store_valid(store_dir, manifest))

            # A replaced store is deleted although its files are read-only, and so is one that an earlier run left behind
            left = fixture_root / ".old-999999-1"
            shutil.copytree(store_dir, left)
            (store_dir / "fixture_ready.json").unlink()
            with mock.patch.object(quick_check, "_pid_alive", return_value=False):
                self.assertEqual(quick_check._stage_fixture_store(fixture_root, manifest, valid_src, "r4")[1], [])
            self.assertEqual([p.name for p in fixture_root.iterdir()], [store_dir.name])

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

    def test_run_propagates_env(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            env = {**os.environ, "WOT_GIM_PYTHON": "custom-python-token"}
            ok = quick_check.run(
                "env check",
                sys.executable,
                "-c",
                "import os, sys; sys.exit(0 if os.environ.get('WOT_GIM_PYTHON') == 'custom-python-token' else 1)",
                env=env,
            )
            self.assertTrue(ok)

    def test_order_python_tests_puts_slow_suites_first(self):
        files = [Path("tests/test_alpha.py"), Path("tests/test_unified.py"), Path("tests/test_particle_kernel.py")]
        ordered = [p.name for p in quick_check._order_python_tests(files)]
        self.assertEqual(ordered, ["test_unified.py", "test_particle_kernel.py", "test_alpha.py"])

    def test_extract_dry_run_timeout_and_cleanup(self):
        import importlib.util

        extract = REPO_ROOT / "scripts/dev/gpu_bench/extract.py"
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            fake_rd = t / "qrenderdoc.exe"
            fake_cap = t / "cap.rdc"
            out_dir = t / "out"
            fake_rd.write_bytes(b"RD")
            fake_cap.write_bytes(b"CAP")
            ok = subprocess.run(
                [sys.executable, str(extract), str(fake_cap), str(out_dir), "--cost", "--renderdoc", str(fake_rd), "--dry-run"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(ok.returncode, 0, ok.stderr)
            payload = json.loads(ok.stdout)
            self.assertTrue(payload["dry_run"])
            self.assertFalse(out_dir.exists())

            for bad_timeout in ("0", "-5", "nan", "inf"):
                bad = subprocess.run(
                    [
                        sys.executable,
                        str(extract),
                        str(fake_cap),
                        str(out_dir),
                        "--cost",
                        "--renderdoc",
                        str(fake_rd),
                        "--timeout",
                        bad_timeout,
                    ],
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(bad.returncode, 0, bad_timeout)
                self.assertFalse(out_dir.exists())

            spec = importlib.util.spec_from_file_location("gpu_bench_extract_test", extract)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)

            # Pre-launch failure removes empty output dir.
            pre_out = t / "pre_out"
            with (
                mock.patch.object(sys, "argv", [str(extract), str(fake_cap), str(pre_out), "--cost", "--renderdoc", str(fake_rd)]),
                mock.patch.object(mod.hashlib, "file_digest", side_effect=OSError("disk read failed")),
            ):
                with self.assertRaises(OSError):
                    mod.launch()
            self.assertFalse(pre_out.exists())

            # TimeoutExpired produces clear message and keeps capture.json for diagnostics.
            to_out = t / "to_out"
            with (
                mock.patch.object(
                    sys,
                    "argv",
                    [str(extract), str(fake_cap), str(to_out), "--cost", "--renderdoc", str(fake_rd), "--timeout", "12"],
                ),
                mock.patch.object(
                    subprocess,
                    "run",
                    side_effect=subprocess.TimeoutExpired(cmd=[str(fake_rd)], timeout=12),
                ),
            ):
                with self.assertRaises(SystemExit) as cm:
                    mod.launch()
            self.assertIn("timed out after 12s", str(cm.exception))
            self.assertIn("cap.rdc", str(cm.exception))
            self.assertTrue((to_out / "capture.json").is_file())

    def test_make_soft_scenery_shadows_reuses_and_invalidates_cache(self):
        import zipfile
        from shadows import build as sbuild

        spec_a, spec_b = sbuild.SCENERY_SHADOW_SPECS
        fake_fxo_a = b"STOCK-A"
        fake_fxo_b = b"STOCK-B"
        fake_specs = (
            sbuild.EffectSpec(
                path=spec_a.path, sha256=hashlib.sha256(fake_fxo_a).hexdigest(),
                stage_count=spec_a.stage_count, patched_indices=spec_a.patched_indices,
                probe_indices=spec_a.probe_indices, patch_fn=spec_a.patch_fn,
                probe_fn=spec_a.probe_fn, shader_model_5=spec_a.shader_model_5,
            ),
            sbuild.EffectSpec(
                path=spec_b.path, sha256=hashlib.sha256(fake_fxo_b).hexdigest(),
                stage_count=spec_b.stage_count, patched_indices=spec_b.patched_indices,
                probe_indices=spec_b.probe_indices, patch_fn=spec_b.patch_fn,
                probe_fn=spec_b.probe_fn, shader_model_5=spec_b.shader_model_5,
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            pkg = t / "res" / "packages" / "shaders.pkg"
            pkg.parent.mkdir(parents=True)
            with zipfile.ZipFile(pkg, "w") as zf:
                zf.writestr(spec_a.path, fake_fxo_a)
                zf.writestr(spec_b.path, fake_fxo_b)
            built_bytes = {f"res/{spec_a.path}": b"BUILT-A", f"res/{spec_b.path}": b"BUILT-B"}
            with (
                mock.patch.object(sbuild, "PROJECT_DIR", t),
                mock.patch.object(sbuild, "SCENERY_SHADOW_SPECS", fake_specs),
                mock.patch.object(sbuild, "check_client"),
                mock.patch.object(sbuild, "_check_recipe"),
                mock.patch.object(sbuild, "SHADOW_PACKAGE_RECIPE", b"recipe-v1"),
                mock.patch.object(sbuild, "_build_spec_members", return_value=built_bytes) as builder,
            ):
                first = sbuild.make_soft_scenery_shadows(t)
                second = sbuild.make_soft_scenery_shadows(t)
                self.assertEqual(first, built_bytes)
                self.assertEqual(second, built_bytes)
                self.assertEqual(builder.call_count, 1)

                # reuse_verified=False always rebuilds
                sbuild.make_soft_scenery_shadows(t, reuse_verified=False)
                self.assertEqual(builder.call_count, 2)

                # Changed recipe invalidates the cache
                with mock.patch.object(sbuild, "SHADOW_PACKAGE_RECIPE", b"recipe-v2"):
                    sbuild.make_soft_scenery_shadows(t)
                self.assertEqual(builder.call_count, 3)


if __name__ == "__main__":
    unittest.main()
