"""The hand of cards behind a project, on screen (the geometry and motion are in fanmath).

The projects curation folded behind a project are drawn behind its poster like a hand of cards. A transparent overlay sits above the grid,
as a sibling of the grid's viewport (a child of the viewport would be dragged along when the grid scrolls), so the hand can open wide over
the neighbouring posters without any change to the grid itself; it is clipped so the cards always stay behind the poster they belong to.
While the pointer is on a poster the hand opens; moving onto a card eases it out from the others; a click on it opens that project; the
small pin beside its name bookmarks it, with the same motion as every pin."""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from . import fanmath, motion
from .pinmath import damped
from .pinshape import paint_pin
from .theme import T

OPEN_TAU = 0.085  # seconds: how quickly the hand opens and closes
FOCUS_TAU = 0.10  # and how quickly a card eases out or back
CLOSE_DELAY = 0.14  # the pointer may cross the gap between a poster and a card without the hand closing
RADIUS = 12.0  # the corners of a card, as the posters have them
CAPTION_H, PIN_W, CAPTION_SHOWS = 26.0, 24.0, 0.3  # the name tag over a card in focus; the card is that far out before it appears


@dataclass
class _Hand:
    """How open one project's hand is, and how far out each of its cards is, now and where each is heading."""
    openness: float = 0.0
    open_to: float = 0.0
    focus: list[float] = field(default_factory=lambda: [0.0] * fanmath.MAX_CARDS)
    focus_to: int | None = None


@dataclass(frozen=True)
class Zone:
    rid: str  # the project whose poster the pointer is on, or whose hand
    part: str  # "main" (its poster), "card" (one of its cards) or "pin" (the bookmark pin beside a card's name)
    index: int | None = None  # the card, for the last two


class _Overlay(QWidget):
    """Draws every visible hand. It takes no mouse events: they go to the grid, whose viewport the controller listens to."""

    def __init__(self, controller: "FanController", parent: QWidget) -> None:
        super().__init__(parent)
        self.ctl = controller
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)

    def paintEvent(self, _event) -> None:  # noqa: N802
        ctl = self.ctl
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        order = sorted(ctl.fans, key=lambda rid: rid == ctl.active)  # the open one last: on top of the hands beside it
        for rid in order:
            geo = ctl.geometry(rid)
            if geo is None:
                continue
            main, pivot, rects, kids, poses = geo
            behind = QPainterPath()
            behind.addRect(QRectF(self.rect()))
            poster = QPainterPath()
            poster.addRoundedRect(main, RADIUS, RADIUS)
            p.save()
            p.setClipPath(behind.subtracted(poster))  # (the cards are only ever seen outside the poster: they are behind it)
            for i in sorted(range(len(kids)), key=lambda k: poses[k].z):
                self._card(p, rects[i], pivot, poses[i], ctl.host._rc_pixmap(kids[i]))
            p.restore()
            cap = ctl.caption(rid, geo)
            if cap is not None:
                self._caption(p, *cap)
        p.end()

    @staticmethod
    def _card(p: QPainter, rect: QRectF, pivot: QPointF, pose: fanmath.CardPose, pix) -> None:
        p.save()
        p.translate(pivot.x() + pose.dx, pivot.y() + pose.dy)
        p.rotate(pose.angle)
        p.scale(pose.scale, pose.scale)
        p.translate(-pivot.x(), -pivot.y())
        path = QPainterPath()
        path.addRoundedRect(rect, RADIUS, RADIUS)
        p.fillPath(path.translated(0, 2), QColor(0, 0, 0, 70))  # a little shadow under it
        p.setClipPath(path, Qt.ClipOperation.IntersectClip)
        if pix is not None and not pix.isNull():
            p.drawPixmap(rect, pix, QRectF(0, 0, pix.width(), pix.height()))
        else:
            p.fillRect(rect, T.card)
        if pose.shade > 0:
            p.fillRect(rect, QColor(0, 0, 0, int(255 * pose.shade)))
        p.setClipping(False)
        p.setPen(QPen(QColor(255, 255, 255, 46), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.restore()

    def _caption(self, p: QPainter, pill: QRectF, pin: QRectF, name: str, alpha: float, kid) -> None:
        """The name over the card in focus, with its bookmark pin."""
        host = self.ctl.host
        p.save()
        p.setOpacity(alpha)
        p.setPen(QPen(QColor(255, 255, 255, 60), 1.0))
        p.setBrush(QColor(20, 20, 26, 240))
        p.drawRoundedRect(pill, CAPTION_H / 2, CAPTION_H / 2)
        font = QFont(p.font())
        font.setPointSizeF(9.0)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QColor(255, 255, 255, 235))
        p.drawText(QRectF(pill.left() + 12, pill.top(), pill.width() - PIN_W - 14, pill.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, name)
        on = host.rc_store.is_bookmarked(kid.id)
        pose = host._rc_pin_pose(kid.id)
        pose = damped(pose, 0.45) if pose is not None else None  # (it is a small pin)
        solid = pose.fill >= 0.5 if pose is not None else on
        paint_pin(p, pin.center().x(), pin.center().y(), T.accent if solid else QColor(255, 255, 255, 215), on, 0.8, pose)
        p.restore()


class FanController(QObject):
    """Owns the overlay and the hands' state. `host` is the Recomps page (it supplies the posters, the cards and what a click does)."""

    def __init__(self, host, id_role: int) -> None:
        super().__init__(host)
        self.host = host
        self.id_role = id_role
        self.view = host.rc_list
        self.viewport = self.view.viewport()
        self.overlay = _Overlay(self, self.view)  # a sibling of the viewport, above it
        self.fans: dict[str, object] = {}  # id -> grid item, for the projects that have cards behind them
        self.hands: dict[str, _Hand] = {}  # only for those that are open or moving: the rest are at rest
        self.active = ""
        self.leave_at = 0.0
        self._last = time.monotonic()
        self._cursor = False
        self._timer = motion.frame_timer(self)
        self._timer.timeout.connect(self._tick)
        self.viewport.installEventFilter(self)
        self.view.installEventFilter(self)
        self.view.verticalScrollBar().valueChanged.connect(self._scrolled)
        self._fit()

    # ---- what is on screen ----------------------------------------------------------------------------------
    def forget(self) -> None:
        """The grid is about to be cleared: let go of its items first, so nothing can be asked about one that no longer exists."""
        self.fans = {}
        self.active = ""
        self.hands = {}
        self.leave_at = 0.0
        self._cursor_for(False)

    def rebuild(self) -> None:
        """The grid was filled again: find which projects have cards behind them."""
        self.fans = {}
        for i in range(self.view.count()):
            item = self.view.item(i)
            rid = item.data(self.id_role)
            if self.host._rc_fan_children(rid):
                self.fans[rid] = item
        self.hands = {k: v for k, v in self.hands.items() if k in self.fans}
        if self.active not in self.fans:
            self.active = ""
        self.refresh()

    def refresh(self) -> None:
        self.overlay.update()

    def is_active(self, rid: str) -> bool:
        return rid == self.active

    def _fit(self) -> None:
        self.overlay.setGeometry(self.viewport.geometry())  # (the viewport moves while the grid bounces: so does this)
        self.overlay.raise_()

    def geometry(self, rid: str):
        """(poster, pivot, card rects, cards, poses) for a project on screen, else None."""
        item = self.fans.get(rid)
        host = self.host
        main_project = host._rc_by_id.get(rid)
        if item is None or main_project is None:
            return None
        try:
            cell = self.view.visualItemRect(item)
        except RuntimeError:  # (the item was deleted under us: it is gone, not an error)
            self.fans.pop(rid, None)
            return None
        if not cell.isValid() or not cell.intersects(self.viewport.rect().adjusted(-60, -60, 60, 60)):
            return None
        kids = host._rc_fan_children(rid)
        if not kids:
            return None
        delegate = self.view.itemDelegate()
        main = delegate.poster_rect(cell, main_project)
        pivot = QPointF(main.center().x(), main.bottom())
        rects = [delegate.poster_rect(cell, kid) for kid in kids]
        hand = self.hands.get(rid)
        poses = fanmath.layout(len(kids), hand.openness if hand else 0.0, hand.focus if hand else None)
        return main, pivot, rects, kids, poses

    def caption(self, rid: str, geo):
        """(pill, pin, name, alpha, card) for the name tag over the card furthest out, or None while none is."""
        hand = self.hands.get(rid)
        if hand is None:
            return None
        main, pivot, rects, kids, poses = geo
        i = max(range(len(kids)), key=lambda k: hand.focus[k])
        f = hand.focus[i]
        if f < CAPTION_SHOWS:
            return None
        a = fanmath.corners((rects[i].x(), rects[i].y(), rects[i].width(), rects[i].height()), (pivot.x(), pivot.y()), poses[i])
        top = QPointF((a[0][0] + a[1][0]) / 2, (a[0][1] + a[1][1]) / 2)
        font = QFont(self.view.font())
        font.setPointSizeF(9.0)
        font.setBold(True)
        name = QFontMetricsF(font).elidedText(kids[i].name, Qt.TextElideMode.ElideRight, 190.0)
        width = QFontMetricsF(font).horizontalAdvance(name) + 12 + PIN_W + 12
        view = self.overlay.rect()
        x = min(max(top.x() - width / 2, 4.0), max(4.0, view.width() - width - 4.0))
        y = max(top.y() - CAPTION_H - 6, 4.0)
        pill = QRectF(x, y, width, CAPTION_H)
        pin = QRectF(pill.right() - PIN_W - 4, pill.top(), PIN_W, pill.height())
        return pill, pin, name, min(1.0, (f - CAPTION_SHOWS) / 0.4), kids[i]

    # ---- the pointer ----------------------------------------------------------------------------------------
    def zone(self, pos) -> Zone | None:
        """What the pointer is on: a card or caption pin of the open hand (they are drawn over everything), or a poster that has cards."""
        pt = QPointF(pos)
        rid = self.active
        geo = self.geometry(rid) if rid else None
        if geo is not None:
            main, pivot, rects, kids, poses = geo
            cap = self.caption(rid, geo)
            if cap is not None and cap[0].contains(pt):
                index = kids.index(cap[4])
                return Zone(rid, "pin" if cap[1].contains(pt) else "card", index)
            if main.contains(pt):
                return Zone(rid, "main")
            index = fanmath.hit((pt.x(), pt.y()), [(r.x(), r.y(), r.width(), r.height()) for r in rects], (pivot.x(), pivot.y()), poses)
            if index is not None:
                return Zone(rid, "card", index)
        item = self.view.itemAt(pos)
        if item is not None:
            other = item.data(self.id_role)
            project = self.host._rc_by_id.get(other)
            if other in self.fans and project is not None and self.host.rc_list.itemDelegate().poster_rect(self.view.visualItemRect(item), project).contains(pt):
                return Zone(other, "main")
        return None

    def _moved(self, pos) -> None:
        zone = self.zone(pos)
        if zone is None:
            self._left()
            return
        self.leave_at = 0.0
        if zone.rid != self.active:
            for rid, hand in self.hands.items():  # (the one that was open lets go)
                hand.open_to, hand.focus_to = 0.0, None
            self.active = zone.rid
        hand = self.hands.setdefault(zone.rid, _Hand())
        hand.open_to = 1.0
        hand.focus_to = zone.index if zone.part in ("card", "pin") else None
        self._cursor_for(zone.part in ("card", "pin"))
        self._start()

    def _left(self) -> None:
        self._cursor_for(False)
        if self.active and not self.leave_at:
            self.leave_at = time.monotonic() + CLOSE_DELAY
            self._start()

    def _cursor_for(self, pointing: bool) -> None:
        if pointing and not self._cursor:
            self.viewport.setCursor(Qt.CursorShape.PointingHandCursor)
        elif not pointing and self._cursor:
            self.viewport.unsetCursor()
        self._cursor = pointing

    def _scrolled(self, *_a) -> None:
        self.overlay.update()
        if self.viewport.underMouse():
            self._moved(self.viewport.mapFromGlobal(QCursor.pos()))

    # ---- motion ---------------------------------------------------------------------------------------------
    def _start(self) -> None:
        self._last = time.monotonic() if not self._timer.isActive() else self._last
        if not self._timer.isActive():
            self._timer.start(motion.frame_ms(self.view))

    def _tick(self) -> None:
        now = time.monotonic()
        dt, self._last = min(now - self._last, 0.05), now
        if self.leave_at and now >= self.leave_at:
            for hand in self.hands.values():
                hand.open_to, hand.focus_to = 0.0, None
            self.leave_at = 0.0
        animate = motion.on()
        busy = False
        for rid, hand in list(self.hands.items()):
            if animate:
                hand.openness = fanmath.approach(hand.openness, hand.open_to, dt, OPEN_TAU)
            else:
                hand.openness = hand.open_to
            moving = not fanmath.settled(hand.openness, hand.open_to)
            for i in range(len(hand.focus)):
                goal = 1.0 if hand.focus_to == i else 0.0
                hand.focus[i] = fanmath.approach(hand.focus[i], goal, dt, FOCUS_TAU) if animate else goal
                moving = moving or not fanmath.settled(hand.focus[i], goal)
            if not moving and hand.open_to == 0.0 and not any(hand.focus):
                del self.hands[rid]  # (back at rest: nothing to remember)
            busy = busy or moving
        if self.active and self.active not in self.hands and not self.leave_at:
            self.active = ""
        self.overlay.update()
        if not busy and not self.leave_at:
            self._timer.stop()

    # ---- events ---------------------------------------------------------------------------------------------
    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        kind = event.type()
        if obj is self.view:
            if kind in (QEvent.Type.Resize, QEvent.Type.Show):
                self._fit()
            return False
        if obj is not self.viewport:
            return False
        if kind in (QEvent.Type.Move, QEvent.Type.Resize):
            self._fit()
        elif kind == QEvent.Type.MouseMove:
            self._moved(event.position().toPoint())
        elif kind == QEvent.Type.Leave:
            self._left()
        elif kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick) \
                and event.button() == Qt.MouseButton.LeftButton:
            zone = self.zone(event.position().toPoint())
            if zone is not None and zone.part in ("card", "pin"):
                if kind == QEvent.Type.MouseButtonRelease:
                    self._activate(zone)
                return True  # (it is the card's click, not the poster under it)
        return False

    def _activate(self, zone: Zone) -> None:
        kids = self.host._rc_fan_children(zone.rid)
        if zone.index is None or zone.index >= len(kids):
            return
        kid = kids[zone.index]
        if zone.part == "pin":
            self.host._rc_toggle_bookmark(kid.id)
        else:
            self.host._rc_show_detail(kid.id)
