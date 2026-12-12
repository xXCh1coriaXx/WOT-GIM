"""The half of the Frame Inspector that runs inside RenderDoc (Python 3.8, no packages).

frame.py starts it with FRAME_JOB pointing at a JSON file: {"command", "capture", "result", ...}.
Each command is the function of the same name below. It returns plain data; frame.py words the answer.
"""

import json
import os
import traceback

import renderdoc as rd

FLAG = rd.ActionFlags
NONE = rd.ResourceId.Null()
STAGES = {"vs": rd.ShaderStage.Vertex, "hs": rd.ShaderStage.Hull, "ds": rd.ShaderStage.Domain,
          "gs": rd.ShaderStage.Geometry, "ps": rd.ShaderStage.Pixel, "cs": rd.ShaderStage.Compute}
WRITES = ("ColorTarget", "DepthStencilTarget", "CopyDst", "ResolveDst", "Clear", "GenMips", "RWResource", "CPUWrite")


def number(resource):
    return int(str(resource).rsplit("::", 1)[-1])


def fnv1a64(data):
    value = 0xCBF29CE484222325
    for byte in data:
        value = ((value ^ byte) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return "%016x" % value


def rounded(value):
    return float("%.6g" % value)


class Frame:
    def __init__(self, controller):
        self.c = controller
        self.structured = controller.GetStructuredFile()
        self.actions = list(self._walk(controller.GetRootActions()))
        self.events = {a.eventId: a for a in self.actions}
        self.textures = {number(t.resourceId): t for t in controller.GetTextures()}
        self.last = self.actions[-1]
        self.screen = number(self.last.copyDestination)
        if self.screen not in self.textures:
            self.screen = next(i for i, t in self.textures.items() if t.creationFlags & rd.TextureCategory.SwapBuffer)

    def _walk(self, actions):
        for action in actions:
            yield action
            yield from self._walk(action.children)

    def go(self, event):
        self.c.SetFrameEvent(event, True)
        return self.c.GetPipelineState()

    def kind(self, action):
        for flag, name in ((FLAG.Drawcall, "draw"), (FLAG.Dispatch, "dispatch"), (FLAG.Clear, "clear"),
                           (FLAG.Copy, "copy"), (FLAG.Resolve, "resolve"), (FLAG.Present, "present"),
                           (FLAG.GenMips, "mips")):
            if action.flags & flag:
                return name
        return "other"

    def stages(self, state, action):
        names = ("cs",) if action.flags & FLAG.Dispatch else ("vs", "hs", "ds", "gs", "ps")
        return {name: STAGES[name] for name in names if state.GetShader(STAGES[name]) != NONE}

    def outputs(self, action):
        return [number(o) for o in action.outputs if o != NONE]


def flatten(variables, limit=4, prefix=""):
    """Named constants as {name: value or [values]}. Long arrays keep their first few entries."""
    out = {}
    for v in variables:
        name = prefix + v.name
        if len(v.members):
            for member in list(v.members)[:limit]:
                out.update(flatten([member], limit, name if member.name.startswith("[") else name + "."))
            if len(v.members) > limit:
                out[name + "[...]"] = "%d entries" % len(v.members)
            continue
        count = max(1, v.rows * v.columns)
        if v.type in (rd.VarType.SInt, rd.VarType.Bool):
            values = list(v.value.s32v[:count])
        elif v.type == rd.VarType.UInt:
            values = list(v.value.u32v[:count])
        elif v.type == rd.VarType.Float:
            values = [rounded(x) for x in v.value.f32v[:count]]
        else:
            continue
        out[name] = values[0] if count == 1 else values
    return out


def constants(frame, state, stage, limit=4):
    """{buffer name: {constant: value}} for the buffers a shader uses."""
    reflection = state.GetShaderReflection(stage)
    pipeline = (state.GetComputePipelineObject() if stage == rd.ShaderStage.Compute else state.GetGraphicsPipelineObject())
    out = {}
    for i, block in enumerate(reflection.constantBlocks):
        bound = state.GetConstantBlock(stage, i, 0).descriptor
        out[block.name] = flatten(frame.c.GetCBufferVariableContents(
            pipeline, state.GetShader(stage), stage, state.GetShaderEntryPoint(stage), i,
            bound.resource, bound.byteOffset, bound.byteSize), limit)
    return out


def bound_textures(state, stage):
    """[(register, name in the shader, texture, first mip, first slice)]"""
    reflection = state.GetShaderReflection(stage)
    out = []
    for used in state.GetReadOnlyResources(stage):
        resource = used.descriptor.resource
        if resource == NONE or used.access.index >= len(reflection.readOnlyResources):
            continue
        info = reflection.readOnlyResources[used.access.index]
        out.append((info.fixedBindNumber, info.name, number(resource), used.descriptor.firstMip, used.descriptor.firstSlice))
    return out


def useful_range(frame, texture, sub, least, most):
    """The range that holds 98% of the values, or None where 0 to 1 is already right (8-bit and BC pictures)."""
    name = frame.textures[texture].format.Name()
    if name.startswith("BC") and "BC6" not in name or "8" in name and "UNORM" in name and "24" not in name:
        return None
    channels = max(1, min(3, frame.textures[texture].format.compCount))
    if name.startswith(("D", "R24")):
        channels = 1
    low, high = min(least[:channels]), max(most[:channels])
    if not high > low:
        return low, low + 1
    for step in range(5):  # zoom in, because a few extreme values can leave everything else in one bucket
        buckets = list(frame.c.GetHistogram(frame.textures[texture].resourceId, sub, rd.CompType.Typeless, low, high,
                                            [i < channels for i in range(4)]))
        if step == 0 and channels == 1 and 0.01 * sum(buckets) < buckets[-1] < 0.99 * sum(buckets):
            buckets[-1] = 0  # sky or cleared depth
        total, seen, first, last = sum(buckets), 0, None, None
        for i, count in enumerate(buckets):
            seen += count
            if first is None and seen > 0.01 * total:
                first = i
            if last is None and seen >= 0.99 * total:
                last = i
        if not total or first is None:
            break
        size = (high - low) / len(buckets)
        low, high = low + first * size, low + (last + 1) * size
        if last - first > len(buckets) // 4:
            break
    return low, high


def save_png(frame, texture, path, mip=0, slice_=0, shown=None, channel=None):
    """Save what the current event left in a texture. Says which values exist and which range is shown."""
    info = frame.textures[texture]
    sub = rd.Subresource(mip, slice_, 0)
    least, most = frame.c.GetMinMax(info.resourceId, sub, rd.CompType.Typeless)
    least, most = list(least.floatValue), list(most.floatValue)
    if shown is None:
        shown = useful_range(frame, texture, sub, least, most)
    save = rd.TextureSave()
    save.resourceId, save.destType, save.alpha = info.resourceId, rd.FileType.PNG, rd.AlphaMapping.Discard
    save.mip, save.slice.sliceIndex = mip, slice_
    if channel is None and (info.format.compCount == 1 or info.format.Name().startswith(("D", "R24"))):
        channel = 0
    if channel is not None:
        save.channelExtract = channel
    if shown is not None:
        save.comp.blackPoint, save.comp.whitePoint = shown
    result = frame.c.SaveTexture(save, path)
    if not os.path.isfile(path):
        raise RuntimeError("RenderDoc could not save texture %d: %s" % (texture, result))
    return {"min": [rounded(x) for x in least], "max": [rounded(x) for x in most],
            "shown": None if shown is None else [rounded(x) for x in shown]}


def save_screen(frame, path):
    frame.c.SetFrameEvent(frame.last.eventId, True)
    save_png(frame, frame.screen, path)


def keep_shader(state, stage_name, folder):
    """Store the shader's own bytes, named by the hash our tools use. Returns (hash, facts)."""
    code = bytes(state.GetShaderReflection(STAGES[stage_name]).rawBytes)
    name = fnv1a64(code)
    with open(os.path.join(folder, name + ".dxbc"), "wb") as file:
        file.write(code)
    return name, {"stage": stage_name, "checksum": code[4:20].hex()}


def sampler_settings(used, reflection):
    """Register, name and every filtering setting of one bound sampler (UsedDescriptor)."""
    s = used.sampler
    known = used.access.index < len(reflection.samplers)
    address = [str(a).split(".")[-1] for a in (s.addressU, s.addressV, s.addressW)]
    return {"register": reflection.samplers[used.access.index].fixedBindNumber if known else None,
            "name": reflection.samplers[used.access.index].name if known else None,
            "filter": str(s.filter.minify).split(".")[-1], "magnify": str(s.filter.magnify).split(".")[-1],
            "mip": str(s.filter.mip).split(".")[-1], "function": str(s.filter.filter).split(".")[-1],
            "compare": str(s.compareFunction).split(".")[-1],
            "address": address[0] if len(set(address)) == 1 else "/".join(address),
            "max_anisotropy": s.maxAnisotropy, "mip_bias": rounded(s.mipBias),
            "min_lod": rounded(s.minLOD), "max_lod": rounded(s.maxLOD)}


# --- commands -------------------------------------------------------------------------------

def index(frame, job):
    """Everything that the list-like answers need, so they never have to open the frame again."""
    shaders, seen, events, settings = {}, {}, [], {}
    times = {}
    if rd.GPUCounter.EventGPUDuration in frame.c.EnumerateCounters():
        times = {r.eventId: r.value.d for r in frame.c.FetchCounters([rd.GPUCounter.EventGPUDuration])}
    for action in frame.actions:
        kind = frame.kind(action)
        event = {"event": action.eventId, "kind": kind}
        if kind in ("draw", "dispatch"):
            frame.c.SetFrameEvent(action.eventId, False)
            state = frame.c.GetPipelineState()
            bound = []
            for name, stage in frame.stages(state, action).items():
                resource = number(state.GetShader(stage))
                if resource not in seen:
                    seen[resource], about = keep_shader(state, name, job["shaders"])
                    if seen[resource] not in shaders:
                        shaders[seen[resource]] = about
                        if name in ("ps", "cs"):
                            settings[seen[resource]] = constants(frame, state, stage)
                event[name] = seen[resource]
                if name in ("ps", "cs"):
                    bound = [[r, n, t] for r, n, t, _, _ in bound_textures(state, stage) if t in frame.textures]
            event.update(outputs=frame.outputs(action), depth=number(action.depthOut), bound=bound,
                         count=action.numIndices * max(1, action.numInstances), instances=action.numInstances,
                         ms=round(times.get(action.eventId, 0) * 1000, 4))
            if kind == "dispatch":
                event["outputs"] = [number(u.descriptor.resource) for u in state.GetReadWriteResources(STAGES["cs"])
                                    if u.descriptor.resource != NONE]
        elif kind in ("copy", "resolve"):
            event.update(outputs=[number(action.copyDestination)], source=number(action.copySource))
        elif kind == "clear":
            event.update(outputs=[number(action.copyDestination)] if action.copyDestination != NONE else frame.outputs(action))
        events.append(event)
    textures = {i: {"width": t.width, "height": t.height, "depth": t.depth, "slices": t.arraysize, "mips": t.mips,
                    "format": t.format.Name(), "samples": t.msSamp} for i, t in frame.textures.items()}
    save_screen(frame, job["screen"])
    return {"events": events, "shaders": shaders, "settings": settings, "textures": textures, "screen": frame.screen}


def draw(frame, job):
    action = frame.events[job["event"]]
    state = frame.go(action.eventId)
    out = {"name": action.GetName(frame.structured), "stages": {}}
    for name, stage in frame.stages(state, action).items():
        reflection = state.GetShaderReflection(stage)
        samplers = [sampler_settings(used, reflection) for used in state.GetSamplers(stage)]
        out["stages"][name] = {"textures": bound_textures(state, stage), "constants": constants(frame, state, stage, job["limit"]),
                               "samplers": samplers}
    if not action.flags & FLAG.Dispatch:
        d3d = frame.c.GetD3D11PipelineState()
        raster, output = d3d.rasterizer.state, d3d.outputMerger
        view = state.GetViewport(0)
        blend = [b for b in state.GetColorBlends()[:1]]
        out["state"] = {
            "viewport": [view.x, view.y, view.width, view.height],
            "cull": str(raster.cullMode).split(".")[-1], "depth_bias": raster.depthBias,
            "slope_bias": rounded(raster.slopeScaledDepthBias), "depth_clip": bool(raster.depthClip),
            "depth_test": str(output.depthStencilState.depthFunction).split(".")[-1]
            if output.depthStencilState.depthEnable else "off",
            "depth_write": bool(output.depthStencilState.depthEnable and output.depthStencilState.depthWrites),
            "blend": ("%s: src %s, dst %s" % tuple(str(x).split(".")[-1] for x in (
                blend[0].colorBlend.operation, blend[0].colorBlend.source, blend[0].colorBlend.destination))
                if blend and blend[0].enabled else "off")}
    return out


def samplers(frame, job):
    """Every sampler object the frame binds, with its settings, and [event, stage, register, object] per use."""
    objects, uses = {}, []
    for action in frame.actions:
        if frame.kind(action) not in ("draw", "dispatch"):
            continue
        frame.c.SetFrameEvent(action.eventId, False)
        state = frame.c.GetPipelineState()
        for name, stage in frame.stages(state, action).items():
            reflection = state.GetShaderReflection(stage)
            for used in state.GetSamplers(stage):
                key = number(used.sampler.object)
                settings = sampler_settings(used, reflection)
                objects.setdefault(key, {k: v for k, v in settings.items() if k not in ("register", "name")})
                uses.append([action.eventId, name, settings["register"], key, settings["name"]])
    return {"objects": objects, "uses": uses}


def image(frame, job):
    frame.c.SetFrameEvent(job["event"], True)
    return {"range": save_png(frame, job["texture"], job["png"], job["mip"], job["slice"], job.get("shown"), job.get("channel"))}


def pixel(frame, job):
    """Every event that touched one pixel of each target."""
    frame.c.SetFrameEvent(frame.last.eventId, True)
    out = []
    for texture in job["targets"]:
        info = frame.textures[texture]
        whole = {rd.CompType.UInt: "uintValue", rd.CompType.SInt: "intValue"}.get(info.format.compType)

        def read(colour, whole=whole):
            return list(getattr(colour, whole)) if whole else [rounded(x) for x in colour.floatValue]

        found = frame.c.PixelHistory(info.resourceId, job["x"], job["y"], rd.Subresource(0, 0, 0), rd.CompType.Typeless)
        for m in found:
            reasons = [label for label, bad in (
                ("depth test", m.depthTestFailed), ("stencil test", m.stencilTestFailed), ("back face", m.backfaceCulled),
                ("outside scissor", m.scissorClipped), ("outside view", m.viewClipped), ("shader discarded it", m.shaderDiscarded),
                ("sample mask", m.sampleMasked), ("depth clipped", m.depthClipped)) if bad]
            out.append({"event": m.eventId, "target": texture, "drawn": m.Passed(), "why": ", ".join(reasons),
                        "before": read(m.preMod.col), "after": read(m.postMod.col), "depth": rounded(m.postMod.depth)})
    return {"history": out}


def source(frame, job):
    uses = frame.c.GetUsage(frame.textures[job["texture"]].resourceId)
    out = []
    for use in uses:
        name = str(use.usage).split(".")[-1]
        writes = name.startswith(WRITES) or name.endswith("RWResource")
        out.append([use.eventId, name, writes])
    return {"uses": out}


def attempt(frame, job):
    """Replay the frame with one shader replaced. RenderDoc swaps it for every draw that uses it."""
    stage = STAGES[job["stage"]]
    event = job["event"]
    state = frame.go(event)
    original = state.GetShader(stage)
    with open(job["file"], "rb") as file:
        source_code = file.read()
    encoding = rd.ShaderEncoding.DXBC if source_code[:4] == b"DXBC" else rd.ShaderEncoding.HLSL
    if encoding == rd.ShaderEncoding.HLSL:
        source_code = source_code.lstrip(b"\xef\xbb\xbf")
    new, errors = frame.c.BuildTargetShader(job["entry"], encoding, source_code, rd.ShaderCompileFlags(), stage)
    if new == NONE:
        return {"errors": errors}

    def shoot(when, shown):
        values = {}
        frame.c.SetFrameEvent(event, True)
        if job["texture"]:
            values = save_png(frame, job["texture"], job["png"] % ("draw_" + when), 0, 0, shown, job.get("channel"))
        save_screen(frame, job["png"] % ("screen_" + when))
        return values

    before = shoot("before", job.get("shown"))
    frame.c.ReplaceResource(original, new)
    after = shoot("after", before.get("shown"))
    frame.c.RemoveReplacement(original)
    frame.c.FreeTargetResource(new)
    return {"errors": errors, "before": before, "after": after}


def pictures(frame, job):
    """Save several targets at once: [[event, texture, png, shown range or None], ...]. Used by diff."""
    shown = []
    for event, texture, png, span in job["items"]:
        frame.c.SetFrameEvent(event, True)
        shown.append(save_png(frame, texture, png, shown=span)["shown"])
    return {"shown": shown}


def main():
    with open(os.environ["FRAME_JOB"], encoding="utf-8") as file:
        job = json.load(file)
    try:
        capture = rd.OpenCaptureFile()
        result = capture.OpenFile(job["capture"], "", None)
        if result != rd.ResultCode.Succeeded:
            raise RuntimeError("RenderDoc cannot read this frame: %s" % result)
        result, controller = capture.OpenCapture(rd.ReplayOptions(), None)
        if result != rd.ResultCode.Succeeded:
            raise RuntimeError("RenderDoc cannot replay this frame on this PC: %s" % result)
        answer = globals()[job["command"]](Frame(controller), job)
    except BaseException:
        answer = {"crash": traceback.format_exc()}
    with open(job["result"], "w", encoding="utf-8") as file:
        json.dump(answer, file)
    os._exit(0)


main()
