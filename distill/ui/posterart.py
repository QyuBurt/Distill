"""Paints the poster for a project that has no picture (the colours come from postermath): a spectrum gradient made from the letters of its
title, and the title in the display face in the middle."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QLinearGradient, QPainter, QPen, QPixmap

from . import postermath
from .theme import T

MAX_PT, MIN_PT = 26.0, 9.0


def _colour(h: float, s: float, v: float, alpha: int = 255) -> QColor:
    c = QColor.fromHsvF((h % 360.0) / 360.0, max(0.0, min(1.0, s)), max(0.0, min(1.0, v)))
    c.setAlpha(alpha)
    return c


def _background(p: QPainter, rect: QRectF, style: postermath.PosterStyle) -> None:
    a = math.radians(style.angle)
    d = QPointF(math.cos(a), math.sin(a))
    half = (abs(d.x()) * rect.width() + abs(d.y()) * rect.height()) / 2.0  # so the first and last colours reach the corners
    mid = rect.center()
    grad = QLinearGradient(QPointF(mid.x() - d.x() * half, mid.y() - d.y() * half), QPointF(mid.x() + d.x() * half, mid.y() + d.y() * half))
    for pos, h, s, v in style.stops:
        grad.setColorAt(pos, _colour(h, s, v))
    p.fillRect(rect, QBrush(grad))


def _fit(font: QFont, text: str, width: float, height: float) -> tuple[QFont, QRectF]:
    """The largest size of the face at which the title, wrapped, fits the box (a word never split in two unless it has to be at the smallest)."""
    flags = int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap)
    size = MAX_PT
    while True:
        font.setPointSizeF(size)
        fm = QFontMetricsF(font)
        widest = max((fm.horizontalAdvance(w) for w in text.split()), default=0.0)
        box = fm.boundingRect(QRectF(0, 0, width, 10000), flags, text)
        if (widest <= width and box.height() <= height) or size <= MIN_PT:
            return font, box
        size -= 1.0


def paint_placeholder(p: QPainter, rect: QRectF, title: str, compact: bool = False) -> None:
    """Draw the poster in `rect`. The caller clips to the poster's rounded corners. `compact` is for a small thumbnail: initials, not the title."""
    style = postermath.style_for(title)
    p.save()
    p.setClipRect(rect, Qt.ClipOperation.IntersectClip)
    _background(p, rect, style)
    shade = QLinearGradient(rect.topLeft(), rect.bottomLeft())  # a little darker toward the bottom, where the badges sit
    shade.setColorAt(0.0, QColor(0, 0, 0, 0))
    shade.setColorAt(1.0, QColor(0, 0, 0, 80))
    p.fillRect(rect, QBrush(shade))
    font = QFont(T.display_font)
    font.setBold(True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    if compact:
        font.setPixelSize(max(10, int(rect.height() * 0.4)))
        label, area = postermath.initials(title), rect
        flags = int(Qt.AlignmentFlag.AlignCenter)
    else:
        pad = rect.width() * 0.12
        area = QRectF(rect.x() + pad, rect.y() + rect.height() * 0.2, rect.width() - 2 * pad, rect.height() * 0.5)
        font, box = _fit(font, title, area.width(), area.height())
        label, flags = title, int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap)
        rule_y = area.center().y() + box.height() / 2 + rect.height() * 0.035  # a short rule under the title
        p.setPen(QPen(QColor(255, 255, 255, 150), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(rect.center().x() - rect.width() * 0.08, rule_y), QPointF(rect.center().x() + rect.width() * 0.08, rule_y))
    p.setFont(font)
    p.setPen(QColor(0, 0, 0, 90))
    p.drawText(area.translated(0, max(1.0, rect.height() * 0.006)), flags, label)  # (a soft shadow, so it reads on any colour)
    p.setPen(QColor(255, 255, 255, 245))
    p.drawText(area, flags, label)
    p.restore()


def placeholder_pixmap(title: str, width: int, height: int, dpr: float = 1.0) -> QPixmap:
    """The same poster as a picture (for the project's own page)."""
    pix = QPixmap(round(width * dpr), round(height * dpr))
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    paint_placeholder(p, QRectF(0, 0, width, height), title)
    p.end()
    return pix
