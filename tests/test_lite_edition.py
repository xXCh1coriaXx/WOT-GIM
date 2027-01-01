"""WOT G.I.M Lite: no garage and no texture upscaling, decided by the EDITION file."""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from textures.scripts import app_paths
from unified import setup_assistant
from unified.core import planner

CONFIG = {"game_dir": "", "tanks": [{"key": "a"}], "include_camos": True, "attachment_ids": [1], "shadows": {"x": True}}


class LiteEditionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        patch = mock.patch.object(app_paths, "APP_ROOT", self.root)
        patch.start()
        self.addCleanup(patch.stop)

    def mark(self, edition):
        with open(os.path.join(self.root, "EDITION"), "w", encoding="ascii") as fh:
            fh.write(edition + "\n")

    def test_without_the_marker_it_is_the_full_app(self):
        self.assertFalse(app_paths.is_lite())
        self.assertIs(app_paths.edition_config(CONFIG), CONFIG)
        self.mark("full")
        self.assertFalse(app_paths.is_lite())

    def test_lite_ignores_the_tank_list_but_keeps_it(self):
        self.mark("lite")
        cfg = app_paths.edition_config(CONFIG)
        self.assertEqual((cfg["tanks"], cfg["include_camos"], cfg["attachment_ids"]), ([], False, []))
        self.assertEqual(cfg["shadows"], CONFIG["shadows"])
        self.assertEqual(CONFIG["tanks"], [{"key": "a"}])

    def test_lite_setup_check_has_no_upscaling_rows(self):
        self.mark("lite")
        ids = {item["id"] for item in setup_assistant.assess(dict(CONFIG))["items"]}
        self.assertIn("game", ids)
        self.assertFalse(ids & {"tools", "directml", "vcredist", "models", "disk"}, ids)

    def test_lite_plans_no_texture_packages(self):
        self.mark("lite")
        with mock.patch.object(planner, "_plan_sync_impl") as impl:
            planner.plan_sync("game", "out", CONFIG)
        self.assertEqual(impl.call_args.args[2]["tanks"], [])


if __name__ == "__main__":
    unittest.main()
