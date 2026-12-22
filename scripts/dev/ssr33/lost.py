"""Run an isolated, causal disappearing-surface cache on frozen groups."""

import argparse
import json
import os
import subprocess
import numpy as np
from native_fixtures import ROOT, prepare, run


def execute(ds, label, weight, disabled=False, temporal=False, retention=0):
    if not label.isidentifier() or label in ("base", "front"):
        raise ValueError("use a simple experiment name")
    groups = {}
    for job in run.jobs(ds):
        if disabled and ds == "captured" and not 7631 <= int(job[0]) <= 7633:
            continue
        groups.setdefault(run.group(ds, int(job[0])), []).append(job)
    output = ROOT / label / ds
    output.mkdir(parents=True, exist_ok=True)
    rows = []
    for group, jobs in groups.items():
        paths = []
        views = bytearray(32 * 160)
        for src in prepare(ds, jobs, ds == "synthetic", disabled, True):
            dest = ROOT / "repro-inputs" / label / ds / src.name
            dest.mkdir(parents=True, exist_ok=True)
            for name in ("inputs.bin", "snapshot.bin", "new-native.bin"):
                if not (dest / name).exists():
                    os.link(src / name, dest / name)
            params = bytearray((src / "params.bin").read_bytes())
            assert int.from_bytes(params[320:324], "little") == len(paths) + 1
            params[580:584] = weight.to_bytes(4, "little")
            params[584:588] = int(temporal).to_bytes(4, "little")
            params[588:592] = retention.to_bytes(4, "little")
            (dest / "params.bin").write_bytes(params + views)
            offset = ((len(paths) + 1) % 32) * 160
            views[offset : offset + 160] = params[:160]
            paths.append(dest)
        result = subprocess.run(
            [run.ROOT / "lost.exe", run.SOURCE / "native-hidden.hlsl", output, *paths],
            stdout=subprocess.PIPE,
            text=True,
            check=True,
        )
        for job, path, line in zip(
            jobs, paths, result.stdout.splitlines(), strict=True
        ):
            if disabled:
                raw = np.fromfile(path / "inputs.bin", np.float32).reshape(5, -1, 4)
                _, _, s, _, e = raw
                expected = s.copy()
                expected[:, :3] = s[:, :3] * s[:, 3:] + e[:, :3] * (1 - s[:, 3:])
                assert not np.fromfile(output / job[0] / "hits.bin", np.float32).any()
                actual = np.fromfile(
                    output / job[0] / "composite.bin", np.float32
                ).reshape(-1, 4)
                assert np.array_equal(expected, actual)
            row = run.evaluate(ds, run.load_frame(ds, job), output / job[0])
            row.update(json.loads(line))
            row["frame"] = int(row["frame"])
            rows.append(row)
        print(group, len(rows), flush=True)
        (output / "metrics.json").write_text(json.dumps(rows, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("dataset", choices=["captured", "synthetic"])
    parser.add_argument("--label", default="lost")
    parser.add_argument("--weight", type=int, default=100, choices=range(101))
    parser.add_argument("--disabled", action="store_true")
    parser.add_argument("--temporal", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--extended", action="store_true")
    mode.add_argument("--neighbors", action="store_true")
    args = parser.parse_args()
    execute(
        args.dataset,
        args.label,
        args.weight,
        args.disabled,
        args.temporal,
        2 if args.neighbors else int(args.extended),
    )
