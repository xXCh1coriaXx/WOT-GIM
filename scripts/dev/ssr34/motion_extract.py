"""Read the opaque velocity plane at trace time from archived RDC files."""

import json
import os
import subprocess

from phase2 import ROOT as FIX, V3, TREE

ROOT = FIX.parent / "phase4"
APP = TREE.parent / "wot-unified-v1/tools/renderdoc/qrenderdoc.exe"


def extract():
    for name in (FIX / "frames.txt").read_text().splitlines():
        if not name.startswith("captured/"):
            continue
        n = name.split("/")[1]
        folder = V3 / "captures" / n
        draws = json.loads((folder / "passes.json").read_text())["draws"]
        trace = json.loads((folder / "fixture_meta.json").read_text())["events"][
            "trace"
        ]["event"]
        links = [
            (a["event"], b[2])
            for a in draws
            for b in a["bindings"]
            if b[1] == "velocity" and a["viewport"] == [2560, 1440]
        ]
        tids = {tid for event, tid in links if event > trace}
        early = {
            b[2]
            for a in draws
            if a["event"] < trace
            for b in a["bindings"]
            if b[1] == "g_GBufferChannel3"
        }
        assert len(tids & early) == 1, (n, links, early)
        tid = (tids & early).pop()
        dest = ROOT / name
        dest.mkdir(exist_ok=True, parents=True)
        result = dest / "resource.json"
        if result.exists() and "velocity" in json.loads(result.read_text()):
            continue
        capture = json.loads((FIX.parent / f"job-{n}.json").read_text())["capture"]
        job = dest / "job.json"
        job.write_text(
            json.dumps(
                dict(
                    command="water_path",
                    capture=capture,
                    result=str(result),
                    out_dir=str(dest),
                    shots=[["velocity", trace, tid, 0]],
                )
            )
        )
        subprocess.run(
            [APP, "--python", V3 / "capture_worker.py"],
            cwd=APP.parent,
            env=dict(os.environ, FRAME_JOB=str(job)),
            timeout=180,
            check=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        info = json.loads(result.read_text())
        print(n, info["velocity"], flush=True)


if __name__ == "__main__":
    extract()
