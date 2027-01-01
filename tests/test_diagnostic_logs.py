"""The Diagnostic logs switch: one setting drives both native DLLs' LogLevel and the status check."""

import tempfile
import unittest
from pathlib import Path

from shadows import profile_apply as spg
from shadows.proxy_config import ProxySettings, load_ini, save_ini
from unified import verify_unified as vu
from unified.core.config import DEFAULT_SHADOWS_CONFIG


class DiagnosticLogsTests(unittest.TestCase):
    def test_default_keeps_logging_on(self):
        self.assertIs(DEFAULT_SHADOWS_CONFIG["diagnostic_logs"], True)

    @unittest.skipUnless(spg.DIST_CPU_OPT_INI.is_file(), "needs a built CPU optimizer")
    def test_cpu_ini_log_level_rewrite(self):
        raw = spg.DIST_CPU_OPT_INI.read_bytes()
        off = spg.cpu_opt_ini_with_log_level(raw, 0)
        self.assertIn(b"LogLevel=0", off)
        self.assertEqual(off.replace(b"LogLevel=0", b"LogLevel=1"), raw)  # nothing else changes
        self.assertEqual(spg.cpu_opt_ini_with_log_level(raw, 1), raw)
        with self.assertRaises(ValueError):
            spg.cpu_opt_ini_with_log_level(b"[CpuOpt]\nEnabled=1\n", 0)

    @unittest.skipUnless(spg.DIST_CPU_OPT_INI.is_file(), "needs a built CPU optimizer")
    def test_cpu_ini_pipeline_hash_rewrite(self):
        raw = spg.DIST_CPU_OPT_INI.read_bytes()
        on = spg.cpu_opt_ini_with_log_level(raw, 1, True)
        self.assertNotEqual(on, raw)
        self.assertEqual(on.replace(b"\nPipelineHashOpt=1", b"\nPipelineHashOpt=0"), raw)  # nothing else changes
        self.assertEqual(spg.cpu_opt_ini_with_log_level(on, 1), raw)
        old = b"[CpuOpt]\nLogLevel=1\n"
        self.assertEqual(spg.cpu_opt_ini_with_log_level(old, 1), old)
        with self.assertRaises(ValueError):
            spg.cpu_opt_ini_with_log_level(old, 1, True)

    def test_proxy_ini_round_trip_and_status_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            ini = Path(tmp) / "eu_shadow_proxy.ini"
            save_ini(ini, ProxySettings(universal_atlas=True, log_level=0))
            level = load_ini(ini).log_level
        self.assertEqual(level, 0)
        self.assertTrue(vu._logs_match(level, {"diagnostic_logs": False}))
        self.assertFalse(vu._logs_match(level, {}))  # missing key means on
        self.assertTrue(vu._logs_match(2, {"diagnostic_logs": True}))

    @unittest.skipUnless(spg.DIST_CPU_OPT_INI.is_file(), "needs a built CPU optimizer")
    def test_cpu_ini_status_reads_log_level(self):
        with tempfile.TemporaryDirectory() as tmp:
            ini = Path(tmp) / "wot_cpu_opt.ini"
            self.assertEqual(vu._cpu_opt_ini(ini)[1], 1)
            ini.write_bytes(spg.cpu_opt_ini_with_log_level(spg.DIST_CPU_OPT_INI.read_bytes(), 0))
            self.assertEqual(vu._cpu_opt_ini(ini)[1], 0)


if __name__ == "__main__":
    unittest.main()
