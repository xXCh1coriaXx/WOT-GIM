"""Runs mod_wotperf_bridge.py against stand-ins for the game's modules (Python 3 on Windows): python bridge/test_bridge.py

It can't prove the real game's API behaves the same, only that the bridge's own logic is right and that the
source is Python 2.7 compatible. A real replay run is the final proof.
"""

import importlib
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import build  # noqa: E402


class Event:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def __isub__(self, handler):
        self.handlers.remove(handler)
        return self

    def fire(self):
        for handler in list(self.handlers):
            handler()


class Game:
    """Fake BigWorld, BattleReplay, constants and ReplayEvents, installed into sys.modules."""

    def __init__(self):
        self.callbacks = []
        self.quits = 0
        self.playing = True
        self.clock = 0.0
        self.period = None
        self.player_error = False
        self.terminated = Event()

        big = types.ModuleType('BigWorld')
        big.callback = lambda delay, fn: (self.callbacks.append((delay, fn)), len(self.callbacks))[1]
        big.cancelCallback = lambda cb_id: None
        big.quit = self.quit
        big.player = self.player
        replay = types.ModuleType('BattleReplay')
        replay.isPlaying = lambda: self.playing
        game = self

        class Ctrl:
            isRecording = False
            currentTime = property(lambda _: game.clock)  # None once the replay is over

        replay.g_replayCtrl = Ctrl()
        constants = types.ModuleType('constants')
        constants.ARENA_PERIOD = types.SimpleNamespace(IDLE=0, WAITING=1, PREBATTLE=2, BATTLE=3, AFTERBATTLE=4)
        events = types.ModuleType('ReplayEvents')
        events.g_replayEvents = types.SimpleNamespace(onReplayTerminated=self.terminated)
        for module in (big, replay, constants, events):
            sys.modules[module.__name__] = module

    def quit(self):
        self.quits += 1

    def player(self):
        if self.player_error:
            raise RuntimeError('player is broken')
        return types.SimpleNamespace(arena=types.SimpleNamespace(period=self.period))

    def run_next(self):
        delay, fn = self.callbacks.pop(0)
        fn()
        return delay


class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.game = Game()
        os.environ['WOTPERF_RUN_DIR'] = self.dir.name
        sys.modules.pop('mod_wotperf_bridge', None)
        self.mod = importlib.import_module('mod_wotperf_bridge')
        self.writes = []
        publish = self.mod._publish
        self.mod._publish = lambda state, **fields: (publish(state, **fields), self.writes.append(self.state()))

    def tearDown(self):
        os.environ.pop('WOTPERF_RUN_DIR', None)
        self.dir.cleanup()

    def state(self):
        return json.loads((Path(self.dir.name) / 'bridge.jsonl').read_text().splitlines()[-1])

    def tick(self, period=None, clock=None):
        self.game.period = period
        if clock is not None:
            self.game.clock = clock
        return self.game.run_next()

    def files(self):
        return sorted(os.listdir(self.dir.name))

    def test_nothing_without_the_variable_or_a_replay(self):
        del os.environ['WOTPERF_RUN_DIR']
        self.mod.init()
        self.assertEqual(self.game.callbacks, [])
        os.environ['WOTPERF_RUN_DIR'] = self.dir.name
        self.game.playing = False
        self.mod.init()
        self.tick()
        self.assertEqual(self.files(), [])
        self.assertEqual(self.game.terminated.handlers, [])

    def test_full_battle(self):
        self.mod.init()
        self.assertEqual(self.files(), [])
        self.game.playing = False
        self.tick()  # the game has not started the replay yet
        self.assertEqual(self.files(), [])
        self.game.playing = True
        self.assertEqual(self.tick(None), 0.25)
        self.assertEqual(self.state(), {'state': 'loading'})
        self.tick(1)
        self.tick(None)
        self.tick(2)
        self.assertEqual(self.state(), {'state': 'countdown'})
        self.tick(2)
        self.tick(3, clock=12.5)
        battle = self.state()
        self.assertEqual((battle['state'], battle['replay_time']), ('battle', 12.5))
        self.assertGreater(battle['time'], 1.7e9)
        self.assertEqual(self.tick(3, clock=13.5), 1.0)  # slower during the battle, and no new write
        count = len(self.writes)
        self.tick(3, clock=14.5)
        self.assertEqual(len(self.writes), count)
        self.tick(4, clock=300.0)
        ended = self.state()
        self.assertEqual((ended['state'], ended['how'], ended['replay_time']), ('ended', 'afterbattle', 300.0))
        self.assertEqual([w['state'] for w in self.writes], ['loading', 'countdown', 'battle', 'ended'])
        self.game.terminated.fire()  # the replay closing after the end changes nothing
        self.tick(4)
        self.assertEqual(self.writes[-1]['state'], 'ended')
        self.assertEqual(len(self.writes), 4)
        self.assertEqual(self.files(), ['bridge.jsonl'])

    def test_replay_runs_out_before_the_end_of_the_battle(self):
        self.mod.init()
        self.tick(None)
        self.tick(3, clock=50.0)
        self.tick(3, clock=60.0)
        self.game.clock = None  # the clock is gone when the replay is over
        self.game.terminated.fire()
        ended = self.state()
        self.assertEqual((ended['state'], ended['how'], ended['replay_time']), ('ended', 'replay_ended', 60.0))
        self.assertEqual(self.game.terminated.handlers, [self.mod._on_replay_terminated])  # removed only by fini()
        self.mod.fini()
        self.assertEqual(self.game.terminated.handlers, [])

    def test_replay_stops_without_an_event(self):
        self.mod.init()
        self.tick(None)
        self.tick(3, clock=5.0)
        self.game.playing = False
        self.tick(3)
        self.assertEqual(self.state()['how'], 'replay_ended')

    def test_exception_becomes_an_error_and_quit_still_works(self):
        self.mod.init()
        self.tick(None)
        self.game.player_error = True
        self.tick(None)
        self.assertEqual(self.state()['state'], 'error')
        self.assertIn('player is broken', self.state()['message'])
        (Path(self.dir.name) / 'quit').write_text('')
        self.tick(None)
        self.assertEqual(self.game.quits, 1)
        self.assertEqual(self.game.callbacks, [])  # quit is called once, then no more ticks

    def test_quit_file(self):
        self.mod.init()
        self.tick(None)
        self.tick(3, clock=1.0)
        (Path(self.dir.name) / 'quit').write_text('')
        self.tick(3)
        self.assertEqual(self.game.quits, 1)

    def test_non_ascii_error_text(self):
        self.assertEqual(self.mod._text(Exception('caf\u00e9')), 'caf\u00e9')


class SourceTest(unittest.TestCase):
    def test_python27_compatible_and_embedded(self):
        source = build.SOURCE.read_text(encoding='utf-8')
        build.check_py27_source_syntax(source)
        source.encode('ascii')
        self.assertNotIn('print(', source)
        self.assertNotIn('import ctypes', source)  # the game doesn't have it
        self.assertEqual(build.OUTPUT.read_bytes(), build.build(), 'run python bridge/build.py')


if __name__ == '__main__':
    unittest.main()
