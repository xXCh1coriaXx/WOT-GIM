# -*- coding: utf-8 -*-
"""Small windows drawn with the engine's own GUI pieces: boxes, labels, buttons and sliders.

Everything is placed in pixels of a 1440-line screen, from the top left of its window, and scaled to the real one.
The game is never asked for clicks: tick() gets the cursor and the button state on every frame.
Colours are the textures studio_art.py made, because the engine ignores the colour of a box."""

import GUI

LINES = 1440.0
FONT_SIZES = (17, 22, 33)
TEXT = (236.0, 236.0, 236.0, 255.0)
MUTED = (150.0, 154.0, 161.0, 255.0)
ACCENT = (255.0, 126.0, 54.0, 255.0)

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

    def font(self, style):
        size = min(FONT_SIZES, key=lambda pixels: abs(pixels - 22.0 * self.scale))
        if style == 'big':
            return 'wotgim_bold_%d.font' % FONT_SIZES[-1]
        return 'wotgim_%s_%d.font' % (style, size)


def _prepare(piece, depth):
    kinds = GUI.Simple
    piece.horizontalAnchor = kinds.eHAnchor.LEFT
    piece.horizontalPositionMode = kinds.ePositionMode.CLIP
    piece.verticalPositionMode = kinds.ePositionMode.CLIP
    piece.materialFX = kinds.eMaterialFX.BLEND
    piece.position = (0.0, 0.0, depth)
    return piece


class Box(object):
    def __init__(self, panel, x, y, width, height, colour, depth=0.08):
        self.panel, self.depth, self.colour = panel, depth, colour
        self.piece = _prepare(GUI.Simple('gui/wotgim_studio/%s.dds' % colour), depth)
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

    def paint(self, colour):
        if self.colour != colour:
            self.colour = colour
            self.piece.textureName = 'gui/wotgim_studio/%s.dds' % colour


class Label(object):
    """One line of text. `middle` is the height of its centre. side: 'LEFT', 'CENTER' or 'RIGHT' of x."""

    def __init__(self, panel, x, middle, text, colour=TEXT, style='text', side='LEFT', depth=0.05):
        self.piece = _prepare(GUI.Text(text), depth)
        try:
            self.piece.font = panel.screen.font(style)
        except Exception:
            self.piece.font = 'verdana_medium.font'
        self.piece.colour = self.colour = colour
        self.piece.verticalAnchor = GUI.Simple.eVAnchor.CENTER
        self.piece.horizontalAnchor = getattr(GUI.Simple.eHAnchor, side)
        self.panel, self.x, self.y, self.depth, self.text = panel, x, middle, depth, text
        self.place()
        panel.add(self)

    def place(self):
        self.piece.position = self.panel.point(self.x, self.y) + (self.depth,)

    def set(self, text, colour=None):
        if self.text != text:
            self.piece.text = self.text = text
        if colour is not None and colour != self.colour:
            self.piece.colour = self.colour = colour


class Control(object):
    """Something the mouse can use. `read` is asked on every frame, so the window also follows the keys."""

    def __init__(self, panel, x, y, width, height):
        self.panel, self.x, self.y, self.width, self.height = panel, x, y, width, height
        panel.controls.append(self)

    def holds(self, x, y):
        return self.x <= x < self.x + self.width and self.y <= y < self.y + self.height

    def paint(self, hover):
        pass

    def press(self, x, y):
        pass

    def drag(self, x, y):
        pass

    def release(self):
        pass


class Title(Control):
    """The bar that moves its window."""

    def __init__(self, panel, width, height, text):
        Control.__init__(self, panel, 0, 0, width, height)
        self.box = Box(panel, 0, 0, width, height, 'title', 0.085)
        Label(panel, 18, height / 2.0, text, ACCENT, 'bold')

    def press(self, x, y):
        self.grip = x, y

    def drag(self, x, y):
        self.panel.move(self.panel.x + x - self.grip[0], self.panel.y + y - self.grip[1])


class Button(Control):
    def __init__(self, panel, x, y, width, text, action, read=None, height=38):
        Control.__init__(self, panel, x, y, width, height)
        self.box = Box(panel, x, y, width, height, 'control', 0.07)
        self.label = Label(panel, x + width / 2.0, y + height / 2.0, text, side='CENTER')
        self.action, self.read = action, read

    def paint(self, hover):
        if self.read is not None and self.read():
            self.box.paint('accent_hover' if hover else 'accent')
        else:
            self.box.paint('hover' if hover else 'control')

    def press(self, x, y):
        self.action()


class Row(Control):
    """A line of a list, with its texts at fixed places."""

    HEIGHT = 32

    def __init__(self, panel, x, y, width, texts, action, read):
        Control.__init__(self, panel, x, y, width, self.HEIGHT)
        self.box = Box(panel, x, y, width, self.HEIGHT - 2, 'title', 0.07)
        for place, text in texts:
            Label(panel, x + place, y + self.HEIGHT / 2.0 - 1, text)
        self.action, self.read = action, read

    def paint(self, hover):
        self.box.paint('accent' if self.read() else 'hover' if hover else 'title')

    def press(self, x, y):
        self.action()


class Slider(Control):
    """A name, its value as text, and a bar below them. action and read use 0 to 1."""

    HEIGHT = 58

    def __init__(self, panel, x, y, width, name, action, read, show, on_release=False):
        Control.__init__(self, panel, x, y, width, self.HEIGHT)
        Label(panel, x, y + 13, name, MUTED)
        self.value_label = Label(panel, x + width, y + 13, '', side='RIGHT')
        self.track = Box(panel, x, y + 38, width, 6, 'line', 0.075)
        self.fill = Box(panel, x, y + 38, 0, 6, 'accent', 0.07)
        self.knob = Box(panel, x, y + 30, 10, 22, 'knob', 0.065)
        self.action, self.read, self.text, self.on_release = action, read, show, on_release
        self.value, self.held = None, False
        self.show(read())

    def show(self, value):
        value = min(1.0, max(0.0, value))
        if value != self.value:
            self.value = value
            along = value * (self.width - 10)
            self.fill.move(self.x, self.fill.y, along, 6)
            self.knob.move(self.x + along, self.knob.y, 10, 22)
        self.value_label.set(self.text(value))

    def paint(self, hover):
        if not self.held:
            self.show(self.read())
        self.knob.paint('accent_hover' if hover else 'knob')

    def press(self, x, y):
        self.held = True
        self.drag(x, y)

    def drag(self, x, y):
        self.show((x - self.x - 5) / float(self.width - 10))
        if not self.on_release:
            self.action(self.value)

    def release(self):
        if self.held and self.on_release:
            self.action(self.value)
        self.held = False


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

    def tick(self, clip_x, clip_y, down):
        """Follow the cursor for one frame. A press counts where it starts, and that control keeps it until release."""
        x, y = self.screen.cursor(clip_x, clip_y)
        x, y = x - self.x, y - self.y
        over = None
        for control in self.controls:
            if control.holds(x, y):
                over = control
        pressed, self.was_down = down and not self.was_down, down
        if pressed:
            self.held = over
            if over is not None:
                over.press(x, y)
        elif down and self.held is not None:
            self.held.drag(x, y)
        elif not down:
            self._let_go()
        for control in self.controls:
            control.paint(control is self.held if self.held is not None else control is over)

    def under(self, clip_x, clip_y):
        x, y = self.screen.cursor(clip_x, clip_y)
        return 0 <= x - self.x < self.width and 0 <= y - self.y < self.height

    def _let_go(self):
        held, self.held = self.held, None
        if held is not None:
            held.release()

    def idle(self):
        """A frame without the mouse."""
        self._let_go()
        self.was_down = True
        for control in self.controls:
            control.paint(False)

    def close(self):
        for part in self.parts:
            GUI.delRoot(part.piece)
        self.parts, self.controls, self.held = [], [], None
