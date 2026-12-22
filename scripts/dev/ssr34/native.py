"""Measure the stock event graph and the marginal shared reflection sampling cost."""

import json
import statistics as st
from collections import defaultdict
import inventory
from ablate import disable
from chain import out, verify
import sys

root = out / "vanilla"
inventory.audit = root / "measurements"
inventory.audit.mkdir(exist_ok=True)
stock = ("430b4f0e3525194c", "9a208f5ed445957d")


def classify(data):
    draws = data["draws"]
    t, r = [
        next(x for x in draws if x["event"] == data["found"][k])
        for k in ("trace", "resolve")
    ]
    assert (t["shader"], r["shader"]) == stock
    assert data["screen"][:2] == [2560, 1440]
    assert t["viewport"] == r["viewport"] == [1280, 720]
    depth, gb0, gb1 = [b[2] for b in t["bindings"]]
    assert all(data["textures"][str(g)][:2] == [2560, 1440] for g in (gb0, gb1))
    hits, color, history = [b[2] for b in r["bindings"]]
    (result,) = r["outputs"]
    assert t["outputs"] == [hits]
    assert not any(v[:2] == [6144, 9216] for v in data["textures"].values())
    ids = defaultdict(list)
    groups = defaultdict(list)

    def uses(x, name, tid):
        return any(b[1] == name and b[2] == tid for b in x["bindings"])

    merges = [
        x
        for x in draws
        if uses(x, "g_SSRtextureSml", result) and len(x["bindings"]) == 1
    ]
    water = merges[0]["outputs"][0] if merges else None
    consumers = [x for x in draws if uses(x, "reflectionMapLINEARSampler", water)]
    first_water = consumers[0]["event"] if consumers else 0
    merge = merges[0] if merges else None
    assert len(merges) <= 1 and bool(merges) == bool(consumers)
    first_lighting = min(
        x["event"]
        for x in draws
        if uses(x, "g_SSRtextureSml", result) and len(x["bindings"]) > 1
    )
    for x in draws:
        e, dest = x["event"], x["outputs"]
        if x == t:
            key = "trace"
        elif x == r:
            key = "resolve"
        elif dest == [depth] and e < t["event"]:
            key = "depth"
        elif dest == [color] and e > r["event"]:
            key = "next_color"
        elif r["event"] < e < first_lighting and dest in ([hits], [result]):
            key = "ssr_filter"
        elif x == merge:
            key = "merge"
        elif uses(x, "g_SSRtextureSml", result):
            key = "lighting"
        elif x in consumers:
            key = "water"
        elif water is not None and dest == [water] and r["event"] < e < merge["event"]:
            key = (
                "cube"
                if any(b[1] == "reflectionCubeSampler" for b in x["bindings"])
                else "water_base"
            )
        elif (
            water is not None
            and merge["event"] < e < first_water
            and len(x["bindings"]) == 1
        ):
            # Follow the ping-pong chain from the merge through final water map.
            prior = ids["water_filter"][-1] if ids["water_filter"] else merge["event"]
            prev = next(v for v in draws if v["event"] == prior)["outputs"][0]
            if x["bindings"][0][2] != prev:
                continue
            key = "water_filter"
        else:
            continue
        ids[key].append(e)
        if key in ("lighting", "water"):
            label = (
                "g_SSRtextureSml" if key == "lighting" else "reflectionMapLINEARSampler"
            )
            shader = inventory.audit / (x["shader"] + ".dxbc")
            target = inventory.audit / (x["shader"] + "-zero.dxbc")
            patch, _ = disable(shader.read_bytes(), label)
            target.write_bytes(patch)
            groups[key].append((e, x["shader"], str(target)))
    for e, flags, dest, source, _ in data["actions"]:
        if "Copy" in flags and dest == history and r["event"] < e and source == result:
            ids["history"].append(e)
        if "Clear" in flags and dest in (hits, result) and e <= r["event"]:
            ids["clear"].append(e)
        if (
            water is not None
            and "Clear" in flags
            and dest == water
            and r["event"] < e < first_water
        ):
            ids["water_clear"].append(e)
    assert (
        len(ids["history"]) == 1
        and len(ids["clear"]) == 2
        and len(ids["lighting"]) == 2
    )
    assert len(ids["depth"]) >= 1 and len(ids["next_color"]) == 1
    assert len(ids["ssr_filter"]) == 12 and (
        not water or len(ids["water_filter"]) == 12
    )
    return ids, groups


def main():
    verify()
    rows = []
    captures = list((root / "frames").glob("*.rdc"))
    for session in ("japort", "north-america"):
        captures.extend((root / session / "frames").glob("*.rdc"))
    for p in sorted(captures):
        if sys.argv[1:] and p.stem not in sys.argv[1:]:
            continue
        inventory.audit = p.parent.parent / "measurements"
        inventory.audit.mkdir(exist_ok=True)
        dest = inventory.audit / f"native-{p.stem}.json"
        data = (
            json.loads(dest.read_text())
            if dest.exists()
            else inventory.replay(p, "native", out_dir=str(inventory.audit))
        )
        if not data["found"]:
            print(p.name, "no SSR", flush=True)
            continue
        ids, groups = classify(data)
        dest = inventory.audit / f"ablate-{p.stem}.json"
        paired = (
            json.loads(dest.read_text())
            if dest.exists()
            else inventory.replay(p, "ablate", pair=[], groups=groups)
        )
        samples = [
            sum(
                s[str(e)]
                for k, events in ids.items()
                if k not in ("lighting", "water")
                for e in events
            )
            for s in data["samples"][1:]
        ]
        shared = {
            k: st.median(sum(x["on"]) - sum(x["off"]) for x in v)
            for k, v in paired["samples"].items()
        }
        row = dict(
            frame=p.parent.parent.name + "/" + p.name,
            ids=ids,
            median=st.median(samples),
            range=[min(samples), max(samples)],
            shared=shared,
            estimated_total=st.median(samples) + sum(shared.values()),
        )
        rows.append(row)
        print(row["frame"], row["median"], shared, row["estimated_total"], flush=True)
        (root / "measurements/summary.json").write_text(json.dumps(rows, indent=2))


if __name__ == "__main__":
    main()
