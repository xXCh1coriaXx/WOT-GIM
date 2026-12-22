"""Audit post-transform positions and matched visible radiance for two stored draws."""

import json
import numpy as np
import run

ROOT = run.ROOT
job = next(j for j in run.jobs("captured") if int(j[0]) == 7631)
frame = run.load_frame("captured", job)
nextFrame = run.load_frame(
    "captured", next(j for j in run.jobs("captured") if int(j[0]) == 7632)
)
v = np.fromfile(job[6], np.float32)
view = v[:16].reshape(4, 4).astype(np.float64)
projection = v[112:128].reshape(4, 4).astype(np.float64)
combined = view @ projection
rows = []
for draw in json.loads((ROOT / "draw-probe.json").read_text())["draws"]:
    event = draw["event"]
    verts = np.fromfile(ROOT / f"draw-{event}-postvs.bin", np.float32).reshape(
        -1, draw["vertex_stride"] // 4
    )
    indices = np.fromfile(ROOT / f"draw-{event}-index.bin", np.uint16).reshape(-1, 3)
    assert indices.max() < len(verts)
    clip = verts[:, :4].astype(np.float64)
    world_h = clip @ np.linalg.inv(combined)
    world = world_h[:, :3] / world_h[:, 3:4]
    reproj = np.concatenate((world, np.ones((len(world), 1))), axis=1) @ combined
    ndc = clip[:, :2] / clip[:, 3:4]
    uv = ndc * [0.5, -0.5] + 0.5
    positive = (clip[:, 3] > 0.1) & np.isfinite(uv).all(1) & np.isfinite(world).all(1)
    visible = positive & (uv >= 0).all(1) & (uv < 1).all(1)
    x = np.clip((uv[:, 0] * run.W).astype(int), 0, run.W - 1)
    y = np.clip((uv[:, 1] * run.H).astype(int), 0, run.H - 1)
    match = np.zeros(len(verts), bool)
    radiance = np.zeros((len(verts), 3), np.float32)
    for dx, dy in [
        (0, 0),
        (-1, 0),
        (1, 0),
        (0, -1),
        (0, 1),
        (-2, 0),
        (2, 0),
        (0, -2),
        (0, 2),
    ]:
        sx = np.clip(x + dx, 0, run.W - 1)
        sy = np.clip(y + dy, 0, run.H - 1)
        z = frame["depth"][sy, sx]
        ok = (
            visible
            & (z > 0)
            & (abs(z - clip[:, 3]) <= np.maximum(0.2, clip[:, 3] * 0.015))
        )
        radiance[ok & ~match] = nextFrame["source"][
            sy[ok & ~match], sx[ok & ~match], :3
        ]
        match |= ok
    used = np.unique(indices)
    row = dict(
        event=event,
        vertices=len(verts),
        indexed_vertices=len(used),
        triangles=len(indices),
        depth_matched_used=int(match[used].sum()),
        on_screen_used=int(visible[used].sum()),
        all_vertices_matched_triangles=int(match[indices].all(1).sum()),
        projected_world_bounds=[
            world[used].min(0).tolist(),
            world[used].max(0).tolist(),
        ],
        max_ndc_roundtrip=float(np.max(abs(reproj[:, :2] / reproj[:, 3:4] - ndc))),
    )
    rows.append(row)
    # This geometry/radiance audit is not passed to any cache candidate.
    np.savez_compressed(
        ROOT / f"draw-{event}-audit.npz",
        world=world.astype(np.float32),
        indices=indices,
        observed=match,
        radiance=radiance,
    )
(ROOT / "draw-world-audit.json").write_text(json.dumps(rows, indent=2))
print(rows)
