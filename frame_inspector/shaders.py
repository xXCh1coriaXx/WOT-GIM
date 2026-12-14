"""What a shader is: which game files hold it, its readable code, and a template to edit it with."""

import ctypes
import io
import re
import struct
import zipfile
from pathlib import Path

from shadows.trace_analyze import dxbc_blobs

STOCK = "res/packages/shaders.pkg"


def _effects(archive: zipfile.ZipFile):
    for name in archive.namelist():
        if name.endswith(".fxo"):
            data = archive.read(name)
            try:
                data = zipfile.ZipFile(io.BytesIO(data)).read("effect")
            except (zipfile.BadZipFile, KeyError):
                pass
            yield name.split("shaders/", 1)[-1], data


def game_files(client: Path) -> dict[str, dict[str, list[str]]]:
    """{checksum inside the shader: {"stock": ["shadow/asm.10.dx11.fxo#35", ...], "mod": ["<package>: <file>#35"]}}"""
    found: dict[str, dict[str, list[str]]] = {}
    packages = [(client / STOCK, "stock"), *((path, "mod") for path in sorted(client.glob("mods/*/*.wotmod")))]
    for package, kind in packages:
        with zipfile.ZipFile(package) as archive:
            for name, effect in _effects(archive):
                for i, blob in enumerate(dxbc_blobs(effect)):
                    label = f"{name}#{i}" if kind == "stock" else f"{package.name}: {name}#{i}"
                    found.setdefault(blob[4:20].hex(), {"stock": [], "mod": []})[kind].append(label)
    return found


def stock_shader(client: Path, label: str) -> bytes:
    """The game's own version of "<file>#<number>"."""
    name, _, position = label.partition("#")
    with zipfile.ZipFile(client / STOCK) as archive:
        data = archive.read("shaders/" + name)
    try:
        data = zipfile.ZipFile(io.BytesIO(data)).read("effect")
    except (zipfile.BadZipFile, KeyError):
        pass
    return list(dxbc_blobs(data))[int(position)]


def listing(code: bytes) -> str:
    """Microsoft's readable form: named constants, bindings, signatures, then the instructions.

    It rounds numbers to 6 decimals, so 8.5e-06 reads 0.000009. The exact ones come from its other form, where they are bits."""
    exact = iter(_NUMBERS.findall(_disassemble(code, hex_numbers=True)))

    def restore(match):
        bits = next(exact, "").split(",")
        return "l(" + ",".join(_exact(shown, raw.strip()) for shown, raw in zip(match[1].split(","), bits)) + ")" \
            if len(bits) == match[1].count(",") + 1 else match[0]

    return _NUMBERS.sub(restore, _disassemble(code))


_NUMBERS = re.compile(r"\bl\(([^()]*)\)")


def _exact(shown: str, bits: str) -> str:
    if "." not in shown or not bits.startswith("0x"):
        return shown
    value = struct.unpack("<f", struct.pack("<I", int(bits, 16)))[0]
    if value == float(shown):
        return shown
    return shown[:len(shown) - len(shown.lstrip())] + f"{value:.9g}"


def unread(text: str) -> set[int]:
    """Slots of textures that the shader declares but no instruction uses."""
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("//")]
    declared = {int(n) for line in lines if line.lstrip().startswith("dcl_") for n in re.findall(r"\bt(\d+)\b", line)}
    return declared - {int(n) for line in lines if not line.lstrip().startswith("dcl_") for n in re.findall(r"\bt(\d+)\.", line)}


_SAMPLE = re.compile(r"^\s*(?P<op>sample\w*|gather4\w*|lod)\b.*?\bt(?P<t>\d+)\.\w+,\s*s(?P<s>\d+)(?:,\s*(?P<rest>.+?))?\s*$")


def sampler_uses(text: str) -> dict[int, list[dict]]:
    """{sampler slot: [{"texture": slot, "op": instruction, "extra": bias, LOD or gradients}]} from the code itself.

    sample_b carries a bias on top of the sampler's own, sample_l a fixed LOD, sample_d explicit gradients,
    and sample_c a comparison. Each pair is listed once."""
    out: dict[int, list[dict]] = {}
    for line in text.splitlines():
        if line.lstrip().startswith("//") or not (m := _SAMPLE.match(line)):
            continue
        op = m["op"].replace("_indexable", "").split("(")[0]
        use = {"texture": int(m["t"]), "op": op, **({"extra": m["rest"]} if m["rest"] else {})}
        if use not in out.setdefault(int(m["s"]), []):
            out[int(m["s"])].append(use)
    return out


def _disassemble(code: bytes, *, hex_numbers: bool = False) -> str:
    out = ctypes.c_void_p()
    result = ctypes.WinDLL("d3dcompiler_47.dll").D3DDisassemble(
        code, ctypes.c_size_t(len(code)), 0x80 if hex_numbers else 0, None, ctypes.byref(out))
    if result:
        raise ValueError(f"Not a readable shader (0x{result & 0xFFFFFFFF:08x})")
    table = ctypes.cast(ctypes.cast(out, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])
    pointer = ctypes.WINFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p)(table[3])
    size = ctypes.WINFUNCTYPE(ctypes.c_size_t, ctypes.c_void_p)(table[4])
    try:
        return ctypes.string_at(pointer(out), size(out)).decode("latin1").rstrip("\0")
    finally:
        release(out)


def _section(text: str, title: str) -> list[str]:
    """The comment lines under one heading, without the comment marks."""
    lines = [line[2:].removeprefix(" ").rstrip() for line in text.splitlines() if line.startswith("//")]
    try:
        start = next(i for i, line in enumerate(lines) if line.strip() == title)
    except StopIteration:
        return []
    end = next((i for i in range(start + 1, len(lines)) if re.fullmatch(
        r"(Buffer Definitions|Resource Bindings|Input signature|Patch Constant signature|Output signature):\s*", lines[i])),
        len(lines))
    return lines[start + 1:end]


_VARIABLE = re.compile(r"(?P<text>.*?)(?P<name>\w+)(?P<array>(\[\d+\])*);\s*// Offset:\s*(?P<offset>\d+)(?P<rest>.*)")


def _buffers(text: str) -> list[tuple[str, str, list[str]]]:
    """[(kind, name, body lines)] of every constant buffer and structured buffer."""
    out, body = [], None
    for line in _section(text, "Buffer Definitions:"):
        if head := re.match(r"(cbuffer|tbuffer|Resource bind info for) (.+)", line):
            body = []
            out.append((head[1], head[2].strip(), body))
        elif body is not None and line not in ("{", "}", "") and not re.match(r"\s+(=|0x)", line):
            body.append(line)
    return out


def unused(text: str) -> set[str]:
    """Constants the shader declares but never reads."""
    return {m["name"] for _, _, body in _buffers(text) for line in body
            if (m := _VARIABLE.match(line)) and "[unused]" in m["rest"]}


def bindings(text: str) -> list[dict]:
    rows = [line.split() for line in _section(text, "Resource Bindings:")]
    return [{"name": r[0], "type": r[1], "format": r[2], "dim": r[3], "register": r[4]}
            for r in rows if len(r) == 6 and not r[0].startswith(("-", "Name"))]


def _signature(text: str, title: str) -> list[dict]:
    rows = [re.match(r"(\w+)\s+(\d+)\s+([xyzw ]+?)\s+(\w+)\s+(\w+)\s+(\w+)", line) for line in _section(text, title)]
    return [{"name": r[1], "index": int(r[2]), "size": len(r[3].replace(" ", "")), "register": r[4], "type": r[6]}
            for r in rows if r and r[1] != "Name"]


def _without_repeats(body: list[str], known: set[str]) -> list[str]:
    """The listing spells a struct out at every use. HLSL wants it once, then just its name."""
    out, skipping, name = [], 0, ""
    for line in body:
        if skipping:
            skipping += line.count("{") - line.count("}")
            if "}" in line and skipping == 1:
                out.append(f"  {name}{line[line.index('}') + 1:]}")
                skipping = 0
            continue
        head = re.match(r"\s*struct (\w+)", line)
        if head and head[1] in known:
            skipping, name = 1 + line.count("{"), head[1]
            continue
        if head:
            known.add(head[1])
        out.append(line)
    return out


def template(text: str, stage: str) -> str:
    """HLSL that compiles and has the shader's own inputs, outputs, constants, textures and samplers."""
    registers = {b["name"]: b["register"] for b in bindings(text)}
    out = ["// Starting point for `frame.py try`. Everything is bound where the game binds it.",
           "// The original instructions are in the .asm.txt file next to this one. Write main() yourself.", ""]
    structs: set[str] = set()
    for kind, name, body in _buffers(text):
        if kind not in ("cbuffer", "tbuffer"):
            continue
        out.append(f"{kind} {name.strip('$')} : register({registers.get(name, 'cb0').replace('cb', 'b')})\n{{")
        depth = 0
        for line in _without_repeats(body, structs):
            depth += line.count("{")
            if not line.strip():
                continue
            m = _VARIABLE.match(line)
            closing = line.strip().startswith("}")
            depth -= closing
            if m and depth == 0:
                offset = int(m["offset"])
                place = f" : packoffset(c{offset // 16}{'.' + 'xyzw'[offset % 16 // 4] if offset % 16 else ''})"
                line = f"{m['text']}{m['name']}{m['array']}{place};" + ("  // not used here" if "[unused]" in m["rest"] else "")
            else:
                line = re.sub(r"\s*// Offset:.*", "", line)
            out.append(line)
        out.append("};\n")
    shapes = {"2d": "Texture2D", "2darray": "Texture2DArray", "cube": "TextureCube", "cubearray": "TextureCubeArray",
              "3d": "Texture3D", "1d": "Texture1D", "buf": "Buffer"}
    used: set[str] = {b["name"] for b in bindings(text) if not b["type"].startswith("sampler")}
    for b in bindings(text):
        if b["type"].startswith("sampler") and b["name"] in used:  # effect files reuse one name for several slots
            b["name"] = f"{b['name']}_{b['register']}"
        used.add(b["name"])
        if b["type"] == "sampler":
            out.append(f"SamplerState {b['name']} : register({b['register']});")
        elif b["type"] == "sampler_c":
            out.append(f"SamplerComparisonState {b['name']} : register({b['register']});")
        elif b["type"] == "texture" and b["dim"] in shapes:
            out.append(f"{shapes[b['dim']]}<{b['format']}> {b['name']} : register({b['register']});")
        elif b["type"] not in ("cbuffer", "tbuffer"):
            out.append(f"// {b['name']}: {b['type']} {b['dim']} at {b['register']}, declare it yourself if you need it")
    modes = {}
    for m in re.finditer(r"^dcl_input_ps\w*\s+((?:linear|constant|noperspective|centroid|sample|nointerpolation)\b[\w ]*?)\s+v(\d+)", text, re.M):
        mode = " ".join({"constant": "nointerpolation", "linear": ""}.get(w, w) for w in m[1].split()).strip()
        modes[m[2]] = mode + " " if mode else ""
    words = {"float": "float", "int": "int", "uint": "uint"}
    names = {}
    for title, struct in (("Input signature:", "Input"), ("Output signature:", "Output")):
        fields = _signature(text, title)
        out.append(f"\nstruct {struct}\n{{")
        for f in fields:
            semantic = f["name"] if f["name"].startswith("SV_") and f["index"] == 0 and not f["name"].startswith("SV_Target") \
                else f"{f['name']}{f['index']}"
            mode = modes.get(f["register"], "") if struct == "Input" and stage == "ps" and not f["name"].startswith("SV_") else ""
            size = "" if f["size"] == 1 else f["size"]
            out.append(f"    {mode}{words.get(f['type'], 'float')}{size} {semantic.lower()} : {semantic};")
        out.append("};")
        names[struct] = fields
    out += ["", "Output main(Input input)" if names["Input"] else "Output main()", "{", "    Output output = (Output)0;",
            "    return output;", "}", ""]
    return "\n".join(out)


def compile_errors(source: str, profile: str) -> str:
    """Compile HLSL here, so mistakes show up before a frame is opened. Empty when it compiles."""
    code, errors = ctypes.c_void_p(), ctypes.c_void_p()
    data = source.encode("utf-8")
    result = ctypes.WinDLL("d3dcompiler_47.dll").D3DCompile(
        data, ctypes.c_size_t(len(data)), b"shader", None, None, b"main", profile.encode(), 0, 0,
        ctypes.byref(code), ctypes.byref(errors))
    message = ""
    for blob in (code, errors):
        if not blob.value:
            continue
        table = ctypes.cast(ctypes.cast(blob, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
        if blob is errors and result:
            pointer = ctypes.WINFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p)(table[3])
            message = ctypes.string_at(pointer(blob)).decode("latin1")
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])(blob)
    return message or (f"Compile error 0x{result & 0xFFFFFFFF:08x}" if result else "")
