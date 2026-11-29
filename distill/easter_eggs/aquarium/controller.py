"""The one thing the window talks to. It owns the tank, the water layer and the corner controls, and keeps them tied to the window:

- The squid. He hides under a random square of the window. The window is asked for a picture of that square (a grab of the real UI, kept
  fresh while he peeks), and that picture is drawn over the real UI, so the square looks like it was never touched until he lifts it. When he
  opens shop the picture is shifted aside, and his arms bring out the wares; everything is drawn in the water layer, so nothing in Distill
  moves or is covered for real.
- Clicks. The water never takes a mouse event itself. This watches presses on the window (an application-wide event filter) and keeps
  only those that land on something of the tank's: the squid in his gap, one of his wares, the shifted square, a pearl, a crab, seaweed
  (click, or press and drag across it to cut) - or, in Feed Mode, anywhere (drops food; fish become clickable). Everything else goes on to
  Distill untouched. The release of a kept press is kept too, so nothing underneath is half-clicked. Feed Mode switches itself off after a while.
- Time. One QTimer at ~60 frames a second, each step at most MAX_DT long. When the window is minimized or hidden, or the tank is hidden,
  the timer stops (nothing simulated, nothing painted); on return that time is credited like time spent closed (offline.apply).
- Saving. Every 30 s, when paused, on any purchase or switch, and from shutdown() (the window calls it on close)."""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QWidget

from ...ui import motion as ui_motion
from . import catalog as C
from . import offline, store
from .hud import BUTTON, HudButton, HudCounter, HudNumber
from .overlay import AquariumOverlay
from .sfx import Sfx

MARGIN = 12  # gap between the controls and the window's edge
WATCHED = frozenset({QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick, QEvent.Type.MouseButtonRelease,
                     QEvent.Type.MouseMove})
HOST_EVENTS = frozenset({QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.Hide, QEvent.Type.WindowStateChange})
SOUND_FOR = {"seaweed": "snip", "pearl": "pearl", "hatch": "hatch", "lay": "hatch", "bite": "food", "food": "food"}


def _away_note(report: offline.OfflineReport) -> str:
    parts = [f"+{int(v)} {name}" for v, name in ((report.seaweed, "seaweed"), (report.pearls, "pearls")) if v >= 1]
    return f"While you were away ({offline.describe(report.seconds)}): " + ", ".join(parts) if parts and report.seconds >= 60 else ""


class AquariumController(QObject):
    def __init__(self, host: QWidget, path: Path) -> None:
        super().__init__(host)
        self.host = host
        self.path = path
        loaded = store.load(path)
        self.tank = loaded.tank
        self.unlocked = loaded.unlocked
        self.shown = loaded.visible
        self._writable = loaded.writable
        self.feed = False  # Feed Mode
        self._feed_idle = 0.0
        self._drag: str | None = None  # "cut" | "feed" while a kept press is still held
        self._swallow = False  # a press was kept: keep its release too
        self._cursor: Qt.CursorShape | None = None
        self._paused_at = time.time()
        self._since_save = 0.0
        self._last_pc = time.perf_counter()
        self._last_wall = time.time()
        self._welcome = ""
        self._counts = (-1, -1)
        self.sfx = Sfx()
        self.sfx.enabled = loaded.sfx

        self.overlay = AquariumOverlay(self.tank, host)
        self.overlay.event_hook = lambda kind: self.sfx.play(SOUND_FOR[kind]) if kind in SOUND_FOR else None
        self.tank_btn = HudButton("fish", "Show or hide the aquarium", host, boxed=True)
        self.tank_btn.clicked.connect(lambda: self.set_shown(not self.shown))
        self.feed_btn = HudButton("can", "Feed Mode: click anywhere to drop food (it switches off by itself)", host)
        self.feed_btn.clicked.connect(lambda: self.set_feed(not self.feed))
        self.info_btn = HudButton("info", "How the tank works", host)
        self.info_btn.clicked.connect(lambda: self.overlay.show_toast(
            "Cut the seaweed, click the pearls, feed the fish. Poke the squid when he peeks out from under a square.", 8.0))
        self.feed_ct = HudNumber(host)  # pellets you can still drop
        self.sfx_btn = HudButton("speaker", "Sound effects (off unless you switch them on)", host)
        self.sfx_btn.clicked.connect(lambda: self._set_sfx(not self.sfx.enabled))
        self.sfx_btn.setChecked(self.sfx.enabled)
        self.seaweed_ct = HudCounter("gem", "Seaweed: cut it from the stalks along the bottom", host)
        self.pearl_ct = HudCounter("pearl", "Pearls: dropped by your fish; click them before they are lost", host)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)

        if self.unlocked and loaded.status in ("ok", "newer") and loaded.last_saved > 0:  # the time since it was last open
            self._welcome = _away_note(offline.apply(self.tank, time.time() - loaded.last_saved))
        self._layout()
        QApplication.instance().installEventFilter(self)
        self._sync()

    # ---- the window's side ---------------------------------------------------------------------------------------
    def on_secret(self) -> None:
        """Shift + click on the logo: the first time finds the aquarium, after that it shows or hides it."""
        if not self.unlocked:
            self.unlocked, self.shown = True, True
            self.overlay.show_toast("The tank wakes up. Somewhere a square of the window is hiding something. Shift + click the logo to hide it.", 9.0)
            self._sync()
            self.save()
        else:
            self.set_shown(not self.shown)

    def shutdown(self) -> None:
        self.tank.squid.reset()
        self.timer.stop()
        self._set_cursor(None)
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        if self.unlocked:
            self.tank.settle()
            self.save()

    # ---- state ---------------------------------------------------------------------------------------------------
    def set_shown(self, on: bool) -> None:
        self.shown = bool(on)
        if not self.shown:
            self.set_feed(False)
            self.tank.squid.reset()
        self._sync()
        self.save()

    def set_feed(self, on: bool) -> None:
        self.feed = bool(on) and self.shown
        self._feed_idle = 0.0
        self.feed_btn.setChecked(self.feed)
        if self.feed:
            self.overlay.show_toast("Feed Mode: click anywhere to drop food", 3.0)
        self.overlay.update()

    def _set_sfx(self, on: bool) -> None:
        self.sfx.enabled = bool(on)
        self.sfx_btn.setChecked(self.sfx.enabled)
        self.save()

    def save(self) -> None:
        if self.unlocked and self._writable:
            store.save(self.path, self.tank, unlocked=True, visible=self.shown, sfx=self.sfx.enabled)

    def _sync(self) -> None:
        on = self.unlocked
        self.tank_btn.setVisible(on)
        self.tank_btn.setChecked(self.shown)
        for w in (self.feed_btn, self.feed_ct, self.sfx_btn, self.info_btn, self.seaweed_ct, self.pearl_ct):
            w.setVisible(on and self.shown)
        self.overlay.setVisible(on and self.shown)
        for w in (self.overlay, self.feed_btn, self.feed_ct, self.sfx_btn, self.info_btn, self.seaweed_ct, self.pearl_ct, self.tank_btn):
            w.raise_()
        self._layout()
        self._update_running()

    def _update_running(self) -> None:
        run = self.unlocked and self.shown and self.host.isVisible() and not self.host.isMinimized()
        if run and not self.timer.isActive():
            self._resume()
        elif not run and self.timer.isActive():
            self._pause()

    def _pause(self) -> None:
        self.timer.stop()
        self._set_cursor(None)
        self._drag = None
        self._paused_at = time.time()
        self.tank.settle()
        self.save()

    def _resume(self) -> None:
        gap = time.time() - self._paused_at
        if gap >= 2.0:  # time spent hidden counts like time spent closed
            self._welcome = _away_note(offline.apply(self.tank, gap)) or self._welcome
        if self._welcome:
            self.overlay.show_toast(self._welcome)
            self._welcome = ""
        self._last_pc, self._last_wall = time.perf_counter(), time.time()
        self.timer.start(C.FRAME_MS if ui_motion.on() else C.FRAME_MS_REDUCED)

    # ---- layout --------------------------------------------------------------------------------------------------
    def _layout(self) -> None:
        w, h = self.host.width(), self.host.height()
        if w < 200 or h < 200:  # a minimized window reports a stub of a size
            return
        self.overlay.setGeometry(0, 0, w, h)
        self.tank.resize(w, h)
        self.tank.nogo = [(w - 340.0, h - 360.0, 340.0, 360.0)]  # the controls: the squid never hides there, nor hangs his wares there
        bx, by = w - MARGIN - BUTTON, h - MARGIN - BUTTON
        self.tank_btn.move(bx, by)
        step = BUTTON + 14
        self.info_btn.move(bx, by - step)
        self.sfx_btn.move(bx, by - 2 * step)
        self.feed_btn.move(bx, by - 3 * step)
        self.feed_ct.move(bx - 8 - self.feed_ct.width(), by - 3 * step + (BUTTON - self.feed_ct.height()) // 2)
        self.seaweed_ct.move(bx - 12 - self.seaweed_ct.width(), by + (BUTTON - self.seaweed_ct.height()) // 2)
        self.pearl_ct.move(bx - 12 - self.pearl_ct.width(), by - 6 - self.pearl_ct.height())

    # ---- the square ----------------------------------------------------------------------------------------------
    def _snapshot(self) -> None:
        """A picture of the square of the window he is under, taken from the real UI (not from our own layer, so the fish are not in it)."""
        sq = self.tank.squid
        if sq.rect is None:
            sq.snapshot_done()
            return
        x, y, s = sq.rect
        source = self.host.centralWidget() if hasattr(self.host, "centralWidget") and self.host.centralWidget() is not None else self.host
        origin = source.mapFrom(self.host, QPoint(int(x), int(y)))
        self.overlay.tile = source.grab(QRect(origin.x(), origin.y(), int(s), int(s)))
        sq.snapshot_done()

    # ---- the clock -----------------------------------------------------------------------------------------------
    def _tick(self) -> None:
        now = time.perf_counter()
        dt = min(now - self._last_pc, C.MAX_DT)  # a long frame is not simulated in one go
        self._last_pc = now
        wall = time.time()
        gap, self._last_wall = wall - self._last_wall, wall
        if gap > 3.0:  # the computer slept, or something held the window up: that time counts like time away
            offline.apply(self.tank, gap - dt)
        self.tank.step(dt)
        if self.tank.squid.wants_snapshot:
            self._snapshot()
        self._hover()
        self.overlay.hint = False
        self.overlay.advance(dt)
        left = max(0, self.tank.max_pellets() - len(self.tank.pellets))
        if left != self.feed_ct.value:
            self.feed_ct.set_value(left)
            self._layout()
        counts = (int(self.tank.seaweed), int(self.tank.pearls))
        if counts != self._counts:
            self._counts = counts
            self.seaweed_ct.set_value(counts[0])
            self.pearl_ct.set_value(counts[1])
            self._layout()  # the counters grow to the left as the numbers do
        if self.feed:
            self._feed_idle += dt
            if self._feed_idle >= C.FEED_IDLE_S:
                self.set_feed(False)
        self._since_save += dt
        if self._since_save >= C.AUTOSAVE_S:
            self._since_save = 0.0
            self.save()
            self.timer.setInterval(C.FRAME_MS if ui_motion.on() else C.FRAME_MS_REDUCED)

    # ---- the pointer ---------------------------------------------------------------------------------------------
    def _ours(self, w: QWidget | None) -> bool:
        while w is not None:
            if w in (self.tank_btn, self.feed_btn, self.feed_ct, self.sfx_btn, self.info_btn, self.seaweed_ct, self.pearl_ct):
                return True
            w = w.parentWidget()
        return False

    def _pointer_in_tank(self, global_pos) -> tuple[int, int] | None:
        """The pointer in tank coordinates, if it is over this window's own content (not a dialog or menu above it, not our controls)."""
        if QApplication.activePopupWidget() is not None:
            return None
        under = QApplication.widgetAt(global_pos)
        if under is None or under.window() is not self.host or self._ours(under):
            return None
        local = self.overlay.mapFromGlobal(global_pos)
        return (local.x(), local.y()) if self.overlay.rect().contains(local) else None

    def _hover(self) -> None:
        at = self._pointer_in_tank(QCursor.pos())
        self.tank.pointer = None if at is None else (float(at[0]), float(at[1]))  # the seaweed shies from the cursor
        hit = self.tank.hit_test(*at, feed_mode=self.feed) if at is not None else None
        self.tank.squid.hover = None if hit is None else (hit.ref if hit.kind == "item" else (hit.kind if hit.kind in ("squid", "tile") else None))
        old = self.overlay.hover
        if (hit is None) != (old is None) or (hit is not None and old is not None and (hit.kind != old.kind or hit.ref is not old.ref or hit.k != old.k)):
            self.overlay.hover = hit
            self.overlay.update()
        if hit is not None:
            self._set_cursor(Qt.CursorShape.PointingHandCursor)
        elif at is not None and self.feed:
            self._set_cursor(Qt.CursorShape.CrossCursor)
        else:
            self._set_cursor(None)

    def _set_cursor(self, shape: Qt.CursorShape | None) -> None:
        if shape == self._cursor:
            return
        if self._cursor is not None:
            QApplication.restoreOverrideCursor()
        self._cursor = shape
        if shape is not None:
            QApplication.setOverrideCursor(QCursor(shape))

    # ---- events --------------------------------------------------------------------------------------------------
    def eventFilter(self, obj, event) -> bool:
        kind = event.type()
        if obj is self.host:
            if kind in HOST_EVENTS:
                if kind == QEvent.Type.Resize:
                    self._layout()
                else:
                    QTimer.singleShot(0, self._update_running)  # after the window has settled into its new state
            return False
        if kind not in WATCHED or not self.timer.isActive():
            return False
        if kind == QEvent.Type.MouseMove:  # only matters while a kept press is held: dragging across seaweed cuts it, dragging while feeding feeds
            if self._drag is None or not isinstance(obj, QWidget) or obj.window() is not self.host:
                return False
            local = self.overlay.mapFromGlobal(event.globalPosition().toPoint())
            if self._drag == "cut":
                self.tank.trim_at(local.x(), local.y())
            else:
                self.tank.drop_food(local.x(), local.y())
                self._feed_idle = 0.0
            return True
        if kind == QEvent.Type.MouseButtonRelease:
            self._drag = None
            if self._swallow and event.button() == Qt.MouseButton.LeftButton:
                self._swallow = False
                return True
            return False
        if event.button() != Qt.MouseButton.LeftButton or not isinstance(obj, QWidget) or obj.window() is not self.host:
            return False
        if self._ours(obj) or QApplication.activePopupWidget() is not None:
            return False
        local = self.overlay.mapFromGlobal(event.globalPosition().toPoint())
        if not self.overlay.rect().contains(local):
            return False
        kept = self._click(local.x(), local.y())
        self._swallow = kept
        return kept

    def _click(self, x: int, y: int) -> bool:
        """A press on the tank. True if the tank keeps it (the window underneath never sees it)."""
        hit = self.tank.hit_test(x, y, feed_mode=self.feed)
        if hit is not None:
            if hit.kind == "stalk":
                self._drag = "cut"  # keep the button down and sweep across more
            if hit.kind == "item":
                ok = self.tank.buy_from_squid(hit.ref)  # type: ignore[arg-type]
                self.overlay.show_toast(self.tank.last_message, 2.5)
                if ok:
                    self.sfx.play("buy")
                    self.save()
            else:
                self.tank.click(hit)
            return True
        if self.feed:
            self._feed_idle = 0.0
            self._drag = "feed"
            self.tank.drop_food(x, y)  # (a refused drop - too many pellets, too quick - still keeps the click)
            return True
        return False
