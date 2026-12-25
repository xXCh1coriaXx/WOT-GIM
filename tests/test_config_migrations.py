"""Tests for configuration schema migrations (v0 -> v1), one-time backups, and Rust/Python parity."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from unified.core.errors import ConfigVersionError
from unified.core.migrations import backup_config_file, load_and_migrate_config, migrate_config_dict
from unified.core.schema import CURRENT_SCHEMA_VERSION
from tests._rust_host import RustHostServer


class ConfigMigrationTests(unittest.TestCase):
    def test_competing_backup_published_during_flush_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "config.json"
            src.write_bytes(b"second")
            backup = src.with_name("config.v0.bak.json")
            sync = os.fsync

            def competing_writer(fd):
                sync(fd)
                backup.write_bytes(b"first")

            with mock.patch("os.fsync", side_effect=competing_writer):
                self.assertEqual(backup_config_file(str(src), 0), str(backup))
            self.assertEqual(backup.read_bytes(), b"first")
            self.assertEqual(set(src.parent.iterdir()), {backup, src})

    def test_directory_is_not_a_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "config.json"
            src.write_bytes(b"{}")
            src.with_name("config.v0.bak.json").mkdir()
            with self.assertRaises(OSError):
                load_and_migrate_config(str(src))
            self.assertEqual(src.read_bytes(), b"{}")

    def test_v0_migrates_to_v1_with_one_time_backup_and_preserves_omitted_camos(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            v0 = {
                "game_dir": "C:\\Games\\WoT",
                "use_npu": True,
                "compute_mode": "npu+cpu",
                "mark_badges": True,
                "shadows": {"dynamic_shadows": False},
                "tanks": [{"key": "cruiser_iv", "nation": "british", "vehicle_dir": "GB01_Cruiser_Mk_IV", "wotmod": "cruiser_iv_4k.wotmod"}],
            }
            cfg_path.write_text(json.dumps(v0), encoding="utf-8")

            migrated = load_and_migrate_config(str(cfg_path))
            self.assertEqual(migrated["schema_version"], CURRENT_SCHEMA_VERSION)
            self.assertEqual(migrated["compute_mode"], "cpu")
            self.assertNotIn("use_npu", migrated)
            self.assertNotIn("mark_badges", migrated)
            self.assertNotIn("camo_textures", migrated)
            self.assertEqual(migrated["shadows"]["screen_space_reflections"], False)
            self.assertEqual(migrated["tanks"][0]["wotmod"], "wotgim_tank_cruiser_iv.wotmod")

            bak = Path(tmp) / "config.v0.bak.json"
            self.assertTrue(bak.is_file())
            bak_raw = json.loads(bak.read_text(encoding="utf-8"))
            self.assertNotIn("schema_version", bak_raw)

            # Second load is idempotent and does not overwrite the backup
            bak.write_text('{"sentinel": true}', encoding="utf-8")
            migrated2 = load_and_migrate_config(str(cfg_path))
            self.assertEqual(migrated2, migrated)
            self.assertEqual(bak.read_text(encoding="utf-8"), '{"sentinel": true}')

    def test_future_schema_version_rejected_by_python_and_rust(self):
        with self.assertRaises(ConfigVersionError) as ctx:
            migrate_config_dict({"schema_version": 999})
        self.assertEqual(ctx.exception.code, "config_version_unsupported")

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg_path.write_text(json.dumps({"schema_version": 999, "game_dir": tmp, "tanks": []}), encoding="utf-8")
            with RustHostServer(cfg_path, data_dir=tmp) as host:
                status, data, _ = host.request("GET", "/api/config")
                self.assertEqual(status, 422)
                self.assertEqual(data["code"], "config_version_unsupported")

    def test_rust_and_python_canonical_config_and_revision_parity(self):
        import hashlib

        v0 = {
            "game_dir": "C:\\Games\\WoT",
            "profile": "enthusiast",
            "compute_mode": "cpu",
            "shadows": {"dynamic_shadows": False, "exe_shadow_patch": True, "extend_shadow_detail": True},
            "tanks": [{"key": "cruiser_iv", "nation": "british", "vehicle_dir": "GB01_Cruiser_Mk_IV"}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            rust_dir = Path(tmp) / "rust"
            py_dir = Path(tmp) / "py"
            rust_dir.mkdir()
            py_dir.mkdir()
            rust_cfg = rust_dir / "config.json"
            py_cfg = py_dir / "config.json"
            raw = json.dumps(v0)
            rust_cfg.write_text(raw, encoding="utf-8")
            py_cfg.write_text(raw, encoding="utf-8")

            py_loaded = load_and_migrate_config(str(py_cfg))
            py_canonical = json.dumps(py_loaded, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
            py_rev = hashlib.sha256(py_canonical.encode("utf-8")).hexdigest()

            with RustHostServer(rust_cfg, data_dir=str(rust_dir)) as host:
                status, data, _ = host.request("GET", "/api/config")
                self.assertEqual(status, 200)
                self.assertTrue((rust_dir / "config.v0.bak.json").is_file())
                self.assertEqual(data["config"], py_loaded)
                self.assertEqual(data["revision"], py_rev)
