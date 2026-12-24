"""Effects are found under the name each client gives them, and an unknown colour grading shader is reported."""

import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from shadows.client_shaders import read_fxo
from shadows.proxy import build_proxy

GRADING = "shaders/post_processing/wg_color_grading"


def archive(members: dict[str, bytes]) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as package:
        for name, data in members.items():
            package.writestr(name, data)
    return output.getvalue()


class ClientShaderTest(unittest.TestCase):
    def find(self, members: dict[str, bytes]) -> tuple[str, bytes]:
        with zipfile.ZipFile(io.BytesIO(archive(members))) as package:
            return read_fxo(package, f"{GRADING}.10.dx11.fxo")

    def test_exact_name_wins(self):
        self.assertEqual(self.find({f"{GRADING}.1.dx11.fxo": b"new", f"{GRADING}.10.dx11.fxo": b"old"}),
                         (f"{GRADING}.10.dx11.fxo", b"old"))

    def test_merged_name_is_used_when_the_pair_is_gone(self):
        self.assertEqual(self.find({f"{GRADING}.1.dx11.fxo": b"new"}), (f"{GRADING}.1.dx11.fxo", b"new"))

    def test_missing_effect_is_an_error(self):
        with self.assertRaisesRegex(KeyError, "wg_color_grading"):
            self.find({"shaders/other.1.dx11.fxo": b""})

    def grading(self, stages: list[bytes], known: set[int]) -> bytes:
        with tempfile.TemporaryDirectory() as folder:
            packages = Path(folder, "res/packages")
            packages.mkdir(parents=True)
            (packages / "shaders.pkg").write_bytes(archive({f"{GRADING}.1.dx11.fxo": archive({"effect": b""})}))
            with mock.patch("shadows.effect.extract_stages", return_value=stages), \
                 mock.patch.object(build_proxy, "grading_shader_hashes", return_value=known):
                return build_proxy.extract_grading_dxbc(Path(folder))

    def test_grading_shader_is_chosen_by_hash(self):
        self.assertEqual(self.grading([b"other", b"a"], {0xaf63dc4c8601ec8c}), b"a")  # FNV-1a 64 of "a"

    def test_unknown_grading_shaders_are_reported(self):
        with self.assertRaisesRegex(RuntimeError, r"none of the 1 shaders in .*wg_color_grading\.1"):
            self.grading([b"other"], {0xaf63dc4c8601ec8c})

    def test_grading_table_is_read_from_the_source(self):
        hashes = build_proxy.grading_shader_hashes()
        self.assertEqual(len(hashes), 11)
        self.assertIn(0xbfd4967ff82a6766, hashes)


if __name__ == "__main__":
    unittest.main()
