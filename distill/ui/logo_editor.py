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

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QImage, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget)

from .. import platformlogos as pl
from .frameless import FramelessDialog, hairline
from .theme import T
from .games_widgets import LOGO_BOX
from .widgets import accent_button, cancel_button, hint

WAND, ERASE, RESTORE, MAGIC_BG, MAGIC_KEEP = "wand", "erase", "restore", "magic-bg", "magic-keep"
MAGIC = (MAGIC_BG, MAGIC_KEEP)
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
        self.tool, self.tolerance, self.brush, self.connected = MAGIC_BG, pl.BG_NEAR, 12, False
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
        radius = max(1, self.brush // 2)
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
            changed |= pl.paint_circle(self.px, self.original, self.w, self.h, self.stride, x, y, radius, self.tool == RESTORE)
        self._last = to
        return changed

    def mousePressEvent(self, event) -> None:
        if event.button() in (Qt.MouseButton.MiddleButton, Qt.MouseButton.RightButton):  # drag with the middle or right button to pan
            self._pan = (event.position(), QPointF(self.centre))
            self.setCursor(QCursor(Qt.CursorShape.ClosedHandCursor))
            return
        if event.button() != Qt.MouseButton.LeftButton or (at := self._at(event.position())) is None:
            return
        self._before = self._state()
        self._last = None
        if self.tool in MAGIC:
            self._open = (self.tool, [], set())
            self._dab(at)
        elif self.tool == WAND:
            if pl.remove_colour(self.px, self.w, self.h, self.stride, at[0], at[1], self.tolerance, self.connected):
                self._lock_in()
                self._push(self._before)
                self._rebuild()
                self.settled.emit()
        else:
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
        if at is not None and event.buttons() & Qt.MouseButton.LeftButton:
            if self._open is not None:
                self._dab(at)
            elif self.tool in (ERASE, RESTORE) and self._stroke(at):
                self._edited = True
                self._rebuild()
        self.setCursor(QCursor(Qt.CursorShape.CrossCursor if at is not None else Qt.CursorShape.ArrowCursor))
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        if self._pan is not None and event.button() in (Qt.MouseButton.MiddleButton, Qt.MouseButton.RightButton):
            self._pan = None
            return
        self._last = None
        if self._open is not None:  # a magic stroke is done: work the whole picture out again with it
            kind, path, pixels = self._open
            self._open = None
            self.strokes.append((kind, path, max(1, self.brush // 2), sorted(pixels)))
            self._push(self._before)
            self.refresh_magic()
        elif self.tool in (ERASE, RESTORE) and self._edited:
            self._edited = False
            self._lock_in()
            self._push(self._before)
            self.settled.emit()
        self._before = None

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
        marks = list(self.strokes) + ([(self._open[0], self._open[1], max(1, self.brush // 2), [])] if self._open is not None else [])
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
        if self.tool != WAND and self._pan is None and self._hover is not None and self._at(self._hover) is not None:  # the brush, as a ring
            p.setBrush(Qt.BrushStyle.NoBrush)
            colour = {MAGIC_BG: QColor(255, 90, 90), MAGIC_KEEP: QColor(90, 230, 120), RESTORE: QColor(255, 255, 255)}.get(self.tool, QColor(255, 200, 90))
            p.setPen(QPen(colour, 1.5))
            r = max(1, self.brush // 2) * scale
            p.drawEllipse(self._hover, r, r)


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


TOOLS = (  # (tool, button text, shortcut, what it does)
    (MAGIC_BG, "−  Background", "B", "Paint over the background, and any of it left inside the logo. Everything of about those colours goes."),
    (MAGIC_KEEP, "+  Keep", "K", "Paint over the logo. Its colours stay; a colour that is in both only goes where it joins the background."),
    (WAND, "Click colour", "W", "Click a colour to take every pixel of about that colour away."),
    (ERASE, "Erase", "E", "Paint over anything that should go."),
    (RESTORE, "Restore", "R", "Paint over anything that should come back, as it was in the picture."),
)


class LogoEditorDialog(FramelessDialog):
    """`image` is the logo as it stands (the plain background already cut away), `original` the picture it came from, same size, which
    '+' draws back from. `image()` is the edited result once the dialog was accepted.

    Laid out like a picture editor: the tools down the left, the options for the tool in use along the top, the picture in the middle, and
    the backdrop and a real-size preview on the right. B, K, W, E, R pick a tool, [ and ] change the brush size, Ctrl+Z undoes. Scrolling zooms
    the picture (the preview shows where, with a small box), the middle or right button drags it, 0 fits it again. 'Crop to the logo' (on by default)
    cuts the saved picture down to the box around what is left, shown as a dashed outline."""

    def __init__(self, parent: QWidget, platform: str, image: QImage, original: QImage, where: str = ""):
        super().__init__(parent, f"Platform logo: {platform}{where}", "image", (940, 660), (780, 540))
        self._result = QImage()
        self._source = QImage()
        outer = self.content
        self.canvas = LogoCanvas(image, original, T.dark)

        # ---- the options bar: what the tool in use takes ----
        bar = QHBoxLayout()
        bar.setContentsMargins(18, 10, 18, 10)
        bar.setSpacing(10)
        self.tool_name = QLabel("")
        self.tool_name.setMinimumWidth(110)
        self.tol_label = QLabel("Tolerance")
        self.tol = QSlider(Qt.Orientation.Horizontal)
        self.tol.setRange(2, 120)
        self.tol.setValue(self.canvas.tolerance)
        self.tol.setFixedWidth(150)
        self.tol.setToolTip("How different a colour may be from the ones you painted or clicked and still go. Higher takes in more shades.")
        self.tol_value = QLabel(str(self.canvas.tolerance))
        self.tol_value.setMinimumWidth(26)
        self.tol.valueChanged.connect(self._tolerance_changed)
        self.touching = QCheckBox("Only the touching area")
        self.touching.setToolTip("Take away only what joins the background you painted or the patch you click, not the same colour elsewhere")
        self.touching.toggled.connect(self._touching_changed)
        self.size_label = QLabel("Brush size")
        self.size = QSlider(Qt.Orientation.Horizontal)
        self.size.setRange(2, 80)
        self.size.setValue(self.canvas.brush)
        self.size.setFixedWidth(150)
        self.size.setToolTip("[ and ] make the brush smaller and bigger")
        self.size_value = QLabel(f"{self.canvas.brush} px")
        self.size_value.setMinimumWidth(40)
        self.size.valueChanged.connect(self._size_changed)
        bar.addWidget(self.tool_name)
        for w in (self.tol_label, self.tol, self.tol_value, self.touching, self.size_label, self.size, self.size_value):
            bar.addWidget(w)
        bar.addStretch(1)
        outer.addLayout(bar)
        outer.addWidget(hairline())

        # ---- the body: tools | picture | backdrop and preview ----
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        left = QVBoxLayout()
        left.setContentsMargins(14, 14, 14, 14)
        left.setSpacing(4)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.tool_help = {}
        for i, (tool, text, key, about) in enumerate(TOOLS):
            if i in (0, 2):
                left.addWidget(hint("MAGIC BRUSH" if i == 0 else "MANUAL"))
                left.itemAt(left.count() - 1).widget().setContentsMargins(2, 6 if i else 0, 0, 2)
            button = QPushButton(text)
            button.setCheckable(True)
            button.setAutoDefault(False)
            button.setMinimumHeight(36)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip(f"{about}  ({key})")
            button.setProperty("tool", tool)
            T.bind_css(button, lambda: "QPushButton { text-align: left; padding-left: 14px; }"
                                       f"QPushButton:checked {{ background: {T.select.name()}; color: {T.title.name()}; }}")
            self.group.addButton(button)
            left.addWidget(button)
            self.tool_help[tool] = about
            QShortcut(QKeySequence(key), self, activated=button.click)
        left.addStretch(1)
        self.undo_btn = QPushButton("Undo")
        self.undo_btn.setAutoDefault(False)
        self.undo_btn.setMinimumHeight(32)
        self.undo_btn.setToolTip("Ctrl+Z")
        self.undo_btn.clicked.connect(self.canvas.undo)
        self.reset_btn = QPushButton("Reset")
        self.reset_btn.setAutoDefault(False)
        self.reset_btn.setMinimumHeight(32)
        self.reset_btn.setToolTip("Back to how it was when this window opened")
        self.reset_btn.clicked.connect(self.canvas.reset)
        left.addWidget(self.undo_btn)
        left.addWidget(self.reset_btn)
        QShortcut(QKeySequence("Ctrl+Z"), self, activated=self.canvas.undo)
        QShortcut(QKeySequence("["), self, activated=lambda: self.size.setValue(self.size.value() - 4))
        QShortcut(QKeySequence("]"), self, activated=lambda: self.size.setValue(self.size.value() + 4))
        left_box = QWidget()
        left_box.setFixedWidth(176)
        left_box.setLayout(left)
        body.addWidget(left_box)
        body.addWidget(self._vline())
        body.addWidget(self.canvas, 1)
        body.addWidget(self._vline())

        right = QVBoxLayout()
        right.setContentsMargins(14, 14, 14, 14)
        right.setSpacing(4)
        right.addWidget(hint("BACKDROP"))
        self.backdrops = QButtonGroup(self)
        self.backdrops.setExclusive(True)
        for name, text in (("dark", "Dark"), ("light", "Light"), ("checks", "Checks")):
            button = QPushButton(text)
            button.setCheckable(True)
            button.setAutoDefault(False)
            button.setMinimumHeight(30)
            button.setProperty("backdrop", name)
            button.setChecked(name == self.canvas.backdrop)
            T.bind_css(button, lambda: "QPushButton { text-align: left; padding-left: 14px; }"
                                       f"QPushButton:checked {{ background: {T.select.name()}; color: {T.title.name()}; }}")
            self.backdrops.addButton(button)
            right.addWidget(button)
        self.backdrops.buttonClicked.connect(lambda b: self._backdrop(str(b.property("backdrop"))))
        spacer = hint("PREVIEW, REAL SIZE")
        spacer.setContentsMargins(2, 14, 0, 2)
        right.addWidget(spacer)
        self.preview = PreviewStrip()
        right.addWidget(self.preview)
        crop_head = hint("SAVING")
        crop_head.setContentsMargins(2, 14, 0, 2)
        right.addWidget(crop_head)
        self.crop = QCheckBox("Crop to the logo")
        self.crop.setChecked(True)
        self.crop.setToolTip("Cut the picture down to the box around what is left (the dashed outline) when the logo is saved. "
                             "Anything outside it can no longer be brought back with Restore.")
        self.crop.toggled.connect(self._crop_toggled)
        right.addWidget(self.crop)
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
        tool = str(checked.property("tool")) if checked is not None else MAGIC_BG
        self.canvas.tool = tool
        self.tool_name.setText(checked.text().replace("  ", " ") if checked is not None else "")
        for w in (self.tol_label, self.tol, self.tol_value, self.touching):
            w.setVisible(tool in (WAND, *MAGIC))
        for w in (self.size_label, self.size, self.size_value):
            w.setVisible(tool != WAND)
        self.status.setText(f"{self.tool_help.get(tool, '')}  Scroll to zoom, drag with the middle or right button to pan, 0 to fit.")
        self.canvas.update()

    def _settled(self) -> None:
        image = self.canvas.image()
        box = pl.content_box(bytes(image.constBits())[: image.bytesPerLine() * image.height()], image.width(), image.height(), image.bytesPerLine())
        self.canvas.crop_box = box
        self.canvas.update()
        self.preview.set_image(image, box)
        self.undo_btn.setEnabled(self.canvas.can_undo())

    def _crop_toggled(self, on: bool) -> None:
        self.canvas.show_crop = on
        self.canvas.update()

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
        self.canvas.update()

    def _backdrop(self, name: str) -> None:
        self.canvas.backdrop = name
        self.canvas.update()

    def _use(self) -> None:
        self._result, self._source = self.canvas.image(), self.canvas.source_image()
        if self.crop.isChecked() and (box := self.canvas.crop_box) is not None:  # cut both down to the logo, so they stay the same size
            area = QRect(box[0], box[1], box[2] - box[0], box[3] - box[1])
            self._result, self._source = self._result.copy(area), self._source.copy(area)
        self.accept()

    def image(self) -> QImage:
        """The edited logo (cropped to the logo if that was ticked), once the dialog was accepted."""
        return self._result

    def original(self) -> QImage:
        """The picture it was made from, cut to the same size as `image()`: keep it beside the logo so Restore still works later."""
        return self._source
