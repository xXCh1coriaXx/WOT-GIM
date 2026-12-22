"""Check both history contracts against the frozen Phase 5 output hashes."""

import csv
import json
import sys
import subprocess
from phase2 import ROOT as FIX, SRC
import numpy as np
from phase5 import ROOT as PREV, NAMES, sha
from phase4 import ROOT as P4

ROOT = PREV.parent / "redesign"
STAGES = ["classify", "validate", "project", "finish", "history", "total"]


def audit(label):
    hashes = json.loads((PREV / "quality.json").read_text())
    reference = json.loads((PREV / "frames.json").read_text())
    names = (P4 / "frames.txt").read_text().splitlines()
    assert names[:90] == NAMES and len(names) == 95
    with (ROOT / f"{label}.csv").open() as f:
        samples = list(csv.DictReader(f, fieldnames=["frame", "mode", "rep", *STAGES]))
    assert len(samples) == len(names) * 24
    records = []
    for i, name in enumerate(names):
        path = ROOT / label / name
        for v in range(2):
            rows = [r for r in samples[i * 24 : i * 24 + 24] if int(r["mode"]) == v]
            assert [int(r["rep"]) for r in rows] == list(range(12))
            assert all(r["frame"] == name for r in rows)
            data = np.array([[float(r[k]) for k in STAGES] for r in rows])
            assert (
                np.isfinite(data).all()
                and (data[:, -1] > 0).all()
                and np.allclose(data[:, :-1].sum(1), data[:, -1])
            )
            args = np.fromfile(path / f"{v}-args.bin", "I").tolist()
            if label.startswith("planes") or (
                label.startswith("mixed")
                and (reference[name]["warm"] if name in NAMES else name != "cut/7632")
            ):
                assert args == [0, 0, 0, 0]
            else:
                assert args[0] <= 57600 and args[3] <= 3686400 and args[2] == 1
            errors = {}
            for key in ("hits", "composite"):
                file = path / f"{v}-{key}.bin"
                if sha(file) != hashes[name][key]:
                    baseline = P4 / name / f"0-{key}.bin"
                    a, b = [
                        np.memmap(p, "I", "r").reshape(-1, 4) for p in (file, baseline)
                    ]
                    errors[key] = int(np.any(a != b, axis=1).sum())
            if errors:
                print(name, v, errors, flush=True)
            records.append(
                dict(
                    name=name,
                    mode=v,
                    args=args,
                    errors=errors,
                    low=float(data[:, -1].min()),
                    peak=float(data[:, -1].max()),
                    **dict(zip(STAGES, np.median(data, axis=0).tolist())),
                )
            )
    (ROOT / f"{label}-frames.json").write_text(json.dumps(records, indent=2))
    summary = {}
    for v in range(2):
        for group in ("captured", "start", "warm", "synthetic"):
            subset = [
                r
                for r in records
                if r["mode"] == v
                and (
                    r["name"].startswith(group + "/")
                    or (
                        r["name"].startswith("captured/")
                        and group
                        == ("warm" if reference[r["name"]]["warm"] else "start")
                    )
                )
            ]
            summary[f"{v}-{group}"] = dict(
                frames=len(subset),
                over=sum(r["total"] > 0.22905978 for r in subset),
                improved=sum(
                    r["total"] < reference[r["name"]]["candidate"]["total"]
                    for r in subset
                ),
                peak=max(r["peak"] for r in subset),
                **{k: float(np.mean([r[k] for r in subset])) for k in STAGES + ["low"]},
            )
    (ROOT / f"{label}-summary.json").write_text(json.dumps(summary, indent=2))
    if any(r["errors"] for r in records):
        raise SystemExit("Parity failed")


def run(label):
    shader = "mixed" if label in ("mixed2", "mixed3") else label
    if shader not in ("direct", "planes", "tiles", "mixed"):
        raise ValueError(label)
    with (ROOT / f"{label}.csv").open("w") as log:
        subprocess.run(
            [
                ROOT / "mixed.exe",
                SRC / f"{shader}.hlsl",
                FIX,
                P4 / "frames.txt",
                ROOT / label,
            ],
            cwd=SRC.parent / "ssr33",
            stdout=log,
            check=True,
        )
    audit(label)


def combine():
    groups = {}
    reference = json.loads((PREV / "frames.json").read_text())
    blocks = [
        json.loads((ROOT / f"{label}-frames.json").read_text())
        for label in ("mixed", "mixed2", "mixed3")
    ]
    assert all(len(b) == 190 and not any(r["errors"] for r in b) for b in blocks)
    for mode in range(2):
        for group in ("captured", "start", "warm", "synthetic"):
            subset = []
            for triple in zip(*blocks):
                r = triple[0]
                name = r["name"]
                assert all(t["name"] == name and t["mode"] == r["mode"] for t in triple)
                if name not in NAMES or r["mode"] != mode:
                    continue
                if name.startswith(group + "/") or (
                    name.startswith("captured/")
                    and group == ("warm" if reference[name]["warm"] else "start")
                ):
                    subset.append(triple)
            values = np.array([[r["total"] for r in triple] for triple in subset])
            totals = np.median(values, axis=1)
            groups[f"{mode}-{group}"] = dict(
                frames=len(subset),
                blocks=values.mean(0).tolist(),
                mean=float(totals.mean()),
                minimum=float(totals.min()),
                over=int((totals > 0.22905978).sum()),
                peak=max(t["peak"] for triple in subset for t in triple),
                faster=sum(
                    int(cost < reference[triple[0]["name"]]["candidate"]["total"])
                    for triple, cost in zip(subset, totals)
                ),
                stages={
                    k: float(
                        np.mean(
                            [np.median([t[k] for t in triple]) for triple in subset]
                        )
                    )
                    for k in STAGES[:-1]
                },
            )
    (ROOT / "combined.json").write_text(json.dumps(groups, indent=2))
    print(json.dumps(groups, indent=2))


if __name__ == "__main__":
    if sys.argv[1] == "combine":
        combine()
    elif sys.argv[1] == "run":
        for name in sys.argv[2:]:
            run(name)
    else:
        audit(sys.argv[1])
