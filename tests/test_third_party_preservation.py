"""End to end: every install, failed install, crash recovery and stock restore leaves other mods byte-identical."""

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shadows import profile_apply as spg
from textures.scripts import wot_common
from unified.core import deployer, publish
from unified.core.deployer import ClientDeploymentTarget

VERSION = "2.4.2.1"


def make_pkg(path: Path, meta_id: str, payload: bytes = b"data") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    wot_common.write_wotmod_stored(str(path), {"res/x.dds": payload}, meta={"id": meta_id})
    return path


class ThirdPartyPreservationCycleTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.game = root / "game"
        self.mods = self.game / "mods" / VERSION
        self.out = root / "out"
        self.out.mkdir()
        (self.game / "res" / "packages").mkdir(parents=True)
        (self.game / "res" / "packages" / "dummy.pkg").write_bytes(b"PK")
        (self.game / "paths.xml").write_text(
            f'<root><Paths><Path mask="*.wotmod">mods/{VERSION}</Path></Paths>'
            '<Packages><Package>res/packages/dummy.pkg</Package></Packages></root>', encoding="utf-8")
        (self.game / "version.xml").write_text(
            "<version.xml><version>v.2.4.2.1 #1011</version><meta><client>1</client><realm>EU</realm></meta></version.xml>",
            encoding="utf-8")
        # Everything below belongs to someone else.
        make_pkg(self.mods / "foreign.wotmod", "com.other.mod")
        make_pkg(self.mods / "wotgim_tank_t9.wotmod", "com.other.t9")  # uses a name we would generate
        make_pkg(self.mods / "author" / "nested.wotmod", "com.other.nested")
        (self.mods / "broken.wotmod").write_bytes(b"not a zip at all")
        (self.mods / "readme.txt").write_text("hello", encoding="utf-8")
        make_pkg(self.game / "mods" / "2.4.1.0" / "old_foreign.wotmod", "com.other.old")
        (self.game / "mods" / "notes.txt").write_text("keep", encoding="utf-8")
        self.foreign = self.hashes()
        self.enterContext(mock.patch.object(spg, "ensure_game_closed"))
        self.enterContext(mock.patch.object(spg, "is_wot_running", return_value=False))
        self.deployment = ClientDeploymentTarget.capture(str(self.game))

    def hashes(self):
        return {str(p.relative_to(self.game)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in self.game.rglob("*") if p.is_file()}

    def assertForeignIntact(self, step):
        now = self.hashes()
        self.assertEqual({k: now.get(k) for k in self.foreign}, self.foreign, step)
        txn = self.game / "mods" / publish.TXN_DIR_NAME
        backups = [p.name for p in txn.rglob("*.wotmod")] if txn.exists() else []
        self.assertFalse(set(backups) & {Path(k).name for k in self.foreign}, step)

    def package(self, name, meta_id, payload=b"ours"):
        return publish.Package(name, str(make_pkg(self.out / name, meta_id, payload)), publish.meta_owner(meta_id))

    def test_full_cycle(self):
        core = self.package(wot_common.CORE_WOTMOD, wot_common.CORE_META_ID)
        tank = self.package("wotgim_tank_t1.wotmod", wot_common.tank_meta_id("t1"))
        publish.publish(self.deployment, [core, tank])
        self.assertForeignIntact("install")
        self.assertTrue((self.mods / "wotgim_tank_t1.wotmod").is_file())

        clash = self.package("wotgim_tank_t9.wotmod", wot_common.tank_meta_id("t9"))
        with self.assertRaisesRegex(ValueError, "isn't a WOT G.I.M package"):
            publish.publish(self.deployment, [self.package("wotgim_tank_t2.wotmod", wot_common.tank_meta_id("t2")), clash])
        self.assertForeignIntact("refused install over a foreign package")
        self.assertFalse((self.mods / "wotgim_tank_t2.wotmod").exists())

        bad = self.package("wotgim_tank_t3.wotmod", wot_common.tank_meta_id("t3"))
        Path(bad.source).write_bytes(Path(bad.source).read_bytes()[:-25])
        with self.assertRaisesRegex(ValueError, "integrity check"):
            publish.publish(self.deployment, [self.package(wot_common.CORE_WOTMOD, wot_common.CORE_META_ID, b"v2"), bad])
        self.assertForeignIntact("failed install")

        txn = publish.PackageTransaction(self.deployment.mods_dir)
        txn.begin()
        txn.install(self.package("wotgim_tank_t1.wotmod", wot_common.tank_meta_id("t1"), b"v2"))
        txn.remove(wot_common.CORE_WOTMOD)
        publish.recover(self.deployment.mods_dir)  # as if the app died mid-install
        self.assertForeignIntact("crash recovery")
        self.assertTrue((self.mods / wot_common.CORE_WOTMOD).is_file())

        cfg = {"tanks": [{"key": "t1"}, {"key": "t9"}]}
        with mock.patch.object(spg, "restore_previous", return_value=[]):
            res = deployer.restore_stock(str(self.game), cfg, out_dir=str(self.out))
        self.assertForeignIntact("stock restore")
        self.assertEqual(sorted(res["removed_mods"]), sorted([wot_common.CORE_WOTMOD, "wotgim_tank_t1.wotmod"]))
        self.assertTrue(any("wotgim_tank_t9.wotmod" in e for e in res["errors"]))  # reported, not removed
        self.assertIsNone(publish.read_manifest(str(self.game)))
        self.assertFalse((self.game / "mods" / publish.TXN_DIR_NAME).exists())
        self.assertEqual(set(self.hashes()) - set(self.foreign) - {".shadow-port\\data_cache.json"}, set())


if __name__ == "__main__":
    unittest.main()
