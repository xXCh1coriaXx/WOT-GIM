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


if __name__ == '__main__':
    unittest.main()
