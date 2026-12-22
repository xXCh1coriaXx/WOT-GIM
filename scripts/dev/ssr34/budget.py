"""Derive separate active-play and countdown reflection budgets from native captures."""

import json
from pathlib import Path
import statistics as st
from collections import defaultdict
from chain import out

root = out / "vanilla"
active_start = {"vanilla": 4490, "japort": 7294, "north-america": 6176}


def main():
    source = json.loads((root / "measurements/summary.json").read_text())
    rows = []
    for row in source:
        session, filename = row["frame"].split("/")
        n = int(Path(filename).stem.split("frame")[-1])
        folder = (
            root / "measurements"
            if session == "vanilla"
            else root / session / "measurements"
        )
        native = json.loads((folder / f"native-{Path(filename).stem}.json").read_text())
        paired = json.loads((folder / f"ablate-{Path(filename).stem}.json").read_text())
        assert len(native["samples"]) == 7
        assert all(
            paired["hashes"][k][0] == paired["hashes"][k][2] for k in paired["samples"]
        )
        assert native["screen"][:2] == [2560, 1440]
        assert not any(v[:2] == [6144, 9216] for v in native["textures"].values())
        assert any(v[:2] == [2048, 3072] for v in native["textures"].values())
        groups = row["ids"]
        assert len(set(sum(groups.values(), []))) == sum(map(len, groups.values()))
        assigned = set(sum(groups.values(), []))
        for draw in native["draws"]:
            names = [b[1] for b in draw["bindings"]]
            if draw["event"] not in assigned:
                reflection_names = [
                    name
                    for name in names
                    if any(
                        term in name.lower()
                        for term in (
                            "ssr",
                            "reflection",
                            "cubemap",
                            "environment",
                            "probe",
                        )
                    )
                ]
                if reflection_names:
                    assert (
                        reflection_names == ["g_rgbCubeMapSampler"]
                        and "g_HDRMapLINEARSampler" in names
                    )
            for binding in draw["bindings"]:
                if binding[1] in (
                    "reflectionCubeSampler",
                    "reflectionCubeMaskSampler",
                    "g_PMREMSml",
                    "g_SH3DSml",
                    "g_EnvBRDFLutSampler",
                ):
                    tid = binding[2]
                    assert not any(tid in other["outputs"] for other in native["draws"])
                    assert not any(action[2] == tid for action in native["actions"])
        # Match all linked filtering inputs to outputs.
        by_id = {x["event"]: x for x in native["draws"]}
        for producer, filter_key in (
            ("resolve", "ssr_filter"),
            ("merge", "water_filter"),
        ):
            if not groups.get(producer):
                continue
            start = by_id[groups[producer][0]]["outputs"][0]
            prev = start
            for event in groups[filter_key]:
                draw = by_id[event]
                assert len(draw["bindings"]) == 1 and draw["bindings"][0][2] == prev
                (prev,) = draw["outputs"]
            assert prev == start
        phase = "active" if n >= active_start[session] else "countdown"
        dedicated = [
            sum(
                s[str(i)]
                for k, events in groups.items()
                if k not in ("lighting", "water")
                for i in events
            )
            for s in native["samples"][1:]
        ]
        shared = {
            k: [sum(p["on"]) - sum(p["off"]) for p in samples]
            for k, samples in paired["samples"].items()
        }
        assert all(len(v) == 6 for v in shared.values())
        total = st.median(dedicated) + sum(st.median(v) for v in shared.values())
        assert abs(total - row["estimated_total"]) < 1e-10
        lower = min(dedicated) + sum(min(s) for s in shared.values())
        upper = max(dedicated) + sum(max(s) for s in shared.values())
        categories = {
            k: st.median(sum(s[str(i)] for i in events) for s in native["samples"][1:])
            for k, events in groups.items()
            if k not in ("lighting", "water")
        }
        categories.update({k: st.median(v) for k, v in shared.items()})
        rows.append(
            dict(
                frame=row["frame"],
                phase=phase,
                water=bool(groups.get("water")),
                total_ms=total,
                active_cap_ms=total if phase == "active" else None,
                sample_low_ms=lower,
                sample_high_ms=upper,
                components_ms=categories,
            )
        )
    groups = defaultdict(list)
    for r in rows:
        groups[r["phase"]].append(r)
        if r["phase"] == "active":
            groups["active_water" if r["water"] else "active_dry"].append(r)
    results = {}
    for k, g in groups.items():
        avg = st.mean(r["total_ms"] for r in g)
        results[k] = dict(
            frames=len(g),
            mean_ms=avg,
            median_ms=st.median(r["total_ms"] for r in g),
            min_ms=min(r["total_ms"] for r in g),
            max_ms=max(r["total_ms"] for r in g),
            low_mean_ms=st.mean(r["sample_low_ms"] for r in g),
            high_mean_ms=st.mean(r["sample_high_ms"] for r in g),
            limit_95_ms=avg * 0.95 if k.startswith("active") else None,
        )
        print(k, results[k])
    (root / "measurements/budget.json").write_text(
        json.dumps(dict(groups=results, rows=rows), indent=2)
    )


if __name__ == "__main__":
    main()
