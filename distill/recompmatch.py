"""Help for a recomp whose game the library check did not find under that name: likely games to pick, and a match the player confirmed. No Qt.

    suggest(recomp, games, dismissed)     games of the project's console whose name is close to the game's, best first
    confirm / dismiss / forget (store)    what the player said ("Use this game", "Not this", undo)
    mark_ok / unmark_ok / apply_marks     "Mark as correct": the game on this PC is the right one, whatever the check made of it
    apply_confirmed(found, store, games)  lays the confirmed matches over what the library check found
    auto_picks(...) / apply_auto(...)     the game Distill is certain a project needs, matched without being asked
"""
from __future__ import annotations

import dataclasses
import os
from typing import Callable, Iterable

from . import fuzzy, needs, regionorder
from . import recomps as rc

CUTOFF = 0.62


def _titles(r) -> list[str]:
    out = [r.game]
    wants = needs.for_recomp(r)
    for g in (wants.games if wants else ()):
        out += [g.title, *g.alt]
    return [t for t in dict.fromkeys(out) if t]


def suggest(r, games: Iterable, dismissed: set[str] = frozenset(), limit: int = 3) -> list:
    titles = [fuzzy.fold(t) for t in _titles(r)]
    scored = []
    for g in games:
        if g.id in dismissed or not getattr(g, "path", "") or not rc._same_system(g.system, r.system):
            continue
        name = fuzzy.fold(g.name)
        score = max((fuzzy.similarity(t, name, CUTOFF) for t in titles), default=0.0)
        if score >= CUTOFF:
            scored.append((score, g))
    scored.sort(key=lambda p: (-p[0], p[1].name.casefold()))
    return [g for _s, g in scored[:limit]]


def _table(store, key: str) -> dict:
    return store.data.setdefault(key, {})


def confirmed(store) -> dict[str, str]:
    with store._lock:
        return dict(store.data.get("game_picks") or {})


def dismissed(store, rid: str) -> set[str]:
    with store._lock:
        return set((store.data.get("game_not") or {}).get(rid) or ())


def confirm(store, rid: str, gid: str) -> None:
    with store._lock:
        _table(store, "game_picks")[rid] = gid
        store.save()


def dismiss(store, rid: str, gid: str) -> None:
    with store._lock:
        lst = _table(store, "game_not").setdefault(rid, [])
        if gid not in lst:
            lst.append(gid)
        store.save()


def forget(store, rid: str) -> None:
    """Undo a pick, and the games said not to be it."""
    with store._lock:
        a = _table(store, "game_picks").pop(rid, None)
        b = _table(store, "game_not").pop(rid, None)
        c = _table(store, "rom_ok").pop(rid, None)
        if a is not None or b is not None or c is not None:
            store.save()


def search(r, games: Iterable, query: str = "", everywhere: bool = False, limit: int = 80) -> list:
    """Games of the library for the Match window's search box, best first. An empty query lists the project's console alphabetically; a query
    keeps the games whose name holds all its words (a name that starts with them first), or reads close to it. `everywhere` drops the
    console filter, for a library that has the game filed under another platform."""
    q = fuzzy.fold(query)
    words = q.split()
    scored = []
    for g in games:
        if not getattr(g, "path", "") or (not everywhere and not rc._same_system(g.system, r.system)):
            continue
        name = fuzzy.fold(g.name)
        if not words:
            score = 0.0
        elif all(w in name for w in words):
            score = 2.0 + (0.5 if name.startswith(q) else 0.0) + fuzzy.similarity(q, name) * 0.1
        else:
            score = fuzzy.similarity(q, name, CUTOFF)
            if score < CUTOFF:
                continue
        scored.append((score, g))
    scored.sort(key=lambda p: (-p[0], p[1].name.casefold()))
    return [g for _s, g in scored[:limit]]


def apply_confirmed(found: dict, picks: dict[str, str], games: Iterable, label: Callable[[str], str] = lambda sid: "") -> dict:
    """`found` with each confirmed game laid over it (the player's word beats a guess). A pick whose game has left the library is ignored."""
    by_id = {g.id: g for g in games}
    out = dict(found)
    for rid, gid in picks.items():
        g = by_id.get(gid)
        if g is None or not getattr(g, "path", ""):
            continue
        remote = not getattr(g, "installed", True)
        out[rid] = rc.RomMatch("likely", g.path, "Not downloaded yet." if remote else "You chose this game.", g.id, remote,
                               label(getattr(g, "source", "")) if remote else "", False, True)  # (choosing the game is saying it is the right one)
    return out


def marks(store) -> dict[str, str]:
    """The projects whose game the player marked as correct: rid -> the file that was marked ('' = any)."""
    with store._lock:
        return dict(store.data.get("rom_ok") or {})


def mark_ok(store, rid: str, path: str) -> None:
    with store._lock:
        _table(store, "rom_ok")[rid] = path
        store.save()


def unmark_ok(store, rid: str) -> None:
    with store._lock:
        if _table(store, "rom_ok").pop(rid, None) is not None:
            store.save()


def apply_marks(found: dict, marked: dict[str, str]) -> dict:
    """`found` with the player's "this is the right game" laid over each match that is only a guess or a wrong-looking dump. A mark belongs to the
    file it was made on: another file in its place is checked afresh. Checked-by-checksum matches and games still to download are left alone."""
    out = dict(found)
    for rid, path in marked.items():
        m = out.get(rid)
        if m is None or m.remote or m.confirmed or m.status == "verified":
            continue
        if path and m.path and os.path.normcase(os.path.normpath(path)) != os.path.normcase(os.path.normpath(m.path)):
            continue
        out[rid] = dataclasses.replace(m, confirmed=True)
    return out


# ---- matched without being asked --------------------------------------------------------------------------------
# RomShelf's region codes -> the places of the region order (regionorder.region_group)
_NEED_REGION = {"US": "North America", "EU": "Europe", "UK": "Europe", "AU": "Europe", "JP": "Japan", "Asia": "Asia", "World": "World"}


def _region_fits(game_region: str, wanted: tuple[str, ...]) -> bool:
    """A library game's region is one the project takes (or says nothing, or is a World release)."""
    if not wanted:
        return True
    have = regionorder.region_group(game_region)
    if have in ("", "World"):
        return True
    return have in {_NEED_REGION.get(w, w) for w in wanted} or "World" in wanted


def name_index(games: Iterable) -> dict[str, list]:
    """Library games with a file (or a place for one), by their folded name: one pass for a whole catalog's worth of questions."""
    out: dict[str, list] = {}
    for g in games:
        if getattr(g, "path", ""):
            out.setdefault(fuzzy.fold(g.name), []).append(g)
    return out


def certain_game(r, index: dict[str, list], dismissed: set[str] = frozenset()):
    """The one library game this project plays, when Distill can be sure, else None. Sure means: the project's list names a single game, a
    library game on the project's console has exactly that name (or one of its other names), its region is one the project takes, and all
    such games are versions of one game (a USA and a Europe file; two different games with the same name are never guessed between).
    Of the versions the one on this PC comes first, then the player's region and language order."""
    from . import games as gm  # (late: games imports recomps, which this file also imports)

    wants = needs.for_recomp(r)
    if wants is None or len(wants.games) != 1:
        return None
    want = wants.games[0]
    found = []
    for title in dict.fromkeys(t for t in (want.title, *want.alt) if t):
        for g in index.get(fuzzy.fold(title), ()):
            if g.id in dismissed or not rc._same_system(g.system, r.system) or not _region_fits(g.region, want.regions):
                continue
            if g not in found:
                found.append(g)
    if not found or len({gm.version_key(g) for g in found}) != 1:
        return None
    return min(found, key=lambda g: (not getattr(g, "installed", True), regionorder.rank(g.region, g.path), g.id))


def auto_picks(catalog: Iterable, games: Iterable, found: dict, picks: dict[str, str], dismissed_of: Callable[[str], set[str]]) -> dict[str, str]:
    """{project id: library game id} for each project nothing was found for and the player has not chosen a game for, where Distill is
    certain which game it plays."""
    index = name_index(games)
    out: dict[str, str] = {}
    for r in catalog:
        if r.id in found or r.id in picks:
            continue
        g = certain_game(r, index, dismissed_of(r.id))
        if g is not None:
            out[r.id] = g.id
    return out


def apply_auto(found: dict, auto: dict[str, str], games: Iterable, label: Callable[[str], str] = lambda sid: "") -> dict:
    """`found` with each automatic match added (never over something the check or the player already said)."""
    by_id = {g.id: g for g in games}
    out = dict(found)
    for rid, gid in auto.items():
        g = by_id.get(gid)
        if g is None or rid in out:
            continue
        remote = not getattr(g, "installed", True)
        out[rid] = rc.RomMatch("likely", g.path, "Not downloaded yet." if remote else "Matched automatically.", g.id, remote,
                               label(getattr(g, "source", "")) if remote else "", True)
    return out
