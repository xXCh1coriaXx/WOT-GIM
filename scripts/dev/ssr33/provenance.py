import hashlib, json
from pathlib import Path
import run

base = json.loads((run.OLD / "ssr-parity.json").read_text())
hashes = {(r["dataset"], r["frame"], r["target"]): r["sha256"] for r in base}
rows = []
for ds in ("captured", "synthetic"):
    for j in run.jobs(ds):
        n = int(j[0])
        row = {"dataset": ds, "frame": n, "group": run.group(ds, n)}
        for key, path in zip(
            (
                "res",
                "hits",
                "depth",
                "reference",
                "environment",
                "per_view",
                "per_frame",
            ),
            j[1:8],
        ):
            p = Path(path)
            row[key] = {
                "path": str(p),
                "bytes": p.stat().st_size,
                "sha256": hashlib.file_digest(p.open("rb"), "sha256").hexdigest(),
            }
            if key in ("res", "hits"):
                assert row[key]["sha256"] == hashes[ds, n, key], (ds, n, key)
        stockbase = (
            run.V3 / "runs/stock" / str(run.group(ds, n))
            if ds == "captured"
            else run.V3 / "synthetic/runs/stock"
        )
        p = stockbase / f"{n}_res.bin"
        row["stock"] = {
            "path": str(p),
            "bytes": p.stat().st_size,
            "sha256": hashlib.file_digest(p.open("rb"), "sha256").hexdigest(),
        }
        rows.append(row)
assert len(rows) == 90
(run.ROOT / "fixture-provenance.json").write_text(json.dumps(rows, indent=2))
print("Verified all 180 v3.1 hashes against previous parity; recorded 90 fixture rows.")
