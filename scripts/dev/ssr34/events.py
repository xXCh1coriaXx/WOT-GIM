import json
import os
from pathlib import Path
import subprocess
import sys
from chain import verify

verify()

src = Path(__file__).resolve().parent
repo = src.parents[2]
root = repo.parent
v3 = root / "wot-unified-v1/scratch/ssr3"
out = repo / "scratch/ssr34"
out.mkdir(parents=True, exist_ok=True)
controls = root / "ssr-neon-high/controls"
worker = out / "worker.py"
base = (v3 / "capture_worker.py").read_text(encoding="utf-8-sig").rstrip()
assert base.endswith("main()")
worker.write_text(
    base[:-6] + (src / "profile_worker.py").read_text() + "\nmain()\n", encoding="utf-8"
)
app = root / "wot-unified-v1/tools/renderdoc/qrenderdoc.exe"
for row in json.loads((v3 / "inventory.json").read_text()):
    n = row["frame"]
    if sys.argv[1:] and str(n) not in sys.argv[1:]:
        continue
    dest = out / f"events-{n}.json"
    if (
        os.environ.get("SSR34_RESUME") == "1"
        and dest.exists()
        and "samples" in json.loads(dest.read_text())
    ):
        continue
    assert Path(row["capture"]).stat().st_size == row["bytes"]
    found = json.loads((v3 / f"captures/{n}/analysis.json").read_text())["found"]
    pair = [
        (found[k], str(controls / f"ssr10_s{s}_stock.dxbc"))
        for k, s in (("trace", 8), ("resolve", 2))
    ]
    job = out / f"job-{n}.json"
    job.write_text(
        json.dumps(
            dict(command="profile", capture=row["capture"], result=str(dest), pair=pair)
        )
    )
    subprocess.run(
        [app, "--python", worker],
        cwd=app.parent,
        env=dict(os.environ, FRAME_JOB=str(job)),
        timeout=240,
        check=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    data = json.loads(dest.read_text())
    if "crash" in data:
        raise RuntimeError(data["crash"])
    print(n, len(data["samples"][0]), flush=True)
