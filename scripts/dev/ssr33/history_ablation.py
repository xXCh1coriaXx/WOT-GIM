"""Replay warm bursts with second-slot lookup disabled, retaining identical copies."""

import json
import os
import subprocess
from native_fixtures import ROOT, run


def main():
    rows = []
    for group in (7631, 14182):
        paths = []
        jobs = [
            j for j in run.jobs("captured") if run.group("captured", int(j[0])) == group
        ]
        out = ROOT / "ring/one-slot"
        for job in jobs:
            src = ROOT / "repro-inputs/base-ring/captured" / job[0]
            dest = out / "inputs" / job[0]
            dest.mkdir(parents=True, exist_ok=True)
            for name in ("inputs.bin", "snapshot.bin", "new-native.bin"):
                if not (dest / name).exists():
                    os.link(src / name, dest / name)
            params = (src / "params.bin").read_bytes()
            assert len(params) == 592
            (dest / "params.bin").write_bytes(params[:-16] + bytes(16))
            paths.append(dest)
        result = subprocess.run(
            [run.ROOT / "hybrid.exe", run.SOURCE / "native-hybrid.hlsl", out, *paths],
            stdout=subprocess.PIPE,
            text=True,
            check=True,
        )
        for job, line in zip(jobs, result.stdout.splitlines(), strict=True):
            path = out / job[0]
            row = run.evaluate("captured", run.load_frame("captured", job), path)
            row.update(json.loads(line))
            rows.append(row)
    (out / "metrics.json").write_text(json.dumps(rows, indent=2))


if __name__ == "__main__":
    main()
