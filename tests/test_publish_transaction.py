"""Package validation, the install transaction, rollback and crash recovery (unified.core.publish)."""

import json
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from textures.scripts import wot_common
from textures.scripts.dds_pipeline import BuildCancelled
from unified.core import publish

TANK = "local.tank4k.t1"


def make_pkg(path: Path, meta_id: str = TANK, payload: bytes = b"data") -> Path:
    wot_common.write_wotmod_stored(str(path), {"res/a.dds": payload}, meta={"id": meta_id})
    return path


class FakeDeployment:
    def __init__(self, game: Path, mods: Path):
        self.game_dir, self.mods_dir = str(game), str(mods)
        self.calls = []
        self.game_open = False

    def require_current(self, *, game_closed=False):
        if game_closed and self.game_open:
            raise RuntimeError("Close World of Tanks")

    def remember_vehicle_data(self):
        self.calls.append("remember")

    def refresh_vehicle_data(self, force=False):
        self.calls.append(("refresh", force))
        return False


class ValidateArchiveTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def zip_with(self, members, compression=zipfile.ZIP_STORED) -> str:
        path = self.dir / "x.wotmod"
        with zipfile.ZipFile(path, "w", compression=compression) as zf:
            for name, data in members:
                zf.writestr(name, data)
        return str(path)

    def assertRejected(self, path, pattern):
        with self.assertRaisesRegex(ValueError, pattern):
            wot_common.validate_wotmod_archive(path)

    def test_built_package_passes(self):
        wot_common.validate_wotmod_archive(str(make_pkg(self.dir / "ok.wotmod")))

    def test_rejects_what_the_game_or_our_rules_cannot_use(self):
        self.assertRejected(self.zip_with([("meta.xml", "<root/>"), ("res/a", "x")], zipfile.ZIP_DEFLATED), "compressed")
        self.assertRejected(self.zip_with([("meta.xml", "<root/>"), ("res/A", "x"), ("res/a", "y")]), "duplicate")
        self.assertRejected(self.zip_with([("meta.xml", "<root/>"), ("res/../evil", "x")]), "unsafe")
        self.assertRejected(self.zip_with([("meta.xml", "<root/>"), ("C:/evil", "x")]), "unsafe")
        self.assertRejected(self.zip_with([("res/a", "x")]), "meta.xml is missing")

    def test_rejects_corrupt_and_truncated_files(self):
        path = make_pkg(self.dir / "crc.wotmod", payload=b"A" * 4096)
        raw = bytearray(path.read_bytes())
        raw[raw.index(b"A" * 64) + 10] ^= 0xFF
        path.write_bytes(bytes(raw))
        self.assertRejected(str(path), "CRC")
        cut = make_pkg(self.dir / "cut.wotmod")
        cut.write_bytes(cut.read_bytes()[:-30])
        self.assertRejected(str(cut), "unreadable")


class TransactionTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.game = root / "game"
        self.mods = self.game / "mods" / "1.0"
        self.mods.mkdir(parents=True)
        self.out = root / "out"
        self.out.mkdir()
        self.deployment = FakeDeployment(self.game, self.mods)
        self.foreign = self.mods / "someone_else.wotmod"
        make_pkg(self.foreign, "com.other.mod")
        self.foreign_bytes = self.foreign.read_bytes()

    def pkg(self, name="t1.wotmod", meta_id=TANK, payload=b"new"):
        return publish.Package(name, str(make_pkg(self.out / name, meta_id, payload)), publish.meta_owner(meta_id))

    def snapshot(self):
        return {p.name: p.read_bytes() for p in self.mods.iterdir()}

    def assertNoLeftovers(self):
        self.assertFalse((self.game / "mods" / publish.TXN_DIR_NAME).exists())
        self.assertEqual([p.name for p in self.mods.iterdir() if p.name.endswith(".tmp")], [])
        self.assertEqual(self.foreign.read_bytes(), self.foreign_bytes)

    def test_publish_installs_replaces_removes_and_records_the_manifest(self):
        make_pkg(self.mods / "t1.wotmod", payload=b"old")
        make_pkg(self.mods / "gone.wotmod", "local.tank4k.gone")
        res = publish.publish(self.deployment, [self.pkg()], ["gone.wotmod"])
        self.assertEqual(res["installed"], ["t1.wotmod"])
        self.assertEqual(res["removed"], ["gone.wotmod"])
        self.assertEqual((self.mods / "t1.wotmod").read_bytes(), (self.out / "t1.wotmod").read_bytes())
        self.assertFalse((self.mods / "gone.wotmod").exists())
        self.assertEqual(self.deployment.calls, ["remember", ("refresh", False)])
        manifest = publish.read_manifest(str(self.game))
        self.assertEqual(manifest["mods_folder"], "1.0")
        self.assertEqual(manifest["packages"]["t1.wotmod"]["owner"], TANK)
        self.assertNoLeftovers()

    def test_failure_part_way_restores_every_earlier_step(self):
        make_pkg(self.mods / "t1.wotmod", payload=b"old")
        make_pkg(self.mods / "gone.wotmod", "local.tank4k.gone")
        before = self.snapshot()
        bad = self.pkg("t2.wotmod", "local.tank4k.t2")
        Path(bad.source).write_bytes(Path(bad.source).read_bytes()[:-40])
        with self.assertRaisesRegex(ValueError, "integrity check"):
            publish.publish(self.deployment, [self.pkg(), self.pkg("t3.wotmod", "local.tank4k.t3"), bad], ["gone.wotmod"])
        self.assertEqual(self.snapshot(), before)
        self.assertIn(("refresh", False), self.deployment.calls)  # cache re-checked after rollback
        self.assertNoLeftovers()

    def test_native_failure_rolls_the_packages_back(self):
        before = self.snapshot()
        def native():
            raise RuntimeError("profile failed")
        with self.assertRaisesRegex(RuntimeError, "profile failed"):
            publish.publish(self.deployment, [self.pkg()], native=native)
        self.assertEqual(self.snapshot(), before)
        self.assertNoLeftovers()

    def test_cancel_before_native_rolls_back(self):
        before = self.snapshot()
        cancel = threading.Event()
        def native():
            raise AssertionError("native must not run after cancel")
        packages = [self.pkg()]
        original = publish.PackageTransaction.install
        def install_then_cancel(txn, package, cancel_event=None):
            original(txn, package, cancel_event)
            cancel.set()
        with mock.patch.object(publish.PackageTransaction, "install", install_then_cancel):
            with self.assertRaises(BuildCancelled):
                publish.publish(self.deployment, packages, native=native, cancel_event=cancel)
        self.assertEqual(self.snapshot(), before)

    def test_foreign_file_with_our_name_is_never_replaced(self):
        make_pkg(self.mods / "t1.wotmod", "com.other.t1")
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "isn't a WOT G.I.M package"):
            publish.publish(self.deployment, [self.pkg()])
        self.assertEqual(self.snapshot(), before)
        self.assertNoLeftovers()

    def test_running_game_changes_nothing(self):
        self.deployment.game_open = True
        before = self.snapshot()
        with self.assertRaisesRegex(RuntimeError, "Close World of Tanks"):
            publish.publish(self.deployment, [self.pkg()])
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.game / "mods" / publish.TXN_DIR_NAME).exists())

    def test_crash_after_some_steps_is_rolled_back_by_recover(self):
        make_pkg(self.mods / "t1.wotmod", payload=b"old")
        make_pkg(self.mods / "gone.wotmod", "local.tank4k.gone")
        before = self.snapshot()
        txn = publish.PackageTransaction(str(self.mods))
        txn.begin()
        txn.install(self.pkg())
        txn.install(self.pkg("t2.wotmod", "local.tank4k.t2"))
        txn.remove("gone.wotmod")
        # process dies here: no commit, no rollback
        self.assertIsNotNone(publish.interrupted_install(str(self.game)))
        logs = publish.recover(str(self.mods))
        self.assertIn("restored 3 package(s)", logs[0])
        self.assertEqual(self.snapshot(), before)
        self.assertIsNone(publish.interrupted_install(str(self.game)))
        self.assertNoLeftovers()
        self.assertEqual(publish.recover(str(self.mods)), [])

    def test_crash_between_backup_and_replace_restores_the_backup(self):
        make_pkg(self.mods / "t1.wotmod", payload=b"old")
        old = (self.mods / "t1.wotmod").read_bytes()
        txn = publish.PackageTransaction(str(self.mods))
        txn.begin()
        txn.steps.append({"kind": "install", "name": "t1.wotmod", "backup": True})
        txn._write_journal()
        (self.mods / "t1.wotmod").replace(txn.backup_dir / "t1.wotmod")
        publish.recover(str(self.mods))
        self.assertEqual((self.mods / "t1.wotmod").read_bytes(), old)

    def test_recover_uses_the_recorded_folder_after_a_game_update(self):
        make_pkg(self.mods / "t1.wotmod", payload=b"old")
        before = self.snapshot()
        txn = publish.PackageTransaction(str(self.mods))
        txn.begin()
        txn.install(self.pkg())
        new_version = self.game / "mods" / "1.1"
        new_version.mkdir()
        publish.recover(str(new_version))
        self.assertEqual(self.snapshot(), before)

    def test_unreadable_journal_stops_and_keeps_backups(self):
        root = self.game / "mods" / publish.TXN_DIR_NAME
        (root / "x").mkdir(parents=True)
        (root / "x" / "t1.wotmod").write_bytes(b"backup")
        (root / publish.JOURNAL_NAME).write_text("{broken", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "can't be read"):
            publish.recover(str(self.mods))
        self.assertTrue((root / "x" / "t1.wotmod").is_file())
        with self.assertRaisesRegex(RuntimeError, "can't be read"):
            publish.publish(self.deployment, [self.pkg()])

    def test_rollback_never_deletes_a_file_that_is_not_ours(self):
        txn = publish.PackageTransaction(str(self.mods))
        txn.begin()
        txn.steps.append({"kind": "install", "name": "t9.wotmod", "backup": False})
        txn._write_journal()
        make_pkg(self.mods / "t9.wotmod", "com.other.t9")  # someone else's file appeared there
        with self.assertRaisesRegex(RuntimeError, "isn't ours"):
            publish.recover(str(self.mods))
        self.assertTrue((self.mods / "t9.wotmod").is_file())
        journal = json.loads((self.game / "mods" / publish.TXN_DIR_NAME / publish.JOURNAL_NAME).read_text())
        self.assertEqual(journal["steps"][0]["name"], "t9.wotmod")

    def test_recovery_keeps_replacement_and_backup_until_conflict_clears(self):
        target = self.mods / "t1.wotmod"
        make_pkg(target, payload=b"old")
        original = target.read_bytes()
        txn = publish.PackageTransaction(str(self.mods))
        txn.begin()
        txn.install(self.pkg())
        for owner in ("com.other.mod", TANK):
            make_pkg(target, owner, payload=b"someone else's change")
            other = target.read_bytes()
            with self.assertRaises(RuntimeError):
                publish.recover(str(self.mods))
            self.assertEqual(target.read_bytes(), other)
            self.assertEqual((txn.backup_dir / target.name).read_bytes(), original)
        target.rename(self.out / "kept.wotmod")
        publish.recover(str(self.mods))
        self.assertEqual(target.read_bytes(), original)
        self.assertNoLeftovers()

    def test_retry_after_partial_recovery_leaves_restored_original_alone(self):
        make_pkg(self.mods / "t1.wotmod", payload=b"old")
        before = self.snapshot()
        txn = publish.PackageTransaction(str(self.mods))
        txn.begin()
        txn.install(self.pkg())
        txn.install(self.pkg(payload=b"second"))
        txn.install(self.pkg(name="t2.wotmod"))
        conflict = self.mods / "t2.wotmod"
        make_pkg(conflict, "com.other.mod")
        with self.assertRaises(RuntimeError):
            publish.recover(str(self.mods))
        conflict.rename(self.out / "other.wotmod")
        self.assertEqual(self.snapshot(), before)
        publish.recover(str(self.mods))
        self.assertEqual(self.snapshot(), before)
        self.assertNoLeftovers()

    def test_legacy_journal_with_backup_preserves_foreign_file(self):
        target = self.mods / "t1.wotmod"
        make_pkg(target, payload=b"old")
        txn = publish.PackageTransaction(str(self.mods))
        txn.begin()
        txn.install(self.pkg())
        txn.steps[0].pop("sha256", None)
        txn._write_journal()
        make_pkg(target, "com.other.mod")
        with self.assertRaises(RuntimeError):
            publish.recover(str(self.mods))
        self.assertFalse(publish.is_ours(str(target)))
        self.assertTrue((txn.backup_dir / target.name).exists())

    def test_intermediate_backup_is_not_an_original(self):
        before = self.snapshot()
        txn = publish.PackageTransaction(str(self.mods))
        txn.begin()
        txn.install(self.pkg())
        txn.install(self.pkg(payload=b"second"))
        publish.recover(str(self.mods))
        self.assertEqual(self.snapshot(), before)
        self.assertNoLeftovers()

    def test_crash_before_second_replace_accepts_first_install(self):
        make_pkg(self.mods / "t1.wotmod", payload=b"old")
        before = self.snapshot()
        txn = publish.PackageTransaction(str(self.mods))
        txn.begin()
        txn.install(self.pkg())
        txn.steps.append({"kind": "install", "name": "t1.wotmod", "backup": False, "sha256": "0" * 64})
        txn._write_journal()
        publish.recover(str(self.mods))
        self.assertEqual(self.snapshot(), before)
        self.assertNoLeftovers()

    def test_repeated_steps_on_one_name_still_roll_back_to_the_original(self):
        make_pkg(self.mods / "t1.wotmod", payload=b"old")
        before = self.snapshot()
        for steps in (("install", "install"), ("install", "remove"), ("remove", "install")):
            txn = publish.PackageTransaction(str(self.mods))
            txn.begin()
            for kind in steps:
                txn.install(self.pkg(payload=kind.encode())) if kind == "install" else txn.remove("t1.wotmod")
            txn.rollback()
            self.assertEqual(self.snapshot(), before, steps)
        self.assertNoLeftovers()

    def test_staged_copy_left_by_a_killed_install_is_swept(self):
        (self.mods / ".sync_abc.tmp").write_bytes(b"half a package")
        publish.publish(self.deployment, [self.pkg()])
        self.assertNoLeftovers()

    def test_orphan_backup_folder_from_a_crash_after_commit_is_swept(self):
        orphan = self.game / "mods" / publish.TXN_DIR_NAME / "20261217-000000-dead"
        orphan.mkdir(parents=True)
        (orphan / "t1.wotmod").write_bytes(b"old")
        publish.publish(self.deployment, [self.pkg()])
        self.assertNoLeftovers()


class VerifyInstalledTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.game = root / "game"
        self.mods = self.game / "mods" / "1.0"
        self.mods.mkdir(parents=True)
        self.version("v.1.0 #1", "100")
        source = make_pkg(root / "t1.wotmod")
        self.deployment = FakeDeployment(self.game, self.mods)
        publish.publish(self.deployment, [publish.Package("t1.wotmod", str(source), publish.meta_owner(TANK))])

    def version(self, version, build):
        (self.game / "version.xml").write_text(
            f"<version.xml><version>{version}</version><meta><client>{build}</client><realm>EU</realm></meta></version.xml>",
            encoding="utf-8")

    def check(self, mods=None):
        from textures.scripts.verify_mod import clear_sha256_cache
        clear_sha256_cache()
        return publish.verify_installed(str(self.game), str(mods or self.mods))

    def test_fresh_install_matches(self):
        res = self.check()
        self.assertTrue(res["ok"], res)
        self.assertIn("1 installed package(s) match", res["detail"])

    def test_missing_and_damaged_packages_are_reported(self):
        (self.mods / "t1.wotmod").write_bytes(b"x" * (self.mods / "t1.wotmod").stat().st_size)
        self.assertIn("changed or damaged", self.check()["detail"])
        (self.mods / "t1.wotmod").unlink()
        self.assertIn("missing from the game", self.check()["detail"])

    def test_game_update_is_detected(self):
        self.version("v.1.1 #2", "200")
        res = self.check()
        self.assertFalse(res["ok"])
        self.assertTrue(res["game_updated"])
        self.assertIn("v.1.0 #1 -> v.1.1 #2", res["detail"])
        moved = self.game / "mods" / "1.1"
        moved.mkdir()
        self.assertIn("now loads mods from 1.1", self.check(moved)["detail"])

    def test_interrupted_install_is_reported(self):
        txn = publish.PackageTransaction(str(self.mods))
        txn.begin()
        res = self.check()
        self.assertFalse(res["ok"])
        self.assertIn("interrupted", res["detail"])

    def test_no_record_is_not_a_failure(self):
        (self.game / publish.MANIFEST_REL).unlink()
        res = self.check()
        self.assertTrue(res["ok"])
        self.assertIn("No install record", res["detail"])


if __name__ == "__main__":
    unittest.main()
