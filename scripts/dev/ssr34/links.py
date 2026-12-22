"""Check the real resource links in historical stock-SSR indexes."""

import json
from pathlib import Path
from catalog import STOCK
from inventory import audit


def verify(data):
    events = data["events"]
    (i,) = [j for j, x in enumerate(events) if x.get("ps") == STOCK[0]]
    trace, clear, resolve, copy = events[i : i + 4]
    (hits,) = trace["outputs"]
    (out,) = resolve["outputs"]
    assert resolve["ps"] == STOCK[1]
    assert events[i - 1]["kind"] == clear["kind"] == "clear"
    assert events[i - 1]["outputs"] == [hits] and clear["outputs"] == [out]
    assert resolve["reads"][str(hits)] == "g_sourceTexturePOINTSampler"
    assert copy["kind"] == "copy" and copy["source"] == out
    assert resolve["reads"][str(copy["outputs"][0])] == "g_prevTextureLINEARSampler"

    def linked(name):
        return [x for x in events if name in x.get("reads", {}).values()]

    def filters(chain, tid):
        original = tid
        assert len(chain) == 12
        for draw in chain:
            assert data["shaders"][draw["ps"]]["stock"]
            assert list(draw["reads"]) == [str(tid)]
            (tid,) = draw["outputs"]
        assert original == tid

    (depth,) = [
        int(k) for k, v in trace["reads"].items() if v == "g_depthTexturePOINTSampler"
    ]
    prep = [
        x for x in events[:i] if x.get("outputs") == [depth] and x.get("kind") == "draw"
    ]
    assert prep and all(
        "g_hierarchicalZMap" in x["reads"].values()
        and data["shaders"][x["ps"]]["stock"]
        for x in prep
    )
    filters(events[i + 4 : i + 16], out)
    lighting = [x for x in linked("g_SSRtextureSml") if len(x["reads"]) > 1]
    merge = [x for x in linked("g_SSRtextureSml") if len(x["reads"]) == 1]
    water = linked("reflectionMapLINEARSampler")
    assert len(lighting) == 2 and len(merge) == int(bool(water))
    assert all(x["reads"][str(out)] == "g_SSRtextureSml" for x in lighting + merge)
    if water:
        (target,) = merge[0]["outputs"]
        j = events.index(merge[0])
        filters(events[j + 1 : j + 13], target)
        assert all(
            x["reads"][str(target)] == "reflectionMapLINEARSampler" for x in water
        )
    (color,) = [
        int(k)
        for k, v in resolve["reads"].items()
        if v == "g_colorSourceTexturePOINTSampler"
    ]
    (next_color,) = [x for x in events[i + 16 :] if x.get("outputs") == [color]]
    assert all(
        data["shaders"][x["ps"]]["stock"]
        for x in [trace, resolve, *lighting, *merge, *water, next_color]
    )
    return dict(
        depth=[x["event"] for x in prep],
        trace=trace["event"],
        resolve=resolve["event"],
        copy=copy["event"],
        source=out,
        destination=copy["outputs"][0],
        lighting=[x["event"] for x in lighting],
        water=[x["event"] for x in water],
        next_color=next_color["event"],
    )


if __name__ == "__main__":
    rows = {}
    for line in (audit / "files.txt").read_text().splitlines():
        p = Path(line)
        idx = p.with_name(p.stem + "_files") / "index.json"
        if not idx.exists():
            continue
        d = json.loads(idx.read_text())
        if set(STOCK) <= {e.get("ps") for e in d["events"]}:
            rows[p.name] = verify(d)
    (audit / "stock-links.json").write_text(json.dumps(rows, indent=2))
    print(len(rows), sum(bool(r["water"]) for r in rows.values()))
