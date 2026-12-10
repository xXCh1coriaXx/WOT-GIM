# -*- coding: utf-8 -*-
"""Small windows drawn with the engine's own GUI pieces: boxes, labels, buttons and sliders.

Everything is placed in pixels of a 1440-line screen, from the top left of its window, and scaled to the real one.
The game is never asked for clicks: tick() gets the cursor and the button state on every frame."""

import GUI

WHITE = 'gui/wotgim_studio/white.dds'
FONT = 'default_medium.font'
LINES = 1440.0

BACK = (12.0, 13.0, 15.0, 225.0)
CONTROL = (46.0, 49.0, 54.0, 255.0)
HOVER = (70.0, 74.0, 81.0, 255.0)
ACCENT = (255.0, 106.0, 26.0, 255.0)
TEXT = (235.0, 235.0, 235.0, 255.0)
MUTED = (160.0, 163.0, 168.0, 255.0)


# Smaller is nearer. The game draws its own battle screen at 0.1, so everything here stays below that.


class Screen(object):
    """Turns panel pixels into the engine's -1 to 1 units, and the cursor back into pixels."""

    def __init__(self, width, height):
        self.width = float(width)
        self.height = float(height)
        self.scale = self.height / LINES

    def point(self, x, y):
        return x * self.scale / self.width * 2.0 - 1.0, 1.0 - y * self.scale / self.height * 2.0

    def size(self, width, height):
        return width * self.scale / self.width * 2.0, height * self.scale / self.height * 2.0

    def cursor(self, clip_x, clip_y):
        return (clip_x + 1.0) * 0.5 * self.width / self.scale, (1.0 - clip_y) * 0.5 * self.height / self.scale


def _prepare(piece, colour, depth):
    kinds = GUI.Simple
    piece.horizontalAnchor = kinds.eHAnchor.LEFT
    piece.horizontalPositionMode = kinds.ePositionMode.CLIP
    piece.verticalPositionMode = kinds.ePositionMode.CLIP
    piece.materialFX = kinds.eMaterialFX.BLEND
    piece.colour = colour
    piece.position = (0.0, 0.0, depth)
    return piece


class Box(object):
    def __init__(self, panel, x, y, width, height, colour, depth=0.08):
        self.panel, self.depth = panel, depth
        self.piece = _prepare(GUI.Simple(WHITE), colour, depth)
        self.piece.verticalAnchor = GUI.Simple.eVAnchor.TOP
        self.piece.widthMode = self.piece.heightMode = GUI.Simple.eSizeMode.CLIP
        self.move(x, y, width, height)
        panel.add(self)

    def move(self, x, y, width, height):
        self.x, self.y, self.width, self.height = x, y, width, height
        self.piece.size = self.panel.screen.size(max(0.0, width), height)
        self.place()

    def place(self):
        self.piece.position = self.panel.point(self.x, self.y) + (self.depth,)

    def holds(self, x, y):
        return self.x <= x < self.x + self.width and self.y <= y < self.y + self.height


class Label(object):
    """One line of text. `middle` is the height of its centre."""

    def __init__(self, panel, x, middle, text, colour=TEXT, font=FONT, centred=False, depth=0.05):
        self.piece = _prepare(GUI.Text(text), colour, depth)
        self.piece.font = font
        self.piece.verticalAnchor = GUI.Simple.eVAnchor.CENTER
        if centred:
            self.piece.horizontalAnchor = GUI.Simple.eHAnchor.CENTER
        self.panel, self.x, self.y, self.depth = panel, x, middle, depth
        self.place()
        panel.add(self)

    def place(self):
        self.piece.position = self.panel.point(self.x, self.y) + (self.depth,)

    def set(self, text, colour=None):
        if self.piece.text != text:
            self.piece.text = text
        if colour is not None:
            self.piece.colour = colour


class Title(object):
    """The bar that moves its window."""

    def __init__(self, panel, width, height, text):
        self.panel = panel
        self.box = Box(panel, 0, 0, width, height, CONTROL, 0.085)
        Label(panel, 20, height / 2.0, text, ACCENT)
        panel.controls.append(self)

    def paint(self, hover):
        self.box.piece.colour = HOVER if hover else CONTROL

    def press(self, x, y):
        self.grip = x, y

    def drag(self, x, y):
        self.panel.move(self.panel.x + x - self.grip[0], self.panel.y + y - self.grip[1])


class Button(object):
    def __init__(self, panel, x, y, width, text, action, height=44):
        self.box = Box(panel, x, y, width, height, CONTROL, 0.07)
        self.label = Label(panel, x + width / 2.0, y + height / 2.0, text, centred=True)
        self.action, self.on = action, False
        panel.controls.append(self)

    def paint(self, hover):
        self.box.piece.colour = ACCENT if self.on else HOVER if hover else CONTROL

    def press(self, x, y):
        self.action()

    def drag(self, x, y):
        pass


class Slider(object):
    def __init__(self, panel, x, y, width, value, action, height=44):
        self.box = Box(panel, x, y, width, height, (0.0, 0.0, 0.0, 0.0), 0.07)
        self.track = Box(panel, x, y + height / 2.0 - 3, width, 6, CONTROL, 0.065)
        self.fill = Box(panel, x, y + height / 2.0 - 3, 0, 6, ACCENT, 0.06)
        self.knob = Box(panel, x, y + height / 2.0 - 12, 12, 24, TEXT, 0.055)
        self.action = action
        self.show(value)
        panel.controls.append(self)

    def show(self, value):
        """Value from 0 to 1."""
        self.value = min(1.0, max(0.0, value))
        along = self.value * (self.box.width - 12)
        self.fill.move(self.box.x, self.fill.y, along, 6)
        self.knob.move(self.box.x + along, self.knob.y, 12, 24)

    def paint(self, hover):
        self.knob.piece.colour = ACCENT if hover else TEXT

    def press(self, x, y):
        self.drag(x, y)

    def drag(self, x, y):
        self.show((x - self.box.x - 6) / float(self.box.width - 12))
        self.action(self.value)


class Panel(object):
    """One window."""

    def __init__(self, resolution, x=0.0, y=0.0, width=0.0, height=0.0):
        self.screen = Screen(resolution[0], resolution[1])
        self.x, self.y, self.width, self.height = x, y, width, height
        self.parts, self.controls = [], []
        self.held, self.was_down, self.visible = None, True, True  # a button already down is not a press

    def add(self, part):
        GUI.addRoot(part.piece)
        self.parts.append(part)

    def point(self, x, y):
        return self.screen.point(self.x + x, self.y + y)

    def move(self, x, y):
        """The whole window stays on the screen."""
        self.x = max(0.0, min(x, self.screen.width / self.screen.scale - self.width))
        self.y = max(0.0, min(y, LINES - self.height))
        for part in self.parts:
            part.place()

    def show(self, visible):
        if self.visible != visible:
            self.visible = visible
            for part in self.parts:
                part.piece.visible = visible

    def under(self, clip_x, clip_y):
        x, y = self.screen.cursor(clip_x, clip_y)
        return 0 <= x - self.x < self.width and 0 <= y - self.y < self.height

    def release(self):
        self.held, self.was_down = None, False
        for control in self.controls:
            control.paint(False)

    def tick(self, clip_x, clip_y, down):
        """Follow the cursor for one frame. A press counts where it starts, and a slider keeps it until release."""
        x, y = self.screen.cursor(clip_x, clip_y)
        x, y = x - self.x, y - self.y
        over = None
        for control in self.controls:
            if control.box.holds(x, y):
                over = control
        if down and not self.was_down:
            self.held = over
            if over is not None:
                over.press(x, y)
        elif down and self.held is not None:
            self.held.drag(x, y)
        elif not down:
            self.held = None
        self.was_down = down
        for control in self.controls:
            control.paint(control is over or control is self.held)

    def close(self):
        for part in self.parts:
            GUI.delRoot(part.piece)
        self.parts, self.controls, self.held = [], [], None
