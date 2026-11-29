"""Catching the tank up for time it was not running: the app was closed, the window hidden or minimized, or the computer asleep.
No Qt. Closed-form, not a replay: a day away costs the same to work out as a minute, and the same inputs always give the same answer.

What carries on: seaweed grows (to its limit) and new stalks sprout, eggs hatch, fish earn pearls (fully while fed, a good deal less
once they get hungry - they do not eat while you are away; the pearls count as collected), crabs trim what they can reach.
What does not: nothing is fed, no new eggs are laid."""
from __future__ import annotations

from dataclasses import dataclass

from . import catalog as C
from .tank import Tank


@dataclass
class OfflineReport:
    seconds: float  # what was counted (never more than a day)
    seaweed: float  # earned meanwhile (crabs)
    pearls: float  # earned meanwhile (fish)

    @property
    def total(self) -> float:
        return self.seaweed + self.pearls


def fish_earnings(f, seconds: float) -> float:
    """Pearls one fish earns over `seconds`: its full rate until it gets hungry enough to sulk, then the sulking rate. An egg earns
    nothing until it has hatched, and then earns as a fry."""
    if f.egg > 0:
        if seconds <= f.egg:
            return 0.0
        seconds -= f.egg
        growth = 0.0
    else:
        growth = f.growth
    spec, var = C.SPECIES[f.species], C.VARIANTS[f.variant]
    base = spec.earn * var.earn_mult * (0.5 + 0.5 * growth)
    fed_for = 0.0 if f.hunger >= C.SULK_AT else (C.SULK_AT - f.hunger) / C.HUNGER_RATE
    fed_time = min(seconds, fed_for)
    return base * (fed_time + C.SULK_MULT * (seconds - fed_time))


def crab_plan(length: float, seconds: float, rate: float) -> tuple[int, float]:
    """How many times a crab that is always on hand could trim a stalk of this length in `seconds`, and when the first is."""
    if rate <= 0:
        return 0, 0.0
    first = max(0.0, (C.CRAB_TRIM_AT - length) / rate)
    if first > seconds:
        return 0, first
    cycle = (C.CRAB_TRIM_AT - 1) / rate  # growing from the root back to the height a crab goes for
    return 1 + int((seconds - first) / cycle), first


def apply(tank: Tank, seconds: float) -> OfflineReport:
    seconds = max(0.0, min(float(seconds), float(C.MAX_OFFLINE_S)))
    if seconds < 1.0:
        return OfflineReport(0.0, 0.0, 0.0)
    before_seaweed, before_pearls = tank.seaweed, tank.pearls
    rate = tank.growth_rate()

    for f in tank.fish:
        tank.pay_pearls(fish_earnings(f, seconds) + f.pearl_acc)
        f.pearl_acc = 0.0
        if f.egg > 0:
            if seconds >= f.egg:
                f.egg, f.growth = 0.0, 0.0
            else:
                f.egg -= seconds
                continue
        f.hunger = max(f.hunger, min(C.OFFLINE_HUNGER_CAP, f.hunger + C.HUNGER_RATE * seconds))
        f.startle = 0.0
    tank.pellets.clear()
    tank.coins.clear()  # pearls that were falling count as collected (above)

    # every stalk with the time it has been growing: the ones already there for all of it, the ones that sprouted meanwhile (the next
    # was `sprout` seconds along) from when they came up
    spans = [(s, seconds) for s in tank.stalks]
    room = tank.max_stalks() - len(tank.stalks)
    if room > 0:
        total = tank.sprout + seconds
        first_at = C.SPROUT_S - tank.sprout
        for i in range(min(room, int(total // C.SPROUT_S))):
            if (xf := tank.free_stalk_x()) is not None:
                spans.append((tank.add_stalk(xf, 0.2), max(0.0, seconds - (first_at + i * C.SPROUT_S))))
        tank.sprout = 0.0 if len(tank.stalks) >= tank.max_stalks() else total % C.SPROUT_S

    crabs = tank.levels["crab"]
    tank.pay_pearls(crabs * seconds / C.CRAB_PEARL_S)  # each crab brings a pearl now and then
    plans = [crab_plan(s.length, span, rate) if crabs else (0, 0.0) for s, span in spans]
    wanted = sum(n for n, _ in plans)
    budget = crabs * seconds / C.CRAB_PERIOD  # trims the crabs can manage between them
    share = 1.0 if wanted <= budget else budget / wanted
    for (s, span), (n, first) in zip(spans, plans):
        grown = s.length + rate * span
        done = int(n * share)
        if done == 0:
            s.length = min(float(C.MAX_SEGMENTS), grown)
            continue
        cut = (int(max(s.length, C.CRAB_TRIM_AT)) - C.MIN_SEGMENTS) + (done - 1) * (C.CRAB_TRIM_AT - C.MIN_SEGMENTS)
        tank.pay_seaweed(cut * tank.segment_value())
        if done == n:  # as often as it could be: what is left is what has grown since the last cut
            since_last = span - first - (n - 1) * ((C.CRAB_TRIM_AT - 1) / rate)
            s.length = min(float(C.MAX_SEGMENTS), C.MIN_SEGMENTS + max(0.0, since_last) * rate)
        else:
            s.length = max(float(C.MIN_SEGMENTS), min(float(C.MAX_SEGMENTS), grown - cut))
    tank.events.clear()
    return OfflineReport(seconds, tank.seaweed - before_seaweed, tank.pearls - before_pearls)


def describe(seconds: float) -> str:
    """'3 h 12 min', '45 min', '2 min' - for the welcome-back line."""
    minutes = int(seconds // 60)
    if minutes >= 60:
        return f"{minutes // 60} h {minutes % 60:02d} min"
    return f"{max(1, minutes)} min"
