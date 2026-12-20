"""The run panel and a run's life cycle: start, pause, stop, progress, ETA, log and summary."""
from __future__ import annotations

import queue
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QEvent, QObject, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

from .. import artprogress, lbthrottle
from ..batch import BatchRunner
from .. import crashlog
from ..constants import PKG_LAYOUTS, PS3_OUTPUTS, RVZ_MAX_LEVEL
from ..runview import ART, DL, FETCH, IMPORT, TOOL, bar_jobs, eta_bits, view_of
from ..switchconv import SwitchConfig, SwitchRunner
from ..models import BatchSummary, Config, fmt_duration, space_report
from ..system import resolve_tool_path
from . import motion
from .dialogs import SummaryDialog
from .emu_cards import segment_css
from .logview import LogHighlighter
from .nav import PAGE_INFO
from .queue_view import QueueView
from .state import TOOLS
from .widgets import StatusLabel, symbolize
from .theme import T


class OptionsFit(QObject):
    """Tells the window when the options page changed height (a card folded or opened, another tool's page came up), so the pane can follow."""

    def __init__(self, window) -> None:
        super().__init__(window)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(40)  # (a card opening is many layout requests: one fit after it settles)
        self._timer.timeout.connect(window._fit_options_pane)

    def eventFilter(self, _obj, event) -> bool:  # noqa: N802 - Qt's name
        if event.type() in (QEvent.Type.LayoutRequest, QEvent.Type.Resize):
            self._timer.start()
        return False


class RunMixin:
    """The run panel and a run's life cycle: start, pause, stop, progress, ETA, log and summary.

    Methods only; the state lives on DistillWindow, which mixes this in."""

    def _build_run_panel(self) -> QWidget:
        panel = QWidget()
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(0, 4, 8, 0)
        lay.setSpacing(6)
        row = QHBoxLayout()
        self.lbl_phase = QLabel("Phase: Idle")
        self.lbl_phase.setObjectName("phase")
        self.lbl_run_info = QLabel("")  # what is running, shown while the settings are folded away
        self.lbl_run_info.setObjectName("muted")
        row.addWidget(self.lbl_phase)
        row.addStretch(1)
        row.addWidget(self.lbl_run_info)
        self._run_switch = self._build_run_view_switch()
        row.addWidget(self._run_switch)
        self.log_find = QLineEdit()
        self.log_find.setPlaceholderText("Find in log")
        self.log_find.setClearButtonEnabled(True)
        self.log_find.setMaximumWidth(170)
        self.log_find.setToolTip("Enter finds the next match")
        self.log_find.returnPressed.connect(self._log_find)
        row.addWidget(self.log_find)
        copy_btn, save_btn, clear_btn = QPushButton("Copy log"), QPushButton("Save log..."), QPushButton("Clear")
        self._log_btns = (self.log_find, copy_btn, save_btn, clear_btn)
        for btn, symbol, tip in ((copy_btn, "copy", "Copy the log"), (save_btn, "save", "Save the log to a file"), (clear_btn, "trash", "Clear the log and the queue")):
            btn.setFlat(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            symbolize(btn, symbol, tip, width=34)
            row.addWidget(btn)
        save_btn.clicked.connect(self._log_save)
        copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(self.log.toPlainText()))
        clear_btn.clicked.connect(lambda: None if self.is_processing or self.org_busy else self._log_clear())
        self._run_head = QWidget()  # the phase, the Queue | Log switch and the log tools: nothing to switch between or search until something has run
        row.setContentsMargins(0, 0, 0, 0)
        self._run_head.setLayout(row)
        lay.addWidget(self._run_head)
        prow = QHBoxLayout()
        prow.setSpacing(12)
        self.lbl_total_prog = QLabel("Batch Progress: 0 / 0")
        self.lbl_total_prog.setMinimumWidth(190)
        self.pb_total = QProgressBar()  # a value holder, never shown: the bar along the bottom is the window's one progress bar
        self.pb_total.setRange(0, 1000)
        self.pb_total.setTextVisible(True)
        self.pb_total.setFormat("%p%")
        self.pb_total.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pb_total.valueChanged.connect(lambda v: self._bar_moved(TOOL, v))  # the bar along the bottom follows it
        self.pb_total.hide()
        self.dl_pb = QProgressBar()  # the download run's value holder, never shown either
        self.dl_pb.setRange(0, 1000)
        self.dl_pb.setTextVisible(True)
        self.dl_pb.setFormat("%p%")
        self.dl_pb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.dl_pb.valueChanged.connect(lambda v: self._bar_moved(DL, v))
        self.dl_pb.hide()
        prow.addWidget(self.lbl_total_prog)
        prow.addWidget(self.pb_total, 1)
        prow.addWidget(self.dl_pb, 1)
        prow.setContentsMargins(0, 0, 0, 0)
        self._run_prog = QWidget()
        self._run_prog.setLayout(prow)
        lay.addWidget(self._run_prog)
        self.lbl_eta = QLabel("")
        self.lbl_eta.setObjectName("muted")
        lay.addWidget(self.lbl_eta)
        self.dl_eta = QLabel("")  # the download run's speed and time left
        self.dl_eta.setObjectName("muted")
        self.dl_eta.hide()
        lay.addWidget(self.dl_eta)
        self.lbl_notice = StatusLabel("")  # the few messages that matter on pages that have no log (VPN dropped, errors)
        self.lbl_notice.setObjectName("notice")
        self.lbl_notice.setWordWrap(True)
        self.lbl_notice.hide()
        lay.addWidget(self.lbl_notice)
        self.log = QPlainTextEdit()
        self.log.setObjectName("log")
        self.log.setReadOnly(True)
        self.log.setUndoRedoEnabled(False)
        self.log.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.log.setMinimumHeight(120)
        self.log.setPlaceholderText("The live process log appears here.")
        self._log_hl = LogHighlighter(self.log.document())  # errors red, warnings amber, verified lines green
        lay.addWidget(self.log, 1)
        self.queue_view = QueueView()  # the same run, one row a file; it is what the panel shows until Log is chosen
        lay.addWidget(self.queue_view, 1)
        self.log.setVisible(self._run_view != "queue")
        self._run_panel, self._log_shown, self._panel_mode = panel, True, "conv"
        self._idle_timer = QTimer(panel)  # a light check twice a second: the idle chrome comes and goes with the run, whichever code starts or ends it
        self._idle_timer.timeout.connect(self._sync_idle_chrome)
        self._idle_timer.start(400)
        self._sync_idle_chrome()
        return panel

    def _sync_idle_chrome(self) -> None:
        """Nothing has run (no queue rows, an empty log, nothing in progress): the page shows only its empty state, not 'Phase: Idle',
        'Batch Progress: 0 / 0', the Queue | Log switch and a log search over nothing."""
        idle = not (getattr(self, "is_processing", False) or getattr(self, "org_busy", False) or len(self.queue_view.queue) or not self.log.document().isEmpty())
        for box in (self._run_head, self._run_prog):
            if box.isHidden() != idle:
                box.setVisible(not idle)

    def _build_run_view_switch(self) -> QWidget:
        """Queue | Log: two faces of the run. Queue is a row a file with its progress and what it saved; Log is every line the
        tools wrote, for when something needs reading closely."""
        self._run_view = "queue"
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.view_queue, self.view_log = QPushButton("Queue"), QPushButton("Log")
        group = QButtonGroup(box)
        group.setExclusive(True)
        for button, first, tip in ((self.view_queue, True, "Every file as a row, with its progress and what it saved."),
                                   (self.view_log, False, "The tools' own output, line by line.")):
            button.setCheckable(True)
            button.setToolTip(tip)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            T.bind_css(button, lambda first=first: segment_css(first).replace("padding: 8px 14px", "padding: 3px 12px"))
            group.addButton(button)
            lay.addWidget(button)
        self.view_queue.setChecked(True)
        self.view_queue.toggled.connect(lambda on: self._set_run_view("queue" if on else "log"))
        return box

    def _set_run_view(self, view: str) -> None:
        """Show the queue or the log in the panel (a conversion page's panel; the other pages have neither)."""
        if view == self._run_view:
            return
        self._run_view = view
        conv = self._panel_mode == "conv"
        queue = conv and view == "queue"
        motion.set_visible(self.log, conv and not queue, axis="height", animate=False)
        motion.set_visible(self.queue_view, queue, axis="height", animate=False)

    def _tool_target(self) -> tuple[str, str] | None:
        """(page, what it is doing) of the conversion or Organise job in progress, or None. A scan has no progress to show, so it doesn't count."""
        if self.is_processing:
            return getattr(self, "_run_page", self.current_page), getattr(self, "_run_label", "Working...")
        if self.org_busy and (label := getattr(self, "_org_label", "Working...")) != "Scanning...":
            return getattr(self, "_org_page", self.current_page), label
        return None

    def _dl_target(self) -> tuple[str, str] | None:
        """(page, what it is doing) of the download run, or None."""
        return (self._dl_page, self._dl_label) if self.dl_runner is not None else None

    def _art_target(self) -> tuple[str, str] | None:
        """(page, what it is doing) while the Games page is fetching covers and details in the background, else None."""
        prog = getattr(self, "_gm_progress", None)
        return ("games", "Getting covers and details") if prog is not None and prog.running() else None

    def _fetch_target(self) -> tuple[str, str] | None:
        """(page, what it is doing) while a Fetch pictures wizard run is going, else None."""
        job = getattr(self, "_gm_job", None)
        return ("games", "Fetching pictures") if job is not None and job.progress.running() else None

    def _import_target(self) -> tuple[str, str] | None:
        """(page, what it is doing) while a YouTube Music library import runs in the background, else None."""
        return ("sound", "Importing from YouTube Music") if getattr(self, "_yti_stop", None) is not None else None

    def _run_target(self) -> tuple[str, str] | None:
        """The job the bar along the bottom would stand for first: a conversion, else the download run."""
        return self._tool_target() or self._dl_target()

    def _away_from_run(self) -> bool:
        """The run this page's log and bar belong to is going, but was started from another page. (A download going does not
        take the conversion pages' log and bar away, and the other way round: they are separate runs.)"""
        mode = self._current_mode()
        target = (self._dl_target() if mode == "dl" else self._run_target() if mode in ("games", "recomps", "emus")
                  else self._tool_target())
        return target is not None and target[0] != self.current_page

    def _bar_moved(self, view: str, value: int) -> None:
        """The bar along the bottom follows the progress of the job it stands for."""
        if getattr(self, "_bar_view", None) == view:
            self.run_bar.set_value(value)

    def _runbar_sync(self) -> None:
        """Show or hide the bar along the bottom, and say what it is for. It is the window's one progress bar: up while any job runs,
        on whatever page is showing, and clicking it goes to the page doing the work. No page carries a bar of its own."""
        bar = getattr(self, "run_bar", None)
        if bar is None or not hasattr(self, "_panel_mode"):
            return
        jobs = bar_jobs(self._tool_target(), self._dl_target(), self._art_target(), self._import_target(), self._fetch_target())  # a conversion first, then the download, the Fetch pictures run, the covers, the import
        away = bool(jobs)
        if away:
            view, key, _label = jobs[0]
            title, detail, value = self._away_facts(jobs)
            bar.set_info(title, detail, self._art_tip() if view == ART else self._fetch_tip() if view == FETCH else "")
            self._bar_view, self._bar_page = view, key
            bar.set_value(value)
        motion.set_visible(bar, away)
        self._apply_panel_mode(self._current_mode())  # this page's own log and bar, or none while the job is elsewhere
        if hasattr(self, "start_btn"):
            self._update_start_text()

    def _art_note(self) -> str:
        """A line for the bar when LaunchBox has asked Distill to slow down (it is waiting, and will carry on by itself)."""
        wait = lbthrottle.pages().cooling()
        return f"LaunchBox asked for a pause, resuming in {max(1, round(wait))}s" if wait > 0.5 else ""

    def _fetch_tip(self) -> str:
        return artprogress.job_tooltip(self._gm_job.progress.snapshot(), self._art_note())

    def _art_tip(self) -> str:
        return artprogress.tooltip(self._gm_progress.snapshot(), self._art_note())

    def _away_facts(self, away_jobs: list) -> tuple[str, str, int]:
        """(page title, "Converting  |  3 / 12  (+1 more)", how far 0..1000) for the first of the jobs running on another page."""
        view, key, label = away_jobs[0]
        if view == IMPORT:  # the YouTube Music import: how many albums and artists are looked up, and how long it will take
            prog = self._yti_prog
            more = f"  (+{len(away_jobs) - 1} more)" if len(away_jobs) > 1 else ""
            return PAGE_INFO[key][0] if key in PAGE_INFO else key, prog.detail() + more, round(prog.fraction * 1000)
        if view == FETCH:  # a Fetch pictures run: how many items are done, which are being fetched, how long it will take
            snap = self._gm_job.progress.snapshot()
            more = f"  (+{len(away_jobs) - 1} more)" if len(away_jobs) > 1 else ""
            return PAGE_INFO[key][0] if key in PAGE_INFO else key, artprogress.job_line(snap, self._art_note()) + more, round(snap.fraction * 1000)
        if view == ART:  # the Games page's covers and details: what is being grabbed, how many are done and how long it will take
            snap = self._gm_progress.snapshot()
            more = f"  (+{len(away_jobs) - 1} more)" if len(away_jobs) > 1 else ""
            return PAGE_INFO[key][0] if key in PAGE_INFO else key, artprogress.detail_line(snap, self._art_note()) + more, round(snap.fraction * 1000)
        if view == DL:
            paused, text, value, timing = self.dl_paused, self._dl_prog_text, self.dl_pb.value(), self.dl_eta.text()
        else:
            paused, text, value, timing = (self.is_paused and self.is_processing, self.lbl_total_prog.text(), self.pb_total.value(),
                                           self.lbl_eta.text())
        count = re.search(r"\d+\s*/\s*\d+", text)
        state = "Paused" if paused else label.rstrip(".")
        more = f"  (+{len(away_jobs) - 1} more)" if len(away_jobs) > 1 else ""
        bits = eta_bits(timing)  # "3.20 MB/s  |  ~12m left": the time line of the page, in short
        detail = state + (f"  |  {count.group(0)}" if count else "") + (f"  |  {bits}" if bits else "") + more
        return PAGE_INFO[key][0] if key in PAGE_INFO else key, detail, value

    def _apply_panel_mode(self, mode: str) -> None:
        """Conversion pages show the whole run panel with its live log. Download keeps only the overall bar and the
        speed / ETA line (the table has per-file status). Organise has per-row status, so its panel is hidden."""
        kind = mode if mode in ("dl", "org", "games", "recomps", "emus") else "conv"
        if self._away_from_run():
            kind = "away"  # the log and bar belong to the job running on another page; the bar along the bottom stands for them here
        if self.current_page == "sound":
            kind = "sound"  # Distill Resonance has no log: its page fills the window and its own bar sits along the bottom (st_dock)
        if kind == self._panel_mode:
            return
        before, self._panel_mode = self._panel_mode, kind
        conv = kind == "conv"
        self._log_shown = conv
        dl = kind == "dl"  # the Download pages show the download run's own bar and speed line
        for w, shown in ((self.lbl_eta, not dl), (self.dl_eta, dl)):  # (the bars themselves are never shown: the bar along the bottom is)
            w.setVisible(shown)
        hides_panel = ("org", "games", "recomps", "emus", "away", "sound")
        self._panel_gen = gen = getattr(self, "_panel_gen", 0) + 1  # a change of mind cancels what the last one had pending
        if (running := getattr(self, "_panel_anim", None)) is not None:
            running.stop()
        # Between the two pages that keep the panel (Convert and Download) the change is animated: the rows and the
        # log fold and fade, and the panel's height glides. Anything that hides the panel outright is a cut.
        glide = (motion.on() and self.isVisible() and self._run_panel.isVisible()
                 and kind not in hides_panel and before not in hides_panel)
        for w in (self.lbl_phase, self.lbl_run_info, self.lbl_total_prog, self.settings_btn, self._run_switch, *self._log_btns):
            motion.set_visible(w, conv, axis="width", animate=glide)  # (Queue | Log only means something on a conversion page: on Downloads it did nothing)  # (settings_btn sits in the page header, in a row)
        queue = conv and self._run_view == "queue"
        motion.set_visible(self.log, conv and not queue, axis="height", animate=glide)
        motion.set_visible(self.queue_view, queue, axis="height", animate=glide)
        motion.set_visible(self.lbl_notice, not conv, axis="height", animate=glide)
        self._run_panel.setVisible(kind not in hides_panel)
        if not conv:
            self._set_settings_visible(True)
        elif before == "away" and self.is_processing:
            self._set_settings_visible(False)  # back on the running page: the log gets the window again, as it had
        else:
            self._restore_options_fold()
        self.splitter.handle(1).setEnabled(conv)
        if not glide:
            self._settle_panel(conv)
        elif conv:  # opening up: the panel grows while its rows and log open
            self._run_panel.setMaximumHeight(16777215)
            saved = getattr(self, "_p_splitter", [640, 260])
            self._glide_panel(gen, round(sum(self.splitter.sizes()) * saved[1] / max(sum(saved), 1)), lambda: self._settle_panel(True))
        else:  # closing down: once the log has folded away, the panel shrinks to what is left
            QTimer.singleShot(240, lambda: self._shrink_panel(gen))

    def _fit_options_pane(self) -> None:
        """The options pane is only as tall as its cards, and the log takes whatever height the window has to spare: a tall window used to
        leave a blank band between the last card and the log. A handle the person has dragged is respected: it is only ever shrunk to fit."""
        anim = getattr(self, "_panel_anim", None)
        if getattr(self, "_panel_mode", "conv") != "conv" or not self.settings_scroll.isVisible() \
                or (anim is not None and anim.state() == QAbstractAnimation.State.Running):
            return
        sizes = self.splitter.sizes()
        total = sum(sizes)
        if total <= 0 or len(sizes) != 2:
            return
        content = self.settings_scroll.widget().sizeHint().height() + 6
        want = min(content, max(total - 220, 0))  # (never starve the log)
        if getattr(self, "_splitter_user", False):
            want = min(sizes[0], want)
        if want > 0 and abs(want - sizes[0]) > 2:
            self.splitter.setSizes([want, total - want])

    def _settle_panel(self, conv: bool) -> None:
        """Where the panel ends up: free to take the saved share of the window, or pinned to just its content."""
        if conv:
            self._run_panel.setMaximumHeight(16777215)
            self.splitter.setSizes(getattr(self, "_p_splitter", [640, 260]))
            QTimer.singleShot(0, self._fit_options_pane)
        else:
            self._run_panel.setMaximumHeight(self._run_panel.layout().totalSizeHint().height())

    def _shrink_panel(self, gen: int) -> None:
        if gen == self._panel_gen and self._panel_mode != "conv":
            self._glide_panel(gen, self._run_panel.layout().totalSizeHint().height(), lambda: self._settle_panel(False))

    def _glide_panel(self, gen: int, bottom: int, done) -> None:
        """Ease the panel (the splitter's lower pane) to `bottom` pixels tall, then call `done`."""
        sizes = self.splitter.sizes()
        total = sum(sizes)
        anim = QVariantAnimation(self, duration=220, startValue=float(sizes[1]), endValue=float(max(bottom, 0)))
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.valueChanged.connect(lambda v: self.splitter.setSizes([total - round(float(v)), round(float(v))]))
        anim.finished.connect(lambda: done() if gen == self._panel_gen else None)
        self._panel_anim = anim
        anim.start()

    def _poll_events(self) -> None:
        """Workers never touch Qt; they post events here. One batched redraw per tick."""
        events = []
        try:
            while True:
                events.append(self.ui_q.get_nowait())
        except queue.Empty:
            pass
        if events:
            self._apply_events(events)
        self._refresh_eta()
        self._refresh_dl()
        self._art_bar_tick()

    def _art_bar_tick(self) -> None:
        """Keep the bar along the bottom up to date with the Games page's cover and details fetch (a few times a second is plenty)."""
        prog, job = getattr(self, "_gm_progress", None), getattr(self, "_gm_job", None)
        fetching = job is not None and job.progress.running()
        if fetching:
            self._gm_job_flush()  # covers a Fetch pictures run has found show up in the grid as they arrive
        running, now = (prog is not None and prog.running()) or fetching, time.monotonic()
        if running != getattr(self, "_art_was_running", False):
            self._art_was_running = running
            self._runbar_sync()  # it started or ended: the bar comes or goes
        elif running and getattr(self, "_bar_view", None) in (ART, FETCH) and now - getattr(self, "_art_bar_at", 0.0) >= 0.25:
            self._art_bar_at = now
            self._runbar_sync()

    # -- the live log: every line is a text block, and a task line is rewritten in place as it progresses
    def _log_write(self, text: str) -> None:
        cur = QTextCursor(self.log.document())
        cur.movePosition(QTextCursor.MoveOperation.End)
        cur.insertText(text + "\n")

    def _task_new(self, tid: int, text: str) -> None:
        self.queue_view.task_new(tid, text)
        cur = QTextCursor(self.log.document())
        cur.movePosition(QTextCursor.MoveOperation.End)
        self._tasks[tid] = [cur.blockNumber(), text.count("\n") + 1]
        cur.insertText(text + "\n")

    def _task_update(self, tid: int, text: str) -> None:
        self.queue_view.task_update(tid, text)
        entry = self._tasks.get(tid)
        if entry is None:
            return
        start, lines = entry
        doc = self.log.document()
        first, last = doc.findBlockByNumber(start), doc.findBlockByNumber(start + lines - 1)
        if not first.isValid() or not last.isValid():
            return
        cur = QTextCursor(first)
        cur.setPosition(last.position() + last.length() - 1, QTextCursor.MoveMode.KeepAnchor)
        cur.insertText(text)
        if (now := text.count("\n") + 1) != lines:  # a task that grew or shrank pushes the later ones along
            entry[1] = now
            for other in self._tasks.values():
                if other[0] > start:
                    other[0] += now - lines

    def _log_clear(self) -> None:
        self.log.clear()
        self.queue_view.clear()
        self._tasks.clear()
        self.lbl_notice.setText("")

    def _safe_event(self, handler, ev: tuple) -> None:
        """Run one page's handler for one event. If it raises, the error goes to the crash file and the rest of this tick's events still run (they
        used to be thrown away with it, which left a bar or a spinner stuck on a job that had finished)."""
        try:
            handler(ev)
        except Exception as exc:  # noqa: BLE001 - one bad event must not take the window's other events with it
            crashlog.record(type(exc), exc, exc.__traceback__, f"event {ev[0]}")

    def _apply_events(self, events: list[tuple]) -> None:
        # Only the newest progress update per task matters within one tick.
        newest = {ev[1]: i for i, ev in enumerate(events) if ev[0] == "update"}
        bar = self.log.verticalScrollBar()
        follow = bar.value() >= bar.maximum() - 4  # stay on the newest line unless the person scrolled up
        finished, summary, dl_finished, dl_result, sizes_changed = False, None, False, None, False
        for i, ev in enumerate(events):
            match ev:
                case ("log", msg):
                    self._log_write(msg)
                case (str() as name, *_rest) if name.startswith("recomp_"):
                    self._rc_event(ev)
                case (str() as name, *_rest) if name.startswith("preview_"):
                    self._pv_event(ev)
                case (str() as name, *_rest) if name.startswith("games_"):
                    self._safe_event(self._gm_event, ev)
                case (str() as name, *_rest) if name.startswith("emu_"):
                    self._em_event(ev)
                case ("notice", text):
                    self.lbl_notice.setText(text)
                case ("org_note", key, token, text) if token == self.org[key].token:
                    self.org[key].status.setText(text)
                case ("org_row", key, i, text):
                    if (item := self.org[key].tree.topLevelItem(i)) is not None:
                        item.setText(2, text)
                        item.setForeground(2, T.bad if text.startswith("Failed") else T.fg)
                        if (reveal := self.org[key].reveal) is not None:  # a wash of colour, so you see where it is up to
                            reveal.flash(i, T.bad if text.startswith("Failed") else T.ok)
                case ("new", tid, text):
                    self._task_new(tid, text)
                case ("update", tid, state, msg) if newest[tid] == i:
                    self._task_update(tid, f"{state} {msg}")
                case ("progress", phase, cur, total):
                    self._update_ui_state(phase, cur, total)
                case ("bar", done, total):  # a title is part-way: the bar shows it, the count stays whole titles
                    self._set_bar(done, total)
                case (name, text) if name.endswith("_status") and name[:-7] in TOOLS:
                    self._set_tool_status(name[:-7], text)
                case (name, path) if name.endswith("_path") and name[:-5] in TOOLS:
                    self._tool_path_found(name[:-5], path)
                    self._refresh_markers()
                case (name, busy) if name.endswith("_busy") and name[:-5] in TOOLS:
                    (self._installing.add if busy else self._installing.discard)(name[:-5])
                    self._refresh_markers()
                case (name,) if name.endswith("_ready") and name[:-6] in TOOLS:
                    self._tool_ready(name[:-6])
                case ("work", done, total):
                    self._work = (done, total)
                    if not self._samples or self._samples[-1][1] != done:
                        self._samples.append((self._active_secs(), done))
                    self._refresh_eta(force=True)
                case ("done", result):
                    finished, summary = True, result
                case ("org_scan", key, token, findings, message, error, step) if token == self.org[key].token:
                    self._org_show(key, findings, message, error, step)
                case ("org_done", key, ok, failures):  # popups wait until this redraw is done
                    QTimer.singleShot(0, lambda k=key, o=ok, f=failures: self._org_finished(k, o, f))
                case (str() as name, *_rest) if name.startswith("ar_"):
                    self._safe_event(self._st_on_artist_event, ev)
                case ("dl_files", token, files, errors) if token == self._dl_token:
                    for err in errors:
                        self._log_write(f"Link problem: {err}")
                    self._dl_populate(files, errors)
                case ("st_found", token, row, res) if token == self._st_token:
                    self._st_on_found(row, res)
                case ("st_tracks", token, row, album, files, error) if token == self._st_token:
                    self._st_on_tracks(row, album, files, error)
                case ("st_local", found):
                    self._st_on_local(found)
                case ("st_khi", ok, text):
                    self._st_on_khi(ok, text)
                case ("st_browse", kind, token, payload, pages, error):
                    self._st_on_browse(kind, token, payload, pages, error)
                case ("st_export", path, count, skipped, error):
                    self._st_on_export(path, count, skipped, error)
                case ("st_home", key, albums, error):
                    self._st_on_home(key, albums, error)
                case ("st_files", key, files, error):
                    self._st_on_files(key, files, error)
                case ("st_resolved", token, out):
                    self._st_on_resolved(token, out)
                case ("st_stream", token, index, url, error):
                    self._st_on_stream(token, index, url, error)
                case ("st_art", url, data):
                    self._st_on_art(url, data)
                case ("st_warm", url, source, local, error):
                    self._st_on_warm(url, source, local, error)
                case ("st_finished", text, made):
                    self._st_on_finished(text, made)
                case ("st_searched", token) if token == self._st_token:
                    self._st_on_searched()
                case ("dl_size", token, rf, size) if token == self._dl_token:  # found by file: its row may have moved
                    if rf.size is None and (row := self.dl_model.row_of(rf)) is not None:
                        rf.size = size
                        self.dl_model.size_changed(row)
                        sizes_changed = True
                case ("dl_note", token, text) if token == self._dl_token:
                    self.dl_status.setText(text)
                case ("dl_size_run", idx, size):
                    if idx < len(self.dl_files):
                        self.dl_files[idx].size = size
                        self.dl_model.size_changed(idx)
                case ("dl_row", idx, text):
                    self.dl_model.set_status(idx, text)
                    self._dl_flash(idx, text)
                case ("dl_scan_row", epoch, idx, text) if epoch == self._dl_epoch:
                    self.dl_model.set_status(idx, text)
                case ("dl_deleted", count, problems):  # popups wait until this redraw is done
                    QTimer.singleShot(0, lambda c=count, p=problems: self._dl_deleted(c, p))
                case ("dl_source", idx, text):
                    self.dl_model.set_source(idx, text)
                case ("dl_speed", idx, text):
                    self.dl_model.set_speed(idx, text)
                case ("dl_done", result):
                    dl_finished, dl_result = True, result
        if follow:
            bar.setValue(bar.maximum())
        if sizes_changed:
            self._dl_update_sel()
        if finished:  # a conversion (or other tool job) is over
            self._cleanup_ui()
            if summary:
                QTimer.singleShot(0, lambda s=summary: self._show_summary(s))
        if dl_finished:  # the download run is over (a conversion going alongside it is not touched)
            self._dl_save_soon()  # a restart must not think it was interrupted
            self._refresh_dl(True)  # land the bar on its final value before the cleanup text
            self._dl_cleanup_ui()
            if self._dl_after_run():
                dl_result = None  # files were lined up behind this run: it starts now, and reports when it ends
            if dl_result is not None:
                QTimer.singleShot(0, lambda r=dl_result: self._show_dl_summary(r))

    def _active_secs(self) -> float:
        """Seconds the batch has actually been running (paused time doesn't count)."""
        if self._t0 is None:
            return 0.0
        now = time.monotonic()
        return now - self._t0 - self._paused_total - (now - self._pause_t if self._pause_t else 0.0)

    def _set_bar(self, done: float, total: float) -> None:
        """QProgressBar is 32-bit, and byte counts of a big download are not, so it always runs 0..1000."""
        value = int(1000 * min(1.0, max(0.0, done / total))) if total > 0 else 0
        motion.ease_value(self.pb_total, value)  # forward progress glides; a reset jumps
        if self.is_processing or self.org_busy:
            self._title_progress(value // 10)  # progress in the title bar, for when the window is behind another

    def _refresh_eta(self, force: bool = False) -> None:
        if not self.is_processing or self._t0 is None:
            return
        now = time.monotonic()
        if not force and now - self._eta_tick < 1.0:
            return
        self._eta_tick = now
        elapsed = self._active_secs()
        done, total = self._work
        head = f"Elapsed: {fmt_duration(elapsed)}"
        if self.is_paused:
            self.lbl_eta.setText(f"{head}   |   Paused")
            return
        # Pace over the last dozen finished titles, weighted by size; the open interval since the
        # last one counts too, so a long stall stretches the estimate instead of hiding behind it.
        t_first, b_first = self._samples[0] if self._samples else (0.0, 0)
        gained = done - b_first
        if gained <= 0 or elapsed <= t_first or total <= 0:
            self.lbl_eta.setText(f"{head}   |   Estimating time remaining (needs the first finished title)...")
            return
        left = max(0, total - done) / (gained / (elapsed - t_first))
        finish = (datetime.now() + timedelta(seconds=left)).strftime("%a %I:%M %p").replace(" 0", " ", 1)
        self.lbl_eta.setText(f"{head}   |   Est. remaining: ~{fmt_duration(left)}   |   Done around {finish}")

    def _update_ui_state(self, phase: str, current: int, total: int) -> None:
        self.lbl_phase.setText(f"Phase: {phase}")
        self._set_bar(current, total)
        kind = "Organise" if phase == "Organising" else "Batch"
        self.lbl_total_prog.setText(f"{kind} Progress: {current} / {total}")

    def _cleanup_ui(self) -> None:
        self.queue_view.set_running(False)  # a row that was cut short (Stop) says so rather than looking busy for ever
        secs = self._active_secs()
        stopped = self._stopping
        self._title_progress(None)
        self.is_processing = False
        self.runner = None
        self.lbl_phase.setText("Phase: Stopped" if self._stopping else "Phase: Complete")
        self.lbl_eta.setText(f"{'Stopped after' if self._stopping else 'Finished in'} {fmt_duration(self._active_secs())}")
        self._stopping = False
        self._t0 = None
        self.lbl_run_info.setText("")
        self._set_settings_visible(True)
        self._sync_run_controls()  # back to "Start ...", and Pause and Stop go quiet
        self._runbar_sync()  # the bar along the bottom goes, and this page's own panel comes back
        if not stopped:
            self._notify_run_done(secs)

    def _toggle_pause(self) -> None:
        if view_of(self._current_mode()) == DL:  # the Download pages pause the download run, every other page the conversion
            self._dl_toggle_pause()
            return
        if self.is_paused:
            self.is_paused = False
            if self._pause_t is not None:
                self._paused_total += time.monotonic() - self._pause_t
                self._pause_t = None
            self.pause_event.set()
            self.ui_q.put(("log", "--- RESUMED: Pulling new jobs from queue ---"))
        else:
            self.is_paused = True
            self._pause_t = time.monotonic()
            self.pause_event.clear()
            self.ui_q.put(("log", "--- PAUSED: Active conversions will finish, but no new jobs will start ---"))
        self._sync_run_controls()  # the button says Resume while paused

    def _stop_run(self) -> None:
        if self.org_busy:
            if not self._org_stop.is_set():
                self._org_stop.set()  # checked between items: the current item finishes, the rest are left alone
                self._sync_run_controls()
                self.lbl_phase.setText("Phase: Stopping...")
                self.ui_q.put(("log", "--- STOP requested: finishing the current item ---"))
            return
        if view_of(self._current_mode()) == DL:  # the Download pages stop the download run, every other page the conversion
            self._dl_stop_run()
            return
        runner = self.runner
        if not self.is_processing or runner is None or self._stopping:
            return
        keeps = "Active tools are killed and their partial output is deleted. Finished items are kept."
        if not self._ask("Stop", f"Stop the run now?\n\n{keeps}"):
            return
        self._stopping = True
        self._sync_run_controls()
        self.lbl_phase.setText("Phase: Stopping...")
        self.ui_q.put(("log", "--- STOP requested ---"))
        threading.Thread(target=runner.shutdown, daemon=True).start()  # killing children can take a moment

    @staticmethod
    def _run_info(cfg: Config | SwitchConfig) -> str:
        if isinstance(cfg, SwitchConfig):
            text = f"{cfg.kind}  |  {cfg.source}  ->  {cfg.dest or 'alongside the sources'}"
            return text if len(text) <= 80 else text[:38] + "..." + text[-39:]
        text = f"{cfg.mode.upper()}  |  {cfg.source}  ->  {cfg.dest or 'alongside the sources'}"
        return text if len(text) <= 80 else text[:38] + "..." + text[-39:]

    def _start_processing(self) -> None:
        mode = self._current_mode()
        if view_of(mode) == DL:  # a download has its own run: a conversion going does not stop one starting, or the other way round
            if self.dl_runner is None:
                self._st_download() if self.current_page == "sound" else self._start_download()
            return
        if self.is_processing:
            return
        if mode == "switch":
            self._sw_start()
            return
        if mode in ("games", "recomps", "emus"):  # nothing to start here: installs are per project
            return
        if mode == "org":
            self._org_apply()
        elif cfg := self._build_config(mode):
            self._launch(cfg, self._drop_only(mode))  # a dropped file runs alone, not the rest of its folder

    def _build_config(self, mode: str) -> Config | None:
        """Read the page's widgets into a Config, or tell the person what is wrong and return None."""
        clean = self._clean
        tv = self.tabs[mode]
        source_raw, dest_raw = clean(tv.source.text()), clean(tv.dest.text())
        source = Path(source_raw)
        tools = self._resolved_tools()
        ps3_keys = resolve_tool_path(clean(self.ps3_keys.text()))
        engine_mode = "pkg" if mode == "pkg5" else mode  # the PS5 page is the "pkg" engine mode with pkg-to-anyps5
        ps5_target = "kyty" if self.ps5_kyty.isChecked() else "anyps5"
        relink = mode == "pkg5" and ps5_target == "anyps5"
        packs_zar_pkg = self.pkg_zar.isChecked() if mode == "pkg" else mode == "pkg5" and ps5_target == "kyty"
        pkg_output = "zar" if packs_zar_pkg else "folder"
        pkg_tool = "anyps5" if mode == "pkg5" else "shadplus"  # PKG_TOOLS' keys are TOOLS' names

        if not source_raw or not source.is_dir():
            self._error("Error", f"Please select a valid source directory.\n\nPath checked: {source}")
            return None
        if not self._tools_ok(mode, engine_mode, tools, pkg_tool=pkg_tool, relink=relink,
                              packs_zar=mode == "zar" or pkg_output == "zar", ps3_keys=ps3_keys):
            return None
        temp_raw = clean(self.temp_dir.text())
        if temp_raw and not Path(temp_raw).is_dir():
            self._error("Error", f"The temp folder does not exist.\n\nPath checked: {temp_raw}")
            return None

        return Config(
            source=source,
            dest=Path(dest_raw) if dest_raw else None,
            chdman=tools["chdman"],
            extract=mode != "zar" and tv.extract.isChecked(),
            verify=tv.verify.isChecked() or engine_mode in ("pkg", "ps3"),  # the PKG check is cheap and always runs
            delete=tv.delete.isChecked(),
            platform_folders=True,  # always: a blank Destination files results by platform inside the source folder
            thread_budget=max(1, self.thread_budget.value()),
            dolphintool=tools["dolphin"],
            maxcso=tools["maxcso"],
            pkgext=tools["shadplus"],
            anyps5=tools["anyps5"],
            zarchive=tools["zarchive"],
            xdvdfs=tools["xdvdfs"],
            ps3dec=tools["ps3qdd"],
            ps3_keys=ps3_keys,
            ps3_output=PS3_OUTPUTS.get(self.ps3_output.currentText(), "iso"),
            relinker=tools["relinker"] if relink else "",
            ps5_target=ps5_target,
            pkg_output=pkg_output,
            pkg_tool=pkg_tool,
            pkg_merge=mode == "pkg" and self.pkg_merge.isChecked(),
            pkg_layout=PKG_LAYOUTS.get(self.pkg_layout.currentText(), "folder"),
            mode=engine_mode,
            rvz_scrub=self.rvz_scrub.isChecked(),
            rvz_level=min(RVZ_MAX_LEVEL, max(1, self.rvz_level.value())),
            chd_compression=self.chd_compression.currentData() or "default",
            cso_speed=self.cso_speed.currentData() or "default",
            io_mode=self.io_mode.currentData() or "auto",
            temp_dir=temp_raw,
        )

    def _launch(self, cfg: Config | SwitchConfig, only: frozenset[Path] | None = None) -> None:
        self._last_cfg = cfg
        self._t0, self._paused_total, self._pause_t = time.monotonic(), 0.0, None
        self._work, self._eta_tick = (0, 0), 0.0
        self._samples.clear()
        self._samples.append((0.0, 0))
        self.lbl_eta.setText("")
        self.is_processing = True
        if only is None or not hasattr(self, "_run_label"):  # a retry keeps the wording of the run it repeats
            self._begin_run_label()
        else:
            self._update_start_text()
        self.is_paused = False
        self.queue_view.begin_run(keep=only is not None)  # a retry keeps the earlier rows, dimmed, beside the new ones
        self.queue_view.set_running(True)
        self.pause_event.set()
        self._sync_run_controls()  # Start goes quiet, Pause and Stop come alive
        self._update_ui_state("Initializing", 0, 1)
        self.lbl_run_info.setText(self._run_info(cfg))
        self._set_settings_visible(False)  # the log gets the window while a batch runs
        if only is None:
            self._log_clear()
        else:  # a retry keeps the earlier log so the original errors stay readable
            self.ui_q.put(("log", f"\n=== RETRYING {len(only)} failed item(s) ===\n"))
        self.runner = (SwitchRunner if isinstance(cfg, SwitchConfig) else BatchRunner)(cfg, self.ui_q.put, self.pause_event, only)
        threading.Thread(target=self.runner.run, daemon=True).start()

    def _retry(self, paths: frozenset[Path]) -> None:
        if not self.is_processing and self._last_cfg:
            self._launch(self._last_cfg, only=paths)

    def _show_summary(self, summary: BatchSummary) -> None:
        report = space_report(summary)
        if not summary.failures:
            self._toast(f"Batch complete: all {summary.total} item(s) finished successfully."
                        + (f"  {report}" if report else ""), "ok", 15000)
            return
        SummaryDialog(self, summary, report, self._retry).open()
