# -*- coding: utf-8 -*-
"""Tells the WOT G.I.M graphics proxy how much mud, snow or sand each battle vehicle carries (WoT Python 2.7).

The amount grows only with the distance a track rolls, starts at zero in every battle and depends on the ground
below it. Water washes it off. Positions go out ten times a second; the proxy moves them along between ticks.
"""

import math
import mmap
import os
import re
import struct
import time
import zlib

try:
    import BigWorld
except ImportError:
    BigWorld = None

try:
    import Math
except ImportError:
    Math = None

try:
    import ResMgr
except ImportError:
    ResMgr = None

try:
    from debug_utils import LOG_WARNING
except ImportError:
    def LOG_WARNING(_msg):
        pass

# Layout: struct Shm in shadows/proxy/track_mud.h
SHM_MAGIC = b'WGTM'
SHM_VERSION = 1
SHM_FLAG_ACTIVE = 1
SHM_SEQ_OFFSET = 12
MAX_VEHICLES = 40
_HEADER = struct.Struct('<4sIIIQII')
_SCENE = struct.Struct('<II3f3ff3I')
_VEHICLE = struct.Struct('<II3f3f2f2f2ffI')
_SEQ = struct.Struct('<I')
SHM_SIZE = _HEADER.size + _SCENE.size + MAX_VEHICLES * _VEHICLE.size

PROXY_INI = 'win64/eu_shadow_proxy.ini'  # from the game folder, where the client runs

_ACTIVE_INTERVAL = 0.1
_IDLE_INTERVAL = 0.5
_REPORT_TICK = 50  # five seconds in, when the tanks are there
_STATE_TICKS = 3  # each vehicle's buildup advances every third tick, a third of them at a time

MUD, DRY, SNOW, SAND = range(4)  # enum Material in track_mud.h
_NAMES = {MUD: 'mud', DRY: 'dry soil', SNOW: 'snow', SAND: 'sand'}
_PRESETS = {
    'dust_1': SAND, 'snow_1': SNOW, 'wetmud': MUD,
    'drymud': DRY, 'citymaps': DRY, 'citymaps2': DRY, 'dirt_1': DRY, 'dirt_2': DRY,
}
# The map dirt colour each palette in track_mud.cpp was tuned for.
_REFERENCE = {MUD: (0.45, 0.40, 0.34), SNOW: (0.90, 0.90, 0.90), DRY: (0.51, 0.43, 0.33), SAND: (0.65, 0.55, 0.44)}

HARD, MEDIUM, SOFT = 1, 2, 3  # the game's ground types firm, medium and soft
# The steady amount on each ground, and the metres that cover about 63 % of the way to it.
_RATE = {HARD: (0.10, 30.0), MEDIUM: (0.48, 55.0), SOFT: (1.0, 22.0)}
_SHED_METRES = 45.0
_RINSE_METRES = 6.0
_DRY_METRES = 60.0
# material_kinds.xml ids, used where the ground type says nothing (none, slope, death zone).
_KIND_GROUND = {}
_KIND_GROUND.update(dict.fromkeys((106, 107, 108, 109, 111, 112, 117), HARD))
_KIND_GROUND.update(dict.fromkeys((101, 102, 103, 104, 105, 113), MEDIUM))
_KIND_GROUND.update(dict.fromkeys((110, 114, 115, 116), SOFT))
# The share of soil mixed into snow. Bare soil on a snow map gives mostly dirt.
_SNOW_SOIL = {HARD: 0.50, MEDIUM: 0.45, SOFT: 0.36}
_SOIL_KINDS = frozenset((101, 102, 104, 105, 114))  # grass, moss, forest ground, ground, dirt
_SOIL_BLEND_METRES = 15.0

_TRACK_HALF_WIDTH = 1.4
_WHEEL_HEIGHT = 0.9
_MAX_SPEED = 40.0  # m/s; faster than this is a teleport or a replay seek
_UNSEEN_SPEED = 3.0  # m/s assumed for a vehicle that was out of sight
_UNSEEN_METRES = 150.0
_CHECKPOINT_SECONDS = 5.0
_CLOCK_JITTER = 0.5  # seconds the server clock may step back without it being a replay seek


def shm_mapping_name(pid=None):
    return u'Local\\WotGimTrackMud_%d' % int(os.getpid() if pid is None else pid)


def _now_ms():
    """Wall-clock Unix milliseconds: the proxy reads the same clock."""
    return int(time.time() * 1000.0)


def map_material(preset, color):
    """The deposit for a map, from its dirt preset file and dirt colour."""
    match = re.search(r'dirt_preset_(\w+)\.xml', preset or '')
    material = _PRESETS.get(match.group(1)) if match else None
    if material is None:
        light = sum(color) / 3.0
        material = SNOW if light > 0.8 else SAND if light > 0.52 else MUD if light < 0.41 else DRY
    tint = tuple(min(max(c / r, 0.6), 1.5) for c, r in zip(color, _REFERENCE[material]))
    return material, tint


def ground_class(ground, kind):
    """HARD, MEDIUM or SOFT. None for water and unknown ground: the deposit stays as it is."""
    return ground if ground in _RATE else _KIND_GROUND.get(kind)


class Side(object):
    """One track with its wheels. The amounts depend on the distance rolled, never on time or the camera."""
    __slots__ = ('link', 'wheel', 'washed', 'wet')

    def __init__(self, values=(0.0, 0.0, 0.0, 0.0)):
        self.link, self.wheel, self.washed, self.wet = values
        # wheel: before rinsing. washed: the share of the wheel deposit that water took.

    def roll(self, metres, ground, water=0.0):
        """water: the share of the wheel height under water."""
        if metres <= 0.0:
            return
        if water > 0.0:
            # Every link passes through the water. A wheel is rinsed only as far in as the water reaches.
            keep = math.exp(-metres / _RINSE_METRES)
            reach = min(water * 2.0, 1.0)
            self.link *= keep
            self.washed = max(self.washed, reach + (self.washed - reach) * keep)
            self.wet = 1.0 + (self.wet - 1.0) * keep
            return
        self.wet *= math.exp(-metres / _DRY_METRES)
        if ground is None:
            return
        goal, scale = _RATE[ground]
        self.link = _approach(self.link, goal, scale, metres)
        self.wheel = _approach(self.wheel, goal, scale, metres)
        self.washed *= math.exp(-metres / scale)

    def wheels(self):
        return self.wheel * (1.0 - self.washed)

    def values(self):
        return (self.link, self.wheel, self.washed, self.wet)


def _approach(value, goal, scale, metres):
    return goal + (value - goal) * math.exp(-metres / (scale if goal >= value else _SHED_METRES))


class VehicleState(object):
    __slots__ = ('sides', 'soil', 'pose', 'pose_time', 'pending', 'history')

    def __init__(self, pending=0.0):
        self.sides = (Side(), Side())
        self.soil = None
        self.pose = None  # x, y, z, yaw at pose_time
        self.pose_time = 0.0
        self.pending = pending  # metres driven out of sight
        self.history = []  # (time, amounts, soil), so a replay can go back

    def rewind(self, now):
        """A replay went back: restore the amounts of that moment."""
        while self.history and self.history[-1][0] > now:
            self.history.pop()
        self.pose = None
        self.pending = 0.0
        if self.history:
            _, left, right, self.soil = self.history[-1]
            self.sides = (Side(left), Side(right))
        else:
            self.sides = (Side(), Side())
            self.soil = None

    def advance(self, now, pose, contact, grounds, kinds, water, snow):
        """Add the distance since the last pose. grounds, kinds and contact hold a left and a right value."""
        if now < self.pose_time:
            if self.pose_time - now < _CLOCK_JITTER:
                return  # the server clock was corrected, not a replay seek
            self.rewind(now)
        if max(grounds) < 0:  # the game has not looked at the ground yet, so nothing is added
            if self.pose is None:
                self.pose_time = now  # still loading: its position is the map's origin
            elif now - self.pose_time <= 2.0:
                self.pose, self.pose_time = pose, now
            return
        last, elapsed = self.pose, now - self.pose_time
        self.pose = pose
        self.pose_time = now
        moved = (0.0, 0.0)
        if last is not None:
            dx, dy, dz = pose[0] - last[0], pose[1] - last[1], pose[2] - last[2]
            distance = math.sqrt(dx * dx + dy * dy + dz * dz)
            if distance > _MAX_SPEED * max(elapsed, 0.0) + 1.0:
                pass  # teleport
            elif elapsed > 2.0:
                self.pending += distance  # was out of sight
            else:
                yaw = pose[3]
                forward = dx * math.sin(yaw) + dz * math.cos(yaw)
                if abs(forward) > 0.7 * distance:
                    forward = math.copysign(distance, forward)  # on a slope the height counts too
                turn = (yaw - last[3] + math.pi) % (2.0 * math.pi) - math.pi
                turn *= _TRACK_HALF_WIDTH
                moved = (abs(forward + turn), abs(forward - turn))
        unseen, self.pending = self.pending, 0.0
        soil = soil_metres = 0.0
        for index in (0, 1):
            metres = (moved[index] if contact[index] else 0.0) + unseen
            if metres < 0.002:
                continue
            ground = ground_class(grounds[index], kinds[index])
            self.sides[index].roll(metres, ground, water)
            if snow and ground is not None and water <= 0.0:
                soil += metres * (0.75 if kinds[index] in _SOIL_KINDS else _SNOW_SOIL[ground])
                soil_metres += metres
        if soil_metres:
            goal = soil / soil_metres
            self.soil = goal if self.soil is None else (
                goal + (self.soil - goal) * math.exp(-0.5 * soil_metres / _SOIL_BLEND_METRES))
        if not self.history or now - self.history[-1][0] >= _CHECKPOINT_SECONDS:
            left, right = self.sides
            self.history.append((now, left.values(), right.values(), self.soil))


class Publisher(object):
    """Named shared memory with a sequence number that is odd during a write."""

    def __init__(self, pid=None, name=None):
        self._pid = int(os.getpid() if pid is None else pid) & 0xFFFFFFFF
        self._name = shm_mapping_name(self._pid) if name is None else name
        self._map = None
        self._seq = 0
        self._active = False

    def open(self):
        if self._map is not None:
            return True
        try:
            self._map = mmap.mmap(-1, SHM_SIZE, str(self._name))
        except (EnvironmentError, ValueError):
            return False
        self._store(0, 0, b'')
        return True

    def _store(self, flags, count, body):
        view = self._map
        odd = (self._seq + 1) | 1
        view[SHM_SEQ_OFFSET:SHM_SEQ_OFFSET + 4] = _SEQ.pack(odd & 0xFFFFFFFF)
        head = _HEADER.pack(SHM_MAGIC, SHM_VERSION, self._pid, odd & 0xFFFFFFFF, _now_ms(), flags, count)
        view[16:16 + len(head) - 16 + len(body)] = head[16:] + body
        view[0:12] = head[0:12]
        self._seq = (odd + 1) & 0xFFFFFFFF
        view[SHM_SEQ_OFFSET:SHM_SEQ_OFFSET + 4] = _SEQ.pack(self._seq)
        self._active = bool(flags)

    def write(self, session, material, tint, camera, focal, vehicles):
        """vehicles: packed struct Vehicle."""
        if self._map is None:
            return
        vehicles = vehicles[:MAX_VEHICLES]
        parts = [_SCENE.pack(session & 0xFFFFFFFF, material, tint[0], tint[1], tint[2],
                             camera[0], camera[1], camera[2], focal, 0, 0, 0)]
        self._store(SHM_FLAG_ACTIVE, len(vehicles), b''.join(parts + vehicles))

    def idle(self):
        if self._map is not None and self._active:
            self._store(0, 0, b'')

    def close(self):
        if self._map is not None:
            try:
                self.idle()
                self._map.close()
            except Exception:
                pass
        self._map = None


def _read_map_dirt(geometry):
    """(dirt preset path, dirt colour) of the map's active environment, from the client's own files."""
    base = 'spaces/%s/environments/' % geometry
    active = ResMgr.openSection(base + 'environments.xml').readString('activeEnvironment')
    section = ResMgr.openSection(base + active.replace('.', '-') + '/environment.xml')
    color = section.readVector3('dirt/color')
    return section.readString('dirt/configFile'), (float(color[0]), float(color[1]), float(color[2]))


class Tracker(object):
    """One battle."""

    def __init__(self, session, geometry):
        self.session = session
        self.states = {}
        self.sent = {}  # vehicle id: wall time, x, y, z
        self.ticks = 0
        self.failed = False
        try:
            preset, color = _read_map_dirt(geometry)
        except Exception:
            preset, color = '', _REFERENCE[DRY]
            LOG_WARNING('[WOT-GIM] Track mud: no ground colour for %s, using dry soil' % (geometry,))
        self.material, self.tint = map_material(preset, color)

    def tick(self, player, publisher):
        now = BigWorld.serverTime()
        wall = time.time()
        own = _own_vehicle_id(player)
        rows = []
        self.ticks += 1
        sent = {}
        for vehicle in list(player.vehicles):
            try:
                row = self._vehicle(vehicle, now, wall, own, sent, player)
            except Exception as exc:  # usually it is leaving the world
                if not self.failed:
                    self.failed = True
                    LOG_WARNING('[WOT-GIM] Track mud: skipped a vehicle: %r' % (exc,))
                continue
            if row is not None:
                rows.append(row)
        self.sent = sent
        camera = BigWorld.camera().position
        camera = (camera.x, camera.y, camera.z)
        if len(rows) > MAX_VEHICLES:
            rows.sort(key=lambda row: (not row[0], sum((a - b) ** 2 for a, b in zip(row[1], camera))))
        focal = 1.0 / math.tan(max(0.02, BigWorld.projection().fov) * 0.5)
        publisher.write(self.session, self.material, self.tint, camera, focal, [row[2] for row in rows])
        if self.ticks == _REPORT_TICK:
            LOG_WARNING('[WOT-GIM] Track mud: battle data running, %s, %d tanks' % (_NAMES[self.material], len(rows)))

    def _vehicle(self, vehicle, now, wall, own, sent, player):
        """(is it the player's, position, packed struct Vehicle)."""
        appearance = vehicle.appearance
        model = appearance.compoundModel if appearance is not None else None
        if model is None:
            return None
        vid = vehicle.id
        matrix = Math.Matrix(model.matrix)
        position = matrix.translation
        x, y, z = position.x, position.y, position.z
        state = self.states.get(vid)
        if state is None:
            state = self.states[vid] = VehicleState(_unseen_metres(player.arena, now))
        if state.pose is None or (self.ticks + vid) % _STATE_TICKS == 0 or now < state.pose_time:
            contact = (not appearance.isLeftSideFlying, not appearance.isRightSideFlying)
            state.advance(now, (x, y, z, matrix.yaw), contact, appearance.terrainGroundType[:2],
                          appearance.terrainMatKind[:2], _water_share(appearance, y), self.material == SNOW)
        velocity = (0.0, 0.0, 0.0)
        last = self.sent.get(vid)
        if last is not None and wall > last[0]:
            step = 1.0 / (wall - last[0])
            velocity = ((x - last[1]) * step, (y - last[2]) * step, (z - last[3]) * step)
            if sum(v * v for v in velocity) > _MAX_SPEED * _MAX_SPEED:
                velocity = (0.0, 0.0, 0.0)
        sent[vid] = (wall, x, y, z)
        left, right = state.sides
        return vid == own, (x, y, z), _VEHICLE.pack(
            vid & 0xFFFFFFFF, 1 if vid == own else 0, x, y, z, velocity[0], velocity[1], velocity[2],
            left.link, right.link, left.wheels(), right.wheels(), left.wet, right.wet, state.soil or 0.0, 0)


def _own_vehicle_id(player):
    try:
        attached = player.getVehicleAttached()
        if attached is not None:
            return attached.id
    except Exception:
        pass
    return getattr(player, 'playerVehicleID', 0)


def _unseen_metres(arena, now):
    """A vehicle first seen late in the battle has driven there: assume a modest distance. None before the start."""
    try:
        if arena.period != 3:  # ARENA_PERIOD.BATTLE
            return 0.0
        elapsed = now - (arena.periodEndTime - arena.periodLength)
        return min(max(elapsed - 5.0, 0.0) * _UNSEEN_SPEED, _UNSEEN_METRES)
    except Exception:
        return 0.0


def _water_share(appearance, ground_y):
    """The share of the wheel height under water, 0 on land."""
    if not appearance.isInWater:
        return 0.0
    depth = float(getattr(appearance.waterSensor, 'waterHeightWorld', ground_y)) - ground_y
    if not 0.0 < depth < 20.0:  # no usable level: fall back to the sensor's own share
        depth = float(appearance.waterHeight)
    return min(max(depth / _WHEEL_HEIGHT, 0.0), 1.0)


_publisher = None
_tracker = None
_cb_id = None
_running = False
_failed = False


def _battle(player):
    """(session, map folder) while the player is in a battle, else None."""
    arena = getattr(player, 'arena', None)
    geometry = getattr(getattr(arena, 'arenaType', None), 'geometryName', None)
    if not geometry or getattr(player, 'vehicles', None) is None:
        return None
    key = '%s/%s' % (getattr(player, 'arenaUniqueID', 0), geometry)
    return (zlib.crc32(key.encode('utf-8')) & 0xFFFFFFFF) or 1, geometry


def _tick():
    global _cb_id, _tracker, _failed
    _cb_id = None
    if not _running or _publisher is None:
        return
    delay = _IDLE_INTERVAL
    try:
        player = BigWorld.player()
        battle = _battle(player) if player is not None else None
        if battle is None:
            _tracker = None
            _publisher.idle()
        else:
            if _tracker is None or _tracker.session != battle[0]:
                _tracker = Tracker(battle[0], battle[1])
            _tracker.tick(player, _publisher)
            delay = _ACTIVE_INTERVAL
    except Exception as exc:
        if not _failed:
            _failed = True
            LOG_WARNING('[WOT-GIM] Track mud update failed: %r' % (exc,))
        _publisher.idle()
    try:
        _cb_id = BigWorld.callback(delay, _tick)
    except Exception:
        _cb_id = None


def _switched_on(ini_path=PROXY_INI):
    """The proxy reads this setting once, at launch. No file or no line: off."""
    try:
        with open(ini_path, 'rb') as ini:
            value = re.search(br'(?im)^[ \t]*TrackMud[ \t]*=[ \t]*(\d+)', ini.read())
        return value is not None and int(value.group(1)) != 0
    except (EnvironmentError, ValueError):
        return False


def init():
    global _publisher, _cb_id, _running
    if _running or not _switched_on():
        return
    try:
        publisher = Publisher()
        if not publisher.open():
            LOG_WARNING('[WOT-GIM] Track mud shared memory failed to open')
            return
        _publisher = publisher
        _running = True
        if BigWorld is not None:
            _cb_id = BigWorld.callback(_IDLE_INTERVAL, _tick)
        LOG_WARNING('[WOT-GIM] Track mud: on')
    except Exception as exc:
        LOG_WARNING('[WOT-GIM] Track mud failed to start: %s' % (exc,))


def fini():
    global _publisher, _tracker, _cb_id, _running
    _running = False
    _tracker = None
    if _cb_id is not None and BigWorld is not None:
        try:
            BigWorld.cancelCallback(_cb_id)
        except Exception:
            pass
    _cb_id = None
    if _publisher is not None:
        _publisher.close()
        _publisher = None
