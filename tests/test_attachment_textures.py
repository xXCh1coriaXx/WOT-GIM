import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from zipfile import ZIP_STORED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "textures" / "scripts"))
import attachment_textures as attachments
from wot_common import build_dds_header, calc_dxt_mip_size


def dds(width, height, mips, marker, *, hd=False):
    body = b"".join(bytes([marker + i]) * calc_dxt_mip_size(max(1, width >> i), max(1, height >> i), "DXT5")
                    for i in range(mips))
    return build_dds_header(width, height, mips, "DXT5", is_hd=hd) + body


class TestAttachmentTextures(unittest.TestCase):
    def test_build_split_and_unsplit_validate_and_reject_foreign(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "source.pkg"
            high = "content/items/hull_AM_hd.dds"
            low = "content/items/hull_AM.dds"
            normal = "content/items/box_ANM.dds"
            with ZipFile(pkg, "w") as zf:
                zf.writestr(high, dds(16, 16, 1, 4, hd=True))
                zf.writestr(low, dds(8, 8, 4, 5))
                zf.writestr(normal, dds(8, 8, 4, 10))
            assets = [dict(entry=high, package=str(pkg), width=16, height=16, split=True,
                           low=dict(entry=low, package=str(pkg))),
                      dict(entry=normal, package=str(pkg), width=8, height=8, split=False, low=None)]
            def fake(packages, package, entry, *args, **kwargs):
                source = packages[package].read(entry)
                info = attachments.checked_dds(source)
                factor = kwargs["eff_scale_override"]
                top = dds(info["width"] * factor, info["height"] * factor, factor.bit_length() - 1, 30)
                return source, info, top, attachments.checked_dds(top)
            with mock.patch.object(attachments, "upscaled_top", side_effect=fake), \
                 mock.patch.object(attachments, "upscaled_companion", side_effect=fake):
                output = attachments.build_attachment_wotmod(tmp, root / "out", assets)
                self.assertTrue(attachments.is_attachment_archive(output))
                self.assertTrue(attachments.attachment_archive_matches(output, assets)[0])
                original_read = ZipFile.read
                def metadata_only(zf, name, *args, **kwargs):
                    member = name.filename if hasattr(name, "filename") else name
                    if member.endswith(".dds"):
                        raise AssertionError("Fast verification read a full DDS")
                    return original_read(zf, name, *args, **kwargs)
                with mock.patch.object(ZipFile, "read", metadata_only):
                    self.assertTrue(attachments.attachment_archive_matches(output, assets, verify_members=False)[0])
                with ZipFile(output) as zf:
                    self.assertTrue(all(i.compress_type == ZIP_STORED for i in zf.infolist()))
                    members = {i.filename: zf.read(i) for i in zf.infolist()}
                corrupted = bytearray(members["res/" + normal])
                corrupted[-1] ^= 1
                members["res/" + normal] = bytes(corrupted)
                corrupt_path = root / "corrupt.wotmod"
                with ZipFile(corrupt_path, "w", compression=ZIP_STORED) as zf:
                    for name, data in members.items():
                        zf.writestr(name, data)
                self.assertTrue(attachments.attachment_archive_matches(corrupt_path, assets, verify_members=False)[0])
                self.assertFalse(attachments.attachment_archive_matches(corrupt_path, assets)[0])
                original = output.read_bytes()
                with ZipFile(pkg, "w") as zf:
                    zf.writestr(high, dds(16, 16, 1, 4, hd=True))
                    zf.writestr(low, dds(8, 8, 4, 6))
                    zf.writestr(normal, dds(8, 8, 4, 10))
                self.assertFalse(attachments.attachment_archive_matches(output, assets)[0])
                self.assertTrue(attachments.is_attachment_archive(output))
                with mock.patch.object(attachments, "upscaled_top", side_effect=RuntimeError("failure")):
                    with self.assertRaises(RuntimeError):
                        attachments.build_attachment_wotmod(tmp, root / "out", assets)
                self.assertEqual(output.read_bytes(), original)
                output.write_bytes(b"foreign")
                with self.assertRaisesRegex(ValueError, "unrecognized"):
                    attachments.build_attachment_wotmod(tmp, root / "out", assets)
                self.assertEqual(output.read_bytes(), b"foreign")

    def test_normal_requires_dxt5(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "source.pkg"
            entry = "content/items/box_ANM.dds"
            data = build_dds_header(8, 8, 1, "DXT1") + bytes(calc_dxt_mip_size(8, 8, "DXT1"))
            with ZipFile(path, "w") as zf:
                zf.writestr(entry, data)
            asset = dict(entry=entry, package=str(path), width=8, height=8, split=False, low=None)
            with self.assertRaisesRegex(ValueError, "requires DXT5"):
                attachments.build_attachment_wotmod(tmp, tmp, [asset])


if __name__ == "__main__":
    unittest.main()
