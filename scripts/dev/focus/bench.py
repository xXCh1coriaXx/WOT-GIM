"""Compile the production math verbatim, omitting D3D interception and device code."""

import ctypes as ct
import json
import subprocess
import sys
from pathlib import Path
import numpy as np

here = Path(__file__).resolve().parent
root = here.parents[2]
sys.path.insert(0, str(root))
from shadows.proxy.build_proxy import find_zig

out = root / "scratch/focus2"
baseline = "36e3a275aa9d1cf15339aa30c6d90a165075093b"


def build(name, frozen, variant="combined"):
    def source(ext, frozen=frozen):
        p = "shadows/proxy/sniper_focus." + ext
        if frozen:
            return subprocess.check_output(
                ["git", "show", baseline + ":" + p], cwd=root
            ).decode()
        return (root / p).read_text(encoding="utf-8")

    h, cpp = source("h"), source("cpp")

    def section(s, start, end):
        return s[s.index(start) : s.index(end, s.index(start))]

    if not frozen and variant != "combined":
        old = source("cpp", True)
        if variant == "parity":
            cpp, h = old, source("h", True)
        elif variant == "motion":
            cpp = (
                cpp[: cpp.index("int BinOf(")]
                + section(old, "int BinOf(", "void FocusPull::Update")
                + cpp[cpp.index("void FocusPull::Update") :]
            )
        elif variant == "coverage":
            cpp = (
                old[: old.index("int BinOf(")]
                + section(cpp, "int BinOf(", "void FocusPull::Update")
                + old[old.index("void FocusPull::Update") :]
            )
        else:
            raise ValueError(variant)

    body = "\n".join(
        [
            "#include <string.h>\n#include <math.h>\n#include <stdint.h>\nusing ULONGLONG = uint64_t;",
            section(h, "struct FocusPull", "class AimProbe"),
            "struct AimProbe { static constexpr unsigned kGridW=160, kGridH=90; };",
            section(h, "struct SliceInfo", "}  // namespace sniper_focus"),
            section(cpp, "constexpr float kMaxZoomTan", "using CornerFn"),
            section(cpp, "struct Vec3", "int CascadeIndex"),
            section(cpp, "bool DescribeSlice", "void Install("),
            (here / "driver.cpp").read_text(),
        ]
    )
    src = out / (name + ".cpp")
    src.write_text(body)
    dll = src.with_suffix(".dll")
    subprocess.run(
        [
            find_zig(),
            "c++",
            "-O2",
            "-fno-exceptions",
            "-fno-rtti",
            "-shared",
            src,
            "-o",
            dll,
        ],
        check=True,
        cwd=out,
    )
    lib = ct.CDLL(str(dll))
    if not frozen:
        assert lib.validate() == 0, "arcade guard or histogram bin differs from logf"
    fn = lib.step
    fn.argtypes = [ct.c_void_p, ct.c_float, ct.c_uint, ct.c_int, ct.c_void_p]
    fn.restype = ct.c_double
    return fn


def probe(key, row):
    w, h = row["w"], row["h"]
    vx, vy = json.loads((out / (key + ".size")).read_text())
    u, v = int(w * min(1, vx / (w // 2))), int(h * min(1, vy / (h // 2)))
    depth = abs(np.fromfile(out / (key + ".depth"), "<f4").reshape(h, w))
    flags = np.fromfile(out / (key + ".flag"), "u1").reshape(h, w)
    cw, ch = (u + 159) // 160, (v + 89) // 90
    x = np.arange(160)[:, None] * cw + np.arange(0, cw, 2)
    y = np.arange(90)[:, None] * ch + np.arange(0, ch, 2)
    mask = (y[:, :, None, None] < v) & (x < u)
    idx = np.ix_(y.clip(max=v - 1).ravel(), x.clip(max=u - 1).ravel())
    d = depth[idx].reshape(mask.shape)
    valid = mask & (d >= 15 / 25000) & (d < 1200 / 25000)
    tank = valid & (flags[idx].reshape(mask.shape) == 5)

    def total(a):
        return a.sum(axis=(1, 3))

    grid = np.zeros((90, 160, 4), "f")
    for i, m in [(0, tank), (2, valid)]:
        n = total(m)
        grid[..., i] = n / np.maximum(total(mask), 1)
        grid[..., i + 1] = np.where(
            n, 25000 * np.exp2(total(np.log2(np.where(m, d, 1))) / np.maximum(n, 1)), 0
        )
    # Independent scalar check including partially filled and empty edge cells.
    for j, i in [(0, 0), (45, 80), (89, 159), *np.argwhere(grid[..., 0] > 0)[:3]]:
        z = depth[j * ch : min(v, (j + 1) * ch) : 2, i * cw : min(u, (i + 1) * cw) : 2]
        f = flags[j * ch : min(v, (j + 1) * ch) : 2, i * cw : min(u, (i + 1) * cw) : 2]
        ok = (z >= 15 / 25000) & (z < 1200 / 25000)
        for k, sel in [(0, ok & (f == 5)), (2, ok)]:
            vals = z[sel].astype(float)
            np.testing.assert_allclose(
                grid[j, i, k : k + 2],
                [
                    len(vals) / max(z.size, 1),
                    25000 * np.exp(np.log(vals).mean()) if len(vals) else 0,
                ],
                rtol=5e-6,
            )
    return grid


if __name__ == "__main__":
    build("v1", True)
    build("current", False)
