"""The Games page's "Merged games..." window: the games the known-merges list put together (regional and alternative titles of one
game), each with a button to split it off again, or to put it back. The grouping itself is knownmerges.py."""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from .. import knownmerges as km
from .frameless import FramelessDialog, hairline
from .theme import T
from .widgets import hint


def _region_text(games: list) -> str:
    regions = sorted({g.region for g in games if getattr(g, "region", "")})
    return ", ".join(regions)


class MergedGamesDialog(FramelessDialog):
    """`rows` are knownmerges.review() rows; `changed()` is called after every split or rejoin so the page can save and redraw."""

    def __init__(self, parent: QWidget, rows: list[km.Row], changed: Callable[[], None]):
        super().__init__(parent, "Merged games", "search", (680, 640), (520, 480))
        self._changed = changed
        self.touched = False
        outer = self.content
        head = hint(f"{len(rows)} group{'s' if len(rows) != 1 else ''} of games shown as one." if rows else
                    "Nothing in your library is joined by the list of known merges.", live=True)
        head.setContentsMargins(22, 14, 22, 0)
        outer.addWidget(head)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        scroll.viewport().setAutoFillBackground(False)
        host = QWidget()
        host.setObjectName("mergeBody")
        host.setStyleSheet("#mergeBody { background: transparent; }")
        scroll.setWidget(host)
        body = QVBoxLayout(host)
        body.setContentsMargins(22, 12, 22, 12)
        body.setSpacing(10)
        for row in rows:
            body.addWidget(self._group(row))
        body.addStretch(1)
        outer.addWidget(scroll, 1)
        outer.addWidget(hairline())
        foot = QHBoxLayout()
        foot.setContentsMargins(22, 12, 22, 14)
        foot.addStretch(1)
        close = QPushButton("Close")
        close.setAutoDefault(False)
        close.clicked.connect(self.accept)
        foot.addWidget(close)
        outer.addLayout(foot)

    def _group(self, row: km.Row) -> QFrame:
        card = QFrame()
        card.setObjectName("mergeRow")
        T.bind_css(card, lambda: f"#mergeRow {{ background: {T.card.name()}; border: 1px solid {T.card_border.name()}; border-radius: 12px; }}")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 12, 14, 12)
        lay.setSpacing(6)
        by_name: dict[str, list] = {}
        for g in [*row.games, *row.split]:
            by_name.setdefault(km.slug(g.name), []).append(g)
        for games in by_name.values():
            lay.addLayout(self._line(games[0].system, games))
        return card

    def _line(self, system: str, games: list) -> QHBoxLayout:
        name = games[0].name
        line = QHBoxLayout()
        line.setSpacing(12)
        text = QVBoxLayout()
        text.setSpacing(2)
        title = QLabel(name)
        title.setWordWrap(True)
        T.bind_css(title, lambda: f"color: {T.title.name()}; font-weight: 600; background: transparent;")
        text.addWidget(title)
        sub = hint("", live=True)
        text.addWidget(sub)
        line.addLayout(text, 1)
        button = QPushButton()
        button.setAutoDefault(False)

        def paint() -> None:
            split = km.is_split(system, name)
            sub.setText((_region_text(games) or "Region unknown") + ("  ·  split off" if split else ""))
            button.setText("Put back" if split else "Split off")
            button.setToolTip("Show this game as one of the group again." if split else "Show this game on its own, not with the others.")

        def toggle() -> None:
            (km.rejoin if km.is_split(system, name) else km.split_off)(system, name)
            self.touched = True
            self._changed()
            paint()

        button.clicked.connect(lambda _c=False: toggle())
        paint()
        line.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        return line
