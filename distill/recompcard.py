"""What the PC Recomps page says about the game a project plays, and which warnings it shows. No Qt.

The page used to stack up to ten long notes above the buttons, several saying the same thing about the game (in the library but not
downloaded / needs your own copy / maybe your library has it). Now the game has one card (distill/ui/recomp_card.py) and the page keeps
only the few warnings that matter. This file decides both:

    phase(own, downloading)      where the game is: none / remote / downloading / likely / ready / mismatch
    status_text(phase, own)      one short line for it (an automatic match says so)
    need_chips(game)             short chips for what the project wants (kind, region, serial, update, DLC)
    warnings(items, limit)       the notes worth showing: worst first, no repeats, at most `limit`
    gone_lines(r)                the one line for a taken-down / unlisted / archived project
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

from . import needs
from . import recomps as rc

NONE, REMOTE, DOWNLOADING, LIKELY, READY, MISMATCH = "none", "remote", "downloading", "likely", "ready", "mismatch"

_ORDER = {"bad": 0, "warn": 1, "info": 2, "ok": 3}
_FOLDER_KINDS = {"xex", "xbe", "folder"}  # all three mean the same thing to the player: the game as a folder of extracted files


def phase(own, downloading: bool = False) -> str:
    """Where the project's game is. `own` is the library check's RomMatch (or None when nothing was found)."""
    if own is None:
        return NONE
    if getattr(own, "remote", False):
        return DOWNLOADING if downloading else REMOTE
    if getattr(own, "confirmed", False):
        return READY  # the player said it is the right game: that settles it, the check's doubt or mismatch included
    return {"verified": READY, "likely": LIKELY, "mismatch": MISMATCH}.get(getattr(own, "status", ""), LIKELY)


def badge(own) -> tuple[str, str] | None:
    """The chip on the poster for the game's file: (text, tone), or None when there is nothing to say. Green tick: the right game is on this PC
    (the checksum says so, or the player did). Yellow question mark: a file that is probably it, or one the project doesn't accept (nothing is red).
    An arrow: it is on a source, not downloaded yet."""
    if own is None:
        return None
    ph = phase(own)
    if ph == REMOTE:
        return "ROM \u2193", "accent"
    return {READY: ("ROM \u2713", "ok"), LIKELY: ("ROM ?", "warn"), MISMATCH: ("ROM ?", "warn")}.get(ph)


def installed_tone(own, needs_game: bool = True) -> str:
    """The tone of the poster's Installed chip, which carries the game's state too (so installed projects need no ROM chip): 'ok' when the
    project needs no game or the right game is on this PC, 'warn' when it is installed but the game isn't matched yet."""
    if not needs_game:
        return "ok"
    return "ok" if (badge(own) or ("", ""))[1] == "ok" else "warn"


def can_confirm(own) -> bool:
    """The card offers "Mark as correct": there is a file on this PC, and nothing but the player's word could settle it."""
    return own is not None and not getattr(own, "remote", False) and getattr(own, "status", "") != "verified" and not getattr(own, "confirmed", False)


def status_text(ph: str, own=None) -> str:
    source = getattr(own, "source", "") or "a source"
    if ph == LIKELY and getattr(own, "auto", False):
        return "Matched automatically, on this PC"
    if ph == READY and getattr(own, "confirmed", False) and getattr(own, "status", "") != "verified":
        return "Right game, on this PC (you confirmed it)"
    return {
        NONE: "No game linked yet",
        REMOTE: f"On {source}, not downloaded yet",
        DOWNLOADING: f"Downloading from {source}",
        READY: "Right game, on this PC",
        LIKELY: "Probably the right game, on this PC",
        MISMATCH: "Not a dump this project accepts",
    }[ph]


def where_text(own) -> str:
    """The file name the card shows under the game's name ('' when there is none)."""
    path = getattr(own, "path", "") if own is not None else ""
    return Path(path).name if path else ""


def _kind_words(kinds: Iterable[str]) -> list[str]:
    out: list[str] = []
    folder = False
    for k in kinds:
        if k in _FOLDER_KINDS:
            if not folder:
                out.append("Extracted folder")
                folder = True
            continue
        label = needs.KIND_LABELS.get(k, k.upper())
        out.append(label)
    return out


def need_chips(game: needs.Game | None) -> list[tuple[str, str]]:
    """(text, tone) chips for what a project wants of the game. tone is 'accent', 'muted', 'warn' or 'ok'."""
    if game is None:
        return []
    chips: list[tuple[str, str]] = []
    kinds = _kind_words(game.kinds)
    if kinds:
        chips.append((" or ".join(kinds[:3]), "accent"))
    if game.regions:
        chips.append((" / ".join(game.regions[:3]), "muted"))
    ids = [*game.serials, *game.title_ids]
    if ids:
        more = f" +{len(ids) - 1}" if len(ids) > 1 else ""
        chips.append((ids[0] + more, "muted"))
    if game.update:
        chips.append(("Update needed" if game.update_need else "Takes an update", "muted"))
    if game.dlc == "needed":
        chips.append(("DLC needed", "warn"))
    elif game.dlc:
        chips.append(("DLC optional", "muted"))
    return chips


def need_tip(game: needs.Game | None) -> str:
    """Everything the chips abbreviate, for their tooltip (the long sentences the page used to print)."""
    if game is None:
        return ""
    return "\n".join(needs.describe(needs.Needs("", "", True, (game,))))


def warnings(items: Iterable[tuple[str, str]], limit: int = 3) -> list[tuple[str, str]]:
    """The notes to show above the buttons: bad before warn before info, the same sentence once, 'ok' ones dropped (the page already
    says so with a badge), and no more than `limit`."""
    seen: set[str] = set()
    keep: list[tuple[int, int, tuple[str, str]]] = []
    for n, (kind, text) in enumerate(items):
        key = text.strip().casefold()
        if not text.strip() or kind == "ok" or key in seen:
            continue
        seen.add(key)
        keep.append((_ORDER.get(kind, 2), n, (kind, text.strip())))
    keep.sort()
    return [item for _o, _n, item in keep[:limit]]


def gone_lines(r) -> list[tuple[str, str]]:
    """One short line for a project that has gone from the lists (the long explanation is the tooltip of its Latest release row)."""
    out: list[tuple[str, str]] = []
    state = rc.gone_state(r)
    if state == "takedown":
        out.append(("bad", "Taken down by its host. Your copy still runs, but it may not be possible to download it again."))
    elif state == "delisted":
        out.append(("warn", "No longer listed. Your copy still runs, but it may not be possible to download it again or to update it."))
    if getattr(r, "archived", False):
        out.append(("warn", "Archived by its owner: no more updates."))
    return out
