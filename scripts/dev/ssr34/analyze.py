"""Classify by resource flow, not event ranges. All durations in ms."""

from collections import defaultdict
import json
import statistics as st
from chain import cases, out, v3, verify


def classify(n, actions):
    folder = v3 / "captures" / str(n)
    draws = json.loads((folder / "passes.json").read_text())["draws"]
    found = json.loads((folder / "analysis.json").read_text())["found"]
    t, r = [
        next(x for x in draws if x["event"] == found[k]) for k in ("trace", "resolve")
    ]
    assert (t["shader"], r["shader"]) == ("e63091cf008c27dd", "5e53a36192ee9ba2")
    meta = json.loads((folder / "fixture_meta.json").read_text())
    textures = meta["events"]["trace"]["stages"]["ps"]["textures"]
    assert [(x["width"], x["height"]) for x in textures[1:3]] == [(2560, 1440)] * 2
    depth, _, _, ppr = [b[2] for b in t["bindings"]]
    hits, color, history = [b[2] for b in r["bindings"]]
    (result,) = r["outputs"]
    assert t["outputs"] == [hits] and t["viewport"] == r["viewport"] == [1280, 720]

    def uses(x, name, tid):
        return any(b[1] == name and b[2] == tid for b in x["bindings"])

    (merge,) = [
        x
        for x in draws
        if uses(x, "g_SSRtextureSml", result) and len(x["bindings"]) == 1
    ]
    (water,) = merge["outputs"]
    first_water = min(
        x["event"] for x in draws if uses(x, "reflectionMapLINEARSampler", water)
    )
    (tmp,) = {
        x["outputs"][0]
        for x in draws
        if x["event"] > merge["event"] and uses(x, "g_inputSampler", water)
    }
    (proxy,) = [x for x in draws if ppr in x["outputs"]]
    ids = defaultdict(list)
    for x in draws:
        e, dest = x["event"], x["outputs"]
        if x == t:
            key = "trace"
        elif x == r:
            key = "resolve"
        elif x == proxy:
            key = "proxy"
        elif dest == [depth] and e < t["event"]:
            key = "depth"
        elif dest == [color] and e > r["event"]:
            key = "next_color"
        elif e > r["event"] and dest in ([hits], [result]):
            key = "ssr_filter"
        elif x == merge:
            key = "merge"
        elif uses(x, "g_SSRtextureSml", result):
            key = "shared_lighting"
        elif uses(x, "reflectionMapLINEARSampler", water):
            key = "shared_water"
        elif dest == [water] and e < merge["event"]:
            key = (
                "cube"
                if any(b[1] == "reflectionCubeSampler" for b in x["bindings"])
                else "water_base"
            )
        elif dest in ([water], [tmp]) and merge["event"] < e < first_water:
            key = "water_filter"
        else:
            continue
        ids[key].append(e)
    for e, flags, dst, _ in actions:
        if "Copy" in flags and dst == history and e > r["event"]:
            ids["history"].append(e)
        if "Clear" not in flags:
            continue
        if dst in (hits, result):
            ids["clear"].append(e)
        elif dst in (water, tmp) and r["event"] < e < first_water:
            ids["water_clear"].append(e)
        elif dst in proxy["outputs"]:
            ids["proxy"].append(e)
    for key, count in dict(
        depth=2,
        clear=2,
        history=1,
        ssr_filter=12,
        water_filter=12,
        next_color=1,
        shared_lighting=2,
        water_base=1,
        proxy=3,
    ).items():
        assert len(ids[key]) == count, (n, key, ids[key])
    assert (
        ids["clear"][0]
        < t["event"]
        < ids["clear"][1]
        < r["event"]
        < ids["history"][0]
        < min(ids["ssr_filter"])
    )
    for key in ("ssr_filter", "water_filter"):
        chain = [x for x in draws if x["event"] in ids[key]]
        prev = result if key == "ssr_filter" else water
        for draw in chain:
            assert draw["bindings"][0][2] == prev
            (prev,) = draw["outputs"]
        assert prev == (result if key == "ssr_filter" else water)
    assert ids["cube"] and ids["shared_water"] and ids["water_clear"]
    flat = sum(ids.values(), [])
    assert len(set(flat)) == len(flat)
    return ids


def profile(n):
    raw = json.loads((out / f"events-{n}.json").read_text())
    ids = classify(n, raw["actions"])
    assert len(raw["samples"]) == 5
    runs = []
    for sample in raw["samples"][1:]:
        values = {k: sum(sample[str(i)] for i in events) for k, events in ids.items()}
        assert all(0 <= v < 10 for v in values.values()), (n, values)
        values["selected"] = sum(
            v for k, v in values.items() if not k.startswith("shared") and k != "proxy"
        )
        runs.append(values)
    return dict(frame=n, events=ids, runs=runs)


if __name__ == "__main__":
    verify()
    rows = [profile(n) for case in cases for n in case]
    (out / "passes.json").write_text(json.dumps(rows, indent=2))
    for key in rows[0]["runs"][0]:
        medians = [st.median(r[key] for r in row["runs"]) for row in rows]
        print(
            key,
            round(st.mean(medians), 6),
            round(min(medians), 6),
            round(max(medians), 6),
        )
