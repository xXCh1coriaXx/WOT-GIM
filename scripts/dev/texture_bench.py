"""Offline MBT_B benchmark. Uses only the local scratch fixture and a new run directory."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "scratch" / "upscale_bench"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--warm-from", type=Path, help="Prior benchmark run under scratch/upscale_bench/runs")
    parser.add_argument("--mode", choices=("ai", "light", "fast"), default="ai")
    args = parser.parse_args()
    runs = FIXTURE / "runs"
    runs.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(dir=runs, prefix="v16-"))
    game = FIXTURE / "game"
    os.environ.update(WOT_GAME_DIR=str(game), WOT_GIM_DATA_DIR=str(run / "data"))
    sys.path.insert(0, str(ROOT))
    from textures.scripts import tank_packer

    spec = json.loads((FIXTURE / "spec_mbt_b.json").read_text())
    spec["textures"] = [tuple(t) for t in spec["textures"]]
    if args.warm_from:
        import shutil
        source = args.warm_from.resolve()
        if source.parent != runs.resolve() or (source / "cache").is_symlink():
            parser.error("Use a scratch benchmark directory")
        shutil.copytree(source / "cache", run / "cache")
    results = []
    for label in (["warm"] if args.warm_from else ["cold", "warm"]):
        events = []
        start = time.perf_counter()
        archive = tank_packer.build_texture_wotmod(
            spec["key"], game_dir=str(game), out_dir=str(run / label), cache_dir=str(run / "cache"),
            tank_spec=spec, src_textures_dir=None, progress_cb=events.append, upscale_mode=args.mode)
        elapsed = time.perf_counter() - start
        with ZipFile(archive) as z:
            hashes = {name: hashlib.sha256(z.read(name)).hexdigest()[:16]
                      for name in z.namelist() if name.endswith(".dds")}
        result = dict(label=label, mode=args.mode, seconds=round(elapsed, 3), events=events, digests=hashes)
        results.append(result)
        (run / "report.json").write_text(json.dumps(results, indent=2))
        print(run, label, result["seconds"], events[-1])
        if label == "warm" and (events[-1]["cache_hits"] != len(spec["textures"])
                                or hashes != results[0]["digests"]):
            raise RuntimeError("Warm build missed cache or changed DDS bytes")


if __name__ == "__main__":
    main()
