"""Run frozen observations on isolated D3D11 device; planar inputs enter scoring only."""

from pathlib import Path
import argparse
import json
import shlex
import subprocess
import sys
import numpy as np
from PIL import Image

SOURCE = Path(__file__).resolve().parent
WORKTREE = SOURCE.parents[2]
ROOT = WORKTREE / "scratch/ssr33"
ROOT.mkdir(parents=True, exist_ok=True)
OLD = WORKTREE.parent / "wot-unified-v1/scratch/ssr31"
V3 = OLD.parent / "ssr3"
sys.path.insert(0, str(WORKTREE.parent / "ssr-v2/scripts"))
import ssrio

W, H = 1280, 720
SHAPE = H, W, 4


def load(p, shape, dtype):
    return np.fromfile(p, dtype).reshape(shape)


def group(ds, n):
    if ds == "synthetic":
        return 0
    if 7631 <= n <= 7638:
        return 7631
    if 14182 <= n <= 14189:
        return 14182
    return n


def jobs(ds):
    return [
        shlex.split(line)
        for line in (OLD / "planar" / ds / "full.txt").read_text().splitlines()
    ]


def camera(v, f):
    return np.concatenate(
        [v[144:160], v[260:263], v[280:281], f[12:14], v[[112, 117]], v[:16]]
    ).astype(np.float32)


def load_frame(ds, job):
    n, s, h, z, ref, env, c, f, *gain = job
    n = int(n)
    v = np.fromfile(c, np.float32)
    f = np.fromfile(f, np.float32)
    signed = load(z, (H, W), np.float32)
    depth = np.where((signed > 0) & (signed < 0.9999), signed * v[280], 0)
    if ds == "synthetic":
        main = load(
            V3 / f"synthetic/renders/{n}_main.bin", (H * 2, W * 2, 4), np.float16
        )[1::2, 1::2]
        depth = np.where(signed > 0, main[..., 3], 0).astype(np.float32)
        normal = np.zeros((H, W, 3), np.float32)
        fx = V3 / f"synthetic/fixtures/{n}"
    else:
        fx = V3 / f"fixtures/cold/{n}"
        normal = ssrio.texture(fx, "gb1")[1::2, 1::2, 2::-1] * 2 - 1
    receiver = np.zeros(SHAPE, np.float32)
    receiver[:, :, :3] = normal
    receiver[:, :, 3] = np.where(signed < 0.9999, signed * v[280], 0)
    source = np.zeros(SHAPE, np.float32)
    source[:, :, :3] = ssrio.texture(fx, "color")[:, :, :3]
    environment = np.zeros(SHAPE, np.float32)
    environment[:, :, :3] = ssrio._r11g11b10(load(env, (H, W), np.uint32))
    if ds == "captured":
        environment[:, :, 3] = ssrio.texture(fx, "gb0")[1::2, 1::2, 1]
    return dict(
        n=n,
        job=job,
        cam=camera(v, f),
        depth=depth,
        source=source,
        receiver=receiver,
        far=v[280],
        hit=load(h, SHAPE, np.float16).astype(np.float32),
        resolved=load(s, SHAPE, np.float16).astype(np.float32),
        environment=environment,
    )


def pack(frame, prev, index, mode, age, directory, variant="cache-material"):
    directory.mkdir(parents=True, exist_ok=True)
    source = frame["source"]
    if prev is not None:
        source[:, :, 3] = prev["depth"]
    else:
        source[:, :, 3] = 0
    with (directory / "inputs.bin").open("wb") as file:
        for array in (
            source,
            frame["hit"],
            frame["resolved"],
            frame["receiver"],
            frame["environment"],
        ):
            array.tofile(file)
    with (directory / "params.bin").open("wb") as file:
        frame["cam"].tofile(file)
        (prev["cam"] if prev is not None else frame["cam"]).tofile(file)
        np.array([index, mode, age, int(prev is not None)], np.uint32).tofile(file)
        if variant in ("cache-project", "cache-material", "cache-fine"):
            y, x = np.where(frame["receiver"][..., 3] < 0)
            cam = frame["cam"]
            corn = cam[:16].reshape(4, 4)[:, 1]
            u = (x + 0.5) / W - cam[20]
            t = (y + 0.5) / H - cam[21]
            rayY = (corn[0] + (corn[1] - corn[0]) * t) * (1 - u) + (
                corn[2] + (corn[3] - corn[2]) * t
            ) * u
            levels = cam[17] - rayY * frame["receiver"][y, x, 3]
            level = float(np.median(levels)) if len(levels) else 0
            valid = bool(len(levels) and np.quantile(abs(levels - level), 0.9) < 0.25)
            np.array([level, int(valid), 0, 0], np.float32).tofile(file)


def image(path, rgb, mask):
    Image.fromarray(ssrio.to_png(np.where(mask[..., None], rgb, 0.018))).save(path)


def evaluate(ds, frame, out):
    n = frame["n"]
    job = frame["job"]
    hit = load(out / "hits.bin", SHAPE, np.float32)
    rgb = load(out / "composite.bin", SHAPE, np.float32)
    r = frame["resolved"]
    water = frame["receiver"][..., 3] < 0
    direct = (frame["hit"][..., 3] > 0.01) & (frame["hit"][..., 2] != 0)
    got = hit[..., 3] > 0
    ref = load(job[4], (H * 2, W * 2, 4), np.float16)[1::2, 1::2].astype(np.float32)
    missing = water & (r[..., 3] < 1)
    required = missing & (ref[..., 3] > -frame["receiver"][..., 3]) & (ref[..., 3] > 0)
    correct = (
        required
        & got
        & (abs(hit[..., 3] - ref[..., 3]) <= np.maximum(0.2, ref[..., 3] * 0.015))
    )
    planar = load(
        OLD / "planar" / ds / "full" / f"{n}_combined.bin", SHAPE, np.float16
    ).astype(np.float32)[..., :3]
    e = frame["environment"][..., :3]
    alpha = r[..., 3:4]
    baseline = r[..., :3] * alpha + e * (1 - alpha)
    stockroot = (
        V3 / "runs/stock" / str(group(ds, n))
        if ds == "captured"
        else V3 / "synthetic/runs/stock"
    )
    stock = load(stockroot / f"{n}_res.bin", SHAPE, np.float16).astype(np.float32)
    stock = stock[..., :3] * stock[..., 3:] + e * (1 - stock[..., 3:])
    protected = r[..., 3] >= 1
    non_target = ~water & (~got)
    row = dict(
        frame=n,
        dataset=ds,
        required=int(required.sum()),
        covered=int((got & required).sum()),
        correct=int(correct.sum()),
        false_empty=int((got & missing & ~required).sum()),
        solid_hits=int((got & ~water).sum()),
        opaque_changed=int((got & protected).sum()),
        direct_weight_count=int(direct.sum()),
        alpha_changed=int((rgb[..., 3] != r[..., 3]).sum()),
        protected=int(protected.sum()),
        peak_protected_rgb_error=float(
            abs(rgb[protected, :3] - baseline[protected]).max(initial=0)
        ),
        peak_non_target_rgb_error=float(
            abs(rgb[non_target, :3] - baseline[non_target]).max(initial=0)
        ),
        planar_rgb_mae=float(abs(rgb[required, :3] - planar[required]).mean())
        if required.any()
        else None,
        v31_rgb_mae=float(abs(baseline[required] - planar[required]).mean())
        if required.any()
        else None,
        stock_rgb_mae=float(abs(stock[required] - planar[required]).mean())
        if required.any()
        else None,
        hit_rgb_mae=float(
            abs(
                hit[correct, :3] - ref[correct, :3] * np.array(job[8:], np.float32)
            ).mean()
        )
        if correct.any()
        else None,
        rays=int(load(out / "args.bin", (4,), np.uint32)[3]),
    )
    for name, color in (
        ("candidate", rgb[..., :3]),
        ("baseline", baseline),
        ("reference", planar),
        ("stock", stock),
    ):
        image(out / f"{name}.png", color, water)
    categories = np.zeros((H, W, 3), np.uint8)
    categories[required] = [220, 60, 44]
    categories[required & got] = [255, 160, 40]
    categories[correct] = [35, 190, 115]
    categories[got & missing & ~required] = [220, 40, 220]
    Image.fromarray(categories).save(out / "depth.png")
    return row


def run(ds, mode, limit=None, select=None, variant="cache-material"):
    rows = []
    out = ROOT / (f"mode{mode}" if variant == "cache" else f"{variant}-mode{mode}") / ds
    out.mkdir(parents=True, exist_ok=True)
    all_jobs = jobs(ds)[:limit]
    groups = {}
    for job in all_jobs:
        n = int(job[0])
        g = group(ds, n)
        if select is None or g == select:
            groups.setdefault(g, []).append(job)
    for g, sequence in groups.items():
        prev = None
        paths = []
        for index, job in enumerate(sequence, 1):
            fr = load_frame(ds, job)
            folder = (
                ROOT
                / ("inputs" if variant == "cache" else f"{variant}-inputs")
                / ds
                / str(fr["n"])
            )
            pack(fr, prev, index, mode, 32 if ds == "synthetic" else 2, folder, variant)
            prev = fr
            paths.append(folder)
        proc = subprocess.run(
            [
                ROOT
                / (
                    "cache-material.exe"
                    if variant in ("cache-material", "cache-fine")
                    else f"{variant}.exe"
                ),
                (SOURCE if variant in ("cache-material", "cache-fine") else ROOT)
                / f"{variant}.hlsl",
                out,
                *paths,
            ],
            capture_output=True,
            text=True,
        )
        print(proc.stderr, flush=True)
        if proc.returncode:
            raise RuntimeError(proc.stdout + proc.stderr)
        timing = {int(r["frame"]): r for r in map(json.loads, proc.stdout.splitlines())}
        for job, folder in zip(sequence, paths):
            fr = load_frame(ds, job)
            row = evaluate(ds, fr, out / str(fr["n"]))
            row.update(timing[fr["n"]])
            row["frame"] = fr["n"]
            rows.append(row)
            print(row, flush=True)
        (out / "metrics.json").write_text(json.dumps(rows, indent=2))
    return rows


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("dataset", choices=["captured", "synthetic"])
    p.add_argument("mode", type=int, choices=[0, 1, 2, 3])
    p.add_argument("--limit", type=int)
    p.add_argument("--group", type=int)
    p.add_argument("--variant", default="cache-material")
    args = p.parse_args()
    run(args.dataset, args.mode, args.limit, args.group, args.variant)
