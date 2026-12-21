"""Check source priority and non-target parity on the existing final output."""

import json
import numpy as np
import run

ROOT = run.ROOT


def main():
    rows = []
    for ds in ("captured", "synthetic"):
        for job in run.jobs(ds):
            n = int(job[0])
            p = ROOT / "cache-material-inputs" / ds / str(n)
            raw = np.memmap(
                p / "inputs.bin", np.float32, "r", shape=(5, run.H, run.W, 4)
            )
            _, h, s, r, e = raw
            output = ROOT / "cache-material-mode2" / ds / str(n)
            rgb = run.load(output / "composite.bin", run.SHAPE, np.float32)
            candidate = run.load(output / "hits.bin", run.SHAPE, np.float32)
            alpha = s[..., 3:4]
            base = s[..., :3] * alpha + e[..., :3] * (1 - alpha)
            eligible = (r[..., 3] < 0) | (
                (r[..., 3] > 0)
                & (h[..., 2] != 0)
                & (np.sum(r[..., :3] ** 2, axis=-1) > 0.5)
                & (e[..., 3] > 0.277)
            )
            protected = (alpha[..., 0] >= 1) | ~eligible
            assert np.array_equal(rgb[protected, :3], base[protected]), (ds, n, "rgb")
            assert np.array_equal(rgb[..., 3], s[..., 3]), (ds, n, "alpha")
            assert not np.any(candidate[protected]), (ds, n, "protected hits")
            cold = n == run.group(ds, n)
            if cold:
                assert not np.any(candidate), (ds, n, "cold reset")
            rows.append(
                dict(
                    dataset=ds,
                    frame=n,
                    cold=cold,
                    protected=int(protected.sum()),
                    direct=int(((h[..., 3] > 0.01) & (h[..., 2] != 0)).sum()),
                    alpha=int(alpha.size),
                )
            )
    (ROOT / "protection.json").write_text(json.dumps(rows, indent=2))
    print(
        "verified",
        len(rows),
        "frames",
        sum(x["protected"] for x in rows),
        "protected pixels",
        sum(x["direct"] for x in rows),
        "current direct samples and",
        sum(x["alpha"] for x in rows),
        "unchanged alpha values",
    )


if __name__ == "__main__":
    main()
