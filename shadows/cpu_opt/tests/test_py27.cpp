#include "../src/py_opt.h"
#include "../src/frame_tracker.h"
#include <windows.h>
#include <stdio.h>

void SetBattleUiActive(bool) {}
DWORD GetRenderThreadId() { return 0; }
uint64_t GetCurrentFrameWorkStartQpc() { return 0; }
uint64_t GetQpcFreq() { return 10000000ULL; }

using PFN_Py_InitializeEx = void(__cdecl*)(int);
using PFN_Py_Finalize = void(__cdecl*)();
using PFN_PyRun_SimpleString = int(__cdecl*)(const char*);

static const char* const kTestHarnessPy = R"PYTEST(
import sys, gc

_ModType = type(sys)
def make_mod(name):
    m = _ModType(name)
    sys.modules[name] = m
    return m

for pkg in ('gui', 'gui.battle_control', 'gui.battle_control.controllers',
            'gui.battle_control.controllers.appearance_cache_ctrls',
            'gui.impl', 'gui.impl.battle', 'gui.impl.battle.battle_page',
            'gui.Scaleform', 'gui.Scaleform.daapi', 'gui.Scaleform.daapi.view',
            'gui.Scaleform.daapi.view.battle', 'gui.Scaleform.daapi.view.battle.shared',
            'gui.Scaleform.daapi.view.battle.shared.messages',
            'gui.Scaleform.daapi.view.battle.shared.markers2d',
            'gui.Scaleform.daapi.view.battle.shared.stats_exchange',
            'vehicle_systems', 'vehicle_systems.components', 'vehicle_appearance'):
    make_mod(pkg)

m_ctrl = make_mod('gui.battle_control.controllers.appearance_cache_ctrls.default_appearance_cache_ctrl')
m_camo = make_mod('vehicle_systems.camouflages')
sys.modules['vehicle_systems'].camouflages = m_camo
m_ca = make_mod('vehicle_systems.CompoundAppearance')
m_cta = make_mod('vehicle_appearance.common_tank_appearance')
m_veh = make_mod('Vehicle')
m_tab = make_mod('gui.impl.battle.battle_page.tab_view')
m_shared = make_mod('gui.shared')
m_events = make_mod('gui.shared.events')
m_vc = make_mod('vehicle_systems.vehicle_composition')
m_vam = make_mod('vehicle_systems.components.vehicle_assembly_manager')
m_stats = make_mod('gui.Scaleform.daapi.view.battle.shared.stats_exchange.stats_ctrl')
class _BSDC(object):
    def updateVehiclesStats(self, x, dp): _delivered.append(("stats", x))
    def updateVehiclesInfo(self, x, dp):
        _delivered.append(("info", x))
        if dp is not None:
            dp()
    def stopControl(self): pass
def _hud(self, data, *args):
    _delivered.append(('hud', data))
    _cost[0] += 1.5
for name in ('as_setQuestStatusS', 'as_setQuestsInfoS', 'as_updateQuestProgressS',
             'as_updateQuestHeaderProgressS', 'as_updateTriggeredChatCommandsS',
             'as_updatePriorityChatCommandS', 'as_updateVehicleStatusS'):
    setattr(_BSDC, name, _hud)
panel = make_mod('gui.Scaleform.daapi.view.battle.shared.postmortem_panel')
_warm = []
panel.makeHtmlString = lambda path, key, ctx: _warm.append((path, key, ctx))
m_stats.BattleStatisticsDataController = _BSDC
m_bw = make_mod('BigWorld')
_callbacks, _delivered = [], []
m_bw.callback = lambda d, fn: _callbacks.append(fn)
_cost = [0.0]
_battle_events = []
sys._wot_battle_ui = _battle_events.append
sys._wot_work_ms = lambda: _cost[0]

class DefaultAppearanceCacheController(object):
    def arenaLoadCompleted(self):
        return 'loaded'
    def stopControl(self):
        return 'stopped'

class Outfit(object):
    def __init__(self, tag):
        self._tag = tag
        self.style = None
        self.modelsSet = 'default'
    def pack(self):
        return self._tag

class DamageState(object):
    def __init__(self, ms=0, dmg=False):
        self.modelState = ms
        self.isCurrentModelDamaged = dmg

class CommonTankAppearance(object):
    def __init__(self):
        self.vehicleStickers = object()
        self.compoundModel = object()
        self.damageState = DamageState(0, False)
        self.sticker_detaches = 0
        self.sticker_attaches = 0
        self.visible = True
    def showStickers(self, show):
        self.visible = show
    def _detachStickers(self):
        self.sticker_detaches += 1
    def _attachStickers(self, collisions):
        self.sticker_attaches += 1
        s = 0
        for i in xrange(150):
            s += i
    def destroy(self):
        self._detachStickers()

class TypeDesc(object):
    def __init__(self, name='tankA'):
        self.name = name

    def makeCompactDescr(self):
        return self.name

_outfit_data_calls = []
def getOutfitData(appearance, outfit, vDesc, isDamaged):
    _outfit_data_calls.append(appearance)
    return [outfit.pack()]
m_camo.getOutfitData = getOutfitData
def updateFashions(appearance, cgfQueue=None):
    appearance.outfit_rebuilds += 1
    appearance.component = m_camo.getOutfitData(appearance, appearance.outfit, appearance.typeDescriptor, False)
    if appearance.fail:
        raise ValueError('stock failure')
    # Retain the original harness's synthetic outfit workload.
    s = 0
    for i in xrange(200):
        s += i
    return cgfQueue
m_camo.updateFashions = updateFashions

class CompoundAppearance(CommonTankAppearance):
    def __init__(self):
        super(CompoundAppearance, self).__init__()
        self.outfit = Outfit('camoA')
        self.typeDescriptor = TypeDesc('tankA')
        self.gameObject = object()
        self.fashions = [object(), object()]
        self.isDestroyed = False
        self.isComponentsCreated = True
        self.fail = False
        self.outfit_rebuilds = 0
        self.update_stickers_calls = 0
    def updateDirt(self):
        self.dirt_updates = getattr(self, 'dirt_updates', 0) + 1
        return 'dirt'
    def _CompoundAppearance__applyVehicleOutfit(self):
        return m_camo.updateFashions(self)
    def _attachStickers(self, collisions):
        super(CompoundAppearance, self)._attachStickers(collisions)
        self.update_stickers_calls += 1

class ModeDescr(object):
    __slots__ = ('text', 'optionalDevices', 'miscAttrs', 'hasSiegeMode', '__secret', 'unset')
    def __init__(self, text, siege):
        self.text, self.hasSiegeMode, self.__secret = text, siege, 'kept'
        self.optionalDevices, self.miscAttrs = [None], {'a': 1}
    def secret(self):
        return self.__secret
class PairDescr(object):
    hasSiegeMode = True
    def __init__(self, default, siege):
        self.defaultVehicleDescr, self.siegeVehicleDescr, self.mode = default, siege, 'default'
_parsed = []
def _parse(text, siege):
    _parsed.append(text)
    return PairDescr(ModeDescr(text, True), ModeDescr(text, True)) if siege else ModeDescr(text, False)
class ClientArena(object):
    def __init__(self):
        self.battleModifiers = object()
    def getVehicleType(self, vehInfo, compDescr):
        return _parse(compDescr, compDescr.startswith('siege')) if compDescr else None
make_mod('ClientArena').ClientArena = ClientArena
_arena_now = ClientArena()
m_bw.player = lambda: type('Player', (object,), {'arena': _arena_now})()
m_veh._stripVehCompDescrIfRoaming = lambda text: text

class Vehicle(object):
    battleModifiers = property(lambda self: _arena_now.battleModifiers)
    vehPostProgression, customRoleSlotTypeId = (), 0
    def getDescr(self, respawnCompactDescr):
        return _parse(respawnCompactDescr or self.publicInfo.compDescr, False)
    def __init__(self):
        self._Vehicle__prevDamageStickerCodes = frozenset()
        self.appearance = None
        self.dmg_rebuilds = 0
    def _Vehicle__onAppearanceReady(self, appearance):
        self.appearance = appearance
        self._Vehicle__prevDamageStickerCodes = frozenset()
    def _Vehicle__setDamageStickers(self, isActive=True):
        if self._Vehicle__prevDamageStickerCodes != frozenset(['hit1']):
            self.dmg_rebuilds += 1
            self._Vehicle__prevDamageStickerCodes = frozenset(['hit1'])

class _EventBus(object):
    def __init__(self):
        self.listeners = []
    def addListener(self, ev, cb, scope=0):
        self.listeners.append((ev, cb, scope))
    def fire(self, ev, isDown):
        e = type('Ev', (object,), {'ctx': {'isDown': isDown}})()
        for name, cb, _ in self.listeners:
            if name == ev:
                cb(e)

class GameEvent(object):
    FULL_STATS = 'FULL_STATS'

class EVENT_BUS_SCOPE(object):
    BATTLE = 1

class TabView(object):
    __slots__ = ('_notificatorManager', '_visitor', '_battleCtx', '__playerIndexes', '_squadFinder',
                 'stats_updates', 'spotted_calls', 'tab_changes', 'veh_updates', 'full_invals', 'add_stats')
    def __init__(self):
        self.stats_updates = 0
        self.spotted_calls = 0
        self.tab_changes = 0
        self.veh_updates = 0
        self.full_invals = 0
        self.add_stats = 0
    def _onLoaded(self):
        pass
    def _finalize(self):
        pass
    def handleTabChange(self, *args, **kwargs):
        self.tab_changes += 1
    def _invalidateGameInfo(self):
        self.full_invals += 1
    def _addStats(self):
        self.add_stats += 1
    def fillViewModel(self):
        pass
    def _onVehicleUpdated(self, vehId):
        self.veh_updates += 1
    def _updateStats(self):
        self.stats_updates += 1
    def _onSpottedStatusChanged(self, vehId):
        self.spotted_calls += 1

class _FakeGO(object):
    def __init__(self, gid):
        self.id = gid

_vc_lookups = [0]
def _find_parent_app(go):
    _vc_lookups[0] += 1
    return 'app_%d' % go.id

m_vam.CGF = make_mod('CGF')
m_vam.CGF.CommandQueue = lambda gom: object()
class _Assembler(object):
    AccessReactions = ('a', 'b')
    def __init__(self, label):
        self.label = label
        self.checks = 0
    def checkSlotMarker(self, slot):
        self.checks += 1
        return slot.slotName == 'hull'
    def assemble(self, go, slot, queue, a, b):
        assert m_vc.findParentVehicleAppearance(go) == 'app_777'
        slot.calls.append((self.label, queue, a, b))

class VehicleAssemblySystem(object):
    MarkerActivated = 'marker'
    def __init__(self):
        self.gom = object()
        self.__assemblers = [_Assembler(1), _Assembler(2)]
        self.tick = 0
    def reaction(self, key):
        if key == self.MarkerActivated:
            self.tick += 1
            return [(go1, go1)]
        return key, self.tick
    def update(self):
        raise AssertionError('Expected slot dispatch')

m_sys = make_mod('vehicle_appearance.systems')
class _System(object):
    def update(self):
        return 'updated'
class CompoundAppearanceDirtUpdateSystem(_System): pass
class CommonTankAppearanceUpdateSystem(_System): pass
m_sys.CompoundAppearanceDirtUpdateSystem = CompoundAppearanceDirtUpdateSystem
m_sys.CommonTankAppearanceUpdateSystem = CommonTankAppearanceUpdateSystem
m_ctrl.DefaultAppearanceCacheController = DefaultAppearanceCacheController
m_ca.CompoundAppearance = CompoundAppearance
m_ca.Outfit = Outfit
m_cta.CommonTankAppearance = CommonTankAppearance
m_veh.Vehicle = Vehicle
m_tab.TabView = TabView
m_shared.g_eventBus = _EventBus()
m_shared.EVENT_BUS_SCOPE = EVENT_BUS_SCOPE
m_events.GameEvent = GameEvent
m_vc.findParentVehicleAppearance = _find_parent_app
m_vam.VehicleAssemblySystem = VehicleAssemblySystem

m_rib = make_mod('gui.Scaleform.daapi.view.battle.shared.ribbons_panel')
m_msg = make_mod('gui.Scaleform.daapi.view.battle.shared.messages.player_messages')
m_vmk = make_mod('gui.Scaleform.daapi.view.battle.shared.markers2d.vehicle_plugins')
_rib_delivered = []
_msg_delivered = []
_pm_delivered = []
_amk_delivered = []
_status_calls = []
from _collections import defaultdict as _dd
class BattleRibbonsPanel(object):
    def as_addBattleEfficiencyEventS(self, *a):
        _rib_delivered.append(a)
    def _dispose(self):
        pass
class PlayerMessages(object):
    def _onShowPlayerMessageByCode(self, *a):
        _msg_delivered.append(a)
    def _dispose(self):
        pass
class PostmortemPanel(object):
    def as_setPlayerInfoS(self, *a):
        _pm_delivered.append(a)
    def _dispose(self):
        pass
_health_calls = []
class VehicleMarkerPlugin(object):
    def _VehicleMarkerPlugin__showActionMarker(self, *a):
        _amk_delivered.append(a)
    def stop(self):
        pass
    def __init__(self):
        self._markersStates = _dd(list)
    def _updateStatusMarkerState(self, vehicleID, isShown, handle, statusID, duration, animated, isSourceVehicle, blinkAnim=True):
        states = self._markersStates[vehicleID]
        if isShown and statusID not in states:
            states.append(statusID)
        elif not isShown and statusID in states:
            states.remove(statusID)
        _status_calls.append((vehicleID, isShown, handle, statusID, duration, animated, isSourceVehicle, blinkAnim))
        return 'status'
    def _setHealthMarker(self, vehicleID, handle, newHealth):
        _health_calls.append(('set', vehicleID, handle, newHealth))
    def _updateVehicleHealth(self, vehicleID, handle, newHealth, aInfo, attackReasonID):
        if newHealth == 13:
            self._setHealthMarker(vehicleID, handle, newHealth)
        _health_calls.append(('update', vehicleID, handle, newHealth, aInfo, attackReasonID))
        return 'health'
m_rib.BattleRibbonsPanel = BattleRibbonsPanel
m_msg.PlayerMessages = PlayerMessages
panel.PostmortemPanel = PostmortemPanel
m_vmk.VehicleMarkerPlugin = VehicleMarkerPlugin

)PYTEST";

static const char* const kTestVerifyPy = R"PYVERIFY(
_copy_mod = make_mod('copy')
_fallback = object()
_copy_mod.deepcopy = lambda *a, **kw: _fallback
_perk_mod = make_mod('gui.battle_control.controllers.perk_ctrl')
_perk_mod.deepcopy = _copy_mod.deepcopy
_wot_cpu_opt_install(True, True, r'test_py_opt.log', True, True)
_row = {'state': 1, 'name': u'abc', 'ok': True, 'end': None}
for data in ([_row], {0: _row}):
    cp = _perk_mod.deepcopy(data)
    assert cp == data and cp is not data and cp[0] is not _row
    cp[0]['state'] = 7
    assert _row['state'] == 1
assert _perk_mod.deepcopy([_row, _row]) is _fallback
assert _perk_mod.deepcopy([{'k': []}]) is _fallback
assert _perk_mod.deepcopy([_row], {}) is _fallback
assert _perk_mod.deepcopy([type('D',(dict,),{})()]) is _fallback
_cycle = {}
_cycle['ref'] = _cycle
assert _perk_mod.deepcopy([_cycle]) is _fallback
assert _perk_mod.deepcopy({0: _row, 1: _row}) is _fallback
assert _copy_mod.deepcopy([_row]) is _fallback
assert sys._wot_cpu_opt_stats['perk_fast'] == 2
assert sys._wot_cpu_opt_stats['perk_fallback'] == 6

ctrl = m_ctrl.DefaultAppearanceCacheController()
gc.set_threshold(811, 11, 12)
assert ctrl.stopControl() == 'stopped' and not _battle_events
assert ctrl.arenaLoadCompleted() == 'loaded'
ctrl.arenaLoadCompleted()
m_ctrl.DefaultAppearanceCacheController().stopControl()
assert _battle_events == [True]
assert _warm == [('html_templates:battle/postmortemMessages', 'other', {'name': '', 'health': 100})]
assert gc.get_threshold() == (50000, 20, 20), 'GC threshold not raised'
ctrl.stopControl()
ctrl.stopControl()
assert _battle_events == [True, False]
assert sys._wot_cpu_opt_stats['gc_exit'] == 1
assert gc.get_threshold() == (811, 11, 12)
ctrl.arenaLoadCompleted()
ctrl.stopControl()
assert _battle_events == [True, False, True, False]

# A queued preload cannot suppress the first setVehicle pass.
loaded = CompoundAppearance()
m_camo.updateFashions(loaded, object())
loaded._CompoundAppearance__applyVehicleOutfit()
loaded._CompoundAppearance__applyVehicleOutfit()
assert loaded.outfit_rebuilds == 2

# It does reuse the values the preload worked out, once, and only while nothing changed.
assert _outfit_data_calls == [loaded] and loaded.component == ['camoA']
for attr, value in (('outfit', Outfit('camoB')), ('compoundModel', object()), ('damageState', DamageState(1))):
    del _outfit_data_calls[:]
    app = CompoundAppearance()
    m_camo.updateFashions(app, object())
    setattr(app, attr, value)
    app._CompoundAppearance__applyVehicleOutfit()
    assert len(_outfit_data_calls) == 2 and app.component == [app.outfit.pack()], attr
app = CompoundAppearance()
m_camo.updateFashions(app, object())
app.fail = True
try:
    app._CompoundAppearance__applyVehicleOutfit()
    raise AssertionError('stock exception swallowed')
except ValueError:
    pass
app.fail = False
del _outfit_data_calls[:]
app._CompoundAppearance__applyVehicleOutfit()
assert _outfit_data_calls == [app]

# A tank that appears gets its own copy of the description the arena already parsed.
def _enter(text, progression=(), slot=0, respawn=None):
    veh = m_veh.Vehicle()
    veh.publicInfo = type('Info', (object,), {'compDescr': text})()
    veh.vehPostProgression, veh.customRoleSlotTypeId = progression, slot
    del _parsed[:]
    return veh.getDescr(respawn)
_info = {'vehPostProgression': [3, 4], 'customRoleSlotTypeId': 2}
_kept = _arena_now.getVehicleType(_info, 'plain')
_pair = _arena_now.getVehicleType(_info, 'siege')
assert _arena_now.getVehicleType(_info, '') is None
_got = _enter('plain', [3, 4], 2)
assert not _parsed and _got is not _kept and type(_got) is ModeDescr
assert (_got.text, _got.secret(), hasattr(_got, 'unset')) == ('plain', 'kept', False)
_got.optionalDevices[0] = 'x'
_got.miscAttrs['a'] = 2
assert _kept.optionalDevices == [None] and _kept.miscAttrs == {'a': 1}
_pair.mode = 'siege'
_got = _enter('siege', [3, 4], 2)
assert not _parsed and _got.mode == 'default' and _got.siegeVehicleDescr is not _pair.siegeVehicleDescr
for args in (('other', [3, 4], 2), ('plain', [3], 2), ('plain', [3, 4], 0), ('plain', [3, 4], 2, 'respawn')):
    _enter(*args)
    assert len(_parsed) == 1, args
_arena_now.battleModifiers = object()
_enter('plain', [3, 4], 2)
assert _parsed == ['plain']
_arena_now = ClientArena()
_enter('plain', [3, 4], 2)
assert _parsed == ['plain']
assert sys._wot_cpu_opt_stats['descr_hits'] == 2 and sys._wot_cpu_opt_stats['descr_misses'] == 5
assert sys._wot_cpu_opt_stats['errors'] == [], sys._wot_cpu_opt_stats['errors']

def preload():
    app = CompoundAppearance()
    app._CompoundAppearance__applyVehicleOutfit()
    return app

for attr, value in (('isComponentsCreated', False), ('isDestroyed', True),
                    ('gameObject', object()), ('compoundModel', object()),
                    ('fashions', [None]), ('fashions', [object(), object()]),
                    ('typeDescriptor', TypeDesc('tankB')),
                    ('damageState', DamageState(1)), ('outfit', Outfit('camoB'))):
    app = preload()
    setattr(app, attr, value)
    app._CompoundAppearance__applyVehicleOutfit()
    assert app.outfit_rebuilds == 2, attr
app = preload()
assert not hasattr(app, 'currentModelsSet')
app.outfit.modelsSet = 'alt'
app._CompoundAppearance__applyVehicleOutfit()
assert app.outfit_rebuilds == 2
app = preload()
m_camo.updateFashions(app, object())
app._CompoundAppearance__applyVehicleOutfit()
assert app.outfit_rebuilds == 3
app = preload()
app.outfit.style = type('Style', (object,), {'isProgression': True})()
app._CompoundAppearance__applyVehicleOutfit()
app._CompoundAppearance__applyVehicleOutfit()
assert app.outfit_rebuilds == 3
app = preload()
app.outfit._tag = 'changed'
app.fail = True
try:
    app._CompoundAppearance__applyVehicleOutfit()
    raise AssertionError('stock exception swallowed')
except ValueError:
    pass
assert app.outfit_rebuilds == 2 and app._wot_opt_outfit is None
app.fail = False
app.outfit._tag = 'camoA'
app._CompoundAppearance__applyVehicleOutfit()
assert app.outfit_rebuilds == 3
app.destroy()
assert app._wot_opt_outfit is None

ca = m_ca.CompoundAppearance()
v = m_veh.Vehicle()
v._Vehicle__onAppearanceReady(ca)
ca._CompoundAppearance__applyVehicleOutfit()
v._Vehicle__setDamageStickers(True)
ca._detachStickers()
assert ca.visible is False and ca.sticker_detaches == 0

# Re-enter AoI with a new typeDescriptor instance of same name: must still skip!
ca.typeDescriptor = TypeDesc('tankA')
v._Vehicle__onAppearanceReady(ca)
ca._CompoundAppearance__applyVehicleOutfit()
ca._attachStickers(None)
v._Vehicle__setDamageStickers(True)
assert ca.outfit_rebuilds == 1, 'Expected 1 outfit rebuild, got %d' % ca.outfit_rebuilds
assert ca.sticker_attaches == 0, 'Expected 0 full sticker attaches, got %d' % ca.sticker_attaches
assert ca.update_stickers_calls == 0, 'Expected 0 __updateStickers calls, got %d' % ca.update_stickers_calls
assert v.dmg_rebuilds == 1, 'Expected 1 dmg sticker rebuild, got %d' % v.dmg_rebuilds

# Damage state change must trigger full detach + reattach!
ca._detachStickers()
ca.damageState.isCurrentModelDamaged = True
ca._attachStickers(None)
assert ca.sticker_detaches == 1 and ca.sticker_attaches == 1 and ca.update_stickers_calls == 1
ca.destroy()
assert ca.sticker_detaches == 2

ca_a = m_ca.CompoundAppearance()
v_a = m_veh.Vehicle()
for _ in xrange(3):
    v_a._Vehicle__onAppearanceReady(ca_a)
    ca_a._CompoundAppearance__applyVehicleOutfit()
    v_a._Vehicle__setDamageStickers(True)
    ca_a._detachStickers()
    ca_a._attachStickers(None)
assert ca_a.outfit_rebuilds == 1 and ca_a.sticker_attaches == 0
assert ca_a.update_stickers_calls == 0 and v_a.dmg_rebuilds == 1

# TabView deferral (__slots__ safe) + FULL_STATS(isDown=True) flush verification
tv = m_tab.TabView()
tv._onLoaded()
tv._onVehicleUpdated(42)
tv._updateStats()
tv._onSpottedStatusChanged(101)
assert tv.veh_updates == 0 and tv.stats_updates == 0 and tv.spotted_calls == 0, 'Hidden TabView should defer updates'
assert sys._wot_cpu_opt_stats['tab_skips'] == 3
assert sys._wot_cpu_opt_stats['errors'] == [], 'Unexpected errors: %r' % sys._wot_cpu_opt_stats['errors']
m_shared.g_eventBus.fire('FULL_STATS', True)
assert tv.full_invals == 1 and tv.add_stats == 1, 'FULL_STATS(True) must flush _invalidateGameInfo + _addStats once'
assert sys._wot_cpu_opt_stats['tab_flushes'] == 1
m_shared.g_eventBus.fire('FULL_STATS', False)
tv._finalize()

# findParentVehicleAppearance tick-scoped cache verification
vas = m_vam.VehicleAssemblySystem()
go1 = _FakeGO(777)
go1.slotName = 'hull'
go1.calls = []
vas.update()
assert _vc_lookups[0] == 1 and sys._wot_cpu_opt_stats['vc_cache_hits'] == 1
vas.update()
assert _vc_lookups[0] == 2 and sys._wot_cpu_opt_stats['vc_cache_hits'] == 2
assert [r[0] for r in go1.calls] == [1, 2, 1, 2]
assert go1.calls[0][1] is go1.calls[1][1] and go1.calls[0][1] is not go1.calls[2][1]
assert go1.calls[2][2:] == (('a', 2), ('b', 2))
go1.slotName = 'empty'
vas.update()
vas.update()
assert len(go1.calls) == 4
assert [a.checks for a in vas._VehicleAssemblySystem__assemblers] == [2, 2]
assert sys._wot_cpu_opt_stats['slot_hits'] == sys._wot_cpu_opt_stats['slot_misses'] == 2
go1.slotName = 'hull'
VehicleAssemblySystem().update()
assert sys._wot_cpu_opt_stats['slot_misses'] == 3

ctrl = _BSDC()
ctrl.updateVehiclesStats(1, None)
_cost[0] = 4.0
ctrl.updateVehiclesStats(2, None)
ctrl.updateVehiclesInfo(3, None)
ctrl.updateVehiclesStats(4, None)
assert len(_callbacks) == 1
_callbacks.pop()()
assert _delivered == [('stats', 1)] and len(_callbacks) == 1
_cost[0] = 2.1
_callbacks.pop()()
assert _delivered == [('stats', 1), ('stats', 2)] and len(_callbacks) == 1
_callbacks.pop()()
assert _delivered == [('stats', 1), ('stats', 2), ('info', 3)] and len(_callbacks) == 1
_cost[0] = 4.0
_callbacks.pop()()
assert _delivered == [('stats', 1), ('stats', 2), ('info', 3), ('stats', 4)]
ctrl.updateVehiclesStats(5, None)
ctrl.stopControl()
_callbacks.pop()()
assert len(_delivered) == 4 and not _callbacks

# Ordered UI slices, including new arrivals between callbacks and teardown.
_cost[0] = 4.0
ctrl.as_updateTriggeredChatCommandsS(6)
ctrl.as_setQuestsInfoS(7, True)
_cost[0] = 2.1
_callbacks.pop()()
assert _delivered[-1] == ('hud', 6) and len(_callbacks) == 1
ctrl.as_updatePriorityChatCommandS(8)
_cost[0] = 0.0
_callbacks.pop()()
assert _delivered[4:] == [('hud',6), ('hud',7)] and len(_callbacks) == 1
_cost[0] = 0.0
_callbacks.pop()()
assert _delivered[4:] == [('hud',6), ('hud',7), ('hud',8)] and not _callbacks
assert sys._wot_cpu_opt_stats['hud_splits'] == 4

# V13: as_updateVehicleStatusS queuing + strict 1-item-per-frame spread even at rem == 0
_cost[0] = 4.0
ctrl.as_updateVehicleStatusS(10)
ctrl.as_updateVehicleStatusS(11)
for _ in xrange(3):
    _callbacks.pop()()  # exhaust rem=3 -> 2 -> 1 -> 0
assert _delivered[4:] == [('hud',6), ('hud',7), ('hud',8)] and len(_callbacks) == 1
_cost[0] = 0.0
_callbacks.pop()()  # rem == 0: item 10 runs (+1.5 -> _cost[0]=1.5), item 11 must still split
assert _delivered[4:] == [('hud',6), ('hud',7), ('hud',8), ('hud',10)] and len(_callbacks) == 1
_cost[0] = 0.0
_callbacks.pop()()
assert _delivered[4:] == [('hud',6), ('hud',7), ('hud',8), ('hud',10), ('hud',11)] and not _callbacks
_cost[0] = 4.0
ctrl.as_updateVehicleStatusS(12)
ctrl.stopControl()
_callbacks.pop()()
assert _delivered[-1] == ('hud',11) and not _callbacks

_cost[0] = 4.0
ctrl.as_setQuestStatusS(9)
ctrl.stopControl()
_callbacks.pop()()
assert _delivered[-1] == ('hud',11) and not _callbacks

# V11 BattleRibbonsPanel & PlayerMessages FIFO + _dispose cancellation
_cost[0] = 1.0
rib = BattleRibbonsPanel()
rib.as_addBattleEfficiencyEventS('r0')
_cost[0] = 4.0
rib.as_addBattleEfficiencyEventS('r1')
rib.as_addBattleEfficiencyEventS('r2')
assert _rib_delivered == [('r0',)] and len(_callbacks) == 1
_cost[0] = 2.1
_callbacks.pop()()
assert _rib_delivered == [('r0',), ('r1',)] and len(_callbacks) == 1
_callbacks.pop()()
assert _rib_delivered == [('r0',), ('r1',), ('r2',)] and not _callbacks
_cost[0] = 4.0
rib.as_addBattleEfficiencyEventS('r3')
rib._dispose()
_callbacks.pop()()
assert _rib_delivered == [('r0',), ('r1',), ('r2',)] and not _callbacks

_cost[0] = 1.0
pm = PlayerMessages()
pm._onShowPlayerMessageByCode('m0')
_cost[0] = 4.0
pm._onShowPlayerMessageByCode('m1')
pm._onShowPlayerMessageByCode('m2')
assert _msg_delivered == [('m0',)] and len(_callbacks) == 1
_cost[0] = 1.0
_callbacks.pop()()
assert _msg_delivered == [('m0',), ('m1',), ('m2',)] and not _callbacks
_cost[0] = 4.0
pm._onShowPlayerMessageByCode('m3')
pm._dispose()
_callbacks.pop()()
assert _msg_delivered == [('m0',), ('m1',), ('m2',)] and not _callbacks
assert sys._wot_cpu_opt_stats['ribbons_queued'] == 3 and sys._wot_cpu_opt_stats['msgs_queued'] == 3

# V12 PostmortemPanel & VehicleMarkerPlugin FIFO + _dispose/stop cancellation
_cost[0] = 1.0
pp = PostmortemPanel()
pp.as_setPlayerInfoS('p0')
_cost[0] = 4.0
pp.as_setPlayerInfoS('p1')
pp.as_setPlayerInfoS('p2')
assert _pm_delivered == [('p0',)] and len(_callbacks) == 1
_cost[0] = 1.0
_callbacks.pop()()
assert _pm_delivered == [('p0',), ('p1',), ('p2',)] and not _callbacks
_cost[0] = 4.0
pp.as_setPlayerInfoS('p3')
pp._dispose()
_callbacks.pop()()
assert _pm_delivered == [('p0',), ('p1',), ('p2',)] and not _callbacks

_cost[0] = 1.0
vmp = VehicleMarkerPlugin()
vmp._VehicleMarkerPlugin__showActionMarker('a0')
_cost[0] = 4.0
vmp._VehicleMarkerPlugin__showActionMarker('a1')
vmp._VehicleMarkerPlugin__showActionMarker('a2')
assert _amk_delivered == [('a0',)] and len(_callbacks) == 1
_cost[0] = 1.0
_callbacks.pop()()
assert _amk_delivered == [('a0',), ('a1',), ('a2',)] and not _callbacks
_cost[0] = 4.0
vmp._VehicleMarkerPlugin__showActionMarker('a3')
vmp.stop()
_callbacks.pop()()
assert _amk_delivered == [('a0',), ('a1',), ('a2',)] and not _callbacks
assert sys._wot_cpu_opt_stats['postmortem_queued'] == 3 and sys._wot_cpu_opt_stats['action_markers_queued'] == 3

assert sys._wot_cpu_opt_stats['errors'] == []
# A callback may enqueue again, cancel its own queue or raise.
ctrl = _BSDC()
_cost[0] = 4.0
ctrl.updateVehiclesInfo(101, lambda: ctrl.updateVehiclesStats(103, None))
ctrl.updateVehiclesStats(102, None)
_cost[0] = 0.0
_callbacks.pop()()
assert _delivered[-3:] == [('info',101), ('stats',102), ('stats',103)] and not _callbacks
_cost[0] = 4.0
ctrl.updateVehiclesInfo(104, ctrl.stopControl)
ctrl.updateVehiclesStats(105, None)
_cost[0] = 0.0
_callbacks.pop()()
assert _delivered[-1] == ('info',104) and not _callbacks

def _raise(*args):
    raise ValueError('test')
_cost[0] = 4.0
ctrl.updateVehiclesInfo(106, _raise)
_cost[0] = 0.0
try:
    _callbacks.pop()()
    assert False
except ValueError:
    pass
_saved_callback = m_bw.callback
m_bw.callback = _raise
_cost[0] = 4.0
try:
    ctrl.updateVehiclesStats(107, None)
    assert False
except ValueError:
    pass
m_bw.callback = _saved_callback
_cost[0] = 0.0
ctrl.updateVehiclesStats(108, None)
assert _delivered[-1] == ('stats',108) and not _callbacks

# No batch should keep an owner alive until the next cyclic collection.
import _weakref as weakref
gc.disable()
_refs = []
for _cancel in (False, True):
    _cost[0] = 4.0
    for _i in range(32):
        _owner = _BSDC()
        _view = BattleRibbonsPanel()
        _refs.extend([weakref.ref(_owner), weakref.ref(_view)])
        _owner.updateVehiclesInfo(_i, None)
        _view.as_addBattleEfficiencyEventS(_i)
        if _cancel:
            _owner.stopControl()
            _view._dispose()
        _cost[0] = 0.0
        del _owner, _view
        if _cancel:
            assert _refs[-1]() is None and _refs[-2]() is None
        while _callbacks:
            _callbacks.pop()()
        _cost[0] = 4.0
print('retained before collection: %d / %d' % (sum(r() is not None for r in _refs), len(_refs)))
assert all(r() is None for r in _refs)

# Heavy frames skip dirt at most three times in a row per vehicle. Appearance updates always run.
_systems = sys.modules['vehicle_appearance.systems']
_heavy, _other = CompoundAppearance(), CompoundAppearance()
_cost[0] = 9.0
assert _heavy.updateDirt() == 'dirt'
_arena_ctrl = m_ctrl.DefaultAppearanceCacheController()
_arena_ctrl.arenaLoadCompleted()
assert [_heavy.updateDirt() for _ in range(8)] == [None, None, None, 'dirt'] * 2
assert _heavy.updateDirt() is None and _other.updateDirt() is None
assert _systems.CommonTankAppearanceUpdateSystem().update() == 'updated'
assert _systems.CompoundAppearanceDirtUpdateSystem().update() == 'updated'
_cost[0] = 0.0
assert [_heavy.updateDirt() for _ in range(4)] == ['dirt'] * 4
_cost[0] = 9.0
assert [_heavy.updateDirt() for _ in range(4)] == [None, None, None, 'dirt']
assert sys._wot_cpu_opt_stats['dirt_skips'] == 11

# Idle hides are dropped only while no status is active. Shows and real hides always pass, in order.
_plugin = VehicleMarkerPlugin()
_hide = lambda status: _plugin._updateStatusMarkerState(7, False, 70, status, 0, True, False)
assert _hide(4) is None and _hide(5) is None and not _status_calls
assert 7 not in _plugin._markersStates
assert _plugin._updateStatusMarkerState(7, True, 70, 4, 9.0, True, False, blinkAnim=False) == 'status'
assert _hide(5) == 'status' and _hide(4) == 'status' and _hide(4) is None
assert _status_calls == [(7, True, 70, 4, 9.0, True, False, False), (7, False, 70, 5, 0, True, False, True),
                         (7, False, 70, 4, 0, True, False, True)]
assert sys._wot_cpu_opt_stats['marker_idle_skips'] == 3

# Only an attacker-free repeat of the health just set on the same marker is dropped.
_set, _update = _plugin._setHealthMarker, _plugin._updateVehicleHealth
_set(7, 70, 900)
assert _update(7, 70, 900, None, 0) is None and _update(7, 70, 900, None, 0) is None
assert _health_calls == [('set', 7, 70, 900)]
for _args in ((7, 70, 899, None, 0), (7, 70, 900, 'attacker', 0), (7, 70, 900, None, 2), (8, 70, 900, None, 0), (7, 71, 900, None, 0)):
    _set(7, 70, 900)
    assert _update(*_args) == 'health' and _health_calls[-1] == ('update',) + _args
    assert _update(7, 70, 900, None, 0) == 'health'  # any real update ends the match
for _hp in (0, -5):
    _set(7, 70, _hp)
    assert _update(7, 70, _hp, None, 0) == 'health'
assert _update(7, 70, 13, None, 0) == 'health' and _update(7, 70, 13, None, 0) is None  # replay rewind sets inside the update
assert sys._wot_cpu_opt_stats['marker_health_skips'] == 3
_arena_ctrl.stopControl()
_cost[0] = 0.0
gc.enable()
print('ALL PYTHON 2.7 UNIT TESTS PASSED')
)PYVERIFY";

int wmain(int argc, wchar_t** argv) {
    wchar_t pyPath[MAX_PATH] = {};
    if (argc >= 2 && argv[1] && argv[1][0] != L'\0') {
        wcscpy_s(pyPath, MAX_PATH, argv[1]);
    } else {
        wchar_t gameDir[MAX_PATH] = {};
        DWORD len = GetEnvironmentVariableW(L"WOT_GAME_DIR", gameDir, MAX_PATH);
        if (len > 0 && len < MAX_PATH - 20) {
            _snwprintf_s(pyPath, MAX_PATH, _TRUNCATE, L"%s\\win64\\python27.dll", gameDir);
        }
    }
    if (pyPath[0] == L'\0') {
        printf("Usage: test_py27.exe <path-to-python27.dll> (or set WOT_GAME_DIR)\n");
        return 2;
    }
    HMODULE hPy = LoadLibraryW(pyPath);
    if (!hPy) {
        printf("Failed to load python27.dll: %lu\n", GetLastError());
        return 1;
    }

    int* noSiteFlag = reinterpret_cast<int*>(GetProcAddress(hPy, "Py_NoSiteFlag"));
    if (noSiteFlag) *noSiteFlag = 1;

    auto pyInit = reinterpret_cast<PFN_Py_InitializeEx>(GetProcAddress(hPy, "Py_InitializeEx"));
    auto pyFin = reinterpret_cast<PFN_Py_Finalize>(GetProcAddress(hPy, "Py_Finalize"));
    auto pyRun = reinterpret_cast<PFN_PyRun_SimpleString>(GetProcAddress(hPy, "PyRun_SimpleString"));

    pyInit(0);
    if (pyRun(kTestHarnessPy) != 0) { printf("FAIL harness\n"); return 1; }
    if (pyRun(GetPythonOptimizerScript()) != 0) { printf("FAIL py_opt script\n"); return 1; }
    if (pyRun(kTestVerifyPy) != 0) { printf("FAIL verify\n"); return 1; }
    pyFin();
    return 0;
}
