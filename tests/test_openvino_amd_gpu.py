import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "textures", "scripts"))

import ov_upscaler  # noqa: E402


class _FakeCore:
    def __init__(self, props):
        self.props = props
        self.compiled = []

    def get_property(self, dev, prop):
        return self.props.get((dev, prop), "")

    def compile_model(self, xml_path, device, config):
        self.compiled.append((os.path.basename(xml_path), device, dict(config)))
        return object()


AMD = {("GPU", "DEVICE_ARCHITECTURE"): "GPU: vendor=0x1002 arch=gfx1201", ("GPU", "FULL_DEVICE_NAME"): "gfx1201 (dGPU)"}
INTEL = {("GPU", "DEVICE_ARCHITECTURE"): "GPU: vendor=0x8086", ("GPU", "FULL_DEVICE_NAME"): "Intel(R) Arc(TM) Graphics"}


class OpenVinoAmdGpuPrecisionTests(unittest.TestCase):
    def _compile(self, props, model, device="GPU"):
        core = _FakeCore(props)
        with tempfile.TemporaryDirectory() as td:
            open(os.path.join(td, f"{model}.xml"), "w").close()
            with mock.patch.object(ov_upscaler, "_get_core", return_value=core), \
                    mock.patch.dict(ov_upscaler._COMPILED_CACHE, clear=True):
                ov_upscaler._get_compiled_model(model, device, td)
        return core.compiled[0][2]

    def test_amd_gpu_always_compiles_in_f32(self):
        for model in ("4x-PBRify_UpscalerSPANV4", "4x-Normal-RG0-DXT5nm", "4xLSDIRCompactC3"):
            self.assertEqual(self._compile(AMD, model).get("INFERENCE_PRECISION_HINT"), "f32", model)

    def test_amd_gpu_skips_blob_cache_that_crashes_it(self):
        self.assertEqual(self._compile(AMD, "4x-PBRify_UpscalerSPANV4")["CACHE_DIR"], "")
        self.assertEqual(self._compile(INTEL, "4x-PBRify_UpscalerSPANV4")["CACHE_DIR"], ov_upscaler.OV_CACHE_DIR)
        self.assertEqual(self._compile(AMD, "4x-PBRify_UpscalerSPANV4", "NPU")["CACHE_DIR"], ov_upscaler.OV_CACHE_DIR)

    def test_intel_gpu_keeps_default_precision_except_normals(self):
        self.assertNotIn("INFERENCE_PRECISION_HINT", self._compile(INTEL, "4x-PBRify_UpscalerSPANV4"))
        self.assertEqual(self._compile(INTEL, "4x-Normal-RG0-DXT5nm").get("INFERENCE_PRECISION_HINT"), "f32")

    def test_npu_and_cpu_are_unchanged(self):
        self.assertNotIn("INFERENCE_PRECISION_HINT", self._compile(AMD, "4x-PBRify_UpscalerSPANV4", "NPU"))
        self.assertNotIn("INFERENCE_PRECISION_HINT", self._compile(AMD, "4x-PBRify_UpscalerSPANV4", "CPU"))


if __name__ == "__main__":
    unittest.main()
