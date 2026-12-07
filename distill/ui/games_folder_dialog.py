"""What one game folder holds, platform by platform: opened by clicking a folder's card in the Game libraries window. It reads like the
\"installed\" card of the recomps page: a bar split by platform, a legend, then a row for each platform with its games and the room they take."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from .frameless import FramelessDialog, hairline
from .theme import T
from .uninstall_dialog import SpaceBar, platform_colours, short
from .widgets import hint


def games_word(n: int) -> str:
    return f"{n:,} game{'s' if n != 1 else ''}"


class FolderBreakdownDialog(FramelessDialog):
    """`rows` are (platform, games, bytes), most games first (`GameStore.root_breakdown()[folder]`, or `source_breakdown()[id]` for a source, whose
    bytes are left at 0 because those games are not on this computer yet); `found` is whether the folder is on the disk now. `root` is the heading
    (a folder's path, a source's name) and `note` a line under it (a source's address)."""

    def __init__(self, parent: QWidget, root: str, rows: list[tuple[str, int, int]], found: bool = True, *, title: str = "Folder contents",
                 icon: str = "folder", note: str = "", empty: str = "") -> None:
        super().__init__(parent, title, icon, (640, 560), (500, 400))
        self.root, self.rows = root, list(rows)
        total, size = sum(r[1] for r in self.rows), sum(r[2] for r in self.rows)
        colours = platform_colours([r[0] for r in self.rows])
        outer = self.content
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        panel = QFrame()
        panel.setObjectName("fbPanel")
        panel.setStyleSheet(f"#fbPanel {{ background: {T.card.name()}; border: 1px solid {T.card_border.name()}; border-radius: 12px; }}")
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(18, 14, 18, 14)
        pl.setSpacing(8)
        self.path_label = QLabel(root)
        self.path_label.setWordWrap(True)
        self.path_label.setStyleSheet(f"color: {T.title.name()}; font-weight: 700; font-size: 11pt; background: transparent;")
        pl.addWidget(self.path_label)
        if note:
            self.note = QLabel(note)
            self.note.setWordWrap(True)
            self.note.setStyleSheet(f"color: {T.fg3.name()}; background: transparent;")
            pl.addWidget(self.note)
        self.summary = QLabel(f"{games_word(total)}  ·  {len(self.rows)} platform{'s' if len(self.rows) != 1 else ''}"
                              + (f"  ·  {short(size)}" if size else "") + ("" if found else "  ·  folder not found"))
        self.summary.setStyleSheet(f"color: {T.fg3.name()}; background: transparent;")
        pl.addWidget(self.summary)
        self.bar = SpaceBar()
        self.bar.set_segments([(r[1], colours[r[0]]) for r in self.rows], max(1, total))
        pl.addWidget(self.bar)
        wrap = QVBoxLayout()
        wrap.setContentsMargins(20, 16, 20, 0)
        wrap.addWidget(panel)
        outer.addLayout(wrap)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        scroll.viewport().setAutoFillBackground(False)
        host = QWidget()
        host.setObjectName("fbHost")
        host.setStyleSheet("#fbHost { background: transparent; }")
        col = QVBoxLayout(host)
        col.setContentsMargins(20, 12, 20, 8)
        col.setSpacing(2)
        self.lines: list[QWidget] = []
        for system, n, nbytes in self.rows:
            col.addWidget(self._line(system, n, nbytes, total, colours[system]))
        if not self.rows:
            col.addWidget(hint(empty or "Nothing from this folder is in your library yet. Press Scan library, and check that the folder holds games Distill recognises."))
        col.addStretch(1)
        scroll.setWidget(host)
        outer.addWidget(scroll, 1)

        outer.addWidget(hairline())
        foot = QHBoxLayout()
        foot.setContentsMargins(20, 12, 20, 14)
        foot.addStretch(1)
        done = QPushButton("Done")
        done.setAutoDefault(False)
        done.clicked.connect(self.accept)
        foot.addWidget(done)
        outer.addLayout(foot)

    def _line(self, system: str, n: int, nbytes: int, total: int, colour: QColor) -> QWidget:
        """One platform: a coloured dot and its name, how many games and how much room, and its share of the folder."""
        row = QFrame()
        row.setObjectName("fbRow")
        row.setStyleSheet("#fbRow { background: transparent; border-radius: 10px; } #fbRow:hover { background: rgba(255,255,255,0.04); }")
        lay = QHBoxLayout(row)
        lay.setContentsMargins(8, 8, 10, 8)
        lay.setSpacing(12)
        dot = QLabel("●")
        dot.setStyleSheet(f"color: {colour.name()}; background: transparent;")
        lay.addWidget(dot)
        name = QLabel(system)
        name.setStyleSheet(f"color: {T.fg.name()}; font-size: 11pt; background: transparent;")
        lay.addWidget(name, 1)
        share = QLabel(f"{round(100 * n / max(1, total))}%")
        share.setStyleSheet(f"color: {T.fg3.name()}; font-size: 9pt; background: transparent;")
        lay.addWidget(share)
        if nbytes:
            room = QLabel(short(nbytes))
            room.setMinimumWidth(70)
            room.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            room.setStyleSheet(f"color: {T.fg3.name()}; font-size: 10pt; background: transparent;")
            lay.addWidget(room)
        count = QLabel(games_word(n))
        count.setMinimumWidth(80)
        count.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        count.setStyleSheet(f"color: {T.fg.name()}; font-size: 10pt; font-weight: 600; background: transparent;")
        lay.addWidget(count)
        self.lines.append(row)
        return row
