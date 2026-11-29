"""The tank's controls down the window's right edge, drawn as pixel art like the game's inventory: standalone white-outlined icons in a
column (the food can, sound, info), each with a count beside it where there is one, and at the bottom the purple rounded tank button with
a gold fish, with the seaweed and pearl counters in chunky digits to its left."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from . import sprites
from .pixelart import PIX

BUTTON = 52
DIGITS = 4  # screen pixels a cell of the counters' digits


class HudButton(QWidget):
    """An icon you can click. `boxed` is the purple rounded tank button; otherwise it is just the icon with its white edge, which swells a
    little under the pointer and glows while it is on."""

    clicked = Signal()

    def __init__(self, icon_name: str, tip: str, parent: QWidget, boxed: bool = False) -> None:
        super().__init__(parent)
        self.icon_name = icon_name
        self.boxed = boxed
        self._on = False
        self._hover = False
        self.setFixedSize(BUTTON, BUTTON)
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
        p.setRenderHint(QPainter.RenderHint.Antialiasing, self.boxed)
        c = BUTTON / 2
        if self.boxed:  # white edge, dark purple rim, purple face
            fill = QColor(138, 84, 196) if self._on else QColor(116, 66, 170)
            if self._hover:
                fill = fill.lighter(116)
            p.setPen(QPen(QColor(255, 255, 255), PIX))
            p.setBrush(QColor(52, 28, 92))
            p.drawRoundedRect(QRectF(2, 2, BUTTON - 4, BUTTON - 4), 9, 9)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fill)
            p.drawRoundedRect(QRectF(2 + PIX + 1, 2 + PIX + 1, BUTTON - 8 - 2 * PIX, BUTTON - 8 - 2 * PIX), 5, 5)
        elif self._on:  # a soft glow behind a switched-on icon
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 226, 120, 120))
            p.drawEllipse(QRectF(2, 2, BUTTON - 4, BUTTON - 4))
        pm = sprites.icon(self.icon_name, 4 if not self.boxed else PIX + 1)
        p.translate(c, c)
        if not self.boxed and self._hover:
            p.scale(1.12, 1.12)
        p.drawPixmap(-pm.width() // 2, -pm.height() // 2, pm)
        p.end()


class HudNumber(QWidget):
    """A count in chunky digits (beside an inventory icon). Never takes the mouse."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.value = -1
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.set_value(0)

    def set_value(self, n: int) -> None:
        if n == self.value:
            return
        self.value = n
        digits = sprites.text(str(n), DIGITS)
        self.setFixedSize(digits.width() + 2, digits.height() + 2)
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.drawPixmap(0, 0, sprites.text(str(self.value), DIGITS))
        p.end()


class HudCounter(QWidget):
    """A number in chunky digits with a gem or a pearl after it. Never takes the mouse."""

    def __init__(self, kind: str, tip: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.kind = kind  # "gem" | "pearl"
        self.value = -1
        self.setToolTip(tip)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.set_value(0)

    def set_value(self, n: int) -> None:
        if n == self.value:
            return
        self.value = n
        digits = sprites.text(str(n), DIGITS)
        self.setFixedSize(digits.width() + 6 + sprites.gem().width() + 2, max(digits.height(), sprites.gem().height()) + 2)
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        digits = sprites.text(str(self.value), DIGITS)
        icon = sprites.gem() if self.kind == "gem" else sprites.pearl(0)
        p.drawPixmap(0, (self.height() - digits.height()) // 2, digits)
        p.drawPixmap(digits.width() + 6, (self.height() - icon.height()) // 2, icon)
        p.end()
