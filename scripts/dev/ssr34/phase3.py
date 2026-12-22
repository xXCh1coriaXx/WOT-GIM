"""Audit RDNA group sizes, compact geometry and winner write pressure offline."""

import csv
import json
import subprocess
import sys

import numpy as np

from phase2 import FIELDS, ROOT as FIX, SRC, compare

ROOT = FIX.parent / "phase3"
LABELS = ["all256", "tile256", "tile128", "tile64"]
N = 1280 * 720


def bench():
    with (ROOT / "timing.csv").open("w") as log:
        subprocess.run(
            [ROOT / "bench.exe", SRC, FIX, FIX / "frames.txt", ROOT],
            cwd=SRC.parent / "ssr33",
            stdout=log,
            check=True,
        )


def audit_frame(name, rows):
    src, dst = FIX / name, ROOT / name
    inputs = np.memmap(src / "inputs.bin", np.float32, "r", shape=(5, 720, 1280, 4))
    demand = (inputs[3, :, :, 3] < 0) & (inputs[2, :, :, 3] < 1)
    tiles = demand.reshape(45, 16, 80, 16).any(axis=(1, 3))
    record = dict(
        name=name,
        warm=int(rows[0]["warm"]),
        tiles=int(tiles.sum()),
        pixels=int(demand.sum()),
    )
    obs = np.memmap(src / "snapshot.bin", np.uint32, "r").reshape(4 * N, 4)
    geom = np.memmap(dst / "geometry.bin", np.uint32, "r").reshape(4 * N, 2)
    color = np.memmap(dst / "color.bin", np.uint32, "r")
    assert color.shape == (4 * N,)
    record["history_errors"] = sum(
        int(np.count_nonzero(a != b))
        for a, b in (
            (geom[:, 0] & 0x7FFFFFFF, obs[:, 0]),
            (geom[:, 0] >> 31, obs[:, 3]),
            (geom[:, 1], obs[:, 1]),
            (color, obs[:, 2]),
        )
    )
    attempts = np.memmap(dst / "all.bin", np.uint32, "r").reshape(2, N)
    record["counter_errors"] = compare(dst / "all.bin", dst / "tiled.bin")
    record["writes"] = int(attempts.sum())
    record["excess"] = record["writes"] - int(np.count_nonzero(attempts))
    record["peak"] = int(attempts.max())
    record["errors"] = 0
    assert len(rows) == 32
    for v, label in enumerate(LABELS):
        runs = [r for r in rows if int(r["variant"]) == v]
        assert sorted(int(r["rep"]) for r in runs) == list(range(8))
        for key in ("hits", "composite"):
            record["errors"] += compare(dst / f"{v}-{key}.bin", src / f"seed-{key}.bin")
        times = np.array([[float(r[k]) for k in FIELDS[4:]] for r in runs])
        assert np.isfinite(times).all() and (times[:, -1] > 0).all()
        record[label] = dict(zip(FIELDS[4:], np.median(times, axis=0).tolist()))
        record[label]["best"] = float(times[:, -1].min())
        record[label]["worst"] = float(times[:, -1].max())
    return record


def summarize(rows, limit):
    result = {
        k: sum(r[k] for r in rows)
        for k in ("history_errors", "errors", "counter_errors", "writes", "excess")
    }
    result.update(
        frames=len(rows),
        peak=max(r["peak"] for r in rows),
        tiles=[min(r["tiles"] for r in rows), max(r["tiles"] for r in rows)],
    )
    for label in LABELS:
        frame = [r[label] for r in rows]
        result[label] = {k: float(np.mean([f[k] for f in frame])) for k in frame[0]}
        result[label]["over_limit"] = sum(f["total"] > limit for f in frame)
        result[label]["spike"] = max(f["worst"] for f in frame)
        result[label]["minimum"] = min(f["total"] for f in frame)
    result["selection_cost"] = result["tile256"]["select"] - result["all256"]["select"]
    result["projection_saved"] = (
        result["all256"]["project"] - result["tile256"]["project"]
    )
    return result


def audit():
    with (ROOT / "timing.csv").open() as f:
        rows = list(csv.DictReader(f, fieldnames=FIELDS))
    names = (FIX / "frames.txt").read_text().splitlines()
    assert len(names) == 91 and len(rows) == 91 * 32
    records = [
        audit_frame(name, [r for r in rows if r["name"] == name]) for name in names
    ]
    (ROOT / "frames.json").write_text(json.dumps(records, indent=2))
    real = [r for r in records if r["name"].startswith("captured/")]
    ranked = sorted(real, key=lambda r: r["tiles"])
    groups = dict(
        captured=real,
        sparse=ranked[:13],
        dense=ranked[13:],
        cold=[r for r in real if not r["warm"]],
        warm=[r for r in real if r["warm"]],
        controlled=[r for r in records if r["name"].startswith("synthetic/")],
        cut=[records[-1]],
    )
    assert [len(g) for g in groups.values()] == [26, 13, 13, 12, 14, 64, 1]
    limit = json.loads((ROOT.parent / "vanilla/measurements/budget.json").read_text())[
        "groups"
    ]["active"]["limit_95_ms"]
    summary = {k: summarize(g, limit) for k, g in groups.items()}
    (ROOT / "summary.json").write_text(json.dumps(summary, indent=2))
    for k, s in summary.items():
        print(
            k,
            s["tiles"],
            s["writes"],
            s["excess"],
            s["peak"],
            [round(s[label]["total"], 6) for label in LABELS],
            round(s["selection_cost"], 6),
            round(s["projection_saved"], 6),
        )
    if any(
        r[k] for r in records for k in ("errors", "counter_errors", "history_errors")
    ):
        raise SystemExit("Parity failure")


if __name__ == "__main__":
    if "bench" in sys.argv:
        bench()
    if "audit" in sys.argv:
        audit()
