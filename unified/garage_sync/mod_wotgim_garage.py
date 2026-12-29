# -*- coding: utf-8 -*-
"""Read-only Hangar exporter for WOT G.I.M (runs inside WoT Python 2.7)."""

import json
import os
import time

import BigWorld
from PlayerEvents import g_playerEvents
from debug_utils import LOG_WARNING
from gui.shared.gui_items import GUI_ITEM_TYPE
from gui.shared.utils.requesters import REQ_CRITERIA
from helpers import dependency
from items.components.c11n_constants import SeasonType
from skeletons.gui.shared import IItemsCache

_DEBOUNCE_SEC = 1.5
# The Hangar event fires while the item cache is still syncing (8.5 s seen), so ask again.
_RETRY_SEC = 2.0
_MAX_RETRIES = 90
_retries = 0
_pending_cb = None
_hooked = False


def _snapshot_path():
    override = os.environ.get('WOT_GIM_GARAGE_SNAPSHOT')
    if override:
        return override
    base = os.environ.get('LOCALAPPDATA') or os.path.expanduser('~')
    return os.path.join(base, 'WOT-GIM', 'garage_snapshot.json')


def _norm_tex_path(raw_path):
    if not raw_path:
        return ''
    return raw_path.replace('\\', '/').lstrip('/')


def _lookup_style_item(items_cache, style_id):
    """Resolve a customization style ID via compact descriptor, verifying GUI_ITEM_TYPE.STYLE."""
    try:
        sid = int(style_id)
    except (TypeError, ValueError):
        return None
    if sid <= 0:
        return None
    try:
        from items import makeIntCompactDescrByID
        from items.components.c11n_constants import CustomizationType
        int_cd = makeIntCompactDescrByID('customizationItem', CustomizationType.STYLE, sid)
        item = items_cache.items.getItemByCD(int_cd)
    except Exception:
        return None
    if item is None or getattr(item, 'itemTypeID', None) != GUI_ITEM_TYPE.STYLE:
        return None
    return item


def _collect_outfit_camos(outfit, items_cache, season, veh_int_cd, camos_by_tex):
    if outfit is None:
        return
    cds = set()
    try:
        for int_cd in outfit.items():
            cds.add(int_cd)
    except Exception:
        pass
    style_outfit = None
    style_id = getattr(outfit, 'id', 0)
    if style_id:
        style_item = _lookup_style_item(items_cache, style_id)
        if style_item is not None and hasattr(style_item, 'getOutfit'):
            try:
                style_outfit = style_item.getOutfit(season, veh_int_cd)
                if style_outfit is not None:
                    for int_cd in style_outfit.items():
                        cds.add(int_cd)
            except Exception:
                pass
    for int_cd in cds:
        try:
            item = items_cache.items.getItemByCD(int_cd)
        except Exception:
            continue
        if item is None:
            continue
        if getattr(item, 'itemTypeID', None) != GUI_ITEM_TYPE.CAMOUFLAGE:
            continue
        tex = _norm_tex_path(getattr(item, 'texture', ''))
        if not tex:
            continue
        camos_by_tex[tex] = {
            'texture': tex,
            'name': getattr(item, 'userName', '') or '',
        }
    return style_outfit


def _collect_outfit_attachments(outfit, items_cache, attachments):
    if outfit is None:
        return
    try:
        cds = list(outfit.items())
    except Exception:
        return
    for int_cd in cds:
        try:
            item = items_cache.items.getItemByCD(int_cd)
            if item is None or item.itemTypeID != GUI_ITEM_TYPE.ATTACHMENT:
                continue
            item_id = int(item.id)
            if item_id > 0:
                attachments[item_id] = {'id': item_id, 'name': item.userName or str(item_id)}
        except Exception:
            continue


def _collect_vehicle_record(veh, items_cache):
    raw_name = getattr(veh, 'name', '') or ''
    if ':' in raw_name:
        nation_tag, vehicle_dir = raw_name.split(':', 1)
    else:
        nation_tag, vehicle_dir = '', raw_name
    if not vehicle_dir:
        return None

    seasons = getattr(SeasonType, 'COMMON_SEASONS', (1, 2, 4))
    styles_by_key = {}
    camos_by_tex = {}
    attachments = {}
    veh_int_cd = getattr(veh, 'intCD', 0)

    for season in seasons:
        try:
            outfit = veh.getOutfit(season)
        except Exception:
            outfit = None
        if outfit is None:
            continue

        style_id = getattr(outfit, 'id', 0)
        models_set = getattr(outfit, 'modelsSet', '') or ''
        if style_id:
            lookup = globals().get('_lookup_style_item')
            style_item = lookup(items_cache, style_id) if lookup is not None else None
            style_name = getattr(style_item, 'userName', '') if style_item is not None else ''
            is_3d = bool((style_item is not None and getattr(style_item, 'is3D', False)) or models_set)
            s_key = (int(style_id), models_set)
            if s_key not in styles_by_key:
                styles_by_key[s_key] = {
                    'id': int(style_id),
                    'name': style_name or models_set or '',
                    'name_verified': bool(style_name),
                    'is_3d': is_3d,
                    'models_set': models_set,
                }
        elif models_set:
            s_key = (0, models_set)
            if s_key not in styles_by_key:
                styles_by_key[s_key] = {
                    'id': 0,
                    'name': models_set,
                    'name_verified': False,
                    'is_3d': True,
                    'models_set': models_set,
                }

        style_outfit = _collect_outfit_camos(outfit, items_cache, season, veh_int_cd, camos_by_tex)
        _collect_outfit_attachments(outfit, items_cache, attachments)
        if style_outfit is not outfit:
            _collect_outfit_attachments(style_outfit, items_cache, attachments)

    return {
        'nation_tag': nation_tag,
        'vehicle_dir': vehicle_dir,
        'display_name': getattr(veh, 'userName', '') or vehicle_dir,
        'tier': int(getattr(veh, 'level', 0) or 0),
        'styles': list(styles_by_key.values()),
        'camos': list(camos_by_tex.values()),
        'attachments': list(attachments.values()),
    }


def _collect_account_identity():
    """Collect non-secret account identity for EU inventory tracking (never tokens/emails)."""
    account_id = ''
    realm = ''
    name = ''
    try:
        player = BigWorld.player()
    except Exception:
        player = None
    if player is not None:
        try:
            db_id = getattr(player, 'databaseID', None)
            if db_id is not None and int(db_id) > 0:
                account_id = str(int(db_id))
        except Exception:
            account_id = ''
        try:
            raw_name = getattr(player, 'name', '') or ''
            if raw_name:
                if isinstance(raw_name, bytes):
                    raw_name = raw_name.decode('utf-8', 'replace')
                name = raw_name.strip()[:64]
        except Exception:
            name = ''
    try:
        import constants
        raw_realm = getattr(constants, 'CURRENT_REALM', '') or ''
        if raw_realm:
            if isinstance(raw_realm, bytes):
                raw_realm = raw_realm.decode('utf-8', 'replace')
            realm = raw_realm.strip().upper()
    except Exception:
        realm = ''
    return {
        'account_id': account_id,
        'account_realm': realm,
        'account_name': name,
    }


def _export_garage():
    global _pending_cb, _retries
    _pending_cb = None
    try:
        items_cache = dependency.instance(IItemsCache)
        if items_cache is None or not getattr(items_cache, 'isSynced', lambda: True)():
            if _retries < _MAX_RETRIES:
                _retries += 1
                _pending_cb = BigWorld.callback(_RETRY_SEC, _export_garage)
            else:
                LOG_WARNING('[WOT-GIM] Garage export gave up: the item cache never synced')
            return
        vehicles = items_cache.items.getVehicles(REQ_CRITERIA.INVENTORY)
        records = []
        for veh in vehicles.values():
            rec = _collect_vehicle_record(veh, items_cache)
            if rec is not None:
                records.append(rec)

        records.sort(key=lambda r: (r['tier'], r['vehicle_dir']))
        identity = _collect_account_identity()
        payload = {
            'version': 1,
            'style_format': 2,
            'source': 'hangar_mod',
            'account_id': identity['account_id'],
            'account_realm': identity['account_realm'],
            'account_name': identity['account_name'],
            'attachments_available': True,
            'updated_at': int(time.time()),
            'vehicles': records,
        }
        dst = _snapshot_path()
        parent = os.path.dirname(dst)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent)
        tmp = dst + '.tmp'
        raw = json.dumps(payload, ensure_ascii=True, indent=2)
        if not isinstance(raw, bytes):
            raw = raw.encode('utf-8')
        fh = open(tmp, 'wb')
        try:
            fh.write(raw)
        finally:
            fh.close()
        bak = dst + '.bak'
        if os.path.exists(bak):
            try:
                os.remove(bak)
            except OSError:
                pass
        had_dst = os.path.exists(dst)
        if had_dst:
            os.rename(dst, bak)
        try:
            os.rename(tmp, dst)
        except OSError:
            if had_dst and os.path.exists(bak) and not os.path.exists(dst):
                try:
                    os.rename(bak, dst)
                except OSError:
                    pass
            raise
        if had_dst and os.path.exists(bak):
            try:
                os.remove(bak)
            except OSError:
                pass
    except Exception as exc:
        LOG_WARNING('[WOT-GIM] Garage export failed: %s' % (exc,))


def _schedule_export(*_args, **_kwargs):
    global _pending_cb, _retries
    _retries = 0
    try:
        if _pending_cb is not None:
            try:
                BigWorld.cancelCallback(_pending_cb)
            except Exception:
                pass
            _pending_cb = None
        _pending_cb = BigWorld.callback(_DEBOUNCE_SEC, _export_garage)
    except Exception as exc:
        LOG_WARNING('[WOT-GIM] Garage export schedule failed: %s' % (exc,))


def init():
    global _hooked
    if _hooked:
        return
    try:
        g_playerEvents.onAccountShowGUI += _schedule_export
        g_playerEvents.onClientUpdated += _schedule_export
        g_playerEvents.onInventoryResync += _schedule_export
        _hooked = True
    except Exception as exc:
        LOG_WARNING('[WOT-GIM] Failed to hook Hangar events: %s' % (exc,))


def fini():
    global _hooked, _pending_cb
    if _pending_cb is not None:
        try:
            BigWorld.cancelCallback(_pending_cb)
        except Exception:
            pass
        _pending_cb = None
    if _hooked:
        try:
            g_playerEvents.onAccountShowGUI -= _schedule_export
            g_playerEvents.onClientUpdated -= _schedule_export
            g_playerEvents.onInventoryResync -= _schedule_export
        except Exception:
            pass
        _hooked = False
