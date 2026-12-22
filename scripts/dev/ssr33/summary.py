import json
import numpy as np
import run

ROOT = run.ROOT
phases = json.loads((run.V3 / "synthetic/sequence.json").read_text())


def stats(rows):
    required = sum(x["required"] for x in rows)

    def weighted(key):
        good = [x for x in rows if x.get(key) is not None and x["required"]]
        return sum(x[key] * x["required"] for x in good) / max(
            1, sum(x["required"] for x in good)
        )

    correct = sum(x["correct"] for x in rows)
    return dict(
        frames=len(rows),
        required=required,
        covered=sum(x["covered"] for x in rows),
        correct=correct,
        correct_pct=100 * correct / max(1, required),
        false_empty=sum(x["false_empty"] for x in rows),
        solid_hits=sum(x["solid_hits"] for x in rows),
        opaque_changed=sum(x["opaque_changed"] for x in rows),
        alpha_changed=sum(x["alpha_changed"] for x in rows),
        protected=max(x["peak_protected_rgb_error"] for x in rows),
        non_target=max(x["peak_non_target_rgb_error"] for x in rows),
        rgb_mae=weighted("planar_rgb_mae"),
        v31_mae=weighted("v31_rgb_mae"),
        stock_mae=weighted("stock_rgb_mae"),
        local_usage_peak=max(x["local_usage"] for x in rows),
        stages={
            k: dict(
                p50=float(np.median([x[k] for x in rows])),
                p95=float(np.quantile([x[k] for x in rows], 0.95)),
                max=max(x[k] for x in rows),
            )
            for k in rows[0]
            if k.endswith("_ms")
        },
    )


def motion(mode):
    rows = []
    prev = None
    for j in run.jobs("synthetic"):
        n = int(j[0])
        f = run.load_frame("synthetic", j)
        p = mode / "synthetic" / str(n) / "composite.bin"
        if not p.exists():
            break
        ref = run.load(j[4], (run.H * 2, run.W * 2, 4), np.float16)[
            1::2, 1::2, 3
        ].astype(np.float32)
        planar = run.load(
            run.OLD / "planar/synthetic/full" / f"{n}_combined.bin",
            run.SHAPE,
            np.float16,
        )[..., :3].astype(np.float32)
        rgb = run.load(p, run.SHAPE, np.float32)[..., :3]
        alpha = f["resolved"][..., 3:4]
        base = f["resolved"][..., :3] * alpha + f["environment"][..., :3] * (1 - alpha)
        errors = np.stack((rgb - planar, base - planar))
        mask = (
            (f["receiver"][..., 3] < 0)
            & (ref > -f["receiver"][..., 3])
            & (alpha[..., 0] < 1)
        )
        cam = f["cam"]
        if prev is not None:
            y, x = np.where(mask)
            u = (x + 0.5) / run.W - cam[20]
            t = (y + 0.5) / run.H - cam[21]
            corners = cam[:16].reshape(4, 4)[:, :3]
            ray = (corners[0] + (corners[1] - corners[0]) * t[:, None]) * (
                1 - u[:, None]
            ) + (corners[2] + (corners[3] - corners[2]) * t[:, None]) * u[:, None]
            world = ray * ref[y, x, None] + cam[16:19]
            old = prev["cam"]
            q = world @ old[24:].reshape(4, 4)[:3, :3] + old[24:].reshape(4, 4)[3, :3]
            z = q[:, 2]
            uv = (
                q[:, :2] / np.maximum(z[:, None], 1e-5) * old[22:24] * [0.5, -0.5]
                + 0.5
                + old[20:22]
            )
            vis = (z > 0) & (uv >= 0).all(1) & (uv < 1).all(1)
            px = np.clip((uv[:, 0] * run.W).astype(int), 0, run.W - 1)
            py = np.clip((uv[:, 1] * run.H).astype(int), 0, run.H - 1)
            matched = (
                vis
                & prev["mask"][py, px]
                & (abs(prev["ref"][py, px] - z) < np.maximum(0.3, z * 0.012))
            )
            diff = abs(
                errors[:, y[matched], x[matched]]
                - prev["errors"][:, py[matched], px[matched]]
            )
            rows.append(
                dict(
                    frame=n,
                    phase=phases[n]["phase"],
                    aligned=int(matched.sum()),
                    candidate=float(diff[0].mean()) if matched.any() else None,
                    v31=float(diff[1].mean()) if matched.any() else None,
                )
            )
        prev = dict(cam=cam, mask=mask, ref=ref, errors=errors)
    return rows


def main():
    report = {}
    for mode in sorted(ROOT.glob("*mode*")):
        if not mode.is_dir():
            continue
        output = {}
        for ds, n in (("captured", 26), ("synthetic", 64)):
            path = mode / ds / "metrics.json"
            if not path.exists():
                continue
            rows = json.loads(path.read_text())
            if len(rows) != n:
                continue
            summary = stats(rows)
            if ds == "synthetic":
                summary["phases"] = {
                    phase: stats(
                        [x for x in rows if phases[x["frame"]]["phase"] == phase]
                    )
                    for phase in sorted(set(p["phase"] for p in phases))
                }
                if mode.name in (
                    "cache-project-mode0",
                    "cache-project-mode1",
                    "cache-project-mode2",
                    "cache-material-mode2",
                ):
                    temporal = motion(mode)
                    (mode / "motion.json").write_text(json.dumps(temporal, indent=2))
                    summary["aligned_temporal"] = {
                        phase: {
                            k: np.average(
                                [
                                    r[k]
                                    for r in temporal
                                    if r["phase"] == phase and r["aligned"]
                                ],
                                weights=[
                                    r["aligned"]
                                    for r in temporal
                                    if r["phase"] == phase and r["aligned"]
                                ],
                            )
                            for k in ("candidate", "v31")
                        }
                        for phase in sorted(set(r["phase"] for r in temporal))
                    }
            output[ds] = summary
        if output:
            report[mode.name] = output
    (ROOT / "summary.json").write_text(json.dumps(report, indent=2))
    for mode, sets in report.items():
        for ds, s in sets.items():
            print(
                mode,
                ds,
                round(s["correct_pct"], 2),
                s["false_empty"],
                round(s["rgb_mae"], 4),
                round(s["stages"]["total_ms"]["p50"], 3),
                round(s["stages"]["total_ms"]["p95"], 3),
                s["local_usage_peak"],
            )


if __name__ == "__main__":
    main()
