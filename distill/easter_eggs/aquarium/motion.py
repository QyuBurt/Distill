"""Everything that makes the tank bouncy rather than linear (no Qt): damped springs, squash-and-stretch, a swaying chain for seaweed, a
Verlet chain for the squid's arms, and popup particles (+coins, hearts, bubbles) that pop in on a spring.

Every integrator here takes any dt and stays stable: springs sub-step at 120 Hz, the Verlet chain relaxes its links several times a
frame, and damping is applied per second rather than per frame, so 30 fps and 60 fps look the same."""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

SUBSTEP = 1 / 120


class Spring1D:
    """A value pulled to a target by a damped spring. Underdamped (the default) it overshoots and settles, which is what makes things
    bounce. stiffness is k (rad/s squared); damping is c; the damping ratio is c / (2 sqrt k), and below 1 it overshoots."""

    def __init__(self, value: float = 0.0, target: float | None = None, stiffness: float = 180.0, damping: float = 14.0) -> None:
        self.x = float(value)
        self.v = 0.0
        self.target = float(value if target is None else target)
        self.k = stiffness
        self.c = damping

    def step(self, dt: float) -> float:
        if dt <= 0:
            return self.x
        n = max(1, math.ceil(dt / SUBSTEP))
        h = dt / n
        for _ in range(n):  # semi-implicit Euler: stable for a stiff spring, which plain Euler is not
            self.v += (-self.k * (self.x - self.target) - self.c * self.v) * h
            self.x += self.v * h
        return self.x

    def kick(self, dv: float) -> None:
        """An impulse: a sudden change of speed (the spring then carries it out and back)."""
        self.v += dv

    def snap(self, value: float) -> None:
        self.x, self.v, self.target = float(value), 0.0, float(value)

    def settled(self, eps: float = 1e-3) -> bool:
        return abs(self.x - self.target) < eps and abs(self.v) < eps * 10


class Spring2D:
    def __init__(self, x: float = 0.0, y: float = 0.0, stiffness: float = 180.0, damping: float = 14.0) -> None:
        self.sx = Spring1D(x, x, stiffness, damping)
        self.sy = Spring1D(y, y, stiffness, damping)

    @property
    def pos(self) -> tuple[float, float]:
        return self.sx.x, self.sy.x

    def set_target(self, x: float, y: float) -> None:
        self.sx.target, self.sy.target = x, y

    def kick(self, dx: float, dy: float) -> None:
        self.sx.kick(dx)
        self.sy.kick(dy)

    def step(self, dt: float) -> tuple[float, float]:
        return self.sx.step(dt), self.sy.step(dt)

    def settled(self) -> bool:
        return self.sx.settled() and self.sy.settled()


class Squash:
    """Squash and stretch: a pair of scales that spring back to (1, 1). `poke` stretches along one axis and squashes the other, the way a
    soft thing keeps its volume; the spring then wobbles it back. Start it small (`start`) and it pops into being."""

    def __init__(self, start: float = 1.0, stiffness: float = 240.0, damping: float = 11.0) -> None:
        self.sx = Spring1D(start, 1.0, stiffness, damping)
        self.sy = Spring1D(start, 1.0, stiffness, damping)

    def poke(self, strength: float = 0.5, horizontal: bool = False) -> None:
        """strength 0.5 is a good squeeze. Positive stretches the long axis (vertical by default); negative squashes it."""
        big, small = (self.sx, self.sy) if horizontal else (self.sy, self.sx)
        big.kick(strength * 9.0)
        small.kick(-strength * 7.0)

    def step(self, dt: float) -> tuple[float, float]:
        return self.sx.step(dt), self.sy.step(dt)

    @property
    def scale(self) -> tuple[float, float]:
        return self.sx.x, self.sy.x

    def settled(self) -> bool:
        return self.sx.settled() and self.sy.settled()


class SwayChain:
    """Offsets for a chain of nodes standing on a base (seaweed): each node is a spring that follows the node below it, is pushed by the
    water's current (more the higher up it is) and by anything that nudges it, and can be kicked so the whole stalk recoils and rings."""

    def __init__(self, n: int, stiffness: float = 70.0, damping: float = 4.2) -> None:
        self.n = n
        self.off = [0.0] * n
        self.vel = [0.0] * n
        self.k = stiffness
        self.c = damping

    def step(self, dt: float, current: float = 0.0, pushes: list[float] | None = None) -> None:
        if dt <= 0:
            return
        steps = max(1, math.ceil(dt / SUBSTEP))
        h = dt / steps
        for _ in range(steps):
            below = self.off[0]  # node 0 is the root, planted in the sand: it never moves
            for i in range(1, self.n):
                reach = i / (self.n - 1)
                a = -self.k * (self.off[i] - below * 0.9) - self.c * self.vel[i] + current * reach
                if pushes is not None:
                    a += pushes[i]
                self.vel[i] += a * h
                self.off[i] += self.vel[i] * h
                below = self.off[i]

    def kick(self, impulse: float) -> None:
        for i in range(1, self.n):
            self.vel[i] += impulse * i / (self.n - 1)

    def settled(self, eps: float = 0.05) -> bool:
        return all(abs(o) < eps for o in self.off) and all(abs(v) < eps * 10 for v in self.vel)


class VerletChain:
    """A rope of nodes joined by links of fixed length, anchored at one end: the squid's arm. Each step moves the nodes by their own
    momentum (damped), gravity and a pull of the tip towards a target, then relaxes the links back to their lengths. Because the lengths
    are enforced, the arm can only reach as far as it is long, and it bends in loops rather than stretching."""

    def __init__(self, anchor: tuple[float, float], nodes: int, link: float, direction: tuple[float, float] = (0.0, -1.0)) -> None:
        self.link = link
        self.pts = [[anchor[0] + direction[0] * link * i, anchor[1] + direction[1] * link * i] for i in range(nodes)]
        self.prev = [p[:] for p in self.pts]

    @property
    def reach(self) -> float:
        return self.link * (len(self.pts) - 1)

    @property
    def tip(self) -> tuple[float, float]:
        return self.pts[-1][0], self.pts[-1][1]

    def step(self, dt: float, anchor: tuple[float, float], target: tuple[float, float] | None = None, pull: float = 6.0,
             gravity: float = 60.0, damping: float = 0.12, wobble: tuple[float, float] = (0.0, 0.0)) -> None:
        """damping is the share of speed lost per second (0.12: a little, so the arm keeps swinging). `wobble` is a steady push."""
        if dt <= 0:
            return
        dt = min(dt, 0.05)
        keep = (1.0 - damping) ** (dt * 60) if damping < 1 else 0.0
        n = len(self.pts)
        for i in range(1, n):
            p, q = self.pts[i], self.prev[i]
            vx, vy = (p[0] - q[0]) * keep, (p[1] - q[1]) * keep
            q[0], q[1] = p[0], p[1]
            p[0] += vx + wobble[0] * dt * dt * (i / n)
            p[1] += vy + (gravity + wobble[1]) * dt * dt
        if target is not None:
            tx, ty = target
            dx, dy = tx - anchor[0], ty - anchor[1]
            d = math.hypot(dx, dy)
            if d > self.reach * 0.995:  # the arm can only reach as far as it is long: it points at a far target and goes taut
                tx, ty = anchor[0] + dx / d * self.reach * 0.995, anchor[1] + dy / d * self.reach * 0.995
            tip = self.pts[-1]
            mx, my = (tx - tip[0]) * min(1.0, pull * dt), (ty - tip[1]) * min(1.0, pull * dt)
            m = math.hypot(mx, my)
            if m > self.link * 0.6:  # ...and the pull never yanks the tip further in one step than the links can follow
                mx, my = mx / m * self.link * 0.6, my / m * self.link * 0.6
            tip[0] += mx
            tip[1] += my
        for _ in range(12):  # relax the links: the anchor is fixed, every other node gives way
            self.pts[0][0], self.pts[0][1] = anchor
            for i in range(n - 1):
                a, b = self.pts[i], self.pts[i + 1]
                dx, dy = b[0] - a[0], b[1] - a[1]
                d = math.hypot(dx, dy) or 1e-9
                diff = (d - self.link) / d
                if i == 0:
                    b[0] -= dx * diff
                    b[1] -= dy * diff
                else:
                    a[0] += dx * diff * 0.5
                    a[1] += dy * diff * 0.5
                    b[0] -= dx * diff * 0.5
                    b[1] -= dy * diff * 0.5
        self.pts[0][0], self.pts[0][1] = anchor

    def link_error(self) -> float:
        """The worst difference between a link's length and what it should be (for tests)."""
        return max(abs(math.hypot(b[0] - a[0], b[1] - a[1]) - self.link) for a, b in zip(self.pts, self.pts[1:]))


@dataclass
class Particle:
    """A popup: a number with its icon, a heart, a bubble or a ring. It pops in (its scale springs past 1 and back), drifts, and fades."""

    kind: str  # seaweed | pearl | heart | bubble | ring | note
    x: float
    y: float
    text: str = ""
    vx: float = 0.0
    vy: float = -34.0
    age: float = 0.0
    life: float = 1.4
    pop: Spring1D = field(default_factory=lambda: Spring1D(0.0, 1.0, 320.0, 12.0))

    @property
    def alpha(self) -> float:
        return max(0.0, 1.0 - max(0.0, self.age / self.life - 0.55) / 0.45)

    @property
    def scale(self) -> float:
        return self.pop.x


class Particles:
    def __init__(self, rng: random.Random | None = None, limit: int = 40) -> None:
        self.items: list[Particle] = []
        self.rng = rng or random.Random()
        self.limit = limit

    def spawn(self, kind: str, x: float, y: float, text: str = "", life: float = 1.4, vy: float = -34.0, vx: float = 0.0) -> Particle:
        p = Particle(kind, x, y, text, vx, vy, 0.0, life)
        p.pop.kick(6.0)
        self.items.append(p)
        if len(self.items) > self.limit:
            del self.items[0]
        return p

    def burst(self, kind: str, x: float, y: float, n: int = 3, life: float = 1.0) -> None:
        """A few at once, flung out in different directions (bubbles, hearts)."""
        for _ in range(n):
            self.spawn(kind, x + self.rng.uniform(-8, 8), y + self.rng.uniform(-6, 6), life=life * self.rng.uniform(0.7, 1.2),
                       vy=self.rng.uniform(-60, -25), vx=self.rng.uniform(-22, 22))

    def step(self, dt: float) -> None:
        for p in self.items:
            p.age += dt
            p.x += p.vx * dt
            p.y += p.vy * dt
            p.vy *= (1 - 0.8 * dt)  # they slow as they rise
            p.pop.step(dt)
        self.items = [p for p in self.items if p.age < p.life]
