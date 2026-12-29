"""Where the game's threads spend their time, from a CPU optimizer profile.

    python scripts/dev/cpu_profile.py D:/bench/steady1 [D:/bench/steady2]

A run folder holds what replay_bench.py wrote with --cpu Profile=1 --cpu ProfileEveryMs=4: the samples
(wot_cpu_opt_profile.jsonl, or the .json of long frames only), the frames (wot_cpu_opt_frames.csv) and raw.json.
For the main, render and TBB worker threads it prints how much of the time each was on a processor, what it was
running or waiting for, and what the long frames do differently. Function names come from each module's export table,
the manifest's addresses, the EXE's C++ type information and the strings a function refers to, so a name in quotes
is a hint, not a symbol.
"""
import argparse
import bisect
import csv
import json
import re
import struct
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from client_remap import Pe  # noqa: E402

WAITS = {"NtWaitForSingleObject", "NtWaitForMultipleObjects", "NtDelayExecution", "NtWaitForAlertByThreadId",
         "NtRemoveIoCompletion", "NtRemoveIoCompletionEx", "NtWaitForWorkViaWorkerFactory", "NtYieldExecution",
         "NtWaitForKeyedEvent", "NtSignalAndWaitForSingleObject", "NtUserMsgWaitForMultipleObjectsEx",
         "NtUserGetMessage", "NtGdiDdDDIWaitForSynchronizationObjectFromCpu",
         "NtGdiDdDDIWaitForSynchronizationObject2", "NtGdiDdDDIWaitForVerticalBlankEvent"}
FILES = {"NtReadFile", "NtWriteFile", "NtCreateFile", "NtOpenFile", "NtQueryAttributesFile",
         "NtQueryFullAttributesFile", "NtQueryInformationFile", "NtQueryDirectoryFile", "NtQueryDirectoryFileEx",
         "NtMapViewOfSection", "NtUnmapViewOfSection", "NtClose", "NtSetInformationFile", "NtFlushBuffersFile"}
# KWAIT_REASON values that show up in a game; others print as numbers.
WAIT_REASONS = {0: "Executive", 2: "PageIn", 4: "DelayExecution", 6: "UserRequest", 13: "WrUserRequest",
                15: "WrQueue", 28: "WrPushLock", 30: "WrQuantumEnd", 31: "WrDispatchInt", 32: "WrPreempted",
                33: "WrYieldExecution", 37: "WrAlertByThreadId"}
# Modules whose time belongs to whoever called them.
SYSTEM = {"ntdll", "kernel32", "kernelbase", "ucrtbase", "vcruntime140", "vcruntime140_1", "msvcp140", "win32u",
          "user32", "gdi32", "gdi32full", "combase", "advapi32", "msvcrt"}


class Image:
    """Names for addresses inside one module file."""

    def __init__(self, path: Path, extra: dict | None = None):
        data = self.data = path.read_bytes()
        self.pe = Pe(data)
        optional = struct.unpack_from("<I", data, 0x3C)[0] + 24
        self.base = struct.unpack_from("<Q", data, optional + 24)[0]
        self.names = self._exports(*struct.unpack_from("<II", data, optional + 112))
        self.export_rvas = sorted(self.names)
        rva, size = struct.unpack_from("<II", data, optional + 112 + 8 * 3)
        self.functions = [struct.unpack_from("<III", data, self.pe.raw_of(rva) + at) for at in range(0, size, 12)] if rva else []
        self.begins = [f[0] for f in self.functions]
        self.names.update(extra or {})
        self._types = None

    def _text(self, rva: int) -> str:
        start = self.pe.raw_of(rva)
        return self.data[start:self.data.index(b"\0", start)].decode("latin-1")

    def _exports(self, rva: int, size: int) -> dict:
        if not rva:
            return {}
        at = self.pe.raw_of(rva)
        count, functions, names, ordinals = struct.unpack_from("<IIII", self.data, at + 24)
        found = {}
        for i in range(count):
            name = self._text(struct.unpack_from("<I", self.data, self.pe.raw_of(names) + 4 * i)[0])
            index = struct.unpack_from("<H", self.data, self.pe.raw_of(ordinals) + 2 * i)[0]
            address = struct.unpack_from("<I", self.data, self.pe.raw_of(functions) + 4 * index)[0]
            if not (name.startswith("Zw") and address in found):  # ntdll exports each call as Nt and Zw
                found[address] = name
        return found

    def _function(self, rva: int):
        i = bisect.bisect_right(self.begins, rva) - 1
        return self.functions[i] if i >= 0 and rva < self.functions[i][1] else None

    def start_of(self, rva: int) -> int | None:
        """The start of the function holding rva; parts split off by the compiler point back to it."""
        entry = self._function(rva)
        for _ in range(8):
            if entry is None:
                return None
            if entry[2] & 1:  # the entry points at another entry
                entry = struct.unpack_from("<III", self.data, self.pe.raw_of(entry[2] - 1))
                continue
            at = self.pe.raw_of(entry[2])
            if not self.data[at] >> 3 & 4:  # no chained info
                break
            at += 4 + 2 * ((self.data[at + 2] + 1) & ~1)
            entry = struct.unpack_from("<III", self.data, at)
        return entry[0]

    def name(self, rva: int) -> tuple[str, int | None]:
        start = self.start_of(rva)
        if start is not None:
            return self.names.get(start) or self.types().get(start) or f"sub_{start:x}", start
        # Code without unwind data, such as a system call stub: the export just below it.
        i = bisect.bisect_right(self.export_rvas, rva) - 1
        if i >= 0 and rva - self.export_rvas[i] < 0x40:
            return self.names[self.export_rvas[i]], None
        return f"at_{rva:x}", None

    def types(self) -> dict:
        """Virtual functions named Class::vfN, read from the module's C++ type information."""
        if self._types is None:
            self._types = {}
            sections = {s[0]: s for s in self.pe.sections}
            if ".rdata" in sections and ".text" in sections:
                self._read_types(sections[".rdata"], sections[".text"])
        return self._types

    def _read_types(self, rdata, text):
        _, rva, vsize, raw, rsize = rdata
        qwords = memoryview(self.data)[raw:raw + (min(vsize, rsize) & ~7)].cast("Q")
        low, high = self.base + rva, self.base + rva + len(qwords) * 8
        code_low, code_high = self.base + text[1], self.base + text[1] + text[2]
        for i, value in enumerate(qwords):
            if not low <= value < high:
                continue
            locator = raw + (value - low)
            if locator + 24 > len(self.data):
                continue
            signature, _, _, descriptor, _, own = struct.unpack_from("<6I", self.data, locator)
            if signature != 1 or own != value - self.base:
                continue
            try:
                cls = demangle(self._text(descriptor + 16))
            except (ValueError, IndexError):
                continue
            slot = i + 1
            while slot < len(qwords) and code_low <= qwords[slot] < code_high:
                self._types.setdefault(qwords[slot] - self.base, f"{cls}::vf{slot - i - 1}")
                slot += 1

    def hint(self, start: int) -> str:
        """Up to two strings the function loads the address of."""
        entry = self._function(start)
        if entry is None:
            return ""
        begin, end = self.pe.raw_of(start), self.pe.raw_of(entry[1] - 1) + 1
        code, found = self.data[begin:min(end, begin + 6000)], []
        for match in re.finditer(rb"[\x48\x4c]\x8d[\x05\x0d\x15\x1d\x25\x2d\x35\x3d](.{4})", code, re.S):
            target = start + match.end() + struct.unpack("<i", match[1])[0]
            section = self.pe.section_at_rva(target)
            if section is None or section[0] != ".rdata":
                continue
            raw = self.pe.raw_of(target)
            text = re.match(rb"[\x20-\x7e]{5,120}\x00", self.data[raw:raw + 121])
            if text:
                value = text[0][:-1].decode("ascii")
                value = value.replace("/", "\\").split("\\")[-1] if value.count("\\") + value.count("/") > 2 else value
                if value not in found:
                    found.append(value[:60])
            if len(found) == 2:
                break
        return " ".join(f'"{value}"' for value in found)


def demangle(name: str) -> str:
    """".?AVPyScript@BW@@" -> "BW::PyScript"; a template keeps only its own name."""
    body = name[4:]
    if body.startswith("?$"):
        return body[2:].split("@")[0] + "<>"
    return "::".join(reversed([part for part in body.split("@") if part]))


class Symbols:
    """Labels like wot!sub_1a2b for the "module+0xrva" strings of a profile."""

    def __init__(self, modules: dict, options: dict):
        self.paths, self.short, self.images, self.cache = {}, {}, {}, {}
        manifest = ROOT / "shadows/proxy/generated_manifest.h"
        known = {int(rva, 16): name.lower() for name, rva in re.findall(
            r"RVA_CPU_(\w+) = 0x([0-9a-f]+)u", manifest.read_text(encoding="utf-8") if manifest.exists() else "")}
        game = Path(options.get("game") or r"C:\Games\World_of_Tanks_EU")
        exe = options.get("exe")
        stock = sorted(game.glob(".shadow-port/*/WorldOfTanks.exe.bak"))
        for key, path in modules.items():
            path = Path(path)
            stem = path.stem.lower()
            ours = path.parent.name.lower() == "win64"
            if stem == "worldoftanks":
                stem = "wot"  # a stock run restores another EXE afterwards, so read the one that ran
                path = Path(exe) if exe not in (None, "None") else (stock[-1] if stock else path)
            elif ours and stem in ("d3d11", "version"):
                option = "proxy_dll" if stem == "d3d11" else "cpu_dll"
                stem = "proxy" if stem == "d3d11" else "cpuopt"
                path = Path(options.get(option) or path)
            self.short[key], self.paths[key] = stem, (path, known if stem == "wot" else None)

    def image(self, key: str) -> Image | None:
        if key not in self.images:
            path, extra = self.paths.get(key, (None, None))
            try:
                self.images[key] = Image(path, extra) if path else None
            except (OSError, ValueError, struct.error):
                self.images[key] = None
        return self.images[key]

    def resolve(self, frame: str, is_return: bool) -> tuple[str, str, str, int | None]:
        """(label, short module, function, function start)."""
        found = self.cache.get((frame, is_return))
        if found is None:
            key, _, rva = frame.rpartition("+")
            rva = int(rva, 16) - is_return  # a return address points past the call
            module = self.short.get(key, key.lower())
            image = self.image(key)
            name, start = image.name(rva) if image else (f"at_{rva:x}", None)
            found = self.cache[frame, is_return] = (f"{module}!{name}", module, name, start)
        return found

    def hint(self, label: str) -> str:
        for (frame, _), found in self.cache.items():
            if found[0] == label and found[3] is not None and found[2].startswith("sub_"):
                return self.image(frame.rpartition("+")[0]).hint(found[3])
        return ""


def read_profile(folder: Path) -> tuple[dict, dict, list]:
    lines = folder / "wot_cpu_opt_profile.jsonl"
    if not lines.exists():
        data = json.loads((folder / "wot_cpu_opt_profile.json").read_text(encoding="utf-8"))
        return data, data["modules"], data["samples"]
    header, modules, samples = None, {}, []
    with open(lines, encoding="utf-8") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                break  # the game was closed in the middle of this line
            if header is None:
                header = row
            elif "module" in row:
                modules[row["module"]] = row["path"]
            else:
                samples.append(row)
    return header, modules, samples


def read_frames(folder: Path, low: int, high: int) -> tuple[list, list]:
    path = folder / "wot_cpu_opt_frames.csv"
    if not path.exists():
        return [], []
    with open(path, newline="", encoding="utf-8") as stream:
        rows = sorted((int(r["qpc_start"]), float(r["frame_ms"])) for r in csv.DictReader(stream)
                      if r["tid"] and low <= int(r["qpc_start"]) < high)
    return [r[0] for r in rows], [r[1] for r in rows]


class Threads:
    """Everything counted for one run or several."""

    def __init__(self):
        self.samples = defaultdict(list)  # role -> (state, chain, python, frame_ms)
        self.cycles = defaultdict(lambda: [0.0, 0.0, 0])  # (role, run, tid) -> [on processor ms, ms, switches]
        self.scheduler = defaultdict(Counter)  # role -> what the scheduler said at each sample
        self.priorities = defaultdict(Counter)
        self.paused = defaultdict(lambda: [0, 0])  # role -> [microseconds suspended by the profiler, samples]
        self.frames = []
        self.symbols = None

    def add(self, folder: Path, begin: float, end: float):
        header, modules, samples = read_profile(folder)
        raw = json.loads((folder / "raw.json").read_text(encoding="utf-8")) if (folder / "raw.json").exists() else None
        freq, tsc = header["qpc_freq"], header["tsc_per_ms"]
        low, high = 0, 1 << 62
        if raw:
            low, high = (raw["start_qpc"] + int(t * raw["hz"]) for t in (begin, end))
        starts, lengths = read_frames(folder, low, high)
        self.frames += lengths
        symbols = self.symbols = Symbols(modules, raw["options"] if raw else {})
        last = {}
        for sample in samples:
            qpc, tid, role = sample["qpc"], sample["tid"], sample["role"]
            before, last[tid] = last.get(tid), (qpc, sample["cycles"], sample.get("switches", 0))
            if not low <= qpc < high:
                continue
            if before and 0 < qpc - before[0] < freq / 20:
                counted = self.cycles[role, str(folder), tid]
                counted[0] += (sample["cycles"] - before[1]) / tsc
                counted[1] += (qpc - before[0]) * 1000 / freq
                counted[2] += sample.get("switches", 0) - before[2]
            if "paused_us" in sample:
                self.paused[role][0] += sample["paused_us"]
                self.paused[role][1] += 1
            chain = tuple(symbols.resolve(frame, depth > 0) for depth, frame in enumerate(sample["stack"]))
            top = chain[0][2]
            state = "wait" if top in WAITS else "file" if top in FILES else "run"
            i = bisect.bisect_right(starts, qpc) - 1
            frame_ms = lengths[i] if i >= 0 and qpc < starts[i] + lengths[i] * freq / 1000 else None
            python = sample["py_stack"] if any(c[1] == "python27" for c in chain) else []
            self.samples[role].append((state, chain, python, frame_ms))
            if sample.get("state", 255) != 255:
                code = sample["state"]
                seen = "running" if code == 2 else "ready" if code in (1, 3, 7) else (
                    f"waiting {WAIT_REASONS.get(sample['wait'], sample['wait'])}" if code == 5 else f"state {code}")
                self.scheduler[role][seen] += 1
                self.priorities[role][sample["priority"]] += 1


def owner(chain) -> str:
    return next((module for _, module, _, _ in chain if module not in SYSTEM), chain[-1][1])


def share(counter: Counter, total: int, limit: int, note=lambda key: "") -> str:
    return "\n".join(f"  {count / total:6.2%}  {key} {note(key)}".rstrip() for key, count in counter.most_common(limit))


def chain_label(chain, names: int = 6) -> str:
    """The waiting call, then the first callers that are not system code."""
    labels = [chain[0][0]]
    labels += [label for label, module, _, _ in chain[1:] if module not in SYSTEM][:names]
    return " < ".join(labels)


def report(threads: Threads, limit: int) -> str:
    out, symbols = [], threads.symbols
    frames = sorted(threads.frames)
    if frames:
        out.append(f"{len(frames)} frames, mean {sum(frames) / len(frames):.2f} ms, {sum(f > 7 for f in frames)} over 7 ms, "
                   f"{sum(f > 12 for f in frames)} over 12 ms (profiled runs are not timing runs)")
    for role in ("main", "render", "worker"):
        samples = threads.samples.get(role)
        if not samples:
            continue
        busy = [sum(v[i] for k, v in threads.cycles.items() if k[0] == role) for i in (0, 1)]
        states = Counter(s[0] for s in samples)
        running = [s for s in samples if s[0] == "run"]
        out.append(f"\n## {role}: {len(samples)} samples, on a processor {busy[0] / busy[1] if busy[1] else 0:.1%}; "
                   + ", ".join(f"{state} {count / len(samples):.1%}" for state, count in states.most_common()))
        if role == "worker":
            each = sorted((v[0] / v[1] for k, v in threads.cycles.items() if k[0] == role and v[1]), reverse=True)
            out.append("  each worker on a processor: " + ", ".join(f"{value:.1%}" for value in each))
        total = len(samples)
        paused, taken = threads.paused.get(role, (0, 0))
        if taken and busy[1]:
            out.append(f"  the profiler held it {paused / taken:.0f} us per sample, "
                       f"{paused / 1000 / busy[1]:.1%} of its time")
        seen = threads.scheduler.get(role)
        if seen:
            switches = sum(v[2] for k, v in threads.cycles.items() if k[0] == role)
            out.append("  scheduler: " + ", ".join(f"{name} {n / sum(seen.values()):.1%}" for name, n in seen.most_common(6))
                       + f"; {switches / busy[1] * 1000 if busy[1] else 0:.0f} context switches/s"
                       + f"; priority {', '.join(str(p) for p, _ in threads.priorities[role].most_common(3))}")
        out.append("\nRunning, by the module that owns the work (% of all samples of this thread):\n"
                   + share(Counter(owner(s[1]) for s in running), total, 12))
        out.append("\nRunning, function at the top:\n"
                   + share(Counter(s[1][0][0] for s in running), total, limit, symbols.hint))
        inclusive = Counter(label for s in running for label in {c[0] for c in s[1] if c[1] not in SYSTEM})
        out.append("\nRunning, function anywhere on the stack:\n" + share(inclusive, total, limit, symbols.hint))
        stopped = [s for s in samples if s[0] != "run"]
        out.append("\nWaiting or in a file call, by caller:\n" + share(Counter(chain_label(s[1]) for s in stopped), total, 15))
        python = Counter(name for s in samples for name in set(s[2]))
        if python:
            out.append("\nPython functions on the stack:\n" + share(python, total, 15))
        long = [s for s in samples if s[3] is not None and s[3] > 7]
        if role != "worker" and len(long) >= 20:
            count = len(long)
            usual = Counter(s[1][0][0] for s in running)
            out.append(f"\nFrames over 7 ms ({count} samples): "
                       + ", ".join(f"{state} {n / count:.1%}" for state, n in Counter(s[0] for s in long).most_common()))
            tops = Counter(s[1][0][0] if s[0] == "run" else chain_label(s[1], 3) for s in long)
            out.append(share(tops, count, limit, lambda key: f"(all frames {usual[key] / total:.2%})" if key in usual else ""))
    return "\n".join(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--begin", type=float, default=40, help="seconds after the battle loaded")
    parser.add_argument("--end", type=float, default=140)
    parser.add_argument("--top", type=int, default=30)
    args = parser.parse_args()
    threads = Threads()
    for folder in args.runs:
        threads.add(folder, args.begin, args.end)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(report(threads, args.top))


if __name__ == "__main__":
    sys.exit(main())
