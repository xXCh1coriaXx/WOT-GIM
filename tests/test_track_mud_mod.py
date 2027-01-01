"""The in-game mod that measures track mud: distance, ground, water, replay seeks and the shared memory layout."""

import math
import os
import struct
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from unified.garage_sync import mod_wotgim_track_mud as tm
from unified.garage_sync.py27_pyc import build_py27_exec_pyc, check_py27_source_syntax

GRASS, SAND, STONE, SNOW, DIRT, WATER = 101, 103, 111, 110, 114, 253
LAND = dict(contact=(True, True), kinds=[DIRT, DIRT], water=0.0, snow=False)  # soft ground
SOFT_WET = 0.6


def shares(state, side=0):
    return dict(zip(("soil", "grass", "sand", "rock", "snow"), state.sides[side].mix))



def drive(state, metres, start=0.0, z=0.0, speed=10.0, yaw=0.0, **over):
    """Straight ahead in 0.3 s steps. Returns (time, z)."""
    now, args = start, dict(LAND, **over)
    state.advance(now, (0.0, 0.0, z, yaw), **args)
    left = metres
    while left > 1e-6:
        step = min(speed * 0.3, left)
        left -= step
        z += step
        now += 0.3
        state.advance(now, (0.0, 0.0, z, yaw), **args)
    return now, z


class BuildupTests(unittest.TestCase):
    def test_source_runs_on_python27(self):
        src = Path(tm.__file__).read_text(encoding="utf-8")
        check_py27_source_syntax(src)
        self.assertNotIn("ctypes", src)
        self.assertIn(b"WotGimTrackMud_", build_py27_exec_pyc(src, filename="mod_wotgim_track_mud.py"))

    def test_starts_clean_and_grows_only_with_distance(self):
        state = tm.VehicleState()
        for i in range(100):
            state.advance(i * 0.3, (5.0, 1.0, 5.0, 0.0), **LAND)
        self.assertEqual(state.sides[0].values(), tm.Side().values())
        seen, now, z = [], 30.0, 5.0
        for _ in range(40):
            z += 2.0
            now += 0.3
            state.advance(now, (5.0, 1.0, z, 0.0), **LAND)
            seen.append(state.sides[0].link)
        self.assertEqual(seen, sorted(seen))
        self.assertLess(max(b - a for a, b in zip([0.0] + seen, seen)), 0.2)
        self.assertGreater(seen[-1], 0.95)

    def test_amount_does_not_depend_on_speed(self):
        slow, fast = tm.VehicleState(), tm.VehicleState()
        drive(slow, 30.0, speed=2.0)
        drive(fast, 30.0, speed=18.0)
        self.assertAlmostEqual(slow.sides[0].link, fast.sides[0].link, places=6)

    def test_ground_sets_the_steady_amount_and_hard_ground_sheds(self):
        steady = {}
        for kind in (STONE, GRASS, SAND, 105, DIRT):
            state = tm.VehicleState()
            now, z = drive(state, 600.0, kinds=[kind, kind])
            steady[kind] = state.sides[0].link
        self.assertAlmostEqual(steady[STONE], 0.10, places=2)
        for kind in (GRASS, SAND, 105):
            self.assertAlmostEqual(steady[kind], 0.48, places=2)
        self.assertGreater(steady[DIRT], 0.99)
        self.assertAlmostEqual(state.sides[0].wet, SOFT_WET, places=2)
        drive(state, 60.0, now, z, kinds=[STONE, STONE])
        self.assertLess(state.sides[0].link, 0.16)

    def test_deposit_becomes_the_ground_it_rolls_over(self):
        state = tm.VehicleState()
        now, z = drive(state, 60.0, kinds=[SAND, SAND])
        self.assertAlmostEqual(shares(state)["sand"], 1.0, places=2)
        now, z = drive(state, 8.0, now, z, kinds=[STONE, STONE])
        both = shares(state)
        self.assertTrue(both["sand"] > 0.5 and both["rock"] > 0.25, both)  # sandy and rocky for a while
        now, z = drive(state, 60.0, now, z, kinds=[STONE, STONE])  # also where hardly anything sticks
        self.assertGreater(shares(state)["rock"], 0.7)
        before = state.sides[0].mix
        now, z = drive(state, 20.0, now, z, kinds=[108, 108])  # a wooden bridge
        self.assertEqual(state.sides[0].mix, before)
        drive(state, 60.0, now, z, kinds=[GRASS, STONE])
        self.assertGreater(shares(state, 0)["grass"], 0.6)
        self.assertGreater(shares(state, 1)["rock"], 0.7)
        for side in state.sides:
            self.assertAlmostEqual(sum(side.mix), 1.0)

    def test_every_ground_has_shares_that_add_up(self):
        for _, mix in tm._KINDS.values():
            for shown in (mix, tm._SNOW_MAP[mix]) if mix else ():
                self.assertAlmostEqual(sum(shown), 1.0)

    def test_pivot_turn_rolls_both_tracks(self):
        state = tm.VehicleState()
        for i in range(60):
            state.advance(i * 0.3, (0.0, 0.0, 0.0, (i * 0.2 + math.pi) % (2 * math.pi) - math.pi), **LAND)
        self.assertGreater(state.sides[0].link, 0.4)
        self.assertAlmostEqual(state.sides[0].link, state.sides[1].link, places=6)

    def test_outer_track_collects_more_in_a_right_turn(self):
        state, x, z = tm.VehicleState(), 0.0, 0.0
        for i in range(20):
            yaw = i * 0.1
            state.advance(i * 0.3, (x, 0.0, z, yaw), **LAND)
            x += math.sin(yaw + 0.05)
            z += math.cos(yaw + 0.05)
        self.assertGreater(state.sides[0].link, state.sides[1].link + 0.02)  # 0 is left

    def test_sides_follow_their_own_ground_and_contact(self):
        state = tm.VehicleState()
        drive(state, 100.0, kinds=[STONE, DIRT])
        self.assertLess(state.sides[0].link, 0.11)
        self.assertGreater(state.sides[1].link, 0.95)
        state = tm.VehicleState()
        drive(state, 100.0, contact=(False, True))
        self.assertEqual(state.sides[0].link, 0.0)

    def test_water_cleans_links_fully_and_wheels_as_deep_as_it_reaches(self):
        state = tm.VehicleState()
        now, z = drive(state, 100.0)
        now, z = drive(state, 44.0, now, z, water=0.3, kinds=[WATER, WATER])
        side = state.sides[0]
        self.assertLess(side.link, 0.01)
        self.assertAlmostEqual(side.wheels(), 0.4, delta=0.03)
        self.assertGreater(side.wet, 0.99)
        now, z = drive(state, 40.0, now, z, water=0.9, kinds=[WATER, WATER])
        self.assertLess(side.wheels(), 0.01)
        now, z = drive(state, 200.0, now, z)
        self.assertGreater(side.link, 0.99)
        self.assertGreater(side.wheels(), 0.99)
        drive(state, 300.0, now, z, kinds=[GRASS, GRASS])
        self.assertLess(side.wet, 0.05)

    def test_a_short_dip_wets_the_mud_and_keeps_it(self):
        for water in (0.1, 0.9):
            state = tm.VehicleState()
            now, z = drive(state, 100.0, kinds=[105, 105])
            side, before = state.sides[0], state.sides[0].link
            now, z = drive(state, 1.5, now, z, water=water, kinds=[105, 105], speed=3.0)
            self.assertGreater(side.wet, 0.8)
            self.assertGreaterEqual(side.link, before)
            self.assertGreaterEqual(side.wheels(), before)
            wet = side.wet
            now, z = drive(state, 20.0, now, z, kinds=[105, 105])
            self.assertTrue(wet * 0.6 < side.wet < wet * 0.8)
            self.assertGreater(side.link, before + 0.05)  # wet tracks pick up more
            drive(state, 300.0, now, z, kinds=[105, 105])
            self.assertLess(side.wet, 0.02)
            self.assertAlmostEqual(side.link, before, delta=0.03)

    def test_long_wading_washes_and_a_new_dip_starts_over(self):
        state = tm.VehicleState()
        now, z = drive(state, 100.0)
        full = state.sides[0].link
        now, z = drive(state, 4.0, now, z, water=0.9)
        self.assertGreater(state.sides[0].link, full * 0.95)
        now, z = drive(state, 15.0, now, z, water=0.9)
        self.assertLess(state.sides[0].link, full * 0.15)
        now, z = drive(state, 60.0, now, z)
        full = state.sides[0].link
        drive(state, 3.0, now, z, water=0.9)
        self.assertGreater(state.sides[0].link, full * 0.95)

    def test_a_dip_soon_after_a_long_wade_only_wets(self):
        state = tm.VehicleState()
        now, z = drive(state, 200.0, water=0.9)
        now, z = drive(state, 25.0, now, z)
        full = state.sides[0].link
        drive(state, 3.0, now, z, water=0.9)
        self.assertGreater(state.sides[0].link, full * 0.95)

    def test_mud_ground_is_wet_within_a_short_patch(self):
        state = tm.VehicleState()
        drive(state, 12.0, kinds=[114, GRASS])
        left, right = state.sides
        self.assertGreater(left.wet, 0.5)
        self.assertGreater(left.link, 0.6)
        self.assertEqual(right.wet, 0.0)

    def test_shallow_water_makes_mud_but_not_on_stone(self):
        state = tm.VehicleState()
        drive(state, 40.0, water=0.1, kinds=[GRASS, STONE])
        self.assertGreater(state.sides[0].link, 0.95)
        self.assertLess(state.sides[1].link, 0.11)

    def test_unknown_ground_keeps_the_deposit(self):
        state = tm.VehicleState()
        now, z = drive(state, 40.0)
        before = state.sides[0].link
        drive(state, 40.0, now, z, kinds=[0, 0])
        self.assertEqual(state.sides[0].link, before)

    def test_teleport_adds_nothing(self):
        state = tm.VehicleState()
        now, z = drive(state, 20.0)
        before = state.sides[0].link
        state.advance(now + 0.3, (400.0, 0.0, z, 0.0), **LAND)
        self.assertEqual(state.sides[0].link, before)

    def test_loading_at_the_map_origin_adds_nothing(self):
        # Measured in a replay: position 0, 0, 0 at clock 0 with unknown ground, then the spawn point at the real clock.
        loading = dict(LAND, kinds=[-1, -1])
        for placed in (LAND, loading):
            state = tm.VehicleState()
            for _ in range(9):
                state.advance(0.0, (0.0, 0.0, 0.0, 0.0), **loading)
            state.advance(51884.1, (-228.9, 4.6, -294.6, 0.9), **placed)
            for i in range(20):
                state.advance(51884.4 + i * 0.3, (-228.9, 4.6, -294.6, 0.9), **LAND)
            self.assertEqual(state.sides[0].values(), tm.Side().values())

    def test_coming_back_into_view_counts_only_the_way_between_the_two_places(self):
        state = tm.VehicleState()
        now, z = drive(state, 30.0, z=300.0, kinds=[GRASS, GRASS])
        direct = tm.VehicleState()
        drive(direct, 30.0, z=300.0, kinds=[GRASS, GRASS])
        state.advance(now + 20.0, (0.0, 0.0, 0.0, 0.0), **dict(LAND, kinds=[-1, -1]))
        for vehicle in (state, direct):
            vehicle.advance(now + 20.3, (0.0, 0.0, z + 10.0, 0.0), **dict(LAND, kinds=[GRASS, GRASS]))
        self.assertGreater(direct.sides[0].link, 0.0)
        self.assertEqual(state.sides[0].values(), direct.sides[0].values())

    def test_short_gap_with_unknown_ground_adds_nothing(self):
        state = tm.VehicleState()
        now, z = drive(state, 10.0)
        before = state.sides[0].link
        now, z = drive(state, 30.0, now, z, kinds=[-1, -1], speed=20.0)
        state.advance(now + 0.3, (0.0, 0.0, z, 0.0), **LAND)
        self.assertEqual(state.sides[0].link, before)

    def test_replay_seek_back_while_the_ground_is_unknown_starts_clean(self):
        state = tm.VehicleState(pending=150.0)
        state.advance(400.0, (0.0, 0.0, 0.0, 0.0), **dict(LAND, kinds=[-1, -1]))
        for i in range(5):
            state.advance(10.0 + i * 0.3, (50.0, 0.0, 50.0, 0.0), **LAND)
        self.assertEqual(state.sides[0].link, 0.0)

    def test_replay_seek_back_restores_that_moment(self):
        state = tm.VehicleState()
        now, z = drive(state, 120.0)
        first = state.sides[0].values()
        later, end = drive(state, 60.0, now, z, kinds=[SAND, STONE])
        drive(state, 40.0, later, end, water=0.9)
        self.assertNotEqual(state.sides[0].values(), first)
        state.advance(now, (0.0, 0.0, z, 0.0), **LAND)
        self.assertLessEqual(state.sides[0].link, first[0] + 1e-9)
        self.assertEqual((state.sides[0].mix, state.sides[1].mix, state.sides[0].waded), (first[5], first[5], 0.0))
        state.advance(-1.0, (0.0, 0.0, 0.0, 0.0), **LAND)
        self.assertEqual(state.sides[0].link, 0.0)

    def test_small_clock_corrections_do_not_reset_the_deposit(self):
        state = tm.VehicleState()
        now, z = drive(state, 30.0)
        before = state.sides[0].values()
        state.advance(state.pose_time - 0.1, (0.0, 0.0, z, 0.0), **LAND)
        self.assertEqual(state.sides[0].values(), before)
        drive(state, 10.0, now, z)
        self.assertGreater(state.sides[0].link, before[0])

    def test_vehicle_first_seen_late_has_already_driven(self):
        arena = SimpleNamespace(period=3, periodEndTime=1000.0, periodLength=900.0)
        self.assertEqual(tm._unseen_metres(arena, 100.0), 0.0)
        self.assertEqual(tm._unseen_metres(SimpleNamespace(period=2), 500.0), 0.0)
        state = tm.VehicleState(tm._unseen_metres(arena, 400.0))
        state.advance(400.0, (0.0, 0.0, 0.0, 0.0), **dict(LAND, kinds=[-1, -1]))
        self.assertEqual(state.sides[0].link, 0.0)  # waits for the ground
        state.advance(400.3, (0.0, 0.0, 0.0, 0.0), **LAND)
        self.assertGreater(state.sides[0].link, 0.99)

    def test_snow_mixes_in_soil(self):
        state = tm.VehicleState()
        now, z = drive(state, 60.0, snow=True, kinds=[SNOW, SNOW])
        self.assertAlmostEqual(shares(state)["soil"], 0.30, places=3)
        self.assertAlmostEqual(shares(state)["snow"], 0.70, places=3)
        drive(state, 200.0, now, z, snow=True, kinds=[104, 104])
        self.assertAlmostEqual(shares(state)["soil"], 0.86, places=2)

    def test_map_materials(self):
        for preset, color, expected in (("x/dirt_preset_dust_1.xml", (.63, .53, .42), tm.SAND),
                                        ("x/dirt_preset_snow_1.xml", (.9, .9, .9), tm.SNOW),
                                        ("x/dirt_preset_wetmud.xml", (.51, .43, .33), tm.MUD),
                                        ("x/dirt_preset_new.xml", (.95, .95, .95), tm.SNOW), ("", (.3, .3, .3), tm.MUD)):
            material, tint = tm.map_material(preset, color)
            self.assertEqual(material, expected)
            self.assertTrue(all(0.6 <= t <= 1.5 for t in tint))


class Matrix:
    def __init__(self, pose):
        self.translation, self.yaw = SimpleNamespace(x=pose[0], y=pose[1], z=pose[2]), pose[3]


class Section:
    def __init__(self, values):
        self.values = values

    def readString(self, key):
        return self.values[key]

    readVector3 = readString


class TrackerTests(unittest.TestCase):
    """The mod against a stand-in for the game."""

    def setUp(self):
        self.now, self.pending = 100.0, None
        self.vehicles = [self.vehicle(7, 0.0), self.vehicle(8, 30.0)]
        self.player = SimpleNamespace(
            arena=SimpleNamespace(arenaType=SimpleNamespace(geometryName="28_desert"), period=2),
            arenaUniqueID=1234, playerVehicleID=7, vehicles=self.vehicles, getVehicleAttached=lambda: None)
        self.big = SimpleNamespace(
            player=lambda: self.player, serverTime=lambda: self.now, callback=self.callback, cancelCallback=lambda _id: None,
            camera=lambda: SimpleNamespace(position=SimpleNamespace(x=1.0, y=2.0, z=3.0)),
            projection=lambda: SimpleNamespace(fov=math.radians(90)))
        files = {"spaces/28_desert/environments/environments.xml": Section({"activeEnvironment": "A.B"}),
                 "spaces/28_desert/environments/A-B/environment.xml": Section(
                     {"dirt/configFile": "x/dirt_preset_dust_1.xml", "dirt/color": (.63, .53, .42)})}
        for patch in (mock.patch.object(tm, "BigWorld", self.big), mock.patch.object(tm, "ResMgr", SimpleNamespace(openSection=files.get)),
                      mock.patch.object(tm, "Math", SimpleNamespace(Matrix=Matrix)), mock.patch.object(tm, "_switched_on", return_value=True),
                      mock.patch.object(tm, "shm_mapping_name", lambda pid: f"Local\\WotGimTrackMudTest_{os.getpid()}_{id(self)}")):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(tm.fini)

    def callback(self, _delay, function):
        self.pending = function
        return 1

    @staticmethod
    def vehicle(vid, x):
        return SimpleNamespace(id=vid, appearance=SimpleNamespace(
            compoundModel=SimpleNamespace(matrix=[x, 0.0, 0.0, 0.0]), isLeftSideFlying=False, isRightSideFlying=False,
            terrainMatKind=[DIRT, DIRT, DIRT], isInWater=False,
            waterSensor=SimpleNamespace(waterHeightWorld=0.0)))

    def read(self):
        data = tm._publisher._map[:]
        head = struct.unpack_from("<4sIIIQII", data)
        scene = struct.unpack_from("<II7f", data, 32)
        return head, scene, [struct.unpack_from("<II22f", data, 80 + 96 * i) for i in range(head[6])]

    def test_says_once_that_it_runs_and_once_per_battle_what_it_sees(self):
        with mock.patch.object(tm, "LOG_WARNING") as log:
            tm.init()
            for unique_id in (1234, 1235):
                self.player.arenaUniqueID = unique_id
                for _ in range(120):
                    self.now += 0.1
                    self.pending()
        self.assertEqual([call.args[0] for call in log.call_args_list],
                         ["[WOT-GIM] Track mud: on"] + ["[WOT-GIM] Track mud: battle data running, sand, 2 tanks"] * 2)

    def test_a_tick_waits_out_a_busy_frame_but_never_for_long(self):
        tm._usual_ms = None
        tm.init()
        work = [20.0]
        with mock.patch.object(tm.sys, "_wot_work_ms", lambda: work[0], create=True):
            self.pending()
            seq = self.read()[0][3]

            def tick():
                self.now += 0.1
                self.pending()
                return self.read()[0][3] != seq

            self.assertTrue(tick())
            seq = self.read()[0][3]
            work[0] = 30.0
            self.assertEqual([tick() for _ in range(3)], [False, False, True])
            seq = self.read()[0][3]
            self.assertFalse(tick())
            work[0] = 20.0
            self.assertTrue(tick())
            work[0] = 24.0  # a computer that stays slower gets used to it
            waits = 0
            for _ in range(60):
                seq = self.read()[0][3]
                waits = 0 if tick() else waits + 1
                self.assertLessEqual(waits, tm._MAX_WAITS)
            self.assertTrue(all(tick() for _ in range(5)))
        seq = self.read()[0][3]
        self.assertTrue(tick())  # without the CPU optimizer

    def test_says_nothing_when_off(self):
        with mock.patch.object(tm, "LOG_WARNING") as log, mock.patch.object(tm, "_switched_on", return_value=False):
            tm.init()
        log.assert_not_called()
        self.assertIsNone(tm._publisher)

    def test_publishes_the_layout_the_proxy_reads(self):
        tm.init()
        head, _, _ = self.read()
        self.assertEqual((head[0], head[1], head[2], head[5]), (b"WGTM", 2, os.getpid(), 0))
        for _ in range(150):
            self.now += 0.1
            self.vehicles[0].appearance.compoundModel.matrix[2] += 1.0
            self.pending()
        head, scene, rows = self.read()
        self.assertEqual((head[5], head[6], head[3] % 2), (1, 2, 0))
        self.assertLess(abs(head[4] - time.time() * 1000), 5000)
        self.assertEqual(scene[1], tm.SAND)
        self.assertEqual(scene[5:8], (1.0, 2.0, 3.0))
        self.assertAlmostEqual(scene[8], 1.0, places=5)
        own, other = sorted(rows)
        self.assertEqual((own[:2], other[:2]), ((7, 1), (8, 0)))
        self.assertEqual(own[2:5], (0.0, 0.0, 150.0))
        self.assertGreater(own[8], 0.99)
        self.assertGreater(own[10], 0.99)
        self.assertEqual(other[8:12], (0.0,) * 4)
        self.assertAlmostEqual(own[12], SOFT_WET, delta=0.06)
        self.assertEqual(own[14:], (1.0, 0.0, 0.0, 0.0, 0.0) * 2)
        self.assertEqual(other[14:], (0.0, 0.0, 1.0, 0.0, 0.0) * 2)  # nothing picked up yet: the map's own

    def test_new_battle_starts_clean_and_garage_goes_idle(self):
        tm.init()
        for _ in range(100):
            self.now += 0.1
            self.vehicles[0].appearance.compoundModel.matrix[2] += 1.0
            self.pending()
        session = self.read()[1][0]
        self.player.arenaUniqueID = 1235
        self.pending()
        _, scene, rows = self.read()
        self.assertNotEqual(scene[0], session)
        self.assertEqual(max(rows)[8:12], (0.0,) * 4)
        self.assertEqual(min(rows)[8:12], (0.0,) * 4)
        self.player = SimpleNamespace()
        self.pending()
        self.assertEqual(self.read()[0][5:], (0, 0))

    def test_one_broken_vehicle_does_not_stop_the_rest(self):
        self.vehicles.insert(0, SimpleNamespace(id=9, appearance=SimpleNamespace(compoundModel=object())))
        tm.init()
        self.pending()
        self.assertEqual(len(self.read()[2]), 2)

    def test_more_than_forty_vehicles_keep_the_own_and_the_nearest(self):
        self.vehicles[:] = [self.vehicle(100 + i, 10.0 * i) for i in range(50)] + [self.vehicle(7, 9000.0)]
        tm.init()
        self.pending()
        ids = [row[0] for row in self.read()[2]]
        self.assertEqual(len(ids), 40)
        self.assertIn(7, ids)
        self.assertEqual(max(ids), 138)

    def test_unreadable_map_falls_back_to_dry_soil(self):
        self.player.arena.arenaType.geometryName = "missing"
        tm.init()
        self.pending()
        self.assertEqual(self.read()[1][1], tm.DRY)

    def test_water_depth(self):
        appearance = self.vehicles[0].appearance
        appearance.isInWater = True
        appearance.waterSensor.waterHeightWorld = 10.45
        self.assertAlmostEqual(tm._water_share(appearance, 10.0), 0.5)
        self.assertAlmostEqual(tm._water_share(appearance, 5.0), 1.0)
        self.assertAlmostEqual(tm._water_share(appearance, 10.6), 0.05 / 0.9)  # on the bank
        for far in (500.0, 14.0, -40.0):  # seen on far tanks
            self.assertEqual(tm._water_share(appearance, far), 0.0)
        appearance.isInWater = False
        self.assertEqual(tm._water_share(appearance, 10.0), 0.0)


class SwitchTests(unittest.TestCase):
    def test_runs_only_when_the_setting_is_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            ini = Path(tmp) / "x.ini"
            self.assertFalse(tm._switched_on(str(ini)))
            for text, on in (("[ShadowProxy]\r\nTrackMud=1\r\n", True), ("[ShadowProxy]\nTrackMud=0\n", False),
                             ("[ShadowProxy]\n; TrackMud=1\n", False), ("[ShadowProxy]\nEnabled=1\n", False)):
                ini.write_text(text, encoding="utf-8", newline="")
                self.assertIs(tm._switched_on(str(ini)), on, text)


if __name__ == "__main__":
    unittest.main()
