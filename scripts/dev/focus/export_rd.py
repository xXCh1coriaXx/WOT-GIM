"""Run inside the bundled qrenderdoc. Read only the first pyramid mip draw."""

import json, os, traceback
import renderdoc as rd

job = json.loads(os.environ["JOB"])
base = job["base"]
try:
    cap = rd.OpenCaptureFile()
    assert cap.OpenFile(job["capture"], "", None) == rd.ResultCode.Succeeded
    status, c = cap.OpenCapture(rd.ReplayOptions(), None)
    assert status == rd.ResultCode.Succeeded
    c.SetFrameEvent(job["event"], True)
    vp = c.GetPipelineState().GetViewport(0)
    ids = {
        int(str(t.resourceId).split("::")[-1]): t.resourceId for t in c.GetTextures()
    }
    for name in ("depth", "flag"):
        data = c.GetTextureData(ids[job[name]], rd.Subresource())
        assert len(data) == job["w"] * job["h"] * 4
        with open(base + "." + name, "wb") as f:
            f.write(data if name == "depth" else data[3::4])
    with open(base + ".size", "w") as f:
        json.dump([vp.width, vp.height], f)
    c.Shutdown()
    cap.Shutdown()
except BaseException:
    with open(base + ".err", "w") as f:
        f.write(traceback.format_exc())
    os._exit(1)
os._exit(0)
