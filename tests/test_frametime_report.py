"""Offline frame-time report: synthetic PresentMon and typeperf files only, never a real capture."""
import csv
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "textures" / "scripts"))
import frametime_report as fr  # noqa: E402

V2 = ["Application", "ProcessID", "SwapChainAddress", "PresentMode", "CPUStartQPC", "FrameTime", "CPUBusy",
      "GPUBusy", "DisplayedTime"]
QPC_HZ = 10_000_000


def frames(n, ms=6.0606, spikes=None, start_qpc=5_000_000, displayed=None):
    """n frames of a 165 FPS run; spikes maps frame index -> CPU interval in ms."""
    spikes = spikes or {}
    qpc, rows = start_qpc, []
    for i in range(n):
        ft = spikes.get(i, ms)
        shown = (displayed or {}).get(i, f"{ft:.4f}")
        rows.append({"Application": "WorldOfTanks.exe", "ProcessID": "100", "SwapChainAddress": "0xAAA",
                     "PresentMode": "Hardware: Independent Flip", "CPUStartQPC": str(qpc), "FrameTime": f"{ft:.4f}",
                     "CPUBusy": f"{ft - 0.5:.4f}", "GPUBusy": "5.0000", "DisplayedTime": shown})
        qpc += round(ft * QPC_HZ / 1000)
    return rows


class FrameTimeReportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, {"WOT_GAME_DIR": str(self.root / "game"),
                                      "WOT_GIM_DATA_DIR": str(self.root / "data")})
        env.start()
        self.addCleanup(env.stop)

    def write(self, name, rows, header=V2, bom=False):
        path = self.root / name
        with open(path, "w", newline="", encoding="utf-8-sig" if bom else "utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=header, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
        return str(path)

    def test_percentiles_spike_counts_and_their_timestamps(self):
        n = 20_000  # about 121 s at 165 FPS
        spikes = {5_000: 13.0, 9_000: 19.0, 15_000: 40.0}
        rep = fr.summarize(fr.Capture(self.write("a.csv", frames(n, spikes=spikes), bom=True)), 165)
        cpu = rep["cpu"]
        self.assertEqual((cpu["frames"], cpu["valid"], cpu["missing"]), (n, n, 0))
        self.assertAlmostEqual(cpu["median"], 6.0606, places=3)
        self.assertEqual((cpu["over_2x"], cpu["over_3x"]), (3, 2))  # budget 6.06 ms: >12.12 and >18.18
        minutes = rep["duration_s"] / 60
        self.assertAlmostEqual(cpu["over_3x_per_min"], round(2 / minutes, 3), places=3)
        self.assertEqual(cpu["max"], 40.0)
        self.assertTrue(cpu["p99_9_reliable"])
        largest = cpu["largest"]
        self.assertEqual([s["ms"] for s in largest[:3]], [40.0, 19.0, 13.0])
        # the 40 ms frame starts after 14,999 regular frames and the two earlier spikes
        expected_t = (14_997 * 6.0606 + 13.0 + 19.0) / 1000
        self.assertAlmostEqual(largest[0]["t_s"], expected_t, places=1)
        self.assertEqual(largest[0]["GPUBusy"], 5.0)

    def test_frames_never_shown_are_not_zero_and_missing_cpu_values_are_counted(self):
        rows = frames(2_000, displayed={10: "NA", 11: "NA"})
        rows[20]["FrameTime"] = "NA"
        rep = fr.summarize(fr.Capture(self.write("na.csv", rows)), 165)
        self.assertEqual(rep["display"]["not_displayed"], 2)
        self.assertEqual(rep["cpu"]["missing"], 1)
        self.assertGreater(min(s["ms"] for s in rep["display"]["largest"]), 6.0)
        self.assertFalse(rep["cpu"]["p99_9_reliable"])  # 2,000 frames can't carry p99.9
        self.assertTrue(rep["cpu"]["p99_reliable"])

    def test_presentmon_1_dropped_frames_and_seconds_time_base(self):
        header = ["Application", "ProcessID", "SwapChainAddress", "TimeInSeconds", "msBetweenPresents",
                  "msBetweenDisplayChange", "Dropped"]
        rows, t = [], 0.0
        for i in range(500):
            rows.append({"Application": "WorldOfTanks.exe", "ProcessID": "7", "SwapChainAddress": "0x1",
                         "TimeInSeconds": f"{t:.6f}", "msBetweenPresents": "8.0",
                         "msBetweenDisplayChange": "0.0" if i % 100 == 0 else "8.0", "Dropped": "1" if i % 100 == 0 else "0"})
            t += 0.008
        cap = fr.Capture(self.write("v1.csv", rows, header))
        rep = fr.summarize(cap, 120)
        self.assertEqual((cap.cpu_field, cap.display_field, cap.time_field),
                         ("msBetweenPresents", "msBetweenDisplayChange", "TimeInSeconds"))
        self.assertEqual(rep["display"]["not_displayed"], 5)
        self.assertEqual(rep["display"]["median"], 8.0)

    def test_cpu_start_time_in_milliseconds_is_detected_and_a_wrong_qpc_rate_stops(self):
        header = ["Application", "ProcessID", "SwapChainAddress", "CPUStartTime", "FrameTime", "DisplayedTime"]
        rows = [{"Application": "WorldOfTanks.exe", "ProcessID": "1", "SwapChainAddress": "0x1",
                 "CPUStartTime": f"{i * 10.0:.3f}", "FrameTime": "10.0", "DisplayedTime": "10.0"} for i in range(300)]
        cap = fr.Capture(self.write("ms.csv", rows, header))
        self.assertAlmostEqual(cap.times[-1], 2.99, places=3)
        with self.assertRaisesRegex(ValueError, "qpc-hz"):
            fr.Capture(self.write("qpc.csv", frames(1_000)), qpc_hz=3_000_000)

    def test_one_process_and_its_busiest_swap_chain_only(self):
        rows = frames(1_000)
        other = [dict(r, SwapChainAddress="0xBBB", FrameTime="50.0") for r in frames(100)]
        cap = fr.Capture(self.write("chains.csv", rows + other))
        self.assertEqual((cap.swap_chain, cap.other_chains), ("0xAAA", {"0xBBB": 100}))
        self.assertLess(fr.summarize(cap, 165)["cpu"]["max"], 7)
        second = [dict(r, ProcessID="200") for r in frames(1_000)]
        path = self.write("two.csv", rows + second)
        with self.assertRaisesRegex(ValueError, "never mixed"):
            fr.Capture(path)
        self.assertEqual(fr.Capture(path, pid="200").pid, "200")
        launcher = [dict(r, Application="wgc.exe") for r in frames(10)]
        with self.assertRaisesRegex(ValueError, "no frames"):
            fr.Capture(self.write("other.csv", launcher))

    def test_window_and_excluded_ranges(self):
        rows = frames(16_500, spikes={1_000: 30.0, 8_250: 30.0, 16_000: 30.0})  # ~6 s, ~50 s, ~97 s
        cap = fr.Capture(self.write("win.csv", rows))
        rep = fr.summarize(cap, 165, start=10, end=90, exclude=fr.parse_ranges(["45-55"]))
        self.assertEqual(rep["cpu"]["over_3x"], 0)
        self.assertAlmostEqual(rep["duration_s"], 70, delta=0.1)
        self.assertEqual(fr.summarize(cap, 165, start=10, end=90)["cpu"]["over_3x"], 1)
        with self.assertRaises(ValueError):
            fr.parse_ranges(["5-5"])
        with self.assertRaisesRegex(ValueError, "doesn't cover"):
            fr.summarize(cap, 165, start=500)

    def test_counters_line_up_by_wall_clock_and_keep_only_the_game_process(self):
        start = datetime(2026, 12, 12, 20, 0, 0)
        header = ["Application", "ProcessID", "SwapChainAddress", "CPUStartDateTime", "FrameTime", "DisplayedTime"]
        rows, t = [], start
        for i in range(2_000):
            ft = 30.0 if i == 1_000 else 6.0606
            rows.append({"Application": "WorldOfTanks.exe", "ProcessID": "4242", "SwapChainAddress": "0x1",
                         "CPUStartDateTime": t.strftime("%Y-%m-%d %H:%M:%S.%f") + "123", "FrameTime": f"{ft}",
                         "DisplayedTime": f"{ft}"})
            t += timedelta(milliseconds=ft)
        cap = fr.Capture(self.write("dt.csv", rows, header))
        counters = self.root / "typeperf.csv"
        with open(counters, "w", newline="") as f:
            w = csv.writer(f, quoting=csv.QUOTE_ALL)
            w.writerow(["(PDH-CSV 4.0)", r"\\PC\GPU Process Memory(pid_4242_luid_0x0_0x1_phys_0)\Local Usage",
                        r"\\PC\GPU Process Memory(pid_9999_luid_0x0_0x1_phys_0)\Local Usage",
                        r"\\PC\GPU Adapter Memory(luid_0x0_0x1_phys_0)\Dedicated Usage"])
            for s in range(-1, 15):
                when = start + timedelta(seconds=s)
                w.writerow([when.strftime("%m/%d/%Y %H:%M:%S.%f")[:-3], str(1e9 + s), "5", " "])
            f.write("Exiting, please wait...\n")
        c = fr.Counters(str(counters), cap.pid)
        self.assertEqual(c.names, [r"GPU Process Memory(pid_4242_luid_0x0_0x1_phys_0)\Local Usage",
                                   r"GPU Adapter Memory(luid_0x0_0x1_phys_0)\Dedicated Usage"])
        rep = fr.summarize(cap, 165, counters=c)
        stall = rep["cpu"]["largest"][0]
        self.assertEqual(stall["ms"], 30.0)
        self.assertEqual(stall["counters"][r"GPU Process Memory(pid_4242_luid_0x0_0x1_phys_0)\Local Usage"], 1e9 + 6)
        self.assertIsNone(stall["counters"][r"GPU Adapter Memory(luid_0x0_0x1_phys_0)\Dedicated Usage"])
        window = rep["counters"][r"GPU Adapter Memory(luid_0x0_0x1_phys_0)\Dedicated Usage"]
        self.assertEqual(window["missing"], rep["counters"]["samples"])
        late = fr.Counters(str(counters), cap.pid)
        late.samples = [(w + timedelta(hours=1), s) for w, s in late.samples]  # a UTC/local mix-up
        rep = fr.summarize(cap, 165, counters=late)
        self.assertIsNone(rep["cpu"]["largest"][0]["counters"])
        self.assertIn("don't overlap", rep["counters"]["note"])

    def test_counters_need_wall_clock_times(self):
        cap = fr.Capture(self.write("q.csv", frames(500)))
        counters = self.root / "c.csv"
        counters.write_text('"(PDH-CSV 4.0)","\\\\PC\\X\\Y"\n"12/12/2026 20:00:00.000","1"\n')
        rep = fr.summarize(cap, 165, counters=fr.Counters(str(counters), cap.pid))
        self.assertIn("date_time", rep["counters"]["note"])
        self.assertNotIn("counters", rep["cpu"]["largest"][0])

    def dated(self, name, n, start, spikes=None):
        header = ["Application", "ProcessID", "SwapChainAddress", "CPUStartDateTime", "FrameTime", "DisplayedTime"]
        rows, t = [], start
        for i in range(n):
            ft = (spikes or {}).get(i, 6.0606)
            rows.append({"Application": "WorldOfTanks.exe", "ProcessID": "1", "SwapChainAddress": "0x1",
                         "CPUStartDateTime": t.strftime("%Y-%m-%d %H:%M:%S.%f"), "FrameTime": f"{ft}",
                         "DisplayedTime": f"{ft}"})
            t += timedelta(milliseconds=ft)
        return self.write(name, rows, header)

    def test_game_log_battle_start_becomes_time_zero(self):
        start = datetime(2026, 12, 11, 11, 47, 50)
        path = self.dated("battle.csv", 5_000, start, spikes={2_000: 30.0})  # ~30 s capture
        log = self.root / "game.log"
        log.write_text(
            "[2026-12-11 11:40:00.000] [INFO] [Main] [SCRIPT] [Avatar] log battle loading finished, arena period: 1\n"
            "[2026-12-11 11:47:59.043] [INFO] [Main] [SCRIPT] [Avatar] log battle loading finished, arena period: 1\n"
            "[2026-12-11 11:47:59.062] [INFO] [Main] [C++] Total space loading time = 4.485000 seconds\n",
            encoding="utf-8")
        cap = fr.Capture(path)
        cap.anchor_to_battle(str(log))
        self.assertEqual(cap.space_loading_s, 4.485)
        self.assertAlmostEqual(cap.times[0], -9.043, places=3)
        rep = fr.summarize(cap, 165, start=0, end=10)
        self.assertEqual(rep["time_zero"], "battle start (game.log)")
        spike_t = (2_000 * 6.0606) / 1000 - 9.043
        self.assertAlmostEqual(rep["cpu"]["largest"][0]["t_s"], round(spike_t, 3), places=2)
        log.write_text(log.read_text(encoding="utf-8") + log.read_text(encoding="utf-8").splitlines()[1] + "\n",
                       encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "2 battle starts"):
            fr.Capture(path).anchor_to_battle(str(log))
        with self.assertRaisesRegex(ValueError, "date_time"):
            fr.Capture(self.write("qpc.csv", frames(500))).anchor_to_battle(str(log))

    def test_compare_withholds_runs_with_different_time_zeros(self):
        start = datetime(2026, 12, 11, 11, 47, 50)
        self.dated("a.csv", 2_000, start)
        self.write("b.csv", frames(2_000))
        (self.root / "game.log").write_text(
            "[2026-12-11 11:47:55.000] [INFO] [Main] [SCRIPT] [Avatar] log battle loading finished\n", encoding="utf-8")
        manifest = self.root / "runs.csv"
        manifest.write_text("variant,run,file,start,end,game_log\nx,1,a.csv,0,6,game.log\ny,1,b.csv,0,6,\n")
        verdict = fr.compare(str(manifest), 165, "x")["variants"]["y"]["verdict"]
        self.assertTrue(verdict.startswith("withheld"), verdict)
        self.assertIn("give every run a game_log", verdict)

    def manifest(self, runs, start=0, end=70, exclude=None):
        """runs: (variant, run, rows, first_load); exclude maps a run name to its exclude text."""
        path = self.root / "runs.csv"
        lines = ["variant,run,file,first_load,start,end,exclude"]
        for variant, run, rows, first in runs:
            name = f"{variant}_{run}.csv"
            self.write(name, rows)
            ex = (exclude or {}).get(f"{variant}_{run}", "")
            lines.append(f"{variant},{run},{name},{'yes' if first else ''},{start},{end},{ex}")
        path.write_text("\n".join(lines) + "\n")
        return str(path)

    # --- regression tests for the 2026-12-12 Codex review ---

    def test_elapsed_time_subtracts_the_union_of_clipped_exclusions_once(self):
        cap = fr.Capture(self.write("hundred.csv", frames(10_001, ms=10.0, spikes={5_000: 40.0})))
        self.assertAlmostEqual(cap.times[-1], 100.03, places=2)

        def duration(exclude, start=0.0, end=100.0):
            return fr.summarize(cap, 165, start, end, fr.parse_ranges(exclude))["duration_s"]
        self.assertAlmostEqual(duration(["0-20"]), 80, places=3)            # leading
        self.assertAlmostEqual(duration(["10-30", "20-40"]), 70, places=3)  # overlapping
        self.assertAlmostEqual(duration(["10-20;20-30"]), 80, places=3)     # adjacent
        self.assertAlmostEqual(duration(["90-120"]), 90, places=3)          # trailing, past the window
        self.assertAlmostEqual(duration(["200-300"]), 100, places=3)        # outside the window
        self.assertAlmostEqual(duration(["30-40", "10-20"]), 80, places=3)  # unsorted
        # the window itself is clipped to what the capture covers
        rep = fr.summarize(cap, 165, -50, 500)
        self.assertAlmostEqual(rep["duration_s"], cap.times[-1], places=3)
        self.assertEqual(rep["effective_window_s"], [0.0, round(cap.times[-1], 3)])
        # the 40 ms spike at ~50 s is one event in 70 counted seconds
        rep = fr.summarize(cap, 165, 0, 100, fr.parse_ranges(["10-30", "20-40"]))
        self.assertEqual(rep["cpu"]["over_3x"], 1)
        self.assertAlmostEqual(rep["cpu"]["over_3x_per_min"], round(1 / (70 / 60), 3), places=3)
        self.assertEqual(rep["excluded_ranges_s"], [[10.0, 40.0]])
        # frames on an exclusion's start are out, on its end are back in
        rep = fr.summarize(cap, 165, 0, 100, fr.parse_ranges(["10-20"]))
        self.assertEqual(rep["cpu"]["frames"], len([t for t in cap.times if 0 <= t <= 100 and not 10 <= t < 20]))
        for bad in (["0-100"], ["0-200"]):
            with self.assertRaisesRegex(ValueError, "nothing left"):
                fr.summarize(cap, 165, 0, 100, fr.parse_ranges(bad))
        with self.assertRaisesRegex(ValueError, "doesn't cover"):
            fr.summarize(cap, 165, 150, 200)
        with self.assertRaisesRegex(ValueError, "doesn't cover"):
            fr.summarize(cap, 165, 50, 50)

    def segment_runs(self, n_frames=12_000):
        def run(seed):
            return frames(n_frames, spikes={500 + i * 900 + seed: 25.0 for i in range(10)})
        runs = [("base", f"r{i}", run(i), False) for i in range(3)]
        runs += [("cand", f"r{i}", run(i + 20), False) for i in range(3)]
        return runs

    def test_compare_withholds_verdicts_for_different_replay_segments(self):
        runs = self.segment_runs()
        ok = fr.compare(self.manifest(runs), 165, "base")["variants"]["cand"]["verdict"]
        self.assertTrue(ok.startswith("inconclusive"), ok)
        # a candidate capture that ends before the window does
        short = list(runs)
        short[4] = ("cand", "r1", frames(9_000, spikes={500: 25.0}), False)
        v = fr.compare(self.manifest(short), 165, "base")["variants"]["cand"]
        self.assertTrue(v["verdict"].startswith("withheld"), v["verdict"])
        self.assertIn("ends early", v["verdict"])
        # a baseline run with another exclusion withholds every verdict
        result = fr.compare(self.manifest(runs, exclude={"base_r2": "20-30"}), 165, "base")
        self.assertIn("base r2", result["variants"]["cand"]["verdict"])
        self.assertTrue(result["variants"]["cand"]["verdict"].startswith("withheld"))
        # first loads may differ: they are listed apart and never checked against the segment
        first = runs + [("base", "first", frames(9_000, spikes={7: 25.0}), True)]
        v = fr.compare(self.manifest(first), 165, "base")["variants"]
        self.assertEqual(v["base"]["first_loads"], ["first"])
        self.assertTrue(v["cand"]["verdict"].startswith("inconclusive"), v["cand"]["verdict"])
        # no end in the manifest means every run ends wherever its capture ended
        open_end = fr.compare(self.manifest(runs, end=""), 165, "base")["variants"]["cand"]["verdict"]
        self.assertIn("no end", open_end)

    def test_unreliable_p99_never_decides(self):
        def short(slow):  # 800 frames: p99 rests on 8 frames
            return frames(800, spikes={i: 9.0 for i in range(0, 800, 800 // slow)})
        runs = [("base", f"r{i}", short(20 + i), False) for i in range(3)]
        runs += [("cand", f"r{i}", short(1 + i), False) for i in range(3)]
        v = fr.compare(self.manifest(runs, end=4), 165, "base")["variants"]["cand"]
        self.assertTrue(v["verdict"].startswith("insufficient evidence"), v["verdict"])
        self.assertIn("p99", v["verdict"])
        self.assertFalse(v["p99_reliable"])

    def test_cpu_and_display_reliability_are_judged_separately(self):
        def run(seed, slow):
            rows = frames(3_000, spikes={500 + i * 40 + seed: 9.0 for i in range(slow)})
            for i, row in enumerate(rows):
                if i % 4:  # three of four frames never reach the screen
                    row["DisplayedTime"] = "NA"
            return rows
        runs = [("base", f"r{i}", run(i, 60), False) for i in range(3)]
        runs += [("cand", f"r{i}", run(i, 2 + i), False) for i in range(3)]
        path = self.manifest(runs, end=17)
        cpu = fr.compare(path, 165, "base", interval="cpu")["variants"]["cand"]
        display = fr.compare(path, 165, "base", interval="display")["variants"]["cand"]
        self.assertTrue(cpu["verdict"].startswith("better"), cpu["verdict"])
        self.assertIn("p99", cpu["verdict"])
        self.assertIn("p99.9 left out", cpu["verdict"])
        self.assertTrue(display["verdict"].startswith("insufficient evidence"), display["verdict"])

    def test_compare_needs_three_warm_runs_and_keeps_first_loads_apart(self):
        def run(n_spikes, seed):
            return frames(12_000, spikes={500 + i * 900 + seed: 25.0 for i in range(n_spikes)})
        runs = [("base", f"r{i}", run(10, i), False) for i in range(3)]
        runs += [("base", "first", frames(12_000, spikes={300 + i * 250: 25.0 for i in range(40)}), True)]
        runs += [("fewer", f"r{i}", run(2, i + 60), False) for i in range(3)]
        runs += [("more", f"r{i}", run(13, i + 40), False) for i in range(3)]
        runs += [("same", f"r{i}", run(10 - i % 2, i + 20), False) for i in range(3)]
        runs += [("short", "r0", run(1, 0), False)]
        result = fr.compare(self.manifest(runs), 165, "base")
        v = result["variants"]
        self.assertEqual(v["base"]["warm_runs"], 3)
        self.assertEqual(v["base"]["first_loads"], ["first"])
        self.assertEqual(v["base"]["over_3x_per_min"]["max"], v["base"]["over_3x_per_min"]["min"])  # first load left out
        self.assertTrue(v["fewer"]["verdict"].startswith("better"), v["fewer"]["verdict"])
        self.assertTrue(v["more"]["verdict"].startswith("worse"), v["more"]["verdict"])
        self.assertTrue(v["same"]["verdict"].startswith("inconclusive"), v["same"]["verdict"])
        self.assertIn("needs 3 eligible warm runs", v["short"]["verdict"])
        self.assertIn("| base | first | yes |", fr.format_compare(result))

    def test_the_same_capture_is_never_counted_twice(self):
        rows = frames(500)
        path = self.root / "runs.csv"
        self.write("a.csv", rows)
        self.write("b.csv", rows)
        path.write_text("variant,run,file\nx,1,a.csv\ny,1,b.csv\n")
        with self.assertRaisesRegex(ValueError, "never counted twice"):
            fr.read_manifest(str(path))

    def test_cli_writes_only_the_json_it_was_given(self):
        csv_path = self.write("cli.csv", frames(3_000, spikes={100: 20.0}))
        out = self.root / "report.json"
        before = set(self.root.iterdir())
        with patch("sys.stdout"):
            self.assertEqual(fr.main(["run", csv_path, "--fps-cap", "165", "--json", str(out)]), 0)
        self.assertEqual(set(self.root.iterdir()) - before, {out})
        self.assertIn('"over_3x": 1', out.read_text())


if __name__ == "__main__":
    unittest.main()
