import json
import sys
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
from unified import unified_core as core
from shadows import profile_apply as spg
from textures.scripts import wot_common


from unified.core import deployer as core_deployer, planner as core_planner  # noqa: E402

class DeploymentSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.game = Path(self.temp.name) / 'game'
        self.mods = self.game / 'mods' / '1'
        self.out = Path(self.temp.name) / 'out'
        self.mods.mkdir(parents=True)
        self.out.mkdir()
        client = {'valid': True, 'mods_dir': str(self.mods), 'version': '1'}
        for owner in (core_deployer, core_planner):
            self.enterContext(mock.patch.object(owner, 'detect_client_paths', return_value=client))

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
        with mock.patch.object(core_planner, 'core_archive_matches', return_value=True):
            plan = core.plan_sync(str(self.game), str(self.out), cfg)
            self.assertEqual(plan['superseded_remove'], [legacy.name])
            self.assertEqual(plan['cleanup_preserved'], sorted([str(foreign), str(camo)]))
            self.assertEqual(core.cleanup_sync_packages(str(self.mods), str(self.out), plan), [legacy.name])
            self.assertFalse(legacy.exists())
            self.assertFalse(legacy_copy.exists())
            self.assertTrue(foreign.exists())
            self.assertTrue(camo.exists())
            self.assertEqual(core.plan_sync(str(self.game), str(self.out), cfg)['total_actions'], 0)

    def test_switching_editions_keeps_the_full_apps_built_textures(self):
        app = Path(self.temp.name) / 'app'
        app.mkdir()
        built, installed = self.out / core.CAMOS_WOTMOD, self.mods / core.CAMOS_WOTMOD
        core.write_wotmod_stored(str(built), {'meta.xml': b'<root><id>local.tank4k.camos</id></root>'})
        installed.write_bytes(built.read_bytes())
        cfg = {'game_dir': str(self.game), 'replay_cam_enabled': False, 'tanks': []}

        def plan():
            return core.plan_sync(str(self.game), str(self.out), cfg)

        with mock.patch.object(core_planner.app_paths, 'APP_ROOT', str(app)), \
             mock.patch.object(core_planner, 'selected_camo_paths', return_value={'a.dds'}), \
             mock.patch.object(core_planner, 'resolve_camo_specs', return_value={}), \
             mock.patch.object(core_planner, 'camo_archive_matches', return_value=True):
            full = plan()
            self.assertEqual((full['camos_build'], full['camos_sync'], full['camos_remove']), (False, False, False))
            (app / 'EDITION').write_text('lite', encoding='ascii')
            core.cleanup_sync_packages(str(self.mods), str(self.out), plan())
            self.assertFalse(installed.exists())
            self.assertTrue(built.is_file())
            (app / 'EDITION').unlink()
            full = plan()  # the full app sees them missing from the game and copies them back
            self.assertEqual((full['camos_build'], full['camos_sync'], full['camos_remove']), (False, True, False))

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
        self.assertTrue(result['ok'], result['errors'])
        self.assertTrue(any('d3d11.dll' in note for note in result['notes']), result['notes'])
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
        self.assertTrue(result['ok'], result['errors'])
        self.assertIn(str(ini), result['notes'][0])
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
        try:
            from tests.test_unified import TestUnifiedWebGUI
        except ImportError:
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
             mock.patch.object(core_deployer, 'plan_sync', return_value={'core_build': True, 'attachments_error': ''}), \
             mock.patch.object(core_deployer, 'resolve_albedo_tank_specs', return_value={}), \
             mock.patch.object(core_deployer, 'build_unified_core_wotmod', side_effect=RuntimeError('build failed')), \
             mock.patch.object(core_deployer, 'apply_native_profile') as native, \
             mock.patch.object(core_deployer, 'publish') as publish:
            with self.assertRaisesRegex(RuntimeError, 'build failed'):
                core.apply_unified(str(self.game), cfg, str(self.out), apply_native=True)
        self.assertEqual(standalone.read_bytes(), b'working shader')
        native.assert_not_called()
        publish.assert_not_called()

    def test_cleanup_follows_core_publication_even_when_shadows_disabled(self):
        cfg = {'game_dir': str(self.game), 'tanks': [], 'include_camos': False,
               'shadows': {'dynamic_shadows': False}}
        core_path = self.out / core.CORE_WOTMOD
        retired = self.mods / 'zz_eu_dynamic_tank_shadows.wotmod'
        core.write_wotmod_stored(str(retired), {'res/old.txt': b'old'}, meta={'id': 'local.wotgim.shadows'})
        def build(*_args, **_kwargs):
            core.write_wotmod_stored(str(core_path), {'res/new.txt': b'new core'}, meta={'id': core.CORE_META_ID})
            return {'path': str(core_path)}
        deployment = mock.Mock(game_dir=str(self.game), mods_dir=str(self.mods))
        deployment.refresh_vehicle_data.return_value = False
        plan = {'core_build': True, 'core_sync': False, 'attachments_error': '', 'superseded_remove': [retired.name],
                'tanks_build': [], 'tanks_sync': [], 'tanks_remove': [], 'camos_build': False, 'camos_sync': False,
                'camos_remove': False, 'attachments_action': None}
        with mock.patch.object(core.ClientDeploymentTarget, 'capture', return_value=deployment), \
             mock.patch.object(core_deployer, 'plan_sync', return_value=plan), \
             mock.patch.object(core_deployer, 'resolve_albedo_tank_specs', return_value={}), \
             mock.patch.object(core_deployer, 'build_unified_core_wotmod', side_effect=build):
            res = core.apply_unified(str(self.game), cfg, str(self.out))
        self.assertEqual((self.mods / core.CORE_WOTMOD).read_bytes(), core_path.read_bytes())
        self.assertFalse(retired.exists())
        self.assertEqual(res['removed'], [retired.name])


class PackageNameValidationTests(unittest.TestCase):
    def test_only_plain_windows_wotmod_basenames_are_accepted(self):
        for name in ('wotgim_tank_t1.wotmod', 'My Tank (1).WOTMOD', 'a.b.wotmod'):
            self.assertEqual(wot_common.validate_wotmod_name(name), name)
        for name in ('', None, 3, '..\\x.wotmod', '../x.wotmod', 'sub/x.wotmod', 'C:x.wotmod', 'C:\\x.wotmod',
                     '\\\\server\\x.wotmod', 'x.wotmod:stream', 'x.wotmod::$DATA', 'CON.wotmod', 'nul.wotmod',
                     'com1.wotmod', 'LPT9 .wotmod', 'x.zip', '.wotmod', ' .wotmod', ' x.wotmod', 'x.wotmod ',
                     'a<b.wotmod', 'a|b.wotmod', 'a?.wotmod', 'a*.wotmod', 'a"b.wotmod', 'a\x01.wotmod',
                     'x' * 250 + '.wotmod'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                wot_common.validate_wotmod_name(name)

    def test_generated_and_custom_names_are_validated_and_legacy_names_normalized(self):
        self.assertEqual(wot_common.normalize_tank_wotmod('t1', None), 'wotgim_tank_t1.wotmod')
        self.assertEqual(wot_common.normalize_tank_wotmod('t1', 'T1_4K.wotmod'), 'wotgim_tank_t1.wotmod')
        self.assertEqual(wot_common.normalize_tank_wotmod('t1', 'custom.wotmod'), 'custom.wotmod')
        for key, raw in (('../t1', None), ('t1', '..\\evil.wotmod'), ('t1', 'C:\\evil.wotmod'), ('t1', ['x'])):
            with self.subTest(key=key, raw=raw), self.assertRaises(ValueError):
                wot_common.normalize_tank_wotmod(key, raw)

    def test_case_insensitive_duplicates_and_reserved_names_are_rejected(self):
        ok = wot_common.tank_package_names([{'key': 't1'}, {'key': 't2', 'wotmod': 'custom.wotmod', 'enabled': False}])
        self.assertEqual(ok, {'t1': 'wotgim_tank_t1.wotmod', 't2': 'custom.wotmod'})
        cases = (
            [{'vehicle_dir': 'GB59_Cruiser_Mk_IV', 'wotmod': core.CORE_WOTMOD}],
            [{'vehicle_dir': 'GB59_Cruiser_Mk_IV'}, {'key': 'cruiser_mk_iv', 'wotmod': 'custom.wotmod'}],
            [{'vehicle_dir': 'GB59_Cruiser_Mk_IV'}, {'key': 'other', 'wotmod': 'wotgim_tank_cruiser_mk_iv.wotmod'}],
            [{'key': 't1', 'wotmod': 'same.wotmod'}, {'key': 't2', 'wotmod': 'SAME.wotmod', 'enabled': False}],
            [{'key': 'T1'}, {'key': 't1'}],
            [{'key': 't1', 'wotmod': 'wotgim_tank_t2.wotmod'}, {'key': 't2'}],
            *([{'key': 't1', 'wotmod': name}] for name in (
                core.CORE_WOTMOD.upper(), core.CAMOS_WOTMOD, wot_common.STREAMING_WOTMOD, core.ATTACHMENT_WOTMOD,
                core.REPLAY_STUDIO_WOTMOD, wot_common.SUPERSEDED_WOTMODS[0])),
        )
        for tanks in cases:
            with self.subTest(tanks=tanks), self.assertRaises(ValueError):
                wot_common.tank_package_names(tanks)

    def test_invalid_config_is_rejected_on_load_save_and_build_without_touching_files(self):
        from textures.scripts import build_mod
        from textures.scripts import wot_discovery
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.json'
            bad = {'game_dir': tmp, 'tanks': [{'key': 't1', 'wotmod': '..\\..\\escape.wotmod',
                                               'nation': 'n', 'vehicle_dir': 'v'}]}
            with self.assertRaises(ValueError):
                wot_discovery.save_config(bad, str(path))
            self.assertEqual(list(Path(tmp).iterdir()), [])
            path.write_text(json.dumps(bad), encoding='utf-8')
            with self.assertRaises(ValueError):
                wot_discovery.load_config(str(path))
            with self.assertRaises(ValueError):
                build_mod.resolve_active_tank_specs(bad, tmp)
            with mock.patch.object(core_planner, 'detect_client_paths',
                                   return_value={'valid': True, 'mods_dir': tmp, 'version': '1'}), \
                 self.assertRaises(ValueError):
                core.plan_sync(tmp, tmp, bad)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ['config.json'])

    def test_settings_save_validation_rejects_package_collisions(self):
        from tests._rust_host import RustHostServer
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg_path.write_text('{"schema_version": 1, "game_dir": "", "tanks": []}', encoding="utf-8")
            with RustHostServer(cfg_path, data_dir=tmp) as host:
                _, cur, _ = host.request("GET", "/api/config")
                st, data, _ = host.request(
                    "POST",
                    "/api/config",
                    body={"config": {"game_dir": "", "tanks": [{"key": "t1", "wotmod": core.CORE_WOTMOD}]}, "revision": cur["revision"]},
                    auth=True,
                )
                self.assertEqual(st, 400)
                self.assertIn("WOT G.I.M uses it", data["error"])


class IndividualBuildInstallTests(unittest.TestCase):
    """Builds only write out_dir; the deploy step installs into a missing mods folder after the game check."""

    def setUp(self):
        from unified import worker
        from unified.core import publish
        self.worker = worker
        self.publish = publish
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.mods = tmp / 'game' / 'mods' / '9.9'
        self.out = tmp / 'out'
        self.out.mkdir()
        self.order = []
        self.deployment = mock.Mock(game_dir=str(tmp / 'game'), mods_dir=str(self.mods))
        self.deployment.require_current.side_effect = lambda **kw: self.order.append(('check', kw))
        self.deployment.refresh_vehicle_data.return_value = False
        self.enterContext(mock.patch.object(worker, '_runtime_paths', return_value={
            'out_dir': str(self.out), 'cache_dir': str(self.out)}))

    def built(self, name, meta_id):
        def build(**_kwargs):
            path = self.out / name
            core.write_wotmod_stored(str(path), {'res/a.dds': b'x'}, meta={'id': meta_id})
            self.order.append(('build', name))
            return str(path)
        return build

    def deploy(self, plan, specs=None):
        packages = self.publish.plan_packages(plan, str(self.out), specs or {})
        _label, target, fn, meta = self.publish.deploy_subjob(self.deployment, str(self.out), packages, depends_on=['x'])
        self.assertEqual((target, meta['depends_on']), ('deploy', ['x']))
        return fn(None, None)

    def test_single_tank_build_leaves_the_game_alone_and_deploy_creates_the_mods_folder(self):
        import threading
        from textures.scripts import build_mod
        from unified import unified_core
        spec = {'wotmod': 'wotgim_tank_t1.wotmod'}
        with mock.patch.object(unified_core, 'resolve_albedo_tank_specs', return_value={'t1': spec}), \
             mock.patch.object(build_mod, 'build_texture_wotmod',
                               side_effect=self.built(spec['wotmod'], wot_common.tank_meta_id('t1'))):
            ops = self.worker._build_runtime({'tanks': []}, self.deployment)
            ops['build_tank']('t1', None, threading.Event())
        self.assertFalse(self.mods.exists())
        self.assertNotIn(('check', {'game_closed': True}), self.order)
        self.deploy({'tanks_build': ['t1']}, {'t1': spec})
        self.assertTrue((self.mods / spec['wotmod']).is_file())
        self.assertIn(('check', {'game_closed': True}), self.order)
        manifest = self.publish.read_manifest(self.deployment.game_dir)
        self.assertEqual(list(manifest['packages']), [spec['wotmod']])

    def test_camouflage_build_installs_through_deploy(self):
        import threading
        from textures.scripts import build_mod, wot_discovery
        with mock.patch.object(wot_discovery, 'selected_camo_paths', return_value={'c'}), \
             mock.patch.object(wot_discovery, 'resolve_camo_specs', return_value=['spec']), \
             mock.patch.object(build_mod, 'build_camos_wotmod',
                               side_effect=self.built(core.CAMOS_WOTMOD, wot_common.CAMOS_META_ID)):
            ops = self.worker._build_runtime({'tanks': []}, self.deployment)
            ops['build_camos'](None, threading.Event())
        self.assertFalse(self.mods.exists())
        self.deploy({'camos_build': True})
        self.assertTrue((self.mods / core.CAMOS_WOTMOD).is_file())

    def test_running_game_stops_the_install_before_the_folder_is_created(self):
        spec = {'wotmod': 'wotgim_tank_t1.wotmod'}
        self.built(spec['wotmod'], wot_common.tank_meta_id('t1'))()
        def check(**kw):
            if kw.get('game_closed'):
                raise RuntimeError('Close World of Tanks')
        self.deployment.require_current.side_effect = check
        with self.assertRaisesRegex(RuntimeError, 'Close World of Tanks'):
            self.deploy({'tanks_build': ['t1']}, {'t1': spec})
        self.assertFalse(self.mods.exists())


if __name__ == '__main__':
    unittest.main()
