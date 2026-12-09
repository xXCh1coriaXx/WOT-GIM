"""Unit tests for backend performance caches and (path, mtime_ns, size) invalidation."""

import os
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(REPO_ROOT, "textures", "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import wot_common


class TestZipTocCache(unittest.TestCase):
    def setUp(self):
        wot_common.clear_zip_toc_cache()

    def tearDown(self):
        wot_common.clear_zip_toc_cache()

    def _make_zip(self, path: str, entries: dict[str, bytes]) -> None:
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as zf:
            for name, data in entries.items():
                zf.writestr(name, data)

    def test_cache_hit_and_invalidation_on_size_and_mtime_change(self):
        with tempfile.TemporaryDirectory() as td:
            pkg = os.path.join(td, "test.pkg")
            self._make_zip(pkg, {"a.txt": b"hello"})

            with mock.patch("wot_common.zipfile.ZipFile", wraps=zipfile.ZipFile) as zf_spy:
                toc1 = wot_common.get_zip_toc(pkg)
                toc2 = wot_common.get_zip_toc(pkg)
                self.assertIs(toc1, toc2)
                self.assertEqual(zf_spy.call_count, 1)
                self.assertIn("a.txt", toc1.nameset)

                # Mutate size by adding an entry
                self._make_zip(pkg, {"a.txt": b"hello", "b.txt": b"world"})
                zf_spy.reset_mock()
                toc3 = wot_common.get_zip_toc(pkg)
                self.assertIsNot(toc3, toc1)
                self.assertEqual(zf_spy.call_count, 1)
                self.assertIn("b.txt", toc3.nameset)

                # Mutate mtime_ns without changing size
                st = os.stat(pkg)
                os.utime(pkg, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
                toc4 = wot_common.get_zip_toc(pkg)
                self.assertIsNot(toc4, toc3)
                self.assertEqual(zf_spy.call_count, 2)


if __name__ == "__main__":
    unittest.main()
