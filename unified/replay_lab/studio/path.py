# -*- coding: utf-8 -*-
"""A flight through saved points. Plain numbers only, so it can be tested without the game.

A point is a dictionary: time (of the replay), pos, ypr, fov, speed (of the replay from there on), focus, and
freeze: how many seconds the world stands still, if the next point has the same time."""

import math

from . import motion

SAME_TIME = 0.05
CATCH_UP = 0.25  # seconds to follow the replay's own clock, which moves in steps


def frozen(points, i):
    """The world stands still between this point and the next one."""
    return 0 <= i < len(points) - 1 and points[i + 1]['time'] - points[i]['time'] < SAME_TIME


class Track(object):
    """Where the camera is at each second of the film. 0 is the first point."""

    def __init__(self, points, curve=1.0, soft=True):
        self.points, self.curve = points, curve
        self.knots = [0.0]
        for i in range(len(points) - 1):
            self.knots.append(self.knots[-1] + (points[i]['freeze'] if frozen(points, i)
                                                else points[i + 1]['time'] - points[i]['time']))
        rows = []
        for point in points:
            yaw, pitch, roll = point['ypr']
            if rows:  # turn the short way
                yaw = rows[-1][3] + motion.wrap(yaw - rows[-1][3])
                roll = rows[-1][5] + motion.wrap(roll - rows[-1][5])
            rows.append(list(point['pos']) + [yaw, pitch, roll, math.log(point['fov']), math.log(point['focus'])])
        self.rows = rows
        self.slopes = [self._slope(i, soft) for i in range(len(rows))]

    @property
    def length(self):
        return self.knots[-1]

    def _slope(self, i, soft):
        last = len(self.rows) - 1
        if last == 0 or (soft and i in (0, last)):
            return [0.0] * len(self.rows[0])

        def between(a):
            return [(after - before) / (self.knots[a + 1] - self.knots[a])
                    for before, after in zip(self.rows[a], self.rows[a + 1])]
        if i == 0:
            return between(0)
        if i == last:
            return between(last - 1)
        before, after = self.knots[i] - self.knots[i - 1], self.knots[i + 1] - self.knots[i]
        return [(a * after + b * before) / (before + after) for a, b in zip(between(i - 1), between(i))]

    def _piece(self, second):
        """(point before, share of the way to the next one)"""
        second = max(0.0, min(second, self.length))
        i = 0
        while i < len(self.knots) - 2 and second >= self.knots[i + 1]:
            i += 1
        if len(self.knots) == 1:
            return 0, 0.0
        return i, (second - self.knots[i]) / (self.knots[i + 1] - self.knots[i])

    def view(self, second):
        """(position, yaw pitch roll, zoom, focus)"""
        i, share = self._piece(second)
        row = list(self.rows[i])
        if share > 0.0:
            size = self.knots[i + 1] - self.knots[i]
            square, cube = share * share, share * share * share
            for n, (a, b, from_a, to_b) in enumerate(zip(row, self.rows[i + 1], self.slopes[i], self.slopes[i + 1])):
                bent = (a * (2 * cube - 3 * square + 1) + b * (3 * square - 2 * cube)
                        + size * (from_a * (cube - 2 * square + share) + to_b * (cube - square)))
                row[n] = self.curve * bent + (1.0 - self.curve) * (a + (b - a) * share)
        return row[:3], row[3:6], math.exp(row[6]), math.exp(row[7])

    def speed(self, second):
        i, share = self._piece(second)
        here = math.log(self.points[i]['speed'])
        there = math.log(self.points[min(i + 1, len(self.points) - 1)]['speed'])
        return math.exp(here + (there - here) * share)


class Run(object):
    """One flight. It follows the replay's clock, so the camera stays with the action even if the game stutters."""

    def __init__(self, track):
        self.track, self.points = track, track.points
        self.at, self.clock, self.stood, self.second = -1, None, 0.0, 0.0
        self.speed = self.points[0]['speed']
        self.done = False

    def to_start(self):
        """Real seconds until the first point."""
        return max(0.0, (self.points[0]['time'] - self.clock) / self.speed) if self.at < 0 and self.clock is not None else 0.0

    def step(self, now, dt):
        """Call on every frame. Afterwards `second` is the place on the track and `speed` what the replay should run at."""
        points, knots = self.points, self.track.knots
        if self.clock is None:
            self.clock = now
        if frozen(points, self.at):
            self.stood += dt
            if self.stood < points[self.at]['freeze']:
                self.second = knots[self.at] + self.stood
                return
            self.clock = points[self.at + 1]['time']
            self._arrive()
        else:
            clock = self.clock + dt * self.speed
            late = now - clock
            clock = now if abs(late) > 0.5 else clock + late * (1.0 - math.exp(-dt / CATCH_UP))
            self.clock = max(self.clock, clock)
        while self.at < len(points) - 1 and not frozen(points, self.at) and self.clock >= points[self.at + 1]['time']:
            self._arrive()
        if self.at >= len(points) - 1:
            self.second, self.done = self.track.length, True
        elif frozen(points, self.at):
            self.second, self.speed = knots[self.at], 0.0
        else:
            self.second = 0.0 if self.at < 0 else knots[self.at] + self.clock - points[self.at]['time']
            self.speed = self.track.speed(self.second)

    def _arrive(self):
        self.at, self.stood = self.at + 1, 0.0
