"""The arithmetic of the loading overlay (a disc turning and filling, a cartridge hopping and filling), kept free of Qt so it can be
tested anywhere."""
from __future__ import annotations

import math

SQUASH_BELOW = 0.12  # a hopping cartridge is squashed while it is this close to the ground (its lift, 0..1)


def clamp01(x: float) -> float:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return 0.0
    return 0.0 if x != x else min(1.0, max(0.0, x))  # (NaN is nothing)


def ease(shown: float, goal: float, dt: float, rate: float = 7.0) -> float:
    """Move `shown` toward `goal` for `dt` seconds, quickly at first and gently at the end, the same at any frame rate. Never overshoots."""
    shown, goal = clamp01(shown), clamp01(goal)
    if dt <= 0.0:
        return shown
    if abs(goal - shown) < 0.0005:
        return goal
    return shown + (goal - shown) * (1.0 - math.exp(-rate * dt))


def sweep_degrees(frac: float) -> float:
    """How far round the clock the lit part of a disc reaches, from 12 o'clock."""
    return 360.0 * clamp01(frac)


def hop(phase: float) -> tuple[float, float]:
    """(lift 0..1, squash 0..1) of a cartridge hopping once for every half turn of `phase` (radians): up and down like a ball, and squashed a
    little on the ground."""
    lift = abs(math.sin(phase))
    squash = max(0.0, (SQUASH_BELOW - lift) / SQUASH_BELOW)
    return lift, squash


def wave(x: float, phase: float, amplitude: float) -> float:
    """The height of the rippling top edge of the colour at `x` (0..1 across the picture), in the same units as `amplitude`."""
    return amplitude * math.sin(x * 2.0 * math.pi * 1.5 + phase)


def wave_amplitude(frac: float, full: float) -> float:
    """The ripple's size: none when empty or full (a flat edge there looks finished), most in the middle."""
    f = clamp01(frac)
    return full * 4.0 * f * (1.0 - f)


def status_text(frac: float, unpacking: bool, source: str = "") -> str:
    """The line under the picture."""
    if unpacking:
        return "Unpacking..."
    where = f" from {source}" if source else ""
    return f"Downloading{where}... {min(99, int(clamp01(frac) * 100))}%"
