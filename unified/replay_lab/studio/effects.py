# -*- coding: utf-8 -*-
"""Film effects the engine already has. restore() puts back whatever was changed."""

import AvatarInputHandler.cameras as cameras
import BattleReplay
import BigWorld
import Math
from ProjectileMover import collideDynamicAndStatic

from . import motion

COLOUR = ('Brightness', 'Contrast', 'Saturation')


class Effects(object):
    def __init__(self):
        self._helper = None
        self._undo = {}
        self._colours = {}

    def _change(self, name, undo):
        self._undo.setdefault(name, undo)

    def blur_background(self, on, focus=15.0, strength=0.5):
        """Sharp around `focus` metres from the camera, blurred in front of it and behind it."""
        if not on and 'blur' not in self._undo:
            return
        if self._helper is None:
            # The same object the game's own battle intro camera uses.
            self._helper = BigWorld.PyCustomizationHelper(None, 0, False, None)
        helper = self._helper

        def undo():
            helper.setDOFenabled(False)
            helper.setDOFparams(0.0, 0.0, 0.0, 0.0)

        self._change('blur', undo)
        if on:
            near_start, near_distance, far_start, far_distance = motion.blur_ranges(focus, strength)
            helper.setDOFparams(near_start, near_distance, far_start, far_distance)
        helper.setDOFenabled(bool(on))

    def vignette(self, strength):
        settings = BigWorld.WGRenderSettings()
        before = Math.Vector4(settings.getVignetteSettings())
        self._change('vignette', lambda: settings.setVignetteSettings(before))
        settings.setVignetteSettings(Math.Vector4(0.0, 0.0, 0.0, float(strength)))

    def colour(self, name, amount):
        """Brightness, contrast or saturation. 1 is the player's own setting."""
        setter = getattr(BigWorld, 'setColor' + name)
        if name not in self._colours:
            before = self._colours[name] = float(getattr(BigWorld, 'getColor' + name)())
            self._change(name, lambda: setter(before))
        own = self._colours[name]
        setter(own * amount if own else (amount - 1.0) * 0.5)

    def restore(self, names=None):
        """Every effect gets its turn, even if one of them fails. Returns what went wrong."""
        problems = []
        for name in sorted(self._undo if names is None else [n for n in names if n in self._undo]):
            try:
                self._undo.pop(name)()
            except Exception as error:
                problems.append('%s: %s' % (name, error))
        return problems


def hit(x=0.0, y=0.0):
    """(metres, tank or None) of whatever is at this place of the screen, or None for the sky."""
    if BigWorld.player() is None:  # in the middle of a jump in time
        return None
    direction, start = cameras.getWorldRayAndPoint(x, y)
    direction.normalise()
    found = collideDynamicAndStatic(start, start + direction.scale(2000.0), (), 0)
    if found is None or found[0] is None:
        return None
    tank = found[1].entity if found[1] is not None and found[1].isVehicle() else None
    return float((found[0] - start).length), tank


class Time(object):
    """The replay's clock. Its own keys only know 1/16, 1/8, 1/4 and so on."""

    def __init__(self):
        self.target = None

    def _replay(self):
        return BattleReplay.g_replayCtrl

    def speed(self):
        return float(self._replay()._BattleReplay__replayCtrl.playbackSpeed)

    def paused(self):
        return self._replay()._BattleReplay__playbackSpeedIdx == 0

    def pause(self, on):
        self.target = None
        if on:
            self._replay().setPlaybackSpeedIdx(0)
        elif self.paused():
            self._replay().resetPlaybackSpeedIdx()  # lets the turret turn again too

    def go(self, value, smoothly):
        self.pause(False)
        if smoothly and self.speed() > 0.0:
            self.target = value
        else:
            self._replay()._BattleReplay__replayCtrl.playbackSpeed = float(value)

    def follow(self, dt):
        if self.target is None:
            return
        if self.paused():
            self.target = None
            return
        value = motion.ease(self.speed(), self.target, 0.25, dt)
        self._replay()._BattleReplay__replayCtrl.playbackSpeed = value
        if value == self.target:
            self.target = None

    def force(self, value):
        """For a flight, which sets it on every frame. 0 stands still without the game's pause message."""
        self.target = None
        control = self._replay()._BattleReplay__replayCtrl
        if abs(control.playbackSpeed - value) > 1e-4:
            control.playbackSpeed = float(value)

    def normal(self):
        replay = self._replay()
        self.target = None
        if BigWorld.player() is None:  # the replay is closing
            return
        replay.setPlaybackSpeedIdx(replay._BattleReplay__playbackSpeedModifiers.index(1.0))

    def now(self):
        return float(self._replay().currentTime)

    def end(self):
        return float(self._replay()._BattleReplay__replayCtrl.getTimeMark(BattleReplay.REPLAY_TIME_MARK_REPLAY_FINISHED))

    def jump(self, seconds):
        self._replay().timeWarp(max(0.0, min(seconds, self.end() - 1.0)))
