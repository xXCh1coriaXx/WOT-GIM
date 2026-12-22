"""Render matched numeric buffer plots without touching captured game images."""

import json
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from phase5 import ROOT, NAMES, image


def plot():
    rows = [
        ("captured/7632", 410, 310),
        ("captured/14185", 270, 355),
        ("synthetic/12", 200, 360),
        ("synthetic/36", 180, 0),
    ]
    fig, axes = plt.subplots(4, 3, figsize=(11, 8), facecolor="#101722")
    for col, title in enumerate(
        ["v3.3 seed", "v3.4 camera protection", "Absolute RGB difference"]
    ):
        axes[0, col].set_title(title, color="white", fontsize=11, pad=10)
    for i, (name, x, y) in enumerate(rows):
        a, b = [
            image(ROOT / str(block) / name / "composite.bin")[
                y : y + 180, x : x + 360, :3
            ]
            for block in (1, 0)
        ]
        for col, buf in enumerate([a, b, abs(a - b)]):
            ax = axes[i, col]
            linear = np.maximum(buf, 0)
            ax.imshow((linear / (linear + 1)) ** (1 / 2.2), interpolation="nearest")
            ax.set_xticks([])
            ax.set_yticks([])
            if col == 0:
                ax.set_ylabel(
                    name.replace("captured/", "Capture ").replace(
                        "synthetic/", "Control "
                    ),
                    color="white",
                    fontsize=9,
                )
    fig.subplots_adjust(
        left=0.05, right=0.99, top=0.9, bottom=0.03, wspace=0.04, hspace=0.08
    )
    fig.savefig(ROOT / "crops.png", dpi=110)
    plt.close(fig)
    # A compact time series from the unmodified half-res composite.
    fig, axes = plt.subplots(3, 1, figsize=(10, 6), layout="constrained")
    for ax, seq in zip(axes, [NAMES[4:12], NAMES[12:20], NAMES[26:]]):
        for block, style, label in [(1, "-", "v3.3 seed"), (0, "--", "v3.4 candidate")]:
            changes = []
            previous = None
            for name in seq:
                frame = image(ROOT / str(block) / name / "composite.bin")[:, :, :3]
                if previous is not None:
                    changes.append(
                        float(np.mean(abs(frame - previous), dtype=np.float64))
                    )
                previous = frame
            ax.plot(
                [int(n.split("/")[1]) for n in seq[1:]], changes, style, label=label
            )
        ax.ticklabel_format(useOffset=False, axis="x")
        ax.set_ylabel("Mean |ΔRGB|")
        ax.grid(alpha=0.2)
    axes[0].legend(loc="upper right")
    axes[-1].set_xlabel("Controlled frame")
    fig.suptitle(
        "Adjacent frame changes including camera motion • identical curves overlap"
    )
    fig.savefig(ROOT / "sequences.png", dpi=120)
    plt.close(fig)

    results = json.loads((ROOT / "frames.json").read_text())
    fig, ax = plt.subplots(figsize=(11, 4), layout="constrained")
    names = NAMES[:26]
    for label, caption, color in (
        ("seed", "v3.3 seed", "#64748b"),
        ("candidate", "v3.4 candidate", "#047857"),
    ):
        values = np.array([results[n][label]["blocks"] for n in names])
        ax.vlines(range(26), values.min(1), values.max(1), color=color, alpha=0.5)
        ax.scatter(
            range(26), np.median(values, axis=1), s=23, label=caption, color=color
        )
    ax.axhline(0.22905978, ls="--", color="#be123c", label="Full budget 0.22906 ms")
    ax.set_xticks(range(26), [n.split("/")[1] for n in names], rotation=55)
    ax.set_ylabel("GPU time (ms)")
    ax.set_ylim(bottom=0)
    ax.set_title("Reflection patch only  /  Three sequence passes per build")
    ax.legend(ncol=3, loc="upper center", bbox_to_anchor=(0.5, -0.21))
    fig.savefig(ROOT / "cost.png", dpi=120)
    plt.close(fig)


if __name__ == "__main__":
    plot()
