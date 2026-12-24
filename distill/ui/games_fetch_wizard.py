"""The Games page's "Fetch media..." wizard: choose platforms, choose what to collect, look it over, go. Four steps:

  1. Platforms    which of the library's platforms to fetch for (or just the games that were selected)
  2. What         game details, covers, backgrounds, discs and cartridges, screenshots, EmuMovies videos, each with how many are missing
  3. Review       a table of what will be fetched for each platform, and whether to look again for what wasn't found before
  4. Progress     a bar, what is being fetched, what has been found; Pause / Stop

What is missing is worked out on a worker thread (fetchjob.scan) as soon as the wizard opens, once for everything; ticking platforms and kinds
afterwards only filters that answer, so nothing here ever reads the media folder on the UI thread (the old window did, per game, on every
click, and froze on a big library). The run itself belongs to the Games page (a FetchJob), not to this window: closing the window leaves it
going, the bar along the bottom of the main window shows where it is, and the wizard can be opened again to pause or stop it.
"""
from __future__ import annotations

import threading
from collections import Counter
from typing import Callable

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QProgressBar, QPushButton,
                               QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget)

from .. import artprogress, emumovies, fetchjob, fetchprefs
from .. import mediascrape as ms
from .. import videofetch as vf
from . import icons, motion
from .frameless import FramelessDialog, hairline
from .games_fetch_progress import ProgressTree
from .games_widgets import ElideLabel
from .theme import T
from .widgets import StageSwitch, SwitchToggle, ToggleCheckBox, accent_button, hint, symbolize

Entry = tuple[str, str, str, str]  # (the key the game's pictures are kept under, its name, its platform, its own id)

PLATFORMS, WHAT, REVIEW, PROGRESS = range(4)
STEP_TITLES = {PLATFORMS: "Which platforms?", WHAT: "What do you want to collect?", REVIEW: "Ready to go", PROGRESS: "Fetching"}
STEP_NOTES = {
    PLATFORMS: "Pick the platforms to fetch for. Nothing is downloaded yet: the next steps say what is missing.",
    WHAT: "Tick what to collect. Things a game already has, that you chose, or that you turned off, are never touched.",
    REVIEW: "This is what will be fetched. It runs in the background: the bar along the bottom of the window shows how it is going, and you can keep using Distill.",
    PROGRESS: "Closing this window does not stop the fetching. The bar along the bottom of the window shows where it is; open Fetch media again to pause or stop it.",
}
KIND_ICONS = {ms.DETAILS: "info", "cover": "image", "back": "layout", "disc": "disc", "logo": "image", "shots": "grid", ms.VIDEO: "play", ms.MANUAL: "book"}
# (kind, the words, what it is) in the order a run does them
CHOICES = (
    (ms.DETAILS, "Game details", "Description, developer, publisher, year and genre from LaunchBox, and the link to the game's LaunchBox entry that its pictures come from. Anything you typed is kept."),
    ("cover", "Covers", "Box art from LaunchBox, SteamGridDB (when you have added its key) and the other places you switched on."),
    ("back", "Backgrounds", "The wide picture at the top of a game's page."),
    ("logo", "Logos", "The game's clear logo, shown in place of its name in attract mode."),
    ("disc", "Discs and cartridges", "The game's own disc or cartridge, whichever its platform has."),
    ("shots", "Screenshots", "From LaunchBox, or from the other places you switched on."),
    (ms.VIDEO, "Videos from EmuMovies", "Each platform's video snaps, taken from EmuMovies' set for it. Needs your EmuMovies login (Settings > API keys)."),
    (ms.MANUAL, "Manuals from EmuMovies", "Each game's manual as a PDF, from EmuMovies' manuals for its platform. Around 10 MB each, so for a big library this is a lot of data."),
)
SETS_NOTE = ("Boxes, logos, discs and cartridges come from EmuMovies' set for each platform: one big download per platform (hundreds of MB), matched against your "
             "games, instead of a look-up for every game. Anything the set lacks is looked for the usual way.")
KEEP_NOTE = ("Keep each downloaded set on this computer (it can be several GB in all), so games you add later are matched without downloading again. "
             "Off: only the pictures your games match are kept, and the set is deleted.")
SHORT = {ms.DETAILS: "Details", "cover": "Covers", "back": "Backgrounds", "disc": "Discs", "logo": "Logos", "shots": "Shots", ms.VIDEO: "Videos", ms.MANUAL: "Manuals"}
POLL_MS = 250


def _plural(n: int, word: str) -> str:
    return f"{n:,} {word}" + ("" if n == 1 else "s")


class ChoiceCard(QFrame):
    """One platform, or one kind of thing to collect, as a card like the ones in Game libraries: a tile with a symbol, a title with an optional
    chip (how many are missing), a dimmed line under it, and a switch. Clicking anywhere on the card turns it on or off; a card that is on has
    the accent edge. Used like a checkable button (isChecked / setChecked / toggled)."""
    toggled = Signal(bool)

    def __init__(self, icon: str, title: str, detail: str = "", wrap: bool = False):
        super().__init__()
        self.setObjectName("libRow")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._icon, self._chip_text = icon, ""
        self._down = False
        self.tile = QLabel()
        self.tile.setFixedSize(42, 42)
        self.tile.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title = ElideLabel()
        self.title.set_full_text(title)
        self.title.setToolTip(title)
        T.bind_css(self.title, lambda: f"color: {T.title.name()}; font-weight: 700; font-size: 10.5pt; background: transparent;")
        self.chip = QLabel()
        self.chip.setFixedHeight(22)
        self.chip.setVisible(False)
        self.chip.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._wrap = wrap
        if wrap:  # (a description: it runs over as many lines as it needs)
            self.detail = hint(detail, live=True)
            self.detail.setWordWrap(True)
        else:  # (a line of facts: it gives way at the edge of the card. A plain label asks for its whole width, so a longer count made the grid wider than the window)
            self.detail = ElideLabel()
            self.detail.set_full_text(detail)
            T.bind_css(self.detail, lambda: f"color: {T.fg3.name()}; background: transparent;")
        if not detail:
            self.detail.hide()  # (no setVisible(True) before the card has it: it would flash up as a window of its own)
        self.extra = QVBoxLayout()  # a control that belongs to the card (the video quality), under its description
        self.extra.setContentsMargins(0, 4, 0, 0)
        self.switch = SwitchToggle()
        self.switch.toggled.connect(self._switched)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(self.title, 1)
        head.addWidget(self.chip, 0)
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addLayout(head)
        text.addWidget(self.detail)
        text.addLayout(self.extra)
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 12, 14, 12)
        row.setSpacing(12)
        row.addWidget(self.tile, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addLayout(text, 1)
        row.addWidget(self.switch, 0, Qt.AlignmentFlag.AlignVCenter)
        T.bind(self, self._style)

    # -- like a checkable button
    def isChecked(self) -> bool:
        return self.switch.isChecked()

    def setChecked(self, on: bool) -> None:
        self.switch.setChecked(on)
        self._style()

    def setEnabled(self, on: bool) -> None:  # noqa: N802 - Qt's name
        super().setEnabled(on)
        self.setCursor(Qt.CursorShape.PointingHandCursor if on else Qt.CursorShape.ArrowCursor)
        self._style()

    def _switched(self, on: bool) -> None:
        self._style()
        self.toggled.emit(on)

    # -- words
    def setDetail(self, text: str) -> None:  # noqa: N802
        if self._wrap:
            self.detail.setText(text)
        else:
            self.detail.set_full_text(text)
        self.detail.setVisible(bool(text))

    def add_extra(self, widget: QWidget) -> None:
        """Put a control inside the card, under its words (shown only while the card is on: see set_extra_visible)."""
        self.extra.addWidget(widget)
        self._extra_widget = widget

    def set_extra_visible(self, on: bool) -> None:
        widget = getattr(self, "_extra_widget", None)
        if widget is not None:
            widget.setVisible(on)

    def set_chip(self, text: str, tone: str = "") -> None:
        """The small label at the right of the title ('412 missing'); `tone` is a Theme colour name ('ok', 'warn') or '' for the plain one."""
        self._chip_text, self._tone = text, tone
        self.chip.setText(text)
        self.chip.setVisible(bool(text))
        self._style()

    def text(self) -> str:
        return self._chip_text

    # -- look
    def _style(self) -> None:
        on, usable = self.isChecked(), self.isEnabled()
        accent = QColor(T.accent_text)
        edge = f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 200)" if on and usable else T.card_border.name()
        self.setStyleSheet(f"QFrame#libRow {{ background: {T.card.name()}; border: 1px solid {edge}; border-radius: 14px; }}")
        c = accent if on and usable else QColor(T.fg3)
        self.tile.setStyleSheet(f"background: rgba({c.red()}, {c.green()}, {c.blue()}, {34 if on and usable else 22}); border-radius: 12px;")
        self.tile.setPixmap(icons.pixmap(self._icon, c, 22))
        tone = QColor(getattr(T, getattr(self, "_tone", "") or "", T.fg2)) if getattr(self, "_tone", "") else QColor(T.fg2)
        self.chip.setStyleSheet(f"background: rgba({tone.red()}, {tone.green()}, {tone.blue()}, 28); color: {tone.name()}; border-radius: 9px; "
                                "padding: 1px 10px; font-size: 9pt; font-weight: 600;")

    # -- clicking anywhere on the card
    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt's name
        self._down = event.button() == Qt.MouseButton.LeftButton
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt's name
        if self._down and self.isEnabled() and event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()) \
                and not self.switch.geometry().contains(event.position().toPoint()):
            self.switch.toggle()
        self._down = False
        super().mouseReleaseEvent(event)


class PlatformCard(QFrame):
    """What one platform will get: its name and totals, then a tile for each kind of thing."""

    def __init__(self, name: str, games: int, amounts: list[tuple[str, int]]):
        super().__init__()
        self.setObjectName("platformCard")
        T.bind_css(self, lambda: f"QFrame#platformCard {{ background: {T.card.name()}; border: 1px solid {T.card_border.name()}; border-radius: 14px; }}")
        col = QVBoxLayout(self)
        col.setContentsMargins(14, 12, 14, 12)
        col.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(10)
        title = self._label(name, lambda: T.title, "font-size: 10.5pt; font-weight: 700;")
        head.addWidget(title)
        head.addWidget(self._label(_plural(games, "game"), lambda: T.fg3))
        head.addStretch(1)
        head.addWidget(self._label(_plural(sum(n for _k, n in amounts), "item"), lambda: T.fg2, "font-weight: 600;"))
        col.addLayout(head)
        tiles = QHBoxLayout()
        tiles.setSpacing(6)
        for label, n in amounts:
            tile = QFrame()
            tile.setObjectName("amount")
            T.bind_css(tile, lambda: f"QFrame#amount {{ background: rgba({T.fg3.red()}, {T.fg3.green()}, {T.fg3.blue()}, 22); border-radius: 9px; }}")
            box = QVBoxLayout(tile)
            box.setContentsMargins(8, 6, 8, 6)
            box.setSpacing(0)
            box.addWidget(self._label(f"{n:,}", lambda: T.title, "font-weight: 700;"))
            box.addWidget(self._label(label, lambda: T.fg3, "font-size: 9pt;"))
            tiles.addWidget(tile, 1)
        col.addLayout(tiles)

    @staticmethod
    def _label(words: str, colour, extra: str = "") -> QLabel:
        out = QLabel(words)
        T.bind_css(out, lambda: f"color: {colour().name()}; background: transparent; {extra}")
        return out


class FetchWizard(FramelessDialog):
    _scanned = Signal(int, object)  # (which scan, its answer)

    def __init__(self, parent: QWidget, everything: list[Entry], selected: list[Entry] | None, hooks: ms.CoverHooks | None, sgdb_key: str,
                 job: fetchjob.FetchJob | None, start_job: Callable[..., fetchjob.FetchJob], store=None):
        super().__init__(parent, "Fetch media", "download", (760, 700), (600, 560))
        self.hooks, self.sgdb_key, self._start_job, self.store = hooks, sgdb_key, start_job, store
        self.job = job if job is not None and (job.running or job.tally is not None) else None
        self.found_any = False  # something new was fetched while this window was open (so the page should show it)
        self.started = False  # the player pressed Start here: the window closes and the run carries on in the background
        self._everything = everything
        self._selected_keys = {e[0] for e in selected} if selected else set()
        self._systems = Counter()
        seen: set[str] = set()
        for key, _name, system, _gid in everything:
            if key not in seen:
                seen.add(key)
                self._systems[system] += 1
        self._alive = True
        self._scan_id = 0
        self._scan_cancel = threading.Event()
        self._scan: fetchjob.ScanResult | None = None
        self._jobs: list[ms.Job] = []  # what the player has chosen, as jobs
        self.has_login = emumovies.credentials() is not None

        outer = self.content
        self.step_title = QLabel()
        T.bind_css(self.step_title, lambda: f"color: {T.title.name()}; font-size: 17px; font-weight: 700; background: transparent;")
        self.step_note = hint("", live=True)
        self.step_btns: list[QPushButton] = []
        steps = QHBoxLayout()
        steps.setSpacing(4)
        for i, words in enumerate(("Platforms", "Media", "Start")):
            btn = QPushButton(f"{i + 1}   {words}")
            btn.setFlat(True)
            btn.setAutoDefault(False)
            btn.clicked.connect(lambda _c=False, i=i: self._go(i) if i < self._step else None)  # (back only: Next checks each step)
            self.step_btns.append(btn)
            steps.addWidget(btn)
        steps.addStretch(1)
        head = QVBoxLayout()
        head.setContentsMargins(24, 12, 24, 6)
        head.setSpacing(4)
        head.addLayout(steps)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.step_title, 1)
        self.all_btn = symbolize(QPushButton("Select all"), "select-all", "Select all", width=44)
        self.none_btn = symbolize(QPushButton("Select none"), "select-none", "Select none", width=44)
        for b, on in ((self.all_btn, True), (self.none_btn, False)):
            b.setAutoDefault(False)
            b.clicked.connect(lambda _c=False, on=on: self._tick_all(on))
            top.addWidget(b)
        head.addLayout(top)
        head.addWidget(self.step_note)
        outer.addLayout(head)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._build_platforms())
        self.pages.addWidget(self._build_what())
        self.pages.addWidget(self._build_review())
        self.pages.addWidget(self._build_progress())
        outer.addWidget(self.pages, 1)

        outer.addWidget(hairline())
        foot = QHBoxLayout()
        foot.setContentsMargins(24, 14, 24, 20)  # room under the buttons, and the same inset at the sides as the cards above
        foot.setSpacing(10)
        self.foot_note = hint("", live=True)
        foot.addWidget(self.foot_note, 1)

        def icon_btn(name: str, tip: str, slot, accent: bool = False) -> QPushButton:
            btn = accent_button(tip) if accent else QPushButton(tip)
            btn.setAutoDefault(False)
            btn.clicked.connect(slot)
            return symbolize(btn, name, tip, width=48 if accent else 44)

        self.cancel_btn = icon_btn("close", "Cancel", self.reject)
        self.back_btn = icon_btn("chevron-left", "Back", lambda: self._go(self.pages.currentIndex() - 1))
        self.pause_btn = icon_btn("pause", "Pause", self._pause)
        self.resume_btn = icon_btn("play", "Resume", self._pause)
        self.stop_btn = icon_btn("stop", "Stop", self._stop)
        self.again_btn = icon_btn("refresh", "Fetch more", self._again)
        self.next_btn = icon_btn("chevron-right", "Next", self._next, accent=True)
        self.start_btn = icon_btn("play", "Start fetching", self._start, accent=True)
        self.matches_btn = icon_btn("search", "Review uncertain matches", self._review_matches)
        self.results_btn = icon_btn("grid", "See what arrived", self._show_results)
        foot.insertWidget(0, self.matches_btn)
        foot.insertWidget(1, self.results_btn)
        for b in (self.cancel_btn, self.back_btn, self.pause_btn, self.resume_btn, self.stop_btn, self.again_btn, self.next_btn, self.start_btn):
            foot.addWidget(b)
        outer.addLayout(foot)

        self._timer = QTimer(self)  # the run's progress is read, not pushed: a few times a second is plenty
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self._poll)
        self._soon_timer = QTimer(self)  # the totals are recounted once the player stops ticking
        self._soon_timer.setSingleShot(True)
        self._soon_timer.setInterval(90)
        self._soon_timer.timeout.connect(self._refresh)
        self._scanned.connect(self._on_scanned)

        if self.job is not None:  # opened while a run is going (or just finished): straight to its progress
            self._go(PROGRESS)
        else:
            self._go(PLATFORMS)
            self._begin_scan()

    # ---- the pages ------------------------------------------------------------------------------------------------
    def _scroll(self, inner: QWidget) -> QScrollArea:
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QScrollArea.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setWidget(inner)
        area.viewport().setAutoFillBackground(False)
        inner.setAutoFillBackground(False)
        return area

    def _build_platforms(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(24, 8, 24, 8)
        col.setSpacing(10)
        self.only_selected = None
        if self._selected_keys:
            self.only_selected = ToggleCheckBox(f"Only the {_plural(len(self._selected_keys), 'game')} I selected", leading=True)
            self.only_selected.setChecked(True)
            self.only_selected.toggled.connect(lambda _on: self._soon())
            col.addWidget(self.only_selected)
        inner = QWidget()
        inner.setObjectName("fetchHost")
        inner.setStyleSheet("#fetchHost { background: transparent; }")
        grid = QGridLayout(inner)
        grid.setContentsMargins(0, 0, 6, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self.platform_boxes: dict[str, ChoiceCard] = {}
        chosen_systems = {e[2] for e in self._everything if e[0] in self._selected_keys}
        for n, system in enumerate(sorted(self._systems, key=str.casefold)):
            card = ChoiceCard("gamepad", system if system and system != "Unknown" else "No platform", self._platform_text(system, None))
            card.setChecked(system in chosen_systems if self._selected_keys else True)
            card.toggled.connect(lambda _on: self._soon())
            self.platform_boxes[system] = card
            grid.addWidget(card, n // 2, n % 2)
        grid.setRowStretch(grid.rowCount(), 1)
        col.addWidget(self._scroll(inner), 1)
        return page

    def _platform_text(self, system: str, scan_count: int | None) -> str:
        """The line under a platform's name: 'games', and once counted, how many of them lack something."""
        text = _plural(self._systems[system], "game")
        if scan_count is not None:
            text += f"  -  {scan_count:,} to fetch for" if scan_count else "  -  nothing missing"
        return text

    def _build_what(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(24, 8, 24, 8)
        col.setSpacing(10)
        inner = QWidget()
        inner.setObjectName("fetchHost")
        inner.setStyleSheet("#fetchHost { background: transparent; }")
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 0, 6, 0)
        lay.setSpacing(10)
        self.boxes: dict[str, ChoiceCard] = {}
        for kind, label, detail in CHOICES:
            if kind == "shots":
                detail = f"Up to {fetchprefs.shots()} a game. " + detail
            card = ChoiceCard(KIND_ICONS[kind], label, detail, wrap=True)
            usable = kind not in (ms.VIDEO, ms.MANUAL) or self.has_login
            card.setChecked(usable)
            card.setEnabled(usable)
            if not usable:
                card.setDetail(detail + " Not signed in: add it first.")
            card.toggled.connect(lambda _on: self._soon())
            self.boxes[kind] = card
            lay.addWidget(card)
        self.quality = StageSwitch(describe="below")  # SQ / HQ / HD, the same three-stop switch as Settings > Performance, inside the Videos card
        for q, words, what in (("SQ", "SQ", "Smallest files, the quickest to download."), ("HQ", "HQ", "A good picture without the biggest files."),
                               ("HD", "HD", "The best picture, and the biggest files.")):
            self.quality.addItem(words, q, what)
        self.quality.setCurrentIndex(max(0, self.quality.findData(vf.quality())))
        self.boxes[ms.VIDEO].add_extra(self.quality)
        self.sets_card = ChoiceCard("download", "Art sets from EmuMovies", SETS_NOTE, wrap=True)  # (only offered with a login, for covers and discs)
        self.sets_card.setChecked(True)
        self.sets_card.toggled.connect(lambda _on: self._soon())
        self.keep_card = ChoiceCard("archive", "Keep the downloaded sets", KEEP_NOTE, wrap=True)
        self.keep_card.setChecked(False)
        lay.addWidget(self.sets_card)
        lay.addWidget(self.keep_card)
        lay.addStretch(1)
        col.addWidget(self._scroll(inner), 1)
        return page

    def _build_review(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(24, 8, 24, 8)
        col.setSpacing(10)
        inner = QWidget()
        inner.setObjectName("fetchHost")
        inner.setStyleSheet("#fetchHost { background: transparent; }")
        self.review_grid = QGridLayout(inner)
        self.review_grid.setContentsMargins(0, 0, 6, 0)
        self.review_grid.setSpacing(10)
        self.review_grid.setColumnStretch(0, 1)
        self.review_grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.review_cards: list[PlatformCard] = []
        col.addWidget(self._scroll(inner), 1)
        self.retry = ChoiceCard("search", "Look again for things not found", "Otherwise they are left for a week.", wrap=True)
        self.retry.toggled.connect(lambda _on: self._begin_scan())
        self.replace = ChoiceCard("refresh", "Replace existing pictures",
                                  "The old one stays if nothing new is found. Your own picks are kept.", wrap=True)
        self.replace.toggled.connect(lambda _on: self._begin_scan())
        col.addWidget(self.retry)
        col.addWidget(self.replace)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        T.bind_css(self.summary, lambda: f"color: {T.title.name()}; font-weight: 600; background: transparent;")
        col.addWidget(self.summary)
        return page

    def _build_progress(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(24, 16, 24, 8)
        col.setSpacing(8)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        T.bind_css(self.bar, lambda: (f"QProgressBar {{ background: {T.input.name()}; border: none; border-radius: 4px; }}"
                                       f"QProgressBar::chunk {{ background: {T.accent.name()}; border-radius: 4px; }}"))
        self.run_count = QLabel()
        T.bind_css(self.run_count, lambda: f"color: {T.title.name()}; font-weight: 600; background: transparent;")
        self.run_now = hint("", live=True)
        self.run_found = hint("", live=True)
        self.run_result = QLabel()
        self.run_result.setWordWrap(True)
        T.bind_css(self.run_result, lambda: f"color: {T.title.name()}; font-weight: 600; background: transparent;")
        for w in (self.bar, self.run_count, self.run_now, self.run_found, self.run_result):
            col.addWidget(w)
        self.tree = ProgressTree()  # (a card for each platform, each opening to show what is being fetched for each kind)
        col.addWidget(self.tree, 1)
        return page

    # ---- moving between the steps ---------------------------------------------------------------------------------
    def _go(self, step: int) -> None:
        step = max(PLATFORMS, min(PROGRESS, step))
        self.pages.setCurrentIndex(step)
        self.step_title.setText(STEP_TITLES[step])
        self.step_note.setText(STEP_NOTES[step])
        self._step = step
        self._paint_steps()
        running = step == PROGRESS
        for b in (self.all_btn, self.none_btn):
            b.setVisible(step in (PLATFORMS, WHAT))
        self.results_btn.setVisible(False)
        self._offer_review()
        self.back_btn.setVisible(step in (WHAT, REVIEW))
        self.next_btn.setVisible(step in (PLATFORMS, WHAT))
        self.start_btn.setVisible(step == REVIEW)
        for b in (self.pause_btn, self.resume_btn, self.stop_btn, self.again_btn):
            b.setVisible(False)  # (the progress page shows the ones that fit what the run is doing)
        self.cancel_btn.setToolTip("Close: the fetching carries on in the background" if running else "Cancel")
        if running:
            self._timer.start()
            self._poll()
        else:
            self._timer.stop()
            self._refresh()

    def _paint_steps(self) -> None:
        step = getattr(self, "_step", PLATFORMS)
        for i, btn in enumerate(self.step_btns):
            here = i == step
            edge = QColor(T.accent_text).name() if here else "transparent"
            colour = (T.title if here else T.fg2 if i < step else T.fg3).name()
            btn.setStyleSheet(f"QPushButton {{ background: transparent; border: none; border-bottom: 2px solid {edge}; border-radius: 0;"
                              f" padding: 4px 10px; color: {colour}; font-weight: {700 if here else 500}; }}")
            btn.setCursor(Qt.CursorShape.PointingHandCursor if i < step else Qt.CursorShape.ArrowCursor)
            btn.setVisible(step != PROGRESS)

    def _tick_all(self, on: bool) -> None:
        (self._tick_platforms if self.pages.currentIndex() == PLATFORMS else self._tick_kinds)(on)

    def _next(self) -> None:
        self._go(self.pages.currentIndex() + 1)

    def _soon(self) -> None:
        self._soon_timer.start()

    def _tick_platforms(self, on: bool) -> None:
        for box in self.platform_boxes.values():
            box.setChecked(on)
        if on and self.only_selected is not None:
            self.only_selected.setChecked(False)

    def _tick_kinds(self, on: bool) -> None:
        for kind, box in self.boxes.items():
            if box.isEnabled():
                box.setChecked(on)

    # ---- choosing: the scan, and what the choices come to ---------------------------------------------------------
    def _begin_scan(self) -> None:
        """Work out what is missing for the whole library on a worker thread. A newer scan (the 'look again' switch was changed) replaces an older one."""
        self._scan_cancel.set()
        self._scan_cancel = cancel = threading.Event()
        self._scan_id += 1
        scan_id, entries, retry, hooks = self._scan_id, list(self._everything), self.retry.isChecked() if hasattr(self, "retry") else False, self.hooks
        replace = self.replace.isChecked() if hasattr(self, "replace") else False
        self._scan = None
        self._refresh()

        def work() -> None:
            try:
                result = fetchjob.scan(entries, retry, hooks, cancel.is_set, replace=replace)
            except Exception:  # noqa: BLE001 - a scan that fails says so, and the window carries on
                result = fetchjob.ScanResult(cancelled=True)
            if not cancel.is_set() and self._alive:
                try:
                    self._scanned.emit(scan_id, result)
                except RuntimeError:  # the window is gone
                    pass

        threading.Thread(target=work, daemon=True, name="fetch-scan").start()

    def _on_scanned(self, scan_id: int, result: fetchjob.ScanResult) -> None:
        if scan_id != self._scan_id:
            return
        self._scan = result
        for system, card in self.platform_boxes.items():
            n = result.by_system.get(system, Counter())["games"]
            card.setDetail(self._platform_text(system, n))
            card.set_chip("" if n else "complete", "ok")
        self._refresh()

    def _chosen_systems(self) -> set[str]:
        if self.only_selected is not None and self.only_selected.isChecked():
            return {e[2] for e in self._everything if e[0] in self._selected_keys}
        return {s for s, box in self.platform_boxes.items() if box.isChecked()}

    def _chosen_kinds(self) -> list[str]:
        return [k for k, box in self.boxes.items() if box.isChecked() and box.isEnabled()]

    def _use_sets(self) -> bool:
        return not self.replace.isChecked() and self.has_login and self.sets_card.isChecked() and any(k in self._chosen_kinds() for k in ("cover", "disc", "logo"))

    def _only(self) -> set[str] | None:
        return self._selected_keys if self.only_selected is not None and self.only_selected.isChecked() else None

    def _refresh(self) -> None:
        """Bring the words and buttons up to date with the choices (cheap: it only filters what the scan found)."""
        step = self.pages.currentIndex()
        if step == PROGRESS:
            return
        if self.only_selected is not None:
            for box in self.platform_boxes.values():
                box.setEnabled(not self.only_selected.isChecked())
        systems, scanning = self._chosen_systems(), self._scan is None
        self.boxes[ms.VIDEO].set_extra_visible(self.boxes[ms.VIDEO].isChecked() and self.boxes[ms.VIDEO].isEnabled())
        sets_on = self.has_login and any(self.boxes[k].isChecked() for k in ("cover", "disc", "logo"))
        self.sets_card.setVisible(sets_on)
        self.keep_card.setVisible(sets_on and self.sets_card.isChecked())
        if scanning:
            for kind, _label, _d in CHOICES:
                self.boxes[kind].set_chip("counting...")
            self._jobs = []
            self.summary.setText("Counting what is missing...")
            self.foot_note.setText("Counting what is missing...")
            self.next_btn.setEnabled(False)
            self.start_btn.setEnabled(False)
            return
        every = ms.select(self._scan.jobs, systems, None, self._only())
        per_kind = Counter(kind for job in every for kind in job.wants)
        for kind, _label, _d in CHOICES:
            n = per_kind[kind]
            self.boxes[kind].set_chip((f"{n:,} to fetch" if self.replace.isChecked() else f"{n:,} missing") if n else "none missing", "warn" if n else "ok")
        self._jobs = ms.select(every, None, self._chosen_kinds())
        items = sum(len(j.wants) for j in self._jobs)
        self.summary.setText(f"{_plural(len(self._jobs), 'game')} to fetch for, {_plural(items, 'item')} in all."
                             if self._jobs else "Nothing to fetch: every game here has what is ticked, or was looked for recently without luck.")
        self.foot_note.setText("")
        if step == PLATFORMS:
            self.next_btn.setEnabled(bool(systems))
            self.foot_note.setText("" if systems else "Tick at least one platform.")
        elif step == WHAT:
            self.next_btn.setEnabled(bool(self._chosen_kinds()))
            self.foot_note.setText("" if self._chosen_kinds() else "Tick at least one thing to collect.")
        else:
            self.start_btn.setEnabled(bool(self._jobs))
            self._fill_cards()

    def _fill_cards(self) -> None:
        kinds = [k for k, _l, _d in CHOICES if k in self._chosen_kinds()]
        counts = ms.count_by_system(self._jobs)
        for card in self.review_cards:
            self.review_grid.removeWidget(card)
            card.hide()
            card.deleteLater()
        self.review_cards = []
        for n, system in enumerate(sorted(counts, key=lambda s: (-counts[s]["games"], s.casefold()))):
            c = counts[system]
            card = PlatformCard(system if system and system != "Unknown" else "No platform", c["games"],
                                [(SHORT[k], c[k]) for k in kinds if c[k]])
            self.review_grid.addWidget(card, n, 0)
            self.review_cards.append(card)
        notes = []
        if self._use_sets():
            notes.append("Art sets are one big download per platform.")
        if ms.VIDEO in kinds:
            notes.append("Videos come 2 at a time.")
        if ms.MANUAL in kinds:
            notes.append("Manuals are about 10 MB each.")
        self.foot_note.setText("  ".join(notes))

    # ---- fetching -------------------------------------------------------------------------------------------------
    def _start(self) -> None:
        """Begin the run and close the window: it carries on in the background (the bar along the bottom shows it), and the page is free to use."""
        if not self._jobs or (self.job is not None and self.job.running):
            return
        self._scan_cancel.set()
        quality = self.quality.currentData() if ms.VIDEO in self._chosen_kinds() else None
        use_sets = self._use_sets()
        self.job = self._start_job(list(self._jobs), self.sgdb_key, self.retry.isChecked(), quality, use_sets, use_sets and self.keep_card.isChecked(), self.replace.isChecked())
        self.started = True
        self.accept()

    def _pause(self) -> None:
        if self.job is None or not self.job.running:
            return
        if self.job.control.paused:
            self.job.resume()
        else:
            self.job.pause()
        self._poll()

    def _stop(self) -> None:
        if self.job is not None and self.job.running:
            self.job.stop()
            self.stop_btn.setEnabled(False)
        self._poll()

    def _again(self) -> None:
        """After a run: back to the first step, with what is still missing counted afresh."""
        self.job = None
        self.stop_btn.setEnabled(True)
        self._scan = None
        self._go(PLATFORMS)
        self._begin_scan()

    def _poll(self) -> None:
        job = self.job
        if job is None:
            return
        snap = job.progress.snapshot()
        done = not job.running and job.tally is not None
        motion.ease_value(self.bar, 1000 if done and not job.stopped else round(snap.fraction * 1000))
        self.tree.update_rows(snap.rows)
        self.run_count.setText(f"{snap.done:,} of {snap.total:,} items  -  {_plural(snap.games, 'game')}")
        if done:
            self.run_now.setText("")
        elif snap.paused:
            self.run_now.setText("Paused")
        elif snap.stopping:
            self.run_now.setText("Stopping after what is being fetched...")
        elif snap.active:
            names = [f"{name} ({artprogress.KIND_WORDS.get(kind, kind)})" for name, kind in snap.active[:3]]
            self.run_now.setText(", ".join(names) + (f" +{len(snap.active) - 3}" if len(snap.active) > 3 else ""))
        else:
            self.run_now.setText(snap.phase)
        found = artprogress.found_words(snap.found)
        extra = (f"  -  nothing online for {snap.missed:,}" if snap.missed else "") + (f"  -  {snap.errors:,} failed" if snap.errors else "")
        eta = f"  -  {artprogress.fmt_eta(snap.eta)} left" if snap.eta is not None and not snap.paused and not done else ""
        self.run_found.setText(("Found " + found if found else "Nothing found yet") + extra + eta)
        live = not done
        self.pause_btn.setVisible(live and not snap.paused)
        self.resume_btn.setVisible(live and snap.paused)
        self.pause_btn.setEnabled(not snap.stopping)
        self.stop_btn.setVisible(live)
        self.cancel_btn.setToolTip("Close: the fetching carries on in the background" if live else "Close")
        if done:
            self.run_result.setText(ms.summary(job.tally, job.stopped))
            self.found_any = self.found_any or job.tally.total_found() > 0
            self.again_btn.setVisible(True)
            self.results_btn.setVisible(self.store is not None and bool(job.tally.items))
            self._offer_review()
            self._timer.stop()
        else:
            self.run_result.setText("")

    def _offer_review(self) -> None:
        running = self.job is not None and self.job.running
        self.matches_btn.setVisible(self.store is not None and not running and any(g.lb_match == "review" for g in self.store.games()))

    def _review_matches(self) -> None:
        from .games_fetch_review import MatchReview  # noqa: PLC0415
        dlg = MatchReview(self, self.store, self.sgdb_key)
        dlg.exec()
        self.found_any = self.found_any or dlg.changed
        self._offer_review()

    def _show_results(self) -> None:
        from .games_fetch_review import ResultsGallery  # noqa: PLC0415
        if self.job is None or self.job.tally is None:
            return
        ResultsGallery(self, self.job.tally.items, self.sgdb_key).exec()
        self.found_any = True

    def done(self, result: int) -> None:
        self._alive = False
        self._scan_cancel.set()  # (a scan still reading the folder stops; a run in progress does NOT: it belongs to the page)
        self._timer.stop()
        super().done(result)
