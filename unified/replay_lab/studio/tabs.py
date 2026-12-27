# -*- coding: utf-8 -*-
"""The studio window and its tabs. Only layout: what the buttons do is in __init__.py, film.py, tank.py and effects.py."""

import math

import BigWorld
import GUI
import Math
import SoundGroups

from . import cinema
from . import motion
from . import options
from . import panel as ui
from .effects import COLOUR
from .options import BARS, DEFAULTS, FOCUS, HEARD, LOOKS, NEARBY_RANGE, settings
from .path import frozen
from .tank import ABOUT, FAR, NEAR, PARTS, own_tank

SPEEDS = (0.05, 4.0)
FLYING = (0.2, 120.0)  # the range Alt + wheel has in mod_wotgim_replay_cam.py
# Only movement and recoil change. Leave the lens, speed and saved looks alone.
MOTION_KEYS = ('smooth', 'fixed', 'shake', 'motion', 'impact')
MOTION_PRESETS = (
    ('Cinema', (0.75, False, 0.03, 0.18, 0.45)),
    ('Realistic', (0.30, False, 0.08, 0.45, 1.0)),
    ('Action', (0.15, False, 0.14, 0.65, 1.6)),
    ('Steady', (0.85, True, 0.0, 0.0, 0.0)),
)
ROWS = 7  # points the list shows at once
WIDTH = 560.0
HELP = 'Hold Ctrl. Shift-drag fine. Right-click resets.'
REWIND_WARNING = 'Rewinding over 10 s can crash the game.'
# (keys, what they do) for the Keys page. The first two lists are bound in __init__.py (on_key), in
# mod_wotgim_replay_cam.py or by the game's replay itself. The last list is from the game's own settings.
KEYS_REPLAY = (
    ('F3', 'Free camera on or off'),
    ('F4', 'Open or close this window'),
    ('Ctrl', 'Hold it to use the mouse'),
    ('Space', 'Pause or play'),
    ('Up / Down', 'Faster or slower'),
    ('Left / Right', 'Back or ahead 20 s'),
    ('Home / End', 'Start or end of the replay'),
    ('V', 'Hide or show the HUD'))
KEYS_FREE = (
    ('W A S D Q E', 'Fly the camera'),
    ('Alt + W A S D', 'Turn the camera'),
    ('[ ]  or  Alt + Q E', 'Tilt the picture'),
    ('Shift', 'Turn and tilt more slowly'),
    ('R  or  \\', 'Level the picture'),
    ('Wheel', 'Zoom, finer with Shift'),
    ('Middle click', 'Normal zoom'),
    ('Alt + wheel', 'Flying speed'),
    ('T', 'Lock on to a tank, or let go'))
KEYS_PATH = (  # only while camera paths are switched on
    ('F5', 'Add a path point'),
    ('F6', 'Fly the path'),
    ('F7', 'Fly the path, clean'))
KEYS_GAME = (
    ('I / K', 'Fly faster or slower'),
    ('1 - 0', 'Flying speed steps'),
    ('Numpad', 'Turn the camera'),
    ('Insert / Delete', 'Zoom'),
    ('F', 'Normal zoom'),
    ('X', 'Follow the ground'),
    ('P', 'Soft stop on or off'),
    ('C', 'Turn around a point'),
    ('B', 'Tie the camera to a tank'))
KEY_GROUPS = ('Replay', 'Free camera', "Game's own")


class Tabs(object):
    """The part of the studio that builds its window. The studio itself gives it host, safely and the rest."""

    legend = False  # the Keys page shows instead of the tab
    keys_group = None  # which of its lists, once the player chose one

    def toggle_window(self):
        if self.window is None:
            self.open_window()
        else:
            self.dismiss_window()
        self.reopen = False

    def dismiss_window(self):
        """The player closes the window: the keys page goes too."""
        self.legend = False
        self.close_window()

    def show_keys(self, group=None):
        self.legend = True
        self.keys_group = group or self.keys_group
        self.open_window()

    def close_window(self, save=True):
        window, self.window = self.window, None
        self.tank_status = self.audio_status = self.film_status = None
        if window is not None:
            settings['x'], settings['y'] = window.x, window.y
            window.close()
            if save:
                self.safely('saving Studio settings', self.save_settings)

    def tab_active(self, name):
        if name == 'Tank':
            return bool(self.tank.mode)
        if name == 'Time':
            return self.time.paused() or abs(self.time.speed() - 1.0) > 0.001
        if name == 'Film':
            return cinema.active(self.look)
        if name == 'Look':
            return self.look['blur'] or self.look['bars'] or self.look['vignette'] or any(self.look[c] != 1 for c in COLOUR)
        return False

    def open_window(self, tab=None):
        self.close_window(save=False)
        if tab is not None:
            self.saving_look = False
            self.legend = False
            settings['tab'] = tab
        build = {'Time': self.time_tab, 'Look': self.look_tab, 'Film': self.film_tab}
        if self.free or not options.TANK_AUDIO:  # the game's volumes need no free camera
            build['Audio'] = self.audio_tab
        if self.free:
            build.update(Camera=self.camera_tab, Tank=self.tank_tab)
            if options.PATHS:
                build['Path'] = self.path_tab
        tab = settings['tab'] if settings['tab'] in build else 'Time'
        self.window = window = ui.Panel(GUI.screenResolution(), settings['x'], settings['y'], WIDTH, 100.0)
        x, width = 18.0, WIDTH - 36
        try:
            back = ui.Box(window, 0, 0, WIDTH, 100, 'back', 0.09)
            if tab in ('Camera', 'Look', 'Film'):
                window.backdrop = back
            ui.Title(window, WIDTH, 46, 'CAMERA STUDIO')
            ui.Button(window, WIDTH - 44, 4, 38, 'x', self.dismiss_window).hint = 'Close (F4)'
            names = [name for name in ('Camera', 'Path', 'Tank', 'Time', 'Look', 'Film', 'Audio') if name in build] + ['Keys']
            for i, name in enumerate(names):
                if name == 'Keys':
                    go, shown = lambda: self.safely('keys', self.show_keys), lambda: self.legend
                else:
                    go = lambda name=name: self.safely(name, lambda: self.open_window(name))
                    shown = lambda name=name: tab == name and not self.legend
                ui.Tab(window, x + i * width / len(names), 52, width / len(names), name,
                       go, shown, lambda name=name: self.tab_active(name))
            y = 106.0
            if not self.free:
                y = self.buttons(window, x, y, width, (
                    ('Open the free camera  F3', self.free_camera, None, 'For the Camera and Tank pages'),))
            if not self.legend and tab in ('Look', 'Film'):
                ui.Compare(window, x, y, width, lambda held: self.safely('compare', lambda: self.compare(held)))
                y += 46
            y = (self.keys_page if self.legend else build[tab])(window, x, y, width) + 8.0
            ui.Box(window, 0, y, WIDTH, 1, 'line', 0.08)
            y += 12
            if not self.legend:
                y = self.buttons(window, x, y, width, self.resets(tab) + [
                    ('Save settings', self.save_start, None, 'Every replay will start with these settings')])
            window.hint, window.hint_text = ui.Label(window, x, y + 10, HELP, ui.MUTED), HELP
            ui.Label(window, x, y + 32, REWIND_WARNING, ui.GOLD, 'bold')
            window.height = y + 54.0
            back.move(0, 0, WIDTH, window.height)
            window.move(window.x, window.y)
        except Exception:
            self.window = None
            window.close()
            raise

    def keys_page(self, window, x, y, width):
        """What every key does. The flying keys only work in the free camera."""
        group = self.keys_group or ('Free camera' if self.free else 'Replay')
        y = self.choice(window, x, y, width, [
            (name, lambda name=name: self.show_keys(name), lambda name=name: group == name,
             'Keys that fly the camera' if name != 'Replay' else 'Keys that work in any replay view') for name in KEY_GROUPS])
        keys = {'Replay': KEYS_REPLAY, "Game's own": KEYS_GAME,
                'Free camera': KEYS_FREE + (KEYS_PATH if options.PATHS else ())}[group]
        for name, text in keys:
            ui.Label(window, x, y + 14, name, ui.TEXT)
            ui.Label(window, x + 210, y + 14, text, ui.MUTED)
            ui.Box(window, x, y + 29, width, 1, 'line', 0.08)
            y += 30
        if group == "Game's own":
            ui.Label(window, x, y + 18, "From the game's settings, not tried in a replay.", ui.MUTED)
            y += 34
        return y

    def resets(self, tab):
        return {
            'Camera': [('Reset camera', self.reset_camera, None, 'Speeds, shake, zoom and tilt go back to normal'),
                       ('Leave', self.free_camera, None, 'Back to the normal replay camera (F3)')],
            'Tank': [('Reset tank camera', self.reset_tank, None, 'The tank camera goes back to how it started')],
            'Audio': [('Reset audio', self.reset_audio, None, 'All volumes back to 100%, distances back to start')]
            if options.TANK_AUDIO else [],
            'Time': [('Reset time', self.reset_time, None, 'Back to normal speed')],
            'Film': [('Reset film', self.reset_film, None, 'Turns sharpening and film look off')],
            'Look': [('Reset look', self.reset_look, None, 'Turns all the effects off')]}.get(tab, [])

    # Every piece below returns where the next one starts.

    def section(self, window, x, y, width, text):
        """The name of a group, after the app's diamond."""
        ui.Box(window, x, y + 14, 10, 10, 'mark', 0.08)
        ui.Label(window, x + 18, y + 19, text.upper(), ui.GOLD, 'bold')
        ui.Box(window, x, y + 34, width, 1, 'line', 0.08)
        return y + 40

    def slider(self, window, x, y, width, name, action, read, show, on_release=False, hint='', wide=False, default=0.5):
        made = ui.Slider(window, x, y, width, name, lambda value: self.safely(name, lambda: action(value)), read, show, on_release, wide, default)
        made.hint = hint
        return y + made.height + (4 if wide else 0)

    def switch(self, window, x, y, width, text, action, read, hint=''):
        ui.Switch(window, x, y, width, text, lambda: self.safely(text, action), read).hint = hint
        return y + ui.Switch.HEIGHT

    def buttons(self, window, x, y, width, buttons, gap=8.0):
        """A line of (text, action, what says it is on, hint). The last two may be left out."""
        each = (width - gap * (len(buttons) - 1)) / len(buttons)
        for i, button in enumerate(buttons):
            text, action, read, hint = tuple(button) + (None, '')[len(button) - 2:]
            ui.Button(window, x + i * (each + gap), y, each, text,
                      lambda text=text, action=action: self.safely(text, action), read).hint = hint
        return y + 46

    def choice(self, window, x, y, width, buttons):
        """Buttons of which one is on, so they touch."""
        return self.buttons(window, x, y, width, buttons, 2.0)

    def camera_tab(self, window, x, y, width):
        def percent(value):
            return '%d%%' % round(value * 100)

        def keep(name):
            return lambda value: settings.__setitem__(name, value)

        camera = self.camera

        def flying():
            sensor = getattr(camera(), '_movementSensor', None)
            return min(FLYING[1], max(FLYING[0], float(getattr(sensor, 'sensitivity', self.fly_default or FLYING[0]))))

        def set_flying(value):
            sensor = getattr(camera(), '_movementSensor', None)
            if sensor is not None:
                sensor.sensitivity = motion.from_scale(value, FLYING)

        def tilt():
            return math.degrees(getattr(getattr(camera(), '_ypr', None), 'z', 0.0))

        def zoom():
            wanted = self.host._desired_video_fov
            return float(BigWorld.projection().fov if wanted is None else wanted)

        def set_zoom(value):
            self.host._desired_video_fov = motion.from_scale(1.0 - value, (self.host._FOV_MIN, self.host._FOV_MAX))

        def roll(value):
            angle = 0.0 if abs(value - 0.5) < 0.015 else math.radians(90.0 * (value - 0.5))
            cam = camera()
            if cam is None:
                return
            turn = cam._ypr
            self.host._apply_vc_ypr_and_view(cam, Math.Vector3(float(turn.x), float(turn.y), angle))

        def current():
            return tuple(settings[key] for key in MOTION_KEYS)

        def custom():
            return all(current() != values for _, values in MOTION_PRESETS)

        def select(values):
            if custom() or self.custom_motion is None:
                self.custom_motion = current()
            settings.update(zip(MOTION_KEYS, values or self.custom_motion))
            self.calm()
            self.open_window()

        y = self.section(window, x, y - 6, width, 'Movement')
        presets = [(name, lambda v=v: select(v), lambda v=v: current() == v) for name, v in MOTION_PRESETS]
        y = self.choice(window, x, y, width, presets + [
            ('Custom', lambda: select(None), custom, 'Restore manual motion for this replay')])
        y = self.slider(window, x, y, width, 'Flying speed',
                        set_flying,
                        lambda: motion.on_scale(flying(), FLYING), lambda _: '%.1f' % flying(), hint='Also Alt + mouse wheel', default=motion.on_scale(self.fly_default or flying(), FLYING))
        y = self.slider(window, x, y, width, 'Mouse speed', lambda value: keep('mouse')(max(0.02, value * 1.5)),
                        lambda: settings['mouse'] / 1.5, lambda _: percent(settings['mouse']), hint='How fast the mouse turns the camera', default=DEFAULTS['mouse'] / 1.5)
        y = self.slider(window, x, y, width, 'Smooth movement', keep('smooth'), lambda: settings['smooth'], percent,
                        hint='The camera starts and stops softly', default=DEFAULTS['smooth'])
        def rig(fixed):
            settings['fixed'] = fixed
            self.open_window()

        y = self.section(window, x, y, width, 'Shake')
        y = self.choice(window, x, y + 4, width, (
            ('Handheld', lambda: rig(False), lambda: not settings['fixed'], 'Operator sway and a softer recoil recovery'),
            ('Fixed', lambda: rig(True), lambda: settings['fixed'], 'Steady until a shot or hit shakes the mount')))
        if settings['fixed']:
            ui.Label(window, x, y + 20, 'Hand-held shake (Handheld only)', ui.MUTED)
            y += 40
        else:
            y = self.slider(window, x, y, width, 'Hand-held shake', keep('shake'), lambda: settings['shake'], percent,
                            hint='Idle sway in Handheld mode', default=DEFAULTS['shake'])
        y = self.slider(window, x, y, width, 'Tank movement', keep('motion'), lambda: settings['motion'],
                        lambda _: percent(settings['motion']), hint='How much the tank rocks you in Attach and Cupola', default=DEFAULTS['motion'])
        y = self.slider(window, x, y, width, 'Shot & hit reaction', lambda value: keep('impact')(value * 2.0),
                        lambda: settings['impact'] / 2.0, lambda _: percent(settings['impact']), hint='The jolt of shots, hits and blasts')
        y = self.section(window, x, y, width, 'Lens')
        y = self.slider(window, x, y, width, 'Zoom', set_zoom,
                        lambda: 1.0 - motion.on_scale(zoom(), (self.host._FOV_MIN, self.host._FOV_MAX)),
                        lambda _: '%d deg' % round(math.degrees(zoom())), hint='Also the mouse wheel. Shift makes it finer', default=1.0 - motion.on_scale(self.host._FOV_DEFAULT, (self.host._FOV_MIN, self.host._FOV_MAX)))
        y = self.slider(window, x, y, width, 'Tilt', roll, lambda: 0.5 + tilt() / 90.0,
                        lambda _: '%d deg' % round(tilt()), hint='Also the [ and ] keys')
        return self.buttons(window, x, y + 4, width, (
            ('Normal zoom', self.host._reset_video_fov, None, 'Also the middle mouse button'),
            ('Level', self.host._reset_video_roll, None, 'Also the R key')))

    def path_tab(self, window, x, y, width):
        film, entry = self.film, self.film.path
        points, selected = film.points, film.selected

        def change(action):
            return lambda: self.safely('path', lambda: self.change_path(action))

        def keep(where, name, change_value=lambda value: value):
            def action(value):
                if not film.changed:  # the first move of this drag
                    film.remember_edit()
                where[name] = change_value(value)
                film.changed = True
            return action

        def flip(name):
            return change(lambda: film.change(**{name: not entry[name]})), lambda: entry[name]

        def toggle_rack():
            film.change(rack=not entry['rack'])
            if entry['rack'] and not self.look['blur']:
                self.host._notify('WOT G.I.M: turn on Blur in the Look tab to see the focus change')

        ui.Button(window, x, y, 38, '<', change(lambda: film.switch(-1)))
        ui.Label(window, x + 50, y + 19, 'Path %d of %d' % (film.current + 1, len(film.paths)))
        ui.Button(window, x + 188, y, 38, '>', change(lambda: film.switch(1)))
        ui.Button(window, x + 244, y, 84, 'New', change(film.start_new))
        ui.Button(window, x + 336, y, 128, 'Delete path', change(film.remove_path))
        y += 50
        y = self.buttons(window, x, y, width, (
            ('Undo', change(film.undo), None), ('Redo', change(film.redo), None), ('Reset curve', change(film.reset_curve), None)))
        if not points:
            ui.Label(window, x, y + 14, 'Fly to a good view and press F5.', ui.MUTED)
            ui.Label(window, x, y + 42, 'Later in the replay, do it again.', ui.MUTED)
            ui.Label(window, x, y + 70, 'Two points while paused: time stands still.', ui.MUTED)
            y = self.buttons(window, x, y + 94, width, (('Add point  F5', self.add_point, None),))
            if not self.tank.number:
                return y
            return self.buttons(window, x, y, width, ((
                'Move with the chosen tank', change(lambda: film.follow_tank(self.tank.number)), lambda: entry.get('tank')),))
        for name, text in (('tank', 'Moves with '), ('look', 'Looks at ')):
            if entry[name]:
                ui.Label(window, x, y + 8, text + self.tank.name(entry[name]), ui.MUTED)
                y += 28
        top = max(0, min(selected - ROWS // 2, len(points) - ROWS))
        for i in range(top, min(len(points), top + ROWS)):
            point = points[i]
            stands = 'still %.1f s' % point['freeze'] if frozen(points, i) else '%.2fx' % point['speed']
            ui.Row(window, x, y, width, ((10, '%d' % (i + 1)), (48, motion.clock(point['time'])),
                                         (166, '%d deg' % round(math.degrees(point['fov']))), (270, stands)),
                   change(lambda i=i: film.select(i)), lambda i=i: film.selected == i)
            y += ui.Row.HEIGHT
        y = self.buttons(window, x, y + 8, width, (
            ('Add  F5', self.add_point, None), ('Replace', change(film.update), None), ('Delete', change(film.remove), None)))
        y = self.buttons(window, x, y, width, (
            ('Preview pose', change(film.preview), None), ('Seek to point', change(film.jump), None),
            ('Retime here', change(film.retime), None)))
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
        if len(points) > 1:
            y = self.slider(window, x, y, width, 'Preview', film.scrub, film.progress,
                            lambda value: '%.1f / %.1f s' % (value * film.length(), film.length()))
        y = self.buttons(window, x, y, width, (('Soft start and stop',) + flip('soft'), ('Even speed',) + flip('even')))
        y = self.buttons(window, x, y, width, (
            ('Look at tank', change(lambda: film.look_at(self.tank.number or BigWorld.player().playerVehicleID)),
             lambda: entry['look']),
            ('Focus from points', change(toggle_rack), lambda: entry['rack'])))
        return self.buttons(window, x, y, width, (
            ('Play  F6', lambda: self.fly(False), lambda: film.active), ('Clean playback  F7', lambda: self.fly(True), None)))

    def reset_tank(self):
        self.tank.reset()
        self.open_window()

    def tank_tab(self, window, x, y, width):
        tank = self.tank

        def again(action):
            def run():
                action()
                self.open_window()
            return lambda: self.safely('tank', run)

        def mode(name, text):
            return text, again(lambda: tank.set_mode(name)), lambda: tank.mode == name, ABOUT[name]

        def keep(name, change_value=lambda value: value):
            return lambda value: setattr(tank, name, change_value(value))

        def flip(name):
            return lambda: setattr(tank, name, not getattr(tank, name))

        def spin(value):
            degrees = 120.0 * (value - 0.5)
            return 0.0 if abs(degrees) < 2.0 else math.radians(degrees)

        def level(y):
            return self.switch(window, x, y, width, 'Keep the horizon level', flip('level'), lambda: tank.level,
                               'Off: the picture leans with the tank')

        if settings['others']:
            ui.Button(window, x, y, 38, '<', again(lambda: tank.step(-1))).hint = 'The tank before'
            ui.Label(window, x + 50, y + 19, tank.name()[:30])
            ui.Button(window, x + width - 118, y, 38, '>', again(lambda: tank.step(1))).hint = 'The next tank'
            ui.Button(window, x + width - 72, y, 72, 'Mine', again(lambda: tank.choose(own_tank()))).hint = 'The tank that recorded this replay'
        else:
            ui.Label(window, x, y + 19, tank.name(own_tank())[:44], style='bold')
        y = self.choice(window, x, y + 46, width, (
            mode('', 'Free'), mode('Look', 'Lock on'), mode('Orbit', 'Circle'), mode('Ride', 'Attach'), mode('Cupola', 'Cupola')))
        self.tank_status = ui.Label(window, x, y + 10, tank.status(), ui.MUTED)
        y += 26
        if tank.mode == 'Cupola':
            y = self.slider(window, x, y, width, 'Eye height', keep('cupola_height', lambda value: -2.0 + 2.8 * value),
                            lambda: (tank.cupola_height + 2.0) / 2.8, lambda _: '%+.2f m' % tank.cupola_height,
                            hint='The flying keys move your seat too', default=2.0 / 2.8)
            y = level(y)
            y = self.buttons(window, x, y + 4, width, (
                ('Back to the hatch', tank.reset_cupola_place, None, 'Undoes how you moved your seat'),
                ('Face forward', lambda: tank.reset_cupola_view(self.camera()), None, 'Look where the turret points')))
        elif tank.mode == 'Ride':
            def part(name):
                return (name, again(lambda: (setattr(tank, 'part', name), tank.start())), lambda: tank.part == name,
                        'Ride on the %s' % name.lower())
            y = level(self.choice(window, x, y, width, [part(name) for name in PARTS]))
        elif tank.mode:
            if tank.mode == 'Orbit':
                y = self.slider(window, x, y, width, 'Distance', keep('distance', lambda value: motion.from_scale(value, (NEAR, FAR))),
                                lambda: motion.on_scale(tank.distance, (NEAR, FAR)), lambda _: '%.1f m' % tank.distance, default=motion.on_scale(15.0, (NEAR, FAR)))
                y = self.slider(window, x, y, width, 'Turning', keep('spin', spin), lambda: math.degrees(tank.spin) / 120.0 + 0.5,
                                lambda _: '%d deg/s' % round(math.degrees(tank.spin)), hint='How fast the camera goes around')
            y = self.slider(window, x, y, width, 'Aim height', keep('height', lambda value: 4.0 * value),
                            lambda: tank.height / 4.0, lambda _: '%.1f m' % tank.height, hint='Which height of the tank is in the middle', default=1.5 / 4.0)
            y = self.slider(window, x, y, width, 'Softness', keep('soft'), lambda: tank.soft, lambda value: '%d%%' % round(value * 100),
                            hint='How slowly the camera follows', default=0.2)
            if tank.mode == 'Orbit':
                y = self.switch(window, x, y, width, 'Turn with the tank', flip('with_tank'), lambda: tank.with_tank,
                                'When the tank turns, the camera turns along')
        return self.switch(window, x, y, width, 'Other tanks too', self.flip_others, lambda: settings['others'],
                           'Off: only the tank that recorded the replay')

    def volume_tab(self, window, x, y, width):
        """The volumes of the game's own sound settings. A change is saved there, as from the game's menu."""
        sounds = SoundGroups.g_instance
        y = self.section(window, x, y, width, "The game's volume")
        for category, name in options.VOLUMES:
            if category == 'master':
                read, write = sounds.getMasterVolume, sounds.setMasterVolume
            else:
                read = lambda category=category: sounds.getVolume(category)
                write = lambda value, category=category: sounds.setVolume(category, value, True)
            y = self.slider(window, x, y, width, name, write, read, lambda value: '%d%%' % round(value * 100),
                            default=self.volume_start.setdefault(category, read()), hint='Right-click: as it was')
        return y

    def audio_tab(self, window, x, y, width):
        if not options.TANK_AUDIO:
            return self.volume_tab(window, x, y, width)

        def flip():
            settings['interior_audio'] = not settings['interior_audio']
            self.update_tank_audio()
            self.save_settings()

        def volume(name, text, hint, y):
            def change(value):
                settings[name] = 1.0 if abs(value - 0.5) < 0.02 else value * 2.0
            return self.slider(window, x, y, width, text, change, lambda: settings[name] / 2.0,
                               lambda _: '%d%%' % round(settings[name] * 100), hint=hint)

        y = self.switch(window, x, y, width, 'Sounds from inside the tank', flip, lambda: settings['interior_audio'],
                        'Near the tank, you hear it as its crew does')
        text, colour = self.heard_now()
        self.audio_status = ui.Label(window, x, y + 12, text, colour)
        y = self.section(window, x, y + 26, width, 'Volume')
        y = volume('turret', 'Turret turning', 'The drive that turns the turret', y)
        y = volume('tracks', 'Tracks', 'Tracks, wheels and the ground', y)
        y = volume('engine', 'Engine', 'Engine and gearbox', y)
        y = volume('idle', 'Engine at idle', 'How well you hear it while the tank stands still', y)
        y = volume('nearby', 'Nearby tanks', "Other tanks' tracks, engines and turrets", y)
        y = self.section(window, x, y, width, 'Distance')
        y = self.slider(window, x, y, width, 'Heard from', lambda value: settings.__setitem__('heard', motion.from_scale(value, HEARD)),
                        lambda: motion.on_scale(settings['heard'], HEARD), lambda _: '%.1f m' % settings['heard'],
                        hint='How close to its armour you have to be', default=motion.on_scale(DEFAULTS['heard'], HEARD))
        return self.slider(window, x, y, width, 'Nearby range',
                           lambda value: settings.__setitem__('nearby_range', motion.from_scale(value, NEARBY_RANGE)),
                           lambda: motion.on_scale(settings['nearby_range'], NEARBY_RANGE), lambda _: '%d m' % settings['nearby_range'],
                           hint='How far other tanks are lifted', default=motion.on_scale(DEFAULTS['nearby_range'], NEARBY_RANGE))

    def reset_time(self):
        settings['ramp'] = DEFAULTS['ramp']
        self.film.stop(pause=False)
        self.time.go(1.0, False)
        self.save_settings()

    def time_tab(self, window, x, y, width):
        clock = self.time

        def speed_to(value, smooth):
            self.film.stop(pause=False)
            clock.go(value, smooth)

        def drag(value):
            speed = motion.from_scale(value, SPEEDS)
            speed_to(1.0 if 0.93 < speed < 1.07 else speed, False)

        def speed():
            return min(SPEEDS[1], max(SPEEDS[0], clock.speed()))

        def preset(value):
            return ('%gx' % value, lambda: speed_to(value, settings['ramp']),
                    lambda: not clock.paused() and abs((clock.target or clock.speed()) - value) < 0.005)

        def hop(seconds):
            return '%+d s' % seconds, lambda: jump(clock.now() + seconds)

        def jump(seconds):
            if self.host._is_time_warp_in_progress():
                return
            back = clock.now() - max(0.0, seconds)
            if back > 10.0:
                self.host._notify(REWIND_WARNING + ' Restart the replay and jump forward instead.')
                return
            if back > 0.0:
                if self.last < self.rewind_ready:
                    return
                self.rewind_ready = self.last + 1.5
            self.film.stop(pause=False)
            clock.jump(seconds)

        def toggle_pause():
            paused = clock.paused()
            clock.pause(not paused)
            run = self.film.run
            if paused and run is not None and self.film.target is None:
                clock.force(0.0 if run.done else run.speed)

        y = self.slider(window, x, y, width, 'Speed', drag, lambda: motion.on_scale(speed(), SPEEDS),
                        lambda _: 'paused' if clock.paused() else '%.2fx' % clock.speed(), default=motion.on_scale(1.0, SPEEDS))
        y = self.choice(window, x, y + 2, width, [preset(value) for value in (0.1, 0.25, 0.5, 0.8, 1.0, 2.0)])
        y = self.buttons(window, x, y, width, (('Pause', toggle_pause, clock.paused, 'Also Space. Your speed comes back after it'),))
        y = self.switch(window, x, y, width, 'Smooth changes', lambda: settings.__setitem__('ramp', not settings['ramp']),
                        lambda: settings['ramp'], 'The speed buttons change the speed little by little')
        y = self.section(window, x, y, width, 'Moment')
        y = self.slider(window, x, y, width, 'Position', lambda value: jump(value * clock.end()),
                        lambda: clock.now() / max(1.0, clock.end()),
                        lambda value: '%s / %s' % (motion.clock(value * clock.end()), motion.clock(clock.end())), True,
                        hint='The replay jumps when you let go', default=0.0, wide=True)
        y = self.choice(window, x, y, width, [
            ('%d s' % step, lambda step=step: setattr(self, 'back_step', step),
             lambda step=step: self.back_step == step, 'How far Back jumps in this replay')
            for step in (1, 3, 5, 10)])
        return self.buttons(window, x, y, width, [
            ('Back', lambda: jump(clock.now() - self.back_step), None, 'Wait 1.5 seconds between rewinds'),
            hop(3), hop(10)])

    def show_film_status(self):
        if self.comparing:
            self.film_status.set('Comparing with original', ui.MUTED)
        elif not cinema.active(self.look):
            self.film_status.set('Film filter off', ui.MUTED)
        elif self.cinema.acknowledged():
            self.film_status.set('Film filter active', ui.ACCENT)
        else:
            self.film_status.set('Graphics proxy not loaded - apply with shadows on', ui.MUTED)

    def film_tab(self, window, x, y, width):
        """Cinema camera: a film look the graphics proxy draws over the picture. It is saved with the look."""
        look = self.look

        def percent(value):
            return '%d%%' % round(value * 100)

        self.film_status = ui.Label(window, x, y + 12, '', ui.MUTED)
        self.show_film_status()
        y = self.section(window, x, y + 26, width, 'Cinema camera') + 4

        def film(name):
            return name, lambda: (look.update(cinema.film(name)), self.update_cinema(), self.open_window()), \
                lambda: look['cinema'] == name, 'No film look' if name == 'Off' else 'A film look over the picture, replays only'

        def grade(name):
            def change(value):
                look[name] = value
                self.update_cinema()
            return change

        y = self.choice(window, x, y, width, [film(name) for name in cinema.NAMES[:3]])
        y = self.choice(window, x, y, width, [film(name) for name in cinema.NAMES[3:]])
        if look['cinema'] != 'Off':
            preset = cinema.film(look['cinema'])
            y = self.slider(window, x, y, width, 'Filter strength', grade('cinema_strength'), lambda: look['cinema_strength'], percent, default=1.0)
            for name, text in (('cinema_grain', 'Film grain'), ('cinema_halation', 'Halation'), ('cinema_fringe', 'Lens fringing')):
                y = self.slider(window, x, y, width, text, lambda value, name=name: grade(name)(value * 2.0),
                                lambda name=name: look[name] / 2.0, lambda _, name=name: percent(look[name]), default=preset[name] / 2.0)
            y = self.slider(window, x, y, width, 'Warmth', lambda value: grade('cinema_warmth')(value * 2.0 - 1.0),
                            lambda: (look['cinema_warmth'] + 1.0) / 2.0, lambda _: '%+d%%' % round(look['cinema_warmth'] * 100),
                            hint='Cooler to the left, warmer to the right', default=(preset['cinema_warmth'] + 1.0) / 2.0)
        y = self.section(window, x, y, width, 'Detail')
        return self.slider(window, x, y, width, 'Sharpness', lambda value: (look.__setitem__('cinema_sharpen', value), self.update_cinema()),
                           lambda: look['cinema_sharpen'], percent, hint='Crisper detail, with or without a film', default=0.0)

    def look_hint(self, slot):
        saved = self.looks.get(slot)
        if not saved:
            return 'Empty - press Save, then ' + slot
        items = []
        if saved['cinema'] != 'Off' and saved['cinema_strength']:
            items.append(saved['cinema'])
        if saved['cinema_sharpen']:
            items.append('Sharp')
        if saved['blur']:
            items.append('Blur')
        if saved['bars']:
            items.append(saved['bars'])
        if saved['vignette'] or any(saved[c] != 1 for c in COLOUR):
            items.append('Graded')
        return ' / '.join(items) or 'Original picture'

    def look_tab(self, window, x, y, width):
        look = self.look

        def percent(value):
            return '%d%%' % round(value * 100)

        def blur(**changes):
            next_look = dict(look, **changes)
            self.apply_blur(next_look)
            look.update(changes)
            if 'blur' in changes:
                self.open_window()

        def vignette(value):
            self.effects.vignette(value)
            look['vignette'] = value

        def colour(name, value):
            amount = 1.0 if abs(value - 0.5) < 0.015 else value * 2.0
            self.effects.colour(name, amount)
            look[name] = amount

        def frame(**changes):
            look.update(changes)
            self.draw_frame()

        def bars(name):
            return name, lambda: frame(bars='' if look['bars'] == name else name), lambda: look['bars'] == name, 'Black bars'

        def focus_on(name, text, hint):
            return text, lambda: blur(auto=name), lambda: look['auto'] == name, hint

        def blur_mode(name, text, hint):
            return text, lambda: blur(blur_mode=name), lambda: look['blur_mode'] == name, hint

        y = self.section(window, x, y - 6, width, 'Frame')
        y = self.choice(window, x, y + 4, width, [('Full', lambda: frame(bars=''), lambda: not look['bars'], 'No black bars')] + [
            bars(name) for name in BARS])
        half = (width - 28) / 2
        self.switch(window, x, y, half, 'Grid', lambda: frame(grid=not look['grid']), lambda: look['grid'], 'Lines that help you frame the shot')
        y = self.switch(window, x + half + 28, y, half, 'Hide HUD', lambda: self.show_hud(not look['hud']), lambda: not look['hud'], 'Also the V key')
        y = self.section(window, x, y, width, 'Picture')
        y = self.slider(window, x, y, width, 'Dark edges', vignette, lambda: look['vignette'], percent, default=0.0)
        for name in COLOUR:
            y = self.slider(window, x, y, width, name, lambda value, name=name: colour(name, value),
                            lambda name=name: look[name] / 2.0, lambda _, name=name: percent(look[name]))
        y = self.section(window, x, y, width, 'Depth')
        y = self.switch(window, x, y, width, 'Blur', lambda: blur(blur=not look['blur']), lambda: look['blur'], 'Cupola has its own blur')
        if look['blur']:
            y = self.choice(window, x, y, width, (
                blur_mode('Both', 'Both', 'Blur before and behind the focus'), blur_mode('Far', 'Far only', 'Blur what is behind the focus'),
                blur_mode('Near', 'Near only', 'Blur what is before the focus')))
            y = self.choice(window, x, y, width, (
                focus_on('', 'By hand', 'Set the focus with the slider below'),
                focus_on('Centre', 'On centre', 'Focus on what is in the middle'), focus_on('Tank', 'On tank', 'The focus stays on the tank')))
            y = self.slider(window, x, y, width, 'Focus',
                            lambda value: blur(auto='', half_depth=0.0, focus=motion.from_scale(value, FOCUS)),
                            lambda: motion.on_scale(look['focus'], FOCUS), lambda _: '%.1f m' % look['focus'] + (' (auto)' if look['auto'] else ''),
                            hint='What is this far away is sharp', wide=True, default=motion.on_scale(FOCUS[0] if self.in_cupola else 15.0, FOCUS))
            y = self.slider(window, x, y, width, 'Blur strength', lambda value: blur(strength=value), lambda: look['strength'], percent,
                            hint='0% is the softest blur, not off', default=0.0 if self.in_cupola else 0.5)
        y = self.section(window, x, y, width, 'Saved looks')
        return self.buttons(window, x, y + 4, width, [
            ('Save', lambda: setattr(self, 'saving_look', not self.saving_look), lambda: self.saving_look, 'Press this, then a number')] + [
            (('Look ' if slot in self.looks else 'Empty ') + slot, lambda slot=slot: self.press_look(slot), None,
             self.look_hint(slot)) for slot in LOOKS])
