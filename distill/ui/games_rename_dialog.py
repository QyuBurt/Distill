"""The Games page's "Rename files from my DATs..." window: files whose contents are a known dump under another name (ticked), and on request
files whose name only looks like a DAT entry (not ticked: the player decides). Nothing is renamed here: the window hands the ticked ones back
(`selected`), or says Undo was asked for (`undo_requested`), and the Games page does the work (gamerename.py)."""
from __future__ import annotations

import threading
from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget

from .. import gamerename as grn
from .frameless import FramelessDialog, hairline
from .theme import T
from .widgets import accent_button, hint

PROPOSAL_ROLE = Qt.ItemDataRole.UserRole + 1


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
        intro = hint("These files are a known good dump (checked against your DAT folder) but are named something else. Each one is renamed to the "
                     "DAT's name. The game keeps everything you've set up for it: favourite, play time, collections, pictures, and its patches and "
                     "RetroArch saves and save states go with it (the saves are backed up first). Saves another emulator keeps under the file's name "
                     "are not known to Distill and would need renaming by hand. Nothing is overwritten, and you can undo the last rename.", live=True)
        intro.setContentsMargins(22, 14, 22, 0)
        outer.addWidget(intro)
        self.list = QListWidget()
        self.list.setUniformItemSizes(False)
        self.list.setWordWrap(True)
        self.list.setStyleSheet("QListWidget { background: transparent; border: none; } QListWidget::item { padding: 6px 4px; }")
        self.list.itemChanged.connect(lambda _i: self._count())
        holder = QVBoxLayout()
        holder.setContentsMargins(22, 10, 22, 0)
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
