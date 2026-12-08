"""Focused unit tests for independent tank AM/ANM scaling, global defaults, and model consolidation."""

import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
for rel in ("textures/scripts", "unified"):
    p = str(REPO_ROOT / rel)
    if p not in sys.path:
        sys.path.insert(0, p)

import build_mod  # noqa: E402
import setup_models  # noqa: E402
import unified_core  # noqa: E402
import verify_mod  # noqa: E402
import wot_common  # noqa: E402
import wot_discovery  # noqa: E402


def _make_fake_tank_client(root: Path) -> None:
    (root / "res" / "packages").mkdir(parents=True, exist_ok=True)
    (root / "version.xml").write_text("<version.xml><version> v.2.4.3.0 #1 </version></version.xml>", encoding="utf-8")

    hdr_am = wot_common.build_dds_header(16, 16, 1, "DXT1") + b"\x00" * 128
    hdr_anm = wot_common.build_dds_header(16, 16, 1, "DXT5") + b"\x00" * 256
    lvl_pkg = root / "res" / "packages" / "vehicles_level_04_hd.pkg"
    with zipfile.ZipFile(lvl_pkg, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("vehicles/british/GB01_Test/hull_AM_hd.dds", hdr_am)
        zf.writestr("vehicles/british/GB01_Test/hull_ANM_hd.dds", hdr_anm)


class TestTankScalesAndDefaults(unittest.TestCase):
    def test_normalize_defaults_rejects_bools_and_invalid_values(self):
        defs = wot_discovery.normalize_defaults({
            "tank_am_scale": True,
            "tank_anm_scale": 1,
            "camo_scale": 2,
            "map_scale": 8,
        })
        self.assertEqual(defs, {
            "tank_am_scale": 4,
            "tank_anm_scale": 1,
            "camo_scale": 2,
            "map_scale": 4,
            "map_normal_scale": 2,
        })

    def test_legacy_model_migration_on_load_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg_path.write_text(json.dumps({
                "game_dir": tmp,
                "am_model": "ultrasharp-4x",
                "anm_model": "realesr-animevideov3",
                "tanks": [],
            }), encoding="utf-8")
            loaded = wot_discovery.load_config(str(cfg_path))
            self.assertEqual(loaded["am_model"], wot_discovery.DEFAULT_AM_MODEL)
            self.assertEqual(loaded["anm_model"], wot_discovery.DEFAULT_ANM_MODEL)
            self.assertEqual(loaded["defaults"], wot_discovery.DEFAULT_SCALES)

    def test_live_inheritance_vs_per_item_override(self):
        cfg = {
            "defaults": {"tank_am_scale": 2, "tank_anm_scale": 1, "camo_scale": 2, "map_scale": 2},
            "maps": [
                {"key": "tundra", "map_id": "63_tundra", "name": "Tundra", "wotmod": "wotgim_map_tundra.wotmod", "textures": []},
                {"key": "karelia", "map_id": "01_karelia", "name": "Karelia", "wotmod": "wotgim_map_karelia.wotmod", "scale": 4, "textures": []},
            ],
        }
        tank_inherit = {"key": "t1", "nation": "british", "vehicle_dir": "GB01_Test"}
        tank_override = {"key": "t2", "nation": "british", "vehicle_dir": "GB01_Test", "am_scale": 4, "anm_scale": 4}
        self.assertEqual(wot_discovery.effective_tank_am_scale(tank_inherit, cfg), 2)
        self.assertEqual(wot_discovery.effective_tank_anm_scale(tank_inherit, cfg), 1)
        self.assertEqual(wot_discovery.effective_tank_am_scale(tank_override, cfg), 4)
        self.assertEqual(wot_discovery.effective_tank_anm_scale(tank_override, cfg), 4)
        self.assertEqual(wot_discovery.effective_camo_scale(cfg), 2)

        maps = unified_core.get_configured_maps(cfg)
        by_key = {m["key"]: m for m in maps}
        self.assertEqual(by_key["tundra"]["scale"], 2)
        self.assertIsNone(by_key["tundra"]["scale_override"])
        self.assertEqual(by_key["karelia"]["scale"], 4)
        self.assertEqual(by_key["karelia"]["scale_override"], 4)

        serialized = unified_core.serialize_maps_for_config(maps)
        ser_by_key = {m["key"]: m for m in serialized}
        self.assertNotIn("scale", ser_by_key["tundra"])
        self.assertEqual(ser_by_key["karelia"]["scale"], 4)

    def test_tank_build_and_verify_with_anm_scale_1_stock(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_fake_tank_client(root)
            out_dir = root / "out"
            out_dir.mkdir()
            cfg = {
                "game_dir": str(root),
                "defaults": {"tank_am_scale": 2, "tank_anm_scale": 1, "camo_scale": 4, "map_scale": 4},
                "tanks": [{"key": "gb01_test", "wotmod": "wotgim_tank_gb01_test.wotmod", "nation": "british", "vehicle_dir": "GB01_Test"}],
            }
            spec = wot_discovery.get_tank_spec_dict(cfg["tanks"][0], str(root), config=cfg)
            self.assertEqual([t[7] for t in spec["textures"]], ["AM"])
            self.assertEqual(spec["textures"][0][4:6], (32, 32))

            def _fake_encode(im, fourcc, mips, *args, **kwargs):
                w, h = im.size
                mip_levels = 1 if str(mips) == "1" else 6
                return bytes(sum(wot_common.calc_dxt_mip_size(max(1, w >> i), max(1, h >> i), fourcc) for i in range(mip_levels)))

            with (
                mock.patch.object(build_mod, "get_source_rgba", return_value=Image.new("RGBA", (32, 32), (10, 20, 30, 255))),
                mock.patch.object(build_mod, "_texconv_encode", side_effect=_fake_encode),
            ):
                wotmod_path = build_mod.build_texture_wotmod(
                    "gb01_test", game_dir=str(root), out_dir=str(out_dir), cache_dir=str(out_dir),
                    tank_spec=spec, src_textures_dir=None, use_ai=False,
                )

            with zipfile.ZipFile(wotmod_path) as zf:
                names = zf.namelist()
            self.assertFalse(any("_anm" in n.lower() for n in names))
            self.assertTrue(unified_core.tank_archive_matches(wotmod_path, spec, False, str(root), cfg))

            self.assertTrue(verify_mod.check_texture_wotmods(
                str(out_dir), target_tank="gb01_test", texconv_path=__file__,
                tank_specs={"gb01_test": spec}, include_camos=False,
            ))
            self.assertTrue(verify_mod.check_anm_channels(
                str(out_dir), texconv_path=__file__, target_tank="gb01_test",
                tank_specs={"gb01_test": spec}, game_dir=str(root),
            ))

            # Changing global default anm_scale invalidates archive match
            cfg["defaults"]["tank_anm_scale"] = 2
            spec_with_anm = wot_discovery.get_tank_spec_dict(cfg["tanks"][0], str(root), config=cfg)
            self.assertEqual([t[7] for t in spec_with_anm["textures"]], ["AM", "ANM"])
            self.assertFalse(unified_core.tank_archive_matches(wotmod_path, spec_with_anm, False, str(root), cfg))

    def test_install_normal_models_prunes_intermediate_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            mdir = Path(tmp)
            (mdir / setup_models.TEMPLATE_PARAM_NAME).write_text("magic\n", encoding="utf-8")
            (mdir / f"{setup_models.BLENDED_NORMAL_MODEL}.param").write_text("p", encoding="utf-8")
            (mdir / f"{setup_models.BLENDED_NORMAL_MODEL}.bin").write_bytes(b"x" * setup_models.EXPECTED_RRDB_BIN_SIZE)
            for old in setup_models.NORMAL_PTH_SOURCES:
                (mdir / f"{old}.param").write_text("old", encoding="utf-8")
                (mdir / f"{old}.bin").write_bytes(b"old")

            setup_models.install_normal_models(mdir, force=False)
            for old in setup_models.NORMAL_PTH_SOURCES:
                self.assertFalse((mdir / f"{old}.param").exists())
                self.assertFalse((mdir / f"{old}.bin").exists())
            self.assertTrue((mdir / f"{setup_models.BLENDED_NORMAL_MODEL}.bin").is_file())

    def test_old_marked_tank_archive_invalidated_without_badge_rules_tag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_fake_tank_client(root)
            cfg = {"game_dir": str(root), "tanks": [{"key": "gb01_test", "wotmod": "wotgim_tank_gb01_test.wotmod", "nation": "british", "vehicle_dir": "GB01_Test"}]}
            spec = wot_discovery.get_tank_spec_dict(cfg["tanks"][0], str(root), config=cfg)
            recipe = build_mod.tank_recipe_digest(str(root), spec, wot_discovery.DEFAULT_AM_MODEL, wot_discovery.DEFAULT_ANM_MODEL)
            entries = {}
            for rel_base, *_ in spec["textures"]:
                entries[f"res/vehicles/british/GB01_Test/{rel_base}_hd.dds"] = b"DDS "
                entries[f"res/vehicles/british/GB01_Test/{rel_base}.dds"] = b"DDS "
            old_wotmod = str(root / "old.wotmod")
            wot_common.write_wotmod_stored(
                old_wotmod,
                entries,
                meta={"id": "local.tank4k.gb01_test", "version": "1.1.0", "name": "Test",
                      "description": f"Old marked [MIP badges] [recipe:{recipe}]"},
            )
            self.assertFalse(unified_core.tank_archive_matches(old_wotmod, spec, True, str(root), cfg))
            self.assertTrue(unified_core.tank_archive_matches(old_wotmod, spec, False, str(root), cfg) is False)

    def test_camo_badges_mark_only_strictly_upscaled_levels(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "res" / "packages" / "content.pkg"
            pkg.parent.mkdir(parents=True)
            with zipfile.ZipFile(pkg, "w") as zf:
                zf.writestr("vehicles/russian/Camouflage/test_camo.dds", wot_common.build_dds_header(16, 16, 5, "DXT1") + b"\x00" * 256)
            camo = wot_discovery.CamoTexture(
                entry="vehicles/russian/Camouflage/test_camo.dds",
                source="vehicles/russian/Camouflage/test_camo.dds",
                package=str(pkg),
                name="test_camo",
                nation="russian",
                width=16,
                height=16,
                encoding="DXT1",
                texture_type="CAMO_RGB",
                split=False,
                aliases=[],
                target_width=32,
                target_height=32,
                cache_key="test_camo",
            )
            calls = []
            real = build_mod.stamp_camo_mip_badges

            def _fake_encode(im, fourcc, mips, *args, **kwargs):
                w, h = im.size
                cnt = 1 if str(mips) == "1" else 5
                total = sum(wot_common.calc_dxt_mip_size(max(1, w >> i), max(1, h >> i), fourcc) for i in range(cnt))
                return wot_common.build_dds_header(w, h, cnt, fourcc) + b"\x00" * total

            with (
                mock.patch.object(build_mod, "get_camo_rgba", return_value=Image.new("RGBA", (32, 32), (20, 30, 40, 255))),
                mock.patch.object(build_mod, "_texconv_encode", side_effect=_fake_encode),
                mock.patch.object(build_mod, "stamp_camo_mip_badges", side_effect=lambda im, tt, lvl: calls.append(lvl) or real(im, tt, lvl)),
            ):
                out_wotmod = build_mod.build_camos_wotmod(
                    game_dir=str(root), out_dir=str(root), cache_dir=str(root),
                    camo_specs=[camo], mark_badges=True, use_ai=False, src_textures_dir=None,
                )
            self.assertEqual(calls, [0])
            self.assertTrue(unified_core.archive_badges_current(out_wotmod))

    def test_camo_manager_and_gui_design_docs_contract(self):
        html = (REPO_ROOT / "unified" / "gui_static" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn('data-tab="camos"', html)
        self.assertIn('id="camoManager"', html)
        self.assertIn('id="vehGarageCamosList"', html)
        self.assertNotIn('id="camosSubtab"', html)
        self.assertNotIn('id="camoNation"', html)

        gui_doc = REPO_ROOT / "unified" / "docs" / "GUI_DESIGN.md"
        self.assertTrue(gui_doc.is_file())
        self.assertIn("unified/docs/GUI_DESIGN.md", (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
