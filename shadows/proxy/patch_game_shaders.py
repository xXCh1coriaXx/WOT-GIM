"""Write shader_patches.h: the game's own compiled pixel shaders with a few words changed, for shader_patch.cpp.

Run it after changing an edit below, or when a game update changes one of these shaders:
    python shadows/proxy/patch_game_shaders.py [--client DIR]
An edit finds its place by the text of the game's instructions, and fails if that text is not there exactly once.
Then run build_proxy.py: it compares the picture of each patch with the game's.
"""

import argparse
import ctypes
import sys
from difflib import SequenceMatcher
from io import BytesIO
from pathlib import Path
from struct import pack, unpack
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from shadows.asm_kernel import _blob_bytes, _chunks  # noqa: E402
from shadows.effect import extract_stages  # noqa: E402
from shadows.shadow_kernel import _write_chunks  # noqa: E402

DEFAULT_CLIENT = Path(r"C:\Games\World_of_Tanks_EU")
OUTPUT = Path(__file__).with_name("shader_patches.h")
HEADER = """#pragma once

// Made by patch_game_shaders.py from the client's shaders. Each patch puts our version of one of the game's pixel shaders
// together from pieces of the game's own code, so all its maths stay, and a few new words: mostly branches around reads and
// maths that cannot change the pixel. build_proxy.py compares the pictures of each with the game's.
#include "shader_patch.h"

namespace shader_patch {

"""
NEW = 0xFFFF  # shader_patch::kNew

# Direct3D byte code: operations, and the first word of an operand
LT, MOV, NE, OR, EQ, TABLE = 49, 54, 57, 60, 24, 53
IF_NZ, ELSE, END_IF = 0x0304001F, [0x01000012], [0x01000015]
NUMBER, FOUR_NUMBERS = 0x4001, 0x4002


def bits(value: float) -> int:
    return unpack("<I", pack("<f", value))[0]


def write(register: int, channels: str) -> list[int]:
    return [0x00100002 | sum(1 << "xyzw".index(c) for c in channels) << 4, register]


def read(register: int, channels: str) -> list[int]:
    """One channel, or four of them in order."""
    if len(channels) == 1:
        return [0x0010000A | "xyzw".index(channels) << 4, register]
    return [0x00100006 | sum("xyzw".index(c) << 2 * i for i, c in enumerate(channels)) << 4, register]


def instruction(operation: int, *operands: list[int]) -> list[int]:
    words = [word for operand in operands for word in operand]
    return [operation | len(words) + 1 << 24, *words]


def disassemble(code: bytes) -> str:
    blob = ctypes.c_void_p()
    if ctypes.WinDLL("d3dcompiler_47.dll").D3DDisassemble(code, ctypes.c_size_t(len(code)), 0, None, ctypes.byref(blob)) < 0:
        raise ValueError("Direct3D cannot read this shader")
    return _blob_bytes(blob).decode()


class Shader:
    """A shader as a list of (text, words), one for each instruction."""

    def __init__(self, code: bytes) -> None:
        self.chunks = _chunks(code)
        self.kind = b"SHEX" if b"SHEX" in self.chunks else b"SHDR"
        words = unpack(f"<{len(self.chunks[self.kind]) // 4}I", self.chunks[self.kind])
        self.version, parts, at = words[0], [], 2
        while at < len(words):
            size = words[at + 1] if words[at] & 0x7FF == TABLE else words[at] >> 24 & 127
            parts.append(list(words[at:at + size]))
            at += size
        lines = [line.strip() for line in disassemble(code).splitlines() if not line.startswith(("//", "  {"))]
        lines = lines[next(i for i, line in enumerate(lines) if line.startswith("ps_")) + 1:]
        self.code = list(zip((line for line in lines if any(map(str.isalpha, line))), parts, strict=True))

    def find(self, start: str, *contains: str) -> int:
        found = [i for i, (line, _) in enumerate(self.code) if line.startswith(start) and all(part in line for part in contains)]
        if len(found) != 1:
            raise ValueError(f"{len(found)} instructions like {start!r} {contains}, not one")
        return found[0]

    def only_if(self, first: int, last: int, condition: list[int], otherwise: list[int]) -> None:
        """Run the instructions first to last only if the condition is not zero, and the other one if not."""
        self.code[last + 1:last + 1] = [("else", ELSE), ("", otherwise), ("endif", END_IF)]
        self.code.insert(first, ("if", [IF_NZ, *condition]))

    def build(self) -> bytes:
        words = [word for _, part in self.code for word in part]
        chunks = self.chunks | {self.kind: pack(f"<{len(words) + 2}I", self.version, len(words) + 2, *words)}
        code = _write_chunks(chunks)
        disassemble(code)
        return code


def zero(register: int, channels: str) -> list[int]:
    return instruction(MOV, write(register, channels), [FOUR_NUMBERS, 0, 0, 0, 0])


def rain(shader: Shader) -> None:
    """The rain and glitter block, if gloss (r7.w) is under 0.005 or the glitter limit, cb1[28].x, is under 0."""
    first = shader.find("add r9.xyz, -r8.xyzx, cb2[65].xyzx")
    block = shader.code[first:shader.find("mad r6.xyz, r5.xxxx, r10.xyzx, r9.xyzx") + 1]
    gloss = [part for part in block if part[0].startswith(("mad r7.w", "max r7.w", "mul r7.w", "ne r7.w", "and r7.w"))]
    if [part[0].split()[0] for part in gloss] != ["mad", "max", "mul", "ne", "and"]:
        raise ValueError("The gloss of the rain block is worked out in another way")
    rest = [part for part in block if part not in gloss]
    start = [*gloss, ("", instruction(LT, write(9, "x"), [0x0020800A, 1, 28], [NUMBER, 0])),
             ("", instruction(OR, write(9, "x"), read(9, "x"), read(7, "w")))]
    shader.code[first:first + len(block)] = start + rest
    first += len(start)
    shader.only_if(first, first + len(rest) - 1, read(9, "x"), instruction(MOV, write(5, "y"), read(1, "y")))


def tree_colours(shader: Shader) -> None:
    at = shader.find("sample_l", ", t1.")
    shader.only_if(at, at, read(11, "x"), zero(9, "xyzw"))


def light_through(shader: Shader) -> None:
    shader.only_if(shader.find("mul r2.yzw, r2.xxxx, r18.xxyz"), shader.find("and r2.yzw, r1.yyyy, r2.yyzw"), read(0, "w"), zero(2, "yzw"))


def one_mask_read(shader: Shader) -> None:
    """Slots 3 and 4 hold the same texture. Read it once, whole, into a new register."""
    at, again = shader.find("sample_l", ", t3."), shader.find("sample_l", ", t4.")
    registers = shader.find("dcl_temps")
    new = shader.code[registers][1][1]
    words = list(shader.code[at][1])
    target = next(i for i, word in enumerate(words) if not word >> 31) + 1
    words[target:target + 2] = write(new, "xyzw")
    texture = next(i for i in range(target + 2, len(words)) if words[i] >> 12 & 0xFF == 7)
    words[texture] = words[texture] & ~0xFF0 | 0xE40  # .xyzw
    shader.code[at] = ("", words)
    shader.code[again] = ("", instruction(MOV, write(2, "z"), read(new, "x")))
    shader.code.insert(at + 1, ("", instruction(MOV, write(3, "w"), read(new, "z"))))
    shader.code[registers] = ("", [shader.code[registers][1][0], new + 1])


def sky_light_layers(shader: Shader) -> None:
    """The volume at slot 6 becomes a layered texture, so depth 0.0625 + 0.125 * n becomes layer n."""
    volume, layered, reads = 5, 8, 0
    layers = {bits(0.0625 + 0.125 * n): bits(n) for n in range(8)}
    for line, words in shader.code:
        if line.startswith("dcl_resource_texture3d") and line.endswith("t6"):
            words[0] = words[0] & ~(31 << 11) | layered << 11
        elif line.startswith("sample") and "t6." in line:
            if words[1] >> 6 & 31 != volume:
                raise ValueError("A sky light read does not name a volume")
            words[1] = words[1] & ~(31 << 6) | layered << 6
            reads += 1
        elif line.startswith("mov r17.z"):
            words[1:] = [layers.get(word, word) for word in words[1:]]
    if reads != 7:
        raise ValueError(f"{reads} sky light reads, not 7")


def ground_layers(shader: Shader) -> None:
    """Read the two textures of a layer only where it has weight, or where none has: the game divides by zero there."""
    first, last = shader.find("sample", " r23.xyzw, v2.zwzz"), shader.find("div r26.xyzw, r24.xyzw, r4.wwww")
    weights = shader.code[first:last + 1]
    del shader.code[first:last + 1]
    weights.append(("", instruction(EQ, write(0, "w"), read(4, "wwww"), [NUMBER, 0])))
    weights += [("", instruction(NE, write(to, "xyzw"), read(weight, "xyzw"), [FOUR_NUMBERS, 0, 0, 0, 0])) for to, weight in ((21, 23), (22, 24))]
    weights += [("", instruction(OR, write(to, "xyzw"), read(to, "xyzw"), read(0, "wwww"))) for to in (21, 22)]
    start = next(i for i, (line, _) in enumerate(shader.code) if not line.startswith("dcl_"))
    shader.code[start:start] = weights
    # for each layer, the registers its reads from slots 3 and 2 go to
    layers = ((2, 7), (1, 0), (6, 9), (5, 4), (13, 18), (12, 10), (17, 20), (16, 15))
    for n, registers in enumerate(layers):
        at, second = (shader.find("sample_l", f" r{r}.xyzw, ", f", t{slot}.") for r, slot in zip(registers, (3, 2), strict=True))
        shader.code[at:at + 1] = [("if", [IF_NZ, *read(21 + n // 4, "xyzw"[n % 4])]), shader.code[at], shader.code.pop(second), ("else", ELSE),
                                  *(("", zero(r, "xyzw")) for r in registers), ("endif", END_IF)]


# name, effect and stage, what changed, name in the log, edits
PATCHES = (
    ("SkyLight", "std_effects/resolve_lighting", 131, (
        "the sky light volume at slot 6 is a layered texture (0.0625 + 0.125 * n becomes slice n).",
        "The rain and glitter block is only entered with gloss under 0.005 or a glitter limit under 0, the tree colour table only",
        "read for trees, and light shining through only worked out where there is any. The mask at slots 3 and 4 is read once, from 3.",
    ), "lighting", (rain, tree_colours, light_through, one_mask_read, sky_light_layers)),
    ("GroundTiles", "terrain/terrain2_5_virtual_texture", 15, (
        "only the ground layers that have weight at a pixel are read, of the eight that a tile can have.",
    ), "ground tile", (ground_layers,)),
)


def fnv1a(data: bytes) -> int:
    value = 0xCBF29CE484222325
    for byte in data:
        value = (value ^ byte) * 0x100000001B3 & 0xFFFFFFFFFFFFFFFF
    return value


def rows(items: list[str], count: int) -> str:
    return "".join(f"    {' '.join(items[i:i + count])}\n" for i in range(0, len(items), count))


def patch_text(stock: bytes, name: str, effect: str, stage: int, notes: tuple[str, ...], log_name: str, edits: tuple) -> str:
    shader = Shader(stock)
    for edit in edits:
        edit(shader)
    ours = shader.build()
    old, new = (unpack(f"<{len(code) // 4}I", code) for code in (stock, ours))
    pieces, added = [], []
    for tag, start, end, new_start, new_end in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag == "equal" and end - start >= 4:
            pieces.append((start, end - start))
        elif new_end > new_start:
            count = pieces.pop()[1] if pieces and pieces[-1][0] == NEW else 0
            pieces.append((NEW, count + new_end - new_start))
            added += new[new_start:new_end]
    if len(old) >= NEW:
        raise ValueError(f"{effect} #{stage} is too long")
    lines = "\n// ".join(notes)
    return (f"// {effect} #{stage}: {lines}\nconstexpr Piece k{name}Pieces[] = {{\n"
            + rows([f"{{{'kNew' if start == NEW else start}, {count}}}," for start, count in pieces], 8)
            + f"}};\nconstexpr uint32_t k{name}Words[] = {{\n" + rows([f"0x{word:08x}," for word in added], 10)
            + f"}};\nconstexpr Patch k{name} = {{0x{fnv1a(stock):016x}ull, \"{log_name}\", {len(stock)}, {len(ours)}, "
            f"k{name}Pieces, sizeof k{name}Pieces / sizeof(Piece), k{name}Words}};\n\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--client", type=Path, default=DEFAULT_CLIENT)
    client, text = parser.parse_args().client, HEADER
    with ZipFile(client / "res" / "packages" / "shaders.pkg") as package:
        for name, effect, stage, *rest in PATCHES:
            with ZipFile(BytesIO(package.read(f"shaders/{effect}.10.dx11.fxo"))) as file:
                text += patch_text(extract_stages(file.read("effect"))[stage], name, effect, stage, *rest)
    OUTPUT.write_text(text + "}  // namespace shader_patch\n", encoding="utf-8", newline="\n")
    print(f"Wrote {OUTPUT.name}: {len(PATCHES)} patches")


if __name__ == "__main__":
    main()
