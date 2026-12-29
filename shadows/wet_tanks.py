"""Longer lasting wet hulls: the game's own dirt presets with a higher splash level and slower drying.

The client keeps one wet level per tank. In water it is the submerged share of the tank's height, about 0.2 in a ford, and
40 s later it is gone; a tank that stops in the water even dries there. The level is data, so this costs no GPU or CPU time.
"""

from pathlib import Path
import zipfile

from textures.scripts.packed_xml import PackedNode, parse_packed_xml, serialize_packed_xml

# Client package -> dirt presets of battle maps.
WET_PRESETS: dict[str, tuple[str, ...]] = {
    "17_munchen.pkg": ("maps/dirt_presets/dirt_preset_dirt_2.xml",),
    "shared_content-part1.pkg": ("maps/dirt_presets/dirt_preset_dirt_1.xml", "maps/dirt_presets/dirt_preset_snow_1.xml"),
    "shared_content-part3.pkg": ("maps/dirt_presets/dirt_preset_citymaps2.xml", "maps/dirt_presets/dirt_preset_wetmud.xml"),
    "shared_content_sandbox-part1.pkg": ("maps/dirt_presets/dirt_preset_citymaps.xml",
                                         "maps/dirt_presets/dirt_preset_drymud.xml"),
    "shared_content_sandbox-part2.pkg": ("maps/dirt_presets/dirt_preset_dust_1.xml",),
}
# The client picks these entries itself: 0 driving through water, 1 standing in it. (2 is standing on land.)
IN_WATER = (0, 1)
SPLASH_LEVEL = 0.35  # the hull shader soaks the lower hull at this level and fades to dry at the turret roof
DRYING_SECONDS = 150


def _text(value: float) -> bytes:
    return f"{value:.2f}".encode()


def soak_preset(stock: bytes) -> bytes:
    """A dirt preset whose tanks leave water with a wet lower hull and dry over DRYING_SECONDS."""
    magic, names, root = parse_packed_xml(stock)
    if serialize_packed_xml(magic, names, root) != stock:
        raise ValueError("The dirt preset does not survive a round trip")
    name = {text: index for index, text in enumerate(names)}

    def child(node: PackedNode, key: bytes) -> PackedNode | None:
        return next((c for c in node.children if c.name_idx == name.get(key, -1)), None)

    drying, kinds = child(root, b"dryingSpeed"), child(root, b"matkinds")
    if drying is None or drying.ctype != 1 or kinds is None or b"waterStrength" not in name:
        raise ValueError("Unexpected dirt preset")
    drying.own_data = _text(max(DRYING_SECONDS, float(drying.own_data)))
    soaked = set()
    for kind in kinds.children:
        number = child(kind, b"id")
        if number is None or (index := int.from_bytes(number.own_data, "little")) not in IN_WATER:
            continue
        level = child(kind, b"waterStrength")
        if level is None:
            level = PackedNode(name[b"waterStrength"], 1, 1, b"0", [])
            kind.children.append(level)
        level.own_data = _text(max(SPLASH_LEVEL, float(level.own_data)))
        soaked.add(index)
    if soaked != set(IN_WATER):
        raise ValueError(f"The dirt preset lacks water entries: {sorted(soaked)}")
    return serialize_packed_xml(magic, names, root)


def make_wet_tank_presets(client: Path) -> dict[str, bytes]:
    """Package entries (res/...) built from the client's own presets."""
    entries = {}
    for package, members in WET_PRESETS.items():
        with zipfile.ZipFile(client / "res" / "packages" / package) as archive:
            for member in members:
                entries[f"res/{member}"] = soak_preset(archive.read(member))
    return entries
