"""The Match game window: say which game in the library a PC recomp plays.

It replaces the little menu of "Use X / Not X / Choose another game". Here are the games Distill thinks it is, then a search box for the
whole library. Click a game to highlight it, then OK. Nothing is changed until OK.

    chosen      the id of the game picked ('' = nothing picked)
    cleared     True when "Forget my choices" was pressed (the page undoes the pick and the 'not this' marks)
    rejected    ids the player said are not it ("Not this one")
"""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import QAbstractItemView, QCheckBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget

from .. import recompmatch
from .frameless import FramelessDialog, hairline
from .theme import T
from .widgets import accent_button, hint

BROWSE_MAX = 200  # a library of thousands of games is never put in a list all at once: the first of them, then "type to search"
ID_ROLE, KIND_ROLE = Qt.ItemDataRole.UserRole, Qt.ItemDataRole.UserRole + 1


def _detail(g, label) -> str:
    """'USA · RomM' or 'USA · bloodborne.pkg': what tells two games of the same name apart."""
    bits = [getattr(g, "region", "") or "", label(g.source) if getattr(g, "source", "") and not getattr(g, "installed", True) else ""]
    if not bits[1]:
        name = (g.path or "").replace("\\", "/").rsplit("/", 1)[-1]
        bits[1] = name if name and name != g.name else ""
    return "  ·  ".join(b for b in bits if b)


class MatchGameDialog(FramelessDialog):
    def __init__(self, parent: QWidget, project: str, recomp, games: list, suggested: list, picked: str = "", has_nots: bool = False,
                 source_label=lambda sid: sid):
        super().__init__(parent, "Match game", "search", (640, 640), (520, 480))
        self.chosen = ""
        self.cleared = False
        self.rejected: list[str] = []
        self._r, self._games, self._label = recomp, games, source_label
        self._suggested = list(suggested)
        self._picked = picked
        lay = self.content
        body = QVBoxLayout()
        body.setContentsMargins(20, 16, 20, 12)
        body.setSpacing(10)
        ask = QLabel(f"Which game does {project} play?")
        ask.setWordWrap(True)
        ask.setObjectName("muted")
        body.addWidget(ask)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search your library by name")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda _t: self._later.start())
        self.everywhere = QCheckBox("All consoles")
        self.everywhere.setToolTip(f"Also show games filed under a console other than {recomp.system}.")
        self.everywhere.toggled.connect(lambda _on: self._fill())
        row.addWidget(self.search, 1)
        row.addWidget(self.everywhere)
        body.addLayout(row)

        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list.setUniformItemSizes(False)
        self.list.itemSelectionChanged.connect(self._selection_changed)
        self.list.itemDoubleClicked.connect(lambda item: self._ok() if item.data(KIND_ROLE) != "head" else None)
        T.bind_css(self.list, lambda: (
            f"QListWidget {{ background: {T.input.name()}; border: 1px solid {T.border.name()}; border-radius: 12px; padding: 6px; outline: 0; }}"
            f"QListWidget::item {{ border: 1px solid transparent; border-radius: 8px; padding: 8px 10px; }}"
            f"QListWidget::item:hover {{ background: {T.hover.name()}; }}"
            f"QListWidget::item:selected {{ background: {T.select.name()}; border: 1px solid {T.accent.name()}; color: {T.fg.name()}; }}"))
        body.addWidget(self.list, 1)
        self.note = hint("")
        body.addWidget(self.note)
        lay.addLayout(body, 1)

        lay.addWidget(hairline())
        foot = QHBoxLayout()
        foot.setContentsMargins(20, 12, 20, 14)
        foot.setSpacing(8)
        self.not_this = QPushButton("Not this one")
        self.not_this.setToolTip("Stop suggesting the highlighted game for this project.")
        self.not_this.setAutoDefault(False)
        self.not_this.setEnabled(False)
        self.not_this.clicked.connect(self._reject_selected)
        self.forget = QPushButton("Forget my choices")
        self.forget.setToolTip("Go back to what Distill finds by itself: undo the game you picked and the ones you said are not it.")
        self.forget.setAutoDefault(False)
        self.forget.clicked.connect(self._forget)
        self.forget.setVisible(bool(picked) or has_nots)
        foot.addWidget(self.not_this)
        foot.addWidget(self.forget)
        foot.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        self.ok = accent_button("OK")
        self.ok.setAutoDefault(False)
        self.ok.setMinimumWidth(96)
        self.ok.setEnabled(False)
        self.ok.clicked.connect(self._ok)
        foot.addWidget(cancel)
        foot.addWidget(self.ok)
        lay.addLayout(foot)

        self._later = QTimer(self)  # typing waits a moment, so a long library is searched once per pause, not once per key
        self._later.setSingleShot(True)
        self._later.setInterval(160)
        self._later.timeout.connect(self._fill)
        self._selected_id = picked  # the game chosen before stays highlighted when it is in the list
        self._fill()
        self.search.setFocus()

    # ---- the list ---------------------------------------------------------------------------------------------
    def _header(self, text: str) -> None:
        item = QListWidgetItem(text)
        item.setFlags(Qt.ItemFlag.NoItemFlags)  # a heading: it cannot be highlighted or clicked
        item.setData(KIND_ROLE, "head")
        f = item.font()
        f.setBold(True)
        f.setPointSizeF(max(8.0, f.pointSizeF() - 1))
        item.setFont(f)
        item.setForeground(T.fg3)
        item.setSizeHint(QSize(0, 30))
        self.list.addItem(item)

    def _add(self, g, kind: str) -> None:
        detail = _detail(g, self._label)
        item = QListWidgetItem(g.name + (f"\n{detail}" if detail else ""))
        item.setData(ID_ROLE, g.id)
        item.setData(KIND_ROLE, kind)
        item.setToolTip(g.path or g.name)
        item.setSizeHint(QSize(0, 52 if detail else 38))
        self.list.addItem(item)
        if g.id == self._selected_id:
            item.setSelected(True)
            self.list.scrollToItem(item)

    def _fill(self) -> None:
        self._selected_id = self._current_id()
        self.list.blockSignals(True)
        self.list.clear()
        query = self.search.text().strip()
        everywhere = self.everywhere.isChecked()
        shown = 0
        if not query and self._suggested:
            self._header("DISTILL THINKS IT IS")
            for g in self._suggested:
                self._add(g, "guess")
            shown += len(self._suggested)
        found = recompmatch.search(self._r, self._games, query, everywhere, limit=BROWSE_MAX if not query else 80)
        guessed = {g.id for g in self._suggested} if not query else set()
        found = [g for g in found if g.id not in guessed]
        if found:
            self._header("SEARCH RESULTS" if query else f"ALL {self._r.system.upper()} GAMES" if not everywhere else "ALL GAMES")
            for g in found:
                self._add(g, "result")
            shown += len(found)
        self.list.blockSignals(False)
        if not shown:
            self.note.setText(f"Nothing in your library matches “{query}”." + ("" if everywhere else " Try All consoles.") if query
                              else f"Your library has no {self._r.system} games yet. Scan your games in Games first.")
        elif not query and len(found) >= BROWSE_MAX:
            self.note.setText("Showing the first games only. Type a name to search all of them.")
        else:
            self.note.setText("")
        self._selection_changed()

    def _current_id(self) -> str:
        items = self.list.selectedItems() if hasattr(self, "list") else []
        return items[0].data(ID_ROLE) or "" if items else getattr(self, "_selected_id", "")

    def _selection_changed(self) -> None:
        items = self.list.selectedItems()
        pick = items[0] if items and items[0].data(KIND_ROLE) != "head" else None
        self.ok.setEnabled(pick is not None)
        self.not_this.setEnabled(pick is not None and pick.data(KIND_ROLE) == "guess")

    # ---- the answers ------------------------------------------------------------------------------------------
    def _ok(self) -> None:
        items = self.list.selectedItems()
        if items and items[0].data(KIND_ROLE) != "head":
            self.chosen = items[0].data(ID_ROLE)
            self.accept()

    def _reject_selected(self) -> None:
        items = self.list.selectedItems()
        if not items or items[0].data(KIND_ROLE) != "guess":
            return
        gid = items[0].data(ID_ROLE)
        self.rejected.append(gid)
        self._suggested = [g for g in self._suggested if g.id != gid]
        self._selected_id = ""
        self.list.clearSelection()
        self._fill()

    def _forget(self) -> None:
        self.cleared = True
        self.accept()
