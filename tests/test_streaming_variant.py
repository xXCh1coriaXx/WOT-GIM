import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "textures" / "scripts"))
import streaming_variant as sv  # noqa: E402
from wot_common import (  # noqa: E402
    TYPE_BLOB, TYPE_INT, TYPE_SECTION, TYPE_STRING, BWNode, decode_packed_xml, encode_packed_xml, write_wotmod_stored,
)


def packed(**values) -> bytes:
    root = BWNode("root", TYPE_SECTION)
    for path, (kind, value) in values.items():
        root.set_value(path.replace("__", "/"), value, kind)
    return encode_packed_xml(root)


class StreamingVariantTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.core = self.root / "core.wotmod"
        self.entries = [
            ("meta.xml", b"<root><id>local.wotunified.v1.core</id></root>"),
            (sv.STREAMING, packed(loadrate=(TYPE_INT, 120), nolimits=(TYPE_INT, 8192))),
            (sv.ENGINE, packed(renderer__StreamedTexturePrecache__Mode=(TYPE_STRING, "OFF"),
                               renderer__maxDetailDistance=(TYPE_INT, 150))),
            ("res/shaders/x.fxo", b"\x00shader bytes"),
        ]
        write_wotmod_stored(str(self.core), self.entries)
        self.stock = self.root / "engine_config.xml"
        self.stock.write_bytes(packed(renderer__StreamedTexturePrecache__Mode=(TYPE_BLOB, b"\x01D\xce")))

    def test_only_the_named_setting_changes(self):
        path, read_back = sv.make_variant(str(self.core), str(self.stock), str(self.root / "out"), 60, "OFF")
        self.assertEqual(read_back, {"loadrate": 60, "precache": "OFF"})
        self.assertTrue(path.endswith(str(Path("loadrate60_precacheoff") / "zzz_wotgim_core.wotmod")))
        with zipfile.ZipFile(path) as archive:
            self.assertEqual(archive.namelist(), [name for name, _ in self.entries])
            self.assertTrue(all(i.compress_type == zipfile.ZIP_STORED for i in archive.infolist()))
            for name, data in self.entries:
                if name != sv.STREAMING:
                    self.assertEqual(archive.read(name), data, name)
            self.assertEqual(decode_packed_xml(archive.read(sv.STREAMING)).find_value("nolimits"), 8192)

    def test_stock_precache_copies_the_games_own_node(self):
        path, read_back = sv.make_variant(str(self.core), str(self.stock), str(self.root / "out"), 90, "STOCK")
        self.assertEqual(read_back, {"loadrate": 90, "precache": b"\x01D\xce"})
        with zipfile.ZipFile(path) as archive:
            engine = decode_packed_xml(archive.read(sv.ENGINE))
        self.assertEqual(engine.find(sv.PRECACHE).val_type, TYPE_BLOB)
        self.assertEqual(engine.find_value("renderer/maxDetailDistance"), 150)

    def test_inspection_reads_values_and_changed_entries_back(self):
        path, _ = sv.make_variant(str(self.core), str(self.stock), str(self.root / "out"), 90, "STOCK")
        self.assertEqual(sv.inspect_variant(str(self.core), path),
                         {"changed": [sv.STREAMING, sv.ENGINE], "loadrate": 90, "precache": b"\x01D\xce",
                          "precache_type": "blob"})
        same, _ = sv.make_variant(str(self.core), str(self.stock), str(self.root / "out"), 120, "OFF")
        inspected = sv.inspect_variant(str(self.core), same)
        self.assertEqual((inspected["changed"], inspected["precache"], inspected["precache_type"]), ([], "OFF", "string"))
        short = self.root / "short.wotmod"
        write_wotmod_stored(str(short), self.entries[:2])
        with self.assertRaises(ValueError):
            sv.inspect_variant(str(self.core), str(short))

    def test_wrong_packed_values_never_replace_a_valid_variant(self):
        args = (str(self.core), str(self.stock), str(self.root / "out"), 90, "STOCK")
        path, _ = sv.make_variant(*args)
        original = Path(path).read_bytes()
        for member, setting in ((sv.STREAMING, "loadrate"), (sv.ENGINE, "precache")):
            def corrupt(candidate, entries):
                data = dict(entries)
                data[member] = dict(self.entries)[member]
                write_wotmod_stored(candidate, data.items())

            with self.subTest(setting=setting), patch.object(sv, "write_wotmod_stored", corrupt):
                with self.assertRaisesRegex(ValueError, setting + " readback mismatch"):
                    sv.make_variant(*args)
                self.assertEqual(Path(path).read_bytes(), original)

    def test_bad_requests_are_refused(self):
        for rate, mode in ((0, "OFF"), (60, "AUTO")):
            with self.subTest(rate=rate, mode=mode), self.assertRaises(ValueError):
                sv.make_variant(str(self.core), str(self.stock), str(self.root / "out"), rate, mode)
        write_wotmod_stored(str(self.core), self.entries[:1])
        with self.assertRaises(ValueError):
            sv.make_variant(str(self.core), str(self.stock), str(self.root / "out"), 60, "OFF")


if __name__ == "__main__":
    unittest.main()
