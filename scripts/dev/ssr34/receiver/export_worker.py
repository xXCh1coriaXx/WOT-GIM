# ruff: noqa: F821
"""Append to archived capture_worker.py in RenderDoc. Dump one native reflection chain with full draw state."""


def cmd_chain(frame, job):
    folder = job["out_dir"]
    os.makedirs(folder, exist_ok=True)
    c = frame.c
    chain = {int(e): k for k, v in job["ids"].items() for e in v}
    label = lambda v: str(v).split(".")[-1]  # noqa: E731
    owner = {}  # texture -> True while its contents come only from chain events
    files = {}
    steps = []

    def save(name, raw):
        if name not in files:
            with open(os.path.join(folder, name), "wb") as f:
                f.write(bytes(raw))
            files[name] = len(raw)
        return name

    def texture(tid, eid, mips=None):
        """Alias of the texture version visible to this event; dumped unless the chain produced it."""
        t = frame.textures[tid]
        info = dict(
            id=tid,
            w=t.width,
            h=t.height,
            mips=t.mips,
            slices=t.arraysize,
            format=t.format.Name(),
            cube=bool(t.cubemap),
            **(dict(depth=t.depth) if t.depth > 1 else {}),
        )
        if owner.get(tid) != "chain":
            info["version"] = owner.setdefault(tid, eid)
            info["file_mips"] = list(mips if mips is not None else range(t.mips))
            info["files"] = [
                save(
                    "t%d_%s_s%d_m%d.bin" % (tid, info["version"], s, m),
                    c.GetTextureData(t.resourceId, rd.Subresource(m, s, 0)),
                )
                for s in range(t.arraysize)
                for m in info["file_mips"]
            ]
        return info

    last = max(chain)
    for a in frame.actions:
        eid = a.eventId
        if eid > last:
            break
        if eid not in chain:
            # Clears and copies list the bound targets too, only their destination changes.
            moved = a.flags & (FLAG.Clear | FLAG.Copy | FLAG.Resolve | FLAG.GenMips)
            for tid in [number(a.copyDestination)] if moved else frame.outputs(a):
                owner.pop(tid, None)
            continue
        step = dict(event=eid, key=chain[eid])
        state = frame.go(eid)
        if a.flags & FLAG.Clear:
            tid = number(a.copyDestination)
            chunk = frame.structured.chunks[a.events[-1].chunkIndex]
            color = chunk.FindChild("ColorRGBA")
            step.update(
                op="clear",
                dest=tid,
                color=[color.GetChild(i).AsFloat() for i in range(4)],
            )
            t = frame.textures[tid]
            step["texture"] = dict(
                id=tid,
                w=t.width,
                h=t.height,
                mips=t.mips,
                slices=1,
                format=t.format.Name(),
                cube=False,
            )
            owner[tid] = "chain"
        elif a.flags & FLAG.Copy:
            step.update(
                op="copy",
                source=texture(number(a.copySource), eid),
                dest=number(a.copyDestination),
            )
            owner[number(a.copyDestination)] = "chain"
        else:
            tid = frame.outputs(a)[0]
            if owner.get(tid) != "chain":
                # Partial draws keep older texels, so dump the target as it was just before.
                frame.go(frame.actions[frame.actions.index(a) - 1].eventId)
                owner.pop(tid, None)
                step["prior"] = texture(tid, eid)
                state = frame.go(eid)
            d = c.GetD3D11PipelineState()
            step.update(op="draw", stages={})
            patches = (
                str(state.GetPrimitiveTopology()).split(".")[-1].startswith("Patch")
            )
            for name in ("vs", "ps", "hs", "ds") if patches else ("vs", "ps"):
                stage = STAGES[name]
                ref = state.GetShaderReflection(stage)
                raw = bytes(ref.rawBytes)
                cbs = []
                for i, block in enumerate(ref.constantBlocks):
                    b = state.GetConstantBlock(stage, i, 0).descriptor
                    cbs.append(
                        [
                            block.fixedBindNumber,
                            save(
                                "cb_%d_%s_%d.bin" % (eid, name, i),
                                c.GetBufferData(b.resource, b.byteOffset, b.byteSize),
                            ),
                        ]
                    )
                srvs = []
                for used in state.GetReadOnlyResources(stage):
                    res = used.descriptor.resource
                    if res == NONE or used.access.index >= len(ref.readOnlyResources):
                        continue
                    tid = number(res)
                    if tid not in frame.textures:
                        raise ValueError(
                            (
                                eid,
                                name,
                                "buffer SRV",
                                ref.readOnlyResources[used.access.index].name,
                            )
                        )
                    v = used.descriptor
                    cube = frame.textures[tid].cubemap
                    srvs.append(
                        dict(
                            slot=ref.readOnlyResources[
                                used.access.index
                            ].fixedBindNumber,
                            name=ref.readOnlyResources[used.access.index].name,
                            format=v.format.Name(),
                            first=v.firstMip,
                            count=v.numMips,
                            texture=texture(tid, eid, [0] if cube else None),
                        )
                    )
                samplers = []
                for used in state.GetSamplers(stage):
                    if used.access.index >= len(ref.samplers):
                        continue
                    s = used.sampler
                    samplers.append(
                        [
                            ref.samplers[used.access.index].fixedBindNumber,
                            label(s.filter.minify),
                            label(s.filter.magnify),
                            label(s.filter.mip),
                            label(s.addressU),
                            label(s.addressV),
                            s.maxAnisotropy,
                            s.mipBias,
                            s.minLOD,
                            min(s.maxLOD, 1e9),
                        ]
                    )
                step["stages"][name] = dict(
                    shader=save("%s_%s.dxbc" % (name, fnv1a64(raw)), raw),
                    cbs=cbs,
                    srvs=srvs,
                    samplers=samplers,
                )
            ia = d.inputAssembly
            used_slots = set()
            layout = []
            for e in ia.layouts:
                layout.append(
                    [
                        e.semanticName,
                        e.semanticIndex,
                        e.format.Name(),
                        e.inputSlot,
                        e.byteOffset,
                        bool(e.perInstance),
                        e.instanceDataStepRate,
                    ]
                )
                used_slots.add(e.inputSlot)
            vbs = []
            for slot in sorted(used_slots):
                b = ia.vertexBuffers[slot]
                if b.resourceId != NONE:
                    vbs.append(
                        [
                            slot,
                            b.byteStride,
                            b.byteOffset,
                            save(
                                "vb_%d_%d.bin" % (eid, slot),
                                c.GetBufferData(b.resourceId, 0, 0),
                            ),
                        ]
                    )
            index = None
            if a.flags & FLAG.Indexed:
                b = ia.indexBuffer
                index = [
                    b.byteStride,
                    b.byteOffset,
                    save("ib_%d.bin" % eid, c.GetBufferData(b.resourceId, 0, 0)),
                ]
            om = d.outputMerger
            blend = om.blendState.blends[0]
            ds = om.depthStencilState
            face = lambda f: [
                label(f.failOperation),
                label(f.depthFailOperation),
                label(f.passOperation),
                label(f.function),
                f.reference,
                f.compareMask,
                f.writeMask,
            ]  # noqa: E731
            target = state.GetOutputTargets()[0]
            depth = state.GetDepthTarget()
            rs = d.rasterizer.state
            vp = state.GetViewport(0)
            tid = frame.outputs(a)[0]
            t = frame.textures[tid]
            step.update(
                layout=layout,
                vbs=vbs,
                index=index,
                topology=label(state.GetPrimitiveTopology()),
                args=[
                    a.numIndices,
                    a.numInstances,
                    a.indexOffset,
                    a.baseVertex,
                    a.vertexOffset,
                    a.instanceOffset,
                ],
                viewport=[vp.x, vp.y, vp.width, vp.height, vp.minDepth, vp.maxDepth],
                dest=tid,
                dest_mip=target.firstMip,
                dest_format=target.format.Name(),
                texture=dict(
                    id=tid,
                    w=t.width,
                    h=t.height,
                    mips=t.mips,
                    slices=t.arraysize,
                    format=t.format.Name(),
                    cube=False,
                ),
                blend=[
                    bool(blend.enabled),
                    label(blend.colorBlend.source),
                    label(blend.colorBlend.destination),
                    label(blend.colorBlend.operation),
                    label(blend.alphaBlend.source),
                    label(blend.alphaBlend.destination),
                    label(blend.alphaBlend.operation),
                    int(blend.writeMask),
                ],
                raster=[
                    label(rs.fillMode),
                    label(rs.cullMode),
                    bool(rs.frontCCW),
                    bool(rs.depthClip),
                    bool(rs.scissorEnable),
                ],
                depth_state=[
                    bool(ds.depthEnable),
                    label(ds.depthFunction),
                    bool(ds.depthWrites),
                    bool(ds.stencilEnable),
                    face(ds.frontFace),
                    face(ds.backFace),
                ],
                output=save(
                    "out_%d.bin" % eid,
                    c.GetTextureData(
                        t.resourceId, rd.Subresource(target.firstMip, 0, 0)
                    ),
                ),
            )
            if depth.resource != NONE and (ds.depthEnable or ds.stencilEnable):
                if ds.depthWrites:
                    # The draw has to meet the depth it met in the game, not its own result.
                    frame.go(frame.actions[frame.actions.index(a) - 1].eventId)
                did = number(depth.resource)
                dt = frame.textures[did]
                step["dsv"] = dict(
                    id=did,
                    w=dt.width,
                    h=dt.height,
                    format=dt.format.Name(),
                    view=depth.format.Name(),
                    mip=depth.firstMip,
                    file=save(
                        "d%d_%d.bin" % (did, eid),
                        c.GetTextureData(
                            dt.resourceId, rd.Subresource(depth.firstMip, 0, 0)
                        ),
                    ),
                )
            owner[tid] = "chain"
        steps.append(step)
    return dict(steps=steps, bytes=sum(files.values()), files=len(files))
