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
from . import options
from . import panel as ui
from .effects import COLOUR, Effects, Time, hit
from .film import Film
from .options import BARS, BLUR, DEFAULTS, FOCUS, LIMITS, LOOKS, settings
from .tabs import FLYING, Tabs
from .tank import Tank, TankAudio, clear_cache, destroyed, own_tank, vehicle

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
    return look


class _Store(object):
    """movies.json: the paths of every battle."""

    def load(self):
        return _host._read_json(_file('movies.json'), {})

    def save(self, saved):
        _host._write_json(_file('movies.json'), saved)


class _Studio(Tabs):
    safely = staticmethod(_safely)

    def __init__(self):
        self.host = _host
        self.awake, self.our_cursor, self.reopen, self.free = False, False, False, False
        self.launcher = self.window = self.frame = self.count = None
        self.effects, self.time, self.glide, self.impulse = Effects(), Time(), motion.Glide(), motion.Impulse()
        self.tank_motion = motion.TankMotion()
        self.tank_audio = TankAudio()
        self.audio_check = self.audio_at = 0.0
        self.tank_status = self.audio_status = None
        self.last = _clock()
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
        self.audio_check = 0.0
        if self.free and not self.resume_free:
            self.remember_camera()
        self.launcher = ui.Panel(GUI.screenResolution(), 60.0, 130.0, 130.0, 40.0)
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
        self.impulse.clear()
        self.tank_motion.clear()
        _safely('tank audio', self.release_tank_audio)
        self.hold_cursor(False)
        self.close_window()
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
        try:
            if _host._is_time_warp_in_progress() or not _ready():
                self.suspend()
                self.resume()
                return
            self.follow()
            if self.awake and self.callback is None:
                self.callback = _host._schedule_cb(0.0, self.tick, True)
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
            self.impulse.clear()
            _safely('free camera', self.restore_camera)
            in_video = _host._in_video_mode()
        self.left_free = False
        if self.free != in_video:
            self.free = in_video
            self.glide = motion.Glide()
            self.impulse.clear()
            self.tank_motion.clear()
            self.tank.suspend()
            if not self.free:
                _safely('tank audio', self.release_tank_audio)
            if self.window is not None:
                self.open_window()
        if not self.hidden():
            hud = _host._hud_visible()
            if hud is not None:
                self.look['hud'] = hud
            self.mouse()
            if not self.awake:
                return
            if self.tank_status is not None:
                _safely('tank status', lambda: self.tank_status.set(self.tank.status()))
            if self.audio_status is not None:
                _safely('audio status', self.show_heard)
        resolution = tuple(GUI.screenResolution())
        if self.frame is not None and resolution != (self.frame.screen.width, self.frame.screen.height):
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
        if self.look['blur'] and self.look['auto'] and not self.film.focusing:
            _safely('automatic focus', lambda: self.focus_ahead(dt))
        if self.free and not self.resume_free:
            self.remember_camera()
            if now >= self.audio_check:
                self.audio_check = now + 0.1
                _safely('tank audio', self.update_tank_audio)

    def update_tank_audio(self):
        now = _clock()
        seconds, self.audio_at = (now - self.audio_at) * self.time.pace(), now
        camera = self.camera() if settings['interior_audio'] else None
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
        if self.tank_audio.audition is not None:
            return 'You hear ' + self.tank.name(self.tank_audio.number)[:36], ui.ACCENT
        own = None if settings['others'] else vehicle(own_tank())
        if own is not None and destroyed(own):
            return 'Your tank is destroyed, so it is silent.', ui.MUTED
        return 'Fly within %.1f m of %s to hear it.' % (settings['heard'], 'a tank' if settings['others'] else 'your tank'), ui.MUTED

    def reset_audio(self):
        settings.update((name, DEFAULTS[name]) for name in ('interior_audio', 'turret', 'tracks', 'engine', 'idle', 'heard'))
        self.update_tank_audio()
        self.save_settings()

    def flip_others(self):
        """Only the tank that recorded the replay, or every tank."""
        settings['others'] = not settings['others']
        if not settings['others'] and self.tank.number not in (0, own_tank()):
            self.tank.choose(own_tank())
        self.save_settings()
        self.open_window()

    def release_tank_audio(self):
        if self.tank_audio.audition is None:
            return
        handler = _host._get_input_handler()
        mode = getattr(handler, 'ctrlModeName', None) or 'video'
        attached = getattr(BigWorld.player(), 'getVehicleAttached', None)
        vehicle = attached() if callable(attached) and mode != 'video' else None
        self.tank_audio.clear(mode, getattr(vehicle, 'id', 0))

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
        if cursor and down and not self.was_down and not covered and self.window is not None and settings['tab'] == 'Tank' and settings['others'] \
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
        turn, shaken = camera._ypr, motion.shake(_clock(), strength)
        world_dt = dt * self.time.pace()
        imp_pos, imp_ypr = self.impulse.step(world_dt)
        mounted = self.tank.mode in ('Ride', 'Cupola')
        amount = settings['motion'] if mounted or path_tank else 0.0
        sample = self.tank.reaction_pose(path_tank) if amount else None
        movement = self.tank_motion.step(sample, world_dt)
        position = [a + b * amount for a, b in zip(imp_pos, movement[:3])]
        angles = [a + b * amount for a, b in zip(imp_ypr, movement[3:])]
        camera._setupCameraViewProvider(
            Math.Vector3(turn.x + shaken[0] + angles[0], turn.y + shaken[1] + angles[1], turn.z + shaken[2] + angles[2]),
            Math.Vector3(camera._position.x + position[0], camera._position.y + position[1], camera._position.z + position[2]))

    def kick(self, position, angles, omega, zeta, delay=0.0):
        if settings['fixed']:
            # A rigid mount flexes briefly and transmits less rotation than an operator's arms.
            position = tuple(value * 0.8 for value in position)
            angles = tuple(value * 0.55 for value in angles)
            omega *= 1.5
            zeta = 0.68
        self.impulse.kick(position, angles, delay, omega, zeta)

    def on_shot(self, veh_id, pos, direction, caliber):
        if not self.free or settings['impact'] <= 0.01 or _host._is_time_warp_in_progress():
            return
        cam = self.camera()
        if cam is None or not hasattr(cam, '_position'):
            return
        cpos = (float(cam._position.x), float(cam._position.y), float(cam._position.z))
        dist = motion.length(cpos, pos)
        mounted = self.tank.mode in ('Ride', 'Cupola') and self.tank.number == veh_id
        scale = (min(220.0, max(20.0, float(caliber))) / 100.0) ** 1.2 * settings['impact'] * 1.4
        if mounted:
            dx, dy, dz = direction
            yaw = float(cam._ypr.x)
            side = dx * math.cos(yaw) - dz * math.sin(yaw)
            forward = dx * math.sin(yaw) + dz * math.cos(yaw)
            self.kick((-dx * 2.3 * scale, (0.48 - dy * 2.3) * scale, -dz * 2.3 * scale),
                      (-0.45 * side * scale, -1.15 * forward * scale, 0.7 * side * scale), omega=23.0, zeta=0.4)
        elif dist < 220.0:
            falloff = (1.0 - (dist / 220.0) ** 2) / (1.0 + (dist / 32.0) ** 1.6)
            delay = 0.0 if dist < 8.0 else dist / 343.0
            rx, ry, rz = ((cpos[i] - pos[i]) / max(0.5, dist) for i in range(3))
            forward = max(0.0, rx * direction[0] + ry * direction[1] + rz * direction[2])
            amp = scale * falloff * (0.8 + 0.45 * forward)
            yaw = float(cam._ypr.x)
            side = rx * math.cos(yaw) - rz * math.sin(yaw)
            self.kick((rx * 1.8 * amp, (0.8 * ry + 0.48) * amp, rz * 1.8 * amp),
                      (0.35 * side * amp, -0.78 * amp, 0.5 * side * amp), delay=delay, omega=18.0, zeta=0.44)

    def on_hit(self, veh_id, pos, direction, caliber):
        self._blast_impulse(veh_id, pos, caliber, 1.5, direction)

    def on_explosion(self, veh_id, pos, caliber):
        self._blast_impulse(veh_id, pos, caliber, 1.7)

    def _blast_impulse(self, veh_id, pos, caliber, mult, direction=None):
        if not self.free or settings['impact'] <= 0.01 or _host._is_time_warp_in_progress():
            return
        cam = self.camera()
        if cam is None or not hasattr(cam, '_position'):
            return
        cpos = (float(cam._position.x), float(cam._position.y), float(cam._position.z))
        dist = motion.length(cpos, pos)
        mounted = self.tank.mode in ('Ride', 'Cupola') and self.tank.number == veh_id
        scale = (min(220.0, max(20.0, float(caliber))) / 100.0) ** 1.1 * settings['impact'] * mult
        if mounted or dist < 8.0:
            dx, dy, dz = direction or tuple((eye - source) / max(0.5, dist) for eye, source in zip(cpos, pos))
            yaw = float(cam._ypr.x)
            side = dx * math.cos(yaw) - dz * math.sin(yaw)
            forward = dx * math.sin(yaw) + dz * math.cos(yaw)
            self.kick((dx * 1.6 * scale, (0.65 + dy) * scale, dz * 1.6 * scale),
                      (0.48 * side * scale, -(0.3 + 0.75 * forward) * scale, -0.85 * side * scale),
                      omega=21.0, zeta=0.44)
        elif dist < 180.0:
            falloff = (1.0 - (dist / 180.0) ** 2) / (1.0 + (dist / 23.0) ** 1.5)
            delay = 0.0 if dist < 12.0 else min(0.50, dist / 343.0)
            rx, ry, rz = ((cpos[i] - pos[i]) / max(0.5, dist) for i in range(3))
            amp = scale * falloff
            self.kick((rx * 1.6 * amp, (0.8 * ry + 0.44) * amp, rz * 1.6 * amp),
                      (0.18 * amp, -0.56 * amp, 0.36 * amp), delay=delay, omega=20.0, zeta=0.42)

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
        self.impulse.clear()
        self.tank_motion.clear()
        _host._reset_video_fov()
        _host._reset_video_roll()
        self.save_settings()

    # --- film look ---

    def look_defaults(self):
        return dict(blur=False, blur_mode='Both', auto='Centre', focus=15.0, half_depth=0.0, strength=0.5,
                    vignette=0.0, bars='', grid=False, hud=self.hud_baseline is not False,
                    **dict((name, 1.0) for name in COLOUR))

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
        if look['vignette']:
            _safely('dark edges', lambda: self.effects.vignette(look['vignette']))
        for name in COLOUR:
            if look[name] != 1.0:
                _safely(name, lambda: self.effects.colour(name, look[name]))

    def focus_target(self):
        """(distance, half depth) the automatic focus wants, or None while its tank is out of sight."""
        far, half_depth = FOCUS[1], 0.0
        if self.look['auto'] == 'Tank':
            bounds = self.tank.focus_bounds()
            if bounds is None:
                return None
            far, half_depth = bounds
        else:
            ahead = hit(ignore=(self.tank.number,) if self.in_cupola else ())  # not its own gun or roof
            if ahead is not None:
                far = ahead[0]
        return min(FOCUS[1], max(FOCUS[0], far)), half_depth

    def focus_now(self):
        """The distance a new point saves. Automatic focus is measured, as it may be off or still on its way."""
        target = self.focus_target() if self.look['auto'] else None
        return float(self.look['focus'] if target is None else target[0])

    def focus_ahead(self, dt):
        target = self.focus_target()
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
