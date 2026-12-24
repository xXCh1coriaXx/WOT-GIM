"""Single-candidate Phase 5 offline screening. No client or capture operations."""

import csv
import hashlib
import json
import subprocess
import sys
import time

import numpy as np
from phase2 import FIELDS, ROOT as FIX, SRC
from phase4 import ROOT as PREV, EXTRA, PLANAR, image

ROOT = FIX.parent / "phase5"
NAMES = (FIX / "frames.txt").read_text().splitlines()[:-1]
ORDER = ["candidate", "seed", "seed", "candidate", "candidate", "seed"]


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def run():
    assert len(NAMES) == 90 and len(set(NAMES)) == 90
    hardware = subprocess.check_output(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            "Get-CimInstance Win32_VideoController | Select-Object Name,DriverVersion | ConvertTo-Json",
        ],
        text=True,
    )
    sources = [
        SRC / "phase2.cpp",
        SRC / "fixture_gpu.h",
        SRC / "observations.hlsl",
        SRC / "demand.hlsli",
        SRC / "motion.hlsli",
        SRC.parent / "bench_adapter.h",
    ]
    sources += [
        SRC.parent / "ssr33" / name
        for name in (
            "native-patch.hlsl",
            "native-projection.hlsl",
            "gpu_base.h",
            "cache-material.cpp",
        )
    ]
    paths = [
        ROOT / "bench.exe",
        FIX.parent / "vanilla/measurements/budget.json",
        *sources,
    ]
    hashes = {str(p): sha(p) for p in paths}
    meta = dict(
        hardware=json.loads(hardware), order=ORDER, files=hashes, passes=[], shaders={}
    )
    for i, kind in enumerate(ORDER):
        dest = ROOT / str(i)
        dest.mkdir(exist_ok=True, parents=True)
        frames = NAMES + (["cut/7632", *EXTRA] if kind == "candidate" else [])
        listing = dest / "order.txt"
        listing.write_text("\n".join(frames) + "\n")
        start = time.perf_counter()
        with (dest / "samples.csv").open("w") as log:
            subprocess.run(
                [ROOT / "bench.exe", SRC, FIX, listing, dest, PREV, kind],
                cwd=SRC.parent / "ssr33",
                stdout=log,
                check=True,
            )
        shaders = {p.name: sha(p) for p in (dest / "dxbc").glob("*.bin")}
        assert shaders and shaders == meta["shaders"].setdefault(kind, shaders)
        assert hashes == {str(p): sha(p) for p in paths}
        meta["passes"].append(
            dict(
                index=i,
                kind=kind,
                frames=frames,
                wall_seconds=time.perf_counter() - start,
            )
        )
        (ROOT / "build.json").write_text(json.dumps(meta, indent=2))
        print(i, kind, flush=True)


def timing():
    meta = json.loads((ROOT / "build.json").read_text())
    assert len(meta["passes"]) == 6 and meta["order"] == ORDER
    stock = json.loads((ROOT / "chain.json").read_text())
    assert len(stock) == 270
    budget = json.loads((FIX.parent / "vanilla/measurements/budget.json").read_text())[
        "groups"
    ]["active"]
    stats = {}
    for i, kind in enumerate(ORDER):
        dest = ROOT / str(i)
        assert meta["shaders"][kind] == {
            p.name: sha(p) for p in (dest / "dxbc").glob("*.bin")
        }
        with (dest / "samples.csv").open() as f:
            rows = list(csv.DictReader(f, fieldnames=FIELDS + ["cpu"]))
        frames = meta["passes"][i]["frames"]
        assert frames == NAMES + (["cut/7632", *EXTRA] if kind == "candidate" else [])
        assert len(rows) == len(frames) * 8
        for j, name in enumerate(frames):
            block = rows[j * 8 : j * 8 + 8]
            assert all(
                x["name"] == name and int(x["rep"]) == k and x["variant"] == "0"
                for k, x in enumerate(block)
            )
            data = np.array(
                [[float(x[k]) for k in FIELDS[4:] + ["cpu"]] for x in block]
            )
            assert np.isfinite(data).all() and (data[:, 5] > 0).all()
            assert np.allclose(data[:, :5].sum(1), data[:, 5])
            warm = int(block[0]["warm"])
            if name in NAMES:
                params = np.fromfile(FIX / name / "params.bin", "I")
                assert warm == params[83]
                if warm:
                    pred = frames[j - 1]
                    assert int(pred.split("/")[1]) + 1 == int(name.split("/")[1])
                    assert np.array_equal(
                        params[40:80], np.fromfile(FIX / pred / "params.bin", "I")[:40]
                    )
            entry = stats.setdefault(
                name, dict(warm=warm, prior=frames[j - 1] if warm else None)
            )
            entry.setdefault(kind, []).append(data.tolist())
    for name in NAMES:
        entry = stats[name]
        for kind in ("candidate", "seed"):
            data = np.array(entry.pop(kind))
            assert data.shape == (3, 8, 7)
            centers = np.median(data, axis=1)
            totals = data[:, :, 5]
            peak = np.unravel_index(totals.argmax(), totals.shape)
            growth = data[peak][:5] - np.median(data[:, :, :5], axis=(0, 1))
            entry[kind] = dict(
                zip(FIELDS[4:] + ["cpu"], np.median(centers, axis=0).tolist())
            )
            entry[kind].update(
                blocks=centers[:, 5].tolist(),
                low=float(totals.min()),
                peak=float(totals.max()),
                peak_block=int(peak[0]),
                peak_stage=FIELDS[4 + int(growth.argmax())],
                peak_excess=float(growth.max()),
                critical=FIELDS[4 + int(np.argmax(np.median(centers, axis=0)[:5]))],
            )
        ds, n = name.split("/")
        samples = [
            np.median(np.sum(np.array(r["samples"])[:, 1:], axis=1))
            for r in stock
            if r["dataset"] == ("actual" if ds == "captured" else "controlled")
            and r["frame"] == int(n)
        ]
        assert len(samples) == 3
        entry["stock_trace_resolve_copy"] = float(np.median(samples))
        entry["above_target_all_blocks"] = bool(
            min(entry["candidate"]["blocks"]) > budget["limit_95_ms"]
        )
    summary = {}
    for group in ("captured", "synthetic", "start", "warm"):
        subset = [
            stats[n]
            for n in NAMES
            if n.startswith(group + "/")
            or (
                n.startswith("captured/")
                and group == ("warm" if stats[n]["warm"] else "start")
            )
        ]
        scored = [r["candidate"] for r in subset]
        summary[group] = dict(
            frames=len(subset),
            seed=float(np.mean([r["seed"]["total"] for r in subset])),
            stock_partial=float(
                np.mean([r["stock_trace_resolve_copy"] for r in subset])
            ),
            blocks=np.mean([r["blocks"] for r in scored], axis=0).tolist(),
            minimum=min(r["total"] for r in scored),
            peak=max(r["peak"] for r in scored),
            over=sum(r["above_target_all_blocks"] for r in subset),
            faster_seed=sum(
                r["candidate"]["total"] < r["seed"]["total"] for r in subset
            ),
            **{
                k: float(np.mean([r[k] for r in scored]))
                for k in FIELDS[4:] + ["cpu", "low"]
            },
        )
    (ROOT / "frames.json").write_text(json.dumps(stats, indent=2))
    (ROOT / "summary.json").write_text(json.dumps(summary, indent=2))
    print(summary)


def quality():
    results = {}
    for name in NAMES + ["cut/7632", *EXTRA]:
        ref = {
            "reset/7632": "cut/7632",
            "zoom/7632": "cut/7632",
            "recover/7633": "captured/7633",
            "return/7633": "captured/7633",
        }.get(name, name)
        base = FIX / ref
        row = {}
        for key in ("hits", "composite"):
            path = base / f"seed-{key}.bin"
            assert path.stat().st_size == 1280 * 720 * 16
            digest = sha(path)
            assert sha(PREV / name / f"0-{key}.bin") == digest, (name, key, "phase4")
            for i, kind in enumerate(ORDER):
                if kind == "seed" and name not in NAMES:
                    continue
                assert sha(ROOT / str(i) / name / f"{key}.bin") == digest, (
                    name,
                    key,
                    i,
                )
            row[key] = digest
        if name in NAMES:
            ds, n = name.split("/")
            hit = image(ROOT / "0" / name / "hits.bin")[:, :, 3]
            rgb = image(ROOT / "0" / name / "composite.bin")
            inputs = np.memmap(base / "inputs.bin", "f", "r", shape=(5, 720, 1280, 4))
            alpha = inputs[2, :, :, 3]
            water = inputs[3, :, :, 3]
            assert np.array_equal(rgb[:, :, 3], alpha)
            protected = alpha >= 1
            assert np.array_equal(rgb[protected, :3], inputs[2, :, :, :3][protected])
            assert not ((hit > 0) & ((water >= 0) | protected)).any()
            depth = np.memmap(
                PLANAR / ds / f"{n}_full.bin", np.float16, "r", shape=(1440, 2560, 4)
            )[1::2, 1::2, 3].astype(float)
            demand = (water < 0) & ~protected
            req = demand & (depth > -water)
            correct = (
                req & (hit > 0) & (abs(hit - depth) <= np.maximum(0.2, depth * 0.015))
            )
            row.update(
                protected=int(protected.sum()),
                non_water=int((water >= 0).sum()),
                required=int(req.sum()),
                correct=int(correct.sum()),
                missing=int((req & (hit <= 0)).sum()),
                wrong_depth=int((req & (hit > 0) & ~correct).sum()),
                empty=int((~req & (hit > 0)).sum()),
            )
        results[name] = row
        print(name, flush=True)
    (ROOT / "quality.json").write_text(json.dumps(results, indent=2))


def recheck():
    # Move the first isolated spike to the end and preserve both entire bursts.
    names = NAMES[25:26] + NAMES[4:20] + NAMES[20:25] + NAMES[:4][::-1]
    assert len(set(names)) == 26 and all(n.startswith("captured/") for n in names)
    listing = ROOT / "recheck.txt"
    listing.write_text("\n".join(names) + "\n")
    meta = json.loads((ROOT / "build.json").read_text())
    assert meta["files"][str(ROOT / "bench.exe")] == sha(ROOT / "bench.exe")
    repeats = {n: {"seed": [], "candidate": []} for n in names}
    for i, kind in enumerate(("seed", "candidate", "candidate", "seed")):
        dest = ROOT / f"repeat-{i}"
        dest.mkdir(exist_ok=True, parents=True)
        with (dest / "samples.csv").open("w") as log:
            subprocess.run(
                [ROOT / "bench.exe", SRC, FIX, listing, dest, PREV, kind],
                cwd=SRC.parent / "ssr33",
                stdout=log,
                check=True,
            )
        assert meta["shaders"][kind] == {
            p.name: sha(p) for p in (dest / "dxbc").glob("*.bin")
        }
        with (dest / "samples.csv").open() as f:
            rows = list(csv.DictReader(f, fieldnames=FIELDS + ["cpu"]))
        assert len(rows) == len(names) * 8
        for n in names:
            times = [float(r["total"]) for r in rows if r["name"] == n]
            assert len(times) == 8
            repeats[n][kind].append(
                dict(median=float(np.median(times)), peak=max(times))
            )
    for i in range(4):
        for n in names:
            for key in ("hits", "composite"):
                assert sha(ROOT / f"repeat-{i}" / n / f"{key}.bin") == sha(
                    FIX / n / f"seed-{key}.bin"
                )
    (ROOT / "recheck.json").write_text(json.dumps(repeats, indent=2))


def stock():
    import chain

    chain.verify()
    chain.out = ROOT
    chain.run()


if __name__ == "__main__":
    for job in ("run", "stock", "timing", "quality", "recheck"):
        if job in sys.argv:
            globals()[job]()
