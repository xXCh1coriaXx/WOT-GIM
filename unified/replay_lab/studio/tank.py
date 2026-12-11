# -*- coding: utf-8 -*-
"""The free camera and one tank: look at it, circle it, or ride on it."""

import math

import BigWorld
import Math
from AvatarInputHandler import AimingSystems

from . import motion

PARTS = ('Hull', 'Turret', 'Gun')
NEAR, FAR = 2.0, 150.0
_PART_INDEX = {'Chassis': 0, 'Hull': 1, 'Turret': 2, 'Gun': 3}
_FALLBACK_BOUNDS = {
    'Hull': ((-1.6, 0.0, -3.2), (1.6, 1.5, 3.2)),
    'Turret': ((-1.3, 0.0, -1.8), (1.3, 1.3, 1.4)),
}
_cupola_cache = {}


def clear_cache():
    _cupola_cache.clear()


def _vec_tuple(v):
    if hasattr(v, 'x'):
        return float(v.x), float(v.y), float(v.z)
    return float(v[0]), float(v[1]), float(v[2])


def _part_bounds(found, part):
    """Return ((min_x, min_y, min_z), (max_x, max_y, max_z)) in local part coordinates."""
    idx = _PART_INDEX.get(part, 1)
    app = getattr(found, 'appearance', None)
    if app is not None:
        cm = getattr(app, 'compoundModel', None)
        if cm is not None and hasattr(cm, 'getBoundsForPart'):
            try:
                b = cm.getBoundsForPart(idx)
                if b is not None and len(b) >= 2:
                    return _vec_tuple(b[0]), _vec_tuple(b[1])
            except Exception:
                pass
        cols = getattr(app, 'collisions', None)
        if cols is not None and hasattr(cols, 'getBoundingBox'):
            try:
                b = cols.getBoundingBox(idx)
                if b is not None and len(b) >= 2:
                    return _vec_tuple(b[0]), _vec_tuple(b[1])
            except Exception:
                pass
    return _FALLBACK_BOUNDS.get(part, _FALLBACK_BOUNDS['Hull'])


def _part_world_corners(found, part):
    bmin, bmax = _part_bounds(found, part)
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
    part_obj = getattr(td, 'turret' if part == 'Turret' else 'hull', None)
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


def detect_cupola(found):
    """Detect commander cupola local offset on Turret (or Hull if turretless). Returns (part, (x, y, z))."""
    td = getattr(found, 'typeDescriptor', None)
    turret = getattr(td, 'turret', None) if td is not None else None
    turret_name = str(getattr(turret, 'name', '') or '')
    key = (getattr(found, 'id', 0), turret_name)
    cached = _cupola_cache.get(key)
    if cached is not None:
        return cached

    tags = getattr(turret, 'tags', ()) if turret is not None else ()
    part = 'Hull' if ('turretless' in tags or turret is None) else 'Turret'
    bmin, bmax = _part_bounds(found, part)
    if part == 'Turret' and (bmax[0] - bmin[0] < 0.1 or bmax[2] - bmin[2] < 0.1):
        part = 'Hull'
        bmin, bmax = _part_bounds(found, part)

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
        grid = 9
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

    _cupola_cache[key] = result
    return result


def vehicle(number):
    """The tank, or None while the replay doesn't show it."""
    found = BigWorld.entity(number) if number else None
    if found is None or not getattr(found, 'isStarted', False) or getattr(found, 'appearance', None) is None:
        return None
    return found


def part_matrix(found, part='Hull'):
    """Where this part of the tank is right now."""
    place = found.matrix
    if part != 'Hull':
        place = AimingSystems.getTurretMatrixProvider(found.typeDescriptor, place, found.appearance.turretMatrix)
        if part == 'Gun':
            place = AimingSystems.getGunMatrixProvider(found.typeDescriptor, place, found.appearance.gunMatrix)
    return Math.Matrix(place)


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
    def __init__(self):
        self.number, self.mode = 0, ''
        self.part, self.level = 'Hull', True
        self.cupola_part, self.cupola_height = 'Turret', 0.0
        self.soft, self.height = 0.2, 1.5
        self.distance, self.angle, self.lift, self.spin, self.with_tank = 15.0, 0.0, 0.2, 0.0, False
        self.aim = self.last = self.last_yaw = None

    # --- choosing ---

    def shown(self):
        """Every tank the replay shows now: our own team first, then by name."""
        player = BigWorld.player()
        crews = player.arena.vehicles
        mine = crews.get(player.playerVehicleID, {}).get('team')
        return sorted((number for number in crews if vehicle(number) is not None),
                      key=lambda number: (crews[number].get('team') != mine, self.name(number), number))

    def name(self, number=None):
        crew = BigWorld.player().arena.vehicles.get(self.number if number is None else number)
        if crew is None:
            return 'No tank chosen'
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
        found = vehicle(self.number or BigWorld.player().playerVehicleID)
        if found is None:
            return None
        inv = Math.Matrix(BigWorld.camera().invViewMatrix)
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
        if self.mode and not self.number:
            self.choose(BigWorld.player().playerVehicleID)
        self.start()

    def start(self):
        self.aim = self.last = self.last_yaw = None

    # --- every frame ---

    def follow(self, camera, before, dt):
        """After the player moved the camera. `before` is where it was. Returns True when the tank changed the view."""
        found = vehicle(self.number) if self.mode else None
        if found is None:
            self.last = self.last_yaw = None
            return False
        if self.mode == 'Ride':
            return self._ride(camera, part_matrix(found, self.part))
        if self.mode == 'Cupola':
            return self._cupola(camera, found)
        matrix = part_matrix(found)
        target = matrix.translation
        target = (target.x, target.y + self.height, target.z)
        fresh = self.aim is None
        self.aim = target if fresh else motion.chase(self.aim, target, self.soft, dt)
        place, turn = camera._position, camera._ypr
        if self.mode == 'Orbit':
            yaw = float(matrix.yaw)
            if fresh:
                here = (place.x, place.y, place.z)
                self.angle, self.lift = motion.look(here, self.aim)
                self.distance = min(FAR, max(NEAR, motion.length(here, self.aim)))
            else:
                self.angle += motion.wrap(turn.x - before[1].x) + self.spin * dt
                self.lift = max(-1.4, min(1.4, self.lift + turn.y - before[1].y))
                if self.with_tank and self.last_yaw is not None:
                    self.angle += motion.wrap(yaw - self.last_yaw)
                ahead = motion.forward(before[1].x, before[1].y)
                walked = sum(a * b for a, b in zip(ahead, (place.x - before[0].x, place.y - before[0].y, place.z - before[0].z)))
                self.distance = min(FAR, max(NEAR, self.distance - walked))
            self.last_yaw = yaw
            ahead = motion.forward(self.angle, self.lift)
            spot = [a - b * self.distance for a, b in zip(self.aim, ahead)]
            camera._position = Math.Vector3(spot[0], spot[1], spot[2])
        place = camera._position
        yaw, pitch = motion.look((place.x, place.y, place.z), self.aim)
        camera._ypr = Math.Vector3(yaw, pitch, turn.z)
        return True

    def _ride(self, camera, now):
        last, self.last = self.last, now
        if last is None:
            return False
        back = Math.Matrix(last)
        back.invert()
        camera._position = now.applyPoint(back.applyPoint(camera._position))
        turn = camera._ypr
        pitch = turn.y if self.level else turn.y + motion.wrap(now.pitch - last.pitch)
        camera._ypr = Math.Vector3(motion.wrap(turn.x + motion.wrap(now.yaw - last.yaw)), max(-1.5, min(1.5, pitch)), turn.z)
        return True

    def reset_cupola_view(self, camera):
        found = vehicle(self.number)
        if found is None or camera is None:
            return
        part, _ = detect_cupola(found)
        now = part_matrix(found, part)
        camera._ypr = Math.Vector3(float(now.yaw), 0.0, 0.0)

    def _cupola(self, camera, found):
        part, offset = detect_cupola(found)
        self.cupola_part = part
        now = part_matrix(found, part)
        camera._position = now.applyPoint(Math.Vector3(offset[0], offset[1] + self.cupola_height, offset[2]))
        last, self.last = self.last, now
        if last is None:
            camera._ypr = Math.Vector3(float(now.yaw), 0.0, 0.0)
            return True
        turn = camera._ypr
        pitch = turn.y if self.level else turn.y + motion.wrap(now.pitch - last.pitch)
        roll = 0.0 if self.level else float(now.roll)
        camera._ypr = Math.Vector3(motion.wrap(turn.x + motion.wrap(now.yaw - last.yaw)), max(-1.5, min(1.5, pitch)), roll)
        return True
