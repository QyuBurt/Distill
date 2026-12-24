"""The main window: layout, sidebar navigation and theming."""
from __future__ import annotations

import sys
import os
import queue
import shutil
import threading
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QRect, QSize, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QCursor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QLineEdit,
    QApplication, QButtonGroup, QCheckBox, QFrame,
    QHBoxLayout, QLabel, QMainWindow, QMessageBox,
    QPushButton, QScrollArea, QSplitter,
    QVBoxLayout, QWidget,
)

from ..constants import APP_NAME, APP_VERSION, RVZ_MAX_LEVEL
from ..layout import CONFIG_DIR, LOGS_DIR
from ..downloads import DownloadRunner, load_logins, LOGINS
from ..netrules import load_rules
from ..ytdlp import load_settings as load_ytdlp_settings
from ..orgpages import ORG_PAGES
from . import boot_splash
from ..pagesummary import workflow_summary
from ..runview import DL, FETCH, RunFacts, bar_jobs, controls, view_of
from .update_prompt import UpdatePromptMixin
from .perf import LruDict
from ..torbox import torbox_key
from .. import debrid
from ..system import resolve_tool_path
from ..tools import (
    AnyPS5Manager, ChdmanManager, DolphinToolManager, FfmpegManager, MaxCsoManager,
    HactoolnetManager, NscbManager, NupManager, PkgExtractorManager, PkgToAnyPs5Manager, Ps3QddManager,
    XdvdfsManager, YtdlpManager, ZArchiveManager,
)
from .dialogs import TorBoxDownloadsDialog
from .download_page import DownloadMixin
from .dropglow import DropGlowFilter
from .dropper import DropMixin
from .feedback import FeedbackMixin
from .icon import make_app_icon
from .models import DlModel, DlProxy
from .monitor import ResourceMonitor
from .now_playing import NowPlaying
from .nav import CENTERED_PAGES, column_width, FILL_PAGES, NAV_GROUPS, PAGE_CHIP, PAGE_DETAIL, PAGE_INFO
from .organize_page import OrganizeMixin
from .patch_view import PatchViewMixin
from ..preview import TARGETS as PREVIEW_MODES
from .convert_hub import ConvertHubMixin
from .preview_row import PreviewMixin
from .emulator_page import EmulatorMixin
from .games_page import GamesMixin
from .recomp_page import RecompMixin
from . import persist, msgbox
from .persist import PersistMixin
from ..mediaqueue import PlayQueue
from ..mediastore import MediaStore
from .soundtrack_page import SoundtrackMixin
from .resonance import ResonanceMixin
from .switch_page import SwitchMixin
from .run_panel import OptionsFit, RunMixin
from .settings_page import SettingsMixin
from .state import _which_any, DOWNLOAD_TOOLS, LABEL_W, OrgState, TabUI, TOOLS
from .attract_ctl import AttractMixin
from .theme import T
from .tooltips import TooltipWrapper
from . import icons, motion
from .widgets import (ThemeWipe, AuraButton, Banner, Card, EdgeHotZone, Expander, GearButton, hint, IconButton, Logo, NavButton,
                      NavHeader, PathRow, PressButton, RunBar, ScrollRefit, SideCard, SideHost, SideShadow, SizedStack, ToolMarkers, ToolRow)

if TYPE_CHECKING:
    from ..batch import BatchRunner
    from ..models import Config


# the Start button's text for each conversion page: "Start" and what the page does, in the same words as its title
START_LABELS = {
    "chd": "Start CHD compression", "cso": "Start CSO compression", "ps3": "Start PS3 conversion",
    "pkg": "Start PS4 PKG extraction", "pkg5": "Start PS5 PKG extraction", "rvz": "Start RVZ compression",
    "xbox": "Start Xbox repack", "zar": "Start ZAR compression",
}
# ...and what it says while that page's run is going (the button is greyed out then, so it reads as a status)
BUSY_LABELS = {
    "chd": "Compressing...", "cso": "Compressing...", "rvz": "Compressing...", "zar": "Compressing...",
    "ps3": "Converting...", "pkg": "Extracting...", "pkg5": "Extracting...", "xbox": "Repacking...",
    "dl": "Downloading...", "sound": "Saving...",
}


class DistillWindow(AttractMixin, DropMixin, RunMixin, OrganizeMixin, PatchViewMixin, DownloadMixin, SoundtrackMixin, ResonanceMixin, GamesMixin, RecompMixin, EmulatorMixin, ConvertHubMixin, PreviewMixin, SwitchMixin, SettingsMixin, FeedbackMixin, PersistMixin, UpdatePromptMixin,
                     QMainWindow):
    MODES = ("chd", "rvz", "cso", "pkg", "pkg5", "zar", "ps3", "xbox")  # pkg5: the PS5 page, which runs the "pkg" engine mode
    SIDEBAR_WIDTH = 268
    CARD_GAP = 12  # space around the floating sidebar and command bar
    FOOTER_H = 64  # sidebar footer and command bar share this height so their top borders line up
    PAGE_MARGIN = 28

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {APP_VERSION}")
        self.setWindowIcon(make_app_icon())
        self._base_title = self.windowTitle()  # the title bar shows progress in front of this while a run is going
        self._tray = None
        self._persist_setup()
        self._why_setup()
        self._aura_setup()
        self._tip_filter = TooltipWrapper(self)  # long tooltips wrap instead of running across the screen
        QApplication.instance().installEventFilter(self._tip_filter)
        self.resize(1240, 880)
        self.setMinimumSize(1000, 600)
        self.setAcceptDrops(True)  # .torrent files and magnet links dropped on the Download page
        self._drop_glow = DropGlowFilter(self)  # the glowing, softened window while something is dragged over it

        self.is_processing = False
        self.is_paused = False
        self._stopping = False
        self.pause_event = threading.Event()
        self.pause_event.set()
        self.runner: BatchRunner | None = None  # the conversion (or other tool job) run: one at a time
        self._last_cfg: Config | None = None
        self._work = (0, 0)  # (bytes done, bytes to do) from the runner
        self._samples: deque[tuple[float, int]] = deque(maxlen=12)  # (active seconds, bytes done)
        self._t0: float | None = None
        self._paused_total, self._pause_t, self._eta_tick = 0.0, None, 0.0
        # The download run (games, soundtracks) has a state of its own, so a download and a conversion can go at the same time.
        self.dl_runner: DownloadRunner | None = None
        self.dl_paused = False
        self.dl_stopping = False
        self.dl_pause_event = threading.Event()
        self.dl_pause_event.set()
        self._dl_t0: float | None = None
        self._dl_paused_total, self._dl_pause_t, self._dl_eta_tick = 0.0, None, 0.0
        self._dl_page, self._dl_label, self._dl_prog_text = "dl", "Downloading...", "Download Progress: 0 / 0"
        self._settings_visible = True
        self._folded_pages: set[str] = set()  # pages whose options the person folded away: each page keeps its own choice (and it is remembered)
        self._theming = False
        self._qss = ""
        self.ui_q: queue.SimpleQueue = queue.SimpleQueue()
        self.sys_threads = os.cpu_count() or 4
        self._tasks: dict[int, list[int]] = {}  # log task id -> [first block, line count]

        # tool paths: one setting per tool, mirrored in every page that shows it
        self._tool_rows: dict[str, list[ToolRow]] = {key: [] for key in TOOLS}
        self._auto: dict[str, str] = {key: _which_any(names) for key, (_n, names) in TOOLS.items()}  # last value the app (not the user) put in the box
        self._auto_ps3_keys = ""
        self._pending_tools = set(TOOLS) - set(DOWNLOAD_TOOLS)  # the conversion tools the Start button waits for
        self._pending_dl = set(DOWNLOAD_TOOLS)  # yt-dlp / ffmpeg still being checked
        self._installing: set[str] = set()  # ... and those being downloaded right now
        self._ready_memo: dict[str, tuple[str, bool, float]] = {}  # tool -> (path as typed, is there a runnable copy, when it was looked)
        self._dots_soon_timer: QTimer | None = None
        self._tools_online: set[str] = set()  # tools whose check for a newer release has been made this session (see _ensure_tools_online)

        self.current_page = "recomps"  # opens on PC Recomps; a saved page from the last run still wins
        self.tabs: dict[str, TabUI] = {}
        self._make_settings_widgets()
        self._sw_make_widgets()  # before Settings is built: the key files are shown there
        self.nav_items: dict[str, NavButton] = {}
        self.nav_groups: dict[str, dict] = {}

        # Organisation pages share one folder; each tool keeps its own results and options
        self.org: dict[str, OrgState] = {}
        self.org_busy = False
        self._org_stop = threading.Event()
        self._org_sources: list[PathRow] = []
        self._org_recursive: list[QCheckBox] = []

        # Download page
        self.dl_remember = load_logins()  # logins are asked for when a download starts
        load_rules()  # speed limit, schedule and per-site limits
        load_ytdlp_settings()  # video-site quality
        self._dl_token = 0  # bumped by every Fetch, so late replies for an old list are ignored
        self._st_token = 0  # same for the Soundtracks page's searches
        self._st_rows: list = []  # its games, one SoundRow each
        self._st_player = None  # the preview player, made on first use
        self._st_output = None
        self.pq = PlayQueue()  # what is playing and what is up next (see mediaqueue.py)
        self._st_art_cache: LruDict = LruDict()  # cover address -> QPixmap
        self._st_art_loading: set = set()
        self.media_store = MediaStore()  # the Media page's library, saved track lists and audio cache
        self._dl_next: list[int] = []  # rows lined up to start when the current run ends
        self._dl_epoch = 0  # bumped whenever rows are renumbered, so a slow start-up disk scan can't mark the wrong ones
        self._dl_cleared = False  # the person emptied the list (so the saved copy goes too)
        self._dl_samples: deque[tuple[float, int]] = deque()
        self.dl_model, self.dl_proxy = DlModel(), DlProxy()
        self.dl_proxy.setSourceModel(self.dl_model)
        self._dl_filter_timer = QTimer(self)
        self._dl_filter_timer.setSingleShot(True)
        self._dl_filter_timer.setInterval(250)  # debounce: one rebuild after typing pauses
        self._dl_filter_timer.timeout.connect(self._dl_apply_filter)
        self._dl_save_timer = QTimer(self)
        self._dl_save_timer.setSingleShot(True)
        self._dl_save_timer.setInterval(1500)
        self._dl_save_timer.timeout.connect(self._dl_save_session)

        boot_splash.advance(0.08)
        self._build_ui()
        boot_splash.advance(0.92)
        self._apply_theme()
        boot_splash.advance(0.97)
        self._dl_restore_session()
        self._first_run = not persist.SETTINGS_FILE.exists() and not any(CONFIG_DIR.glob("distill_*.json"))
        self._settings_restore()
        QTimer.singleShot(600, self._maybe_whats_new)
        QTimer.singleShot(2500, self._update_check_start)  # asks GitHub in the background; prompts only if a newer release exists
        self.start_btn.setEnabled(False)  # enabled once the tool checks have finished
        self._poll = QTimer(self)
        self._poll.timeout.connect(self._poll_events)
        self._poll.start(50)
        QApplication.styleHints().colorSchemeChanged.connect(lambda *_: QTimer.singleShot(60, self._apply_theme))
        # ONE thread reports what is already on disk and goes nowhere near the network: the check for newer releases (14 requests to
        # GitHub, and the downloads) happens when a tool is first needed (_ensure_tools_online), not at launch
        managers = (ChdmanManager, DolphinToolManager, MaxCsoManager, PkgExtractorManager,
                    PkgToAnyPs5Manager, ZArchiveManager, Ps3QddManager, XdvdfsManager, AnyPS5Manager,
                    NscbManager, HactoolnetManager, NupManager, YtdlpManager, FfmpegManager)
        threading.Thread(target=self._tools_offline, args=(managers,), daemon=True, name="tools-offline").start()

    def _tools_offline(self, managers) -> None:
        for manager in managers:
            try:
                manager(self.ui_q.put).run(online=False)
            except Exception:  # noqa: BLE001  (run() ends with its own ready event; one bad tool folder must not hold up the others)
                pass

    def _apply_theme(self, palette: bool = True) -> None:
        if self._theming:
            return
        if getattr(self, "_applied_dark", None) is T.dark:
            # This look is already on. The echoes of our own change (the palette / colour-scheme events that arrive a moment later) used to
            # run the whole restyle a second time. All that can have drifted is the app palette (Qt resets it on a scheme event): put it back.
            self._theming = True
            try:
                if palette:
                    self._apply_palette()
            finally:
                self._theming = False
            return
        self._theming = True
        marks = self._theme_marks = [("start", time.perf_counter())]
        try:
            T.refresh()
            if palette:
                self._apply_palette()
            marks.append(("palette", time.perf_counter()))
            qss = self._qss_cache.get(T.dark) or self._qss_cache.setdefault(T.dark, T.qss())  # built once per look
            if qss != self._qss:
                self._qss = qss
                # On the window, not the app. An app-wide sheet change re-styles every styled widget AND, for each one, everything
                # inside it again (about 9,000 widgets x their depth: 20 s). A window's sheet walks its own tree about twice.
                # (Dialogs and menus are children of the window, so they get it too.)
                QApplication.instance().setStyleSheet("")
                self.setStyleSheet(qss)
            marks.append(("app sheet", time.perf_counter()))
            T.restyle()  # widgets that were given colours of their own when they were built
            marks.append(("bound", time.perf_counter()))
            self._remap_item_colours()  # text colours stored on list rows when they were made
            marks.append(("rows", time.perf_counter()))
            for nav in self.nav_items.values():
                nav.update()
            if hasattr(self, "settings_nav"):
                self.settings_nav.update()
            for header in (g["header"] for g in self.nav_groups.values()):
                header.update()
            self.centralWidget().update()
            if hasattr(self, "run_bar"):
                self.run_bar.update()
            if hasattr(self, "logo"):
                self.logo.refresh_theme()  # the bright icon in the light look, the dark one in the dark look
            self.setWindowIcon(make_app_icon())
            if hasattr(self, "_log_hl"):
                self._log_hl.refresh_colours()
            if hasattr(self, "now_playing"):
                self.now_playing.refresh_theme()
            marks.append(("misc", time.perf_counter()))
            self._applied_dark = T.dark
        finally:
            self._theming = False

    def _remap_item_colours(self) -> None:
        """Rows in the lists carry text colours of their own (a game's name, a status, a Disc header), set when the row was
        made. Move each from the old look's colour to the new look's, or light-grey dark-theme text stays on a white list.

        Only the lists on screen are walked now. A list on a page nobody can see (the games library, the queue, the findings) is walked
        when it is first shown, if the look has changed since it was last done: the walk visits every row of every column."""
        from PySide6.QtWidgets import QTreeWidget
        for tree in self.findChildren(QTreeWidget):
            if tree.isVisible():
                self._remap_tree(tree)
            else:
                if getattr(tree, "_remapped_dark", None) is T.dark:
                    continue  # it already has this look's colours
                if not getattr(tree, "_remap_catcher", False):
                    tree._remap_catcher = True
                    tree.installEventFilter(self._tree_catcher())

    def _tree_catcher(self):
        catcher = getattr(self, "_tree_catch", None)
        if catcher is None:
            win = self

            class _TreeCatch(QObject):
                def eventFilter(self, obj, event):
                    if event.type() == QEvent.Type.Show and getattr(obj, "_remapped_dark", None) is not T.dark:
                        win._remap_tree(obj)
                    return False

            catcher = self._tree_catch = _TreeCatch(self)
        return catcher

    def _remap_tree(self, tree) -> None:
        from PySide6.QtGui import QBrush
        from PySide6.QtWidgets import QTreeWidgetItemIterator
        was = tree.blockSignals(True)  # recolouring is not an edit: keep itemChanged handlers out of it
        try:
            if getattr(tree, "_remapped_dark", None) is not None or getattr(self, "_applied_dark", None) is not None:
                cols = range(tree.columnCount())
                it = QTreeWidgetItemIterator(tree)
                while (item := it.value()) is not None:
                    for col in cols:
                        brush = item.foreground(col)
                        if brush.style() != Qt.BrushStyle.NoBrush and (new := T.remap(brush.color())) is not None:
                            item.setForeground(col, QBrush(new))
                    it += 1
        finally:
            tree.blockSignals(was)
        tree._remapped_dark = T.dark
        tree.viewport().update()

    _qss_cache: dict = {}

    def _apply_palette(self) -> None:
        """The Qt palette for native pieces (message boxes, file dialogs, menus) and for the areas the style sheet leaves to it,
        such as the background behind a scrolled page. It must go in BEFORE the style sheet: the sheet saves each widget's
        palette as it styles it, so a palette set afterwards leaves those widgets on the old theme's colours."""
        if QApplication.instance().palette() != (pal := T.palette()):
            QApplication.instance().setPalette(pal)

    def _sync_logo_tip(self) -> None:
        tip = "Switch to light theme" if T.dark else "Switch to dark theme"
        self.logo.setToolTip(tip)
        btn = getattr(self, "theme_btn", None)
        if btn is not None:  # the visible switch: shows what you get, not what you have
            btn.name = "sun" if T.dark else "moon"
            btn.setToolTip(tip)
            btn.update()
        box = getattr(self, "theme_box", None)
        if box is not None and box.isChecked() != T.dark:  # the Settings checkbox follows a change made anywhere else
            box.blockSignals(True)
            box.setChecked(T.dark)
            box.blockSignals(False)

    def _toggle_theme(self) -> None:
        """Dark <-> light. The window as it is now is photographed and laid over the new look, then wiped away from the top left
        to the bottom right (no wipe when motion is reduced). With DISTILL_THEME_TIMING=1 in the environment, where the time went is
        appended to theme_timing.txt in the logs folder."""
        if getattr(self, "_wipe", None) is not None:
            return  # one change at a time
        marks = [("start", time.perf_counter())]
        wipe = None
        if motion.on() and self.isVisible() and not self.isMinimized():
            wipe = ThemeWipe(self, self.grab(), self._wipe_done)
            self._wipe = wipe
            wipe.show()
            wipe.raise_()
            marks.append(("photograph", time.perf_counter()))
        T.dark = not T.dark
        self.setUpdatesEnabled(False)  # one repaint at the end, not one per restyled widget
        try:
            self._apply_theme()
            marks.append(("restyle", time.perf_counter()))
            self._tint_title_bar()
            marks.append(("title bar", time.perf_counter()))
        finally:
            self.setUpdatesEnabled(True)
        self._sync_logo_tip()
        self._persist_soon()
        if wipe is not None:
            wipe.start()
        else:
            self._theme_refill()
        marks.append(("finish", time.perf_counter()))
        self._log_theme_timing(marks)

    def _widget_census(self) -> str:
        """For DISTILL_THEME_TIMING: how many widgets each page holds, how many of them have been polished (the app sheet re-styles only
        those) and how many carry a style sheet of their own."""
        from PySide6.QtWidgets import QWidget
        a = Qt.WidgetAttribute.WA_WState_Polished
        lines = []
        tot = pol = own = 0
        for key, page in list(self.pages.items()) + [("(rest of window)", self)]:
            ws = page.findChildren(QWidget)
            n, p, o = len(ws), sum(1 for w in ws if w.testAttribute(a)), sum(1 for w in ws if w.styleSheet())
            lines.append(f"    {key}: {n} widgets, {p} polished, {o} with their own sheet")
            if key != "(rest of window)":
                tot, pol, own = tot + n, pol + p, own + o
        all_w = QApplication.allWidgets()
        lines.append(f"    pages total: {tot} widgets, {pol} polished, {own} own sheets; app has {len(all_w)} widgets, "
                     f"{sum(1 for w in all_w if w.testAttribute(a))} polished, {sum(1 for w in all_w if w.styleSheet())} with sheets, "
                     f"window sheet {len(self.styleSheet())} chars")
        return "\n".join(lines) + "\n"

    def _log_theme_timing(self, marks: list[tuple[str, float]]) -> None:
        if not os.environ.get("DISTILL_THEME_TIMING"):
            return
        parts = [f"{name} {1000 * (t - before):.0f} ms" for (_n, before), (name, t) in zip(marks, marks[1:])]
        inner = getattr(self, "_theme_marks", None) or []
        if inner:
            parts.append("[" + ", ".join(f"{name} {1000 * (t - before):.0f} ms" for (_n, before), (name, t) in zip(inner, inner[1:])) + "]")
        stale = len(T._stale)
        census = self._widget_census()
        try:
            with open(LOGS_DIR / "theme_timing.txt", "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%H:%M:%S')}  to {'dark' if T.dark else 'light'}: {', '.join(parts)}, total {1000 * (marks[-1][1] - marks[0][1]):.0f} ms "
                        f"({stale} widgets waiting for their page)\n")
                f.write(census)
        except OSError:
            pass

    _REFILLS = {"emus": ("_em_fill", "_em_refresh_detail"), "recomps": ("_rc_fill", "_rc_refresh_detail")}

    def _theme_refill(self, page: str | None = None) -> None:
        """The Emulators and PC Recomps cards are coloured from the theme when they are filled, so they are filled again after a change of
        look: but only the page on screen. The other waits (`_refill_waiting`) and is filled when it is opened."""
        here = page or self.current_page
        waiting = self.__dict__.setdefault("_refill_waiting", set())
        if page is None:  # a change of look: every other page is now out of date
            waiting.update(p for p in self._REFILLS if p != here)
        waiting.discard(here)
        for refill in self._REFILLS.get(here, ()):
            try:
                getattr(self, refill)()
            except Exception:
                pass

    def _wipe_done(self) -> None:
        self._wipe = None
        self._theme_refill()  # after the sweep, so it starts at once

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not getattr(self, "_title_tinted", False):
            self._title_tinted = True
            self._tint_title_bar()
            QTimer.singleShot(0, lambda: self.setWindowIcon(make_app_icon()))  # again once the native window exists: the taskbar sometimes missed the first one

    def _tint_title_bar(self) -> None:
        """Windows 10/11: ask for a title bar to match the theme, and on Windows 11 colour it like the sidebar. Best effort: a
        failure leaves the normal title bar."""
        if sys.platform != "win32":
            return
        try:
            import ctypes
            from ctypes import wintypes

            hwnd = wintypes.HWND(int(self.winId()))
            dwm = ctypes.windll.dwmapi

            def set_attr(attr: int, value: int) -> None:
                v = ctypes.c_int(value)
                dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))

            set_attr(20, 1 if T.dark else 0)  # DWMWA_USE_IMMERSIVE_DARK_MODE
            c = T.bg  # the same colour as the page, so the title bar melts into it
            set_attr(35, c.red() | (c.green() << 8) | (c.blue() << 16))  # DWMWA_CAPTION_COLOR (Windows 11)
            set_attr(36, T.fg.red() | (T.fg.green() << 8) | (T.fg.blue() << 16))  # DWMWA_TEXT_COLOR
        except Exception:
            pass

    def changeEvent(self, event) -> None:
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.ThemeChange) and not self._theming \
                and QApplication.instance().palette() != T.palette():  # (a palette that is already ours is the echo of our own change: nothing to redo)
            QTimer.singleShot(0, self._apply_theme)
        super().changeEvent(event)

    def _info(self, title: str, text: str) -> None:
        msgbox.information(self, title, text)

    def _warn(self, title: str, text: str) -> None:
        msgbox.warning(self, title, text)

    def _error(self, title: str, text: str) -> None:
        msgbox.critical(self, title, text)

    def _ask(self, title: str, text: str) -> bool:
        yes, no = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No
        return msgbox.question(self, title, text, yes | no, yes) == yes

    @staticmethod
    def _clean(text: str) -> str:
        return text.strip(" \"'")

    def closeEvent(self, event) -> None:
        if self.org_busy and not self._ask(
                "Confirm exit", "Games are still being moved into folders.\n\nExit anyway? (Use Undo Last Run "
                                "next time to reverse a half-finished run.)"):
            event.ignore()
            return
        if self.is_processing and not self._ask(
                "Confirm exit", "A batch is currently running!\n\nClosing now will instantly abort it. "
                                "Active conversions are stopped and partial files deleted. Are you sure?"):
            event.ignore()
            return
        if self.dl_runner is not None and not self._ask(
                "Confirm exit", "A download is currently running!\n\nClosing now will stop it. "
                                "Partly downloaded files are kept and resume next time. Are you sure?"):
            event.ignore()
            return
        if self.is_processing and self.runner:  # both questions are asked first, so saying no to either leaves everything running
            self.runner.shutdown()
        if self.dl_runner is not None:
            self.dl_runner.shutdown()
        self._settings_save()
        self._dl_save_session()
        event.accept()
        # No self.hide() either: hiding a window runs every app-wide event filter, and the crash log shows an access violation inside one
        # (dropglow.py) at exactly this point. The process ends on the next lines and takes the window with it.
        # No QApplication.processEvents() here. It ran Qt code (every event filter, deferred deletes) on windows that were already being
        # torn down, and it is where Distill.pyw's crash log recorded a Windows access violation again and again. Nothing after this line
        # needs the event loop: everything was saved above, and the process ends on the next line.
        from ..app import _hard_exit  # imported here: app.py imports this window
        self._attract_stop()  # (its app-wide event filter must not outlive the window)
        _hard_exit(0)  # worker threads may still be inside a (non-interruptible) extraction. TerminateProcess, not os._exit: os._exit still runs
        # every DLL's shutdown code (Qt's, libtorrent's), which is the access violation the crash log shows here

    def _build_ui(self) -> None:
        self._build_settings_dialog()  # tool paths and download options live here, not on each page
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        body = self._body = SideHost()  # the sidebar and the page; the run bar sits under both
        outer.addWidget(body, 1)
        self.run_bar = RunBar()  # while a job runs and another page is showing: what it is and how far it has got
        self.run_bar.clicked.connect(self._run_bar_clicked)
        self.run_bar.hide()
        outer.addWidget(self.run_bar)
        root = QHBoxLayout(body)
        root.setContentsMargins(0, self.CARD_GAP, 0, self.CARD_GAP)
        root.setSpacing(0)
        self._side_dock = QWidget()  # keeps the sidebar's room open beside the page; closes up in compact mode
        self._side_dock.setFixedWidth(self.CARD_GAP + self.SIDEBAR_WIDTH)
        root.addWidget(self._side_dock)
        self._side = self._build_sidebar()  # a floating card, placed by hand over the body (see _place_sidebar)
        self._side.setParent(body)
        self._side_setup(body)

        content = self._page_host = QWidget()  # the room for the page; the frosted sidebar blurs what this shows behind it
        root.addWidget(content, 1)
        # The page's own column sits in it: as wide as the room, except on the form pages (see nav.CENTERED_PAGES), which keep to a column of
        # a respectable width in the middle (see _show_page).
        self._page_row = QHBoxLayout(content)
        self._page_row.setContentsMargins(0, 0, 0, 0)
        self._page_row.setSpacing(0)
        self._page_row.addStretch(0)
        column = self._page_column = QWidget()
        self._page_row.addWidget(column, 1000)
        self._page_row.addStretch(0)
        col = QVBoxLayout(column)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)

        # header: page title and blurb, and the settings fold-away
        header = QWidget()
        hl = QHBoxLayout(header)
        hl.setContentsMargins(self.PAGE_MARGIN, 22, self.PAGE_MARGIN, 10)
        titles = QVBoxLayout()
        titles.setSpacing(4)
        self.page_chip = QLabel()  # the small label above the title: what kind of tool this is
        self.page_chip.setObjectName("chip")
        titles.addWidget(self.page_chip, 0, Qt.AlignmentFlag.AlignLeft)
        self.page_title = QLabel()
        self.page_title.setObjectName("pageTitle")
        self.page_blurb = QLabel()
        self.page_blurb.setObjectName("muted")
        self.page_blurb.setWordWrap(True)
        titles.addWidget(self.page_title)
        titles.addWidget(self.page_blurb)
        hl.addLayout(titles, 1)
        self.settings_btn = QPushButton("Hide options")
        self.settings_btn.setToolTip("Fold away this page's options to give the log more room")
        self.settings_btn.setIconSize(QSize(icons.CHEVRON_PX, icons.CHEVRON_PX))
        T.bind(self.settings_btn, self._sync_options_btn)
        self.settings_btn.clicked.connect(self._options_clicked)
        hl.addWidget(self.settings_btn, 0, Qt.AlignmentFlag.AlignTop)
        col.addWidget(header)
        self.page_header = header  # Distill Resonance has a header of its own (see _show_page)
        self.banner = Banner()  # notices that only need a glance; shown between the title and the page
        banner_wrap = QWidget()
        bw = QHBoxLayout(banner_wrap)
        bw.setContentsMargins(self.PAGE_MARGIN, 0, self.PAGE_MARGIN, 8)
        bw.addWidget(self.banner)
        col.addWidget(banner_wrap)

        # settings (top) and the live run panel (bottom) share the space through a splitter
        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(10)
        self.stack = SizedStack()
        self.perf_slots: dict[str, QVBoxLayout] = {}  # each tool page's bottom slot: the shared Performance card moves into the one showing
        total = len(self.MODES) + len(ORG_PAGES) + 7  # page builds, for the start-up logo's fill (boot_splash.advance)
        built = [0]

        def built_one() -> None:
            built[0] += 1
            boot_splash.advance(0.12 + 0.78 * built[0] / total)

        self.pages: dict[str, QWidget] = {}
        for mode in self.MODES:
            self.pages[mode] = self._build_tab(mode)
            built_one()
        for org_page in ORG_PAGES:
            self.pages[org_page.key] = self._build_org_page(org_page)
            built_one()
        for key, build in (("dl", self._build_dl_page),
                           ("sound", self._build_sound_page),  # after the download page: it shares that page's Save-to folder
                           ("switch", self._build_switch_page),
                           ("games", self._build_games_page),
                           ("recomps", self._build_recomp_page),
                           ("emus", self._build_emulator_page),
                           ("convert", self._build_convert_page)):  # after the Settings tool rows exist: its cards read their state
            self.pages[key] = build()
            built_one()
        for page in self.pages.values():
            self.stack.addWidget(page)
        self.perf = self._build_perf_card()
        inner = QWidget()
        il = QVBoxLayout(inner)
        il.setContentsMargins(0, 0, 10, 4)
        il.setSpacing(10)
        il.addWidget(self.stack)
        self._inner_lay = il  # (Distill Resonance gives the stack all the room: its lists run the full length of the window)
        self.perf.setParent(inner)  # lives inside the showing page's right column (see _place_perf)
        self.perf.hide()
        self.perf.header.setChecked(False)  # threads, disk mode and temp folder are set once and left: folded, with a line saying what they are set to
        il.addStretch(1)
        self.settings_scroll = QScrollArea()
        self.settings_scroll.setWidgetResizable(True)
        self.settings_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.settings_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.settings_scroll.setWidget(inner)
        self._scroll_refit = ScrollRefit(self.settings_scroll)  # (no scrollbar for a height the page no longer needs)
        self.splitter.addWidget(self.settings_scroll)
        self.splitter.addWidget(self._build_run_panel())
        self.splitter.setStretchFactor(0, 0)  # the options pane keeps the height of its cards (_fit_options_pane); the log takes the rest
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([640, 260])
        self._splitter_user = False  # set when the person drags the handle: from then on the pane is only ever shrunk to fit
        self.splitter.splitterMoved.connect(lambda *_: setattr(self, "_splitter_user", True))
        self.settings_scroll.widget().installEventFilter(OptionsFit(self))
        wrap = QWidget()
        wl = QVBoxLayout(wrap)
        wl.setContentsMargins(self.PAGE_MARGIN, 0, self.PAGE_MARGIN - 8, 14)
        wl.addWidget(self.splitter)
        col.addWidget(wrap, 1)

        # command bar
        bar = QWidget()
        bar.setObjectName("commandBar")
        bl = QHBoxLayout(bar)
        bar.setFixedHeight(self.FOOTER_H)
        bl.setContentsMargins(16 - AuraButton.GLOW, 2, 16, 2)  # the glow needs room
        bl.setSpacing(10)
        self.start_btn = AuraButton("Start batch conversion")  # drifting gradient and glow while a batch runs
        self.start_btn.clicked.connect(self._start_processing)
        self.pause_btn = PressButton("Pause")
        self.pause_btn.set_symbols({"Pause": "pause", "Resume": "play"})  # symbols: their words are in the tooltips (Ctrl+P / Ctrl+.)
        self.pause_btn.setFixedSize(64, 40)
        self.pause_btn.setEnabled(False)
        self.pause_btn.clicked.connect(self._toggle_pause)
        self.stop_btn = PressButton("Stop", danger=True)
        self.stop_btn.set_symbols({"Stop": "stop"})
        self.stop_btn.setFixedSize(64, 40)
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._stop_run)
        bl.addWidget(self.start_btn, 3)
        bl.addWidget(self.pause_btn, 1, Qt.AlignmentFlag.AlignVCenter)
        bl.addWidget(self.stop_btn, 1, Qt.AlignmentFlag.AlignVCenter)
        self.markers = ToolMarkers()  # yt-dlp / ffmpeg / default downloader: red, blinking amber, green
        self.markers.clicked.connect(self._marker_clicked)  # TorBox, once it has a key, is a chip that lists the account
        bl.addWidget(self.markers, 0, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
        self._marker_timer = QTimer(self)  # picks up a debrid key being added or a tool path being edited
        self._marker_timer.setInterval(1000)
        self._marker_timer.timeout.connect(self._refresh_markers)
        self._marker_timer.start()
        self._refresh_markers()
        bar_wrap = QWidget()  # the bar floats as a card, as wide as the page's own cards
        bar_lay = QHBoxLayout(bar_wrap)
        bar_lay.setContentsMargins(self.PAGE_MARGIN, 0, self.PAGE_MARGIN, self.CARD_GAP)
        bar_lay.addWidget(bar)
        self.bar_wrap = bar_wrap  # the PC Recomps page has no batch to start, so it hides the bar
        col.addWidget(bar_wrap)
        col.addWidget(self.st_dock)  # Distill Resonance's own bottom bar: select / save buttons over the download progress
        for seq, button in (("Ctrl+Return", self.start_btn), ("Ctrl+P", self.pause_btn), ("Ctrl+.", self.stop_btn)):
            QShortcut(QKeySequence(seq), self, activated=lambda b=button: None if self.current_page == "sound" else b.click())  # click() is a no-op while disabled; the Distill Resonance page has no bar, so no keys either
        QShortcut(QKeySequence("Ctrl+,"), self, activated=lambda: self._open_settings())
        QShortcut(QKeySequence("Ctrl+K"), self, activated=self._open_goto)
        self._attract_setup()
        for n in range(1, 10):  # Ctrl+1 ... Ctrl+9 open the first nine pinned pages, in sidebar order
            QShortcut(QKeySequence(f"Ctrl+{n}"), self, activated=lambda n=n: self._nav_nth(n))
        QShortcut(QKeySequence("Ctrl+B"), self, activated=lambda: self.compact_box.toggle())  # compact sidebar on / off
        self._explain(self.pause_btn, "Pause (Ctrl+P): finish active jobs, start no new ones", "Nothing is running.")
        self._explain(self.stop_btn, "Stop (Ctrl+.): abort the run, finished items are kept", "Nothing is running.")
        self.start_btn.setToolTip("Ctrl+Enter")

        self._refresh_nav_dots()
        self._apply_pins()
        self._place_sidebar()
        self._side_raise()
        self._show_page(self.current_page)

    def _options_clicked(self) -> None:
        """Hide / Show options pressed: the choice belongs to this page, so the others are left as they were."""
        visible = not self._settings_visible
        self._set_settings_visible(visible)
        if self._settings_visible == visible:
            (self._folded_pages.discard if visible else self._folded_pages.add)(self.current_page)
            self._persist_soon()

    def _restore_options_fold(self) -> None:
        """On arriving at a conversion page: its options as the person last left them (a running job folds them itself)."""
        if getattr(self, "_log_shown", False) and not getattr(self, "is_processing", False):
            self._set_settings_visible(self.current_page not in self._folded_pages)

    def _set_settings_visible(self, visible: bool) -> None:
        if visible == self._settings_visible or (not visible and not self._log_shown):
            return  # pages without a log keep their options on screen
        self._settings_visible = visible
        self.settings_scroll.setVisible(visible)
        self._sync_options_btn()

    def _sync_options_btn(self) -> None:
        shown = getattr(self, "_settings_visible", True)
        self.settings_btn.setText("Hide options" if shown else "Show options")
        self.settings_btn.setIcon(icons.icon("chevron-up" if shown else "chevron-down", T.fg2, icons.CHEVRON_PX))
        self.settings_btn.setToolTip("Fold away this page's options to give the log more room" if shown else "Bring this page's options back")

    def _build_sidebar(self) -> QWidget:
        side = SideCard()
        side.setObjectName("sidebar")
        side.setFixedWidth(self.SIDEBAR_WIDTH)
        outer = QVBoxLayout(side)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setContentsMargins(10, 20 - Logo.GLOW, 4, 0)
        lay.setSpacing(0)
        outer.addWidget(content, 1)

        brand = QHBoxLayout()
        brand.setContentsMargins(8 - Logo.GLOW, 0, 0, 12 - Logo.GLOW)  # the logo keeps room around itself for its glow
        brand.setSpacing(12 - Logo.GLOW)
        self.logo = Logo()  # click it to change between the dark and light looks
        self.logo.clicked.connect(self._toggle_theme)
        self._sync_logo_tip()
        brand.addWidget(self.logo)
        names = QVBoxLayout()
        names.setSpacing(0)
        name = QLabel(APP_NAME)
        name.setObjectName("brandName")
        count = len([k for k in self.pages_order() if not k.startswith("act_")])
        sub = self._brand_sub = QLabel(f"{APP_VERSION}  |  {count} tools")
        sub.setObjectName("hint")
        names.addWidget(name)
        names.addWidget(sub)
        brand.addLayout(names)
        brand.addStretch(1)
        self.theme_btn = IconButton("sun" if T.dark else "moon")  # the same switch as the logo, where people look for it
        self.theme_btn.clicked.connect(self._toggle_theme)
        self._sync_logo_tip()
        brand.addWidget(self.theme_btn, 0, Qt.AlignmentFlag.AlignTop)
        self.side_toggle = IconButton("sidebar")  # compact mode on / off
        self.side_toggle.clicked.connect(lambda: self.compact_box.toggle())
        self._sync_compact_ui()
        brand.addWidget(self.side_toggle, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(brand)

        self.nav_search = QLineEdit()  # filters the tools below; Enter opens the first match
        self.nav_search.setPlaceholderText("Search pages (Ctrl+K)")
        self.nav_search.setClearButtonEnabled(True)
        search_action = self.nav_search.addAction(icons.icon("search", T.fg3, 16), QLineEdit.ActionPosition.LeadingPosition)
        T.bind(self.nav_search, lambda: search_action.setIcon(icons.icon("search", T.fg3, 16)))
        self.nav_search.textChanged.connect(self._filter_nav)
        self.nav_search.returnPressed.connect(self._nav_search_open)
        self.settings_nav = GearButton("")
        self.settings_nav.setToolTip("Settings: tools, downloads, accounts and torrent privacy (Ctrl+,)")
        self.settings_nav.clicked.connect(lambda: self._open_settings())
        search_row = QHBoxLayout()
        search_row.setSpacing(4)
        search_row.addWidget(self.nav_search, 1)
        search_row.addWidget(self.settings_nav)
        lay.addLayout(search_row)
        lay.addSpacing(8)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.viewport().setAutoFillBackground(False)
        inner = QWidget()
        il = QVBoxLayout(inner)
        il.setContentsMargins(6, 6, 6, 6)  # breathing room inside the rounded well the list sits in
        il.setSpacing(1)
        for group, items in NAV_GROUPS:
            header = NavHeader(group)
            body = QWidget()
            bl = QVBoxLayout(body)
            bl.setContentsMargins(0, 0, 0, 4)
            bl.setSpacing(1)
            self.nav_groups[group] = {"header": header, "body": body}
            header.clicked.connect(lambda _c=False, g=group: self._toggle_group(g))
            il.addWidget(header)
            il.addWidget(body)
            for key, text in items:
                if key.startswith("act_"):  # Logins / Torrent privacy now live in Settings
                    continue
                item = NavButton(key, text, "accent")
                item.clicked.connect(lambda _c=False, k=key: self._nav_click(k))
                self.nav_items[key] = item
                bl.addWidget(item)
        il.addStretch(1)
        scroll.setWidget(inner)
        inner.setAutoFillBackground(False)  # QScrollArea.setWidget switches it on, which paints a square block over the card
        well = QWidget()  # the list sits in a rounded well, like the cards, instead of a square-cornered block
        well.setObjectName("navWell")
        wl = QVBoxLayout(well)
        wl.setContentsMargins(1, 1, 1, 1)  # inside the well's 1px border
        wl.setSpacing(0)
        wl.addWidget(scroll)
        lay.addWidget(well, 1)
        lay.addSpacing(8)  # so the well's lower corners clear the footer line
        footer = QWidget()
        footer.setObjectName("sideFooter")
        footer.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        footer.setFixedHeight(48)
        bottom = QHBoxLayout(footer)
        bottom.setContentsMargins(10, 0, 10, 0)
        bottom.setSpacing(2)
        bottom.addWidget(ResourceMonitor(), 1)
        self.now_playing = NowPlaying()  # shown only while a soundtrack preview plays
        self.now_playing.setVisible(False)
        self.now_playing.skipBack.connect(lambda: self._st_step(-1))
        self.now_playing.skipForward.connect(lambda: self._st_step(1))
        self.now_playing.togglePlay.connect(self._st_toggle_pause)
        self.now_playing.stopped.connect(self._st_stop)
        self.now_playing.volumeChanged.connect(self._st_set_volume)
        self.now_playing.scratchStarted.connect(self._st_scratch_start)  # hold the disc to stop it, turn it to wind the track
        self.now_playing.scratched.connect(self._st_scratch_move)
        self.now_playing.scratchEnded.connect(self._st_scratch_end)
        self.now_playing.seekTo.connect(self._st_seek)
        self.now_playing.opened.connect(lambda: self._nav_click("sound"))
        self.now_playing.likeToggled.connect(self._st_like_current)
        self.now_playing.shuffleToggled.connect(self._queue_set_shuffle)
        self.now_playing.repeatCycled.connect(self._queue_cycle_repeat)
        self.now_playing.autoplayToggled.connect(self._ra_set)
        self.now_playing.queueOpened.connect(self._st_show_queue)
        outer.addWidget(self.now_playing)
        outer.addWidget(footer)
        self._refresh_nav_dots()
        return side

    @staticmethod
    def pages_order() -> list[str]:
        return [key for _group, items in NAV_GROUPS for key, _text in items]


    # ---- the sidebar: pinned beside the page, or compact (out of the way until the mouse touches the left edge) ----------
    def _side_setup(self, body: QWidget) -> None:
        """The sidebar floats over `body` rather than sitting in its layout. A spacer (the dock) holds its room open while it is
        pinned and closes up when it is compact, so the page grows to fill the window; the hover reveal then slides the
        sidebar out over the page without moving it."""
        self._compact = False
        self._side_open = 1.0  # how far out the sidebar is: 0 = away to the left, 1 = fully showing
        self._away_ticks = 0
        self._side_anim = QVariantAnimation(self)
        self._side_anim.valueChanged.connect(self._side_step)
        self._dock_anim = QVariantAnimation(self)
        self._dock_anim.valueChanged.connect(lambda v: self._side_dock.setFixedWidth(int(v)))
        self._shadow = SideShadow(body)
        self._shadow.hide()
        self._hot = EdgeHotZone(body)
        self._hot.hide()
        self._hot_timer = QTimer(self)  # a short dwell, so brushing past the edge doesn't pop it open
        self._hot_timer.setSingleShot(True)
        self._hot_timer.setInterval(90)
        self._hot_timer.timeout.connect(self._reveal_side)
        self._hot.entered.connect(lambda: self._hot_timer.start())
        self._hot.left.connect(lambda: self._hot_timer.stop())
        self._watch = QTimer(self)  # while the sidebar is out: has the mouse gone away from it?
        self._watch.setInterval(120)
        self._watch.timeout.connect(self._side_watch_tick)
        self._glass_timer = QTimer(self)  # keeps the frosted backdrop live while the sidebar is out
        self._glass_timer.setInterval(100)  # the backdrop is a blur: 10 refreshes a second look the same as 25 and cost 60 % less
        self._glass_timer.timeout.connect(self._glass_tick)
        body.resized.connect(self._place_sidebar)

    def _side_raise(self) -> None:
        for widget in (self._hot, self._shadow, self._side):  # in this order: the hot strip lowest, the sidebar on top
            widget.raise_()

    def _place_sidebar(self) -> None:
        if not hasattr(self, "_side_anim"):
            return
        gap, width, body, side = self.CARD_GAP, self.SIDEBAR_WIDTH, self._body, self._side
        x = round(gap + (self._side_open - 1.0) * (width + gap * 2))
        height = max(0, body.height() - 2 * gap)
        side.setGeometry(x, gap, width, height)
        shown = self._side_open > 0.001
        if side.isHidden() == shown:
            side.setVisible(shown)
            if shown:
                self._side_raise()
        floating = shown and self._compact
        self._shadow.setGeometry(x + width - 2, gap + 12, 24, max(0, height - 24))
        if self._shadow.isHidden() == floating:
            self._shadow.setVisible(floating)
            if floating:
                self._side_raise()
        self._hot.setGeometry(0, 0, 8, body.height())
        if self._hot.isHidden() == self._compact:
            self._hot.setVisible(self._compact)
            if self._compact:
                self._side_raise()

    def _side_step(self, value) -> None:
        self._side_open = float(value)
        self._place_sidebar()

    def _glide_side(self, goal: float, duration: int = 240) -> None:
        """Ease the sidebar to `goal` (0 away, 1 out): out with a quick start that settles, away with a gentler one."""
        anim = self._side_anim
        anim.stop()
        if not motion.on() or not self.isVisible() or self._side_open == goal:
            self._side_open = goal
            self._place_sidebar()
            return
        anim.setDuration(duration)
        anim.setStartValue(float(self._side_open))
        anim.setEndValue(float(goal))
        anim.setEasingCurve(QEasingCurve.Type.OutCubic if goal > self._side_open else QEasingCurve.Type.InOutCubic)
        anim.start()

    def _glide_dock(self, goal: int) -> None:
        anim, dock = self._dock_anim, self._side_dock
        anim.stop()
        if not motion.on() or not self.isVisible() or dock.width() == goal:
            dock.setFixedWidth(goal)
            return
        anim.setDuration(260)
        anim.setStartValue(dock.width())
        anim.setEndValue(goal)
        anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        anim.start()

    def _set_compact(self, on: bool) -> None:
        """Compact mode on or off (Settings > Sidebar, Ctrl+B, or the button beside the logo)."""
        on = bool(on)
        if on == self._compact:
            return
        self._compact = on
        self._side.set_glass(on)
        self._glass_timer.stop()
        self._hot_timer.stop()
        self._watch.stop()
        self._glide_dock(0 if on else self.CARD_GAP + self.SIDEBAR_WIDTH)
        self._glide_side(0.0 if on else 1.0, 260)
        self._place_sidebar()
        self._sync_compact_ui()

    def _sync_compact_ui(self) -> None:
        self.side_toggle.setToolTip("Keep the sidebar open (Ctrl+B)" if getattr(self, "_compact", False) else "Hide the sidebar until the mouse touches the left edge (Ctrl+B)")

    def _snap_backdrop(self) -> None:
        """Photograph the page where the sidebar will sit, for the frosted-glass look."""
        try:
            host, side = self._page_host, self._side
            rect = QRect(self.CARD_GAP, 0, side.width(), max(1, side.height() or host.height()))
            side.set_backdrop(host.grab(rect))
        except Exception:
            self._side.set_backdrop(None)

    def _glass_tick(self) -> None:
        if not self._compact or self._side_open <= 0.001:
            self._glass_timer.stop()
            return
        self._snap_backdrop()

    def _reveal_side(self) -> None:
        if not self._compact:
            return
        self._away_ticks = 0
        self._snap_backdrop()
        self._glass_timer.start()
        self._glide_side(1.0, 240)
        self._watch.start()

    def _conceal_side(self) -> None:
        self._watch.stop()
        if self._compact:
            self._glide_side(0.0, 220)
            QTimer.singleShot(260, self._glass_tick)  # runs until the slide-away finishes, then stops itself

    def _side_watch_tick(self) -> None:
        """The sidebar stays out while the mouse is over it (or a menu is open, or a button is held, as when dragging a scrollbar)
        and eases away a moment after the mouse leaves."""
        if not self._compact or self._side_open <= 0.0:
            self._watch.stop()
            return
        pos = self._body.mapFromGlobal(QCursor.pos())
        zone = QRect(0, 0, self.CARD_GAP + self.SIDEBAR_WIDTH + 14, self._body.height())
        held = QApplication.activePopupWidget() is not None or QApplication.mouseButtons() != Qt.MouseButton.NoButton
        if (zone.contains(pos) and self.isActiveWindow()) or held:
            self._away_ticks = 0
            return
        self._away_ticks += 1
        if self._away_ticks >= 3:
            self._conceal_side()

    # ---- pinning tools to the sidebar --------------------------------------------------------------------------
    def _is_pinned(self, key: str) -> bool:
        box = getattr(self, "_pin_boxes", {}).get(key)
        return True if box is None else box.isChecked()

    def _group_has_pins(self, group: str) -> bool:
        return any(self._is_pinned(k) for g, items in NAV_GROUPS if g == group for k, _t in items if k in self.nav_items)

    def _apply_pins(self, *_args) -> None:
        """Show the pinned tools in the sidebar and hide the rest (a group with nothing pinned goes too)."""
        if not self.nav_groups or not hasattr(self, "nav_search"):
            return
        self._filter_nav(self.nav_search.text())
        count = sum(1 for k in self.nav_items if self._is_pinned(k))
        self._brand_sub.setText(f"{APP_VERSION}  |  {count} tools")
        self._refresh_nav_tips()

    def _pinned_pages(self) -> list[str]:
        return [k for k in self.pages_order() if k in self.pages and self._is_pinned(k)]

    def _refresh_nav_tips(self) -> None:
        numbered = {k: n for n, k in enumerate(self._pinned_pages()[:9], 1)}
        for key, item in self.nav_items.items():
            n = numbered.get(key)
            item.setToolTip(f"{PAGE_INFO[key][0]} (Ctrl+{n})" if n else "")

    def _nav_nth(self, n: int) -> None:
        """Ctrl+1 ... Ctrl+9: the nth pinned tool, in sidebar order."""
        pages = self._pinned_pages()
        if 0 < n <= len(pages):
            self._nav_click(pages[n - 1])

    def _run_bar_clicked(self) -> None:
        if jobs := bar_jobs(self._tool_target(), self._dl_target(), self._art_target(), self._import_target(), self._fetch_target()):
            self._show_page(jobs[0][1])  # the page doing the work the bar is showing (a conversion first); a click on its own page does nothing
            if jobs[0][0] == FETCH:
                QTimer.singleShot(0, self._gm_fetch_pictures)  # the Fetch media window again, on the run's progress (Pause and Stop are there)

    def _nav_click(self, key: str) -> None:
        self._show_page(key)  # a run carries on in the background: its bar along the bottom leads back to it

    def _filter_nav(self, text: str) -> None:
        """Show only the tools whose names contain every typed word (their groups open up to show them)."""
        terms = text.lower().split()
        for group, items in NAV_GROUPS:
            g = self.nav_groups[group]
            hits = 0
            shown = []
            for key, label in items:
                item = self.nav_items.get(key)
                if item is None:
                    continue
                show = self._is_pinned(key) and all(t in label.lower() for t in terms)
                item.setVisible(show)  # at once: the body around it is what animates, and it clips them
                shown.append(show)
                hits += show
            want_header, want_body = hits > 0, hits > 0 and (bool(terms) or g["header"].open)  # a group with nothing pinned is left out
            if (tuple(shown), want_header, want_body) != g.get("filtered"):  # only a real change moves anything
                g["filtered"] = (tuple(shown), want_header, want_body)
                if want_header != g["header"].isVisibleTo(self):
                    motion.slide(g["header"], want_header)
                motion.slide(g["body"], want_body)  # opens, closes or resizes to fit the tools that are left

    def _nav_search_open(self) -> None:
        first = next((k for _g, items in NAV_GROUPS for k, _t in items if k in self.nav_items
                      and self.nav_items[k].isVisibleTo(self)), None)
        if first:
            self._nav_click(first)

    def _toggle_group(self, group: str) -> None:
        g = self.nav_groups[group]
        g["header"].open = not g["header"].open
        motion.slide(g["body"], g["header"].open)  # the list eases open and shut
        g["header"].update()

    def _set_badge(self, key: str, count: int | str) -> None:
        self.nav_items[key].badge = str(count) if count else ""
        self.nav_items[key].update()

    READY_MEMO_S = 8.0  # how long "is the tool there" is remembered: a stat and a PATH search, which the dots and markers asked for every second

    def _tool_ready_cached(self, key: str) -> bool:
        """Is there a runnable copy of the tool (the rule the sidebar dots and footer markers use)? Remembered for a few seconds for the
        same path; forgotten at once when a tool reports in (`_tool_ready`) or a check starts, so a download shows the moment it lands."""
        path = self._tool_text(key)
        now = time.monotonic()
        memo = self._ready_memo.get(key)
        if memo is not None and memo[0] == path and now - memo[2] < self.READY_MEMO_S:
            return memo[1]
        ready = bool(path) and (Path(resolve_tool_path(path)).is_file() or bool(shutil.which(path)))
        self._ready_memo[key] = (path, ready, now)
        return ready

    def _refresh_nav_dots_soon(self) -> None:
        """A burst of path changes (settings being restored, a tool folder scanned) is one refresh, made after the burst."""
        if self._dots_soon_timer is None:
            self._dots_soon_timer = QTimer(self)
            self._dots_soon_timer.setSingleShot(True)
            self._dots_soon_timer.setInterval(0)
            self._dots_soon_timer.timeout.connect(self._refresh_nav_dots)
        self._dots_soon_timer.start()

    def _refresh_nav_dots(self) -> None:
        """Green when a conversion tool is ready, amber while it is still being checked, red when it is missing."""
        if not self.nav_items:
            return
        for mode, tool in (("chd", "chdman"), ("rvz", "dolphin"), ("cso", "maxcso"), ("pkg", "shadplus"),
                           ("pkg5", "anyps5"), ("switch", "nscb"), ("zar", "zarchive"), ("ps3", "ps3qdd"), ("xbox", "xdvdfs")):
            ready = self._tool_ready_cached(tool)
            if mode in self.nav_items:
                self.nav_items[mode].state = "ok" if ready else "warn" if tool in self._pending_tools else "bad"
                self.nav_items[mode].update()
        self._sync_dot_blink()
        if hasattr(self, "_sw_refresh_note"):
            self._sw_refresh_note()

    def _sync_dot_blink(self) -> None:
        """Amber dots (a tool is being downloaded or checked) blink; the timer runs only while one is showing."""
        waiting = any(item.state == "warn" for item in self.nav_items.values()) or self.markers.blinking()
        timer = getattr(self, "_blink_timer", None)
        if timer is None:
            timer = self._blink_timer = QTimer(self)
            timer.setInterval(550)
            timer.timeout.connect(self._blink_dots)
        if waiting and motion.on():
            if not timer.isActive():
                timer.start()
        else:
            timer.stop()
            NavButton.blink_on = True
            for item in self.nav_items.values():
                if item.state == "warn":
                    item.update()
            if hasattr(self, "markers"):
                self.markers.update()

    def _blink_dots(self) -> None:
        NavButton.blink_on = not NavButton.blink_on
        for item in self.nav_items.values():
            if item.state == "warn":
                item.update()
        if hasattr(self, "markers"):
            self.markers.update()

    def _refresh_markers(self) -> None:
        """Footer markers: green when installed, blinking amber while being checked or downloaded, red when missing."""
        if not hasattr(self, "markers") or self.isMinimized() or not self.isVisible():  # nothing to show: skip the disk/PATH probes
            return
        states = []
        for key, name in (("ytdlp", "yt-dlp"), ("ffmpeg", "ffmpeg")):
            ready = self._tool_ready_cached(key)
            if key in self._installing:
                state, note = "warn", "downloading or updating..."
            elif ready:
                state, note = "ok", "installed"
            elif key in self._pending_dl:
                state, note = "warn", "checking..."
            else:
                state, note = "bad", "not installed (see Settings > Tools)"
            states.append((name, state, note))
        provider = next(iter(debrid.active(LOGINS)), None)  # the downloader links go to first
        has_torbox = bool(torbox_key())
        click = "  Click to see what is on your account." if has_torbox else ""
        states.append((provider.name, "ok", "default downloader: key saved" + (click if provider.key == "torbox" else ""))
                      if provider else ("Debrid", "bad", "no downloader: add a TorBox or other debrid key under Settings > API keys > Downloads"))
        if has_torbox and provider is not None and provider.key != "torbox":  # TorBox has a key but isn't first in line
            states.append(("TorBox", "ok", "key saved." + click))
        self.markers.set_states(states)
        self.markers.set_clickable({"TorBox"} if has_torbox else ())
        self._sync_dot_blink()

    def _marker_clicked(self, name: str) -> None:
        """A footer chip was clicked: TorBox lists what is on the account (one window; clicking again refreshes it)."""
        if name != "TorBox" or not torbox_key():
            return
        dialog = getattr(self, "_torbox_dialog", None)
        try:
            if dialog is not None and dialog.isVisible():
                dialog.raise_()
                dialog.activateWindow()
                dialog.refresh()
                return
        except RuntimeError:  # the window was closed and deleted since
            pass
        self._torbox_dialog = TorBoxDownloadsDialog(self)
        self._torbox_dialog.addFiles.connect(self._dl_add_account_files)
        self._torbox_dialog.show()

    def _show_page(self, key: str) -> None:
        if key not in self.pages:
            return
        order, before = self.pages_order(), self.current_page
        if before == "games" and key != "games":
            self._gm_on_hide()
        self.current_page = key
        # the old page drifts up when the new one is further down the sidebar, down when it is further up
        further_up = key in order and before in order and order.index(key) < order.index(before)
        self._place_perf(key)
        capped = key in CENTERED_PAGES  # a form page: a column of a respectable width in the middle, not stretched across a full-screen window
        self._page_column.setMaximumWidth(column_width(key) if capped else 16777215)
        self._page_row.setStretch(0, 1 if capped else 0)
        self._page_row.setStretch(2, 1 if capped else 0)
        sound = key == "sound"
        fill = key in FILL_PAGES  # these hold a list or grid that scrolls by itself and should fill the window (not leave the window's own scrollbar to do it)
        self._scroll_refit.set_fit_to_window(key in ("convert", "dl"))  # All Tools and Files & Torrents: no scrollbar until the window is too short for them
        self._inner_lay.setStretch(0, 1 if fill else 0)  # the page takes the whole height, or stays as tall as its content
        self._inner_lay.setStretch(self._inner_lay.count() - 1, 0 if fill else 1)
        T.flush(self.pages[key])  # a page that waited out a theme change takes the new look before it slides in
        self.stack.setCurrentWidget(self.pages[key], 1 if further_up else -1)
        self._scroll_refit.schedule()  # (the window's scrollbar follows the new page's height, not the last one's)
        if sound:
            QTimer.singleShot(0, self._st_page_shown)  # the Home lists, their covers and the queue rows load when the page is first opened
        motion.set_visible(self.markers, key == "dl", axis="width")  # only Files & Torrents uses yt-dlp, ffmpeg and a debrid service
        title, blurb = PAGE_INFO[key]
        retitled = self.page_title.text() != title
        self.page_title.setText(title)
        self.page_blurb.setText(blurb)
        if retitled:  # the header is outside the stack, so the page dissolve doesn't cover it
            motion.reveal(self.page_title, 180)
            motion.reveal(self.page_blurb, 180)
        self.page_blurb.setToolTip(PAGE_DETAIL.get(key, ""))  # what the page really does, in the app's own words
        self.page_chip.setText(PAGE_CHIP.get(key, "").upper())
        motion.fade(self.page_chip, bool(PAGE_CHIP.get(key)))
        self.page_header.setVisible(key != "sound")  # a player has no form-page title block: Resonance names itself in its tab row
        for group, items in NAV_GROUPS:  # make sure the group holding this page is expanded
            if any(k == key for k, _t in items) and not self.nav_groups[group]["header"].open and self._group_has_pins(group):
                self._toggle_group(group)
        for k, item in self.nav_items.items():
            item.selected = k == key
            item.update()
        self._refresh_start_label()
        self._runbar_sync()  # the bar along the bottom shows while the running job's page is not the one on screen
        self._gm_sync_scrollbar()  # the Games page hides its scrollbar while it has no games; every other page keeps its own
        if key in getattr(self, "_refill_waiting", ()):
            self._theme_refill(key)
        self._restore_options_fold()
        if key == "games":
            self._gm_on_show()
        elif key == "recomps":
            self._rc_on_show()
        elif key == "emus":
            self._em_on_show()
        elif key == "convert":
            self._cv_refresh()

    def _place_perf(self, key: str) -> None:
        """Move the one Performance card into the bottom slot of the page being shown (below that page's own settings and workflow)."""
        slot = self.perf_slots.get(key)
        if slot is None or slot.indexOf(self.perf) >= 0:
            return
        slot.insertWidget(max(0, slot.count() - 1), self.perf)  # above the trailing stretch

    def _current_mode(self) -> str:
        page = self.current_page
        return (page if page in self.MODES else "dl" if page in ("dl", "sound") else "recomps" if page == "recomps"
                else "games" if page == "games" else "emus" if page in ("emus", "convert") else "switch" if page == "switch" else "org")  # the hub has no run panel or Start, like Emulators

    def _busy_label(self, page: str) -> str:
        """What the Start button says while the run begun from this page is going."""
        if page == "switch":
            return self._sw_busy_label()
        return BUSY_LABELS.get(page, "Working...")

    def _begin_run_label(self, page: str | None = None) -> None:
        """A run is starting: remember its page and wording, so the button keeps saying it whichever page is showing."""
        self._run_page = page or self.current_page
        self._run_label = self._busy_label(self._run_page)
        self._update_start_text()

    def _org_start_text(self, page: str) -> str:
        """An Organise page's Start words: what it does to what the scan found, or (before there is anything) what the page is for."""
        st = self.org[page]
        return st.page.idle_label if st.page.idle_label and not st.findings else st.tool.apply_label

    def _update_start_text(self) -> None:
        """The Start button's words: what the page does when idle, what is happening while a run or an Organise job goes."""
        if not hasattr(self, "start_btn"):
            return
        page, mode = self.current_page, self._current_mode()
        dl = view_of(mode) == DL  # the Download and Soundtrack pages speak for the download run, every other page for the tool run
        if dl and self.dl_runner is not None:
            text = self._dl_label
        elif not dl and self.is_processing:
            text = getattr(self, "_run_label", "Working...")
        elif self.org_busy:
            text = getattr(self, "_org_label", "Working...")
        else:
            text = ("Save selected soundtracks" if page == "sound" else "Start download" if mode == "dl"
                    else self._sw_start_label() if mode == "switch"
                    else self._org_start_text(page) if mode == "org"
                    else START_LABELS.get(mode, "Start batch"))
        if self.start_btn.text() != text:
            self.start_btn.setText(text)
        target = self._dl_target() if dl else self._tool_target()
        if target is None and self.org_busy:  # an Organise job blocks Start on every page
            target = self._tool_target()
        away = target is not None and target[0] != page
        tip = (f"{PAGE_INFO[target[0]][0]} is running. Click the bar along the bottom to go back to it."
               if away and target[0] in PAGE_INFO else "Start (Ctrl+Enter)")
        if self.start_btn.toolTip() != tip:
            self.start_btn.setToolTip(tip)

    def _refresh_start_label(self) -> None:
        page, mode = self.current_page, self._current_mode()
        self._update_start_text()
        if not self.is_processing and not self.org_busy and mode != "dl":  # the idle label follows the page
            self.lbl_total_prog.setText("Organise Progress: 0 / 0" if mode == "org" else "Batch Progress: 0 / 0")
        motion.set_visible(self.perf, mode not in ("dl", "org", "games", "recomps", "emus"))
        motion.set_visible(self.st_dock, page == "sound")
        motion.set_visible(self.bar_wrap, mode not in ("games", "recomps", "emus") and page != "sound")  # the Distill Resonance page has no Start / Pause / Stop (it is being reworked)
        self._apply_panel_mode(mode)
        self._sync_run_controls()

    def _run_facts(self) -> RunFacts:
        stop = getattr(self, "_org_stop", None)
        return RunFacts(tool=self.is_processing, tool_paused=self.is_paused, tool_stopping=self._stopping,
                        dl=self.dl_runner is not None, dl_paused=self.dl_paused, dl_stopping=self.dl_stopping,
                        org=self.org_busy, org_stopping=bool(stop is not None and stop.is_set()), pending_tools=bool(self._pending_tools))

    def _sync_run_controls(self) -> None:
        """Start, Pause and Stop belong to the run of the page on screen (see runview), so they are set from the facts, not nudged one by one."""
        if not (hasattr(self, "start_btn") and hasattr(self, "pause_btn") and hasattr(self, "stop_btn")):
            return
        c = controls(view_of(self._current_mode()), self._run_facts())
        self.start_btn.setEnabled(c.start)
        self.pause_btn.setEnabled(c.pause)
        self.stop_btn.setEnabled(c.stop)
        if self.pause_btn.text() != c.pause_text:
            self.pause_btn.setText(c.pause_text)
        self._update_start_text()
        self._refresh_tool_info()  # Update now on the Tools page is off while a job runs, and back on when it ends

    def _build_tab(self, mode: str) -> QWidget:
        is_pkg_page = mode in ("pkg", "pkg5")
        always_checked = is_pkg_page or mode == "ps3"  # these pages check every result, so the Verify box is fixed
        tv = self.tabs[mode] = TabUI(mode, always_checked)
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        dirs = Expander("Folders", expanded=True)
        dirs.add(tv.source)
        dirs.add(tv.dest)
        dirs.add(hint("When Destination folder is left blank, results are organised by platform inside the source folder",
                      tip="Each result goes in '<source folder>/<Platform>/' (PlayStation 2, Dreamcast, Game Boy ...), told "
                          "from the file itself. If the platform can't be told, or the file is already in a folder for it, "
                          "the result is saved next to its source."))
        extra = {
            "pkg": "Only PS4 .pkg files (and archives containing them) are picked up; PS5, PS3 and Vita packages "
                   "are skipped.",
            "pkg5": "Only PS5 debug .pkg files (and archives containing them) are picked up. Retail or encrypted "
                    "packages can't be read: they are flagged and left untouched.",
            "zar": "Every game, update or DLC folder under the source (one with sce_sys/param.sfo or eboot.bin) "
                   "becomes its own .zar named after the folder. Other folders are skipped.",
            "xbox": "Only Xbox and Xbox 360 .iso discs (and archives containing them) are picked up; other .iso "
                    "files are skipped.",
            "ps3": "Only PS3 .iso discs (and archives containing them) are picked up.",
            "cso": "Only PSP .iso discs (and archives containing them) are picked up here; other .iso files are "
                   "skipped.",
        }.get(mode)
        if extra:
            dirs.add(hint(extra))
        if mode == "ps3":
            dirs.add(self.ps3_keys)  # a folder pick: full width with the others
        dirs.add(self._drop_note_row(mode))  # 'only this dropped file will run', when a drop picked one out
        if mode in PREVIEW_MODES:
            dirs.add(self._pv_row(mode))  # Estimate savings: sample the folder, nothing is converted

        # One column, in the order a person reads it: the folders, this tool's own settings (CHD compression, PS3 output ...), the workflow
        # (folded to a line), and last the shared Performance card (also folded), which _place_perf moves into the slot at the bottom.
        lay.setSpacing(14)
        side = QWidget()  # this tool's own settings cards: empty for some tools
        side_lay = QVBoxLayout(side)
        side_lay.setContentsMargins(0, 0, 0, 0)
        side_lay.setSpacing(14)
        lay.addWidget(dirs)

        opts = Expander("Workflow", expanded=False)  # folded to a line saying what it is set to (see pagesummary)
        if mode != "zar":  # folders are packed as they are
            opts.add(tv.extract)
        tv.verify.setText({
            "chd": "Verify each CHD after conversion (runs in parallel)",
            "rvz": "Verify each RVZ after conversion",
            "cso": "Verify each CSO after conversion (decompressed and compared with the source file)",
            "pkg": "Check each extraction (title files present) - always on",
            "pkg5": "Check each extraction (app0/ or source/ written) - always on",
            "zar": "Verify each .zar after packing (unpacked again and every file compared with the folder; slow)",
            "ps3": "Check each result (PARAM.SFO readable, files complete) - always on",
            "xbox": "Verify each XISO after conversion (content checksum compared with the source ISO)",
        }[mode])
        tv.delete.setText("Delete original folders after successful packing" if mode == "zar"
                          else "Delete original files after successful conversion/verification")
        opts.add(tv.verify)
        opts.add(tv.delete)
        opts.set_summary(lambda: workflow_summary(tv.extract.isChecked() if mode != "zar" else None, tv.verify.isChecked(), tv.delete.isChecked(),
                                                  always_verified=mode in ("pkg", "pkg5", "ps3")))
        workflow = opts

        def form(card: Card, label: str, widget: QWidget, note: str = "", label_w: int = LABEL_W) -> None:
            v = QVBoxLayout()  # label over the control, note under it: a half-width column has no room for them in a row
            v.setSpacing(6)
            lbl = QLabel(label)
            lbl.setObjectName("pathLabel")
            v.addWidget(lbl)
            v.addWidget(widget)
            if note:
                v.addWidget(hint(note))
            card.add(v)

        if mode == "chd":
            card = Expander("CHD settings", expanded=True)
            card.setProperty("settings_id", "CHD Settings")  # keeps the saved fold state from the old title
            form(card, "Compression", self.chd_compression)
            side_lay.addWidget(card)
        if mode == "cso":
            card = Expander("CSO settings", expanded=True)
            card.setProperty("settings_id", "CSO Settings")  # keeps the saved fold state from the old title
            form(card, "Compression", self.cso_speed)
            side_lay.addWidget(card)
        if mode == "rvz":
            card = Expander("RVZ settings", expanded=True)
            card.setProperty("settings_id", "RVZ Settings")  # keeps the saved fold state from the old title
            card.add(self.rvz_scrub)
            form(card, "Compression level", self.rvz_level)
            card.add(hint(f"zstd 1-{RVZ_MAX_LEVEL}: step right for smaller files, left for faster conversion."))
            side_lay.addWidget(card)
        if mode == "ps3":
            card = Expander("PS3 settings", expanded=True)
            card.setProperty("settings_id", "PS3 Settings")  # keeps the saved fold state from the old title
            form(card, "Output", self.ps3_output)
            card.add(hint("A .dkey beside the ISO wins, else one with the same name in the Keys folder. Results are named 'Game Name - Title ID'.", tip="Keys: a .dkey beside the ISO wins, else one with the same name in the Keys folder (PS3QDD's own Keys folder is used automatically).  Results are named 'Game Name - Title ID' from PARAM.SFO.  A loose folder needs room for the decrypted ISO as well while it is unpacked (a temp folder from Performance is used if set)."))
            side_lay.addWidget(card)
        if mode == "pkg":
            card = Expander("PS4 PKG settings", expanded=True)
            card.setProperty("settings_id", "PS4 PKG Settings")  # keeps the saved fold state from the old title
            form(card, "Folder layout", self.pkg_layout)
            card.add(hint('One folder per PKG, named after the file. shadPS4 layout: game, -UPDATE folder, and addcont for DLC.', tip='One folder per PKG: named after each file.  |  shadPS4 layout: a game in CUSAxxxxx, its update in CUSAxxxxx-UPDATE, DLC in addcont/CUSAxxxxx/<label>.'))
            self.pkg_merge.setToolTip("A game and the updates for it in the source folder (same title ID) become one patched game folder: each update is laid over the game in version order and the game's param.sfo takes the newest version. The update .pkg files are used up (deleted with the game if you selected that); an update with no game in the folder is extracted on its own.")
            card.add(self.pkg_merge)
            self.pkg_zar.setToolTip('Each extraction is checked, packed into one <name>.zar with ZArchive (shadPS4 0.17+ reads it directly) and the extracted folder is removed.')
            card.add(self.pkg_zar)
            side_lay.addWidget(card)
        if mode == "pkg5":
            card = Expander("PS5 PKG settings", expanded=True)
            card.setProperty("settings_id", "PS5 PKG Settings")  # keeps the saved fold state from the old title
            lbl = QLabel("What is this extraction for?")
            lbl.setObjectName("cardTitle")
            card.add(lbl)
            card.add(self.ps5_anyps5)
            card.add(hint("AnyPS5's relinker makes app.exe and copies its libraries into libs/. A failed relink keeps the extraction.", tip="AnyPS5's relinker makes app.exe from source/eboot.bin and its system libraries are copied into libs/. If the relink fails the extraction is kept and the .pkg is not deleted."))
            card.add(self.ps5_kyty)
            card.add(hint('Kyty reads a .zar directly: app0/ is packed into <name>.zar and the extraction folder is removed.', tip='Kyty reads a .zar directly. app0/ is packed into <name>.zar and the extraction folder is removed; source/ is not kept. Room is needed for the full extraction and the .zar at once.'))
            group = QButtonGroup(self)
            group.addButton(self.ps5_anyps5)
            group.addButton(self.ps5_kyty)
            side_lay.addWidget(card)
        lay.addWidget(side)
        side.setVisible(side_lay.count() > 0)  # (no empty gap for a tool with no settings of its own; after it has its parent: shown before, it flashed up as a window)
        lay.addWidget(workflow)
        perf_slot = QVBoxLayout()  # the Performance card moves in here (see _place_perf)
        perf_slot.setContentsMargins(0, 0, 0, 0)
        perf_slot.addStretch(0)
        self.perf_slots[mode] = perf_slot
        lay.addLayout(perf_slot)
        lay.addStretch(1)  # spare height goes below the cards, never into them
        page.setProperty("compact", True)  # SizedStack pins the page's height to its cards
        return page

    DL_COLS = {"size": 2, "source": 3, "status": 4, "speed": 5}
