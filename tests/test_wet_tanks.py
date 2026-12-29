"""Longer lasting wet hulls: which preset values change, what stays stock, and when the core package is rebuilt."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from shadows import wet_tanks  # noqa: E402
from shadows.foam_textures import FOAM_MEMBERS  # noqa: E402
from textures.scripts.packed_xml import PACKED_SECTION_MAGIC, PackedNode, parse_packed_xml, serialize_packed_xml  # noqa: E402
from unified.core import recipe  # noqa: E402

NAMES = [b"dryingSpeed", b"matkinds", b"matkind", b"id", b"waterStrength", b"soaking"]


def preset(drying=b"40.00", kinds=((0, None), (1, None), (2, b"0.0"), (101, b"0.02")), names=NAMES):
    """A dirt preset in the client's layout: a missing waterStrength in water, one on every ground."""
    def leaf(key, data, ctype=1):
        return PackedNode(NAMES.index(key), ctype, ctype, data, [])

    def section(key, children):
        return PackedNode(NAMES.index(key), 0, 1, b"", children)

    entries = [section(b"matkind", [
        leaf(b"id", bytes([index]) if index else b"", 2),
        *([] if water is None else [leaf(b"waterStrength", water)]),
        leaf(b"soaking", b"0.20"),
    ]) for index, water in kinds]
    root = PackedNode(-1, 0, 1, b"", [leaf(b"dryingSpeed", drying), section(b"matkinds", entries)])
    return serialize_packed_xml(PACKED_SECTION_MAGIC, list(names), root)


def values(raw):
    _, names, root = parse_packed_xml(raw)

    def read(node):
        return {names[c.name_idx]: c.own_data for c in node.children if not c.is_section}

    kinds = next(c for c in root.children if c.is_section)
    return read(root), {int.from_bytes(read(k)[b"id"], "little"): read(k) for k in kinds.children}


class WetTankTests(unittest.TestCase):
    def test_only_the_water_entries_and_the_drying_time_change(self):
        stock = preset()
        before, after = values(stock), values(wet_tanks.soak_preset(stock))
        self.assertEqual(float(after[0][b"dryingSpeed"]), wet_tanks.DRYING_SECONDS)
        for index in wet_tanks.IN_WATER:
            self.assertEqual(float(after[1][index].pop(b"waterStrength")), wet_tanks.SPLASH_LEVEL)
        self.assertEqual(after[1], before[1])

    def test_a_wetter_or_slower_preset_keeps_its_own_values(self):
        root, kinds = values(wet_tanks.soak_preset(preset(b"200", ((0, b"0.50"), (1, None)))))
        self.assertEqual(float(root[b"dryingSpeed"]), 200)
        self.assertEqual(float(kinds[0][b"waterStrength"]), 0.5)

    def test_unknown_presets_are_refused(self):
        for bad in (preset(kinds=((0, None), (2, b"0.0"))), preset(names=[b"other", *NAMES[1:]]), b"<xml/>"):
            with self.assertRaises(ValueError):
                wet_tanks.soak_preset(bad)

    def test_the_core_signature_follows_presets_and_foam_in_a_shared_package(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(recipe, "client_matches_manifest", return_value=True):
            packages = Path(tmp) / "res" / "packages"
            packages.mkdir(parents=True)

            def write(wet, foam):
                for package in {*wet_tanks.WET_PRESETS, *FOAM_MEMBERS}:
                    with zipfile.ZipFile(packages / package, "w") as archive:
                        for member in wet_tanks.WET_PRESETS.get(package, ()):
                            archive.writestr(member, wet)
                        for member in FOAM_MEMBERS.get(package, ()):
                            archive.writestr(member, foam)
                recipe._core_source_fingerprint.cache_clear()

            def signature(effects, surface):
                shadows = {"universal_atlas": True, "screen_space_reflections": True,
                           "water_effects": effects, "ssr_water_shader": surface}
                return recipe._core_config_signature(tmp, json.loads(json.dumps({"shadows": shadows, "tanks": []})))

            choices = ((False, False), (False, True), (True, False), (True, True))
            write(b"one", b"one")
            first = {choice: signature(*choice) for choice in choices}
            write(b"two", b"one")
            self.assertEqual({c for c in choices if signature(*c) != first[c]}, {(True, False), (True, True)})
            write(b"one", b"two")
            self.assertEqual({c for c in choices if signature(*c) != first[c]}, {(False, True), (True, True)})


if __name__ == "__main__":
    unittest.main()
