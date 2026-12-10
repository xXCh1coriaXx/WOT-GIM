"""Battle recordings: parsing, analysis and the recorder's pure helpers, on synthetic data only."""
import csv
import gzip
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "perf"))

import analyze_battle as ab  # noqa: E402
import compare_captures as cc  # noqa: E402
import parse_etw as etw  # noqa: E402
import record_battle as rb  # noqa: E402
import winstats  # noqa: E402

FREQ = 10_000_000
START = 5_000_000_000
GAME = 4242
FRAME_COLS = ["Application", "ProcessID", "SwapChainAddress", "PresentMode", "CPUStartQPC", "MsBetweenAppStart",
              "MsCPUBusy", "MsCPUWait", "MsGPULatency", "MsGPUTime", "MsGPUBusy", "MsUntilDisplayed", "MsAnimationError"]
MB = 1 << 20


class Recording:
    """Builds a capture folder. Frames are (ms, cpu busy, gpu busy); samples are every 0.1 s."""

    def __init__(self, frames, *, thread_pct=50.0, meta=None, chain="0xA"):
        self.frames = []
        t = 0.0
        for ms, busy, gpu in frames:
            self.frames.append({"t": t, "ms": ms, "busy": busy, "gpu": gpu, "chain": chain})
            t += ms / 1000
        self.length = t
        self.samples = [{"threads": {"11": thread_pct}, "read": 0, "hard": 0, "cpu": 30.0, "procs": []}
                        for _ in range(int(t * 10) + 2)]
        self.gpu_rows = []
        self.meta = {"pid": GAME, "qpc_start": START, "qpc_frequency": FREQ, "sample_seconds": 0.1,
                     "thread_created": {"11": 100, "12": 200}} | (meta or {})

    def sample_at(self, t):
        return self.samples[int(t * 10)]

    def write(self, folder, *, sampler=True, compress=True, drop_columns=(), log=""):
        folder = Path(folder)

        def save(name, header, rows):
            text = io.StringIO()
            writer = csv.writer(text)
            writer.writerow(header)
            writer.writerows(rows)
            data = text.getvalue().encode("utf-8-sig" if name == "frames" else "utf-8")
            if compress:
                (folder / f"{name}.csv.gz").write_bytes(gzip.compress(data))
            else:
                (folder / f"{name}.csv").write_bytes(data)

        cols = [c for c in FRAME_COLS if c not in drop_columns]
        rows = []
        for f in self.frames:
            row = dict(zip(FRAME_COLS, ["x.exe", GAME, f["chain"], "Flip", START + round(f["t"] * FREQ), f["ms"], f["busy"],
                                        f["ms"] - f["busy"], f.get("delay", 0.0), f["gpu"], f["gpu"], 10.0, 0.1]))
            rows.append([row[c] for c in cols])
        save("frames", cols, rows)
        (folder / "presentmon.log").write_text(log, encoding="utf-8")
        (folder / "meta.json").write_text(json.dumps(self.meta), encoding="utf-8")
        if not sampler:
            return folder
        system, threads, procs = [], [], []
        for i, s in enumerate(self.samples):
            q = START + (i + 1) * FREQ // 10
            system.append([q, s["cpu"], 0.1, 50, s["read"], s["hard"], 0, 4 << 30, 4 << 30, 16 << 30, 20 << 30,
                           s["cpu"], s["cpu"], s["read"], 0, 1.0, 10])
            threads += [[q, tid, pct, 5] for tid, pct in s["threads"].items()]
            procs += [[q, 900, name, cpu_ms, 0, 0, 0] for name, cpu_ms in s["procs"]]
        save("system", rb.SYSTEM_COLS + ["core0_pct", "core1_pct", "disk_C_read_bytes", "disk_C_write_bytes",
                                         "disk_C_read_ms", "disk_C_reads"], system)
        save("threads", ["qpc", "tid", "cpu_ms", "switches"], threads)
        save("processes", ["qpc", "pid", "name", "cpu_ms", "read_bytes", "write_bytes", "hard_faults"], procs)
        save("gpu", ["qpc", "kind", "pid", "engine", "value"], self.gpu_rows)
        return folder


class BattleCaptureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def analyse(self, recording, **kw):
        return ab.analyse(recording.write(self.dir, **kw))

    def one_spike(self, frames, spike, prepare=None, **rec):
        """Analyse a steady run with one odd stretch in the middle and return that spike."""
        half = frames * 2000
        recording = Recording(half + spike + half, **rec)
        at = sum(ms for ms, _, _ in half) / 1000
        if prepare:
            prepare(recording, at)
        result = self.analyse(recording)
        self.assertEqual(result["spikes"]["count"], 1)
        return result["spikes"]["worst"][0]

    # ------------------------------------------------ what limited the frame rate

    def limit(self, frame, **rec):
        result = self.analyse(Recording([frame] * 12000, **rec))
        return max(result["frames"]["limited_by_pct"], key=result["frames"]["limited_by_pct"].get), result

    def test_gpu_limited(self):
        name, result = self.limit((10.0, 3.0, 9.4))
        self.assertEqual(name, "gpu")
        self.assertIn("GPU-limited", result["verdict"][0])

    def test_cpu_limited_by_one_thread(self):
        name, result = self.limit((10.0, 9.8, 4.0), thread_pct=98.0)
        self.assertEqual(name, "cpu")
        self.assertIn("single thread", result["verdict"][0])
        self.assertFalse(any("cap" in v for v in result["verdict"]))

    def test_cpu_side_without_a_busy_thread_is_called_waiting(self):
        _, result = self.limit((10.0, 9.8, 4.0), thread_pct=20.0)
        self.assertIn("waiting, not computing", result["verdict"][0])
        self.assertIn("looks like a cap", result["verdict"][1])

    def test_rtss_cap_is_not_blamed_on_the_cpu(self):
        name, result = self.limit((6.06, 5.95, 3.0), thread_pct=40.0, meta={"rtss_fps_limit": 165.0})
        self.assertEqual(name, "cap")
        self.assertIn("RivaTuner", result["verdict"][0])
        # Without the cap in the settings, the same frames must not be called a RivaTuner cap.
        self.assertEqual(self.limit((6.06, 5.95, 3.0), thread_pct=40.0)[0], "cpu")

    def test_waiting_and_taking_turns(self):
        self.assertEqual(self.limit((5.56, 1.0, 1.0))[0], "wait")
        self.assertEqual(self.limit((10.0, 5.5, 4.6))[0], "turns")

    # ------------------------------------------------ frame statistics

    def test_fps_and_lows(self):
        stats = ab.frame_stats([{"ft": ms, "busy": ms, "gpu": 1.0, "shown": 1.0, "anim": None} for ms in [10.0] * 990 + [50.0] * 10])
        self.assertAlmostEqual(stats["avg_fps"], 1000 * 1000 / (9900 + 500), places=1)
        self.assertEqual(stats["low_1pct_fps"], 20.0)
        self.assertEqual(stats["frametime_ms"]["p50"], 10.0)
        self.assertIsNone(stats["animation_error_ms"])

    def test_uneven_frames_show_microstutter(self):
        steady = self.analyse(Recording([(8.0, 7.0, 2.0)] * 2000))
        uneven = self.analyse(Recording([(5.0, 4.0, 2.0), (11.0, 10.0, 2.0)] * 1000))
        self.assertEqual(steady["frames"]["uneven_frames_pct"], 0)
        self.assertGreater(uneven["frames"]["uneven_frames_pct"], 90)
        self.assertEqual(steady["frames"]["avg_fps"], uneven["frames"]["avg_fps"])

    def test_a_slow_stretch_is_not_a_spike(self):
        result = self.analyse(Recording([(5.0, 4.0, 2.0)] * 2000 + [(12.0, 11.0, 2.0)] * 2000))
        self.assertLessEqual(result["spikes"]["count"], 1)

    def test_neighbouring_spikes_are_one_event(self):
        spike = self.one_spike([(5.0, 4.0, 2.0)], [(40.0, 39.0, 2.0), (5.0, 4.0, 2.0), (30.0, 29.0, 2.0)])
        self.assertEqual((spike["frames"], spike["ms"]), (2, 40.0))

    # ------------------------------------------------ spike causes

    def test_gpu_spike_is_credited_to_the_frame_that_waited(self):
        # PresentMon lists the 40 ms of GPU work with the short frame before the long one.
        spike = self.one_spike([(5.0, 4.0, 1.0)], [(5.0, 4.0, 40.0), (40.0, 4.0, 1.0)])
        self.assertEqual(spike["cause"], "gpu_work")

    def test_gpu_spike_with_another_program_on_the_gpu(self):
        def rival(rec, at):
            q = START + round((at + 0.2) * FREQ)
            rec.gpu_rows.append([q, "engine", 900, "3D", 45.0])
            rec.sample_at(at)["procs"].append(("recorder.exe", 10))
        spike = self.one_spike([(5.0, 4.0, 1.0)], [(5.0, 4.0, 40.0), (40.0, 4.0, 1.0)], rival)
        self.assertEqual(spike["cause"], "gpu_shared")
        self.assertEqual(spike["evidence"]["gpu_also_used_by"], {"recorder.exe": 45})

    def test_loading_spike(self):
        def read(rec, at):
            rec.sample_at(at + 0.02)["read"] = 60 * MB
        spike = self.one_spike([(5.0, 4.0, 1.0)], [(60.0, 59.0, 1.0)], read)
        self.assertEqual(spike["cause"], "loading")
        self.assertEqual(spike["evidence"]["game_read_mb"], 60.0)

    def test_page_ins_count_as_loading(self):
        def fault(rec, at):
            rec.sample_at(at + 0.02)["hard"] = 400
        self.assertEqual(self.one_spike([(5.0, 4.0, 1.0)], [(60.0, 59.0, 1.0)], fault)["cause"], "loading")

    def test_steady_reading_is_not_called_loading(self):
        def read(rec, _at):
            for s in rec.samples:
                s["read"] = 10 * MB
        self.assertNotEqual(self.one_spike([(5.0, 4.0, 1.0)], [(300.0, 299.0, 1.0)], read)["cause"], "loading")

    def test_crowded_cpu_names_the_other_program(self):
        def crowd(rec, at):
            for i in range(4):
                rec.sample_at(at + i / 10).update(cpu=97.0, procs=[("scanner.exe", 800)])
        spike = self.one_spike([(5.0, 4.0, 1.0)], [(300.0, 299.0, 1.0)], crowd)
        self.assertEqual(spike["cause"], "cpu_contention")
        self.assertEqual(spike["evidence"]["other_programs"], {"scanner.exe": 800})

    def test_long_cpu_spikes_tell_computing_from_waiting(self):
        def load(pct):
            def apply(rec, at):
                for i in range(4):
                    rec.sample_at(at + i / 10)["threads"] = {"11": pct}
            return apply
        frames, spike = [(5.0, 4.0, 1.0)], [(300.0, 299.0, 1.0)]
        self.assertEqual(self.one_spike(frames, spike, load(99.0))["cause"], "game_cpu")
        self.assertEqual(self.one_spike(frames, spike, load(5.0))["cause"], "cpu_blocked")

    def test_short_cpu_spikes_are_judged_together_not_alone(self):
        def run(pct_inside):
            rec = Recording(([(5.0, 4.9, 1.0)] * 96 + [(20.0, 19.9, 1.0)]) * 40, thread_pct=95.0)
            for f in rec.frames:
                if f["ms"] == 20.0:
                    first, last = int(f["t"] * 10), int((f["t"] + 0.02) * 10)
                    for i in {first, last}:
                        inside = (min(f["t"] + 0.02, (i + 1) / 10) - max(f["t"], i / 10)) * 10
                        rec.samples[i]["threads"]["11"] = 95 * (1 - inside) + pct_inside * inside
            return self.analyse(rec)["spikes"]
        waiting = run(0.0)
        self.assertEqual([c["cause"] for c in waiting["causes"]], ["cpu_short"])
        self.assertLess(waiting["short_stalls"]["busy_pct"], 10)
        self.assertGreater(run(100.0)["short_stalls"]["busy_pct"], 90)

    def test_present_wait_spike(self):
        self.assertEqual(self.one_spike([(5.0, 1.0, 1.0)], [(40.0, 1.0, 1.0)])["cause"], "present_wait")

    def test_loading_link_compares_spikes_with_the_rest(self):
        rec = Recording(([(5.0, 4.0, 1.0)] * 390 + [(50.0, 49.0, 1.0)]) * 10)
        for f in rec.frames:
            if f["ms"] == 50.0:
                rec.sample_at(f["t"] + 0.01)["read"] = 80 * MB
        link = self.analyse(rec)["spikes"]["loading_link"]
        self.assertEqual(link["during_spikes_pct"], 100.0)
        self.assertLess(link["all_the_time_pct"], 10)

    # ------------------------------------------------ admitting what it can't know

    def test_no_sampler_data(self):
        result = self.analyse(Recording([(5.0, 4.0, 1.0)] * 2000 + [(300.0, 299.0, 1.0)] + [(5.0, 4.0, 1.0)] * 2000), sampler=False)
        self.assertEqual(result["spikes"]["worst"][0]["cause"], "unknown")
        self.assertTrue(any("no CPU, disk or process data" in w for w in result["warnings"]))
        ab.report(result)

    def test_short_recording_is_flagged(self):
        self.assertTrue(any("too short" in w for w in self.analyse(Recording([(10.0, 9.0, 2.0)] * 300))["warnings"]))

    def test_missing_gpu_split_is_unknown(self):
        result = self.analyse(Recording([(10.0, 9.0, 2.0)] * 12000), drop_columns=("MsGPUBusy",))
        self.assertEqual(result["frames"]["limited_by_pct"], {"unknown": 100.0})
        self.assertIn("can't show", result["verdict"][0])
        ab.report(result)

    def test_lost_events_and_second_swap_chain_are_flagged(self):
        rec = Recording([(10.0, 9.0, 2.0)] * 8000)
        for f in rec.frames[::4]:
            f["chain"] = "0xB"
        result = self.analyse(rec, log="warning: 89995 overflowed present events detected.")
        self.assertEqual(result["frames"]["frames"], 6000)
        self.assertTrue(any("lost some frames" in w for w in result["warnings"]))
        self.assertTrue(any("Frame generation" in w for w in result["warnings"]))

    def test_changed_ini_is_flagged(self):
        created = int((1_700_000_000 + 11644473600) * 1e7)
        rec = Recording([(10.0, 9.0, 2.0)] * 300, meta={"thread_created": {"11": created}, "proxy_ini_modified": 1_700_000_600})
        self.assertTrue(any("ini changed" in w for w in self.analyse(rec)["warnings"]))

    def test_no_frames_is_a_clear_error(self):
        folder = Recording([(10.0, 9.0, 2.0)]).write(self.dir, drop_columns=("MsBetweenAppStart",))
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(ab.main([str(folder)]), 1)
        self.assertIn("MsBetweenAppStart", out.getvalue())

    # ------------------------------------------------ files

    def test_cut_off_files_still_load(self):
        folder = Recording([(10.0, 9.0, 2.0)] * 3000).write(self.dir)
        for name in ("frames", "system"):
            path = folder / f"{name}.csv.gz"
            path.write_bytes(path.read_bytes()[:-200])
        self.assertGreater(ab.analyse(folder)["frames"]["frames"], 100)

    def test_half_written_plain_csv_line_is_dropped(self):
        folder = Recording([(10.0, 9.0, 2.0)] * 3000).write(self.dir, compress=False)
        with open(folder / "system.csv", "a", encoding="utf-8") as fh:
            fh.write("5000000,3")
        self.assertEqual(len(ab.load_rows(folder, "system")), 302)

    def test_report_and_summary_are_written(self):
        folder = Recording([(5.0, 4.0, 1.0)] * 3000 + [(60.0, 59.0, 1.0)] + [(5.0, 4.0, 1.0)] * 3000).write(self.dir)
        with redirect_stdout(io.TextIOWrapper(io.BytesIO(), encoding="utf-8")):
            self.assertEqual(ab.main([str(folder)]), 0)
        summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["spikes"]["count"], 1)
        report = (folder / "report.md").read_text(encoding="utf-8")
        for heading in ("## In short", "## Frame rate", "## Spikes", "## Busiest game threads", "## PC", "## Settings"):
            self.assertIn(heading, report)


class RecorderHelperTests(unittest.TestCase):
    def test_hotkeys(self):
        self.assertEqual(rb.parse_hotkey("F11"), (0, [0x7A]))
        self.assertEqual(rb.parse_hotkey("ctrl+shift+f9"), (6, [0x11, 0x10, 0x78]))
        for bad in ("F10", "CTRL+F10", "Q", "HYPER+F9"):  # F10 belongs to the graphics capture
            with self.assertRaises(ValueError):
                rb.parse_hotkey(bad)

    def test_preferences_keep_graphics_and_leave_out_account_data(self):
        prefs = rb.parse_preferences(
            "<root><loginPage><user> someone </user></loginPage><fullscreenWidth> 2560 </fullscreenWidth>"
            "<waitVSync> true </waitVSync><entry> <label> SHADOWS_QUALITY </label> <activeOption> 0 </activeOption> </entry></root>")
        self.assertEqual(prefs, {"fullscreenWidth": "2560", "waitVSync": "true", "options": {"SHADOWS_QUALITY": 0}})

    def test_ini_ignores_comments(self):
        self.assertEqual(rb.parse_ini("[ShadowProxy]\n; AtlasScale=2 -> x\nAtlasScale=3\nMaxFrameLatency=1 \n"),
                         {"AtlasScale": "3", "MaxFrameLatency": "1"})

    def test_process_table_sees_this_process(self):
        table = winstats.ProcessTable()
        me = next(p for p in table.snapshot() if p.pid == os.getpid())
        self.assertGreater(me.ws, MB)
        self.assertGreater(me.cpu, 0)
        self.assertEqual(len(table.threads(me)), me.thread_count)

    def test_capture_needs_presentmon_and_a_running_game(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(rb.CaptureError):
                rb.Capture("no-such-game.exe", Path(tmp), "", "", {})
            with self.assertRaises(rb.CaptureError):
                rb.Capture("no-such-game.exe", Path(tmp), "presentmon.exe", "", {})
            self.assertEqual(os.listdir(tmp), [])


class PerfUtilityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        old_game, old_data = os.environ.get("WOT_GAME_DIR"), os.environ.get("WOT_GIM_DATA_DIR")
        os.environ["WOT_GAME_DIR"] = str(self.dir / "fake-game")
        os.environ["WOT_GIM_DATA_DIR"] = str(self.dir / "data")
        (self.dir / "fake-game").mkdir()
        (self.dir / "data").mkdir()
        self.addCleanup(self._restore_paths, old_game, old_data)

    @staticmethod
    def _restore_paths(old_game, old_data):
        for key, value in (("WOT_GAME_DIR", old_game), ("WOT_GIM_DATA_DIR", old_data)):
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_compare_capture_metrics_and_repeat_delta(self):
        a = self.dir / "a"
        b = self.dir / "b"
        a.mkdir()
        b.mkdir()
        Recording([(5.5, 4.0, 3.0)] * 100).write(a)
        Recording([(7.0, 5.0, 6.2)] * 100).write(b)
        ma, mb = cc.capture_metrics(a), cc.capture_metrics(b)
        self.assertEqual(ma["frames_gt_6_5"], 0)
        self.assertEqual(mb["frames_gt_6_5_gpu"], 100)
        self.assertEqual(mb["frames_gt_6_5_cpu_side"], 0)
        table = cc.render([ma, mb], [mb])
        self.assertIn("A mean (2 runs)", table)
        self.assertIn("GPUBusy > 6.06 ms", table)

    def test_compare_marks_missing_gpu_data_n_a(self):
        capture = self.dir / "capture"
        capture.mkdir()
        path = Recording([(7.0, 5.0, 6.2)] * 100).write(capture, drop_columns=("MsGPUBusy",))
        metrics = cc.capture_metrics(path)
        self.assertIsNone(metrics["gpu_p50"])
        self.assertIsNone(metrics["frames_gt_6_5_gpu"])

    def test_etw_summarizes_main_waits_worker_switches_and_memory(self):
        wait = self.dir / "cpu_usage_precise.csv"
        wait.write_text(
            "New Process,New Thread ID,New Stack,Readying Stack,Wait(Sum),Count(Waits),TimeStamp\n"
            "WorldOfTanks.exe (10),WorldOfTanks.exe (4744),wait-stack,waker-stack,12,2,1000000\n"
            "other.exe (20),other.exe (222),wait-stack,other-stack,99,5,1000000\n",
            encoding="utf-8")
        switches = self.dir / "cswitch.csv"
        switches.write_text(
            "Old Process,Old Thread ID,Stack,Count,TimeStamp\n"
            "WorldOfTanks.exe (10),WorldOfTanks.exe (17084),worker-stack,4,1000000\n"
            "System (4),System (88),os-stack,100,1000000\n",
            encoding="utf-8")
        memory = self.dir / "pagefaults.csv"
        memory.write_text(
            "Process,Faulting Stack,Count,TimeStamp\n"
            "WorldOfTanks.exe (10),fault-stack,3,1000000\n"
            "other.exe (20),other-fault,80,1000000\n",
            encoding="utf-8")
        groups, _ = etw.summarize([wait, switches, memory], "4744")
        self.assertEqual(groups["Main thread stalls — readying stack"][0][0], "waker-stack")
        self.assertEqual(groups["Main thread stalls — new stack"][0][0], "wait-stack")
        self.assertEqual(groups["Worker context switches"][0][0], "worker-stack")
        self.assertEqual(groups["Page fault / memory bursts"][0][0], "fault-stack")

    def test_etw_rejects_non_csv_inputs_and_no_exports_cleanly(self):
        self.assertEqual(etw.csv_paths([self.dir]), [])
        with self.assertRaises(ValueError):
            etw.summarize([], "4744")


if __name__ == "__main__":
    unittest.main()
