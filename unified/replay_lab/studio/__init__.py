# -*- coding: utf-8 -*-
"""Camera studio for replays. For now a test page: it finds out what the engine allows.

mod_wotgim_replay_cam.py owns every hook and hands itself over in init(). Results also go to
studio_test.log in the Replay Lab folder."""

import os
import time
import traceback

import BattleReplay
import BigWorld
import GUI
import Keys
from gui import GUI_CTRL_MODE_FLAG

from . import panel as ui
from .effects import Effects

_host = None
_launcher = None  # the small button, while the free camera runs
_page = None
_spot = (60.0, 190.0)  # where the window was last
_our_cursor = False
_clock = getattr(time, 'clock', None) or time.time


def init(host):
    global _host
    _host = host


def is_open():
    return _page is not None


def wake():
    """Called on every frame of the free camera."""
    global _launcher
    if _launcher is None:
        try:
            _launcher = _Launcher()
        except Exception:
            _launcher = False  # once is enough: F4 still works
            _log('no button:\n' + traceback.format_exc())
        _tick()


def sleep():
    """The free camera or the replay ended."""
    global _launcher
    launcher, _launcher = _launcher, None
    close()
    _hold_cursor(False)
    if launcher:
        launcher.panel.close()


def close():
    global _page, _spot
    page, _page = _page, None
    if page is not None:
        _spot = page.panel.x, page.panel.y
        page.close()


def _hold_cursor(on):
    """Ctrl shows the cursor in a replay. Do it ourselves if the game doesn't in the free camera."""
    global _our_cursor
    if _our_cursor != on:
        _our_cursor = on
        player = BigWorld.player()
        if player is not None:
            player.setForcedGuiControlMode(GUI_CTRL_MODE_FLAG.CURSOR_ATTACHED | GUI_CTRL_MODE_FLAG.CURSOR_VISIBLE if on
                                           else GUI_CTRL_MODE_FLAG.CURSOR_DETACHED)
            _log('cursor %s by us' % ('shown' if on else 'hidden'))


def _tick():
    global _launcher
    try:
        _follow()
    except Exception:
        _log('stopped:\n' + traceback.format_exc())
        sleep()
        _launcher = False  # or wake() would start it again on every frame


def _follow():
    if _launcher is None:
        return
    if not _host._in_video_mode():
        sleep()
        return
    ctrl = bool(BigWorld.isKeyDown(Keys.KEY_LCONTROL) or BigWorld.isKeyDown(Keys.KEY_RCONTROL))
    if ctrl and not BigWorld.player().isForcedGuiControlMode():
        _hold_cursor(True)
    elif not ctrl:
        _hold_cursor(False)
    cursor = bool(BigWorld.player().isForcedGuiControlMode())
    position = GUI.mcursor().position
    down = bool(BigWorld.isKeyDown(Keys.KEY_LEFTMOUSE))
    if _launcher:
        _launcher.panel.show(cursor)
    covered = _page is not None and _page.panel.under(position[0], position[1])
    for owner in (_launcher, _page):
        if owner:
            if cursor and not (covered and owner is _launcher):
                owner.panel.tick(position[0], position[1], down)
            else:
                owner.panel.release()
    if _page is not None:
        _page.measure()
    _host._schedule_cb(0.0, _tick)


def on_key(is_down, key, is_repeat):
    """True when the key is ours and the game should not see it."""
    if is_down and not is_repeat:
        if key == Keys.KEY_F4:
            toggle()
        for name in ('F5', 'F6', 'F7'):
            if _page is not None and key == getattr(Keys, 'KEY_' + name):
                _page.say('%s works' % name)
    return key in (Keys.KEY_F4, Keys.KEY_F5, Keys.KEY_F6, Keys.KEY_F7)


def toggle():
    global _page
    if _page is not None:
        close()
        return
    if not _host._in_video_mode():
        _host._toggle_free_camera()
    if not _host._in_video_mode():
        return
    wake()
    try:
        _page = _TestPage()
    except Exception:
        _log('could not open:\n' + traceback.format_exc())
        _host._notify('WOT G.I.M: the studio window could not open. See studio_test.log')


def _log(text):
    try:
        folder = _host._replay_lab_dir()
        _host._ensure_dir(folder)
        with open(os.path.join(folder, 'studio_test.log'), 'ab') as out:
            out.write(('%s  %s\n' % (time.strftime('%H:%M:%S'), text)).encode('utf-8'))
    except Exception:
        pass


def _names(thing, parts=('',)):
    return ', '.join(name for name in dir(thing) if any(part in name.lower() for part in parts))


class _Launcher(object):
    def __init__(self):
        self.panel = ui.Panel(GUI.screenResolution(), 60.0, 130.0)
        try:
            ui.Button(self.panel, 0, 0, 130, 'Studio', toggle)
        except Exception:
            self.panel.close()
            raise


class _TestPage(object):
    WIDTH, HEIGHT = 640, 850

    def __init__(self):
        self.effects = Effects()
        self.focus, self.steps, self.last = 15.0, None, None
        size = GUI.screenResolution()
        self.panel = ui.Panel(size, _spot[0], _spot[1], self.WIDTH, self.HEIGHT)
        self.bars = ui.Panel(size)
        try:
            self._build()
            self.panel.move(self.panel.x, self.panel.y)
        except Exception:
            self.panel.close()
            raise
        self._record(size)

    def _build(self):
        ui.Box(self.panel, 0, 0, self.WIDTH, self.HEIGHT, ui.BACK, 0.09)
        ui.Title(self.panel, self.WIDTH, 48, 'CAMERA STUDIO: TEST')
        x, y, width = 24, 112, self.WIDTH - 48
        ui.Label(self.panel, x, 80, 'Hold Ctrl for the mouse. Drag the title to move.', ui.MUTED)
        self.buttons = {}
        half = (width - 12) / 2.0
        rows = (('Blurred background', self._blur), ('Motion blur A', self._motion_a), ('Motion blur B', self._motion_b), ('Vignette', self._vignette),
                ('Grey colours', self._grey), ('Black bars', self._black_bars), ('Hide game HUD', self._hud),
                ('Speed 0.15x', self._slow), ('Pause', self._pause))
        for i, (text, action) in enumerate(rows):
            self.buttons[text] = ui.Button(self.panel, x + (i % 2) * (half + 12), y + (i // 2) * 56, half, text,
                                           self._safely(text, action))
        y += 5 * 56 + 20
        self.focus_label = ui.Label(self.panel, x, y, '', ui.TEXT)
        self.slider = ui.Slider(self.panel, x, y + 16, width, 0.3, self._safely('Focus slider', self._focus))
        self._show_focus()
        y += 96
        for font in ('default_medium.font', 'verdana_medium.font', 'system_large.font', 'verdana_small.font'):
            ui.Label(self.panel, x, y, 'Text 0123456789 02:14.5  (%s)' % font.split('.')[0], font=font)
            y += 36
        self.status = ui.Label(self.panel, x, y + 24, 'Try each button, then close with F4.', ui.MUTED)

    def _record(self, size):
        label = self.focus_label.piece
        replay = BattleReplay.g_replayCtrl
        _log('---- opened, screen %s' % (size,))
        for text in ('text size %s x %s' % (label.width, label.height), 'GUI: ' + _names(GUI),
                     'text: ' + _names(label),
                     'BigWorld: ' + _names(BigWorld, ('blur', 'dof', 'vignette', 'color', 'colour', 'timescale', 'exposure')),
                     'render settings: ' + _names(BigWorld.WGRenderSettings()),
                     'replay: ' + _names(replay._BattleReplay__replayCtrl)):
            _log(text)

    def _safely(self, name, action):
        def run(value=None):
            try:
                action(value)
            except Exception:
                _log('%s failed:\n%s' % (name, traceback.format_exc()))
                self.say('%s failed. Written to the log.' % name)
        return run

    def say(self, text):
        self.status.set(text, ui.TEXT)
        _log(text)

    def _flip(self, name):
        button = self.buttons[name]
        button.on = not button.on
        self.say('%s: %s' % (name, 'on' if button.on else 'off'))
        return button.on

    def _blur(self, _):
        self.effects.blur_background(self._flip('Blurred background'), self.focus)

    def _focus(self, value):
        self.focus = 2.0 + 98.0 * value * value
        self._show_focus()
        if self.buttons['Blurred background'].on:
            self.effects.blur_background(True, self.focus)

    def _show_focus(self):
        self.focus_label.set('Sharp at %.1f m' % self.focus)

    def _motion_a(self, _):
        self.effects.motion_blur(1.0 if self._flip('Motion blur A') else None)

    def _motion_b(self, _):
        self.effects.motion_blur(1.0 if self._flip('Motion blur B') else None, switch=True)

    def _vignette(self, _):
        self.effects.vignette(0.5 if self._flip('Vignette') else 0.0)

    def _grey(self, _):
        self.effects.saturation(0.0 if self._flip('Grey colours') else 1.0)

    def _black_bars(self, _):
        if self._flip('Black bars'):
            screen = self.bars.screen
            width = screen.width / screen.scale
            height = (ui.LINES - width / 2.39) / 2.0
            for y in (0, ui.LINES - height):
                ui.Box(self.bars, 0, y, width, height, (0.0, 0.0, 0.0, 255.0), 0.095)
        else:
            self.bars.close()

    def _hud(self, _):
        _host._set_hud_visible(not self._flip('Hide game HUD'))

    def _slow(self, _):
        on = self._flip('Speed 0.15x')
        self.buttons['Pause'].on = False
        self.effects.speed(0.15 if on else 1.0)
        self.steps = [] if on else None

    def _pause(self, _):
        on = self._flip('Pause')
        self.buttons['Speed 0.15x'].on = False
        self.effects.speed(0.0 if on else 1.0)
        self.steps = None

    def measure(self):
        """How evenly the replay clock moves at a slow speed."""
        if self.steps is None or not self.buttons['Speed 0.15x'].on:
            self.last = None
            return
        now = (_clock(), float(BattleReplay.g_replayCtrl.currentTime))
        if self.last is not None:
            self.steps.append((now[0] - self.last[0], now[1] - self.last[1]))
        self.last = now
        if len(self.steps) == 300:
            real, replay = [step[0] for step in self.steps], [step[1] for step in self.steps]
            _log('300 frames at 0.15x: real %.3f s, replay %.3f s, frames without movement %d, biggest step %.4f s'
                 % (sum(real), sum(replay), sum(1 for step in replay if step == 0.0), max(replay)))
            self.steps = None

    def close(self):
        for step in (self.panel.close, self.bars.close, lambda: _host._set_hud_visible(True)):
            try:
                step()
            except Exception:
                _log('closing:\n' + traceback.format_exc())
        problems = self.effects.restore()
        _log('---- closed' + (', could not restore ' + '; '.join(problems) if problems else ''))
