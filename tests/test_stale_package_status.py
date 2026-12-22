"""The app's status must not report a package with an outdated signature as current."""

import json
import shutil
import tempfile
import unittest
import zipfile
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path

from _rust_host import RustHostServer


class TestStalePackageStatus(unittest.TestCase):
    def test_wrong_signatures_need_a_build(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        game, out = root / "wot", root / "out"
        mods = game / "mods" / "2.4.2.2"
        for directory in (game / "res" / "packages", out, mods):
            directory.mkdir(parents=True)
        (game / "res" / "packages" / "misc.pkg").write_bytes(b"")
        (game / "version.xml").write_text(
            "<version.xml><version> v.2.4.2.2 #1018 </version></version.xml>", encoding="utf-8"
        )
        for name, meta_id, kind in (
            ("zzz_wotgim_core.wotmod", "local.wotgim.core", "core"),
            ("wotgim_camera_studio.wotmod", "local.wotgim.camera_studio", "studio"),
        ):
            with zipfile.ZipFile(out / name, "w") as archive:
                archive.writestr(
                    "meta.xml", f"<root><id>{meta_id}</id><description>[{kind}-sig:stale]</description></root>"
                )
            shutil.copy(out / name, mods / name)
        config = root / "config.json"
        config.write_text(json.dumps({
            "game_dir": str(game),
            "tanks": [],
            "include_camos": False,
            "paths": {
                "custom_folders": True,
                "out_dir": str(out),
                "cache_dir": str(root / "cache"),
                "ov_cache_dir": str(root / "ov"),
            },
        }), encoding="utf-8")
        host = RustHostServer(config, data_dir=root, game_dir=game).start()
        self.addCleanup(host.stop)

        def get(path):
            with closing(HTTPConnection("127.0.0.1", host.port, timeout=60)) as conn:
                conn.request("GET", path, headers={"X-Session-Token": host.token})
                return json.loads(conn.getresponse().read())

        status = get("/api/status?diagnostics=0")
        self.assertTrue(status["sync_plan"]["core_build"])
        self.assertFalse(status["core"]["synced"])
        self.assertEqual(status["sync_plan"]["replay_studio_action"], "build")
        self.assertEqual(get("/api/replay-lab")["studio"]["action"], "build")


if __name__ == "__main__":
    unittest.main()
