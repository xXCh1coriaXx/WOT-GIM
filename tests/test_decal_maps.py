"""Decal albedo upscaling: companions (NM/GMM) follow the AM and the 1024 px atlas cap."""

import hashlib
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "textures" / "scripts", ROOT / "unified"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import map_textures  # noqa: E402
import wot_common  # noqa: E402
import wot_discovery  # noqa: E402

MAP_ID = "63_tundra"


def dds(width, height, mips, fill=0, fourcc="DXT5"):
    header = wot_common.build_dds_header(width, height, mips, fourcc)
    size = wot_common.parse_dds_header(header)["expected_size"]
    return header + bytes([fill]) * (size - len(header))


def record(entry, pkg, width, height, mips=3, **extra):
    return {"entry": entry, "package": str(pkg), "width": width, "height": height, "format": "DXT5",
            "mips": mips, "split": False, "low": None, **extra}


def companion(kind, entry, pkg, width, height, mips=3):
    return {"kind": kind, "entry": entry, "package": str(pkg), "local": False, "width": width,
            "height": height, "format": "DXT5", "mips": mips}


class DecalBlockerTests(unittest.TestCase):
    def test_cap_and_scale_selection(self):
        entry = "maps/decals_pbs/a_AM.dds"
        self.assertEqual(wot_discovery.map_upscale_factor(entry, 256, 256, 4), 4)
        self.assertEqual(wot_discovery.map_upscale_factor(entry, 512, 256, 4), 2)
        self.assertEqual(wot_discovery.map_upscale_factor(entry, 512, 512, 2), 2)
        for w, h in ((1024, 1024), (512, 1024), (1024, 256), (600, 100)):
            with self.assertRaises(ValueError):
                wot_discovery.map_upscale_factor(entry, w, h, 2)
        # Non-decal textures keep the 4096 cap.
        self.assertEqual(wot_discovery.map_upscale_factor("content/x_AM.dds", 1024, 1024, 4), 4)

    def test_blockers(self):
        pkg = "x.pkg"
        base = "maps/decals_pbs/a"
        ok = record(f"{base}_AM.dds", pkg, 512, 256, companions=[
            companion("nm", f"{base}_NM.dds", pkg, 512, 256), companion("gmm", f"{base}_GMM.dds", pkg, 512, 256)])
        self.assertEqual(wot_discovery.map_albedo_blocker(ok, MAP_ID), "")
        self.assertEqual(wot_discovery.map_albedo_blocker(dict(ok, companions=[]), MAP_ID), "")
        for w, h in ((1024, 1024), (512, 1024), (1024, 512)):
            msg = wot_discovery.map_albedo_blocker(dict(ok, width=w, height=h), MAP_ID)
            self.assertIn("Decal atlas caps decals at 1024 px", msg)
        for bad in (dict(ok["companions"][0], width=256), dict(ok["companions"][0], height=128),
                    dict(ok["companions"][0], mips=2), dict(ok["companions"][0], format="BC7"),
                    dict(ok["companions"][0], width=0, height=0, mips=0, format="INVALID")):
            msg = wot_discovery.map_albedo_blocker(dict(ok, companions=[bad, ok["companions"][1]]), MAP_ID)
            self.assertIn("companion", msg)


class DecalScanTests(unittest.TestCase):
    def test_scan_attaches_companions_and_ignores_unreferenced(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / f"{MAP_ID}.pkg"
            shared = Path(tmp) / "shared_content-part1.pkg"
            with zipfile.ZipFile(local, "w") as z:
                z.writestr("maps/decals_pbs/Road_01_AM.dds", dds(512, 256, 3))
                z.writestr("maps/decals_pbs/Road_01_NM.dds", dds(512, 256, 3))
                z.writestr("maps/decals_pbs/Alone_AM.dds", dds(256, 256, 3))
            with zipfile.ZipFile(shared, "w") as z:
                z.writestr("maps/decals_pbs/Road_01_GMM.dds", dds(512, 256, 3))
                z.writestr("maps/decals_pbs/Unused_NM.dds", dds(256, 256, 3))
                z.writestr("maps/decals_pbs/Alone_GMM.dds", b"garbage")
            stamps = wot_discovery._package_stamps([str(local), str(shared)])
            catalog = wot_discovery._scan_map_albedo.__wrapped__(MAP_ID, stamps)
            road = catalog["maps/decals_pbs/Road_01_AM.dds"]
            self.assertEqual([(c["kind"], c["entry"]) for c in road["companions"]],
                             [("nm", "maps/decals_pbs/Road_01_NM.dds"), ("gmm", "maps/decals_pbs/Road_01_GMM.dds")])
            self.assertEqual(wot_discovery.map_albedo_blocker(road, MAP_ID), "")
            alone = catalog["maps/decals_pbs/Alone_AM.dds"]
            self.assertEqual(len(alone["companions"]), 1)
            self.assertIn("companion", wot_discovery.map_albedo_blocker(alone, MAP_ID))


class DecalBuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.pkg = self.root / f"{MAP_ID}.pkg"
        self.base = "maps/decals_pbs/road"
        self.sources = {
            "am": dds(256, 128, 4, 0x11), "nm": dds(256, 128, 4, 0x22), "gmm": dds(256, 128, 4, 0x33),
        }
        with zipfile.ZipFile(self.pkg, "w") as z:
            for kind, data in self.sources.items():
                z.writestr(f"{self.base}_{kind.upper()}.dds", data)
        self.spec = wot_discovery.make_map_spec(MAP_ID)
        self.catalog = self.make_catalog()

    def make_catalog(self, kinds=("nm", "gmm")):
        entry = f"{self.base}_AM.dds"
        comps = [companion(k, f"{self.base}_{k.upper()}.dds", self.pkg, 256, 128, 4) for k in kinds]
        return {entry: record(entry, self.pkg, 256, 128, 4, companions=comps)}

    def fake_top(self, source, factor):
        info = wot_common.parse_dds_header(source)
        top = dds(info["width"] * factor, info["height"] * factor, factor.bit_length() - 1, 0x77)
        return source, info, top, wot_common.parse_dds_header(top)

    def build(self, scale=2, catalog=None):
        catalog = catalog or self.catalog
        am_entry = f"{self.base}_AM.dds"
        out = self.root / "wotgim_map_tundra.wotmod"
        factor = wot_discovery.map_upscale_factor(am_entry, 256, 128, scale)

        def top(packages, package, entry, *args, **kwargs):
            return self.fake_top(self.sources["am"], factor)

        def comp(packages, package, entry, kind, *args, **kwargs):
            return self.fake_top(self.sources[kind], factor)

        with (
            mock.patch.object(map_textures, "DEFAULT_MAP_CACHE_DIR", str(self.root / "cache")),
            mock.patch.object(map_textures, "scan_map_albedo", return_value=catalog),
            mock.patch.object(map_textures, "upscaled_top", side_effect=top),
            mock.patch.object(map_textures, "upscaled_companion", side_effect=comp) as upscale_comp,
        ):
            map_textures.build_map_selection(
                str(self.root), self.spec, [catalog[am_entry]], scale, None, None, output_path=out)
        return out, upscale_comp

    def validate(self, out, catalog):
        with mock.patch.object(map_textures, "scan_map_albedo", return_value=catalog):
            return map_textures.validate_map_build(str(self.root), self.spec, out)

    def test_companions_upscaled_to_same_size_and_validated(self):
        for scale, edge in ((2, (512, 256)), (4, (1024, 512))):
            out, upscale_comp = self.build(scale)
            self.assertEqual({c.args[3] for c in upscale_comp.call_args_list}, {"nm", "gmm"})
            with zipfile.ZipFile(out) as z:
                self.assertTrue(all(i.compress_type == zipfile.ZIP_STORED for i in z.infolist()))
                self.assertEqual(sorted(z.namelist()), sorted(
                    ["meta.xml"] + [f"res/{self.base}_{k}.dds" for k in ("AM", "NM", "GMM")]))
                for kind, source in self.sources.items():
                    data = z.read(f"res/{self.base}_{kind.upper()}.dds")
                    info = wot_common.parse_dds_header(data)
                    self.assertEqual((info["width"], info["height"]), edge)
                    self.assertEqual(info["fourcc"], "DXT5")
                    self.assertEqual(info["mips"], 4 + scale.bit_length() - 1)
                    self.assertTrue(data.endswith(source[128:]))
            manifest = map_textures.read_map_manifest(out)
            entries = set(next(iter(manifest["sources"].values())))
            self.assertEqual(entries, {f"{self.base}_{k}.dds" for k in ("AM", "NM", "GMM")})
            ok, detail = self.validate(out, self.catalog)
            self.assertTrue(ok, detail)

    def test_validation_detects_companion_changes_and_loss(self):
        out, _ = self.build(2)
        with zipfile.ZipFile(self.pkg, "w") as z:  # NM changed upstream
            for kind, data in self.sources.items():
                z.writestr(f"{self.base}_{kind.upper()}.dds", dds(256, 128, 4, 0x99) if kind == "nm" else data)
        ok, detail = self.validate(out, self.catalog)
        self.assertFalse(ok)
        self.assertIn("source content or layout changed", detail)
        ok, detail = self.validate(out, self.make_catalog(kinds=("gmm",)))  # NM disappeared
        self.assertFalse(ok)

    def test_validation_detects_missing_or_wrong_companion_output(self):
        out, _ = self.build(2)
        broken = self.root / "broken.wotmod"
        with zipfile.ZipFile(out) as src, zipfile.ZipFile(broken, "w", zipfile.ZIP_STORED) as dst:
            for item in src.infolist():
                if item.filename.endswith("_GMM.dds"):
                    continue
                dst.writestr(item.filename, src.read(item.filename))
        ok, detail = self.validate(broken, self.catalog)
        self.assertFalse(ok)

    def test_oversized_and_mismatched_companions_are_blocked_at_build(self):
        entry = f"{self.base}_AM.dds"
        big = {entry: dict(self.catalog[entry], width=1024, height=1024)}
        with self.assertRaisesRegex(ValueError, "caps decals at 1024 px"):
            self.build(2, big)
        wrong = {entry: dict(self.catalog[entry], companions=[
            companion("nm", f"{self.base}_NM.dds", self.pkg, 128, 128, 4)])}
        with self.assertRaisesRegex(ValueError, "companion"):
            self.build(2, wrong)


@unittest.skipUnless(os.path.isfile(map_textures.DEFAULT_TEXCONV), "texconv.exe is not installed")
class CompanionEncodeTests(unittest.TestCase):
    def test_lanczos_companions_keep_format_and_mip_structure(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(map_textures, "_has_ai_model", return_value=False):
            pkg = Path(tmp) / "p.pkg"
            source = dds(128, 64, 4)
            with zipfile.ZipFile(pkg, "w") as z:
                z.writestr("maps/decals_pbs/a_NM.dds", source)
                z.writestr("maps/decals_pbs/a_GMM.dds", source)
            with zipfile.ZipFile(pkg) as archive:
                for kind in ("nm", "gmm"):
                    _src, info, top, result = map_textures.upscaled_companion(
                        {str(pkg): archive}, str(pkg), f"maps/decals_pbs/a_{kind.upper()}.dds", kind,
                        tmp, tmp, kind, "gpu", 2, cache_dir="")
                    self.assertEqual((result["width"], result["height"], result["mips"], result["fourcc"]),
                                     (256, 128, 1, "DXT5"))
                    self.assertEqual(info["mips"], 4)


if __name__ == "__main__":
    unittest.main()
