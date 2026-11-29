"""The hand of cards behind a project (no Qt, so it is tested).

The projects curation folded behind a project are drawn behind its poster like a hand of cards, held at the bottom of the poster: they
lean out a little at rest, fan out wider while the pointer is on the poster, and the one the pointer moves to is eased out from the others,
as if flicked from the stack. `layout` says where each card is for a given openness (0 to 1) and focus; `corners` and `hit` turn that
into geometry for drawing and for knowing which card the pointer is on; `approach` is how every number eases towards where it is going."""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

MAX_CARDS = 4  # how many are shown (the rest are still named on the project's page)
REST_ANGLE, OPEN_ANGLE = 1.4, 3.4  # degrees a card of the first level leans out; each level further back leans that much again
REST_RISE, OPEN_RISE = 2.5, 9.0  # how far each level shows above the poster's top edge
REST_SPREAD, OPEN_SPREAD = 1.5, 7.0  # and how far it is moved sideways
FOCUS_ANGLE, FOCUS_OUT, FOCUS_RISE, FOCUS_GROW = 2.6, 26.0, 12.0, 0.05  # what the card the pointer is on is eased by, on top of that
LEVEL_SHRINK = 0.012  # each level back is a little smaller
SHADE = 0.12  # each level back is a little darker, and all of them more while another card is the one in focus


@dataclass(frozen=True, slots=True)
class CardPose:
    angle: float  # degrees, clockwise (the way a painter's rotate goes), about the pivot
    dx: float  # then moved sideways...
    dy: float  # ...and up (negative)
    scale: float
    shade: float  # 0 = as it is, up to 1 = black
    z: int  # drawing order: larger is in front
    side: int  # -1 leans left, +1 leans right


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return min(hi, max(lo, x))


def layout(n: int, openness: float, focus: Sequence[float] | None = None) -> list[CardPose]:
    """Where each of the first `n` cards (at most MAX_CARDS) is. Cards alternate right, left, right, left; each pair is one level further
    back. `focus[i]` (0 to 1) is how far card i has been eased out: one number for each card, so that while the pointer moves from one card
    to the next, the old one eases back as the new one comes forward (flicking through the stack)."""
    o = _clamp(openness)
    fs = [_clamp(focus[i]) if focus is not None and i < len(focus) else 0.0 for i in range(min(n, MAX_CARDS))]
    strongest = max(fs, default=0.0)
    out: list[CardPose] = []
    for i, f in enumerate(fs):
        side, level = (1 if i % 2 == 0 else -1), i // 2 + 1
        angle = side * level * (REST_ANGLE + (OPEN_ANGLE - REST_ANGLE) * o)
        dx = side * level * (REST_SPREAD + (OPEN_SPREAD - REST_SPREAD) * o)
        dy = -level * (REST_RISE + (OPEN_RISE - REST_RISE) * o)
        scale = 1.0 - LEVEL_SHRINK * level
        shade = SHADE * level
        z = MAX_CARDS - level
        if f > 0.0:
            angle += side * FOCUS_ANGLE * f
            dx += side * FOCUS_OUT * f
            dy -= FOCUS_RISE * f
            scale += FOCUS_GROW * f
            shade *= 1.0 - f  # lit up as it comes forward
            z = 50 + int(49 * f)  # and the further forward it is, the nearer the front of the hand
        else:
            shade += 0.10 * strongest  # the rest step back a little while another one is in focus
        out.append(CardPose(angle, dx, dy, scale, min(shade, 0.9), z, side))
    return out


def corners(rect: tuple[float, float, float, float], pivot: tuple[float, float], pose: CardPose) -> list[tuple[float, float]]:
    """The four corners (top-left, top-right, bottom-right, bottom-left) of a card of `rect` (x, y, w, h) once posed. The card is scaled and
    turned about `pivot`, then moved by (dx, dy): the order a painter applies the same."""
    x, y, w, h = rect
    px, py = pivot
    a = math.radians(pose.angle)
    c, s = math.cos(a), math.sin(a)
    out = []
    for cx, cy in ((x, y), (x + w, y), (x + w, y + h), (x, y + h)):
        vx, vy = (cx - px) * pose.scale, (cy - py) * pose.scale
        out.append((vx * c - vy * s + px + pose.dx, vx * s + vy * c + py + pose.dy))
    return out


def contains(point: tuple[float, float], quad: list[tuple[float, float]]) -> bool:
    """Whether a point is inside a convex four-cornered shape (whichever way round its corners go)."""
    x, y = point
    sign = 0
    for (x1, y1), (x2, y2) in zip(quad, quad[1:] + quad[:1]):
        cross = (x2 - x1) * (y - y1) - (y2 - y1) * (x - x1)
        if cross != 0:
            if sign and (cross > 0) != (sign > 0):
                return False
            sign = 1 if cross > 0 else -1
    return True


def hit(point: tuple[float, float], rects: list[tuple[float, float, float, float]], pivot: tuple[float, float], poses: list[CardPose]) -> int | None:
    """The card (index into `poses`) the point is on, the one in front when several overlap; None if it is on none."""
    for i in sorted(range(min(len(rects), len(poses))), key=lambda k: -poses[k].z):
        if contains(point, corners(rects[i], pivot, poses[i])):
            return i
    return None


def bounds(rects: list[tuple[float, float, float, float]], pivot: tuple[float, float], poses: list[CardPose]) -> tuple[float, float, float, float]:
    """The smallest box (left, top, right, bottom) holding every card: what has to be redrawn while the hand moves."""
    pts = [pt for r, p in zip(rects, poses) for pt in corners(r, pivot, p)]
    return (min(x for x, _ in pts), min(y for _, y in pts), max(x for x, _ in pts), max(y for _, y in pts)) if pts else (0.0, 0.0, 0.0, 0.0)


def approach(value: float, target: float, dt: float, tau: float) -> float:
    """`value` eased towards `target` over `dt` seconds with time constant `tau` (frame-rate independent: two half-steps equal one whole one)."""
    if tau <= 0.0 or dt <= 0.0:
        return target if tau <= 0.0 else value
    return target + (value - target) * math.exp(-dt / tau)


def settled(value: float, target: float, eps: float = 0.003) -> bool:
    return abs(value - target) <= eps
