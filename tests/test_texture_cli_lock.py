import sys
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'unified'))
import unified_core as core
import build_mod
from wot_lock import mutation_lock


class TextureCliLockTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.game = str(Path(self.temp.name) / 'game')
        self.out = str(Path(self.temp.name) / 'output')

    def test_lock_excludes_another_process(self):
        command = (
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "from wot_lock import mutation_lock; "
            "lock = mutation_lock(sys.argv[2], sys.argv[3]); lock.__enter__()"
        )
        with core.mutation_lock(self.game, self.out):
            child = subprocess.run([sys.executable, '-c', command, str(ROOT / 'textures' / 'scripts'),
                                    self.game + '-other', self.out], capture_output=True, text=True)
        self.assertNotEqual(child.returncode, 0)
        self.assertIn('Another WOT', child.stderr)

    def test_patch_sync_refuses_shared_output_before_mutation(self):
        args = ['build_mod.py', '--patch-sync', '--game-dir', self.game, '--out-dir', self.out]
        with mutation_lock(self.game + '-other', self.out), \
             mock.patch.object(sys, 'argv', args), \
             mock.patch.object(build_mod, 'load_config', return_value={}), \
             mock.patch.object(build_mod, 'patch_sync') as sync:
            with self.assertRaisesRegex(RuntimeError, 'Another WOT'):
                build_mod.main()
        sync.assert_not_called()

    def test_no_sync_build_holds_shared_lock_and_does_not_copy(self):
        args = ['build_mod.py', '--streaming', '--no-sync', '--game-dir', self.game, '--out-dir', self.out]
        def build(**kwargs):
            with self.assertRaisesRegex(RuntimeError, 'Another WOT'):
                with core.mutation_lock(self.game, self.out + '-other'):
                    pass
        with mock.patch.object(sys, 'argv', args), \
             mock.patch.object(build_mod, 'detect_client_paths', return_value={'mods_dir': 'fixture'}), \
             mock.patch.object(build_mod, 'resolve_active_tank_specs', return_value={}), \
             mock.patch.object(build_mod, 'clean_legacy_wotmods'), \
             mock.patch.object(build_mod, 'build_streaming_wotmod', side_effect=build), \
             mock.patch.object(build_mod, '_sync_wotmod') as sync:
            build_mod.main()
        self.assertTrue(sync.call_args.args[3])

    def test_patch_sync_with_no_sync_is_rejected_before_any_mutation(self):
        args = ['build_mod.py', '--patch-sync', '--no-sync', '--game-dir', self.game, '--out-dir', self.out]
        with mock.patch.object(sys, 'argv', args), \
             mock.patch.object(build_mod, 'mutation_lock') as lock, \
             mock.patch.object(build_mod, 'load_config') as load, \
             mock.patch.object(build_mod, 'patch_sync') as sync, \
             mock.patch('sys.stderr'):
            with self.assertRaises(SystemExit) as raised:
                build_mod.main()
        self.assertEqual(raised.exception.code, 2)
        for called in (lock, load, sync):
            called.assert_not_called()
        self.assertFalse(Path(self.game).exists() or Path(self.out).exists())

    def test_patch_sync_stops_at_a_foreign_package_before_building(self):
        mods = Path(self.game) / 'mods' / '1'
        mods.mkdir(parents=True)
        foreign = mods / build_mod.STREAMING_WOTMOD
        build_mod.write_wotmod_stored(str(foreign), {'res/a.xml': b'x'}, meta={'id': 'someone.else'})
        before = foreign.read_bytes()
        with mock.patch.object(build_mod, 'detect_client_paths',
                               return_value={'valid': True, 'mods_dir': str(mods), 'version': '1'}), \
             mock.patch.object(build_mod, '_ensure_game_closed') as closed, \
             mock.patch.object(build_mod, 'build_streaming_wotmod') as build:
            with self.assertRaisesRegex(ValueError, 'Another mod already uses'):
                build_mod.patch_sync(self.game, {'tanks': [], 'include_camos': False}, self.out)
        build.assert_not_called()
        closed.assert_not_called()
        self.assertEqual(foreign.read_bytes(), before)
        self.assertFalse(Path(self.out).exists())

    def test_cli_checks_the_game_is_closed_before_each_install(self):
        args = ['build_mod.py', '--streaming', '--game-dir', self.game, '--out-dir', self.out]
        order = []
        with mock.patch.object(sys, 'argv', args), \
             mock.patch.object(build_mod, 'detect_client_paths', return_value={'mods_dir': 'fixture'}), \
             mock.patch.object(build_mod, 'resolve_active_tank_specs', return_value={}), \
             mock.patch.object(build_mod, 'build_streaming_wotmod'), \
             mock.patch.object(build_mod, '_ensure_game_closed', side_effect=lambda: order.append('closed')), \
             mock.patch.object(build_mod, '_sync_wotmod', side_effect=lambda *a, **k: order.append(k['meta_id'])):
            build_mod.main()
        self.assertEqual(order, ['closed', build_mod.STREAMING_META_ID])


if __name__ == '__main__':
    unittest.main()
