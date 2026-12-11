"""Unit tests for Garage Sync (Py2.7 .pyc emitter, snapshot matcher, Core packing, and /api/garage)."""

import io
import ast
import json
import os
import struct
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
import urllib.request
import zipfile
from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
for rel in ("textures/scripts", "unified"):
    p = str(REPO_ROOT / rel)
    if p not in sys.path:
        sys.path.insert(0, p)

import unified_core  # noqa: E402
import web_gui  # noqa: E402
import wot_common  # noqa: E402
from garage_sync import (  # noqa: E402
    PY27_MAGIC,
    build_py27_exec_pyc,
    check_py27_source_syntax,
    match_garage_snapshot,
    resolve_attachment_assets,
    clear_attachment_discovery_cache,
)


def _fake_dds_bytes(w: int, h: int, mips: int = 5, fourcc: str = "DXT5") -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (w, h), (40, 80, 120, 255)).save(buf, format="DDS", pixel_format=fourcc)
    return buf.getvalue()


class TestGarageSync(unittest.TestCase):
    def test_exporter_collects_only_separate_attachment_items(self):
        source = (REPO_ROOT / 'unified' / 'garage_sync' / 'mod_wotgim_garage.py').read_text(encoding='utf-8')
        tree = ast.parse(source)
        func = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_collect_outfit_attachments')
        scope = {'GUI_ITEM_TYPE': SimpleNamespace(ATTACHMENT=7)}
        exec(compile(ast.Module(body=[func], type_ignores=[]), '<exporter>', 'exec'), scope)
        items = {10: SimpleNamespace(itemTypeID=7, id=1005, userName='Dragon'),
                 11: SimpleNamespace(itemTypeID=2, id=1006, userName='Camo')}
        cache = SimpleNamespace(items=SimpleNamespace(getItemByCD=items.get))
        records = {}
        scope['_collect_outfit_attachments'](SimpleNamespace(items=lambda: [10, 11, 999]), cache, records)
        self.assertEqual(records, {1005: {'id': 1005, 'name': 'Dragon'}})

    def test_exporter_merges_effective_style_attachments(self):
        source = (REPO_ROOT / 'unified' / 'garage_sync' / 'mod_wotgim_garage.py').read_text(encoding='utf-8')
        tree = ast.parse(source)
        func = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_collect_vehicle_record')
        outfit, style_outfit = object(), object()
        calls = []
        scope = {'SeasonType': SimpleNamespace(COMMON_SEASONS=(1,)),
                 '_collect_outfit_camos': lambda *args: style_outfit,
                 '_collect_outfit_attachments': lambda obj, cache, records: calls.append(obj)}
        exec(compile(ast.Module(body=[func], type_ignores=[]), '<exporter>', 'exec'), scope)
        vehicle = SimpleNamespace(name='germany:tank', intCD=1, getOutfit=lambda season: outfit)
        scope['_collect_vehicle_record'](vehicle, SimpleNamespace())
        self.assertEqual(calls, [outfit, style_outfit])

    def test_attachment_resolution_and_snapshot_compatibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            packages = root / 'res' / 'packages'
            packages.mkdir(parents=True)
            (root / 'version.xml').write_text('<version.xml><version>v.2.4.2.1 #1</version></version.xml>')
            def packed(*fields):
                node = wot_common.BWNode('root', wot_common.TYPE_SECTION)
                for name, value in fields:
                    node.children.append(wot_common.BWNode(name, wot_common.TYPE_STRING, value))
                return wot_common.encode_packed_xml(node)
            defs = wot_common.BWNode('root', wot_common.TYPE_SECTION)
            group = wot_common.BWNode('itemGroup', wot_common.TYPE_SECTION)
            item = wot_common.BWNode('attachment', wot_common.TYPE_SECTION)
            item.children.extend([wot_common.BWNode('id', wot_common.TYPE_INT, 1005),
                                  wot_common.BWNode('name', wot_common.TYPE_STRING, 'Dragon'),
                                  wot_common.BWNode('modelName', wot_common.TYPE_STRING, 'content/demo/a.prefab')])
            group.children.append(item)
            defs.children.append(group)
            with zipfile.ZipFile(packages / 'scripts.pkg', 'w') as z:
                z.writestr('scripts/item_defs/customization/attachments/list.xml', wot_common.encode_packed_xml(defs))
            with zipfile.ZipFile(packages / 'misc.pkg', 'w') as z:
                z.writestr('content/demo/a.prefab', b'content/demo/a.model')
                z.writestr('content/demo/a.model', packed(('nodefullVisual', 'content/demo/a')))
                z.writestr('content/demo/a.visual_processed', packed(('Texture', 'content/demo/a_AM.dds'), ('Texture', 'content/demo/a_ANM.dds')))
                z.writestr('content/demo/a_AM.dds', _fake_dds_bytes(16, 16))
                z.writestr('content/demo/a_ANM.dds', _fake_dds_bytes(16, 16))
            with zipfile.ZipFile(packages / 'misc_hd.pkg', 'w') as z:
                z.writestr('content/demo/a_AM_hd.dds', _fake_dds_bytes(32, 32))
            # Only packages listed in paths.xml are mounted; an unmounted override
            # must not supply a conflicting high-resolution normal map.
            with zipfile.ZipFile(packages / 'unmounted.pkg', 'w') as z:
                z.writestr('content/demo/a_ANM_hd.dds', _fake_dds_bytes(32, 32, fourcc='DXT1'))
            (root / 'paths.xml').write_text('<Paths><Packages>' + ''.join(
                '<Package>res/packages/' + n + '</Package>' for n in ('scripts.pkg', 'misc.pkg', 'misc_hd.pkg')
            ) + '</Packages></Paths>')
            found = resolve_attachment_assets(str(root), [1005, 9999])
            self.assertEqual(found[9999]['textures'], [])
            textures = found[1005]['textures']
            self.assertEqual(len(textures), 2)
            high = next(t for t in textures if t['entry'].endswith('_hd.dds'))
            self.assertTrue(high['split'])
            self.assertEqual(high['low']['entry'], 'content/demo/a_AM.dds')
            self.assertEqual(high['width'], 32)
            from garage_sync.attachments import _resolve_item
            before = _resolve_item.cache_info().hits
            resolve_attachment_assets(str(root), [1005])
            self.assertGreater(_resolve_item.cache_info().hits, before)
            clear_attachment_discovery_cache()
            self.assertEqual(_resolve_item.cache_info().currsize, 0)
            snap = root / 'snapshot.json'
            snap.write_text(json.dumps({'version': 1, 'vehicles': [
                {'vehicle_dir': 'tank', 'attachments': [{'id': 1005, 'name': 'Equipped'}, {'id': 9999}]},
                {'vehicle_dir': 'old'},
            ]}))
            matched = match_garage_snapshot(str(root), str(snap))['vehicles']
            self.assertEqual(matched['tank']['attachments'][0]['name'], 'Equipped')
            self.assertEqual(matched['tank']['attachments'][1]['textures'], [])
            self.assertEqual(matched['old']['attachments'], [])
            self.assertFalse(match_garage_snapshot(str(root), str(snap))['attachments_available'])
            with zipfile.ZipFile(packages / 'misc_hd.pkg', 'a') as z:
                z.writestr('content/demo/a_ANM_hd.dds', _fake_dds_bytes(32, 32, fourcc='DXT1'))
            blocked = resolve_attachment_assets(str(root), [1005])[1005]
            self.assertEqual(blocked['textures'], [])
            self.assertTrue(blocked['blocked_reason'])

    def test_mod_wotgim_garage_is_valid_python27_and_builds_pyc(self):
        src_path = REPO_ROOT / "unified" / "garage_sync" / "mod_wotgim_garage.py"
        src = src_path.read_text(encoding="utf-8")
        check_py27_source_syntax(src)

        pyc1 = build_py27_exec_pyc(src, filename="mod_wotgim_garage.py")
        pyc2 = build_py27_exec_pyc(src, filename="mod_wotgim_garage.py")
        self.assertEqual(pyc1, pyc2)
        self.assertEqual(pyc1[:4], PY27_MAGIC)
        self.assertEqual(struct.unpack_from("<I", pyc1, 4)[0], 0)
        self.assertEqual(chr(pyc1[8]), "c")
        self.assertIn(b"def init():", pyc1)
        self.assertIn(b"garage_snapshot.json", pyc1)

        with self.assertRaises(ValueError):
            check_py27_source_syntax("x = f'{1 + 2}'\n")
        with self.assertRaises(ValueError):
            check_py27_source_syntax("def f(x: int) -> int:\n    return x\n")

    def test_match_garage_snapshot_and_missing_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg_dir = root / "res" / "packages"
            pkg_dir.mkdir(parents=True)
            (root / "version.xml").write_text("<version.xml><version> v.2.4.2.1 #1 </version></version.xml>", encoding="utf-8")
            camo_entry = "vehicles/russian/Camouflage/summer_mask.dds"
            with zipfile.ZipFile(pkg_dir / "vehicles_level_01.pkg", "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr(camo_entry, _fake_dds_bytes(64, 64, 5, "DXT5"))

            # Missing snapshot returns available=False
            missing = match_garage_snapshot(str(root), str(root / "nonexistent.json"))
            self.assertFalse(missing["available"])
            self.assertEqual(missing["vehicle_count"], 0)

            snap_path = root / "garage_snapshot.json"
            snap_path.write_text(json.dumps({
                "version": 1,
                "updated_at": 1700000000,
                "vehicles": [
                    {
                        "nation_tag": "germany",
                        "vehicle_dir": "G73_E50_Ausf_M",
                        "display_name": "E 50 Ausf. M",
                        "tier": 10,
                        "styles": [
                            {"id": 101, "name": "3D Style", "is_3d": True, "models_set": "G73_E50_Ausf_M_BPXVI_3Dst"}
                        ],
                        "camos": [
                            {"texture": "/VEHICLES/RUSSIAN/CAMOUFLAGE/SUMMER_MASK_hd.dds", "name": "Summer Mask"}
                        ],
                    }
                ],
            }), encoding="utf-8")

            matched = match_garage_snapshot(str(root), str(snap_path))
            self.assertTrue(matched["available"])
            self.assertEqual(matched["vehicle_count"], 1)
            self.assertEqual(matched["equipped_camo_entries"], [camo_entry])
            self.assertEqual(matched["equipped_camos"][camo_entry], ["E 50 Ausf. M"])
            self.assertEqual(matched["vehicles"]["G73_E50_Ausf_M"]["skin_dirs"], ["G73_E50_Ausf_M_BPXVI_3Dst"])

    def test_core_packs_garage_exporter_and_api_garage_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg_dir = root / "res" / "packages"
            pkg_dir.mkdir(parents=True)
            (root / "version.xml").write_text("<version.xml><version> v.2.4.2.1 #1 </version></version.xml>", encoding="utf-8")
            (root / "res" / "engine_config.xml").write_bytes(
                wot_common.encode_packed_xml(wot_common.BWNode("root", wot_common.TYPE_SECTION))
            )
            with zipfile.ZipFile(pkg_dir / "misc.pkg", "w", compression=zipfile.ZIP_STORED) as zf:
                tdl = wot_common.BWNode("root", wot_common.TYPE_SECTION)
                vdir = wot_common.BWNode("directory", wot_common.TYPE_SECTION)
                vdir.children.append(wot_common.BWNode("path", wot_common.TYPE_STRING, "vehicles"))
                tdl.children.append(vdir)
                zf.writestr("system/data/texture_detail_levels.xml", wot_common.encode_packed_xml(tdl))
            camo_entry = "vehicles/british/Camouflage/uk_pattern.dds"
            with zipfile.ZipFile(pkg_dir / "vehicles_level_01.pkg", "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr(camo_entry, _fake_dds_bytes(64, 64, 5, "DXT5"))

            out_dir = root / "out"
            out_dir.mkdir()
            cfg_path = root / "config.json"
            cfg = {
                "game_dir": str(root),
                "profile": "stock",
                "tanks": [],
                "shadows": {
                    "profile": "stock",
                    "dynamic_shadows": False,
                    "soft_scenery_shadows": False,
                    "water_effects": False,
                    "terrain_visuals": False,
                },
            }
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

            core_res = unified_core.build_unified_core_wotmod(str(root), cfg, out_dir=str(out_dir))
            with zipfile.ZipFile(core_res["path"]) as zf:
                info = zf.getinfo(unified_core.GARAGE_MOD_ENTRY)
                self.assertEqual(info.compress_type, zipfile.ZIP_STORED)
                self.assertEqual(zf.read(unified_core.GARAGE_MOD_ENTRY)[:4], PY27_MAGIC)

            snap_path = root / "garage_snapshot.json"
            snap_path.write_text(json.dumps({
                "version": 1,
                "updated_at": 1700000001,
                "vehicles": [{
                    "nation_tag": "uk",
                    "vehicle_dir": "GB59_Cruiser_Mk_IV",
                    "display_name": "Cruiser Mk IV",
                    "tier": 4,
                    "styles": [],
                    "camos": [{"texture": camo_entry, "name": "UK Pattern"}],
                }],
            }), encoding="utf-8")

            old_env = os.environ.get("WOT_GIM_GARAGE_SNAPSHOT")
            os.environ["WOT_GIM_GARAGE_SNAPSHOT"] = str(snap_path)
            try:
                server, port = web_gui.start_server(port=0, config_path=str(cfg_path))
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/garage", timeout=5) as resp:
                        data = json.load(resp)
                    self.assertTrue(data["available"])
                    self.assertEqual(data["equipped_camo_entries"], [camo_entry])
                    self.assertIn("GB59_Cruiser_Mk_IV", data["vehicles"])
                finally:
                    server.shutdown()
                    server.server_close()
            finally:
                if old_env is None:
                    os.environ.pop("WOT_GIM_GARAGE_SNAPSHOT", None)
                else:
                    os.environ["WOT_GIM_GARAGE_SNAPSHOT"] = old_env

    def test_gui_contains_garage_sync_controls(self):
        html = (REPO_ROOT / "unified" / "gui_static" / "index.html").read_text(encoding="utf-8")
        for el_id in (
            'id="catalogGarageOnly"',
            'id="garageHintBanner"',
            'id="vehGarageCamosRow"',
            'id="vehGarageCamosList"',
            'id="camoManager"',
        ):
            self.assertIn(el_id, html)


if __name__ == "__main__":
    unittest.main()
