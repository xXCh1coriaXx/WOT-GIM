# -*- coding: utf-8 -*-
"""A flight through saved points. Plain numbers only, so it can be tested without the game.

A point is a dictionary: time (of the replay), pos, ypr, fov, speed (of the replay from there on), focus, and
freeze: how many seconds the world stands still, if the next point has the same time."""

import math

from . import motion

SAME_TIME = 0.05
CATCH_UP = 0.25  # seconds to follow the replay's own clock, which moves in steps
SOFT = 1.5       # seconds an even flight takes to reach its pace, and to stop again
PIECES = 40      # measured steps between two points of an even flight
# What counts as distance in an even flight: metres, and also turning, zooming and focusing, so that a camera
# that only turns still takes its time.
WEIGHTS = (1.0, 1.0, 1.0, 3.0, 3.0, 3.0, 3.0, 1.0)


def frozen(points, i):
    """The world stands still between this point and the next one."""
    return 0 <= i < len(points) - 1 and points[i + 1]['time'] - points[i]['time'] < SAME_TIME


def seconds(points):
    """When the film reaches each point. 0 is the first one."""
    knots = [0.0]
    for i in range(len(points) - 1):
        knots.append(knots[-1] + (points[i]['freeze'] if frozen(points, i) else points[i + 1]['time'] - points[i]['time']))
    return knots


def _apart(row, other):
    return math.sqrt(sum((w * (b - a)) ** 2 for w, a, b in zip(WEIGHTS, row, other)))


class Track(object):
    """Where the camera is at each second of the film. 0 is the first point.

    An even flight keeps one pace from start to end, so it passes the points in between at its own time."""

    def __init__(self, points, curve=1.0, soft=True, even=False):
        self.points, self.curve, self.soft = points, curve, soft
        self.knots = seconds(points)
        rows = []
        for point in points:
            yaw, pitch, roll = point['ypr']
            if rows:  # turn the short way
                yaw = rows[-1][3] + motion.wrap(yaw - rows[-1][3])
                roll = rows[-1][5] + motion.wrap(roll - rows[-1][5])
            rows.append(list(point['pos']) + [yaw, pitch, roll, math.log(point['fov']), math.log(point['focus'])])
        self.rows = rows
        # Where the points sit on the curve: at their times, or for an even flight as far apart as they really are.
        self.steps = self.knots
        if even:
            self.steps = [0.0]
            for before, after in zip(rows, rows[1:]):
                self.steps.append(self.steps[-1] + max(1e-3, _apart(before, after)))
        self.slopes = self._place_slopes(soft and not even)
        for i, slope in enumerate(self.slopes):
            slope.extend(self._slope(i, soft and not even)[3:])
        self.marks = self._measure() if even and len(rows) > 1 else None

    @property
    def length(self):
        return self.knots[-1]

    def _place_slopes(self, soft):
        """The camera rounds a point without stopping, whichever way the path bends there."""
        last, still, ways, sizes = len(self.rows) - 1, (0.0, 0.0, 0.0), [], []
        for before, after in zip(self.rows, self.rows[1:]):
            ways.append([b - a for a, b in zip(before[:3], after[:3])])
            sizes.append(motion.length(still, ways[-1]))
        times = [b - a for a, b in zip(self.steps, self.steps[1:])]
        slopes = [list(still) for _ in self.rows]
        for i in range(1, last):
            left, right = sizes[i - 1], sizes[i]
            if min(left, right) < 1e-6:
                continue  # the camera rests before or after this point
            # The direction of the circle through the three points. It fades where the path turns back on itself.
            bend = [(a / left * right + b / right * left) / (left + right) for a, b in zip(ways[i - 1], ways[i])]
            size = max(0.5, motion.length(still, bend))
            # The pace leans to the slower side, so a short fast move does not throw the next one off course.
            before, after = 2.0 * times[i] + times[i - 1], times[i] + 2.0 * times[i - 1]
            pace = (before + after) / (before * times[i - 1] / left + after * times[i] / right)
            slopes[i] = [v / size * pace for v in bend]
        if last and not soft:
            for end, n, inner in ((0, 0, 1), (last, last - 1, last - 1)):
                way = [v / times[n] for v in ways[n]]
                slopes[end] = way if last == 1 else [1.5 * a - 0.5 * b for a, b in zip(way, slopes[inner])]
        return slopes

    def _measure(self):
        """The distance covered up to each small step of the curve, as (distance, place on the curve)."""
        marks, row = [(0.0, 0.0)], self._row(0.0)
        for i in range(len(self.rows) - 1):
            size = self.steps[i + 1] - self.steps[i]
            for n in range(1, PIECES + 1):
                place = self.steps[i] + size * n / float(PIECES)
                ahead = self._row(place)
                marks.append((marks[-1][0] + _apart(row, ahead), place))
                row = ahead
        return marks

    def _even(self, second):
        """The place on the curve after this many seconds at an even pace."""
        share = max(0.0, min(1.0, second / self.length))
        if self.soft:
            ramp = min(0.5, SOFT / self.length)
            edge = min(share, 1.0 - share)
            done = (edge * edge / (2.0 * ramp) if edge < ramp else edge - ramp / 2.0) / (1.0 - ramp)
            share = done if share <= 0.5 else 1.0 - done
        wanted = share * self.marks[-1][0]
        low, high = 0, len(self.marks) - 1
        while high - low > 1:
            middle = (low + high) // 2
            if self.marks[middle][0] <= wanted:
                low = middle
            else:
                high = middle
        (from_way, start), (to_way, end) = self.marks[low], self.marks[high]
        return start + (end - start) * ((wanted - from_way) / (to_way - from_way) if to_way > from_way else 1.0)

    def _slope(self, i, soft):
        last = len(self.rows) - 1
        if last == 0 or (soft and i in (0, last)):
            return [0.0] * len(self.rows[0])

        def between(a):
            return [(after - before) / (self.steps[a + 1] - self.steps[a])
                    for before, after in zip(self.rows[a], self.rows[a + 1])]
        if i == 0:
            return between(0)
        if i == last:
            return between(last - 1)
        before, after = self.steps[i] - self.steps[i - 1], self.steps[i + 1] - self.steps[i]
        # For turning, zoom and focus: a monotone Hermite slope prevents a short, fast move from throwing a long hold off course.
        left, right = 2.0 * after + before, after + 2.0 * before
        return [(left + right) / (left / a + right / b) if a * b > 0 else 0.0
                for a, b in zip(between(i - 1), between(i))]

    def _piece(self, place, steps):
        """(point before, share of the way to the next one)"""
        place = max(0.0, min(place, steps[-1]))
        i = 0
        while i < len(steps) - 2 and place >= steps[i + 1]:
            i += 1
        if len(steps) == 1:
            return 0, 0.0
        return i, (place - steps[i]) / (steps[i + 1] - steps[i])

    def view(self, second):
        """(position, yaw pitch roll, zoom, focus)"""
        row = self._row(second if self.marks is None else self._even(second))
        return row[:3], row[3:6], math.exp(row[6]), math.exp(row[7])

    def _row(self, place):
        i, share = self._piece(place, self.steps)
        row = list(self.rows[i])
        if share > 0.0:
            size = self.steps[i + 1] - self.steps[i]
            square, cube = share * share, share * share * share
            for n, (a, b, from_a, to_b) in enumerate(zip(row, self.rows[i + 1], self.slopes[i], self.slopes[i + 1])):
                bent = (a * (2 * cube - 3 * square + 1) + b * (3 * square - 2 * cube)
                        + size * (from_a * (cube - 2 * square + share) + to_b * (cube - square)))
                row[n] = self.curve * bent + (1.0 - self.curve) * (a + (b - a) * share)
        return row

    def speed(self, second):
        i, share = self._piece(second, self.knots)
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
