import sys
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'unified'))
import unified_core as core
import shadow_patcher_gui as spg


class DeploymentSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.game = Path(self.temp.name) / 'game'
        self.mods = self.game / 'mods' / '1'
        self.out = Path(self.temp.name) / 'out'
        self.mods.mkdir(parents=True)
        self.out.mkdir()
        patcher = mock.patch.object(core, 'detect_client_paths', return_value={'valid': True, 'mods_dir': str(self.mods), 'version': '1'})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_running_preflight_preserves_everything(self):
        installed = self.mods / core.CORE_WOTMOD
        installed.write_bytes(b'owned')
        (self.out / core.CORE_WOTMOD).write_bytes(b'owned')
        with mock.patch.object(spg, 'is_wot_running', return_value=True):
            result = core.restore_stock(str(self.game), {}, str(self.out))
        self.assertFalse(result['ok'])
        self.assertEqual(installed.read_bytes(), b'owned')
        self.assertIn('running', result['errors'][0])

    def test_restore_preserves_unknown_and_removes_matching(self):
        (self.mods / core.CORE_WOTMOD).write_bytes(b'edited')
        (self.out / core.CORE_WOTMOD).write_bytes(b'original')
        (self.mods / core.CAMOS_WOTMOD).write_bytes(b'owned')
        (self.out / core.CAMOS_WOTMOD).write_bytes(b'owned')
        with mock.patch.object(spg, 'is_wot_running', return_value=False):
            result = core.restore_stock(str(self.game), {}, str(self.out))
        self.assertFalse(result['ok'])
        self.assertEqual((self.mods / core.CORE_WOTMOD).read_bytes(), b'edited')
        self.assertFalse((self.mods / core.CAMOS_WOTMOD).exists())
        self.assertTrue(result['errors'])

    def test_cli_stock_checks_ownership_in_configured_output(self):
        built = self.out / core.CORE_WOTMOD
        installed = self.mods / core.CORE_WOTMOD
        built.write_bytes(b'owned by the configured output')
        installed.write_bytes(built.read_bytes())
        cfg = {'game_dir': str(self.game), 'paths': {'custom_folders': True, 'out_dir': str(self.out)}}
        with mock.patch.object(sys, 'argv', ['unified_core.py', '--stock']), \
             mock.patch.object(core, 'ensure_unified_config', return_value=cfg), \
             mock.patch.object(spg, 'is_wot_running', return_value=False):
            core.main()
        self.assertFalse(installed.exists())
        self.assertTrue(built.is_file())

    def test_apply_cleanup_preserves_foreign_packages_and_removes_verified_legacy(self):
        legacy = self.mods / 'zz_eu_dynamic_tank_shadows.wotmod'
        legacy_copy = self.out / legacy.name
        core.write_wotmod_stored(str(legacy), {'res/shader.fxo': b'legacy'})
        legacy_copy.write_bytes(legacy.read_bytes())
        foreign = self.mods / 'disabled_tank.wotmod'
        core.write_wotmod_stored(str(foreign), {'meta.xml': b'<root><id>example.custom</id></root>'})
        (self.out / foreign.name).write_bytes(foreign.read_bytes())
        camo = self.mods / core.CAMOS_WOTMOD
        camo.write_bytes(b'unknown')
        current = self.out / core.CORE_WOTMOD
        current.write_bytes(b'current')
        (self.mods / current.name).write_bytes(current.read_bytes())
        cfg = {'game_dir': str(self.game), 'include_camos': False, 'replay_cam_enabled': False,
               'tanks': [{'key': 'disabled', 'enabled': False, 'wotmod': foreign.name}]}
        with mock.patch.object(core, 'core_archive_matches', return_value=True):
            plan = core.plan_sync(str(self.game), str(self.out), cfg)
            self.assertEqual(plan['superseded_remove'], [legacy.name])
            self.assertEqual(plan['cleanup_preserved'], sorted([str(foreign), str(camo)]))
            self.assertEqual(core.cleanup_sync_packages(str(self.mods), str(self.out), plan), [legacy.name])
            self.assertFalse(legacy.exists())
            self.assertFalse(legacy_copy.exists())
            self.assertTrue(foreign.exists())
            self.assertTrue(camo.exists())
            self.assertEqual(core.plan_sync(str(self.game), str(self.out), cfg)['total_actions'], 0)

    def test_apply_cleanup_rechecks_ownership_after_planning(self):
        camo = self.mods / core.CAMOS_WOTMOD
        core.write_wotmod_stored(str(camo), {'meta.xml': b'<root><id>local.tank4k.camos</id></root>'})
        cfg = {'game_dir': str(self.game), 'include_camos': False, 'replay_cam_enabled': False, 'tanks': []}
        plan = core.plan_sync(str(self.game), str(self.out), cfg)
        self.assertTrue(plan['camos_remove'])
        external = self.out / 'external.wotmod'
        camo.replace(external)
        try:
            camo.symlink_to(external)
        except OSError:
            self.skipTest('Creating symlinks requires local permissions')
        self.assertEqual(core.cleanup_sync_packages(str(self.mods), str(self.out), plan), [])
        self.assertTrue(camo.is_symlink())
        self.assertTrue(external.is_file())
        self.assertIn(str(camo), core.plan_sync(str(self.game), str(self.out), cfg)['cleanup_preserved'])

    def test_previous_profile_restore_reports_stock_unverified(self):
        snapshot = self.game / spg.PROFILE_STATE / 'previous.zip'
        snapshot.parent.mkdir(parents=True)
        snapshot.write_bytes(b'fixture')
        with mock.patch.object(spg, 'is_wot_running', return_value=False), \
             mock.patch.object(spg, 'restore_previous', return_value=['Restored previous configuration.']):
            result = core.restore_stock(str(self.game), {}, str(self.out))
        self.assertFalse(result['ok'])
        self.assertIn('stock state is not verified', result['errors'][0])
        self.assertEqual(result['native_logs'], ['Restored previous configuration.'])

    def test_previous_stock_snapshot_is_verified(self):
        snapshot = self.game / spg.PROFILE_STATE / 'previous.zip'
        snapshot.parent.mkdir(parents=True)
        snapshot.write_bytes(b'fixture')
        exe = self.game / 'win64' / 'WorldOfTanks.exe'
        exe.parent.mkdir()
        exe.write_bytes(b'fixture')
        with mock.patch.object(spg, 'is_wot_running', return_value=False), \
             mock.patch.object(spg, 'inspect_exe_binary'), \
             mock.patch.object(spg, 'restore_previous', return_value=['Restored previous configuration.']), \
             mock.patch.object(spg, '_file_sha256', return_value=spg.STOCK_EXE_SHA256), \
             mock.patch.object(spg, 'inspect_engine_config', return_value={'state': 'STOCK'}), \
             mock.patch.object(spg, 'inspect_streaming_config', return_value={'state': 'STOCK'}):
            result = core.restore_stock(str(self.game), {}, str(self.out))
        self.assertTrue(result['ok'], result['errors'])

    def test_previous_stock_snapshot_preserves_unverified_proxy(self):
        snapshot = self.game / spg.PROFILE_STATE / 'previous.zip'
        snapshot.parent.mkdir(parents=True)
        snapshot.write_bytes(b'fixture')
        win64 = self.game / 'win64'
        win64.mkdir()
        (win64 / 'WorldOfTanks.exe').write_bytes(b'fixture')
        proxy = win64 / 'd3d11.dll'
        proxy.write_bytes(b'external')
        with mock.patch.object(spg, 'is_wot_running', return_value=False), \
             mock.patch.object(spg, 'inspect_exe_binary'), \
             mock.patch.object(spg, 'restore_previous', return_value=[]), \
             mock.patch.object(spg, '_file_sha256', return_value=spg.STOCK_EXE_SHA256), \
             mock.patch.object(spg, 'proxy_artifact_status', return_value=(False, False)), \
             mock.patch.object(spg, 'inspect_engine_config', return_value={'state': 'STOCK'}), \
             mock.patch.object(spg, 'inspect_streaming_config', return_value={'state': 'STOCK'}):
            result = core.restore_stock(str(self.game), {}, str(self.out))
        self.assertFalse(result['ok'])
        self.assertTrue(any('d3d11.dll remains' in error for error in result['errors']), result['errors'])
        self.assertEqual(proxy.read_bytes(), b'external')

    def _proxy_only_snapshot_client(self):
        """A client whose previous.zip holds only a legacy proxy DLL, with a patched EXE."""
        snapshot = self.game / spg.PROFILE_STATE / 'previous.zip'
        snapshot.parent.mkdir(parents=True)
        snapshot.write_bytes(b'fixture')
        win64 = self.game / 'win64'
        win64.mkdir()
        exe = win64 / 'WorldOfTanks.exe'
        exe.write_bytes(b'patched')
        (win64 / 'd3d11.dll').write_bytes(b'current proxy')
        (win64 / 'eu_shadow_proxy.ini').write_bytes(b'settings')

        def skip_legacy_proxy(client):
            # What restore_previous does for this snapshot: the legacy DLL is skipped,
            # so the proxy and its ini are removed and the EXE is left untouched.
            (client / 'win64' / 'd3d11.dll').unlink()
            (client / 'win64' / 'eu_shadow_proxy.ini').unlink()
            return ['Restored previous configuration.', "Skipped the previous build's Direct3D proxy."]

        return exe, skip_legacy_proxy

    def test_proxy_only_snapshot_still_restores_stock_exe(self):
        exe, skip_legacy_proxy = self._proxy_only_snapshot_client()

        def write_stock(staged):
            self.assertNotEqual(staged, exe)
            staged.write_bytes(b'verified stock')
            return 'Restored WorldOfTanks.exe to exact stock bytes'

        with mock.patch.object(spg, 'is_wot_running', return_value=False), \
             mock.patch.object(spg, 'ensure_game_closed'), \
             mock.patch.object(spg, 'restore_previous', side_effect=skip_legacy_proxy), \
             mock.patch.object(spg, 'inspect_exe_binary', return_value=mock.Mock(state='PATCHED')), \
             mock.patch.object(spg, 'restore_stock_exe', side_effect=write_stock), \
             mock.patch.object(spg, 'STOCK_EXE_SHA256', sha256(b'verified stock').hexdigest()), \
             mock.patch.object(spg, 'inspect_engine_config', return_value={'state': 'STOCK'}), \
             mock.patch.object(spg, 'inspect_streaming_config', return_value={'state': 'STOCK'}):
            result = core.restore_stock(str(self.game), {}, str(self.out))
        self.assertTrue(result['ok'], result['errors'])
        self.assertEqual(exe.read_bytes(), b'verified stock')
        self.assertEqual(sorted(p.name for p in exe.parent.iterdir()), ['WorldOfTanks.exe'])
        self.assertIn('Restored WorldOfTanks.exe to exact stock bytes', result['native_logs'])

    def test_proxy_only_snapshot_reports_unrestorable_exe(self):
        exe, skip_legacy_proxy = self._proxy_only_snapshot_client()
        with mock.patch.object(spg, 'is_wot_running', return_value=False), \
             mock.patch.object(spg, 'ensure_game_closed'), \
             mock.patch.object(spg, 'restore_previous', side_effect=skip_legacy_proxy), \
             mock.patch.object(spg, 'inspect_exe_binary', return_value=mock.Mock(state='PATCHED')), \
             mock.patch.object(spg, 'restore_stock_exe', side_effect=RuntimeError('unknown executable')), \
             mock.patch.object(spg, 'inspect_engine_config', return_value={'state': 'STOCK'}), \
             mock.patch.object(spg, 'inspect_streaming_config', return_value={'state': 'STOCK'}):
            result = core.restore_stock(str(self.game), {}, str(self.out))
        self.assertFalse(result['ok'])
        self.assertEqual(exe.read_bytes(), b'patched')
        self.assertEqual(sorted(p.name for p in exe.parent.iterdir()), ['WorldOfTanks.exe'])
        joined = ' | '.join(result['errors'])
        self.assertIn('unknown executable', joined)
        self.assertIn('executable is not the verified stock build', joined)

    def test_native_fallback_only_removes_verified_proxy_artifacts(self):
        win64 = self.game / 'win64'
        win64.mkdir()
        proxy = win64 / 'd3d11.dll'
        ini = win64 / 'eu_shadow_proxy.ini'
        proxy.write_bytes(b'known proxy')
        ini.write_bytes(b'custom settings')
        with mock.patch.object(spg, 'is_wot_running', return_value=False), \
             mock.patch.object(spg, 'proxy_artifact_status', return_value=(True, True)):
            result = core.restore_stock(str(self.game), {}, str(self.out))
        self.assertFalse(result['ok'])
        self.assertFalse(proxy.exists())
        self.assertEqual(ini.read_bytes(), b'custom settings')

    def test_exe_fallback_preserves_live_file_when_staged_hash_fails(self):
        win64 = self.game / 'win64'
        win64.mkdir()
        exe = win64 / 'WorldOfTanks.exe'
        exe.write_bytes(b'patched')

        def incorrect_restore(staged):
            self.assertNotEqual(staged, exe)
            staged.write_bytes(b'wrong replacement')

        with mock.patch.object(spg, 'is_wot_running', return_value=False), \
             mock.patch.object(spg, 'inspect_exe_binary', return_value=mock.Mock(state='PATCHED')), \
             mock.patch.object(spg, 'restore_stock_exe', side_effect=incorrect_restore), \
             mock.patch.object(spg, 'STOCK_EXE_SHA256', sha256(b'verified stock').hexdigest()):
            result = core.restore_stock(str(self.game), {}, str(self.out))
        self.assertFalse(result['ok'])
        self.assertEqual(exe.read_bytes(), b'patched')
        self.assertEqual(list(win64.iterdir()), [exe])

    def test_native_apply_keeps_core_and_only_excludes_matching_copy(self):
        installed = self.mods / core.CORE_WOTMOD
        installed.write_bytes(b'owned')
        (self.out / core.CORE_WOTMOD).write_bytes(b'owned')
        def apply(*args, **kwargs):
            self.assertEqual(installed.read_bytes(), b'owned')
            self.assertEqual(kwargs['excluded_conflict'][0], installed)
            return []
        with mock.patch.object(spg, 'apply_profile', side_effect=apply):
            core.apply_native_profile(str(self.game), {'shadows': {'exe_shadow_patch': True}}, str(self.out))
        installed.write_bytes(b'external')
        with mock.patch.object(spg, 'apply_profile', return_value=[]) as apply:
            core.apply_native_profile(str(self.game), {'shadows': {'exe_shadow_patch': True}}, str(self.out))
        self.assertIsNone(apply.call_args.kwargs['excluded_conflict'])

    def test_lock_rejects_shared_output(self):
        with core.mutation_lock(str(self.game), str(self.out)):
            with self.assertRaisesRegex(RuntimeError, 'Another WOT'):
                with core.mutation_lock(str(self.game / 'other'), str(self.out)):
                    pass

    def test_disabling_offsets_only_patch_invokes_profile_restore(self):
        exe = self.game / spg.EXE_REL_PATH
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_bytes(b"fixture")
        with mock.patch.object(spg, 'inspect_exe_binary', return_value=mock.Mock(state='SHADOWS_ONLY')), \
             mock.patch.object(spg, 'apply_profile', return_value=[]) as apply:
            core.apply_native_profile(str(self.game), {'shadows': {}}, str(self.out))
        self.assertFalse(apply.call_args.args[2].universal_shadow_patch)

    def test_core_cancel_keeps_previous_archive(self):
        import threading
        from test_unified import TestUnifiedWebGUI
        game, _ = TestUnifiedWebGUI()._make_synthetic_client(Path(self.temp.name) / 'synthetic')
        cfg = {'game_dir': str(game), 'profile': 'stock', 'tanks': [],
               'shadows': {'dynamic_shadows': False, 'soft_scenery_shadows': False, 'water_effects': False, 'terrain_visuals': False}}
        previous = self.out / core.CORE_WOTMOD
        previous.write_bytes(b'previous')
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(core.BuildCancelled):
            core.build_unified_core_wotmod(str(game), cfg, str(self.out), cancel_event=cancel)
        self.assertEqual(previous.read_bytes(), b'previous')

    def test_core_failure_preserves_standalone_shader_and_skips_native(self):
        standalone = self.mods / 'zz_eu_dynamic_tank_shadows.wotmod'
        standalone.write_bytes(b'working shader')
        deployment = mock.Mock()
        cfg = {'game_dir': str(self.game), 'tanks': [], 'include_camos': False,
               'shadows': {'dynamic_shadows': True}}
        with mock.patch.object(core.ClientDeploymentTarget, 'capture', return_value=deployment), \
             mock.patch.object(core, 'plan_sync', return_value={'core_build': True, 'attachments_error': ''}), \
             mock.patch.object(core, 'resolve_albedo_tank_specs', return_value={}), \
             mock.patch.object(core, 'build_unified_core_wotmod', side_effect=RuntimeError('build failed')), \
             mock.patch.object(core, 'apply_native_profile') as native, \
             mock.patch.object(core, 'cleanup_sync_packages') as cleanup:
            with self.assertRaisesRegex(RuntimeError, 'build failed'):
                core.apply_unified(str(self.game), cfg, str(self.out), apply_native=True)
        self.assertEqual(standalone.read_bytes(), b'working shader')
        native.assert_not_called()
        cleanup.assert_not_called()

    def test_cleanup_follows_core_publication_even_when_shadows_disabled(self):
        cfg = {'game_dir': str(self.game), 'tanks': [], 'include_camos': False,
               'shadows': {'dynamic_shadows': False}}
        core_path = self.out / core.CORE_WOTMOD
        def build(*_args, **_kwargs):
            core_path.write_bytes(b'new core')
            return {'path': str(core_path)}
        def cleanup(*_args):
            self.assertEqual((self.mods / core.CORE_WOTMOD).read_bytes(), b'new core')
            raise RuntimeError('cleanup reached')
        with mock.patch.object(core.ClientDeploymentTarget, 'capture', return_value=mock.Mock()), \
             mock.patch.object(core, 'plan_sync', return_value={'core_build': True, 'core_sync': False, 'attachments_error': ''}), \
             mock.patch.object(core, 'resolve_albedo_tank_specs', return_value={}), \
             mock.patch.object(core, 'build_unified_core_wotmod', side_effect=build), \
             mock.patch.object(core, 'cleanup_sync_packages', side_effect=cleanup):
            with self.assertRaisesRegex(RuntimeError, 'cleanup reached'):
                core.apply_unified(str(self.game), cfg, str(self.out))


if __name__ == '__main__':
    unittest.main()
