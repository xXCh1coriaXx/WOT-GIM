"""Run from research/ssr34 with the archived ssr33 and ssr3 fixture trees."""

import csv
import json
from pathlib import Path
import shutil
import subprocess
import sys

import numpy as np

SRC = Path(__file__).resolve().parent
TREE = SRC.parents[2]
ROOT = TREE / "scratch/ssr34/phase2"
OLD = TREE.parent / "wot-ssr33/scratch/ssr33/diagnosis"
V3 = TREE.parent / "wot-unified-v1/scratch/ssr3"
FIELDS = "name warm rep variant prepare select project resolve retain total".split()


def prepare():
    names = []
    for ds, variant, count in (
        ("captured", "base", 26),
        ("synthetic", "front-ring", 64),
    ):
        dirs = sorted(
            (OLD / "repro-inputs" / variant / ds).iterdir(), key=lambda p: int(p.name)
        )
        assert len(dirs) == count
        for src in dirs:
            n = src.name
            name = f"{ds}/{n}"
            names.append(name)
            dst = ROOT / name
            dst.mkdir(exist_ok=True, parents=True)
            params = (src / "params.bin").read_bytes()[:416]
            (dst / "params.bin").write_bytes(params)
            shutil.copyfile(src / "inputs.bin", dst / "inputs.bin")
            if ds == "captured":
                original = V3 / "captures" / n
                manifest = (original / "manifest.txt").read_text().splitlines()
                normal = next(
                    s.split("=")[1].split()[0] for s in manifest if s.startswith("gb1=")
                )
                shutil.copyfile(original / normal, dst / "normal.bin")
                for key, file in (("depth", "full_depth"), ("hdr", "full_color")):
                    shutil.copyfile(
                        OLD / "full_source" / n / f"{file}.bin", dst / f"{key}.bin"
                    )
            else:
                obs = np.memmap(src / "snapshot.bin", np.uint32, "r").reshape(-1, 4)
                for k, key in enumerate(("depth", "normal", "hdr")):
                    obs[:, k].copy().tofile(dst / f"{key}.bin")
    # Repeat a warm frame as an explicit cut after an unrelated controlled frame.
    cut = ROOT / "cut/7632"
    cut.mkdir(exist_ok=True, parents=True)
    for key in ("inputs", "normal", "depth", "hdr", "params"):
        shutil.copyfile(ROOT / f"captured/7632/{key}.bin", cut / f"{key}.bin")
    params = bytearray((cut / "params.bin").read_bytes())
    params[332:336] = bytes(4)
    (cut / "params.bin").write_bytes(params)
    (ROOT / "frames.txt").write_text("\n".join(names + ["cut/7632"]) + "\n")


def bench():
    with (ROOT / "timing.csv").open("w") as log:
        print(",".join(FIELDS), file=log, flush=True)
        subprocess.run(
            [ROOT / "bench.exe", SRC, ROOT, ROOT / "frames.txt"],
            cwd=SRC.parent / "ssr33",
            stdout=log,
            check=True,
        )


def audit():
    with (ROOT / "timing.csv").open() as f:
        rows = list(csv.DictReader(f))
    results = []
    for name in (ROOT / "frames.txt").read_text().splitlines():
        ds, n = name.split("/")
        dst = ROOT / name
        frame = [r for r in rows if r["name"] == name]
        assert len(frame) == 12
        record = dict(name=name, warm=int(frame[0]["warm"]))
        for label, variant in (("seed", "0"), ("select", "1")):
            runs = [r for r in frame if r["variant"] == variant]
            assert sorted(int(r["rep"]) for r in runs) == list(range(6))
            for key in FIELDS[4:]:
                record[label + "_" + key] = float(
                    np.median([float(r[key]) for r in runs])
                )
            record[label + "_runs"] = [float(r["total"]) for r in runs]
        ref = OLD / "native_observations"
        expected = (
            ref
            / ("synthetic" if ds == "synthetic" else "captured")
            / (n + ("-front.bin" if ds == "synthetic" else "-base.bin"))
        )
        record["obs_errors"] = compare(dst / "snapshot.bin", expected)
        for key in ("hits.bin", "composite.bin"):
            record[key] = compare(dst / ("seed-" + key), dst / ("select-" + key))
            if ds == "captured":
                record["archive_" + key] = compare(
                    dst / ("seed-" + key), OLD / "patch/captured" / n / key
                )
        inputs = np.memmap(dst / "inputs.bin", np.float32, "r").reshape(5, -1, 4)
        hit, rgb = [
            np.memmap(dst / ("select-" + key + ".bin"), np.float32, "r").reshape(-1, 4)
            for key in ("hits", "composite")
        ]
        alpha = inputs[2, :, 3]
        protected = alpha >= 1
        record["protected"] = int(protected.sum())
        record["protected_errors"] = int(
            np.count_nonzero((rgb[:, :3] != inputs[2, :, :3]) & protected[:, None])
        )
        record["alpha_errors"] = int(np.count_nonzero(alpha != rgb[:, 3]))
        got = hit[:, 3] > 0
        record["fills"] = int(got.sum())
        record["partial"] = int(np.count_nonzero(got & (alpha > 0) & (alpha < 1)))
        record["invalid"] = int(
            np.count_nonzero(got & (protected | (inputs[3, :, 3] >= 0)))
        )
        results.append(record)
        if any(
            record.get(k, 0)
            for k in (
                "hits.bin",
                "composite.bin",
                "obs_errors",
                "archive_hits.bin",
                "archive_composite.bin",
                "invalid",
                "alpha_errors",
                "protected_errors",
            )
        ):
            print(record, flush=True)
    (ROOT / "audit.json").write_text(json.dumps(results, indent=2))
    budget = json.loads((ROOT.parent / "vanilla/measurements/budget.json").read_text())[
        "groups"
    ]["active"]
    stats = {}
    for group in ("captured", "cold", "warm", "synthetic", "cut"):
        subset = [
            r
            for r in results
            if r["name"].startswith(group + "/")
            or (
                r["name"].startswith("captured/")
                and group == ("warm" if r["warm"] else "cold")
            )
        ]
        summary = {"frames": len(subset)}
        for key in (
            "protected",
            "protected_errors",
            "alpha_errors",
            "invalid",
            "obs_errors",
            "hits.bin",
            "composite.bin",
            "archive_hits.bin",
            "archive_composite.bin",
            "fills",
            "partial",
        ):
            summary[key] = sum(r.get(key, 0) for r in subset)
        for label in ("seed", "select"):
            times = np.array([r[label + "_total"] for r in subset])
            repeats = np.array([r[label + "_runs"] for r in subset])
            summary[label] = dict(
                mean=float(times.mean()),
                median=float(np.median(times)),
                minimum=float(times.min()),
                fastest_mean=float(repeats.min(axis=1).mean()),
                slowest_mean=float(repeats.max(axis=1).mean()),
                over_target=int((times > budget["limit_95_ms"]).sum()),
                stages={
                    k: float(np.mean([r[label + "_" + k] for r in subset]))
                    for k in FIELDS[4:-1]
                },
            )
        stats[group] = summary
        print(group, summary)
    (ROOT / "summary.json").write_text(json.dumps(stats, indent=2))
    if any(
        v
        for s in stats.values()
        for k, v in s.items()
        if k.endswith(("_errors", ".bin")) or k == "invalid"
    ):
        raise SystemExit("Parity failure")


def compare(a, b):
    x, y = (np.memmap(path, np.uint32, "r") for path in (a, b))
    return int(np.count_nonzero(x != y))


if __name__ == "__main__":
    if "prepare" in sys.argv:
        prepare()
    if "bench" in sys.argv:
        bench()
    if "audit" in sys.argv:
        audit()
