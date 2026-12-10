# -*- coding: utf-8 -*-
"""Film effects the engine already has. restore() puts back whatever was changed."""

import BattleReplay
import BigWorld
import Math

_GAME_MOTION_BLUR = 0.12  # what the garage camera sets


class Effects(object):
    def __init__(self):
        self._helper = None
        self._undo = {}

    def _change(self, name, undo):
        self._undo.setdefault(name, undo)

    def _camera_helper(self):
        # The same object the game's own battle intro camera uses for its blurred background.
        if self._helper is None:
            self._helper = BigWorld.PyCustomizationHelper(None, 0, False, None)
        return self._helper

    def blur_background(self, on, focus=15.0):
        """Sharp around `focus` metres from the camera, blurred in front of it and behind it."""
        helper = self._camera_helper()

        def undo():
            helper.setDOFenabled(False)
            helper.setDOFparams(0.0, 0.0, 0.0, 0.0)

        self._change('dof', undo)
        if on:
            helper.setDOFparams(focus * 0.5, focus * 0.4, focus * 1.4, focus * 1.5)
        helper.setDOFenabled(bool(on))

    def motion_blur(self, amount, switch=False):
        """None is the game's own amount. `switch` also turns the effect itself on."""
        helper = self._camera_helper()
        self._change('motion blur', lambda: helper.setMotionBlurAmount(_GAME_MOTION_BLUR))
        if switch:
            self._change('motion blur switch', lambda: helper.setMotionBlurEnabled(False))
            helper.setMotionBlurEnabled(amount is not None)
        helper.setMotionBlurAmount(_GAME_MOTION_BLUR if amount is None else float(amount))

    def vignette(self, strength):
        settings = BigWorld.WGRenderSettings()
        before = Math.Vector4(settings.getVignetteSettings())
        self._change('vignette', lambda: settings.setVignetteSettings(before))
        settings.setVignetteSettings(Math.Vector4(0.0, 0.0, 0.0, float(strength)))

    def saturation(self, value):
        before = BigWorld.getColorSaturation()
        self._change('saturation', lambda: BigWorld.setColorSaturation(before))
        BigWorld.setColorSaturation(float(value))

    def speed(self, value):
        """Any replay speed. The game's own keys only know 1/16, 1/8, 1/4 and so on."""
        replay = BattleReplay.g_replayCtrl
        self._change('speed', lambda: replay.setPlaybackSpeedIdx(replay._BattleReplay__playbackSpeedModifiers.index(1.0)))
        if value <= 0.0:
            replay.setPlaybackSpeedIdx(0)
            return
        if replay._BattleReplay__playbackSpeedIdx == 0:
            replay.resetPlaybackSpeedIdx()  # lets the turret turn again after a pause
        replay._BattleReplay__replayCtrl.playbackSpeed = float(value)

    def restore(self):
        """Every effect gets its turn, even if one of them fails. Returns what went wrong."""
        problems = []
        for name, undo in sorted(self._undo.items()):
            try:
                undo()
            except Exception as error:
                problems.append('%s: %s' % (name, error))
        self._undo, self._helper = {}, None
        return problems
