"""Tests for the explicit Windows installer distribution manifest (installer/dist_manifest.json)."""
from __future__ import annotations

import os
import shutil
import io
import re
import subprocess
from unittest import mock
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALLER_DIR = REPO_ROOT / "installer"
if str(INSTALLER_DIR) not in sys.path:
    sys.path.insert(0, str(INSTALLER_DIR))

import build_installer  # noqa: E402
from shadows.proxy.build_proxy import proxy_source_id  # noqa: E402


class PackagingManifestTests(unittest.TestCase):
    def test_competing_build_cannot_replace_stage_during_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp).resolve() / "stage"
            args = ["--stage-only"]
            def build(candidate, *_):
                (candidate / "app").write_text("first" if not stage.exists() else "second")
            def during_manifest(*_):
                with self.assertRaisesRegex(RuntimeError, "busy|using|running"):
                    build_installer.main(args)
                self.assertEqual((stage / "app").read_text(), "first")
                return {"file_count": 1, "total_bytes": 5}
            with mock.patch.object(build_installer, "STAGE", stage), \
                    mock.patch.object(build_installer, "build_stage", side_effect=build), \
                    mock.patch.object(build_installer, "write_stage_manifest", side_effect=during_manifest):
                build_installer.main(args + ["--manifest-out", str(Path(tmp, "manifest.json"))])
                build_installer.main(args)
                self.assertEqual((stage / "app").read_text(), "second")

    def test_default_stage_publication_restores_on_rename_failure_then_retries(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp).resolve() / "stage"
            stage.mkdir()
            app = stage / "wot-gim.exe"
            app.write_bytes(b"old")
            rename = Path.rename

            def publish(source, target):
                if target == stage and source.name == "stage":
                    raise PermissionError("locked")
                return rename(source, target)

            def build(candidate, *_):
                (candidate / app.name).write_bytes(b"new")

            with mock.patch.object(build_installer, "STAGE", stage), \
                    mock.patch.object(build_installer, "build_stage", side_effect=build):
                with mock.patch.object(Path, "rename", publish), self.assertRaises(PermissionError):
                    build_installer.main(["--stage-only"])
                self.assertEqual(app.read_bytes(), b"old")
                build_installer.main(["--stage-only"])
                self.assertEqual(app.read_bytes(), b"new")
                self.assertEqual(list(stage.parent.iterdir()), [stage])

    def test_failed_rebuild_keeps_previous_default_stage(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp).resolve() / "stage"
            stage.mkdir()
            keep = stage / "wot-gim.exe"
            keep.write_bytes(b"previous")
            with mock.patch.object(build_installer, "STAGE", stage), \
                    mock.patch.object(build_installer, "stage_python", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    build_installer.main(["--stage-only"])
            self.assertEqual(keep.read_bytes(), b"previous")
            self.assertEqual(list(stage.parent.iterdir()), [stage])

    def test_custom_stage_never_erases_unrelated_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            keep = Path(tmp, "keep.txt")
            keep.write_bytes(b"important")
            with mock.patch.object(build_installer, "stage_python", side_effect=SystemExit(1)) as stage:
                with self.assertRaises(SystemExit):
                    build_installer.main(["--stage-only", "--stage-dir", tmp])
                self.assertEqual(keep.read_bytes(), b"important")
                stage.assert_not_called()

    def test_interrupted_download_leaves_no_partial_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp, "runtime.zip")
            dest.write_bytes(b"previous")
            with mock.patch.object(build_installer.urllib.request, "urlopen", return_value=io.BytesIO(b"x")), \
                    mock.patch.object(shutil, "copyfileobj", side_effect=OSError("interrupted")):
                with self.assertRaises(OSError):
                    build_installer.download("https://example.invalid/runtime", dest)
            self.assertEqual(dest.read_bytes(), b"previous")
            self.assertEqual(list(Path(tmp).iterdir()), [dest])

    def test_invalid_download_is_not_published(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build_installer, "CACHE", Path(tmp)), \
                mock.patch.object(build_installer.urllib.request, "urlopen", return_value=io.BytesIO(b"bad")):
            with self.assertRaises(SystemExit):
                build_installer.cached_download("https://example.invalid/runtime", "runtime.zip", "0" * 64)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_explicit_manifest_loads_and_selects_existing_files(self):
        manifest = build_installer.load_dist_manifest(REPO_ROOT)
        files = build_installer.select_dist_files(REPO_ROOT, manifest)
        self.assertGreater(len(files), 150)
        for rel in files:
            self.assertTrue((REPO_ROOT / rel).is_file(), f"Missing selected file: {rel}")

    def test_required_runtime_restore_ui_and_inspector_files_selected(self):
        files = set(build_installer.app_files(REPO_ROOT))
        required = {
            "VERSION",
            "LICENSE",
            "THIRD_PARTY_NOTICES.md",
            "client_manifest.json",
            "requirements-directml.txt",
            "schema/graphics_settings.json",
            "schema/config_and_textures.json",
            "unified/unified_core.py",
            "unified/worker.py",
            "unified/diagnostics.py",
            "unified/uninstall_restore.py",
            "unified/running_instances.py",
            "unified/setup_assistant.py",
            "unified/verify_unified.py",
            "unified/gui_static/index.html",
            "unified/gui_static/favicon.ico",
            "unified/gui_static/comparison.js",
            "frame_inspector/frame.py",
            "shadows/proxy/build_proxy.py",
            "shadows/proxy/eu_shadow_proxy.ini",
            "shadows/cpu_opt/build_cpu_opt.py",
            "shadows/cpu_opt/wot_cpu_opt.ini",
        }
        missing = sorted(required - files)
        self.assertEqual(missing, [], f"Required distributable files omitted: {missing}")

    def test_lite_leaves_out_exactly_the_listed_files(self):
        full = build_installer.load_dist_manifest(REPO_ROOT)
        self.assertEqual(build_installer.load_dist_manifest(REPO_ROOT, "full"), full)
        lite = build_installer.load_dist_manifest(REPO_ROOT, "lite")
        drop = set(full["editions"]["lite"]["exclude"])
        full_files = set(build_installer.select_dist_files(REPO_ROOT, full))
        shipped = full_files | set(full["tools"]) | {f"tools/licenses/{name}" for name in full["licenses"]}
        self.assertEqual(sorted(drop - shipped), [], "Lite leaves out files the full installer doesn't have")
        self.assertEqual(set(build_installer.select_dist_files(REPO_ROOT, lite)), full_files - drop)
        self.assertEqual(lite["tools"], [])
        self.assertEqual(lite["licenses"], {})
        self.assertFalse(drop & set(lite["required_stage_files"]))

    def test_lite_files_are_not_imported_at_module_level_by_shipped_code(self):
        full = build_installer.load_dist_manifest(REPO_ROOT)
        drop = full["editions"]["lite"]["exclude"]
        modules = [Path(rel).stem for rel in drop if rel.endswith(".py")]
        pattern = re.compile(rf"^(?:from|import) .*\b(?:{'|'.join(modules)})\b", re.M)
        for rel in build_installer.select_dist_files(REPO_ROOT, build_installer.load_dist_manifest(REPO_ROOT, "lite")):
            if rel.endswith(".py"):
                text = (REPO_ROOT / rel).read_text(encoding="utf-8")
                self.assertIsNone(pattern.search(text), rel)

    def test_each_edition_stages_its_own_marker(self):
        for edition in ("full", "lite"):
            with self.subTest(edition=edition), tempfile.TemporaryDirectory() as tmp:
                stage = Path(tmp).resolve() / "stage"
                names = ("stage_python", "stage_packages", "run", "stage_app", "stage_rust_host",
                         "verify_stage_manifest", "smoke_check")
                with mock.patch.object(build_installer, "STAGE", stage), \
                        mock.patch.multiple(build_installer, **{name: mock.DEFAULT for name in names}):
                    build_installer.main(["--stage-only", "--edition", edition])
                marker = stage / "EDITION"
                self.assertEqual(marker.read_text() if marker.exists() else "", "lite\n" if edition == "lite" else "")

    def test_editions_install_side_by_side(self):
        iss = (REPO_ROOT / "installer" / "wot-gim.iss").read_text(encoding="utf-8")
        lite, full = iss.split("#ifdef Lite", 1)[1].split("#endif", 1)[0].split("#else")
        value = {name: [re.search(rf'#define {name} "(.+)"', part)[1] for part in (lite, full)]
                 for name in ("AppName", "AppUserModelID", "AppGuid", "OtherAppGuid")}
        for pair in value.values():
            self.assertNotEqual(*pair)
        # Each one finds the other's data folder, and both start from the same default.
        self.assertEqual(value["OtherAppGuid"], value["AppGuid"][::-1])
        self.assertIn(r"{localappdata}\WOT-GIM'", iss)
        self.assertNotIn("WOT-GIM-Lite", iss)
        # Changing this one would stop an update from finding the installed app.
        self.assertIn("{6F0B8C7A-3D52-4E1B-9A47-5C2E8D1F7B93}", full)

    def test_images_named_by_the_page_are_shipped(self):
        files = set(build_installer.app_files(REPO_ROOT))
        page = (REPO_ROOT / "unified" / "gui_static" / "index.html").read_text(encoding="utf-8")
        named = {f"unified/gui_static/{name}" for name in re.findall(r'src="/static/([^"?]+)"', page)}
        self.assertEqual(sorted(named - files), [], "index.html names images the installer leaves out")

    def test_dev_repo_agent_and_engineering_files_excluded(self):
        files = set(build_installer.app_files(REPO_ROOT))
        forbidden_exact = {
            ".gitattributes",
            ".githooks/pre-push",
            ".github/workflows/check.yml",
            ".ignore",
            ".rgignore",
            "AGENTS.md",
            "CLAUDE.md",
            "GEMINI.md",
            "pyproject.toml",
            "requirements.txt",
            "launch_rust.bat",
            "launch_unified.bat",
            "frame_inspector/AGENT_GUIDE.md",
            "docs/CLIENT_UPDATE.md",
            "docs/LIVE_OAKS_PLANAR_RETROSPECTIVE.md",
            "shadows/README.md",
            "shadows/docs/FINDINGS.md",
            "shadows/proxy/test_proxy.cpp",
            "src_textures/README.md",
            "textures/README.md",
            "textures/docs/ENGINE_NOTES.md",
            "unified/docs/GUI_DESIGN.md",
            "unified/gui_static/package.json",
        }
        leaked = sorted(forbidden_exact & files)
        self.assertEqual(leaked, [], f"Forbidden files selected: {leaked}")
        for rel in files:
            self.assertFalse(rel.startswith(("scripts/dev/", "tests/", "installer/", "rust/", "docs/archive/", "docs/findings/", "docs/images/", "shadows/cpu_opt/src/", "shadows/cpu_opt/tests/")), rel)

    def test_installed_copy_loads_the_shader_and_apply_code(self):
        # The builders read their sources at import: one file the allowlist misses stops the installed app.
        with tempfile.TemporaryDirectory() as tmp:
            for rel in build_installer.app_files(REPO_ROOT):
                if rel.endswith(".webp"):
                    continue
                dst = Path(tmp) / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(REPO_ROOT / rel, dst)
            run = subprocess.run(
                [sys.executable, "-B", "-c", "import shadows.build, unified.unified_core, unified.worker"],
                cwd=tmp, env=os.environ | {"WOT_GAME_DIR": tmp}, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr[-2000:])

    def test_unknown_top_level_folders_and_secrets_cannot_slip_in(self):
        manifest = build_installer.load_dist_manifest(REPO_ROOT)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in build_installer.select_dist_files(REPO_ROOT, manifest):
                dst = root / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(REPO_ROOT / rel, dst)
            (root / "installer").mkdir(exist_ok=True)
            shutil.copy2(REPO_ROOT / "installer" / "dist_manifest.json", root / "installer" / "dist_manifest.json")
            # Simulate brand-new untracked or stray folders/files at repo root.
            for stray in (
                "research/experiment.py",
                "scratch/capture.rdc",
                "engineering/board.py",
                "mcp/wot-gim-mcp.exe",
                ".env",
                "secrets.json",
                "new_top_level_dir/leak.txt",
            ):
                p = root / stray
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("do not ship", encoding="utf-8")
            selected = set(build_installer.select_dist_files(root))
            for stray in (
                "research/experiment.py",
                "scratch/capture.rdc",
                "engineering/board.py",
                "mcp/wot-gim-mcp.exe",
                ".env",
                "secrets.json",
                "new_top_level_dir/leak.txt",
            ):
                self.assertNotIn(stray, selected)

    def test_selected_proxy_sources_preserve_proxy_source_id(self):
        files = build_installer.app_files(REPO_ROOT)
        with tempfile.TemporaryDirectory() as tmp:
            proxy_copy = Path(tmp) / "shadows" / "proxy"
            proxy_copy.mkdir(parents=True)
            for rel in files:
                if rel.startswith("shadows/proxy/"):
                    (Path(tmp) / rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(REPO_ROOT / rel, Path(tmp) / rel)
            self.assertEqual(proxy_source_id(proxy_copy), proxy_source_id(REPO_ROOT / "shadows" / "proxy"))

    def test_music_is_staged_only_when_given_and_must_be_audio(self):
        with tempfile.TemporaryDirectory() as tmp:
            song = Path(tmp) / "My song.MP3"
            song.write_bytes(b"ID3")
            stage = Path(tmp) / "stage"
            build_installer.stage_music(song, stage)
            self.assertEqual((stage / "audio" / "garage_ambience.mp3").read_bytes(), b"ID3")
            for bad in (Path(tmp) / "missing.mp3", Path(tmp) / "notes.txt"):
                with self.assertRaises(SystemExit):
                    build_installer.stage_music(bad, stage)
        self.assertFalse([f for f in build_installer.app_files(REPO_ROOT) if "garage_ambience" in f])

    def test_iss_uninstall_delete_covers_all_staged_python_dirs(self):
        files = build_installer.app_files(REPO_ROOT)
        py_dirs = sorted({Path(rel).parent.as_posix().replace("/", "\\") for rel in files if rel.endswith(".py")})
        iss = (REPO_ROOT / "installer" / "wot-gim.iss").read_text(encoding="utf-8")
        for rel_dir in py_dirs:
            entry = f'Name: "{{app}}\\{rel_dir}\\__pycache__"'
            self.assertIn(entry, iss, f"Missing __pycache__ cleanup in wot-gim.iss for {rel_dir}")


if __name__ == "__main__":
    unittest.main()
