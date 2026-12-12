"""The small logo editor: opens on a picture someone chose as a platform's logo (its plain outside background already taken away, see
platformlogos.remove_background) to take away what is left, or put back what went.

  Magic brush
  -  Background   paint a little over the background (and any leftover of it inside the logo): everything of about those colours goes.
  +  Keep         paint a little over the logo: its colours stay, so a colour that is in both is only taken away where it joins the background.
  Manual
     Click colour (one click takes a colour away), Erase and Restore (brushes that paint on or off whatever is under them).

The magic brush works the whole thing out again from what was painted over each time, so it can be undone, widened (Tolerance) or limited to
what touches the background; the manual tools lock in what they do. The pixel work is in platformlogos (no Qt, tested on its own); this is
the window around it."""
from __future__ import annotations

from PySide6.QtCore import QBuffer, QEvent, QIODevice, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QCursor, QIcon, QImage, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import QApplication, QButtonGroup, QFrame, QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget

from .. import platformlogos as pl
from . import icons
from .frameless import FramelessDialog, hairline
from .theme import T
from .games_widgets import LOGO_BOX
from .widgets import accent_button, cancel_button, hint

MAGIC, ERASE = "magic", "erase"  # the two tools: the magic brush (left button: background, right: keep) and the eraser (left: erase, right: restore)
MAGIC_BG, MAGIC_KEEP = "magic-bg", "magic-keep"  # the two kinds of magic stroke
MAGIC_RADIUS = 1  # the magic brush paints single pixels: it has no size, which is what lets it pick out one pixel among many
OVERLAY = {MAGIC_BG: QColor(255, 70, 70, 120), MAGIC_KEEP: QColor(70, 220, 110, 120)}
BACKDROPS = {"dark": QColor(30, 33, 41), "light": QColor(243, 244, 248)}
UNDO_LIMIT = 40
MAX_SCALE = 48.0  # zoomed in as far as this many screen pixels to a picture pixel


class LogoCanvas(QWidget):
    """The picture, big, on a backdrop; clicks and strokes edit it."""

    settled = Signal()  # an edit is finished (not while a brush is still moving): the previews can be drawn again
    viewChanged = Signal()  # zoomed, panned or resized: the box on the preview moves

    def __init__(self, image: QImage, original: QImage, dark: bool):
        super().__init__()
        self.setMinimumSize(360, 200)
        self.setMouseTracking(True)
        self.w, self.h = image.width(), image.height()
        image = image.convertToFormat(QImage.Format.Format_ARGB32)
        original = original.convertToFormat(QImage.Format.Format_ARGB32)
        self.stride = image.bytesPerLine()
        self.px = bytearray(bytes(image.constBits())[: self.stride * self.h])
        self.start = bytes(self.px)  # what Reset goes back to
        self.original = bytes(original.constBits())[: original.bytesPerLine() * original.height()] if (
            original.width() == self.w and original.height() == self.h and original.bytesPerLine() == self.stride) else self.start
        # The magic brush starts from the picture as it was (`base`) and the parts the automatic step cut away count as background painted over
        # (`implicit`); `rest` is what is shown with no strokes. A manual edit locks the picture in: it becomes the new base and rest.
        self.base: bytes = self.original
        self.rest: bytes = self.start
        self.implicit: list[tuple[int, int]] = self._cut_away()
        self.strokes: list[tuple[str, list[tuple[int, int]], int, list[tuple[int, int]]]] = []  # (kind, path, radius, pixels it went over)
        self.tool, self.tolerance, self.brush, self.connected = MAGIC, pl.BG_NEAR, 12, False
        self._held = None
        self._flash = False  # a ring showing the brush size, while its slider is being moved
        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.setInterval(900)
        self._flash_timer.timeout.connect(self._unflash)
        self._restoring = False  # the eraser stroke being drawn is a restore (right button)
        self.backdrop = "dark" if dark else "light"
        self._undo: list[tuple] = []
        self._img = QImage()
        self._last: tuple[int, int] | None = None
        self._open: tuple[str, list[tuple[int, int]], set] | None = None  # the magic stroke being painted
        self._before: tuple | None = None
        self._edited = False
        self._hover: QPointF | None = None
        self.crop_box: tuple[int, int, int, int] | None = None  # the box around the logo (set by the window after each edit)
        self.show_crop = True  # draw it, as a dashed outline, while the picture is going to be cropped to it
        self.zoom = 1.0  # 1 = the whole picture fits; scrolling zooms in on the point under the pointer
        self.centre = QPointF(self.w / 2, self.h / 2)  # the point of the picture in the middle of the window
        self._pan: tuple[QPointF, QPointF] | None = None  # (where the pointer was, the centre then) while panning
        self._rebuild()

    def _cut_away(self) -> list[tuple[int, int]]:
        """Pixels the automatic step made transparent (there was a picture there to begin with), thinned out: what the magic brush treats as
        background that was already painted over."""
        found = [(x, y) for y in range(self.h) for x in range(self.w)
                 if self.start[y * self.stride + x * 4 + 3] == 0 and self.original[y * self.stride + x * 4 + 3] >= 250]
        return found[:: max(1, len(found) // 1500)]

    # ---- the picture ----
    def _rebuild(self) -> None:
        self._img = QImage(bytes(self.px), self.w, self.h, self.stride, QImage.Format.Format_ARGB32).copy()
        self.update()

    def image(self) -> QImage:
        return self._img.copy()

    def source_image(self) -> QImage:
        """The picture as it was before any editing (what Restore draws from), same size as `image()`."""
        return QImage(self.original, self.w, self.h, self.stride, QImage.Format.Format_ARGB32).copy()

    def _fit(self) -> tuple[QRectF, float]:
        room = QRectF(self.rect()).adjusted(14, 14, -14, -14)
        return room, max(0.01, min(room.width() / self.w, room.height() / self.h, 6.0))

    def _rect(self) -> QRectF:
        """Where the whole picture is drawn: more than the window once zoomed in."""
        room, fit = self._fit()
        scale, middle = fit * self.zoom, room.center()
        return QRectF(middle.x() - self.centre.x() * scale, middle.y() - self.centre.y() * scale, self.w * scale, self.h * scale)

    def _scale(self) -> float:
        return self._rect().width() / self.w

    def _at(self, pos: QPointF) -> tuple[int, int] | None:
        rect = self._rect()
        if not rect.contains(pos):
            return None
        return min(self.w - 1, int((pos.x() - rect.x()) / self._scale())), min(self.h - 1, int((pos.y() - rect.y()) / self._scale()))

    # ---- zoom and pan ----
    def visible_rect(self) -> QRectF | None:
        """The part of the picture in the window, in picture pixels; None when all of it is."""
        if self.zoom <= 1.0001:
            return None
        rect, scale = self._rect(), self._scale()
        return QRectF(-rect.x() / scale, -rect.y() / scale, self.width() / scale, self.height() / scale).intersected(QRectF(0, 0, self.w, self.h))

    def reset_view(self) -> None:
        self.zoom, self.centre = 1.0, QPointF(self.w / 2, self.h / 2)
        self.update()
        self.viewChanged.emit()

    def _keep_in_view(self) -> None:
        self.centre = QPointF(max(0.0, min(float(self.w), self.centre.x())), max(0.0, min(float(self.h), self.centre.y())))
        if self.zoom <= 1.0001:
            self.zoom, self.centre = 1.0, QPointF(self.w / 2, self.h / 2)

    def wheelEvent(self, event) -> None:
        """Scroll to zoom in or out on the point under the pointer (it stays where it is on the screen)."""
        delta = event.angleDelta().y()
        if not delta:
            return
        room, fit = self._fit()
        rect, old = self._rect(), self._scale()
        pos, middle = event.position(), room.center()
        under = QPointF((pos.x() - rect.x()) / old, (pos.y() - rect.y()) / old)  # the point of the picture under the pointer
        zoom = max(1.0, min(max(1.0, MAX_SCALE / fit), self.zoom * 1.2 ** (delta / 120)))
        if zoom != self.zoom:
            self.zoom = zoom
            new = fit * zoom
            self.centre = QPointF(under.x() - (pos.x() - middle.x()) / new, under.y() - (pos.y() - middle.y()) / new)
            self._keep_in_view()
            self.update()
            self.viewChanged.emit()
        event.accept()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.viewChanged.emit()

    # ---- undo ----
    def _state(self) -> tuple:
        return bytes(self.px), list(self.strokes), self.base, self.rest, list(self.implicit)

    def _set_state(self, state: tuple) -> None:
        px, strokes, self.base, self.rest, implicit = state
        self.px[:] = px
        self.strokes, self.implicit = list(strokes), list(implicit)
        self._rebuild()

    def can_undo(self) -> bool:
        return bool(self._undo)

    def undo(self) -> None:
        if self._undo:
            self._set_state(self._undo.pop())
            self.settled.emit()

    def _push(self, state: tuple | None = None) -> None:
        self._undo.append(state or self._state())
        del self._undo[:-UNDO_LIMIT]

    def reset(self) -> None:
        if bytes(self.px) != self.start or self.strokes:
            self._push()
            self.base, self.rest, self.strokes, self.implicit = self.original, self.start, [], self._cut_away()
            self.px[:] = self.start
            self._rebuild()
            self.settled.emit()

    # ---- the magic brush ----
    def refresh_magic(self) -> None:
        """Work the picture out again from the strokes (and again whenever Tolerance or 'only the touching area' changes)."""
        if not self.strokes:
            self.px[:] = self.rest
        else:
            background = list(self.implicit) + [p for kind, _path, _r, pts in self.strokes if kind == MAGIC_BG for p in pts]
            keep = [p for kind, _path, _r, pts in self.strokes if kind == MAGIC_KEEP for p in pts]
            plane = pl.magic_alpha(self.original, self.w, self.h, self.stride, background, keep, self.tolerance, self.connected)
            pl.apply_alpha(self.px, self.base, plane, self.w, self.h, self.stride)
        self._rebuild()
        self.settled.emit()

    def _dab(self, at: tuple[int, int]) -> None:
        """One more stretch of the magic stroke being painted, from the last point to `at`."""
        kind, path, pixels = self._open
        radius = MAGIC_RADIUS
        frm = self._last or at
        steps = max(1, int(max(abs(at[0] - frm[0]), abs(at[1] - frm[1])) / max(1, radius // 2)))
        for i in range(1, steps + 1):
            point = (round(frm[0] + (at[0] - frm[0]) * i / steps), round(frm[1] + (at[1] - frm[1]) * i / steps))
            path.append(point)
            pixels.update(pl.disc(point[0], point[1], radius, self.w, self.h))
        self._last = at

    def _lock_in(self) -> None:
        """A manual edit was made: it is part of the picture now, and the magic brush starts from it."""
        self.base = self.rest = bytes(self.px)
        self.strokes, self.implicit = [], []

    # ---- editing ----
    def _stroke(self, to: tuple[int, int]) -> bool:
        """Paint (erase or restore) from the last point to `to`, so a fast stroke leaves no gaps."""
        radius = max(1, self.brush // 2)
        frm = self._last or to
        steps = max(1, int(max(abs(to[0] - frm[0]), abs(to[1] - frm[1])) / max(1, radius // 2)))
        changed = False
        for i in range(1, steps + 1):
            x = round(frm[0] + (to[0] - frm[0]) * i / steps)
            y = round(frm[1] + (to[1] - frm[1]) * i / steps)
            changed |= pl.paint_circle(self.px, self.original, self.w, self.h, self.stride, x, y, radius, self._restoring)
        self._last = to
        return changed

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.MiddleButton:  # drag with the middle button to pan
            self._pan = (event.position(), QPointF(self.centre))
            self.setCursor(QCursor(Qt.CursorShape.ClosedHandCursor))
            return
        if event.button() not in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton) or self._open is not None or self._before is not None:
            return
        if (at := self._at(event.position())) is None:
            return
        right = event.button() == Qt.MouseButton.RightButton
        self._held = event.button()
        self._before = self._state()
        self._last = None
        if self.tool == MAGIC:  # left paints over the background, right over what to keep
            self._open = (MAGIC_KEEP if right else MAGIC_BG, [], set())
            self._dab(at)
        else:  # the eraser: left erases, right brings back what the picture had
            self._restoring = right
            self._edited = self._stroke(at)
            self._rebuild()
        self.update()

    def mouseMoveEvent(self, event) -> None:
        self._hover = event.position()
        if self._pan is not None:
            start, centre = self._pan
            scale = self._scale()
            self.centre = QPointF(centre.x() - (event.position().x() - start.x()) / scale, centre.y() - (event.position().y() - start.y()) / scale)
            self._keep_in_view()
            self.update()
            self.viewChanged.emit()
            return
        at = self._at(event.position())
        if at is not None and event.buttons() & (Qt.MouseButton.LeftButton | Qt.MouseButton.RightButton):
            if self._open is not None:
                self._dab(at)
            elif self.tool == ERASE and self._before is not None and self._stroke(at):
                self._edited = True
                self._rebuild()
        self.setCursor(QCursor(Qt.CursorShape.CrossCursor if at is not None else Qt.CursorShape.ArrowCursor))
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        if self._pan is not None and event.button() == Qt.MouseButton.MiddleButton:
            self._pan = None
            return
        if event.button() != getattr(self, "_held", None):  # (only the button that started the stroke ends it)
            return
        self._held = None
        self._last = None
        if self._open is not None:  # a magic stroke is done: work the whole picture out again with it
            kind, path, pixels = self._open
            self._open = None
            self.strokes.append((kind, path, MAGIC_RADIUS, sorted(pixels)))
            self._push(self._before)
            self.refresh_magic()
        elif self.tool == ERASE and self._edited:
            self._edited = False
            self._lock_in()
            self._push(self._before)
            self.settled.emit()
        self._before = None

    def flash_brush(self) -> None:
        """Show the eraser's size as a ring for a moment (at the pointer if it was over the picture, else in the middle): for while it is changed."""
        self._flash = True
        self._flash_timer.start()
        self.update()

    def _unflash(self) -> None:
        self._flash = False
        self.update()

    def leaveEvent(self, event) -> None:
        self._hover = None
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self._rect()
        p.setPen(Qt.PenStyle.NoPen)
        if self.backdrop == "checks":
            p.setClipRect(self.rect())
            cell = 12
            for row in range(int(self.height() / cell) + 1):
                for col in range(int(self.width() / cell) + 1):
                    p.setBrush(QColor(200, 200, 205) if (row + col) % 2 else QColor(160, 160, 166))
                    p.drawRect(col * cell, row * cell, cell, cell)
        else:
            p.setBrush(BACKDROPS[self.backdrop])
            p.drawRect(self.rect())
        scale = self._scale()
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, scale < 2.5)  # zoomed far in, show the pixels as they are
        p.drawImage(rect, self._img)
        marks = list(self.strokes) + ([(self._open[0], self._open[1], MAGIC_RADIUS, [])] if self._open is not None else [])
        for kind, path, radius, _pixels in marks:  # what was painted over: red for background, green for keep
            pen = QPen(OVERLAY[kind], max(2.0, radius * 2 * scale), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            points = [QPointF(rect.x() + (x + 0.5) * scale, rect.y() + (y + 0.5) * scale) for x, y in path]
            if len(points) == 1:
                p.drawPoint(points[0])
            for a, b in zip(points, points[1:]):
                p.drawLine(a, b)
        if self.show_crop and self.crop_box is not None and self.crop_box != (0, 0, self.w, self.h):  # what the picture will be cropped to
            x0, y0, x1, y1 = self.crop_box
            p.setBrush(Qt.BrushStyle.NoBrush)
            pen = QPen(QColor(255, 200, 60, 210), 1.2, Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawRect(QRectF(rect.x() + x0 * scale, rect.y() + y0 * scale, (x1 - x0) * scale, (y1 - y0) * scale))
        p.setPen(QColor(150, 155, 170))
        p.drawText(self.rect().adjusted(0, 0, -12, -8), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom, f"{round(scale * 100)}%")
        if self._pan is None and self._hover is not None and self._at(self._hover) is not None:  # the brush, as a ring
            p.setBrush(Qt.BrushStyle.NoBrush)
            if self.tool == MAGIC:
                colour = QColor(90, 230, 120) if self._open is not None and self._open[0] == MAGIC_KEEP else QColor(255, 90, 90)
                r = max(3.0, MAGIC_RADIUS * scale)  # a pixel-sized ring: where the click will land
            else:
                colour = QColor(255, 255, 255) if self._restoring and self._held is not None else QColor(255, 200, 90)
                r = max(1, self.brush // 2) * scale
            p.setPen(QPen(colour, 1.5))
            p.drawEllipse(self._hover, r, r)
        if self._flash:  # the size being chosen: a filled ring with its width, where the pointer was (or the middle)
            r = max(1, self.brush // 2) * scale
            at = self._hover if self._hover is not None else QPointF(self.width() / 2, self.height() / 2)
            p.setBrush(QColor(255, 200, 90, 70))
            p.setPen(QPen(QColor(255, 200, 90), 1.5))
            p.drawEllipse(at, r, r)
            p.setPen(QColor(255, 255, 255))
            p.drawText(QRectF(at.x() - 40, at.y() + r + 4, 80, 18), Qt.AlignmentFlag.AlignHCenter, f"{self.brush} px")


class PreviewStrip(QWidget):
    """The logo at the size it is drawn in the sidebar, on both themes, so the result can be judged as it will really look."""
    ROW, GAP = 46, 8

    def __init__(self):
        super().__init__()
        self.setFixedSize(150, self.ROW * 2 + self.GAP)
        self._img = QImage()
        self._box: tuple[int, int, int, int] | None = None  # the part of the picture that is shown (its content)
        self._view: QRectF | None = None  # the part of the picture in the editor's window, while zoomed in

    def set_view(self, view: QRectF | None) -> None:
        self._view = view
        self.update()

    def set_image(self, image: QImage, box: tuple[int, int, int, int] | None) -> None:
        """`box` is the box around the logo in `image` (platformlogos.content_box), None when there is nothing in it."""
        self._img = image.copy(box[0], box[1], box[2] - box[0], box[3] - box[1]) if box else QImage()
        self._box = box
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        dpr = self.devicePixelRatioF()
        shown = QImage()
        if not self._img.isNull():
            shown = self._img.scaled(int(LOGO_BOX.width() * dpr), int(LOGO_BOX.height() * dpr), Qt.AspectRatioMode.KeepAspectRatio,
                                     Qt.TransformationMode.SmoothTransformation)
            shown.setDevicePixelRatio(dpr)
        for i, name in enumerate(("dark", "light")):
            row = QRectF(0, i * (self.ROW + self.GAP), self.width(), self.ROW)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(BACKDROPS[name])
            p.drawRoundedRect(row, 8, 8)
            if shown.isNull():
                continue
            origin = QPointF(row.center().x() - shown.width() / dpr / 2, row.center().y() - shown.height() / dpr / 2)
            p.drawImage(origin, shown)
            if self._view is not None and self._box is not None:  # where the editor is zoomed in to: a small box on the logo
                x0, y0, x1, y1 = self._box
                part = self._view.intersected(QRectF(x0, y0, x1 - x0, y1 - y0))
                if not part.isEmpty():
                    sx, sy = shown.width() / dpr / (x1 - x0), shown.height() / dpr / (y1 - y0)
                    mark = QRectF(origin.x() + (part.x() - x0) * sx, origin.y() + (part.y() - y0) * sy, max(2.0, part.width() * sx), max(2.0, part.height() * sy))
                    p.setBrush(QColor(255, 200, 60, 40))
                    p.setPen(QPen(QColor(255, 200, 60), 1.2))
                    p.drawRect(mark)


TOOL_ABOUT = {
    MAGIC: ("wand", "Magic brush (M): paint over the background to take it away. Right button: paint over the logo to keep it.",
            "M"),
    ERASE: ("eraser", "Eraser (E): paint over anything that should go. Right button: paint over anything that should come back.", "E"),
}


def _icon_button(name: str, tip: str, size: int = 40, checkable: bool = False) -> QPushButton:
    """A square button with just a symbol (`name` from icons), the words in its tooltip."""
    button = QPushButton()
    button.setCheckable(checkable)
    button.setAutoDefault(False)
    button.setFixedSize(size, size)
    button.setIconSize(QSize(20, 20))
    button.setToolTip(tip)
    button.setAccessibleName(tip.split("(")[0].split(":")[0].strip())
    button.setCursor(Qt.CursorShape.PointingHandCursor)

    def paint() -> None:
        glyph = QIcon()
        glyph.addPixmap(icons.pixmap(name, T.fg, 20), QIcon.Mode.Normal)
        glyph.addPixmap(icons.pixmap(name, T.title, 20), QIcon.Mode.Normal, QIcon.State.On)
        glyph.addPixmap(icons.pixmap(name, T.disabled_fg, 20), QIcon.Mode.Disabled)
        button.setIcon(glyph)

    T.bind(button, paint)
    T.bind_css(button, lambda: "QPushButton { padding: 0; }" f"QPushButton:checked {{ background: {T.select.name()}; }}")
    return button


FEATHER_STEPS = {1: (1, 1), 2: (1, 2), 3: (2, 3)}  # level -> (pixels trimmed off the outside, pixels of soft rim); level 0 is off


def _glyph(name: str, size: int = 18) -> QLabel:
    """A small symbol to stand where a word would (the name of what a slider sets), following the theme."""
    label = QLabel()
    label.setFixedSize(size + 2, size + 2)
    T.bind(label, lambda: label.setPixmap(icons.pixmap(name, T.fg, size)))
    return label


class Flyout(QObject):
    """A bar that slides out beside a tool button while the pointer is over the button or the bar, and slides away when it leaves. `widgets` go
    in it (a slider, its value, a toggle). Scrolling over the button or the bar calls `wheel(+1 or -1)`. It floats over the dialog (`host`), so the
    tool column stays narrow."""
    SLIDE_MS, LINGER_MS = 140, 260

    def __init__(self, button: QWidget, host: QWidget, widgets: list, width: int, wheel=None, slider: QSlider | None = None):
        super().__init__(button)
        self.button, self.host, self.wheel, self.slider, self.full = button, host, wheel, slider, width
        self.frame = QFrame(host)
        self.frame.setObjectName("flyout")
        T.bind_css(self.frame, lambda: f"QFrame#flyout {{ background: {T.card.name()}; border: 1px solid {T.card_border.name()}; border-radius: 10px; }}")
        self.frame.setFixedHeight(button.height())
        inner = QWidget(self.frame)  # the contents keep their size while the frame is narrower: they are uncovered, not squeezed
        inner.setFixedSize(width, button.height())
        row = QHBoxLayout(inner)
        row.setContentsMargins(10, 0, 10, 0)
        row.setSpacing(8)
        for w in widgets:
            row.addWidget(w)
        self.frame.setFixedWidth(0)
        self.frame.hide()
        self.anim = QVariantAnimation(self)
        self.anim.setDuration(self.SLIDE_MS)
        self.anim.valueChanged.connect(lambda v: self.frame.setFixedWidth(int(v)))
        self.anim.finished.connect(lambda: self.frame.hide() if self.frame.width() == 0 else None)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(self.LINGER_MS)
        self.timer.timeout.connect(self._maybe_close)
        for w in (button, self.frame, *widgets):
            w.installEventFilter(self)

    def _slide(self, to: int) -> None:
        self.anim.stop()
        self.anim.setStartValue(self.frame.width())
        self.anim.setEndValue(to)
        self.anim.start()

    def open(self) -> None:
        self.timer.stop()
        if self.frame.width() >= self.full and self.frame.isVisible():
            return
        self.frame.move(self.button.mapTo(self.host, QPoint(self.button.width() + 4, 0)))
        self.frame.show()
        self.frame.raise_()
        self._slide(self.full)

    def _over(self, widget: QWidget) -> bool:
        return widget.isVisible() and widget.rect().contains(widget.mapFromGlobal(QCursor.pos()))

    def _maybe_close(self) -> None:
        if self._over(self.button) or self._over(self.frame) or (self.slider is not None and self.slider.isSliderDown()):
            self.timer.start()
            return
        self._slide(0)

    def eventFilter(self, obj, event) -> bool:
        kind = event.type()
        if kind == QEvent.Type.Enter and obj is self.button:
            self.open()
        elif kind == QEvent.Type.Enter:
            self.timer.stop()
        elif kind == QEvent.Type.Leave:
            self.timer.start()
        elif kind == QEvent.Type.Wheel and self.wheel is not None:
            delta = event.angleDelta().y()
            if delta:
                self.wheel(1 if delta > 0 else -1)
            event.accept()
            return True
        return False


def trace_logo(image: QImage) -> str:
    """The logo as an SVG document, traced with vtracer, or '' when it cannot be (vtracer missing, nothing found)."""
    if not pl.vectorizer_available():
        return ""
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buf, "PNG"):
        return ""
    png = bytes(buf.data())
    buf.close()
    try:
        svg = pl.vectorize_svg(png)
    except Exception:
        return ""
    return svg if "<path" in svg else ""


def tidy_edges(image: QImage, trim: int, feather: int) -> QImage:
    """`image` with the pale outline trimmed and the rim feathered (platformlogos.clean_edges); the same picture when there is nothing to do."""
    image = image.convertToFormat(QImage.Format.Format_ARGB32)
    stride, h = image.bytesPerLine(), image.height()
    px = bytearray(bytes(image.constBits())[: stride * h])
    if not pl.clean_edges(px, image.width(), h, stride, trim, feather):
        return image
    return QImage(bytes(px), image.width(), h, stride, QImage.Format.Format_ARGB32).copy()


class LogoEditorDialog(FramelessDialog):
    """`image` is the logo as it stands (the plain background already cut away), `original` the picture it came from, same size, which the
    right button of the eraser draws back from. After the dialog was accepted: `image()` is the edited logo, `original()` the picture it was made
    from (both cut down to the logo), `svg()` the logo traced as a vector ('' when that was not possible).

    Two tools and a few symbols. The magic brush (M): left button paints over the background, right button over what to keep. The eraser (E):
    left button erases, right button restores. [ and ] change the brush size, Ctrl+Z undoes, scrolling zooms, the middle button drags, 0 fits.
    The feather button (hover for its slider, or scroll on it) trims the pale outline and softens the rim; off by default. Saving traces the shapes
    as a vector, feathered if it is on. The kept picture is never feathered, so a logo can be edited and saved any number of times."""

    def __init__(self, parent: QWidget, platform: str, image: QImage, original: QImage, where: str = ""):
        super().__init__(parent, f"Platform logo: {platform}{where}", "image", (900, 640), (760, 520))
        self._result = QImage()
        self._source = QImage()
        self._svg = ""
        outer = self.content
        self.canvas = LogoCanvas(image, original, T.dark)
        self.canvas.show_crop = True


        # ---- the tools down the left; the sliders slide out from the buttons they belong to ----
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        left = QVBoxLayout()
        left.setContentsMargins(12, 14, 12, 14)
        left.setSpacing(6)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.tool_help = {}
        self.buttons = {}
        for tool, (icon_name, about, key) in TOOL_ABOUT.items():
            button = _icon_button(icon_name, about, checkable=True)
            button.setProperty("tool", tool)
            self.group.addButton(button)
            left.addWidget(button)
            self.tool_help[tool] = about
            self.buttons[tool] = button
            QShortcut(QKeySequence(key), self, activated=button.click)
        # the magic brush: tolerance (how many shades go with a colour), and whether only what touches goes
        self.tol = QSlider(Qt.Orientation.Horizontal)
        self.tol.setRange(2, 120)
        self.tol.setValue(self.canvas.tolerance)
        self.tol.setToolTip("Tolerance: how different a colour may be from the ones you painted and still go. Higher takes in more shades.")
        self.tol_value = QLabel(str(self.canvas.tolerance))
        self.tol_value.setMinimumWidth(26)
        self.tol.valueChanged.connect(self._tolerance_changed)
        self.touching = _icon_button("link", "Only the touching area: take away only what joins the background you painted, not the same colour elsewhere",
                                     28, checkable=True)
        self.touching.toggled.connect(self._touching_changed)
        self.tol_fly = Flyout(self.buttons[MAGIC], self, [_glyph("sliders"), self.tol, self.tol_value, self.touching], 250,
                              lambda d: self.tol.setValue(self.tol.value() + 4 * d), self.tol)
        # the eraser: brush size
        self.size = QSlider(Qt.Orientation.Horizontal)
        self.size.setRange(2, 80)
        self.size.setValue(self.canvas.brush)
        self.size.setToolTip("Brush size ([ and ] too)")
        self.size_value = QLabel(f"{self.canvas.brush} px")
        self.size_value.setMinimumWidth(40)
        self.size.valueChanged.connect(self._size_changed)
        self.size_fly = Flyout(self.buttons[ERASE], self, [_glyph("brush"), self.size, self.size_value], 230,
                               lambda d: self.size.setValue(self.size.value() + 4 * d), self.size)
        # the feather (off by default): trims the pale outline and softens the rim of the saved vector
        self.feather_btn = _icon_button("feather", "Feather", checkable=True)
        self.feather = QSlider(Qt.Orientation.Horizontal)
        self.feather.setRange(0, len(FEATHER_STEPS))
        self.feather.setToolTip("Feather: trims the pale outline and softens the rim of the saved vector. Click the button to switch off and on.")
        self._feather_last = 1
        self.feather_btn.clicked.connect(lambda: self.feather.setValue(0 if self.feather.value() else self._feather_last))
        self.feather.valueChanged.connect(self._feather_changed)
        self.feather_fly = Flyout(self.feather_btn, self, [_glyph("feather"), self.feather], 170,
                                  lambda d: self.feather.setValue(max(0, min(self.feather.maximum(), self.feather.value() + d))), self.feather)
        self._feather_timer = QTimer(self)  # the preview is redrawn when the slider has been still for a moment (tidying a big logo takes a while)
        self._feather_timer.setSingleShot(True)
        self._feather_timer.setInterval(220)
        self._feather_timer.timeout.connect(self._settled)
        left.addWidget(self.feather_btn)
        left.addStretch(1)
        self.undo_btn = _icon_button("undo", "Undo (Ctrl+Z)")
        self.undo_btn.clicked.connect(self.canvas.undo)
        self.reset_btn = _icon_button("refresh", "Reset: back to how it was when this window opened")
        self.reset_btn.clicked.connect(self.canvas.reset)
        left.addWidget(self.undo_btn)
        left.addWidget(self.reset_btn)
        QShortcut(QKeySequence("Ctrl+Z"), self, activated=self.canvas.undo)
        QShortcut(QKeySequence("["), self, activated=lambda: self.size.setValue(self.size.value() - 4))
        QShortcut(QKeySequence("]"), self, activated=lambda: self.size.setValue(self.size.value() + 4))
        left_box = QWidget()
        left_box.setFixedWidth(64)
        left_box.setLayout(left)
        body.addWidget(left_box)
        body.addWidget(self._vline())
        body.addWidget(self.canvas, 1)
        body.addWidget(self._vline())

        right = QVBoxLayout()
        right.setContentsMargins(14, 14, 14, 14)
        right.setSpacing(4)
        backdrop_row = QHBoxLayout()
        backdrop_row.setSpacing(6)
        self.backdrops = QButtonGroup(self)
        self.backdrops.setExclusive(True)
        for name, icon_name, tip in (("dark", "moon", "Dark backdrop"), ("light", "sun", "Light backdrop"), ("checks", "grid", "Checks: see through")):
            button = _icon_button(icon_name, tip, 36, checkable=True)
            button.setProperty("backdrop", name)
            button.setChecked(name == self.canvas.backdrop)
            self.backdrops.addButton(button)
            backdrop_row.addWidget(button)
        backdrop_row.addStretch(1)
        right.addLayout(backdrop_row)
        self.backdrops.buttonClicked.connect(lambda b: self._backdrop(str(b.property("backdrop"))))
        spacer = hint("PREVIEW, REAL SIZE")
        spacer.setContentsMargins(2, 14, 0, 2)
        right.addWidget(spacer)
        self.preview = PreviewStrip()
        right.addWidget(self.preview)
        right.addStretch(1)
        right_box = QWidget()
        right_box.setFixedWidth(178)
        right_box.setLayout(right)
        body.addWidget(right_box)
        outer.addLayout(body, 1)
        outer.addWidget(hairline())

        # ---- the foot: what the tool does, and the way out ----
        foot = QHBoxLayout()
        foot.setContentsMargins(18, 10, 18, 12)
        foot.setSpacing(8)
        self.status = hint("")
        foot.addWidget(self.status, 1)
        foot.addWidget(cancel_button(self))
        self.use_btn = accent_button("Use this logo")
        self.use_btn.setAutoDefault(False)
        self.use_btn.clicked.connect(self._use)
        foot.addWidget(self.use_btn)
        outer.addLayout(foot)

        self.group.buttonClicked.connect(self._tool_changed)
        self.canvas.settled.connect(self._settled)
        self.canvas.viewChanged.connect(lambda: self.preview.set_view(self.canvas.visible_rect()))
        QShortcut(QKeySequence("0"), self, activated=self.canvas.reset_view)
        self.group.buttons()[0].setChecked(True)
        self._tool_changed()
        self._settled()

    def _vline(self) -> QWidget:
        line = QWidget()
        line.setFixedWidth(1)
        T.bind_css(line, lambda: f"background: {T.card_border.name()};")
        return line

    def _tool_changed(self, *_args) -> None:
        checked = self.group.checkedButton()
        tool = str(checked.property("tool")) if checked is not None else MAGIC
        self.canvas.tool = tool
        note = "" if pl.vectorizer_available() else "  (Install the vtracer package for vector logos.)"
        self.status.setText(f"{self.tool_help.get(tool, '')}  Scroll to zoom, middle button to pan, 0 to fit.{note}")
        self.canvas.update()

    def _settled(self) -> None:
        image = self.canvas.image()
        box = pl.content_box(bytes(image.constBits())[: image.bytesPerLine() * image.height()], image.width(), image.height(), image.bytesPerLine())
        self.canvas.crop_box = box
        self.canvas.update()
        if box is not None and self.feather.value():  # the preview shows the vector's edge, as saved
            image, box = self._feathered(image.copy(box[0], box[1], box[2] - box[0], box[3] - box[1])), (0, 0, box[2] - box[0], box[3] - box[1])
        self.preview.set_image(image, box)
        self.undo_btn.setEnabled(self.canvas.can_undo())

    def _feathered(self, image: QImage) -> QImage:
        """`image` with the feather level on the slider applied (the same picture when it is off). Never used on the kept picture."""
        steps = FEATHER_STEPS.get(self.feather.value())
        return tidy_edges(image, *steps) if steps else image

    def _feather_changed(self, level: int) -> None:
        if level:
            self._feather_last = level
        self.feather_btn.setChecked(level > 0)
        self.feather_btn.setToolTip("Feather: " + (f"level {level} of {self.feather.maximum()}" if level else "off")
                                    + ". Trims the pale outline and softens the rim of the saved vector. Hover for the slider, or scroll here; click to switch off and on.")
        self._feather_timer.start()

    def _tolerance_changed(self, value: int) -> None:
        self.canvas.tolerance = value
        self.tol_value.setText(str(value))
        if self.canvas.strokes:
            self.canvas.refresh_magic()

    def _touching_changed(self, on: bool) -> None:
        self.canvas.connected = on
        if self.canvas.strokes:
            self.canvas.refresh_magic()

    def _size_changed(self, value: int) -> None:
        self.canvas.brush = value
        self.size_value.setText(f"{value} px")
        self.canvas.flash_brush()

    def _backdrop(self, name: str) -> None:
        self.canvas.backdrop = name
        self.canvas.update()

    def _use(self) -> None:
        """Cut to the logo, tidy the rim, trace the vector: then done."""
        result, source = self.canvas.image(), self.canvas.source_image()
        if (box := self.canvas.crop_box) is not None:  # cut both down to the logo, so they stay the same size
            area = QRect(box[0], box[1], box[2] - box[0], box[3] - box[1])
            result, source = result.copy(area), source.copy(area)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._svg = trace_logo(self._feathered(result))  # only the vector gets the feathered rim: the kept picture is exactly what was edited,
        finally:  # because editing it again would trim it again, and a logo saved a few times would wear away
            QApplication.restoreOverrideCursor()
        self._result, self._source = result, source
        self.accept()

    def image(self) -> QImage:
        """The edited logo (cut to the logo, exactly as edited: not trimmed, so editing it again never wears it down), once accepted."""
        return self._result

    def original(self) -> QImage:
        """The picture it was made from, cut to the same size as `image()`: keep it beside the logo so Restore still works later."""
        return self._source

    def svg(self) -> str:
        """The logo traced as a vector ('' when it could not be): the copy the app draws."""
        return self._svg
