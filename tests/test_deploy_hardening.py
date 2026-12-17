import json
import os
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
from unified import unified_core as core
from tests._rust_host import RustHostServer


def make_wotmod(path: Path, meta_id=None):
    with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_STORED) as zf:
        zf.writestr('res/x.txt', 'x')
        if meta_id:
            zf.writestr('meta.xml', f'<root><id>{meta_id}</id></root>')


from unified.core import deployer as core_deployer  # noqa: E402

class FrameProtectionTests(unittest.TestCase):
    def test_end_headers_adds_frame_protection(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg_path.write_text(json.dumps({"schema_version": 1, "game_dir": tmp, "tanks": []}), encoding="utf-8")
            with RustHostServer(cfg_path, data_dir=tmp) as host:
                st, _body, hdrs = host.request("GET", "/api/session")
                self.assertEqual(st, 200)
                self.assertEqual(hdrs.get("x-frame-options"), "DENY")
                self.assertEqual(hdrs.get("content-security-policy"), "frame-ancestors 'none'")


class AtomicCopyTests(unittest.TestCase):
    def test_fsync_before_replace_and_sweep(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            src = tmp / 'a.wotmod'
            src.write_bytes(b'data')
            order = []
            real_fsync, real_replace = os.fsync, os.replace
            with mock.patch('os.fsync', side_effect=lambda fd: (order.append('fsync'), real_fsync(fd))[1]), \
                 mock.patch('os.replace', side_effect=lambda a, b: (order.append('replace'), real_replace(a, b))[1]):
                core.atomic_copy(str(src), str(tmp / 'dst' / 'a.wotmod'))
            self.assertEqual(order, ['fsync', 'replace'])
            old, new, other = tmp / '.sync_old.tmp', tmp / '.sync_new.tmp', tmp / 'keep.tmp'
            for f in (old, new, other):
                f.write_bytes(b'x')
            past = time.time() - 7200
            os.utime(old, (past, past))
            os.utime(other, (past, past))
            self.assertEqual(core.sweep_stale_sync_temps(str(tmp)), ['.sync_old.tmp'])
            self.assertFalse(old.exists())
            self.assertTrue(new.exists() and other.exists())


class StaleVersionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.game = Path(self.temp.name) / 'game'
        self.mods = self.game / 'mods'
        self.cur = self.mods / '2.0'
        self.cur.mkdir(parents=True)
        patcher = mock.patch.object(core_deployer, 'detect_client_paths',
                                    return_value={'valid': True, 'mods_dir': str(self.cur), 'version': '2.0'})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_lists_and_cleans_only_owned(self):
        old = self.mods / '1.0'
        old.mkdir()
        make_wotmod(old / core.CORE_WOTMOD, 'local.wotunified.v1.core')
        make_wotmod(old / 'foo_4k.wotmod', 'local.tank4k.foo')          # orphan by meta id
        make_wotmod(old / 'zz_shadows_300m.wotmod')                      # superseded, no meta
        make_wotmod(old / 'camos_4k.wotmod', 'someone.else')            # known name, foreign id
        make_wotmod(old / 'other_mod.wotmod', 'foreign.mod')
        (old / 'readme.txt').write_text('hi')
        gone = self.mods / '0.9'
        gone.mkdir()
        make_wotmod(gone / 'maps_albedo.wotmod', 'local.wotgim.maps')
        make_wotmod(self.cur / core.CORE_WOTMOD, 'local.wotunified.v1.core')

        groups = core.stale_version_packages(str(self.game), {})
        by_ver = {g['version']: g for g in groups}
        self.assertEqual(set(by_ver), {'1.0', '0.9'})
        self.assertEqual(sorted(by_ver['1.0']['files']),
                         sorted([core.CORE_WOTMOD, 'foo_4k.wotmod', 'zz_shadows_300m.wotmod']))

        dry = core.clean_stale_version_packages(str(self.game), {}, dry_run=True)
        self.assertEqual(len(dry['removed']), 4)
        self.assertTrue((old / core.CORE_WOTMOD).exists())

        from shadows import profile_apply as spg
        with mock.patch.object(spg, 'ensure_game_closed'):
            res = core.clean_stale_version_packages(str(self.game), {}, dry_run=False)
        self.assertEqual(res['errors'], [])
        self.assertTrue((old / 'readme.txt').exists())       # folder kept
        self.assertTrue((old / 'other_mod.wotmod').exists())
        self.assertTrue((old / 'camos_4k.wotmod').exists())
        self.assertFalse(gone.exists())                       # emptied -> removed
        self.assertTrue((self.cur / core.CORE_WOTMOD).exists())


class RestoreOwnershipTests(unittest.TestCase):
    def test_restore_accepts_tank_meta_id(self):
        from shadows import profile_apply as spg
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp) / 'game'
            mods = game / 'mods' / '1'
            out = Path(tmp) / 'out'
            mods.mkdir(parents=True)
            out.mkdir()
            make_wotmod(mods / 'abc_4k.wotmod', 'local.tank4k.abc')   # no matching local copy
            make_wotmod(mods / 'foreign.wotmod', 'x.y')
            with mock.patch.object(core_deployer, 'detect_client_paths',
                                   return_value={'valid': True, 'mods_dir': str(mods), 'version': '1'}), \
                 mock.patch.object(spg, 'is_wot_running', return_value=False):
                res = core.restore_stock(str(game), {'tanks': [{'key': 'abc'}]}, str(out))
            self.assertIn('abc_4k.wotmod', res['removed_mods'])
            self.assertFalse((mods / 'abc_4k.wotmod').exists())
            self.assertTrue((mods / 'foreign.wotmod').exists())


class ApplyOrderTests(unittest.TestCase):
    def test_native_runs_after_packages(self):
        import inspect
        from unified.core import publish
        src = inspect.getsource(publish.publish)
        self.assertGreater(src.index('native_logs = native()'), src.index('txn.install('))
        self.assertGreater(src.index('native_logs = native()'), src.index('txn.remove('))


if __name__ == '__main__':
    unittest.main()
