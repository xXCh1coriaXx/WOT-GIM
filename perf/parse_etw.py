"""Summarize WPA/xperf-exported ETW CSV tables.

  python -B perf/parse_etw.py <csv-or-folder> [<csv-or-folder> ...] --main-thread TID

Use WPA's table export for CPU Usage (Precise), CSwitch, and Memory/VirtualAlloc
tables. Raw ETL files and xperf text action reports are not parsed here.
"""
from __future__ import annotations

import argparse
import csv
import math
import re
import sys
from collections import defaultdict
from pathlib import Path


def norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def column(fields: list[str], *names: str) -> str | None:
    indexed = {norm(name): name for name in fields}
    return next((indexed[norm(name)] for name in names if norm(name) in indexed), None)


def number(value: str | None) -> float:
    if not value:
        return 1.0
    try:
        return float(value.replace(",", ""))
    except ValueError:
        return 1.0


def thread_id(value: str | None) -> str:
    match = re.search(r"(?:\(|\b)(\d+)\)?\s*$", value or "")
    return match.group(1) if match else ""


def belongs(value: str | None, process: str) -> bool:
    return norm(process) in norm(value or "")


def time_bucket(value: str, header: str | None) -> int | None:
    if not value or not header:
        return None
    unit = norm(header)
    try:
        raw = float(value.replace(",", ""))
        if "second" in unit or unit.endswith("s"):
            return math.floor(raw)
        if "timestamp" in unit:
            return math.floor(raw / 1_000_000)  # xperf dumper timestamps are microseconds
        return None
    except ValueError:
        match = re.fullmatch(r"(?:(\d+):)?(\d{1,2}):(\d{2})(?:\.(\d+))?", value.strip())
        if not match:
            return None
        hours, minutes, seconds, fraction = match.groups()
        return math.floor((int(hours or 0) * 3600) + int(minutes) * 60 + int(seconds) +
                          (float("0." + fraction) if fraction else 0))


def csv_paths(inputs: list[Path]) -> list[Path]:
    out = []
    for path in inputs:
        if path.is_file() and path.suffix.casefold() == ".csv":
            out.append(path)
        elif path.is_dir():
            out.extend(sorted(path.rglob("*.csv")))
        else:
            raise ValueError(f"not a CSV file or directory: {path}")
    return list(dict.fromkeys(out))


def summarize(paths: list[Path], main_tid: str, top: int = 10,
              game_process: str = "WorldOfTanks.exe") -> tuple[dict, list[str]]:
    # Each category maps a stack label to [total weight, peak 1-second weight, has timestamp].
    groups: dict[str, dict[str, list[float | bool]]] = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0, False]))
    weight_labels: dict[str, set[str]] = defaultdict(set)
    bins: dict[tuple[str, str, str, int], float] = defaultdict(float)
    notes: list[str] = []
    files = 0
    for path in paths:
        try:
            with path.open(encoding="utf-8-sig", newline="") as fh:
                reader = csv.DictReader(fh)
                fields = reader.fieldnames or []
                if not fields:
                    continue
                files += 1
                file_tag = norm(path.stem)
                tid_col = column(fields, "Thread ID", "TID", "ThreadId", "New Thread ID", "New ThreadId", "New TID",
                                 "New Thread", "Old Thread ID", "Old ThreadId", "Old TID", "Old Thread")
                old_tid = column(fields, "Old Thread ID", "Old ThreadId", "Old TID", "Old Thread")
                new_proc = column(fields, "New Process", "New Process Name", "New Process Name (PID)")
                old_proc = column(fields, "Old Process", "Old Process Name", "Old Process Name (PID)")
                proc_col = column(fields, "Process", "Process Name", "ProcessName", "Faulting Process", "Allocating Process")
                event_col = column(fields, "Event Name", "Event", "Task Name", "Type", "Operation")
                weight_col = column(fields, "Wait(Sum)", "Wait Sum", "Wait (ms)", "Waits (us) [Sum]", "Wait (us) Sum", "Duration (ms)", "Duration",
                                    "Weight", "Count(Waits)", "Count (Waits)", "Count", "Sample Count")
                stack_col = column(fields, "Stack", "Stack Trace", "Switch Stack", "Old Stack", "Faulting Stack")
                new_stack = column(fields, "New Stack", "NewThreadStack")
                ready_stack = column(fields, "Readying Stack", "Ready Thread Stack", "ReadyThreadStack")
                fault_stack = column(fields, "Faulting Stack", "Page Fault Stack", "VirtualAlloc Stack")
                time_col = column(fields, "TimeStamp", "Timestamp", "Switch In Time (s)", "Start Time (s)",
                                  "Time (s)", "Time", "Event Time")
                if not any((stack_col, new_stack, ready_stack, fault_stack)) and file_tag in ("dumper", "trace", "traceetl"):
                    notes.append(f"{path.name} looks like raw xperf dumper text, not a flat WPA table export; its event/stack line layout is unsupported.")
                    continue
                for row in reader:
                    raw_tid = row.get(tid_col, "") if tid_col else ""
                    tid = thread_id(raw_tid) or norm(raw_tid)
                    event = (row.get(event_col, "") if event_col else "")
                    event_tag = norm(event)
                    process_value = row.get(proc_col, "") if proc_col else ""
                    weight = number(row.get(weight_col) if weight_col else None)
                    stack = (row.get(stack_col, "") if stack_col else "").strip()

                    def add(group: str, value: str) -> None:
                        if not value:
                            return
                        bucket_text = row.get(time_col, "") if time_col else ""
                        bucket = time_bucket(bucket_text, time_col)
                        tally = groups[group][value]
                        tally[0] += weight
                        weight_labels[group].add(weight_col or "Rows")
                        if bucket is not None:
                            tally[2] = True
                            bin_key = (str(path), group, value, bucket)
                            bins[bin_key] += weight
                            tally[1] = max(float(tally[1]), bins[bin_key])

                    # WPA can identify the thread as "Name (TID)"; filter its process too when present.
                    main_process = (row.get(new_proc, "") if new_proc else "") or process_value
                    main_ok = tid == str(main_tid) and (not main_process or belongs(main_process, game_process))

                    if main_ok and ("wait" in file_tag or "cpuusageprecise" in file_tag or ready_stack or new_stack):
                        if ready_stack and row.get(ready_stack, "").strip():
                            add("Main thread stalls — readying stack", row[ready_stack].strip())
                        if new_stack and row.get(new_stack, "").strip():
                            add("Main thread stalls — new stack", row[new_stack].strip())
                        if stack and not (ready_stack or new_stack):
                            add("Main thread stalls — stack", stack)

                    is_switch = any(x in file_tag or x in event_tag for x in ("cswitch", "contextswitch"))
                    switch_tid = thread_id(row.get(old_tid, "")) if old_tid else tid
                    switch_process = row.get(old_proc, "") if old_proc else process_value
                    if is_switch and switch_tid and switch_tid != str(main_tid) and stack and belongs(switch_process, game_process):
                        add("Worker context switches", stack)

                    is_memory = any(x in file_tag or x in event_tag for x in
                                    ("hardfault", "softfault", "pagefault", "virtualalloc", "pageaccess", "rangeaccess"))
                    if is_memory and proc_col and belongs(process_value, game_process):
                        candidate = (row.get(fault_stack, "") if fault_stack else stack).strip()
                        if candidate:
                            label = "VirtualAlloc bursts" if "virtualalloc" in file_tag or "virtualalloc" in event_tag else "Page fault / memory bursts"
                            add(label, candidate)
        except (OSError, csv.Error) as exc:
            notes.append(f"Skipped {path}: {exc}")
    if not files:
        raise ValueError("no readable CSV tables found")
    result = {}
    for key, values in groups.items():
        ranking = ((stack, float(totals[0]), float(totals[1]) if totals[2] else None)
                   for stack, totals in values.items())
        result[key] = sorted(ranking, key=lambda item: (
            -(item[2] if "bursts" in key.lower() and item[2] is not None else item[1]), item[0]))[:top]
    return result, notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", type=Path, help="WPA-exported CSV files or folders containing them")
    parser.add_argument("--main-thread", required=True, help="game main-thread ID from the battle summary")
    parser.add_argument("--process", default="WorldOfTanks.exe", help="owning process name used to exclude unrelated OS stacks")
    parser.add_argument("--top", type=int, default=10, help="stacks to show per category (default: 10)")
    args = parser.parse_args(argv)
    if args.top < 1:
        parser.error("--top must be at least 1")
    try:
        groups, notes = summarize(csv_paths(args.inputs), args.main_thread, args.top, args.process)
    except (OSError, ValueError) as exc:
        print(f"Can't parse ETW exports: {exc}", file=sys.stderr)
        return 1
    if not groups:
        print("No recognized stack rows. Export WPA CPU Usage (Precise), CSwitch, and Memory/VirtualAlloc tables as CSV.")
    for title, stacks in groups.items():
        weights = ", ".join(sorted(weight_labels[title]))
        print(f"\n{title} ({weights})")
        print(f"total {weights} | peak 1s {weights} | stack")
        for stack, weight, peak in stacks:
            print(f"{weight:g} | {peak:g}" if peak is not None else f"{weight:g} | n/a", f"| {stack}")
    for note in notes:
        print(note, file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
