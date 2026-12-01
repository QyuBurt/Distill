"""Which buttons of a joined strip are its ends (no Qt here, so it is easy to test).

A row of icon buttons that touch each other reads as one control when only the outer ends of the whole strip are rounded and the
joins between buttons are square. Buttons come and go (Play only when installed, a README only when there is one), and they fold in
and out over a moment, so the ends are worked out from where each button is *going*: the new end is rounded as its neighbour starts
to fold away, not when it has gone. A button that is still folding away keeps the shape it had until it is gone.
"""
from __future__ import annotations

ONLY, FIRST, MIDDLE, LAST, HIDDEN, KEEP = "only", "first", "middle", "last", "", "keep"


def roles(goal: list[bool], showing: list[bool] | None = None) -> list[str]:
    """One role per button. `goal[i]` is whether button i is, or is on its way to being, shown; `showing[i]` whether it is on screen right now
    (default: the same as goal). FIRST (round the left end), LAST (round the right end), MIDDLE (square both) and ONLY (a strip of one: round
    both) for the buttons that are going to be shown; HIDDEN ('') for one that is gone; KEEP for one that is leaving but still on screen (leave
    its shape alone)."""
    showing = goal if showing is None else showing
    going = [i for i, g in enumerate(goal) if g]
    out = [HIDDEN] * len(goal)
    for n, i in enumerate(going):
        out[i] = ONLY if len(going) == 1 else FIRST if n == 0 else LAST if n == len(going) - 1 else MIDDLE
    for i, (g, s) in enumerate(zip(goal, showing)):
        if s and not g:
            out[i] = KEEP
    return out


def strip_shown(goal: list[bool], showing: list[bool]) -> bool:
    """Is the strip itself on screen: while any button is going to be shown, and until the last one that is leaving has gone."""
    return any(goal) or any(showing)
