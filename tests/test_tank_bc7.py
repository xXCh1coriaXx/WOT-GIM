"""BC7 (DX10 header) tank textures: every tier XI normal map ships this way."""
import unittest
import zipfile
from unittest import mock

from PIL import Image

from textures.scripts import build_mod as b
from textures.scripts import tank_packer
from textures.scripts.dds_pipeline import DX10_BC7_HEADER, _resize_dxt5nm
from textures.scripts.wot_common import build_dds_header, calc_dxt_mip_size
from tests.test_tank_lowmip_cache import TankBuildFixture


def _size(w, h, mips):
    return sum(calc_dxt_mip_size(max(1, w >> i), max(1, h >> i), "DX10") for i in range(mips))


def _bc7(w, h, mips, fill):
    return build_dds_header(w, h, mips, "DX10") + DX10_BC7_HEADER + bytes([fill]) * _size(w, h, mips)


class Bc7TankBuildTests(TankBuildFixture):
    def test_build_writes_bc7_and_keeps_stock_tail(self):
        stock_sd = _bc7(4, 4, 3, 0x5A)
        with zipfile.ZipFile(self.pkgdir / "src_hd.pkg", "w") as archive:
            archive.writestr("vehicles/british/GB01_Test/hull_ANM_hd.dds", _bc7(8, 8, 1, 0))
        with zipfile.ZipFile(self.pkgdir / "src.pkg", "w") as archive:
            archive.writestr("vehicles/british/GB01_Test/hull_ANM.dds", stock_sd)
        spec = dict(self.spec, textures=[("hull_ANM", "src_hd.pkg", 8, 8, 16, 16, "DX10", "ANM")])
        formats = []

        def encode(image, fmt, mips, *args, **kwargs):
            formats.append(fmt)
            levels = int(mips) or max(image.size).bit_length()
            return _bc7(*image.size, levels, 0x11)

        with mock.patch.object(tank_packer, "get_source_rgba", return_value=Image.new("RGBA", (16, 16))), \
             mock.patch.object(tank_packer, "_texconv_encode", side_effect=encode):
            out = b.build_texture_wotmod("test", game_dir=str(self.root), out_dir=str(self.out),
                                         cache_dir=str(self.out), tank_spec=spec, src_textures_dir=None)
        with zipfile.ZipFile(out) as archive:
            sd = archive.read("res/vehicles/british/GB01_Test/hull_ANM.dds")
            hd = archive.read("res/vehicles/british/GB01_Test/hull_ANM_hd.dds")
        self.assertEqual(set(formats), {"BC7_UNORM"})
        self.assertEqual((sd[128:148], hd[128:148]), (DX10_BC7_HEADER, DX10_BC7_HEADER))
        self.assertEqual(len(hd), 148 + _size(16, 16, 1))
        self.assertEqual(len(sd), 148 + _size(8, 8, 4))
        self.assertTrue(sd.endswith(stock_sd[148:]))

    def test_mip_resize_keeps_blue_only_when_asked(self):
        im = Image.new("RGBA", (8, 8), (0, 128, 99, 128))
        self.assertEqual(_resize_dxt5nm(im, (4, 4)).getpixel((0, 0))[2], 0)
        self.assertEqual(_resize_dxt5nm(im, (4, 4), keep_blue=True).getpixel((0, 0))[2], 99)

    def test_bc7_normal_maps_get_their_own_cache_entry(self):
        self.assertEqual(tank_packer.tank_cache_model("m", "ANM", "DX10"), "m+bc7")
        self.assertEqual(tank_packer.tank_cache_model("m", "ANM", "DXT5"), "m")
        self.assertEqual(tank_packer.tank_cache_model("m", "AM", "DX10"), "m")


if __name__ == "__main__":
    unittest.main()
