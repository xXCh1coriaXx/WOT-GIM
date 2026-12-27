# -*- coding: utf-8 -*-
"""Camera movement as plain numbers. Nothing here knows the game, so it can be tested anywhere."""

import math

LONGEST_GLIDE = 0.6  # seconds, with the smoothness slider all the way up


def wrap(angle):
    return math.atan2(math.sin(angle), math.cos(angle))


class Glide(object):
    """Spreads each movement over time. The whole way is kept, only later, and at the same pace at any frame rate."""

    def __init__(self):
        self.left = [0.0] * 6
        self.velocity = [0.0] * 6

    def step(self, moved, smoothness, dt):
        """Integrate a critically damped spring toward the commanded pose on each axis."""
        seconds = LONGEST_GLIDE * smoothness
        if seconds < 0.01:
            shown = [lag + change for lag, change in zip(self.left, moved)]
            self.left = [0.0] * 6
            self.velocity = [0.0] * 6
            return shown
        rate = 2.0 / seconds
        decay = math.exp(-rate * dt)
        shown = []
        for i, change in enumerate(moved):
            lag = self.left[i] + change
            slope = rate * lag - self.velocity[i]
            self.left[i] = (lag + slope * dt) * decay
            self.velocity[i] = (self.velocity[i] + rate * slope * dt) * decay
            shown.append(lag - self.left[i])
        return shown


def _hash(index, seed):
    """A repeatable number from -1 to 1 for each whole step of the noise."""
    n = (int(index) * 374761393 + seed * 668265263) & 0xFFFFFFFF
    n = ((n ^ (n >> 13)) * 1274126177) & 0xFFFFFFFF
    return ((n ^ (n >> 16)) & 0xFFFF) / 32767.5 - 1.0


def noise(x, seed=0):
    """Smooth value noise from -1 to 1: continuous, and the same for the same x."""
    whole = math.floor(x)
    part = x - whole
    blend = part * part * part * (part * (part * 6.0 - 15.0) + 10.0)
    return _hash(whole, seed) + (_hash(whole + 1, seed) - _hash(whole, seed)) * blend


def drift(seconds, rate, seed, octaves=4):
    """1/f noise: each faster octave has half the reach. From about -1 to 1."""
    total, reach, weight = 0.0, 1.0, 0.0
    for octave in range(octaves):
        total += reach * noise(seconds * rate * (2.03 ** octave) + 17.3 * octave, seed + 31 * octave)
        weight += reach
        reach *= 0.5
    return total / weight


def shake(seconds, strength, tremor=0.0):
    """An operator's hands: a slow wander of the aim with smaller corrections and a steadier horizon.

    `tremor` (0 to 1) is adrenaline after something close: a faster shiver on top, until the hands steady."""
    if not strength:
        return (0.0, 0.0, 0.0)
    reach = math.radians(0.65) * strength
    shiver = math.radians(0.09) * strength * min(1.0, max(0.0, tremor))
    return (reach * 0.95 * drift(seconds, 0.33, 1) + shiver * drift(seconds, 7.0, 4, 2),
            reach * 0.7 * drift(seconds, 0.41, 2) + shiver * drift(seconds, 8.3, 5, 2),
            reach * 0.22 * drift(seconds, 0.27, 3) + shiver * 0.4 * drift(seconds, 6.1, 6, 2))


class Adrenaline(object):
    """How shaken the operator is: up at once after something close, steady again in about three seconds."""

    HOLD, SETTLE = 0.5, 0.9  # seconds at the peak, then the time constant of calming down

    def __init__(self):
        self.level, self.held = 0.0, 0.0
        self.queue = []

    def excite(self, level, delay=0.0):
        if delay > 0.0:
            self.queue.append((delay, level))
            return
        if level > self.level:
            self.level, self.held = min(1.0, level), self.HOLD

    def step(self, dt, world_dt=None):
        if self.queue:
            elapsed = dt if world_dt is None else world_dt
            pending, self.queue = self.queue, []
            for delay, level in pending:
                self.excite(level, delay - elapsed)
        if self.held > 0.0:
            self.held -= dt
        elif self.level > 0.0:
            self.level = 0.0 if self.level < 1e-3 else self.level * math.exp(-dt / self.SETTLE)
        return self.level


def closest_approach(start, velocity, point):
    """(seconds, metres) when a straight flight from `start` passes nearest to `point`, or None if it moves away."""
    speed2 = sum(v * v for v in velocity)
    if speed2 <= 0.0:
        return None
    seconds = sum((p - s) * v for p, s, v in zip(point, start, velocity)) / speed2
    if seconds <= 0.0:
        return None
    nearest = [s + v * seconds for s, v in zip(start, velocity)]
    return seconds, length(nearest, point)


def ease(value, target, seconds, dt):
    """Move a positive value to its target by ratio: 0.1 to 0.2 takes as long as 1 to 2."""
    if abs(math.log(value / target)) < 0.005:
        return target
    return target * math.exp(math.log(value / target) * math.exp(-dt / seconds))


def blur_ranges(focus, strength, mode='Both', half_depth=0.0):
    """near start, near distance, far start, far distance in metres. Strength runs from 0 to 1.

    Matches bokeh_dof.11.dx11.fxo:
      nearCoC = 1 - saturate((z - nearStart) / nearDist)  -> sharp for z >= nearStart + nearDist
      farCoC  = saturate((z - farStart) / farDist)       -> sharp for z <= farStart
    """
    focus = max(0.3, float(focus))
    strength = min(1.0, max(0.0, float(strength)))
    if half_depth > 0.0:
        margin = max(half_depth + 0.35, focus * (0.28 - 0.23 * strength))
    else:
        margin = focus * (0.45 - 0.38 * strength)
    sharp_near = max(0.3, focus - margin)
    sharp_far = focus + margin
    near_fade = max(0.35, sharp_near * (1.15 - 0.98 * strength))
    far_fade = max(0.8, focus * (2.5 - 2.25 * strength))
    if mode == 'Far':
        return (-1.0, 0.001, sharp_far, far_fade)
    if mode == 'Near':
        return (sharp_near - near_fade, near_fade, 100000.0, 1000.0)
    return (sharp_near - near_fade, near_fade, sharp_far, far_fade)


def forward(yaw, pitch):
    """The direction of a view. The game's pitch grows downwards."""
    return math.sin(yaw) * math.cos(pitch), -math.sin(pitch), math.cos(yaw) * math.cos(pitch)


def look(start, end):
    """Yaw and pitch to look from one place at another."""
    x, y, z = (b - a for a, b in zip(start, end))
    return math.atan2(x, z), -math.atan2(y, math.hypot(x, z))


def length(start, end):
    return math.sqrt(sum((b - a) ** 2 for a, b in zip(start, end)))


def turn(x, z, yaw):
    """A place on the ground, turned by a heading."""
    return x * math.cos(yaw) + z * math.sin(yaw), z * math.cos(yaw) - x * math.sin(yaw)


def chase(place, target, softness, dt):
    share = 1.0 if softness < 0.01 else 1.0 - math.exp(-dt / (0.8 * softness))
    return tuple(a + (b - a) * share for a, b in zip(place, target))


def clock(seconds):
    tenths = int(max(0.0, seconds) * 10)
    return '%02d:%02d.%d' % (tenths // 600, tenths // 10 % 60, tenths % 10)


def on_scale(value, ends):
    """Where a value sits between both ends, from 0 to 1, with equal room for each doubling."""
    return math.log(value / ends[0]) / math.log(ends[1] / ends[0])


def from_scale(place, ends):
    return ends[0] * (ends[1] / ends[0]) ** place


class TankMotion(object):
    """Damped suspension movement driven by the vehicle's pose."""

    def __init__(self):
        self.clear()

    def clear(self):
        self.last = None
        self.offset = (0.0,) * 6

    def step(self, pose, dt):
        previous, self.last = self.last, pose
        if pose is None or previous is None or previous[0] != pose[0]:
            self.offset = (0.0,) * 6
            return self.offset
        if dt <= 0.0:
            return self.offset
        dx, dy, dz = (b - a for a, b in zip(previous[1], pose[1]))
        distance = math.hypot(dx, dz)
        if distance > 30.0 * dt + 1.0 or abs(dy) > 10.0 * dt + 0.5:
            self.offset = (0.0,) * 6
            return self.offset
        pitch = wrap(pose[2][1] - previous[2][1])
        roll = wrap(pose[2][2] - previous[2][2])
        pitch_rate = max(-0.7, min(0.7, pitch / dt))
        roll_rate = max(-0.7, min(0.7, roll / dt))
        bounce = max(-1.0, min(1.0, dy / (dt * 2.5)))
        target = (0.0, 0.014 * bounce, 0.0, 0.0, -0.015 * pitch_rate, -0.018 * roll_rate)
        share = 1.0 - math.exp(-dt / 0.12)
        self.offset = tuple(value + (wanted - value) * share for value, wanted in zip(self.offset, target))
        return self.offset


TRANSIENT_HZ = 42.0    # recoil snap, armour clang, the whip of a shell going past
CONCUSSION_HZ = 13.0   # the push and roll of a blast wave
WEIGHT_HZ = 3.2        # the heave of the camera's own weight, and of the tank under it
GROUND_WAVE, AIR_WAVE = 1200.0, 343.0  # metres per second through the ground and through the air
TRANSIENT, CONCUSSION, WEIGHT = 0, 1, 2
SHAKE_NEAR, SHAKE_FAR = 15.0, 120.0  # metres: a blast is felt in full up to the first, not at all from the second


def bore(caliber):
    """A shell's size next to a 100 mm one."""
    return min(220.0, max(20.0, float(caliber))) / 100.0


def lasting(caliber):
    """How long this calibre shakes next to 100 mm: a blast lasts about as long as its charge is wide."""
    return min(1.8, max(0.4, bore(caliber)))


def reach(caliber):
    """The metres from which a calibre is not felt at all. A big gun carries the whole way, a small one does not."""
    return SHAKE_FAR * min(1.0, bore(caliber) / 1.22) ** 0.5


def distance_fade(dist, far=SHAKE_FAR):
    """What is left of a shot or a blast `dist` metres away, on top of its own falloff."""
    return min(1.0, max(0.0, (far - dist) / (far - SHAKE_NEAR))) ** 2


def _spring_step(x, v, omega, zeta, dt):
    """Exact solution of a damped spring over `dt`, so it is the same at any frame rate and never blows up."""
    damped = omega * math.sqrt(1.0 - zeta * zeta)
    fade = math.exp(-zeta * omega * dt)
    c, s = math.cos(damped * dt), math.sin(damped * dt)
    return (fade * (x * c + (v + zeta * omega * x) / damped * s),
            fade * (v * c - (zeta * omega * v + omega * omega * x) / damped * s))


class _Layer(object):
    """Six springs that ring at one frequency: three for the place, three for yaw, pitch and roll."""

    def __init__(self, hz, zeta):
        self.base = (2.0 * math.pi * hz, zeta)
        self.clear()

    def clear(self):
        self.pos, self.ypr = [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
        self.pvel, self.avel = [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
        self.omega, self.zeta = self.base

    @property
    def idle(self):
        return all(abs(value) <= 1e-5 for values in (self.pos, self.ypr, self.pvel, self.avel) for value in values)

    def push(self, pos_vel, ypr_vel, omega, zeta):
        for velocity, kick, cap in ((self.pvel, pos_vel, 9.0), (self.avel, ypr_vel, 3.2)):
            for i, amount in enumerate(kick):
                velocity[i] = min(cap, max(-cap, velocity[i] + float(amount)))
        self.omega = max(6.0, float(omega))
        self.zeta = min(0.95, max(0.15, float(zeta)))

    def step(self, dt):
        if self.idle:
            for values in (self.pos, self.ypr, self.pvel, self.avel):
                values[:] = [0.0, 0.0, 0.0]
            return
        for x, v in ((self.pos, self.pvel), (self.ypr, self.avel)):
            for i in range(3):
                x[i], v[i] = _spring_step(x[i], v[i], self.omega, self.zeta, dt)


class Impulse(object):
    """The camera's reaction to the battle: three layers of 6-DOF springs, a delay queue for sound and ground
    waves, the trembling a heavy blast leaves behind, and a ground rumble. Everything runs on the time it is given, so it is the same at any frame rate.

    TRANSIENT rings fast and dies in a few frames, CONCUSSION is the blast wave, WEIGHT the slow heave that
    `kick` drives by default (with its own `omega` and `zeta`)."""

    MAX_POS = 0.45
    MAX_ANG = 0.08  # ~4.6 deg
    RUMBLE_POS, RUMBLE_ANG = 0.006, math.radians(0.12)  # at full rumble
    TAIL_POS, TAIL_ANG = 0.02, math.radians(0.45)  # at the start of the heaviest blast's trembling

    def __init__(self):
        self.layers = [_Layer(TRANSIENT_HZ, 0.16), _Layer(CONCUSSION_HZ, 0.3), _Layer(WEIGHT_HZ, 0.38)]
        self.clear()

    def clear(self):
        for layer in self.layers:
            layer.clear()
        self.queue = []
        self.tails = []  # [seconds since it began (negative while on its way), strength, seconds to fade to 37%]
        self.ground = self.seconds = 0.0

    # The weight layer, as the studio has always used it.
    pos = property(lambda self: self.layers[WEIGHT].pos)
    ypr = property(lambda self: self.layers[WEIGHT].ypr)
    pvel = property(lambda self: self.layers[WEIGHT].pvel)
    avel = property(lambda self: self.layers[WEIGHT].avel)
    omega = property(lambda self: self.layers[WEIGHT].omega)
    zeta = property(lambda self: self.layers[WEIGHT].zeta)

    @property
    def idle(self):
        return not self.queue and not self.tails and not self.ground and all(layer.idle for layer in self.layers)

    def kick(self, pos_vel, ypr_vel, delay=0.0, omega=20.0, zeta=0.38, layer=WEIGHT):
        if delay > 1e-3:
            self.queue.append([float(delay), list(pos_vel), list(ypr_vel), float(omega), float(zeta), layer])
            return
        self.layers[layer].push(pos_vel, ypr_vel, omega, zeta)

    def tremble(self, amp, caliber, delay=0.0):
        """What a heavy blast `amp` strong leaves behind: a shudder that dies away, longer for a bigger shell."""
        strength = min(1.0, 0.7 * amp) * min(1.0, max(0.0, bore(caliber) - 0.4))
        if strength > 0.02:
            self.tails.append([-max(0.0, float(delay)), strength, 0.38 * lasting(caliber)])

    def rumble(self, level):
        """A steady trembling of the ground from 0 to 1, until it is set again."""
        self.ground = min(1.0, max(0.0, float(level)))

    def step(self, dt):
        """Advance by `dt` seconds and return ((dx, dy, dz), (dyaw, dpitch, droll))."""
        if dt <= 0.0:
            return self._shown()
        if self.queue:
            remaining = []
            for item in self.queue:
                item[0] -= dt
                if item[0] <= 0.0:
                    self.kick(item[1], item[2], 0.0, item[3], item[4], item[5])
                else:
                    remaining.append(item)
            self.queue = remaining
        if self.idle:
            return (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
        self.seconds += dt
        for tail in self.tails:
            tail[0] += dt
        self.tails = [tail for tail in self.tails if tail[0] < 0.0 or tail[1] * math.exp(-tail[0] / tail[2]) > 0.02]
        for layer in self.layers:
            layer.step(dt)
        return self._shown()

    def _shown(self):
        position = [sum(layer.pos[i] for layer in self.layers) for i in range(3)]
        angles = [sum(layer.ypr[i] for layer in self.layers) for i in range(3)]
        if self.ground:
            t = self.seconds
            position[1] += self.RUMBLE_POS * self.ground * drift(t, 4.5, 11, 3)
            angles[1] += self.RUMBLE_ANG * self.ground * drift(t, 3.7, 12, 3)
            angles[2] += self.RUMBLE_ANG * 0.6 * self.ground * drift(t, 5.1, 13, 3)
        level = min(1.0, sum(strength * math.exp(-age / fade) for age, strength, fade in self.tails if age >= 0.0))
        if level:
            t = self.seconds
            position[1] += self.TAIL_POS * level * drift(t, 11.0, 21, 2)
            angles[0] += self.TAIL_ANG * 0.6 * level * drift(t, 9.0, 22, 2)
            angles[1] += self.TAIL_ANG * level * drift(t, 10.0, 23, 2)
            angles[2] += self.TAIL_ANG * level * drift(t, 8.0, 24, 2)
        return (tuple(max(-self.MAX_POS, min(self.MAX_POS, value)) for value in position),
                tuple(max(-self.MAX_ANG, min(self.MAX_ANG, value)) for value in angles))


class Punch(object):
    """A short widening of the lens that springs back: `kick` gives the widest it gets, in radians."""

    OMEGA, ZETA = 2.0 * math.pi * 3.5, 0.45

    def __init__(self):
        self.clear()

    def clear(self):
        self.x = self.v = 0.0
        self.queue = []

    def kick(self, widest, delay=0.0):
        if delay > 0.0:
            self.queue.append((delay, widest))
            return
        damped = self.OMEGA * math.sqrt(1.0 - self.ZETA ** 2)
        peak = math.atan2(damped, self.ZETA * self.OMEGA) / damped
        reach = math.exp(-self.ZETA * self.OMEGA * peak) * math.sin(damped * peak) / damped  # per unit of speed
        self.v += widest / reach

    def step(self, dt):
        if self.queue:
            pending, self.queue = self.queue, []
            elapsed = 0.0
            for delay, widest in sorted(pending):
                if delay > dt:
                    self.queue.append((delay - dt, widest))
                else:
                    self._advance(delay - elapsed)
                    self.kick(widest)
                    elapsed = delay
            dt -= elapsed
        return self._advance(dt)

    def _advance(self, dt):
        if dt > 0.0 and (abs(self.x) > 1e-6 or abs(self.v) > 1e-5):
            self.x, self.v = _spring_step(self.x, self.v, self.OMEGA, self.ZETA, dt)
        elif dt > 0.0:
            self.x = self.v = 0.0
        return self.x
