# -*- coding: utf-8 -*-
"""Saved camera paths of this battle, and flying along one of them."""

import math
from copy import deepcopy

import BigWorld
import Math

from . import motion
from . import path
from .tank import Frame, destroyed, part_matrix, vehicle

HEAD_START = 3.0  # real seconds before the first point, for the countdown
REST = 1.0        # seconds the last picture stays when recording
JUMP_LIMIT = 40.0
SAVE_RETRY = 2.0
UNDO_STEPS = 30


def new_path():
    """tank: moves with it. look: always aims at it, at this height and softness. rack: focuses as its points say."""
    return {'points': [], 'curve': 1.0, 'soft': True, 'even': False, 'tank': 0,
            'look': 0, 'height': 1.5, 'follow': 0.2, 'rack': False}


def stored_point(point):
    try:
        values = dict((key, float(point[key])) for key in ('time', 'fov', 'focus', 'speed', 'freeze'))
        values.update((key, [float(v) for v in point[key]]) for key in ('pos', 'ypr'))
        time, fov, focus, speed, freeze = (values[key] for key in ('time', 'fov', 'focus', 'speed', 'freeze'))
        scalars = [time, fov, focus, speed, freeze] + values['pos'] + values['ypr']
        if (time >= 0 and min(fov, focus, speed, freeze) > 0 and len(values['pos']) == len(values['ypr']) == 3
                and not any(math.isnan(value) or math.isinf(value) for value in scalars)):
            return values
    except (ValueError, KeyError, TypeError, OverflowError):
        pass
    return None


def stored_paths(entries):
    """Keep valid shots when one entry in the saved battle is damaged."""
    paths = []
    if not isinstance(entries, list):
        return paths
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get('points'), list):
            continue
        try:
            track = new_path()
            track.update(entry)
            for name in ('tank', 'look'):
                track[name] = int(track[name])
            for name in ('soft', 'even', 'rack'):
                track[name] = bool(track[name])
            for name, most in (('curve', 1.0), ('follow', 1.0), ('height', 4.0)):
                track[name] = min(most, max(0.0, float(track[name])))
        except (ValueError, TypeError, OverflowError):
            continue
        track['points'] = sorted(filter(None, map(stored_point, track['points'])), key=lambda point: point['time'])
        if track['points']:
            paths.append(track)
    return paths


class Film(object):
    def __init__(self, studio, host, store):
        self.studio, self.host, self.store = studio, host, store
        player = BigWorld.player()
        # The last battle is always saved under the same file name, so the battle itself is the key.
        battle = getattr(player, 'arenaUniqueID', 0)
        self.key = str(battle) if battle else host._get_replay_path()
        try:
            saved = store.load()
        except (IOError, OSError, ValueError):
            saved = {}
            host._notify('WOT G.I.M: saved paths could not be read. The original file was kept.')
        self.paths = stored_paths(saved.get(self.key, [])) or [new_path()]
        self.current, self.selected, self.changed, self.frame = 0, 0, False, None
        self.undone, self.redone, self.retry_at = [], [], 0.0
        self.aim = self.cached = None
        self.shown = 0.0  # where the preview is, from 0 to 1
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
        self.changed = True
        return self.flush(force=True)

    def flush(self, force=False):
        if not self.changed:
            return True
        now = self.host._clock()
        if not force and now < self.retry_at:
            return False
        try:
            saved = self.store.load()
            saved[self.key] = [entry for entry in self.paths if entry['points']]
            if not saved[self.key]:
                del saved[self.key]
            self.store.save(saved)
        except Exception as error:  # whatever it is, the edit stays and the next try waits
            if not self.retry_at:
                self.host._notify('WOT G.I.M: path changes are unsaved (%s). Retrying while the replay is open.' % (error,))
            self.retry_at = now + SAVE_RETRY
            return False
        self.changed, self.retry_at = False, 0.0
        return True

    def remember_edit(self):
        self.undone = self.undone[1 - UNDO_STEPS:] + [(deepcopy(self.paths), self.current, self.selected)]
        self.redone = []

    def undo(self):
        self._step_back(self.undone, self.redone)

    def redo(self):
        self._step_back(self.redone, self.undone)

    def _step_back(self, states, others):
        if states:
            others.append((deepcopy(self.paths), self.current, self.selected))
            self.paths, self.current, self.selected = states.pop()
            self._forget_place()
            self.save()

    def _forget_place(self):
        """Another path, or another version of it."""
        self.frame, self.aim, self.shown = None, None, 0.0

    def change(self, **values):
        """One setting of the path, such as its curve."""
        self.remember_edit()
        self.path.update(values)
        self.aim = None
        self.save()

    def look_at(self, number):
        """Aim at this tank all the way, as high and as softly as the Tank tab says now. Again to let go."""
        tank = self.studio.tank
        self.change(look=0 if self.path['look'] else number, height=tank.height, follow=tank.soft)

    def track(self):
        entry = self.path
        key = repr((entry['points'], entry['curve'], entry['soft'], entry['even']))
        if self.cached is None or self.cached[0] != key:
            self.cached = key, path.Track(entry['points'], entry['curve'], entry['soft'], entry['even'])
        return self.cached[1]

    def _view(self):
        camera = self.studio.camera()
        place, turn = camera._position, camera._ypr
        pos, ypr = [float(place.x), float(place.y), float(place.z)], [float(turn.x), float(turn.y), float(turn.z)]
        if self.path.get('tank'):
            pos, ypr = self._frame().inside(pos, ypr)
        return {'pos': pos, 'ypr': ypr, 'fov': float(BigWorld.projection().fov), 'focus': self.studio.focus_now()}

    def _frame(self):
        """Where the tank of this path is. While the replay hides it, where it was last."""
        found = vehicle(self.path['tank'])
        if found is not None and not destroyed(found):
            self.frame = Frame(found)
        if self.frame is None:
            raise RuntimeError('the tank of this path is not in sight')
        return self.frame

    def follow_tank(self, number):
        """Only for an empty path: points already saved belong to the ground."""
        self.path['tank'], self.frame = 0 if self.path.get('tank') else number, None

    def add(self):
        time, points = max(0.0, self.studio.time.now()), self.points
        place = len([point for point in points if point['time'] < time + path.SAME_TIME])
        speed = self.studio.time.speed()
        if speed <= 0.0:
            speed = points[place - 1]['speed'] if place else 1.0
        if place and time - points[place - 1]['time'] < path.SAME_TIME:
            time = points[place - 1]['time']  # exactly the same moment: the world will stand still
        view = self._view()
        self.remember_edit()
        points.insert(place, dict(view, time=time, speed=speed, freeze=3.0))
        self.selected = place
        return self.save()

    def update(self):
        view = self._view()
        self.remember_edit()
        self.point.update(view)
        self.save()

    def remove(self):
        self.remember_edit()
        del self.points[self.selected]
        self.selected = max(0, min(self.selected, len(self.points) - 1))
        self.save()

    def select(self, index):
        self.selected = index

    def preview(self):
        self.place(self.point['pos'], self.point['ypr'], self.point['fov'])
        self.focus(self.point['focus'])

    def scrub(self, share):
        """Show a place on the path, from 0 to 1. The replay stays where it is."""
        if self.active:
            self.stop()
        tank = self.studio.tank
        if tank.mode not in ('', 'Look'):
            tank.mode = ''  # or it would pull the camera back at once
        self.studio.glide = motion.Glide()
        track = self.track()
        self.shown = share
        place, turn, zoom, focus = track.view(share * track.length)
        self.place(place, turn, zoom)
        self.focus(focus)

    def length(self):
        """Seconds of film. The window asks on every frame, so this doesn't build the track."""
        return path.seconds(self.points)[-1]

    def progress(self):
        """Where the flight or the preview is, from 0 to 1."""
        if self.run is not None:
            self.shown = self.run.second / self.run.track.length
        return self.shown

    @property
    def focusing(self):
        """This flight sets the focus itself, whatever the Look tab follows."""
        return self.active and self.path['rack']

    def focus(self, distance):
        if self.studio.look['blur'] and (self.path['rack'] or not self.studio.look['auto']):
            self.studio.set_focus(distance)

    def jump(self):
        self.studio.time.jump(self.point['time'])

    def retime(self):
        self.remember_edit()
        point = self.points.pop(self.selected)
        now = max(0.0, self.studio.time.now())
        self.selected = sum(other['time'] < now + path.SAME_TIME for other in self.points)
        if self.selected and abs(now - self.points[self.selected - 1]['time']) < path.SAME_TIME:
            now = self.points[self.selected - 1]['time']
        point['time'] = now
        self.points.insert(self.selected, point)
        self.save()

    def reset_curve(self):
        self.remember_edit()
        self.path.update(curve=1.0, soft=True, even=False)
        self.save()

    def switch(self, step):
        self.current, self.selected = (self.current + step) % len(self.paths), 0
        self._forget_place()

    def start_new(self):
        if self.points:
            self.paths.append(new_path())
            self.current = len(self.paths) - 1
        self.selected = 0
        self._forget_place()

    def remove_path(self):
        self.remember_edit()
        del self.paths[self.current]
        if not self.paths:
            self.paths.append(new_path())
        self.current, self.selected = min(self.current, len(self.paths) - 1), 0
        self._forget_place()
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
        self.run, self.recording = path.Run(self.track()), recording
        self.waiting, self.resting = 0.0, 0.0
        self.frame = self.aim = None
        start = max(0.0, first['time'] - (HEAD_START if recording else 0.5) * first['speed'])
        self.set_start_speed()
        self.target = start if recording or not start <= time.now() <= first['time'] else None
        self.studio.flight_changed()
        if self.target is not None:
            time.jump(start)
        elif not self.host._in_video_mode():
            self.host._toggle_free_camera(False)
            if not self.host._in_video_mode():
                self.stop()

    def stop(self, pause=True):
        """Also pauses, so nothing is missed while looking at the result."""
        if self.run is not None:
            self.run = self.target = None
            if pause:
                self.studio.time.pause(True)
            self.studio.flight_changed()

    def set_start_speed(self):
        self.studio.time.pause(False)
        self.studio.time.force(self.run.speed)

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
                self.set_start_speed()
                self.studio.flight_changed()
            else:
                self.host._toggle_free_camera(False)
        return False

    def fly(self, dt):
        """One frame of the free camera. Returns False when nobody is flying."""
        if self.run is None:
            return False
        run, time = self.run, self.studio.time
        ready = self.arrived(dt)
        if self.run is None:
            return False
        if ready and not time.paused():
            if not run.done:
                run.step(time.now(), dt)
                time.force(run.speed)
                if time.now() >= time.end() - 0.3:
                    run.done = True
                if run.done and self.recording:
                    time.force(0.0)
            else:
                self.resting += dt
                if not self.recording or self.resting >= REST:
                    self.stop()
        number = self.path['tank']
        if number:
            if not ready:
                return True
            found = vehicle(number)
            if found is not None and not destroyed(found):
                self.frame = Frame(found)
            if self.frame is None:
                if run.at >= 0:
                    name = self.studio.tank.name(number)
                    self.host._notify('WOT G.I.M: path target %s is unavailable at the start' % name)
                    self.stop()
                    return False
                return True
        place, turn, zoom, focus = run.track.view(run.second)
        self.place(place, turn, zoom, self.frame, dt)
        self.focus(focus)
        return True

    def _aimed(self, place, turn, dt):
        """Turned to the tank the path looks at. Out of sight, it aims where the tank was last."""
        found = vehicle(self.path['look'])
        if found is not None:
            spot = part_matrix(found).translation
            target = spot.x, spot.y + self.path['height'], spot.z
            if dt is None or (self.aim is None and self.run.at < 0):
                self.aim = target
            else:
                if self.aim is None:  # it comes into sight during the flight: turn to it from the saved view
                    far = motion.length(place, target)
                    self.aim = tuple(a + b * far for a, b in zip(place, motion.forward(turn[0], turn[1])))
                self.aim = motion.chase(self.aim, target, self.path['follow'], dt)
        if self.aim is None:
            return turn
        return motion.look(place, self.aim) + (turn[2],)

    def place(self, place, turn, zoom, frame=None, dt=None):
        """Put the camera there. Without dt it is a still picture, with nothing to ease."""
        camera, host = self.studio.camera(), self.host
        if self.path.get('tank'):
            place, turn = (self._frame() if frame is None else frame).outside(place, turn)
        if self.path['look']:
            turn = self._aimed(place, turn, dt)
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
