# ruff: noqa: F821  # appended to capture_worker.py in qrenderdoc
"""Run inside qrenderdoc via the existing capture worker."""


def cmd_profile(frame, job):
    c = frame.c
    replacements = []
    for eid, path in job["pair"]:
        old = frame.go(eid).GetShader(STAGES["ps"])
        with open(path, "rb") as f:
            new, err = c.BuildTargetShader(
                "main",
                rd.ShaderEncoding.DXBC,
                f.read(),
                rd.ShaderCompileFlags(),
                STAGES["ps"],
            )
        if new == NONE:
            raise RuntimeError(err)
        c.ReplaceResource(old, new)
        replacements.append((old, new))
    try:
        samples = []
        for i in range(5):
            counters = c.FetchCounters([rd.GPUCounter.EventGPUDuration])
            samples.append({v.eventId: v.value.d * 1000 for v in counters})
        actions = [
            [a.eventId, str(a.flags), number(a.copyDestination), frame.outputs(a)]
            for a in frame.actions
            if a.flags & (FLAG.Clear | FLAG.Copy)
        ]
        return dict(samples=samples, actions=actions)
    finally:
        for old, new in replacements:
            c.RemoveReplacement(old)
            c.FreeTargetResource(new)
