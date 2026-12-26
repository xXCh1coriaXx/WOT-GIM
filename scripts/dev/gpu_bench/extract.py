"""Extract SHD-007 draw inputs with the bundled RenderDoc (embedded Python 3.8)."""

import json
import hashlib
import math
import os
from pathlib import Path
import statistics
import traceback


def launch():
    import argparse
    import subprocess

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("output", type=Path, help="new directory outside Git")
    parser.add_argument("--pass", dest="passes", action="append", default=[], metavar="NAME=EVENT")
    parser.add_argument(
        "--dispatch", dest="dispatches", action="append", default=[], metavar="NAME=EVENT", help="compute pass"
    )
    parser.add_argument("--cast", action="store_true", help="6144 x 9216 vehicle shadow atlas")
    parser.add_argument("--cost", action="store_true", help="collect event timings")
    parser.add_argument(
        "--renderdoc", type=Path, default=Path(__file__).resolve().parents[3] / "tools/renderdoc/qrenderdoc.exe"
    )
    parser.add_argument("--timeout", type=float, default=600.0, help="seconds to wait for RenderDoc (default 600)")
    parser.add_argument("--dry-run", action="store_true", help="validate inputs and print job without hashing or launching RenderDoc")
    args = parser.parse_args()
    events = {}
    for pair in args.passes + args.dispatches:
        name, _, event = pair.partition("=")
        if not name.isidentifier() or name in events or not event.isdecimal():
            parser.error("Use a unique pass name and decimal event, e.g. --pass dyn7=4368")
        events[name] = int(event)
    compute = [pair.partition("=")[0] for pair in args.dispatches]
    if not (events or args.cast or args.cost):
        parser.error("Select --pass NAME=EVENT, --dispatch NAME=EVENT, --cast or --cost")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be a finite number greater than 0")
    app = args.renderdoc.resolve(strict=True)
    capture = args.capture.resolve(strict=True)
    out = args.output.resolve()
    if out.exists():
        parser.error(f"Output directory already exists: {out}")
    passes = {name: event for name, event in events.items() if name not in compute}
    dispatches = {name: events[name] for name in compute}
    capture_mb = capture.stat().st_size / (1024 * 1024)
    if args.dry_run:
        print(
            json.dumps(
                dict(
                    dry_run=True,
                    renderdoc=str(app),
                    capture=str(capture),
                    capture_mb=round(capture_mb, 1),
                    output=str(out),
                    passes=passes,
                    dispatches=dispatches,
                    cast=args.cast,
                    cost=args.cost,
                    timeout=args.timeout,
                ),
                indent=2,
            )
        )
        return
    out.mkdir(parents=True, exist_ok=False)
    try:
        with capture.open("rb") as stream:
            capture_hash = hashlib.file_digest(stream, "sha256").hexdigest()
        job = dict(
            capture=str(capture),
            capture_sha256=capture_hash,
            output=str(out),
            passes=passes,
            dispatches=dispatches,
            cast=args.cast,
            cost=args.cost,
        )
        (out / "capture.json").write_text(json.dumps(job, indent=2), encoding="utf-8")
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        try:
            result = subprocess.run(
                [app, "--python", Path(__file__).resolve()],
                cwd=app.parent,
                env=dict(os.environ, GPU_BENCH_JOB=json.dumps(job)),
                startupinfo=startup,
                creationflags=subprocess.CREATE_NO_WINDOW,
                timeout=args.timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise SystemExit(
                f"RenderDoc timed out after {args.timeout:g}s on {capture.name} ({capture_mb:.1f} MiB). "
                "Re-run with a higher --timeout or fewer modes."
            ) from exc
        if result.returncode or not (out / "done").exists():
            error = out / "error.txt"
            raise SystemExit(
                error.read_text(encoding="utf-8") if error.exists() else f"RenderDoc failed ({result.returncode})"
            )
    except BaseException:
        # Remove empty output dir on pre-launch failure; keep capture.json/error.txt for RenderDoc diagnostics.
        if out.exists() and not any(out.iterdir()):
            out.rmdir()
        raise
    print(out)


def number(resource):
    return int(str(resource).rsplit("::", 1)[-1])


def walk(actions):
    for action in actions:
        yield action
        yield from walk(action.children)


def label(value):
    return str(value).split(".")[-1]


class Export:
    def __init__(self, controller, out):
        self.c = controller
        self.out = out
        self.actions = {a.eventId: a for a in walk(controller.GetRootActions())}
        self.textures = {number(t.resourceId): t for t in controller.GetTextures()}
        self.saved = set()

    def save(self, name, data):
        (self.out / name).write_bytes(data)
        return name

    def blob(self, data):
        return self.save("b" + hashlib.sha256(data).hexdigest()[:16], data)

    def buffer(self, resource):
        name = f"buf{number(resource)}"
        if name not in self.saved:
            self.save(name, self.c.GetBufferData(resource, 0, 0))
            self.saved.add(name)
        return name

    def bindings(self, state, lines, name=None):
        # Resources can change between draws. Only share textures inside the caster pass.
        for tag, stage in (("vs", rd.ShaderStage.Vertex), ("ps", rd.ShaderStage.Pixel)):
            if state.GetShader(stage) == NONE:
                continue
            refl = state.GetShaderReflection(stage)
            if name:
                self.save(f"{name}.{tag}.dxbc", refl.rawBytes)
            else:
                lines.append(f"sh {tag} {self.blob(refl.rawBytes)}")
            for i, block in enumerate(refl.constantBlocks):
                desc = state.GetConstantBlock(stage, i, 0).descriptor
                if desc.resource == NONE:
                    continue
                data = self.c.GetBufferData(desc.resource, desc.byteOffset, desc.byteSize)
                slot = block.fixedBindNumber
                file = self.save(f"{name}.{tag}.cb{slot}", data) if name else self.blob(data)
                lines.append(f"cb {tag} {slot} {file}")
            for item in state.GetSamplers(stage):
                q = item.sampler
                f = q.filter
                slot = refl.samplers[item.access.index].fixedBindNumber
                lines.append(
                    f"sampler {tag} {slot} {int(f.minify)} {int(f.magnify)} {int(f.mip)} {int(f.filter)} "
                    f"{int(q.addressU)} {int(q.addressV)} {int(q.addressW)} {int(q.compareFunction)} "
                    f"{q.maxAnisotropy} {q.mipBias} {q.minLOD} {q.maxLOD}"
                )
            for item in state.GetReadOnlyResources(stage):
                view = item.descriptor
                if view.resource == NONE:
                    continue
                key = number(view.resource)
                if key not in self.textures:
                    raise ValueError(f"Unsupported shader buffer {key}")
                t = self.textures[key]
                slot = refl.readOnlyResources[item.access.index].fixedBindNumber
                file = f"{name}.tex{key}" if name else f"tex{key}"
                if file not in self.saved:
                    with (self.out / file).open("wb") as stream:
                        for layer in range(t.arraysize):
                            for mip in range(t.mips):
                                stream.write(self.c.GetTextureData(t.resourceId, rd.Subresource(mip, layer, 0)))
                    self.saved.add(file)
                if name and t.arraysize != 1:
                    raise ValueError("Fullscreen input must be a 2D texture")
                layers = "" if name else f" {t.arraysize}"
                lines.append(
                    f"tex {tag} {slot} {file} {t.width} {t.height} {t.mips}{layers} "
                    f"{t.format.Name()} {view.format.Name()} {view.firstMip} {view.numMips}"
                )

    def fullscreen(self, name, event):
        action = self.actions[event]
        self.c.SetFrameEvent(event, True)
        state = self.c.GetPipelineState()
        ib = state.GetIBuffer()
        target = self.textures[number(action.outputs[0])]
        vp = state.GetViewport(0)
        # The proxy's own passes draw without vertex or index buffers.
        plain = not action.flags & rd.ActionFlags.Indexed and not state.GetVertexInputs()
        if (
            not plain
            and (action.numIndices != 6 or action.indexOffset or action.baseVertex or ib.byteStride != 2)
            or label(state.GetPrimitiveTopology()) != "TriangleList"
            or target.format.Name() not in ("B8G8R8A8_UNORM", "R16G16B16A16_FLOAT", "R11G11B10_FLOAT")
            or vp.x
            or vp.y
            or (target.width, target.height) != (vp.width, vp.height)
        ):
            raise ValueError(f"Event {event} is not a supported fullscreen quad")
        lines = []
        self.bindings(state, lines, name)
        if plain:
            lines.append(f"draw {action.numIndices}")
        else:
            self.save(name + ".ib", self.c.GetBufferData(ib.resourceId, ib.byteOffset, 12))
            vertex = state.GetVBuffers()[0]
            self.save(name + ".vb0", self.c.GetBufferData(vertex.resourceId, vertex.byteOffset, 4096))
            lines.append(f"vb 0 {vertex.byteStride}")
        for attr in state.GetVertexInputs():
            if attr.vertexBuffer:
                raise ValueError("Expected one fullscreen vertex stream")
            lines.append(f"attr {attr.name} 0 {attr.byteOffset} {attr.format.Name()}")
        lines.append(f"out {target.width} {target.height} {target.format.Name()}")
        self.save(name + ".out", self.c.GetTextureData(target.resourceId, rd.Subresource()))
        (self.out / (name + ".txt")).write_text("\n".join(lines) + "\n")

    def mips(self, view):
        """The mips a view covers, largest first, with the size of the first."""
        t = self.textures.get(number(view.resource))
        if not t or t.arraysize != 1 or t.depth != 1 or t.msSamp != 1:
            raise ValueError(f"Compute texture {number(view.resource)} must be a plain 2D texture")
        first = view.firstMip
        count = min(view.numMips, t.mips - first)
        data = b"".join(self.c.GetTextureData(t.resourceId, rd.Subresource(first + i, 0, 0)) for i in range(count))
        return data, f"{max(1, t.width >> first)} {max(1, t.height >> first)} {count} {view.format.Name()}"

    def compute(self, name, event):
        """Inputs, starting contents and results of one dispatch, for dispatch_bench."""
        action = self.actions[event]
        if not action.flags & rd.ActionFlags.Dispatch or not all(action.dispatchDimension):
            raise ValueError(f"Event {event} is not a direct dispatch")
        stage = rd.ShaderStage.Compute
        self.c.SetFrameEvent(event, True)
        state = self.c.GetPipelineState()
        refl = state.GetShaderReflection(stage)
        self.save(f"{name}.cs.dxbc", refl.rawBytes)
        size = refl.dispatchThreadsDimension
        lines = ["threads " + " ".join(str(g * s) for g, s in zip(action.dispatchDimension, size))]
        for i, block in enumerate(refl.constantBlocks):
            desc = state.GetConstantBlock(stage, i, 0).descriptor
            if desc.resource != NONE:
                slot = block.fixedBindNumber
                data = self.c.GetBufferData(desc.resource, desc.byteOffset, desc.byteSize)
                lines.append(f"cb {slot} {self.save(f'{name}.cb{slot}', data)}")
        for item in state.GetSamplers(stage):
            q = item.sampler
            f = q.filter
            modes = [int(f.minify), int(f.magnify), int(f.mip)]
            address = {label(q.addressU), label(q.addressV), label(q.addressW)}
            if int(f.filter) or 4 in modes or q.mipBias or len(address) != 1 or not address <= {"ClampEdge", "Wrap"}:
                raise ValueError("Unsupported compute sampler")
            slot = refl.samplers[item.access.index].fixedBindNumber
            filters = " ".join(str(int(m == 2)) for m in modes)
            lines.append(f"sampler {slot} {filters} {int(address == {'ClampEdge'})}")
        for item in state.GetReadOnlyResources(stage):
            view = item.descriptor
            if view.resource == NONE:
                continue
            slot = refl.readOnlyResources[item.access.index].fixedBindNumber
            file = f"{name}.t{slot}"
            if number(view.resource) in self.textures:
                data, shape = self.mips(view)
                lines.append(f"tex {slot} {self.save(file, data)} {shape}")
            elif view.type == rd.DescriptorType.Buffer and view.elementByteSize:
                data = self.c.GetBufferData(view.resource, view.byteOffset, view.byteSize)
                lines.append(f"buffer {slot} {self.save(file, data)} {view.elementByteSize}")
            else:
                raise ValueError(f"Unsupported buffer in t{slot}")
        written = []
        for item in state.GetReadWriteResources(stage):
            if item.descriptor.resource != NONE:
                slot = refl.readWriteResources[item.access.index].fixedBindNumber
                written.append((f"{name}.u{slot}", slot, item.descriptor))
        for file, slot, view in written:
            data, shape = self.mips(view)
            self.save(file + ".after", data)
            lines.append(f"uav {slot} {file} {shape}")
        self.c.SetFrameEvent(event - 1, True)  # the contents the dispatch started from
        for file, _, view in written:
            self.save(file, self.mips(view)[0])
        (self.out / (name + ".txt")).write_text("\n".join(lines) + "\n")

    def casters(self):
        lines = []
        last = None
        for action in self.actions.values():
            if not action.flags & rd.ActionFlags.Drawcall:
                continue
            atlas = self.textures.get(number(action.depthOut))
            if not atlas or (atlas.width, atlas.height) != (6144, 9216):
                continue
            if last and last.depthOut != action.depthOut:
                raise ValueError("Multiple vehicle atlases")
            last = action
            self.c.SetFrameEvent(action.eventId, False)
            state = self.c.GetPipelineState()
            d3 = self.c.GetD3D11PipelineState()
            r = d3.rasterizer.state
            vp = state.GetViewport(0)
            sc = state.GetScissor(0)
            ds = d3.outputMerger.depthStencilState
            indexed = int(bool(action.flags & rd.ActionFlags.Indexed))
            lines.extend(
                [
                    f"draw {action.eventId} {indexed} {action.numIndices} {action.numInstances} {action.indexOffset} "
                    f"{action.baseVertex} {action.vertexOffset} {action.instanceOffset} {label(state.GetPrimitiveTopology())}",
                    f"rs {label(r.cullMode)} {int(r.frontCCW)} {r.depthBias} {r.depthBiasClamp} "
                    f"{r.slopeScaledDepthBias} {int(r.depthClip)} {int(r.scissorEnable)} {label(r.fillMode)}",
                    f"vp {vp.x} {vp.y} {vp.width} {vp.height} {vp.minDepth} {vp.maxDepth} {sc.x} {sc.y} {sc.width} {sc.height}",
                    f"ds {int(ds.depthEnable)} {int(ds.depthWrites)} {label(ds.depthFunction)} {int(ds.stencilEnable)}",
                ]
            )
            self.bindings(state, lines)
            ib = state.GetIBuffer()
            if ib.resourceId != NONE:
                lines.append(f"ib {self.buffer(ib.resourceId)} {ib.byteOffset} {ib.byteStride}")
            for k, v in enumerate(state.GetVBuffers()):
                if v.resourceId != NONE:
                    lines.append(f"vb {k} {self.buffer(v.resourceId)} {v.byteOffset} {v.byteStride}")
            for e in d3.inputAssembly.layouts:
                lines.append(
                    f"attr {e.semanticName} {e.semanticIndex} {e.inputSlot} {e.byteOffset} "
                    f"{e.format.Name()} {int(e.perInstance)} {e.instanceDataStepRate}"
                )
            lines.append("go")
        if not last:
            raise ValueError("No 6144 x 9216 vehicle shadow draws")
        self.c.SetFrameEvent(last.eventId, True)
        self.save("atlas", self.c.GetTextureData(last.depthOut, rd.Subresource()))
        (self.out / "cast.txt").write_text("\n".join(lines) + "\n")

    def costs(self):
        runs = [
            {r.eventId: r.value.d * 1000 for r in self.c.FetchCounters([rd.GPUCounter.EventGPUDuration])}
            for _ in range(4)
        ]
        rows = []
        seen = {}
        resources = {}  # shader hash -> names its reflection gives its inputs, to recognise a pass
        stages = ("Vertex", "Hull", "Domain", "Geometry", "Pixel", "Compute")
        for a in self.actions.values():
            kind = next(
                (
                    name
                    for flag, name in (
                        (rd.ActionFlags.Drawcall, "draw"),
                        (rd.ActionFlags.Dispatch, "dispatch"),
                        (rd.ActionFlags.Clear, "clear"),
                    )
                    if a.flags & flag
                ),
                None,
            )
            if not kind:
                continue
            depth = self.textures.get(number(a.depthOut))
            row = dict(
                event=a.eventId,
                kind=kind,
                ms=statistics.median(r[a.eventId] for r in runs[1:])
                if all(a.eventId in r for r in runs[1:])
                else None,
                count=a.numIndices,
                inst=a.numInstances,
                depth=[depth.width, depth.height] if depth else None,
            )
            if kind != "clear":
                self.c.SetFrameEvent(a.eventId, False)
                state = self.c.GetPipelineState()
                for key, stage in zip(("vs", "hs", "ds", "gs", "ps", "cs"), stages):
                    if (kind == "dispatch") != (key == "cs"):
                        continue
                    stage = getattr(rd.ShaderStage, stage)
                    shader = state.GetShader(stage)
                    if shader == NONE:
                        continue
                    sid = number(shader)
                    if sid not in seen:
                        value = 0xCBF29CE484222325
                        refl = state.GetShaderReflection(stage)
                        for byte in bytes(refl.rawBytes):
                            value = ((value ^ byte) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
                        seen[sid] = f"{value:016x}"
                        resources[seen[sid]] = [i.name for i in refl.readOnlyResources]
                    row[key] = seen[sid]
                row["out"] = [
                    [t.width, t.height, t.format.Name()]
                    for t in (self.textures.get(number(o)) for o in a.outputs)
                    if t
                ]
                if depth and depth.height > depth.width:
                    vp = state.GetViewport(0)
                    rs = self.c.GetD3D11PipelineState().rasterizer.state
                    row.update(vp=[vp.x, vp.y, vp.width, vp.height], cull=str(rs.cullMode), bias=rs.depthBias)
            rows.append(row)
        (self.out / "cost.json").write_text(
            json.dumps(
                dict(
                    rows=rows,
                    resources=resources,
                    total=[sum(r.values()) for r in runs],
                    missing_events=[r["event"] for r in rows if r["ms"] is None],
                )
            )
        )


def replay(job):
    out = Path(job["output"])
    try:
        cap = rd.OpenCaptureFile()
        if cap.OpenFile(job["capture"], "", None) != rd.ResultCode.Succeeded:
            raise RuntimeError("Cannot open capture")
        result, controller = cap.OpenCapture(rd.ReplayOptions(), None)
        if result != rd.ResultCode.Succeeded:
            raise RuntimeError(str(result))
        export = Export(controller, out)
        if job["cost"]:
            export.costs()
        for name, event in job["passes"].items():
            export.fullscreen(name, event)
        for name, event in job["dispatches"].items():
            export.compute(name, event)
        if job["cast"]:
            export.casters()
        controller.Shutdown()
        cap.Shutdown()
        (out / "done").write_text("ok")
    except BaseException:
        (out / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        os._exit(1)
    os._exit(0)


if "GPU_BENCH_JOB" in os.environ:
    import renderdoc as rd

    NONE = rd.ResourceId.Null()
    replay(json.loads(os.environ["GPU_BENCH_JOB"]))
elif __name__ == "__main__":
    launch()
