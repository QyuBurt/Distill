"""Attract mode's window: a full-screen show of platforms and games over a slow colour wash made from each title (the same colours a poster-less
cover gets), with the clock, the details and a trailer when there is one. The widget owns the show and input even when an optional Qt Quick window presents its layers. The rules are in attractmath.py and the facts in attract.py; this file only draws and listens.

Any key, click or pad button leaves; Enter opens the shown game's page and P plays it (`finished` says which, and for what)."""
from __future__ import annotations

from dataclasses import replace

import logging
import math
import os
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QDate, QEvent, QPointF, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QColor, QCursor, QFont, QFontMetricsF, QGuiApplication, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient)
from PySide6.QtWidgets import QWidget

from .. import attract as at
from .. import attractmath as am
from .. import winpower
from . import perfprobe, wavybar
from .postermath import style_for
from .theme import T

WASH_HZ = 24  # the wash is redrawn this many times a second at most (it moves a few pixels a second)
WASH_SCALE = 6  # the wash is soft, so it is painted this many times smaller and stretched (a fraction of the work at 4K)
VIDEO_SMOOTH_MAX_PX = 2_600_000  # a trailer is smoothed when scaled to a screen up to about 1440p; bigger than that it is drawn plain (4K smoothing costs a frame)
HINT_S = 8.0  # "Press any key" is shown for this long
TEXT_DELAY_S = 0.6  # a new scene's words begin after the old ones have mostly gone


@dataclass(slots=True)
class AttractOptions:
    reduce_motion: bool = False
    show_clock: bool = True
    clock24: bool = False
    video: bool = True
    video_sound: bool = False
    keep_awake: bool = False
    mouse_exits: bool = True  # off: a screensaver that moving the mouse (or using another screen) does not end


# ---- pictures: loaded off the main thread, scaled once to the size they are shown at -------------------------------------
def _read(path: Path | None) -> QImage | None:
    if path is None:
        return None
    img = QImage(str(path))
    return None if img.isNull() else img


def _cover_fill(path: Path | None, w: int, h: int, *, native: bool = False) -> QImage | None:
    img = _read(path)
    if img is None:
        return None
    if native and (img.width() < w or img.height() < h):
        # Quick already samples this texture smoothly at the display size. Avoid
        # a second, upscaled 4K buffer per retained scene. Keep the centre crop.
        crop = AttractWindow._crop_for(img.width(), img.height(), w, h).toRect()
        if not crop.isEmpty():
            return img if crop == img.rect() else img.copy(crop)
    img = img.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
    return img.copy((img.width() - w) // 2, (img.height() - h) // 2, w, h)


def _fit_inside(path: Path | None, w: int, h: int) -> QImage | None:
    img = _read(path)
    return None if img is None else img.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)


def _load_images(job: dict) -> dict:
    sw, sh = job["screen"]
    out = {"back": _cover_fill(job["back"], sw, sh, native=job.get("native_back", False)) if job["back"] else None, "cover": None, "shots": []}
    if job["cover"] and job["cover_box"]:
        out["cover"] = _fit_inside(job["cover"], *job["cover_box"])
    out["shots"] = [im for p, box in zip(job["shots"], job["shot_boxes"]) if (im := _cover_fill(p, *box)) is not None]
    return out


# ---- the wash ---------------------------------------------------------------------------------------------------------------
class Wash:
    """The colour wash for one title: a gradient and three drifting soft lights, from postermath.style_for."""

    def __init__(self, title: str):
        self.style = style_for(title)
        self._img: QImage | None = None
        self._key: tuple | None = None

    def image(self, size: QSize, t: float, reduce: bool) -> QImage:
        """The wash at time `t`. It drifts very slowly, so it is redrawn WASH_HZ times a second (not on every frame of a 144 Hz screen) into one
        buffer that is kept; the frames between share it."""
        key = (size.width(), size.height(), int(t * WASH_HZ), reduce)
        if self._img is not None and key == self._key:
            return self._img
        w, h = size.width(), size.height()
        img = self._img if self._img is not None and self._img.size() == size else QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
        self._img, self._key = img, key
        p = QPainter(img)
        shift = am.hue_shift(t, reduce)
        stops = self.style.stops
        a = math.radians(self.style.angle)
        dx, dy = math.cos(a), math.sin(a)
        half = (abs(dx) * w + abs(dy) * h) / 2
        g = QLinearGradient(w / 2 - dx * half, h / 2 - dy * half, w / 2 + dx * half, h / 2 + dy * half)
        for (pos, *_), col in zip(stops, am.wash_colours(stops, shift)):
            g.setColorAt(pos, QColor(*col))
        p.fillRect(img.rect(), g)
        for i, col in enumerate(am.blob_colours(stops, shift)):
            x, y, k = am.blob_state(t, i, reduce)
            rg = QRadialGradient(x * w, y * h, 0.5 * max(w, h) * k)
            rg.setColorAt(0.0, QColor(*col, 200))
            rg.setColorAt(1.0, QColor(*col, 0))
            p.fillRect(img.rect(), rg)
        p.end()
        return img

    def poster_colours(self) -> list[tuple[float, QColor]]:
        """The same gradient at full strength, for a cover tile when a game has no picture."""
        return [(pos, QColor(*am.hsv_rgb(h, s, v))) for pos, h, s, v in self.style.stops]


# ---- one scene ----------------------------------------------------------------------------------------------------------------
class SceneView:
    def __init__(self, scene: am.Scene, facts: at.Facts | None, plat: dict | None, size: QSize, dpr: float, pool: ThreadPoolExecutor, shots_wanted: int = 3, *, native_back=False):
        self.scene, self.facts, self.plat = scene, facts, plat
        self.kind = "platform" if scene.kind == "platform" else "game"
        title = plat["system"] if self.kind == "platform" else (facts.title if facts else "")
        self.title = title
        self.wash = Wash(title)
        self.started = 0.0
        self.text_delay = 0.0  # a scene that follows another waits for the old words to go before its own come in
        self.seconds = am.SCENE_S
        self.images: dict | None = None
        self.images_at = 0.0
        self.logo = None
        self.baked: dict = {}  # the cover and screenshots with their shadow, rounded corners and edge drawn once (see AttractWindow._baked)
        self.fit: dict = {}  # the title's fitted font and elided text, per text and width
        self.pending: tuple | None = None
        self.body = self.body_full = self.body_view = None
        self.size = size
        self.dpr = dpr
        self.native_back = native_back
        self._load(pool, shots_wanted)

    def _load(self, pool, shots_wanted=3):
        facts, scene, dpr = self.facts, self.scene, self.dpr
        w, h = self.size.width(), self.size.height()
        has_cover = bool(facts and facts.cover) and self.kind == "game"
        n_shots = min(len(facts.shots), shots_wanted) if facts and self.kind == "game" else 0
        self.lay = am.layout(w, h, self.kind, has_cover, n_shots)
        panel = self.lay["panel"]
        hardware = None
        if self.kind == "platform":
            from .. import games as gm, lbdump
            lb_name = gm.LB_PLATFORM_NAMES.get(scene.system, "")
            hardware = at.hardware_image(lb_name, scene.system)
            info = lbdump.platform_notes(lb_name or scene.system)
            self.plat = {**(self.plat or {}), "overview": info.get("notes", ""), "released": info.get("released", "")}
        job = {"screen": (int(panel[2] * dpr), int(panel[3] * dpr)) if panel else (int(w * dpr), int(h * dpr)), "native_back": False,
               "back": (facts.backdrop or next(iter(facts.shots), None)) if facts and self.kind == "game" else None,
               "cover": facts.cover if has_cover else hardware,
               "cover_box": (int(self.lay["cover"][2] * dpr), int(self.lay["cover"][3] * dpr)) if has_cover or hardware else None,
               "shots": facts.shots[:n_shots] if facts and n_shots else [],
               "shot_boxes": [(int(r[2] * dpr), int(r[3] * dpr)) for r in self.lay["shots"]]}
        self._future: Future = pool.submit(_load_images, job)
        if self.kind in ("platform", "game"):
            try:
                from .games_widgets import platform_logo
                box = QSize(int(self.lay["logo"][2]), int(self.lay["logo"][3]))
                self.logo = platform_logo(scene.system, True, dpr, box)
            except Exception:  # no logo: the name stands in
                self.logo = None

    def accept_files(self, pool) -> bool:
        if self.pending is None or not self.pending[1].done():
            return False
        self.facts, _ = self.pending
        self.pending = None
        self._future.cancel()
        self.images = None
        self.baked.clear()
        self.body = self.body_full = self.body_view = None
        self._load(pool)
        return True

    def poll(self, now: float) -> None:
        if self.images is None and self._future.done():
            try:
                self.images = self._future.result()
            except Exception:  # a picture that will not load is just not shown
                self.images = {"back": None, "cover": None, "shots": []}
            self.images_at = now

    def drop(self) -> None:
        if self.pending is not None:
            self.pending[1].cancel()
            self.pending = None
        self._future.cancel()
        self.images = None
        self.baked.clear()


# ---- the window ---------------------------------------------------------------------------------------------------------------
class _Dark(QWidget):
    """A black cover for each other monitor."""

    def __init__(self, screen):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setScreen(screen)
        self.setGeometry(screen.geometry())
        self.setStyleSheet("background: black;")
        self.setCursor(Qt.CursorShape.BlankCursor)


class AttractWindow(QWidget):
    sound_changed = Signal(bool)
    finished = Signal(str, str, str)  # what to do ('exit' | 'open' | 'play'), the game's id, the platform

    def __init__(self, provider, options: AttractOptions | None = None, screen=None, power=winpower.on_battery, pad=winpower.pad_state, clock=time.monotonic):
        super().__init__(None, Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setObjectName("attractWindow")
        self.provider, self.opt, self._power, self._pad, self._clock = provider, options or AttractOptions(), power, pad, clock
        self._screen = screen
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setCursor(Qt.CursorShape.BlankCursor)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="attract-art")
        self._show = am.Show()
        self._views: dict[int, SceneView] = {}
        self._cur: SceneView | None = None
        self._prev: SceneView | None = None
        self._switched = 0.0
        self._t0 = 0.0
        self._anchor = (0.0, 0.0)
        self._battery = False
        self._battery_at = 0.0
        self._pad_prev = (0, 0)
        self._done = False
        self._last_system = ""
        self._dark: list[_Dark] = []
        self._watching_screens = False
        self._wash_cache: dict[int, QImage] = {}
        # Frames are paced to the display: a single-shot precise timer re-aimed at an absolute time after every frame (am.FramePacer), so the
        # long-run rate is exactly the refresh rate whatever a timer's millisecond rounding does. A fixed 16 ms interval is 62.5 fps and beat
        # against a 60 Hz screen (a frame dropped now and then), and 60 fps on a 144 Hz screen is not its pace at all.
        self._pacer = am.FramePacer(1.0 / am.FPS_PLUGGED)
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timer)
        self._text_cache: dict[tuple, QImage] = {}
        self._pad_timer = QTimer(self)
        self._pad_timer.setInterval(100)
        self._pad_timer.timeout.connect(self._poll_pad)
        self._quick = None
        self._video_ready = False
        self._video = None
        self._frame: QImage | None = None  # the latest video picture, converted (only when a frame is about to be painted)
        self._vframe = None  # the latest QVideoFrame as it arrived: converted lazily, so frames that are never painted cost nothing
        self._video_ms = 0
        self._prep: dict[int, tuple | None] = {}  # scene index -> (facts so far, the future finishing their file lookups)
        self._overlay: tuple | None = None  # (key, image): the two fixed shade gradients, painted once

    # -- start and stop
    def begin(self) -> bool:
        """Build the first round and go full screen. False when there is nothing to show."""
        scenes = self.provider.build_loop(self._last_system)
        if not scenes:
            return False
        scr = self._screen or self.screen()
        self.setScreen(scr)
        self.setGeometry(scr.geometry())
        self._show = am.Show(scenes)
        self._t0 = self._now()
        self._anchor = (float(QCursor.pos().x()), float(QCursor.pos().y()))
        self._battery = self._power()
        self._battery_at = self._t0
        self._screen = scr
        self._watching_screens = True
        QGuiApplication.instance().screenRemoved.connect(self._screen_removed)
        QGuiApplication.instance().screenAdded.connect(self._screen_added)
        for other in scr.virtualSiblings():
            if other is not scr:
                self._screen_added(other)
        if self.opt.keep_awake:
            winpower.keep_awake(True)
        if os.environ.get("DISTILL_RENDERER", "").lower() == "quick":
            try:
                from .attract_quick import QuickShow
                self._quick = QuickShow(self, scr)
            except Exception as exc:
                logging.warning("Attract using Widgets: %s", exc)
        self._enter(0, first=True)
        if self._done:
            return True
        self._refresh_period()
        self._pacer.reset()
        self._pad_timer.start()
        self._pad_prev = self._pad()  # (a button already held when the show starts is not a press)
        if self._quick is not None:
            try:
                self._quick.start()
            except Exception as exc:
                self._fallback(str(exc))
        else:
            self._show_widget()
        return True

    def _screen_added(self, other):
        if not self._done and other != self._screen and other in self._screen.virtualSiblings():
            dark = _Dark(other)
            dark.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            dark.show()
            self._dark.append(dark)

    def _screen_removed(self, screen):
        # Window managers can relocate a black cover onto the main monitor.
        # End the show before any such window can obscure the library.
        self.finish()

    def _sync_screen(self):
        geometry = self._screen.geometry()
        dpr = self._screen.devicePixelRatio()
        if self.size() == geometry.size() and (not self._cur or self._cur.dpr == dpr):
            return
        self.setGeometry(geometry)
        self._text_cache.clear()
        for scene in self._views.values():
            scene._future.cancel()
            scene.size, scene.dpr = geometry.size(), dpr
            scene.images = None
            scene.baked.clear()
            scene.fit.clear()
            scene._load(self._pool)
        if self._quick:
            self._quick.reset_layers()
        self._refresh_period()

    def _show_widget(self):
        self._arm()
        self.show()
        self.showFullScreen()
        self.activateWindow()
        self.setFocus()

    def _fallback(self, reason):
        if self._quick is None or self._done:
            return
        logging.warning("Attract switching to Widgets: %s", reason)
        view, self._quick = self._quick, None
        if self._video and self._video[2] is view.video_sink:
            from PySide6.QtMultimedia import QVideoSink
            player, audio, old = self._video
            old.videoFrameChanged.disconnect(self._on_frame)
            sink = QVideoSink(self)
            sink.videoFrameChanged.connect(self._on_frame)
            player.setVideoSink(sink)
            self._video = (player, audio, sink)
            self._video_ready = False
        # Detach input before activating the replacement. The old window's
        # WindowDeactivate would otherwise end a running show as an exit.
        view.dispose()
        self._show_widget()

    def _now(self) -> float:
        return self._clock()

    def closeEvent(self, event) -> None:
        self.finish()
        event.accept()

    def finish(self, action: str = "exit") -> None:
        if self._done:
            return
        self._done = True
        # Preserve the renderer actually in use for completion observers.
        # The Quick window will have been released by the time finished fires.
        self.final_backend = self._quick.backend if self._quick else "Widgets"
        if self._watching_screens:
            QGuiApplication.instance().screenRemoved.disconnect(self._screen_removed)
            QGuiApplication.instance().screenAdded.disconnect(self._screen_added)
            self._watching_screens = False
        self._timer.stop()
        self._text_cache.clear()
        self._clear_prep()
        self._overlay = None
        self._pad_timer.stop()
        self._stop_video()
        if self.opt.keep_awake:
            winpower.keep_awake(False)
        for v in self._views.values():
            v.drop()
        self._views.clear()
        self._prev = self._cur = None
        self._pool.shutdown(wait=False, cancel_futures=True)
        if self._quick is not None:
            view, self._quick = self._quick, None
            view.dispose()
        for d in self._dark:
            d.close()
        scene = self._show.current()
        gid = scene.game_id if scene else ""
        system = scene.system if scene else ""
        self._dark.clear()
        self.close()
        self.finished.emit(action, gid, system)

    # -- scenes
    def _view(self, i: int) -> SceneView | None:
        n = len(self._show.scenes)
        if not n:
            return None
        i %= n
        if i not in self._views:
            sc = self._show.scenes[i]
            facts = pending = None
            if sc.kind != "platform":
                self._prepare(i)
                prep = self._prep.pop(i, False)
                if prep is False:
                    facts = self.provider.facts(sc.game_id)
                elif prep is not None:
                    facts, future = prep
                    if not future.done():
                        # The loader fills only the file fields. Keep the words independent
                        # until it finishes, even on a skip straight into an unprepared scene.
                        pending = prep
                        facts = replace(facts, cover=None, backdrop=None, shots=[], video=None)
            if sc.kind != "platform" and facts is None:
                return None
            plat = self.provider.platform(sc.system) if sc.kind == "platform" else None
            self._views[i] = SceneView(sc, facts, plat, self.size(), self.devicePixelRatioF(), self._pool,
                                       native_back=self._quick is not None)
            self._views[i].pending = pending
        return self._views[i]

    def _clear_prep(self, keep=()):
        for i in list(self._prep):
            if i not in keep:
                job = self._prep.pop(i)
                if job:
                    job[1].cancel()

    def _prepare(self, i: int) -> None:
        """Start scene `i`'s lookup ahead of time: the words (one database read) here, the file lookups (folder scans and globs) on a worker, so
        neither is waited for when the scene comes up. A provider without the split (a test's stand-in) is simply asked when it is needed."""
        n = len(self._show.scenes)
        if not n or self._done:
            return
        i %= n
        sc = self._show.scenes[i]
        split = getattr(self.provider, "facts_split", None)
        if i in self._views or i in self._prep or sc.kind == "platform" or split is None:
            return
        got = split(sc.game_id)
        self._prep[i] = None if got is None else (got[0], self._pool.submit(got[1]))

    def _enter(self, index: int, first: bool = False) -> None:
        with perfprobe.timed("attract scene switch"):
            self._enter_scene(index, first)

    def _enter_scene(self, index: int, first: bool = False) -> None:
        """Make scene `index` the current one (skipping any whose game has gone), and start loading the next."""
        n = len(self._show.scenes)
        for _ in range(n):
            self._show.index = index % n
            v = self._view(index)
            if v is not None:
                break
            index += 1
        else:
            self.finish("exit")
            return
        now = self._now()
        if self._prev is not None and self._prev not in self._views.values():
            self._prev.drop()
        self._prev = None if first or self._cur is v else self._cur
        self._cur = v
        v.started = now
        v.text_delay = 0.0 if first else TEXT_DELAY_S
        self._switched = now
        v.seconds = am.SCENE_S
        if v.scene.game_id:
            self.provider.shown(v.scene.game_id)
            self._last_system = v.scene.system
        self._start_video(v)
        keep = am.keep_indices(self._show.index, n)
        if self._prev is not None and self._prev not in self._views.values():
            keep = {self._show.index, (self._show.index + 1) % n}
        for i in [k for k in self._views if k not in keep]:
            retired = self._views.pop(i)
            if retired is not self._prev:
                retired.drop()
        self._clear_prep(keep)
        self._prepare(self._show.index + 1)
        # the next scene is built a moment after this one starts, not in the same turn as the switch (which is the busiest of the show)
        QTimer.singleShot(0 if first else 250, self._build_next)

    def _build_next(self) -> None:
        if not self._done and self._cur is not None:
            self._view(self._show.index + 1)  # the next scene's pictures load while this one plays

    def _advance(self, by: int = 1) -> None:
        n = len(self._show.scenes)
        nxt = self._show.index + by
        if nxt >= n:  # the round is over: a new one
            scenes = self.provider.build_loop(self._last_system)
            if not scenes:
                self.finish("exit")
                return
            for v in self._views.values():
                if v is not self._cur:
                    v.drop()
            self._views.clear()
            self._clear_prep()
            self._show = am.Show(scenes)
            nxt = 0
        elif nxt < 0:
            nxt = n - 1
        self._enter(nxt)

    # -- video
    def _video_wanted(self) -> bool:
        return am.video_allowed(self.opt.video, self._battery)

    def _start_video(self, v: SceneView) -> None:
        retiring = self._quick is not None and self._video is not None and self._video[2] is self._quick.video_sink
        self._stop_video()
        if not (self._video_wanted() and v.facts and v.facts.video):
            return
        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
        except ImportError:
            return
        player, audio = QMediaPlayer(self), QAudioOutput(self)
        sink = self._quick.load_video() if self._quick else None
        if sink is None:
            sink = QVideoSink(self)
        audio.setMuted(not self.opt.video_sound)
        player.setAudioOutput(audio)
        player.setVideoSink(sink)
        player.setLoops(QMediaPlayer.Loops.Infinite)
        sink.videoFrameChanged.connect(self._on_frame)
        self._video_ms = 0
        player.durationChanged.connect(self._on_duration)
        self._video = (player, audio, sink)
        player.errorOccurred.connect(self._video_error, Qt.ConnectionType.QueuedConnection)
        source = QUrl.fromLocalFile(str(v.facts.video))

        def play():
            if self._video and self._video[0] is player:
                player.setSource(source)
                player.play()

        if retiring and os.name == "nt":
            # Let Quick release the previous video texture during the fade.
            # Otherwise that render sync and D3D11VA startup block the same tick.
            # The player context cancels pending starts on skip, exit or battery.
            QTimer.singleShot(80, player, play)
        else:
            play()

    def _video_error(self, *_):
        if self._video and self.sender() is self._video[0]:
            self._stop_video()

    def _stop_video(self) -> None:
        if self._video is not None:
            player, audio, sink = self._video
            try:
                sink.videoFrameChanged.disconnect(self._on_frame)
            except (RuntimeError, TypeError):
                pass
            try:
                player.durationChanged.disconnect(self._on_duration)
            except (RuntimeError, TypeError):
                pass
            player.stop()
            player.setVideoSink(None)
            if self._quick and sink is self._quick.video_sink:
                from PySide6.QtMultimedia import QVideoFrame
                sink.setVideoFrame(QVideoFrame())
            else:
                sink.deleteLater()
            player.deleteLater()
            audio.deleteLater()
            self._video = None
        self._video_ready = False
        self._frame = None
        self._vframe = None
        self._video_ms = 0

    def _on_duration(self, ms: int) -> None:
        if self.sender() is None or (self._video and self.sender() is self._video[0]):
            self._video_ms = int(ms)

    def _on_frame(self, frame) -> None:
        """A picture from the trailer. It is only kept: turning it into a QImage (a colour conversion and a copy of up to 33 MB at 4K) is done
        once, for the frame that is about to be painted, so pictures that arrive faster than the show draws (or between two frames) cost nothing."""
        if self.sender() is not None and (not self._video or self.sender() is not self._video[2]):
            return
        if self._quick and self._video and self._video[2] is self._quick.video_sink:
            self._video_ready = frame.isValid()
        elif frame.isValid():
            self._vframe = frame

    def _take_frame(self) -> None:
        frame, self._vframe = self._vframe, None
        if frame is not None:
            img = frame.toImage()
            if not img.isNull():
                self._frame = img

    # -- time
    def _display_hz(self) -> float:
        scr = self.screen()
        return scr.refreshRate() if scr is not None else 0.0

    def _refresh_period(self) -> None:
        """Seconds per frame: the display's own refresh rate (held to 30 a second on battery)."""
        self._pacer.period = am.frame_period(self._display_hz(), self._battery)

    def _arm(self) -> None:
        self._timer.start(self._pacer.delay_ms(time.monotonic()))

    def _on_timer(self) -> None:
        if self._done:
            return
        self._arm()  # aim first so drawing time is not added to the delay
        if self._quick is not None:
            self._quick.next_frame()
        else:
            self._tick()

    def _tick(self) -> None:
        if self._done:
            return
        if self._watching_screens:
            self._sync_screen()
        now = self._now()
        if now - self._battery_at >= 5.0:  # unplugging (or plugging in) mid-show changes the frame rate and drops (or brings back) the video
            self._battery_at = now
            on = self._power()
            self._refresh_period()  # (the window may have been moved to a screen with another refresh rate)
            if on != self._battery:
                self._battery = on
                self._refresh_period()
                if on:
                    self._stop_video()
                elif self._cur is not None:
                    self._start_video(self._cur)
        cur = self._cur
        if cur is None:
            return
        for v in (cur, self._views.get((self._show.index + 1) % len(self._show.scenes))):
            if v is not None:
                if v.accept_files(self._pool) and v is cur:
                    self._start_video(v)
                v.poll(now)
        if self._video is not None and self._video_ms > 0:
            cur.seconds = am.scene_seconds(cur.scene, True, True, self._video_ms / 1000.0)
        if now - cur.started >= cur.seconds:
            self._advance(1)
            now = self._now()
        if self._prev is not None and now - self._switched > am.SCENE_FADE_S:
            if self._prev not in self._views.values():
                self._prev.drop()
            self._prev = None
        if self._quick:
            with perfprobe.timed("attract quick update"):
                self._quick.present(now)
        elif not self._done:
            self.update()

    def _poll_pad(self) -> None:
        buttons, lx = self._pad()
        for action in am.pad_actions(self._pad_prev[0], buttons, self._pad_prev[1], lx):
            self._act(action)
        self._pad_prev = (buttons, lx)

    # -- input
    def _act(self, action: str) -> None:
        sc = self._show.current()
        if action == am.MUTE:
            self.opt = replace(self.opt, video_sound=not self.opt.video_sound)
            if self._video:
                self._video[1].setMuted(not self.opt.video_sound)
            self.sound_changed.emit(self.opt.video_sound)
        elif action == am.NEXT:
            self._advance(1)
        elif action == am.PREV:
            self._advance(-1)
        elif action == am.PLAY and sc is not None and sc.kind == "platform":
            return  # nothing to play on a platform's own scene
        else:
            self.finish(action)

    def keyPressEvent(self, e) -> None:
        if e.isAutoRepeat() or e.key() in (Qt.Key.Key_VolumeUp, Qt.Key.Key_VolumeDown, Qt.Key.Key_VolumeMute, Qt.Key.Key_Print, Qt.Key.Key_Meta, Qt.Key.Key_Shift, Qt.Key.Key_Control, Qt.Key.Key_Alt):
            return  # (volume controls, and the keys of a screenshot shortcut)
        name = "return" if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) else (e.text() or "esc")
        self._act(am.action_for_key(name))

    def mousePressEvent(self, e) -> None:
        self.finish("exit")

    def wheelEvent(self, e) -> None:
        self.finish("exit")

    def mouseMoveEvent(self, e) -> None:
        if not self.opt.mouse_exits:
            return
        p = e.globalPosition()
        if am.moved_past_jitter(self._anchor, (p.x(), p.y()), self._now() - self._t0):
            self.finish("exit")

    def event(self, e) -> bool:
        if e.type() == QEvent.Type.WindowDeactivate and self.opt.mouse_exits and not self._done and self._now() - self._t0 > 1.5:
            QTimer.singleShot(0, self.finish)  # the player moved to another window: the show must not hold the screen
        return super().event(e)

    # -- painting
    def paintEvent(self, _e) -> None:
        with perfprobe.timed("attract paint"):
            self._paint_all()

    def _paint_all(self) -> None:
        self._take_frame()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.fillRect(self.rect(), QColor(12, 13, 18))
        if self._cur is None:
            return
        now = self._now()
        fade = min(1.0, (now - self._switched) / am.SCENE_FADE_S) if self._prev is not None else 1.0
        if self._prev is not None:  # the old scene stays under the new one while its words fade away
            self._paint_scene(p, self._prev, now, 1.0, max(0.0, 1.0 - (now - self._switched) / am.MIN_FADE_S))
        self._paint_scene(p, self._cur, now, fade, 1.0)
        self._paint_hud(p, now)
        p.end()

    def _paint_scene(self, p: QPainter, v: SceneView, now: float, bg_alpha: float, text_alpha: float) -> None:
        w, h = self.width(), self.height()
        t = now - v.started
        reduce = self.opt.reduce_motion
        full = QRectF(0, 0, w, h)
        img = v.images["back"] if v.images else None
        shown_back = self._frame if (self._cur is v and self._frame is not None and v.lay["panel"]) else img  # platform pages have no video panel
        target = QRectF(*v.lay["panel"]) if v.lay["panel"] else full
        media = (shown_back, target, self._crop_for(shown_back.width(), shown_back.height(), target.width(), target.height())) if shown_back is not None else None
        wash_t = now - self._t0
        small = QSize(max(160, w // WASH_SCALE), max(90, h // WASH_SCALE))
        p.setOpacity(bg_alpha)
        p.drawImage(full, v.wash.image(small, wash_t, reduce))
        p.setOpacity(bg_alpha)
        p.drawImage(full, self._shade_image(w, h))  # the two fixed shades
        if media:  # over the wash, so the panel stays crisp
            p.drawImage(media[1], media[0], media[2])
            for point, patch in self._corners(v, v.wash.image(small, wash_t, reduce)):
                p.drawImage(point, patch)
        if text_alpha > 0.0:
            self._paint_content(p, v, max(0.0, t - v.text_delay), text_alpha, now)
            body = self._body(v, t - v.text_delay)
            if body:
                p.setOpacity(text_alpha * am.reveal(max(0.0, t - v.text_delay), body[2], self.opt.reduce_motion))
                p.drawImage(body[0], body[1])
        p.setOpacity(1.0)

    @staticmethod
    def _crop_for(iw: int, ih: int, w: float, h: float) -> QRectF:
        """The part of an iw x ih picture that fills a w x h box when scaled to cover it (the picture's own proportions kept)."""
        if iw <= 0 or ih <= 0 or w <= 0 or h <= 0:
            return QRectF(0, 0, max(iw, 1), max(ih, 1))
        want = w / h
        if iw / ih > want:
            cw = ih * want
            return QRectF((iw - cw) / 2.0, 0.0, cw, float(ih))
        ch = iw / want
        return QRectF(0.0, (ih - ch) / 2.0, float(iw), ch)

    def _shade_image(self, w: int, h: int) -> QImage:
        """The darkening at the left edge and along the bottom that keeps the words readable. Both are smooth gradients, so they are painted
        once into an image a quarter the size (and stretched), instead of two full-screen gradient fills on every frame."""
        key = (w, h)
        if self._overlay is not None and self._overlay[0] == key:
            return self._overlay[1]
        sw, sh = max(8, w // 4), max(8, h // 4)
        img = QImage(sw, sh, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        q = QPainter(img)
        shade = QLinearGradient(0, 0, sw, 0)
        shade.setColorAt(0.0, QColor(12, 13, 18, 140))
        shade.setColorAt(0.7, QColor(12, 13, 18, 26))
        q.fillRect(img.rect(), shade)
        low = QLinearGradient(0, sh, 0, sh * 0.6)
        low.setColorAt(0.0, QColor(12, 13, 18, 150))
        low.setColorAt(1.0, QColor(12, 13, 18, 0))
        q.fillRect(img.rect(), low)
        q.end()
        self._overlay = (key, img)
        return img

    def _body(self, v: SceneView, t: float):
        """(point, picture, reveal index) of the description's visible part. One too long for its box drifts up after a pause."""
        if v.body is None:
            return None
        (x, y, w, h), index, words, font, colour = v.body
        dpr = self.devicePixelRatioF()
        flags = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap)
        def blank(height):
            im = QImage(round(w * dpr), max(1, round(height * dpr)), QImage.Format.Format_ARGB32_Premultiplied)
            im.setDevicePixelRatio(dpr)
            im.fill(Qt.GlobalColor.transparent)
            return im
        if v.body_full is None:
            tall = QFontMetricsF(font).boundingRect(QRectF(0, 0, w, 100000), flags, words).height() + 4
            v.body_full = blank(tall)
            q = QPainter(v.body_full)
            q.setFont(font)
            q.setPen(colour)
            q.drawText(QRectF(0, 0, w, tall), flags, words)
            q.end()
            v.body_over = max(0.0, tall - h)
            v.body_speed = self.height() * 0.014  # about 20 px a second at 1440p
            if v.body_over:
                v.seconds = max(v.seconds, min(60.0, 8.0 + v.body_over / v.body_speed))
        over = v.body_over
        off = 0.0 if self.opt.reduce_motion else min(over, max(0.0, t - 5.0) * v.body_speed)
        key = round(off * dpr)
        if v.body_view is None or v.body_view[0] != key:
            im = blank(h)
            q = QPainter(im)
            q.drawImage(QPointF(0, -key / dpr), v.body_full)
            if over:  # soft edges where there is more to read
                q.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
                g = QLinearGradient(0, 0, 0, h)
                g.setColorAt(0.0, QColor(0, 0, 0, 0 if off > 0 else 255))
                g.setColorAt(0.12, QColor(0, 0, 0, 255))
                g.setColorAt(0.84, QColor(0, 0, 0, 255))
                g.setColorAt(1.0, QColor(0, 0, 0, 0 if off < over else 255))
                q.fillRect(QRectF(0, 0, w, h), g)
            q.end()
            v.body_view = (key, im)
        return QPointF(x, y), v.body_view[1], index

    def _corners(self, v: SceneView, wash: QImage) -> list:
        x, y, pw, ph = v.lay["panel"]
        dpr, r = self.devicePixelRatioF(), round(self.height() * .022)
        x1, y0, y1 = math.ceil(x + pw), math.floor(y), math.ceil(y + ph)
        out = []
        x0 = math.floor(x)
        for cx, cy, ox, oy in [(a, b, c, d) for a, c in ((x0, x0), (x1 - r, x1 - 2 * r)) for b, d in ((y0, y0), (y1 - r, y1 - 2 * r))]:
            im = QImage(round(r * dpr), round(r * dpr), QImage.Format.Format_ARGB32_Premultiplied)
            im.setDevicePixelRatio(dpr)
            im.fill(QColor(12, 13, 18))
            q = QPainter(im)
            q.setRenderHint(QPainter.RenderHint.Antialiasing)
            q.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            full = QRectF(-cx, -cy, self.width(), self.height())
            q.drawImage(full, wash)
            q.drawImage(full, self._shade_image(self.width(), self.height()))
            q.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
            q.setPen(Qt.PenStyle.NoPen)
            q.setBrush(Qt.GlobalColor.black)
            q.drawEllipse(QRectF(ox - cx, oy - cy, 2 * r, 2 * r))
            q.end()
            out.append((QPointF(cx, cy), im))
        return out

    def _baked(self, v: SceneView, key, image: QImage, box: QRectF, radius: float, shadow_px, edge_alpha: int):
        """A picture with rounded corners, an edge line and (for the cover) a soft shadow, drawn once into a pixmap. Returns (pixmap, where its
        top-left goes). Clipping to a rounded path and the stacked translucent shadow rectangles were redone on every frame before."""
        hit = v.baked.get(key)
        if hit is not None:
            return hit
        dpr = self.devicePixelRatioF()
        area = box.adjusted(-shadow_px(15), -shadow_px(5), shadow_px(15), shadow_px(35)) if shadow_px else box.adjusted(-2, -2, 2, 2)
        pm = QPixmap(max(1, math.ceil(area.width() * dpr)), max(1, math.ceil(area.height() * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        q = QPainter(pm)
        q.setRenderHint(QPainter.RenderHint.Antialiasing)
        q.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        q.translate(-area.topLeft())
        if shadow_px:
            for k in range(6):  # a soft shadow: a few dark rounded rects, each a little larger
                q.setBrush(QColor(0, 0, 0, 20))
                q.setPen(Qt.PenStyle.NoPen)
                q.drawRoundedRect(box.adjusted(-k * shadow_px(3), -k * shadow_px(1), k * shadow_px(3), k * shadow_px(7)), shadow_px(12), shadow_px(12))
        path = QPainterPath()
        path.addRoundedRect(box, radius, radius)
        q.save()
        q.setClipPath(path)
        q.drawImage(box, image)
        q.restore()
        q.setPen(QPen(QColor(255, 255, 255, edge_alpha), 1))
        q.setBrush(Qt.BrushStyle.NoBrush)
        q.drawRoundedRect(box, radius, radius)
        q.end()
        v.baked[key] = (pm, area.topLeft())
        return v.baked[key]

    def _fit_title(self, v: SceneView, title: str, width: float, title_px: float, font):
        """The title's font shrunk (never below 60 %) until it fits, and the text cut with an ellipsis if it still does not: worked out once."""
        key = (title, round(width), round(title_px), T.display_font)
        hit = v.fit.get(key)
        if hit is None:
            size, fm = title_px, None
            for _ in range(8):
                tf = font(T.display_font, size, True)
                fm = QFontMetricsF(tf)
                if fm.horizontalAdvance(title) <= width or size <= title_px * 0.6:
                    break
                size *= 0.92
            hit = v.fit[key] = (tf, fm.elidedText(title, Qt.TextElideMode.ElideRight, width))
        return hit

    def _paint_content(self, p: QPainter, v: SceneView, t: float, alpha: float, now: float, layers=None) -> None:
        reduce, lay = self.opt.reduce_motion, v.lay
        px = lambda k: self.height() / 1080.0 * k  # noqa: E731 (a length that scales with the screen)

        def at_index(i: int, bounds):
            if layers is not None:
                if p.isActive():
                    p.end()
                layers.begin(p, i, bounds)
                return 0.0
            r = am.reveal(t, i, reduce)
            p.setOpacity(alpha * r)
            return (1.0 - r) * px(12)

        def text(rect, i, s, font, colour, flags=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter):
            dy = at_index(i, rect)
            p.setFont(font)
            p.setPen(colour)
            p.drawText(QRectF(rect[0], rect[1] + dy, rect[2], rect[3]), int(flags), s)

        def font(family, size, bold=False, spacing=0.0):
            f = QFont(family)
            f.setPixelSize(max(1, round(size)))
            f.setBold(bold)
            if spacing:
                f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
            return f

        white, soft = QColor(255, 255, 255), QColor(223, 228, 236, 214)
        eyebrow_font = font(T.text_font, lay["eyebrow_px"], True, lay["eyebrow_px"] * 0.22)
        if v.kind == "platform":
            self._paint_platform(p, v, t, alpha, text, at_index, font, white, soft, eyebrow_font, px)
            return
        f = v.facts
        # the cover
        if lay["cover"] is not None:
            _, _, cw, ch = lay["cover"]
            cimg = v.images["cover"] if v.images else None
            if cimg is not None:
                iw, ih = cimg.width() / self.devicePixelRatioF(), cimg.height() / self.devicePixelRatioF()
                box = QRectF(lay["cover"][0] + (cw - iw) / 2, lay["cover"][1] + (ch - ih) / 2, iw, ih)  # (where it rests; `dy` is only the way in)
                pm, at_xy = self._baked(v, "cover", cimg, box, px(10), px, 36)
                if layers is None:
                    p.drawPixmap(QPointF(at_xy.x(), at_xy.y() + at_index(0, None)), pm)
                else:
                    layers.append((0, at_xy, pm.toImage()))
        self._paint_logo(p, v, text, at_index, font, white)
        if v.scene.note:  # "On this day" and the like still say why this game is here
            text(lay["eyebrow"], 1, v.scene.note.upper(), eyebrow_font, QColor(T.accent_text), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        title_font = font(T.display_font, lay["title_px"], True)
        wrap = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap
        text(lay["title"], 2, f.title, title_font, white, wrap)
        # the info panel: the same rounded, edged surface as Distill's chips
        cx, cy, cw, ch = lay["card"]
        dy = at_index(3, lay["card"])
        p.setBrush(QColor(23, 35, 41, 190))
        p.setPen(QPen(QColor(T.chip_edge), 1))
        p.drawRoundedRect(QRectF(cx, cy + dy, cw, ch), px(16), px(16))
        p.setPen(QPen(QColor(255, 255, 255, 28), 1))
        p.drawLine(QPointF(cx + px(20), cy + dy + ch / 2), QPointF(cx + cw - px(20), cy + dy + ch / 2))
        p.drawLine(QPointF(cx + cw / 2, cy + dy + px(16)), QPointF(cx + cw / 2, cy + dy + ch - px(16)))
        if f.rating:
            stars = ("★" * f.rating, "Your rating")
        else:
            stars = (f"★ {f.public_rating:.1f}" if f.public_rating else "", "Public rating")
        cells = [(f.year, "Released"), stars, (at.hours_text(f.play_seconds) if f.play_seconds else "", "Played"), (f.developer, "Developer")]
        for n, (value, label) in enumerate(cells):
            r = QRectF(cx + (n % 2) * cw / 2 + px(16), cy + dy + (n // 2) * ch / 2, cw / 2 - px(32), ch / 2)
            vf = font(T.display_font, lay["stat_px"] * (0.65 if n == 3 else 0.9), True)
            p.setFont(vf)
            p.setPen(white)
            p.drawText(QRectF(r.x(), r.y() + r.height() * 0.08, r.width(), r.height() * 0.55), int(Qt.AlignmentFlag.AlignCenter), QFontMetricsF(vf).elidedText(value or "-", Qt.TextElideMode.ElideRight, r.width()))
            p.setFont(font(T.text_font, lay["chip_px"]))
            p.setPen(QColor(T.fg3))
            p.drawText(QRectF(r.x(), r.y() + r.height() * 0.6, r.width(), r.height() * 0.32), int(Qt.AlignmentFlag.AlignCenter), label)
        # overview
        if f.overview:
            v.body = (lay["text"], 4, f.overview, font(T.text_font, lay["body_px"]), soft)
        # screenshots
        for i, r in enumerate(lay["shots"]):
            im = v.images["shots"][i] if v.images and i < len(v.images["shots"]) else None
            if im is None:
                continue
            pm, at_xy = self._baked(v, ("shot", i), im, QRectF(r[0], r[1], r[2], r[3]), px(8), None, 30)
            if layers is None:
                p.drawPixmap(QPointF(at_xy.x(), at_xy.y() + at_index(5 + i, None)), pm)
            else:
                layers.append((5 + i, at_xy, pm.toImage()))

    def _paint_logo(self, p, v, text, at_index, font, white) -> None:
        """The platform's logo, centred in its box; its name where there is no logo."""
        x, y, lw, lh = box = v.lay["logo"]
        dy = at_index(0, box)
        if v.logo is not None and not v.logo.isNull():
            size = v.logo.deviceIndependentSize()
            p.drawPixmap(QPointF(x + (lw - size.width()) / 2, y + (lh - size.height()) / 2 + dy), v.logo)
        else:
            name = v.scene.system
            tf, shown = self._fit_title(v, name, lw, v.lay["title_px"] * 0.6, font)
            text(box, 0, shown, tf, white, Qt.AlignmentFlag.AlignCenter)

    def _paint_platform(self, p, v, t, alpha, text, at_index, font, white, soft, eyebrow_font, px) -> None:
        lay, plat = v.lay, v.plat or {}
        hw = v.images["cover"] if v.images else None
        if hw is not None:
            im = type(hw)(hw)
            im.setDevicePixelRatio(self.devicePixelRatioF())
            size = im.deviceIndependentSize()
            bx, by, bw, bh = lay["cover"]
            dy = at_index(0, (bx, by, bw, bh))
            p.drawImage(QPointF(bx + (bw - size.width()) / 2, by + (bh - size.height()) / 2 + dy), im)
        self._paint_logo(p, v, text, at_index, font, white)
        line = " · ".join(str(s) for s in (plat.get("maker") or "", (not plat.get("overview") and plat.get("blurb")) or "") if s)
        if plat.get("overview"):
            v.body = (lay["text"], 3, (line + "\n\n" if line else "") + plat["overview"], font(T.text_font, lay["body_px"]), soft)
        elif line:
            text(lay["text"], 3, line, font(T.text_font, lay["body_px"]), soft, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap)
        released = str(plat.get("year") or "")
        if plat.get("released"):
            d = QDate.fromString(plat["released"], "yyyy-MM-dd")
            released = d.toString("d MMM yyyy") if d.isValid() else released
        stats = ([(released, "RELEASED")] if released else []) + [(str(plat.get("games", 0)), "GAMES")]
        if plat.get("hours"):
            stats.append((f"{plat['hours']} h", "PLAYED"))
        if plat.get("newest"):
            stats.append((str(plat["newest"]), "NEWEST"))
        for (num, label), r in zip(stats, lay["stats"]):
            dy = at_index(4, r)
            p.setFont(font(T.display_font, lay["stat_px"], True))
            p.setPen(white)
            p.drawText(QRectF(r[0], r[1] + dy, r[2], lay["stat_px"] * 1.2), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), num)
            p.setFont(font(T.text_font, lay["chip_px"], True, lay["chip_px"] * 0.18))
            p.setPen(QColor(T.fg3))
            p.drawText(QRectF(r[0], r[1] + dy + lay["stat_px"] * 1.2, r[2], lay["chip_px"] * 1.6), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), label)

    def _soft_text(self, p: QPainter, rect: QRectF, text: str, font: QFont, colour: QColor, right: bool = False) -> None:
        """Draw one line of text so that it can sit at a fraction of a pixel. Qt places glyphs on whole pixels, so text that wanders (the clock)
        would move in one-pixel jumps; here the line is drawn once into a small image and the image is drawn at the exact position, which the
        smooth-pixmap setting blends across pixels. The image is kept until the text, size or colour changes."""
        dpr = self.devicePixelRatioF()
        key = (text, font.family(), font.pixelSize(), font.bold(), colour.rgba(), dpr)
        img = self._text_cache.get(key)
        if img is None:
            fm = QFontMetricsF(font)
            w, h = fm.horizontalAdvance(text) + 6.0, fm.height() + 6.0
            img = QImage(max(1, round(w * dpr)), max(1, round(h * dpr)), QImage.Format.Format_ARGB32_Premultiplied)
            img.setDevicePixelRatio(dpr)
            img.fill(Qt.GlobalColor.transparent)
            q = QPainter(img)
            q.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            q.setFont(font)
            q.setPen(colour)
            q.drawText(QRectF(3.0, 3.0, w - 6.0, h - 6.0), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), text)
            q.end()
            if len(self._text_cache) > 48:
                self._text_cache.clear()
            self._text_cache[key] = img
        iw, ih = img.width() / dpr, img.height() / dpr
        x = (rect.right() - iw + 3.0) if right else (rect.x() - 3.0)
        point = QPointF(x, rect.y() + (rect.height() - ih) / 2.0)
        if p is None:
            self._quick.hud_text(point, img)
        else:
            p.drawImage(point, img)

    def _paint_hud(self, p: QPainter, now: float) -> None:
        """The clock, the keys, the progress bar and the first seconds' hint. Each wanders a few pixels, slowly and smoothly (to a fraction of
        a pixel, see am.drift_offset), so none sits on the same pixels for long."""
        w, h = self.width(), self.height()
        s = h / 1080.0
        dx, dy = am.drift_offset(now - self._t0, self.opt.reduce_motion)
        dx, dy = dx * s, dy * s
        small = max(11.0, 0.016 * h)
        f = QFont(T.text_font)
        f.setPixelSize(round(small))
        if p is not None:
            p.setOpacity(1.0)
        if self.opt.show_clock:
            cf = QFont(T.display_font)
            cf.setPixelSize(round(max(16.0, 0.03 * h)))
            cf.setBold(True)
            self._soft_text(p, QRectF(0.03 * w + dx, 0.03 * h + dy, 0.3 * w, 0.05 * h), am.clock_text(datetime.now(), self.opt.clock24), cf,
                            QColor(255, 255, 255, 215))
        age = now - self._t0
        if age < HINT_S:
            if p is not None:
                p.setOpacity(min(1.0, (HINT_S - age) / 2.0))
            else:
                self._quick.hint_opacity = min(1.0, (HINT_S - age) / 2.0)
            self._soft_text(p, QRectF(0.5 * w - dx, 0.03 * h + dy, 0.47 * w, 0.05 * h), "Press any key or move the mouse" if self.opt.mouse_exits else "Press any key or click", f, QColor(T.fg3), right=True)
            if p is not None:
                p.setOpacity(1.0)
        cur = self._cur
        if cur is None:
            return
        left = "▶  Trailer" if self._video is not None and (self._frame is not None or self._video_ready) else ""
        if left:
            self._soft_text(p, QRectF(0.03 * w + dx, 0.93 * h - dy, 0.4 * w, 0.04 * h), left, f, QColor(T.fg3))
        sc = cur.scene
        if sc.kind == "platform":
            hint = "Enter  Open platform"
        elif cur.facts is not None and cur.facts.on_server:
            hint = "Enter  Open page     P  Install and play"
        else:
            hint = "Enter  Open page     P  Play"
        if left:  # only while there is a trailer to hear
            hint += "     M  " + ("Mute" if self.opt.video_sound else "Unmute")
        self._soft_text(p, QRectF(0.5 * w - dx, 0.93 * h - dy, 0.47 * w, 0.04 * h), hint, f, QColor(T.fg3), right=True)
        # the scene's progress: the music player's wavy bar, so the two look like one app. It ripples while the show runs; Reduce Motion
        # holds it as a still, gently waved line.
        reduce = self.opt.reduce_motion
        frac = min(1.0, (now - cur.started) / max(cur.seconds, 0.1))
        strip = p is None
        if strip:
            p = self._quick.wave_painter()
        wavybar.paint(p, 0.03 * w, 0.97 * w, h - 0.019 * h - dy / 2, frac, 0.0 if reduce else (now * wavybar.PHASE_RATE) % math.tau,
                      0.6 if reduce else 1.0, scale=max(0.75, s), isolated=strip)
        if strip:
            p.end()
