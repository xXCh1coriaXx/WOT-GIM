"""Two-frame general-material SM5 ray fixture with analytical source plane."""

import subprocess
import numpy as np
import run

R = run.ROOT
H, W = run.H, run.W


def prepare(mode, variant):
    # Identity world-view, camera looking +Z; one source plane at x=5 m.
    cam = np.array(
        [
            -1,
            1,
            1,
            0,
            -1,
            -1,
            1,
            0,
            1,
            1,
            1,
            0,
            1,
            -1,
            1,
            0,
            0,
            0,
            0,
            100,
            0,
            0,
            1,
            1,
            *np.eye(4, dtype=np.float32).ravel(),
        ],
        np.float32,
    )
    y, x = np.indices((H, W), dtype=np.float32)
    rx = 2 * (x + 0.5) / W - 1
    z = np.where(rx > 0.05, 5 / np.maximum(rx, 0.0001), 0)
    receiver = np.zeros((H, W, 4), np.float32)
    receiver[:, :, 3] = z
    receiver[:, :, 0] = -1
    source = np.zeros_like(receiver)
    source[:, :, :3] = [0.8, 0.2, 0.1]
    source[:, :, 3] = z
    hits = np.zeros_like(receiver)
    resolved = np.zeros_like(receiver)
    environment = np.zeros_like(receiver)
    environment[:, :, :3] = [0.1, 0.1, 0.1]
    environment[:, :, 3] = 1
    dirs = []
    for i in range(2):
        current = receiver.copy()
        if i == 1:
            # +Z incident ray reflects to +X and intersects the x=5 plane.
            region = (slice(H // 2 - 20, H // 2 + 20), slice(W // 2 - 20, W // 2 + 20))
            vr = np.stack((rx, 1 - 2 * (y + 0.5) / H, np.ones_like(rx)), axis=-1)
            vr /= np.linalg.norm(vr, axis=-1, keepdims=True)
            desired = np.array([1, 0, 0], np.float32)
            normals = desired - vr
            normals /= np.maximum(np.linalg.norm(normals, axis=-1, keepdims=True), 1e-8)
            current[region][:, :, :3] = normals[region]
            current[region][:, :, 3] = 10
            hits[region] = [0, 0, 1, 0]
            current[H // 2, W // 2 + 1] = [2**-0.5, 0, -(2**-0.5), 10]
            hits[H // 2, W // 2 + 1] = [0.75, 0.5, 0.5, 1]
            resolved[H // 2, W // 2 + 1] = [0.4, 0.7, 0.2, 1]
        d = R / "solid-input" / str(mode) / str(i)
        d.mkdir(parents=True, exist_ok=True)
        with (d / "inputs.bin").open("wb") as f:
            for a in (source, hits, resolved, current, environment):
                a.tofile(f)
        with (d / "params.bin").open("wb") as f:
            cam.tofile(f)
            cam.tofile(f)
            np.array([i + 1, mode, 32, i], np.uint32).tofile(f)
            np.zeros(4, np.float32).tofile(f)
        dirs.append(d)
    return dirs


def main():
    for mode in (1, 3):
        variant = "cache-material"
        dirs = prepare(mode, variant)
        out = R / "solid-output" / str(mode)
        p = subprocess.run(
            [R / f"{variant}.exe", run.SOURCE / f"{variant}.hlsl", out, *dirs],
            capture_output=True,
            text=True,
            check=True,
        )
        print(p.stderr, p.stdout)
        got = run.load(out / "1/hits.bin", (H, W, 4), np.float32)
        rgb = run.load(out / "1/composite.bin", (H, W, 4), np.float32)
        sample = got[H // 2, W // 2]
        protected = rgb[H // 2, W // 2 + 1]
        assert np.array_equal(protected, np.array([0.4, 0.7, 0.2, 1], np.float32))
        if mode == 1:
            yy, xx = np.where(got[..., 3] > 0)
            assert len(xx) > 0, "no analytical solid intersections"
            rx = 2 * (xx + 0.5) / W - 1
            ry = 1 - 2 * (yy + 0.5) / H
            expected = 10 + (5 - 10 * rx) / np.sqrt(1 + rx * rx + ry * ry)
            error = abs(got[yy, xx, 3] - expected)
            assert float(error.max()) < 0.2, error.max()
            assert np.allclose(got[yy, xx, :3], [0.8, 0.2, 0.1])
            print(
                "analytical solid hits", len(xx), "max depth error", float(error.max())
            )
        else:
            assert not np.any(got), sample
        print("mode", mode, "sample", sample.tolist(), "protected", protected.tolist())


if __name__ == "__main__":
    main()
