# -*- coding: utf-8 -*-
"""Small windows drawn with the engine's own GUI pieces: boxes, labels, buttons and sliders.

Everything is placed in pixels of a 1440-line screen, from the top left of its window, and scaled to the real one.
The game is never asked for clicks: tick() gets the cursor and the button state on every frame.
Colours are the textures studio_art.py made, because the engine ignores the colour of a box."""

import BigWorld
import GUI
import Keys

LINES = 1440.0
FONT_SIZES = (17, 22, 33)
TEXT = (238.0, 232.0, 212.0, 255.0)  # the app's cream, muted, orange and gold
MUTED = (194.0, 187.0, 163.0, 255.0)
ACCENT = (255.0, 145.0, 61.0, 255.0)
GOLD = (240.0, 198.0, 108.0, 255.0)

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
        self.resize()
        self.place()

    def resize(self):
        self.piece.size = self.panel.screen.size(max(0.0, self.width), self.height)

    def place(self):
        self.piece.position = self.panel.point(self.x, self.y) + (self.depth,)

    def paint(self, colour):
        if self.colour != colour:
            self.colour = colour
            self.piece.textureName = 'gui/wotgim_studio/%s.dds' % colour


class Plate(object):
    """A box with a thin rim, as the app draws its buttons. The rim stays at least one screen pixel wide."""

    def __init__(self, panel, x, y, width, height, face, edge='edge', depth=0.07):
        self.line = line = max(1.0, 1.0 / panel.screen.scale)
        self.rim = Box(panel, x, y, width, height, edge, depth)
        self.face = Box(panel, x + line, y + line, width - 2 * line, height - 2 * line, face, depth - 0.002)

    def paint(self, face, edge='edge'):
        self.face.paint(face)
        self.rim.paint(edge)


class Label(object):
    """One line of text. `middle` is the height of its centre. side: 'LEFT', 'CENTER' or 'RIGHT' of x."""

    def __init__(self, panel, x, middle, text, colour=TEXT, style='text', side='LEFT', depth=0.05):
        self.piece = _prepare(GUI.Text(text), depth)
        self.piece.colour = self.colour = colour
        self.piece.verticalAnchor = GUI.Simple.eVAnchor.CENTER
        self.piece.horizontalAnchor = getattr(GUI.Simple.eHAnchor, side)
        self.panel, self.x, self.y, self.depth, self.text, self.style = panel, x, middle, depth, text, style
        self.resize()
        self.place()
        panel.add(self)

    def place(self):
        self.piece.position = self.panel.point(self.x, self.y) + (self.depth,)

    def resize(self):
        try:
            self.piece.font = self.panel.screen.font(self.style)
        except Exception:
            self.piece.font = 'verdana_medium.font'

    def set(self, text, colour=None):
        if self.text != text:
            self.piece.text = self.text = text
        if colour is not None and colour != self.colour:
            self.piece.colour = self.colour = colour


class Control(object):
    """Something the mouse can use. `read` is asked on every frame, so the window also follows the keys.
    `hint` is what the window says about it while the mouse is on it."""

    hint = ''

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
        Box(panel, 0, height - 2, width, 2, 'gold', 0.08)
        Box(panel, 16, height / 2.0 - 6, 12, 12, 'mark', 0.08)
        Label(panel, 36, height / 2.0, text, GOLD, 'bold')

    def press(self, x, y):
        self.grip = x, y

    def drag(self, x, y):
        self.panel.move(self.panel.x + x - self.grip[0], self.panel.y + y - self.grip[1])


class Button(Control):
    def __init__(self, panel, x, y, width, text, action, read=None, height=38):
        Control.__init__(self, panel, x, y, width, height)
        self.box = Plate(panel, x, y, width, height, 'control')
        self.label = Label(panel, x + width / 2.0, y + height / 2.0, text, side='CENTER')
        self.action, self.read = action, read

    def paint(self, hover):
        if self.read is not None and self.read():
            self.box.paint('accent_hover' if hover else 'accent', 'gold')
        else:
            self.box.paint('hover' if hover else 'control', 'gold' if hover else 'edge')

    def press(self, x, y):
        self.action()


class Compare(Button):
    def __init__(self, panel, x, y, width, compare):
        Button.__init__(self, panel, x, y, width, 'Compare', lambda: compare(True), lambda: panel.held is self)
        self.compare = compare
        self.hint = 'Hold to see the picture without Film or Look'

    def release(self):
        self.compare(False)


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


class Tab(Control):
    """The name of a page, underlined when it is the one that shows."""

    def __init__(self, panel, x, y, width, text, action, read, active):
        Control.__init__(self, panel, x, y, width, 42)
        self.active = active
        self.dot = Box(panel, x + width / 2 - 2, y + 32, 4, 4, 'back', 0.075)
        self.box = Box(panel, x, y + 39, width, 3, 'line', 0.075)
        self.label = Label(panel, x + width / 2.0, y + 19, text, MUTED, 'bold', 'CENTER')
        self.action, self.read = action, read

    def paint(self, hover):
        shown = self.read()
        self.dot.paint('fill' if self.active() else 'back')
        self.box.paint('fill' if shown else 'line')
        self.label.set(self.label.text, GOLD if shown else TEXT if hover else MUTED)

    def press(self, x, y):
        self.action()


class Switch(Control):
    """Something that is on or off: its name, and a switch at the end of the line."""

    HEIGHT = 40

    def __init__(self, panel, x, y, width, text, action, read):
        Control.__init__(self, panel, x, y, width, self.HEIGHT)
        self.label = Label(panel, x, y + self.HEIGHT / 2.0, text, MUTED)
        self.track = Plate(panel, x + width - 46, y + 9, 46, 22, 'slot', depth=0.075)
        self.knob = Box(panel, x + width - 43, y + 12, 16, 16, 'knob', 0.065)
        self.action, self.read = action, read

    def paint(self, hover):
        on = bool(self.read())
        face = ('accent_hover' if hover else 'accent') if on else 'slot'
        self.track.paint(face, 'gold' if hover or on else 'edge')
        self.label.set(self.label.text, TEXT if hover or on else MUTED)
        place = self.x + self.width - (19 if on else 43)
        if self.knob.x != place:
            self.knob.move(place, self.knob.y, 16, 16)

    def press(self, x, y):
        self.action()


class Slider(Control):
    """A name, a bar and the value as text, on one line. A wide one has the bar on its own line below.
    action and read use 0 to 1."""

    HEIGHT, WIDE = 40, 58
    NAME, VALUE = 206, 86  # what the texts need left and right of the bar

    def __init__(self, panel, x, y, width, name, action, read, show, on_release=False, wide=False, default_value=0.5):
        Control.__init__(self, panel, x, y, width, self.WIDE if wide else self.HEIGHT)
        self.bar, self.long = (x, width) if wide else (x + self.NAME, width - self.NAME - self.VALUE)
        text, middle = y + (13 if wide else 20), y + (41 if wide else 20)
        self.label = Label(panel, x, text, name, MUTED)
        self.value_label = Label(panel, x + width, text, '', side='RIGHT')
        self.track = Plate(panel, self.bar, middle - 4, self.long, 8, 'slot', depth=0.075)
        self.fill = Box(panel, self.bar, middle - 3, 0, 6, 'fill', 0.07)
        self.knob = Box(panel, self.bar, middle - 10, 10, 20, 'knob', 0.065)
        self.action, self.read, self.text, self.on_release = action, read, show, on_release
        self.default_value = default_value
        self.value, self.held = None, False
        self.show(read())

    def show(self, value):
        value = min(1.0, max(0.0, value))
        if value != self.value:
            self.value = value
            along = value * (self.long - 10)
            self.fill.move(self.bar, self.fill.y, along, 6)
            self.knob.move(self.bar + along, self.knob.y, 10, 20)
        self.value_label.set(self.text(value), GOLD if self.held else TEXT)

    def paint(self, hover):
        if not self.held:
            self.show(self.read())
        self.knob.paint('accent_hover' if hover else 'knob')
        self.label.set(self.label.text, TEXT if hover else MUTED)

    def press(self, x, y):
        self.grab_x, self.grab_value = x, self.read()
        self.held = self.bar - 8 <= x < self.bar + self.long + 8  # its name and its value are no part of the bar
        self.drag(x, y)

    def drag(self, x, y):
        if self.held:
            if BigWorld.isKeyDown(Keys.KEY_LSHIFT) or BigWorld.isKeyDown(Keys.KEY_RSHIFT):
                value = self.grab_value + 0.25 * (x - self.grab_x) / (self.long - 10)
            else:
                value = (x - self.bar - 5) / float(self.long - 10)
            self.show(round(value, 4))
            if self.panel.backdrop is not None:
                self.panel.backdrop.paint('back_drag')
            if not self.on_release:
                self.action(self.value)

    def release(self):
        if self.held and self.on_release:
            self.action(self.value)
        self.held = False
        if self.panel.backdrop is not None:
            self.panel.backdrop.paint('back')


class Panel(object):
    """One window."""

    def __init__(self, resolution, x=0.0, y=0.0, width=0.0, height=0.0):
        self.screen = Screen(resolution[0], resolution[1])
        self.x, self.y, self.width, self.height = x, y, width, height
        self.backdrop, self.was_right = None, False
        self.parts, self.controls = [], []
        self.held, self.was_down, self.visible = None, True, True  # a button already down is not a press
        self.hint, self.hint_text = None, ''  # a label for the hints, and what it says without one

    def add(self, part):
        GUI.addRoot(part.piece)
        self.parts.append(part)

    def point(self, x, y):
        return self.screen.point(self.x + x, self.y + y)

    def resize(self, resolution):
        self.screen = Screen(resolution[0], resolution[1])
        for part in self.parts:
            part.resize()
        self.move(self.x, self.y)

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
        right = BigWorld.isKeyDown(Keys.KEY_RIGHTMOUSE)
        if right and not self.was_right and not down and self.held is None and isinstance(over, Slider):
            over.action(over.default_value)
        self.was_right = right
        pressed, self.was_down = down and not self.was_down, down
        if pressed:
            self.held = over
            if over is not None:
                over.press(x, y)
        elif down and self.held is not None:
            self.held.drag(x, y)
        elif not down:
            self._let_go()
        used = over if self.held is None else self.held
        for control in self.controls:
            control.paint(control is used)
        if self.hint is not None:
            self.hint.set(getattr(used, 'hint', '') or self.hint_text)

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
        self.was_down = self.was_right = True
        for control in self.controls:
            control.paint(False)
        if self.hint is not None:
            self.hint.set(self.hint_text)

    def close(self):
        if isinstance(self.held, Compare):
            self._let_go()
        for part in self.parts:
            GUI.delRoot(part.piece)
        self.parts, self.controls, self.held, self.hint = [], [], None, None
