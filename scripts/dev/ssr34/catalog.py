"""Classify provenance separately from the active SSR pair."""

import csv
import json
from pathlib import Path
from inventory import audit

STOCK = ("430b4f0e3525194c", "9a208f5ed445957d")


def inspect(path):
    side = path.with_suffix(".json")
    index = path.with_name(path.stem + "_files") / "index.json"
    direct = audit / f"identify-{path.stem}.json"
    trace = resolve = ""
    water = ""
    if index.exists():
        data = json.loads(index.read_text())
        events = data["events"]
        hashes = {e.get("ps") for e in events}
        if set(STOCK) <= hashes:
            trace, resolve = STOCK
        water = sum(
            "reflectionMapLINEARSampler" in e.get("reads", {}).values() for e in events
        )
    if direct.exists():
        result = json.loads(direct.read_text())
        ids = result["shaders"]
        trace, resolve = ids.get("trace", ""), ids.get("resolve", "")
    if side.exists():
        config = json.loads(side.read_text(encoding="utf-8-sig"))
        status = (
            "mods and proxy enabled"
            if config.get("mods") is True
            and config.get("proxy", {}).get("Enabled") == "1"
            else "review"
        )
    elif (
        path.stem == "fixture_capture" and path.parent.parent.name == "amd-capture-test"
    ):
        status = "Lab replay fixture"
    elif path.stem.startswith("live-oaks-planar_"):
        status = "v3.1 live-planar trial"
    elif index.exists() and data["textures"][str(data["screen"])]["width"] == 64:
        status = "64px proxy fixture"
    elif (
        index.exists()
        and any(x.get("mod") and not x.get("stock") for x in data["shaders"].values())
        and not direct.exists()
    ):
        status = "mod-exclusive shader in index"
    elif index.exists() and any(
        (x["width"], x["height"], x["format"]) == (6144, 9216, "R32_TYPELESS")
        for x in data["textures"].values()
    ):
        status = "no sidecar, 3x depth atlas signature"
    elif direct.exists() and any(
        t[1:] == [6144, 9216, "R32_TYPELESS"] for t in result["large"]
    ):
        status = "no sidecar, 3x depth atlas signature"
    else:
        status = "review"
    return dict(
        path=str(path),
        bytes=path.stat().st_size,
        status=status,
        sidecar=side.exists(),
        index=index.exists(),
        direct=direct.exists(),
        stock_pair="verified" if (trace, resolve) == STOCK else "not established",
        water_draws=water,
    )


if __name__ == "__main__":
    paths = sorted(
        {Path(line) for line in (audit / "files.txt").read_text().splitlines()}
    )
    rows = [inspect(p) for p in paths]
    with (audit / "inventory.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    from collections import Counter

    print(Counter(r["status"] for r in rows))
    print(Counter(r["stock_pair"] for r in rows))
