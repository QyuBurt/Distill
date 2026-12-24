"""The wavy progress bar, painted one way wherever it appears: the music player's seek bar (now_playing.WavySlider) and the screensaver's
scene bar (attract.py). The part already played is a gentle wave in the brand gradient that ripples along, a pill-shaped handle marks the
position, and the rest is a plain faint line. Keeping the painting here means the two can never drift apart."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QLinearGradient, QPainter, QPainterPath, QPen, QPixmap

from .theme import T

PAD = 9.0  # room at both ends for the line caps and the handle (the seek bar's own margin)
WAVELENGTH = 24.0
AMPLITUDE = 3.0
PHASE_RATE = 0.13 * 30  # radians a second the ripple travels


def _stroke(p, x0, end, cy, phase, height, scale, brush, ramp=True):
    path = QPainterPath()
    x = x0
    while x <= end:
        gain = min(1.0, (x - x0) / (10.0 * scale)) if ramp else 1.
        y = cy + height * gain * math.sin((x - x0) / (WAVELENGTH * scale) * math.tau - phase)
        path.moveTo(x, y) if x == x0 else path.lineTo(x, y)
        x += 1.5 * scale
    p.setPen(QPen(brush, 3.2 * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.setBrush(Qt.BrushStyle.NoBrush)  # or a brush left on the painter fills the wave, with a straight line across it
    p.drawPath(path)


def _repeat_wave(p, x0, end, cy, phase, height, scale, gradient):
    """A long antialiased stroke is expensive at 4K. Tile one period between the
    original ramp and end cap, then tint the alpha mask in the isolated HUD strip."""
    period = WAVELENGTH * scale
    dpr = p.device().devicePixelRatioF()
    width = max(1, round(period * dpr))
    mid = math.ceil(7 * scale * dpr)
    tile = QPixmap(width, mid * 2)
    tile.setDevicePixelRatio(width / period)
    tile.fill(Qt.GlobalColor.transparent)
    white = Qt.GlobalColor.white
    with QPainter(tile) as q:
        q.setRenderHint(QPainter.RenderHint.Antialiasing)
        _stroke(q, -period, period * 2, mid * period / width, phase, height, scale, white, False)
    first = x0 + period
    last = x0 + (int((end - x0) / period) - 1) * period
    _stroke(p, x0, first + .01, cy, phase, height, scale, white)
    p.drawTiledPixmap(QRectF(first, cy - mid * period / width, last - first, mid * 2 * period / width), tile)
    _stroke(p, last, end, cy, phase, height, scale, white, False)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    p.fillRect(QRectF(x0 - 3 * scale, cy - 8 * scale, end - x0 + 6 * scale, 16 * scale), gradient)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)


def paint(p: QPainter, x0: float, x1: float, cy: float, frac: float, phase: float, amp: float, *, down: bool = False, scale: float = 1.0, isolated: bool = False, bare: bool = False) -> None:
    """Draw the bar from x0 to x1 centred on cy. `frac` 0..1 is how far along it is, `phase` the ripple's position in radians, `amp` how
    high the wave stands (0 flat .. 1 full). `scale` grows every size together (the screensaver draws it larger on a big screen)."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    frac = min(max(frac, 0.0), 1.0)
    hx = x0 + frac * (x1 - x0)
    gap = (5.0 if down else 4.0) * scale  # clear space either side of the handle
    # the rest of the track: a flat, faint line
    if not bare and hx + gap < x1:
        p.setPen(QPen(T.seek_rest, 3.0 * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(hx + gap, cy), QPointF(x1, cy))
    # the played part: the wave, in the brand gradient
    end = hx if bare else hx - gap
    if end > x0:
        grad = QLinearGradient(x0, 0, x1, 0)
        for stop, col in zip((0.0, 0.5, 1.0), T.grad):
            grad.setColorAt(stop, col)
        height = AMPLITUDE * scale * amp
        if isolated and end - x0 >= 4 * WAVELENGTH * scale:
            _repeat_wave(p, x0, end, cy, phase, height, scale, grad)
        else:
            _stroke(p, x0, end, cy, phase, height, scale, grad)
    if bare:  # only the wave: no handle
        p.restore()
        return
    # the handle
    h = (20.0 if down else 18.0) * scale
    w = 5.0 * scale
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(T.seek_handle)
    p.drawRoundedRect(QRectF(hx - w / 2, cy - h / 2, w, h), w / 2, w / 2)
    p.restore()
