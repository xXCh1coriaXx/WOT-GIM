"""The cinema test takes a shader the filter knows, and says so when the client has none."""

import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from shadows.proxy import build_proxy

GRADING = "shaders/post_processing/wg_color_grading"


def archive(members: dict[str, bytes]) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as package:
        for name, data in members.items():
            package.writestr(name, data)
    return output.getvalue()


class ClientShaderTest(unittest.TestCase):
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
