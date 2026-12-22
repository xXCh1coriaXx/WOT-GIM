"""Full quality audit of the receiver build against the v3.3 seed and the planar reference.

validate.py <label>[:defines] [--captured | --tune | --holdout] [--scores]
--scores keeps only validate.json of this run, about 2 GB less. Leave it out for a build that is kept.
The metrics follow phase4.audit: hit accuracy, RGB, motion-aligned temporal error and edge contrast.
"""

import json
from multiprocessing import Pool
import subprocess
import sys
import time

import numpy as np
from score import FIX, NAMES, PLANAR, ROOT, UV, V3, H, W, rays  # noqa: I001  (sets the path for phase4)
from phase4 import project

SEQUENCE = json.loads((V3 / "synthetic/sequence.json").read_text())
KEYS = ("seed", "new")
# Scored once on the frozen build. No depth input is shared with the tuning half.
HELD = {f"captured/{n}" for n in (*range(14182, 14190), 3555, 4089, 14683, 17011)} | {
    f"synthetic/{n}" for n in range(1, 64, 2)
}


def aligned(f, p, x, y, other):
    """Previous pixel of each reflected point, where that pixel reflected the same surface."""
    virtual = (
        f["cam"][16:19]
        + rays(f["cam"], (np.stack([x, y], 1) + 0.5) / [W, H]) * f["depth"][y, x, None]
    )
    uv, z, on = project(p["cam"], virtual)
    px, py = np.clip((uv * [W, H]).astype(int), [0, 0], [W - 1, H - 1]).T
    same = (
        on & other[py, px] & (abs(p["depth"][py, px] - z) <= np.maximum(0.2, 0.015 * z))
    )
    return px, py, same


def components(mask):
    """Eight-connected groups of set pixels, largest harm is ranked by the caller."""
    left = set(zip(*(v.tolist() for v in np.where(mask))))
    groups = []
    while left:
        stack, group = [left.pop()], []
        while stack:
            y, x = stack.pop()
            group.append((y, x))
            for q in [(y + j, x + i) for j in (-1, 0, 1) for i in (-1, 0, 1)]:
                if q in left:
                    left.remove(q)
                    stack.append(q)
        groups.append(tuple(np.array(group).T))
    return groups


def half(path):
    """Hits as the shader keeps them. A negative depth marks a direct hit, which is not a recovery."""
    raw = np.fromfile(path, "f2" if path.stat().st_size == H * W * 8 else "f")
    return np.maximum(raw.reshape(H, W, 4).astype("f"), [-np.inf] * 3 + [0])


def load(tag, name):
    ds, num = name.split("/")
    fix = FIX / name
    params = np.fromfile(fix / "params.bin", "f")
    x = np.memmap(fix / "inputs.bin", "f", "r", shape=(5, H, W, 4))
    ref = PLANAR / ("synthetic" if ds == "synthetic" else "captured")
    depth = np.memmap(
        ref / f"{num}_full.bin", np.float16, "r", shape=(2 * H, 2 * W, 4)
    )[1::2, 1::2, 3].astype(float)
    planar = np.memmap(
        ref / "full" / f"{num}_combined.bin", np.float16, "r", shape=(H, W, 4)
    )[..., :3].astype(float)
    water, alpha, env = x[3, ..., 3], np.array(x[2, ..., 3]), np.array(x[4, ..., :3])
    r = rays(params[:40], UV)
    fade = (
        1
        - np.clip(
            (np.clip(-r[:, 1] / np.linalg.norm(r, axis=1), 0, 1) - 0.7) * 10, 0, 1
        )
    ).reshape(H, W)
    a = np.clip(alpha, 0, 1)
    base = x[2, ..., :3] * a[..., None] + env * (1 - a[..., None])
    hits = dict(
        seed=np.fromfile(fix / "seed-hits.bin", "f").reshape(H, W, 4),
        new=half(ROOT / tag / name / "hits.bin"),
    )
    w = np.maximum(0, fade - a)
    rgb = {
        k: base + np.where(h[..., 3] > 0, w, 0)[..., None] * (h[..., :3] - env)
        for k, h in hits.items()
    }
    return dict(
        cam=params[:40],
        source=bool(params[83:84].view("I")[0]),
        depth=depth,
        planar=planar,
        water=water,
        alpha=alpha,
        env=env,
        ssr=x[2],
        hits=hits,
        rgb=rgb,
    )


def frame(args):
    tag, name, before = args
    f = load(tag, name)
    demand = (f["water"] < 0) & (f["alpha"] < 1)
    req = demand & (f["depth"] > -f["water"])
    tol = np.maximum(0.2, 0.015 * f["depth"])
    y, x = np.where(req)
    ds, num = name.split("/")
    phase = (
        SEQUENCE[int(num)]["phase"]
        if ds == "synthetic"
        else "warm"
        if f["source"]
        else "start"
    )
    out = dict(
        name=name,
        group="captured" if ds != "synthetic" else "controlled",
        phase=phase,
        required=len(x),
    )
    # What the pixel shader really wrote, blended like the native draw, against the scored formula.
    m = np.fromfile(ROOT / tag / name / "merge.bin", "f").reshape(H, W, 4)
    touched = f["hits"]["new"][..., 3] > 0
    out["protected_changed"] = int(
        (np.any(m.view("I") != np.asarray(f["ssr"]).view("I"), axis=2) & ~touched).sum()
    )
    out["outside"] = int((touched & ~demand).sum())
    shader = m[..., :3] * m[..., 3:] + f["env"] * (1 - m[..., 3:])
    out["formula_error"] = (
        float(np.abs(shader - f["rgb"]["new"])[touched].max()) if touched.any() else 0.0
    )
    edges = np.abs(np.diff(f["depth"], axis=1)) > tol[:, :-1]
    edge = edges[y, np.minimum(x, W - 2)] & (x < W - 1)
    ok, err = {}, {}
    if before:
        p = load(tag, before)
        preq = (p["water"] < 0) & (p["alpha"] < 1) & (p["depth"] > -p["water"])
        px, py, same = aligned(f, p, x, y, preq)
        out["aligned"] = int(same.sum())
        # The same error over all reflecting water, whichever source fills it.
        wy, wx = np.where((f["water"] < 0) & (f["depth"] > -f["water"]))
        wpx, wpy, on = aligned(
            f, p, wx, wy, (p["water"] < 0) & (p["depth"] > -p["water"])
        )
        wy, wx, wpx, wpy = wy[on], wx[on], wpx[on], wpy[on]
        out["water"] = len(wx)
    out["edges"] = int(edge.sum())
    for k in KEYS:
        d, rgb = f["hits"][k][..., 3], f["rgb"][k]
        got = d > 0
        ok[k] = req & got & (abs(d - f["depth"]) <= tol)
        e = rgb[y, x] - f["planar"][y, x]
        err[k] = np.abs(rgb - f["planar"]).mean(2)
        row = dict(
            fills=int(got.sum()),
            correct=int(ok[k].sum()),
            bad=int((got & ~ok[k]).sum()),
            rgb=float(abs(e).sum() / 3),
        )
        row["edge"] = float(
            np.abs(rgb[y[edge], x[edge]] - rgb[y[edge], x[edge] + 1]).sum() / 3
        )
        if before:
            q = p["rgb"][k][py[same], px[same]] - p["planar"][py[same], px[same]]
            row["temporal"] = float(abs(e[same] - q).sum() / 3)
            row["whole"] = float(
                np.abs(
                    (rgb[wy, wx] - f["planar"][wy, wx])
                    - (p["rgb"][k][wpy, wpx] - p["planar"][wpy, wpx])
                ).sum()
                / 3
            )
        out[k] = row
    lost = ok["seed"] & ~ok["new"]
    out["lost"] = int(lost.sum())
    out["lost_refilled"] = int((lost & touched).sum())
    groups = components(lost)
    added = err["new"] - err["seed"]
    out["clusters"] = sum(len(g[0]) >= 16 for g in groups)
    out["worst"] = [
        dict(
            x=int(g[1].mean()),
            y=int(g[0].mean()),
            pixels=len(g[0]),
            added_error=float(added[g].sum()),
        )
        for g in sorted(groups, key=lambda g: -added[g].sum())[:3]
    ]
    return out


def summary(rows):
    groups = {"captured": "captured", "controlled": "controlled"} | {
        r["phase"]: r["phase"] for r in rows
    }
    out = {}
    for g in groups:
        rs = [r for r in rows if g in (r["group"], r["phase"])]
        t = lambda k, f: sum(r[k].get(f, 0) for r in rs)  # noqa: E731
        s = lambda f: max(1, sum(r.get(f, 0) for r in rs))  # noqa: E731
        out[g] = dict(
            frames=len(rs),
            lost=sum(r["lost"] for r in rs),
            lost_refilled=sum(r["lost_refilled"] for r in rs),
            clusters=sum(r["clusters"] for r in rs),
        )
        for k in KEYS:
            out[g][k] = dict(
                fills=t(k, "fills"),
                correct=t(k, "correct"),
                bad_rate=t(k, "bad") / max(1, t(k, "fills")),
                rgb=t(k, "rgb") / s("required"),
                temporal=t(k, "temporal") / s("aligned"),
                whole=t(k, "whole") / s("water"),
                edge=t(k, "edge") / s("edges"),
            )
        a, b = out[g]["seed"], out[g]["new"]
        out[g]["pass"] = dict(
            correct=b["correct"] >= a["correct"],
            bad_rate=b["bad_rate"] <= a["bad_rate"],
            rgb=b["rgb"] <= a["rgb"],
            whole=b["whole"] <= a["whole"],
        )
        out[g]["old_temporal"] = b["temporal"] <= a["temporal"]
    return out


if __name__ == "__main__":
    names = [n for n in NAMES if n[0] == "c"] if "--captured" in sys.argv else NAMES
    tag, _, defines = sys.argv[1].partition(":")
    began = time.perf_counter()
    subprocess.run(
        [ROOT / "quality.exe", defines, ROOT / tag, FIX, *names, "cut/7632"], check=True
    )
    drawn = time.perf_counter()
    jobs = []
    for i, n in enumerate(names):
        warm = np.fromfile(FIX / n / "params.bin", "f")[83:84].view("I")[0]
        if ("--tune" in sys.argv and n in HELD) or (
            "--holdout" in sys.argv and n not in HELD
        ):
            continue
        jobs.append((tag, n, names[i - 1] if warm else None))
    with Pool(8) as pool:
        rows = pool.map(frame, jobs, chunksize=1)
    cut = frame((tag, "cut/7632", None))
    print(
        f"rendered in {drawn - began:.0f} s, scored in {time.perf_counter() - drawn:.0f} s"
    )
    result = dict(rows=rows, cut=cut, groups=summary(rows))
    (ROOT / tag / "validate.json").write_text(json.dumps(result, indent=1))
    print(
        "protected",
        sum(r["protected_changed"] for r in rows),
        "outside",
        sum(r["outside"] for r in rows),
        "formula",
        max(r["formula_error"] for r in rows),
    )
    for g, r in result["groups"].items():
        print(
            f"{g:11s} n{r['frames']:3d} lost {r['lost']} refilled {r['lost_refilled']} clusters {r['clusters']} fail {[k for k, v in r['pass'].items() if not v]}"
        )
        for k in KEYS:
            print(
                "     ",
                k.ljust(5),
                " ".join(
                    f"{a} {b:.{5 if a == 'whole' else 4}f}"
                    if isinstance(b, float)
                    else f"{a} {b}"
                    for a, b in r[k].items()
                ),
            )
    print(
        "cut",
        {k: cut[k] for k in ("required", "seed", "new", "lost", "protected_changed")},
    )
    if "--scores" in sys.argv:
        for n in [*names, "cut/7632"]:
            for file in ("hits.bin", "merge.bin"):
                (ROOT / tag / n / file).unlink()
