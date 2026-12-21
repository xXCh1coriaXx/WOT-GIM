import json, numpy as np

import run

ROOT = run.ROOT / "diagnosis"
rows = {}
variants = {
    "fine": run.ROOT / "cache-fine-mode2/captured",
    "native": ROOT / "native/captured",
    "native-union-no-front": ROOT / "native-union-no-front/captured",
    "native-union": ROOT / "native-union/captured",
    "native-union-motion": ROOT / "native-union-motion/captured",
    "native-current": ROOT / "native-current/captured",
}
for j in run.jobs("captured"):
    f = run.load_frame("captured", j)
    n = f["n"]
    z = f["receiver"][..., 3]
    s = f["resolved"][..., 3]
    h = f["hit"]
    ref = run.load(j[4], (run.H * 2, run.W * 2, 4), np.float16)[1::2, 1::2, 3].astype(
        np.float32
    )
    req = (z < 0) & (s < 1) & (ref > -z) & (ref > 0)
    direct = (h[..., 3] > 0.01) & (h[..., 2] < 0) & (h[..., 2] > -0.9998)
    miss = req & ~direct
    partial = req & direct
    for name, folder in variants.items():
        p = folder / str(n) / "hits.bin"
        candidate = (
            run.load(p, run.SHAPE, np.float32)[..., 3]
            if p.exists()
            else np.zeros((run.H, run.W), np.float32)
        )
        correct = (candidate > 0) & (
            abs(candidate - ref) <= np.maximum(0.2, ref * 0.015)
        )
        d = rows.setdefault(
            name,
            dict(
                required_miss=0,
                correct_miss=0,
                required_partial=0,
                correct_partial=0,
                missing_alpha_zero=0,
                correct_alpha_zero=0,
            ),
        )
        d["required_miss"] += int(miss.sum())
        d["correct_miss"] += int((miss & correct).sum())
        d["required_partial"] += int(partial.sum())
        d["correct_partial"] += int((partial & correct).sum())
        d["missing_alpha_zero"] += int((req & (s <= 0)).sum())
        d["correct_alpha_zero"] += int((req & correct & (s <= 0)).sum())
(ROOT / "miss-breakdown.json").write_text(json.dumps(rows, indent=2))
print(rows)
