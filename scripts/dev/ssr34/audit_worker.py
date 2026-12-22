# ruff: noqa: F821
"""Append to archived capture_worker.py in RenderDoc."""


def cmd_identify(frame, job):
    found = find_ssr(frame)
    shaders = {}
    for key, eid in found.items():
        state = frame.go(eid)
        code = bytes(state.GetShaderReflection(STAGES["ps"]).rawBytes)
        shaders[key] = fnv1a64(code)
    return dict(
        found=found,
        shaders=shaders,
        screen=[
            frame.textures[frame.screen].width,
            frame.textures[frame.screen].height,
        ],
        large=[
            [i, t.width, t.height, t.format.Name()]
            for i, t in frame.textures.items()
            if t.width > 4096
        ],
        actions=len(frame.actions),
    )


def cmd_ablate(frame, job):
    import hashlib

    c = frame.c
    stage = STAGES["ps"]

    def compile_pair(eid, path, expected=None):
        state = frame.go(eid)
        code = bytes(state.GetShaderReflection(stage).rawBytes)
        if expected and fnv1a64(code) != expected:
            raise ValueError((eid, expected, fnv1a64(code)))
        old = state.GetShader(stage)
        with open(path, "rb") as f:
            new, err = c.BuildTargetShader(
                "main", rd.ShaderEncoding.DXBC, f.read(), rd.ShaderCompileFlags(), stage
            )
        if new == NONE:
            raise RuntimeError(err)
        return old, new

    def snapshot(eid):
        frame.go(eid)
        tid = frame.outputs(frame.events[eid])[0]
        raw = c.GetTextureData(frame.textures[tid].resourceId, rd.Subresource(0, 0, 0))
        return hashlib.sha256(bytes(raw)).hexdigest()

    def sweep():
        return {
            v.eventId: v.value.d * 1000
            for v in c.FetchCounters([rd.GPUCounter.EventGPUDuration])
        }

    fixed = [compile_pair(e, p) for e, p in job["pair"]]
    for old, new in fixed:
        c.ReplaceResource(old, new)
    samples = {}
    changed = {}
    hashes = {}
    for group, events in job["groups"].items():
        pairs = {}
        for eid, h, path in events:
            if h not in pairs:
                pairs[h] = compile_pair(eid, path, h)
            elif frame.go(eid).GetShader(stage) != pairs[h][0]:
                raise ValueError("unexpected shader alias")
        last = events[-1][0]
        original = snapshot(last)
        samples[group] = []
        zero = None
        for i in range(7):
            row = {}
            for mode in ["on", "off"] if i % 2 == 0 else ["off", "on"]:
                if mode == "off":
                    for old, new in pairs.values():
                        c.ReplaceResource(old, new)
                    if i == 0:
                        zero = snapshot(last)
                data = sweep()
                row[mode] = [data[e] for e, _, _ in events]
                if mode == "off":
                    for old, new in pairs.values():
                        c.RemoveReplacement(old)
            if i:
                samples[group].append(row)
        restored = snapshot(last)
        if original != restored:
            raise ValueError("unstable restored target")
        changed[group] = original != zero
        hashes[group] = [original, zero, restored]
        for old, new in pairs.values():
            c.FreeTargetResource(new)
    for old, new in fixed:
        c.RemoveReplacement(old)
        c.FreeTargetResource(new)
    return dict(
        samples=samples,
        changed=changed,
        hashes=hashes,
        groups=job["groups"],
        pair=job["pair"],
    )


def cmd_native(frame, job):
    """Read the real native resource graph; event counters are milliseconds."""
    from pathlib import Path

    seen = {}
    draws = []
    found = {}
    folder = Path(job["out_dir"])
    for a in frame.actions:
        if not a.flags & (FLAG.Drawcall | FLAG.Dispatch):
            continue
        frame.c.SetFrameEvent(a.eventId, False)
        state = frame.c.GetPipelineState()
        kind = "cs" if a.flags & FLAG.Dispatch else "ps"
        stage = STAGES[kind]
        shader = state.GetShader(stage)
        if shader == NONE:
            continue
        if shader not in seen:
            raw = bytes(state.GetShaderReflection(stage).rawBytes)
            seen[shader] = fnv1a64(raw)
        h = seen[shader]
        bindings = [b for b in bound_textures(state, stage) if b[2] in frame.textures]
        vp = state.GetViewport(0)
        dest = frame.outputs(a)
        if kind == "cs":
            dest = [
                number(u.descriptor.resource)
                for u in state.GetReadWriteResources(stage)
                if u.descriptor.resource != NONE
            ]
        draws.append(
            dict(
                event=a.eventId,
                kind=kind,
                shader=h,
                bindings=bindings,
                outputs=dest,
                viewport=[vp.width, vp.height],
            )
        )
        if h in ("430b4f0e3525194c", "9a208f5ed445957d"):
            found["trace" if h == "430b4f0e3525194c" else "resolve"] = a.eventId
        if kind == "ps" and any(
            b[1] in ("reflectionMapLINEARSampler", "g_SSRtextureSml") for b in bindings
        ):
            dest_file = folder / (h + ".dxbc")
            if not dest_file.exists():
                dest_file.write_bytes(bytes(state.GetShaderReflection(stage).rawBytes))
    tex = {
        str(i): [t.width, t.height, t.format.Name()] for i, t in frame.textures.items()
    }
    actions = [
        [
            a.eventId,
            str(a.flags),
            number(a.copyDestination),
            number(a.copySource),
            frame.outputs(a),
        ]
        for a in frame.actions
        if a.flags & (FLAG.Clear | FLAG.Copy)
    ]
    sweeps = [
        {
            v.eventId: v.value.d * 1000
            for v in frame.c.FetchCounters([rd.GPUCounter.EventGPUDuration])
        }
        for _ in range(7)
    ]
    return dict(
        found=found,
        draws=draws,
        actions=actions,
        textures=tex,
        screen=tex[str(frame.screen)],
        samples=sweeps,
    )
