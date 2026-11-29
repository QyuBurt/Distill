"""The aquarium's rules: seaweed chains, fish and their eggs, food, pearls, the feeder crab, the squid, what a click hits, and the shop. No Qt.
The tank is the whole window: sizes are pixels in its own coordinates (0,0 is the window's top-left), times are seconds.
Things never just change: they spring (motion.py) - fish squash and stretch, seaweed rings, pellets pop in, the crab hops."""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from . import catalog as C
from .motion import Particles, Spring1D, Squash, SwayChain
from .squid import Squid


@dataclass
class Fish:
    id: int
    species: str
    variant: str
    hue: float  # body colour; with fin_hue, accent_hue, pattern, tail and dorsal these are its genes (see Tank.cross)
    x: float
    y: float
    fin_hue: float = 0.0
    accent_hue: float = 0.0  # stripes and spots
    pattern: int = 0  # which markings: 0 blotches, 1 neon mesh, 2 wavy lines, 3 back stripe
    tail: int = 0  # shapes.TAILS: fork, fan, point
    dorsal: int = 0  # shapes.DORSALS: none, bump, fin
    hat: int = 0  # 0 none, 1 a red hat, 2 a crown
    growth: float = 1.0  # 0 = just hatched (a fry), 1 = adult
    egg: float = 0.0  # seconds until it hatches; above 0 it is still an egg, lying on the bottom
    hunger: float = 0.15
    fed: int = 0  # pellets eaten since it last laid an egg
    eaten: int = 0
    vx: float = 0.0
    vy: float = 0.0
    dir: float = 1.0  # which way it is heading: +1 right, -1 left
    gx: float = 0.0
    gy: float = 0.0
    retarget: float = 0.0
    phase: float = 0.0
    startle: float = 0.0
    pearl_acc: float = 0.0
    squash: Squash = field(default_factory=lambda: Squash(0.15))  # starts small, so it pops into the tank

    @property
    def stage(self) -> str:
        return "egg" if self.egg > 0 else ("fry" if self.growth < 1.0 else "adult")


@dataclass
class Stalk:
    id: int
    x_frac: float  # where it is along the tank, 0..1 (so a resize keeps it in place)
    length: float  # in segments, grows smoothly
    phase: float = 0.0
    sway: SwayChain = field(default_factory=lambda: SwayChain(C.MAX_SEGMENTS + 1))  # one spring node per segment


@dataclass
class Pellet:
    x: float
    y: float
    vy: float = 0.0
    on_floor: float = 0.0  # seconds spent lying on the bottom
    gone: bool = False
    scale: Spring1D = field(default_factory=lambda: Spring1D(0.0, 1.0, 320.0, 13.0))  # pops in


@dataclass
class Pearl:
    x: float
    y: float
    value: int
    phase: float
    on_floor: float = 0.0  # seconds spent lying on the bottom; it is lost after PEARL_FLOOR_LIFE


@dataclass
class Crab:
    x: float
    dir: float = 1.0
    state: str = "wander"  # wander | rush | walk | snip
    target: int = 0  # the stalk's id
    cool: float = 4.0
    t: float = 0.0
    earn: float = 0.0  # seconds towards its next pearl
    pellet: Pellet | None = None
    squash: Squash = field(default_factory=Squash)
    hop: Spring1D = field(default_factory=lambda: Spring1D(0.0, 0.0, 220.0, 9.0))  # height above the floor, in px


@dataclass
class Hit:
    kind: str  # item | squid | tile | pearl | crab | fish | stalk
    ref: object = None
    k: int = 0  # for a stalk: the segment that was clicked


@dataclass
class ShopItem:
    key: str
    name: str
    blurb: str
    status: str
    cost: int
    currency: str  # "seaweed" | "pearls"
    available: bool
    note: str  # why it can't be bought, when it can't


def _seg_dist(px: float, py: float, a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
    """Distance from a point to the segment a-b, and how far along it the nearest point is (0..1)."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 <= 1e-9 else max(0.0, min(1.0, ((px - a[0]) * dx + (py - a[1]) * dy) / length2))
    return math.hypot(px - (a[0] + t * dx), py - (a[1] + t * dy)), t


class Tank:
    def __init__(self, width: float = 1000.0, height: float = 700.0, rng: random.Random | None = None) -> None:
        self.w, self.h = float(width), float(height)
        self.rng = rng or random.Random()
        self.time = 0.0
        self.seaweed = 0.0
        self.pearls = 0.0
        self.total_seaweed = 0.0
        self.total_pearls = 0.0
        self.fish: list[Fish] = []
        self.stalks: list[Stalk] = []
        self.pellets: list[Pellet] = []
        self.coins: list[Pearl] = []
        self.crabs: list[Crab] = []
        self.squid = Squid(self.rng)
        self.nogo: list[tuple[float, float, float, float]] = []  # boxes the squid keeps clear of (the controls in the corner)
        self.last_message = ""  # what the squid said about the last thing you tried to buy
        self.particles = Particles(self.rng)
        self.pointer: tuple[float, float] | None = None  # the cursor, in tank coordinates, when it is over the window (seaweed shies from it)
        self.levels = {"fertiliser": 0, "crab": 0, "plots": 0, "pellet_value": 0, "pellet_stock": 0, "pellet_cooldown": 0}
        self.events: list[tuple] = []  # ("seaweed"|"pearl", x, y, amount) | ("hatch"|"lay"|"bite"|"food", x, y): drained by whoever plays sounds
        self.sprout = 0.0  # seconds towards the next new stalk
        self._next_id = 1
        self._last_drop = -1e9

    # ---- setting up --------------------------------------------------------------------------------------------
    def new_game(self) -> None:
        self.fish.clear()
        self.stalks.clear()
        self.add_fish("guppy", growth=1.0, variant="common")
        self.add_fish("tetra", growth=1.0, variant="common")
        self.add_fish("tetra", growth=0.3, variant="common")
        n = 5
        for i in range(n):
            self.add_stalk(0.1 + 0.8 * (i + self.rng.uniform(0.2, 0.8)) / n, 2.0 + self.rng.random() * 2.0)

    def _new_id(self) -> int:
        self._next_id += 1
        return self._next_id - 1

    def adopt_ids(self) -> None:
        """After loading: new things get ids above every id already in use."""
        used = [f.id for f in self.fish] + [s.id for s in self.stalks]
        self._next_id = max(used, default=0) + 1

    @property
    def floor_y(self) -> float:
        return self.h - C.FLOOR_MARGIN

    def resize(self, w: float, h: float) -> None:
        w, h = float(w), float(h)
        if w < 50 or h < 50 or (abs(w - self.w) < 0.5 and abs(h - self.h) < 0.5):
            return
        sx, sy = w / self.w, h / self.h
        for f in self.fish:
            f.x, f.y, f.gx, f.gy = f.x * sx, f.y * sy, f.gx * sx, f.gy * sy
        for p in self.pellets:
            p.x, p.y = p.x * sx, p.y * sy
        for c in self.coins:
            c.x, c.y = c.x * sx, c.y * sy
        for c in self.crabs:
            c.x *= sx
        self.w, self.h = w, h

    # ---- effects: a sound, and a popup or two ------------------------------------------------------------------
    def fx(self, kind: str, x: float, y: float) -> None:
        self.events.append((kind, x, y))
        if kind == "hatch":
            self.particles.burst("bubble", x, y, 4)
        elif kind == "bite":
            self.particles.burst("bubble", x, y, 2, life=0.8)
        elif kind == "lay":
            self.particles.spawn("heart", x, y - 10, life=1.2)
        elif kind == "poke":
            self.particles.burst("heart", x, y - 10, 2, life=1.1)
        elif kind == "food":
            self.particles.spawn("ring", x, y, life=0.7, vy=0.0)

    # ---- money -------------------------------------------------------------------------------------------------
    def pay_seaweed(self, value: float, x: float | None = None, y: float | None = None) -> None:
        if value <= 0:
            return
        self.seaweed += value
        self.total_seaweed += value
        if x is not None and y is not None:
            self.events.append(("seaweed", x, y, value))
            self.particles.spawn("seaweed", x, y, f"+{max(1, round(value))}")

    def pay_pearls(self, value: float, x: float | None = None, y: float | None = None) -> None:
        if value <= 0:
            return
        self.pearls += value
        self.total_pearls += value
        if x is not None and y is not None:
            self.events.append(("pearl", x, y, value))
            self.particles.spawn("pearl", x, y, f"+{max(1, round(value))}")

    # ---- seaweed -----------------------------------------------------------------------------------------------
    def growth_rate(self) -> float:
        return C.BASE_GROWTH * (1.0 + C.FERT_BONUS * self.levels["fertiliser"])

    def max_stalks(self) -> int:
        """Roots the tank has room for: the plots it owns, and no more than the window is wide enough to show."""
        return max(3, min(C.MAX_STALKS, int(self.w // 90), C.BASE_PLOTS + self.levels["plots"]))

    def segment_value(self) -> float:
        return C.SEGMENT_VALUE

    def free_stalk_x(self) -> float | None:
        for _ in range(16):
            xf = self.rng.uniform(0.03, 0.96)
            if all(abs(xf - s.x_frac) >= 0.04 for s in self.stalks):
                return xf
        return None

    def add_stalk(self, x_frac: float, length: float = 0.2) -> Stalk:
        s = Stalk(self._new_id(), x_frac, min(float(C.MAX_SEGMENTS), length), self.rng.uniform(0, 6.28))
        self.stalks.append(s)
        return s

    def stalk_points(self, s: Stalk) -> list[tuple[float, float]]:
        """The stalk as a chain from the root up: a node at the foot of each whole segment and one at the (growing) tip, each shifted
        sideways by its spring. The drawing and the click test both use this, so what you click is what you see."""
        whole = int(s.length)
        heights = [k * C.SEG_H for k in range(whole + 1)]
        if s.length - whole > 0.03:
            heights.append(s.length * C.SEG_H)
        x0, off, n = s.x_frac * self.w, s.sway.off, s.sway.n
        return [(x0 + off[min(k, n - 1)], self.floor_y - hh) for k, hh in enumerate(heights)]

    def stalk_hit(self, px: float, py: float) -> tuple[Stalk, int] | None:
        """The stalk under a point and the segment hit. Only stalks with something to cut (2+ whole segments) count, so a
        sprout never takes a click meant for the window underneath."""
        best: tuple[float, Stalk, int] | None = None
        for s in self.stalks:
            whole = int(s.length)
            if whole < 2:
                continue
            pts = self.stalk_points(s)
            for i in range(len(pts) - 1):
                d, _ = _seg_dist(px, py, pts[i], pts[i + 1])
                if d <= C.STALK_HIT and (best is None or d < best[0]):
                    best = (d, s, min(i, whole - 1))
        return None if best is None else (best[1], best[2])

    def harvest(self, s: Stalk, k: int) -> int:
        """Cut the stalk at the foot of segment k (never below the root): everything above is paid for, and what is left recoils and rings.
        Returns segments cut."""
        whole = int(s.length)
        keep = max(C.MIN_SEGMENTS, k)
        gained = whole - keep
        if gained <= 0:
            return 0
        s.length = float(keep)
        s.sway.kick(self.rng.choice((-1, 1)) * self.rng.uniform(140, 220))
        self.pay_seaweed(gained * self.segment_value(), s.x_frac * self.w, self.floor_y - keep * C.SEG_H - 8)
        return gained

    def trim_at(self, px: float, py: float) -> int:
        """Cut whatever stalk is under a point (a click, or a pointer dragged across). Returns segments cut."""
        found = self.stalk_hit(px, py)
        return self.harvest(*found) if found is not None else 0

    def current(self) -> float:
        """The water's push on the seaweed: two slow swells, one over the other."""
        return C.CURRENT[0] * math.sin(self.time * 0.6) + C.CURRENT[1] * math.sin(self.time * 1.7 + 1.3)

    def _step_stalks(self, dt: float) -> None:
        rate = self.growth_rate()
        cur = self.current()
        for s in self.stalks:
            if s.length < C.MAX_SEGMENTS:
                s.length = min(float(C.MAX_SEGMENTS), s.length + rate * dt)
            pushes = None
            if self.pointer is not None:
                px, py = self.pointer
                pushes = [0.0] * s.sway.n
                x0 = s.x_frac * self.w
                for k in range(min(s.sway.n, int(s.length) + 2)):
                    nx, ny = x0 + s.sway.off[k], self.floor_y - k * C.SEG_H
                    d = math.hypot(nx - px, ny - py)
                    if d < C.POINTER_REACH:  # shies away from the cursor, harder the closer it is
                        pushes[k] = (1 if nx >= px else -1) * (1 - d / C.POINTER_REACH) * C.POINTER_PUSH
            s.sway.step(dt, cur * (1.0 + 0.4 * math.sin(s.phase)), pushes)

    # ---- fish --------------------------------------------------------------------------------------------------
    def fish_scale(self, f: Fish) -> float:
        return 0.6 + 0.4 * max(0.0, min(1.0, f.growth))

    def fish_half(self, f: Fish) -> tuple[float, float]:
        if f.egg > 0:
            return 9.0, 11.0
        spec = C.SPECIES[f.species]
        half_len = spec.length * self.fish_scale(f) / 2
        return half_len, half_len * spec.aspect

    def fish_income(self, f: Fish) -> float:
        """Pearls a second: by species and variant, none while an egg, less while a fry, much less while it sulks for want of food."""
        if f.egg > 0:
            return 0.0
        spec, var = C.SPECIES[f.species], C.VARIANTS[f.variant]
        return spec.earn * var.earn_mult * (0.5 + 0.5 * f.growth) * (1.0 if f.hunger < C.SULK_AT else C.SULK_MULT)

    def food_power(self) -> float:
        return 1.0 + C.PELLET_VALUE_STEP * self.levels["pellet_value"]

    def max_pellets(self) -> int:
        return C.MAX_PELLETS + C.PELLET_STOCK_STEP * self.levels["pellet_stock"]

    def drop_cooldown(self) -> float:
        return C.DROP_COOLDOWN * C.PELLET_COOLDOWN_STEP ** self.levels["pellet_cooldown"]

    def roll_variant(self) -> str:
        for key in C.VARIANT_ROLL_ORDER:
            if self.rng.random() < C.VARIANTS[key].chance:
                return key
        return "common"

    def roll_species(self) -> str:
        keys = list(C.SPECIES)
        return self.rng.choices(keys, weights=[C.SPECIES[k].weight for k in keys])[0]

    def random_genes(self) -> tuple[float, float, float, int, int, int, int]:
        """A fish with no parents (the starting ones, and eggs from the shop): body, fin and accent colours, markings, tail, dorsal fin, and
        now and then a hat."""
        body = self.rng.random()
        fin = (body + self.rng.uniform(-0.2, 0.2)) % 1.0 if self.rng.random() < 0.6 else self.rng.random()
        hat = self.rng.choice((1, 2)) if self.rng.random() < C.HAT_CHANCE else 0
        return body, fin, self.rng.random(), self.rng.randrange(4), self.rng.randrange(3), self.rng.randrange(3), hat

    def _gene(self, a: float, b: float) -> float:
        """One colour gene of a child: sometimes a new one, sometimes the blend of both parents' (round the colour wheel), mostly one
        parent's, picked by chance; always nudged a little, so no two lines of fish stay quite the same."""
        r = self.rng.random()
        if r < C.GENE_WILD:
            return self.rng.random()
        if r < C.GENE_WILD + C.GENE_BLEND:
            sx, sy = math.sin(a * math.tau) + math.sin(b * math.tau), math.cos(a * math.tau) + math.cos(b * math.tau)
            v = a if abs(sx) + abs(sy) < 1e-6 else (math.atan2(sx, sy) / math.tau) % 1.0
        else:
            v = a if self.rng.random() < 0.5 else b
        return (v + self.rng.uniform(-C.GENE_MUTATE, C.GENE_MUTATE)) % 1.0

    def cross(self, a: Fish, b: Fish) -> tuple[float, float, float, int, int, int, int]:
        """The genes of a fish whose parents are a and b (the same fish twice, when it had no one to breed with): each colour is
        inherited separately; the markings, the tail, the dorsal fin and the hat each come from one parent, now and then a new kind."""
        pattern = self.rng.randrange(4) if self.rng.random() < C.PATTERN_WILD else self.rng.choice((a.pattern, b.pattern))
        tail = self.rng.randrange(3) if self.rng.random() < C.SHAPE_WILD else self.rng.choice((a.tail, b.tail))
        dorsal = self.rng.randrange(3) if self.rng.random() < C.SHAPE_WILD else self.rng.choice((a.dorsal, b.dorsal))
        hat = self.rng.randrange(3) if self.rng.random() < C.HAT_WILD else self.rng.choice((a.hat, b.hat))
        return self._gene(a.hue, b.hue), self._gene(a.fin_hue, b.fin_hue), self._gene(a.accent_hue, b.accent_hue), pattern, tail, dorsal, hat

    def add_fish(self, species: str, growth: float = 1.0, variant: str | None = None, x: float | None = None,
                 y: float | None = None, egg: bool = False, genes: tuple | None = None) -> Fish | None:
        """`genes` is (body, fin, accent, pattern[, tail, dorsal[, hat]]); what is left out is picked at random (no hat)."""
        if len(self.fish) >= C.MAX_FISH:
            return None
        lo_x, hi_x, lo_y, hi_y = self.fish_bounds()
        hue, fin, accent, pattern, *rest = genes if genes is not None else self.random_genes()
        tail, dorsal = (rest[0], rest[1]) if len(rest) >= 2 else (self.rng.randrange(3), self.rng.randrange(3))
        hat = rest[2] if len(rest) >= 3 else 0
        f = Fish(self._new_id(), species, variant if variant is not None else self.roll_variant(), hue,
                 x if x is not None else self.rng.uniform(lo_x, hi_x), y if y is not None else self.rng.uniform(lo_y, hi_y),
                 fin_hue=fin, accent_hue=accent, pattern=pattern, tail=tail, dorsal=dorsal, hat=hat,
                 growth=0.0 if egg else growth, egg=C.EGG_TIME if egg else 0.0, hunger=self.rng.uniform(0.05, 0.3))
        f.dir = self.rng.choice((-1.0, 1.0))
        f.phase = self.rng.uniform(0, 6.28)
        self._new_goal(f)
        self.fish.append(f)
        return f

    def fish_bounds(self) -> tuple[float, float, float, float]:
        lo_x, lo_y = float(C.SIDE_MARGIN), float(C.TOP_MARGIN)
        return lo_x, max(lo_x + 60, self.w - C.SIDE_MARGIN), lo_y, max(lo_y + 60, self.floor_y - 40)

    def _new_goal(self, f: Fish) -> None:
        lo_x, hi_x, lo_y, hi_y = self.fish_bounds()
        spec = C.SPECIES[f.species]
        mates = [m for m in self.fish if m is not f and m.species == f.species and m.egg <= 0] if spec.school else []
        if mates:  # a schooling fish heads for a spot near one of its own kind
            m = self.rng.choice(mates)
            f.gx = min(hi_x, max(lo_x, m.x + self.rng.uniform(-80, 80)))
            f.gy = min(hi_y, max(lo_y, m.y + self.rng.uniform(-50, 50)))
            f.retarget = self.rng.uniform(1.5, 3.5)
        else:
            f.gx = min(hi_x, max(lo_x, f.x + self.rng.uniform(-320, 320)))
            f.gy = self.rng.uniform(lo_y, hi_y)
            f.retarget = self.rng.uniform(3.0, 8.0)

    def _nearest_pellet(self, f: Fish, sight: float) -> Pellet | None:
        best, best_d = None, sight
        for p in self.pellets:
            if not p.gone:
                d = math.hypot(p.x - f.x, p.y - f.y)
                if d < best_d:
                    best, best_d = p, d
        return best

    def _step_egg(self, f: Fish, dt: float) -> None:
        f.y = min(self.floor_y - 8, f.y + C.EGG_SINK * dt)  # sinks to the bottom and waits there
        f.phase += dt
        f.egg -= dt
        if f.egg <= 0:
            f.egg, f.growth, f.hunger = 0.0, 0.0, 0.2
            f.squash.poke(0.9)  # it bursts out with a stretch
            self.fx("hatch", f.x, f.y)
            self._new_goal(f)

    def _step_fish(self, dt: float) -> None:
        lo_x, hi_x, lo_y, hi_y = self.fish_bounds()
        for f in list(self.fish):
            f.squash.step(dt)
            if f.egg > 0:
                self._step_egg(f, dt)
                continue
            spec = C.SPECIES[f.species]
            f.phase += dt * 2.2
            f.hunger = min(1.0, f.hunger + C.HUNGER_RATE * dt)
            f.startle = max(0.0, f.startle - dt * 1.5)
            pellet = self._nearest_pellet(f, 340 + 900 * f.hunger) if f.hunger > C.HUNGRY_AT else None
            if pellet is not None:
                gx, gy, pace = pellet.x, pellet.y, 1.6
            else:
                f.retarget -= dt
                if f.retarget <= 0 or math.hypot(f.gx - f.x, f.gy - f.y) < 24:
                    self._new_goal(f)
                gx, gy, pace = f.gx, f.gy, 0.55
            dx, dy = gx - f.x, gy - f.y
            dist = math.hypot(dx, dy) or 1e-6
            speed = spec.speed * pace * (0.8 + 0.2 * f.growth) * (1.0 + 0.8 * f.startle)
            if pellet is None and dist < 70:
                speed *= max(0.3, dist / 70)  # ease off as it arrives
            blend = 1.0 - math.exp(-2.6 * dt)  # steering: the velocity only drifts towards the wanted one
            f.vx += (dx / dist * speed - f.vx) * blend
            f.vy += (dy / dist * speed * 0.7 - f.vy) * blend
            f.x += f.vx * dt
            f.y += f.vy * dt
            if f.x < lo_x or f.x > hi_x:
                f.x = min(hi_x, max(lo_x, f.x))
                f.vx = -f.vx * 0.5
                f.retarget = 0.0
            if f.y < lo_y or f.y > hi_y:
                f.y = min(hi_y, max(lo_y, f.y))
                f.vy = -f.vy * 0.5
            if abs(f.vx) > 6:
                if (1.0 if f.vx > 0 else -1.0) != f.dir:
                    f.squash.poke(-0.25, horizontal=True)  # a flick as it turns round
                f.dir = 1.0 if f.vx > 0 else -1.0
            half_len, _ = self.fish_half(f)
            if pellet is not None and f.hunger > 0.05:
                if math.hypot(pellet.x - (f.x + f.dir * half_len * 0.9), pellet.y - f.y) < 10 + half_len * 0.35:
                    pellet.gone = True
                    self._eat(f)
            f.pearl_acc += self.fish_income(f) * dt
            if f.pearl_acc >= C.PEARL_MIN:
                value = int(f.pearl_acc)
                f.pearl_acc -= value
                f.squash.poke(0.35)  # a little hop as it makes one
                self.coins.append(Pearl(f.x - f.dir * half_len * 0.3, f.y + 4, value, self.rng.uniform(0, 6.28)))

    def _eat(self, f: Fish) -> None:
        f.hunger = max(0.0, f.hunger - C.PELLET_FEED * self.food_power())
        f.eaten += 1
        f.fed += 1
        f.squash.poke(-0.5, horizontal=True)  # a chomp: a squeeze along its length
        self.fx("bite", f.x + f.dir * self.fish_half(f)[0], f.y)
        if f.growth < 1.0:
            f.growth = min(1.0, f.growth + 1.0 / C.GROW_PELLETS)
            if f.growth >= 1.0:
                f.fed = 0  # grown up: the count towards an egg starts here
                f.squash.poke(1.0)
        elif f.fed >= C.BREED_FED:
            f.fed = 0
            if len(self.fish) < C.MAX_FISH and self.rng.random() < C.BREED_CHANCE:
                mates = [m for m in self.fish if m is not f and m.species == f.species and m.stage == "adult"]
                mate = min(mates, key=lambda m: math.hypot(m.x - f.x, m.y - f.y)) if mates else f  # the nearest of its kind, if any
                rare = [v for v in (f.variant, mate.variant) if v != "common"]
                variant = self.rng.choice(rare) if rare and self.rng.random() < C.VARIANT_INHERIT else None
                half_len, _ = self.fish_half(f)
                if self.add_fish(f.species, variant=variant, x=f.x - f.dir * half_len, y=f.y, egg=True, genes=self.cross(f, mate)) is not None:
                    self.fx("lay", f.x, f.y)

    def poke_fish(self, f: Fish) -> None:
        """A poke: it startles, squashes and stretches, and a heart or two floats up."""
        f.startle = 1.0
        f.retarget = 0.0
        f.squash.poke(0.85)
        self.fx("poke", f.x, f.y)

    # ---- food, pearls ------------------------------------------------------------------------------------------
    def drop_food(self, x: float, y: float) -> bool:
        """One pellet where the water was clicked: it pops in, makes a ripple, and sinks. Rate-limited and capped (both upgradeable)."""
        if len(self.pellets) >= self.max_pellets() or self.time - self._last_drop < self.drop_cooldown():
            return False
        self._last_drop = self.time
        self.pellets.append(Pellet(max(8.0, min(self.w - 8, x)), max(8.0, min(self.floor_y - 4, y))))
        self.fx("food", x, y)
        return True

    def _step_pellets(self, dt: float) -> None:
        floor = self.floor_y - 4
        for p in self.pellets:
            p.scale.step(dt)
            if p.y < floor:
                p.vy += (C.PELLET_SINK - p.vy) * (1.0 - math.exp(-2.2 * dt))  # water drag: it eases up to a steady sinking speed
                p.y = min(floor, p.y + p.vy * dt)
                p.x += math.sin(self.time * 2.6 + p.y * 0.06) * 9 * dt  # and flutters from side to side as it goes
            else:
                p.on_floor += dt
                if p.on_floor > C.PELLET_FLOOR_LIFE:
                    p.gone = True
        if any(p.gone for p in self.pellets):
            self.pellets = [p for p in self.pellets if not p.gone]

    def _step_coins(self, dt: float) -> None:
        floor = self.floor_y - 6
        kept = []
        for c in self.coins:
            if c.y < floor:
                c.y = min(floor, c.y + C.PEARL_SINK * dt)
                c.x += math.sin(self.time * 1.6 + c.phase) * 8 * dt
            else:
                c.on_floor += dt
            if c.on_floor <= C.PEARL_FLOOR_LIFE:  # left too long on the bottom, it is lost
                kept.append(c)
        self.coins = kept

    def collect(self, c: Pearl) -> None:
        if c in self.coins:
            self.coins.remove(c)
            self.pay_pearls(c.value, c.x, c.y - 10)

    def settle(self) -> None:
        """Pay out what the fish are still gathering (called before saving, so nothing earned is lost). Pearls already
        dropped stay where they are."""
        for f in self.fish:
            self.pay_pearls(int(f.pearl_acc))
            f.pearl_acc -= int(f.pearl_acc)

    # ---- the feeder crab ---------------------------------------------------------------------------------------
    def sync_crabs(self) -> None:
        want = self.levels["crab"]
        while len(self.crabs) < want:
            c = Crab(self.rng.uniform(40, max(80, self.w * 0.7)), self.rng.choice((-1.0, 1.0)), cool=self.rng.uniform(3, 8))
            c.squash = Squash(0.2)
            self.crabs.append(c)
        del self.crabs[want:]

    def _stalk_by_id(self, sid: int) -> Stalk | None:
        return next((s for s in self.stalks if s.id == sid), None)

    def crab_hop(self, c: Crab, strength: float = 280.0) -> None:
        c.hop.kick(strength)
        c.squash.poke(0.6)

    def poke_crab(self, c: Crab) -> None:
        self.crab_hop(c, 340.0)
        self.fx("poke", c.x, self.floor_y - 20)

    def _step_crabs(self, dt: float) -> None:
        for c in self.crabs:
            c.squash.step(dt)
            c.hop.step(dt)
            if c.hop.x < 0:  # it cannot sink into the floor: it lands, and bounces
                c.hop.x, c.hop.v = 0.0, abs(c.hop.v) * 0.35
            c.cool -= dt
            c.earn += dt
            if c.earn >= C.CRAB_PEARL_S:  # a pearl now and then, left on the floor beside it
                c.earn = 0.0
                self.crab_hop(c, 220.0)
                self.coins.append(Pearl(c.x + c.dir * 16, self.floor_y - 14, 1, self.rng.uniform(0, 6.28)))
            if c.state == "wander":
                c.x += c.dir * C.CRAB_SPEED * 0.4 * dt
                if c.x < 30 or c.x > self.w - 30:
                    c.dir = -c.dir
                    c.x = min(self.w - 30, max(30, c.x))
                fallen = [p for p in self.pellets if not p.gone and p.y >= self.floor_y - 30]
                if fallen:  # a pellet on the floor: rush it
                    c.pellet, c.state = min(fallen, key=lambda p: abs(p.x - c.x)), "rush"
                elif c.cool <= 0:
                    claimed = {o.target for o in self.crabs if o is not c and o.state in ("walk", "snip")}
                    ready = [s for s in self.stalks if int(s.length) >= C.CRAB_TRIM_AT and s.id not in claimed]
                    if ready:
                        c.target, c.state = max(ready, key=lambda s: s.length).id, "walk"
                    else:
                        c.cool = 3.0
            elif c.state == "rush":
                p = c.pellet
                if p is None or p.gone:
                    c.state, c.pellet = "wander", None
                    continue
                if abs(p.x - c.x) < 8:
                    p.gone = True
                    c.state, c.pellet = "wander", None
                    self.crab_hop(c, 200.0)
                    self.fx("bite", c.x, self.floor_y - 10)
                else:
                    c.dir = 1.0 if p.x > c.x else -1.0
                    c.x += c.dir * min(abs(p.x - c.x), C.CRAB_SPEED * 2.2 * dt)
            elif c.state == "walk":
                s = self._stalk_by_id(c.target)
                if s is None or int(s.length) < C.CRAB_TRIM_AT:
                    c.state, c.cool = "wander", 5.0
                    continue
                tx = s.x_frac * self.w
                if abs(tx - c.x) < 4:
                    c.state, c.t = "snip", 0.0
                else:
                    c.dir = 1.0 if tx > c.x else -1.0
                    c.x += c.dir * min(abs(tx - c.x), C.CRAB_SPEED * dt)
            else:  # snip
                c.t += dt
                if c.t >= 0.6:
                    s = self._stalk_by_id(c.target)
                    if s is not None:
                        self.harvest(s, C.MIN_SEGMENTS)
                    self.crab_hop(c, 260.0)
                    c.state, c.cool = "wander", C.CRAB_PERIOD

    # ---- the clock ---------------------------------------------------------------------------------------------
    def step(self, dt: float) -> None:
        dt = max(0.0, min(dt, C.MAX_DT))
        if dt == 0.0:
            return
        self.time += dt
        self._step_stalks(dt)
        if len(self.stalks) < self.max_stalks():
            self.sprout += dt
            if self.sprout >= C.SPROUT_S:
                self.sprout = 0.0
                if (xf := self.free_stalk_x()) is not None:
                    self.add_stalk(xf)
        self._step_fish(dt)
        self._step_pellets(dt)
        self._step_coins(dt)
        self._step_crabs(dt)
        self.squid.eager = self.cheapest_affordable()
        self.squid.update(dt, self.w, self.h, self.nogo or [(self.w - 330, self.h - 260, 330, 260)])
        self.particles.step(dt)
        if len(self.events) > 80:
            del self.events[:-80]

    # ---- clicks ------------------------------------------------------------------------------------------------
    def shop_keys(self) -> list[str]:
        return [i.key for i in self.shop_items()]

    def toggle_shop(self) -> None:
        """He comes out from under his square and opens up shop, or shuts it again."""
        self.squid.toggle(self.shop_keys(), self.w, self.h, self.nogo or [(self.w - 330, self.h - 260, 330, 260)])

    def buy_from_squid(self, key: str) -> bool:
        ok, msg = self.buy(key)
        self.last_message = msg
        self.squid.buy_feedback(key, ok)
        return ok

    def snow(self) -> list[tuple[float, float]]:
        """Specks of marine snow drifting down, as a function of time alone (nothing to simulate, nothing to save)."""
        pts = []
        for i in range(C.SNOW):
            sx = (i * 0.6180339887) % 1.0
            sp = 7.0 + (i * 37 % 11)
            x = (sx * self.w + math.sin(self.time * 0.3 + i) * 14) % self.w
            y = (i * 131.0 + self.time * sp) % max(1.0, self.floor_y)
            pts.append((x, y))
        return pts

    def hit_test(self, px: float, py: float, feed_mode: bool = False) -> Hit | None:
        """What is under a point: the squid, a pearl, a crab, a fish (only in Feed Mode: otherwise a fish over a button never takes the click),
        a stalk - in that order - or nothing (plain water, which belongs to the window underneath)."""
        if (found := self.squid.hit(px, py)) is not None:  # his wares and his shifted square are on top of everything
            return Hit(found[0], found[1])
        for c in reversed(self.coins):
            if math.hypot(px - c.x, py - c.y) <= C.PEARL_HIT:
                return Hit("pearl", c)
        for cr in self.crabs:
            if abs(px - cr.x) <= 24 and abs(py - (self.floor_y - 12 - max(0.0, cr.hop.x))) <= 18:
                return Hit("crab", cr)
        if feed_mode:
            for f in sorted(self.fish, key=lambda f: -f.y):  # the one drawn on top first
                half_len, half_h = self.fish_half(f)
                if ((px - f.x) / (half_len + 6)) ** 2 + ((py - f.y) / (half_h + 6)) ** 2 <= 1.0:
                    return Hit("fish", f)
        if (found := self.stalk_hit(px, py)) is not None:
            return Hit("stalk", found[0], found[1])
        return None

    def click(self, hit: Hit) -> None:
        if hit.kind == "pearl":
            self.collect(hit.ref)  # type: ignore[arg-type]
        elif hit.kind == "fish":
            self.poke_fish(hit.ref)  # type: ignore[arg-type]
        elif hit.kind == "crab":
            self.poke_crab(hit.ref)  # type: ignore[arg-type]
        elif hit.kind == "stalk":
            self.harvest(hit.ref, hit.k)  # type: ignore[arg-type]
        elif hit.kind == "squid":
            self.toggle_shop()
        elif hit.kind == "tile":
            self.squid.close_shop()
        elif hit.kind == "item":
            self.buy_from_squid(hit.ref)  # type: ignore[arg-type]

    def dirty_boxes(self) -> list[tuple[int, int, int, int]]:
        """Rectangles (x, y, w, h) that moving things cover this frame, generously, so only these need repainting."""
        boxes = list(self.squid.bounds())
        for f in self.fish:
            half_len, _ = self.fish_half(f)
            r = int(half_len * 2.0 + 24)
            boxes.append((int(f.x) - r, int(f.y) - r, 2 * r, 2 * r))
        for s in self.stalks:
            top = self.floor_y - s.length * C.SEG_H
            boxes.append((int(s.x_frac * self.w) - 44, int(top) - 22, 88, int(self.floor_y - top) + 30))
        for p in self.pellets:
            boxes.append((int(p.x) - 14, int(p.y) - 14, 28, 28))
        for c in self.coins:
            boxes.append((int(c.x) - 16, int(c.y) - 16, 32, 32))
        for c in self.crabs:
            boxes.append((int(c.x) - 40, int(self.floor_y) - 80, 80, 90))
        for x, y in self.snow():
            boxes.append((int(x) - 5, int(y) - 5, 10, 10))
        return boxes

    # ---- the Squid's shop ----------------------------------------------------------------------------------------
    def balance(self, currency: str) -> float:
        return self.pearls if currency == "pearls" else self.seaweed

    def shop_items(self) -> list[ShopItem]:
        items = []
        n = len(self.fish)
        for key in C.SHOP_ORDER:
            if key == "egg":
                items.append(ShopItem("egg", "Fish egg", "Lies on the bottom, then hatches. Feed the fry up to an adult. New colours and fins every time.",
                                      f"{n} of {C.MAX_FISH} fish", C.egg_cost(n), "pearls", n < C.MAX_FISH, "Tank is full"))
                continue
            u, lvl = C.UPGRADES[key], self.levels[key]
            more = lvl < len(u.costs)
            items.append(ShopItem(key, u.name, u.blurb, f"{u.unit} {lvl} of {len(u.costs)}", u.costs[lvl] if more else 0, u.currency, more,
                                  "Maxed out"))
        return items

    def cheapest_affordable(self) -> bool:
        return any(i.available and self.balance(i.currency) >= i.cost for i in self.shop_items())

    def buy(self, key: str) -> tuple[bool, str]:
        item = next((i for i in self.shop_items() if i.key == key), None)
        if item is None:
            return False, "The squid shrugs."
        if not item.available:
            return False, item.note
        have = self.balance(item.currency)
        if have + 1e-9 < item.cost:
            return False, f"Need {math.ceil(item.cost - have)} more {item.currency}"
        if item.currency == "pearls":
            self.pearls -= item.cost
        else:
            self.seaweed -= item.cost
        if key == "egg":
            lo_x, hi_x, lo_y, _ = self.fish_bounds()
            fish = self.add_fish(self.roll_species(), x=self.rng.uniform(lo_x, hi_x), y=lo_y, egg=True)
            label = "egg"
            if fish is not None:
                label = f"{C.VARIANTS[fish.variant].label} {C.SPECIES[fish.species].name} egg".replace("  ", " ").strip()
            return True, f"A {label} is on its way down."
        self.levels[key] += 1
        if key == "crab":
            self.sync_crabs()
        return True, C.UPGRADES[key].done
