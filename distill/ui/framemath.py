"""The arithmetic behind the frame-by-frame animations (a ripple, a drifting glow, a turning disc), so each moves at the same pace
whatever the frame rate: they are driven by the time that has really passed, not by counting frames. Nothing here needs Qt."""
from __future__ import annotations

import math

FALLBACK_FPS = 60.0  # when a screen does not say how fast it refreshes
MAX_FPS = 280.0  # never drawn faster than this: a faster screen (360 Hz) is drawn at a whole fraction of its rate (180), still in step with it
MAX_STEP = 0.1  # seconds: a stall (a dragged window, say) must not make an animation lurch


def usable_hz(hz: object, fallback: float = FALLBACK_FPS) -> float:
    """A screen's refresh rate as a usable number: a missing, zero, negative, not-a-number or implausible one reads as `fallback`."""
    try:
        value = float(hz)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback
    return value if 24.0 <= value <= 1000.0 else fallback  # (also false for NaN)


def refreshes_per_frame(hz: float, cap: float = MAX_FPS) -> int:
    """How many refreshes of the screen one drawn frame spans: 1, unless the screen is faster than `cap`, then the smallest whole number
    that brings the rate down to the cap (280 Hz -> 2, so 140 frames a second, each one on a refresh)."""
    return max(1, math.ceil(hz / cap - 0.01))  # (a screen that reports 280.04 Hz is still a 280 Hz screen)


def refresh_interval_ms(hz: float, fallback: float = FALLBACK_FPS, cap: float = MAX_FPS) -> int:
    """Milliseconds between frames for a screen refreshing `hz` times a second (60 -> 16, 144 -> 6, 280 -> 3), at most `cap` frames a second.
    A rate that is missing, zero, negative, not a number or implausible falls back to `fallback`. (A whole number of milliseconds is only a
    hint for a plain timer; frame_timer in motion.py aims each frame at the screen's exact refresh instead.)"""
    hz = usable_hz(hz, fallback)
    return max(1, int(1000.0 * refreshes_per_frame(hz, cap) / hz))


def frame_period(hz: float, hint_ms: float = 0.0, fallback: float = FALLBACK_FPS, cap: float = MAX_FPS) -> float:
    """Seconds between frames, always a whole number of screen refreshes, so every frame lands on one and none is doubled or dropped.
    `hint_ms` is how often the animation would like a frame: about one refresh (or nothing) gives every refresh; a slower wish (a soft sweep
    that wants about 40 frames a second) gives the nearest whole number of refreshes (60 Hz: 25 ms -> every 2nd, 33 fps)."""
    hz = usable_hz(hz, fallback)
    wanted = int(float(hint_ms or 0.0) * hz / 1000.0 + 0.5)
    return max(refreshes_per_frame(hz, cap), wanted, 1) / hz


def step_seconds(now: float, last: float | None, nominal: float = 1.0 / FALLBACK_FPS) -> float:
    """Seconds since the last frame, never more than MAX_STEP and never negative. The first frame (`last` is None) counts as one
    ordinary frame."""
    if last is None:
        return nominal
    return min(max(now - last, 0.0), MAX_STEP)


def rate_per_frame(share: float, fps: float) -> float:
    """The rate, per second, that eases a value towards its goal as quickly as closing `share` of the gap on every frame did at `fps`
    frames a second (how the old fixed-rate animations were written)."""
    return -fps * math.log(1.0 - share)


def follow(value: float, goal: float, rate: float, dt: float) -> float:
    """Ease `value` towards `goal` for `dt` seconds. Ten steps of a tenth of a second land exactly where one step of a second does."""
    return value + (goal - value) * (1.0 - math.exp(-rate * dt))
