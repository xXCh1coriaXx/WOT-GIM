import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from textures.scripts import cache_report  # noqa: E402
from unified.web import jobs  # noqa: E402
from unified.web.routes import storage  # noqa: E402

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
        self.cfg = {"game_dir": os.path.join(self.tmp.name, "game"),
                    "tanks": [{"key": "alpha", "vehicle_dir": "alpha"}, {"key": "beta", "vehicle_dir": "beta"}]}
        self.paths = {"cache_dir": self.cache, "out_dir": os.path.join(self.tmp.name, "mod")}
        self.running = False
        self.sent = []
        self.api = SimpleNamespace(
            config_file_path="x", job_manager=SimpleNamespace(is_running=lambda: self.running),
            _send_json=lambda code, body: self.sent.append((code, body)))
        for patcher in (
            mock.patch.object(storage, "ensure_unified_config", return_value=self.cfg),
            mock.patch.object(storage, "_runtime_paths", return_value=self.paths),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_get_lists_each_tank(self):
        owned = {"tanks": {"alpha": {"name": "Alpha", "files": [("f.png", 5), ("g.png", 7)], "shared_files": 1},
                           "beta": {"name": "Beta", "files": [], "shared_files": 0}}, "warnings": ["w"]}
        with mock.patch.object(storage.cache_report, "tank_cache_ownership", return_value=owned):
            storage.handle_api_storage_tanks(self.api, {})
        code, body = self.sent[0]
        self.assertEqual(code, 200)
        self.assertEqual(body["cache_dir"], self.cache)
        self.assertEqual(body["warnings"], ["w"])
        self.assertEqual(body["tanks"][0], {"key": "alpha", "name": "Alpha", "files": 2, "bytes": 12, "shared_files": 1})

    def test_clear_validates_tank(self):
        storage.post_api_storage_tanks_clear(self.api, {})
        storage.post_api_storage_tanks_clear(self.api, {"tank": "ghost"})
        self.assertEqual([c for c, _ in self.sent], [400, 400])

    def test_clear_conflicts_with_running_job_and_lock(self):
        self.running = True
        with mock.patch.object(storage.cache_report, "clear_tank_cache") as clear:
            storage.post_api_storage_tanks_clear(self.api, {"tank": "alpha"})
            self.assertEqual(self.sent[-1][0], 409)
            self.running = False
            with mock.patch.object(storage, "mutation_lock", side_effect=RuntimeError("busy")):
                storage.post_api_storage_tanks_clear(self.api, {"tank": "alpha"})
            self.assertEqual(self.sent[-1][0], 409)
            clear.assert_not_called()

    def test_clear_runs_under_lock(self):
        lock = mock.MagicMock()
        with mock.patch.object(storage, "mutation_lock", return_value=lock) as ml, \
                mock.patch.object(storage.cache_report, "clear_tank_cache",
                                  return_value={"deleted_files": 3, "deleted_bytes": 9, "errors": [], "warnings": []}) as clear:
            storage.post_api_storage_tanks_clear(self.api, {"tank": "alpha"})
        ml.assert_called_once_with(self.cfg["game_dir"], self.paths["out_dir"])
        clear.assert_called_once_with(self.cfg, self.cache, "alpha")
        lock.__enter__.assert_called_once()
        self.assertEqual(self.sent[-1], (200, {"ok": True, "tank": "alpha", "deleted_files": 3, "deleted_bytes": 9,
                                              "errors": []}))


class ProgressTankTests(unittest.TestCase):
    def _run(self, events, clock):
        manager = jobs.JobManager(max_parallel=1)
        emitted, snapshots = [], []
        manager.emit = lambda event, payload: emitted.append((event, payload)) if event == "progress" else None

        def work(progress_cb, cancel):
            for ev in events:
                progress_cb(ev)
            snapshots.append(manager.snapshot()[0])

        ticks = iter(clock)
        with mock.patch.object(jobs, "time", SimpleNamespace(monotonic=lambda: next(ticks))):
            self.assertTrue(manager.start("Build", work))
            deadline = time.time() + 5
            while manager.is_running() and time.time() < deadline:
                time.sleep(0.01)
        return [p for _e, p in emitted], snapshots

    def test_progress_carries_tank_and_snapshot(self):
        events = [{"phase": "tank", "tank": "alpha", "current": 1, "total": 4, "message": "m"},
                  {"phase": "tank", "current": 2, "total": 4, "message": "n"}]
        progress, snaps = self._run(events, [100.0, 101.0])
        self.assertEqual([p["tank"] for p in progress], ["alpha", None])
        self.assertIsNone(snaps[0]["tank"])  # last event had no tank

    def test_active_job_snapshot_exposes_tank(self):
        events = [{"phase": "tank", "tank": "alpha", "current": 1, "total": 4, "message": "m"}]
        _progress, snaps = self._run(events, [100.0])
        self.assertEqual(snaps[0]["tank"], "alpha")

    def test_tank_change_passes_throttle(self):
        events = [{"phase": "tank", "tank": "alpha", "current": 1, "total": 4, "message": "m"},
                  {"phase": "tank", "tank": "alpha", "current": 2, "total": 4, "message": "m2"},
                  {"phase": "tank", "tank": "beta", "current": 2, "total": 4, "message": "m2"}]
        # All three inside 0.1 s: the second is throttled, the tank switch is not.
        progress, _snaps = self._run(events, [100.0, 100.01, 100.02])
        self.assertEqual([p["tank"] for p in progress], ["alpha", "beta"])


if __name__ == "__main__":
    unittest.main()
