"""cpu_profile.py names functions from a real module and tells waiting from running. Windows DLLs only."""
import ctypes
import json
import os
import runpy
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/dev/cpu_profile.py"))


@unittest.skipUnless(sys.platform == "win32", "reads Windows system DLLs")
class CpuProfileTests(unittest.TestCase):
    def frame(self, name, plus=4):
        """A "module+0xrva" string inside an ntdll function, as the profiler writes it."""
        library = ctypes.WinDLL("ntdll")
        address = ctypes.cast(getattr(library, name), ctypes.c_void_p).value
        return f"ntdll.dll+0x{address - library._handle + plus:x}"

    def test_names_states_and_shares(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            ntdll = Path(os.environ["SystemRoot"]) / "System32/ntdll.dll"
            rows = [{"qpc_freq": 1000, "tsc_per_ms": 1000, "every_ms": 4},
                    {"module": "ntdll.dll", "path": str(ntdll)}]
            # One thread: waiting with few cycles used, then running with a processor for the whole interval.
            for i, (name, cycles) in enumerate((("NtWaitForSingleObject", 0), ("NtWaitForSingleObject", 40),
                                                ("RtlAllocateHeap", 4040))):
                rows.append({"frame": i, "qpc": 100 + 4 * i, "elapsed_ms": 1.0, "tid": 7, "role": "main",
                             "cycles": cycles, "stack": [self.frame(name)], "py_stack": []})
            text = "".join(json.dumps(row) + "\n" for row in rows) + '{"frame": 9, "qp'
            (folder / "wot_cpu_opt_profile.jsonl").write_text(text, encoding="utf-8")
            threads = SCRIPT["Threads"]()
            threads.add(folder, 40, 140)
            self.assertEqual([s[0] for s in threads.samples["main"]], ["wait", "wait", "run"])
            self.assertEqual(threads.samples["main"][2][1][0][0], "ntdll!RtlAllocateHeap")
            report = SCRIPT["report"](threads, 5)
            self.assertIn("on a processor 50.5%", report)
            self.assertIn("ntdll!NtWaitForSingleObject", report)

    def test_demangle(self):
        self.assertEqual(SCRIPT["demangle"](".?AVPyScript@BW@@"), "BW::PyScript")
        self.assertEqual(SCRIPT["demangle"](".?AV?$SmartPointer@VFoo@@@BW@@"), "SmartPointer<>")


if __name__ == "__main__":
    unittest.main()
