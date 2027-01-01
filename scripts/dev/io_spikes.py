"""How much of each long frame was file I/O, unpacking or allocation, from a run with RecordFrames=1 IoTrace=1.

python scripts/dev/io_spikes.py scratch/b5-profile/runs/NAME [--from 100 --to 165] [--top 30 | --over 12] [--files]

Reads wot_cpu_opt_frames.csv, raw.json (replay start; without it, times count from the first frame) and wot_cpu_opt.log.
Shares are main-thread time of the whole frame, Present included. Calls that wait count with their wait.
Work on data that is already in memory (parsing, page-ins of mapped files) is in "rest".
"""
from __future__ import annotations

import argparse
import bisect
import csv
import json
import re
import statistics
import zipfile
from collections import defaultdict
from pathlib import Path

GROUPS = {"file": ("open", "stat", "read", "write", "map"), "unpack": ("unpack",), "alloc": ("valloc", "heap")}
EVENT = re.compile(r"io frame=(\d+) (main|other) (\w+) ([\d.]+) ms (\d+) B at (-?\d+) status (\w+) (.*)")


def load(run: Path) -> list[dict]:
    with (run / "wot_cpu_opt_frames.csv").open(newline="") as file:
        rows = []
        for raw in csv.DictReader(file):
            if None in raw or None in raw.values() or "" in raw.values():
                continue  # the last line of a game that was ended
            rows.append({key: float(value) for key, value in raw.items()} | {"qpc": int(raw["qpc_start"])})
    if not rows or "io_read_ms" not in rows[0]:
        raise SystemExit("No IoTrace columns. Run with --cpu RecordFrames=1 IoTrace=1.")
    clock = run / "raw.json"
    start, hz = rows[0]["qpc"], 10_000_000
    if clock.is_file():
        raw_clock = json.loads(clock.read_text(encoding="utf-8"))
        start, hz = raw_clock["start_qpc"], raw_clock["hz"]
    for row in rows:
        row["t"] = (row["qpc"] - start) / hz
        row["whole"] = row["work_ms"] + row["present_ms"]
        for group, kinds in GROUPS.items():
            row[group] = sum(row[f"io_{kind}_ms"] for kind in kinds)
        row["alloc"] += row["io_smallheap_ms"]
        row["other"] = sum(row[f"other_{kind}_ms"] for kinds in GROUPS.values() for kind in kinds)
        row["kb"] = row["io_read_kb"]
        row["other_kb"] = row["other_read_kb"]
    return rows


def events(run: Path) -> dict[int, list[tuple]]:
    found = defaultdict(list)
    log = run / "wot_cpu_opt.log"
    if log.is_file():
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
            if match := EVENT.search(line):
                frame, who, kind, ms, size, offset, status, name = match.groups()
                found[int(frame)].append((who, kind, float(ms), int(size), int(offset), status, name))
    return found


class Packages:
    """The file inside a .pkg that an offset belongs to."""

    def __init__(self) -> None:
        self.tables: dict[str, tuple[list[int], list[str]]] = {}

    def entry(self, name: str, offset: int) -> str:
        path = name.removeprefix("\\??\\")
        if offset < 0 or not path.lower().endswith(".pkg"):
            return path
        if path not in self.tables:
            try:
                with zipfile.ZipFile(path) as package:
                    infos = sorted(package.infolist(), key=lambda info: info.header_offset)
                self.tables[path] = [info.header_offset for info in infos], [info.filename for info in infos]
            except (OSError, zipfile.BadZipFile):
                self.tables[path] = [], []
        offsets, names = self.tables[path]
        at = bisect.bisect_right(offsets, offset) - 1
        return f"{Path(path).name}:{names[at]}" if at >= 0 else path


def summary(label: str, rows: list[dict]) -> str:
    whole = sum(row["whole"] for row in rows)
    parts = {group: sum(row[group] for row in rows) for group in GROUPS}
    shares = "  ".join(f"{group} {100 * ms / whole:.1f}%" for group, ms in parts.items())
    return (f"{label}: {len(rows)} frames, {whole / len(rows):.2f} ms each; {shares}  "
            f"rest {100 * (1 - sum(parts.values()) / whole):.1f}%; read {sum(r['kb'] for r in rows) / len(rows):.1f} KB, "
            f"{statistics.mean(r['page_faults'] for r in rows):.0f} page faults per frame")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("run", type=Path)
    parser.add_argument("--from", dest="begin", type=float, default=100.0, help="replay second")
    parser.add_argument("--to", dest="end", type=float, default=165.0)
    parser.add_argument("--top", type=int, default=30, help="the longest frames")
    parser.add_argument("--over", type=float, help="instead: all frames over this many ms")
    parser.add_argument("--files", action="store_true", help="also list the calls of these frames (over 12 ms only)")
    args = parser.parse_args()

    rows = [row for row in load(args.run) if args.begin <= row["t"] < args.end]
    rows.sort(key=lambda row: -row["frame_ms"])
    count = sum(row["frame_ms"] > args.over for row in rows) if args.over is not None else args.top
    spikes, normal = rows[:count], rows[count:]
    if not spikes or not normal:
        raise SystemExit("No frames to compare in that time.")
    print(summary("long frames", spikes))
    print(summary("all others ", normal))
    print("\n  replay s   frame   whole |   file  unpack   alloc    rest  ms | share | KB read  faults | other threads ms, KB")
    found = events(args.run) if args.files else {}
    packages = Packages()
    for row in sorted(spikes, key=lambda row: row["t"]):
        known = row["file"] + row["unpack"] + row["alloc"]
        print(f"{row['t']:10.3f} {row['frame_ms']:7.2f} {row['whole']:7.2f} | {row['file']:6.3f}  {row['unpack']:6.3f}  "
              f"{row['alloc']:6.3f} {row['whole'] - known:7.3f}     | {100 * known / row['whole']:4.1f}% | {row['kb']:7.1f} "
              f"{row['page_faults']:7.0f} | {row['other']:8.2f} {row['other_kb']:9.1f}")
        for who, kind, ms, size, offset, status, name in found.get(int(row["frame_idx"]), ()):
            print(f"             {who:5} {kind:6} {ms:7.3f} ms {size:>9} B  {packages.entry(name, offset)}"
                  + ("" if status == "00000000" else f"  [{status}]"))


if __name__ == "__main__":
    main()
