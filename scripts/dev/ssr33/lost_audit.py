"""Classify hidden-only additions and aligned error after all GPU work."""

import json
import sys
import numpy as np
from native_audit import proj
from native_fixtures import ROOT, OBS, OBSERVATION, run, rays, H, W


def visibility(camera, points, path):
    view = camera[24:].reshape(4, 4)
    q = points @ view[:3, :3] + view[3, :3]
    z = q[:, 2]
    uv = (
        q[:, :2] / np.maximum(0.0001, z[:, None]) * camera[22:24] * [0.5, -0.5]
        + 0.5
        + camera[20:22]
    )
    on = (z > 0.1) & (uv >= 0).all(1) & (uv < 1).all(1)
    x, y = np.clip((uv * [2 * W, 2 * H]).astype(int), 0, [2 * W - 1, 2 * H - 1]).T
    obs = np.memmap(path, OBSERVATION, "r", shape=(H * 2, W * 2))[y, x]
    valid = on & (obs["valid"] > 0)
    tol = np.maximum(0.2, 0.015 * z)
    return ~on, valid & (obs["depth"] < z - tol), valid & (abs(obs["depth"] - z) <= tol)


def audit(ds, extra):
    labels = ["patch" if ds == "captured" else "native-union", "lost", *extra]
    rows = []
    history = []
    prev = None
    for job in run.jobs(ds):
        f = run.load_frame(ds, job)
        n = f["n"]
        g = run.group(ds, n)
        if not n or g == n:
            history = []
            prev = None
        depth = f["receiver"][..., 3]
        alpha = f["resolved"][..., 3]
        ref = run.load(job[4], (2 * H, 2 * W, 4), np.float16)[1::2, 1::2, 3].astype(
            float
        )
        req = (depth < 0) & (alpha < 1) & (ref > -depth)
        y, x = np.where(req)
        cam = f["cam"]
        r = rays(cam, x, y)
        virtual = cam[16:19] + r * ref[y, x, None]
        points = virtual.copy()
        points[:, 1] = 2 * (cam[17] - r[:, 1] * depth[y, x]) - virtual[:, 1]
        source = OBS / ds / f"{n}-{'base' if ds == 'captured' else 'front'}.bin"
        off, near, _ = visibility(cam, points, source)
        row = dict(frame=n, required=len(x), off=off.sum(), near=near.sum())
        if ds == "captured":
            support = np.zeros(len(y), int)
            for view, path in history:
                support += visibility(view, points, path)[2]
            for key, mask in [("off", off), ("near", near)]:
                row[key + "_seen"] = ((support >= 1) & mask).sum()
                row[key + "_twice"] = ((support >= 2) & mask).sum()
        history.append((cam, source))
        planar = run.load(
            run.OLD / "planar" / ds / "full" / f"{n}_combined.bin",
            run.SHAPE,
            np.float16,
        )[..., :3].astype(np.float32)
        errors = {}
        if prev:
            xx, yy, z, on = proj(prev[0], virtual)
            aligned = (
                on
                & prev[1][yy, xx]
                & (abs(prev[2][yy, xx] - z) <= np.maximum(0.2, 0.015 * z))
            )
            row["aligned"] = aligned.sum()
        for label in labels:
            path = ROOT / label / ds / str(n)
            hit = run.load(path / "hits.bin", run.SHAPE, np.float32)
            errors[label] = (
                run.load(path / "composite.bin", run.SHAPE, np.float32)[..., :3]
                - planar
            )
            if prev:
                delta = errors[label][y, x][aligned] - prev[3][label][yy, xx][aligned]
                row[label + "_delta"] = float(abs(delta).sum() / 3)
            if label == labels[0]:
                base = hit
                continue
            if label in ("lost", "extended", "neighbors"):
                if label == "lost":
                    candidate = hit
                used = base[..., 3] > 0
                assert np.array_equal(base[used], hit[used])
                added = (hit[..., 3] > 0) & ~used
                ok = (
                    added
                    & req
                    & (abs(hit[..., 3] - ref) <= np.maximum(0.2, 0.015 * ref))
                )
                changes = dict(
                    added=added.sum(),
                    correct=ok.sum(),
                    zero=(ok & (alpha == 0)).sum(),
                    correct_off=(ok[y, x] & off).sum(),
                    correct_near=(ok[y, x] & near).sum(),
                    empty=(added & ~req).sum(),
                    error_sum=float(abs(hit[..., 3] - ref)[added & req].sum()),
                )
                row.update(
                    {
                        (label + "_" if label != "lost" else "") + k: v
                        for k, v in changes.items()
                    }
                )
            else:
                assert np.array_equal(candidate, hit)
        rows.append(row)
        prev = cam, req, ref, errors
    (ROOT / "lost" / ds / "audit.json").write_text(
        json.dumps(rows, default=int, indent=2)
    )
    totals = {
        k: sum(r.get(k, 0) for r in rows) for k in set().union(*rows) if k != "frame"
    }
    table = {}
    for label in labels:
        data = json.loads((ROOT / label / ds / "metrics.json").read_text())
        assert len(data) == len(rows)
        assert all(
            not any(
                r[k]
                for k in (
                    "alpha_changed",
                    "opaque_changed",
                    "solid_hits",
                    "peak_protected_rgb_error",
                    "peak_non_target_rgb_error",
                )
            )
            for r in data
        )
        warm = [r for r in data if run.group(ds, r["frame"]) != r["frame"]]
        table[label] = dict(
            correct=sum(r["correct"] for r in data),
            empty=sum(r["false_empty"] for r in data),
            rgb=float(
                np.average(
                    [r["planar_rgb_mae"] for r in data],
                    weights=[r["required"] for r in data],
                )
            ),
            temporal=totals[label + "_delta"] / totals["aligned"],
            gpu_ms=float(np.median([r["total_ms"] for r in data])),
            warm_ms=float(np.median([r["total_ms"] for r in warm])),
            peak_mib=max(r["local_usage"] for r in data) / 2**20,
        )
    summary = json.dumps(dict(counts=totals, variants=table), default=int, indent=2)
    (ROOT / "lost" / ds / "summary.json").write_text(summary)
    print(summary)


if __name__ == "__main__":
    audit(sys.argv[1], sys.argv[2:])
