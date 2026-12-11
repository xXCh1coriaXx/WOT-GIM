"""Runs the JavaScript interface tests (tests/*.js) with Node."""

import glob
import os
import shutil
import subprocess
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _find_node():
    local = os.path.join(REPO, "tools", "node", "node.exe")
    if os.path.isfile(local):
        return local
    return shutil.which("node")


class JavaScriptUiTests(unittest.TestCase):
    def test_node_tests_pass(self):
        node = _find_node()
        if not node:
            self.skipTest("Node.js not found (tools/node/node.exe or PATH), so the JS tests did not run")
        files = sorted(glob.glob(os.path.join(REPO, "tests", "*.js")))
        result = subprocess.run([node, "--test", *files], cwd=REPO, capture_output=True,
                                text=True, timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
