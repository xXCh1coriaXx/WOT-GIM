import json, numpy as np

import run

W, H = run.W, run.H
OUT = run.ROOT / "diagnosis"


def ray(c, x, y):
    uv = (np.stack([x, y], -1) + 0.5) / [W, H] - c[20:22]
    a, b, d, e = c[:16].reshape(4, 4)[:, :3]
    u, t = uv[:, 0, None], uv[:, 1, None]
    return (a + (b - a) * t) * (1 - u) + (d + (e - d) * t) * u


def proj(c, p):
    q = p @ c[24:].reshape(4, 4)[:3, :3] + c[24:].reshape(4, 4)[3, :3]
    z = q[:, 2]
    uv = (
        q[:, :2] / np.maximum(z[:, None], 1e-5) * c[22:24] * [0.5, -0.5]
        + 0.5
        + c[20:22]
    )
    visible = (z > 0.1) & (uv >= 0).all(1) & (uv < 1).all(1)
    xy = np.clip((uv * [W, H]).astype(int), [0, 0], [W - 1, H - 1])
    return xy[:, 0], xy[:, 1], z, visible


def support(p, f):
    x, y, z, on = proj(f["cam"], p)
    dep = f["depth"]
    d = dep[y, x]
    exact = on & (d > 0) & (abs(d - z) <= np.maximum(0.2, z * 0.015))
    matched = np.zeros(len(z), bool)
    best = np.full(len(z), np.inf)
    sx = x.copy()
    sy = y.copy()
    for dx, dy in [(0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)]:
        xx = np.clip(x + dx, 0, W - 1)
        yy = np.clip(y + dy, 0, H - 1)
        dd = dep[yy, xx]
        err = abs(dd - z)
        ok = on & (dd > 0) & (err <= np.maximum(0.2, z * 0.015))
        take = ok & (err < best)
        best[take] = err[take]
        sx[take] = xx[take]
        sy[take] = yy[take]
        matched |= ok
    return exact, matched, sx, sy


def audit(ds):
    prev = None
    group = None
    history = []
    rows = []
    for j in run.jobs(ds):
        f = run.load_frame(ds, j)
        n = f["n"]
        g = run.group(ds, n)
        if g != group:
            prev = None
            history = []
            group = g
        z = f["receiver"][..., 3]
        s = f["resolved"]
        h = f["hit"]
        ref = run.load(j[4], (H * 2, W * 2, 4), np.float16)[1::2, 1::2, 3].astype(
            np.float32
        )
        water = z < 0
        req = water & (s[..., 3] < 1) & (ref > -z) & (ref > 0)
        y, x = np.where(req)
        r = ray(f["cam"], x, y)
        norm = np.linalg.norm(r, axis=1)
        angle = 1 - np.clip((np.clip(-r[:, 1] / norm, 0, 1) - 0.7) * 10, 0, 1)
        target = f["cam"][16:19] + r * ref[y, x, None]
        target[:, 1] = -16 - target[:, 1]
        direct = (
            water
            & (h[..., 3] > 0.01)
            & (h[..., 2] < 0)
            & (h[..., 2] > -0.9998)
            & (ref > -z)
        )
        depth = -h[..., 2] * f["far"]
        direct_correct = direct & (abs(depth - ref) <= np.maximum(0.2, ref * 0.015))
        # compare current ordinary and prior observations for the actual residual demand
        eligible = angle > s[y, x, 3]
        cur_exact, cur_support, _, _ = support(target, f)
        row = dict(
            frame=n,
            group=g,
            required=int(req.sum()),
            eligible=int(eligible.sum()),
            direct_required=int(direct.sum()),
            direct_correct=int(direct_correct.sum()),
            current=int(cur_support.sum()),
            current_eligible=int((cur_support & eligible).sum()),
        )
        if prev is not None:
            exact, match, sx, sy = support(target, prev)
            dep = prev["depth"]
            dd = dep[sy, sx]
            dx0 = np.clip(sx - 1, 0, W - 1)
            dx1 = np.clip(sx + 1, 0, W - 1)
            dy0 = np.clip(sy - 1, 0, H - 1)
            dy1 = np.clip(sy + 1, 0, H - 1)
            neigh = [dep[sy, dx0], dep[sy, dx1], dep[dy0, sx], dep[dy1, sx]]
            connected = (
                match & (sx > 0) & (sx < W - 1) & (sy > 0) & (sy < H - 1) & (dd < 850)
            )
            for d in neigh:
                connected &= (d > 0) & (abs(d - dd) <= np.maximum(0.12, dd * 0.018))
            pts = [
                prev["cam"][16:19] + ray(prev["cam"], a, b) * depth[:, None]
                for a, b, depth in [
                    (dx0, sy, neigh[0]),
                    (dx1, sy, neigh[1]),
                    (sx, dy0, neigh[2]),
                    (sx, dy1, neigh[3]),
                ]
            ]
            normal = np.cross(pts[1] - pts[0], pts[3] - pts[2])
            normal /= np.maximum(np.linalg.norm(normal, axis=1, keepdims=True), 1e-8)
            sp = prev["cam"][16:19] + ray(prev["cam"], sx, sy) * dd[:, None]
            flip = (normal * (prev["cam"][16:19] - sp)).sum(1) < 0
            normal[flip] *= -1
            gnorm = prev["receiver"][sy, sx, :3]
            nl = np.linalg.norm(gnorm, axis=1)
            normal_match = (
                connected
                & (nl >= 0.707)
                & (abs((gnorm * normal).sum(1) / np.maximum(nl, 1e-6)) >= 0.55)
            )
            xx, yy, cz, on = proj(f["cam"], sp)
            d = f["receiver"][yy, xx, 3]
            agreement = (
                normal_match
                & on
                & (d > 0)
                & (abs(d - cz) <= np.maximum(0.18, cz * 0.01))
            )
            refl = r.copy()
            refl[:, 1] *= -1
            refl /= norm[:, None]
            front = (refl * normal).sum(1) < -0.03
            valid = agreement & front & eligible
            all_prior = np.zeros(len(x), bool)
            for old in history:
                all_prior |= support(target, old)[1]
            row.update(
                prev_exact=int(exact.sum()),
                prev_match=int(match.sum()),
                prior_any=int(all_prior.sum()),
                connected=int(connected.sum()),
                normal_match=int(normal_match.sum()),
                agreement=int(agreement.sum()),
                front=int((agreement & front).sum()),
                eligible_final=int(valid.sum()),
                two_sided_final=int((agreement & eligible).sum()),
                prior_eligible=int((all_prior & eligible).sum()),
                source_front=int((connected & front).sum()),
            )
        rows.append(row)
        print(ds, row, flush=True)
        history.append(f)
        prev = f
        if len(history) > 32:
            history.pop(0)
    return rows


if __name__ == "__main__":
    result = {ds: audit(ds) for ds in ("captured", "synthetic")}
    (OUT / "audit.json").write_text(json.dumps(result, indent=2))
