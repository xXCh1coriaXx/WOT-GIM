"""Offline frame-time report for PresentMon CSV captures of World of Tanks.

Reads files only. It never starts PresentMon, the game or any monitor, and keeps nothing running.

    python textures/scripts/frametime_report.py run capture.csv --fps-cap 165 --start 30 --end 270
    python textures/scripts/frametime_report.py run capture.csv --fps-cap 165 --game-log game.log --start 20 --end 240
    python textures/scripts/frametime_report.py run capture.csv --fps-cap 165 --counters typeperf.csv
    python textures/scripts/frametime_report.py compare runs.csv --fps-cap 165 --baseline 120_off

Two intervals are kept apart and never mixed:
  cpu      FrameTime (PresentMon 2) or msBetweenPresents (PresentMon 1): time between the game's CPU frames.
  display  MsBetweenDisplayChange / msBetweenDisplayChange, else DisplayedTime: time a frame stayed on screen.
           A frame that was never shown (NA, or Dropped = 1) counts as not displayed, never as 0 ms.

Only one process ID and its busiest swap chain are used. Other swap chains are counted and left out.
Time comes from CPUStartQPC (with --qpc-hz), CPUStartDateTime, CPUStartTime or TimeInSeconds, checked against the
sum of the CPU intervals, so a wrong unit or QPC rate stops the report instead of shifting every timestamp.
Percentiles use the nearest-rank method on the frames inside the window.
"""
import argparse
import csv
import hashlib
import json
import math
import os
import re
import statistics
import sys
from collections import Counter
from datetime import datetime
from typing import Dict, List, Optional, Sequence, Tuple

CPU_FIELDS = ("FrameTime", "MsBetweenPresents", "msBetweenPresents")
DISPLAY_FIELDS = ("MsBetweenDisplayChange", "msBetweenDisplayChange", "DisplayedTime")
DETAIL_FIELDS = ("CPUBusy", "MsCPUBusy", "GPUBusy", "MsGPUBusy", "GPUTime", "MsGPUTime", "msGPUActive")
MISSING = {"", "NA", "N/A", "<error>"}
P999_MIN_FRAMES = 10_000   # p99.9 rests on at least 10 frames above it
P99_MIN_FRAMES = 1_000
KEY_METRICS = ("p99", "p99_9", "over_2x_per_min", "over_3x_per_min")
TIME_CHECK_TOLERANCE = 0.02
SEGMENT_TOLERANCE_S = 0.1  # frame-boundary jitter allowed between runs' windows and exclusions
BATTLE_START = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+)\].*log battle loading finished")
SPACE_LOAD = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+)\].*Total space loading time = ([\d.]+) seconds")


def _num(text: Optional[str]) -> Optional[float]:
    text = (text or "").strip()
    if text in MISSING:
        return None
    return float(text)


def _first(header: Sequence[str], names: Sequence[str]) -> Optional[str]:
    return next((n for n in names if n in header), None)


def _parse_datetime(text: str) -> datetime:
    text = text.strip().replace("T", " ")
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)  # PresentMon may print more than microseconds
    return datetime.fromisoformat(text)


class Capture:
    """Frames of one game process and its busiest swap chain."""

    def __init__(self, path: str, process: str = "WorldOfTanks.exe", pid: Optional[str] = None,
                 qpc_hz: float = 10_000_000.0):
        self.path = path
        self.warnings: List[str] = []
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            header = reader.fieldnames or []
            rows = [r for r in reader if (r.get("Application") or "").lower() == process.lower()]
        if not rows:
            raise ValueError(f"{path} has no frames from {process}")
        pids = sorted({r.get("ProcessID", "") for r in rows})
        if pid is None and len(pids) > 1:
            raise ValueError(f"{path} holds several {process} processes {pids}: pass --pid, runs are never mixed")
        if pid is not None:
            rows = [r for r in rows if r.get("ProcessID") == str(pid)]
            if not rows:
                raise ValueError(f"{path} has no frames from process {pid}")
        self.pid = rows[0].get("ProcessID", "")
        chains = Counter(r.get("SwapChainAddress", "") for r in rows)
        self.swap_chain, kept = chains.most_common(1)[0]
        self.other_chains = {c: n for c, n in chains.items() if c != self.swap_chain}
        rows = [r for r in rows if r.get("SwapChainAddress", "") == self.swap_chain]

        self.cpu_field = _first(header, CPU_FIELDS)
        if self.cpu_field is None:
            raise ValueError(f"{path} has no CPU interval column ({', '.join(CPU_FIELDS)})")
        self.display_field = _first(header, DISPLAY_FIELDS)
        dropped = "Dropped" in header
        details = [f for f in DETAIL_FIELDS if f in header]

        self.cpu = [_num(r[self.cpu_field]) for r in rows]
        self.display: List[Optional[float]] = []
        for r in rows:
            shown = not (dropped and (r.get("Dropped") or "").strip() == "1")
            self.display.append(_num(r[self.display_field]) if shown and self.display_field else None)
        self.details = [{f: _num(r[f]) for f in details} for r in rows]
        self.times, self.absolute, self.time_field = self._times(header, rows, qpc_hz)
        self.present_modes = Counter(r.get("PresentMode", "") for r in rows)
        self.battle_start: Optional[datetime] = None
        self.space_loading_s: Optional[float] = None

    def anchor_to_battle(self, game_log: str) -> None:
        """Count time from game.log's "battle loading finished", so every run cuts the same replay segment."""
        if self.absolute is None:
            raise ValueError("lining up with game.log needs wall-clock times: capture with PresentMon --date_time")
        lo, hi = self.absolute[0], self.absolute[-1]
        starts, loads = [], []
        with open(game_log, encoding="utf-8", errors="replace") as f:
            for line in f:
                if (m := BATTLE_START.match(line)):
                    starts.append(_parse_datetime(m.group(1)))
                elif (m := SPACE_LOAD.match(line)):
                    loads.append((_parse_datetime(m.group(1)), float(m.group(2))))
        inside = [s for s in starts if lo <= s <= hi]
        if len(inside) != 1:
            raise ValueError(f"{game_log} has {len(inside)} battle starts during {self.path} ({lo} to {hi}); "
                             f"need exactly one")
        self.battle_start = inside[0]
        self.space_loading_s = next((sec for when, sec in loads
                                     if 0 <= (when - self.battle_start).total_seconds() <= 5), None)
        offset = (self.battle_start - self.absolute[0]).total_seconds()
        self.times = [t - offset for t in self.times]

    def _times(self, header, rows, qpc_hz) -> Tuple[List[float], Optional[List[datetime]], str]:
        known = [c for c in self.cpu[1:] if c is not None]
        interval_s = sum(known) / 1000.0
        checkable = len(known) >= 0.99 * max(len(self.cpu) - 1, 1) and interval_s > 0

        def check(times: List[float]) -> bool:
            span = times[-1] - times[0]
            return not checkable or abs(span / interval_s - 1) <= TIME_CHECK_TOLERANCE

        if "CPUStartQPC" in header:
            raw = [int(r["CPUStartQPC"]) for r in rows]
            times = [(q - raw[0]) / qpc_hz for q in raw]
            if not check(times):
                raise ValueError(f"CPUStartQPC at {qpc_hz:g} Hz spans {times[-1]:.1f} s but the CPU intervals add up "
                                 f"to {interval_s:.1f} s: pass the right --qpc-hz")
            absolute, field = None, "CPUStartQPC"
        elif "CPUStartDateTime" in header:
            absolute = [_parse_datetime(r["CPUStartDateTime"]) for r in rows]
            times = [(a - absolute[0]).total_seconds() for a in absolute]
            if not check(times):
                raise ValueError("CPUStartDateTime doesn't agree with the CPU intervals")
            field = "CPUStartDateTime"
        else:
            field = _first(header, ("TimeInSeconds", "CPUStartTime"))
            if field is None:
                raise ValueError("no time column: capture with PresentMon --qpc_time or --date_time")
            raw = [float(r[field]) for r in rows]
            times = None
            if not checkable and field == "TimeInSeconds":
                times = [v - raw[0] for v in raw]  # PresentMon 1 documents seconds
            for scale in (1.0, 0.001) if checkable else ():  # seconds or ms, whichever agrees with the intervals
                candidate = [(v - raw[0]) * scale for v in raw]
                if check(candidate):
                    times = candidate
                    break
            if times is None:
                raise ValueError(f"{field} agrees with the CPU intervals neither in seconds nor in milliseconds")
            absolute = None
        if not checkable:
            self.warnings.append("too many missing CPU intervals to check the time column")
        return times, absolute, field


def nearest_rank(sorted_values: Sequence[float], pct: float) -> float:
    return sorted_values[max(0, math.ceil(pct / 100.0 * len(sorted_values)) - 1)]


def parse_ranges(texts: Sequence[str]) -> List[Tuple[float, float]]:
    ranges = []
    for text in texts:
        for part in filter(None, re.split(r"[;,]", text)):
            a, b = (float(x) for x in part.split("-", 1))
            if b <= a:
                raise ValueError(f"empty time range {part}")
            ranges.append((a, b))
    return ranges


def merge_ranges(ranges: Sequence[Tuple[float, float]], lo: float, hi: float) -> List[Tuple[float, float]]:
    """Clip to [lo, hi], sort, and merge overlapping or touching ranges."""
    merged: List[List[float]] = []
    for a, b in sorted((max(a, lo), min(b, hi)) for a, b in ranges):
        if b <= a:
            continue
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(a, b) for a, b in merged]


def summarize(cap: Capture, fps_cap: float, start: float = 0.0, end: Optional[float] = None,
              exclude: Sequence[Tuple[float, float]] = (), top: int = 10,
              counters: Optional["Counters"] = None) -> Dict[str, object]:
    """Window [start, end] (both inclusive) clipped to the capture; exclusions are [a, b), counted once."""
    budget = 1000.0 / fps_cap
    first, last = cap.times[0], cap.times[-1]
    lo, hi = max(start, first), min(last if end is None else end, last)
    if hi <= lo:
        raise ValueError(f"{cap.path}: the capture ({first:.3f} to {last:.3f} s) doesn't cover "
                         f"{start} to {'its end' if end is None else end} s")
    merged = merge_ranges(exclude, lo, hi)
    duration = (hi - lo) - sum(b - a for a, b in merged)
    inside = [i for i, t in enumerate(cap.times)
              if lo <= t <= hi and not any(a <= t < b for a, b in merged)]
    if duration <= 0 or not inside:
        raise ValueError(f"{cap.path}: nothing left of {lo:.3f} to {hi:.3f} s after excluding {merged}")
    report: Dict[str, object] = {
        "file": cap.path, "pid": cap.pid, "swap_chain": cap.swap_chain,
        "other_swap_chain_frames": sum(cap.other_chains.values()),
        "present_modes": dict(cap.present_modes), "time_field": cap.time_field,
        "time_zero": "battle start (game.log)" if cap.battle_start else "first frame",
        "battle_start": cap.battle_start.isoformat(sep=" ") if cap.battle_start else None,
        "space_loading_s": cap.space_loading_s,
        "requested_window_s": [start, end], "coverage_s": [round(first, 3), round(last, 3)],
        "effective_window_s": [round(lo, 3), round(hi, 3)],
        "excluded_ranges_s": [[round(a, 3), round(b, 3)] for a, b in merged], "duration_s": round(duration, 3),
        "fps_cap": fps_cap, "budget_ms": round(budget, 4), "warnings": list(cap.warnings),
    }
    for name, field, series in (("cpu", cap.cpu_field, cap.cpu), ("display", cap.display_field, cap.display)):
        if field is None:
            report[name] = {"field": None, "note": "no display column in this capture"}
            continue
        valid = [(i, series[i]) for i in inside if series[i] is not None and series[i] >= 0]
        block: Dict[str, object] = {"field": field, "frames": len(inside), "valid": len(valid),
                                    ("not_displayed" if name == "display" else "missing"): len(inside) - len(valid)}
        if valid:
            values = sorted(v for _, v in valid)
            minutes = duration / 60.0 if duration > 0 else float("nan")
            over2 = sum(1 for v in values if v > 2 * budget)
            over3 = sum(1 for v in values if v > 3 * budget)
            block.update({
                "median": round(statistics.median(values), 4), "p95": round(nearest_rank(values, 95), 4),
                "p99": round(nearest_rank(values, 99), 4), "p99_9": round(nearest_rank(values, 99.9), 4),
                "max": round(values[-1], 4), "over_2x": over2, "over_3x": over3,
                "over_2x_per_min": round(over2 / minutes, 3), "over_3x_per_min": round(over3 / minutes, 3),
                "p99_reliable": len(values) >= P99_MIN_FRAMES, "p99_9_reliable": len(values) >= P999_MIN_FRAMES,
            })
            worst = sorted(valid, key=lambda iv: iv[1], reverse=True)[:top]
            block["largest"] = [_stall(cap, i, v, counters) for i, v in worst]
            if name == "cpu" and block["median"] < 0.9 * budget:
                report["warnings"].append(f"median CPU interval {block['median']} ms is under the "
                                          f"{budget:.2f} ms budget: is the {fps_cap:g} FPS cap really on?")
        report[name] = block
    if counters is not None:
        report["counters"] = counters.window_summary(cap, inside)
    return report


def _stall(cap: Capture, i: int, value: float, counters: Optional["Counters"]) -> Dict[str, object]:
    row: Dict[str, object] = {"t_s": round(cap.times[i], 3), "ms": round(value, 4)}
    row.update({k: v for k, v in cap.details[i].items() if v is not None})
    if counters is not None and cap.absolute is not None:
        row["counters"] = counters.at(cap.absolute[i])
    return row


class Counters:
    """typeperf CSV (PDH-CSV 4.0). Per-process GPU columns of other processes are dropped."""

    def __init__(self, path: str, pid: str, date_format: str = "%m/%d/%Y %H:%M:%S.%f"):
        with open(path, newline="", encoding="utf-8-sig") as f:
            rows = list(csv.reader(f))
        header = rows[0]
        keep = []
        for col, name in enumerate(header[1:], start=1):
            match = re.search(r"pid_(\d+)_", name)
            if match is None or match.group(1) == str(pid):
                keep.append((col, re.sub(r"^\\\\[^\\]+\\", "", name)))
        self.names = [n for _, n in keep]
        self.samples: List[Tuple[datetime, Dict[str, Optional[float]]]] = []
        for row in rows[1:]:
            if len(row) != len(header):
                continue  # typeperf's trailing status lines
            when = datetime.strptime(row[0], date_format)
            self.samples.append((when, {n: _num(row[c]) for c, n in keep}))
        if not self.samples:
            raise ValueError(f"{path} has no counter samples")
        step = [(b[0] - a[0]).total_seconds() for a, b in zip(self.samples, self.samples[1:])]
        self.interval_s = statistics.median(step) if step else 1.0

    def at(self, when: datetime) -> Optional[Dict[str, Optional[float]]]:
        best = min(self.samples, key=lambda s: abs((s[0] - when).total_seconds()))
        if abs((best[0] - when).total_seconds()) > 1.5 * self.interval_s:
            return None  # no sample near enough: say so instead of borrowing a far one
        return {"sample": best[0].isoformat(sep=" "), **best[1]}

    def window_summary(self, cap: Capture, inside: List[int]) -> Dict[str, object]:
        if cap.absolute is None:
            return {"note": "the capture has no wall-clock times (use PresentMon --date_time) to line up counters"}
        lo, hi = cap.absolute[inside[0]], cap.absolute[inside[-1]]
        picked = [s for when, s in self.samples if lo <= when <= hi]
        out: Dict[str, object] = {"samples": len(picked), "interval_s": self.interval_s}
        if not picked:
            out["note"] = (f"no counter sample between {lo} and {hi}: the two files don't overlap "
                           f"(different clocks or different sessions)")
            return out
        for name in self.names:
            values = [s[name] for s in picked if s[name] is not None]
            out[name] = {"min": min(values), "max": max(values), "missing": len(picked) - len(values)} if values \
                else {"missing": len(picked)}
        return out


def _cell(block: Dict[str, object], key: str) -> str:
    value = block.get(key)
    if value is None:
        return "n/a"
    flag = "" if block.get(f"{key}_reliable", True) else "*"
    return f"{value}{flag}"


def format_run(report: Dict[str, object]) -> str:
    lines = [f"## {report['file']}",
             f"PID {report['pid']}, swap chain {report['swap_chain']} (other chains: "
             f"{report['other_swap_chain_frames']} frames left out), time from {report['time_field']}, "
             f"0 s = {report['time_zero']}" + (f", space loading {report['space_loading_s']} s"
                                                if report.get("space_loading_s") is not None else ""),
             f"Window {report['effective_window_s'][0]}-{report['effective_window_s'][1]} s "
             f"(asked {report['requested_window_s']}), excluded {report['excluded_ranges_s']}, "
             f"{report['duration_s']} s counted. Budget {report['budget_ms']} ms ({report['fps_cap']:g} FPS cap).", "",
             "| interval | field | frames | missing / not shown | median | p95 | p99 | p99.9 | max | >2x | >3x | >2x/min | >3x/min |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for name in ("cpu", "display"):
        b = report[name]
        if b.get("field") is None:
            lines.append(f"| {name} | none | | | | | | | | | | | |")
            continue
        gone = b.get("missing", b.get("not_displayed"))
        lines.append(f"| {name} | {b['field']} | {b['frames']} | {gone} | " + " | ".join(
            _cell(b, k) for k in ("median", "p95", "p99", "p99_9", "max", "over_2x", "over_3x",
                                  "over_2x_per_min", "over_3x_per_min")) + " |")
    lines.append("")
    lines.append("`*` = too few frames for that percentile (p99 needs 1,000, p99.9 needs 10,000).")
    for name in ("cpu", "display"):
        largest = report[name].get("largest") if isinstance(report[name], dict) else None
        if largest:
            lines.append(f"\nLargest {name} intervals: " + ", ".join(
                f"{s['ms']} ms at {s['t_s']} s" for s in largest))
    if report.get("counters"):
        lines.append("\nCounters in the window: " + json.dumps(report["counters"]))
    for w in report["warnings"]:
        lines.append(f"\nWarning: {w}")
    return "\n".join(lines)


def read_manifest(path: str) -> List[Dict[str, str]]:
    """variant,run,file[,first_load,start,end,exclude,pid,game_log]. Relative files are next to the manifest."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    seen: Dict[str, str] = {}
    for row in rows:
        for need in ("variant", "run", "file"):
            if not (row.get(need) or "").strip():
                raise ValueError(f"{path}: every row needs {need}")
        here = os.path.dirname(os.path.abspath(path))
        row["file"] = os.path.join(here, row["file"].strip())
        if (row.get("game_log") or "").strip():
            row["game_log"] = os.path.join(here, row["game_log"].strip())
        with open(row["file"], "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest()
        if digest in seen:
            raise ValueError(f"{row['file']} is the same capture as {seen[digest]}: runs are never counted twice")
        seen[digest] = row["file"]
    return rows


def _spread(values: List[float]) -> Dict[str, float]:
    return {"median": round(statistics.median(values), 4), "min": round(min(values), 4),
            "max": round(max(values), 4)}


def segment_problem(rep: Dict[str, object], reference: Dict[str, object]) -> Optional[str]:
    """Why a warm run doesn't cover the same replay segment as the reference run, or None."""
    start, end = rep["requested_window_s"]
    lo, hi = rep["effective_window_s"]
    tol = SEGMENT_TOLERANCE_S
    if end is None:
        return "no end in the manifest, so the window ends wherever the capture ended"
    if lo - start > tol:
        return f"capture starts late, at {lo} s instead of {start} s"
    if end - hi > tol:
        return f"capture ends early, at {hi} s instead of {end} s"
    if rep["time_zero"] != reference["time_zero"]:
        return f"time counts from {rep['time_zero']}, not {reference['time_zero']}: give every run a game_log"
    if [start, end] != reference["requested_window_s"]:
        return f"window {start} to {end} s differs from {reference['requested_window_s']}"
    mine, ref = rep["excluded_ranges_s"], reference["excluded_ranges_s"]
    if len(mine) != len(ref) or any(abs(a - c) > tol or abs(b - d) > tol for (a, b), (c, d) in zip(mine, ref)):
        return f"excludes {mine} instead of {ref}"
    return None


def compare(manifest: str, fps_cap: float, baseline: str, qpc_hz: float = 10_000_000.0,
            interval: str = "cpu") -> Dict[str, object]:
    rows = read_manifest(manifest)
    runs = []
    for row in rows:
        cap = Capture(row["file"], pid=(row.get("pid") or None), qpc_hz=qpc_hz)
        if row.get("game_log"):
            cap.anchor_to_battle(row["game_log"])
        end = (row.get("end") or "").strip()
        rep = summarize(cap, fps_cap, float(row.get("start") or 0), float(end) if end else None,
                        parse_ranges([row.get("exclude") or ""]), top=5)
        first = (row.get("first_load") or "").strip().lower() in ("1", "yes", "true", "y")
        runs.append({"variant": row["variant"], "run": row["run"], "first_load": first, "report": rep})
    if baseline not in {r["variant"] for r in runs}:
        raise ValueError(f"baseline {baseline!r} isn't in {manifest}")
    warm_runs = [r for r in runs if not r["first_load"]]
    reference = next((r["report"] for r in warm_runs if r["variant"] == baseline), None)
    for r in warm_runs:  # first loads are listed apart and never judged, so their segment may differ
        r["segment_problem"] = segment_problem(r["report"], reference) if reference else "no warm baseline run"
    variants: Dict[str, Dict[str, object]] = {}
    for name in dict.fromkeys(r["variant"] for r in runs):
        mine = [r for r in warm_runs if r["variant"] == name]
        eligible = [r["report"][interval] for r in mine
                    if not r["segment_problem"] and "median" in r["report"][interval]]
        entry: Dict[str, object] = {
            "warm_runs": len(eligible),
            "first_loads": [r["run"] for r in runs if r["variant"] == name and r["first_load"]],
            "segment_problems": [f"{name} {r['run']}: {r['segment_problem']}" for r in mine if r["segment_problem"]],
            "p99_reliable": bool(eligible) and all(b["p99_reliable"] for b in eligible),
            "p99_9_reliable": bool(eligible) and all(b["p99_9_reliable"] for b in eligible),
        }
        for key in ("median", "p95") + KEY_METRICS + ("max",):
            if eligible:
                entry[key] = _spread([b[key] for b in eligible])
        variants[name] = entry
    for name, entry in variants.items():
        entry["verdict"] = "baseline" if name == baseline else verdict(entry, variants[baseline])
    return {"interval": interval, "fps_cap": fps_cap, "baseline": baseline, "runs": runs, "variants": variants}


def verdict(cand: Dict[str, object], base: Dict[str, object]) -> str:
    """Better only when a reliable key metric beats every baseline run and none is worse than every baseline run."""
    problems = base["segment_problems"] + cand["segment_problems"]
    if problems:
        return "withheld, not the same replay segment: " + "; ".join(problems)
    if cand["warm_runs"] < 3 or base["warm_runs"] < 3:
        return "insufficient evidence: needs 3 eligible warm runs per variant"
    if not (cand["p99_reliable"] and base["p99_reliable"]):
        return "insufficient evidence: p99 is unreliable (every run needs 1,000 valid frames in the window)"
    keys = [k for k in KEY_METRICS if k != "p99_9" or (cand["p99_9_reliable"] and base["p99_9_reliable"])]
    note = "" if "p99_9" in keys else "; p99.9 left out (every run needs 10,000 valid frames)"
    better = [k for k in keys if cand[k]["max"] < base[k]["min"]]
    worse = [k for k in keys if cand[k]["min"] > base[k]["max"]]
    if worse:
        return "worse: " + ", ".join(worse) + note
    if better:
        return "better beyond run-to-run spread: " + ", ".join(better) + note + " (still check pop-in and MIP0)"
    return "inconclusive: inside run-to-run spread" + note


def format_compare(result: Dict[str, object]) -> str:
    lines = [f"# {result['interval']} interval, {result['fps_cap']:g} FPS cap, baseline {result['baseline']}", "",
             "| variant | run | first load | space loading s | frames | median | p99 | p99.9 | max | >2x/min | >3x/min |",
             "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in result["runs"]:
        b = r["report"][result["interval"]]
        load = r["report"].get("space_loading_s")
        lines.append(f"| {r['variant']} | {r['run']} | {'yes' if r['first_load'] else ''} | "
                     f"{'n/a' if load is None else load} | {b.get('valid')} | "
                     + " | ".join(_cell(b, k) for k in ("median", "p99", "p99_9", "max", "over_2x_per_min",
                                                         "over_3x_per_min")) + " |")
    lines += ["", "Warm runs only, median [min-max]:", "",
              "| variant | warm runs | p99 | p99.9 | >2x/min | >3x/min | verdict |", "|---|---:|---|---|---|---|---|"]
    for name, v in result["variants"].items():
        def rng(k, v=v):
            s = v.get(k)
            return f"{s['median']} [{s['min']}-{s['max']}]" if s else "n/a"
        p999 = rng("p99_9") + ("" if v["p99_9_reliable"] else "*")
        lines.append(f"| {name} | {v['warm_runs']} | {rng('p99')} | {p999} | {rng('over_2x_per_min')} | "
                     f"{rng('over_3x_per_min')} | {v['verdict']} |")
    lines.append("\n`*` = some runs had fewer than 10,000 frames, so p99.9 is left out of the verdict.")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="summarize one capture")
    run.add_argument("csv")
    run.add_argument("--start", type=float, default=0.0, help="seconds from the first frame")
    run.add_argument("--end", type=float)
    run.add_argument("--exclude", action="append", default=[], metavar="A-B", help="seconds to leave out, repeatable")
    run.add_argument("--pid")
    run.add_argument("--process", default="WorldOfTanks.exe")
    run.add_argument("--counters", help="typeperf CSV recorded alongside (needs PresentMon --date_time)")
    run.add_argument("--game-log", help="game.log of the run: times then count from battle start (needs --date_time)")
    run.add_argument("--top", type=int, default=10)
    cmp_ = sub.add_parser("compare", help="compare variants from a manifest of runs")
    cmp_.add_argument("manifest")
    cmp_.add_argument("--baseline", required=True)
    cmp_.add_argument("--interval", choices=("cpu", "display"), default="cpu")
    for p in (run, cmp_):
        p.add_argument("--fps-cap", type=float, required=True, help="the FPS cap the run used (budget = 1000/cap)")
        p.add_argument("--qpc-hz", type=float, default=10_000_000.0, help="QPC frequency for CPUStartQPC")
        p.add_argument("--json", help="also write the full result here")
    args = parser.parse_args(argv)
    if args.command == "run":
        cap = Capture(args.csv, args.process, args.pid, args.qpc_hz)
        if args.game_log:
            cap.anchor_to_battle(args.game_log)
        counters = Counters(args.counters, cap.pid) if args.counters else None
        result = summarize(cap, args.fps_cap, args.start, args.end, parse_ranges(args.exclude), args.top, counters)
        text = format_run(result)
    else:
        result = compare(args.manifest, args.fps_cap, args.baseline, args.qpc_hz, args.interval)
        text = format_compare(result)
    print(text)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(result, f, indent=1, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
