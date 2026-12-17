# -*- coding: utf-8 -*-
"""Cinema camera: film looks the graphics proxy draws over the finished picture, in replays only.

A process-local mapping lives only while the studio or its graphics proxy holds it."""
import mmap
import os
import struct

MAGIC, VERSION = b'WGCF', 2
FORMAT = '<4s7I16f'  # cinema.h StateShm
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


def pack(look, pid, pulse_id=0, pulse=0.0, enabled=True):
    contrast, vignette, saturation, shadows, lights = _FILMS[look['cinema']][4:]
    strength = look['cinema_strength'] if look['cinema'] != 'Off' else 0.0  # Off: sharpening only
    return struct.pack(FORMAT, MAGIC, VERSION, pid, 0, int(enabled), pulse_id & 0xffffffff, 0, 0,
                       strength, look['cinema_grain'], look['cinema_halation'], look['cinema_fringe'],
                       look['cinema_warmth'], contrast, vignette, min(1.0, max(0.0, pulse)),
                       shadows[0], shadows[1], shadows[2], look.get('cinema_sharpen', 0.0),
                       lights[0], lights[1], lights[2], saturation)


def active(look):
    return (look.get('cinema', 'Off') != 'Off' and look.get('cinema_strength', 0.0) > 0.001) or \
        look.get('cinema_sharpen', 0.0) > 0.001


class Filter(object):
    def __init__(self):
        self.mapping = self.look = None
        self.pulse_id = self.seq = self.pulse_amount = 0

    def show(self, look):
        if not active(look):
            self.remove()
            return
        if self.mapping is None:
            self.mapping = mmap.mmap(-1, 96, tagname='Local\\WotGimCinema_%d' % os.getpid())
            self.seq = struct.unpack_from('<I', self.mapping, 12)[0] & 0xfffffffe
        values = dict((key, look[key]) for key in ('cinema', 'cinema_strength') + SLIDERS)
        if values != self.look:
            self.look = values
            self._write(self.pulse_amount)  # a slider change must not erase a pending flash

    def acknowledged(self):
        return self.mapping is not None and struct.unpack_from('<I', self.mapping, 24)[0] == self.seq

    def pulse(self, amount):
        """A blast close by: the picture flares for a moment."""
        if self.look is not None and amount > 0.02:
            self.pulse_id += 1
            self.pulse_amount = amount
            self._write(amount)

    def remove(self):
        if self.mapping is not None:
            self._write(0.0, False)
            self.mapping.close()
            self.pulse_amount = 0.0
            self.mapping = self.look = None

    def _write(self, pulse, enabled=True):
        data = pack(self.look, os.getpid(), self.pulse_id, pulse, enabled)
        view = self.mapping
        # The renderer owns bytes 24..27. Never clobber its acknowledgement.
        view[12:16] = struct.pack('<I', self.seq + 1)
        view[:12], view[16:24], view[28:] = data[:12], data[16:24], data[28:]
        self.seq = ((self.seq + 2) & 0xffffffff) or 2
        view[12:16] = struct.pack('<I', self.seq)
