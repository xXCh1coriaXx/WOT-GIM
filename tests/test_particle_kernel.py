"""Regression tests for the seven V3 pixel shaders and their stock guards."""

from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import unittest
from zipfile import ZipFile


from shadows import build  # noqa: E402
from shadows.effect import extract_stages  # noqa: E402
from shadows.particle_kernel import particle_specs, patch_dxbc  # noqa: E402
from shadows.shadow_kernel import dxbc_checksum  # noqa: E402

PACKAGE = Path(os.environ.get("WOT_GAME_DIR", r"C:\Games\World_of_Tanks_EU_(2)")) / "res/packages/shaders.pkg"
SPECS = particle_specs(build.EffectSpec)
# Hash the shader bytes rather than the enclosing ZIP to tolerate compression-library differences.
V3 = {
    1463: "5a108555e897a955a8f59ea1487bc328fc9ee21cb7793ab30780b7df2ac057d7",
    1464: "5a108555e897a955a8f59ea1487bc328fc9ee21cb7793ab30780b7df2ac057d7",
    151: "f826cf168b57f0eed90f66f0a1a78025b760a6892bc84d3b70d44492e8f12e3c",
    152: "a3e3359d2d96f990c9df80ce995617ff50d8bc79528cb55462edeb4808584d61",
    186: "76f9fa48d20dfa77aa6b71797ea41c8ffbeb07f89f629b7fe83cb2f8a049eae3",
    187: "6c7502c018d0f80efc4194f95e74e99da17c9e5c95eacf5a988951af07785b43",
    188: "2cb6b4c4c0baf81f154537b0cf8f9ea9e3c01aa0844d31044cb647391154dd00",
}


def _stages(data):
    with ZipFile(BytesIO(data)) as archive:
        return extract_stages(archive.read("effect"))


class ParticleKernelTests(unittest.TestCase):
    def test_only_the_validated_sm5_stages_are_enabled(self):
        self.assertEqual({spec.path: set(spec.patched_indices) for spec in SPECS}, {
            "shaders/wg_particles/default_particles.10.dx11.fxo": {1463, 1464},
            "shaders/gpu_particles/six_way_r.10.dx11.fxo": {151, 152, 186, 187, 188},
        })
        self.assertTrue(all(spec.shader_model_5 for spec in SPECS))

    def test_unknown_bytecode_and_unverified_stages_are_rejected(self):
        for index in (*V3, 1467, 1468, 221, 224):
            with self.subTest(stage=index), self.assertRaisesRegex(ValueError, "Unsupported particle shader"):
                patch_dxbc(b"DXBC" + bytes(256), index)

    @unittest.skipUnless(PACKAGE.is_file(), f"World of Tanks not found at {PACKAGE}")
    def test_production_build_matches_replay_validated_v3(self):
        with ZipFile(PACKAGE) as stock:
            for spec in SPECS:
                with self.subTest(path=spec.path):
                    original = stock.read(spec.path)
                    self.assertEqual(sha256(original).hexdigest(), spec.sha256)
                    before = _stages(original)
                    after = _stages(build.build_effect(spec, original))
                    changed = {i for i, (a, b) in enumerate(zip(before, after, strict=True)) if a != b}
                    self.assertEqual(changed, spec.patched_indices)
                    for i in changed:
                        self.assertEqual(sha256(after[i]).hexdigest(), V3[i])
                        self.assertEqual(dxbc_checksum(after[i]), after[i][4:20])
                        with self.assertRaisesRegex(ValueError, "Unsupported particle shader"):
                            patch_dxbc(after[i], i)


REFERENCE = Path(__file__).resolve().parents[1] / "scratch/particle_v3/final/WOT-GIM-particles-v3-EU-2.4.2.1-experimental.wotmod"
CLIENT = PACKAGE.parents[2]


class ManagedParticleBuildTests(unittest.TestCase):
    def test_particles_are_selected_only_by_an_explicit_member_list(self):
        self.assertFalse({spec.path for spec in build.PARTICLE_SPECS} & {spec.path for spec in build.EFFECT_SPECS})
        self.assertEqual(build.PARTICLE_RESOURCES, {f"res/{spec.path}" for spec in SPECS})
        self.assertIn("particle_kernel.py", build.SHADOW_RECIPE_SOURCES)

    @unittest.skipUnless(PACKAGE.is_file() and (CLIENT / "version.xml").is_file(), "World of Tanks not found")
    def test_managed_build_matches_the_reference_and_leaves_other_members_alone(self):
        others = [spec.path for spec in build.EFFECT_SPECS]
        particles = [spec.path for spec in build.PARTICLE_SPECS]
        # The default build is the standalone selection, so it also shows what V3 must leave alone.
        with ZipFile(BytesIO(build.make_mod(CLIENT))) as default, \
                ZipFile(BytesIO(build.make_mod(CLIENT, members=[*others, *particles]))) as with_v3:
            self.assertEqual(set(default.namelist()), {f"res/{path}" for path in others})
            self.assertEqual(set(with_v3.namelist()), {f"res/{path}" for path in (*others, *particles)})
            for path in others:
                self.assertEqual(with_v3.read(f"res/{path}"), default.read(f"res/{path}"))
            managed = {path: with_v3.read(f"res/{path}") for path in particles}
        if REFERENCE.is_file():
            with ZipFile(REFERENCE) as reference:
                for path, data in managed.items():
                    self.assertEqual(_stages(data), _stages(reference.read(f"res/{path}")))
