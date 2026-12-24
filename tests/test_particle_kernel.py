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
    1310: "4c578d324776fa1c213ca3187fd7434ba59192b318f6689f9fdb05eab31bf473",
    1311: "4c578d324776fa1c213ca3187fd7434ba59192b318f6689f9fdb05eab31bf473",
    151: "82a401c495e191370d100ec1dca3b37694e11eb4cc8697c9e7ce017918346d60",
    152: "7ed0e91f7ceef378072f43af2240d63a997f3adb80671a058334bdd9293a6cb5",
    186: "dfd1e7e64d905ec60eea3fff1f52b71ab897264026e25bc5366cb72d3b3ac514",
    187: "b525dce590fdf416aab2311244f1768ea06b719b4a4fcf7e6e70bd377008a9c1",
    188: "c86a61b63f8a16e4e51b0f1d23c89d75342bf032c061795ad7c37cd07f103312",
}


def _stages(data):
    with ZipFile(BytesIO(data)) as archive:
        return extract_stages(archive.read("effect"))


class ParticleKernelTests(unittest.TestCase):
    def test_only_the_validated_sm5_stages_are_enabled(self):
        self.assertEqual({spec.path: set(spec.patched_indices) for spec in SPECS}, {
            "shaders/wg_particles/default_particles.1.dx11.fxo": {1310, 1311},
            "shaders/gpu_particles/six_way_r.1.dx11.fxo": {151, 152, 186, 187, 188},
        })

    def test_unknown_bytecode_and_unverified_stages_are_rejected(self):
        for index in (*V3, 1312, 1313, 221, 224):
            with self.subTest(stage=index), self.assertRaisesRegex(ValueError, "Unsupported particle shader"):
                patch_dxbc(b"DXBC" + bytes(256), index)

    @unittest.skipUnless(PACKAGE.is_file(), f"World of Tanks not found at {PACKAGE}")
    def test_production_build_matches_v3(self):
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


CLIENT = PACKAGE.parents[2]


class ManagedParticleBuildTests(unittest.TestCase):
    def test_particles_are_selected_only_by_an_explicit_member_list(self):
        self.assertFalse({spec.path for spec in build.PARTICLE_SPECS} & {spec.path for spec in build.EFFECT_SPECS})
        self.assertEqual(build.PARTICLE_RESOURCES, {f"res/{spec.path}" for spec in SPECS})
        self.assertIn("particle_kernel.py", build.SHADOW_RECIPE_SOURCES)

    @unittest.skipUnless(PACKAGE.is_file() and (CLIENT / "version.xml").is_file(), "World of Tanks not found")
    def test_managed_build_leaves_other_members_alone(self):
        others = [spec.path for spec in build.EFFECT_SPECS]
        particles = [spec.path for spec in build.PARTICLE_SPECS]
        # The default build is the standalone selection, so it also shows what V3 must leave alone.
        with ZipFile(BytesIO(build.make_mod(CLIENT))) as default, \
                ZipFile(BytesIO(build.make_mod(CLIENT, members=[*others, *particles]))) as with_v3:
            self.assertEqual(set(default.namelist()), {f"res/{path}" for path in others})
            self.assertEqual(set(with_v3.namelist()), {f"res/{path}" for path in (*others, *particles)})
            for path in others:
                self.assertEqual(with_v3.read(f"res/{path}"), default.read(f"res/{path}"))
