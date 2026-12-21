"""Score frozen candidates after rendering. No reference data reaches the GPU."""

import json
import numpy as np
from PIL import Image
import run
from native_fixtures import ROOT, OBS, OBSERVATION, rays, W, H
from native_audit import proj

labels = ("native-union-no-front", "native-union-motion", "patch", "paired", "ring")


def classify():
    out = []
    prev = None
    for job in run.jobs("captured"):
        f = run.load_frame("captured", job)
        n = f["n"]
        group = run.group("captured", n)
        depth = f["receiver"][..., 3]
        alpha = f["resolved"][..., 3]
        h = f["hit"]
        direct = (h[..., 3] > 0.01) & (h[..., 2] < 0) & (h[..., 2] > -0.9998)
        ref = run.load(job[4], (2 * H, 2 * W, 4), np.float16)[1::2, 1::2, 3].astype(
            float
        )
        required = (depth < 0) & (alpha < 1) & (ref > -depth)
        y, x = np.where(required)
        z = ref[y, x]
        cam = f["cam"]
        r = rays(cam, x, y)
        p = cam[16:19] + r * z[:, None]
        level = cam[17] - r[:, 1] * depth[y, x]
        p[:, 1] = 2 * level - p[:, 1]
        q = p @ cam[24:].reshape(4, 4)[:3, :3] + cam[24:].reshape(4, 4)[3, :3]
        uv = (
            q[:, :2] / np.maximum(0.0001, q[:, 2:]) * cam[22:24] * [0.5, -0.5]
            + 0.5
            + cam[20:22]
        )
        on = (q[:, 2] > 0.1) & (uv >= 0).all(1) & (uv < 1).all(1)
        ix, iy = np.clip((uv * [2 * W, 2 * H]).astype(int), 0, [2 * W - 1, 2 * H - 1]).T
        obs = np.memmap(
            OBS / "captured" / f"{n}-base.bin", OBSERVATION, "r", shape=(2 * H, 2 * W)
        )[iy, ix]
        valid = on & (obs["valid"] > 0)
        err = obs["depth"] - q[:, 2]
        tol = np.maximum(0.2, 0.015 * q[:, 2])
        bins = [
            ~on,
            on & ~valid,
            valid & (err < -tol),
            valid & (err > tol),
            valid & (abs(err) <= tol),
        ]
        row = dict(
            frame=n,
            group=group,
            required=len(x),
            offscreen=int(sum(~on)),
            masked=int(sum(on & ~valid)),
            nearer=int(sum(bins[2])),
            farther=int(sum(bins[3])),
            match=int(sum(bins[4])),
        )
        planar = run.load(
            run.OLD / "planar/captured/full" / f"{n}_combined.bin",
            run.SHAPE,
            np.float16,
        )[..., :3].astype(float)
        baseline = f["resolved"][..., :3] * alpha[..., None] + f["environment"][
            ..., :3
        ] * (1 - alpha[..., None])
        errors = {"v31": baseline - planar}
        if group != n:
            # Mirror point projected into previous virtual camera via ordinary view.
            p[:, 1] = 2 * level - p[:, 1]
            xx, yy, d, visible = proj(prev[0], p)
            aligned = (
                visible
                & prev[1][yy, xx]
                & (abs(prev[2][yy, xx] - d) <= np.maximum(0.2, 0.015 * d))
            )
            row["aligned"] = int(aligned.sum())
            row["v31_sum"] = float(
                abs(
                    errors["v31"][y, x][aligned] - prev[3]["v31"][yy, xx][aligned]
                ).sum()
                / 3
            )
        for label in labels:
            path = ROOT / label / "captured" / str(n)
            hit = run.load(path / "hits.bin", run.SHAPE, np.float32)[..., 3]
            got = hit[y, x] > 0
            delta = abs(hit[y, x] - z)
            ok = got & (delta <= np.maximum(0.2, 0.015 * z))
            empty = (depth < 0) & (alpha < 1) & ~required & (hit > 0)
            a = dict(
                correct=int(ok.sum()),
                missed_by_reason=[int((b & ~ok).sum()) for b in bins],
                miss=int((ok & ~direct[y, x]).sum()),
                zero=int((ok & (alpha[y, x] == 0)).sum()),
                depth_sum=float(delta[got].sum()),
                covered=int(got.sum()),
                empty=int(empty.sum()),
                empty_direct=int(
                    (
                        empty
                        & direct
                        & (
                            abs(hit + h[..., 2] * f["far"])
                            <= np.maximum(0.2, 0.015 * hit)
                        )
                    ).sum()
                ),
            )
            errors[label] = (
                run.load(path / "composite.bin", run.SHAPE, np.float32)[..., :3]
                - planar
            )
            if group != n:
                a["temporal_sum"] = float(
                    abs(
                        errors[label][y, x][aligned] - prev[3][label][yy, xx][aligned]
                    ).sum()
                    / 3
                )
            row[label] = a
        if n in (5342, 7635, 14185, 17011):
            variant = "patch" if n == group else "ring"
            changes = abs(errors[variant] - errors[labels[0]]).sum(2) * required
            tiles = changes.reshape(6, 120, 8, 160).sum((1, 3))
            yy, xx = np.unravel_index(tiles.argmax(), tiles.shape)
            box = (xx * 160, yy * 120, xx * 160 + 160, yy * 120 + 120)
            panel = Image.new("RGB", (160 * 7, 120))
            for i, (l, file) in enumerate(
                [
                    (labels[0], "stock"),
                    (labels[0], "baseline"),
                    (labels[0], "candidate"),
                    ("patch", "candidate"),
                    ("ring", "candidate"),
                    (labels[1], "candidate"),
                    ("patch", "reference"),
                ]
            ):
                panel.paste(
                    Image.open(ROOT / l / "captured" / str(n) / (file + ".png")).crop(
                        box
                    ),
                    (160 * i, 0),
                )
            panel.save(ROOT / "ring" / f"{n}.png")
        prev = cam, required, ref, errors
        out.append(row)
    (ROOT / "ring/audit.json").write_text(json.dumps(out, indent=2))


if __name__ == "__main__":
    classify()
