# -*- coding: utf-8 -*-
"""WoT Perf bridge: tells wotperf where a replay is, and quits the game when asked (runs inside WoT, Python 2.7).

Only active when wotperf started the game (the WOTPERF_RUN_DIR variable is set) and a replay is playing.
It adds a line to bridge.jsonl in that folder when the state changes:
  loading, countdown, battle (time, replay_time), ended (time, replay_time, how), error (message).
`time` is the system's wall clock, which wotperf turns into the clock its recordings use.
It never changes the camera, speed or settings. A file named "quit" in the folder makes it quit the game.
"""

import json
import os
import time

try:
    _text_type = unicode
except NameError:  # Python 3, only when this file is checked outside the game
    _text_type = str

_BEFORE_BATTLE_SEC = 0.25  # nothing measurable, and the start of the battle is seen within this
_DURING_BATTLE_SEC = 1.0

_run_dir = None
_state = None  # the last state written; ended and error are final
_seen_playing = False
_last_clock = 0.0
_hooked = False
_callback = None


def _text(value):
    try:
        text = str(value)
    except Exception:
        text = repr(value)
    if isinstance(text, bytes):
        text = text.decode('utf-8', 'replace')
    return text[:300]


def _publish(state, **fields):
    """Adds one line to bridge.jsonl. wotperf only reads finished lines. The game's Python has no working ctypes."""
    global _state
    fields['state'] = state
    fh = open(os.path.join(_run_dir, 'bridge.jsonl'), 'ab')
    try:
        fh.write((json.dumps(fields) + '\n').encode('utf-8'))
    finally:
        fh.close()
    _state = state


def _playing():
    import BattleReplay
    ctrl = getattr(BattleReplay, 'g_replayCtrl', None)
    return bool(BattleReplay.isPlaying() and not getattr(ctrl, 'isRecording', False))


def _clock():
    """The replay's own clock in seconds, or the last known value if it is gone already."""
    global _last_clock
    import BattleReplay
    value = getattr(getattr(BattleReplay, 'g_replayCtrl', None), 'currentTime', None)
    if value is not None:
        _last_clock = float(value)
    return _last_clock


def _period():
    """The arena period now, or None while the battle is still loading."""
    import BigWorld
    arena = getattr(BigWorld.player(), 'arena', None)
    return getattr(arena, 'period', None)


def _finish(how):
    if _state in ('ended', 'error'):
        return
    _publish('ended', time=time.time(), replay_time=_clock(), how=how)


def _on_replay_terminated(*_args, **_kwargs):
    try:
        _finish('replay_ended')
    except Exception as exc:
        _fail(exc)


def _fail(exc):
    if _state in ('ended', 'error'):
        return
    try:
        _publish('error', message=_text(exc))
    except Exception:
        from debug_utils import LOG_CURRENT_EXCEPTION
        LOG_CURRENT_EXCEPTION()  # at least the game's log says why


def _step():
    """One look at the game. Moves the state forward and returns."""
    global _seen_playing, _hooked
    if _state in ('ended', 'error'):
        return
    if not _playing():
        if _seen_playing:
            _finish('replay_ended')
        return
    if not _seen_playing:
        _seen_playing = True
        from ReplayEvents import g_replayEvents
        g_replayEvents.onReplayTerminated += _on_replay_terminated
        _hooked = True
        _publish('loading')
    from constants import ARENA_PERIOD
    period = _period()
    _clock()
    if period == ARENA_PERIOD.BATTLE:
        if _state != 'battle':
            _publish('battle', time=time.time(), replay_time=_clock())
    elif period == ARENA_PERIOD.AFTERBATTLE:
        _finish('afterbattle')
    elif period == getattr(ARENA_PERIOD, 'PREBATTLE', None) and _state == 'loading':
        _publish('countdown')


def _tick():
    global _callback
    import BigWorld
    _callback = None
    try:
        if os.path.isfile(os.path.join(_run_dir, 'quit')):
            BigWorld.quit()
            return
        _step()
    except Exception as exc:
        _fail(exc)
    delay = _DURING_BATTLE_SEC if _state in ('battle', 'ended', 'error') else _BEFORE_BATTLE_SEC
    try:
        _callback = BigWorld.callback(delay, _tick)
    except Exception as exc:
        _fail(exc)


def init():
    global _run_dir, _callback
    _run_dir = os.environ.get('WOTPERF_RUN_DIR')
    if not _run_dir:
        return
    try:
        import BigWorld
        _callback = BigWorld.callback(_BEFORE_BATTLE_SEC, _tick)
    except Exception as exc:
        _fail(exc)


def fini():
    global _hooked, _callback
    if _hooked:
        try:
            from ReplayEvents import g_replayEvents
            g_replayEvents.onReplayTerminated -= _on_replay_terminated
        except Exception:
            pass
        _hooked = False
    if _callback is not None:
        try:
            import BigWorld
            BigWorld.cancelCallback(_callback)
        except Exception:
            pass
        _callback = None
