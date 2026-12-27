# -*- coding: utf-8 -*-
"""Replay Free Camera & Camera Studio loader (runs inside WoT Python 2.7)."""

import json
import math
import os
import sys
import tempfile
import time

import BigWorld
import BattleReplay
import Keys
import Math
import math_utils
from AvatarInputHandler.control_modes import CTRL_MODE_NAME
from ReplayEvents import g_replayEvents
from debug_utils import LOG_WARNING
from gui import InputHandler
from gui.battle_control import avatar_getter
from gui.shared import EVENT_BUS_SCOPE, g_eventBus
from gui.shared.events import GameEvent
from helpers import dependency
from skeletons.gui.app_loader import IAppLoader

try:
    from messenger import MessengerEntry
except ImportError:
    MessengerEntry = None

try:
    from debug_utils import LOG_NOTE
except ImportError:
    LOG_NOTE = LOG_WARNING

try:
    from frameworks.wulf import WindowLayer
except ImportError:
    WindowLayer = None

try:
    from gui.Scaleform.framework import ViewTypes
except ImportError:
    ViewTypes = None


try:
    from AvatarInputHandler.VideoCamera import VideoCamera
except ImportError:
    VideoCamera = None

try:
    from Vehicle import Vehicle
except ImportError:
    Vehicle = None

try:
    from ProjectileMover import ProjectileMover
except ImportError:
    ProjectileMover = None

try:
    from gui.mods import wotgim_studio as studio
except Exception as _error:  # the free camera must work without it
    LOG_WARNING('[WOT-GIM Replay] Camera studio is not available: %s' % (_error,))
    studio = None


_FOV_DEFAULT = 1.0472
_FOV_MIN = 0.12
_FOV_MAX = 2.15
_PITCH_LIMIT = 1.52
_ROT_BASE_SPEED = 0.95
_ROT_FINE_MULT = 0.25
_VC_SENS_MIN = 0.2
_VC_SENS_MAX = 120.0
_MOUSE_LOOK = 0.5  # share of the game's own mouse speed, at the default zoom
_ZOOM_EASE = 9.0  # per second; a scroll step is 95% done after a third of a second
_clock = getattr(time, 'clock', None) or time.time  # time.time() steps by up to 16 ms on Windows

_hooked = False
_prev_mode = None
_pending_cbs = set()
_last_rot_ts = None
_desired_video_fov = None
_shown_video_fov = None  # on its way to _desired_video_fov
_orig_br_handle_mouse_event = None
_orig_br_handle_key_event = None
_orig_vc_handle_mouse_event = None
_orig_vc_update = None
_orig_projectile_add = None
_orig_veh_damage_shot = None
_orig_veh_damage_explosion = None
_orig_projectile_explosion = None
_orig_veh_death = None
_orig_veh_ammo_bay = None
_blast_prefab_hooks = []
_FLORA_PREFAB = 'content/EffectPrefabs/wotgim_replay/explosion_flora_blast_%s.prefab'
_flora_ready = {}  # size: whether the package holds that prefab


def _replay_lab_dir():
    override = os.environ.get('WOT_GIM_REPLAY_LAB_DIR')
    if override:
        return override
    base = os.environ.get('LOCALAPPDATA') or os.path.expanduser('~')
    return os.path.join(base, 'WOT-GIM', 'replay_lab')


def _ensure_dir(path):
    if path and not os.path.isdir(path):
        os.makedirs(path)


def _write_json(path, payload):
    """Save a dictionary. The previous version stays next to it as .bak."""
    # The game's Python has no ctypes, and its os.rename cannot replace a file.
    parent = os.path.dirname(path)
    _ensure_dir(parent)
    raw = json.dumps(payload, ensure_ascii=True, indent=2).encode('utf-8')
    backup = path + '.bak'
    fd, tmp = tempfile.mkstemp(dir=parent, prefix=os.path.basename(path) + '.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(raw)
        if os.path.isfile(path):
            _move_over(path, backup)
        try:
            os.rename(tmp, path)
        except Exception:
            if os.path.isfile(backup) and not os.path.isfile(path):
                os.rename(backup, path)
            raise
    finally:
        if os.path.isfile(tmp):
            os.unlink(tmp)


def _move_over(source, target):
    if os.path.isfile(target):
        os.remove(target)
    os.rename(source, target)


def _read_json(path, default=None):
    """Read a saved dictionary, or its backup. A damaged file is set aside, so it can't block the next save."""
    for name in (path, path + '.bak'):
        if not os.path.isfile(name):
            continue
        with open(name, 'rb') as saved:
            raw = saved.read()
        try:
            payload = json.loads(raw.decode('utf-8'))
            if isinstance(payload, dict):
                return payload
        except ValueError:
            pass
        _move_over(name, name + '.damaged')
        _notify('WOT G.I.M: %s was damaged. It was kept as %s.damaged' % ((os.path.basename(name),) * 2))
    return default


def _is_replay_playing():
    try:
        ctrl = getattr(BattleReplay, 'g_replayCtrl', None)
        return bool(BattleReplay.isPlaying() and not getattr(ctrl, 'isRecording', False))
    except Exception:
        return False


def _replay_variant(path):
    """The replay copy of a stock prefab path, or None. blast_wave.replay_path does the same at build time."""
    for root in ('content/EffectPrefabs/', 'content/CGFPrefabs/'):
        if path.startswith(root):
            return root + 'wotgim_replay/' + path[len(root):]
    return None


def _replay_gun_prefab(resolve, is_file):
    def wrapped(gun_effects):
        effect, exclude_tags = resolve(gun_effects)  # the game's resolver returns a pair
        if effect is None or not _is_replay_playing():
            return effect, exclude_tags
        overrides = {}
        for field in ('explosion', 'groundwave'):
            item = getattr(effect, field, None)
            variant = _replay_variant(getattr(item, 'prefab', '') or '')
            if variant and is_file(variant):
                overrides[field] = item._replace(prefab=variant)
        return (effect._replace(**overrides) if overrides else effect), exclude_tags
    return wrapped


def _hook_blast_prefabs():
    try:
        import ResMgr
    except ImportError:
        return
    is_file = getattr(ResMgr, 'isFile', None)
    if is_file is None:
        return
    modules = []
    # Both callers import the resolver by name, so changing only the helper leaves stale aliases.
    for name in ('helpers.prefab_effects', 'vehicle_extras', 'vehicle_appearance.common_tank_appearance'):
        try:
            modules.append(__import__(name, fromlist=['resolveGunPrefabEffects']))
        except ImportError:
            continue
    for module in modules:
        original = getattr(module, 'resolveGunPrefabEffects', None)
        if original is not None:
            wrapper = _replay_gun_prefab(original, is_file)
            module.resolveGunPrefabEffects = wrapper
            _blast_prefab_hooks.append((module, original, wrapper))


def _unhook_blast_prefabs():
    for module, original, wrapper in _blast_prefab_hooks:
        if module.resolveGunPrefabEffects is wrapper:
            module.resolveGunPrefabEffects = original
    del _blast_prefab_hooks[:]


def _spawn_flora(size, pos):
    """Push the vegetation around `pos` away, once. The prefab removes itself after a few seconds."""
    path = _FLORA_PREFAB % size
    if size not in _flora_ready:
        import ResMgr
        _flora_ready[size] = bool(ResMgr.isFile(path))
    if not _flora_ready[size]:
        return False
    import CGF
    CGF.loadAndCreatePrefab(path, BigWorld.player().spaceID, Math.Vector3(pos[0], pos[1], pos[2]))
    return True


def _notify(msg):
    try:
        if MessengerEntry is not None:
            gui_inst = getattr(getattr(MessengerEntry, 'g_instance', None), 'gui', None)
            add_msg = getattr(gui_inst, 'addClientMessage', None) if gui_inst is not None else None
            if callable(add_msg):
                add_msg(msg)
    except Exception as exc:
        LOG_WARNING('[WOT-GIM Replay] Client message failed: %s' % (exc,))
    try:
        LOG_NOTE('[WOT-GIM Replay] %s' % (msg,))
    except Exception:
        pass


def _schedule_cb(delay, fn, during_seek=False):
    holder = [None]

    def _runner():
        cb_id = holder[0]
        if cb_id is not None:
            _pending_cbs.discard(cb_id)
        if not during_seek and not _is_replay_playing():
            return
        try:
            fn()
        except Exception as exc:
            LOG_WARNING('[WOT-GIM Replay] Callback error: %s' % (exc,))

    cb_id = BigWorld.callback(float(delay), _runner)
    holder[0] = cb_id
    _pending_cbs.add(cb_id)
    return cb_id


def _cancel_cb(cb_id):
    if cb_id is None:
        return
    _pending_cbs.discard(cb_id)
    try:
        BigWorld.cancelCallback(cb_id)
    except Exception:
        pass


def _cancel_all_cbs():
    for cb_id in list(_pending_cbs):
        _cancel_cb(cb_id)
    _pending_cbs.clear()


def _get_input_handler():
    try:
        player = BigWorld.player()
        return getattr(player, 'inputHandler', None)
    except Exception:
        return None


def _get_replay_path():
    ctrl = getattr(BattleReplay, 'g_replayCtrl', None)
    if ctrl is not None:
        for attr in ('_BattleReplay__fileName', 'replayFileName', 'fileName', 'replayName'):
            val = getattr(ctrl, attr, None)
            if val:
                return val
    return ''


def _get_video_camera(aih):
    ctrl = getattr(aih, 'ctrl', None)
    return None if ctrl is None else (getattr(ctrl, 'camera', None) or getattr(ctrl, '_cam', None))


def _switch_to_video_mode(aih, cam_matrix=None, prev_mode=None):
    video_mode = getattr(CTRL_MODE_NAME, 'VIDEO', 'video')
    if getattr(aih, 'ctrlModeName', None) == video_mode:
        return True
    ctrl = getattr(BattleReplay, 'g_replayCtrl', None)
    if ctrl is not None and getattr(ctrl, 'isControllingCamera', False):
        try:
            ctrl.stopCameraControl()
        except Exception:
            pass
    if ctrl is not None:
        try:
            raw_ctrl = getattr(ctrl, '_BattleReplay__replayCtrl', None)
            if raw_ctrl is not None and hasattr(raw_ctrl, 'isControllingCamera'):
                raw_ctrl.isControllingCamera = False
        except Exception:
            pass
    view_m = cam_matrix if cam_matrix is not None else Math.Matrix(BigWorld.camera().matrix)
    prev = prev_mode or getattr(CTRL_MODE_NAME, 'ARCADE', 'arcade')
    had_started = hasattr(aih, '_AvatarInputHandler__isArenaStarted')
    orig_started = getattr(aih, '_AvatarInputHandler__isArenaStarted', True)
    if had_started and not orig_started:
        aih._AvatarInputHandler__isArenaStarted = True
    try:
        try:
            aih.onControlModeChanged(
                video_mode,
                camMatrix=view_m,
                transitionDuration=0.0,
                prevModeName=prev,
            )
        except TypeError:
            aih.onControlModeChanged(video_mode)
    finally:
        if had_started and not orig_started:
            aih._AvatarInputHandler__isArenaStarted = orig_started
    if getattr(aih, 'ctrlModeName', None) != video_mode:
        return False
    _show_arcade_effects()
    return True


def _show_arcade_effects():
    """The engine shows the parts of an effect by the camera mode it was last told (ControlModeStatus). No
    effect has a setting for the video camera, and our own shots kept only sniper view's small flame. So tell it
    arcade. The game writes the real mode again when it leaves the video camera."""
    try:
        import aih_constants
        import GenericComponents
        player = BigWorld.player()
        vehicle = player.getVehicleAttached() or BigWorld.entities.get(player.playerVehicleID)
        arcade = aih_constants.CTRL_MODES.index(CTRL_MODE_NAME.ARCADE)
        objects = [player.entityGameObject]
        if vehicle is not None and vehicle.appearance is not None:
            objects.append(vehicle.appearance.gameObject)
        for game_object in objects:
            status = game_object.findWrite(GenericComponents.ControlModeStatus)
            if status is not None:
                status.mode = arcade
    except Exception as error:
        LOG_WARNING('[WOT-GIM Replay] Free camera effects stay as they were: %s' % error)


def _in_video_mode():
    aih = _get_input_handler()
    return aih is not None and getattr(aih, 'ctrlModeName', None) == getattr(CTRL_MODE_NAME, 'VIDEO', 'video')


def _toggle_free_camera(notify=True):
    global _prev_mode, _desired_video_fov, _shown_video_fov
    if not _is_replay_playing():
        return
    aih = _get_input_handler()
    if aih is None:
        return
    video_mode = getattr(CTRL_MODE_NAME, 'VIDEO', 'video')
    arcade_mode = getattr(CTRL_MODE_NAME, 'ARCADE', 'arcade')
    cur_mode = getattr(aih, 'ctrlModeName', None)
    if cur_mode != video_mode:
        _prev_mode = cur_mode or arcade_mode
        if not _switch_to_video_mode(aih, prev_mode=_prev_mode):
            _prev_mode = None
            LOG_WARNING('[WOT-GIM Replay] Could not enter video mode (current=%s)' % (getattr(aih, 'ctrlModeName', None),))
            return
        _desired_video_fov = _shown_video_fov = float(BigWorld.projection().fov)
        if not notify:
            return
        try:
            ctrl = getattr(BattleReplay, 'g_replayCtrl', None)
            fn = getattr(ctrl, '_BattleReplay__showInfoMessage', None) if ctrl is not None else None
            if callable(fn):
                fn('replayFreeCameraActivated')
        except Exception:
            pass
        _notify('WOT G.I.M: Free Camera ON (WASD+QE fly, Scroll zoom, F4 Studio)')
    else:
        target_mode = _prev_mode or arcade_mode
        _prev_mode = None
        _desired_video_fov = _shown_video_fov = None
        had_started = hasattr(aih, '_AvatarInputHandler__isArenaStarted')
        orig_started = getattr(aih, '_AvatarInputHandler__isArenaStarted', True)
        need_guard = (target_mode != arcade_mode) and had_started and not orig_started
        if need_guard:
            aih._AvatarInputHandler__isArenaStarted = True
        try:
            try:
                aih.onControlModeChanged(target_mode)
            except Exception:
                aih.onControlModeChanged(arcade_mode)
        finally:
            if need_guard:
                aih._AvatarInputHandler__isArenaStarted = orig_started
        if notify:
            if studio is not None:
                studio.free_camera_left()
            _notify('WOT G.I.M: Free Camera OFF')


_battle_page = None


def _get_battle_page():
    global _battle_page
    disposed = getattr(_battle_page, 'isDisposed', False)
    if _battle_page is None or (disposed() if callable(disposed) else disposed):
        _battle_page = _find_battle_page()
    return _battle_page


def _find_battle_page():
    try:
        app_loader = dependency.instance(IAppLoader)
        if app_loader is None:
            return None
        app = None
        if hasattr(app_loader, 'getDefBattleApp'):
            app = app_loader.getDefBattleApp()
        if app is None and hasattr(app_loader, 'getApp'):
            app = app_loader.getApp()
        if app is None:
            return None
        cm = getattr(app, 'containerManager', None)
        if cm is None:
            return None
        if WindowLayer is not None:
            view = cm.getView(WindowLayer.VIEW)
            if view is not None:
                return view
        if ViewTypes is not None:
            return cm.getView(ViewTypes.VIEW)
    except Exception:
        pass
    return None


def _hud_visible():
    page = _get_battle_page()
    if page is not None and hasattr(page, 'isGuiVisible'):
        return bool(page.isGuiVisible())
    return None


def _set_hud_visible(visible):
    if not _is_replay_playing():
        return
    target = bool(visible)
    try:
        page = _get_battle_page()
        if page is not None and hasattr(page, 'isGuiVisible') and hasattr(page, '_toggleGuiVisible'):
            if bool(page.isGuiVisible()) != target:
                page._toggleGuiVisible()
    except Exception as exc:
        LOG_WARNING('[WOT-GIM Replay] SharedPage toggle failed: %s' % (exc,))
    try:
        g_eventBus.handleEvent(
            GameEvent(GameEvent.GUI_VISIBILITY, {'visible': target}),
            scope=EVENT_BUS_SCOPE.BATTLE,
        )
    except Exception as exc:
        LOG_WARNING('[WOT-GIM Replay] GUI_VISIBILITY event failed: %s' % (exc,))
    try:
        avatar_getter.setComponentsVisibility(target)
    except Exception as exc:
        LOG_WARNING('[WOT-GIM Replay] setComponentsVisibility failed: %s' % (exc,))


_K_A = getattr(Keys, 'KEY_A', None)
_K_D = getattr(Keys, 'KEY_D', None)
_K_DELETE = getattr(Keys, 'KEY_DELETE', None)
_K_E = getattr(Keys, 'KEY_E', None)
_K_F = getattr(Keys, 'KEY_F', None)
_K_INSERT = getattr(Keys, 'KEY_INSERT', None)
_K_LALT = getattr(Keys, 'KEY_LALT', None)
_K_LBRACKET = getattr(Keys, 'KEY_LBRACKET', None)
_K_LCONTROL = getattr(Keys, 'KEY_LCONTROL', None)
_K_LSHIFT = getattr(Keys, 'KEY_LSHIFT', None)
_K_Q = getattr(Keys, 'KEY_Q', None)
_K_RALT = getattr(Keys, 'KEY_RALT', None)
_K_RBRACKET = getattr(Keys, 'KEY_RBRACKET', None)
_K_RCONTROL = getattr(Keys, 'KEY_RCONTROL', None)
_K_RSHIFT = getattr(Keys, 'KEY_RSHIFT', None)
_K_S = getattr(Keys, 'KEY_S', None)
_K_W = getattr(Keys, 'KEY_W', None)


def _is_key_down(code):
    return code is not None and BigWorld.isKeyDown(code)


def _is_ctrl_down(event):
    if hasattr(event, 'isCtrlDown'):
        return bool(event.isCtrlDown())
    return bool(_is_key_down(_K_LCONTROL) or _is_key_down(_K_RCONTROL))


def _is_alt_down(event):
    if hasattr(event, 'isAltDown'):
        return bool(event.isAltDown())
    return bool(_is_key_down(_K_LALT) or _is_key_down(_K_RALT))


def _wrap_angle_pi(angle):
    return (float(angle) + math.pi) % (2.0 * math.pi) - math.pi


def _apply_vc_ypr_and_view(cam, ypr_vec, view_mat=None):
    pos_vec = getattr(cam, '_position', None)
    if pos_vec is None:
        return
    cam._ypr = ypr_vec
    if view_mat is None:
        world_mat = math_utils.createRTMatrix(ypr_vec, pos_vec)
        view_mat = Math.Matrix(world_mat)
        view_mat.invert()
    if hasattr(cam, '_setupCameraViewProvider'):
        cam._setupCameraViewProvider(ypr_vec, pos_vec)
    elif hasattr(cam, 'setViewMatrix'):
        cam.setViewMatrix(view_mat)
    raw_cam = getattr(cam, '_cam', None)
    if raw_cam is not None and hasattr(raw_cam, 'set'):
        raw_cam.set(view_mat)


def _reset_video_fov():
    global _desired_video_fov
    if not _is_replay_playing():
        return
    aih = _get_input_handler()
    video_mode = getattr(CTRL_MODE_NAME, 'VIDEO', 'video')
    if aih is None or getattr(aih, 'ctrlModeName', None) != video_mode:
        return
    _desired_video_fov = _FOV_DEFAULT
    _notify('WOT G.I.M: FOV reset (60 deg)')


def _reset_video_roll():
    if not _is_replay_playing():
        return
    aih = _get_input_handler()
    video_mode = getattr(CTRL_MODE_NAME, 'VIDEO', 'video')
    if aih is None or getattr(aih, 'ctrlModeName', None) != video_mode:
        return
    cam = _get_video_camera(aih)
    if cam is None or not hasattr(cam, '_ypr'):
        return
    cur = cam._ypr
    _apply_vc_ypr_and_view(cam, Math.Vector3(float(cur.x), float(cur.y), 0.0))
    _notify('WOT G.I.M: Roll leveled (0 deg)')


def _handle_video_scroll(dz, cam=None):
    global _desired_video_fov
    if not _is_replay_playing() or not dz:
        return False
    aih = _get_input_handler()
    if aih is None or getattr(aih, 'ctrlModeName', None) != getattr(CTRL_MODE_NAME, 'VIDEO', 'video'):
        return False
    steps = max(-4.0, min(4.0, float(dz) / 120.0)) if abs(dz) >= 20 else (1.0 if dz > 0 else -1.0)
    alt_down = _is_key_down(_K_LALT) or _is_key_down(_K_RALT)
    shift_down = _is_key_down(_K_LSHIFT) or _is_key_down(_K_RSHIFT)
    if not alt_down:
        base = 0.975 if shift_down else 0.91
        cur_fov = float(_desired_video_fov if _desired_video_fov is not None else BigWorld.projection().fov)
        new_fov = max(_FOV_MIN, min(_FOV_MAX, cur_fov * (base ** steps)))
        _desired_video_fov = new_fov
        if cam is None:
            cam = _get_video_camera(aih)
        if cam is not None:
            zoom_sensor = getattr(cam, '_zoomSensor', None)
            if zoom_sensor is not None and hasattr(zoom_sensor, 'currentVelocity'):
                try:
                    zoom_sensor.currentVelocity = 0.0
                except Exception:
                    pass
    else:
        cam = cam or _get_video_camera(aih)
        sensor = getattr(cam, '_movementSensor', None) if cam is not None else None
        if sensor is not None and hasattr(sensor, 'sensitivity'):
            sensor.sensitivity = max(_VC_SENS_MIN, min(_VC_SENS_MAX, float(sensor.sensitivity) * (1.15 ** steps)))
    return True


def _zoom_scale():
    """How much smaller the view is than at the default zoom: 1.0 or less."""
    fov = float(BigWorld.projection().fov)
    return min(1.0, math.tan(fov * 0.5) / math.tan(_FOV_DEFAULT * 0.5))


def _ease_video_fov(dt):
    """Move the zoom part of the way to where the player scrolled."""
    global _shown_video_fov
    if _shown_video_fov is None:
        _shown_video_fov = float(BigWorld.projection().fov)
    left = math.log(_shown_video_fov / _desired_video_fov) * math.exp(-dt / (1.0 / _ZOOM_EASE + (0.0 if studio is None else studio.zoom_delay())))
    _shown_video_fov = _desired_video_fov * math.exp(left) if abs(left) > 1e-4 else _desired_video_fov
    punch = 0.0 if studio is None else studio.fov_punch()
    BigWorld.projection().fov = max(_FOV_MIN, min(_FOV_MAX, _shown_video_fov + punch))


def _wrapped_br_handle_mouse_event(self, dx, dy, dz):
    if _replay_controls_active() and dz:
        if _handle_video_scroll(dz):
            if not dx and not dy:
                return True
            if _orig_br_handle_mouse_event is not None:
                return _orig_br_handle_mouse_event(self, dx, dy, 0)
            return False
    if _orig_br_handle_mouse_event is not None:
        return _orig_br_handle_mouse_event(self, dx, dy, dz)
    return False


def _wrapped_br_handle_key_event(self, is_down, key, mods, is_repeat, event=None):
    if studio is not None and _replay_controls_active() and studio.on_key(is_down, key, is_repeat):
        return True
    return _orig_br_handle_key_event(self, is_down, key, mods, is_repeat, event)


def _wrapped_vc_handle_mouse_event(self, dx, dy, dz):
    if not _replay_controls_active():
        if _orig_vc_handle_mouse_event is not None:
            return _orig_vc_handle_mouse_event(self, dx, dy, dz)
        return None
    if dz:
        _handle_video_scroll(dz, cam=self)
    if _orig_vc_handle_mouse_event is not None:
        speed = _MOUSE_LOOK if studio is None else studio.settings['mouse']
        look = speed * _zoom_scale()  # so the picture moves equally far on screen at every zoom
        return _orig_vc_handle_mouse_event(self, dx * look, dy * look, 0)
    return None


def _wrapped_vc_update(self):
    global _last_rot_ts, _desired_video_fov, _shown_video_fov
    if not _replay_controls_active():
        if _orig_vc_update is not None:
            return _orig_vc_update(self)
        return None

    now = _clock()
    if _last_rot_ts is None:
        dt = 0.0
    else:
        dt = max(0.0, min(0.1, float(now - _last_rot_ts)))
    _last_rot_ts = now

    aih = _get_input_handler()
    video_mode = getattr(CTRL_MODE_NAME, 'VIDEO', 'video')
    if aih is None or getattr(aih, 'ctrlModeName', None) != video_mode:
        if _orig_vc_update is not None:
            return _orig_vc_update(self)
        return None

    if studio is not None:
        studio.wake()
    before = [None if v is None else Math.Vector3(v.x, v.y, v.z)  # copies: the game moves these in place
              for v in (getattr(self, '_position', None), getattr(self, '_ypr', None))]

    zoom_sensor = getattr(self, '_zoomSensor', None)
    zoom_vel = float(getattr(zoom_sensor, 'currentVelocity', 0.0) or 0.0) if zoom_sensor is not None else 0.0
    builtin_fov_key = (
        abs(zoom_vel) > 1e-6
        or _is_key_down(_K_INSERT)
        or _is_key_down(_K_DELETE)
        or _is_key_down(_K_F)
    )

    alt_down = _is_key_down(_K_LALT) or _is_key_down(_K_RALT)
    shift_down = _is_key_down(_K_LSHIFT) or _is_key_down(_K_RSHIFT)

    roll_ccw_alt = alt_down and _is_key_down(_K_Q)
    roll_cw_alt = alt_down and _is_key_down(_K_E)
    roll_ccw = roll_ccw_alt or _is_key_down(_K_LBRACKET)
    roll_cw = roll_cw_alt or _is_key_down(_K_RBRACKET)
    yaw_left = alt_down and _is_key_down(_K_A)
    yaw_right = alt_down and _is_key_down(_K_D)
    pitch_up = alt_down and _is_key_down(_K_W)
    pitch_down = alt_down and _is_key_down(_K_S)
    alt_rot_keys = yaw_left or yaw_right or pitch_up or pitch_down or roll_ccw_alt or roll_cw_alt
    saved_pos = None
    if alt_rot_keys:
        if hasattr(self, '_position'):
            p = self._position
            saved_pos = Math.Vector3(float(p.x), float(p.y), float(p.z))
        if hasattr(self, 'resetMovement'):
            self.resetMovement()
        sensor = getattr(self, '_movementSensor', None)
        if sensor is not None and hasattr(sensor, 'currentVelocity'):
            vel = sensor.currentVelocity
            if hasattr(vel, 'set'):
                vel.set(0.0, 0.0, 0.0)
            else:
                sensor.currentVelocity = Math.Vector3(0.0, 0.0, 0.0)

    res = _orig_vc_update(self) if _orig_vc_update is not None else None
    if builtin_fov_key:
        _desired_video_fov = _shown_video_fov = float(BigWorld.projection().fov)
    elif _desired_video_fov is not None or (studio is not None and studio.fov_punch()):
        if _desired_video_fov is None:  # a blast punches the lens before any zoom: ease from where it is
            _desired_video_fov = _shown_video_fov = float(BigWorld.projection().fov)
        _ease_video_fov(dt)
    if alt_rot_keys and saved_pos is not None:
        self._position = saved_pos

    rate = _ROT_BASE_SPEED * (_ROT_FINE_MULT if shift_down else 1.0)
    d_yaw = ((1.0 if yaw_right else 0.0) - (1.0 if yaw_left else 0.0)) * rate * dt
    d_pitch = ((1.0 if pitch_down else 0.0) - (1.0 if pitch_up else 0.0)) * rate * dt
    d_roll = ((1.0 if roll_cw else 0.0) - (1.0 if roll_ccw else 0.0)) * rate * dt

    if (d_yaw != 0.0 or d_pitch != 0.0 or d_roll != 0.0) and hasattr(self, '_ypr'):
        scale = _zoom_scale()
        d_yaw, d_pitch, d_roll = d_yaw * scale, d_pitch * scale, d_roll * scale
        cur = self._ypr
        new_yaw = _wrap_angle_pi(float(cur.x) + d_yaw)
        new_pitch = max(-_PITCH_LIMIT, min(_PITCH_LIMIT, float(cur.y) + d_pitch))
        new_roll = _wrap_angle_pi(float(cur.z) + d_roll)
        _apply_vc_ypr_and_view(self, Math.Vector3(new_yaw, new_pitch, new_roll))
    if studio is not None:
        studio.steady(self, before, dt)
    return res


def _on_key_down(event):
    if not _replay_controls_active():
        return
    if hasattr(event, 'isKeyDown') and not event.isKeyDown():
        return
    if hasattr(event, 'isRepeatedEvent') and event.isRepeatedEvent():
        return
    key = getattr(event, 'key', None)
    ctrl_down = _is_ctrl_down(event)
    alt_down = _is_alt_down(event)

    if key == Keys.KEY_F3 and not ctrl_down and not alt_down:
        if _is_key_down(getattr(Keys, 'KEY_CAPSLOCK', None)):
            if getattr(_get_input_handler(), 'ctrlModeName', None) == getattr(CTRL_MODE_NAME, 'VIDEO', 'video'):
                return
        _toggle_free_camera()
    elif not ctrl_down and not alt_down:
        mid_key = getattr(Keys, 'KEY_MIDDLEMOUSE', None)
        r_key = getattr(Keys, 'KEY_R', None)
        bs_key = getattr(Keys, 'KEY_BACKSLASH', None)
        if mid_key is not None and key == mid_key:
            _reset_video_fov()
        elif (r_key is not None and key == r_key) or (bs_key is not None and key == bs_key):
            _reset_video_roll()


def _is_time_warp_in_progress():
    if getattr(g_replayEvents, 'isTimeWarp', False):
        return True
    ctrl = getattr(BattleReplay, 'g_replayCtrl', None)
    val = getattr(ctrl, 'isTimeWarpInProgress', False)
    return bool(val() if callable(val) else val)


def _replay_controls_active():
    return _is_replay_playing() and not _is_time_warp_in_progress()


def _on_time_warp_finish(*_args, **_kwargs):
    if studio is not None:
        studio.wake_again()


def _on_time_warp_start(*_args, **_kwargs):
    global _battle_page
    _battle_page = None
    if studio is not None:
        resume_free = studio.seek_started()
        # The client snapshots this mode immediately after the start event.
        # Let it rebuild in arcade. Studio owns restoring the saved free-camera pose.
        if resume_free and getattr(g_replayEvents, 'isLastWarpRewind', False) and _in_video_mode():
            _get_input_handler().onControlModeChanged(CTRL_MODE_NAME.ARCADE)


def _cleanup_state(*_args, **_kwargs):
    global _battle_page, _prev_mode, _last_rot_ts, _desired_video_fov, _shown_video_fov
    if studio is not None:
        studio.sleep(ending=True)
    _cancel_all_cbs()
    _battle_page = None
    _prev_mode = None
    _last_rot_ts = None
    _desired_video_fov = _shown_video_fov = None


def _on_replay_terminated(*_args, **_kwargs):
    if _is_time_warp_in_progress():
        if studio is not None:
            studio.seek_started()
    else:
        _cleanup_state()


def _vehicle_shot_info(veh):
    pos = getattr(veh, 'position', None)
    px, py, pz = (float(pos.x), float(pos.y) + 1.5, float(pos.z)) if pos is not None else (0.0, 0.0, 0.0)
    dx, dy, dz = 0.0, 0.0, 1.0
    caliber = 100.0
    try:
        gun = getattr(getattr(veh, 'typeDescriptor', None), 'gun', None)
        shots = getattr(gun, 'shots', None)
        if shots:
            caliber = float(getattr(getattr(shots[0], 'shell', None), 'caliber', 100.0) or 100.0)
    except Exception:
        pass
    try:
        app = getattr(veh, 'appearance', None)
        cm = getattr(app, 'compoundModel', None) if app is not None else None
        node = cm.node('HP_gunFire') if cm is not None else None
        if node is not None:
            mat = Math.Matrix(node)
            t = mat.translation
            px, py, pz = float(t.x), float(t.y), float(t.z)
            d = mat.applyVector(Math.Vector3(0.0, 0.0, 1.0))
            dlen = math.sqrt(float(d.x * d.x + d.y * d.y + d.z * d.z)) or 1.0
            dx, dy, dz = float(d.x) / dlen, float(d.y) / dlen, float(d.z) / dlen
    except Exception:
        pass
    return (px, py, pz), (dx, dy, dz), caliber


def _call_orig(fn, self_obj, args, kwargs):
    if not args and not kwargs:
        return fn(self_obj)
    if not kwargs:
        if len(args) == 1:
            return fn(self_obj, args[0])
        if len(args) == 2:
            return fn(self_obj, args[0], args[1])
        if len(args) == 3:
            return fn(self_obj, args[0], args[1], args[2])
    try:
        import __builtin__
        return __builtin__.apply(fn, (self_obj,) + args, kwargs)
    except ImportError:
        return fn(self_obj)


def _wrapped_projectile_add(self, shotID, effectsDescr, prefabEffIndex, gravity, refStartPoint, refVelocity,
                            startPoint, maxDistance, shellTypeIdx, shellCaliber, attackerID=0,
                            tracerCameraPos=None, gunInstallationIndex=None):
    # The vehicle shooting event can start an entire burst. The projectile event fires for each round.
    if gunInstallationIndex is None:
        result = _orig_projectile_add(self, shotID, effectsDescr, prefabEffIndex, gravity, refStartPoint, refVelocity,
                                      startPoint, maxDistance, shellTypeIdx, shellCaliber, attackerID, tracerCameraPos)
    else:
        result = _orig_projectile_add(self, shotID, effectsDescr, prefabEffIndex, gravity, refStartPoint, refVelocity,
                                      startPoint, maxDistance, shellTypeIdx, shellCaliber, attackerID, tracerCameraPos,
                                      gunInstallationIndex)
    if studio is not None and _replay_controls_active():
        try:
            muzzle = refStartPoint if hasattr(refStartPoint, 'x') else Math.Vector3(refStartPoint)
            velocity = refVelocity if hasattr(refVelocity, 'x') else Math.Vector3(refVelocity)
            length = math.sqrt(velocity.x ** 2 + velocity.y ** 2 + velocity.z ** 2)
            if length:
                start = (muzzle.x, muzzle.y, muzzle.z)
                studio.on_shot(attackerID, start, (velocity.x / length, velocity.y / length, velocity.z / length), shellCaliber)
                studio.on_flyby(attackerID, start, (velocity.x, velocity.y, velocity.z), shellCaliber)
        except (AttributeError, TypeError, ValueError):
            pass
    return result


def _wrapped_veh_damage_shot(self, *args, **kwargs):
    res = _call_orig(_orig_veh_damage_shot, self, args, kwargs)
    if studio is not None and _replay_controls_active():
        try:
            center = self.position
            pos = (float(center.x), float(center.y) + 1.5, float(center.z))
            caliber, direction = 100.0, None
            attacker_id = args[0] if args else kwargs.get('attackerID', 0)
            attacker = BigWorld.entity(attacker_id) if attacker_id else None
            velocity = args[7] if len(args) > 7 else kwargs.get('shellVelocity')
            if attacker is not None:
                muzzle, _, caliber = _vehicle_shot_info(attacker)
                direction = tuple(b - a for a, b in zip(muzzle, pos))
            if hasattr(velocity, 'x'):
                direction = (velocity.x, velocity.y, velocity.z)
            if direction:
                length = math.sqrt(sum(v * v for v in direction))
                direction = tuple(v / length for v in direction) if length else None
            studio.on_hit(getattr(self, 'id', 0), pos, direction, caliber)
        except Exception:
            pass
    return res


def _wrapped_veh_damage_explosion(self, *args, **kwargs):
    res = _call_orig(_orig_veh_damage_explosion, self, args, kwargs)
    if studio is not None and _replay_controls_active():
        try:
            pos, _, caliber = _vehicle_shot_info(self)
            if len(args) > 1 and hasattr(args[1], 'x'):
                c = args[1]
                pos = (float(c.x), float(c.y), float(c.z))
            studio.on_explosion(getattr(self, 'id', 0), pos, max(105.0, caliber))
        except Exception:
            pass
    return res


def _wrapped_projectile_explosion(self, position, proj, velocityDir, speed):
    """A shell that hit the ground, a rock or a wall: `proj` holds its caliber and type."""
    res = _orig_projectile_explosion(self, position, proj, velocityDir, speed)
    if studio is not None and _replay_controls_active():
        try:
            explosive = 'EXPLOSIVE' in str(proj.get('shellType', '')).upper()
            studio.on_ground_explosion((float(position.x), float(position.y), float(position.z)),
                                       float(proj.get('caliber', 100.0) or 100.0), explosive)
        except Exception:
            pass
    return res


def _destroyed(vehicle, ammo_rack):
    if studio is not None and _replay_controls_active():
        try:
            pos = vehicle.position
            studio.on_destroyed(getattr(vehicle, 'id', 0), (float(pos.x), float(pos.y) + 1.0, float(pos.z)), ammo_rack)
        except Exception:
            pass


def _wrapped_veh_death(self, isDeadStarted=False):
    res = _orig_veh_death(self, isDeadStarted)
    if not isDeadStarted:  # it died now, not before the replay showed it
        _destroyed(self, False)
    return res


def _wrapped_veh_ammo_bay(self, *args, **kwargs):
    res = _call_orig(_orig_veh_ammo_bay, self, args, kwargs)
    _destroyed(self, True)
    return res


def init():
    global _hooked
    global _orig_br_handle_mouse_event, _orig_br_handle_key_event, _orig_vc_handle_mouse_event, _orig_vc_update
    global _orig_projectile_add, _orig_veh_damage_shot, _orig_veh_damage_explosion
    global _orig_projectile_explosion, _orig_veh_death, _orig_veh_ammo_bay
    if _hooked:
        return
    try:
        inst = getattr(InputHandler, 'g_instance', None)
        if inst is not None:
            inst.onKeyDown += _on_key_down
        br_cls = BattleReplay.BattleReplay
        if hasattr(br_cls, 'handleMouseEvent'):
            _orig_br_handle_mouse_event = br_cls.handleMouseEvent
            br_cls.handleMouseEvent = _wrapped_br_handle_mouse_event
        if studio is not None and hasattr(br_cls, 'handleKeyEvent'):
            studio.init(sys.modules[__name__])
            _orig_br_handle_key_event = br_cls.handleKeyEvent
            br_cls.handleKeyEvent = _wrapped_br_handle_key_event
        if studio is not None:
            try:
                _hook_blast_prefabs()
            except Exception as exc:
                _unhook_blast_prefabs()
                LOG_WARNING('[WOT-GIM Replay] Could not enable replay blast prefabs: %s' % (exc,))
        if VideoCamera is not None:
            if hasattr(VideoCamera, 'handleMouseEvent'):
                _orig_vc_handle_mouse_event = VideoCamera.handleMouseEvent
                VideoCamera.handleMouseEvent = _wrapped_vc_handle_mouse_event
            if hasattr(VideoCamera, '_update'):
                _orig_vc_update = VideoCamera._update
                VideoCamera._update = _wrapped_vc_update
        if studio is not None and ProjectileMover is not None:
            _orig_projectile_add = ProjectileMover.add
            ProjectileMover.add = _wrapped_projectile_add
            if hasattr(ProjectileMover, '_ProjectileMover__addExplosionEffect'):
                _orig_projectile_explosion = ProjectileMover._ProjectileMover__addExplosionEffect
                ProjectileMover._ProjectileMover__addExplosionEffect = _wrapped_projectile_explosion
        if studio is not None and Vehicle is not None:
            if hasattr(Vehicle, '_Vehicle__onVehicleDeath'):
                _orig_veh_death = Vehicle._Vehicle__onVehicleDeath
                Vehicle._Vehicle__onVehicleDeath = _wrapped_veh_death
            if hasattr(Vehicle, 'showAmmoBayEffect'):
                _orig_veh_ammo_bay = Vehicle.showAmmoBayEffect
                Vehicle.showAmmoBayEffect = _wrapped_veh_ammo_bay
        if Vehicle is not None:
            if hasattr(Vehicle, 'showDamageFromShot'):
                _orig_veh_damage_shot = Vehicle.showDamageFromShot
                Vehicle.showDamageFromShot = _wrapped_veh_damage_shot
            if hasattr(Vehicle, 'showDamageFromExplosion'):
                _orig_veh_damage_explosion = Vehicle.showDamageFromExplosion
                Vehicle.showDamageFromExplosion = _wrapped_veh_damage_explosion
        if hasattr(g_replayEvents, 'onTimeWarpStart'):
            g_replayEvents.onTimeWarpStart += _on_time_warp_start
        g_replayEvents.onTimeWarpFinish += _on_time_warp_finish
        g_replayEvents.onReplayTerminated += _on_replay_terminated
        _hooked = True
        LOG_NOTE('[WOT-GIM Replay] Camera Studio mod initialized')
    except Exception as exc:
        LOG_WARNING('[WOT-GIM Replay] Failed to hook Camera Studio events: %s' % (exc,))


def fini():
    global _hooked
    global _orig_br_handle_mouse_event, _orig_br_handle_key_event, _orig_vc_handle_mouse_event, _orig_vc_update
    global _orig_projectile_add, _orig_veh_damage_shot, _orig_veh_damage_explosion
    global _orig_projectile_explosion, _orig_veh_death, _orig_veh_ammo_bay
    _cleanup_state()
    _unhook_blast_prefabs()
    if _hooked:
        try:
            inst = getattr(InputHandler, 'g_instance', None)
            if inst is not None:
                inst.onKeyDown -= _on_key_down
        except Exception:
            pass
        try:
            br_cls = BattleReplay.BattleReplay
            if _orig_br_handle_mouse_event is not None:
                br_cls.handleMouseEvent = _orig_br_handle_mouse_event
            if _orig_br_handle_key_event is not None:
                br_cls.handleKeyEvent = _orig_br_handle_key_event
        except Exception:
            pass
        try:
            if VideoCamera is not None:
                if _orig_vc_handle_mouse_event is not None:
                    VideoCamera.handleMouseEvent = _orig_vc_handle_mouse_event
                if _orig_vc_update is not None:
                    VideoCamera._update = _orig_vc_update
        except Exception:
            pass
        if _orig_projectile_add is not None:
            ProjectileMover.add = _orig_projectile_add
        if _orig_projectile_explosion is not None:
            ProjectileMover._ProjectileMover__addExplosionEffect = _orig_projectile_explosion
        try:
            if Vehicle is not None:
                if _orig_veh_death is not None:
                    Vehicle._Vehicle__onVehicleDeath = _orig_veh_death
                if _orig_veh_ammo_bay is not None:
                    Vehicle.showAmmoBayEffect = _orig_veh_ammo_bay
                if _orig_veh_damage_shot is not None:
                    Vehicle.showDamageFromShot = _orig_veh_damage_shot
                if _orig_veh_damage_explosion is not None:
                    Vehicle.showDamageFromExplosion = _orig_veh_damage_explosion
        except Exception:
            pass
        try:
            if hasattr(g_replayEvents, 'onTimeWarpStart'):
                g_replayEvents.onTimeWarpStart -= _on_time_warp_start
            g_replayEvents.onTimeWarpFinish -= _on_time_warp_finish
            g_replayEvents.onReplayTerminated -= _on_replay_terminated
        except Exception:
            pass
        _orig_br_handle_mouse_event = None
        _orig_br_handle_key_event = None
        _orig_vc_handle_mouse_event = None
        _orig_vc_update = None
        _orig_projectile_add = None
        _orig_veh_damage_shot = None
        _orig_veh_damage_explosion = None
        _orig_projectile_explosion = _orig_veh_death = _orig_veh_ammo_bay = None
        _flora_ready.clear()
        _hooked = False
