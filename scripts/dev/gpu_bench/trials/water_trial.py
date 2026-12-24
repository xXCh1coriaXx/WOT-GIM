"""Time our water shader and variants of it inside a RenderDoc capture, and compare their pictures.

    python water_trial.py <checkout> <capture.rdc> <qrenderdoc.exe> <nVidia|AMD> <new output folder>

Replaces the water pixel shader only in RenderDoc's replay. The capture, the checkout and the game are not changed.
"""
import json
import os
import statistics
import sys
import traceback
from array import array
from pathlib import Path

ROUNDS = 10  # the first one only warms up


def swap(text, *pairs):
    for old, new in pairs:
        if text.count(old) != 1:
            sys.exit("Not found once: " + old)
        text = text.replace(old, new)
    return text


def variants(base):
    head = "float3 wave(Texture2D a,Texture2D b,SamplerState sa,SamplerState sb,Layer l,float2 xz,float k,float larger=1){\n"
    # Past level 4 settle() uses the flat normal alone, so the texture reads there change nothing.
    far = '''float3 framesAt(Texture2D a,Texture2D b,SamplerState sa,SamplerState sb,float2 uv,float2 dx,float2 dy,float mixing){
    float3 n=unpack(a.SampleGrad(sa,uv,dx,dy).wy);
    [branch] if(mixing>0)n=lerp(n,unpack(b.SampleGrad(sb,uv,dx,dy).wy),mixing);
    return normalize(n);
}
float3 waveNear(Texture2D a,Texture2D b,SamplerState sa,SamplerState sb,Layer l,float2 xz,float k,float4 scale,float footprint){
    float2 uv=turned(xz,l.turn)*k+l.scroll;
    float other=frac(l.phase+.5),w=abs(l.phase-.5)*2;
    float2 ua=uv-l.flow*l.phase,ub=uv-l.flow*other,ax=ddx(ua),ay=ddy(ua),bx=ddx(ub),by=ddy(ub);
    float tile=scale.z*scale.x*.00390625;
    [branch] if(footprint>=256*tile*tile)return UP;
    float3 n=lerp(framesAt(a,b,sa,sb,ua,ax,ay,l.mixing),framesAt(a,b,sa,sb,ub,bx,by,l.mixing),w);
    return normalize(float3(dot(float2(l.turn.x,-l.turn.y),n.xy),n.z,dot(l.turn.yx,n.xy)));
}
'''
    one = "wave(tWaveA,tWaveB,sWaveA,sWaveB,one,p.xz,k);\n    float4 first=settle(n1,cb0[31],amplitude.x,footprint,level);\n    Layer two"
    two = "wave(tSecondA,tSecondB,sSecondA,sSecondB,two,p.xz,rcp(cb0[29].x)*rcp(cb0[29].z))"
    mark = "// Fades a layer to a flat"
    paint = "    return float4(color,0);\n}"
    return {
        "ours": base,
        "ours_again": base,
        "far_waves": swap(base, (mark, far + mark),
                          (one, one.replace("wave(", "waveNear(").replace(",k);", ",k,cb0[31],footprint);")),
                          (two, two[:-1].replace("wave(", "waveNear(") + ",cb0[29],footprint)")),
        "part_no_waves": swap(base, (head, head + "    return UP;\n")),
        "part_no_ripple": swap(base, ("[branch] if(ripple>.01){", "[branch] if(false){")),
        "part_no_fog": swap(base, ("float4 fogAt(float3 p,float3 d){\n", "float4 fogAt(float3 p,float3 d){\n    return float4(0,0,0,1);\n")),
        "part_no_refraction": swap(base, ("[branch] if(clarity>1e-5){", "[branch] if(false){")),
        "part_no_coast_foam": swap(base, ("    bubbles=1;\n", "    bubbles=1;return 0;\n")),
        "part_no_wakes": swap(base, ("    float2 trail=wake(base,low,0,0);", "    float2 trail=0;")),
        "map_far": swap(base, (paint, "    float f1=footprint/pow(cb0[31].z*cb0[31].x*.00390625,2),f2=footprint/pow(cb0[29].z*cb0[29].x*.00390625,2);\n"
                                      "    return float4(f1>=256,f2>=256,1,0);\n}")),
    }


def launch():
    import subprocess

    checkout, capture, app, vendor, out = (Path(a).resolve() if i != 3 else a for i, a in enumerate(sys.argv[1:6]))
    if vendor not in ("nVidia", "AMD"):
        sys.exit("Vendor: nVidia or AMD")
    out.mkdir(parents=True)
    sys.path[:0] = [str(checkout), str(checkout / "shadows" / "proxy")]
    import build_proxy

    source = (checkout / "shadows/proxy/water_surface.hlsl").read_text("utf-8")
    rows = build_proxy.water_variants()
    shaders = {}
    for name, text in variants(source).items():
        for stock, switches in rows:
            if switches == "DASCX":
                code = build_proxy.compile_hlsl((build_proxy.water_defines(switches) + text).encode(), "main", "ps_5_0", "water_surface.hlsl")
                shaders[name] = f"{name}.dxbc"
                (out / shaders[name]).write_bytes(code)
                wanted = f"{stock:016x}"
    job = dict(capture=str(capture), output=str(out), vendor=vendor, stock=wanted, shaders=shaders)
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    subprocess.run([app, "--python", Path(__file__).resolve()], cwd=app.parent, env=dict(os.environ, WATER_TRIAL=json.dumps(job)),
                   startupinfo=startup, creationflags=subprocess.CREATE_NO_WINDOW, timeout=1700)
    if not (out / "result.json").exists():
        error = out / "error.txt"
        sys.exit(error.read_text("utf-8") if error.exists() else "RenderDoc failed")
    report(out, json.loads((out / "result.json").read_text()))


def report(out, r):
    print("GPU vendor:", r["vendor"], " water events:", r["events"], " frame ms:", [round(v, 3) for v in r["frame"]])
    base = array("I", (out / "ours.raw").read_bytes())
    thirds = lambda v: [statistics.median(v[i::3]) for i in range(3)]  # noqa: E731
    old = thirds(r["ms"]["ours"])
    for name, ms in r["ms"].items():
        t = thirds(ms)
        line = f"  {name:20s} " + " ".join(f"{v:.4f}" for v in t) + " ms  " + " ".join(f"{100 * (a / b - 1):+.1f}%" for a, b in zip(t, old))
        if (out / f"{name}.raw").exists():
            image = array("I", (out / f"{name}.raw").read_bytes())
            # Steps of the 11, 11 and 10 bit floats.
            parts = lambda v: (v & 2047, v >> 11 & 2047, v >> 22)  # noqa: E731
            steps = [max(abs(p - q) for p, q in zip(parts(a), parts(b))) for a, b in zip(image, base) if a != b]
            line += f"  texels differ {len(steps)}, by more than 1 step {sum(s > 1 for s in steps)}, most {max(steps, default=0)}"
        print(line)
    # map_far paints what the far skip leaves out: red = first layer, green = second layer.
    painted = array("I", (out / "map_far.raw").read_bytes())
    water = [a for a, b in zip(painted, base) if a >> 22 and a != b and a & 2047 in (0, 960) and a >> 11 & 2047 in (0, 960) and a >> 22 == 480]
    if water:
        print(f"  water texels about {len(water)}, first layer flat {sum(a & 2047 > 0 for a in water)}, second layer flat {sum(a >> 11 & 2047 > 0 for a in water)}")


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
        events, shader, target, seen = [], None, None, {}
        for a in walk(c.GetRootActions()):
            if not a.flags & rd.ActionFlags.Drawcall:
                continue
            c.SetFrameEvent(a.eventId, False)
            state = c.GetPipelineState()
            ps = state.GetShader(rd.ShaderStage.Pixel)
            if ps == rd.ResourceId.Null():
                continue
            if number(ps) not in seen:
                value = 0xCBF29CE484222325
                for byte in bytes(state.GetShaderReflection(rd.ShaderStage.Pixel).rawBytes):
                    value = ((value ^ byte) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
                seen[number(ps)] = f"{value:016x}"
            if seen[number(ps)] == job["stock"]:
                events.append(a.eventId)
                shader, target = ps, a.outputs[0]
        if not events:
            raise RuntimeError("No water draw with shader " + job["stock"])
        built = {}
        for name, file in job["shaders"].items():
            built[name], errors = c.BuildTargetShader("main", rd.ShaderEncoding.DXBC, (out / file).read_bytes(), rd.ShaderCompileFlags(), rd.ShaderStage.Pixel)
            if built[name] == rd.ResourceId.Null():
                raise RuntimeError(f"{name}: {errors}")

        def use(name):
            c.RemoveReplacement(shader)
            if name in built:
                c.ReplaceResource(shader, built[name])

        names = ["stock"] + list(built)
        for name in names:
            use(name)
            c.SetFrameEvent(events[-1], True)
            (out / f"{name}.raw").write_bytes(c.GetTextureData(target, rd.Subresource()))
        ms, frame = {name: [] for name in names if name != "map_far"}, []
        order = list(ms)
        for turn in range(ROUNDS):
            for name in order[turn % len(order):] + order[:turn % len(order)]:
                use(name)
                times = {r.eventId: r.value.d * 1000 for r in c.FetchCounters([rd.GPUCounter.EventGPUDuration])}
                if turn:
                    ms[name].append(sum(times[e] for e in events))
                    if name == "ours":
                        frame.append(sum(times.values()))
        vendor = str(c.GetAPIProperties().vendor)
        c.Shutdown()
        cap.Shutdown()
        (out / "result.json").write_text(json.dumps(dict(events=events, ms=ms, frame=frame, vendor=vendor)))
    except BaseException:
        (out / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        os._exit(1)
    os._exit(0)


if "WATER_TRIAL" in os.environ:
    import renderdoc as rd

    replay(json.loads(os.environ["WATER_TRIAL"]))
elif __name__ == "__main__":
    launch()
