"""Time the shipped particle shaders (V3) against the game's own inside RenderDoc captures, and compare the pictures.

    python particle_trial.py <checkout> <qrenderdoc.exe> <nVidia|AMD> <new output folder> <capture.rdc>...

Replaces shaders only in RenderDoc's replay. The captures, the checkout and the game are not changed.
"""
import hashlib
import json
import os
import statistics
import sys
import traceback
from array import array
from pathlib import Path

ROUNDS = 16  # the first one only warms up


def run(app, job):
    import subprocess

    out = Path(job["output"])
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    subprocess.run([app, "--python", Path(__file__).resolve()], cwd=app.parent, env=dict(os.environ, PARTICLE_TRIAL=json.dumps(job)),
                   startupinfo=startup, creationflags=subprocess.CREATE_NO_WINDOW, timeout=1200)
    if not (out / job["done"]).exists():
        error = out / "error.txt"
        raise RuntimeError(error.read_text("utf-8") if error.exists() else "RenderDoc failed")
    return json.loads((out / job["done"]).read_text())


def launch():
    checkout, app = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    vendor, root = sys.argv[3], Path(sys.argv[4]).resolve()
    if vendor not in ("nVidia", "AMD"):
        sys.exit("Vendor: nVidia or AMD")
    root.mkdir(parents=True)
    sys.path.insert(0, str(checkout))
    from shadows import particle_kernel as kernel

    stages = {kernel._ALPHA: 1463, **{digest: stage for stage, digest in kernel._SIX_WAY.items()}}
    for capture in sys.argv[5:]:
        capture = Path(capture).resolve()
        out = root / capture.stem
        out.mkdir()
        print("==", capture.name, flush=True)
        job = dict(capture=str(capture), output=str(out), vendor=vendor, stages=stages)
        try:
            found = run(app, dict(job, mode="find", done="found.json"))
            print("  particle shaders V3 replaces:", {s: len(e) for s, e in found.items()}, "draws", flush=True)
            if not found:
                continue
            for stage in found:
                stock = (out / f"stock_{stage}.dxbc").read_bytes()
                (out / f"v3_{stage}.dxbc").write_bytes(kernel.patch_dxbc(stock, int(stage)))
            report(out, found, run(app, dict(job, mode="time", found=found, done="times.json")))
        except Exception as error:  # noqa: BLE001 - one capture must not stop the next
            print("  FAILED", error, flush=True)


def report(out, found, r):
    print("  GPU vendor:", r["vendor"], " frame ms:", round(statistics.median(r["frame"]), 3))
    for group in ["all", *found]:
        thirds = {name: [statistics.median(ms[group][i::3]) for i in range(3)] for name, ms in r["ms"].items()}
        print(f"  {group}")
        for name, t in thirds.items():
            change = " ".join(f"{100 * (a / b - 1):+.1f}%" for a, b in zip(t, thirds["stock"]))
            print(f"    {name:12s} " + " ".join(f"{v:.4f}" for v in t) + f" ms  {change}")
    base = array("I", (out / "stock.raw").read_bytes())
    for name in ("stock_again", "v3"):
        image = array("I", (out / f"{name}.raw").read_bytes())
        print(f"  {name}: {sum(a != b for a, b in zip(image, base))} of {len(base)} words of the target differ ({r['target']})", flush=True)


def number(resource):
    return int(str(resource).rsplit("::", 1)[-1])


def walk(actions):
    for action in actions:
        yield action
        yield from walk(action.children)


def replay(job):
    out = Path(job["output"])
    try:
        cap = rd.OpenCaptureFile()
        if cap.OpenFile(job["capture"], "", None) != rd.ResultCode.Succeeded:
            raise RuntimeError("Cannot open capture")
        options = rd.ReplayOptions()
        options.forceGPUVendor = getattr(rd.GPUVendor, job["vendor"])
        result, c = cap.OpenCapture(options, None)
        if result != rd.ResultCode.Succeeded:
            raise RuntimeError(str(result))
        draws = [a for a in walk(c.GetRootActions()) if a.flags & rd.ActionFlags.Drawcall]
        if job["mode"] == "find":
            seen, found = {}, {}
            for a in draws:
                c.SetFrameEvent(a.eventId, False)
                state = c.GetPipelineState()
                ps = state.GetShader(rd.ShaderStage.Pixel)
                if ps == rd.ResourceId.Null():
                    continue
                if number(ps) not in seen:
                    code = bytes(state.GetShaderReflection(rd.ShaderStage.Pixel).rawBytes)
                    stage = job["stages"].get(hashlib.sha256(code).hexdigest())
                    seen[number(ps)] = stage
                    if stage:
                        (out / f"stock_{stage}.dxbc").write_bytes(code)
                if seen[number(ps)]:
                    found.setdefault(str(seen[number(ps)]), []).append(a.eventId)
            data = found
        else:
            found = job["found"]
            shaders, last = {}, None
            by_event = {a.eventId: a for a in draws}
            for stage, events in found.items():
                shaders[stage] = []
                for e in events:
                    c.SetFrameEvent(e, False)
                    ps = c.GetPipelineState().GetShader(rd.ShaderStage.Pixel)
                    if ps not in shaders[stage]:
                        shaders[stage].append(ps)
                    last = max(last or 0, e)
            built = {}
            for name, prefix in (("stock_again", "stock"), ("v3", "v3")):
                built[name] = {}
                for stage in found:
                    code = (out / f"{prefix}_{stage}.dxbc").read_bytes()
                    built[name][stage], errors = c.BuildTargetShader("main", rd.ShaderEncoding.DXBC, code, rd.ShaderCompileFlags(), rd.ShaderStage.Pixel)
                    if built[name][stage] == rd.ResourceId.Null():
                        raise RuntimeError(f"{name} {stage}: {errors}")

            def use(name):
                for stage, originals in shaders.items():
                    for original in originals:
                        c.RemoveReplacement(original)
                        if name in built:
                            c.ReplaceResource(original, built[name][stage])

            target = by_event[last].outputs[0]
            names = ["stock", *built]
            for name in names:
                use(name)
                c.SetFrameEvent(last, True)
                (out / f"{name}.raw").write_bytes(c.GetTextureData(target, rd.Subresource()))
            ms = {name: {group: [] for group in ["all", *found]} for name in names}
            frame = []
            for turn in range(ROUNDS):
                for name in names[turn % 3:] + names[:turn % 3]:
                    use(name)
                    times = {r.eventId: r.value.d * 1000 for r in c.FetchCounters([rd.GPUCounter.EventGPUDuration])}
                    if not turn:
                        continue
                    for stage, events in found.items():
                        ms[name][stage].append(sum(times[e] for e in events))
                    ms[name]["all"].append(sum(ms[name][stage][-1] for stage in found))
                    if name == "stock":
                        frame.append(sum(times.values()))
            shape = next(t for t in c.GetTextures() if t.resourceId == target)
            data = dict(ms=ms, frame=frame, vendor=str(c.GetAPIProperties().vendor), target=f"{shape.format.Name()} {shape.width}x{shape.height}")
        c.Shutdown()
        cap.Shutdown()
        (out / job["done"]).write_text(json.dumps(data))
    except BaseException:
        (out / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        os._exit(1)
    os._exit(0)


if "PARTICLE_TRIAL" in os.environ:
    import renderdoc as rd

    replay(json.loads(os.environ["PARTICLE_TRIAL"]))
elif __name__ == "__main__":
    launch()
