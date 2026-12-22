"""Report paired changes. Resample frames, not repeated sweeps, for sensitivity."""

import json
import random
from statistics import median, mean
from inventory import audit


def summarize():
    rows = []
    for path in sorted(audit.glob("ablate-*.json")):
        data = json.loads(path.read_text())
        for group, pairs in data["samples"].items():
            assert (
                len(pairs) == 6 and data["hashes"][group][0] == data["hashes"][group][2]
            )
            assert all(
                len(p[k]) == len(data["groups"][group])
                and all(0 <= v < 10 for v in p[k])
                for p in pairs
                for k in ("on", "off")
            )
            diffs = [sum(p["on"]) - sum(p["off"]) for p in pairs]
            rows.append(
                dict(
                    frame=path.stem.split("_frame")[-1],
                    control="substituted" if data["pair"] else "captured",
                    group=group,
                    changed=data["changed"][group],
                    on=median(sum(p["on"]) for p in pairs),
                    off=median(sum(p["off"]) for p in pairs),
                    delta=median(diffs),
                    on_first=median(diffs[1::2]),
                    off_first=median(diffs[::2]),
                    pairs=diffs,
                )
            )
    (audit / "paired.json").write_text(json.dumps(rows, indent=2))
    for control in ("captured", "substituted"):
        for group in ("lighting", "water"):
            subset = [
                r for r in rows if r["group"] == group and r["control"] == control
            ]
            if not subset:
                continue
            vals = [r["delta"] for r in subset]
            rng = random.Random(34)
            boots = sorted(mean(rng.choices(vals, k=len(vals))) for _ in range(5000))
            print(
                control,
                group,
                len(vals),
                sum(r["changed"] for r in subset),
                "on/off/delta/on-first/off-first",
                *[
                    round(mean(r[k] for r in subset), 6)
                    for k in ("on", "off", "delta", "on_first", "off_first")
                ],
                "range",
                round(boots[125], 6),
                round(boots[4874], 6),
            )
    for r in rows:
        print(r["frame"], r["group"], r["changed"], round(r["delta"], 6))


if __name__ == "__main__":
    summarize()
