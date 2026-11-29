"""The motion of the bookmark pin, as numbers (no Qt, so it can be tested).

Pinning: the pin is picked up (it rises and grows a little, still lying over), falls while it turns upright, lands, is pressed in
(a small squash, and a ripple spreads from the needle) and fills solid. Un-pinning: it lifts out, tips over and goes hollow.

`progress` turns elapsed time into how far along the motion is (0 to 1); `pose` turns that into what the pin looks like then. The
first and last poses are exactly the settled looks (`settled`), so nothing jumps when a motion starts or ends."""
from __future__ import annotations

import math
from dataclasses import dataclass

PIN_MS = 420  # pinning
UNPIN_MS = 200  # un-pinning
TILT = 40.0  # degrees: how far over the pin lies when it isn't pinned (the same as the tools' pin)
RISE = 9.0  # how high the pin is held above its place, in the pin's own units
PICK, LAND = 0.18, 0.58  # the shares of the pinning motion at which the pin has been picked up, and at which it lands


@dataclass(frozen=True, slots=True)
class Pose:
    tilt: float  # degrees from upright
    lift: float  # above its place, in the pin's own units (negative: pressed in)
    scale: float  # 1 = normal size
    fill: float  # 0 = hollow, 1 = solid
    ring: float  # 0 = none; 0..1 (exclusive) = how far the ripple at the needle has spread


def settled(pinned: bool) -> Pose:
    """The pin at rest: upright and solid when pinned, lying over and hollow when not."""
    return Pose(0.0, 0.0, 1.0, 1.0, 0.0) if pinned else Pose(TILT, 0.0, 1.0, 0.0, 0.0)


def _smooth(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return x * x * (3.0 - 2.0 * x)


def progress(elapsed_ms: float, landing: bool) -> float | None:
    """How far along the motion is, 0 to 1; None once it is over (draw the settled look then)."""
    m = elapsed_ms / (PIN_MS if landing else UNPIN_MS)
    return None if m >= 1.0 else max(0.0, m)


def pose(m: float, landing: bool) -> Pose:
    """The pin `m` (0 to 1) of the way through putting it in (`landing`) or pulling it out."""
    m = min(1.0, max(0.0, m))
    if m >= 1.0:
        return settled(landing)  # (exactly, not to within the rounding of sin(pi))
    if not landing:  # pulled out: lifts a little while it tips over and goes hollow
        return Pose(TILT * _smooth(m), 6.0 * math.sin(math.pi * m), 1.0 + 0.12 * math.sin(math.pi * m), 1.0 - min(1.0, m / 0.4), 0.0)
    if m < PICK:  # picked up: rises and grows, still lying over
        p = _smooth(m / PICK)
        return Pose(TILT, RISE * p, 1.0 + 0.3 * p, 0.0, 0.0)
    if m < LAND:  # falling: accelerates, and turns upright on the way down
        f = (m - PICK) / (LAND - PICK)
        return Pose(TILT * (1.0 - _smooth(f)), RISE * (1.0 - f ** 2.2), 1.0 + 0.3 * (1.0 - f), 0.0, 0.0)
    s = (m - LAND) / (1.0 - LAND)  # landed: pressed in, a ripple spreads from the needle, the head fills
    return Pose(0.0, -1.5 * math.sin(math.pi * s), 1.0 - 0.12 * math.sin(math.pi * s), min(1.0, s / 0.5), s if 0.0 < s < 1.0 else 0.0)


def damped(pose: Pose, amount: float) -> Pose:
    """The same motion, smaller: for a pin too small to be held up and grown as far as the big one is (a 26 px button would cut it off).
    `amount` 1 leaves the pose as it is; 0 keeps only the turning, the filling and the ripple."""
    return Pose(pose.tilt, pose.lift * amount, 1.0 + (pose.scale - 1.0) * amount, pose.fill, pose.ring)
