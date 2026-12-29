"""Inventory Frame Inspector indexes and export zoomed textures to scratch only."""

import json, os, subprocess, sys
from pathlib import Path
from collections import Counter

root = Path(__file__).resolve().parents[3]
out = Path(os.environ.get("WOT_FOCUS_OUT", root / "scratch/focus2"))
out.mkdir(parents=True, exist_ok=True)
app = root / "tools/renderdoc/qrenderdoc.exe"


def inspect(path):
    d = json.loads(path.read_bytes())
    for event in d["events"]:
        if "bound" in event:
            event["reads"] = {str(t): name for _, name, t in event["bound"]}
    values = [b for a in d["settings"].values() for b in a.values()]
    proj = Counter(
        b["g_projMat"][0]
        for b in values
        if "g_projMat" in b and b["g_projMat"][11] == 1
    )
    tan = 1 / proj.most_common(1)[0][0]
    far = Counter(b["g_farPlane"][0] for b in values if b.get("g_farPlane"))
    event = next(e for e in d["events"] if e.get("ps") == "433ba88fb1ce5e05")
    depth = event["outputs"][0]
    flag = Counter(
        k
        for e in d["events"]
        for k, v in e.get("reads", {}).items()
        if v == "g_GBufferChannel0"
    ).most_common(1)[0][0]
    desc = d["textures"][str(depth)]
    assert (
        desc["format"] == "R32_FLOAT"
        and d["textures"][flag]["format"] == "B8G8R8A8_UNORM"
    )
    assert all(desc[k] == d["textures"][flag][k] for k in ("width", "height"))
    return dict(
        tan=tan,
        far=far.most_common(1)[0][0] if far else 25000,
        event=event["event"],
        depth=depth,
        flag=int(flag),
        w=desc["width"],
        h=desc["height"],
        cascades=[b for b in values if b.get("g_cascadesCount", 0) > 0][:1],
    )


def main():
    rows = {}
    for capture in sorted(Path(sys.argv[1]).glob("*.rdc")):
        key = capture.stem
        try:
            index = capture.with_name(key + "_files") / "index.json"
            if not index.exists():
                index = out / (key + ".json")
                if "--index" in sys.argv and not index.exists():
                    shaders = out / "shaders"
                    shaders.mkdir(exist_ok=True)
                    job = dict(
                        command="index",
                        capture=str(capture.resolve()),
                        result=str(index),
                        shaders=str(shaders),
                        screen=str(out / "index-screen.png"),
                    )
                    request = out / "request.json"
                    request.write_text(json.dumps(job))
                    print("Indexing", key, flush=True)
                    subprocess.run(
                        [app, "--python", root / "frame_inspector/replay_side.py"],
                        cwd=app.parent,
                        env=dict(os.environ, FRAME_JOB=str(request)),
                        timeout=180,
                        check=True,
                    )
            rows[key] = inspect(index)
        except Exception as exc:
            rows[key] = dict(error=type(exc).__name__)
    (out / "inventory.json").write_text(json.dumps(rows, indent=1))
    print(
        Counter(
            r.get("error", "adaptive" if r.get("tan", 1) < 0.62 else "wide")
            for r in rows.values()
        )
    )
    for key, row in rows.items():
        if row.get("tan", 1) >= 0.62:
            continue
        print(key, round(row["tan"], 4), flush=True)
        if "--export" in sys.argv and not (out / (key + ".size")).exists():
            subprocess.run(
                [app, "--python", Path(__file__).with_name("export_rd.py").resolve()],
                cwd=app.parent,
                env=dict(
                    os.environ,
                    JOB=json.dumps(
                        dict(
                            row,
                            base=str(out / key),
                            capture=str(Path(sys.argv[1]).resolve() / (key + ".rdc")),
                        )
                    ),
                ),
                timeout=150,
                check=True,
            )


if __name__ == "__main__":
    main()
