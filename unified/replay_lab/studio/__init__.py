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
from .effects import COLOUR, Effects, Time, distance_ahead

# Saved in studio.json. The film look is not: every replay starts clean.
settings = {'mouse': 0.5, 'smooth': 0.0, 'shake': 0.0, 'x': 60.0, 'y': 190.0, 'tab': 'Camera', 'ramp': True}

_host = None
_studio = None
_broken = False  # after a crash the replay goes on alone, until the next one
_clock = getattr(time, 'clock', None) or time.time

SPEEDS = (0.05, 4.0)
FLYING = (0.5, 60.0)
FOCUS = (2.0, 200.0)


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
    return key == Keys.KEY_F4


def zoom_delay():
    return motion.LONGEST_GLIDE * 0.5 * settings['smooth']


def steady(camera, before, dt):
    """After the game moved the camera: spread the movement out, and add the hand-held shake."""
    if _studio is not None and before[0] is not None:
        _safely('camera movement', lambda: _studio.steady(camera, before, dt))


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


class _Studio(object):
    def __init__(self):
        self.awake, self.our_cursor, self.reopen, self.free = False, False, False, False
        self.launcher = self.window = self.frame = None
        self.effects, self.time, self.glide = Effects(), Time(), motion.Glide()
        self.last = _clock()
        self.look = dict(blur=False, auto=True, focus=15.0, strength=0.5, vignette=0.0, bars='', grid=False, hud=True,
                         **dict((name, 1.0) for name in COLOUR))

    # --- life ---

    def start(self):
        self.awake, self.last, self.free = True, _clock(), _host._in_video_mode()
        self.launcher = ui.Panel(GUI.screenResolution(), 60.0, 130.0, 130.0, 40.0)
        ui.Button(self.launcher, 0, 0, 130, 'Studio', self.toggle_window, lambda: self.window is not None, 40)
        self.draw_frame()
        if self.reopen:
            self.toggle_window()
        self.tick()

    def rest(self):
        """Everything off the screen, but the film look stays."""
        self.reopen, self.awake = self.window is not None, False
        self.hold_cursor(False)
        self.close_window()
        for panel in (self.launcher, self.frame):
            if panel is not None:
                panel.close()
        self.launcher = self.frame = None

    def end(self):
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
        if self.free != _host._in_video_mode():
            self.free = not self.free
            self.glide = motion.Glide()
            if self.window is not None:
                self.open_window()
        self.mouse()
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
        if settings['smooth'] < 0.01 and strength == 0.0 and not any(self.glide.left):
            return
        (old_place, old_turn), place, turn = before, camera._position, camera._ypr
        moved = self.glide.step(
            [place.x - old_place.x, place.y - old_place.y, place.z - old_place.z,
             motion.wrap(turn.x - old_turn.x), turn.y - old_turn.y, motion.wrap(turn.z - old_turn.z)], settings['smooth'], dt)
        camera._position = Math.Vector3(old_place.x + moved[0], old_place.y + moved[1], old_place.z + moved[2])
        limit = _host._PITCH_LIMIT
        yaw, pitch, roll = old_turn.x + moved[3], max(-limit, min(limit, old_turn.y + moved[4])), old_turn.z + moved[5]
        camera._ypr = Math.Vector3(motion.wrap(yaw), pitch, motion.wrap(roll))
        shaken = motion.shake(_clock(), strength)
        camera._setupCameraViewProvider(Math.Vector3(yaw + shaken[0], pitch + shaken[1], roll + shaken[2]), camera._position)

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
            build['Camera'] = self.camera_tab
        tab = settings['tab'] if settings['tab'] in build else 'Time'
        self.window = window = ui.Panel(GUI.screenResolution(), settings['x'], settings['y'], 460.0, 100.0)
        try:
            back = ui.Box(window, 0, 0, 460, 100, 'back', 0.09)
            ui.Title(window, 460, 46, 'CAMERA STUDIO')
            ui.Button(window, 460 - 44, 4, 38, 'x', self.close_window)
            for i, name in enumerate(('Camera', 'Time', 'Look')):
                if name in build:
                    ui.Button(window, 18 + i * 144, 60, 136, name, lambda name=name: self.open_window(name),
                              lambda name=name: tab == name)
                else:
                    ui.Button(window, 18 + i * 144, 60, 136, 'Free cam', self.free_camera)
            window.height = build[tab](window, 18.0, 116.0, 424.0) + 18.0
            back.move(0, 0, 460, window.height)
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

        def camera():
            return _host._get_video_camera(_host._get_input_handler())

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
        y = self.slider(window, x, y, width, 'Zoom', set_zoom,
                        lambda: 1.0 - motion.on_scale(zoom(), (_host._FOV_MIN, _host._FOV_MAX)),
                        lambda _: '%d deg' % round(math.degrees(zoom())))
        y = self.slider(window, x, y, width, 'Tilt', roll, lambda: 0.5 + math.degrees(camera()._ypr.z) / 90.0,
                        lambda _: '%d deg' % round(math.degrees(camera()._ypr.z)))
        return self.buttons(window, x, y + 4, width, (
            ('Normal zoom', _host._reset_video_fov, None), ('Level', _host._reset_video_roll, None),
            ('Leave', self.free_camera, None))) - 8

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
            self.effects.blur_background(look['blur'], look['focus'], look['strength'])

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

        y = self.buttons(window, x, y, width, (
            ('Blur background', lambda: blur(blur=not look['blur']), lambda: look['blur']),
            ('Focus on centre', lambda: blur(auto=not look['auto']), lambda: look['auto'])))
        y = self.slider(window, x, y + 6, width, 'Focus', lambda value: blur(auto=False, focus=motion.from_scale(value, FOCUS)),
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
        distance = distance_ahead()
        wanted = FOCUS[1] if distance is None else min(FOCUS[1], max(FOCUS[0], distance))
        focus = motion.ease(self.look['focus'], wanted, 0.2, dt)
        if focus != self.look['focus']:
            self.look['focus'] = focus
            self.effects.blur_background(True, focus, self.look['strength'])

    def show_hud(self, visible):
        if self.look['hud'] != visible:
            self.look['hud'] = visible
            _host._set_hud_visible(visible)

    def reset_look(self):
        self.look.update(blur=False, auto=True, strength=0.5, vignette=0.0, bars='', grid=False,
                         **dict((name, 1.0) for name in COLOUR))
        self.effects.restore()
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
        if self.look['grid']:
            for third in (1, 2):
                ui.Box(frame, side + picture[0] * third / 3.0 - 1, top, 2, picture[1], 'grid', 0.094)
                ui.Box(frame, side, top + picture[1] * third / 3.0 - 1, picture[0], 2, 'grid', 0.094)
