"""client_manifest.json is the one place a client update is made; everything built from it must follow it."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shadows import build as shadows_build
from shadows import exe_patches
from shadows.proxy import build_proxy
from unified.core import recipe
from unified.core.config import REPO_ROOT

MANIFEST = Path(REPO_ROOT) / "client_manifest.json"


class ClientManifestTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(MANIFEST.read_text("utf-8"))

    def test_committed_proxy_header_matches_the_manifest(self):
        committed = (Path(REPO_ROOT) / "shadows/proxy/generated_manifest.h").read_text("ascii").replace("\r\n", "\n")
        self.assertEqual(committed, build_proxy.manifest_header(self.data),
                         "Run shadows/proxy/build_proxy.py after editing client_manifest.json")

    def test_client_facts_come_from_the_manifest(self):
        self.assertEqual(exe_patches.STOCK_EXE_SHA256, self.data["STOCK_EXE_SHA256"])
        self.assertEqual(exe_patches.CLIENT_VERSION, self.data["CLIENT_VERSION"])
        self.assertEqual((shadows_build.CLIENT_VERSION, shadows_build.CLIENT_BUILD, shadows_build.MOD_DIRECTORY),
                         (self.data["CLIENT_VERSION"], self.data["CLIENT_BUILD"], self.data["MOD_DIRECTORY"]))

    def test_new_stock_shader_hashes_change_the_core_signature(self):
        """A manifest update for a new client forces a core rebuild, even if the settings stay the same."""
        with tempfile.TemporaryDirectory() as tmp:
            root, game = Path(tmp) / "repo", Path(tmp) / "game"
            root.mkdir()
            game.mkdir()
            shutil.copyfile(MANIFEST, root / "client_manifest.json")
            config = {"shadows": {"dynamic_shadows": True, "particle_optimization": True, "wet_tank_shading": True}}

            def signature():
                with mock.patch.object(recipe, "REPO_ROOT", str(root)), \
                     mock.patch.object(shadows_build, "check_client"):
                    return recipe._core_config_signature(str(game), config)

            before = signature()
            self.assertEqual(signature(), before)
            for key in ("fxo_sha256", "particle_sha256", "wet_tank_sha256"):
                changed = json.loads((root / "client_manifest.json").read_text("utf-8"))
                changed[key][0] = "0" * 64
                (root / "client_manifest.json").write_text(json.dumps(changed), "utf-8")
                self.assertNotEqual(signature(), before, key)
                shutil.copyfile(MANIFEST, root / "client_manifest.json")


if __name__ == "__main__":
    unittest.main()
