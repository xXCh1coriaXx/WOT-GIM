"""Trial only, not for merging: where the time of scenery shadows and TAA goes, own-tank shadows with boxes, water tiles.

    python step2.py <checkout> <SSR checkout> <shadow folder> <TAA folder> <bin folder> <new output folder>
"""
import math
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

checkout, ssr, shadow, taa, binaries, out = (Path(a).resolve() for a in sys.argv[1:7])
sys.path[:0] = [str(checkout), str(checkout / "shadows" / "proxy")]
import build_proxy  # noqa: E402
from shadows import asm_kernel  # noqa: E402

asm_kernel._read_chunks = asm_kernel._chunks  # the captured shader is ours, not a stock one
BASE = "90b49f1"
out.mkdir(parents=True)


def git(path):
    text = subprocess.run(["git", "-C", str(checkout), "show", f"{BASE}:{path}"], check=True, capture_output=True).stdout
    return text.decode().replace("\r\n", "\n")


def swap(text, *pairs):
    for old, new in pairs:
        if text.count(old) != 1:
            sys.exit(f"Not found once: {old}")
        text = text.replace(old, new)
    return text


def bench(exe, folder, name, shaders, runs=3):
    for _ in range(runs):
        subprocess.run([str(binaries / exe), str(folder), name, *map(str, shaders)], check=True)


def scenery():
    base = git("shadows/asm_soft.hlsl")
    near = "    [branch] if (useNear)\n    {\n"
    tile = "        float4 tile = nearIndex.SampleLevel(nearIndexSampler, nearAt.xy, level);\n"
    late = (
        ("            distance2[i] = dx * dx + dy * dy;\n", "            distance2[i] = float4(lo, hi);\n"),
        ("                // A blocker counts only", "                float4 near2 = distance2[j] * distance2[j];\n"
         "                distance2[j] = float4(near2.x + near2.w, near2.z + near2.w, near2.z + near2.y, near2.x + near2.y);\n"
         "                // A blocker counts only"),
    )
    once = ((tile, "        float4 tile = nearTile;\n        [branch] if (level > 0) "
             "tile = nearIndex.SampleLevel(nearIndexSampler, nearAt.xy, level);\n"),)
    sources = {
        "old": base, "old_again": base,
        "late_distance": swap(base, *late),
        "tile_once": swap(base, *once),
        "both": swap(base, *late, *once),
        "part_no_clouds": base.replace("#if CLOUDS >= 1\n    result.y", "#if 0\n    result.y"),
        "part_no_search": swap(base, (near + "        float z = rootTile", near.replace("useNear", "false") + "        float z = rootTile")),
        "part_no_filter": swap(base, (near + "        // 2. ", near.replace("useNear", "false") + "        // 2. ")),
        "part_no_search_or_filter": base.replace(near, near.replace("useNear", "false")),
        "part_nothing": swap(base, ("    float3 ray = input.ray", "    if (surface.w > -1) return surface;\n    float3 ray = input.ray")),
    }
    captured = (shadow / "asm.ps.dxbc").read_bytes()
    files = []
    for name, text in sources.items():
        source = out / f"asm_{name}.hlsl"
        source.write_text(text, encoding="ascii", newline="\n")
        asm_kernel.ASM_SOURCE = source
        files.append(source.with_suffix(".dxbc"))
        files[-1].write_bytes(asm_kernel.patch_asm_dxbc(captured, 15))
    print("== scenery shadows")
    bench("pass_bench.exe", shadow, "asm", files)


def own_tank():
    """The captured pass had no boxes. Put one around the tank pixels nearest to the camera."""
    folder = out / "sss"
    shutil.copytree(shadow, folder)
    lines = {int(p[2]): p for p in (line.split() for line in (folder / "sss.txt").read_text().splitlines()) if p[0] == "tex"}
    width, height = int(lines[0][4]), int(lines[0][5])
    depth = memoryview((folder / lines[0][3]).read_bytes()).cast("f")
    flags = (folder / lines[1][3]).read_bytes()
    view = (folder / "sss.ps.cb2").read_bytes()
    row = lambda c: struct.unpack_from("<4f", view, 16 * c)  # noqa: E731
    inverse, far = [row(4 + i) for i in range(4)], row(70)[0]
    px, py, jitter = row(28)[0], row(29)[1], row(30)
    points = []
    for y in range(0, height, 4):
        for x in range(0, width, 4):
            i = y * width + x
            z = abs(depth[i]) * far
            if flags[4 * i + 3] & 31 == 5 and 0.2 < z < 32:
                u, v = (x + 0.5) / width - 0.5 - 0.5 * jitter[0], (y + 0.5) / height - 0.5 + 0.5 * jitter[1]
                p = (u * z / (0.5 * px), v * z / (-0.5 * py), z)
                points.append((z, [sum(p[k] * inverse[k][a] for k in range(3)) + inverse[3][a] for a in range(3)]))
    print("== own-tank shadows; tank pixels within 32 m (one in 16 counted):", len(points))
    if points:
        points.sort()
        middle = points[len(points) // 20][1]
        mine = [p for _, p in points if math.dist(p, middle) < 7]
        low, high = [min(p[a] for p in mine) - 0.05 for a in range(3)], [max(p[a] for p in mine) + 0.05 for a in range(3)]
    else:  # no tank: a tank-sized box 12 m ahead only shows what the empty pass costs
        middle = [inverse[3][a] + 12 * inverse[2][a] for a in range(3)]
        low, high = [m - 2 for m in middle], [m + 2 for m in middle]
    print("box", [round(v, 2) for v in low + high])
    data = bytearray((folder / "sss.ps.cb0").read_bytes())
    struct.pack_into("<4I", data, 16, 1, 1, 0, 0)
    axes = [v for a in range(3) for v in (*(float(a == b) for b in range(3)), 2 / (high[a] - low[a]))]
    struct.pack_into("<16f", data, 32, *((a + b) / 2 for a, b in zip(low, high)), 0.0, *axes)
    (folder / "sss.ps.cb0").write_bytes(data)
    name = "own_tank_sss.hlsl"
    new = (checkout / "shadows/proxy" / name).read_bytes()
    for tag, text, entry, profile in (("old_ps", git(f"shadows/proxy/{name}").encode(), "main", "ps_5_0"),
                                      ("new_vs", new, "vs_main", "vs_5_0"), ("new_ps", new, "main", "ps_5_0")):
        (out / f"{tag}.dxbc").write_bytes(build_proxy.compile_hlsl(text, entry, profile, name))
    old = out / "old_ps.dxbc"
    bench("pass_bench.exe", folder, "sss", [old, old, f"{out / 'new_vs.dxbc'}+{out / 'new_ps.dxbc'}+4"])


def antialiasing():
    folder = out / "taa"
    shutil.copytree(taa, folder)
    manifest, found = next((m, f) for m in folder.glob("*.txt") if (f := re.search(r"^buffer 9 (\S+) 16\s*$", m.read_text(), re.M)))
    text = re.sub(r"^cb 1 .*\n", "", manifest.read_text(), flags=re.M)
    manifest.write_text(text.rstrip("\n") + f"\ncb 1 {found.group(1)}\n")
    base = "#define NVIDIA\n" + git("shadows/proxy/fast_taa.hlsl")
    sources = {
        "nvidia": base, "nvidia_again": base,
        "part_no_edge_search": swap(base, ("valid = !uncovered(pixel, uv, before, offset);\n    }\n\n    depthOut", "valid = false;\n    }\n\n    depthOut")),
        "part_no_moving_filter": swap(base, ("[branch] if (any(move != 0)) {", "[branch] if (false) {")),
        "part_no_old_mean": swap(base, ("dot(oldPoints.SampleLevel(linearClamp, seen - h, 0) + oldPoints.SampleLevel(linearClamp, seen + h, 0), 1.0 / 8)", "dot(p0, 0.25)")),
        "part_no_hue_reads": swap(base, ("max(input.SampleLevel(linearClamp, here - 0.5 * texel, 0).rgb, 1e-6)", "float3(here, 1)"),
                                  ("max(input.SampleLevel(linearClamp, here + 0.5 * texel, 0).rgb, 1e-6)", "float3(here, 2)")),
        "part_no_smoke_gather": swap(base, ("revealage.GatherRed(pointClamp, at) > SMOKY ? -l : l", "l")),
        "part_no_colour_gathers": swap(base, ("float4 red = input.GatherRed(pointClamp, at), green = input.GatherGreen(pointClamp, at), blue = input.GatherBlue(pointClamp, at);",
                                             "float4 red = at.x, green = at.y, blue = 0.5;")),
        "part_no_old_picture": swap(base, ("[branch] if (valid) {\n        if (speed", "[branch] if (false) {\n        if (speed")),
    }
    files = []
    for name, code in sources.items():
        files.append(out / f"taa_{name}.dxbc")
        files[-1].write_bytes(build_proxy.compile_hlsl(code.encode(), "cs_resolve", "cs_5_0", "fast_taa.hlsl"))
    print("== TAA V8 main pass")
    bench("dispatch_bench.exe", folder, manifest.stem, files)


def water():
    folder = out / "water"
    folder.mkdir()
    name = "ssr_v34_merge.hlsl"
    for tag, text in (("o", git(f"shadows/proxy/{name}").encode()), ("n", (ssr / "shadows/proxy" / name).read_bytes())):
        for entry in ("tile", "packet", "receivers"):
            (folder / f"{tag}_{entry}.dxbc").write_bytes(build_proxy.compile_hlsl(text, entry, "cs_5_0", name))
    print("== water recovery: whole screen (old) against water tiles (new)", flush=True)
    subprocess.run([str(binaries / "water_tiles.exe")], check=True, cwd=folder, env=os.environ)


for step in (scenery, own_tank, antialiasing, water):
    try:
        step()
    except Exception as error:  # noqa: BLE001 - one failing trial must not stop the others
        print("FAILED", step.__name__, repr(error))
    sys.stdout.flush()
