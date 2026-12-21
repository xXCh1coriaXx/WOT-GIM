"""Run disabled compute path against all frozen material-cache inputs."""

import json
import os
import subprocess
import numpy as np
import run

ROOT = run.ROOT


def main():
    rows = []
    for ds in ("captured", "synthetic"):
        groups = {}
        for job in run.jobs(ds):
            n = int(job[0])
            group = run.group(ds, n)
            folder = ROOT / "cache-material-inputs" / ds / str(n)
            target = ROOT / "disabled-inputs" / ds / str(n)
            target.mkdir(parents=True, exist_ok=True)
            data = target / "inputs.bin"
            if not data.exists():
                os.link(folder / "inputs.bin", data)
            cb = bytearray((folder / "params.bin").read_bytes())
            assert len(cb) == 352
            cb[324:328] = (3).to_bytes(4, "little")
            (target / "params.bin").write_bytes(cb)
            groups.setdefault(group, []).append(target)
        out = ROOT / "disabled-output" / ds
        for paths in groups.values():
            subprocess.run(
                [
                    ROOT / "cache-material.exe",
                    run.SOURCE / "cache-material.hlsl",
                    out,
                    *paths,
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            for path in paths:
                inputs = np.memmap(
                    path / "inputs.bin", np.float32, "r", shape=(5, run.H, run.W, 4)
                )
                r = inputs[2]
                e = inputs[4][..., :3]
                alpha = r[..., 3:4]
                baseline = r[..., :3] * alpha + e * (1 - alpha)
                output = run.load(
                    out / path.name / "composite.bin", run.SHAPE, np.float32
                )
                hits = run.load(out / path.name / "hits.bin", run.SHAPE, np.float32)
                assert np.array_equal(output[..., :3], baseline), (ds, path.name, "rgb")
                assert np.array_equal(output[..., 3], r[..., 3]), (
                    ds,
                    path.name,
                    "alpha",
                )
                assert not np.any(hits), (ds, path.name, "reflection")
                rows.append(
                    dict(
                        dataset=ds,
                        frame=int(path.name),
                        pixels=run.W * run.H,
                        exact=True,
                    )
                )
    assert len(rows) == 90
    (ROOT / "disabled-parity.json").write_text(json.dumps(rows, indent=2))
    print(
        "Disabled parity verified",
        len(rows),
        "frames,",
        sum(r["pixels"] for r in rows),
        "pixels",
    )


if __name__ == "__main__":
    main()
