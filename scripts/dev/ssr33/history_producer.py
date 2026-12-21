"""Validate the two captured bursts against the actual next-frame HDR input."""

import json
import numpy as np
from native_fixtures import ROOT, OBS, OBSERVATION, run, H, W

rows = []
for job in run.jobs("captured"):
    n = int(job[0])
    path = ROOT / "repro-inputs/base-ring/captured" / str(n)
    obs = np.memmap(path / "new-native.bin", OBSERVATION, "r")
    assert not obs["hdr"].any()
    meta = json.loads((ROOT / "full_source" / str(n) / "meta.json").read_text())
    assert meta["full_depth"][2:] == [2 * W, 2 * H, "R32_FLOAT"]
    assert meta["full_color"][2:] == [2 * W, 2 * H, "R11G11B10_FLOAT"]
    if n == run.group("captured", n):
        continue
    params = (path / "params.bin").read_bytes()
    assert (
        params[160:320] == (path.parent / str(n - 1) / "params.bin").read_bytes()[:160]
    )
    if n - run.group("captured", n) >= 2:
        assert (
            params[416:576]
            == (path.parent / str(n - 2) / "params.bin").read_bytes()[:160]
        )
    full = np.memmap(
        OBS / "captured" / f"{n - 1}-base.bin", OBSERVATION, "r", shape=(H * 2, W * 2)
    )
    down = run.ssrio._r11g11b10(full["hdr"]).reshape(H, 2, W, 2, 3).mean((1, 3))
    src = run.load_frame("captured", job)["source"][..., :3]
    err = abs(src - down)
    rows.append(
        dict(
            frame=n,
            mae=float(err.mean()),
            median=float(np.median(err)),
            ratio=float(src.mean() / down.mean()),
        )
    )
(ROOT / "ring/producer.json").write_text(json.dumps(rows, indent=2))
for k in ("mae", "median", "ratio"):
    print(k, min(r[k] for r in rows), max(r[k] for r in rows))
