"""Games that are one game under several names: RomShelf's known_merges list (assets/known_merges.json, 6,097 groups). A library's
"Zaxxon's Motherbase 2000" (Japan, US) and "Motherbase" (Europe) are versions of one game, so they share one poster.
No Qt, no network. The list is read the first time it is asked something.

    group_key(system, name)    the key games share when a known group holds them, else None (also None when grouping is off or the
                               game was split off)
    split_off / rejoin         the player's own word: this game is not part of its group (undo with rejoin)
    review(games)              what the Merged games window lists: each group the library holds two or more games of
    set_enabled / set_off      switched from Settings and from what the player saved
"""
from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .constants import ASSETS_DIR

PATH: Path = ASSETS_DIR / "known_merges.json"  # tests point this at their own file

# RomShelf's platform code -> Distill's name for the console (games.Game.system)
SYSTEMS = {
    "nes": "NES", "snes": "SNES", "n64": "Nintendo 64", "gb": "Game Boy", "gbc": "Game Boy Color", "gba": "Game Boy Advance",
    "nds": "Nintendo DS", "3ds": "Nintendo 3DS", "gc": "GameCube", "wii": "Wii", "wiiu": "Wii U", "switch": "Switch",
    "xbox": "Xbox", "xbox360": "Xbox 360", "ps1": "PlayStation", "ps2": "PlayStation 2", "ps3": "PlayStation 3", "psp": "PSP",
    "saturn": "Sega Saturn", "dreamcast": "Dreamcast", "genesis": "Mega Drive", "sms": "Master System", "gg": "Game Gear",
    "segacd": "Sega CD", "pce": "PC Engine", "3do": "3DO", "atari2600": "Atari 2600", "ngp": "Neo Geo Pocket", "lynx": "Atari Lynx",
}


@dataclass(frozen=True, slots=True)
class Member:
    slug: str
    title: str
    regions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Group:
    id: int
    system: str  # Distill's name for the console
    members: tuple[Member, ...]
    prefer: str = ""  # the slug that wins a tie


_LOCK = threading.Lock()
_LOADED = False
_GROUPS: list[Group] = []
_BY_KEY: dict[tuple[str, str], int] = {}
_NAMES: dict[tuple[str, str], str] = {}
_enabled = True
_off: set[tuple[str, str]] = set()


def slug(title: str) -> str:
    """A name in plain letters and digits ('Zaxxon's Motherbase 2000' -> 'zaxxonsmotherbase2000'), as the list's keys are."""
    return re.sub(r"[^a-z0-9]", "", str(title or "").lower().replace("&", "and"))


def _load() -> None:
    global _LOADED
    with _LOCK:
        if _LOADED:
            return
        groups: list[Group] = []
        by_key: dict[tuple[str, str], int] = {}
        names: dict[tuple[str, str], str] = {}
        try:
            data = json.loads(PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        for g in data.get("groups") or []:
            try:
                system = SYSTEMS.get(str(g["platform"]))
                games = g["games"]
                if not system or not isinstance(games, dict) or len(games) < 2:
                    continue
                members = tuple(Member(str(k).split("|", 1)[-1], str((v or {}).get("title", "")), tuple((v or {}).get("regions") or ()))
                                for k, v in games.items() if "|" in str(k))
                prefer = str(g.get("prefer") or "").split("|", 1)[-1]
            except (KeyError, TypeError, AttributeError):
                continue
            if len(members) < 2:
                continue
            gid = len(groups)
            groups.append(Group(gid, system, members, prefer))
            for m in members:
                by_key.setdefault((system, m.slug), gid)
        for k, v in (data.get("names") or {}).items():
            code, _, s = str(k).partition("|")
            if SYSTEMS.get(code) and isinstance(v, str) and v:
                names[(SYSTEMS[code], s)] = v
        _GROUPS[:], _BY_KEY.clear(), _NAMES.clear()
        _GROUPS.extend(groups)
        _BY_KEY.update(by_key)
        _NAMES.update(names)
        _LOADED = True


def reset() -> None:
    global _LOADED
    with _LOCK:
        _LOADED = False


def set_enabled(on: bool) -> None:
    global _enabled
    _enabled = bool(on)


def enabled() -> bool:
    return _enabled


def set_off(keys: Iterable[str]) -> None:
    """The games the player split off, as 'System|slug' texts (what off() gives back)."""
    _off.clear()
    for k in keys:
        system, _, s = str(k).partition("|")
        if system and s:
            _off.add((system, s))


def off() -> list[str]:
    return sorted(f"{s}|{k}" for s, k in _off)


def _pair(system: str, name: str) -> tuple[str, str]:
    return system, slug(name)


def split_off(system: str, name: str) -> None:
    _off.add(_pair(system, name))


def rejoin(system: str, name: str) -> None:
    _off.discard(_pair(system, name))


def is_split(system: str, name: str) -> bool:
    return _pair(system, name) in _off


def group_of(system: str, name: str) -> Group | None:
    """The known group a game belongs to (whether or not it was split off), or None."""
    _load()
    gid = _BY_KEY.get(_pair(system, name))
    return _GROUPS[gid] if gid is not None else None


def group_key(system: str, name: str) -> tuple[str, str] | None:
    """What games of one group share as their key (the group, on its console), or None when this game is not grouped: the list does not
    know it, grouping is off, or the player split it off."""
    if not _enabled:
        return None
    pair = _pair(system, name)
    if pair in _off:
        return None
    _load()
    gid = _BY_KEY.get(pair)
    return (f"known:{gid}", system) if gid is not None else None


def real_name(system: str, name: str) -> str:
    """The list's own name for a group's game when its members' names would mislead ('' = none)."""
    _load()
    return _NAMES.get(_pair(system, name), "")


@dataclass(slots=True)
class Row:
    """One line of the Merged games window: a group, and which library games it holds."""
    group: Group
    games: list  # the library's games (any object with id, name, system, region) that belong to it, not split off
    split: list  # the ones the player split off again


def review(games: Iterable) -> list[Row]:
    """The known groups the library holds two or more different games of (or has a split-off game of), in order of the first game's name.
    Versions of one name (a USA and a Europe file of the same title) are one entry of a group already and count once."""
    _load()
    by_group: dict[int, Row] = {}
    for g in games:
        system, name = getattr(g, "system", ""), getattr(g, "name", "") or getattr(g, "title", "")
        pair = _pair(system, name)
        gid = _BY_KEY.get(pair)
        if gid is None:
            continue
        row = by_group.setdefault(gid, Row(_GROUPS[gid], [], []))
        (row.split if pair in _off else row.games).append(g)

    def distinct(items: list) -> int:
        return len({slug(getattr(x, "name", "") or getattr(x, "title", "")) for x in items})

    out = [r for r in by_group.values() if (distinct(r.games) >= 2 or r.split)]
    out.sort(key=lambda r: min((getattr(x, "name", "") or getattr(x, "title", "")).casefold() for x in [*r.games, *r.split]))
    return out
