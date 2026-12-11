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


def shake(seconds, strength):
    """Slow breathing shifts the aim, with smaller corrections and a steadier horizon."""
    if not strength:
        return (0.0, 0.0, 0.0)
    breath = math.sin(1.45 * seconds + 0.35 * math.sin(0.61 * seconds))
    sway = math.sin(0.83 * seconds + 0.5 * math.sin(0.47 * seconds))
    reach = math.radians(0.65) * strength
    return (reach * (0.75 * sway + 0.17 * breath + 0.08 * math.sin(3.7 * seconds)),
            reach * (0.55 * breath - 0.14 * sway + 0.07 * math.sin(4.3 * seconds + 0.8)),
            reach * (0.16 * sway + 0.05 * math.sin(1.23 * seconds + 2.1)))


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


class Impulse(object):
    """6-DOF damped spring oscillator with speed-of-sound delay queue (framerate-independent)."""

    MAX_POS = 0.45
    MAX_ANG = 0.08  # ~4.6 deg

    def __init__(self):
        self.clear()

    def clear(self):
        self.pos = [0.0, 0.0, 0.0]
        self.ypr = [0.0, 0.0, 0.0]
        self.pvel = [0.0, 0.0, 0.0]
        self.avel = [0.0, 0.0, 0.0]
        self.omega = 20.0
        self.zeta = 0.38
        self.queue = []

    @property
    def idle(self):
        if self.queue:
            return False
        for arr in (self.pos, self.ypr, self.pvel, self.avel):
            for v in arr:
                if abs(v) > 1e-5:
                    return False
        return True

    def kick(self, pos_vel, ypr_vel, delay=0.0, omega=20.0, zeta=0.38):
        if delay > 1e-3:
            self.queue.append([float(delay), list(pos_vel), list(ypr_vel), float(omega), float(zeta)])
            return
        self._apply_kick(pos_vel, ypr_vel, omega, zeta)

    def _apply_kick(self, pos_vel, ypr_vel, omega, zeta):
        for velocity, kick, cap in ((self.pvel, pos_vel, 9.0), (self.avel, ypr_vel, 3.2)):
            for i, amount in enumerate(kick):
                velocity[i] = min(cap, max(-cap, velocity[i] + float(amount)))
        self.omega = max(6.0, float(omega))
        self.zeta = max(0.15, float(zeta))

    def step(self, dt):
        """Advance spring state by `dt` seconds and return ((dx, dy, dz), (dyaw, dpitch, droll))."""
        if dt <= 0.0:
            return tuple(self.pos), tuple(self.ypr)
        if self.queue:
            remaining = []
            for item in self.queue:
                item[0] -= dt
                if item[0] <= 0.0:
                    self._apply_kick(item[1], item[2], item[3], item[4])
                else:
                    remaining.append(item)
            self.queue = remaining
        if self.idle:
            return (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
        steps = max(1, int(math.ceil(dt / 0.016)))
        h = dt / float(steps)
        k = self.omega * self.omega
        c = 2.0 * self.zeta * self.omega
        for _ in range(steps):
            for x, v, cap in ((self.pos, self.pvel, self.MAX_POS), (self.ypr, self.avel, self.MAX_ANG)):
                for i in range(3):
                    acc = -k * x[i] - c * v[i]
                    v[i] += acc * h
                    x[i] = max(-cap, min(cap, x[i] + v[i] * h))
        return tuple(self.pos), tuple(self.ypr)
