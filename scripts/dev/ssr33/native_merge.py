import json, subprocess
import numpy as np

import run

ROOT = run.ROOT / "diagnosis"


def main():
    ds = "synthetic"
    paths = []
    jobs = run.jobs(ds)
    for job in jobs:
        n = int(job[0])
        f = run.load_frame(ds, job)
        p = ROOT / "merge-inputs" / str(n)
        p.mkdir(parents=True, exist_ok=True)
        a = run.load(
            ROOT / "native-union" / ds / str(n) / "hits.bin", run.SHAPE, np.float32
        )
        b = run.load(
            run.ROOT / "cache-material-mode2" / ds / str(n) / "hits.bin",
            run.SHAPE,
            np.float32,
        )
        with (p / "inputs.bin").open("wb") as file:
            for arr in (a, b, f["resolved"], f["receiver"], f["environment"]):
                arr.tofile(file)
        (p / "params.bin").write_bytes(
            (
                run.ROOT / "cache-material-inputs" / ds / str(n) / "params.bin"
            ).read_bytes()
        )
        paths.append(p)
    out = ROOT / "native-history-merge" / ds
    out.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            run.ROOT / "cache-material.exe",
            run.SOURCE / "native-merge.hlsl",
            out,
            *paths,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    timings = {int(r["frame"]): r for r in map(json.loads, proc.stdout.splitlines())}
    rows = []
    for job in jobs:
        f = run.load_frame(ds, job)
        r = run.evaluate(ds, f, out / job[0])
        r.update(timings[f["n"]])
        r["frame"] = f["n"]
        rows.append(r)
        print(r, flush=True)
    (out / "metrics.json").write_text(json.dumps(rows, indent=2))


if __name__ == "__main__":
    main()
