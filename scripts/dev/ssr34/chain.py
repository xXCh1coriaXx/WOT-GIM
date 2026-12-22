import hashlib
import zipfile
import json
from pathlib import Path
import statistics as st
import subprocess

src = Path(__file__).resolve().parent
repo = src.parents[2]
root = repo.parent
v3 = root / "wot-unified-v1/scratch/ssr3"
out = repo / "scratch/ssr34"
controls = root / "ssr-neon-high/controls"
cases = [
    [2537],
    [3555],
    [4089],
    [5342],
    list(range(7631, 7639)),
    list(range(14182, 14190)),
    [14524],
    [14683],
    [15166],
    [15631],
    [16405],
    [17011],
]


def verify():
    archive = controls / "ssr.10.stock.dx11.fxo"
    assert (
        hashlib.sha256(archive.read_bytes()).hexdigest()
        == json.loads((controls / "controls_meta.json").read_text())["fxo_sha256"]
    )
    effect = zipfile.ZipFile(archive).read("effect")
    for s in (8, 2):
        assert (controls / f"ssr10_s{s}_stock.dxbc").read_bytes() in effect


def run():
    rows = []
    for block in range(3):
        jobs = [("actual", case) for case in cases] + [("controlled", list(range(64)))]
        for label, case in jobs[::-1] if block % 2 else jobs:
            folder = v3 / (
                "fixtures/cold" if label == "actual" else "synthetic/fixtures"
            )
            cmd = [
                out / "chain.exe",
                controls / "ssr10_s8_stock.dxbc",
                controls / "ssr10_s2_stock.dxbc",
            ]
            result = subprocess.check_output(
                cmd + [folder / str(n) for n in case], text=True
            )
            lines = result.splitlines()
            assert len(lines) == len(case) * 80
            for index, n in enumerate(case):
                samples = []
                for line in lines[80 * index : 80 * (index + 1)]:
                    name, *times = line.split(",")
                    assert int(name) == n and len(times) == 4
                    samples.append(list(map(float, times)))
                rows.append(
                    dict(
                        block=block,
                        dataset=label,
                        frame=n,
                        warm=index > 0,
                        samples=samples,
                    )
                )
        print("Finished block", block, flush=True)
    (out / "chain.json").write_text(json.dumps(rows))


def summarize(rows):
    for ds in ["actual", "controlled"]:
        for warm in [False, True]:
            group = [r for r in rows if r["dataset"] == ds and r["warm"] == warm]

            def median(r):
                return st.median(sum(s[1:]) for s in r["samples"])

            print(
                ds,
                warm,
                len(group),
                [
                    round(st.mean(median(r) for r in group if r["block"] == i), 6)
                    for i in range(3)
                ],
                "peak",
                max((median(r), r["frame"]) for r in group),
            )


if __name__ == "__main__":
    verify()
    run()
    summarize(json.loads((out / "chain.json").read_text()))
