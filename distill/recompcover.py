"""Where the Game card on a recomp's page gets its cover. No Qt.

The card used to show the library game's own picture or, when there was none, a poster made from the title's letters. Now it looks for
the real one, in this order, stopping at the first that works:

    1. the picture of the game the project is matched to (the Games library's own cover for it)
    2. the picture of a library game with the same name on the same console (nothing is downloaded: the poster is reused)
    3. a lookup with the Games library's own cover lookup (LaunchBox, then SteamGridDB with the player's key), by the game's title and
       console. A match to a library game that has no cover yet is looked up as that game, so the Games page gets the poster too.

    wanted_title(r, game, want)             the title to look for
    same_game(r, games)                     library games of the project's console that are this game, by name (no guessing by closeness)
    from_library(r, games, cover_of)        the first of those that has a cover on disk
    plan(r, game, want, games, ...)         what to do: a ready picture, a lookup to queue, or nothing
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from . import fuzzy, needs
from . import games as gm
from . import recomps as rc


def _norm(title: str) -> str:
    """A name with the notes taken off (region, disc, revision), 'Legend of Zelda, The' as 'The Legend of Zelda', no accents or punctuation."""
    return re.sub(r"\W+", " ", fuzzy.fold(gm.clean_title(title))).strip()


def titles(r, want: "needs.Game | None" = None) -> list[str]:
    """Every name this project's game goes by: the one the needs list gives (and its other names), then the catalog's."""
    out: list[str] = []
    if want is None:
        wants = needs.for_recomp(r)
        want = wants.games[0] if wants is not None and wants.games else None
    if want is not None:
        out += [want.title, *want.alt]
    out.append(getattr(r, "game", ""))
    return [t for t in dict.fromkeys(out) if t]


def wanted_title(r, game=None, want: "needs.Game | None" = None) -> str:
    """The title to look a cover up by: the matched library game's name, else the needs list's, else the catalog's."""
    if game is not None and getattr(game, "name", ""):
        return game.name
    return (want.title if want is not None and want.title else "") or getattr(r, "game", "")


def same_game(r, games: Iterable, want: "needs.Game | None" = None) -> list:
    """Library games for the project's console whose name IS one of the game's names once the notes are taken off. Closeness is not enough
    here: 'Metal Gear Solid 2' is close to 'Metal Gear Solid' and must not lend it its poster."""
    names = {_norm(t) for t in titles(r, want)} - {""}
    return [g for g in games if rc._same_system(g.system, r.system) and _norm(getattr(g, "name", "")) in names]


def from_library(r, games: Iterable, cover_of: Callable[[object], "Path | None"], want: "needs.Game | None" = None) -> Path | None:
    """The cover of the first library game that is this game and has one."""
    for g in same_game(r, games, want):
        try:
            if (p := cover_of(g)) is not None:
                return p
        except OSError:
            continue
    return None


@dataclass(slots=True)
class Plan:
    """`path` is a picture ready to show; `ask` says what to look up for one (None when nothing is to be looked up)."""
    path: Path | None = None
    ask: "Ask | None" = None


@dataclass(frozen=True, slots=True)
class Ask:
    key: str  # what the card remembers the cover by (a library game's id, or the title's)
    title: str
    system: str
    game: object | None = None  # the matched library game, when the lookup is for it


def plan(r, game, want: "needs.Game | None", games: Iterable, cover_of: Callable[[object], "Path | None"] | None = None) -> Plan:
    """Decide how the card gets its cover. `game` is the library game the project is matched to (or None); `games` the library's games."""
    cover_of = cover_of or gm.cover_path
    if game is not None:
        if (p := cover_of(game)) is not None:
            return Plan(path=p)
        return Plan(ask=Ask(game.id, game.name, game.system, game))  # matched, but its cover hasn't been found yet: find it as that game
    title = wanted_title(r, None, want)
    if not title:
        return Plan()
    if (p := from_library(r, games, cover_of, want)) is not None:
        return Plan(path=p)
    if (p := gm.title_cover_path(title, r.system)) is not None:  # found for this title before
        return Plan(path=p)
    return Plan(ask=Ask(gm.title_cover_id(title, r.system), title, r.system))


def fetch(ask: Ask, sgdb_key: str = "", retry: bool = False) -> Path | None:
    """Run a lookup `plan` asked for (off the UI thread): as the library game when there is one, else by title and console."""
    if ask.game is not None:
        return gm.fetch_cover(ask.game, sgdb_key, retry)
    return gm.fetch_title_cover(ask.title, ask.system, sgdb_key, retry)
