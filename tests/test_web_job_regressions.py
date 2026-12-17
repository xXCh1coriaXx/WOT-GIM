import threading
import time
import unittest
from textures.scripts import wot_common as core_names
from unittest import mock

from unified.web_gui import JobManager
from unified.web import jobs, shadows_api


class JobManagerRegressionTests(unittest.TestCase):
    def wait_done(self, manager):
        deadline = time.monotonic() + 5
        while manager.is_running() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertFalse(manager.is_running())

    def test_failed_prerequisite_skips_deployment(self):
        manager = JobManager(max_parallel=2)
        deployed = []
        def fail(_progress, _cancel):
            raise RuntimeError('build failed')
        jobs = [('build', 'map:a', fail),
                ('deploy', 'deploy', lambda *_: deployed.append(True), {'depends_on': ['map:a']})]
        self.assertTrue(manager.start('batch', lambda *_: None, subjobs=jobs))
        self.wait_done(manager)
        self.assertEqual([j['status'] for j in manager.snapshot()], ['error', 'skipped'])
        self.assertFalse(deployed)
        self.assertFalse(manager.state()['last_outcome']['ok'])

    def test_last_outcome_tells_failed_from_cancelled_and_clears_on_next_run(self):
        manager = JobManager(max_parallel=1)
        def fail(_progress, _cancel):
            raise RuntimeError('Disk is full')
        self.assertTrue(manager.start('apply', fail))
        self.wait_done(manager)
        failed = manager.state()['last_outcome']
        self.assertEqual((failed['ok'], failed['message']), (False, 'Disk is full'))
        self.assertNotIn('cancelled', failed)

        started = threading.Event()
        def wait_for_cancel(_progress, cancel_event):
            started.set()
            cancel_event.wait(5)
            raise RuntimeError('stopped')
        self.assertTrue(manager.start('apply', wait_for_cancel))
        self.assertIsNone(manager.state()['last_outcome'])
        self.assertTrue(started.wait(2))
        self.assertTrue(manager.cancel())
        self.wait_done(manager)
        cancelled = manager.state()['last_outcome']
        self.assertEqual((cancelled['ok'], cancelled['cancelled']), (False, True))

        self.assertTrue(manager.start('apply', lambda *_: None))
        self.wait_done(manager)
        self.assertTrue(manager.state()['last_outcome']['ok'])

    def test_exclusive_barrier_prevents_overtaking(self):
        manager = JobManager(max_parallel=2)
        started = threading.Event()
        release = threading.Event()
        events = []
        def first(*_):
            started.set()
            release.wait(5)
        def barrier(*_):
            events.append('barrier')
        def later(*_):
            events.append('later')
        jobs = [('first', 'a', first), ('barrier', 'b', barrier, {'exclusive': True}), ('later', 'c', later)]
        self.assertTrue(manager.start('batch', lambda *_: None, subjobs=jobs))
        self.assertTrue(started.wait(2))
        time.sleep(.05)
        self.assertEqual(events, [])
        release.set()
        self.wait_done(manager)
        self.assertEqual(events, ['barrier', 'later'])

    def test_cache_refresh_result_survives_later_subjobs(self):
        manager = JobManager(max_parallel=1)
        subjobs = [
            ("Refresh", "data_cache", lambda *_: {"data_cache_refreshed": True}),
            ("Other work", "other", lambda *_: None),
        ]
        self.assertTrue(manager.start("Apply", subjobs=subjobs))
        self.wait_done(manager)
        self.assertTrue(manager.state()["last_outcome"]["data_cache_refreshed"])

    def test_overflow_disconnect_and_shutdown_admission(self):
        manager = JobManager(max_parallel=1)
        subscriber = manager.subscribe()
        for _ in range(257):
            manager.emit('log', {'line': 'x'})
        self.assertIsNone(subscriber.get_nowait())
        manager.shutdown()
        self.assertFalse(manager.start('late', lambda *_: None))

    def apply_plan(self, **overrides):
        cfg = {"game_dir": "client"}
        deployment = mock.Mock(game_dir="client", mods_dir="client/mods")
        plan = dict(valid=True, native_apply=False, total_actions=1, core_build=False, core_sync=False,
                    superseded_remove=[], tanks_remove=[], camos_remove=False, tanks_build=[], tanks_sync=[],
                    camos_build=False, camos_sync=False)
        plan.update(overrides)
        self.enterContext(mock.patch.object(shadows_api, "ensure_unified_config", return_value=cfg))
        self.enterContext(mock.patch.object(shadows_api, "_runtime_paths", return_value={"out_dir": "out"}))
        self.enterContext(mock.patch.object(shadows_api.ClientDeploymentTarget, "capture", return_value=deployment))
        self.enterContext(mock.patch.object(shadows_api, "_wg", side_effect=lambda _name, default: default))
        self.enterContext(mock.patch.object(shadows_api, "_inspect_native_shadow", return_value={}))
        self.enterContext(mock.patch.object(shadows_api, "plan_sync", return_value=plan))
        self.enterContext(mock.patch.object(shadows_api, "resolve_albedo_tank_specs",
                                           return_value={"tank": {"wotmod": "tank.wotmod"}}))

    def test_apply_sync_only_copies_use_the_job_cancel_event(self):
        from unified.core import planner, publish
        self.apply_plan(tanks_sync=["tank"], camos_sync=True)
        manager = mock.Mock()
        status, _ = shadows_api._dispatch_apply_sync("config.json", manager)
        self.assertEqual(status, 202)
        cancel_event = threading.Event()
        subjobs = manager.start.call_args.kwargs["subjobs"]
        self.assertEqual([job[1] for job in subjobs], ["deploy"])
        result = {"logs": [], "native_logs": [], "installed": [], "removed": [], "data_cache_refreshed": False}
        with mock.patch.object(publish, "publish", return_value=result) as install, \
             mock.patch.object(planner, "sync_cleanup_names", return_value=([], [])):
            subjobs[0][2](None, cancel_event)
        # Sync-only copies go through one ownership-checked install with the job's cancel event.
        packages = install.call_args.args[1]
        self.assertIs(install.call_args.kwargs["cancel_event"], cancel_event)
        self.assertEqual([p.name for p in packages], ["tank.wotmod", core_names.CAMOS_WOTMOD])

    def test_partial_apply_runs_available_work_and_reports_blocked_changes(self):
        self.apply_plan(core_sync=True, camos_error="Camouflage is missing",
                        attachments_error="Attachment is missing")
        manager = JobManager(max_parallel=2)
        from unified.core import planner, publish
        result = {"logs": [], "native_logs": [], "installed": [], "removed": [], "data_cache_refreshed": False}
        with mock.patch.object(jobs, "mutation_lock"), \
             mock.patch.object(publish, "publish", return_value=result) as install, \
             mock.patch.object(planner, "sync_cleanup_names", return_value=([], [])):
            status, _ = shadows_api._dispatch_apply_sync("config.json", manager)
            self.assertEqual(status, 202)
            self.wait_done(manager)
        install.assert_called_once()
        self.assertEqual([p.name for p in install.call_args.args[1]], [core_names.CORE_WOTMOD])
        self.assertEqual([job["status"] for job in manager.snapshot()], ["done", "error"])
        outcome = manager.state()["last_outcome"]
        self.assertFalse(outcome["ok"])
        self.assertIn("Camouflage is missing", outcome["message"])
        self.assertIn("Attachment is missing", outcome["message"])

    def test_blocked_apply_with_no_available_work_rejects_before_enqueuing(self):
        self.apply_plan(total_actions=0, camos_error="Camouflage is missing")
        manager = mock.Mock()
        status, result = shadows_api._dispatch_apply_sync("config.json", manager)
        self.assertEqual(status, 400)
        self.assertEqual(result["error"], "Camouflage is missing")
        manager.start.assert_not_called()

    def test_automatic_apply_reports_skipped_native_options_on_unsupported_client(self):
        self.apply_plan(total_actions=0, native_blocked_reason="Client version mismatch")
        manager = mock.Mock()
        status, result = shadows_api._dispatch_apply_sync("config.json", manager)
        self.assertEqual(status, 200)
        self.assertTrue(result["already_synced"])
        self.assertIn("Client version mismatch", result["message"])
        manager.start.assert_not_called()


if __name__ == '__main__':
    unittest.main()
