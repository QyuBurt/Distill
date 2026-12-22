"""A settings page as a list of settings, not a stack of paragraphs.

A section is a titled card of rows. A row says what a setting is in a short title, what it does or where it stands in one dimmed
line, and puts its control on the right: a switch, a number, a symbol button. Anything that needs the full width (a folder box) goes
underneath. Long explanations belong in a tooltip, so the page stays quiet until someone hovers for more.

Buttons here are symbols with their words in the tooltip (see widgets.symbolize), like the rest of the app. Colours all come from the
theme, so the page follows a change of look without anything extra.
"""
from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from . import icons
from .theme import T
from .widgets import StatusLabel, hint, symbolize

ROW_PAD_H = 18  # the same inset as a Card's body
ROW_PAD_V = 13
FULL_AT = 0.9  # a meter this full turns to the warning colour


def icon_button(name: str, tip: str, danger: bool = False, width: int = 40, label: str = "") -> QPushButton:
    """A button that is only a symbol (`name` is an icons.PATHS name). `tip` is what it does, as its tooltip; its accessible name is
    `label`, or `tip` without any trailing dots when there is none."""
    return symbolize(QPushButton(label or tip), name, tip, width=width, danger=danger)


def info_mark(tip: str) -> QLabel:
    """A small 'more about this' symbol that explains itself on hover: for the detail a row's dimmed line has no room for."""
    mark = QLabel()
    mark.setFixedSize(22, 22)
    mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
    mark.setToolTip(tip)
    mark.setAccessibleName("More about this")
    T.bind(mark, lambda: mark.setPixmap(icons.pixmap("info", T.fg3, 16)))
    return mark


def lead(widget: QWidget, width: int = 116) -> QWidget:
    """`widget` at the left of a fixed-width slot, so the words of the rows that follow it line up (a column of source chips)."""
    slot = QWidget()
    slot.setFixedWidth(width)
    lay = QHBoxLayout(slot)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.addWidget(widget, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    lay.addStretch(1)
    return slot


def gap(width: int = 40) -> QWidget:
    """Empty room as wide as an icon button, so controls in rows with and without one still line up."""
    spacer = QWidget()
    spacer.setFixedWidth(width)
    return spacer


class QuietStatus(StatusLabel):
    """A status line that takes no room while it has nothing to say (a changing message under a row, such as an import's progress)."""

    def __init__(self, text: str = ""):
        super().__init__(text)
        self.setObjectName("hint")
        self.setWordWrap(True)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setVisible(bool(text))

    def setText(self, text: str) -> None:  # noqa: N802 - Qt's name
        super().setText(text)
        self.setVisible(bool(text))


def set_symbol(button: QPushButton, name: str, tip: str, danger: bool = False, label: str = "") -> None:
    """Change the symbol and the words of a symbol button that does two things in turn (Import, then Stop while it runs)."""
    symbolize(button, name, tip, width=button.width(), danger=danger)
    button.setAccessibleName(label or tip.rstrip(".\u2026 ") or tip)


def retarget_symbol(button: QPushButton, name: str, tip: str, danger: bool = False, label: str = "") -> None:
    """Swap the symbol, tooltip and name of a symbol button IN PLACE. Unlike set_symbol it leaves the button's size and style alone, so it is
    safe on a button that is folded away at the moment (a width of zero would otherwise be pinned into it)."""
    def paint() -> None:
        colour = "#ffffff" if button.property("accent") else (T.bad if danger else T.fg)
        glyph = QIcon()
        glyph.addPixmap(icons.pixmap(name, colour, 18), QIcon.Mode.Normal)
        glyph.addPixmap(icons.pixmap(name, T.disabled_fg, 18), QIcon.Mode.Disabled)
        button.setIcon(glyph)

    T.bind(button, paint)  # replaces the look it had
    button.setToolTip(tip)
    button.setAccessibleName(label or tip.split(":")[0].rstrip(".\u2026 ") or tip)


class UsageMeter(QWidget):
    """A slim bar for how much of an allowance is used. With no allowance (limit 0) only the empty track shows."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._ratio = 0.0
        self._off = True
        self.setFixedHeight(5)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_usage(self, used: int, limit: int) -> None:
        self._off = limit <= 0
        self._ratio = 0.0 if self._off else max(0.0, min(1.0, used / limit))
        self.update()

    def ratio(self) -> float:
        return self._ratio

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        box = QRectF(self.rect())
        radius = box.height() / 2
        painter.setBrush(QColor(T.border))
        painter.drawRoundedRect(box, radius, radius)
        if self._off or self._ratio <= 0:
            return
        painter.setBrush(QColor(T.warn if self._ratio >= FULL_AT else T.accent))
        width = max(box.height(), box.width() * self._ratio)  # a sliver stays visible however little is used
        painter.drawRoundedRect(QRectF(box.x(), box.y(), width, box.height()), radius, radius)


def _rule() -> QWidget:
    """A hairline between rows, inset the way the rows' contents are."""
    holder = QWidget()
    lay = QHBoxLayout(holder)
    lay.setContentsMargins(ROW_PAD_H, 0, ROW_PAD_H, 0)
    line = QFrame()
    line.setFixedHeight(1)
    T.bind_css(line, lambda: f"background: {T.card_border.name()}; border: none;")
    lay.addWidget(line)
    return holder


class SettingRow(QWidget):
    """One setting. `title` names it; `text` (or a label of your own in `text_label`, whose words the page changes as things happen)
    is the dimmed line under it; `lead` stands before them (a source's chip); `controls` sit on the right; `under` goes beneath the
    words (a usage meter); `below` takes the whole width under everything (a folder box)."""

    def __init__(self, title: str = "", text: str = "", *, lead: QWidget | None = None, controls: Iterable[QWidget] = (),
                 under: QWidget | None = None, below: QWidget | None = None, text_label: QLabel | None = None, compact: bool = False):
        super().__init__()
        outer = QVBoxLayout(self)
        pad = 8 if compact else ROW_PAD_V  # a long list of one-line rows (the sidebar's tools) sits closer together
        outer.setContentsMargins(ROW_PAD_H, pad, ROW_PAD_H, pad)
        outer.setSpacing(10)
        top = QHBoxLayout()
        top.setSpacing(12)
        if lead is not None:
            top.addWidget(lead, 0, Qt.AlignmentFlag.AlignVCenter)
        words = QVBoxLayout()
        words.setSpacing(3)
        self.title = QLabel(title)
        if not title:
            self.title.hide()  # (never setVisible(True) here: the label has no parent yet, so that would flash it up as a window of its own)
        T.bind_css(self.title, lambda: f"color: {T.fg.name()}; font-weight: 600;")
        self.text = text_label if text_label is not None else hint(text)
        if text_label is None:  # a label of the page's own keeps whatever visibility it has (a status line that hides while empty)
            if not text:
                self.text.hide()
        words.addWidget(self.title)
        words.addWidget(self.text)
        if under is not None:
            words.addSpacing(5)
            words.addWidget(under)
        top.addLayout(words, 1)
        right = QHBoxLayout()
        right.setSpacing(8)
        for control in controls:
            right.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addLayout(right)
        outer.addLayout(top)
        if below is not None:
            outer.addWidget(below)


class SettingsSection(QWidget):
    """A heading (with an optional symbol, a one-line note and small tools at its right) over a card of rows."""

    def __init__(self, title: str, icon: str = "", note: str = "", note_tip: str = "", tools: Iterable[QWidget] = ()):
        super().__init__()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)
        head = QHBoxLayout()
        head.setContentsMargins(4, 0, 0, 0)
        head.setSpacing(9)
        icon = icon or icons.icon_for_title(title) or ""  # as a Card does: by the words of the title
        glyph = QLabel()
        glyph.setFixedSize(18, 18)  # the slot is kept without a symbol, so every heading's words start at the same place
        if icon:
            T.bind(glyph, lambda glyph=glyph: glyph.setPixmap(icons.pixmap(icon, T.accent_text, 18)))
        head.addWidget(glyph)
        label = QLabel(title)
        label.setObjectName("cardTitle")
        head.addWidget(label)
        head.addStretch(1)
        for tool in tools:
            head.addWidget(tool)
        outer.addLayout(head)
        if note:
            line = hint(note, tip=note_tip)
            line.setContentsMargins(4, 0, 0, 0)
            outer.addWidget(line)
        self.card = QFrame()
        self.card.setObjectName("card")
        self.rows = self.lay = QVBoxLayout(self.card)  # (`lay`: what the Settings search reads, as it does a Card's)
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.rows.setSpacing(0)
        outer.addWidget(self.card)
        self._count = 0

    def hide_card(self) -> "SettingsSection":
        """A heading with its note and tools but no rows of its own (the rows that follow are sections of their own)."""
        self.card.hide()
        return self

    def add(self, row: QWidget) -> QWidget:
        """Put a row in the card, with a hairline between it and the one above."""
        if self._count:
            self.rows.addWidget(_rule())
        self.rows.addWidget(row)
        self._count += 1
        return row
