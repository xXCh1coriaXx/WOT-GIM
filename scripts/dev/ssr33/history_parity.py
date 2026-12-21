"""Exercise disabled hybrid after both history slots have filled."""

import subprocess
import numpy as np
from native_fixtures import ROOT, prepare, run

jobs = [j for j in run.jobs("captured") if 7631 <= int(j[0]) <= 7633]
paths = prepare("captured", jobs, False, True, True)
out = ROOT / "ring/disabled"
subprocess.run(
    [run.ROOT / "hybrid.exe", run.SOURCE / "native-hybrid.hlsl", out, *paths],
    check=True,
)
for path in paths:
    _, _, s, _, e = np.fromfile(path / "inputs.bin", np.float32).reshape(5, -1, 4)
    expected = s.copy()
    expected[:, :3] = s[:, :3] * s[:, 3:] + e[:, :3] * (1 - s[:, 3:])
    assert not np.fromfile(out / path.name / "hits.bin", np.float32).any()
    assert np.array_equal(
        expected,
        np.fromfile(out / path.name / "composite.bin", np.float32).reshape(-1, 4),
    )
    print("Exact", path.name)
