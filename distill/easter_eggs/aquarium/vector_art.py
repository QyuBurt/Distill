"""The vector (QPainterPath) look for the fish and the squid: a smooth, outlined, cartoon style, drawn live every frame. Ported from the
reference script (PySide6 spells quadraticCurveTo as quadTo) and given what the physics needs: the fish are positioned and squashed by
the caller's transform, and the squid's long arms are left out because they are a Verlet chain drawn by `paint_arm`.
Switch to it with catalog.RENDER_STYLE = "vector"; the default is the pixel look (art.py + pixelart.py)."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QBrush, QColor, QLinearGradient, QPainter, QPainterPath, QPen

from . import shapes

OUTLINE = QColor("#2B2D42")


def _pen(width: float) -> QPen:
    return QPen(OUTLINE, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)


def _qpath(v: shapes.VPath) -> QPainterPath:
    """A shapes.VPath (already flattened) as a QPainterPath, for the parts that are drawn from the shared outlines."""
    out = QPainterPath()
    for sub in v.subs:
        out.moveTo(*sub[0])
        for x, y in sub[1:]:
            out.lineTo(x, y)
        out.closeSubpath()
    return out


def draw_modular_fish(painter: QPainter, center: QPointF, scale: float = 1.0, facing_right: bool = True,
                      body_color: QColor | None = None, fin_color: QColor | None = None, belly_color: QColor | None = None,
                      tail_type: str = "veil", dorsal_type: str = "spike", swim_phase: float = 0.0) -> None:
    """A chubby teardrop fish centred at `center`, facing right in its own space (x -55..45, y -35..35)."""
    body_color = body_color or QColor("#FF7A59")
    fin_color = fin_color or QColor("#FFD166")
    belly_color = belly_color or QColor("#FFF3E0")
    painter.save()
    painter.translate(center)
    painter.scale(scale if facing_right else -scale, scale)
    tail_wag = math.sin(swim_phase) * 8.0
    fin_flap = math.cos(swim_phase * 1.3) * 14.0
    parts = shapes.fish_parts(tail_type, dorsal_type, tail_wag, fin_flap)

    painter.setPen(_pen(2.2))
    painter.setBrush(fin_color)
    for name in ("tail", "dorsal", "pelvic"):
        for v in parts[name]:
            painter.drawPath(_qpath(v))

    grad = QLinearGradient(0, -24, 0, 24)
    grad.setColorAt(0.0, body_color.darker(110))
    grad.setColorAt(0.65, body_color)
    grad.setColorAt(1.0, belly_color)
    painter.setBrush(QBrush(grad))
    painter.drawPath(_qpath(parts["body"][0]))

    painter.setBrush(Qt.GlobalColor.white)  # the oversized eye, high and forward, with a pupil and a glint
    painter.drawEllipse(QPointF(20, -7), 6.5, 7.0)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#1D1E2C"))
    painter.drawEllipse(QPointF(22.0, -7.0), 3.3, 3.6)
    painter.setBrush(Qt.GlobalColor.white)
    painter.drawEllipse(QPointF(23.2, -8.5), 1.3, 1.3)

    painter.setPen(_pen(2.2))  # the side fin flaps
    painter.setBrush(fin_color)
    painter.drawPath(_qpath(parts["pectoral"][0]))
    painter.restore()


def draw_squid_shopkeeper(painter: QPainter, anchor: QPointF, scale: float = 1.0, mantle_color: QColor | None = None,
                          spot_color: QColor | None = None, idle_phase: float = 0.0, show_counter: bool = False) -> None:
    """The shopkeeper with `anchor` at the base of his mantle: torpedo mantle with fin flares, spots, big eyes, a bow tie and short skirt
    tentacles. (The two long arms are a Verlet chain: see art.paint_arm.)"""
    mantle_color = mantle_color or QColor("#9B5DE5")
    spot_color = spot_color or QColor("#F15BB5")
    painter.save()
    painter.translate(anchor)
    painter.scale(scale, scale)
    bob = math.sin(idle_phase) * 3.0
    painter.save()
    painter.translate(0, bob)
    painter.setPen(_pen(2.4))
    painter.setBrush(mantle_color.darker(112))
    for i, tx in enumerate((-24, -14, -4, 6, 16, 24)):
        sway = math.sin(idle_phase + i * 0.9) * 4.5
        t = QPainterPath()
        t.moveTo(tx - 4, -22)
        t.quadTo(tx - 6 + sway, -8, tx + sway, 4)
        t.quadTo(tx + 5 + sway, -8, tx + 4, -22)
        t.closeSubpath()
        painter.drawPath(t)
    mantle = QPainterPath()
    mantle.moveTo(0, -108)
    mantle.quadTo(18, -98, 30, -84)
    mantle.quadTo(22, -78, 22, -72)
    mantle.cubicTo(32, -52, 34, -28, 28, -20)
    mantle.quadTo(14, -16, 0, -20)
    mantle.quadTo(-14, -16, -28, -20)
    mantle.cubicTo(-34, -28, -32, -52, -22, -72)
    mantle.quadTo(-22, -78, -30, -84)
    mantle.quadTo(-18, -98, 0, -108)
    mantle.closeSubpath()
    grad = QLinearGradient(0, -108, 0, -18)
    grad.setColorAt(0.0, mantle_color.lighter(115))
    grad.setColorAt(1.0, mantle_color)
    painter.setBrush(QBrush(grad))
    painter.drawPath(mantle)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(spot_color)
    for cx, cy, rx, ry in ((-12, -72, 4.5, 3.5), (14, -64, 3.8, 3.0), (-6, -86, 3.0, 2.5)):
        painter.drawEllipse(QPointF(cx, cy), rx, ry)
    for ex in (-12, 12):
        painter.setPen(_pen(2.4))
        painter.setBrush(Qt.GlobalColor.white)
        painter.drawEllipse(QPointF(ex, -36), 7.5, 8.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#1D1E2C"))
        painter.drawEllipse(QPointF(ex + (1.5 if ex < 0 else -1.5), -35.5), 3.8, 4.2)
        painter.setBrush(Qt.GlobalColor.white)
        painter.drawEllipse(QPointF(ex + 2.0, -38.0), 1.5, 1.5)
    painter.setPen(_pen(2.4))
    painter.setBrush(QColor("#FFD166"))
    bow = QPainterPath()
    bow.moveTo(0, -23)
    bow.lineTo(-9, -28)
    bow.lineTo(-9, -18)
    bow.closeSubpath()
    bow.moveTo(0, -23)
    bow.lineTo(9, -28)
    bow.lineTo(9, -18)
    bow.closeSubpath()
    painter.drawPath(bow)
    painter.drawEllipse(QPointF(0, -23), 2.5, 2.5)
    painter.restore()
    painter.restore()
