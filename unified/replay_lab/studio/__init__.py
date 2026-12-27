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

from . import cinema
from . import motion
from . import options
from . import panel as ui
from .effects import COLOUR, Effects, Time, hit, hit_cross
from .film import Film
from .options import BARS, BLUR, DEFAULTS, FOCUS, LIMITS, LOOKS, settings
from .tabs import FLYING, REWIND_WARNING, Tabs
from .tank import Tank, TankAudio, clear_cache, destroyed, ground_rumble, own_tank, vehicle

_host = None
_studio = None
_broken = False  # after a crash the replay goes on alone, until the next one
_clock = getattr(time, 'clock', None) or time.time


def init(host):
    global _host
    _host = host
    try:
        saved = host._read_json(_file('studio.json'), {})
    except Exception:
        saved = {}
    for name, standard in DEFAULTS.items():
        try:
            settings[name] = type(standard)(saved[name])
            if name in LIMITS:
                settings[name] = min(LIMITS[name][1], max(LIMITS[name][0], settings[name]))
        except (KeyError, TypeError, ValueError):
            settings[name] = standard


def _ready():
    """A replay is running and its player exists. While it jumps back in time, neither is certain."""
    ready = getattr(BattleReplay.g_replayCtrl, 'isClientReady', False)
    return (_host._is_replay_playing() and bool(ready() if callable(ready) else ready)
            and _host._get_input_handler() is not None
            and hasattr(BigWorld.player(), 'isForcedGuiControlMode'))


def wake():
    global _studio
    if _broken or _host._is_time_warp_in_progress() or not _ready():
        return
    if _studio is not None and (_studio.awake or _studio.await_warp):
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
        _studio.await_warp = False
        if not _studio.awake:
            _studio.resume()


def seek_started():
    if _studio is not None:
        _studio.await_warp = True
        _studio.suspend()
        return _studio.resume_free
    return False


def free_camera_left():
    if _studio is not None:
        _studio.left_free = True
        _studio.resume_free = False


def sleep(ending=False):
    """Keep the session through a replay rebuild, and dispose it when the replay ends."""
    global _studio, _broken
    if _studio is not None:
        if not ending and _host._is_time_warp_in_progress():
            seek_started()
            return
        studio, _studio = _studio, None
        studio.end()
    _broken = False
    _reported.clear()


def on_key(is_down, key, is_repeat):
    """True when the key is ours and the game should not see it."""
    if key in (Keys.KEY_LCONTROL, Keys.KEY_RCONTROL, Keys.KEY_F4) and is_down and not is_repeat:
        wake()
        if key == Keys.KEY_F4 and _studio is not None and _studio.awake and not _studio.hidden():
            _safely('window', _studio.toggle_window)
    if key == Keys.KEY_F4:
        return True
    if _studio is None or not _studio.awake:
        return False
    if _studio.hidden() and key in (Keys.KEY_T, Keys.KEY_F5):
        return True
    if key == Keys.KEY_T and _studio.free:
        if is_down and not is_repeat:
            _safely('lock on', _studio.lock_on)
        return True
    if not options.PATHS or key not in (Keys.KEY_F5, Keys.KEY_F6, Keys.KEY_F7):
        return False
    if is_down and not is_repeat:
        _safely('path', {Keys.KEY_F5: _studio.add_point, Keys.KEY_F6: lambda: _studio.fly(False),
                         Keys.KEY_F7: lambda: _studio.fly(True)}[key])
    return True


def zoom_delay():
    return motion.LONGEST_GLIDE * 0.5 * settings['smooth']


def steady(camera, before, dt):
    """After the game moved the camera: spread the movement out, and add the hand-held shake."""
    if _studio is not None and _studio.awake and not _host._is_time_warp_in_progress() and before[0] is not None:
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


def on_flyby(veh_id, start, velocity, caliber):
    if _studio is not None and _studio.awake:
        _safely('shell fly-by', lambda: _studio.on_flyby(veh_id, start, velocity, caliber))


def on_ground_explosion(pos, caliber, explosive):
    if _studio is not None and _studio.awake:
        _safely('ground explosion', lambda: _studio.on_ground_explosion(pos, caliber, explosive))


def on_destroyed(veh_id, pos, ammo_rack):
    if _studio is not None and _studio.awake:
        _safely('tank destroyed', lambda: _studio.on_destroyed(veh_id, pos, ammo_rack))


def fov_punch():
    """Radians the lens is wider than set, just now: a blast punching it. 0 most of the time."""
    return _studio.fov_punch() if _studio is not None and _studio.awake else 0.0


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


def _stored_look(saved):
    """A saved look as numbers the sliders could have made, or None."""
    if not isinstance(saved, dict):
        return None
    try:
        look = dict(blur=bool(saved['blur']), strength=float(saved['strength']), focus=float(saved['focus']),
                    vignette=float(saved['vignette']), **dict((name, float(saved[name])) for name in COLOUR))
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    for name, (least, most) in dict(dict.fromkeys(COLOUR, (0.0, 2.0)), strength=(0.0, 1.0), vignette=(0.0, 1.0), focus=FOCUS).items():
        if not least <= look[name] <= most:  # not a number fails this too
            return None
    for name, known, standard in (('blur_mode', ('Both', 'Far', 'Near'), 'Both'), ('auto', ('', 'Centre', 'Tank'), 'Centre'),
                                  ('bars', BARS, '')):
        look[name] = saved.get(name) if saved.get(name) in known else standard
    look.update(cinema.stored(saved))
    return look


class _Store(object):
    """movies.json: the paths of every battle."""

    def load(self):
        return _host._read_json(_file('movies.json'), {})

    def save(self, saved):
        _host._write_json(_file('movies.json'), saved)


FLORA_REACH, FLORA_PER_SECOND, FLORA_GAP = 120.0, 4, 0.12  # metres from the camera, blasts a second, seconds apart


class _Studio(Tabs):
    safely = staticmethod(_safely)

    def __init__(self):
        self.host = _host
        self.awake, self.our_cursor, self.reopen, self.free = False, False, False, False
        self.launcher = self.window = self.frame = self.count = None
        self.effects, self.time, self.glide, self.impulse = Effects(), Time(), motion.Glide(), motion.Impulse()
        self.punch, self.adrenaline = motion.Punch(), motion.Adrenaline()
        self.flora_times = []
        self.tank_motion = motion.TankMotion()
        self.tank_audio = TankAudio()
        self.audio_at = 0.0
        self.burst, self.slow_logged = '', 0
        self.tank_status = self.audio_status = None
        self.volume_start = {}  # the game's volumes as this replay found them
        self.last = _clock()
        self.custom_motion = None
        self.back_step = 5
        self.rewind_ready = self.last
        self.await_warp = False
        self.callback = self.camera_state = self.time_state = self.fly_default = None
        self.last_time_state = None
        self.camera_retry_at = 0.0
        self.resume_free = self.left_free = self.hud_changed = False
        self.hud_baseline = _host._hud_visible()
        self.clean_hud = None
        self.look = self.look_defaults()
        self.in_cupola, self.other_blur = False, dict(self.cupola_blur())  # the blur of the view not shown now
        self.looks, self.saving_look = {}, False
        self.comparing = False
        self.film_status = None
        self.cinema = cinema.Filter()
        _safely('saved looks', self.load_looks)
        self.film, self.tank, self.was_down = Film(self, _host, _Store()), Tank(), True
        self.saved_flying = None
        _safely('saved settings', self.load_start)

    # --- life ---

    def start(self):
        rebuilding = self.time_state is not None
        self.cancel_tick()
        _safely('free camera', self.restore_camera)
        self.awake, self.last, self.free = True, _clock(), _host._in_video_mode()
        self.ui_check = self.camera_check = self.focus_check = 0.0
        self._af_target = None
        self.ramp_dt = 0.0
        self.audio_check = 0.0
        self.rumble_check = 0.05
        if self.free and not self.resume_free:
            self.remember_camera()
        self._last_resolution = tuple(GUI.screenResolution())
        self.launcher = ui.Panel(self._last_resolution, 60.0, 130.0, 130.0, 40.0)
        ui.Button(self.launcher, 0, 0, 130, 'Studio', self.toggle_window, lambda: self.window is not None, 40)
        self.launcher.show(False)
        if rebuilding:
            state, self.time_state = self.time_state, None
            if not self.film.active:
                _safely('replay speed', lambda: self.time.restore(state))
            elif self.film.target is not None:
                _safely('replay speed', self.film.set_start_speed)
            self.reapply_look()
        else:
            self.apply_look()
            # The game does this without the mod too: seen on a stock client.
            _host._notify('WOT G.I.M: %s To go further back, restart the replay and jump forward.' % REWIND_WARNING)
        self.draw_frame()
        if self.reopen and not self.hidden():
            self.toggle_window()
        self.tick()

    def remember_camera(self):
        camera = self.camera() if _host._in_video_mode() else None
        if camera is None or not hasattr(camera, '_position') or not hasattr(camera, '_ypr'):
            return
        place, turn = camera._position, camera._ypr
        if place is None or turn is None:
            return
        sensor = getattr(camera, '_movementSensor', None)
        flying = None if sensor is None else float(sensor.sensitivity)
        if self.fly_default is None:
            self.fly_default = flying
            if flying is not None and self.saved_flying is not None:
                sensor.sensitivity = flying = self.saved_flying
        fov = _host._desired_video_fov
        self.camera_state = ((place.x, place.y, place.z), (turn.x, turn.y, turn.z),
                             float(BigWorld.projection().fov if fov is None else fov), flying)

    def restore_camera(self):
        if not self.resume_free:
            return
        now = _clock()
        if now < self.camera_retry_at:
            return
        self.camera_retry_at = now + 0.2
        if not _host._in_video_mode():
            previous = _host._prev_mode
            _host._toggle_free_camera(False)
            if previous is not None:
                _host._prev_mode = previous
        camera = self.camera() if _host._in_video_mode() else None
        if camera is None:
            return
        if self.camera_state is not None:
            place, turn, fov, flying = self.camera_state
            camera._position = Math.Vector3(place[0], place[1], place[2])
            camera._ypr = Math.Vector3(turn[0], turn[1], turn[2])
            camera._setupCameraViewProvider(camera._ypr, camera._position)
            _host._desired_video_fov = _host._shown_video_fov = BigWorld.projection().fov = fov
            if flying is not None and hasattr(camera, '_movementSensor'):
                camera._movementSensor.sensitivity = flying
        self.resume_free = False

    def suspend(self):
        if not self.awake:
            return
        self.remember_camera()
        self.resume_free = self.free
        self.camera_retry_at = 0.0
        try:
            self.time_state = self.time.snapshot()
        except (AttributeError, RuntimeError):
            self.time_state = self.last_time_state
        self.rest()
        self.effects.restore()
        self.effects.rebind_camera()
        if self.film.active and self.film.target is None:
            self.film.stop(pause=False)
        self.tank.suspend(seeking=True)
        clear_cache()
        self.film.frame = self.film.aim = None
        self.glide = motion.Glide()

    def cancel_tick(self):
        if self.callback is not None:
            _host._cancel_cb(self.callback)
            self.callback = None

    def resume(self):
        self.cancel_tick()
        if self is not _studio or self.awake or self.await_warp:
            return
        if not _host._is_time_warp_in_progress() and _ready():
            wake()
        elif _host._is_replay_playing() or _host._is_time_warp_in_progress() or self.time_state is not None:
            self.callback = _host._schedule_cb(0.1, self.resume, True)

    def rest(self):
        """Release the old player's GUI objects and keep the filming session in memory."""
        self.cancel_tick()
        self.reopen, self.awake = self.window is not None or self.reopen, False
        self.calm()
        self.tank_motion.clear()
        _safely('tank audio', self.release_tank_audio)
        self.hold_cursor(False)
        self.close_window()
        _safely('cinema camera', self.cinema.remove)
        for panel in (self.launcher, self.frame, self.count):
            if panel is not None:
                panel.close()
        self.launcher = self.frame = self.count = None

    def end(self):
        clear_cache()
        for name, action in (('closing', self.rest), ('path save', lambda: self.film.flush(force=True)),
                             ('speed', self.time.normal), ('HUD', self.restore_hud)):
            _safely(name, action)
        problems = self.effects.restore()
        if problems:
            _log('could not restore ' + '; '.join(problems))

    # --- every frame ---

    def tick(self):
        self.callback = None
        if not self.awake or self is not _studio:
            return
        started = _clock()
        try:
            if _host._is_time_warp_in_progress() or not _ready():
                self.suspend()
                self.resume()
                return
            self.follow()
            if self.awake and self.callback is None:
                self.callback = _host._schedule_cb(0.0, self.tick, True)
            self.note_slow(started)
        except Exception:
            _fail('stopped')

    def follow(self):
        now = _clock()
        dt, self.last = min(0.1, max(0.0, now - self.last)), now
        if _host._is_time_warp_in_progress():
            return  # the world is being built again
        if self.resume_free:
            _safely('free camera', self.restore_camera)
        in_video = _host._in_video_mode()
        if self.free and not in_video and not self.left_free and self.tank.mode:
            self.resume_free = True
            self.tank.suspend()
            self.tank_motion.clear()
            self.calm()
            _safely('free camera', self.restore_camera)
            in_video = _host._in_video_mode()
        self.left_free = False
        if self.free != in_video:
            self.free = in_video
            self.glide = motion.Glide()
            self.calm()
            self.tank_motion.clear()
            self.tank.suspend()
            if not self.free:
                _safely('tank audio', self.release_tank_audio)
            if self.window is not None:
                self.open_window()
        if not self.hidden():
            refresh = self.mouse(now)
            if not self.awake:
                return
            if refresh:
                hud = _host._hud_visible()
                if hud is not None:
                    self.look['hud'] = hud
            if refresh and self.film_status is not None:
                self.show_film_status()
            if refresh and self.tank_status is not None:
                _safely('tank status', lambda: self.tank_status.set(self.tank.status()))
            if refresh and self.audio_status is not None:
                _safely('audio status', self.show_heard)
        resolution = tuple(GUI.screenResolution())
        if resolution != self._last_resolution:
            self._last_resolution = resolution
            self.draw_frame()
            self.refresh_countdown()
            self.launcher.resize(resolution)
            if self.window is not None:
                self.window.resize(resolution)
        if self.film.active and not self.free and not self.resume_free:
            _safely('flight', lambda: self.film.arrived(dt) and self.film.stop())
        if self.film.changed and not BigWorld.isKeyDown(Keys.KEY_LEFTMOUSE):
            _safely('path save', self.film.flush)
        self.show_countdown(self.film.countdown())
        _safely('smooth speed', lambda: self.time.follow(dt))
        self.last_time_state = self.time.snapshot()
        if self.in_cupola != (self.free and self.tank.mode == 'Cupola'):
            _safely('blur', self.swap_blur)
        if not self.comparing and self.look['blur'] and self.look['auto'] and not self.film.focusing:
            _safely('automatic focus', lambda: self.focus_ahead(dt, now))
        if self.free and not self.resume_free:
            if now >= self.camera_check:
                self.camera_check = now + 0.1
                self.remember_camera()
            # Two loops over every tank: kept on different frames so neither adds to the other's frame.
            if now >= self.audio_check and (options.TANK_AUDIO and settings['interior_audio'] or self.tank_audio.active):
                self.audio_check = now + 0.1
                self.burst = 'tank audio'
                _safely('tank audio', self.update_tank_audio)
            elif now >= self.rumble_check and (settings['impact'] > 0.01 or self.impulse.ground > 0.0):
                self.rumble_check = now + 0.1
                self.burst = 'ground rumble'
                _safely('ground rumble', self.update_rumble)
            if self.tank_audio.active:
                self.ramp_dt += dt
                if self.ramp_dt >= 1.0 / 30.0:
                    _safely('volume ramp', lambda: self.tank_audio.ramp(self.ramp_dt))
                    self.ramp_dt = 0.0

    def note_slow(self, started):
        """Writes the few frames where the studio itself took long to studio.log, to find microstutter."""
        spent = (_clock() - started) * 1000.0
        burst, self.burst = self.burst, ''
        if spent >= 4.0 and self.slow_logged < 20:
            self.slow_logged += 1
            _log('slow studio frame: %.1f ms%s' % (spent, ' (with %s)' % burst if burst else ''))

    def update_rumble(self):
        camera = self.camera()
        position = getattr(camera, '_position', None)
        strength = 0.0 if settings['impact'] <= 0.01 or position is None else settings['impact']
        self.impulse.rumble(min(1.0, ground_rumble(position) * strength) if strength else 0.0)

    def update_tank_audio(self):
        now = _clock()
        seconds, self.audio_at = (now - self.audio_at) * self.time.pace(), now
        camera = self.camera() if options.TANK_AUDIO and settings['interior_audio'] else None
        position = getattr(camera, '_position', None)
        if position is None:
            self.tank_audio.clear()
        else:
            cupola = self.tank.number if self.tank.mode == 'Cupola' else 0
            self.tank_audio.follow(position, seconds, cupola)

    def show_heard(self):
        text, colour = self.heard_now()
        self.audio_status.set(text, colour)

    def heard_now(self):
        """What the Audio tab says about the sound of now, and its colour."""
        if not settings['interior_audio']:
            return 'Off: the tank sounds as the game plays it.', ui.MUTED
        others = self.tank_audio.heard_nearby()
        nearby = '%d nearby tank%s' % (others, '' if others == 1 else 's') if others else ''
        if self.tank_audio.audition is not None:
            return 'You hear ' + self.tank.name(self.tank_audio.number)[:36] + ('  + ' + nearby if nearby else ''), ui.ACCENT
        if nearby:
            return 'You hear ' + nearby, ui.ACCENT
        own = None if settings['others'] else vehicle(own_tank())
        if own is not None and destroyed(own):
            return 'Your tank is destroyed, so it is silent.', ui.MUTED
        return 'Fly within %.1f m of %s to hear it.' % (settings['heard'], 'a tank' if settings['others'] else 'your tank'), ui.MUTED

    def reset_audio(self):
        settings.update((name, DEFAULTS[name]) for name in options.AUDIO)
        self.update_tank_audio()
        self.save_settings()

    def flip_others(self):
        """Only the tank that recorded the replay, or every tank."""
        settings['others'] = not settings['others']
        if not settings['others'] and self.tank.number not in (0, own_tank()):
            self.tank.choose(own_tank())
        self.open_window()

    def release_tank_audio(self):
        if not self.tank_audio.active:
            return
        handler = _host._get_input_handler()
        mode = getattr(handler, 'ctrlModeName', None) or 'video'
        attached = getattr(BigWorld.player(), 'getVehicleAttached', None)
        vehicle = attached() if callable(attached) and mode != 'video' else None
        self.tank_audio.clear(mode, getattr(vehicle, 'id', 0))

    def mouse(self, now):
        player = BigWorld.player()
        ctrl = bool(BigWorld.isKeyDown(Keys.KEY_LCONTROL) or BigWorld.isKeyDown(Keys.KEY_RCONTROL))
        if not ctrl:
            self.hold_cursor(False)
        elif not player.isForcedGuiControlMode():
            self.hold_cursor(True)
        cursor = bool(player.isForcedGuiControlMode())
        had_cursor = self.launcher.visible
        self.launcher.show(cursor)
        if not cursor and not had_cursor and now < self.ui_check and not self.was_down:
            return False
        self.ui_check = now + 0.065
        position = GUI.mcursor().position
        down = bool(BigWorld.isKeyDown(Keys.KEY_LEFTMOUSE))
        covered = self.window is not None and self.window.under(position[0], position[1])
        for panel in (self.launcher, self.window):
            if panel is not None and panel.visible:
                if cursor and not (covered and panel is self.launcher):
                    panel.tick(position[0], position[1], down)
                else:
                    panel.idle()
        if cursor and down and not self.was_down and not covered and self.window is not None and settings['tab'] == 'Tank' and settings['others'] \
                and not self.launcher.under(position[0], position[1]):
            _safely('choosing a tank', lambda: self.pick(position[0], position[1]))
        self.was_down = down
        return True

    def hold_cursor(self, on):
        """Ctrl shows the cursor in a replay. This is for when the game doesn't do it itself."""
        if self.our_cursor != on:
            self.our_cursor = on
            player = BigWorld.player()
            if player is not None:
                player.setForcedGuiControlMode(GUI_CTRL_MODE_FLAG.CURSOR_ATTACHED | GUI_CTRL_MODE_FLAG.CURSOR_VISIBLE
                                               if on else GUI_CTRL_MODE_FLAG.CURSOR_DETACHED)

    def steady(self, camera, before, dt):
        strength = 0.0 if settings['fixed'] else settings['shake'] * _host._zoom_scale()
        if self.film.fly(dt):
            self.glide = motion.Glide()
            if self.tank.mode == 'Look':
                self.tank.follow(camera, before, dt)
            self.shake(camera, strength, dt, self.film.path['tank'])
            return
        if settings['smooth'] < 0.01 and strength == 0.0 and not any(self.glide.left) and not any(self.glide.velocity) and not self.tank.mode and self.impulse.idle:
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

    def shake(self, camera, strength, dt=0.0, path_tank=0):
        """Only what is shown moves. The camera itself stays where it is.

        The hand that holds the camera keeps real time. Shots and the tank belong to the world, so they follow its speed."""
        world_dt = dt * self.time.pace()
        tremor = self.adrenaline.step(dt, world_dt)  # the operator calms down in real time
        turn, shaken = camera._ypr, motion.shake(_clock(), strength * (1.0 + 0.6 * tremor), tremor)
        imp_pos, imp_ypr = self.impulse.step(world_dt)
        self.punch.step(world_dt)
        mounted = self.tank.mode in ('Ride', 'Cupola')
        amount = settings['motion'] if mounted or path_tank else 0.0
        sample = self.tank.reaction_pose(path_tank) if amount else None
        movement = self.tank_motion.step(sample, world_dt)
        position = [a + b * amount for a, b in zip(imp_pos, movement[:3])]
        angles = [a + b * amount for a, b in zip(imp_ypr, movement[3:])]
        camera._setupCameraViewProvider(
            Math.Vector3(turn.x + shaken[0] + angles[0], turn.y + shaken[1] + angles[1], turn.z + shaken[2] + angles[2]),
            Math.Vector3(camera._position.x + position[0], camera._position.y + position[1], camera._position.z + position[2]))

    def calm(self):
        """Every reaction stops: a jump in time, another camera, or a reset."""
        self.impulse.clear()
        self.punch.clear()
        self.adrenaline = motion.Adrenaline()
        self.flora_times = []

    def flora(self, pos, caliber):
        """Blow the vegetation around a blast away: near the camera only, and a few times a second at most,
        so an autocannon does not fill the scene. The size follows the caliber."""
        if settings['impact'] <= 0.01 or _host._is_time_warp_in_progress():
            return
        cam, cpos = self._camera_place()
        if cam is None or motion.length(cpos, pos) > FLORA_REACH:
            return
        now = _clock()
        self.flora_times = [t for t in self.flora_times if now - t < 1.0]
        if len(self.flora_times) >= FLORA_PER_SECOND or (self.flora_times and now - self.flora_times[-1] < FLORA_GAP):
            return
        self.flora_times.append(now)
        _host._spawn_flora('small' if caliber < 60.0 else 'medium' if caliber < 130.0 else 'large', pos)

    def kick(self, position, angles, omega, zeta, delay=0.0, layer=motion.WEIGHT, lasting=1.0):
        """A hand-held camera sways with the blast. A fixed mount (hull or tripod) rattles and flexes instead.

        `lasting` stretches the movement in time and keeps how far it goes."""
        stretch = math.sqrt(lasting)
        position, angles = (tuple(value / stretch for value in values) for values in (position, angles))
        omega, zeta = omega / stretch, zeta / stretch
        if settings['fixed']:
            if layer == motion.WEIGHT:
                position = tuple(value * 0.8 for value in position)
                angles = tuple(value * 0.55 for value in angles)
                omega *= 1.5
                zeta = 0.68
            elif layer == motion.TRANSIENT:
                position = tuple(value * 1.4 for value in position)
                angles = tuple(value * 1.3 for value in angles)
            else:
                angles = tuple(value * 0.6 for value in angles)
        elif layer == motion.TRANSIENT:
            position = tuple(value * 0.7 for value in position)  # arms take the sharpest part
        self.impulse.kick(position, angles, delay, omega, zeta, layer)

    def tremble(self, amp, caliber, delay=0.0):
        self.impulse.tremble(amp * (0.6 if settings['fixed'] else 1.0), caliber, delay)

    def _blast_layers(self, amp, toward, side, delay_ground, delay_air, close, lasting=1.0):
        """The fast layers of a blast `amp` strong: a thump through the ground, then the push of the air."""
        rx, ry, rz = toward
        hz = 2.0 * math.pi
        if delay_ground is not None:
            self.kick((0.0, 0.9 * amp, 0.0), (0.0, -0.5 * amp, 0.25 * side * amp),
                      hz * motion.CONCUSSION_HZ * 1.2, 0.3, delay_ground, motion.CONCUSSION, lasting)
        self.kick((rx * 1.2 * amp, (0.2 + 0.4 * ry) * amp, rz * 1.2 * amp), (0.3 * side * amp, -0.35 * amp, 0.9 * side * amp),
                  hz * motion.CONCUSSION_HZ, 0.3, delay_air, motion.CONCUSSION, lasting)
        if close:
            snap = min(1.5, amp) * close
            self.kick((rx * 0.8 * snap, 0.5 * snap, rz * 0.8 * snap), (0.9 * side * snap, -0.6 * snap, 1.1 * side * snap),
                      hz * motion.TRANSIENT_HZ, 0.16, delay_air, motion.TRANSIENT, lasting)

    def _startle(self, amount, widest_degrees, delay=0.0):
        """The operator flinches and the lens punches a little wider, then springs back."""
        if amount <= 0.0:
            return
        self.adrenaline.excite(min(1.0, amount), delay)
        _safely('cinema camera', lambda: self.cinema.pulse(min(1.0, amount)))
        self.punch.kick(math.radians(min(1.8, max(0.3, widest_degrees * amount))), delay)

    def fov_punch(self):
        return self.punch.x

    def _camera_place(self):
        cam = self.camera()
        if cam is None or not hasattr(cam, '_position'):
            return None, None
        return cam, (float(cam._position.x), float(cam._position.y), float(cam._position.z))

    def _reacting(self):
        return self.free and settings['impact'] > 0.01 and not _host._is_time_warp_in_progress()

    def on_shot(self, veh_id, pos, direction, caliber):
        if not self._reacting():
            return
        cam, cpos = self._camera_place()
        if cam is None:
            return
        dist = motion.length(cpos, pos)
        mounted = self.tank.mode in ('Ride', 'Cupola') and self.tank.number == veh_id
        scale = motion.bore(caliber) ** 1.2 * settings['impact'] * 1.4
        lasting, far = motion.lasting(caliber), motion.reach(caliber)
        yaw = float(cam._ypr.x)
        if mounted:
            dx, dy, dz = direction
            side = dx * math.cos(yaw) - dz * math.sin(yaw)
            forward = dx * math.sin(yaw) + dz * math.cos(yaw)
            self.kick((-dx * 2.3 * scale, (0.48 - dy * 2.3) * scale, -dz * 2.3 * scale),
                      (-0.45 * side * scale, -1.15 * forward * scale, 0.7 * side * scale), omega=23.0, zeta=0.4,
                      lasting=lasting)
            # The breech slams back: a crisp snap on top of the heavy squat of the suspension.
            self.kick((-dx * 0.9 * scale, 0.5 * scale, -dz * 0.9 * scale), (0.4 * side * scale, -1.2 * scale, 0.8 * side * scale),
                      2.0 * math.pi * motion.TRANSIENT_HZ, 0.16, layer=motion.TRANSIENT, lasting=lasting)
            self.tremble(0.6 * scale, caliber)
            self._startle(0.35 * scale, 0.9)
        elif dist < far:
            falloff = motion.distance_fade(dist, far) / (1.0 + (dist / 32.0) ** 1.6)
            delay = 0.0 if dist < 8.0 else dist / motion.AIR_WAVE
            rx, ry, rz = ((cpos[i] - pos[i]) / max(0.5, dist) for i in range(3))
            forward = max(0.0, rx * direction[0] + ry * direction[1] + rz * direction[2])
            amp = scale * falloff * (0.8 + 0.45 * forward)
            side = rx * math.cos(yaw) - rz * math.sin(yaw)
            self.kick((rx * 1.8 * amp, (0.8 * ry + 0.48) * amp, rz * 1.8 * amp),
                      (0.35 * side * amp, -0.78 * amp, 0.5 * side * amp), delay=delay, omega=18.0, zeta=0.44, lasting=lasting)
            # A muzzle blast travels through the air only.
            self._blast_layers(0.6 * amp, (rx, ry, rz), side, None, delay, max(0.0, 1.0 - dist / 30.0), lasting)
            self.tremble(amp, caliber, delay)
            if dist < 40.0:
                self._startle(amp * (1.0 - dist / 40.0), 1.2, delay)

    def on_flyby(self, veh_id, start, velocity, caliber):
        """A shell that passes close cracks past the camera: a sharp whip away from it when it goes by."""
        if not self._reacting():
            return
        cam, cpos = self._camera_place()
        if cam is None or motion.length(cpos, start) < 15.0:
            return  # fired right next to the camera: the muzzle blast covers it
        if self.tank.mode in ('Ride', 'Cupola') and self.tank.number == veh_id:
            return
        passing = motion.closest_approach(start, velocity, cpos)
        if passing is None or not 1.0 <= passing[1] <= 14.0:
            return
        seconds, miss = passing
        nearest = [s + v * seconds for s, v in zip(start, velocity)]
        away = [(c - n) / max(0.01, miss) for c, n in zip(cpos, nearest)]
        yaw = float(cam._ypr.x)
        side = away[0] * math.cos(yaw) - away[2] * math.sin(yaw)
        amp = motion.bore(caliber) * settings['impact'] * (1.0 - miss / 14.0) ** 1.5 * 1.6
        lasting = motion.lasting(caliber)
        self.kick((away[0] * 0.8 * amp, away[1] * 0.5 * amp, away[2] * 0.8 * amp), (-1.6 * side * amp, -0.3 * amp, 2.2 * side * amp),
                  2.0 * math.pi * motion.TRANSIENT_HZ, 0.18, seconds, motion.TRANSIENT, lasting)
        self.kick((away[0] * 0.4 * amp, 0.0, away[2] * 0.4 * amp), (-0.4 * side * amp, 0.0, 0.6 * side * amp),
                  2.0 * math.pi * motion.CONCUSSION_HZ, 0.3, seconds, motion.CONCUSSION, lasting)
        self.adrenaline.excite(min(1.0, 0.8 * amp), seconds)

    def on_hit(self, veh_id, pos, direction, caliber):
        self._blast_impulse(veh_id, pos, caliber, 1.5, direction)

    def on_explosion(self, veh_id, pos, caliber):
        self._blast_impulse(veh_id, pos, caliber, 1.7)
        self.flora(pos, caliber)

    def on_ground_explosion(self, pos, caliber, explosive):
        """A shell that hit the ground, a rock or a wall."""
        self._blast_impulse(0, pos, caliber, 1.4 if explosive else 0.8, ground=True)
        self.flora(pos, caliber if explosive else caliber * 0.6)

    def on_destroyed(self, veh_id, pos, ammo_rack):
        """A tank blows up: a heavy blast, then the second wave of what burns inside."""
        self.flora(pos, 200.0)
        mult = 4.5 if ammo_rack else 3.0
        self._blast_impulse(veh_id, pos, 150.0, mult, ground=True)
        self._blast_impulse(veh_id, pos, 120.0, mult * 0.45, ground=True, later=0.22)

    def _blast_impulse(self, veh_id, pos, caliber, mult, direction=None, ground=False, later=0.0):
        if not self._reacting():
            return
        cam, cpos = self._camera_place()
        if cam is None:
            return
        dist = motion.length(cpos, pos)
        mounted = self.tank.mode in ('Ride', 'Cupola') and self.tank.number == veh_id
        scale = motion.bore(caliber) ** 1.1 * settings['impact'] * mult
        lasting, far = motion.lasting(caliber), motion.reach(caliber)
        yaw = float(cam._ypr.x)
        if mounted or dist < 8.0:
            dx, dy, dz = direction or tuple((eye - source) / max(0.5, dist) for eye, source in zip(cpos, pos))
            side = dx * math.cos(yaw) - dz * math.sin(yaw)
            forward = dx * math.sin(yaw) + dz * math.cos(yaw)
            self.kick((dx * 1.6 * scale, (0.65 + dy) * scale, dz * 1.6 * scale),
                      (0.48 * side * scale, -(0.3 + 0.75 * forward) * scale, -0.85 * side * scale),
                      omega=21.0, zeta=0.44, delay=later, lasting=lasting)
            self._blast_layers(0.8 * scale, (dx, dy, dz), side, later if ground else None, later, 1.0, lasting)
            self.tremble(scale, caliber, later)
            self._startle(0.5 * scale, 1.2, later + (0.0 if mounted else dist / motion.AIR_WAVE))
        elif dist < far:
            falloff = motion.distance_fade(dist, far) / (1.0 + (dist / 23.0) ** 1.5)
            delay = later + dist / motion.AIR_WAVE
            rx, ry, rz = ((cpos[i] - pos[i]) / max(0.5, dist) for i in range(3))
            amp = scale * falloff
            side = rx * math.cos(yaw) - rz * math.sin(yaw)
            self.kick((rx * 1.6 * amp, (0.8 * ry + 0.44) * amp, rz * 1.6 * amp),
                      (0.18 * amp, -0.56 * amp, 0.36 * amp), delay=delay, omega=20.0, zeta=0.42, lasting=lasting)
            thump = later + (0.0 if dist < 12.0 else dist / motion.GROUND_WAVE) if ground else None
            self._blast_layers(0.7 * amp, (rx, ry, rz), side, thump, delay, max(0.0, 1.0 - dist / 30.0), lasting)
            self.tremble(amp, caliber, delay)
            if dist < 45.0:
                self._startle(amp * (1.0 - dist / 45.0), 1.4, delay)

    def camera(self):
        return _host._get_video_camera(_host._get_input_handler())

    def lock_on(self):
        camera = self.camera()
        try:
            self.tank.lock(camera._position, motion.forward(camera._ypr.x, camera._ypr.y))
        except LookupError:
            _host._notify('WOT G.I.M: point the camera at a tank first' if settings['others'] else 'WOT G.I.M: your tank is not here now')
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
            if self.clean_hud is None:
                actual = _host._hud_visible()
                self.clean_hud = self.look['hud'] if actual is None else actual
            self.reopen = self.reopen or self.window is not None
            self.hold_cursor(False)
            self.close_window()
            if self.launcher is not None:
                self.launcher.show(False)
            _host._set_hud_visible(False)
        elif not self.film.active:
            self.show_countdown('')
            if self.clean_hud is not None:
                self.look['hud'] = self.clean_hud
                _host._set_hud_visible(self.clean_hud)
                self.clean_hud = None
            if self.awake and self.reopen:
                self.toggle_window()
        if self.awake:
            self.draw_frame()

    def show_countdown(self, text):
        if self.count is None:
            if not text:
                return
            self.count = ui.Panel(GUI.screenResolution())
            ui.Label(self.count, self.count.screen.width / self.count.screen.scale / 2.0, 420, text, style='big', side='CENTER')
        self.count.parts[0].set(text)

    def refresh_countdown(self):
        if self.count is not None:
            text = self.count.parts[0].text
            self.count.close()
            self.count = None
            self.show_countdown(text)

    def fly(self, recording):
        if self.film.active:
            self.film.stop()
        else:
            self.film.play(recording)

    def change_path(self, action):
        """Any change to the path, then the list again."""
        if self.film.active:
            self.film.stop()
        result = action()
        if self.window is not None:
            self.open_window()
        return result

    def add_point(self):
        if not _host._in_video_mode():
            _host._notify('WOT G.I.M: open the free camera first (F3)')
            return
        if self.change_path(self.film.add):
            _host._notify('WOT G.I.M: point %d of %d saved' % (self.film.selected + 1, len(self.film.points)))

    # --- settings ---

    def save_settings(self):
        _host._write_json(_file('studio.json'), settings)

    def load_start(self):
        """Begin this replay with the settings the player saved."""
        saved = _host._read_json(_file('defaults.json'), {})
        look = _stored_look(saved.get('look'))
        if look is not None:
            self.look.update(look)
        blur = _stored_look(saved.get('cupola'))
        if blur is not None:
            self.other_blur.update((name, blur[name]) for name in BLUR if name in blur)
        if isinstance(saved.get('tank'), dict):
            self.tank.use(saved['tank'])
        flying = saved.get('flying')
        if isinstance(flying, float) and FLYING[0] <= flying <= FLYING[1]:
            self.saved_flying = flying

    def save_start(self):
        """Every replay from now on starts like this one is now."""
        other = dict(self.look, **self.other_blur)
        look, cupola = (other, self.look) if self.in_cupola else (self.look, other)
        sensor = getattr(self.camera() if self.free else None, '_movementSensor', None)
        if sensor is not None:
            self.saved_flying = min(FLYING[1], max(FLYING[0], float(sensor.sensitivity)))
        self.save_settings()
        _host._write_json(_file('defaults.json'), {
            'look': _stored_look(look), 'cupola': _stored_look(cupola), 'tank': self.tank.options(), 'flying': self.saved_flying})
        _host._notify('WOT G.I.M: settings saved. Every replay starts with them')

    def free_camera(self):
        _safely('free camera', _host._toggle_free_camera)

    def reset_camera(self):
        config = ('mouse', 'smooth', 'fixed', 'shake', 'impact', 'motion')
        settings.update((name, DEFAULTS[name]) for name in config)
        camera = self.camera()
        if self.fly_default is not None and camera is not None and hasattr(camera, '_movementSensor'):
            camera._movementSensor.sensitivity = self.fly_default
        self.glide = motion.Glide()
        self.calm()
        self.tank_motion.clear()
        _host._reset_video_fov()
        _host._reset_video_roll()
        self.save_settings()

    # --- film look ---

    def look_defaults(self):
        return dict(blur=False, blur_mode='Both', auto='Centre', focus=15.0, half_depth=0.0, strength=0.5,
                    vignette=0.0, bars='', grid=False, hud=self.hud_baseline is not False,
                    cinema_sharpen=0.0, **dict(cinema.film('Off'), **dict((name, 1.0) for name in COLOUR)))

    @staticmethod
    def cupola_blur():
        """From the hatch, what is near is softly out of focus."""
        return dict(blur=True, blur_mode='Near', auto='', focus=FOCUS[0], half_depth=0.0, strength=0.0)

    def swap_blur(self):
        """Cupola has its own blur. Each view gets back what it had."""
        self.in_cupola = not self.in_cupola
        shown = dict((name, self.look[name]) for name in BLUR)
        self.look.update(self.other_blur)
        self.other_blur = shown
        self.apply_blur(self.look)

    def apply_blur(self, look):
        self.focus_check, self._af_target = 0.0, None
        if self.comparing:
            return
        self.effects.blur_background(look['blur'], look['focus'], look['strength'], look['blur_mode'], look['half_depth'])

    def load_looks(self):
        saved = _host._read_json(_file('looks.json'), {})
        looks = dict((slot, _stored_look(saved.get(slot))) for slot in LOOKS)
        self.looks = dict((slot, look) for slot, look in looks.items() if look is not None)

    def press_look(self, slot):
        """Save the look of now here, or put on the one that is here."""
        if self.saving_look:
            self.saving_look = False
            self.looks[slot] = _stored_look(self.look)
            self.open_window()
            _host._write_json(_file('looks.json'), self.looks)
        elif slot not in self.looks:
            _host._notify('WOT G.I.M: nothing is saved here yet. Press Save first, then the number')
        else:
            problems = self.effects.restore(('blur', 'vignette') + COLOUR)
            self.look.update(self.looks[slot], half_depth=0.0)
            self.apply_look()
            self.draw_frame()
            if problems:
                raise RuntimeError('; '.join(problems))

    def reapply_look(self):
        self.apply_look()
        _host._set_hud_visible(not self.hidden() and self.look['hud'])

    def apply_look(self):
        look = self.look
        _safely('blur', lambda: self.apply_blur(look))
        self.update_cinema()
        if look['vignette']:
            _safely('dark edges', lambda: self.effects.vignette(look['vignette']))
        for name in COLOUR:
            if look[name] != 1.0:
                _safely(name, lambda name=name: self.effects.colour(name, look[name]))

    def compare(self, held):
        self.comparing = held
        if held:
            self.cinema.remove()
            self.effects.restore(('blur', 'vignette') + COLOUR)
        elif self.awake:
            self.apply_look()
        if self.frame is not None:
            self.frame.show(not held)

    def update_cinema(self):
        _safely('cinema camera', lambda: self.cinema.show(self.look) if self.awake and not self.comparing else self.cinema.remove())

    def focus_target(self):
        """(distance, half depth) the automatic focus wants, or None while its tank is out of sight."""
        far, half_depth = FOCUS[1], 0.0
        if self.look['auto'] == 'Tank':
            bounds = self.tank.focus_bounds()
            if bounds is None:
                return None
            far, half_depth = bounds
        else:
            ahead = hit_cross(ignore=(self.tank.number,) if self.in_cupola else ())  # not its own gun or roof
            if ahead is not None:
                far = ahead[0]
        return min(FOCUS[1], max(FOCUS[0], far)), half_depth

    def focus_now(self):
        """The distance a new point saves. Automatic focus is measured, as it may be off or still on its way."""
        target = self.focus_target() if self.look['auto'] else None
        return float(self.look['focus'] if target is None else target[0])

    def focus_ahead(self, dt, now):
        if now >= self.focus_check:
            self.focus_check = now + 0.04
            target = self.focus_target()
            if target and self._af_target:
                old = self._af_target[0]
                if abs(target[0] - old) < max(0.15, 0.03 * old):
                    target = old, target[1]
            self._af_target = target
        target = self._af_target
        if target is None:
            return  # out of sight: stay where the focus was
        wanted, half_depth = target
        focus = motion.ease(self.look['focus'], wanted, 0.2, dt)
        if focus != self.look['focus'] or abs(half_depth - self.look['half_depth']) > 0.05:
            self.effects.blur_background(True, focus, self.look['strength'], self.look['blur_mode'], half_depth)
            self.look['focus'] = focus
            self.look['half_depth'] = half_depth

    def set_focus(self, focus):
        if abs(focus / self.look['focus'] - 1.0) > 0.002 or self.look['half_depth']:
            self.effects.blur_background(True, focus, self.look['strength'], self.look['blur_mode'], 0.0)
            self.look['focus'], self.look['half_depth'] = focus, 0.0

    def show_hud(self, visible):
        if self.look['hud'] != visible:
            self.hud_changed = True
            self.look['hud'] = visible
            _host._set_hud_visible(visible)

    def restore_hud(self):
        if self.clean_hud is not None:
            _host._set_hud_visible(self.clean_hud)
        elif self.hud_changed:
            _host._set_hud_visible(self.hud_baseline is not False)

    def reset_film(self):
        self.look.update(cinema.stored({}))
        self.update_cinema()
        self.open_window()

    def reset_look(self):
        defaults = self.look_defaults()
        self.other_blur = self.cupola_blur()
        if self.in_cupola:
            self.other_blur = dict((name, defaults[name]) for name in BLUR)
            defaults.update(self.cupola_blur())
        problems = self.effects.restore(('blur', 'vignette') + COLOUR)
        for problem in problems:
            name = problem.split(':', 1)[0]
            for key in BLUR if name == 'blur' else (name,):
                defaults[key] = self.look[key]
        self.show_hud(defaults['hud'])
        self.look.update(defaults)
        self.update_cinema()
        if self.look['blur']:
            self.apply_blur(self.look)
        self.draw_frame()
        if problems:
            raise RuntimeError('; '.join(problems))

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
        frame.show(not self.comparing)
