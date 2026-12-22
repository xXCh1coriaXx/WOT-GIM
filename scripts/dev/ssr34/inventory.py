import json
import os
from pathlib import Path
import subprocess
from chain import root, v3, out, src

audit = out / "audit"
app = root / "wot-unified-v1/tools/renderdoc/qrenderdoc.exe"


def replay(path, command, **options):
    dest = audit / f"{command}-{path.stem}.json"
    worker = audit / f"{command}.py"
    base = (v3 / "capture_worker.py").read_text(encoding="utf-8-sig").rstrip()
    assert base.endswith("main()")
    worker.write_text(
        base[:-6] + (src / "audit_worker.py").read_text() + "\nmain()\n",
        encoding="utf-8",
    )
    job = worker.with_suffix(".json")
    job.write_text(
        json.dumps(
            dict(command=command, capture=str(path), result=str(dest), **options)
        )
    )
    subprocess.run(
        [app, "--python", worker],
        cwd=app.parent,
        env=dict(os.environ, FRAME_JOB=str(job)),
        timeout=300,
        check=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    data = json.loads(dest.read_text())
    if "crash" in data:
        raise RuntimeError(data["crash"])
    return data


if __name__ == "__main__":
    for f in (audit / "files.txt").read_text().splitlines():
        p = Path(f)
        if not p.stem.startswith(("wot_20261210_210923_", "live-oaks-planar_")):
            continue
        print(p.name, replay(p, "identify")["shaders"], flush=True)
