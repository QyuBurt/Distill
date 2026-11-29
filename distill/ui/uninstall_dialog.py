"""The "installed things" card, shared by RomM games and PC recomps: how much room they take on this computer and a way to take them off
again. A bar shows the drive (each platform's share of it, anything else on it, and what is free); below it every installed item is listed,
biggest first, to uninstall one at a time or several together. What an uninstall does to the item's entry (it stays in the library or the
catalog, listed as not installed) is the caller's business: this only asks `remove` to delete the files and says what it freed."""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QComboBox, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from ..models import fmt_size
from . import icons, msgbox
from .frameless import FramelessDialog, hairline
from .theme import T
from .widgets import AnimCheckBox, accent_button, hint

PALETTE = ("#4c8dff", "#4caf7a", "#e8b84a", "#e0607e", "#a678e8", "#3fc1c9", "#f08a4b", "#8fa3b8")  # one per platform, in turn


class RemoveError(Exception):
    """`remove` could not delete an item; the message says why, in words."""


@dataclass(frozen=True, slots=True)
class Entry:
    """One installed item. `group` is its platform or console (it colours the bar); `payload` is whatever the caller needs back."""
    id: str
    name: str
    group: str
    size: int
    payload: object = None


def platform_colours(systems: list[str]) -> dict[str, QColor]:
    return {s: QColor(PALETTE[i % len(PALETTE)]) for i, s in enumerate(systems)}


def short(n: int) -> str:
    return fmt_size(n).replace(".00 ", " ")


class SpaceBar(QWidget):
    """The drive as one bar: a segment for each platform's games, then what else is used, then what is free."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(10)
        self._segments: list[tuple[int, QColor]] = []
        self._total = 1

    def set_segments(self, segments: list[tuple[int, QColor]], total: int) -> None:
        self._segments, self._total = segments, max(1, total)
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(T.input)
        p.drawRoundedRect(r, 5, 5)
        p.setClipRect(r)  # (the segments are square: the rounded bar clips them)
        from PySide6.QtGui import QPainterPath  # noqa: PLC0415
        clip = QPainterPath()
        clip.addRoundedRect(r, 5, 5)
        p.setClipPath(clip)
        x = 0.0
        for size, colour in self._segments:
            w = r.width() * size / self._total
            if w <= 0:
                continue
            p.setBrush(colour)
            p.drawRect(QRectF(x, 0, max(w, 2.0), r.height()))
            x += w


class _Row(QFrame):
    def __init__(self, entry: Entry, pixmap: QPixmap | None, tip: str, on_toggle: Callable[[], None], on_uninstall: Callable[["_Row"], None]) -> None:
        super().__init__()
        self.entry, self.size = entry, entry.size
        self.setObjectName("unRow")
        self.setStyleSheet("#unRow { background: transparent; border-radius: 10px; } #unRow:hover { background: rgba(255,255,255,0.04); }")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 6, 10, 6)
        lay.setSpacing(12)
        self.check = AnimCheckBox("")
        self.check.toggled.connect(lambda _on: on_toggle())
        lay.addWidget(self.check)
        thumb = QLabel()
        thumb.setFixedSize(60, 44)
        thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if pixmap is not None and not pixmap.isNull():
            thumb.setPixmap(pixmap.scaled(thumb.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        lay.addWidget(thumb)
        text = QVBoxLayout()
        text.setSpacing(1)
        name = QLabel(entry.name)
        name.setStyleSheet(f"color: {T.fg.name()}; font-size: 11pt;")
        sub = QLabel(entry.group.upper())
        sub.setStyleSheet(f"color: {T.fg3.name()}; font-size: 9pt;")
        text.addWidget(name)
        text.addWidget(sub)
        lay.addLayout(text, 1)
        amount = QLabel(short(entry.size))
        amount.setStyleSheet(f"color: {T.fg.name()}; font-size: 10pt;")
        lay.addWidget(amount)
        btn = QPushButton()
        btn.setToolTip(tip)
        btn.setFixedSize(34, 30)
        btn.setIcon(icons.icon("trash", T.fg2, 16))
        btn.setIconSize(QSize(16, 16))
        btn.setAutoDefault(False)
        btn.clicked.connect(lambda: on_uninstall(self))
        lay.addWidget(btn)


class UninstallDialog(FramelessDialog):
    """`entries` are the installed items; `root` is the folder they are installed into (its drive is the one the bar shows); `pixmap_of`
    gives an item's picture (or None); `remove` deletes one item's files and returns the bytes freed, raising RemoveError when it can't;
    `on_removed` is told the ids of the items that were removed. `noun` is (singular, plural) as the person reads it, `groups` names
    what the bar and the sort call a group, `warn` is the sentence under the question (with {size} for what it frees), and `extra`, when
    given, is asked about the chosen items and may return a sentence to put above it ('' = nothing to add)."""

    def __init__(self, parent: QWidget, title: str, entries: list[Entry], root: Path, pixmap_of: Callable[[Entry], QPixmap | None],
                 remove: Callable[[Entry], int], on_removed: Callable[[list[str]], None], *, noun: tuple[str, str] = ("game", "games"),
                 groups: str = "Platform", warn: str = "This deletes the files and frees {size}.", empty: str = "Nothing is installed on this computer.",
                 tip: str = "Uninstall this one", icon: str = "download", extra: Callable[[list[Entry]], str] | None = None) -> None:
        super().__init__(parent, title, icon, (760, 640), (560, 460))
        self.root, self._pixmap_of, self._remove, self._on_removed = root, pixmap_of, remove, on_removed
        self.noun, self.warn, self.empty, self.tip, self.extra = noun, warn, empty, tip, extra
        self.sorts = (("Size on disk", "size"), ("Name", "name"), (groups, "group"))
        self.items: list[Entry] = list(entries)
        self.rows: list[_Row] = []
        outer = self.content
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        panel = QFrame()
        panel.setObjectName("unPanel")
        panel.setStyleSheet(f"#unPanel {{ background: {T.card.name()}; border: 1px solid {T.card_border.name()}; border-radius: 12px; }}")
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(18, 14, 18, 14)
        pl.setSpacing(8)
        self.path_label = QLabel(str(root).upper())
        self.path_label.setStyleSheet(f"color: {T.fg.name()}; font-size: 9pt;")
        pl.addWidget(self.path_label)
        self.bar = SpaceBar()
        pl.addWidget(self.bar)
        self.legend = QHBoxLayout()
        self.legend.setSpacing(16)
        pl.addLayout(self.legend)
        wrap = QVBoxLayout()
        wrap.setContentsMargins(20, 16, 20, 0)
        wrap.addWidget(panel)
        outer.addLayout(wrap)

        bar = QHBoxLayout()
        bar.setContentsMargins(24, 16, 24, 6)
        self.count = QLabel()
        self.count.setStyleSheet(f"color: {T.fg.name()}; font-size: 13pt;")
        bar.addWidget(self.count)
        bar.addStretch(1)
        bar.addWidget(QLabel("Sort by"))
        self.sort = QComboBox()
        for label, key in self.sorts:
            self.sort.addItem(label, key)
        self.sort.activated.connect(lambda _i: self._rebuild())
        bar.addWidget(self.sort)
        outer.addLayout(bar)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.scroll.viewport().setAutoFillBackground(False)
        self.host = QWidget()
        self.host.setObjectName("unHost")
        self.host.setStyleSheet("#unHost { background: transparent; }")
        self.list = QVBoxLayout(self.host)
        self.list.setContentsMargins(16, 4, 16, 8)
        self.list.setSpacing(2)
        self.scroll.setWidget(self.host)
        outer.addWidget(self.scroll, 1)

        outer.addWidget(hairline())
        foot = QHBoxLayout()
        foot.setContentsMargins(20, 12, 20, 14)
        self.all_box = AnimCheckBox("Select all")
        self.all_box.toggled.connect(self._select_all)
        foot.addWidget(self.all_box)
        self.note = hint("")
        foot.addWidget(self.note, 1)
        self.go = accent_button("Uninstall")
        self.go.setAutoDefault(False)
        self.go.clicked.connect(lambda: self._uninstall([r for r in self.rows if r.check.isChecked()]))
        foot.addWidget(self.go)
        done = QPushButton("Done")
        done.setAutoDefault(False)
        done.clicked.connect(self.accept)
        foot.addWidget(done)
        outer.addLayout(foot)
        self._rebuild()

    # -- what is shown --------------------------------------------------------------------------------------------
    def _sorted(self) -> list[Entry]:
        key = self.sort.currentData()
        if key == "name":
            return sorted(self.items, key=lambda e: e.name.casefold())
        if key == "group":
            return sorted(self.items, key=lambda e: (e.group.casefold(), -e.size))
        return sorted(self.items, key=lambda e: -e.size)

    def _disk(self) -> tuple[int, int]:
        """(total, free) bytes of the drive the games are on; (0, 0) when it can't be read."""
        folder = self.root
        while not folder.exists() and folder != folder.parent:
            folder = folder.parent
        try:
            usage = shutil.disk_usage(folder)
        except OSError:
            return 0, 0
        return usage.total, usage.free

    def _rebuild(self, keep: set[str] | None = None) -> None:
        keep = keep if keep is not None else {r.entry.id for r in self.rows if r.check.isChecked()}
        while self.list.count():
            item = self.list.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.rows = []
        for e in self._sorted():
            row = _Row(e, self._pixmap_of(e), self.tip, self._checked, self._uninstall_one)
            row.check.blockSignals(True)
            row.check.setChecked(e.id in keep)
            row.check.blockSignals(False)
            self.rows.append(row)
            self.list.addWidget(row)
        if not self.rows:
            empty = hint(self.empty)
            empty.setContentsMargins(8, 14, 8, 0)
            self.list.addWidget(empty)
        self.list.addStretch(1)
        self.count.setText(f"Items  {len(self.items)}")
        self._draw_bar()
        self._checked()

    def _draw_bar(self) -> None:
        by_system: dict[str, int] = {}
        for e in self.items:
            by_system[e.group] = by_system.get(e.group, 0) + e.size
        order = sorted(by_system, key=lambda s: -by_system[s])
        colours = platform_colours(order)
        ours = sum(by_system.values())
        total, free = self._disk()
        other = max(0, total - free - ours)
        segments = [(by_system[s], colours[s]) for s in order]
        if other:
            segments.append((other, QColor(T.fg3).darker(160)))
        self.bar.set_segments(segments, total or max(1, ours))
        while self.legend.count():
            item = self.legend.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        entries = [(s, by_system[s], colours[s]) for s in order]
        if other:
            entries.append(("OTHER", other, QColor(T.fg3).darker(160)))
        if total:
            entries.append(("FREE", free, QColor(T.input)))
        for label, size, colour in entries:
            dot = QLabel(f'<span style="color:{colour.name()};">●</span>&nbsp;<b>{label.upper()}</b>&nbsp;{short(size)}')
            dot.setStyleSheet(f"color: {T.fg2.name()}; font-size: 9pt;")
            self.legend.addWidget(dot)
        self.legend.addStretch(1)

    def _checked(self) -> None:
        chosen = [r for r in self.rows if r.check.isChecked()]
        self.go.setEnabled(bool(chosen))
        self.go.setText(f"Uninstall {len(chosen)}" if chosen else "Uninstall")
        if chosen:
            self.note.setText(f"{len(chosen)} selected  ·  {short(sum(r.size for r in chosen))} to free")
        elif self.rows:
            self.note.setText("")
        self.all_box.blockSignals(True)
        self.all_box.setChecked(bool(self.rows) and len(chosen) == len(self.rows))
        self.all_box.blockSignals(False)
        self.all_box.setEnabled(bool(self.rows))

    def _select_all(self, on: bool) -> None:
        for r in self.rows:
            r.check.blockSignals(True)
            r.check.setChecked(on)
            r.check.blockSignals(False)
        self._checked()

    def preselect(self, ids: set[str]) -> None:
        """Tick these items (the ones a right-click was on)."""
        for r in self.rows:
            r.check.blockSignals(True)
            r.check.setChecked(r.entry.id in ids)
            r.check.blockSignals(False)
        self._checked()

    # -- uninstalling ---------------------------------------------------------------------------------------------
    def _uninstall_one(self, row: _Row) -> None:
        self._uninstall([row])

    def _uninstall(self, rows: list[_Row]) -> None:
        if not rows:
            return
        total = sum(r.size for r in rows)
        one, many = self.noun
        what = f"“{rows[0].entry.name}”" if len(rows) == 1 else f"{len(rows)} {many}"
        more = self.extra([r.entry for r in rows]) if self.extra else ""  # (something the caller knows about these items that the person should hear first)
        answer = msgbox.question(self, "Uninstall", f"Uninstall {what} from this computer?\n\n" + (more + "\n\n" if more else "") + self.warn.format(size=short(total)))
        if answer != msgbox.SB.Yes:
            return
        done: list[str] = []
        failed: list[str] = []
        freed = 0
        for r in rows:
            try:
                freed += self._remove(r.entry)
                done.append(r.entry.id)
            except RemoveError as exc:
                failed.append(f"{r.entry.name}: {exc}")
        self.items = [e for e in self.items if e.id not in done]
        if done:
            self._on_removed(done)
        self._rebuild(keep=set())
        self.note.setText(f"Uninstalled {len(done)} {one if len(done) == 1 else many}  ·  freed {short(freed)}" if done else "")
        if failed:
            msgbox.warning(self, "Couldn't uninstall everything", "\n".join(failed[:8]))
