"""Draws the camera studio's colours and letters on this PC, for the core mod. Nothing here runs in the game.

The engine ignores a box's colour, so every colour is a small texture. The letters come from a font
Windows ships, so no font file is copied around."""

import base64
import struct
from pathlib import Path

from textures.scripts.wot_common import TYPE_BLOB, TYPE_FLOAT, TYPE_INT, TYPE_SECTION, TYPE_STRING, BWNode, encode_packed_xml

# The app's own colours, from gui_static/css/tokens.css. A pair of colours shades from the top down.
# "mark" is drawn as the app's diamond.
COLOURS = {
    "back_drag": (28, 29, 24, 125), "back": (28, 29, 24, 244),
    "title": ((44, 43, 34, 255), (21, 21, 15, 255)),
    "control": ((52, 53, 43, 255), (33, 34, 28, 255)), "hover": ((74, 75, 62, 255), (48, 49, 40, 255)),
    "accent": ((216, 102, 26, 255), (143, 36, 6, 255)), "accent_hover": ((240, 128, 44, 255), (170, 52, 8, 255)),
    "knob": ((255, 246, 224, 255), (207, 200, 176, 255)),
    "fill": (255, 145, 61, 255), "gold": (240, 198, 108, 255), "mark": (240, 198, 108, 255),
    "edge": (92, 88, 66, 255), "line": (65, 63, 49, 255), "slot": (13, 14, 9, 255),
    "black": (0, 0, 0, 255), "grid": (255, 255, 255, 110),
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


def swatch(name: str) -> bytes:
    """The texture of one colour."""
    colour = COLOURS[name]
    if name == "mark":
        size, middle = 16, 7.5
        return dds(size, size, bytes(
            value for y in range(size) for x in range(size)
            for value in (*colour[:3], round(colour[3] * min(1.0, max(0.0, 8.5 - abs(x - middle) - abs(y - middle)))))))
    if isinstance(colour[0], tuple):
        top, bottom = colour
        return dds(4, 32, bytes(
            value for row in range(32)
            for value in [round(a + (b - a) * row / 31) for a, b in zip(top, bottom)] * 4))
    return dds(4, 4, bytes(colour) * 16)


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


def entries() -> dict[str, bytes]:
    """Files for the core mod. Without the Windows font the window uses one of the game's."""
    files = {f"res/gui/wotgim_studio/{name}.dds": swatch(name) for name in COLOURS}
    if WINDOWS_FONT.is_file():
        for style in FONT_STYLES:
            for size in FONT_SIZES:
                name = f"res/system/fonts/wotgim_{style}_{size}"
                files[name + ".font"], files[name + ".dds"] = font(style, size)
    return files
