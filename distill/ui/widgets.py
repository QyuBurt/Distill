"""Reusable widgets: cards, path rows, navigation, tables."""
from __future__ import annotations

import math
import sys
import time
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPointF, QRect, QRectF, QSize, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QGradient, QIcon, QImage, QKeyEvent, QLinearGradient, QMouseEvent, QPainter, QPainterPath, QPen, QPolygonF,
                           QFontMetrics, QFontMetricsF, QKeySequence, QPixmap, QShortcut, QWheelEvent)
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QCheckBox, QFileDialog, QFrame, QGraphicsOpacityEffect, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QRadioButton, QSizePolicy,
    QScrollArea, QStackedLayout, QStackedWidget, QStyledItemDelegate, QTableView, QToolButton, QToolTip, QTreeWidget,
    QVBoxLayout, QWidget,
)

from .. import ripplemath, segments
from ..constants import APP_DIR
from ..system import resolve_tool_path
from . import fillmath, framemath, icons, motion
from .icon import app_icon_pixmap
from .theme import AlignL, AlignR, AlignV, T


# --- Small building blocks ------------------------------------------------------------------------
class StatusLabel(QLabel):
    """A label for messages that change now and then: each new message fades up instead of blinking in. One that is
    rewritten faster than every 0.4 s (a ticking counter) just updates, so it doesn't flicker (see motion.swap_text)."""

    def setText(self, text: str) -> None:  # noqa: N802 - Qt's name
        motion.swap_text(self, text)


DETAIL_WIDTH = 1060  # a detail page (a game, a recomp, an emulator) is never wider than this: long lines are hard to read


def detail_shell(view: QWidget) -> QVBoxLayout:
    """The frame every detail page is built in, so they all look and behave the same: the page's column, centred at DETAIL_WIDTH at
    most however wide the window is. There is no back button: a detail page floats on the blurred list as a card (see ModalStack),
    and clicking outside the card, or Esc, closes it. Returns the column's layout, to fill."""
    shell = QVBoxLayout(view)
    shell.setContentsMargins(0, 0, 0, 0)
    shell.setSpacing(12)
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.addStretch(1)
    page = QWidget()
    page.setMaximumWidth(DETAIL_WIDTH)
    row.addWidget(page, 1000)
    row.addStretch(1)
    shell.addLayout(row, 1)
    lay = QVBoxLayout(page)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(14)
    return lay


SETTINGS_WIDTH = 960  # a settings page is never wider than this (the same column as every tool page: nav.FORM_COLUMN_WIDTH): rows stretched across a full-screen window are hard to read


def centered(content: QWidget, max_width: int = SETTINGS_WIDTH) -> QWidget:
    """`content` in a column at most `max_width` wide, centred however wide the window is (like a page on a website). Put the returned
    widget where `content` would have gone; it is always exactly as wide as the room it is given, never wider, so nothing runs off the side."""
    host = QWidget()
    host.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    row = QHBoxLayout(host)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(0)
    row.addStretch(1)
    content.setMaximumWidth(max_width)
    row.addWidget(content, 1000)
    row.addStretch(1)
    return host


def hint(text: str, tip: str = "", live: bool = False) -> QLabel:
    """A small, dimmed note. Keep `text` to a sentence; the full detail can go in `tip` (shown on hover).
    live=True is for a status line whose message changes as things happen (see StatusLabel)."""
    label = StatusLabel(text) if live else QLabel(text)
    label.setObjectName("hint")
    if tip and tip != text:
        label.setToolTip(tip)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
    return label


def fit_columns(tree: QTreeWidget, flex: int, flex_min: int = 160) -> None:
    """Make every column of a tree draggable. Qt cannot drag the edge of a column that stretches, so no column
    stretches: `flex` instead takes up the slack (and follows the window), never narrower than `flex_min`, until
    the person drags a column edge themselves, after which the widths stay as they set them. The last column
    fills what is left so there is never an empty gap on the right."""
    from PySide6.QtCore import QObject
    from PySide6.QtWidgets import QApplication, QHeaderView

    hdr = tree.header()
    hdr.setStretchLastSection(True)
    for col in range(tree.columnCount()):
        hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
    hdr.setMinimumSectionSize(40)
    state = {"auto": True, "busy": False}
    tree._fit_state = state

    def refit() -> None:
        if not state["auto"] or state["busy"]:
            return
        state["busy"] = True
        used = sum(tree.columnWidth(c) for c in range(tree.columnCount()) if c != flex)
        tree.setColumnWidth(flex, max(flex_min, tree.viewport().width() - used))
        state["busy"] = False

    def resized(*_args) -> None:
        # Only a drag with the mouse button down counts. Qt also resizes sections by itself (the last one stretching, rows being
        # added), and treating that as a drag switched the fitting off before the table was ever shown, leaving Core squeezed.
        if not state["busy"] and QApplication.mouseButtons() & Qt.MouseButton.LeftButton:
            state["auto"] = False  # the person dragged a column: keep their widths from now on

    class _Watch(QObject):
        def eventFilter(self, obj, event) -> bool:
            if event.type() == QEvent.Type.Resize:
                refit()
            return False

    hdr.sectionResized.connect(resized)
    watcher = _Watch(tree)
    tree.viewport().installEventFilter(watcher)
    tree._fit_watch = watcher  # keep it alive with the tree
    QTimer.singleShot(0, refit)


def paint_placeholder(view: QWidget, text: str, icon_name: str = "") -> None:
    """The empty state of a list: an optional line icon, the first line of `text` as a headline and the rest as a dimmed
    description, all centred. Call from a view's paintEvent, after the normal painting."""
    painter = QPainter(view.viewport())
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    area = view.viewport().rect().adjusted(28, 0, -28, 0)
    head, _sep, body = text.partition("\n")
    if not body:  # a single line is a description, not a headline
        head, body = "", head
    body = " ".join(body.split())
    wrap = int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop) | int(Qt.TextFlag.TextWordWrap)
    head_font = QFont(view.font())
    head_font.setWeight(QFont.Weight.DemiBold)
    head_font.setPointSizeF(max(10.5, head_font.pointSizeF()))
    body_font = QFont(view.font())
    head_h = QFontMetrics(head_font).boundingRect(area, wrap, head).height() if head else 0
    body_h = QFontMetrics(body_font).boundingRect(area, wrap, body).height() if body else 0
    glyph = icons.pixmap(icon_name, T.ctl_edge, 40) if icon_name in icons.PATHS else None
    gap, icon_h = 10, 40
    total = (icon_h + gap if glyph else 0) + (head_h + 4 if head else 0) + body_h
    y = area.top() + max(0, (area.height() - total) // 2)
    if glyph is not None:
        painter.drawPixmap(area.center().x() - icon_h // 2, y, glyph)
        y += icon_h + gap
    if head:
        painter.setFont(head_font)
        painter.setPen(T.fg)
        painter.drawText(QRect(area.left(), y, area.width(), head_h), wrap, head)
        y += head_h + 4
    if body:
        painter.setFont(body_font)
        painter.setPen(T.fg3)
        painter.drawText(QRect(area.left(), y, area.width(), body_h), wrap, body)
    painter.end()


def _mix(a: QColor, b: QColor, t: float) -> QColor:
    t = min(max(t, 0.0), 1.0)
    return QColor(round(a.red() + (b.red() - a.red()) * t), round(a.green() + (b.green() - a.green()) * t),
                  round(a.blue() + (b.blue() - a.blue()) * t))


def paint_switch(p: QPainter, x: float, y: float, w: int, h: int, pos: float, enabled: bool, checked: bool, focus: bool = False) -> None:
    """The app's sliding switch with its top-left at (x, y): `pos` 0 = knob left (off) .. 1 = knob right (on). `focus` draws the keyboard
    focus ring on the track's edge. SwitchToggle and ToggleCheckBox both paint with this, so they can never drift apart."""
    p.save()
    p.translate(x, y)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    track = QRectF(0.5, 0.5, w - 1, h - 1)
    grad = QLinearGradient(track.left(), 0, track.right(), 0)
    for stop, col in zip((0.0, 0.5, 1.0), T.grad):
        grad.setColorAt(stop, col if enabled else T.select)
    if focus and enabled:
        p.setPen(QPen(QColor(255, 255, 255, 200) if checked else T.accent_text, 1.5))
    else:
        p.setPen(QPen(Qt.PenStyle.NoPen) if checked else QPen(T.border, 1))
    p.setBrush(grad if pos > 0.5 else T.select)
    p.drawRoundedRect(track, h / 2, h / 2)
    d = h - 8
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#ffffff") if pos > 0.5 and enabled else T.fg2)
    p.drawEllipse(QRectF(4 + pos * (w - 8 - d), 4, d, d))
    p.restore()


class _KeyFocus:
    """For a custom-painted control: remembers whether focus arrived from the keyboard (Tab, Shift+Tab, a shortcut), so
    the focus ring shows for keyboard users and does not linger after a mouse click."""

    _kb_focus = False

    def focusInEvent(self, event) -> None:
        self._kb_focus = event.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
                                            Qt.FocusReason.ShortcutFocusReason)
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:
        self._kb_focus = False
        super().focusOutEvent(event)
        self.update()

    def _draw_focus(self, p: QPainter, rect: QRectF, radius: float, gap: float = 2.5) -> None:
        """A thin accent ring `gap` pixels outside `rect`, only while the keyboard has focus here."""
        if self._kb_focus and self.hasFocus():
            p.save()
            p.setPen(QPen(T.accent, 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(rect.adjusted(-gap, -gap, gap, gap), radius + gap, radius + gap)
            p.restore()


class _TogglePaint(_KeyFocus):
    """What AnimCheckBox and AnimRadio share: an eased 0..1 'checked' value, and a little scale pulse. Checking
    bounces up past full size and settles; unchecking shrinks and springs back. Both are skipped (the change is
    instant) when motion is reduced or the control is not on screen."""

    DURATION = 260
    PAD = 2  # room around the box: its bounce overshoots by ~1.4px and the focus ring sits just outside it

    def _anim_setup(self) -> None:
        self._t = 1.0 if self.isChecked() else 0.0  # how checked it looks, 0..1
        self._u = 1.0  # progress of the current bounce, 0..1 (1 = at rest)
        self._kind = 0  # +1 checking, -1 unchecking
        self._from = self._to = self._t
        self._anim = QVariantAnimation(self, duration=self.DURATION)
        self._anim.valueChanged.connect(self._frame)
        self.toggled.connect(self._changed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def _changed(self, on: bool) -> None:
        self._anim.stop()
        self._from, self._to, self._kind = self._t, (1.0 if on else 0.0), (1 if on else -1)
        if not motion.on() or not self.isVisible():
            self._t, self._u = self._to, 1.0
            self.update()
            return
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.start()

    def _frame(self, value) -> None:
        u = float(value)
        eased = 1 - (1 - u) ** 3
        self._t = self._from + (self._to - self._from) * eased
        self._u = u
        self.update()

    def _scale(self) -> float:
        if self._u >= 1.0 or not self._kind:
            return 1.0
        wave = math.sin(math.pi * self._u)
        return 1.0 + 0.20 * wave * (1 - 0.4 * self._u) if self._kind > 0 else 1.0 - 0.16 * wave

    def hitButton(self, pos) -> bool:  # the whole row is the target, label included
        return self.rect().contains(pos)

    def _draw_text(self, p: QPainter, x: float) -> None:
        text = self.text()
        if not text:
            return
        p.setFont(self.font())
        p.setPen(T.fg if self.isEnabled() else T.disabled_fg)
        avail = max(self.width() - x - 2, 10)
        p.drawText(QRectF(x, 0, avail, self.height()), AlignL | AlignV,
                   p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(avail)))

    def _text_x(self) -> float:
        return self.PAD + self.BOX + 9

    def _size(self, minimum: bool) -> QSize:
        fm = self.fontMetrics()
        height = max(self.BOX + 7, fm.height() + 6)
        if not self.text():
            return QSize(self.BOX + 2 * self.PAD, height)
        text_w = 36 if minimum else fm.horizontalAdvance(self.text()) + 2
        return QSize(int(self._text_x()) + text_w, height)

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)


class AnimCheckBox(_TogglePaint, QCheckBox):
    """A checkbox that bounces when ticked and shrinks and springs back when cleared."""

    BOX = 17

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self._anim_setup()

    def sizeHint(self) -> QSize:
        return self._size(False)

    def minimumSizeHint(self) -> QSize:
        return self._size(True)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        enabled, t = self.isEnabled(), self._t
        box = QRectF(float(self.PAD), (self.height() - self.BOX) / 2, self.BOX, self.BOX)
        p.save()
        p.translate(box.center())
        s = self._scale()
        p.scale(s, s)
        p.translate(-box.center())
        on_fill = T.ctl_on if enabled else T.ctl_on_off
        off_edge = T.accent if (self.underMouse() and enabled) else (T.ctl_edge if enabled else T.ctl_edge_off)
        p.setPen(QPen(_mix(off_edge, on_fill, t), 1))
        p.setBrush(_mix(T.input if enabled else T.ctl_off_fill, on_fill, t))
        p.drawRoundedRect(box, 5, 5)
        if t > 0.02:  # the tick draws itself in as it fills
            pts = [QPointF(box.left() + box.width() * x, box.top() + box.height() * y)
                   for x, y in ((0.24, 0.52), (0.44, 0.72), (0.78, 0.31))]
            seg = [math.hypot(b.x() - a.x(), b.y() - a.y()) for a, b in zip(pts, pts[1:])]
            reach = min(t * 1.15, 1.0) * sum(seg)
            path = QPainterPath(pts[0])
            for a, b, length in zip(pts, pts[1:], seg):
                if reach <= 0:
                    break
                f = min(reach / length, 1.0)
                path.lineTo(QPointF(a.x() + (b.x() - a.x()) * f, a.y() + (b.y() - a.y()) * f))
                reach -= length
            p.setPen(QPen(T.accent_fg, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
        p.restore()
        self._draw_focus(p, box, 5, gap=1.5)  # snug: the widget only has 2px to spare
        self._draw_text(p, self._text_x())


class _ElidedLabel(QLabel):
    """One line of text that is cut short in the middle (an ellipsis) instead of making its row wider; the whole text is its tooltip."""

    def __init__(self):
        super().__init__()
        self._full, self._quiet = "", True
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def set_full(self, text: str, quiet: bool) -> None:
        self._full, self._quiet = text, quiet
        self.setToolTip(text)
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(self.fontMetrics().horizontalAdvance(self._full) + 4, self.fontMetrics().height() + 4)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setPen(T.fg2 if self._quiet else T.warn)
        p.drawText(self.rect(), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                   self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideMiddle, self.width()))


class FolderStrip(QWidget):
    """Where a page keeps things (the Emulators folder, the Recomps folder), as one quiet line: a folder mark, the name, the path cut short
    in the middle, and the buttons at the right. Once the folder is set it is a line of muted text and nothing more; until then the line
    says so in the warning colour. It takes the place of a big card with an input in it, and has the same setText() / text(), so the
    code that fills in or reads the path is unchanged."""

    def __init__(self, label: str, placeholder: str, tip: str, buttons: QWidget):
        super().__init__()
        self._text, self._placeholder = "", placeholder
        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 0, 0, 0)
        lay.setSpacing(8)
        self._mark = QLabel()
        self._mark.setFixedSize(16, 16)
        self._mark.setProperty("bare", True)
        T.bind(self._mark, lambda: self._mark.setPixmap(icons.pixmap("folder", T.fg3, 16)))
        caption = QLabel(label)
        caption.setObjectName("muted")
        self._path = _ElidedLabel()
        lay.addWidget(self._mark)
        lay.addWidget(caption)
        lay.addWidget(self._path, 1)
        lay.addWidget(buttons)
        self.setToolTip(tip)
        self.setMinimumHeight(32)
        self._show()

    def _show(self) -> None:
        self._path.set_full(self._text or self._placeholder, bool(self._text))

    def setText(self, text: str) -> None:
        self._text = text or ""
        self._show()

    def text(self) -> str:
        return self._text


class ToggleCheckBox(AnimCheckBox):
    """A checkbox that looks like the app's sliding switch, for a page's options: the words on the left (wrapping, with an optional dimmed
    `detail` line under them) and the switch at the right edge, as in the Settings rows. `leading=True` puts the switch before the words
    and keeps the control only as wide as its words, for one that sits in a row with other controls. It is still a checkbox to the rest of
    the program (isChecked, setChecked, toggled, setEnabled ...), so saved settings and the code that reads it are unchanged."""

    SW_W, SW_H, GAP = 44, 24, 12

    def __init__(self, text: str = "", parent: QWidget | None = None, *, detail: str = "", leading: bool = False):
        super().__init__("", parent)
        self._leading = leading
        self._title, self._detail = QLabel(), QLabel()
        lay = QHBoxLayout(self)
        room = self.SW_W + self.GAP
        lay.setContentsMargins(room if leading else 0, 5, 0 if leading else room, 5)
        words = QVBoxLayout()
        words.setSpacing(2)
        for label in (self._title, self._detail):
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)  # a click on the words is a click on the row
            words.addWidget(label)
        self._detail.setObjectName("hint")
        words.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(words, 1)
        self.setSizePolicy(QSizePolicy.Policy.Preferred if leading else QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.setText(text)
        self.setDetail(detail)
        T.bind(self, self._restyle)

    # ---- the words ------------------------------------------------------------------------------------------------
    def setText(self, text: str) -> None:
        QCheckBox.setText(self, text)  # (kept for anything that asks the checkbox itself, such as accessibility)
        self._title.setText(text)
        self._title.setVisible(bool(text))
        self.updateGeometry()

    def text(self) -> str:
        return self._title.text()

    def setDetail(self, text: str) -> None:
        self._detail.setText(text)
        self._detail.setVisible(bool(text))
        self._restyle()
        self.updateGeometry()

    def _restyle(self) -> None:
        weight = 600 if self._detail.text() else 400  # a row with a note under it has a title, as a Settings row does
        colour = T.fg if self.isEnabled() else T.disabled_fg
        self._title.setStyleSheet(f"color: {colour.name()}; font-weight: {weight}; background: transparent;")

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.EnabledChange:
            self._restyle()
        super().changeEvent(event)

    # ---- size and painting ----------------------------------------------------------------------------------------
    def _lay_hint(self, minimum: bool) -> QSize:
        lay = self.layout()
        size = lay.minimumSize() if minimum else lay.sizeHint()
        return QSize(size.width(), max(size.height(), self.SW_H + 10))

    def sizeHint(self) -> QSize:
        return self._lay_hint(False)

    def minimumSizeHint(self) -> QSize:
        return self._lay_hint(True)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return max(self.layout().heightForWidth(width), self.SW_H + 10)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        x = 0 if self._leading else self.width() - self.SW_W
        if self.underMouse() and self.isEnabled():  # a soft wash behind the row, so it reads as one thing to click
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            wash = QColor(T.accent)
            wash.setAlpha(14)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(wash)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(-4, 0, 4, 0), 8, 8)
        paint_switch(p, x, (self.height() - self.SW_H) / 2, self.SW_W, self.SW_H, self._t, self.isEnabled(), self.isChecked(),
                     self._kb_focus and self.hasFocus())


class AnimRadio(_TogglePaint, QRadioButton):
    """A radio button whose dot pops in with a bounce and shrinks away when another is chosen."""

    BOX = 17

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self._anim_setup()

    def sizeHint(self) -> QSize:
        return self._size(False)

    def minimumSizeHint(self) -> QSize:
        return self._size(True)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        enabled, t = self.isEnabled(), self._t
        ring = QRectF(float(self.PAD), (self.height() - self.BOX) / 2, self.BOX, self.BOX)
        edge_off = T.accent if (self.underMouse() and enabled) else (T.ctl_edge if enabled else T.ctl_edge_off)
        p.setPen(QPen(_mix(edge_off, T.accent if enabled else T.ctl_on_off, t), 1))
        p.setBrush(T.input if enabled else T.ctl_off_fill)
        p.drawEllipse(ring)
        radius = self.BOX * 0.25 * t * self._scale()  # the dot grows with the check and bounces with the pulse
        if radius > 0.3:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(T.accent if enabled else T.ctl_on_off)
            p.drawEllipse(ring.center(), radius, radius)
        self._draw_focus(p, ring, self.BOX / 2, gap=1.5)
        self._draw_text(p, self._text_x())


class Banner(QFrame):
    """A slim message strip under the page header. It stands in for pop-ups that only need acknowledging: it fades
    on its own, can carry one action button, and never takes the keyboard."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("banner")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 8, 8, 8)
        lay.setSpacing(10)
        self._icon = QLabel()
        self._text = QLabel()
        self._text.setWordWrap(True)
        self._text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._action = QPushButton()
        self._action.setFlat(True)
        self._action.setCursor(Qt.CursorShape.PointingHandCursor)
        self._action.clicked.connect(self._run_action)
        self._close = QToolButton()
        self._close.setText("\u2715")
        self._close.setAutoRaise(True)
        self._close.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close.setToolTip("Dismiss")
        self._close.clicked.connect(self._dismiss)
        lay.addWidget(self._icon)
        lay.addWidget(self._text, 1)
        lay.addWidget(self._action)
        lay.addWidget(self._close)
        self._callback = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._dismiss)
        self.hide()

    def _dismiss(self) -> None:
        motion.slide(self, False)

    def show_message(self, text: str, level: str = "info", ms: int = 9000, action: tuple | None = None) -> None:
        """level: "info", "ok", "warn" or "bad". `ms`: how long it stays (0 = until dismissed). `action`: (label,
        callable) for one button."""
        def colour_now():  # looked up again when the theme changes
            return {"ok": T.ok, "warn": T.warn, "bad": T.bad}.get(level, T.accent)

        self._icon.setText({"ok": "\u2713", "warn": "\u26a0", "bad": "\u2717"}.get(level, "\u2139"))
        T.bind_css(self._icon, lambda: f"color: {colour_now().name()}; font-weight: 700;")
        T.bind_css(self, lambda: f"QFrame#banner {{ background: {T.select.name()}; border: 1px solid {T.border.name()}; "
                           f"border-left: 4px solid {colour_now().name()}; border-radius: 6px; }}")
        self._text.setText(text)
        self._callback = action[1] if action else None
        self._action.setText(action[0] if action else "")
        self._action.setVisible(bool(action))
        if not self.isVisible() and (holder := self.parentWidget()) is not None and holder.layout() is not None:
            # a hidden strip has no real width yet and its text wraps: measure it at the width it is about to get
            self.resize(max(holder.layout().contentsRect().width(), 1), self.height())
        motion.slide(self, True)  # opens downwards; a message that replaces another just resizes
        self._timer.stop()
        if ms > 0:
            self._timer.start(ms)

    def _run_action(self) -> None:
        callback, self._callback = self._callback, None
        self._dismiss()
        if callback is not None:
            callback()


class PressButton(_KeyFocus, QPushButton):
    """A secondary button: grey on hover, a little smaller while pressed. `danger` buttons (Stop) turn red on hover."""

    def __init__(self, text: str, danger: bool = False, parent: QWidget | None = None):
        super().__init__(text, parent)
        self.danger = danger
        self._symbols: dict[str, str] = {}  # button text -> icon to draw instead (see set_symbols)
        self._scale = 1.0
        self._anim = QVariantAnimation(self, duration=90)
        self._anim.valueChanged.connect(self._set_scale)
        self.pressed.connect(lambda: self._to(0.95))
        self.released.connect(lambda: self._to(1.0))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(40)

    def sizeHint(self) -> QSize:
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 44, 40)

    def _to(self, scale: float) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._scale)
        self._anim.setEndValue(scale)
        self._anim.start()

    def _set_scale(self, value) -> None:
        self._scale = float(value)
        self.update()

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)

    def set_symbols(self, symbols: dict[str, str]) -> None:
        """Draw an icon in place of the words while the text is one of `symbols`' keys ({"Pause": "pause", "Resume": "play"}). The
        text is still the button's name for a screen reader and is what the code that drives it sets, so only the look changes."""
        self._symbols = dict(symbols)
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        p.translate(r.center())
        p.scale(self._scale, self._scale)
        p.translate(-r.center())
        hover = self.underMouse() and self.isEnabled()
        if not self.isEnabled():
            (fill, edge), text = T.btn_off, T.disabled_fg
        elif hover and self.danger:
            (fill, edge), text = T.btn_danger, T.bad
        elif self.isDown():
            (fill, edge), text = T.btn_down, T.fg
        elif hover:
            (fill, edge), text = T.btn_hover, T.title
        else:
            (fill, edge), text = T.btn, T.fg
        if self._kb_focus and self.hasFocus() and self.isEnabled():
            edge = T.accent  # keyboard focus: the outline lights up, like a focused input
        p.setPen(QPen(edge, 1))
        p.setBrush(fill)
        p.drawRoundedRect(r, 10, 10)
        font = QFont(self.font())
        font.setWeight(QFont.Weight.DemiBold)
        p.setFont(font)
        p.setPen(text)
        symbol = self._symbols.get(self.text())
        if symbol:  # a symbol instead of the words: the words remain its name, and the logic that sets them is untouched
            glyph = icons.pixmap(symbol, text, 20)
            p.drawPixmap(int(r.center().x() - glyph.width() / glyph.devicePixelRatio() / 2),
                         int(r.center().y() - glyph.height() / glyph.devicePixelRatio() / 2), glyph)
            return
        p.drawText(r, int(Qt.AlignmentFlag.AlignCenter), self.text())


class AuraButton(_KeyFocus, QPushButton):
    """The Start button. Its gradient slowly drifts and a soft glow surrounds it while a batch runs; both hold still
    while paused and the glow fades when idle. Pressing shrinks it a little, like the other buttons."""

    GLOW = 10  # room kept around the button for the glow, in pixels
    PAUSED_SAT = 0.25  # how much of its colour the button keeps while paused (1 = all of it)

    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(text, parent)
        self._phase = 0.0
        self._running = False
        self._paused = False
        self._glow = 0.30  # how strong the glow is now (0..1), eased towards `_glow_goal`
        self._glow_goal = 0.30
        self._sat = 1.0  # colour saturation now, eased towards 1 (running) or PAUSED_SAT (paused)
        self._sat_anim = QVariantAnimation(self, duration=220)
        self._sat_anim.setEasingCurve(QEasingCurve.Type.OutQuad)
        self._sat_anim.valueChanged.connect(self._set_sat)
        self._scale = 1.0
        self._clock = motion.FrameClock()
        self._tick_timer = motion.frame_timer(self)
        self._tick_timer.timeout.connect(self._tick)
        self._press = QVariantAnimation(self, duration=90)
        self._press.valueChanged.connect(self._set_scale)
        self.pressed.connect(lambda: self._to(0.96))
        self.released.connect(lambda: self._to(1.0))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(40 + 2 * self.GLOW)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 60 + 2 * self.GLOW, 40 + 2 * self.GLOW)

    # ---- state -------------------------------------------------------------------------------
    def set_state(self, running: bool, paused: bool = False) -> None:
        """Tell the button whether a batch is running, and whether it is paused."""
        self._running, self._paused = running, paused
        self._fade_sat(self.PAUSED_SAT if (running and paused) else 1.0)
        self._glow_goal = (0.45 if paused else 1.0) if running else (0.30 if self.isEnabled() else 0.0)
        moving = running and not paused and motion.on() and self.isVisible()
        if moving and not self._tick_timer.isActive():
            self._clock.reset()
            self._tick_timer.start(motion.frame_ms(self))
        elif not moving:
            self._tick_timer.stop()
        self.update()

    def _fade_sat(self, goal: float) -> None:
        """Ease the colour towards `goal`; it jumps when motion is reduced or the button is not on screen."""
        self._sat_anim.stop()
        if abs(self._sat - goal) < 0.001:
            return
        if not motion.on() or not self.isVisible():
            self._set_sat(goal)
            return
        self._sat_anim.setStartValue(self._sat)
        self._sat_anim.setEndValue(goal)
        self._sat_anim.start()

    def _set_sat(self, value) -> None:
        self._sat = float(value)
        self.update()

    DRIFT_RATE = 0.0035 * 30  # of a full drift a second (about nine seconds for one): what 0.0035 a frame was at 30 fps
    GLOW_RATE = framemath.rate_per_frame(0.12, 30)  # how fast the glow eases to where it is going: 12 % of the way a frame at 30 fps

    def _tick(self) -> None:
        self.advance(self._clock.dt())

    def advance(self, dt: float) -> None:
        """Move the drift and the glow on by `dt` seconds."""
        self._phase = (self._phase + self.DRIFT_RATE * dt) % 1.0
        self._glow = framemath.follow(self._glow, self._glow_goal, self.GLOW_RATE, dt)
        self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.set_state(self._running, self._paused)

    def hideEvent(self, event) -> None:
        self._tick_timer.stop()  # nothing to draw while the page is not on screen
        super().hideEvent(event)

    def _to(self, scale: float) -> None:
        self._press.stop()
        self._press.setStartValue(self._scale)
        self._press.setEndValue(scale)
        self._press.start()

    def _set_scale(self, value) -> None:
        self._scale = float(value)
        self.update()

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.EnabledChange and not self._running:
            self._glow_goal = 0.30 if self.isEnabled() else 0.0
            self._glow = self._glow_goal
            self.update()

    # ---- painting ------------------------------------------------------------------------------
    def _gradient(self, body: QRectF, alpha: int = 255, lighten: float = 0.0) -> QLinearGradient:
        length = body.width() * 1.25
        start = body.left() - (self._phase * 2 * length if (self._running and motion.on()) else 0.0)
        grad = QLinearGradient(start, 0, start + length, 0)
        grad.setSpread(QGradient.Spread.ReflectSpread)  # runs back and forth, so the drift never jumps
        for stop, col in zip((0.0, 0.5, 1.0), T.grad):
            c = QColor(col)
            if lighten:
                c = QColor(min(255, c.red() + int((255 - c.red()) * lighten)), min(255, c.green() + int((255 - c.green()) * lighten)),
                           min(255, c.blue() + int((255 - c.blue()) * lighten)))
            if self._sat < 1.0:  # paused: wash the colour out (the glow is built from this gradient too)
                hue, sat, val, _a = c.getHsvF()
                c = QColor.fromHsvF(max(hue, 0.0), sat * self._sat, val)
            c.setAlpha(alpha)
            grad.setColorAt(stop, c)
        return grad

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        body = QRectF(self.rect()).adjusted(self.GLOW, self.GLOW, -self.GLOW, -self.GLOW)
        p.translate(body.center())
        p.scale(self._scale, self._scale)
        p.translate(-body.center())
        live = self._running or self.isEnabled()
        p.setPen(Qt.PenStyle.NoPen)
        strength = self._glow * (1.25 if self.underMouse() and self.isEnabled() else 1.0)
        if strength > 0.01 and live:  # the glow: wider and fainter rings of the same gradient
            for i in range(self.GLOW, 0, -1):
                p.setBrush(self._gradient(body, int(34 * strength * (1 - i / (self.GLOW + 1)) ** 1.6 + 2 * strength)))
                p.drawRoundedRect(body.adjusted(-i, -i + 2, i, i + 2), 10 + i, 10 + i)
        if live:
            hover = self.underMouse() and self.isEnabled() and not self._running
            p.setBrush(self._gradient(body, 255, 0.12 if hover else 0.0))
        else:
            p.setBrush(T.grad_off)
        p.drawRoundedRect(body, 10, 10)
        font = QFont(self.font())
        font.setWeight(QFont.Weight.DemiBold)
        p.setFont(font)
        p.setPen(QColor("#ffffff") if live else T.disabled_fg)
        p.drawText(body, int(Qt.AlignmentFlag.AlignCenter), self.text())
        self._draw_focus(p, body, 10)


def accent_button(text: str) -> QPushButton:
    button = QPushButton(text)
    button.setProperty("accent", True)
    button.setMinimumHeight(38)
    return button


def cancel_button(dialog, text: str = "Cancel") -> QPushButton:
    """The Cancel button every dialog footer uses: it backs out with reject(), is never the Enter default, and sits left of the
    primary button, with the footer's spacing and right alignment kept by the caller (`foot.addStretch(1)`, then Cancel, then the action)."""
    button = QPushButton(text)
    button.setAutoDefault(False)
    button.clicked.connect(dialog.reject)
    return button


def symbolize(button: QPushButton, name: str, tip: str = "", width: int = 46, danger: bool = False) -> QPushButton:
    """Turn a button that has words on it into one with just a symbol (`name` is an icons.PATHS name), for less text on the screen. The
    words move to where they are still found: the tooltip (unless `tip` or an earlier tooltip says more) and the accessible name, so a
    screen reader and a hover both still say what it does. It stays the same button: its clicks, its enabled state and its place in a
    layout are untouched. Do not setText() it afterwards (a button whose words change is not a candidate for this)."""
    words = button.text().replace("&", "").strip()
    label = words.rstrip(".\u2026 ") or words
    button.setAccessibleName(label)
    button.setToolTip(tip or button.toolTip() or label)
    button.setText("")
    height = max(button.minimumHeight(), 36)
    button.setFixedSize(width, height)
    button.setIconSize(QSize(18, 18))
    button.setStyleSheet("padding: 0;")  # the global button padding would crowd the icon out

    def paint() -> None:
        accent = bool(button.property("accent"))
        colour = "#ffffff" if accent else (T.bad if danger else T.fg)
        glyph = QIcon()
        glyph.addPixmap(icons.pixmap(name, colour, 18), QIcon.Mode.Normal)
        glyph.addPixmap(icons.pixmap(name, T.disabled_fg, 18), QIcon.Mode.Disabled)
        button.setIcon(glyph)

    T.bind(button, paint)
    return button


SEGMENT_CSS = ("QPushButton[seg=\"first\"] { border-top-right-radius: 0px; border-bottom-right-radius: 0px; }"
               "QPushButton[seg=\"middle\"] { border-radius: 0px; }"
               "QPushButton[seg=\"last\"] { border-top-left-radius: 0px; border-bottom-left-radius: 0px; }")


class SegmentedStrip(QWidget):
    """Buttons that touch, as one control: only the two outer ends of the whole strip are rounded, the joins between buttons are square.

    It manages itself. Buttons may come and go: `strip.set_shown(button, False)` (or `motion.set_visible(button, False, axis="width")`) folds a
    button away over a moment and it fades, and whichever buttons are left, the first and the last are the ends. The new end gets its rounded
    corner the moment its neighbour starts to fold, not when it has gone, and a button that is folding away keeps its own shape until it is
    gone. Plain `setVisible` works too (the ends are found again, just without the fold). A strip with nothing left hides itself.

    The look is one static style sheet on the strip keyed by a `seg` property, so the buttons' own style sheets and their theme-bound icons are
    not touched. Give it buttons of one height; it overlaps their borders by a pixel so a join is a single line."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(-1)
        self._lay = lay
        self._items: list[QPushButton] = []
        self._pending = False
        self._seen: tuple | None = None  # what the last look found: asked again with nothing changed (a page refresh does), it does nothing
        self.setStyleSheet(SEGMENT_CSS)

    def add(self, button: QPushButton) -> QPushButton:
        self._items.append(button)
        self._lay.addWidget(button)
        button.installEventFilter(self)
        button._on_presence = self.restyle  # motion.set_visible calls this right after each request: the ends move as a fold starts
        self._queue()
        return button

    def add_all(self, *buttons: QPushButton) -> "SegmentedStrip":
        for b in buttons:
            self.add(b)
        return self

    def set_shown(self, button: QPushButton, shown: bool, animate: bool = True) -> None:
        """Show or hide one of the strip's buttons: it folds open or shut (see motion.set_visible) and the strip's ends follow."""
        if shown and not self.isVisibleTo(self.window()) and button in self._items:
            self.setVisible(True)  # (a strip with nothing in it is hidden: it has to be there for the button to open into)
        motion.set_visible(button, shown, axis="width", animate=animate)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent):
            self._queue()
        return False

    def _queue(self) -> None:
        if not self._pending:  # (several buttons change in one redraw: look once, after all of them)
            self._pending = True
            QTimer.singleShot(0, self.restyle)

    def restyle(self) -> None:
        self._pending = False
        goal = [motion.goal(b, self) for b in self._items]
        showing = [b.isVisibleTo(self) for b in self._items]
        if (seen := (tuple(goal), tuple(showing))) == self._seen:
            return
        self._seen = seen
        for button, role in zip(self._items, segments.roles(goal, showing)):
            if role == segments.KEEP:  # folding away: it keeps the shape it has until it is gone
                continue
            seg = "" if role in (segments.ONLY, segments.HIDDEN) else role
            if (button.property("seg") or "") != seg:
                button.setProperty("seg", seg)
                style = button.style()
                style.unpolish(button)
                style.polish(button)
                button.update()
        self.setVisible(segments.strip_shown(goal, showing))


class Card(QFrame):
    """A Fluent card: a rounded, outlined surface with an optional semibold title."""

    def __init__(self, title: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("card")
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(18, 14, 18, 16)  # the same inset as an Expander's body
        self.lay.setSpacing(10)
        if title:
            row = QHBoxLayout()
            row.setSpacing(10)
            if name := icons.icon_for_title(title):
                glyph = QLabel()
                T.bind(glyph, lambda glyph=glyph, name=name: glyph.setPixmap(icons.pixmap(name, T.accent_text, 18)))
                glyph.setFixedSize(18, 18)
                row.addWidget(glyph)
            label = QLabel(title)
            label.setObjectName("cardTitle")  # sentence case, semibold: its size and weight come from the style sheet
            row.addWidget(label)
            row.addStretch(1)
            self.lay.addLayout(row)

    def add(self, item) -> None:
        if isinstance(item, QWidget):
            self.lay.addWidget(item)
        else:
            self.lay.addLayout(item)


class StepCard(Card):
    """One step of a multi-step Organize page as a card: a numbered badge, the step's name, a switch that takes it in or
    out of the scan, a one-line description and the step's own options. The step whose results are showing gets an
    accent edge, a filled badge and a 'Results below' chip. `switch` is used like a checkable button."""

    def __init__(self, number: int, title: str, blurb: str):
        super().__init__("")
        self._current = False
        self.badge = QLabel(str(number))
        self.badge.setFixedSize(24, 24)
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        T.bind_css(self.badge, self._badge_css)
        self.chip = QLabel("Results below")
        self.chip.setObjectName("chip")
        self.chip.setVisible(False)
        self.switch = SwitchToggle()
        self.switch.setChecked(True)
        self.switch.setToolTip("Turn off to leave this step out of the scan")
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(self.badge)
        name = QLabel(title)
        name.setObjectName("cardTitle")
        head.addWidget(name)
        head.addWidget(self.chip)
        head.addStretch(1)
        head.addWidget(self.switch)
        self.lay.addLayout(head)
        self.content = QWidget()  # everything under the heading: it greys out when the step is switched off
        self.content_lay = QVBoxLayout(self.content)
        self.content_lay.setContentsMargins(34, 0, 0, 0)  # lines up under the title, not under the badge
        self.content_lay.setSpacing(8)
        self.content_lay.addWidget(hint(blurb))
        self.lay.addWidget(self.content)
        self.switch.toggled.connect(self.content.setEnabled)
        T.bind_css(self, self._card_css)

    def add(self, item) -> None:
        """Into the step's content (so a StepCard takes options the way a Card does)."""
        if isinstance(item, QWidget):
            self.content_lay.addWidget(item)
        else:
            self.content_lay.addLayout(item)

    def set_current(self, on: bool) -> None:
        if on != self._current:
            self._current = on
            self.chip.setVisible(on)
            self.badge.setStyleSheet(self._badge_css())
            self.setStyleSheet(self._card_css())

    def _badge_css(self) -> str:
        if self._current:
            return (f"background: {T.accent.name()}; color: {T.bg.name()}; border: 1px solid {T.accent.name()}; "
                    "border-radius: 12px; font-size: 9pt; font-weight: 700;")
        return (f"background: transparent; color: {T.accent_text.name()}; border: 1px solid {T.border.name()}; "
                "border-radius: 12px; font-size: 9pt; font-weight: 700;")

    def _card_css(self) -> str:
        return f"QFrame#card {{ border: 1px solid {T.accent.name() if self._current else T.card_border.name()}; }}"


class ExpanderHeader(QAbstractButton):
    """The heading row of an Expander: icon, spaced capitals, and a chevron that shows whether it is open."""

    def __init__(self, text: str, icon_name: str | None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setText(text)
        self.setCheckable(True)
        self.icon_name = icon_name
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(48)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._summary_fn: Callable[[], tuple[str, bool]] | None = None  # what the card is set to, said while it is folded

    def set_summary(self, fn: Callable[[], tuple[str, bool]] | None) -> None:
        """`fn` returns (text, warn): a line shown beside the title while the card is folded, amber when `warn`. It is asked each time
        the header paints, so it is always the controls' current state."""
        self._summary_fn = fn
        self.update()

    def _summary(self) -> tuple[str, bool]:
        if self._summary_fn is None:
            return "", False
        try:
            text, warn = self._summary_fn()
        except RuntimeError:  # a control it reads has gone
            return "", False
        return text, bool(warn)

    def sizeHint(self) -> QSize:
        return QSize(220, 48)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        if self.underMouse():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 10) if T.dark else QColor(0, 0, 0, 12))
            p.drawRoundedRect(r.adjusted(4, 4, -4, -4), 10, 10)
        x = 18.0
        if self.icon_name:
            p.drawPixmap(int(x), int(r.center().y() - 9), icons.pixmap(self.icon_name, T.accent_text, 18))
            x += 28
        font = QFont(self.font())  # the same look as a card title: sentence case, semibold, a touch larger than the body
        font.setWeight(QFont.Weight.DemiBold)
        font.setPointSizeF(10.5)
        p.setFont(font)
        p.setPen(T.title)
        title_w = QFontMetricsF(font).horizontalAdvance(self.text())
        p.drawText(QRectF(x, r.top(), r.width() - x - 44, r.height()), AlignL | AlignV, self.text())
        text, warn = ("", False) if self.isChecked() else self._summary()  # folded: say what is inside, right-aligned before the chevron
        if text:
            small = QFont(self.font())
            small.setPointSizeF(9.0)
            p.setFont(small)
            p.setPen(T.warn if warn else T.fg3)
            left = x + title_w + 24
            box = QRectF(left, r.top(), max(0.0, r.right() - 44 - left), r.height())
            p.drawText(box, AlignR | AlignV, QFontMetricsF(small).elidedText(text, Qt.TextElideMode.ElideRight, int(box.width())))
        chevron = icons.pixmap("chevron-down" if self.isChecked() else "chevron-right", T.fg3, 16)  # open = down, folded = right, as everywhere
        p.drawPixmap(int(r.right() - 33), int(r.center().y() - 8), chevron)

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)


class Expander(Card):
    """A card whose body folds away behind a header (icon, capitals, chevron)."""

    def __init__(self, title: str, expanded: bool = False):
        super().__init__("")
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(0)
        self.header = ExpanderHeader(title, icons.icon_for_title(title))
        self.header.setChecked(expanded)
        self.header.toggled.connect(self._toggled)
        self.lay.addWidget(self.header)
        self.divider = QFrame()  # a hairline between the heading and the body, as in the design
        self.divider.setFixedHeight(1)
        T.bind_css(self.divider, lambda: f"background: {T.card_border.name()}; border: none; margin: 0 18px;")
        self.lay.addWidget(self.divider)
        self.body = QWidget()
        self.body_lay = QVBoxLayout(self.body)
        self.body_lay.setContentsMargins(18, 12, 18, 16)
        self.body_lay.setSpacing(10)
        self.lay.addWidget(self.body)
        self._toggled(expanded)

    def set_summary(self, fn: Callable[[], tuple[str, bool]] | None) -> None:
        """A line on the header, while folded, saying what the card is set to (see ExpanderHeader.set_summary)."""
        self.header.set_summary(fn)

    def add(self, item) -> None:
        """Same as Card.add, but into the foldable body (so Expander and Card are interchangeable)."""
        if isinstance(item, QWidget):
            self.body_lay.addWidget(item)
        else:
            self.body_lay.addLayout(item)

    def _toggled(self, open_: bool) -> None:
        self.header.update()
        self.divider.setVisible(open_)
        motion.slide(self.body, open_)  # eases open and shut; the page around it follows frame by frame
        self.updateGeometry()
        parent = self.parentWidget()
        while parent is not None and not isinstance(parent, SizedStack):
            parent = parent.parentWidget()
        if parent is not None:  # whatever sits under the page (the Performance card) follows
            QTimer.singleShot(0, parent.refit)


def link_expanders(*cards: Expander) -> None:
    """Make cards that sit side by side fold and unfold as one. Equal-height columns keep a collapsed card as tall as its open
    neighbour, so a card folding alone leaves an empty frame; folded together the whole row closes down to its headings."""
    def follow(source: Expander, open_: bool) -> None:
        for other in cards:
            if other is not source and other.header.isChecked() != open_:  # setChecked emits only on a change, so this can't loop
                other.header.setChecked(open_)

    for card in cards:
        card.header.toggled.connect(lambda open_, c=card: follow(c, open_))


class PathRow(QWidget):
    """A small label above a text box with a Browse... button, for a folder or a program. (`label_width` is accepted
    for older callers; the label now sits above the box.)"""

    def __init__(self, label: str, folder: bool = True, label_width: int = 112, placeholder: str = "",
                 file_filter: str = "", file_title: str = "Select Executable"):
        super().__init__()
        self.folder = folder
        self.file_filter, self.file_title = file_filter, file_title  # for a file row that isn't a program (a .dat, a list)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(6)
        self.label = QLabel(label)
        self.label.setObjectName("pathLabel")
        self.edit = QLineEdit()
        self.edit.setClearButtonEnabled(True)
        self.edit.setPlaceholderText(placeholder)
        self.button = QPushButton("Browse...")
        self.button.clicked.connect(self._browse)
        symbolize(self.button, "folder-open", "Browse...")
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(self.edit, 1)
        row.addWidget(self.button)
        outer.addWidget(self.label)
        outer.addLayout(row)
        self.setAcceptDrops(True)  # drop a folder (or, for a program row, a file) straight onto the row
        self.edit.setAcceptDrops(False)

    def _dropped(self, event) -> Path | None:
        urls = [u for u in event.mimeData().urls() if u.isLocalFile()]
        if len(urls) != 1:
            return None
        path = Path(urls[0].toLocalFile())
        if self.folder:
            return path if path.is_dir() else None
        return path if path.is_file() and path.suffix.lower() != ".torrent" else None  # torrents belong to the Download page

    def dragEnterEvent(self, event) -> None:
        if self._dropped(event) is not None:
            event.acceptProposedAction()
        else:
            event.ignore()  # not ours: the window may want it (a .torrent, a magnet link)

    def dropEvent(self, event) -> None:
        if (path := self._dropped(event)) is not None:
            self.edit.setText(str(path))
            event.acceptProposedAction()
        else:
            event.ignore()

    def text(self) -> str:
        return self.edit.text()

    def setText(self, text: str) -> None:
        self.edit.setText(text)

    def _start_dir(self) -> str:
        current = resolve_tool_path(self.edit.text().strip(" \"'"))
        if current:
            path = Path(current)
            folder = path if path.is_dir() else path.parent
            if folder.is_dir():
                return str(folder)
        return str(APP_DIR)

    def _browse(self) -> None:
        if self.folder:
            picked = QFileDialog.getExistingDirectory(self.window(), "Select Directory", self._start_dir())
        else:
            flt = self.file_filter or ("Programs (*.exe);;All files (*)" if sys.platform == "win32" else "All files (*)")
            picked, _ = QFileDialog.getOpenFileName(self.window(), self.file_title, self._start_dir(), flt)
        if picked:
            self.edit.setText(picked)


class ToolRow(QWidget):
    """A conversion tool in Settings > Tools: its name, whether it is ready, which version, and what can be done about it, all on
    one line, with the live status under it. Where the tool is run from is kept (it is how the app finds the tool) but folded away:
    a symbol shows it for anyone who wants to type or paste a different copy, and the folder symbol browses for one."""

    keysRequested = Signal()  # "Add GitHub key...": the status says GitHub is rate-limiting this PC

    def __init__(self, label: str, label_width: int):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 13, 18, 13)  # a row of a settings section: the same inset as its other rows
        lay.setSpacing(5)
        self.path = PathRow(label, folder=False, label_width=label_width)
        self.path.label.setVisible(False)  # the row's own name is above it
        self.path.setVisible(False)
        self.name = QLabel(label)
        T.bind_css(self.name, lambda: f"color: {T.fg.name()}; font-weight: 600;")
        self.chip = QLabel("")  # Ready / Checking / Updating / Missing: the state at a glance, the status line says why
        self.chip.setVisible(False)
        self.version = QLabel("")  # what it is running: "mame0270  ·  MAME", "Your own copy", "Not downloaded yet"
        self.version.setObjectName("hint")
        self.version.setVisible(False)
        self.keys_btn = symbolize(QPushButton("Add GitHub key..."), "settings", "Add a GitHub key: opens Settings > API Keys > Updates", width=38)
        self.keys_btn.setVisible(False)
        self.keys_btn.clicked.connect(self.keysRequested)
        self.update_btn = symbolize(QPushButton("Update now"), "refresh", "Look for a newer version now, and install it if there is one.", width=38)
        self.update_btn.setVisible(False)
        self.edit_btn = symbolize(QPushButton("Use a different copy"), "edit", "Type or paste the path of a different copy", width=38)
        self.edit_btn.setCheckable(True)
        self.edit_btn.toggled.connect(self.path.setVisible)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.name, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(self.chip, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addStretch(1)
        top.addWidget(self.version, 0, Qt.AlignmentFlag.AlignVCenter)
        for button in (self.keys_btn, self.update_btn, self.edit_btn, self.path.button):  # (the folder symbol is the path row's own)
            top.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.status = hint("", live=True)
        lay.addLayout(top)
        lay.addWidget(self.status)
        lay.addWidget(self.path)

    def set_info(self, version: str, can_update: bool, tip: str) -> None:
        """The version line, and whether Update now can be pressed (with the reason in its tooltip when it can't)."""
        self.version.setText(version)
        self.version.setVisible(True)
        self.update_btn.setVisible(True)
        self.update_btn.setEnabled(can_update)
        self.update_btn.setToolTip(tip)

    def set_state(self, text: str, colour: Callable[[], QColor]) -> None:
        """Tag the tool. `colour` is asked again whenever the theme changes, so the tag follows light and dark."""
        self.chip.setText(text)
        self.chip.setVisible(True)
        T.bind_css(self.chip, lambda: (f"background: rgba({colour().red()}, {colour().green()}, {colour().blue()}, 40); "
                                       f"color: {colour().name()}; border-radius: 9px; padding: 2px 9px; "
                                       "font-size: 9pt; font-weight: 600;"))


class ToolMarkers(QWidget):
    """Small status dots with a name, bottom right: green = installed / ready, blinking amber = being checked or
    downloaded, red = missing. Shares the sidebar dots' blink phase (NavButton.blink_on). A marker named in
    `set_clickable` is drawn as a chip (a pill that lights up under the pointer) and emits `clicked(name)`."""

    clicked = Signal(str)
    GAP, PAD = 12, 8  # between markers; inside a chip, either side of its dot and name

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._items: list[tuple[str, str, str]] = []  # (name, "ok" | "warn" | "bad", tooltip line)
        self._clickable: frozenset[str] = frozenset()
        self._hover = -1  # index of the chip under the pointer
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(20)
        self.setMouseTracking(True)

    def set_states(self, items: list[tuple[str, str, str]]) -> None:
        if items == self._items:
            return
        wider = [i[0] for i in items] != [i[0] for i in self._items]
        self._items = list(items)
        self.setToolTip("\n".join(f"{name}: {note}" for name, _s, note in items))
        if wider:
            self.updateGeometry()
        self.update()

    def set_clickable(self, names) -> None:
        """The markers (by name) that act as buttons."""
        names = frozenset(names)
        if names != self._clickable:
            self._clickable = names
            self._hover = -1
            self.unsetCursor()
            self.updateGeometry()
            self.update()

    def blinking(self) -> bool:
        return any(state == "warn" for _n, state, _t in self._items)

    def _font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(11)
        return font

    def _slots(self) -> list[tuple[str, str, float, float, bool]]:
        """(name, state, x of its dot, width of dot and name, is a chip) for each marker, left to right."""
        fm = QFontMetrics(self._font())
        out, x = [], 0.0
        for name, state, _tip in self._items:
            chip = name in self._clickable
            x += self.PAD if chip else 0
            width = 13 + fm.horizontalAdvance(name)
            out.append((name, state, x, width, chip))
            x += width + (self.PAD if chip else 0) + self.GAP
        return out

    def sizeHint(self) -> QSize:
        slots = self._slots()
        if not slots:
            return QSize(0, 20)
        _n, _s, x, width, chip = slots[-1]
        return QSize(int(x + width + (self.PAD if chip else 0)) + 1, 20)

    def _chip_rect(self, x: float, width: float) -> QRectF:
        return QRectF(x - self.PAD + 0.5, 1.5, width + 2 * self.PAD - 1, self.height() - 3)  # centred on height / 2

    def _chip_at(self, pos) -> int:
        for i, (_n, _s, x, width, chip) in enumerate(self._slots()):
            if chip and self._chip_rect(x, width).contains(pos):
                return i
        return -1

    def mouseMoveEvent(self, event) -> None:
        hover = self._chip_at(event.position())
        if hover != self._hover:
            self._hover = hover
            self.setCursor(Qt.CursorShape.PointingHandCursor if hover >= 0 else Qt.CursorShape.ArrowCursor)
            self.update()

    def leaveEvent(self, event) -> None:
        if self._hover != -1:
            self._hover = -1
            self.unsetCursor()
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and (i := self._chip_at(event.position())) >= 0:
            self.clicked.emit(self._items[i][0])
        else:
            super().mousePressEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setFont(self._font())
        fm = p.fontMetrics()
        for i, (name, state, x, width, chip) in enumerate(self._slots()):
            if chip:  # a pill behind the dot and name; the accent edge shows it is under the pointer
                hot = i == self._hover
                rect = self._chip_rect(x, width)
                p.setPen(QPen(T.accent_text if hot else T.chip_edge, 1))
                p.setBrush(T.chip_bg)
                p.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)
            if state == "ok":
                dot = QColor(T.ok)
            elif state == "warn":
                dot = QColor(T.warn)
                dot.setAlphaF(1.0 if NavButton.blink_on or not motion.on() else 0.25)
            else:
                dot = QColor(T.bad)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(dot)
            mid = self.height() / 2  # the dot, the lettering and the chip all centre on this line
            p.drawEllipse(QRectF(x, mid - 4, 8, 8))
            p.setPen(T.fg2 if chip else T.fg3)
            p.drawText(QPointF(x + 13, round(mid + fm.capHeight() / 2)), name)  # baseline puts the capitals' middle on `mid`


class ToolChips(QWidget):
    """A row of small chips, one per tool or file a page needs: a green dot when it is ready, a red one when it is missing.
    The chip look of the Files & Torrents footer (dot and name), boxed so they read as a set. Hover a chip for its note."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(8)
        self._shown: list[tuple[str, bool, str]] = []
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def set_states(self, items: list[tuple[str, bool, str]]) -> None:
        """items: (name, ready, tooltip). Rebuilds only when something changed."""
        if items == self._shown:
            return
        self._shown = list(items)
        while self._lay.count():
            if (w := self._lay.takeAt(0).widget()) is not None:
                w.deleteLater()
        self._lay.addStretch(1)  # first, so the chips sit against the right edge
        for name, ready, note in items:
            chip = QFrame()
            chip.setObjectName("toolChip")
            chip.setToolTip(f"{name}: {note}" if note else name)
            T.bind_css(chip, lambda: f"QFrame#toolChip {{ background: {T.chip_bg.name()}; border: 1px solid {T.chip_edge.name()}; border-radius: 10px; }}")
            row = QHBoxLayout(chip)
            row.setContentsMargins(9, 3, 11, 3)
            row.setSpacing(6)
            dot = QLabel()
            dot.setFixedSize(8, 8)
            T.bind_css(dot, lambda ready=ready: f"background: {(T.ok if ready else T.bad).name()}; border: none; border-radius: 4px; padding: 0; margin: 0;")
            text = QLabel(name)
            T.bind_css(text, lambda: f"background: transparent; border: none; padding: 0; color: {T.fg2.name()}; font-size: 9pt;")
            row.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(text, 0, Qt.AlignmentFlag.AlignVCenter)
            self._lay.addWidget(chip)


class NavButton(QAbstractButton):
    """A navigation-pane item: rounded hover/selected fill, accent indicator pill, status dot and badge."""

    blink_on = True  # flipped by a timer in the window; amber ("being downloaded") dots follow it
    _selected = False
    _sel = 0.0  # how selected it looks, eased 0..1

    def __init__(self, key: str, text: str, role: str, parent: QWidget | None = None):
        super().__init__(parent)
        self._sel_anim = QVariantAnimation(self, duration=200)
        self._sel_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._sel_anim.valueChanged.connect(self._sel_step)
        # role: the Theme colour of the dot (its group's colour); state: "ok" / "warn" / "bad" overrides it for
        # conversion tools, whose dot shows whether the tool is ready
        self.key, self.label, self.role, self.state, self.badge, self.selected = key, text, role, None, "", False
        self.setFixedHeight(36)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        return QSize(200, 36)

    @property
    def selected(self) -> bool:
        return self._selected

    @selected.setter
    def selected(self, on: bool) -> None:
        on = bool(on)
        if on == self._selected:
            return
        self._selected = on
        goal = 1.0 if on else 0.0
        self._sel_anim.stop()
        if not motion.on() or not self.isVisible():
            self._sel = goal
            self.update()
            return
        self._sel_anim.setStartValue(self._sel)
        self._sel_anim.setEndValue(goal)
        self._sel_anim.start()

    def _sel_step(self, value) -> None:
        self._sel = float(value)
        self.update()

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        hovered = self.underMouse() and self.isEnabled()
        sel = self._sel
        p.setPen(Qt.PenStyle.NoPen)
        if hovered and sel < 1.0:  # the hover fill hands over to the selected wash as `sel` rises
            hover = QColor(T.hover)
            hover.setAlpha(round(255 * (1.0 - sel)))
            p.setBrush(hover)
            p.drawRoundedRect(r, 9, 9)
        if sel > 0.01:  # a soft teal wash that fades to the right, with the accent bar growing on the left edge
            start, end = T.wash(round(46 * sel), round(18 * sel))
            fill = QLinearGradient(r.left(), 0, r.right(), 0)
            fill.setColorAt(0.0, start)
            fill.setColorAt(1.0, end)
            p.setBrush(fill)
            p.drawRoundedRect(r, 9, 9)
            bar_h = 18 * sel  # a slim pill inset from the edge, so it stays inside the highlight's rounded corner
            p.setBrush(T.accent)
            p.drawRoundedRect(QRectF(r.left() + 4, r.center().y() - bar_h / 2, 3, bar_h), 1.5, 1.5)
        if self.hasFocus():
            p.setPen(QPen(T.fg3, 1.2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 8, 8)
        # the dot is neutral (cyan when selected); only a tool that is missing or still being checked colours it
        if self.state == "ok":
            dot = T.ok  # ready
        elif self.state == "warn":  # its tool is being downloaded or checked: amber, blinking
            dot = QColor(T.warn)
            dot.setAlphaF(1.0 if NavButton.blink_on or not motion.on() else 0.25)
        elif self.state == "bad":
            dot = T.bad  # missing
        else:
            dot = _mix(T.dot_idle, T.accent_text, sel)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(dot)
        p.drawEllipse(QRectF(r.left() + 16, r.center().y() - 4, 8, 8))
        font = QFont(self.font())
        font.setWeight(QFont.Weight.DemiBold if sel > 0.5 else QFont.Weight.Medium)
        p.setFont(font)
        fm = p.fontMetrics()
        badge_w = fm.horizontalAdvance(self.badge) + 12 if self.badge else 0
        text_w = max(20, r.width() - 40 - 10 - badge_w)
        p.setPen(_mix(T.fg, T.accent_text, sel))
        p.drawText(QRectF(r.left() + 38, r.top(), text_w, r.height()), AlignL | AlignV,
                   fm.elidedText(self.label, Qt.TextElideMode.ElideRight, int(text_w)))
        if self.badge:
            p.setPen(T.fg3)
            p.drawText(QRectF(r.right() - badge_w - 6, r.top(), badge_w, r.height()), AlignR | AlignV, self.badge)


class NavHeader(QAbstractButton):
    """A collapsible group heading in the navigation pane."""

    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.label, self.open = text, True
        self.setFixedHeight(32)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(2, 0, -2, 0)
        if self.underMouse():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(T.hover)
            p.drawRoundedRect(r.adjusted(0, 3, 0, -3), 9, 9)
        font = QFont(self.font())  # a group heading in the sidebar: sentence case and semibold, set apart by weight and colour
        font.setWeight(QFont.Weight.DemiBold)
        p.setFont(font)
        p.setPen(T.fg3)
        p.drawText(QRectF(r.left() + 16, r.top(), r.width() - 44, r.height()), AlignL | AlignV, self.label)
        chevron = icons.pixmap("chevron-down" if self.open else "chevron-right", T.fg3, 16)
        p.drawPixmap(int(r.right() - 28), int(r.center().y() - 8), chevron)

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)


class GearButton(QAbstractButton):
    """The Settings entry at the bottom of the navigation pane: a drawn gear and a label."""

    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.label = text
        self.setFixedHeight(40)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        if text:
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        else:  # icon only
            self.setFixedWidth(44)
        self.setToolTip("Settings: tool paths, downloads, logins and torrent privacy")

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        if self.underMouse() or self.isDown():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(T.select if self.isDown() else T.hover)
            p.drawRoundedRect(r, 5, 5)
        if self.hasFocus():
            p.setPen(QPen(T.fg, 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 4, 4)
        # the gear: eight teeth around a ring
        cx, cy = (r.center().x() if not self.label else r.left() + 22), r.center().y()
        p.save()
        p.translate(cx, cy)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(T.fg, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
        for _ in range(8):
            p.drawLine(QPointF(0, -6.2), QPointF(0, -9.2))
            p.rotate(45)
        p.setPen(QPen(T.fg, 1.8))
        p.drawEllipse(QPointF(0, 0), 5.6, 5.6)
        p.drawEllipse(QPointF(0, 0), 2.1, 2.1)
        p.restore()
        if not self.label:
            return
        p.setFont(self.font())
        p.setPen(T.fg)
        p.drawText(QRectF(r.left() + 42, r.top(), r.width() - 46, r.height()), AlignL | AlignV, self.label)


class Logo(QWidget):
    """The app icon at sidebar size. Clicking it switches between the dark and the light look; under the pointer it takes a
    soft glow of the brand gradient, like the Start button while a batch runs."""

    clicked = Signal()
    ICON, GLOW = 36, 9  # the icon's size, and the room kept around it for the glow

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(self.ICON + 2 * self.GLOW, self.ICON + 2 * self.GLOW)
        self._pix = app_icon_pixmap(72)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._glow = 0.0  # 0..1, eased towards the pointer being over it
        self._anim = QVariantAnimation(self, duration=220)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._set_glow)

    def refresh_theme(self) -> None:
        """Swap to the icon colourway that belongs to the current look (the bright one in the light look)."""
        self._pix = app_icon_pixmap(72)
        self.update()

    def _set_glow(self, value) -> None:
        self._glow = float(value)
        self.update()

    def _glow_to(self, goal: float) -> None:
        self._anim.stop()
        if not motion.on():
            self._set_glow(goal)
            return
        self._anim.setStartValue(self._glow)
        self._anim.setEndValue(goal)
        self._anim.start()

    def enterEvent(self, _e) -> None:
        self._glow_to(1.0)

    def leaveEvent(self, _e) -> None:
        self._glow_to(0.0)

    def focusInEvent(self, e) -> None:
        super().focusInEvent(e)
        self._glow_to(1.0)

    def focusOutEvent(self, e) -> None:
        super().focusOutEvent(e)
        if not self.underMouse():
            self._glow_to(0.0)

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit()

    def keyPressEvent(self, e: QKeyEvent) -> None:
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
        else:
            super().keyPressEvent(e)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.SmoothPixmapTransform | QPainter.RenderHint.Antialiasing)
        body = QRectF(self.rect()).adjusted(self.GLOW, self.GLOW, -self.GLOW, -self.GLOW)
        if self._glow > 0.01:  # wider and fainter rings of the brand colours, as on the Start button
            p.setPen(Qt.PenStyle.NoPen)
            for i in range(self.GLOW, 0, -1):
                fade = (1 - i / (self.GLOW + 1)) ** 1.6
                inner = QColor(T.grad[1])
                inner.setAlpha(int((70 * fade + 3) * self._glow))
                p.setBrush(inner)
                p.drawRoundedRect(body.adjusted(-i, -i, i, i), 10 + i, 10 + i)
        p.drawPixmap(body, self._pix, QRectF(self._pix.rect()))


class ThemeWipe(QWidget):
    """The change between the dark and light looks: a picture of the window as it was is laid over the new one, then
    swept away along a diagonal from the top left to the bottom right, with a thin gradient edge on the sweep."""

    DURATION = 620

    def __init__(self, parent: QWidget, shot: QPixmap, done) -> None:
        super().__init__(parent)
        self._shot, self._done = shot, done
        self._s = 0.0  # how far the edge has travelled along the diagonal, in pixels of x + y
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setGeometry(parent.rect())
        self._total = float(self.width() + self.height()) + self.EDGE
        self._anim = QVariantAnimation(self, duration=self.DURATION, startValue=0.0, endValue=self._total)
        self._anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._anim.valueChanged.connect(self._moved)
        self._anim.finished.connect(self._finish)

    EDGE = 90  # the width of the soft gradient edge, measured along x + y

    def start(self) -> None:
        self.show()
        self.raise_()
        self._anim.start()

    def _moved(self, value) -> None:
        self._s = float(value)
        self.update()

    def _finish(self) -> None:
        self.hide()
        self.deleteLater()
        self._done()

    @staticmethod
    def _cut(poly: list[QPointF], k: float, keep_past: bool) -> list[QPointF]:
        """The polygon cut by the line x + y = k, keeping the side past it (x + y >= k) or before it (x + y <= k)."""
        def inside(pt: QPointF) -> bool:
            return pt.x() + pt.y() >= k if keep_past else pt.x() + pt.y() <= k

        out: list[QPointF] = []
        for i, cur in enumerate(poly):
            prev = poly[i - 1]
            if inside(cur) != inside(prev):
                d0, d1 = prev.x() + prev.y() - k, cur.x() + cur.y() - k
                t = d0 / (d0 - d1)
                out.append(QPointF(prev.x() + (cur.x() - prev.x()) * t, prev.y() + (cur.y() - prev.y()) * t))
            if inside(cur):
                out.append(cur)
        return out

    def paintEvent(self, _event) -> None:
        w, h, s = float(self.width()), float(self.height()), self._s
        rect = [QPointF(0, 0), QPointF(w, 0), QPointF(w, h), QPointF(0, h)]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        # what is still the old window: everything past the line x + y = s (which starts in the top left corner)
        if (old := self._cut(rect, s, True)):
            path = QPainterPath()
            path.addPolygon(QPolygonF(old))
            path.closeSubpath()
            p.setClipPath(path)
            p.drawPixmap(0, 0, self._shot)
            p.setClipping(False)
        # the bright edge: a band trailing behind the line
        a, b = s - float(self.EDGE), s
        if (band := self._cut(self._cut(rect, a, True), b, False)):
            path = QPainterPath()
            path.addPolygon(QPolygonF(band))
            path.closeSubpath()
            g = QLinearGradient(QPointF(a / 2, a / 2), QPointF(b / 2, b / 2))  # across the band, along the sweep
            c0, c1, c2 = (QColor(x) for x in T.grad)
            c0.setAlpha(0)
            c1.setAlpha(60)
            c2.setAlpha(150)
            g.setColorAt(0.0, c0)
            g.setColorAt(0.7, c1)
            g.setColorAt(1.0, c2)
            p.setClipPath(path)
            p.fillRect(self.rect(), g)


class IconButton(QAbstractButton):
    """A small flat button that shows one line icon (the sidebar's hide / keep-open switch)."""

    def __init__(self, name: str, tip: str = "", size: int = 32, parent: QWidget | None = None):
        super().__init__(parent)
        self.name = name
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setToolTip(tip)

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self.underMouse() or self.isDown():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(T.select if self.isDown() else T.hover)
            p.drawRoundedRect(r, 8, 8)
        if self.hasFocus():
            p.setPen(QPen(T.fg3, 1.2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 7, 7)
        pix = icons.pixmap(self.name, T.fg if self.underMouse() else T.fg3, 18)
        p.drawPixmap(int(self.width() / 2 - 9), int(self.height() / 2 - 9), pix)


class SideHost(QWidget):
    """The area the sidebar floats over: tells the window when it changes size, so the sidebar can follow."""

    resized = Signal()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.resized.emit()


class EdgeHotZone(QWidget):
    """An invisible strip down the left edge of the window: the mouse touching it asks the compact sidebar to come out."""

    entered = Signal()
    left = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMouseTracking(True)

    def enterEvent(self, event) -> None:
        self.entered.emit()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.left.emit()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:  # draws nothing, whatever the style sheet says
        pass


class SideCard(QWidget):
    """The sidebar card. Pinned, it is a solid card. In compact mode (floating over the page) it turns to frosted glass: a blurred
    snapshot of the page behind it, tinted with the sidebar colour, so the page shows through."""

    RADIUS = 16

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._glass = False
        self._backdrop: QPixmap | None = None

    def glass(self) -> bool:
        return self._glass

    def set_glass(self, on: bool) -> None:
        on = bool(on)
        if on == self._glass:
            return
        self._glass = on
        self.setProperty("glass", on)
        for w in self.findChildren(QWidget, "navWell"):  # let the style sheet's [glass] rule reach the nav well
            w.style().unpolish(w)
            w.style().polish(w)
        self.update()

    def set_backdrop(self, shot: QPixmap | None) -> None:
        """`shot` is the page as it looks behind the card, same size as the card. It is blurred here (shrunk, then stretched back)."""
        if shot is None or shot.isNull():
            self._backdrop = None
        else:
            img = shot.toImage()
            w, h = max(1, img.width() // 14), max(1, img.height() // 14)
            # a quick box-ish shrink first (cheap on the big picture), the smooth one only on the small result
            coarse = img.scaled(max(w * 2, 1), max(h * 2, 1), Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation)
            small = coarse.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            mid = small.scaled(max(1, w * 3), max(1, h * 3), Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            self._backdrop = QPixmap.fromImage(mid.scaled(img.size(), Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation))
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, self.RADIUS, self.RADIUS)
        if not self._glass:
            p.fillPath(path, T.side)
        else:
            p.save()
            p.setClipPath(path)
            if self._backdrop is not None:
                p.drawPixmap(self.rect(), self._backdrop)
            tint = QColor(T.side)
            tint.setAlpha(150 if T.dark else 165)
            if self._backdrop is None:
                tint.setAlpha(205)
            p.fillRect(self.rect(), tint)
            p.restore()
        edge = QColor(T.card_border)
        if self._glass:
            edge.setAlpha(170)
        p.setPen(QPen(edge, 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)


class SideShadow(QWidget):
    """A soft shadow on the right of the sidebar while it floats over the page (the page is not pushed aside then)."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        peak = 95 if T.dark else 45
        grad = QLinearGradient(0, 0, self.width(), 0)
        grad.setColorAt(0.0, QColor(0, 0, 0, peak))
        grad.setColorAt(0.35, QColor(0, 0, 0, round(peak * 0.35)))
        grad.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.fillRect(self.rect(), grad)


class RunBar(QAbstractButton):
    """The strip along the bottom of the window while a job runs on a page you are not looking at: what is running,
    how far it has got, and a click takes you back to its page. The whole strip is the progress bar."""

    HEIGHT = 38

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.title, self.detail, self.value = "", "", 0  # value is 0..1000, like the run panel's bar
        self._phase = 0.0  # the ripple on the fill's edge: the wave from the update screen's filling logo (see ripplemath.py)
        self._shown = 0.0  # the fill as drawn, 0..1: it glides towards the value instead of stepping to it
        self._clock = motion.FrameClock()
        self._timer = motion.frame_timer(self)
        self._timer.timeout.connect(self._tick)
        self.setFixedHeight(self.HEIGHT)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_info(self, title: str, detail: str, tip: str = "") -> None:
        if (title, detail, tip) == (self.title, self.detail, getattr(self, "_tip", "")):
            return
        self.title, self.detail, self._tip = title, detail, tip
        self.setToolTip(tip or (f"{title}: {detail}\nClick to go back to it." if detail else f"Back to {title}"))  # the whole line, for when it is cut short
        self.setAccessibleName(f"{title}: {detail}. Click to go back to it.")
        self.update()

    def set_value(self, value: int) -> None:
        value = max(0, min(1000, int(value)))
        if value != self.value:
            self.value = value
            self.update()
            self._sync()

    def _moving(self) -> bool:
        return self._shown < self.value / 1000 - ripplemath.FILL_EPS

    def _sync(self) -> None:
        """Run the timer only while the strip is showing, motion is not reduced, and the fill is part-way (the ripple) or still
        gliding to its value. When it cannot animate, or the value went backwards (a reset), the fill just shows the value."""
        animate = motion.on() and self.isVisible()
        if not animate or self.value / 1000 < self._shown:
            self._shown = self.value / 1000
        live = animate and (ripplemath.is_rippling(self._shown) or ripplemath.is_rippling(self.value / 1000) or self._moving())
        if live and not self._timer.isActive():
            self._clock.reset()
            self._timer.start(motion.frame_ms(self))
        elif not live and self._timer.isActive():
            self._timer.stop()
            self.update()

    def _tick(self) -> None:
        dt = self._clock.dt()
        self._phase = ripplemath.next_phase(self._phase, dt)
        self._shown = ripplemath.chase(self._shown, self.value / 1000, dt)
        self.update()
        if not (ripplemath.is_rippling(self._shown) or self._moving()):
            self._sync()  # arrived (or finished): stop the timer

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._sync()

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), T.side)
        p.setPen(QPen(T.card_border, 1))
        p.drawLine(0, 0, w, 0)
        shown = self._shown if (self._timer.isActive() or self._moving()) else self.value / 1000
        fill = w * shown
        if fill > 0:
            start, end = T.wash(70, 26)
            wash = QLinearGradient(0, 0, max(w, 1), 0)
            wash.setColorAt(0.0, start)
            wash.setColorAt(1.0, end)
            amp = fillmath.wave_amplitude(shown, 4.0) if motion.on() else 0.0
            body = QPainterPath(QPointF(0, 1))  # the wash, with the brand's ripple down its leading edge (flat at 0% and 100%)
            for x, y in ripplemath.edge_points(fill, 1, h, amp, self._phase, h * ripplemath.STRIP_WAVE):
                body.lineTo(x, y)
            body.lineTo(0, h)
            body.closeSubpath()
            p.fillPath(body, QBrush(wash))
            line = QLinearGradient(0, 0, max(w, 1), 0)
            for stop, col in zip((0.0, 0.5, 1.0), T.grad):
                line.setColorAt(stop, col)
            p.fillRect(QRectF(0, 0, fill, 3), line)
        if self.underMouse():
            hover = QColor(T.hover)
            hover.setAlpha(110)
            p.fillRect(QRectF(0, 1, w, h - 1), hover)
        if self.hasFocus():
            p.setPen(QPen(T.fg3, 1.2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(1.5, 2.5, w - 3, h - 4))
        pct = f"{self.value // 10}%"
        bold = QFont(self.font())
        bold.setWeight(QFont.Weight.DemiBold)
        p.setFont(bold)
        pct_w = p.fontMetrics().horizontalAdvance("100%") + 6
        chevron = icons.pixmap("chevron-right", T.fg3, 16)
        p.drawPixmap(int(w - 18 - 16), int(h / 2 - 8), chevron)
        p.setPen(T.accent_text)
        p.drawText(QRectF(w - 18 - 16 - 6 - pct_w, 0, pct_w, h), AlignR | AlignV, pct)
        room = int(w - 18 - 16 - 6 - pct_w - 14 - 18)
        fm = p.fontMetrics()
        title = fm.elidedText(self.title, Qt.TextElideMode.ElideRight, max(room, 40))
        p.setPen(T.fg)
        p.drawText(QRectF(18, 0, max(room, 40), h), AlignL | AlignV, title)
        left = 18 + fm.horizontalAdvance(title) + 12
        if self.detail and left < 18 + room:
            plain = QFont(self.font())
            p.setFont(plain)
            p.setPen(T.fg3)
            p.drawText(QRectF(left, 0, 18 + room - left, h), AlignL | AlignV,
                       p.fontMetrics().elidedText(self.detail, Qt.TextElideMode.ElideRight, int(18 + room - left)))


class SwitchToggle(_KeyFocus, QAbstractButton):
    """A sliding on/off switch: the knob glides across, the track takes the accent colour when on. Space and Enter
    toggle it too. Use it like a checkable button (isChecked / setChecked / toggled)."""

    W, H = 44, 24

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._pos = 0.0  # 0 = knob left (off), 1 = knob right (on)
        self._anim = QVariantAnimation(self, duration=140, startValue=0.0, endValue=1.0)
        self._anim.valueChanged.connect(self._moved)
        self.toggled.connect(self._glide)

    def sizeHint(self) -> QSize:
        return QSize(self.W, self.H)

    def setChecked(self, on: bool) -> None:  # a change made in code lands at once; a click glides
        was = self.isChecked()
        super().setChecked(on)
        if on != was:
            self._anim.stop()
            self._pos = 1.0 if on else 0.0
            self.update()

    def _glide(self, on: bool) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if on else 0.0)
        self._anim.start()

    def _moved(self, value) -> None:
        self._pos = float(value)
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        paint_switch(p, 0, 0, self.W, self.H, self._pos, self.isEnabled(), self.isChecked(), self._kb_focus and self.hasFocus())


class _StageTrack(QWidget):
    """The painted part of a StageSwitch: a track with a stop per choice, a knob that glides, a label under each stop."""

    PAD, TRACK_H, KNOB = 14, 22, 16
    SEG_H, SEG_MAX = 34, 4  # a few categorical choices read best as a segmented pill; a long scale keeps the slider

    def __init__(self, owner: "StageSwitch"):
        super().__init__(owner)
        self.owner = owner
        self._pos = 0.0  # in stops: 0 = first, 1 = second ...
        self._anim = QVariantAnimation(self, duration=140)
        self._anim.valueChanged.connect(self._moved)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # as wide as its labels like, but it gives way when the column is narrow: the steps squeeze and long labels are elided
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

    def segmented(self) -> bool:
        """A handful of stops (up to four) is drawn as a segmented pill with the label inside each segment."""
        return 0 < self.owner.count() <= self.SEG_MAX and not self.owner.compact

    def natural_step(self) -> int:
        fm = self.fontMetrics()
        widest = max((fm.horizontalAdvance(t) for t in self.owner.texts()), default=40)
        if self.owner.compact:  # many stops (1..16, a speed ladder): short labels, narrow steps
            return max(28, widest + 12)
        if self.segmented():
            return max(72, widest + 36)
        return max(64, widest + 26)

    def min_step(self) -> int:
        return 24 if self.owner.compact else 44

    def step(self) -> int:
        n = max(1, self.owner.count())
        return max(self.min_step(), min(self.natural_step(), self.width() // n)) if self.width() > 0 else self.natural_step()

    def _height_hint(self) -> int:
        if self.segmented():
            return self.SEG_H
        return self.TRACK_H + 6 + self.fontMetrics().height() + 2

    def sizeHint(self) -> QSize:
        return QSize(self.natural_step() * max(1, self.owner.count()), self._height_hint())

    def minimumSizeHint(self) -> QSize:
        return QSize(self.min_step() * max(1, self.owner.count()), self._height_hint())

    def glide_to(self, index: int, animate: bool = True) -> None:
        self._anim.stop()
        if animate and self.isVisible():
            self._anim.setStartValue(self._pos)
            self._anim.setEndValue(float(index))
            self._anim.start()
        else:
            self._pos = float(index)
            self.update()

    def _moved(self, value) -> None:
        self._pos = float(value)
        self.update()

    def _index_at(self, x: float) -> int:
        return min(max(int(x // self.step()), 0), max(self.owner.count() - 1, 0))

    def mousePressEvent(self, e: QMouseEvent) -> None:
        if e.button() == Qt.MouseButton.LeftButton and self.owner.isEnabled():
            self.owner.setCurrentIndex(self._index_at(e.position().x()))
            self.owner.setFocus(Qt.FocusReason.MouseFocusReason)

    def mouseMoveEvent(self, e: QMouseEvent) -> None:  # dragging the knob picks stops as it passes them
        if e.buttons() & Qt.MouseButton.LeftButton and self.owner.isEnabled():
            self.owner.setCurrentIndex(self._index_at(e.position().x()))

    def _paint_segmented(self) -> None:
        n, step = self.owner.count(), self.step()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        enabled = self.owner.isEnabled()
        h = self.SEG_H
        p.setPen(QPen(T.border, 1))
        p.setBrush(T.ctl_off_fill)
        p.drawRoundedRect(QRectF(0.5, 0.5, step * n - 1, h - 1), 11, 11)
        accent = QColor(T.accent)
        tint = QColor(accent)
        tint.setAlpha(44 if enabled else 18)
        p.setPen(QPen(accent if enabled else T.border, 1))
        p.setBrush(tint)
        p.drawRoundedRect(QRectF(3 + self._pos * step, 3, step - 6, h - 6), 8, 8)  # the lit segment, gliding between choices
        font = QFont(self.font())
        for i, text in enumerate(self.owner.texts()):
            active = i == self.owner.currentIndex()
            font.setBold(True)
            p.setFont(font)
            p.setPen(T.accent_text if active and enabled else (T.fg2 if enabled else T.fg3))
            shown = QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, max(8, int(step) - 14))
            p.drawText(QRectF(i * step, 0, step, h), int(Qt.AlignmentFlag.AlignCenter), shown)

    def paintEvent(self, _event) -> None:
        n, step = self.owner.count(), self.step()
        if n == 0:
            return
        if self.segmented():
            self._paint_segmented()
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        enabled = self.owner.isEnabled()
        first, last = step / 2, step * (n - 0.5)
        track = QRectF(first - self.PAD, 0.5, (last - first) + 2 * self.PAD, self.TRACK_H - 1)
        p.setPen(QPen(T.border, 1))
        p.setBrush(T.select)
        p.drawRoundedRect(track, self.TRACK_H / 2, self.TRACK_H / 2)
        knob_x = first + self._pos * step
        if self._pos > 0:  # the part of the track up to the knob is filled with the brand gradient
            fill = QRectF(track.left(), track.top(), knob_x - track.left() + self.KNOB / 2 + 2, track.height())
            grad = QLinearGradient(track.left(), 0, track.right(), 0)
            for stop, col in zip((0.0, 0.5, 1.0), T.grad):
                grad.setColorAt(stop, col if enabled else T.select)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(grad)
            p.drawRoundedRect(fill, self.TRACK_H / 2, self.TRACK_H / 2)
        cy = self.TRACK_H / 2
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(n):  # a dot at every stop the knob is not on or past
            if i > self._pos + 0.01:
                p.setBrush(T.fg3)
                p.drawEllipse(QPointF(first + i * step, cy), 2.0, 2.0)
        p.setBrush(QColor("#ffffff") if enabled else T.fg3)
        p.drawEllipse(QPointF(knob_x, cy), self.KNOB / 2, self.KNOB / 2)
        font = QFont(self.font())
        for i, text in enumerate(self.owner.texts()):
            active = i == self.owner.currentIndex()
            font.setBold(active)
            p.setFont(font)
            p.setPen(T.fg if active and enabled else T.fg3)
            rect = QRectF(i * step, self.TRACK_H + 6, step, self.fontMetrics().height() + 2)
            shown = QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, max(8, int(step) - 4))  # a squeezed step
            p.drawText(rect, int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop), shown)


class StageSwitch(QWidget):
    """A sliding switch with two to four stops ("Default / Fast / Fastest / None"): the multi-choice sibling of
    SwitchToggle, and a drop-in for a QComboBox (addItem, currentIndex, currentText, currentData, setCurrentText,
    findData, currentIndexChanged ...). Each stop can carry a description, shown under the switch for the stop
    that is selected."""

    currentIndexChanged = Signal(int)
    currentTextChanged = Signal(str)
    valueChanged = Signal(int)  # when the stops carry numbers: lets it stand in for a QSpinBox

    def __init__(self, parent: QWidget | None = None, describe: str = "right", compact: bool = False):
        """`describe`: where the selected stop's description goes, "right" (the switch stays centred beside it) or
        "below". `compact`: narrow steps, for a switch with a dozen or more short stops."""
        super().__init__(parent)
        self.compact = compact
        self._items: list[tuple[str, object, str]] = []  # (text, data, description)
        self._index = -1
        self._side = describe == "right"
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        # "below" fills the width it is given, so the switch and its description share one centre line
        self.setSizePolicy(QSizePolicy.Policy.Maximum if self._side else QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Maximum)
        lay = self._lay = QHBoxLayout(self) if self._side else QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16 if self._side else 6)
        self._track = self._make_track()
        self._desc = hint("")
        self._desc.setVisible(False)
        if self._side:
            lay.addWidget(self._track, 0, Qt.AlignmentFlag.AlignVCenter)
            lay.addWidget(self._desc, 1, Qt.AlignmentFlag.AlignVCenter)
        else:
            self._desc.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
            lay.addWidget(self._track, 0, Qt.AlignmentFlag.AlignHCenter)
            lay.addWidget(self._desc)

    def _make_track(self) -> QWidget:
        return _StageTrack(self)

    # ---- the QComboBox-like surface -----------------------------------------------------------
    def addItem(self, text: str, data=None, description: str = "") -> None:
        self._items.append((text, text if data is None else data, description))
        if description and self._side:  # room for the description beside the switch
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        if self._index < 0:
            self._index = 0
        self._track.updateGeometry()
        self._align()
        self._refresh(animate=False)

    def _align(self) -> None:
        """Below its label a segmented pill sits at the left with its description; a long slider stays centred."""
        if self._side:
            return
        left = getattr(self._track, "segmented", lambda: False)()
        h = Qt.AlignmentFlag.AlignLeft if left else Qt.AlignmentFlag.AlignHCenter
        self._lay.setAlignment(self._track, h)
        self._desc.setAlignment(h | Qt.AlignmentFlag.AlignTop)

    def addItems(self, texts) -> None:
        for t in texts:
            self.addItem(t)

    def texts(self) -> list[str]:
        return [t for t, _d, _x in self._items]

    def count(self) -> int:
        return len(self._items)

    def currentIndex(self) -> int:
        return self._index

    def currentText(self) -> str:
        return self._items[self._index][0] if self._index >= 0 else ""

    def currentData(self):
        return self._items[self._index][1] if self._index >= 0 else None

    def findData(self, data) -> int:
        return next((i for i, (_t, d, _x) in enumerate(self._items) if d == data), -1)

    def findText(self, text: str) -> int:
        return next((i for i, (t, _d, _x) in enumerate(self._items) if t == text), -1)

    def setCurrentText(self, text: str) -> None:
        if (i := self.findText(text)) >= 0:
            self.setCurrentIndex(i)

    def setCurrentIndex(self, index: int) -> None:
        if not 0 <= index < len(self._items) or index == self._index:
            return
        self._index = index
        self._refresh()
        self.currentIndexChanged.emit(index)
        self.currentTextChanged.emit(self.currentText())
        if isinstance(self.currentData(), int):
            self.valueChanged.emit(self.currentData())

    def value(self) -> int:
        """The number the selected stop stands for (stops built with numbers as their data)."""
        data = self.currentData()
        return data if isinstance(data, int) else 0

    def setValue(self, n: int) -> None:
        """Select the stop nearest to this number (the lower one on a tie)."""
        nums = [(abs(d - n), d, i) for i, (_t, d, _x) in enumerate(self._items) if isinstance(d, int)]
        if nums:
            self.setCurrentIndex(min(nums)[2])

    def description(self) -> str:
        return self._items[self._index][2] if self._index >= 0 else ""

    # ---- inside ---------------------------------------------------------------------------------
    def _refresh(self, animate: bool = True) -> None:
        self._track.glide_to(max(self._index, 0), animate)
        text = self.description()
        self._desc.setText(text)
        self._desc.setVisible(bool(text))
        self._track.update()

    def keyPressEvent(self, e: QKeyEvent) -> None:
        step = {Qt.Key.Key_Left: -1, Qt.Key.Key_Up: -1, Qt.Key.Key_Right: 1, Qt.Key.Key_Down: 1}.get(e.key())
        if step is None:
            super().keyPressEvent(e)
        else:
            self.setCurrentIndex(min(max(self._index + step, 0), self.count() - 1))

    def changeEvent(self, e) -> None:
        super().changeEvent(e)
        if e.type() == QEvent.Type.EnabledChange:
            self._track.update()


class _StepTrack(QWidget):
    """The painted part of a StepSwitch: a pill with the current value in the middle and a chevron at each end."""

    H, ARROW_W = 30, 32

    def __init__(self, owner: "StageSwitch"):
        super().__init__(owner)
        self.owner = owner
        self._hover = 0  # -1 over the left chevron, +1 over the right one
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(self._value_font())
        widest = max((fm.horizontalAdvance(t) for t in self.owner.texts()), default=40)
        return QSize(max(150, widest + 2 * self.ARROW_W + 16), self.H)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def _value_font(self) -> QFont:
        font = QFont(self.font())
        font.setBold(True)
        return font

    def glide_to(self, _index: int, _animate: bool = True) -> None:  # a step is instant: just repaint
        self.update()

    def _zone(self, x: float) -> int:
        return -1 if x < self.ARROW_W else 1 if x > self.width() - self.ARROW_W else 0

    def _can(self, step: int) -> bool:
        return self.owner.isEnabled() and 0 <= self.owner.currentIndex() + step < self.owner.count()

    def _step(self, step: int) -> None:
        if self._can(step):
            self.owner.setCurrentIndex(self.owner.currentIndex() + step)

    def mousePressEvent(self, e: QMouseEvent) -> None:
        if e.button() == Qt.MouseButton.LeftButton and self.owner.isEnabled():
            self.owner.setFocus(Qt.FocusReason.MouseFocusReason)
            if zone := self._zone(e.position().x()):
                self._step(zone)

    def mouseMoveEvent(self, e: QMouseEvent) -> None:
        zone = self._zone(e.position().x())
        if zone != self._hover:
            self._hover = zone
            self.update()

    def leaveEvent(self, _e) -> None:
        self._hover = 0
        self.update()

    def wheelEvent(self, e: QWheelEvent) -> None:
        if delta := e.angleDelta().y():
            self._step(1 if delta > 0 else -1)
            e.accept()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        enabled = self.owner.isEnabled()
        pill = QRectF(0.5, 0.5, self.width() - 1, self.H - 1)
        focused = self.owner.hasFocus() and enabled
        p.setPen(QPen(T.accent_text if focused else T.border, 1.5 if focused else 1))
        p.setBrush(T.select)
        p.drawRoundedRect(pill, self.H / 2, self.H / 2)
        for side in (-1, 1):  # a soft disc behind the chevron under the pointer
            if self._hover == side and self._can(side):
                x = 4 if side < 0 else self.width() - self.ARROW_W + 4
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(T.border)
                p.drawEllipse(QRectF(x, 4, self.ARROW_W - 8, self.H - 8))
        cy = self.H / 2
        for side in (-1, 1):
            cx = self.ARROW_W / 2 if side < 0 else self.width() - self.ARROW_W / 2
            usable = self._can(side)
            colour = (T.fg if self._hover == side else T.fg2) if usable else T.fg3
            p.setPen(QPen(colour, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.setBrush(Qt.BrushStyle.NoBrush)
            tip, tail = cx + 3 * side, cx - 3 * side  # the point of the chevron faces its own end
            path = QPainterPath(QPointF(tail, cy - 5))
            path.lineTo(tip, cy)
            path.lineTo(tail, cy + 5)
            p.drawPath(path)
        p.setFont(self._value_font())
        p.setPen(T.fg if enabled else T.fg3)
        text_rect = QRectF(self.ARROW_W, 0, self.width() - 2 * self.ARROW_W, self.H)
        p.drawText(text_rect, int(Qt.AlignmentFlag.AlignCenter), self.owner.currentText())


class StepSwitch(StageSwitch):
    """A StageSwitch for a long ladder of values (a dozen speeds, sixteen connection counts): instead of a track with a
    stop for each, one pill shows the value with a chevron at each end to step down or up. The same API and signals
    as StageSwitch, so it drops in wherever one is used (and is saved the same way). The selected value's
    description sits centred underneath."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, describe="below")

    def _make_track(self) -> QWidget:
        return _StepTrack(self)


class RevealDelegate(QStyledItemDelegate):
    """Lets a list's top-level rows fade in one after another (`stagger`), so a freshly filled list ripples into place
    rather than appearing whole. It works on a tree and on a table. It only changes how rows are painted: no item
    data is touched."""

    SOFT = 48  # px: the soft edge of a left-to-right wipe

    def __init__(self, view: QAbstractItemView):
        super().__init__(view)
        self._view = view
        self._alpha: dict[int, float] = {}  # top-level row -> how visible it is now (absent = fully)
        self._rows: dict[tuple[int, int], tuple[float | None, float]] = {}  # (game, track) -> (wipe front, opacity)
        self._anims: list[QVariantAnimation] = []
        self._timers: list[QTimer] = []  # one per row, owned here: they die with the view and never fire on a dead row
        self._flash: dict[int, tuple[QColor, float]] = {}  # top-level row -> (tint, how strong it still is)
        self._flash_anims: dict[int, QVariantAnimation] = {}
        self._leaving: tuple[QVariantAnimation, list[int], Callable[[], None]] | None = None

    def set_row(self, game: int, row: int, front: float | None, alpha: float) -> None:
        """Paint one track row at `alpha`, and only as far right as `front` (viewport x, with a soft edge) if given."""
        self._rows[(game, row)] = (front, alpha)

    def clear_rows(self, game: int | None = None) -> None:
        """Paint a game's track rows normally again (every game's, when none is given)."""
        for key in [k for k in self._rows if game is None or k[0] == game]:
            del self._rows[key]
        self._view.viewport().update()

    def paint(self, painter, option, index) -> None:
        top, track = index, None
        while top.parent().isValid():  # a child row follows the top-level row it belongs to
            track = (top.parent().row(), top.row())
            top = top.parent()
        alpha = self._alpha.get(top.row(), 1.0) if self._alpha else 1.0
        state = self._rows.get(track) if track is not None and self._rows else None
        if state is not None:
            front, own = state
            if front is not None:  # each cell appears as the sweep reaches its left edge
                own *= max(0.0, min(1.0, (front - option.rect.left()) / self.SOFT))
            alpha *= own
        if alpha <= 0.0:
            return
        if track is None and self._flash and (flash := self._flash.get(top.row())) is not None:
            tint = QColor(flash[0])
            tint.setAlphaF(0.30 * flash[1] * min(alpha, 1.0))
            painter.fillRect(option.rect, tint)  # behind the row, so its text stays crisp
        if alpha >= 1.0:
            super().paint(painter, option, index)
            return
        painter.save()
        painter.setOpacity(painter.opacity() * alpha)
        super().paint(painter, option, index)
        painter.restore()

    def stagger(self, rows: int, step: int = 28, cap: int = 12, duration: int = 220, first: int = 0) -> None:
        """Fade in `cap` top-level rows from row `first` (of `rows` in all), each `step` ms after the one before."""
        self.ripple(list(range(first, min(rows, first + cap))), step, duration)

    def ripple(self, rows: list[int], step: int = 28, duration: int = 220, cap: int = 12) -> None:
        """Fade in these top-level rows (at most `cap` of them), each `step` ms after the one before."""
        for anim in self._anims:
            anim.stop()
        for timer in self._timers:
            timer.stop()
            timer.deleteLater()
        self._anims.clear()
        self._timers.clear()
        self._alpha.clear()
        if not motion.on() or not self._view.isVisible() or not self._view.window().isVisible():
            return
        for n, row in enumerate(rows[:cap]):
            self._alpha[row] = 0.0
            anim = QVariantAnimation(self, duration=duration, startValue=0.0, endValue=1.0)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.valueChanged.connect(lambda v, r=row: self._set(r, float(v)))
            anim.finished.connect(lambda r=row: self._set(r, 1.0))
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(anim.start)
            timer.start(n * step)
            self._anims.append(anim)
            self._timers.append(timer)
        self._view.viewport().update()

    def flash(self, row: int, color: QColor, duration: int = 1000) -> None:
        """Wash a top-level row in `color` and let it fade, so a change in one row catches the eye. A row that is
        already flashing starts again."""
        if not motion.on() or not self._view.isVisible() or not self._view.window().isVisible():
            return
        if (old := self._flash_anims.pop(row, None)) is not None:
            old.stop()
        anim = QVariantAnimation(self, duration=duration, startValue=1.0, endValue=0.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        def step(v) -> None:
            self._flash[row] = (color, float(v))
            self._view.viewport().update()

        def done() -> None:
            self._flash.pop(row, None)
            self._flash_anims.pop(row, None)
            self._view.viewport().update()

        anim.valueChanged.connect(step)
        anim.finished.connect(done)
        self._flash_anims[row] = anim
        step(1.0)
        anim.start()

    def fade_out(self, rows: list[int], then: Callable[[], None], duration: int = 200) -> None:
        """Fade these top-level rows away, then call `then` (which really removes them) - so nothing disappears in a
        blink. Without motion, or with nothing to see, `then` runs at once. A removal still fading is finished first."""
        if self._leaving is not None:
            anim, _rows, pending = self._leaving
            self._leaving = None
            anim.stop()
            pending()
        if not rows or not motion.on() or not self._view.isVisible() or not self._view.window().isVisible():
            then()
            return
        anim = QVariantAnimation(self, duration=duration, startValue=1.0, endValue=0.0)
        anim.setEasingCurve(QEasingCurve.Type.InQuad)

        def step(v) -> None:
            for row in rows:
                self._alpha[row] = float(v)
            self._view.viewport().update()

        def done() -> None:
            self._leaving = None
            then()
            for row in rows:  # the rows are gone (or hidden) now; whatever takes their numbers starts fully visible
                self._alpha.pop(row, None)
            self._view.viewport().update()

        anim.valueChanged.connect(step)
        anim.finished.connect(done)
        self._leaving = (anim, rows, done)
        step(1.0)
        anim.start()

    def _set(self, row: int, alpha: float) -> None:
        if alpha >= 1.0:
            self._alpha.pop(row, None)
        else:
            self._alpha[row] = alpha
        self._view.viewport().update()


class ToggleTable(QTableView):
    """A table where Space asks for every selected row to be ticked / unticked, and Delete asks to remove them."""

    rowsToggled = Signal(list)  # view rows
    deletePressed = Signal()
    placeholder = ""  # shown, dimmed, while the table has no rows
    placeholder_icon = ""  # a line icon (see icons.PATHS) drawn above it

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.placeholder and (model := self.model()) is not None and model.rowCount() == 0:
            paint_placeholder(self, self.placeholder, self.placeholder_icon)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            if rows := sorted({ix.row() for ix in self.selectionModel().selectedRows()}):
                self.rowsToggled.emit(rows)
            return
        if event.key() == Qt.Key.Key_Delete and not event.isAutoRepeat():
            self.deletePressed.emit()
            return
        super().keyPressEvent(event)


class PlaceholderTree(QTreeWidget):
    """A tree that shows a dimmed message while it has no rows."""

    placeholder = ""
    placeholder_icon = ""

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.placeholder and self.topLevelItemCount() == 0:
            paint_placeholder(self, self.placeholder, self.placeholder_icon)


class CheckTree(QTreeWidget):
    """A tree where Space asks for the current row to be ticked / unticked."""

    spacePressed = Signal(object)  # the QTreeWidgetItem
    placeholder = ""  # shown, dimmed, while the tree has no rows
    placeholder_icon = ""

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.placeholder and self.topLevelItemCount() == 0:
            paint_placeholder(self, self.placeholder, self.placeholder_icon)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            if (item := self.currentItem()) is not None:
                self.spacePressed.emit(item)
            return
        super().keyPressEvent(event)

class _CornerCap(QWidget):
    """Laid over a modal card: paints the dimmed photo of the app back over the four corners outside the card's 16px curve, with an
    anti-aliased edge (a widget mask is jagged), plus the card's outline. The square content under it shows through everywhere else."""

    def __init__(self, overlay: QWidget):
        super().__init__(overlay)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._img: QImage | None = None
        self._key: tuple | None = None

    def paintEvent(self, _event) -> None:
        ov = self.parentWidget()
        shot = getattr(ov, "_shot", None)
        w, h = self.width(), self.height()
        if shot is None or w < 40 or h < 40:
            return
        dpr = self.devicePixelRatioF()
        key = (w, h, self.x(), self.y(), ov.width(), ov.height(), shot.cacheKey(), dpr, T.card_border.rgba())
        if key != self._key:
            img = QImage(round(w * dpr), round(h * dpr), QImage.Format.Format_ARGB32_Premultiplied)
            img.setDevicePixelRatio(dpr)
            img.fill(0)
            q = QPainter(img)
            q.setRenderHint(QPainter.RenderHint.Antialiasing)
            q.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            q.translate(-self.x(), -self.y())
            q.drawPixmap(ov.rect(), shot)  # what the overlay paints behind the card
            q.fillRect(ov.rect(), QColor(0, 0, 0, 150))
            q.resetTransform()
            shape = QPainterPath()
            shape.addRoundedRect(QRectF(0, 0, w, h), 16, 16)
            q.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut)
            q.fillPath(shape, QColor(0, 0, 0))  # clear the card's own area, edge anti-aliased
            q.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            edge = QPainterPath()
            edge.addRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 15.5, 15.5)
            q.setPen(QPen(T.card_border, 1))
            q.setBrush(Qt.BrushStyle.NoBrush)
            q.drawPath(edge)
            q.end()
            self._img, self._key = img, key
        QPainter(self).drawImage(0, 0, self._img)


class _Chevron(QAbstractButton):
    """A bare chevron (no background), floating beside a modal card to step to the previous (-1) or next (+1) one."""

    def __init__(self, direction: int, parent: QWidget):
        super().__init__(parent)
        self.direction = direction
        self.setFixedSize(44, 44)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # the arrow keys belong to the card; a click here must not take them away
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(255, 255, 255, 255 if self.underMouse() else 190), 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        d = 6.5
        tip = -d if self.direction < 0 else d
        cx, cy = self.width() / 2 + tip / 2, self.height() / 2  # the apex sits half a chevron off centre, so the glyph itself is centred
        p.drawLine(QPointF(cx - tip, cy - d * 1.35), QPointF(cx, cy))
        p.drawLine(QPointF(cx, cy), QPointF(cx - tip, cy + d * 1.35))


class _ModalOverlay(QWidget):
    """The blurred, dimmed photo of the app with a detail card floating on it. A click on the dim area (or Esc) asks to close.
    With stepping on, chevrons either side of the card (and the Left / Right arrow keys) ask for the previous / next card, and `slide`
    animates the change as a swipe."""

    closeRequested = Signal()
    stepRequested = Signal(int)  # -1: the previous card, +1: the next
    SLIDE_MS = 280
    suppresses_tooltips = True  # read by TooltipWrapper: no hover tooltips on the dim area or the chevrons; the card inside keeps its own (see keeps_tooltips)

    def __init__(self, parent: QWidget, detail: QWidget):
        super().__init__(parent)
        self._shot: QPixmap | None = None
        self._k = 1.0
        self.card = QFrame(self)
        self.card.setObjectName("modalCard")
        self._quiet_until = 0.0
        self.card.keeps_tooltips = True  # the card's icon buttons have no words: their tooltip is their label, so it must show
        self.card.tooltips_paused = lambda: time.monotonic() < self._quiet_until  # ...except for a moment after stepping (tooltips.tooltips_blocked)
        T.bind_css(self.card, lambda: f"QFrame#modalCard {{ background: {T.bg.name()}; border: 1px solid {T.card_border.name()}; border-radius: 16px; }}")
        lay = QVBoxLayout(self.card)
        lay.setContentsMargins(1, 1, 1, 1)  # just the card's border: the page's art runs right to the edge
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        detail.hide()  # (a visible widget made parentless flashes up as a window)
        detail.setParent(None)
        self.scroll.setWidget(detail)
        detail.setAutoFillBackground(False)
        lay.addWidget(self.scroll)
        self._clip = QWidget(self)  # while a swipe runs: holds the two snapshots of the card and clips them to it
        self._clip.hide()
        self._cap = _CornerCap(self)  # smooths the card's rounded corners over the square content
        self._stepping = False
        self._swipe: QVariantAnimation | None = None
        self._prev, self._next = _Chevron(-1, self), _Chevron(1, self)
        for button in (self._prev, self._next):
            button.hide()
            button.clicked.connect(lambda _c=False, b=button: self._step(b.direction))
        for key, direction in (("Left", -1), ("Right", 1)):  # (a shortcut, not keyPressEvent: the scroll area would take the arrows)
            QShortcut(QKeySequence(key), self, activated=lambda d=direction: self._step(d), context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.hide()

    def set_stepping(self, on: bool) -> None:
        self._stepping = on
        for button in (self._prev, self._next):
            button.setVisible(on and self.isVisible())
        self._place()

    def _quiet(self) -> None:
        """No hover tooltips inside the card until the swipe has finished and a moment more: a new game slides in under a resting pointer."""
        self._quiet_until = time.monotonic() + (self.SLIDE_MS + 400) / 1000
        QToolTip.hideText()

    def _step(self, direction: int) -> None:
        if self._stepping:
            self._quiet()
            self.stepRequested.emit(direction)

    def _finish_swipe(self) -> None:
        if self._swipe is not None:
            swipe, self._swipe = self._swipe, None
            swipe.stop()
            for child in self._clip.findChildren(QLabel):
                child.deleteLater()
            self._clip.hide()

    def slide(self, direction: int, change: Callable[[], None]) -> None:
        """Run `change` (which fills the card with the other game) as a swipe: the card as it was slides away to the left (direction +1, the
        next card) or right (-1) while the new one comes in from the opposite side."""
        self._finish_swipe()
        self._quiet()
        w, h = self.card.width(), self.card.height()
        if not (motion.on() and self.isVisible() and w > 40 and h > 40):
            change()
            return
        old = self.card.grab()
        change()
        self.scroll.verticalScrollBar().setValue(0)
        new = self.card.grab()
        self._clip.setGeometry(self.card.geometry())
        labels = []
        for shot in (old, new):
            label = QLabel(self._clip)
            label.setPixmap(shot)
            label.setGeometry(0, 0, w, h)
            label.show()
            labels.append(label)
        self._clip.show()
        self._clip.raise_()
        self._cap.raise_()
        for button in (self._prev, self._next):
            button.raise_()
        swipe = self._swipe = QVariantAnimation(self, duration=self.SLIDE_MS, startValue=0.0, endValue=1.0)
        swipe.setEasingCurve(QEasingCurve.Type.OutCubic)

        def step(t) -> None:
            t = float(t)
            labels[0].move(round(-direction * w * t), 0)
            labels[1].move(round(direction * w * (1 - t)), 0)

        step(0.0)
        swipe.valueChanged.connect(step)
        swipe.finished.connect(self._finish_swipe)
        swipe.start()

    def open(self, shot: QPixmap, animate: bool = True) -> None:
        w, h = shot.width(), shot.height()
        small = shot.scaled(max(1, w // 14), max(1, h // 14), Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self._shot = small.scaled(small.width() * 2, small.height() * 2, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self._finish_swipe()
        self._place()
        self.show()
        for button in (self._prev, self._next):
            button.setVisible(self._stepping)
        self.raise_()
        self.setFocus()
        self.scroll.verticalScrollBar().setValue(0)
        if animate and motion.on():
            motion._fade(self, 0.0, 1.0, 180)

    def _place(self) -> None:
        par = self.parentWidget()
        if par is None:
            return
        self.setGeometry(par.rect())
        w = min(DETAIL_WIDTH + 40, max(320, self.width() - 56))
        h = max(240, self.height() - 56)
        self.card.setGeometry((self.width() - w) // 2, (self.height() - h) // 2, w, h)
        self._cap.setGeometry(self.card.geometry())
        self._clip.setGeometry(self.card.geometry())
        self._cap.raise_()
        mid = self.card.y() + (self.card.height() - self._prev.height()) // 2
        self._prev.move(max(4, self.card.x() - self._prev.width() - 10), mid)
        self._next.move(min(self.width() - self._next.width() - 4, self.card.geometry().right() + 11), mid)
        self._prev.raise_()
        self._next.raise_()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        if self._shot is not None:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawPixmap(self.rect(), self._shot)
        p.fillRect(self.rect(), QColor(0, 0, 0, 150))

    def mousePressEvent(self, event) -> None:
        if not self.card.geometry().contains(event.position().toPoint()):
            self.closeRequested.emit()
        event.accept()

    def wheelEvent(self, event) -> None:
        event.accept()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.closeRequested.emit()
            return
        super().keyPressEvent(event)


class BackdropView(QWidget):
    """The root of a game's or a recomp's page. It paints the game's background art across the top, a little desaturated, and fades it
    into the page's colour as it comes down behind the first card (like the colour wash on the Emulator page, but with the game's own
    picture)."""
    HEIGHT = 400
    artChanged = Signal()  # a different picture (or none): panels that frost it should repaint

    FADE_MS = 450  # how long a picture that arrives late takes to come in

    def __init__(self):
        super().__init__()
        self._src: QPixmap | None = None
        self._cache: tuple[tuple, QPixmap] | None = None
        self._before: QPixmap | None = None  # the picture being faded away from, while one fades in
        self._mix = 1.0  # how far the new picture has come in (1 = all of it)
        self._fade: QVariantAnimation | None = None

    def set_art(self, pix: QPixmap | None, fade: bool = False) -> None:
        """Show a different picture (or none). With `fade` the old one gives way to the new over a moment, for a picture that arrives while
        the page is open; without it the change is at once, as when a page is opened."""
        if self._fade is not None:
            self._fade.stop()
            self._fade = None
        before = self._prepared() if fade and motion.on() and self.isVisible() else None
        self._src = pix if pix is not None and not pix.isNull() else None
        self._cache = None
        self._before, self._mix = before, 1.0
        if before is not None or (fade and motion.on() and self.isVisible()):
            self._mix = 0.0
            self._fade = QVariantAnimation(self, duration=self.FADE_MS, startValue=0.0, endValue=1.0)
            self._fade.setEasingCurve(QEasingCurve.Type.InOutQuad)
            self._fade.valueChanged.connect(self._fade_step)
            self._fade.finished.connect(self._fade_done)
            self._fade.start()
        self.update()
        self.artChanged.emit()

    def _fade_step(self, value) -> None:
        self._mix = float(value)
        self.update()

    def _fade_done(self) -> None:
        self._before, self._mix, self._fade = None, 1.0, None
        self.update()

    def frosted(self, rect: QRect) -> QPixmap:
        """What lies behind `rect` (in this widget's coordinates), blurred: the picture is sampled a little wider than the rect, shrunk and
        stretched back, so its edges blur with what is around them. Where there is no picture it is the page colour."""
        out = QPixmap(rect.size())
        out.fill(T.bg)
        pix = self._prepared()
        wide = rect.adjusted(-24, -24, 24, 24).intersected(pix.rect()) if pix is not None else QRect()
        if pix is None or wide.isEmpty():
            return out
        src = pix.copy(wide)
        small = src.scaled(max(1, src.width() // 9), max(1, src.height() // 9), Qt.AspectRatioMode.IgnoreAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
        blur = small.scaled(src.size(), Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        p = QPainter(out)
        p.drawPixmap(wide.topLeft() - rect.topLeft(), blur)
        p.end()
        return out

    def _prepared(self) -> QPixmap | None:
        if self._src is None or self.width() < 20:
            return None
        w, h = self.width(), self.HEIGHT
        key = (w, self._src.cacheKey(), T.bg.rgb())
        if self._cache is not None and self._cache[0] == key:
            return self._cache[1]
        scaled = self._src.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
        crop = scaled.copy((scaled.width() - w) // 2, int((scaled.height() - h) * 0.3), w, h)
        colour = crop.toImage().convertToFormat(QImage.Format.Format_ARGB32)
        grey = colour.convertToFormat(QImage.Format.Format_Grayscale8).convertToFormat(QImage.Format.Format_ARGB32)
        out = QPixmap(w, h)
        out.fill(Qt.GlobalColor.transparent)
        p = QPainter(out)
        p.drawImage(0, 0, colour)
        p.setOpacity(0.45)  # a little desaturated: the grey copy laid over the colour one
        p.drawImage(0, 0, grey)
        p.setOpacity(1.0)
        page = QColor(T.bg)
        fade = QLinearGradient(0, 0, 0, h)
        for at, alpha in ((0.0, 125), (0.45, 175), (0.8, 240), (1.0, 255)):
            page.setAlpha(alpha)
            fade.setColorAt(at, QColor(page))
        p.fillRect(0, 0, w, h, fade)
        p.end()
        self._cache = (key, out)
        return out

    def paintEvent(self, _event) -> None:
        pix = self._prepared()
        if self._mix >= 1.0 or (pix is None and self._before is None):
            if pix is not None:
                QPainter(self).drawPixmap(0, 0, pix)
            return
        p = QPainter(self)  # part-way through a fade: the old picture under, the new one coming in over it
        if self._before is not None:
            p.setOpacity(1.0 if pix is not None else 1.0 - self._mix)
            p.drawPixmap(0, 0, self._before)
        if pix is not None:
            p.setOpacity(self._mix)
            p.drawPixmap(0, 0, pix)


class ModalStack(QStackedWidget):
    """A list page (0) and a detail page (1). Showing the detail does not replace the list: the app is blurred and dimmed and the
    detail floats on it as a card; clicking outside the card (or Esc) emits `dismissed`. Everything else behaves like a stack, so
    currentIndex() is 1 while the card is up."""

    dismissed = Signal()
    stepped = Signal(int)  # the card's chevrons or arrow keys: -1 for the previous card, +1 for the next

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._detail: QWidget | None = None
        self._overlay: _ModalOverlay | None = None
        self._open = False
        self._stepping = False

    def set_stepping(self, on: bool) -> None:
        """Show chevrons beside the card (and take the Left / Right keys) to go to the previous / next card."""
        self._stepping = on
        if self._overlay is not None:
            self._overlay.set_stepping(on)

    def slide(self, direction: int, change: Callable[[], None]) -> None:
        """Make `change` (which fills the card with another item) as a swipe: the old card goes off one side, the new comes from the other."""
        if self._overlay is not None and self._open:
            self._overlay.slide(direction, change)
        else:
            change()

    def addWidget(self, widget: QWidget) -> int:
        if self.count() == 1 and self._detail is None:
            self._detail = widget
            return super().addWidget(QWidget())  # a stand-in: the real page lives in the card
        return super().addWidget(widget)

    def widget(self, index: int) -> QWidget:
        if index == 1 and self._detail is not None:
            return self._detail
        return super().widget(index)

    def currentIndex(self) -> int:
        return 1 if self._open else super().currentIndex()

    def setCurrentIndex(self, index: int) -> None:
        if index == 1 and self._detail is not None:
            if not self._open:
                self._open = True
                self._show_overlay(animate=True)
            return
        if self._open:
            self._open = False
            if self._overlay is not None:
                self._overlay.hide()
        super().setCurrentIndex(index)

    def _show_overlay(self, animate: bool) -> None:
        host = self.window().centralWidget() if hasattr(self.window(), "centralWidget") else self.window()
        if host is None or self._detail is None:
            return
        if self._overlay is None or self._overlay.parentWidget() is not host:
            self._overlay = _ModalOverlay(host, self._detail)
            self._overlay.closeRequested.connect(self.dismissed)
            self._overlay.stepRequested.connect(self.stepped)
            self._overlay.set_stepping(self._stepping)
        shot = host.grab()
        self._overlay.open(shot, animate)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        if self._open and self._overlay is not None:
            self._overlay.hide()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._open:
            QTimer.singleShot(0, lambda: self._open and self.isVisible() and self._show_overlay(animate=False))



class ScrollRefit(QObject):
    """Keeps a resizable scroll area's widget exactly as tall as its content needs, whenever that changes.

    A QScrollArea works out its widget's height when the area or the widget is resized, not when what is inside changes its minimum height
    by itself (a grid that re-flows into more columns, a page that swaps a tall view for a short one, a card that folds). The widget then
    stays as tall as it once had to be and the area shows a scrollbar nothing needs, on top of the scrolling lists inside the page. On
    every layout change the height is compared with what the content needs now and, if different, the area is told to work it out again."""

    def __init__(self, area):
        super().__init__(area)
        self._area = area
        self._pending = False
        self.fit_to_window = False  # a page that only scrolls when the window is too short for what it truly needs
        area.widget().installEventFilter(self)
        area.viewport().installEventFilter(self)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        kind = event.type()
        if kind == QEvent.Type.LayoutRequest or (kind == QEvent.Type.Resize and obj is self._area.viewport()):
            self.schedule()
        return False

    def schedule(self):
        if not self._pending:
            self._pending = True
            QTimer.singleShot(0, self.refit)

    def set_fit_to_window(self, on: bool) -> None:
        self.fit_to_window = on
        self._apply_fit()
        self.schedule()

    def _apply_fit(self) -> None:
        """With `fit_to_window`: while the page's real minimum fits the window it is made exactly the window's height (so a list on it
        fills the room) and has no scrollbar; once the window is too short the page keeps its minimum and scrolls."""
        area, widget = self._area, self._area.widget()
        if widget is None:
            return
        if not self.fit_to_window:
            if widget.maximumHeight() != 16777215:
                widget.setMaximumHeight(16777215)
            return
        room = area.viewport().height()
        fits = widget.minimumSizeHint().height() <= room
        widget.setMaximumHeight(room if fits else 16777215)
        area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff if fits else Qt.ScrollBarPolicy.ScrollBarAsNeeded)

    def refit(self) -> None:
        self._pending = False
        try:
            widget = self._area.widget()
            if widget is None:
                return
            self._apply_fit()
            need = max(self._area.viewport().height(), widget.minimumSizeHint().height())
            if abs(widget.height() - need) > 1:
                widget.resize(widget.width(), 1)  # (the area's own handling of that resize sets it right, and the scrollbar with it)
        except RuntimeError:  # (the window is closing)
            pass


class _PageLayout(QStackedLayout):
    """Measure wrapping content on the live page only.

    Qt asks the layout directly for height-for-width. The stock stack measures
    hidden pages too, even with Ignored size policies and a custom sizeHint.
    """

    def hasHeightForWidth(self) -> bool:
        page = self.currentWidget()
        return page is not None and page.hasHeightForWidth()

    def heightForWidth(self, width: int) -> int:
        page = self.currentWidget()
        return page.heightForWidth(width) if page is not None else -1


class SizedStack(QFrame):
    """A stack that is only as tall as the page showing (a plain one is as tall as its tallest page).

    A page marked compact (property "compact") also gets its height pinned to its content, so whatever sits below
    the stack follows the cards up and down as they fold. Pages that hold a list meant to fill the space
    (Download, Organize) are left to grow."""

    _MAX = 16777215  # QWIDGETSIZE_MAX

    VEIL_MS, VEIL_LIFT = 200, 10  # how long the old page takes to dissolve, and how far it drifts meanwhile

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._pages = _PageLayout(self)
        self._pages.setContentsMargins(0, 0, 0, 0)
        self._pages.currentChanged.connect(lambda _i: self._fit())
        self._veil: motion.FadeVeil | None = None
        self._veil_dir = -1  # -1 drifts up, +1 down

    def addWidget(self, widget):
        return self._pages.addWidget(widget)

    def currentWidget(self):
        return self._pages.currentWidget()

    def count(self):
        return self._pages.count()

    def setCurrentWidget(self, widget: QWidget, direction: int = -1) -> None:
        """Switch pages. The page being left is photographed first and laid over the new one, then fades and drifts
        away, so the change is a dissolve instead of a cut. `direction` is which way it drifts: up (-1) when the new
        page is further down the sidebar, down (+1) when it is further up, so the motion says where you went.
        (The photo is not interactive: the new page works at once.)"""
        self._veil_dir = -1 if direction <= 0 else 1
        shot = None
        if (widget is not self.currentWidget() and self.currentWidget() is not None and motion.on()
                and self.isVisible() and self.window().isVisible() and not self.window().isMinimized()):
            self._end_veil()
            shot = self.grab()
        if widget is self.currentWidget():
            self._fit()
        else:
            self._pages.setCurrentWidget(widget)  # currentChanged runs _fit once
        if shot is not None and not shot.isNull():
            self._start_veil(shot)

    def _start_veil(self, shot: QPixmap) -> None:
        if self._veil is None:
            self._veil = motion.FadeVeil(self)
            self._veil_anim = QVariantAnimation(self, duration=self.VEIL_MS, startValue=0.0, endValue=1.0)
            self._veil_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._veil_anim.valueChanged.connect(self._veil_step)
            self._veil_anim.finished.connect(self._end_veil)
        dpr = shot.devicePixelRatio() or 1.0
        self._veil.setPixmap(shot)
        self._veil.setGeometry(0, 0, round(shot.width() / dpr), round(shot.height() / dpr))
        self._veil.setOpacity(1.0)
        self._veil.raise_()
        self._veil.show()
        self._veil_anim.start()

    def _veil_step(self, value) -> None:
        t = float(value)
        self._veil.setOpacity(1.0 - t)
        self._veil.move(0, round(self.VEIL_LIFT * t) * self._veil_dir)

    def _end_veil(self) -> None:
        if self._veil is not None:
            self._veil_anim.stop()
            self._veil.hide()
            self._veil.move(0, 0)
            self._veil.setPixmap(QPixmap())

    def _fit(self) -> None:
        motion.release_scroll_hold(self)  # a new page has new content: the old page's held scroll range doesn't apply
        current = self.currentWidget()
        for i in range(self.count()):
            page = self._pages.widget(i)
            page.setSizePolicy(QSizePolicy.Policy.Preferred,
                               QSizePolicy.Policy.Preferred if page is current else QSizePolicy.Policy.Ignored)
        self.refit()

    def refit(self) -> None:
        """Re-measure the visible page and size the stack to it."""
        page = self.currentWidget()
        lay = page.layout() if page is not None else None
        if lay is None or not page.property("compact"):
            self.setMinimumHeight(0)
            self.setMaximumHeight(self._MAX)
            self.updateGeometry()
            return
        lay.activate()
        width = max(self.width(), 1)
        need = lay.totalHeightForWidth(width) if lay.hasHeightForWidth() else lay.totalSizeHint().height()
        need = max(need, lay.totalMinimumSize().height())
        if self.minimumHeight() != need or self.maximumHeight() != need:
            self.setFixedHeight(need)
        self.updateGeometry()

    def event(self, e) -> bool:
        done = super().event(e)
        if e.type() in (QEvent.Type.LayoutRequest, QEvent.Type.Resize):
            self.refit()
        return done

    def sizeHint(self) -> QSize:
        page = self.currentWidget()
        return page.sizeHint() if page is not None else super().sizeHint()

    def minimumSizeHint(self) -> QSize:
        page = self.currentWidget()
        return page.minimumSizeHint() if page is not None else super().minimumSizeHint()
