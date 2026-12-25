import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from textures.scripts import cache_report  # noqa: E402
from unified import worker  # noqa: E402
from tests._rust_host import RustHostServer  # noqa: E402

IDS = {"a": "a" * 16, "b": "b" * 16, "s": "5" * 16, "u": "e" * 16}


def _name(tag: str, model: str = "ultrasharp-4x") -> str:
    model = {"new": "am~onnx-123", "legacy": "am~abc"}.get(model, model)
    return f"{IDS[tag]}_{'0' * 20}_{model}_2048x2048.png"


def _spec(key, rels):
    return {"key": key, "display_name": key.title(), "nation": "germany", "vehicle_dir": key,
            "textures": [(rel, "pkg.pkg", 1, 1, 2048, 2048) for rel in rels]}


SPECS = {"alpha": _spec("alpha", ["a", "s"]), "beta": _spec("beta", ["b", "s"]), "gamma": _spec("gamma", ["u"])}


def _fake_cache_path(game_dir, nation, vehicle, rel, pkg, model, tw, th, cache_dir):
    if rel == "u":
        raise OSError("package missing")
    return os.path.join(cache_dir, _name(rel, "new"))


class OwnershipTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = os.path.join(self.tmp.name, "cache_upscaled")
        os.makedirs(self.cache)
        for tag in ("a", "b", "s", "u"):
            for kind in ("new", "legacy"):
                self._write(_name(tag, kind), tag.encode() * 10)
        self.cfg = {"game_dir": self.tmp.name}
        for patcher in (
            mock.patch.object(cache_report.b, "resolve_active_tank_specs", return_value=SPECS),
            mock.patch.object(cache_report.b, "tank_cache_path", side_effect=_fake_cache_path),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _write(self, name, data=b"x"):
        with open(os.path.join(self.cache, name), "wb") as fh:
            fh.write(data)

    def test_attribution_shared_and_uncertain(self):
        res = cache_report.tank_cache_ownership(self.cfg, self.cache)
        tanks = res["tanks"]
        self.assertEqual({n for n, _ in tanks["alpha"]["files"]}, {_name("a", "new"), _name("a", "legacy")})
        self.assertEqual({n for n, _ in tanks["beta"]["files"]}, {_name("b", "new"), _name("b", "legacy")})
        self.assertEqual(tanks["alpha"]["shared_files"], 2)
        self.assertEqual(tanks["beta"]["shared_files"], 2)
        # Shared and uncertain files are attributed to nobody.
        owned = {n for t in tanks.values() for n, _ in t["files"]}
        self.assertFalse(any(n.startswith(IDS["s"]) or n.startswith(IDS["u"]) for n in owned))
        self.assertEqual(tanks["gamma"]["files"], [])
        self.assertEqual(tanks["alpha"]["name"], "Alpha")
        self.assertTrue(any("package missing" in w for w in res["warnings"]))

    def test_uncertain_prefix_file_is_excluded_even_if_named_by_a_tank(self):
        with mock.patch.object(cache_report, "_spec_cache_names", side_effect=[
            ({_name("a", "new")}, {IDS["a"]}, ["w"]), (set(), set(), []), (set(), set(), [])
        ]):
            res = cache_report.tank_cache_ownership(self.cfg, self.cache)
        self.assertEqual(res["tanks"]["alpha"]["files"], [])
        self.assertTrue(any("uncertain ownership" in w for w in res["warnings"]))

    def test_clear_deletes_only_exclusive_files(self):
        self._write("unrelated_camo_1024x1024.png")
        os.makedirs(os.path.join(self.cache, "attachments"))
        with open(os.path.join(self.cache, "attachments", _name("a", "new")), "wb") as fh:
            fh.write(b"att")
        res = cache_report.clear_tank_cache(self.cfg, self.cache, "alpha")
        self.assertEqual(res["deleted_files"], 2)
        self.assertEqual(res["deleted_bytes"], 20)
        left = set(os.listdir(self.cache))
        self.assertNotIn(_name("a", "new"), left)
        self.assertIn(_name("b", "new"), left)
        self.assertIn(_name("s", "new"), left)
        self.assertIn(_name("u", "new"), left)
        self.assertIn("unrelated_camo_1024x1024.png", left)
        self.assertTrue(os.path.isfile(os.path.join(self.cache, "attachments", _name("a", "new"))))

    def test_clear_unknown_tank_raises(self):
        with self.assertRaises(KeyError):
            cache_report.clear_tank_cache(self.cfg, self.cache, "nope")

    def test_clear_refuses_path_escape(self):
        outside = os.path.join(self.tmp.name, "outside.png")
        with open(outside, "wb") as fh:
            fh.write(b"keep")
        victim = os.path.join(self.cache, _name("a", "new"))
        real = os.path.realpath

        def fake_realpath(p, *a, **k):
            return outside if os.path.basename(p) == os.path.basename(victim) else real(p, *a, **k)

        with mock.patch.object(cache_report.os.path, "realpath", side_effect=fake_realpath):
            res = cache_report.clear_tank_cache(self.cfg, self.cache, "alpha")
        self.assertEqual(res["deleted_files"], 1)
        self.assertEqual(len(res["errors"]), 1)
        self.assertTrue(os.path.isfile(victim))
        self.assertTrue(os.path.isfile(outside))

    def test_clear_skips_symlinks(self):
        victim = os.path.join(self.cache, _name("a", "new"))
        with mock.patch.object(cache_report.os.path, "islink", side_effect=lambda p: p == victim):
            res = cache_report.clear_tank_cache(self.cfg, self.cache, "alpha")
        self.assertEqual(res["deleted_files"], 1)
        self.assertTrue(os.path.isfile(victim))


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = os.path.join(self.tmp.name, "cache")
        os.makedirs(self.cache)
        self.cfg_path = os.path.join(self.tmp.name, "config.json")
        self.cfg = {
            "schema_version": 1,
            "game_dir": os.path.join(self.tmp.name, "game"),
            "paths": {"custom_folders": True, "cache_dir": self.cache, "out_dir": os.path.join(self.tmp.name, "mod")},
            "tanks": [{"key": "alpha", "nation": "germany", "vehicle_dir": "alpha"},
                      {"key": "beta", "nation": "germany", "vehicle_dir": "beta"}],
        }
        with open(self.cfg_path, "w", encoding="utf-8") as fh:
            json.dump(self.cfg, fh)
        self.paths = {"cache_dir": self.cache, "out_dir": os.path.join(self.tmp.name, "mod")}

    def test_get_lists_each_tank(self):
        from argparse import Namespace
        owned = {"tanks": {"alpha": {"name": "Alpha", "files": [("f.png", 5), ("g.png", 7)], "shared_files": 1},
                           "beta": {"name": "Beta", "files": [], "shared_files": 0}}, "warnings": ["w"]}
        emitter = mock.Mock()
        with mock.patch.object(cache_report, "tank_cache_ownership", return_value=owned):
            rc = worker._run_storage_tanks(Namespace(config=self.cfg_path), emitter)
        self.assertEqual(rc, 0)
        body = emitter.emit.call_args.kwargs["data"]
        self.assertEqual(body["cache_dir"], self.cache)
        self.assertEqual(body["warnings"], ["w"])
        self.assertEqual(body["tanks"][0], {"key": "alpha", "name": "Alpha", "files": 2, "bytes": 12, "shared_files": 1})

    def test_clear_validates_tank(self):
        with RustHostServer(self.cfg_path, data_dir=self.tmp.name) as host:
            st1, _, _ = host.request("POST", "/api/storage/tanks/clear", body={}, auth=True)
            st2, _, _ = host.request("POST", "/api/storage/tanks/clear", body={"tank": "ghost"}, auth=True)
        self.assertEqual([st1, st2], [400, 400])

    def test_shared_cache_migration_blocks_cleanup_with_different_output(self):
        from argparse import Namespace
        from unified.core.errors import BusyError
        from unified.unified_core import mutation_lock

        args = Namespace(config=self.cfg_path, tank="alpha", quarantine=True)
        with mutation_lock(os.path.join(self.tmp.name, "other"), self.cache):
            for operation in (worker._run_clear_tank_cache, worker._run_prune_cache, worker._run_cache_check):
                with self.subTest(operation=operation.__name__), self.assertRaises(BusyError):
                    if operation == worker._run_cache_check:
                        import threading
                        operation(args, mock.Mock(), threading.Event())
                    else:
                        operation(args, mock.Mock())

    def test_clear_runs_under_lock(self):
        from argparse import Namespace
        lock = mock.MagicMock()
        emitter = mock.Mock()
        with mock.patch("unified.unified_core.mutation_lock", return_value=lock) as ml, \
                mock.patch.object(cache_report, "clear_tank_cache",
                                  return_value={"deleted_files": 3, "deleted_bytes": 9, "errors": [], "warnings": []}) as clear:
            rc = worker._run_clear_tank_cache(Namespace(config=self.cfg_path, tank="alpha"), emitter)
        self.assertEqual(rc, 0)
        ml.assert_called_once_with(self.cfg["game_dir"], self.paths["out_dir"], self.cache)
        clear.assert_called_once()
        lock.__enter__.assert_called_once()
        self.assertEqual(
            emitter.emit.call_args.kwargs["data"],
            {"ok": True, "tank": "alpha", "deleted_files": 3, "deleted_bytes": 9, "errors": []},
        )


class ProgressTankTests(unittest.TestCase):
    def _run(self, events, clock):
        emitted = []

        class _Emitter:
            def emit(self, event, **payload):
                if event == "progress":
                    emitted.append((event, payload))

        pcb = worker._make_progress_cb(_Emitter(), "tank_a", "Tank A", job_id=7)
        ticks = iter(clock)
        with mock.patch.object(worker.time, "monotonic", side_effect=lambda: next(ticks)):
            for ev in events:
                pcb(ev)
        return [p for _e, p in emitted]

    def test_progress_carries_tank_and_job_id(self):
        events = [{"phase": "tank", "tank": "alpha", "current": 1, "total": 4, "message": "m"},
                  {"phase": "tank", "current": 2, "total": 4, "message": "n"}]
        progress = self._run(events, [100.0, 101.0])
        self.assertEqual([p["tank"] for p in progress], ["alpha", None])
        self.assertEqual([p["job_id"] for p in progress], [7, 7])

    def test_tank_change_passes_throttle(self):
        events = [{"phase": "tank", "tank": "alpha", "current": 1, "total": 4, "message": "m"},
                  {"phase": "tank", "tank": "alpha", "current": 2, "total": 4, "message": "m2"},
                  {"phase": "tank", "tank": "beta", "current": 2, "total": 4, "message": "m2"}]
        # All three inside 0.05 s: the second is throttled, the tank switch is not.
        progress = self._run(events, [100.0, 100.01, 100.02])
        self.assertEqual([p["tank"] for p in progress], ["alpha", "beta"])


if __name__ == "__main__":
    unittest.main()
