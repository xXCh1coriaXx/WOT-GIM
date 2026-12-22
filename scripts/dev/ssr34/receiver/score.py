"""Score receiver hits against the planar reference beside the v3.3 seed. The reference never reaches a shader."""

import json
import os
from multiprocessing import Pool
import subprocess
import sys
from pathlib import Path

import numpy as np

SRC = Path(__file__).resolve().parent
sys.path.insert(0, str(SRC.parent))
from phase2 import ROOT as FIX, V3  # noqa: E402
from phase4 import PLANAR, H, W, image, rays  # noqa: E402

ROOT = FIX.parents[2] / os.environ.get("SSR34_OUT", "scratch/ssr34/receiver")
NAMES = (FIX / "frames.txt").read_text().splitlines()[:90]
QUICK = [f"captured/{n}" for n in (5342, 7631, 7634, 14185, 16405, 17011)] + [
    "synthetic/0",
    "synthetic/36",
    "synthetic/63",
]
UV = (np.stack(np.meshgrid(np.arange(W), np.arange(H)), -1).reshape(-1, 2) + 0.5) / [
    W,
    H,
]


def frame(args):
    label, name = args
    ds, num = name.split("/")
    fix = FIX / name
    cam = np.fromfile(fix / "params.bin", "f")
    warm = bool(cam[83:84].view("I")[0])
    x = np.memmap(fix / "inputs.bin", "f", "r", shape=(5, H * W, 4))
    water, alpha, env = x[3][:, 3], np.clip(x[2][:, 3], 0, 1), x[4][:, :3]
    ref = PLANAR / ("synthetic" if ds == "synthetic" else "captured")
    depth = (
        np.memmap(ref / f"{num}_full.bin", np.float16, "r", shape=(2 * H, 2 * W, 4))[
            1::2, 1::2, 3
        ]
        .astype(float)
        .ravel()
    )
    planar = (
        image(ref / "full" / f"{num}_combined.bin", np.float16)
        .reshape(-1, 4)[:, :3]
        .astype(float)
    )
    r = rays(cam[:40], UV)
    fade = 1 - np.clip(
        (np.clip(-r[:, 1] / np.linalg.norm(r, axis=1), 0, 1) - 0.7) * 10, 0, 1
    )
    demand = (water < 0) & (x[2][:, 3] < 1)
    req = demand & (depth > -water)
    tol = np.maximum(0.2, 0.015 * depth)
    out = dict(
        name=name,
        warm=warm,
        required=int(req.sum()),
        receivers=int((demand & (fade > alpha)).sum()),
    )
    base = x[2][:, :3] * alpha[:, None] + env * (1 - alpha[:, None])
    good = {}
    for key, path in (
        ("seed", fix / "seed-hits.bin"),
        ("new", ROOT / label / name / "hits.bin"),
    ):
        h = np.fromfile(path, "f").reshape(-1, 4)
        got = h[:, 3] > 0
        ok = req & got & (abs(h[:, 3] - depth) <= tol)
        good[key] = ok
        rgb = base + np.where(got, np.maximum(0, fade - alpha), 0)[:, None] * (
            h[:, :3] - env
        )
        e = np.abs(rgb - planar).mean(1)
        out[key] = dict(
            fills=int(got.sum()),
            correct=int(ok.sum()),
            wrong=int((got & req & ~ok).sum()),
            empty=int((got & ~req).sum()),
            invalid=int((got & ~demand).sum()),
            rgb=float(e[req].sum()),
            touched=float((e - np.abs(base - planar).mean(1))[got].sum()),
        )
    out["kept"] = int((good["seed"] & good["new"]).sum())
    return out


def run(label, defines, names):
    subprocess.run(
        [ROOT / "quality.exe", defines, ROOT / label, FIX, *names], check=True
    )
    with Pool(8) as p:
        rows = p.map(frame, [(label, n) for n in names])
    (ROOT / label / "score.json").write_text(
        json.dumps(dict(defines=defines, rows=rows), indent=1)
    )
    return rows


def show(label, rows, detail=False):
    groups = {
        "captured": [r for r in rows if r["name"].startswith("captured")],
        "start": [
            r for r in rows if r["name"].startswith("captured") and not r["warm"]
        ],
        "warm": [r for r in rows if r["name"].startswith("captured") and r["warm"]],
        "controlled": [r for r in rows if r["name"].startswith("synthetic")],
    }
    if detail:
        groups.update({r["name"]: [r] for r in rows})
    print(f"== {label}")
    for g, rs in groups.items():
        if not rs:
            continue
        t = lambda k, f: sum(r[k][f] for r in rs)  # noqa: E731
        line = f"{g:15s}"
        for k in ("seed", "new"):
            n = max(1, t(k, "fills"))
            line += f" | {k} fills {t(k, 'fills'):6d} ok {t(k, 'correct'):6d} ({t(k, 'correct') / n:.2%}) wrong {t(k, 'wrong') / n:.0%} empty {t(k, 'empty') / n:.0%} rgb {t(k, 'rgb') / max(1, sum(r['required'] for r in rs)):.4f} gain {t(k, 'touched') / n:+.3f}"
        print(line, f"| kept {sum(r['kept'] for r in rs)}/{t('seed', 'correct')}")


if __name__ == "__main__":
    full = "--all" in sys.argv
    detail = "--detail" in sys.argv
    for spec in [a for a in sys.argv[1:] if not a.startswith("--")]:
        label, _, defines = spec.partition(":")
        show(
            label,
            run(
                label,
                defines,
                NAMES
                if full
                else [n for n in NAMES if n[0] == "c"]
                if "--captured" in sys.argv
                else QUICK,
            ),
            detail,
        )
assert V3
