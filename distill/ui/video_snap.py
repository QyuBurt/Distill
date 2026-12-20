"""The game page's video snap: a tile for the screenshots row that plays the game's video on a loop.

  VideoSnapTile   plays by itself, silent until the player presses the speaker on it (then it, and every snap after it, starts with its
                  sound, until the speaker is pressed again). The round button on the left pauses or resumes it; a click anywhere else
                  asks for the big view (expandRequested). Whenever its sound begins (autoplay with sound, or the speaker) it says so
                  (soundOn), so the page can fade the soundtrack player out.
  VideoPreview    the big view: the same player moved onto a large screen (so the picture, the position and the sound carry straight
                  on), with pause / play, a position slider and the speaker.
  .release()      lets go of the tile's player and fades its sound out on its own, so closing the card, leaving the page or swiping to the
                  next game ends the sound softly even though the tile itself is gone a moment later.

The rules for the fades and for the remembered choice are in distill/videosnap.py. QtMultimedia is imported when the first tile is made,
not at start-up."""
from __future__ import annotations

import logging
import os
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QObject, QPointF, QRectF, QSize, Qt, QThreadPool, QTimer, QUrl, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSlider, QVBoxLayout, QWidget

from .. import videosnap as vs
from . import icons
from .frameless import FramelessDialog, hairline
from .theme import T

BUTTON = 30  # the speaker's round button
MARGIN = 8

_retiring: set = set()  # sound being faded out after its tile has gone: held here until each is over


class _Retiring(QObject):
    """A player whose tile is gone: its sound fades to nothing, then it is stopped and thrown away."""

    def __init__(self, player, audio, sink, level: float):
        super().__init__(QApplication.instance())
        self._things = (player, audio, sink)
        self._player, self._audio, self._from = player, audio, float(level)
        _retiring.add(self)
        ms = vs.fade_ms(level, 0.0, vs.FADE_OUT_MS)
        if ms <= 0:
            self._done()
            return
        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setDuration(ms)
        self._anim.setEasingCurve(QEasingCurve.Type.Linear)
        self._anim.valueChanged.connect(self._step)
        self._anim.finished.connect(self._done)
        self._anim.start()

    def _step(self, t) -> None:
        self._audio.setVolume(vs.volume_of(vs.level_at(float(t), 1.0, self._from, 0.0)))

    def _done(self) -> None:
        if self not in _retiring:
            return
        _retiring.discard(self)
        try:
            self._player.stop()
        except RuntimeError:
            pass
        for o in (*self._things, self):
            try:
                o.deleteLater()
            except RuntimeError:
                pass


def available() -> bool:
    try:
        from PySide6 import QtMultimedia  # noqa: F401
    except ImportError:
        return False
    return True


class VideoSnapTile(QWidget):
    """One video, in the shape and size of a screenshot tile."""
    _scaled = Signal(QImage, float)
    soundChanged = Signal(bool)  # the player pressed the speaker: True = sound on from now on
    soundOn = Signal()  # its sound is about to be heard (it started with sound, or the speaker turned it on)
    pauseChanged = Signal(bool)  # paused (True) or playing again
    expandRequested = Signal()  # clicked: show it large

    def __init__(self, path: Path, identity: tuple[str, int], sound: bool, width: int, height: int, radius: int = 12):
        super().__init__()
        from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
        self.path, self.identity = Path(path), identity
        self._w, self._h, self._radius = width, height, radius
        self.setFixedSize(width, height)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._sound = sound  # what the player wants (muted or not); the loudness below follows it
        self._level = 0.0  # how loud it is this moment (0 to 1)
        self._frame: QImage | None = None
        self._vframe = None  # the newest QVideoFrame, not yet converted (see _on_frame)
        self._paused = False
        self._failed = False
        self._quick = os.environ.get("DISTILL_RENDERER", "").lower() == "quick"
        self._converting = False
        self._scaled.connect(self._converted, Qt.ConnectionType.QueuedConnection)
        self._hover = ""  # "play" or "sound" while the pointer is over that button
        self._released = False
        self._started = False
        self._player, self._audio, self._sink = QMediaPlayer(self), QAudioOutput(self), QVideoSink(self)  # (they go with the tile unless release() takes them)
        self._player.setAudioOutput(self._audio)
        self._player.setVideoSink(self._sink)
        self._player.setLoops(QMediaPlayer.Loops.Infinite)
        self._sink.videoFrameChanged.connect(self._on_frame)
        self._player.errorOccurred.connect(self._on_error)
        self._audio.setVolume(0.0)
        self._audio.setMuted(True)
        self._fade = QVariantAnimation(self)
        self._fade.valueChanged.connect(self._on_fade)
        self._fade.finished.connect(self._fade_over)
        self._tip()

    # ---- playing ------------------------------------------------------------------------------------------------------
    def start(self) -> None:
        """Begin (once): the video plays at once, and if the player has the sound on it fades in."""
        if self._started or self._released:
            return
        self._started = True
        self._player.setSource(QUrl.fromLocalFile(str(self.path)))
        self._player.play()
        if self._sound:
            self.soundOn.emit()
            self._fade_to(1.0, vs.FADE_IN_MS)

    def sound(self) -> bool:
        return self._sound

    def set_sound(self, on: bool, notify: bool = True) -> None:
        if self._released or on == self._sound:
            return
        self._sound = on
        self._tip()
        if on:
            self.soundOn.emit()
        self._fade_to(1.0 if on else 0.0, vs.FADE_IN_MS if on else vs.MUTE_FADE_MS)
        self.update()
        if notify:
            self.soundChanged.emit(on)

    def paused(self) -> bool:
        return self._paused

    def toggle_pause(self) -> None:
        if self._released:
            return
        self._paused = not self._paused
        self._player.pause() if self._paused else self._player.play()
        self.update()
        self.pauseChanged.emit(self._paused)

    def player(self):
        return self._player

    def attach_sink(self, sink) -> None:
        """Show the picture on another screen (the big view) or back on this tile's own. A paused picture is asked for again, so the
        new screen is not left empty."""
        if self._released:
            return
        old = self._player.videoSink()
        if self._quick and self._paused and old is not None:
            frame = old.videoFrame()
            if frame.isValid():
                # The previous texture can belong to a different graphics device.
                # A single paused frame is safe to carry across via a CPU image.
                from PySide6.QtMultimedia import QVideoFrame
                try:
                    sink.setVideoFrame(QVideoFrame(frame.toImage()))
                except TypeError:  # Qt before QVideoFrame(QImage)
                    pass
        self._player.setVideoSink(sink)
        if self._paused:
            self._player.setPosition(self._player.position())

    def attach_own_sink(self) -> None:
        self.attach_sink(self._sink)

    def _fade_to(self, target: float, full_ms: int) -> None:
        self._fade.stop()
        start = self._level
        ms = vs.fade_ms(start, target, full_ms)
        if target > 0:
            self._audio.setMuted(False)
        if ms <= 0:
            self._set_level(target)
            self._fade_over()
            return
        self._fade_from, self._fade_target, self._fade_ms = start, target, ms
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(float(ms))
        self._fade.setDuration(ms)
        self._fade.setEasingCurve(QEasingCurve.Type.Linear)
        self._fade.start()

    def _on_fade(self, elapsed) -> None:
        self._set_level(vs.level_at(float(elapsed), self._fade_ms, self._fade_from, self._fade_target))

    def _fade_over(self) -> None:
        if self._level <= 0.0:
            self._audio.setMuted(True)  # (silent for good: nothing is sent to the speakers at all)

    def _set_level(self, level: float) -> None:
        self._level = level
        self._audio.setVolume(vs.volume_of(level))

    def release(self) -> None:
        """Let go of the player: its sound fades out by itself and it stops; this tile keeps its last picture. Safe to call twice."""
        if self._released:
            return
        self._released = True
        self._vframe = None
        self._fade.stop()
        try:
            self._sink.videoFrameChanged.disconnect(self._on_frame)
        except (RuntimeError, TypeError):
            pass
        player, audio, sink = self._player, self._audio, self._sink
        for o in (player, audio, sink):
            o.setParent(QApplication.instance())  # (the tile is about to be deleted; the sound must outlive it for its fade)
        _Retiring(player, audio, sink, self._level if not self._paused else 0.0)

    # ---- frames and painting ----------------------------------------------------------------------------------------
    def _on_frame(self, frame) -> None:
        """Keep the newest picture and ask for a repaint; the colour conversion and scaling happen once per paint (in _take_frame), so pictures
        that arrive faster than the tile is drawn (or while it is off screen) cost nothing."""
        if frame.isValid() and not self._released:
            self._vframe = frame
            if not self._converting:
                self.update()

    def _take_frame(self) -> None:
        if self._converting or self._vframe is None:
            return
        frame, self._vframe = self._vframe, None
        dpr = self.devicePixelRatioF()
        width, height = int(self._w * dpr), int(self._h * dpr)

        def convert():
            img = frame.toImage()
            if not img.isNull():
                img = img.scaled(width, height, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                 Qt.TransformationMode.SmoothTransformation)
                img.setDevicePixelRatio(dpr)
            return img

        if self._quick and frame.handleType() == frame.HandleType.NoHandle:
            # Keep rounded clipping, in-tile controls and scroll composition. Only
            # CPU-backed frames may leave the GUI thread, with one job in flight.
            self._converting = True
            signal = self._scaled

            def work():
                try:
                    img = convert()
                except RuntimeError:
                    img = QImage()
                try:
                    signal.emit(img, dpr)
                except RuntimeError:
                    pass  # the tile was destroyed during conversion

            QThreadPool.globalInstance().start(work)
        else:
            img = convert()
            if not img.isNull():
                self._frame = img

    def _converted(self, image, dpr):
        self._converting = False
        if not self._released:
            if not image.isNull() and dpr == self.devicePixelRatioF():
                self._frame = image
            self.update()

    def _on_error(self, *_args) -> None:
        self._failed = True
        self.update()

    def _button_rect(self) -> QRectF:  # the speaker, bottom right
        return QRectF(self._w - MARGIN - BUTTON, self._h - MARGIN - BUTTON, BUTTON, BUTTON)

    def _play_rect(self) -> QRectF:  # pause / play, bottom left
        return QRectF(MARGIN, self._h - MARGIN - BUTTON, BUTTON, BUTTON)

    def paintEvent(self, _event) -> None:
        self._take_frame()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(0, 0, self._w, self._h), self._radius, self._radius)
        p.setClipPath(shape)
        p.fillRect(self.rect(), QColor(0, 0, 0, 200))
        if self._frame is not None:
            sw, sh = self._frame.width() / self._frame.devicePixelRatio(), self._frame.height() / self._frame.devicePixelRatio()
            p.drawImage(QPointF((self._w - sw) / 2, (self._h - sh) / 2), self._frame)
        if self._failed and self._frame is None:
            p.setPen(QColor(255, 255, 255, 170))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "This video can't be played")
        # a small label so it is not mistaken for a screenshot
        label = "VIDEO"
        f = p.font()
        f.setPixelSize(10)
        f.setBold(True)
        f.setLetterSpacing(f.SpacingType.AbsoluteSpacing, 1.0)
        p.setFont(f)
        tw = p.fontMetrics().horizontalAdvance(label)
        pill = QRectF(MARGIN, MARGIN, tw + 14, 18)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 150))
        p.drawRoundedRect(pill, 9, 9)
        p.setPen(QColor(255, 255, 255, 230))
        p.drawText(pill, Qt.AlignmentFlag.AlignCenter, label)
        for rect, name, key in ((self._play_rect(), "play" if self._paused else "pause", "play"),
                                (self._button_rect(), "volume" if self._sound else "volume-muted", "sound")):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 190 if self._hover == key else 130))
            p.drawEllipse(rect)
            p.drawPixmap(int(rect.center().x() - 9), int(rect.center().y() - 9), icons.pixmap(name, QColor("white"), 18))
        p.setClipping(False)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 28), 1))
        p.drawPath(shape)

    # ---- the mouse --------------------------------------------------------------------------------------------------
    def _button_at(self, pos) -> str:
        pt = QPointF(pos)
        if self._button_rect().adjusted(-4, -4, 4, 4).contains(pt):
            return "sound"
        if self._play_rect().adjusted(-4, -4, 4, 4).contains(pt):
            return "play"
        return ""

    def _tip(self) -> None:
        self.setToolTip("Video snap. Click to see it larger." + ("\nSound is on: click the speaker to mute it." if self._sound
                                                                  else "\nClick the speaker to turn the sound on (it then stays on for every game)."))

    def mouseMoveEvent(self, event) -> None:
        hover = self._button_at(event.position())
        if hover != self._hover:
            self._hover = hover
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = ""
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()) and not self._released:
            hit = self._button_at(event.position())
            if hit == "sound":
                self.set_sound(not self._sound)
            elif hit == "play":
                self.toggle_pause()
            else:
                self.expandRequested.emit()
        super().mouseReleaseEvent(event)


def _clock(ms: int) -> str:
    s = max(0, int(ms // 1000))
    return f"{s // 60}:{s % 60:02d}"


class _Screen(QWidget):
    """The big picture: the current frame, as large as fits, on black. A click pauses or resumes."""
    clicked = Signal()

    def __init__(self):
        super().__init__()
        self._img: QImage | None = None
        self._vframe = None
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setMinimumSize(1, 1)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_frame(self, img: QImage) -> None:
        self._img = img
        self.update()

    def set_video_frame(self, frame) -> None:
        """The newest picture, kept as it is: it is turned into an image when the screen is painted, once, whatever arrived in between."""
        self._vframe = frame
        self.update()

    def paintEvent(self, _event) -> None:
        frame, self._vframe = getattr(self, "_vframe", None), None
        if frame is not None:
            img = frame.toImage()
            if not img.isNull():
                self._img = img
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0))
        if self._img is not None and not self._img.isNull():
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            size = self._img.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
            p.drawImage(QRectF((self.width() - size.width()) / 2, (self.height() - size.height()) / 2, size.width(), size.height()), self._img)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class VideoPreview(FramelessDialog):
    """The video snap at a readable size. It is the tile's own player moved onto a big screen, so the position, the pause and the sound
    (and its fades) carry straight on; closing it puts the picture back on the tile. Space pauses or resumes."""

    def __init__(self, parent: QWidget, title: str, tile: VideoSnapTile):
        from PySide6.QtMultimedia import QVideoSink
        super().__init__(parent, title, "play", (1000, 640), (520, 360))
        self.tile = tile
        self._seeking = False
        self.screen_ = _Screen()
        self.screen_.clicked.connect(tile.toggle_pause)
        self.content.addWidget(self.screen_, 1)
        self.content.addWidget(hairline())
        foot = QHBoxLayout()
        foot.setContentsMargins(20, 10, 20, 12)
        foot.setSpacing(10)
        self.play_btn, self.sound_btn = QPushButton(), QPushButton()
        for b, handler in ((self.play_btn, tile.toggle_pause), (self.sound_btn, lambda: tile.set_sound(not tile.sound()))):
            b.setAutoDefault(False)
            b.setFixedSize(46, 36)
            b.setIconSize(QSize(18, 18))
            b.clicked.connect(lambda _c=False, h=handler: h())
        self.seek = QSlider(Qt.Orientation.Horizontal)
        self.seek.setRange(0, 0)
        self.seek.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.seek.sliderReleased.connect(self._seek_done)
        self.seek.sliderMoved.connect(lambda v: tile.player().setPosition(v))
        self.time = QLabel("0:00 / 0:00")
        T.bind_css(self.time, lambda: f"color: {T.fg3.name()}; background: transparent;")
        close = QPushButton("Close")
        close.setAutoDefault(False)
        close.clicked.connect(self.accept)
        foot.addWidget(self.play_btn)
        foot.addWidget(self.seek, 1)
        foot.addWidget(self.time)
        foot.addWidget(self.sound_btn)
        foot.addWidget(close)
        self.content.addLayout(foot)
        self._sink = QVideoSink(self)
        self._sink.videoFrameChanged.connect(self._on_frame)
        player = tile.player()
        player.positionChanged.connect(self._on_position)
        player.durationChanged.connect(self._on_duration)
        tile.pauseChanged.connect(self._sync)
        tile.soundChanged.connect(self._sync)
        self._on_duration(player.duration())
        self._on_position(player.position())
        self._sync()
        self._view = None
        self._graphics_started = False
        self._returned = False
        if tile._quick:
            try:
                from PySide6.QtQuickWidgets import QQuickWidget
                from .attract_quick import require_graphics
                require_graphics()
                # A native child window can remain unexposed inside a translucent
                # frameless dialog. Composite only this modal preview into Widgets.
                view = self._view = QQuickWidget(self.screen_)
                view.sceneGraphError.connect(self._graphics_error, Qt.ConnectionType.QueuedConnection)
                view.quickWindow().sceneGraphInitialized.connect(self._graphics_ready, Qt.ConnectionType.QueuedConnection)
                view.setClearColor(QColor("black"))
                view.setResizeMode(QQuickWidget.ResizeMode.SizeRootObjectToView)
                view.setSource(QUrl.fromLocalFile(str(Path(__file__).with_name("Trailer.qml"))))
                if view.rootObject() is None:
                    raise RuntimeError("; ".join(e.toString() for e in view.errors()))
                view.rootObject().setProperty("preview", True)
                sink = view.rootObject().property("videoSink")
                if sink is None:
                    raise RuntimeError("no video sink")
                view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                view.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                layout = QVBoxLayout(self.screen_)
                layout.setContentsMargins(0, 0, 0, 0)
                layout.addWidget(view)
                tile.attach_sink(sink)
                QTimer.singleShot(5000, self._check_graphics)
            except Exception as exc:
                self._fallback(str(exc))
        else:
            tile.attach_sink(self._sink)
        self.finished.connect(self._give_back)

    def _check_graphics(self):
        if self._view is not None and not self._graphics_started and not self._returned:
            self._fallback("graphics initialization timed out")

    def _graphics_ready(self):
        if self._view is not None and not self._returned:
            from .attract_quick import graphics_backend
            try:
                logging.info("Preview graphics %s", graphics_backend(self._view.quickWindow()))
                self._graphics_started = True
            except RuntimeError as exc:
                self._fallback(str(exc))

    def _graphics_error(self, error, message):
        self._fallback(message)

    def _fallback(self, reason):
        if self._returned:
            return
        logging.warning("Video preview switching to Widgets: %s", reason)
        self.tile.attach_sink(self._sink)
        if self._view is not None:
            self._view.hide()
            self._view.deleteLater()
            self._view = None

    def _on_frame(self, frame) -> None:
        if frame.isValid():
            self.screen_.set_video_frame(frame)

    def _on_duration(self, ms: int) -> None:
        self.seek.setRange(0, max(0, int(ms)))
        self._on_position(self.tile.player().position())

    def _on_position(self, ms: int) -> None:
        if not self._seeking:
            self.seek.setValue(int(ms))
        self.time.setText(f"{_clock(ms)} / {_clock(self.seek.maximum())}")

    def _seek_done(self) -> None:
        self._seeking = False
        self.tile.player().setPosition(self.seek.value())

    def _sync(self, *_args) -> None:
        paused, sound = self.tile.paused(), self.tile.sound()
        self.play_btn.setIcon(QIcon(icons.pixmap("play" if paused else "pause", T.fg, 18)))
        self.play_btn.setToolTip("Play" if paused else "Pause")
        self.sound_btn.setIcon(QIcon(icons.pixmap("volume" if sound else "volume-muted", T.fg, 18)))
        self.sound_btn.setToolTip("Mute" if sound else "Turn the sound on (it then stays on for every game)")

    def _give_back(self, *_args) -> None:
        self._returned = True
        try:
            self.tile.attach_own_sink()
        except RuntimeError:  # (the tile is gone)
            pass

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Space:
            self.tile.toggle_pause()
        else:
            super().keyPressEvent(event)
