"""Unit tests for Garage Sync (Py2.7 .pyc emitter, snapshot matcher, Core packing, and /api/garage)."""

import io
import ast
import json
import os
import struct
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock
import zipfile
from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
for rel in ("textures/scripts", "unified"):
    p = str(REPO_ROOT / rel)

from unified import unified_core  # noqa: E402
from textures.scripts import wot_common  # noqa: E402
from tests._rust_host import RustHostServer  # noqa: E402
from unified.garage_sync import (  # noqa: E402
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

    def test_exporter_asks_again_while_the_item_cache_syncs(self):
        source = (REPO_ROOT / 'unified' / 'garage_sync' / 'mod_wotgim_garage.py').read_text(encoding='utf-8')
        func = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == '_export_garage')
        calls, warnings = [], []
        cache = SimpleNamespace(isSynced=lambda: False)
        scope = {'dependency': SimpleNamespace(instance=lambda _: cache), 'IItemsCache': object,
                 'BigWorld': SimpleNamespace(callback=lambda delay, fn: calls.append((delay, fn)) or 7),
                 'LOG_WARNING': warnings.append, '_pending_cb': None, '_retries': 0,
                 '_MAX_RETRIES': 2, '_RETRY_SEC': 2.0}
        exec(compile(ast.Module(body=[func], type_ignores=[]), '<exporter>', 'exec'), scope)
        for _ in range(3):
            scope['_export_garage']()
        self.assertEqual([delay for delay, _ in calls], [2.0, 2.0])
        self.assertEqual(len(warnings), 1)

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
            from unified.garage_sync.attachments import _resolve_item, _scan_relevant_entries
            before = _resolve_item.cache_info().hits
            resolve_attachment_assets(str(root), [1005])
            self.assertGreater(_resolve_item.cache_info().hits, before)
            # Real packages take ~0.1 s to open: once each per call, and closed afterwards.
            opened = []

            class Recording(zipfile.ZipFile):
                def __init__(self, *args, **kwargs):
                    super().__init__(*args, **kwargs)
                    opened.append(self)

            _resolve_item.cache_clear()
            with mock.patch.object(zipfile, 'ZipFile', Recording):
                self.assertEqual(resolve_attachment_assets(str(root), [1005])[1005], found[1005])
            self.assertEqual(sorted(Path(a.filename).name for a in opened), ['misc.pkg', 'misc_hd.pkg'])
            self.assertTrue(all(a.fp is None for a in opened))
            # The index scan reopens a package only for a name it holds: misc_hd.pkg to list it, then for its texture.
            opened.clear()
            stamps = tuple((str(packages / n), 0, 0) for n in ('scripts.pkg', 'misc.pkg', 'misc_hd.pkg'))
            with mock.patch.object(zipfile, 'ZipFile', Recording):
                entries = _scan_relevant_entries(stamps)
            self.assertIn('content/demo/a_am_hd.dds', entries)
            self.assertEqual(sum(Path(a.filename).name == 'misc_hd.pkg' for a in opened), 2)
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

    def test_mod_wotgim_own_tank_is_valid_python27_and_builds_pyc(self):
        src_path = REPO_ROOT / "unified" / "garage_sync" / "mod_wotgim_own_tank.py"
        src = src_path.read_text(encoding="utf-8")
        check_py27_source_syntax(src)

        pyc1 = build_py27_exec_pyc(src, filename="mod_wotgim_own_tank.py")
        pyc2 = build_py27_exec_pyc(src, filename="mod_wotgim_own_tank.py")
        self.assertEqual(pyc1, pyc2)
        self.assertEqual(pyc1[:4], PY27_MAGIC)
        self.assertEqual(struct.unpack_from("<I", pyc1, 4)[0], 0)
        self.assertEqual(chr(pyc1[8]), "c")
        self.assertIn(b"def init():", pyc1)
        self.assertIn(b"def fini():", pyc1)
        self.assertIn(b"WotGimOwnTank_", pyc1)

    def test_own_tank_shm_layout_obb_math_and_win32_roundtrip(self):
        from unified.garage_sync import mod_wotgim_own_tank as ot

        self.assertEqual(ot.SHM_STRUCT_FORMAT, "<4sIIIQII48f")
        self.assertEqual(ot.SHM_STRUCT_SIZE, 224)
        header = struct.pack("<4sIIIQII", b"WGOT", 1, 2, 3, 4, 5, 6)
        self.assertEqual(header[12:16], struct.pack("<I", 3))  # seq at SHM_SEQ_OFFSET
        self.assertEqual(header[16:24], struct.pack("<Q", 4))  # timestampMs at 16, obbs start at 32
        self.assertEqual((ot.SHM_SEQ_OFFSET, len(header)), (12, 32))
        self.assertEqual(ot.shm_mapping_name(4242), "Local\\WotGimOwnTank_4242")

        # Asymmetric Turret padding (y: -0.40..+1.35) rotated 90 deg around +Y (local +X -> -Z, local +Z -> +X)
        pad_neg, pad_pos = ot.PART_PADDING["Turret"]
        self.assertEqual((pad_neg, pad_pos), ((0.75, 0.40, 0.85), (0.75, 1.35, 0.85)))
        turret_obb = ot.place_box(
            origin=(10.0, 2.0, 20.0),
            basis_x=(0.0, 0.0, -1.0),
            basis_y=(0.0, 1.0, 0.0),
            basis_z=(1.0, 0.0, 0.0),
            box=ot.padded_box((-1.0, 0.0, -1.5), (1.0, 1.0, 1.5), pad_neg, pad_pos),
        )
        self.assertIsNotNone(turret_obb)
        # Local Y spans [-0.40, 2.35] -> center 0.975, half 1.375
        self.assertAlmostEqual(turret_obb[0], 10.0, places=5)
        self.assertAlmostEqual(turret_obb[1], 2.975, places=5)
        self.assertAlmostEqual(turret_obb[2], 20.0, places=5)
        self.assertEqual(turret_obb[3], 0.0)
        self.assertAlmostEqual(turret_obb[7], 1.0 / 1.75, places=5)
        self.assertAlmostEqual(turret_obb[11], 1.0 / 1.375, places=5)
        self.assertAlmostEqual(turret_obb[15], 1.0 / 2.35, places=5)

        # Boundary point on +Y roof (world y = 2.0 + 1.0 + 1.35 = 4.35) projects to +1.0
        dy = 4.35 - turret_obb[1]
        self.assertAlmostEqual(dy * turret_obb[9] * turret_obb[11], 1.0, places=5)

        # Verify Chassis+Hull merge transforms Chassis bounds (y=0..1.0) into Hull local space (offset y=+0.9)
        class FakeVec3:
            def __init__(self, x, y, z):
                self.x, self.y, self.z = float(x), float(y), float(z)

        class FakeMatrix:
            def __init__(self, src):
                if isinstance(src, FakeMatrix):
                    self.tx, self.ty, self.tz = src.tx, src.ty, src.tz
                else:
                    self.tx, self.ty, self.tz = src
                self.translation = FakeVec3(self.tx, self.ty, self.tz)

            def invert(self):
                self.tx, self.ty, self.tz = -self.tx, -self.ty, -self.tz
                self.translation = FakeVec3(self.tx, self.ty, self.tz)

            def applyPoint(self, v):
                return FakeVec3(v.x + self.tx, v.y + self.ty, v.z + self.tz)

            def applyVector(self, v):
                return FakeVec3(v.x, v.y, v.z)

        fake_math = SimpleNamespace(Matrix=FakeMatrix, Vector3=FakeVec3)
        nodes = {
            "Chassis": (5.0, 0.0, 0.0),
            "Hull": (5.0, 0.9, 0.0),
            "Turret": (5.0, 2.0, 0.0),
            "Gun": (5.0, 2.2, 1.0),
        }
        bounds = {
            0: ((-1.7, 0.0, -3.2), (1.7, 1.0, 3.2)),
            1: ((-1.5, 0.0, -3.0), (1.5, 1.2, 3.0)),
            2: ((-1.2, 0.0, -1.5), (1.2, 1.1, 1.2)),
            3: ((-0.2, -0.2, -0.3), (0.2, 0.2, 4.0)),
        }
        cm = SimpleNamespace(node=lambda name: nodes.get(name), getBoundsForPart=lambda idx: bounds.get(idx))
        veh = SimpleNamespace(appearance=SimpleNamespace(compoundModel=cm))
        with mock.patch.object(ot, "Math", fake_math):
            obbs = ot.extract_vehicle_obbs(veh)
            with mock.patch.object(ot, "padded_box", side_effect=AssertionError("boxes are computed once per model")):
                self.assertEqual(ot.extract_vehicle_obbs(veh), obbs)
            self.addCleanup(ot._clear_bounds_cache)
        self.assertEqual(len(obbs), 3)
        for bad in (0.0, float("nan"), float("inf")):
            self.assertIsNone(ot.place_box((0.0,) * 3, (bad, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0),
                                           ((0.0,) * 3, (1.0,) * 3)))
            if bad:
                self.assertIsNone(ot.place_box((bad, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0),
                                               ((0.0,) * 3, (1.0,) * 3)))
        # Merged Hull+Chassis spans world Y [0.0 - 0.55, 2.1 + 0.55] = [-0.55, 2.65] -> center 1.05, half 1.60
        self.assertAlmostEqual(obbs[0][1], 1.05, places=5)
        self.assertAlmostEqual(obbs[0][11], 1.0 / 1.60, places=5)

        # pack_shm_bytes exact 224-byte layout with zero-filled unused slots
        packed = ot.pack_shm_bytes(1234, 4, 987654321, True, [obbs[0]])
        self.assertEqual(len(packed), 224)
        unpacked = struct.unpack("<4sIIIQII48f", packed)
        self.assertEqual(unpacked[:7], (b"WGOT", 1, 1234, 4, 987654321, 1, 1))
        self.assertAlmostEqual(unpacked[7 + 1], 1.05, places=5)
        self.assertTrue(all(v == 0.0 for v in unpacked[7 + 16:]))

        # Real Win32 shared-memory publisher write + seqlock readback
        test_name = f"Local\\WotGimOwnTankTest_{os.getpid()}_{id(self)}"
        pub = ot._ShmPublisher(pid=5555, name=test_name)
        self.assertTrue(pub.open())
        try:
            pub.write(True, obbs[:2])
            raw = pub._map[:ot.SHM_STRUCT_SIZE]
            fields = struct.unpack("<4sIIIQII48f", raw)
            self.assertEqual(fields[0], b"WGOT")
            self.assertEqual(fields[1], 1)
            self.assertEqual(fields[2], 5555)
            self.assertEqual(fields[3], 2)  # seqlock incremented to odd(1) then even(2)
            self.assertLess(abs(fields[4] - time.time() * 1000), 5000)  # Unix ms, same clock as the proxy
            self.assertEqual(fields[5], 1)
            self.assertEqual(fields[6], 2)
            self.assertAlmostEqual(fields[7 + 1], 1.05, places=5)
            self.assertTrue(all(v == 0.0 for v in fields[7 + 32:]))

            # The same pose is not written again until the 250 ms heartbeat, which only moves the timestamp.
            start = pub._last_write_ms
            with mock.patch.object(ot, "_now_ms", return_value=start + 249):
                pub.write(True, obbs[:2])
            self.assertEqual(pub._map[:ot.SHM_STRUCT_SIZE], raw)
            with mock.patch.object(ot, "_now_ms", return_value=start + 250):
                pub.write(True, obbs[:2])
            self.assertEqual(pub._map[:ot.SHM_STRUCT_SIZE],
                             ot.pack_shm_bytes(5555, 4, start + 250, True, obbs[:2]))
            with mock.patch.object(ot, "_now_ms", return_value=start + 251):
                pub.write(True, obbs[1:])  # a new pose goes out at once
            self.assertEqual(pub._map[:ot.SHM_STRUCT_SIZE],
                             ot.pack_shm_bytes(5555, 6, start + 251, True, obbs[1:]))

            with mock.patch.object(ot, "_now_ms", return_value=start + 252):
                pub.write(True, obbs[1:], True)  # a replay starting goes out at once, on the same pose
            self.assertEqual(pub._map[:ot.SHM_STRUCT_SIZE],
                             ot.pack_shm_bytes(5555, 8, start + 252, True, obbs[1:], True))
            self.assertEqual(struct.unpack_from("<I", pub._map, 24)[0], ot.SHM_FLAG_ACTIVE | ot.SHM_FLAG_REPLAY)
            with mock.patch.object(ot, "_now_ms", return_value=start + 253):
                pub.write(False, (), True)  # no own tank in the replay
            self.assertEqual(struct.unpack_from("<II", pub._map, 24), (ot.SHM_FLAG_REPLAY, 0))

            pub.write(False, ())
            raw2 = pub._map[:ot.SHM_STRUCT_SIZE]
            fields2 = struct.unpack("<4sIIIQII48f", raw2)
            self.assertEqual(fields2[3], 12)
            self.assertEqual(fields2[5], 0)
            self.assertEqual(fields2[6], 0)
            self.assertTrue(all(v == 0.0 for v in fields2[7:]))
        finally:
            pub.close()
        self.assertIsNone(pub._map)

    def test_own_tank_replay_flag_only_while_a_replay_plays(self):
        from unified.garage_sync import mod_wotgim_own_tank as ot
        self.assertFalse(ot._replay_playing())  # no BattleReplay module here
        for playing, recording, expected in ((True, False, True), (True, True, False), (False, False, False)):
            game = SimpleNamespace(isPlaying=lambda playing=playing: playing,
                                   g_replayCtrl=SimpleNamespace(isRecording=recording))
            with mock.patch.object(ot, "BattleReplay", game):
                self.assertIs(ot._replay_playing(), expected)

    def test_own_tank_replay_sends_the_flag_and_skips_the_boxes(self):
        """Pass::ReadShm returns Replay before it looks at the boxes, so a replay needs only a fresh flag."""
        from unified.garage_sync import mod_wotgim_own_tank as ot
        delays, clock, playing = [], [1000], [True]
        pub = ot._ShmPublisher(pid=9, name=f"Local\\WotGimOwnTankReplay_{os.getpid()}")
        obbs = [(float(i),) * 16 for i in range(3)]
        with mock.patch.multiple(
            ot, _publisher=pub, _running=True, _cb_id=None, _now_ms=lambda: clock[0],
            BigWorld=SimpleNamespace(callback=lambda delay, _fn: delays.append(delay)),
            _replay_playing=lambda: playing[0],
        ), mock.patch.object(ot, "_find_own_vehicle", return_value=object()) as find, \
                mock.patch.object(ot, "extract_vehicle_obbs", return_value=obbs) as extract:
            self.assertTrue(pub.open())
            self.addCleanup(pub.close)
            for _ in range(100):  # five seconds: the proxy drops a mapping older than two
                clock[0] += 50
                ot._tick()
                _, _, _, seq, stamp, flags, count = struct.unpack_from("<4sIIIQII", pub._map, 0)
                self.assertEqual((seq & 1, flags, count), (0, ot.SHM_FLAG_REPLAY, 0))
                self.assertLess(clock[0] - stamp, ot._HEARTBEAT_MS)
            find.assert_not_called()
            extract.assert_not_called()

            playing[0] = False  # the boxes are back on the next frame
            ot._tick()
            self.assertEqual(struct.unpack_from("<II48f", pub._map, 24),
                             (ot.SHM_FLAG_ACTIVE, 3) + obbs[0] + obbs[1] + obbs[2])
            self.assertEqual(set(delays), {ot._ACTIVE_INTERVAL})

            find.return_value = None
            ot._tick()
            self.assertEqual(struct.unpack_from("<II", pub._map, 24), (0, 0))
            self.assertEqual(delays[-1], ot._IDLE_INTERVAL)

    def test_own_tank_place_box_is_bit_identical_to_the_plain_formula(self):
        import random
        from unified.garage_sync import mod_wotgim_own_tank as ot
        rng = random.Random(7)
        for _ in range(500):
            origin, *basis = [tuple(rng.uniform(-2.0, 2.0) for _ in range(3)) for _ in range(4)]
            centre, half = [tuple(rng.uniform(0.05, 4.0) for _ in range(3)) for _ in range(2)]
            expected = [origin[i] + centre[0] * basis[0][i] + centre[1] * basis[1][i] + centre[2] * basis[2][i]
                        for i in range(3)] + [0.0]
            for (x, y, z), size in zip(basis, half):
                length = (x * x + y * y + z * z) ** 0.5
                inv = 1.0 / length
                expected += [x * inv, y * inv, z * inv, 1.0 / (size * length)]
            self.assertEqual(ot.place_box(origin, *basis, (centre, half)), tuple(expected))

    def test_own_tank_tracker_stays_off_when_its_shadows_are_off(self):
        from unified.garage_sync import mod_wotgim_own_tank as ot
        with tempfile.TemporaryDirectory() as tmp:
            ini = Path(tmp) / "eu_shadow_proxy.ini"
            self.assertFalse(ot._switched_off(str(ini)))  # no file: keep publishing
            for text, off in (("[ShadowProxy]\r\nOwnTankSSS=0\r\n", True), ("[ShadowProxy]\r\nOwnTankSSS=1\r\n", False),
                              ("[ShadowProxy]\n; OwnTankSSS=0\nowntanksss = 1\n", False), ("[ShadowProxy]\nEnabled=0\n", False)):
                ini.write_text(text, encoding="utf-8", newline="")
                self.assertIs(ot._switched_off(str(ini)), off, text)
        for off in (True, False):
            with mock.patch.object(ot, "_switched_off", return_value=off):
                ot.init()
                self.assertIs(ot._running, not off)
                ot.fini()

    def test_own_tank_mod_imports_without_ctypes(self):
        """WoT's Python 2.7 has no _ctypes (game.log 2026-12-15); the mod must load and publish without it."""
        import importlib
        import sys
        with mock.patch.dict(sys.modules, {"ctypes": None}):
            sys.modules.pop("unified.garage_sync.mod_wotgim_own_tank", None)
            ot = importlib.import_module("unified.garage_sync.mod_wotgim_own_tank")
            pub = ot._ShmPublisher(pid=7, name=f"Local\\WotGimOwnTankNoCtypes_{os.getpid()}")
            self.assertTrue(pub.open())
            pub.write(True, [(0.0,) * 16])
            self.assertEqual(struct.unpack_from("<I", pub._map, 12)[0], 2)
            pub.close()
        sys.modules.pop("unified.garage_sync.mod_wotgim_own_tank", None)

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

            from unified.core import recipe as core_recipe

            core_res = unified_core.build_unified_core_wotmod(str(root), cfg, out_dir=str(out_dir))
            with zipfile.ZipFile(core_res["path"]) as zf:
                for mod_entry in (unified_core.GARAGE_MOD_ENTRY, core_recipe.OWN_TANK_MOD_ENTRY,
                                  core_recipe.TRACK_MUD_MOD_ENTRY):
                    info = zf.getinfo(mod_entry)
                    self.assertEqual(info.compress_type, zipfile.ZIP_STORED)
                    self.assertEqual(zf.read(mod_entry)[:4], PY27_MAGIC)

            before_sig = unified_core._core_config_signature(str(root), cfg)
            real_src = core_recipe._core_source
            with mock.patch.object(
                core_recipe,
                "_core_source",
                side_effect=lambda p, *m: "changed" if p.replace("\\", "/").endswith("mod_wotgim_own_tank.py") else real_src(p, *m),
            ):
                self.assertNotEqual(unified_core._core_config_signature(str(root), cfg), before_sig)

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
                with RustHostServer(cfg_path, data_dir=tmp) as host:
                    st, data, _ = host.request("GET", "/api/garage")
                    self.assertEqual(st, 200)
                    self.assertTrue(data["available"])
                    self.assertEqual(data["equipped_camo_entries"], [camo_entry])
                    self.assertIn("GB59_Cruiser_Mk_IV", data["vehicles"])
            finally:
                if old_env is None:
                    os.environ.pop("WOT_GIM_GARAGE_SNAPSHOT", None)
                else:
                    os.environ["WOT_GIM_GARAGE_SNAPSHOT"] = old_env

    def test_exporter_style_lookup_uses_intcd_and_checks_type(self):
        import sys
        import types
        source = (REPO_ROOT / 'unified' / 'garage_sync' / 'mod_wotgim_garage.py').read_text(encoding='utf-8')
        tree = ast.parse(source)
        func = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_lookup_style_item')
        scope = {'GUI_ITEM_TYPE': SimpleNamespace(STYLE=11, ARTEFACT=19)}
        exec(compile(ast.Module(body=[func], type_ignores=[]), '<exporter>', 'exec'), scope)
        fake_items = types.ModuleType('items')
        fake_items.__path__ = []
        fake_items.makeIntCompactDescrByID = lambda kind, subtype, sid: 100000 + subtype * 1000 + sid
        fake_comp = types.ModuleType('items.components')
        fake_comp.__path__ = []
        fake_consts = types.ModuleType('items.components.c11n_constants')
        fake_consts.CustomizationType = SimpleNamespace(STYLE=11)
        good_style = SimpleNamespace(itemTypeID=11, userName='Bag of Bones', is3D=False)
        wrong_item = SimpleNamespace(itemTypeID=19, userName='Small Repair Kit')
        by_cd = {1227: wrong_item, 112227: good_style}
        cache = SimpleNamespace(items=SimpleNamespace(getItemByCD=by_cd.get))
        with mock.patch.dict(sys.modules, {'items': fake_items, 'items.components': fake_comp, 'items.components.c11n_constants': fake_consts}):
            self.assertIs(scope['_lookup_style_item'](cache, 1227), good_style)
            by_cd[112227] = wrong_item
            self.assertIsNone(scope['_lookup_style_item'](cache, 1227))
            self.assertIsNone(scope['_lookup_style_item'](cache, 0))
            self.assertIsNone(scope['_lookup_style_item'](cache, 'bad'))

    def test_match_garage_snapshot_resolves_style_names_from_catalog_and_hides_legacy_junk(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg_dir = root / "res" / "packages"
            pkg_dir.mkdir(parents=True)
            lc_dir = root / "res" / "text" / "lc_messages"
            lc_dir.mkdir(parents=True)
            (root / "version.xml").write_text("<version.xml><version> v.2.4.2.1 #1 </version></version.xml>", encoding="utf-8")

            # Build minimal LE .mo catalog with one entry.
            k = b"special_style/ny2026_7"
            v = b"Bag of Bones"
            header = struct.pack("<IIIIIII", 0x950412DE, 0, 1, 28, 36, 0, 0)
            orig_off = 44
            trans_off = orig_off + len(k) + 1
            mo_bytes = header + struct.pack("<II", len(k), orig_off) + struct.pack("<II", len(v), trans_off) + k + b"\x00" + v + b"\x00"
            (lc_dir / "vehicle_customization.mo").write_bytes(mo_bytes)

            def style_xml(sid, user_string, models_set=""):
                root_node = wot_common.BWNode("root", wot_common.TYPE_SECTION)
                grp = wot_common.BWNode("itemGroup", wot_common.TYPE_SECTION)
                st = wot_common.BWNode("style", wot_common.TYPE_SECTION)
                st.children.append(wot_common.BWNode("id", wot_common.TYPE_INT, sid))
                st.children.append(wot_common.BWNode("userString", wot_common.TYPE_STRING, user_string))
                if models_set:
                    st.children.append(wot_common.BWNode("modelsSet", wot_common.TYPE_STRING, models_set))
                grp.children.append(st)
                root_node.children.append(grp)
                return wot_common.encode_packed_xml(root_node)

            with zipfile.ZipFile(pkg_dir / "scripts.pkg", "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("scripts/item_defs/customization/styles/unified.xml", style_xml(1227, "#vehicle_customization:special_style/ny2026_7"))
                zf.writestr("scripts/item_defs/customization/styles/unified_CN.xml", style_xml(1227, "Wrong CN Name"))
                zf.writestr("scripts/item_defs/customization/styles/germany.xml", style_xml(1400, "Iron Guard", "G73_3Dst"))

            snap_path = root / "garage_snapshot.json"
            snap_path.write_text(json.dumps({
                "version": 1,
                "updated_at": 1700000000,
                "vehicles": [{
                    "nation_tag": "usa",
                    "vehicle_dir": "A186_XM94_Shadow",
                    "display_name": "XM94 Shadow",
                    "tier": 8,
                    "styles": [
                        {"id": 1227, "name": "Small Repair Kit", "is_3d": False, "models_set": ""},
                        {"id": 9999, "name": "Small First Aid Kit", "is_3d": False, "models_set": ""},
                        {"id": 1400, "name": "1400", "is_3d": False, "models_set": ""},
                    ],
                }],
            }), encoding="utf-8")

            matched = match_garage_snapshot(str(root), str(snap_path))
            styles = {s["id"]: s for s in matched["vehicles"]["A186_XM94_Shadow"]["styles"]}
            self.assertEqual(styles[1227]["name"], "Bag of Bones")
            self.assertTrue(styles[1227]["name_verified"])
            self.assertEqual(styles[9999]["name"], "")
            self.assertFalse(styles[9999]["name_verified"])
            self.assertEqual(styles[1400]["name"], "Iron Guard")
            self.assertTrue(styles[1400]["is_3d"])
            self.assertEqual(styles[1400]["models_set"], "G73_3Dst")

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
