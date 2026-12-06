"""Rows and cards for a music app's search and artist pages: a song as a line (cover, title, artist, length, play and more),
and the 'Top result' card. Both are drawn from the app's own widgets and colours (theme.py), like the album tiles."""
from __future__ import annotations

import weakref

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from . import posterart
from .albumview import Cover, IconButton
from .theme import T

SONG_ROW_H = 54


class _PlayBadge(QWidget):
    """A dim wash with a play triangle, laid over a cover while the pointer is on it (so it is plain that the picture plays)."""

    def __init__(self, cover: QWidget) -> None:
        super().__init__(cover)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setGeometry(cover.rect())
        self.hide()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        wash = QPainterPath()
        wash.addRoundedRect(rect, 8, 8)
        p.fillPath(wash, QColor(0, 0, 0, 120))
        r = min(rect.width(), rect.height()) * 0.5 * 0.62
        c = rect.center()
        p.setBrush(QColor(255, 255, 255, 235))
        p.setPen(Qt.PenStyle.NoPen)
        tri = QPainterPath()
        tri.moveTo(c.x() - r * 0.32, c.y() - r * 0.5)
        tri.lineTo(c.x() + r * 0.58, c.y())
        tri.lineTo(c.x() - r * 0.32, c.y() + r * 0.5)
        tri.closeSubpath()
        p.drawPath(tri)


class SongRow(QWidget):
    """One song: a small cover, its title and artist, its length, and (under the pointer) play and more. A click on the cover
    or the play button, or a double-click anywhere, plays it; a right-click opens the menu."""

    play = Signal()
    moreClicked = Signal(object)  # the more button, to pop the menu from
    menuRequested = Signal(object)  # a global QPoint (right-click)

    def __init__(self, title: str, by: str = "", length: str = "", art: str = "", pix: QPixmap | None = None, current: bool = False):
        super().__init__()
        self.art = art  # the cover's address, so the page can fill it in when it arrives
        self._current = current
        self._hover = False
        self.setFixedHeight(SONG_ROW_H)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 0, 8, 0)
        lay.setSpacing(10)
        self.cover = Cover(40)
        self.cover.set_pixmap(pix)
        self.cover.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)  # the row sees the pointer and the clicks
        self._badge = _PlayBadge(self.cover)
        lay.addWidget(self.cover)
        text = QVBoxLayout()
        text.setSpacing(0)
        text.addStretch(1)
        self.title, self.by = QLabel(title), QLabel(by)
        for label in (self.title, self.by):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        text.addWidget(self.title)
        text.addWidget(self.by)
        text.addStretch(1)
        self.by.setVisible(bool(by))
        lay.addLayout(text, 1)
        self.length = QLabel(length)
        self.length.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay.addWidget(self.length)
        ref = weakref.ref(self)
        T.bind(self, lambda: ref() is not None and ref()._style())
        self.play_btn = IconButton("play", "Play", 30, 16, filled=True)
        self.play_btn.clicked.connect(self.play)
        self.more_btn = IconButton("more", "More", 30, 18)
        self.more_btn.clicked.connect(lambda: self.moreClicked.emit(self.more_btn))
        for b in (self.play_btn, self.more_btn):
            b.setVisible(False)
            lay.addWidget(b)

    def _style(self) -> None:
        self.title.setStyleSheet(f"color: {(T.accent_text if self._current else T.title).name()}; "
                                 f"font-weight: {600 if self._current else 500};")
        self.by.setStyleSheet(f"color: {T.fg3.name()}; font-size: 9pt;")
        self.length.setStyleSheet(f"color: {T.fg3.name()}; font-size: 9pt;")

    def set_cover(self, pix: QPixmap | None) -> None:
        self.cover.set_pixmap(pix)

    def set_current(self, on: bool) -> None:
        if on != self._current:
            self._current = on
            self._style()

    def enterEvent(self, event) -> None:
        self._hover = True
        for b in (self.play_btn, self.more_btn):
            b.setVisible(True)
        self.update()
        super().enterEvent(event)

    def mouseMoveEvent(self, event) -> None:
        self._badge.setVisible(self.cover.geometry().contains(event.position().toPoint()))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self._badge.hide()
        for b in (self.play_btn, self.more_btn):
            b.setVisible(False)
        self.update()
        super().leaveEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.play.emit()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.cover.geometry().contains(event.position().toPoint()):
            self.play.emit()
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event) -> None:
        self.menuRequested.emit(event.globalPos())

    def paintEvent(self, _event) -> None:
        if not self._hover:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect().adjusted(0, 1, 0, -1)), 8, 8)
        p.fillPath(path, T.hover)


class TopCard(QWidget):
    """The 'Top result': what the search most likely meant, as one large card with its cover, name and a Play button."""

    opened = Signal()
    played = Signal()

    def __init__(self, title: str, kind: str, sub: str = "", art: str = "", round_cover: bool = False, can_play: bool = True):
        super().__init__()
        self.art = art
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(132)
        self.setMaximumWidth(460)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(16)
        self.cover = Cover(100, circle=round_cover)
        lay.addWidget(self.cover)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addStretch(1)
        self.title = QLabel(title)
        self.title.setWordWrap(True)
        self.kind = QLabel(f"{kind}" + (f"  \u00b7  {sub}" if sub else ""))
        self.kind.setWordWrap(True)
        for label in (self.title, self.kind):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        T.bind_css(self.title, lambda: f"color: {T.title.name()}; font-size: 16pt; font-weight: 700;")
        T.bind_css(self.kind, lambda: f"color: {T.fg2.name()};")
        col.addWidget(self.title)
        col.addWidget(self.kind)
        col.addSpacing(6)
        self.play_btn = IconButton("play", "Play", 38, 18, tone="accent", filled=True)
        self.play_btn.setVisible(can_play)
        self.play_btn.clicked.connect(self.played)
        col.addWidget(self.play_btn, 0, Qt.AlignmentFlag.AlignLeft)
        col.addStretch(1)
        lay.addLayout(col, 1)

    def set_cover(self, pix: QPixmap | None) -> None:
        self.cover.set_pixmap(pix)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.opened.emit()
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect().adjusted(0, 0, -1, -1)), 14, 14)
        p.fillPath(path, T.card)
        p.setPen(QPen(T.card_border, 1))
        p.drawPath(path)


MOOD_W, MOOD_H = 230, 124


class MoodCard(QWidget):
    """A mood or genre as a large card: a three-colour spectrum worked out from its name (the same maths as a recomp's poster
    when it has no picture, see postermath.py), so 'Chill' is always the same colours, and the name across the middle."""

    clicked = Signal()

    def __init__(self, name: str):
        super().__init__()
        self.name = name
        self._hover = False
        self._selected = False
        self.setFixedSize(MOOD_W, MOOD_H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(name)

    def set_selected(self, on: bool) -> None:
        if on != self._selected:
            self._selected = on
            self.update()

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        clip = QPainterPath()
        clip.addRoundedRect(rect, 14, 14)
        p.save()
        p.setClipPath(clip)
        posterart.paint_placeholder(p, rect, self.name)
        if self._hover:
            p.fillRect(rect, QColor(255, 255, 255, 28))
        p.restore()
        if self._selected or self._hover:
            ring = QPainterPath()
            ring.addRoundedRect(rect, 14, 14)
            p.setPen(QPen(QColor(255, 255, 255, 235 if self._selected else 120), 2.5 if self._selected else 1.5))
            p.drawPath(ring)


class MoodStrip(QWidget):
    """A titled row of mood cards that scrolls sideways (the same carousel as a row of albums, with larger cards)."""

    picked = Signal(str, str)  # (name, params)

    def __init__(self, title: str):
        super().__init__()
        self._cards: list[tuple[MoodCard, str]] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 4)
        lay.setSpacing(4)
        self.title = QLabel(title)
        T.bind_css(self.title, lambda: f"color: {T.title.name()}; font-size: 13pt; font-weight: 700;")
        lay.addWidget(self.title)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setFixedHeight(MOOD_H + 24)
        body = QWidget()
        self._row = QHBoxLayout(body)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(12)
        self._row.addStretch(1)
        self.scroll.setWidget(body)
        lay.addWidget(self.scroll)

    def set_moods(self, picks: list[tuple[str, str]]) -> None:
        for card, _p in self._cards:
            card.hide()  # (a visible widget made parentless flashes up as a window)
            card.setParent(None)
            card.deleteLater()
        self._cards = []
        for i, (name, params) in enumerate(picks):
            card = MoodCard(name)
            card.clicked.connect(lambda n=name, p=params: self.picked.emit(n, p))
            self._row.insertWidget(i, card)
            self._cards.append((card, params))

    def select(self, params: str) -> None:
        for card, p in self._cards:
            card.set_selected(p == params)
