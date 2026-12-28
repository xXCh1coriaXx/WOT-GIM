# -*- coding: utf-8 -*-
"""The free camera and one tank: look at it, circle it, or ride on it."""

import math

import BigWorld
import Math
import SoundGroups
from AvatarInputHandler import AimingSystems

from . import motion
from .options import settings

PARTS = ('Hull', 'Turret', 'Gun')
ABOUT = {'': 'Fly where you want.', 'Look': 'You fly, and the tank stays in the middle (T).',
         'Orbit': 'The camera goes around the tank.', 'Ride': 'The camera rides on a part of the tank.',
         'Cupola': 'You look out of the hatch.'}
NEAR, FAR = 2.0, 150.0
HEARD_STAY = 0.7                   # metres a tank is heard further than it starts
# What 100% in the Audio tab means. 1 is the game's own volume, and twice as much is 6 dB more.
TRACKS, ENGINE, TURRET = 4.0, 1.5, 16.0
LOUDEST = 16.0                     # the game allows no more for one sound
IDLE, CRAWL = 4.0, 2.0             # how much louder the engine gets at a standstill, and the tracks at walking pace
FADE = 1.2                         # metres in which the sounds come in, on the way to the tank
CHASSIS_SOUND, ENGINE_SOUND = 0, 1  # the game's TankSoundObjectsIndexes
CUPOLA_PACE = 0.3                  # share of the flying speed, for small corrections at the hatch
# Other tanks nearby keep their outside sounds, lifted by how near they are. Volumes at the armour for 100%.
NEARBY_TRACKS, NEARBY_ENGINE, NEARBY_TURRET = 3.0, 2.0, 6.0
NEARBY_HALF = 12.0                 # metres at which a nearby tank gets half its lift
NEARBY_COUNT = 8                   # the nearest ones; more would only blur together
NEARBY_TURRETS, TURRET_REACH = 3, 25.0  # turrets heard turning, and from how far
NEARBY_STAY = 3.0                  # metres a turret is heard further than it starts
_PART_INDEX = {'Chassis': 0, 'Hull': 1, 'Turret': 2, 'Gun': 3}
_FALLBACK_BOUNDS = {
    'Hull': ((-1.6, 0.0, -3.2), (1.6, 1.5, 3.2)),
    'Turret': ((-1.3, 0.0, -1.8), (1.3, 1.3, 1.4)),
}
_cupola_cache = {}
_bounds_cache = {}
_mass_cache = {}


def clear_cache():
    _cupola_cache.clear()
    _bounds_cache.clear()
    _mass_cache.clear()


def _vec_tuple(v):
    if hasattr(v, 'x'):
        return float(v.x), float(v.y), float(v.z)
    return float(v[0]), float(v[1]), float(v[2])


def _part_bounds(found, part):
    """Return ((min_x, min_y, min_z), (max_x, max_y, max_z)) in local part coordinates."""
    key = (found.id, part)
    if key in _bounds_cache:
        return _bounds_cache[key]
    idx = _PART_INDEX.get(part, 1)
    app = getattr(found, 'appearance', None)
    if app is not None:
        cm = getattr(app, 'compoundModel', None)
        if cm is not None and hasattr(cm, 'getBoundsForPart'):
            try:
                b = cm.getBoundsForPart(idx)
                if b is not None and len(b) >= 2:
                    _bounds_cache[key] = _vec_tuple(b[0]), _vec_tuple(b[1])
                    return _bounds_cache[key]
            except Exception:
                pass
        cols = getattr(app, 'collisions', None)
        if cols is not None and hasattr(cols, 'getBoundingBox'):
            try:
                b = cols.getBoundingBox(idx)
                if b is not None and len(b) >= 2:
                    _bounds_cache[key] = _vec_tuple(b[0]), _vec_tuple(b[1])
                    return _bounds_cache[key]
            except Exception:
                pass
    return _FALLBACK_BOUNDS.get(part)


def _part_world_corners(found, part):
    bounds = _part_bounds(found, part)
    if not bounds or any(not (-1e4 < lo < hi < 1e4) for lo, hi in zip(bounds[0], bounds[1])):
        return []
    bmin, bmax = bounds
    mat = part_matrix(found, part)
    corners = []
    for x in (bmin[0], bmax[0]):
        for y in (bmin[1], bmax[1]):
            for z in (bmin[2], bmax[2]):
                p = mat.applyPoint(Math.Vector3(x, y, z))
                corners.append((float(p.x), float(p.y), float(p.z)))
    return corners


def _surveying_matkinds(found, part):
    kinds = set()
    td = getattr(found, 'typeDescriptor', None)
    if td is None:
        return kinds
    sources = [td]
    for name in {'Turret': ('turret',), 'Gun': ('turret', 'gun')}.get(part, ('hull',)):
        part_obj = getattr(td, name, None)
        if part_obj is not None:
            sources.append(part_obj)
    for src in sources:
        mats = getattr(src, 'materials', None)
        if not mats:
            continue
        items = mats.items() if hasattr(mats, 'items') else enumerate(mats)
        for mk, mat in items:
            extra = getattr(mat, 'extra', None)
            ename = str(getattr(extra, 'name', '') or '')
            mname = str(getattr(mat, 'name', '') or '')
            if ename == 'surveyingDevice' or 'surveying' in mname.lower():
                kinds.add(mk)
    return kinds


def oscillating(found):
    """An oscillating turret: its upper half, hatch included, tilts with the gun and is the game's Gun part."""
    turret = getattr(getattr(found, 'typeDescriptor', None), 'turret', None)
    return 'oscillating' in (getattr(turret, 'tags', None) or ())


def _without_barrel(found, bounds):
    """The bounds of an oscillating Gun part, cut off where the turret under it ends."""
    bmin, bmax = bounds
    pivot = getattr(found.typeDescriptor.turret, 'gunPosition', None)
    turret = _part_bounds(found, 'Turret')
    front = turret[1][2] - _vec_tuple(pivot)[2] if pivot is not None and turret else -bmin[2]
    return bmin, (bmax[0], bmax[1], min(bmax[2], max(front, bmin[2] + 1.0)))


def detect_cupola(found):
    """Detect commander cupola local offset on Turret (Gun if it oscillates, Hull if turretless).
    Returns (part, (x, y, z))."""
    td = getattr(found, 'typeDescriptor', None)
    turret = getattr(td, 'turret', None) if td is not None else None
    turret_name = str(getattr(turret, 'name', '') or '')
    key = (getattr(found, 'id', 0), turret_name)
    cached = _cupola_cache.get(key)
    if cached is not None:
        return cached

    tags = getattr(turret, 'tags', ()) if turret is not None else ()
    part = 'Hull' if ('turretless' in tags or turret is None) else 'Gun' if oscillating(found) else 'Turret'
    bounds = _part_bounds(found, part)
    if part != 'Hull' and (not bounds or bounds[1][0] - bounds[0][0] < 0.1 or bounds[1][2] - bounds[0][2] < 0.1):
        part = 'Hull'
        bounds = _part_bounds(found, part)
    bmin, bmax = _without_barrel(found, bounds) if part == 'Gun' else bounds

    idx = _PART_INDEX.get(part, 2)
    cols = getattr(getattr(found, 'appearance', None), 'collisions', None)
    survey_mks = _surveying_matkinds(found, part)

    survey_hits = []
    roof_hits = []
    if cols is not None and hasattr(cols, 'collideLocal'):
        dx = max(0.2, (bmax[0] - bmin[0]) * 0.86)
        dz = max(0.2, (bmax[2] - bmin[2]) * 0.86)
        x0 = (bmin[0] + bmax[0]) * 0.5 - dx * 0.5
        z0 = (bmin[2] + bmax[2]) * 0.5 - dz * 0.5
        y_top = bmax[1] + 0.5
        y_bot = bmin[1] - 0.1
        mid_y = (bmin[1] + bmax[1]) * 0.5
        z_mantlet = bmax[2] * 0.72
        def scan(grid, x0, z0, dx, dz):
            for ix in range(grid):
                px = x0 + dx * ix / float(grid - 1)
                for iz in range(grid):
                    pz = z0 + dz * iz / float(grid - 1)
                    try:
                        hit = cols.collideLocal(idx, Math.Vector3(px, y_top, pz), Math.Vector3(px, y_bot, pz))
                    except Exception:
                        hit = None
                    if hit is None or len(hit) < 1:
                        continue
                    dist = float(hit[0])
                    hy = y_top - dist
                    if hy < mid_y:
                        continue
                    mk = hit[2] if len(hit) > 2 else None
                    if mk is not None and mk in survey_mks:
                        survey_hits.append((px, hy, pz))
                    elif pz <= z_mantlet:
                        roof_hits.append((px, hy, pz))

        scan(5, x0, z0, dx, dz)
        # Prefer interior roof samples over isolated antenna hits on the rim.
        candidates = survey_hits or [h for h in roof_hits if x0 < h[0] < x0 + dx and z0 < h[2] < z0 + dz] or roof_hits
        if candidates:
            x, _, z = max(candidates, key=lambda point: point[1])
            scan(3, x - dx / 8, z - dz / 8, dx / 4, dz / 4)

    if survey_hits:
        cx = sum(h[0] for h in survey_hits) / float(len(survey_hits))
        cy = max(h[1] for h in survey_hits) + 0.14
        cz = sum(h[2] for h in survey_hits) / float(len(survey_hits))
        result = (part, (cx, cy, cz))
    elif roof_hits:
        roof_hits.sort(key=lambda h: h[1], reverse=True)
        # Reject single-ray antenna spikes by requiring >=2 hits within 0.15m when available
        cluster = []
        for candidate in roof_hits:
            near = [h for h in roof_hits
                    if abs(h[1] - candidate[1]) <= 0.15 and math.hypot(h[0] - candidate[0], h[2] - candidate[2]) <= 0.5]
            if len(near) >= 2:
                cluster = near
                break
        if not cluster:
            cluster = [roof_hits[0]]
        cx = sum(h[0] for h in cluster) / float(len(cluster))
        cy = max(h[1] for h in cluster) + 0.14
        cz = sum(h[2] for h in cluster) / float(len(cluster))
        result = (part, (cx, cy, cz))
    else:
        result = (part, (0.0, bmax[1] + 0.15, (bmin[2] + bmax[2]) * 0.5 - 0.15))

    if cols is not None and hasattr(cols, 'collideLocal'):
        _cupola_cache[key] = result
    return result


def vehicle(number):
    """The tank, or None while the replay doesn't show it."""
    found = BigWorld.entity(number) if number else None
    if found is None or not getattr(found, 'isStarted', False) or getattr(found, 'appearance', None) is None:
        return None
    return found


def destroyed(found):
    alive = getattr(found, 'isAlive', None)
    if alive is not None:
        return not bool(alive() if callable(alive) else alive)
    health = getattr(found, 'health', None)
    return health is not None and health <= 0


def part_matrix(found, part='Hull'):
    """Where this part of the tank is right now."""
    place = found.matrix
    if part != 'Hull':
        place = AimingSystems.getTurretMatrixProvider(found.typeDescriptor, place, found.appearance.turretMatrix)
        if part == 'Gun':
            place = AimingSystems.getGunMatrixProvider(found.typeDescriptor, place, found.appearance.gunMatrix)
    return Math.Matrix(place)


def _distance_to_part(camera_position, found, part):
    bounds = _part_bounds(found, part)
    inverse = part_matrix(found, part)
    inverse.invert()
    local = _vec_tuple(inverse.applyPoint(camera_position))
    return math.sqrt(sum(max(low - point, point - high, 0.0) ** 2
                         for point, low, high in zip(local, bounds[0], bounds[1])))


def own_tank():
    """The number of the tank that recorded the replay."""
    return getattr(BigWorld.player(), 'playerVehicleID', 0)


def rolloff(distance, reach):
    """Share of a nearby tank's lift: 1 at its armour, half at NEARBY_HALF metres, and none from `reach` on.
    The last fifth of the way fades out, so a tank leaves the mix without a step."""
    if distance >= reach:
        return 0.0
    near = 1.0 / (1.0 + (max(0.0, distance) / NEARBY_HALF) ** 1.35)
    return near * min(1.0, (reach - distance) / (0.2 * reach))


RUMBLE_REACH, RUMBLE_HEIGHT = 25.0, 3.0  # metres from a driving tank, and above its tracks, that the ground shakes
RUMBLE_SPEED, RUMBLE_TONNES = 10.0, 60.0  # a tank this fast and this heavy shakes it fully at its side


def _nearby_position(found, here, cutoff_sq):
    pos = getattr(found, 'position', None)
    place = _vec_tuple(pos if pos is not None else part_matrix(found).translation)
    dx, dy, dz = here[0] - place[0], here[1] - place[1], here[2] - place[2]
    if dx * dx + dy * dy + dz * dz <= cutoff_sq:
        return place


def ground_rumble(camera_position):
    """0 to 1: how much heavy tanks driving close to a camera low on the ground shake it."""
    here = _vec_tuple(camera_position)
    total = 0.0
    for number in getattr(getattr(BigWorld.player(), 'arena', None), 'vehicles', None) or ():
        found = vehicle(number)
        if found is None or destroyed(found):
            continue
        place = _nearby_position(found, here, RUMBLE_REACH ** 2)
        if place is None:
            continue
        distance = motion.length(here, place)
        if distance >= RUMBLE_REACH or here[1] - place[1] > RUMBLE_HEIGHT:
            continue
        try:
            speed = abs(float(found.getSpeed()))
        except (AttributeError, TypeError, IndexError, ValueError):
            continue
        if number not in _mass_cache:
            physics = getattr(getattr(found, 'typeDescriptor', None), 'physics', None)
            weight = physics.get('weight') if isinstance(physics, dict) else getattr(physics, 'weight', None)
            _mass_cache[number] = float(weight or RUMBLE_TONNES * 700.0) / 1000.0
        tonnes = _mass_cache[number]
        total += min(1.0, speed / RUMBLE_SPEED) * min(1.5, math.sqrt(tonnes / RUMBLE_TONNES)) * (1.0 - distance / RUMBLE_REACH) ** 2
    return min(1.0, total)


def _set_volume(sound, volume, mix):
    target = min(LOUDEST, max(0.0, volume))
    if mix < 1.0:
        current = sound.volume
        if abs(target - current) > 0.001:
            target = current + (target - current) * mix
    sound.volume = target


class TurretSound(object):
    """The turning turret of one tank, much louder. The game plays this sound only for the player's own tank, and
    keeps it out of reach, so this is another one with the same event. Two of them, as one can only be so loud."""

    def __init__(self):
        self.sounds, self.volume = [], 0.0

    def start(self, found, name='wotgim_turret', copies=2):
        self.stop()
        turret = found.typeDescriptor.turret
        event = getattr(turret, 'turretRotatorSoundManual', None)
        if not event:
            return
        self.yaw, self.speed = None, 0.0
        self.fastest = max(0.05, float(getattr(turret, 'rotationSpeed', 0.0) or 0.5))  # radians per second
        for copy in range(copies):
            sound = SoundGroups.g_instance.WWgetSoundObject('%s_%d_%d' % (name, found.id, copy), found.matrix)
            if sound is None:
                continue
            self.sounds.append(sound)
            sound.volume = 0.0
            sound.setRTPC('RTPC_ext_turret_weight', float(getattr(turret, 'weight', 0.0) or 0.0) / 1000.0)
            sound.setRTPC('RTPC_ext_turret_damaged', 0.0)
            sound.setRTPC('RTPC_ext_turret_speed', 0.0)  # silent until it turns
            sound.play(event)

    def follow(self, found, seconds, volume):
        """`seconds` of the replay since the last call: 0 while it is paused. `volume` while it turns at full speed."""
        if not self.sounds:
            return
        yaw = float(part_matrix(found, 'Turret').yaw) - float(part_matrix(found).yaw)
        turned = 0.0 if self.yaw is None else abs(motion.wrap(yaw - self.yaw))
        self.yaw = yaw
        wanted = min(1.0, turned / seconds / self.fastest) if seconds > 0.0 else 0.0
        self.speed += (wanted - self.speed) * 0.6  # no hard steps between two calls
        # The game makes a slow turret almost silent: 18 dB less at a tenth of its speed. A real drive is loud at once.
        heard = self.speed ** 0.4 if self.speed > 0.02 else 0.0
        self.volume = volume
        for sound in self.sounds:
            sound.setRTPC('RTPC_ext_turret_speed', heard)

    def ramp(self, mix):
        for copy, sound in enumerate(self.sounds):
            _set_volume(sound, self.volume - copy * LOUDEST, mix)

    def stop(self):
        sounds, self.sounds = self.sounds, []
        for sound in sounds:
            sound.stopAll()


class _Nearby(object):
    """One tank of the nearby mix: its sounds, its smoothed lift, and its turret if it is near enough."""

    def __init__(self, audition):
        self.audition, self.share, self.turret = audition, 0.0, None


class TankAudio(object):
    """Near a tank, its sounds play as they are heard from the inside, as loud as the Audio tab says.

    The game's own mix is for a battle: an idling engine almost disappears. Here the quiet moments are lifted.
    The other tanks around keep their outside sounds, lifted by how near they are, so a fight sounds full."""

    def __init__(self):
        self.audition, self.number = None, 0
        self.turret = TurretSound()
        self.nearby = {}  # tank number: _Nearby

    @property
    def active(self):
        return self.audition is not None or bool(self.nearby)

    def heard_nearby(self):
        """How many other tanks are lifted now."""
        return sum(1 for entry in self.nearby.values() if entry.share > 0.01)

    def clear(self, camera_mode='video', vehicle_id=0):
        """Give every sound back to the game, as it was."""
        self._clear_primary(camera_mode, vehicle_id)
        for number in list(self.nearby):
            self._drop(number)

    def _clear_primary(self, camera_mode='video', vehicle_id=0):
        self.turret.stop()
        audition, self.audition, self.number = self.audition, None, 0
        if audition:  # false once the game has taken the tank away
            audition.onCameraChanged(camera_mode, vehicle_id)
            self._volume(audition, 1.0, 1.0)

    def _drop(self, number):
        entry = self.nearby.pop(number)
        if entry.turret is not None:
            entry.turret.stop()
        if entry.audition:
            self._volume(entry.audition, 1.0, 1.0)

    def follow(self, camera_position, seconds, cupola):
        """Listen from the inside to the tank that recorded the replay, or to the nearest one if the player wants
        the others too, and lift the others nearby. `seconds` of the replay since the last call."""
        here = _vec_tuple(camera_position)
        allowed = (cupola,) if cupola else None if settings['others'] else (own_tank(),)
        reach = settings['nearby_range']
        cutoff_sq = (max(settings['heard'], reach) + 17.0) ** 2
        best, around = None, []
        for number in getattr(getattr(BigWorld.player(), 'arena', None), 'vehicles', None) or ():
            found = vehicle(number)
            audition = None if found is None or destroyed(found) else getattr(found.appearance, 'engineAudition', None)
            if not audition:
                continue
            if number == cupola:
                best = (0.0, audition, found, 0.0)
                continue
            if _nearby_position(found, here, cutoff_sq) is None:
                continue  # its hull cannot be close enough
            away = distance = min(_distance_to_part(camera_position, found, part) for part in ('Hull', 'Turret'))
            around.append((away, number, found, audition))
            if cupola or (allowed is not None and number not in allowed):
                continue
            if audition is self.audition:
                distance -= HEARD_STAY  # so the sound does not switch to and fro at the edge, or between two tanks
            if distance <= settings['heard'] and (best is None or distance < best[0]):
                best = distance, audition, found, away
        self._follow_primary(best, seconds, cupola)
        self._follow_nearby([item for item in around if item[3] is not self.audition], seconds, reach)

    def _follow_primary(self, best, seconds, cupola):
        if best is None:
            self._clear_primary()
            return
        _, audition, found, away = best
        if audition is not self.audition:
            self._clear_primary()
            if found.id in self.nearby:
                self._drop(found.id)  # now heard from the inside
            self.audition, self.number = audition, found.id
            self.near, self.rest, self.place = 0.0, 1.0, None
            # For the game the camera now sits in this tank, so it plays the full sounds instead of the simple far ones.
            audition.onCameraChanged('sniper', found.id)
            self.turret.start(found)
        self._listen(found, seconds, 1.0 if cupola else min(1.0, max(0.0, (settings['heard'] + HEARD_STAY - away) / FADE)))
        tracks = TRACKS * settings['tracks'] * (1.0 + (CRAWL - 1.0) * self.rest)
        engine = ENGINE * settings['engine']
        if cupola:
            driving, idle = 3.2, 1.3 * settings['idle']
            engine *= driving + (idle - driving) * self.rest
        else:
            engine += (engine * IDLE * settings['idle'] - engine) * self.rest
        self.target = (1.0 + (tracks - 1.0) * self.near, 1.0 + (engine - 1.0) * self.near)
        self.turret.follow(found, seconds, TURRET * settings['turret'] * self.near)

    def _follow_nearby(self, around, seconds, reach):
        """Lift the nearest other tanks: tracks and engine by distance, and the turrets of the closest ones."""
        around.sort(key=lambda item: item[0])
        chosen = [item for item in around if item[0] < reach][:NEARBY_COUNT]
        kept = set(item[1] for item in chosen)
        for number in [number for number in self.nearby if number not in kept]:
            self._drop(number)
        lift = settings['nearby']
        turrets = 0
        for distance, number, found, audition in chosen:
            entry = self.nearby.get(number)
            if entry is None or entry.audition is not audition:
                if entry is not None:
                    self._drop(number)
                entry = self.nearby[number] = _Nearby(audition)
            share = rolloff(distance, reach)
            entry.share = share if abs(share - entry.share) < 0.02 else (share + entry.share) * 0.5
            entry.target = (1.0 + (NEARBY_TRACKS * lift - 1.0) * entry.share,
                            1.0 + (NEARBY_ENGINE * lift - 1.0) * entry.share)
            keep = TURRET_REACH + (NEARBY_STAY if entry.turret is not None else 0.0)
            if turrets < NEARBY_TURRETS and distance <= keep:
                turrets += 1
                if entry.turret is None:
                    entry.turret = TurretSound()  # kept even if it fails, so a failure is not tried again every time
                    entry.turret.start(found, 'wotgim_near_turret', 1)
                entry.turret.follow(found, seconds, NEARBY_TURRET * lift * entry.share)
            elif entry.turret is not None:
                entry.turret.stop()
                entry.turret = None

    def _listen(self, found, seconds, near):
        """Follow how near the camera is, and how much the tank stands still: 1 at rest, 0 when it drives or turns."""
        self.near = near if abs(near - self.near) < 0.02 else (near + self.near) * 0.5
        matrix = part_matrix(found)
        before, self.place = self.place, (_vec_tuple(matrix.translation), float(matrix.yaw))
        if before is None or seconds <= 0.0:
            return
        speed = motion.length(before[0], self.place[0]) / seconds
        turning = abs(motion.wrap(self.place[1] - before[1])) / seconds
        rest = 1.0 - min(1.0, max(speed / 4.0, turning / 0.35))  # 4 m/s is 14 km/h
        self.rest += (rest - self.rest) * (0.5 if rest < self.rest else 0.15)  # gone at once when it drives off, back slowly

    def ramp(self, dt):
        mix = 1.0 - math.exp(-dt / 0.06)
        if self.audition:
            self._volume(self.audition, self.target[0], self.target[1], mix)
            self.turret.ramp(mix)
        for entry in self.nearby.values():
            if entry.audition:
                self._volume(entry.audition, entry.target[0], entry.target[1], mix)
                if entry.turret is not None:
                    entry.turret.ramp(mix)

    @staticmethod
    def _volume(audition, tracks, engine, mix=1.0):
        for part, volume in ((CHASSIS_SOUND, tracks), (ENGINE_SOUND, engine)):
            sound = audition.getSoundObject(part)
            if sound is not None:
                _set_volume(sound, volume, mix)


class Frame(object):
    """A tank's place and heading, for paths that move with it. Slopes are left out, or the picture would rock."""

    def __init__(self, found):
        matrix = part_matrix(found)
        self.place, self.yaw = matrix.translation, float(matrix.yaw)

    def inside(self, pos, ypr):
        turned = motion.turn(pos[0] - self.place.x, pos[2] - self.place.z, -self.yaw)
        return [turned[0], pos[1] - self.place.y, turned[1]], [motion.wrap(ypr[0] - self.yaw), ypr[1], ypr[2]]

    def outside(self, pos, ypr):
        turned = motion.turn(pos[0], pos[2], self.yaw)
        return [turned[0] + self.place.x, pos[1] + self.place.y, turned[1] + self.place.z], [ypr[0] + self.yaw, ypr[1], ypr[2]]


class Tank(object):
    KEPT = {'cupola_height': (-2.0, 0.8), 'soft': (0.0, 1.0), 'height': (0.0, 4.0), 'spin': (-1.05, 1.05)}

    def options(self):
        """What Save settings keeps. Where the camera is belongs to one tank and one battle, so it stays out."""
        return dict(((name, getattr(self, name)) for name in self.KEPT), part=self.part, level=self.level, with_tank=self.with_tank)

    def use(self, saved):
        """Take over saved options, leaving out what makes no sense."""
        for name, (least, most) in self.KEPT.items():
            try:
                value = float(saved[name])
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if least <= value <= most:
                setattr(self, name, value)
        if saved.get('part') in PARTS:
            self.part = saved['part']
        for name in ('level', 'with_tank'):
            if isinstance(saved.get(name), bool):
                setattr(self, name, saved[name])

    def __init__(self):
        self.number, self.mode = 0, ''
        self.reset()

    def reset(self):
        """Reset controls and framing for the selected tank and mode."""
        self.part, self.level = 'Hull', True
        self.cupola_part, self.cupola_height = 'Turret', 0.0
        self.soft, self.height = 0.2, 1.5
        self.distance, self.angle, self.lift, self.spin, self.with_tank = 15.0, 0.0, 0.2, 0.0, False
        self.start()
        self.reset_distance = True

    # --- choosing ---

    def shown(self):
        """Every tank the replay shows now: our own team first, then by name."""
        player = BigWorld.player()
        crews = player.arena.vehicles
        mine = crews.get(player.playerVehicleID, {}).get('team')
        return sorted((number for number in crews if vehicle(number) is not None),
                      key=lambda number: (crews[number].get('team') != mine, self.name(number), number))

    def name(self, number=None):
        arena = getattr(BigWorld.player(), 'arena', None)
        number = number or self.number or own_tank()
        crew = getattr(arena, 'vehicles', {}).get(number)
        if crew is None:
            return 'Tank %d' % number
        kind = crew.get('vehicleType')
        return '%s  %s' % (kind.type.shortUserString if kind is not None else '?', crew.get('name', ''))

    def choose(self, number):
        self.number = number
        self.start()

    def step(self, way):
        shown = self.shown()
        if shown:
            here = shown.index(self.number) if self.number in shown else (-1 if way > 0 else 0)
            self.choose(shown[(here + way) % len(shown)])

    def lock(self, start, ahead):
        """Lock on to the tank nearest to the middle of the screen, or let go again."""
        if self.mode:
            self.mode = ''
            return
        if not settings['others']:
            if vehicle(own_tank()) is None:
                raise LookupError('the tank that recorded the replay is not here')
            self.number, self.mode = own_tank(), 'Look'
            self.start()
            return
        best = None
        for number in self.shown():
            place = part_matrix(vehicle(number)).translation
            way = (place.x - start.x, place.y + self.height - start.y, place.z - start.z)
            far = motion.length((0.0, 0.0, 0.0), way) or 1.0
            straight = sum(a * b for a, b in zip(way, ahead)) / far
            if straight > 0.94 and (best is None or straight > best[0]):  # within 20 degrees
                best = straight, number
        if best is None:
            raise LookupError('no tank near the middle of the screen')
        self.number, self.mode = best[1], 'Look'
        self.start()

    def focus_bounds(self):
        """(view-space Z metres, half_depth metres) of the chosen or player's tank, or None if behind/hidden."""
        found = vehicle(self.number or own_tank())
        if found is None:
            return None
        camera = BigWorld.camera()
        if camera is None:
            return None
        inv = Math.Matrix(camera.invViewMatrix)
        eye = _vec_tuple(inv.translation)
        app = getattr(found, 'appearance', None)
        has_bounds = (
            hasattr(inv, 'applyVector')
            and app is not None
            and (hasattr(app, 'compoundModel') or hasattr(app, 'collisions'))
        )
        if not has_bounds:
            place = part_matrix(found).translation
            return motion.length(eye, (place.x, place.y + self.height, place.z)), 2.5
        fwd = inv.applyVector(Math.Vector3(0.0, 0.0, 1.0))
        fx, fy, fz = _vec_tuple(fwd)
        flen = math.sqrt(fx * fx + fy * fy + fz * fz) or 1.0
        fwd = (fx / flen, fy / flen, fz / flen)
        corners = _part_world_corners(found, 'Hull') + _part_world_corners(found, 'Turret')
        try:
            corners += _part_world_corners(found, 'Gun')
        except (AttributeError, TypeError, ValueError, RuntimeError):
            pass  # missing gun matrix on some vehicles
        if not corners:
            return None
        zs = []
        for cx, cy, cz in corners:
            z = (cx - eye[0]) * fwd[0] + (cy - eye[1]) * fwd[1] + (cz - eye[2]) * fwd[2]
            zs.append(z)
        max_z = max(zs)
        if max_z <= 0.5:
            return None
        min_z = max(0.3, min(zs))
        return 0.5 * (min_z + max_z), max(1.0, 0.5 * (max_z - min_z))

    def far(self):
        """Metres from the camera, in any view. Without a choice it is the player's own tank."""
        bounds = self.focus_bounds()
        return None if bounds is None else bounds[0]

    def set_mode(self, mode):
        self.mode = '' if self.mode == mode else mode
        if self.mode and not (self.number and settings['others']):
            self.number = own_tank()
        self.start()

    def start(self):
        self.aim = self.last = self.last_yaw = None
        self.anchor = self.head = None
        self.cupola_offset = (0.0, 0.0, 0.0)
        self.cupola_pitch = self.cupola_roll = 0.0
        self.place_return = (0.0, 0.0, 0.0)
        self.rejoin = self.seeking = False
        self.reset_distance = False
        self.cupola_part = 'Turret'

    def suspend(self, seeking=False):
        """Retain the shot while the replay unloads the current vehicle and camera."""
        self.last = None
        self.rejoin = True
        self.seeking = self.seeking or seeking
        if seeking:
            self.place_return = (0.0, 0.0, 0.0)

    def status(self):
        if self.mode:
            found = vehicle(self.number)
            if found is None:
                return 'Waiting for the tank.'
            if destroyed(found):
                return 'Tank destroyed. Framing kept.'
        return ABOUT[self.mode]

    def reaction_pose(self, number=None):
        """A hull sample in world space, separate from the user's camera movement."""
        number = number or (self.number if self.mode else 0)
        found = vehicle(number)
        if found is None or destroyed(found):
            return None
        hull = part_matrix(found)
        return number, _vec_tuple(hull.translation), (float(hull.yaw), float(hull.pitch), float(getattr(hull, 'roll', 0.0)))

    # --- every frame ---

    def follow(self, camera, before, dt):
        """After the player moved the camera. `before` is where it was. Returns True when the tank changed the view."""
        found = vehicle(self.number) if self.mode else None
        if found is None or destroyed(found):
            if self.mode:
                self.suspend()
            return False
        rejoin, seeking = self.rejoin, self.seeking
        self.rejoin = self.seeking = False
        if self.mode == 'Ride':
            part = 'Gun' if self.part == 'Turret' and oscillating(found) else self.part
            return self._ride(camera, part_matrix(found, part), dt, rejoin and not seeking)
        if self.mode == 'Cupola':
            return self._cupola(camera, before, found)
        matrix = part_matrix(found)
        target = matrix.translation
        target = (target.x, target.y + self.height, target.z)
        fresh = self.aim is None
        self.aim = target if fresh or seeking else motion.chase(self.aim, target, self.soft, dt)
        place, turn = camera._position, camera._ypr
        if self.mode == 'Orbit':
            yaw = float(matrix.yaw)
            if fresh:
                here = (place.x, place.y, place.z)
                self.angle, self.lift = motion.look(here, self.aim)
                if not self.reset_distance:
                    self.distance = min(FAR, max(NEAR, motion.length(here, self.aim)))
                self.reset_distance = False
            elif not rejoin:
                self.angle += motion.wrap(turn.x - before[1].x) + self.spin * dt
                self.lift = max(-1.4, min(1.4, self.lift + turn.y - before[1].y))
                if self.with_tank and self.last_yaw is not None:
                    self.angle += motion.wrap(yaw - self.last_yaw)
                ahead = motion.forward(before[1].x, before[1].y)
                walked = sum(a * b for a, b in zip(ahead, (place.x - before[0].x, place.y - before[0].y, place.z - before[0].z)))
                self.distance = min(FAR, max(NEAR, self.distance - walked))
            elif self.with_tank and self.last_yaw is not None:
                self.angle += motion.wrap(yaw - self.last_yaw)
            self.last_yaw = yaw
            ahead = motion.forward(self.angle, self.lift)
            spot = [a - b * self.distance for a, b in zip(self.aim, ahead)]
            camera._position = Math.Vector3(spot[0], spot[1], spot[2])
        place = camera._position
        yaw, pitch = motion.look((place.x, place.y, place.z), self.aim)
        camera._ypr = Math.Vector3(yaw, pitch, turn.z)
        return True

    def mount_position(self, camera, wanted, dt, rejoin):
        if rejoin:
            self.place_return = tuple(a - b for a, b in zip(_vec_tuple(camera._position), _vec_tuple(wanted)))
        dx, dy, dz = self.place_return
        distance = math.sqrt(dx * dx + dy * dy + dz * dz)
        if distance > 0.002:
            # Ease into a reacquired target without snapping across the map.
            share = max(0.0, 1.0 - min(25.0 * dt, distance * (1.0 - math.exp(-dt / 0.3))) / distance)
            self.place_return = dx * share, dy * share, dz * share
        else:
            self.place_return = (0.0, 0.0, 0.0)
        dx, dy, dz = self.place_return
        camera._position = Math.Vector3(wanted.x + dx, wanted.y + dy, wanted.z + dz)

    def _ride(self, camera, now, dt, rejoin):
        last, self.last = self.last, now
        turn = camera._ypr
        if last is not None or self.anchor is None:
            previous = last if last is not None else now
            back = Math.Matrix(previous)
            back.invert()
            p = camera._position
            dx, dy, dz = self.place_return
            self.anchor = _vec_tuple(back.applyPoint(Math.Vector3(p.x - dx, p.y - dy, p.z - dz)))
            self.head = (motion.wrap(turn.x - previous.yaw), turn.y if self.level else turn.y - previous.pitch, turn.z)
        ax, ay, az = self.anchor
        self.mount_position(camera, now.applyPoint(Math.Vector3(ax, ay, az)), dt, rejoin)
        yaw, tilt, roll = self.head
        pitch = tilt if self.level else tilt + now.pitch
        camera._ypr = Math.Vector3(motion.wrap(yaw + now.yaw), max(-1.5, min(1.5, pitch)), roll)
        return True

    def reset_cupola_view(self, camera):
        found = vehicle(self.number)
        if found is None or camera is None:
            return
        part, _ = detect_cupola(found)
        now = part_matrix(found, part)
        camera._ypr = Math.Vector3(float(now.yaw), 0.0, 0.0)
        self.head = (0.0, 0.0, 0.0)
        self.cupola_pitch = self.cupola_roll = 0.0

    def reset_cupola_place(self):
        self.cupola_offset, self.cupola_height = (0.0, 0.0, 0.0), 0.0

    def _cupola(self, camera, before, found):
        part, offset = detect_cupola(found)
        self.cupola_part = part
        now = part_matrix(found, part)
        last, self.last = self.last, now
        turn = camera._ypr
        if last is not None:
            # What the player flew since the last frame moves the seat, and it stays there while the turret turns.
            back = Math.Matrix(now)
            back.invert()
            start, end = _vec_tuple(back.applyPoint(before[0])), _vec_tuple(back.applyPoint(camera._position))
            self.cupola_offset = tuple(seat + (b - a) * CUPOLA_PACE for seat, a, b in zip(self.cupola_offset, start, end))
            self.head = (motion.wrap(turn.x - last.yaw), self.head[1] + turn.y - self.cupola_pitch,
                         motion.wrap(self.head[2] + turn.z - self.cupola_roll))
        elif self.head is None:
            self.head = (0.0, 0.0, 0.0)
        x, y, z = (a + b for a, b in zip(offset, self.cupola_offset))
        camera._position = now.applyPoint(Math.Vector3(x, y + self.cupola_height, z))
        yaw, tilt, roll = self.head
        pitch = tilt if self.level else tilt + now.pitch
        roll = self.cupola_roll = motion.wrap(roll if self.level else roll + now.roll)
        self.cupola_pitch = max(-1.5, min(1.5, pitch))
        camera._ypr = Math.Vector3(motion.wrap(yaw + now.yaw), self.cupola_pitch, roll)
        return True
