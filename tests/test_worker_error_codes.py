import unittest

from unified import worker
from unified.core.errors import PackageError


class ErrorCodeTests(unittest.TestCase):
    def test_failures_keep_their_kind(self):
        self.assertEqual(worker._error_code(PermissionError("in use")), "io_error")
        self.assertEqual(worker._error_code(PackageError("bad")), "package_error")
        self.assertEqual(worker._error_code(RuntimeError("World of Tanks is running. Close the game.")), "game_running")
        self.assertEqual(worker._error_code(RuntimeError("Could not check whether World of Tanks is running")), "runtime_error")

    def test_mixed_failures_fall_back_to_the_general_code(self):
        self.assertEqual(worker._failure_code({"codes": ["io_error", "io_error"]}), "io_error")
        self.assertEqual(worker._failure_code({"codes": ["io_error", "package_error"]}), "runtime_error")


if __name__ == "__main__":
    unittest.main()
