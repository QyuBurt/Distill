"""Settings window and tool paths."""
from __future__ import annotations

import shutil
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QComboBox, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QScrollArea, QSizePolicy, QSpinBox, QStackedWidget,
    QVBoxLayout, QWidget,
)

from .. import fetchprefs
from .. import knownmerges, magnet, recomps as rc, regionorder, serverorder, videofetch, ytdlp
from ..constants import (
    PKG_LAYOUTS, PKG_MISSING_HINT,
    PKG_TOOLS, PS3_OUTPUTS, RVZ_DEFAULT_LEVEL,
    RVZ_MAX_LEVEL, TOOL_MISSING_TEXT,
)
from ..downloads import DL_MAX_PARALLEL
from ..convertpages import DEFAULT_UNPINNED
from ..orgreview import ACCENT, BAD, OK, WARN
from ..pagesummary import perf_summary
from ..folderwatch import WATCH_FOLDER
from ..system import portable_path, resolve_dolphintool, resolve_tool_path
from ..toolinfo import ToolInfos, managers, version_text
from ..toolstate import describe, overview, tool_state
from . import motion
from .state import DOWNLOAD_TOOLS, LABEL_W, TOOL_GROUPS, TOOLS
from .apikeys_card import ApiKeysPanel, KeyFolder
from .dialogs import LoginsDialog, TorrentDialog
from .frameless import FramelessDialog
from .nav import NAV_GROUPS
from .motion import Motion
from .review_bar import ReviewBar
from .theme import T
from .rules_panel import RulesPanel
from .ytdlp_card import YtdlpCard
from .settings_rows import QuietStatus, SettingRow, SettingsSection, icon_button
from .widgets import (AnimRadio, Card, centered, Expander, hint, PathRow, StageSwitch, StepSwitch, SwitchToggle, ToggleCheckBox, ToolRow)


def _switch_row(title: str, text: str, switch, compact: bool = False) -> SettingRow:
    """A setting that is on or off: its words on the left, the switch on the right. The switch's tooltip serves the whole row."""
    row = SettingRow(title, text, controls=(switch,), compact=compact)
    if tip := switch.toolTip():
        row.setToolTip(tip)
    return row


TOOL_TONES = {OK: lambda: T.ok, WARN: lambda: T.warn, BAD: lambda: T.bad, ACCENT: lambda: T.accent}  # a tool tag's tone -> the theme colour it is drawn in


class SettingsMixin:
    """Settings window and tool paths: where each external tool lives and whether it can be run.

    Methods only; the state lives on DistillWindow, which mixes this in."""

    def _make_settings_widgets(self) -> None:
        def spin(lo: int, hi: int, value: int, suffix: str = "") -> QSpinBox:
            box = QSpinBox()
            box.setRange(lo, hi)
            box.setValue(value)
            box.setSuffix(suffix)
            box.setMinimumWidth(90)
            box.setKeyboardTracking(False)
            return box

        def combo(items, current: str | None = None) -> QComboBox:
            box = QComboBox()
            box.addItems(list(items))
            if current is not None:
                box.setCurrentText(current)
            box.setMinimumWidth(180)
            return box

        def stages(items: list[tuple[str, object, str]]) -> StageSwitch:
            switch = StageSwitch(describe="below")  # the description sits under the switch: the half-width columns have no room beside it
            for text, data, description in items:
                switch.addItem(text, data, description)
            return switch

        # choose among a few named levels: a sliding switch, with what each level means shown underneath
        self.chd_compression = stages([
            ("Default", "default", "Smallest files, slowest."),
            ("Fast", "fast", "Quicker, a little larger."),
            ("Fastest", "fastest", "Quickest, little saving."),
            ("None", "none", "No compression: the same size as the source."),
        ])
        self.video_quality = stages([  # which EmuMovies video snap is fetched by itself (Settings > Games > Videos)
            ("SQ", "SQ", "Small files, quick to fetch (a few MB each). The default."),
            ("HQ", "HQ", "Sharper, around 10 MB each."),
            ("HD", "HD", "Sharpest: 60 MB or more each."),
        ])
        self.video_quality.currentIndexChanged.connect(lambda _i: videofetch.set_quality(self.video_quality.currentData()))
        self.cso_speed = stages([
            ("Default", "default", "Smallest files, slowest."),
            ("Fast", "fast", "Much quicker, a little larger."),
        ])
        self.rvz_scrub = ToggleCheckBox("Scrub junk data (smaller files, but not bit-for-bit identical)",
                                        detail="With scrubbing on, verification only checks the RVZ reads back cleanly.")
        # zstd levels as one pill with a chevron at each end (like Settings > Downloads > Overall limit); what the level means sits underneath
        self.rvz_level = StepSwitch()
        for n in range(1, RVZ_MAX_LEVEL + 1):
            how = ("Fastest, largest files." if n <= 3 else "Balanced speed and size." if n <= 9
                   else "Smaller files, noticeably slower." if n <= 17 else "Smallest files, very slow and memory hungry.")
            self.rvz_level.addItem(str(n), n, f"Level {n} of {RVZ_MAX_LEVEL}: {how}" + (" (default)" if n == RVZ_DEFAULT_LEVEL else ""))
        self.rvz_level.setValue(RVZ_DEFAULT_LEVEL)
        # how much of the machine to use: four steps, each showing the thread count it means
        steps: dict[int, str] = {}
        for share, name in ((0.25, "Low"), (0.5, "Medium"), (0.75, "High"), (1.0, "All")):
            steps[max(1, round(self.sys_threads * share))] = name  # a later name wins when counts coincide
        self.cover_region_boxes = []  # the order of preference for box art regions (Settings > General > Cover art)
        for n in range(len(rc.COVER_REGIONS)):
            box = combo(rc.COVER_REGIONS, rc.cover_regions()[n])
            box.setToolTip("Choosing a region that is already used elsewhere swaps the two.")
            box.activated.connect(lambda _i, b=box: self._cover_region_picked(b))
            box.currentTextChanged.connect(lambda _t: self._cover_regions_apply())
            setattr(self, f"cover_region_{n + 1}", box)
            self.cover_region_boxes.append(box)
        self.language_order = QLineEdit()  # the languages a game's version is picked in (Settings > General > Cover art), e.g. "En, Fr, De"
        self.language_order.setPlaceholderText("En, Fr, De  (empty: no preference)")
        self.language_order.setToolTip("Language codes in order, as file names write them: " + ", ".join(regionorder.LANGUAGES)
                                       + ". A version in an earlier language is shown first; the region order above breaks ties.")
        self.language_order.textChanged.connect(lambda t: regionorder.set_languages(t.replace(";", ",").split(",")))
        self.known_merges_box = SwitchToggle()
        self.known_merges_box.setChecked(True)
        self.known_merges_box.setToolTip("Uses a list of games sold under different names (\"Another World\" / \"Out of This World\"). "
                                         "Games > Merged games... lists what it joined and lets you split one off.")
        self.known_merges_box.toggled.connect(lambda on: knownmerges.set_enabled(on))
        self.server_order = QLineEdit()  # Games > servers: which server of a game's several is asked first (Settings > Game servers)
        self.server_order.setPlaceholderText("fast.example, mirror.example:8080  (empty: as listed)")
        self.server_order.setToolTip("Servers a game is linked on, best first. A name without a port stands for any port.")
        self.server_order.textChanged.connect(lambda t: serverorder.configure(order=t))
        self.split_downloads = SwitchToggle()
        self.split_downloads.setToolTip("A file of 32 MB or more that two or more servers hold is fetched from all of them at once, in blocks, "
                                        "each block checked for length. Off: one server at a time, the next when one fails.")
        self.split_downloads.toggled.connect(lambda on: serverorder.configure(split=on))
        self.split_skip = QLineEdit()
        self.split_skip.setPlaceholderText("servers never to split with, separated by commas")
        self.split_skip.textChanged.connect(lambda t: serverorder.configure(skip=t))
        self.thread_budget = StageSwitch(describe="below")
        for count, name in sorted(steps.items()):
            self.thread_budget.addItem(name, count, f"{count} of {self.sys_threads} system threads - dynamically "
                                                    "split across tasks")
        self.thread_budget.setValue(self.sys_threads)  # low priority makes "all cores" safe
        self.io_mode = stages([("Auto", "auto", "Auto-detect: only spinning disks are serialized."),
                               ("HDD", "hdd", "Mechanical HDD: always one disk-heavy task at a time."),
                               ("SSD", "ssd", "SSD / NVMe: no limits.")])
        self.temp_dir = PathRow("Temp folder", label_width=LABEL_W)
        self.ps3_keys = PathRow("Keys folder", label_width=LABEL_W)
        self.ps3_output = combo(PS3_OUTPUTS)
        self.pkg_layout = combo(PKG_LAYOUTS)
        self.pkg_merge = ToggleCheckBox("Merge each game's updates into it",
                                        detail="A game and its updates (same title ID) become one patched game folder, updates applied in version order.")  # PS4 page: one patched folder per game
        self.pkg_zar = ToggleCheckBox("Convert to .zar after extraction",
                                      detail="Each extraction is checked and packed into one <name>.zar (shadPS4 0.17+), then the folder is removed.")  # PS4 page: pack each extraction into a .zar
        self.ps5_anyps5 = AnimRadio("AnyPS5  -  source/ + app0/, relinked into app.exe with libs/")
        self.ps5_kyty = AnimRadio("KytyPS5  -  the game files with eboot.bin at the root, packed into a .zar")
        self.ps5_anyps5.setChecked(True)

    def _build_perf_card(self) -> Expander:
        card = Expander("Performance & CPU budget")
        card.setProperty("settings_id", "Performance & CPU Budget")  # keeps the saved fold state from the old title
        lay = card.body_lay

        def row(label: str, widget: QWidget, note: str = "") -> None:
            v = QVBoxLayout()  # label over the control: the card is half a page wide, and a label beside it left no room
            v.setSpacing(6)
            lbl = QLabel(label)
            lbl.setObjectName("pathLabel")
            v.addWidget(lbl)
            v.addWidget(widget)
            if note:
                v.addWidget(hint(note))
            lay.addLayout(v)

        lay.setSpacing(14)
        row("Total thread budget", self.thread_budget)
        row("Disk I/O mode", self.io_mode)
        lay.addWidget(self.temp_dir)
        lay.addWidget(hint("Optional. Extract archives to a RAM disk or SSD instead of the system temp folder. "
                           "It needs room for about two unpacked archives."))
        card.set_summary(lambda: perf_summary(self.thread_budget.currentText(), self.thread_budget.currentData(), self.sys_threads,
                                              self.io_mode.currentText(), self.temp_dir.text()))  # folded: what it is set to
        return card

    def _tool_text(self, key: str) -> str:
        rows = self._tool_rows[key]
        return rows[0].path.text().strip() if rows else ""

    def _open_settings(self, page: int = 0) -> None:
        self.settings_list.setCurrentRow(page)
        self.settings_dlg.show()
        self._refresh_tool_info()
        self.settings_dlg.raise_()
        self.settings_dlg.activateWindow()

    def _api_key_changed(self, name: str) -> None:
        """A key was saved in Settings > API Keys: SteamGridDB posters that were looked for without it are looked for again."""
        if name == "sgdb" and hasattr(self, "_rc_art_tried"):
            self._rc_art_tried.clear()
            self._rc_fill()
        if name in ("igdb_id", "igdb_secret"):
            from .. import artsources  # noqa: PLC0415
            artsources.reset()  # (a token and 'no such game' answers kept for the old key)

    def _logins_saved(self) -> None:
        self.dl_remember = self.logins_panel.remember_value

    def _cover_region_picked(self, picked: QComboBox) -> None:
        """A region was chosen for one place in the order: the place that had it takes the one this place had, so each region stays once."""
        boxes = self.cover_region_boxes
        old = rc.cover_regions()
        new_text, i = picked.currentText(), boxes.index(picked)
        for other in boxes:
            if other is not picked and other.currentText() == new_text:
                other.blockSignals(True)
                other.setCurrentText(old[i])
                other.blockSignals(False)
        self._cover_regions_apply()

    def _cover_regions_apply(self) -> None:
        rc.set_cover_regions([b.currentText() for b in self.cover_region_boxes])

    def _set_reduce_motion(self, on: bool) -> None:
        Motion.reduce = on
        self._sync_dot_blink()
        self.start_btn.set_state(*self._aura_state())
        self.update()

    def _settings_filter(self, text: str) -> None:
        """Show only the settings whose words contain what was typed; jump to a page that has any."""
        terms = text.lower().split()

        def words(widget) -> str:
            parts = [widget.text() if isinstance(widget, (QLabel, QAbstractButton)) else ""]
            parts += [w.text() for w in widget.findChildren(QLabel)] + [w.text() for w in widget.findChildren(QAbstractButton)]
            return " ".join(parts).lower()

        def match(blob: str) -> bool:
            return all(t in blob for t in terms)

        first_with_hits = -1
        for index in range(self.settings_stack.count()):
            page = self.settings_stack.widget(index).widget()
            hits = 0
            for card in (*page.findChildren(Card), *page.findChildren(SettingsSection)):
                title = (t.text() if (t := card.findChild(QLabel, "cardTitle")) else "").lower()
                title_hit = bool(terms) and match(title)
                items = [card.lay.itemAt(i) for i in range(card.lay.count())]
                rows = [w for item in items if (w := item.widget()) is not None and w.objectName() != "cardTitle"]
                visible = 0
                shows = []
                for row in rows:
                    show = not terms or title_hit or match(words(row))
                    row.setVisible(show)  # at once: the card around it is what animates, and it clips them
                    shows.append(show)
                    visible += show
                if any(item.layout() is not None for item in items):  # rows held in a layout (not a widget): a switch row, say
                    # their words are the whole card's, read only when the title didn't already decide it
                    visible += bool(not terms or title_hit or match(" ".join(w.text() for w in card.findChildren(QLabel)).lower()))
                want = not terms or visible > 0 or title_hit
                state = (want, tuple(shows))
                if state != getattr(card, "_filter_state", (True, (True,) * len(shows))):  # only a real change moves
                    if page.isVisible() and (card.parentWidget() or page).isVisible():  # (not inside a folder that is folded)
                        motion.slide(card, want)  # opens, closes or resizes to fit the rows that are left
                    else:
                        card.setVisible(want)
                card._filter_state = state
                hits += want
            for folder in page.findChildren(KeyFolder):  # API keys: open the folders that have a match, hide the ones that don't
                inside = any(getattr(c, "_filter_state", (True,))[0] for c in (*folder.findChildren(Card), *folder.findChildren(SettingsSection)))
                folder.setVisible(not terms or inside)
                if terms and inside:
                    folder.header.setChecked(True)
            if hits and first_with_hits < 0:
                first_with_hits = index
        if terms and first_with_hits >= 0 and self.settings_stack.currentIndex() != first_with_hits:
            current = self.settings_stack.currentWidget().widget()
            if not any(getattr(c, "_filter_state", (True,))[0] for c in (*current.findChildren(Card), *current.findChildren(SettingsSection))):
                self.settings_list.setCurrentRow(first_with_hits)

    def _tool_missing(self, text: str) -> None:
        """A needed tool isn't set up: say so, then open Settings on the Tools page."""
        self._error("Executable not found", text + "\n\nTool paths are in Settings (the gear beside the sidebar search).")
        self._open_settings(0)

    def _build_settings_dialog(self) -> None:
        dlg = self.settings_dlg = FramelessDialog(self, "Settings", "settings", (940, 680), (760, 480))  # created once and kept, so its fields hold their values
        root = QHBoxLayout()
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        dlg.content.addLayout(root, 1)
        nav = self.settings_list = QListWidget()
        nav.setFrameShape(QFrame.Shape.NoFrame)
        nav.setSpacing(2)
        nav.addItems(["Tools", "Downloads", "API keys", "General", "Games", "Sidebar"])  # the order the pages are built in below
        stack = self.settings_stack = QStackedWidget()
        nav.currentRowChanged.connect(stack.setCurrentIndex)
        left = QWidget()
        left.setFixedWidth(190)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(8, 10, 8, 0)
        ll.setSpacing(6)
        self.settings_search = QLineEdit()
        self.settings_search.setPlaceholderText("Search settings")
        self.settings_search.setClearButtonEnabled(True)
        self.settings_search.textChanged.connect(self._settings_filter)
        ll.addWidget(self.settings_search)
        ll.addWidget(nav, 1)
        root.addWidget(left)
        root.addWidget(stack, 1)

        def page(title: str) -> tuple[QVBoxLayout, QWidget]:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)  # nothing runs off to the right
            inner = QWidget()
            # Ignored: the page is always exactly as wide as the window shows, never wider because of its widest
            # row, so every settings page has the same width and nothing runs off to the right.
            inner.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            lay = QVBoxLayout(inner)
            lay.setContentsMargins(24, 20, 24, 20)
            lay.setSpacing(18)
            head = QLabel(title)
            head.setObjectName("dialogHead")
            lay.addWidget(head)
            scroll.setWidget(centered(inner))  # (a column of a respectable width in the middle, not stretched across a full-screen window)
            stack.addWidget(scroll)
            return lay, inner

        # -- Tools: every conversion tool once; the app finds and updates its own copies in ./data/tools
        lay, _ = page("Tools")
        lay.addWidget(hint("Tools are found and updated automatically. Browse only to use a different copy.",
                           tip="Each tool is found and kept up to date automatically in the tools folder inside Distill's data folder. "
                               "Browse only if you want to use a different copy. The dots in the side panel show which "
                               "conversion tools are ready; the dots at the bottom right of Files & torrents show yt-dlp, "
                               "ffmpeg and your default downloader."))
        self.tools_review = ReviewBar()  # how many tools are ready, busy or missing, at a glance
        self._toolinfos, self._tool_info_cache, self._tool_info_at = ToolInfos(), {}, 0.0  # each tool's version, and Update now
        self._updating: set[str] = set()  # tools whose Update now is in progress
        lay.addWidget(self.tools_review)
        for group, tools in TOOL_GROUPS.items():
            card = SettingsSection(group)
            for key, label in tools.items():
                row = ToolRow(label, LABEL_W)
                self._register_tool_row(key, row)
                row.update_btn.clicked.connect(lambda _checked=False, k=key: self._tool_update(k))
                card.add(row)
            lay.addWidget(card)
        self._refresh_tool_chips()
        keys = SettingsSection("Switch keys")
        keys.add(SettingRow(text_label=hint("Needed to open Switch 1 files (nscb_rust) and to decrypt them for NUP (hactoolnet). Dump them from your own "
                      "console with Lockpick_RCM. Distill only remembers where the files are; it never copies or uploads them.",
                      tip="prod.keys: required for NSZ / XCZ / merge and for decrypting NSP / XCI. title.keys: optional, for games "
                          "whose files carry no ticket (the tickets inside a file are used automatically). Found automatically "
                          "in ~/.switch, the data/keys folder or beside the app. Packing an already-decrypted dump into NUP needs no keys.")))
        self.sw_prod_keys.label.setVisible(False)  # the rows name them
        self.sw_title_keys.label.setVisible(False)
        keys.add(SettingRow("prod.keys", text_label=self.sw_keys_status, below=self.sw_prod_keys))
        keys.add(SettingRow("title.keys", below=self.sw_title_keys))
        lay.addWidget(keys)
        lay.addStretch(1)

        # -- Downloads
        lay, _ = page("Downloads")
        lay.addWidget(hint("How files, torrents and video links are downloaded: speed, schedule, quality and magnet links."))
        card = SettingsSection("Downloading")
        # files at once: 1, 2, 4, 8 ... up to the limit. What the stop means is worded under the row's title, so the
        # switch needs only its own width
        self.dl_threads = StageSwitch()
        notes = {1: "One file at a time: gentlest on the server.", 2: "Two files at once.",
                 4: "Four files at once: a good balance.", 8: "Eight files at once: fast on a good connection."}
        threads_note = hint("")
        for n in sorted({n for n in (1, 2, 4, 8, DL_MAX_PARALLEL) if n <= DL_MAX_PARALLEL}):
            self.dl_threads.addItem(str(n), n)
        self.dl_threads.valueChanged.connect(self._dl_threads_changed)
        self.dl_threads.valueChanged.connect(
            lambda n: threads_note.setText(notes.get(n, f"{n} files at once: the most allowed; some sites limit this.")))
        self.dl_threads.setValue(4)
        threads_note.setText(notes[4])
        card.add(SettingRow("Parallel downloads", text_label=threads_note, controls=(self.dl_threads,)))
        self.dl_verify = SwitchToggle()
        self.dl_verify.setChecked(True)
        self.dl_folders = SwitchToggle()
        self.dl_clip = SwitchToggle()
        self.dl_clip.setToolTip("Copy a magnet, an archive.org / Mega / Drive / MediaFire link, a video link (YouTube, "
                                "Vimeo ...) or a link to a file and it lands in the link box on the Download page. "
                                "Ordinary web pages are ignored.")
        self._dl_clip_last = ""
        QApplication.clipboard().dataChanged.connect(self._dl_clipboard_changed)
        self.dl_watch = SwitchToggle()
        self.dl_watch.setToolTip(f"Files dropped into {WATCH_FOLDER} (.txt, .torrent, .magnet, .url) have their links listed on the Download page.\n"
                                 "Taken files move to a 'queued' folder. A .txt can hold many links, or scan:<page address>.")
        self._dl_watcher = None
        self._dl_watch_timer = QTimer(self)
        self._dl_watch_timer.setInterval(3000)
        self._dl_watch_timer.timeout.connect(self._dl_watch_tick)
        self.dl_watch.toggled.connect(self._dl_watch_toggled)
        for box, title, words in ((self.dl_verify, "Verify checksums", "Check each finished file against its published checksum."),
                                  (self.dl_folders, "Folder per item", "Put each item's files in a folder of its own."),
                                  (self.dl_clip, "Watch clipboard for links", "Copied magnets and download links land in the link box."),
                                  (self.dl_watch, "Watch folder for link files", "Link files dropped in the Watch folder are listed for you.")):
            box.toggled.connect(lambda *_: self._dl_save_soon())
            card.add(_switch_row(title, words, box))
        lay.addWidget(card)
        self.rules_panel = RulesPanel()
        lay.addWidget(self.rules_panel)
        lay.addWidget(YtdlpCard())

        if sys.platform == "win32":
            card = SettingsSection("Magnet links")
            self.magnet_box = SwitchToggle()
            self.magnet_box.setChecked(magnet.is_registered())
            self.magnet_box.toggled.connect(self._magnet_toggled)
            self.magnet_status = QuietStatus("")
            b = icon_button("external", "Open Windows default apps...", label="Open Windows default apps")
            b.clicked.connect(lambda _c=False: magnet.open_default_apps())
            card.add(SettingRow("Open magnet links with Distill",
                                "Magnet links from your browser and other programs open in Files & torrents. Per-user: no administrator rights.",
                                controls=(b, self.magnet_box), below=self.magnet_status))
            lay.addWidget(card)
            self._magnet_refresh()

        self.torrent_panel = TorrentDialog(self, embedded=True)  # was a popup: ties torrent traffic to your VPN adapter
        lay.addWidget(self.torrent_panel)
        lay.addStretch(1)

        # -- API keys: every key and login, in folders by what they are for (one encrypted file behind them: apikeys.py)
        lay, _ = page("API keys")
        lay.addWidget(hint("Optional. Every key and login is kept in one file on this computer. Open only the folders you use."))
        self.logins_panel = LoginsDialog(self, [], self.dl_remember, embedded=True)  # one card per site, drawn by the panel
        self.logins_panel.saved.connect(self._logins_saved)
        self.api_keys = ApiKeysPanel(self.logins_panel)  # the Downloads folder holds the sign-ins above
        self.api_keys.changed.connect(self._api_key_changed)
        lay.addWidget(self.api_keys)
        lay.addStretch(1)

        # -- General: app-wide behaviour
        lay, _ = page("General")
        lay.addWidget(hint("App-wide behaviour: appearance, animations and notifications."))
        card = SettingsSection("Appearance")
        self.theme_box = SwitchToggle()
        self.theme_box.setChecked(T.dark)
        self.theme_box.setToolTip("Switch between the dark and light look (also the sun / moon button at the top of the sidebar)")
        self.theme_box.toggled.connect(lambda on: self._toggle_theme() if on != T.dark else None)
        card.add(_switch_row("Dark theme", "The dark or the light look. The sun / moon button at the top of the sidebar does the same.", self.theme_box))
        lay.addWidget(card)
        card = SettingsSection("Attract mode", "sliders")
        self.attract_on = SwitchToggle()
        self.attract_on.setToolTip("When Distill has been left alone for a while, it shows your platforms and games full screen. Any key, click or pad button ends it; "
                                   "Enter opens the shown game's page and P plays it. Ctrl+Shift+A starts it at once. It never starts while a game, a conversion or a download is running.")
        card.add(_switch_row("Show library when idle", "A full-screen show of your platforms and games. Ctrl+Shift+A starts it now.", self.attract_on))
        self.attract_minutes = QSpinBox()
        self.attract_minutes.setRange(1, 60)
        self.attract_minutes.setValue(5)
        self.attract_minutes.setSuffix(" min")
        card.add(SettingRow("Start after", "How long Distill is left alone before the show starts.", controls=(self.attract_minutes,)))
        self.attract_edit = icon_button("layout", "Arrange what appears where")
        self.attract_edit.clicked.connect(lambda: self._attract_edit())
        self.attract_preview = icon_button("play", "Start show now")
        self.attract_preview.clicked.connect(lambda: self._attract_start(manual=True))
        card.add(SettingRow("Layout and preview", "Make the pages your own, or see the show now.", controls=(self.attract_edit, self.attract_preview)))
        lay.addWidget(card)
        card = SettingsSection("Attract mode: what it shows", "sliders")
        self.attract_scope = QComboBox()
        self.attract_scope.addItems(["Whole library", "Favourites only"])
        card.add(SettingRow("Include", "Which games the show picks from.", controls=(self.attract_scope,)))
        self.attract_hidden = QLineEdit()
        self.attract_hidden.setPlaceholderText("Platforms to exclude, separated by commas")
        self.attract_hidden.setMinimumWidth(260)
        card.add(SettingRow("Exclude", "Platforms the show never shows. To hide one game, give it the tag \"hide\".", controls=(self.attract_hidden,)))
        for name, title, text, default in (("attract_clock", "Show clock", "A small clock in the corner.", True),
                                           ("attract_today", "\"On this day\"", "A game that came out on today's date, when your library knows one.", True),
                                           ("attract_recent", "\"Recently added\"", "A game added in the last 30 days.", True),
                                           ("attract_video", "Play videos", "A game's video, when it has one and the computer is plugged in.", True),
                                           ("attract_resonance", "Start over Resonance", "Allow the show to start while Distill Resonance is playing music.", False),
                                           ("attract_awake", "Keep screen awake", "While the show runs, stop Windows turning the screen off.", False),
                                           ("attract_mouse", "Mouse movement ends show", "Turn off to use it as a screensaver: moving the mouse or working on another screen leaves it running. A key or a click on the show still ends it.", True)):
            box = SwitchToggle()
            box.setChecked(default)
            setattr(self, name, box)
            if name == "attract_resonance":  # the rest are about the show while it is on
                lay.addWidget(card)
                card = SettingsSection("Attract mode: while it runs", "sliders")
            card.add(_switch_row(title, text, box))
        lay.addWidget(card)
        card = SettingsSection("Motion & notifications", "sliders")
        self.reduce_motion = SwitchToggle()
        self.reduce_motion.setToolTip("Stops the Start button's drifting gradient, folding and sliding, checkbox bounces, "
                                      "blinking status dots and the seek bar's wave. The Start button still glows while "
                                      "a batch runs.")
        self.reduce_motion.toggled.connect(self._set_reduce_motion)
        card.add(_switch_row("Reduce motion", "Turns off all animations.", self.reduce_motion))
        self.discord_check = SwitchToggle()
        self.discord_check.setChecked(True)
        self.discord_check.setToolTip("While Discord is open, your profile reads \"Listening to Distill\" with the track, artist, album and time, "
                                      "and friends can press Join to listen along (YouTube Music and khinsider tracks). Turn it off to stop all of it.")
        self.discord_status = hint("")
        row = SettingRow("Discord Rich Presence", text_label=self.discord_status, controls=(self.discord_check,))
        row.setToolTip(self.discord_check.toolTip())
        card.add(row)
        self.notify_check = SwitchToggle()
        self.notify_check.setChecked(True)
        self.notify_check.setToolTip("Flashes the taskbar button and shows a Windows notification. Runs under "
                                     "20 seconds never notify.")
        card.add(_switch_row("Notify when long run ends", "Tells you when a run that took over 20 seconds finishes in the background.", self.notify_check))
        lay.addWidget(card)

        lay.addStretch(1)

        # -- Games: how the library looks and where its downloads come from
        lay, _ = page("Games")
        lay.addWidget(hint("How your game library looks and where its downloads come from: cover art, languages and servers."))
        card = SettingsSection("Cover art")  # which region's box art wins when a game has several (LaunchBox): keeps a library looking alike
        regions = QWidget()
        grid = QGridLayout(regions)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        for n, box in enumerate(self.cover_region_boxes):
            box.setMinimumWidth(0)
            grid.addWidget(hint(['1st', '2nd', '3rd', '4th'][n]), 0, n)
            grid.addWidget(box, 1, n)
            grid.setColumnStretch(n, 1)
        card.add(SettingRow("Region order",
                            "The front box is used first (whatever its shape), then a rebuilt front box scan, and a poster or flyer only if there is "
                            "neither. Within those, the region on the left wins. Covers already fetched are not changed.", below=regions))
        card.add(SettingRow("Languages", "The same order decides which version of a game a poster shows: languages first, then the regions above.",
                            below=self.language_order))
        card.add(_switch_row("Merge regional titles", "Treat regional and alternative titles of a game as one game.", self.known_merges_box))
        lay.addWidget(card)
        card = SettingsSection("Screenshots")
        self.shot_count = QSpinBox()
        self.shot_count.setRange(1, fetchprefs.MAX_SHOTS)
        self.shot_count.setValue(fetchprefs.shots())
        self.shot_count.valueChanged.connect(fetchprefs.set_shots)
        card.add(SettingRow("Screenshots per game", "How many are fetched. For games that already have some, use Replace in Fetch media.",
                            controls=(self.shot_count,)))
        lay.addWidget(card)
        card = SettingsSection("Videos")  # the video snap a game's page fetches by itself, like its disc and screenshots
        card.add(SettingRow("Video quality",
                            "Which EmuMovies video snap is fetched for a game that has none when you open it. It needs an EmuMovies login "
                            "(Settings > API keys). If a game has none in that quality, the closest one is used. Find in a game's Edit window "
                            "still lets you pick any quality.", below=self.video_quality))
        lay.addWidget(card)
        card = SettingsSection("Game servers", "gamepad")  # games linked on several servers (a web-links source lists every server a file is on)
        card.add(SettingRow("Server order", "Which server of a game's several is asked first. Right-click a game > Server picks one for that game.",
                            below=self.server_order))
        card.add(_switch_row("Split big files", "Fetch a file that several servers hold from all of them at once.", self.split_downloads))
        card.add(SettingRow("Never split with", below=self.split_skip))
        lay.addWidget(card)

        lay.addStretch(1)

        # -- Sidebar: compact mode, and which tools are pinned to it
        lay, _ = page("Sidebar")
        lay.addWidget(hint("How the sidebar behaves and which tools it lists. A tool you unpin is hidden from the sidebar but never "
                           "removed: Ctrl+K still opens it."))
        card = SettingsSection("Layout")
        self.compact_box = SwitchToggle()
        self.compact_box.setToolTip("The page uses the whole window. Move the mouse to the left edge and the sidebar eases out over it; "
                                    "move away and it eases back. Ctrl+B switches this on and off.")
        self.compact_box.toggled.connect(self._set_compact)
        card.add(_switch_row("Compact sidebar", "Tucks the sidebar away until the mouse touches the left edge of the window (Ctrl+B).", self.compact_box))
        lay.addWidget(card)
        self._pin_boxes: dict[str, SwitchToggle] = {}
        pin_all = icon_button("select-all", "Pin every tool", label="Pin all")
        unpin_all = icon_button("select-none", "Unpin every tool", label="Unpin all")
        for button, on in ((pin_all, True), (unpin_all, False)):
            button.clicked.connect(lambda _c=False, on=on: [box.setChecked(on) for box in self._pin_boxes.values()])
        lay.addWidget(SettingsSection("Pinned tools", "sidebar", "Switch on the tools you want listed in the sidebar.", tools=(pin_all, unpin_all)).hide_card())
        for group, items in NAV_GROUPS:
            card = SettingsSection(group.title())
            for key, text in items:
                if key.startswith("act_"):  # Logins / Torrent privacy live in Settings
                    continue
                box = SwitchToggle()
                box.setChecked(key not in DEFAULT_UNPINNED)  # a fresh install pins the hub; the person pins the tools they use
                box.toggled.connect(self._apply_pins)
                self._pin_boxes[key] = box
                card.add(_switch_row(text, "", box, compact=True))
            lay.addWidget(card)
        lay.addStretch(1)
        nav.setCurrentRow(0)

    def _magnet_refresh(self) -> None:
        if not magnet.is_registered():
            self.magnet_status.setText("")
        elif magnet.is_default():
            self.magnet_status.setText("Magnet links open in Distill.")
        else:
            self.magnet_status.setText("Registered, but Windows still uses another app for magnet links. Open Default "
                                       "apps below and choose Distill for MAGNET.")

    def _magnet_toggled(self, on: bool) -> None:
        try:
            (magnet.register if on else magnet.unregister)()
        except OSError as exc:
            self.magnet_box.blockSignals(True)
            self.magnet_box.setChecked(not on)
            self.magnet_box.blockSignals(False)
            self._error("Magnet links", f"Couldn't {'register' if on else 'remove'} the magnet handler: {exc}")
        self._magnet_refresh()

    def _register_tool_row(self, key: str, row: ToolRow) -> None:
        row.path.setText(self._auto[key])
        row.keysRequested.connect(lambda: self._open_settings(2))
        row.status.setText(f"Checking for {TOOLS[key][0]}...")
        if existing := self._tool_rows[key]:  # a second page showing the same tool starts in step with the first
            row.path.setText(existing[0].path.text())
            row.status.setText(existing[0].status.text())
        self._tool_rows[key].append(row)
        row.path.edit.textEdited.connect(lambda text, k=key: self._set_tool_text(k, text, user=True))
        row.path.edit.textChanged.connect(lambda *_: self._refresh_nav_dots_soon())
        row.path.edit.textChanged.connect(lambda *_: self._refresh_tool_chips())
        if key == "ytdlp":
            row.path.edit.textChanged.connect(self._ytdlp_path_changed)

    def _ytdlp_path_changed(self, text: str) -> None:
        """A yt-dlp the person picked (or typed) is the one downloads use; the app's own copy needs no setting."""
        text = text.strip()
        picked = "" if not text or text == self._auto["ytdlp"] else resolve_tool_path(text)
        if picked != ytdlp.SETTINGS.exe and (not picked or Path(picked).is_file()):
            ytdlp.SETTINGS.exe = picked
            ytdlp.save_settings()

    def _set_tool_text(self, key: str, text: str, user: bool = False) -> None:
        for row in self._tool_rows[key]:
            if row.path.edit.text() != text:
                row.path.setText(text)

    def _set_tool_status(self, key: str, text: str) -> None:
        for row in self._tool_rows[key]:
            row.status.setText(text)
            row.keys_btn.setVisible("rate-limiting" in text)  # a way out, not just a sentence about one
        self._refresh_tool_chips()

    def _tool_state(self, key: str) -> str:
        """Ready / checking / updating / missing, by the rule the sidebar dots and footer markers use."""
        path = self._tool_text(key)
        ready = bool(path) and (Path(resolve_tool_path(path)).is_file() or bool(shutil.which(path)))
        pending = key in (getattr(self, "_pending_tools", set()) | getattr(self, "_pending_dl", set()))
        return tool_state(ready, pending, key in getattr(self, "_installing", set()))

    def _refresh_tool_chips(self) -> None:
        """A tag on every tool row (Ready / Checking / Updating / Missing) and the overview above them, by the rule the sidebar
        dots and the footer markers use. Cheap enough to run on every status line."""
        if not hasattr(self, "tools_review"):
            return
        states = {}
        for key in (k for tools in TOOL_GROUPS.values() for k in tools):
            if not self._tool_rows[key]:
                continue  # its row is not built yet
            states[key] = self._tool_state(key)
            text, tone = describe(states[key])
            for row in self._tool_rows[key]:
                row.set_state(text, TOOL_TONES[tone])
        self.tools_review.set_chips(overview(states))
        self._refresh_tool_info()
        self._cv_refresh()  # the Convert hub's cards follow the same tools

    def _refresh_tool_info(self, force: bool = False) -> None:
        """The version line on every tool row, and whether its Update now can be pressed. The versions are re-read from the tools'
        folders at most every two seconds (or when asked); which buttons are live follows what is running, on every call."""
        if not hasattr(self, "_toolinfos"):
            return
        # A page switch only needs to update button states. Looking for missing
        # tools on PATH can take hundreds of milliseconds on a long Windows PATH.
        if force or (self.settings_dlg.isVisible() and time.monotonic() - self._tool_info_at > 2.0):
            self._tool_info_cache = {key: self._toolinfos.info(key) for tools in TOOL_GROUPS.values() for key in tools}
            self._tool_info_at = time.monotonic()
        busy_run = self.is_processing or self.org_busy or self.dl_runner is not None
        for key, info in self._tool_info_cache.items():
            if info is None or not self._tool_rows[key]:
                continue
            working = key in self._installing or key in self._updating
            tip = (info.reason or ("Wait for the running job to finish first: it may be using this tool." if busy_run
                                   else "A download is in progress." if working
                                   else "Look for a newer version now, and install it if there is one."))
            for row in self._tool_rows[key]:
                row.set_info(version_text(info), info.can_update and not busy_run and not working, tip)

    def _tool_update(self, key: str) -> None:
        """Update now: the check Distill makes when it starts, made again. A newer release is downloaded, tried, and kept only if it
        runs (the old copy is put back if not): that is the manager's own doing. Not while a job is running, which may be using the tool."""
        cls = managers().get(key)
        if cls is None or key in self._updating or key in self._installing:
            return
        if self.is_processing or self.org_busy or self.dl_runner is not None:
            return  # the button is disabled for this; belt and braces
        self._updating.add(key)
        self._set_tool_status(key, f"Checking for a newer {TOOLS[key][0]}...")
        self._refresh_tool_info()
        threading.Thread(target=cls(self.ui_q.put).run, daemon=True, name=f"update-{key}").start()

    def _tool_present(self, key: str) -> bool:
        """Is there a runnable copy of the tool on disk or on PATH now (the rule the sidebar dots and footer markers use)?"""
        path = self._tool_text(key)
        return bool(path) and (Path(resolve_tool_path(path)).is_file() or bool(shutil.which(path)))

    def _ensure_tools_online(self, *keys: str) -> list[str]:
        """The check for a newer release (and the download, if the tool is missing) that start-up leaves out, made now, once per tool
        per session. Returns the keys it started. A tool that is already on disk stays usable meanwhile; one that is missing is
        marked as being checked so its dot and chip say so."""
        done = self._tools_online
        started: list[str] = []
        for key in keys:
            cls = managers().get(key)
            if cls is None or key in done:
                continue
            done.add(key)
            started.append(key)
            self._ready_memo.pop(key, None)
            if not self._tool_present(key):
                (self._pending_dl if key in DOWNLOAD_TOOLS else self._pending_tools).add(key)
            threading.Thread(target=cls(self.ui_q.put).run, daemon=True, name=f"check-{key}").start()
        if started:
            self._refresh_tool_chips()
            self._refresh_nav_dots()
            self._refresh_markers()
        return started

    def _tools_wait(self, needed: tuple[str, ...], also: tuple[str, ...] = ()) -> bool:
        """Before a job: start the online check for the tools it uses (`needed` plus `also`). True, after telling the person, when one
        of `needed` is missing and is being downloaded right now, so the job should not start yet: they press Start again."""
        started = self._ensure_tools_online(*needed, *also)
        waiting = [k for k in needed if not self._tool_present(k) and (k in started or k in self._installing)]
        if not waiting:
            return False
        names = ", ".join(TOOLS[k][0] for k in waiting)
        self._toast(f"{names} {'is' if len(waiting) == 1 else 'are'} being downloaded. Press Start again when Settings > Tools "
                    "shows it as ready.", "warn", 8000)
        return True

    def _tool_path_found(self, key: str, path: str) -> None:
        if self._tool_text(key) in ("", self._auto[key]):  # never overwrite a manual choice
            self._set_tool_text(key, path)
        self._auto[key] = path
        if key == "ps3qdd":
            keys = Path(resolve_tool_path(path)).parent / "Keys"
            if keys.is_dir() and self.ps3_keys.text().strip() in ("", self._auto_ps3_keys):
                self._auto_ps3_keys = portable_path(keys)
                self.ps3_keys.setText(self._auto_ps3_keys)

    def _tool_ready(self, key: str) -> None:
        self._ready_memo.pop(key, None)  # (a new copy may just have landed)
        self._pending_tools.discard(key)
        self._pending_dl.discard(key)
        getattr(self, "_updating", set()).discard(key)
        self._refresh_tool_chips()
        self._refresh_tool_info(force=True)  # a new copy may just have landed: read its version
        self._refresh_nav_dots()
        self._refresh_markers()
        self._sync_run_controls()  # Start comes alive once every tool check is in (and nothing on this page's side is running)

    def _missing_tool(self, path: str, text: str) -> bool:
        """True (after telling the person) when `path` isn't a runnable tool."""
        if path and shutil.which(path):
            return False
        self._tool_missing(text)
        return True

    def _resolved_tools(self) -> dict[str, str]:
        """Every tool path as the engine should run it (./tools/... is anchored to the app folder)."""
        tools = {key: resolve_tool_path(self._clean(self._tool_text(key))) for key in TOOLS}
        tools["dolphin"] = resolve_dolphintool(self._clean(self._tool_text("dolphin")))  # also takes Dolphin.exe / its folder
        return tools

    def _tools_ok(self, mode: str, engine_mode: str, tools: dict[str, str], *, pkg_tool: str, relink: bool,
                  packs_zar: bool, ps3_keys: str) -> bool:
        """Check that the tools this page needs exist; on a miss, say so and open Settings."""
        needed = [{"chd": "chdman", "rvz": "dolphin", "cso": "maxcso", "xbox": "xdvdfs", "ps3": "ps3qdd"}.get(mode, "")]
        if engine_mode == "pkg":
            needed.append(pkg_tool)
        if relink:
            needed.append("relinker")
        if packs_zar:
            needed.append("zarchive")
        if self._tools_wait(tuple(k for k in needed if k)):  # (start-up does not go online: the first Start does, and fetches what is missing)
            return False
        if mode == "rvz":
            if not tools["dolphin"]:
                self._tool_missing(TOOL_MISSING_TEXT["rvz"])
                return False
        elif mode in ("chd", "cso", "xbox", "ps3"):
            key = {"chd": "chdman", "cso": "maxcso", "xbox": "xdvdfs", "ps3": "ps3qdd"}[mode]
            if self._missing_tool(tools[key], TOOL_MISSING_TEXT[mode]):
                return False
        if mode == "ps3" and ps3_keys and not Path(ps3_keys).is_dir():
            self._error("Error", f"The PS3 keys folder does not exist.\n\nPath checked: {ps3_keys}")
            return False
        if engine_mode == "pkg" and self._missing_tool(
                tools[pkg_tool], f"Could not locate the '{PKG_TOOLS[pkg_tool]}' executable.\n\n{PKG_MISSING_HINT[pkg_tool]}"):
            return False
        if relink and self._missing_tool(tools["relinker"], TOOL_MISSING_TEXT["relinker"]):
            return False
        return not (packs_zar and self._missing_tool(tools["zarchive"], TOOL_MISSING_TEXT["zar"]))
