"""A poster for a project that has no picture: the colours and shapes worked out from the letters of its title (no Qt here, so it is easy to test).

The same title always gives the same poster, and different titles give different ones: the letters (and digits) are folded into a number, and
the number is spread out into a few more, one for each choice the poster makes: where on the colour wheel it starts, how far across the
spectrum it runs, which way, how bright, and the angle of the gradient."""
from __future__ import annotations

from dataclasses import dataclass

MASK = (1 << 64) - 1


def letters(title: str) -> str:
    """The title as the poster sees it: lower case, with only its letters and digits ('1oom', '3D Movie Maker' -> '3dmoviemaker')."""
    return "".join(c for c in title.casefold() if c.isalnum())


def seed(title: str) -> int:
    """The letters folded into one 64-bit number (FNV-1a: each letter changes every bit that follows, so 'doom' and 'doomed' are far apart)."""
    h = 0xCBF29CE484222325
    for ch in letters(title).encode("utf-8"):
        h = ((h ^ ch) * 0x100000001B3) & MASK
    return h


def unit(number: int, salt: int) -> float:
    """A number between 0 and 1 for one choice (`salt` says which), spread out well from the seed (the finishing mix of MurmurHash3)."""
    x = (number ^ (salt * 0x9E3779B97F4A7C15)) & MASK
    x ^= x >> 33
    x = (x * 0xFF51AFD7ED558CCD) & MASK
    x ^= x >> 33
    x = (x * 0xC4CEB9FE1A85EC53) & MASK
    x ^= x >> 33
    return (x >> 11) / float(1 << 53)


@dataclass(frozen=True)
class PosterStyle:
    stops: tuple[tuple[float, float, float, float], ...]  # (position 0..1, hue 0..360, saturation 0..1, value 0..1), top of the gradient first
    angle: float  # degrees: 90 runs the gradient straight down the poster


def style_for(title: str) -> PosterStyle:
    s = seed(title)
    start = unit(s, 1) * 360.0
    span = (55.0 + unit(s, 2) * 95.0) * (1.0 if unit(s, 3) < 0.5 else -1.0)  # how far across the spectrum it runs, and which way
    sat = 0.55 + unit(s, 4) * 0.30
    values = (0.52 + unit(s, 5) * 0.20, 0.45 + unit(s, 6) * 0.20, 0.34 + unit(s, 7) * 0.18)  # never bright: white type is read on all of it
    stops = tuple((pos, (start + span * pos) % 360.0, sat - (0.05 if pos else 0.0), values[i]) for i, pos in enumerate((0.0, 0.55, 1.0)))
    return PosterStyle(stops=stops, angle=60.0 + unit(s, 8) * 60.0)


def initials(title: str, most: int = 2) -> str:
    """The first letter of the first words, for a poster too small to read a title on ('3D Movie Maker' -> '3M', '1oom' -> '1')."""
    words = [w for w in "".join(c if c.isalnum() else " " for c in title).split() if w.casefold() not in ("the", "of", "a", "an")] or title.split()
    return "".join(w[0] for w in words[:most]).upper() or "?"
