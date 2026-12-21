"""Inspect a single already-submitted static draw in a stored RenderDoc capture.

Post-VS geometry is evidence of offline access, and requires RenderDoc replay;
this script never uses the results in the observation cache.
"""

import json, os, time, traceback
import renderdoc as rd


def run(job):
    start = time.perf_counter()
    cap = rd.OpenCaptureFile()
    assert cap.OpenFile(job["capture"], "", None) == rd.ResultCode.Succeeded
    status, controller = cap.OpenCapture(rd.ReplayOptions(), None)
    assert status == rd.ResultCode.Succeeded
    opened = time.perf_counter()
    results = []
    for event in job["events"]:
        controller.SetFrameEvent(event, False)
        begin = time.perf_counter()
        mesh = controller.GetPostVSData(0, 0, rd.MeshDataStage.VSOut)
        fetch = time.perf_counter()
        row = dict(
            event=event,
            postvs_seconds=fetch - begin,
            num_indices=mesh.numIndices,
            vertex_stride=mesh.vertexByteStride,
            index_stride=mesh.indexByteStride,
            vertex_offset=mesh.vertexByteOffset,
            index_offset=mesh.indexByteOffset,
            topology=str(mesh.topology),
            vertex_resource=str(mesh.vertexResourceId),
            index_resource=str(mesh.indexResourceId),
        )
        if mesh.vertexResourceId != rd.ResourceId.Null():
            # Read at most the returned post-VS vertex span. Index range may be
            # sparse, so obtain the entire post-VS resource for this small draw.
            vb = controller.GetBufferData(
                mesh.vertexResourceId, mesh.vertexByteOffset, 0
            )
            row["vertex_bytes"] = len(vb)
            with open(
                os.path.join(job["out"], f"draw-{event}-postvs.bin"), "wb"
            ) as file:
                file.write(vb)
        if mesh.indexResourceId != rd.ResourceId.Null():
            ib = controller.GetBufferData(
                mesh.indexResourceId,
                mesh.indexByteOffset,
                mesh.numIndices * mesh.indexByteStride,
            )
            row["index_bytes"] = len(ib)
            with open(
                os.path.join(job["out"], f"draw-{event}-index.bin"), "wb"
            ) as file:
                file.write(ib)
        row["readback_seconds"] = time.perf_counter() - fetch
        results.append(row)
    controller.Shutdown()
    cap.Shutdown()
    return dict(open_seconds=opened - start, draws=results)


try:
    job = json.load(open(os.environ["FRAME_JOB"]))
    answer = run(job)
except BaseException:
    answer = {"crash": traceback.format_exc()}
with open(job["result"], "w") as file:
    json.dump(answer, file)
os._exit(0)
