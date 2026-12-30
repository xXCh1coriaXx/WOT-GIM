"""Unit tests for dml_upscaler (tiling, OOM fallback, guards, cancel, planning) and upscale_runner DML routing.

No GPU or onnxruntime needed: ONNX sessions are fakes doing exact 4x nearest-neighbour upscales on uint8 NHWC.
"""

import os
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

from textures.scripts import dml_upscaler, upscale_runner
from textures.scripts.dds_pipeline import BuildCancelled
from unified.core.errors import ValidationError

MODEL = "4x-PBRify_UpscalerSPANV4"
PAD = 8
VRAM_16G = {"index": 0, "vram_bytes": 16 * 2**30}


class AdapterLifetimeTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "DXGI only")
    def test_refresh_reuses_native_types_even_when_factory_fails(self):
        from textures.scripts import hw_compute
        native_types = []
        def capture(value):
            native_types.append(type(value))
            return value
        with mock.patch.object(hw_compute.ctypes, "WinDLL") as dll, \
                mock.patch.object(hw_compute.ctypes, "byref", side_effect=capture):
            dll.return_value.CreateDXGIFactory1.return_value = -1
            for _ in range(3):
                self.assertEqual(hw_compute.list_gpu_adapters.__wrapped__(), [])
        self.assertEqual(len(set(native_types)), 2)  # GUID and factory pointer


class MissingRuntimeTests(unittest.TestCase):
    def test_build_without_the_ai_runtime_says_what_to_do(self):
        image = Image.new("RGB", (8, 8))
        missing = ModuleNotFoundError("No module named 'onnxruntime'")
        for mode in ("auto", "cpu", "gpu"):
            with mock.patch.object(dml_upscaler, "upscale_rgb_dml", side_effect=missing), \
                    mock.patch.object(dml_upscaler, "upscale_rgb_cpu", side_effect=missing), \
                    mock.patch.object(dml_upscaler.importlib.util, "find_spec", return_value=None), \
                    self.assertRaisesRegex(ValidationError, "Install what's missing"):
                upscale_runner._upscale_rgb(image, MODEL, compute_mode=mode)

    def test_an_unrelated_missing_file_is_not_renamed(self):
        with mock.patch.object(dml_upscaler, "upscale_rgb_cpu", side_effect=FileNotFoundError("cache.png")), \
                mock.patch.object(dml_upscaler.importlib.util, "find_spec", return_value=object()), \
                mock.patch.object(dml_upscaler, "has_onnx_model", return_value=True), \
                self.assertRaisesRegex(FileNotFoundError, "cache.png"):
            upscale_runner._upscale_rgb(Image.new("RGB", (8, 8)), MODEL, compute_mode="cpu")


class FakeOrt:
    """Stands in for an onnxruntime InferenceSession (uint8 NHWC in/out). mode: nearest | flat."""

    def __init__(self, mode="nearest", on_run=None, fail=None, fail_exc=None):
        self.mode = mode
        self.on_run = on_run
        self.fail = fail
        self.fail_exc = fail_exc
        self.calls = []  # input shapes seen (N, H, W, 3)

    def run(self, outputs, feed):
        x = feed["input"]
        self.calls.append(x.shape)
        if self.on_run is not None:
            self.on_run(self, x)
        if self.fail is not None and self.fail(x):
            raise self.fail_exc
        if self.mode == "flat":
            return [np.zeros((x.shape[0], x.shape[1] * 4, x.shape[2] * 4, 3), dtype=np.uint8)]
        return [np.repeat(np.repeat(x, 4, axis=1), 4, axis=2)]


def nearest4x(im):
    arr = np.asarray(im.convert("RGB"))
    return np.repeat(np.repeat(arr, 4, axis=0), 4, axis=1)


class DmlTestBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        open(os.path.join(self.dir, f"{MODEL}.onnx"), "wb").close()
        self.rng = np.random.default_rng(1234)

    def image(self, w, h):
        return Image.fromarray(self.rng.integers(0, 256, size=(h, w, 3), dtype=np.uint8), "RGB")

    def patch_sessions(self, dml, cpu=None):
        """Patches sessions; returns the cpu fake. self.session_mock records every _session() call."""
        cpu = cpu if cpu is not None else FakeOrt()
        self.session_mock = mock.patch.object(dml_upscaler, "_session", return_value=dml).start()
        mock.patch.object(dml_upscaler, "_cpu_session", return_value=cpu).start()
        mock.patch.object(dml_upscaler, "best_adapter", return_value=VRAM_16G).start()
        self.verify_patch = mock.patch.object(dml_upscaler, "verify", return_value={"ok": True, "max_diff": 0, "ms": 0.0})
        self.verify_patch.start()
        mock.patch.object(dml_upscaler, "_DISABLED", "").start()
        mock.patch.dict(dml_upscaler._TILE_CAP, clear=True).start()
        self.addCleanup(mock.patch.stopall)
        return cpu

    def up(self, im, **kw):
        kw.setdefault("pad", PAD)
        return dml_upscaler.upscale_rgb_dml(im, MODEL, models_dir=self.dir, **kw)


class TestTiledStitching(DmlTestBase):
    def test_cpu_odd_size_tiles_and_wrap(self):
        im = self.image(31, 19)
        with mock.patch.object(dml_upscaler, "_cpu_session", return_value=FakeOrt()):
            result = dml_upscaler.upscale_rgb_cpu(im, MODEL, tile_size=12, pad=3, wrap=True, e_cores_only=False)
        np.testing.assert_array_equal(result, nearest4x(im))

    def test_odd_size_tiles_exact(self):
        im = self.image(300, 170)
        for batch in (1, 3):
            for wrap in (False, True):
                with self.subTest(batch=batch, wrap=wrap):
                    fake = FakeOrt()
                    cpu = self.patch_sessions(fake)
                    out = self.up(im, tile_size=64, batch_size=batch, wrap=wrap)
                    self.assertEqual(out.size, (4 * 300, 4 * 170))
                    np.testing.assert_array_equal(np.asarray(out), nearest4x(im))
                    self.assertEqual(max(s[0] for s in fake.calls), batch)
                    self.assertEqual(cpu.calls, [])  # no false-positive flat fallback
                    mock.patch.stopall()


class TestWholeImage(DmlTestBase):
    def test_tile_zero_single_pass(self):
        im = self.image(100, 80)
        fake = FakeOrt()
        self.patch_sessions(fake)
        out = self.up(im, tile_size=0)
        self.assertEqual(fake.calls, [(1, 80, 100, 3)])
        np.testing.assert_array_equal(np.asarray(out), nearest4x(im))


class TestFullPixelCap(DmlTestBase):
    def test_cap_forces_tiling(self):
        # Lowered cap; 1100x40 keeps the image small but wider than the forced 1024 tile.
        im = self.image(1100, 40)
        fake = FakeOrt()
        self.patch_sessions(fake)
        with mock.patch.object(dml_upscaler, "MAX_FULL_PIXELS", 64 * 64):
            out = self.up(im, tile_size=0, batch_size=1)
        self.assertGreater(len(fake.calls), 1)
        for shape in fake.calls:
            self.assertLessEqual(shape[1], 1024 + 2 * PAD)
            self.assertLessEqual(shape[2], 1024 + 2 * PAD)
        np.testing.assert_array_equal(np.asarray(out), nearest4x(im))


class TestOomFallback(DmlTestBase):
    def test_alloc_failure_halves_tile_and_batch(self):
        im = self.image(600, 300)
        # Fails while batch>1 or tile width>=512. MIN_TILE=128 is the floor, so 512 is the only
        # threshold the 512 -> 256 halving can recover from.
        fake = FakeOrt(
            fail=lambda x: x.shape[0] > 1 or x.shape[2] - 2 * PAD >= 512,
            fail_exc=RuntimeError("DXGI 887A0005 device removed/out of memory"),
        )
        self.patch_sessions(fake)
        with mock.patch.object(dml_upscaler, "release_sessions") as rel:
            out = self.up(im, tile_size=512, batch_size=2)
        np.testing.assert_array_equal(np.asarray(out), nearest4x(im))
        self.assertEqual(fake.calls[-1], (1, 256 + 2 * PAD, 256 + 2 * PAD, 3))
        self.assertGreaterEqual(self.session_mock.call_count, 3)  # initial + re-created per retry
        self.assertGreaterEqual(rel.call_count, 2)

    def test_non_alloc_runtime_error_propagates(self):
        im = self.image(300, 170)
        err = RuntimeError("boom")

        def boom(_session, _x):
            raise err

        fake = FakeOrt(on_run=boom)
        self.patch_sessions(fake)
        with mock.patch.object(dml_upscaler, "release_sessions") as rel:
            with self.assertRaises(RuntimeError) as cm:
                self.up(im, tile_size=64, batch_size=1)
        self.assertIs(cm.exception, err)
        self.assertEqual(len(fake.calls), 1)
        rel.assert_called()  # any non-cancel failure drops cached sessions


class TestGuards(DmlTestBase):
    def test_flat_tile_uses_cpu_fallback(self):
        im = self.image(300, 170)
        cpu = FakeOrt(mode="nearest")
        self.patch_sessions(FakeOrt(mode="flat"), cpu)
        out = self.up(im, tile_size=64, batch_size=1)
        np.testing.assert_array_equal(np.asarray(out), nearest4x(im))
        self.assertTrue(cpu.calls)

    def test_flat_on_both_raises(self):
        im = self.image(300, 170)
        self.patch_sessions(FakeOrt(mode="flat"), FakeOrt(mode="flat"))
        with self.assertRaisesRegex(RuntimeError, "flat degenerate output"):
            self.up(im, tile_size=64, batch_size=1)


class TestCancel(DmlTestBase):
    def test_preset_event_raises_before_running(self):
        fake = FakeOrt()
        self.patch_sessions(fake)
        ev = threading.Event()
        ev.set()
        with self.assertRaises(InterruptedError):
            self.up(self.image(300, 170), tile_size=64, cancel_event=ev)
        self.assertEqual(fake.calls, [])

    def test_event_set_mid_run_stops_batches(self):
        ev = threading.Event()
        fake = FakeOrt(on_run=lambda s, x: ev.set())
        self.patch_sessions(fake)
        with self.assertRaises(InterruptedError):
            self.up(self.image(300, 170), tile_size=64, batch_size=1, cancel_event=ev)
        self.assertEqual(len(fake.calls), 1)  # 15 tiles total; stopped before the second


class TestSafety(DmlTestBase):
    """Self-test verdicts, device-reset shutdown, slow-batch tile caps (for GPUs nobody tested)."""

    def setUp(self):
        super().setUp()
        self.cache = os.path.join(self.dir, "directml_check.json")
        mock.patch.object(dml_upscaler, "_check_cache_path", return_value=__import__("pathlib").Path(self.cache)).start()
        mock.patch.object(dml_upscaler, "_verdict_key", side_effect=lambda m, d, gpu_id: f"card|{m}").start()
        mock.patch.object(dml_upscaler, "has_onnx_model", return_value=True).start()
        mock.patch.object(dml_upscaler, "is_available", return_value=True).start()
        mock.patch.dict(dml_upscaler._VERDICTS, clear=True).start()
        self.addCleanup(mock.patch.stopall)

    def real_verify(self, dml, cpu=None):
        self.patch_sessions(dml, cpu)
        self.verify_patch.stop()
        return dml_upscaler.verify(MODEL, self.dir)

    def test_matching_card_passes_and_is_cached_on_disk(self):
        dml = FakeOrt()
        verdict = self.real_verify(dml)
        self.assertTrue(verdict["ok"])
        self.assertEqual(verdict["max_diff"], 0)
        runs = len(dml.calls)
        dml_upscaler._VERDICTS.clear()  # a new process reads the file instead of re-running
        self.assertTrue(dml_upscaler.verify(MODEL, self.dir)["ok"])
        self.assertEqual(len(dml.calls), runs)
        self.assertTrue(os.path.isfile(self.cache))
        self.assertTrue(dml_upscaler.can_run(MODEL))

    def test_inexact_card_fails_and_stops_routing(self):
        verdict = self.real_verify(FakeOrt(mode="flat"))
        self.assertFalse(verdict["ok"])
        self.assertFalse(dml_upscaler.can_run(MODEL))
        self.assertIn("Not exact", dml_upscaler.status()["reason"])
        with self.assertRaises(RuntimeError):
            self.up(self.image(32, 32))

    def test_device_reset_turns_dml_off_for_the_process(self):
        dml = FakeOrt(fail=lambda x: True, fail_exc=RuntimeError("DXGI_ERROR_DEVICE_RESET 887A0007"))
        self.patch_sessions(dml)
        with self.assertRaises(RuntimeError):
            self.up(self.image(64, 64))
        self.assertTrue(dml_upscaler._DISABLED)
        self.assertFalse(dml_upscaler.can_run(MODEL))
        runs = len(dml.calls)
        with self.assertRaises(RuntimeError):
            self.up(self.image(64, 64))
        self.assertEqual(len(dml.calls), runs, "no retry on a reset device")

    def test_slow_batch_halves_tile_for_next_texture(self):
        dml = FakeOrt()
        self.patch_sessions(dml)
        with mock.patch.object(dml_upscaler, "_run_tiles", return_value=dml_upscaler.BATCH_BUDGET_S + 0.5):
            self.up(self.image(512, 512))  # 16 GiB, light model: whole image in one pass
        self.assertEqual(dml_upscaler._TILE_CAP[MODEL], 256)
        np.testing.assert_array_equal(np.asarray(self.up(im := self.image(512, 512))), nearest4x(im))
        self.assertEqual({c[1] for c in dml.calls}, {256 + 2 * PAD})

    def test_first_run_of_a_shape_is_not_timed(self):
        sess, inp = FakeOrt(), np.zeros((1, 8, 8, 3), np.uint8)
        with mock.patch.dict(dml_upscaler.__dict__, {"_WARM_SHAPES": set()}):
            self.assertIsNone(dml_upscaler._infer(sess, inp, None)[1])
            self.assertIsNotNone(dml_upscaler._infer(sess, inp, None)[1])


class TestSessionSlots(DmlTestBase):
    """Loaded models never exceed max_sessions(), also while textures still use an evicted one."""

    def setUp(self):
        super().setUp()
        test = self
        self.live = self.peak = self.created = 0
        self.counter = threading.Lock()

        class Session(FakeOrt):
            def __init__(self, *_args, **_kw):
                super().__init__()
                with test.counter:
                    test.live += 1
                    test.created += 1
                    test.peak = max(test.peak, test.live)

            def __del__(self):
                with test.counter:
                    test.live -= 1

            def get_providers(self):
                return ["DmlExecutionProvider"]

        self.paths = [os.path.join(self.dir, f"{name}.onnx") for name in "abc"]
        for path in self.paths:
            open(path, "wb").close()
        mock.patch.dict(sys.modules, {"onnxruntime": mock.MagicMock(InferenceSession=Session)}).start()
        mock.patch.object(dml_upscaler, "best_adapter", return_value=VRAM_16G).start()
        self.verify_mock = mock.patch.object(dml_upscaler, "verify", return_value={"ok": True, "max_diff": 0, "ms": 0.0})
        self.verify_mock.start()
        mock.patch.object(dml_upscaler, "_DISABLED", "").start()
        for name in ("_SESSIONS", "_USERS", "_TILE_CAP"):
            mock.patch.dict(getattr(dml_upscaler, name), clear=True).start()
        self.addCleanup(mock.patch.stopall)

    def limit(self, count):
        mock.patch.object(dml_upscaler, "max_sessions", return_value=count).start()

    def test_cpu_model_replacement_releases_obsolete_versions(self):
        with mock.patch.dict(dml_upscaler._CPU_SESSIONS, clear=True):
            for stamp in range(3):
                os.utime(self.paths[0], (1700000000 + stamp,) * 2)
                dml_upscaler._cpu_session("a", self.dir, e_cores_only=False)
            self.assertEqual(self.created, 3)
            self.assertEqual(self.live, 1)

    def test_eviction_discards_warm_shapes(self):
        self.limit(1)
        with mock.patch.object(dml_upscaler, "_WARM_SHAPES", set()):
            first = dml_upscaler._session(self.paths[0], 0)
            dml_upscaler._WARM_SHAPES.add((id(first), (1, 8, 8, 3)))
            dml_upscaler._end_use(id(first))
            second = dml_upscaler._session(self.paths[1], 0)
            dml_upscaler._end_use(id(second))
            self.assertFalse(dml_upscaler._WARM_SHAPES)

    def test_previous_tile_result_released_before_next_inference(self):
        import weakref
        previous = []
        def run(_, inputs):
            if previous:
                self.assertIsNone(previous.pop()())
            output = np.repeat(np.repeat(inputs["input"], 4, axis=1), 4, axis=2)
            previous.append(weakref.ref(output))
            return [output]
        source = np.arange(24, dtype=np.uint8).reshape(2, 4, 3)
        padded, tasks, th, tw, pad = dml_upscaler._tiles(source, 2, 0, False)
        output = np.empty((8, 16, 3), dtype=np.uint8)
        dml_upscaler._run_tiles(mock.Mock(run=run), padded, output, tasks, (th, tw), pad, 1, None, None)
        np.testing.assert_array_equal(output, source.repeat(4, axis=0).repeat(4, axis=1))

    def test_new_model_waits_for_the_one_in_use(self):
        self.limit(1)
        first = dml_upscaler._session(self.paths[0], 0)
        got = threading.Event()

        def second():
            sess = dml_upscaler._session(self.paths[1], 0)
            got.set()
            dml_upscaler._end_use(id(sess))

        thread = threading.Thread(target=second)
        thread.start()
        self.assertFalse(got.wait(0.7))  # longer than one wait round
        self.assertEqual(self.live, 1)
        used, first = id(first), None
        dml_upscaler._end_use(used)
        self.assertTrue(got.wait(5))
        thread.join(5)
        self.assertEqual((self.live, self.peak), (1, 1))

    def test_cancel_and_reset_end_the_wait(self):
        self.limit(1)
        dml_upscaler._session(self.paths[0], 0)
        cancel = threading.Event()
        threading.Timer(0.1, cancel.set).start()
        with self.assertRaises(InterruptedError):
            dml_upscaler._session(self.paths[1], 0, cancel)
        with mock.patch.object(dml_upscaler, "_DISABLED", "reset"), self.assertRaises(RuntimeError):
            dml_upscaler._session(self.paths[1], 0)
        self.assertEqual(self.created, 1)

    def test_parallel_textures_stay_within_the_limit(self):
        for count, loads in ((1, None), (2, None), (3, 3)):
            with self.subTest(limit=count):
                self.live = self.peak = self.created = 0
                self.limit(count)
                im = self.image(64, 48)

                def work(i):
                    out = dml_upscaler.upscale_rgb_dml(im, "abc"[i % 3], models_dir=self.dir, pad=PAD, tile_size=16)
                    return np.array_equal(np.asarray(out), nearest4x(im))

                with ThreadPoolExecutor(8) as pool:
                    self.assertTrue(all(pool.map(work, range(24))))
                self.assertLessEqual(self.peak, count)
                self.assertEqual(dml_upscaler._USERS, {})
                if loads:
                    self.assertEqual(self.created, loads)
                dml_upscaler.release_sessions()
                self.assertEqual(self.live, 0)

    def test_error_does_not_keep_the_session(self):
        self.limit(1)
        im = self.image(16, 16)
        with mock.patch.object(FakeOrt, "run", side_effect=RuntimeError("8007000E out of memory")):
            try:
                dml_upscaler.upscale_rgb_dml(im, "a", models_dir=self.dir, pad=PAD, tile_size=16)
            except RuntimeError:
                live = self.live  # the caller does the CPU upscale here
        self.assertEqual((live, dml_upscaler._USERS), (0, {}))

    def test_reset_during_the_wait(self):
        self.limit(1)
        first = dml_upscaler._session(self.paths[0], 0)
        with ThreadPoolExecutor(1) as pool:
            waiting = pool.submit(dml_upscaler._session, self.paths[1], 0)
            dml_upscaler._disable(RuntimeError("887A0005 device removed"))
            dml_upscaler._end_use(id(first))
            with self.assertRaises(RuntimeError):
                waiting.result(5)
        self.assertEqual(self.created, 1)

    def test_self_test_runs_once_and_frees_its_slot(self):
        self.limit(1)
        self.verify_mock.stop()
        runs = []
        first = dml_upscaler._session(self.paths[0], 0)
        cache = Path(self.dir) / "check.json"
        with mock.patch.object(dml_upscaler, "_check_cache_path", return_value=cache), \
                mock.patch.object(dml_upscaler, "_verdict_key", side_effect=lambda m, *_: m), \
                mock.patch.dict(dml_upscaler._VERDICTS, clear=True), \
                mock.patch.object(dml_upscaler, "_cpu_session", side_effect=lambda *_: runs.append(1) or FakeOrt()):
            cancel = threading.Event()
            threading.Timer(0.1, cancel.set).start()
            with self.assertRaises(InterruptedError):
                dml_upscaler.verify("b", self.dir, None, cancel)
            with ThreadPoolExecutor(6) as pool:
                checks = [pool.submit(dml_upscaler.verify, "b", self.dir) for _ in range(6)]
                time.sleep(0.2)  # all six are waiting: one for the slot, the others for its result
                used, first = id(first), None
                dml_upscaler._end_use(used)
                self.assertTrue(all(check.result(5)["ok"] for check in checks))
        self.assertEqual((len(runs), self.peak, dml_upscaler._USERS), (1, 1, {}))

    def test_failed_allocation_gives_its_slot_back(self):
        self.limit(1)
        im = self.image(64, 64)
        real, failed = dml_upscaler._run_tiles, []

        def once(*args):
            if not failed:
                failed.append(1)
                raise RuntimeError("8007000E out of memory")
            return real(*args)

        with mock.patch.object(dml_upscaler, "_run_tiles", once):
            out = dml_upscaler.upscale_rgb_dml(im, "a", models_dir=self.dir, pad=PAD, batch_size=2)
        np.testing.assert_array_equal(np.asarray(out), nearest4x(im))
        self.assertEqual((self.peak, self.created, dml_upscaler._USERS), (1, 2, {}))


class TestPlanning(unittest.TestCase):
    def test_integrated_small_and_explicit_adapter(self):
        g = 2**30
        integrated = {"index": 0, "integrated": True, "vram_bytes": 128 * 2**20, "shared_bytes": 4 * g}
        discrete = {"index": 1, "vram_bytes": 2 * g}
        unsupported = {"index": 2, "vram_bytes": 8 * g, "dx12": False}
        with mock.patch("textures.scripts.hw_compute.list_gpu_adapters", return_value=[integrated, discrete, unsupported]):
            self.assertEqual(dml_upscaler.best_adapter(), discrete)
            self.assertEqual(dml_upscaler.best_adapter(0), integrated)
            self.assertIsNone(dml_upscaler.best_adapter(2))
            self.assertEqual(dml_upscaler.configured_gpu_id({"gpu_id": 0}), discrete["index"])
            self.assertEqual(dml_upscaler.configured_gpu_id({"gpu_id": 0, "gpu_pinned": True}), 0)
            self.assertEqual(dml_upscaler.configured_gpu_id({"gpu_id": 2}), 2)
            self.assertEqual(dml_upscaler.max_sessions(2 * g), 1)
            self.assertEqual(dml_upscaler.plan_tiling(MODEL, 4096, 4096, 2 * g), (256, 1))

    def test_sessions_fit_vram(self):
        for gib, sessions in ((16, 3), (12, 2), (9.8, 2), (7.8, 2), (6, 1)):  # cards report slightly under their size
            with self.subTest(gib=gib):
                self.assertEqual(dml_upscaler.max_sessions(int(gib * 2**30)), sessions)

    def test_fit_tile_uses_self_test_speed(self):
        self.assertEqual(dml_upscaler.fit_tile(512, 1, 53.0), 512)  # RX 9070 XT normal model, slowest seen: 1.07 s
        self.assertEqual(dml_upscaler.fit_tile(512, 1, 100.0), 256)  # a card ~2-3x slower
        self.assertEqual(dml_upscaler.fit_tile(512, 1, 1000.0), dml_upscaler.MIN_TILE)  # never below the floor
        self.assertEqual(dml_upscaler.fit_tile(0, 1, 2.0), 0)  # whole image kept when fast
        self.assertEqual(dml_upscaler.fit_tile(0, 1, 60.0), 512)

    def test_plan_tiling(self):
        g = 2**30
        cases = [
            (("4x-PBRify_UpscalerSPANV4", 2048, 2048, 16 * g), (1024, 2)),
            (("4x-PBRify_UpscalerSPANV4", 1024, 1024, 16 * g), (0, 1)),
            (("4x-Normal-RG0-DXT5nm", 1024, 1024, 16 * g), (512, 1)),
            (("4x-Normal-RG0-DXT5nm", 1024, 1024, 10 * g), (256, 1)),
            (("4x-PBRify_UpscalerSPANV4", 1024, 1024, 10 * g), (512, 2)),
            (("4x-PBRify_UpscalerSPANV4", 1024, 1024, int(7.8 * g)), (512, 2)),
            (("4x-PBRify_UpscalerSPANV4", 1024, 1024, 4 * g), (256, 1)),
        ]
        for args, expected in cases:
            with self.subTest(args=args):
                self.assertEqual(dml_upscaler.plan_tiling(*args), expected)


class TestModelFiles(unittest.TestCase):
    def test_has_onnx_model(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(dml_upscaler.has_onnx_model(MODEL, d))
            open(os.path.join(d, f"{MODEL}.onnx"), "wb").close()
            self.assertTrue(dml_upscaler.has_onnx_model(MODEL, d))
            self.assertEqual(dml_upscaler.model_path(MODEL, d), os.path.join(d, f"{MODEL}.onnx"))


class TestRunnerRouting(unittest.TestCase):
    def setUp(self):
        self.im = Image.new("RGB", (8, 8))
        self.dml_out = object()
        self.cpu_out = object()
        self.dml = mock.patch.object(dml_upscaler, "upscale_rgb_dml", return_value=self.dml_out).start()
        self.cpu = mock.patch.object(dml_upscaler, "upscale_rgb_cpu", return_value=self.cpu_out).start()
        self.addCleanup(mock.patch.stopall)

    def run_mode(self, mode, gpu_id=0):
        return upscale_runner._upscale_rgb(self.im, MODEL, compute_mode=mode, gpu_id=gpu_id)

    def test_gpu_modes_route_to_dml(self):
        for m in ("auto", "gpu", "gpu+npu"):
            with self.subTest(mode=m):
                self.dml.reset_mock()
                self.assertIs(self.run_mode(m), self.dml_out)
                self.dml.assert_called_once()

    def test_cpu_and_legacy_cpu_modes_skip_dml(self):
        for m, gid in (("npu", 0), ("cpu", 0), ("npu+cpu", 0)):
            with self.subTest(mode=m, gpu_id=gid):
                self.dml.reset_mock()
                self.assertIs(self.run_mode(m, gid), self.cpu_out)
                self.dml.assert_not_called()

    def test_runtime_error_falls_back_to_cpu(self):
        self.dml.side_effect = RuntimeError("device removed")
        self.assertIs(self.run_mode("auto"), self.cpu_out)

    def test_gpu_only_does_not_fall_back(self):
        self.dml.side_effect = RuntimeError("device removed")
        with self.assertRaises(RuntimeError):
            self.run_mode("gpu")
        self.cpu.assert_not_called()

    def test_interrupt_becomes_build_cancelled(self):
        self.dml.side_effect = InterruptedError("cancelled")
        with self.assertRaises(BuildCancelled):
            self.run_mode("auto")


class TestSessionLocking(DmlTestBase):
    def test_session_creation_waits_for_gpu_lock(self):
        import sys
        import types

        created = threading.Event()
        observed_locked = []

        class FakeSessionOptions:
            pass

        class FakeExecMode:
            ORT_SEQUENTIAL = 0

        class FakeOptLevel:
            ORT_ENABLE_ALL = 99

        def fake_inference_session(path, opts, providers=None):
            observed_locked.append(dml_upscaler._GPU_LOCK.locked())
            created.set()
            sess = mock.MagicMock()
            sess.get_providers.return_value = ["DmlExecutionProvider"]
            return sess

        fake_ort = types.SimpleNamespace(
            SessionOptions=FakeSessionOptions,
            ExecutionMode=FakeExecMode,
            GraphOptimizationLevel=FakeOptLevel,
            InferenceSession=fake_inference_session,
        )
        model_file = os.path.join(self.dir, f"{MODEL}.onnx")
        with mock.patch.dict(sys.modules, {"onnxruntime": fake_ort}):
            with mock.patch.dict(dml_upscaler._SESSIONS, clear=True):
                with mock.patch.object(dml_upscaler, "best_adapter", return_value=VRAM_16G):
                    dml_upscaler._GPU_LOCK.acquire()
                    try:
                        t = threading.Thread(target=dml_upscaler._session, args=(model_file, 0))
                        t.start()
                        self.assertFalse(created.wait(timeout=0.1))
                    finally:
                        dml_upscaler._GPU_LOCK.release()
                    t.join(timeout=2.0)
                    self.assertFalse(t.is_alive())
                    self.assertEqual(observed_locked, [True])

    def test_release_sessions_waits_for_gpu_lock(self):
        with mock.patch.dict(dml_upscaler._SESSIONS, {("dummy", 0, 1): object()}, clear=True):
            dml_upscaler._GPU_LOCK.acquire()
            try:
                t = threading.Thread(target=dml_upscaler.release_sessions)
                t.start()
                threading.Event().wait(0.05)
                self.assertEqual(len(dml_upscaler._SESSIONS), 1)
            finally:
                dml_upscaler._GPU_LOCK.release()
            t.join(timeout=2.0)
            self.assertFalse(t.is_alive())
            self.assertEqual(len(dml_upscaler._SESSIONS), 0)


if __name__ == "__main__":
    unittest.main()
