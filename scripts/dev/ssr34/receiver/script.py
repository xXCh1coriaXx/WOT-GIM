"""Turn an exported chain.json into the flat token script read by bench.cpp."""

import json
import sys

import numpy as np
from native_export import ROOT, WATER, frames
from pathlib import Path

DXGI = dict(
    R32_FLOAT=41,
    R16G16B16A16_FLOAT=10,
    R11G11B10_FLOAT=26,
    B8G8R8A8_UNORM=87,
    R8G8B8A8_UNORM=28,
    BC3_UNORM=77,
    BC1_UNORM=71,
    BC7_UNORM=98,
    BC6_UFLOAT=95,
    R32G32B32_FLOAT=6,
    R32G32B32A32_FLOAT=2,
    R32G32_FLOAT=16,
    R32_UINT=42,
    R16G16_FLOAT=34,
    D24S8=45,
    D32_FLOAT=40,
)
CMP = dict(
    Never=1,
    Less=2,
    Equal=3,
    LessEqual=4,
    Greater=5,
    NotEqual=6,
    GreaterEqual=7,
    AlwaysTrue=8,
)
OP = dict(Keep=1, Zero=2, Replace=3, IncSat=4, DecSat=5, Invert=6, IncWrap=7, DecWrap=8)
BLEND = dict(
    Zero=1,
    One=2,
    SrcCol=3,
    InvSrcCol=4,
    SrcAlpha=5,
    InvSrcAlpha=6,
    DstAlpha=7,
    InvDstAlpha=8,
    DstCol=9,
    InvDstCol=10,
)
BOP = dict(Add=1, Subtract=2, ReversedSubtract=3, Minimum=4, Maximum=5)
TOPO = dict(TriangleList=4, TriangleStrip=5, PatchList_3CPs=35)
CULL = dict(NoCull=1, Front=2, Back=3)
ADDRESS = dict(Wrap=1, Mirror=2, ClampEdge=3)


def build(name, group="native"):
    folder = ROOT / group / name
    data = json.loads((folder / "chain.json").read_text())
    tex, lines, roles, redone = {}, [], {}, {}

    def alias(t):
        """External versions are immutable inputs. Chain textures keep one object each."""
        chain = "version" not in t
        key = (
            f"c{t['id']}{redone.get(t['id'], '')}"
            if chain
            else f"x{t['id']}_{t['version']}"
        )
        if key not in tex:
            tex[key] = dict(t, chain=chain)
        return key

    def target(s):
        t = dict(s["texture"])
        t.pop("version", None)
        if group == WATER and "prior" in s:
            # Other passes wrote the scene in between, so this draw starts from its own copy.
            redone[t["id"]] = f"_{s['event']}"
        key = alias(t)
        if "prior" in s and "files" not in tex[key]:
            tex[key].update(
                files=s["prior"]["files"],
                file_mips=s["prior"]["file_mips"],
                slices=s["prior"]["slices"],
            )
        return key

    for s in data["steps"]:
        if s["op"] == "clear":
            lines.append(["clear", s["event"], s["key"], target(s), *s["color"]])
        elif s["op"] == "copy":
            source = alias(s["source"])
            t = {
                k: v
                for k, v in s["source"].items()
                if k not in ("version", "files", "file_mips")
            }
            t.update(id=s["dest"], mips=1)
            lines.append(["copy", s["event"], s["key"], source, alias(t)])
        else:
            row = [
                "draw",
                s["event"],
                s["key"],
                target(s),
                s["dest_mip"],
                DXGI[s["dest_format"]],
                s["output"],
            ]
            row += s["viewport"] + [TOPO[s["topology"]], *s["args"]]
            b = s["blend"]
            on = b[0]
            row += (
                [int(on)]
                + (
                    [
                        BLEND[b[1]],
                        BLEND[b[2]],
                        BOP[b[3]],
                        BLEND[b[4]],
                        BLEND[b[5]],
                        BOP[b[6]],
                    ]
                    if on
                    else [2, 1, 1, 2, 1, 1]
                )
                + [b[7]]
            )
            r = s["raster"]
            row += [CULL[r[1]], int(r[2]), int(r[3])]
            assert r[0] == "Solid"
            d = s["depth_state"]
            row += [int(d[0]), CMP[d[1]], int(d[2]), int(d[3])]
            for f in d[4:6]:
                row += [OP[f[0]], OP[f[1]], OP[f[2]], CMP[f[3]], f[4], f[5], f[6]]
            v = s.get("dsv")
            assert not v or (
                v["format"] in ("D24S8", "D24S8_TYPELESS") and v["mip"] == 0
            ), v
            row += [v["file"], v["w"], v["h"]] if v else ["-", 0, 0]
            row += [len(s["layout"])] + [
                x
                for e in s["layout"]
                for x in (e[0], e[1], DXGI[e[2]], e[3], e[4], int(e[5]), e[6])
            ]
            row += [len(s["vbs"])] + [x for e in s["vbs"] for x in e]
            row += [1, *s["index"]] if s["index"] else [0]
            # Patches add hull and domain stages after the two that every draw has.
            for g in s["stages"].values():
                row += [g["shader"], len(g["cbs"])] + [x for c in g["cbs"] for x in c]
                row += [len(g["srvs"])]
                for x in g["srvs"]:
                    row += [x["slot"], alias(x["texture"])]
                row += [len(g["samplers"])]
                for x in g["samplers"]:
                    linear = [x[1], x[2], x[3]]
                    assert set(linear) in (
                        {"Linear"},
                        {"Point"},
                        {"Anisotropic"},
                        {"Linear", "Point"},
                    ), x
                    code = (
                        0x15
                        if set(linear) == {"Linear"}
                        else 0
                        if set(linear) == {"Point"}
                        else 0x14
                    )
                    assert not x[7] and not x[8], x
                    anisotropy = int(x[6]) if "Anisotropic" in linear else 0
                    code = 0x55 if anisotropy else code
                    row += [x[0], code | anisotropy << 16, ADDRESS[x[4]], ADDRESS[x[5]]]
            lines.append(row)
            srv = {x["name"]: alias(x["texture"]) for x in s["stages"]["ps"]["srvs"]}
            key = s["key"]
            if key == "depth":
                roles["fulldepth"] = srv["g_hierarchicalZMap"]
                roles["depth"] = target(s)
            elif key == "trace":
                roles.update(
                    gb0=srv["g_GBufferChannel0"],
                    gb1=srv["g_GBufferChannel1"],
                    hits=target(s),
                )
                roles["tracecb"] = s["stages"]["ps"]["cbs"]
            elif key == "resolve":
                roles.update(
                    ssr=target(s), previous=srv["g_colorSourceTexturePOINTSampler"]
                )
            elif key == "water_base":
                roles.update(lit=srv["g_inputSampler"], water=target(s))
            elif key == "water_filter":
                roles.setdefault("water2", target(s))
            elif key == "merge":
                assert srv["g_SSRtextureSml"] == roles["ssr"], (name, srv, roles)
            elif key == WATER:
                roles[f"scene{s['event']}"] = target(s)
            elif key == "cube":
                roles.setdefault("cubes", []).append(s["event"])
    out = []
    for key, t in tex.items():
        files = t.get("files", [])
        mips = t.get("file_mips", [])
        pairs = (
            [
                (m, sl, files[sl * len(mips) + i])
                for sl in range(t["slices"])
                for i, m in enumerate(mips)
            ]
            if files
            else []
        )
        out.append(
            [
                "tex",
                key,
                int(t["chain"]),
                t["w"],
                t["h"],
                1 if t["cube"] else t["mips"],
                t["slices"],
                DXGI[t["format"]],
                t.get("depth", int(t["cube"])),
                len(pairs),
            ]
            + [x for p in pairs for x in p]
        )
    for k, v in roles.items():
        if k == "tracecb":
            c = [np.fromfile(folder / file, "f").reshape(-1, 4) for _, file in v]
            eye = [*c[3][65][:3], c[3][70][0], *c[1][3][:2], c[3][28][0], c[3][29][1]]
            cam = np.concatenate(
                [c[3][36:40].ravel(), eye, c[3][:4].ravel(), c[3][20:24].ravel()]
            ).astype("f")
            assert cam.size == 56 and [slot for slot, _ in v] == [0, 1, 2, 3]
            cam.tofile(folder / "cam.bin")
        elif isinstance(v, str):
            out.append(["role", k, v])
    text = "\n".join(" ".join(map(str, row)) for row in out + lines) + "\nend\n"
    (folder / "chain.txt").write_text(text)
    return folder


if __name__ == "__main__":
    group = WATER if "--water" in sys.argv else "native"
    only = [a for a in sys.argv[1:] if a != "--water"]
    for row, ids in frames():
        n = Path(row["frame"]).stem.split("frame")[-1]
        if (group != WATER or WATER in ids) and (not only or n in only):
            print(build(n, group))
