"""Offline tank texture benchmark. Writes only to a new run directory under scratch/upscale_bench.

Without --tank it builds MBT_B from the local scratch fixture. --tank reads the installed game's packages
(never writes there) and also reports model loads, warnings and video memory (nvidia-smi, NVIDIA cards only):

    python scripts/dev/texture_bench.py --tank american/A150_MBT_B --sessions 2 --game-dir C:/Games/World_of_Tanks_EU
"""
import argparse
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import statistics
import subprocess
import tempfile
import threading
import time
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "scratch" / "upscale_bench"


class GpuSampler:
    """Polls nvidia-smi every 100 ms; short peaks between two samples are missed."""

    QUERY = ["nvidia-smi", "--query-gpu=memory.used,clocks.sm,temperature.gpu", "--format=csv,noheader,nounits"]

    def __enter__(self):
        self.rows = []
        self.before_mib = int(subprocess.check_output(self.QUERY, text=True).split(",")[0])
        self.proc = subprocess.Popen([*self.QUERY, "-lms", "100"], stdout=subprocess.PIPE, text=True)
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()
        return self

    def _read(self):
        for line in self.proc.stdout:
            try:
                self.rows.append(tuple(float(v) for v in line.split(",")))
            except ValueError:
                pass  # a line cut off when the sampler stops

    def __exit__(self, *_):
        self.proc.terminate()
        self.thread.join(5)

    def summary(self):
        used, clock, temp = zip(*self.rows)
        return {"before_mib": self.before_mib, "peak_mib": max(used), "samples": len(used),
                "median_clock_mhz": statistics.median(clock), "max_temp_c": max(temp)}


class Tee:
    """Passes prints on, keeps the warnings and stops the build once a texture falls back to the CPU."""

    def __init__(self, stream):
        self.stream, self.warnings, self.stop = stream, [], threading.Event()

    def write(self, text):
        if "[WARN]" in text:
            self.warnings.append(text.strip())
            if "using CPU" in text:
                self.stop.set()
        return self.stream.write(text)

    def flush(self):
        self.stream.flush()


def bench_game_tanks(args, run):
    """One cold build of the --tank tanks, in parallel like Apply, with the cached model count under test."""
    os.environ.update(WOT_GAME_DIR=args.game_dir, WOT_GIM_DATA_DIR=str(run / "data"))
    sys.path.insert(0, str(ROOT))
    import onnxruntime
    from textures.scripts import dml_upscaler, hw_compute, tank_packer, wot_discovery
    from textures.scripts.dds_pipeline import BuildCancelled
    from textures.scripts.setup_models import MODELS

    specs = [wot_discovery.get_tank_spec_dict({**dict(zip(("nation", "vehicle_dir"), tank.split("/"))),
                                               "include_chassis": args.chassis}, args.game_dir) for tank in args.tank]
    if not all(spec["textures"] for spec in specs):
        raise SystemExit("No textures found for a tank")
    adapter = dml_upscaler.best_adapter()
    # One self-test for all runs: its timing picks the tile size, which must not vary between runs.
    dml_upscaler._check_cache_path = lambda: FIXTURE / "directml_check.json"
    checks = {model: dml_upscaler.verify(model) for model in MODELS}
    dml_upscaler.release_sessions()
    if args.sessions:
        dml_upscaler.max_sessions = lambda _vram: args.sessions

    loads, create = [], onnxruntime.InferenceSession

    def counted(path, *a, **kw):
        start = time.perf_counter()
        session = create(path, *a, **kw)
        loads.append({"model": Path(path).stem, "seconds": round(time.perf_counter() - start, 3),
                      "provider": session.get_providers()[0]})
        return session

    onnxruntime.InferenceSession = counted
    workers = hw_compute.detect_cpu_topology()["recommended_workers"]
    share = max(1, workers // len(specs)) if len(specs) > 1 else 0
    events = {spec["key"]: [] for spec in specs}

    def build(spec):
        return tank_packer.build_texture_wotmod(
            spec["key"], game_dir=args.game_dir, out_dir=str(run / spec["key"]), cache_dir=str(run / "cache"),
            tank_spec=spec, src_textures_dir=None, progress_cb=events[spec["key"]].append, upscale_mode=args.mode,
            cpu_workers=share, cancel_event=tee.stop)

    sys.stdout = tee = Tee(sys.stdout)
    archives = []
    try:
        with GpuSampler() as gpu, ThreadPoolExecutor(len(specs)) as pool:
            start = time.perf_counter()
            try:
                archives = list(pool.map(build, specs))
            except BuildCancelled:
                pass  # reported as stopped
            elapsed = time.perf_counter() - start
    finally:
        sys.stdout = tee.stream
    digests = {}
    for archive in archives:
        with ZipFile(archive) as z:
            digests.update({name: hashlib.sha256(z.read(name)).hexdigest()[:16]
                            for name in z.namelist() if name.endswith(".dds")})
    report = {
        "tanks": args.tank, "chassis": args.chassis, "mode": args.mode, "gpu": adapter["name"], "driver": adapter["driver"],
        "vram_bytes": adapter["vram_bytes"], "sessions": dml_upscaler.max_sessions(adapter["vram_bytes"]),
        "sessions_forced": bool(args.sessions), "seconds": round(elapsed, 3), "stopped": not archives,
        "textures": sum(len(spec["textures"]) for spec in specs),
        "cache_hits": sum(e[-1]["cache_hits"] for e in events.values() if e),
        "model_loads": len(loads), "load_seconds": round(sum(load["seconds"] for load in loads), 3), "loads": loads,
        "warnings": tee.warnings, "tile_caps": dict(dml_upscaler._TILE_CAP), "disabled": dml_upscaler._DISABLED,
        "video_memory": gpu.summary(), "checks": checks,
        "digest": hashlib.sha256(json.dumps(digests, sort_keys=True).encode()).hexdigest()[:16], "digests": digests,
    }
    (run / "report.json").write_text(json.dumps(report, indent=2))
    print(run, json.dumps({k: v for k, v in report.items() if k not in ("loads", "digests", "checks")}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--warm-from", type=Path, help="Prior benchmark run under scratch/upscale_bench/runs")
    parser.add_argument("--mode", choices=("ai", "light", "fast"), default="ai")
    parser.add_argument("--tank", action="append", help="NATION/VEHICLE_DIR from the installed game; twice for two at once")
    parser.add_argument("--game-dir", help="Installed game to read with --tank")
    parser.add_argument("--chassis", action="store_true", help="With --tank: add the tracks, the only part with masks")
    parser.add_argument("--sessions", type=int, help="With --tank: models kept loaded, instead of the card's own limit")
    args = parser.parse_args()
    if args.tank and (args.warm_from or not args.game_dir or len(args.tank) > 2):
        parser.error("--tank needs --game-dir, takes at most two tanks and is always a cold build")
    if not args.tank and (args.sessions or args.game_dir or args.chassis):
        parser.error("--sessions, --chassis and --game-dir need --tank")
    runs = FIXTURE / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(dir=runs, prefix="v16-"))
    if args.tank:
        return bench_game_tanks(args, run)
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
