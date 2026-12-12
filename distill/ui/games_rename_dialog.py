"""The Games page's "Rename files from my DATs..." window: files whose contents are a known dump under another name (ticked), and on request
files whose name only looks like a DAT entry (not ticked: the player decides). Nothing is renamed here: the window hands the ticked ones back
(`selected`), or says Undo was asked for (`undo_requested`), and the Games page does the work (gamerename.py)."""
from __future__ import annotations

import threading
from typing import Callable

from PySide6.QtCore import QEvent, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton, QStyle, QStyledItemDelegate,
                               QVBoxLayout, QWidget)

from .. import gamerename as grn
from . import icons
from .frameless import FramelessDialog, hairline
from .settings_rows import icon_button, info_mark
from .theme import T
from .widgets import accent_button, hint

PROPOSAL_ROLE = Qt.ItemDataRole.UserRole + 1


def _is_checked(state) -> bool:
    """A check state as the model hands it over: an enum from one call, a plain int from another."""
    return int(getattr(state, "value", state) or 0) == int(Qt.CheckState.Checked.value)


class RenameDelegate(QStyledItemDelegate):
    """One proposed rename as two lines: the file as it is named now (dim), then what it becomes (bright), with a checkbox drawn by
    the app (the style sheet's own indicator overlapped the first letters). A click anywhere on the row, or Space, ticks it."""

    BOX, PAD = 18, 12

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        return QSize(option.rect.width(), 2 * option.fontMetrics.height() + 20)

    def paint(self, painter: QPainter, option, index) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(option.rect).adjusted(2, 2, -2, -2)
        hot = bool(option.state & (QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_HasFocus))
        if hot:
            tint = QColor(T.accent)
            tint.setAlpha(26)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(tint)
            painter.drawRoundedRect(r, 8, 8)
        checked = _is_checked(index.data(Qt.ItemDataRole.CheckStateRole))
        box = QRectF(r.left() + self.PAD, r.center().y() - self.BOX / 2, self.BOX, self.BOX)
        if checked:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(T.accent))
            painter.drawRoundedRect(box, 5, 5)
            glyph = icons.pixmap("check", QColor("white"), 14)
            painter.drawPixmap(int(box.left() + (self.BOX - 14) / 2), int(box.top() + (self.BOX - 14) / 2), glyph)
        else:
            painter.setPen(QPen(T.border, 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(box.adjusted(0.75, 0.75, -0.75, -0.75), 5, 5)
        proposal = index.data(PROPOSAL_ROLE)
        old, _, new = (index.data(Qt.ItemDataRole.DisplayRole) or "").partition("\n")
        new = new.removeprefix("\u2192").strip()
        x = box.right() + self.PAD
        fm = option.fontMetrics
        line1 = QRectF(x, r.top() + 7, r.right() - x - self.PAD, fm.height())
        line2 = QRectF(x, line1.bottom() + 3, r.right() - x - self.PAD, fm.height())
        painter.setFont(option.font)
        painter.setPen(T.fg3)
        painter.drawText(line1, int(Qt.AlignmentFlag.AlignVCenter), fm.elidedText(old, Qt.TextElideMode.ElideMiddle, int(line1.width())))
        possible = proposal is not None and proposal.kind == grn.POSSIBLE
        new = new.replace("   (possible match)", "")
        tag_w = fm.horizontalAdvance("possible match") + 18 if possible else 0
        painter.setPen(T.accent_text)
        painter.drawText(QRectF(line2.left(), line2.top(), 16, line2.height()), int(Qt.AlignmentFlag.AlignVCenter), "\u2192")
        bold = QFont(option.font)
        bold.setBold(True)
        painter.setFont(bold)
        painter.setPen(T.title)
        shown = QFontMetricsFor(bold).elidedText(new, Qt.TextElideMode.ElideMiddle, int(line2.width() - 20 - tag_w))
        painter.drawText(QRectF(line2.left() + 20, line2.top(), line2.width() - 20, line2.height()), int(Qt.AlignmentFlag.AlignVCenter), shown)
        if possible:  # only a name that is alike: the player decides, so it is not ticked and says so
            chip = QRectF(line2.right() - tag_w, line2.top() + 1, tag_w, line2.height() - 2)
            warn = QColor(T.warn)
            fill = QColor(warn)
            fill.setAlpha(40)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawRoundedRect(chip, chip.height() / 2, chip.height() / 2)
            painter.setFont(option.font)
            painter.setPen(warn)
            painter.drawText(chip, int(Qt.AlignmentFlag.AlignCenter), "possible match")
        painter.restore()

    def editorEvent(self, event, model, option, index) -> bool:  # noqa: N802
        if not (index.flags() & Qt.ItemFlag.ItemIsUserCheckable):
            return False
        toggle = (event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton) or \
                 (event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Select))
        if not toggle:
            return False
        now = _is_checked(index.data(Qt.ItemDataRole.CheckStateRole))
        model.setData(index, Qt.CheckState.Unchecked if now else Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
        return True


def QFontMetricsFor(font: QFont):  # noqa: N802 - a QFontMetrics of a font that is not the widget's
    from PySide6.QtGui import QFontMetrics
    return QFontMetrics(font)


class RenameFromDatDialog(FramelessDialog):
    _possible_in = Signal(object)  # a gamerename.Planned from the worker thread, or an Exception

    def __init__(self, parent: QWidget, planned: grn.Planned, undo_count: int = 0,
                 find_possible: Callable[[threading.Event, Callable[[str], None]], grn.Planned] | None = None):
        """`planned` = gamerename.plan_exact(...). `undo_count` = files the last rename touched (0: no Undo button). `find_possible(stop, note)` looks
        for name-alike matches for the games that are in no DAT (None: the button is not offered); it runs on a thread."""
        super().__init__(parent, "Rename files from your DATs", "edit", (780, 660), (600, 480))
        self.selected: list[grn.Proposal] = []
        self.undo_requested = False
        self._find = find_possible
        self._stop = threading.Event()
        self._skipped = list(planned.skipped)
        self._possible_in.connect(self._on_possible)
        outer = self.content
        intro = hint("Known good dumps (checked against your DAT folder) that are named something else. Each is renamed to the DAT's name, and the "
                     "game keeps everything you've set up for it. Nothing is overwritten, and you can undo the last rename.", live=True)
        more = info_mark("The game keeps its favourite, play time, collections and pictures, and its patches and RetroArch saves and save states "
                         "go with it (the saves are backed up first). Saves another emulator keeps under the file's name are not known to "
                         "Distill and would need renaming by hand.")
        head = QHBoxLayout()
        head.setContentsMargins(22, 14, 22, 0)
        head.setSpacing(8)
        head.addWidget(intro, 1)
        head.addWidget(more, 0, Qt.AlignmentFlag.AlignTop)
        outer.addLayout(head)
        self.pick_all = icon_button("select-all", "Tick every file", label="Select all")
        self.pick_none = icon_button("select-none", "Untick every file", label="Select none")
        self.pick_all.clicked.connect(lambda _c=False: self._tick_all(True))
        self.pick_none.clicked.connect(lambda _c=False: self._tick_all(False))
        self.count_label = hint("", live=True)
        bar = QHBoxLayout()
        bar.setContentsMargins(22, 10, 22, 0)
        bar.setSpacing(8)
        bar.addWidget(self.pick_all)
        bar.addWidget(self.pick_none)
        bar.addStretch(1)
        bar.addWidget(self.count_label)
        outer.addLayout(bar)
        self.list = QListWidget()
        self.list.setUniformItemSizes(False)
        self.list.setWordWrap(True)
        self.list.setStyleSheet("QListWidget { background: transparent; border: none; }")
        self.list.setItemDelegate(RenameDelegate(self.list))
        self.list.setMouseTracking(True)
        self.list.itemChanged.connect(lambda _i: self._count())
        holder = QVBoxLayout()
        holder.setContentsMargins(20, 6, 20, 0)
        holder.addWidget(self.list)
        outer.addLayout(holder, 1)
        self.note = QLabel("")
        self.note.setWordWrap(True)
        self.note.setContentsMargins(22, 6, 22, 0)
        T.bind_css(self.note, lambda: f"color: {T.fg3.name()}; background: transparent;")
        outer.addWidget(self.note)
        outer.addWidget(hairline())
        foot = QHBoxLayout()
        foot.setContentsMargins(22, 12, 22, 14)
        foot.setSpacing(10)
        self.look = QPushButton("Look for possible matches")
        self.look.setAutoDefault(False)
        self.look.setToolTip("For the games that are in no DAT: look for a DAT entry whose name is alike (using the disc's header where it has one). "
                             "These are only suggestions and are not ticked.")
        self.look.clicked.connect(self._look)
        self.look.setVisible(find_possible is not None)
        self.undo = QPushButton(f"Undo last rename ({undo_count} file{'s' if undo_count != 1 else ''})")
        self.undo.setAutoDefault(False)
        self.undo.clicked.connect(self._undo)
        self.undo.setVisible(undo_count > 0)
        self.go = accent_button("Rename")
        self.go.setAutoDefault(False)
        self.go.clicked.connect(self._go)
        close = QPushButton("Cancel")  # it backs out of a rename: Close is for dialogs that only show something
        close.setAutoDefault(False)
        close.clicked.connect(self.reject)
        foot.addWidget(self.look)
        foot.addWidget(self.undo)
        foot.addStretch(1)
        foot.addWidget(self.go)
        foot.addWidget(close)
        outer.addLayout(foot)
        for p in planned.proposals:
            self._add(p, checked=True)
        if not planned.proposals:
            self.list.addItem(self._plain("Nothing to rename: every file that is a known dump already has its DAT's name."))
        self._count()

    # ---- list ------------------------------------------------------------------------------------------------------
    @staticmethod
    def _plain(text: str) -> QListWidgetItem:
        item = QListWidgetItem(text)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        return item

    def _add(self, p: grn.Proposal, checked: bool) -> None:
        tag = "   (possible match)" if p.kind == grn.POSSIBLE else ""
        item = QListWidgetItem(f"{p.path.name}\n→  {p.new_name}{tag}")
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        item.setData(PROPOSAL_ROLE, p)
        item.setToolTip(p.note or f"The DAT calls it {p.dat_game}.")
        self.list.addItem(item)

    def _tick_all(self, on: bool) -> None:
        self.list.blockSignals(True)
        for i in range(self.list.count()):
            item = self.list.item(i)
            if item.data(PROPOSAL_ROLE) is not None:
                item.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self.list.blockSignals(False)
        self.list.viewport().update()
        self._count()

    def _chosen(self) -> list[grn.Proposal]:
        out = []
        for i in range(self.list.count()):
            item = self.list.item(i)
            p = item.data(PROPOSAL_ROLE)
            if p is not None and item.checkState() == Qt.CheckState.Checked:
                out.append(p)
        return out

    def _count(self) -> None:
        n = len(self._chosen())
        self.go.setText(f"Rename {n} file{'s' if n != 1 else ''}")
        self.go.setEnabled(n > 0)
        total = sum(1 for i in range(self.list.count()) if self.list.item(i).data(PROPOSAL_ROLE) is not None)
        self.count_label.setText(f"{n} of {total} ticked" if total else "")
        self.pick_all.setEnabled(total > 0)
        self.pick_none.setEnabled(total > 0)
        if self._skipped:
            first = self._skipped[0]
            more = f" (and {len(self._skipped) - 1} more)" if len(self._skipped) > 1 else ""
            self.note.setText(f"{len(self._skipped)} left alone: {first[0]}: {first[1]}{more}.")
        else:
            self.note.setText("")

    # ---- possible matches ------------------------------------------------------------------------------------------
    def _look(self) -> None:
        if self._find is None:
            return
        self.look.setEnabled(False)
        self.look.setText("Looking...")
        find, stop = self._find, self._stop

        def work() -> None:
            try:
                self._possible_in.emit(find(stop, lambda _t: None))
            except Exception as exc:  # noqa: BLE001 - shown in the window, never lost on the thread
                self._possible_in.emit(exc)

        threading.Thread(target=work, daemon=True).start()

    def _on_possible(self, result) -> None:
        if isinstance(result, Exception):
            self.look.setText("Look for possible matches")
            self.look.setEnabled(True)
            self.note.setText(f"The search failed: {result}")
            return
        have = {p.game_id for p in self._chosen()} | {self.list.item(i).data(PROPOSAL_ROLE).game_id for i in range(self.list.count())
                                                       if self.list.item(i).data(PROPOSAL_ROLE) is not None}
        new = [p for p in result.proposals if p.game_id not in have]
        for i in range(self.list.count()):  # (the 'nothing to rename' line goes once there is something)
            if self.list.item(i).data(PROPOSAL_ROLE) is None and new:
                self.list.takeItem(i)
                break
        for p in new:
            self._add(p, checked=False)
        self._skipped += result.skipped
        self.look.setText(f"{len(new)} possible match{'es' if len(new) != 1 else ''} found" if new else "No possible matches found")
        self._count()

    # ---- finishing ---------------------------------------------------------------------------------------------------
    def _go(self) -> None:
        self.selected = self._chosen()
        if self.selected:
            self.accept()

    def _undo(self) -> None:
        self.undo_requested = True
        self.accept()

    def done(self, code: int) -> None:  # noqa: N802
        self._stop.set()  # (a search still going stops)
        super().done(code)
