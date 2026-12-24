"""Optional top-level presenter. Imported only for DISTILL_RENDERER=quick.

AttractWindow remains the controller. QML owns the frame clock and retained
image nodes. Only the low-resolution wash and narrow wave strip change pixels
during normal motion. All QPixmap / QPainter work stays on the GUI thread.
"""
from __future__ import annotations

import logging
import math
import os
from pathlib import Path

from PySide6.QtQuick import QQuickItem
from PySide6.QtCore import QEvent, QPointF, QSize, QSizeF, Qt, QTimer, QUrl, Slot
from PySide6.QtGui import QColor, QCursor, QImage, QPainter
from PySide6.QtQuick import QQuickImageProvider, QQuickView, QQuickWindow

from .. import attractmath as am
from .attract import WASH_SCALE


class _Images(QQuickImageProvider):
    """Synchronous handoff of already decoded images. No disk, network or global cache."""
    def __init__(self):
        super().__init__(QQuickImageProvider.ImageType.Image)
        self.current = QImage()
        self.requests = 0

    def requestImage(self, name, size, requested):
        self.requests += 1
        size.setWidth(self.current.width())
        size.setHeight(self.current.height())
        return self.current


class _Content(list):
    """One native-resolution surface per reveal group, painted only on asset changes."""
    def __init__(self, show, scene):
        super().__init__()
        self.dpr = show.devicePixelRatioF()
        painter = QPainter()
        try:
            show._paint_content(painter, scene, 0, 1, 0, self)
        finally:
            if painter.isActive():
                painter.end()

    def begin(self, painter, index, bounds):
        x, y, w, h = bounds
        dpr = self.dpr
        point = QPointF(math.floor(x * dpr - 4) / dpr, math.floor(y * dpr - 4) / dpr)
        image = QImage(math.ceil(w * dpr) + 10, math.ceil(h * dpr) + 10, QImage.Format.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(dpr)
        image.fill(Qt.GlobalColor.transparent)
        self.append((index, point, image))
        painter.begin(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.translate(-point)


def require_graphics():
    if QQuickWindow.sceneGraphBackend() == "software" or os.environ.get("QSG_RHI_PREFER_SOFTWARE") == "1":
        raise RuntimeError("software graphics requested")


def graphics_backend(window):
    api = window.rendererInterface().graphicsApi().name
    if api in ("Unknown", "Software", "Null"):
        raise RuntimeError(api)
    rhi = window.rhi() if hasattr(window, "rhi") else None
    if rhi is not None:
        info = rhi.driverInfo()
        device = bytes(info.deviceName).decode(errors="replace")
        api += f" / {device} / {info.deviceType.name}"
        software = ("basic render", "llvmpipe", "swiftshader", "softpipe", "warp")
        if info.deviceType.name.lower().startswith("cpu") or any(x in device.lower() for x in software):
            raise RuntimeError(api)
    return api


class QuickShow(QQuickView):
    def __init__(self, show, screen):
        require_graphics()
        super().__init__()
        self.controller = show
        self.backend = ""
        self._layers = {}
        self._content = {}
        self._sequence = 0
        self._frame_key = self._crop = None
        self._images = _Images()
        self.video_sink = None
        self._video_loaded = False
        self.setFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setColor(QColor(12, 13, 18))
        self.setScreen(screen)
        self.setGeometry(screen.geometry())
        self.setCursor(QCursor(Qt.CursorShape.BlankCursor))
        self.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
        self.sceneGraphError.connect(self._error, Qt.ConnectionType.QueuedConnection)
        self.sceneGraphInitialized.connect(self._initialized, Qt.ConnectionType.QueuedConnection)
        self.engine().addImageProvider("distill", self._images)
        self.setSource(QUrl.fromLocalFile(str(Path(__file__).with_name("Attract.qml"))))
        self.root = self.rootObject()
        if self.root is None:
            self.deleteLater()
            raise RuntimeError("; ".join(e.toString() for e in self.errors()))
        self.root.frame.connect(self.next_frame)
        self.installEventFilter(self)
        self._watchdog = QTimer(self)
        self._watchdog.setSingleShot(True)
        self._watchdog.timeout.connect(self._timeout)

    def start(self):
        self._watchdog.start(5000)
        self.showFullScreen()
        self.requestActivate()
        self.next_frame()

    @Slot()
    def _initialized(self):
        if self.controller is None:
            return
        try:
            self.backend = graphics_backend(self)
        except RuntimeError as error:
            self.controller._fallback(str(error))
            return
        self._watchdog.stop()
        logging.info("Attract graphics %s", self.backend)

    def _error(self, error, message):
        if self.controller:
            self.controller._fallback(message)

    def _timeout(self):
        if self.controller and not self.backend:
            self.controller._fallback("graphics initialization timed out")

    @Slot()
    def next_frame(self):
        if self.controller is not None:
            try:
                self.controller._tick()
            except Exception as exc:
                if self.controller:
                    self.controller._fallback(str(exc))

    def load_video(self):
        if not self._video_loaded:
            self._video_loaded = True
            try:
                item = self.root.loadVideo()
                if item is not None:
                    self.video_sink = item.property("videoSink")
            except (TypeError, RuntimeError) as error:
                logging.warning("Using frame conversion for trailer: %s", error)
        return self.video_sink

    def eventFilter(self, obj, event):
        show = self.controller
        if obj is self and show is not None and not show._done:
            t = event.type()
            if t == QEvent.Type.KeyPress:
                show.keyPressEvent(event)
                return True
            if t == QEvent.Type.MouseMove:
                show.mouseMoveEvent(event)
                return True
            if t in (QEvent.Type.Wheel, QEvent.Type.MouseButtonPress, QEvent.Type.Close):
                show.finish()
                return True
            if t == QEvent.Type.WindowDeactivate and show.opt.mouse_exits and show._now() - show._t0 > 1.5:
                QTimer.singleShot(0, show.finish)
        return False

    def reset_layers(self):
        for item, _ in self._layers.values():
            item.setVisible(False)
            item.deleteLater()
        self._layers.clear()
        self._content.clear()

    def dispose(self):
        self.controller = None
        self._watchdog.stop()
        self.removeEventFilter(self)
        self.root.setProperty("playing", False)
        self.hide()
        self._layers.clear()
        self._content.clear()
        self.releaseResources()
        self.deleteLater()

    def _image(self, key, image, z, opacity=1., x=0., y=0., full=False, scale=1., rect=None, angle=0.):
        self._used.add(key)
        if not hasattr(self, "_clips"):
            self._clips = {}
        item, previous = self._layers.get(key, (None, None))
        if item is None:
            item = self.root.newLayer()
        token = image.cacheKey()
        if token != previous:
            self._sequence += 1
            self._images.current = image
            item.setProperty("source", QUrl(f"image://distill/{self._sequence}"))
            self._images.current = QImage()
            self._layers[key] = (item, token)
            item.setSize(QSizeF(self.controller.size()) if full else image.deviceIndependentSize())
        if rect:
            item.setSize(QSizeF(rect[2], rect[3]))
            x, y = rect[0], rect[1]
        item.setPosition(QPointF(x, y))
        item.setOpacity(opacity)
        item.setScale(scale)
        item.setRotation(angle)
        item.setZ(z)

    def _scene(self, scene, now, base, alpha, words):
        show = self.controller
        reduce = show.opt.reduce_motion
        t = now - scene.started
        w, h = show.width(), show.height()
        back = scene.images and scene.images["back"]
        video = base == 100 and show._video_ready
        level = show._video_level(now) if base == 100 else 0.
        frame = show._frame if base == 100 and scene.lay["panel"] else None
        if frame is not None:
            # Only used when the optional QML multimedia plugin is missing.
            if self._frame_key != frame.cacheKey():
                crop = show._crop_for(frame.width(), frame.height(), *scene.lay["panel"][2:])
                self._crop = frame.copy(crop.toRect())
                self._frame_key = frame.cacheKey()
            self._image("video", self._crop, base + 3.6, alpha * level, rect=scene.lay["panel"])
        if back is not None and scene.lay["panel"] and level < 1.:
            fade = min(1., max(0., now - max(scene.images_at, scene.started)))
            zoom = 1. if reduce else 1. + .06 * min(1., t / max(scene.seconds, 1.))
            self._image((scene, "back"), back, base + 3.5, fade * alpha, rect=scene.lay["panel"], scale=zoom)
            px_, py_, pw_, ph_ = scene.lay["panel"]
            clip = self._clips.get(base)
            if clip is None:  # holds the zooming picture inside the panel
                clip = self._clips[base] = QQuickItem()
                clip.setParentItem(self.root)
                clip.setClip(True)
            clip.setPosition(QPointF(px_, py_))
            clip.setSize(QSizeF(pw_, ph_))
            clip.setZ(base + 3.5)
            item = self._layers[(scene, "back")][0]
            item.setParentItem(clip)
            item.setPosition(QPointF(0, 0))
        small = QSize(max(160, w // WASH_SCALE), max(90, h // WASH_SCALE))
        wash = scene.wash.image(small, now - show._t0, reduce)
        self._image((scene, "wash"), wash, base + 2, alpha, full=True)
        self._image((scene, "shade"), show._shade_image(w, h), base + 3, alpha, full=True)
        if scene.lay["panel"] and (back is not None or frame is not None or video):
            for n, (point, patch) in enumerate(show._corners(scene, wash)):
                self._image((scene, "corner", n), patch, base + 3.8, alpha, point.x(), point.y())
        if words <= 0:
            return
        if media := show._media(scene, max(0., t - scene.text_delay), now):
            image, rect, angle, index = media
            self._image((scene, "media"), image, base + 3.9, words * am.reveal(max(0., t - scene.text_delay), index, reduce),
                        rect=(rect.x(), rect.y(), rect.width(), rect.height()), angle=angle)
        signature = (id(scene.images), id(scene.lay))
        if self._content.get(scene, (None,))[0] != signature:
            self._content[scene] = (signature, _Content(show, scene))
        for n, (index, pos, img) in enumerate(self._content[scene][1]):
            reveal = am.reveal(max(0., t - scene.text_delay), index, reduce)
            dy = (1. - reveal) * h / 90.
            self._image((scene, n), img, base + 4 + n, words * reveal, pos.x(), pos.y() + dy)
        body = show._body(scene, t - scene.text_delay)
        if body:
            reveal = am.reveal(max(0., t - scene.text_delay), body[2], reduce)
            self._image((scene, "body"), body[1], base + 20, words * reveal, body[0].x(), body[0].y())

    def hud_text(self, pos, img):
        self._image(("hud", self._hud), img, 200 + self._hud, self.hint_opacity, pos.x(), pos.y())
        self.hint_opacity = 1.
        self._hud += 1

    def wave_painter(self):
        show = self.controller
        dpr = show.devicePixelRatioF()
        self._wave_top = int(show.height() * .966) - 10
        self._wave = QImage(math.ceil(show.width() * dpr), math.ceil((show.height() - self._wave_top) * dpr),
                            QImage.Format.Format_ARGB32_Premultiplied)
        self._wave.setDevicePixelRatio(dpr)
        self._wave.fill(Qt.GlobalColor.transparent)
        p = QPainter(self._wave)
        p.translate(0, -self._wave_top)
        return p

    def present(self, now):
        show = self.controller
        limited = show._battery or show._display_hz() > am.FPS_MAX
        self.root.setProperty("playing", not limited)
        if limited and not show._timer.isActive():
            show._pacer.reset()
            show._arm()
        elif not limited:
            show._timer.stop()
        show._take_frame()
        if show._frame is None:
            self._frame_key = self._crop = None
        self._used = set()
        fade = 1.
        if show._prev is not None and show._prev is not show._cur:
            dt = now - show._switched
            fade = min(1., dt / am.SCENE_FADE_S)
            self._scene(show._prev, now, 0, 1., max(0., 1. - dt / am.MIN_FADE_S))
        self.root.setProperty("videoOpacity", fade * show._video_level(show._now()) if show._video_ready else 0.)
        self._scene(show._cur, now, 100, fade, 1.)
        panel = show._cur.lay["panel"]
        if panel:
            for name, value in zip(("trailerX", "trailerY", "trailerW", "trailerH"), panel):
                self.root.setProperty(name, value)
        self._hud, self.hint_opacity = 0, 1.
        show._paint_hud(None, now)
        self._image("wave", self._wave, 210, y=self._wave_top)
        for key in self._layers.keys() - self._used:
            item, _ = self._layers.pop(key)
            item.setVisible(False)
            item.deleteLater()
        for scene in list(self._content):
            if scene is not show._prev and scene is not show._cur:
                del self._content[scene]
