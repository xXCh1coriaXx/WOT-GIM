# -*- coding: utf-8 -*-
"""Own-tank world-space OBB publisher for WOT G.I.M Own-Tank SSS (WoT Python 2.7)."""

import math
import mmap
import os
import re
import struct
import time

try:
    import BigWorld
except ImportError:
    BigWorld = None

try:
    import Math
except ImportError:
    Math = None

try:
    from debug_utils import LOG_WARNING
except ImportError:
    def LOG_WARNING(_msg):
        pass

try:
    from helpers import dependency
    from skeletons.gui.shared.utils import IHangarSpace
except ImportError:
    dependency = None
    IHangarSpace = None

try:
    import BattleReplay
except ImportError:
    BattleReplay = None

SHM_MAGIC = b'WGOT'
SHM_VERSION = 1
SHM_MAP_SIZE = 256
SHM_STRUCT_FORMAT = '<4sIIIQII48f'
SHM_STRUCT_SIZE = struct.calcsize(SHM_STRUCT_FORMAT)
SHM_SEQ_OFFSET = 12
SHM_OBB_MAX = 3
SHM_FLOATS_PER_OBB = 16
SHM_FLAG_ACTIVE = 1  # the own-tank boxes are valid
SHM_FLAG_REPLAY = 2  # a battle replay is playing: the proxy may spend more on tank shadows

PROXY_INI = 'win64/eu_shadow_proxy.ini'  # from the game folder, where the client runs

_ACTIVE_INTERVAL = 0.0
_IDLE_INTERVAL = 0.25


# Generous local-space padding (neg_xyz, pos_xyz) in metres so 70 km/h 1-frame motion
# and tall 3D attachments (lamp cages, roof MGs, stowage boxes) never clip.
PART_PADDING = {
    'Hull': ((0.65, 0.55, 0.75), (0.65, 0.55, 0.75)),
    'Turret': ((0.75, 0.40, 0.85), (0.75, 1.35, 0.85)),
    'Gun': ((0.40, 0.40, 0.65), (0.40, 0.40, 0.65)),
}

_FALLBACK_BOUNDS = {
    'Hull': ((-1.6, 0.0, -3.2), (1.6, 1.5, 3.2)),
    'Turret': ((-1.3, 0.0, -1.8), (1.3, 1.3, 1.4)),
    'Gun': ((-0.35, -0.35, -0.5), (0.35, 0.35, 4.5)),
}

_HEADER_STRUCT = struct.Struct('<4sIIIQII')
_OBB_STRUCT = struct.Struct('<16f')
_TIMESTAMP_STRUCT = struct.Struct('<Q')
_ZERO_OBB = (0.0,) * SHM_FLOATS_PER_OBB
_HEARTBEAT_MS = 250
_INF = float('inf')
_basis_axes = None


def shm_mapping_name(pid=None):
    if pid is None:
        pid = os.getpid()
    return u'Local\\WotGimOwnTank_%d' % int(pid)


def _is_finite(val):
    return not (math.isnan(val) or math.isinf(val))


def _vec3(v):
    if hasattr(v, 'x'):
        return (float(v.x), float(v.y), float(v.z))
    return (float(v[0]), float(v[1]), float(v[2]))


def _valid_bounds(bmin, bmax):
    if (not _is_finite(bmin[0]) or not _is_finite(bmin[1]) or not _is_finite(bmin[2]) or
            not _is_finite(bmax[0]) or not _is_finite(bmax[1]) or not _is_finite(bmax[2])):
        return False
    dx = bmax[0] - bmin[0]
    dy = bmax[1] - bmin[1]
    dz = bmax[2] - bmin[2]
    if dx < 0.0 or dy < 0.0 or dz < 0.0:
        return False
    return dx > 0.01 or dy > 0.01 or dz > 0.01


def merge_bounds(bounds_a, bounds_b):
    if bounds_a is None:
        return bounds_b
    if bounds_b is None:
        return bounds_a
    amin, amax = bounds_a
    bmin, bmax = bounds_b
    return (
        (min(amin[0], bmin[0]), min(amin[1], bmin[1]), min(amin[2], bmin[2])),
        (max(amax[0], bmax[0]), max(amax[1], bmax[1]), max(amax[2], bmax[2])),
    )


def padded_box(bmin, bmax, pad_neg, pad_pos):
    """(centre, half size) of padded bounds in the part's local space. Changes only with the model."""
    lo = [bmin[i] - pad_neg[i] for i in range(3)]
    hi = [bmax[i] + pad_pos[i] for i in range(3)]
    return (tuple(0.5 * (lo[i] + hi[i]) for i in range(3)),
            tuple(max(0.05, 0.5 * (hi[i] - lo[i])) for i in range(3)))


def place_box(origin, basis_x, basis_y, basis_z, box):
    """Build 16-float OBB payload: center.xyz/0, axisX.xyz/(1/hx), axisY.xyz/(1/hy), axisZ.xyz/(1/hz)."""
    # Runs three times a frame: no helper calls here.
    xx, xy, xz = basis_x
    yx, yy, yz = basis_y
    zx, zy, zz = basis_z
    len_x = math.sqrt(xx * xx + xy * xy + xz * xz)
    len_y = math.sqrt(yx * yx + yy * yy + yz * yz)
    len_z = math.sqrt(zx * zx + zy * zy + zz * zz)
    if not (1e-6 < len_x < _INF and 1e-6 < len_y < _INF and 1e-6 < len_z < _INF):  # also false for NaN
        return None

    (lcx, lcy, lcz), (hx, hy, hz) = box
    cx = origin[0] + lcx * xx + lcy * yx + lcz * zx
    cy = origin[1] + lcx * xy + lcy * yy + lcz * zy
    cz = origin[2] + lcx * xz + lcy * yz + lcz * zz
    if not (-_INF < cx < _INF and -_INF < cy < _INF and -_INF < cz < _INF):
        return None

    inv_x = 1.0 / len_x
    inv_y = 1.0 / len_y
    inv_z = 1.0 / len_z
    return (
        cx, cy, cz, 0.0,
        xx * inv_x, xy * inv_x, xz * inv_x, 1.0 / (hx * len_x),
        yx * inv_y, yy * inv_y, yz * inv_y, 1.0 / (hy * len_y),
        zx * inv_z, zy * inv_z, zz * inv_z, 1.0 / (hz * len_z),
    )


def _shm_flags(active, replay):
    return (SHM_FLAG_ACTIVE if active else 0) | (SHM_FLAG_REPLAY if replay else 0)


def pack_shm_bytes(pid, seq, timestamp_ms, active, obbs, replay=False):
    """Serialize OwnTankShm payload into exact 224-byte '<4sIIIQII48f' wire layout."""
    count = min(len(obbs), SHM_OBB_MAX) if active else 0
    parts = [
        _HEADER_STRUCT.pack(
            SHM_MAGIC,
            SHM_VERSION,
            int(pid) & 0xFFFFFFFF,
            int(seq) & 0xFFFFFFFF,
            int(timestamp_ms) & 0xFFFFFFFFFFFFFFFF,
            _shm_flags(active, replay),
            count,
        )
    ]
    for idx in range(SHM_OBB_MAX):
        obb = obbs[idx] if idx < count else _ZERO_OBB
        parts.append(_OBB_STRUCT.pack(
            obb[0], obb[1], obb[2], obb[3],
            obb[4], obb[5], obb[6], obb[7],
            obb[8], obb[9], obb[10], obb[11],
            obb[12], obb[13], obb[14], obb[15],
        ))
    return b''.join(parts)


def _matrix_basis(mat):
    global _basis_axes
    if _basis_axes is None:
        _basis_axes = (
            Math.Vector3(1.0, 0.0, 0.0),
            Math.Vector3(0.0, 1.0, 0.0),
            Math.Vector3(0.0, 0.0, 1.0),
        )
    ax, ay, az = _basis_axes
    origin = mat.translation
    bx = mat.applyVector(ax)
    by = mat.applyVector(ay)
    bz = mat.applyVector(az)
    return (origin.x, origin.y, origin.z), (bx.x, bx.y, bx.z), (by.x, by.y, by.z), (bz.x, bz.y, bz.z)


def transform_bounds_to_target(src_bounds, src_mat, dst_inv_mat):
    """Transform an AABB from src_mat space into dst_inv_mat's local space."""
    smin, smax = src_bounds
    min_x = min_y = min_z = None
    max_x = max_y = max_z = None
    for x in (smin[0], smax[0]):
        for y in (smin[1], smax[1]):
            for z in (smin[2], smax[2]):
                w = src_mat.applyPoint(Math.Vector3(x, y, z))
                lp = _vec3(dst_inv_mat.applyPoint(w))
                if min_x is None:
                    min_x = max_x = lp[0]
                    min_y = max_y = lp[1]
                    min_z = max_z = lp[2]
                else:
                    if lp[0] < min_x:
                        min_x = lp[0]
                    elif lp[0] > max_x:
                        max_x = lp[0]
                    if lp[1] < min_y:
                        min_y = lp[1]
                    elif lp[1] > max_y:
                        max_y = lp[1]
                    if lp[2] < min_z:
                        min_z = lp[2]
                    elif lp[2] > max_z:
                        max_z = lp[2]
    res = ((min_x, min_y, min_z), (max_x, max_y, max_z))
    return res if _valid_bounds(res[0], res[1]) else None


def _get_part_node(cm, primary, fallback):
    node_fn = getattr(cm, 'node', None)
    if node_fn is None:
        return None
    for name in (primary, fallback):
        try:
            node = node_fn(name)
            if node is not None:
                return node
        except Exception:
            pass
    return None


def _read_part_bounds(cm, app, part_idx):
    if cm is not None and hasattr(cm, 'getBoundsForPart'):
        try:
            b = cm.getBoundsForPart(part_idx)
            if b is not None and len(b) >= 2:
                bmin, bmax = _vec3(b[0]), _vec3(b[1])
                if _valid_bounds(bmin, bmax):
                    return (bmin, bmax)
        except Exception:
            pass
    cols = getattr(app, 'collisions', None)
    if cols is not None and hasattr(cols, 'getBoundingBox'):
        try:
            b = cols.getBoundingBox(part_idx)
            if b is not None and len(b) >= 2:
                bmin, bmax = _vec3(b[0]), _vec3(b[1])
                if _valid_bounds(bmin, bmax):
                    return (bmin, bmax)
        except Exception:
            pass
    return None


# Part bounds and node handles in each part's local space only change with the model: cache them
# so the per-frame tick costs 3 node matrix reads instead of bound queries, node lookups and 8 point transforms.
_bounds_cache = {'cm': None, 'boxes': None, 'nodes': None}


def _clear_bounds_cache():
    _bounds_cache['cm'] = None
    _bounds_cache['boxes'] = None
    _bounds_cache['nodes'] = None


def _local_part_boxes(cm, app):
    """Padded (hull+chassis in hull space, turret, gun) boxes for this compound model."""
    if _bounds_cache['cm'] is cm and _bounds_cache['boxes'] is not None:
        return _bounds_cache['boxes']
    hull_bounds = _read_part_bounds(cm, app, 1)
    chassis_bounds = _read_part_bounds(cm, app, 0)
    if chassis_bounds is not None:
        chassis_node = _get_part_node(cm, 'Chassis', 'chassis')
        hull_node = _get_part_node(cm, 'Hull', 'hull')
        if chassis_node is not None and hull_node is not None:
            try:
                hull_inv = Math.Matrix(hull_node)
                hull_inv.invert()
                chassis_in_hull = transform_bounds_to_target(chassis_bounds, Math.Matrix(chassis_node), hull_inv)
                if chassis_in_hull is not None:
                    hull_bounds = merge_bounds(hull_bounds, chassis_in_hull)
            except Exception:
                hull_bounds = merge_bounds(hull_bounds, chassis_bounds)
        else:
            hull_bounds = merge_bounds(hull_bounds, chassis_bounds)
    bounds = {'Hull': hull_bounds, 'Turret': _read_part_bounds(cm, app, 2), 'Gun': _read_part_bounds(cm, app, 3)}
    boxes = []
    for part in ('Hull', 'Turret', 'Gun'):
        bmin, bmax = bounds[part] or _FALLBACK_BOUNDS[part]
        pad_neg, pad_pos = PART_PADDING[part]
        boxes.append(padded_box(bmin, bmax, pad_neg, pad_pos))
    _bounds_cache['cm'] = cm
    _bounds_cache['boxes'] = boxes
    _bounds_cache['nodes'] = None
    return boxes


def extract_vehicle_obbs(veh):
    """Extract up to 3 padded world-space OBBs (Hull+Chassis, Turret, Gun) from a vehicle."""
    if veh is None or Math is None:
        return []
    app = getattr(veh, 'appearance', None)
    cm = getattr(app, 'compoundModel', None) if app is not None else None
    if cm is None:
        return []

    try:
        boxes = _local_part_boxes(cm, app)
    except Exception:
        return []

    cached_nodes = _bounds_cache['nodes'] if _bounds_cache['cm'] is cm else None
    if cached_nodes is not None:
        hull_node, turret_node, gun_node = cached_nodes
    else:
        hull_node = _get_part_node(cm, 'Hull', 'hull')
        turret_node = _get_part_node(cm, 'Turret', 'turret')
        gun_node = _get_part_node(cm, 'Gun', 'gun')
        if _bounds_cache['cm'] is cm and hull_node is not None and turret_node is not None and gun_node is not None:
            _bounds_cache['nodes'] = (hull_node, turret_node, gun_node)
    if hull_node is None:
        hull_node = getattr(cm, 'matrix', None) or getattr(veh, 'matrix', None)
    obbs = []
    for node, box in zip((hull_node, turret_node, gun_node), boxes):
        if node is None:
            continue
        try:
            origin, bx, by, bz = _matrix_basis(Math.Matrix(node))
            obb = place_box(origin, bx, by, bz, box)
            if obb is not None:
                obbs.append(obb)
        except Exception:
            pass
    return obbs


def _find_own_vehicle():
    if BigWorld is None:
        return None
    player = None
    try:
        player = BigWorld.player()
    except Exception:
        player = None
    if player is not None:
        veh = None
        get_attached = getattr(player, 'getVehicleAttached', None)
        if callable(get_attached):
            try:
                veh = get_attached()
            except Exception:
                veh = None
        if veh is None:
            vid = getattr(player, 'playerVehicleID', None)
            if vid:
                try:
                    veh = BigWorld.entity(vid)
                except Exception:
                    veh = None
        if veh is not None:
            app = getattr(veh, 'appearance', None)
            if app is not None and getattr(app, 'compoundModel', None) is not None:
                return veh

    if dependency is not None and IHangarSpace is not None:
        try:
            hangar = dependency.instance(IHangarSpace)
            space = getattr(hangar, 'space', None) if hangar is not None else None
            get_veh = getattr(space, 'getVehicleEntity', None) if space is not None else None
            if callable(get_veh):
                veh = get_veh()
                if veh is not None:
                    app = getattr(veh, 'appearance', None)
                    if app is not None and getattr(app, 'compoundModel', None) is not None:
                        return veh
        except Exception:
            pass
    return None


def _replay_playing():
    try:
        ctrl = getattr(BattleReplay, 'g_replayCtrl', None)
        return bool(BattleReplay.isPlaying() and not getattr(ctrl, 'isRecording', False))
    except Exception:
        return False


def _now_ms():
    """Wall-clock Unix milliseconds. The proxy reads the same clock; WoT's Python cannot call GetTickCount64."""
    return int(time.time() * 1000.0)


_SEQ_STRUCT = struct.Struct('<I')


class _ShmPublisher(object):
    """Named shared memory (mmap tagname, no file I/O) with a seqlock. WoT's Python has mmap but no Win32 FFI."""

    def __init__(self, pid=None, name=None):
        self._map = None
        self._seq = 0
        self._pid = int(os.getpid() if pid is None else pid) & 0xFFFFFFFF
        self._name = shm_mapping_name(self._pid) if name is None else name
        self._buf = bytearray(SHM_STRUCT_SIZE)
        self._last_flags = None
        self._last_obbs = None
        self._last_write_ms = 0

    def open(self):
        if self._map is not None:
            return True
        try:
            view = mmap.mmap(-1, SHM_MAP_SIZE, str(self._name))
        except (EnvironmentError, ValueError):
            return False
        now_ms = _now_ms()
        view[0:SHM_STRUCT_SIZE] = pack_shm_bytes(self._pid, 0, now_ms, False, ())
        self._map = view
        self._seq = 0
        self._last_flags = 0
        self._last_obbs = ()
        self._last_write_ms = now_ms
        return True

    def write(self, active, obbs, replay=False):
        view = self._map
        if view is None:
            return
        now_ms = _now_ms()
        is_active = bool(active)
        count = min(len(obbs), SHM_OBB_MAX) if is_active else 0
        cur_obbs = tuple(obbs[:count]) if count else ()
        flags = _shm_flags(is_active, replay)
        same_pose = (flags == self._last_flags and cur_obbs == self._last_obbs)
        if same_pose and 0 <= (now_ms - self._last_write_ms) < _HEARTBEAT_MS:
            return
        odd = (self._seq + 1) & 0xFFFFFFFF
        if (odd & 1) == 0:
            odd = (odd + 1) & 0xFFFFFFFF
        view[SHM_SEQ_OFFSET:SHM_SEQ_OFFSET + 4] = _SEQ_STRUCT.pack(odd)
        if same_pose:
            view[16:24] = _TIMESTAMP_STRUCT.pack(int(now_ms) & 0xFFFFFFFFFFFFFFFF)
        else:
            buf = self._buf
            _HEADER_STRUCT.pack_into(
                buf, 0, SHM_MAGIC, SHM_VERSION, self._pid, odd,
                int(now_ms) & 0xFFFFFFFFFFFFFFFF, flags, count,
            )
            for idx in range(SHM_OBB_MAX):
                obb = cur_obbs[idx] if idx < count else _ZERO_OBB
                _OBB_STRUCT.pack_into(
                    buf, 32 + idx * 64,
                    obb[0], obb[1], obb[2], obb[3],
                    obb[4], obb[5], obb[6], obb[7],
                    obb[8], obb[9], obb[10], obb[11],
                    obb[12], obb[13], obb[14], obb[15],
                )
            view[16:SHM_STRUCT_SIZE] = bytes(buf[16:])
            self._last_flags = flags
            self._last_obbs = cur_obbs
        self._last_write_ms = now_ms
        even = (odd + 1) & 0xFFFFFFFF
        self._seq = even
        view[SHM_SEQ_OFFSET:SHM_SEQ_OFFSET + 4] = _SEQ_STRUCT.pack(even)

    def close(self):
        if self._map is not None:
            try:
                self._last_flags = None
                self._last_obbs = None
                self.write(False, ())
            except Exception:
                pass
            try:
                self._map.close()
            except Exception:
                pass
        self._map = None


_publisher = None
_cb_id = None
_running = False


def _tick():
    global _cb_id
    _cb_id = None
    if not _running or _publisher is None:
        return
    next_delay = _IDLE_INTERVAL
    try:
        replay = _replay_playing()
        # In a replay the proxy shades every tank and never reads the boxes (Pass::ReadShm): send only the flag.
        veh = None if replay else _find_own_vehicle()
        if veh is not None:
            obbs = extract_vehicle_obbs(veh)
            _publisher.write(bool(obbs), obbs)
        else:
            _publisher.write(False, (), replay)
            _clear_bounds_cache()  # do not keep a dead model alive
        if replay or veh is not None:
            next_delay = _ACTIVE_INTERVAL
    except Exception:
        try:
            _publisher.write(False, ())
        except Exception:
            pass
    if _running and BigWorld is not None:
        try:
            _cb_id = BigWorld.callback(next_delay, _tick)
        except Exception:
            _cb_id = None


def _switched_off(ini_path=PROXY_INI):
    """The proxy reads this setting once, at launch, and never looks at the boxes when it is 0. No file: not known."""
    try:
        with open(ini_path, 'rb') as ini:
            value = re.search(br'(?im)^[ \t]*OwnTankSSS[ \t]*=[ \t]*(\d+)', ini.read())
        return value is not None and int(value.group(1)) == 0
    except (EnvironmentError, ValueError):
        return False


def init():
    global _publisher, _cb_id, _running
    if _running or _switched_off():
        return
    try:
        pub = _ShmPublisher()
        if not pub.open():
            LOG_WARNING('[WOT-GIM] Own-tank SHM open failed')
            return
        _publisher = pub
        _running = True
        if BigWorld is not None:
            _cb_id = BigWorld.callback(_IDLE_INTERVAL, _tick)
    except Exception as exc:
        LOG_WARNING('[WOT-GIM] Own-tank tracker init failed: %s' % (exc,))


def fini():
    global _publisher, _cb_id, _running
    _running = False
    _clear_bounds_cache()
    if _cb_id is not None and BigWorld is not None:
        try:
            BigWorld.cancelCallback(_cb_id)
        except Exception:
            pass
        _cb_id = None
    if _publisher is not None:
        try:
            _publisher.close()
        except Exception:
            pass
        _publisher = None
