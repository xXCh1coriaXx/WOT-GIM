"""Turn a battle recording into report.md and summary.json.

  python -B perf/analyze_battle.py <capture folder>

It names a likely cause for each spike only when the recording shows one, and says so when it can't.
See perf/BATTLE_CAPTURES.md for what each number means.
"""
from __future__ import annotations

import csv
import gzip
import io
import json
import re
import sys
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

# PresentMon column names: 2.3 and newer first, then the 2.0-2.2 names.
COLUMNS = {
    "start": ("CPUStartQPC",),
    "ft": ("MsBetweenAppStart", "FrameTime"),
    "busy": ("MsCPUBusy", "CPUBusy"),
    "wait": ("MsCPUWait", "CPUWait"),
    "gpu": ("MsGPUBusy", "GPUBusy"),
    "gpu_delay": ("MsGPULatency", "GPULatency"),
    "gpu_span": ("MsGPUTime", "GPUTime"),
    "shown": ("MsUntilDisplayed", "DisplayLatency"),
    "anim": ("MsAnimationError", "AnimationError"),
}
LIMIT = 0.90          # a frame is limited by whatever was busy for at least this much of it
SPIKE_FACTOR, SPIKE_MS = 2.0, 4.0
MIN_OVERLAP_MS = 50   # CPU time is counted in ~16 ms ticks, so shorter stalls can't be judged one by one
SATURATED = 90.0      # % of one core over a second
CROWDED = 85.0        # % of the whole CPU
LATE_S = 0.3          # samples are due every 0.1 s
MIN_SECONDS, MIN_FRAMES, MIN_SPIKES = 60, 1000, 5
MB, GB = 1 << 20, 1 << 30

LIMIT_TEXT = {
    "gpu": "GPU", "cap": "RivaTuner's FPS cap", "cpu": "CPU side", "turns": "CPU and GPU taking turns (little overlap)",
    "wait": "Waiting in Present (V-sync, an FPS cap or the frame queue)", "unknown": "Unknown",
}
CAUSE_TEXT = {
    "gpu_work": "Heavy GPU frame",
    "gpu_shared": "Heavy GPU frame while another program used the GPU",
    "loading": "Loading data (disk reads or page-ins by the game)",
    "cpu_contention": "The whole CPU was busy, so programs competed",
    "game_cpu": "The game's own CPU work (one thread was flat out)",
    "cpu_blocked": "The game's CPU side stalled without computing (a lock, the driver, or a cap inside the game)",
    "cpu_short": "The game's CPU side took longer (too short to tell computing from waiting)",
    "present_wait": "Waiting in Present with a quiet GPU (V-sync, display or frame queue)",
    "mixed": "No single cause (CPU, GPU and waiting each took part)",
    "unknown": "Can't tell from this recording",
}


# ---------------------------------------------------------------- loading

def _open(folder: Path, name: str):
    gz = folder / f"{name}.csv.gz"
    if gz.is_file():
        return io.TextIOWrapper(gzip.open(gz), encoding="utf-8-sig", newline="")
    plain = folder / f"{name}.csv"
    return open(plain, encoding="utf-8-sig", newline="") if plain.is_file() else None


def _num(text) -> float | None:
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def load_rows(folder: Path, name: str) -> list[dict]:
    """Rows of one sampler CSV. Incomplete lines (recorder killed mid-write) are dropped."""
    fh = _open(folder, name)
    if fh is None:
        return []
    rows = []
    with fh:
        try:
            for row in csv.DictReader(fh):
                qpc = _num(row.get("qpc"))
                if qpc is not None and None not in row.values():
                    row["qpc"] = qpc
                    rows.append(row)
        except (EOFError, csv.Error):
            pass
    return rows


def load_frames(folder: Path) -> tuple[list[dict], dict]:
    """Frames of the main swap chain in time order."""
    info: dict = {"swap_chains": {}, "present_modes": {}, "bad_rows": 0, "missing_columns": []}
    fh = _open(folder, "frames")
    if fh is None:
        return [], info
    chains: dict[str, list[dict]] = defaultdict(list)
    modes: dict[str, Counter] = defaultdict(Counter)
    with fh:
        reader = csv.DictReader(fh)
        fields = reader.fieldnames or []
        cols = {key: next((n for n in names if n in fields), None) for key, names in COLUMNS.items()}
        info["missing_columns"] = [COLUMNS[k][0] for k in ("start", "ft", "busy", "wait", "gpu") if not cols[k]]
        if not cols["start"] or not cols["ft"]:
            return [], info
        try:
            for row in reader:
                f = {key: _num(row.get(name)) if name else None for key, name in cols.items()}
                if f["start"] is None or f["ft"] is None or f["ft"] <= 0:
                    info["bad_rows"] += 1
                    continue
                chain = row.get("SwapChainAddress") or "?"
                chains[chain].append(f)
                modes[chain][row.get("PresentMode") or "?"] += 1
        except (EOFError, csv.Error):
            pass
    if not chains:
        return [], info
    main = max(chains, key=lambda c: len(chains[c]))
    info["swap_chains"] = {c: len(v) for c, v in chains.items()}
    info["present_modes"] = dict(modes[main].most_common())
    return sorted(chains[main], key=lambda f: f["start"]), info


def align_gpu(frames: list[dict]) -> None:
    """Make 'gpu' the GPU work done DURING each frame.

    PresentMon lists GPU work with the frame that asked for it. The GPU runs it later, so the frame
    that gets held up is usually the next one.
    """
    busy = [0.0] * len(frames)
    for i, f in enumerate(frames):
        if f["gpu"] is None or f["gpu_delay"] is None or not f["gpu_span"]:
            busy[i] += f["gpu"] or 0.0
            continue
        start = f["t"] * 1000 + f["gpu_delay"]
        end, density = start + f["gpu_span"], f["gpu"] / f["gpu_span"]
        for j in range(i, len(frames)):
            a = frames[j]["t"] * 1000
            if a >= end:
                break
            busy[j] += density * max(0.0, min(end, a + frames[j]["ft"]) - max(start, a))
    for f, ms in zip(frames, busy):
        if f["gpu"] is not None:
            f["gpu"] = min(ms, f["ft"])


# ---------------------------------------------------------------- frame statistics

def percentile(ordered: list[float], q: float) -> float:
    pos = (len(ordered) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def low_fps(ordered: list[float], share: float) -> float:
    """Average FPS of the slowest share of frames."""
    worst = ordered[-max(1, round(len(ordered) * share)):]
    return 1000 * len(worst) / sum(worst)


def local_medians(values: list[float], half: int = 30, step: int = 5) -> list[float]:
    """Median of the surrounding frames, refreshed every few frames to stay fast."""
    out: list[float] = []
    for i in range(0, len(values), step):
        out += [median(values[max(0, i - half):i + half + 1])] * min(step, len(values) - i)
    return out


def frame_limit(f: dict, cap_ms: float = 0) -> str:
    """What held this frame up. cap_ms is the frame time of RivaTuner's FPS cap (0 = none)."""
    if f["busy"] is None or f["gpu"] is None:
        return "unknown"
    cpu, gpu = f["busy"] / f["ft"], f["gpu"] / f["ft"]
    if gpu >= LIMIT - 0.05 and gpu >= cpu:   # the GPU always idles a moment between frames
        return "gpu"
    if cap_ms and abs(f["ft"] - cap_ms) <= 0.05 * cap_ms:
        return "cap"   # RivaTuner waits inside the game, so PresentMon would call this CPU work
    if cpu >= LIMIT:
        return "cpu"
    return "turns" if cpu + gpu >= 0.95 else "wait"


def frame_stats(frames: list[dict], cap_fps: float = 0) -> dict:
    times = [f["ft"] for f in frames]
    ordered, total = sorted(times), sum(times)
    med = percentile(ordered, 0.5)
    uneven = sum(abs(b - a) > max(0.5 * m, 2.0) for a, b, m in zip(times, times[1:], local_medians(times)))
    shown = sum(f["shown"] is not None for f in frames)
    anim = [abs(f["anim"]) for f in frames if f["anim"] is not None]
    limits: dict[str, float] = defaultdict(float)
    for f in frames:
        limits[frame_limit(f, 1000 / cap_fps if cap_fps else 0)] += f["ft"]
    return {
        "frames": len(frames), "seconds": round(total / 1000, 1), "avg_fps": round(1000 * len(frames) / total, 1),
        "low_1pct_fps": round(low_fps(ordered, 0.01), 1), "low_0_1pct_fps": round(low_fps(ordered, 0.001), 1),
        "frametime_ms": {k: round(percentile(ordered, q), 2)
                         for k, q in (("p50", .5), ("p95", .95), ("p99", .99), ("p99_9", .999), ("max", 1))},
        "uneven_frames_pct": round(100 * uneven / max(1, len(times) - 1), 2),
        "near_median_pct": round(100 * sum(abs(t - med) <= 0.05 * med for t in times) / len(times), 1),
        "not_displayed_pct": round(100 * (1 - shown / len(frames)), 2),
        "animation_error_ms": round(sum(anim) / len(anim), 3) if anim else None,
        "limited_by_pct": {k: round(100 * v / total, 1) for k, v in sorted(limits.items(), key=lambda x: -x[1])},
    }


def frame_graph(frames: list[dict], points: int = 900) -> dict:
    """Frame times for a graph: the typical and the slowest frame of each slice of time."""
    first, length = frames[0]["t"], max(frames[-1]["t"] - frames[0]["t"], 0.001)
    step = max(0.25, length / points)
    slices: dict[int, list[float]] = defaultdict(list)
    for f in frames:
        slices[int((f["t"] - first) / step)].append(f["ft"])
    keys = sorted(slices)
    return {"t": [round(first + k * step, 2) for k in keys], "typical_ms": [round(median(slices[k]), 2) for k in keys],
            "slowest_ms": [round(max(slices[k]), 2) for k in keys]}


# ---------------------------------------------------------------- sampler timeline

class Timeline:
    """System samples by time. Sample i covers the span[i] seconds before edges[i]."""

    def __init__(self, folder: Path, freq: float, origin: float, meta: dict) -> None:
        raw = load_rows(folder, "system")
        self.rows = [{k: _num(v) for k, v in r.items()} for r in raw]
        self.edges = [(r["qpc"] - origin) / freq for r in raw]
        self.span = [b - a for a, b in zip(self.edges, self.edges[1:])]
        if raw:
            self.span.insert(0, meta.get("sample_seconds", 0.1))
        self.disks = sorted(k[5:-11] for k in (raw[0] if raw else {}) if k.startswith("disk_") and k.endswith("_read_bytes"))
        index = {r["qpc"]: i for i, r in enumerate(raw)}

        self.threads: list[dict[str, float]] = [{} for _ in raw]   # tid -> % of one core
        for r in load_rows(folder, "threads"):
            i = index.get(r["qpc"])
            if i is not None and self.span[i] > 0:
                self.threads[i][r["tid"]] = (_num(r["cpu_ms"]) or 0.0) / (10 * self.span[i])
        names: dict[str, str] = {}
        self.procs: list[list[dict]] = [[] for _ in raw]
        for r in load_rows(folder, "processes"):
            names[r["pid"]] = r["name"]
            i = index.get(r["qpc"])
            if i is not None:
                self.procs[i].append({"name": r["name"], "cpu": _num(r["cpu_ms"]) or 0.0,
                                      "read": _num(r["read_bytes"]) or 0.0, "write": _num(r["write_bytes"]) or 0.0})

        game_pid = str(meta.get("pid"))
        gpu: dict[float, dict] = {}
        for r in load_rows(folder, "gpu"):
            g = gpu.setdefault((r["qpc"] - origin) / freq, {
                "game": 0.0, "others": defaultdict(float), "adapters": {}, "vram_game": 0.0, "shared_game": 0.0, "luid": None})
            value, mine = _num(r["value"]) or 0.0, r["pid"] == game_pid
            if r["kind"] == "engine" and mine:
                g["game"] = max(g["game"], value)   # the busiest engine, as in Task Manager
            elif r["kind"] == "engine":
                who = names.get(r["pid"], f"pid {r['pid']}")
                g["others"][who] = max(g["others"][who], value)
            elif r["kind"] == "dedicated":
                g["adapters"][r["engine"]] = value
            elif r["kind"] == "proc_dedicated" and mine and value > g["vram_game"]:
                g["vram_game"], g["luid"] = value, r["engine"]
            elif r["kind"] == "proc_shared" and mine:
                g["shared_game"] += value
        self.gpu_times = sorted(gpu)
        self.gpu = [gpu[t] for t in self.gpu_times]

        # Usual values, to tell "reading right now" from "always reading this much".
        self.base_read, self.base_hard = self._usual("game_read_bytes"), self._usual("game_hard_faults")

    def _usual(self, key: str) -> float:
        rates = [(r.get(key) or 0.0) / s for r, s in zip(self.rows, self.span) if s > 0]
        return median(rates) if rates else 0.0

    def overlapping(self, start: float, end: float) -> range:
        lo = bisect_right(self.edges, start)
        if lo >= len(self.edges) or self.edges[lo] - self.span[lo] >= end:
            return range(0)
        return range(lo, min(bisect_left(self.edges, end), len(self.edges) - 1) + 1)

    def share(self, i: int, start: float, end: float) -> float:
        """Seconds of sample i that fall between start and end."""
        return max(0.0, min(end, self.edges[i]) - max(start, self.edges[i] - self.span[i]))

    def gpu_after(self, t: float) -> dict | None:
        """The first GPU sample after t. It averages the half second before it, so it includes t."""
        i = bisect_left(self.gpu_times, t)
        return self.gpu[i] if i < len(self.gpu) and self.gpu_times[i] - t <= 1.0 else None

    def loading(self, i: int) -> bool:
        """Did the game read clearly more than usual during sample i?"""
        s = max(self.span[i], 0.01)
        read, hard = (self.rows[i].get("game_read_bytes") or 0) / s, (self.rows[i].get("game_hard_faults") or 0) / s
        return read >= max(20 * MB, 4 * self.base_read) or hard >= max(500, 4 * self.base_hard)

    def threads_by_second(self) -> list[dict[str, float]]:
        """Thread load per second. Windows counts CPU time in ~16 ms ticks, so 0.1 s alone is noisy."""
        load: dict[int, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        spans: dict[int, float] = defaultdict(float)
        for edge, span, threads in zip(self.edges, self.span, self.threads):
            spans[int(edge)] += span
            for tid, pct in threads.items():
                load[int(edge)][tid] += pct * span
        return [{t: v / spans[k] for t, v in load[k].items()} for k in sorted(spans) if spans[k] >= 0.5]


# ---------------------------------------------------------------- spikes

def find_spikes(frames: list[dict]) -> list[dict]:
    """Frames that took twice the local median and 4 ms more. Neighbours within 0.1 s are one event."""
    events: list[dict] = []
    for f, usual in zip(frames, local_medians([f["ft"] for f in frames])):
        if f["ft"] <= max(SPIKE_FACTOR * usual, usual + SPIKE_MS):
            continue
        if events and f["t"] - events[-1]["end"] <= 0.1:
            event = events[-1]
        else:
            event = {"t": f["t"], "count": 0, "worst": f, "usual": usual}
            events.append(event)
        event["count"] += 1
        event["end"] = f["t"] + f["ft"] / 1000
        if f["ft"] > event["worst"]["ft"]:
            event["worst"], event["usual"] = f, usual
    return events


def explain(event: dict, tl: Timeline) -> dict:
    """Likely cause of one spike, with the numbers behind it."""
    f = event["worst"]
    start, end = f["t"], f["t"] + f["ft"] / 1000
    samples = list(tl.overlapping(start, end))
    seen: dict = {}
    loading = crowded = False
    top = covered = 0.0
    if samples:
        weights = [tl.share(i, start, end) for i in samples]
        covered = sum(weights) * 1000
        load: dict[str, float] = defaultdict(float)
        for i, weight in zip(samples, weights):
            for tid, pct in tl.threads[i].items():
                load[tid] += pct * weight * 1000 / max(covered, 1e-9)
        top = max(load.values(), default=0.0)
        span = sum(tl.span[i] for i in samples) * 1000
        loading = any(tl.loading(i) for i in samples)
        seen["game_read_mb"] = round(sum(tl.rows[i].get("game_read_bytes") or 0 for i in samples) / MB, 1)
        seen["game_hard_faults"] = int(sum(tl.rows[i].get("game_hard_faults") or 0 for i in samples))
        seen["cpu_total_pct"] = max(tl.rows[i].get("cpu_pct") or 0 for i in samples)
        seen["busiest_thread_pct"] = round(min(top, 100.0))
        crowded = seen["cpu_total_pct"] >= CROWDED
        others: dict[str, float] = defaultdict(float)
        for i in samples:
            for p in tl.procs[i]:
                others[p["name"]] += 100 * p["cpu"] / span
        seen["other_programs"] = {n: round(p) for n, p in sorted(others.items(), key=lambda x: -x[1])[:3] if p >= 20}
    near = tl.gpu_after(start)
    rival = max(near["others"].items(), key=lambda x: x[1], default=None) if near else None
    if rival and rival[1] >= 15:
        seen["gpu_also_used_by"] = {rival[0]: round(rival[1])}

    if f["busy"] is None or f["gpu"] is None or f["wait"] is None:
        cause = "unknown"
    elif f["gpu"] >= 0.6 * f["ft"]:
        cause = "gpu_shared" if "gpu_also_used_by" in seen else "gpu_work"
    elif f["wait"] >= 0.6 * f["ft"]:
        cause = "present_wait"
    elif f["busy"] < 0.6 * f["ft"]:
        cause = "mixed"
    elif not samples:
        cause = "unknown"
    elif loading:
        cause = "loading"
    elif crowded:
        cause = "cpu_contention"
    elif covered < MIN_OVERLAP_MS:
        cause = "cpu_short"
    else:
        cause = "game_cpu" if top >= 70 else "cpu_blocked"
    return {"t": round(f["t"], 2), "worst_t": f["t"], "ms": round(f["ft"], 1), "usual_ms": round(event["usual"], 1),
            "frames": event["count"], "cpu_busy_ms": f["busy"], "gpu_busy_ms": f["gpu"], "present_wait_ms": f["wait"],
            "cause": cause, "evidence": seen}


def loading_link(spikes: list[dict], tl: Timeline) -> dict | None:
    """How often the game was loading during spikes, against how often it was loading anyway."""
    if not tl.rows or len(spikes) < MIN_SPIKES:
        return None
    usual = sum(tl.loading(i) for i in range(len(tl.rows))) / len(tl.rows)
    hits = sum(any(tl.loading(i) for i in tl.overlapping(s["t"], s["t"] + s["ms"] / 1000)) for s in spikes)
    return {"during_spikes_pct": round(100 * hits / len(spikes), 1), "all_the_time_pct": round(100 * usual, 1)}


def short_stalls(spikes: list[dict], tl: Timeline, threads: dict) -> dict | None:
    """Short CPU-side spikes can't be judged alone, but the tick error averages out over many.

    Takes what the busiest thread used in each sample, removes its usual use outside the spike, and
    spreads the rest over the spikes: near 100% means computing, near 0% means waiting.
    """
    short = [s for s in spikes if s["cause"] == "cpu_short"]
    if len(short) < 20 or not threads:
        return None
    tid = str(threads["busiest"][0]["tid"])
    hit = {i for s in spikes for i in tl.overlapping(s["worst_t"], s["worst_t"] + s["ms"] / 1000)}
    calm = [t.get(tid, 0.0) for i, t in enumerate(tl.threads) if i not in hit]
    if not calm:
        return None
    usual = sum(calm) / len(calm)
    used = length = 0.0
    for s in short:
        start, end = s["worst_t"], s["worst_t"] + s["ms"] / 1000
        for i in tl.overlapping(start, end):
            inside = tl.share(i, start, end)
            used += tl.threads[i].get(tid, 0.0) * tl.span[i] - usual * (tl.span[i] - inside)
            length += inside
    pct = max(0.0, min(100.0, used / length)) if length else 0.0
    return {"spikes": len(short), "tid": int(tid), "busy_pct": round(pct)}


# ---------------------------------------------------------------- whole-battle numbers

def thread_stats(tl: Timeline, meta: dict) -> dict:
    seconds = tl.threads_by_second()
    if not seconds:
        return {}
    load: dict[str, list[float]] = defaultdict(list)
    for s in seconds:
        for tid, pct in s.items():
            load[tid].append(pct)
    n = len(seconds)
    for values in load.values():
        values += [0.0] * (n - len(values))   # seconds in which the thread slept
        values.sort()
    created = meta.get("thread_created") or {}
    first = min(created, key=lambda t: created[t], default=None)
    return {
        "saturated_seconds_pct": round(100 * sum(max(s.values(), default=0) >= SATURATED for s in seconds) / n, 1),
        "busiest": [{"tid": int(t), "first_thread": t == first, "avg_pct": round(sum(v) / n, 1),
                     "p95_pct": round(percentile(v, .95), 1),
                     "saturated_seconds_pct": round(100 * sum(p >= SATURATED for p in v) / n, 1)}
                    for t, v in sorted(load.items(), key=lambda x: -sum(x[1]))[:8]],
    }


def process_stats(tl: Timeline) -> list[dict]:
    total: dict[str, dict] = defaultdict(lambda: {"cpu": 0.0, "peak": 0.0, "read": 0.0, "write": 0.0, "gpu": 0.0})
    for sample, span in zip(tl.procs, tl.span):
        now: dict[str, float] = defaultdict(float)
        for p in sample:
            for key in ("cpu", "read", "write"):
                total[p["name"]][key] += p[key]
            now[p["name"]] += p["cpu"]
        for name, ms in now.items():
            total[name]["peak"] = max(total[name]["peak"], ms / (10 * max(span, 0.01)))
    for g in tl.gpu:
        for name, pct in g["others"].items():
            total[name]["gpu"] += pct / len(tl.gpu)
    seconds = sum(tl.span) or 1
    rows = [{"name": n, "avg_core_pct": round(v["cpu"] / (10 * seconds), 1), "peak_core_pct": round(v["peak"]),
             "avg_gpu_pct": round(v["gpu"], 1), "read_mb": round(v["read"] / MB, 1), "write_mb": round(v["write"] / MB, 1)}
            for n, v in total.items()]
    return sorted(rows, key=lambda r: -(r["avg_core_pct"] + r["avg_gpu_pct"]))[:10]


def system_stats(tl: Timeline, meta: dict) -> dict:
    if not tl.rows:
        return {}

    def col(key: str) -> list[float]:
        return [r[key] for r in tl.rows if r.get(key) is not None]

    cpu, seconds = col("cpu_pct"), sum(tl.span) or 1
    cores = []
    while values := col(f"core{len(cores)}_pct"):
        cores.append(round(sum(values) / len(values)))
    out = {
        "cpu_avg_pct": round(sum(cpu) / len(cpu), 1), "cpu_p95_pct": round(percentile(sorted(cpu), .95), 1),
        "interrupt_avg_pct": round(sum(col("interrupt_pct")) / len(cpu), 2), "core_avg_pct": cores,
        "ram_lowest_free_gb": round(min(col("ram_avail_bytes")) / GB, 1),
        "game_ram_peak_gb": round(max(col("game_ws_bytes")) / GB, 1),
        "game_read_mb": round(sum(col("game_read_bytes")) / MB),
        "game_hard_faults_per_s": round(sum(col("game_hard_faults")) / seconds, 1),
        "disks": {d: {"read_mb": round(sum(col(f"disk_{d}_read_bytes")) / MB),
                      "ms_per_read": round(sum(col(f"disk_{d}_read_ms")) / max(1, sum(col(f"disk_{d}_reads"))), 2)}
                  for d in tl.disks},
    }
    if tl.gpu:
        luid = next((g["luid"] for g in tl.gpu if g["luid"]), None)
        vram = max((x["vram_bytes"] for x in meta.get("system", {}).get("gpus", [])), default=0)
        out |= {
            "gpu_game_avg_pct": round(sum(g["game"] for g in tl.gpu) / len(tl.gpu), 1),
            "vram_game_peak_gb": round(max(g["vram_game"] for g in tl.gpu) / GB, 1),
            "vram_used_peak_gb": round(max(g["adapters"].get(luid, 0.0) for g in tl.gpu) / GB, 1),
            "vram_total_gb": round(vram / GB, 1),
            "vram_overflow_peak_gb": round(max(g["shared_game"] for g in tl.gpu) / GB, 1),
        }
    return out


def find_warnings(frames: list[dict], info: dict, stats: dict, tl: Timeline, meta: dict, spikes: list[dict]) -> list[str]:
    out = []
    if stats["seconds"] < MIN_SECONDS or stats["frames"] < MIN_FRAMES:
        out.append(f"Only {stats['seconds']:.0f} s and {stats['frames']} frames. That's too short to judge lows or spikes. Record at least a few minutes.")
    elif stats["frames"] < 10000:
        out.append("The 0.1% low rests on fewer than 10 frames, so one hitch can swing it.")
    if stats["limited_by_pct"].get("unknown", 0) > 5:
        out.append("PresentMon gave no CPU/GPU split for part of the recording. Those frames count as unknown.")
    if info.get("lost_events"):
        out.append("PresentMon lost some frames, so FPS, lows and spikes can all be wrong. See presentmon.log.")
    extra = sum(info["swap_chains"].values()) - stats["frames"]
    if extra > 0.05 * stats["frames"]:
        out.append(f"The game also presented {extra} frames another way. Frame generation or an overlay may be active. Only the main frames are analysed.")
    if not meta:
        out.append("`meta.json` is missing, so the settings are unknown.")
    if not tl.rows:
        out.append("There is no CPU, disk or process data, so CPU-side spikes can't be explained.")
    else:
        late = sum(s > LATE_S for s in tl.span)
        if late:
            out.append(f"{late} samples came late (over {LATE_S} s apart). Evidence there is weaker, and the PC itself may have frozen.")
        missing = frames[-1]["t"] - tl.edges[-1]
        if missing > 2:
            out.append(f"The last {missing:.0f} s have frame times but no CPU data.")
        if not tl.gpu:
            out.append("There are no GPU load or VRAM numbers.")
    if meta.get("sampler_error"):
        out.append(f"CPU sampling stopped early: {meta['sampler_error']}")
    if meta.get("ended_early"):
        out.append(f"The recording ended by itself because {meta['ended_early']}.")
    if 0 < len(spikes) < MIN_SPIKES:
        out.append(f"There are only {len(spikes)} spike(s), too few to see a pattern.")
    created = min((meta.get("thread_created") or {}).values(), default=None)   # 100 ns units since 1601
    modified = meta.get("proxy_ini_modified")
    if created and modified and modified > created / 1e7 - 11644473600:
        out.append("The proxy ini changed after the game started. Trust `proxy_loaded_config`, not `proxy_ini`.")
    return out


def verdict(stats: dict, threads: dict, system: dict) -> list[str]:
    """Plain conclusions, each backed by a number."""
    share = {k: stats["limited_by_pct"].get(k, 0) for k in ("gpu", "cap", "cpu", "turns", "wait")}
    out = []
    name = max(share, key=lambda k: share[k])
    pct = share[name]
    if stats["limited_by_pct"].get("unknown", 0) > 50:
        out.append("The recording can't show what limited the frame rate.")
    elif pct < 50:
        out.append(f"No single limit: GPU {share['gpu']}%, RivaTuner's FPS cap {share['cap']}%, CPU side {share['cpu']}%, taking turns {share['turns']}%, waiting in Present {share['wait']}% of the time.")
    elif name == "gpu":
        out.append(f"Mostly **GPU-limited** ({pct}% of the time). Less graphics load would raise FPS. A faster CPU wouldn't.")
    elif name == "cap":
        out.append(f"Mostly held by **RivaTuner's FPS cap** ({pct}% of the time). The PC had power to spare in those frames.")
    elif name == "turns":
        out.append(f"Mostly **CPU and GPU taking turns** ({pct}% of the time). Neither is busy all the time, but one waits for the other. A short frame queue can cause this, but only a second recording with another MaxFrameLatency can prove it.")
    elif name == "wait":
        out.append(f"Mostly **waiting in Present** ({pct}% of the time), with CPU and GPU time to spare. V-sync, an FPS cap or the frame queue sets the pace.")
    elif not threads:
        out.append(f"Mostly **held up on the CPU side** ({pct}% of the time). Without thread data it can't be narrowed down.")
    elif threads["saturated_seconds_pct"] >= 50:
        out.append(f"Mostly **CPU-limited by a single thread** ({pct}% of the time). One game thread was flat out in {threads['saturated_seconds_pct']}% of seconds. More cores wouldn't help.")
    elif system.get("cpu_avg_pct", 0) >= CROWDED:
        out.append(f"Mostly **CPU-limited with the whole CPU busy** ({pct}% of the time, CPU at {system['cpu_avg_pct']}%).")
    else:
        out.append(f"Mostly **held up on the CPU side** ({pct}% of the time), but a game thread was flat out in only {threads['saturated_seconds_pct']}% of seconds. So it was mostly waiting, not computing: an FPS cap in the game or an overlay, locks between threads, or the driver.")
    paced = name == "wait" or (name == "cpu" and threads and threads["saturated_seconds_pct"] < 50)
    if paced and stats["near_median_pct"] >= 80:
        out.append(f"{stats['near_median_pct']}% of frames took nearly the same time (about {1000 / stats['frametime_ms']['p50']:.0f} FPS). That looks like a cap or V-sync.")
    if system.get("vram_total_gb") and system["vram_used_peak_gb"] >= 0.95 * system["vram_total_gb"]:
        out.append(f"VRAM was almost full ({system['vram_used_peak_gb']} of {system['vram_total_gb']} GB), which can cause stutter.")
    if system.get("ram_lowest_free_gb", 99) < 1.5:
        out.append(f"RAM nearly ran out. Only {system['ram_lowest_free_gb']} GB was free at the worst moment.")
    return out


# ---------------------------------------------------------------- report

def load_capture(folder: Path) -> tuple[list[dict], dict, Timeline, dict]:
    meta_path = folder / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
    frames, info = load_frames(folder)
    if not frames:
        missing = info["missing_columns"]
        raise ValueError("no frames in this recording" + (f" (missing columns: {', '.join(missing)})" if missing else "")
                         + ". See presentmon.log in the same folder.")
    freq = float(meta.get("qpc_frequency", 10_000_000))
    origin = float(meta.get("qpc_start", frames[0]["start"]))
    for f in frames:
        f["t"] = (f["start"] - origin) / freq
    align_gpu(frames)
    log = folder / "presentmon.log"
    info["lost_events"] = bool(log.is_file() and re.search(r"overflowed|lost", log.read_text(encoding="utf-8", errors="replace"), re.I))
    return frames, info, Timeline(folder, freq, origin, meta), meta


def analyse(folder: Path) -> dict:
    frames, info, tl, meta = load_capture(folder)
    stats = frame_stats(frames, meta.get("rtss_fps_limit") or 0)
    spikes = [explain(e, tl) for e in find_spikes(frames)]
    threads, system = thread_stats(tl, meta), system_stats(tl, meta)

    def lost(items) -> int:
        return round(sum(s["ms"] - s["usual_ms"] for s in items))

    return {
        "format": 1, "capture": folder.name,
        "verdict": verdict(stats, threads, system),
        "warnings": find_warnings(frames, info, stats, tl, meta, spikes),
        "frames": stats | {k: info[k] for k in ("swap_chains", "present_modes", "bad_rows")},
        "limits": [{"limit": k, "text": LIMIT_TEXT[k], "pct": v} for k, v in stats["limited_by_pct"].items()],
        "graph": frame_graph(frames),
        "spikes": {
            "count": len(spikes), "per_minute": round(60 * len(spikes) / max(stats["seconds"], 0.1), 1), "lost_ms": lost(spikes),
            "causes": [{"cause": c, "text": CAUSE_TEXT[c], "spikes": n, "lost_ms": lost(s for s in spikes if s["cause"] == c)}
                       for c, n in Counter(s["cause"] for s in spikes).most_common()],
            "loading_link": loading_link(spikes, tl), "short_stalls": short_stalls(spikes, tl, threads),
            "worst": sorted(spikes, key=lambda s: -s["ms"])[:100]},
        "threads": threads, "system": system, "other_programs": process_stats(tl),
        "settings": {k: v for k, v in meta.items() if k != "thread_created"},
    }


def _clock(t: float) -> str:
    t = max(t, 0)
    return f"{int(t // 60)}:{t % 60:04.1f}"


def _spike_row(x: dict) -> str:
    e, seen = x["evidence"], []
    if e.get("game_read_mb", 0) >= 1:
        seen.append(f"game read {e['game_read_mb']} MB")
    if e.get("game_hard_faults", 0) >= 20:
        seen.append(f"{e['game_hard_faults']} page-ins")
    if "busiest_thread_pct" in e:
        seen.append(f"busiest game thread {e['busiest_thread_pct']}%, whole CPU {e['cpu_total_pct']:.0f}%")
    seen += [f"{n} {p}% of a core" for n, p in e.get("other_programs", {}).items()]
    seen += [f"{n} {p}% of the GPU" for n, p in e.get("gpu_also_used_by", {}).items()]
    split = " / ".join("?" if v is None else f"{v:.0f}" for v in (x["cpu_busy_ms"], x["gpu_busy_ms"], x["present_wait_ms"]))
    return (f"| {_clock(x['t'])} | {x['ms']} ms ({x['usual_ms']}) | {split} | {CAUSE_TEXT[x['cause']].split(' (')[0]} "
            f"| {'; '.join(seen) or 'no data'} |")


def report(s: dict) -> str:
    f, sp, th, sy, cfg = s["frames"], s["spikes"], s["threads"], s["system"], s["settings"]
    line = [f"# Battle recording {s['capture']}", "", "## In short", ""] + [f"- {v}" for v in s["verdict"]]
    if sp["causes"]:
        top = sp["causes"][0]
        line.append(f"- {sp['count']} spikes ({sp['per_minute']} a minute). Most common likely cause: {top['text']}, {top['spikes']} times.")
    else:
        line.append("- No spikes.")
    if s["warnings"]:
        line += ["", "## Limits of this recording", ""] + [f"- {x}" for x in s["warnings"]]

    ms = f["frametime_ms"]
    line += ["", "## Frame rate", "", "| | |", "|---|---:|",
             f"| Length | {f['seconds']} s, {f['frames']} frames |", f"| Average | {f['avg_fps']} FPS |",
             f"| 1% low | {f['low_1pct_fps']} FPS |", f"| 0.1% low | {f['low_0_1pct_fps']} FPS |",
             f"| Frame time: typical / 99% / worst | {ms['p50']} / {ms['p99']} / {ms['max']} ms |",
             f"| Uneven frames (microstutter) | {f['uneven_frames_pct']}% |",
             f"| Rendered but never shown | {f['not_displayed_pct']}% |",
             "", "What limited the frame rate:", "", "| Limit | Share of time |", "|---|---:|"]
    line += [f"| {LIMIT_TEXT[k]} | {v}% |" for k, v in f["limited_by_pct"].items()]

    if sp["causes"]:
        line += ["", "## Spikes", "", "| Likely cause | Spikes | Time lost |", "|---|---:|---:|"]
        line += [f"| {c['text']} | {c['spikes']} | {c['lost_ms']} ms |" for c in sp["causes"]]
        link = sp["loading_link"]
        if link:
            a, b = link["during_spikes_pct"], link["all_the_time_pct"]
            line += ["", f"The game was loading data in {a}% of spikes and {b}% of all samples. "
                     + ("Loading goes along with the spikes." if a >= 10 and a >= 2 * b else "Loading doesn't stand out during spikes.")]
        short = sp["short_stalls"]
        if short:
            p = short["busy_pct"]
            line += ["", f"Over the {short['spikes']} short CPU-side spikes together, the game's busiest thread was working about {p}% of the time. "
                     + ("So they were mostly computing." if p >= 75 else "So they were mostly waiting." if p <= 40 else "So they were partly computing, partly waiting.")]
        line += ["", "Worst ones:", "", "| Time | Took (usual) | CPU / GPU / wait ms | Likely cause | Seen at that moment |", "|---|---|---|---|---|"]
        line += [_spike_row(x) for x in sp["worst"][:20]]

    if th:
        line += ["", "## Busiest game threads", "", f"A thread was flat out in {th['saturated_seconds_pct']}% of seconds.", "",
                 "| Thread | Average | Busy moments (95%) | Seconds flat out |", "|---|---:|---:|---:|"]
        line += [f"| {t['tid']}{' (started first)' if t['first_thread'] else ''} | {t['avg_pct']}% | {t['p95_pct']}% | {t['saturated_seconds_pct']}% |"
                 for t in th["busiest"]]
    if sy:
        line += ["", "## PC", "", f"- Whole CPU: {sy['cpu_avg_pct']}% on average, {sy['cpu_p95_pct']}% in busy moments."]
        cores, kinds = sy["core_avg_pct"], (cfg.get("system") or {}).get("core_class") or []
        if len(kinds) == len(cores) and len(set(kinds)) > 1:
            for kind, label in ((max(kinds), "Fast cores"), (min(kinds), "Efficiency cores")):
                line.append(f"- {label}: " + ", ".join(f"{p}%" for p, k in zip(cores, kinds) if k == kind))
        else:
            line.append("- Cores: " + ", ".join(f"{p}%" for p in cores))
        if "gpu_game_avg_pct" in sy:
            line.append(f"- GPU: the game used {sy['gpu_game_avg_pct']}% on average.")
            line.append(f"- VRAM: peaked at {sy['vram_used_peak_gb']} of {sy['vram_total_gb']} GB, {sy['vram_game_peak_gb']} GB of it by the game. The game also kept {sy['vram_overflow_peak_gb']} GB of graphics data in normal RAM.")
        line.append(f"- RAM: the game peaked at {sy['game_ram_peak_gb']} GB, and at least {sy['ram_lowest_free_gb']} GB stayed free.")
        line.append(f"- Loading: the game read {sy['game_read_mb']} MB, with {sy['game_hard_faults_per_s']} page-ins a second. Disks: "
                    + ", ".join(f"{d} read {v['read_mb']} MB ({v['ms_per_read']} ms each)" for d, v in sy["disks"].items()) + ".")
    if s["other_programs"]:
        line += ["", "## Other programs", "", "For CPU, 100% is one full core.", "",
                 "| Program | CPU average | CPU peak | GPU average | Read / written |", "|---|---:|---:|---:|---:|"]
        line += [f"| {p['name']} | {p['avg_core_pct']}% | {p['peak_core_pct']}% | {p['avg_gpu_pct']}% | {p['read_mb']} / {p['write_mb']} MB |"
                 for p in s["other_programs"]]
    game = cfg.get("game_settings") or {}
    line += ["", "## Settings", "", f"- Game: {cfg.get('game_version') or 'unknown'}",
             f"- Fullscreen size: {game.get('fullscreenWidth', '?')}x{game.get('fullscreenHeight', '?')} at {game.get('fullscreenRefresh', '?')} Hz. "
             f"Window mode {game.get('windowMode', '?')}, V-sync {game.get('waitVSync', '?')}",
             f"- RivaTuner FPS cap: {cfg.get('rtss_fps_limit') or 'none found'}",
             f"- Proxy settings the game loaded: {cfg.get('proxy_loaded_config') or 'unknown'}",
             f"- Shown as: {', '.join(f['present_modes'])}", "- The rest is in `summary.json` under `settings`.", ""]
    return "\n".join(line)


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__)
        return 2
    folder = Path(argv[0]).resolve()
    try:
        summary = analyse(folder)
    except (OSError, ValueError) as exc:
        print(f"Can't analyse {folder}: {exc}")
        return 1
    (folder / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    text = report(summary)
    (folder / "report.md").write_text(text, encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
