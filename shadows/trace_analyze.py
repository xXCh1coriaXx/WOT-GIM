"""Read older frame captures (cap_* folders). New frames: frame_inspector/AGENT_GUIDE.md.

  python shadows/trace_analyze.py index <game_dir> [<game_dir> ...]   # shader hash -> effect table
  python shadows/trace_analyze.py summary <cap_dir>                  # passes, shaders, bias, dumps
  python shadows/trace_analyze.py png <cap_dir>                      # *.wtrc -> PNG previews
  python shadows/trace_analyze.py preview <cap_dir>                  # preview.png + summary.txt

The index hashes every DXBC blob in res/packages/shaders.pkg and in mods/<ver>/*.wotmod with
the proxy's FNV-1a 64, so draws.csv PS hashes resolve to "<effect>#<blob index>".
"""
from __future__ import annotations

import csv
import io
import json
import struct
import sys
import zipfile
from collections import Counter, OrderedDict
from pathlib import Path

INDEX_NAME = "shader_index.json"
DXGI_NAMES = {2: "RGBA32F", 10: "RGBA16F", 11: "RGBA16", 16: "RG32F", 24: "RGB10A2", 26: "R11G11B10F",
              27: "RGBA8", 28: "RGBA8", 29: "RGBA8_SRGB", 34: "RG16F", 39: "R32", 40: "D32F", 41: "R32F",
              44: "R24G8", 45: "D24S8", 46: "R24X8", 53: "R16", 54: "R16F", 55: "D16", 56: "R16",
              61: "R8", 87: "BGRA8", 91: "BGRA8_SRGB"}


def fnv1a64(data: bytes) -> int:
    h = 0xcbf29ce484222325
    for b in data:
        h = ((h ^ b) * 0x100000001b3) & 0xFFFFFFFFFFFFFFFF
    return h


def dxbc_blobs(data: bytes):
    o = 0
    while (o := data.find(b"DXBC", o)) >= 0 and o + 28 <= len(data):
        size = struct.unpack_from("<I", data, o + 24)[0]
        if 32 < size <= len(data) - o:
            yield data[o:o + size]
            o += size
        else:
            o += 4


def _index_zip(z: zipfile.ZipFile, tag: str, out: dict[str, str]) -> None:
    for name in z.namelist():
        if not name.endswith(".fxo"):
            continue
        fxo = z.read(name)
        try:
            effect = zipfile.ZipFile(io.BytesIO(fxo)).read("effect")
        except (zipfile.BadZipFile, KeyError):
            effect = fxo
        short = name.split("shaders/", 1)[-1]
        for i, blob in enumerate(dxbc_blobs(effect)):
            out.setdefault(f"{fnv1a64(blob):016x}", f"{tag}:{short}#{i}")


def build_index(game_dirs: list[Path]) -> dict[str, str]:
    out: dict[str, str] = {}
    for game in game_dirs:
        tag = "RU" if (game / "win64" / "Tanki.exe").is_file() else "EU"
        # Mods first: an overriding patched effect wins over the stock one of the same hash.
        for mod in sorted(game.glob("mods/*/*.wotmod")):
            with zipfile.ZipFile(mod) as z:
                _index_zip(z, f"{tag}-mod", out)
        with zipfile.ZipFile(game / "res" / "packages" / "shaders.pkg") as z:
            _index_zip(z, tag, out)
    return out


def read_wtrc(path: Path):
    import numpy as np
    raw = path.read_bytes()
    magic, _ver, w, h, fmt, bpp = struct.unpack_from("<6I", raw)
    if magic != 0x43525457:
        raise ValueError(f"{path} is not a WTRC dump")
    body = np.frombuffer(raw, dtype=np.uint8, offset=24).reshape(h, w, bpp)
    return fmt, body


def to_preview(fmt: int, body):
    """Grayscale/RGB preview in 0..255: depth stretched to its own range, colour clamped."""
    import numpy as np
    if fmt in (39, 40, 41):  # R32 / D32F / R32F
        img = body.view(np.float32)[..., 0]
    elif fmt in (53, 55, 56):  # 16-bit unorm depth
        img = body.view(np.uint16)[..., 0].astype(np.float32) / 65535
    elif fmt in (44, 45, 46):  # D24S8: low 24 bits
        img = (body.view(np.uint32)[..., 0] & 0xFFFFFF).astype(np.float32) / 0xFFFFFF
    elif fmt in (10, 54, 34):  # half floats
        img = body.view(np.float16).astype(np.float32)
        img = img[..., :3] if img.shape[-1] >= 3 else img[..., 0]
    elif fmt in (27, 28, 29, 87, 91, 61):
        return body[..., :3] if body.shape[-1] >= 3 else body[..., 0]
    else:
        return None
    finite = img[np.isfinite(img)]
    if finite.size == 0:
        return None
    lo, hi = np.percentile(finite, [0.5, 99.5])
    if img.ndim == 2:  # depth: stretch so near-plane detail is visible
        img = (img - lo) / max(hi - lo, 1e-9)
    return (np.clip(np.nan_to_num(img), 0, 1) * 255).astype(np.uint8)


def load_index(cap: Path) -> dict[str, str]:
    for candidate in (cap / INDEX_NAME, cap.parent / INDEX_NAME, Path(__file__).with_name(INDEX_NAME)):
        if candidate.is_file():
            return json.loads(candidate.read_text(encoding="utf-8"))
    return {}


def fmt_name(code: str) -> str:
    return DXGI_NAMES.get(int(code or 0), code)


def summary(cap: Path) -> None:
    index = load_index(cap)
    rows = list(csv.DictReader((cap / "draws.csv").open(encoding="ascii")))
    print(f"{cap.name}: {len(rows)} draws, {len(index)} indexed shaders")
    # Collapse consecutive draws to the same RT0/DSV into passes.
    passes: list[dict] = []
    for r in rows:
        key = (r["rt0"], r["dsv"])
        if not passes or passes[-1]["key"] != key:
            passes.append({"key": key, "first": r["draw"], "rows": []})
        passes[-1]["rows"].append(r)
    for p in passes:
        r0 = p["rows"][0]
        target = (f"RT {r0['rt0_w']}x{r0['rt0_h']} {fmt_name(r0['rt0_fmt'])}" if r0["rt0_w"] != "0"
                  else f"DS {r0['dsv_w']}x{r0['dsv_h']} {fmt_name(r0['dsv_fmt'])}")
        shaders = Counter(index.get(r["ps"], r["ps"]) for r in p["rows"])
        bias = Counter((r["depth_bias"], r["slope_bias"], r["bias_clamp"]) for r in p["rows"])
        vps = Counter((r["vp_x"], r["vp_y"], r["vp_w"], r["vp_h"]) for r in p["rows"])
        print(f"\n#{p['first']:>5} {len(p['rows']):>4} draws  {target}")
        for name, n in shaders.most_common(6):
            print(f"        ps {n:>4}  {name}")
        if any(b != ("0", "0.0000", "0.0000") for b in bias):
            print("        bias " + ", ".join(f"{d}/{s}/{c} x{n}" for (d, s, c), n in bias.most_common(4)))
        if len(vps) > 1 or r0["rt0_w"] == "0":
            print("        vp " + ", ".join(f"{x},{y} {w}x{h} x{n}" for (x, y, w, h), n in vps.most_common(6)))
        srvs = OrderedDict()
        for r in p["rows"]:
            for item in filter(None, r["srvs"].split(";")):
                slot, _ptr, size, fmt, flags = item.split(":")
                srvs.setdefault(slot, f"{slot}={size} {fmt_name(fmt)}{' depth' if int(flags, 16) & 0x40 else ''}")
        if srvs:
            print("        srv " + "  ".join(srvs.values()))
    dumps = sorted(p.name for p in cap.glob("*.wtrc"))
    print(f"\n{len(dumps)} texture dumps, {len(list(cap.glob('cb_*.bin')))} constant-buffer dumps")


def pngs(cap: Path) -> None:
    from PIL import Image
    for path in sorted(cap.glob("*.wtrc")):
        fmt, body = read_wtrc(path)
        img = to_preview(fmt, body)
        if img is None:
            print(f"skip {path.name} (format {fmt})")
            continue
        out = path.with_suffix(".png")
        Image.fromarray(img).save(out)
        print(f"{out.name}  {img.shape[1]}x{img.shape[0]}  {fmt_name(str(fmt))}")


def preview(cap: Path) -> None:
    """Write preview.png (the frame after tone mapping, before the UI) and summary.txt."""
    import contextlib
    from PIL import Image
    index = load_index(cap)
    for path in sorted(cap.glob("rt_d*_o0_*.wtrc")):
        if index.get(path.stem.rsplit("_", 1)[-1], "").split(":", 1)[-1].startswith("hdr/combined_hdr_resolve"):
            fmt, body = read_wtrc(path)
            rgb = body[..., [2, 1, 0]] if fmt in (87, 91) else body[..., :3]
            Image.fromarray(rgb).save(cap / "preview.png")
            break
    with (cap / "summary.txt").open("w", encoding="utf-8") as out, contextlib.redirect_stdout(out):
        summary(cap)


def main(argv: list[str]) -> None:
    if len(argv) < 2 or argv[0] not in ("index", "summary", "png", "preview"):
        sys.exit(__doc__)
    if argv[0] == "index":
        out = build_index([Path(a) for a in argv[1:]])
        target = Path(__file__).with_name(INDEX_NAME)
        target.write_text(json.dumps(out, indent=0, sort_keys=True), encoding="utf-8")
        print(f"{len(out)} shader blobs -> {target}")
    elif argv[0] == "summary":
        summary(Path(argv[1]))
    elif argv[0] == "preview":
        preview(Path(argv[1]))
    else:
        pngs(Path(argv[1]))


if __name__ == "__main__":
    main(sys.argv[1:])
