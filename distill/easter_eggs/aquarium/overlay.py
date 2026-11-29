"""The water: a transparent widget laid over the whole window. It paints the tank and the squid's shop (his hole, the lifted square, his arms and
wares) and takes no mouse events at all (WA_TransparentForMouseEvents), so every click lands on Distill underneath; the controller decides
which clicks are for the tank. Only the rectangles where things moved are repainted each frame, because everything under a see-through
widget has to be repainted with it."""
from __future__ import annotations

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import QWidget

from . import art
from .tank import Hit, Tank

FULL_REFRESH_S = 5.0  # a whole repaint now and then, in case a drawing ever strays outside the box that was reckoned for it


class AquariumOverlay(QWidget):
    def __init__(self, tank: Tank, parent: QWidget) -> None:
        super().__init__(parent)
        self.tank = tank
        self.hover: Hit | None = None
        self.hint = False
        self.tile: QPixmap | None = None  # a picture of the square of the window the squid is under (the window gives it)
        self.event_hook = None  # called with each event's kind as the frame takes them (the controller plays sounds from it)
        self.toast = ""
        self.toast_age = 1.0
        self.toast_life = 1.0
        self._prev: list[QRect] = []
        self._since_full = 0.0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def show_toast(self, text: str, seconds: float = 7.0) -> None:
        self.toast, self.toast_age, self.toast_life = text, 0.0, seconds
        self.update()

    def advance(self, dt: float) -> None:
        """One frame's worth of bookkeeping, then ask for repainting of just the places that changed."""
        if self.event_hook is not None:
            for ev in self.tank.events:
                self.event_hook(ev[0])
        self.tank.events.clear()
        if self.toast_age < self.toast_life:
            self.toast_age += dt

        rects = [QRect(x, y, w, h) for x, y, w, h in self.tank.dirty_boxes()]
        for pt in self.tank.particles.items:
            rects.append(QRect(int(pt.x) - 70, int(pt.y) - 50, 140, 100))
        if self.hover is not None and self.hover.kind == "item" and self.tank.pointer is not None:  # the tooltip follows the pointer
            px, py = self.tank.pointer
            rects.append(QRect(int(px) - 10, int(py) - 10, 320, 260))
        if self.toast_age < self.toast_life:
            rects.append(QRect(0, 14, self.width(), 54))
        self._since_full += dt
        if self._since_full >= FULL_REFRESH_S:
            self._since_full = 0.0
            self.update()
        else:
            for r in self._prev + rects:  # where things were as well as where they are, or they would leave a trail
                self.update(r)
        self._prev = rects

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        tank, w, h = self.tank, float(self.width()), float(self.height())
        art.paint_snow(p, tank)
        for s in tank.stalks:
            art.paint_stalk(p, tank, s, self.hover)
        art.paint_hole(p, tank)  # his hole, with him in it...
        for arm in tank.squid.arms.values():  # ...his arms coming out from behind the square...
            art.paint_arm(p, arm)
        if tank.squid.state in ("open", "closing"):
            art.paint_arm(p, tank.squid.grab, tip_pad=True)
        art.paint_tile(p, tank, self.tile)  # ...the square over the hole, lifted and tipped...
        art.paint_items(p, tank, self.hover)  # ...and the wares on the arms' ends
        for c in tank.crabs:
            art.paint_crab(p, tank, c)
        for f in sorted(tank.fish, key=lambda f: f.y):
            art.paint_fish(p, tank, f)
        for pl in tank.pellets:
            art.paint_pellet(p, pl)
        for c in tank.coins:
            art.paint_pearl(p, tank, c, self.hover)
        for pt in tank.particles.items:
            art.paint_particle(p, pt)
        art.paint_tooltip(p, tank, self.hover, w, h)
        if self.toast_age < self.toast_life:
            art.paint_toast(p, w, self.toast, self.toast_age, self.toast_life)
        p.end()
