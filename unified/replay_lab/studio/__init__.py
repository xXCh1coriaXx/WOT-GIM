# -*- coding: utf-8 -*-
"""Camera studio for replays. Ctrl shows the mouse and a small button, which opens the window.

Time and Look work in every camera, the Camera tab only in the free one.
mod_wotgim_replay_cam.py owns every hook and hands itself over in init(). The first Ctrl or F4 wakes the studio,
and sleep() ends it with the replay. Problems go to studio.log in the Replay Lab folder."""

import math
import os
import time
import traceback

import BattleReplay
import BigWorld
import GUI
import Keys
import Math
from gui import GUI_CTRL_MODE_FLAG

from . import motion
from . import panel as ui
from .effects import COLOUR, Effects, Time, hit
from .film import Film
from .path import frozen
from .tank import FAR, NEAR, PARTS, Tank, clear_cache

# Saved in studio.json. The film look is not: every replay starts clean.
settings = {'mouse': 0.5, 'smooth': 0.0, 'shake': 0.0, 'impact': 1.0, 'max_fx': True,
            'x': 60.0, 'y': 190.0, 'tab': 'Camera', 'ramp': True}

_host = None
_studio = None
_broken = False  # after a crash the replay goes on alone, until the next one
_clock = getattr(time, 'clock', None) or time.time

SPEEDS = (0.05, 4.0)
FLYING = (0.5, 60.0)
FOCUS = (2.0, 200.0)
ROWS = 7  # points the list shows at once
WIDTH = 500.0


def init(host):
    global _host
    _host = host
    try:
        saved = host._read_json(_file('studio.json'), {})
    except Exception:
        saved = {}
    for name, standard in list(settings.items()):
        try:
            settings[name] = type(standard)(saved[name])
        except (KeyError, TypeError, ValueError):
            pass


def _ready():
    """A replay is running and its player exists. While it jumps back in time, neither is certain."""
    return (_host._is_replay_playing() and bool(getattr(BattleReplay.g_replayCtrl, 'isClientReady', False))
            and hasattr(BigWorld.player(), 'isForcedGuiControlMode'))


def wake():
    global _studio
    if _broken or (_studio is not None and _studio.awake) or not _ready():
        return
    try:
        if _studio is None:
            _studio = _Studio()
        _studio.start()
    except Exception:
        _fail('could not start')


def wake_again():
    """After a jump in time."""
    if _studio is not None:
        wake()


def sleep():
    """The replay ended. A jump in time looks the same, but only for a moment."""
    global _studio, _broken
    if _studio is not None:
        if _host._is_time_warp_in_progress():
            _studio.rest()
            return
        studio, _studio = _studio, None
        studio.end()
    _broken = False


def on_key(is_down, key, is_repeat):
    """True when the key is ours and the game should not see it."""
    if key in (Keys.KEY_LCONTROL, Keys.KEY_RCONTROL, Keys.KEY_F4) and is_down and not is_repeat:
        wake()
        if key == Keys.KEY_F4 and _studio is not None and _studio.awake:
            _safely('window', _studio.toggle_window)
    if key == Keys.KEY_F4:
        return True
    if _studio is None or not _studio.awake:
        return False
    if key == Keys.KEY_T and _studio.free:
        if is_down and not is_repeat:
            _safely('lock on', _studio.lock_on)
        return True
    if key not in (Keys.KEY_F5, Keys.KEY_F6, Keys.KEY_F7):
        return False
    if is_down and not is_repeat:
        _safely('path', {Keys.KEY_F5: _studio.add_point, Keys.KEY_F6: lambda: _studio.fly(False),
                         Keys.KEY_F7: lambda: _studio.fly(True)}[key])
    return True


def zoom_delay():
    return motion.LONGEST_GLIDE * 0.5 * settings['smooth']


def steady(camera, before, dt):
    """After the game moved the camera: spread the movement out, and add the hand-held shake."""
    if _studio is not None and before[0] is not None:
        _safely('camera movement', lambda: _studio.steady(camera, before, dt))


def on_shot(veh_id, pos, direction, caliber):
    if _studio is not None and _studio.awake:
        _safely('shot reaction', lambda: _studio.on_shot(veh_id, pos, direction, caliber))


def on_hit(veh_id, pos, direction, caliber):
    if _studio is not None and _studio.awake:
        _safely('hit reaction', lambda: _studio.on_hit(veh_id, pos, direction, caliber))


def on_explosion(veh_id, pos, caliber):
    if _studio is not None and _studio.awake:
        _safely('explosion reaction', lambda: _studio.on_explosion(veh_id, pos, caliber))


def _file(name):
    return os.path.join(_host._replay_lab_dir(), name)


def _log(text):
    try:
        _host._ensure_dir(_host._replay_lab_dir())
        with open(_file('studio.log'), 'ab') as out:
            out.write(('%s  %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), text)).encode('utf-8'))
    except Exception:
        pass


def _fail(what):
    global _studio, _broken
    _log('%s:\n%s' % (what, traceback.format_exc()))
    _host._notify('WOT G.I.M: the camera studio stopped. See studio.log')
    studio, _studio, _broken = _studio, None, True
    if studio is not None:
        studio.end()


_reported = set()


def _safely(name, action):
    """One thing that fails must not stop the rest. It is reported once."""
    try:
        action()
    except Exception:
        if name not in _reported:
            _reported.add(name)
            _log('%s failed:\n%s' % (name, traceback.format_exc()))
            _host._notify('WOT G.I.M: "%s" does not work here. See studio.log' % name)


class _Store(object):
    """movies.json: the paths of every battle."""

    def load(self):
        try:
            saved = _host._read_json(_file('movies.json'), {})
            return saved if isinstance(saved, dict) else {}
        except Exception:
            return {}

    def save(self, saved):
        _host._write_json(_file('movies.json'), saved)


class _Studio(object):
    def __init__(self):
        self.awake, self.our_cursor, self.reopen, self.free = False, False, False, False
        self.launcher = self.window = self.frame = self.count = None
        self.effects, self.time, self.glide, self.impulse = Effects(), Time(), motion.Glide(), motion.Impulse()
        self.last = _clock()
        self.look = dict(blur=False, blur_mode='Both', auto='Centre', focus=15.0, half_depth=0.0, strength=0.5,
                         vignette=0.0, bars='', grid=False, hud=True, **dict((name, 1.0) for name in COLOUR))
        self.film, self.tank, self.was_down = Film(self, _host, _Store()), Tank(), True

    # --- life ---

    def start(self):
        self.awake, self.last, self.free = True, _clock(), _host._in_video_mode()
        self.launcher = ui.Panel(GUI.screenResolution(), 60.0, 130.0, 130.0, 40.0)
        ui.Button(self.launcher, 0, 0, 130, 'Studio', self.toggle_window, lambda: self.window is not None, 40)
        self.draw_frame()
        self._sync_max_fx()
        if self.reopen and not self.hidden():
            self.toggle_window()
        self.tick()

    def rest(self):
        """Everything off the screen, but the film look stays."""
        self.reopen, self.awake = self.window is not None or self.reopen, False
        self.impulse.clear()
        self.hold_cursor(False)
        self.close_window()
        for panel in (self.launcher, self.frame, self.count):
            if panel is not None:
                panel.close()
        self.launcher = self.frame = self.count = None

    def end(self):
        clear_cache()
        for name, action in (('closing', self.rest), ('speed', self.time.normal), ('HUD', lambda: self.show_hud(True))):
            _safely(name, action)
        problems = self.effects.restore()
        if problems:
            _log('could not restore ' + '; '.join(problems))

    # --- every frame ---

    def tick(self):
        if not self.awake or self is not _studio:
            return
        try:
            if not _ready():
                self.rest()
                return
            self.follow()
            _host._schedule_cb(0.0, self.tick)
        except Exception:
            _fail('stopped')

    def follow(self):
        now = _clock()
        dt, self.last = min(0.1, max(0.0, now - self.last)), now
        if _host._is_time_warp_in_progress():
            return  # the world is being built again
        if self.free != _host._in_video_mode():
            self.free = not self.free
            self.glide = motion.Glide()
            self.impulse.clear()
            self.tank.start()
            self._sync_max_fx()
            if self.window is not None:
                self.open_window()
        if not self.hidden():
            self.mouse()
        if self.film.active and not self.free:  # still jumping to the start, or the player left the free camera
            _safely('flight', lambda: self.film.arrived(dt) and self.film.stop())
        if self.film.changed and not BigWorld.isKeyDown(Keys.KEY_LEFTMOUSE):
            _safely('path', lambda: self.change_path(self.film.save))
        self.show_countdown(self.film.countdown())
        _safely('smooth speed', lambda: self.time.follow(dt))
        if self.look['blur'] and self.look['auto']:
            _safely('automatic focus', lambda: self.focus_ahead(dt))

    def mouse(self):
        player = BigWorld.player()
        ctrl = bool(BigWorld.isKeyDown(Keys.KEY_LCONTROL) or BigWorld.isKeyDown(Keys.KEY_RCONTROL))
        if not ctrl:
            self.hold_cursor(False)
        elif not player.isForcedGuiControlMode():
            self.hold_cursor(True)
        cursor = bool(player.isForcedGuiControlMode())
        position = GUI.mcursor().position
        down = bool(BigWorld.isKeyDown(Keys.KEY_LEFTMOUSE))
        self.launcher.show(cursor)
        covered = self.window is not None and self.window.under(position[0], position[1])
        for panel in (self.launcher, self.window):
            if panel is not None:
                if cursor and not (covered and panel is self.launcher):
                    panel.tick(position[0], position[1], down)
                else:
                    panel.idle()
        if cursor and down and not self.was_down and not covered and self.window is not None and settings['tab'] == 'Tank' \
                and not self.launcher.under(position[0], position[1]):
            _safely('choosing a tank', lambda: self.pick(position[0], position[1]))
        self.was_down = down

    def hold_cursor(self, on):
        """Ctrl shows the cursor in a replay. This is for when the game doesn't do it itself."""
        if self.our_cursor != on:
            self.our_cursor = on
            player = BigWorld.player()
            if player is not None:
                player.setForcedGuiControlMode(GUI_CTRL_MODE_FLAG.CURSOR_ATTACHED | GUI_CTRL_MODE_FLAG.CURSOR_VISIBLE
                                               if on else GUI_CTRL_MODE_FLAG.CURSOR_DETACHED)

    def steady(self, camera, before, dt):
        strength = settings['shake'] * _host._zoom_scale()
        if self.film.fly(dt):
            self.glide = motion.Glide()
            if self.tank.mode == 'Look' and self.tank.follow(camera, before, dt) or strength or not self.impulse.idle:
                self.shake(camera, strength, dt)
            return
        if settings['smooth'] < 0.01 and strength == 0.0 and not any(self.glide.left) and not self.tank.mode and self.impulse.idle:
            return
        (old_place, old_turn), place, turn = before, camera._position, camera._ypr
        moved = self.glide.step(
            [place.x - old_place.x, place.y - old_place.y, place.z - old_place.z,
             motion.wrap(turn.x - old_turn.x), turn.y - old_turn.y, motion.wrap(turn.z - old_turn.z)], settings['smooth'], dt)
        camera._position = Math.Vector3(old_place.x + moved[0], old_place.y + moved[1], old_place.z + moved[2])
        limit = _host._PITCH_LIMIT
        yaw, pitch, roll = old_turn.x + moved[3], max(-limit, min(limit, old_turn.y + moved[4])), old_turn.z + moved[5]
        camera._ypr = Math.Vector3(motion.wrap(yaw), pitch, motion.wrap(roll))
        if self.tank.mode:
            _safely('following the tank', lambda: self.tank.follow(camera, before, dt))
        self.shake(camera, strength, dt)

    def shake(self, camera, strength, dt=0.0):
        """Only what is shown moves. The camera itself stays where it is."""
        turn, shaken = camera._ypr, motion.shake(_clock(), strength)
        imp_pos, imp_ypr = self.impulse.step(dt)
        camera._setupCameraViewProvider(
            Math.Vector3(turn.x + shaken[0] + imp_ypr[0], turn.y + shaken[1] + imp_ypr[1], turn.z + shaken[2] + imp_ypr[2]),
            Math.Vector3(camera._position.x + imp_pos[0], camera._position.y + imp_pos[1], camera._position.z + imp_pos[2]))

    def _sync_max_fx(self):
        _safely('max effects', lambda: self.effects.max_quality(bool(self.free and settings['max_fx'])))

    def on_shot(self, veh_id, pos, direction, caliber):
        if not self.free or settings['impact'] <= 0.01 or not _host._is_replay_playing():
            return
        cam = self.camera()
        if cam is None or not hasattr(cam, '_position'):
            return
        cpos = (float(cam._position.x), float(cam._position.y), float(cam._position.z))
        dist = motion.length(cpos, pos)
        mounted = self.tank.mode in ('Ride', 'Cupola') and self.tank.number == veh_id
        scale = ((max(20.0, float(caliber)) / 100.0) ** 1.25) * settings['impact']
        if mounted or dist < 8.0:
            dx, dy, dz = direction
            self.impulse.kick((-dx * 0.9 * scale, -dy * 0.9 * scale + 0.2 * scale, -dz * 0.9 * scale),
                              (0.02 * scale, -0.14 * scale, 0.04 * scale), delay=0.0, omega=22.0, zeta=0.38)
        elif dist < 160.0:
            falloff = 1.0 / (1.0 + (dist / 16.0) ** 1.5)
            delay = 0.0 if dist < 12.0 else min(0.55, dist / 343.0)
            rx, ry, rz = ((cpos[i] - pos[i]) / max(0.5, dist) for i in range(3))
            amp = scale * falloff
            self.impulse.kick((rx * 1.1 * amp, ry * 0.6 * amp + 0.15 * amp, rz * 1.1 * amp),
                              (0.04 * amp, -0.09 * amp, 0.06 * amp), delay=delay, omega=18.0, zeta=0.42)

    def on_hit(self, veh_id, pos, direction, caliber):
        self._blast_impulse(veh_id, pos, caliber, 1.1)

    def on_explosion(self, veh_id, pos, caliber):
        self._blast_impulse(veh_id, pos, caliber, 1.35)

    def _blast_impulse(self, veh_id, pos, caliber, mult):
        if not self.free or settings['impact'] <= 0.01 or not _host._is_replay_playing():
            return
        cam = self.camera()
        if cam is None or not hasattr(cam, '_position'):
            return
        cpos = (float(cam._position.x), float(cam._position.y), float(cam._position.z))
        dist = motion.length(cpos, pos)
        mounted = self.tank.mode in ('Ride', 'Cupola') and self.tank.number == veh_id
        scale = ((max(20.0, float(caliber)) / 100.0) ** 1.1) * settings['impact'] * mult
        if mounted or dist < 8.0:
            self.impulse.kick((0.0, 0.35 * scale, 0.0),
                              (0.06 * scale, -0.12 * scale, 0.16 * scale), delay=0.0, omega=24.0, zeta=0.35)
        elif dist < 140.0:
            falloff = 1.0 / (1.0 + (dist / 14.0) ** 1.5)
            delay = 0.0 if dist < 12.0 else min(0.50, dist / 343.0)
            rx, ry, rz = ((cpos[i] - pos[i]) / max(0.5, dist) for i in range(3))
            amp = scale * falloff
            self.impulse.kick((rx * 1.2 * amp, ry * 0.7 * amp + 0.2 * amp, rz * 1.2 * amp),
                              (0.05 * amp, -0.10 * amp, 0.11 * amp), delay=delay, omega=20.0, zeta=0.38)

    def camera(self):
        return _host._get_video_camera(_host._get_input_handler())

    def lock_on(self):
        camera = self.camera()
        try:
            self.tank.lock(camera._position, motion.forward(camera._ypr.x, camera._ypr.y))
        except LookupError:
            _host._notify('WOT G.I.M: point the camera at a tank first')
            return
        _host._notify('WOT G.I.M: ' + ('locked on to %s' % self.tank.name() if self.tank.mode else 'lock released'))
        if self.window is not None:
            self.open_window()

    def pick(self, x, y):
        found = hit(x, y)
        if found is not None and found[1] is not None:
            self.tank.choose(found[1].id)
            self.open_window()

    # --- flying along a path ---

    def hidden(self):
        """Nothing of ours is on the screen while recording, except the bars."""
        return self.film.active and self.film.recording

    def flight_changed(self):
        if self.hidden():
            self.reopen = self.reopen or self.window is not None
            self.hold_cursor(False)
            self.close_window()
            if self.launcher is not None:
                self.launcher.show(False)
            _host._set_hud_visible(False)
        elif not self.film.active:
            self.show_countdown('')
            if self.look['hud']:
                _host._set_hud_visible(True)
            if self.awake and self.reopen:
                self.toggle_window()
        self.draw_frame()

    def show_countdown(self, text):
        if self.count is None:
            if not text:
                return
            self.count = ui.Panel(GUI.screenResolution())
            ui.Label(self.count, self.count.screen.width / self.count.screen.scale / 2.0, 420, text, style='big', side='CENTER')
        self.count.parts[0].set(text)

    def fly(self, recording):
        if self.film.active:
            self.film.stop()
        else:
            self.film.play(recording)

    def change_path(self, action):
        """Any change to the path, then the list again."""
        if self.film.active:
            self.film.stop()
        action()
        if self.window is not None:
            self.open_window()

    def add_point(self):
        if not _host._in_video_mode():
            _host._notify('WOT G.I.M: open the free camera first (F3)')
            return
        self.change_path(self.film.add)
        _host._notify('WOT G.I.M: point %d of %d saved' % (self.film.selected + 1, len(self.film.points)))

    # --- window ---

    def toggle_window(self):
        if self.window is None:
            self.open_window()
        else:
            self.close_window()
        self.reopen = False

    def close_window(self):
        window, self.window = self.window, None
        if window is not None:
            settings['x'], settings['y'] = window.x, window.y
            window.close()
            _host._write_json(_file('studio.json'), settings)

    def open_window(self, tab=None):
        self.close_window()
        if tab is not None:
            settings['tab'] = tab
        build = {'Time': self.time_tab, 'Look': self.look_tab}
        if self.free:
            build.update(Camera=self.camera_tab, Path=self.path_tab, Tank=self.tank_tab)
        tab = settings['tab'] if settings['tab'] in build else 'Time'
        self.window = window = ui.Panel(GUI.screenResolution(), settings['x'], settings['y'], WIDTH, 100.0)
        try:
            back = ui.Box(window, 0, 0, WIDTH, 100, 'back', 0.09)
            ui.Title(window, WIDTH, 46, 'CAMERA STUDIO')
            ui.Button(window, WIDTH - 44, 4, 38, 'x', self.close_window)
            tabs = [(name, lambda name=name: self.open_window(name), lambda name=name: tab == name)
                    for name in ('Camera', 'Path', 'Tank', 'Time', 'Look') if name in build]
            if not self.free:
                tabs.append(('Free cam', self.free_camera, None))
            self.buttons(window, 18.0, 60.0, WIDTH - 36, tabs)
            window.height = build[tab](window, 18.0, 116.0, WIDTH - 36) + 18.0
            back.move(0, 0, WIDTH, window.height)
            window.move(window.x, window.y)
        except Exception:
            self.window = None
            window.close()
            raise

    def free_camera(self):
        _safely('free camera', _host._toggle_free_camera)

    def slider(self, window, x, y, width, name, action, read, show, on_release=False):
        ui.Slider(window, x, y, width, name, lambda value: _safely(name, lambda: action(value)), read, show, on_release)
        return y + ui.Slider.HEIGHT + 4

    def buttons(self, window, x, y, width, buttons):
        each = (width - 8.0 * (len(buttons) - 1)) / len(buttons)
        for i, (text, action, read) in enumerate(buttons):
            ui.Button(window, x + i * (each + 8), y, each, text,
                      lambda text=text, action=action: _safely(text, action), read)
        return y + 46

    def camera_tab(self, window, x, y, width):
        def percent(value):
            return '%d%%' % round(value * 100)

        def keep(name):
            return lambda value: settings.__setitem__(name, value)

        camera = self.camera

        def flying():
            return min(FLYING[1], max(FLYING[0], float(camera()._movementSensor.sensitivity)))

        def zoom():
            wanted = _host._desired_video_fov
            return float(BigWorld.projection().fov if wanted is None else wanted)

        def set_zoom(value):
            _host._desired_video_fov = motion.from_scale(1.0 - value, (_host._FOV_MIN, _host._FOV_MAX))

        def roll(value):
            angle = 0.0 if abs(value - 0.5) < 0.015 else math.radians(90.0 * (value - 0.5))
            turn = camera()._ypr
            _host._apply_vc_ypr_and_view(camera(), Math.Vector3(float(turn.x), float(turn.y), angle))

        y = self.slider(window, x, y, width, 'Mouse speed', lambda value: keep('mouse')(max(0.02, value * 1.5)),
                        lambda: settings['mouse'] / 1.5, lambda _: percent(settings['mouse']))
        y = self.slider(window, x, y, width, 'Flying speed',
                        lambda value: setattr(camera()._movementSensor, 'sensitivity', motion.from_scale(value, FLYING)),
                        lambda: motion.on_scale(flying(), FLYING), lambda _: '%.1f' % flying())
        y = self.slider(window, x, y, width, 'Smooth movement', keep('smooth'), lambda: settings['smooth'], percent)
        y = self.slider(window, x, y, width, 'Hand-held shake', keep('shake'), lambda: settings['shake'], percent)
        y = self.slider(window, x, y, width, 'Shot & hit reaction', lambda value: keep('impact')(value * 2.0),
                        lambda: settings['impact'] / 2.0, lambda _: percent(settings['impact']))
        y = self.slider(window, x, y, width, 'Zoom', set_zoom,
                        lambda: 1.0 - motion.on_scale(zoom(), (_host._FOV_MIN, _host._FOV_MAX)),
                        lambda _: '%d deg' % round(math.degrees(zoom())))
        y = self.slider(window, x, y, width, 'Tilt', roll, lambda: 0.5 + math.degrees(camera()._ypr.z) / 90.0,
                        lambda _: '%d deg' % round(math.degrees(camera()._ypr.z)))

        def toggle_max_fx():
            settings['max_fx'] = not settings['max_fx']
            _host._write_json(_file('studio.json'), settings)
            self._sync_max_fx()

        y = self.buttons(window, x, y + 4, width, (
            ('Max effects (no AA)', toggle_max_fx, lambda: settings['max_fx']),))
        return self.buttons(window, x, y, width, (
            ('Normal zoom', _host._reset_video_fov, None), ('Level', _host._reset_video_roll, None),
            ('Leave', self.free_camera, None))) - 8

    def path_tab(self, window, x, y, width):
        film, entry = self.film, self.film.path
        points, selected = film.points, film.selected

        def change(action):
            return lambda: _safely('path', lambda: self.change_path(action))

        def keep(where, name, change_value=lambda value: value):
            def action(value):
                where[name] = change_value(value)
                film.changed = True
            return action

        def toggle_soft():
            entry['soft'] = not entry['soft']
            film.save()

        ui.Button(window, x, y, 38, '<', change(lambda: film.switch(-1)))
        ui.Label(window, x + 50, y + 19, 'Path %d of %d' % (film.current + 1, len(film.paths)))
        ui.Button(window, x + 188, y, 38, '>', change(lambda: film.switch(1)))
        ui.Button(window, x + 244, y, 84, 'New', change(film.start_new))
        ui.Button(window, x + 336, y, 128, 'Delete all', change(film.remove_path))
        y += 50
        if not points:
            ui.Label(window, x, y + 14, 'Fly to a good view and press F5.', ui.MUTED)
            ui.Label(window, x, y + 42, 'Later in the replay, do it again.', ui.MUTED)
            ui.Label(window, x, y + 70, 'Two points while paused: time stands still.', ui.MUTED)
            y = self.buttons(window, x, y + 94, width, (('Add point  F5', self.add_point, None),))
            if not self.tank.number:
                return y - 8
            return self.buttons(window, x, y, width, ((
                'Move with the chosen tank', change(lambda: film.follow_tank(self.tank.number)), lambda: entry.get('tank')),)) - 8
        if entry.get('tank'):
            ui.Label(window, x, y + 8, 'Moves with ' + self.tank.name(entry['tank']), ui.MUTED)
            y += 28
        top = max(0, min(selected - ROWS // 2, len(points) - ROWS))
        for i in range(top, min(len(points), top + ROWS)):
            point = points[i]
            stands = 'still %.1f s' % point['freeze'] if frozen(points, i) else '%.2fx' % point['speed']
            ui.Row(window, x, y, width, ((10, '%d' % (i + 1)), (48, motion.clock(point['time'])),
                                         (166, '%d deg' % round(math.degrees(point['fov']))), (270, stands)),
                   change(lambda i=i: film.show(i)), lambda i=i: film.selected == i)
            y += ui.Row.HEIGHT
        y = self.buttons(window, x, y + 8, width, (
            ('Add  F5', self.add_point, None), ('Replace', change(film.update), None), ('Delete', change(film.remove), None),
            ('Go to', film.jump, None)))
        point = film.point
        if frozen(points, selected):
            y = self.slider(window, x, y + 6, width, 'Time stands still for', keep(point, 'freeze', lambda value: 0.5 + 14.5 * value),
                            lambda: (point['freeze'] - 0.5) / 14.5, lambda _: '%.1f s' % point['freeze'])
        else:
            y = self.slider(window, x, y + 6, width, 'Speed from point %d' % (selected + 1),
                            keep(point, 'speed', lambda value: motion.from_scale(value, SPEEDS)),
                            lambda: motion.on_scale(min(SPEEDS[1], max(SPEEDS[0], point['speed'])), SPEEDS),
                            lambda _: '%.2fx' % point['speed'])
        y = self.slider(window, x, y, width, 'Curve', keep(entry, 'curve'), lambda: entry['curve'],
                        lambda value: 'straight' if value < 0.005 else '%d%%' % round(value * 100))
        y = self.buttons(window, x, y, width, (('Soft start and stop', toggle_soft, lambda: entry['soft']),))
        return self.buttons(window, x, y, width, (
            ('Play  F6', lambda: self.fly(False), lambda: film.active), ('Record  F7', lambda: self.fly(True), None))) - 8

    def tank_tab(self, window, x, y, width):
        tank = self.tank

        def again(action):
            def run():
                action()
                self.open_window()
            return lambda: _safely('tank', run)

        def mode(name, text):
            return text, again(lambda: tank.set_mode(name)), lambda: tank.mode == name

        def keep(name, change_value=lambda value: value):
            return lambda value: setattr(tank, name, change_value(value))

        def flip(name):
            return lambda: setattr(tank, name, not getattr(tank, name))

        def spin(value):
            degrees = 120.0 * (value - 0.5)
            return 0.0 if abs(degrees) < 2.0 else math.radians(degrees)

        ui.Button(window, x, y, 38, '<', again(lambda: tank.step(-1)))
        ui.Label(window, x + 50, y + 19, tank.name()[:28])
        ui.Button(window, x + width - 118, y, 38, '>', again(lambda: tank.step(1)))
        ui.Button(window, x + width - 72, y, 72, 'Mine', again(lambda: tank.choose(BigWorld.player().playerVehicleID)))
        ui.Label(window, x, y + 58, 'Or click a tank in the replay.', ui.MUTED)
        y = self.buttons(window, x, y + 82, width, (
            mode('Look', 'Lock on  T'), mode('Orbit', 'Circle'), mode('Ride', 'Attach'), mode('Cupola', 'Cupola')))
        if tank.mode == 'Cupola':
            ui.Label(window, x, y + 8, 'Cupola on %s' % tank.cupola_part, ui.MUTED)
            y = self.slider(window, x, y + 26, width, 'Eye height',
                            keep('cupola_height', lambda value: -0.4 + 1.2 * value),
                            lambda: (tank.cupola_height + 0.4) / 1.2, lambda _: '%+.2f m' % tank.cupola_height)
            return self.buttons(window, x, y, width, (
                ('Keep the horizon level', flip('level'), lambda: tank.level),
                ('Face forward', lambda: tank.reset_cupola_view(self.camera()), None))) - 8
        if tank.mode == 'Ride':
            def part(name):
                return name, again(lambda: (setattr(tank, 'part', name), tank.start())), lambda: tank.part == name
            y = self.buttons(window, x, y, width, [part(name) for name in PARTS])
            return self.buttons(window, x, y, width, (('Keep the horizon level', flip('level'), lambda: tank.level),)) - 8
        if not tank.mode:
            return y - 8
        y += 6
        if tank.mode == 'Orbit':
            y = self.slider(window, x, y, width, 'Distance', keep('distance', lambda value: motion.from_scale(value, (NEAR, FAR))),
                            lambda: motion.on_scale(tank.distance, (NEAR, FAR)), lambda _: '%.1f m' % tank.distance)
            y = self.slider(window, x, y, width, 'Turning', keep('spin', spin), lambda: math.degrees(tank.spin) / 120.0 + 0.5,
                            lambda _: '%d deg/s' % round(math.degrees(tank.spin)))
        y = self.slider(window, x, y, width, 'Aim height', keep('height', lambda value: 4.0 * value),
                        lambda: tank.height / 4.0, lambda _: '%.1f m' % tank.height)
        y = self.slider(window, x, y, width, 'Softness', keep('soft'), lambda: tank.soft, lambda value: '%d%%' % round(value * 100))
        if tank.mode == 'Orbit':
            return self.buttons(window, x, y, width, (('Turn with the tank', flip('with_tank'), lambda: tank.with_tank),)) - 8
        return y - 8

    def time_tab(self, window, x, y, width):
        clock = self.time

        def drag(value):
            speed = motion.from_scale(value, SPEEDS)
            clock.go(1.0 if 0.93 < speed < 1.07 else speed, False)

        def speed():
            return min(SPEEDS[1], max(SPEEDS[0], clock.speed()))

        def preset(value):
            return ('%gx' % value, lambda: clock.go(value, settings['ramp']),
                    lambda: not clock.paused() and abs((clock.target or clock.speed()) - value) < 0.005)

        def hop(seconds):
            return '%+d s' % seconds, lambda: clock.jump(clock.now() + seconds), None

        y = self.slider(window, x, y, width, 'Speed', drag, lambda: motion.on_scale(speed(), SPEEDS),
                        lambda _: 'paused' if clock.paused() else '%.2fx' % clock.speed())
        y = self.buttons(window, x, y, width, [preset(value) for value in (0.1, 0.25, 0.5, 1.0, 2.0)])
        y = self.buttons(window, x, y, width, (
            ('Pause', lambda: clock.pause(not clock.paused()), clock.paused),
            ('Smooth changes', lambda: settings.__setitem__('ramp', not settings['ramp']), lambda: settings['ramp'])))
        y = self.slider(window, x, y + 8, width, 'Position', lambda value: clock.jump(value * clock.end()),
                        lambda: clock.now() / max(1.0, clock.end()),
                        lambda value: '%s / %s' % (motion.clock(value * clock.end()), motion.clock(clock.end())), True)
        return self.buttons(window, x, y, width, [hop(seconds) for seconds in (-10, -3, 3, 10)]) - 8

    def look_tab(self, window, x, y, width):
        look = self.look

        def percent(value):
            return '%d%%' % round(value * 100)

        def blur(**changes):
            look.update(changes)
            self.effects.blur_background(look['blur'], look['focus'], look['strength'], look['blur_mode'], look['half_depth'])

        def vignette(value):
            look['vignette'] = value
            self.effects.vignette(value)

        def colour(name, value):
            look[name] = 1.0 if abs(value - 0.5) < 0.015 else value * 2.0
            self.effects.colour(name, look[name])

        def frame(**changes):
            look.update(changes)
            self.draw_frame()

        def bars(name):
            return name, lambda: frame(bars='' if look['bars'] == name else name), lambda: look['bars'] == name

        def focus_on(name, text):
            return text, lambda: blur(auto='' if look['auto'] == name else name), lambda: look['auto'] == name

        def blur_mode(name, text):
            return text, lambda: blur(blur_mode=name), lambda: look['blur_mode'] == name

        y = self.buttons(window, x, y, width, (
            ('Blur', lambda: blur(blur=not look['blur']), lambda: look['blur']),
            focus_on('Centre', 'On centre'), focus_on('Tank', 'On tank')))
        y = self.buttons(window, x, y, width, (
            blur_mode('Both', 'Both'), blur_mode('Far', 'Far only'), blur_mode('Near', 'Near only')))
        y = self.slider(window, x, y + 4, width, 'Focus',
                        lambda value: blur(auto='', half_depth=0.0, focus=motion.from_scale(value, FOCUS)),
                        lambda: motion.on_scale(look['focus'], FOCUS), lambda _: '%.1f m' % look['focus'])
        y = self.slider(window, x, y, width, 'Blur strength', lambda value: blur(strength=value), lambda: look['strength'], percent)
        y = self.slider(window, x, y, width, 'Dark edges', vignette, lambda: look['vignette'], percent)
        for name in COLOUR:
            y = self.slider(window, x, y, width, name, lambda value, name=name: colour(name, value),
                            lambda name=name: look[name] / 2.0, lambda _, name=name: percent(look[name]))
        y = self.buttons(window, x, y + 4, width, [bars(name) for name in ('2.39:1', '1:1', '9:16')])
        return self.buttons(window, x, y, width, (
            ('Grid', lambda: frame(grid=not look['grid']), lambda: look['grid']),
            ('Hide HUD', lambda: self.show_hud(not look['hud']), lambda: not look['hud']),
            ('Reset look', self.reset_look, None))) - 8

    # --- film look ---

    def focus_ahead(self, dt):
        half_depth = 0.0
        if self.look['auto'] == 'Tank':
            bounds = self.tank.focus_bounds()
            if bounds is None:
                return  # out of sight: stay where the focus was
            far, half_depth = bounds
        else:
            ahead = hit()
            far = FOCUS[1] if ahead is None else ahead[0]
        wanted = min(FOCUS[1], max(FOCUS[0], far))
        focus = motion.ease(self.look['focus'], wanted, 0.2, dt)
        if focus != self.look['focus'] or abs(half_depth - self.look['half_depth']) > 0.05:
            self.look['focus'] = focus
            self.look['half_depth'] = half_depth
            self.effects.blur_background(True, focus, self.look['strength'], self.look['blur_mode'], half_depth)

    def set_focus(self, focus):
        if abs(focus / self.look['focus'] - 1.0) > 0.002:
            self.look['focus'] = focus
            self.effects.blur_background(True, focus, self.look['strength'], self.look['blur_mode'], 0.0)

    def show_hud(self, visible):
        if self.look['hud'] != visible:
            self.look['hud'] = visible
            _host._set_hud_visible(visible)

    def reset_look(self):
        self.look.update(blur=False, blur_mode='Both', auto='Centre', half_depth=0.0, strength=0.5, vignette=0.0,
                         bars='', grid=False, **dict((name, 1.0) for name in COLOUR))
        self.effects.restore(('blur', 'vignette') + COLOUR)
        self.show_hud(True)
        self.draw_frame()

    def draw_frame(self):
        """Black bars and the grid of thirds, inside the part that stays visible."""
        if self.frame is not None:
            self.frame.close()
        self.frame = frame = ui.Panel(GUI.screenResolution())
        wide, high = frame.screen.width / frame.screen.scale, ui.LINES
        shape = {'2.39:1': 2.39, '1:1': 1.0, '9:16': 9.0 / 16.0}.get(self.look['bars'], wide / high)
        picture = min(wide, high * shape), min(high, wide / shape)
        side, top = (wide - picture[0]) / 2.0, (high - picture[1]) / 2.0
        if top > 1:
            ui.Box(frame, 0, 0, wide, top, 'black', 0.095)
            ui.Box(frame, 0, high - top, wide, top, 'black', 0.095)
        if side > 1:
            ui.Box(frame, 0, 0, side, high, 'black', 0.095)
            ui.Box(frame, wide - side, 0, side, high, 'black', 0.095)
        if self.look['grid'] and not self.hidden():
            for third in (1, 2):
                ui.Box(frame, side + picture[0] * third / 3.0 - 1, top, 2, picture[1], 'grid', 0.094)
                ui.Box(frame, side, top + picture[1] * third / 3.0 - 1, picture[0], 2, 'grid', 0.094)
