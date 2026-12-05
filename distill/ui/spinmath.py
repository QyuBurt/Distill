"""The arithmetic of throwing a disc: how fast the pointer was really turning it when it was let go, and how a thrown disc then loses
its speed. Kept free of Qt so it can be tested anywhere.

Two things made the old throw feel wrong. The speed was a running average of the last few mouse events, so it depended on how often the
mouse happened to report (and a single jittery event could spike it); and the disc lost its speed with one quick exponential, so it
braked rather than coasted. Here the speed is the distance turned over a fixed window of time ending at the moment of release (so a
hand that has stopped reads as stopped), and the drag is a small mix of the two ways a real spindle slows: air drag (proportional to
speed, so fast spins lose speed quickly at first) and a little bearing friction (constant, so it still comes to rest or reaches its
base speed in finite time instead of creeping for ever)."""
from __future__ import annotations

import math

WINDOW_S = 0.12  # the speed is measured over this long before the let-go
KEEP_S = 0.30  # samples older than this are forgotten
MIN_THROW = 8.0  # degrees per second: a release slower than this is a disc put down, not thrown


class SpinTracker:
    """Remembers the last few turns of the pointer round the disc, and says how fast it was going round at any moment."""

    def __init__(self) -> None:
        self._turns: list[tuple[float, float]] = []  # (time, degrees turned) -- oldest first

    def reset(self) -> None:
        self._turns.clear()

    def add(self, now: float, degrees: float) -> None:
        """The pointer has just turned `degrees` more (clockwise is +) at time `now` (seconds, from any steady clock)."""
        if degrees == 0.0:
            return
        self._turns.append((now, degrees))
        while self._turns and now - self._turns[0][0] > KEEP_S:
            self._turns.pop(0)

    def speed(self, now: float, window: float = WINDOW_S) -> float:
        """Degrees per second over the last `window` seconds up to `now`. Time with no movement counts, so a pointer held still for the
        whole window reads zero, and one that has stopped only just now reads a lot less than it was doing."""
        if window <= 0.0:
            return 0.0
        recent = [d for t, d in self._turns if now - window <= t <= now]
        if len(recent) < 2:  # one lone event says nothing about speed (a click, a twitch)
            return 0.0
        return sum(recent) / window


def throw_speed(tracked: float, limit: float) -> float | None:
    """The speed a disc is given on release, kept within `limit` either way; None when it was too slow to be a throw."""
    if abs(tracked) < MIN_THROW:
        return None
    return max(-limit, min(limit, tracked))


def coast(excess: float, dt: float, tau: float, dry: float) -> float:
    """How far a thrown disc is still above (or below) the speed it settles at, after `dt` more seconds.
    `tau` is the drag's time constant in seconds; `dry` is the constant slowing, in degrees per second per second."""
    if dt <= 0.0:
        return excess
    tau, dry = max(tau, 1e-6), max(dry, 0.0)
    # the exact answer to  e' = -e / tau - dry  (so ten small steps land where one big step does)
    left = (abs(excess) + dry * tau) * math.exp(-dt / tau) - dry * tau
    return math.copysign(left, excess) if left > 0.0 else 0.0
