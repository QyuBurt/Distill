"""The game a PC recomp plays, as one card on the project's page.

It replaces what used to be four buttons and four paragraphs: "Get the game", "Make copy", "Match game...", "Show my ROM", and the notes
about where the game was found. One card says it all and has one big button:

    no game linked      empty poster, "No game linked yet", [Match game]
    on a source         the poster, the name, where it is, [Download]
    downloading         a bar with the percent, [Cancel]
    on this PC          the poster, the name, the file, what the project wants, [Make copy] and [+ Update / DLC]
    copying             a bar, [Cancel]

The page decides what to show (distill/recompcard.py has the wording); this file only draws it and says what was pressed.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QMenu, QProgressBar, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from .. import recompcard as cc
from . import icons, motion
from .emu_cards import clear_layout, pill_css
from .theme import T
from .widgets import accent_button, SegmentedStrip, symbolize

POSTER = QSize(92, 130)  # the game's cover, 7:10 like the grid's posters

_TONES = {"ok": lambda: T.ok, "accent": lambda: T.accent_text, "warn": lambda: T.warn, "bad": lambda: T.bad, "muted": lambda: T.fg3}
_PHASE_TONE = {cc.NONE: "muted", cc.REMOTE: "accent", cc.DOWNLOADING: "accent", cc.READY: "ok", cc.LIKELY: "warn", cc.MISMATCH: "bad"}


@dataclass
class CardView:
    """Everything the card shows, worked out by the page."""
    phase: str = cc.NONE
    title: str = ""
    status: str = ""
    place: str = ""  # the folder, or the server, the game is in
    place_tip: str = ""  # the whole path
    poster: QPixmap | None = None
    chips: list[tuple[str, str]] = field(default_factory=list)  # what the project wants: (text, tone)
    chips_tip: str = ""
    extras: list[tuple[str, str]] = field(default_factory=list)  # short lines: (tone, text)
    action: str = ""  # what the big button does: 'match' | 'download' | 'cancel' | 'copy' | 'cancel_copy' | '' (no button)
    action_text: str = ""
    action_icon: str = ""  # an icons.PATHS name shown before the words ('' = none)
    progress: float | None = None  # 0..1 while something runs; a negative number = running, length unknown; None = nothing running
    progress_text: str = ""
    can_show: bool = False  # the game's file can be shown in its folder
    addons_text: str = ""  # '' = no update / DLC button
    matched: bool = False  # the player chose this game (the change button then says so)
    auto: bool = False  # Distill was sure which game it is and matched it by itself (the change button says so)
    can_confirm: bool = False  # the card offers "Mark as correct" (a file that is only probably the right game, or looks wrong to the check)
    marked: bool = False  # the player marked it correct with that button (the same button then takes it back)


class _Elided(QLabel):
    """One line that is cut with '...' in the middle when the card is narrow (a long path), whole in its tooltip."""

    def __init__(self) -> None:
        super().__init__()
        self._full = ""
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(40)

    def set_full(self, text: str, tip: str = "") -> None:
        self._full = text
        self.setToolTip(tip or text)
        self._cut()

    def _cut(self) -> None:
        super().setText(self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideMiddle, max(self.width() - 2, 40)))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._cut()


class GameCard(QFrame):
    actionRequested = Signal(str)  # the big button was pressed: its action key
    matchRequested = Signal()  # the swap button: choose another game
    confirmRequested = Signal()  # the tick button: this is the right game (or, if it was marked, take that back)
    showRequested = Signal()  # the folder button: show the game's file

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("gameCard")
        T.bind_css(self, lambda: f"QFrame#gameCard {{ background: {T.input.name()}; border: 1px solid {T.card_border.name()}; border-radius: 14px; }}")
        self._action = ""
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 14, 16, 14)
        row.setSpacing(16)
        self.poster = QLabel()
        self.poster.setFixedSize(POSTER)
        self.poster.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.poster.setStyleSheet("background: transparent; border: none;")
        row.addWidget(self.poster, 0, Qt.AlignmentFlag.AlignTop)

        col = QVBoxLayout()
        col.setSpacing(5)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.status = QLabel()  # 'On RomM, not downloaded yet' as a coloured pill
        head.addWidget(self.status, 0, Qt.AlignmentFlag.AlignLeft)
        head.addStretch(1)
        self.swap = QPushButton("Change game")  # (one button: its words move into its tooltip)
        self.swap.setMinimumHeight(34)
        self.swap.clicked.connect(self.matchRequested)
        symbolize(self.swap, "repeat", "Choose another game for this project", width=36)
        self.show_file = QPushButton("Show game file")
        self.show_file.setMinimumHeight(34)
        self.show_file.clicked.connect(self.showRequested)
        symbolize(self.show_file, "folder-open", "Show the game's file in its folder", width=36)
        self.confirm = QPushButton("Mark as correct")  # (icon only, like its neighbours: the words are its tooltip)
        self.confirm.setMinimumHeight(34)
        self.confirm.clicked.connect(self.confirmRequested)
        symbolize(self.confirm, "check", "This is the right game", width=36)
        head.addWidget(SegmentedStrip().add_all(self.confirm, self.swap, self.show_file))  # (they fold in and out; the strip follows)
        col.addLayout(head)

        self.title = QLabel()
        self.title.setWordWrap(True)
        T.bind_css(self.title, lambda: f"font-size: 13pt; font-weight: 700; color: {T.title.name()}; background: transparent;")
        col.addWidget(self.title)
        self.place = _Elided()  # where it is
        T.bind_css(self.place, lambda: f"color: {T.fg3.name()}; background: transparent;")
        col.addWidget(self.place)

        self.chip_box = QWidget()  # what the project wants
        self.chips = QHBoxLayout(self.chip_box)
        self.chips.setContentsMargins(0, 2, 0, 0)
        self.chips.setSpacing(6)
        col.addWidget(self.chip_box)
        self.extras = QVBoxLayout()  # up to a couple of short lines (update found, game files already in its folder)
        self.extras.setSpacing(2)
        col.addLayout(self.extras)
        col.addStretch(1)

        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        T.bind_css(self.bar, lambda: f"QProgressBar {{ border: none; border-radius: 4px; background: {T.border.name()}; }}"
                                     f"QProgressBar::chunk {{ border-radius: 4px; background: {T.gradient_css()}; }}")
        col.addWidget(self.bar)
        self.bar_text = QLabel()
        T.bind_css(self.bar_text, lambda: f"color: {T.fg3.name()}; font-size: 9pt; background: transparent;")
        col.addWidget(self.bar_text)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.primary = accent_button("Match game")  # the one big button
        self.primary.setMinimumHeight(42)
        self.primary.setMinimumWidth(150)
        self.primary.clicked.connect(lambda: self.actionRequested.emit(self._action))
        self.addons = QPushButton("Update / DLC")
        self.addons.setIconSize(QSize(14, 14))
        T.bind(self.addons, lambda: self.addons.setIcon(icons.icon("plus", T.fg, 14)))
        self.addons.setMinimumHeight(42)
        self.addons_menu = QMenu(self.addons)
        self.addons.setMenu(self.addons_menu)
        self.addons.setStyleSheet("QPushButton::menu-indicator { image: none; width: 0px; }")
        buttons.addWidget(self.primary)
        buttons.addWidget(self.addons)
        buttons.addStretch(1)
        col.addSpacing(4)
        col.addLayout(buttons)
        row.addLayout(col, 1)
        self.bar.setVisible(False)
        self.bar_text.setVisible(False)
        self.chip_box.setVisible(False)
        self.addons.setVisible(False)
        self.show_file.setVisible(False)
        self.confirm.setVisible(False)

    # ---- painting -------------------------------------------------------------------------------------------
    def paint(self, v: CardView, animate: bool = False) -> None:
        tone = _TONES[_PHASE_TONE.get(v.phase, "muted")]()
        self.status.setText(v.status)
        self.status.setStyleSheet(pill_css(tone))
        self.title.setText(v.title)
        self.place.set_full(v.place, v.place_tip)
        self.place.setVisible(bool(v.place))
        if v.poster is not None:
            self.poster.setPixmap(v.poster)
        self.chip_box.setToolTip(v.chips_tip)
        clear_layout(self.chips)
        if v.chips:
            caption = QLabel("Wants")
            caption.setStyleSheet(f"color: {T.fg3.name()}; font-size: 9pt; background: transparent;")
            self.chips.addWidget(caption)
            for text, kind in v.chips[:5]:
                chip = QLabel(text)
                chip.setStyleSheet(pill_css(_TONES.get(kind, _TONES["muted"])()))
                self.chips.addWidget(chip)
            self.chips.addStretch(1)
        self.chip_box.setVisible(bool(v.chips))
        clear_layout(self.extras)
        for kind, text in v.extras[:2]:
            line = QLabel(text)
            line.setWordWrap(True)
            line.setStyleSheet(f"color: {_TONES.get(kind, _TONES['muted'])().name()}; font-size: 9pt; background: transparent;")
            self.extras.addWidget(line)
        self._action = v.action
        self.primary.setText(v.action_text)
        self.primary.setEnabled(bool(v.action))
        self.primary.setIcon(icons.icon(v.action_icon, "#ffffff", 18) if v.action_icon and v.action not in ("cancel", "cancel_copy") else QIcon())
        self.primary.setIconSize(QSize(18, 18))
        self.primary.setProperty("accent", v.action not in ("cancel", "cancel_copy"))  # a running job's Cancel is a plain button
        self.primary.style().unpolish(self.primary)
        self.primary.style().polish(self.primary)
        self.primary.setVisible(bool(v.action))
        self.set_progress(v.progress, v.progress_text, animate)
        motion.set_visible(self.show_file, v.can_show, axis="width", animate=animate)
        motion.set_visible(self.confirm, v.can_confirm or v.marked, axis="width", animate=animate)
        self.confirm.setToolTip("You marked this as the right game. Click to take that back." if v.marked
                                else "Mark this as the right game (the chip on the poster turns to a green tick)")
        self.swap.setToolTip("You chose this game. Choose another." if v.matched else "Distill matched this game by itself. Wrong? Choose another." if v.auto
                             else "Choose another game for this project")
        motion.set_visible(self.addons, bool(v.addons_text) and v.progress is None, axis="width", animate=animate)
        if v.addons_text:
            self.addons.setText(v.addons_text)

    def set_progress(self, frac: float | None, text: str = "", animate: bool = False) -> None:
        """The bar under the game's details: only while something runs. Called often while a download comes in, so it only moves the bar."""
        running = frac is not None
        if running:
            if frac < 0:
                self.bar.setRange(0, 0)  # busy, length unknown
            else:
                self.bar.setRange(0, 100)
                self.bar.setValue(int(max(0.0, min(1.0, frac)) * 100))
            self.bar_text.setText(text)
        motion.set_visible(self.bar, running, axis="height", animate=animate)
        motion.set_visible(self.bar_text, running and bool(text), axis="height", animate=animate)
