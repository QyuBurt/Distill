"""The Edit game window: opened from the pencil on a game's poster. It is laid out like the Add recomp window (the poster with its search / upload /
remove buttons on the left, the details on the right). Typing a game name and leaving the box (or pressing Look up) searches the LaunchBox Games
Database; the best entry fills in the platform, developer, publisher, year and genre where they are still empty, and every entry found is listed so
the right one (a game often exists on several platforms) can be picked, which fills in all of them. Nothing is saved until Save is pressed."""
from __future__ import annotations

import html as html_lib
import threading
import webbrowser
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListView, QListWidget, QListWidgetItem, QMenu, QMessageBox,
                               QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from .. import apikeys
from .. import datlibrary
from .. import gameexport, gameimport, launchprofile as lp, streaming
from .. import games as gm
from .. import gamemedia
from .. import linksource, romm, torrentsource
from .. import recomps as rc
from .. import sources as src
from . import icons, msgbox
from .emu_cards import chip_css, clear_layout
from .frameless import FramelessDialog, hairline
from .games_edit_tabs import EmulatorTab, MediaTab, tabs_css
from .games_folder_dialog import FolderBreakdownDialog, games_word
from .games_widgets import ROMM_COLOUR, ElideLabel, StarRating
from .recomp_dialog import EMPTY_NOTE, REMOVED_NOTE, CoverSearchDialog, PosterBox, _caption, _icon_button, _stack, pick_picture
from .tabs import MediaTabs
from .theme import T
from .widgets import cancel_button, StatusLabel, accent_button, hint, symbolize, ToggleCheckBox


def _save_png(src: Path, dst: Path) -> bool:
    """A copy of a poster as PNG, which is what Sunshine reads (Qt does the decoding, so WebP and JPEG posters work too)."""
    image = QImage(str(src))
    if image.isNull():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    return image.save(str(dst), "PNG")


class _CollapsingStatus(StatusLabel):
    """A status line that is only there while it has something to say."""

    def setText(self, text: str) -> None:  # noqa: N802 - Qt's name
        super().setText(text)
        self.setVisible(bool(text))


class EditGameDialog(FramelessDialog):
    _found = Signal(int, object, str)  # (lookup number, [gm.Match] or None, what went wrong), sent from the worker thread

    def __init__(self, parent: QWidget, game: gm.Game, systems: list[str], sgdb_key: str = "", cover: QPixmap | None = None, *, media_key: str = "",
                 emu_info: Callable[[str], gm.EmulatorOptions] | None = None, manage: Callable[[], None] | None = None,
                 tag_choices: list[str] | None = None, profile: lp.Profile | None = None):
        """`media_key` (the name the game's pictures are kept under) adds the Media tab; `emu_info` (what can play a platform) adds the Emulator tab,
        and `manage` opens the Platform setup window from it."""
        super().__init__(parent, "Edit game", "edit", (820, 760), (700, 560))
        self.game, self.sgdb_key = game, sgdb_key
        self.media_plan = gamemedia.MediaPlan()  # what the Media tab was told to do: carried out by the page when Save is pressed
        self.emulator: str | None = None  # the launch choice Save was pressed with ('' = automatic); None = unchanged
        self.chosen_emulator = ""  # the launch choice the Emulator tab shows when Save is pressed ('' = automatic)
        self.make_default = False  # make that choice the platform's default
        self.profile: lp.Profile | None = None  # the game's own launch settings if they were changed (None = unchanged)
        self.launch_args: dict[str, str] = {}  # launch options changed on the Emulator tab: emulator id -> options ('' = Distill's own)
        self.media_tab: MediaTab | None = None
        self.emu_tab: EmulatorTab | None = None
        self.values: dict[str, str | int | None] | None = None  # what Save was pressed with (see gm.GameStore.update_details)
        self.cover_data: bytes | None = None  # a cover chosen here, to be kept when Save is pressed
        self.cover_off = False  # the cover that is kept on disk is to be taken off
        self._cover_on_disk = gm.cover_path(game) is not None
        self._alive = True
        self._serial = 0  # the lookup whose answer is wanted; older ones are ignored
        self._looked_for = game.name  # the name last searched (or opened with): leaving the box unchanged doesn't search again
        self._matches: list[gm.Match] = []
        self.picked: gm.Match | None = None  # the entry the player chose in the lookup list, if they did: the game is linked to it for good
        self._touched: set[str] = set()  # fields the person typed into: a lookup never overwrites them
        self.setWindowTitle(f"Edit {game.name}")
        outer = self.content

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        scroll.viewport().setAutoFillBackground(False)
        body_host = QWidget()
        body_host.setObjectName("gameBody")
        body_host.setStyleSheet("#gameBody { background: transparent; }")
        scroll.setWidget(body_host)
        top = QHBoxLayout(body_host)
        top.setContentsMargins(20, 18, 20, 18)
        top.setSpacing(24)

        left = QVBoxLayout()
        left.setSpacing(10)
        self.poster = PosterBox()
        self.poster.set_pixmap(cover)
        left.addWidget(self.poster, 0, Qt.AlignmentFlag.AlignHCenter)
        tools = QHBoxLayout()
        tools.setSpacing(8)
        tools.addStretch(1)
        self.search_btn = _icon_button("search", "Find a cover: the LaunchBox Games Database or SteamGridDB")
        self.upload_btn = _icon_button("upload", "Upload a cover from this computer")
        self.delete_btn = _icon_button("trash", "Remove the cover", danger=True)
        self.search_btn.clicked.connect(self._cover_menu)
        self.upload_btn.clicked.connect(self._upload_cover)
        self.delete_btn.clicked.connect(self._remove_cover)
        for b in (self.search_btn, self.upload_btn, self.delete_btn):
            tools.addWidget(b)
        tools.addStretch(1)
        left.addLayout(tools)
        left.addStretch(1)
        top.addLayout(left)

        right = QVBoxLayout()
        right.setSpacing(12)
        top.addLayout(right, 1)
        self.name = QLineEdit(game.name)
        self.name.setPlaceholderText("The game's name, e.g. Super Metroid")
        self.name.setClearButtonEnabled(True)
        self.name.editingFinished.connect(self._name_done)
        self.look_btn = accent_button("Look up")
        self.look_btn.setAutoDefault(False)
        self.look_btn.setToolTip("Search the LaunchBox Games Database for this name. It fills in the platform, developer, publisher, year and genre.")
        symbolize(self.look_btn, "search", width=48)
        self.look_btn.clicked.connect(lambda: self._look(force=True))
        row = QHBoxLayout()
        row.setSpacing(8)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.name, 1)
        row.addWidget(self.look_btn)
        holder = QWidget()
        holder.setLayout(row)
        right.addLayout(_stack("Game name", holder))
        self.status = _CollapsingStatus("")  # an empty message takes no room: it left a gap under the name field
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)
        self.status.setVisible(False)
        right.addWidget(self.status)
        self.results = QListWidget()
        self.results.setFixedHeight(122)
        self.results.setVisible(False)
        self.results.setFrameShape(QFrame.Shape.NoFrame)
        T.bind_css(self.results, lambda: (
            f"QListWidget {{ background: {T.input.name()}; border: 1px solid {T.card_border.name()}; border-radius: 10px; outline: 0; padding: 4px; }}"
            f"QListWidget::item {{ padding: 5px 8px; border-radius: 6px; color: {T.fg2.name()}; }}"
            f"QListWidget::item:hover {{ background: {T.hover.name()}; }}"
            f"QListWidget::item:selected {{ background: {T.select.name()}; color: {T.title.name()}; }}"))
        self.results.itemClicked.connect(self._pick)
        right.addWidget(self.results)

        self.system = QComboBox()
        self.system.setEditable(True)
        self.system.addItems(systems)
        self.system.setCurrentText("" if game.system == gm.UNKNOWN else game.system)
        self.system.lineEdit().setPlaceholderText("e.g. Super Nintendo")
        self.system.lineEdit().textEdited.connect(lambda _t: self._touched.add("system"))
        self.system.activated.connect(lambda _i: self._touched.add("system"))
        right.addLayout(_stack("Platform", self.system))
        self.developer = self._field("developer", game.developer, "e.g. Nintendo R&D1")
        self.publisher = self._field("publisher", game.publisher, "e.g. Nintendo")
        self.year = self._field("year", game.year, "e.g. 1994")
        self.genre = self._field("genre", game.genre, "e.g. Action, Platform")
        pair = QHBoxLayout()
        pair.setSpacing(12)
        pair.addLayout(_stack("Developer", self.developer), 1)
        pair.addLayout(_stack("Publisher", self.publisher), 1)
        right.addLayout(pair)
        pair2 = QHBoxLayout()
        pair2.setSpacing(12)
        pair2.addLayout(_stack("Year released", self.year), 1)
        pair2.addLayout(_stack("Genre", self.genre), 2)
        right.addLayout(pair2)
        self.stars = StarRating(game.rating)
        self.status_box = QComboBox()
        self.status_box.addItem("No status", "")
        for key, label in gm.STATUSES.items():
            self.status_box.addItem(label, key)
        self.status_box.setCurrentIndex(max(0, self.status_box.findData(game.status)))
        mine = QHBoxLayout()
        mine.setSpacing(12)
        mine.addLayout(_stack("Your rating", self.stars), 1)
        mine.addLayout(_stack("Status", self.status_box), 1)
        right.addLayout(mine)
        self.notes = QPlainTextEdit(game.notes)
        self.notes.setPlaceholderText("Your own notes: where you got to, tips, what to try next")
        self.notes.setFixedHeight(78)
        right.addLayout(_stack("Notes", self.notes))
        self.tag_choices = list(tag_choices or [])  # tags the library already uses, offered under the box (most used first)
        self.tags = QLineEdit(", ".join(gm.split_tags(game.tags)))
        self.tags.setPlaceholderText("co-op, couch, kids")
        self.tags.setClearButtonEnabled(True)
        self.tags.setToolTip("Your own labels for the game, separated by commas. They can be searched and filtered on.")
        right.addLayout(_stack("Tags", self.tags))
        self.tag_hint = QLabel()
        self.tag_hint.setWordWrap(True)
        self.tag_hint.setTextFormat(Qt.TextFormat.RichText)
        self.tag_hint.linkActivated.connect(self._add_tag)
        T.bind_css(self.tag_hint, lambda: f"color: {T.fg3.name()}; font-size: 12px; background: transparent;")
        self.tags.textChanged.connect(lambda _t: self._suggest_tags())
        right.addWidget(self.tag_hint)
        self._suggest_tags()
        right.addWidget(hint(f"File: {game.path}"))
        right.addStretch(1)

        self.tabs = MediaTabs()
        T.bind_css(self.tabs, tabs_css)
        self.tabs.addTab(scroll, "Details")
        if media_key:
            self.media_tab = MediaTab(media_key, self._media_lookup, sgdb_key,
                                      {"find": lambda: self._cover_menu(self.media_tab.cover_row.find_btn), "file": self._upload_cover, "remove": self._remove_cover},
                                      self.media_plan)
            self.media_tab.set_cover(cover)
            self.tabs.addTab(self.media_tab, "Media")
        if emu_info is not None:
            self.emu_tab = EmulatorTab(game.emulator, lambda: self.system.currentText().strip(), emu_info, manage, profile)
            self.tabs.addTab(self.emu_tab, "Emulator")
        self._tabs_timer = QTimer(self)  # the platform changing (typed, picked, or filled in by a lookup) updates the other tabs, once typing pauses
        self._tabs_timer.setSingleShot(True)
        self._tabs_timer.setInterval(350)
        self._tabs_timer.timeout.connect(self._refresh_tabs)
        self.system.currentTextChanged.connect(lambda _t: self._tabs_timer.start())
        self.tabs.tabBar().setVisible(self.tabs.count() > 1)  # (a window opened without them looks as it always did)
        outer.addWidget(self.tabs, 1)

        self.problem = QLabel()
        self.problem.setWordWrap(True)
        self.problem.setTextFormat(Qt.TextFormat.RichText)
        self.problem.setContentsMargins(20, 8, 20, 0)
        self.problem.setVisible(False)
        outer.addWidget(self.problem)
        outer.addWidget(hairline())
        foot = QHBoxLayout()
        foot.setContentsMargins(20, 12, 20, 14)
        foot.setSpacing(8)
        foot.addStretch(1)
        cancel = cancel_button(self)
        self.save_btn = accent_button("Save")
        self.save_btn.setAutoDefault(False)
        self.save_btn.setMinimumWidth(110)
        self.save_btn.clicked.connect(self._accept)
        foot.addWidget(cancel)
        foot.addWidget(self.save_btn)
        outer.addLayout(foot)
        self._found.connect(self._on_found)
        self._cover_buttons()
        self._start = self._snapshot()  # the fields as they opened: Cancel asks before throwing away anything different

    def _snapshot(self) -> tuple:
        return (self.name.text().strip(), self.system.currentText().strip(), self.developer.text(), self.publisher.text(), self.year.text().strip(),
                self.genre.text(), self.stars.value(), str(self.status_box.currentData() or ""), self.notes.toPlainText(), self.tags.text())

    def _has_changes(self) -> bool:
        if self._snapshot() != self._start or self.cover_data is not None or self.cover_off or not self.media_plan.empty():
            return True
        tab = self.emu_tab
        return tab is not None and (tab.choice() != (self.game.emulator or "") or tab.profile() != tab.start_profile)

    def reject(self) -> None:
        """Cancel, Esc and the close button: ask first if something was changed and not saved."""
        if self.values is None and self._has_changes():
            answer = msgbox.question(self, "Discard changes?", "This game has changes that are not saved. Close without saving them?")
            if answer != msgbox.SB.Yes:
                return
        super().reject()

    def _field(self, key: str, text: str, placeholder: str) -> QLineEdit:
        edit = QLineEdit(text)
        edit.setPlaceholderText(placeholder)
        edit.textEdited.connect(lambda _t, k=key: self._touched.add(k))
        return edit

    def done(self, result: int) -> None:
        self._alive = False
        if self.media_tab is not None:
            self.media_tab.closing()
        super().done(result)

    def _suggest_tags(self) -> None:
        """Under the Tags box: the library's tags this game doesn't have yet, to click."""
        have = {t.casefold() for t in gm.split_tags(gm.clean_tags(self.tags.text()))}
        offer = [t for t in self.tag_choices if t.casefold() not in have][:10]
        colour = T.accent_text.name()
        self.tag_hint.setText("Add: " + "  ".join(f'<a href="{t}" style="color: {colour}; text-decoration: none;">{t}</a>' for t in offer) if offer else "")
        self.tag_hint.setVisible(bool(offer))

    def _add_tag(self, tag: str) -> None:
        text = self.tags.text().strip().rstrip(",").strip()
        self.tags.setText(f"{text}, {tag}" if text else tag)

    def _refresh_tabs(self) -> None:
        for tab in (self.media_tab, self.emu_tab):
            if tab is not None:
                tab.refresh()

    def _media_lookup(self) -> tuple[str, str, str]:
        """(name, LaunchBox platform, platform) as the Details tab has them now: what the Media tab searches for."""
        system = self.system.currentText().strip()
        return (self.name.text().strip() or self.game.title, gm.LB_PLATFORM_NAMES.get(system, "" if system in ("", gm.UNKNOWN) else system), system)

    def _say(self, text: str, kind: str = "bad") -> None:
        colour = {"bad": T.bad, "warn": T.warn, "ok": T.ok}[kind].name()
        self.problem.setText(f'<span style="color:{colour}">{text}</span>')
        self.problem.setVisible(True)

    # ---- the cover ------------------------------------------------------------------------------------------
    def _cover_buttons(self) -> None:
        self.delete_btn.setEnabled(self.poster.has_picture())

    def _show_cover(self, data: bytes) -> None:
        pix = QPixmap()
        if not pix.loadFromData(data):
            self._say("Distill couldn't show that picture.")
            return
        self.poster.set_pixmap(pix)
        self.cover_data, self.cover_off = data, False
        self.problem.setVisible(False)
        self._cover_buttons()
        if self.media_tab is not None:
            self.media_tab.set_cover(pix)

    def _cover_menu(self, anchor: QWidget | None = None) -> None:
        menu = QMenu(self)
        menu.addAction("LaunchBox Games Database...", self._search_launchbox)
        menu.addAction("SteamGridDB...", self._search_sgdb)
        button = anchor if isinstance(anchor, QWidget) else self.search_btn  # (a button's clicked signal passes a bool, not a widget)
        menu.exec(button.mapToGlobal(button.rect().bottomLeft()))

    def _search_launchbox(self) -> None:
        system = self.system.currentText().strip()
        dlg = LaunchBoxCoverDialog(self, self.name.text().strip() or self.game.title, system)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.chosen:
            try:
                rc.check_cover_bytes(dlg.chosen)
            except rc.RecompError as exc:
                self._say(str(exc))
                return
            self._show_cover(dlg.chosen)

    def _search_sgdb(self) -> None:
        if not self.sgdb_key:
            self._say("Searching SteamGridDB needs a free API key. Add yours under Settings > API Keys > Games & artwork, then try again.", "warn")
            return
        dlg = CoverSearchDialog(self, self.sgdb_key, self.name.text().strip() or self.game.title)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.chosen:
            try:
                rc.check_cover_bytes(dlg.chosen)
            except rc.RecompError as exc:
                self._say(str(exc))
                return
            self._show_cover(dlg.chosen)

    def _upload_cover(self) -> None:
        if (data := pick_picture(self, self._say)) is not None:
            self._show_cover(data)

    def _remove_cover(self) -> None:
        if not self.poster.has_picture():
            return
        if self._cover_on_disk:
            self.cover_off = True  # the kept cover goes when Save is pressed, and none is looked for afterwards
        self.cover_data = None
        self.poster.set_pixmap(None)
        self.poster.set_note(REMOVED_NOTE if self.cover_off else EMPTY_NOTE)
        self.problem.setVisible(False)
        self._cover_buttons()
        if self.media_tab is not None:
            self.media_tab.set_cover(None)

    # ---- looking the name up ----------------------------------------------------------------------------------
    def _name_done(self) -> None:
        """Leaving the name box (or Enter in it) looks the name up, but only when it was changed."""
        if self.name.text().strip() and self.name.text().strip() != self._looked_for:
            self._look(force=False)

    def _look(self, force: bool) -> None:
        title = self.name.text().strip()
        if not title:
            self.status.setText("Type the game's name first.")
            return
        self._looked_for = title
        self._serial += 1
        serial, system = self._serial, self.system.currentText().strip()
        self.look_btn.setEnabled(False)  # (the line below the name says it is searching)
        self.status.setText("Searching LaunchBox and the other art sources...")

        def work() -> None:
            matches, error = None, ""
            try:
                matches = gm.launchbox_search(title, system)
            except gm.GameError as exc:
                error = str(exc)
            except Exception as exc:  # a page that can't be read must not take the window down
                error = f"The lookup failed: {exc}"
            if self._alive:
                try:
                    self._found.emit(serial, matches, error)
                except RuntimeError:  # the window is gone
                    pass

        threading.Thread(target=work, daemon=True).start()

    def _on_found(self, serial: int, matches, error: str) -> None:
        if serial != self._serial:
            return
        self.look_btn.setEnabled(True)
        self.results.clear()
        self._matches = list(matches or [])
        self.results.setVisible(bool(self._matches))
        if error:
            self.status.setText(error)
            return
        if not self._matches:
            self.status.setText("Nothing found for that name. Check the spelling, or fill the details in yourself.")
            return
        for m in self._matches:
            item = QListWidgetItem(m.label)
            item.setSizeHint(QSize(0, 30))
            self.results.addItem(item)
        current = self.system.currentText().strip().casefold()
        best = next((i for i, m in enumerate(self._matches) if m.system.casefold() == current), 0)
        on_platform = bool(current) and self._matches[best].system.casefold() == current
        self.results.setCurrentRow(best)
        self._apply(self._matches[best], overwrite=False)
        self.status.setText(f"Found {len(self._matches)} match{'es' if len(self._matches) != 1 else ''}. "
                            + ("Pick the right one below if it isn't the first." if on_platform or not current else
                               f"None is on {self.system.currentText().strip()}: pick one to move the game to its platform."))

    def _pick(self, item: QListWidgetItem) -> None:
        row = self.results.row(item)
        if 0 <= row < len(self._matches):
            self.picked = self._matches[row]
            self._apply(self._matches[row], overwrite=True)

    def _apply(self, m: gm.Match, overwrite: bool) -> None:
        """Fill the form from a match. A pick (overwrite) replaces everything; the automatic fill after a search only fills what is empty and
        what the person hasn't typed, and sets the platform only while it is unset."""
        def put(key: str, edit: QLineEdit, value: str) -> None:
            if value and (overwrite or (key not in self._touched and not edit.text().strip())):
                edit.setText(value)

        put("developer", self.developer, m.developer)
        put("publisher", self.publisher, m.publisher)
        put("year", self.year, m.year)
        put("genre", self.genre, m.genre)
        if m.system and (overwrite or (not self.system.currentText().strip() and "system" not in self._touched)):
            self.system.setCurrentText(m.system)
        if overwrite and m.title:
            self.name.setText(m.title)
            self._looked_for = m.title

    # ---- the answer ------------------------------------------------------------------------------------------
    def _accept(self) -> None:
        title = self.name.text().strip()
        system = self.system.currentText().strip()
        if not system and self.game.system == gm.UNKNOWN:
            system = gm.UNKNOWN  # still unplaced: the other details can be saved without one
        elif not system:
            self._say("Choose the platform this game is for.")
            return
        year = self.year.text().strip()
        if year and not (year.isdigit() and len(year) == 4):
            self._say("The year should be four digits, like 1994 (or empty).")
            return
        self.values = {
            "title": "" if title in ("", self.game.title) else title,
            "system": None if system == self.game.system else system,  # not pinned unless the person changed it
            "developer": self.developer.text(), "publisher": self.publisher.text(), "year": year, "genre": self.genre.text(),
            "rating": self.stars.value(), "status": str(self.status_box.currentData() or ""), "notes": self.notes.toPlainText(),
            "tags": self.tags.text(),
        }
        if self.emu_tab is not None:
            choice = self.emu_tab.choice()
            self.chosen_emulator = choice
            self.emulator = choice if choice != (self.game.emulator or "") else None
            self.make_default = bool(choice) and self.emu_tab.default_requested()
            self.launch_args = self.emu_tab.launch_args()
            changed = self.emu_tab.profile()
            self.profile = changed if changed != self.emu_tab.start_profile else None
        self.accept()


def _health_dot(colour: QColor, size: int = 12) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(colour)
    p.drawEllipse(1, 1, size - 2, size - 2)
    p.end()
    return QIcon(pix)


class PlatformSetupDialog(FramelessDialog):
    """One place for each platform: what plays it by default, the launch options of that emulator, and the BIOS files it asks for. The list on the
    left shows which platforms are ready, so a missing BIOS or a removed emulator shows up here before a game is started."""

    def __init__(self, parent: QWidget, store: gm.GameStore, retro: Callable[[], gm.RetroSetup | None],
                 emus_for: Callable[[str], dict[str, gm.Standalone]], start: str = ""):
        super().__init__(parent, "Platform setup", "gamepad", (900, 580), (740, 460))
        self.store, self._retro, self._emus_for = store, retro, emus_for
        self.changed = False  # a default or launch option was changed
        self._setup = retro()
        self._rows: dict[str, gm.PlatformHealth] = {}
        self._system = ""
        self._loading = False
        outer = self.content
        body = QHBoxLayout()
        body.setContentsMargins(20, 14, 20, 8)
        body.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(8)
        self.overview = QLabel()
        self.overview.setWordWrap(True)
        self.platforms = QListWidget()
        self.platforms.setFixedWidth(250)
        self.platforms.setFrameShape(QFrame.Shape.NoFrame)
        self.platforms.setIconSize(QSize(12, 12))
        T.bind_css(self.platforms, lambda: (
            f"QListWidget {{ background: {T.input.name()}; border: 1px solid {T.card_border.name()}; border-radius: 10px; outline: 0; padding: 4px; }}"
            f"QListWidget::item {{ padding: 7px 8px; border-radius: 6px; color: {T.fg2.name()}; }}"
            f"QListWidget::item:hover {{ background: {T.hover.name()}; }}"
            f"QListWidget::item:selected {{ background: {T.select.name()}; color: {T.title.name()}; }}"))
        self.platforms.currentItemChanged.connect(lambda item, _p=None: self._show(str(item.data(Qt.ItemDataRole.UserRole)) if item else ""))
        left.addWidget(self.overview)
        left.addWidget(self.platforms, 1)
        body.addLayout(left)

        right = QVBoxLayout()
        right.setSpacing(12)
        body.addLayout(right, 1)
        self.title = QLabel()
        self.title.setObjectName("pageTitle")
        self.title.setStyleSheet("font-size: 16pt;")
        self.state = QLabel()
        self.state.setWordWrap(True)
        self.state.setTextFormat(Qt.TextFormat.RichText)
        right.addWidget(self.title)
        right.addWidget(self.state)
        self.with_box = QComboBox()
        self.with_box.setToolTip("What starts this platform's games, unless a game has its own choice.")
        self.with_box.activated.connect(self._save_default)
        right.addLayout(_stack("Play with", self.with_box))
        self.opts = QLineEdit()
        self.opts.editingFinished.connect(self._save_options)
        self.opts_box = QWidget()
        opts_lay = _stack("Launch options", self.opts)
        self.opts_note = hint("")
        opts_lay.addWidget(self.opts_note)
        opts_lay.setContentsMargins(0, 0, 0, 0)
        self.opts_box.setLayout(opts_lay)
        right.addWidget(self.opts_box)
        self.bios_box = QWidget()
        bios = QVBoxLayout(self.bios_box)
        bios.setContentsMargins(0, 0, 0, 0)
        bios.setSpacing(6)
        bios.addWidget(_caption("BIOS files"))
        self.bios_text = QLabel()
        self.bios_text.setWordWrap(True)
        self.bios_text.setTextFormat(Qt.TextFormat.RichText)
        self.bios_open = QPushButton("Open the BIOS folder")
        self.bios_open.setAutoDefault(False)
        symbolize(self.bios_open, "folder-open", "Open the BIOS folder")
        self.bios_open.clicked.connect(self._open_bios)
        bios.addWidget(self.bios_text)
        bios.addWidget(self.bios_open, 0, Qt.AlignmentFlag.AlignLeft)
        right.addWidget(self.bios_box)
        right.addStretch(1)
        outer.addLayout(body, 1)
        outer.addWidget(hairline())
        foot = QHBoxLayout()
        foot.setContentsMargins(20, 12, 20, 14)
        foot.setSpacing(10)
        again = QPushButton("Check again")
        again.setAutoDefault(False)
        again.setToolTip("Look at the emulators and BIOS files again, after you have installed or copied something.")
        symbolize(again, "refresh")
        again.clicked.connect(self.refresh)
        done = accent_button("Done")
        done.setAutoDefault(False)
        done.clicked.connect(self.accept)
        foot.addWidget(again)
        foot.addStretch(1)
        foot.addWidget(done)
        outer.addLayout(foot)
        self.refresh(start)

    # ---- the list -----------------------------------------------------------------------------------------
    def _colour(self, level: str) -> QColor:
        return {"ok": T.ok, "warn": T.warn, "bad": T.bad}[level]

    def refresh(self, keep: str = "") -> None:
        """Read the emulators and BIOS files again and list every platform, the ones that need attention first."""
        keep = keep if isinstance(keep, str) and keep else self._system
        self._setup = self._retro()
        rows = gm.health_overview(self.store.systems(), self.store.default_for, self._setup, self._emus_for)
        self._rows = {h.system: h for h in rows}
        self.platforms.blockSignals(True)
        self.platforms.clear()
        for h in rows:
            item = QListWidgetItem(_health_dot(self._colour(h.level)), f"{h.system}   ({h.games})")
            item.setData(Qt.ItemDataRole.UserRole, h.system)
            item.setToolTip(h.summary)
            self.platforms.addItem(item)
        self.platforms.blockSignals(False)
        self._say_overview()
        row = next((i for i, h in enumerate(rows) if h.system == keep), 0)
        if rows:
            self.platforms.setCurrentRow(row)
            self._show(rows[row].system)
        else:
            self._show("")

    def _say_overview(self) -> None:
        needs = sum(1 for r in self._rows.values() if r.level != "ok")
        if not self._rows:
            text = "No games yet."
        elif needs:
            text = f"{needs} platform{'s' if needs != 1 else ''} need{'' if needs != 1 else 's'} attention."
        else:
            text = "Every platform is ready."
        self.overview.setText(text)
        T.bind_css(self.overview, lambda: f"color: {(T.warn if needs else T.fg3).name()}; background: transparent; font-weight: 600;")

    # ---- one platform -------------------------------------------------------------------------------------
    def _show(self, system: str) -> None:
        self._system = system
        h = self._rows.get(system)
        for w in (self.with_box, self.opts_box, self.bios_box):
            w.setVisible(h is not None)
        if h is None:
            self.title.setText("")
            self.state.setText("")
            return
        self._loading = True
        emus = self._emus_for(system)
        self.title.setText(system)
        lines = [f'<span style="color:{self._colour("ok").name()}">Ready: {h.label}.</span>'] if h.level == "ok" else []
        lines += [f'<span style="color:{self._colour("bad" if not h.emulator else "warn").name()}">{long}</span>' for _short, long in h.problems]
        if h.level == "warn" and h.label:
            lines.insert(0, f"Starts with {h.label}.")
        self.state.setText("<br>".join(lines))
        choices = gm.platform_choices(system, self._setup, emus)
        self.with_box.clear()
        self.with_box.addItem(f"Automatic  ({h.label})" if h.label else "Automatic", "")
        for value, label in choices:
            self.with_box.addItem(label, value)
        self.with_box.setCurrentIndex(max(0, self.with_box.findData(h.default)))
        self.with_box.setEnabled(bool(choices))
        standalone = h.emulator not in ("", gm.RETROARCH) and h.emulator in emus
        self.opts_box.setVisible(standalone)
        if standalone:
            text, default = gm.launch_options(h.emulator, emus[h.emulator].args)
            self.opts.setText(emus[h.emulator].args)
            self.opts.setPlaceholderText(default)
            self.opts_note.setText(f"What {emus[h.emulator].name} is started with, for every platform it plays. {{rom}} is the game's file, {{dir}} its folder, "
                                   "{name} its name without the extension. Empty is Distill's own.")
        retro = h.emulator == gm.RETROARCH and self._setup is not None
        self.bios_box.setVisible(retro)
        if retro:
            info = self._setup.infos.get(h.core, {})
            needed = [f for f in gm.core_firmware(info) if not f.optional]
            if h.firmware:
                names = "<br>".join(f"&nbsp;&nbsp;{f.path}  <span style='color:{T.fg3.name()}'>{f.desc}</span>" for f in h.firmware[:8])
                self.bios_text.setText(f"<span style='color:{T.warn.name()}'>Missing from {self._setup.system_dir}:</span><br>{names}")
            else:
                self.bios_text.setText("All the BIOS files this core asks for are there." if needed else "This core doesn't ask for any BIOS files.")
            self.bios_open.setVisible(self._setup.system_dir is not None)
        self._loading = False

    def _update_row(self) -> None:
        """Work out the platform that was changed again, and show it in the list."""
        system = self._system
        old = self._rows.get(system)
        if old is None:
            return
        h = gm.platform_health(system, old.games, self.store.default_for(system), self._setup, self._emus_for(system))
        self._rows[system] = h
        for i in range(self.platforms.count()):
            item = self.platforms.item(i)
            if item.data(Qt.ItemDataRole.UserRole) == system:
                item.setIcon(_health_dot(self._colour(h.level)))
                item.setToolTip(h.summary)
        self._say_overview()
        self._show(system)

    def _save_default(self, _index: int = 0) -> None:
        if self._loading or not self._system:
            return
        self.store.set_default(self._system, str(self.with_box.currentData() or ""))
        self.changed = True
        self._update_row()

    def _save_options(self) -> None:
        h = self._rows.get(self._system)
        if self._loading or h is None or h.emulator in ("", gm.RETROARCH):
            return
        text = self.opts.text().strip()
        default = gm.launch_options(h.emulator, "")[1]
        self.store.set_setting(f"args:{h.emulator}", "" if text in ("", default) else text)
        self.changed = True

    def _open_bios(self) -> None:
        folder = self._setup.system_dir if self._setup is not None else None
        if folder is not None:
            folder.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))


class _ClickCard(QFrame):
    """A folder's or a source's card: clicking anywhere on it that is not one of its buttons (or pressing Enter / Space on it) says `clicked`."""
    clicked = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._down = False

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt's name
        self._down = event.button() == Qt.MouseButton.LeftButton
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt's name
        if self._down and event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        self._down = False
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt's name
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            return
        super().keyPressEvent(event)


class LibrariesDialog(FramelessDialog):
    """The folders that hold the player's games: add one, take one off, and whether to scan them when the Games page is opened."""

    def __init__(self, parent: QWidget, store: gm.GameStore, retro: Callable[[], gm.RetroSetup | None] | None = None,
                 sync: Callable[[src.Source], None] | None = None, watch: Callable[[Callable | None], None] | None = None):
        """`sync(source)` starts reading one source in the background (the Games page does this); `watch(handler)` hands the page the function to
        call with each read's result: (id, name, new, gone, error, manual), or None when this window closes."""
        super().__init__(parent, "Game libraries", "folder", (700, 500), (580, 380))
        self.store = store
        self._sync = sync
        self._watch = watch
        self._reading: dict[str, str] = {}  # source id -> what its row says about the last read ("Reading...", "3 new", or what went wrong)
        self._failed: set[str] = set()
        self._alive = True
        if watch is not None:
            watch(self._on_read)
        self._retro = retro or (lambda: None)  # the installed RetroArch, for exporting its playlists
        self.changed = False  # a folder was added or taken off
        self.added = False  # a folder was added, so a scan is due
        self.romm_moved = False  # the folder a source's games are installed into was changed
        self.sources_changed = False  # a source was added or edited (it has been read already: see `_read`)
        outer = self.content
        intro = hint("Distill looks through these folders for games, and works out each game's platform. Files are only read, never changed. "
                     "Sources list games that are not on this computer yet and install them into a folder of their own.")
        intro.setContentsMargins(20, 14, 20, 0)
        outer.addWidget(intro)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        scroll.viewport().setAutoFillBackground(False)
        host = QWidget()
        host.setObjectName("libHost")
        host.setStyleSheet("#libHost { background: transparent; }")
        self.rows = QVBoxLayout(host)
        self.rows.setContentsMargins(20, 12, 20, 12)
        self.rows.setSpacing(8)
        scroll.setWidget(host)
        outer.addWidget(scroll, 1)
        outer.addWidget(hairline())
        foot = QHBoxLayout()
        foot.setContentsMargins(20, 12, 20, 14)
        foot.setSpacing(10)
        self.scan_open = ToggleCheckBox("Scan when I open Games", leading=True)
        self.scan_open.setToolTip("Look through these folders for new and removed games each time you open the Games page.")
        self.scan_open.setChecked(store.setting("scan_on_open") == "1")
        self.scan_open.toggled.connect(lambda on: store.set_setting("scan_on_open", "1" if on else "0"))
        add = accent_button("Add folder...")
        add.setAutoDefault(False)
        add.clicked.connect(self._add)
        symbolize(add, "plus", "Add a folder of games")
        add_source = QPushButton("Add source...")  # games that are not on this computer yet: web links, a RomM server
        add_source.setAutoDefault(False)
        add_source.clicked.connect(self._add_source)
        symbolize(add_source, "link", "Add a source: web links or folder listings, or a RomM server, whose games are listed here and installed with a click")
        bring = QPushButton("Import / export")  # history from another front end, and the library out to one
        bring.setAutoDefault(False)
        bring.setToolTip("Import favourites, play time, ratings and collections from LaunchBox or Playnite,\n"
                         "or export your library as RetroArch playlists or Sunshine apps.")
        menu = QMenu(bring)
        menu.addAction("Import history from LaunchBox...", self._import_launchbox)
        menu.addAction("Import history from Playnite...", self._import_playnite)
        menu.addSeparator()
        menu.addAction("Export RetroArch playlists...", self._export_retroarch)
        menu.addAction("Export to Sunshine (Moonlight)...", self._export_sunshine)
        bring.setMenu(menu)
        done = QPushButton("Done")
        done.setAutoDefault(False)
        done.clicked.connect(self.accept)
        foot.addWidget(self.scan_open)
        foot.addStretch(1)
        foot.addWidget(bring)
        foot.addWidget(add_source)
        foot.addWidget(add)
        foot.addWidget(done)
        outer.addLayout(foot)
        self._fill()

    def _fill(self) -> None:
        clear_layout(self.rows)
        roots = self.store.library_roots()
        breakdown = self.store.root_breakdown()
        for root in roots:
            self.rows.addWidget(self._folder_row(root, breakdown.get(root, [])))
        have = src.all_sources()
        if have:
            self.rows.addWidget(self._section("Sources", len(have)))
            made: dict[str, int] = {}
            for g in self.store.games():
                if g.source:
                    made[g.source] = made.get(g.source, 0) + 1
            by_source = self.store.source_breakdown()
            for source in have:
                self.rows.addWidget(self._source_row(source, made.get(source.id, 0), by_source.get(source.id, [])))
        self.rows.addWidget(self._section("Dump check", 1))
        self.rows.addWidget(self._dat_row())
        self.rows.addStretch(1)

    def _folder_row(self, root: str, rows: list[tuple[str, int, int]]) -> QFrame:
        """One game folder as a card, laid out like a source's: a tile, the folder's path with how it is doing, the platforms it holds most of,
        how many games it has (big, on the right) and the buttons. Under a hairline: what happens to a game it can't place, and a nudge that the
        card opens a platform-by-platform breakdown (clicking anywhere on it does)."""
        n = sum(r[1] for r in rows)
        found = Path(root).is_dir()
        card = _ClickCard()
        card.setObjectName("libRow")
        card.setToolTip("Click to see which platforms this folder's games are on, and how many of each.")
        card.setAccessibleName(f"{root}: {games_word(n)}")
        T.bind_css(card, lambda: f"QFrame#libRow {{ background: {T.card.name()}; border: 1px solid {T.card_border.name()}; border-radius: 14px; }}"
                                 f"QFrame#libRow:hover, QFrame#libRow:focus {{ border-color: {T.fg3.name()}; }}")
        outer = QVBoxLayout(card)
        outer.setContentsMargins(14, 12, 12, 10)
        outer.setSpacing(8)
        badge_text, badge_colour = (("Not found", "bad") if not found else ("No games yet", "warn") if not n else ("Ready", "ok"))

        top = QHBoxLayout()
        top.setSpacing(12)
        tile = QLabel()
        tile.setFixedSize(42, 42)
        tile.setAlignment(Qt.AlignmentFlag.AlignCenter)

        def style_tile() -> None:
            c = QColor(T.accent_text)
            tile.setStyleSheet(f"background: rgba({c.red()}, {c.green()}, {c.blue()}, 34); border-radius: 12px;")
            tile.setPixmap(icons.pixmap("folder", c, 22))

        T.bind(tile, style_tile)
        top.addWidget(tile, 0, Qt.AlignmentFlag.AlignTop)

        text = QVBoxLayout()
        text.setSpacing(3)
        title = ElideLabel()
        title.set_full_text(root)
        title.setToolTip(root)
        T.bind_css(title, lambda: f"color: {T.title.name()}; font-weight: 700; font-size: 11pt; background: transparent;")
        text.addLayout(self._chip_row("FOLDER", lambda: QColor(T.accent_text), badge_text, badge_colour))
        text.addWidget(title)
        if not found or not n:  # (what each platform holds is in the breakdown the card opens: here only what is wrong)
            where_text = "Folder not found: its games stay listed until it is back" if not found else "Nothing found here yet: press Scan library"
            where = ElideLabel()
            where.set_full_text(where_text)
            where.setToolTip(where_text)
            T.bind_css(where, lambda: f"color: {T.fg3.name()}; background: transparent;")
            text.addWidget(where)
        top.addLayout(text, 1)

        stat = QVBoxLayout()
        stat.setSpacing(0)
        number = QLabel(f"{n:,}")
        number.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        T.bind_css(number, lambda: f"color: {T.title.name()}; font-weight: 700; font-size: 15pt; background: transparent;")
        caption = QLabel("game" if n == 1 else "games")
        caption.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        T.bind_css(caption, lambda: f"color: {T.fg3.name()}; font-size: 9pt; background: transparent;")
        stat.addWidget(number)
        stat.addWidget(caption)
        holder = QWidget()
        holder.setLayout(stat)
        holder.setMinimumWidth(64)
        top.addWidget(holder, 0, Qt.AlignmentFlag.AlignVCenter)

        show = _icon_button("folder-open", "Open this folder", size=(34, 32))
        show.setEnabled(found)
        show.clicked.connect(lambda _c=False, r=root: QDesktopServices.openUrl(QUrl.fromLocalFile(r)))
        drop = _icon_button("trash", "Take this folder off the list", danger=True, size=(34, 32))
        drop.clicked.connect(lambda _c=False, r=root: self._remove(r))
        for button in (show, drop):
            top.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        outer.addLayout(top)

        rule = QFrame()
        rule.setFixedHeight(1)
        T.bind_css(rule, lambda: f"background: {T.card_border.name()}; border: none;")
        outer.addWidget(rule)

        foot = QHBoxLayout()
        foot.setSpacing(10)
        plat = gm.folder_platform(root)
        placing = QLabel(f"Games it can't place go on {plat}" if plat else "Each game's platform is worked out from the file")
        T.bind_css(placing, lambda: f"color: {T.fg3.name()}; font-size: 9pt; background: transparent;")
        more = QLabel("Platform breakdown  ›")
        T.bind_css(more, lambda: f"color: {T.fg3.name()}; font-size: 9pt; background: transparent;")
        foot.addWidget(placing, 1)
        foot.addWidget(more, 0)
        outer.addLayout(foot)
        card.clicked.connect(lambda r=root, data=rows, ok=found: FolderBreakdownDialog(self, r, data, ok).exec())
        return card

    def _dat_row(self) -> QFrame:
        """The DAT folder: where the player keeps No-Intro / Redump DAT files. With it set, the Games menu can check every file against them (a badge on
        each poster says good dump / incomplete / doesn't match) and rename files to the DAT's name."""
        folder = self.store.setting("dat_folder")
        row = QFrame()
        row.setObjectName("libRow")
        T.bind_css(row, lambda: f"QFrame#libRow {{ background: {T.card.name()}; border: 1px solid {T.card_border.name()}; border-radius: 14px; }}")
        outer = QVBoxLayout(row)
        outer.setContentsMargins(14, 12, 12, 12)
        outer.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(10)
        title = QLabel("DAT folder")
        T.bind_css(title, lambda: f"color: {T.title.name()}; background: transparent; font-weight: 700;")
        top.addWidget(title)
        top.addStretch(1)
        choose = QPushButton("Change..." if folder else "Browse...")
        choose.setAutoDefault(False)
        choose.clicked.connect(self._pick_dat_folder)
        top.addWidget(choose)
        if folder:
            clear = symbolize(QPushButton("Clear"), "eraser", "Clear", width=44)
            clear.setAutoDefault(False)
            clear.clicked.connect(lambda: self._set_dat_folder(""))
            top.addWidget(clear)
        outer.addLayout(top)
        if not folder:
            outer.addWidget(hint("Not set. Choose the folder where you keep your No-Intro and Redump DAT files (.dat or .xml). Distill then checks your "
                                 "games against them (Games menu > Check dumps against my DATs) and shows which files are known good dumps.", live=True))
            return row
        outer.addWidget(hint(folder, live=True))
        files = datlibrary.scan(folder)
        systems = sorted({f.system for f in files if f.system})
        if not files:
            outer.addWidget(hint("No DAT files found there (it looks for .dat and .xml files in the folder and two levels down).", live=True))
        else:
            others = len([f for f in files if not f.system])
            text = f"{len(files)} DAT file{'s' if len(files) != 1 else ''}; {len(systems)} console{'s' if len(systems) != 1 else ''} Distill knows: {', '.join(systems) or 'none'}."
            if others:
                text += f" {others} not for a console Distill has (BIOS lists and the like) and ignored."
            outer.addWidget(hint(text, live=True))
        return row

    def _pick_dat_folder(self) -> None:
        start = self.store.setting("dat_folder") or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Choose the folder with your DAT files", start)
        if chosen:
            self._set_dat_folder(chosen)

    def _set_dat_folder(self, folder: str) -> None:
        self.store.set_setting("dat_folder", folder)
        self._fill()

    def _section(self, title: str, count: int) -> QLabel:
        """The small heading over a group of cards: 'FOLDERS  ·  2', 'SOURCES  ·  1'."""
        label = QLabel(f"{title.upper()}  ·  {count}")
        label.setContentsMargins(4, 8, 0, 0)
        T.bind_css(label, lambda: f"color: {T.fg3.name()}; background: transparent; font-size: 9pt; font-weight: 700;")
        return label

    def _source_state(self, source: src.Source, count: int) -> tuple[str, str, str]:
        """(what the badge says, its colour name, the longer line under the card, '' when there is none) for one source."""
        note = self._reading.get(source.id, "")
        if source.id in self._failed:
            return "Couldn't read", "bad", note
        if note.startswith("Reading"):
            return "Reading...", "accent_text", ""
        if not src.configured(source):
            return "Needs setup", "warn", "Not finished: edit it to say where it is."
        if note:  # 'Read just now: 12 new'
            return "Up to date", "ok", note.replace("Read just now: ", "Just read: ")
        if count or self.store.setting(src.synced_setting(source), ""):
            return "Ready", "ok", ""
        return "Not read yet", "fg3", ""

    def _source_row(self, source: src.Source, count: int, rows: list[tuple[str, int, int]] | None = None) -> QFrame:
        """One source as a card. Top: a tile for what kind it is, its name with the kind and how it is doing, its address, how many games it has
        brought, and the buttons (read again, move the install folder, change, take off). Under a hairline: where its games are installed, and
        a line about the last read, in red with the reason when it failed."""
        row = _ClickCard()
        row.setObjectName("libRow")
        row.setToolTip("Click to see which platforms this source's games are on, and how many of each.")
        T.bind_css(row, lambda: f"QFrame#libRow {{ background: {T.card.name()}; border: 1px solid {T.card_border.name()}; border-radius: 14px; }}"
                               f"QFrame#libRow:hover, QFrame#libRow:focus {{ border-color: {T.fg3.name()}; }}")
        outer = QVBoxLayout(row)
        outer.setContentsMargins(14, 12, 12, 10)
        outer.setSpacing(8)
        badge_text, badge_colour, detail = self._source_state(source, count)
        failed = source.id in self._failed
        kind_colour = lambda: QColor(ROMM_COLOUR) if source.kind == "romm" else T.accent_text  # noqa: E731

        top = QHBoxLayout()
        top.setSpacing(12)
        tile = QLabel()
        tile.setFixedSize(42, 42)
        tile.setAlignment(Qt.AlignmentFlag.AlignCenter)

        def style_tile() -> None:
            c = kind_colour()
            tile.setStyleSheet(f"background: rgba({c.red()}, {c.green()}, {c.blue()}, 34); border-radius: 12px;")
            tile.setPixmap(icons.pixmap("gamepad" if source.kind == "romm" else "link", c, 22))

        T.bind(tile, style_tile)
        top.addWidget(tile, 0, Qt.AlignmentFlag.AlignTop)

        text = QVBoxLayout()
        text.setSpacing(3)
        title = ElideLabel()
        title.set_full_text(source.name)
        T.bind_css(title, lambda: f"color: {T.title.name()}; font-weight: 700; font-size: 11pt; background: transparent;")
        where_text = (linksource.summary(source.url) if source.kind == "links" else torrentsource.summary(source.url) if source.kind == "torrent"
                      else (source.url or "no address"))
        where = ElideLabel()
        where.set_full_text(where_text)
        where.setToolTip(source.url)
        T.bind_css(where, lambda: f"color: {T.fg3.name()}; background: transparent;")
        text.addLayout(self._chip_row(src.KINDS[source.kind].upper(), kind_colour, badge_text, badge_colour))
        text.addWidget(title)
        text.addWidget(where)
        top.addLayout(text, 1)

        stat = QVBoxLayout()
        stat.setSpacing(0)
        read = bool(count or self.store.setting(src.synced_setting(source), ""))
        number = QLabel(f"{count:,}" if read else "-")
        number.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        T.bind_css(number, lambda: f"color: {T.title.name()}; font-weight: 700; font-size: 15pt; background: transparent;")
        caption = QLabel("game" if count == 1 else "games" if read else "not read")
        caption.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        T.bind_css(caption, lambda: f"color: {T.fg3.name()}; font-size: 9pt; background: transparent;")
        stat.addWidget(number)
        stat.addWidget(caption)
        holder = QWidget()
        holder.setLayout(stat)
        holder.setMinimumWidth(64)
        top.addWidget(holder, 0, Qt.AlignmentFlag.AlignVCenter)

        busy = self._reading.get(source.id, "").startswith("Reading")
        refresh = _icon_button("refresh", "Read it again now: new games are added and removed ones taken off the list", size=(34, 32))
        refresh.setEnabled(self._sync is not None and not busy and src.configured(source))
        refresh.clicked.connect(lambda _c=False, s=source: self._read(s))
        move = _icon_button("folder-open", "Change the folder its games are installed into", size=(34, 32))
        move.clicked.connect(lambda _c=False, s=source: self._change_source_folder(s))
        edit = _icon_button("edit", "Change its name, address or token", size=(34, 32))
        edit.clicked.connect(lambda _c=False, s=source: self._edit_source(s))
        drop = _icon_button("trash", "Take this source off the list", danger=True, size=(34, 32))
        drop.clicked.connect(lambda _c=False, s=source: self._remove_source(s, count))
        for button in (refresh, move, edit, drop):
            top.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        outer.addLayout(top)

        rule = QFrame()
        rule.setFixedHeight(1)
        T.bind_css(rule, lambda: f"background: {T.card_border.name()}; border: none;")
        outer.addWidget(rule)

        foot = QHBoxLayout()
        foot.setSpacing(10)
        folder_path = str(src.folder(source, rc.root()))
        installs = ElideLabel()
        installs.set_full_text(f"Installs to  {folder_path}")
        installs.setToolTip(folder_path)
        T.bind_css(installs, lambda: f"color: {T.fg3.name()}; font-size: 9pt; background: transparent;")
        foot.addWidget(installs, 1)
        if detail and not failed:
            line = QLabel(detail)
            T.bind_css(line, lambda: f"color: {getattr(T, badge_colour).name()}; font-size: 9pt; background: transparent;")
            foot.addWidget(line, 0)
        more = QLabel("Platform breakdown  ›")
        T.bind_css(more, lambda: f"color: {T.fg3.name()}; font-size: 9pt; background: transparent;")
        foot.addWidget(more, 0)
        outer.addLayout(foot)
        row.clicked.connect(lambda s=source, data=[(a, b, 0) for a, b, _c in rows or []]: FolderBreakdownDialog(
            self, s.name, data, True, title="Source contents", icon="gamepad" if s.kind == "romm" else "link", note=where_text,
            empty="No games from this source are listed yet. Read it again with the refresh button on its card.").exec())
        if detail and failed:  # the reason, in full, where it can be read
            why = QLabel(detail)
            why.setWordWrap(True)
            T.bind_css(why, lambda: f"color: {T.bad.name()}; font-size: 9.5pt; background: transparent;")
            outer.addWidget(why)
        return row

    CHIP_SIZES = (84, 104)  # the width the kind chip and the status badge never go under, so every card's chips line up

    def _chip_row(self, kind_text: str, kind_colour: Callable[[], QColor], badge_text: str, badge_colour: str) -> QHBoxLayout:
        """The two chips at the top left of a card, above its title: what it is (FOLDER, ROMM) and how it is doing (Ready...). Both have one
        height and a minimum width with the text centred, so they sit in the same place and the same size on every card."""
        row = QHBoxLayout()
        row.setSpacing(8)
        kind = QLabel(kind_text)
        T.bind_css(kind, lambda: chip_css(kind_colour()))
        badge = QLabel(badge_text)
        T.bind_css(badge, lambda: self._badge_css(getattr(T, badge_colour)))
        for chip, least in zip((kind, badge), self.CHIP_SIZES):
            chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
            chip.setFixedHeight(22)
            chip.setMinimumWidth(max(least, chip.fontMetrics().horizontalAdvance(chip.text()) + 34))
            chip.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            row.addWidget(chip, 0)
        row.addStretch(1)
        return row

    @staticmethod
    def _badge_css(colour: QColor) -> str:
        r, g, b = colour.red(), colour.green(), colour.blue()
        return (f"background: rgba({r}, {g}, {b}, 28); color: {colour.name()}; border-radius: 9px; padding: 1px 10px; font-size: 9pt; "
                "font-weight: 600;")

    def _read(self, source: src.Source) -> None:
        """Read a source now (when it is added or changed, or its refresh button is pressed) and say how it went on its row."""
        if self._sync is None or not src.configured(source):
            return
        self._failed.discard(source.id)
        self._reading[source.id] = "Reading..."
        self._sync(source)
        self._fill()

    def _on_read(self, source_id: str, name: str, added: int, removed: int, error: str, _manual: bool = True) -> None:
        if not self._alive:
            return
        if error:
            self._failed.add(source_id)
            self._reading[source_id] = error
        else:
            self._failed.discard(source_id)
            bits = [f"{added} new" if added else "", f"{removed} gone" if removed else ""]
            self._reading[source_id] = "Read just now: " + (", ".join(b for b in bits if b) or "nothing changed")
        self.sources_changed = True
        try:
            self._fill()
        except RuntimeError:  # the window is going away
            pass

    def done(self, result: int) -> None:
        self._alive = False
        if self._watch is not None:
            self._watch(None)
        super().done(result)

    def _change_source_folder(self, source: src.Source) -> None:
        current = str(src.folder(source, rc.root()))
        folder = QFileDialog.getExistingDirectory(self, f"Choose where games from {source.name} are installed", current)
        if folder and folder != current:
            self.store.set_setting(src.folder_setting(source), folder)
            self.romm_moved = True
            if not self._sync:
                self._fill()
            else:
                self._read(source)  # installed games are looked for in the new folder now

    def _add_source(self) -> None:
        self._source_dialog(None)

    def _edit_source(self, source: src.Source) -> None:
        self._source_dialog(source)

    def _source_dialog(self, source: src.Source | None) -> None:
        dlg = SourceDialog(self, source)
        if dlg.exec() and dlg.saved is not None:
            self.sources_changed = True
            if self._sync is not None and src.configured(dlg.saved):
                self._read(dlg.saved)  # read it straight away, so the player sees at once whether it worked
            else:
                self._fill()

    def _remove_source(self, source: src.Source, count: int) -> None:
        folder = src.folder(source, rc.root())
        answer = msgbox.question(self, "Take source off the list", f"Take {source.name} off the list?\n\n{count} game{'s' if count != 1 else ''} from it will leave your "
                                 f"library. Games already installed stay on this computer, in {folder}. Adding the source again brings the games back.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.store.forget_root(src.root_key(source))
        src.remove(source.id)
        self._reading.pop(source.id, None)
        self._failed.discard(source.id)
        for setting in (src.folder_setting(source), src.synced_setting(source)):
            self.store.set_setting(setting, "")
        self.changed = True
        self._fill()

    def _add(self) -> None:
        roots = self.store.library_roots()
        folder = QFileDialog.getExistingDirectory(self, "Choose a folder that holds your games", roots[-1] if roots else "")
        if not folder:
            return
        if self.store.add_library_root(folder):
            self.changed = self.added = True
            self._fill()

    # ---- importing another front end's history ---------------------------------------------------------------
    def _import_launchbox(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose the folder that holds LaunchBox (the one with LaunchBox.exe)")
        if folder:
            self._run_import("LaunchBox", lambda: gameimport.read_launchbox(folder))

    def _import_playnite(self) -> None:
        pick, _tick = msgbox.ask(self, "info", "Import from Playnite",
                                 "Playnite keeps its library in a database Distill can't open, so Distill reads a JSON file exported from it.",
                                 [("Choose the file...", "accept"), ("Copy the export command", "action"), ("Cancel", "reject")], default=0, escape=2,
                                 informative="Make the file with the export command (it goes in Playnite's SDK console), or choose a JSON export you already have.")
        if pick == 1:
            QApplication.clipboard().setText(gameimport.PLAYNITE_COMMAND)
            msgbox.information(self, "Import from Playnite", "The export command is on your clipboard. Paste it into Playnite's SDK console and run it; it writes "
                               "playnite-games.json to your desktop. Then come back here and choose that file.")
        elif pick == 0:
            path, _f = QFileDialog.getOpenFileName(self, "Choose the Playnite export", "", "JSON files (*.json);;All files (*)")
            if path:
                self._run_import("Playnite", lambda: gameimport.read_playnite(path))

    def _export_retroarch(self) -> None:
        setup = self._retro()
        target = setup.playlist_dir if setup is not None else None
        text = ("Distill writes one playlist per platform, plus Favourites and one for each collection. A playlist RetroArch already has keeps everything "
                "in it; only games it doesn't have yet are added. Nothing is removed.")
        buttons = ([(f"Write to RetroArch ({target.name})", "accept")] if target is not None else []) + [("Choose a folder...", "action"), ("Cancel", "reject")]
        pick, _tick = msgbox.ask(self, "info", "Export RetroArch playlists", text, buttons, default=0, escape=len(buttons) - 1,
                                 informative=f"RetroArch's playlist folder: {target}" if target is not None else "RetroArch isn't set up in Distill yet, so each game is left "
                                 "for RetroArch to pick its core (DETECT).")
        if pick == len(buttons) - 1 or pick < 0:
            return
        folder = str(target) if (target is not None and pick == 0) else QFileDialog.getExistingDirectory(self, "Choose where to write the playlists", str(target or ""))
        if not folder:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            report = gameexport.export_retroarch(self.store, folder, setup)
        except OSError as exc:
            QApplication.restoreOverrideCursor()
            msgbox.warning(self, "Export RetroArch playlists", f"Couldn't write the playlists to {folder}: {exc}")
            return
        QApplication.restoreOverrideCursor()
        msgbox.information(self, "Export RetroArch playlists", report.summary())

    def _export_sunshine(self) -> None:
        found = streaming.find_apps_file()
        text = ("Distill adds your installed PC recomps and games to Sunshine's app list, with their posters, so Moonlight shows them as a grid. Each one "
                "starts through Distill, so it uses the emulator, core and options you set here and the play time is counted. Apps already in the file "
                "are left alone, nothing is removed, and the file is backed up before its first change.")
        buttons = [("Favourites and recomps", "accept"), ("Whole library and recomps", "action"), ("Cancel", "reject")]
        pick, _tick = msgbox.ask(self, "info", "Export to Sunshine", text, buttons, default=0, escape=2,
                                 informative=f"Sunshine's app list: {found}" if found is not None else
                                 "Distill couldn't find Sunshine's apps.json, so you'll be asked where it is.")
        if pick not in (0, 1):
            return
        path = found
        if path is None:
            chosen, _f = QFileDialog.getOpenFileName(self, "Choose Sunshine's apps.json", "", "JSON files (*.json);;All files (*)")
            if not chosen:
                return
            path = Path(chosen)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            report = streaming.export_sunshine(self.store, path, rc.Store(), favourites_only=(pick == 0), to_png=_save_png)
        except OSError as exc:
            QApplication.restoreOverrideCursor()
            msgbox.warning(self, "Export to Sunshine", f"Couldn't write {path}: {exc}\n\nSunshine's folder in Program Files usually needs an administrator: "
                           "run Distill as administrator for this, or ask Sunshine's own web page to add the apps instead.")
            return
        QApplication.restoreOverrideCursor()
        msgbox.information(self, "Export to Sunshine", report.summary())

    def _run_import(self, source: str, read: Callable[[], list]) -> None:
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            report = gameimport.apply(self.store, read(), source)
        except gameimport.ImportProblem as exc:
            QApplication.restoreOverrideCursor()
            msgbox.warning(self, f"Import from {source}", str(exc))
            return
        except Exception as exc:  # a file in an odd shape must end in a message, not a crash
            QApplication.restoreOverrideCursor()
            msgbox.warning(self, f"Import from {source}", f"The import stopped: {exc}")
            return
        QApplication.restoreOverrideCursor()
        self.changed = True  # the page reloads: new favourites, stars and collections
        msgbox.information(self, f"Import from {source}", report.summary())

    def _remove(self, root: str) -> None:
        n = sum(r[1] for r in self.store.root_breakdown().get(root, []))
        answer = msgbox.question(self, "Take folder off the list", f"Take {root} off the list?\n\n{n} game{'s' if n != 1 else ''} found in it will leave your "
                                 "library. The files stay where they are, and adding the folder again brings the games back.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.store.remove_library_root(root)
        self.changed = True
        self._fill()


class SourceDialog(FramelessDialog):
    """Add a source of games (web links / folder listings, or a RomM server), or change one that was added. Test tries it without saving; Save
    keeps it. `saved` holds the source once it is kept. (RomM is set up only here: Settings > API Keys no longer has it.)"""
    _tested = Signal(int, str, str)  # (test number, what is wrong or '', what was found), sent from the worker thread

    ABOUT = {
        "links": "Games you already serve over plain web links. Give a folder listing (every file in it and below it is read), the address of a text file of "
                 "links, or type the links here, one per line: a file, or folder https://... for a whole listing; [ps2] before the lines sets their platform. "
                 "A site that needs a login uses the one in Settings > API Keys > Downloads.",
        "torrent": "Games inside torrents. Give a .torrent file (its path or web address) or a magnet link, or several one per line; [ps2] before the lines sets "
                   "their platform. Installing a game fetches only its own files, every piece checked, and shares nothing back. Torrents run through the VPN "
                   "rules of Downloads > Torrent Privacy, and need the libtorrent package for magnet links and for the download itself.",
        "romm": "A RomM server on your network or the web. Its games are listed beside your own and installed with a click. Use the server's address and an "
                "API token from RomM (your profile > Client API tokens). A user:password pair or a session cookie (name=value) also work.",
    }

    def __init__(self, parent: QWidget, source: src.Source | None = None):
        super().__init__(parent, "Add a source" if source is None else f"Change {source.name}", "link", (600, 580), (500, 480))
        self.source = source
        self.saved: src.Source | None = None
        self._serial = 0
        self._alive = True
        self._tested.connect(self._on_tested)
        outer = self.content
        self.about = hint("")
        self.about.setContentsMargins(20, 14, 20, 0)
        outer.addWidget(self.about)
        form = QVBoxLayout()
        form.setContentsMargins(20, 12, 20, 6)
        form.setSpacing(12)
        self.kind = QComboBox()
        for kind in sorted(src.KINDS, key=lambda k: k != "links"):
            self.kind.addItem(src.KINDS[kind], kind)
        if source is not None:
            self.kind.setCurrentIndex(max(0, self.kind.findData(source.kind)))
            self.kind.setEnabled(False)  # what a source is does not change; make another
        self.name = QLineEdit(source.name if source else "")
        self.links = QPlainTextEdit(source.url if source and source.kind in ("links", "torrent") else "")
        self.links.setMinimumHeight(120)
        self.address = QLineEdit(source.url if source and source.kind == "romm" else "")
        self.token = QLineEdit()
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        self.token.setPlaceholderText("Leave empty to keep the one it has" if source else "API token")
        form.addLayout(_stack("Kind", self.kind))
        form.addLayout(_stack("Name", self.name))
        self.links_box, self.address_box, self.token_box = QWidget(), QWidget(), QWidget()
        for box, caption, widget in ((self.links_box, "Address or links", self.links), (self.address_box, "Server address", self.address),
                                     (self.token_box, "API token", self.token)):
            inner = _stack(caption, widget)
            box.setLayout(inner)
            form.addWidget(box)
        outer.addLayout(form)
        self.problem = QLabel()
        self.problem.setWordWrap(True)
        self.problem.setContentsMargins(20, 4, 20, 0)
        self.problem.setVisible(False)
        outer.addWidget(self.problem)
        outer.addStretch(1)
        outer.addWidget(hairline())
        foot = QHBoxLayout()
        foot.setContentsMargins(20, 12, 20, 14)
        foot.setSpacing(8)
        self.test_button = QPushButton("Test")
        self.test_button.setAutoDefault(False)
        self.test_button.clicked.connect(self._test)
        cancel = cancel_button(self)
        save = accent_button("Save")
        save.setAutoDefault(False)
        save.setMinimumWidth(100)
        save.clicked.connect(self._save)
        foot.addWidget(self.test_button)
        foot.addStretch(1)
        foot.addWidget(cancel)
        foot.addWidget(save)
        outer.addLayout(foot)
        self.kind.currentIndexChanged.connect(self._kind_changed)
        self._kind_changed()

    def _kind(self) -> str:
        return str(self.kind.currentData())

    def _kind_changed(self, _index: int = 0) -> None:
        kind = self._kind()
        self.about.setText(self.ABOUT[kind])
        self.name.setPlaceholderText(src.KINDS[kind])
        self.links_box.setVisible(kind in ("links", "torrent"))
        self.address_box.setVisible(kind == "romm")
        self.token_box.setVisible(kind == "romm")
        self.links.setPlaceholderText("magnet:?xt=urn:btih:...\n\nor the path of a .torrent file, or one per line." if kind == "torrent"
                                      else "https://example.com/games/PS1/\n\nor the address of a links.txt, or links one per line.")
        self.address.setPlaceholderText("RomM address, for example http://romm.local:8080")
        self.problem.setVisible(False)

    def _url(self) -> str:
        return self.links.toPlainText().strip() if self._kind() in ("links", "torrent") else romm.normalize_url(self.address.text())

    def _secret(self) -> str:
        """The token typed, else (changing a source) the one it already has."""
        return self.token.text().strip() or (src.credential(self.source) if self.source is not None else "")

    def _wrong(self) -> str:
        """What stops this from being saved or tested, in words; '' when nothing does."""
        if self._kind() == "links":
            return linksource.address_problem(self._url())
        if self._kind() == "torrent":
            return torrentsource.address_problem(self._url())
        if not self._url():
            return "That doesn't look like an address. For example http://romm.local:8080"
        return "" if self._secret() else "Enter the API token."

    def _say(self, text: str, good: bool = False) -> None:
        colour = (T.ok if good else T.bad).name()
        self.problem.setText(f'<span style="color:{colour}">{html_lib.escape(text)}</span>')
        self.problem.setVisible(True)

    def _test(self) -> None:
        if wrong := self._wrong():
            self._say(wrong)
            return
        self._serial += 1
        serial = self._serial
        probe = src.Source(self.source.id if self.source else "new", self._kind(), self.name.text().strip() or src.KINDS[self._kind()], self._url())
        secret = self._secret()
        self.test_button.setEnabled(False)
        self._say("Trying it...", good=True)

        def work() -> None:
            found = ""
            try:
                answer, found = src.probe(probe, secret)
            except src.SourceError as exc:
                answer = str(exc)
            except Exception as exc:  # noqa: BLE001 - a test must always say something
                answer = f"Couldn't try it: {exc}"
            if self._alive:
                try:
                    self._tested.emit(serial, answer, found)
                except RuntimeError:  # the window is gone
                    pass

        threading.Thread(target=work, daemon=True).start()

    def _on_tested(self, serial: int, answer: str, found: str = "") -> None:
        if serial != self._serial:
            return
        self.test_button.setEnabled(True)
        self._say(answer or f"That works. {found}".strip(), good=not answer)

    def _save(self) -> None:
        if wrong := self._wrong():
            self._say(wrong)
            return
        kind, name, url = self._kind(), self.name.text().strip(), self._url()
        try:
            if self.source is None:
                self.saved = src.add(kind, name, url, self._secret() if kind == "romm" else "")
            else:
                src.update(self.source.id, name=name, url=url, secret=self.token.text().strip() or None)
                self.saved = src.find(self.source.id)
        except src.SourceError as exc:
            self._say(str(exc))
            return
        self.accept()

    def done(self, result: int) -> None:
        self._alive = False
        super().done(result)


class RetroAchievementsDialog(FramelessDialog):
    """Asks for the RetroAchievements user name and Web API key (the same two boxes as Settings > API Keys > Games & artwork), tests them and saves them."""

    def __init__(self, parent: QWidget):
        super().__init__(parent, "RetroAchievements", "star", (520, 330), (460, 300))
        outer = self.content
        intro = hint("Shows a game's achievements, and the ones you have unlocked, on its page. Use your RetroAchievements user name and the Web API key "
                     "from your settings page on retroachievements.org. They stay on this computer.")
        intro.setContentsMargins(20, 14, 20, 0)
        outer.addWidget(intro)
        form = QVBoxLayout()
        form.setContentsMargins(20, 12, 20, 6)
        form.setSpacing(12)
        self.user = QLineEdit(apikeys.get("ra_user"))
        self.user.setPlaceholderText("Your user name")
        self.key = QLineEdit(apikeys.get("ra"))
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText("Web API key")
        form.addLayout(_stack("User name", self.user))
        form.addLayout(_stack("Web API key", self.key))
        outer.addLayout(form)
        self.problem = QLabel()
        self.problem.setWordWrap(True)
        self.problem.setContentsMargins(20, 4, 20, 0)
        self.problem.setVisible(False)
        outer.addWidget(self.problem)
        outer.addStretch(1)
        outer.addWidget(hairline())
        foot = QHBoxLayout()
        foot.setContentsMargins(20, 12, 20, 14)
        foot.setSpacing(8)
        get = symbolize(QPushButton("Get key..."), "external", "Get key...", width=44)
        get.setAutoDefault(False)
        get.clicked.connect(lambda: webbrowser.open("https://retroachievements.org/controlpanel.php"))
        test = QPushButton("Test")
        test.setAutoDefault(False)
        test.clicked.connect(self._test)
        cancel = cancel_button(self)
        save = accent_button("Save")
        save.setAutoDefault(False)
        save.setMinimumWidth(100)
        save.clicked.connect(self._save)
        foot.addWidget(get)
        foot.addWidget(test)
        foot.addStretch(1)
        foot.addWidget(cancel)
        foot.addWidget(save)
        outer.addLayout(foot)

    def _say(self, text: str, good: bool = False) -> None:
        colour = (T.ok if good else T.bad).name()
        self.problem.setText(f'<span style="color:{colour}">{text}</span>')
        self.problem.setVisible(True)

    def _test(self) -> None:
        user, key = self.user.text().strip(), self.key.text().strip()
        if not user or not key:
            self._say("Enter both the user name and the key.")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            problem = gamemedia.ra_test(user, key)
        finally:
            QApplication.restoreOverrideCursor()
        self._say(problem or "That works.", good=not problem)

    def _save(self) -> None:
        apikeys.set("ra_user", self.user.text())
        apikeys.set("ra", self.key.text())
        self.accept()


class ClickLabel(QLabel):
    """A label that can be clicked (a picture tile)."""
    clicked = Signal()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class ImagePreview(FramelessDialog):
    """A screenshot at a readable size. Click it, or use the arrows or the keyboard's left and right keys, to move through the game's screenshots."""

    def __init__(self, parent: QWidget, title: str, paths: list[Path], index: int = 0):
        super().__init__(parent, title, "image", (1000, 640), (520, 360))
        self.paths, self.index = paths, max(0, min(index, len(paths) - 1))
        self._pix = QPixmap()
        self._wait = QTimer(self)  # while only the small preview is here, look now and then for the big picture and swap it in
        self._wait.setInterval(400)
        self._wait.timeout.connect(self._swap_in)
        self.label = ClickLabel()
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.label.setMinimumSize(1, 1)
        self.label.setCursor(Qt.CursorShape.PointingHandCursor)
        self.label.clicked.connect(lambda: self._step(1))
        self.content.addWidget(self.label, 1)
        self.content.addWidget(hairline())
        foot = QHBoxLayout()
        foot.setContentsMargins(20, 10, 20, 12)
        foot.setSpacing(8)
        self.prev_btn, self.next_btn = QPushButton("Previous"), QPushButton("Next")
        for b, step, glyph in ((self.prev_btn, -1, "chevron-left"), (self.next_btn, 1, "chevron-right")):
            b.setAutoDefault(False)
            symbolize(b, glyph, b.text(), 44)
            b.clicked.connect(lambda _c=False, s=step: self._step(s))
        self.counter = QLabel()
        T.bind_css(self.counter, lambda: f"color: {T.fg3.name()}; background: transparent;")
        close = QPushButton("Close")
        close.setAutoDefault(False)
        close.clicked.connect(self.accept)
        foot.addWidget(self.prev_btn)
        foot.addWidget(self.next_btn)
        foot.addWidget(self.counter)
        foot.addStretch(1)
        foot.addWidget(close)
        self.content.addLayout(foot)
        self._load()

    def _load(self) -> None:
        self._wait.stop()
        self._pix = QPixmap()
        if self.paths:
            full = self.paths[self.index]
            shown = gamemedia.shot_image(full)  # the small preview straight away when the big picture is still coming
            self._pix = QPixmap(str(shown)) if shown else QPixmap()
            if shown != full:
                self._wait.start()
        self.counter.setText(f"{self.index + 1} of {len(self.paths)}")
        self.prev_btn.setEnabled(self.index > 0)
        self.next_btn.setEnabled(self.index < len(self.paths) - 1)
        self._fit()

    def _swap_in(self) -> None:
        if self.paths and self.paths[self.index].is_file():
            self._wait.stop()
            self._pix = QPixmap(str(self.paths[self.index]))
            self._fit()

    def _fit(self) -> None:
        if not self._pix.isNull():
            self.label.setPixmap(self._pix.scaled(self.label.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))

    def _step(self, by: int) -> None:
        self.index = (self.index + by) % len(self.paths) if self.paths else 0
        self._load()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Left:
            self._step(-1)
        elif event.key() == Qt.Key.Key_Right:
            self._step(1)
        else:
            super().keyPressEvent(event)


class LaunchBoxCoverDialog(FramelessDialog):
    """Pick a cover from the LaunchBox Games Database: the front covers of every entry the name could mean, which is a wider choice than a
    single poster. `chosen` holds the picture's bytes once one is picked."""
    _urls_in = Signal(int, object, str)  # (search number, [addresses] or None, what went wrong)
    _pic_in = Signal(int, int, object)  # (search number, row, picture bytes)

    def __init__(self, parent: QWidget, term: str, system: str = ""):
        super().__init__(parent, "Box art from LaunchBox", "search", (780, 660), (560, 480))
        self.chosen: bytes | None = None
        self.system = system
        self._serial = 0
        self._alive = True
        self._pics: dict[int, bytes] = {}
        outer = self.content
        row = QHBoxLayout()
        row.setContentsMargins(20, 14, 20, 0)
        row.setSpacing(8)
        self.term = QLineEdit(term)
        self.term.setClearButtonEnabled(True)
        self.term.setPlaceholderText("The game's name")
        self.term.returnPressed.connect(self._search)
        go = accent_button("Search")
        go.setAutoDefault(False)
        go.clicked.connect(self._search)
        symbolize(go, "search", width=48)
        row.addWidget(self.term, 1)
        row.addWidget(go)
        outer.addLayout(row)
        self.status = hint("", live=True)
        self.status.setContentsMargins(20, 8, 20, 0)
        outer.addWidget(self.status)
        self.grid = QListWidget()
        self.grid.setViewMode(QListView.ViewMode.IconMode)
        self.grid.setResizeMode(QListView.ResizeMode.Adjust)
        self.grid.setMovement(QListView.Movement.Static)
        self.grid.setIconSize(QSize(132, 176))
        self.grid.setGridSize(QSize(152, 196))
        self.grid.setFrameShape(QFrame.Shape.NoFrame)
        self.grid.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.grid.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        T.bind_css(self.grid, lambda: (f"QListWidget {{ background: transparent; border: none; outline: 0; padding: 6px 14px; }}"
                                       f"QListWidget::item {{ border-radius: 12px; }}"
                                       f"QListWidget::item:hover {{ background: {T.hover.name()}; }}"
                                       f"QListWidget::item:selected {{ background: {T.select.name()}; }}"))
        self.grid.itemClicked.connect(self._pick)
        outer.addWidget(self.grid, 1)
        outer.addWidget(hairline())
        foot = QHBoxLayout()
        foot.setContentsMargins(20, 12, 20, 14)
        foot.addWidget(hint("Click a cover to use it."))
        foot.addStretch(1)
        cancel = cancel_button(self)
        foot.addWidget(cancel)
        outer.addLayout(foot)
        self._urls_in.connect(self._on_urls)
        self._pic_in.connect(self._on_pic)
        self._search()

    def done(self, result: int) -> None:
        self._alive = False
        super().done(result)

    def _search(self) -> None:
        term = self.term.text().strip()
        if not term:
            return
        self._serial += 1
        serial, system = self._serial, self.system
        self.grid.clear()
        self._pics.clear()
        self.status.setText("Searching the LaunchBox Games Database...")

        def work() -> None:
            problem = ""
            try:
                urls = gm.launchbox_cover_urls(term, system)
            except gm.GameError as exc:
                urls, problem = [], str(exc)
            except Exception as exc:  # a page that can't be read must not take the window down
                urls, problem = [], f"The search failed: {exc}"
            try:  # the other sources the player has switched on (libretro, GameTDB, IGDB, Wikipedia), after LaunchBox's own
                urls += [u for u in gm.fallback_cover_urls(term, system) if u not in urls]
            except Exception:  # noqa: BLE001 - a source must never take the window down
                pass
            if problem and not urls:
                self._emit(self._urls_in, serial, None, problem)
                return
            self._emit(self._urls_in, serial, urls, "")
            from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415
            with ThreadPoolExecutor(max_workers=4) as pool:
                for row, data in enumerate(pool.map(rc._image, urls)):
                    if not self._alive or serial != self._serial:
                        return
                    self._emit(self._pic_in, serial, row, data)

        threading.Thread(target=work, daemon=True).start()

    def _emit(self, signal, *args) -> None:
        if self._alive:
            try:
                signal.emit(*args)
            except RuntimeError:  # the window is gone
                pass

    def _on_urls(self, serial: int, urls, error: str) -> None:
        if serial != self._serial:
            return
        if error:
            self.status.setText(error)
            return
        if not urls:
            self.status.setText("No box art found for that name. Try a shorter or different spelling.")
            return
        self.status.setText(f"{len(urls)} cover{'s' if len(urls) != 1 else ''} found.")
        for _ in urls:
            item = QListWidgetItem("...")
            item.setSizeHint(QSize(152, 196))
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.grid.addItem(item)

    def _on_pic(self, serial: int, row: int, data) -> None:
        item = self.grid.item(row) if serial == self._serial else None
        if item is None:
            return
        pix = QPixmap()
        if data and pix.loadFromData(data):
            self._pics[row] = data
            item.setText("")
            item.setIcon(QIcon(pix.scaled(264, 352, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)))
        else:
            item.setText("?")  # a picture that can't be read: it can't be picked

    def _pick(self, item: QListWidgetItem) -> None:
        data = self._pics.get(self.grid.row(item))
        if data:
            self.chosen = data
            self.accept()


class _Bar(QWidget):
    """One platform's share of the time played: a rounded bar, as long as its share of the platform that has the most."""

    def __init__(self, share: float):
        super().__init__()
        self.share = max(0.0, min(1.0, share))
        self.setFixedHeight(8)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        r = self.rect()
        p.setBrush(T.input)
        p.drawRoundedRect(r, 4, 4)
        if self.share > 0:
            r.setWidth(max(8, int(r.width() * self.share)))
            p.setBrush(T.accent)
            p.drawRoundedRect(r, 4, 4)


class StatsDialog(FramelessDialog):
    """Playtime by platform: how long the player has spent on each one, most first, with the whole as a total."""

    def __init__(self, parent: QWidget, rows: list[gm.PlatformTime]):
        super().__init__(parent, "Playtime by platform", "clock", (560, 520), (440, 360))
        whole = sum(r.seconds for r in rows)
        outer = self.content
        if not rows:
            note = hint("Nothing played yet. Time is added up from the games you start from Distill, once they have run for a little while.")
            note.setContentsMargins(20, 16, 20, 0)
            outer.addWidget(note)
            outer.addStretch(1)
        else:
            top = hint(f"{gm.fmt_playtime(whole)} in all, across {sum(r.games for r in rows)} game{'s' if sum(r.games for r in rows) != 1 else ''} on {len(rows)} platform{'s' if len(rows) != 1 else ''}.")
            top.setContentsMargins(20, 14, 20, 0)
            outer.addWidget(top)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
            scroll.viewport().setAutoFillBackground(False)
            host = QWidget()
            host.setObjectName("statHost")
            host.setStyleSheet("#statHost { background: transparent; }")
            col = QVBoxLayout(host)
            col.setContentsMargins(20, 12, 20, 12)
            col.setSpacing(12)
            biggest = rows[0].seconds
            for r in rows:
                line = QHBoxLayout()
                name = QLabel(r.system)
                name.setStyleSheet(f"color: {T.fg.name()}; font-weight: 600;")
                amount = QLabel(f"{gm.fmt_playtime(r.seconds)}  ·  {round(100 * r.share(whole))}%")
                amount.setStyleSheet(f"color: {T.fg3.name()};")
                line.addWidget(name, 1)
                line.addWidget(amount)
                box = QVBoxLayout()
                box.setSpacing(5)
                box.addLayout(line)
                box.addWidget(_Bar(r.seconds / biggest))
                more = hint(f"{r.games} of {r.total} game{'s' if r.total != 1 else ''} played")
                box.addWidget(more)
                col.addLayout(box)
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
