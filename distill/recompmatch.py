"""Help for a recomp whose game the library check did not find under that name: likely games to pick, and a match the player confirmed. No Qt.

    suggest(recomp, games, dismissed)     games of the project's console whose name is close to the game's, best first
    confirm / dismiss / forget (store)    what the player said ("Use this game", "Not this", undo)
    apply_confirmed(found, store, games)  lays the confirmed matches over what the library check found
"""
from __future__ import annotations

from typing import Callable, Iterable

from . import fuzzy, needs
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
        if a is not None or b is not None:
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
                               label(getattr(g, "source", "")) if remote else "")
    return out
