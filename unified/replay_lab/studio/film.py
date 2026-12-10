# -*- coding: utf-8 -*-
"""Saved camera paths of this battle, and flying along one of them."""

import math

import BigWorld
import Math

from . import motion
from . import path
from .tank import Frame, vehicle

HEAD_START = 3.0  # real seconds before the first point, for the countdown
REST = 1.0        # seconds the last picture stays when recording
JUMP_LIMIT = 40.0


def new_path():
    return {'points': [], 'curve': 1.0, 'soft': True, 'tank': 0}


class Film(object):
    def __init__(self, studio, host, store):
        self.studio, self.host, self.store = studio, host, store
        player = BigWorld.player()
        # The last battle is always saved under the same file name, so the battle itself is the key.
        self.key = str(getattr(player, 'arenaUniqueID', 0) or host._get_replay_path())
        saved = store.load()
        self.paths = [entry for entry in saved.get(self.key, []) if entry.get('points')] or [new_path()]
        self.current, self.selected, self.changed, self.frame = 0, 0, False, None
        self.run = self.recording = None
        self.target, self.waiting, self.resting = None, 0.0, 0.0

    # --- editing ---

    @property
    def path(self):
        return self.paths[self.current]

    @property
    def points(self):
        return self.path['points']

    @property
    def point(self):
        return self.points[self.selected] if self.selected < len(self.points) else None

    def save(self):
        self.changed = False
        saved = self.store.load()
        saved[self.key] = [entry for entry in self.paths if entry['points']]
        if not saved[self.key]:
            del saved[self.key]
        self.store.save(saved)

    def _view(self):
        camera = self.studio.camera()
        place, turn = camera._position, camera._ypr
        pos, ypr = [float(place.x), float(place.y), float(place.z)], [float(turn.x), float(turn.y), float(turn.z)]
        if self.path.get('tank'):
            pos, ypr = self._frame().inside(pos, ypr)
        return {'pos': pos, 'ypr': ypr, 'fov': float(BigWorld.projection().fov), 'focus': float(self.studio.look['focus'])}

    def _frame(self):
        """Where the tank of this path is. While the replay hides it, where it was last."""
        found = vehicle(self.path['tank'])
        if found is not None:
            self.frame = Frame(found)
        if self.frame is None:
            raise RuntimeError('the tank of this path is not in sight')
        return self.frame

    def follow_tank(self, number):
        """Only for an empty path: points already saved belong to the ground."""
        self.path['tank'], self.frame = 0 if self.path.get('tank') else number, None

    def add(self):
        time, points = self.studio.time.now(), self.points
        place = len([point for point in points if point['time'] < time + path.SAME_TIME])
        speed = self.studio.time.speed()
        if speed <= 0.0:
            speed = points[place - 1]['speed'] if place else 1.0
        if place and time - points[place - 1]['time'] < path.SAME_TIME:
            time = points[place - 1]['time']  # exactly the same moment: the world will stand still
        points.insert(place, dict(self._view(), time=time, speed=speed, freeze=3.0))
        self.selected = place
        self.save()

    def update(self):
        self.point.update(self._view())
        self.save()

    def remove(self):
        del self.points[self.selected]
        self.selected = max(0, min(self.selected, len(self.points) - 1))
        self.save()

    def show(self, index):
        """Select a point and look through it."""
        self.selected = index
        self.place(self.point['pos'], self.point['ypr'], self.point['fov'])

    def jump(self):
        self.studio.time.jump(self.point['time'])

    def switch(self, step):
        self.current = (self.current + step) % len(self.paths)
        self.selected, self.frame = 0, None

    def start_new(self):
        if self.points:
            self.paths.append(new_path())
            self.current = len(self.paths) - 1
        self.selected, self.frame = 0, None

    def remove_path(self):
        del self.paths[self.current]
        if not self.paths:
            self.paths.append(new_path())
        self.current, self.selected, self.frame = min(self.current, len(self.paths) - 1), 0, None
        self.save()

    # --- flying ---

    @property
    def active(self):
        return self.run is not None

    def play(self, recording=False):
        if len(self.points) < 2:
            self.host._notify('WOT G.I.M: save at least two points first (F5)')
            return
        time, first = self.studio.time, self.points[0]
        self.run, self.recording = path.Run(path.Track(self.points, self.path['curve'], self.path['soft'])), recording
        self.waiting, self.resting = 0.0, 0.0
        start = max(0.0, first['time'] - (HEAD_START if recording else 0.5) * first['speed'])
        time.pause(False)
        self.target = start
        if recording or not 0.0 <= first['time'] - time.now() <= 1.0:
            time.jump(start)
        self.studio.flight_changed()

    def stop(self):
        """Also pauses, so nothing is missed while looking at the result."""
        if self.run is not None:
            self.run = None
            self.studio.time.pause(True)
            self.studio.flight_changed()

    def arrived(self, dt):
        """True once the jump to the start is over."""
        if self.target is None:
            return True
        self.waiting += dt
        if self.waiting > JUMP_LIMIT:
            self.host._notify('WOT G.I.M: the replay did not reach the start of the path')
            self.stop()
        elif self.waiting > 0.2 and not self.host._is_time_warp_in_progress() and abs(self.studio.time.now() - self.target) < 2.0:
            if self.host._in_video_mode():
                self.target = None
                self.studio.time.pause(False)
                self.studio.flight_changed()  # a jump back shows the HUD again
            else:
                self.host._toggle_free_camera()
        return False

    def fly(self, dt):
        """One frame of the free camera. Returns False when nobody is flying."""
        if self.run is None:
            return False
        run, time = self.run, self.studio.time
        if self.arrived(dt) and self.run is not None:
            if not run.done:
                run.step(time.now(), dt)
                time.force(run.speed)
                if time.now() >= time.end() - 0.3:
                    run.done = True
            else:
                self.resting += dt
                if not self.recording or self.resting >= REST:
                    self.stop()
        place, turn, zoom, focus = run.track.view(run.second)
        self.place(place, turn, zoom)
        if self.studio.look['blur'] and not self.studio.look['auto']:
            self.studio.set_focus(focus)
        return True

    def place(self, place, turn, zoom):
        camera, host = self.studio.camera(), self.host
        if self.path.get('tank'):
            place, turn = self._frame().outside(place, turn)
        limit = host._PITCH_LIMIT
        camera._position = Math.Vector3(place[0], place[1], place[2])
        camera._ypr = Math.Vector3(motion.wrap(turn[0]), max(-limit, min(limit, turn[1])), motion.wrap(turn[2]))
        camera._setupCameraViewProvider(camera._ypr, camera._position)
        host._desired_video_fov = host._shown_video_fov = max(host._FOV_MIN, min(host._FOV_MAX, zoom))
        BigWorld.projection().fov = host._shown_video_fov

    def countdown(self):
        """The number to show, or an empty text."""
        if self.run is None or not self.recording or self.target is not None or self.run.at >= 0:
            return ''
        return '%d' % math.ceil(min(HEAD_START, self.run.to_start()))
