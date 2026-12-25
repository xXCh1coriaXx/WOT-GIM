#include "exe_opt.h"
#include "py_opt.h"
#include "config.h"
#include "frame_tracker.h"
#include "hook_utils.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

namespace {

static const char kWotCpuOptPyCode[] = R"PYCODE(
def _wot_cpu_opt_install(enable_gc, enable_enter, log_path=None, marker_idle=False, marker_health=False):
    import sys
    if getattr(sys, '_wot_cpu_opt_installed', False):
        return
    sys._wot_cpu_opt_installed = True
    stats = {
        'gc_enter': 0, 'gc_exit': 0,
        'outfit_calls': 0, 'outfit_skips': 0, 'outfit_data_hits': 0,
        'sticker_parks': 0, 'sticker_unparks': 0,
        'dmg_kept': 0, 'descr_hits': 0, 'descr_misses': 0,
        'tab_loaded': 0, 'tab_skips': 0, 'tab_flushes': 0,
        'slot_hits': 0, 'slot_misses': 0, 'vc_cache_hits': 0, 'cb_cache_hits': 0, 'sf_py_deferred': 0,
        'hud_queued': 0, 'hud_splits': 0, 'postmortem_warm': 0,
        'ribbons_queued': 0, 'msgs_queued': 0,
        'postmortem_queued': 0, 'action_markers_queued': 0,
        'dirt_skips': 0, 'marker_idle_skips': 0, 'marker_health_skips': 0,
        'errors': []
    }
    sys._wot_cpu_opt_stats = stats
    _log_path = 'wot_cpu_opt_py.log' if log_path is None else log_path  # '' = diagnostic logs off
    _work_ms = getattr(sys, '_wot_work_ms', lambda: 0.0)

    def _flush_stats():
        if not _log_path:
            return
        try:
            with open(_log_path, 'wb') as f:
                f.write(repr(stats) + '\n')
        except Exception:
            pass

    _arena = [None]
    _set_battle = getattr(sys, '_wot_battle_ui', None)
    if enable_gc:
        try:
            import gc
            _saved_threshold = [None]
            from gui.battle_control.controllers.appearance_cache_ctrls.default_appearance_cache_ctrl import DefaultAppearanceCacheController
            _orig_arena_done = DefaultAppearanceCacheController.arenaLoadCompleted
            _orig_stop_ctrl = DefaultAppearanceCacheController.stopControl

            def _opt_arena_done(self, *args, **kwargs):
                result = _orig_arena_done(self, *args, **kwargs)
                if _arena[0] is self:
                    return result
                if _arena[0] is None:
                    _saved_threshold[0] = gc.get_threshold()
                _arena[0] = self
                if _set_battle:
                    _set_battle(True)
                try:
                    gc.set_threshold(50000, 20, 20)
                    stats['gc_enter'] += 1
                    _flush_stats()
                except Exception as e:
                    stats['errors'].append('gc_enter:' + repr(e))
                # Load the spectator template before the first camera switch.
                # makeHtmlString returns a string only. No UI call or player change.
                if enable_enter:
                    try:
                        panel = sys.modules.get('gui.Scaleform.daapi.view.battle.shared.postmortem_panel')
                        if panel is not None:
                            panel.makeHtmlString('html_templates:battle/postmortemMessages',
                                                 'other', ctx={'name': '', 'health': 100})
                            stats['postmortem_warm'] += 1
                    except Exception as e:
                        stats['errors'].append('postmortem:' + repr(e))
                return result

            def _opt_stop_ctrl(self, *args, **kwargs):
                if _arena[0] is not self:
                    return _orig_stop_ctrl(self, *args, **kwargs)
                _arena[0] = None
                if _set_battle:
                    _set_battle(False)
                try:
                    gc.set_threshold(*_saved_threshold[0])
                    gc.collect()
                    stats['gc_exit'] += 1
                    _flush_stats()
                except Exception as e:
                    stats['errors'].append('gc_exit:' + repr(e))
                return _orig_stop_ctrl(self, *args, **kwargs)

            DefaultAppearanceCacheController.arenaLoadCompleted = _opt_arena_done
            DefaultAppearanceCacheController.stopControl = _opt_stop_ctrl
        except Exception as e:
            stats['errors'].append('gc_hook:' + repr(e))

    if marker_idle:
        try:
            _vmp = __import__('gui.Scaleform.daapi.view.battle.shared.markers2d.vehicle_plugins',
                              fromlist=['VehicleMarkerPlugin']).VehicleMarkerPlugin
            _orig_status = _vmp._updateStatusMarkerState

            # Every tank that appears gets hides for statuses it never had. With no status active the
            # movie is already in its hidden state, so the call only redraws the whole marker.
            def _opt_status(self, vehicleID, isShown, *args, **kwargs):
                if not isShown and not self._markersStates.get(vehicleID):
                    stats['marker_idle_skips'] += 1
                    return
                return _orig_status(self, vehicleID, isShown, *args, **kwargs)

            _vmp._updateStatusMarkerState = _opt_status
        except Exception as e:
            stats['errors'].append('marker_idle:' + repr(e))

    if marker_health:
        try:
            _vmh = __import__('gui.Scaleform.daapi.view.battle.shared.markers2d.vehicle_plugins',
                              fromlist=['VehicleMarkerPlugin']).VehicleMarkerPlugin
            _orig_set_health = _vmh._setHealthMarker
            _orig_update_health = _vmh._updateVehicleHealth
            _health_set = [None]  # (vehicleID, handle, health) of the latest plain setHealth

            def _opt_set_health(self, vehicleID, handle, newHealth):
                _health_set[0] = None
                res = _orig_set_health(self, vehicleID, handle, newHealth)
                _health_set[0] = (vehicleID, handle, newHealth)
                return res

            # A tank that appears gets its health set, then the same value again as an "update" with no
            # attacker. The second call only redraws the bar and starts a hit flash of zero width.
            def _opt_update_health(self, vehicleID, handle, newHealth, aInfo, attackReasonID):
                if (aInfo is None and not attackReasonID and newHealth > 0
                        and _health_set[0] == (vehicleID, handle, newHealth)):
                    stats['marker_health_skips'] += 1
                    return
                _health_set[0] = None
                return _orig_update_health(self, vehicleID, handle, newHealth, aInfo, attackReasonID)

            _vmh._setHealthMarker = _opt_set_health
            _vmh._updateVehicleHealth = _opt_update_health
        except Exception as e:
            stats['errors'].append('marker_health:' + repr(e))

    if enable_enter:
        try:
            from vehicle_systems.CompoundAppearance import CompoundAppearance
            from vehicle_systems import camouflages
            _orig_apply_outfit = CompoundAppearance._CompoundAppearance__applyVehicleOutfit
            _orig_ca_attach = CompoundAppearance._attachStickers
            _orig_fashions = camouflages.updateFashions

            def _outfit_signature(app):
                try:
                    outfit = app.outfit
                    if app.isDestroyed or outfit is None or app.gameObject is None or app.compoundModel is None:
                        return None
                    style = outfit.style
                    if style and style.isProgression:
                        return None
                    fashions = tuple(app.fashions)
                    if not fashions or not all(fashions):
                        return None
                    return (id(app.gameObject), id(app.compoundModel), tuple(map(id, fashions)),
                            app.typeDescriptor.makeCompactDescr(), outfit.modelsSet,
                            app.damageState.modelState, outfit.pack())
                except Exception as e:
                    if len(stats['errors']) < 8:
                        stats['errors'].append('outfit_sig:' + repr(e))
                    return None

            # Only reuse a previous successful setVehicle pass (as in V6).
            # A queued preload is not evidence that the component is live.
            # The preload's camouflage, paint and decal values are kept for that first pass, which still
            # creates the component but does not work the same values out again.
            _orig_outfit_data = camouflages.getOutfitData
            _outfit_data = [None, None]  # (values to reuse, values just worked out)

            def _opt_outfit_data(appearance, *args, **kwargs):
                reuse = _outfit_data[0]
                if reuse is not None and reuse[0] is appearance:
                    stats['outfit_data_hits'] += 1
                    return reuse[1]
                data = _orig_outfit_data(appearance, *args, **kwargs)
                _outfit_data[1] = (appearance, data)
                return data

            def _opt_fashions(appearance, cgfQueue=None):
                if not isinstance(appearance, CompoundAppearance):
                    return _orig_fashions(appearance, cgfQueue)
                appearance._wot_opt_outfit = appearance._wot_opt_outfit_data = None
                _outfit_data[1] = None
                try:
                    result = _orig_fashions(appearance, cgfQueue)
                    made = _outfit_data[1]
                finally:
                    _outfit_data[1] = None
                if cgfQueue is not None and made is not None and made[0] is appearance:
                    sig = _outfit_signature(appearance)
                    if sig is not None:
                        appearance._wot_opt_outfit_data = (sig, made[1])
                return result

            def _opt_apply_outfit(self):
                stats['outfit_calls'] += 1
                sig = _outfit_signature(self)
                if sig is not None and sig == getattr(self, '_wot_opt_outfit', None) and self.isComponentsCreated:
                    stats['outfit_skips'] += 1
                    return
                kept = getattr(self, '_wot_opt_outfit_data', None)
                self._wot_opt_outfit = None
                if sig is not None and kept is not None and kept[0] == sig:
                    _outfit_data[0] = (self, kept[1])
                try:
                    result = _orig_apply_outfit(self)
                finally:
                    _outfit_data[0] = None
                if sig is not None and self.isComponentsCreated:
                    self._wot_opt_outfit = sig
                return result

            camouflages.getOutfitData = _opt_outfit_data
            camouflages.updateFashions = _opt_fashions

            def _opt_ca_attach_stickers(self, *args, **kwargs):
                parked = getattr(self, '_wot_opt_stickers_parked', None)
                try:
                    if parked is not None:
                        cm = getattr(self, 'compoundModel', None)
                        ds = getattr(self, 'damageState', None)
                        if cm is not None and parked == (id(cm), getattr(ds, 'isCurrentModelDamaged', False)):
                            self._wot_opt_stickers_parked = None
                            self._wot_opt_stickers_kept = True
                            stats['sticker_unparks'] += 1
                            self.showStickers(True)
                            return
                except Exception as e:
                    if len(stats['errors']) < 8:
                        stats['errors'].append('ca_attach:' + repr(e))
                self._wot_opt_stickers_kept = False
                return _orig_ca_attach(self, *args, **kwargs)

            CompoundAppearance._CompoundAppearance__applyVehicleOutfit = _opt_apply_outfit
            CompoundAppearance._attachStickers = _opt_ca_attach_stickers
        except Exception as e:
            stats['errors'].append('outfit_init:' + repr(e))

        try:
            from vehicle_appearance.common_tank_appearance import CommonTankAppearance
            _orig_detach = CommonTankAppearance._detachStickers
            _orig_attach = CommonTankAppearance._attachStickers
            _orig_destroy = CommonTankAppearance.destroy

            def _opt_detach_stickers(self, *args, **kwargs):
                try:
                    if not getattr(self, '_wot_opt_destroying', False):
                        vs = getattr(self, 'vehicleStickers', None)
                        cm = getattr(self, 'compoundModel', None)
                        ds = getattr(self, 'damageState', None)
                        if vs is not None and cm is not None:
                            self.showStickers(False)
                            self._wot_opt_stickers_parked = (id(cm), getattr(ds, 'isCurrentModelDamaged', False))
                            stats['sticker_parks'] += 1
                            return
                except Exception:
                    self._wot_opt_stickers_parked = None
                return _orig_detach(self, *args, **kwargs)

            def _opt_attach_stickers(self, *args, **kwargs):
                parked = getattr(self, '_wot_opt_stickers_parked', None)
                try:
                    if parked is not None:
                        cm = getattr(self, 'compoundModel', None)
                        ds = getattr(self, 'damageState', None)
                        if cm is not None and parked == (id(cm), getattr(ds, 'isCurrentModelDamaged', False)):
                            self._wot_opt_stickers_parked = None
                            self._wot_opt_stickers_kept = True
                            self.showStickers(True)
                            return
                except Exception:
                    pass
                self._wot_opt_stickers_parked = None
                self._wot_opt_stickers_kept = False
                if parked is not None:
                    _orig_detach(self)
                return _orig_attach(self, *args, **kwargs)

            def _opt_destroy(self, *args, **kwargs):
                self._wot_opt_destroying = True
                self._wot_opt_outfit = self._wot_opt_outfit_data = None
                self._wot_opt_stickers_parked = None
                self._wot_opt_stickers_kept = False
                return _orig_destroy(self, *args, **kwargs)

            CommonTankAppearance._detachStickers = _opt_detach_stickers
            CommonTankAppearance._attachStickers = _opt_attach_stickers
            CommonTankAppearance.destroy = _opt_destroy
        except Exception:
            pass

        try:
            import Vehicle as _VMod
            VCls = _VMod.Vehicle
            _orig_on_app_ready = VCls._Vehicle__onAppearanceReady
            _orig_set_dmg = VCls._Vehicle__setDamageStickers

            def _opt_on_app_ready(self, appearance, *args, **kwargs):
                res = _orig_on_app_ready(self, appearance, *args, **kwargs)
                try:
                    kept = getattr(appearance, '_wot_opt_damage_stickers', None)
                    if kept is not None and (getattr(appearance, '_wot_opt_stickers_parked', None) is not None or getattr(appearance, '_wot_opt_stickers_kept', False)):
                        self._Vehicle__prevDamageStickerCodes = kept
                        stats['dmg_kept'] += 1
                except Exception:
                    pass
                return res

            def _opt_set_dmg(self, *args, **kwargs):
                res = _orig_set_dmg(self, *args, **kwargs)
                try:
                    app = getattr(self, 'appearance', None)
                    if app is not None:
                        app._wot_opt_damage_stickers = getattr(self, '_Vehicle__prevDamageStickerCodes', frozenset())
                except Exception:
                    pass
                return res

            VCls._Vehicle__onAppearanceReady = _opt_on_app_ready
            VCls._Vehicle__setDamageStickers = _opt_set_dmg
        except Exception:
            pass

        # The arena parses every tank's description while loading. A tank that appears parses the same
        # string again (twice with a siege mode), so give it a private copy of the arena's result.
        try:
            _slot_type = type(type('_Slot', (object,), {'__slots__': ('a',)}).a)
            import BigWorld as _BW
            _arena_cls = __import__('ClientArena', fromlist=['ClientArena']).ClientArena
            _orig_arena_type = _arena_cls.getVehicleType
            _orig_get_descr = VCls.getDescr
            _strip_descr = _VMod._stripVehCompDescrIfRoaming

            def _descr_key(descr, progression, slot):
                return descr, tuple(progression or ()), slot or 0

            def _clone_mode(src):
                if hasattr(src, '__dict__'):
                    raise TypeError('unexpected descriptor layout')
                dst = object.__new__(type(src))
                for cls in type(src).__mro__:
                    for slot in vars(cls).values():
                        if type(slot) is not _slot_type:
                            continue
                        try:
                            value = slot.__get__(src)
                        except AttributeError:
                            continue
                        # Lists and dicts can be edited in place, so the copies must not share them.
                        if type(value) in (list, dict):
                            value = type(value)(value)
                        slot.__set__(dst, value)
                return dst

            def _clone_descr(src):
                if src.hasSiegeMode:
                    # A new pair starts in the default mode, as a newly parsed one does.
                    return type(src)(_clone_mode(src.defaultVehicleDescr), _clone_mode(src.siegeVehicleDescr))
                return _clone_mode(src)

            def _opt_arena_type(self, vehInfo, compDescr):
                descr = _orig_arena_type(self, vehInfo, compDescr)
                if descr is not None:
                    try:
                        key = _descr_key(compDescr, vehInfo['vehPostProgression'], vehInfo['customRoleSlotTypeId'])
                        self.__dict__.setdefault('_wot_opt_descrs', {})[key] = (descr, self.battleModifiers)
                    except Exception as e:
                        if len(stats['errors']) < 8:
                            stats['errors'].append('descr_keep:' + repr(e))
                return descr

            def _opt_get_descr(self, respawnCompactDescr):
                if respawnCompactDescr is None:
                    try:
                        kept = getattr(_BW.player().arena, '_wot_opt_descrs', {}).get(_descr_key(
                            _strip_descr(self.publicInfo.compDescr), self.vehPostProgression, self.customRoleSlotTypeId))
                        if kept is not None and kept[1] is self.battleModifiers:
                            descr = _clone_descr(kept[0])
                            stats['descr_hits'] += 1
                            return descr
                    except Exception as e:
                        if len(stats['errors']) < 8:
                            stats['errors'].append('descr_copy:' + repr(e))
                    stats['descr_misses'] += 1
                return _orig_get_descr(self, respawnCompactDescr)

            _arena_cls.getVehicleType = _opt_arena_type
            VCls.getDescr = _opt_get_descr
        except Exception as e:
            stats['errors'].append('descr_init:' + repr(e))

        try:
            from gui.impl.battle.battle_page.tab_view import TabView as _TabView
            _tab_meta = {}
            _tab_state = {'open': False, 'bus_ok': False}

            _orig_invalidateGameInfo = getattr(_TabView, '_invalidateGameInfo', None)
            _orig_addStats = getattr(_TabView, '_addStats', None)
            _orig_updateCommendationStates = getattr(_TabView, '_updateCommendationStates', None)
            _orig_updateBoosters = getattr(_TabView, '_updateBoosters', None)

            def _flush_tab(tv):
                meta = _tab_meta.get(id(tv))
                if not meta or meta['flushing'] or not meta['dirty_full']:
                    return
                meta['flushing'] = True
                meta['dirty_full'] = False
                try:
                    if _orig_invalidateGameInfo is not None:
                        _orig_invalidateGameInfo(tv)
                    if _orig_addStats is not None:
                        _orig_addStats(tv)
                    if _orig_updateCommendationStates is not None:
                        _orig_updateCommendationStates(tv)
                    if _orig_updateBoosters is not None:
                        _orig_updateBoosters(tv)
                    stats['tab_flushes'] += 1
                except Exception as e:
                    if len(stats['errors']) < 8:
                        stats['errors'].append('tab_flush:' + repr(e))
                finally:
                    meta['flushing'] = False

            def _on_full_stats(event):
                try:
                    ctx = getattr(event, 'ctx', None) or {}
                    is_down = bool(ctx.get('isDown', False))
                    _tab_state['open'] = is_down
                    if is_down:
                        for meta in list(_tab_meta.values()):
                            _flush_tab(meta['tv'])
                except Exception as e:
                    if len(stats['errors']) < 8:
                        stats['errors'].append('full_stats:' + repr(e))

            _orig_tab_on_loaded = _TabView._onLoaded
            _orig_tab_finalize = _TabView._finalize
            _orig_tab_handle_change = _TabView.handleTabChange

            def _opt_tab_on_loaded(self, *args, **kwargs):
                tid = id(self)
                _tab_meta[tid] = {'tv': self, 'ready': False, 'flushing': False, 'dirty_full': False}
                res = _orig_tab_on_loaded(self, *args, **kwargs)
                try:
                    meta = _tab_meta.get(tid)
                    if meta is not None:
                        meta['ready'] = True
                    if not _tab_state['bus_ok']:
                        from gui.shared import g_eventBus, EVENT_BUS_SCOPE
                        from gui.shared.events import GameEvent
                        for ev_name in ('FULL_STATS', 'FULL_STATS_QUEST_PROGRESS', 'FULL_STATS_PERSONAL_RESERVES'):
                            ev = getattr(GameEvent, ev_name, None)
                            if ev is not None:
                                g_eventBus.addListener(ev, _on_full_stats, scope=EVENT_BUS_SCOPE.BATTLE)
                        _tab_state['bus_ok'] = True
                    stats['tab_loaded'] += 1
                except Exception as e:
                    if len(stats['errors']) < 8:
                        stats['errors'].append('tab_load:' + repr(e))
                return res

            def _opt_tab_finalize(self, *args, **kwargs):
                _tab_meta.pop(id(self), None)
                _tab_state['open'] = False
                return _orig_tab_finalize(self, *args, **kwargs)

            def _opt_tab_handle_change(self, *args, **kwargs):
                _flush_tab(self)
                return _orig_tab_handle_change(self, *args, **kwargs)

            _TabView._onLoaded = _opt_tab_on_loaded
            _TabView._finalize = _opt_tab_finalize
            _TabView.handleTabChange = _opt_tab_handle_change

            def _wrap_tab_method(mname):
                orig = getattr(_TabView, mname, None)
                if orig is None:
                    return
                def _wrapped(self, *args, **kwargs):
                    if not _tab_state['open']:
                        meta = _tab_meta.get(id(self))
                        if meta is not None and meta['ready'] and not meta['flushing']:
                            meta['dirty_full'] = True
                            stats['tab_skips'] += 1
                            return
                    return orig(self, *args, **kwargs)
                setattr(_TabView, mname, _wrapped)

            for _m in ('_invalidateGameInfo', '_invalidateVehiclesInfo', '_onVehicleUpdated',
                       '_onVehicleAdded', '_addStats', '_updateStats', '_updateStatus',
                       '_onSpottedStatusChanged', '_updateInvites', '_resetChatActions',
                       '_updateChatActions', '_onVOIPChannelStateToggled', '_updateCommendationStates',
                       '_updateLiveTags', '_updateBoosters', '_onPlayerSpeaking',
                       '_updateDenunciations', '_onFogOfWarEnabled', 'fillViewModel'):
                _wrap_tab_method(_m)
        except Exception as e:
            if len(stats['errors']) < 8:
                stats['errors'].append('tab_init:' + repr(e))

        try:
            _vc = __import__('vehicle_systems.vehicle_composition', fromlist=['findParentVehicleAppearance'])
            _vc_state = {'depth': 0, 'cache': {}}
            _orig_find_app = _vc.findParentVehicleAppearance

            def _opt_find_app(go, *args, **kwargs):
                if _vc_state['depth'] > 0 and not args and not kwargs:
                    gid = getattr(go, 'id', id(go))
                    c = _vc_state['cache']
                    if gid in c:
                        stats['vc_cache_hits'] += 1
                        return c[gid]
                    res = _orig_find_app(go)
                    c[gid] = res
                    return res
                return _orig_find_app(go, *args, **kwargs)

            _vc.findParentVehicleAppearance = _opt_find_app

            def _wrap_cgf_update(mod_name, cls_name):
                try:
                    mod = __import__(mod_name, fromlist=[cls_name])
                    cls = getattr(mod, cls_name, None)
                    orig_upd = getattr(cls, 'update', None) if cls is not None else None
                    if orig_upd is None:
                        return
                    if cls_name == 'VehicleAssemblySystem' and hasattr(cls, 'MarkerActivated'):
                        # EU #1011: ordered assemblers are fixed at construction, and all
                        # predicates depend only on slotName. CGF reactions are tick-local.
                        command_queue = mod.CGF.CommandQueue
                        def _dispatch(self):
                            queue = command_queue(self.gom)
                            for go, slot in self.reaction(self.MarkerActivated):
                                cache = self.__dict__.get('_wot_slot_matches')
                                if cache is None:
                                    cache = self._wot_slot_matches = {}
                                name = slot.slotName
                                matches = cache.get(name)
                                if matches is None:
                                    matches = tuple(a for a in self._VehicleAssemblySystem__assemblers
                                                    if a.checkSlotMarker(slot))
                                    cache[name] = matches
                                    stats['slot_misses'] += 1
                                else:
                                    stats['slot_hits'] += 1
                                for assembler in matches:
                                    access = tuple(self.reaction(r) for r in assembler.AccessReactions)
                                    assembler.assemble(go, slot, queue, *access)
                        orig_upd = _dispatch

                    def _opt_upd(self, *args, **kwargs):
                        _vc_state['depth'] += 1
                        try:
                            return orig_upd(self, *args, **kwargs)
                        finally:
                            _vc_state['depth'] -= 1
                            if _vc_state['depth'] <= 0:
                                _vc_state['depth'] = 0
                                _vc_state['cache'].clear()
                    cls.update = _opt_upd
                except Exception:
                    pass

            _wrap_cgf_update('vehicle_systems.components.vehicle_assembly_manager', 'VehicleAssemblySystem')
            _wrap_cgf_update('vehicle_systems.components.decal_manager', 'DecalComponentSystem')
            _wrap_cgf_update('VehicleStickers', 'VehicleStickersSystem')
        except Exception as e:
            if len(stats['errors']) < 8:
                stats['errors'].append('vc_init:' + repr(e))

        try:
            from gui.Scaleform.managers.ColorSchemeManager import ColorSchemeManager as _CSM
            _cb_cache = {}
            _orig_get_cb = _CSM.getIsColorBlind

            def _opt_get_cb(self, *args, **kwargs):
                if not args and not kwargs:
                    sid = id(self)
                    if sid in _cb_cache:
                        stats['cb_cache_hits'] += 1
                        return _cb_cache[sid]
                    res = _orig_get_cb(self)
                    _cb_cache[sid] = res
                    return res
                return _orig_get_cb(self, *args, **kwargs)

            _CSM.getIsColorBlind = _opt_get_cb
            for _cm in ('update', 'onSettingsChanged', '_onSettingsChanged'):
                _orig_cm = getattr(_CSM, _cm, None)
                if _orig_cm is not None:
                    def _make_cb_inval(fn):
                        def _wrapped_cm(self, *args, **kwargs):
                            _cb_cache.pop(id(self), None)
                            return fn(self, *args, **kwargs)
                        return _wrapped_cm
                    setattr(_CSM, _cm, _make_cb_inval(_orig_cm))
        except Exception:
            pass

        try:
            import BigWorld as _BW
            from gui.Scaleform.daapi.view.battle.shared.stats_exchange.stats_ctrl import BattleStatisticsDataController as _BSDC
            # One independent callback per owner. A recursive local function
            # would keep the owner and delivered payloads until cyclic GC.
            class _Delivery(object):
                __slots__ = ('pending', 'owner', 'items', 'remaining')

                def __init__(self, pending, owner, item):
                    self.pending = pending
                    self.owner = owner
                    self.items = [item]
                    self.remaining = 3

                def cancel(self):
                    if self.owner is not None:
                        del self.pending[id(self.owner)]
                        self.owner = None
                        del self.items[:]

                def schedule(self):
                    try:
                        _BW.callback(0.001, self)
                    except BaseException:
                        self.cancel()
                        raise

                def __call__(self):
                    if self.owner is None:
                        return
                    try:
                        for i, (fn, a, kw) in enumerate(self.items):
                            if i or self.remaining:
                                limit = 1.5 if i else 2.5
                                if _work_ms() >= limit:
                                    del self.items[:i]
                                    if i and self.pending is _pending:
                                        stats['hud_splits'] += 1
                                    if self.remaining:
                                        self.remaining -= 1
                                    self.schedule()
                                    return
                            fn(self.owner, *a, **kw)
                            if self.owner is None:
                                return
                    except BaseException:
                        self.cancel()
                        raise
                    self.cancel()

            def _enqueue(pending, owner, batch, item):
                if batch is not None:
                    batch.items.append(item)
                    return
                batch = pending[id(owner)] = _Delivery(pending, owner, item)
                batch.schedule()

            # Stats/info carry deltas, so preserve every call in arrival order.
            _pending = {}
            _orig_bsdc_stop = _BSDC.stopControl

            def _opt_bsdc_stop(self, *args, **kwargs):
                batch = _pending.get(id(self))
                if batch is not None:
                    batch.cancel()
                return _orig_bsdc_stop(self, *args, **kwargs)

            _BSDC.stopControl = _opt_bsdc_stop

            def _wrap_bsdc_method(mname):
                snapshot = mname.startswith('as_')
                orig = getattr(_BSDC, mname)
                def _wrapped(self, *args, **kwargs):
                    batch = _pending.get(id(self))
                    if batch is None and _work_ms() < 2.5:
                        return orig(self, *args, **kwargs)
                    stats['sf_py_deferred'] += 1
                    if snapshot:
                        stats['hud_queued'] += 1
                    _enqueue(_pending, self, batch, (orig, args, kwargs))
                setattr(_BSDC, mname, _wrapped)

            _wrap_bsdc_method('updateVehiclesStats')
            _wrap_bsdc_method('updateVehiclesInfo')
            # Queue the built UI payloads only. The game still updates mission
            # state, chat command logic, ammo, damage and targeting immediately.
            for method in ('as_setQuestStatusS', 'as_setQuestsInfoS', 'as_updateQuestProgressS',
                           'as_updateQuestHeaderProgressS', 'as_updateTriggeredChatCommandsS',
                           'as_updatePriorityChatCommandS', 'as_updateVehicleStatusS'):
                _wrap_bsdc_method(method)

            def _install_view_fifo(mod_name, cls_name, method_name, dispose_name, stat_key):
                mod = __import__(mod_name, fromlist=[cls_name])
                cls = getattr(mod, cls_name, None)
                orig_fn = getattr(cls, method_name, None) if cls is not None else None
                orig_disp = getattr(cls, dispose_name, None) if cls is not None else None
                if orig_fn is None or orig_disp is None:
                    return
                qmap = {}
                def _opt_disp(self, *args, **kwargs):
                    batch = qmap.get(id(self))
                    if batch is not None:
                        batch.cancel()
                    return orig_disp(self, *args, **kwargs)
                def _opt_fn(self, *args, **kwargs):
                    batch = qmap.get(id(self))
                    if batch is None and _work_ms() < 2.5:
                        return orig_fn(self, *args, **kwargs)
                    stats[stat_key] += 1
                    _enqueue(qmap, self, batch, (orig_fn, args, kwargs))
                setattr(cls, dispose_name, _opt_disp)
                setattr(cls, method_name, _opt_fn)

            for _vn in (
                ('gui.Scaleform.daapi.view.battle.shared.ribbons_panel', 'BattleRibbonsPanel',
                 'as_addBattleEfficiencyEventS', '_dispose', 'ribbons_queued'),
                ('gui.Scaleform.daapi.view.battle.shared.messages.player_messages', 'PlayerMessages',
                 '_onShowPlayerMessageByCode', '_dispose', 'msgs_queued'),
                ('gui.Scaleform.daapi.view.battle.shared.postmortem_panel', 'PostmortemPanel',
                 'as_setPlayerInfoS', '_dispose', 'postmortem_queued'),
                ('gui.Scaleform.daapi.view.battle.shared.markers2d.vehicle_plugins', 'VehicleMarkerPlugin',
                 '_VehicleMarkerPlugin__showActionMarker', 'stop', 'action_markers_queued'),
            ):
                try:
                    _install_view_fifo(*_vn)
                except Exception as _ve:
                    if len(stats['errors']) < 8:
                        stats['errors'].append('view_fifo:' + repr(_ve))
        except Exception as e:
            if len(stats['errors']) < 8:
                stats['errors'].append('bsdc_init:' + repr(e))

        try:
            _ca_mod = __import__('vehicle_systems.CompoundAppearance', fromlist=['CompoundAppearance'])
            _CA_cls = getattr(_ca_mod, 'CompoundAppearance', None)
            if _CA_cls is not None and hasattr(_CA_cls, 'updateDirt'):
                _orig_ca_dirt = _CA_cls.updateDirt
                def _opt_ca_dirt(self, *args, **kwargs):
                    # Bounded per vehicle: an unbounded skip starves dirt, then every tank is due at once.
                    skips = getattr(self, '_gimDirtSkips', 0)
                    if _arena[0] is not None and skips < 3 and _work_ms() >= 3.2:
                        self._gimDirtSkips = skips + 1
                        stats['dirt_skips'] += 1
                        return
                    self._gimDirtSkips = 0
                    return _orig_ca_dirt(self, *args, **kwargs)
                _CA_cls.updateDirt = _opt_ca_dirt
        except Exception:
            pass

        # perk_ctrl imports deepcopy directly. Only specialize its local binding.
        _perk = sys.modules.get('gui.battle_control.controllers.perk_ctrl')
        _copy = sys.modules.get('copy')
        if (_copy is not None and _perk is not None and
                getattr(_perk, 'deepcopy', None) is _copy.deepcopy):
            _original_copy = _copy.deepcopy
            _atoms = (int, long, bool, float, str, unicode, type(None))
            stats['perk_fast'] = stats['perk_fallback'] = 0

            def _snapshot(data):
                # Shared rows, cycles and custom values need the original memo semantics.
                indexed = type(data) is dict
                if not indexed and type(data) is not list:
                    return None
                out = {} if indexed else []
                seen = set()
                for key, row in (data.iteritems() if indexed else enumerate(data)):
                    if type(key) not in _atoms or type(row) is not dict or id(row) in seen:
                        return None
                    for field, value in row.iteritems():
                        if type(field) not in _atoms or type(value) not in _atoms:
                            return None
                    seen.add(id(row))
                    if indexed:
                        out[key] = row.copy()
                    else:
                        out.append(row.copy())
                return out

            def _perk_copy(*args, **kwargs):
                if len(args) == 1 and not kwargs:
                    result = _snapshot(args[0])
                    if result is not None:
                        stats['perk_fast'] += 1
                        return result
                stats['perk_fallback'] += 1
                return _original_copy(*args, **kwargs)
            _perk.deepcopy = _perk_copy
)PYCODE";

struct PyMethodDef27 {
    const char* ml_name;
    void* ml_meth;
    int ml_flags;
    const char* ml_doc;
};
static constexpr int kMethNoArgs = 0x0004;

using PFN_PyObject_Call = void* (__cdecl*)(void*, void*, void*);
using PFN_PyImport_GetModuleDict = void* (__cdecl*)();
using PFN_PyDict_GetItemString = void* (__cdecl*)(void*, const char*);
using PFN_PyRun_SimpleStringFlags = int(__cdecl*)(const char*, void*);
using PFN_PyFloat_FromDouble = void* (__cdecl*)(double);
using PFN_PyCFunction_NewEx = void* (__cdecl*)(PyMethodDef27*, void*, void*);
using PFN_PyImport_AddModule = void* (__cdecl*)(const char*);
using PFN_PyObject_SetAttrString = int(__cdecl*)(void*, const char*, void*);

static PFN_PyObject_Call g_origPyObjectCall = nullptr;
static PFN_PyImport_GetModuleDict g_pyGetModuleDict = nullptr;
static PFN_PyDict_GetItemString g_pyDictGetItemString = nullptr;
static PFN_PyRun_SimpleStringFlags g_pyRunSimpleStringFlags = nullptr;
static PFN_PyFloat_FromDouble g_pyFloatFromDouble = nullptr;
static PFN_PyCFunction_NewEx g_pyCFunctionNewEx = nullptr;
static PFN_PyImport_AddModule g_pyImportAddModule = nullptr;
static PFN_PyObject_SetAttrString g_pyObjectSetAttrString = nullptr;
static volatile LONG g_injected = 0;

static void* __cdecl Py_WotWorkMs(void*, void*) {
    double ms = 0.0;
    uint64_t start = GetCurrentFrameWorkStartQpc();
    uint64_t freq = GetQpcFreq();
    if (start != 0 && freq != 0) {
        LARGE_INTEGER now;
        QueryPerformanceCounter(&now);
        if (static_cast<uint64_t>(now.QuadPart) > start) {
            ms = (static_cast<double>(static_cast<uint64_t>(now.QuadPart) - start) * 1000.0) /
                 static_cast<double>(freq);
        }
    }
    return g_pyFloatFromDouble(ms);
}

static void (__cdecl* g_pyDecRef)(void*) = nullptr;
static void* g_pyTrue = nullptr;
static void* __cdecl Py_BattleUi(void*, void* value) {
    SetBattleUiActive(value == g_pyTrue);
    return g_pyFloatFromDouble(0);
}

static PyMethodDef27 g_battleDef = {
    "_wot_battle_ui", reinterpret_cast<void*>(&Py_BattleUi), 0x0008 /* METH_O */, nullptr
};

static PyMethodDef27 g_workMsDef = {
    "_wot_work_ms",
    reinterpret_cast<void*>(&Py_WotWorkMs),
    kMethNoArgs,
    nullptr
};

static void* __cdecl Hook_PyObject_Call(void* callable, void* args, void* kw) {
    if (g_injected == 0 && g_pyGetModuleDict && g_pyDictGetItemString && g_pyRunSimpleStringFlags) {
        void* mods = g_pyGetModuleDict();
        if (mods &&
            g_pyDictGetItemString(mods, "vehicle_systems.CompoundAppearance") &&
            g_pyDictGetItemString(mods, "vehicle_appearance.common_tank_appearance")) {
            if (InterlockedCompareExchange(&g_injected, 1, 0) == 0) {
                HookModuleIAT(GetModuleHandleW(nullptr), "python27.dll", "PyObject_Call",
                              reinterpret_cast<void*>(g_origPyObjectCall), nullptr);
                const CpuOptConfig& cfg = GetCpuOptConfig();
                char exePath[MAX_PATH] = {};
                GetModuleFileNameA(nullptr, exePath, MAX_PATH);
                char* slash = strrchr(exePath, '\\');
                char logPath[MAX_PATH] = "wot_cpu_opt_py.log";
                if (slash) {
                    size_t dirLen = static_cast<size_t>(slash - exePath + 1);
                    if (dirLen + 20 < MAX_PATH) {
                        memcpy(logPath, exePath, dirLen);
                        strcpy_s(logPath + dirLen, MAX_PATH - dirLen, "wot_cpu_opt_py.log");
                    }
                }
                if (g_pyFloatFromDouble && g_pyCFunctionNewEx && g_pyImportAddModule && g_pyObjectSetAttrString) {
                    void* sysMod = g_pyImportAddModule("sys");
                    auto publish = [sysMod](PyMethodDef27* def) {
                        if (void* fn = g_pyCFunctionNewEx(def, nullptr, nullptr)) {
                            g_pyObjectSetAttrString(sysMod, def->ml_name, fn);
                            g_pyDecRef(fn);
                        }
                    };
                    if (sysMod && g_pyDecRef) {
                        publish(&g_workMsDef);
                        if (g_pyTrue && cfg.uiPaceOpt) publish(&g_battleDef);
                    }
                }
                char escapedLogPath[MAX_PATH * 2] = {};
                if (cfg.logLevel > 0) {
                    size_t dst = 0;
                    for (size_t i = 0; logPath[i] != '\0' && dst + 2 < sizeof(escapedLogPath); ++i) {
                        if (logPath[i] == '\\' || logPath[i] == '\'') {
                            escapedLogPath[dst++] = '\\';
                        }
                        escapedLogPath[dst++] = logPath[i];
                    }
                    escapedLogPath[dst] = '\0';
                }
                char buf[sizeof(kWotCpuOptPyCode) + sizeof(escapedLogPath) + 96];
                _snprintf_s(buf, sizeof(buf), _TRUNCATE,
                            "%s\n_wot_cpu_opt_install(%s, %s, '%s', %s, %s)\n",
                            kWotCpuOptPyCode,
                            cfg.pythonGcOpt ? "True" : "False",
                            cfg.pythonEnterOpt ? "True" : "False",
                            escapedLogPath,
                            cfg.markerIdleOpt ? "True" : "False",
                            cfg.markerHealthOpt ? "True" : "False");
                int rc = g_pyRunSimpleStringFlags(buf, nullptr);
                OptLog(1, "Injected Python 2.7 optimizer (gc=%d, enter=%d, markerIdle=%d, markerHealth=%d, rc=%d)",
                       cfg.pythonGcOpt ? 1 : 0, cfg.pythonEnterOpt ? 1 : 0,
                       cfg.markerIdleOpt ? 1 : 0, cfg.markerHealthOpt ? 1 : 0, rc);
            }
        }
    }
    return g_origPyObjectCall(callable, args, kw);
}

} // namespace

const char* GetPythonOptimizerScript() {
    return kWotCpuOptPyCode;
}

void InitPythonOptimizer() {
    const CpuOptConfig& cfg = GetCpuOptConfig();
    if ((!cfg.pythonGcOpt && !cfg.pythonEnterOpt && !cfg.markerIdleOpt && !cfg.markerHealthOpt) || !IsExpectedWotExe(nullptr)) return;

    HMODULE hPy = GetModuleHandleW(L"python27.dll");
    if (!hPy) {
        OptLog(1, "PythonOptimizer skipped: python27.dll not loaded");
        return;
    }

    g_pyDecRef = reinterpret_cast<decltype(g_pyDecRef)>(GetProcAddress(hPy, "Py_DecRef"));
    g_pyTrue = reinterpret_cast<void*>(GetProcAddress(hPy, "_Py_TrueStruct"));
    g_pyGetModuleDict = reinterpret_cast<PFN_PyImport_GetModuleDict>(GetProcAddress(hPy, "PyImport_GetModuleDict"));
    g_pyDictGetItemString = reinterpret_cast<PFN_PyDict_GetItemString>(GetProcAddress(hPy, "PyDict_GetItemString"));
    g_pyRunSimpleStringFlags = reinterpret_cast<PFN_PyRun_SimpleStringFlags>(GetProcAddress(hPy, "PyRun_SimpleStringFlags"));
    g_pyFloatFromDouble = reinterpret_cast<PFN_PyFloat_FromDouble>(GetProcAddress(hPy, "PyFloat_FromDouble"));
    g_pyCFunctionNewEx = reinterpret_cast<PFN_PyCFunction_NewEx>(GetProcAddress(hPy, "PyCFunction_NewEx"));
    g_pyImportAddModule = reinterpret_cast<PFN_PyImport_AddModule>(GetProcAddress(hPy, "PyImport_AddModule"));
    g_pyObjectSetAttrString = reinterpret_cast<PFN_PyObject_SetAttrString>(GetProcAddress(hPy, "PyObject_SetAttrString"));

    void* orig = nullptr;
    if (HookModuleIAT(GetModuleHandleW(nullptr), "python27.dll", "PyObject_Call",
                      reinterpret_cast<void*>(&Hook_PyObject_Call), &orig)) {
        g_origPyObjectCall = reinterpret_cast<PFN_PyObject_Call>(orig);
        OptLog(1, "Hooked WorldOfTanks.exe!PyObject_Call IAT (waiting for vehicle_systems modules)");
    }
}

void ShutdownPythonOptimizer() {
}
