"""client_remap finds moved exe sites by their surrounding bytes. Synthetic exes only; no game files needed."""
import random
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "dev"))
import client_remap as cr  # noqa: E402


def make_pe(body: bytes, text_va: int = 0x1000) -> bytes:
    """Minimal PE: one .text section at file offset 0x400 holding `body`, one empty .rdata after it."""
    size = (len(body) + 0x1FF) & ~0x1FF
    header = bytearray(0x400)
    header[0x3C:0x40] = struct.pack("<I", 0x80)
    pe = 0x80
    header[pe:pe + 4] = b"PE\0\0"
    struct.pack_into("<H", header, pe + 6, 2)  # sections
    struct.pack_into("<I", header, pe + 8, 0x1234)  # timestamp
    struct.pack_into("<H", header, pe + 20, 0xF0)  # optional header size
    struct.pack_into("<I", header, pe + 24 + 56, 0x10000)  # image size
    table = pe + 24 + 0xF0
    rdata_va = text_va + ((len(body) + 0xFFF) & ~0xFFF)
    header[table:table + 40] = struct.pack("<8sIIII", b".text", len(body), text_va, size, 0x400) + bytes(16)
    header[table + 40:table + 80] = struct.pack("<8sIIII", b".rdata", 0, rdata_va, 0, 0x400 + size) + bytes(16)
    return bytes(header) + body.ljust(size, b"\0")


class ClientRemapTests(unittest.TestCase):
    def setUp(self):
        rng = random.Random(7)
        self.body = bytearray(rng.randbytes(0x6000))
        self.site = 0x400 + 0x2000  # file offset of a "patch site" inside .text
        self.old = make_pe(bytes(self.body))

    def test_site_is_found_after_code_is_inserted_before_it(self):
        inserted = rng_bytes(0x130)
        new = make_pe(bytes(self.body[:0x1000]) + inserted + bytes(self.body[0x1000:]))
        found = cr.locate(self.old, new, self.site, 8)
        self.assertEqual((found["status"], found["offset"]), ("ok", self.site + 0x130))

    def test_changed_rip_relative_bytes_around_the_site_still_match(self):
        body = bytearray(self.body)
        body[0x2000 - 4:0x2000] = b"\x11\x22\x33\x44"  # a displacement just before the site
        new = make_pe(b"\xcc" * 0x40 + bytes(body))
        found = cr.locate(self.old, new, self.site, 8)
        self.assertEqual((found["status"], found["offset"]), ("ok", self.site + 0x40))

    def test_unrelated_code_is_not_placed(self):
        new = make_pe(rng_bytes(0x6000, seed=99))
        self.assertEqual(cr.locate(self.old, new, self.site, 8)["status"], "manual")

    def test_pe_sections_convert_both_ways(self):
        pe = cr.Pe(self.old)
        self.assertEqual(pe.rva_of(0x400 + 0x10), 0x1010)
        self.assertEqual(pe.raw_of(0x1010), 0x410)
        self.assertEqual((pe.timestamp, pe.image_size), (0x1234, 0x10000))

    def test_cave_keeps_its_distance_from_the_section_end(self):
        body = bytes(self.body[:0x5000]).ljust(0x5100, b"\0")
        old = make_pe(body)
        new = make_pe(bytes(self.body[:0x5000]).ljust(0x5100, b"\0"))
        old_pe, new_pe = cr.Pe(old), cr.Pe(new)
        raw_end = old_pe.sections[0][3] + old_pe.sections[0][4]
        found = cr.locate_cave(old_pe, new_pe, new, raw_end - 0x40)
        self.assertEqual((found["status"], found["offset"]), ("ok", raw_end - 0x40))


def rng_bytes(count: int, seed: int = 3) -> bytes:
    return random.Random(seed).randbytes(count)


if __name__ == "__main__":
    unittest.main()
