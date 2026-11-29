"""The pushpin, drawn once: the tools' pin button (All Tools) and the Recomps page's bookmark both use it, so they always look alike.
Pinned it points straight down and is filled; not pinned it is an outline, tilted sideways. `pinmath` says what it looks like part of
the way between the two (being pinned, or pulled out), and `paint_pin` draws any of those moments."""
from __future__ import annotations

import time

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from . import motion
from .pinmath import Pose, progress, pose as pose_at, settled


def paint_pin(p: QPainter, cx: float, cy: float, colour: QColor, pinned: bool, scale: float = 1.0, pose: Pose | None = None) -> None:
    """Draw the pin centred on (cx, cy). `pose` draws a moment of it being put in or pulled out instead of the settled look for `pinned`.
    The painter's own state is left as it was."""
    pose = pose or settled(pinned)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    if pose.ring > 0.0:  # the ripple where the needle went in: a flat ring that spreads and fades, under the pin
        ring = QColor(colour)
        ring.setAlpha(int(170 * (1.0 - pose.ring)))
        p.setPen(QPen(ring, 1.2 * scale))
        p.setBrush(Qt.BrushStyle.NoBrush)
        reach = (2.5 + 9.0 * pose.ring) * scale
        p.drawEllipse(QPointF(cx, cy + 7.5 * scale), reach, reach * 0.42)
    p.translate(cx, cy - pose.lift * scale)
    p.scale(scale * pose.scale, scale * pose.scale)
    p.rotate(pose.tilt)
    p.setPen(QPen(colour, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    if pose.fill > 0.0:
        solid = QColor(colour)
        solid.setAlpha(int(colour.alpha() * min(1.0, pose.fill)))
        p.setBrush(solid)
    else:
        p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(-3.2, -8.0, 6.4, 8.0), 1.6, 1.6)  # the head
    p.drawLine(QPointF(-5.0, 0.0), QPointF(5.0, 0.0))  # the collar
    p.drawLine(QPointF(0.0, 0.0), QPointF(0.0, 7.5))  # the needle
    p.restore()


def pin_icon(colour: QColor | str, pinned: bool, px: int = 20, pose: Pose | None = None, canvas: int = 0) -> QIcon:
    """The pin as an icon, `px` points tall at rest, on a square `canvas` points wide (room to rise above its place and spread a
    ripple while it moves; defaults to `px`). Drawn at twice the size, so it stays sharp on a high-density screen."""
    side = canvas or px
    pm = QPixmap(side * 2, side * 2)
    pm.setDevicePixelRatio(2)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    paint_pin(p, side / 2, side / 2, QColor(colour), pinned, px / 18, pose)
    p.end()
    return QIcon(pm)


class PinMotion(QObject):
    """Plays the pin's motion for one control, the same way wherever a pin is: call `play(True)` when it is pinned and `play(False)` when it
    is taken out; while it moves, `pose()` says what to draw (None = draw it settled) and `changed` is sent for every frame. With
    animations turned off in Settings, `play` does nothing and the control simply changes."""

    changed = Signal()

    def __init__(self, owner: QWidget) -> None:
        super().__init__(owner)
        self._owner = owner
        self._started = 0.0
        self._landing = True
        self._moving = False
        self._timer = motion.frame_timer(owner)
        self._timer.timeout.connect(self._tick)

    def play(self, landing: bool) -> None:
        if not motion.on():
            return
        self._started, self._landing, self._moving = time.monotonic(), landing, True
        if not self._timer.isActive():
            self._timer.start(motion.frame_ms(self._owner))
        self.changed.emit()

    def pose(self) -> Pose | None:
        if not self._moving:
            return None
        m = progress((time.monotonic() - self._started) * 1000.0, self._landing)
        return None if m is None else pose_at(m, self._landing)

    def _tick(self) -> None:
        if self.pose() is None:
            self._moving = False
            self._timer.stop()
        self.changed.emit()  # (once more when it ends, which draws it settled)
