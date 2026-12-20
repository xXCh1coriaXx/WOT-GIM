"""Compare static captured probes and synthetic motion. Run after extract.py --export."""

import base64
import io
import os
import sys
from PIL import Image
from bench import build, probe, out, data_dir, json, np

variant = sys.argv[1].lstrip("-") if len(sys.argv) > 1 else "combined"
baseline_label = "Pre-overhaul" if os.environ.get("WOT_FOCUS_BASELINE_DIR") else "V1"
v1, current = build("v1", True), build("current", False, variant)
rows = json.loads((data_dir / "inventory.json").read_text())
frames = {}
for key, row in rows.items():
    if (data_dir / (key + ".size")).exists():
        grid = probe(key, row)
        legacy = probe(key, row, legacy=True)
        label = key.split("frame")[-1]
        assert label not in frames
        frames[label] = grid, legacy, row["tan"], (data_dir / (key + ".json")).exists()
assert frames


def run(fn, grid, tan, ms=0, repeat=1):
    result = np.zeros(9, "f")
    us = fn(grid.ctypes.data, tan, ms, repeat, result.ctypes.data)
    assert us > 0
    # Independent foreground/target bands can have a gap between them. The third
    # tile must cover it, so test the union of all three ranges in depth order.
    end = .251
    for near, far in sorted(zip(result[:6:2], result[1:6:2])):
        assert near <= end + .001, result
        end = max(end, far)
    assert end >= 599.999, result
    assert result[5] == 600 and np.all(result[1:6:2] > result[:6:2])
    assert result[8] + 0.1 >= result[:2].mean() and result[8] <= 3500
    return result, us


def projected(z, r, tan, vehicle_guard=False):
    tile = np.where((z >= r[0]) & (z <= r[1]), 0,
                    np.where((z >= r[2]) & (z <= r[3]), 1, 2))
    a, b = r[:6:2], r[1:6:2]
    guard = np.ones(3)
    if vehicle_guard and tan < .62:
        t = np.clip((tan - .45) / (.62 - .45), 0, 1)
        guard[:2] += .10 * (1 - t*t*(3-2*t)) * np.array([1, b[1] < 35])
    pitch = 2 * np.hypot((b - a) / 2, b * tan * 1.147 * guard) / np.array([6144, 3072, 3072])
    density = 2 * z * tan / 2560 / pitch[tile]
    return density


def image(grid, r, tan, vehicle_guard=False):
    z = np.where(grid[..., 0] >= .08, grid[..., 1], grid[..., 3])
    density = projected(z, r, tan, vehicle_guard)
    c = np.clip(density, 0, 1)
    rgb = np.stack([1 - c, c, 0.4 + c * 0.5], -1)
    rgb[(z == 0) | (z > 600)] = 0.06
    rgb[grid[..., 0] >= 0.08, 2] = 1
    buf = io.BytesIO()
    Image.fromarray((255 * rgb).astype("u1")).save(buf, format="PNG")
    return '<img src="data:image/png;base64,' + base64.b64encode(
        buf.getvalue()
    ).decode() + '">', density


def coverage(g, r, k, region=None):
    if region is not None:
        g = g[region]
    w, z = g[..., k], g[..., k + 1]
    return 100 * w[(z >= r[0]) & (z <= r[1])].sum() / max(0.0001, w.sum())


doc = [
    """<!doctype html><meta charset=utf-8><title>Sniper focus study</title>
<style>body{background:#101820;color:#dce7ec;font:15px system-ui;margin:3% auto;max-width:1100px}
td,th{padding:5px;text-align:right}tr:nth-child(even){background:#1b2935}img{width:192px}
a,b,h2{color:#74dfcf}.loss{color:#ff997a}table{width:100%}</style>
<h1>Adaptive sniper shadows</h1>Offline geometry proxies only · no rendered shadows or game FPS.
<p>Heatmap shows estimated shadow texels per screen pixel. Orange is coarse, cyan ≥1, blue added on tanks.
Dark cells are missing or beyond 600 m. Assumes 3× atlas, 2560×1440, sphere around slice midpoint.
Sharp coverage is % of all valid share in tile 0. Red marks losses. H = newly indexed holdout. Delta maps use gold for tanks, green for gains, red for losses and blue for shared coverage.
Caster test faces directly away from the sun. Synthetic masks represent targets, not object IDs.</p>
<h2>Captured depth and material flags</h2><table><tr><th>Frame<th>Baseline<th>Candidate<th>Scene %<th>Tank %<th>Density p10<th>Reach +m</tr>"""
]


def pair(a, b):
    return "<td" + (" class=loss" if b < a - 0.001 else "") + f">{a:.2f} → {b:.2f}"


timings = [[], []]
summary = []

for key, (g, old_grid, t, hold) in frames.items():
    inputs = (old_grid, old_grid if variant in ("parity", "motion") else g)
    a, b = [run(f, x, t)[0] for f, x in zip((v1, current), inputs)]
    if "--parity" in sys.argv:
        np.testing.assert_array_equal(a, b)
    for i in range(7):
        for j in (i % 2, 1 - i % 2):
            timings[j].append(run((v1, current)[j], inputs[j], t, 0, 24)[1])
    pics, densities = zip(image(g, a, t), image(g, b, t, variant not in ("parity", "motion") and g[..., 0].sum() > 0))
    ok = (g[..., 3] > 0) & (g[..., 3] <= 600)
    scene = [coverage(g, r, 2) for r in (a, b)]
    tanks = [coverage(g, r, 0) for r in (a, b)]
    summary.append([hold, *scene, *tanks, g[..., 0].sum() > 0])
    label = f'<a href="{key}.jpg">{key}</a>' if (out / f"{key}.jpg").exists() else key
    if key in {"16823", "16278", "22623", "31079", "8795"} and variant == "combined":
        z = g[..., 3]
        old, new = [(z >= r[0]) & (z <= r[1]) for r in (a, b)]
        rgb = np.zeros((*z.shape, 3), "u1")
        rgb[z > 0] = [53, 66, 80]
        rgb[old] = [61, 143, 190]
        rgb[new & ~old] = [70, 241, 163]
        rgb[old & ~new] = [245, 90, 52]
        rgb[g[..., 0] >= 0.08] = [255, 197, 75]
        Image.fromarray(rgb).resize((640, 360), 0).save(out / f"{key}.png")
        label += f'<br><a href="{key}.png">Delta</a>'
    doc.append(
        f"<tr><td>{label} {'H' if hold else ''}<td>"
        + "<td>".join(pics)
        + pair(*scene)
        + (pair(*tanks) if g[..., 0].sum() > 0 else "<td>—")
        + pair(*(np.percentile(d[ok], 10) if ok.any() else 0 for d in densities))
        + f"<td>{a[8]:.0f} → {b[8]:.0f}</tr>"
    )
    print(
        key,
        *(round(coverage(g, r, k), 1) for k in (2, 0) for r in (a, b)),
        a[:2],
        b[:2],
    )
doc.append("</table>")
data = np.array(summary)
for title, sample in [("All", data), ("Holdout", data[data[:, 0] > 0])]:
    if not len(sample):
        continue
    tanks = sample[sample[:, 5] > 0]
    stats = (
        f"{title} · {len(sample)} frames · mean scene {sample[:, 1].mean():.2f}% → {sample[:, 2].mean():.2f}% · "
        f"{(sample[:, 2] < sample[:, 1] - 0.001).sum()} scene losses"
    )
    if len(tanks):
        stats += (
            f" · {len(tanks)} with flags · tank share {tanks[:, 3].mean():.2f}% → {tanks[:, 4].mean():.2f}%"
            f" · {(tanks[:, 4] < tanks[:, 3] - 0.001).sum()} tank losses"
        )
    print(stats.replace("\u2192", "->"))
    doc.insert(1, "<p>" + stats + "</p>")
times = np.percentile(timings, [50, 95], axis=1)
print("CPU median/p95", times)
doc.insert(
    1,
    f"<p><b>{variant} · {len(frames)} captures · CPU µs · median / p95 · {baseline_label} {times[0, 0]:.1f} / {times[1, 0]:.1f} · candidate {times[0, 1]:.1f} / {times[1, 1]:.1f}</b> · seven alternating batches × 24 per capture, -O2, no I/O</p>",
)
doc.append(
    "<h2>Synthetic motion from captured background</h2><table><tr><th>Case / Hz<th>Worst target % at end<th>Scene % at end<th>Worst target density<th>Max jump % ↓<th>Settle ms ↓<th>Tail drift % ↓</tr>"
)
base, _, tan, _ = frames.get("16278", frames.get("8734", next(iter(frames.values()))))
base = base.copy()
base[..., :2] = 0


def motion(case, fps, fn, vehicle_guard=False):
    path = []
    for i in range(3 * fps + 1):
        s = i / fps
        g, t = base.copy(), tan
        depths = [70]
        if s >= 1:
            depths = {
                "same": [95, 95],
                "split": [5, 140],
                "near_pair": [4, 9],
                "close_edge": [6],
                "edge": [145],
                "scene": [],
                "switch": [270],
                "cut": [490],
                "jitter": [70 + 2 * np.sin(37 * s)],
            }.get(case, [70])
            if case == "zoom":
                t = .25 + .29 * (1.0 - abs(2.0 * min(1.0, s - 1.0) - 1.0))
                depths = [5, 8]
            if case == "occlusion" and s < 1.25:
                depths = []
            if case == "cut":
                g[..., 3] *= 3
            if case == "scene":
                g[15:75, 10:150, 2:] = [1, 170]
        if case == "near_motion":
            depths = [5 + 1.1 * np.sin(s * 5), 8 + 1.0 * np.sin(s * 5)]
            t = .30 + .16 * np.sin(s * 4)
        if case == "split_motion":
            depths = [5 + .4 * np.sin(s * 7), 140 + 4 * np.sin(s * 3)]
        regions = []
        for n, d in enumerate(depths):
            x = (
                145
                if case in ("edge", "close_edge")
                else 20 + int(110 * min(1, s / 2))
                if case == "pan"
                else 70 + 55 * n
            )
            region = np.s_[40:50, x : x + 10]
            g[region] = [1, d, 1, d]
            regions.append(region)
        r = run(fn, g, t, round(1000 * s))[0]
        path.append(r[:4])
    p = np.log(np.array(path))
    err = np.abs(p - p[-1]).max(axis=1)
    settle = max(0, np.flatnonzero(err > 0.03).max(initial=0) + 1 - fps) * 1000 / fps
    worst = min((projected(g[q][..., 1], r, t, vehicle_guard).min() for q in regions), default=0)
    return [
        min((coverage(g, r, 0, q) for q in regions), default=100),
        coverage(g, r, 2),
        worst,
        100 * abs(np.diff(p, axis=0)).max(),
        settle,
        100 * err[-fps // 2 :].max(),
    ]


for case in "same split near_pair edge close_edge scene occlusion pan zoom switch cut jitter near_motion split_motion".split():
    for fps in (30, 60, 120, 240):
        a = motion(case, fps, v1)
        b = motion(case, fps, current, variant not in ("parity", "motion"))
        if "--parity" in sys.argv:
            np.testing.assert_array_equal(a, b)
        if fps == 60:
            print(case, np.round(a, 2), np.round(b, 2))
        doc.append(
            f"<tr><td>{case} / {fps}"
            + "".join(
                (
                    "<td>—"
                    if case == "scene" and i in (0, 2)
                    else pair(x, y)
                    if i < 3
                    else ("<td class=loss>" if y > x + 0.01 else "<td>")
                    + f"{x:.2f} → {y:.2f}"
                )
                for i, (x, y) in enumerate(zip(a, b))
            )
            + "</tr>"
        )
doc.append("""</table><p>Animated inputs are synthetic 10×10 target regions over frame 16278, with its original flags cleared.
Switch changes 70 m to 270 m. Split places tanks at 5 m and 140 m. Occlusion lasts 250 ms.
Coverage refers to the sharp tile only. The other tiles remain active.
Timing includes PickBand, Update and three SniperSlice calls on static probes. It excludes GPU, hooks, clock acquisition and file access.</p>""")
doc.append(
    "<p>Jump and drift use absolute log endpoint change ×100. Settling from 1 s to within 3% of final observed band. Tail = last 0.5 s. Input time excludes readback delay.</p>"
)
filename = "comparison.html" if variant == "combined" else variant + ".html"
(out / filename).write_text("".join(doc), encoding="utf8")
