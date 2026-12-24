"""The Fetch media wizard's progress page, as a drop-down: a card for each platform with how far it is, which opens to show each kind of thing
(details, covers, backgrounds, discs, screenshots, videos, manuals) with its own count and bar, and what is being fetched for it right now: the
games, or a set or file that is coming down with how many MB of it have arrived.

It is only ever told the run's snapshot (artprogress.JobSnapshot.rows) a few times a second; widgets are made once and only the words that changed
are set, so a long list of platforms costs nothing. Platforms that are finished sink to the bottom; the rest keep to alphabetical order so rows do not jump
about under the pointer, and a card the player opened stays open.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QProgressBar, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from .. import artprogress
from . import icons
from .games_widgets import ElideLabel
from .theme import T
from .widgets import hint

ORDER = ("details", "cover", "back", "disc", "logo", "shots", "video", "manual")
LABELS = {"details": "Game details", "cover": "Covers", "back": "Backgrounds", "disc": "Discs and cartridges", "logo": "Logos", "shots": "Screenshots", "video": "Videos",
          "manual": "Manuals"}
ICONS = {"details": "info", "cover": "image", "back": "layout", "disc": "disc", "logo": "image", "shots": "grid", "video": "play", "manual": "book"}


def _bar(width: int, height: int) -> QProgressBar:
    bar = QProgressBar()
    bar.setRange(0, 1000)
    bar.setTextVisible(False)
    bar.setFixedSize(width, height)
    T.bind_css(bar, lambda: (f"QProgressBar {{ background: {T.input.name()}; border: none; border-radius: {height // 2}px; }}"
                              f"QProgressBar::chunk {{ background: {T.accent.name()}; border-radius: {height // 2}px; }}"))
    return bar


def _words(b: artprogress.BucketSnapshot) -> str:
    """What to say beside a kind: the transfer in progress, else the games being fetched for, else how it ended, else that it is waiting."""
    if b.note:
        return b.note
    if b.active:
        return ", ".join(b.active[:2])
    if b.done >= b.total and b.total:
        out = [f"{b.found:,} found"] if b.found else ["nothing found"]
        if b.missed:
            out.append(f"{b.missed:,} not available")
        if b.errors:
            out.append(f"{b.errors:,} failed")
        return ", ".join(out)
    return "waiting"


class KindRow(QWidget):
    def __init__(self, kind: str):
        super().__init__()
        self.kind = kind
        self._last: tuple = ()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(10)
        self.icon = QLabel()
        self.icon.setFixedSize(20, 20)
        self.name = QLabel(LABELS[kind])
        self.name.setFixedWidth(150)
        T.bind_css(self.name, lambda: f"color: {T.fg.name()}; font-weight: 600; background: transparent;")
        self.detail = ElideLabel()
        T.bind_css(self.detail, lambda: f"color: {T.fg3.name()}; background: transparent;")
        self.count = QLabel()
        self.count.setMinimumWidth(78)
        self.count.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        T.bind_css(self.count, lambda: f"color: {T.fg2.name()}; background: transparent;")
        self.bar = _bar(70, 5)
        for w in (self.icon, self.name):
            row.addWidget(w)
        row.addWidget(self.detail, 1)
        row.addWidget(self.count)
        row.addWidget(self.bar)
        T.bind(self, self._paint_icon)

    def _paint_icon(self) -> None:
        self.icon.setPixmap(icons.pixmap(ICONS[self.kind], QColor(T.fg3), 16))

    def set_data(self, b: artprogress.BucketSnapshot) -> None:
        state = (b.total, b.done, b.found, b.missed, b.errors, b.active, b.note)
        if state == self._last:
            return
        self._last = state
        self.detail.set_full_text(_words(b))
        self.count.setText(f"{b.done:,} / {b.total:,}")
        self.bar.setValue(round(1000 * b.done / b.total) if b.total else 0)


class PlatformCard(QFrame):
    """A platform: its name, what it is doing now, its count and bar; click it to open the kinds."""

    def __init__(self, system: str):
        super().__init__()
        self.system = system
        self.expanded = False
        self.kinds: dict[str, KindRow] = {}
        self._last: tuple = ()
        self.setObjectName("libRow")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        col = QVBoxLayout(self)
        col.setContentsMargins(14, 10, 14, 10)
        col.setSpacing(6)
        self.head = QWidget()
        self.head.setCursor(Qt.CursorShape.PointingHandCursor)
        top = QHBoxLayout(self.head)
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(10)
        self.chevron = QLabel()
        self.chevron.setFixedSize(16, 16)
        self.title = QLabel(system or "No platform")  # (a plain label: the platform's whole name is always shown, the words beside it give way)
        self.title.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        T.bind_css(self.title, lambda: f"color: {T.title.name()}; font-weight: 700; background: transparent;")
        self.now = ElideLabel()
        T.bind_css(self.now, lambda: f"color: {T.fg3.name()}; background: transparent;")
        self.count = QLabel()
        self.count.setMinimumWidth(78)
        self.count.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        T.bind_css(self.count, lambda: f"color: {T.title.name()}; font-weight: 600; background: transparent;")
        self.bar = _bar(90, 6)
        top.addWidget(self.chevron)
        top.addWidget(self.title, 0)
        top.addWidget(self.now, 1)
        top.addWidget(self.count)
        top.addWidget(self.bar)
        col.addWidget(self.head)
        self.body = QWidget()
        self.body_col = QVBoxLayout(self.body)
        self.body_col.setContentsMargins(26, 4, 0, 2)
        self.body_col.setSpacing(0)
        self.body.setVisible(False)
        col.addWidget(self.body)
        self.head.mouseReleaseEvent = self._clicked  # type: ignore[method-assign]
        T.bind(self, self._style)

    def _style(self) -> None:
        self.setStyleSheet(f"QFrame#libRow {{ background: {T.card.name()}; border: 1px solid {T.card_border.name()}; border-radius: 12px; }}")
        self.chevron.setPixmap(icons.pixmap("chevron-down" if self.expanded else "chevron-right", QColor(T.fg3), 14))

    def _clicked(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.set_expanded(not self.expanded)

    def set_expanded(self, on: bool) -> None:
        self.expanded = on
        self.body.setVisible(on)
        self._style()

    @property
    def finished(self) -> bool:
        return bool(self._last) and self._last[0] > 0 and self._last[1] >= self._last[0]

    def set_data(self, kinds: dict[str, artprogress.BucketSnapshot]) -> None:
        total = sum(b.total for b in kinds.values())
        done = sum(b.done for b in kinds.values())
        busy = next(((k, b) for k in ORDER if (b := kinds.get(k)) is not None and (b.note or b.active)), None)
        state = (total, done)
        if busy is None:
            now = "" if total == 0 else ("Done" if done >= total else "Waiting")
        else:
            k, b = busy
            now = f"{LABELS[k]}: {b.note or ', '.join(b.active[:2])}"
        self._last = state
        self.now.set_full_text(now)
        self.count.setText(f"{done:,} / {total:,}")
        self.bar.setValue(round(1000 * done / total) if total else 0)
        for kind in ORDER:  # (a row is made the first time a kind has something to do, in the order a run does them)
            b = kinds.get(kind)
            if b is None or not b.total:
                continue
            row = self.kinds.get(kind)
            if row is None:
                row = self.kinds[kind] = KindRow(kind)
                at = sum(1 for k in self.kinds if ORDER.index(k) < ORDER.index(kind))
                self.body_col.insertWidget(at, row)
            if self.expanded:  # (what is not shown is not worked out)
                row.set_data(b)
        if self.expanded:
            for kind, row in self.kinds.items():
                row.set_data(kinds[kind])


class ProgressTree(QScrollArea):
    """Every platform of a run as a card that opens; fed the snapshot's rows."""

    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        host = QWidget()
        host.setObjectName("fetchTree")
        host.setStyleSheet("#fetchTree { background: transparent; }")
        self.col = QVBoxLayout(host)
        self.col.setContentsMargins(0, 0, 6, 0)
        self.col.setSpacing(8)
        self.col.addStretch(1)
        self.setWidget(host)
        self.viewport().setAutoFillBackground(False)
        self.cards: dict[str, PlatformCard] = {}
        self._order: list[str] = []

    def update_rows(self, rows: dict[str, dict[str, artprogress.BucketSnapshot]]) -> None:
        for system, kinds in rows.items():
            card = self.cards.get(system)
            if card is None:
                card = self.cards[system] = PlatformCard(system)
            card.set_data(kinds)
        order = sorted(self.cards, key=lambda s: (self.cards[s].finished, s.casefold()))  # (finished ones sink; the rest keep their places)
        if order != self._order:
            self._order = order
            for n, system in enumerate(order):
                self.col.insertWidget(n, self.cards[system])  # (moves it if it is already in the list)
