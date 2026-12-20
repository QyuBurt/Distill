"""The video snap on a game's page: the rules that need no Qt (so they are tested without it).

The snap is the first tile of the screenshots row. It plays by itself, on a loop and silent. Pressing the speaker on the tile turns the
sound on, and from then on every snap starts with its sound (fading in) until the speaker is pressed again. The choice is the player's,
the same for every game, and kept between runs (the Games page's own settings table, under KEY).

Volume is faded by *loudness*, not by the raw number the audio output takes: a straight 0 to 1 ramp is mostly heard in its first moments,
so the level here is squared on its way out (see volume_of)."""
from __future__ import annotations

KEY = "video_sound"  # the setting that remembers the choice: "1" sound on, anything else (or nothing yet) muted
FADE_IN_MS = 700  # a snap that starts with its sound, or has just been unmuted
FADE_OUT_MS = 400  # a card closed, a page left, or the next game swiped in
MUTE_FADE_MS = 250  # the speaker pressed to silence it


def sound_wanted(value: str | None) -> bool:
    """What the saved setting says. Nothing saved (a first run) is muted: the video autoplays, the sound is the player's to ask for."""
    return value == "1"


def sound_value(on: bool) -> str:
    return "1" if on else "0"


def ease(t: float) -> float:
    """Smoothstep: slow at both ends, so a fade has no click at its start or end."""
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def level_at(elapsed_ms: float, duration_ms: float, start: float, end: float) -> float:
    """The loudness (0 to 1) `elapsed_ms` into a fade from `start` to `end`. A fade of no length is already over."""
    if duration_ms <= 0:
        return max(0.0, min(1.0, end))
    return max(0.0, min(1.0, start + (end - start) * ease(elapsed_ms / duration_ms)))


def volume_of(level: float) -> float:
    """The number to give the audio output for a loudness: squared, which is close to how the ear hears a fade."""
    level = max(0.0, min(1.0, level))
    return level * level


def fade_ms(start: float, end: float, full: int) -> int:
    """How long a fade between two loudnesses takes: the full time for a whole sweep, less for a part of one (so a card closed half-way
    through its fade-in does not take longer to go quiet than one that had reached full volume)."""
    return max(0, round(full * abs(end - start)))


def same_video(a: tuple[str, int] | None, b: tuple[str, int] | None) -> bool:
    """Is the tile already playing this file? (The path and its modified time: a video replaced under the same name is a new one.)"""
    return a is not None and a == b
