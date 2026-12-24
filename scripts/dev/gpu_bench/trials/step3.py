"""Trial only, not for merging: scenery shadows and own-tank shadows, old against new.

    python step3.py <checkout> <shadow folder> <bin folder> <new output folder>
"""
import shutil
import struct
import subprocess
import sys
from pathlib import Path

checkout, shadow, binaries, out = (Path(a).resolve() for a in sys.argv[1:5])
sys.path[:0] = [str(checkout), str(checkout / "shadows" / "proxy")]
import build_proxy  # noqa: E402
from shadows import asm_kernel  # noqa: E402

asm_kernel._read_chunks = asm_kernel._chunks  # the captured shader is ours, not a stock one
BASE = "90b49f1"
out.mkdir(parents=True)


def git(path):
    text = subprocess.run(["git", "-C", str(checkout), "show", f"{BASE}:{path}"], check=True, capture_output=True).stdout
    return text.decode().replace("\r\n", "\n")


def bench(exe, folder, name, shaders, runs=3):
    for _ in range(runs):
        subprocess.run([str(binaries / exe), str(folder), name, *map(str, shaders)], check=True)


def scenery():
    captured = (shadow / "asm.ps.dxbc").read_bytes()
    files = []
    for name, text in (("old", git("shadows/asm_soft.hlsl").encode()), ("new", (checkout / "shadows/asm_soft.hlsl").read_bytes())):
        source = out / f"asm_{name}.hlsl"
        source.write_bytes(text)
        asm_kernel.ASM_SOURCE = source
        files.append(source.with_suffix(".dxbc"))
        files[-1].write_bytes(asm_kernel.patch_asm_dxbc(captured, 15))
    print("== scenery shadows", flush=True)
    bench("pass_bench.exe", shadow, "asm", [files[0], files[0], files[1]])


def own_tank():
    """The captured frame has no tank: paint a stepped one 12 m away over a ninth of the screen, with its box."""
    folder = out / "sss"
    shutil.copytree(shadow, folder)
    lines = {int(p[2]): p for p in (line.split() for line in (folder / "sss.txt").read_text().splitlines()) if p[0] == "tex"}
    width, height = int(lines[0][4]), int(lines[0][5])
    raw, flags = (bytearray((folder / lines[i][3]).read_bytes()) for i in (0, 1))
    depth = memoryview(raw).cast("f")
    view = (folder / "sss.ps.cb2").read_bytes()
    row = lambda c: struct.unpack_from("<4f", view, 16 * c)  # noqa: E731
    inverse, far = [row(4 + i) for i in range(4)], row(70)[0]
    px, py, jitter = row(28)[0], row(29)[1], row(30)
    for y in range(height // 3, height * 2 // 3):
        for x in range(width // 3, width * 2 // 3):
            i = y * width + x
            depth[i] = (12 + 0.3 * (x // 40 % 2) + 0.3 * (y // 40 % 2)) / far
            flags[4 * i + 3] = flags[4 * i + 3] & 0xE0 | 5
    (folder / lines[0][3]).write_bytes(raw)
    (folder / lines[1][3]).write_bytes(flags)
    points = []
    for y in range(0, height, 4):
        for x in range(0, width, 4):
            i = y * width + x
            z = abs(depth[i]) * far
            if flags[4 * i + 3] & 31 == 5 and 0.2 < z < 32:
                u, v = (x + 0.5) / width - 0.5 - 0.5 * jitter[0], (y + 0.5) / height - 0.5 + 0.5 * jitter[1]
                p = (u * z / (0.5 * px), v * z / (-0.5 * py), z)
                points.append((z, [sum(p[k] * inverse[k][a] for k in range(3)) + inverse[3][a] for a in range(3)]))
    print("== own-tank shadows; tank pixels within 32 m (one in 16 counted):", len(points), flush=True)
    low, high = [min(p[a] for _, p in points) - 0.05 for a in range(3)], [max(p[a] for _, p in points) + 0.05 for a in range(3)]
    print("box", [round(v, 2) for v in low + high], flush=True)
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


scenery()
own_tank()
