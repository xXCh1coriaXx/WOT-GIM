"""Draws the camera studio's colours and letters on this PC, for the core mod. Nothing here runs in the game.

The engine ignores a box's colour, so every colour is a small texture. The letters come from a font
Windows ships, so no font file is copied around."""

import base64
import struct
from pathlib import Path
from typing import Dict

from textures.scripts.wot_common import TYPE_BLOB, TYPE_FLOAT, TYPE_INT, TYPE_SECTION, TYPE_STRING, BWNode, encode_packed_xml

# The app's own colours, from gui_static/styles.css.
COLOURS = {
    "back_drag": (16, 15, 13, 125),
    "back": (16, 15, 13, 240), "title": (27, 27, 25, 255), "control": (40, 40, 36, 255), "hover": (60, 59, 54, 255),
    "accent": (253, 81, 2, 255), "accent_hover": (255, 117, 55, 255), "knob": (249, 245, 225, 255),
    "line": (74, 73, 66, 255), "black": (0, 0, 0, 255), "grid": (255, 255, 255, 110),
}
WINDOWS_FONT = Path("C:/Windows/Fonts/bahnschrift.ttf")
FONT_STYLES = {"text": "Regular", "bold": "SemiBold"}
FONT_SIZES = (17, 22, 33)  # for screens 1080, 1440 and 2160 lines high
FIRST, LAST = 32, 126


def dds(width: int, height: int, rgba: bytes) -> bytes:
    """An uncompressed 32-bit texture without mip levels."""
    bgra = bytearray(rgba)
    bgra[0::4], bgra[2::4] = rgba[2::4], rgba[0::4]
    header = struct.pack("<7I44x", 124, 0x100F, height, width, width * 4, 0, 0)
    header += struct.pack("<2I4s5I", 32, 0x41, b"\0" * 4, 32, 0xFF0000, 0xFF00, 0xFF, 0xFF000000)
    return b"DDS " + header + struct.pack("<5I", 0x1000, 0, 0, 0, 0) + bytes(bgra)


def _node(name, kind, value=None, children=()):
    node = BWNode(name, kind, value)
    node.children.extend(children)
    return node


def font(style: str, size: int) -> tuple:
    """(font description, letters as a texture) in the engine's own format."""
    from PIL import Image, ImageDraw, ImageFont  # noqa: PLC0415

    letters = ImageFont.truetype(str(WINDOWS_FONT), size)
    letters.set_variation_by_name(FONT_STYLES[style])
    ascent, descent = letters.getmetrics()
    height, columns = ascent + descent + 2, 512
    places, x, y = [], 0, 0
    for code in range(FIRST, LAST + 1):
        width = max(1, round(letters.getlength(chr(code))))
        if x + width + 2 > columns:
            x, y = 0, y + height + 2
        places.append((x, y, width))
        x += width + 2
    rows = 64
    while rows < y + height:
        rows *= 2
    mask = Image.new("L", (columns, rows))
    pen = ImageDraw.Draw(mask)
    for code, (x, y, width) in zip(range(FIRST, LAST + 1), places):
        pen.text((x, y + 1), chr(code), font=letters, fill=255)
    white = Image.new("L", mask.size, 255)
    texture = dds(columns, rows, Image.merge("RGBA", (white, white, white, mask)).tobytes())

    def packed(numbers):  # four hex digits each, which the file stores as if they were base64
        return base64.b64decode("".join(f"{number:04x}" for number in numbers))
    made = _node("creation", TYPE_SECTION, children=(
        _node("sourceFont", TYPE_STRING, "Bahnschrift"), _node("sourceFontSize", TYPE_INT, -size),
        _node("startChar", TYPE_INT, FIRST), _node("endChar", TYPE_INT, LAST), _node("textureMargin", TYPE_STRING, "1.0")))
    generated = _node("generated", TYPE_SECTION, children=(
        _node("map", TYPE_STRING, f"system/fonts/wotgim_{style}_{size}.dds"),
        _node("mapDimensions", TYPE_FLOAT, (float(columns), float(rows))),
        _node("maxWidth", TYPE_INT, max(width for _, _, width in places)), _node("height", TYPE_INT, height),
        _node("uvs", TYPE_BLOB, packed([n for x, y, _ in places for n in (x, y)])),
        _node("widths", TYPE_BLOB, packed([width for _, _, width in places]))))
    return encode_packed_xml(_node("", TYPE_SECTION, children=(made, generated))), texture


def entries() -> Dict[str, bytes]:
    """Files for the core mod. Without the Windows font the window uses one of the game's."""
    files = {f"res/gui/wotgim_studio/{name}.dds": dds(4, 4, bytes(colour) * 16) for name, colour in COLOURS.items()}
    if WINDOWS_FONT.is_file():
        for style in FONT_STYLES:
            for size in FONT_SIZES:
                name = f"res/system/fonts/wotgim_{style}_{size}"
                files[name + ".font"], files[name + ".dds"] = font(style, size)
    return files
