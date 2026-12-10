"""Compare battle capture folders.

  python -B perf/compare_captures.py <dir_a> <dir_b> [--dir-a2 <dir> ...] [--dir-b2 <dir> ...]

Additional --dir-a2/--dir-b2 folders are repeat runs; rows use each side's arithmetic mean.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import analyze_battle as ab


def _pct(values: list[float], q: float) -> float | None:
    values = sorted(values)
    if not values:
        return None
    return ab.percentile(values, q)


def capture_metrics(folder: Path) -> dict[str, float | None]:
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    freq, origin = float(meta["qpc_frequency"]), float(meta["qpc_start"])
    frames, _ = ab.load_frames(folder)
    if not frames:
        raise ValueError(f"{folder}: no usable PresentMon frames")
    # Keep PresentMon's raw GPUBusy values here; the baseline's GPU threshold and
    # GPU percentile stats are reported on the frame-request rows. analyze_battle
    # shifts GPU work only when it attributes an individual hitch to a frame.
    times = [f["ft"] for f in frames]
    ordered = sorted(times)
    gpubusy = [f["gpu"] for f in frames if f["gpu"] is not None]
    long = [f for f in frames if f["ft"] > 6.5]
    gpu_long = sum(f["gpu"] > 6.06 for f in long if f["gpu"] is not None)
    cpu_side_long = sum(f["gpu"] <= 6.06 for f in long if f["gpu"] is not None)
    gpu_unknown_long = sum(f["gpu"] is None for f in long)

    tl = ab.Timeline(folder, freq, origin, meta)
    thread_rows = ab.load_rows(folder, "threads")
    switch_seconds = sum(float(r.get("switches") or 0) for r in thread_rows) / max(sum(tl.span), 1e-9) if thread_rows else None
    created = meta.get("thread_created") or {}
    main_tid = min(created, key=lambda tid: created[tid], default=None)
    main_seconds = [second.get(str(main_tid), 0.0) for second in tl.threads_by_second()] if main_tid else []
    system = tl.rows
    reads = sum(r.get("game_read_bytes") or 0 for r in system) / ab.MB
    page_faults = sum(r.get("game_page_faults") or 0 for r in system)
    out: dict[str, float | None] = {
        "avg_fps": 1000 * len(times) / sum(times),
        "low_1pct_fps": ab.low_fps(ordered, .01),
        "low_0_1pct_fps": ab.low_fps(ordered, .001),
        "ft_p50": _pct(times, .5), "ft_p95": _pct(times, .95), "ft_p99": _pct(times, .99),
        "ft_p99_9": _pct(times, .999), "ft_max": max(times),
        "gpu_p50": _pct(gpubusy, .5), "gpu_p95": _pct(gpubusy, .95),
        "gpu_p99": _pct(gpubusy, .99), "gpu_max": max(gpubusy) if gpubusy else None,
        "frames_gt_6_5": len(long),
        "frames_gt_6_5_gpu": gpu_long if gpubusy else None,
        "frames_gt_6_5_cpu_side": cpu_side_long if gpubusy else None,
        "frames_gt_6_5_gpu_unknown": gpu_unknown_long,
        "frames_ge_10": sum(f["ft"] >= 10 for f in frames),
        "frames_lt_5_8": sum(f["ft"] < 5.8 for f in frames),
        "ctx_switches_s": switch_seconds,
        "main_avg": sum(main_seconds) / len(main_seconds) if main_seconds else None,
        "main_p95": _pct(main_seconds, .95),
        "game_read_mb": reads if system and "game_read_bytes" in system[0] else None,
        "page_faults": page_faults if system and "game_page_faults" in system[0] else None,
    }
    return out


METRICS = [
    ("Average FPS", "avg_fps", "{:.1f}"), ("1% low FPS", "low_1pct_fps", "{:.1f}"),
    ("0.1% low FPS", "low_0_1pct_fps", "{:.1f}"),
    ("Frame time p50 (ms)", "ft_p50", "{:.2f}"), ("Frame time p95 (ms)", "ft_p95", "{:.2f}"),
    ("Frame time p99 (ms)", "ft_p99", "{:.2f}"), ("Frame time p99.9 (ms)", "ft_p99_9", "{:.2f}"),
    ("Frame time max (ms)", "ft_max", "{:.2f}"),
    ("GPUBusy p50 (ms)", "gpu_p50", "{:.2f}"), ("GPUBusy p95 (ms)", "gpu_p95", "{:.2f}"),
    ("GPUBusy p99 (ms)", "gpu_p99", "{:.2f}"), ("GPUBusy max (ms)", "gpu_max", "{:.2f}"),
    ("Frames > 6.5 ms (total)", "frames_gt_6_5", "{:.0f}"),
    ("Frames > 6.5 ms (GPUBusy > 6.06 ms)", "frames_gt_6_5_gpu", "{:.0f}"),
    ("Frames > 6.5 ms (GPUBusy <= 6.06 ms; CPU/wait side)", "frames_gt_6_5_cpu_side", "{:.0f}"),
    ("Frames > 6.5 ms (GPUBusy missing)", "frames_gt_6_5_gpu_unknown", "{:.0f}"),
    ("Frames >= 10 ms", "frames_ge_10", "{:.0f}"), ("Frames < 5.8 ms", "frames_lt_5_8", "{:.0f}"),
    ("Game context switches/s", "ctx_switches_s", "{:.0f}"),
    ("Main thread CPU avg (%)", "main_avg", "{:.1f}"), ("Main thread CPU p95 (%)", "main_p95", "{:.1f}"),
    ("Game reads (MB)", "game_read_mb", "{:.1f}"), ("Game page faults", "page_faults", "{:.0f}"),
]


def _show(value: float | None, fmt: str) -> str:
    return "n/a" if value is None or not math.isfinite(value) else fmt.format(value)


def render(a: list[dict], b: list[dict]) -> str:
    lines = ["| Metric | A" + (f" mean ({len(a)} runs)" if len(a) > 1 else "") + " | B" + (f" mean ({len(b)} runs)" if len(b) > 1 else "") + " | Delta (B - A) |",
             "|---|---:|---:|---:|"]
    for label, key, fmt in METRICS:
        av = sum(v[key] for v in a if v[key] is not None) / sum(v[key] is not None for v in a) if any(v[key] is not None for v in a) else None
        bv = sum(v[key] for v in b if v[key] is not None) / sum(v[key] is not None for v in b) if any(v[key] is not None for v in b) else None
        delta = bv - av if av is not None and bv is not None else None
        lines.append(f"| {label} | {_show(av, fmt)} | {_show(bv, fmt)} | {_show(delta, fmt if fmt != '{:.0f}' else '{:+.0f}') if delta is not None else 'n/a'} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dir_a", type=Path)
    parser.add_argument("dir_b", type=Path)
    parser.add_argument("--dir-a2", type=Path, action="append", default=[], help="additional A repeat run; may be given more than once")
    parser.add_argument("--dir-b2", type=Path, action="append", default=[], help="additional B repeat run; may be given more than once")
    args = parser.parse_args(argv)
    try:
        a = [capture_metrics(p) for p in [args.dir_a, *args.dir_a2]]
        b = [capture_metrics(p) for p in [args.dir_b, *args.dir_b2]]
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"Can't compare captures: {exc}", file=sys.stderr)
        return 1
    print(render(a, b))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
