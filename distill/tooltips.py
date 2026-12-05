"""Wrapping long tooltips (no Qt here, so it is easy to test): Qt shows a plain tooltip on one line, however long."""
from __future__ import annotations

import html
import textwrap

TOOLTIP_WIDTH = 56  # characters per line: about 380 px, a comfortable column


def wrap_tooltip(text: str, width: int = TOOLTIP_WIDTH) -> str:
    """Break long lines at word boundaries. Lines that are short, or start with a space (hand-aligned examples), and
    existing line breaks are left exactly as written."""
    lines: list[str] = []
    for line in text.split("\n"):
        if len(line) <= width or line[:1].isspace():
            lines.append(line)
        else:
            lines.extend(textwrap.wrap(line, width=width, break_long_words=False, break_on_hyphens=False) or [""])
    return "\n".join(lines)


def tidy_tooltip(text: str) -> str:
    """One house style for punctuation: a tip that is a single short sentence has no full stop (like a label); a tip of
    several sentences keeps them. Ellipses and lines that end in a shortcut or a bracket are left as written."""
    body = text.rstrip()
    if body.endswith(".") and not body.endswith("..") and "\n" not in body and ". " not in body and not body.endswith(("etc.", "e.g.", "i.e.")):
        return body[:-1]
    return text


def tooltips_blocked(widget) -> bool:
    """Is a hover tooltip not to be shown for this widget? Walks up through parentWidget(). A widget that sets `suppresses_tooltips` blocks
    everything inside it (the dimmed area and the chevrons of the detail overlay), except what is inside a widget that sets
    `keeps_tooltips` (the detail card itself: its icon buttons have no words, their tooltip is their only label). A keeper can say
    `tooltips_paused()` for a moment, which blocks again (just after stepping to another card, so a tooltip does not pop up under a pointer
    that never moved)."""
    w = widget
    while w is not None:
        if getattr(w, "keeps_tooltips", False):
            paused = getattr(w, "tooltips_paused", None)
            return bool(paused()) if callable(paused) else False
        if getattr(w, "suppresses_tooltips", False):
            return True
        w = w.parentWidget()
    return False


def looks_like_html(text: str) -> bool:
    """A tooltip that is deliberately rich text (Qt wraps those itself)."""
    return text.lstrip().lower().startswith(("<html", "<p>", "<p ", "<b>", "<i>", "<br", "<div", "<table", "<qt"))


def tooltip_html(text: str, width: int = TOOLTIP_WIDTH) -> str:
    """The wrapped text as rich text that keeps its line breaks and spacing, and shows '<Game>' as typed."""
    return "<div style='white-space:pre'>" + html.escape(wrap_tooltip(tidy_tooltip(text), width)) + "</div>"
