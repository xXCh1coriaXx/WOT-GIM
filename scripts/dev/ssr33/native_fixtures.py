"""Native G-buffer projection evaluation on existing offline SSR fixtures.

The observed source geometry and HDR radiance are captured independently of the
planar reference. The latter is loaded only by the scoring function.
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import time

import numpy as np

import run

ROOT = run.ROOT / "diagnosis"
OBS = ROOT / "native_observations"
OBS.mkdir(parents=True, exist_ok=True)
W, H = run.W, run.H
OBSERVATION = np.dtype(
    [("depth", "<f4"), ("normal", "<u4"), ("hdr", "<u4"), ("valid", "<u4")]
)


def rays(camera, x, y):
    uv = (np.stack((x, y), -1) + 0.5) / (W, H) - camera[20:22]
    a, b, c, d = camera[:16].reshape(4, 4)[:, :3]
    u, v = uv[:, 0, None], uv[:, 1, None]
    return (a + (b - a) * v) * (1 - u) + (c + (d - c) * v) * u


def extract_native():
    """Read the native opaque depth and preceding-render color source producer.

    RenderDoc operates on stored captures. No game client is launched.
    """
    import export

    inventory = json.loads((run.V3 / "inventory.json").read_text())
    for item in inventory:
        n = item["frame"]
        dest = ROOT / "full_source" / str(n)
        dest.mkdir(parents=True, exist_ok=True)
        if (dest / "meta.json").exists():
            continue
        fixture = run.V3 / "captures" / str(n)
        passes = json.loads((fixture / "passes.json").read_text())
        metadata = json.loads((fixture / "fixture_meta.json").read_text())
        trace = metadata["events"]["trace"]["event"]
        resolve = metadata["events"]["resolve"]["event"]
        prior_reader = next(
            d
            for d in reversed(passes["draws"])
            if d["event"] < trace
            and any(b[1] == "g_hierarchicalZMap" for b in d["bindings"])
        )
        depth_id = next(
            b[2] for b in prior_reader["bindings"] if b[1] == "g_hierarchicalZMap"
        )
        color_id = next(
            t["id"]
            for t in metadata["events"]["resolve"]["stages"]["ps"]["textures"]
            if t["name"] == "colors"
        )
        producer = next(
            d
            for d in passes["draws"]
            if d["event"] > resolve and color_id in d["outputs"]
        )
        full_color = producer["bindings"][0][2]
        shots = [
            ["full_depth", trace, depth_id, 0],
            ["full_color", producer["event"], full_color, 0],
        ]
        start = time.perf_counter()
        info = export.ask(
            Path(item["capture"]), "water_path", out_dir=str(dest), shots=shots
        )
        info["elapsed_seconds"] = time.perf_counter() - start
        (dest / "meta.json").write_text(json.dumps(info, indent=2))
        print(n, info, flush=True)


def pack_hdr(rgb):
    # Positive half floats share their exponent with R11G11B10.
    bits = np.maximum(rgb, 0).astype(np.float16).view(np.uint16).astype(np.uint32)
    return (
        (bits[..., 0] >> 4) | ((bits[..., 1] >> 4) << 11) | ((bits[..., 2] >> 5) << 22)
    )


def native_observation(dataset, job, front):
    n = int(job[0])
    frame = run.load_frame(dataset, job)
    folder = OBS / dataset
    folder.mkdir(exist_ok=True)
    label = "front" if front else "base"
    full = folder / f"{n}-{label}.bin"
    geometry = folder / f"{n}-{label}-geometry.bin"
    if full.exists() and geometry.exists():
        return full, geometry
    obs = np.empty((H * 2, W * 2), OBSERVATION)
    if dataset == "captured":
        capture = ROOT / "full_source" / str(n)
        depth = run.load(capture / "full_depth.bin", (H * 2, W * 2), np.float32)
        obs["depth"] = depth * frame["far"]
        obs["hdr"] = run.load(capture / "full_color.bin", (H * 2, W * 2), np.uint32)
        original = run.V3 / "captures" / str(n)
        normal_path = run.ssrio.manifest(original)["gb1"].split()[0]
        obs["normal"] = run.load(original / normal_path, (H * 2, W * 2), np.uint32)
        signed = run.load(job[3], (H, W), np.float32)
        positive = (depth > 0) & (depth < 0.9999)
    else:
        main = run.load(
            run.V3 / f"synthetic/renders/{n}_main.bin",
            (H * 2, W * 2, 4),
            np.float16,
        ).astype(np.float32)
        obs["depth"] = main[..., 3]
        obs["hdr"] = pack_hdr(main[..., :3] * np.array([4.9, 5.05, 5.99], np.float32))
        obs["normal"] = 0x00808080
        signed = frame["receiver"][..., 3]
        positive = obs["depth"] > 0
    water = np.repeat(np.repeat(signed < 0, 2, axis=0), 2, axis=1)
    valid = positive & ~water
    if front:
        params = np.fromfile(
            run.ROOT / "cache-material-inputs" / dataset / str(n) / "params.bin",
            np.float32,
        )
        water_level, plane_valid = params[-4:-2]
        if plane_valid:
            y, x = np.where(water)
            ray = rays(frame["cam"], (x - 0.5) / 2, (y - 0.5) / 2)
            depth = obs["depth"][y, x]
            t = (water_level - frame["cam"][17]) / np.where(
                abs(ray[:, 1]) > 1e-7, ray[:, 1], np.nan
            )
            foreground = (
                positive[y, x] & (t > 0) & (depth < t - np.maximum(0.1, t * 0.003))
            )
            valid[y[foreground], x[foreground]] = True
    obs["valid"] = valid
    obs.tofile(full)
    # The current capture's later HDR output must never be supplied to the
    # current-geometry path. Its color observation belongs to the next frame.
    obs["hdr"] = 0
    obs.tofile(geometry)
    return full, geometry


def prepare(dataset, jobs, front, disabled, hybrid=False):
    previous = None
    paths = []
    variant = "front" if front else "base"
    if hybrid:
        variant += "-ring"
    if disabled:
        variant += "-disabled"
    for job in jobs:
        n = int(job[0])
        folder = ROOT / "repro-inputs" / variant / dataset / str(n)
        folder.mkdir(parents=True, exist_ok=True)
        old = run.ROOT / "cache-material-inputs" / dataset / str(n)
        if not (folder / "inputs.bin").exists():
            os.link(old / "inputs.bin", folder / "inputs.bin")
        full, geometry = native_observation(dataset, job, front)
        for label, src in (
            ("new-native.bin", geometry),
            ("old-native.bin", previous or geometry),
        ):
            if not (folder / label).exists():
                os.link(src, folder / label)
        params = bytearray((old / "params.bin").read_bytes())
        if disabled:
            params[324:328] = (3).to_bytes(4, "little")
        params.extend(np.fromfile(job[6], np.float32)[80:96].tobytes())
        if hybrid:
            snapshot = folder / "snapshot.bin"
            if not snapshot.exists():
                os.link(full, snapshot)
            ready = len(paths) >= 2
            params.extend(
                (paths[-2] / "params.bin").read_bytes()[:160] if ready else bytes(160)
            )
            params.extend(int(ready).to_bytes(16, "little"))
        (folder / "params.bin").write_bytes(params)
        paths.append(folder)
        previous = full
    return paths


def run_projection(dataset, variant, label, front, disabled):
    groups = {}
    for job in run.jobs(dataset):
        groups.setdefault(run.group(dataset, int(job[0])), []).append(job)
    output = ROOT / label / dataset
    output.mkdir(parents=True, exist_ok=True)
    rows = []
    for jobs in groups.values():
        paths = prepare(dataset, jobs, front, disabled, variant == "hybrid")
        shader = (
            run.SOURCE
            / {
                "strict": "native-projection.hlsl",
                "motion": "native-projection-motion.hlsl",
                "paired": "native-paired.hlsl",
                "patch": "native-patch.hlsl",
                "hybrid": "native-hybrid.hlsl",
            }[variant]
        )
        exe = "hybrid.exe" if variant == "hybrid" else "cache-material.exe"
        proc = subprocess.run(
            [run.ROOT / exe, shader, output, *paths],
            capture_output=True,
            text=True,
        )
        print(proc.stderr, flush=True)
        proc.check_returncode()
        timing = {int(r["frame"]): r for r in map(json.loads, proc.stdout.splitlines())}
        for job in jobs:
            frame = run.load_frame(dataset, job)
            row = run.evaluate(dataset, frame, output / job[0])
            row.update(timing[frame["n"]])
            row["frame"] = frame["n"]
            rows.append(row)
            print(row, flush=True)
        (output / "metrics.json").write_text(json.dumps(rows, indent=2))
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--extract", action="store_true")
    parser.add_argument(
        "--dataset", choices=("captured", "synthetic"), default="captured"
    )
    parser.add_argument(
        "--variant",
        choices=("strict", "motion", "patch", "paired", "hybrid"),
        default="strict",
    )
    parser.add_argument("--label", default="repro-native")
    parser.add_argument("--front", action="store_true")
    parser.add_argument("--disabled", action="store_true")
    args = parser.parse_args()
    if args.extract:
        extract_native()
    else:
        run_projection(
            args.dataset, args.variant, args.label, args.front, args.disabled
        )
