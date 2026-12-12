"""Download page: link list, torrent/login dialogs, the download run and its saved session."""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QModelIndex, QStandardPaths, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QFileDialog,
    QHBoxLayout, QHeaderView, QLineEdit, QMenu, QMessageBox,
    QLabel, QPlainTextEdit, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from .. import afteractions, magnet
from ..clipwatch import links_in_text
from ..folderwatch import FolderWatcher, WATCH_FOLDER
from ..dltally import after_summary, list_chips
from ..linebox import box_height
from ..dlfiles import (
    compact_plan, delete_files, explorer_select_command, files_on_disk, magnet_for,
    nearest_folder, per_item_for, wait_until,
)
from ..downloads import DL_MAX_PARALLEL, DownloadRunner, DownloadSummary, logins_missing, RemoteFile, SESSION_FILE
from ..links import probe_sizes, resolve_links
from ..models import fmt_duration, fmt_size
from . import motion, msgbox
from .models import FINISHED
from .power_countdown import PowerCountdown
from .theme import T
from ..torbox import torbox_key
from .. import debrid
from ..downloads import LOGINS
from ..torrent_runners import DebridTorrentRunner, TorBoxRunner, TorrentRunner
from ..torrents import ENGINE, import_libtorrent, is_torrent_token, load_torrent_settings, NEEDS_LIBTORRENT
from .dialogs import LoginsDialog, TorrentDialog
from .state import LABEL_W
from .torrent_search import TorrentSearchDialog
from .after_fold import AfterFold
from .emu_cards import hairline, labelled, section_header, TwoColumn
from .review_bar import ReviewBar
from .widgets import (accent_button, Card, Expander, hint, link_expanders, PathRow, symbolize, ToggleCheckBox, ToggleTable)
from .dl_progress import ProgressDelegate
from .ytdlp_picker import FormatRows


class DownloadMixin:
    """Download page: link list, torrent/login dialogs, the download run and its saved session.

    Methods only; the state lives on DistillWindow, which mixes this in."""

    @property
    def dl_files(self) -> list[RemoteFile]:
        return self.dl_model.files

    @property
    def dl_checked(self) -> set[int]:
        return self.dl_model.checked

    @dl_checked.setter
    def dl_checked(self, value: set[int]) -> None:
        self.dl_model.checked = value

    def _build_dl_page(self) -> QWidget:
        """Three cards: where the files come from (left) and where they go and what happens after (right), then the list
        itself across the full width, which is the part of the page the eye should land on."""
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)

        # -- left: the links
        links = Expander("Links", expanded=True)
        links.add(hint('Paste archive.org items, file listings, magnets or .torrent files, one per line.', tip='Paste one or more archive.org item links (or a link to a plain file listing), one per line. Magnet links and .torrent files work too - drop them anywhere on this page.'))
        self.dl_url_text = QPlainTextEdit()  # one line to begin with, one more for each link pasted (see _dl_fit_url_box)
        self.dl_url_text.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)  # else its card hogs spare height
        self.dl_url_text.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)  # a long link scrolls with the cursor, with no bar to eat the line
        self.dl_url_text.textChanged.connect(self._dl_fit_url_box)
        self.dl_url_text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        mono = QFont(T.mono_font)  # links and magnets read best in a fixed-width face with a clear 0/O and 1/l
        mono.setPointSizeF(9)
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.dl_url_text.setFont(mono)
        self.dl_url_text.setPlaceholderText("https://archive.org/details/...")
        self.dl_url_text.setAcceptDrops(False)  # a drop falls through to the window, which understands torrents
        self.dl_fetch_btn = accent_button("Fetch file list")
        self.dl_fetch_btn.setMinimumWidth(140)
        self.dl_fetch_btn.clicked.connect(self._dl_fetch)
        self.dl_torrent_btn = symbolize(QPushButton("Open .torrent files"), "folder-open",
                                        "Open .torrent files... (or drop them on the window)", width=44)
        self.dl_torrent_btn.clicked.connect(self._dl_open_torrents)
        self.dl_search_btn = symbolize(QPushButton("Search torrents"), "search", "Search for a torrent by name and add it to the list", width=44)
        self.dl_search_btn.clicked.connect(self._dl_search_torrents)
        self.dl_clear_btn = symbolize(QPushButton("Clear the links"), "eraser", "Empty the Links box", width=44)
        self.dl_clear_btn.clicked.connect(self.dl_url_text.clear)
        self.dl_status = hint("", live=True)
        top = QHBoxLayout()  # one slim row: the box, and the one thing to press beside it
        top.setSpacing(8)
        top.addWidget(self.dl_url_text, 1, Qt.AlignmentFlag.AlignTop)
        top.addWidget(self.dl_fetch_btn, 0, Qt.AlignmentFlag.AlignTop)
        links.add(top)
        more = QHBoxLayout()  # the other ways in, small, with the quiet way to start over at the far end
        more.setSpacing(8)
        more.addWidget(self.dl_torrent_btn)
        more.addWidget(self.dl_search_btn)
        more.addStretch(1)
        more.addWidget(self.dl_clear_btn)
        links.add(more)
        links.add(self.dl_status)
        self._dl_fit_url_box()

        # -- right: where it goes, and what happens when it is done
        self.dl_dest = PathRow("Save to", label_width=LABEL_W)
        self.dl_dest.edit.setAcceptDrops(False)
        self.dl_dest.edit.setPlaceholderText(f"{self._dl_default_dir()}  (your Downloads folder)")  # what an empty box means
        self.dl_dest.edit.textChanged.connect(lambda *_: self._dl_save_soon())
        self.dl_post = QComboBox()
        self.dl_post.addItems(["Nothing more", "Unpack archives", "Unpack archives, then delete them"])
        self.dl_post.setToolTip("What to do with .zip, .7z and .rar files once every download has finished. "
                                "7z and rar need 7-Zip installed.")
        self.dl_post.currentIndexChanged.connect(lambda *_: self._dl_save_soon())
        self.dl_organize = ToggleCheckBox("Then open Sort by System")
        self.dl_organize.setToolTip("When everything finished without errors, open the Organise page on the "
                                    "download folder so you can scan and sort it.")
        self.dl_organize.toggled.connect(lambda *_: self._dl_save_soon())
        self.dl_command = QLineEdit()
        self.dl_command.setPlaceholderText('"C:\\Tools\\sync.bat" {folder}')
        self.dl_command.setToolTip(
            "A program to run when the downloads finish (not when you stop them). Quote paths with spaces.\n"
            "Placeholders: {folder}, {list} (a text file of the finished files), {count}, {failed}.")
        self.dl_power = QComboBox()
        self.dl_power.addItems(afteractions.POWER_LABELS)
        self.dl_power.setToolTip(
            "Sleep, hibernate or shut down when the downloads end. You get 60 seconds to cancel.\n"
            "Skipped if you stopped the downloads, and reset each time Distill starts.")
        self._dl_cmd_proc = None
        self._dl_cmd_power = ""
        self._dl_cmd_ticks = 0
        self._dl_cmd_timer = QTimer(self)
        self._dl_cmd_timer.setInterval(1000)
        self._dl_cmd_timer.timeout.connect(self._dl_cmd_poll)
        self.dl_autoresume = ToggleCheckBox("Resume on startup")
        self.dl_autoresume.setToolTip("If Distill is closed (or crashes) mid-download, carry on automatically next time it "
                                      "starts. Finished files are skipped and partial ones resume.")
        self.dl_autoresume.toggled.connect(lambda *_: self._dl_save_soon())
        # (the "Watch clipboard for links" option lives in Settings > Downloads, with the other download options)
        dest = Expander("Save & Finish", expanded=True)
        dest.setProperty("settings_id", "Save Location")  # the fold state saved under its old name carries over
        dest.add(self.dl_dest)
        dest.add(hairline())
        self.dl_after = AfterFold("After downloads")  # chosen once and left: folded to a line that says what it will do
        for item in (labelled("When finished", self.dl_post), self.dl_organize, labelled("Run a command when finished", self.dl_command),
                     labelled("Computer, when finished", self.dl_power), self.dl_autoresume):
            self.dl_after.body_lay.addWidget(item)
        dest.add(self.dl_after)
        for signal in (self.dl_post.currentIndexChanged, self.dl_organize.toggled, self.dl_command.textChanged,
                       self.dl_power.currentIndexChanged, self.dl_autoresume.toggled):
            signal.connect(lambda *_: self._dl_after_line())  # the line follows the boxes, whoever changes them (a restored session too)
        self._dl_after_line()

        main = QWidget()
        main_lay = QVBoxLayout(main)
        main_lay.setContentsMargins(0, 0, 0, 0)
        main_lay.setSpacing(14)
        links.body_lay.addStretch(1)  # a taller card keeps its content at the top
        main_lay.addWidget(links)
        side = QWidget()
        side_lay = QVBoxLayout(side)
        side_lay.setContentsMargins(0, 0, 0, 0)
        side_lay.setSpacing(14)
        dest.body_lay.addStretch(1)
        side_lay.addWidget(dest)
        link_expanders(links, dest)  # one height while open, so they fold down together
        lay.addWidget(TwoColumn(main, side, wide_at=760, equal=True, fill=True))  # the two cards are one height

        # -- the list, across the full width
        files = Card()
        head = section_header("Files", "file")
        tip = QLabel("Click a row to select or deselect it. Right-click for more.")
        tip.setObjectName("hint")
        head.addWidget(tip)
        files.add(head)
        self.dl_review = ReviewBar()  # what is ticked, and how the run is going: over the list, where you are deciding
        files.add(self.dl_review)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.dl_filter = QLineEdit()
        self.dl_filter.setPlaceholderText("Filter files")
        self.dl_filter.setClearButtonEnabled(True)
        self.dl_filter.setAcceptDrops(False)
        self.dl_filter.setMaximumWidth(260)
        self.dl_filter.textChanged.connect(lambda *_: self._dl_filter_timer.start())
        select = symbolize(QPushButton("Select all"), "select-all", "Select every file in the list", width=44)
        select.clicked.connect(lambda: self._dl_select(True))
        clear = symbolize(QPushButton("Select none"), "select-none", "Untick every file", width=44)
        clear.clicked.connect(lambda: self._dl_select(False))
        remove = symbolize(QPushButton("Remove selected"), "trash", "Remove the selected files from the list", width=44, danger=True)
        remove.clicked.connect(lambda: self._dl_delete(sorted(self.dl_checked)))
        # the toolbar acts on the list: find files, tick them, drop them (the one destructive button sits apart, at the end)
        bar.addWidget(self.dl_filter)
        bar.addSpacing(4)
        bar.addWidget(select)
        bar.addWidget(clear)
        bar.addStretch(1)
        bar.addWidget(remove)
        files.add(bar)

        table = self.dl_table = ToggleTable()
        table.placeholder = "Nothing to download yet.\nPaste links, magnets or an archive.org item and press Fetch file list, or drop a .torrent file here."
        table.placeholder_icon = "download"
        table.setModel(self.dl_proxy)
        # the same cascade as the other result lists, plus the chevron / chosen format of a video row
        self._dl_reveal = ProgressDelegate(table, lambda ix: self.dl_formats.info(ix) if hasattr(self, "dl_formats") else None)
        table.setItemDelegate(self._dl_reveal)
        table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setShowGrid(False)
        table.setWordWrap(False)
        table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        table.setMinimumHeight(260)  # the list is the point of the page: the setup above it is short enough to leave it room
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(32)
        table.setSortingEnabled(True)
        table.sortByColumn(-1, Qt.SortOrder.AscendingOrder)  # until a header is clicked the list keeps its own order
        hdr = table.horizontalHeader()
        hdr.setStretchLastSection(True)  # the last column soaks up slack, so dragging a border never moves the one before it
        hdr.setHighlightSections(False)
        hdr.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)  # a title sits over its own cells
        hdr.setMinimumSectionSize(40)
        for col in range(1, 6):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        for col, width in ((0, 40), (1, 360), (2, 92), (3, 80), (4, 230), (5, 96)):
            table.setColumnWidth(col, width)
        hdr.sectionResized.connect(lambda *_: self._dl_save_soon())
        table.clicked.connect(self._dl_clicked)
        table.rowsToggled.connect(self._dl_rows_toggled)
        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table.customContextMenuRequested.connect(self._dl_context_menu)
        table.deletePressed.connect(lambda: self._dl_delete())
        # a video or audio link opens to an MP4 / MP3 choice and a quality choice (yt-dlp)
        self.dl_formats = FormatRows(table, self.dl_proxy, self.dl_model,
                                     lambda row: self._dl_is_live(row) or self.dl_model.is_finished(row), self._dl_save_soon)
        files.add(table)
        self.dl_sel_label = hint("Paste a link above and press Fetch file list.")
        files.add(self.dl_sel_label)
        lay.addWidget(files, 1)  # spare height goes to the list

        return page

    def _logins_dialog(self, needed: list[str] | None = None) -> bool:
        """Modal sign-in window. Returns False only when the person cancels."""
        dlg = LoginsDialog(self, needed, self.dl_remember)
        dlg.exec()
        if dlg.ok:
            self.dl_remember = dlg.remember_value
        return dlg.ok

    def _torrent_dialog(self) -> bool:
        dlg = TorrentDialog(self)
        dlg.exec()
        return dlg.ok

    def _torrent_ready(self, network: bool) -> bool:
        """libtorrent installed and, for anything that touches the swarm, the privacy settings chosen."""
        if import_libtorrent() is None:
            self._info("Torrent Support", NEEDS_LIBTORRENT)
            return False
        cfg = load_torrent_settings()
        if network and cfg["require_vpn"] and not cfg["adapter"]:
            return self._torrent_dialog()
        return True

    def _dl_login_check(self, urls: list[str], required_only: bool = False) -> bool:
        """Ask for logins the job involves but doesn't have yet. False = the person cancelled."""
        if missing := logins_missing(urls, required_only):
            return self._logins_dialog(missing)
        return True

    def _dl_add_links(self, links: list[str]) -> None:
        have = set(self.dl_url_text.toPlainText().split())
        if fresh := [link for link in links if link not in have]:
            current = self.dl_url_text.toPlainText().strip()
            self.dl_url_text.setPlainText((current + "\n" if current else "") + "\n".join(fresh))
        if self.dl_runner is None:
            self._dl_fetch()

    def open_magnets(self, links: list[str]) -> None:
        """Magnet links handed over by Windows (or by a second launch): bring the window up and add them."""
        if not (self.is_processing or self.dl_runner is not None or self.org_busy):  # nothing going: bring the Download page up
            self._show_page("dl")
        magnet.bring_to_front(self)  # first: fetching can open a dialog that would otherwise sit behind other windows
        self._dl_add_links(links)

    def _dl_search_torrents(self) -> None:
        """The Search torrents pop-up (kept between uses, so the last results are still there when it comes back)."""
        dlg = self.__dict__.get("_torrent_search")
        if dlg is None:
            dlg = self.__dict__["_torrent_search"] = TorrentSearchDialog(self)
            dlg.addLinks.connect(self._dl_add_links)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _dl_open_torrents(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Open .torrent file(s)", "", "Torrent files (*.torrent)")
        if paths:
            self._dl_add_links([Path(p).resolve().as_uri() for p in paths])

    def dragEnterEvent(self, event) -> None:
        mime = event.mimeData()
        if (self.current_page == "dl" and (mime.hasUrls() or mime.hasText())) or self._drop_has_files(event):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event) -> None:
        mime, links = event.mimeData(), []
        for url in mime.urls():
            if url.isLocalFile():
                local = url.toLocalFile()
                if local.lower().endswith(".torrent") and Path(local).is_file():
                    links.append(Path(local).resolve().as_uri())
            elif url.scheme().lower() == "magnet" and url.toString() not in links:
                links.append(url.toString())
        if mime.hasText():
            links += [piece for piece in mime.text().split() if piece.lower().startswith("magnet:") and piece not in links]
        if links:  # magnet links (dragged from a browser) go to the download page from wherever they land
            if self.current_page != "dl":
                self._show_page("dl")
            self._dl_add_links(links)
        elif (paths := self._drop_paths(event)) and self._route_drop(paths):
            pass  # a page took it (see dropper.py)
        elif (paths := self._drop_paths(event)) and self._gm_drop_art(paths):
            pass  # pictures: box art for the games of a platform (see coverdrop.py)
        elif self.current_page == "dl":
            self.dl_status.setText("Drop .torrent files or magnet links here.")
        else:
            self._toast("Distill doesn't have a page for that. Drop a disc image, package, Switch file, game folder, patch, DAT or .torrent.", "warn", 5000)
        event.acceptProposedAction()

    def _dl_fetch(self) -> None:
        text = self.dl_url_text.toPlainText().strip()
        if not text:
            self.dl_status.setText("Paste a link first.")
            return
        tokens = text.split()
        if not self._dl_login_check([t for t in tokens if not is_torrent_token(t)], required_only=True):
            return
        # With a TorBox key a cached torrent is listed from TorBox, so the swarm (and the VPN it needs) is only
        # involved when it isn't cached; list_torrent reports a missing VPN / libtorrent itself in that case.
        if any(is_torrent_token(t) for t in tokens) and not torbox_key() and not debrid.torrent_service(LOGINS) and not self._torrent_ready(
                network=any(t.lower().strip("\"'").startswith("magnet:") for t in tokens)):
            return
        self._dl_token += 1
        self.dl_fetch_btn.setEnabled(False)
        self.dl_status.setText("Fetching file list...")
        threading.Thread(target=self._dl_resolve, args=(self._dl_token, text), daemon=True).start()

    def _dl_resolve(self, token: int, text: str) -> None:  # worker thread: no Qt in here
        ENGINE.note = lambda msg: self.ui_q.put(("dl_note", token, msg))
        try:
            files, errors = resolve_links(text)
        except Exception as exc:
            files, errors = [], [f"Unexpected error: {exc}"]
        self.ui_q.put(("dl_files", token, files, errors))
        if files:  # listings without sizes get them filled in as the answers arrive
            # the file itself, not its row number: rows can be removed from the list while sizes are still arriving
            probe_sizes(files, lambda i, n: self.ui_q.put(("dl_size", token, files[i], n)))

    def _dl_add_account_files(self, files: list[RemoteFile]) -> None:
        """Files picked from the TorBox account window: put them in the list, ticked, below whatever is there."""
        rows = self._dl_append(files, [], noun="TorBox file(s)")
        skipped = len(files) - len(rows)
        self.dl_status.setText(f"{len(rows)} TorBox file(s) added" + (f" ({skipped} already in the list)" if skipped else "")
                               + ". Choose a folder and press Start.")
        self._toast(f"{len(rows)} file(s) from your TorBox account added to the list." if rows
                    else "Those files are already in the list.", "ok" if rows else "info", 6000)

    def _dl_append(self, files: list[RemoteFile], notes: list[str], by_name: bool = False,
                   noun: str = "soundtrack file(s)") -> list[int]:
        """Add files below what the list already holds, ticked, without touching a run that is going. Returns the
        row numbers of the files that were new. A file counts as already there by its address, or (by_name) by its
        address and the name it is saved under, so the same track can be saved again in another layout."""
        def key(rf: RemoteFile):
            return (rf.url, rf.name) if by_name else rf.url

        have = {key(rf) for rf in self.dl_files}
        fresh = [rf for rf in files if key(rf) not in have]
        first = self.dl_model.add_files(fresh)
        self.dl_checked = self.dl_checked | set(range(first, first + len(fresh)))
        self._dl_cleared = False
        self.dl_status.setText(f"{len(fresh)} {noun} added" + (f" - {notes[0]}" if notes else ""))
        self.dl_status.setToolTip("\n".join(notes))
        before = self._dl_shown()
        self._dl_apply_filter()
        self._dl_ripple(before)  # the new files ripple in below the ones already there
        self._dl_save_soon()
        return list(range(first, first + len(fresh)))

    def _dl_clipboard_changed(self) -> None:
        """Take download-looking links from newly copied text into the link box (when watching is on)."""
        if not self.dl_clip.isChecked() or self.org_busy:
            return
        text = QApplication.clipboard().text()
        if not text or text == self._dl_clip_last:
            return
        self._dl_clip_last = text
        have = set(self.dl_url_text.toPlainText().split()) | {f.url for f in self.dl_files}
        fresh = [u for u in links_in_text(text) if u not in have]
        if not fresh:
            return
        existing = self.dl_url_text.toPlainText().rstrip()
        self.dl_url_text.setPlainText((existing + "\n" if existing else "") + "\n".join(fresh))
        self._toast(f"Captured {len(fresh)} link(s) from the clipboard. Press Fetch to list them.", "ok", 5000)
        self._dl_save_soon()

    def _dl_watch_toggled(self, on: bool) -> None:
        """Settings > Downloads > Watch a folder: look in the watch folder every few seconds while it is on."""
        if not on:
            self._dl_watch_timer.stop()
            self._dl_watcher = None
            return
        try:
            WATCH_FOLDER.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.dl_watch.setChecked(False)
            self._toast(f"Couldn't make the watch folder {WATCH_FOLDER}: {exc.strerror or exc}", "warn", 6000)
            return
        self._dl_watcher = FolderWatcher(WATCH_FOLDER)
        self._dl_watch_timer.start()
        if getattr(self, "_p_ready", False):  # a person switching it on (not the start-up restore) is told where it is
            self._toast(f"Watching {WATCH_FOLDER}. Drop a .txt, .torrent or .magnet file in it.", "ok", 6000)

    def _dl_watch_tick(self) -> None:
        if self._dl_watcher is None or self.org_busy:
            return
        drops = self._dl_watcher.poll()
        if links := [link for drop in drops for link in drop.links]:
            self._toast(f"Queued {len(links)} link(s) from {', '.join(d.name for d in drops[:3])}"
                        + (f" and {len(drops) - 3} more" if len(drops) > 3 else ""), "ok", 5000)
            self._dl_add_links(links)

    def _dl_hand_to_organize(self) -> None:
        folder = str(self._dl_dest_path())
        if self._org_sources and "bysystem" in self.pages:
            self._org_sources[0].setText(folder)
            self._show_page("bysystem")
            self._toast("The download folder is ready in Sort by System. Press Scan to see what's there.", "ok", 8000)

    def _dl_prio(self) -> set[int]:
        return self.__dict__.setdefault("dl_priority", set())

    def _dl_prioritize(self, rows: list[int]) -> None:
        first = self._dl_prio()
        first.update(rows)
        runner = self._dl_runner()
        moved = runner.prioritize(rows) if runner is not None else 0
        self._toast(f"{len(rows)} file(s) will download first" + (f" ({moved} moved up the running queue)" if moved else "") + ".",
                    "ok", 4000)
        self._dl_save_soon()

    def _dl_unprioritize(self, rows: list[int]) -> None:
        self._dl_prio().difference_update(rows)
        self._dl_save_soon()

    def _dl_populate(self, files: list[RemoteFile], errors: list[str]) -> None:
        self._dl_prio().clear()
        if self.dl_runner is None:
            self.dl_fetch_btn.setEnabled(True)
        self.dl_model.set_files(files)
        self._dl_cleared, self._dl_next = False, []
        pre = {i for i, rf in enumerate(files) if rf.preselect}
        self.dl_checked = pre or {i for i, rf in enumerate(files) if not rf.extra}
        note = f"{len(files)} file(s) found"
        if extras := sum(rf.extra for rf in files):
            note += f" ({extras} archive.org extras left out)"
        if errors:
            note = errors[0] if not files else note + f" - {len(errors)} link(s) had problems: {errors[0]}"
        self.dl_status.setText(note)
        self.dl_status.setToolTip("\n".join(errors))
        self._dl_apply_filter()
        self._dl_reveal.stagger(self.dl_proxy.rowCount())  # the fresh file list ripples in rather than appearing whole

    def _dl_shown(self) -> set[int]:
        """The rows of the file list (by their place in the model) that the table shows right now."""
        proxy = self.dl_proxy
        return {proxy.mapToSource(proxy.index(r, 0)).row() for r in range(proxy.rowCount())}

    def _dl_ripple(self, before: set[int]) -> None:
        """Fade in the rows that have joined the table since `before` was taken (the first screenful of them)."""
        proxy = self.dl_proxy
        fresh = [r for r in range(proxy.rowCount()) if proxy.mapToSource(proxy.index(r, 0)).row() not in before]
        if fresh and before:  # a first fill is the whole list's own cascade
            self._dl_reveal.ripple(fresh)

    def _dl_visible(self) -> list[int]:
        terms = self.dl_filter.text().lower().split()
        gone = self.dl_model.removed
        return [i for i, rf in enumerate(self.dl_files)  # archive.org extras (thumbnails, metadata) are never listed
                if i not in gone and not rf.extra and all(t in rf.name.lower() for t in terms)]

    def _dl_apply_filter(self) -> None:
        self._dl_filter_timer.stop()
        self.dl_checked = self.dl_checked - {i for i, rf in enumerate(self.dl_files) if rf.extra}  # left out: never ticked
        self.dl_proxy.set_visible(set(self._dl_visible()))
        self.dl_model.refresh_checks()
        self._dl_update_sel()

    def _dl_update_sel(self) -> None:
        shown = len(self.dl_files) - len(self.dl_model.removed)
        if shown <= 0:
            self.dl_review.set_chips([])
            if self._dl_cleared:  # the person emptied the list (at start-up an empty list just keeps its first hint)
                self.dl_sel_label.setText("The list is empty. Paste a link above and press Fetch file list.")
                self._dl_save_soon()
            return
        self._dl_save_soon()
        self._dl_chips()
        self.dl_sel_label.setText("")  # the counts are in the chips over the list; this line is for hints about an empty one

    def _dl_fit_url_box(self) -> None:
        """The Links box is one line tall for an empty box or a single link, and grows a line for each link pasted (to six, then it
        scrolls). The overhead is the shared text box style's: a 1 px border, 8 px padding and the document's own 4 px margin, either side."""
        box = self.dl_url_text
        overhead = 2 + 16 + round(2 * box.document().documentMargin())
        box.setFixedHeight(box_height(box.toPlainText(), box.fontMetrics().lineSpacing(), overhead))

    def _dl_chips(self) -> None:
        """The chips over the list: selected (with size), and while files are on the move, how many are going, done, failed."""
        model = self.dl_model
        self.dl_review.set_chips(list_chips([rf.size for rf in self.dl_files], self.dl_checked, model.removed, model.status,
                                            FINISHED))

    def _dl_after_line(self) -> None:
        """The one line shown while 'After downloads' is folded."""
        text, warn = after_summary(self.dl_post.currentText(), self.dl_organize.isChecked(), self.dl_command.text(),
                                   self.dl_power.currentText(), self.dl_autoresume.isChecked())
        self.dl_after.set_summary(text, warn)

    def _dl_toggle(self, indices: list[int]) -> None:
        self.dl_model.toggle(indices)
        self._dl_update_sel()

    def _dl_select(self, on: bool) -> None:
        if self.dl_runner is not None:
            return
        self._dl_toggle([i for i in self._dl_visible() if (i in self.dl_checked) != on])

    def _dl_clicked(self, index) -> None:
        part = self.dl_formats.click_part(index)
        if part == "chevron":  # the arrow opens or closes the format choice (also while a run is going)
            self.dl_formats.toggle([self.dl_proxy.mapToSource(index).row()])
            return
        if part == "panel" or self.dl_runner is not None or not index.isValid():
            return
        if QApplication.keyboardModifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            return  # extending the selection, not ticking
        self._dl_toggle([self.dl_proxy.mapToSource(index).row()])

    def _dl_rows_toggled(self, rows: list[int]) -> None:
        if self.dl_runner is not None:
            return
        self._dl_toggle([self.dl_proxy.mapToSource(self.dl_proxy.index(r, 0)).row() for r in rows])

    # ---- right-click menu: open, start, stop, delete -------------------------------------------------------
    def _dl_runner(self) -> DownloadRunner | None:
        return self.dl_runner

    def _dl_is_live(self, row: int) -> bool:
        """Waiting for, or taking part in, the current run (or lined up behind it)."""
        runner = self._dl_runner()
        return row in self._dl_next or (runner is not None and runner.is_live(row))

    def _dl_selected_rows(self) -> list[int]:
        """The highlighted rows as list positions, top to bottom as shown."""
        picked = sorted(self.dl_table.selectionModel().selectedRows(), key=lambda ix: ix.row())
        return [self.dl_proxy.mapToSource(ix).row() for ix in picked]

    @staticmethod
    def _dl_default_dir() -> Path:
        """Where downloads go when no Save to folder is set: the person's own Downloads folder (wherever the system keeps it)."""
        loc = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
        return Path(loc) if loc else Path.home() / "Downloads"

    def _dl_dest_path(self) -> Path:
        """The Save to folder, or the Downloads folder when it has been left empty (so there is never nothing to save to)."""
        raw = self._clean(self.dl_dest.text())
        return Path(raw) if raw else self._dl_default_dir()

    def _dl_per_item(self, rf: RemoteFile) -> bool:
        return per_item_for(rf, self.dl_folders.isChecked())

    @staticmethod
    def _dl_link(rf: RemoteFile) -> str | None:
        """What to copy for 'Copy link': the web address, or a magnet link for a file inside a torrent."""
        return magnet_for(rf) if rf.url.startswith("torrent:") else rf.url

    def _dl_context_menu(self, pos) -> None:
        table = self.dl_table
        ix = table.indexAt(pos)
        if ix.isValid() and not table.selectionModel().isRowSelected(ix.row(), QModelIndex()):
            table.selectRow(ix.row())  # right-clicking outside the selection acts on that row alone
        rows = self._dl_selected_rows()
        running = self._dl_runner() is not None
        finished = [i for i in self._dl_visible() if self.dl_model.is_finished(i)]
        menu = QMenu(table)

        def add(label: str, handler: Callable[[], None], enabled: bool = True) -> None:
            act = menu.addAction(label)
            act.setEnabled(enabled)
            act.triggered.connect(lambda _checked=False: handler())

        if rows:
            many = len(rows) > 1
            blocked = self.org_busy  # a conversion going does not get in the way: downloads have a run of their own
            ticked = [i for i in rows if i in self.dl_checked]
            has_links = any(self._dl_link(self.dl_files[i]) for i in rows)
            videos = [i for i in rows if self.dl_formats.expandable(self.dl_files[i])]
            if videos:
                add("Choose format and quality..." if not many else "Choose format and quality for these...",
                    lambda: self.dl_formats.toggle(videos))
                menu.addSeparator()
            add("Open folder", lambda: self._dl_open_folder(rows))
            menu.addSeparator()
            add("Start", lambda: self._dl_start_rows(rows), not blocked and any(not self._dl_is_live(i) for i in rows))
            add("Stop", lambda: self._dl_stop_rows(rows), any(self._dl_is_live(i) for i in rows))
            waiting = [i for i in rows if not self.dl_model.is_finished(i) and not self._dl_is_live(i)]
            add("Download these first", lambda: self._dl_prioritize(waiting), bool(waiting) and not blocked)
            add("Normal priority", lambda: self._dl_unprioritize(rows), any(i in self._dl_prio() for i in rows))
            menu.addSeparator()
            add("Select", lambda: self._dl_set_ticks(rows, True), not running and len(ticked) < len(rows))
            add("Deselect", lambda: self._dl_set_ticks(rows, False), not running and bool(ticked))
            menu.addSeparator()
            add("Copy names" if many else "Copy name", lambda: self._dl_copy(rows, False))
            add("Copy links" if many else "Copy link", lambda: self._dl_copy(rows, True), has_links)
            menu.addSeparator()
            add("Delete...\tDel", lambda: self._dl_delete(rows))
        if finished:
            if rows:
                menu.addSeparator()
            add(f"Remove {len(finished)} finished from the list", lambda: self._dl_remove_finished(finished))
        if menu.isEmpty():
            return
        menu.exec(table.viewport().mapToGlobal(pos))
        menu.deleteLater()

    def _dl_set_ticks(self, rows: list[int], on: bool) -> None:
        if self._dl_runner() is None:  # ticks are frozen while a run is going, as when clicking
            self._dl_toggle([i for i in rows if (i in self.dl_checked) != on])

    def _dl_copy(self, rows: list[int], links: bool) -> None:
        if links:
            found = [link for i in rows if (link := self._dl_link(self.dl_files[i]))]
            text = "\n".join(dict.fromkeys(found))  # many files of one torrent share a single magnet link
        else:
            text = "\n".join(self.dl_files[i].name for i in rows)
        self._dl_clip_last = text  # our own copy: not a link to capture
        QApplication.clipboard().setText(text)
        self.dl_status.setText(f"Copied {'link(s)' if links else 'name(s)'} to the clipboard.")

    def _dl_open_folder(self, rows: list[int]) -> None:
        dest = self._dl_dest_path()
        for i in rows:  # the first selected file that exists is shown in its folder, highlighted where Explorer allows
            rf = self.dl_files[i]
            if found := files_on_disk(rf, dest, self._dl_per_item(rf)):
                if cmd := explorer_select_command(found[0]):
                    with contextlib.suppress(OSError):
                        subprocess.Popen(cmd)
                        return
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(found[0].parent)))
                return
        rf = self.dl_files[rows[0]]  # nothing downloaded yet: the folder it will go to, or the nearest one that exists
        folder = nearest_folder(rf, dest, self._dl_per_item(rf))
        if folder is None:
            self.dl_status.setText(f"Nothing has been saved to {dest} yet.")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _dl_start_rows(self, rows: list[int]) -> None:
        """Start just these files: as a new run when idle, or added to the run that is going."""
        rows = [i for i in rows if i < len(self.dl_files) and i not in self.dl_model.removed]
        runner = self._dl_runner()
        if runner is None:
            if rows and not self.org_busy:
                for i in rows:
                    self.dl_model.set_checked(i, True)
                self._dl_update_sel()
                self._start_download(only=rows)
            return
        fresh = [i for i in rows if not self._dl_is_live(i)]
        if not fresh:
            return
        want_torrent = isinstance(runner, TorrentRunner)
        fits = [i for i in fresh if self.dl_files[i].url.startswith("torrent:") == want_torrent]
        later = [i for i in fresh if i not in fits]  # the other kind of download: can't share this run
        if fits and not want_torrent and not self._dl_login_check([self.dl_files[i].url for i in fits]):
            return
        for i in fresh:  # ticked, so the list shows what is in the batch
            self.dl_model.set_checked(i, True)
        self._dl_update_sel()
        taken = runner.add([(i, self.dl_files[i]) for i in fits]) if fits else []
        if taken is None:  # a torrent session can't take files mid-run, and a run that just ended can't either
            later, taken = later + fits, []
        for i in taken:
            self.dl_model.set_status(i, "Queued")
        self._dl_defer(later)
        if taken:
            self._refresh_dl(True)

    def _dl_defer(self, rows: list[int]) -> None:
        """Line files up to start as soon as the current run is over."""
        for i in rows:
            if i not in self._dl_next:
                self._dl_next.append(i)
                self.dl_model.set_status(i, "Queued - starts after this run")

    def _dl_clear_next(self) -> None:
        for i in self._dl_next:
            self.dl_model.set_status(i, "Stopped")
        self._dl_next = []

    def _dl_stop_rows(self, rows: list[int]) -> None:
        """Stop just these files. Whatever was downloaded of them is kept, so Start picks up where they stopped."""
        for i in [i for i in rows if i in self._dl_next]:
            self._dl_next.remove(i)
            self.dl_model.set_status(i, "Stopped")
        if (runner := self._dl_runner()) is not None:
            runner.cancel([i for i in rows if runner.is_live(i)])  # the runner reports each row as it lets go
        self._dl_refresh_live()

    def _dl_refresh_live(self) -> None:
        if self._dl_runner() is not None:
            self._refresh_dl(True)

    def _dl_run_next(self) -> None:
        """The run that was in the way is over: start what was lined up behind it."""
        rows = [i for i in self._dl_next if i < len(self.dl_files) and i not in self.dl_model.removed]
        self._dl_next = rows
        if not rows or self.dl_runner is not None:  # still busy: they stay lined up and are tried again when that run ends
            return
        torrent = self.dl_files[rows[0]].url.startswith("torrent:")
        now = [i for i in rows if self.dl_files[i].url.startswith("torrent:") == torrent]
        self._dl_next = [i for i in rows if i not in now]  # the other kind follows when this run is over
        self._start_download(only=now)
        if self.dl_runner is None:  # it didn't start (a message says why): don't leave anything waiting for nothing
            for i in rows:
                self.dl_model.set_status(i, "")
            self._dl_next = []

    def _dl_after_run(self) -> bool:
        """A download run just ended: now that no row number is in use, drop the rows removed during it, then start
        whatever was lined up. True if another run follows."""
        self._dl_compact()
        if not self._dl_next:
            return False
        QTimer.singleShot(0, self._dl_run_next)
        return True

    # ---- taking rows out of the list ---------------------------------------------------------------------
    def _dl_compact(self) -> None:
        """Really remove the rows that were only hidden. Only while no run is using row numbers."""
        gone = set(self.dl_model.removed)
        if not gone or self._dl_runner() is not None:
            return
        plan = self.dl_model.remove_rows(gone)
        self._dl_epoch += 1  # a start-up disk scan still running has stale row numbers
        self._dl_next = [plan[i] for i in self._dl_next if i < len(plan) and plan[i] is not None]
        self._dl_apply_filter()

    def _dl_remove_finished(self, rows: list[int]) -> None:
        self._dl_remove(rows, delete_from_disk=False)

    def _dl_delete(self, rows: list[int] | None = None) -> None:
        """Delete / right-click > Delete...: remove files from the list, and ask whether to delete them from disk too."""
        rows = [i for i in (self._dl_selected_rows() if rows is None else rows)
                if i < len(self.dl_files) and i not in self.dl_model.removed]
        if not rows:
            return
        dest = self._dl_dest_path()
        on_disk: list[Path] | None = None  # None = too many rows to look at, so assume there may be something
        if len(rows) <= 500:
            on_disk = [p for i in rows for p in files_on_disk(self.dl_files[i], dest, self._dl_per_item(self.dl_files[i]))]
        live = any(self._dl_is_live(i) for i in rows)

        name = self.dl_files[rows[0]].name.rsplit("/", 1)[-1]
        what = f'"{name}"' if len(rows) == 1 else f"{len(rows)} files"
        if on_disk is None:
            detail = "'Delete files too' also deletes anything already downloaded of them from disk."
        elif on_disk:
            size = 0
            for path in on_disk:
                with contextlib.suppress(OSError):
                    size += path.stat().st_size
            detail = (f"{len(on_disk)} file(s) on disk ({fmt_size(size)}), partial downloads included. "
                      "'Delete files too' removes them permanently (not to the Recycle Bin).")
        else:
            detail = "None of them have anything on disk yet."
        choices = [("Remove from list", "accept")]  # the safe choice is the one Enter picks
        can_delete = on_disk is None or bool(on_disk)
        if can_delete:
            choices.append(("Delete files too", "destructive"))
        choices.append(("Cancel", "reject"))
        if live:
            detail += "\n\nDownloads in progress are stopped first."
        picked, _tick = msgbox.ask(self, "question", "Delete Downloads", f"Remove {what} from the list?", choices, default=0,
                                   escape=len(choices) - 1, informative=detail)
        if picked < 0 or picked == len(choices) - 1:
            return
        self._dl_remove(rows, delete_from_disk=can_delete and picked == 1)

    def _dl_flash(self, idx: int, text: str) -> None:
        """A row that has just finished (green) or failed (red) washes in its colour and fades, so you can see which."""
        if text in FINISHED:
            color = T.ok
        elif text.startswith("Failed"):
            color = T.bad
        else:
            return
        shown = self.dl_proxy.mapFromSource(self.dl_model.index(idx, 0))
        if shown.isValid():
            self._dl_reveal.flash(shown.row(), color)

    def _dl_remove(self, rows: list[int], delete_from_disk: bool) -> None:
        """Take these rows out of the list. They fade away first; the removal itself follows. The files are noted
        now and their rows looked up again afterwards, because rows can renumber in between (a run ending compacts)."""
        files = [self.dl_files[i] for i in rows if 0 <= i < len(self.dl_files)]
        shown = [ix.row() for i in rows if i not in self.dl_model.removed
                 and (ix := self.dl_proxy.mapFromSource(self.dl_model.index(i, 0))).isValid()]

        def go() -> None:
            if now := [r for rf in files if (r := self.dl_model.row_of(rf)) is not None]:
                self._dl_remove_now(now, delete_from_disk)

        self._dl_reveal.fade_out(shown, go)

    def _dl_remove_now(self, rows: list[int], delete_from_disk: bool) -> None:
        dest = self._dl_dest_path()
        runner = self._dl_runner()
        live = [i for i in rows if self._dl_is_live(i)]
        doomed = [(self.dl_files[i], self._dl_per_item(self.dl_files[i])) for i in rows]  # by file: rows renumber below
        if live:
            self._dl_stop_rows(live)
        self.dl_model.removed |= set(rows)  # hidden at once; really removed as soon as no run is using row numbers
        self.dl_checked = self.dl_checked - set(rows)
        self._dl_next = [i for i in self._dl_next if i not in self.dl_model.removed]
        self._dl_cleared = len(self.dl_files) == len(self.dl_model.removed)
        if delete_from_disk:
            # A download that is only now letting go of its file can't be deleted until it has: the worker waits for that.
            busy = (lambda: any(runner.is_busy(i) for i in live)) if runner is not None and live else None
            threading.Thread(target=self._dl_delete_worker, args=(doomed, dest, busy), daemon=True).start()
        if runner is None:
            self._dl_compact()
        else:
            self._dl_apply_filter()
        self.dl_status.setText(f"Removed {len(rows)} file(s) from the list"
                               + (", deleting them from disk..." if delete_from_disk else ". Files on disk were kept."))
        self._dl_save_soon()

    def _dl_delete_worker(self, doomed: list[tuple[RemoteFile, bool]], dest: Path,
                          busy: Callable[[], bool] | None) -> None:  # worker thread: no Qt in here
        if busy is not None:
            wait_until(lambda: not busy(), 30)
        paths = [p for rf, per_item in doomed for p in files_on_disk(rf, dest, per_item)]  # looked up once nothing writes
        deleted, problems = delete_files(paths, dest, patience=30 if busy is not None else 3)
        self.ui_q.put(("dl_deleted", deleted, problems))

    def _dl_deleted(self, count: int, problems: list[str]) -> None:
        self.dl_status.setText(f"Deleted {count} file(s) from disk." + (f" {len(problems)} couldn't be deleted." if problems else ""))
        if problems:
            lines = [f"  - {p}" for p in problems[:12]] + ([f"  ...and {len(problems) - 12} more"] if len(problems) > 12 else [])
            self._warn("Some Files Couldn't Be Deleted", "They are no longer in the list, but are still on disk:\n\n"
                       + "\n".join(lines))

    def _start_download(self, only: list[int] | None = None) -> None:
        if self.dl_runner is not None or self.org_busy:  # one download run at a time (files are added to it as it goes); a conversion doesn't count
            return
        first = self._dl_prio()  # files sent to the front of the queue run before the rest
        picks = sorted((i for i in (self.dl_checked if only is None else only)
                        if i < len(self.dl_files) and i not in self.dl_model.removed), key=lambda i: (i not in first, i))
        if not picks:
            self._toast("Fetch a file list and select at least one file first.", "warn", 6000)
            return
        dest = self._dl_dest_path()  # an empty Save to box means the Downloads folder
        try:
            dest.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._error("Error", f"Can't use that folder:\n\n{exc}")
            return
        threads = min(DL_MAX_PARALLEL, max(1, self.dl_threads.value()))
        is_torrent = [self.dl_files[i].url.startswith("torrent:") for i in picks]
        if any(is_torrent) and not all(is_torrent):
            self._error("Mixed Selection", "Torrent files and web files can't be downloaded in the same run. "
                                           "Deselect one kind and start again.")
            return
        jobs = [(i, self.dl_files[i]) for i in picks]
        if any(job[1].url.startswith("ytdlp:") for job in jobs):  # a video: yt-dlp and ffmpeg get their release check (and download) now
            self._ensure_tools_online("ytdlp", "ffmpeg")
        if all(is_torrent):
            if torbox_key():  # TorBox's cache is tried first; the swarm only gets what isn't cached
                runner = TorBoxRunner(jobs, dest, threads, self._dl_emit, self.dl_pause_event, load_torrent_settings())
            elif service := debrid.torrent_service(LOGINS):  # Premiumize / Real-Debrid: cached files over HTTPS
                runner = DebridTorrentRunner(jobs, dest, threads, self._dl_emit, self.dl_pause_event, load_torrent_settings(), service)
            else:
                if not self._torrent_ready(network=True):
                    return
                runner = TorrentRunner(jobs, dest, self._dl_emit, self.dl_pause_event, load_torrent_settings())
        else:
            if not self._dl_login_check([self.dl_files[i].url for i in picks]):
                return
            runner = DownloadRunner(jobs, dest, threads, self.dl_verify.isChecked(),
                                    self.dl_folders.isChecked(), self._dl_emit, self.dl_pause_event)
            runner.post_action = ("", "extract", "extract_delete")[self.dl_post.currentIndex()]
        self._dl_t0, self._dl_paused_total, self._dl_pause_t, self._dl_eta_tick = time.monotonic(), 0.0, None, 0.0
        self._dl_samples.clear()
        self.dl_paused = self.dl_stopping = False
        self._dl_page = "sound" if self.current_page == "sound" else "dl"  # whichever Download page it is, even if a queued run starts from elsewhere
        self._dl_label = self._busy_label(self._dl_page)  # "Downloading..." (or "Saving..." on the soundtrack page)
        self.dl_pause_event.set()
        self.dl_runner = runner
        self._sync_run_controls()
        self.dl_fetch_btn.setEnabled(False)
        self.dl_eta.setText("")
        self._set_dl_bar(0, max(1, runner.bytes_total))
        self._dl_prog_text = f"Download Progress: 0 / {runner.files_total}"
        for i in picks:
            self.dl_model.set_status(i, "Queued")
        self._dl_save_soon()  # records that a run is in progress, so a restart can pick it up again
        threading.Thread(target=runner.run, daemon=True).start()

    def _dl_emit(self, ev: tuple) -> None:
        """How the download run reports in. Its log lines are marked, so they don't read as the conversion's in the shared log."""
        self.ui_q.put(("log", f"[download] {ev[1]}") if ev and ev[0] == "log" else ev)

    def _dl_active_secs(self) -> float:
        """Seconds the download run has actually been going (paused time doesn't count)."""
        if self._dl_t0 is None:
            return 0.0
        now = time.monotonic()
        return now - self._dl_t0 - self._dl_paused_total - (now - self._dl_pause_t if self._dl_pause_t else 0.0)

    def _set_dl_bar(self, done: float, total: float) -> None:
        """The download run's own bar. Like the conversion's it always runs 0..1000, since a big download's byte count won't fit."""
        value = int(1000 * min(1.0, max(0.0, done / total))) if total > 0 else 0
        motion.ease_value(self.dl_pb, value)
        if not (self.is_processing or self.org_busy):  # the title shows a conversion's progress in preference to a download's
            self._title_progress(value // 10, self.dl_paused)

    def _dl_toggle_pause(self) -> None:
        if self.dl_runner is None:
            return
        if self.dl_paused:
            self.dl_paused = False
            if self._dl_pause_t is not None:
                self._dl_paused_total += time.monotonic() - self._dl_pause_t
                self._dl_pause_t = None
            self.dl_pause_event.set()
            self._dl_emit(("log", "--- RESUMED ---"))
        else:
            self.dl_paused = True
            self._dl_pause_t = time.monotonic()
            self.dl_pause_event.clear()
            self._dl_emit(("log", "--- PAUSED ---"))
        self._sync_run_controls()  # the button says Resume while paused
        self._refresh_dl(True)

    def _dl_stop_run(self) -> None:
        runner = self.dl_runner
        if runner is None or self.dl_stopping:
            return
        if not self._ask("Stop", "Stop the download now?\n\nPartly downloaded files are kept and resume next time."):
            return
        self.dl_stopping = True
        self._dl_clear_next()  # stopping the run means files lined up behind it don't start either
        self._sync_run_controls()
        self._dl_emit(("log", "--- STOP requested ---"))
        threading.Thread(target=runner.shutdown, daemon=True).start()  # killing children can take a moment

    def _dl_cleanup_ui(self) -> None:
        """The download run is over. Nothing of a conversion going alongside it is touched."""
        secs, stopped = self._dl_active_secs(), self.dl_stopping
        prog = self._dl_prog_text
        self.dl_runner = None
        self.dl_stopping = self.dl_paused = False
        self._dl_t0 = None
        if not (self.is_processing or self.org_busy):
            self._title_progress(None)
        self.dl_eta.setText(f"{'Stopped after' if stopped else 'Finished in'} {fmt_duration(secs)}")
        if stopped:  # a stopped run didn't get anywhere: the bar starts over (partial files resume next time)
            motion.ease_value(self.dl_pb, 0)  # a reset jumps, and cancels a glide still in flight
        self.dl_fetch_btn.setEnabled(True)
        self._dl_chips()  # the final count of what finished and what failed
        self._sync_run_controls()  # back to "Start Download"
        self._runbar_sync()  # the bar along the bottom goes
        if not stopped:
            self._notify_run_done(secs, prog)

    def _dl_threads_changed(self, n: int) -> None:
        """The spinbox applies live: a running download picks up the new limit straight away."""
        self._dl_save_soon()
        if self.dl_runner is not None:
            self.dl_runner.set_threads(n)

    def _refresh_dl(self, force: bool = False) -> None:
        r = self.dl_runner
        if r is None or self._dl_t0 is None:
            return
        now = time.monotonic()
        if not force and now - self._dl_eta_tick < 0.5:
            return
        self._dl_eta_tick = now
        self._dl_chips()  # how many are going, done, failed (twice a second while a run is on)
        self._st_refresh_status()
        done, total = r.bytes_done, r.bytes_total
        self._set_dl_bar(min(done, total), max(1, total))
        self._dl_prog_text = f"Download Progress: {r.files_finished} / {r.files_total}"
        t, samples = self._dl_active_secs(), self._dl_samples
        if not samples or t - samples[-1][0] >= 1.0:
            samples.append((t, done))
        while len(samples) > 2 and t - samples[0][0] > 20:  # speed = the last ~20 seconds
            samples.popleft()
        head = f"Elapsed: {fmt_duration(t)}  |  {fmt_size(done)} of {fmt_size(total)}"
        if self.dl_stopping:
            self.dl_eta.setText(f"{head}  |  Stopping...")
            return
        if self.dl_paused:
            self.dl_eta.setText(f"{head}  |  Paused")
            return
        t0, b0 = samples[0]
        speed = (done - b0) / (t - t0) if t > t0 else 0.0
        if speed <= 0:
            self.dl_eta.setText(f"{head}  |  Starting...")
        else:
            left = f"  |  Est. remaining: ~{fmt_duration((total - done) / speed)}" if total > done else ""
            self.dl_eta.setText(f"{head}  |  {fmt_size(int(speed))}/s{left}")

    def _show_dl_summary(self, sm: DownloadSummary) -> None:
        self._st_on_run_done(sm)  # soundtracks saved in this run: summary, tags, covers
        if not (sm.done or sm.skipped or sm.failures):
            return  # every file was stopped one by one: the Status column already says so
        parts = [f"{sm.done} downloaded ({fmt_size(sm.bytes_received)})"]
        if sm.skipped:
            parts.append(f"{sm.skipped} already present")
        if sm.stopped:
            parts.append(f"{sm.stopped} stopped")
        took = fmt_duration(sm.seconds)
        if not sm.failures:
            self._toast(f"Downloads complete: {', '.join(parts)} in {took}.", "ok", 15000)
            if self.dl_organize.isChecked() and (sm.done or sm.skipped) and not sm.stopped:
                self._dl_hand_to_organize()
            self._dl_run_after_actions(sm)
            return
        lines = [f"  - {name}: {reason}" for _i, name, reason in sm.failures[:12]]
        if len(sm.failures) > 12:
            lines.append(f"  ...and {len(sm.failures) - 12} more (see the Status column)")
        if self.dl_power.currentIndex() > 0 and not sm.stopped:  # left to run on its own: no question to wait on
            self._toast(f"Downloads finished: {', '.join(parts)}, {len(sm.failures)} failed (see the Status column).", "warn", 15000)
            self._dl_run_after_actions(sm)
            return
        text = (f"{', '.join(parts)}, {len(sm.failures)} failed, in {took}.\n\nFailed:\n" + "\n".join(lines)
                + "\n\nPartial downloads are kept, so a retry resumes where each one stopped.\n\n"
                  "Retry the failed files now?")
        retry, cancel = QMessageBox.StandardButton.Retry, QMessageBox.StandardButton.Cancel
        if msgbox.warning(self, "Downloads Finished with Errors", text, retry | cancel, retry) == retry:
            self._start_download(only=[i for i, _name, _why in sm.failures])
        else:
            self._dl_run_after_actions(sm)

    def _dl_run_after_actions(self, sm: DownloadSummary) -> None:
        """The run is over: run the person's command (if any), then (if it worked) sleep / hibernate / shut down. Nothing
        happens after a stop by hand."""
        command, power = self.dl_command.text().strip(), afteractions.POWER[self.dl_power.currentIndex()]
        if sm.stopped or not (command or power):
            return
        if not command:
            self._dl_after_power(power)
            return
        proc, problem = afteractions.start_command(command, self._dl_dest_path(), list(sm.finished), len(sm.failures))
        if proc is None:
            self._toast(f"Couldn't run your command: {problem}." + (" The computer was left as it is." if power else ""), "warn", 10000)
            return
        self._dl_cmd_proc, self._dl_cmd_power, self._dl_cmd_ticks = proc, power, 0
        self._toast("Running your command...", "ok", 4000)
        self._dl_cmd_timer.start()

    def _dl_cmd_poll(self) -> None:
        proc = self._dl_cmd_proc
        if proc is None:
            self._dl_cmd_timer.stop()
            return
        code = proc.poll()
        if code is None:
            self._dl_cmd_ticks += 1
            if self._dl_cmd_ticks < afteractions.COMMAND_TIMEOUT:
                return
            with contextlib.suppress(OSError):
                proc.kill()
            code = -1
        self._dl_cmd_timer.stop()
        self._dl_cmd_proc = None
        power, self._dl_cmd_power = self._dl_cmd_power, ""
        if code != 0:
            self._toast(f"Your command ended with code {code}." + (" The computer was left as it is." if power else ""), "warn", 10000)
            return
        self._toast("Your command finished.", "ok", 4000)
        self._dl_after_power(power)

    def _dl_after_power(self, power: str) -> None:
        if not power:
            return
        dialog = PowerCountdown(self, afteractions.POWER_PHRASES[power])
        dialog.go.connect(lambda: self._dl_do_power(power))
        dialog.called_off.connect(lambda: self._toast("Cancelled: the computer was left as it is.", "ok", 5000))
        self._dl_power_dialog = dialog  # kept alive until it is closed
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _dl_do_power(self, power: str) -> None:
        if problem := afteractions.perform_power(power):
            self._toast(f"Couldn't {afteractions.POWER_PHRASES[power]}: {problem}", "warn", 10000)

    def _dl_save_soon(self) -> None:
        self._dl_save_timer.start()  # restarts the 1.5 s countdown

    def _dl_save_session(self) -> None:
        """Write the file list, ticks, filter and options to the data folder so a restart can pick up where this left off."""
        self._dl_save_timer.stop()
        gone, files = self.dl_model.removed, self.dl_files
        if len(files) == len(gone):  # nothing left to remember
            if self._dl_cleared:  # emptied on purpose: forget the old list too, or a restart would bring it back
                with contextlib.suppress(OSError):
                    SESSION_FILE.unlink(missing_ok=True)
            return  # otherwise never replace a saved list with an empty one
        plan = compact_plan(len(files), gone)
        try:
            data = {
                "version": 1,
                "urls": self.dl_url_text.toPlainText().strip(),
                "dest": self.dl_dest.text(),
                "threads": self.dl_threads.value(),
                "verify": self.dl_verify.isChecked(),
                "folders": self.dl_folders.isChecked(),
                "filter": self.dl_filter.text(),
                "was_running": self.dl_runner is not None,
                "interrupted": self.dl_runner is not None,
                "auto_resume": self.dl_autoresume.isChecked(),
                "post": self.dl_post.currentIndex(),
                "organize_after": self.dl_organize.isChecked(),
                "watch_clipboard": self.dl_clip.isChecked(),
                "priority": [files[i].url for i in sorted(self._dl_prio()) if i < len(files) and i not in gone],
                "checked": sorted(plan[i] for i in self.dl_checked if i < len(plan) and plan[i] is not None),
                "cols_user": True,
                "col_widths": {name: self.dl_table.columnWidth(col) for name, col in self.DL_COLS.items()},
                "files": [[f.name, f.url, f.size, f.group, f.md5, f.extra, f.preselect, f.source, f.fmt]
                          for i, f in enumerate(files) if i not in gone],
            }
            tmp = SESSION_FILE.with_name(SESSION_FILE.name + ".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, SESSION_FILE)
        except (OSError, ValueError, TypeError):
            pass  # remembering the session is a convenience; never let it interrupt a download

    def _dl_restore_session(self) -> None:
        try:
            data = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
            files = [RemoteFile(str(r[0]), str(r[1]), None if r[2] is None else int(r[2]), str(r[3] or ""), r[4],
                                bool(r[5]), bool(r[6]), str(r[7]) if len(r) > 7 else "",
                                str(r[8]) if len(r) > 8 else "")  # older sessions: 7 or 8 fields
                     for r in data["files"]]
        except (OSError, ValueError, KeyError, TypeError):
            return
        if not files:
            return
        self.dl_url_text.setPlainText(str(data.get("urls", "")))
        self.dl_dest.setText(str(data.get("dest", "")))
        with contextlib.suppress(ValueError, TypeError):
            self.dl_threads.setValue(min(DL_MAX_PARALLEL, max(1, int(data.get("threads", 4)))))
        self.dl_verify.setChecked(bool(data.get("verify", True)))
        self.dl_folders.setChecked(bool(data.get("folders", False)))
        self.dl_filter.setText(str(data.get("filter", "")))
        self.dl_autoresume.setChecked(bool(data.get("auto_resume", False)))
        with contextlib.suppress(ValueError, TypeError):
            self.dl_post.setCurrentIndex(min(2, max(0, int(data.get("post", 0)))))
        self.dl_organize.setChecked(bool(data.get("organize_after", False)))
        self.dl_clip.setChecked(bool(data.get("watch_clipboard", False)))
        if data.get("cols_user") and isinstance(data.get("col_widths"), dict):
            for name, width in data["col_widths"].items():
                if name in self.DL_COLS and isinstance(width, int):
                    self.dl_table.setColumnWidth(self.DL_COLS[name], max(50, min(2000, width)))
        self._dl_populate(files, [])
        self.dl_checked = {i for i in data.get("checked", []) if isinstance(i, int) and 0 <= i < len(files)}
        urls_first = set(data.get("priority", [])) if isinstance(data.get("priority"), list) else set()
        self._dl_prio().update(i for i, f in enumerate(files) if f.url in urls_first)
        self._dl_apply_filter()
        self.dl_status.setText(f"Restored your last list: {len(files)} file(s), {len(self.dl_checked)} selected. "
                               "Press Start to continue - finished files are skipped and partial ones resume.")
        if data.get("was_running"):
            self._show_page("dl")
        if data.get("interrupted") and self.dl_autoresume.isChecked() and self.dl_checked:
            self.dl_status.setText(self.dl_status.text() + "  Resuming the interrupted downloads...")
            QTimer.singleShot(2000, lambda: None if self.dl_runner is not None else self._start_download())
        dest, per_item = self._dl_dest_path(), self.dl_folders.isChecked()
        if picks := sorted(self.dl_checked):
            threading.Thread(target=self._dl_scan_disk, args=(files, picks, dest, per_item, self._dl_epoch),
                             daemon=True).start()

    def _dl_scan_disk(self, files: list[RemoteFile], picks: list[int], dest: Path, per_item: bool, epoch: int) -> None:
        """Worker thread: mark restored rows that are already finished or partly downloaded."""
        probe = DownloadRunner([], dest, 1, False, per_item, lambda _e: None, threading.Event())
        for i in picks:
            rf = files[i]
            if rf.url.startswith("torrent:"):
                continue  # libtorrent checks what is already on disk itself when the download starts
            try:
                path = probe._target(rf)
                if path.exists() and (rf.size is None or path.stat().st_size == rf.size):
                    self.ui_q.put(("dl_scan_row", epoch, i, "Already downloaded"))
                else:
                    part = path.with_name(path.name + ".part")
                    if part.exists():
                        self.ui_q.put(("dl_scan_row", epoch, i, f"Partial: {fmt_size(part.stat().st_size)} (will resume)"))
            except (OSError, ValueError):
                continue
