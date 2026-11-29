"""The two small round buttons in the window's bottom-right corner: show / hide the aquarium, and Interact mode (click the water to feed)."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

SIZE = 22


class GlyphButton(QWidget):
    """A discreet round toggle: faint until the pointer is over it, brighter while switched on. Drawn, not an image."""

    clicked = Signal()

    def __init__(self, kind: str, tip: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.kind = kind  # "fish" or "drop"
        self._on = False
        self._hover = False
        self.setFixedSize(SIZE, SIZE)
        self.setToolTip(tip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def setChecked(self, on: bool) -> None:
        if on != self._on:
            self._on = on
            self.update()

    def isChecked(self) -> bool:
        return self._on

    def enterEvent(self, _e) -> None:
        self._hover = True
        self.update()

    def leaveEvent(self, _e) -> None:
        self._hover = False
        self.update()

    def mouseReleaseEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setOpacity(1.0 if self._hover else (0.8 if self._on else 0.5))
        p.setPen(QPen(QColor(150, 215, 255, 200 if self._on else 120), 1.2))
        p.setBrush(QColor(20, 60, 100, 200 if self._on else 130))
        p.drawEllipse(QRectF(1, 1, SIZE - 2, SIZE - 2))
        p.translate(SIZE / 2, SIZE / 2)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(235, 248, 255, 245))
        if self.kind == "fish":
            p.drawEllipse(QPointF(-1.5, 0), 5.0, 3.2)
            tail = QPainterPath(QPointF(3, 0))
            tail.lineTo(7, -3.4)
            tail.lineTo(7, 3.4)
            tail.closeSubpath()
            p.drawPath(tail)
            p.setBrush(QColor(20, 60, 100, 255))
            p.drawEllipse(QPointF(-3.4, -0.6), 0.8, 0.8)
        else:  # a drop of food
            drop = QPainterPath(QPointF(0, -6))
            drop.cubicTo(5.5, 0, 5, 5.5, 0, 5.5)
            drop.cubicTo(-5, 5.5, -5.5, 0, 0, -6)
            p.drawPath(drop)
        p.end()
