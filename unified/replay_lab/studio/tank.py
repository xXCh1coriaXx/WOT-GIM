# -*- coding: utf-8 -*-
"""The free camera and one tank: look at it, circle it, or ride on it."""

import BigWorld
import Math
from AvatarInputHandler import AimingSystems

from . import motion

PARTS = ('Hull', 'Turret', 'Gun')
NEAR, FAR = 2.0, 150.0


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

    def far(self):
        """Metres from the camera, in any view. Without a choice it is the player's own tank."""
        found = vehicle(self.number or BigWorld.player().playerVehicleID)
        if found is None:
            return None
        eye, place = Math.Matrix(BigWorld.camera().invViewMatrix).translation, part_matrix(found).translation
        return motion.length((eye.x, eye.y, eye.z), (place.x, place.y + self.height, place.z))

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
