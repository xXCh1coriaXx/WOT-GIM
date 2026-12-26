"""Unit and HTTP integration tests for storage paths, migration, maintenance, and desktop UI prefs."""

import contextlib
import http.client
import json
import os
import shutil
import stat
import tempfile
import threading
import time
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest import mock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TEXTURES_SCRIPTS = os.path.join(REPO_ROOT, "textures", "scripts")
SHADOWS_DIR = os.path.join(REPO_ROOT, "shadows")
UNIFIED_DIR = os.path.join(REPO_ROOT, "unified")

from textures.scripts import app_paths  # noqa: E402
from textures.scripts import cache_report  # noqa: E402
from unified.core import storage
from unified import unified_core  # noqa: E402
from tests._rust_host import RustHostServer  # noqa: E402


def _write_json(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)


def _write_wotmod(path: str, meta_id: str = "local.wotgim.core") -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("meta.xml", f"<root><id>{meta_id}</id><version>1.0.0</version></root>")


def _make_fake_client(root: str, version: str = "1.28.0.0") -> str:
    os.makedirs(os.path.join(root, "res", "packages"), exist_ok=True)
    with open(os.path.join(root, "res", "packages", "dummy.pkg"), "wb") as fh:
        fh.write(b"PK")
    with open(os.path.join(root, "paths.xml"), "w", encoding="utf-8") as fh:
        fh.write(
            "<root>\n"
            f'  <Paths><Path mask="*.wotmod">mods/{version}</Path></Paths>\n'
            "  <Packages><Package>res/packages/dummy.pkg</Package></Packages>\n"
            "</root>\n"
        )
    os.makedirs(os.path.join(root, "mods", version), exist_ok=True)
    return root


class AppPathsTests(unittest.TestCase):
    def test_normalize_paths_defaults_and_sanitization(self):
        self.assertEqual(app_paths.normalize_paths(None), app_paths.DEFAULT_PATHS)
        self.assertEqual(app_paths.normalize_paths(["bad"]), app_paths.DEFAULT_PATHS)

        norm = app_paths.normalize_paths({
            "storage_root": "  D:\\WoTStorage  ",
            "custom_folders": 1,
            "cache_dir": "  D:\\Cache ",
            "out_dir": 123,
        })
        self.assertEqual(norm, {
            "storage_root": "D:\\WoTStorage",
            "custom_folders": True,
            "cache_dir": "D:\\Cache",
            "out_dir": "",
        })

    def test_normalize_ui_prefs_defaults_and_validation(self):
        self.assertEqual(app_paths.normalize_ui_prefs(None), app_paths.DEFAULT_UI_PREFS)
        self.assertEqual(app_paths.normalize_ui_prefs("invalid"), app_paths.DEFAULT_UI_PREFS)

        for tab in ("tanks", "vehicles", "shadows"):
            prefs = app_paths.normalize_ui_prefs({"startup_tab": tab, "minimize_to_tray": 1, "remember_window": 0})
            self.assertEqual(prefs, {"minimize_to_tray": True, "remember_window": False, "startup_tab": tab})

        invalid_tab = app_paths.normalize_ui_prefs({"startup_tab": "settings", "remember_window": True})
        self.assertEqual(invalid_tab["startup_tab"], "tanks")
        self.assertTrue(invalid_tab["remember_window"])

    def test_resolve_storage_paths_defaults_root_and_custom_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            def_out = os.path.join(tmp, "def_out")
            def_cache = os.path.join(tmp, "def_cache")

            # 1. Empty config uses provided defaults
            res_default = app_paths.resolve_storage_paths(
                None,
                default_out_dir=def_out,
                default_cache_dir=def_cache,
            )
            self.assertEqual(res_default, {
                "storage_root": "",
                "custom_folders": False,
                "cache_dir": os.path.abspath(def_cache),
                "attachment_cache_dir": os.path.join(os.path.abspath(def_cache), "attachments"),
                "out_dir": os.path.abspath(def_out),
            })

            # 2. storage_root derives subfolders and ignores custom dirs when custom_folders=False
            root_dir = os.path.join(tmp, "storage_root")
            custom_cache = os.path.join(tmp, "custom_cache")
            res_root = app_paths.resolve_storage_paths(
                {"paths": {"storage_root": root_dir, "custom_folders": False, "cache_dir": custom_cache}},
                default_out_dir=def_out,
                default_cache_dir=def_cache,
            )
            self.assertEqual(res_root, {
                "storage_root": os.path.abspath(root_dir),
                "custom_folders": False,
                "cache_dir": os.path.join(os.path.abspath(root_dir), "cache_upscaled"),
                "attachment_cache_dir": os.path.join(os.path.abspath(root_dir), "cache_upscaled", "attachments"),
                "out_dir": os.path.join(os.path.abspath(root_dir), "MOD"),
            })

            # 3. custom_folders=True selectively overrides non-empty entries and expands env vars
            with mock.patch.dict(os.environ, {"WOT_TEST_CUSTOM_CACHE": custom_cache}):
                res_custom = app_paths.resolve_storage_paths(
                    {
                        "paths": {
                            "storage_root": root_dir,
                            "custom_folders": True,
                            "cache_dir": "%WOT_TEST_CUSTOM_CACHE%",
                            "out_dir": "",
                        }
                    },
                    default_out_dir=def_out,
                    default_cache_dir=def_cache,
                )
            self.assertEqual(res_custom["cache_dir"], os.path.abspath(custom_cache))
            self.assertEqual(res_custom["attachment_cache_dir"], os.path.join(os.path.abspath(custom_cache), "attachments"))
            self.assertEqual(res_custom["out_dir"], os.path.join(os.path.abspath(root_dir), "MOD"))

    def test_dir_size_and_free_empty_existing_missing_and_link(self):
        empty = app_paths.dir_size_and_free("")
        self.assertEqual(empty, {
            "path": "",
            "realpath": "",
            "exists": False,
            "is_link": False,
            "used_bytes": 0,
            "file_count": 0,
            "free_bytes": None,
            "drive": "",
        })

        with tempfile.TemporaryDirectory() as tmp:
            sub = os.path.join(tmp, "data", "nested")
            os.makedirs(sub, exist_ok=True)
            with open(os.path.join(tmp, "data", "a.bin"), "wb") as fh:
                fh.write(b"12345")
            with open(os.path.join(sub, "b.bin"), "wb") as fh:
                fh.write(b"1234567890")

            info = app_paths.dir_size_and_free(os.path.join(tmp, "data"))
            self.assertEqual(info["path"], os.path.abspath(os.path.join(tmp, "data")))
            self.assertTrue(info["exists"])
            self.assertFalse(info["is_link"])
            self.assertEqual(info["used_bytes"], 15)
            self.assertEqual(info["file_count"], 2)
            self.assertIsInstance(info["free_bytes"], int)
            self.assertGreater(info["free_bytes"], 0)
            self.assertEqual(info["drive"], os.path.splitdrive(info["path"])[0])

            # Non-existent folder still resolves free_bytes from nearest existing parent
            missing = os.path.join(tmp, "does_not_exist", "child")
            missing_info = app_paths.dir_size_and_free(missing)
            self.assertFalse(missing_info["exists"])
            self.assertEqual(missing_info["used_bytes"], 0)
            self.assertEqual(missing_info["file_count"], 0)
            self.assertIsInstance(missing_info["free_bytes"], int)

            # Link detection when realpath differs from abs_path
            target = os.path.join(tmp, "real_target")
            os.makedirs(target, exist_ok=True)
            link_path = os.path.join(tmp, "link_dir")
            with mock.patch.object(app_paths.os.path, "realpath", return_value=target):
                link_info = app_paths.dir_size_and_free(link_path)
            self.assertTrue(link_info["is_link"])




class CacheReportTests(unittest.TestCase):
    def test_classify_tank_attachment_and_camo_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = os.path.join(tmp, "cache_upscaled")
            att_dir = os.path.join(cache_dir, "attachments")
            other_dir = os.path.join(cache_dir, "maps")
            os.makedirs(att_dir, exist_ok=True)
            os.makedirs(other_dir, exist_ok=True)

            live_tank = f"{'a' * 16}_{'b' * 20}_ultrasharp-4x_2048x2048.png"
            uncertain_tank = f"{'c' * 16}_{'d' * 20}_ultrasharp-4x_2048x2048.png"
            orphan_tank = f"{'e' * 16}_{'f' * 20}_ultrasharp-4x_2048x2048.png"

            live_camo = "camo_live_key_1024x1024.png"
            orphan_camo = "camo_old_key_1024x1024.png"
            staging_file = ".texture-cache-tmp123.png"
            non_png_root = "notes.txt"

            live_att = f"hull_box_01_AM_{'1' * 12}_realesrgan_2048x2048.png"
            orphan_att = f"unused_box_AM_{'2' * 12}_realesrgan_1024x1024.png"
            unknown_att = "manifest_or_misc.png"
            non_png_att = "readme.txt"
            unmanaged = f"old_rock_AM_{'3' * 12}_realesrgan_1024x1024.png"

            files_data = {
                os.path.join(cache_dir, live_tank): b"111",
                os.path.join(cache_dir, uncertain_tank): b"2222",
                os.path.join(cache_dir, orphan_tank): b"33333",
                os.path.join(cache_dir, live_camo): b"44",
                os.path.join(cache_dir, orphan_camo): b"555555",
                os.path.join(cache_dir, staging_file): b"6666666",
                os.path.join(cache_dir, non_png_root): b"7",
                os.path.join(att_dir, live_att): b"8888",
                os.path.join(att_dir, orphan_att): b"99999999",
                os.path.join(att_dir, unknown_att): b"aa",
                os.path.join(att_dir, non_png_att): b"b",
                os.path.join(other_dir, unmanaged): b"ccc",
            }
            for fpath, content in files_data.items():
                with open(fpath, "wb") as fh:
                    fh.write(content)

            cfg = {
                "game_dir": tmp,
                "attachment_ids": [7],
            }
            with mock.patch.object(cache_report, "live_tank_keys", return_value=({live_tank}, {"c" * 16}, ["warn1"])), \
                    mock.patch.object(cache_report, "live_camo_names", return_value=({live_camo}, None)), \
                    mock.patch.object(cache_report, "_attachment_stems", return_value=({"hull_box_01"}, None)):
                report = cache_report.classify(cfg, cache_dir)

            self.assertEqual(report["cache_dir"], cache_dir)
            self.assertEqual(report["warnings"], ["warn1"])
            orphan_paths = {item["path"] for item in report["orphans"]}
            self.assertEqual(orphan_paths, {orphan_tank, orphan_camo, staging_file, f"attachments/{orphan_att}"})
            self.assertEqual(report["totals"]["tank"], {
                "live_files": 2,
                "live_bytes": 7,
                "orphan_files": 1,
                "orphan_bytes": 5,
            })
            self.assertEqual(report["totals"]["camo/other"], {
                "live_files": 2,
                "live_bytes": 3,
                "orphan_files": 2,
                "orphan_bytes": 13,
            })
            self.assertEqual(report["totals"]["attachments"], {
                "live_files": 3,
                "live_bytes": 7,
                "orphan_files": 1,
                "orphan_bytes": 8,
            })
            # Unmanaged subfolders (e.g. a retired feature's cache) are never pruned.
            self.assertEqual(report["totals"]["other"], {
                "live_files": 1,
                "live_bytes": 3,
                "orphan_files": 0,
                "orphan_bytes": 0,
            })

            # Unresolved camo/attachments conservatively keeps all camo/attachment files live
            with mock.patch.object(cache_report, "live_tank_keys", return_value=({live_tank}, set(), [])), \
                    mock.patch.object(cache_report, "live_camo_names", return_value=(None, "no client")), \
                    mock.patch.object(cache_report, "_attachment_stems", return_value=(set(), "att unresolved")):
                conservative = cache_report.classify(cfg, cache_dir)
            cons_orphans = {item["path"] for item in conservative["orphans"]}
            self.assertEqual(cons_orphans, {uncertain_tank, orphan_tank, staging_file})
            self.assertEqual(len(conservative["warnings"]), 2)

    def test_prune_unused_cache_deletes_only_orphans_and_prunes_empty_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = os.path.join(tmp, "cache_upscaled")
            empty_sub = os.path.join(cache_dir, "attachments", "sub_empty")
            keep_sub = os.path.join(cache_dir, "attachments", "sub_keep")
            outside_file = os.path.join(tmp, "outside.png")
            os.makedirs(empty_sub, exist_ok=True)
            os.makedirs(keep_sub, exist_ok=True)

            live_file = os.path.join(keep_sub, "rock_live.png")
            orphan_1 = os.path.join(cache_dir, "old_camo_1024x1024.png")
            orphan_2 = os.path.join(empty_sub, "unused_box_111111111111_realesrgan_1024x1024.png")
            escaped_target = os.path.join(cache_dir, "escaped.png")
            with open(live_file, "wb") as fh:
                fh.write(b"live")
            with open(orphan_1, "wb") as fh:
                fh.write(b"12345")
            with open(orphan_2, "wb") as fh:
                fh.write(b"123456")
            with open(escaped_target, "wb") as fh:
                fh.write(b"keep")
            with open(outside_file, "wb") as fh:
                fh.write(b"outside")

            fake_report = {
                "cache_dir": cache_dir,
                "warnings": ["sample warning"],
                "orphans": [
                    {"path": "old_camo_1024x1024.png", "live": False, "size": 5},
                    {"path": "attachments/sub_empty/unused_box_111111111111_realesrgan_1024x1024.png", "live": False, "size": 6},
                    {"path": "attachments/sub_keep/rock_live.png", "live": True, "size": 4},
                    {"path": "escaped.png", "live": False, "size": 4},
                ],
            }
            orig_realpath = cache_report.os.path.realpath

            def _fake_realpath(p):
                if os.path.basename(p) == "escaped.png":
                    return outside_file
                return orig_realpath(p)

            with mock.patch.object(cache_report, "classify", return_value=fake_report), \
                    mock.patch.object(cache_report.os.path, "realpath", side_effect=_fake_realpath):
                res = cache_report.prune_unused_cache({}, cache_dir)

            self.assertEqual(res["removed_count"], 2)
            self.assertEqual(res["removed_bytes"], 11)
            self.assertEqual(res["warnings"], ["sample warning"])
            self.assertEqual(len(res["errors"]), 1)
            self.assertIn("Refusing to delete outside cache_dir", res["errors"][0])

            self.assertFalse(os.path.exists(orphan_1))
            self.assertFalse(os.path.exists(orphan_2))
            self.assertFalse(os.path.exists(empty_sub))
            self.assertTrue(os.path.isfile(live_file))
            self.assertTrue(os.path.isdir(keep_sub))
            self.assertTrue(os.path.isfile(outside_file))


class StorageMigrationRaceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.old = self._paths(os.path.join(tmp.name, "old"))
        self.new = self._paths(os.path.join(tmp.name, "new"))
        self.src = Path(self.old["out_dir"], "tank.wotmod")
        self.dst = Path(self.new["out_dir"], "tank.wotmod")
        self.src.parent.mkdir(parents=True)
        self.dst.parent.mkdir(parents=True)
        self.src.write_bytes(b"original")

    def test_cleanup_rechecks_copied_and_skipped_files(self):
        for skipped in (False, True):
            for path, data in ((self.src, b"replacement"), (self.src, b"modified"), (self.dst, b"modified")):
                with self.subTest(skipped=skipped, path=path, data=data):
                    self.src.parent.mkdir(exist_ok=True)
                    self.src.write_bytes(b"original")
                    self.dst.unlink(missing_ok=True)
                    if skipped:
                        self.dst.write_bytes(b"original")
                    plan = storage.migrate_storage_folders(self.old, self.new)
                    path.write_bytes(data)
                    result = storage.finalize_storage_migration_cleanup(plan["copied_sources"])
                    self.assertTrue(result["errors"])
                    self.assertEqual(result["removed_count"], 0)
                    self.assertEqual(self.src.read_bytes(), data if path == self.src else b"original")

    def test_concurrent_destination_creation_preserves_both_files(self):
        def intervene(event):
            if not self.dst.exists():
                self.dst.write_bytes(b"external")

        with self.assertRaises(FileExistsError):
            storage.migrate_storage_folders(self.old, self.new, progress_cb=intervene)
        self.assertEqual(self.dst.read_bytes(), b"external")
        self.assertEqual(self.src.read_bytes(), b"original")
        self.assertFalse(list(self.dst.parent.glob(".mig_*")))

    def test_swapping_roots_cannot_delete_both_identical_files(self):
        cache = Path(self.old["cache_dir"], self.src.name)
        cache.parent.mkdir()
        cache.write_bytes(self.src.read_bytes())
        swapped = dict(cache_dir=self.old["out_dir"], out_dir=self.old["cache_dir"])
        with self.assertRaisesRegex(ValueError, "overlap"):
            storage.migrate_storage_folders(self.old, swapped)

    def test_change_during_verification_preserves_source(self):
        plan = storage.migrate_storage_folders(self.old, self.new)
        digest = storage._file_sha256

        def intervene(path):
            value = digest(path)
            if Path(path) == self.src:
                self.src.write_bytes(b"new content")
            return value

        with mock.patch.object(storage, "_file_sha256", side_effect=intervene):
            result = storage.finalize_storage_migration_cleanup(plan["copied_sources"])
        self.assertTrue(result["errors"])
        self.assertEqual(self.src.read_bytes(), b"new content")

    def _paths(self, root):
        return dict(cache_dir=os.path.join(root, "cache"), out_dir=os.path.join(root, "out"))

    def test_worker_rechecks_configuration_and_cancellation_before_commit(self):
        from unified import worker
        from textures.scripts import wot_discovery

        old = {"paths": dict(self.old, custom_folders=True)}
        args = mock.Mock(config="unused", paths_json=json.dumps(dict(self.new, custom_folders=True)))
        for action, error in (("settings", RuntimeError), ("cancel", storage.BuildCancelled),
                              ("save_failure", OSError)):
            with self.subTest(action=action):
                cancel = threading.Event()
                fresh = {"paths": dict(old["paths"])}

                def config_reads():
                    yield old
                    if action == "settings":
                        fresh["paths"]["cache_dir"] += "-changed"
                    if action == "cancel":
                        cancel.set()
                    yield fresh

                with mock.patch.object(unified_core, "ensure_unified_config", side_effect=config_reads()), \
                        mock.patch.object(wot_discovery, "save_config") as save, \
                        mock.patch.object(unified_core, "finalize_storage_migration_cleanup") as cleanup:
                    if action == "save_failure":
                        save.side_effect = OSError("disk full")
                    with self.assertRaises(error):
                        worker._run_migrate(args, mock.Mock(), cancel)
                    if action != "save_failure":
                        save.assert_not_called()
                    cleanup.assert_not_called()
                    self.assertEqual(self.src.read_bytes(), b"original")


class StorageMigrationTests(unittest.TestCase):
    def _paths(self, root: str) -> dict:
        return {
            "cache_dir": os.path.join(root, "cache_upscaled"),
            "out_dir": os.path.join(root, "MOD"),
        }

    def test_validation_rejects_empty_file_overlapping_and_nested_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_p = self._paths(os.path.join(tmp, "old"))
            new_p = self._paths(os.path.join(tmp, "new"))

            # Empty destination
            bad_empty = dict(new_p, out_dir="")
            with self.assertRaisesRegex(ValueError, "cannot be empty"):
                unified_core.migrate_storage_folders(old_p, bad_empty)

            # Destination is an existing file
            file_dst = os.path.join(tmp, "not_a_dir")
            with open(file_dst, "wb") as fh:
                fh.write(b"x")
            with self.assertRaisesRegex(ValueError, "not a directory"):
                unified_core.migrate_storage_folders(old_p, dict(new_p, cache_dir=file_dst))

            # Overlapping destination folders (out_dir inside cache_dir)
            with self.assertRaisesRegex(ValueError, "overlap or nest"):
                unified_core.migrate_storage_folders(
                    old_p,
                    dict(new_p, out_dir=os.path.join(new_p["cache_dir"], "nested_mod")),
                )

            # Self-nesting: destination inside source
            with self.assertRaisesRegex(ValueError, "cannot be nested"):
                unified_core.migrate_storage_folders(
                    old_p,
                    dict(new_p, cache_dir=os.path.join(old_p["cache_dir"], "sub")),
                )

            # Self-nesting: source inside destination
            with self.assertRaisesRegex(ValueError, "cannot be nested"):
                unified_core.migrate_storage_folders(
                    dict(old_p, cache_dir=os.path.join(new_p["cache_dir"], "sub")),
                    new_p,
                )

    def test_same_realpath_noop_and_move_files_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_p = self._paths(os.path.join(tmp, "old"))
            os.makedirs(old_p["cache_dir"], exist_ok=True)
            with open(os.path.join(old_p["cache_dir"], "a.png"), "wb") as fh:
                fh.write(b"abc")

            same = unified_core.migrate_storage_folders(old_p, dict(old_p), move_files=True)
            self.assertEqual(same, {
                "moved": False,
                "changed_keys": [],
                "copied_count": 0,
                "skipped_count": 0,
                "copied_bytes": 0,
                "copied_sources": [],
            })

            new_p = self._paths(os.path.join(tmp, "new"))
            dry = unified_core.migrate_storage_folders(old_p, new_p, move_files=False)
            self.assertFalse(dry["moved"])
            self.assertEqual(dry["changed_keys"], ["cache_dir", "out_dir"])
            self.assertEqual(dry["copied_count"], 0)
            self.assertFalse(os.path.exists(new_p["cache_dir"]))

    def test_low_disk_space_rejection_is_deterministic(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_p = self._paths(os.path.join(tmp, "old"))
            new_p = self._paths(os.path.join(tmp, "new"))
            os.makedirs(old_p["cache_dir"], exist_ok=True)
            with open(os.path.join(old_p["cache_dir"], "big.png"), "wb") as fh:
                fh.write(b"x" * 1024)

            low_usage = shutil._ntuple_diskusage(10_000_000_000, 9_999_000_000, 1024)
            with mock.patch.object(unified_core.shutil, "disk_usage", return_value=low_usage):
                with self.assertRaisesRegex(RuntimeError, "Insufficient free space"):
                    unified_core.migrate_storage_folders(old_p, new_p, move_files=True)
            self.assertFalse(os.path.exists(os.path.join(new_p["cache_dir"], "big.png")))

    def test_happy_path_copy_skip_verify_and_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_p = self._paths(os.path.join(tmp, "old"))
            new_p = self._paths(os.path.join(tmp, "new"))
            os.makedirs(os.path.join(old_p["cache_dir"], "attachments"), exist_ok=True)
            os.makedirs(old_p["out_dir"], exist_ok=True)
            os.makedirs(new_p["out_dir"], exist_ok=True)

            src1 = os.path.join(old_p["cache_dir"], "attachments", "m1.png")
            src2 = os.path.join(old_p["out_dir"], "already.wotmod")
            dst2 = os.path.join(new_p["out_dir"], "already.wotmod")
            with open(src1, "wb") as fh:
                fh.write(b"pngbytes")
            with open(src2, "wb") as fh:
                fh.write(b"modbytes")
            with open(dst2, "wb") as fh:
                fh.write(b"modbytes")

            events = []
            plenty = shutil._ntuple_diskusage(100 << 30, 10 << 30, 90 << 30)
            with mock.patch.object(unified_core.shutil, "disk_usage", return_value=plenty):
                res = unified_core.migrate_storage_folders(old_p, new_p, move_files=True, progress_cb=events.append)

            self.assertTrue(res["moved"])
            self.assertEqual(res["changed_keys"], ["cache_dir", "out_dir"])
            self.assertEqual(res["copied_count"], 1)
            self.assertEqual(res["skipped_count"], 1)
            self.assertEqual(res["copied_bytes"], 8)
            self.assertTrue(os.path.isfile(os.path.join(new_p["cache_dir"], "attachments", "m1.png")))
            # Source files remain untouched until finalize_storage_migration_cleanup is called
            self.assertTrue(os.path.isfile(src1))
            self.assertTrue(os.path.isfile(src2))
            self.assertGreaterEqual(len(events), 2)

            os.chmod(src2, stat.S_IREAD)
            cleanup = unified_core.finalize_storage_migration_cleanup(res["copied_sources"])
            self.assertEqual(cleanup["removed_count"], 2)
            self.assertEqual(cleanup["removed_bytes"], 16)
            self.assertEqual(cleanup["skipped_junctions"], [])
            self.assertEqual(cleanup["errors"], [])
            self.assertFalse(os.path.exists(src1))
            self.assertFalse(os.path.exists(src2))
            self.assertFalse(os.path.exists(old_p["cache_dir"]))
            self.assertFalse(os.path.exists(old_p["out_dir"]))

    def test_copy_error_preserves_sources_and_cleans_temp_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_p = self._paths(os.path.join(tmp, "old"))
            new_p = self._paths(os.path.join(tmp, "new"))
            os.makedirs(old_p["cache_dir"], exist_ok=True)
            src = os.path.join(old_p["cache_dir"], "tank.png")
            with open(src, "wb") as fh:
                fh.write(b"tankdata")

            plenty = shutil._ntuple_diskusage(100 << 30, 10 << 30, 90 << 30)
            with mock.patch.object(unified_core.shutil, "disk_usage", return_value=plenty), \
                    mock.patch.object(unified_core.shutil, "copy2", side_effect=OSError("disk I/O fail")):
                with self.assertRaisesRegex(OSError, "disk I/O fail"):
                    unified_core.migrate_storage_folders(old_p, new_p, move_files=True)

            self.assertTrue(os.path.isfile(src))
            leftover_tmp = [f for f in os.listdir(new_p["cache_dir"]) if f.startswith(".mig_")]
            self.assertEqual(leftover_tmp, [])

    def test_cancel_event_raises_build_cancelled(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_p = self._paths(os.path.join(tmp, "old"))
            new_p = self._paths(os.path.join(tmp, "new"))
            cancel = threading.Event()
            cancel.set()
            with self.assertRaises(unified_core.BuildCancelled):
                unified_core.migrate_storage_folders(old_p, new_p, cancel_event=cancel)

    def test_cleanup_skips_junction_and_unverified_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            junc_root = os.path.join(tmp, "junc_cache")
            real_root = os.path.join(tmp, "real_out")
            dst_root = os.path.join(tmp, "dst_out")
            os.makedirs(junc_root, exist_ok=True)
            os.makedirs(real_root, exist_ok=True)
            os.makedirs(dst_root, exist_ok=True)

            junc_src = os.path.join(junc_root, "keep.png")
            junc_dst = os.path.join(tmp, "dst_cache", "keep.png")
            os.makedirs(os.path.dirname(junc_dst), exist_ok=True)
            with open(junc_src, "wb") as fh:
                fh.write(b"1234")
            with open(junc_dst, "wb") as fh:
                fh.write(b"1234")

            bad_src = os.path.join(real_root, "mod.wotmod")
            bad_dst = os.path.join(dst_root, "mod.wotmod")
            with open(bad_src, "wb") as fh:
                fh.write(b"123456")
            with open(bad_dst, "wb") as fh:
                fh.write(b"12")  # mismatched size -> refuses to delete source

            copied_sources = [
                {"key": "cache_dir", "src_root": junc_root, "dst_root": os.path.dirname(junc_dst),
                 "files": [(junc_src, junc_dst, 4)]},
                {"key": "out_dir", "src_root": real_root, "dst_root": dst_root,
                 "files": [(bad_src, bad_dst, 6)]},
            ]

            with mock.patch.object(
                storage, "_is_link_or_junction",
                side_effect=lambda p: os.path.normcase(os.path.abspath(p)) == os.path.normcase(os.path.abspath(junc_root)),
            ):
                res = unified_core.finalize_storage_migration_cleanup(copied_sources)

            self.assertEqual(res["removed_count"], 0)
            self.assertEqual(res["removed_bytes"], 0)
            self.assertEqual(res["skipped_junctions"], [junc_root])
            self.assertEqual(len(res["errors"]), 1)
            self.assertIn("Destination verification failed", res["errors"][0])
            self.assertTrue(os.path.isfile(junc_src))
            self.assertTrue(os.path.isfile(bad_src))


class WebGuiStorageAndMaintenanceApiTests(unittest.TestCase):
    def test_explicit_rescan_rehashes_same_stamp_installed_mod(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = _make_fake_client(os.path.join(tmp, "WoT"))
            root = Path(tmp, "storage")
            package = root / "MOD" / "alpha.wotmod"
            package.parent.mkdir(parents=True)
            installed = Path(game, "mods", "1.28.0.0", package.name)
            cfg = Path(tmp, "config.json")
            tank = dict(key="alpha", nation="germany", vehicle_dir="alpha", wotmod=package.name)
            _write_json(str(cfg), dict(schema_version=1, game_dir=game, tanks=[tank],
                                       paths={"storage_root": str(root)}))
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr("meta.xml", "<root/>")
                archive.writestr("res/alpha.dds", b"sample")
            shutil.copyfile(package, installed)
            os.utime(installed, (1700000000, 1700000000))
            with self._running_server(str(cfg), {"LOCALAPPDATA": tmp}) as (_, port, _token):
                for synced in (True, False):
                    if not synced:
                        installed.write_bytes(package.read_bytes().replace(b"sample", b"change"))
                        os.utime(installed, (1700000000, 1700000000))
                    status, payload = self._req(port, "GET", "/api/status?rescan=1&diagnostics=0")
                    self.assertEqual(status, 200)
                    self.assertEqual(payload["tanks"][0]["synced"], synced)

    def test_explicit_rescan_refreshes_same_stamp_mod_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = _make_fake_client(os.path.join(tmp, "WoT"))
            root = Path(tmp, "storage")
            package = root / "MOD" / "alpha.wotmod"
            package.parent.mkdir(parents=True)
            cfg = Path(tmp, "config.json")
            tank = dict(key="alpha", nation="germany", vehicle_dir="alpha", wotmod=package.name)
            _write_json(str(cfg), dict(schema_version=1, game_dir=game, tanks=[tank],
                                       paths={"storage_root": str(root)}))

            def write_package(marker):
                with zipfile.ZipFile(package, "w") as archive:
                    archive.writestr("meta.xml", f"<root>{marker}</root>")
                    archive.writestr("res/alpha.dds", b"sample")
                os.utime(package, (1700000000, 1700000000))
                return package.stat().st_size

            size = write_package("[MIP badges]")
            with self._running_server(str(cfg), {"LOCALAPPDATA": tmp}) as (_, port, _token):
                for marked in (True, False):
                    if not marked:
                        self.assertEqual(write_package("[old badges]"), size)
                    status, payload = self._req(port, "GET", "/api/status?rescan=1&diagnostics=0")
                    self.assertEqual(status, 200)
                    self.assertTrue(payload["tanks"][0]["built"])
                    self.assertEqual(payload["tanks"][0]["marked"], marked)

    def _req(self, port: int, method: str, path: str, body: dict | None = None, token: str = ""):
        headers = {"Accept-Encoding": "identity"}
        if token:
            headers["X-Session-Token"] = token
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=10)) as conn:
            conn.request(method, path, body=payload, headers=headers)
            with closing(conn.getresponse()) as resp:
                raw = resp.read()
                return resp.status, json.loads(raw.decode("utf-8"))

    @contextlib.contextmanager
    def _running_server(self, cfg_path: str, extra_env: dict[str, str] | None = None):
        with RustHostServer(cfg_path, data_dir=os.path.dirname(cfg_path), extra_env=extra_env) as host:
            yield host, host.port, host.token

    def test_storage_refresh_scans_once_per_distinct_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            game_dir = _make_fake_client(os.path.join(tmp, "WoT"))
            root = os.path.join(tmp, "storage_a")
            os.makedirs(root)
            cfg_path = os.path.join(tmp, "config.json")
            _write_json(cfg_path, {"schema_version": 1, "game_dir": game_dir, "tanks": [], "paths": {"storage_root": root}})
            with self._running_server(cfg_path) as (_srv, port, _token):
                status, data = self._req(port, "GET", "/api/storage")
                self.assertEqual(status, 200)
                self.assertEqual(set(data["usage"]), {"cache_dir", "out_dir", "storage_root"})

    def test_storage_get_open_folder_and_migrate(self):
        with tempfile.TemporaryDirectory() as tmp:
            game_dir = _make_fake_client(os.path.join(tmp, "WoT"))
            old_root = os.path.join(tmp, "storage_a")
            new_root = os.path.join(tmp, "storage_b")
            os.makedirs(os.path.join(old_root, "cache_upscaled"), exist_ok=True)
            src_cache_file = os.path.join(old_root, "cache_upscaled", "cached.png")
            with open(src_cache_file, "wb") as fh:
                fh.write(b"pngbytes")

            cfg_path = os.path.join(tmp, "config.json")
            _write_json(cfg_path, {
                "game_dir": game_dir,
                "tanks": [],
                "paths": {"storage_root": old_root, "custom_folders": False},
            })

            with self._running_server(cfg_path) as (srv, port, token):
                # 1. GET /api/storage
                st_storage, data = self._req(port, "GET", "/api/storage")
                self.assertNotIn("detected_game_dirs", data)
                self.assertEqual(st_storage, 200)
                self.assertEqual(data["paths"]["storage_root"], os.path.abspath(old_root))
                self.assertEqual(data["paths"]["cache_dir"], os.path.join(os.path.abspath(old_root), "cache_upscaled"))
                self.assertEqual(data["usage"]["cache_dir"]["file_count"], 1)
                self.assertEqual(data["usage"]["cache_dir"]["used_bytes"], 8)
                st_found, found = self._req(port, "GET", "/api/storage?usage=0&game_dirs=1")
                self.assertEqual(st_found, 200)
                self.assertIsInstance(found["detected_game_dirs"], list)
                self.assertNotIn("usage", found)

                # 2. POST /api/open-folder rejects missing/non-directory and opens real dir
                st_missing, _ = self._req(port, "POST", "/api/open-folder", {"path": ""}, token=token)
                self.assertEqual(st_missing, 400)
                st_file, err_file = self._req(port, "POST", "/api/open-folder", {"path": src_cache_file}, token=token)
                self.assertEqual(st_file, 400)
                self.assertIn("doesn't exist", err_file["error"])

                # 3. POST /api/storage/migrate validation failures (missing paths -> 400; invalid/nested -> async job error)
                st_missing_paths, _ = self._req(port, "POST", "/api/storage/migrate", {}, token=token)
                self.assertEqual(st_missing_paths, 400)
                st_nest, _ = self._req(port, "POST", "/api/storage/migrate", {
                    "paths": {"storage_root": os.path.join(old_root, "cache_upscaled", "sub")},
                }, token=token)
                self.assertEqual(st_nest, 202)
                deadline = time.monotonic() + 10.0
                status_data = {}
                while time.monotonic() < deadline:
                    _, status_data = self._req(port, "GET", "/api/status?diagnostics=0")
                    jobs = status_data.get("jobs") or []
                    if not status_data.get("job_running") and jobs and jobs[-1].get("status") != "running":
                        break
                    time.sleep(0.05)
                self.assertFalse(status_data.get("job_running"))
                self.assertEqual(status_data["jobs"][-1]["status"], "error")

                # 4. POST /api/storage/migrate with move_files=False updates config synchronously
                no_move_root = os.path.join(tmp, "storage_nomove")
                st_nomove, res_nomove = self._req(port, "POST", "/api/storage/migrate", {
                    "paths": {"storage_root": no_move_root, "custom_folders": False},
                    "move_files": False,
                }, token=token)
                self.assertEqual(st_nomove, 200)
                self.assertTrue(res_nomove["ok"])
                self.assertEqual(res_nomove["config"]["paths"]["storage_root"], os.path.abspath(no_move_root))
                self.assertTrue(os.path.isfile(src_cache_file))

                # Restore old_root before physical move test
                st_back, _ = self._req(port, "POST", "/api/storage/migrate", {
                    "paths": {"storage_root": old_root, "custom_folders": False},
                    "move_files": False,
                }, token=token)
                self.assertEqual(st_back, 200)

                # 5. POST /api/storage/migrate with move_files=True runs async job, copies, cleans up
                st_mig, res_mig = self._req(port, "POST", "/api/storage/migrate", {
                    "paths": {"storage_root": new_root, "custom_folders": False},
                    "move_files": True,
                }, token=token)
                self.assertEqual(st_mig, 202)
                self.assertEqual(res_mig, {"ok": True, "started": "storage:migrate"})

                deadline = time.monotonic() + 10.0
                status_data = {}
                while time.monotonic() < deadline:
                    _, status_data = self._req(port, "GET", "/api/status?diagnostics=0")
                    jobs = status_data.get("jobs") or []
                    if not status_data.get("job_running") and jobs and jobs[-1].get("status") != "running":
                        break
                    time.sleep(0.05)
                self.assertFalse(status_data.get("job_running"))
                self.assertEqual(status_data["jobs"][-1]["status"], "done", status_data)

                moved_file = os.path.join(new_root, "cache_upscaled", "cached.png")
                self.assertTrue(os.path.isfile(moved_file))
                self.assertFalse(os.path.exists(src_cache_file))

    def test_maintenance_stale_versions_and_unused_cache_endpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            game_dir = _make_fake_client(os.path.join(tmp, "WoT"), version="1.28.0.0")
            old_empty_ver = os.path.join(game_dir, "mods", "1.27.0.0")
            old_keep_ver = os.path.join(game_dir, "mods", "1.26.0.0")
            os.makedirs(old_empty_ver, exist_ok=True)
            os.makedirs(old_keep_ver, exist_ok=True)
            _write_wotmod(os.path.join(old_empty_ver, unified_core.CORE_WOTMOD))
            _write_wotmod(os.path.join(old_keep_ver, unified_core.CORE_WOTMOD))
            with open(os.path.join(old_keep_ver, "foreign_mod.txt"), "wb") as fh:
                fh.write(b"keep")

            storage_root = os.path.join(tmp, "storage")
            cache_dir = os.path.join(storage_root, "cache_upscaled")
            os.makedirs(os.path.join(cache_dir, "attachments"), exist_ok=True)
            live_camo = "camo_keep_1024x1024.png"
            orphan_camo = "camo_drop_1024x1024.png"
            orphan_att = f"old_box_AM_{'1' * 12}_realesrgan_1024x1024.png"
            with open(os.path.join(cache_dir, live_camo), "wb") as fh:
                fh.write(b"123")
            with open(os.path.join(cache_dir, orphan_camo), "wb") as fh:
                fh.write(b"123456")
            with open(os.path.join(cache_dir, "attachments", orphan_att), "wb") as fh:
                fh.write(b"1234")

            cfg_path = os.path.join(tmp, "config.json")
            _write_json(cfg_path, {
                "game_dir": game_dir,
                "tanks": [],
                "include_camos": False,
                "paths": {"storage_root": storage_root, "custom_folders": False},
            })

            # The fake client lives in temp, so the host may treat the game as closed.
            with self._running_server(cfg_path, {"WOT_GIM_TEST_GAME_CLOSED": "1"}) as (_srv, port, token):
                # 1. GET /api/maintenance/stale-versions
                st_stale, stale_data = self._req(port, "GET", "/api/maintenance/stale-versions")
                self.assertEqual(st_stale, 200)
                versions = [g["version"] for g in stale_data["groups"]]
                self.assertEqual(versions, ["1.26.0.0", "1.27.0.0"])

                # 2. POST /api/maintenance/clean-stale-versions
                st_clean, clean_data = self._req(port, "POST", "/api/maintenance/clean-stale-versions", {}, token=token)
                self.assertEqual(st_clean, 200)
                self.assertEqual(len(clean_data["removed"]), 2)
                self.assertEqual(
                    [os.path.normcase(p) for p in clean_data["removed_dirs"]],
                    [os.path.normcase(old_empty_ver)],
                )
                self.assertEqual(clean_data["errors"], [])
                self.assertFalse(os.path.exists(old_empty_ver))
                self.assertTrue(os.path.isfile(os.path.join(old_keep_ver, "foreign_mod.txt")))

                # 3. GET /api/maintenance/unused-cache
                st_unused, unused_data = self._req(port, "GET", "/api/maintenance/unused-cache")
                self.assertEqual(st_unused, 200)
                self.assertEqual(unused_data["cache_dir"], os.path.abspath(cache_dir))
                self.assertEqual(unused_data["unused_count"], 3)
                self.assertEqual(unused_data["unused_bytes"], 13)
                self.assertEqual(unused_data["live_count"], 0)
                self.assertEqual(unused_data["live_bytes"], 0)

                # 4. POST /api/maintenance/prune-unused-cache
                _, before = self._req(port, "GET", "/api/storage")
                self.assertEqual(before["usage"]["cache_dir"]["used_bytes"], 13)
                st_prune, prune_data = self._req(port, "POST", "/api/maintenance/prune-unused-cache", {}, token=token)
                self.assertEqual(st_prune, 200)
                self.assertEqual(prune_data["removed_count"], 3)
                self.assertEqual(prune_data["removed_bytes"], 13)
                self.assertEqual(prune_data["errors"], [])
                _, after = self._req(port, "GET", "/api/storage")
                self.assertEqual(after["usage"]["cache_dir"]["used_bytes"], 0)
                self.assertFalse(os.path.exists(os.path.join(cache_dir, live_camo)))
                self.assertFalse(os.path.exists(os.path.join(cache_dir, orphan_camo)))
                self.assertFalse(os.path.exists(os.path.join(cache_dir, "attachments")))


if __name__ == "__main__":
    unittest.main()
