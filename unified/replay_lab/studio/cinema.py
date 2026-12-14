# -*- coding: utf-8 -*-
"""Cinema camera: film looks the graphics proxy draws over the finished picture, in replays only.

The studio tells the proxy what to draw in a small file, cinema_filter.bin, next to its other files.
The proxy draws only while the file is there and names this game process, so a file left behind
by a crash never colours a later game. The studio removes it whenever it rests or the replay ends."""

import os
import struct

MAGIC, VERSION = b'WGCF', 1
FORMAT = '<4sIII16f'  # shadows/proxy/cinema.h StateFile: 80 bytes
NAMES = ('Off', '35mm Film', 'Fury', '16mm War', 'Golden', 'Cold Steel')
SLIDERS = ('cinema_grain', 'cinema_halation', 'cinema_fringe', 'cinema_warmth', 'cinema_sharpen')
LIMITS = {'cinema_sharpen': (0.0, 1.0), 'cinema_strength': (0.0, 1.0), 'cinema_grain': (0.0, 2.0), 'cinema_halation': (0.0, 2.0),
          'cinema_fringe': (0.0, 2.0), 'cinema_warmth': (-1.0, 1.0)}

# grain, halation, fringing and warmth start where the film puts them; contrast, dark edges, saturation and
# the tints of the shadows and of the light come with the film.
_FILMS = {
    'Off': (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, (0.5, 0.5, 0.5), (0.5, 0.5, 0.5)),
    '35mm Film': (0.5, 0.6, 0.5, 0.3, 0.6, 0.5, 0.9, (0.42, 0.5, 0.56), (0.58, 0.52, 0.44)),
    'Fury': (0.7, 0.4, 0.4, 0.45, 0.85, 0.7, 0.6, (0.47, 0.5, 0.47), (0.6, 0.53, 0.42)),
    '16mm War': (1.4, 0.3, 0.9, 0.2, 0.9, 0.9, 0.55, (0.5, 0.5, 0.5), (0.55, 0.52, 0.47)),
    'Golden': (0.35, 1.0, 0.3, 0.8, 0.45, 0.45, 1.1, (0.5, 0.47, 0.42), (0.64, 0.54, 0.4)),
    'Cold Steel': (0.45, 0.2, 0.5, -0.6, 0.75, 0.6, 0.7, (0.4, 0.48, 0.58), (0.48, 0.52, 0.58)),
}


def film(name):
    """The look keys a film sets: its name, full strength and its own grain, halation, fringing and warmth."""
    grain, halation, fringe, warmth = _FILMS[name][:4]
    return dict(cinema=name, cinema_strength=1.0, cinema_grain=grain, cinema_halation=halation,
                cinema_fringe=fringe, cinema_warmth=warmth)


def stored(saved):
    """The cinema part of a saved look. Looks saved before the cinema camera existed have it off."""
    name = saved.get('cinema')
    look = dict(film(name if name in NAMES else 'Off'), cinema_sharpen=0.0)
    for key, (least, most) in LIMITS.items():
        try:
            value = float(saved.get(key, look[key]))
        except (TypeError, ValueError, OverflowError):
            continue
        if least <= value <= most:  # not a number fails this too
            look[key] = value
    return look


def pack(look, pid, pulse_id=0, pulse=0.0):
    contrast, vignette, saturation, shadows, lights = _FILMS[look['cinema']][4:]
    strength = look['cinema_strength'] if look['cinema'] != 'Off' else 0.0  # Off: sharpening only
    return struct.pack(FORMAT, MAGIC, VERSION, pid, pulse_id & 0xffffffff,
                       strength, look['cinema_grain'], look['cinema_halation'], look['cinema_fringe'],
                       look['cinema_warmth'], contrast, vignette, min(1.0, max(0.0, pulse)),
                       shadows[0], shadows[1], shadows[2], lights[0], lights[1], lights[2], saturation,
                       look.get('cinema_sharpen', 0.0))


def active(look):
    return (look.get('cinema', 'Off') != 'Off' and look.get('cinema_strength', 0.0) > 0.001) or \
        look.get('cinema_sharpen', 0.0) > 0.001


class Filter(object):
    """Keeps the proxy's file in step with the look."""

    def __init__(self, path):
        self.path, self.look, self.pulse_id = path, None, 0

    def show(self, look):
        if not active(look):
            self.remove()
            return
        self.look = dict((key, look[key]) for key in ('cinema', 'cinema_strength') + SLIDERS)
        self._write(0.0)

    def pulse(self, amount):
        """A blast close by: the picture flares for a moment."""
        if self.look is not None and amount > 0.02:
            self.pulse_id += 1
            self._write(amount)

    def remove(self):
        self.look = None
        if os.path.exists(self.path):
            os.remove(self.path)

    def _write(self, pulse):
        folder = os.path.dirname(self.path)
        if folder and not os.path.isdir(folder):
            os.makedirs(folder)
        with open(self.path, 'wb') as out:  # one write: the proxy never sees half a file as a look
            out.write(pack(self.look, os.getpid(), self.pulse_id, pulse))
