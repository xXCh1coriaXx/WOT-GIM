"""Regression checks for the package boundary, core rebuild inputs, and host consolidation."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from textures.scripts import wot_common
from unified import unified_core, worker
from unified.core import recipe

REPO_ROOT = Path(__file__).resolve().parents[1]


class ArchitectureTests(unittest.TestCase):
    def test_import_identity(self):
        for module in (wot_common, unified_core, worker):
            self.assertEqual([name for name, value in tuple(sys.modules.items())
                              if getattr(value, "__file__", None) == module.__file__], [module.__name__])

    def test_core_fingerprint_excludes_orchestration(self):
        with tempfile.TemporaryDirectory() as game:
            with patch.object(recipe, "_core_source", return_value="same") as read:
                signature = recipe._core_config_signature(game, {})
            sources = {Path(c.args[0]).name for c in read.call_args_list}
            self.assertIn("core_recipe.py", sources)
            self.assertFalse({"unified_core.py", "planner.py", "deployer.py", "storage.py",
                              "worker.py", "wot_discovery.py"} & sources)
            with patch.object(recipe, "_core_source", side_effect=lambda path, *args:
                              "changed" if Path(path).name == "core_recipe.py" else "same"):
                self.assertNotEqual(signature, recipe._core_config_signature(game, {}))

    def test_legacy_python_web_and_tk_hosts_removed(self):
        for rel in (
            "unified/web_gui.py",
            "unified/tray_gui.py",
            "unified/web",
            "shadows/legacy_tk_gui.py",
            "shadows/shadow_patcher_gui.py",
        ):
            self.assertFalse((REPO_ROOT / rel).exists(), f"{rel} should have been removed")
