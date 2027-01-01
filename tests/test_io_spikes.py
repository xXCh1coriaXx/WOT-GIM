"""io_spikes.py joins the IoTrace columns, the replay clock, the log and a package's table."""
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/dev/io_spikes.py"
KINDS = ("open", "stat", "read", "write", "map", "unpack", "valloc", "heap")
COLUMNS = ["frame_idx", "qpc_start", "frame_ms", "work_ms", "present_ms", "tid", "main_cpu_ms", "render_cpu_ms", "main_core"]
COLUMNS += [f"{who}_{kind}_{unit}" for who in ("io", "other") for kind in KINDS for unit in ("n", "kb", "ms")]
COLUMNS += ["io_smallheap_n", "io_smallheap_ms", "page_faults"]


class IoSpikesTests(unittest.TestCase):
    def run_script(self, folder, *args):
        return subprocess.run([sys.executable, str(SCRIPT), str(folder), *args], capture_output=True, text=True)

    def test_shares_and_file_names(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            package = folder / "a.pkg"
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr("first.dds", b"1" * 500)
                archive.writestr("second.model", b"2" * 500)
            rows = []
            for i in range(20):
                row = dict.fromkeys(COLUMNS, 0) | {"frame_idx": i, "qpc_start": 5000 + 1_010_000 + i * 50, "frame_ms": 5,
                                                   "work_ms": 4, "present_ms": 1}
                if i == 7:
                    row |= {"frame_ms": 20, "work_ms": 19, "io_read_ms": 4, "io_read_kb": 64, "io_unpack_ms": 2,
                            "io_heap_ms": 1, "io_smallheap_ms": 1, "page_faults": 9}
                rows.append(",".join(str(row[name]) for name in COLUMNS))
            (folder / "wot_cpu_opt_frames.csv").write_text("\n".join([",".join(COLUMNS), *rows, "20,99"]))
            (folder / "raw.json").write_text(json.dumps({"start_qpc": 5000, "hz": 10000}))
            (folder / "wot_cpu_opt.log").write_text(
                "[   1.000] io frame=7 20.00 ms\n"
                f"[   1.000] io frame=7 main read 4.0000 ms 65536 B at 700 status 00000000 \\??\\{package}\n")
            result = self.run_script(folder, "--over", "12", "--files")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("long frames: 1 frames, 20.00 ms each; file 20.0%  unpack 10.0%  alloc 10.0%  rest 60.0%", result.stdout)
            self.assertIn("all others : 19 frames, 5.00 ms each; file 0.0%", result.stdout)
            self.assertIn("101.035", result.stdout)
            self.assertIn("a.pkg:second.model", result.stdout)

    def test_a_run_without_the_switch_is_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "wot_cpu_opt_frames.csv").write_text("frame_idx,qpc_start\n0,1\n")
            result = self.run_script(temp)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("IoTrace=1", result.stderr)


if __name__ == "__main__":
    unittest.main()
