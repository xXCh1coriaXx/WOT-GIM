"""Velocity registration and aligned seed comparisons. Reference data is scoring only."""

import json
import sys
import subprocess
import csv
import numpy as np
from phase2 import ROOT as FIX, SRC, V3, FIELDS

ROOT = FIX.parent / "phase4"
PLANAR = V3.parent / "ssr31/planar"
SIZE = np.array([2560, 1440])
H, W = 720, 1280


def rays(cam, uv):
    u, v = (uv - cam[20:22]).T
    a, b, c, d = cam[:16].reshape(4, 4)[:, :3]
    return (a + (b - a) * v[:, None]) * (1 - u[:, None]) + (
        c + (d - c) * v[:, None]
    ) * u[:, None]


def project(cam, p):
    m = cam[24:40].reshape(4, 4)
    q = p @ m[:3, :3] + m[3, :3]
    z = q[:, 2]
    uv = (
        q[:, :2] / np.maximum(0.00001, z[:, None]) * cam[22:24] * [0.5, -0.5]
        + 0.5
        + cam[20:22]
    )
    return uv, z, (z > 0.1) & (uv >= 0).all(1) & (uv < 1).all(1)


def registration(name):
    dst = ROOT / name
    n = name.split("/")[1]
    eid, tid, w, h, fmt = json.loads((dst / "resource.json").read_text())["velocity"]
    assert [w, h, fmt] == [2560, 1440, "R16G16_FLOAT"]
    draws = json.loads((V3 / "captures" / n / "passes.json").read_text())["draws"]
    writes = [a["event"] for a in draws if tid in a["outputs"]]
    reads = [
        a["event"]
        for a in draws
        if any(b[1] == "velocity" and b[2] == tid for b in a["bindings"])
    ]
    info = dict(
        trace=eid,
        velocity=tid,
        pre_writes=sum(i < eid for i in writes),
        post_writes=sum(i > eid for i in writes),
        reads=reads,
        ids=sorted(
            {
                b[1]
                for a in draws
                for b in a["bindings"]
                if any(
                    k in b[1].lower()
                    for k in ("objectid", "object_id", "instanceid", "vehicleid")
                )
            }
        ),
    )
    assert any(i < eid for i in writes) and any(i > eid for i in reads)
    f = FIX / name
    cam = np.fromfile(f / "params.bin", "f")
    if cam[83] == 0:
        return info
    obs = np.memmap(f / "snapshot.bin", "f", "r").reshape(1440, 2560, 4)
    v = np.memmap(dst / "velocity.bin", np.float16, "r").reshape(1440, 2560, 2)
    y, x = np.where(obs[::8, ::8, 3].view("I") > 0)
    y *= 8
    x *= 8
    uv = (np.stack([x, y], 1) + 0.5) / SIZE
    p = cam[16:19] + rays(cam, uv) * obs[y, x, 0, None]
    prior, z, on = project(cam[40:], p)
    static = (uv - prior) * SIZE
    jitter = (cam[20:22] - cam[60:62]) * SIZE
    measured = v[y, x].astype(float) * SIZE
    for label, delta in (
        ("raw", static - measured),
        ("corrected", static - jitter - measured),
        ("reverse", static - jitter + measured),
    ):
        err = np.max(abs(delta[on]), axis=1)
        info[label] = np.percentile(err, [50, 90, 99]).tolist()
    # Reconstruct the physical source at the seed's reflected depth.
    hits = image(f / "seed-hits.bin")[:, :, 3]
    water = np.memmap(f / "inputs.bin", "f", "r", shape=(5, H, W, 4))[3, :, :, 3]
    y, x = np.where(hits > 0)
    ray = rays(cam, (np.stack([x, y], 1) + 0.5) / [W, H])
    point = cam[16:19] + ray * hits[y, x, None]
    point[:, 1] = 2 * (cam[17] - ray[:, 1] * water[y, x]) - point[:, 1]
    uv, z, on = project(cam, point)
    ix, iy = np.clip((uv * SIZE).astype(int), 0, SIZE - 1).T
    center = (np.stack([ix, iy], 1) + 0.5) / SIZE
    current = obs[iy, ix, 0]
    prior, _, prior_on = project(
        cam[40:], cam[16:19] + rays(cam, center) * current[:, None]
    )
    residual = np.max(
        abs((center - prior - v[iy, ix].astype(float)) * SIZE - jitter), axis=1
    )
    valid = on & prior_on & (obs[iy, ix, 3].view("I") > 0) & np.isfinite(residual)
    mismatch = abs(current - z) > np.maximum(0.2, z * 0.015)
    info.update(
        fills=len(x),
        registered=int(valid.sum()),
        moving=int((valid & (residual > 2)).sum()),
        conflict=int((valid & mismatch).sum()),
        joint=int((valid & mismatch & (residual > 2)).sum()),
    )
    # Approximate turret and bridge patches from the bridge burst thumbnails.
    # This sanity check does not assign object identity to a reflection.
    if 7632 <= int(n) <= 7638:
        for label, (left, top, right, bottom) in {
            "turret": (1050, 980, 1370, 1080),
            "bridge": (1140, 480, 1340, 590),
        }.items():
            region = (ix >= left) & (iy >= top) & (ix < right) & (iy < bottom)
            info[label + "_fills"] = int((valid & region).sum())
            yy, xx = np.mgrid[top:bottom:4, left:right:4]
            yy, xx = yy.ravel(), xx.ravel()
            center = (np.stack([xx, yy], 1) + 0.5) / SIZE
            prev, _, ok = project(
                cam[40:], cam[16:19] + rays(cam, center) * obs[yy, xx, 0, None]
            )
            err = np.max(
                abs((center - prev - v[yy, xx].astype(float)) * SIZE - jitter), axis=1
            )
            mask = ok & (obs[yy, xx, 3].view("I") > 0)
            info[label + "_median"] = (
                float(np.median(err[mask])) if mask.any() else None
            )
    return info


LABELS = ["seed", "depth", "joint", "transport", "center", "guarded"]
EXTRA = ["reset/7632", "recover/7633", "zoom/7632", "return/7633"]


def bench(names):
    listing = ROOT / "frames.txt"
    listing.write_text("\n".join(names + EXTRA) + "\n")
    with (ROOT / "timing.csv").open("w") as log:
        subprocess.run(
            [ROOT / "bench.exe", SRC, FIX, listing, ROOT, ROOT],
            cwd=SRC.parent / "ssr33",
            stdout=log,
            check=True,
        )


def image(path, dtype="f"):
    return np.memmap(path, dtype, "r", shape=(H, W, 4))


def audit(names):
    with (ROOT / "timing.csv").open() as f:
        times = list(csv.DictReader(f, fieldnames=FIELDS))
    assert len(times) == len(names + EXTRA) * 72
    sequence = json.loads((V3 / "synthetic/sequence.json").read_text())
    rows = []
    previous = None
    for name in names + EXTRA:
        ds, num = name.split("/")
        folder = ROOT / name
        reset = ds in ("reset", "zoom", "cut")
        recovery = ds in ("recover", "return")
        fixture = FIX / ("cut/7632" if reset else "captured/7633" if recovery else name)
        params = np.fromfile(fixture / "params.bin", "f")
        cam = params[:40]
        if params[83] == 0 or name in EXTRA:
            previous = None
        phase = (
            sequence[int(num)]["phase"]
            if ds == "synthetic"
            else "warm"
            if previous
            else "start"
        )
        refdir = PLANAR / ("synthetic" if ds == "synthetic" else "captured")
        depth = np.memmap(
            refdir / f"{num}_full.bin", np.float16, "r", shape=(2 * H, 2 * W, 4)
        )[1::2, 1::2, 3].astype(float)
        planar = image(refdir / "full" / f"{num}_combined.bin", np.float16)
        inputs = np.memmap(fixture / "inputs.bin", "f", "r", shape=(5, H, W, 4))
        water = inputs[3, :, :, 3]
        alpha = inputs[2, :, :, 3]
        demand = (water < 0) & (alpha < 1)
        req = demand & (depth > -water)
        y, x = np.where(req)
        virtual = (
            cam[16:19]
            + rays(cam, (np.stack([x, y], 1) + 0.5) / [W, H]) * depth[y, x, None]
        )
        if previous:
            uv, z, on = project(previous[0], virtual)
            xx, yy = np.clip((uv * [W, H]).astype(int), [0, 0], [W - 1, H - 1]).T
            aligned = (
                on
                & previous[1][yy, xx]
                & (abs(previous[2][yy, xx] - z) <= np.maximum(0.2, 0.015 * z))
            )
        base = image(fixture / "seed-composite.bin")
        seed = image(fixture / "seed-hits.bin")
        accurate = (
            req
            & (seed[:, :, 3] > 0)
            & (abs(seed[:, :, 3] - depth) <= np.maximum(0.2, 0.015 * depth))
        )
        edges = np.abs(np.diff(depth, axis=1)) > np.maximum(0.2, 0.015 * depth[:, :-1])
        edge = edges[y, np.minimum(x, W - 2)] & (x < W - 1)
        errors = []
        for v, label in enumerate(LABELS):
            rgb = image(folder / f"{v}-composite.bin")
            hit = image(folder / f"{v}-hits.bin")
            if not v:
                assert np.array_equal(rgb.view("I"), base.view("I")) and np.array_equal(
                    hit.view("I"), seed.view("I")
                ), name
            if reset or recovery:
                src = ROOT / ("cut/7632" if reset else "captured/7633")
                for key in ("hits", "composite"):
                    assert np.array_equal(
                        image(src / f"{v}-{key}.bin").view("I"),
                        image(folder / f"{v}-{key}.bin").view("I"),
                    )
            changed = np.any(rgb.view("I") != base.view("I"), axis=2)
            assert not (changed & ~demand).any() and np.array_equal(rgb[:, :, 3], alpha)
            assert not ((hit[:, :, 3] > 0) & (seed[:, :, 3] <= 0)).any()
            e = rgb[y, x, :3] - planar[y, x, :3]
            errors.append(e)
            contrast = np.abs(rgb[y[edge], x[edge], :3] - rgb[y[edge], x[edge] + 1, :3])
            delta = 0
            if previous:
                idx = previous[3][yy[aligned], xx[aligned]]
                delta = float(abs(e[aligned] - previous[4][v][idx]).sum() / 3)
            samples = [
                float(t["total"])
                for t in times
                if t["name"] == name and int(t["variant"]) == v
            ]
            assert len(samples) == 12
            rows.append(
                dict(
                    name=name,
                    phase=phase,
                    label=label,
                    required=len(x),
                    changed=int(changed.sum()),
                    lost=int((accurate & (hit[:, :, 3] <= 0)).sum()),
                    removed=int(((seed[:, :, 3] > 0) & (hit[:, :, 3] <= 0)).sum()),
                    empty=int(((hit[:, :, 3] > 0) & ~req).sum()),
                    edge_count=int(edge.sum()),
                    contrast=float(contrast.sum() / 3),
                    error=float(abs(e).sum() / 3),
                    aligned=int(aligned.sum()) if previous else 0,
                    delta=delta,
                    ms=float(np.median(samples)),
                    low=min(samples),
                    peak=max(samples),
                )
            )
        indices = np.zeros((H, W), np.int32)
        indices[y, x] = np.arange(len(x))
        previous = (cam, req, depth, indices, errors)
    (ROOT / "audit.json").write_text(json.dumps(rows, indent=2))
    summary = {}
    for group in [
        "captured",
        "synthetic",
        "start",
        "warm",
        "still",
        "slow yaw",
        "fast tilt",
        "reverse",
        "stop",
        "reset",
        "recover",
        "zoom",
        "return",
        "cut",
    ]:
        out = {}
        for label in LABELS:
            batch = [
                r
                for r in rows
                if r["label"] == label
                and (
                    r["name"].startswith(group + "/")
                    or (
                        r["phase"] == group
                        and r["name"].startswith(("captured/", "synthetic/"))
                    )
                )
            ]

            def total(key):
                return sum(r[key] for r in batch)

            out[label] = dict(
                frames=len(batch),
                rgb=total("error") / max(1, total("required")),
                temporal=total("delta") / max(1, total("aligned")),
                edge=total("contrast") / max(1, total("edge_count")),
                changed=total("changed"),
                lost=total("lost"),
                removed=total("removed"),
                empty=total("empty"),
                mean=total("ms") / len(batch),
                fastest=total("low") / len(batch),
                slowest=total("peak") / len(batch),
                peak=max(r["peak"] for r in batch),
                over=sum(r["ms"] > 0.22905978 for r in batch),
            )
        summary[group] = out
        if group in ("captured", "synthetic"):
            print(group, out)
    (ROOT / "summary.json").write_text(json.dumps(summary, indent=2))


if __name__ == "__main__":
    names = (FIX / "frames.txt").read_text().splitlines()
    if "register" in sys.argv:
        data = {
            name: registration(name)
            for name in names
            if name.startswith("captured/") and (ROOT / name / "resource.json").exists()
        }
        (ROOT / "registration.json").write_text(json.dumps(data, indent=2))
        print(len(data), "registered frames")
    if "bench" in sys.argv:
        bench(names)
    if "audit" in sys.argv:
        audit(names)
