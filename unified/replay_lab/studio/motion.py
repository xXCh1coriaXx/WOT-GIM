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

    def step(self, moved, smoothness, dt):
        """`moved` is the position and angle change of this frame. Returns the part to show now."""
        seconds = LONGEST_GLIDE * smoothness
        share = 1.0 if seconds < 0.01 else 1.0 - math.exp(-dt / seconds)
        shown = []
        for i, change in enumerate(moved):
            left = self.left[i] + change
            shown.append(left * share)
            self.left[i] = left - left * share
        return shown


def shake(seconds, strength):
    """Yaw, pitch and roll of a hand-held camera, in radians. It never repeats in a noticeable way."""
    def wave(*parts):
        return sum(size * math.sin(seconds * speed + start) for speed, size, start in parts)

    reach = math.radians(0.9) * strength
    return (reach * wave((1.1, 0.6, 0.0), (2.3, 0.3, 1.7), (5.9, 0.1, 4.1)),
            reach * wave((0.9, 0.6, 2.2), (2.9, 0.3, 0.4), (6.7, 0.1, 3.3)),
            reach * 0.5 * wave((0.7, 0.7, 5.0), (1.9, 0.3, 2.6)))


def ease(value, target, seconds, dt):
    """Move a positive value to its target by ratio: 0.1 to 0.2 takes as long as 1 to 2."""
    if abs(math.log(value / target)) < 0.005:
        return target
    return target * math.exp(math.log(value / target) * math.exp(-dt / seconds))


def blur_ranges(focus, strength):
    """near start, near distance, far start, far distance in metres. Strength runs from 0 to 1."""
    sharp = 1.6 - 1.3 * strength  # how much of the focus distance stays sharp around it
    fade = 4.0 - 3.6 * strength
    return (focus / (1.0 + sharp), focus * 0.5, focus * (1.0 + sharp), focus * fade)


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
