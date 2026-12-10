# -*- coding: utf-8 -*-
"""Replay Lab Free-Cam & Deterministic Scene Runner (runs inside WoT Python 2.7)."""

import json
import math
import os
import re
import shutil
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
    from gui.game_loading.settings import GameLoadingSettings
except ImportError:
    GameLoadingSettings = None

try:
    from gui.battle_control.controllers.prebattle_highlights.controller import PrebattleHighlightsController
except ImportError:
    PrebattleHighlightsController = None


_JOB_MAX_AGE_SEC = 600.0
_READY_POLL_SEC = 0.05
_READY_TIMEOUT_SEC = 45.0
_READY_SETTLE_SEC = 0.08
_SCENE_SETTLE_SEC = 0.15
_TIME_WARP_POLL_SEC = 0.1
_TIME_WARP_TIMEOUT_SEC = 30.0
_SCREENSHOT_POLL_SEC = 0.1
_SCREENSHOT_TIMEOUT_SEC = 4.0
_FOV_DEFAULT = 1.0472
_FOV_MIN = 0.12
_FOV_MAX = 2.15
_PITCH_LIMIT = 1.52
_ROT_BASE_SPEED = 0.95
_ROT_FINE_MULT = 0.25
_VC_SENS_MIN = 0.2
_VC_SENS_MAX = 120.0

_hooked = False
_prev_mode = None
_active_scene_id = None
_session_replay_path = ''
_pending_cbs = set()
_time_warp_state = None
_pending_job = None
_job_phase = None
_ready_poll_cb = None
_ready_wait_start_ts = 0.0
_last_rot_ts = None
_desired_video_fov = None
_world_draw_suppressed = False
_orig_on_client_version_differs = None
_orig_on_battle_loading_finished = None
_orig_on_client_ready = None
_orig_br_handle_mouse_event = None
_orig_vc_handle_mouse_event = None
_orig_vc_update = None
_orig_get_logos = None
_orig_pbh_start = None
_benchmark = None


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
    parent = os.path.dirname(path)
    _ensure_dir(parent)
    tmp = path + '.tmp'
    raw = json.dumps(payload, ensure_ascii=True, indent=2)
    if not isinstance(raw, bytes):
        raw = raw.encode('utf-8')
    fh = open(tmp, 'wb')
    try:
        fh.write(raw)
    finally:
        fh.close()
    try:
        import ctypes
        if hasattr(ctypes, 'windll') and hasattr(ctypes.windll, 'kernel32'):
            to_u = unicode if 'unicode' in dir(__builtins__) else str
            if ctypes.windll.kernel32.MoveFileExW(to_u(tmp), to_u(path), 0x1 | 0x8):
                return
    except Exception:
        pass
    if os.path.exists(path):
        os.remove(path)
    os.rename(tmp, path)


def _read_json(path, default=None):
    if not path or not os.path.isfile(path):
        return default
    fh = open(path, 'rb')
    try:
        raw = fh.read()
    finally:
        fh.close()
    if isinstance(raw, bytes):
        raw = raw.decode('utf-8')
    return json.loads(raw)


def _benchmark_qpc():
    import ctypes
    value = ctypes.c_longlong()
    if not ctypes.windll.kernel32.QueryPerformanceCounter(ctypes.byref(value)):
        raise RuntimeError('QueryPerformanceCounter failed')
    return int(value.value)


def _benchmark_frequency():
    import ctypes
    value = ctypes.c_longlong()
    if not ctypes.windll.kernel32.QueryPerformanceFrequency(ctypes.byref(value)) or value.value <= 0:
        raise RuntimeError('QueryPerformanceFrequency failed')
    return int(value.value)


def _benchmark_publish(state, **fields):
    if _benchmark is None:
        return
    _benchmark['state'].update(fields)
    _benchmark['state']['state'] = state
    # Unlike the general writer's compatibility fallback, benchmark state must
    # never briefly disappear or be observed partially written on Windows.
    import ctypes
    path = os.path.join(_benchmark['dir'], 'benchmark-state.json')
    tmp = path + '.tmp'
    raw = json.dumps(_benchmark['state'], ensure_ascii=True).encode('utf-8')
    with open(tmp, 'wb') as fh:
        fh.write(raw)
    try:
        text_type = unicode
    except NameError:
        text_type = str
    move = ctypes.windll.kernel32.MoveFileExW
    move.argtypes = (ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint)
    move.restype = ctypes.c_int
    if not move(text_type(tmp), text_type(path), 0x1 | 0x8):
        raise RuntimeError('Atomic benchmark state replacement failed')


def _benchmark_error(message):
    global _job_phase
    _job_phase = 'done'
    LOG_WARNING('[WOT-GIM Replay] Benchmark error: %s' % (message,))
    _benchmark_publish('error', message=str(message))


def _benchmark_period():
    from constants import ARENA_PERIOD
    arena = getattr(BigWorld.player(), 'arena', None)
    period = getattr(arena, 'period', None)
    if period is None:
        raise RuntimeError('Arena period unavailable')
    return period, ARENA_PERIOD


def _benchmark_clock():
    ctrl = getattr(BattleReplay, 'g_replayCtrl', None)
    value = getattr(ctrl, 'currentTime', None)
    if value is None:
        raise RuntimeError('Replay clock unavailable')
    return float(value)


def _benchmark_finish_combat():
    if _benchmark is None or 'start_qpc' not in _benchmark['state']:
        _benchmark_error('Replay ended before combat start was observed')
        return
    end_qpc = _benchmark_qpc()
    end_time = _benchmark_clock()
    state = _benchmark['state']
    elapsed = float(end_qpc - state['start_qpc']) / _benchmark_frequency()
    replay_elapsed = end_time - state['start_time_sec']
    if elapsed <= 0 or replay_elapsed <= 0 or abs(replay_elapsed / elapsed - 1.0) > 0.02:
        _benchmark_publish('error', end_qpc=end_qpc, end_time_sec=end_time,
                           message='Replay clock did not advance at approximately 1x')
        return
    _benchmark_publish('finished', end_qpc=end_qpc, end_time_sec=end_time)


def _benchmark_poll_combat():
    global _job_phase
    if _benchmark is None or _job_phase != 'benchmark_combat':
        return
    try:
        period, periods = _benchmark_period()
        go = os.path.isfile(os.path.join(_benchmark['dir'], 'benchmark-go'))
        if period == periods.BATTLE:
            if 'start_qpc' not in _benchmark['state']:
                if not _benchmark.get('armed'):
                    _benchmark_error('Combat began before the recorder was armed')
                    return
                _benchmark_publish('combat', start_qpc=_benchmark_qpc(), start_time_sec=_benchmark_clock())
        elif period == periods.AFTERBATTLE:
            _benchmark_finish_combat()
            _job_phase = 'done'
            return
        elif 'start_qpc' in _benchmark['state']:
            _benchmark_error('Arena period changed unexpectedly during combat')
            return
        elif go:
            _benchmark['armed'] = True
        _schedule_cb(_READY_POLL_SEC, _benchmark_poll_combat)
    except Exception as exc:
        _benchmark_error(exc)


def _benchmark_prepare(job):
    global _benchmark
    directory = job.get('benchmark_dir')
    ident = job.get('benchmark_id')
    if not directory or not os.path.isabs(directory) or not ident:
        raise ValueError('Benchmark requires an absolute directory and id')
    _ensure_dir(directory)
    _benchmark = {'dir': directory, 'state': {'id': ident}}
    expected = job.get('replay_path')
    current = _get_replay_path()
    if not expected or not current or os.path.normcase(os.path.abspath(expected)) != os.path.normcase(os.path.abspath(current)):
        raise ValueError('Benchmark replay path mismatch or unavailable')
    if os.path.exists(os.path.join(directory, 'benchmark-go')):
        raise ValueError('Benchmark go file already exists')


def _benchmark_start(job):
    global _job_phase
    try:
        kind = job.get('benchmark_kind')
        if kind == 'visual':
            target = float(job['time_sec'])
            if math.isnan(target) or math.isinf(target) or target < 0:
                raise ValueError('Invalid benchmark replay time')
            _benchmark_publish('ready')
            _job_phase = 'warping'
            _begin_scene_warp(job)
        elif kind == 'combat':
            period, periods = _benchmark_period()
            if period in (periods.BATTLE, periods.AFTERBATTLE):
                raise RuntimeError('Benchmark attached after combat began')
            _benchmark_publish('ready', time_sec=_benchmark_clock())
            _job_phase = 'benchmark_combat'
            _schedule_cb(_READY_POLL_SEC, _benchmark_poll_combat)
        else:
            raise ValueError('Unknown benchmark kind')
    except Exception as exc:
        _benchmark_error(exc)


def _remove_file_silent(path):
    try:
        if path and os.path.isfile(path):
            os.remove(path)
    except Exception:
        pass


def _is_replay_playing():
    try:
        ctrl = getattr(BattleReplay, 'g_replayCtrl', None)
        return bool(BattleReplay.isPlaying() and not getattr(ctrl, 'isRecording', False))
    except Exception:
        return False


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


def _schedule_cb(delay, fn):
    holder = [None]

    def _runner():
        cb_id = holder[0]
        if cb_id is not None:
            _pending_cbs.discard(cb_id)
        if not _is_replay_playing():
            return
        try:
            fn()
        except Exception as exc:
            LOG_WARNING('[WOT-GIM Replay] Callback error: %s' % (exc,))
            if _benchmark is not None and _job_phase != 'done':
                try:
                    _benchmark_error('Benchmark callback failed: %s' % (exc,))
                except Exception as state_exc:
                    LOG_WARNING('[WOT-GIM Replay] Benchmark state write failed: %s' % (state_exc,))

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
                return str(val)
    return _session_replay_path or ''


def _get_arena_metadata():
    map_name = ''
    map_display = ''
    vehicle = ''
    try:
        player = BigWorld.player()
        arena = getattr(player, 'arena', None)
        arena_type = getattr(arena, 'arenaType', None)
        if arena_type is not None:
            map_name = getattr(arena_type, 'geometryName', '') or ''
            map_display = getattr(arena_type, 'name', '') or map_name
        vehicles = getattr(arena, 'vehicles', None)
        veh_id = getattr(player, 'playerVehicleID', None)
        if isinstance(vehicles, dict) and veh_id in vehicles:
            v_info = vehicles[veh_id]
            v_type = v_info.get('vehicleType') if isinstance(v_info, dict) else getattr(v_info, 'vehicleType', None)
            t_obj = getattr(v_type, 'type', None)
            if t_obj is not None:
                vehicle = getattr(t_obj, 'shortUserString', '') or getattr(t_obj, 'name', '') or ''
    except Exception:
        pass
    return map_name, map_display, vehicle


def _vec3_to_list(vec, decimals):
    if hasattr(vec, 'x'):
        vals = (vec.x, vec.y, vec.z)
    else:
        vals = (vec[0], vec[1], vec[2])
    return [round(float(v), decimals) for v in vals]


def _get_video_camera(aih):
    ctrl = getattr(aih, 'ctrl', None)
    return None if ctrl is None else (getattr(ctrl, 'camera', None) or getattr(ctrl, '_cam', None))


def _read_camera_pose():
    if not _is_replay_playing():
        return None
    inv_m = Math.Matrix(BigWorld.camera().invViewMatrix)
    pos = _vec3_to_list(inv_m.translation, 4)
    ypr = [round(float(inv_m.yaw), 5), round(float(inv_m.pitch), 5), round(float(inv_m.roll), 5)]

    aih = _get_input_handler()
    video_mode = getattr(CTRL_MODE_NAME, 'VIDEO', 'video')
    if aih is not None and getattr(aih, 'ctrlModeName', None) == video_mode:
        cam = _get_video_camera(aih)
        if cam is not None and hasattr(cam, '_position') and hasattr(cam, '_ypr'):
            try:
                pos = _vec3_to_list(cam._position, 4)
                ypr = _vec3_to_list(cam._ypr, 5)
            except Exception:
                pass

    fov = round(float(BigWorld.projection().fov), 5)
    return {'pos': pos, 'ypr': ypr, 'fov': fov}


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
    return bool(getattr(aih, 'ctrlModeName', None) == video_mode)


def _toggle_free_camera():
    global _prev_mode, _desired_video_fov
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
        _desired_video_fov = float(BigWorld.projection().fov)
        try:
            ctrl = getattr(BattleReplay, 'g_replayCtrl', None)
            fn = getattr(ctrl, '_BattleReplay__showInfoMessage', None) if ctrl is not None else None
            if callable(fn):
                fn('replayFreeCameraActivated')
        except Exception:
            pass
        _notify('WOT G.I.M: Free Camera ON (WASD+QE fly, 1-0 speed, Ctrl+F8 save scene)')
    else:
        target_mode = _prev_mode or arcade_mode
        _prev_mode = None
        _desired_video_fov = None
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
        _notify('WOT G.I.M: Free Camera OFF')


def _apply_camera_pose(camera_dict):
    global _desired_video_fov
    if not _is_replay_playing():
        return
    if not isinstance(camera_dict, dict):
        return
    pos = camera_dict.get('pos')
    ypr = camera_dict.get('ypr')
    if not pos or not ypr or len(pos) != 3 or len(ypr) != 3:
        return
    aih = _get_input_handler()
    if aih is None:
        return

    pos_vec = Math.Vector3(float(pos[0]), float(pos[1]), float(pos[2]))
    ypr_vec = Math.Vector3(float(ypr[0]), float(ypr[1]), float(ypr[2]))
    world_mat = math_utils.createRTMatrix(ypr_vec, pos_vec)
    view_mat = Math.Matrix(world_mat)
    view_mat.invert()

    _switch_to_video_mode(aih, cam_matrix=view_mat)
    cam = _get_video_camera(aih)
    if cam is None:
        return

    cam._position = pos_vec
    if hasattr(cam, 'resetMovement'):
        cam.resetMovement()
    _apply_vc_ypr_and_view(cam, ypr_vec, view_mat=view_mat)

    fov = camera_dict.get('fov')
    if fov is not None:
        _desired_video_fov = float(fov)
        BigWorld.projection().fov = _desired_video_fov


def _get_battle_page():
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


def _is_hud_visible():
    try:
        page = _get_battle_page()
        if page is not None and hasattr(page, 'isGuiVisible'):
            return bool(page.isGuiVisible())
    except Exception:
        pass
    return True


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


def _screenshot_search_dirs(out_png_path):
    dirs = [
        os.path.normpath(os.path.join(os.getcwd(), '..', 'screenshots')),
        os.path.join(os.getcwd(), 'screenshots'),
        os.path.dirname(out_png_path),
    ]
    seen = set()
    unique = []
    for directory in dirs:
        if not directory:
            continue
        norm = os.path.normcase(os.path.abspath(directory))
        if norm not in seen:
            seen.add(norm)
            unique.append(directory)
    return unique


def _find_screenshot_candidate(out_png_path, prefix_name, before_shots=None, start_ts=None):
    search_dirs = _screenshot_search_dirs(out_png_path)
    low_prefix = prefix_name.lower()
    for directory in search_dirs:
        if not os.path.isdir(directory):
            continue
        try:
            names = os.listdir(directory)
        except OSError:
            continue
        for name in sorted(names):
            low = name.lower()
            if low.startswith(low_prefix) and low.endswith('.png'):
                cand = os.path.join(directory, name)
                try:
                    if os.path.isfile(cand) and os.path.getsize(cand) > 0:
                        return cand
                except OSError:
                    continue
    for directory in search_dirs:
        if not os.path.isdir(directory):
            continue
        try:
            names = os.listdir(directory)
        except OSError:
            continue
        for name in sorted(names):
            if not name.lower().endswith('.png'):
                continue
            cand = os.path.join(directory, name)
            norm_cand = os.path.normcase(os.path.abspath(cand))
            if before_shots is not None and norm_cand in before_shots:
                continue
            try:
                if not os.path.isfile(cand):
                    continue
                st = os.stat(cand)
                if st.st_size <= 0:
                    continue
                if start_ts is not None and float(st.st_mtime) < float(start_ts) - 1.0:
                    continue
                return cand
            except OSError:
                continue
    return None


def _move_file(src, dst):
    if os.path.abspath(src) == os.path.abspath(dst):
        return
    if os.path.exists(dst):
        os.remove(dst)
    try:
        os.rename(src, dst)
    except OSError:
        shutil.move(src, dst)


def _take_screenshot(out_png_path, meta_dict, on_done=None):
    if not _is_replay_playing():
        return
    parent = os.path.dirname(out_png_path)
    _ensure_dir(parent)
    out_prefix = out_png_path[:-4] if out_png_path.lower().endswith('.png') else out_png_path
    _remove_file_silent(out_png_path)
    token = 'wotgim_cap_%s' % _timestamp_str()
    rel_mask = './../screenshots/' + token
    before_shots = set()
    for directory in _screenshot_search_dirs(out_png_path):
        if os.path.isdir(directory):
            try:
                for name in os.listdir(directory):
                    if name.lower().endswith('.png'):
                        before_shots.add(os.path.normcase(os.path.abspath(os.path.join(directory, name))))
            except OSError:
                pass
    start_ts = time.time()
    BigWorld.screenShot('png', rel_mask)

    def _poll():
        if not _is_replay_playing():
            return
        cand = _find_screenshot_candidate(out_png_path, token, before_shots, start_ts)
        if cand is not None:
            try:
                _move_file(cand, out_png_path)
                sidecar_path = out_prefix + '.json'
                _write_json(sidecar_path, meta_dict if meta_dict is not None else {})
                if callable(on_done):
                    on_done(True)
            except Exception as exc:
                LOG_WARNING('[WOT-GIM Replay] Screenshot finalize failed: %s' % (exc,))
                if callable(on_done):
                    on_done(False)
            return
        if time.time() - start_ts >= _SCREENSHOT_TIMEOUT_SEC:
            LOG_WARNING('[WOT-GIM Replay] Timed out waiting for screenshot: %s' % (out_png_path,))
            if callable(on_done):
                on_done(False)
            return
        _schedule_cb(_SCREENSHOT_POLL_SEC, _poll)

    _schedule_cb(_SCREENSHOT_POLL_SEC, _poll)


def _safe_folder(name):
    cleaned = re.sub(r'[^A-Za-z0-9_.\-]+', '_', str(name or 'manual')).strip('._')
    return cleaned or 'manual'


def _timestamp_str():
    now = time.time()
    ms = int((now % 1.0) * 1000.0)
    return '%s_%03d' % (time.strftime('%Y%m%d_%H%M%S', time.localtime(now)), ms)


def _build_capture_meta(scene_id=None, manual=False):
    ctrl = getattr(BattleReplay, 'g_replayCtrl', None)
    time_sec = float(getattr(ctrl, 'currentTime', 0.0) or 0.0) if ctrl is not None else 0.0
    map_name, map_display, vehicle = _get_arena_metadata()
    return {
        'scene_id': scene_id or '',
        'replay_path': _get_replay_path(),
        'time_sec': round(time_sec, 3),
        'map_name': map_name,
        'map_display_name': map_display,
        'vehicle': vehicle,
        'camera': _read_camera_pose(),
        'hud_visible': _is_hud_visible(),
        'captured_at': int(time.time()),
        'manual': bool(manual),
    }


def _save_scene_hotkey():
    global _active_scene_id
    if not _is_replay_playing():
        return
    ctrl = getattr(BattleReplay, 'g_replayCtrl', None)
    time_sec = float(getattr(ctrl, 'currentTime', 0.0) or 0.0) if ctrl is not None else 0.0
    if time_sec < 0.0:
        time_sec = 0.0
    pose = _read_camera_pose()
    if pose is None:
        return
    replay_path = _get_replay_path()
    map_name, map_display, vehicle = _get_arena_metadata()
    hud_visible = _is_hud_visible()

    mins = int(time_sec // 60)
    secs = time_sec - mins * 60
    ts_label = '%02d:%04.1f' % (mins, secs)
    scene_id = 'scene_%s' % _timestamp_str()
    label_map = map_display or map_name or 'Replay'
    now = int(time.time())
    scene = {
        'id': scene_id,
        'name': '%s @ %s' % (label_map, ts_label),
        'replay_path': replay_path,
        'replay_filename': os.path.basename(replay_path) if replay_path else '',
        'time_sec': round(time_sec, 3),
        'map_name': map_name,
        'map_display_name': map_display,
        'vehicle': vehicle,
        'camera': pose,
        'hud_visible': bool(hud_visible),
        'created_at': now,
        'updated_at': now,
    }

    scenes_path = os.path.join(_replay_lab_dir(), 'scenes.json')
    try:
        existing = _read_json(scenes_path, {'version': 1, 'scenes': []})
        if isinstance(existing, list):
            scenes_list = existing
        elif isinstance(existing, dict) and isinstance(existing.get('scenes'), list):
            scenes_list = existing['scenes']
        else:
            scenes_list = []
        scenes_list.append(scene)
        _write_json(scenes_path, {'version': 1, 'scenes': scenes_list})
        _active_scene_id = scene_id
        _notify('WOT G.I.M: Saved scene @ %s' % (ts_label,))
    except Exception as exc:
        LOG_WARNING('[WOT-GIM Replay] Failed to save scene: %s' % (exc,))


def _save_screenshot_hotkey():
    if not _is_replay_playing():
        return
    folder = _safe_folder(_active_scene_id or 'manual')
    out_png = os.path.join(_replay_lab_dir(), 'captures', folder, _timestamp_str() + '.png')
    meta = _build_capture_meta(scene_id=_active_scene_id, manual=True)

    def _done(ok):
        if ok:
            _notify('WOT G.I.M: Screenshot saved')

    _take_screenshot(out_png, meta, on_done=_done)


def _is_key_pressed(key_name):
    code = getattr(Keys, key_name, None)
    if code is None:
        return False
    try:
        return bool(BigWorld.isKeyDown(code))
    except Exception:
        return False


def _is_ctrl_down(event):
    if hasattr(event, 'isCtrlDown'):
        return bool(event.isCtrlDown())
    return bool(_is_key_pressed('KEY_LCONTROL') or _is_key_pressed('KEY_RCONTROL'))


def _is_alt_down(event):
    if hasattr(event, 'isAltDown'):
        return bool(event.isAltDown())
    return bool(_is_key_pressed('KEY_LALT') or _is_key_pressed('KEY_RALT'))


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
    BigWorld.projection().fov = _FOV_DEFAULT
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
    alt_down = _is_key_pressed('KEY_LALT') or _is_key_pressed('KEY_RALT')
    shift_down = _is_key_pressed('KEY_LSHIFT') or _is_key_pressed('KEY_RSHIFT')
    if not alt_down:
        base = 0.975 if shift_down else 0.91
        cur_fov = float(_desired_video_fov if _desired_video_fov is not None else BigWorld.projection().fov)
        new_fov = max(_FOV_MIN, min(_FOV_MAX, cur_fov * (base ** steps)))
        _desired_video_fov = new_fov
        BigWorld.projection().fov = new_fov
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


def _wrapped_br_handle_mouse_event(self, dx, dy, dz):
    if _is_replay_playing() and dz:
        if _handle_video_scroll(dz):
            if not dx and not dy:
                return True
            if _orig_br_handle_mouse_event is not None:
                return _orig_br_handle_mouse_event(self, dx, dy, 0)
            return False
    if _orig_br_handle_mouse_event is not None:
        return _orig_br_handle_mouse_event(self, dx, dy, dz)
    return False


def _wrapped_vc_handle_mouse_event(self, dx, dy, dz):
    if not _is_replay_playing():
        if _orig_vc_handle_mouse_event is not None:
            return _orig_vc_handle_mouse_event(self, dx, dy, dz)
        return None
    if dz:
        _handle_video_scroll(dz, cam=self)
    if _orig_vc_handle_mouse_event is not None:
        return _orig_vc_handle_mouse_event(self, dx, dy, 0)
    return None


def _wrapped_vc_update(self):
    global _last_rot_ts, _desired_video_fov
    if not _is_replay_playing():
        if _orig_vc_update is not None:
            return _orig_vc_update(self)
        return None

    now = time.time()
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

    zoom_sensor = getattr(self, '_zoomSensor', None)
    zoom_vel = float(getattr(zoom_sensor, 'currentVelocity', 0.0) or 0.0) if zoom_sensor is not None else 0.0
    builtin_fov_key = (
        abs(zoom_vel) > 1e-6
        or _is_key_pressed('KEY_INSERT')
        or _is_key_pressed('KEY_DELETE')
        or _is_key_pressed('KEY_F')
    )

    alt_down = _is_key_pressed('KEY_LALT') or _is_key_pressed('KEY_RALT')
    shift_down = _is_key_pressed('KEY_LSHIFT') or _is_key_pressed('KEY_RSHIFT')

    roll_ccw = _is_key_pressed('KEY_LBRACKET') or (alt_down and _is_key_pressed('KEY_Q'))
    roll_cw = _is_key_pressed('KEY_RBRACKET') or (alt_down and _is_key_pressed('KEY_E'))
    yaw_left = alt_down and _is_key_pressed('KEY_A')
    yaw_right = alt_down and _is_key_pressed('KEY_D')
    pitch_up = alt_down and _is_key_pressed('KEY_W')
    pitch_down = alt_down and _is_key_pressed('KEY_S')

    alt_rot_keys = alt_down and (
        _is_key_pressed('KEY_W') or _is_key_pressed('KEY_S')
        or _is_key_pressed('KEY_A') or _is_key_pressed('KEY_D')
        or _is_key_pressed('KEY_Q') or _is_key_pressed('KEY_E')
    )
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
        _desired_video_fov = float(BigWorld.projection().fov)
    elif _desired_video_fov is not None:
        BigWorld.projection().fov = _desired_video_fov
    if alt_rot_keys and saved_pos is not None:
        self._position = saved_pos

    rate = _ROT_BASE_SPEED * (_ROT_FINE_MULT if shift_down else 1.0)
    d_yaw = ((1.0 if yaw_right else 0.0) - (1.0 if yaw_left else 0.0)) * rate * dt
    d_pitch = ((1.0 if pitch_down else 0.0) - (1.0 if pitch_up else 0.0)) * rate * dt
    d_roll = ((1.0 if roll_cw else 0.0) - (1.0 if roll_ccw else 0.0)) * rate * dt

    if (d_yaw != 0.0 or d_pitch != 0.0 or d_roll != 0.0) and hasattr(self, '_ypr'):
        cur = self._ypr
        new_yaw = _wrap_angle_pi(float(cur.x) + d_yaw)
        new_pitch = max(-_PITCH_LIMIT, min(_PITCH_LIMIT, float(cur.y) + d_pitch))
        new_roll = _wrap_angle_pi(float(cur.z) + d_roll)
        _apply_vc_ypr_and_view(self, Math.Vector3(new_yaw, new_pitch, new_roll))
    return res


def _on_key_down(event):
    if not _is_replay_playing():
        return
    if hasattr(event, 'isKeyDown') and not event.isKeyDown():
        return
    if hasattr(event, 'isRepeatedEvent') and event.isRepeatedEvent():
        return
    key = getattr(event, 'key', None)
    ctrl_down = _is_ctrl_down(event)
    alt_down = _is_alt_down(event)

    if key == Keys.KEY_F3 and not ctrl_down and not alt_down:
        if hasattr(Keys, 'KEY_CAPSLOCK') and _is_key_pressed('KEY_CAPSLOCK'):
            if getattr(_get_input_handler(), 'ctrlModeName', None) == getattr(CTRL_MODE_NAME, 'VIDEO', 'video'):
                return
        _toggle_free_camera()
    elif key == Keys.KEY_F8 and ctrl_down and not alt_down:
        _save_scene_hotkey()
    elif key == Keys.KEY_F9 and ctrl_down and not alt_down:
        _save_screenshot_hotkey()
    elif not ctrl_down and not alt_down:
        mid_key = getattr(Keys, 'KEY_MIDDLEMOUSE', None)
        r_key = getattr(Keys, 'KEY_R', None)
        bs_key = getattr(Keys, 'KEY_BACKSLASH', None)
        if mid_key is not None and key == mid_key:
            _reset_video_fov()
        elif (r_key is not None and key == r_key) or (bs_key is not None and key == bs_key):
            _reset_video_roll()


def _active_job_path():
    return os.path.join(_replay_lab_dir(), 'active_job.json')


def _load_fresh_active_job(check_replay=False):
    job_path = _active_job_path()
    if not os.path.isfile(job_path):
        return None
    try:
        st = os.stat(job_path)
        if time.time() - float(st.st_mtime) >= _JOB_MAX_AGE_SEC:
            return None
        job = _read_json(job_path, None)
    except Exception:
        return None
    if not isinstance(job, dict):
        return None
    created_at = job.get('created_at')
    if created_at is not None:
        try:
            if time.time() - float(created_at) >= _JOB_MAX_AGE_SEC:
                return None
        except (TypeError, ValueError):
            return None
    if check_replay:
        expected = job.get('replay_path') or job.get('replay_filename') or ''
        current = _get_replay_path()
        if expected and current:
            if os.path.basename(str(expected)).lower() != os.path.basename(str(current)).lower():
                LOG_WARNING('[WOT-GIM Replay] Skipping active_job: replay mismatch expected=%s current=%s' % (expected, current))
                return None
    return job


def _is_time_warp_in_progress():
    ctrl = getattr(BattleReplay, 'g_replayCtrl', None)
    if ctrl is None:
        return False
    val = getattr(ctrl, 'isTimeWarpInProgress', False)
    return bool(val() if callable(val) else val)


def _is_world_ready():
    if not _is_replay_playing():
        return False
    ctrl = getattr(BattleReplay, 'g_replayCtrl', None)
    if ctrl is None:
        return False
    if hasattr(ctrl, 'isClientReady'):
        val = ctrl.isClientReady
        if not bool(val() if callable(val) else val):
            return False
    try:
        player = BigWorld.player()
    except Exception:
        return False
    if player is None:
        return False
    if not bool(getattr(player, 'inWorld', True)):
        return False
    if not bool(getattr(player, 'isOnArena', True)):
        return False
    aih = getattr(player, 'inputHandler', None)
    if aih is None or getattr(aih, 'ctrl', None) is None:
        return False
    if _is_time_warp_in_progress():
        return False
    return True


def _quit_game():
    if not _is_replay_playing():
        return
    try:
        BigWorld.quit()
    except Exception as exc:
        LOG_WARNING('[WOT-GIM Replay] BigWorld.quit failed: %s' % (exc,))


def _schedule_quit():
    _schedule_cb(0.5, _quit_game)


def _capture_scene_frame(out_png_path, job, want_quit):
    if not _is_replay_playing():
        return
    meta = _build_capture_meta(scene_id=job.get('scene_id'), manual=False)
    job_meta = job.get('meta')
    if isinstance(job_meta, dict):
        merged = dict(job_meta)
        merged.update(meta)
        meta = merged

    def _done(_ok):
        if want_quit:
            _schedule_quit()

    _take_screenshot(out_png_path, meta, on_done=_done if want_quit else None)


def _set_world_draw_suppressed(suppressed):
    global _world_draw_suppressed
    want = bool(suppressed)
    if want:
        _world_draw_suppressed = True
        if hasattr(BigWorld, 'worldDrawEnabled'):
            try:
                BigWorld.worldDrawEnabled(False)
            except Exception:
                pass
    elif _world_draw_suppressed:
        _world_draw_suppressed = False
        if hasattr(BigWorld, 'worldDrawEnabled'):
            try:
                BigWorld.worldDrawEnabled(True)
            except Exception:
                pass


def _on_scene_settled(job):
    global _job_phase
    if not _is_replay_playing():
        _set_world_draw_suppressed(False)
        return
    ctrl = getattr(BattleReplay, 'g_replayCtrl', None)
    try:
        if ctrl is not None and hasattr(ctrl, 'setPlaybackSpeedIdx'):
            try:
                ctrl.setPlaybackSpeedIdx(0)
            except Exception as exc:
                LOG_WARNING('[WOT-GIM Replay] Pause failed: %s' % (exc,))

        cam_pose = job.get('camera')
        if isinstance(cam_pose, dict):
            _apply_camera_pose(cam_pose)
            _schedule_cb(0.15, lambda: _apply_camera_pose(cam_pose))
            _schedule_cb(0.35, lambda: _apply_camera_pose(cam_pose))

        if 'hud_visible' in job and job.get('hud_visible') is not None:
            _set_hud_visible(bool(job.get('hud_visible')))
        elif job.get('hide_hud'):
            _set_hud_visible(False)
        else:
            _set_hud_visible(True)
    finally:
        _set_world_draw_suppressed(False)

    cur_t = float(getattr(ctrl, 'currentTime', 0.0) or 0.0) if ctrl is not None else 0.0
    LOG_NOTE('[WOT-GIM Replay] Scene locked at t=%.3f' % (cur_t,))

    if job.get('mode') == 'benchmark':
        _job_phase = 'benchmark_settling'
        _schedule_cb(0.8, lambda: _benchmark_visual_ready(job, cur_t))
        return

    want_capture = bool(
        job.get('auto_screenshot')
        or job.get('capture')
        or job.get('screenshot_out')
        or job.get('capture_path')
    )
    want_quit = bool(job.get('auto_close') or job.get('quit_after'))
    if want_capture:
        folder = _safe_folder(job.get('scene_id') or 'manual')
        out_png = job.get('screenshot_out') or job.get('capture_path') or os.path.join(
            _replay_lab_dir(), 'captures', folder, _timestamp_str() + '.png'
        )
        _schedule_cb(0.8, lambda: _capture_scene_frame(out_png, job, want_quit))
    else:
        if _is_hud_visible():
            _notify('WOT G.I.M: Scene locked')
        if want_quit:
            _schedule_cb(0.8, _schedule_quit)
    _job_phase = 'done'


def _benchmark_visual_ready(job, locked_time):
    global _job_phase
    if _benchmark is None or _job_phase != 'benchmark_settling':
        return
    try:
        current = _benchmark_clock()
        if abs(current - float(job['time_sec'])) > 0.35 or abs(current - locked_time) > 0.05:
            raise RuntimeError('Replay did not settle paused at requested time')
        pose = _read_camera_pose()
        if not isinstance(pose, dict):
            raise RuntimeError('Camera pose unavailable')
        requested = job.get('camera')
        if requested is not None:
            if not isinstance(requested, dict):
                raise ValueError('Invalid camera pose')
            for key, tolerance in (('pos', 0.002), ('ypr', 0.002)):
                values = requested.get(key)
                if not values or len(values) != 3 or any(
                        math.isnan(float(a)) or math.isinf(float(a)) or abs(float(a) - float(b)) > tolerance
                        for a, b in zip(values, pose[key])):
                    raise RuntimeError('Camera pose did not settle: %s' % key)
            if requested.get('fov') is not None:
                fov = float(requested['fov'])
                if math.isnan(fov) or math.isinf(fov) or abs(fov - pose['fov']) > 0.002:
                    raise RuntimeError('Camera field of view did not settle')
        _benchmark_publish('scene_ready', time_sec=current, camera=pose)
        _job_phase = 'done'
    except Exception as exc:
        _benchmark_error(exc)


def _finish_time_warp():
    global _time_warp_state, _job_phase
    state = _time_warp_state
    if state is None or state.get('settled'):
        return
    state['settled'] = True
    _cancel_cb(state.get('poll_cb'))
    elapsed = max(0.0, time.time() - float(state.get('start_ts') or time.time()))
    LOG_NOTE('[WOT-GIM Replay] Warp finished (elapsed=%.2fs), settling scene' % (elapsed,))
    job = state['job']
    _time_warp_state = None
    _job_phase = 'settling'
    _schedule_cb(_SCENE_SETTLE_SEC, lambda: _on_scene_settled(job))


def _schedule_warp_poll():
    if _time_warp_state is None or _time_warp_state.get('settled'):
        return
    _time_warp_state['poll_cb'] = _schedule_cb(_TIME_WARP_POLL_SEC, _poll_time_warp)


def _poll_time_warp():
    if not _is_replay_playing() or _time_warp_state is None or _time_warp_state.get('settled'):
        return
    _time_warp_state['poll_cb'] = None
    elapsed = time.time() - _time_warp_state['start_ts']
    ready = (not _is_time_warp_in_progress()) and _is_world_ready()
    if (_time_warp_state.get('warp_event_seen') or elapsed >= 1.5) and ready:
        _finish_time_warp()
    elif elapsed >= _TIME_WARP_TIMEOUT_SEC:
        LOG_WARNING('[WOT-GIM Replay] timeWarp timed out after 30s')
        if _pending_job is not None and _pending_job.get('mode') == 'benchmark':
            _set_world_draw_suppressed(False)
            _benchmark_error('Replay time warp timed out')
        else:
            _finish_time_warp()
    else:
        _schedule_warp_poll()


def _on_time_warp_finish(*_args, **_kwargs):
    if not _is_replay_playing() or _time_warp_state is None or _time_warp_state.get('settled'):
        return
    _time_warp_state['warp_event_seen'] = True
    if (not _is_time_warp_in_progress()) and _is_world_ready():
        _finish_time_warp()


def _begin_scene_warp(job):
    global _active_scene_id, _time_warp_state, _job_phase
    _active_scene_id = job.get('scene_id') or None
    ctrl = getattr(BattleReplay, 'g_replayCtrl', None)
    cur_t = float(getattr(ctrl, 'currentTime', 0.0) or 0.0) if ctrl is not None else 0.0
    target_t = float(job.get('time_sec', 0.0) or 0.0)
    LOG_NOTE('[WOT-GIM Replay] Starting scene warp: cur=%.3f -> target=%.3f' % (cur_t, target_t))
    if abs(target_t - cur_t) > 0.35 and ctrl is not None and hasattr(ctrl, 'timeWarp'):
        _time_warp_state = {
            'job': job,
            'start_ts': time.time(),
            'warp_event_seen': False,
            'settled': False,
            'poll_cb': None,
        }
        _set_hud_visible(False)
        _set_world_draw_suppressed(True)
        try:
            ctrl.timeWarp(target_t)
        except Exception as exc:
            _set_world_draw_suppressed(False)
            LOG_WARNING('[WOT-GIM Replay] timeWarp failed: %s' % (exc,))
            _time_warp_state = None
            if job.get('mode') == 'benchmark':
                _benchmark_error('Replay time warp failed: %s' % (exc,))
                return
            _job_phase = 'settling'
            _schedule_cb(_SCENE_SETTLE_SEC, lambda: _on_scene_settled(job))
            return
        _schedule_warp_poll()
    else:
        _job_phase = 'settling'
        _schedule_cb(_SCENE_SETTLE_SEC, lambda: _on_scene_settled(job))


def _schedule_ready_poll():
    global _ready_poll_cb
    if _ready_poll_cb is not None:
        _cancel_cb(_ready_poll_cb)
        _ready_poll_cb = None
    _ready_poll_cb = _schedule_cb(_READY_POLL_SEC, _poll_world_ready)


def _on_world_ready_settled():
    global _ready_poll_cb, _job_phase
    _ready_poll_cb = None
    if not _is_replay_playing() or _pending_job is None or _job_phase != 'waiting_ready':
        return
    if not _is_world_ready():
        if time.time() - _ready_wait_start_ts >= _READY_TIMEOUT_SEC:
            LOG_WARNING('[WOT-GIM Replay] Timed out waiting for world ready after 45s')
            if _pending_job.get('mode') == 'benchmark':
                _benchmark_error('Timed out waiting for replay world')
                return
            _job_phase = 'done'
            return
        _schedule_ready_poll()
        return
    if _pending_job.get('mode') == 'benchmark':
        _benchmark_start(_pending_job)
        return
    _job_phase = 'warping'
    _begin_scene_warp(_pending_job)


def _poll_world_ready():
    global _ready_poll_cb, _job_phase
    _ready_poll_cb = None
    if not _is_replay_playing() or _pending_job is None or _job_phase != 'waiting_ready':
        return
    if _is_world_ready():
        if _pending_job.get('mode') == 'capture':
            _job_phase = 'done'
            _notify(u'WOT G.I.M: Replay ready \u2014 F3 free cam, Ctrl+F8 save scene')
        else:
            _ready_poll_cb = _schedule_cb(_READY_SETTLE_SEC, _on_world_ready_settled)
        return
    if time.time() - _ready_wait_start_ts >= _READY_TIMEOUT_SEC:
        LOG_WARNING('[WOT-GIM Replay] Timed out waiting for world ready after 45s')
        if _pending_job.get('mode') == 'benchmark':
            _benchmark_error('Timed out waiting for replay world')
            return
        _job_phase = 'done'
        return
    _schedule_ready_poll()


def _maybe_pickup_active_job():
    global _session_replay_path, _pending_job, _job_phase, _ready_poll_cb, _ready_wait_start_ts
    if not _is_replay_playing():
        return
    _session_replay_path = _get_replay_path() or _session_replay_path
    if _pending_job is not None:
        return
    job = _load_fresh_active_job(check_replay=False)
    if job is None:
        return
    mode = job.get('mode')
    if mode not in ('capture', 'scene', 'benchmark'):
        return
    if mode == 'benchmark':
        try:
            _benchmark_prepare(job)
        except Exception as exc:
            _benchmark_error(exc)
            _remove_file_silent(_active_job_path())
            return
    elif _load_fresh_active_job(check_replay=True) is None:
        return
    LOG_NOTE('[WOT-GIM Replay] Loaded job: mode=%s scene=%s target_t=%.3f' % (mode, job.get('scene_id') or '', float(job.get('time_sec', 0.0) or 0.0)))
    _remove_file_silent(_active_job_path())
    _pending_job = job
    if mode == 'capture':
        if _is_world_ready():
            _job_phase = 'done'
            _notify(u'WOT G.I.M: Replay ready \u2014 F3 free cam, Ctrl+F8 save scene')
        else:
            _job_phase = 'waiting_ready'
            _ready_wait_start_ts = time.time()
            _schedule_ready_poll()
        return
    _job_phase = 'waiting_ready'
    _ready_wait_start_ts = time.time()
    if _is_world_ready():
        _ready_poll_cb = _schedule_cb(_READY_SETTLE_SEC, _on_world_ready_settled)
    else:
        _schedule_ready_poll()


def _cleanup_job_state(*_args, **_kwargs):
    global _prev_mode, _active_scene_id, _time_warp_state, _session_replay_path
    global _pending_job, _job_phase, _ready_poll_cb, _ready_wait_start_ts, _last_rot_ts
    global _desired_video_fov, _benchmark
    _cancel_all_cbs()
    _set_world_draw_suppressed(False)
    _time_warp_state = None
    _prev_mode = None
    _active_scene_id = None
    _session_replay_path = ''
    _pending_job = None
    _job_phase = None
    _ready_poll_cb = None
    _ready_wait_start_ts = 0.0
    _last_rot_ts = None
    _desired_video_fov = None
    _benchmark = None


def _on_replay_terminated(*_args, **_kwargs):
    if _job_phase == 'warping' and _pending_job is not None:
        LOG_NOTE('[WOT-GIM Replay] Ignoring onReplayTerminated during active warp')
        return
    if _benchmark is not None and _job_phase == 'benchmark_combat':
        try:
            _benchmark_finish_combat()
        except Exception as exc:
            _benchmark_error(exc)
    elif _benchmark is not None and _job_phase != 'done':
        _benchmark_error('Replay terminated before benchmark completed')
    _cleanup_job_state()


def _call_orig(fn, self_obj, args, kwargs):
    if not args and not kwargs:
        return fn(self_obj)
    if not kwargs:
        if len(args) == 1:
            return fn(self_obj, args[0])
        if len(args) == 2:
            return fn(self_obj, args[0], args[1])
    try:
        import __builtin__
        return __builtin__.apply(fn, (self_obj,) + args, kwargs)
    except ImportError:
        return fn(self_obj)


def _wrapped_get_logos(self, *args, **kwargs):
    if _load_fresh_active_job(check_replay=False) is not None:
        return ()
    if _orig_get_logos is not None:
        return _call_orig(_orig_get_logos, self, args, kwargs)
    return ()


def _wrapped_pbh_start(self, *args, **kwargs):
    if _is_replay_playing() and (_pending_job is not None or _load_fresh_active_job(check_replay=False) is not None):
        skip = getattr(self, '_PrebattleHighlightsController__skipPrebattleHighlights', None)
        if callable(skip):
            skip()
        return None
    if _orig_pbh_start is not None:
        return _call_orig(_orig_pbh_start, self, args, kwargs)
    return None


def _wrapped_on_client_version_differs(self, *args, **kwargs):
    job = _load_fresh_active_job(check_replay=False)
    if job is not None and job.get('auto_accept_version'):
        self.acceptVersionDiffering()
        return
    if _orig_on_client_version_differs is not None:
        return _call_orig(_orig_on_client_version_differs, self, args, kwargs)


def _wrapped_on_battle_loading_finished(self, *args, **kwargs):
    res = None
    if _orig_on_battle_loading_finished is not None:
        res = _call_orig(_orig_on_battle_loading_finished, self, args, kwargs)
    if _is_replay_playing():
        _maybe_pickup_active_job()
    return res


def _wrapped_on_client_ready(self, *args, **kwargs):
    res = None
    if _orig_on_client_ready is not None:
        res = _call_orig(_orig_on_client_ready, self, args, kwargs)
    if _is_replay_playing():
        _maybe_pickup_active_job()
    return res


def init():
    global _hooked, _orig_on_client_version_differs, _orig_on_battle_loading_finished, _orig_on_client_ready
    global _orig_br_handle_mouse_event, _orig_vc_handle_mouse_event, _orig_vc_update
    global _orig_get_logos, _orig_pbh_start
    if _hooked:
        return
    try:
        inst = getattr(InputHandler, 'g_instance', None)
        if inst is not None:
            inst.onKeyDown += _on_key_down
        br_cls = BattleReplay.BattleReplay
        _orig_on_client_version_differs = br_cls.onClientVersionDiffers
        br_cls.onClientVersionDiffers = _wrapped_on_client_version_differs
        _orig_on_battle_loading_finished = br_cls.onBattleLoadingFinished
        br_cls.onBattleLoadingFinished = _wrapped_on_battle_loading_finished
        _orig_on_client_ready = getattr(br_cls, 'onClientReady', None)
        br_cls.onClientReady = _wrapped_on_client_ready
        if hasattr(br_cls, 'handleMouseEvent'):
            _orig_br_handle_mouse_event = br_cls.handleMouseEvent
            br_cls.handleMouseEvent = _wrapped_br_handle_mouse_event
        if VideoCamera is not None:
            if hasattr(VideoCamera, 'handleMouseEvent'):
                _orig_vc_handle_mouse_event = VideoCamera.handleMouseEvent
                VideoCamera.handleMouseEvent = _wrapped_vc_handle_mouse_event
            if hasattr(VideoCamera, '_update'):
                _orig_vc_update = VideoCamera._update
                VideoCamera._update = _wrapped_vc_update
        if GameLoadingSettings is not None and hasattr(GameLoadingSettings, 'getLogos'):
            _orig_get_logos = GameLoadingSettings.getLogos
            GameLoadingSettings.getLogos = _wrapped_get_logos
        if PrebattleHighlightsController is not None and hasattr(PrebattleHighlightsController, '_PrebattleHighlightsController__start'):
            _orig_pbh_start = PrebattleHighlightsController._PrebattleHighlightsController__start
            PrebattleHighlightsController._PrebattleHighlightsController__start = _wrapped_pbh_start
        g_replayEvents.onTimeWarpFinish += _on_time_warp_finish
        g_replayEvents.onReplayTerminated += _on_replay_terminated
        _hooked = True
        LOG_NOTE('[WOT-GIM Replay] Replay Lab mod initialized')
    except Exception as exc:
        LOG_WARNING('[WOT-GIM Replay] Failed to hook Replay Lab events: %s' % (exc,))


def fini():
    global _hooked, _orig_on_client_version_differs, _orig_on_battle_loading_finished, _orig_on_client_ready
    global _orig_br_handle_mouse_event, _orig_vc_handle_mouse_event, _orig_vc_update
    global _orig_get_logos, _orig_pbh_start
    _cleanup_job_state()
    if _hooked:
        try:
            inst = getattr(InputHandler, 'g_instance', None)
            if inst is not None:
                inst.onKeyDown -= _on_key_down
        except Exception:
            pass
        try:
            br_cls = BattleReplay.BattleReplay
            if _orig_on_client_version_differs is not None:
                br_cls.onClientVersionDiffers = _orig_on_client_version_differs
            if _orig_on_battle_loading_finished is not None:
                br_cls.onBattleLoadingFinished = _orig_on_battle_loading_finished
            if _orig_on_client_ready is not None:
                br_cls.onClientReady = _orig_on_client_ready
            elif hasattr(br_cls, 'onClientReady'):
                delattr(br_cls, 'onClientReady')
            if _orig_br_handle_mouse_event is not None:
                br_cls.handleMouseEvent = _orig_br_handle_mouse_event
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
        try:
            if GameLoadingSettings is not None and _orig_get_logos is not None:
                GameLoadingSettings.getLogos = _orig_get_logos
        except Exception:
            pass
        try:
            if PrebattleHighlightsController is not None and _orig_pbh_start is not None:
                PrebattleHighlightsController._PrebattleHighlightsController__start = _orig_pbh_start
        except Exception:
            pass
        try:
            g_replayEvents.onTimeWarpFinish -= _on_time_warp_finish
            g_replayEvents.onReplayTerminated -= _on_replay_terminated
        except Exception:
            pass
        _orig_on_client_version_differs = None
        _orig_on_battle_loading_finished = None
        _orig_on_client_ready = None
        _orig_br_handle_mouse_event = None
        _orig_vc_handle_mouse_event = None
        _orig_vc_update = None
        _orig_get_logos = None
        _orig_pbh_start = None
        _hooked = False
