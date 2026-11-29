"""The list behind a game's poster, for a game that has several projects.

The grid shows one poster per game. When more than one project plays that game, the poster carries a count ("3 recomps") and a click
opens this list beside it: the recommended project first, then the others, each with its cover, its name, what it offers (how far
along it is, the Steam Deck, 60 FPS, widescreen...), whether it is new or has an update, and the bookmark pin. Clicking a row opens
that project's page; the arrow keys and Enter do the same. It is a popup, so a click anywhere else (or Esc) puts it away. It is drawn as
one of the app's cards (opaque, the same fill, outline and corners) and eases in and out unless animations are turned off in Settings."""
from __future__ import annotations

import time

from PySide6.QtCore import QEasingCurve, QPoint, QRect, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetricsF, QGuiApplication, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QFrame, QLabel, QScrollArea, QVBoxLayout, QWidget

from .. import recomps as rc
from . import motion
from .pinmath import damped
from .pinshape import paint_pin
from .posterart import paint_placeholder
from .theme import T

WIDTH = 440  # the card; the window is a little wider all round, for the shadow
SHADOW = 16
RADIUS = 14.0  # the same corners as every card in the app
IN_MS, OUT_MS, RISE = 170, 110, 10  # easing in (and how far it rises into place), easing out
ROW_H = 76
VISIBLE_ROWS = 6  # more than this and the list scrolls
COVER_W, COVER_H = 46, 60
PAD = 12.0
PIN_BOX = 28.0
CHIP_H = 18.0
COMPLETENESS = {"playable": "Playable", "mostly": "Mostly playable", "partial": "Partly playable", "wip": "Work in progress"}


def summary(r: rc.Recomp) -> str:
    """What a project says about itself in a few words, for the line under its name."""
    parts = [COMPLETENESS[r.completeness]] if r.completeness in COMPLETENESS else []
    if r.deck in ("verified", "works"):
        parts.append("Steam Deck")
    parts += [rc.FEATURE_LABELS[kind] for kind, _note in r.features if kind in rc.FEATURE_LABELS]
    return " · ".join(parts)


def facts(r: rc.Recomp) -> str:
    """The third line: how it is doing as a project."""
    parts = []
    if r.score > 0:
        parts.append(f"★ {r.score:.1f}")
    if r.stars:
        parts.append(f"{r.stars:,} stars")
    if r.updated:
        parts.append(f"updated {r.updated}")
    return " · ".join(parts)


def kind_text(r: rc.Recomp) -> str:
    return " / ".join(rc.kinds_of(r))


def cursor_pos() -> QPoint:
    return QCursor.pos()


class _Rows(QWidget):
    """The rows themselves, drawn by hand (a hand of a dozen projects is a dozen rows, not a dozen widgets)."""

    def __init__(self, picker: "GroupPicker") -> None:
        super().__init__()
        self.picker = picker
        self.cur = 0
        self.setMouseTracking(True)
        self.setFixedHeight(len(picker.members) * ROW_H)

    # ---- where things are -----------------------------------------------------------------------------------
    def row_rect(self, i: int) -> QRectF:
        return QRectF(0, i * ROW_H, self.width(), ROW_H)

    def pin_rect(self, i: int) -> QRectF:
        return QRectF(self.width() - PAD - PIN_BOX, i * ROW_H + (ROW_H - PIN_BOX) / 2, PIN_BOX, PIN_BOX)

    def row_at(self, y: float) -> int | None:
        i = int(y // ROW_H)
        return i if 0 <= i < len(self.picker.members) else None

    def go(self, i: int) -> None:
        self.cur = max(0, min(len(self.picker.members) - 1, i))
        self.picker.scroll_to(self.cur)
        self.update()

    # ---- the pointer ----------------------------------------------------------------------------------------
    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position()
        i = self.row_at(pos.y())
        if i is not None and i != self.cur:
            self.cur = i
            self.update()
        over_pin = i is not None and self.pin_rect(i).contains(pos)
        self.setCursor(Qt.CursorShape.ArrowCursor if over_pin else Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position()
        i = self.row_at(pos.y())
        if i is None:
            return
        if self.pin_rect(i).contains(pos):
            self.picker.toggle_pin(i)
        else:
            self.picker.choose(i)

    # ---- drawing --------------------------------------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        host = self.picker.host
        bookmarks = host.rc_store.bookmarks()
        dirty = QRectF(event.rect())
        for i, r in enumerate(self.picker.members):
            row = self.row_rect(i)
            if not row.intersects(dirty):
                continue
            self._row(p, i, r, row, host._rc_state(r, bookmarks), r.id in bookmarks, host)
        p.end()

    def _row(self, p: QPainter, i: int, r: rc.Recomp, row: QRectF, state: dict, bookmarked: bool, host) -> None:
        if i == self.cur:
            fill = QColor(T.accent)
            fill.setAlpha(30)
            p.setPen(QPen(T.accent, 1.5))
            p.setBrush(fill)
            p.drawRoundedRect(row.adjusted(6, 3, -6, -3), 10, 10)
        cover = QRectF(row.x() + PAD + 6, row.y() + (ROW_H - COVER_H) / 2, COVER_W, COVER_H)
        self._cover(p, cover, host._rc_pixmap(r), r.game)
        x = cover.right() + 12
        right = self.pin_rect(i).left() - 8
        chips = self._chips(i, state)
        small = QFont(self.font())
        small.setPointSizeF(9.0)
        small.setBold(True)
        chip_fm = QFontMetricsF(small)
        chips_w = sum(chip_fm.horizontalAdvance(text) + 14 + 4 for text, _c in chips)
        name_font = QFont(self.font())
        name_font.setBold(True)
        name_fm = QFontMetricsF(name_font)
        name = name_fm.elidedText(r.name, Qt.TextElideMode.ElideRight, max(40.0, right - x - chips_w))
        top = row.y() + 11
        p.setFont(name_font)
        p.setPen(T.title)
        p.drawText(QRectF(x, top, right - x, 20), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), name)
        cx = x + name_fm.horizontalAdvance(name) + 8
        p.setFont(small)
        for text, colour in chips:
            w = chip_fm.horizontalAdvance(text) + 14
            box = QRectF(cx, top + 1, w, CHIP_H)
            tint = QColor(colour)
            tint.setAlpha(36)
            p.setPen(QPen(colour, 1.0))
            p.setBrush(tint)
            p.drawRoundedRect(box, CHIP_H / 2, CHIP_H / 2)
            p.setPen(colour)
            p.drawText(box, int(Qt.AlignmentFlag.AlignCenter), text)
            cx += w + 4
        body = QFont(self.font())
        body.setPointSizeF(9.0)
        p.setFont(body)
        body_fm = QFontMetricsF(body)
        lines = [(f"{kind_text(r)} · {summary(r)}" if summary(r) else kind_text(r), T.fg2), (facts(r), T.fg3)]
        y = top + 22
        for text, colour in lines:
            if text:
                p.setPen(colour)
                p.drawText(QRectF(x, y, right - x, 17), int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                           body_fm.elidedText(text, Qt.TextElideMode.ElideRight, right - x))
            y += 17
        self._pin(p, i, r, bookmarked, host)

    @staticmethod
    def _chips(i: int, state: dict) -> list[tuple[str, QColor]]:
        chips = []
        if i == 0:
            chips.append(("Recommended", T.accent_text))
        if state.get("update"):
            chips.append(("Update", T.warn))
        elif state.get("news"):
            chips.append(("New", T.accent_text))
        return chips

    @staticmethod
    def _cover(p: QPainter, box: QRectF, pix, title: str) -> None:
        path = QPainterPath()
        path.addRoundedRect(box, 7, 7)
        p.save()
        p.setClipPath(path)
        if pix is not None and not pix.isNull():
            dpr = pix.devicePixelRatio() or 1.0
            pw, ph = pix.width() / dpr, pix.height() / dpr
            k = max(box.width() / pw, box.height() / ph)  # the picture fills the little frame (a wide box front is trimmed at the sides)
            w, h = pw * k, ph * k
            p.drawPixmap(QRectF(box.center().x() - w / 2, box.center().y() - h / 2, w, h), pix, QRectF(0, 0, pix.width(), pix.height()))
        else:
            paint_placeholder(p, box, title, compact=True)
        p.restore()
        p.setPen(QPen(T.card_border, 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)

    def _pin(self, p: QPainter, i: int, r: rc.Recomp, bookmarked: bool, host) -> None:
        box = self.pin_rect(i)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(T.input)
        p.drawEllipse(box)
        pose = host._rc_pin_pose(r.id)
        pose = damped(pose, 0.45) if pose is not None else None  # (it is a small pin)
        solid = pose.fill >= 0.5 if pose is not None else bookmarked
        paint_pin(p, box.center().x(), box.center().y(), T.accent if solid else T.fg2, bookmarked, 0.8, pose)


class _Ghost(QWidget):
    """A picture of the list as it closed, left in its place to fade away. (A popup is put away by Qt the moment it is clicked off, so the
    fade belongs to this picture, which takes no clicks and no focus.)"""

    def __init__(self, host, pix: QPixmap, pos) -> None:
        super().__init__(host, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint
                         | Qt.WindowType.WindowTransparentForInput | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.pix = pix
        dpr = pix.devicePixelRatio() or 1.0
        self.setFixedSize(round(pix.width() / dpr), round(pix.height() / dpr))
        self.move(pos)
        self.setWindowOpacity(1.0)
        self.show()
        self._anim = QVariantAnimation(self, duration=OUT_MS, startValue=1.0, endValue=0.0, easingCurve=QEasingCurve.Type.InCubic)
        self._anim.valueChanged.connect(lambda v: self.setWindowOpacity(float(v)))
        self._anim.finished.connect(self.deleteLater)
        self._anim.start()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.drawPixmap(0, 0, self.pix)
        p.end()


class GroupPicker(QFrame):
    """The popup. `host` is the Recomps page; `members` are the game's projects, the recommended one first."""

    def __init__(self, host, game: str, members: list[rc.Recomp]) -> None:
        super().__init__(host, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.host = host
        self.members = members
        self._ghosted = False
        self.anchor = QRect()  # the poster it opened beside, on screen
        self._ease: QVariantAnimation | None = None
        self.setObjectName("groupPicker")
        self.setFixedWidth(WIDTH + 2 * SHADOW)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(SHADOW + 1, SHADOW + 1, SHADOW + 1, SHADOW + 8)
        lay.setSpacing(0)
        title = QLabel(game)
        title.setStyleSheet(f"color: {T.title.name()}; font-size: 12pt; font-weight: 700; padding: 14px 18px 0 18px;")
        title.setWordWrap(True)
        sub = QLabel(f"{len(members)} projects play this game. Pick one to see its page.")
        sub.setStyleSheet(f"color: {T.fg3.name()}; font-size: 9pt; padding: 2px 18px 8px 18px;")
        lay.addWidget(title)
        lay.addWidget(sub)
        self.rows = _Rows(self)
        self.area = QScrollArea()
        self.area.setFrameShape(QFrame.Shape.NoFrame)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area.setWidgetResizable(True)
        self.area.setWidget(self.rows)
        self.area.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.area.viewport().setStyleSheet("background: transparent;")
        self.area.setFixedHeight(min(len(members), VISIBLE_ROWS) * ROW_H)
        self.area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        lay.addWidget(self.area)
        hint = QLabel("↑ ↓ to move   ·   Enter to open   ·   B to bookmark   ·   Esc to close")
        hint.setStyleSheet(f"color: {T.fg3.name()}; font-size: 9pt; padding: 6px 18px 4px 18px;")
        lay.addWidget(hint)

    # ---- the card -------------------------------------------------------------------------------------------
    def paintEvent(self, _event) -> None:  # noqa: N802
        """An opaque card like the others in the app (the theme's card fill and outline), over a soft shadow."""
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        card = QRectF(self.rect()).adjusted(SHADOW, SHADOW, -SHADOW, -SHADOW)
        p.setPen(Qt.PenStyle.NoPen)
        for k in range(1, 9):  # the shadow: a few faint layers, each a little larger, a little lower
            grow = k * 1.5
            p.setBrush(QColor(0, 0, 0, 9))
            p.drawRoundedRect(card.adjusted(-grow, -grow + 4, grow, grow + 4), RADIUS + grow, RADIUS + grow)
        fill = QColor(T.card)
        fill.setAlpha(255)
        p.setPen(QPen(T.card_border, 1.0))
        p.setBrush(fill)
        p.drawRoundedRect(card.adjusted(0.5, 0.5, -0.5, -0.5), RADIUS, RADIUS)
        p.end()

    # ---- what a row does ------------------------------------------------------------------------------------
    def choose(self, i: int) -> None:
        if not 0 <= i < len(self.members):
            return
        rid = self.members[i].id
        self.close()
        self.host._rc_show_detail(rid)

    def toggle_pin(self, i: int) -> None:
        if 0 <= i < len(self.members):
            self.host._rc_toggle_bookmark(self.members[i].id)
            self.rows.update()

    def refresh(self) -> None:
        self.rows.update()

    def scroll_to(self, i: int) -> None:
        self.area.ensureVisible(0, i * ROW_H + ROW_H // 2, 0, ROW_H // 2 + 4)

    # ---- the keyboard ---------------------------------------------------------------------------------------
    def keyPressEvent(self, event) -> None:  # noqa: N802
        key = event.key()
        if key == Qt.Key.Key_Down:
            self.rows.go(self.rows.cur + 1)
        elif key == Qt.Key.Key_Up:
            self.rows.go(self.rows.cur - 1)
        elif key == Qt.Key.Key_Home:
            self.rows.go(0)
        elif key == Qt.Key.Key_End:
            self.rows.go(len(self.members) - 1)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.choose(self.rows.cur)
        elif key == Qt.Key.Key_B:
            self.toggle_pin(self.rows.cur)
        elif key == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        if getattr(self.host, "_rc_group_picker", None) is self:
            self.host._rc_group_picker = None
        if self.anchor.contains(cursor_pos()):  # put away with the pointer on its own poster: that click was the poster being clicked again
            self.host._rc_group_click_closed = (self.members[0].id, time.monotonic())
        if self._ease is not None:
            self._ease.stop()
        if motion.on() and self.isVisible() and not self._ghosted:
            self._ghosted = True
            _Ghost(self.host, self.grab(), self.pos())  # (it fades out where the list was, while the list itself is gone at once)
        super().closeEvent(event)

    # ---- where it appears -----------------------------------------------------------------------------------
    def show_beside(self, anchor: QRect) -> None:
        """Open it next to the poster: to its right if there is room, else to its left, level with the poster's top and kept on screen."""
        self.anchor = anchor
        self.adjustSize()
        w, h = self.width() - 2 * SHADOW, self.sizeHint().height() - 2 * SHADOW  # (the card: the shadow may hang off the screen)
        screen = QGuiApplication.screenAt(anchor.center()) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry() if screen is not None else QRect(0, 0, 1920, 1080)
        x = anchor.right() + 12
        if x + w > area.right():
            x = anchor.left() - 12 - w
        if x < area.left():
            x = max(area.left() + 8, min(anchor.center().x() - w // 2, area.right() - w - 8))
        y = max(area.top() + 8, min(anchor.top(), area.bottom() - h - 8))
        home = QRect(int(x) - SHADOW, int(y) - SHADOW, 0, 0).topLeft()
        self.move(home)
        if motion.on():  # it fades in as it rises into place
            self.setWindowOpacity(0.0)
            self.move(home.x(), home.y() + RISE)
        self.show()
        self.setFocus()
        self.activateWindow()
        if motion.on():
            self._ease = QVariantAnimation(self, duration=IN_MS, startValue=0.0, endValue=1.0, easingCurve=QEasingCurve.Type.OutCubic)
            self._ease.valueChanged.connect(lambda v: (self.setWindowOpacity(float(v)), self.move(home.x(), home.y() + round((1.0 - float(v)) * RISE))))
            self._ease.finished.connect(lambda: (self.setWindowOpacity(1.0), self.move(home)))
            self._ease.start()
