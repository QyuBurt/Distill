"""Attract mode's glue: the idle watcher that starts the show, what feeds the window from the library, and the main-window methods that start it,
read its settings and carry out Enter / P when it ends. The window is attract.py, the rules attractmath.py, the facts ../attract.py."""
from __future__ import annotations

import logging
import random
import sys
import time
from datetime import date

from PySide6.QtCore import QEvent, QLocale, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication

from .. import attract as at
from .. import attractmath as am
from .. import games as gm
from .. import winpower

INPUT_EVENTS = (QEvent.Type.KeyPress, QEvent.Type.MouseButtonPress, QEvent.Type.MouseMove, QEvent.Type.Wheel, QEvent.Type.TouchBegin)
DEFAULTS = {"on": False, "minutes": am.IDLE_MINUTES, "favourites": False, "video": True, "clock": True, "today": True, "recent": True,
            "resonance": False, "awake": False, "progress": False, "hidden": ""}


class IdleWatcher(QObject):
    """Counts the seconds since the player last touched Distill (a key, a click, the mouse, the wheel or a pad) and says `due` when the show may start."""
    due = Signal()

    def __init__(self, parent, config):
        super().__init__(parent)
        self._config = config  # () -> (enabled, minutes, Blocks)
        self._last = time.monotonic()
        self._paused = False
        self._pad_prev = (0, 0)
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        if sys.platform == "win32":  # a pad makes no Qt events, so it is looked at (ten times a second)
            self._pad_timer = QTimer(self)
            self._pad_timer.setInterval(100)
            self._pad_timer.timeout.connect(self._poll_pad)
            self._pad_timer.start()

    def eventFilter(self, obj, ev) -> bool:
        if ev.type() in INPUT_EVENTS:
            self._last = time.monotonic()
        return False

    def stop(self) -> None:
        """Take the app-wide filter off and stop the timers (the filter must never outlive this object)."""
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self._timer.stop()
        if hasattr(self, "_pad_timer"):
            self._pad_timer.stop()

    def reset(self) -> None:
        self._last = time.monotonic()

    def pause(self) -> None:
        self._paused = True

    def resume(self) -> None:
        self._paused = False
        self.reset()

    def idle_seconds(self) -> float:
        return time.monotonic() - self._last

    def _poll_pad(self) -> None:
        if self._paused:
            return
        state = winpower.pad_state()
        if am.pad_active(self._pad_prev[0], state[0], self._pad_prev[1], state[1]):
            self.reset()
        self._pad_prev = state

    def _tick(self) -> None:
        if self._paused:
            return
        enabled, minutes, blocks = self._config()
        if am.should_start(self.idle_seconds(), minutes, blocks, enabled):
            self.due.emit()


class Provider:
    """Feeds the window: which scenes (a round at a time), a game's facts, a platform's numbers. Remembers what it showed."""

    def __init__(self, store, details: dict, media_store, cfg: dict, rng: random.Random | None = None, group_of: dict | None = None, saved=None):
        self.store, self.details, self.media_store, self.cfg = store, details, media_store, cfg
        self._saved = saved  # a game id -> the details saved for it earlier (or None): the page only holds those of games opened this session
        self._read: dict[tuple, object] = {}
        self.group_of = group_of if group_of is not None else {}  # a version's id -> the id its pictures are kept under
        self.rng = rng or random.Random()
        self.shown_map = at.load_shown(store)
        self._cands: list[am.Cand] = []

    def _all(self) -> list[am.Cand]:
        released = lambda gid: d.released if (d := self.details_of(gid, local=False)) is not None else ""  # noqa: E731
        self._cands = at.candidates(self.store.games(), self.shown_map, released_of=released, key_of=lambda gid: self.group_of.get(gid, gid),
                                    has_cover=gm.cover_checker())
        return self._cands

    def details_of(self, game_id: str, local: bool = True):
        """The game's details: those the page holds, else those saved by an earlier look-up, else (with `local`) the local LaunchBox database's;
        read once each, never fetched from a site here."""
        if (d := self.details.get(game_id)) is not None:
            return d
        if self._saved is None:
            return None
        key = (game_id, local)
        if key not in self._read:
            try:
                self._read[key] = self._saved(game_id, local)
            except Exception:
                self._read[key] = None
        return self._read[key]

    def build_loop(self, last_system: str = "") -> list[am.Scene]:
        c, now = self.cfg, time.time()
        hidden = frozenset(s.strip() for s in str(c.get("hidden", "")).split(",") if s.strip())
        return am.build_loop(self._all(), now, date.today(), self.rng, hidden_systems=hidden, favorites_only=bool(c.get("favourites")),
                             recent_ids=at.recent_ids(self.shown_map), show_today=bool(c.get("today", True)), show_recent=bool(c.get("recent", True)),
                             last_system=last_system)

    def facts(self, game_id: str):
        g = self.store.get(game_id)
        return None if g is None else at.facts_for(g, self.details_of(game_id), self.media_store, key=self.group_of.get(game_id, game_id))

    def facts_split(self, game_id: str):
        """(the game's words, a function that fills in its files) or None: the words are read here (a database), the function can run on a worker."""
        g = self.store.get(game_id)
        if g is None:
            return None
        key = self.group_of.get(game_id, game_id)
        f = at.facts_words(g, self.details_of(game_id), self.media_store)

        def finish(facts=f) -> None:
            at.facts_files(facts, g, key)

        return f, finish

    def platform(self, system: str) -> dict:
        return at.platform_facts(self._cands, system)

    def shown(self, game_id: str) -> None:
        at.remember_shown(self.shown_map, game_id)

    def save(self) -> None:
        at.save_shown(self.store, self.shown_map)


class AttractMixin:
    """Main-window side of attract mode."""

    def _attract_setup(self) -> None:
        self._attract_win = None
        self._attract_provider: Provider | None = None
        self._attract_watch = IdleWatcher(self, self._attract_idle_config)
        self._attract_watch.due.connect(lambda: self._attract_start(manual=False))
        QApplication.instance().installEventFilter(self._attract_watch)
        QApplication.instance().aboutToQuit.connect(self._attract_stop)
        QShortcut(QKeySequence("Ctrl+Shift+A"), self, activated=lambda: self._attract_start(manual=True))

    def _attract_stop(self) -> None:
        """The window is closing: end a running show and take the idle watcher's event filter off the application."""
        win = getattr(self, "_attract_win", None)
        if win is not None:
            win.finish("exit")
        if getattr(self, "_attract_watch", None) is not None:
            self._attract_watch.stop()

    def _attract_cfg(self) -> dict:
        """The Settings card's values (the defaults before the card exists)."""
        c = dict(DEFAULTS)
        w = lambda name: getattr(self, name, None)  # noqa: E731
        if (b := w("attract_on")) is not None:
            c["on"] = b.isChecked()
        if (s := w("attract_minutes")) is not None:
            c["minutes"] = s.value()
        if (s := w("attract_scope")) is not None:
            c["favourites"] = s.currentIndex() == 1
        for key in ("video", "clock", "today", "recent", "resonance", "awake", "progress"):
            if (b := w(f"attract_{key}")) is not None:
                c[key] = b.isChecked()
        if (e := w("attract_hidden")) is not None:
            c["hidden"] = e.text()
        return c

    def _attract_resonance_playing(self) -> bool:
        p = getattr(self, "_st_player", None)
        try:
            from PySide6.QtMultimedia import QMediaPlayer
            return p is not None and p.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        except Exception:
            return False

    def _attract_game_running(self) -> bool:
        procs = [p for p in getattr(self, "_gm_procs", []) if getattr(p, "poll", lambda: 0)() is None]
        self._gm_procs = procs
        return bool(procs)

    def _attract_blocks(self, cfg: dict | None = None) -> am.Blocks:
        cfg = cfg or self._attract_cfg()
        return am.Blocks(game_running=self._attract_game_running(), run_active=bool(getattr(self, "is_processing", False)),
                         download_active=bool(getattr(self, "_gm_installs", None)), modal_open=QApplication.activeModalWidget() is not None,
                         splash_up=getattr(self, "_boot_splash", None) is not None, foreign_fullscreen=winpower.foreign_fullscreen(),
                         resonance_playing=self._attract_resonance_playing(), allow_resonance=bool(cfg["resonance"]))

    def _attract_idle_config(self):
        cfg = self._attract_cfg()
        here = self.isVisible() and not self.isMinimized() and self.isActiveWindow() and self._attract_win is None
        return cfg["on"] and here, cfg["minutes"], self._attract_blocks(cfg)

    def _attract_options(self, cfg: dict):
        from .attract import AttractOptions
        fmt = QLocale.system().timeFormat(QLocale.FormatType.ShortFormat).upper()
        return AttractOptions(reduce_motion=bool(getattr(self, "reduce_motion", None) and self.reduce_motion.isChecked()), show_clock=cfg["clock"],
                              clock24="AP" not in fmt, video=cfg["video"], video_sound=False, keep_awake=cfg["awake"], show_progress=cfg["progress"])

    def _attract_saved_details(self, gid: str, local: bool = True):
        """A game's description and facts without a fetch: what an earlier look-up saved, else what the local LaunchBox database knows."""
        d = gm.saved_details(gid, getattr(self, "rc_store", None))
        if d is None and local and (g := self.gm_store.get(gid)) is not None:
            d = gm.local_details(g)
        return d

    def _attract_start(self, manual: bool = False) -> None:
        if getattr(self, "_attract_win", None) is not None:
            return
        cfg = self._attract_cfg()
        if manual and self._attract_game_running():
            self._toast("A game is running, so the show would sit on top of it.", "warn", 4000)
            return
        from .attract import AttractWindow
        self._attract_provider = Provider(self.gm_store, getattr(self, "_gm_details", {}), getattr(self, "media_store", None), cfg,
                                           group_of=getattr(self, "_gm_group_of", None),
                                           saved=self._attract_saved_details)
        win = AttractWindow(self._attract_provider, self._attract_options(cfg), screen=self.screen())
        win.finished.connect(self._attract_done)
        self._attract_win = win
        self._attract_watch.pause()
        self.setUpdatesEnabled(False)  # the window under the show is hidden from view, not from Qt: its animations would go on painting at full rate
        if not win.begin():
            self._attract_provider = None
            win.deleteLater()
            self.setUpdatesEnabled(True)
            self._attract_win = None
            self._attract_watch.resume()
            if manual:
                self._toast("Nothing to show yet: attract mode needs games with a cover or a backdrop.", "info", 5000)

    def _attract_done(self, action: str, gid: str, system: str) -> None:
        """The show ended: bring the window back and do what the player asked (Enter: the game's page; P: play it)."""
        if self._attract_provider is not None:
            provider, self._attract_provider = self._attract_provider, None
            try:
                provider.save()
            except Exception as exc:
                # Failure to save the recent-show history must never freeze the library.
                logging.warning("Could not save Attract history: %s", exc)
        self._attract_win = None
        self._attract_watch.resume()
        self.setUpdatesEnabled(True)  # (repaints the whole window once)
        self.raise_()
        self.activateWindow()
        if action == "exit":
            return
        self._show_page("games")
        if gid:
            self._gm_show_detail(gid)
            if action == "play":
                QTimer.singleShot(250, self._gm_play)  # (an install that finishes starts the game itself)
        elif system and hasattr(self, "_gm_goto_system"):
            self._gm_goto_system(system)
