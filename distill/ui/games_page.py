"""The Games page: the player's own library as a front end. A thin sidebar of platforms (with how many games each has), posters for the games
in the one picked, and a page for each game with its cover, what is known about it and a Play button that starts it in RetroArch.

Methods only; the state lives on DistillWindow (set up by `_gm_init`). The widgets it uses are in games_widgets.py, the engine in
`distill/games.py`."""
from __future__ import annotations

import json
import math
import os
import threading
import time
from pathlib import Path

from PySide6.QtCore import QItemSelection, QItemSelectionModel, QModelIndex, QRect, QSignalBlocker, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QPixmap
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListView,
                               QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton, QSizePolicy, QSlider,
                               QTableView, QVBoxLayout, QWidget)

from .. import apikeys, artprogress
from .perf import LruDict, debounce_text
from .. import knownmerges as km
from ..linksource import servers_of as ls_servers
from .. import libraryhealth as lh
from .. import datlibrary, datname, dumpstatus, gamerename, savebackup
from .. import fetchjob
from .. import mediascrape as ms
from .. import videosnap as vs
from .. import gamemedia as mm
from .. import videofetch as vf
from .. import coverdrop as cdrop
from .. import games as gm
from .. import launcher
from .. import lbmatch as lbm
from .. import lbdump
from .. import sources as src
from .. import recomps as rc
from ..droproute import DropTarget, route_drop
from ..models import fmt_size
from ..organize import find_library
from . import flight, icons, loadmath as lmath, motion, msgbox, shimmermath
from .games_dialog import ClickLabel, EditGameDialog, ImagePreview, LibrariesDialog, PlatformSetupDialog, RetroAchievementsDialog, StatsDialog
from .emu_cards import LAUNCHBOX_COLOUR, FactList, SourceChip, break_path, chip_css, clear_layout, pill_css, section_header, TwoColumn
from .motion import smooth_scroll
from .nav import PAGE_INFO
from ..artqueue import ArtQueue
from .recomp_page import ART_CACHE_MAX, DETAIL_H, DETAIL_W, ID_ROLE, CoverFrame, CoverLoader, cover_pixmap, rounded_pixmap
from .theme import T
from . import games_widgets as gw
from .logo_editor import LogoEditorDialog
from .. import platformlogos as pl
from .. import logofetch
from .widgets import accent_button, Card, detail_shell, ModalStack, SegmentedStrip, hint, symbolize
from .games_health_dialog import LibraryHealthDialog
from .games_merge_dialog import MergedGamesDialog
from .games_rename_dialog import RenameFromDatDialog
from .games_manual_dialog import ManualPickerDialog
from .games_saves_dialog import BackupAllDialog, SavesDialog
from .games_fetch_wizard import FetchWizard
from .games_uninstall_dialog import InstalledRommDialog
from .shimmer import FetchStrip, Shimmer, fade_in
from .games_widgets import (BackdropView, BADGE, ButtonFill, CoverStage, FAV_COLOUR, ROMM_COLOUR, cell_metrics, COUNT_ROLE, EmptyLibrary, GameDelegate, GameGrid, GridPage,
                            HEALTH_ROLE, HStrip, LinkChip, NotesEdit, PAGE_MIN_H, Pill, PILL_COLOURS, PlatformLogo, poster_rect, RA_COLOUR,
                            LoadOverlay, RailDelegate, SelectionBar, SHOT_H, SHOT_W, StarRating, StatStrip, StatTile, ZOOM_STEPS, _tile_pixmap, _when)


GM_ART_WORKERS = 8  # covers fetched at once (was 6). LaunchBox itself is paced by lbthrottle, which adds requests while it answers and holds back when it says slow down
GM_ART_BACKLOG = 400  # covers asked for and not begun: past this the oldest asks go (scrolled well past), and are asked again if they come back on screen
DISK_RECHECK = 3.0  # seconds before a game with no cover in memory has the cover folder looked at again
COVER_FADE = 0.30  # seconds a cover that has just arrived takes to come in over its placeholder


class GamesMixin:
    """Methods only; the state lives on DistillWindow (initialised by `_gm_init`)."""

    def _gm_init(self) -> None:
        self._gm_store: gm.GameStore | None = None
        self._gm_procs: list = []  # the games Distill started that may still be running (attract mode keeps out of their way)
        self._gm_by_id: dict[str, gm.Game] = {}
        self._gm_art: LruDict = LruDict()
        self._gm_art_tried: set[str] = set()
        self._gm_cover_loader = CoverLoader(self, self._gm_cover_ready)
        self._gm_disk_checked: dict[str, float] = {}  # game -> when the cover folder was last looked at for it
        self._gm_art_pending: set[str] = set()  # covers asked for and not yet back: their cards shimmer
        self._gm_art_born: dict[str, float] = {}  # when a cover arrived (for the fade that brings it in)
        self._gm_shimmer = motion.frame_timer(self)  # repaints the grid while anything in it is shimmering or fading in
        self._gm_shimmer.timeout.connect(self._gm_shimmer_tick)
        self._gm_pending: set[str] = set()  # the open game's pictures still being fetched: 'back', 'shots', 'disc' or 'cart'
        self._gm_pending_total = 0
        self._gm_untimed = False  # the last game started could not be timed (started as administrator)
        self._gm_media_stop: dict[str, threading.Event] = {}  # a game's picture fetching that can be stopped from its page
        self._gm_shots_shown = 0  # screenshot tiles already on the page (only newer ones fade in)
        self._gm_snap = None  # the open game's video snap tile (first in the screenshots row), while it is playing
        self._gm_job: fetchjob.FetchJob | None = None  # the Fetch media wizard's run (it outlives the wizard; the bar along the bottom reads it)
        self._gm_job_found: list[str] = []  # games whose cover it has found, not yet shown by the grid
        self._gm_job_lock = threading.Lock()
        self._gm_progress = artprogress.ArtProgress()  # what the covers and details fetch is doing: the bar along the bottom reads it (run_panel._art_target)
        self._gm_art_q = ArtQueue(self._gm_art_work, self._gm_art_done, workers=GM_ART_WORKERS, busy=rc.SgdbBusy, on_busy=self._gm_art_busy_again,
                                  on_start=lambda g: self._gm_progress.begin(g.id, "info"), max_pending=GM_ART_BACKLOG, on_drop=self._gm_art_dropped)
        self._gm_match_q = ArtQueue(self._gm_match_work, lambda g, _done: self._gm_progress.finish(g.id), workers=2, pause=0.25,  # LaunchBox matches for games that have their cover
                                    on_start=lambda g: self._gm_progress.begin(g.id, "info"), max_pending=GM_ART_BACKLOG, on_drop=self._gm_match_dropped)
        self._gm_match_asked: set[str] = set()  # games asked about this session: an unreachable LaunchBox is not hammered
        self._gm_details: dict[str, gm.Details] = {}
        self._gm_refetch: set[str] = set()  # games whose LaunchBox details are to be looked up again (their name or platform was edited)
        self._gm_mode = "all"  # the pill showing: 'all', 'fav', 'recent' (played) or 'new' (added)
        self._gm_platform = ""  # the platform picked in the sidebar ('' = every platform)
        self._gm_collection = 0  # the collection picked in the sidebar (0 = none; a platform and a collection are never both picked)
        self._gm_filters: dict = {}  # the Filters menu: genre, decade, developer, publisher, region, rating, status, played, missing
        self._gm_health: dict[str, gm.PlatformHealth] = {}  # platform -> whether its games would start (worked out when the page is shown; see `_gm_refresh_health`)
        self._gm_notes_gid = ""  # the game the notes box is showing (a save that is still pending goes to this one even after the page has moved on)
        self._gm_mine_dirty = False  # a rating or status was changed on the page: the grid's order and filters may be out of date
        self._gm_logo_busy = False  # platform logos are being downloaded
        self._gm_logo_tried: set[str] = set()  # platforms looked up by themselves this session: not asked for again
        self._gm_group = True  # versions of one game share a poster (Library menu; remembered between runs)
        self._gm_groups: dict[str, list[gm.Game]] = {}  # shown game id -> all its versions (only where there is more than one)
        self._gm_group_of: dict[str, str] = {}  # any version's id -> the id shown for it
        self._gm_missing: set[str] = set()  # shown games whose file isn't there (checked in the background)
        self._gm_missing_token = 0
        self._gm_selected: set[str] = set()  # ids of the games whose dot is ticked
        self._gm_collection_names: dict[int, str] = {}
        self._gm_smart = 0  # the smart collection picked in the sidebar (0 = none; a platform, a collection and a smart collection are never picked together)
        self._gm_smart_names: dict[int, str] = {}
        self._gm_backdrop_on = False  # the detail page's background art is showing
        self._gm_ra: mm.RaGame | None = None
        self._gm_flight: flight.Flight | None = None  # the cover in the air between the grid and a page
        self._gm_hold_id = ""  # the game whose grid cell is left empty while its cover flies to it
        self._gm_media_key = ""  # the game whose background, screenshots and achievements the detail page is showing
        self._gm_media_busy: set[str] = set()  # games whose pictures are being looked for right now
        self._gm_video_busy: set[str] = set()  # games whose EmuMovies video is being fetched right now
        self._gm_art_busy: set[tuple[str, str]] = set()  # (game, 'disc' | 'cart') being looked for right now
        self._gm_ra_mode = ""  # what the achievements card shows: '', 'connect', 'loading', 'error', 'game'
        self._gm_zoom = 1.0  # poster size, 1.0 = normal (the slider; remembered between runs)
        self._gm_sort = "name"  # a key of gm.SORTS (the sort box; remembered between runs)
        self._gm_matching = False  # a LaunchBox lookup of the selected games is running
        self._gm_rail_was = False
        self._gm_rail_moved = False  # the current item changed during this press (it was a new choice)
        self._gm_current = ""
        self._gm_scanning = False
        self._gm_stop = threading.Event()
        self._gm_loaded = False
        self._gm_is_empty = False  # the library has no games (the page's scrollbar goes while that is so)
        self._gm_list_scroll = 0
        self._gm_rev_at_open = -1  # the store's revision when a card was opened: if it is the same on the way back, the grid is still right
        self._gm_view = "grid"  # 'grid' (posters) or 'list' (a table with sortable columns; Library menu, remembered between runs)
        self._gm_col: tuple[str, bool] = ("name", False)  # the list's sort: a key of gm.LIST_COLUMNS and whether it runs high to low
        self._gm_random_last = ""  # the game Random game picked last, so it isn't picked twice running
        self._gm_verifying = False  # a DAT check of the selected games is running
        self._gm_dumps: dict[str, tuple] = {}  # game id -> its dump status row (GameStore.dump_statuses): the badge on a poster, the DUMP line on its page
        self._gm_dump_stop: threading.Event | None = None  # set while a dump check is running (setting it stops the check)
        self._gm_renaming = False  # a rename from the DATs (or its undo) is running
        self._gm_no_launch: set[str] = set()  # installs the PC Recomps page asked for: the game is downloaded and not started
        self._gm_installs: dict[str, float] = {}  # games being installed from a source (RomM, ...) right now -> how much of the file is in (0..1)
        self._gm_install_stop: dict[str, threading.Event] = {}
        self._gm_sync_busy: set[str] = set()  # the ids of the sources whose listing is being read right now
        self._gm_source_listener = None  # the Libraries window, while it is open: told how each read of a source went

    @property
    def gm_store(self) -> gm.GameStore:
        if self._gm_store is None:
            self._gm_store = gm.GameStore()
        return self._gm_store

    # ---- building -------------------------------------------------------------------------------------------
    def _build_games_page(self) -> QWidget:
        self._gm_init()
        page = QWidget()
        self._gm_page = page
        row = QHBoxLayout(page)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(16)
        self.gm_rail_frame = self._gm_build_rail()
        row.addWidget(self.gm_rail_frame)
        self.gm_views = ModalStack()
        self.gm_views.dismissed.connect(self._gm_back)
        self.gm_views.stepped.connect(self._gm_step)  # the card's chevrons and the Left / Right keys
        self.gm_views.addWidget(self._gm_build_grid())
        self.gm_views.addWidget(self._gm_build_detail())
        row.addWidget(self.gm_views, 1)
        page.setMinimumSize(1, PAGE_MIN_H)
        return page

    def _gm_build_rail(self) -> QWidget:
        """The platforms in the library, with how many games each has. Choosing one narrows the grid to it; choosing it again lets go."""
        rail = QFrame()
        rail.setObjectName("gmRail")
        rail.setFixedWidth(232)
        T.bind_css(rail, lambda: f"QFrame#gmRail {{ background: {T.card.name()}; border: 1px solid {T.card_border.name()}; border-radius: 14px; }}")
        lay = QVBoxLayout(rail)
        lay.setContentsMargins(8, 10, 8, 10)
        lay.setSpacing(4)
        self.gm_rail = QListWidget()
        self.gm_rail.setFrameShape(QFrame.Shape.NoFrame)
        self.gm_rail.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.gm_rail.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.gm_rail.setSpacing(1)
        self.gm_rail.setMouseTracking(True)
        self.gm_rail.setItemDelegate(RailDelegate(self.gm_rail))
        T.bind_css(self.gm_rail, lambda: "QListWidget { background: transparent; border: none; outline: 0; }")
        smooth_scroll(self.gm_rail)
        self.gm_rail.itemPressed.connect(self._gm_rail_pressed)
        self.gm_rail.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.gm_rail.customContextMenuRequested.connect(self._gm_rail_menu)
        self.gm_rail.currentItemChanged.connect(self._gm_rail_changed)
        self.gm_rail.itemClicked.connect(self._gm_rail_clicked)
        lay.addWidget(self.gm_rail, 1)
        return rail

    def _gm_build_grid(self) -> QWidget:
        view = GridPage()
        lay = QVBoxLayout(view)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.gm_tools = QWidget()  # two rows like Recomps: search, sort and size on top, the filter pills and the actions below
        tools = QVBoxLayout(self.gm_tools)
        tools.setContentsMargins(0, 0, 0, 0)
        tools.setSpacing(10)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.gm_search = QLineEdit()
        self.gm_search.setPlaceholderText("Search your games, developers and publishers...")
        self.gm_search.setClearButtonEnabled(True)
        debounce_text(self.gm_search, self._gm_fill, 200)
        self.gm_sort_box = QComboBox()
        self.gm_sort_box.setToolTip("How the games are ordered. Recently played lists the latest first unless you pick another order.")
        for key, label in gm.SORTS.items():
            self.gm_sort_box.addItem(label, key)
        self.gm_sort_box.activated.connect(self._gm_sort_changed)
        self.gm_filter_btn = QPushButton("Filters")
        self.gm_filter_btn.setToolTip("Narrow the games by genre, decade, developer, publisher, region, your rating or progress, source, and more.")
        fmenu = QMenu(self.gm_filter_btn)
        fmenu.aboutToShow.connect(lambda: self._gm_fill_filter_menu(fmenu))
        self.gm_filter_btn.setMenu(fmenu)
        self.gm_library_btn = QPushButton("Tools")
        self.gm_library_btn.setToolTip("View options, the LaunchBox database, fetching media, library health, DAT tools and save backups.")
        lmenu = QMenu(self.gm_library_btn)
        lmenu.aboutToShow.connect(lambda: self._gm_fill_library_menu(lmenu))
        self.gm_library_btn.setMenu(lmenu)
        self.gm_zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.gm_zoom_slider.setRange(0, len(ZOOM_STEPS) - 1)
        self.gm_zoom_slider.setValue(ZOOM_STEPS.index(100))
        self.gm_zoom_slider.setFixedWidth(110)
        self.gm_zoom_slider.setToolTip("Poster size")
        self.gm_zoom_slider.valueChanged.connect(self._gm_zoom_changed)
        small, big = QLabel(), QLabel()
        for lab, size, tip in ((small, 10, "Smaller posters"), (big, 20, "Larger posters")):  # the same picture, small and large: no words needed
            lab.setPixmap(icons.pixmap("image", T.fg3, size))
            lab.setToolTip(tip)
            lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bar.addWidget(self.gm_search, 1)
        bar.addWidget(self.gm_sort_box)
        bar.addWidget(self.gm_filter_btn)
        bar.addWidget(self.gm_library_btn)
        bar.addSpacing(6)
        bar.addWidget(small)
        bar.addWidget(self.gm_zoom_slider)
        bar.addWidget(big)
        tools.addLayout(bar)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.gm_pills: dict[str, Pill] = {}
        group = QButtonGroup(self.gm_tools)
        group.setExclusive(True)
        for key, text in (("all", "All games"), ("fav", "Favourites"), ("recent", "Recently played"), ("new", "Recently added"), ("installed", "Installed")):
            pill = Pill(text, PILL_COLOURS[key])
            pill.clicked.connect(lambda _c=False, k=key: self._gm_pill(k))
            group.addButton(pill)
            actions.addWidget(pill)
            self.gm_pills[key] = pill
        self.gm_pills["all"].setChecked(True)
        actions.addStretch(1)
        self.gm_scan_btn = QPushButton("Scan library")
        self.gm_scan_btn.setToolTip("Look through your game folders again for new, moved and removed games. Files are only read, never changed.")
        self.gm_scan_btn.clicked.connect(self._gm_scan)
        symbolize(self.gm_scan_btn, "refresh", "Scan library: " + self.gm_scan_btn.toolTip())
        self.gm_folder_btn = QPushButton("Libraries...")
        self.gm_folder_btn.setToolTip("The folders that hold your games: add more, or take one off the list.")
        self.gm_folder_btn.clicked.connect(self._gm_libraries)
        symbolize(self.gm_folder_btn, "folder-open", "Libraries: " + self.gm_folder_btn.toolTip())
        self.gm_installed_btn = QPushButton("Installed...")
        self.gm_installed_btn.setToolTip("How much room the games you installed from a source (RomM, web links...) take on this computer, with a way to uninstall one or several at once. "
                                         "Games in your own folders are never touched.")
        self.gm_installed_btn.clicked.connect(lambda: self._gm_uninstall_window())
        symbolize(self.gm_installed_btn, "trash", "Installed games: " + self.gm_installed_btn.toolTip())
        self.gm_fetch_btn = QPushButton("Fetch media...")
        self.gm_fetch_btn.clicked.connect(lambda _c=False: self._gm_fetch_pictures())  # (not the click's own True/False: that would be taken for the games chosen)
        symbolize(self.gm_fetch_btn, "download", "Fetch media: details, covers, discs, videos and more")
        actions.addWidget(SegmentedStrip().add_all(self.gm_folder_btn, self.gm_installed_btn, self.gm_fetch_btn, self.gm_scan_btn))
        tools.addLayout(actions)
        lay.addWidget(self.gm_tools)
        self.gm_status = hint("", live=True)
        lay.addWidget(self.gm_status)
        self.gm_empty = EmptyLibrary(self._gm_choose_folder)  # not in the layout: moved onto the visible area by `_gm_on_show`
        view.empty = self.gm_empty
        self.gm_list = GameGrid(self)
        self.gm_list.setViewMode(QListView.ViewMode.IconMode)
        self.gm_list.setResizeMode(QListView.ResizeMode.Adjust)
        self.gm_list.setMovement(QListView.Movement.Static)
        self.gm_list.setUniformItemSizes(True)
        self.gm_list.setSpacing(4)
        self.gm_list.setWrapping(True)  # posters keep their size; the one that no longer fits the row drops to the next line
        self.gm_list.setFlow(QListView.Flow.LeftToRight)
        self.gm_list.setFrameShape(QFrame.Shape.NoFrame)
        self.gm_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.gm_list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.gm_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.gm_list.customContextMenuRequested.connect(self._gm_context)
        self.gm_list.setItemDelegate(GameDelegate(self))
        self.gm_list.setMinimumHeight(480)
        self.gm_list.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)  # a narrow window narrows the grid, it never forces the page wider
        smooth_scroll(self.gm_list, bounce=True)
        self.gm_list.activated.connect(self._gm_open_item)
        self.gm_list.clicked.connect(self._gm_open_item)
        lay.addWidget(self.gm_list, 1)
        self.gm_table = self._gm_build_table()
        lay.addWidget(self.gm_table, 1)
        self.gm_table.setVisible(False)
        self.gm_bar = SelectionBar(view)  # moved onto the visible area by `_gm_on_show`
        view.bar = self.gm_bar
        self.gm_bar.all_btn.clicked.connect(self._gm_select_all)
        self.gm_bar.fav_btn.clicked.connect(lambda: self._gm_bulk_favorite())
        self.gm_bar.match_btn.clicked.connect(lambda: self._gm_bulk_match())
        self.gm_bar.remove_btn.clicked.connect(lambda: self._gm_bulk_remove())
        self.gm_bar.close_btn.clicked.connect(self._gm_clear_selection)
        menu = QMenu(self.gm_bar)
        menu.aboutToShow.connect(lambda: self._gm_fill_add_menu(menu))
        self.gm_bar.platform_btn.setMenu(menu)
        return view

    def _gm_build_table(self) -> QTableView:
        """The list view: one row a game, a column for what is worth sorting by. Clicking a heading sorts by it; clicking it again turns it round."""
        table = QTableView()
        table.setModel(gw.GameRows(self, table))
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(34)
        table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QTableView.SelectionMode.ExtendedSelection)
        table.setShowGrid(False)
        table.setFrameShape(QFrame.Shape.NoFrame)
        table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        table.setVerticalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table.setMinimumHeight(480)
        table.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        head = table.horizontalHeader()
        head.setSectionsClickable(True)
        head.setSortIndicatorShown(True)
        head.setStretchLastSection(False)
        head.setHighlightSections(False)
        head.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        head.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)  # the title takes what the other columns leave
        for i, width in enumerate((0, 130, 80, 70, 150, 90, 120, 120, 110, 110)):
            if width:
                table.setColumnWidth(i, width)
        T.bind_css(table, lambda: (
            f"QTableView {{ background: transparent; border: none; outline: 0; color: {T.fg.name()}; }}"
            f"QTableView::item {{ padding: 0 10px; border-bottom: 1px solid {T.card_border.name()}; }}"
            f"QTableView::item:selected {{ background: {T.hover.name()}; color: {T.fg.name()}; }}"
            f"QHeaderView::section {{ background: transparent; color: {T.fg3.name()}; border: none; border-bottom: 1px solid {T.card_border.name()}; "
            f"padding: 8px 10px; font-weight: 600; }}"))
        smooth_scroll(table)
        head.sectionClicked.connect(self._gm_column_clicked)
        table.selectionModel().selectionChanged.connect(self._gm_table_selected)
        table.doubleClicked.connect(lambda index: self._gm_show_detail(index.data(ID_ROLE)))
        table.customContextMenuRequested.connect(self._gm_table_context)
        return table

    def _gm_hero_css(self) -> str:
        """The top card, with no card: no fill and no outline, so the page's art behind it is the card."""
        return "QFrame#card { background: transparent; border: none; }"

    def _gm_build_detail(self) -> QWidget:
        view = BackdropView()
        self.gmd_view = view
        lay = detail_shell(view)  # no back button: click outside the card (or Esc) to close it, like every detail page
        self.gmd_overlay = LoadOverlay(view)  # the disc or cartridge that fills while the game is downloaded and unpacked
        self.gmd_overlay.cancel_clicked.connect(lambda: self._gm_cancel_install(self._gm_current))

        hero = Card()
        hero.lay.setContentsMargins(22, 20, 22, 18)
        hero.lay.setSpacing(16)
        self.gmd_hero = hero
        T.bind_css(hero, self._gm_hero_css)
        top = QHBoxLayout()
        top.setSpacing(22)
        self.gmd_cover = CoverFrame(hover_edit=False)  # the Edit button beside Favourite does this; two pencils for one window was one too many
        self.gmd_cover.setFixedSize(DETAIL_W, DETAIL_H)
        self.gmd_cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.gmd_cover.setWordWrap(True)
        self.gmd_stage = CoverStage(self.gmd_cover)  # the cover, with the game's disc turning behind it or its cartridge poking up from behind
        top.addWidget(self.gmd_stage, 0, Qt.AlignmentFlag.AlignTop)
        info = QVBoxLayout()
        info.setSpacing(6)
        self.gmd_stage.on_top_pad = lambda px: info.setContentsMargins(0, px, 0, 0)  # the text stays level with the cover, not with a cartridge above it
        self.gmd_chips = QHBoxLayout()
        self.gmd_chips.setSpacing(6)
        chips = QHBoxLayout()
        chips.addLayout(self.gmd_chips)
        chips.addStretch(1)
        self.gmd_logo = PlatformLogo()  # top right of the card
        self.gmd_logo.setVisible(False)
        chips.addWidget(self.gmd_logo, 0, Qt.AlignmentFlag.AlignTop)
        info.addLayout(chips)
        self.gmd_title = QLabel()
        self.gmd_title.setObjectName("pageTitle")
        self.gmd_title.setStyleSheet("font-size: 20pt;")
        self.gmd_title.setWordWrap(True)
        info.addWidget(self.gmd_title)
        self.gmd_fetch = FetchStrip()  # while the game's pictures are being fetched: what is being looked for, and how far along it is
        self.gmd_fetch.stopRequested.connect(self._gm_stop_fetch)
        info.addWidget(self.gmd_fetch)
        self.gmd_sub = QLabel()
        self.gmd_sub.setObjectName("muted")
        self.gmd_sub.setWordWrap(True)
        info.addWidget(self.gmd_sub)
        self.gmd_version = QComboBox()
        self.gmd_version.setToolTip("This game has more than one version in your library.")
        self.gmd_version.setMaximumWidth(460)
        self.gmd_version.activated.connect(self._gm_pick_version)
        self.gmd_version.setVisible(False)
        info.addWidget(self.gmd_version, 0, Qt.AlignmentFlag.AlignLeft)
        mine = QHBoxLayout()  # what the player thinks of the game: stars and where they are with it
        mine.setSpacing(12)
        self.gmd_stars = StarRating()
        self.gmd_stars.changed.connect(lambda n: self._gm_save_mine(rating=n))
        self.gmd_status = QComboBox()
        self.gmd_status.setToolTip("Where you are with this game.")
        self.gmd_status.addItem("No status", "")
        for key, label in gm.STATUSES.items():
            self.gmd_status.addItem(label, key)
        self.gmd_status.activated.connect(lambda _i: self._gm_save_mine(status=str(self.gmd_status.currentData() or "")))
        mine.addWidget(self.gmd_stars)
        mine.addWidget(self.gmd_status)
        mine.addStretch(1)
        info.addLayout(mine)
        info.addSpacing(4)
        self.gmd_tiles = {key: StatTile(icon, caption) for key, icon, caption in (
            ("released", "calendar", "Released"), ("playtime", "clock", "Time played"), ("last", "play", "Last played"), ("genre", "gamepad", "Genre"))}
        strip = StatStrip(view)  # one frosted panel with dividers; the genre, the longest value, gets the most room
        for key, tile in self.gmd_tiles.items():
            strip.add(tile, 3 if key == "genre" else 2)
        info.addWidget(strip)
        info.addSpacing(4)
        self.gmd_blurb = QLabel()
        self.gmd_blurb.setWordWrap(True)
        info.addWidget(self.gmd_blurb)
        info.addStretch(1)
        top.addLayout(info, 1)
        hero.add(top)
        rule = QFrame()
        rule.setFixedHeight(1)
        T.bind_css(rule, lambda: f"background: {T.card_border.name()}; border: none;")
        hero.add(rule)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.gmd_play = accent_button("Play")
        self.gmd_play.setMinimumHeight(40)
        self.gmd_play.setMinimumWidth(112)
        self.gmd_play.clicked.connect(self._gm_play)
        self._gm_play_fill = ButtonFill(self.gmd_play)  # the Install button fills as the download comes in
        self._gm_sources_timer = QTimer(view)  # while the page is open, look at the sources now and then (a sync only runs when the last one is old)
        self._gm_sources_timer.setInterval(30 * 60 * 1000)
        self._gm_sources_timer.timeout.connect(lambda: self._gm_sources_sync(False))
        self._gm_sources_timer.start()
        self.gmd_continue = QPushButton("Continue")  # only shown when RetroArch has a save state for the game
        self.gmd_continue.setMinimumHeight(40)
        self.gmd_continue.clicked.connect(self._gm_continue)
        self.gmd_continue.setVisible(False)
        self.gmd_fav = QPushButton()  # just a star: outlined, or filled once the game is a favourite
        self.gmd_fav.setAccessibleName("Favourite")
        self.gmd_fav.setFixedSize(46, 40)
        self.gmd_fav.setIconSize(QSize(20, 20))
        self.gmd_fav.setStyleSheet("padding: 0;")
        self._gm_is_fav = False
        T.bind(self.gmd_fav, self._gm_paint_fav)
        self.gmd_fav.clicked.connect(self._gm_toggle_favorite)
        self.gmd_edit = QPushButton()  # just a pencil
        self.gmd_edit.setAccessibleName("Edit")
        self.gmd_edit.setToolTip("Edit this game: its details, its pictures (cover, background, screenshots and more) and the emulator it is played with")
        self.gmd_edit.setFixedSize(46, 40)
        self.gmd_edit.setIconSize(QSize(20, 20))
        self.gmd_edit.setStyleSheet("padding: 0;")
        T.bind(self.gmd_edit, lambda: self.gmd_edit.setIcon(icons.icon("edit", T.fg, 20)))
        self.gmd_edit.clicked.connect(lambda: self._gm_edit(self._gm_current))
        self.gmd_folder = QPushButton("Show in folder")
        self.gmd_folder.setMinimumHeight(40)
        self.gmd_folder.clicked.connect(self._gm_show_folder)
        symbolize(self.gmd_folder, "folder-open", "Show in folder")
        self.gmd_manual = QPushButton()  # a manual icon, no text: opens the game's PDF manual as a book (or asks for one); right-click to choose, replace or remove it
        self.gmd_manual.setAccessibleName("Manual")
        self.gmd_manual.setFixedSize(46, 40)
        self.gmd_manual.setIconSize(QSize(20, 20))
        self.gmd_manual.setStyleSheet("padding: 0;")  # the global button padding would crowd the icon out
        self._gm_has_manual = False
        T.bind(self.gmd_manual, lambda: self.gmd_manual.setIcon(icons.icon("book", T.fg if self._gm_has_manual else T.fg3, 20)))
        self.gmd_manual.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.gmd_manual.customContextMenuRequested.connect(self._gm_manual_menu)
        self.gmd_manual.clicked.connect(self._gm_manual)
        self.gmd_saves = QPushButton()  # an archive icon: this game's save backups (back up now, restore)
        self.gmd_saves.setAccessibleName("Saves")
        self.gmd_saves.setFixedSize(46, 40)
        self.gmd_saves.setIconSize(QSize(20, 20))
        self.gmd_saves.setStyleSheet("padding: 0;")
        self.gmd_saves.setToolTip("Back up and restore this game's saves and save states")
        T.bind(self.gmd_saves, lambda: self.gmd_saves.setIcon(icons.icon("archive", T.fg, 20)))
        self.gmd_saves.clicked.connect(self._gm_saves)
        self.gmd_sound = QPushButton()  # a music note, no text: it opens the game's soundtrack in the Media page
        self.gmd_sound.setToolTip("Soundtrack: open the album you chose for this game, or search for it")
        self.gmd_sound.setAccessibleName("Soundtrack")
        self.gmd_sound.setFixedSize(46, 40)
        self.gmd_sound.setIconSize(QSize(20, 20))
        self.gmd_sound.setStyleSheet("padding: 0;")  # the global button padding would crowd the icon out
        T.bind(self.gmd_sound, lambda: self.gmd_sound.setIcon(icons.icon("music", T.fg, 20)))
        self.gmd_sound.clicked.connect(lambda: self._gm_soundtrack(self._gm_current))
        for w in (self.gmd_play, self.gmd_continue):
            row.addWidget(w)
        row.addStretch(1)
        row.addWidget(SegmentedStrip().add_all(self.gmd_sound, self.gmd_manual, self.gmd_saves))  # soundtrack, manual and saves: one joined control
        row.addSpacing(6)
        divider = QFrame()
        divider.setFixedSize(1, 24)
        T.bind_css(divider, lambda: f"background: {T.card_border.name()}; border: none;")
        row.addWidget(divider, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addSpacing(6)
        row.addWidget(SegmentedStrip().add_all(self.gmd_fav, self.gmd_edit, self.gmd_folder))  # favourite, edit and the folder: another
        hero.add(row)
        self.gmd_warn = QLabel()
        self.gmd_warn.setWordWrap(True)
        self.gmd_warn.setVisible(False)
        T.bind_css(self.gmd_warn, lambda: f"color: {T.warn.name()}; background: transparent;")
        hero.add(self.gmd_warn)
        self.gmd_msg = hint("", live=True)
        hero.add(self.gmd_msg)
        lay.addWidget(hero)

        main = QWidget()
        left = QVBoxLayout(main)
        left.setContentsMargins(0, 0, 0, 0)
        self.gmd_about_card = Card()
        self.gmd_about_card.lay.setContentsMargins(20, 16, 20, 18)
        self.gmd_about_card.lay.setSpacing(12)
        about_head = section_header("About", "info")
        self.gmd_lb_chip = SourceChip("LaunchBox", "From the LaunchBox Games Database", LAUNCHBOX_COLOUR)
        self.gmd_lb_chip.setVisible(False)
        about_head.addWidget(self.gmd_lb_chip)
        self.gmd_about_card.add(about_head)
        self.gmd_about = QLabel()
        self.gmd_about.setWordWrap(True)
        self.gmd_about.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.gmd_about_card.add(self.gmd_about)
        left.setSpacing(14)
        left.addWidget(self.gmd_about_card)
        self.gmd_notes_card = Card()
        self.gmd_notes_card.lay.setContentsMargins(20, 16, 20, 18)
        self.gmd_notes_card.lay.setSpacing(12)
        self.gmd_notes_card.add(section_header("My notes", "edit"))
        self.gmd_notes = NotesEdit()
        self.gmd_notes.committed.connect(lambda text: self._gm_save_mine(notes=text, gid=self._gm_notes_gid))
        self.gmd_notes_card.add(self.gmd_notes)
        left.addWidget(self.gmd_notes_card)
        # screenshots: a row of picture tiles, click one to see it larger
        self.gmd_shots_card = Card()
        self.gmd_shots_card.lay.setContentsMargins(20, 16, 20, 12)
        self.gmd_shots_card.lay.setSpacing(12)
        shots_head = section_header("Screenshots", "image")
        self.gmd_shots_title = shots_head.itemAt(1).widget()  # "Video & screenshots" when the game has a video snap
        self.gmd_shots_src = SourceChip("LaunchBox", "From the LaunchBox Games Database", LAUNCHBOX_COLOUR)
        shots_head.addWidget(self.gmd_shots_src)
        self.gmd_shots_card.add(shots_head)
        self.gmd_shots = HStrip(SHOT_H)
        self.gmd_shots_card.add(self.gmd_shots)
        self.gmd_shots_card.setVisible(False)
        left.addWidget(self.gmd_shots_card)
        # achievements from RetroAchievements: a rounded square for each, the ones won in full colour
        self.gmd_ra_card = Card()
        self.gmd_ra_card.lay.setContentsMargins(20, 16, 20, 12)
        self.gmd_ra_card.lay.setSpacing(10)
        ra_head = section_header("Achievements", "star")
        self.gmd_ra_chip = LinkChip("RetroAchievements", "Open RetroAchievements.org", RA_COLOUR, "https://retroachievements.org")
        ra_head.addWidget(self.gmd_ra_chip)
        self.gmd_ra_card.add(ra_head)
        ra_row = QHBoxLayout()
        ra_row.setSpacing(10)
        self.gmd_ra_text = QLabel()
        self.gmd_ra_text.setWordWrap(True)
        T.bind_css(self.gmd_ra_text, lambda: f"color: {T.fg2.name()}; background: transparent;")
        self.gmd_ra_btn = QPushButton()
        self.gmd_ra_btn.clicked.connect(self._gm_ra_button)
        self.gmd_ra_hide = QPushButton("Don't show")
        self.gmd_ra_hide.setToolTip("Hide this card until you connect RetroAchievements.")
        self.gmd_ra_hide.clicked.connect(self._gm_ra_hide)
        ra_row.addWidget(self.gmd_ra_text, 1)
        ra_row.addWidget(self.gmd_ra_hide)
        ra_row.addWidget(self.gmd_ra_btn)
        self.gmd_ra_card.add(ra_row)
        self.gmd_ra_strip = HStrip(BADGE)
        self.gmd_ra_card.add(self.gmd_ra_strip)
        self.gmd_ra_card.setVisible(False)
        left.addWidget(self.gmd_ra_card)
        left.addStretch(1)
        side = Card()
        side.lay.setContentsMargins(18, 16, 18, 16)  # a side card, as on the recomp and emulator pages
        side.lay.setSpacing(12)
        side.add(section_header("Details", "list"))
        self.gmd_facts = FactList()
        side.add(self.gmd_facts)
        lay.addWidget(TwoColumn(main, side, side_width=300, wide_at=760))
        lay.addStretch(1)
        return view

    # ---- showing the page ---------------------------------------------------------------------------------
    def _gm_on_show(self) -> None:
        self.gm_bar.attach(self.settings_scroll.viewport())  # the page scrolls; the bar must not, or it sits below the fold
        self.gm_empty.attach(self.settings_scroll.viewport())  # ...and so does the empty page's block: centred in what is really showing
        if not self._gm_loaded:
            self._gm_loaded = True
            self._gm_load_view_settings()
            self._gm_reload()
            if self.gm_store.setting("scan_on_open") == "1" and self.gm_store.library_roots():
                QTimer.singleShot(400, self._gm_scan)
        self._gm_sources_sync(False)
        self._gm_refresh_health()
        self._gm_refresh_buttons()
        if self._gm_current and self.gm_views.currentIndex() == 1 and (g := self._gm_game()) is not None:
            self._gm_show_shots(g, mm.cached_screenshots(self._gm_media_key))  # (the card was left open: its video starts again)

    def _gm_on_hide(self) -> None:
        """The Games page was left for another. What is being fetched carries on (the bar along the bottom shows it), but the page stops
        animating and nothing is left half-way: a cover's flight and the grid's shimmer end here."""
        self._gm_cancel_flight()
        self._gm_shimmer.stop()
        self._gm_release_snap()  # (the card stays open for when the page comes back; its sound fades out now)
        if hasattr(self, "gmd_notes"):
            self.gmd_notes.flush()  # whatever was typed last is saved before the page goes

    def _gm_refresh_health(self) -> None:
        """Work out which platforms would not start a game (nothing installed for them, a core's BIOS files missing) and mark them in the sidebar."""
        try:
            rows = gm.health_overview(self.gm_store.systems(), self.gm_store.default_for, self._gm_retro(), self._gm_emus)
        except Exception:  # a problem with the Emulators page must not stop the Games page
            return
        self._gm_health = {h.system: h for h in rows}
        for i in range(self.gm_rail.count()):
            item = self.gm_rail.item(i)
            health = self._gm_health.get(str(item.data(ID_ROLE) or ""))
            if health is not None:
                item.setData(HEALTH_ROLE, health.level)
                name = str(item.data(ID_ROLE))
                item.setToolTip(f"{name}\n{health.summary}\nRight-click > Platform setup" if health.level != "ok" else name)
        self.gm_rail.viewport().update()

    def _gm_platform_setup(self, start: str = "") -> None:
        """The Platform setup window: what plays each platform, its launch options and BIOS status."""
        if not self.gm_store.systems():
            return
        dlg = PlatformSetupDialog(self, self.gm_store, self._gm_retro, self._gm_emus, start or self._gm_platform)
        dlg.exec()
        self._gm_refresh_health()
        if dlg.changed and self._gm_current:
            g = self._gm_game()
            if g is not None:
                self._gm_check_playable(g)
                self._gm_refresh_buttons()

    def _gm_rail_heading(self, text: str) -> QListWidgetItem:
        head = QListWidgetItem(text)
        head.setFlags(Qt.ItemFlag.NoItemFlags)
        small = head.font()
        small.setPointSizeF(9.0)
        small.setBold(True)
        head.setFont(small)
        head.setForeground(T.fg3)
        return head

    def _gm_rail_key(self) -> str:
        """The sidebar row that is chosen: a platform's name, '@c:<id>' for a collection, '@s:<id>' for a smart collection, '' for none."""
        if self._gm_smart:
            return f"@s:{self._gm_smart}"
        return f"@c:{self._gm_collection}" if self._gm_collection else self._gm_platform

    def _gm_match_library(self, retry_none: bool = False) -> None:
        """Match the whole library to the local LaunchBox database in the background (seconds, no web): a game is then already linked, with
        its details filled in, before it is opened or its cover is asked for. Does nothing without the local database."""
        if getattr(self, "_gm_bulk_busy", False) or not lbdump.available():
            return
        self._gm_bulk_busy = True
        q = self.ui_q

        def work() -> None:
            try:
                n = lbm.match_all(self.gm_store.games(), self.gm_store, retry_none=retry_none)
                if n:
                    q.put(("games_bulk_matched", n))
            except Exception:  # a bonus: games that were not matched are matched as they are shown
                pass
            finally:
                q.put(("games_bulk_done",))

        threading.Thread(target=work, daemon=True).start()

    def _gm_reload(self) -> None:
        """Re-read the saved library: the pills' counts, the sidebar's platforms and collections, then the grid."""
        self._gm_match_library()
        self._gm_dumps = self.gm_store.dump_statuses()
        total, fav, played = self.gm_store.totals()
        self._gm_total_files = total  # the pills count files; the grid shows one poster per game (versions are folded together)
        for key, text, n in (("all", "All games", total), ("fav", "Favourites", fav), ("recent", "Recently played", played),
                             ("new", "Recently added", self.gm_store.recent_added()), ("installed", "Installed", self.gm_store.installed_count())):
            pill = self.gm_pills[key]
            pill.setText(f"{text}  {n:,}")
            # a pill is only there when it tells you something: not at zero, and "Recently added" not while it is every game (a library that has just
            # been scanned for the first time), which is only "All games" again. The one that is picked, and All, always stay.
            pill.setVisible(key == "all" or pill.isChecked() or (n > 0 and not (key == "new" and n >= total)))
        rail = self.gm_rail
        rail.blockSignals(True)
        rail.clear()
        by_key: dict[str, QListWidgetItem] = {}
        for system, count in self.gm_store.systems():
            item = QListWidgetItem(system)
            item.setData(ID_ROLE, system)
            item.setData(COUNT_ROLE, count)
            health = self._gm_health.get(system)
            item.setData(HEALTH_ROLE, health.level if health is not None else "")
            item.setToolTip(f"{system}\n{health.summary}\nRight-click > Platform setup" if health is not None and health.level != "ok" else system)
            rail.addItem(item)
            by_key[system] = item
        collections = self.gm_store.collections()
        self._gm_collection_names = {cid: name for cid, name, _n in collections}
        if collections:
            rail.addItem(self._gm_rail_heading("COLLECTIONS"))
        for cid, name, count in collections:
            item = QListWidgetItem(name)
            item.setData(ID_ROLE, f"@c:{cid}")
            item.setData(COUNT_ROLE, count)
            item.setToolTip(f"{name}: right-click to rename or delete")
            rail.addItem(item)
            by_key[f"@c:{cid}"] = item
        smart = self.gm_store.smart_collections()
        self._gm_smart_names = {sid: name for sid, name, _n in smart}
        if smart:
            rail.addItem(self._gm_rail_heading("SMART COLLECTIONS"))
        for sid, name, count in smart:
            item = QListWidgetItem(name)
            item.setData(ID_ROLE, f"@s:{sid}")
            item.setData(COUNT_ROLE, count)
            item.setToolTip(f"{name}: a saved search that stays up to date. Right-click to rename or delete")
            rail.addItem(item)
            by_key[f"@s:{sid}"] = item
        key = self._gm_rail_key()
        if key in by_key:
            rail.setCurrentItem(by_key[key])
        else:
            self._gm_platform, self._gm_collection, self._gm_smart = "", 0, 0
            rail.setCurrentItem(None)
        rail.blockSignals(False)
        self._gm_auto_logos()
        self._gm_fill()

    def _gm_rail_pressed(self, _item: QListWidgetItem) -> None:
        """A press chooses the item before this fires, so a press that changed the choice was a new pick; one that didn't is a click on the
        platform that was already chosen, which lets it go (see `_gm_rail_clicked`)."""
        self._gm_rail_was = not self._gm_rail_moved
        self._gm_rail_moved = False

    def _gm_rail_changed(self, item: QListWidgetItem | None, _previous=None) -> None:
        if item is None or item.data(ID_ROLE) is None:
            return
        self._gm_rail_moved = True
        key = str(item.data(ID_ROLE))
        if key.startswith("@c:"):
            self._gm_platform, self._gm_collection, self._gm_smart = "", int(key[3:]), 0
        elif key.startswith("@s:"):
            self._gm_platform, self._gm_collection, self._gm_smart = "", 0, int(key[3:])
        else:
            self._gm_platform, self._gm_collection, self._gm_smart = key, 0, 0
        self._gm_leave_detail()
        self._gm_fill()

    def _gm_rail_clear(self) -> None:
        """Let go of the platform or collection that is chosen in the sidebar."""
        self._gm_platform, self._gm_collection, self._gm_smart = "", 0, 0
        self.gm_rail.blockSignals(True)
        self.gm_rail.setCurrentItem(None)
        self.gm_rail.clearSelection()
        self.gm_rail.blockSignals(False)

    def _gm_rail_clicked(self, item: QListWidgetItem) -> None:
        """Choosing the row that is already chosen lets it go, so every game shows again."""
        if self._gm_rail_was and str(item.data(ID_ROLE) or "") == self._gm_rail_key():
            self._gm_rail_clear()
            self._gm_leave_detail()
            self._gm_fill()
        self._gm_rail_was = False

    def _gm_rail_menu(self, pos) -> None:
        item = self.gm_rail.itemAt(pos)
        key = str(item.data(ID_ROLE) or "") if item is not None else ""
        menu = QMenu(self)
        if key.startswith("@c:"):
            cid = int(key[3:])
            menu.addAction("Rename...", lambda: self._gm_rename_collection(cid))
            menu.addAction("Delete collection", lambda: self._gm_delete_collection(cid))
        elif key.startswith("@s:"):
            sid = int(key[3:])
            menu.addAction("Rename...", lambda: self._gm_rename_smart(sid))
            menu.addAction("Delete smart collection", lambda: self._gm_delete_smart(sid))
        else:  # a platform, or the empty part of the list: the setup window (opened on the platform that was clicked)
            menu.addAction("Platform setup...", lambda: self._gm_platform_setup(key))
            if key:
                logo = menu.addMenu("Platform logo")
                get = logo.addAction("Download logo", lambda: self._gm_fetch_logos([key], "one"))
                get.setEnabled(not self._gm_logo_busy)
                logo.addAction("Choose logo...", lambda: self._gm_choose_logo(key, ""))
                logo.addAction("Choose one for the dark theme only...", lambda: self._gm_choose_logo(key, "on-dark"))
                logo.addAction("Choose one for the light theme only...", lambda: self._gm_choose_logo(key, "on-light"))
                mine = pl.has_custom(key)
                if mine or gw.platform_logo(key, T.dark) is not None:
                    logo.addSeparator()
                    logo.addAction("Edit this logo...", lambda: self._gm_edit_logo_again(key))
                if mine:
                    logo.addAction("Remove my logo", lambda: self._gm_remove_logo(key))
                if logofetch.downloaded(key):
                    logo.addAction("Remove downloaded logo", lambda: self._gm_remove_download(key))
        menu.exec(self.gm_rail.viewport().mapToGlobal(pos))

    def _gm_choose_logo(self, system: str, theme: str) -> None:
        """Right-click a platform > Platform logo: use a picture of the user's own for it (a platform with no logo, or one they like better)."""
        where = {"": "", "on-dark": " (dark theme)", "on-light": " (light theme)"}[theme]
        path, _ = QFileDialog.getOpenFileName(self, f"Choose the logo for {system}{where}", "",
                                              "Pictures (*.png *.jpg *.jpeg *.webp *.gif *.bmp *.svg);;All files (*)")
        if not path:
            return
        original, error = gw.load_logo_picture(path)
        if error:
            msgbox.warning(self, "Platform logo", error)
            return
        self._gm_edit_logo(system, theme, gw.cut_out_background(original), original)  # (a plain background is already gone when the editor opens)

    def _gm_edit_logo_again(self, system: str) -> None:
        """Right-click a platform > Platform logo > Edit this logo: the one on show on this theme, in the editor. A downloaded or
        bundled logo becomes the user's own when it is used, for this theme only."""
        theme = gw.custom_logo_theme(system, T.dark)
        if theme is not None:
            pictures = gw.stored_logo_pictures(system, theme)
        else:
            theme = "on-dark" if T.dark else "on-light"
            path = pl.find_logo(system, T.dark, gw.logo_names(system))
            image, error = gw.load_logo_picture(str(path)) if path else (None, "none")
            pictures = None if error else (image, image)
        if pictures is None:
            msgbox.warning(self, "Platform logo", "That logo could not be opened.")
            return
        self._gm_edit_logo(system, theme or "", *pictures)

    def _gm_edit_logo(self, system: str, theme: str, image, original) -> None:
        """The editor on a picture: what is left of a background, or an 'O' that still has its hole, goes here. Using it keeps it as the logo."""
        where = {"": "", "on-dark": " (dark theme)", "on-light": " (light theme)"}[theme]
        dlg = LogoEditorDialog(self, system, image, original, where)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        error = gw.save_platform_logo(system, dlg.image(), dlg.original(), theme, dlg.svg())  # (the first two cut to the logo; the last the traced vector, or "")
        if error:
            msgbox.warning(self, "Platform logo", error)
            return
        self._gm_logos_changed()

    def _gm_remove_logo(self, system: str) -> None:
        gw.remove_platform_logo(system)
        self._gm_logos_changed()

    def _gm_remove_download(self, system: str) -> None:
        logofetch.remove(system)
        self._gm_logo_tried.add(system)  # taken away on purpose: not fetched again behind the user's back
        gw.clear_logo_cache()
        self._gm_logos_changed()

    def _gm_auto_logos(self) -> None:
        """A platform that has turned up with no logo at all gets one looked up, quietly."""
        if self._gm_logo_busy or os.environ.get("DISTILL_NO_LOGO_FETCH"):
            return
        new = [s for s, _n in self.gm_store.systems() if s not in self._gm_logo_tried and gw.platform_logo(s, T.dark) is None]
        if new:
            self._gm_fetch_logos(new, "auto")

    def _gm_fetch_logos(self, systems: list[str], how: str) -> None:
        """Download logos in the background. `how`: 'auto' (says nothing unless it finds one), 'one' (asked for on a platform) or
        'all' (Tools > Update platform logos)."""
        if self._gm_logo_busy or not systems:
            return
        self._gm_logo_busy = True
        self._gm_logo_tried.update(systems)
        wanted, q = [(s, gw.logo_names(s)) for s in systems], self.ui_q
        if how != "auto":
            self._toast("Looking for platform logos...", "info", 3000)

        def work() -> None:
            got, error = [], ""
            try:
                paths = logofetch.load_index(refresh=how == "all")
                for system, names in wanted:
                    if logofetch.fetch(system, names, paths):
                        got.append(system)
            except Exception as exc:  # no network, GitHub's hourly limit, an unwritable folder
                error = str(exc)
            q.put(("games_logos", how, got, len(wanted), error))

        threading.Thread(target=work, daemon=True).start()

    def _gm_logos_fetched(self, how: str, got: list[str], asked: int, error: str) -> None:
        self._gm_logo_busy = False
        if got:
            gw.clear_logo_cache()
            self._gm_logos_changed()
        if error and how != "auto":
            self._toast(f"Couldn't download logos: {error}", "warn", 8000)
        elif how == "one":
            system_has_own = bool(got) and pl.has_custom(got[0])
            if not got:
                self._toast("The logo set has nothing for that platform. Use Choose a logo instead.", "warn", 6000)
            elif system_has_own:
                self._toast("Downloaded. Your own logo still shows: choose Remove my logo to use the new one.", "info", 8000)
            else:
                self._toast("Logo downloaded.", "ok", 4000)
        elif how == "all":
            self._toast(f"Platform logos updated: {len(got)} of {asked}. The others keep what they had.", "ok", 8000)
        if how == "auto" and not error:
            self._gm_auto_logos()  # platforms added while this was running

    def _gm_logos_changed(self) -> None:
        """A platform's logo was added or taken away: draw the sidebar (and the open card's corner) again."""
        self.gm_rail.viewport().update()
        if hasattr(self, "gmd_logo"):
            self.gmd_logo.setVisible(self.gmd_logo.refresh())

    def _gm_rename_collection(self, cid: int) -> None:
        text, ok = msgbox.get_text(self, "Rename collection", "Name:", self._gm_collection_names.get(cid, ""))
        if ok and text.strip():
            self.gm_store.rename_collection(cid, text)
            self._gm_reload()

    def _gm_delete_collection(self, cid: int) -> None:
        name = self._gm_collection_names.get(cid, "this collection")
        answer = msgbox.question(self, "Delete collection", f"Delete {name}?\n\nThe games in it stay in your library.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.gm_store.delete_collection(cid)
        if self._gm_collection == cid:
            self._gm_collection = 0
        self._gm_reload()

    def _gm_rename_smart(self, sid: int) -> None:
        text, ok = msgbox.get_text(self, "Rename smart collection", "Name:", self._gm_smart_names.get(sid, ""))
        if ok and text.strip():
            self.gm_store.rename_smart_collection(sid, text)
            self._gm_reload()

    def _gm_delete_smart(self, sid: int) -> None:
        name = self._gm_smart_names.get(sid, "this smart collection")
        answer = msgbox.question(self, "Delete smart collection", f"Delete {name}?\n\nOnly the saved search goes; your games are not touched.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.gm_store.delete_smart_collection(sid)
        if self._gm_smart == sid:
            self._gm_smart = 0
        self._gm_reload()

    def _gm_current_rules(self) -> dict:
        """What is showing now, as smart-collection rules: the picked smart collection's own rules, the platform, the search words, the Favourites
        pill and the filters on top."""
        base = self.gm_store.smart_rules(self._gm_smart) if self._gm_smart else {}
        filters = {**base.get("filters", {}), **{k: v for k, v in self._gm_filters.items() if k != "missing"}}
        return gm.clean_rules({"system": self._gm_platform or base.get("system", ""),
                               "query": " ".join(x for x in (base.get("query", ""), self.gm_search.text()) if x),
                               "favorites": self._gm_mode == "fav" or base.get("favorites", False), "filters": filters})

    def _gm_save_smart(self) -> None:
        rules = self._gm_current_rules()
        if not rules:
            return
        text, ok = msgbox.get_text(self, "Smart collection", "Name (for example Unplayed SNES RPGs from the 90s).\nSaving under an existing name replaces its rules:")
        sid = self.gm_store.save_smart_collection(text, rules) if ok else 0
        if sid:
            self._gm_platform, self._gm_collection, self._gm_smart = "", 0, sid
            self._gm_filters.clear()
            self.gm_search.blockSignals(True)
            self.gm_search.clear()
            self.gm_search.blockSignals(False)
            self._gm_mode = "all"
            self._gm_leave_detail()
            self._gm_reload()

    def _gm_pill(self, key: str) -> None:
        """A pill was pressed. All games also lets go of the platform or collection picked in the sidebar."""
        self._gm_mode = key
        if key == "all" and (self._gm_platform or self._gm_collection or self._gm_smart):
            self._gm_rail_clear()
        self._gm_leave_detail()
        self._gm_fill()

    def _gm_sync_scrollbar(self, empty: bool | None = None) -> None:
        """With no games there is nothing to scroll to, so the page's scrollbar goes; it is back with the games and on every other page."""
        if empty is not None:
            self._gm_is_empty = empty
        off = getattr(self, "current_page", "") == "games" and self._gm_is_empty
        self.settings_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff if off else Qt.ScrollBarPolicy.ScrollBarAsNeeded)

    def _gm_leave_detail(self) -> None:
        if self.gm_views.currentIndex() == 1:
            self._gm_cancel_flight()
            self._gm_release_snap()
            self._gm_current = ""
            self.gm_views.setCurrentIndex(0)
            self.gmd_notes.flush()  # whatever was typed last is saved before the page moves on
            if self._gm_mine_dirty:  # the order or the filters may depend on what was just changed
                self._gm_mine_dirty = False
                if self._gm_sort in ("rating", "status") or any(k in self._gm_filters for k in ("rating", "status", "installed")) or self._gm_mode == "installed":
                    QTimer.singleShot(0, self._gm_fill)

    def _gm_fill(self, *_args) -> None:
        self._gm_art_q.clear()  # the grid is about to show other games: covers asked for and not begun are forgotten, and asked for again if drawn
        self._gm_match_q.clear()
        mode, platform = self._gm_mode, self._gm_platform
        total = self.gm_store.totals()[0]
        empty = total == 0
        self.gm_empty.set_empty(empty)
        self._gm_page.setMinimumHeight(0 if empty else PAGE_MIN_H)
        self._gm_sync_scrollbar(empty)
        self._gm_show_view(empty)
        self.gm_tools.setVisible(not empty)
        self.gm_rail_frame.setVisible(not empty)
        self.gm_scan_btn.setEnabled(not self._gm_scanning)
        wanted = {k: v for k, v in self._gm_filters.items() if k != "missing"}
        if mode == "installed":  # the Installed pill: what can be started from this computer now
            wanted["installed"] = "yes"
        games = self.gm_store.games(system=platform, query=self.gm_search.text(), favorites=mode == "fav", recent=mode == "recent", sort=self._gm_sort,
                                    filters=wanted, collection=self._gm_collection, smart=self._gm_smart, added=mode == "new", for_view=True)
        if self._gm_filters.get("missing"):
            self._gm_missing_token += 1  # ignore any older background scan
            self._gm_missing = gm.missing_ids(games)
            games = [g for g in games if g.id in self._gm_missing]
        self._gm_groups, self._gm_group_of = {}, {}
        shown = games
        if self._gm_group:  # versions of one game (regions, revisions, formats) share one poster
            grouped = gm.group_versions(games)
            shown = [first for first, _versions in grouped]
            for first, versions in grouped:
                for v in versions:
                    self._gm_group_of[v.id] = first.id
                    self._gm_by_id[v.id] = v
                if len(versions) > 1:
                    self._gm_groups[first.id] = versions
        self._gm_by_id.update({g.id: g for g in shown})
        self._gm_selected &= {g.id for g in shown}  # a game that is no longer shown can't stay selected
        if self._gm_view == "list":
            self._gm_fill_table(shown)
        else:
            self._gm_replace_rows(self.gm_list, shown)
        self._gm_selection_changed()
        self._gm_update_filter_button()
        if not self._gm_filters.get("missing"):
            self._gm_check_missing(shown)
        if not self._gm_scanning and not self._gm_matching:
            self.gm_status.setText(self._gm_summary(len(shown)) if not empty else "")

    def _gm_summary(self, n: int) -> str:
        """The line under the toolbar: what is showing."""
        if self._gm_smart:
            where = f"the smart collection {self._gm_smart_names.get(self._gm_smart, '')}"
        elif self._gm_collection:
            where = f"the collection {self._gm_collection_names.get(self._gm_collection, '')}"
        else:
            where = {"all": "your library", "fav": "your favourites", "recent": "the games you have played",
                                                                                  "new": f"the games added in the last {gm.RECENT_ADD_DAYS} days", "installed": "your installed games"}[self._gm_mode] + (f" on {self._gm_platform}" if self._gm_platform else "")
        shown = [str(v) for k, v in self._gm_filters.items() if k not in ("played", "missing", "rating", "status", "source", "installed")]
        shown += [self._gm_source_filter_text(self._gm_filters.get("source", "")),
                  {"yes": "installed", "no": "not installed"}.get(self._gm_filters.get("installed", ""), "")]
        if self._gm_filters.get("rating"):
            r = self._gm_filters["rating"]
            shown.append("not rated" if r == "unrated" else f"{r} star{'s' if r != '1' else ''}" + ("" if r == "5" else " or more"))
        if self._gm_filters.get("status"):
            shown.append(gm.STATUSES.get(self._gm_filters["status"], "no status").lower())
        shown += [{"played": "played", "unplayed": "unplayed"}.get(self._gm_filters.get("played", ""), "")] + (["missing files"] if self._gm_filters.get("missing") else [])
        shown = [x for x in shown if x]
        if not n:
            return "No game matches that." if self.gm_search.text().strip() or shown else "Nothing here yet."
        files = getattr(self, "_gm_total_files", n)
        extra = f" ({files} files)" if self._gm_mode == "all" and not shown and where == "your library" and files > n else ""
        return f"{n} game{'s' if n != 1 else ''} in {where}{extra}" + (f", filtered to {', '.join(shown)}" if shown else "") + "."

    def _gm_check_missing(self, games: list[gm.Game]) -> None:
        """Look (in the background: a drive can be slow) for shown games whose file isn't there, and dim them."""
        self._gm_missing_token += 1
        token, snapshot = self._gm_missing_token, list(games)

        def work() -> None:
            self.ui_q.put(("games_missing", token, gm.missing_ids(snapshot)))

        threading.Thread(target=work, daemon=True).start()

    # ---- filters -----------------------------------------------------------------------------------------------
    def _gm_update_filter_button(self) -> None:
        n = len(self._gm_filters)
        self.gm_filter_btn.setText(f"Filters  ·  {n}" if n else "Filters")

    def _gm_fill_filter_menu(self, menu: QMenu) -> None:
        """Filters: only things that narrow the games showing. Grouped as 'About the game' and 'My library'."""
        menu.clear()
        facets = self.gm_store.facets()

        def choice_menu(key: str, title: str, options) -> None:
            current = self._gm_filters.get(key, "")
            sub_menu = menu.addMenu(title + (f":  {dict(options).get(current, current)}" if current else ""))
            for value, label in options:
                act = sub_menu.addAction(label)
                act.setCheckable(True)
                act.setChecked(current == value)
                act.triggered.connect(lambda _c=False, k=key, v=value: self._gm_set_filter(k, v))

        menu.addSection("About the game")
        for key, title in (("genre", "Genre"), ("tag", "Tag"), ("decade", "Decade"), ("developer", "Developer"), ("publisher", "Publisher"), ("region", "Region")):
            values = facets.get(key, [])
            current = self._gm_filters.get(key, "")
            sub_menu = menu.addMenu(title + (f":  {current}" if current else ""))
            if not values:
                sub_menu.addAction("Nothing to choose yet (add tags in the Edit window or the Tools menu)" if key == "tag" else "Nothing to choose yet (try Get info)").setEnabled(False)
                continue
            for value, n in values[:30]:
                act = sub_menu.addAction(f"{value}   ({n})")
                act.setCheckable(True)
                act.setChecked(current == value)
                act.triggered.connect(lambda _c=False, k=key, v=value: self._gm_set_filter(k, v))
            if len(values) > 30:
                sub_menu.addSeparator()
                sub_menu.addAction(f"{len(values) - 30} more: use the search box").setEnabled(False)

        menu.addSection("My library")
        choice_menu("rating", "Rating", (("5", "5 stars"), ("4", "4 stars or more"), ("3", "3 stars or more"), ("unrated", "Not rated")))
        choice_menu("status", "Progress", (*gm.STATUSES.items(), ("none", "No status")))
        choice_menu("played", "Played", (("played", "Played"), ("unplayed", "Unplayed")))
        choice_menu("source", "Source", self._gm_source_filter_options())
        choice_menu("installed", "Installed", (("yes", "Installed"), ("no", "Not installed yet")))
        missing = menu.addAction("Missing files")
        missing.setCheckable(True)
        missing.setChecked(bool(self._gm_filters.get("missing")))
        missing.triggered.connect(lambda _c=False: self._gm_set_filter("missing", True))

        menu.addSeparator()
        save = menu.addAction("Save as smart collection...")
        save.setEnabled(bool(self._gm_current_rules()))
        save.triggered.connect(lambda _c=False: self._gm_save_smart())
        clear = menu.addAction("Clear filters")
        clear.setEnabled(bool(self._gm_filters))
        clear.triggered.connect(lambda _c=False: self._gm_set_filter("", None))

    def _gm_fill_library_menu(self, menu: QMenu) -> None:
        """Tools: how the page looks and the things you do to the library, grouped by purpose."""
        menu.clear()
        menu.addSection("View")
        group = menu.addAction("Group game versions")
        group.setCheckable(True)
        group.setChecked(self._gm_group)
        group.triggered.connect(lambda _c=False: self._gm_set_group(not self._gm_group))
        as_list = menu.addAction("List view")
        as_list.setCheckable(True)
        as_list.setChecked(self._gm_view == "list")
        as_list.setToolTip("Rows with columns instead of posters. Click a heading to sort by it, again to turn it round.")
        as_list.triggered.connect(lambda _c=False: self._gm_set_view("grid" if self._gm_view == "list" else "list"))

        menu.addSection("Discover")
        menu.addAction("Random game", self._gm_random)
        menu.addAction("Playtime by platform...", self._gm_stats)
        if self._gm_sources_configured() or any(g.source for g in self.gm_store.games()):
            menu.addAction(f"Installed {self._gm_sources_noun()} games...", lambda: self._gm_uninstall_window())

        menu.addSection("Metadata and media")
        menu.addAction("Update LaunchBox database..." if lbdump.available() else "Download LaunchBox database...", self._gm_lb_database)
        menu.addAction("Fetch media...", lambda: self._gm_fetch_pictures())
        update = menu.addAction("Update platform logos", lambda: self._gm_fetch_logos([s for s, _n in self.gm_store.systems()], "all"))
        update.setEnabled(not self._gm_logo_busy and bool(self.gm_store.systems()))

        menu.addSection("Maintenance")
        menu.addAction("Library health...", self._gm_library_health)
        menu.addAction("Merged games...", self._gm_merged_games)
        menu.addAction("Stop checking dumps" if self._gm_dump_stop is not None else "Check dumps against my DATs", lambda: self._gm_check_dumps())
        menu.addAction("Rename files from my DATs...", self._gm_rename_from_dat)

        menu.addSection("Saves")
        menu.addAction("Back up all saves...", self._gm_backup_all)

    def _gm_set_filter(self, key: str, value) -> None:
        """Choose a filter value (choosing the one that is chosen lets it go); an empty key clears every filter."""
        if not key:
            self._gm_filters.clear()
        elif self._gm_filters.get(key) == value:
            del self._gm_filters[key]
        else:
            self._gm_filters[key] = value
        self._gm_leave_detail()
        self._gm_fill()

    def _gm_server_menu(self, menu: QMenu, g: gm.Game) -> None:
        """Server > Automatic / each server a not-yet-installed game is linked on: which one is asked first for this game."""
        if not (g.remote and not g.installed and g.remote_id):
            return
        hosts = ls_servers(g.remote_id)
        if len(hosts) < 2:
            return
        chosen = self.gm_store.setting(f"server_{g.id}", "")
        sub = menu.addMenu("Server")
        auto = sub.addAction("Automatic (my server order)")
        auto.setCheckable(True)
        auto.setChecked(not chosen or chosen not in hosts)
        auto.triggered.connect(lambda _c=False: self.gm_store.set_setting(f"server_{g.id}", ""))
        for host in hosts:
            act = sub.addAction(host)
            act.setCheckable(True)
            act.setChecked(host == chosen)
            act.triggered.connect(lambda _c=False, h=host: self.gm_store.set_setting(f"server_{g.id}", h))

    def _gm_merged_games(self) -> None:
        """The games the known-merges list joined (regional and alternative titles), with a button to split one off or put it back."""
        rows = km.review(self.gm_store.games())
        dlg = MergedGamesDialog(self, rows, self._gm_save_splits)
        dlg.exec()
        if dlg.touched:
            self._gm_fill()

    def _gm_save_splits(self) -> None:
        self.gm_store.set_setting("merge_off", json.dumps(km.off()))

    def _gm_set_group(self, on: bool) -> None:
        self._gm_group = on
        self.gm_store.set_setting("group", "1" if on else "0")
        self._gm_fill()

    def _gm_cell_size(self) -> QSize:
        cw, ch, _pw, _ph = cell_metrics(self._gm_zoom)
        return QSize(cw, ch)

    def _gm_sort_changed(self, _index: int = 0) -> None:
        self._gm_sort = str(self.gm_sort_box.currentData() or "name")
        self.gm_store.set_setting("sort", self._gm_sort)
        self._gm_fill()

    def _gm_zoom_changed(self, step: int) -> None:
        """The poster-size slider: every cell is resized, and the grid lays itself out again."""
        pct = ZOOM_STEPS[max(0, min(step, len(ZOOM_STEPS) - 1))]
        self._gm_zoom = pct / 100
        timer = getattr(self, "_gm_zoom_save", None)  # the slider moves often: save the size once it rests
        if timer is None:
            timer = self._gm_zoom_save = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(400)
            timer.timeout.connect(lambda: self.gm_store.set_setting("zoom", str(round(self._gm_zoom * 100))))
        timer.start()
        # Uniform cells share the delegate's size hint. Qt coalesces slider changes.
        self.gm_list.scheduleDelayedItemsLayout()
        self.gm_list.viewport().update()

    def _gm_load_view_settings(self) -> None:
        """Bring back the sort and poster size from the last run (without saving them again)."""
        key = self.gm_store.setting("sort", "name")
        self._gm_group = self.gm_store.setting("group", "1") != "0"
        try:  # the games the player split off their known group (knownmerges.py)
            km.set_off(json.loads(self.gm_store.setting("merge_off", "[]")))
        except (TypeError, ValueError):
            km.set_off(())
        self._gm_view = "list" if self.gm_store.setting("view") == "list" else "grid"
        col, _sep, way = self.gm_store.setting("list_sort", "name:asc").partition(":")
        self._gm_col = (col if col in gm.LIST_COLUMNS else "name", way == "desc")
        self._gm_sort = key if key in gm.SORTS else "name"
        self.gm_sort_box.blockSignals(True)
        self.gm_sort_box.setCurrentIndex(max(0, self.gm_sort_box.findData(self._gm_sort)))
        self.gm_sort_box.blockSignals(False)
        try:
            pct = int(self.gm_store.setting("zoom", "100"))
        except ValueError:
            pct = 100
        pct = pct if pct in ZOOM_STEPS else 100
        self._gm_zoom = pct / 100
        self.gm_zoom_slider.blockSignals(True)
        self.gm_zoom_slider.setValue(ZOOM_STEPS.index(pct))
        self.gm_zoom_slider.blockSignals(False)

    # ---- sources (RomM, and any other the player added) ---------------------------------------------------------------
    SOURCE_STALE = 6 * 3600  # a listing older than this is read again when the page opens or the timer fires

    def _gm_sources(self) -> list[src.Source]:
        """The sources that can be read right now (an address and, where the kind needs one, a sign-in)."""
        return [s for s in src.all_sources() if src.configured(s)]

    def _gm_sources_configured(self) -> bool:
        return bool(self._gm_sources())

    def _gm_sources_noun(self) -> str:
        """What the menus call the games that come from sources: 'RomM' when that is the only one, else 'source'."""
        names = {src.label(g.source) for g in self.gm_store.games() if g.source} | {s.name for s in self._gm_sources()}
        return next(iter(names)) if len(names) == 1 else "source"

    def _gm_source_folder(self, source: src.Source) -> Path:
        """Where a source's installed games go: the player's choice (Libraries window), else a folder of Distill's own."""
        return src.folder(source, rc.root())

    def _gm_source_of(self, g: gm.Game) -> src.Source | None:
        return src.find(g.source) if g.source else None

    def _gm_source_filter_options(self) -> tuple[tuple[str, str], ...]:
        have = src.all_sources()
        options = [(s.id, f"From {s.name}") for s in have] or [("romm", "From RomM")]
        if len(have) > 1:
            options.append(("remote", "From any source"))
        return (*options, ("local", "On this computer"))

    def _gm_source_filter_text(self, value: str) -> str:
        text = dict(self._gm_source_filter_options()).get(value, "")
        return text[:1].lower() + text[1:]

    def _gm_sources_sync(self, force: bool) -> None:
        """Read what each source has in the background and merge it into the library. On startup and now and then, only when a source's
        last read is old; `force` (the Scan button) always reads."""
        for source in self._gm_sources():
            self._gm_source_sync(source, force)

    def _gm_source_sync(self, source: src.Source, force: bool) -> None:
        if source.id in self._gm_sync_busy:
            return
        try:
            last = float(self.gm_store.setting(src.synced_setting(source), "0") or 0)
        except ValueError:
            last = 0.0
        if not force and time.time() - last < self.SOURCE_STALE:
            return
        self._gm_sync_busy.add(source.id)
        folder, q, stop, store = self._gm_source_folder(source), self.ui_q, self._gm_stop, self.gm_store
        self.gm_status.setText(f"Reading {source.name}...")

        def work() -> None:
            try:
                entries = src.fetch(source, folder, lambda t: q.put(("games_note", t)), stop)
                if stop.is_set():
                    q.put(("games_source", source.id, source.name, 0, 0, "", force))
                    return
                if not entries:  # reached and signed in, but nothing came back: say so rather than "nothing changed"
                    q.put(("games_source", source.id, source.name, 0, 0, f"{source.name} answered but lists no games.", force))
                    return
                added, removed = store.sync_remote(entries, src.root_key(source), source.id)
                store.set_setting(src.synced_setting(source), str(time.time()))
                q.put(("games_source", source.id, source.name, added, removed, "", force))
            except src.SourceError as exc:
                q.put(("games_source", source.id, source.name, 0, 0, str(exc), force))
            except Exception as exc:  # noqa: BLE001 - a server that misbehaves must not take the page down
                q.put(("games_source", source.id, source.name, 0, 0, f"{source.name} sync failed: {exc}", force))

        threading.Thread(target=work, daemon=True).start()

    def _gm_source_done(self, source_id: str, name: str, added: int, removed: int, error: str, manual: bool) -> None:
        self._gm_sync_busy.discard(source_id)
        if self._gm_source_listener is not None:
            self._gm_source_listener(source_id, name, added, removed, error, manual)
        if error:
            if manual:  # a quiet failure at startup (the server is off, say) isn't worth a message; a pressed Scan is
                self.gm_status.setText(error)
            return
        self._gm_reload()
        if manual or added or removed:
            bits = [f"{added} new" if added else "", f"{removed} gone" if removed else ""]
            self.gm_status.setText(f"{name}: " + (", ".join(b for b in bits if b) or "nothing changed") + ".")

    def _gm_sync_play_button(self, g: gm.Game) -> None:
        """The detail page's main button: Play, or for a game from a source that is not on this computer yet Install, and Installing (filling) while it comes in."""
        btn = self.gmd_play
        if g.id in self._gm_installs:
            btn.setText("Installing")
            btn.setEnabled(False)
            btn.setToolTip(f"Downloading from {src.label(g.source)}. It starts by itself when it is in.")
            if not self._gm_play_fill.isVisible():
                self._gm_play_fill.begin()
            self._gm_play_fill.progress(self._gm_installs[g.id])
            self._gm_sync_overlay(g)
            return
        self._gm_play_fill.finish()
        self.gmd_overlay.finish()
        if g.remote and not g.installed:
            btn.setText("Install")
            btn.setEnabled(True)
            where = src.label(g.source)
            btn.setToolTip(f"Download {fmt_size(g.size)} from {where}, then start it." if g.size else f"Download it from {where}, then start it.")
        else:
            btn.setText("Play")
            btn.setToolTip("")

    def _gm_sync_overlay(self, g: gm.Game) -> None:
        """The disc or cartridge over the page while this game comes in: started if it is not showing yet (the page was opened mid-download, say),
        then brought up to date."""
        ov = self.gmd_overlay
        if not ov.active:
            kind, pix = self.gmd_stage.media_source()  # the game's own picture when the page found one, else a plain disc or cartridge
            ov.begin(g.name, kind or mm.media_kind(g.system) or "disc", pix)
        self._gm_overlay_progress(g)

    def _gm_overlay_progress(self, g: gm.Game) -> None:
        frac = self._gm_installs.get(g.id, 0.0)
        if g.remote_files > 1 and frac >= 0.999:  # a zip of several files: all of it is in, and now it is being unpacked
            self.gmd_overlay.unpacking(lmath.status_text(1.0, True))
        else:
            self.gmd_overlay.progress(frac, lmath.status_text(frac, False, src.label(g.source)))

    def _gm_install(self, gid: str) -> None:
        """Download a game from its source on a worker thread (the button fills as it comes in), then start it with the emulator the page is set to."""
        g = self.gm_store.get(gid)
        if g is None or not g.remote or gid in self._gm_installs:
            return
        source = self._gm_source_of(g)
        if source is None or not src.configured(source):
            self._toast(f"{src.label(g.source)} isn't set up any more. Add it again (Games > Libraries > Add source) and install the game once more.", "warn", 6000)
            return
        stop = threading.Event()
        self._gm_installs[gid], self._gm_install_stop[gid] = 0.0, stop
        self._gm_installing_changed(g)
        q, dest = self.ui_q, Path(g.path)

        def work() -> None:
            def progress(done: int, total: int) -> None:
                q.put(("games_install", gid, "progress", done / total if total > 0 else 0.0))

            try:
                path = src.download(source, g, dest, progress, stop)
            except src.SourceError as exc:
                q.put(("games_install", gid, "error", str(exc)))
                return
            except Exception as exc:  # noqa: BLE001
                q.put(("games_install", gid, "error", f"The install failed: {exc}"))
                return
            q.put(("games_install", gid, "done", str(path)))

        threading.Thread(target=work, daemon=True).start()

    def _gm_uninstall_window(self, only: list[str] | None = None) -> None:
        """The installed games that came from a source, with the room they take, to uninstall one or several (a game's files go; it stays in
        the library). `only` limits the list to those games (from a right-click) and ticks them."""
        games = [g for g in self.gm_store.games() if g.source and g.installed and g.id not in self._gm_installs]

        def root_of(g: gm.Game) -> Path:  # a game is only ever deleted from inside the folder its own source installs into
            source = self._gm_source_of(g)
            return self._gm_source_folder(source) if source is not None else rc.root() / src.safe_folder(src.label(g.source))

        dlg = InstalledRommDialog(self, games, root_of, self._gm_sources_noun(), self._gm_pixmap, self._gm_uninstalled)
        if only:
            dlg.preselect(set(only))
        dlg.exec()

    def _gm_uninstalled(self, ids: list[str]) -> None:
        """Games were uninstalled: they are listed as not installed now, and a page that is open offers Install again."""
        self._gm_selected.difference_update(ids)
        self._gm_reload()
        if self._gm_current in ids and (g := self._gm_game()) is not None:
            self._gm_check_playable(g)
            self._gm_refresh_buttons()
            self._gm_sync_play_button(g)

    def _gm_cancel_install(self, gid: str) -> None:
        if (stop := self._gm_install_stop.get(gid)) is not None:
            stop.set()

    def _gm_installing_changed(self, g: gm.Game | None) -> None:
        self.gm_list.viewport().update()
        if g is not None and self._gm_current == g.id:
            self._gm_sync_play_button(g)

    def _gm_install_event(self, gid: str, kind: str, payload) -> None:
        g = self.gm_store.get(gid)
        if kind == "progress":
            if gid in self._gm_installs:
                self._gm_installs[gid] = max(self._gm_installs[gid], float(payload))
                self.gm_list.viewport().update()
                if self._gm_current == gid and g is not None:
                    self._gm_play_fill.progress(self._gm_installs[gid])
                    if self.gmd_overlay.active:
                        self._gm_overlay_progress(g)
                    self.gmd_msg.setText(f"Installing from {src.label(g.source)}: {int(self._gm_installs[gid] * 100)}%")
                if gid in self._gm_no_launch:
                    self._rc_game_progress(gid)
            return
        self._gm_installs.pop(gid, None)
        self._gm_install_stop.pop(gid, None)
        self._gm_installing_changed(g)
        if g is None:
            return
        if kind == "error":
            msg = "Install cancelled." if payload == "Cancelled." else str(payload)
            (self.gmd_msg if self._gm_current == gid else self.gm_status).setText(msg)
            if gid in self._gm_no_launch:
                self._rc_game_installed(gid, msg)
            return
        self._gm_reload()  # the game is installed now: it is no longer greyed as 'not here', and the page can offer Play
        fresh = self.gm_store.get(gid) or g
        self._gm_check_dumps([gid], quiet=True)  # is what came down a known good dump? (only when there is a DAT folder; says nothing otherwise)
        if self._gm_current == gid:
            self._gm_check_playable(fresh)
            self._gm_refresh_buttons()
        if gid in self._gm_no_launch:  # a PC Recomps project needs it: it is in, and is left alone
            self.gm_status.setText(f"Downloaded {fresh.name} for a PC recomp.")
            self._rc_game_installed(gid, "")
            return
        # the file is on disk: hand it straight to the emulator, as a press of Play would
        try:
            label = self._gm_launch(fresh, fresh.emulator or "")
        except gm.GameError as exc:
            (self.gmd_msg if self._gm_current == gid else self.gm_status).setText(f"Installed {fresh.name}, but it didn't start: {exc}")
            return
        (self.gmd_msg if self._gm_current == gid else self.gm_status).setText(f"Installed {fresh.name} and started it with {label}.")

    # ---- list view -----------------------------------------------------------------------------------------------
    def _gm_show_view(self, empty: bool = False) -> None:
        """Show the posters or the list (whichever is chosen), and turn off what the list has no use for."""
        listing = self._gm_view == "list"
        self.gm_list.setVisible(not empty and not listing)
        self.gm_table.setVisible(not empty and listing)
        self.gm_sort_box.setEnabled(not listing)  # the list is sorted by its headings
        self.gm_zoom_slider.setEnabled(not listing)

    def _gm_set_view(self, view: str) -> None:
        self._gm_view = view
        self.gm_store.set_setting("view", view)
        self._gm_leave_detail()
        self._gm_fill()

    def _gm_row_id(self, row: int) -> str:
        rows = self.gm_table.model().rows
        return rows[row] if 0 <= row < len(rows) else ""

    @staticmethod
    def _gm_replace_rows(view, rows):
        bar = view.verticalScrollBar()
        offset = bar.value()
        model = view.model()
        current = view.currentIndex()
        gid, column = current.data(ID_ROLE), current.column()
        model.replace(rows)
        if gid in model.by_id:
            view.selectionModel().setCurrentIndex(model.index(model.by_id[gid], column), QItemSelectionModel.SelectionFlag.NoUpdate)
        if offset:
            view.doItemsLayout()
            bar.setValue(offset)

    def _gm_fill_table(self, shown: list[gm.Game]) -> None:
        col, descending = self._gm_col
        table = self.gm_table
        with QSignalBlocker(table.selectionModel()):
            self._gm_replace_rows(table, gm.sort_by_column(shown, col, descending))
            self._gm_sync_table_selection()
        table.horizontalHeader().setSortIndicator(table.model().keys.index(col),
                                                  Qt.SortOrder.DescendingOrder if descending else Qt.SortOrder.AscendingOrder)

    def _gm_dim_missing(self) -> None:
        if self._gm_view == "list":
            self.gm_table.viewport().update()

    def _gm_column_clicked(self, index: int) -> None:
        """A heading was clicked: sort by it (the way it starts is the natural one for it); clicking the same one again turns it round."""
        key = list(gm.LIST_COLUMNS)[index]
        col, descending = self._gm_col
        self._gm_col = (key, not descending) if key == col else (key, gm.LIST_COLUMNS[key][1] == "desc")
        self.gm_store.set_setting("list_sort", f"{self._gm_col[0]}:{'desc' if self._gm_col[1] else 'asc'}")
        self._gm_fill()

    def _gm_table_selected(self) -> None:
        """Rows picked in the list are the page's selection, so the bar and its actions work as they do for posters."""
        self._gm_selected = {self._gm_row_id(i.row()) for i in self.gm_table.selectionModel().selectedRows()} - {""}
        self._gm_selection_changed()

    def _gm_sync_table_selection(self) -> None:
        """Make the list's highlighted rows match `_gm_selected` (it was changed from the bar or a menu)."""
        if self._gm_view != "list":
            return
        model = self.gm_table.model()
        selection = self.gm_table.selectionModel()
        picked = sorted(model.by_id[gid] for gid in self._gm_selected if gid in model.by_id)
        ranges = QItemSelection()
        first = 0
        for i, row in enumerate(picked):
            if i + 1 == len(picked) or picked[i + 1] != row + 1:
                ranges.select(model.index(picked[first], 0), model.index(row, model.columnCount() - 1))
                first = i + 1
        with QSignalBlocker(selection):
            selection.select(ranges, QItemSelectionModel.SelectionFlag.ClearAndSelect)

    def _gm_table_context(self, pos) -> None:
        index = self.gm_table.indexAt(pos)
        if not index.isValid():
            return
        gid = index.data(ID_ROLE)
        if gid and gid not in self._gm_selected:  # right-clicking a row outside the selection is about that row alone
            self._gm_selected = {gid}
            self._gm_sync_table_selection()
            self._gm_selection_changed()
        if gid:
            self._gm_context_menu(gid, self.gm_table.viewport().mapToGlobal(pos))

    # ---- random game, DAT check, playtime ----------------------------------------------------------------------
    def _gm_random(self) -> None:
        """Open a game picked at random from the ones showing (the platform, collection, pill, search and filters all narrow the choice)."""
        shown = [self._gm_by_id[i] for i in self._gm_shown_ids() if i in self._gm_by_id]
        g = gm.pick_random(shown, self._gm_random_last)
        if g is None:
            self.gm_status.setText("No game to pick from.")
            return
        self._gm_random_last = g.id
        self._gm_show_detail(g.id)

    def _gm_stats(self) -> None:
        """Time played on each platform, over the whole library."""
        StatsDialog(self, gm.playtime_by_platform(self.gm_store.games())).exec()

    def _gm_saves(self) -> None:
        """This game's save backups (RetroArch's saves; a game played with an emulator of its own has none Distill knows of)."""
        g = self._gm_game()
        if g is None:
            return
        setup = self._gm_retro()
        SavesDialog(self, g, setup if setup is not None and self._gm_effective(g) == gm.RETROARCH else None).exec()

    def _gm_backup_all(self) -> None:
        """Back up the saves of every game played with RetroArch, in one go (before updating RetroArch or its cores, say)."""
        setup = self._gm_retro()
        if setup is None:
            self._toast("RetroArch isn't set up, so there are no saves Distill knows of.", "warn", 5000)
            return
        plays: dict[str, bool] = {}  # (a platform's emulator is worked out once, not for every game)

        def retro(g: gm.Game) -> bool:
            if g.emulator:
                return gm.parse_choice(g.emulator)[0] == gm.RETROARCH
            if g.system not in plays:
                plays[g.system] = self._gm_emu_options(g.system).effective("") == gm.RETROARCH
            return plays[g.system]

        games = [g for g in self.gm_store.games() if retro(g)]
        if not games:
            self._toast("No games are played with RetroArch.", "info", 5000)
            return
        BackupAllDialog(self, setup, games).exec()

    # ---- dump status: is each game's file a known good dump (against the DAT folder chosen in Libraries) ------------
    def _gm_dat_folder(self) -> str:
        return self.gm_store.setting("dat_folder")

    def _gm_check_dumps(self, ids: list[str] | None = None, quiet: bool = False, force: bool = False) -> None:
        """Hash the library's files (or just these games') against the DATs in the DAT folder and keep the answers: a badge on the poster and a line
        on the game's page. One check at a time: asking while one runs stops it. `quiet` is the automatic check after an install: no messages, and a
        check already running is left alone."""
        if self._gm_dump_stop is not None:
            if not quiet:
                self._gm_dump_stop.set()
                self.gm_status.setText("Stopping the dump check...")
            return
        folder = self._gm_dat_folder()
        if not folder or not datlibrary.scan(folder):
            if not quiet:
                self._toast("Choose the folder with your DAT files first: Games > Libraries > Dump check.", "warn", 6000)
            return
        games = [g for i in ids if (g := self.gm_store.get(i)) is not None] if ids else self.gm_store.games()
        if not games:
            return
        stop = threading.Event()
        self._gm_dump_stop = stop
        store, q = self.gm_store, self.ui_q
        if not quiet:
            self.gm_status.setText("Checking dumps against your DATs...")

        def work() -> None:
            try:
                out = dumpstatus.check_library(store, games, folder, stop, lambda t: q.put(("games_dump", "note", t, quiet)), force,
                                               saved=lambda done: q.put(("games_dump", "saved", done, quiet)))
                q.put(("games_dump", "done", out, quiet))
            except Exception as exc:  # noqa: BLE001 - said on the page, never lost on the thread
                q.put(("games_dump", "error", str(exc), quiet))

        threading.Thread(target=work, daemon=True).start()

    def _gm_dump_event(self, kind: str, payload, quiet: bool) -> None:
        if kind == "note":
            if not quiet:
                self.gm_status.setText(payload)
        elif kind == "saved":  # a batch is kept: its badges can show now
            self._gm_dumps.update(self.gm_store.dump_statuses(payload))
            self.gm_list.viewport().update()
            if self._gm_current in payload and (g := self._gm_game()) is not None:
                self._gm_apply_facts(g, self._gm_details.get(g.id))
        else:  # done / error
            self._gm_dump_stop = None
            if quiet:
                return
            if kind == "error":
                self.gm_status.setText(f"The dump check failed: {payload}")
            else:
                self.gm_status.setText("")
                self._toast("Dump check: " + payload.text(), "info", 9000)

    # ---- renaming files to the DAT's name ----------------------------------------------------------------------
    def _gm_rename_from_dat(self) -> None:
        """The review window: files that are a known dump under another name (ticked), and on request name-alike matches (not ticked). The game keeps
        everything the player did with it (gamerename.py); the last rename can be undone."""
        if self._gm_renaming:
            return
        if self._gm_current:
            self._toast("Go back to the library first, then rename.", "info", 4000)
            return
        folder = self._gm_dat_folder()
        if not folder or not datlibrary.scan(folder):
            self._toast("Choose the folder with your DAT files first: Games > Libraries > Dump check.", "warn", 6000)
            return
        if not self._gm_dumps and not gamerename.undo_count():
            self._toast("Check the dumps first (Games menu > Check dumps against my DATs); the names come from that.", "warn", 6000)
            return
        games = self.gm_store.games()
        planned = gamerename.plan_exact(games, self._gm_dumps)
        unknown = any(v and v[0] == dumpstatus.UNKNOWN for v in self._gm_dumps.values())
        find = (lambda stop, note: datname.plan_possible(games, self._gm_dumps, folder, stop, note)) if unknown else None
        dlg = RenameFromDatDialog(self, planned, gamerename.undo_count(), find)
        dlg.exec()
        if dlg.undo_requested:
            self._gm_rename_run(None)
        elif dlg.selected:
            self._gm_rename_run(dlg.selected)

    def _gm_rename_run(self, proposals: list | None) -> None:
        """Do the renames (or, with None, undo the last batch) on a thread. RetroArch's saves and states for these games are backed up first and are
        renamed along with the file."""
        self._gm_renaming = True
        store, q = self.gm_store, self.ui_q
        media = getattr(self, "media_store", None)
        setup = self._gm_retro()
        by_id = {g.id: g for g in store.games()}
        self.gm_status.setText("Putting the last rename back..." if proposals is None else f"Renaming {len(proposals)} file{'s' if len(proposals) != 1 else ''}...")

        def saves_for(p) -> list[Path]:
            game = by_id.get(p.game_id)
            if setup is None or game is None:
                return []
            try:
                return [s.path for s in savebackup.find_saves(setup, game)]
            except Exception:  # noqa: BLE001 - saves that can't be listed are simply not moved
                return []

        def work() -> None:
            try:
                if proposals is None:
                    out = gamerename.undo_last(store, media)
                else:
                    if setup is not None:
                        for p in proposals:
                            if (game := by_id.get(p.game_id)) is not None:
                                try:
                                    savebackup.backup_game(setup, game, "before renaming the file")
                                except Exception:  # noqa: BLE001 - a backup that fails must not stop the rename of the others
                                    pass
                    out = gamerename.apply(proposals, store, saves_for, media, on_step=lambda n, total, name: q.put(("games_dump", "note", f"Renaming {n} of {total}: {name}", False)))
                q.put(("games_rename", out, proposals is None))
            except Exception as exc:  # noqa: BLE001
                q.put(("games_rename", exc, proposals is None))

        threading.Thread(target=work, daemon=True).start()

    def _gm_rename_done(self, out, was_undo: bool) -> None:
        self._gm_renaming = False
        self.gm_status.setText("")
        self._gm_reload()  # the renamed games have new ids: the grid, the rail and the dump badges are read again
        if isinstance(out, Exception):
            msgbox.warning(self, "Rename files", f"It stopped: {out}")
            return
        n = out.count
        head = f"Put {n} file{'s' if n != 1 else ''} back." if was_undo else f"Renamed {n} file{'s' if n != 1 else ''}. The same window can undo it."
        problems = [f"{title}: {why}" for title, why in out.failed] + list(getattr(out, "side_skipped", []))
        if problems:
            msgbox.information(self, "Rename files", head + "\n\nNot done:\n" + "\n".join(problems[:12]) + (f"\n...and {len(problems) - 12} more" if len(problems) > 12 else ""))
        else:
            self._toast(head, "info", 7000)

    def _gm_library_health(self) -> None:
        """A check-up of the library: lost files, games stored twice, games with no platform, cover or details, pictures lacking. Each problem
        can select the games it is about, so the tools bar deals with them."""
        games = self.gm_store.games()
        if not games:
            self._toast("Add some games first.", "warn", 4000)
            return
        missing = set(self._gm_missing) or gm.missing_ids(games)
        lacking = len(ms.build_jobs([(self._gm_group_of.get(g.id, g.id), g.name, g.system) for g in games], [k for k in ms.KINDS if k != "cover"]))
        dumps = self._gm_dumps if self._gm_dat_folder() else {}  # (only when the player has a DAT folder and has checked against it)
        nameable = [p.game_id for p in gamerename.plan_exact(games, dumps).proposals] if dumps else []
        issues = lh.check(games, missing, lambda g: gm.cover_path(g) is not None, lacking, nameable=nameable, dumps=dumps)
        dlg = LibraryHealthDialog(self, issues, len(games))
        dlg.exec()
        if dlg.choice is None:
            return
        action, ids = dlg.choice
        if action == "fetch":
            self._gm_fetch_pictures()
        elif action == "rename":
            self._gm_rename_from_dat()
        else:
            self._gm_select_ids(ids)

    def _gm_select_ids(self, ids: list[str]) -> None:
        """Select these games (the tools bar then comes up for them), and say so."""
        if self._gm_filters:
            self._gm_set_filter("", None)  # (a filter could be hiding some of them)
        self._gm_selected = {i for i in ids if i in self._gm_by_id}
        self.gm_list.viewport().update()
        self._gm_sync_table_selection()
        self._gm_selection_changed()
        self._toast(f"{len(self._gm_selected)} game{'s' if len(self._gm_selected) != 1 else ''} selected. Use the bar below to deal with them.", "info", 6000)

    def _gm_fetch_pictures(self, ids: list[str] | None = None) -> None:
        """The Fetch media wizard: choose platforms and what to collect (details, covers, backgrounds, discs, screenshots, EmuMovies
        videos), then it runs in the background and the bar along the bottom shows how it is going. The run belongs to this page, so closing
        the wizard leaves it going; opened again while it runs, the wizard shows its progress with Pause and Stop. `ids` are the games chosen."""
        games = {g.id: g for g in self.gm_store.games()}
        everything = [(self._gm_group_of.get(g.id, g.id), g.name, g.system, g.id) for g in games.values()]
        if not everything:
            self._toast("Add some games first.", "warn", 4000)
            return
        selected = [(self._gm_group_of.get(g.id, g.id), g.name, g.system, g.id) for g in self._gm_tool_games(ids)] if ids else None
        sgdb, store = self.rc_store.sgdb_key(), self.gm_store

        def needs(gid: str, retry: bool) -> bool:  # (the covers are the grid's own: a cover the player removed is not looked for)
            g = games.get(gid)
            return g is not None and gm.cover_path(g) is None and (retry or not rc.cover_settled(gm.shim(g), sgdb))

        def fetch(gid: str, retry: bool) -> bool:  # (on a worker thread: the Game objects were taken beforehand)
            found = gm.fetch_cover(games[gid], sgdb, retry)
            if found is not None:
                with self._gm_job_lock:
                    self._gm_job_found.append(gid)  # the grid is told in batches (_gm_job_flush), not once per cover
            return found is not None

        def details_needs(gid: str, retry: bool) -> bool:
            g = games.get(gid)
            return g is not None and (lbm.needs_match(g) or (retry and g.lb_match == lbm.NONE))

        def details_fetch(gid: str, retry: bool) -> bool:
            g = games[gid]
            lbm.ensure_match(g, store, force=retry and g.lb_match == lbm.NONE)  # links it to its LaunchBox entry and fills what is empty
            try:
                gm.launchbox_details(g, self.rc_store)  # (the description, kept for when the game is opened)
            except Exception:  # noqa: BLE001 - the link is what counts
                pass
            return g.lb_match in (lbm.AUTO, lbm.CONFIRMED)

        def video_meta(gid: str) -> tuple[str, str]:
            g = games.get(gid)
            return (g.region, Path(g.path).stem) if g is not None else ("", "")

        def cover_store(gid: str, data: bytes) -> bool:  # (a cover out of an EmuMovies art set: never over one the player chose or removed, or one already there)
            g = games.get(gid)
            if g is None or gm.cover_path(g) is not None or rc.cover_source(gm.shim(g)) in (rc.CUSTOM_SRC, rc.REMOVED_SRC):
                return False
            try:
                rc.set_cover(gid, data, source="emumovies")
            except rc.RecompError:
                return False
            with self._gm_job_lock:
                self._gm_job_found.append(gid)
            return True

        hooks = ms.CoverHooks(needs, fetch, details_needs, details_fetch, video_meta, cover_store)

        def start(jobs, sgdb_key: str, retry: bool, quality: str | None, use_sets: bool, keep_sets: bool,
                  replace: bool = False) -> fetchjob.FetchJob:
            job = fetchjob.FetchJob(jobs, sgdb_key, retry, hooks, quality=quality, use_sets=use_sets, keep_sets=keep_sets, replace=replace,
                                    on_done=lambda tally, stopped: self.ui_q.put(("games_job_done", tally.found.get("details", 0), tally.total_found(),
                                                                                                  ms.summary(tally, stopped), stopped)))
            self._gm_job = job
            job.start()
            return job

        dlg = FetchWizard(self, everything, selected, hooks, sgdb, self._gm_job, start, store=store)
        dlg.exec()
        if dlg.started:  # (the wizard closed itself on Start: the page is free, and the bar along the bottom follows the run)
            self._toast("Fetching in the background. The bar along the bottom shows how it is going; click it for Pause and Stop.", "info", 7000)
        if dlg.found_any and self._gm_current and (cur := self._gm_game()) is not None:
            self._gm_load_media(cur)  # the page that is open picks up what was just fetched

    def _gm_job_flush(self) -> None:
        """Covers a wizard run has found since the last look: their cards read them from disk the next time they are drawn (the bar's tick
        calls this a few times a second; the old way queued one event, and one picture decode, per cover)."""
        with self._gm_job_lock:
            gids, self._gm_job_found = self._gm_job_found, []
        if not gids:
            return
        for gid in gids:
            self._gm_art_tried.discard(gid)
            self._gm_art_pending.discard(gid)
            self._gm_disk_checked.pop(gid, None)
        if self.gm_list.isVisible():
            self.gm_list.viewport().update()

    def _gm_verify(self, ids: list[str]) -> None:
        """Check the files of these games against a DAT the player picks (No-Intro, Redump, TOSEC) and say what matches."""
        if self._gm_verifying:
            self._toast("A DAT check is already running.", "warn", 4000)
            return
        games = self._gm_tool_games(ids)
        if not games:
            return
        path, _filter = QFileDialog.getOpenFileName(self, "Choose DAT file", "", "DAT files (*.dat *.xml);;All files (*)")
        if not path:
            return
        from .. import datverify  # noqa: PLC0415
        try:
            dat = datverify.load_dat(Path(path))
        except Exception as exc:  # noqa: BLE001 - a DAT that cannot be read is said in words
            msgbox.warning(self, "DAT check", f"Couldn't read that DAT file.\n\n{exc}")
            return
        self._gm_verifying = True
        self.gm_status.setText(f"Checking {len(games)} game{'s' if len(games) != 1 else ''} against {dat.name or Path(path).name}...")
        q, stop, names = self.ui_q, threading.Event(), {g.id: g.name for g in games}

        def work() -> None:
            try:
                result = gm.verify_games(games, dat, stop, lambda text: q.put(("games_verify_note", text)))
                q.put(("games_verify", result, names, dat.name or Path(path).name))
            except Exception as exc:  # noqa: BLE001
                q.put(("games_verify", exc, names, ""))

        threading.Thread(target=work, daemon=True).start()

    def _gm_verify_done(self, result, names: dict[str, str], dat_name: str) -> None:
        self._gm_verifying = False
        if isinstance(result, Exception):
            self.gm_status.setText("")
            msgbox.warning(self, "DAT check", f"The check stopped: {result}")
            return
        self.gm_status.setText(f"{dat_name}: {result.summary()}")
        lines = []
        for title, ids in (("Differ from the DAT (bad dump, patch or hack)", result.bad), ("Not in the DAT", result.unknown), ("Couldn't be read", result.unreadable)):
            if ids:
                lines.append(f"{title}:\n" + "\n".join(f"  {names.get(i, i)}" for i in ids[:12]) + (f"\n  ...and {len(ids) - 12} more" if len(ids) > 12 else ""))
        if result.skipped:
            lines.append(f"{len(result.skipped)} playlist or cue sheet file(s) were skipped: their tracks are checked by Library report.")
        msgbox.information(self, "DAT check", f"{dat_name}\n{result.summary()}" + ("\n\n" + "\n\n".join(lines) if lines else ""))

    def _gm_context(self, pos) -> None:
        """Right-click on a poster: what can be done with that game (or with all the selected games, when it is one of them)."""
        item = self.gm_list.indexAt(pos)
        if item.isValid():
            self._gm_context_menu(str(item.data(ID_ROLE)), self.gm_list.viewport().mapToGlobal(pos))

    def _gm_context_menu(self, gid: str, where) -> None:
        g = self.gm_store.get(gid)
        if g is None:
            return
        many = gid in self._gm_selected and len(self._gm_selected) > 1
        ids = list(self._gm_selected) if many else [gid]
        games = [x for x in (self.gm_store.get(i) for i in ids) if x is not None]
        menu = QMenu(self)
        if not many:
            if gm.resume_state(g, g.emulator or "", self._gm_retro(), self.gm_store.default_for(g.system), self._gm_emus(g.system)) is not None:
                menu.addAction("Continue", lambda: self._gm_quick_play(gid, resume=True))
            if gid in self._gm_installs:
                menu.addAction("Cancel install", lambda: self._gm_cancel_install(gid))
            elif g.remote and not g.installed:
                menu.addAction("Install", lambda: self._gm_install(gid))
            else:
                menu.addAction("Play", lambda: self._gm_quick_play(gid))
                menu.addAction(icons.icon("music", T.fg, 16), "Soundtrack", lambda: self._gm_soundtrack(gid))
            menu.addAction("Open details", lambda: self._gm_show_detail(gid))
            self._gm_server_menu(menu, g)
            menu.addSeparator()
        menu.addAction("Deselect" if gid in self._gm_selected else "Select", lambda: self._gm_toggle_select(gid))
        menu.addAction("Remove from favourites" if all(x.favorite for x in games) else "Add to favourites", lambda: self._gm_bulk_favorite(ids))
        self._gm_fill_collection_menu(menu.addMenu("Add to collection"), ids)
        self._gm_fill_platform_menu(menu.addMenu("Add to platform"), ids)
        self._gm_fill_details_menu(menu.addMenu("Set details"), ids)
        menu.addAction("Get info from LaunchBox", lambda: self._gm_bulk_match(ids))
        self._gm_tools_menu(menu.addMenu("Tools"), ids)
        menu.addAction(f"{g.system} setup...", lambda: self._gm_platform_setup(g.system))
        if not many:
            menu.addAction("Edit...", lambda: self._gm_edit(gid))
            menu.addAction("Show in folder", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(g.path).parent))))
        menu.addSeparator()
        if any(x.source and x.installed and x.id not in self._gm_installs for x in games):
            menu.addAction("Uninstall..." if not many else f"Uninstall installed {self._gm_sources_noun()} games...", lambda: self._gm_uninstall_window([x.id for x in games]))
        menu.addAction("Remove from library" if not many else f"Remove {len(ids)} games from library", lambda: self._gm_bulk_remove(ids))
        menu.exec(where)

    # ---- Distill's other tools, from the games ------------------------------------------------------------------
    def _gm_tools_menu(self, menu: QMenu, ids: list[str]) -> None:
        """Tools > convert (only when there is a tool for these files), fix names and discs, find the soundtrack."""
        games = [g for g in (self.gm_store.get(i) for i in self._gm_expand(ids)) if g is not None]
        files = gm.tool_files(games)
        try:
            target = route_drop(files) if files else None
        except OSError:  # a file that can't be read just has no tool offered
            target = None
        if target is not None and (target.page in self.tabs or target.page == "switch"):
            menu.addAction(f"Convert with {PAGE_INFO[target.page][0]}...", lambda: self._gm_tool_convert(ids))
        menu.addAction("Fix names and discs...", lambda: self._gm_tool_fix(ids))
        menu.addAction("Find soundtrack...", lambda: self._gm_tool_sound(ids))
        menu.addAction("Fetch media...", lambda: self._gm_fetch_pictures(ids))
        menu.addAction("Add tag...", lambda: self._gm_bulk_tag(ids))
        menu.addAction("Remove tag...", lambda: self._gm_bulk_tag(ids, remove=True))
        menu.addAction("Verify against DAT...", lambda: self._gm_verify(ids))

    def _gm_bulk_tag(self, ids: list[str], remove: bool = False) -> None:
        """Put a tag on every selected game, or take one off."""
        games = self._gm_tool_games(ids)
        if not games:
            return
        if remove:
            have = sorted({t for g in games for t in gm.split_tags(g.tags)}, key=str.casefold)
            if not have:
                self._toast("None of these games has a tag.", "info", 4000)
                return
            tag, ok = msgbox.get_item(self, "Remove tag", f"Take which tag off {len(games)} game{'s' if len(games) != 1 else ''}?", have)
            changed = self.gm_store.tag_many([g.id for g in games], remove=tag) if ok and tag else 0
        else:
            tag, ok = msgbox.get_text(self, "Add tag", f"Tag for {len(games)} game{'s' if len(games) != 1 else ''} (several can be separated by commas):")
            changed = self.gm_store.tag_many([g.id for g in games], add=tag) if ok and tag.strip() else 0
        if changed:
            self._gm_reload()
            self._toast(f"{'Took the tag off' if remove else 'Tagged'} {changed} game{'s' if changed != 1 else ''}.", "info", 4000)

    def _gm_tool_games(self, ids: list[str]) -> list[gm.Game]:
        return [g for g in (self.gm_store.get(i) for i in self._gm_expand(ids)) if g is not None]

    def _gm_tool_busy(self) -> bool:
        if getattr(self, "is_processing", False) or getattr(self, "org_busy", False):
            self._toast("A run is in progress: try again when it has finished.", "warn", 5000)
            return True
        return False

    def _gm_tool_convert(self, ids: list[str]) -> None:
        """Open the conversion page that suits these games with their files already chosen (the same routing as dropping them on the window)."""
        files = gm.tool_files(self._gm_tool_games(ids))
        if files and not self._gm_tool_busy() and not self._route_drop(files):
            self._toast("Distill has no tool for those files, or they are in different folders.", "warn", 6000)

    def _gm_tool_fix(self, ids: list[str]) -> None:
        """Open Fix Names & Discs on the folder these games are in."""
        games = self._gm_tool_games(ids)
        folder = gm.common_folder(games)
        if folder is None:
            self._toast("Those games are on different drives: pick them from one place.", "warn", 6000)
            return
        if self._gm_tool_busy():
            return
        label = games[0].name if len(games) == 1 else f"{len(games)} games"
        self._org_drop(DropTarget("fix", folder, (), label, "from your Games library"))

    def _gm_soundtrack(self, gid: str | None) -> None:
        """The Soundtrack button: open the album chosen for this game, or search for its soundtrack with its platform and
        year to rank the albums."""
        g = self.gm_store.get(gid) if gid else None
        if g is None:
            return
        self._show_page("sound")
        chosen = self.media_store.game_album(g.id)
        if chosen is not None:
            self._st_game_ctx = (g.id, g.name, g.system, g.year)
            self._st_open_album(chosen, keep_ctx=True)
            self.st_status.setText(f"{g.name}: the soundtrack you chose. Use the album's menu to pick another.")
            return
        if self.st_search_btn.isEnabled():
            self._st_search_game(g.id, g.name, g.system, g.year)
        else:
            self._toast("A soundtrack search is already running. Try again when it has finished.", "warn", 6000)

    def _gm_tool_sound(self, ids: list[str]) -> None:
        """Put the games' names in Distill Resonance and search."""
        games = self._gm_tool_games(ids)
        names = gm.soundtrack_names(games)
        if not names:
            return
        if len(games) == 1:  # one game: the Soundtrack button's path (remembered album, platform and year aware)
            self._gm_soundtrack(games[0].id)
            return
        self.st_search.setText(names[0])  # Resonance searches one name at a time
        self._show_page("sound")
        if len(names) > 1:
            self._toast(f"Searching for {names[0]}. Search the other {len(names) - 1} one at a time.", "info", 6000)
        if self.st_search_btn.isEnabled():
            self._st_search()
        else:
            self._toast("A soundtrack search is already running. Press Search when it has finished.", "warn", 6000)

    def _gm_quick_play(self, gid: str, resume: bool = False) -> None:
        """Start a game straight from the grid with the emulator it is set to (or the platform's default), from its save state with `resume`."""
        g = self.gm_store.get(gid)
        if g is None:
            return
        if g.remote and not g.installed:  # a game on RomM is installed first, and starts when it is in
            self._gm_install(gid)
            return
        try:
            label = self._gm_launch(g, g.emulator or "", resume=resume)
        except gm.GameError as exc:
            self.gm_status.setText(str(exc))
            return
        self.gm_status.setText(f"{'Continuing' if resume else 'Started'} {g.name} with {label}.")

    # ---- selecting games --------------------------------------------------------------------------------------
    def _gm_toggle_select(self, gid: str) -> None:
        if gid in self._gm_selected:
            self._gm_selected.discard(gid)
        elif gid in self._gm_by_id:
            self._gm_selected.add(gid)
        self.gm_list.viewport().update()
        self._gm_sync_table_selection()
        self._gm_selection_changed()

    def _gm_shown_ids(self) -> list[str]:
        """The ids of the games showing, in the order they are shown (posters or rows)."""
        return list((self.gm_table if self._gm_view == "list" else self.gm_list).model().rows)

    def _gm_select_all(self) -> None:
        self._gm_selected = set(self._gm_shown_ids())
        self.gm_list.viewport().update()
        self._gm_sync_table_selection()
        self._gm_selection_changed()

    def _gm_clear_selection(self) -> None:
        self._gm_selected.clear()
        self.gm_list.viewport().update()
        self._gm_sync_table_selection()
        self._gm_selection_changed()

    def _gm_selection_changed(self) -> None:
        """The bar slides up while anything is selected and away when nothing is."""
        n = len(self._gm_selected)
        bar = self.gm_bar
        if n:
            bar.count.setText(f"{n} selected")
            everything = n >= len(self._gm_shown_ids())
            bar.all_btn.setVisible(not everything)
            chosen = [self._gm_by_id[g] for g in self._gm_selected if g in self._gm_by_id]
            bar.set_all_favourite(bool(chosen) and all(g.favorite for g in chosen))
        bar.set_open(n > 0)

    def _gm_selected_games(self) -> list[gm.Game]:
        return [g for g in (self.gm_store.get(i) for i in self._gm_selected) if g is not None]

    def _gm_expand(self, ids: list[str] | None) -> list[str]:
        """The ids an action reaches: a poster that stands for several versions of a game stands for all of them."""
        out: list[str] = []
        for i in (list(self._gm_selected) if ids is None else ids):
            out.extend(v.id for v in self._gm_groups[i]) if i in self._gm_groups else out.append(i)
        return list(dict.fromkeys(out))

    def _gm_bulk_favorite(self, ids: list[str] | None = None) -> None:
        chosen = [g for g in (self.gm_store.get(i) for i in self._gm_expand(ids)) if g is not None]
        if chosen:
            self.gm_store.set_favorite_many([g.id for g in chosen], not all(g.favorite for g in chosen))
            self._gm_reload()

    def _gm_fill_platform_menu(self, menu: QMenu, ids: list[str] | None = None) -> None:
        menu.clear()
        for system, _n in self.gm_store.systems():
            if system != gm.UNKNOWN:
                menu.addAction(system, lambda s=system: self._gm_bulk_platform(s, ids))
        menu.addSeparator()
        menu.addAction("Another platform...", lambda: self._gm_bulk_platform_other(ids))
        menu.addAction("Back to the platform the scan found", lambda: self._gm_bulk_platform("", ids))

    def _gm_fill_collection_menu(self, menu: QMenu, ids: list[str] | None = None) -> None:
        menu.clear()
        collections = self.gm_store.collections()
        for cid, name, _n in collections:
            menu.addAction(name, lambda c=cid: self._gm_add_to_collection(c, ids))
        if collections:
            menu.addSeparator()
        menu.addAction("New collection...", lambda: self._gm_new_collection(ids))
        if self._gm_collection:
            menu.addAction(f"Remove from {self._gm_collection_names.get(self._gm_collection, 'this collection')}", lambda: self._gm_remove_from_collection(ids))

    def _gm_fill_add_menu(self, menu: QMenu, ids: list[str] | None = None) -> None:
        """The selection bar's 'Add to' menu: a collection, or a platform."""
        menu.clear()
        self._gm_fill_collection_menu(menu.addMenu("Collection"), ids)
        self._gm_fill_platform_menu(menu.addMenu("Platform"), ids)
        self._gm_fill_details_menu(menu.addMenu("Set details"), ids)

    def _gm_add_to_collection(self, cid: int, ids: list[str] | None = None) -> None:
        ids = self._gm_expand(ids)
        if ids:
            self.gm_store.add_to_collection(cid, ids)
            self._gm_reload()
            self.gm_status.setText(f"Added to {self._gm_collection_names.get(cid, 'the collection')}.")

    def _gm_new_collection(self, ids: list[str] | None = None) -> None:
        text, ok = msgbox.get_text(self, "New collection", "Name (for example Co-op nights, or Finish this year):")
        cid = self.gm_store.create_collection(text) if ok else 0
        if cid:
            self._gm_add_to_collection(cid, ids)

    def _gm_remove_from_collection(self, ids: list[str] | None = None) -> None:
        ids = self._gm_expand(ids)
        if ids and self._gm_collection:
            self.gm_store.remove_from_collection(self._gm_collection, ids)
            self._gm_selected.difference_update(ids)
            self._gm_reload()

    def _gm_fill_details_menu(self, menu: QMenu, ids: list[str] | None = None) -> None:
        """Genre, developer, publisher or year for every game at once (the platform has its own menu beside this one)."""
        menu.clear()
        for key, title in (("genre", "Genre"), ("developer", "Developer"), ("publisher", "Publisher"), ("year", "Year")):
            menu.addAction(f"{title}...", lambda k=key: self._gm_bulk_details(k, ids))

    def _gm_bulk_details(self, key: str, ids: list[str] | None = None) -> None:
        """Ask for one value and give it to every selected game. The box starts with the value they all share, if they do; clearing it and
        pressing OK empties the field after a question."""
        ids = self._gm_expand(ids)
        chosen = [g for g in (self.gm_store.get(i) for i in ids) if g is not None]
        if not chosen:
            return
        title = key.capitalize()
        shared = {getattr(g, key) for g in chosen}
        word = f"{len(chosen)} games" if len(chosen) != 1 else "this game"
        hint = " (four digits, for example 1994)" if key == "year" else (" (separate several with commas)" if key == "genre" else "")
        text, ok = msgbox.get_text(self, f"Set {key}", f"{title} for {word}{hint}:", shared.pop() if len(shared) == 1 else "")
        text = " ".join(text.split())
        if not ok:
            return
        if key == "year" and text and not (len(text) == 4 and text.isdigit()):
            self.gm_status.setText("A year is four digits, for example 1994. Nothing was changed.")
            return
        if not text:
            answer = msgbox.question(self, f"Clear {key}", f"Clear the {key} of {word}?")
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.gm_store.update_details_many([g.id for g in chosen], **{key: text})
        for gid in {g.id for g in chosen}:  # the overview and pictures are looked up again for the new details
            mm.clear_media(gid)
        self._gm_reload()
        self.gm_status.setText(f"{title} set for {word}." if text else f"{title} cleared for {word}.")

    def _gm_bulk_platform_other(self, ids: list[str] | None = None) -> None:
        ids = self._gm_expand(ids)
        names = sorted({*gm.system_choices(), *(s for s, _n in self.gm_store.systems() if s != gm.UNKNOWN)}, key=str.casefold)
        text, ok = msgbox.get_item(self, "Add to platform", f"Platform for {len(ids)} game{'s' if len(ids) != 1 else ''}:", names, 0, editable=True)
        if ok and text.strip():
            self._gm_bulk_platform(text.strip(), ids)

    def _gm_bulk_platform(self, system: str, ids: list[str] | None = None) -> None:
        ids = self._gm_expand(ids)
        if ids:
            self.gm_store.set_system_many(ids, system)
            for gid in ids:
                self._gm_cover_loader.discard(gid)
                self._gm_disk_checked.pop(gid, None)
            self._gm_art_tried.difference_update(ids)  # a cover is looked for again on the new platform
            self._gm_details.clear()
            self._gm_refetch.update(ids)
            self._gm_reload()

    def _gm_bulk_remove(self, ids: list[str] | None = None) -> None:
        ids = self._gm_expand(ids)
        if not ids:
            return
        word = f"{len(ids)} games" if len(ids) != 1 else "this game"
        answer = msgbox.question(self, "Remove from library", f"Remove {word} from your library?\n\nThe files stay where they are; Distill just stops listing them, "
                                 "and scanning again doesn't bring them back.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.gm_store.hide(ids)
        self._gm_selected.difference_update(ids)
        self._gm_reload()

    def _gm_lb_database(self) -> None:
        """Download LaunchBox's Metadata.zip and index it, in the background: from then on matching, details and the picture lists are read
        from that file and not from web pages. A new download of one already there is only made when it is old, or the player says so."""
        if getattr(self, "_gm_lbdb_busy", False):
            return
        if lbdump.available() and not lbdump.stale():
            ask = QMessageBox.question(self, "LaunchBox database", f"The LaunchBox database ({lbdump.count():,} games) is up to date. Download it again?")
            if ask != QMessageBox.StandardButton.Yes:
                return
        elif not lbdump.available():
            ask = QMessageBox.question(self, "LaunchBox database", "Download the LaunchBox Games Database (Metadata.zip, about 100 MB; "
                                       "it takes a few minutes to index)? Matching, details and pictures then need no web pages.")
            if ask != QMessageBox.StandardButton.Yes:
                return
        self._gm_lbdb_busy = True

        def work() -> None:
            try:
                n = lbdump.update(force=True, progress=lambda text: self.ui_q.put(("games_lbdb", text, False)))
                self.ui_q.put(("games_lbdb", f"LaunchBox database ready: {n:,} games.", True))
            except Exception as exc:  # (a failed download or a bad file: the old index, if any, is kept)
                self.ui_q.put(("games_lbdb", f"Couldn't update the LaunchBox database: {exc}", True))

        threading.Thread(target=work, daemon=True).start()

    def _gm_bulk_match(self, ids: list[str] | None = None) -> None:
        """Look games up in the LaunchBox Games Database, one after the other in the background, and fill in what they are missing."""
        ids = self._gm_expand(ids)
        games = [g for g in (self.gm_store.get(i) for i in ids) if g is not None]
        if not games or self._gm_matching or self._gm_scanning:
            return
        self._gm_matching = True
        store = self.gm_store
        self.gm_status.setText(f"Getting info for {len(games)} game{'s' if len(games) != 1 else ''}...")

        def work() -> None:
            done = changed = 0
            error = ""
            for g in games:
                try:
                    changed += bool(lbm.ensure_match(g, store, force=True, strict=True))  # the same matcher as on screen: it saves the link too
                except gm.GameError as exc:
                    error = str(exc)
                    break
                except Exception:  # one game that can't be read must not stop the rest
                    pass
                done += 1
                self.ui_q.put(("games_match", done, len(games), changed, ""))
            self.ui_q.put(("games_match", done, len(games), changed, error or "end"))

        threading.Thread(target=work, daemon=True).start()

    # ---- scanning the library -----------------------------------------------------------------------------
    def _gm_choose_folder(self) -> None:
        """Add a games folder (the empty page's button) and scan."""
        roots = self.gm_store.library_roots()
        folder = QFileDialog.getExistingDirectory(self, "Choose games folder", roots[-1] if roots else "")
        if not folder:
            return
        self.gm_store.add_library_root(folder)
        self._gm_scan()

    def _gm_libraries(self) -> None:
        def watch(handler) -> None:
            self._gm_source_listener = handler

        # a source added or changed in the window is read at once from inside it (see LibrariesDialog._read), and says how that went on its row
        dlg = LibrariesDialog(self, self.gm_store, self._gm_retro, lambda s: self._gm_source_sync(s, True), watch)
        dlg.exec()
        self._gm_source_listener = None
        if dlg.added:
            self._gm_scan()
        elif dlg.changed:
            self._gm_selected.clear()
            self._gm_reload()

    def _gm_scan(self) -> None:
        if self._gm_scanning:
            return
        roots = self.gm_store.library_roots()
        self._gm_sources_sync(True)  # Scan looks at every source: the folders, and RomM and the other sources if any are set up
        if not roots:
            if not self._gm_sources_configured():
                self._gm_choose_folder()
            return
        self._gm_scanning = True
        self.gm_scan_btn.setEnabled(False)
        self._gm_stop.clear()
        store, stop = self.gm_store, self._gm_stop
        self.gm_status.setText(f"Scanning {roots[0]}..." if len(roots) == 1 else f"Scanning {len(roots)} folders...")

        def work() -> None:
            added = removed = 0
            missing: list[str] = []
            try:
                for i, root in enumerate(roots, 1):
                    if stop.is_set():
                        break
                    if not Path(root).is_dir():  # a drive that is unplugged: its games stay listed, nothing is deleted
                        missing.append(root)
                        continue
                    prefix = f"Folder {i} of {len(roots)}: " if len(roots) > 1 else ""
                    findings, _note = find_library(Path(root), True, {"_note": lambda t, p=prefix: self.ui_q.put(("games_note", p + t))}, stop)
                    if stop.is_set():  # a scan that was stopped saw only part of the folder: what it did not get to is not gone
                        break
                    found = [e for f in findings for e in f.data]
                    if not found and store.root_counts().get(root, 0):  # a folder that reads as empty (a share that dropped, a drive not ready) is not a library that was deleted
                        missing.append(root)
                        continue
                    # a library folder named for a platform ('PS2', 'Game Boy Advance') places the games the scan can't
                    a, r = store.sync(found, root, gm.folder_platform(root))
                    added, removed = added + a, removed + r
            except Exception as exc:  # a folder that can't be read must not take the page down
                self.ui_q.put(("games_scanned", added, removed, f"The scan failed: {exc}", missing))
                return
            self.ui_q.put(("games_scanned", added, removed, "", missing))

        threading.Thread(target=work, daemon=True).start()

    def _gm_event(self, ev: tuple) -> None:
        name = ev[0]
        if name == "games_matched":  # a game was matched: its details are read again, from that entry, when its page is next opened
            self._gm_refetch.add(ev[1])
            self._gm_details.pop(ev[1], None)
        elif name == "games_note":
            if self._gm_scanning or self._gm_sync_busy:
                self.gm_status.setText(ev[1])
        elif name == "games_scanned":
            self._gm_scanning = False
            _n, added, removed, error, missing = ev
            self._gm_reload()
            if error:
                self.gm_status.setText(error)
            else:
                bits = [f"{added} new" if added else "", f"{removed} gone" if removed else ""]
                text = "Scan finished: " + (", ".join(b for b in bits if b) or "nothing changed") + f". {self.gm_store.totals()[0]} games in all."
                if missing:
                    text += f" Couldn't reach {', '.join(missing)}: its games were left as they are."
                self.gm_status.setText(text)
        elif name == "games_coverdrop":
            self._gm_coverdrop_event(*ev[1:])
        elif name == "games_source":
            self._gm_source_done(*ev[1:])
        elif name == "games_install":
            self._gm_install_event(*ev[1:])
        elif name == "games_media":
            _n, key, kind, payload = ev
            current = key == self._gm_media_key and bool(self._gm_current)  # only for the game whose page is open
            stopped = key in self._gm_media_stop and self._gm_media_stop[key].is_set()
            if kind == "done":
                self._gm_media_busy.discard(key)
                self._gm_media_stop.pop(key, None)
                if current:
                    self._gm_pending -= {"back", "shots"}  # (whatever did not report is over too)
                    self._gm_settled()
            elif kind == "video_done":
                self._gm_video_busy.discard(key)
                if current:
                    self._gm_pending.discard("video")
                    self._gm_update_fetch()
            elif kind == "art_done":
                self._gm_art_busy.discard((key, payload))
                if current:
                    self._gm_pending.discard(payload)
                    self._gm_update_fetch()
            elif current and not (stopped and kind in ("backdrop", "shots", "shots_done")):  # (a picture that lands after Stop is not shown)
                g = self._gm_game()
                if g is None:
                    return
                if kind == "backdrop":
                    self._gm_pending.discard("back")
                    if payload:
                        self._gm_set_backdrop(QPixmap(str(payload)), fade=True)
                elif kind == "shots":
                    self._gm_show_shots(g, [Path(x) for x in payload])
                elif kind == "video" and payload:
                    self._gm_show_shots(g, mm.cached_screenshots(key))  # (the new video tile joins the row and starts)
                elif kind == "shots_done":
                    self._gm_pending.discard("shots")
                    self._gm_show_shots(g, mm.cached_screenshots(key))  # (none found: the placeholders go)
                elif kind in ("disc", "cart") and payload and kind == mm.media_kind(g.system):
                    self.gmd_stage.set_media(kind, QPixmap(str(payload)), g.system)
                elif kind == "ra" and self._gm_ra_mode == "loading":
                    self._gm_show_ra(*payload)
                self._gm_update_fetch()
        elif name == "games_missing":
            _n, token, ids = ev
            if token == self._gm_missing_token and ids != self._gm_missing:
                self._gm_missing = set(ids)
                self.gm_list.viewport().update()
                self._gm_dim_missing()
                if ids and not self._gm_scanning and not self._gm_matching and not self._gm_filters.get("missing"):
                    self.gm_status.setText(self.gm_status.text() + f" {len(ids)} file{'s are' if len(ids) != 1 else ' is'} missing.")
        elif name == "games_verify_note":
            if self._gm_verifying:
                self.gm_status.setText(ev[1])
        elif name == "games_verify":
            self._gm_verify_done(ev[1], ev[2], ev[3])
        elif name == "games_dump":
            self._gm_dump_event(ev[1], ev[2], ev[3])
        elif name == "games_rename":
            self._gm_rename_done(ev[1], ev[2])
        elif name == "games_session":
            _n, gid, seconds = ev
            g = self.gm_store.get(gid)
            if g is not None:
                self.gm_status.setText(f"Played {g.name} for {gm.fmt_playtime(seconds)}.")
                if gid == self._gm_current:
                    self._gm_apply_facts(g, self._gm_details.get(gid))
        elif name == "games_match":
            _n, done, total, changed, state = ev
            if state:
                self._gm_matching = False
                self._gm_reload()
                self._gm_details.clear()
                self.gm_status.setText(state if state != "end" else f"Got info for {changed} of {total} game{'s' if total != 1 else ''}"
                                       + ("" if changed == total else ". The rest weren't found or had nothing new."))
                if self._gm_current:
                    self._gm_refetch.add(self._gm_current)
                    self._gm_show_detail(self._gm_current)
            else:
                self.gm_status.setText(f"Getting info... {done} of {total}")
        elif name == "games_job_done":  # a Fetch media run is over (ev: details linked, items found, the result in words, stopped)
            self._gm_job_flush()
            self._toast("Fetch media. " + ev[3], "warn" if ev[4] else "ok", 12000)  # (said even when the window is shut: the bar has just gone)
            if ev[1]:
                self._gm_details.clear()  # (read again, from the matched entries, as games are opened)
                self._gm_reload()
            if ev[2]:
                self.gm_list.viewport().update()
                if self._gm_current and (cur := self._gm_game()) is not None:
                    self._gm_load_media(cur)
        elif name == "games_logos":
            self._gm_logos_fetched(*ev[1:])
        elif name == "games_bulk_done":
            self._gm_bulk_busy = False
        elif name == "games_bulk_matched":
            self._gm_details.clear()  # (read again, from the matched entries, as games are opened)
            self.gm_list.viewport().update()
        elif name == "games_lbdb":
            self.gm_status.setText(ev[1])
            if ev[2]:
                self._gm_lbdb_busy = False
                if ev[1].startswith("LaunchBox database ready"):
                    if getattr(self, "_rc_art_q", None) is not None:
                        self._rc_art_q.set_workers(12)  # (the recomp posters now come off the picture servers alone)
                    self._gm_match_library(retry_none=True)  # (games it found nothing for before may be in the new copy)
        elif name == "games_art":
            self._gm_art_pending.discard(ev[1])
            if ev[2] is not None and motion.on() and self.gm_list.isVisible():
                self._gm_art_born[ev[1]] = time.monotonic()  # it fades in over the placeholder
                self._gm_shimmer_on()
            self._gm_set_art(ev[1], ev[2])
        elif name == "games_details":
            self._gm_details[ev[1]] = ev[2]
            if ev[1] == self._gm_current:
                self._gm_apply_details()

    # ---- covers ---------------------------------------------------------------------------------------------
    def _gm_pixmap(self, g: gm.Game) -> QPixmap | None:
        """The cover for the grid. Called while painting, so only what is on screen is ever loaded or fetched."""
        if g.id not in self._gm_art:
            self._gm_ensure_art(g, painting=True)
        if (self._gm_art_pending or self._gm_art_born) and not self._gm_shimmer.isActive():
            self._gm_shimmer_on()  # (the grid was hidden while it was waiting: carry on)
        return self._gm_art.get(g.id)

    def _gm_shimmer_on(self) -> None:
        if motion.on() and not self._gm_shimmer.isActive():
            self._gm_shimmer.start(max(25, motion.frame_ms(self)))

    def _gm_shimmer_tick(self) -> None:
        now = time.monotonic()
        dirty = self._gm_art_pending.union(self._gm_art_born)
        for gid in [g for g, born in self._gm_art_born.items() if now - born >= COVER_FADE]:
            del self._gm_art_born[gid]
        if not (self._gm_art_pending or self._gm_art_born) or not self.gm_list.isVisible():
            self._gm_shimmer.stop()
        if self.gm_list.isVisible():
            self._gm_update_cells(dirty)

    def _gm_update_cells(self, ids):
        grid = self.gm_list
        model = grid.model()
        viewport = grid.viewport()
        if len(ids) > 64:
            viewport.update()
            return
        for gid in ids:
            if gid in model.by_id:
                rect = grid.visualRect(model.index(model.by_id[gid], 0))
                if viewport.rect().intersects(rect):
                    viewport.update(rect)

    def _gm_fade_of(self, gid: str) -> float:
        """How far a cover that has just arrived has come in (1 = all the way, or it did not just arrive)."""
        born = self._gm_art_born.get(gid)
        if born is None:
            return 1.0
        x = (time.monotonic() - born) / COVER_FADE
        return 1.0 if x >= 1.0 else x * x * (3 - 2 * x)

    def _gm_ensure_art(self, g: gm.Game, painting: bool = False) -> None:
        """Defer disk checks and decoding during paint. Detail pages can still request a cover immediately."""
        gid = g.id
        if gid in self._gm_art_pending:
            return
        now = time.monotonic()
        if gid not in self._gm_art and now - self._gm_disk_checked.get(gid, -DISK_RECHECK) >= DISK_RECHECK:
            self._gm_disk_checked[gid] = now
            if painting:
                dropped = self._gm_cover_loader.request(g, gm.shim(g), self.rc_store.sgdb_key(), self.devicePixelRatioF())
                self._gm_disk_checked.pop(dropped, None)
                return
            if (hit := gm.cover_path(g)) is not None:
                self._gm_set_art(gid, hit, repaint=False)
        if not painting and gid not in self._gm_art_tried:
            key = self.rc_store.sgdb_key()
            self._gm_fetch_art(g, key, rc.cover_settled(gm.shim(g), key))

    def _gm_fetch_art(self, g, key, settled):
        gid = g.id
        if gid in self._gm_art_tried:
            return
        if settled:
            self._gm_match_later(g)
            return
        self._gm_art_tried.add(gid)
        self._gm_art_pending.add(gid)
        self._gm_progress.add(gid, g.name)
        self._gm_art_q.add(g, key)
        self._gm_shimmer_on()

    def _gm_art_work(self, g: gm.Game, key: str):
        """An art worker's job (off the UI thread): find the game's LaunchBox entry first, so its cover comes from the right one, then fetch it."""
        self._gm_match_now(g)
        self._gm_progress.begin(g.id, "cover")
        found = gm.fetch_cover(g, key)
        if found is not None:
            self._gm_progress.covers_found(g.id)
        return found

    def _gm_art_done(self, g: gm.Game, found) -> None:
        """Hand a worker's answer to the window (the one place workers talk to it) and count the game as done."""
        self.ui_q.put(("games_art", g.id, found))
        self._gm_progress.finish(g.id)

    def _gm_art_busy_again(self, g: gm.Game) -> None:
        self._gm_art_tried.discard(g.id)  # SteamGridDB was busy: the game is asked about again next time it is drawn
        self._gm_art_pending.discard(g.id)
        self._gm_disk_checked.pop(g.id, None)

    def _gm_art_dropped(self, games: list[gm.Game]) -> None:
        """Covers that were asked for and taken off the queue before they began (the grid moved on): forgotten, so they are asked for again if they are drawn."""
        for g in games:
            self._gm_art_tried.discard(g.id)
            self._gm_art_pending.discard(g.id)
            self._gm_disk_checked.pop(g.id, None)
        self._gm_progress.drop([g.id for g in games])

    def _gm_match_dropped(self, games: list[gm.Game]) -> None:
        for g in games:
            self._gm_match_asked.discard(g.id)
        self._gm_progress.drop([g.id for g in games])

    def _gm_match_now(self, g: gm.Game) -> None:
        try:
            if lbm.ensure_match(g, self.gm_store):
                self.ui_q.put(("games_matched", g.id))
                if g.lb_match in (lbm.AUTO, lbm.CONFIRMED):
                    self._gm_progress.matched(g.id)
        except Exception:  # a bonus: a game that can't be matched still gets its cover, and is asked about again another session
            pass

    def _gm_match_work(self, g: gm.Game) -> None:
        self._gm_match_now(g)

    def _gm_match_later(self, g: gm.Game) -> None:
        """A game on screen that has its cover and no answer from LaunchBox yet: matched in the background, a few at a time."""
        if g.id not in self._gm_match_asked and lbm.needs_match(g):
            self._gm_match_asked.add(g.id)
            self._gm_progress.add(g.id, g.name)
            self._gm_match_q.add(g)

    def _gm_set_art(self, gid: str, path: Path | None, repaint: bool = True) -> None:
        self._gm_cover_loader.discard(gid)
        pix = cover_pixmap(path, DETAIL_W, DETAIL_H, self.devicePixelRatioF())
        self._gm_art_in(gid, pix, repaint, False)

    def _gm_cover_ready(self, g, key, pix, settled):
        if g.id not in self._gm_disk_checked:
            return
        self._gm_art_in(g.id, pix, True, True)
        if g.id in self.gm_list.model().by_id and self._gm_view == "grid":
            self._gm_fetch_art(g, key, settled)
        else:
            self._gm_disk_checked.pop(g.id, None)

    def _gm_art_in(self, gid: str, pix: QPixmap | None, repaint: bool, painting: bool) -> None:
        if pix is None:
            return
        self._gm_art.put(gid, pix, ART_CACHE_MAX)
        if repaint:
            self._gm_update_cells((gid,))
        if card_art := getattr(self, "_rc_card_art", None):  # a recomp's Game card showing a stand-in for this game: draw the cover now
            if card_art.pop(gid, None) is not None and getattr(self, "_rc_current", ""):
                QTimer.singleShot(0, self._rc_refresh_detail)
        if gid == self._gm_current and (cur := self._gm_by_id.get(gid)) is not None:
            if painting:  # (inside the grid's paint: resizing and filling the page's cover now would change widgets mid-paint)
                QTimer.singleShot(0, lambda gid=gid: self._gm_refresh_detail_cover(gid))
            else:
                self._gm_detail_cover(cur)

    def _gm_refresh_detail_cover(self, gid: str) -> None:
        if gid == self._gm_current and (g := self._gm_by_id.get(gid)) is not None:
            self._gm_detail_cover(g)

    def _gm_detail_cover(self, g: gm.Game) -> None:
        pix = self._gm_art.get(g.id)
        if pix is not None:
            self.gmd_cover.setText("")
            self.gmd_cover.setStyleSheet("background: transparent; border: none;")
            dpr = pix.devicePixelRatio() or 1.0
            self.gmd_cover.setFixedSize(math.ceil(pix.width() / dpr), math.ceil(pix.height() / dpr))
            self.gmd_cover.setPixmap(rounded_pixmap(pix, 16))
            self.gmd_stage.sync()
            return
        self.gmd_cover.setFixedSize(DETAIL_W, DETAIL_H)
        self.gmd_cover.setPixmap(QPixmap())
        self.gmd_cover.setText(g.name)
        T.bind_css(self.gmd_cover, lambda: f"background: {T.input.name()}; border: 1px solid {T.card_border.name()}; border-radius: 16px; "
                                           f"color: {T.fg3.name()}; font-weight: 700; padding: 16px;")
        self.gmd_stage.sync()

    def _gm_drop_art(self, paths: list[Path]) -> bool:
        """Pictures (or a folder of them, or a folder of platform folders) dropped on the window: ask once, then make them the covers of the
        games with matching titles on that platform. False when what was dropped isn't pictures, so another handler can have it."""
        systems = [s for s, _n in self.gm_store.systems()]
        sets = cdrop.plan(paths, systems)
        if not sets:
            return False
        if getattr(self, "_gm_coverdrop_busy", False):
            self._toast("Still setting the last box art: drop these again when it has finished.", "warn", 5000)
            return True
        jobs: list[tuple[str, cdrop.Matched]] = []
        skipped: list[str] = []
        for s in sets:
            platform = s.platform if s.platform in systems else ""
            if not platform and len(sets) == 1:
                platform = self._gm_platform if self._gm_platform in systems else ""  # the platform chosen in the sidebar
                if not platform and systems:
                    choice, ok = msgbox.get_item(self, "Box art", f"Which platform are the {len(s.files)} pictures in '{s.folder.name}' for?", systems)
                    if not ok:
                        return True
                    platform = choice
            if not platform:
                skipped.append(s.folder.name)
                continue
            jobs.append((platform, cdrop.match(s.files, self.gm_store.games(system=platform))))
        pairs = [p for _platform, m in jobs for p in m.pairs]
        spare = sum(len(m.unmatched) for _platform, m in jobs)
        if not pairs:
            why = f" Folders not named for a platform in your library were left out: {', '.join(skipped)}." if skipped else ""
            self._toast(f"No game's title matches any of those pictures.{why}", "warn", 7000)
            return True
        where = f"on {jobs[0][0]}" if len(jobs) == 1 else f"across {len(jobs)} platforms"
        text = f"Set the box art of {len(pairs)} game{'s' if len(pairs) != 1 else ''} {where} from the pictures dropped?\n\nThey replace the covers these games have now."
        if spare:
            text += f"\n\n{spare} picture{'s' if spare != 1 else ''} matched no game and will be left out."
        if skipped:
            text += f"\n\nLeft out, not named for a platform in your library: {', '.join(skipped)}."
        if msgbox.question(self, "Box art", text, default=QMessageBox.StandardButton.Yes) != QMessageBox.StandardButton.Yes:
            return True
        self._gm_coverdrop_busy = True
        self.gm_status.setText(f"Setting box art for {len(pairs)} games...")
        q = self.ui_q

        def work() -> None:
            try:
                done, failed = cdrop.apply(pairs, lambda i, n: q.put(("games_coverdrop", "progress", i, n)) if i % 5 == 0 else None)
            except Exception as exc:  # whatever goes wrong must not leave the page thinking it is still busy
                done, failed = [], [str(exc)]
            q.put(("games_coverdrop", "done", done, failed, spare))

        threading.Thread(target=work, daemon=True).start()
        return True

    def _gm_coverdrop_event(self, kind: str, *args) -> None:
        if kind == "progress":
            self.gm_status.setText(f"Setting box art: {args[0]} of {args[1]}...")
            return
        done, failed, spare = args
        self._gm_coverdrop_busy = False
        for gid in done:  # the grid and the game's page read the new picture from disk the next time they draw it
            self._gm_cover_loader.discard(gid)
            self._gm_art.pop(gid, None)
            self._gm_art_tried.discard(gid)
            self._gm_disk_checked.pop(gid, None)
        self.gm_list.viewport().update()
        if self._gm_current in done:
            self._gm_refresh_detail_cover(self._gm_current)
        text = f"Set the box art of {len(done)} game{'s' if len(done) != 1 else ''}."
        if spare:
            text += f" {spare} picture{'s' if spare != 1 else ''} matched no game."
        if failed:
            text += f" {len(failed)} couldn't be used (first: {failed[0]})."
        self.gm_status.setText(text)
        self._toast(text, "warn" if failed else "info", 8000)

    def _gm_apply_cover(self, g: gm.Game, data: bytes | None) -> None:
        try:
            path = rc.set_cover(g.id, data) if data is not None else rc.clear_cover(g.id)
        except rc.RecompError as exc:
            msgbox.warning(self, "Cover", str(exc))
            return
        self._gm_cover_loader.discard(g.id)
        self._gm_art.pop(g.id, None)
        self._gm_art_tried.discard(g.id)
        self._gm_disk_checked.pop(g.id, None)
        if path is not None:
            self._gm_set_art(g.id, path)
        else:
            self._gm_detail_cover(g)
            self.gm_list.viewport().update()

    # ---- a game's page --------------------------------------------------------------------------------------
    def _gm_open_item(self, item: QModelIndex) -> None:
        gid = str(item.data(ID_ROLE))
        if self._gm_selected:  # while games are selected, a click on a poster selects it too rather than opening it
            self._gm_toggle_select(gid)
        else:
            self._gm_show_detail(gid)

    def _gm_back(self) -> None:
        gid = self._gm_current
        self._gm_cancel_flight()
        self._gm_release_snap()  # the card is closing: the video's sound fades out with it
        leaving = None  # the page's cover and where it is, for it to glide back to its place in the grid
        if gid and self._gm_can_fly() and self.gm_views.currentIndex() == 1:
            view = self.settings_scroll.viewport()
            box = flight.box_of(self.gmd_cover, view)
            if view.rect().intersects(box):
                leaving = (flight.picture_of(self.gmd_cover), box)
        self._gm_current = ""
        self.gm_views.setCurrentIndex(0)
        if self.gm_store.revision != self._gm_rev_at_open:  # a favourite, a play or a new title changes the grid and the rail's counts
            self._gm_reload()
            self._gm_scroll_list(self._gm_list_scroll)  # back to where the grid was
        # (nothing was saved while the card was up: the grid underneath is exactly as it was left, scroll position and all)
        if leaving is not None:
            self._gm_fly_to_poster(gid, *leaving)

    # ---- the cover's flight between the grid and a page ---------------------------------------------------------
    def _gm_can_fly(self) -> bool:
        return False  # the detail is a card over the blurred list: no cover flight

    def _gm_scroll_list(self, value: int) -> None:
        """Move the grid's scroll bar, now and once more after it has been laid out (a rebuilt list starts at the top)."""
        bar = (self.gm_table if self._gm_view == "list" else self.gm_list).verticalScrollBar()
        bar.setValue(value)
        QTimer.singleShot(0, lambda: bar.setValue(value))

    def _gm_poster_box(self, gid: str) -> QRect | None:
        """Where this game's cover is in the grid, in the coordinates of the scroll area's viewport (where the flying picture lives); None when
        the game isn't in the grid or its row is scrolled out of sight."""
        if self._gm_view == "list":  # rows have no cover to fly to
            return None
        shown = self._gm_group_of.get(gid, gid)
        model = self.gm_list.model()
        if shown not in model.by_id:
            return None
        cell = self.gm_list.visualRect(model.index(model.by_id[shown], 0))
        grid = self.gm_list.viewport()
        if not grid.rect().intersects(cell):
            return None
        poster = poster_rect(cell, self._gm_art.get(shown), self._gm_zoom).toRect()  # the same slot the delegate paints into
        return QRect(grid.mapTo(self.settings_scroll.viewport(), poster.topLeft()), poster.size())

    def _gm_cancel_flight(self) -> None:
        if self._gm_flight is not None:
            self._gm_flight.finish()  # puts back whatever it was holding hidden
            self._gm_flight = None

    def _gm_fly_to_page(self, start: QRect) -> None:
        """The grid's cover glides to its place on the page while the page fades in; the page's own copy stays hidden until it lands."""
        view = self.settings_scroll.viewport()
        cover = self.gmd_cover
        picture = flight.picture_of(cover)
        motion.reveal(self.gm_views.widget(1))
        flight.hold(cover)
        self._gm_flight = flight.Flight(view, picture, start, lambda: flight.box_of(cover, view), done=lambda: flight.release(cover)).go()

    def _gm_fly_to_poster(self, gid: str, picture, start: QRect) -> None:
        """The page's cover glides back down to its cell while the grid fades in. The cell is looked up on every frame (the grid may still be
        settling) and its own cover stays out of sight until the picture lands on it."""
        view = self.settings_scroll.viewport()
        self._gm_hold_id = self._gm_group_of.get(gid, gid)
        self.gm_list.viewport().update()

        def done() -> None:
            self._gm_hold_id = ""
            self.gm_list.viewport().update()

        motion.reveal(self.gm_views.widget(0))
        self._gm_flight = flight.Flight(view, picture, start, lambda: self._gm_poster_box(gid), done=done).go()

    def _gm_game(self) -> gm.Game | None:
        g = self.gm_store.get(self._gm_current) if self._gm_current else None
        if g is not None:
            self._gm_by_id[g.id] = g
        return g

    def _gm_show_detail(self, gid: str) -> None:
        g = self.gm_store.get(gid)
        if g is None:
            return
        self._gm_cancel_flight()
        leaving = None  # where this game's cover is in the grid, for it to glide up from
        if self.gm_views.currentIndex() == 0:
            self._gm_list_scroll = (self.gm_table if self._gm_view == "list" else self.gm_list).verticalScrollBar().value()
            self._gm_rev_at_open = self.gm_store.revision
            if self._gm_can_fly():
                leaving = self._gm_poster_box(gid)
        self._gm_by_id[gid] = g
        self._gm_current = gid
        self.gm_views.set_stepping(len(self._gm_shown_ids()) > 1)  # chevrons to the games either side, when there are any
        self.gm_views.setCurrentIndex(1)
        self._gm_detail_cover(g)
        self._gm_ensure_art(g)
        self._gm_fill_detail(g)
        if gid in self._gm_details:
            self._gm_apply_details()
        else:
            self.gmd_about.setText("Looking for information about this game...")
            force = gid in self._gm_refetch  # its name or platform was edited: the saved lookup is for the old one
            self._gm_refetch.discard(gid)

            def work() -> None:
                if lbdump.available() and lbm.needs_match(g):
                    self._gm_match_now(g)  # (instant from the local database: the entry's own facts are used below, not a search)
                try:
                    found = gm.launchbox_details(g, self.rc_store, force=force)
                except Exception:
                    found = gm.Details()
                self.ui_q.put(("games_details", gid, found))

            threading.Thread(target=work, daemon=True).start()
        if leaving is not None:
            self._gm_fly_to_page(leaving)

    def _gm_step(self, delta: int) -> None:
        """Go to the game before (-1) or after (+1) this one, in the order the library is showing them (wrapping round at the ends), with
        the card swiping away from that side and the new one swiping in."""
        if self.gm_views.currentIndex() != 1 or not self._gm_current:
            return
        ids = self._gm_shown_ids()
        shown = self._gm_group_of.get(self._gm_current, self._gm_current)  # (a poster that stands for several versions)
        if len(ids) < 2 or shown not in ids:
            return
        target = ids[(ids.index(shown) + delta) % len(ids)]
        self._gm_release_snap()  # the swipe starts now, and so does the sound fading out (the next game's video comes in with the card)
        self.gm_views.slide(delta, lambda: self._gm_show_detail(target))

    def _gm_fill_detail(self, g: gm.Game) -> None:
        clear_layout(self.gmd_chips)
        logo = self.gmd_logo.set_system(g.system)
        self.gmd_logo.setVisible(logo)
        for text, css in ((g.system.upper() if not logo else "", chip_css(T.accent_text)), (gm.source_label(g.source).upper(), chip_css(QColor(ROMM_COLOUR))),
                          (g.region, pill_css(T.fg3)), (g.kind, pill_css(T.fg3)), (f"{g.discs} DISCS" if g.discs > 1 else "", pill_css(T.fg3)),
                          *((t, pill_css(T.fg3)) for t in gm.split_tags(g.tags)[:6])):
            if text:
                label = QLabel(text)
                label.setStyleSheet(css)
                self.gmd_chips.addWidget(label)
        self.gmd_title.setText(g.name)
        self.gmd_sub.setText(Path(g.path).name)
        self._gm_refresh_manual_button(g)
        self.gmd_blurb.setText("")
        self.gmd_blurb.setVisible(False)
        self.gmd_msg.setText("")
        self._gm_fill_versions(g)
        self._gm_fill_mine(g)
        self._gm_check_playable(g)
        self._gm_refresh_buttons()
        self._gm_load_media(g)
        self._gm_apply_facts(g, self._gm_details.get(g.id))

    def _gm_fill_mine(self, g: gm.Game) -> None:
        """The player's own rating, status and notes on a game's page."""
        self.gmd_stars.set_value(g.rating)
        self.gmd_status.blockSignals(True)
        self.gmd_status.setCurrentIndex(max(0, self.gmd_status.findData(g.status)))
        self.gmd_status.blockSignals(False)
        self.gmd_notes.flush()  # typing on the game we are leaving is saved to that game first
        self._gm_notes_gid = g.id
        self.gmd_notes.set_text(g.notes)

    def _gm_save_mine(self, gid: str = "", **fields) -> None:
        """Save a rating, status or notes the player changed on the game's page (for every version of the game, as in the Edit window)."""
        gid = gid or self._gm_current
        g = self.gm_store.get(gid) if gid else None
        if g is None:
            return
        for other in self._gm_groups.get(self._gm_group_of.get(gid, gid), ()):
            if other.id != gid:
                self.gm_store.update_details(other.id, **fields)
        self.gm_store.update_details(gid, **fields)
        fresh = self.gm_store.get(gid)
        if fresh is not None:
            self._gm_by_id[gid] = fresh
        if "notes" not in fields:
            self._gm_mine_dirty = True

    def _gm_fill_versions(self, g: gm.Game) -> None:
        """The Version box on a game's page, for a game that has more than one version in the library."""
        versions = gm.visible_versions(self._gm_groups.get(self._gm_group_of.get(g.id, g.id), []))  # a Switch game's updates and DLC aren't versions
        box = self.gmd_version
        box.blockSignals(True)
        box.clear()
        for v in versions:
            box.addItem(gm.version_label(v), v.id)
        box.setCurrentIndex(max(0, box.findData(g.id)))
        box.setVisible(len(versions) > 1)
        box.blockSignals(False)

    def _gm_pick_version(self, index: int) -> None:
        vid = self.gmd_version.itemData(index)
        if vid and vid != self._gm_current:
            self._gm_show_detail(str(vid))

    def _gm_update_warnings(self, g: gm.Game) -> None:
        """Say so on the game's page when its file is gone, or when the core that will play it may need BIOS files that aren't in RetroArch's folder."""
        lines = []
        if not g.remote and not Path(g.path).exists():  # (a RomM game that isn't downloaded yet isn't missing: Install fetches it)
            lines.append(f"This game's file isn't there: {g.path}. Plug the drive back in or scan your library again.")
        setup = self._gm_retro()
        if setup is not None and self._gm_effective(g) == gm.RETROARCH:
            dem, dchoice = gm.parse_choice(self.gm_store.default_for(g.system))
            _emu, core = gm.parse_choice(g.emulator or "")
            if not core:
                cores = gm.cores_for(g.system, setup.cores, setup.infos)
                core = dchoice if dem == gm.RETROARCH and dchoice in cores else (cores[0] if cores else "")
            missing = gm.missing_firmware(setup, core) if core else []
            if missing:
                names = ", ".join(dict.fromkeys(f.path for f in missing[:6]))
                lines.append(f"{setup.core_label(core)} may need BIOS files that aren't in {setup.system_dir}: {names}.")
        self.gmd_warn.setText("\n".join(lines))
        self.gmd_warn.setVisible(bool(lines))

    def _gm_retro(self) -> gm.RetroSetup | None:
        """The installed RetroArch (from the Emulators page), with the cores it has; None when it isn't set up."""
        return launcher.retro_of(self.em_store)

    def _gm_emus(self, system: str) -> dict[str, gm.Standalone]:
        """The emulators of their own (installed on the Emulators page) that play a platform."""
        try:
            return launcher.standalones_of(self.em_store, self._em_everything(), self.gm_store, system)
        except Exception:  # the Emulators page not being ready must not stop a game from starting
            return {}

    def _gm_emu_options(self, system: str) -> gm.EmulatorOptions:
        """What can play a platform, and what Automatic would use (see the Emulator tab of the Edit window)."""
        return gm.emulator_options(system, self._gm_retro(), self._gm_emus(system), self.gm_store.default_for(system))

    def _gm_check_playable(self, g: gm.Game) -> None:
        """Enable Play when something installed can play the game's platform; when nothing can, say what to install. Which emulator plays it is
        chosen in the Edit window (Emulator tab), not on the page."""
        info = self._gm_emu_options(g.system)
        if not info.playable:
            self.gmd_msg.setText(info.problem)
        self.gmd_play.setEnabled(info.playable)
        self._gm_sync_play_button(g)

    def _gm_effective(self, g: gm.Game) -> str:
        """The emulator that will start the game: 'retroarch', a standalone emulator's id, or ''."""
        return self._gm_emu_options(g.system).effective(g.emulator or "")

    def _gm_paint_fav(self) -> None:
        """The heart button: a filled pink heart for a favourite, an outline for any other game."""
        fav = getattr(self, "_gm_is_fav", False)
        self.gmd_fav.setIcon(icons.icon("heart-filled", FAV_COLOUR, 20) if fav else icons.icon("heart", T.fg, 20))
        self.gmd_fav.setToolTip("Favourite: click to remove it from your favourites" if fav else "Add to favourites")

    def _gm_refresh_buttons(self) -> None:
        g = self._gm_game() if self._gm_current else None
        if g is None:
            return
        self._gm_is_fav = bool(g.favorite)
        self._gm_paint_fav()
        choice = g.emulator or ""
        state = gm.resume_state(g, choice, self._gm_retro(), self.gm_store.default_for(g.system), self._gm_emus(g.system))
        self.gmd_continue.setVisible(state is not None)
        if state is not None:
            self.gmd_continue.setToolTip(f"Pick up where you left off: save state slot {state.slot}, saved {gm.fmt_ago(state.saved)}.")
        self._gm_update_warnings(g)

    def _gm_launch(self, g: gm.Game, choice: str, resume: bool = False, *, after=None) -> str:
        """Start a game (from its newest save state with `resume`) and begin timing the session. Returns what it started with; raises
        gm.GameError with something the player can act on. `after` is called (on the watcher's thread) once the emulator has closed, however
        short the session: a Ryubing party puts the player's settings back with it."""
        plan = gm.plan_launch(g, choice, self._gm_retro(), self.gm_store.default_for(g.system), self._gm_emus(g.system), resume=resume,
                              profile=self.gm_store.profile(g.id))  # (the game's own launch settings, if it has any)
        proc = gm.spawn(plan)
        if proc is not None:
            self._gm_procs.append(proc)
        self.gm_store.record_play(g.id)
        self._gm_untimed = proc is None
        if proc is None:  # started as administrator: Windows keeps the process to itself, so there is nothing to time
            return f"{plan.label} as administrator"
        store, gid, q = self.gm_store, g.id, self.ui_q

        def finished(seconds: float) -> None:
            store.add_playtime(gid, seconds)
            q.put(("games_session", gid, seconds))

        hook = gm.post_hook(plan)
        if after is not None:
            def hook(_first=hook, _then=after) -> None:  # the game's own "run after" command first, then ours; ours runs even if that one fails
                try:
                    if _first is not None:
                        _first()
                finally:
                    _then()
        gm.watch_session(proc, finished, hook)
        return plan.label

    def _gm_play(self) -> None:
        g = self._gm_game()
        if g is None:
            return
        if g.remote and not g.installed:
            self._gm_install(g.id)
            return
        try:
            label = self._gm_launch(g, g.emulator or "")
        except gm.GameError as exc:
            self.gmd_msg.setText(str(exc))
            return
        self.gmd_msg.setText(f"Started with {label}." + (" The time isn't counted for a game started this way." if self._gm_untimed else " Distill adds up the time while it runs."))
        if (fresh := self._gm_game()) is not None:
            self._gm_apply_facts(fresh, self._gm_details.get(fresh.id))

    def _gm_continue(self) -> None:
        g = self._gm_game()
        if g is None:
            return
        try:
            label = self._gm_launch(g, g.emulator or "", resume=True)
        except gm.GameError as exc:
            self.gmd_msg.setText(str(exc))
            return
        self.gmd_msg.setText(f"Continuing with {label}." + (" The time isn't counted for a game started this way." if self._gm_untimed else " Distill adds up the time while it runs."))
        if (fresh := self._gm_game()) is not None:
            self._gm_apply_facts(fresh, self._gm_details.get(fresh.id))

    def _gm_toggle_favorite(self) -> None:
        g = self._gm_game()
        if g is None:
            return
        self.gm_store.set_favorite(g.id, not g.favorite)
        self._gm_game()
        self._gm_refresh_buttons()

    def _gm_edit(self, gid: str) -> None:
        """The Edit game window (from a poster's pencil or the game's page). Saving keeps the details apart from what the scan found."""
        g = self.gm_store.get(gid) if gid else None
        if g is None or self._gm_scanning:
            return
        names = sorted({*gm.system_choices(), *(s for s, _n in self.gm_store.systems() if s != gm.UNKNOWN)}, key=str.casefold)
        media_key = self._gm_group_of.get(gid, gid)  # versions of one game share their pictures
        dlg = EditGameDialog(self, g, names, self.rc_store.sgdb_key(), self._gm_art.get(gid), media_key=media_key, emu_info=self._gm_emu_options,
                             manage=lambda: self._gm_platform_setup(dlg.system.currentText().strip() or g.system),
                             tag_choices=[t for t, _n in self.gm_store.facets().get("tag", [])], profile=self.gm_store.profile(gid))
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.values is None:
            return
        v = dlg.values
        self.gm_store.update_details(gid, title=v["title"], system=v["system"], developer=v["developer"], publisher=v["publisher"], year=v["year"], genre=v["genre"],
                                     rating=v["rating"], status=v["status"], notes=v["notes"], tags=v["tags"])
        for other in self._gm_groups.get(gid, ()):  # the same game in another version: the facts, and what the player thinks of it, are the same
            if other.id != gid:
                self.gm_store.update_details(other.id, developer=v["developer"], publisher=v["publisher"], year=v["year"], genre=v["genre"],
                                             rating=v["rating"], status=v["status"], notes=v["notes"], tags=v["tags"])
        fresh = self.gm_store.get(gid)
        if dlg.picked is not None:  # the player chose an entry in the lookup: that is the game, whatever the scoring would have said
            lbm.confirm(fresh or g, self.gm_store, dlg.picked)
            self._gm_refetch.add(gid)
            self._gm_details.pop(gid, None)
        system = fresh.system if fresh is not None else g.system
        if dlg.make_default and dlg.chosen_emulator:  # the Emulator tab: for every game on the platform (this one follows it again), or just this one
            self.gm_store.set_default(system, dlg.chosen_emulator)
            self.gm_store.set_emulator(gid, "")
        elif dlg.emulator is not None:
            self.gm_store.set_emulator(gid, dlg.emulator)
        for emu, text in dlg.launch_args.items():
            self.gm_store.set_setting(f"args:{emu}", text)  # '' = back to Distill's own
        if dlg.profile is not None:
            self.gm_store.set_profile(gid, dlg.profile)  # this game's own launch settings
        problems = mm.apply_plan(media_key, dlg.media_plan) if not dlg.media_plan.empty() else []  # the Media tab's choices
        before = (g.name, g.system, g.developer, g.publisher, g.year, g.genre)
        after = (fresh.name, fresh.system, fresh.developer, fresh.publisher, fresh.year, fresh.genre) if fresh is not None else before
        if after != before:  # the name or details changed: the overview, background and screenshots are looked up again for the new ones
            for key in {gid, self._gm_group_of.get(gid, gid), *(o.id for o in self._gm_groups.get(gid, ()))}:
                mm.clear_media(key)
        if dlg.cover_data is not None:
            self._gm_apply_cover(g, dlg.cover_data)
        elif dlg.cover_off:
            self._gm_apply_cover(g, None)
        elif fresh is not None and (fresh.name, fresh.system) != (g.name, g.system):
            gm.forget_cover(g)  # a cover is looked for again under the new name and platform (one the player chose stays)
            self._gm_disk_checked.pop(gid, None)
            self._gm_cover_loader.discard(gid)
            self._gm_art.pop(gid, None)
            self._gm_art_tried.discard(gid)
        if fresh is not None:
            self._gm_by_id[gid] = fresh
        self._gm_details.pop(gid, None)
        self._gm_refetch.add(gid)
        self._gm_reload()
        if self._gm_current == gid and fresh is not None:
            self._gm_show_detail(gid)
            if problems:
                self.gmd_msg.setText(" ".join(problems))
        elif problems:
            self.gm_status.setText(" ".join(problems))
        self._gm_refresh_health()  # a different default emulator changes which platforms are ready

    # ---- the manual ---------------------------------------------------------------------------------------------
    def _gm_refresh_manual_button(self, g: gm.Game) -> None:
        self._gm_has_manual = mm.cached_manual(self._gm_group_of.get(g.id, g.id)) is not None
        self.gmd_manual.setIcon(icons.icon("book", T.fg if self._gm_has_manual else T.fg3, 20))  # (dimmed while there is no manual)
        self.gmd_manual.setToolTip("Read this game's manual as a book. Right-click to choose another PDF or remove it." if self._gm_has_manual
                                   else "Add a PDF manual for this game. It is kept with the game and opens as a book you can turn the pages of.")

    def _gm_manual(self) -> None:
        g = self._gm_game()
        if g is None:
            return
        key = self._gm_group_of.get(g.id, g.id)
        if mm.cached_manual(key) is None and not self._gm_add_manual(g, key):
            return
        self._gm_read_manual(g, key)

    def _gm_add_manual(self, g: gm.Game, key: str) -> bool:
        """The game has no manual yet: offer to find one online or choose a PDF, and say whether one was added."""
        menu = QMenu(self)
        online = menu.addAction("Find online...")
        pick = menu.addAction("Choose file...")
        chosen = menu.exec(self.gmd_manual.mapToGlobal(self.gmd_manual.rect().bottomLeft()))
        if chosen is online:
            return self._gm_find_manual(g, key)
        return chosen is pick and self._gm_choose_manual(g, key)

    def _gm_find_manual(self, g: gm.Game, key: str) -> bool:
        """Search the Internet Archive for the game's manual, and keep the one the player picks."""
        platform = gm.LB_PLATFORM_NAMES.get(g.system, "" if g.system == gm.UNKNOWN else g.system)
        dlg = ManualPickerDialog(self, g.name, g.system, platform, g.region)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.path is None:
            return False
        ok = mm.set_manual(key, dlg.path)
        dlg.path.unlink(missing_ok=True)  # (it was a temporary download: the game keeps its own copy)
        if not ok:
            msgbox.warning(self, "Manual", "That file couldn't be used as a manual. It needs to be a PDF.")
            return False
        self._gm_refresh_manual_button(g)
        return True

    def _gm_choose_manual(self, g: gm.Game, key: str) -> bool:
        path, _ = QFileDialog.getOpenFileName(self, f"Choose the manual for {g.name}", "", "PDF files (*.pdf);;All files (*)")
        if not path:
            return False
        if not mm.set_manual(key, path):
            msgbox.warning(self, "Manual", "That file couldn't be used as a manual. It needs to be a PDF.")
            return False
        self._gm_refresh_manual_button(g)
        return True

    def _gm_read_manual(self, g: gm.Game, key: str) -> None:
        pdf = mm.cached_manual(key)
        if pdf is None:
            return
        try:
            from .manual_reader import ManualDialog
        except ImportError:  # a build without Qt's PDF module: the system's own viewer still opens it
            msgbox.warning(self, "Manual", "This build of Distill can't show manuals itself, so the PDF will open in your PDF viewer instead.")
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(pdf)))
            return
        ManualDialog(self, g.name, pdf, self.gm_store, key).exec()

    def _gm_manual_menu(self, pos) -> None:
        g = self._gm_game()
        if g is None:
            return
        key = self._gm_group_of.get(g.id, g.id)
        has = mm.cached_manual(key) is not None
        menu = QMenu(self)
        read = menu.addAction("Read manual") if has else None
        find = menu.addAction("Find different manual online..." if has else "Find online...")
        pick = menu.addAction("Choose different PDF..." if has else "Choose PDF...")
        remove = menu.addAction("Remove manual") if has else None
        chosen = menu.exec(self.gmd_manual.mapToGlobal(pos))
        if chosen is None:
            return
        if chosen is read:
            self._gm_read_manual(g, key)
        elif chosen is find:
            self._gm_find_manual(g, key)
        elif chosen is pick:
            self._gm_choose_manual(g, key)
        elif chosen is remove:
            mm.clear_manual(key)
            self._gm_refresh_manual_button(g)

    def _gm_show_folder(self) -> None:
        g = self._gm_game()
        if g is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(g.path).parent)))

    # ---- what is known about the game -------------------------------------------------------------------------
    # ---- background art, screenshots, achievements ---------------------------------------------------------
    def _gm_set_backdrop(self, pix: QPixmap | None, fade: bool = False) -> None:
        self.gmd_view.set_art(pix, fade)  # (fade: it arrived while the page was open, so it comes in over what was there)
        self._gm_backdrop_on = pix is not None and not pix.isNull()
        self.gmd_hero.setStyleSheet(self._gm_hero_css())  # see-through while there is art behind it

    def _gm_blur_of(self, g: gm.Game) -> QPixmap | None:
        """Until real background art is found (or if there is none) the game's own cover, blown up soft, stands in for it."""
        cover = self._gm_art.get(g.id)
        return cover.scaled(32, 48, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation) if cover is not None else None

    def _gm_load_media(self, g: gm.Game) -> None:
        """Fill the game's page with its background, screenshots and achievements: what is saved shows at once, the rest is fetched in the background."""
        key = self._gm_group_of.get(g.id, g.id)  # versions of one game share them
        self._gm_media_key = key
        title = g.name
        platform = gm.LB_PLATFORM_NAMES.get(g.system, "" if g.system == gm.UNKNOWN else g.system)
        self._gm_pending = set()  # (the disc or cartridge adds itself below if it has to be fetched)
        self._gm_show_media_art(g, key, platform)
        self._gm_fetch_logo(g, key, platform)
        saved = mm.cached_backdrop(key)
        self._gm_set_backdrop(QPixmap(str(saved)) if saved else self._gm_blur_of(g))
        shots = mm.cached_screenshots(key)
        self._gm_shots_shown = len(shots)  # (these are on the page at once; only ones that arrive later fade in)
        wanted = (("back", not saved and mm.art_state(key, "back") != "off"),
                  ("shots", (not shots or any(not p.is_file() for p in shots)) and not mm.screenshots_off(key)))
        self._gm_pending |= {kind for kind, want in wanted if want}
        self._gm_pending_total = len(self._gm_pending)
        self._gm_show_shots(g, shots)
        self._gm_update_fetch()
        if (not saved or not shots or any(not p.is_file() for p in shots)) and key not in self._gm_media_busy:
            self._gm_media_busy.add(key)
            sgdb, q = self.rc_store.sgdb_key(), self.ui_q
            stop = self._gm_media_stop[key] = threading.Event()

            # The background and the screenshots are fetched side by side (and the disc or cartridge by its own thread, above), not one after
            # the other: the last one to finish says "done".
            jobs = [j for j, want in (("back", not saved), ("shots", not shots or any(not p.is_file() for p in shots))) if want]
            left, left_lock = [len(jobs)], threading.Lock()

            def finished() -> None:
                with left_lock:
                    left[0] -= 1
                    last = left[0] <= 0
                if last:
                    q.put(("games_media", key, "done", ""))

            def work_back() -> None:
                try:
                    if not stop.is_set():
                        back = mm.fetch_backdrop(key, title, platform, sgdb)
                        q.put(("games_media", key, "backdrop", str(back) if back else ""))
                except Exception:  # pictures that can't be fetched just aren't shown
                    pass
                finally:
                    finished()

            def work_shots() -> None:
                try:
                    if not stop.is_set():  # (previews arrive first, then the full-size pictures swap in)
                        def on_shots(paths) -> None:
                            q.put(("games_media", key, "shots", [str(x) for x in paths]))

                        on_shots(mm.fetch_screenshots(key, title, platform, on_update=on_shots))
                        q.put(("games_media", key, "shots_done", ""))
                except Exception:
                    pass
                finally:
                    finished()

            for fn in (work_back if j == "back" else work_shots for j in jobs):
                threading.Thread(target=fn, daemon=True).start()
        self._gm_fetch_video(g, key)
        self._gm_load_ra(g, key)

    def _gm_fetch_video(self, g: gm.Game, key: str) -> None:
        """The game's video snap from EmuMovies, looked for by itself like the pictures are: only with an EmuMovies login saved, only when the game
        has no video, and not again for a week after "none" (or at all once the player took its video away). The quality is the one chosen in
        Settings > Games. It joins the row of screenshots when it arrives."""
        if key in self._gm_video_busy or not vf.lacks(key):
            return
        self._gm_video_busy.add(key)
        self._gm_pending.add("video")
        self._gm_pending_total = max(self._gm_pending_total, len(self._gm_pending))
        self._gm_update_fetch()
        q, title, system, want = self.ui_q, g.name, g.system, vf.quality()

        def work() -> None:
            try:
                found = vf.fetch(key, title, system, want=want)
                q.put(("games_media", key, "video", str(found) if found else ""))
            except Exception:  # no video this time: the row stays as it is
                pass
            finally:
                q.put(("games_media", key, "video_done", ""))

        threading.Thread(target=work, daemon=True).start()

    def _gm_fetch_logo(self, g: gm.Game, key: str, platform: str) -> None:
        if mm.art_state(key, "logo") != "none" or (key, "logo") in self._gm_art_busy:
            return
        self._gm_art_busy.add((key, "logo"))
        q, title, sgdb = self.ui_q, g.name, self.rc_store.sgdb_key()

        def work() -> None:
            try:
                mm.fetch_logo(key, title, platform, sgdb)
            except Exception:  # not fetched: attract mode shows the name
                pass
            finally:
                q.put(("games_media", key, "art_done", "logo"))

        threading.Thread(target=work, daemon=True).start()

    def _gm_show_media_art(self, g: gm.Game, key: str, platform: str) -> None:
        """The disc (a disc game) or cartridge (a cartridge game) behind the page's cover: what is saved shows at once, else it is fetched from
        LaunchBox in the background. A system with neither, or a game LaunchBox has no picture of, just shows its cover."""
        kind = mm.media_kind(g.system)
        self.gmd_stage.set_media("", None)
        if not kind:
            return
        if (saved := mm.cached_media_art(key, kind)) is not None:
            self.gmd_stage.set_media(kind, QPixmap(str(saved)), g.system)
            return
        if mm.art_state(key, kind) == "none":
            self._gm_pending.add(kind)
        if (key, kind) in self._gm_art_busy:
            return
        self._gm_art_busy.add((key, kind))
        q, title = self.ui_q, g.name

        def work() -> None:
            try:
                found = mm.fetch_media_art(key, kind, title, platform)
                q.put(("games_media", key, kind, str(found) if found else ""))
            except Exception:  # not fetched: the cover is shown alone
                pass
            finally:
                q.put(("games_media", key, "art_done", kind))

        threading.Thread(target=work, daemon=True).start()

    def _gm_show_shots(self, g: gm.Game, paths: list[Path]) -> None:
        tiles: list[QWidget] = []
        shown = [Path(p) for p in paths if mm.shot_image(Path(p)) is not None]  # (the big picture's path: it may still be downloading)
        for i, full in enumerate(shown):
            pix = _tile_pixmap(mm.shot_image(full), SHOT_W, SHOT_H, 12)
            if pix is None:
                continue
            tile = ClickLabel()
            tile.setFixedSize(SHOT_W, SHOT_H)
            tile.setPixmap(pix)
            tile.setCursor(Qt.CursorShape.PointingHandCursor)
            tile.setToolTip("Click to see it larger")
            tile.clicked.connect(lambda i=i, name=g.name: ImagePreview(self, name, [Path(x) for x in shown], i).exec())
            tiles.append(tile)
        fresh = tiles[self._gm_shots_shown:]  # pictures that have just arrived come in; the ones already there stay as they were
        self._gm_shots_shown = max(self._gm_shots_shown, len(tiles))
        waiting = not tiles and "shots" in self._gm_pending
        if waiting:  # nothing yet but they are on their way: placeholders, so the space is not empty and then suddenly full
            for i in range(4):
                holder = Shimmer(12, shimmermath.stagger(i))
                holder.setFixedSize(SHOT_W, SHOT_H)
                tiles.append(holder)
        snap, snap_new = self._gm_sync_snap(g)  # the game's video, first in the row
        self.gmd_shots.set_tiles([snap, *tiles] if snap is not None else tiles)
        self.gmd_shots_card.setVisible(bool(tiles) or snap is not None)
        self.gmd_shots_title.setText("Video & screenshots" if snap is not None and len(tiles) else "Video" if snap is not None else "Screenshots")
        self.gmd_shots_src.setVisible(bool(tiles))  # (the LaunchBox chip is for the pictures; the video is the player's own or EmuMovies')
        for tile in fresh:
            fade_in(tile)
        if snap is not None and snap_new:
            fade_in(snap)
            snap.start()  # autoplays (silent, or with sound if the player turned it on)

    # ---- the video snap -------------------------------------------------------------------------------------------
    def _gm_sync_snap(self, g: gm.Game):
        """(the open game's video tile or None, whether it was just made). A video already playing for this game is kept as it is, so
        refilling the row (a screenshot arriving) does not restart it."""
        key = self._gm_group_of.get(g.id, g.id)
        path = mm.cached_video(key)
        identity = None
        if path is not None:
            try:
                identity = (str(path), path.stat().st_mtime_ns)
            except OSError:
                path = None
        if self._gm_snap is not None and vs.same_video(self._gm_snap.identity, identity):
            return self._gm_snap, False
        self._gm_release_snap()
        if path is None:
            return None, False
        try:
            from .video_snap import VideoSnapTile
            tile = VideoSnapTile(path, identity, vs.sound_wanted(self.gm_store.setting(vs.KEY)), SHOT_W, SHOT_H)
        except ImportError:  # no multimedia in this build: the row is just the screenshots
            return None, False
        tile.soundChanged.connect(lambda on: self.gm_store.set_setting(vs.KEY, vs.sound_value(on)))  # remembered for every game, every run
        tile.soundOn.connect(self._gm_duck_music)  # a video with sound takes over from the soundtrack player
        tile.expandRequested.connect(self._gm_expand_snap)
        self._gm_snap = tile
        return tile, True

    def _gm_duck_music(self) -> None:
        """The video's sound is starting: the soundtrack player fades out and pauses, and stays paused until the player presses play. (A
        muted video leaves the music alone.)"""
        if (fade := getattr(self, "_st_fade_out_and_pause", None)) is not None:
            fade()

    def _gm_expand_snap(self) -> None:
        tile, g = self._gm_snap, self._gm_game()
        if tile is None or g is None:
            return
        from .video_snap import VideoPreview
        VideoPreview(self, g.name, tile).exec()

    def _gm_release_snap(self) -> None:
        """Let the playing video go: its sound fades out by itself. (The tile keeps its last picture until the row is refilled.)"""
        snap, self._gm_snap = self._gm_snap, None
        if snap is not None:
            snap.release()

    def _gm_stop_fetch(self) -> None:
        """Stop looking for the open game's pictures (the one being fetched this moment finishes quietly): the placeholders and the line go."""
        stop = self._gm_media_stop.get(self._gm_media_key)
        if stop is not None:
            stop.set()
        self._gm_pending.clear()
        self._gm_settled()

    def _gm_settled(self) -> None:
        """The open game's fetching is over (what was found has been shown): drop the placeholders and the strip."""
        g = self._gm_game()
        if g is not None:
            self._gm_show_shots(g, mm.cached_screenshots(self._gm_media_key))
        self._gm_update_fetch()

    def _gm_update_fetch(self) -> None:
        """The strip under the game's name: what is still being looked for, and how many of the pictures are in."""
        if not self._gm_pending:
            self.gmd_fetch.finish()
            return
        names = {"back": "background", "disc": "disc", "cart": "cartridge", "shots": "screenshots", "video": "video"}
        words = [names[k] for k in ("back", "disc", "cart", "shots", "video") if k in self._gm_pending]
        total = max(self._gm_pending_total, len(self._gm_pending))
        what = words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]
        self.gmd_fetch.show_progress(total - len(self._gm_pending), total, f"Looking for the {what}...")

    def _gm_load_ra(self, g: gm.Game, key: str) -> None:
        card = self.gmd_ra_card
        self._gm_ra, self._gm_ra_mode = None, ""
        self.gmd_ra_strip.set_tiles([])
        self.gmd_ra_strip.setVisible(False)
        self.gmd_ra_hide.setVisible(False)
        self.gmd_ra_chip.set_url("https://retroachievements.org", "Open RetroAchievements.org")
        if not mm.ra_console_id(g.system):  # RetroAchievements has no games for this platform
            card.setVisible(False)
            return
        user, secret = apikeys.get("ra_user"), apikeys.get("ra")
        if not (user and secret):
            if self.gm_store.setting("ra_hide") == "1":
                card.setVisible(False)
                return
            self._gm_ra_mode = "connect"
            self.gmd_ra_text.setText("See this game's achievements here, and which ones you have unlocked. It needs your RetroAchievements user name and Web API key.")
            self.gmd_ra_btn.setText("Connect...")
            self.gmd_ra_btn.setVisible(True)
            self.gmd_ra_hide.setVisible(True)
            card.setVisible(True)
            return
        self._gm_ra_mode = "loading"
        self.gmd_ra_text.setText("Looking for this game's achievements...")
        self.gmd_ra_btn.setVisible(False)
        self.gmd_ra_hide.setVisible(False)
        card.setVisible(True)
        q, system, title, path = self.ui_q, g.system, g.name, g.path

        def work() -> None:
            try:
                game = mm.ra_progress(system, title, user, secret, path)
                if game is None:
                    q.put(("games_media", key, "ra", ("none", None, {})))
                    return
                from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415
                with ThreadPoolExecutor(max_workers=6) as pool:
                    paths = list(pool.map(lambda a: mm.ra_badge(a.badge, locked=not a.earned), game.achievements[:80]))
                q.put(("games_media", key, "ra", ("game", game, {a.id: str(p) for a, p in zip(game.achievements, paths) if p})))
            except mm.MediaError as exc:
                q.put(("games_media", key, "ra", ("error", str(exc), {})))
            except Exception as exc:  # anything else: say so rather than leave "looking" up for ever
                q.put(("games_media", key, "ra", ("error", f"Couldn't read the achievements: {exc}", {})))

        threading.Thread(target=work, daemon=True).start()

    def _gm_show_ra(self, state: str, data, badges: dict) -> None:
        card = self.gmd_ra_card
        if state == "none":  # nothing on RetroAchievements for this game: no card at all
            self._gm_ra_mode = ""
            card.setVisible(False)
        elif state == "error":
            self._gm_ra_mode = "error"
            self.gmd_ra_text.setText(str(data))
            self.gmd_ra_btn.setText("Change key...")
            self.gmd_ra_btn.setVisible(True)
        else:
            game: mm.RaGame = data
            self._gm_ra, self._gm_ra_mode = game, "game"
            got, total = game.earned, len(game.achievements)
            points, all_points = game.points
            line = f"{got} of {total} unlocked  ·  {points:,} of {all_points:,} points"
            self.gmd_ra_text.setText(line + ("  ·  Complete!" if total and got == total else ""))
            self.gmd_ra_btn.setVisible(False)  # the chip above opens the game's page
            self.gmd_ra_chip.set_url(game.url, "Open this game on RetroAchievements")
            tiles: list[QWidget] = []
            for a in game.achievements:
                tile = ClickLabel()
                tile.setFixedSize(BADGE, BADGE)
                path = badges.get(a.id)
                pix = _tile_pixmap(Path(path), BADGE, BADGE, 14, dim=not a.earned) if path else None
                if pix is not None:
                    tile.setPixmap(pix)
                else:
                    tile.setText("?")
                    tile.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    T.bind_css(tile, lambda: f"background: {T.input.name()}; border: 1px solid {T.card_border.name()}; border-radius: 14px; color: {T.fg3.name()};")
                when = f"  ·  unlocked {a.date[:10]}" if a.earned and a.date else ""
                tile.setToolTip(f"{a.title}\n{a.description}\n{a.points} point{'s' if a.points != 1 else ''}{when}" + ("  ·  hardcore" if a.hardcore else ""))
                tile.setCursor(Qt.CursorShape.PointingHandCursor)
                tile.clicked.connect(lambda aid=a.id: QDesktopServices.openUrl(QUrl(f"https://retroachievements.org/achievement/{aid}")))
                tiles.append(tile)
            self.gmd_ra_strip.set_tiles(tiles)
            self.gmd_ra_strip.setVisible(bool(tiles))
        card.setVisible(self._gm_ra_mode != "")

    def _gm_ra_hide(self) -> None:
        self.gm_store.set_setting("ra_hide", "1")
        self.gmd_ra_card.setVisible(False)

    def _gm_ra_button(self) -> None:
        if self._gm_ra_mode in ("connect", "error"):
            if RetroAchievementsDialog(self).exec() == QDialog.DialogCode.Accepted:
                g = self._gm_game()
                if g is not None:
                    self._gm_load_ra(g, self._gm_media_key)

    def _gm_apply_details(self) -> None:
        g = self._gm_game()
        if g is None:
            return
        d = self._gm_details.get(g.id) or gm.Details()
        self.gmd_about.setText(d.overview or "No description was found for this game.")
        self.gmd_lb_chip.setVisible(bool(d.overview))
        self._gm_apply_facts(g, d)

    def _gm_apply_facts(self, g: gm.Game, d: gm.Details | None) -> None:
        d = d or gm.Details()
        played = f"{g.play_count} time{'s' if g.play_count != 1 else ''}" if g.play_count else ""
        session = f"Last session {gm.fmt_playtime(g.last_session)}" if g.last_session else ""
        released, genre = g.year or d.released, g.genre or d.genres
        dump_text, dump_level = dumpstatus.describe(self._gm_dumps.get(g.id))  # (is the file a known good dump: blank until it has been checked)
        self.gmd_tiles["released"].set_value(released)
        self.gmd_tiles["playtime"].set_value(gm.fmt_playtime(g.play_seconds) if g.play_seconds else "", "\n".join(x for x in (f"Played {played}" if played else "", session) if x))
        self.gmd_tiles["last"].set_value(_when(g.last_played))
        self.gmd_tiles["genre"].set_value(genre)
        self.gmd_facts.set_facts([  # (the release, play time, last play and genre are on the card at the top)
            ("DEVELOPER", g.developer or d.developers, None), ("PUBLISHER", g.publisher or d.publishers, None),
            ("PLATFORM", g.system, None), ("REGION", g.region, None), ("FORMAT", g.kind, None), ("DISCS", str(g.discs) if g.discs > 1 else "", None),
            ("SIZE", fmt_size(g.size) if g.size else "", None), ("PLAYED", played, None), ("LAST SESSION", gm.fmt_playtime(g.last_session) if g.last_session else "", None),
            ("DUMP", dump_text, {"ok": T.ok, "warn": T.warn, "bad": T.bad}.get(dump_level)),
            ("FILE", break_path(g.path), None)])  # (wrapped at its separators: a long path runs off the card otherwise)
