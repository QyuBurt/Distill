"""The shopkeeper (no Qt). He lives under a square of the window: a snapshot of that square is drawn over the real UI, so it looks like
nothing is there, and now and then he lifts and tilts it a little to peek out (a black gap and two red eyes) so people know where he is.
Click him and one arm grabs the square and shifts it aside (so it looks as if the whole screen moved), then his other arms come out from
the hole, each holding something he sells, with a price tag. Closing the shop reverses all of it: the arms come in, the square slides back,
the hole closes, and he waits to peek out from under a new random square.

States: hidden (nothing shows) -> peek (the square lifts a little) -> tuck (it settles back) -> hidden;  peek -> open (the shop) -> closing -> hidden.
This module holds the state and the physics. The picture of the square comes from the window, so it only says when it wants a new one."""
from __future__ import annotations

import math
import random

from . import catalog as C
from .motion import Spring1D, Spring2D, Squash, VerletChain

Rect = tuple[float, float, float, float]


def _hits(r: Rect, other: Rect, pad: float = 0.0) -> bool:
    return not (r[0] + r[2] + pad <= other[0] or other[0] + other[2] + pad <= r[0] or r[1] + r[3] + pad <= other[1] or other[1] + other[3] + pad <= r[1])


def layout_points(rect: tuple[float, float, float], n: int, w: float, h: float, nogo: list[Rect] | None = None) -> list[tuple[float, float]]:
    """Where `n` wares hang: a fan out from the hole, facing the middle of the window, at different distances so the arms do not tangle;
    kept inside the window, away from the corners where the controls are, within an arm's reach, and apart from each other."""
    x, y, s = rect
    cx, cy = x + s / 2, y + s / 2
    reach = (C.ARM_NODES - 1) * C.ARM_LINK * 0.92
    base = math.atan2(h / 2 - cy, w / 2 - cx)
    span = math.radians(150 if n > 4 else 110)
    radii = (0.62, 0.95, 0.78, 1.0, 0.68, 0.9, 0.82, 0.74)
    pts = []
    for i in range(n):
        ang = base + span * ((i / (n - 1)) - 0.5 if n > 1 else 0.0)
        r = reach * radii[i % len(radii)]
        pts.append([cx + math.cos(ang) * r, cy + math.sin(ang) * r])
    m = C.ITEM_MARGIN
    for _ in range(60):  # relax: apart from each other, off the hole and the no-go boxes, inside the window and the arms' reach
        for i in range(n):
            for j in range(i + 1, n):
                dx, dy = pts[j][0] - pts[i][0], pts[j][1] - pts[i][1]
                d = math.hypot(dx, dy) or 1e-6
                if d < C.ITEM_GAP:
                    k = (C.ITEM_GAP - d) / 2 / d
                    pts[i][0] -= dx * k
                    pts[i][1] -= dy * k
                    pts[j][0] += dx * k
                    pts[j][1] += dy * k
        for p in pts:
            for box in [(x - 30, y - 30, s + 60, s + 60)] + list(nogo or []):
                if box[0] < p[0] < box[0] + box[2] and box[1] < p[1] < box[1] + box[3]:  # push out the nearest side
                    gaps = [(p[0] - box[0], 0, -1), (box[0] + box[2] - p[0], 0, 1), (p[1] - box[1], 1, -1), (box[1] + box[3] - p[1], 1, 1)]
                    g, axis, sign = min(gaps)
                    p[axis] += sign * (g + 2)
            p[0] = min(max(p[0], m), w - m)
            p[1] = min(max(p[1], m), h - m)
            dx, dy = p[0] - cx, p[1] - cy
            d = math.hypot(dx, dy) or 1e-6
            if d > reach:
                p[0], p[1] = cx + dx / d * reach, cy + dy / d * reach
    return [(p[0], p[1]) for p in pts]


class Squid:
    def __init__(self, rng: random.Random | None = None) -> None:
        self.rng = rng or random.Random()
        self.state = "hidden"
        self.rect: tuple[float, float, float] | None = None  # (x, y, side) of the square he is under
        self.timer = self.rng.uniform(*C.SQUID_FIRST_PEEK)
        self.peek = Spring1D(0.0, 0.0, 130.0, 9.0)  # how much of him shows: 0 none .. 1 all (the shop)
        self.lift = Spring2D(0, 0, 120.0, 10.0)  # how far the square has been shifted
        self.tilt = Spring1D(0.0, 0.0, 110.0, 8.0)  # and tipped, in degrees
        self.squash = Squash()
        self.eager = False  # he has something you can afford: he peeks out more often
        self.hover: str | None = None  # "squid", "tile", or an item's key
        self.time = 0.0
        self.items: list[str] = []
        self.arms: dict[str, VerletChain] = {}
        self.ext: dict[str, Spring1D] = {}  # how far each arm has reached out (0 in, 1 at its ware), a spring so it overshoots
        self.pop: dict[str, Spring1D] = {}  # each ware's size: pops in, and pops when bought
        self.shake: dict[str, Spring1D] = {}  # a ware shaking its head: not enough kelp
        self.delay: dict[str, float] = {}
        self.points: dict[str, tuple[float, float]] = {}
        self.grab = VerletChain((0, 0), C.GRAB_NODES, C.GRAB_LINK)
        self.wants_snapshot = False  # the window is asked for a fresh picture of the square
        self._snap_age = 0.0
        self._size = (0.0, 0.0)
        self._nogo: list[Rect] = []

    # ---- the square -------------------------------------------------------------------------------------------------
    @property
    def visible(self) -> bool:
        return self.state != "hidden" and self.rect is not None

    @property
    def is_open(self) -> bool:
        return self.state in ("open", "closing")

    def choose_square(self, w: float, h: float, nogo: list[Rect] | None = None) -> tuple[float, float, float]:
        """A random square of the window, clear of the corners where the controls are."""
        s = float(min(C.SQUID_TILE, int(min(w, h) * 0.4)))
        for _ in range(40):
            x = self.rng.uniform(30, max(31, w - s - 30))
            y = self.rng.uniform(60, max(61, h - s - 90))
            if not any(_hits((x, y, s, s), box, 20) for box in (nogo or [])):
                return x, y, s
        return (w - s) / 2, (h - s) / 2, s

    def tile_rect(self) -> Rect | None:
        """The square as it is now: where it was, plus how far it has been shifted."""
        if self.rect is None:
            return None
        x, y, s = self.rect
        return x + self.lift.pos[0], y + self.lift.pos[1], s, s

    def body(self) -> tuple[float, float, float] | None:
        """(centre x, top y, visible height) of him in the hole: he sits at the bottom of it and rises as `peek` grows."""
        if self.rect is None:
            return None
        x, y, s = self.rect
        shown = max(0.0, self.peek.x) * C.SQUID_BODY_H
        return x + s / 2, y + s - shown, shown

    def anchor(self, i: int, n: int) -> tuple[float, float]:
        """Where arm i of n comes out: the arms leave the hole bundled together at its side (the one nearer the middle of the window), a
        little apart from each other, as the arms do from under the square in the game."""
        x, y, s = self.rect  # type: ignore[misc]
        w = self._size[0] or 1.0
        right = x + s / 2 < w / 2
        ax = x + s - 10 if right else x + 10
        return ax, y + s - 28 - i * (s * 0.55 / max(1, n - 1))

    def tile_corner(self) -> tuple[float, float]:
        """The top-right corner of the shifted square, where his arm holds it."""
        tx, ty, s, _ = self.tile_rect()  # type: ignore[misc]
        a = math.radians(self.tilt.x)
        dx, dy = s / 2 - 12, -s / 2 + 12
        return tx + s / 2 + dx * math.cos(a) - dy * math.sin(a), ty + s / 2 + dx * math.sin(a) + dy * math.cos(a)

    # ---- the story --------------------------------------------------------------------------------------------------
    def peek_out(self, w: float, h: float, nogo: list[Rect] | None = None) -> None:
        self.rect = self.choose_square(w, h, nogo)
        s = self.rect[2]
        gap = s * 0.24
        self.state = "peek"
        self.timer = self.rng.uniform(*C.SQUID_PEEK_FOR)
        self.peek.target = 0.9  # eyes level with the gap under the lifted square
        self.lift.set_target(self.rng.uniform(-6, 6), -gap)
        self.tilt.target = self.rng.choice((-1, 1)) * self.rng.uniform(1.5, 3.0)
        self.lift.kick(0, -60)  # it is shoved up, and settles with a wobble
        self.squash.poke(0.4)
        self.wants_snapshot = True
        self._snap_age = 0.0

    def open_shop(self, items: list[str], w: float, h: float, nogo: list[Rect] | None = None) -> None:
        """Click on him: one arm takes the square and shifts it, then the arms bring out the wares."""
        if self.is_open:
            return
        if self.rect is None:
            self.peek_out(w, h, nogo)
        x, y, s = self.rect  # type: ignore[misc]
        self.state = "open"
        self.items = list(items)
        self._size, self._nogo = (w, h), list(nogo or [])
        up = y >= s * 0.62 + 10  # shift it up if there is room above; if not, slide it sideways (never down: that would cover him)
        side = 1 if x + s / 2 < w / 2 else -1  # towards the middle of the window
        if up:
            self.lift.set_target(side * s * 0.14, -s * 0.62)
            self.tilt.target = -side * 7.0
        else:
            self.lift.set_target(side * s * 0.95, s * 0.04)
            self.tilt.target = side * 7.0
        self.peek.target = 1.0
        self.squash.poke(0.7)
        cx, bottom = x + s / 2, y + s
        self.points = dict(zip(self.items, layout_points(self.rect, len(self.items), w, h, nogo)))
        self.arms.clear()
        for i, key in enumerate(self.items):
            anchor = self.anchor(i, len(self.items))
            px, py = self.points[key]
            link = max(20.0, math.hypot(px - anchor[0], py - anchor[1]) * 1.07 / (C.ARM_NODES - 1))  # as long as the way to its ware, and a little over:
            self.arms[key] = VerletChain(anchor, C.ARM_NODES, link, (0.0, -1.0))  # nearly taut, with just a slight bend
            self.ext[key] = Spring1D(0.0, 0.0, 70.0, 7.5)
            self.pop[key] = Spring1D(0.0, 0.0, 300.0, 11.0)
            self.shake[key] = Spring1D(0.0, 0.0, 700.0, 16.0)
            self.delay[key] = 0.45 + 0.1 * i  # the grabbing arm goes first, then the others, one after another
        self.grab = VerletChain((cx + s * 0.3, bottom - 30), C.GRAB_NODES, C.GRAB_LINK, (0.0, -1.0))
        self.wants_snapshot = True

    def close_shop(self) -> None:
        """Arms in, square back, hole closed."""
        if self.state != "open":
            return
        self.state = "closing"
        for key in self.items:
            self.ext[key].target = 0.0
            self.pop[key].target = 0.0
            self.delay[key] = 0.0
        self.lift.set_target(0, 0)
        self.tilt.target = 0.0
        self.peek.target = 0.0  # and he sinks back under it

    def toggle(self, items: list[str], w: float, h: float, nogo: list[Rect] | None = None) -> None:
        if self.state == "open":
            self.close_shop()
        elif self.state != "closing":
            self.open_shop(items, w, h, nogo)

    def reset(self) -> None:
        """Put everything away at once (the window changed size, or the tank was hidden)."""
        self.state, self.rect, self.items = "hidden", None, []
        self.arms.clear()
        self.peek.snap(0.0)
        self.lift.sx.snap(0.0)
        self.lift.sy.snap(0.0)
        self.tilt.snap(0.0)
        self.timer = self.rng.uniform(*C.SQUID_PEEK_EVERY)
        self.wants_snapshot = False

    def snapshot_done(self) -> None:
        self.wants_snapshot = False
        self._snap_age = 0.0

    def buy_feedback(self, key: str, ok: bool) -> None:
        if key not in self.pop:
            return
        if ok:
            self.pop[key].kick(11.0)  # a happy pop
            self.squash.poke(0.3)
        else:
            self.shake[key].kick(420.0 if self.shake[key].x <= 0 else -420.0)  # shakes its head
            self.pop[key].kick(-3.0)

    # ---- the clock ----------------------------------------------------------------------------------------------------
    def update(self, dt: float, w: float, h: float, nogo: list[Rect] | None = None) -> None:
        if dt <= 0:
            return
        if self._size != (0.0, 0.0) and self.visible and (abs(self._size[0] - w) > 1 or abs(self._size[1] - h) > 1):
            self.reset()  # the window changed size under the square: put him away rather than leave a hole in the wrong place
        self._size = (w, h)
        self.time += dt
        self.peek.step(dt)
        self.lift.step(dt)
        self.tilt.step(dt)
        self.squash.step(dt)
        if self.state == "hidden":
            self.timer -= dt * (2.5 if self.eager else 1.0)
            if self.timer <= 0:
                self.peek_out(w, h, nogo)
            return
        if self.state == "peek":
            self.timer -= dt
            self._snap_age += dt
            if self._snap_age > 0.4:  # keep the picture of the square fresh while it is still in place
                self.wants_snapshot = True
            if self.timer <= 0:
                self.state = "tuck"
                self.peek.target = 0.0
                self.lift.set_target(0, 0)
                self.tilt.target = 0.0
        elif self.state == "tuck":
            if self.peek.x < 0.02 and abs(self.lift.pos[1]) < 0.6 and abs(self.lift.pos[0]) < 0.6 and abs(self.tilt.x) < 0.1:
                self._finish()
        elif self.state in ("open", "closing"):
            self._step_arms(dt)
            if self.state == "closing" and all(abs(e.x) < 0.04 for e in self.ext.values()) and abs(self.lift.pos[1]) < 1.0 \
                    and abs(self.lift.pos[0]) < 1.0 and self.peek.x < 0.03:
                self._finish()

    def _finish(self) -> None:
        self.state, self.rect, self.items = "hidden", None, []
        self.arms.clear()
        self.peek.snap(0.0)
        self.lift.sx.snap(0.0)
        self.lift.sy.snap(0.0)
        self.tilt.snap(0.0)
        self.timer = self.rng.uniform(*C.SQUID_PEEK_EVERY)

    def _step_arms(self, dt: float) -> None:
        x, y, s = self.rect  # type: ignore[misc]
        cx, bottom = x + s / 2, y + s
        # the arm that holds the square goes to its corner and stays there while the shop is open
        self.grab.step(dt, (cx + s * 0.3, bottom - 30), self.tile_corner() if self.state == "open" else (cx + s * 0.3, bottom - 40),
                       pull=9.0, gravity=20.0, damping=0.1)
        for i, key in enumerate(self.items):
            self.delay[key] -= dt
            if self.delay[key] <= 0 and self.state == "open":
                self.ext[key].target = 1.0
                self.pop[key].target = 1.0
            self.ext[key].step(dt)
            self.pop[key].step(dt)
            self.shake[key].step(dt)
            anchor = self.anchor(i, len(self.items))
            px, py = self.points[key]
            e = self.ext[key].x
            target = (anchor[0] + (px - anchor[0]) * e, anchor[1] + (py - anchor[1]) * e)
            self.arms[key].step(dt, anchor, target, pull=8.0, gravity=25.0, damping=0.1,
                                wobble=(math.sin(self.time * 1.8 + i * 1.3) * 25, 0))

    # ---- what a click hits -------------------------------------------------------------------------------------------------
    def item_pos(self, key: str) -> tuple[float, float]:
        tip = self.arms[key].tip
        return tip[0] + self.shake[key].x, tip[1]

    def hit(self, px: float, py: float) -> tuple[str, str | None] | None:
        """What is at a point: ("item", key), ("squid", None) - the part of him showing in the gap - or ("tile", None) - the shifted square
        while the shop is out. Nothing for the square sitting in place: that is just the window."""
        if not self.visible:
            return None
        if self.state == "open":
            for key in reversed(self.items):
                if self.pop[key].x > 0.35:
                    ix, iy = self.item_pos(key)
                    if math.hypot(px - ix, py - iy) <= C.ITEM_HIT:
                        return "item", key
        x, y, s = self.rect  # type: ignore[misc]
        t = self.tile_rect()
        in_hole = x <= px <= x + s and y <= py <= y + s
        in_tile = t is not None and t[0] <= px <= t[0] + t[2] and t[1] <= py <= t[1] + t[3]
        if in_hole and not in_tile and self.peek.x > 0.15:
            return "squid", None
        if in_tile and self.state == "open":
            return "tile", None
        return None

    def bounds(self) -> list[tuple[int, int, int, int]]:
        """Boxes round everything of his that moves (x, y, w, h), for repainting."""
        if self.rect is None:
            return []
        x, y, s = self.rect
        pad = int(s * 0.45)
        boxes = [(int(x) - pad, int(y) - pad, int(s) + 2 * pad, int(s) + 2 * pad)]
        if self.state in ("open", "closing"):
            for key, arm in self.arms.items():
                xs, ys = [p[0] for p in arm.pts], [p[1] for p in arm.pts]
                boxes.append((int(min(xs)) - 24, int(min(ys)) - 24, int(max(xs) - min(xs)) + 48, int(max(ys) - min(ys)) + 48))
                ix, iy = self.item_pos(key)
                boxes.append((int(ix) - 70, int(iy) - 90, 260, 170))  # the ware, its price tag and its string
            xs, ys = [p[0] for p in self.grab.pts], [p[1] for p in self.grab.pts]
            boxes.append((int(min(xs)) - 24, int(min(ys)) - 24, int(max(xs) - min(xs)) + 48, int(max(ys) - min(ys)) + 48))
        return boxes
