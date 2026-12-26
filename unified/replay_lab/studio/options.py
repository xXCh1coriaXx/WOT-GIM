# -*- coding: utf-8 -*-
"""What the player can set, and the limits of it."""

# Saved in studio.json as they change. The look, the Tank options and the flying speed wait for Save settings (defaults.json).
DEFAULTS = {'mouse': 0.5, 'smooth': 0.0, 'shake': 0.0, 'fixed': False, 'impact': 1.0, 'motion': 0.25,
            'x': 60.0, 'y': 190.0, 'tab': 'Camera', 'ramp': True,
            'interior_audio': True, 'turret': 1.0, 'tracks': 1.0, 'engine': 1.0, 'idle': 1.0, 'heard': 3.0, 'others': False,
            'nearby': 1.0, 'nearby_range': 55.0}
HEARD = (1.0, 15.0)  # metres from the tank
NEARBY_RANGE = (10.0, 120.0)  # metres within which other tanks are lifted
AUDIO = ('interior_audio', 'turret', 'tracks', 'engine', 'idle', 'heard', 'nearby', 'nearby_range')  # what Reset audio resets
LIMITS = {'motion': (0.0, 1.0), 'turret': (0.0, 2.0), 'tracks': (0.0, 2.0), 'engine': (0.0, 2.0), 'idle': (0.0, 2.0), 'heard': HEARD,
          'nearby': (0.0, 2.0), 'nearby_range': NEARBY_RANGE}
settings = dict(DEFAULTS)

PATHS = False  # camera paths (the Path tab, F5, F6 and F7) are built but put away for now
TANK_AUDIO = False  # the studio's own tank sounds are built but put away for now
# The game's own sound categories a replay has, and their names on the Audio tab.
VOLUMES = (('master', 'Everything'), ('vehicles', 'Vehicles'), ('effects', 'Effects'), ('ambient', 'Ambience'),
           ('voice', 'Voice'), ('music', 'Music'), ('gui', 'Interface'))

FOCUS = (2.0, 200.0)
LOOKS = ('1', '2', '3', '4')  # places for a saved look
BLUR = ('blur', 'blur_mode', 'auto', 'focus', 'half_depth', 'strength')  # the part of a look that Cupola has its own of
BARS = ('2.39:1', '1:1', '9:16')
