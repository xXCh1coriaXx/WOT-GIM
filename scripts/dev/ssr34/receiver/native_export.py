"""Export the stock reflection chain of the active vanilla captures. Reads archived RDC files only."""

import json
import os
from pathlib import Path
import subprocess
import sys

SRC = Path(__file__).resolve().parent
TREE = SRC.parents[3]
VANILLA = TREE / "scratch/ssr34/vanilla"
ROOT = TREE / os.environ.get("SSR34_OUT", "scratch/ssr34/receiver")
V3 = TREE.parent / "wot-unified-v1/scratch/ssr3"
APP = TREE.parent / "wot-unified-v1/tools/renderdoc/qrenderdoc.exe"
SHARED = ("lighting", "water")
WATER = "water"  # folder of the water surface draws, replayed apart from the chain


def frames():
    rows = json.loads((VANILLA / "measurements/budget.json").read_text())["rows"]
    ids = {
        r["frame"]: r["ids"]
        for r in json.loads((VANILLA / "measurements/summary.json").read_text())
    }
    return [(r, ids[r["frame"]]) for r in rows if r["phase"] == "active"]


def export(row, ids, group="native"):
    session, file = row["frame"].split("/")
    capture = VANILLA / ("" if session == "vanilla" else session) / "frames" / file
    name = Path(file).stem.split("frame")[-1]
    dest = ROOT / group / name
    dest.mkdir(parents=True, exist_ok=True)
    if (dest / "chain.json").exists():
        return name
    base = (V3 / "capture_worker.py").read_text(encoding="utf-8-sig").rstrip()
    assert base.endswith("main()")
    worker = ROOT / "worker.py"
    worker.write_text(
        base[:-6] + (SRC / "export_worker.py").read_text() + "\nmain()\n",
        encoding="utf-8",
    )
    job = dest / "job.json"
    raw = dest / "raw.json"
    job.write_text(
        json.dumps(
            dict(
                command="chain",
                capture=str(capture),
                result=str(raw),
                out_dir=str(dest),
                ids={
                    k: v
                    for k, v in ids.items()
                    if (k == WATER if group == WATER else k not in SHARED)
                },
            )
        )
    )
    subprocess.run(
        [APP, "--python", worker],
        cwd=APP.parent,
        env=dict(os.environ, FRAME_JOB=str(job)),
        timeout=300,
        check=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    data = json.loads(raw.read_text())
    if "crash" in data:
        raise SystemExit(data["crash"])
    data.update(
        frame=row["frame"],
        native_ms=row["total_ms"],
        components=row["components_ms"],
        water=row["water"],
    )
    raw.replace(dest / "chain.json")
    (dest / "chain.json").write_text(json.dumps(data))
    print(
        name,
        len(data["steps"]),
        "steps",
        data["files"],
        "files",
        round(data["bytes"] / 2**20),
        "MiB",
        flush=True,
    )
    return name


if __name__ == "__main__":
    group = WATER if "--water" in sys.argv else "native"
    only = [a for a in sys.argv[1:] if a != "--water"]
    for row, ids in frames():
        if group == WATER and WATER not in ids:
            continue
        if not only or Path(row["frame"]).stem.split("frame")[-1] in only:
            export(row, ids, group)
