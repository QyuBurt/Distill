"""Vector shapes for the fish and the squid, rasterized onto the pixel grid (no Qt).

The outlines are Bezier paths in a model space (a fish faces right, spans about x -70..38, y -44..40), the way a QPainterPath would hold
them. `VPath` flattens them to polygons; `fill` turns polygons into a grid of cells by sampling each cell on a small sub-grid and keeping
it when at least half is covered. pixelart.py colours the result. The fish is built from parts - tail, dorsal fin, pelvic fin, body,
pectoral fin, eye - so tail and dorsal shapes can be swapped independently."""
from __future__ import annotations

import math
from functools import lru_cache

TAILS = ("fork", "fan", "point")  # a thin Y, a small round fan, a diamond
DORSALS = ("none", "bump", "fin")  # nothing, a small rounded bump, a swept-back fin

# the fish's model space and the squid's
FISH_BOX = (-66.0, -34.0, 52.0, 34.0)

Point = tuple[float, float]


class VPath:
    """A few closed outlines (the same calls as QPainterPath, so shapes drawn for one can be copied to the other)."""

    def __init__(self) -> None:
        self.subs: list[list[Point]] = []

    def move_to(self, x: float, y: float) -> VPath:
        self.subs.append([(x, y)])
        return self

    def line_to(self, x: float, y: float) -> VPath:
        self.subs[-1].append((x, y))
        return self

    def quad_to(self, cx: float, cy: float, x: float, y: float) -> VPath:
        x0, y0 = self.subs[-1][-1]
        for i in range(1, 13):
            t = i / 12
            u = 1 - t
            self.subs[-1].append((u * u * x0 + 2 * u * t * cx + t * t * x, u * u * y0 + 2 * u * t * cy + t * t * y))
        return self

    def cubic_to(self, c1x: float, c1y: float, c2x: float, c2y: float, x: float, y: float) -> VPath:
        x0, y0 = self.subs[-1][-1]
        for i in range(1, 17):
            t = i / 16
            u = 1 - t
            self.subs[-1].append((u ** 3 * x0 + 3 * u * u * t * c1x + 3 * u * t * t * c2x + t ** 3 * x,
                                  u ** 3 * y0 + 3 * u * u * t * c1y + 3 * u * t * t * c2y + t ** 3 * y))
        return self

    def moved(self, dx: float, dy: float, rot_deg: float = 0.0) -> VPath:
        """A copy turned about the origin, then shifted."""
        c, s = math.cos(math.radians(rot_deg)), math.sin(math.radians(rot_deg))
        out = VPath()
        out.subs = [[(x * c - y * s + dx, x * s + y * c + dy) for x, y in sub] for sub in self.subs]
        return out


def ellipse(cx: float, cy: float, rx: float, ry: float) -> VPath:
    p = VPath()
    p.subs.append([(cx + rx * math.cos(a * math.tau / 28), cy + ry * math.sin(a * math.tau / 28)) for a in range(28)])
    return p


Grid = list[list[bool]]


def fill(paths: list[VPath], box: tuple[float, float, float, float], k: float, ky: float, w: int, h: int, ss: int = 4) -> Grid:
    """Which cells of a w x h grid the paths cover. Model (x, y) maps to cell ((x - x0) * k, (y - y0) * ky); each cell is sampled ss x ss
    times (even-odd, scanline by scanline) and counts as covered when at least half the samples are."""
    x0, y0 = box[0], box[1]
    hits = [[0] * w for _ in range(h)]
    for path in paths:
        for sub in path.subs:
            pts = [((x - x0) * k * ss, (y - y0) * ky * ss) for x, y in sub]
            n = len(pts)
            if n < 3:
                continue
            for row in range(h * ss):
                sy = row + 0.5
                xs = []
                for i in range(n):
                    ax, ay = pts[i]
                    bx, by = pts[(i + 1) % n]
                    if (ay <= sy < by) or (by <= sy < ay):
                        xs.append(ax + (sy - ay) / (by - ay) * (bx - ax))
                xs.sort()
                for j in range(0, len(xs) - 1, 2):
                    a, b = max(0, math.ceil(xs[j] - 0.5)), min(w * ss - 1, math.floor(xs[j + 1] - 0.5))
                    cy = row // ss
                    for col in range(a, b + 1):
                        hits[cy][col // ss] += 1
    need = ss * ss / 2
    return [[hits[y][x] >= need for x in range(w)] for y in range(h)]


# ---- the fish ----------------------------------------------------------------------------------------------------------------
def fish_parts(tail_type: str, dorsal_type: str, wag: float, flap: float) -> dict[str, list[VPath]]:
    """The parts of a sleek, bean-bodied fish facing right (as in the game): a rounded head, a belly a little deeper than the back, a small
    tail on a thin stalk, a bump or a fin on the back, and a tiny side fin. `wag` swings the tail; `flap` turns the side fin."""
    body = VPath().move_to(50, 0)
    body.cubic_to(48, -14, 22, -19, -6, -15)
    body.cubic_to(-22, -12, -34, -6, -41, -3)
    body.line_to(-41, 3)
    body.cubic_to(-34, 6, -22, 13, -6, 17)
    body.cubic_to(22, 21, 48, 14, 50, 0)

    tail = VPath()
    if tail_type == "fork":  # a thin Y with a notch
        tail.move_to(-39, -3).line_to(-47, -5).quad_to(-54, -9 + wag, -62, -19 + wag).line_to(-57, -5 + wag * 0.6).line_to(-53, wag * 0.3)
        tail.line_to(-57, 5 + wag * 0.6).line_to(-62, 19 + wag).quad_to(-54, 9 + wag, -47, 5).line_to(-39, 3)
    elif tail_type == "fan":  # a small round fan
        tail.move_to(-39, -3).cubic_to(-51, -15 + wag, -64, -13 + wag, -62, wag * 0.5)
        tail.cubic_to(-64, 13 + wag, -51, 15 + wag, -39, 3)
    else:  # point: a diamond on the stalk
        tail.move_to(-39, -3).line_to(-52, -10 + wag * 0.8).line_to(-65, wag * 0.6).line_to(-52, 10 + wag * 0.8).line_to(-39, 3)

    dorsal = VPath()
    if dorsal_type == "bump":
        dorsal.move_to(10, -17).cubic_to(6, -27, -10, -27, -15, -14)
    elif dorsal_type == "fin":
        dorsal.move_to(12, -17).quad_to(4, -30 + wag * 0.2, -14, -29 + wag * 0.3).quad_to(-8, -22, -15, -14)

    pelvic = VPath().move_to(4, 17).quad_to(-4, 27, -13, 25 + wag * 0.2).quad_to(-8, 20, -10, 16)

    pectoral = VPath().move_to(0, 0).cubic_to(-5, -4, -14, -2, -13, 4).cubic_to(-12, 8, -3, 6, 0, 0)
    return {"tail": [tail], "dorsal": [dorsal] if dorsal.subs else [], "pelvic": [pelvic], "body": [body], "pectoral": [pectoral.moved(24, 6, flap)],
            "eye": [ellipse(33, -5, 4.2, 4.2)]}


@lru_cache(maxsize=400)
def fish_grids(tail_type: str, dorsal_type: str, frame: int, cells_long: int, yscale: float) -> tuple[int, int, dict[str, Grid]]:
    """The cell masks of every part, for one tail beat of a fish `cells_long` cells long. Cached: colour never changes the shape."""
    k = cells_long / (FISH_BOX[2] - FISH_BOX[0])
    ky = k * yscale
    w, h = math.ceil((FISH_BOX[2] - FISH_BOX[0]) * k), math.ceil((FISH_BOX[3] - FISH_BOX[1]) * ky)
    wag = (0.0, 7.0, 0.0, -7.0)[frame % 4]
    flap = 12.0 if frame % 2 == 0 else 2.0
    parts = fish_parts(tail_type, dorsal_type, wag, flap)
    return w, h, {name: fill(paths, FISH_BOX, k, ky, w, h) for name, paths in parts.items()}


def to_model(x: int, y: int, cells_long: int, yscale: float) -> Point:
    """The model-space point at the middle of cell (x, y): patterns are laid out in model space so they scale with the fish."""
    k = cells_long / (FISH_BOX[2] - FISH_BOX[0])
    return FISH_BOX[0] + (x + 0.5) / k, FISH_BOX[1] + (y + 0.5) / (k * yscale)
