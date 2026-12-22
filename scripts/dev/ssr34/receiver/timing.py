"""Summarise bench.cpp timing lines: median per frame per pass, median over passes, mean over frames."""

import json
import statistics as st
import sys
from collections import defaultdict
from native_export import ROOT, frames
from pathlib import Path


def load(files):
    data = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for i, f in enumerate(files):
        for line in Path(f).read_text().splitlines():
            w = line.split()
            if w[0] == "check":
                continue
            row = data[w[1]][w[0]][i]
            stages = defaultdict(float)
            for x in w[5:]:
                k, v = x.split("=")
                stages[k] += float(v)
            row.append((float(w[3]), dict(stages), float(w[4])))
    return data


def summarise(files):
    data = load(files)
    water = {Path(r["frame"]).stem.split("frame")[-1]: r["water"] for r, _ in frames()}
    out = {}
    for mode, by in data.items():
        med = {
            n: st.median(st.median(r[0] for r in p) for p in passes.values())
            for n, passes in by.items()
        }
        blocks = [
            st.mean(st.median(r[0] for r in by[n][i]) for n in by)
            for i in range(len(files))
        ]
        stage = defaultdict(list)
        for n, passes in by.items():
            for k in next(iter(passes.values()))[0][1]:
                stage[k].append(
                    st.median(r[1][k] for p in passes.values() for r in p) * 1000
                )
        out[mode] = dict(
            mean=st.mean(med.values()),
            water=st.mean([v for n, v in med.items() if water[n]] or [0]),
            dry=st.mean([v for n, v in med.items() if not water[n]] or [0]),
            blocks=blocks,
            peak=max(r[0] for p in by.values() for q in p.values() for r in q),
            cpu=st.median(r[2] for p in by.values() for q in p.values() for r in q),
            frames=med,
            stages={k: round(sum(v) / len(by), 2) for k, v in stage.items()},
        )
    return out


if __name__ == "__main__":
    out = summarise(sys.argv[1:])
    base = out.get("native")
    for m, r in out.items():
        print(
            f"{m:14s} mean {r['mean']:.5f} water {r['water']:.5f} dry {r['dry']:.5f} blocks {[round(b, 5) for b in r['blocks']]} peak {r['peak']:.3f} cpu {r['cpu']:.3f}"
        )
        if base and m != "native":
            ratio = {n: r["frames"][n] / base["frames"][n] for n in base["frames"]}
            print(
                f"   ratio {r['mean'] / base['mean']:.4f} worst frame {max(ratio, key=ratio.get)} {max(ratio.values()):.4f} slower {sum(v > 1 for v in ratio.values())}"
            )
        print("   ", r["stages"])
    (ROOT / "timing.json").write_text(json.dumps(out, indent=1))
